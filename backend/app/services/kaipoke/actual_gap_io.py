"""実績だけ時刻が変わった訪問 — 材料を読む・実績を取る・らく助の訪問を合わせる.

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §3-1。判定そのものは
``actual_gap.find_actual_gaps`` (純粋な関数) が持つ。ここは DB と RPA の出入りだけ。

* 実績の CSV は ``sources.fetch_month_csv(kind=actual_csv, wait=False)`` で取る
  (読み取りだけ・export の守りを通る・``kaipoke_source_snapshots`` に置く)。
* 予定の側は、取り込みで保存した週の現況 CSV (``kaipoke_csv_snapshots``) をそのまま使う。
* 合わせるときは、既存の「今週だけ移動」(``schedule_v2._apply_visit_move_week_only``)
  と同じ道を通る (2 名訪問の組も一緒に動く・``manual_week``・操作の記録)。
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select

from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import VISIT_STATUS_CANCELLED, VISIT_STATUS_PLANNED, Visit
from app.services.kaipoke.actual_gap import (
    ActualGapResult,
    DatedRow,
    GapVisit,
    find_actual_gaps,
    month_dated_rows,
    week_dated_rows,
)
from app.services.kaipoke.inbound import load_checked_in_visit_ids
from app.services.kaipoke.plan_actual_compare import parse_rows
from app.services.kaipoke.sources import KIND_ACTUAL_CSV, STATUS_OK, fetch_month_csv

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.kaipoke_client import KaipokeClient

#: 見ていない理由 (画面にそのまま出す)。
MSG_FUTURE = "まだ実績の無い週なので、ずれは見ていません"
MSG_ACTUAL_FAILED = "実績を読めなかったので、ずれは見ていません"
MSG_ACTUAL_EMPTY = "カイポケに実績がまだ無いので、ずれは見ていません"
MSG_NO_PLAN = "取り込みのときの予定が見つからないので、ずれは見ていません"


class ActualGapNotChecked(Exception):  # noqa: N818 — 「見ていない」は失敗ではない
    """ずれを見られなかった (理由は ``message``)。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def past_week_days(week_start: date, today: date) -> list[date]:
    """週 (月〜日) のうち今日までの日。"""
    return [d for d in (week_start + timedelta(days=i) for i in range(7)) if d <= today]


def months_of(days: list[date]) -> list[str]:
    return sorted({f"{d.year:04d}-{d.month:02d}" for d in days})


def _hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def _rows_to_csv(rows: list[dict[str, Any]]) -> str:
    """``kaipoke_source_snapshots.rows`` (ヘッダ名の dict) → CSV の文字 (parse_rows に渡す)。"""
    header: list[str] = []
    for row in rows:
        for key in row:
            if key not in header:
                header.append(key)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(k, "") for k in header])
    return buf.getvalue()


async def fetch_week_actuals(
    db: AsyncSession, client: KaipokeClient, week_start: date, today: date
) -> None:
    """週の今日までの日を含む月の実績 CSV を取って置く。取れなければ ``ActualGapNotChecked``。"""
    days = past_week_days(week_start, today)
    if not days:
        raise ActualGapNotChecked(MSG_FUTURE)
    for month in months_of(days):
        result = await fetch_month_csv(db, client, KIND_ACTUAL_CSV, month, wait=False)
        if result.status != STATUS_OK:
            raise ActualGapNotChecked(
                MSG_ACTUAL_EMPTY if result.error is None else MSG_ACTUAL_FAILED
            )


async def _plan_rows(db: AsyncSession, week_start: date) -> list[DatedRow]:
    snap = await db.scalar(
        select(KaipokeCsvSnapshot)
        .where(
            KaipokeCsvSnapshot.week_start == week_start,
            KaipokeCsvSnapshot.division == "plan",
        )
        .order_by(KaipokeCsvSnapshot.fetched_at.desc())
        .limit(1)
    )
    if snap is not None:
        return week_dated_rows(parse_rows(snap.csv_text), week_start)
    # 週の写しが無ければ、月まるごとの写しで足りるか見る (両方の月とも要る)。
    out: list[DatedRow] = []
    for month in months_of([week_start + timedelta(days=i) for i in range(7)]):
        msnap = await db.scalar(
            select(KaipokeCsvSnapshot)
            .where(
                KaipokeCsvSnapshot.month == month,
                KaipokeCsvSnapshot.week_start.is_(None),
                KaipokeCsvSnapshot.division == "plan",
            )
            .order_by(KaipokeCsvSnapshot.fetched_at.desc())
            .limit(1)
        )
        if msnap is None:
            raise ActualGapNotChecked(MSG_NO_PLAN)
        year, mon = int(month[:4]), int(month[5:7])
        out += month_dated_rows(
            parse_rows(msnap.csv_text), year=year, month=mon, week_start=week_start
        )
    return out


