"""今日の同期の一覧を作る (段階 1c・見るだけ・§3-2・§4・§5).

取り直したカイポケの CSV の行 (``kaipoke_source_snapshots.rows``) と、らく助の今の姿と、
基準の表 (``kaipoke_sync_base_rows``・``kaipoke_sync_settings``・``kaipoke_actual_sent``) から、
ボタンの種類 (``kind``) ごとの確かめの一覧を作る。**どこにも書かない** (行を作るだけ。
一覧の保存は ``read.py``)。

予定 (``plan_import``・``plan_send``)
    * 基準を始めた月 (``kaipoke_sync_settings.kind = plan_month``) だけを見る。始めていない
      月は一覧に入れない (§4-5・読む前に ``read.start_read`` が外して知らせる)。
    * 月まるごとで見分けてから、日付が範囲に入る行だけを残す (訪問の日の変更・
      月をまたぐ動きを取りこぼさないため)。
    * らく助の側は ``visit_id`` で直接見る。カイポケの側は、基準の指紋とぴったり同じ行を
      先に結び、残りは (日・利用者) に基準とカイポケの行が 1 つずつのときだけ結ぶ
      (それ以外は結べない = 向き不明)。カイポケの行は拠点の名前で絞る (どちらも
      ``normalize_text`` でそろえる。絞って 0 行なのに基準・訪問があれば一覧を作らない)。
    * 基準の訪問が消えたときは、基準の無い訪問から指紋がぴったり同じものを探して結び直す。
    * 基準の無い訪問とカイポケの行は、(日・利用者) で結ぶ前に、指紋がぴったり同じものを
      結ぶ (そろっている)。残った基準の無い訪問がその (日・利用者) にあれば、(日・利用者) では
      結ばず向き不明にする。残りは「足した」として見る。
    * 範囲が月の境から 7 日以内なら隣の月も読む (月をまたぐ「消して足す」を見るため・
      ``read.start_read``)。隣の月を読めない・始めていないときは、境の近くで消えた・足した
      行を「人が見る」にする (``month_boundary_unseen``)。
実績 (``actual_send``)
    * 実績の同期を始めた日 (``actual_start``) より前は扱わない。前の日 (JST) まで。
    * 判定は月の実績と同じ ``judge`` (らく助の QR が正・30 分未満と退出なしは到着＋35 分)。
    * 退出の QR が無い訪問は 7 日待つ (``exit_wait``)。送り済みの訪問は 7 日より前を見直さない。
    * 選んだ範囲の前の 7 日 (``lookback_start``〜範囲の前の日・月をまたいでも読む) は、
      送り済みの訪問だけを見直す (毎日「前の日」で押しても、カイポケの手直しを拾うため)。
    * 介護保険・2 名訪問・精神の 30 分・判定の「人が見る」・カイポケに無い訪問は「人が見る」。
"""

from __future__ import annotations

import calendar
import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import or_, select

from app.models.kaipoke_sync import KaipokeActualSent, KaipokeSyncBaseRow, KaipokeSyncSetting
from app.models.patient import Patient
from app.models.patient_fixed_visit import PatientFixedVisit
from app.models.visit import VISIT_STATUS_CANCELLED, Visit
from app.services.kaipoke.csv_builder import (
    HEADER,
    BuildOptions,
    resolve_month_rows,
    row_to_cells,
)
from app.services.kaipoke.daily_sync import guards
from app.services.kaipoke.daily_sync.classify import (
    Classification,
    Outcome,
    classify,
    plan_mark,
)
from app.services.kaipoke.daily_sync.fingerprint import (
    ABSENT_FINGERPRINT,
    STAFF_COLUMNS,
    PlanFacts,
    normalize_text,
    plan_facts_from_csv_row,
    plan_fingerprint,
)
from app.services.kaipoke.daily_sync.relink import match_exact, relink_missing_visits
from app.services.kaipoke.inbound import load_checked_in_visit_ids, load_staff_name_index
from app.services.kaipoke.name_match import build_name_index, match_name
from app.services.monthly_actual import judge as rules
from app.services.monthly_actual.service import kp_rows_from_dicts, load_rk_visits

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.office import Office

KIND_PLAN_IMPORT: Final = "plan_import"
KIND_PLAN_SEND: Final = "plan_send"
KIND_ACTUAL_SEND: Final = "actual_send"
KINDS: Final = (KIND_PLAN_IMPORT, KIND_PLAN_SEND, KIND_ACTUAL_SEND)

#: 範囲 (PO 決定 Q10)。取り込む＝今日／明日／今週、送る・実績＝日／週／月。
IMPORT_RANGES: Final = ("today", "tomorrow", "this_week")
PERIOD_RANGES: Final = ("day", "week", "month")

#: 退出の QR が無い訪問を待つ日数 (7 日たったら到着＋35 分で送る)。
EXIT_WAIT_DAYS: Final = 7
#: 送り済みの実績を見直す日数 (これより前の送り済みは見直さない)。
LOOKBACK_DAYS: Final = 7

