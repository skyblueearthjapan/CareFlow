"""今日の同期: 一覧を開いたときにカイポケを読んで一覧を作る (段階 1c・見るだけ・§6-1).

* ジョブは ``daily-sync-read`` (``start_source_job``・他のジョブが動いていれば 409)。
* 読むのは、範囲にかかる月ごとのカイポケの CSV (予定＝``plan_csv``・実績＝``actual_csv``)。
  1 本でも読めない・空だったら一覧を作らない (空の CSV を「全部消えた」と読み違えない)。
  拠点の事業所名で絞って 0 行なのに基準・訪問があるときも作らない (``office_name_mismatch``)。
* 予定は、範囲が月の境から 7 日以内なら隣の月 (始めた月だけ) も読む (``adjacent_months``)。
  隣の月が読めない・始めていないときは止めずに、境の近くの消えた・足した行を「人が見る」に。
* 実績は、範囲の前の 7 日 (``lookback_start``・月をまたいでも) も読み、送り済みを見直す。
* 一覧は ``kaipoke_daily_sync_runs`` 1 行と ``kaipoke_daily_sync_items`` に置く。らく助の
  訪問・イベント・実績とカイポケには書かない。
* 前の日までに押した回で、人が印を外した行は「昨日見送った」を付けて印ありで出す (Q2)。
  向き不明・人が見る・触れない・送れない行は印を付けない。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import or_, select, update

from app.db.session import get_session_factory
from app.models.kaipoke_job import KaipokeJob
from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot
from app.models.kaipoke_sync import KaipokeDailySyncItem, KaipokeDailySyncRun
from app.models.office import Office
from app.models.office_feature_flag import OfficeFeatureFlag
from app.services.kaipoke import sources
from app.services.kaipoke.daily_sync import guards, lists
from app.services.kaipoke.sources import (
    KIND_ACTUAL_CSV,
    KIND_PLAN_CSV,
    OP_DAILY_SYNC_READ,
    STATUS_OK,
    SourceFetchResult,
    SourceJobCancelledError,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.kaipoke_client import KaipokeClient

logger = logging.getLogger(__name__)

#: 画面を出す旗 (見るだけでも要る・§7-4)。
FLAG_VIEW: Final = "kaipoke_daily_sync"
#: 押して書くための旗 (段階 2 以降。一覧の ``can_run`` に出すだけ)。
RUN_FLAGS: Final = {
    lists.KIND_PLAN_IMPORT: "kaipoke_daily_sync_import",
    lists.KIND_PLAN_SEND: "kaipoke_daily_sync_send",
    lists.KIND_ACTUAL_SEND: "kaipoke_daily_sync_actual",
}
#: 「昨日見送った」を引き継ぐ一覧 (人が印を外せる行)。
_SKIPPABLE: Final = ("plan_in", "plan_out", "conflict", "event", "actual_out")


class DailySyncError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def utcnow() -> datetime:
    """今 (試験で差し替える)。"""
    return datetime.now(UTC)


async def flag_on(db: AsyncSession, office_id: uuid.UUID, key: str) -> bool:
    row = await db.scalar(
        select(OfficeFeatureFlag).where(
            OfficeFeatureFlag.office_id == office_id, OfficeFeatureFlag.feature_key == key
        )
    )
    return bool(row and row.enabled_at is not None)


def _csv_kind(kind: str) -> str:
    return KIND_ACTUAL_CSV if kind == lists.KIND_ACTUAL_SEND else KIND_PLAN_CSV


async def start_read(
    db: AsyncSession,
    *,
    kind: str,
    office_id: uuid.UUID,
    range_name: str,
    anchor: date | None,
    user_id: uuid.UUID | None,
) -> tuple[KaipokeJob, KaipokeDailySyncRun]:
    """読むジョブと一覧の回 (``reading``) を立てて commit する。旗が OFF なら 404。"""
    if kind not in lists.KINDS:
        raise DailySyncError(404, "その種類の一覧はありません")
    office = await db.get(Office, office_id)
    if office is None or not await flag_on(db, office_id, FLAG_VIEW):
        raise DailySyncError(404, "この拠点では今日の同期を使っていません")
    now = utcnow()
    today = guards.jst_today(now)
    try:
        start, end = lists.resolve_range(kind, range_name, anchor, today)
    except ValueError as exc:
        raise DailySyncError(422, str(exc)) from exc
    notes: dict[str, Any] = {}
    adjacent: list[date] = []
    lookback_start: date | None = None
    if kind == lists.KIND_ACTUAL_SEND:
        actual_start = await lists.actual_start_date(db, office_id)
        clipped = lists.clip_actual_range(start, end, actual_start=actual_start, today=today)
        notes["actual_start"] = actual_start.isoformat() if actual_start else None
        if actual_start is None:
            notes["actual_not_started"] = True
        list_start, list_end = clipped if clipped else (start, start - timedelta(days=1))
        if clipped and actual_start is not None:
            # 送り済みの見直しは範囲の前の 7 日も (月をまたいでも読む)。
            lookback_start = lists.actual_lookback_start(
                list_start, actual_start=actual_start, today=today
            )
        months = lists.months_between(lookback_start or list_start, list_end)
    else:
        # 予定は過去の日を出さない (§5-1)。
        list_start, list_end = max(start, today), end
        months = lists.months_between(list_start, list_end)
        # 基準を始めていない月は読まない・一覧に出さない (§4-5)。
        started = await lists.started_months(db, office_id, months)
        notes["not_started_months"] = [lists.month_label(m) for m in months if m not in started]
        months = [m for m in months if m in started]
        if months:
            # 境から 7 日以内なら隣の月も読む (月をまたぐ「消して足す」)。始めていない隣の月は
            # 読めないものとして、境の近くの消えた・足した行を人が見る。
            near = lists.boundary_months(list_start, list_end)
            near_started = await lists.started_months(db, office_id, near)
            adjacent = [m for m in near if m in near_started]
            notes["boundary_unseen_months"] = [
                lists.month_label(m) for m in near if m not in near_started
            ]
    params = {
        "kind": kind,
        "office_id": str(office_id),
        "range": range_name,
        "start": list_start.isoformat(),
        "end": list_end.isoformat(),
        "months": [m.isoformat() for m in months],
        "adjacent_months": [m.isoformat() for m in adjacent],
    }
    range_info: dict[str, Any] = {
        "name": range_name,
        "selected_start": start.isoformat(),
        "selected_end": end.isoformat(),
        "start": list_start.isoformat(),
        "end": list_end.isoformat(),
    }
    if lookback_start is not None:
        range_info["lookback_start"] = lookback_start.isoformat()
    await db.commit()
    job = await sources.start_source_job(
        db,
        op=OP_DAILY_SYNC_READ,
        week_start=start - timedelta(days=start.weekday()),
        user_id=user_id,
        params=params,
        total=len(months) + len(adjacent),
    )
    job_id = job.id
    try:
        run = KaipokeDailySyncRun(
            office_id=office_id,
            kind=kind,
            sync_date=today,
            status="reading",
            read_job_id=job_id,
            read_by_user_id=user_id,
            stage="read",
            stage_results={"range": range_info, "notes": notes},
        )
        db.add(run)
        await db.commit()
    except BaseException:
        # 回を置けなかった: ジョブを決着させる (running のまま残すと他のジョブが 409 になる)。
        await db.rollback()
        await asyncio.shield(
            sources.finish_source_job(db, job_id, [], error="一覧の回を置けませんでした")
        )
        raise
    return job, run


async def _skipped_keys(
    db: AsyncSession, *, office_id: uuid.UUID, kind: str, today: date
) -> set[str]:
    """前の日までにいちばん新しく押した回で、人が印を外した行の鍵。"""
    last_run = await db.scalar(
        select(KaipokeDailySyncRun)
        .where(
            KaipokeDailySyncRun.office_id == office_id,
            KaipokeDailySyncRun.kind == kind,
            KaipokeDailySyncRun.run_at.is_not(None),
            KaipokeDailySyncRun.sync_date < today,
        )
        .order_by(KaipokeDailySyncRun.run_at.desc())
        .limit(1)
    )
    if last_run is None:
        return set()
    items = (
        await db.scalars(
            select(KaipokeDailySyncItem).where(
                KaipokeDailySyncItem.run_id == last_run.id,
                KaipokeDailySyncItem.checked.is_(False),
                KaipokeDailySyncItem.direction.is_not(None),
                KaipokeDailySyncItem.list_kind.in_(_SKIPPABLE),
                # 人が印を外した行だけ (送れない・灰色の行は、はじめから印なし)。
                or_(
                    KaipokeDailySyncItem.reason.is_(None),
                    KaipokeDailySyncItem.reason == "kaipoke_edited",
                ),
            )
        )
    ).all()
    out: set[str] = set()
    for item in items:
        if item.visit_id is not None:
            out.add(f"{'a' if item.target_type == 'actual' else 'v'}:{item.visit_id}")
        elif item.kaipoke_fingerprint:
            out.add(f"k:{item.kaipoke_fingerprint}")
    return out


async def _snapshot_rows(
    db: AsyncSession, results: list[SourceFetchResult]
) -> dict[date, list[dict[str, str]]]:
    out: dict[date, list[dict[str, str]]] = {}
    for result in results:
        snap = (
            await db.get(KaipokeSourceSnapshot, result.snapshot_id) if result.snapshot_id else None
        )
        out[result.period_start] = list(snap.rows or []) if snap is not None else []
    return out


async def build_and_store(
    db: AsyncSession,
    run: KaipokeDailySyncRun,
    rows_by_month: dict[date, list[dict[str, str]]],
    *,
    now: datetime,
    unseen_months: list[date] | None = None,
) -> KaipokeDailySyncRun:
    """読んだ行から一覧を作り、回と行を置いて commit する (``ready``)。

    ``unseen_months`` は、読めなかった隣の月 (始めていない隣の月は回の notes から足す)。
    """
    office = await db.get(Office, run.office_id)
    if office is None:
        raise DailySyncError(404, "拠点が見つかりません")
    rng = (run.stage_results or {}).get("range") or {}
    start = date.fromisoformat(rng["start"])
    end = date.fromisoformat(rng["end"])
    if run.kind == lists.KIND_ACTUAL_SEND:
        lookback = rng.get("lookback_start")
        built = await lists.build_actual_list(
            db,
            office=office,
            rows_by_month=rows_by_month,
            start=start,
            end=end,
            now=now,
            lookback_start=date.fromisoformat(lookback) if lookback else None,
        )
    else:
        notes_before = (run.stage_results or {}).get("notes") or {}
        unseen = {
            date.fromisoformat(f"{label}-01")
            for label in notes_before.get("boundary_unseen_months") or []
        }
        unseen.update(unseen_months or [])
        built = await lists.build_plan_list(
            db,
            kind=run.kind,
            office=office,
            rows_by_month=rows_by_month,
            start=start,
            end=end,
            now=now,
            unseen_months=unseen,
        )
        built.notes["boundary_unseen_months"] = [lists.month_label(m) for m in sorted(unseen)]
    skipped = await _skipped_keys(db, office_id=run.office_id, kind=run.kind, today=run.sync_date)
    counts: dict[str, int] = {}
    for draft in built.items:
        if draft.key in skipped and draft.list_kind in _SKIPPABLE and draft.direction is not None:
            draft.skipped_yesterday = True
            # 印を付けられる行だけ印を戻す (送れない・灰色の行は印なしのまま)。
            draft.checked = draft.reason is None or draft.reason == "kaipoke_edited"
        counts[draft.list_kind] = counts.get(draft.list_kind, 0) + 1
        db.add(
            KaipokeDailySyncItem(
                run_id=run.id,
                office_id=run.office_id,
                kind=run.kind,
                list_kind=draft.list_kind,
                target_type=draft.target_type,
                target_date=draft.target_date,
                visit_id=draft.visit_id,
                direction=draft.direction,
                checked=draft.checked,
                skipped_yesterday=draft.skipped_yesterday,
                before_values=draft.before_values,
                after_values=draft.after_values,
                overwritten_values=draft.overwritten_values,
                base_fingerprint=draft.base_fingerprint,
                kaipoke_fingerprint=draft.kaipoke_fingerprint,
                local_fingerprint=draft.local_fingerprint,
                reason=draft.reason,
            )
        )
    counts["total"] = len(built.items)
    run.list_counts = counts
    run.status = "ready"
    run.read_at = now
    run.stage_results = {
        **(run.stage_results or {}),
        "notes": {**((run.stage_results or {}).get("notes") or {}), **built.notes},
    }
    await db.commit()
    return run


async def _fail_run(
    db: AsyncSession, run_id: uuid.UUID, reason: str, *, notes: dict[str, Any] | None = None
) -> None:
    values: dict[str, Any] = {
        "status": "failed",
        "stop_reason": reason[:300],
        "finished_at": utcnow(),
    }
    if notes:
        run = await db.get(KaipokeDailySyncRun, run_id)
        stage = dict(run.stage_results or {}) if run is not None else {}
        stage["notes"] = {**(stage.get("notes") or {}), **notes}
        values["stage_results"] = stage
    await db.execute(
        update(KaipokeDailySyncRun)
        .where(KaipokeDailySyncRun.id == run_id, KaipokeDailySyncRun.status == "reading")
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def run_read(
    db: AsyncSession, client: KaipokeClient, job_id: uuid.UUID
) -> KaipokeDailySyncRun | None:
    """月ごとに CSV を読み、一覧を作る。ジョブは必ず決着させる。"""
    job = await db.get(KaipokeJob, job_id, populate_existing=True)
    run = await db.scalar(
        select(KaipokeDailySyncRun).where(KaipokeDailySyncRun.read_job_id == job_id)
    )
    if job is None or run is None or job.status != "running":
        await db.rollback()
        return run
    run_id = run.id
    params = job.params or {}
    kind = str(params["kind"])
    months = [date.fromisoformat(m) for m in params.get("months") or []]
    adjacent = [date.fromisoformat(m) for m in params.get("adjacent_months") or []]
    results: list[SourceFetchResult] = []
    error: str | None = None
    try:
        for first in [*months, *adjacent]:
            results.append(
                await sources.fetch_month_csv(
                    db, client, _csv_kind(kind), lists.month_label(first), job_id=job_id
                )
            )
        core = results[: len(months)]
        bad = [r for r in core if r.status != STATUS_OK]
        if bad:
            detail = "・".join(
                f"{lists.month_label(r.period_start)}"
                f"（{'空でした' if r.status == sources.STATUS_EMPTY else r.error or '失敗'}）"
                for r in bad
            )
            error = f"カイポケを読めませんでした: {detail}"
            await _fail_run(db, run_id, error)
        else:
            # 隣の月は読めなくても止めない (境の近くの行を人が見る)。
            side = results[len(months) :]
            unseen = [r.period_start for r in side if r.status != STATUS_OK]
            rows_by_month = await _snapshot_rows(
                db, core + [r for r in side if r.status == STATUS_OK]
            )
            run = await db.get(KaipokeDailySyncRun, run_id, populate_existing=True)
            assert run is not None
            await build_and_store(db, run, rows_by_month, now=utcnow(), unseen_months=unseen)
    except lists.OfficeNameMismatchError as exc:
        await db.rollback()
        error = lists.STOP_LABELS[lists.STOP_OFFICE_NAME_MISMATCH]
        await _fail_run(
            db,
            run_id,
            lists.STOP_OFFICE_NAME_MISMATCH,
            notes={"office_name_expected": exc.expected, "office_names_in_csv": exc.found},
        )
    except SourceJobCancelledError:
        await db.rollback()
        await _fail_run(db, run_id, "読むのが止められました")
    except asyncio.CancelledError:
        error = "中断されました"
        await asyncio.shield(_fail_run(db, run_id, error))
        raise
    except Exception as exc:  # noqa: BLE001 — 黙って死なせない (reading が残る)
        await db.rollback()
        logger.warning("daily sync read job %s failed: %s", job_id, exc)
        error = f"一覧を作る途中で失敗しました: {str(getattr(exc, 'detail', None) or exc)[:200]}"
        await _fail_run(db, run_id, error)
    finally:
        await asyncio.shield(sources.finish_source_job(db, job_id, results, error=error))
    return await db.get(KaipokeDailySyncRun, run_id, populate_existing=True)


async def run_read_job(*, job_id: uuid.UUID, client: KaipokeClient) -> KaipokeDailySyncRun | None:
    async with get_session_factory()() as db:
        return await run_read(db, client, job_id)


_OTHER_LABELS: Final = {
    "not_sendable": "今日と過去の日・月をまたぐ日の変更は送れません（カイポケで手で合わせてください）",
    "exit_wait": "退出の QR を待っています（7 日たったら到着＋35 分で送ります）",
    "kaipoke_edited": "カイポケで手直しあり（らく助の値で上書きします）",
    lists.STOP_OFFICE_NAME_MISMATCH: (
        "カイポケの事業所名が合いません（拠点のカイポケの名前と、CSV の事業所名を合わせてください）"
    ),
}


def _reason_label(reason: str | None) -> str | None:
    if reason is None:
        return None
    for table in (
        guards.UNTOUCHABLE_LABELS,
        guards.REVIEW_LABELS,
        guards.UNKNOWN_LABELS,
        lists.ACTUAL_REVIEW_LABELS,
        lists.PLAN_REVIEW_LABELS,
        _OTHER_LABELS,
    ):
        if reason in table:
            return table[reason]
    return reason


def item_view(item: KaipokeDailySyncItem) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "list_kind": item.list_kind,
        "target_type": item.target_type,
        "target_date": item.target_date.isoformat() if item.target_date else None,
        "visit_id": str(item.visit_id) if item.visit_id else None,
        "direction": item.direction,
        "checked": item.checked,
        "skipped_yesterday": item.skipped_yesterday,
        "reason": item.reason,
        "reason_label": _reason_label(item.reason),
        "before": item.before_values,
        "after": item.after_values,
        "overwritten": item.overwritten_values,
        "fingerprints": {
            "base": item.base_fingerprint,
            "kaipoke": item.kaipoke_fingerprint,
            "local": item.local_fingerprint,
        },
    }


async def read_view(db: AsyncSession, *, kind: str, job_id: uuid.UUID) -> dict[str, Any]:
    """読むジョブの進み具合と、できていれば一覧。"""
    run = await db.scalar(
        select(KaipokeDailySyncRun)
        .where(KaipokeDailySyncRun.read_job_id == job_id, KaipokeDailySyncRun.kind == kind)
        .execution_options(populate_existing=True)
    )
    if run is None or not await flag_on(db, run.office_id, FLAG_VIEW):
        raise DailySyncError(404, "その読み取りはありません")
    job = await db.get(KaipokeJob, job_id, populate_existing=True)
    items: list[KaipokeDailySyncItem] = []
    if run.status == "ready":
        items = list(
            (
                await db.scalars(
                    select(KaipokeDailySyncItem)
                    .where(KaipokeDailySyncItem.run_id == run.id)
                    .order_by(
                        KaipokeDailySyncItem.list_kind,
                        KaipokeDailySyncItem.target_date,
                        KaipokeDailySyncItem.id,
                    )
                )
            ).all()
        )
    summary = (job.result_summary or {}) if job is not None else {}
    stage = run.stage_results or {}
    return {
        "job": {
            "id": str(job_id),
            "status": job.status if job is not None else None,
            "done": summary.get("done"),
            "total": summary.get("total"),
            "error": summary.get("error"),
        },
        "run": {
            "id": str(run.id),
            "kind": run.kind,
            "status": run.status,
            "sync_date": run.sync_date.isoformat(),
            "read_at": run.read_at.isoformat() if run.read_at else None,
            "range": stage.get("range"),
            "notes": stage.get("notes") or {},
            "counts": run.list_counts or {},
            "stop_reason": run.stop_reason,
            "stop_reason_label": _reason_label(run.stop_reason),
            "can_run": await flag_on(db, run.office_id, RUN_FLAGS[run.kind]),
        },
        "items": [item_view(i) for i in items],
    }


__all__ = [
    "FLAG_VIEW",
    "RUN_FLAGS",
    "DailySyncError",
    "build_and_store",
    "flag_on",
    "item_view",
    "read_view",
    "run_read",
    "run_read_job",
    "start_read",
    "utcnow",
]
