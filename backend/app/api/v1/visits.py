"""Visit CRUD endpoints (Phase 2 domain router, W2-BE4 拡張).

Staff role users may only see visits where they are assigned as primary,
secondary, or mentor staff; admin/manager see everything.

W2-BE4 (`docs/plans/v2-allocation-redesign.md` v0.9 §3.3 / §4.5):
  - レスポンスに ``staff_assignments`` (visit_staff_assignments の一覧) を含める
  - 入力で ``course_id`` / ``required_staff_count`` / ``visit_group_id`` を受理
  - ``POST /visits/{id}/staff`` / ``DELETE /visits/{id}/staff/{staff_id}``
    で多対多テーブルを操作 (API 契約 §5.4 / §5.5)
  - スタッフロールの可視性は visit_staff_assignments も含めて判定
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.core.config import get_settings
from app.core.deps import CurrentActiveUser, DbDep, can_view_all, require_role
from app.models.course import Course
from app.models.patient import Patient
from app.models.patient_fixed_visit import PatientFixedVisit
from app.models.staff import Staff
from app.models.user import User, normalize_user_role
from app.models.visit import (
    VISIT_SOURCE_STATUS_CANCEL,
    VISIT_STATUS_CANCELLED,
    VISIT_STATUS_COMPLETED,
    VISIT_STATUS_IN_PROGRESS,
    VISIT_STATUS_PLANNED,
    Visit,
)
from app.models.visit_checkin import VisitCheckin
from app.models.visit_signature import VisitSignature
from app.models.visit_staff_assignment import VisitStaffAssignment
from app.schemas.visit import VisitCreate, VisitRead, VisitUpdate
from app.schemas.visit_checkin import (
    ActualTimeAdjustRequest,
    CheckinCreate,
    QrResolveRead,
)
from app.services.accompaniment import (
    AccompanimentEntry,
    accompaniment_visibility_condition,
    is_accompaniment_visit_for_staff,
    resolve_accompaniment_by_visit,
)
from app.services.checkin.actuals import (
    LATE_DELIVERY_MAX_AGE,
    VisitActuals,
    checkin_read_at,
    load_actuals,
    resolve_read_time,
)
from app.services.checkin.adjust import (
    DETAIL_FUTURE_VISIT,
    adjust_actual_time,
    apply_bundled_adjustment,
    can_adjust_actual_time,
    can_enter_manual_arrival,
    out_of_window_detail,
    reset_actual_time,
)
from app.services.checkin.judge import (
    CODE_LATE_EXPIRED,
    JST,
    CheckinRejected,
    judge_checkin,
    late_delivery_expired_detail,
    load_thresholds,
    resolve_patient_for_visit,
    resolve_qr_patient,
)
from app.services.checkin.notify import (
    notify_checkin_anomalies,
    notify_checkin_late_arrival,
    notify_checkin_mismatch,
    resolve_checkin_missing,
)
from app.services.checkin.signature import (
    detail_too_large,
    discard_signature_file,
    read_signature_image,
    write_signature_file,
)
from app.services.constraint_override_notify import (
    ConstraintWarning,
    collect_constraint_warnings_for_patients,
    collect_constraint_warnings_for_staff,
    constraint_confirmation_detail,
)
from app.services.op_log_service import fmt_time, fmt_weekday, record_op
from app.services.patient_status_sync import status_since_date
from app.services.scheduling.guards import ensure_patient_schedulable, ensure_weekday_not_ng
from app.services.staff_leave import settle_leave_unassign
from app.utils.db import try_advisory_xact_lock

router = APIRouter()


def _course_fallback_condition(staff_id: UUID):
    """「主担当が空で、そのコースの担当が自分」= 自分の訪問とみなす条件 (2026-09-16).

    PC の職員スケジュールタブは primary → コース担当の順で帰属を決めるのに、スマホ
    (この router) は primary 系しか見ていなかったため、``primary_staff_id`` が NULL の
    まま作られた訪問が本人の「今日/今週」から丸ごと消えていた (調査 §7)。帰属規則を
    PC と揃えるためのフォールバック。

    **緩む方向は「自分がコース担当の訪問」だけ**: primary が入っている訪問には一切
    効かないので、他人の訪問が見えるようにはならない。

    条件は送信 CSV (``services/kaipoke/csv_builder.py``) の職員1 フォールバックと
    同じ規則に揃える (画面と送信で担当が食い違わないようにする):
      * ``manual_staff_override=True`` の訪問は「この訪問だけ担当を外した/変えた」
        意思表示なのでフォールバックしない
      * 退職・削除済み (``staff.status != 'active'`` / ``staff.deleted_at``) の
        コース担当はフォールバックに使わない (辞めた職員を担当にしない)
    """
    return and_(
        Visit.primary_staff_id.is_(None),
        Visit.manual_staff_override.is_(False),
        Visit.course_id.in_(
            select(Course.id)
            .join(Staff, Staff.id == Course.assigned_staff_id)
            .where(
                Course.assigned_staff_id == staff_id,
                Course.deleted_at.is_(None),
                Staff.deleted_at.is_(None),
                Staff.status == "active",
            )
        ),
    )


def _staff_visibility_filter(staff_id: UUID):
    """Visit が当該スタッフに見える条件 (primary/secondary/mentor または assignments).

    新人同行 (§6.4 C-1): 新人本人の「今日の訪問」「今週の予定」に同行訪問が出るよう、
    同行リンク条件 (visit 直リンク OR course リンク・live JOIN) を OR で足す。

    コース担当フォールバック (2026-09-16): ``_course_fallback_condition`` 参照。
    """
    # Note: visit_staff_assignments のサブクエリでも該当する visit を含める
    assignments_subq = select(VisitStaffAssignment.visit_id).where(
        VisitStaffAssignment.staff_id == staff_id
    )
    return or_(
        Visit.primary_staff_id == staff_id,
        Visit.secondary_staff_id == staff_id,
        Visit.mentor_staff_id == staff_id,
        Visit.id.in_(assignments_subq),
        accompaniment_visibility_condition(staff_id),
        _course_fallback_condition(staff_id),
    )


async def _course_fallback_staff_ids(db: AsyncSession, visit: Visit) -> set[UUID]:
    """``visit`` をコース担当フォールバックで見られるスタッフ id の集合 (0 or 1 件).

    一覧 (``_staff_visibility_filter``) と詳細 / 打刻の可視性判定を同じ規則に保つための
    共通ヘルパ。一覧に出るのに詳細が 404 / 打刻が 404 になる食い違いを防ぐ。
    主担当が入っている / ``manual_staff_override`` / コース未所属なら空集合
    (追加クエリも撃たない)。在籍中のスタッフに限るのも一覧と同じ。
    """
    if (
        visit is None
        or visit.primary_staff_id is not None
        or visit.manual_staff_override
        or visit.course_id is None
    ):
        return set()
    sid = await db.scalar(
        select(Course.assigned_staff_id)
        .join(Staff, Staff.id == Course.assigned_staff_id)
        .where(
            Course.id == visit.course_id,
            Course.deleted_at.is_(None),
            Course.assigned_staff_id.is_not(None),
            Staff.deleted_at.is_(None),
            Staff.status == "active",
        )
    )
    return {sid} if sid is not None else set()


async def _course_staff_names(db: AsyncSession, visits: list[Visit]) -> dict[UUID, str]:
    """主担当 NULL の訪問のコース担当名を ``course_id -> 担当者名`` で一括解決する.

    ``_serialize_visit`` の ``staff_name`` フォールバック用。一覧でも 1 クエリで済ませる
    (visit ごとにコース → スタッフを引くと N+1 になる)。該当が無ければクエリを撃たない。
    可視性 (``_course_fallback_condition``) と同じ規則 (``manual_staff_override`` 除外・
    在籍中のスタッフのみ) にする — 見えているのに名前が出ない/その逆を作らない。
    """
    course_ids = {
        v.course_id
        for v in visits
        if v is not None
        and v.primary_staff_id is None
        and not v.manual_staff_override
        and v.course_id is not None
    }
    if not course_ids:
        return {}
    rows = (
        await db.execute(
            select(Course.id, Staff.name)
            .join(Staff, Staff.id == Course.assigned_staff_id)
            .where(
                Course.id.in_(course_ids),
                Course.deleted_at.is_(None),
                Staff.deleted_at.is_(None),
                Staff.status == "active",
            )
        )
    ).all()
    return {cid: name for cid, name in rows if name is not None}


async def _course_staff_name_for(db: AsyncSession, visit: Visit) -> str | None:
    """単一 visit のコース担当名 (``_course_staff_names`` の 1 件版).

    単票レスポンス (詳細 / 作成 / 更新 / 打刻) で同じ式を書き写さないための薄いラッパ。
    """
    if visit is None or visit.course_id is None:
        return None
    return (await _course_staff_names(db, [visit])).get(visit.course_id)


async def _guard_constraint_violations(
    db,
    *,
    patient_id: UUID,
    staff_id: UUID | None = None,
    course_id: UUID | None = None,
) -> None:
    """NG スタッフ / 性別制限に触れる割当なら 422 で弾く (visits 直 API の防御).

    正典設計書: ``docs/plans/patient-ng-staff-design.md`` §7-2。

    **確認フロー (422 → acknowledge → 通知) ではなく単純 422** にする理由:
    本 router (``POST /visits`` / ``PATCH /visits/{id}`` / ``POST /visits/{id}/staff``)
    は FE 導線を持たない汎用 CRUD = 「管理者が API を直接叩く」経路であり、
    確認ダイアログを出す相手 (UI) が居ない。承認して通す意思表示は、確認フローを
    備えた業務経路 (訪問を移動 / 配置 / 提案採用) 側で行う。detail の ``code`` は
    全経路で統一し (``constraint_confirmation_required``)、将来 UI が付いたときに
    同じパーサで確認フローへ格上げできるようにしておく。

    ``staff_id`` (名指し) と ``course_id`` (コースの現担当) の両方を見る。
    同一スタッフで重複した警告は 1 件にまとめる。
    """
    warnings: list[ConstraintWarning] = []
    seen: set[tuple[str, UUID, UUID]] = set()

    def _extend(rows: list[ConstraintWarning]) -> None:
        for w in rows:
            key = (w.kind, w.patient_id, w.staff_id)
            if key in seen:
                continue
            seen.add(key)
            warnings.append(w)

    if staff_id is not None:
        _extend(
            await collect_constraint_warnings_for_staff(
                db, staff_id=staff_id, patient_ids=[patient_id]
            )
        )
    if course_id is not None:
        course = await db.scalar(
            select(Course).where(Course.id == course_id, Course.deleted_at.is_(None))
        )
        if course is not None:
            _extend(
                await collect_constraint_warnings_for_patients(
                    db, course=course, patient_ids=[patient_id]
                )
            )
    if warnings:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=constraint_confirmation_detail(warnings),
        )


async def _load_assignments(db, visit_id: UUID) -> list[dict]:
    """Load visit_staff_assignments rows for a single visit."""
    rows = (
        await db.scalars(
            select(VisitStaffAssignment).where(VisitStaffAssignment.visit_id == visit_id)
        )
    ).all()
    return [
        {
            "visit_id": r.visit_id,
            "staff_id": r.staff_id,
            "assigned_at": r.created_at,
        }
        for r in rows
    ]


def _project_latest_checkin(row: VisitCheckin) -> dict:
    """VisitCheckin 行を VisitRead.latest_checkin (CheckinRead 形) に射影する。"""
    return {
        "id": row.id,
        "kind": row.kind,
        "match_status": row.match_status,
        "distance_m": float(row.distance_m) if row.distance_m is not None else None,
        "accuracy_m": float(row.accuracy_m) if row.accuracy_m is not None else None,
        "scanned_at": row.scanned_at,
        "checkin_source": row.checkin_source,
        "reason": row.reason,
        "is_override": row.is_override,
    }


def _today_jst() -> date:
    return datetime.now(UTC).astimezone(JST).date()


def _actual_adjust_allowed(
    user: User,
    visit: Visit,
    *,
    related: bool,
    actuals: VisitActuals | None,
    window_days: int,
) -> bool:
    """``VisitRead.actual_adjust_allowed`` (設計 actual-time-adjust §6-1 の権限).

    ``related`` = このユーザーがその訪問に関わっているか (担当集合に入る、または自分が
    到着・退出を打刻した)。呼び出し側が自分の経路の可視性から決めて渡す。
    ``actuals`` = その訪問の実績 (``load_actuals`` の 1 件)。到着の読み取りが無い訪問は
    合わせる対象が無いので false。
    ``window_days`` = スタッフが合わせられる期間 (``checkin_settings``・既定 7 日)。
    """
    return can_adjust_actual_time(
        is_admin=normalize_user_role(user.role) == "admin",
        visit_date=visit.visit_date,
        deleted=visit.deleted_at is not None,
        related=related,
        today=_today_jst(),
        has_arrival_read=(
            actuals is not None
            and actuals.arrival is not None
            and actuals.arrival.checkin is not None
        ),
        window_days=window_days,
        has_manual_arrival=(
            actuals is not None and actuals.arrival is not None and actuals.arrival.manual
        ),
    )


def _manual_arrival_allowed(user: User, visit: Visit, actuals: VisitActuals | None) -> bool:
    """``VisitRead.actual_manual_arrival_allowed`` (pc-actual-time-edit-design D2).

    打刻なし (到着の実績が無い) の訪問に、管理者が到着・退出を手で入れられるか。
    """
    return can_enter_manual_arrival(
        is_admin=normalize_user_role(user.role) == "admin",
        visit_date=visit.visit_date,
        deleted=visit.deleted_at is not None,
        cancelled=visit.status == VISIT_STATUS_CANCELLED,
        has_arrival=actuals is not None and actuals.arrival is not None,
        today=_today_jst(),
    )


async def _staff_adjust_window_days(db) -> int:
    """スタッフが実績の時刻を合わせられる期間 (日・``checkin_settings``)."""
    return (await load_thresholds(db))["staff_adjust_window_days"]


def _serialize_visit(
    visit: Visit,
    assignments: list[dict] | None = None,
    actuals: VisitActuals | None = None,
    accompaniments: list[dict] | None = None,
    course_staff_name: str | None = None,
    adjust_allowed: bool = False,
    manual_arrival_allowed: bool = False,
) -> dict:
    """Project a Visit (with optional eager-loaded patient/primary_staff) into
    the VisitRead shape, including denormalized `patient_name`/`staff_name`
    and v2 ``staff_assignments`` (visit_staff_assignments).

    ``course_staff_name`` (2026-09-16): 主担当が NULL のときに表示する **コース担当名**
    (``_course_staff_names`` が一括解決したもの)。``staff_name`` の意味は「表示すべき
    担当名」であり、``primary_staff_id`` は NULL のまま返す (非破壊: DB の値を偽らない)。

    ``actuals`` (``services/checkin/actuals.load_actuals`` の 1 件): 最新の打刻
    (``latest_checkin``・生の打刻のまま) と実績時刻 (``actual_*``) はここから出す。
    実績時刻を決めるのは ``actuals.py`` だけで、ここでは ``scanned_at`` を読まない。
    渡さない呼出 (打刻と無関係な更新系) は従来どおり None / false。
    """
    latest_row = actuals.latest_checkin if actuals is not None else None
    arrival = actuals.arrival if actuals is not None else None
    departure = actuals.departure if actuals is not None else None
    data = {
        "id": visit.id,
        "patient_id": visit.patient_id,
        "primary_staff_id": visit.primary_staff_id,
        # 訪問だけ担当を変えた印。primary が空でこれが真なら「明示の担当なし」(休み設計 §3-2)。
        "manual_staff_override": bool(getattr(visit, "manual_staff_override", False)),
        "secondary_staff_id": visit.secondary_staff_id,
        "mentor_staff_id": visit.mentor_staff_id,
        "visit_date": visit.visit_date,
        "start_time": visit.start_time,
        "end_time": visit.end_time,
        "type": visit.type,
        "status": visit.status,
        "source": visit.source,
        # 予定外訪問 (adhoc-checkin 生成 / 設計 §3)。手書き dict の罠の位置:
        # 手書き dict なのでここに足さないと VisitRead の default False で潰れる。
        "is_unplanned": visit.is_unplanned,
        # 訪問単位のサービス内容上書き (migration 0078)。week_pinned と同じ罠の
        # 位置: 手書き dict なのでここに足さないと VisitRead の default None で
        # 潰れ、DB に値があっても API が null を返す。
        "kaipoke_service_override": visit.kaipoke_service_override,
        "note": visit.note,
        "kaipoke_id": visit.kaipoke_id,
        # W2-BE4 v2 fields
        "course_id": getattr(visit, "course_id", None),
        "required_staff_count": getattr(visit, "required_staff_count", 1),
        "visit_group_id": getattr(visit, "visit_group_id", None),
        "created_at": visit.created_at,
        "updated_at": visit.updated_at,
        "deleted_at": visit.deleted_at,
        "patient_name": getattr(visit.patient, "name", None) if visit.patient is not None else None,
        # 主担当が入っていればその名前。NULL のときだけコース担当名 (表示のみ) へ
        # フォールバックする。``primary_staff_id`` を見て分岐するのは、``primary_staff``
        # が eager-load されていない呼出 (lazy="noload" → 常に None) でコース担当名が
        # 誤って入り込まないようにするため。
        # 明示の担当なし (primary 空・manual 真) はコース担当名を出さない (休み設計 §3-2)。
        "staff_name": (
            (None if visit.manual_staff_override else course_staff_name)
            if visit.primary_staff_id is None
            else (
                getattr(visit.primary_staff, "name", None)
                if visit.primary_staff is not None
                else None
            )
        ),
        # 患者ジオコード (Numeric → float). モバイル QR チェックインの距離プレビュー
        # 用に非破壊で公開する. patient 未ロード / 未ジオコードは None.
        "patient_lat": (
            float(visit.patient.lat)
            if visit.patient is not None and visit.patient.lat is not None
            else None
        ),
        "patient_lng": (
            float(visit.patient.lng)
            if visit.patient is not None and visit.patient.lng is not None
            else None
        ),
        # モバイル訪問カードの性別ウォッシュ/📍住所用 (R-9)。patient 未ロードは None。
        "patient_sex": getattr(visit.patient, "sex", None) if visit.patient is not None else None,
        "patient_address": (
            getattr(visit.patient, "address", None) if visit.patient is not None else None
        ),
        # 患者ステータス (Phase 3 §3-4)。**手書き dict の罠**: week_pinned と同じ位置
        # づけで、ここに足し忘れると VisitRead の default None で潰れる。値は既に
        # eager-load 済みの Patient から取る (追加クエリを増やさない)。
        "patient_status": (
            getattr(visit.patient, "status", None) if visit.patient is not None else None
        ),
        # ステータスが今の値になった日 (JST)。FE はこの日以降の予定にだけバッジを出す。
        "patient_status_since": (
            status_since_date(visit.patient) if visit.patient is not None else None
        ),
        "staff_assignments": assignments or [],
        # QR チェックイン (Phase 1) の最新打刻. 既存呼出は None のまま (非破壊).
        "latest_checkin": (_project_latest_checkin(latest_row) if latest_row is not None else None),
        # 実績時刻 (調整後。無ければ読取時刻) と、その読取時刻・調整の有無。
        # **手書き dict の罠**: week_pinned と同じ位置づけで、ここに足し忘れると
        # VisitRead の default (None / false) で潰れる。実績なしは None
        # (no_show は実績時刻に採らない)。
        "actual_arrival_at": arrival.at if arrival is not None else None,
        "actual_departure_at": departure.at if departure is not None else None,
        "actual_arrival_read_at": arrival.read_at if arrival is not None else None,
        "actual_departure_read_at": departure.read_at if departure is not None else None,
        "actual_arrival_adjusted": arrival is not None and arrival.adjusted,
        "actual_departure_adjusted": departure is not None and departure.adjusted,
        "actual_departure_manual": departure is not None and departure.manual,
        "actual_arrival_manual": arrival is not None and arrival.manual,
        # 圏外で退避して遅れて届いた打刻の受信時刻 (遅れていなければ None)。
        "actual_arrival_late_received_at": arrival.late_received_at if arrival else None,
        "actual_departure_late_received_at": departure.late_received_at if departure else None,
        "actual_adjust_allowed": adjust_allowed,
        "actual_manual_arrival_allowed": manual_arrival_allowed,
        # サインで記録 (signature-checkin-design §5-1)。**手書き dict の罠**: ここに
        # 足し忘れると VisitRead の default None で潰れる。
        "actual_arrival_source": actuals.arrival_source if actuals is not None else None,
        "actual_departure_source": actuals.departure_source if actuals is not None else None,
        "departure_signature_id": (actuals.departure_signature_id if actuals is not None else None),
        # 同行 (非破壊追加). 一般化 決定#5 で複数名対応。``accompaniments`` が全件
        # (決定的順序)、``accompaniment`` は後方互換の先頭要素。
        # **手書き dict の罠**: week_pinned / is_unplanned と同じ位置づけで、ここに
        # 足し忘れると VisitRead の default (None / []) で潰れて DB に居るのに
        # API が返さない (過去に実際に起きた事故)。
        "accompaniments": accompaniments or [],
        "accompaniment": (accompaniments[0] if accompaniments else None),
    }
    return data


def _restrict_to_qr_capability(data: dict) -> dict:
    """QR capability (担当外) の GET レスポンスを絞り込む (設計 §4-2 / ディレクター決定).

    実績の時刻を合わせる API (``PUT`` / ``DELETE /visits/{id}/actual-time``) の応答にも
    同じ絞り込みを掛ける: 担当集合の外で「自分が打刻しただけ」のスタッフは QR なしの
    GET が 404 なので、調整 API の応答で全項目を読めてはいけない。

    「QR 所持 = 現地に居る」で正当化できるのは **その訪問を遂行するのに要る情報**
    まで。resolve v2 (§4-1) が既に開示している範囲 (患者氏名 / 時間帯 / status /
    予定担当名) と、現地判定に要る住所・座標・性別は残し、事業所の業務情報は落とす:

    * ``note`` (申し送り・業務メモ) / ``kaipoke_id`` (外部システムの識別子)
    * ``staff_assignments`` (誰が組まれているかの一覧) / ``accompaniment`` (同行者名)
    * ``latest_checkin.reason`` — ``latest_checkin`` は「この visit の最新打刻」で
      あって**自分の打刻とは限らない**。担当スタッフが書いた場所違い / 未訪問の
      理由 (自由記述) は業務メモと同質なので落とす。退出導線の判断に要る構造情報
      (``kind`` / ``scanned_at`` / ``match_status`` 等) は残す。
    * 実績時刻とその付随項目 (``actual_*``: 実績時刻・読取時刻・調整の有無・
      ``actual_adjust_allowed``) は ``latest_checkin.scanned_at`` と同質の構造情報なので
      **残す** (代行が「もう到着打刻済み / 未退出」を判断し、自分の打刻の時刻を合わせる
      導線に要る)。調整の理由 (自由記述) は ``VisitRead`` に載せていない。

    担当者本人の GET (通常の可視性で通った場合) は従来どおり全量を返す。
    """
    latest_checkin = data.get("latest_checkin")
    return {
        **data,
        "note": None,
        "kaipoke_id": None,
        "staff_assignments": [],
        "accompaniment": None,
        "accompaniments": [],
        "latest_checkin": (
            {**latest_checkin, "reason": None} if latest_checkin is not None else None
        ),
    }


def _accompaniment_payload(resolved: list[AccompanimentEntry] | None) -> list[dict]:
    """resolve_accompaniment_by_visit のエントリ列を VisitRead.accompaniments 形へ.

    順序は解決側が保証する決定的順序 (support 優先 → 名前昇順) をそのまま保つ。
    先頭が後方互換の単数 ``accompaniment`` になるので、並べ替えてはいけない。
    """
    if not resolved:
        return []
    return [e.to_payload() for e in resolved]


@router.get("", response_model=list[VisitRead], summary="List visits")
async def list_visits(
    db: DbDep,
    user: CurrentActiveUser,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    week_start: Annotated[
        date | None, Query(description="Inclusive start date (yyyy-MM-dd)")
    ] = None,
    week_end: Annotated[date | None, Query(description="Inclusive end date (yyyy-MM-dd)")] = None,
    staff_id: Annotated[
        UUID | None,
        Query(description="Filter to visits where this staff is primary/secondary/mentor"),
    ] = None,
    course_id: Annotated[
        UUID | None,
        Query(description="Filter to visits in this course (W2-BE4)"),
    ] = None,
    patient_id: Annotated[
        UUID | None,
        Query(
            description=(
                "Filter to visits for a single patient. Wave Next 1 H3: "
                "PatientScheduleDetailDialog で当該患者の今週分のみ取得する用途."
            ),
        ),
    ] = None,
) -> list[dict]:
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")

    stmt = (
        select(Visit)
        # 削除済み (soft-delete) 患者の訪問は返さない。患者を消しても visits は
        # 残るため、盤面 / プールが死んだ patient_id を掴み続け、その id で
        # ``GET /patients/{id}/fixed-visits`` を撃って 404 が量産されていた
        # (PO 報告 2026-08-23)。入口 (この一覧) で塞ぐのが単一ソース。
        .join(Patient, Patient.id == Visit.patient_id)
        .where(Visit.deleted_at.is_(None), Patient.deleted_at.is_(None))
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    # Determine the effective staff filter:
    #   - 全員分を読めない人: always force-narrow to the caller's own staff_id
    #     (ignore any client-supplied value to prevent cross-staff peeking).
    #   - 全員分を読める人 (can_view_all・2026-12-20 から一般も): honor the optional
    #     `staff_id` query for the mobile "my visits" view; without it they see everyone.
    if not can_view_all(user):
        if user.staff_id is None:
            return []
        stmt = stmt.where(_staff_visibility_filter(user.staff_id))
    elif staff_id is not None:
        stmt = stmt.where(_staff_visibility_filter(staff_id))
    if week_start is not None:
        stmt = stmt.where(Visit.visit_date >= week_start)
    if week_end is not None:
        stmt = stmt.where(Visit.visit_date <= week_end)
    if course_id is not None:
        stmt = stmt.where(Visit.course_id == course_id)
    if patient_id is not None:
        stmt = stmt.where(Visit.patient_id == patient_id)
    stmt = stmt.order_by(Visit.visit_date, Visit.start_time).limit(limit).offset(offset)
    rows = (await db.scalars(stmt)).all()
    # Bulk-load assignments for the listed visits in a single query
    visit_ids = [v.id for v in rows]
    assignments_by_visit: dict[UUID, list[dict]] = {vid: [] for vid in visit_ids}
    if visit_ids:
        asn_rows = (
            await db.scalars(
                select(VisitStaffAssignment).where(VisitStaffAssignment.visit_id.in_(visit_ids))
            )
        ).all()
        for a in asn_rows:
            assignments_by_visit.setdefault(a.visit_id, []).append(
                {
                    "visit_id": a.visit_id,
                    "staff_id": a.staff_id,
                    "assigned_at": a.created_at,
                }
            )
    # 実績 (最新打刻 + 実績時刻) をまとめて引き (N+1 回避)、各 visit に紐付ける。
    # GET /visits/{id} との契約対称性のため一覧でも latest_checkin を返す (QR チェックイン)。
    actuals_by_visit = await load_actuals(db, visit_ids)
    # staff ロールの一覧は可視性 (= 担当集合) で絞ってあるので、どの行も「関わっている」。
    # admin は ``related`` に依らず合わせられる。
    # 新人同行 (§6.4): 訪問群の同行者を 1 度に解決し、各 visit に非破壊で載せる。
    accompaniment_by_visit = await resolve_accompaniment_by_visit(db, list(rows))
    # 主担当 NULL の訪問の表示担当名 (コース担当) を 1 クエリで解決する (N+1 回避)。
    course_staff_names = await _course_staff_names(db, list(rows))
    window_days = await _staff_adjust_window_days(db)
    return [
        _serialize_visit(
            v,
            assignments=assignments_by_visit.get(v.id, []),
            actuals=actuals_by_visit.get(v.id),
            accompaniments=_accompaniment_payload(accompaniment_by_visit.get(v.id)),
            course_staff_name=course_staff_names.get(v.course_id),
            adjust_allowed=_actual_adjust_allowed(
                user,
                v,
                related=True,
                actuals=actuals_by_visit.get(v.id),
                window_days=window_days,
            ),
            manual_arrival_allowed=_manual_arrival_allowed(user, v, actuals_by_visit.get(v.id)),
        )
        for v in rows
    ]


@router.get(
    "/resolve-qr/{token}",
    response_model=QrResolveRead,
    summary="QR トークン → 本日の担当 visit 解決 (汎用カメラ・ディープリンク用)",
)
async def resolve_qr_visits(
    token: str,
    db: DbDep,
    user: CurrentActiveUser,
) -> dict:
    """`/q/{token}` ランディングページの遷移先解決 (v2 = 凍結コントラクト 2026-08-16)。

    正典設計書: ``docs/plans/qr-open-checkin-design.md`` §4-1。

    患者宅 QR を標準カメラ / Chrome で読むと `/q/{token}` へ遷移するため、FE は
    本 API でトークンを「本日 (JST) のその患者の visit」へ解決し、担当なら訪問
    詳細 (`/m/today/{visitId}`)、担当外なら代行 / 予定外の選択画面へ進む。

    - 認可は打刻 (`_load_visit_for_checkin`) と同方針: admin/staff かつ
      staff 紐付け必須 (未紐付けは打刻者を確定できないため 403)。
    - トークン解決は判定 (`_resolve_patient`) と同ルール: 未知 = 404 /
      失効 (ローテ済) = 410。visit 文脈が無いので 410 の案内は氏名を出さない。
    - **候補は当日 (JST)・未削除・取消以外の全件** (v1 の「自分の担当のみ」は
      撤廃)。担当かどうかは ``is_mine`` で返す。担当外に患者氏名・予定スタッフ名を
      開示するのは「QR 所持 = 現地に居る」を認可の鍵とする決定#1 による
      (誤った利用者への記録を防ぐ確認表示に氏名が必須)。
    """
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")
    staff_id = user.staff_id
    if staff_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not linked to a staff record",
        )

    patient = await resolve_qr_patient(db, token)

    today_jst = datetime.now(UTC).astimezone(JST).date()
    rows = (
        await db.scalars(
            select(Visit)
            .where(
                Visit.patient_id == patient.id,
                Visit.visit_date == today_jst,
                Visit.deleted_at.is_(None),
                Visit.status != VISIT_STATUS_CANCELLED,
            )
            .options(selectinload(Visit.primary_staff))
            .order_by(Visit.start_time)
        )
    ).all()

    # is_mine は既存の可視性条件をそのまま再利用する (担当集合の定義を二重に
    # 書かない)。候補 id に絞った 1 クエリで解決する。
    mine: set[UUID] = set()
    if rows:
        mine = set(
            (
                await db.scalars(
                    select(Visit.id).where(
                        Visit.id.in_([v.id for v in rows]),
                        _staff_visibility_filter(staff_id),
                    )
                )
            ).all()
        )

    # 予定スタッフ名も一覧 / 詳細と同じ規則にする: 主担当 NULL の訪問はコース担当名を
    # 出す (出さないと「予定 未割当」に見え、現地で代行打刻を選ばせてしまう)。
    course_staff_names = await _course_staff_names(db, list(rows))

    return {
        "patient_name": patient.name,
        "candidates": [
            {
                "visit_id": v.id,
                "start_time": v.start_time,
                "end_time": v.end_time,
                "status": v.status,
                "planned_staff_name": (
                    getattr(v.primary_staff, "name", None)
                    if v.primary_staff is not None
                    else (
                        None
                        if v.primary_staff_id is not None or v.manual_staff_override
                        else course_staff_names.get(v.course_id)
                    )
                ),
                "is_mine": v.id in mine,
                "is_unplanned": v.is_unplanned,
            }
            for v in rows
        ],
    }


@router.get("/{visit_id}", response_model=VisitRead, summary="Get visit by id")
async def get_visit(
    visit_id: UUID,
    db: DbDep,
    user: CurrentActiveUser,
    qr_token: Annotated[
        str | None,
        Query(
            description=(
                "患者宅 QR のトークン (後方互換)。``X-QR-Token`` ヘッダを推奨。"
                "担当外でも**この visit の患者**に解決できれば 200 を返す "
                "(QR capability 分岐・設計 §4-2)。代行打刻の訪問詳細表示用。"
            ),
        ),
    ] = None,
    x_qr_token: Annotated[
        str | None,
        Header(
            alias="X-QR-Token",
            description=(
                "患者宅 QR のトークン (推奨)。クエリだとアクセスログ / Referer に "
                "トークンが残るため、ヘッダ指定を優先する。"
            ),
        ),
    ] = None,
) -> dict:
    """訪問詳細を返す。

    QR capability 分岐 (設計 ``docs/plans/qr-open-checkin-design.md`` §4-2):
    トークン (``X-QR-Token`` ヘッダ優先・``?qr_token=`` も後方互換で受理) が
    この visit の患者に解決できれば、担当外スタッフでも 200 を返す (代行打刻の
    詳細画面を打刻経路と同じ認可で一本化する)。トークン無しの担当外は従来どおり
    404 (存在秘匿)。

    **GET は失敗も 404 に丸める**: 通常の可視性で見えない visit に対しては、
    トークンが別患者 (409) / 失効 (410) でも 404 を返す。さもないと担当外が
    任意の visit_id にトークンを添えるだけで「その ID の visit は実在する」を
    引き出せてしまい、存在秘匿 (決定#1) が崩れる。打刻 (checkin / checkout) は
    現地で読んだ QR の誤りをスタッフに伝える必要があるため 409 / 410 のまま。

    **capability 経由 (担当外) のレスポンスは絞り込む**: 現地に居る前提で正当な
    範囲 (患者氏名 / 住所 / 座標 / 性別 / 時間帯 / status / 予定担当名 = resolve v2
    で既に開示済みの範囲) は返すが、業務メモ (``note``) / カイポケ ID /
    担当者一覧 / 同行者名 / 打刻理由 (``latest_checkin.reason``) は落とす。
    """
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")

    # ヘッダ優先 (トークンの露出面を減らす)。
    effective_qr_token = x_qr_token or qr_token

    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id, Visit.deleted_at.is_(None))
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    assignments = await _load_assignments(db, visit.id)

    # capability (QR) だけで通ったか = 担当外の閲覧か。true なら projection を絞る。
    via_qr_capability = False
    # 担当集合 (担当・同行・コース担当) に入っているか。admin は従来どおり関わる扱い。
    # 全員分を読める一般 (can_view_all・2026-12-20) は担当外でも 404 にしないが、
    # 「合わせる」の可否 (related) は担当集合か自分の打刻で決める (書き込みは広げない)。
    assigned_or_linked = True
    if user.role == "staff":
        visible = False
        if user.staff_id is not None:
            # Visibility: primary/secondary/mentor staff OR a visit_staff_assignments row
            assigned_staff_ids = {a["staff_id"] for a in assignments}
            visible = user.staff_id in (
                {visit.primary_staff_id, visit.secondary_staff_id, visit.mentor_staff_id}
                | assigned_staff_ids
            )
            # 新人同行 (§6.4 C-1): 同行リンク (visit 直リンク OR course リンク) も可視に
            # 含める (漏れると新人がカードをタップした瞬間 404)。
            if not visible:
                visible = await is_accompaniment_visit_for_staff(
                    db, visit_id=visit.id, course_id=visit.course_id, staff_id=user.staff_id
                )
            # コース担当フォールバック (2026-09-16): 一覧 (_staff_visibility_filter) と
            # 同じ規則。ここに足さないとカードには出るのにタップで 404 になる。
            if not visible:
                visible = user.staff_id in await _course_fallback_staff_ids(db, visit)
        assigned_or_linked = visible
        if not visible and can_view_all(user):
            visible = True
        if user.staff_id is None and not visible:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        # QR capability (§4-2): 現地 QR を持っていれば担当外でも詳細を返す。
        # 解決失敗 (別患者 409 / 失効 410) は **GET に限り 404 へ丸める**: 元々
        # 見えない visit なので、エラーコードの差から存在を推測させない。
        # 全員分を読める人は上で見えているので、ここを通らず絞り込みもしない。
        if not visible:
            try:
                visible = via_qr_capability = await _qr_capability_allows(
                    db, visit, effective_qr_token
                )
            except HTTPException as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Not found"
                ) from exc
        if not visible:
            # Hide existence from non-assigned staff.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    actuals = (await load_actuals(db, [visit.id])).get(visit.id)
    accompaniment_by_visit = await resolve_accompaniment_by_visit(db, [visit])
    # 担当集合の外 (QR capability・全員分の閲覧) は、自分がこの訪問を打刻していれば合わせられる。
    related = (assigned_or_linked and not via_qr_capability) or (
        actuals is not None and user.staff_id in actuals.checkin_staff_ids
    )
    payload = _serialize_visit(
        visit,
        assignments=assignments,
        actuals=actuals,
        accompaniments=_accompaniment_payload(accompaniment_by_visit.get(visit.id)),
        course_staff_name=await _course_staff_name_for(db, visit),
        adjust_allowed=_actual_adjust_allowed(
            user,
            visit,
            related=related,
            actuals=actuals,
            window_days=await _staff_adjust_window_days(db),
        ),
        manual_arrival_allowed=_manual_arrival_allowed(user, visit, actuals),
    )
    if via_qr_capability:
        payload = _restrict_to_qr_capability(payload)
    return payload


@router.post(
    "",
    response_model=VisitRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create visit",
)
async def create_visit(
    payload: VisitCreate,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict:
    # 入口ガード (Phase 2・設計 §7-3(d)): 非稼働患者は 422 `patient_not_active`.
    _patient = await ensure_patient_schedulable(db, payload.patient_id)
    # NG 曜日 (PO 決定 2026-10-30): NG 曜日の日付に訪問を作るのは 422.
    ensure_weekday_not_ng(_patient, payload.visit_date.weekday())
    # NG スタッフ / 性別制限 (§7-2): 作成時に担当 / コースが指定されていれば検査する。
    await _guard_constraint_violations(
        db,
        patient_id=payload.patient_id,
        staff_id=payload.primary_staff_id,
        course_id=payload.course_id,
    )
    visit = Visit(**payload.model_dump())
    db.add(visit)
    try:
        await db.flush()
        # 休み設計 §4-2: 訪問を作る処理の最後の共通の後始末 (休む人の休みの時間帯 → 担当なし)。
        await settle_leave_unassign(db, dates=[visit.visit_date])
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        msg = str(exc).lower()
        if "unique" in msg or "duplicate" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Conflict: duplicate value"
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Validation error: invalid foreign key",
        ) from exc
    # Reload with relationships for the response.
    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit.id)
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    assignments = await _load_assignments(db, visit.id)
    return _serialize_visit(
        visit,
        assignments=assignments,
        course_staff_name=await _course_staff_name_for(db, visit),
    )


@router.patch("/{visit_id}", response_model=VisitRead, summary="Update visit")
async def update_visit(
    visit_id: UUID,
    payload: VisitUpdate,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict:
    visit = await db.scalar(select(Visit).where(Visit.id == visit_id, Visit.deleted_at.is_(None)))
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    changes = payload.model_dump(exclude_unset=True)
    # 入口ガード (Phase 2・設計 §7-3(d)) その 1: **患者の付け替え**は「その患者を
    # 予定に入れる」操作なので、移す先が非稼働なら 422。同一患者への PATCH
    # (担当変更・メモ等) は非稼働でも通す — 残骸の手当てを塞がないため。
    if changes.get("patient_id") is not None and changes["patient_id"] != visit.patient_id:
        await ensure_patient_schedulable(db, changes["patient_id"])

    # NG 曜日 (PO 決定 2026-10-30): 日付を別の曜日へ動かす / 患者を付け替えるとき、
    # 変更後の曜日が変更後の患者の NG 曜日なら 422 (同じ曜日の中の変更は通す).
    _new_date = changes.get("visit_date") or visit.visit_date
    _new_pid = changes.get("patient_id") or visit.patient_id
    if _new_date != visit.visit_date or _new_pid != visit.patient_id:
        _ng_patient = await db.scalar(select(Patient).where(Patient.id == _new_pid))
        if _ng_patient is not None:
            ensure_weekday_not_ng(
                _ng_patient,
                _new_date.weekday(),
                from_weekday=(visit.visit_date.weekday() if _new_pid == visit.patient_id else None),
            )

    # その 2: **ステータス連動の取消を PATCH で planned へ戻させない**。
    # 正しい戻し方はステータスを稼働中にすること (型から再生成される)。
    #
    # 対象は 'status_cancel' **だけ**。'manual_cancel' (今週だけ取消) は除く:
    #   - 元に戻す正規手段が既にある (cancel-visit の cancel=false → 'manual_week' /
    #     ツールバーの undo) 通常操作で、患者ステータスとは無関係。
    #   - 下のメッセージ (「ステータス連動で取消された」) が事実に反する。
    #   - 本 Phase の関心外 (week-cockpit D1 の挙動を変えてしまう)。
    if (
        visit.source == VISIT_SOURCE_STATUS_CANCEL
        and changes.get("status") == VISIT_STATUS_PLANNED
        and visit.status != VISIT_STATUS_PLANNED
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="ステータス連動で取消された予定は稼働中に戻してください",
        )

    # NG スタッフ / 性別制限 (§7-2): 担当 (primary_staff_id) かコース (course_id) が
    # **変わるとき**だけ検査する (無関係なフィールドの更新で既存の割当を蒸し返さない)。
    # 患者の付け替えも同時に来た場合は変更後の患者で見る。
    _eff_patient_id = changes.get("patient_id") or visit.patient_id
    _new_staff_id = (
        changes["primary_staff_id"]
        if "primary_staff_id" in changes and changes["primary_staff_id"] != visit.primary_staff_id
        else None
    )
    _new_course_id = (
        changes["course_id"]
        if "course_id" in changes and changes["course_id"] != visit.course_id
        else None
    )
    if _new_staff_id is not None or _new_course_id is not None:
        await _guard_constraint_violations(
            db,
            patient_id=_eff_patient_id,
            staff_id=_new_staff_id,
            course_id=_new_course_id,
        )

    for field, value in changes.items():
        setattr(visit, field, value)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        msg = str(exc).lower()
        if "unique" in msg or "duplicate" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Conflict: duplicate value"
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Validation error: invalid foreign key",
        ) from exc
    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id)
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    assignments = await _load_assignments(db, visit.id)
    return _serialize_visit(
        visit,
        assignments=assignments,
        course_staff_name=await _course_staff_name_for(db, visit),
    )


@router.delete(
    "/{visit_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete visit (admin / manager)",
)
async def delete_visit(
    visit_id: UUID,
    db: DbDep,
    current_user: Annotated[User, Depends(require_role("admin"))],
    cascade_fixed_visit: Annotated[
        bool,
        Query(
            description=(
                "【廃止・週空間 Phase B】true を渡すと 422。週の訪問削除がマスタ (PFV) を"
                "物理削除する経路は封鎖された (weekly-space-design.md §6-#1)。"
                "型の削除は PUT /patients/{id}/fixed-visits で行うこと。"
            ),
        ),
    ] = False,
    cascade_partner: Annotated[
        bool,
        Query(
            description=(
                "True (default): 同 visit_group_id を持つペア visit "
                "(2 名体制対応の partner visit) も同時に soft-delete する "
                "(W37 Phase 2-A)。False: 当該 visit のみ片方削除する."
            ),
        ),
    ] = True,
    op_group_id: Annotated[
        UUID | None,
        Query(
            description="操作グループ ID（Wave U-3 undo/redo）。FE が DnD の delete+place に同値を送る。省略で自動発行。",
        ),
    ] = None,
) -> None:
    """visit を soft-delete する.

    W18 Codex-fix 重大-1: RBAC を admin / manager に拡張.

    **cascade_fixed_visit は廃止 (週空間 Phase B・weekly-space-design.md §6-#1)**:
    「今週の 1 件を消す」操作がマスタ (PFV) を物理削除するのは週空間の憲法
    (週の操作はマスタを変更しない) 違反の最危険経路だった。FE の現行コードに
    true の呼び出しは存在しない (旧 B-5 DnD フローの残骸)。旧クライアントが
    true を送ってきた場合は黙殺せず 422 で明示的に拒否する (サイレントに
    セマンティクスが変わるより安全)。型の削除は患者詳細の固定枠編集
    (PUT /patients/{id}/fixed-visits) で行うこと。

    W37 Phase 2-A: ``cascade_partner=true`` (default) のとき、当該 visit と
    同じ ``visit_group_id`` を持つ partner visit (2 名体制ペア) も同時に
    soft-delete する. 「2 名はペアで削除」が標準フロー. 入力ミスで片方だけ
    消したいケースは ``cascade_partner=false`` で対応.
    """
    # 週空間 Phase B: マスタ漏れ道の封鎖 (存在チェックより先 = 意図の拒否が最優先)。
    if cascade_fixed_visit:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "cascade_fixed_visit は廃止されました。今週の訪問削除は毎週の型 (固定枠) に"
                "影響しません。型を消す場合は患者詳細の固定訪問スケジュールから行ってください"
            ),
        )

    visit = await db.scalar(select(Visit).where(Visit.id == visit_id, Visit.deleted_at.is_(None)))
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    # ----- W37 Phase 2-A: partner visit の同時 soft-delete -----
    # visit_group_id が NULL の場合 (1 名体制) は cascade_partner の値に依らず
    # no-op (partner はそもそも存在しない).
    partner_visits: list[Visit] = []
    if cascade_partner and visit.visit_group_id is not None:
        partner_rows = (
            await db.scalars(
                select(Visit).where(
                    Visit.visit_group_id == visit.visit_group_id,
                    Visit.id != visit.id,
                    Visit.deleted_at.is_(None),
                )
            )
        ).all()
        partner_visits = list(partner_rows)

    # PO 決定 (2026-08-09): 完全固定 (旧 pinned) の 422 ブロックは撤廃。
    # 完全固定の意味は「エンジンが動かさない」であり、人手の削除は常に正当。
    # FE 側が「これは完全固定です」の確認を出したうえで到達する。
    # (旧 cascade_fixed_visit の PFV 物理削除はここにあったが Phase B で封鎖済み)

    # Wave U-3: op_log 用データを commit 前に確保
    _op_patient_id = visit.patient_id
    _op_visit_date = visit.visit_date
    _op_start_time = visit.start_time
    _op_all_visit_ids = [str(visit.id)] + [str(pv.id) for pv in partner_visits]

    # 当該 visit を soft-delete.
    visit.deleted_at = func.now()
    # partner visits も soft-delete (W37 Phase 2-A).
    for pv in partner_visits:
        pv.deleted_at = func.now()
    await db.commit()

    # Wave U-3: 操作ジャーナルに記録（ベストエフォート）
    _wd = _op_visit_date.weekday()
    _label = f"訪問を削除（{fmt_weekday(_wd)}{fmt_time(_op_start_time)}）"
    await record_op(
        db,
        user_id=current_user.id,
        iso_year=_op_visit_date.isocalendar()[0],
        iso_week=_op_visit_date.isocalendar()[1],
        op_group_id=op_group_id,
        op_kind="delete_visit",
        label=_label,
        forward_payload={"op": "soft_delete_visits", "visit_ids": _op_all_visit_ids},
        inverse_payload={"op": "restore_visits", "visit_ids": _op_all_visit_ids},
    )
    await db.commit()

    return None


# ---------------------------------------------------------------------------
# W2-BE4: visit_staff_assignments operations (API 契約 §5.4 / §5.5)
# ---------------------------------------------------------------------------


class VisitStaffAddRequest(BaseModel):
    """``POST /visits/{id}/staff`` リクエスト."""

    model_config = ConfigDict(extra="forbid")

    staff_id: UUID


@router.post(
    "/{visit_id}/staff",
    response_model=VisitRead,
    status_code=status.HTTP_201_CREATED,
    summary="Add staff to visit (visit_staff_assignments) — W2-BE4",
)
async def add_visit_staff(
    visit_id: UUID,
    payload: VisitStaffAddRequest,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict:
    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id, Visit.deleted_at.is_(None))
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    # NG スタッフ / 性別制限 (§7-2): 当該 visit の患者に対して NG / 性別制限外の
    # スタッフを足そうとしていれば 422 (書き込み前)。
    await _guard_constraint_violations(db, patient_id=visit.patient_id, staff_id=payload.staff_id)

    assignment = VisitStaffAssignment(visit_id=visit_id, staff_id=payload.staff_id)
    db.add(assignment)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        msg = str(exc).lower()
        if "unique" in msg or "duplicate" in msg or "primary" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Conflict: staff already assigned to this visit",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Validation error: invalid foreign key",
        ) from exc

    assignments = await _load_assignments(db, visit_id)
    return _serialize_visit(
        visit,
        assignments=assignments,
        course_staff_name=await _course_staff_name_for(db, visit),
    )


@router.delete(
    "/{visit_id}/staff/{staff_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove staff from visit (visit_staff_assignments) — W2-BE4",
)
async def remove_visit_staff(
    visit_id: UUID,
    staff_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> None:
    # 確認: visit が存在するか
    visit = await db.scalar(select(Visit).where(Visit.id == visit_id, Visit.deleted_at.is_(None)))
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Visit not found")

    # 既存 assignment を削除. 該当行が無い場合は 404
    # 先に存在チェックしてから削除する (SQLAlchemy 2.0 の Result では rowcount が
    # 利用できない方言があるため)
    existing = await db.scalar(
        select(VisitStaffAssignment).where(
            VisitStaffAssignment.visit_id == visit_id,
            VisitStaffAssignment.staff_id == staff_id,
        )
    )
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assignment not found",
        )
    await db.execute(
        delete(VisitStaffAssignment).where(
            VisitStaffAssignment.visit_id == visit_id,
            VisitStaffAssignment.staff_id == staff_id,
        )
    )
    await db.commit()
    return None


# ---------------------------------------------------------------------------
# QR 訪問チェックイン (Phase 1) — checkin / checkout / no-show
#
# staff が自分の visit に対して到着 / 退出 / 未訪問を打刻する。判定 (距離・
# match_status) は ``app.services.checkin.judge`` がサーバ側で確定する。返却は
# 既存 GET /visits/{id} と同形 (VisitRead) で、最新打刻を ``latest_checkin`` に
# 非破壊で載せる (フロント me.ts の MyVisit を壊さない / 設計 R1・R7)。
# ---------------------------------------------------------------------------


def _require_staff_actor(user: User) -> UUID:
    """打刻者 (staff) を確定する。admin/staff かつ staff 紐付け必須 (設計 §2-1)."""
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")
    if user.staff_id is None:
        # User に staff 未紐付け → 打刻者を確定できない。
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not linked to a staff record",
        )
    return user.staff_id


async def _qr_capability_allows(db, visit: Visit, qr_token: str | None) -> bool:
    """QR capability 分岐: トークンが**この visit の患者**に解決できれば通す。

    正典設計書 ``docs/plans/qr-open-checkin-design.md`` §4-2。担当外でも
    「現地の QR を持っている」= 現地証明を認可の鍵とする (決定#1)。判定は判定側の
    ``_resolve_patient`` に丸ごと委ね、未知 = 404 / 失効 = 410 / 別患者 = 409 の
    エラー意味論を打刻経路と 1 本に保つ。``qr_token`` 無しは False = 担当外は
    従来どおり 404 (決定#6 の「担当外は QR 必須」をサーバ側で強制)。
    """
    if not qr_token:
        return False
    await resolve_patient_for_visit(db, visit, qr_token)
    return True


async def _load_visit_for_checkin(
    db, visit_id: UUID, user: User, *, qr_token: str | None = None
) -> tuple[Visit, UUID]:
    """打刻用に visit をロードし、呼び出し元が「自分の visit」か検証する。

    visit ガード (削除 / 取消 / 当日) は judge が行うため、ここでは
    ``deleted_at`` でフィルタしない (削除済みは judge が 409 を返す)。
    可視性 (担当外) は存在を秘匿するため 404 とする (既存 get_visit と同方針)。

    可視性判定を ``_staff_visibility_filter`` (WHERE 句) で直接絞らず、visit を
    無条件にロードしてから Python 側で担当判定するのは意図的:
      - 担当外 (visibility NG) は 404 で「存在を秘匿」したいが、
      - 削除済み / 取消 / 当日外 (= 担当はしている) は judge が 409 を返す必要がある。
    フィルタで一括に弾くと、削除済み visit が「行なし」となり 409 ではなく 404 に
    潰れてしまい、この 409 と 404 の区別が付かなくなる。両者を分けるため visit を
    取得後に Python で可視性のみ判定し、deleted/cancelled/当日外は judge に委ねる。

    ``qr_token`` (代行打刻・設計 §4-2) が渡された場合は、可視でなくてもトークンが
    この visit の患者に解決できれば通す (QR capability 分岐)。no-show は担当専用の
    ままにするため、この引数を渡さない。

    検証済みの ``(visit, staff_id)`` を返す (``staff_id`` は非 NULL を保証)。
    """
    staff_id = _require_staff_actor(user)

    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id)
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    assignments = await _load_assignments(db, visit.id)
    assigned_staff_ids = {a["staff_id"] for a in assignments}
    visible = staff_id in (
        {visit.primary_staff_id, visit.secondary_staff_id, visit.mentor_staff_id}
        | assigned_staff_ids
    )
    # 新人同行 (§6.4 C-1): 同行リンクも可視に含める。新人は自分の ID でチェックイン
    # 可能 (カイポケ上も正規 2 人目扱いのため打刻も本人が行う設計判断)。judge_checkin は
    # 渡された staff_id で VisitCheckin を記録するのみで「担当≠打刻者」を警告する経路は
    # 無いため、同行者打刻はそのまま正当な打刻として扱われる (別途の抑止は不要)。
    if not visible:
        visible = await is_accompaniment_visit_for_staff(
            db, visit_id=visit.id, course_id=visit.course_id, staff_id=staff_id
        )
    # コース担当フォールバック (2026-09-16): 一覧・詳細と同じ規則。ここに足さないと
    # 「スマホに出るのに打刻だけ 404」になる。
    if not visible:
        visible = staff_id in await _course_fallback_staff_ids(db, visit)
    # 代行打刻 (§4-2): 担当外でも現地 QR を持っていれば通す。
    if not visible:
        visible = await _qr_capability_allows(db, visit, qr_token)
    if not visible:
        # 担当外には存在を秘匿する。
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return visit, staff_id


async def _checkin_response(db, visit_id: UUID, user: User, *, restricted: bool = False) -> dict:
    """打刻後の visit を GET /visits/{id} と同形で組み立てる (latest_checkin 付き).

    呼び出し元 (打刻・未訪問・実績の時刻を合わせる) はどれも、``user`` がその訪問に
    関わっていること (担当集合 / 自分が打刻した / admin) を検証済みなので、
    ``actual_adjust_allowed`` は ``related=True`` で判定する (残るのは期間の条件と
    到着の読み取りの有無だけ)。

    ``restricted=True`` は応答を ``_restrict_to_qr_capability`` で絞る (担当集合の外で
    「自分が打刻しただけ」のスタッフが実績の時刻を合わせたとき)。
    """
    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id)
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    assignments = await _load_assignments(db, visit_id)
    actuals = (await load_actuals(db, [visit_id])).get(visit_id)
    accompaniment_by_visit = await resolve_accompaniment_by_visit(db, [visit])
    payload = _serialize_visit(
        visit,
        assignments=assignments,
        actuals=actuals,
        accompaniments=_accompaniment_payload(accompaniment_by_visit.get(visit_id)),
        course_staff_name=await _course_staff_name_for(db, visit),
        adjust_allowed=_actual_adjust_allowed(
            user,
            visit,
            related=True,
            actuals=actuals,
            window_days=await _staff_adjust_window_days(db),
        ),
        manual_arrival_allowed=_manual_arrival_allowed(user, visit, actuals),
    )
    return _restrict_to_qr_capability(payload) if restricted else payload


@router.post(
    "/{visit_id}/checkin",
    response_model=VisitRead,
    summary="QR チェックイン (到着) — staff (自分の visit)",
)
async def checkin_visit(
    visit_id: UUID,
    payload: CheckinCreate,
    db: DbDep,
    user: CurrentActiveUser,
    request: Request,
) -> dict:
    # 代行打刻 (§4-2): 担当外でも現地 QR を持っていれば通す。
    visit, staff_id = await _load_visit_for_checkin(db, visit_id, user, qr_token=payload.qr_token)
    now = datetime.now(UTC)
    checkin = await judge_checkin(db, visit, staff_id, payload, "arrival", now=now)
    # status 退行ガード: 既に completed の visit に再 checkin しても completed の
    # まま据え置く (in_progress へ巻き戻さない)。planned / in_progress のときのみ
    # in_progress へ進める。checkin 行 (append-only) は status に依らず記録される。
    if visit.status in (VISIT_STATUS_PLANNED, VISIT_STATUS_IN_PROGRESS):
        visit.status = VISIT_STATUS_IN_PROGRESS
    # Phase 5-2: 場所違い (mismatch) は admin/manager へイベント駆動で冪等通知する
    # (同一 transaction で add し、下の commit で一括永続化)。
    await notify_checkin_mismatch(db, visit=visit, checkin=checkin)
    # QR 打刻の開放 (§4-4): 代行 / 予定外 / NG 交差も同じ形で冪等通知する
    # (記録は止めない = 決定#5。気づきは通知とモニターで担保する)。
    await notify_checkin_anomalies(db, visit=visit, checkin=checkin)
    # 遅刻→到着で cron 生成済みの「未訪問」通知が残らないよう、到着記録と同一
    # transaction で当該 visit の missing 通知を解消する (全ユーザー分削除)。
    await resolve_checkin_missing(db, visit.id)
    # 前日以前の訪問へ遅れて届いた到着は、消した「未訪問」の代わりに「到着が遅れて
    # 届きました」を管理者へ残す (黙って消さない・checkin-late-delivery-design §5)。
    await notify_checkin_late_arrival(db, visit=visit, checkin=checkin)
    # その場で合わせた時刻の同梱 (§6-2)。不備があっても打刻は必ず記録する。
    await apply_bundled_adjustment(
        db,
        visit=visit,
        kind="arrival",
        adjusted_time=payload.adjusted_time,
        reason_code=payload.adjust_reason_code,
        actor=user,
        now=now,
        audit_meta=_adjust_audit_meta(request, user),
    )
    await db.commit()
    return await _checkin_response(db, visit_id, user)


@router.post(
    "/{visit_id}/checkout",
    response_model=VisitRead,
    summary="QR チェックアウト (退出) — staff (自分の visit)",
)
async def checkout_visit(
    visit_id: UUID,
    payload: CheckinCreate,
    db: DbDep,
    user: CurrentActiveUser,
    request: Request,
) -> dict:
    # 代行の退出も QR 再スキャン (§4-2「退出は改めて現地で読む」) で通す。
    visit, staff_id = await _load_visit_for_checkin(db, visit_id, user, qr_token=payload.qr_token)
    now = datetime.now(UTC)
    checkin = await judge_checkin(db, visit, staff_id, payload, "departure", now=now)
    visit.status = VISIT_STATUS_COMPLETED
    # 予定外訪問 (§3) の end_time は生成時の暫定値。退出打刻で実退出時刻 (= 読取時刻・
    # 設計 actual-time-adjust §3) へ更新する (滞在時間・モニターのバー長を実績に
    # 合わせる)。開始以前へ巻き戻る値は採らない。
    if visit.is_unplanned:
        actual_end = _as_jst_time(checkin_read_at(checkin, visit.visit_date))
        if actual_end > visit.start_time:
            visit.end_time = actual_end
    # 到着は担当本人・退出だけ代行が押した場合でも代行 / NG 交差に気づけるよう、
    # 退出経路でも通知する (reference_id = visit.id で冪等なので、到着時に通知済み
    # なら重複しない)。
    await notify_checkin_anomalies(db, visit=visit, checkin=checkin)
    # その場で合わせた時刻の同梱 (§6-2)。不備があっても打刻は必ず記録する。
    await apply_bundled_adjustment(
        db,
        visit=visit,
        kind="departure",
        adjusted_time=payload.adjusted_time,
        reason_code=payload.adjust_reason_code,
        actor=user,
        now=now,
        audit_meta=_adjust_audit_meta(request, user),
    )
    await db.commit()
    return await _checkin_response(db, visit_id, user)


# ---------------------------------------------------------------------------
# サインで記録 (POST /visits/{id}/checkout-signature) — signature-checkin-design §4・§5-1
# ---------------------------------------------------------------------------


def _form_text(value: str | None) -> str | None:
    """multipart の任意項目を読む (空文字 / 'null' / 'undefined' は未指定)。"""
    if value is None:
        return None
    raw = value.strip()
    return None if raw in {"", "null", "undefined"} else raw


#: ``/checkout-signature`` の Content-Length の上限 = 画像の上限 + この余白 (項目と区切り)。
SIGNATURE_FORM_SLACK_BYTES = 64 * 1024
DETAIL_SIGNATURE_FORM = "位置・時刻の値が正しくありません"
DETAIL_SIGNATURE_CLIENT_ID = "client_id が正しくありません"
DETAIL_SIGNATURE_CLIENT_ID_CONFLICT = "この記録は別の訪問で使われています"


async def _signature_by_client_id(db, client_id: UUID) -> VisitSignature | None:
    return await db.scalar(select(VisitSignature).where(VisitSignature.client_id == client_id))


def _signature_resend_response(existing: VisitSignature, visit_id: UUID, staff_id: UUID) -> None:
    """同じ ``client_id`` の再送が別の訪問・別の人のものなら 409。"""
    if existing.visit_id != visit_id or existing.created_by_staff_id != staff_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DETAIL_SIGNATURE_CLIENT_ID_CONFLICT
        )


@router.post(
    "/{visit_id}/checkout-signature",
    response_model=VisitRead,
    summary="サインで退出を記録 — staff (自分の visit)・multipart (image + 位置・時刻)",
)
async def checkout_with_signature(
    visit_id: UUID,
    db: DbDep,
    user: CurrentActiveUser,
    request: Request,
    image: Annotated[UploadFile, File(...)],
    lat: Annotated[str | None, Form()] = None,
    lng: Annotated[str | None, Form()] = None,
    accuracy: Annotated[str | None, Form()] = None,
    at: Annotated[str | None, Form()] = None,
    reason: Annotated[str | None, Form()] = None,
    is_override: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
) -> dict:
    """利用者さんのサインをもらって退出を記録する (QR の退出と同じ扱い)。

    * 判定 (距離・位置の一致・当日か) と通知は ``POST /checkout`` と同じ
      (``judge_checkin``・``checkin_source='signature'``)。不一致でも記録は断らない。
    * 担当外 (代行) は QR が必須なので、サインでは記録できない (``/checkout`` の QR なしと
      同じく 404)。
    * 画像は PNG / JPEG だけ (先頭のバイトで判定)・``VISIT_SIGNATURE_MAX_BYTES`` まで。
      ファイルを書いてから DB に入れ、DB に入らなければファイルを消す。
    * ``client_id`` (端末が発行する UUID) が同じ再送は、新しい記録を作らずに今の
      訪問を返す (圏外で退避した記録の再送が重なっても 1 件)。
    * 大きさの上限: リクエスト全体の ``Content-Length`` が ``VISIT_SIGNATURE_MAX_BYTES``
      + 64 KiB (位置・時刻などの項目と multipart の区切りの分) を超えたら、画像も DB も
      触らずに 413。**multipart の解析は FastAPI がこの関数より前に済ませる** (1 MiB を
      超えた分は一時ファイルに落ちるので RAM は膨らまない) ため、ここで止められるのは
      保存・判定の手前まで。画像そのものの上限は ``read_signature_image`` がもう一度見る。
    """
    staff_id = _require_staff_actor(user)
    max_request = get_settings().visit_signature_max_bytes + SIGNATURE_FORM_SLACK_BYTES
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > max_request:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=detail_too_large(get_settings().visit_signature_max_bytes),
        )
    client_uuid: UUID | None = None
    client_text = _form_text(client_id)
    if client_text is not None:
        try:
            client_uuid = UUID(client_text)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=DETAIL_SIGNATURE_CLIENT_ID,
            ) from exc
        existing = await _signature_by_client_id(db, client_uuid)
        if existing is not None:
            _signature_resend_response(existing, visit_id, staff_id)
            return await _checkin_response(db, visit_id, user)

    try:
        payload = CheckinCreate.model_validate(
            {
                "lat": _form_text(lat),
                "lng": _form_text(lng),
                "accuracy": _form_text(accuracy),
                "at": _form_text(at),
                "reason": _form_text(reason),
                "is_override": (_form_text(is_override) or "false").lower() in {"true", "1"},
            }
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=DETAIL_SIGNATURE_FORM
        ) from exc
    signature_image = await read_signature_image(image)

    # QR トークンは無い = 担当集合 (コース担当・同行を含む) だけが通る。
    visit, staff_id = await _load_visit_for_checkin(db, visit_id, user)
    now = datetime.now(UTC)
    checkin = await judge_checkin(
        db, visit, staff_id, payload, "departure", now=now, source="signature"
    )
    visit.status = VISIT_STATUS_COMPLETED
    # 予定外訪問の end_time は退出の読取時刻へ (``/checkout`` と同じ)。
    if visit.is_unplanned:
        actual_end = _as_jst_time(checkin_read_at(checkin, visit.visit_date))
        if actual_end > visit.start_time:
            visit.end_time = actual_end
    await notify_checkin_anomalies(db, visit=visit, checkin=checkin)
    await db.flush()  # checkin.id を確定させる (visit_signatures の FK)。

    signature_id = uuid4()
    path = write_signature_file(signature_image, signature_id, now)
    db.add(
        VisitSignature(
            id=signature_id,
            visit_id=visit.id,
            checkin_id=checkin.id,
            image_path=str(path),
            image_mime=signature_image.mime,
            image_bytes=signature_image.size,
            sha256=signature_image.sha256,
            device_time=payload.device_time,
            created_by_user_id=user.id,
            created_by_staff_id=staff_id,
            client_id=client_uuid,
            created_at=now,
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        # 同じ client_id の再送が並走した (上の事前チェックをすり抜けた)。打刻ごと
        # 巻き戻し、先に入った方を返す。
        await db.rollback()
        discard_signature_file(path)
        if client_uuid is None:
            raise
        # rollback で ``user`` の属性は期限切れになる。応答を組む前に読み直す (触れた
        # 瞬間の遅延ロードは async では MissingGreenlet で 500 になる)。
        await db.refresh(user)
        existing = await _signature_by_client_id(db, client_uuid)
        if existing is None:  # pragma: no cover - client_id 以外の IntegrityError
            raise
        _signature_resend_response(existing, visit_id, staff_id)
        return await _checkin_response(db, visit_id, user)
    except BaseException:
        discard_signature_file(path)
        raise
    return await _checkin_response(db, visit_id, user)


# ---------------------------------------------------------------------------
# 予定外訪問の打刻 (POST /visits/adhoc-checkin) — 設計 §4-3
# ---------------------------------------------------------------------------

# 予定外訪問の暫定所要時間 (分) は、患者の基本訪問時間が取れないときの既定。
# ``checkin_settings.unplanned_default_minutes`` (mig 0089・既定 60 分)。


def _adhoc_lock_key(patient_id: UUID, staff_id: UUID, day: date) -> int:
    """(患者 × スタッフ × 当日) の advisory lock キー (signed bigint) を作る.

    同一患者宅で連打・二重送信された ``adhoc-checkin`` が並走すると、二重生成
    ガードの SELECT が互いの未 commit 行を見られず visit が 2 本生える。
    PostgreSQL の transaction-level advisory lock (``try_advisory_xact_lock``) で
    この 3 つ組を直列化する (commit / rollback で自動解放)。
    """
    raw = f"adhoc:{patient_id}:{staff_id}:{day.isoformat()}".encode()
    return int.from_bytes(hashlib.blake2b(raw, digest_size=8).digest(), "big", signed=True)


def _as_jst_time(dt: datetime) -> time:
    """timestamptz (SQLite の naive は UTC) を JST の壁時計 (秒切り捨て) にする."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(JST).time().replace(second=0, microsecond=0)


def _adhoc_visit_moment(device_time: datetime | None, now: datetime) -> datetime:
    """予定外 visit の ``visit_date`` / ``start_time`` の基準時刻を決める。

    圏外で退避された打刻はネットワーク復帰まで送信されない。サーバ受信時刻を
    基準にすると数時間後の再送で訪問時刻がずれ、日を跨ぐと日付ごと誤るため、
    **読取時刻** (``actuals.resolve_read_time``・設計 actual-time-adjust §3) を基準に
    採る。打刻行の実績時刻と同じ規則なので、予定外 visit の開始と実績の到着が
    食い違わない (``scanned_at`` は従来どおりサーバ時刻 = 受信の事実を保つ)。

    * 妥当な ``device_time`` (受信の 72 時間前〜120 秒後) はそれを採る。前日以前に
      読み取った打刻は **読み取った日** に予定外 visit を作る
      (``checkin-late-delivery-design-2026-10-01.md``)。
    * 未来の ``device_time`` は**無視**してサーバ時刻を使う (端末の時計ズレ対策。
      進んだ時計をそのまま採ると未来時刻の visit が生える)。
    * 72 時間より古い ``device_time`` は 422 (受付の期限切れ。サーバ時刻に丸めると
      別日の訪問を今日の実績として記録してしまう)。
    * ``device_time`` 無しは従来どおりサーバ時刻。
    """
    if device_time is None:
        return now
    dt = device_time if device_time.tzinfo is not None else device_time.replace(tzinfo=UTC)
    if dt < now - LATE_DELIVERY_MAX_AGE:
        raise CheckinRejected(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            late_delivery_expired_detail(),
            CODE_LATE_EXPIRED,
        )
    # 進んだ時計 (120 秒以内) が日付をまたいでも、受信日より先の日に visit を作らない。
    return resolve_read_time(dt, now, min(dt, now).astimezone(JST).date())


def _weekly_pattern_service_minutes(patient: Patient) -> int | None:
    """``weekly_pattern`` (サマリ形式 → entries) から基本訪問時間 (分) を取る."""
    pattern = patient.weekly_pattern
    if not isinstance(pattern, dict):
        return None
    candidates: list[object] = [pattern.get("service_minutes")]
    entries = pattern.get("entries")
    if isinstance(entries, list):
        candidates.extend(e.get("service_minutes") for e in entries if isinstance(e, dict))
    for raw in candidates:
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
            return raw
    return None


async def _patient_service_minutes(db, patient: Patient) -> int:
    """患者の基本訪問時間 (分)。①固定枠 PFV → ②希望パターン → ③既定 (設定・60 分).

    優先順位は配置系の既存解決 (``api/v1/special_visits.py`` の
    ``_resolve_service_minutes``) と**同順**に揃える (同じ患者の所要時間が経路に
    よって食い違わないようにする)。既定値だけは設計 §3 の予定外訪問向けに 60 分
    (あちらは配置枠なので 30 分)。予定外訪問の枠はあくまで暫定で、退出打刻で実
    時刻へ更新される。
    """
    duration = await db.scalar(
        select(PatientFixedVisit.duration_min)
        .where(
            PatientFixedVisit.patient_id == patient.id,
            PatientFixedVisit.mode == "normal",
        )
        .order_by(PatientFixedVisit.weekday, PatientFixedVisit.slot_index)
        .limit(1)
    )
    if duration:
        return int(duration)
    return (
        _weekly_pattern_service_minutes(patient)
        or (await load_thresholds(db))["unplanned_default_minutes"]
    )


@router.post(
    "/adhoc-checkin",
    response_model=VisitRead,
    summary="予定外訪問の到着打刻 (QR 必須) — visit を生成して記録",
)
async def adhoc_checkin(
    payload: CheckinCreate,
    db: DbDep,
    user: CurrentActiveUser,
    request: Request,
) -> dict:
    """当日予定が無い患者宅の QR 打刻。visit 生成 + 到着打刻 + 通知を 1 TX で行う。

    正典設計書 ``docs/plans/qr-open-checkin-design.md`` §3 / §4-3。

    - ``qr_token`` **必須** (無ければ 422)。患者特定に QR が構造上必要であり、
      担当外の記録は QR 所持を認可の鍵とする (決定#1 / #6)。未知 = 404 /
      失効 = 410 は resolve と同じ意味論。
    - **打刻時刻の基準**: ``device_time`` (端末時刻) が受信の 72 時間前以降で未来で
      なければそれを ``visit_date`` / ``start_time`` の基準に採る (圏外退避 →
      復帰後の再送で訪問時刻・日付がずれないように)。72 時間より古いものは 422 /
      未来は無視してサーバ時刻。``scanned_at`` は常にサーバ時刻 (``_adhoc_visit_moment``)。
    - 生成値: ``visit_date`` = 読み取った日 (JST) / ``start_time`` = 打刻時刻 /
      ``end_time`` = 開始 + 患者の基本訪問時間 (無ければ 60 分・**退出打刻で実時刻へ
      更新**) / ``course_id`` = NULL / ``primary_staff_id`` = 打刻スタッフ /
      ``status`` = in_progress / ``is_unplanned`` = true。
      primary を打刻者にするのは、生成後に本人の「今日の訪問」に出て退出導線が
      既存可視性のまま成立するため (決定#4 は既存**予定** visit の話)。
    - 二重生成ガード: 同患者 × 同スタッフ × 読み取った日 × in_progress の予定外 visit が
      既にあれば、新規生成せずその visit へ打刻を追記して返す (再スキャンで増殖
      させない)。同時 POST (連打・二重送信) は advisory lock で直列化し、後発は
      409 で弾く (未 commit の相手が見えず 2 本生えるのを防ぐ)。
    - 返却は既存 checkin と同形 (VisitRead + latest_checkin)。
    """
    staff_id = _require_staff_actor(user)
    if payload.qr_token is None or not payload.qr_token.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="qr_token is required for adhoc check-in",
        )

    patient = await resolve_qr_patient(db, payload.qr_token)

    now = datetime.now(UTC)
    # オフライン退避の再送で訪問時刻がずれないよう、端末時刻を基準に採る
    # (72 時間より古いものは 422 / 未来は無視・``_adhoc_visit_moment``)。以下の
    # 直列化と二重生成ガードも、受信日ではなく読み取った日で組む。
    moment = _adhoc_visit_moment(payload.device_time, now)
    read_day = moment.astimezone(JST).date()

    # 同時 POST の直列化 (二重生成ガードの前段)。lock は commit / rollback で
    # 自動解放される。取得できない = 同じ 3 つ組の打刻が処理中なので、増殖を
    # 作らずに 409 を返して FE のリトライに委ねる (再取得すれば既存 visit が
    # ガードに引っ掛かり追記になる)。
    if not await try_advisory_xact_lock(db, _adhoc_lock_key(patient.id, staff_id, read_day)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="別の打刻を処理中です。少し待ってからもう一度お試しください",
        )

    # 同じ読み取りの再送 (応答が届かずスマホが送り直した) は、同じ予定外訪問の応答を
    # そのまま返し、何も追記しない。訪問が退出で完了した後に届いても 2 本目を作らない
    # (下の二重生成ガードは進行中しか見ないため・checkin-late-delivery-design §5)。
    if payload.device_time is not None:
        resent_visit_id = await db.scalar(
            select(Visit.id)
            .join(VisitCheckin, VisitCheckin.visit_id == Visit.id)
            .where(
                VisitCheckin.staff_id == staff_id,
                VisitCheckin.kind == "arrival",
                VisitCheckin.device_time == payload.device_time,
                Visit.patient_id == patient.id,
                Visit.is_unplanned.is_(True),
                Visit.deleted_at.is_(None),
            )
            .limit(1)
        )
        if resent_visit_id is not None:
            return await _checkin_response(db, resent_visit_id, user)

    # 二重生成ガード (§4-3)。
    visit = await db.scalar(
        select(Visit)
        .where(
            Visit.patient_id == patient.id,
            Visit.primary_staff_id == staff_id,
            Visit.visit_date == read_day,
            Visit.status == VISIT_STATUS_IN_PROGRESS,
            Visit.is_unplanned.is_(True),
            Visit.deleted_at.is_(None),
        )
        .order_by(Visit.start_time)
        .limit(1)
    )
    if visit is None:
        start_time = _as_jst_time(moment)
        start_dt = datetime.combine(read_day, start_time)
        end_dt = start_dt + timedelta(minutes=await _patient_service_minutes(db, patient))
        # 日跨ぎは当日内に収める (visit は visit_date 1 日で完結する行のため)。
        end_time = end_dt.time() if end_dt.date() == read_day else time(23, 59)
        visit = Visit(
            patient_id=patient.id,
            primary_staff_id=staff_id,
            visit_date=read_day,
            start_time=start_time,
            end_time=end_time,
            type="regular",
            status=VISIT_STATUS_IN_PROGRESS,
            source="manual",
            is_unplanned=True,
        )
        db.add(visit)
        # checkin の FK (visit_id) を満たすため commit 前に id を確定させる。
        await db.flush()
    # judge / 通知が患者名・座標を引けるよう解決済み患者を関係に載せる
    # (relationship は lazy="noload" = 生成直後も dup ガード経路も未ロード)。
    # ``set_committed_value`` は「読み込み済み」として入れるだけで SQL も dirty も
    # 発生させない (代入だと不要な履歴処理が走る)。
    set_committed_value(visit, "patient", patient)
    visit_id = visit.id

    checkin = await judge_checkin(db, visit, staff_id, payload, "arrival", now=now)
    await notify_checkin_mismatch(db, visit=visit, checkin=checkin)
    await notify_checkin_anomalies(db, visit=visit, checkin=checkin)
    # その場で合わせた時刻の同梱 (§6-2)。不備があっても打刻は必ず記録する。
    # 予定外訪問なので、通れば ``start_time`` も合わせた時刻へ追随する。
    await apply_bundled_adjustment(
        db,
        visit=visit,
        kind="arrival",
        adjusted_time=payload.adjusted_time,
        reason_code=payload.adjust_reason_code,
        actor=user,
        now=now,
        audit_meta=_adjust_audit_meta(request, user),
    )
    await db.commit()
    return await _checkin_response(db, visit_id, user)


@router.post(
    "/{visit_id}/no-show",
    response_model=VisitRead,
    summary="未訪問記録 (理由必須) — staff (自分の visit)",
)
async def no_show_visit(
    visit_id: UUID,
    payload: CheckinCreate,
    db: DbDep,
    user: CurrentActiveUser,
) -> dict:
    # no_show は理由必須 (場所違いの強行記録とは異なり、未実施の説明を残す)。
    if payload.reason is None or not payload.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="reason is required for no-show",
        )
    visit, staff_id = await _load_visit_for_checkin(db, visit_id, user)
    # no_show は visit.status を据置 (planned のまま; モニターが時間ベースで判定)。
    await judge_checkin(db, visit, staff_id, payload, "no_show", now=datetime.now(UTC))
    await db.commit()
    return await _checkin_response(db, visit_id, user)


# ---------------------------------------------------------------------------
# 実績の時刻を合わせる (PUT / DELETE /visits/{visit_id}/actual-time)
#
# 正典設計書 ``docs/plans/actual-time-adjust-design-2026-09-30.md`` §6-1。
# QR は家に入ってから読むので、記録上の到着が実際より遅くなる。スタッフ自身が
# (その場でも後からでも) 実績の時刻を実際に合わせる。**予定は動かさない**
# (予定外訪問だけは予定欄が実績の写しなので追随する・``services/checkin/adjust``)。
# ---------------------------------------------------------------------------


def _client_surface(value: str | None) -> str:
    """``X-Client-Surface`` → 調整の ``source`` (``mobile`` / ``pc``。無ければ ``pc``)."""
    return "mobile" if (value or "").strip().lower() == "mobile" else "pc"


def _adjust_audit_meta(request: Request, user: User) -> dict[str, object]:
    """調整の監査行 (``audit_logs``) に入れる、誰がどこから操作したかの項目。

    ``services/checkin/adjust`` が before / after と一緒に 1 行書く。項目は打刻履歴の
    Excel / A4 の監査行 (``visit_history._audit_output``) と揃える。
    """
    forwarded = request.headers.get("x-forwarded-for")
    return {
        "role": normalize_user_role(user.role),
        "method": request.method,
        "path": request.url.path[:255],
        "status_code": status.HTTP_200_OK,
        "ip_address": (
            forwarded.split(",", 1)[0].strip()[:64]
            if forwarded
            else (request.client.host[:64] if request.client else None)
        ),
        "user_agent": (request.headers.get("user-agent") or "")[:255] or None,
    }


async def _load_visit_for_adjust(db, visit_id: UUID, user: User) -> tuple[Visit, bool]:
    """実績の時刻を合わせる対象の visit をロードし、権限を検証する (設計 §6-1).

    * admin: すべての訪問。
    * staff: ``visit_date`` が今日から 7 日前まで (JST・日数は ``checkin_settings`` の
      ``staff_adjust_window_days``) で、かつ自分が担当集合
      (primary / secondary / mentor / assignments / 同行 / コース担当フォールバック =
      打刻と同じ可視性) に入るか、**自分がその訪問の到着または退出を打刻した**
      (代行・予定外) 場合。
    * 見えない訪問は 404 (存在を秘匿)、見えるが期間外で合わせられない場合は 403
      (7 日より前 / まだ訪問日になっていない、で文言を分ける)。

    削除済みの訪問もロードする (検証側が 409 を返す。打刻の ``_load_visit_for_checkin``
    と同じく、見えない 404 と区別するため WHERE で弾かない)。到着の読み取りが無い
    訪問もここでは通す (検証側が、管理者なら到着の手入力として受け、スタッフには
    409「到着の記録がありません」を返す・pc-actual-time-edit-design D2)。

    返り値は ``(visit, own_checkin_only)``。``own_checkin_only`` = 担当集合には入らず、
    **自分が打刻したことだけ** で通った (代行・QR なしの GET では見えない訪問)。
    呼び出し側はこのとき応答を ``_restrict_to_qr_capability`` で絞る。
    """
    visit = await db.scalar(
        select(Visit)
        .where(Visit.id == visit_id)
        .options(
            selectinload(Visit.patient),
            selectinload(Visit.primary_staff),
        )
    )
    if visit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if normalize_user_role(user.role) == "admin":
        return visit, False

    staff_id = user.staff_id
    related = False
    own_checkin_only = False
    if staff_id is not None:
        assigned_staff_ids = {a["staff_id"] for a in await _load_assignments(db, visit.id)}
        related = staff_id in (
            {visit.primary_staff_id, visit.secondary_staff_id, visit.mentor_staff_id}
            | assigned_staff_ids
        )
        if not related:
            related = await is_accompaniment_visit_for_staff(
                db, visit_id=visit.id, course_id=visit.course_id, staff_id=staff_id
            )
        if not related:
            related = staff_id in await _course_fallback_staff_ids(db, visit)
        if not related:
            # 自分が到着・退出を打刻した訪問 (代行・予定外)。
            actuals = (await load_actuals(db, [visit.id])).get(visit.id)
            related = own_checkin_only = (
                actuals is not None and staff_id in actuals.checkin_staff_ids
            )
    if not related:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    # 期間の条件だけをここで見る (削除済み・到着の読み取りなしは検証側の 409)。
    today = _today_jst()
    window_days = await _staff_adjust_window_days(db)
    if visit.deleted_at is None and not can_adjust_actual_time(
        is_admin=False,
        visit_date=visit.visit_date,
        deleted=False,
        related=True,
        today=today,
        has_arrival_read=True,
        window_days=window_days,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                DETAIL_FUTURE_VISIT
                if visit.visit_date > today
                else out_of_window_detail(window_days)
            ),
        )
    return visit, own_checkin_only


@router.put(
    "/{visit_id}/actual-time",
    response_model=VisitRead,
    summary="実績の時刻を合わせる (到着 / 退出) — admin / 自分の訪問の staff",
)
async def put_actual_time(
    visit_id: UUID,
    payload: ActualTimeAdjustRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin", "staff"))],
    request: Request,
    x_client_surface: Annotated[
        str | None,
        Header(
            alias="X-Client-Surface",
            description="操作した画面 (mobile / pc)。調整の source になる。無ければ pc。",
        ),
    ] = None,
) -> dict:
    """実績の時刻 (到着または退出) を ``time`` (JST の ``HH:MM``) に合わせる。

    予定 (``start_time`` / ``end_time``) は動かない。応答は打刻 API と同じ ``VisitRead``。
    範囲外などの検証エラーは 422 / 409 で、``detail`` はそのまま画面に出せる日本語の
    **文字列** (スマホはそのままトーストに出す。配列や dict にしない)。

    担当集合の外で「自分が打刻しただけ」のスタッフへの応答は、QR capability の GET と
    同じ範囲に絞る (``note`` / ``kaipoke_id`` / 担当者一覧 / 同行者 / 打刻理由を落とす)。
    """
    visit, own_checkin_only = await _load_visit_for_adjust(db, visit_id, user)
    await adjust_actual_time(
        db,
        visit=visit,
        kind=payload.kind,
        hhmm=payload.time,
        reason_code=payload.reason_code,
        reason_text=payload.reason_text,
        source=_client_surface(x_client_surface),
        actor=user,
        now=datetime.now(UTC),
        audit_meta=_adjust_audit_meta(request, user),
    )
    await db.commit()
    # 全員分を読める人 (can_view_all) は GET と同じく絞らない。
    return await _checkin_response(
        db, visit_id, user, restricted=own_checkin_only and not can_view_all(user)
    )


@router.delete(
    "/{visit_id}/actual-time",
    response_model=VisitRead,
    summary="実績の時刻を読取時刻に戻す — admin / 自分の訪問の staff",
)
async def delete_actual_time(
    visit_id: UUID,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin", "staff"))],
    request: Request,
    kind: Annotated[str | None, Query(description="arrival / departure")] = None,
    x_client_surface: Annotated[str | None, Header(alias="X-Client-Surface")] = None,
) -> dict:
    """合わせた時刻を取り消し、読取時刻に戻す (``adjusted_at = NULL`` の行を追記)。

    合わせていない時刻に対しては何もしない (冪等・200)。応答は ``VisitRead``
    (絞り込みは ``PUT`` と同じ)。
    """
    visit, own_checkin_only = await _load_visit_for_adjust(db, visit_id, user)
    await reset_actual_time(
        db,
        visit=visit,
        kind=kind,
        source=_client_surface(x_client_surface),
        actor=user,
        now=datetime.now(UTC),
        audit_meta=_adjust_audit_meta(request, user),
    )
    await db.commit()
    # 全員分を読める人 (can_view_all) は GET と同じく絞らない。
    return await _checkin_response(
        db, visit_id, user, restricted=own_checkin_only and not can_view_all(user)
    )