#: 実績で「人が見る」にする理由 (判定の印とは別)。
ACTUAL_REVIEW_LABELS: Final[Mapping[str, str]] = {
    "judge_review": "判定で「人が見る」になった行です",
    "missing_in_kaipoke": "カイポケに無い訪問です（足しません）",
    "care_insurance": "介護保険の行です",
    "two_person": "2 名訪問です",
    "psychiatric_30": "精神の 30 分の行です",
}
#: 介護保険の業務種別。
_CARE_BUSINESS: Final = "介護保険"
#: 精神の行を見分ける文言 (カイポケのサービス内容は「精神基本療養費Ⅰ・正看/准看」で、
#: 「30分」は名前に入らない)。精神の行で時間がちょうど 30 分のものを「精神の 30 分」とする。
#: 直接の送信の決まり (PlaywrightTest1 ``lib/kaipoke_apply.py`` の ``_psychiatric_30min``) と
#: 同じかそれより厳しい (区分の番号でなく「精神」の文字で当てる・``is_psychiatric_30``)。
_PSY_MARK: Final = "精神"
_PSY_MINUTES: Final = 30

_COL_OFFICE: Final = "事業所名"
_COL_PATIENT: Final = "利用者"

#: 範囲が月の境からこの日数以内なら、隣の月も読む (月をまたぐ「消して足す」)。
BOUNDARY_DAYS: Final = 7
#: 予定で「人が見る」にする理由 (``guards.REVIEW_LABELS`` の外)。
PLAN_REVIEW_LABELS: Final[Mapping[str, str]] = {
    "month_boundary_unseen": "隣の月のカイポケを読めず、月をまたぐ「消して足す」か分かりません",
}
#: 一覧を作らずに止める理由。
STOP_OFFICE_NAME_MISMATCH: Final = "office_name_mismatch"
STOP_LABELS: Final[Mapping[str, str]] = {
    STOP_OFFICE_NAME_MISMATCH: "カイポケの事業所名が合いません",
}


class OfficeNameMismatchError(ValueError):
    """CSV を拠点の名前で絞ると 0 行なのに、らく助の基準・訪問がある (名前が合っていない)。

    そのまま一覧を作ると「カイポケで全部消えた」と読み違えるので、一覧を作らずに止める。
    """

    def __init__(self, expected: str, found: Sequence[str]) -> None:
        super().__init__(STOP_LABELS[STOP_OFFICE_NAME_MISMATCH])
        self.expected = expected
        self.found = list(found)


def _office_name(office: Office) -> str:
    """拠点のカイポケの事業所名 (CSV の「事業所名」と同じく ``normalize_text`` でそろえる)。"""
    return normalize_text(office.kaipoke_name or office.name or "")


def _csv_office_names(rows: Iterable[Mapping[str, Any]], limit: int = 5) -> list[str]:
    names: list[str] = []
    for row in rows:
        name = normalize_text(row.get(_COL_OFFICE))
        if name and name not in names:
            names.append(name)
            if len(names) >= limit:
                break
    return names


# --- 範囲 -------------------------------------------------------------------------


def resolve_range(
    kind: str, range_name: str, anchor: date | None, today: date
) -> tuple[date, date]:
    """押す人が選んだ範囲 → (始め, 終わり) (どちらも含む)。

    * 取り込む: ``today``・``tomorrow``・``this_week`` (今日を含む週の月曜〜日曜・PO 決定)。
      過ぎた日は一覧に出さない (``read.start_read`` が今日から絞る)。
    * 送る・実績: ``day``・``week`` (月曜〜日曜)・``month``。``anchor`` は範囲の中の 1 日
      (省略は送る＝今日・実績＝前の日)。
    合わない組み合わせは ``ValueError``。
    """
    if kind == KIND_PLAN_IMPORT:
        if range_name == "today":
            return today, today
        if range_name == "tomorrow":
            tomorrow = today + timedelta(days=1)
            return tomorrow, tomorrow
        if range_name == "this_week":
            monday = today - timedelta(days=today.weekday())
            return monday, monday + timedelta(days=6)
        raise ValueError(f"取り込むの範囲は {IMPORT_RANGES} のどれかです: {range_name}")
    if kind not in (KIND_PLAN_SEND, KIND_ACTUAL_SEND):
        raise ValueError(f"unknown kind: {kind}")
    if range_name not in PERIOD_RANGES:
        raise ValueError(f"送る・実績の範囲は {PERIOD_RANGES} のどれかです: {range_name}")
    day = anchor or (today if kind == KIND_PLAN_SEND else today - timedelta(days=1))
    if range_name == "day":
        return day, day
    if range_name == "week":
        monday = day - timedelta(days=day.weekday())
        return monday, monday + timedelta(days=6)
    first = day.replace(day=1)
    last = day.replace(day=calendar.monthrange(day.year, day.month)[1])
    return first, last


def months_between(start: date, end: date) -> list[date]:
    """``start``〜``end`` にかかる月の 1 日の並び (``start > end`` は空)。"""
    out: list[date] = []
    if start > end:
        return out
    cur = start.replace(day=1)
    while cur <= end:
        out.append(cur)
        cur = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def month_label(first: date) -> str:
    return f"{first.year:04d}-{first.month:02d}"


def _next_month(first: date) -> date:
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1)


def _prev_month(first: date) -> date:
    return (first - timedelta(days=1)).replace(day=1)


def boundary_months(start: date, end: date) -> list[date]:
    """範囲の外で、境から ``BOUNDARY_DAYS`` 日以内にある隣の月 (月の 1 日)。

    例: 12/31 だけ → 1 月、1/2 だけ → 12 月 (月をまたぐ「消して足す」を見るため)。
    """
    if start > end:
        return []
    out: list[date] = []
    first = start.replace(day=1)
    if (start - first).days < BOUNDARY_DAYS:
        out.append(_prev_month(first))
    following = _next_month(end.replace(day=1))
    if (following - end).days <= BOUNDARY_DAYS:
        out.append(following)
    return out


