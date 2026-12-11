"""Dashboard aggregation endpoints (Phase 7 — W2-D).

Read-only endpoints that summarise the `visits` table for the homepage
dashboard. Staff users see their own assigned visits across all three slots
(primary, secondary/同行, mentor); admin/manager see everything.

Implementation notes
────────────────────
* Today's KPI is one indexed `WHERE visit_date = today` query plus a tiny
  Python pass to compute overlaps (cheap for the per-day cardinality we
  expect — typically < 200 rows).
* Trend uses a single `GROUP BY visit_date` query over the requested window
  and back-fills missing days with zeros so the chart is gap-free.
* The week aggregate is the ISO week containing today (Mon–Sun).
* `cancelled` visits are excluded from every aggregate (today / week / trend)
  so they neither inflate visit totals nor drag down completion rates.
* `/staff-performance` (スタッフ別の実績・管理者のみ) の集計は
  ``services/dashboard_staff_performance.py`` (設計
  ``docs/plans/dashboard-staff-performance-design-2026-09-30.md``)。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, or_, select

from app.core.deps import CurrentActiveUser, DbDep, require_role
from app.models.cancel_candidate import STATUS_OPEN, CancelCandidate
from app.models.user import User, normalize_user_role
from app.models.visit import (
    VISIT_STATUS_CANCELLED,
    VISIT_STATUS_COMPLETED,
    Visit,
)
from app.schemas.dashboard import (
    CancelDecisionBody,
    DashboardKpiResponse,
    DashboardTrendItem,
    DashboardTrendResponse,
    StaffPerformanceResponse,
)
from app.services import cancel_candidates, week_baseline
from app.services.dashboard_staff_performance import MAX_PERIOD_DAYS, build_staff_performance

router = APIRouter()

# All "today"/"end" date math is anchored to JST so a request issued from a
# UTC-region VPS still uses Japan local-day boundaries (the staff-facing UI
# is JST-only). Status comparisons below use the typed constants imported
# from `app.models.visit` (backed by the `VisitStatus` Literal).
JST = ZoneInfo("Asia/Tokyo")

_ALLOWED_ROLES = {"admin", "staff"}


def _require_dashboard_role(role: str) -> None:
    # アカウント権限は 2 値 (管理者/一般・2026-08-09)。旧 'manager' は別名正規化。
    if normalize_user_role(role) not in _ALLOWED_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")


def _staff_scope(stmt, role: str, staff_id: UUID | None):
    """Restrict a select() to the caller's own visits when role='staff'.

    A visit is "the caller's own" when the caller is in any of the three
    staff slots — primary, secondary (同行), or mentor — so a同行/mentor
    visit still surfaces in the dashboard KPIs of the accompanying staff.

    Returns a sentinel (None) when the user is staff without a linked
    `staff_id`, so the caller can short-circuit to empty aggregates instead
    of issuing a query that would return everything.
    """
    if role != "staff":
        return stmt
    if staff_id is None:
        return None
    return stmt.where(
        or_(
            Visit.primary_staff_id == staff_id,
            Visit.secondary_staff_id == staff_id,
            Visit.mentor_staff_id == staff_id,
        )
    )


def _iso_week_bounds(today: date) -> tuple[date, date]:
    """Return (Monday, Sunday) of the ISO week containing `today`."""
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    return monday, sunday


def _count_overlaps(rows: list[tuple[UUID | None, object, object]]) -> int:
    """Count visits that overlap another visit sharing the same primary_staff.

    `rows` is a list of `(primary_staff_id, start_time, end_time)` tuples for
    a single day. Visits without a primary_staff are skipped.
    Each side of an overlapping pair is counted, matching how the UI
    surfaces "重複している予定" badges.
    """
    by_staff: dict[UUID, list[tuple[object, object]]] = {}
    for staff_id, start, end in rows:
        if staff_id is None:
            continue
        by_staff.setdefault(staff_id, []).append((start, end))

    overlapping = 0
    for slots in by_staff.values():
        slots.sort(key=lambda x: x[0])
        is_overlap = [False] * len(slots)
        for i in range(len(slots)):
            for j in range(i + 1, len(slots)):
                if slots[j][0] >= slots[i][1]:
                    break  # sorted by start; no further overlaps with i
                is_overlap[i] = True
                is_overlap[j] = True
        overlapping += sum(1 for x in is_overlap if x)
    return overlapping


@router.get(
    "/kpi",
    response_model=DashboardKpiResponse,
    summary="Today + this-week dashboard KPI",
)
async def get_kpi(db: DbDep, user: CurrentActiveUser) -> DashboardKpiResponse:
    _require_dashboard_role(user.role)

    today = datetime.now(JST).date()
    week_start, week_end = _iso_week_bounds(today)

    # ---- Today's roll-up ---------------------------------------------------
    # Cancelled visits are excluded so they neither count toward
    # `today_visits` nor inflate `today_overlapping`. Status constants come
    # from `app.models.visit` (typed by the `VisitStatus` Literal).
    today_stmt = select(
        Visit.primary_staff_id,
        Visit.start_time,
        Visit.end_time,
        Visit.status,
    ).where(
        Visit.deleted_at.is_(None),
        Visit.visit_date == today,
        Visit.status != VISIT_STATUS_CANCELLED,
    )

    today_stmt = _staff_scope(today_stmt, user.role, user.staff_id)
    if today_stmt is None:
        return DashboardKpiResponse(
            today_visits=0,
            today_completed=0,
            today_unassigned=0,
            today_overlapping=0,
            this_week_visits=0,
            this_week_completion_rate=0.0,
        )

    today_rows = (await db.execute(today_stmt)).all()
    today_visits = len(today_rows)
    today_completed = sum(1 for r in today_rows if r.status == VISIT_STATUS_COMPLETED)
    today_unassigned = sum(1 for r in today_rows if r.primary_staff_id is None)
    today_overlapping = _count_overlaps(
        [(r.primary_staff_id, r.start_time, r.end_time) for r in today_rows]
    )

    # ---- This week's roll-up ----------------------------------------------
    # Cancelled visits are excluded so the weekly total and completion rate
    # reflect operational visits only (consistent with today's KPI above).
    week_stmt = select(
        func.count(Visit.id).label("total"),
        func.sum(case((Visit.status == VISIT_STATUS_COMPLETED, 1), else_=0)).label("completed"),
    ).where(
        Visit.deleted_at.is_(None),
        Visit.visit_date >= week_start,
        Visit.visit_date <= week_end,
        Visit.status != VISIT_STATUS_CANCELLED,
    )
    week_stmt = _staff_scope(week_stmt, user.role, user.staff_id)
    # _staff_scope cannot return None here because we returned early above.
    assert week_stmt is not None
    week_row = (await db.execute(week_stmt)).one()
    week_total = int(week_row.total or 0)
    week_completed = int(week_row.completed or 0)
    week_rate = (week_completed / week_total) if week_total > 0 else 0.0

    return DashboardKpiResponse(
        today_visits=today_visits,
        today_completed=today_completed,
        today_unassigned=today_unassigned,
        today_overlapping=today_overlapping,
        this_week_visits=week_total,
        this_week_completion_rate=round(week_rate, 4),
    )


@router.get(
    "/trend",
    response_model=DashboardTrendResponse,
    summary="Daily visit trend (last N days)",
)
async def get_trend(
    db: DbDep,
    user: CurrentActiveUser,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> DashboardTrendResponse:
    _require_dashboard_role(user.role)

    end = datetime.now(JST).date()
    start = end - timedelta(days=days - 1)

    stmt = (
        select(
            Visit.visit_date.label("d"),
            func.count(Visit.id).label("total"),
            func.sum(case((Visit.status == VISIT_STATUS_COMPLETED, 1), else_=0)).label("completed"),
            func.sum(case((Visit.primary_staff_id.is_(None), 1), else_=0)).label("unassigned"),
        )
        .where(
            Visit.deleted_at.is_(None),
            Visit.visit_date >= start,
            Visit.visit_date <= end,
            # Cancelled visits are excluded from trend totals to match the
            # exclusion rule applied to today/week aggregates.
            Visit.status != VISIT_STATUS_CANCELLED,
        )
        .group_by(Visit.visit_date)
        .order_by(Visit.visit_date.asc())
    )

    scoped = _staff_scope(stmt, user.role, user.staff_id)
    if scoped is None:
        # Staff with no linked staff_id → empty (but well-formed) series.
        items = [
            DashboardTrendItem(date=start + timedelta(days=i), total=0, completed=0, unassigned=0)
            for i in range(days)
        ]
        return DashboardTrendResponse(items=items, days=days, start_date=start, end_date=end)

    rows = (await db.execute(scoped)).all()
    by_date = {
        r.d: (int(r.total or 0), int(r.completed or 0), int(r.unassigned or 0)) for r in rows
    }
    items: list[DashboardTrendItem] = []
    for i in range(days):
        d = start + timedelta(days=i)
        total, completed, unassigned = by_date.get(d, (0, 0, 0))
        items.append(
            DashboardTrendItem(date=d, total=total, completed=completed, unassigned=unassigned)
        )

    return DashboardTrendResponse(items=items, days=days, start_date=start, end_date=end)


@router.get(
    "/staff-performance",
    response_model=StaffPerformanceResponse,
    summary="スタッフ別の訪問の実績 (管理者のみ)",
)
async def get_staff_performance(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    office_id: Annotated[UUID | None, Query()] = None,
) -> StaffPerformanceResponse:
    """期間 (既定 = 今週) のスタッフ別の実績 (設計 dashboard-staff-performance §3 / §7)。

    実績の画面なので、期間の終わりは今日 (JST) までに切る (先の予定は数えない)。
    """
    if (date_from is None) != (date_to is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="期間は始めと終わりの両方を指定してください (両方省くと今週)",
        )
    today = datetime.now(JST).date()
    if date_from is None or date_to is None:
        date_from, date_to = _iso_week_bounds(today)
    if date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="期間の始めが終わりより後になっています",
        )
    if date_from > today:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="期間の始めが今日より後になっています (実績は今日までを数えます)",
        )
    date_to = min(date_to, today)
    if (date_to - date_from).days + 1 > MAX_PERIOD_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"期間は {MAX_PERIOD_DAYS} 日以内で選んでください",
        )
    return await build_staff_performance(db, date_from, date_to, office_id=office_id)


@router.post(
    "/cancel-baseline/monday/run",
    summary="元の予定の控え: 控えの無いまま始まった週を控える (VPS の cron 用・admin)",
)
async def run_cancel_baseline_monday(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[
        date | None,
        Query(
            description="cron を逃した週を後から控えるとき: その週の月曜 (12/21 の週から・いまの週まで)"
        ),
    ] = None,
) -> dict:
    """その週の控えが無ければ、いまのらく助の予定を控える.

    ``week_start`` を省くと、日本時間の月曜にだけその週を控える (月曜でなければ何もしない)。
    何回流しても・同時に流しても、同じ週に 2 つは作らない。
    正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2。
    """
    try:
        result = await week_baseline.run_monday_fallback(
            db, datetime.now(UTC), week_start=week_start
        )
    except week_baseline.FallbackWeekError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    await db.commit()
    return result


# ---- キャンセル見込みとキャンセル率 (docs/plans/staff-cancel-rate-api-2026-12-11.md) ----

_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


def _month_or_current(month: str | None) -> str:
    if month:
        return month
    today = datetime.now(JST).date()
    return f"{today.year:04d}-{today.month:02d}"


@router.get(
    "/cancel-candidates",
    summary="キャンセル見込みの一覧 (管理者のみ)",
)
async def get_cancel_candidates(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str | None, Query(pattern=_MONTH_PATTERN)] = None,
    only_undecided: bool = False,
) -> dict:
    """その月 (訪問の日・日本時間) のまだ開いている見込み. 日・開始の順."""
    return await cancel_candidates.list_candidates(
        db, _month_or_current(month), only_undecided=only_undecided
    )


@router.put(
    "/cancel-candidates/{candidate_id}",
    summary="キャンセル見込みを人が判定する (管理者のみ)",
)
async def put_cancel_candidate(
    candidate_id: UUID,
    body: CancelDecisionBody,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> dict:
    """判定・メモ・数える職員を保存し、履歴を残す. 選び直しもできる."""
    # 抜き出しと同時に来ても、抜き出しの後の行を見る (行を押さえる・SQLite では何もしない)。
    cand = await db.get(CancelCandidate, candidate_id, with_for_update=True)
    if cand is None or cand.status != STATUS_OPEN:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="見込みがありません")
    kwargs: dict = {}
    if "note" in body.model_fields_set:
        kwargs["note"] = body.note
    try:
        await cancel_candidates.decide(
            db,
            cand,
            user_id=user.id,
            decision=body.decision,
            counted_staff_ids=body.counted_staff_ids,
            now=datetime.now(UTC),
            **kwargs,
        )
    except cancel_candidates.DecisionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    await db.commit()
    await db.refresh(cand)
    (item,) = await cancel_candidates.serialize(db, [cand])
    return item


@router.get(
    "/cancel-rates",
    summary="職員ごとのキャンセル率 (管理者のみ)",
)
async def get_cancel_rates(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str | None, Query(pattern=_MONTH_PATTERN)] = None,
) -> dict:
    """分母 = その月の元の予定のうち、その職員が 1 人目か 2 人目の訪問 (新人を除く).

    数える週は、終わって (日本時間) 見込みを抜き出した週だけ (``weeks_covered``)。まだの週は
    ``weeks_pending``。
    """
    return await cancel_candidates.cancel_rates(db, _month_or_current(month), now=datetime.now(UTC))


@router.get(
    "/cancel-rates/{staff_id}",
    summary="職員 1 人のキャンセルの患者様ごとの内訳 (管理者のみ)",
)
async def get_cancel_rate_detail(
    staff_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str | None, Query(pattern=_MONTH_PATTERN)] = None,
) -> dict:
    out = await cancel_candidates.staff_cancel_detail(
        db, staff_id, _month_or_current(month), now=datetime.now(UTC)
    )
    if out is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="職員がいません")
    return out


@router.post(
    "/cancel-candidates/extract/run",
    summary="キャンセル見込みを抜き出す・見直す (VPS の cron 用・admin)",
)
async def run_cancel_candidates_extract(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[
        date | None,
        Query(description="その週だけを見直すとき: 終わった週の月曜 (控えがある週)"),
    ] = None,
) -> dict:
    """週が終わった控えの週 (いまの週から 6 週前まで) の見込みを作る・見直す.

    先に、前日と当日の元の予定へ、その日の患者様の状態と新人かどうかを控える。
    何回流しても同じ。人の判定・メモ・数える職員は変えない。
    """
    try:
        result = await cancel_candidates.run_extraction(
            db, datetime.now(UTC), week_start=week_start
        )
    except cancel_candidates.ExtractWeekError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    await db.commit()
    return result
