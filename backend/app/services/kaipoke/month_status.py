"""今月のようす — 月ごとの未送信とカイポケとの違い (読むだけ・連携の画面の段階 2).

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15-2。

* 保存済みのカイポケの写し (``kaipoke_csv_snapshots``) とらく助の訪問を、週ごとに今の
  ``build_local_diff(current_csv=...)`` で比べて数えるだけ。カイポケは読まない。
  シート (``correction_sheets``) も知らせも作らない (``unsent-summary`` との違い)。
* 未送信 = 選んだ月の明日以降の違いのうち、送れるもの (担当なし・自動で送れない種類を除く)。
  カイポケとの違い = 選んだ月の今日までの違い (送れないので、取り込むかカイポケで合わせる)。
* 月をまたぐ週は、その週を読んだ写し (週の写し) があるときだけ、選んだ月の日で数える。
  月まるごとの写しでは片方の月しか見えず、偽の違いが出るため数えない (``unsent-summary`` と同じ考え)。
* 同じ写し・同じ訪問・同じ職員／コース／利用者様の更新時刻なら、10 分は前の答えを使う
  (ページを開くたびに比べ直さない)。担当の名前やコースを変えても、次に開いたときに数え直す。
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import func, select

from app.models.course import Course
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import Visit
from app.services.kaipoke.csv_snapshot import get_latest
from app.services.kaipoke.month_send import jst_today, month_bounds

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


def _mondays(month: str) -> list[date]:
    first, last = month_bounds(month)
    monday = first - timedelta(days=first.weekday())
    out = []
    while monday <= last:
        out.append(monday)
        monday += timedelta(days=7)
    return out


async def _count_week(
    db: AsyncSession, monday: date, snap: KaipokeCsvSnapshot, month: str, today: date
) -> tuple[int, int, int]:
    """(未送信, 送れない違い (担当なしなど・明日以降), カイポケとの違い (今日まで))。"""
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

    weeks: list[dict[str, Any]] = []
    unsent = blocked = past = 0
    unread = 0
    read_at: datetime | None = None
    for monday, snap in zip(mondays, snaps, strict=True):
        lo, hi = max(monday, first), min(monday + timedelta(days=6), last)
        entry: dict[str, Any] = {
            "week_start": monday.isoformat(),
            "date_from": lo.isoformat(),
            "date_to": hi.isoformat(),
            "crosses_month": _ym(monday) != _ym(monday + timedelta(days=6)),
            "unsent": None,
            "blocked": None,
            "past_diff": None,
            "read_at": None,
        }
        if snap is None:
            if hi > today:
                unread += 1
        else:
            u, b, p = await _count_week(db, monday, snap, month, today)
            entry.update(unsent=u, blocked=b, past_diff=p, read_at=snap.fetched_at.isoformat())
            unsent, blocked, past = unsent + u, blocked + b, past + p
            if read_at is None or snap.fetched_at > read_at:
                read_at = snap.fetched_at
        weeks.append(entry)
    result = {
        "month": month,
        "unsent": unsent,
        "blocked": blocked,
        "past_diff": past,
        "unread_weeks": unread,
        "read_at": read_at.isoformat() if read_at is not None else None,
        "weeks": weeks,
    }
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = (time.monotonic(), result)
    return result