async def _actual_rows(db: AsyncSession, week_start: date, today: date) -> list[DatedRow]:
    days = past_week_days(week_start, today)
    if not days:
        raise ActualGapNotChecked(MSG_FUTURE)
    out: list[DatedRow] = []
    for month in months_of(days):
        year, mon = int(month[:4]), int(month[5:7])
        snap = await db.scalar(
            select(KaipokeSourceSnapshot).where(
                KaipokeSourceSnapshot.kind == KIND_ACTUAL_CSV,
                KaipokeSourceSnapshot.period_start == date(year, mon, 1),
            )
        )
        if snap is None or snap.status != STATUS_OK:
            raise ActualGapNotChecked(MSG_ACTUAL_FAILED)
        out += month_dated_rows(
            parse_rows(_rows_to_csv(snap.rows or [])), year=year, month=mon, week_start=week_start
        )
    return out


async def _week_visits(db: AsyncSession, week_start: date, today: date) -> list[GapVisit]:
    rows = (
        await db.execute(
            select(Visit, Patient.name)
            .join(Patient, Patient.id == Visit.patient_id)
            .where(
                Visit.visit_date >= week_start,
                Visit.visit_date <= min(week_start + timedelta(days=6), today),
                Visit.deleted_at.is_(None),
                Visit.status != VISIT_STATUS_CANCELLED,
            )
        )
    ).all()
    staff_ids = {sid for v, _ in rows for sid in (v.primary_staff_id, v.secondary_staff_id) if sid}
    names: dict[uuid.UUID, str] = {}
    if staff_ids:
        names = dict(
            (await db.execute(select(Staff.id, Staff.name).where(Staff.id.in_(staff_ids)))).all()
        )
    return [
        GapVisit(
            id=v.id,
            visit_date=v.visit_date,
            patient_name=patient_name,
            start=_hhmm(v.start_time),
            end=_hhmm(v.end_time),
            staff_names=tuple(
                names.get(sid, "") for sid in (v.primary_staff_id, v.secondary_staff_id) if sid
            ),
        )
        for v, patient_name in rows
    ]


async def compute_week_gaps(db: AsyncSession, week_start: date, today: date) -> ActualGapResult:
    """置いてある予定・実績の写しと、いまのらく助の訪問からずれを出す (RPA は呼ばない)。"""
    actual = await _actual_rows(db, week_start, today)
    plan = await _plan_rows(db, week_start)
    visits = await _week_visits(db, week_start, today)
    checked = await load_checked_in_visit_ids(db, [v.id for v in visits])
    return find_actual_gaps(plan, actual, visits, checked, today)


# --- 合わせる ------------------------------------------------------------------


class ActualGapCheckedInError(Exception):
    """合わせようとした訪問 (2 名訪問の組を含む) に打刻が付いている。"""

    def __init__(self, visit_ids: list[uuid.UUID]) -> None:
        super().__init__(f"checked in: {visit_ids}")
        self.visit_ids = visit_ids


@dataclass
class AlignOverlap:
    visit_id: uuid.UUID
    staff_name: str
    other_patient_name: str
    other_start: str
    other_end: str


@dataclass
class AlignResult:
    aligned: list[uuid.UUID] = field(default_factory=list)
    #: 合わせなかった訪問 → 理由 (``not_found`` = もうずれていない / ``not_planned``)。
    skipped: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    overlaps: list[AlignOverlap] = field(default_factory=list)


