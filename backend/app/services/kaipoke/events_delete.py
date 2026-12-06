"""イベントをカイポケから消す控え (らく助→カイポケ・削除).

正典 = ``docs/plans/kaipoke-event-delete-design-2026-12-06.md`` §3-2 (PO 12/6)。

* 控えを作る: らく助でカイポケ由来のイベント (``source='kaipoke'``・番号が
  ``RE_EXTERNAL_ID`` に合う) を消したときだけ。手入力・固定・番号の無い行は作らない。
  職員の内部 ID は番号の 2 つ目なので、内部 ID の分からない職員の行は対象にならない。
* 取り込みで戻さない: 「まだ消す」(pending・failed) の番号は add にしない。
* 送る窓: その週の「まだ消す」を「消す」行として出す。今日 (JST) より前の日は送らない
  (Q3: 「カイポケで消してください」)。1 回に送るのは 3 件まで (Q4)。
* 結果: deleted・already_gone → sent / failed → failed と理由 / 返りに無い → そのまま
  (古い RPA は ``deletes`` を読み飛ばす。送れたことにしない)。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.staff import Staff, StaffEvent
from app.models.staff_event_kaipoke_delete import (
    ACTIVE_DELETE_STATUSES,
    StaffEventKaipokeDelete,
)
from app.services.kaipoke.events_inbound import RE_EXTERNAL_ID
from app.services.kaipoke.events_outbound import EVENT_SOURCE_KAIPOKE

#: 1 回に送る削除の上限 (PO 12/6 Q4・RPA の EVENT_DELETE_MAX_PER_RUN と同じ値)。
MAX_DELETES_PER_SEND = 3
#: RPA が「消せた」「もう無かった」と返す outcome。
DELETE_DONE_OUTCOMES: tuple[str, ...] = ("deleted", "already_gone")
#: RPA の返りに削除の行が無かった (古い RPA は ``deletes`` を読み飛ばす)。
NO_DELETE_RESULT = "no_delete_result"
#: 今日より前の日 (送らない・Q3)。
PAST_DATE_REASON = "カイポケで消してください（今日より前の日は送りません）"
SUNDAY_REASON = "日曜日はカイポケ取込対象外のため送りません。カイポケで消してください"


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
    last_reason: str | None = None


def _hhmm(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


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
    out: list[DeleteRow] = []
    for r in rows:
        sendable = True
        reason: str | None = None
        if r.event_date < today:
            sendable = False
            reason = PAST_DATE_REASON
        elif r.event_date.weekday() == 6:
            sendable = False
            reason = SUNDAY_REASON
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
                sendable=sendable,
                reason=reason,
                last_reason=r.last_reason,
            )
        )
    return out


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
            row.last_reason = reason[:64]
            counts["delete_failed"] += 1
    await db.flush()
    return counts