def _near_unseen_month(day: date, unseen: set[date]) -> bool:
    """``day`` が、読めていない隣の月の境から ``BOUNDARY_DAYS`` 日以内か。"""
    first = day.replace(day=1)
    if (day - first).days < BOUNDARY_DAYS and _prev_month(first) in unseen:
        return True
    following = _next_month(first)
    return (following - day).days <= BOUNDARY_DAYS and following in unseen


# --- 一覧の行 ---------------------------------------------------------------------


@dataclass
class ItemDraft:
    """一覧の 1 行 (``kaipoke_daily_sync_items`` に置く前の形)。"""

    list_kind: str
    target_type: str
    target_date: date | None
    direction: str | None
    checked: bool
    #: 「昨日見送った」を引き継ぐ鍵。
    key: str
    visit_id: uuid.UUID | None = None
    skipped_yesterday: bool = False
    reason: str | None = None
    before_values: dict[str, Any] | None = None
    after_values: dict[str, Any] | None = None
    overwritten_values: dict[str, Any] | None = None
    base_fingerprint: str | None = None
    kaipoke_fingerprint: str | None = None
    local_fingerprint: str | None = None
    #: 予定の 5 通りの見分け (一覧を種類に分けるため・表には置かない)。
    outcome: str | None = None


@dataclass
class ListResult:
    items: list[ItemDraft] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)


