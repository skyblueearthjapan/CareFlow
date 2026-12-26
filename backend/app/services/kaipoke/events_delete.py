"""イベントをカイポケから消す控え (らく助→カイポケ・削除).

正典 = ``docs/plans/kaipoke-event-delete-design-2026-12-06.md`` §3-2 (PO 12/6)。

* 控えを作る: らく助でカイポケ由来のイベント (``source='kaipoke'``・番号が
  ``RE_EXTERNAL_ID`` に合う) を消したときだけ。手入力・固定・番号の無い行は作らない。
  職員の内部 ID は番号の 2 つ目なので、内部 ID の分からない職員の行は対象にならない。
* 取り込みで戻さない: 「まだ消す」(pending・failed) の番号は add にしない。
* 送る窓: その週の「まだ消す」を「消す」行として出す。過ぎた日も送れる (PO 12/6:
  Q3 を「過ぎた分も送る」に変えた)。過ぎた日の行には「過ぎた日の予定です」と添える。
  1 回に送るのは 3 件まで (Q4)。送っている途中のジョブに入っている控えは送れない・取りやめられない。
* 休みの送信 (``leave_outbound``) が作った行は控えにしない (休みは休みの画面で取り消す)。
* カイポケで人が先に消した: 取り込みのプレビューは読むだけで、控えを書き換えない。読めた日に
  番号が見当たらなければ、送る窓の行に「カイポケに見当たりません（送ると済みになります）」と
  添える。済みにするのは、人が送ったときの RPA の already_gone だけ。
* 結果: deleted・already_gone → sent / failed → failed と理由 / 返りに無い → そのまま
  (古い RPA は ``deletes`` を読み飛ばす。送れたことにしない)。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.kaipoke_job import KaipokeJob
from app.models.leave import StaffLeaveKaipoke
from app.models.staff import Staff, StaffEvent
from app.models.staff_event_kaipoke_delete import (
    ACTIVE_DELETE_STATUSES,
    StaffEventKaipokeDelete,
)
from app.services.checkin.actuals import as_utc
from app.services.kaipoke.events_inbound import RE_EXTERNAL_ID
from app.services.kaipoke.events_outbound import EVENT_SOURCE_KAIPOKE
from app.services.kaipoke.sync_report_items import stop_reason

#: 1 回に送る削除の上限 (PO 12/6 Q4・RPA の EVENT_DELETE_MAX_PER_RUN と同じ値)。
MAX_DELETES_PER_SEND = 3
#: RPA が「消せた」「もう無かった」と返す outcome。
DELETE_DONE_OUTCOMES: tuple[str, ...] = ("deleted", "already_gone")
#: RPA の返りに削除の行が無かった (古い RPA は ``deletes`` を読み飛ばす)。
NO_DELETE_RESULT = "no_delete_result"
#: 今日 (JST) より前の日の行に添える一言 (送れる・PO 12/6)。
PAST_DATE_NOTE = "過ぎた日の予定です"
#: 最後に読んだカイポケに番号が見当たらなかった行に添える一言 (済みにするのは送ったとき)。
NOT_FOUND_NOTE = "カイポケに見当たりません（送ると済みになります）"
#: 取り込みのプレビューのジョブの op (``params.op``)。
EVENTS_PREVIEW_OP = "events-preview"
#: 送っている途中のジョブに入っている控え (送れない・取りやめられない)。
RUNNING_REASON = "いまカイポケへ送っている途中です。終わるまでお待ちください"
#: 送っているジョブの op (``events_outbound_apply_start``)。
EVENTS_OUTBOUND_OP = "events-outbound"


@dataclass
class DeleteRow:
    """送る窓の「消す」1 行。"""

    delete_id: UUID
    staff_id: UUID
    staff_name: str
    external_id: str
    target_date: date
    start: str  # HH:MM
    end: str  # HH:MM
    title: str
    status: str  # pending / failed
    sendable: bool
    reason: str | None = None
    note: str | None = None
    last_reason: str | None = None


def _hhmm(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


async def is_sent_leave_event(db: AsyncSession, ev: StaffEvent) -> bool:
    """らく助の休みの送信 (``leave_outbound``) がカイポケへ送って作った行か。"""
    ext = (ev.external_id or "").strip()
    if ev.source != EVENT_SOURCE_KAIPOKE or not ext:
        return False
    found = await db.scalar(
        select(StaffLeaveKaipoke.id).where(StaffLeaveKaipoke.kaipoke_external_id == ext).limit(1)
    )
    return found is not None


async def running_delete_ids(db: AsyncSession) -> set[UUID]:
    """送っている途中 (``events-outbound`` のジョブが動いている) の控えの id。"""
    from app.services.kaipoke.sources import active_rpa_jobs

    out: set[UUID] = set()
    for job in await active_rpa_jobs(db):
        params = job.params or {}
        if params.get("op") != EVENTS_OUTBOUND_OP:
            continue
        for ref in params.get("delete_refs") or []:
            try:
                out.add(UUID(str(ref)))
            except (ValueError, TypeError):
                continue
    return out


async def record_kaipoke_delete(
    db: AsyncSession,
    ev: StaffEvent,
    *,
    user_id: UUID | None,
    now: datetime,
) -> StaffEventKaipokeDelete | None:
    """消すイベントがカイポケ由来なら控えを 1 行置く。commit しない。

    同じ番号の「まだ消す」控えがもうあれば、それを返す (2 行にしない)。
    """
    ext = (ev.external_id or "").strip()
    if ev.source != EVENT_SOURCE_KAIPOKE or not RE_EXTERNAL_ID.match(ext):
        return None
    existing = await db.scalar(
        select(StaffEventKaipokeDelete).where(
            StaffEventKaipokeDelete.external_id == ext,
            StaffEventKaipokeDelete.status.in_(ACTIVE_DELETE_STATUSES),
        )
    )
    if existing is not None:
        return existing
    row = StaffEventKaipokeDelete(
        staff_id=ev.staff_id,
        staff_event_id=ev.id,
        external_id=ext,
        event_date=ev.starts_at.date(),
        start_time=ev.starts_at.time().replace(tzinfo=None),
        end_time=ev.ends_at.time().replace(tzinfo=None),
        title=(ev.title or "").strip(),
        status="pending",
        requested_at=now,
        requested_by_user_id=user_id,
    )
    db.add(row)
    await db.flush()
    return row


async def active_delete_external_ids(db: AsyncSession) -> set[str]:
    """「まだカイポケから消す」控えの番号 (取り込みで戻さない)。"""
    rows = await db.scalars(
        select(StaffEventKaipokeDelete.external_id).where(
            StaffEventKaipokeDelete.status.in_(ACTIVE_DELETE_STATUSES)
        )
    )
    return set(rows.all())


async def count_active_deletes(db: AsyncSession, week_start: date) -> int:
    """その週 (月〜日) の「まだ消す」控えの数 (●未送信の帯に別の行で出す)。"""
    week_end = week_start + timedelta(days=6)
    n = await db.scalar(
        select(func.count())
        .select_from(StaffEventKaipokeDelete)
        .where(
            StaffEventKaipokeDelete.status.in_(ACTIVE_DELETE_STATUSES),
            StaffEventKaipokeDelete.event_date >= week_start,
            StaffEventKaipokeDelete.event_date <= week_end,
        )
    )
    return int(n or 0)


async def build_delete_rows(db: AsyncSession, week_start: date, today: date) -> list[DeleteRow]:
    """その週 (月〜日) の「まだ消す」控えを窓の行にする。read-only。"""
    week_end = week_start + timedelta(days=6)
    rows = (
        await db.scalars(
            select(StaffEventKaipokeDelete)
            .where(
                StaffEventKaipokeDelete.status.in_(ACTIVE_DELETE_STATUSES),
                StaffEventKaipokeDelete.event_date >= week_start,
                StaffEventKaipokeDelete.event_date <= week_end,
            )
            .order_by(
                StaffEventKaipokeDelete.event_date,
                StaffEventKaipokeDelete.start_time,
                StaffEventKaipokeDelete.requested_at,
            )
        )
    ).all()
    staff_ids = {r.staff_id for r in rows}
    names: dict[UUID, str] = {}
    if staff_ids:
        names = {
            s.id: s.name
            for s in (await db.scalars(select(Staff).where(Staff.id.in_(staff_ids)))).all()
        }
    running = await running_delete_ids(db) if rows else set()
    read_days, seen_keys, read_at = (
        await latest_event_read(db, week_start) if rows else (set(), set(), None)
    )
    out: list[DeleteRow] = []
    for r in rows:
        in_flight = r.id in running
        notes = []
        if r.event_date < today:
            notes.append(PAST_DATE_NOTE)
        # 読んだ後に置いた控えには添えない: らく助から送って番号が付いた行は、
        # その読みのときカイポケにまだ無かっただけ (見当たらないとは言えない)。
        if (
            read_at is not None
            and as_utc(read_at) > as_utc(r.requested_at)
            and r.event_date in read_days
            and r.external_id not in seen_keys
        ):
            notes.append(NOT_FOUND_NOTE)
        out.append(
            DeleteRow(
                delete_id=r.id,
                staff_id=r.staff_id,
                staff_name=names.get(r.staff_id, "(不明)"),
                external_id=r.external_id,
                target_date=r.event_date,
                start=_hhmm(r.start_time),
                end=_hhmm(r.end_time),
                title=r.title or "(無題)",
                status=r.status,
                sendable=not in_flight,
                reason=RUNNING_REASON if in_flight else None,
                note="。".join(notes) or None,
                last_reason=r.last_reason,
            )
        )
    return out


async def find_not_found_deletes(
    db: AsyncSession,
    *,
    seen_keys: set[str],
    days: set[date],
    read_started_at: datetime | None = None,
) -> list[str]:
    """読めた日の「まだ消す」控えのうち、カイポケの読みに番号が無いものの番号。read-only。

    人がカイポケで先に消したらしい控え。ここでは書き換えない (プレビューは読むだけ・
    済みにするのは送ったときの RPA の already_gone だけ)。``days`` は番号の有無を
    言える日 (月〜土・表示された日・番号の無い行が無い日) だけを渡す。
    ``read_started_at`` (読み始めた時刻) を渡すと、それより前に置いた控えだけを数える
    (build_delete_rows の「見当たりません」と同じ — 読みの途中に置いた控えは数えない)。
    """
    if not days:
        return []
    rows = (
        await db.execute(
            select(StaffEventKaipokeDelete.external_id, StaffEventKaipokeDelete.requested_at).where(
                StaffEventKaipokeDelete.status.in_(ACTIVE_DELETE_STATUSES),
                StaffEventKaipokeDelete.event_date.in_(days),
            )
        )
    ).all()
    return sorted(
        ext
        for ext, requested_at in rows
        if ext not in seen_keys
        and (read_started_at is None or as_utc(read_started_at) > as_utc(requested_at))
    )


async def latest_event_read(
    db: AsyncSession, week_start: date
) -> tuple[set[date], set[str], datetime | None]:
    """その週を最後に読めた取り込みのプレビュー (完了したジョブ) の、読めた日・見えた番号・
    読み始めた時刻 (started_at・無ければ created_at)。

    記録の無い古いジョブ・読めていない週は (空, 空, None) を返す (何も添えない)。
    """
    jobs = (
        await db.scalars(
            select(KaipokeJob)
            .where(
                KaipokeJob.job_type == "fetch",
                KaipokeJob.status == "completed",
                KaipokeJob.week_start == week_start,
            )
            .order_by(KaipokeJob.completed_at.desc(), KaipokeJob.created_at.desc())
            .limit(20)
        )
    ).all()
    for job in jobs:
        if (job.params or {}).get("op") != EVENTS_PREVIEW_OP:
            continue
        record = (job.result_summary or {}).get("event_read")
        if not isinstance(record, dict):
            return set(), set(), None
        days: set[date] = set()
        for raw in record.get("days") or []:
            try:
                days.add(date.fromisoformat(str(raw)))
            except ValueError:
                continue
        read_at = job.started_at or job.created_at
        return days, {str(k) for k in record.get("seen_keys") or []}, read_at
    return set(), set(), None


def to_rpa_deletes(rows: list[DeleteRow]) -> list[dict[str, Any]]:
    """送る「消す」行 → RPA ``/api/individual-tasks-apply`` の ``deletes`` (items とは別)。"""
    return [
        {
            "external_ref": str(r.delete_id),
            "external_key": r.external_id,
            "date": r.target_date.isoformat(),
            "start": r.start,
            "end": r.end,
            "title": r.title,
        }
        for r in rows
        if r.sendable
    ]


async def settle_delete_results(
    db: AsyncSession,
    *,
    job_id: UUID,
    delete_refs: list[str],
    results: list[dict[str, Any]],
    now: datetime,
) -> dict[str, int]:
    """RPA の結果で控えの状態を進める。commit しない。

    返りに無い控えは状態を変えず ``last_reason=no_delete_result`` だけ残す
    (送れたことにしない・次の窓にまた出る)。
    """
    by_ref = {
        str(r.get("external_ref") or ""): r
        for r in results or []
        if isinstance(r, dict) and str(r.get("external_ref") or "") in set(delete_refs)
    }
    counts = {"deleted": 0, "already_gone": 0, "delete_failed": 0, "delete_not_returned": 0}
    for ref in delete_refs:
        try:
            row = await db.get(StaffEventKaipokeDelete, UUID(ref))
        except (ValueError, TypeError):
            row = None
        if row is None:
            continue
        row.job_id = job_id
        result = by_ref.get(ref)
        if row.status not in ACTIVE_DELETE_STATUSES:
            # 送っている間に取りやめられた控え。同じ番号の新しい控えと取り合わないよう
            # 状態は変えず、結果の理由だけ残す。
            if result is not None:
                row.last_reason = str(result.get("outcome") or "")[:64] or None
            continue
        if result is None:
            row.last_reason = NO_DELETE_RESULT
            counts["delete_not_returned"] += 1
            continue
        outcome = str(result.get("outcome") or "")
        if outcome in DELETE_DONE_OUTCOMES:
            row.status = "sent"
            row.sent_at = now
            row.last_reason = outcome
            counts[outcome] += 1
        else:
            row.status = "failed"
            reason = str(result.get("reason") or result.get("error") or "") or "unknown"
            reason = stop_reason(reason, str(result.get("error") or "")) or reason
            row.last_reason = reason[:64]
            counts["delete_failed"] += 1
    await db.flush()
    return counts