def _overlaps(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    return a_start < b_end and b_start < a_end


async def align_visits(
    db: AsyncSession,
    *,
    week_start: date,
    visit_ids: list[uuid.UUID],
    today: date,
    user_id: uuid.UUID,
) -> AlignResult:
    """ずれの訪問を実績の時刻に合わせる。commit は呼び出し側。

    実績の時刻は画面から受け取らず、置いてある写しから出し直したずれの一覧で決める。
    打刻が 1 つでも付いていれば (2 名訪問の組を含む) 何も変えずに
    ``ActualGapCheckedInError`` を投げる。
    """
    from app.api.v1.schedule_v2 import _apply_visit_move_week_only
    from app.services.op_log_service import fmt_time, fmt_weekday, record_op

    requested = list(dict.fromkeys(visit_ids))
    targets = list(
        (
            await db.scalars(
                select(Visit).where(Visit.id.in_(requested), Visit.deleted_at.is_(None))
            )
        ).all()
    )
    # 2 名訪問の組 (同じ方・日・開始) も打刻を確かめる (組ごと動くため)。
    group_ids: set[uuid.UUID] = set()
    for v in targets:
        group_ids.update(
            (
                await db.scalars(
                    select(Visit.id).where(
                        Visit.patient_id == v.patient_id,
                        Visit.visit_date == v.visit_date,
                        Visit.start_time == v.start_time,
                        Visit.deleted_at.is_(None),
                    )
                )
            ).all()
        )
    checked = await load_checked_in_visit_ids(db, list(group_ids))
    if checked:
        raise ActualGapCheckedInError(sorted(checked, key=str))

    gaps = {g.visit_id: g for g in (await compute_week_gaps(db, week_start, today)).gaps}
    by_id = {v.id: v for v in targets}
    result = AlignResult()
    op_group = uuid.uuid4()
    moved_ids: set[uuid.UUID] = set()
    for vid in requested:
        gap = gaps.get(vid)
        visit = by_id.get(vid)
        if gap is None or visit is None:
            result.skipped.append((vid, "not_found"))
            continue
        if visit.status != VISIT_STATUS_PLANNED:
            result.skipped.append((vid, "not_planned"))
            continue
        old_start = visit.start_time
        new_start = time.fromisoformat(gap.actual_start)
        new_end = time.fromisoformat(gap.actual_end)
        group = list(
            (
                await db.scalars(
                    select(Visit).where(
                        Visit.patient_id == visit.patient_id,
                        Visit.visit_date == visit.visit_date,
                        Visit.start_time == old_start,
                        Visit.status == VISIT_STATUS_PLANNED,
                        Visit.deleted_at.is_(None),
                    )
                )
            ).all()
        )
        iso_year, iso_week, iso_wd = visit.visit_date.isocalendar()
        weekday = iso_wd - 1
        journal = partial(
            record_op,
            db,
            user_id=user_id,
            iso_year=iso_year,
            iso_week=iso_week,
            op_group_id=op_group,
            strict=True,
            clear_redo=False,
        )
        counters: dict[str, Any] = {"visits": 0, "patients": set()}
        await _apply_visit_move_week_only(
            db,
            patient_id=visit.patient_id,
            old_weekday=weekday,
            old_start=old_start,
            new_weekday=weekday,
            new_start=new_start,
            new_course=None,
            iso_year=iso_year,
            iso_week=iso_week,
            counters=counters,
            journal=journal,
        )
        # 「今週だけ移動」は長さを保つので、終わりの時刻は実績にそろえる。
        for g in group:
            g.end_time = new_end
            moved_ids.add(g.id)
        await db.flush()
        await record_op(
            db,
            user_id=user_id,
            iso_year=iso_year,
            iso_week=iso_week,
            op_group_id=op_group,
            op_kind="move_visit_week_only",
            label=(
                f"{gap.patient_name}様を {fmt_weekday(weekday)}{_hhmm(old_start)}→"
                f"{fmt_weekday(weekday)}{gap.actual_start} に合わせる（カイポケの実績）"
            ),
            forward_payload={
                "op": "move_visit_week_only",
                "patient_id": str(visit.patient_id),
                "iso_year": iso_year,
                "iso_week": iso_week,
                "from_weekday": weekday,
                "from_start": fmt_time(old_start),
                "to_weekday": weekday,
                "to_start": fmt_time(new_start),
            },
            inverse_payload={
                "op": "move_visit_week_only",
                "patient_id": str(visit.patient_id),
                "iso_year": iso_year,
                "iso_week": iso_week,
                "from_weekday": weekday,
                "from_start": fmt_time(new_start),
                "to_weekday": weekday,
                "to_start": fmt_time(old_start),
            },
            clear_redo=False,
        )
        result.aligned.append(vid)

    result.overlaps = await _find_overlaps(db, [by_id[v] for v in result.aligned], moved_ids)
    return result


async def _find_overlaps(
    db: AsyncSession, aligned: list[Visit], moved_ids: set[uuid.UUID]
) -> list[AlignOverlap]:
    """合わせた訪問と、同じ職員の別の訪問の重なり (止めずに知らせるだけ)。"""
    out: list[AlignOverlap] = []
    for v in aligned:
        for sid in (v.primary_staff_id, v.secondary_staff_id):
            if sid is None:
                continue
            others = (
                await db.execute(
                    select(Visit, Patient.name)
                    .join(Patient, Patient.id == Visit.patient_id)
                    .where(
                        Visit.visit_date == v.visit_date,
                        Visit.deleted_at.is_(None),
                        Visit.status != VISIT_STATUS_CANCELLED,
                        Visit.id.notin_(moved_ids),
                        or_(Visit.primary_staff_id == sid, Visit.secondary_staff_id == sid),
                    )
                )
            ).all()
            staff_name = await db.scalar(select(Staff.name).where(Staff.id == sid)) or ""
            for o, pname in others:
                if _overlaps(v.start_time, v.end_time, o.start_time, o.end_time):
                    out.append(
                        AlignOverlap(
                            visit_id=v.id,
                            staff_name=staff_name,
                            other_patient_name=pname,
                            other_start=_hhmm(o.start_time),
                            other_end=_hhmm(o.end_time),
                        )
                    )
    return out