def _digest(payload: Mapping[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_hhmm(value: str) -> time | None:
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if hour >= 24 or minute >= 60:
        return None
    return time(hour, minute)


# --- 予定 -------------------------------------------------------------------------


@dataclass
class _Kp:
    """カイポケの予定の 1 行。"""

    idx: int
    row: dict[str, str]
    facts: PlanFacts
    fp: str


@dataclass
class _Local:
    """らく助の訪問の今の姿 (CSV の 1 行の形)。"""

    visit_id: uuid.UUID
    facts: PlanFacts
    fp: str


@dataclass
class _Entry:
    """見分ける 1 件 (基準の行・基準の無いカイポケの行・基準の無い訪問のどれか)。"""

    base: KaipokeSyncBaseRow | None = None
    visit_id: uuid.UUID | None = None
    local: _Local | None = None
    local_fp: str | None = None
    kp: _Kp | None = None
    kp_fp: str | None = None
    cls: Classification | None = None
    unknown_reason: guards.UnknownReason | None = None


def _local_from_row(row: Any, month_start: date) -> _Local:
    cells = dict(zip(HEADER, row_to_cells(row), strict=True))
    facts = plan_facts_from_csv_row(cells, month_start)
    return _Local(visit_id=row.visit_id, facts=facts, fp=plan_fingerprint(facts))


def _base_key_facts(base: KaipokeSyncBaseRow) -> tuple[date, str] | None:
    """基準の (日・利用者) (カイポケの行があればその値、無ければらく助の値)。"""
    if base.kaipoke_row:
        try:
            facts = plan_facts_from_csv_row(base.kaipoke_row, base.month_start)
            return facts.visit_date, facts.patient
        except ValueError:
            pass
    values = base.local_values or {}
    patient = values.get("patient")
    if patient:
        return base.visit_date, str(patient)
    return None


def _base_start(base: KaipokeSyncBaseRow) -> time | None:
    """基準の開始の時刻 (らく助の値、無ければカイポケの行)。読めなければ None。"""
    start = (base.local_values or {}).get("start")
    if isinstance(start, str) and (parsed := _parse_hhmm(start)) is not None:
        return parsed
    if base.kaipoke_row:
        try:
            return _parse_hhmm(plan_facts_from_csv_row(base.kaipoke_row, base.month_start).start)
        except ValueError:
            return None
    return None


def _no_base_reason(base: KaipokeSyncBaseRow) -> guards.UnknownReason:
    """片方の指紋が空の基準 (月の始まりの向き不明) の理由。"""
    if base.local_fingerprint and base.kaipoke_row:
        return "month_start_differs"
    if base.local_fingerprint:
        return "month_start_local_only"
    if base.kaipoke_fingerprint:
        return "month_start_kaipoke_only"
    return "no_base"


async def started_months(
    db: AsyncSession, office_id: uuid.UUID, months: Sequence[date]
) -> set[date]:
    if not months:
        return set()
    rows = await db.scalars(
        select(KaipokeSyncSetting.effective_date).where(
            KaipokeSyncSetting.office_id == office_id,
            KaipokeSyncSetting.kind == "plan_month",
            KaipokeSyncSetting.effective_date.in_(list(months)),
        )
    )
    return set(rows.all())


async def _locked_slots(
    db: AsyncSession, patient_ids: Iterable[uuid.UUID]
) -> set[tuple[uuid.UUID, int, time]]:
    """赤ピン (完全固定) の固定訪問の (利用者・曜日・開始)。

    訪問と固定訪問は (利用者・曜日・開始) で結ぶ (``visit_move_week_only`` の安全網と同じ)。
    """
    ids = list(set(patient_ids))
    if not ids:
        return set()
    rows = await db.scalars(
        select(PatientFixedVisit).where(
            PatientFixedVisit.patient_id.in_(ids),
            PatientFixedVisit.mode == "normal",
            or_(PatientFixedVisit.is_pinned.is_(True), PatientFixedVisit.movability == "locked"),
        )
    )
    return {(r.patient_id, r.weekday, r.start_time) for r in rows.all()}


def _kp_side_review(
    kp: _Kp, patient_index: dict[str, list[str]], staff_index: dict[str, list[str]]
) -> str | None:
    """取り込むカイポケの行の利用者・職員が、名簿で 1 人に決まらなければ「人が見る」。"""
    names = [normalize_text(kp.row.get(_COL_PATIENT))]
    if match_name(names[0], patient_index) is None:
        return "ambiguous_name"
    for col, _companion in STAFF_COLUMNS:
        name = normalize_text(kp.row.get(col))
        if name in ("", "-"):
            continue
        if match_name(name, staff_index) is None:
            return "ambiguous_name"
    return None


async def build_plan_list(
    db: AsyncSession,
    *,
    kind: str,
    office: Office,
    rows_by_month: Mapping[date, list[dict[str, str]]],
    start: date,
    end: date,
    now: datetime,
    unseen_months: Iterable[date] = (),
) -> ListResult:
    """予定の一覧 (``plan_import``・``plan_send``)。``rows_by_month`` はその月のカイポケの CSV の行。

    ``unseen_months`` は、境の近くなのに読めなかった・始めていない隣の月 (``boundary_months``)。
    拠点の名前で絞って 0 行なのに基準・訪問があれば ``OfficeNameMismatchError``。
    """
    if kind not in (KIND_PLAN_IMPORT, KIND_PLAN_SEND):
        raise ValueError(f"not a plan kind: {kind}")
    result = ListResult()
    months = sorted(rows_by_month)
    started = await started_months(db, office.id, months)
    unseen = set(unseen_months)
    # 始めていない月は読む前に外している (``read.start_read``)。ここでも念のため見ない。
    office_name = _office_name(office)

    entries: list[_Entry] = []
    local_by_visit: dict[uuid.UUID, _Local] = {}
    month_cache: dict[date, dict[uuid.UUID, _Local]] = {}

    async def month_locals(first: date) -> dict[uuid.UUID, _Local]:
        if first not in month_cache:
            rows = await resolve_month_rows(
                db,
                BuildOptions(
                    year=first.year,
                    month=first.month,
                    office_id=office.id,
                    include_unassigned=True,
                ),
            )
            month_cache[first] = {
                r.visit_id: _local_from_row(r, first) for r in rows if r.visit_id is not None
            }
        return month_cache[first]

    bad_rows = 0
    kp_all: list[_Kp] = []
    bases: list[KaipokeSyncBaseRow] = []
    for first in sorted(started):
        for raw in rows_by_month[first]:
            row = {str(k): str(v or "") for k, v in raw.items()}
            if normalize_text(row.get(_COL_OFFICE)) != office_name:
                continue
            try:
                facts = plan_facts_from_csv_row(row, first)
            except ValueError:
                bad_rows += 1
                continue
            kp_all.append(_Kp(idx=len(kp_all), row=row, facts=facts, fp=plan_fingerprint(facts)))
        local_by_visit.update(await month_locals(first))
        bases.extend(
            (
                await db.scalars(
                    select(KaipokeSyncBaseRow).where(
                        KaipokeSyncBaseRow.office_id == office.id,
                        KaipokeSyncBaseRow.month_start == first,
                    )
                )
            ).all()
        )
    result.notes["unreadable_rows"] = bad_rows
    if not kp_all and not bad_rows and (bases or local_by_visit):
        raise OfficeNameMismatchError(
            office_name, _csv_office_names(r for m in sorted(started) for r in rows_by_month[m])
        )

    # らく助の側: visit_id で直接見る (取消は「予定として無い」・消えた訪問は結び直す)。
    base_visit_ids = {b.visit_id for b in bases if b.visit_id is not None}
    # 他の月の基準に結ばれた訪問は「基準の無い訪問」にしない。
    other_based: set[uuid.UUID] = set()
    if local_by_visit:
        other_based = {
            vid
            for vid in (
                await db.scalars(
                    select(KaipokeSyncBaseRow.visit_id).where(
                        KaipokeSyncBaseRow.visit_id.in_(list(local_by_visit))
                    )
                )
            ).all()
            if vid is not None
        }
    visit_ids = base_visit_ids | set(local_by_visit)
    visits: dict[uuid.UUID, Visit] = {}
    if visit_ids:
        visits = {
            v.id: v
            for v in (await db.scalars(select(Visit).where(Visit.id.in_(list(visit_ids))))).all()
        }

    missing: dict[uuid.UUID, KaipokeSyncBaseRow] = {}
    base_entries: dict[uuid.UUID, _Entry] = {}
    for base in bases:
        entry = _Entry(base=base, visit_id=base.visit_id)
        base_entries[base.id] = entry
        entries.append(entry)
        if base.visit_id is None:
            continue
        visit = visits.get(base.visit_id)
        if visit is None or visit.deleted_at is not None:
            missing[base.id] = base
            continue
        if visit.status == VISIT_STATUS_CANCELLED:
            entry.local_fp = ABSENT_FINGERPRINT
            continue
        local = local_by_visit.get(visit.id)
        if local is None:
            # 別の月へ動いた訪問: その月の姿を読む。
            local = (await month_locals(visit.visit_date.replace(day=1))).get(visit.id)
        if local is None:
            entry.unknown_reason = "visit_missing"
            continue
        entry.local, entry.local_fp = local, local.fp

    free = {
        vid: loc.fp
        for vid, loc in local_by_visit.items()
        if vid not in base_visit_ids and vid not in other_based
    }
    relinked = relink_missing_visits({k: b.local_fingerprint for k, b in missing.items()}, free)
    for base_id, vid in relinked.pairs.items():
        entry = base_entries[base_id]
        entry.visit_id = vid
        entry.local = local_by_visit[vid]
        entry.local_fp = entry.local.fp
        free.pop(vid, None)
    for base_id, unmatched in relinked.left_unmatched.items():
        gone = missing[base_id]
        visit = visits.get(gone.visit_id) if gone.visit_id else None
        evidence = guards.MissingVisitEvidence(
            soft_deleted=visit is not None and visit.deleted_at is not None,
            relink_ambiguous=unmatched == "ambiguous",
        )
        base_entries[base_id].unknown_reason = guards.missing_visit_reason(evidence)

    # カイポケの側: 基準の指紋とぴったり同じ行 → 基準の無い訪問と同じ中身の行 →
    # (日・利用者) に 1 つずつ → 結べない。
    exact = match_exact(
        {b.id: b.kaipoke_fingerprint for b in bases}, {kp.idx: kp.fp for kp in kp_all}
    )
    used_kp: set[int] = set()
    for base_id, kp_idx in exact.pairs.items():
        entry = base_entries[base_id]
        entry.kp, entry.kp_fp = kp_all[kp_idx], kp_all[kp_idx].fp
        used_kp.add(kp_idx)
    # 基準の無い訪問とカイポケの行: 同じ中身どうしはそろっている (両方で足した)。
    # (日・利用者) で結ぶより先に結ぶ (足した行を、基準の変わった行と取り違えないため)。
    both_added = match_exact(free, {kp.idx: kp.fp for kp in kp_all if kp.idx not in used_kp})
    used_kp.update(both_added.pairs.values())
    result.notes["added_on_both_sides"] = len(both_added.pairs)
    free_by_key: dict[tuple[date, str], list[uuid.UUID]] = defaultdict(list)
    for vid in free:
        if vid not in both_added.pairs:
            facts = local_by_visit[vid].facts
            free_by_key[(facts.visit_date, facts.patient)].append(vid)
    ambiguous_free: set[uuid.UUID] = set()
    groups_base: dict[tuple[date, str], list[_Entry]] = defaultdict(list)
    for base in bases:
        entry = base_entries[base.id]
        if entry.kp is not None:
            continue
        key = _base_key_facts(base)
        if key is None:
            entry.kp_fp = None
            continue
        groups_base[key].append(entry)
    groups_kp: dict[tuple[date, str], list[_Kp]] = defaultdict(list)
    for kp in kp_all:
        if kp.idx not in used_kp:
            groups_kp[(kp.facts.visit_date, kp.facts.patient)].append(kp)
    ambiguous_kp: list[_Kp] = []
    for key, group in groups_base.items():
        kps = groups_kp.pop(key, [])
        free_here = free_by_key.get(key, [])
        if len(group) == 1 and len(kps) == 1 and not free_here:
            group[0].kp, group[0].kp_fp = kps[0], kps[0].fp
        elif not kps:
            for entry in group:
                entry.kp_fp = ABSENT_FINGERPRINT
        else:
            # 1 つずつでない・基準の無い訪問も同じ (日・利用者) にある → どれと結ぶか
            # 決められない (向き不明)。基準の無い訪問も「らく助で足した」と決めない。
            for entry in group:
                entry.kp_fp = None
            ambiguous_kp.extend(kps)
            ambiguous_free.update(free_here)
    added_kp = [kp for kps in groups_kp.values() for kp in kps]

    # 残りは「足した」。
    for vid in free:
        if vid in both_added.pairs:
            continue
        entries.append(
            _Entry(
                visit_id=vid,
                local=local_by_visit[vid],
                local_fp=local_by_visit[vid].fp,
                unknown_reason="kaipoke_ambiguous" if vid in ambiguous_free else None,
            )
        )
    for kp in added_kp:
        entries.append(_Entry(kp=kp, kp_fp=kp.fp))
    for kp in ambiguous_kp:
        entries.append(_Entry(kp=kp, kp_fp=kp.fp, unknown_reason="kaipoke_ambiguous"))

    # 見分ける。
    for entry in entries:
        entry_base = entry.base
        if entry_base is None:
            if entry.unknown_reason is not None:
                entry.cls = Classification("unknown", "kaipoke_ambiguous")
                continue
            entry.cls = classify(
                base_local=ABSENT_FINGERPRINT,
                base_kaipoke=ABSENT_FINGERPRINT,
                local_now=entry.local_fp or ABSENT_FINGERPRINT,
                kaipoke_now=entry.kp_fp or ABSENT_FINGERPRINT,
            )
            continue
        entry.cls = classify(
            base_local=entry_base.local_fingerprint,
            base_kaipoke=entry_base.kaipoke_fingerprint,
            local_now=None if entry.unknown_reason else entry.local_fp,
            kaipoke_now=entry.kp_fp,
            local_missing_reason=entry.unknown_reason or "visit_missing",
        )
        if entry.cls.outcome == "unknown" and entry.cls.unknown_reason == "no_base":
            # 月の始まりで向き不明として置いた基準 (``seed``): なぜかを分けて出す。
            entry.cls = Classification("unknown", _no_base_reason(entry_base))
        if (
            entry.cls.outcome == "kaipoke_changed"
            and entry_base.held_kaipoke_fingerprint
            and entry.kp_fp == entry_base.held_kaipoke_fingerprint
        ):
            # 映せない違い (§5-5): 中身が変わるまで出さない。
            entry.cls = Classification("in_sync")

    # 守り: 打刻・過ぎた日・開始済み (JST)、ピン、名簿、「消して足す」の組。
    live = [e for e in entries if e.cls is not None and e.cls.outcome != "in_sync"]
    live_visit_ids = [e.visit_id for e in live if e.visit_id is not None]
    checked_in = await load_checked_in_visit_ids(db, live_visit_ids)
    locked = await _locked_slots(db, (visits[v].patient_id for v in live_visit_ids if v in visits))
    patients = (await db.scalars(select(Patient).where(Patient.deleted_at.is_(None)))).all()
    patient_index = build_name_index({str(p.id): p.name for p in patients})
    staff_index, _ = await load_staff_name_index(db)

    untouchable: dict[int, str] = {}
    review: dict[int, str] = {}
    for i, entry in enumerate(live):
        sides: list[tuple[date, time]] = []
        visit = visits.get(entry.visit_id) if entry.visit_id else None
        if visit is not None:
            sides.append((visit.visit_date, visit.start_time))
        if entry.kp is not None:
            kp_start = _parse_hhmm(entry.kp.facts.start)
            if kp_start is not None:
                sides.append((entry.kp.facts.visit_date, kp_start))
        if entry.base is not None and (base_start := _base_start(entry.base)) is not None:
            sides.append((entry.base.visit_date, base_start))
        is_checked_in = entry.visit_id in checked_in if entry.visit_id else False
        reason: str | None = "checked_in" if is_checked_in else None
        for day, at in sides:
            reason = reason or guards.untouchable_reason(day, at, now, checked_in=False)
        if reason is not None:
            untouchable[i] = reason
            continue
        if visit is not None:
            pin = guards.pin_reason(
                movability_locked=(visit.patient_id, visit.visit_date.weekday(), visit.start_time)
                in locked,
                week_pinned=bool(visit.week_pinned),
            )
            if pin is not None:
                review[i] = pin
                continue
        if (
            entry.kp is not None
            and entry.cls is not None
            and entry.cls.outcome
            in (
                "kaipoke_changed",
                "both_changed",
            )
        ):
            name = _kp_side_review(entry.kp, patient_index, staff_index)
            if name is not None:
                review[i] = name

    # 「消して足す」(カイポケで消した行と足した行) は 1 組。片方でも触れなければ組ごと人が見る。
    changes: list[guards.PlanDeleteAdd] = []
    for i, entry in enumerate(live):
        if entry.cls is None or entry.cls.outcome != "kaipoke_changed":
            continue
        if entry.base is not None and entry.kp_fp == ABSENT_FINGERPRINT:
            key = _base_key_facts(entry.base)
            base_start = _base_start(entry.base)
            if key is not None and base_start is not None:
                changes.append(guards.PlanDeleteAdd(i, "delete", key[1], key[0], base_start))
        elif entry.base is None and entry.kp is not None:
            changes.append(
                guards.PlanDeleteAdd(
                    i,
                    "add",
                    entry.kp.facts.patient,
                    entry.kp.facts.visit_date,
                    _parse_hhmm(entry.kp.facts.start) or time(0, 0),
                )
            )
    pairs = guards.pair_plan_delete_adds(changes)
    for pair_key in guards.pairs_to_review(pairs, untouchable):
        if isinstance(pair_key, int) and pair_key not in untouchable:
            review[pair_key] = "pair_untouchable"
    if unseen:
        # 隣の月を読めていない: 境の近くで消えた・足した行は、月をまたぐ組の片方かもしれない。
        for change in changes:
            if (
                isinstance(change.key, int)
                and change.key not in untouchable
                and change.key not in review
                and _near_unseen_month(change.visit_date, unseen)
            ):
                review[change.key] = "month_boundary_unseen"

    # 一覧の行へ。日付が範囲に入る行だけ。種類で分ける。
    import_side = ("kaipoke_changed", "both_changed", "unknown")
    pending_import = 0
    for i, entry in enumerate(live):
        assert entry.cls is not None
        outcome: Outcome = entry.cls.outcome
        dates = [
            d
            for d in (
                entry.local.facts.visit_date if entry.local else None,
                entry.kp.facts.visit_date if entry.kp else None,
                entry.base.visit_date if entry.base else None,
            )
            if d is not None
        ]
        if not any(start <= d <= end for d in dates):
            continue
        local_date = entry.local.facts.visit_date if entry.local else None
        before_date = entry.base.visit_date if entry.base is not None else None
        can_send = True
        if outcome == "local_changed":
            send_date = local_date or before_date
            can_send = send_date is not None and guards.can_send_plan(
                send_date,
                now,
                before_date=before_date if before_date not in (None, send_date) else None,
            )
        mark = plan_mark(
            outcome,
            untouchable=untouchable.get(i),
            review=review.get(i),
            can_send=can_send,
            unknown_reason=entry.cls.unknown_reason,
        )
        if mark is None:
            continue
        if outcome in import_side and mark.list_kind in ("plan_in", "conflict", "unknown"):
            pending_import += 1
        wanted = outcome in import_side if kind == KIND_PLAN_IMPORT else outcome == "local_changed"
        if not wanted:
            continue
        target = min(d for d in dates if start <= d <= end)
        result.items.append(
            ItemDraft(
                list_kind=mark.list_kind,
                target_type="visit",
                target_date=target,
                direction=mark.direction,
                checked=mark.checked,
                key=f"v:{entry.visit_id}" if entry.visit_id else f"k:{entry.kp_fp}",
                visit_id=entry.visit_id,
                reason=mark.reason,
                before_values=(
                    {
                        "local": entry.base.local_values,
                        "kaipoke": entry.base.kaipoke_row,
                        "visit_date": entry.base.visit_date.isoformat(),
                    }
                    if entry.base is not None
                    else None
                ),
                after_values={
                    "local": entry.local.facts.as_dict() if entry.local else None,
                    "kaipoke": entry.kp.row if entry.kp else None,
                    "outcome": outcome,
                },
                base_fingerprint=entry.base.kaipoke_fingerprint if entry.base else None,
                kaipoke_fingerprint=entry.kp_fp,
                local_fingerprint=entry.local_fp,
                outcome=outcome,
            )
        )
    if kind == KIND_PLAN_SEND:
        # 送る前に取り込みが残っていれば知らせる (§6-2)。
        result.notes["pending_import_count"] = pending_import
    return result


# --- 実績 -------------------------------------------------------------------------


async def actual_start_date(db: AsyncSession, office_id: uuid.UUID) -> date | None:
    """実績の同期を始めた日 (``actual_start``・いちばん新しいもの)。無ければ None。"""
    return await db.scalar(
        select(KaipokeSyncSetting.effective_date)
        .where(KaipokeSyncSetting.office_id == office_id, KaipokeSyncSetting.kind == "actual_start")
        .order_by(KaipokeSyncSetting.effective_date.desc())
        .limit(1)
    )


def clip_actual_range(
    start: date, end: date, *, actual_start: date | None, today: date
) -> tuple[date, date] | None:
    """実績の範囲を、始めた日以降・前の日までに絞る。始めていない・空なら None。"""
    if actual_start is None:
        return None
    lo = max(start, actual_start)
    hi = min(end, today - timedelta(days=1))
    return (lo, hi) if lo <= hi else None


def actual_lookback_start(start: date, *, actual_start: date, today: date) -> date | None:
    """範囲の前に読む、送り済みを見直す日の始め (無ければ None)。

    範囲の始めの ``LOOKBACK_DAYS`` 日前から (月をまたいでも)。ただし今日から
    ``LOOKBACK_DAYS`` 日より前の送り済みは見直さないので、そこより前には戻らない。
    始めた日より前にも戻らない (Q8)。
    """
    lookback = max(
        start - timedelta(days=LOOKBACK_DAYS),
        today - timedelta(days=LOOKBACK_DAYS),
        actual_start,
    )
    return lookback if lookback < start else None


def _duration(start: str | None, end: str | None) -> int | None:
    """始めから終わりまでの分。終わりが始めより前なら夜中の 0 時をまたいだとみなす (+24 時間)。

    PlaywrightTest1 の ``kaipoke_popup.minutes_between`` と同じ数え方。
    """
    lo, hi = rules.to_minutes(start), rules.to_minutes(end)
    if lo is None or hi is None:
        return None
    d = hi - lo
    return d + 24 * 60 if d < 0 else d


def is_psychiatric_30(service: str | None, *spans: tuple[str | None, str | None]) -> bool:
    """精神の行で、どれかの時間 (カイポケの今・送る値) がちょうど 30 分か。

    送る値だけが 30 分 (30 分に合わせる)・カイポケの今だけが 30 分 (30 分の境をまたぐ)
    のどちらも、直接の送信では本文の形が変わる (``inPopupEstimationTimeDivision``) ので
    送らずに人が見る。サービス内容が空の行は精神と決められないので当てない。

    PlaywrightTest1 (``lib/kaipoke_apply.py`` の ``_psychiatric_30min``) と同じか、それより
    厳しい: あちらは区分の番号 (区分 1 が 02・区分 2 が 01/03) で精神を見分けるが、ここでは
    サービス内容に「精神」とある行をすべて当てる (人が見る側へ寄せる)。時間の数え方は同じ
    (夜中の 0 時をまたげば +24 時間)。
    """
    text = normalize_text(service).replace(" ", "")
    if not text or _PSY_MARK not in text:
        return False
    return any(_duration(start, end) == _PSY_MINUTES for start, end in spans)


async def build_actual_list(
    db: AsyncSession,
    *,
    office: Office,
    rows_by_month: Mapping[date, list[dict[str, str]]],
    start: date,
    end: date,
    now: datetime,
    lookback_start: date | None = None,
) -> ListResult:
    """実績の一覧 (``actual_send``)。``start``〜``end`` は ``clip_actual_range`` で絞った後の範囲。

    ``lookback_start``〜``start`` の前の日 (``actual_lookback_start``) は、送り済みの訪問だけを
    見直す (違えば出す)。拠点の名前で絞って 0 行なのに訪問があれば ``OfficeNameMismatchError``。
    """
    result = ListResult()
    today = guards.jst_today(now)
    office_name = _office_name(office)
    lo = min(start, lookback_start) if lookback_start is not None else start
    rk_all: list[rules.RkVisit] = []
    kp_all: list[rules.KpRow] = []
    office_rows = 0
    for first in sorted(rows_by_month):
        month = month_label(first)
        kp_dicts = [
            r for r in rows_by_month[first] if normalize_text(r.get(_COL_OFFICE)) == office_name
        ]
        office_rows += len(kp_dicts)
        kp_all.extend(r for r in kp_rows_from_dicts(kp_dicts, month) if lo <= r.date <= end)
        rk_all.extend(v for v in await load_rk_visits(db, month) if lo <= v.date <= end)

    # 拠点で絞る (月の実績は拠点を見ないので、ここで利用者の主の拠点で絞る)。
    visit_ids = [uuid.UUID(v.visit_id) for v in rk_all]
    visits: dict[uuid.UUID, Visit] = {}
    office_of: dict[uuid.UUID, uuid.UUID | None] = {}
    if visit_ids:
        for v, office_id in (
            await db.execute(
                select(Visit, Patient.primary_office_id)
                .join(Patient, Patient.id == Visit.patient_id)
                .where(Visit.id.in_(visit_ids))
            )
        ).all():
            visits[v.id] = v
            office_of[v.id] = office_id
    rk_all = [v for v in rk_all if office_of.get(uuid.UUID(v.visit_id)) == office.id]
    if office_rows == 0 and rk_all:
        raise OfficeNameMismatchError(
            office_name,
            _csv_office_names(r for m in sorted(rows_by_month) for r in rows_by_month[m]),
        )

    sent: dict[uuid.UUID, KaipokeActualSent] = {}
    if rk_all:
        for row in (
            await db.scalars(
                select(KaipokeActualSent)
                .where(
                    KaipokeActualSent.office_id == office.id,
                    KaipokeActualSent.result == "done",
                    KaipokeActualSent.visit_id.in_([uuid.UUID(v.visit_id) for v in rk_all]),
                )
                .order_by(KaipokeActualSent.sent_at.asc())
            )
        ).all():
            if row.visit_id is not None:
                sent[row.visit_id] = row  # いちばん新しい送り

    counts: dict[str, int] = defaultdict(int)
    for j in rules.judge(rk_all, kp_all):
        if j.rk is None:
            counts["kaipoke_only"] += 1
            continue
        vid = uuid.UUID(j.rk.visit_id)
        visit = visits.get(vid)
        kp = j.kp
        before = (
            {
                "start": kp.start,
                "end": kp.end,
                "staff": list(kp.staff),
                "k2_start": kp.k2_start,
                "k2_end": kp.k2_end,
                "service": kp.service,
                "business": kp.business,
            }
            if kp is not None
            else None
        )
        after = {
            # 画面に出す (誰の・どの訪問か)。指紋には入れない。
            "patient": j.rk.patient,
            "staff": list(j.rk.staff),
            "new_start": j.new_start,
            "new_end": j.new_end,
            "arrival": j.rk.arrival,
            "departure": j.rk.departure,
            "k2_apply": j.k2_apply,
            "status": j.status,
            "flags": [f.as_dict() for f in j.flags],
        }
        previous = sent.get(vid)
        if previous is not None and j.date < today - timedelta(days=LOOKBACK_DAYS):
            counts["sent_before_lookback"] += 1
            continue
        if j.date < start and previous is None:
            # 範囲の前の日 (さかのぼり) は、送り済みの見直しだけ。
            continue
        if j.status == rules.STATUS_MATCH:
            counts["match"] += 1
            continue
        overwritten: dict[str, Any] | None = None
        if previous is not None and kp is not None:
            sent_values = previous.sent_values or {}
            if (sent_values.get("new_start"), sent_values.get("new_end")) != (kp.start, kp.end):
                # 事務所がカイポケで手直しした (らく助の値で上書きする・前の値を残す)。
                overwritten = before
        draft = ItemDraft(
            list_kind="actual_out",
            target_type="actual",
            target_date=j.date,
            direction="out",
            checked=True,
            key=f"a:{vid}",
            visit_id=vid,
            before_values=before,
            after_values=after,
            overwritten_values=overwritten,
            kaipoke_fingerprint=_digest(before) if before is not None else None,
            local_fingerprint=_digest({"start": j.new_start, "end": j.new_end}),
            reason="kaipoke_edited" if overwritten is not None else None,
        )
        waiting = (
            j.rk.arrival is not None
            and j.rk.departure is None
            and j.date > today - timedelta(days=EXIT_WAIT_DAYS)
        )
        review_reason: str | None = None
        if j.status == rules.STATUS_MISSING:
            review_reason = "missing_in_kaipoke"
        elif kp is not None and kp.business == _CARE_BUSINESS:
            review_reason = "care_insurance"
        elif visit is not None and (
            (visit.required_staff_count or 1) >= 2 or visit.secondary_staff_id is not None
        ):
            review_reason = "two_person"
        elif kp is not None and is_psychiatric_30(
            kp.service, (kp.start, kp.end), (j.new_start, j.new_end)
        ):
            review_reason = "psychiatric_30"
        elif j.status == rules.STATUS_REVIEW:
            review_reason = "judge_review"
        if waiting:
            draft.list_kind, draft.direction, draft.checked = "exit_wait", None, False
            draft.reason = "exit_wait"
        elif review_reason is not None:
            draft.list_kind, draft.direction, draft.checked = "review", None, False
            draft.reason = review_reason
        result.items.append(draft)
        counts[draft.list_kind] += 1
    result.notes["counts"] = dict(counts)
    return result


__all__ = [
    "ACTUAL_REVIEW_LABELS",
    "BOUNDARY_DAYS",
    "EXIT_WAIT_DAYS",
    "IMPORT_RANGES",
    "KINDS",
    "KIND_ACTUAL_SEND",
    "KIND_PLAN_IMPORT",
    "KIND_PLAN_SEND",
    "LOOKBACK_DAYS",
    "PERIOD_RANGES",
    "PLAN_REVIEW_LABELS",
    "STOP_LABELS",
    "STOP_OFFICE_NAME_MISMATCH",
    "ItemDraft",
    "ListResult",
    "OfficeNameMismatchError",
    "actual_lookback_start",
    "actual_start_date",
    "boundary_months",
    "build_actual_list",
    "build_plan_list",
    "clip_actual_range",
    "is_psychiatric_30",
    "month_label",
    "months_between",
    "resolve_range",
    "started_months",
]
