"""今月のようす — 月ごとの未送信とカイポケとの違い (読むだけ・連携の画面の段階 2).

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15-2。

* 保存済みのカイポケの写し (``kaipoke_csv_snapshots``) とらく助の訪問を、週ごとに今の
  ``build_local_diff(current_csv=...)`` で比べて数えるだけ。カイポケは読まない。
  シート (``correction_sheets``) も知らせも作らない (``unsent-summary`` との違い)。
* 未送信 = 選んだ月の明日以降の違いのうち、送れるもの (担当なし・自動で送れない種類を除く)。
  カイポケとの違い = 選んだ月の今日までの違い (送れないので、取り込むかカイポケで合わせる)。
* 月をまたぐ週は、その週を読んだ写し (週の写し) があるときだけ、選んだ月の日で数える。
  月まるごとの写しでは片方の月しか見えず、偽の違いが出るため数えない (``unsent-summary`` と同じ考え)。
* 登録の抜けで送らない行も未送信から除き、理由は ``send_check`` で返す (月で 1 つにまとめる)。
* 職員の予定 (イベント) は帯の ●未送信と同じ ``build_outbound_plan`` の送れる行を、選んだ月の
  明日以降の日で数える (``unsent_events``)。カイポケの写しを使わないので、読んでいない週でも数える。
* 同じ写し・同じ訪問・同じ職員／コース／利用者様／職員の予定の更新時刻なら、10 分は前の答えを使う
  (ページを開くたびに比べ直さない)。担当の名前やコースを変えても、次に開いたときに数え直す。
* ``last_sent_at`` (最後にカイポケへ予定を送り終えた時刻) は月によらないので、月の答えの外で読む。
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import func, select

from app.models.course import Course
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_job import KaipokeJob
from app.models.patient import Patient
from app.models.staff import Staff, StaffEvent
from app.models.visit import Visit
from app.services.kaipoke.csv_snapshot import get_latest
from app.services.kaipoke.month_send import jst_today, month_bounds
from app.services.kaipoke.send_check import (
    SendMasters,
    SendRow,
    blocked_item_codes,
    build_send_check,
    empty_send_check,
    load_masters,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 前の答えを使う秒数。
CACHE_SECONDS: float = 600.0
_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_CACHE_MAX: Final = 32


def clear_cache() -> None:
    _CACHE.clear()


def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


async def _snapshot_for(db: AsyncSession, monday: date) -> KaipokeCsvSnapshot | None:
    """その週を比べるのに使える写し。月をまたぐ週は、その週の写しだけ。"""
    crosses = _ym(monday) != _ym(monday + timedelta(days=6))
    if crosses:
        return await db.scalar(
            select(KaipokeCsvSnapshot)
            .where(
                KaipokeCsvSnapshot.month == _ym(monday),
                KaipokeCsvSnapshot.division == "plan",
                KaipokeCsvSnapshot.week_start == monday,
            )
            .order_by(KaipokeCsvSnapshot.fetched_at.desc())
            .limit(1)
        )
    return await get_latest(db, month=_ym(monday), week_start=monday)


#: 「カイポケへ予定を送った」に数える送信 (訪問・職員の予定)。
SEND_OPS: Final = ("apply", "events-outbound")


async def last_sent_at(db: AsyncSession) -> datetime | None:
    """最後にカイポケへ予定を送り終えた時刻 (送り終えた送信だけ・無ければ None)。"""
    # 試し (dry_run) の apply も op は "apply" なので除く (inbound.real_apply_record と同じ見方)。
    if db.get_bind().dialect.name == "postgresql":
        op = KaipokeJob.params["op"].astext
        not_dry = func.coalesce(KaipokeJob.params["dry_run"].astext, "false") != "true"
    else:
        op = func.json_extract(KaipokeJob.params, "$.op")
        not_dry = func.coalesce(func.json_extract(KaipokeJob.params, "$.dry_run"), 0) == 0
    job = await db.scalar(
        select(KaipokeJob)
        .where(KaipokeJob.status == "completed", op.in_(SEND_OPS), not_dry)
        .order_by(func.coalesce(KaipokeJob.completed_at, KaipokeJob.created_at).desc())
        .limit(1)
    )
    if job is None:
        return None
    return job.completed_at or job.created_at


async def _count_events(
    db: AsyncSession,
    monday: date,
    month: str,
    today: date,
    internal_map: dict[UUID, str],
    staff_names: dict[UUID, str],
) -> int:
    """その週の職員の予定のうち、まだ送っていない送れるもの (選んだ月の明日以降の日)。

    職員の対応表と名前は月で 1 度だけ読み、週ごとに使い回す (週の数だけ読み直さない)。
    """
    from app.services.kaipoke.events_outbound import build_outbound_plan

    plan = await build_outbound_plan(db, monday, internal_map=internal_map, staff_names=staff_names)
    return sum(
        1
        for i in plan.items
        if i.sendable and _ym(i.target_date) == month and i.target_date > today
    )


def _mondays(month: str) -> list[date]:
    first, last = month_bounds(month)
    monday = first - timedelta(days=first.weekday())
    out = []
    while monday <= last:
        out.append(monday)
        monday += timedelta(days=7)
    return out


async def _count_week(
    db: AsyncSession,
    monday: date,
    snap: KaipokeCsvSnapshot,
    month: str,
    today: date,
    masters: SendMasters | None,
    send_rows: list[SendRow],
) -> tuple[int, int, int]:
    """(未送信, 送れない違い (担当なしなど・明日以降), カイポケとの違い (今日まで))。

    送る候補の行を ``send_rows`` に足す (送信の前の確認は、呼び出し側が月で 1 度だけする)。
    ``masters`` が None = 明日以降の日が無い週。
    """
    from app.api.v1.integrations import resolve_item_date
    from app.services.kaipoke.local_diff import build_local_diff, correction_before_after
    from app.services.kaipoke.rpa_capability import rpa_unsupported_item_ids, unassigned_item_ids

    corrections, _meta = await build_local_diff(
        db,
        month=_ym(monday),
        office_id=snap.office_id,
        week_start=monday,
        week_end=monday + timedelta(days=6),
        direction="outbound",
        current_csv=snap.csv_text,
    )
    rows = []
    for i, c in enumerate(corrections):
        before, after = correction_before_after(c)
        rows.append(SimpleNamespace(id=i, action=c.action, before=before, after=after))
    skip = rpa_unsupported_item_ids(rows) | unassigned_item_ids(rows)
    incomplete = blocked_item_codes(rows, masters) if masters is not None else {}
    y, m = int(month[:4]), int(month[5:7])
    unsent = blocked = past = 0
    for r in rows:
        d = resolve_item_date(r.action, r.before, r.after, monday)
        if d is None or (d.year, d.month) != (y, m):
            continue
        if d <= today:
            past += 1
        elif r.id in skip:
            blocked += 1
        else:
            after_date = resolve_item_date("add", r.before, r.after, monday)
            send_rows.append(SendRow(r, after_date, r.id in incomplete))
            if r.id in incomplete:
                blocked += 1
            else:
                unsent += 1
    return unsent, blocked, past


async def month_status(db: AsyncSession, month: str, now: datetime | None = None) -> dict[str, Any]:
    """1 か月の未送信・違い・週ごとの内訳・最後に読んだ時刻。"""
    today = jst_today(now)
    first, last = month_bounds(month)
    mondays = _mondays(month)
    snaps = [await _snapshot_for(db, mon) for mon in mondays]
    latest_visit = await db.scalar(
        select(func.max(Visit.updated_at)).where(
            Visit.visit_date >= mondays[0], Visit.visit_date <= mondays[-1] + timedelta(days=6)
        )
    )
    visit_count = await db.scalar(
        select(func.count())
        .select_from(Visit)
        .where(Visit.visit_date >= first, Visit.visit_date <= last)
    )
    # 送る CSV には職員・コース・利用者様の名前や区分も入るので、その更新時刻も鍵に入れる。
    masters = (
        await db.execute(
            select(
                select(func.max(Staff.updated_at)).scalar_subquery(),
                select(func.max(Course.updated_at)).scalar_subquery(),
                select(func.max(Patient.updated_at)).scalar_subquery(),
                # 職員の予定は消すと max が動かないので、行の数も鍵に入れる。
                select(func.max(StaffEvent.updated_at)).scalar_subquery(),
                select(func.count()).select_from(StaffEvent).scalar_subquery(),
            )
        )
    ).one()
    key = (
        month,
        today,
        tuple((s.id, s.fetched_at) if s is not None else None for s in snaps),
        latest_visit,
        visit_count,
        tuple(masters),
    )
    hit = _CACHE.get(key)
    if hit is not None and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]

    from app.services.kaipoke.events_outbound import load_staff_maps

    # 職員の対応表は、まだ先の日がある週に来て初めて読む (過ぎた月では読まない)。
    staff_maps: tuple[dict[UUID, str], dict[UUID, str]] | None = None
    send_masters: SendMasters | None = None
    send_rows: list[SendRow] = []
    # 控えごとの、送る範囲の「日」→ 実日付 (月の控えは複数の週で共有する)。
    snap_days: dict[UUID, tuple[str, dict[int, date]]] = {}
    weeks: list[dict[str, Any]] = []
    unsent = blocked = past = events = 0
    unread_starts: list[str] = []
    read_at: datetime | None = None
    for monday, snap in zip(mondays, snaps, strict=True):
        lo, hi = max(monday, first), min(monday + timedelta(days=6), last)
        entry: dict[str, Any] = {
            "week_start": monday.isoformat(),
            "date_from": lo.isoformat(),
            "date_to": hi.isoformat(),
            "crosses_month": _ym(monday) != _ym(monday + timedelta(days=6)),
            "unsent": None,
            "unsent_events": 0,
            "blocked": None,
            "past_diff": None,
            "read_at": None,
        }
        if hi > today:
            if staff_maps is None:
                staff_maps = await load_staff_maps(db)
            e = await _count_events(db, monday, month, today, *staff_maps)
            entry["unsent_events"] = e
            events += e
        if snap is None:
            if hi > today:
                unread_starts.append(monday.isoformat())
        else:
            if hi > today:
                if send_masters is None:
                    send_masters = await load_masters(db)
                days = snap_days.setdefault(snap.id, (snap.csv_text, {}))[1]
                d = max(lo, today + timedelta(days=1))
                while d <= hi:
                    days[d.day] = d
                    d += timedelta(days=1)
            u, b, p = await _count_week(
                db, monday, snap, month, today, send_masters if hi > today else None, send_rows
            )
            entry.update(unsent=u, blocked=b, past_diff=p, read_at=snap.fetched_at.isoformat())
            unsent, blocked, past = unsent + u, blocked + b, past + p
            if read_at is None or snap.fetched_at > read_at:
                read_at = snap.fetched_at
        weeks.append(entry)
    send_check = empty_send_check()
    if send_masters is not None:
        send_check = await build_send_check(
            db, send_masters, send_rows, today=today, snapshots=snap_days.values()
        )
    result = {
        "month": month,
        "unsent": unsent,
        "unsent_events": events,
        "blocked": blocked,
        "past_diff": past,
        "unread_weeks": len(unread_starts),
        "unread_week_starts": unread_starts,
        "read_at": read_at.isoformat() if read_at is not None else None,
        "weeks": weeks,
        "send_check": send_check,
    }
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = (time.monotonic(), result)
    return result
