"""Patient CRUD endpoints (v2 schema, W1-BE1; W7-BE1 RBAC hardening).

設計仕様書 v0.9 §4.1 / API 契約 v0.1 §1 に対応する v2 endpoints。

* リクエスト/レスポンスは ``app.schemas.v2.patient`` の型を使用 (re-export 経由)。
* RBAC (W7-BE1 で強化, Codex Must-fix #1):
    - GET (list)           — admin / manager は全件、staff は自分の担当患者のみ
    - GET (detail)         — admin / manager は任意、staff は担当患者のみ (範囲外は 404)
    - POST / PATCH         — admin / manager
    - DELETE (soft delete) — admin only

  Staff の「担当患者」は以下のいずれかを満たす患者:
    1. ``visits.primary_staff_id`` / ``secondary_staff_id`` / ``mentor_staff_id``
       が当該 staff の (v1 互換)
    2. ``visit_staff_assignments`` テーブルに当該 staff の行がある visit
       (v2 正規; W2-BE4 で導入)
  ``visits.deleted_at IS NULL`` のものに限定する。
* 旧フィールド (``age``, ``ng_time_start``, ``ng_time_end``, ``required_staff_count``,
  ``area``, ``ng_staff_ids``, ``preferred_staff_ids``, ``specified_type``,
  ``continuous_request``) は v2 schema が ``extra='ignore'`` で受理するため、
  旧クライアントからの送信は静かに無視される。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import CurrentActiveUser, DbDep, ViewAllUser, can_view_all, require_role
from app.models.patient import Patient
from app.models.patient_fixed_visit import PatientFixedVisit
from app.models.patient_ng_staff import PatientNgStaff
from app.models.patient_same_address_link import PatientSameAddressLink
from app.models.user import User, normalize_user_role
from app.models.visit import Visit
from app.models.visit_staff_assignment import VisitStaffAssignment
from app.schemas.patient import PatientCreate, PatientRead, PatientUpdate
from app.schemas.patient_same_address_link import SameAddressCandidate
from app.schemas.patient_status import (
    StatusChangeRequest,
    StatusChangeResult,
    StatusImpact,
)
from app.schemas.v2.patient import PatientStatusV2, PatientVisitFrequencyPreview
from app.services.geocoding.hash import normalize_address
from app.services.patient_address import (
    VisitGeocodeError,
    apply_patient_address_rules,
    geocode_visit_address,
    same_address_text,
    visit_coords_needed,
)
from app.services.patient_code import generate_next_patient_code
from app.services.patient_status_sync import (
    apply_status_change,
    build_patient_read,
    compute_impact,
    is_schedulable_status,
    today_jst,
)
from app.services.required_fields import (
    PATIENT_REQUIRED,
    PATIENT_REQUIRED_NEW,
    patient_required_error,
)
from app.services.scheduling.auto_allocator_v2 import SAME_ADDRESS_TOLERANCE, _address_bucket
from app.services.scheduling.visit_frequency import (
    frequency_status,
    normalize_visit_weeks,
    pfv_slots,
    prune_frequency_fields,
    upcoming_visit_dates,
    validate_biweekly_anchor,
    visit_frequency_of,
)

# Phase G-86: 自動採番した code が UNIQUE 衝突したときの再採番上限。
_PATIENT_CODE_RETRY_MAX = 5

router = APIRouter()


async def _commit_or_409(db) -> None:
    """Commit and translate IntegrityError into a stable HTTP response.

    `unique`/`duplicate` -> 409 Conflict; other FK/check errors -> 422.
    """
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        msg = str(exc).lower()
        if "unique" in msg or "duplicate" in msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Conflict: duplicate value",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Validation error: invalid foreign key",
        ) from exc


def _model_dump_for_orm(payload: PatientCreate | PatientUpdate, *, partial: bool) -> dict:
    """Serialise a v2 schema into a dict suitable for SQLAlchemy assignment.

    * Pydantic validators may emit ``WeeklyPatternV2`` instances; the ORM
      JSONB columns expect ``dict``. ``model_dump(mode='json')`` ensures
      everything goes through Pydantic JSON serialisation, which yields
      a plain dict tree we can hand off to JSONB.
    * ``primary_office_id`` (UUID) is preserved as a UUID object — JSON
      mode would coerce it to string, which the ORM column would then
      reject. We revert just that field manually.
    """
    data = payload.model_dump(
        mode="json",
        exclude_unset=partial,
        exclude_none=False,
    )
    # UUID columns: model_dump(mode='json') stringifies. Map back to UUID
    # so SQLAlchemy receives the right type.
    if "primary_office_id" in data and data["primary_office_id"] is not None:
        try:
            data["primary_office_id"] = UUID(str(data["primary_office_id"]))
        except (ValueError, TypeError):
            data["primary_office_id"] = None
    # 訪問頻度に合わない補助の値 (訪問週・起点の週) は保存のたびに消す (設計 §10)。
    if isinstance(data.get("weekly_pattern"), dict):
        data["weekly_pattern"] = prune_frequency_fields(data["weekly_pattern"])
    # ``special_week_active`` is a list[dict] (already JSON-mode-friendly).
    return data


def _staff_patient_ids_subquery(staff_id: UUID):
    """Return a scalar subquery yielding patient_ids visible to the given staff.

    A patient is visible to staff if they have any (non-deleted) visit where the
    staff is primary/secondary/mentor (v1 互換) **or** the staff has a row in
    ``visit_staff_assignments`` for that visit (v2 正規; §4.5).
    """
    assigned_visit_ids = select(VisitStaffAssignment.visit_id).where(
        VisitStaffAssignment.staff_id == staff_id
    )
    return (
        select(Visit.patient_id)
        .where(
            Visit.deleted_at.is_(None),
            or_(
                Visit.primary_staff_id == staff_id,
                Visit.secondary_staff_id == staff_id,
                Visit.mentor_staff_id == staff_id,
                Visit.id.in_(assigned_visit_ids),
            ),
        )
        .distinct()
    )


def _ng_staff_count_expr():
    """患者 1 行ごとの NG スタッフ件数を返す相関スカラーサブクエリ.

    一覧 GET で 1 クエリのまま件数を載せるための集計 (N+1 禁止・設計書 §4-1)。
    ``patients`` の各行に相関するため、外側の SELECT にそのまま同梱できる。
    """
    return (
        select(func.count())
        .select_from(PatientNgStaff)
        .where(PatientNgStaff.patient_id == Patient.id)
        .correlate(Patient)
        .scalar_subquery()
    )


async def _attach_ng_staff_count(db, patient: Patient) -> Patient:
    """単票経路 (detail / create / update) で ``ng_staff_count`` を載せる.

    ``Patient`` ORM に対応する列は無く、``PatientRead.ng_staff_count`` は
    from_attributes でこの動的属性を読む (未設定なら default 0)。
    """
    count = await db.scalar(
        select(func.count())
        .select_from(PatientNgStaff)
        .where(PatientNgStaff.patient_id == patient.id)
    )
    patient.ng_staff_count = int(count or 0)  # type: ignore[attr-defined]
    return patient


def _read_for_role(user: User, patient: Patient) -> Patient | PatientRead:
    """職員 (staff) には保険証の住所を返さない (管理者だけ・設計 2026-10-22 §4-2).

    NG スタッフの件数も管理者だけ (NG スタッフは管理者だけ・2026-12-20)。0 にして返す。
    ORM の属性は書き換えない (セッションを汚さない)。応答 DTO を作って null にする。
    """
    if normalize_user_role(user.role) == "admin":
        return patient
    read = PatientRead.model_validate(patient, from_attributes=True)
    return read.model_copy(update={"insurance_address": None, "ng_staff_count": 0})


_SAME_BUT_DIFFERENT_ADDRESS_MESSAGE = (
    "訪問先が保険証の住所と同じになっています。別の場所にするときは『別の場所』を選んでください。"
)

_ADDRESS_FIELDS = ("insurance_address", "address", "visit_same_as_insurance", "lat", "lng")


async def _settle_visit_address(
    db,
    patient: Patient,
    data: dict,
    *,
    old_address: str | None,
    old_lat: object,
    old_lng: object,
) -> None:
    """2 つの住所のきまりを当て、訪問先の位置をそろえる (設計 2026-10-22 §4-1).

    訪問先が変わったのに要求に新しい lat/lng が無ければ、サーバーで位置を求める
    (控え優先 → Google)。求められなければ 422。訪問先が空になったら lat/lng も空にする。
    """
    apply_patient_address_rules(patient)
    if patient.address is None:
        if old_address:
            patient.lat = None
            patient.lng = None
        return
    if not visit_coords_needed(
        new_address=patient.address,
        old_address=old_address,
        requested_lat=data.get("lat"),
        requested_lng=data.get("lng"),
        old_lat=old_lat,
        old_lng=old_lng,
    ):
        return
    try:
        patient.lat, patient.lng = await geocode_visit_address(db, patient.address)
    except VisitGeocodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


def _raise_if_missing(message: str | None) -> None:
    if message is not None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=message)


def _escape_like(text: str) -> str:
    """LIKE のワイルドカード (% / _) を文字として検索させる (staff_events.py と同じ)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("", response_model=list[PatientRead], summary="List patients")
