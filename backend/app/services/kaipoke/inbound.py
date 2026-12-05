"""カイポケ → CareFlow 逆反映 (R-1/R-2・docs/plans/kaipoke-reverse-sync-design.md).

「週のバトンリレー」: 週apply でその週の正はカイポケに移る。提供中の週に
カイポケ側で入った直し込み (キャンセル・時刻変更) を CareFlow visits へ
書き写して追いかけるのが本モジュール。

安全設計:
  * apply実績ゲート — CareFlow から実apply (dry_run=false) した記録のある週だけ
    取り込み可 (``real_apply_record``)。正がカイポケに移っていない週は取り込まない。
  * その週限りの原則 — visits のみ書き、固定パターン (patient_fixed_visits) には
    一切触れない。edit/date_change は ``source='manual_week'`` を刻み週再生成から保護。
  * キャンセルは ``status='cancelled'`` (soft-delete しない・履歴が残る)。
  * 2名体制の防御 — 対象 visit が visit_group_id を持つ場合はグループ全行に同じ
    操作を適用する (片割れだけ残さない)。※本番データは現状グループ0件。
  * 「らく助側の意思による取消」の尊重 — ``status='cancelled'`` + ``source`` が
    ``VISIT_SOURCES_LOCAL_CANCEL`` (= ``manual_cancel`` 「今週だけ取消」/
    ``status_cancel`` 患者ステータス連動の取消) で刻まれる。add がその枠に当たったら
    復活させず failed にする (⇧送信でカイポケへ delete を反映させてから取込)。
    **取込 delete 由来**の cancelled (source は元のまま) は従来どおり復活させる —
    同一実行内の delete+add ペア (名寄せ差) の収束に要る。
  * 置換モード (``replace_inbound.replace_week_from_kaipoke``) も同じ考え方で
    **日単位**に止める: 白紙化対象日にその出所の visit が居れば、
    実適用は ReplaceBlockedError (呼び出し側で 422)、プレビューはその日を対象から
    外して ``skipped`` に理由付きで積む。
  * 日絞り込み (``days``) の在圏ルール (2026-09-11・久須見様の事故の根治):
    既定は **before 側 (CareFlow の現在地) が対象日なら在圏** だけ。
    ``allow_incoming_date_change=True`` のときに限り **date_change は after 側
    (カイポケの移動先) が対象日でも在圏** に広げる。smart-inbound で
    「置換日 → 打刻日」へ動く item が落ちると、置換パートが移動元の日を白紙化して
    訪問がそのまま消えるため (移動先は打刻日なので置換は触らない)。
    手動の ``/integrations/apply-inbound`` (曜日チップ) は置換パートを伴わないので
    従来どおり before 側だけで判定する = 選んだ日以外の訪問は動かさない。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.models.accompaniment import ACCOMPANIMENT_SOURCE_IMPORT, Accompaniment
from app.models.course import COURSE_STATUS_STAFF_ASSIGNED, Course
from app.models.course_template import CourseTemplate
from app.models.kaipoke_job import KaipokeJob
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import (
    VISIT_SOURCES_LOCAL_CANCEL,
    VISIT_STATUS_CANCELLED,
    Visit,
)
from app.models.visit_checkin import VisitCheckin
from app.models.visit_staff_assignment import VisitStaffAssignment
from app.services.accompaniment import (
    resolve_accompaniment_kind,
    resolve_accompaniment_staff_by_course,
    resolve_accompaniment_staff_by_visit,
    resolve_direct_accompaniment_staff_by_visit,
)
from app.services.kaipoke.name_match import build_name_index, match_name
from app.services.kaipoke.ng_conflicts import NgConflict, NgPair, collect_ng_conflicts
from app.services.patient_status_sync import is_schedulable_status, status_label
from app.services.staff_leave import LeaveConflict, LeaveSlot, collect_leave_conflicts

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.correction_sheet import CorrectionSheetItem

# 取り込みの実績刻印 (visit.note に追記する行の接頭辞)。人間向け日本語のため
# モバイルの内部note非表示 (lib/visit-note.ts) の対象外 = 現場にも表示される。
NOTE_STAMP_PREFIX = "カイポケ取込"
# 取込の delete で取り消した訪問に刻む文言 (付け替えスクリプトが「取込の取消」を見分ける印)。
IMPORT_CANCEL_NOTE = "カイポケ側で削除されたためキャンセル"

# ゲート判定の「今日」は JST 基準 (サーバは UTC・週境界の判定がずれないように)。
JST = ZoneInfo("Asia/Tokyo")

# R-3 臨時コース (設計 §8-1・PO合意): 新担当がその日コースを持たない場合に
# 「その日だけ1人で対応する回り」を新設する。コード=臨/臨2..臨9 (migration 0057)、
# テンプレート=各拠点の「臨時」(無ければ作る)。コースは週×曜日インスタンスなので
# 他の週には残らない。
TEMP_COURSE_CODES: tuple[str, ...] = ("臨", "臨2", "臨3", "臨4", "臨5", "臨6", "臨7", "臨8", "臨9")
TEMP_TEMPLATE_LABEL = "臨時"

# 予定外訪問 (QR の予定外打刻) とカイポケ行を「同じ訪問」とみなす開始時刻の差の上限 (分)。
# 予定外訪問の開始は打刻の時刻、カイポケ行は事務が後から入れた予定の時刻なので、
# 少しずれるのが普通。同じ患者・同じ日で、これより離れていれば別の訪問として扱う。
UNPLANNED_MATCH_MINUTES = 60


async def real_apply_record(db: AsyncSession, week_start: date) -> KaipokeJob | None:
    """対象週に「実apply (dry_run=false)」の記録があれば最新の job を返す。

    週apply がバトンタッチの瞬間 = この記録がある週だけ正がカイポケに移っている。
    failed も対象に含める: 実書込が部分的に走った可能性があり、その週は既に
    混在状態のため、取り込みでカイポケ現況へ揃える方が安全に働く。
    week_start 列 (索引付き Date) で対象週へ絞ったうえで、params の突合だけ
    Python 側で行う (JSONB 演算子は SQLite テスト環境で使えないため)。
    """
    rows = await db.scalars(
        select(KaipokeJob)
        .where(
            KaipokeJob.job_type == "push",
            KaipokeJob.status.in_(("completed", "failed")),
            # trigger_apply は job.week_start = sheet.week_start を刻む (0056以降)。
            # 旧形式 (月初日) の apply は params にも week_start が無く元々対象外。
            KaipokeJob.week_start == week_start,
        )
        .order_by(KaipokeJob.created_at.desc())
    )
    iso = week_start.isoformat()
    for job in rows.all():
        p = job.params or {}
        if p.get("op") == "apply" and p.get("dry_run") is False and p.get("week_start") == iso:
            return job
    return None


async def inbound_week_eligible(
    db: AsyncSession, week_start: date, *, today: date | None = None
) -> tuple[bool, KaipokeJob | None]:
    """取り込みゲート (2026-08-09 改訂・PO確定) — (eligible, 実apply job) を返す。

    **全週で取り込み可 (常に eligible=True)**。客先運用は「カイポケで先に計画を
    入れ、らく助へ映す」— 未来週でもカイポケが正になり得るため、旧・時間ゲート
    (週開始<=今日 or 実apply記録) は撤廃した (2026-07-26 改訂の置き換え)。

    事故防止は時間ではなく**内容ベースの安全装置**へ移譲:
      * 空CSV拒否 — カイポケが空の週での白紙化 (週全滅) はゲートと無関係に拒否
      * dry-run 既定 + 確認ダイアログ (挿入n/削除n を見てから実行)
      * FE 大量キャンセル警告 (候補>=10で赤警告) + 未来週専用の警告表示
      * 実績(打刻)ガード — 打刻のある週は置換不可

    戻り値の tuple 形と実apply record は表示用 (last_applied_at) と将来の
    再制限に備えて維持する。today 引数も互換のため残す (判定には不使用)。
    """
    del today  # 2026-08-09 撤廃: 時間判定はしない (シグネチャ互換のため受け取るだけ)
    record = await real_apply_record(db, week_start)
    return True, record


def day_to_date(day: int, week_start: date, week_end: date) -> date | None:
    """CSV の「日」(1-31) を週レンジ内の実日付へ解決する (月境界の折返しも安全)。"""
    cur = week_start
    while cur <= week_end:
        if cur.day == day:
            return cur
        cur = date.fromordinal(cur.toordinal() + 1)
    return None


def parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    try:
        h, m = value.split(":")
        return time(int(h), int(m))
    except (ValueError, AttributeError):
        return None


def _minutes_between(a: time, b: time) -> int:
    """2 つの時刻の差 (分・絶対値・秒は切り捨て)。"""
    return abs((a.hour * 60 + a.minute) - (b.hour * 60 + b.minute))


def parked_start_time(base: time, seq: int) -> time:
    """循環スワップの一時退避用 start_time (実スロットと絶対に衝突しない仮値)。

    visits の現行の部分UNIQUE は ``uq_visits_pds_group_active`` (migration 0027 で
    0026 の ``uq_visits_pds_active`` を置換) = (patient_id, visit_date, start_time,
    COALESCE(visit_group_id, NIL)) WHERE deleted_at IS NULL の 4 列構成。**4 列でも
    start_time を含む**ため、start_time をずらせば必ずキー全体が別物になる =
    退避は有効に働く (ペア訪問で visit_group_id が同じでも衝突しない)。
    互いに相手の枠へ移る 2 件 (8/10 13:00 ↔ 8/13 13:00 など) は「両方を一旦
    どかしてから確定する」以外に適用手段がない。実データの start_time は分単位
    (秒=0・マイクロ秒=0) なので、マイクロ秒に連番を載せた値は実在スロットと
    衝突しない。``strftime('%H:%M')`` 表示も変わらないため、途中で detail 文言に
    紛れ込んでも見た目は壊れない (それでも比較は退避前の値で行う)。

    seq は 1..999999 へ丸める (同一実行内の退避同士も別値にするための連番)。
    """
    return time(base.hour, base.minute, base.second, (seq % 999_999) + 1)


async def load_week_visit_index(
    db: AsyncSession, week_start: date, week_end: date
) -> dict[tuple[uuid.UUID, date, time], Visit]:
    """対象週の active visits を (patient_id, date, start_time) で索引化する。

    (patient, date, start) は部分UNIQUE (migration 0026) のため一意に引ける。
    """
    rows = await db.scalars(
        select(Visit).where(
            Visit.deleted_at.is_(None),
            Visit.visit_date >= week_start,
            Visit.visit_date <= week_end,
        )
    )
    return {(v.patient_id, v.visit_date, v.start_time): v for v in rows.all()}


async def load_checked_in_visit_ids(db: AsyncSession, visit_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """打刻 (visit_checkins) が 1 件でも付いている visit の id 集合。

    取込は打刻済みの訪問を取り消さない (2026-10-01・9/23 藤原様の事故の根治):
    取り消すと実績の付いた訪問がモニターから消え、訪問した事実が見えなくなる。
    """
    if not visit_ids:
        return set()
    rows = await db.scalars(
        select(VisitCheckin.visit_id).where(VisitCheckin.visit_id.in_(visit_ids)).distinct()
    )
    return set(rows.all())


# 打刻済みの訪問を取込で取り消さなかったときの文言・理由コード (結果とプレビューで共用)。
CHECKED_IN_KEEP_DETAIL = (
    "打刻済みのため取り消していません。カイポケの予定と実際の訪問をご確認ください"
)
CHECKED_IN_MOVE_DETAIL = (
    "打刻済みのため別の日へ移していません。カイポケの予定と実際の訪問をご確認ください"
)
CHECKED_IN_REASON = "checked_in"
# 予定外訪問をカイポケ行で昇格させたときの理由コード (delete 側の結果に付ける)。
UNPLANNED_PROMOTED_REASON = "unplanned_promoted"
# 打刻済みの予定をカイポケの時刻へ移したときの理由コード (delete+add の組・2026-11-09)。
CHECKED_IN_MOVED_REASON = "checked_in_moved"
# 予定外訪問とカイポケ行の時刻/担当が合わず、合わせなかったときの理由コード。
UNPLANNED_MISMATCH_REASON = "unplanned_mismatch"
# 予定外訪問を昇格させた行の source。edit 経路・delete+add 経路のどちらも同じ値にする。
# manual_week = 「既存の訪問をその週だけ直した」(edit 経路の他の変更と同じ意味)。
# 昇格は取込が新しく作った行ではない (打刻の付いた既存の訪問を使い続ける) ので
# 'import' にはしない。どちらの値も週再生成から保護される
# (layer1_expander / auto_allocator_v2)。
VISIT_SOURCE_PROMOTED = "manual_week"
# プレビューで足す「予定外訪問の昇格」行の印 (CorrectionSheetItem.comment)。
UNPLANNED_PROMOTE_COMMENT = "予定外の訪問がカイポケの予定と一致したため、予定として扱います"


async def _group_partners(db: AsyncSession, visit: Visit) -> list[Visit]:
    """同一 visit_group の全行 (自分含む)。グループ無しなら自分のみ。"""
    if visit.visit_group_id is None:
        return [visit]
    rows = await db.scalars(
        select(Visit).where(
            Visit.visit_group_id == visit.visit_group_id,
            Visit.deleted_at.is_(None),
        )
    )
    return list(rows.all())


def _stamp_note(visit: Visit, message: str, today: date) -> None:
    line = f"{NOTE_STAMP_PREFIX} {today.month}/{today.day}: {message}"
    visit.note = f"{visit.note}\n{line}" if visit.note else line


# --- R-3: スタッフ名寄せ・コース解決 ----------------------------------------


async def load_staff_name_index(
    db: AsyncSession,
) -> tuple[dict[str, list[str]], dict[uuid.UUID, Staff]]:
    """スタッフ名 → staff.id の名寄せ索引 (患者と同じ match_name 機構を流用)。

    削除済みは除外。同姓同名や退職者との正規化キー衝突は match_name が
    None (=要確認) に落とすため取り違えは起きない。
    """
    rows = await db.scalars(select(Staff).where(Staff.deleted_at.is_(None)))
    staff_map = {s.id: s for s in rows.all()}
    return build_name_index({str(s.id): s.name for s in staff_map.values()}), staff_map


@dataclass
class WeekCourseIndex:
    """対象週のコース索引 (スタッフ変更/追加のコース解決に使う)。"""

    iso_year: int
    iso_week: int
    by_id: dict[uuid.UUID, Course] = field(default_factory=dict)
    # (weekday, office_id, staff_id) → その日その拠点でそのスタッフが担当するコース
    # (複数あればコード昇順の先頭 = 通常コース優先)。
    by_staff: dict[tuple[int, uuid.UUID, uuid.UUID], Course] = field(default_factory=dict)
    codes_in_use: dict[tuple[int, uuid.UUID], set[str]] = field(default_factory=dict)

    def register(self, course: Course) -> None:
        self.by_id[course.id] = course
        key = (course.weekday, course.office_id)
        self.codes_in_use.setdefault(key, set()).add(course.code)
        if course.assigned_staff_id is not None:
            skey = (course.weekday, course.office_id, course.assigned_staff_id)
            cur = self.by_staff.get(skey)
            if cur is None or course.code < cur.code:
                self.by_staff[skey] = course


async def load_week_course_index(db: AsyncSession, week_start: date) -> WeekCourseIndex:
    iso = week_start.isocalendar()
    idx = WeekCourseIndex(iso_year=iso[0], iso_week=iso[1])
    rows = await db.scalars(
        select(Course).where(
            Course.iso_year == iso[0],
            Course.iso_week == iso[1],
            Course.deleted_at.is_(None),
            Course.course_status != "proposed",
        )
    )
    for c in rows.all():
        idx.register(c)
    return idx


async def _ensure_temp_template(db: AsyncSession, office_id: uuid.UUID) -> CourseTemplate:
    tpl = await db.scalar(
        select(CourseTemplate).where(
            CourseTemplate.office_id == office_id,
            CourseTemplate.label == TEMP_TEMPLATE_LABEL,
            CourseTemplate.deleted_at.is_(None),
        )
    )
    if tpl is not None:
        return tpl
    tpl = CourseTemplate(
        office_id=office_id,
        label=TEMP_TEMPLATE_LABEL,
        notes="カイポケ取り込み由来の臨時コース用テンプレート (自動作成)",
    )
    db.add(tpl)
    await db.flush()
    return tpl


async def ensure_temp_course(
    db: AsyncSession,
    idx: WeekCourseIndex,
    *,
    weekday: int,
    office_id: uuid.UUID,
    staff_id: uuid.UUID,
    now: datetime,
) -> Course | None:
    """臨時コースを取得または新設する (同一スタッフ・同一日の2件目は相乗り)。

    臨/臨2..臨9 が全て使用済みなら None (呼び出し側で failed 扱い)。
    """
    # 既に同スタッフの臨時コースがあれば相乗り (コース乱立防止)。
    for c in idx.by_id.values():
        if (
            c.weekday == weekday
            and c.office_id == office_id
            and c.assigned_staff_id == staff_id
            and c.code in TEMP_COURSE_CODES
        ):
            return c
    used = idx.codes_in_use.get((weekday, office_id), set())
    free = next((code for code in TEMP_COURSE_CODES if code not in used), None)
    if free is None:
        return None
    tpl = await _ensure_temp_template(db, office_id)
    course = Course(
        iso_year=idx.iso_year,
        iso_week=idx.iso_week,
        weekday=weekday,
        code=free,
        course_status=COURSE_STATUS_STAFF_ASSIGNED,
        assigned_staff_id=staff_id,
        staff_assigned_at=now,
        template_id=tpl.id,
        office_id=office_id,
        note="カイポケ取込による臨時コース",
    )
    db.add(course)
    await db.flush()
    idx.register(course)
    return course


async def _replace_assignments(db: AsyncSession, visit: Visit, staff_ids: list[uuid.UUID]) -> None:
    """visit_staff_assignments を新しい担当セットへ置き換える (v1/v2整合)。

    staff1=staff2 のような重複入力でも (visit_id, staff_id) 複合PKに
    衝突しないよう順序保持で重複除去する。
    """
    await db.execute(delete(VisitStaffAssignment).where(VisitStaffAssignment.visit_id == visit.id))
    for sid in dict.fromkeys(staff_ids):
        db.add(VisitStaffAssignment(visit_id=visit.id, staff_id=sid))


@dataclass
class InboundItemResult:
    """取り込み 1 行の結果。

    ``visit_id`` は失敗 (``failed``)・見送り (``skipped``) でも埋まることがある
    (どの訪問について失敗したかを示すため)。基準を進めるなどで使う側は、必ず
    ``outcome`` を見てから番号を使うこと (``visit_id`` があるだけで「動かした」とは限らない)。
    """

    item_id: str
    action: str
    outcome: str  # cancelled / updated / added / skipped / failed
    detail: str = ""
    patient_name: str = ""
    date: str = ""
    # 機械可読な理由コード (FE の分類用・既定は空文字 = 従来どおり detail のみ)。
    # 患者ステータス連動 Phase 2 では 'inactive_patient' を使う。
    reason: str = ""
    # 対象のらく助の訪問の番号 (今日の同期の N1・kaipoke-daily-sync-design §4-3)。
    # 取り込んだ行の基準をこの番号で進める。追加・取消から戻した・予定外から昇格した・
    # 日の変更・時刻・担当・取消のすべてで返す (dry_run では予定される番号)。
    # 新しく作る訪問は dry_run では番号が無いので空文字。訪問が決まらない失敗も空文字。
    visit_id: str = ""
    # 動かした先の訪問の番号 (日の変更で日付が変わったときだけ)。今の日の変更は同じ行の
    # 日付を書き換えるので、``visit_id`` と同じ番号になる (動かした先の日の基準を引く鍵)。
    moved_visit_id: str = ""
    # 2 名訪問 (同じ visit_group) で、この行と一緒に取消・時刻・日付・担当の変更をした
    # 相方の訪問の番号 (``visit_id`` 自身は含めない)。相方の基準も同じく進めるための鍵。
    # dry_run では予定される番号。
    partner_visit_ids: list[str] = field(default_factory=list)


@dataclass
class InboundApplySummary:
    cancelled: int = 0
    updated: int = 0
    added: int = 0
    skipped: int = 0
    failed: int = 0
    results: list[InboundItemResult] = field(default_factory=list)
    # ⛔ NG スタッフ (patient_ng_staff) に該当する組み合わせ (dry-run のみ集計)。
    # カイポケが「正」なので取り込みはブロックしない — 警告として可視化するだけ。
    # ``as_dict`` には **載せない**: 実適用の job.result_summary を変えないため。
    ng_conflicts: list[NgConflict] = field(default_factory=list)
    # 休む人の休みの時間帯に担当が付く訪問 (dry-run のみ集計・休み設計 §4-2 H-b)。
    # カイポケが正なので取り込みは止めず、後始末も呼ばない — プレビューで知らせるだけ。
    # ``as_dict`` には載せない (ng_conflicts と同じ)。
    leave_conflicts: list[LeaveConflict] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cancelled": self.cancelled,
            "updated": self.updated,
            "added": self.added,
            "skipped": self.skipped,
            "failed": self.failed,
            "results": [r.__dict__ for r in self.results],
        }


async def apply_inbound_items(
    db: AsyncSession,
    *,
    items: list[CorrectionSheetItem],
    week_start: date,
    week_end: date,
    days: list[date] | None,
    dry_run: bool,
    now: datetime,
    allow_incoming_date_change: bool = False,
) -> InboundApplySummary:
    """inbound CorrectionSheetItem を CareFlow visits へ適用する (同期・ローカル)。

    days 指定時はその日付の item だけを対象にする (曜日チップの複数選択)。
    在圏の既定は **before 側 (CareFlow の現在地) が days に入っていること** —
    選んだ日以外に居る訪問は動かさない。``allow_incoming_date_change=True``
    (smart-inbound 専用) のときだけ、**date_change に限り** after 側 (移動先) が
    days に入っていても在圏に加える (下の ``_in_day_scope`` 参照)。
    dry_run=True では一切 mutate せず、予定される結果だけを返す。

    対応 (R-2/R-3):
      * delete → キャンセル (status='cancelled'・グループ丸ごと)
      * edit / date_change → 時刻・日付の変更 (source='manual_week')
      * スタッフ変更 → **コースの変更**として扱う (設計 §8-1・PO合意):
        コース丸ごと交代 → Course.assigned_staff_id 変更 /
        単発 → 新担当のその日のコースへ移動 / コース無し → 臨時コース新設
      * add → visit INSERT (source='import'・コースは担当のコース or 臨時)
    """
    summary = InboundApplySummary()
    index = await load_week_visit_index(db, week_start, week_end)
    staff_index, staff_map = await load_staff_name_index(db)
    course_idx = await load_week_course_index(db, week_start)
    # 打刻済みの訪問 (取り消さない・移動先の枠としても退かさない)。
    checked_in_ids = await load_checked_in_visit_ids(db, [v.id for v in index.values()])
    # 予定外訪問・打刻済みの予定を打刻した職員 (昇格・移動の担当条件に使う・
    # 2026-10-01 / 2026-11-09)。
    checkin_staff_ids = {v.id for v in index.values() if v.is_unplanned} | checked_in_ids
    checkin_staff_by_visit: dict[uuid.UUID, set[uuid.UUID]] = {}
    if checkin_staff_ids:
        for cvid, csid in (
            await db.execute(
                select(VisitCheckin.visit_id, VisitCheckin.staff_id).where(
                    VisitCheckin.visit_id.in_(checkin_staff_ids)
                )
            )
        ).all():
            if csid is not None:
                checkin_staff_by_visit.setdefault(cvid, set()).add(csid)

    def _unplanned_staff_ok(uv: Visit, sid: uuid.UUID | None) -> bool:
        """カイポケ行の担当1 が予定外訪問の担当 (primary) か打刻した職員か。"""
        if sid is None:
            return False
        return sid == uv.primary_staff_id or sid in checkin_staff_by_visit.get(uv.id, set())

    today = now.date()
    day_set = set(days) if days else None

    def _in_day_scope(item: CorrectionSheetItem, before_date: date) -> bool:
        """``day_set`` 絞り込みの在圏判定 (2026-09-11 久須見様の事故の根治)。

        before 側 (= CareFlow の現在地) が対象日なら在圏 — これが既定の全部。
        ``allow_incoming_date_change=True`` (smart-inbound の差分パート) のときだけ
        **date_change に限り** after 側 (= カイポケの移動先) が対象日でも在圏とする。
        これを入れないと smart-inbound で「置換日 → 打刻日」へ動く item が黙って
        落ち、置換パートが移動元の日を白紙化して訪問が消える。

        手動の apply-inbound には広げない (2026-09-11 レビュー指摘): 曜日チップで
        選んだ日「だけ」を直すつもりの操作で、選択外の日に居る訪問が動くのは
        驚き最小の原則に反する (置換パートが無いので消える危険も無い)。
        """
        if day_set is None:
            return True
        if before_date in day_set:
            return True
        if not allow_incoming_date_change or item.action != "date_change":
            return False
        try:
            after_day = int(str((item.after or {}).get("date")))
        except (TypeError, ValueError):
            return False
        after_date = day_to_date(after_day, week_start, week_end)
        return after_date is not None and after_date in day_set

    # 同行由来 staff2 のラウンドトリップ汚染防止 (設計 §9 / 一般化 §3-5): CareFlow が
    # 職員名2 としてカイポケへ送った同行スタッフが逆取込で staff2 として返ってきたとき、
    # それを「要2名患者」として secondary_staff_id へ書き戻す / required_staff_count=2 へ
    # 昇格させると汚染が起きる。既存の同行リンクと一致する staff2 は同行由来とみなし
    # 反映しない (同行は accompaniments が唯一の正典)。
    #
    # **判定① は kind を問わない** (一般化 §3-5): 新人同行 (kind='trainee') も一般スタッフの
    # 同行 (kind='support') も CSV では等しく職員名2 に載る = 同じ経路で返ってくるため、
    # 「新人かどうか」ではなく「**そのリンクが実在するかどうか**」で判定するのが正しい。
    # 下 3 本のヘルパーは kind でフィルタせず全同行リンクを返すので、集合の汎化はここで
    # 完了している (新人限定なのは後述の判定② だけ)。staff2 判定を持つのは edit と add の
    # 2 経路だけ (delete は訪問をキャンセルするだけで staff2 を読まない)。
    # - edit 経路: 実在 visit を visit_id で突合 (直リンク ∪ コースリンク・N+1 回避)。
    #   visit のコースは変わらないので、現在の course_id のリンクを混ぜてよい。
    # - add 経路: 新設 visit が張り付く**新しい**コースの course-level リンクで突合。
    #   復活枠 (revive) はそこへ **visit 直リンクのみ**を足す — 復活は course_id を
    #   付け替えるため、旧コースのリンクを混ぜると誤マッチする (レビュー MEDIUM-2)。
    # いずれも「同行スタッフ集合への membership 判定」(複数同行リンク時の last-wins
    # 非決定性で誤って secondary へ書き戻す汚染を防ぐ — Phase 3 レビュー MINOR-2)。
    accompaniment_by_visit = await resolve_accompaniment_staff_by_visit(db, list(index.values()))
    accompaniment_direct_by_visit = await resolve_direct_accompaniment_staff_by_visit(
        db, list(index.values())
    )
    accompaniment_by_course = await resolve_accompaniment_staff_by_course(
        db, list(course_idx.by_id.keys())
    )

    # 取込由来 (source='import') の visit 直リンク: visit_id → {staff_id: [accompaniment.id]}。
    # カイポケで担当2 が外れた/替わったとき、取込が張った同行だけを外すのに使う
    # (2026-10-01・9/24 修復 #4 の根治)。画面で人が張った同行 ('manual'/'default') と
    # コースリンクは外さない (人の判断を取込で黙って消さない)。
    import_acc_by_visit: dict[uuid.UUID, dict[uuid.UUID, list[uuid.UUID]]] = {}
    if index:
        acc_rows = await db.execute(
            select(
                Accompaniment.id, Accompaniment.visit_id, Accompaniment.accompanying_staff_id
            ).where(
                Accompaniment.visit_id.in_([v.id for v in index.values()]),
                Accompaniment.target_type == "visit",
                Accompaniment.source == ACCOMPANIMENT_SOURCE_IMPORT,
            )
        )
        for acc_id, acc_vid, acc_sid in acc_rows.all():
            import_acc_by_visit.setdefault(acc_vid, {}).setdefault(acc_sid, []).append(acc_id)

    def _remember_accompaniment(visit_id: uuid.UUID, staff_id: uuid.UUID) -> None:
        """自動作成した同行リンクを突合集合へ反映する (同一実行内の二重 INSERT 予防).

        1 回の apply に同じ訪問の item が 2 つ入っていると (名寄せ差の delete+add 等)、
        2 つ目が判定② をもう一度通って同じリンクを INSERT しようとし UNIQUE
        (staff, visit_id) で落ちる。作成直後に集合へ足しておけば 2 つ目は判定① へ
        落ちて何もしない。edit / add / 復活枠の 3 経路すべてから呼ぶ。
        """
        accompaniment_by_visit.setdefault(visit_id, set()).add(staff_id)
        accompaniment_direct_by_visit.setdefault(visit_id, set()).add(staff_id)

    # 案B (設計 §9 拡張・PO承認 2026-07-12): カイポケ側 staff2 がリンク未作成でも新人
    # (is_trainee) なら「要2名患者」化せず同行リンクを自動作成する。判定用に active・
    # 未削除の新人 staff id を1クエリでロード (N+1 回避)。match_name で解決した staff.id
    # がこの集合に含まれるかで判定 2 (自動同行化) と判定 3 (実スタッフの要2名化) を分岐。
    #
    # **一般化しない** (一般化 §3-5 で意図的に見送り): 判定② を一般スタッフへ開放すると、
    # 本当に 2 名体制で入った訪問まで「同行」に化けて要2名化が消える。リンクの無い
    # 一般スタッフの staff2 は従来どおり判定③ (2名体制) へ落とす。
    # (staff1 が新人のときの ⚠警告注記も同じ集合を使う。)
    trainee_ids: set[uuid.UUID] = set(
        (
            await db.scalars(
                select(Staff.id).where(
                    Staff.is_trainee.is_(True),
                    Staff.status == "active",
                    Staff.deleted_at.is_(None),
                )
            )
        ).all()
    )

    # 患者 → 拠点 (コース解決に使う)。
    pids = {it.patient_id for it in items if it.patient_id is not None}
    patient_office: dict[uuid.UUID, uuid.UUID] = {}
    # 患者ステータス連動 Phase 2 (設計 §7-3(d)): 非稼働患者は **add しない**。
    patient_status: dict[uuid.UUID, str | None] = {}
    if pids:
        prows = (await db.scalars(select(Patient).where(Patient.id.in_(pids)))).all()
        patient_office = {
            p.id: p.primary_office_id for p in prows if p.primary_office_id is not None
        }
        patient_status = {p.id: p.status for p in prows}

    # 事前パスで解決した visit のキャッシュ。循環スワップの一時退避中は
    # ``index`` のキーが動くため、退避後に index 経由で引き直すと見失う。
    resolved_cache: dict[uuid.UUID, Visit] = {}

    async def _resolve_visit(item: CorrectionSheetItem, target_date: date) -> Visit | None:
        cached = resolved_cache.get(item.id)
        if cached is not None and cached.deleted_at is None:
            return cached
        b = item.before or {}
        st = parse_hhmm(str(b.get("start_time") or ""))
        visit: Visit | None = None
        if item.visit_id is not None:
            visit = await db.get(Visit, item.visit_id)
            if visit is not None and visit.deleted_at is not None:
                visit = None
        if visit is None and st is not None and item.patient_id is not None:
            visit = index.get((item.patient_id, target_date, st))
        return visit

    # --- コース丸ごと交代の検出 (事前パス・設計 §8-1 パターンA) --------------
    # 同じコース×日の planned 全訪問が「同じ新担当への変更」を示していれば、
    # 訪問を動かさずコースの担当を替える (現実 = その日の回りを丸ごと交代)。
    planned_by_course: dict[tuple[uuid.UUID, date], set[uuid.UUID]] = {}
    for v in index.values():
        if v.status == "planned" and v.course_id is not None:
            planned_by_course.setdefault((v.course_id, v.visit_date), set()).add(v.id)

    takeover_votes: dict[tuple[uuid.UUID, date], dict[uuid.UUID, set[uuid.UUID]]] = {}
    for it in items:
        if it.action != "edit" or it.patient_id is None:
            continue
        b, a = it.before or {}, it.after or {}
        if (b.get("staff1") or "") == (a.get("staff1") or "") or not (a.get("staff1") or ""):
            continue
        try:
            d = int(str(b.get("date") or a.get("date")))
        except (TypeError, ValueError):
            continue
        td = day_to_date(d, week_start, week_end)
        if td is None or not _in_day_scope(it, td):
            continue
        vv = await _resolve_visit(it, td)
        if vv is None or vv.course_id is None:
            continue
        sid_str = match_name(str(a.get("staff1")), staff_index)
        if not sid_str:
            continue
        takeover_votes.setdefault((vv.course_id, td), {}).setdefault(uuid.UUID(sid_str), set()).add(
            vv.id
        )

    takeover: dict[tuple[uuid.UUID, date], uuid.UUID] = {}
    for tkey, votes in takeover_votes.items():
        if len(votes) != 1:
            continue
        sid, vids = next(iter(votes.items()))
        if vids and vids == planned_by_course.get(tkey, set()):
            takeover[tkey] = sid

    # ⛔ NG スタッフ警告 (Phase 3・設計書 §6 末尾): 取込適用後に「担当スタッフ ×
    # その担当が回る患者」が NG ペア (patient_ng_staff) になる組を集める。
    # **警告のみ・取込はブロックしない** (カイポケが正)。照会は末尾で 1 回だけ行い、
    # 実適用 (dry_run=False) では照会そのものを走らせない (apply の挙動は不変)。
    ng_pairs: list[NgPair] = []
    # 休み設計 §4-2 H-b: 取込後に担当が付く訪問の枠 (職員, 日, 開始, 終了)。dry-run で照会。
    leave_slots: list[LeaveSlot] = []
    patient_by_visit_id = {v.id: v.patient_id for v in index.values()}
    for (takeover_course_id, takeover_date), takeover_sid in takeover.items():
        takeover_course = course_idx.by_id.get(takeover_course_id)
        takeover_code = str(takeover_course.code) if takeover_course is not None else None
        for vid in planned_by_course.get((takeover_course_id, takeover_date), set()):
            pid = patient_by_visit_id.get(vid)
            if pid is not None:
                ng_pairs.append((pid, takeover_sid, takeover_date, takeover_code))

    # --- 移動グラフの事前パス (スワップ/玉突き対応・2026-08-24 本番障害の根治) ---
    # 事故: 井川様の訪問 2 件が 8/10 ↔ 8/13 (同時刻 13:00) の日付入れ替えとして
    # date_change に出た際、移動先の占有チェックが **両方を failed** にした
    # (どちらを先に処理しても相手が枠に居座る恒久デッドロック)。
    #
    # 対策: 移動系 item の「移動元キー → 移動先キー」を先に洗い出し、
    #   * 玉突き (A→B, B→C)  … 依存の深い順に並べ替えるだけで自然に解ける
    #   * 循環  (A↔B / A→B→C→A) … 循環メンバーを一旦マイクロ秒付きの仮枠へ退避して
    #     から順に確定する (savepoint で循環単位を原子化・``_cycle_open/_cycle_close``)
    # 移動先を塞ぐのが **バッチ外** の訪問なら従来どおり item 単位 failed のまま。
    #
    # 各ノードの出次数は高々 1 (移動先キーを占有する mover は多くて 1 件) の
    # 関数グラフなので、単純な追跡で鎖と循環を分類できる。
    move_visit_of_item: dict[uuid.UUID, uuid.UUID] = {}
    move_visit_obj: dict[uuid.UUID, Visit] = {}
    move_dst: dict[uuid.UUID, tuple[uuid.UUID, date, time]] = {}
    move_by_src: dict[tuple[uuid.UUID, date, time], uuid.UUID] = {}
    for it in items:
        if it.action not in ("edit", "date_change") or it.patient_id is None:
            continue
        b, a = it.before or {}, it.after or {}
        try:
            d = int(str(b.get("date") or a.get("date")))
        except (TypeError, ValueError):
            continue
        td = day_to_date(d, week_start, week_end)
        if td is None or not _in_day_scope(it, td):
            continue
        mv = await _resolve_visit(it, td)
        if mv is None:
            continue
        resolved_cache[it.id] = mv
        if mv.status == VISIT_STATUS_CANCELLED or mv.id in move_visit_obj:
            continue
        s_after = parse_hhmm(str(a.get("start_time") or ""))
        e_after = parse_hhmm(str(a.get("end_time") or ""))
        nd: date | None = None
        if it.action == "date_change":
            try:
                nd = day_to_date(int(str(a.get("date"))), week_start, week_end)
            except (TypeError, ValueError):
                nd = None
        moved_time = (s_after is not None and s_after != mv.start_time) or (
            e_after is not None and e_after != mv.end_time
        )
        moved_date = nd is not None and nd != mv.visit_date
        if not (moved_time or moved_date):
            continue
        if moved_date and mv.id in checked_in_ids:
            continue  # 打刻済みは別の日へ動かさない (本体の分岐で failed) — 移動グラフに入れない
        src_key = (mv.patient_id, mv.visit_date, mv.start_time)
        dst_key = (
            it.patient_id,
            nd if (moved_date and nd is not None) else td,
            s_after if s_after is not None else mv.start_time,
        )
        if src_key == dst_key:
            continue
        move_visit_of_item[it.id] = mv.id
        move_visit_obj[mv.id] = mv
        move_dst[mv.id] = dst_key
        move_by_src.setdefault(src_key, mv.id)

    def _blocked_by(vid: uuid.UUID) -> uuid.UUID | None:
        """vid の移動先を塞いでいる「バッチ内でこれから移動する訪問」。"""
        nxt = move_by_src.get(move_dst[vid])
        return nxt if nxt is not None and nxt != vid else None

    cycle_group_of_visit: dict[uuid.UUID, int] = {}
    tail_group_of_visit: dict[uuid.UUID, int | None] = {}
    depth_of_visit: dict[uuid.UUID, int] = {}
    cycle_members: dict[int, list[Visit]] = {}
    next_group = 0
    for start_vid in list(move_visit_obj):
        if start_vid in depth_of_visit:
            continue
        path: list[uuid.UUID] = []
        pos: dict[uuid.UUID, int] = {}
        cur: uuid.UUID | None = start_vid
        tail_group: int | None = None
        start_depth = 0
        while cur is not None:
            if cur in pos:  # 循環を検出 — path[pos[cur]:] が循環メンバー
                g = next_group
                next_group += 1
                cycle_members[g] = []
                for m in path[pos[cur] :]:
                    cycle_group_of_visit[m] = g
                    tail_group_of_visit[m] = g
                    depth_of_visit[m] = 0
                    cycle_members[g].append(move_visit_obj[m])
                tail_group = g
                start_depth = 1
                path = path[: pos[cur]]
                break
            if cur in depth_of_visit:  # 既に分類済みの鎖へ合流
                tail_group = tail_group_of_visit.get(cur)
                start_depth = depth_of_visit[cur] + 1
                break
            pos[cur] = len(path)
            path.append(cur)
            cur = _blocked_by(cur)
        for i, m in enumerate(reversed(path)):
            depth_of_visit[m] = start_depth + i
            tail_group_of_visit[m] = tail_group

    cycle_group_of_item: dict[uuid.UUID, int] = {}
    cycle_items: dict[int, list[CorrectionSheetItem]] = {}
    order_meta: dict[uuid.UUID, tuple[int, int]] = {}
    for it in items:
        mvid = move_visit_of_item.get(it.id)
        if mvid is None:
            continue
        tg = tail_group_of_visit.get(mvid)
        # phase: 0 = 循環と無関係 / g+1 = 循環グループ g とその後続。
        # depth: 0 = 依存なし (従来位置) / n = n 件の移動を待つ。
        order_meta[it.id] = (0 if tg is None else tg + 1, depth_of_visit.get(mvid, 0))
        cg = cycle_group_of_visit.get(mvid)
        if cg is not None:
            cycle_group_of_item[it.id] = cg
            cycle_items.setdefault(cg, []).append(it)

    # 適用順序: キャンセル/変更 → 追加 (設計 §8 共通原則)。delete で空いた同時刻の
    # 枠へ add が入る玉突きケースを確実に成立させるため明示ソートする (安定ソート
    # なので同アクション内の相対順序は保たれる)。2026-07-26 まではシート挿入順に
    # 依存しており、同時刻の delete+add ペアが順序次第で失敗していた。
    # 2026-08-24 追加: 移動系は上で求めた (phase, depth) で並べ替える。依存の無い
    # item は (0, 0) = 従来位置のままなので、既存の並びは実質変わらない。
    # 2026-10-01: delete を変更系より**先に**並べる。移動先の枠を同じ実行の delete が
    # 取り消す場合 (9/24 の跨ぎ date_change と移動先 delete の同居)、先に取消を
    # 済ませておかないと移動側の占有チェックがその枠を「生きた予定」と見て failed
    # にする (下の release_occupant)。delete は他の item の移動先/移動元を変えない
    # ので、変更系どうしの (phase, depth) の並びはそのまま保たれる。
    items = sorted(
        items,
        key=lambda it: (
            it.action == "add",
            it.action != "delete",
            *order_meta.get(it.id, (0, 0)),
        ),
    )
    # この実行で「キャンセルされる予定」の visit id 集合。dry-run では status を
    # 書き換えないため、add 側の復活判定 (下記) の予測に使う (dry-run の結果が
    # 実適用と一致するように)。
    pending_cancelled: set[uuid.UUID] = set()

    # --- 予定外訪問の昇格ペア (2026-10-01) ------------------------------------
    # 予定外訪問 (is_unplanned) と、同じ患者・同じ日・近い時刻のカイポケ行が
    # 「delete (予定外訪問) + add (カイポケ行)」に割れて出ることがある (サービス内容
    # の違い等で突合されなかったとき)。そのまま適用すると予定外訪問は打刻済みで
    # 残り (取り消さない)、カイポケ行が別の訪問として増えて二重になる。
    # 組を先に見つけ、add は予定外訪問を昇格させる (新しい訪問を作らない)・
    # delete は昇格に回す (結果の文言は add の成否が出てから確定する・ループ後)。
    #
    # 組み方 (2026-10-01 レビュー): 60 分以内の (add, 予定外訪問) の候補を**全部**
    # 集めて差の小さい順に 1 対 1 で割り当てる (add の並び順で先着させない —
    # 9:00 と 10:00 の add に 9:40 の打刻なら 10:00 と組む)。さらに add の担当1 が
    # 予定外訪問の担当 (primary) か打刻した職員であることを条件にする。担当が違えば
    # 昇格させず、add は通常どおり追加・delete は打刻済みのため残す (注記で人に渡す)。
    promote_by_add: dict[uuid.UUID, Visit] = {}
    promote_delete_of_add: dict[uuid.UUID, uuid.UUID] = {}
    promote_delete_items: set[uuid.UUID] = set()
    staff_mismatch_by_add: dict[uuid.UUID, Visit] = {}
    promote_delete_result: dict[uuid.UUID, tuple[InboundItemResult, CorrectionSheetItem]] = {}
    # --- 打刻済みの予定の時刻移動 (2026-11-09・11/9 川上様ほか 4 件の根治) ---
    # 打刻済みの通常の予定も、カイポケで時刻が変わりサービス区分も違うと
    # 「delete + add」に割れる (diff engine の Pass 2 は区分が同じ組しか結ばない)。
    # delete は打刻済みのため止まり、add が空の予定を足して同じ日に 2 件残っていた。
    # 予定外訪問の昇格と同じ組み方 (60 分以内・担当条件・差の小さい順に 1 対 1) で組み、
    # add では打刻のある予定をカイポケの時刻へ移す (新しい訪問は作らない)。
    # 予定外訪問の昇格との違い:
    #   * is_unplanned は変えない (通常の予定のまま)。注記・結果の文言・理由コードが別。
    #   * 移す先の枠に「取り消し済みで打刻の無い予定」が居れば、それを論理削除して
    #     から移す (以前の取込で取り消した枠。UNIQUE 枠を占有しているため)。
    # 2 名体制の旧形式 (visit_group_id で 2 行) は組まない (従来どおり要確認で人に渡す)。
    move_visit_ids: set[uuid.UUID] = set()
    # add の id → 移す前に論理削除する、移す先の枠の取り消し済みの予定。
    move_release_by_add: dict[uuid.UUID, Visit] = {}
    # 移せなかったときの delete 側の文言 (打刻済みのため取り消していません)。
    move_delete_fallback: dict[uuid.UUID, str] = {}
    # この実行の delete で取り消す、打刻の無い通常の予定 (visit id → delete の item id)。
    # 移す先の枠に居ても、取り消し済みの枠と同じく退かしてよい (2026-11-09 レビュー:
    # delete(13:00) + delete(14:00 打刻済み) + add(13:00) で 13:00 が復活し二重になった)。
    same_run_delete_item_of: dict[uuid.UUID, uuid.UUID] = {}
    # add が先に退かした枠の delete の item id (並びは delete が先なので通常は来ない保険)。
    # (item id → 退かした訪問の番号・結果の visit_id に使う)
    move_released_delete_items: dict[uuid.UUID, uuid.UUID] = {}
    unplanned_deletes: list[tuple[CorrectionSheetItem, Visit]] = []
    for it in items:
        if it.action != "delete" or it.patient_id is None:
            continue
        try:
            d = int(str((it.before or {}).get("date")))
        except (TypeError, ValueError):
            continue
        td = day_to_date(d, week_start, week_end)
        if td is None or not _in_day_scope(it, td):
            continue
        uv = await _resolve_visit(it, td)
        if uv is None or uv.status == VISIT_STATUS_CANCELLED:
            continue
        if uv.is_unplanned:
            unplanned_deletes.append((it, uv))
        elif uv.id in checked_in_ids and uv.visit_group_id is None:
            unplanned_deletes.append((it, uv))
            move_visit_ids.add(uv.id)
            move_delete_fallback[it.id] = (
                f"{td.month}/{td.day} {(it.before or {}).get('start_time') or ''} は"
                f"{CHECKED_IN_KEEP_DETAIL}"
            )
        elif uv.id not in checked_in_ids:
            same_run_delete_item_of.setdefault(uv.id, it.id)
    if unplanned_deletes:
        candidates: list[
            tuple[int, int, CorrectionSheetItem, CorrectionSheetItem, Visit, Visit | None]
        ] = []
        seq = 0
        for it in items:
            if it.action != "add" or it.patient_id is None:
                continue
            a = it.after or {}
            try:
                td = day_to_date(int(str(a.get("date"))), week_start, week_end)
            except (TypeError, ValueError):
                continue
            st = parse_hhmm(str(a.get("start_time") or ""))
            if td is None or st is None or not _in_day_scope(it, td):
                continue
            occupant = index.get((it.patient_id, td, st))
            sid_str = match_name(str(a.get("staff1") or ""), staff_index)
            add_sid = uuid.UUID(sid_str) if sid_str else None
            for del_it, uv in unplanned_deletes:
                if uv.patient_id != it.patient_id or uv.visit_date != td:
                    continue
                release: Visit | None = None
                if occupant is not None and occupant.id != uv.id:
                    # 打刻済みの予定の移動に限り、枠に居るのが「取り消し済み (または
                    # この実行の delete で取り消す) で打刻の無い予定」なら、それを論理
                    # 削除して移す (11/9 川上様の 13:00)。
                    # らく助側の意思による取消 (⇧送信前) と旧形式の 2 名体制は退かさない。
                    if (
                        uv.id in move_visit_ids
                        and (
                            occupant.status == VISIT_STATUS_CANCELLED
                            or occupant.id in same_run_delete_item_of
                        )
                        and occupant.id not in checked_in_ids
                        and occupant.source not in VISIT_SOURCES_LOCAL_CANCEL
                        and occupant.visit_group_id is None
                    ):
                        release = occupant
                    else:
                        continue  # カイポケ行の枠に別の訪問が居る → 従来の add の判定に任せる
                gap = _minutes_between(uv.start_time, st)
                if gap > UNPLANNED_MATCH_MINUTES:
                    continue
                if not _unplanned_staff_ok(uv, add_sid):
                    if uv.id not in move_visit_ids:
                        staff_mismatch_by_add.setdefault(it.id, uv)
                    continue
                seq += 1
                candidates.append((gap, seq, it, del_it, uv, release))
        for _gap, _seq, add_it, del_it, uv, release in sorted(
            candidates, key=lambda c: (c[0], c[1])
        ):
            if add_it.id in promote_by_add or del_it.id in promote_delete_items:
                continue
            promote_by_add[add_it.id] = uv
            promote_delete_of_add[add_it.id] = del_it.id
            promote_delete_items.add(del_it.id)
            if release is not None:
                move_release_by_add[add_it.id] = release
        for add_id in list(staff_mismatch_by_add):
            if add_id in promote_by_add or staff_mismatch_by_add[add_id].id in {
                v.id for v in promote_by_add.values()
            }:
                staff_mismatch_by_add.pop(add_id)

    # --- 循環スワップの一時退避 (savepoint で循環単位を原子化) ----------------
    # 循環グループの item は上のソートで**連続**して並ぶので、グループの入り口で
    # 退避 (+savepoint)・出口で確定 (commit) または巻き戻し (rollback) する。
    # 巻き戻し時は循環メンバー全員を failed に統一する — 半端に仮値 (マイクロ秒付き
    # start_time) のまま commit されることが絶対にないようにするため。
    parked_start: dict[uuid.UUID, time] = {}
    park_seq = 0
    cycle_ctx: dict[str, Any] = {
        "group": None,
        "sp": None,
        "visits": [],
        "result_start": 0,
        "counts": None,
        "courses": None,
    }

    async def _cycle_open(g: int) -> None:
        nonlocal park_seq
        by_id: dict[uuid.UUID, Visit] = {}
        for m in cycle_members.get(g, []):
            for pv in await _group_partners(db, m):
                by_id[pv.id] = pv
        members = list(by_id.values())
        sp = None
        courses = None
        if not dry_run:
            # savepoint より前の未 flush 変更が rollback で失われないように先に流す。
            await db.flush()
            sp = await db.begin_nested()
            courses = (
                dict(course_idx.by_id),
                dict(course_idx.by_staff),
                {k: set(v) for k, v in course_idx.codes_in_use.items()},
            )
        for v in members:
            parked_start[v.id] = v.start_time
            index.pop((v.patient_id, v.visit_date, v.start_time), None)
        if not dry_run:
            for v in members:
                park_seq += 1
                v.start_time = parked_start_time(parked_start[v.id], park_seq)
            await db.flush()
        cycle_ctx.update(
            group=g,
            sp=sp,
            visits=members,
            result_start=len(summary.results),
            counts=(
                summary.cancelled,
                summary.updated,
                summary.added,
                summary.skipped,
                summary.failed,
            ),
            courses=courses,
        )

    def _resync_index(members: list[Visit]) -> None:
        """循環メンバーの索引キーを **今の実位置** へ張り直す (成功/巻き戻し共通)。

        グループ内では各 item が ``old_index_keys`` (= 自分の退避前キー) を pop して
        新位置を登録するが、同一患者の相互スワップでは 2 番目の member の退避前キーが
        **1 番目が確定した新位置キー**と一致するため、素直に pop すると先に確定した
        member が索引から消える (2026-08-24 レビュー HIGH)。消えたまま後続の
        edit/date_change がその枠を狙うと占有チェックをすり抜け、flush で
        IntegrityError = 500 になる。グループを閉じる時点で全メンバーを実位置へ
        張り直せば、鎖・循環・ペアのどの形でも索引が実体と一致する。

        item 側で「退避中の visit は old_index_keys を空にする」案は採らなかった:
        それだけでは *パートナー* (visit_group_id で一緒に動く行) のキーが古いまま
        残り、しかも 3 件以上の循環で中間状態の索引が実体とずれたままになる。
        ここで一括に張り直す方が形に依存せず確実。
        """
        for v in members:
            for k in [key for key, vv in index.items() if vv.id == v.id]:
                index.pop(k, None)
            index[(v.patient_id, v.visit_date, v.start_time)] = v

    async def _cycle_close() -> None:
        g = cycle_ctx["group"]
        if g is None:
            return
        sp = cycle_ctx["sp"]
        members: list[Visit] = cycle_ctx["visits"]
        start: int = cycle_ctx["result_start"]
        group_results = summary.results[start:]
        # 仮値が残っている = どこかで確定に至らなかった (skipped 等) → 巻き戻す。
        stuck = (not dry_run) and any(v.start_time.microsecond != 0 for v in members)
        broken = stuck or any(r.outcome == "failed" for r in group_results)
        commit_failed = False
        if not broken and sp is not None:
            # 成功パス: savepoint の解放は flush を伴う。in-memory の占有チェックは
            # ``item.patient_id`` の枠しか見ない (= ペア訪問の相方や、索引ロード後に
            # 他セッションが差し込んだ行は視界の外) ため、UNIQUE 衝突がここで初めて
            # 表面化し得る。最後の砦として捕まえて巻き戻しパスへ落とし、仮値のまま /
            # 半端な配置のまま commit されることを防ぐ。
            # ※ 相方は常にグループごと一緒に動き、``uq_visits_pds_group_active`` は
            #   COALESCE(visit_group_id, NIL) を含む 4 列なので、相方由来の衝突は
            #   実際には起こらない (テスト
            #   ``test_paired_swap_does_not_collide_with_ungrouped_neighbour``)。
            #   ここは同時実行・将来の制約変更に対する保険。
            try:
                await sp.commit()
            except IntegrityError:
                commit_failed = True
                broken = True
                try:
                    await sp.rollback()
                except SQLAlchemyError:
                    # commit の内部で既に savepoint まで巻き戻っている場合がある。
                    pass
        if broken:
            if sp is not None:
                if not commit_failed:
                    await sp.rollback()
                # savepoint rollback は変更済みオブジェクトを expire する。async では
                # 期限切れ属性の遅延ロードが MissingGreenlet になるため読み直す。
                for obj in list(db.identity_map.values()):
                    state = sa_inspect(obj, raiseerr=False)
                    if state is not None and state.persistent and state.expired:
                        try:
                            await db.refresh(obj)
                        except SQLAlchemyError:  # 行ごと巻き戻っていれば捨てる
                            db.expunge(obj)
                by_id, by_staff, codes = cycle_ctx["courses"]
                course_idx.by_id = by_id
                course_idx.by_staff = by_staff
                course_idx.codes_in_use = codes
            del summary.results[start:]
            (
                summary.cancelled,
                summary.updated,
                summary.added,
                summary.skipped,
                summary.failed,
            ) = cycle_ctx["counts"]
            detail = "入れ替え（スワップ）の一括適用に失敗しました（差分を取り直してください）"
            for r in group_results:
                r.outcome = "failed"
                r.detail = detail
                summary.results.append(r)
                summary.failed += 1
            if not dry_run:
                for it in cycle_items.get(g, []):
                    it.comment = f"failed: {detail}"
        # 成功なら確定位置・巻き戻しなら元位置へ索引を揃える (どちらも実体と一致)。
        _resync_index(members)
        for v in members:
            parked_start.pop(v.id, None)
        cycle_ctx.update(group=None, sp=None, visits=[], courses=None)

    async def _cycle_sync(item: CorrectionSheetItem | None) -> None:
        """循環グループの境界を追従する (グループ外の item に移ったら閉じる)。"""
        g = cycle_group_of_item.get(item.id) if item is not None else None
        if cycle_ctx["group"] is not None and cycle_ctx["group"] != g:
            await _cycle_close()
        if g is not None and cycle_ctx["group"] is None:
            await _cycle_open(g)

    for item in items:
        await _cycle_sync(item)
        before = item.before or {}
        after = item.after or {}
        patient_name = str(before.get("user_name") or after.get("user_name") or "")

        def _finish(
            outcome: str,
            detail: str,
            target_date: date | None,
            *,
            reason: str = "",
            visit_id: uuid.UUID | None = None,
            moved_visit_id: uuid.UUID | None = None,
            partner_visit_ids: list[uuid.UUID] | None = None,
            _item=item,
            _pname=patient_name,
        ) -> None:
            summary.results.append(
                InboundItemResult(
                    item_id=str(_item.id),
                    action=_item.action,
                    outcome=outcome,
                    detail=detail,
                    patient_name=_pname,
                    date=target_date.isoformat() if target_date else "",
                    reason=reason,
                    visit_id=str(visit_id) if visit_id is not None else "",
                    moved_visit_id=str(moved_visit_id) if moved_visit_id is not None else "",
                    partner_visit_ids=[str(pid) for pid in partner_visit_ids or []],
                )
            )
            if outcome == "cancelled":
                summary.cancelled += 1
            elif outcome == "updated":
                summary.updated += 1
            elif outcome == "added":
                summary.added += 1
            elif outcome == "skipped":
                summary.skipped += 1
            else:
                summary.failed += 1
            if not dry_run:
                _item.comment = f"{outcome}: {detail}" if detail else outcome

        # --- 対象日の解決 (before 側が CareFlow の現在地) --------------------
        raw_day = before.get("date") or after.get("date")
        try:
            day = int(str(raw_day))
        except (TypeError, ValueError):
            _finish("failed", f"日付が解釈できません: {raw_day!r}", None)
            continue
        target_date = day_to_date(day, week_start, week_end)
        if target_date is None:
            _finish("failed", f"日付 {day} が週レンジ外です", None)
            continue
        if not _in_day_scope(item, target_date):
            continue  # 選択外の曜日 — 結果にも数えない (対象外)。

        # --- add: カイポケにのみ存在する予定 → visit INSERT (R-3b) -----------
        if item.action == "add":
            if item.patient_id is None:
                _finish("failed", "利用者名を CareFlow 患者に解決できませんでした", target_date)
                continue
            # 患者ステータス連動 Phase 2 (設計 §7-3(d)): 非稼働患者の予定を
            # カイポケから復活させない。落とすだけで例外は投げない。
            if not is_schedulable_status(patient_status.get(item.patient_id)):
                _finish(
                    "skipped",
                    f"{status_label(patient_status.get(item.patient_id))}のため追加しません"
                    "（カイポケの週間パターンを停止してください）",
                    target_date,
                    reason="inactive_patient",
                )
                continue
            start_new = parse_hhmm(str(after.get("start_time") or ""))
            end_new = parse_hhmm(str(after.get("end_time") or ""))
            if start_new is None or end_new is None:
                _finish("failed", "追加予定の時刻が解釈できません", target_date)
                continue
            existing = index.get((item.patient_id, target_date, start_new))
            revive: Visit | None = None
            # 予定外訪問の昇格 (事前パスで組にしたもの): 新しい訪問は作らない。
            promote = promote_by_add.get(item.id)
            if promote is not None and existing is not None and existing.id == promote.id:
                existing = None
            # 打刻済みの予定の移動で、移す先の枠に取り消し済みの予定が居る (事前パスで
            # 判定済み): 復活させず、移す直前に論理削除する (下の書き込み)。
            move_release = move_release_by_add.get(item.id) if promote is not None else None
            if move_release is not None:
                if existing is not None and existing.id == move_release.id:
                    existing = None
                else:
                    move_release = None
            if existing is not None:
                # cancelled も UNIQUE 枠 (0026: deleted_at IS NULL) を占有するため
                # INSERT できない。代わりに **キャンセル済みの枠を復活** させて
                # 上書きする (2026-07-26): 同一実行内の delete+add ペア (名寄せ差 =
                # 氏名の空白違い等で同一訪問が分解されるケース) が安全に収束する。
                # dry-run では delete が status を書かないため pending_cancelled で予測。
                #
                # 例外 = **らく助側の意思による取消** (VISIT_SOURCES_LOCAL_CANCEL =
                # 'manual_cancel' 今週だけ取消 (週空間 Phase E・week-cockpit-design.md
                # D1) / 'status_cancel' 患者ステータス連動の取消
                # (patient-status-schedule-design-2026-09-09.md §7-3(d)))。まだ⇧送信
                # していないだけなので、取込で黙って復活させると利用者の意思に反して
                # 訪問が戻る。⇧送信で delete をカイポケへ反映してから取り込ませる。
                # 取込 delete 由来の cancelled は従来どおり復活してよい。
                if existing.source in VISIT_SOURCES_LOCAL_CANCEL:
                    _finish(
                        "failed",
                        "らく助側で取消済みです（今週だけ取消／ステータス連動）。"
                        "⇧送信でカイポケへ反映してから取り込んでください",
                        target_date,
                        visit_id=existing.id,
                    )
                    continue
                if existing.status == VISIT_STATUS_CANCELLED or existing.id in pending_cancelled:
                    revive = existing
                else:
                    _finish(
                        "failed",
                        "同時刻の予定が既にあります（差分を取り直してください）",
                        target_date,
                        visit_id=existing.id,
                    )
                    continue
            staff1_name = str(after.get("staff1") or "")
            sid_str = match_name(staff1_name, staff_index) if staff1_name else None
            if not sid_str:
                _finish("failed", f"担当「{staff1_name}」を解決できませんでした", target_date)
                continue
            sid = uuid.UUID(sid_str)
            # 方針転換 (PO確定 2026-07-26): カイポケは最終的な「正」のため、担当1が
            # 新人 (is_trainee) でも現実として取り込む (拒否しない)。ただし
            # ⚠警告注記で可視化し、新人フラグ見直しの判断材料にする。
            # らく助発の割当経路 (Layer3/course PATCH/apply-staff-review) の封鎖は不変。
            trainee_note = (
                f"／⚠担当1「{staff1_name}」は新人です（単独訪問・新人フラグの見直しを検討）"
                if sid in trainee_ids
                else ""
            )
            staff2_name = str(after.get("staff2") or "")
            sid2: uuid.UUID | None = None
            accompaniment_sid2: uuid.UUID | None = None
            staff2_note = ""
            if staff2_name:
                sid2_str = match_name(staff2_name, staff_index)
                if sid2_str:
                    sid2 = uuid.UUID(sid2_str)
                else:
                    staff2_note = f"／担当2「{staff2_name}」未解決（1名で登録）"
            office_id = patient_office.get(item.patient_id)
            if office_id is None:
                _finish("failed", "患者の主担当拠点が特定できません", target_date)
                continue
            weekday = target_date.weekday()
            course = course_idx.by_staff.get((weekday, office_id, sid))
            # staff2 の 3 段階判定 (案B・設計 §9 拡張 / 一般化 §3-5):
            # ① 既存の同行リンクと一致 (**kind 不問** = 新人同行も一般スタッフの同行も) →
            #    secondary へ書かず要2名化もしない (ラウンドトリップ汚染防止)。
            #    突合先 = 訪問が**これから張り付く**コースのリンク ∪ (復活枠なら) その
            #    visit の **直リンクのみ**。
            #    直リンクを足す理由: 復活枠は visit を再利用するので、patient 単位で
            #    張った同行 (target_type='visit') が生き残っている。落とすと一般スタッフの
            #    同行が ③ へ流れて secondary へ書き戻される (一般化で露出した汚染経路)。
            #    直リンク**だけ**に絞る理由: 復活は course_id を新しいコースへ付け替える
            #    ため、その visit が今居る旧コースのリンクは復活後には効かない。混ぜると
            #    旧コースの同行者と同名の staff2 が ① へ誤マッチし、本物の 2 人目が
            #    secondary に書かれず消える (2026-08-17 レビュー MEDIUM-2)。
            # ② リンクは無いが新人 (is_trainee) → visit 新設後に同行リンクを自動作成し、
            #    secondary へは書かない・要2名化しない (盤面に2人目コース列の無い不整合を
            #    生む「要2名化」を避ける・PO指摘)。一般スタッフへは開放しない (上述)。
            # ③ 新人でない実スタッフ (リンク無し) → 従来どおり secondary +
            #    required_staff_count=2 (= 2名体制への昇格)。
            if sid2 is not None:
                linked: set[uuid.UUID] = set()
                if course is not None:
                    linked |= accompaniment_by_course.get(course.id, set())
                if revive is not None:
                    linked |= accompaniment_direct_by_visit.get(revive.id, set())
                if promote is not None:
                    linked |= accompaniment_direct_by_visit.get(promote.id, set())
                if sid2 in linked:
                    sid2 = None
                    staff2_note = "／担当2は同行のため未反映（要2名化しない）"
                elif sid2 in trainee_ids:
                    accompaniment_sid2 = sid2
                    sid2 = None
                    staff2_note = f"／担当2「{staff2_name}」は新人のため同行として取り込みました"
            course_note = f"コース{course.code}" if course is not None else "臨時コース新設"
            # ⛔ NG: 追加される訪問の担当 (1/2) × 患者。
            for ng_sid in (sid, sid2):
                if ng_sid is not None:
                    ng_pairs.append(
                        (
                            item.patient_id,
                            ng_sid,
                            target_date,
                            str(course.code) if course is not None else None,
                        )
                    )
                    leave_slots.append((ng_sid, target_date, start_new, end_new))
            revive_note = "・キャンセル済みの枠を復活" if revive is not None else ""
            detail = (
                f"{target_date.month}/{target_date.day} {after.get('start_time')} を追加"
                f"（担当 {staff1_name}・{course_note}{revive_note}）{staff2_note}{trainee_note}"
            )
            if item.id in staff_mismatch_by_add:
                detail += (
                    "／近い時刻に担当の違う予定外の訪問があります（別の訪問として追加・要確認）"
                )
            if promote is not None:
                # 巻き戻しで期限切れになった後にも読めるよう、番号を先に控える。
                promote_id = promote.id
                is_move = promote_id in move_visit_ids
                if is_move:
                    release_note = (
                        "・移す先の取り消し済みの枠を整理" if move_release is not None else ""
                    )
                    detail = (
                        f"{target_date.month}/{target_date.day} 打刻済みの予定"
                        f"（{promote.start_time.strftime('%H:%M')}）をカイポケの時刻 "
                        f"{after.get('start_time')} へ移します"
                        f"（担当 {staff1_name}・{course_note}{release_note}）"
                        f"{staff2_note}{trainee_note}"
                    )
                else:
                    detail = (
                        f"{target_date.month}/{target_date.day} 予定外の訪問"
                        f"（{promote.start_time.strftime('%H:%M')}）をカイポケの予定 "
                        f"{after.get('start_time')} として扱います"
                        f"（担当 {staff1_name}・{course_note}）{staff2_note}{trainee_note}"
                    )
                if not dry_run:
                    if course is None:
                        course = await ensure_temp_course(
                            db,
                            course_idx,
                            weekday=weekday,
                            office_id=office_id,
                            staff_id=sid,
                            now=now,
                        )
                        if course is None:
                            _finish("failed", "臨時コース枠（臨〜臨9）が満杯です", target_date)
                            continue
                    try:
                        async with db.begin_nested():
                            if move_release is not None:
                                # 取消行を論理削除して UNIQUE 枠を空ける。移動より**先に**
                                # flush する (同じ flush に載せると UPDATE の順序次第で
                                # 一意制約に当たる)。この実行の delete で取り消す枠は、
                                # delete が先に済んでいれば cancelled のはず (念のため)。
                                move_release.status = VISIT_STATUS_CANCELLED
                                move_release.deleted_at = now
                                _stamp_note(
                                    move_release,
                                    "取り消し済みの枠を打刻済みの予定の移動先として整理",
                                    today,
                                )
                                await db.flush()
                            # 打刻の付いた訪問の行をそのまま使う (status は訪問中/完了の
                            # まま・打刻/サイン/時刻の調整も残る)。予定欄はカイポケの
                            # 予定で上書きする。
                            promote.start_time = start_new
                            promote.end_time = end_new
                            if not is_move:
                                promote.is_unplanned = False
                            # source は edit 経路の昇格と同じ (VISIT_SOURCE_PROMOTED 参照)。
                            promote.source = VISIT_SOURCE_PROMOTED
                            promote.required_staff_count = 2 if sid2 is not None else 1
                            promote.primary_staff_id = sid
                            promote.secondary_staff_id = sid2
                            promote.course_id = course.id
                            _stamp_note(
                                promote,
                                "カイポケの時刻に合わせて移動（打刻済みの予定）"
                                if is_move
                                else "予定外の訪問をカイポケの予定として取込",
                                today,
                            )
                            await _replace_assignments(
                                db, promote, [s for s in (sid, sid2) if s is not None]
                            )
                            if accompaniment_sid2 is not None and (
                                accompaniment_sid2
                                not in accompaniment_direct_by_visit.get(promote.id, set())
                            ):
                                db.add(
                                    Accompaniment(
                                        accompanying_staff_id=accompaniment_sid2,
                                        target_type="visit",
                                        visit_id=promote.id,
                                        source=ACCOMPANIMENT_SOURCE_IMPORT,
                                        kind=resolve_accompaniment_kind(
                                            staff_map[accompaniment_sid2]
                                        ),
                                        created_by=None,
                                    )
                                )
                                _remember_accompaniment(promote.id, accompaniment_sid2)
                            await db.flush()
                    except IntegrityError:
                        # savepoint の巻き戻しで promote / move_release は期限切れになる。
                        # async では期限切れ属性の遅延ロードが MissingGreenlet になるため
                        # 読み直す (_cycle_close と同じ)。行ごと消えていれば索引から外す。
                        for obj in (promote, move_release):
                            if obj is None:
                                continue
                            try:
                                await db.refresh(obj)
                            except SQLAlchemyError:
                                for key in [k for k, vv in index.items() if vv is obj]:
                                    index.pop(key, None)
                                db.expunge(obj)
                        _finish(
                            "failed",
                            "打刻済みの予定の移動で衝突しました（差分を取り直してください）"
                            if is_move
                            else "予定外の訪問の昇格で衝突しました（差分を取り直してください）",
                            target_date,
                            visit_id=promote_id,
                        )
                        continue
                    item.visit_id = promote.id
                if move_release is not None:
                    released_del = same_run_delete_item_of.get(move_release.id)
                    if released_del is not None:
                        move_released_delete_items[released_del] = move_release.id
                for key in [
                    k
                    for k, vv in index.items()
                    if vv.id == promote.id
                    or (move_release is not None and vv.id == move_release.id)
                ]:
                    index.pop(key, None)
                index[(item.patient_id, target_date, start_new)] = promote
                _finish(
                    "updated",
                    detail,
                    target_date,
                    reason=CHECKED_IN_MOVED_REASON if is_move else UNPLANNED_PROMOTED_REASON,
                    visit_id=promote.id,
                )
                continue
            if not dry_run:
                if course is None:
                    course = await ensure_temp_course(
                        db,
                        course_idx,
                        weekday=weekday,
                        office_id=office_id,
                        staff_id=sid,
                        now=now,
                    )
                    if course is None:
                        _finish("failed", "臨時コース枠（臨〜臨9）が満杯です", target_date)
                        continue
                if revive is not None:
                    # 巻き戻しで期限切れになった後にも読めるよう、番号を先に控える。
                    revive_id = revive.id
                    # キャンセル済み (または本実行でキャンセルされた) 同時刻の枠を
                    # 復活させ、カイポケの内容で上書きする (INSERT しない = UNIQUE 安全)。
                    # visit_group_id は保持する: ペア相手も同じ delete+add 復活を
                    # 通るためリンクは正しく残り、相手がキャンセルのままでも表示・
                    # 集計は cancelled 除外のため実害がない。
                    # savepoint で item 単位に隔離 (INSERT 経路と同じ方針・
                    # 想定外の IntegrityError でバッチを巻き添えにしない)。
                    try:
                        async with db.begin_nested():
                            revive.status = "planned"
                            revive.start_time = start_new
                            revive.end_time = end_new
                            revive.source = "import"
                            revive.required_staff_count = 2 if sid2 is not None else 1
                            revive.primary_staff_id = sid
                            revive.secondary_staff_id = sid2
                            revive.course_id = course.id
                            _stamp_note(revive, "カイポケ取込で復活", today)
                            await _replace_assignments(
                                db, revive, [s for s in (sid, sid2) if s is not None]
                            )
                            # 案B②: 復活枠へ新人 staff2 の同行リンクを自動作成。
                            # 冪等ガードは **直リンク集合** で見る — UNIQUE は
                            # (staff, visit_id) なので、コースリンクの有無は衝突と無関係。
                            if accompaniment_sid2 is not None and (
                                accompaniment_sid2
                                not in accompaniment_direct_by_visit.get(revive.id, set())
                            ):
                                db.add(
                                    Accompaniment(
                                        accompanying_staff_id=accompaniment_sid2,
                                        target_type="visit",
                                        visit_id=revive.id,
                                        source=ACCOMPANIMENT_SOURCE_IMPORT,
                                        kind=resolve_accompaniment_kind(
                                            staff_map[accompaniment_sid2]
                                        ),
                                        created_by=None,
                                    )
                                )
                                _remember_accompaniment(revive.id, accompaniment_sid2)
                    except IntegrityError:
                        _finish(
                            "failed",
                            "復活時に衝突しました（差分を取り直してください）",
                            target_date,
                            visit_id=revive_id,
                        )
                        continue
                    item.visit_id = revive.id
                    _finish("added", detail, target_date, visit_id=revive.id)
                    continue
                new_visit = Visit(
                    patient_id=item.patient_id,
                    visit_date=target_date,
                    start_time=start_new,
                    end_time=end_new,
                    type="regular",
                    status="planned",
                    # 取込由来として識別・週再生成からも保護される。
                    source="import",
                    required_staff_count=2 if sid2 is not None else 1,
                    primary_staff_id=sid,
                    secondary_staff_id=sid2,
                    course_id=course.id,
                )
                _stamp_note(new_visit, "カイポケ側で追加された予定", today)
                # 索引が万一古くても UNIQUE 衝突を savepoint で item 単位の failed に
                # 留める (バッチ全体を巻き添えにしない)。
                try:
                    async with db.begin_nested():
                        db.add(new_visit)
                        await db.flush()
                        await _replace_assignments(
                            db, new_visit, [s for s in (sid, sid2) if s is not None]
                        )
                        # 案B②: 新人 staff2 を同行リンク (visit 直リンク) として自動作成。
                        # flush 後 = new_visit.id が確定してから。source は 'import'
                        # (mig 0084 で CHECK を 3 値へ拡張・2026-09-16)。画面から人が
                        # 張ったリンクと取込が機械的に張ったリンクを後から区別するため。
                        # 既定の再展開が上書きしない挙動は 'manual' と同じ。UNIQUE(staff,
                        # visit_id) が冪等を担保 (新設 visit の id は毎回新規のため衝突なし)。
                        if accompaniment_sid2 is not None:
                            db.add(
                                Accompaniment(
                                    accompanying_staff_id=accompaniment_sid2,
                                    target_type="visit",
                                    visit_id=new_visit.id,
                                    source=ACCOMPANIMENT_SOURCE_IMPORT,
                                    kind=resolve_accompaniment_kind(staff_map[accompaniment_sid2]),
                                    created_by=None,
                                )
                            )
                            _remember_accompaniment(new_visit.id, accompaniment_sid2)
                except IntegrityError:
                    _finish(
                        "failed",
                        "同時刻の予定と衝突しました（差分を取り直してください）",
                        target_date,
                    )
                    continue
                index[(item.patient_id, target_date, start_new)] = new_visit
                item.visit_id = new_visit.id
                _finish("added", detail, target_date, visit_id=new_visit.id)
                continue
            # dry_run: 復活させる枠は番号が決まっている。新しく作る訪問はまだ番号が無い。
            _finish(
                "added", detail, target_date, visit_id=revive.id if revive is not None else None
            )
            continue

        # --- 対象 visit の特定 ----------------------------------------------
        if item.id in move_released_delete_items:
            # 打刻済みの予定の移動先として、add が先にこの枠を取り消して整理した。
            # 索引ではもう移した予定がこの時刻に居るので、引き直さずに終える。
            _finish(
                "cancelled",
                f"{target_date.month}/{target_date.day} {before.get('start_time') or ''} をキャンセル",
                target_date,
                visit_id=move_released_delete_items[item.id],
            )
            continue
        if item.patient_id is None:
            _finish("failed", "利用者名を CareFlow 患者に解決できませんでした", target_date)
            continue
        visit = await _resolve_visit(item, target_date)
        if visit is None:
            _finish("failed", "対象の訪問が CareFlow に見つかりません", target_date)
            continue
        if visit.status == VISIT_STATUS_CANCELLED:
            _finish("skipped", "既にキャンセル済み", target_date, visit_id=visit.id)
            continue

        partners = await _group_partners(db, visit)
        # 循環スワップで一時退避中なら、比較・表示は**退避前**の start_time で行う
        # (退避はマイクロ秒だけの仮値なので %H:%M は同じだが等値比較がずれる)。
        cur_start = parked_start.get(visit.id, visit.start_time)

        # --- delete → キャンセル ---------------------------------------------
        if item.action == "delete":
            if item.id in promote_delete_items:
                # 近い時刻のカイポケ行 (add) がこの予定外訪問を予定へ昇格させる予定。
                # 文言と結果は add の成否が出てからループ後に確定する
                # (add が失敗したら「打刻済みのため取り消していません」へ直す)。
                # 打刻済みの通常の予定の移動 (2026-11-09) も同じ扱い。
                if item.id in move_delete_fallback:
                    _finish(
                        "skipped",
                        "打刻済みの予定は取り消しません（近い時刻のカイポケの行で予定に合わせます）",
                        target_date,
                        reason=CHECKED_IN_MOVED_REASON,
                        visit_id=visit.id,
                    )
                else:
                    _finish(
                        "skipped",
                        "予定外の訪問は取り消しません（近い時刻のカイポケの行で予定に合わせます）",
                        target_date,
                        reason=UNPLANNED_PROMOTED_REASON,
                        visit_id=visit.id,
                    )
                promote_delete_result[item.id] = (summary.results[-1], item)
                continue
            # 打刻済みの訪問は取り消さない (2026-10-01・9/23 藤原様の事故の根治)。
            # 取り消すと訪問した事実がモニターから消える。カイポケとの食い違いは
            # 人が判断するので failed (要確認) として結果と通知に残す。
            if any(v.id in checked_in_ids for v in partners):
                _finish(
                    "failed",
                    f"{target_date.month}/{target_date.day} "
                    f"{before.get('start_time') or ''} は{CHECKED_IN_KEEP_DETAIL}",
                    target_date,
                    reason=CHECKED_IN_REASON,
                    visit_id=visit.id,
                )
                continue
            for v in partners:
                pending_cancelled.add(v.id)  # add 側の復活判定用 (dry-run でも記録)
                if not dry_run:
                    v.status = VISIT_STATUS_CANCELLED
                    _stamp_note(v, IMPORT_CANCEL_NOTE, today)
            _finish(
                "cancelled",
                f"{target_date.month}/{target_date.day} {before.get('start_time') or ''} をキャンセル",
                target_date,
                visit_id=visit.id,
                partner_visit_ids=[v.id for v in partners if v.id != visit.id],
            )
            continue

        # --- edit / date_change → 時刻・日付の変更 ---------------------------
        start_after = parse_hhmm(str(after.get("start_time") or ""))
        end_after = parse_hhmm(str(after.get("end_time") or ""))
        new_date: date | None = None
        if item.action == "date_change":
            try:
                after_day = int(str(after.get("date")))
            except (TypeError, ValueError):
                after_day = -1
            new_date = day_to_date(after_day, week_start, week_end)
            if new_date is None:
                _finish(
                    "failed",
                    f"変更後の日付 {after.get('date')!r} が週レンジ外です",
                    target_date,
                    visit_id=visit.id,
                )
                continue

        time_changed = (start_after is not None and start_after != cur_start) or (
            end_after is not None and end_after != visit.end_time
        )
        date_changed = new_date is not None and new_date != visit.visit_date
        final_date = new_date if (date_changed and new_date is not None) else target_date
        weekday = final_date.weekday()

        # 打刻済みの訪問 (2 名体制の相方を含む) は別の日へ動かさない (2026-10-01)。
        # 打刻は「その日にその訪問があった」事実なので、日付ごと動かすと実績の日が
        # ずれる (予定外訪問も同じ)。delete と同じく failed (要確認) で残す。
        if date_changed and any(v.id in checked_in_ids for v in partners):
            _finish(
                "failed",
                f"{target_date.month}/{target_date.day} "
                f"{before.get('start_time') or ''} は{CHECKED_IN_MOVE_DETAIL}",
                target_date,
                reason=CHECKED_IN_REASON,
                visit_id=visit.id,
            )
            continue

        # --- 移動先の占有チェック (先に立ちはだかる枠があれば failed で継続) ---
        # visits には partial UNIQUE ``uq_visits_pds_group_active`` (migration 0027・
        # 0026 の ``uq_visits_pds_active`` を置換) = (patient_id, visit_date,
        # start_time, COALESCE(visit_group_id, NIL)) WHERE deleted_at IS NULL がある。
        # ここの索引キーは (patient_id, visit_date, start_time) の 3 列止まりなので
        # 判定はやや厳しめ (ペア訪問も衝突扱い) = 安全側に倒れる。
        # 移動先が別の visit に既に取られていると flush 時に IntegrityError =
        # 500 (残りの item も巻き添え) になるため、ここで item 単位の failed に
        # 落として続行する。索引は cancelled 行も持つ ⇒ 「今週だけ取消」した枠へ
        # 別訪問を滑り込ませることも防げる (week-cockpit-design.md D1)。
        # なお 2026-08-24 以降、「移動先を塞いでいるのが**同じバッチ内でこれから
        # 別の場所へ移る訪問**」の場合は事前パスが順序替え/一時退避で解消するため、
        # ここへ来るのは本当にバッチ外の訪問に塞がれているときだけになる。
        # 2026-10-01 (9/24 取込の失敗 5 件の根治): 移動先を塞いでいるのが
        # **この実行の delete で取り消す訪問** なら、その行を論理削除して枠を空ける。
        # 取消行も UNIQUE 枠を占有するため、従来は「移動先に別の予定があります」で
        # failed になり、smart では移動元の日の置換まで見送られていた。
        # 以前から取り消されている枠 (今週だけ取消・以前の取込の取消など) は
        # 従来どおり退かさない (failed)。打刻済み・2 名体制の行も退かさない。
        release_occupant: Visit | None = None
        if time_changed or date_changed:
            final_start = start_after if start_after is not None else cur_start
            occupant = index.get((item.patient_id, final_date, final_start))
            if (
                occupant is not None
                and occupant.id not in {v.id for v in partners}
                and occupant.id in pending_cancelled
                and occupant.source not in VISIT_SOURCES_LOCAL_CANCEL
                and occupant.id not in checked_in_ids
                and occupant.visit_group_id is None
            ):
                release_occupant = occupant
                occupant = None
            if occupant is not None and occupant.id not in {v.id for v in partners}:
                _finish(
                    "failed",
                    f"移動先 {final_date.month}/{final_date.day} "
                    f"{final_start.strftime('%H:%M')} に別の予定があります"
                    "（差分を取り直してください）",
                    target_date,
                    visit_id=visit.id,
                )
                continue
            # 移動前のキーを控える (書込後は visit の値が変わるので後から引けない)。
            old_index_keys = [
                (v.patient_id, v.visit_date, parked_start.get(v.id, v.start_time)) for v in partners
            ]

        # --- スタッフ変更の解決 (R-3a: 「コースの変更」として扱う・設計 §8-1) --
        staff1_before_name = str(before.get("staff1") or "")
        staff1_after_name = str(after.get("staff1") or "")
        staff1_changed = staff1_before_name != staff1_after_name
        staff2_before_name = str(before.get("staff2") or "")
        staff2_after_name = str(after.get("staff2") or "")
        staff2_changed = staff2_before_name != staff2_after_name

        notes: list[str] = []
        new_sid: uuid.UUID | None = None
        if staff1_changed:
            if not staff1_after_name:
                notes.append("担当が空に変更（未対応・要手動確認）")
            else:
                sid_str = match_name(staff1_after_name, staff_index)
                if sid_str:
                    new_sid = uuid.UUID(sid_str)
                    # 方針転換 (PO確定 2026-07-26): カイポケは最終的な「正」のため、
                    # 担当1が新人 (is_trainee) でも現実として適用する (拒否しない)。
                    # ⚠警告注記で可視化し、新人フラグ見直しの判断材料にする。
                    if new_sid in trainee_ids:
                        notes.append(
                            f"⚠担当1「{staff1_after_name}」は新人です"
                            "（単独訪問・新人フラグの見直しを検討）"
                        )
                else:
                    notes.append(f"担当「{staff1_after_name}」未解決（担当変更は未反映）")

        # 担当2: 解決できたときだけ反映 (解除 = 空文字も反映)。
        staff2_update = False
        new_sid2: uuid.UUID | None = None
        accompaniment_sid2: uuid.UUID | None = None
        if staff2_changed:
            if not staff2_after_name:
                staff2_update = True  # 2人目の解除。
            else:
                sid2_str = match_name(staff2_after_name, staff_index)
                if sid2_str:
                    resolved_sid2 = uuid.UUID(sid2_str)
                    # staff2 の 3 段階判定 (案B・設計 §9 拡張 / 一般化 §3-5):
                    # ① 既存の同行リンクと一致 (**kind 不問** = 新人同行も一般スタッフの
                    #    同行も) → secondary へ書かず要2名化しない (ラウンドトリップ
                    #    汚染防止。同行は accompaniments が唯一の正典)。
                    #    突合集合は直リンク ∪ コースリンクの和 (resolve_..._by_visit)。
                    if resolved_sid2 in accompaniment_by_visit.get(visit.id, set()):
                        notes.append(
                            f"担当2「{staff2_after_name}」は同行のため未反映（要2名化しない）"
                        )
                    # ② リンクは無いが新人 → 同行リンクを自動作成し要2名化しない
                    #    (一般スタッフへは開放しない = 一般化 §3-5 で意図的に見送り)。
                    elif resolved_sid2 in trainee_ids:
                        accompaniment_sid2 = resolved_sid2
                    # ③ 新人でない実スタッフ (リンク無し) → 従来どおり secondary + 要2名化。
                    else:
                        new_sid2 = resolved_sid2
                        staff2_update = True
                else:
                    notes.append(f"担当2「{staff2_after_name}」未解決（未反映）")

        # 担当2 が外れた/別人に替わった (2026-10-01): 元の担当2 が**取込で張った同行**
        # (visit 直リンク・source='import') なら同行も外す。従来は secondary と
        # visit_staff_assignments だけ直し、同行が残って「担当2を解除」と記録しながら
        # 盤面に同行者が出続けた (9/24 に 4 件を手で修復)。
        # 人が画面で張った同行・コース単位の同行は外さず、要確認の注記だけ残す。
        remove_acc_ids: list[uuid.UUID] = []
        remove_acc_staff: uuid.UUID | None = None
        if staff2_changed and staff2_before_name:
            prev_sid_str = match_name(staff2_before_name, staff_index)
            after_sid_str = (
                match_name(staff2_after_name, staff_index) if staff2_after_name else None
            )
            if prev_sid_str and prev_sid_str != after_sid_str:
                prev_sid2 = uuid.UUID(prev_sid_str)
                remove_acc_ids = list(import_acc_by_visit.get(visit.id, {}).get(prev_sid2, []))
                if remove_acc_ids:
                    remove_acc_staff = prev_sid2
                elif prev_sid2 in accompaniment_by_visit.get(visit.id, set()):
                    notes.append(
                        f"同行「{staff2_before_name}」はらく助で設定された同行のため残しています"
                        "（要確認）"
                    )

        # 予定外訪問に同じ日のカイポケ行が結ばれた (edit) ときの確認 (2026-10-01):
        # 開始の差が UNPLANNED_MATCH_MINUTES 以内で、カイポケの担当1 が予定外訪問の担当か
        # 打刻した職員であること (delete+add の組と同じ条件)。満たさなければ別の訪問の
        # 可能性があるので、時刻も動かさず昇格もさせず failed (要確認) で人に渡す。
        if visit.is_unplanned and not date_changed:
            kp_start = start_after if start_after is not None else cur_start
            kp_staff_str = match_name(staff1_after_name, staff_index) if staff1_after_name else None
            kp_staff = uuid.UUID(kp_staff_str) if kp_staff_str else None
            if _minutes_between(cur_start, kp_start) > UNPLANNED_MATCH_MINUTES:
                _finish(
                    "failed",
                    f"予定外の訪問（{cur_start.strftime('%H:%M')}）とカイポケの予定"
                    f"（{kp_start.strftime('%H:%M')}）の開始が{UNPLANNED_MATCH_MINUTES}分を超えて"
                    "離れているため、合わせていません。ご確認ください",
                    target_date,
                    reason=UNPLANNED_MISMATCH_REASON,
                    visit_id=visit.id,
                )
                continue
            if not _unplanned_staff_ok(visit, kp_staff):
                _finish(
                    "failed",
                    f"予定外の訪問の担当とカイポケの担当（{staff1_after_name or '空欄'}）が"
                    "違うため、合わせていません。ご確認ください",
                    target_date,
                    reason=UNPLANNED_MISMATCH_REASON,
                    visit_id=visit.id,
                )
                continue

        if (
            not time_changed
            and not date_changed
            and new_sid is None
            and not staff2_update
            and accompaniment_sid2 is None
            and not remove_acc_ids
            and not visit.is_unplanned  # 予定外訪問は変更点が無くても昇格させる (下)
        ):
            _finish("skipped", "・".join(notes) or "変更点なし", target_date, visit_id=visit.id)
            continue

        changes: list[str] = []
        if date_changed and new_date is not None:
            changes.append(
                f"{visit.visit_date.month}/{visit.visit_date.day}→{new_date.month}/{new_date.day}"
            )
        # 秒だけの違い (予定外訪問の開始は打刻の秒まで持つ) は表示しない。
        if time_changed and start_after is not None:
            if cur_start.strftime("%H:%M") != start_after.strftime("%H:%M"):
                changes.append(f"{cur_start.strftime('%H:%M')}→{start_after.strftime('%H:%M')}")
        if release_occupant is not None:
            changes.append("移動先の取り消し済みの枠を整理")

        # コース解決: 丸ごと交代 / 既存コースへ移動 / 臨時コース新設。
        course_takeover = False
        target_course: Course | None = None
        need_temp_course = False
        if new_sid is not None:
            cur_course = course_idx.by_id.get(visit.course_id) if visit.course_id else None
            tkey = (visit.course_id, target_date) if visit.course_id is not None else None
            office_id = patient_office.get(item.patient_id)
            if tkey is not None and takeover.get(tkey) == new_sid:
                course_takeover = True
                cur_code = cur_course.code if cur_course else "?"
                changes.append(
                    f"担当 {staff1_before_name or '−'}→{staff1_after_name}"
                    f"（コース{cur_code}を丸ごと交代）"
                )
            elif office_id is None:
                notes.append("患者の主担当拠点が特定できず担当変更は未反映")
                new_sid = None
            else:
                target_course = course_idx.by_staff.get((weekday, office_id, new_sid))
                cur_code = cur_course.code if cur_course else "−"
                if target_course is not None:
                    changes.append(
                        f"担当 {staff1_before_name or '−'}→{staff1_after_name}"
                        f"（コース{cur_code}→{target_course.code}）"
                    )
                else:
                    need_temp_course = True
                    changes.append(
                        f"担当 {staff1_before_name or '−'}→{staff1_after_name}（臨時コース新設）"
                    )
        # --- 担当はそのままの日付変更: コースを移動先の日へ付け替える (2026-10-01) ---
        # コースは週×曜日のインスタンスなので、日付だけ動かすと訪問が元の曜日の
        # コースに残り、移動先の日のモニターに元曜日のコース行が出る (9/22 海老澤様・
        # 帆足様)。add と同じ規則で、移動先の日にその担当が持つコース、無ければ臨時
        # コースへ付け替える。担当変更を伴う場合は上の分岐が移動先の曜日で解決済み。
        # 予定外訪問 (QR の予定外打刻で生まれた is_unplanned) にカイポケの同じ日の行が
        # 結ばれた = カイポケの予定になった → 予定として昇格させる (2026-10-01・
        # 9/23 川名さんの 6 件)。コースは無い (NULL) ので下の付け替えで担当の
        # その日のコース (無ければ臨時) へ載せる。別の日への移動は昇格させない
        # (打刻の付いた訪問を日ごと動かす判断は人に任せる)。
        promote_unplanned = bool(visit.is_unplanned) and not date_changed
        follow_course: Course | None = None
        follow_staff: uuid.UUID | None = None
        need_follow_temp = False
        if new_sid is None and (
            (date_changed and visit.course_id is not None) or promote_unplanned
        ):
            cur_course = course_idx.by_id.get(visit.course_id)
            # 明示の担当なし (primary 空・manual 真) はコース担当を引き継がない (設計 §3-2)。
            follow_staff = visit.primary_staff_id or (
                cur_course.assigned_staff_id
                if cur_course is not None and not visit.manual_staff_override
                else None
            )
            office_id = patient_office.get(item.patient_id)
            cur_code = cur_course.code if cur_course is not None else "−"
            if office_id is None or follow_staff is None:
                follow_staff = None
                if promote_unplanned:
                    # コースを決められないまま is_unplanned だけ外すと「コース無しの予定」が
                    # できてしまう → 昇格させない (予定外のまま・要確認の注記)。
                    promote_unplanned = False
                    notes.append("コースを特定できないため予定外のままにしています（要確認）")
                else:
                    notes.append("移動先の日のコースを特定できません（コースは元のまま）")
            else:
                follow_course = course_idx.by_staff.get((weekday, office_id, follow_staff))
                if follow_course is not None:
                    changes.append(f"コース{cur_code}→{follow_course.code}")
                else:
                    need_follow_temp = True
                    changes.append(f"コース{cur_code}→臨時コース新設")

        if (
            promote_unplanned
            and new_sid is not None
            and target_course is None
            and not need_temp_course
        ):
            promote_unplanned = False  # 担当変更の分岐でコースが決まらなかった
        if promote_unplanned:
            changes.append("予定外の訪問をカイポケの予定として扱います")

        # ⛔ NG: 担当変更 (丸ごと交代 / 既存コースへ移動 / 臨時新設) 後の担当 × 患者。
        # 丸ごと交代は事前パスでも同組を積むが、collect_ng_conflicts が重複を畳む。
        if new_sid is not None or new_sid2 is not None:
            ng_course = target_course
            if ng_course is None and course_takeover and visit.course_id is not None:
                ng_course = course_idx.by_id.get(visit.course_id)
            ng_code = str(ng_course.code) if ng_course is not None else None
            for ng_sid in (new_sid, new_sid2):
                if ng_sid is not None:
                    ng_pairs.append((item.patient_id, ng_sid, final_date, ng_code))
                    leave_slots.append(
                        (
                            ng_sid,
                            final_date,
                            start_after or cur_start,
                            end_after or visit.end_time,
                        )
                    )

        if staff2_update:
            changes.append(f"担当2 →{staff2_after_name}" if new_sid2 is not None else "担当2を解除")
        # 案B②: 新人 staff2 の自動同行化はリンク作成が実変更 → updated として集計する
        # (他に変更点が無くても skipped にしない)。
        if accompaniment_sid2 is not None:
            changes.append(f"担当2「{staff2_after_name}」は新人のため同行として取り込みました")
        if remove_acc_ids:
            changes.append(f"同行「{staff2_before_name}」を外しました")

        if not changes:
            _finish("skipped", "・".join(notes) or "変更点なし", target_date, visit_id=visit.id)
            continue
        detail = "・".join(changes + notes)

        if not dry_run:
            if need_temp_course and new_sid is not None:
                office_id = patient_office.get(item.patient_id)
                if office_id is None:
                    # 上流の分岐で除外済みだが、リファクタで壊れないよう明示ガード。
                    _finish(
                        "failed", "患者の主担当拠点が特定できません", target_date, visit_id=visit.id
                    )
                    continue
                target_course = await ensure_temp_course(
                    db,
                    course_idx,
                    weekday=weekday,
                    office_id=office_id,
                    staff_id=new_sid,
                    now=now,
                )
                if target_course is None:
                    _finish(
                        "failed",
                        "臨時コース枠（臨〜臨9）が満杯です",
                        target_date,
                        visit_id=visit.id,
                    )
                    continue
            if need_follow_temp and follow_staff is not None:
                office_id = patient_office.get(item.patient_id)
                if office_id is not None:
                    follow_course = await ensure_temp_course(
                        db,
                        course_idx,
                        weekday=weekday,
                        office_id=office_id,
                        staff_id=follow_staff,
                        now=now,
                    )
                if follow_course is None:
                    _finish(
                        "failed",
                        "臨時コース枠（臨〜臨9）が満杯です",
                        target_date,
                        visit_id=visit.id,
                    )
                    continue
            if release_occupant is not None:
                # 取消行を論理削除して UNIQUE 枠を空ける。移動より**先に** flush する
                # (同じ flush に載せると UPDATE の順序次第で一意制約に当たる)。
                release_occupant.status = VISIT_STATUS_CANCELLED
                release_occupant.deleted_at = now
                _stamp_note(release_occupant, "取り消し済みの枠を日付変更の移動先として整理", today)
                await db.flush()
            if course_takeover and new_sid is not None and visit.course_id is not None:
                course = course_idx.by_id.get(visit.course_id)
                if course is not None and course.assigned_staff_id != new_sid:
                    course.assigned_staff_id = new_sid
                    course.staff_assigned_at = now
            for v in partners:
                if date_changed and new_date is not None:
                    v.visit_date = new_date
                if time_changed:
                    if start_after is not None:
                        v.start_time = start_after
                    if end_after is not None:
                        v.end_time = end_after
                if v.id in parked_start:
                    # 循環スワップの一時退避 (仮 start_time) から最終位置へ確定。
                    # after に start_time が無い日付だけの入れ替えでも必ず戻す。
                    v.start_time = start_after if start_after is not None else parked_start[v.id]
                if follow_course is not None and new_sid is None:
                    if v.id == visit.id or v.primary_staff_id == follow_staff:
                        v.course_id = follow_course.id
                    else:
                        # 2 名体制の相方は相方自身の担当で移動先の日のコースを引く
                        # (無ければ元のまま・臨時コースは作らない)。
                        partner_office = patient_office.get(v.patient_id)
                        partner_course = (
                            course_idx.by_staff.get((weekday, partner_office, v.primary_staff_id))
                            if partner_office is not None and v.primary_staff_id is not None
                            else None
                        )
                        if partner_course is not None:
                            v.course_id = partner_course.id
                if new_sid is not None:
                    if target_course is not None and not course_takeover:
                        v.course_id = target_course.id
                    v.primary_staff_id = new_sid
                if staff2_update:
                    v.secondary_staff_id = new_sid2
                    v.required_staff_count = 2 if new_sid2 is not None else 1
                if promote_unplanned:
                    v.is_unplanned = False
                # その週限りの変更として週再生成から保護する。
                v.source = "manual_week"
                _stamp_note(v, detail, today)
                if new_sid is not None or staff2_update or promote_unplanned:
                    primary = new_sid if new_sid is not None else v.primary_staff_id
                    secondary = new_sid2 if staff2_update else v.secondary_staff_id
                    await _replace_assignments(
                        db, v, [s for s in (primary, secondary) if s is not None]
                    )
            # 案B②: 新人 staff2 を同行リンク (visit 直リンク) として自動作成 (対象 visit へ)。
            # source='import' を刻む (mig 0084・2026-09-16。取込由来を後から追うため)。
            # 同一実行内の item 重複でも二重に張らないよう、作成後は突合集合へ反映して
            # 以降は判定 ① (スキップ) に落ちるようにする。UNIQUE(staff, visit_id) も冪等
            # を担保 (別実行の二重取込は再ロードされた突合集合で判定 ① に落ちる)。
            #
            # この ``db.add`` が savepoint の外にあるのは意図的: edit 経路は visit を
            # INSERT しないため UNIQUE 衝突の主因が無く、唯一の衝突源だった「同一実行内の
            # 二重 INSERT」は上の集合更新 (``_remember_accompaniment``) で予防している。
            # savepoint で包むと、まとめて 1 TX にしている呼び出し側の境界を細切れにする
            # 割に得るものが無い。
            # **例外 = 循環スワップのメンバー** (2026-08-24): 循環グループの item は
            # ``_cycle_open`` が開いた savepoint の**内側**で実行されるため、この
            # ``db.add`` もグループ巻き戻し時には一緒に取り消される (グループ単位の
            # 原子性は保たれる = 個別に包まなくても仮値もリンクも残らない)。
            if accompaniment_sid2 is not None:
                db.add(
                    Accompaniment(
                        accompanying_staff_id=accompaniment_sid2,
                        target_type="visit",
                        visit_id=visit.id,
                        source=ACCOMPANIMENT_SOURCE_IMPORT,
                        kind=resolve_accompaniment_kind(staff_map[accompaniment_sid2]),
                        created_by=None,
                    )
                )
                _remember_accompaniment(visit.id, accompaniment_sid2)
            if remove_acc_ids and remove_acc_staff is not None:
                await db.execute(delete(Accompaniment).where(Accompaniment.id.in_(remove_acc_ids)))
                # 同一実行内の後続 item が外した同行を「まだ在る」と見ないよう突合集合も直す
                # (コースリンク由来で同じスタッフが残る場合は by_visit から消さない)。
                import_acc_by_visit.get(visit.id, {}).pop(remove_acc_staff, None)
                accompaniment_direct_by_visit.get(visit.id, set()).discard(remove_acc_staff)
                if remove_acc_staff not in accompaniment_by_course.get(visit.course_id, set()):
                    accompaniment_by_visit.get(visit.id, set()).discard(remove_acc_staff)
        # 休み設計 §4-2 H-b: 日付・時刻・担当 (follow_staff を含む) が変わった後の担当で、
        # 休みの時間帯に担当が付くかを見る (dry-run のプレビューの件数・重複は畳まれる)。
        if dry_run and (
            time_changed or date_changed or new_sid is not None or follow_staff is not None
        ):
            _after_course = course_idx.by_id.get(visit.course_id) if visit.course_id else None
            _after_main = (
                new_sid
                or follow_staff
                or visit.primary_staff_id
                or (
                    _after_course.assigned_staff_id
                    if _after_course is not None and not visit.manual_staff_override
                    else None
                )
            )
            for _after_sid in (_after_main, new_sid2):
                if _after_sid is not None:
                    leave_slots.append(
                        (
                            _after_sid,
                            final_date,
                            start_after if start_after is not None else cur_start,
                            end_after if end_after is not None else visit.end_time,
                        )
                    )
        # 索引を移動後のキーへ張り替える (同一実行内の後続 item が旧キーを
        # 占有済みと誤判定したり、空いた枠へ二重に移動して 500 になるのを防ぐ)。
        # dry-run でも張り替える = 予測と実適用の結果を一致させる。
        if time_changed or date_changed:
            _final_start = start_after if start_after is not None else cur_start
            for key in old_index_keys:
                index.pop(key, None)
            index[(item.patient_id, final_date, _final_start)] = visit
        _finish(
            "updated",
            detail,
            target_date,
            visit_id=visit.id,
            moved_visit_id=visit.id if date_changed else None,
            # 相方にも同じ時刻・日付・担当の変更を当てた (上の ``for v in partners``)。
            partner_visit_ids=[v.id for v in partners if v.id != visit.id],
        )

    # 最後の循環グループを確定 (または巻き戻し) する。
    await _cycle_sync(None)

    # 昇格に回した delete の結果を、組になった add の成否で確定する (2026-10-01)。
    add_result_by_item = {r.item_id: r for r in summary.results if r.action == "add"}
    for add_id, del_id in promote_delete_of_add.items():
        pending = promote_delete_result.get(del_id)
        if pending is None:
            continue
        del_result, del_item = pending
        add_r = add_result_by_item.get(str(add_id))
        move_fallback = move_delete_fallback.get(del_id)
        expected_reason = (
            CHECKED_IN_MOVED_REASON if move_fallback is not None else UNPLANNED_PROMOTED_REASON
        )
        if add_r is not None and add_r.outcome == "updated" and add_r.reason == expected_reason:
            del_result.detail = (
                "打刻済みの予定は取り消さず、カイポケの時刻に合わせて移しました"
                if move_fallback is not None
                else "予定外の訪問は取り消さず、カイポケの予定に合わせました"
            )
        else:
            # 昇格/移動できなかった → 打刻済みなので取り消さずに残す (要確認)。
            del_result.outcome = "failed"
            del_result.reason = CHECKED_IN_REASON
            del_result.detail = (
                move_fallback
                if move_fallback is not None
                else f"予定外の訪問は{CHECKED_IN_KEEP_DETAIL}"
            )
            summary.skipped -= 1
            summary.failed += 1
        if not dry_run:
            del_item.comment = f"{del_result.outcome}: {del_result.detail}"

    if dry_run:
        summary.ng_conflicts = await collect_ng_conflicts(db, ng_pairs)
        summary.leave_conflicts = await collect_leave_conflicts(db, leave_slots)

    return summary