async def list_patients(
    db: DbDep,
    user: CurrentActiveUser,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[
        str | None,
        Query(alias="status", max_length=16, description="患者の状態で絞る (完全一致・任意)"),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=100, description="氏名 / かなの部分一致 (任意)"),
    ] = None,
) -> list[Patient | PatientRead]:
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")

    # 登録ナンバー (code) 昇順で常に固定表示。code 未設定は末尾、同コードは登録順で安定化。
    # NG スタッフ件数は相関サブクエリで同梱する (追加クエリを撃たない)。
    stmt = (
        select(Patient, _ng_staff_count_expr().label("ng_staff_count"))
        .where(Patient.deleted_at.is_(None))
        .order_by(Patient.code.asc().nulls_last(), Patient.created_at.asc())
    )
    if not can_view_all(user):
        # Staff sees only patients they are assigned to via visits.
        # If the staff has no linked staff_id, return an empty page (defensive).
        if user.staff_id is None:
            return []
        stmt = stmt.where(Patient.id.in_(_staff_patient_ids_subquery(user.staff_id)))
    # 任意の絞り込み (エージェント用・2026-10-12)。指定なしなら従来と同一の結果。
    if status_filter:
        stmt = stmt.where(Patient.status == status_filter)
    if q and q.strip():
        needle = "%" + _escape_like(q.strip()) + "%"
        stmt = stmt.where(
            or_(
                Patient.name.ilike(needle, escape="\\"),
                Patient.kana.ilike(needle, escape="\\"),
            )
        )
    stmt = stmt.limit(limit).offset(offset)
    rows = (await db.execute(stmt)).all()

    out: list[Patient | PatientRead] = []
    for patient, ng_count in rows:
        patient.ng_staff_count = int(ng_count or 0)  # type: ignore[attr-defined]
        out.append(_read_for_role(user, patient))
    return out


@router.get("/{patient_id}", response_model=PatientRead, summary="Get patient by id")
async def get_patient(
    patient_id: UUID,
    db: DbDep,
    user: CurrentActiveUser,
) -> Patient | PatientRead:
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")

    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    if not can_view_all(user):
        # Staff: only own patients. Return 404 (not 403) to avoid leaking
        # the existence of patients outside their scope.
        if user.staff_id is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        in_scope = await db.scalar(
            select(Patient.id)
            .where(
                Patient.id == patient_id,
                Patient.id.in_(_staff_patient_ids_subquery(user.staff_id)),
            )
            .limit(1)
        )
        if in_scope is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return _read_for_role(user, await _attach_ng_staff_count(db, patient))


@router.post(
    "",
    response_model=PatientRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create patient",
)
async def create_patient(
    payload: PatientCreate,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> Patient:
    data = _model_dump_for_orm(payload, partial=False)
    if is_schedulable_status(payload.status):
        # 訪問看護区分は既定が精神科なので、送られたかどうかで選び忘れを見る。
        given = {k: data[k] for k in PATIENT_REQUIRED_NEW if k in payload.model_fields_set}
        _raise_if_missing(patient_required_error(given.get, new=True))
    # 2 つの住所のきまりと訪問先の位置を先に決める (自動採番のやり直しで求め直さない)。
    probe = Patient(**data)
    await _settle_visit_address(db, probe, data, old_address=None, old_lat=None, old_lng=None)
    data.update({k: getattr(probe, k) for k in _ADDRESS_FIELDS})

    # Phase G-86: code が空 / None なら自動採番する。
    # 手入力 code はそのまま使い、衝突時は従来どおり 409 (_commit_or_409)。
    auto_code = not data.get("code")
    if not auto_code:
        patient = Patient(**data)
        apply_patient_address_rules(patient)
        db.add(patient)
        await _commit_or_409(db)
        await db.refresh(patient)
        return patient

    # 自動採番経路: UNIQUE 衝突 (並行採番) 時は採番からやり直す。
    last_exc: IntegrityError | None = None
    for _ in range(_PATIENT_CODE_RETRY_MAX):
        data["code"] = await generate_next_patient_code(db)
        patient = Patient(**data)
        apply_patient_address_rules(patient)
        db.add(patient)
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            last_exc = exc
            continue
        await db.refresh(patient)
        return patient

    # リトライ上限到達 (高頻度の並行採番衝突)。409 で返す。
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Conflict: failed to allocate a unique patient code",
    ) from last_exc


@router.patch("/{patient_id}", response_model=PatientRead, summary="Update patient")
async def update_patient(
    patient_id: UUID,
    payload: PatientUpdate,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> Patient:
    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    data = _model_dump_for_orm(payload, partial=True)

    # ステータス連動の安全網 (design 2026-09-09 §7-3): API 直叩き・Excel 取込など
    # ダイアログを通らない経路でも、status が変わるなら必ずサービスを通す
    # (既定値: 今日から・特別訪問週間は残す・型から作り直す)。
    # FE は POST /status-change を使うので、ここは「素の PATCH」だけが通る道。
    new_status = data.pop("status", None) if "status" in data else None
    status_changes = new_status is not None and new_status != patient.status

    # 「同じ」のまま訪問先だけ違う値が来た (古い画面など) → 黙って捨てずに 422。
    if (
        "address" in data
        and patient.visit_same_as_insurance
        and data.get("visit_same_as_insurance", True)
    ):
        insurance = data.get("insurance_address", patient.insurance_address)
        if (
            (insurance or "").strip()
            and (data["address"] or "").strip()
            and not same_address_text(data["address"], insurance)
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_SAME_BUT_DIFFERENT_ADDRESS_MESSAGE,
            )

    old_address, old_lat, old_lng = patient.address, patient.lat, patient.lng
    for field, value in data.items():
        setattr(patient, field, value)
    # 合わせた後の姿で、カイポケ送信に要る項目を確かめる (稼働中だけ)。
    # 関係ない項目だけの変更と、稼働中でなくする変更は止めない。
    if is_schedulable_status(new_status or patient.status) and (
        status_changes or PATIENT_REQUIRED.keys() & data.keys()
    ):
        _raise_if_missing(patient_required_error(lambda key: getattr(patient, key)))
    # 保存後の値で 2 つの住所のきまりを当て、訪問先の位置をそろえる (部分更新でも同じ)。
    await _settle_visit_address(
        db, patient, data, old_address=old_address, old_lat=old_lat, old_lng=old_lng
    )

    if status_changes:
        await apply_status_change(
            db,
            patient,
            to_status=new_status,
            actor_user_id=_user.id,
        )
    await _commit_or_409(db)
    await db.refresh(patient)
    # refresh で動的属性が落ちるため、返す直前に載せ直す。
    return await _attach_ng_staff_count(db, patient)


_WEEKDAY_CODES: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@router.get(
    "/{patient_id}/visit-frequency-preview",
    response_model=PatientVisitFrequencyPreview,
    summary="訪問頻度の「次の訪問」の並び (全員が読める・read-only)",
)
async def get_visit_frequency_preview(
    patient_id: UUID,
    db: DbDep,
    _user: ViewAllUser,
    from_date: Annotated[
        date | None, Query(description="この日以降を並べる (JST・既定=今日)")
    ] = None,
    count: Annotated[int, Query(ge=1, le=26, description="並べる件数 (既定 6)")] = 6,
    visit_frequency: Annotated[
        Literal["every", "biweekly", "monthly"] | None,
        Query(description="保存前の値で試す: 頻度 (省略は保存済みの値)"),
    ] = None,
    biweekly_anchor: Annotated[
        str | None, Query(description="保存前の値で試す: 起点の週 (月曜 YYYY-MM-DD)")
    ] = None,
    visit_weeks: Annotated[
        str | None, Query(description="保存前の値で試す: 第何週 (例 1,3)")
    ] = None,
    preferred_weekdays: Annotated[
        str | None,
        Query(
            description=(
                "保存前の値で試す: 希望の曜日 (例 Tue,Fri・空文字は曜日なし)。"
                "固定訪問の通常の枠が無い方のときだけ使う"
            )
        ),
    ] = None,
) -> PatientVisitFrequencyPreview:
    """患者マスタの頻度の下に「次の訪問」を並べるための読み取り専用 API.

    biweekly-monthly-design-2026-10-30.md §4。曜日は固定訪問の通常の枠 (A/B を含む) から
    取り、枠が無い方は希望曜日 (毎回) で並べる。判定は週の生成と同じ関数を通す。
    クエリで保存前の頻度・起点・第何週を渡すと、その値で試算する (保存はしない)。
    """
    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    wp = dict(patient.weekly_pattern) if isinstance(patient.weekly_pattern, dict) else {}
    try:
        if visit_frequency is not None:
            wp["visit_frequency"] = visit_frequency
        if biweekly_anchor is not None:
            wp["biweekly_anchor"] = validate_biweekly_anchor(biweekly_anchor)
        if visit_weeks is not None:
            wp["visit_weeks"] = normalize_visit_weeks(visit_weeks)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    rows = (
        await db.scalars(
            select(PatientFixedVisit).where(
                PatientFixedVisit.patient_id == patient_id,
                PatientFixedVisit.mode == "normal",
            )
        )
    ).all()
    slots = pfv_slots(rows, requires_multiple_staff=bool(patient.requires_multiple_staff))
    source: Literal["fixed_visits", "preferred_weekdays", "none"] = "fixed_visits"
    if not slots:
        raw_days: Any = wp.get("preferred_weekdays")
        if preferred_weekdays is not None:
            # 保存前の希望曜日 (枠の無い方だけ。枠のある方は枠の曜日を正とする).
            raw_days = [c.strip() for c in preferred_weekdays.split(",") if c.strip()]
        slots = [
            (_WEEKDAY_CODES.index(code), "every")
            for code in (raw_days if isinstance(raw_days, list) else [])
            if isinstance(code, str) and code in _WEEKDAY_CODES
        ]
        source = "preferred_weekdays" if slots else "none"

    start = from_date or today_jst()
    dates = upcoming_visit_dates(wp, slots, start, count)
    anchor = wp.get("biweekly_anchor")
    weeks = wp.get("visit_weeks")
    return PatientVisitFrequencyPreview(
        patient_id=patient.id,
        visit_frequency=visit_frequency_of(wp),  # type: ignore[arg-type]
        frequency_status=frequency_status(wp),
        biweekly_anchor=anchor if isinstance(anchor, str) and anchor else None,
        visit_weeks=weeks if isinstance(weeks, str) and weeks else None,
        slots_source=source,
        from_date=start.isoformat(),
        upcoming_visit_dates=[d.isoformat() for d in dates],
    )


@router.get(
    "/{patient_id}/status-impact",
    response_model=StatusImpact,
    summary="ステータス変更の影響件数 (admin・read-only)",
)
async def get_patient_status_impact(
    patient_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    to: Annotated[PatientStatusV2, Query(description="変更後のステータス")],
    from_date: Annotated[
        date | None, Query(description="取消/再生成の起点 (JST・既定=今日)")
    ] = None,
    special_period_action: Annotated[
        Literal["keep", "end"],
        Query(description="非稼働化時の特別訪問週間の扱い (既定 keep=残す)"),
    ] = "keep",
    remove_schedule: Annotated[
        bool | None,
        Query(description="終了のみ有効: 今後の予定と固定訪問の枠を消す (省略=終了なら消す)"),
    ] = None,
) -> StatusImpact:
    """確認ダイアログ用の影響件数 (design 2026-09-09 §7-3 (a)).

    終了の件数はダイアログの既定 (消す = ON) で数える。POST /status-change が消すのは
    ``remove_schedule=true`` を明示したときだけ。

    実行と同じ selector / 再生成関数を通す (表示と実行のズレを構造的に無くす)。
    ``special_period_action='end'`` なら ⭐ 配置分も ``visits.total`` に含む
    (FE はラジオを変えたら取り直す)。DB は変更しない — 復帰の見込み件数は
    試走 + rollback で求める。
    """
    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    impact = await compute_impact(
        db,
        patient,
        to_status=to,
        from_date=from_date,
        special_period_action=special_period_action,
        remove_schedule=remove_schedule,
    )
    # 読み取り専用の保証: 試走で書いた分を確実に捨てる (commit しない)。
    await db.rollback()
    return impact


@router.post(
    "/{patient_id}/status-change",
    response_model=StatusChangeResult,
    summary="ステータス変更 + 予定の連動 (admin)",
)
async def change_patient_status(
    patient_id: UUID,
    payload: StatusChangeRequest,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> StatusChangeResult:
    """ステータスを変え、予定を連動させる (design 2026-09-09 §7-3 (b))."""
    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    result = await apply_status_change(
        db,
        patient,
        to_status=payload.status,
        from_date=payload.from_date,
        special_period_action=payload.special_period_action,
        regenerate=payload.regenerate,
        remove_schedule=payload.remove_schedule,
        actor_user_id=_user.id,
        note=payload.note,
    )
    await _commit_or_409(db)
    await db.refresh(patient)
    # DTO を先に組み、そのあとで派生値 (ng_staff_count) を載せる
    # (build_patient_read の refresh で動的属性が落ちる順序事故を避ける)。
    read = await build_patient_read(db, patient)
    read.ng_staff_count = (await _attach_ng_staff_count(db, patient)).ng_staff_count
    result.patient = read
    return result


@router.delete(
    "/{patient_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete patient (admin only)",
)
async def delete_patient(
    patient_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> None:
    """Soft-delete patient.

    M3: 同住所紐付け行 (:class:`PatientSameAddressLink`) は a/b 両側について物理削除する.
    DB 上 FK ON DELETE CASCADE が付いていないため、reviewer 指摘に従い endpoint で
    明示削除する (= soft delete patient を re-create した時に古い link が復活しない
    ことを保証).

    NG スタッフ行 (:class:`PatientNgStaff`) も同じ理由で物理削除する
    (soft delete では FK CASCADE が発火しない — 同住所リンクと同じ既知罠).
    """
    patient = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if patient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    patient.deleted_at = func.now()

    # M3: 同住所紐付けを a/b 両側について物理削除.
    link_rows = (
        await db.scalars(
            select(PatientSameAddressLink).where(
                or_(
                    PatientSameAddressLink.patient_a_id == patient_id,
                    PatientSameAddressLink.patient_b_id == patient_id,
                )
            )
        )
    ).all()
    for link in link_rows:
        await db.delete(link)

    # NG スタッフ行を物理削除 (soft delete では FK CASCADE が発火しないため).
    await db.execute(delete(PatientNgStaff).where(PatientNgStaff.patient_id == patient_id))

    await db.commit()
    return None


# ---------------------------------------------------------------------------
# Phase G-21 T2: 同住所候補取得
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/same-address-candidates",
    response_model=list[SameAddressCandidate],
    summary="Phase G-21: 同住所候補 (同 address_bucket かつ住所文字列一致) 取得",
)
async def get_same_address_candidates(
    patient_id: UUID,
    db: DbDep,
    user: CurrentActiveUser,
) -> list[SameAddressCandidate]:
    """同住所候補 (= ``_address_bucket`` 同一かつ ``address`` 文字列一致の他患者) を返す.

    各候補について :class:`PatientSameAddressLink` から ``pair_mode`` を引く. 行が
    無ければ ``"preferred"`` (= デフォルト) を返す.

    RBAC: admin / manager / staff (read). staff は role チェックのみ (= patient 単位
    の絞り込みは行わない. UI 側の表示制御に委ねる).
    """
    if normalize_user_role(user.role) not in {"admin", "staff"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")

    base = await db.scalar(
        select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
    )
    if base is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    # 座標 / 住所文字列のいずれかが欠けていれば候補なし.
    if base.lat is None or base.lng is None or not base.address:
        return []

    base_lat = float(base.lat)
    base_lng = float(base.lng)
    base_bucket = _address_bucket(base_lat, base_lng)
    # M2: NFKC + whitespace collapse + strip 正規化 (全半角/末尾空白による
    # false-negative 回避). 比較は正規化後の文字列同士で行う.
    base_address_norm = normalize_address(base.address)

    # H4: 全 active 患者ロードを避けるため SQL 側で lat/lng range で一次絞り込み.
    # bucket 量子化は ``round(x/T)*T`` のため、bucket 中心 ± T/2 を厳密に含むのは
    # [-T/2, +T/2). 浮動小数誤差 + 隣接 bucket の境界をカバーするため ± T (~100m)
    # で広めに引き、Python 側で bucket equality を最終確認する.
    # address は SQL 側で `==` (= 文字列一致した行のみ) と NFKC 正規化一致 (= 全角
    # 半角 / 末尾空白の混在ケース) の OR で絞り込みたいが、SQL 関数が dialect 依存
    # (PostgreSQL / SQLite テスト両対応) になるため文字列等値のみ SQL でかけ、
    # Python 側で NFKC 等値を最終確認する (raw 文字列一致なら通る + 正規化一致でも
    # 通る; 既存データの大半は同一文字列入力なので range クエリだけで十分絞れる).
    lat_min = base_lat - SAME_ADDRESS_TOLERANCE
    lat_max = base_lat + SAME_ADDRESS_TOLERANCE
    lng_min = base_lng - SAME_ADDRESS_TOLERANCE
    lng_max = base_lng + SAME_ADDRESS_TOLERANCE
    other_rows = (
        await db.scalars(
            select(Patient).where(
                Patient.id != patient_id,
                Patient.deleted_at.is_(None),
                Patient.status == "active",
                Patient.lat.is_not(None),
                Patient.lng.is_not(None),
                Patient.address.is_not(None),
                Patient.lat.between(lat_min, lat_max),
                Patient.lng.between(lng_min, lng_max),
            )
        )
    ).all()

    candidates: list[Patient] = []
    for other in other_rows:
        # _address_bucket は SAME_ADDRESS_TOLERANCE (= 0.001) で量子化済.
        if other.lat is None or other.lng is None:
            continue
        if _address_bucket(float(other.lat), float(other.lng)) != base_bucket:
            continue
        # M2: NFKC 正規化 + strip 後の equality で判定 (= 全角半角 / 末尾空白の
        # false-negative 回避).
        if other.address is None or normalize_address(other.address) != base_address_norm:
            continue
        candidates.append(other)

    if not candidates:
        return []

    # candidate ごとに PatientSameAddressLink を一括引き.
    candidate_ids = [c.id for c in candidates]
    link_rows = (
        await db.scalars(
            select(PatientSameAddressLink).where(
                (
                    (PatientSameAddressLink.patient_a_id == patient_id)
                    & (PatientSameAddressLink.patient_b_id.in_(candidate_ids))
                )
                | (
                    (PatientSameAddressLink.patient_b_id == patient_id)
                    & (PatientSameAddressLink.patient_a_id.in_(candidate_ids))
                )
            )
        )
    ).all()
    link_by_other_id: dict[UUID, PatientSameAddressLink] = {}
    for link in link_rows:
        other_id = link.patient_b_id if link.patient_a_id == patient_id else link.patient_a_id
        link_by_other_id[other_id] = link

    out: list[SameAddressCandidate] = []
    for c in candidates:
        link_opt: PatientSameAddressLink | None = link_by_other_id.get(c.id)
        out.append(
            SameAddressCandidate(
                patient_id=c.id,
                patient_code=c.code,
                patient_name=c.name,
                address=c.address,
                pair_mode=link_opt.pair_mode if link_opt is not None else "preferred",
                decided_by_user_id=link_opt.decided_by_user_id if link_opt is not None else None,
                note=link_opt.note if link_opt is not None else None,
            )
        )
    return out
