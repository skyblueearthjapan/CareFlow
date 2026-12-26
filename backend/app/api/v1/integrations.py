"""Integrations / 連携センター endpoints — Phase 5-1 Wave 2-B + Wave 4-A.

Exposes Kaipoke fetch/push job management plus admin-only views over the
geocoding cache. Wave 4-A adds the actual
relay endpoints to the existing kaipoke-api (Flask + Playwright) so the
連携センター画面 can drive expand/export/diff/apply jobs end-to-end.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from itertools import zip_longest
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1 import kaipoke_assist
from app.core.config import get_settings
from app.core.deps import DbDep, require_role
from app.models.correction_sheet import CorrectionSheet, CorrectionSheetItem
from app.models.geocoding_cache import GeocodingCache
from app.models.kaipoke_job import KaipokeJob, KaipokeJobItem
from app.models.patient import Patient
from app.models.user import User
from app.schemas._pagination import Paginated
from app.schemas.integrations import (
    ActualGapMonth,
    ActualGapOverlapRead,
    ActualGapRead,
    ActualGapReapplySkippedRead,
    ActualGapsAlignRequest,
    ActualGapsAlignResult,
    ActualGapsCheckRequest,
    ActualGapsKeepPlanResult,
    ActualGapSkippedRead,
    ActualGapsRead,
    CorrectionBulkSelect,
    CorrectionItemRead,
    CorrectionItemUpdate,
    CorrectionSheetRead,
    DiffAccepted,
    EventsInboundApplyItemRead,
    EventsInboundApplyRequest,
    EventsInboundApplyResult,
    EventsInboundChange,
    EventsInboundConflictRead,
    EventsInboundPreviewRead,
    EventsInboundPreviewRequest,
    EventsInboundStartRead,
    EventsInboundStatusRead,
    EventsInboundUnmatchedRead,
    EventsOutboundDeleteRead,
    EventsOutboundItemRead,
    EventsOutboundPreviewRead,
    EventsOutboundStartRead,
    EventsOutboundStartRequest,
    EventsOutboundStatusRead,
    ExpandStatusRead,
    GeneratedCsvRead,
    GeocodingCacheRead,
    HumanAssistRead,
    HumanCheckRead,
    InactiveGroup,
    InboundApplyRequest,
    InboundApplyResult,
    InboundEligibilityRead,
    InboundItemResultRead,
    InboundSnapshotListRead,
    InboundSnapshotRead,
    IntegrationApplyRequest,
    IntegrationDiffRequest,
    IntegrationExpandRequest,
    IntegrationExportRequest,
    JobAccepted,
    JobItemPatch,
    KaipokeCredentialsRead,
    KaipokeCredentialsUpdate,
    KaipokeJobCreate,
    KaipokeJobRead,
    KaipokeLoginTestResult,
    KaipokeStatusRead,
    LeaveConflictRead,
    LiveSnapshotRead,
    ManualCsvMonthRead,
    ManualCsvRead,
    ManualCsvWarningRead,
    MasterReconcileGroup,
    MasterReconcileNotation,
    MasterReconcileQualification,
    MasterReconcileRead,
    MasterReconcileRequest,
    NgConflictRead,
    PlanActualCompareRequest,
    RakusukeAdjustedReplacedRead,
    ReconcileReportRead,
    ReplaceInboundRequest,
    ReplaceInboundResult,
    ReplaceInboundSkipRead,
    ReplaceInboundTraineeSoloRead,
    ReverseSheetResult,
    SessionHoldRead,
    SmartInboundApplyRequest,
    SmartInboundApplyResult,
    SmartInboundPreviewRead,
    SmartInboundPreviewRequest,
    SmartInboundPreviewStatusRead,
    SnapshotRestoreResultRead,
    UnsentEventRead,
    UnsentItemRead,
    UnsentSnapshotRead,
    UnsentSummaryRead,
    UnsentSummaryRequest,
    WeekScheduleRead,
    WeekScheduleRow,
)
from app.schemas.v2.feasibility import ImportFeasibilityRead
from app.services.diff.engine import service_grade
from app.services.kaipoke.csv_snapshot import count_csv_rows
from app.services.kaipoke.expand_month import (
    allowed_expand_months,
    count_users,
    counts_from_result,
    merge_followups,
    trim_expand_result,
)
from app.services.kaipoke.human_assist import (
    fill_passed,
    notify_hold_lost,
    parse_assist,
    parse_hold,
)
from app.services.kaipoke.human_check import ensure_not_blocked, parse_human_check
from app.services.kaipoke_client import (
    HUMAN_CHECK_CODE,
    KaipokeApiError,
    KaipokeBusyError,
    KaipokeClient,
    KaipokeHumanCheckError,
    get_kaipoke_client,
    human_check_reason,
)
from app.services.patient_status_sync import is_schedulable_status, status_label
from app.utils.db import try_advisory_xact_lock

logger = logging.getLogger(__name__)

# 守った片づけのタスクを終わるまで持っておく (参照が無いと途中で回収されることがある)。
_BACKGROUND_CLEANUPS: set[asyncio.Task[Any]] = set()

#: ``inactive_patient`` の印を付ける action (Phase 3 §3-5)。
#: add = 復活させてはいけない行 / delete = カイポケに残った残骸 = 削除候補。
INACTIVE_FLAGGED_ACTIONS: frozenset[str] = frozenset({"add", "delete"})

#: 予実比較ジョブがこの分数を超えて running なら残骸 (実行は ~100s)。
#: バックグラウンドはプロセスに紐づくため、再起動で決着しないまま残ることがある。
_PLAN_ACTUAL_STALE_MINUTES = 10

#: 統合プレビュー (smart-preview) のバックグラウンド実行がこの分数を超えて running
#: なら残骸。月を跨ぐ週でも export 2 本 (~100s) なので、10 分あれば必ず終わっている。
_SMART_PREVIEW_STALE_MINUTES = 10

#: async の月の展開 (12/5) は expand-status が /api/expand/result で決着させる。
#: RPA は 1 名 40 秒 × 126 名で 90 分ほどかかるので、ライブモニターはこの分数まで閉じない。
_EXPAND_ASYNC_HOLD_MINUTES = 180
#: RPA が no_result / 別の job_id を返したとき、起動からこの分数を過ぎたら「結果が分からない」で閉じる。
_EXPAND_RESULT_LOST_MINUTES = 2

router = APIRouter()


async def _commit_or_409(db) -> None:
    """Commit and translate IntegrityError into 409/422 (W1-C pattern)."""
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


# --- Kaipoke jobs ----------------------------------------------------------


@router.get(
    "/kaipoke/jobs",
    response_model=Paginated[KaipokeJobRead],
    summary="List Kaipoke jobs",
)
async def list_kaipoke_jobs(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[date | None, Query(description="Filter by week_start")] = None,
    job_status: Annotated[str | None, Query(alias="status")] = None,
    job_type: Annotated[str | None, Query(alias="type")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Paginated[KaipokeJobRead]:
    conditions = []
    if week_start is not None:
        conditions.append(KaipokeJob.week_start == week_start)
    if job_status is not None:
        conditions.append(KaipokeJob.status == job_status)
    if job_type is not None:
        conditions.append(KaipokeJob.job_type == job_type)

    base = select(KaipokeJob)
    count_stmt = select(func.count()).select_from(KaipokeJob)
    if conditions:
        base = base.where(and_(*conditions))
        count_stmt = count_stmt.where(and_(*conditions))

    stmt = (
        base.options(selectinload(KaipokeJob.items))
        .order_by(KaipokeJob.created_at.desc())
        .limit(limit)
        .offset(offset)
    )

    rows = (await db.scalars(stmt)).all()
    total = (await db.scalar(count_stmt)) or 0
    return Paginated[KaipokeJobRead](
        items=[_labeled_job_read(j) for j in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/kaipoke/jobs/{job_id}",
    response_model=KaipokeJobRead,
    summary="Get Kaipoke job detail (with items)",
)
async def get_kaipoke_job(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeJobRead:
    job = await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job_id).options(selectinload(KaipokeJob.items))
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return _labeled_job_read(job)


@router.post(
    "/kaipoke/jobs",
    response_model=KaipokeJobRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new Kaipoke job (admin)",
)
async def create_kaipoke_job(
    payload: KaipokeJobCreate,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeJobRead:
    job = KaipokeJob(
        job_type=payload.job_type,
        week_start=payload.week_start,
        params=payload.params,
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    await _commit_or_409(db)

    refreshed = await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job.id).options(selectinload(KaipokeJob.items))
    )
    assert refreshed is not None
    return KaipokeJobRead.model_validate(refreshed, from_attributes=True)


@router.post(
    "/kaipoke/jobs/{job_id}/cancel",
    response_model=KaipokeJobRead,
    summary="Cancel a pending/running Kaipoke job (admin)",
)
async def cancel_kaipoke_job(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeJobRead:
    # Atomic state-transition: only flip pending/running -> cancelled and rely
    # on rowcount to decide between 404 (no row at all) and 409 (already in a
    # terminal state). This avoids the SELECT-then-UPDATE race with the
    # background worker that promotes running -> completed.
    now = datetime.now(UTC)
    stmt = (
        update(KaipokeJob)
        .where(
            KaipokeJob.id == job_id,
            KaipokeJob.status.in_(("pending", "running")),
        )
        .values(
            status="cancelled",
            completed_at=func.coalesce(KaipokeJob.completed_at, now),
        )
        .execution_options(synchronize_session=False)
    )
    result = await db.execute(stmt)
    if result.rowcount == 0:
        # Distinguish 404 from 409: was the row missing or simply terminal?
        existing = await db.scalar(select(KaipokeJob.status).where(KaipokeJob.id == job_id))
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel job in status '{existing}'",
        )

    await _commit_or_409(db)

    refreshed = await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job_id).options(selectinload(KaipokeJob.items))
    )
    assert refreshed is not None
    return KaipokeJobRead.model_validate(refreshed, from_attributes=True)


# --- Geocoding cache (admin only) -----------------------------------------


@router.get(
    "/geocoding/cache",
    response_model=Paginated[GeocodingCacheRead],
    summary="List geocoding cache entries (admin)",
)
async def list_geocoding_cache(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    q: Annotated[str | None, Query(description="Substring filter on address")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Paginated[GeocodingCacheRead]:
    base = select(GeocodingCache)
    count_stmt = select(func.count()).select_from(GeocodingCache)
    if q:
        base = base.where(GeocodingCache.address.ilike(f"%{q}%"))
        count_stmt = count_stmt.where(GeocodingCache.address.ilike(f"%{q}%"))

    stmt = base.order_by(GeocodingCache.looked_up_at.desc()).limit(limit).offset(offset)
    rows = (await db.scalars(stmt)).all()
    total = (await db.scalar(count_stmt)) or 0
    return Paginated[GeocodingCacheRead](
        items=[GeocodingCacheRead.model_validate(r, from_attributes=True) for r in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )


# --- Wave 4-A: kaipoke relay -----------------------------------------------


def _kaipoke_dep() -> KaipokeClient:
    """FastAPI dependency wrapper around `get_kaipoke_client()`.

    Pulled out so that tests can override via `app.dependency_overrides`.
    """
    return get_kaipoke_client()


async def _kaipoke_ready_dep(
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> KaipokeClient:
    """カイポケへ行く操作を始める口用: 確認画面で止まっている間は 503 で断る。"""
    await ensure_not_blocked(kaipoke)
    return kaipoke


async def _kaipoke_credentials(db) -> dict[str, str] | None:
    """アプリ内設定のカイポケ認証情報 (C-1)。未設定は None (RPA は env フォールバック)。"""
    from app.services.kaipoke.credentials import get_credentials_payload

    return await get_credentials_payload(db)


def _attach_credentials(body: dict[str, Any], creds: dict[str, str] | None) -> None:
    """RPA への HTTP body にのみ認証情報を同梱する。

    **KaipokeJob.params には絶対に入れない** (DB に平文が残るため)。
    audit ミドルウェアは password キーを redact 済み。
    """
    if creds:
        body["credentials"] = creds


def _month_to_week_start(month: str) -> date:
    """Map "YYYY-MM" -> first day of that month (used as KaipokeJob.week_start)."""
    return date.fromisoformat(f"{month}-01")


async def _persist_job_after_kaipoke_call(
    db,
    *,
    job: KaipokeJob,
    kaipoke_response: dict[str, Any],
    started_at: datetime | None = None,
) -> None:
    """Mark a job as running and store the upstream jobId/payload."""
    job.status = "running"
    job.started_at = started_at or datetime.now(UTC)
    summary = dict(job.result_summary or {})
    upstream_id = (
        kaipoke_response.get("jobId")
        or kaipoke_response.get("job_id")
        or kaipoke_response.get("id")
    )
    if upstream_id:
        summary["kaipoke_job_id"] = str(upstream_id)
    summary["kaipoke_response"] = kaipoke_response
    job.result_summary = summary
    await _commit_or_409(db)


@router.get(
    "/status",
    response_model=KaipokeStatusRead,
    summary="Get live kaipoke status + last DB job (admin)",
)
async def get_integration_status(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> KaipokeStatusRead:
    raw: dict[str, Any] = {}
    reachable = True
    err: str | None = None
    try:
        raw = await kaipoke.status()
    except KaipokeApiError as exc:
        reachable = False
        err = str(exc)

    last = await db.scalar(
        select(KaipokeJob)
        .where(KaipokeJob.status == "running")
        .options(selectinload(KaipokeJob.items))
        .order_by(KaipokeJob.started_at.desc().nullslast())
        .limit(1)
    )
    if last is None:
        last = await db.scalar(
            select(KaipokeJob)
            .options(selectinload(KaipokeJob.items))
            .order_by(KaipokeJob.created_at.desc())
            .limit(1)
        )

    last_sync_at = None
    raw_last = raw.get("lastSyncAt") or raw.get("last_sync_at")
    if isinstance(raw_last, str):
        try:
            last_sync_at = datetime.fromisoformat(raw_last.replace("Z", "+00:00"))
        except ValueError:
            last_sync_at = None
    login_remain = raw.get("loginRemainSec") or raw.get("login_remain_sec")

    return KaipokeStatusRead(
        kaipoke=raw,
        login_remain_sec=int(login_remain) if isinstance(login_remain, (int, float)) else None,
        last_sync_at=last_sync_at,
        running_job=KaipokeJobRead.model_validate(last, from_attributes=True) if last else None,
        reachable=reachable,
        error=err,
    )


_ACTIVE_JOB_STATUSES = ("pending", "running")


async def _settle_stale_jobs(
    db: AsyncSession, *, op: str, minutes: int, error: str
) -> list[KaipokeJob]:
    """``op`` の実行中ジョブのうち ``minutes`` 分を超えたものを failed に倒し、残りを返す。

    バックグラウンド実行はプロセスに紐づく — デプロイや再起動で消えるとジョブが
    running のまま残り、**以後ずっと 409 で起動できなくなる**。残骸を倒したら
    その場でコミットする (後で 409 を返しても掃除が失われないように)。
    戻り値 = まだ生きている (= 二重起動として弾くべき) ジョブ。
    params は JSONB のため DB 側で絞らず Python で判定する (SQLite テストとも共通)。
    """
    active = (
        await db.scalars(
            select(KaipokeJob)
            .where(KaipokeJob.status.in_(_ACTIVE_JOB_STATUSES))
            .order_by(KaipokeJob.created_at.desc())
            .limit(20)
        )
    ).all()
    now = datetime.now(UTC)
    cutoff = now - timedelta(minutes=minutes)
    alive: list[KaipokeJob] = []
    settled = False
    for job_row in active:
        if (job_row.params or {}).get("op") != op:
            continue
        started = job_row.started_at or job_row.created_at
        if started is not None and started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        if started is not None and started < cutoff:
            job_row.status = "failed"
            job_row.completed_at = now
            job_row.result_summary = {**(job_row.result_summary or {}), "error": error}
            settled = True
        else:
            alive.append(job_row)
    if settled:
        await _commit_or_409(db)
    return alive


async def _raise_if_source_job_running(db: AsyncSession) -> None:
    """段階 0 の取り直し・休みの送信 (``SOURCE_OPS``) が動いていれば 409。

    それらは 1 本と 1 本の合間に RPA が空いて見えるため、RPA の状態だけでは
    割り込みを止められない。残骸 (``updated_at`` が 30 分以上前) は数えない
    (段階 0 の ``active_rpa_jobs`` と同じ扱い・書き換えない)。
    """
    from app.services.kaipoke.sources import SOURCE_OPS, active_rpa_jobs

    running = [
        job for job in await active_rpa_jobs(db) if (job.params or {}).get("op") in SOURCE_OPS
    ]
    if running:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "カイポケの材料の取り直し・休みの送信が動いています。"
                "終わってからもう一度お試しください"
            ),
        )


async def _notify_apply_result(db, job: KaipokeJob) -> None:
    """apply(本番反映)が失敗/スキップを含んで決着したら管理者へ通知を残す。

    非同期の apply は完了時に実行者が別画面にいる可能性が高い。トースト(揮発)では
    見逃すため、既存の通知基盤(ベル+未読バッジ)に恒久的な通知を1件作る。
    reference_id=job.id で冪等 (reconcile が複数回走っても1件)。成功のみの時は作らない。
    """
    from app.services.checkin.notify import _active_admin_manager_users, _create_idempotent
    from app.services.kaipoke.sync_report_items import classify_apply_detail

    result = (job.result_summary or {}).get("result") or {}
    details = result.get("details")
    if isinstance(details, list) and details:
        # 行ごとに数える: status=error は「結果不明（要目視）」で失敗と分ける
        # (失敗と書くと送り直されて二重の行ができる)。止めて送っていない行は失敗。
        outcomes = [classify_apply_detail(d)[0] for d in details if isinstance(d, dict)]
        failed = outcomes.count("failed")
        unknown = outcomes.count("unknown")
        skipped = outcomes.count("skipped")
    else:
        # 明細が無いとき: RPA の failed は書けたか分からない行 (unknown) も含むので引いて分ける
        # (画面の countsFromResult と同じ)。
        unknown = int(result.get("unknown") or 0)
        failed = max(0, int(result.get("failed") or 0) - unknown)
        skipped = int(result.get("skipped") or 0)
    is_failed = job.status == "failed"
    if not (is_failed or failed > 0 or unknown > 0 or skipped > 0):
        return  # 全件成功 → 通知不要 (要対応がある時だけ通知する)

    month = (job.params or {}).get("month") or ""
    if is_failed:
        title = "カイポケ反映が失敗しました"
        body = f"{month} の反映がエラーで終了しました。カイポケ連携画面で確認してください。"
        summary = job.result_summary or {}
        if summary.get("error_code") == HUMAN_CHECK_CODE:
            body += f"\n理由: {summary.get('error')}"
    else:
        parts = []
        if failed > 0:
            parts.append(f"失敗{failed}件")
        if unknown > 0:
            parts.append(f"結果不明{unknown}件（要目視）")
        if skipped > 0:
            parts.append(f"スキップ{skipped}件")
        title = f"カイポケ反映に要確認（{'・'.join(parts)}）"
        body = (
            f"{month} の反映は完了しましたが {('・'.join(parts))} があります。"
            "未登録のまま放置しないよう、カイポケ連携画面で内訳を確認してください。"
        )
        if unknown > 0:
            body += "結果不明の行は、カイポケの画面で書けているか確かめてから扱ってください。"

    users = await _active_admin_manager_users(db)
    await _create_idempotent(
        db,
        users=users,
        type_="kaipoke_apply_result",
        reference_type="kaipoke_apply",
        reference_id=job.id,
        title=title,
        body=body,
    )


async def _reconcile_latest_job(
    db,
    *,
    kaipoke_idle: bool,
    result_payload: dict[str, Any] | None,
    job_id: UUID | None = None,
) -> KaipokeJob | None:
    """Close the newest still-open job once kaipoke reports idle.

    kaipoke-api is single-slot and has no per-job callback, so the DB job stays
    `running` until a poll observes the worker gone idle. This lazily settles it
    to completed/failed using the worker's last result summary. Idempotent: only
    pending/running rows are touched, and a no-op returns the row unchanged.

    ``job_id`` を渡すと、いちばん新しいジョブではなく、そのジョブを決着させる
    (月をまとめて送る見張りが、自分が送った週のジョブを閉じるため・§15)。
    """
    stmt = select(KaipokeJob).options(selectinload(KaipokeJob.items))
    if job_id is not None:
        stmt = stmt.where(KaipokeJob.id == job_id)
    else:
        stmt = stmt.order_by(KaipokeJob.created_at.desc()).limit(1)
    job = await db.scalar(stmt)
    if job is None or job.status not in _ACTIVE_JOB_STATUSES:
        return job
    if not kaipoke_idle:
        return job

    # 週空間C1修正 (2026-08-21): events-preview / events-outbound は自前の
    # status エンドポイントが RPA の個別 result ストア (individual_tasks_result) から
    # 決着させる**自己完結型**。ここに来る汎用 result には結果が載らないため、
    # 先取りクローズすると「result_unknown の completed」になり status 側が
    # プランを構築できない (突合パネルの live 2秒ポーリングで顕在化した 409)。
    # → 新しいうちは閉じずに任せる。放置残骸 (ブラウザ閉鎖等・FEのポーリング上限
    # 8分を大きく超えた 30 分超) は従来どおりここで閉じる。
    # ⚠ op 名は **params に実際に書かれる値** (= "events-outbound") で照合する。
    # 2026-09-03 まで "events-outbound-apply" (エンドポイントのパス名) と書かれて
    # おり除外が効かず、イベント送信が result_unknown の completed で先取りクローズ
    # されて結果を失っていた (設計書 §2 の「併せて直す既知の穴」)。
    # plan-actual-compare も同種: 決着させるのはバックグラウンドタスク自身であり、
    # ここで先取りクローズすると result_unknown の completed になって集計が消える。
    # export 2 本の合間は RPA が一瞬 idle に見えるので、この除外が無いと実際に起きる。
    _op = (job.params or {}).get("op")
    # smart-preview (統合プレビュー) も 2026-10-01 からバックグラウンドで決着させる。
    # 月を跨ぐ週は export 2 本の合間に RPA が idle に見えるので、同じく除外する。
    # こちらは自前の残骸判定 (_SMART_PREVIEW_STALE_MINUTES = 10 分) に揃える。
    # acceptance-refresh / leave-compare (kaipoke/sources.py の取り直し) と leave-outbound
    # (休みの送信) も 1 本と 1 本の合間に RPA が idle に見えるので除外する。待ちと再試行で
    # 30 分を超えうるので 120 分まで閉じない (共通の土台 §0-3)。
    _long_ops = ("acceptance-refresh", "leave-compare", "leave-outbound")
    # 月の実績 (monthly_actual) の取り直し・実績の書き換えも自前のジョブが決着させる。
    # 書き換えは 1 件 20〜30 秒 × 数百件で 2 時間を超えうるので 360 分まで閉じない。
    # 取り直し (export 1 本と判定) は取り直し系と同じ 120 分。
    _monthly_ops = ("monthly-actual-refresh", "monthly-actual-apply")
    # async の月の展開 (12/5) は expand-status が /api/expand/result で決着させる。
    # 古い RPA の展開 (params.async なし) は今までどおりここで閉じる。
    _async_expand = _op == "expand" and bool((job.params or {}).get("async"))
    if _async_expand or _op in (
        "events-preview",
        "events-outbound",
        "plan-actual-compare",
        "smart-preview",
        *_long_ops,
        *_monthly_ops,
    ):
        _created = job.created_at
        if _created is not None and _created.tzinfo is None:
            _created = _created.replace(tzinfo=UTC)
        if _async_expand:
            _hold = _EXPAND_ASYNC_HOLD_MINUTES
        elif _op == "smart-preview":
            _hold = _SMART_PREVIEW_STALE_MINUTES
        elif _op == "monthly-actual-apply":
            _hold = 360
        elif _op in _long_ops or _op in _monthly_ops:
            _hold = 120
        else:
            _hold = 30
        if _created is not None and datetime.now(UTC) - _created < timedelta(minutes=_hold):
            return job

    payload = result_payload or {}
    if _async_expand:
        # 展開の結果は /api/expand/result にしか無い。ここに来る apply / export の結果は
        # 別の処理のものなので取り込まず、「結果が分からない」で閉じる (12/5 レビュー)。
        payload = {}
    _human_check = human_check_reason(payload)
    if payload.get("status") == "error" or payload.get("error") or _human_check:
        job.status = "failed"
        job.result_summary = {
            **(job.result_summary or {}),
            "error": payload.get("error") or _human_check,
        }
        if _human_check:
            job.result_summary = {**job.result_summary, "error_code": HUMAN_CHECK_CODE}
            # 途中まで書けた行の結果を捨てない (捨てると、送れた行まで結果不明になる)。
            _partial = payload.get("result")
            if isinstance(_partial, dict) and isinstance(_partial.get("details"), list):
                job.result_summary["result"] = {
                    k: v for k, v in _partial.items() if k != "csv_content"
                }
    elif not payload:
        # Worker idle but no result surfaced (result lost from the ring buffer,
        # or the op — e.g. expand — has no /result endpoint). Mark completed but
        # flag it so the UI/audit can tell "confirmed done" from "assumed done".
        job.status = "completed"
        job.result_summary = {**(job.result_summary or {}), "result_unknown": True}
    else:
        job.status = "completed"
        result = payload.get("result")
        if isinstance(result, dict):
            trimmed = {k: v for k, v in result.items() if k != "csv_content"}
            job.result_summary = {**(job.result_summary or {}), "result": trimmed}
    job.completed_at = datetime.now(UTC)

    # apply(実書込)ジョブが決着したら CorrectionSheet の状態も同期させる:
    # applying → completed で applied / failed で failed。早計な applied を避け、
    # 実際にカイポケ処理が終わってから確定する。
    params = job.params or {}
    if params.get("op") == "apply" and not params.get("dry_run"):
        if params.get("sheet_id"):
            sheet = await db.scalar(
                select(CorrectionSheet).where(
                    CorrectionSheet.id == _safe_uuid(params.get("sheet_id"))
                )
            )
            if sheet is not None and sheet.status == "applying":
                sheet.status = "applied" if job.status == "completed" else "failed"
                # 確認画面で途中で止まったときも、送れた行があるかもしれないので同じく捨てる。
                if sheet.status == "applied" or _human_check:
                    # 送信が通った = 保存CSV(送信前の姿)はもうカイポケと一致しない。
                    # 残すと「送ったばかりの変更」が再び未送信に見えるので捨て、
                    # 「🔄突合で取り直してください」へフェイルクローズする。
                    from app.services.kaipoke.csv_snapshot import drop_snapshots

                    await drop_snapshots(db, month=sheet.target_month, week_start=sheet.week_start)
        # 連携結果レポートの明細を確定させる (設計 §2): 送信時に pending で書いた
        # 行を RPA の details[] と (日, 利用者, action) で突き合わせて成否を入れる。
        # details が無い実行 (旧 RPA・result_unknown) でも **必ず呼ぶ** — 全 pending
        # 行が outcome='unknown'「RPA から結果が返らなかった（要目視）」に倒れる。
        # 決着したジョブに pending 行を残すと「実行中」と見分けが付かない。
        from app.services.kaipoke.sync_report_items import finalize_apply_items

        _details = ((job.result_summary or {}).get("result") or {}).get("details")
        await finalize_apply_items(db, job, _details if isinstance(_details, list) else [])
    elif params.get("op") == "events-outbound":
        # 30 分超で放置されたイベント送信を先取りクローズした場合、status ポーリングは
        # もう来ない。pending のまま残る明細を「結果不明（要目視）」に倒しておく。
        from app.services.kaipoke.sync_report_items import finalize_event_items

        _results = (job.result_summary or {}).get("results")
        await finalize_event_items(db, job, _results if isinstance(_results, list) else [])

    if params.get("op") == "apply" and not params.get("dry_run"):
        # 失敗/スキップがあれば実行管理者(admin/manager)へ通知を残す。反映後の
        # 失敗/スキップを見逃して放置しないための恒久的な気づき (トーストと違い消えない)。
        await _notify_apply_result(db, job)

    await _commit_or_409(db)

    # commit() expires the instance; re-select with items eagerly loaded so the
    # caller can model_validate() without triggering a lazy load outside the
    # async greenlet (would raise MissingGreenlet during serialization).
    return await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job.id).options(selectinload(KaipokeJob.items))
    )


def _apply_counts(src: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    """RPA の進み具合・結果の件数 → (成功, 失敗, スキップ, 結果不明)。

    RPA の failed は「書けたか分からない」(status=error) の行も含む。新しい RPA は
    その数を unknown で別に返すので、失敗から引いて分ける。unknown が無い古い RPA は
    今までどおり (結果不明は None)。
    """
    failed, unknown = src.get("failed"), src.get("unknown")
    if isinstance(unknown, int) and isinstance(failed, int):
        failed = max(0, failed - unknown)
    elif not isinstance(unknown, int):
        unknown = None
    return src.get("success"), failed, src.get("skipped"), unknown


def _labeled_job_read(job: KaipokeJob) -> KaipokeJobRead:
    """ジョブを返す形。details の各行に outcome と日本語の理由 (reason_label) を足す
    (画面が結果不明を失敗と分け、理由を日本語で出すため。DB は変えない)。
    直近のジョブ (/live) と、記録の一覧・［詳しく］(jobs) が同じ形で返す。"""
    from app.services.kaipoke.sync_report_items import label_apply_details

    read = KaipokeJobRead.model_validate(job, from_attributes=True)
    return read.model_copy(update={"result_summary": label_apply_details(read.result_summary)})


def _latest_job_read(job: KaipokeJob | None) -> KaipokeJobRead | None:
    """直近のジョブ (/live の latestJob)。無ければ None。"""
    return _labeled_job_read(job) if job is not None else None


@router.get(
    "/live",
    response_model=LiveSnapshotRead,
    summary="Live single-slot worker snapshot for the monitor UI (admin)",
)
async def get_live_snapshot(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
    tail: Annotated[int, Query(ge=1, le=1000)] = 60,
) -> LiveSnapshotRead:
    settings = get_settings()

    try:
        raw = await kaipoke.status()
    except KaipokeApiError as exc:
        return LiveSnapshotRead(reachable=False, error=str(exc), monitor_url=None)

    task = raw.get("current_task") or {}
    command = task.get("command")
    running = bool(task.get("running"))
    human_check = parse_human_check(raw)
    assist = parse_assist(raw)
    hold = parse_hold(raw)

    phase = processed = total = current_name = None
    success = failed = skipped = unknown = None
    result_payload: dict[str, Any] | None = None

    # Pull richer progress/result for the op-specific poll endpoints.
    try:
        if command == "apply" or (not running):
            ap = await kaipoke.apply_result()
            if ap.get("status") == "running":
                prog = ap.get("progress") or {}
                phase = prog.get("phase")
                processed = prog.get("processed")
                total = prog.get("total")
                current_name = prog.get("current_name")
                success, failed, skipped, unknown = _apply_counts(prog)
            elif ap.get("status") in {"completed", "error"}:
                result_payload = ap
                res = ap.get("result") or {}
                success, failed, skipped, unknown = _apply_counts(res)
        if command == "export" or (result_payload is None and not running):
            ep = await kaipoke.export_result()
            if ep.get("status") in {"completed", "error"} and result_payload is None:
                result_payload = ep
    except KaipokeApiError:
        pass

    log_lines: list[str] = []
    try:
        log_resp = await kaipoke.logs(tail=tail)
        raw_lines = log_resp.get("lines")
        if isinstance(raw_lines, list):
            log_lines = [str(x) for x in raw_lines]
    except KaipokeApiError:
        pass

    # async の月の展開は /api/expand/result で決着させる (画面を開いていない月でも)。
    await _settle_async_expand_jobs(db, kaipoke)
    latest = await _reconcile_latest_job(
        db, kaipoke_idle=not running, result_payload=result_payload
    )

    return LiveSnapshotRead(
        reachable=True,
        running=running,
        command=command,
        phase=phase,
        processed=processed,
        total=total,
        current_name=current_name,
        success=success,
        failed=failed,
        skipped=skipped,
        unknown=unknown,
        logs=log_lines,
        monitor_url=settings.kaipoke_novnc_url,
        latest_job=_latest_job_read(latest),
        human_check=HumanCheckRead(
            blocked=human_check.blocked, since=human_check.since, lost=human_check.lost
        ),
        human_assist=HumanAssistRead(enabled=assist.enabled, active=assist.active),
        session_hold=SessionHoldRead(held=hold.held, since=hold.since),
        error=None,
    )


@router.post(
    "/human-check/clear",
    response_model=HumanCheckRead,
    summary="カイポケの確認画面による停止を解く (admin・ログインはしない)",
)
async def clear_human_check(
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> HumanCheckRead:
    """RPA の停止を解くだけ。カイポケから回答をもらった後に、管理者が画面から押す。"""
    try:
        await kaipoke.clear_human_check()
    except KaipokeApiError as exc:
        code = status.HTTP_502_BAD_GATEWAY
        if exc.status_code == 409 and isinstance(exc.body, dict) and "human_check" in exc.body:
            # 保っているログインが無い間は、解いてもつながらない (確認を通してつなぐと解ける)。
            code = status.HTTP_409_CONFLICT
            detail = (
                "カイポケにつながっていないため、停止だけを解くことはできません。"
                "［確認を通してつなぐ］からつないでください"
            )
        elif exc.status_code == 409:
            code = status.HTTP_409_CONFLICT
            detail = (
                "カイポケ連携の処理がまだ動いているため、停止を解けませんでした。"
                "終わってからもう一度押してください"
            )
        elif exc.status_code == 404:
            detail = "今のカイポケ連携のプログラムには、停止を解く機能がありません"
        elif isinstance(exc.body, dict) and exc.body.get("connect"):
            detail = (
                "カイポケ連携のプログラムにつながらず、停止を解けませんでした。"
                "少し待ってからもう一度押してください"
            )
        elif isinstance(exc.body, dict) and exc.body.get("error") in ("network", "timeout"):
            detail = (
                "カイポケ連携のプログラムから返事がなく、停止を解けたか分かりません。"
                "少し待って、この画面の表示を確かめてください"
            )
        else:
            detail = (
                "カイポケ連携のプログラムで停止を解けませんでした（まだ止まっています）。"
                "もう一度押しても解けないときは、開発の担当に知らせてください"
            )
        raise HTTPException(status_code=code, detail=detail) from exc
    return HumanCheckRead()


# 確認を通してつなぐ (案 B・管理者だけ・画面からだけ)。
router.include_router(kaipoke_assist.router, prefix="/human-check/assist")


@router.get(
    "/monitor-url",
    response_model=dict,
    summary="noVNC live monitor URL (admin)",
)
async def get_monitor_url(
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict[str, str]:
    return {"url": get_settings().kaipoke_novnc_url}


@router.post(
    "/reconcile-jobs",
    response_model=dict,
    summary="実行中ジョブの決着を確定し失敗/スキップを通知 (定期 cron 用・admin)",
)
async def reconcile_jobs(
    db: DbDep,
    _admin: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> dict[str, Any]:
    """kaipoke が idle なら未決着ジョブを completed/failed へ確定し、apply の
    失敗/スキップを管理者へ通知する (VPS cron 用)。

    連携画面を開いていなくても通知が確実に作られるよう、/live ポーリングに
    依存しない経路として cron から数分毎に叩く。冪等 (何度呼んでも二重通知しない)。
    """
    try:
        raw = await kaipoke.status()
    except KaipokeApiError as exc:
        return {"reachable": False, "settled": False, "error": str(exc)}

    # 「通った」の記録が抜けていたら補い、切れて止まっていたら管理者のベルへ 1 回だけ。
    await fill_passed(db, raw)
    await notify_hold_lost(db, raw)

    task = raw.get("current_task") or {}
    running = bool(task.get("running"))
    result_payload: dict[str, Any] | None = None
    if not running:
        try:
            ap = await kaipoke.apply_result()
            if ap.get("status") in {"completed", "error"}:
                result_payload = ap
            else:
                ep = await kaipoke.export_result()
                if ep.get("status") in {"completed", "error"}:
                    result_payload = ep
        except KaipokeApiError:
            pass

    await _settle_async_expand_jobs(db, kaipoke)
    job = await _reconcile_latest_job(db, kaipoke_idle=not running, result_payload=result_payload)
    settled = job is not None and job.status not in _ACTIVE_JOB_STATUSES
    return {"reachable": True, "running": running, "settled": settled}


@router.get(
    "/reconcile-report",
    response_model=ReconcileReportRead,
    responses={200: {"content": {"text/html": {}}}},
    summary="らく助×カイポケ 週突合レポート (印刷用 HTML 同梱・read-only・admin)",
)
async def get_reconcile_report(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[date, Query(alias="weekStart")],
    days: Annotated[int, Query(ge=1, le=7)] = 7,
    fmt: Annotated[Literal["json", "html"], Query(alias="format")] = "json",
    include_html: Annotated[bool, Query()] = True,
):
    """差分確認/突き合わせ用の見やすい HTML (PO 要望 2026-09-01)。

    カイポケ側は保存済み最新スナップショット (RPA は回さない・鮮度は応答に明示)。
    らく助側は送信 CSV と同一ロジック (`csv_builder`)。DB 書込なし。
    """
    from app.services.kaipoke.reconcile_report_html import (
        build_reconcile_report,
        render_reconcile_html,
    )

    report = await build_reconcile_report(db, week_start=week_start, days=days)
    html_text = render_reconcile_html(report)
    if fmt == "html":
        return HTMLResponse(html_text)
    payload = {
        "week_start": report.week_start,
        "week_end": report.week_end,
        "generated_at": report.generated_at,
        "total": len(report.pairs),
        "counts": report.counts,
        "snapshots": [
            {
                "month": s.month,
                "fetched_at": s.fetched_at,
                "row_count": s.row_count,
                "source_op": s.source_op,
            }
            for s in report.snapshots
        ],
        "html": html_text if include_html else None,
    }
    return ReconcileReportRead.model_validate(payload)


async def _plan_actual_snapshots(db, *, month: str):
    """レポートに使う (予定, 実績) スナップショットを選ぶ。

    1. その月の **完了した予実比較ジョブのうち最新** が記録した snapshot_id を引く。
       ジョブが「この 2 本を突き合わせた」と言っている組が一番信用できる。
    2. 行が消えている / ジョブが無いなら、**月まるごと** (``week_start IS NULL``)
       の最新へ退避する。週限定CSV を掴まないことがここでの肝。
    """
    from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
    from app.services.kaipoke.csv_snapshot import get_latest
    from app.services.kaipoke.plan_actual_job import OP

    recorded: dict[str, UUID] = {}
    jobs = (
        await db.scalars(
            select(KaipokeJob)
            .where(KaipokeJob.status == "completed", KaipokeJob.job_type == "fetch")
            .order_by(KaipokeJob.created_at.desc())
            .limit(50)
        )
    ).all()
    for job in jobs:
        params = job.params or {}
        if params.get("op") != OP or params.get("month") != month:
            continue
        summary = job.result_summary or {}
        for key, division in (("plan_snapshot_id", "plan"), ("actual_snapshot_id", "actual")):
            snapshot_id = _safe_uuid(summary.get(key))
            if snapshot_id is not None:
                recorded[division] = snapshot_id
        break  # 最新の 1 件だけを見る

    picked: dict[str, Any] = {}
    for division in ("plan", "actual"):
        snapshot = None
        if division in recorded:
            snapshot = await db.scalar(
                select(KaipokeCsvSnapshot).where(KaipokeCsvSnapshot.id == recorded[division])
            )
        if snapshot is None:
            snapshot = await get_latest(db, month=month, division=division, month_only=True)
        picked[division] = snapshot
    return picked["plan"], picked["actual"]


@router.get(
    "/plan-actual-report",
    responses={200: {"content": {"text/html": {}, "application/json": {}}}},
    summary="カイポケ 予定×実績 月次突合レポート (印刷用 HTML 同梱・read-only・admin)",
)
async def get_plan_actual_report(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$")],
    fmt: Annotated[Literal["json", "html"], Query(alias="format")] = "json",
):
    """保存済みの 予定CSV / 実績CSV スナップショット 2 本から突合レポートを組む。

    RPA は呼ばない・DB にも書かない (取得は POST /plan-actual-compare の責務)。
    どちらかのスナップショットが無ければ、足りない区分を名指しして 404。
    事業所のスコープは reconcile-report と同じ (拠点を問わず最新・単一事業所運用)。

    使うスナップショットは **その月の予実比較ジョブが実際に保存した 2 本** を最優先
    (``result_summary`` の id で直接引く)。取れなければ「月まるごと」の最新へ退避する。
    素の「最新」だけに頼ると、あとから置換取り込み等が保存した **週限定CSV**
    (対象週の行しか持たない) を掴んで、月の大半が抜けたレポートが出てしまう。
    """
    from dataclasses import asdict

    from app.models.office import Office
    from app.services.kaipoke.plan_actual_compare import (
        build_plan_actual_report,
        render_plan_actual_html,
    )

    plan, actual = await _plan_actual_snapshots(db, month=month)
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{month} の予定CSVが取得されていません。先に「予実比較の取得」を実行してください。",
        )
    if actual is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{month} の実績CSVが取得されていません。先に「予実比較の取得」を実行してください。",
        )

    office_name = ""
    if plan.office_id is not None:
        office = await db.scalar(select(Office).where(Office.id == plan.office_id))
        if office is not None:
            office_name = office.kaipoke_name or office.name

    report = build_plan_actual_report(
        month=month,
        plan_csv_text=plan.csv_text,
        actual_csv_text=actual.csv_text,
        plan_fetched_at=plan.fetched_at,
        actual_fetched_at=actual.fetched_at,
        office_name=office_name,
    )
    if fmt == "html":
        return HTMLResponse(render_plan_actual_html(report))
    return asdict(report)


@router.get(
    "/generated-csv",
    response_model=GeneratedCsvRead,
    summary="CareFlow visits から生成したカイポケ18列CSV (admin)",
)
async def get_generated_csv(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$")],
    office_id: Annotated[UUID | None, Query()] = None,
) -> GeneratedCsvRead:
    """対象月の確定 visits を18列CSV へ生成して返す (差分適用の最適化CSV側)。

    read-only (DB 書込なし)。utf-8-sig で返し UI プレビュー/DL に使う (実 apply 時の
    kaipoke 転記は別途 cp932)。将来のローカル差分の入力にもなる。
    """
    from app.services.kaipoke.csv_builder import BuildOptions, build_month_csv

    year, mon = int(month[:4]), int(month[5:7])
    opts = BuildOptions(year=year, month=mon, office_id=office_id)
    data = await build_month_csv(db, opts, encoding="utf-8-sig")
    text = data.decode("utf-8-sig")
    # 行数 = ヘッダー除く (空末尾行を除去)。
    row_count = max(0, len([ln for ln in text.splitlines() if ln.strip()]) - 1)
    return GeneratedCsvRead(month=month, row_count=row_count, csv_content=text)


@router.get(
    "/week-schedule",
    response_model=WeekScheduleRead,
    summary="対象週の CareFlow スケジュール (週ビュー表示用・admin)",
)
async def get_week_schedule(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[str, Query(pattern=r"^\d{4}-\d{2}-\d{2}$", alias="weekStart")],
    week_end: Annotated[str, Query(pattern=r"^\d{4}-\d{2}-\d{2}$", alias="weekEnd")],
    office_id: Annotated[UUID | None, Query(alias="officeId")] = None,
) -> WeekScheduleRead:
    """対象週の確定 visits を週ビュー用の構造化データで返す (read-only)。

    現場が見慣れたコース別表示 (行=コース × 列=曜日) のため、visit.course_id →
    courses.code (A/B/..) と office 名を join して各行に付与する。
    """
    from app.models.course import Course
    from app.models.office import Office
    from app.models.staff import Staff
    from app.models.visit import Visit
    from app.models.visit_staff_assignment import VisitStaffAssignment

    ws = date.fromisoformat(week_start)
    we = date.fromisoformat(week_end)

    stmt = (
        select(Visit)
        .where(
            Visit.deleted_at.is_(None),
            Visit.visit_date >= ws,
            Visit.visit_date <= we,
            Visit.status != "cancelled",
        )
        .options(selectinload(Visit.patient))
        .order_by(Visit.visit_date, Visit.start_time)
    )
    visits = list((await db.scalars(stmt)).all())

    visit_ids = [v.id for v in visits]

    # 担当スタッフの正典は visit_staff_assignments + courses.assigned_staff_id。
    # visits.primary_staff_id は「レガシー互換」欄で、自動割当の一部経路や一斉未割当で
    # 未同期のことがある (実データ W28 は primary_staff_id がほぼ NULL・割当は
    # visit_staff_assignments 側に存在)。本体スケジュール画面と同じソースで解決し、
    # primary_staff_id は最後のフォールバックにする。
    assignments_by_visit: dict = {}
    if visit_ids:
        for vsa in (
            await db.scalars(
                select(VisitStaffAssignment).where(VisitStaffAssignment.visit_id.in_(visit_ids))
            )
        ).all():
            assignments_by_visit.setdefault(vsa.visit_id, []).append(vsa.staff_id)

    course_ids = {v.course_id for v in visits if v.course_id}
    course_map: dict = {}
    if course_ids:
        course_map = {
            c.id: c
            for c in (await db.scalars(select(Course).where(Course.id.in_(course_ids)))).all()
        }

    # 全経路のスタッフ ID をまとめて一括ロード (割当 / コース担当 / レガシー欄)。
    staff_ids: set = set()
    for v in visits:
        staff_ids |= set(assignments_by_visit.get(v.id, []))
        if v.primary_staff_id:
            staff_ids.add(v.primary_staff_id)
        if v.secondary_staff_id:
            staff_ids.add(v.secondary_staff_id)
    for c in course_map.values():
        if c.assigned_staff_id:
            staff_ids.add(c.assigned_staff_id)
    staff_map = {}
    if staff_ids:
        staff_map = {
            s.id: s for s in (await db.scalars(select(Staff).where(Staff.id.in_(staff_ids)))).all()
        }

    office_ids = {c.office_id for c in course_map.values() if c.office_id}
    office_ids |= {v.patient.primary_office_id for v in visits if v.patient}
    office_ids.discard(None)
    office_map: dict = {}
    if office_ids:
        office_map = {
            o.id: o
            for o in (await db.scalars(select(Office).where(Office.id.in_(office_ids)))).all()
        }

    def _name(sid) -> str:
        s = staff_map.get(sid)
        return s.name if s else ""

    def _resolve_staff(v, course) -> tuple[str, str]:
        """visit の担当を (staff1, staff2) で解決。

        優先順: ① visit_staff_assignments (正典) ② courses.assigned_staff_id
        ③ visits.primary/secondary_staff_id (レガシー)。staff1 はコース担当を先頭に。
        """
        assigned = list(assignments_by_visit.get(v.id, []))
        # 訪問だけ担当を変えた (manual) 訪問は訪問の担当が正。primary が空なら「明示の
        # 担当なし」= コース担当に読み替えない (休み設計 §3-2)。
        head = (
            v.primary_staff_id
            if v.manual_staff_override
            else (course.assigned_staff_id if course else None)
        )
        ordered: list = []
        # コース担当を先頭 (本体スケジュールのコース担当表示と一致させる)。
        if head is not None:
            ordered.append(head)
        for sid in assigned:
            if sid not in ordered:
                ordered.append(sid)
        # 割当もコース担当も無ければレガシー欄にフォールバック (明示の担当なしは除く)。
        if not ordered and not v.manual_staff_override:
            for sid in (v.primary_staff_id, v.secondary_staff_id):
                if sid is not None and sid not in ordered:
                    ordered.append(sid)
        return (
            _name(ordered[0]) if len(ordered) >= 1 else "",
            _name(ordered[1]) if len(ordered) >= 2 else "",
        )

    rows: list[WeekScheduleRow] = []
    for v in visits:
        patient = v.patient
        # primary_staff_id が未同期でも予定自体は表示する (担当は正典ソースで解決)。
        if patient is None:
            continue
        if office_id is not None and patient.primary_office_id != office_id:
            continue
        course = course_map.get(v.course_id)
        course_code = course.code if course else ""
        office = (
            office_map.get(course.office_id)
            if course
            else office_map.get(patient.primary_office_id)
        )
        office_name = office.name if office else ""
        staff1, staff2 = _resolve_staff(v, course)
        rows.append(
            WeekScheduleRow(
                visit_date=v.visit_date.isoformat(),
                weekday=v.visit_date.weekday(),
                start_time=f"{v.start_time.hour:02d}:{v.start_time.minute:02d}",
                end_time=f"{v.end_time.hour:02d}:{v.end_time.minute:02d}",
                patient_name=patient.name,
                patient_sex=patient.sex,
                staff1=staff1,
                staff2=staff2,
                course_code=course_code,
                office_name=office_name,
            )
        )
    return WeekScheduleRead(week_start=week_start, week_end=week_end, rows=rows)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


async def _settle_async_expand_jobs(db, kaipoke: KaipokeClient) -> None:
    """走っている async の月の展開を ``/api/expand/result`` で決着させる (12/5)。

    RPA は 1 枠で、結果のストアも最後の展開の 1 件だけ。``job_id`` が合うものだけを
    決着させ、合わない (RPA の再起動・別の展開) ものは起動から
    ``_EXPAND_RESULT_LOST_MINUTES`` 分を過ぎたら「結果が分からない」で閉じる。
    RPA が古い (404) か届かないときは何もしない (ライブモニターの決着に任せる)。
    """
    active = (
        await db.scalars(
            select(KaipokeJob)
            .where(KaipokeJob.status.in_(_ACTIVE_JOB_STATUSES))
            .order_by(KaipokeJob.created_at.desc())
            .limit(20)
        )
    ).all()
    jobs = [
        j
        for j in active
        if (j.params or {}).get("op") == "expand" and (j.params or {}).get("async")
    ]
    if not jobs:
        return
    try:
        res = await kaipoke.expand_result()
    except KaipokeApiError:
        return
    r_status = res.get("status")
    r_job_id = str(res.get("job_id") or "")
    now = datetime.now(UTC)
    changed = False
    for job in jobs:
        summary = dict(job.result_summary or {})
        if r_job_id == str(job.id):
            if r_status == "completed":
                summary["result"] = trim_expand_result(res.get("result"))
                stopped = human_check_reason(res)
                # 途中で止まった月は「展開済み」にしない (済んだ方の結果は残す)。
                job.status = "failed" if stopped else "completed"
                if stopped:
                    summary["error"] = stopped
                    summary["error_code"] = HUMAN_CHECK_CODE
            elif r_status in ("failed", "error"):
                job.status = "failed"
                summary["error"] = str(res.get("error") or "展開が失敗しました")
                if res.get("error_code") == HUMAN_CHECK_CODE:
                    summary["error_code"] = HUMAN_CHECK_CODE
            elif r_status == "running":
                continue
            else:
                # no_result など：job_id は合うのに結果が無い。いつまでも走っている扱いに
                # しないよう、_EXPAND_ASYNC_HOLD_MINUTES を過ぎたら「結果が分からない」で閉じる。
                started = _aware(job.started_at or job.created_at)
                if started is None or now - started < timedelta(minutes=_EXPAND_ASYNC_HOLD_MINUTES):
                    continue
                job.status = "completed"
                summary["result_unknown"] = True
        else:
            started = _aware(job.started_at or job.created_at)
            if started is None or now - started < timedelta(minutes=_EXPAND_RESULT_LOST_MINUTES):
                continue
            job.status = "completed"
            summary["result_unknown"] = True
        job.result_summary = summary
        job.completed_at = now
        changed = True
    if changed:
        await _commit_or_409(db)


def _expand_not_started(job: KaipokeJob) -> bool:
    """RPA に届く前・RPA が書く前に断った展開 (カイポケには何も書いていない)。"""
    return bool((job.result_summary or {}).get("not_started"))


async def _month_expand_jobs(db, month: str) -> list[KaipokeJob]:
    """その月の展開ジョブ (月全体・1 名ずつ) を新しい順に。"""
    return list(
        (
            await db.scalars(
                select(KaipokeJob)
                .where(
                    KaipokeJob.params["op"].astext == "expand",
                    KaipokeJob.params["month"].astext == month,
                )
                .order_by(KaipokeJob.created_at.desc())
                .limit(50)
            )
        ).all()
    )


def _month_wide_started(jobs: list[KaipokeJob]) -> tuple[KaipokeJob | None, KaipokeJob | None]:
    """(展開済みの月全体のジョブ, 始めて途中で止まった月全体のジョブ)。

    送る前に断ったジョブ (not_started) はどちらにも数えない。
    """
    month_wide = [
        j for j in jobs if not (j.params or {}).get("user_ids") and not _expand_not_started(j)
    ]
    expanded = next(
        (j for j in month_wide if j.status in ("completed", "running", "pending")), None
    )
    interrupted = next((j for j in month_wide if j.status == "failed"), None)
    return expanded, interrupted


def _expand_result_of(job: KaipokeJob) -> dict[str, Any] | None:
    """async の展開ジョブが RPA から受け取った結果。古い展開 (結果を取りに行かない) は None。"""
    if not (job.params or {}).get("async"):
        return None
    result = (job.result_summary or {}).get("result")
    return result if isinstance(result, dict) else None


@router.get(
    "/expand-status",
    response_model=ExpandStatusRead,
    summary="対象月の展開状況と最後の結果 (admin)",
)
async def get_expand_status(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
    month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$")],
) -> ExpandStatusRead:
    """CareFlow の実行履歴 (KaipokeJob) から、その月の展開の状況と結果を返す。

    - ``expanded``：月全体のジョブ (userIds なし) が completed / running / pending なら true
      (投入直後の pending も「展開済み」= 二重展開を防ぐ安全側)。
    - 結果：月全体の最後のジョブの ``users[]`` に、その後の 1 名ずつの上書きを重ねる。
    - 呼ばれるたびに、走っている async の展開を RPA の結果で決着させる。
    """
    await _settle_async_expand_jobs(db, kaipoke)

    jobs = await _month_expand_jobs(db, month)
    expanded_job, interrupted_job = _month_wide_started(jobs)
    # 送る前に断ったジョブは「最後の結果」に選ばない (前の本当の結果を見せ続ける)。
    month_wide = [
        j for j in jobs if not (j.params or {}).get("user_ids") and not _expand_not_started(j)
    ]
    main = month_wide[0] if month_wide else None
    # いちばん新しいジョブが送る前に断られたなら、その理由を出す。
    latest = jobs[0] if jobs else None
    not_started_job = latest if latest is not None and _expand_not_started(latest) else None
    main_created = _aware(main.created_at) if main else None
    followup_jobs = [
        j
        for j in jobs
        if (j.params or {}).get("user_ids")
        and (main_created is None or (_aware(j.created_at) or main_created) >= main_created)
    ]

    running_user_ids: list[str] = []
    followups: list[list[dict[str, Any]]] = []
    for j in reversed(followup_jobs):  # 古い順に重ねる
        if j.status in _ACTIVE_JOB_STATUSES:
            running_user_ids.extend(str(u) for u in (j.params or {}).get("user_ids") or [])
            continue
        fr = _expand_result_of(j)
        if fr is not None:
            followups.append([u for u in fr.get("users") or [] if isinstance(u, dict)])

    main_result = _expand_result_of(main) if main else None
    main_users = [u for u in (main_result or {}).get("users") or [] if isinstance(u, dict)]
    users = merge_followups(main_users, followups)
    counts: dict[str, int] | None
    if users:
        counts = count_users(users)
    elif main_result is not None:
        counts = counts_from_result(main_result)
    else:
        counts = None
    main_params = (main.params or {}) if main else {}
    main_summary = (main.result_summary or {}) if main else {}
    main_running = main is not None and main.status in _ACTIVE_JOB_STATUSES
    res = main_result or {}

    return ExpandStatusRead(
        month=month,
        expanded=expanded_job is not None,
        expanded_at=(
            (expanded_job.completed_at or expanded_job.started_at) if expanded_job else None
        ),
        job_id=expanded_job.id if expanded_job else None,
        job_status=main.status if main else None,
        running=main_running or bool(running_user_ids),
        running_user_ids=running_user_ids,
        engine=res.get("engine"),
        mode=res.get("mode") or main_params.get("mode"),
        counts=counts,
        users=users,
        error=str(main_summary.get("error")) if main and main.status == "failed" else None,
        result_unknown=bool(main and main.status == "completed" and main_result is None),
        stopped=bool(res.get("stopped")),
        stop_reason=res.get("stop_reason"),
        not_visited_count=int(res.get("not_visited_count") or 0),
        not_started=not_started_job is not None,
        not_started_error=(
            str((not_started_job.result_summary or {}).get("error") or "")
            if not_started_job is not None
            else None
        ),
        not_started_user_ids=(
            [str(u) for u in (not_started_job.params or {}).get("user_ids") or []]
            if not_started_job is not None
            else []
        ),
        interrupted=expanded_job is None and interrupted_job is not None,
    )


@router.post(
    "/expand",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger a kaipoke expand job (admin)",
)
async def trigger_expand(
    payload: IntegrationExpandRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> JobAccepted:
    # 展開は最初の POST で書く。試しの段は無い (RPA も断る・12/5)。
    if payload.dry_run:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="展開に試しの段はありません。押すとすぐカイポケに書きます。",
        )
    # 12/5 PO：展開する月は来月〜いまの月＋3 か月だけ (いまの月と過ぎた月は展開しない)。
    allowed = allowed_expand_months(jst_today())
    if payload.month not in allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"展開できる月は {allowed[0]}〜{allowed[-1]} です。"
                "いまの月と過ぎた月は展開しません。"
            ),
        )
    await _raise_if_source_job_running(db)
    if payload.user_ids is None and not payload.confirm_reexpand:
        # 月全体の 2 回目は上書きになりうる。画面で確かめた後 (confirmReexpand) だけ受ける。
        _expanded, _interrupted = _month_wide_started(await _month_expand_jobs(db, payload.month))
        if _expanded is not None or _interrupted is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "この月はもう展開しています。もう一度展開するときは、"
                    "画面で確かめてから押してください。"
                    if _expanded is not None
                    else "この月は前に展開を始めて途中で止まっています。"
                    "もう一度展開するときは、画面で確かめてから押してください。"
                ),
            )
    # 月と重なりを確かめた後で、確認画面の停止を見る (断る依頼では RPA に聞かない)。
    await ensure_not_blocked(kaipoke)
    params: dict[str, Any] = {"op": "expand", "month": payload.month, "dry_run": False}
    if payload.mode is not None:
        params["mode"] = payload.mode
    if payload.user_ids is not None:
        params["user_ids"] = list(payload.user_ids)
    job = KaipokeJob(
        job_type="fetch",
        week_start=_month_to_week_start(payload.month),
        params=params,
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    # async:true で起動し、結果は expand-status が /api/expand/result で取る (12/5)。
    # 古い RPA は async を知らず同期で 15-20 分ブロックする。短い timeout で投げ、
    # Timeout(504) は「起動した」とみなして 202 running を返す (今までどおり、
    # ライブモニターが完了を reconcile する)。旧GAS の「524→status ポーリング」の移植。
    body: dict[str, Any] = {"month": payload.month, "async": True, "job_id": str(job.id)}
    if payload.mode is not None:
        body["mode"] = payload.mode
    if payload.user_ids is not None:
        body["user_ids"] = list(payload.user_ids)
    _attach_credentials(body, await _kaipoke_credentials(db))
    try:
        upstream = await kaipoke.expand(body, timeout=25.0)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        if exc.status_code == 504:
            # タイムアウト = 展開はバックグラウンドで継続中。エラーにせず running 扱い。
            job.status = "running"
            job.started_at = datetime.now(UTC)
            job.result_summary = {"note": "expand running (timeout tolerated)"}
            await _commit_or_409(db)
            return JobAccepted(job_id=job.id, kaipoke_job_id=None, status="running")
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        if isinstance(exc, KaipokeHumanCheckError):
            # 確認画面で止まっている間、RPA はログインせずに断る = 何も書いていない。
            job.result_summary = {**job.result_summary, "not_started": True}
        # RPA が書く前に断った (4xx)・RPA につながらなかった (接続の失敗) ときは、
        # カイポケに何も書いていない。画面で「送っていません」と出し、前の結果を残す。
        _connect_failed = (
            exc.status_code == 502 and isinstance(exc.body, dict) and bool(exc.body.get("connect"))
        )
        if 400 <= exc.status_code < 500 or _connect_failed:
            reason = exc.body.get("error") if isinstance(exc.body, dict) else None
            job.result_summary = {
                **job.result_summary,
                "not_started": True,
                "error": (
                    "カイポケの展開につながりませんでした"
                    if _connect_failed
                    else f"カイポケの展開が断りました：{reason or exc}"
                ),
            }
        await _commit_or_409(db)
        if exc.status_code == 400:
            # 月・mode などを RPA が書く前に断った。理由をそのまま返す。
            reason = exc.body.get("error") if isinstance(exc.body, dict) else None
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"カイポケの展開が断りました：{reason or exc}",
            ) from exc
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if upstream.get("async"):
        job.params = {**params, "async": True}
    await _persist_job_after_kaipoke_call(db, job=job, kaipoke_response=upstream)
    return JobAccepted(
        job_id=job.id,
        kaipoke_job_id=str(upstream.get("jobId") or upstream.get("job_id") or "") or None,
        status="running",
    )


@router.post(
    "/export",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger a kaipoke export job (admin)",
)
async def trigger_export(
    payload: IntegrationExportRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> JobAccepted:
    await _raise_if_source_job_running(db)
    job = KaipokeJob(
        job_type="fetch",
        week_start=_month_to_week_start(payload.month),
        params={"op": "export", "month": payload.month, "format": payload.format},
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    # async=true: kaipoke returns immediately and runs export in a background
    # thread (a sync export blocks ~50s, over the client's 30s timeout). The
    # UI then polls GET /integrations/live for progress + completion.
    export_body: dict[str, Any] = {"month": payload.month, "format": payload.format, "async": True}
    _attach_credentials(export_body, await _kaipoke_credentials(db))
    try:
        upstream = await kaipoke.export(export_body)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await _persist_job_after_kaipoke_call(db, job=job, kaipoke_response=upstream)
    return JobAccepted(
        job_id=job.id,
        kaipoke_job_id=str(upstream.get("jobId") or upstream.get("job_id") or "") or None,
        status="running",
    )


@router.post(
    "/diff",
    response_model=DiffAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger kaipoke diff and persist a CorrectionSheet (admin)",
)
async def trigger_diff(
    payload: IntegrationDiffRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> DiffAccepted:
    await _raise_if_source_job_running(db)
    job = KaipokeJob(
        job_type="fetch",
        week_start=_month_to_week_start(payload.month),
        params={"op": "diff", "month": payload.month},
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    diff_body: dict[str, Any] = {"month": payload.month}
    _attach_credentials(diff_body, await _kaipoke_credentials(db))
    try:
        upstream = await kaipoke.diff(diff_body)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    raw_items = upstream.get("items") or upstream.get("corrections") or []
    if not isinstance(raw_items, list):
        raw_items = []

    sheet = CorrectionSheet(
        target_month=payload.month,
        status="ready",
        created_by_user_id=user.id,
    )
    db.add(sheet)
    await db.flush()

    summary, items_to_add = _build_correction_items(sheet.id, raw_items)
    db.add_all(items_to_add)

    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {
        "sheet_id": str(sheet.id),
        "summary": summary,
        "kaipoke_response": upstream,
    }
    await _commit_or_409(db)

    return DiffAccepted(job_id=job.id, sheet_id=sheet.id, summary=summary)


def _build_correction_items(
    sheet_id: UUID,
    raw_items: list[dict[str, Any]],
) -> tuple[dict[str, int], list[CorrectionSheetItem]]:
    """Transform kaipoke /diff items into CorrectionSheetItem rows.

    Implements the *delete+add → companion_change* coalescing rule: if the
    same patient_id has a `delete` and an `add` whose dates are within ±1
    day of each other, fold both rows into a single `companion_change`.
    """
    from collections import defaultdict

    summary: dict[str, int] = defaultdict(int)
    items: list[CorrectionSheetItem] = []

    # Bucket by patient_id so we can detect the delete/add coalesce window.
    by_patient: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for r in raw_items:
        if not isinstance(r, dict):
            continue
        by_patient[str(r.get("patient_id")) if r.get("patient_id") else None].append(r)

    consumed: set[int] = set()  # indices already merged
    for pid, group in by_patient.items():
        for i, row in enumerate(group):
            if id(row) in consumed:
                continue
            action = row.get("action")
            row_date = _safe_iso_date(row.get("date") or (row.get("after") or {}).get("date"))
            if action == "delete" and pid:
                # Look for a matching add within ±1 day.
                match = None
                for j, other in enumerate(group):
                    if j == i or id(other) in consumed:
                        continue
                    if other.get("action") != "add":
                        continue
                    other_date = _safe_iso_date(
                        other.get("date") or (other.get("after") or {}).get("date")
                    )
                    if row_date and other_date and abs((other_date - row_date).days) <= 1:
                        match = other
                        break
                if match is not None:
                    items.append(
                        CorrectionSheetItem(
                            sheet_id=sheet_id,
                            patient_id=_safe_uuid(pid),
                            visit_id=_safe_uuid(row.get("visit_id")),
                            action="companion_change",
                            before=row.get("before") or row,
                            after=match.get("after") or match,
                            include=True,
                        )
                    )
                    consumed.add(id(row))
                    consumed.add(id(match))
                    summary["companion_change"] += 1
                    continue
            # Default: pass through verbatim.
            act_str = str(action or "update")
            items.append(
                CorrectionSheetItem(
                    sheet_id=sheet_id,
                    patient_id=_safe_uuid(pid),
                    visit_id=_safe_uuid(row.get("visit_id")),
                    action=act_str,
                    before=row.get("before"),
                    after=row.get("after"),
                    include=True,
                )
            )
            consumed.add(id(row))
            summary[act_str] += 1

    summary["total"] = len(items)
    return dict(summary), items


def _safe_iso_date(v: Any) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _safe_uuid(v: Any) -> UUID | None:
    if not v:
        return None
    try:
        return UUID(str(v))
    except (TypeError, ValueError):
        return None


# --- 週スコープの実日付解決 / JST 当日 (apply の過去日ガードと ●未送信 の共有) ---
# CSVの日付列は「日」(1-31) しか持たないため、週の 7 日から実日付を復元する。
# apply (送信) と unsent-summary (未送信表示) が **同じ関数** を使うことで、
# 「FEで送れると見えたのにBEがスキップした」というズレを構造的に防ぐ
# (week-cockpit 受け入れ基準: 過去日の送信除外が BE/FE 両方で一致)。


def jst_today() -> date:
    """JST の今日。送信可否 (当日以前は実績保護で送らない) の基準日。"""
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Tokyo")).date()


def item_grade_change(before: dict[str, Any] | None, after: dict[str, Any] | None) -> bool:
    """この修正項目は請求区分 (正看⇄准看) が変わる行か。

    印は DB 列ではなく ``before``/``after`` の JSONB に載って運ばれる
    (``local_diff.correction_before_after``)。読み出す場所が 3 つある
    (シート一覧 / ●未送信 / RPA 送信) ので判定はここ 1 箇所に置く —
    片方だけ印が付かないと、同じ行がシートでは「請求区分変更」・同期バーでは
    無印という食い違いになる。
    """
    return bool((after or {}).get("grade_change") or (before or {}).get("grade_change"))


def item_service_type_from(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> str | None:
    """``grade_change`` の行の変更前 (カイポケ現況) のサービス内容 (無ければ None)。

    RPA が「削除 → 再追加」に失敗したとき、元の行を復旧するのに使う値。
    ``item_grade_change`` と同じく before/after の JSONB に載って運ばれる。
    """
    raw = (after or {}).get("service_type_from") or (before or {}).get("service_type_from")
    return str(raw) if raw else None


def resolve_item_date(
    action: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    week_start: date | None,
) -> date | None:
    """CorrectionSheetItem の「日」を週内の実日付へ解決する (週外/曖昧/解決不能は None)。

    どちら側の日付を見るかは action で決まる: delete/edit/date_change は
    before (現況の位置) が送信対象の行、add は after (これから作る位置)。

    **曖昧性ガード**: 週内に同じ「日」が 2 つ以上現れる場合 (月跨ぎ週で理論上
    起こり得る形) は None を返す。当てずっぽうで日付を決めて過去日判定を
    すり抜けさせるより、「解決できない」と言う方が安全 (実績のある日を
    書き換えに行かない)。
    """
    if week_start is None:
        return None
    src = before if action in ("delete", "edit", "date_change") else after
    raw = str(((src or {}).get("date")) or "").strip()
    if not raw.isdigit():
        return None
    d = int(raw)
    matches = [
        week_start + timedelta(days=i)
        for i in range(7)
        if (week_start + timedelta(days=i)).day == d
    ]
    if len(matches) != 1:
        return None
    return matches[0]


@router.post(
    "/diff-local",
    response_model=DiffAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="CareFlow visits vs kaipoke 現況のローカル差分→CorrectionSheet (admin)",
)
async def trigger_diff_local(
    payload: IntegrationDiffRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> DiffAccepted:
    """差分の「正」を CareFlow に一本化する統合エンドポイント (K-2b)。

    現況(kaipoke同期export) と 最適化(CareFlow visits生成) を CareFlow 内で突合し、
    Correction を CorrectionSheet 化する。利用者名は name_match で patient へ解決
    (未解決は patient_id=None のまま可視化)。同期 export のため ~50s かかる。
    """
    await _raise_if_source_job_running(db)
    from collections import defaultdict

    from app.models.patient import Patient
    from app.services.kaipoke.local_diff import build_local_diff, correction_before_after
    from app.services.kaipoke.name_match import build_name_index, match_name

    job = KaipokeJob(
        job_type="fetch",
        week_start=_month_to_week_start(payload.month),
        params={"op": "diff-local", "month": payload.month},
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    try:
        corrections, meta = await build_local_diff(
            db,
            month=payload.month,
            kaipoke=kaipoke,
            office_id=payload.office_id,
            week_start=payload.week_start,
            week_end=payload.week_end,
            credentials=await _kaipoke_credentials(db),
            # export 成功時に現況CSVを保存する (●未送信の土台・week-cockpit §1 D3)。
            source_op="diff-local",
        )
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except Exception as exc:
        # CSV生成/差分中の予期しない例外もジョブに監査記録してから 500。
        await db.rollback()
        db.add(job)
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": f"local diff failed: {exc}"}
        await _commit_or_409(db)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="local diff failed"
        ) from exc

    # 利用者名 → patient_id の索引 (active のみ)。
    patients = (await db.scalars(select(Patient).where(Patient.deleted_at.is_(None)))).all()
    pindex = build_name_index({str(p.id): p.name for p in patients})

    # apply実績ゲート (逆反映) の判定材料として週レンジをシートに刻む。
    sheet_week_end = payload.week_end or (
        payload.week_start + timedelta(days=6) if payload.week_start else None
    )
    sheet = CorrectionSheet(
        target_month=payload.month,
        status="ready",
        direction="outbound",
        week_start=payload.week_start,
        week_end=sheet_week_end,
        created_by_user_id=user.id,
    )
    db.add(sheet)
    await db.flush()

    summary: dict[str, int] = defaultdict(int)
    items: list[CorrectionSheetItem] = []
    unresolved = 0
    for c in corrections:
        pid_str = match_name(c.user_name, pindex)
        pid = UUID(pid_str) if pid_str else None
        if pid is None:
            unresolved += 1
        before, after = correction_before_after(c)
        items.append(
            CorrectionSheetItem(
                sheet_id=sheet.id,
                patient_id=pid,
                visit_id=None,
                action=c.action,
                before=before,
                after=after,
                include=True,
            )
        )
        summary[c.action] += 1
    summary["total"] = len(items)
    summary["unresolved_patient"] = unresolved
    db.add_all(items)

    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {"sheet_id": str(sheet.id), "summary": dict(summary), **meta}
    await _commit_or_409(db)

    return DiffAccepted(job_id=job.id, sheet_id=sheet.id, summary=dict(summary))


@router.post(
    "/plan-actual-compare",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="カイポケ 予定CSV / 実績CSV を取り直して月次 予実比較を作る (read-only・admin)",
)
async def trigger_plan_actual_compare(
    payload: PlanActualCompareRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> JobAccepted:
    """RPA に export を 2 回 (予定 → 実績) 頼み、スナップショットとして保存する。

    **非破壊**: 書き込みは ``kaipoke_csv_snapshots`` の 2 行と監査用の ``KaipokeJob``
    だけ。業務データ (訪問/イベント/マスタ) にも、差分/反映/取り込みの挙動にも触らない。

    同期 export を 2 本直列に回すため実体は ~100s かかる (RPA は単一スロットなので
    並列不可)。Cloudflare の ~100s 制限に当たるため **ジョブを立ててすぐ 202 を返し**、
    実行はバックグラウンド (``run_plan_actual_job``) に回す。進捗は
    ``GET /integrations/jobs`` の ``status`` / ``result_summary`` で拾う。
    レポート本体は ``GET /integrations/plan-actual-report`` が保存済み
    スナップショットから描く。
    """
    await _raise_if_source_job_running(db)
    from app.services.kaipoke.plan_actual_job import OP, run_plan_actual_job

    # (a) 事前チェック: RPA が塞がっていれば起動しない。ここで弾かないと、
    # 202 を返した直後にバックグラウンドが 409 で落ちる (ユーザーには失敗ジョブ
    # としてしか見えない) ため、同期的に 409 を返せるうちに返す。
    try:
        raw = await kaipoke.status()
    except KaipokeApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    if bool((raw.get("current_task") or {}).get("running")):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy")

    # 同種ジョブの二重起動も止める (export を 2 本ずつ奪い合って両方失敗するのを防ぐ)。
    # 実行は ~100s なので、10 分を超えて動いているものは残骸とみなして掃除する。
    blocking = await _settle_stale_jobs(
        db,
        op=OP,
        minutes=_PLAN_ACTUAL_STALE_MINUTES,
        error="前回の実行が中断されました（プロセス再起動の可能性）。再実行してください",
    )
    if blocking:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "予実比較が既に実行中です。完了してからもう一度お試しください"
                f"（{_PLAN_ACTUAL_STALE_MINUTES} 分以上終わらない場合は、連携画面で"
                "実行中のジョブを取消してください）。"
            ),
        )

    # 拠点は指定しない (単一事業所運用・reconcile-report と同じスコープ)。
    office_id: UUID | None = None
    credentials = await _kaipoke_credentials(db)

    # (b) running でコミットしてから 202。バックグラウンドは自前のセッションで
    # このジョブ行を読むので、**先にコミットしておかないと見えない**。
    job = KaipokeJob(
        job_type="fetch",
        week_start=_month_to_week_start(payload.month),
        params={"op": OP, "month": payload.month},
        status="running",
        started_at=datetime.now(UTC),
        created_by_user_id=user.id,
    )
    db.add(job)
    await _commit_or_409(db)
    job_id = job.id

    # (c) 実体は応答を返した後に走らせる。``asyncio.create_task`` ではなく
    # BackgroundTasks を使うのは **DB セッションの寿命** のため: FastAPI は
    # yield 依存 (DbDep) を応答送出の前に閉じ、バックグラウンドはその後に走る。
    # create_task だとリクエストのセッションと自前セッションが同時に生きる瞬間が
    # でき、コネクションを共有する構成 (テストの SQLite StaticPool 等) では
    # 片方の後始末がもう片方のトランザクションを巻き込む。
    background.add_task(
        run_plan_actual_job,
        job_id=job_id,
        month=payload.month,
        office_id=office_id,
        client=kaipoke,
        credentials=credentials,
    )

    return JobAccepted(job_id=job_id, kaipoke_job_id=None, status="running")


@router.post(
    "/master-reconcile",
    response_model=MasterReconcileRead,
    summary=(
        "マスタ相互突合 (Phase M): カイポケ名簿×らく助マスタの氏名突合 "
        "(業務データは不変・現況CSVのみキャッシュ保存する・admin)"
    ),
)
async def master_reconcile(
    payload: MasterReconcileRequest,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> MasterReconcileRead:
    """カイポケ現況CSV (対象月のスケジュールに現れた氏名) を名簿の近似として、
    らく助の患者/スタッフマスタと突合する (PO発案 2026-08-21)。

    正規化 (NFKC+空白除去+異体字統一) キーで束ね、①カイポケのみ ②らく助のみ
    ③表記ズレ (同一人物・原文違い) を返す。同期不良の予兆をデータ側から潰すための
    診断 API。export 同期のため ~50s。

    書き込みは ``kaipoke_csv_snapshots`` の 1 行だけ (week-cockpit §1 D3): せっかく
    RPA を回して取った現況CSVを「最後に見たカイポケの姿」として残し、●未送信を
    RPA なしで出せるようにする。**業務データ (訪問/イベント/マスタ) には一切
    触れない**という性質は変わらない。
    """
    await _raise_if_source_job_running(db)
    from app.models.patient import Patient
    from app.models.staff import Staff as StaffModel
    from app.services.kaipoke.export_guard import ensure_export_ok
    from app.services.kaipoke.master_reconcile import (
        extract_names_from_kaipoke_csv,
        extract_staff_qualifications_from_kaipoke_csv,
        reconcile_names,
        reconcile_staff_qualifications,
    )

    export_payload: dict[str, Any] = {"month": payload.month, "async": False}
    _attach_credentials(export_payload, await _kaipoke_credentials(db))
    try:
        resp = await kaipoke.export(export_payload, timeout=90.0)
        # export の失敗を「カイポケ名簿が空」と読み違えると、全員が「らく助のみ」に化ける。
        # KaipokeExportError は KaipokeApiError の派生なので下の 502 節で決着する。
        csv_content = ensure_export_ok(resp.get("result"))
    except KaipokeBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    # 突合そのものは read-only だが、せっかく取得した現況CSVは「最後に見た姿」として
    # 保存する (●未送信の土台・week-cockpit §1 D3)。業務データには一切触れない
    # キャッシュ行のみ。office は指定せず export しているため office_id=None。
    from app.services.kaipoke.csv_snapshot import save_snapshot

    if await save_snapshot(
        db,
        office_id=None,
        month=payload.month,
        week_start=None,
        csv_text=csv_content,
        source_op="master-reconcile",
    ):
        await _commit_or_409(db)

    kp_patients, kp_staff = extract_names_from_kaipoke_csv(csv_content)

    rk_patients = [
        p
        for (p,) in (
            await db.execute(select(Patient.name).where(Patient.deleted_at.is_(None)))
        ).all()
    ]
    # 資格突合 (§1-2) のため id / 資格 / 在職状態まで引く。氏名突合は name だけを使う。
    # status は同名スタッフが複数居るときの代表選び (在職者優先) に要る。
    rk_staff_rows = (
        await db.execute(
            select(
                StaffModel.id, StaffModel.name, StaffModel.qualification, StaffModel.status
            ).where(StaffModel.deleted_at.is_(None))
        )
    ).all()
    rk_staff = [name for (_id, name, _q, _s) in rk_staff_rows]

    def _group(res) -> MasterReconcileGroup:
        return MasterReconcileGroup(
            matched=res.matched,
            kaipoke_only=res.kaipoke_only,
            rakusuke_only=res.rakusuke_only,
            notation_diff=[
                MasterReconcileNotation(kaipoke=k, rakusuke=r) for (k, r) in res.notation_diff
            ],
        )

    qualifications = reconcile_staff_qualifications(
        extract_staff_qualifications_from_kaipoke_csv(csv_content),
        [(str(sid), name, q, st) for (sid, name, q, st) in rk_staff_rows],
    )

    return MasterReconcileRead(
        month=payload.month,
        patients=_group(reconcile_names(kp_patients, rk_patients)),
        staff=_group(reconcile_names(kp_staff, rk_staff)),
        staff_qualifications=[
            MasterReconcileQualification(
                staff_id=UUID(d.staff_id) if d.staff_id else None,
                name=d.name,
                kaipoke_qualification=d.kaipoke_qualification,
                rakusuke_qualification=d.rakusuke_qualification,
                status=d.status,  # type: ignore[arg-type]
            )
            for d in qualifications
        ],
    )


async def _stopped_by_human_check(db: AsyncSession, sheet: CorrectionSheet) -> bool:
    """このシートの送信が、カイポケの確認画面で途中で止まったことがあるか。

    どの行まで書けたかはカイポケを読み直すまで確かでないので、同じシートは送り直さない。
    """
    jobs = (
        await db.scalars(
            select(KaipokeJob).where(
                KaipokeJob.job_type == "push",
                KaipokeJob.status == "failed",
                KaipokeJob.week_start
                == (sheet.week_start or _month_to_week_start(sheet.target_month)),
            )
        )
    ).all()
    return any(
        (j.params or {}).get("op") == "apply"
        and (j.params or {}).get("sheet_id") == str(sheet.id)
        and not (j.params or {}).get("dry_run")
        and (j.result_summary or {}).get("error_code") == HUMAN_CHECK_CODE
        for j in jobs
    )


@router.post(
    "/apply",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Apply selected CorrectionItems back to kaipoke (admin)",
)
async def trigger_apply(
    payload: IntegrationApplyRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> JobAccepted:
    await _raise_if_source_job_running(db)
    # 月をまとめて送っている途中は 409 (まとめて送る本体が中で呼ぶときだけ通る・§15)。
    from app.services.kaipoke import month_send

    try:
        await month_send.ensure_not_sending(db)
    except month_send.MonthSendError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    sheet = await db.scalar(
        select(CorrectionSheet)
        .where(CorrectionSheet.id == payload.sheet_id)
        .options(selectinload(CorrectionSheet.items))
    )
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sheet not found")
    if sheet.direction == "inbound":
        # 逆反映シートをカイポケへ押すと取り込み内容が往復して壊れる。専用APIへ。
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="inbound sheet must be applied via /integrations/apply-inbound",
        )

    # 二重書込ガード (不可逆): 適用済みは常に拒否、適用中は実書込を拒否。
    # dry-run(状態変更なし)は applying でなければ許可。
    if sheet.status == "applied":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="sheet already applied")
    if sheet.status == "applying" and not payload.dry_run:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="apply already in progress"
        )
    if not payload.dry_run and await _stopped_by_human_check(db, sheet):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "この差分は、カイポケの確認画面が出て途中で止まりました。送れた予定もあるため、"
                "カイポケを読み直してから、残りを送ってください"
            ),
        )

    # 部分適用 (週空間C2): itemIds 指定時はその item だけ (include は見ない)。
    if payload.item_ids:
        _want = {i for i in payload.item_ids}
        selected_all = [it for it in sheet.items if it.id in _want]
        if len(selected_all) != len(_want):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="指定された修正項目がこのシートに見つかりません（再計算してください）",
            )
        # 再送ガード (レビューM1): 部分適用で送った item は include=False に落とす
        # (下の成功時処理)。False の item を再指定されたら 422 — FE の送信済み管理
        # (React state) はリロードで消えるため、サーバ側でも二重送信を防ぐ。
        if any(not it.include for it in selected_all) and not payload.dry_run:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="既に送信済み（または対象外）の項目が含まれています。再計算してください",
            )
    else:
        selected_all = [it for it in sheet.items if it.include]
    # 月を指定した送信 (月をまたぐ週・2026-11-18 PO): 実日付がその月の行だけを送る。
    # 日付が週内で一意に決まらない行は、どの月の画面に書くか分からないので送らない。
    is_partial = bool(payload.item_ids) or payload.month is not None
    if payload.month is not None:
        if payload.item_ids:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="月の指定と行の指定は同時に使えません",
            )
        if sheet.week_start is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="月の指定は週のシートだけで使えます",
            )
        _y, _m = (int(x) for x in payload.month.split("-"))
        selected_all = [
            it
            for it in selected_all
            if (_d := resolve_item_date(it.action, it.before, it.after, sheet.week_start))
            is not None
            and (_d.year, _d.month) == (_y, _m)
        ]
        if not selected_all:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{_y} 年 {_m} 月分の送っていない行はありません（送信済みか、差分がありません）",
            )
    if not selected_all:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No items selected (include=true)",
        )

    # 過去日ガード (週空間C2・2026-08-21 実機テストの教訓): 週スコープの送信では
    # 過去日〜当日を対象外にする。カイポケ側は当日以前に実績が入力されている
    # ことがあり、実績の付いた行は予定画面から動かせない/動かすべきでない
    # (「⇧送信は未来の予定のみ」の原則)。月次シート (week_start 無し) は従来どおり。
    # 除外した行はレポート明細 (kind='row' / outcome='excluded') に残すため、
    # 件数だけでなく **item そのもの** を理由付きで持ち回る (設計 §2)。
    excluded_items: list[tuple[Any, str]] = []
    skipped_past = 0
    if sheet.week_start is not None:
        _today_jst = jst_today()

        _kept: list = []
        for it in selected_all:
            _d = resolve_item_date(it.action, it.before, it.after, sheet.week_start)
            if _d is not None and _d <= _today_jst:
                skipped_past += 1
                excluded_items.append((it, "past"))
            else:
                _kept.append(it)
        selected = _kept
        if not selected:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "選択された修正はすべて過去日（実績保護のため送信対象外）です。"
                    "カイポケへ送れるのは明日以降の予定のみです"
                ),
            )
    else:
        selected = selected_all

    # RPA 未対応ガード (S3 完了まで・kaipoke-service-content-design.md §3):
    # サービス内容が「精神基本療養費Ⅰ・正看」以外の add は、RPA が固定値で
    # 登録してしまう = カイポケに黙って誤った値が入る。送らずに除外し、
    # 何件・なぜ落としたかを result_summary に残す (過去日ガードと同じ作法)。
    #
    # **ペアも道連れに外す**: サービス内容のズレは delete + add の 2 行で出るため、
    # add だけ落として delete を送るとカイポケから予定が丸ごと消える。判定は
    # rpa_capability に一本化する (unsent-summary の「送れる」件数と必ず一致させる)。
    from app.services.kaipoke.rpa_capability import (
        RPA_UNSUPPORTED_REASON,
        UNASSIGNED_REASON,
        rpa_unsupported_item_ids,
        unassigned_item_ids,
    )

    # 判定は **シート全体** で行う: 部分適用で delete 側だけを指定されたとき、
    # selected の中に相方の add が居ないとペアだと気付けず、カイポケの行だけが
    # 消える (unsent-summary も同じくシート全体で計算しているので表示とも揃う)。
    _rpa_skip_ids = rpa_unsupported_item_ids(sheet.items)
    excluded_items.extend((it, "rpa_unsupported") for it in selected if it.id in _rpa_skip_ids)
    skipped_rpa_unsupported = sum(1 for it in selected if it.id in _rpa_skip_ids)
    selected = [it for it in selected if it.id not in _rpa_skip_ids]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "選択された修正はすべて送信対象外です"
                f"（{RPA_UNSUPPORTED_REASON}）。"
                "カイポケ側で直接登録してください"
            ),
        )

    # 担当なしガード (2026-09-03 本番事故): 職員1が空/'-' の add/edit を送ると
    # カイポケには担当なしの行として入るが、スケジュール表CSV(職員別)は未割当行を
    # 出さない = らく助からは「送れていない」ように見えて add を繰り返す (二重登録)。
    # edit に至っては実在の職員を '-' で上書きして担当を消す。担当が付くまで送らない。
    #
    # **ペアも道連れに外す**: サービス内容も突合キーなので「カイポケ=准看で担当あり /
    # らく助=担当なし」は delete + add に割れる。add だけ落とすとカイポケから予定が
    # 消える (RPA 未対応ガードと同じ理屈)。判定は rpa_capability に一本化する。
    _unassigned_ids = unassigned_item_ids(sheet.items)
    excluded_items.extend((it, "unassigned") for it in selected if it.id in _unassigned_ids)
    skipped_unassigned = sum(1 for it in selected if it.id in _unassigned_ids)
    selected = [it for it in selected if it.id not in _unassigned_ids]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"選択された修正はすべて送信対象外です（{UNASSIGNED_REASON}）",
        )

    # 登録の抜けガード (2026-12-24): 資格・保険・主担当拠点の抜けや、時刻の逆の行は送らない。
    # 同じ訪問の delete も一緒に外す。判定は send_check に一本化する (●未送信と同じ)。
    from app.services.kaipoke.send_check import (
        INCOMPLETE_REASON,
        blocked_item_codes,
        load_masters,
    )

    _incomplete = blocked_item_codes(sheet.items, await load_masters(db))
    excluded_items.extend((it, _incomplete[it.id]) for it in selected if it.id in _incomplete)
    skipped_incomplete = sum(1 for it in selected if it.id in _incomplete)
    selected = [it for it in selected if it.id not in _incomplete]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"選択された修正はすべて送信対象外です（{INCOMPLETE_REASON}）",
        )

    # 月跨ぎ週ガード / 送信月の決定 (2026-09-11 レビュー指摘) -------------------
    # correction は「日」(1-31) しか持たず、RPA は body["month"] の月画面を開いて
    # その日で行を探す。``sheet.target_month`` は **週開始の月** なので、
    # 2026-09-28〜10-04 のような月跨ぎ週では 10/1〜10/4 の修正が 9 月の画面に当たり
    # 9/1〜9/4 を書き換えてしまう。
    #   * item の実日付の月が 1 つ → **それ** を正とする (target_month は使わない)
    #   * 2 つ以上 → 1 回の送信では表現できないので送らせない (月ごとに分けて送信)
    #   * 全て解決不能 (日が週内で一意に決まらない等) → 従来どおり target_month
    # 判定は除外ガードを全て通った **最終 selected** = 実際に送る行だけで行う。
    apply_month = sheet.target_month
    skipped_month_boundary = 0
    if sheet.week_start is not None:
        # 月境界をまたぐ date_change (例 9/30→10/1) は 1 つの月画面では表現できない
        # (削除は 9 月画面・追加は 10 月画面)。before 側の月で送ると 10/1 の行が
        # 9/1 に書かれるので、行ごと除外して理由付きで明細に残す (人手で対応)。
        _kept_m: list = []
        for it in selected:
            if it.action == "date_change":
                _b = resolve_item_date("date_change", it.before, it.after, sheet.week_start)
                _a = resolve_item_date("add", it.before, it.after, sheet.week_start)
                if _b is not None and _a is not None and (_b.year, _b.month) != (_a.year, _a.month):
                    skipped_month_boundary += 1
                    excluded_items.append((it, "month_boundary"))
                    continue
            _kept_m.append(it)
        selected = _kept_m
        if not selected:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "選択された修正はすべて月境界をまたぐ日付変更です"
                    "（カイポケで手動対応してください）"
                ),
            )
        _resolved = {
            resolve_item_date(it.action, it.before, it.after, sheet.week_start) for it in selected
        }
        _months = sorted({f"{d.year:04d}-{d.month:02d}" for d in _resolved if d is not None})
        if len(_months) > 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "月をまたぐ週です。カイポケの画面は月単位のため、"
                    f"先に {_months[0]} 分だけを選択して送信し、"
                    f"次に {_months[-1]} 分を選択して送信してください"
                ),
            )
        if _months:
            apply_month = _months[0]

    from app.services.kaipoke.local_diff import item_to_kaipoke_correction
    from app.services.kaipoke.staff_qualifications import staff_qualifications_payload

    job = KaipokeJob(
        job_type="push",
        week_start=sheet.week_start or date.fromisoformat(f"{sheet.target_month}-01"),
        params={
            "op": "apply",
            "sheet_id": str(sheet.id),
            "dry_run": payload.dry_run,
            # 部分適用フラグ: reconcile がシートを applied に倒さない判定にも使う
            # (実体は「applying に遷移させない」ことで担保している)。
            "partial": is_partial,
            "skipped_past": skipped_past,
            "skipped_rpa_unsupported": skipped_rpa_unsupported,
            "skipped_month_boundary": skipped_month_boundary,
            "skipped_unassigned": skipped_unassigned,
            "skipped_incomplete": skipped_incomplete,
            # apply実績ゲート (逆反映・real_apply_record) の判定キー。
            "week_start": sheet.week_start.isoformat() if sheet.week_start else None,
        },
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    # --- 連携結果レポートの明細 (設計 §2) -----------------------------------
    # 除外行は「なぜ送らなかったか」つきで確定 (excluded)、送る行は pending で置き、
    # RPA の決着時に _reconcile_latest_job → finalize_apply_items が成否を入れる。
    from app.services.kaipoke.sync_report_items import (
        build_report_meta,
        row_content_from_sheet_item,
        write_job_items,
    )

    _item_contents = [
        row_content_from_sheet_item(
            it,
            direction="outbound",
            resolved_date=resolve_item_date(it.action, it.before, it.after, sheet.week_start),
            outcome="excluded",
            reason=_reason,
        )
        for (it, _reason) in excluded_items
    ] + [
        row_content_from_sheet_item(
            it,
            direction="outbound",
            resolved_date=resolve_item_date(it.action, it.before, it.after, sheet.week_start),
            outcome="pending",
        )
        for it in selected
    ]
    await write_job_items(db, job.id, _item_contents)

    # CorrectionSheetItem(before/after dict) → カイポケ /api/apply の平坦 Correction 形式。
    # カイポケ側は Correction(**item) で復元するためキーを厳密一致させる (item_to_kaipoke_correction)。
    correction_data = [
        item_to_kaipoke_correction(it.action, it.before, it.after) for it in selected
    ]
    # 安全: 職員1が空/'-'(未割当)の修正数を数え、監査に残す。
    # 担当なしガード (上) が上流で全て外すので常に 0 のはず — 0 でなければ
    # ガードの穴なので、監査ログから気付けるように数え続ける。
    unassigned = sum(
        1 for c in correction_data if c["staff1_to"] in ("", "-") and c["action"] != "delete"
    )

    body = {
        "correction_data": correction_data,
        # RPA は月画面を開くので item の実日付の月を正とする
        # (2026-09-11 レビュー指摘・月跨ぎ週ガードを参照)。
        "month": apply_month,
        "dry_run": payload.dry_run,
        "headed": True,
        # 担当の登録に要る職種。らく助の職員の登録を正とする (2026-12-24)。
        "staff_qualifications": await staff_qualifications_payload(db),
    }
    _attach_credentials(body, await _kaipoke_credentials(db))

    try:
        upstream = await kaipoke.apply(body)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await _persist_job_after_kaipoke_call(db, job=job, kaipoke_response=upstream)
    job.result_summary = {
        **(job.result_summary or {}),
        "correction_count": len(correction_data),
        "unassigned_staff": unassigned,
        "skipped_past": skipped_past,
        # RPA 未対応で送らなかった件数と理由 (S3 完了まで・§3)。0 件でも常に返す
        # = 「ガードが効いている」ことを監査ログから追えるようにする。
        "skipped_rpa_unsupported": skipped_rpa_unsupported,
        "skipped_rpa_unsupported_reason": RPA_UNSUPPORTED_REASON,
        "skipped_month_boundary": skipped_month_boundary,
        # 担当なしで送らなかった件数と理由 (2026-09-03 の事故を追えるように常に返す)。
        "skipped_unassigned": skipped_unassigned,
        "skipped_unassigned_reason": UNASSIGNED_REASON,
        # 登録の抜けなどで送らなかった件数 (理由は行ごとの明細に残す)。
        "skipped_incomplete": skipped_incomplete,
        "dry_run": payload.dry_run,
        # レポート表紙 (向き・op ラベル・実行者)。
        "report_meta": build_report_meta("apply", user=user),
    }
    if not payload.dry_run and not is_partial:
        # 非同期のため投入時は中間状態。実際の完了は _reconcile_latest_job が
        # job 完了を観測して applied/failed へ遷移させる (早計な applied を避ける)。
        # 部分適用 (itemIds) は遷移させない = 同一シートから続けて 1 件ずつ送れる。
        sheet.status = "applying"
    if not payload.dry_run and is_partial:
        # 再送ガード (レビューM1): 送った item を include=False に落とす =
        # 同じ item の再指定は上の 422 で拒否・全体適用(週次反映)の選択からも外れる。
        for _it in selected:
            _it.include = False
        # 部分送信済みの印 (week-cockpit): このシートは「一部だけ送った」状態。
        # applying には倒さない (続けて 1 件ずつ送れる) が、●未送信の再計算で
        # 掃除されると送信済みの記録ごと消えるため、掃除の除外集合に入れる。
        sheet.status = "partial"
        # 送った分だけカイポケが進んだ = 保存CSVは古い。M1 と同じくフェイルクローズ。
        from app.services.kaipoke.csv_snapshot import drop_snapshots

        await drop_snapshots(db, month=sheet.target_month, week_start=sheet.week_start)
    await _commit_or_409(db)

    return JobAccepted(
        job_id=job.id,
        kaipoke_job_id=str(upstream.get("jobId") or upstream.get("job_id") or "") or None,
        status="running",
    )


# --- 接続設定: カイポケ ログイン情報 (C-1・汎用化) ---------------------------
# docs/plans/kaipoke-credentials-config-design.md — ログイン情報をアプリ内設定に。


@router.get(
    "/credentials",
    response_model=KaipokeCredentialsRead,
    summary="カイポケ ログイン情報の設定状態 (パスワード非返却・admin)",
)
async def get_kaipoke_credentials(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeCredentialsRead:
    from app.services.kaipoke.credentials import read_credential

    row = await read_credential(db)
    if row is None:
        return KaipokeCredentialsRead(configured=False)
    return KaipokeCredentialsRead(
        configured=True,
        corp_id=row.corp_id,
        user_id=row.user_id,
        updated_at=row.updated_at,
    )


@router.put(
    "/credentials",
    response_model=KaipokeCredentialsRead,
    summary="カイポケ ログイン情報を暗号化保存 (admin)",
)
async def put_kaipoke_credentials(
    payload: KaipokeCredentialsUpdate,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeCredentialsRead:
    from app.services.kaipoke.credentials import read_credential, upsert_credential

    await upsert_credential(
        db,
        corp_id=payload.corp_id.strip(),
        user_id=payload.user_id.strip(),
        password=payload.password,
        updated_by_user_id=user.id,
    )
    await _commit_or_409(db)
    # commit 後の期限切れ属性 (server onupdate の updated_at) への同期アクセスは
    # MissingGreenlet を起こすため re-select する (K-1a の既出パターン)。
    row = await read_credential(db)
    return KaipokeCredentialsRead(
        configured=row is not None,
        corp_id=row.corp_id if row else None,
        user_id=row.user_id if row else None,
        updated_at=row.updated_at if row else None,
    )


@router.post(
    "/credentials/test",
    response_model=KaipokeLoginTestResult,
    summary="保存済みログイン情報でカイポケへ実ログインを試す (同期 ~60s・admin)",
)
async def test_kaipoke_credentials(
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> KaipokeLoginTestResult:
    """RPA の単一スロットを短時間占有して実ログインを1回試す (noVNC で目視可)。"""
    await _raise_if_source_job_running(db)
    creds = await _kaipoke_credentials(db)
    if creds is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="ログイン情報が未設定です (先に保存してください)",
        )
    job = KaipokeJob(
        job_type="fetch",
        week_start=datetime.now(UTC).date(),
        params={"op": "login-test"},
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()
    try:
        upstream = await kaipoke.login_test({"credentials": creds}, timeout=120.0)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        return KaipokeLoginTestResult(ok=False, message=f"接続テスト失敗: {exc}")

    ok = bool(upstream.get("ok") or upstream.get("status") == "ok")
    message = str(upstream.get("message") or ("ログイン成功" if ok else "ログイン失敗"))
    job.status = "completed" if ok else "failed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {"ok": ok, "message": message}
    await _commit_or_409(db)
    return KaipokeLoginTestResult(ok=ok, message=message)


# --- 逆反映: カイポケ → CareFlow (R-1/R-2) ----------------------------------
# docs/plans/kaipoke-reverse-sync-design.md — 「週のバトンリレー」の取り込み側。


async def _build_inbound_sheet(
    db,
    *,
    corrections,
    month: str,
    week_start: date,
    week_end: date,
    user_id: UUID | None,
    kaipoke_csv: str | None = None,
):
    """inbound Correction 群を名寄せ解決して CorrectionSheet + items に永続化する。

    trigger_diff_inbound と smart-inbound-preview (2026-07-26) の共通部。
    Returns: (sheet, summary dict)。commit は呼び出し側の責務。

    ``kaipoke_csv`` (カイポケ現況・smart-inbound-preview が渡す) があるときは、
    **カイポケに同じ日・同じ開始時刻の行がある予定外訪問** (is_unplanned) を
    昇格用の ``edit`` 行 (変更前=変更後) として足す (2026-10-01)。カイポケ側で
    実時刻どおりに登録されると差分が 1 件も出ず、予定外のまま残るため
    (9/23 川名さんの 6 件)。apply の edit 経路が予定外訪問を予定へ昇格させる。
    """
    from collections import defaultdict

    from app.models.patient import Patient
    from app.services.kaipoke.inbound import (
        CHECKED_IN_KEEP_DETAIL,
        CHECKED_IN_MOVE_DETAIL,
        day_to_date,
        load_checked_in_visit_ids,
        load_staff_name_index,
        load_week_visit_index,
        parse_hhmm,
    )
    from app.services.kaipoke.local_diff import correction_before_after
    from app.services.kaipoke.name_match import build_name_index, match_name

    # 利用者名 → patient_id、担当名 → staff_id、(patient, date, start) → visit_id の解決。
    patients = (await db.scalars(select(Patient).where(Patient.deleted_at.is_(None)))).all()
    pindex = build_name_index({str(p.id): p.name for p in patients})
    # 患者ステータス連動 Phase 2 (設計 §7-3(d)): 非稼働患者はカイポケ側から
    # **add し直さない**。ここで判定して自動選択から外し、summary で件数を出す。
    status_by_patient: dict[UUID, str | None] = {p.id: p.status for p in patients}
    sindex, _smap = await load_staff_name_index(db)
    visit_index = await load_week_visit_index(db, week_start, week_end)
    # 打刻済みの訪問への delete は適用しても取り消さない (apply 側で failed=要確認)。
    # プレビューの段階で印 (comment) と件数を出し、人が先に気付けるようにする。
    checked_in_ids = await load_checked_in_visit_ids(db, [v.id for v in visit_index.values()])
    visit_group_of = {
        v.id: v.visit_group_id for v in visit_index.values() if v.visit_group_id is not None
    }
    checked_in_groups = {visit_group_of[vid] for vid in checked_in_ids if vid in visit_group_of}

    sheet = CorrectionSheet(
        target_month=month,
        status="ready",
        direction="inbound",
        week_start=week_start,
        week_end=week_end,
        created_by_user_id=user_id,
    )
    db.add(sheet)
    await db.flush()

    summary: dict[str, int] = defaultdict(int)
    items: list[CorrectionSheetItem] = []
    unresolved = 0
    for c in corrections:
        pid_str = match_name(c.user_name, pindex)
        pid = UUID(pid_str) if pid_str else None
        if pid is None:
            unresolved += 1
        before, after = correction_before_after(c)

        # before 側 (CareFlow の現在地) から対象 visit を解決する。
        visit_id = None
        if pid is not None and c.action != "add":
            try:
                day = int(str(before.get("date")))
            except (TypeError, ValueError):
                day = -1
            target_date = day_to_date(day, week_start, week_end) if day > 0 else None
            start = parse_hhmm(str(before.get("start_time") or ""))
            if target_date is not None and start is not None:
                v = visit_index.get((pid, target_date, start))
                visit_id = v.id if v is not None else None

        # 既定 include (設計 §8): キャンセル/変更 = 対象 visit まで特定できたもの。
        # add = 患者と担当が名寄せ解決できたもの (コースは臨時新設で常に解決可能)。
        # 未解決は OFF で可視化 (人が判断)。
        # 非稼働患者への add 行 (Phase 2 §7-3(d)): 取り込むと「入院中なのに予定が
        # 復活」するので **自動選択しない** (人が明示的に ON にすれば apply 側で
        # skip される = 二重の蓋)。cancel/edit は残骸掃除なのでそのまま通す。
        inactive_patient = pid is not None and not is_schedulable_status(status_by_patient.get(pid))
        inactive_add = c.action == "add" and inactive_patient
        if c.action == "add":
            include = (
                pid is not None
                and not inactive_add
                and bool(match_name(str((after or {}).get("staff1") or ""), sindex))
            )
        else:
            include = c.action in ("delete", "edit", "date_change") and visit_id is not None
        # Phase 3 §3-5: 「非稼働患者に関わる行」の件数 = add (復活させない) と
        # delete (カイポケに残った残骸 = 削除候補) の合計。``_read_correction_items``
        # の ``inactive_patient`` と同じ集合を数える (表示と件数がズレない)。
        if inactive_patient and c.action in INACTIVE_FLAGGED_ACTIONS:
            summary["inactive_patient"] += 1
        # 打刻済みの訪問への delete (2026-10-01): 選択は外さない — 適用すると
        # 「取り消さずに要確認」として結果と通知に毎回残り、見落としを防げる。
        # 打刻済みの訪問を別の日へ動かす date_change も同じ扱い (適用で failed=要確認)。
        # 2 名体制は相方の打刻も見る (apply の判定と同じ集合)。
        comment = None
        _checked = visit_id is not None and (
            visit_id in checked_in_ids or visit_group_of.get(visit_id) in checked_in_groups
        )
        if c.action == "delete" and _checked:
            comment = CHECKED_IN_KEEP_DETAIL
            summary["checked_in_delete"] += 1
        elif c.action == "date_change" and _checked:
            comment = CHECKED_IN_MOVE_DETAIL
            summary["checked_in_move"] += 1
        items.append(
            CorrectionSheetItem(
                sheet_id=sheet.id,
                patient_id=pid,
                visit_id=visit_id,
                action=c.action,
                before=before,
                after=after,
                include=include,
                comment=comment,
            )
        )
        summary[c.action] += 1

    if kaipoke_csv is not None:
        from datetime import time as dt_time

        from app.models.visit_checkin import VisitCheckin
        from app.services.diff.engine import parse_csv_from_content
        from app.services.kaipoke.inbound import UNPLANNED_PROMOTE_COMMENT

        # カイポケ現況の (患者, 日付, 開始 HH:MM) → 担当1 (名寄せ済み staff_id と原文)。
        # 名寄せできない行は含めない。
        kp_slots: dict[tuple[UUID, date, dt_time], list[tuple[UUID | None, str]]] = {}
        for e in parse_csv_from_content(kaipoke_csv, "kaipoke"):
            kp_pid = match_name(e.user_name, pindex)
            kp_start = parse_hhmm(e.start_time)
            try:
                kp_date = day_to_date(int(str(e.date).strip()), week_start, week_end)
            except (TypeError, ValueError):
                kp_date = None
            if kp_pid and kp_start is not None and kp_date is not None:
                kp_sid = match_name(e.staff1_name, sindex) if e.staff1_name else None
                kp_slots.setdefault((UUID(kp_pid), kp_date, kp_start), []).append(
                    (UUID(kp_sid) if kp_sid else None, e.staff1_name)
                )
        unplanned_ids = [v.id for v in visit_index.values() if v.is_unplanned]
        checkin_staff: dict[UUID, set[UUID]] = {}
        if unplanned_ids:
            for cvid, csid in (
                await db.execute(
                    select(VisitCheckin.visit_id, VisitCheckin.staff_id).where(
                        VisitCheckin.visit_id.in_(unplanned_ids)
                    )
                )
            ).all():
                if csid is not None:
                    checkin_staff.setdefault(cvid, set()).add(csid)
        targeted = {it.visit_id for it in items if it.visit_id is not None}
        patient_name = {p.id: p.name for p in patients}
        for v in visit_index.values():
            if not v.is_unplanned or v.status == "cancelled" or v.id in targeted:
                continue
            start_hm = dt_time(v.start_time.hour, v.start_time.minute)
            # 担当の条件は apply と同じ: カイポケの担当1 が予定外訪問の担当か打刻した職員。
            ok_staff = {v.primary_staff_id, *checkin_staff.get(v.id, set())} - {None}
            match = next(
                (
                    name
                    for sid, name in kp_slots.get((v.patient_id, v.visit_date, start_hm), [])
                    if sid in ok_staff
                ),
                None,
            )
            if match is None:
                continue
            primary = _smap.get(v.primary_staff_id) if v.primary_staff_id else None
            side = {
                "user_name": patient_name.get(v.patient_id, ""),
                "date": str(v.visit_date.day),
                "start_time": start_hm.strftime("%H:%M"),
                "end_time": v.end_time.strftime("%H:%M"),
                "staff1": primary.name if primary is not None else "",
                "staff2": "",
            }
            items.append(
                CorrectionSheetItem(
                    sheet_id=sheet.id,
                    patient_id=v.patient_id,
                    visit_id=v.id,
                    action="edit",
                    before=side,
                    after={**side, "staff1": match},
                    include=True,
                    comment=UNPLANNED_PROMOTE_COMMENT,
                )
            )
            summary["unplanned_promote"] += 1

    summary["total"] = len(items)
    summary["unresolved_patient"] = unresolved
    summary["auto_selected"] = sum(1 for it in items if it.include)
    # 0 件でもキーを出す (FE が「非稼働 0 件」を表示できるように)。
    summary["inactive_patient"] = summary.get("inactive_patient", 0)
    db.add_all(items)
    return sheet, summary


@router.get(
    "/inbound-eligibility",
    response_model=InboundEligibilityRead,
    summary="対象週が取り込み可能か (時間ゲート or apply実績) を判定 (admin)",
)
async def inbound_eligibility(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: date = Query(..., alias="weekStart"),
) -> InboundEligibilityRead:
    """過去週・今週は無条件で開放 / 未来週は実apply記録が必要 (2026-07-26 PO確定)。"""
    from app.services.kaipoke.inbound import inbound_week_eligible

    eligible, job = await inbound_week_eligible(db, week_start)
    return InboundEligibilityRead(
        week_start=week_start,
        eligible=eligible,
        last_applied_at=job.completed_at if job else None,
    )


@router.get(
    "/inbound-snapshots",
    response_model=InboundSnapshotListRead,
    summary="取り込み前スナップショットの一覧 (週単位・admin)",
)
async def list_inbound_snapshots(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: date = Query(..., alias="weekStart"),
) -> InboundSnapshotListRead:
    """対象週の「取り込み前に戻す」候補 (直近 5 世代・新しい順)。"""
    from app.models.inbound_snapshot import InboundSnapshot
    from app.models.visit import Visit as _Visit
    from app.models.visit_checkin import VisitCheckin

    rows = (
        await db.scalars(
            select(InboundSnapshot)
            .where(InboundSnapshot.week_start == week_start)
            .order_by(InboundSnapshot.created_at.desc(), InboundSnapshot.id.desc())
        )
    ).all()
    has_checkins = (
        await db.scalar(
            select(VisitCheckin.id)
            .join(_Visit, _Visit.id == VisitCheckin.visit_id)
            .where(
                _Visit.visit_date >= week_start,
                _Visit.visit_date <= week_start + timedelta(days=6),
                _Visit.deleted_at.is_(None),
            )
            .limit(1)
        )
    ) is not None
    snapshots = []
    for r in rows:
        item = InboundSnapshotRead.model_validate(r)
        payload = r.payload or {}
        restored = payload.get("restored_at")
        item.restored_at = datetime.fromisoformat(restored) if restored else None
        item.copy_mode = payload.get("copy_mode")
        snapshots.append(item)
    return InboundSnapshotListRead(snapshots=snapshots, has_checkins=has_checkins)


@router.post(
    "/inbound-snapshots/{snapshot_id}/restore",
    response_model=SnapshotRestoreResultRead,
    summary="取り込み前の盤面へ復元する (admin)",
)
async def restore_inbound_snapshot(
    snapshot_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> SnapshotRestoreResultRead:
    """週を白紙化してスナップショットの盤面を書き戻す (PO 決定 2026-08-09)。

    「間違えて取り込んでも、取り込む前に戻せる」の実行部。
    打刻ガード: 打刻の付いた週は 422 (実績の紐付け先を消さない)。
    """
    from app.models.inbound_snapshot import InboundSnapshot
    from app.services.kaipoke.inbound_snapshot import (
        SnapshotRestoreBlockedError,
        restore_snapshot,
    )

    snap = await db.get(InboundSnapshot, snapshot_id)
    if snap is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="snapshot not found")
    try:
        result = await restore_snapshot(db, snap, now=datetime.now(UTC))
    except SnapshotRestoreBlockedError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await _commit_or_409(db)
    return SnapshotRestoreResultRead(
        wiped=result.wiped,
        restored=result.restored,
        courses_restored=result.courses_restored,
        courses_removed=result.courses_removed,
    )


@router.post(
    "/diff-inbound",
    response_model=DiffAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="カイポケ現況 → CareFlow の逆向き差分を計算 (read-only・admin)",
)
async def trigger_diff_inbound(
    payload: IntegrationDiffRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> DiffAccepted:
    """提供中の週にカイポケ側で入った直し込みを差分として可視化する (書込なし)。

    diff-local の逆向き: before=CareFlow / after=カイポケ現況。
    apply実績ゲートを通った週のみ許可。visit_id まで解決して inbound シートに永続化。
    """

    await _raise_if_source_job_running(db)
    from app.services.kaipoke.inbound import (
        inbound_week_eligible,
    )
    from app.services.kaipoke.local_diff import build_local_diff

    if payload.week_start is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart is required for inbound diff",
        )
    week_start = payload.week_start
    week_end = payload.week_end or (week_start + timedelta(days=6))

    # 取り込みゲート (2026-07-26 改訂): 過去週・今週は無条件開放。未来週のみ
    # 実apply記録が必要 (計画中の週を取り込む「週全滅事故」の防止)。
    eligible, _record = await inbound_week_eligible(db, week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "未来の週はまだ取り込めません (計画中の週を消してしまう事故防止のため、"
                "先に④反映を実行した週のみ取り込めます)"
            ),
        )

    job = KaipokeJob(
        job_type="fetch",
        week_start=week_start,
        params={
            "op": "diff-inbound",
            "month": payload.month,
            "week_start": week_start.isoformat(),
        },
        status="pending",
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    try:
        corrections, meta = await build_local_diff(
            db,
            month=payload.month,
            kaipoke=kaipoke,
            office_id=payload.office_id,
            week_start=week_start,
            week_end=week_end,
            direction="inbound",
            credentials=await _kaipoke_credentials(db),
            source_op="diff-inbound",
        )
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc), "body": exc.body}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        db.add(job)
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": f"inbound diff failed: {exc}"}
        await _commit_or_409(db)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="inbound diff failed"
        ) from exc

    sheet, summary = await _build_inbound_sheet(
        db,
        corrections=corrections,
        month=payload.month,
        week_start=week_start,
        week_end=week_end,
        user_id=user.id,
    )

    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {"sheet_id": str(sheet.id), "summary": dict(summary), **meta}
    await _commit_or_409(db)

    return DiffAccepted(job_id=job.id, sheet_id=sheet.id, summary=dict(summary))


def _leave_conflicts_read(conflicts) -> list[LeaveConflictRead]:
    """LeaveConflict (service) → LeaveConflictRead (schema)。dry-run のみ非空 (休み設計 §4-2)."""
    return [
        LeaveConflictRead(
            staff_id=c.staff_id,
            staff_name=c.staff_name,
            target_date=c.visit_date,
            start_time=c.start_time.strftime("%H:%M"),
            end_time=c.end_time.strftime("%H:%M"),
            leave_type=c.leave_type,
        )
        for c in conflicts
    ]


def _ng_conflicts_read(conflicts) -> list[NgConflictRead]:
    """NgConflict (service) → NgConflictRead (schema)。dry-run のみ非空。

    ⛔ NG スタッフ警告は **可視化のみ**で取込はブロックしない
    (docs/plans/patient-ng-staff-design.md §6 末尾 / §11)。
    """
    return [
        NgConflictRead(
            patient_id=c.patient_id,
            patient_name=c.patient_name,
            staff_id=c.staff_id,
            staff_name=c.staff_name,
            target_date=c.target_date,
            weekday=c.weekday,
            course_code=c.course_code,
        )
        for c in conflicts
    ]


@router.post(
    "/apply-inbound",
    response_model=InboundApplyResult,
    summary="inbound シートを CareFlow visits へ適用 (キャンセル/時刻変更・admin)",
)
async def trigger_apply_inbound(
    payload: InboundApplyRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> InboundApplyResult:
    """カイポケ側の直し込みを CareFlow の予定表へ書き写す (同期・ローカル・RPA不使用)。

    dry_run=True (既定) は一切書き込まず予定される結果だけ返す。
    実適用はキャンセル (status='cancelled') と時刻/日付変更 (source='manual_week') のみ。
    days 指定で曜日チップの複数選択 — 在圏は **before 側 (らく助の現在地) が
    その日にあること** で判定する。選択外の日に居る訪問は、カイポケ側でその日へ
    移ってくる date_change であっても動かさない (2026-09-11 レビュー指摘:
    「選んだ日だけを直す」操作で選択外が動くのは驚き最小の原則に反する。
    後段の置換が無いので落としても訪問が消えることは無い)。
    """
    from app.services.kaipoke.inbound import apply_inbound_items

    sheet = await db.scalar(
        select(CorrectionSheet)
        .where(CorrectionSheet.id == payload.sheet_id)
        .options(selectinload(CorrectionSheet.items))
        # applied チェックの TOCTOU (同時2リクエストの二重適用) を行ロックで防ぐ。
        .with_for_update(of=CorrectionSheet)
    )
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sheet not found")
    if sheet.direction != "inbound":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="outbound sheet must be applied via /integrations/apply",
        )
    _raise_if_manual_csv_sheet(sheet.origin)
    if sheet.status == "applied":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="sheet already applied")
    if sheet.week_start is None or sheet.week_end is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="sheet has no week range"
        )

    selected = [it for it in sheet.items if it.include]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No items selected (include=true)",
        )

    now = datetime.now(UTC)
    if not payload.dry_run:
        # 取り込み前スナップショット (PO 決定 2026-08-09: 「取り込み前に戻す」用)。
        # 取り込みと同一トランザクション = 適用が失敗すれば残らない。
        from app.services.kaipoke.inbound_snapshot import snapshot_week

        await snapshot_week(db, sheet.week_start, kind="diff", user_id=user.id)
    summary = await apply_inbound_items(
        db,
        items=selected,
        week_start=sheet.week_start,
        week_end=sheet.week_end,
        days=payload.days,
        dry_run=payload.dry_run,
        now=now,
    )

    job_id: UUID | None = None
    if payload.dry_run:
        # dry-run は mutate しない (apply_inbound_items も no-write)。明示 rollback。
        await db.rollback()
    else:
        # 同期・ローカル適用のためジョブは即 completed で監査記録する。
        job = KaipokeJob(
            job_type="fetch",
            week_start=sheet.week_start,
            params={
                "op": "apply-inbound",
                "sheet_id": str(sheet.id),
                "week_start": sheet.week_start.isoformat(),
                "days": [d.isoformat() for d in payload.days] if payload.days else None,
            },
            status="completed",
            started_at=now,
            completed_at=now,
            created_by_user_id=user.id,
        )
        from app.services.kaipoke.sync_report_items import (
            build_report_meta,
            row_content_from_inbound_result,
            write_job_items,
        )

        job.result_summary = {
            **{k: v for k, v in summary.as_dict().items() if k != "results"},
            "report_meta": build_report_meta("apply-inbound", user=user),
        }
        db.add(job)
        await db.flush()
        # 連携結果レポートの明細 (設計 §2): results はレスポンスにしか残らないため
        # ここで行単位に保存する。before/after は元の sheet item から引く。
        _by_id = {str(it.id): it for it in selected}
        await write_job_items(
            db,
            job.id,
            [
                row_content_from_inbound_result(r, _by_id.get(str(r.item_id)))
                for r in summary.results
            ],
        )
        sheet.status = "applied"
        # 今日の同期の基準を、取り込んだ訪問の姿に進める (同じトランザクション・§4-3 Q7)。
        from app.services.kaipoke.daily_sync.advance import advance_visits, applied_visit_ids

        await advance_visits(db, applied_visit_ids(summary.results), now=now)
        # 失敗を含む決着は恒久通知も残す (実行者以外の管理者への周知・監査)。
        # 同期実行のため実行者は画面で結果を見るが、outbound apply と同じ基盤に揃える。
        # 打刻済みのため取消/移動を見送った item (2026-10-01) は「失敗」と分けて数える
        # (smart-apply の通知と同じ数え方)。
        from app.services.kaipoke.inbound import CHECKED_IN_REASON

        n_kept = sum(1 for r in summary.results if r.reason == CHECKED_IN_REASON)
        n_failed = summary.failed - n_kept
        if summary.failed > 0:
            from app.services.checkin.notify import (
                _active_admin_manager_users,
                _create_idempotent,
            )

            _parts = [f"失敗{n_failed}件"] if n_failed else []
            if n_kept:
                _parts.append(f"打刻済みのため見送り{n_kept}件")
            users = await _active_admin_manager_users(db)
            await _create_idempotent(
                db,
                users=users,
                type_="kaipoke_import_result",
                reference_type="kaipoke_import",
                reference_id=job.id,
                title=f"カイポケ取り込みに要確認（{'・'.join(_parts)}）",
                body=(
                    f"{sheet.target_month} 週 {sheet.week_start.isoformat()} の取り込みで "
                    f"{'・'.join(_parts)}があります。カイポケ連携画面で内訳を確認してください。"
                ),
            )
        await _commit_or_409(db)
        job_id = job.id

    return InboundApplyResult(
        job_id=job_id,
        dry_run=payload.dry_run,
        cancelled=summary.cancelled,
        updated=summary.updated,
        added=summary.added,
        skipped=summary.skipped,
        failed=summary.failed,
        results=[InboundItemResultRead(**r.__dict__) for r in summary.results],
        ng_conflicts=_ng_conflicts_read(summary.ng_conflicts),
        leave_conflicts=_leave_conflicts_read(summary.leave_conflicts),
    )


@router.get(
    "/jobs/{job_id}",
    response_model=KaipokeJobRead,
    summary="Get a Kaipoke job (alias of /kaipoke/jobs/{id}) (admin)",
)
async def get_integration_job(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> KaipokeJobRead:
    job = await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job_id).options(selectinload(KaipokeJob.items))
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return _labeled_job_read(job)


@router.post(
    "/jobs/{job_id}/stop",
    response_model=KaipokeJobRead,
    summary="Stop a running kaipoke job (admin)",
)
async def stop_integration_job(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> KaipokeJobRead:
    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == job_id))
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if job.status not in {"pending", "running"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot stop job in status '{job.status}'",
        )

    # kaipoke-api is single-slot: /api/stop halts the one running task (no id).
    # Best-effort — we still mark the DB job cancelled even if the call fails.
    # 段階 0 の取り直し・休みの送信 (SOURCE_OPS) が動いている間に別のジョブを止めると、
    # RPA で動いているのはそちらの 1 本なので、それを止めてしまう。DB の状態だけ変える。
    from app.services.kaipoke.sources import SOURCE_OPS, active_rpa_jobs

    own_op = (job.params or {}).get("op")
    source_running = own_op not in SOURCE_OPS and any(
        (other.params or {}).get("op") in SOURCE_OPS
        for other in await active_rpa_jobs(db, exclude_job_id=job.id)
    )
    if not source_running:
        try:
            await kaipoke.stop()
        except KaipokeApiError:
            pass

    job.status = "cancelled"
    job.completed_at = datetime.now(UTC)
    await _commit_or_409(db)

    refreshed = await db.scalar(
        select(KaipokeJob).where(KaipokeJob.id == job_id).options(selectinload(KaipokeJob.items))
    )
    assert refreshed is not None
    return KaipokeJobRead.model_validate(refreshed, from_attributes=True)


@router.get(
    "/jobs",
    response_model=Paginated[KaipokeJobRead],
    summary="List recent integration jobs (admin)",
)
async def list_integration_jobs(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Paginated[KaipokeJobRead]:
    rows = (
        await db.scalars(
            select(KaipokeJob)
            .options(selectinload(KaipokeJob.items))
            .order_by(KaipokeJob.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    total = (await db.scalar(select(func.count()).select_from(KaipokeJob))) or 0
    return Paginated[KaipokeJobRead](
        items=[_labeled_job_read(r) for r in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/job-items/{item_id}",
    response_model=dict,
    summary="Patch a KaipokeJobItem (manuallyHandled / comment) (admin)",
)
async def patch_job_item(
    item_id: UUID,
    payload: JobItemPatch,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict[str, Any]:
    item = await db.scalar(select(KaipokeJobItem).where(KaipokeJobItem.id == item_id))
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    content = dict(item.content or {})
    if payload.manually_handled is not None:
        content["manually_handled"] = payload.manually_handled
    if payload.comment is not None:
        content["comment"] = payload.comment
    item.content = content
    await _commit_or_409(db)
    return {
        "id": str(item.id),
        "content": item.content,
        "status": item.status,
    }


# --- Wave 4-A: correction sheets / items (Phase C) -------------------------


async def _read_correction_items(
    db: AsyncSession,
    rows: Sequence[CorrectionSheetItem],
) -> list[CorrectionItemRead]:
    """行を ``CorrectionItemRead`` にし、患者ステータス (Phase 2) を補完する.

    ``patient_status`` / ``inactive_patient`` は DB 列ではなく **読み出し時に
    patients から引く** (取込シートは長生きするので、保存時点の状態を焼き付けると
    「その後入院した」患者を見落とす)。

    ``inactive_patient`` = 「非稼働患者に関わる行」の印 (Phase 3 §3-5)。
    意味は **シートの向き (direction) と action** で決まる。どれも FE の同じバッジで
    見えるが、人が取るべき行動は逆になるので混同しないこと:

    * ``inbound`` (カイポケ → らく助)
        - ``add``    — 取り込むと「入院中なのに予定が復活」する行。自動選択せず、
          適用側でも skip する (二重の蓋)。
        - ``delete`` — らく助にだけ残っている非稼働患者の行 = **らく助側を取消**
          すべき残骸。通してよい (むしろ通したい) 行。
    * ``outbound`` (らく助 → カイポケ)
        - ``delete`` — カイポケに残った非稼働患者の行 = **カイポケ側の削除候補**。
          ⇧送信でそのまま消せる。

    ``edit`` / ``date_change`` は「残骸を直す」行なので印を付けない (人の判断を
    迷わせない)。印が変えるのは表示だけで、``include`` や適用の挙動は不変。
    """
    reads = [CorrectionItemRead.model_validate(r, from_attributes=True) for r in rows]
    # 請求区分変更 (正看⇄准看) の印。DB 列ではなく before/after に載せて運んでいる
    # (correction_before_after) ので、読み出しのここで写す。
    for read, row in zip(reads, rows, strict=True):
        read.grade_change = item_grade_change(row.before, row.after)
        read.service_type_from = item_service_type_from(row.before, row.after)
    pids = {r.patient_id for r in reads if r.patient_id is not None}
    if not pids:
        return reads
    status_rows = (
        await db.execute(select(Patient.id, Patient.status).where(Patient.id.in_(pids)))
    ).all()
    status_by_id = {pid: st for pid, st in status_rows}
    for read in reads:
        if read.patient_id is None:
            continue
        st = status_by_id.get(read.patient_id)
        read.patient_status = st
        read.inactive_patient = (
            read.action in INACTIVE_FLAGGED_ACTIONS and not is_schedulable_status(st)
        )
    return reads


async def _mark_send_blocks(
    db: AsyncSession,
    reads: Sequence[CorrectionItemRead],
    all_rows: Sequence[CorrectionSheetItem],
    *,
    direction: str,
) -> None:
    """送れない印 (apply と同じ判定) を付ける。

    ペアの道連れがあるので **シート全体の行** (``all_rows``) で決める
    (一部の行だけで見ると、相方の add が外にあるとき delete に印が付かない)。
    """
    from app.services.kaipoke.rpa_capability import (
        rpa_unsupported_item_ids,
        unassigned_item_ids,
    )

    rpa_skip = rpa_unsupported_item_ids(all_rows)
    unassigned_skip = unassigned_item_ids(all_rows)
    for read in reads:
        read.rpa_unsupported = read.id in rpa_skip
        read.unassigned = read.id in unassigned_skip
    # 取り込みのシートは after がカイポケの姿なので、登録の抜けは送信のシートだけで見る。
    if direction != "outbound":
        return
    from app.services.kaipoke.send_check import blocked_item_codes, load_masters

    blocked = blocked_item_codes(all_rows, await load_masters(db))
    for read in reads:
        read.blocked_code = blocked.get(read.id)


@router.get(
    "/correction-sheets/latest",
    response_model=CorrectionSheetRead,
    summary="Get the latest correction sheet for a month (admin)",
)
async def get_latest_correction_sheet(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None,
) -> CorrectionSheetRead:
    stmt = select(CorrectionSheet).options(selectinload(CorrectionSheet.items))
    if month:
        stmt = stmt.where(CorrectionSheet.target_month == month)
    stmt = stmt.order_by(CorrectionSheet.created_at.desc()).limit(1)
    sheet = await db.scalar(stmt)
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No sheet found")
    out = CorrectionSheetRead.model_validate(sheet, from_attributes=True)
    # Phase 2: 患者ステータスを読み出し時に補完する (items も同じ形で返す)。
    out.items = await _read_correction_items(db, list(sheet.items))
    await _mark_send_blocks(db, out.items, list(sheet.items), direction=sheet.direction)
    return out


@router.get(
    "/correction-sheets/{sheet_id}/items",
    response_model=Paginated[CorrectionItemRead],
    summary="List correction items in a sheet (admin)",
)
async def list_correction_items(
    sheet_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    type: Annotated[str | None, Query(description="Filter by action")] = None,
    include: Annotated[bool | None, Query(description="Filter by include flag")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Paginated[CorrectionItemRead]:
    sheet = await db.scalar(select(CorrectionSheet).where(CorrectionSheet.id == sheet_id))
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sheet not found")

    conditions = [CorrectionSheetItem.sheet_id == sheet_id]
    if type is not None:
        conditions.append(CorrectionSheetItem.action == type)
    if include is not None:
        conditions.append(CorrectionSheetItem.include == include)

    base = select(CorrectionSheetItem).where(and_(*conditions))
    count_stmt = select(func.count()).select_from(CorrectionSheetItem).where(and_(*conditions))
    rows = (
        await db.scalars(
            base.order_by(CorrectionSheetItem.created_at.asc()).limit(limit).offset(offset)
        )
    ).all()
    total = (await db.scalar(count_stmt)) or 0
    reads = await _read_correction_items(db, rows)
    # 絞り込みなしで全行が 1 ページに収まったときは、読んだ行をそのまま使う。
    if type is None and include is None and offset == 0 and len(rows) == total:
        all_rows = rows
    else:
        all_rows = (
            await db.scalars(
                select(CorrectionSheetItem).where(CorrectionSheetItem.sheet_id == sheet_id)
            )
        ).all()
    await _mark_send_blocks(db, reads, all_rows, direction=sheet.direction)
    return Paginated[CorrectionItemRead](
        items=reads,
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/correction-items/{item_id}",
    response_model=CorrectionItemRead,
    summary="Update a single correction item (admin)",
)
async def update_correction_item(
    item_id: UUID,
    payload: CorrectionItemUpdate,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> CorrectionItemRead:
    item = await db.scalar(select(CorrectionSheetItem).where(CorrectionSheetItem.id == item_id))
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if payload.include is not None:
        item.include = payload.include
    if payload.comment is not None:
        item.comment = payload.comment
    await _commit_or_409(db)
    # commit で ORM オブジェクトが expire するため、属性アクセスの前に明示 refresh
    # する (非同期セッションでは lazy な再読込が MissingGreenlet になる)。
    await db.refresh(item)
    read = (await _read_correction_items(db, [item]))[0]
    all_rows = (
        await db.scalars(
            select(CorrectionSheetItem).where(CorrectionSheetItem.sheet_id == item.sheet_id)
        )
    ).all()
    sheet = await db.get(CorrectionSheet, item.sheet_id)
    await _mark_send_blocks(db, [read], all_rows, direction=sheet.direction)
    return read


@router.post(
    "/correction-sheets/{sheet_id}/items/bulk",
    response_model=dict,
    summary="Bulk patch correction items (admin)",
)
async def bulk_update_correction_items(
    sheet_id: UUID,
    payload: CorrectionBulkSelect,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict[str, Any]:
    sheet = await db.scalar(select(CorrectionSheet).where(CorrectionSheet.id == sheet_id))
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sheet not found")
    if not payload.ids:
        return {"updated": 0}

    values: dict[str, Any] = {}
    if payload.patch.include is not None:
        values["include"] = payload.patch.include
    if payload.patch.comment is not None:
        values["comment"] = payload.patch.comment
    if not values:
        return {"updated": 0}

    stmt = (
        update(CorrectionSheetItem)
        .where(
            CorrectionSheetItem.sheet_id == sheet_id,
            CorrectionSheetItem.id.in_(payload.ids),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    res = await db.execute(stmt)
    await _commit_or_409(db)
    return {"updated": int(res.rowcount or 0)}


# --- 週空間「今週の運転席」Phase E: ●未送信 / ⇧上書き ------------------------
# 正典 = docs/plans/week-cockpit-design.md §2-4 / §2-5。


_REVERSE_ACTION = {"add": "delete", "delete": "add"}


def _apply_grade_change_to_reversed(
    action: str, before: dict[str, Any], after: dict[str, Any]
) -> None:
    """⇧上書き (反転シート) の 1 行に請求区分変更の印を立てる (M1)。

    反転後の ``before`` = カイポケの姿 / ``after`` = らく助の姿。両者のサービス内容
    の請求区分 (正看/准看) が食い違うなら、送るべきは **らく助側の値** であり、
    カイポケの編集ダイアログでは直せないので RPA に「削除 → 再追加」を指示する
    印 (``grade_change``) が要る — 差分エンジン (outbound) と同じ扱いに揃える。

    ``add`` / ``delete`` には立てない (行ごと作る/消すのでサービス内容は add 側の
    値がそのまま使われる)。両辞書を **その場で** 書き換える。

    RPA がサービス内容の分岐に未対応のあいだ (``kaipoke_rpa_service_branch_enabled
    = False``) は何もしない — 印を立てても RPA は既定値 (精神科 × 看護師等) で
    再追加するだけで、差分エンジン (outbound) 側の門と同じ扱いに揃える。
    """
    from app.services.kaipoke.rpa_capability import service_branch_enabled

    if not service_branch_enabled():
        return
    if action not in ("edit", "date_change"):
        return
    cur_svc = str(before.get("service_type") or "")
    opt_svc = str(after.get("service_type") or "")
    cur_grade = service_grade(cur_svc)
    opt_grade = service_grade(opt_svc)
    if cur_grade is None or opt_grade is None or cur_grade == opt_grade:
        return
    # 送る値はらく助側 = after に入れる (``item_to_kaipoke_correction`` は after を
    # 優先して service_type を拾う)。**before はカイポケ現況のまま残す** — 監査で
    # 「何がどう変わるのか」を読む値なので、送信用の値で塗り潰さない。
    # 変更前の値は service_type_from にも入れる = 再追加に失敗しても RPA が戻せる。
    after["service_type"] = opt_svc
    before["grade_change"] = True
    after["grade_change"] = True
    before["service_type_from"] = cur_svc
    after["service_type_from"] = cur_svc


# ●未送信の cached シートを掃除するとき、消してはいけないシート状態。
# applied/applying = 送信の記録そのもの / partial = 一部だけ送った記録。
_UNSENT_KEEP_STATUSES = ("applied", "applying", "partial", "failed")


async def _unsent_events(db, week_start: date) -> list[UnsentEventRead]:
    """当該週の「まだカイポケに無いイベント」(week-cockpit §1 D3)。

    判定は ``events_outbound.build_outbound_plan`` に委ねる — 送信可否
    (source が manual/fixed か・cancelled_at・日曜除外・職員内部IDの有無) の
    判断を 2 箇所に書くと、バーの「未送信 N 件」と実際に送れる件数がずれる。
    ここは ``sendable=True`` の行だけを拾う薄い変換に徹する。
    """
    from app.services.kaipoke.events_outbound import build_outbound_plan

    plan = await build_outbound_plan(db, week_start)
    return [
        UnsentEventRead(
            id=i.event_id,
            staff_id=i.staff_id,
            staff_name=i.staff_name,
            date=i.target_date,
            start_time=i.start,
            end_time=i.end,
            title=i.title,
            kind="add",
        )
        for i in plan.items
        if i.sendable
    ]


@router.post(
    "/unsent-summary",
    response_model=UnsentSummaryRead,
    summary="●未送信: 保存済み現況CSVとのローカル差分 (RPA を呼ばない・admin)",
)
async def unsent_summary(
    payload: UnsentSummaryRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> UnsentSummaryRead:
    """らく助側の変更のうち、まだカイポケへ送っていないものを **即座に** 返す。

    🔄突合 (RPA export ~50s) と違い、最後に保存した現況CSV
    (``kaipoke_csv_snapshots``) を ``build_local_diff(current_csv=...)`` に流し込む
    純粋なローカル計算 = 秒で返る。**kaipoke クライアントには一切触れない**
    (依存も注入しない = 構造的に呼べない・week-cockpit 受け入れ基準)。

    保存CSVが無ければ ``snapshot=null, items=[]`` (FE は「🔄突合してください」)。
    イベントは現況CSVに依存しない (source/external_id で判定できる) ので常に返す。

    **月跨ぎ週はフェイルクローズ** する。カイポケ export も差分エンジンも月単位で、
    CSV の日付列は「日」(1-31) しか持たない。7/27〜8/2 のような週では片方の月の
    行しか現況に無く、もう片方の月の訪問がまるごと「未送信(add)」に化ける。
    嘘の未送信を出すくらいなら出さない、という判断 (items=[] + warnings)。

    TODO(Phase E 後続): 月跨ぎ週も出せるようにする。両月ぶんの snapshot を
    それぞれ ``build_local_diff`` に通し (月2回実行)、日→実日付の解決を月ごとに
    行ってから items をマージすればよい。まずは誤情報を出さないことを優先する。
    """
    from app.models.patient import Patient
    from app.models.special_visit import MARK_STATUS_PLACED, SpecialVisitMark
    from app.models.visit import VISIT_STATUS_PLANNED, Visit
    from app.services.kaipoke.csv_snapshot import get_latest
    from app.services.kaipoke.local_diff import build_local_diff, correction_before_after
    from app.services.kaipoke.name_match import build_name_index, match_name
    from app.services.kaipoke.rpa_capability import rpa_unsupported_item_ids, unassigned_item_ids
    from app.services.kaipoke.send_check import (
        SendRow,
        blocked_item_codes,
        build_send_check,
        load_masters,
    )
    from app.services.patient_status_sync import PATIENT_STATUS_ACTIVE

    week_start = payload.week_start
    if week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    week_end = week_start + timedelta(days=6)
    month = f"{week_start.year:04d}-{week_start.month:02d}"

    events = await _unsent_events(db, week_start)
    today = jst_today()
    # カイポケから消す控え (まだ消す) の件数。帯では送らず、件数だけ別の行で出す。
    from app.services.kaipoke.events_delete import count_active_deletes

    pending_delete_count = await count_active_deletes(db, week_start)

    def _events_only(warnings: list[str]) -> UnsentSummaryRead:
        return UnsentSummaryRead(
            week_start=week_start,
            snapshot=None,
            sheet_id=None,
            items=[],
            events=events,
            sendable_count=sum(1 for e in events if e.date > today),
            past_count=sum(1 for e in events if e.date <= today),
            # イベントはサービス内容を持たない = RPA 未対応ガードの対象外。
            rpa_unsupported_count=0,
            # イベントは職員に紐づく = 担当なしになりようがない。
            unassigned_count=0,
            # 現況CSVが無い / 月跨ぎ = 未送信そのものが出せない状態。残骸の点検も
            # 「カイポケ現況と突き合わせた上で」意味を持つので 0 のまま返す
            # (既定値。数字だけ独り歩きさせない)。
            warnings=warnings,
            pending_delete_count=pending_delete_count,
        )

    if week_end.month != week_start.month:
        return _events_only(
            ["月をまたぐ週の未送信は判定できません。🔄突合でカイポケ現況を確認してください"]
        )

    snapshot = await get_latest(db, month=month, week_start=week_start)
    if snapshot is None:
        return _events_only([])

    # 残骸 (Phase 3 §3-5): 対象週に **まだ planned で残っている** 非稼働患者の訪問数。
    # Phase 1 の連動が効いていれば 0 で、> 0 は取りこぼしのサイン。
    #
    # 数えるものを絞る理由 (レビュー決定):
    #   * ``visit_date >= 今日`` — 過去日は実績。連動は当日以降しか触らないので、
    #     過去を数えると永久に 0 にならないアラームになる。
    #   * ⭐ 配置 (``special_visit_marks.placed_visit_id``) は除外 — PO が「特別訪問
    #     週間は残す」と選んだケースがそのまま残骸として鳴り続けるのを防ぐ。
    #     判定式は Phase 1 (``patient_status_sync``) の placed 判定と同一。
    #   * 拠点スコープ — 現況CSVが拠点で絞られているなら残骸も同じ範囲で数える
    #     (「見ている範囲」と「数えている範囲」を一致させる)。
    # 1 クエリだけ (件数のみ・行は引かない)。
    placed_visit_ids = select(SpecialVisitMark.placed_visit_id).where(
        SpecialVisitMark.status == MARK_STATUS_PLACED,
        SpecialVisitMark.placed_visit_id.is_not(None),
    )
    residue_stmt = (
        select(func.count())
        .select_from(Visit)
        .join(Patient, Patient.id == Visit.patient_id)
        .where(
            Visit.deleted_at.is_(None),
            Visit.status == VISIT_STATUS_PLANNED,
            Visit.visit_date >= max(week_start, today),
            Visit.visit_date <= week_end,
            Visit.id.not_in(placed_visit_ids),
            Patient.deleted_at.is_(None),
            Patient.status != PATIENT_STATUS_ACTIVE,
        )
    )
    if snapshot.office_id is not None:
        residue_stmt = residue_stmt.where(Patient.primary_office_id == snapshot.office_id)
    inactive_residue = int((await db.scalar(residue_stmt)) or 0)

    corrections, _meta = await build_local_diff(
        db,
        month=month,
        # kaipoke は渡さない — current_csv 注入経路のみを通る (RPA 不使用の担保)。
        office_id=snapshot.office_id,
        week_start=week_start,
        week_end=week_end,
        direction="outbound",
        current_csv=snapshot.csv_text,
    )

    # 同じ週の 'cached' シートは 1 枚だけ残す (未送信は毎回再計算されるため、
    # 掃除しないと同期バーを開くたびにシートが増える)。ただし**送信の記録を
    # 持つシートは消さない**: applied/applying/partial/failed、および
    # include=False の item を 1 件でも持つシート (= 部分送信済みの証跡)。
    stale_candidates = (
        await db.scalars(
            select(CorrectionSheet)
            .where(
                CorrectionSheet.direction == "outbound",
                CorrectionSheet.origin == "cached",
                CorrectionSheet.week_start == week_start,
                CorrectionSheet.status.not_in(_UNSENT_KEEP_STATUSES),
            )
            .options(selectinload(CorrectionSheet.items))
        )
    ).all()
    stale_ids = [sh.id for sh in stale_candidates if all(it.include for it in sh.items)]
    if stale_ids:
        await db.execute(
            delete(CorrectionSheetItem).where(CorrectionSheetItem.sheet_id.in_(stale_ids))
        )
        await db.execute(delete(CorrectionSheet).where(CorrectionSheet.id.in_(stale_ids)))

    items_read: list[UnsentItemRead] = []
    inactive_groups: list[InactiveGroup] = []
    sheet_id: UUID | None = None
    send_masters = await load_masters(db)
    send_rows: list[SendRow] = []
    if corrections:
        # 名寄せ (id→氏名) と 非稼働まとめ (§3-5) の両方をこの 1 クエリで賄う。
        # ORM エンティティは要らないので列だけ引く (全患者ぶんの hydrate を避ける)。
        patients = (
            await db.execute(
                select(Patient.id, Patient.name, Patient.status).where(Patient.deleted_at.is_(None))
            )
        ).all()
        pindex = build_name_index({str(pid): pname for pid, pname, _st in patients})
        patient_by_id = {pid: (pname, pstatus) for pid, pname, pstatus in patients}

        sheet = CorrectionSheet(
            target_month=month,
            status="ready",
            direction="outbound",
            origin="cached",
            week_start=week_start,
            week_end=week_end,
            created_by_user_id=user.id,
        )
        db.add(sheet)
        await db.flush()

        rows: list[CorrectionSheetItem] = []
        for c in corrections:
            pid_str = match_name(c.user_name, pindex)
            before, after = correction_before_after(c)
            rows.append(
                CorrectionSheetItem(
                    sheet_id=sheet.id,
                    patient_id=UUID(pid_str) if pid_str else None,
                    visit_id=None,
                    action=c.action,
                    before=before,
                    after=after,
                    include=True,
                )
            )
        db.add_all(rows)
        await db.flush()
        sheet_id = sheet.id
        # apply と **同じ関数** で判定する = バーの「送れる」と実際に送れる件数が
        # ずれない (過去日ガードと同じ設計)。ペアの delete にもフラグが立つので、
        # FE は自前でサービス内容を見ずにこのフラグへ従えばよい。
        rpa_skip_ids = rpa_unsupported_item_ids(rows)
        # 担当なし (職員1が空/'-') も apply と同じ関数で判定する。
        unassigned_ids = unassigned_item_ids(rows)
        # 登録の抜けも apply と同じ関数で判定する。
        incomplete = blocked_item_codes(rows, send_masters)
        for r in rows:
            base = CorrectionItemRead.model_validate(r).model_dump()
            # 患者ステータス (Phase 3 §3-5) は ``_read_correction_items`` と **同じ規則**
            # でここでも載せる。未送信の行だけ印が付かないと、同じ delete 行がシート
            # 一覧では「入院中」バッジ付き・同期バーでは無印という食い違いになる。
            # status は既にロード済みの patient_by_id から引く (追加クエリ無し)。
            row_status = (
                patient_by_id.get(r.patient_id, (None, None))[1]
                if r.patient_id is not None
                else None
            )
            base["patient_status"] = row_status
            base["inactive_patient"] = (
                r.patient_id is not None
                and r.action in INACTIVE_FLAGGED_ACTIONS
                and not is_schedulable_status(row_status)
            )
            # 請求区分変更の印も ``_read_correction_items`` と同じ helper で載せる
            # (シート一覧と同期バーで同じ行に同じ印が付く)。
            base["grade_change"] = item_grade_change(r.before, r.after)
            base["service_type_from"] = item_service_type_from(r.before, r.after)
            # 送れない印は CorrectionItemRead にもある (シート一覧と同じ名前) ので上書きする。
            base["rpa_unsupported"] = r.id in rpa_skip_ids
            base["unassigned"] = r.id in unassigned_ids
            base["blocked_code"] = incomplete.get(r.id)
            date_iso = resolve_item_date(r.action, r.before, r.after, week_start)
            items_read.append(UnsentItemRead(**base, date_iso=date_iso))
            if not (
                r.id in rpa_skip_ids
                or r.id in unassigned_ids
                or (date_iso is not None and date_iso <= today)
            ):
                after_date = resolve_item_date("add", r.before, r.after, week_start)
                send_rows.append(SendRow(r, after_date, r.id in incomplete))

        # 「◯◯様 入院中の取消 N 件」(§3-5)。未送信 **delete** のうち、らく助側の
        # 患者が非稼働のものを患者単位で束ねる。``count`` は総数、``sendable_count``
        # は今すぐ送れる分 (日付 > 当日 JST = トップレベルの sendable と同じ規則)。
        # 並びは「送れる件数が多い順」→ 総数 → 氏名で決定的に。
        counts_by_pid: dict[UUID, int] = {}
        sendable_by_pid: dict[UUID, int] = {}
        for it in items_read:
            if it.action != "delete" or it.patient_id is None:
                continue
            p = patient_by_id.get(it.patient_id)
            if p is None or is_schedulable_status(p[1]):
                continue
            counts_by_pid[it.patient_id] = counts_by_pid.get(it.patient_id, 0) + 1
            if it.date_iso is not None and it.date_iso > today:
                sendable_by_pid[it.patient_id] = sendable_by_pid.get(it.patient_id, 0) + 1
        inactive_groups = [
            InactiveGroup(
                patient_id=str(pid),
                patient_name=patient_by_id[pid][0],
                status=patient_by_id[pid][1],
                status_label=status_label(patient_by_id[pid][1]),
                count=n,
                sendable_count=sendable_by_pid.get(pid, 0),
            )
            for pid, n in sorted(
                counts_by_pid.items(),
                key=lambda kv: (
                    -sendable_by_pid.get(kv[0], 0),
                    -kv[1],
                    patient_by_id[kv[0]][0],
                    str(kv[0]),
                ),
            )
        ]

    # 送信の前の確認。控えの職種の空きは差分に出ないので、違いが無い週でも見る。
    week_days = [week_start + timedelta(days=i) for i in range(7)]
    send_check = await build_send_check(
        db,
        send_masters,
        send_rows,
        today=today,
        snapshots=[(snapshot.csv_text, {d.day: d for d in week_days if d > today})],
    )
    incomplete_count = sum(1 for r in send_rows if r.blocked)

    await _commit_or_409(db)

    due: list[date | None] = [it.date_iso for it in items_read] + [e.date for e in events]
    past_count = sum(1 for d in due if d is not None and d <= today)
    # RPA 未対応は「過去日ではないのに送れない」件数だけ数える (二重計上の回避)。
    rpa_unsupported_count = sum(
        1
        for it in items_read
        if it.rpa_unsupported and not (it.date_iso is not None and it.date_iso <= today)
    )
    # 担当なしも「過去日でも RPA 未対応でもないのに送れない」件数だけ数える
    # (past / rpa_unsupported と足し合わせても sendable が負にならないように)。
    unassigned_count = sum(
        1
        for it in items_read
        if it.unassigned
        and not it.rpa_unsupported
        and not (it.date_iso is not None and it.date_iso <= today)
    )
    # 送信対象から黙って外したことに気付けるよう admin へお知らせを 1 通落とす
    # (週 × 件数で冪等 = 同期バーを開くたびに増えない・§3-2)。通知の失敗で
    # 未送信の表示そのものを落とさない (ベストエフォート)。
    if rpa_unsupported_count > 0:
        from app.services.kaipoke.rpa_unsupported_notify import (
            notify_rpa_unsupported_candidates,
        )

        try:
            if await notify_rpa_unsupported_candidates(
                db, week_start=week_start, count=rpa_unsupported_count
            ):
                await db.commit()
        except Exception as exc:  # pragma: no cover (防御)
            await db.rollback()
            logger.warning("unsent-summary: RPA未対応通知の作成に失敗 (無視): %r", exc)

    # 担当なしも同じ作法でお知らせを 1 通。⇧上書き/連携ページの「全件送る」は
    # BE が黙って外すため、画面上は「送れる 0 件」で平穏に見えてしまう。
    if unassigned_count > 0:
        from app.services.kaipoke.rpa_unsupported_notify import notify_unassigned_candidates

        try:
            if await notify_unassigned_candidates(
                db, week_start=week_start, count=unassigned_count
            ):
                await db.commit()
        except Exception as exc:  # pragma: no cover (防御)
            await db.rollback()
            logger.warning("unsent-summary: 担当なし通知の作成に失敗 (無視): %r", exc)

    return UnsentSummaryRead(
        week_start=week_start,
        snapshot=UnsentSnapshotRead(
            fetched_at=snapshot.fetched_at, month=snapshot.month, row_count=snapshot.row_count
        ),
        sheet_id=sheet_id,
        items=items_read,
        events=events,
        sendable_count=(
            len(due) - past_count - rpa_unsupported_count - unassigned_count - incomplete_count
        ),
        past_count=past_count,
        rpa_unsupported_count=rpa_unsupported_count,
        unassigned_count=unassigned_count,
        incomplete_count=incomplete_count,
        send_check=send_check,
        inactive_groups=inactive_groups,
        inactive_residue=inactive_residue,
        warnings=[],
        pending_delete_count=pending_delete_count,
    )


# --- 月をまとめて送る (連携の画面の段階 2・設計 renkei-page-redesign §15) -------------------
# 中は ``services/kaipoke/month_send.py``。週ごとに上の ``diff-local`` → ``apply(month)`` を呼ぶ。

_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


class MonthSendStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str = Field(pattern=_MONTH_PATTERN)
    #: now = すぐ送る / tonight = 今夜 22 時に送る。
    mode: Literal["now", "tonight"] = "now"


class MonthSendRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["now", "tonight"] = "now"


def _month_send_raise(exc: Exception) -> None:
    from app.services.kaipoke.month_send import MonthSendError

    if isinstance(exc, MonthSendError):
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    raise exc


async def _month_send_started(
    db: AsyncSession,
    run: Any,
    background: BackgroundTasks,
    kaipoke: KaipokeClient,
) -> dict[str, Any]:
    from app.services.kaipoke import month_send as ms

    if run.state == "running":
        background.add_task(ms.run_month_send_job, run_id=run.id, client=kaipoke)
    return await ms.overview(db, run.month)


@router.get("/month-send", summary="月をまとめて送る: いまの 1 回・その月の最後の 1 回 (admin)")
async def get_month_send(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[str, Query(pattern=_MONTH_PATTERN)],
) -> dict[str, Any]:
    """画面を開き直しても同じ姿を出す (DB だけを読む・カイポケは読まない)。"""
    from app.services.kaipoke import month_send as ms

    return await ms.overview(db, month)


@router.post(
    "/month-send/start",
    status_code=status.HTTP_202_ACCEPTED,
    summary="月をまとめて送る: すぐ送る／今夜 22 時に送る (admin)",
)
async def start_month_send(
    payload: MonthSendStartRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> dict[str, Any]:
    from app.services.kaipoke import month_send as ms

    try:
        run = await ms.start(db, month=payload.month, mode=payload.mode, user_id=user.id)
    except ms.MonthSendError as exc:
        await db.rollback()
        _month_send_raise(exc)
    return await _month_send_started(db, run, background, kaipoke)


@router.post(
    "/month-send/{run_id}/stop",
    summary="月をまとめて送る: 止める (予約中なら取り消し・admin)",
)
async def stop_month_send(
    run_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict[str, Any]:
    """送っている途中は印を付けるだけ。見張りが次に見たときに、いま送っている週も止める。"""
    from app.services.kaipoke import month_send as ms

    try:
        run = await ms.request_stop(db, run_id=run_id)
    except ms.MonthSendError as exc:
        await db.rollback()
        _month_send_raise(exc)
    return await ms.overview(db, run.month)


@router.delete(
    "/month-send/{run_id}/schedule",
    summary="月をまとめて送る: 今夜の予約の取り消し (admin)",
)
async def cancel_month_send_schedule(
    run_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> dict[str, Any]:
    from app.services.kaipoke import month_send as ms

    try:
        run = await ms.cancel_schedule(db, run_id=run_id)
    except ms.MonthSendError as exc:
        await db.rollback()
        _month_send_raise(exc)
    return await ms.overview(db, run.month)


@router.post(
    "/month-send/{run_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    summary="月をまとめて送る: 失敗した週だけもう一度送る (admin)",
)
async def retry_month_send(
    run_id: UUID,
    payload: MonthSendRetryRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> dict[str, Any]:
    from app.services.kaipoke import month_send as ms

    try:
        run = await ms.retry(db, run_id=run_id, mode=payload.mode, user_id=user.id)
    except ms.MonthSendError as exc:
        await db.rollback()
        _month_send_raise(exc)
    return await _month_send_started(db, run, background, kaipoke)


@router.get(
    "/month-status",
    summary="今月のようす: 月ごとの未送信・カイポケとの違い (読むだけ・知らせもシートも作らない・admin)",
)
async def get_month_status(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    month: Annotated[list[str], Query(min_length=1, max_length=4)],
) -> dict[str, Any]:
    """保存済みのカイポケの写しで数えるだけ。**kaipoke クライアントには触れない** (依存も無い)。"""
    import re

    from app.services.kaipoke.month_status import last_sent_at, month_status

    if any(not re.fullmatch(_MONTH_PATTERN, m) for m in month):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="month は YYYY-MM です"
        )
    months = [await month_status(db, m) for m in month]
    sent = await last_sent_at(db)
    await db.rollback()
    return {"months": months, "last_sent_at": sent.isoformat() if sent is not None else None}


@router.post(
    "/correction-sheets/{sheet_id}/reverse",
    response_model=ReverseSheetResult,
    summary="⇧上書き: inbound シートを反転した outbound シートを作る (admin)",
)
async def reverse_correction_sheet(
    sheet_id: UUID,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> ReverseSheetResult:
    """「らく助が正」でカイポケを上書きするためのシートを作る (week-cockpit §2-5)。

    inbound シートは before=らく助 / after=カイポケ。before/after を入れ替えれば
    そのまま「カイポケをらく助へ寄せる」= outbound になる。add↔delete も
    入替で自然に成立する (add は *_from が空・delete は *_to が空という
    対称な形で作られているため)。作成後は既存 ``/integrations/apply`` に流す。

    **反転対象は ``include=True`` の item**。inbound シートの include は
    「取り込む対象」として自動選択された既定値なので、⇧上書きしたい行が違うなら
    **呼び出し側 (FE) が事前に ``PATCH /correction-sheets/{id}/items/{itemId}`` /
    bulk-select で include を上書きしてから** 本APIを呼ぶこと。

    既に取り込み適用済み (status='applied') のシートは反転できない — 取り込んだ
    結果がらく助の現在地なので、その差分をカイポケへ押し返すと往復して壊れる。
    同じ週の未適用 'reverse' シートは作り直し (毎回増やさない)。
    """
    sheet = await db.scalar(
        select(CorrectionSheet)
        .where(CorrectionSheet.id == sheet_id)
        .options(selectinload(CorrectionSheet.items))
    )
    if sheet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sheet not found")
    if sheet.direction != "inbound":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="反転できるのは取り込み(inbound)シートだけです",
        )
    _raise_if_manual_csv_sheet(sheet.origin)
    if sheet.status == "applied":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "取り込み済みのシートは上書き送信に使えません"
                "（取り込んだ内容がらく助の現在地です。再度🔄突合してください）"
            ),
        )

    selected = [it for it in sheet.items if it.include]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="選択された項目がありません（上書きする差分にチェックを入れてください）",
        )

    # 同じ週の未適用 'reverse' シートは作り直す (⇧上書きを押すたびに増やさない)。
    if sheet.week_start is not None:
        old_ids = list(
            (
                await db.scalars(
                    select(CorrectionSheet.id).where(
                        CorrectionSheet.direction == "outbound",
                        CorrectionSheet.origin == "reverse",
                        CorrectionSheet.week_start == sheet.week_start,
                        CorrectionSheet.status.not_in(_UNSENT_KEEP_STATUSES),
                    )
                )
            ).all()
        )
        if old_ids:
            await db.execute(
                delete(CorrectionSheetItem).where(CorrectionSheetItem.sheet_id.in_(old_ids))
            )
            await db.execute(delete(CorrectionSheet).where(CorrectionSheet.id.in_(old_ids)))

    new_sheet = CorrectionSheet(
        target_month=sheet.target_month,
        status="ready",
        direction="outbound",
        origin="reverse",
        week_start=sheet.week_start,
        week_end=sheet.week_end,
        created_by_user_id=user.id,
    )
    db.add(new_sheet)
    await db.flush()

    for it in selected:
        action = _REVERSE_ACTION.get(it.action, it.action)
        # 反転: 取り込みシートの after (カイポケの姿) が送信側の before になる。
        # dict はコピーする — 元の inbound シートの行と同じオブジェクトを共有した
        # まま下で書き換えると、取り込み側の記録まで書き換わってしまう。
        before = dict(it.after or {})
        after = dict(it.before or {})
        _apply_grade_change_to_reversed(action, before, after)
        db.add(
            CorrectionSheetItem(
                sheet_id=new_sheet.id,
                patient_id=it.patient_id,
                # visit_id は取り込み側 (らく助の行) の識別子。送信には使わない。
                visit_id=None,
                action=action,
                before=before,
                after=after,
                include=True,
            )
        )
    await _commit_or_409(db)
    return ReverseSheetResult(sheet_id=new_sheet.id, item_count=len(selected))


# --- イベント取り込み (個別業務・kaipoke-event-inbound-design.md E-1) --------


_EVENTS_GATE_DETAIL = (
    "未来の週はまだ取り込めません（計画中の週を消してしまう事故防止のため、"
    "先に④反映を実行した週のみ取り込めます）"
)


def _hhmm(t) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


def _events_covered_dates(result: dict[str, Any]) -> set[date] | None:
    """RPA result の week_dates → date 集合 (キーが無ければ None = 全日カバー扱い)。

    空の一覧 (どの日も表示できなかった) は None にしない: 空の集合 = どの日も確かめて
    いないので、その週の取込では何も削除しない (照合の covered_dates とそろえる)。
    """
    raw = result.get("week_dates")
    if not isinstance(raw, list):
        return None
    out: set[date] = set()
    for x in raw:
        try:
            out.add(date.fromisoformat(str(x)))
        except ValueError:
            continue
    return out


def _events_plan_to_read(plan, conflicts=None) -> EventsInboundPreviewRead:
    """EventsPlan → API 応答スキーマ (同期版・非同期 status 共用)。"""
    adds = sum(1 for c in plan.changes if c.action == "add")
    updates = sum(1 for c in plan.changes if c.action == "update")
    deletes = sum(1 for c in plan.changes if c.action == "delete")
    absorbs = sum(1 for c in plan.changes if c.action == "absorb")
    return EventsInboundPreviewRead(
        week_start=plan.week_start,
        week_end=plan.week_end,
        fetched_total=plan.fetched_total,
        sunday_skipped=plan.sunday_skipped,
        memo_count=plan.memo_count,
        uncovered_days=list(getattr(plan, "uncovered_days", []) or []),
        adds=adds,
        updates=updates,
        deletes=deletes,
        absorbs=absorbs,
        changes=[
            EventsInboundChange(
                action=c.action,
                external_id=c.external_id,
                staff_id=c.staff_id,
                staff_name=c.staff_name,
                target_date=c.date,
                start=_hhmm(c.start),
                end=_hhmm(c.end),
                title=c.title,
                is_memo=c.is_memo,
                before_start=_hhmm(c.before_start) if c.before_start else None,
                before_end=_hhmm(c.before_end) if c.before_end else None,
                before_title=c.before_title,
            )
            for c in plan.changes
        ],
        unmatched=[
            EventsInboundUnmatchedRead(staff_name=name, count=count)
            for name, count in sorted(plan.unmatched.items())
        ],
        conflicts=[_conflict_to_read(c) for c in (conflicts or [])],
        pending_kaipoke_deletes=int(getattr(plan, "pending_kaipoke_deletes", 0) or 0),
        kaipoke_deletes_not_found=int(getattr(plan, "kaipoke_deletes_not_found", 0) or 0),
    )


def _conflict_to_read(c) -> EventsInboundConflictRead:
    return EventsInboundConflictRead(
        staff_name=c.staff_name,
        target_date=c.date,
        event_title=c.event_title,
        event_start=_hhmm(c.event_start),
        event_end=_hhmm(c.event_end),
        patient_name=c.patient_name,
        visit_start=_hhmm(c.visit_start),
        visit_end=_hhmm(c.visit_end),
    )


def _plan_conflict_items(plan):
    """衝突判定の入力 = add/update/absorb のイベント (メモ系 start==end は除外)。"""
    return [
        (c.staff_id, c.date, c.start, c.end, c.title)
        for c in plan.changes
        if c.action in ("add", "update", "absorb") and c.start != c.end
    ]


def _events_result_summary(preview: EventsInboundPreviewRead, plan) -> dict[str, Any]:
    """KaipokeJob.result_summary のカウント部 (同期版と同一キー)。"""
    return {
        "fetched": preview.fetched_total,
        "adds": preview.adds,
        "updates": preview.updates,
        "deletes": preview.deletes,
        "absorbs": preview.absorbs,
        "unmatched": sum(plan.unmatched.values()),
        "sunday_skipped": preview.sunday_skipped,
        # 読めた日と見えた番号 (［カイポケへ送る］の窓の「カイポケに見当たりません」に使う・
        # kaipoke-event-delete-design §3-2)。
        "event_read": plan.read_record(),
    }


async def _ensure_events_week_valid(db, week_start: date) -> None:
    """月曜チェック + 取り込みゲート (同期/非同期プレビュー共通)。"""
    from app.services.kaipoke.inbound import inbound_week_eligible

    if week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    eligible, _record = await inbound_week_eligible(db, week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_EVENTS_GATE_DETAIL,
        )


@router.post(
    "/events-inbound-preview",
    response_model=EventsInboundPreviewRead,
    summary="Fetch kaipoke individual tasks and build an events diff plan (admin)",
)
async def events_inbound_preview(
    payload: EventsInboundPreviewRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> EventsInboundPreviewRead:
    """カイポケ個別業務(イベント)を取得して staff_events との差分計画を返す。

    **deprecated (2026-08-17)**: RPA 同期取得 (~60-90s) が Cloudflare の ~100s
    制限を跨ぐと成功していても 524 になるため、新 FE は
    /events-inbound-preview/start + /status/{job_id} を使う。この同期版は
    PWA 旧チャンク (デプロイ跨ぎの旧 FE) 互換のために残している。
    read-only (staff_events への書込なし・シート永続化なし。KaipokeJob の監査
    記録のみ作成)。取り込みゲート = 訪問取り込みと同一。
    """
    await _raise_if_source_job_running(db)
    from app.services.kaipoke.events_inbound import (
        EventsFetchError,
        build_events_plan,
        fetch_week_tasks,
    )

    await _ensure_events_week_valid(db, payload.week_start)

    credentials = await _kaipoke_credentials(db)
    now = datetime.now(UTC)
    job = KaipokeJob(
        job_type="fetch",
        week_start=payload.week_start,
        params={"op": "events-preview", "week_start": payload.week_start.isoformat()},
        status="running",
        started_at=now,
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    try:
        result = await fetch_week_tasks(kaipoke, payload.week_start, credentials)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except (KaipokeApiError, EventsFetchError) as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc)}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    plan = await build_events_plan(
        db,
        week_start=payload.week_start,
        tasks=result["tasks"],
        covered_dates=_events_covered_dates(result),
        read_started_at=job.started_at or job.created_at,
    )

    from app.services.kaipoke.events_inbound import find_event_visit_conflicts

    conflicts = await find_event_visit_conflicts(db, payload.week_start, _plan_conflict_items(plan))
    preview = _events_plan_to_read(plan, conflicts)
    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = _events_result_summary(preview, plan)
    await _commit_or_409(db)

    return preview


# --- イベント取り込み 非同期プレビュー (kaipoke-events-async-preview-design.md) --


async def _fail_events_job(db, job: KaipokeJob, error: str) -> EventsInboundStatusRead:
    """running ジョブを failed 化して failed 応答を返す。"""
    job.status = "failed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {"error": error}
    await _commit_or_409(db)
    return EventsInboundStatusRead(status="failed", error=error)


@router.post(
    "/events-inbound-preview/start",
    response_model=EventsInboundStartRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start an async kaipoke individual-tasks fetch for the events diff (admin)",
)
async def events_inbound_preview_start(
    payload: EventsInboundPreviewRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> EventsInboundStartRead:
    """イベント差分プレビューの RPA 取得を非同期で起動する (202 即返し)。

    同期版は Cloudflare の ~100s 制限で成功時でも 524 になり得るため、
    起動→ /events-inbound-preview/status/{job_id} ポーリングへ分割 (expand/export と同型)。
    バリデーション・ゲートは同期版と同一。job_id は RPA へ相関IDとして渡し、
    結果の取り違え (RPA 再起動・別ジョブ) を status 側で検知する。
    """
    await _raise_if_source_job_running(db)
    await _ensure_events_week_valid(db, payload.week_start)

    credentials = await _kaipoke_credentials(db)
    job = KaipokeJob(
        job_type="fetch",
        week_start=payload.week_start,
        params={
            "op": "events-preview",
            "week_start": payload.week_start.isoformat(),
            "async": True,
        },
        status="running",
        started_at=datetime.now(UTC),
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    body: dict[str, Any] = {
        "date": payload.week_start.isoformat(),
        "async": True,
        "job_id": str(job.id),
    }
    _attach_credentials(body, credentials)
    try:
        resp = await kaipoke.individual_tasks(body, timeout=30.0)
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc)}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if not resp.get("success"):
        error = str(resp.get("error") or "individual-tasks の起動に失敗しました")
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": error}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=error)

    await _commit_or_409(db)
    return EventsInboundStartRead(job_id=job.id)


@router.get(
    "/events-inbound-preview/status/{job_id}",
    response_model=EventsInboundStatusRead,
    summary="Poll the async events diff fetch; builds the plan on completion (admin)",
)
async def events_inbound_preview_status(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> EventsInboundStatusRead:
    """非同期プレビューの進行確認 (軽量 <1s・Cloudflare 制限とは無縁)。

    RPA 完了を最初に観測したポーリングで差分計画を構築し、プラン全体を
    KaipokeJob.result_summary.preview に永続化する (以後のポーリングは
    RPA を見ずにそこから返す = 冪等・RPA の次ジョブ開始後も安全)。
    """
    from app.services.kaipoke.events_inbound import build_events_plan

    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == job_id))
    if job is None or (job.params or {}).get("op") != "events-preview":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="events-preview ジョブが見つかりません"
        )

    if job.status == "completed":
        stored = (job.result_summary or {}).get("preview")
        if stored is None:
            # preview 無しの completed = 汎用 reconcile (_reconcile_latest_job) が
            # 先取りクローズした形跡 (result_unknown)。2026-08-21 の 409 障害の型。
            # 自己回復: RPA の個別 result ストアを直接見て、我々の結果が残っていれば
            # ここでプランを構築して格納する。無ければ failed で丁寧に返す
            # (409 は FE が「意味不明なエラー」にしかできない)。
            from app.services.kaipoke.events_inbound import (
                build_events_plan as _bep,
            )
            from app.services.kaipoke.events_inbound import (
                find_event_visit_conflicts as _fevc,
            )

            rpa = await kaipoke.individual_tasks_result()
            _result = rpa.get("result") or {}
            if (
                str(rpa.get("job_id") or "") == str(job.id)
                and str(rpa.get("status") or "") == "completed"
                and _result.get("success")
                and isinstance(_result.get("tasks"), list)
            ):
                plan = await _bep(
                    db,
                    week_start=job.week_start,
                    tasks=_result["tasks"],
                    covered_dates=_events_covered_dates(_result),
                )
                conflicts = await _fevc(db, job.week_start, _plan_conflict_items(plan))
                preview = _events_plan_to_read(plan, conflicts)
                job.result_summary = {
                    **(job.result_summary or {}),
                    **_events_result_summary(preview, plan),
                    "preview": preview.model_dump(mode="json", by_alias=True),
                }
                await _commit_or_409(db)
                return EventsInboundStatusRead(status="completed", preview=preview)
            return EventsInboundStatusRead(
                status="failed",
                error="RPA側の結果を確認できませんでした（別処理が先に動いた可能性）。再実行してください",
            )
        return EventsInboundStatusRead(
            status="completed", preview=EventsInboundPreviewRead.model_validate(stored)
        )
    if job.status in ("failed", "cancelled", "stopped"):
        error = str((job.result_summary or {}).get("error") or "イベント取得に失敗しました")
        return EventsInboundStatusRead(status="failed", error=error)

    # running — RPA の結果ストアを照会
    rpa = await kaipoke.individual_tasks_result()
    rpa_status = str(rpa.get("status") or "")
    rpa_job_id = str(rpa.get("job_id") or "")
    ours = rpa_job_id == str(job.id)

    if rpa_status == "running":
        if rpa_job_id and not ours:
            # 別ジョブが単一スロットを使用中 = 我々の実行・結果は失われた
            return await _fail_events_job(
                db, job, "RPA側で結果が失われました（別ジョブが実行中）。再実行してください"
            )
        return EventsInboundStatusRead(status="running")

    if not ours:
        # no_result / 他ジョブの結果 = RPA 再起動などで喪失
        return await _fail_events_job(db, job, "RPA側で結果が失われました。再実行してください")

    if rpa_status == "error":
        return await _fail_events_job(
            db, job, str(rpa.get("error") or "イベント取得に失敗しました")
        )

    if rpa_status != "completed":
        return await _fail_events_job(
            db, job, f"RPA が不明な状態を返しました: {rpa_status or '(空)'}"
        )

    result = rpa.get("result") or {}
    if not result.get("success") or not isinstance(result.get("tasks"), list):
        return await _fail_events_job(
            db, job, "individual-tasks: 結果の構造が不正です (tasks 欠落)"
        )

    # 月をまたぐ週で表示されなかった日のカイポケ行を消さない (同期版・自己回復と同じ)。
    plan = await build_events_plan(
        db,
        week_start=job.week_start,
        tasks=result["tasks"],
        covered_dates=_events_covered_dates(result),
        read_started_at=job.started_at or job.created_at,
    )
    from app.services.kaipoke.events_inbound import find_event_visit_conflicts

    conflicts = await find_event_visit_conflicts(db, job.week_start, _plan_conflict_items(plan))
    preview = _events_plan_to_read(plan, conflicts)
    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {
        **_events_result_summary(preview, plan),
        "preview": preview.model_dump(mode="json", by_alias=True),
    }
    await _commit_or_409(db)
    return EventsInboundStatusRead(status="completed", preview=preview)


@router.post(
    "/events-inbound-apply",
    response_model=EventsInboundApplyResult,
    summary="Apply an events diff plan to staff_events (admin)",
)
async def events_inbound_apply(
    payload: EventsInboundApplyRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> EventsInboundApplyResult:
    """プレビューの changes をエコーバックで受けて staff_events へ適用する。

    dry_run 既定 true (無書込・明示 rollback)。upsert 意味論のため stale 耐性あり。
    source='kaipoke' の行のみ管理 (手動イベントには触れない)。
    """
    from datetime import time as _time

    from app.services.kaipoke.events_inbound import (
        EventChange,
        apply_events_changes,
    )
    from app.services.kaipoke.inbound import inbound_week_eligible

    if payload.week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    eligible, _record = await inbound_week_eligible(db, payload.week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_EVENTS_GATE_DETAIL,
        )
    if not payload.changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="適用対象の変更がありません（先にプレビューを実行してください）",
        )

    def _parse(hhmm: str) -> _time:
        hh, mm = hhmm.split(":")
        return _time(int(hh), int(mm))

    changes = [
        EventChange(
            action=c.action,
            external_id=c.external_id,
            staff_id=c.staff_id,
            staff_name=c.staff_name,
            date=c.target_date,
            start=_parse(c.start),
            end=_parse(c.end),
            title=c.title[:255],
        )
        for c in payload.changes
    ]

    feasibility_before: set[str] | None = None
    if not payload.dry_run:
        # 訪問の取り込みと同じく、取り込み前の実現性の指摘を覚えて前後を比べる
        # (設計 schedule-feasibility-alerts-design-2026-11-01 §3-1)。失敗しても止めない。
        from app.services.scheduling.feasibility_alerts import collect_import_baseline

        feasibility_before = await collect_import_baseline(db, payload.week_start)

    now = datetime.now(UTC)
    summary = await apply_events_changes(
        db,
        week_start=payload.week_start,
        changes=changes,
        dry_run=payload.dry_run,
        now=now,
    )

    job_id: UUID | None = None
    feasibility_read: ImportFeasibilityRead | None = None
    if payload.dry_run:
        # dry-run は mutate しない (apply_events_changes も no-write)。明示 rollback。
        await db.rollback()
    else:
        job = KaipokeJob(
            job_type="fetch",
            week_start=payload.week_start,
            params={
                "op": "apply-events",
                "week_start": payload.week_start.isoformat(),
                "changes": len(payload.changes),
            },
            status="completed",
            started_at=now,
            completed_at=now,
            created_by_user_id=user.id,
        )
        from app.services.kaipoke.sync_report_items import (
            build_report_meta,
            event_content_from_apply_result,
            write_job_items,
        )

        job.result_summary = {
            **summary.as_dict(),
            "report_meta": build_report_meta("apply-events", user=user),
        }
        db.add(job)
        await db.flush()
        # 連携結果レポートの明細 (設計 §2)。summary.results は入力 changes と 1:1 で
        # 並ぶため zip で時刻を補える (EventApplyResult は start/end を持たない)。
        await write_job_items(
            db,
            job.id,
            [
                event_content_from_apply_result(r, c)
                for r, c in zip(summary.results, payload.changes, strict=False)
            ],
        )
        if summary.failed > 0:
            from app.services.checkin.notify import (
                _active_admin_manager_users,
                _create_idempotent,
            )

            users = await _active_admin_manager_users(db)
            await _create_idempotent(
                db,
                users=users,
                type_="kaipoke_import_result",
                reference_type="kaipoke_import",
                reference_id=job.id,
                title=f"イベント取り込みに要確認（失敗{summary.failed}件）",
                body=(
                    f"週 {payload.week_start.isoformat()} のイベント取り込みで "
                    f"失敗{summary.failed}件があります。カイポケ連携画面で内訳を確認してください。"
                ),
            )
        # 取り込み後の実現性の確認 (訪問の取り込みと同じ・例外は中で握る)。
        from app.services.scheduling.feasibility_alerts import record_import_alerts_read

        feasibility_read = await record_import_alerts_read(
            db, week_start=payload.week_start, job=job, before=feasibility_before
        )
        await _commit_or_409(db)
        job_id = job.id

    # 案A (2026-08-21): 取り込んだイベントと訪問の時間重なりを算出して返す
    # (取り込みは行う・隠さず警告。メモ系と削除は対象外)。

    from app.services.kaipoke.events_inbound import find_event_visit_conflicts

    def _t(v: str) -> _time:
        h, m = v.split(":")
        return _time(int(h), int(m))

    conflict_items = [
        (c.staff_id, c.target_date, _t(c.start), _t(c.end), c.title)
        for c in payload.changes
        if c.action in ("add", "update", "absorb") and c.start != c.end
    ]
    conflicts = await find_event_visit_conflicts(db, payload.week_start, conflict_items)

    return EventsInboundApplyResult(
        job_id=job_id,
        dry_run=payload.dry_run,
        added=summary.added,
        updated=summary.updated,
        absorbed=summary.absorbed,
        deleted=summary.deleted,
        skipped=summary.skipped,
        failed=summary.failed,
        results=[
            EventsInboundApplyItemRead(
                action=r.action,
                external_id=r.external_id,
                staff_name=r.staff_name,
                target_date=r.date,
                title=r.title,
                outcome=r.outcome,
                detail=r.detail,
            )
            for r in summary.results
        ],
        conflicts=[_conflict_to_read(c) for c in conflicts],
        feasibility=feasibility_read,
    )


# --- イベント送信 (outbound・らく助→カイポケ・Phase 3) ------------------------
# 正典 = docs/plans/kaipoke-event-two-way-design.md §3-①/§7。
# preview は read-only (RPA 不使用・即応答)。apply は events-preview と同じ
# 「start(202) → status ポーリング」型で RPA /api/individual-tasks-apply を回す。


@router.post(
    "/events-outbound-preview",
    response_model=EventsOutboundPreviewRead,
    summary="Preview which manual events can be pushed to kaipoke (admin)",
)
async def events_outbound_preview(
    payload: EventsInboundPreviewRequest,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> EventsOutboundPreviewRead:
    from app.services.kaipoke.events_delete import MAX_DELETES_PER_SEND, build_delete_rows
    from app.services.kaipoke.events_outbound import build_outbound_plan
    from app.services.kaipoke.sync_report_items import reason_label

    if payload.week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    plan = await build_outbound_plan(db, payload.week_start)
    delete_rows = await build_delete_rows(db, payload.week_start, jst_today())
    return EventsOutboundPreviewRead(
        week_start=plan.week_start,
        week_end=plan.week_end,
        items=[
            EventsOutboundItemRead(
                event_id=i.event_id,
                staff_id=i.staff_id,
                staff_name=i.staff_name,
                target_date=i.target_date,
                start=i.start,
                end=i.end,
                title=i.title,
                is_memo=i.is_memo,
                sendable=i.sendable,
                reason=i.reason,
            )
            for i in plan.items
        ],
        sendable_count=plan.sendable_count,
        deletes=[
            EventsOutboundDeleteRead(
                delete_id=r.delete_id,
                staff_id=r.staff_id,
                staff_name=r.staff_name,
                external_id=r.external_id,
                target_date=r.target_date,
                start=r.start,
                end=r.end,
                title=r.title,
                status=r.status,
                sendable=r.sendable,
                reason=r.reason,
                note=r.note,
                last_reason=r.last_reason,
                last_reason_label=reason_label(r.last_reason),
            )
            for r in delete_rows
        ],
        delete_sendable_count=sum(1 for r in delete_rows if r.sendable),
        max_deletes_per_send=MAX_DELETES_PER_SEND,
    )


@router.post(
    "/events-outbound-apply/start",
    response_model=EventsOutboundStartRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start pushing manual events to kaipoke via RPA (admin)",
)
async def events_outbound_apply_start(
    payload: EventsOutboundStartRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> EventsOutboundStartRead:
    """イベント送信を非同期起動する (202 即返し・job_id で status をポーリング)。"""
    await _raise_if_source_job_running(db)
    # 月をまとめて送っている途中は 409 (帯と同じ・renkei-page-redesign §15-5。
    # kaipoke-event-delete-design §3-3 の「消す」にも効かせる)。
    from app.services.kaipoke import month_send

    try:
        await month_send.ensure_not_sending(db)
    except month_send.MonthSendError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    from app.services.kaipoke.events_delete import (
        MAX_DELETES_PER_SEND,
        RUNNING_REASON,
        build_delete_rows,
        to_rpa_deletes,
    )
    from app.services.kaipoke.events_outbound import build_outbound_plan, to_rpa_items
    from app.services.kaipoke.sync_report_items import (
        build_report_meta,
        event_content_from_delete_row,
        event_content_from_outbound_item,
        write_job_items,
    )

    if payload.week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    plan = await build_outbound_plan(db, payload.week_start)
    selected = [i for i in plan.items if i.sendable]
    if payload.event_ids is not None:
        wanted = set(payload.event_ids)
        selected = [i for i in selected if i.event_id in wanted]
    # RPA へ渡す行と、レポート明細に残す行を同じ集合から作る (to_rpa_items の
    # フィルタと二重管理にしない — 件数がズレると明細と結果が突合できない)。
    sent_items = [i for i in selected if i.sendable and i.staff_internal_id]
    items = to_rpa_items(sent_items)
    # カイポケから消す控え: 人が選んだもの (deleteIds) だけ・過ぎた日も送る・
    # 1 回 3 件まで (PO 12/6 Q3〜Q5)。送っている途中の控えは送らない。
    # items とは別の欄 deletes で渡す (§3-4)。
    sent_deletes = []
    running_only = False
    skipped_running = 0
    if payload.delete_ids:
        wanted_deletes = set(payload.delete_ids)
        wanted_rows = [
            r
            for r in await build_delete_rows(db, payload.week_start, jst_today())
            if r.delete_id in wanted_deletes
        ]
        sent_deletes = [r for r in wanted_rows if r.sendable][:MAX_DELETES_PER_SEND]
        running_only = bool(wanted_rows) and all(r.reason == RUNNING_REASON for r in wanted_rows)
        # ほかの行と一緒に送るとき、送っている途中の控えは今回は送らない — 件数を画面に返す。
        skipped_running = sum(1 for r in wanted_rows if r.reason == RUNNING_REASON)
    deletes = to_rpa_deletes(sent_deletes)
    if not items and not deletes and running_only:
        # 選んだ控えがどれも送っている途中: 「送れるものが無い」ではなく、待ってもらう。
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=RUNNING_REASON)
    if not items and not deletes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="送信できるイベントがありません",
        )

    credentials = await _kaipoke_credentials(db)
    job = KaipokeJob(
        job_type="push",
        week_start=payload.week_start,
        params={
            "op": "events-outbound",
            "week_start": payload.week_start.isoformat(),
            "count": len(items),
            "delete_count": len(deletes),
            "delete_refs": [d["external_ref"] for d in deletes],
            "async": True,
        },
        status="running",
        started_at=datetime.now(UTC),
        created_by_user_id=user.id,
    )
    job.result_summary = {"report_meta": build_report_meta("events-outbound", user=user)}
    db.add(job)
    await db.flush()
    # 連携結果レポートの明細 (設計 §2): 送った行を pending で置き、RPA の結果が
    # 届いた時点 (status ポーリング) で finalize_event_items が成否を入れる。
    await write_job_items(
        db,
        job.id,
        [event_content_from_outbound_item(i) for i in sent_items]
        + [event_content_from_delete_row(r) for r in sent_deletes],
    )

    # RPA を呼ぶ前に、送っているジョブを commit して月をまとめて送る鍵を外す。
    # 月をまとめて送るの「始める」は鍵の中で active_rpa_jobs を見るので、このジョブが
    # 見えて 409 になる (RPA の起動の最大 30 秒、鍵を持ったまま待たせない)。
    await _commit_or_409(db)

    body: dict[str, Any] = {"items": items, "async": True, "job_id": str(job.id)}
    if deletes:
        body["deletes"] = deletes
    _attach_credentials(body, credentials)
    try:
        resp = await kaipoke.individual_tasks_apply(body, timeout=30.0)
    except KaipokeBusyError as exc:
        # RPA が受け取らなかった: 何も送っていないので、ジョブと明細を残さない (今までどおり)。
        await db.execute(delete(KaipokeJobItem).where(KaipokeJobItem.job_id == job.id))
        await db.execute(delete(KaipokeJob).where(KaipokeJob.id == job.id))
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        # 502/504 など: report_meta を残し、送った明細を「結果不明」で閉じる。
        await _fail_outbound_job(db, job, str(exc))
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except BaseException:
        # 思わぬ例外・取り消し (CancelledError): ジョブを running のまま残さない
        # (残すと月をまとめて送るが 409 のまま止まる)。片づけは取り消されないよう守る。
        # 取り消しが重なると、守った片づけが動いている間に依存の後始末がリクエストの
        # セッションを閉じる — 片づけは自前のセッションで、ジョブを番号で取り直して行う。
        job_id = job.id
        cleanup = asyncio.ensure_future(
            _fail_outbound_job_in_new_session(
                job_id, "RPA の呼び出しが途中で止まりました。結果を確かめてください"
            ),
        )
        cleanup.set_name(f"events-outbound-cleanup job={job_id}")
        # 待つ側が取り消されても片づけが途中で回収されないよう、終わるまで参照を持つ。
        _BACKGROUND_CLEANUPS.add(cleanup)
        cleanup.add_done_callback(_finish_background_cleanup)
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            if not cleanup.cancelled():
                # 片づけ自体が取り消されたときは _finish_background_cleanup が記録する。
                logger.warning(
                    "events-outbound: 取り消しが重なりました。止まったジョブの片づけは裏で続けています job=%s",
                    job_id,
                )
            # 取り消しは呼び手へ届ける (元の例外は __context__ に残る)。
            raise
        except BaseException:
            # 片づけの失敗は _finish_background_cleanup が記録する (二重に書かない)。
            pass
        raise
    if not resp.get("success"):
        error = str(resp.get("error") or "individual-tasks-apply の起動に失敗しました")
        await _fail_outbound_job(db, job, error)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=error)

    await _commit_or_409(db)
    return EventsOutboundStartRead(
        job_id=job.id,
        count=len(items),
        delete_count=len(deletes),
        delete_skipped_running=skipped_running,
    )


def _finish_background_cleanup(task: asyncio.Task[Any]) -> None:
    """守った片づけが終わったら参照を外し、裏で失敗していたら記録する。

    待つ側が取り消された後の失敗は、ほかにどこにも残らないため。
    """
    _BACKGROUND_CLEANUPS.discard(task)
    if task.cancelled():
        logger.warning(
            "events-outbound: 止まったジョブの片づけが取り消されました (ジョブが running のまま残るかもしれません) %s",
            task.get_name(),
        )
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "events-outbound: 止まったジョブの片づけに失敗しました %s",
            task.get_name(),
            exc_info=(type(exc), exc, exc.__traceback__),
        )


async def _fail_outbound_job_in_new_session(job_id: UUID, error: str) -> None:
    """リクエストのセッションを使わずに、送っているジョブを失敗で閉じる。"""
    from app.db.session import get_session_factory

    async with get_session_factory()() as fresh:
        job = await fresh.scalar(select(KaipokeJob).where(KaipokeJob.id == job_id))
        if job is None or job.status != "running":
            return
        await _fail_outbound_job(fresh, job, error)


async def _fail_outbound_job(db, job: KaipokeJob, error: str) -> EventsOutboundStatusRead:
    job.status = "failed"
    job.completed_at = datetime.now(UTC)
    # report_meta (起動時に格納) は残す — レポートの表紙が使う。
    job.result_summary = {**(job.result_summary or {}), "error": error}
    # 送った明細は結果が返らないまま失敗した = pending を「結果不明（要目視）」へ。
    from app.services.kaipoke.sync_report_items import finalize_event_items

    await finalize_event_items(db, job, [])
    await _commit_or_409(db)
    return EventsOutboundStatusRead(status="failed", error=error)


@router.get(
    "/events-outbound-apply/status/{job_id}",
    response_model=EventsOutboundStatusRead,
    summary="Poll the outbound push; promotes sent events on completion (admin)",
)
async def events_outbound_apply_status(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> EventsOutboundStatusRead:
    """送信の進行確認。完了を最初に観測したポーリングで昇格 (§7-b) を実行し
    結果を KaipokeJob.result_summary に永続化する (以後は冪等)。"""
    from app.services.kaipoke.events_delete import settle_delete_results
    from app.services.kaipoke.events_outbound import promote_sent_events

    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == job_id))
    if job is None or (job.params or {}).get("op") != "events-outbound":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="events-outbound ジョブが見つかりません"
        )

    if job.status == "completed":
        rs = job.result_summary or {}
        return EventsOutboundStatusRead(
            status="completed",
            error=rs.get("error"),
            summary=rs.get("summary"),
            results=rs.get("results"),
            delete_results=rs.get("delete_results"),
        )
    if job.status in ("failed", "cancelled", "stopped"):
        return EventsOutboundStatusRead(
            status="failed",
            error=str((job.result_summary or {}).get("error") or "送信に失敗しました"),
        )

    rpa = await kaipoke.individual_tasks_apply_result()
    rpa_status = str(rpa.get("status") or "")
    ours = str(rpa.get("job_id") or "") == str(job.id)

    if rpa_status == "running":
        if rpa.get("job_id") and not ours:
            return await _fail_outbound_job(
                db, job, "RPA側で結果が失われました（別ジョブが実行中）。再実行してください"
            )
        return EventsOutboundStatusRead(status="running")
    if not ours:
        return await _fail_outbound_job(db, job, "RPA側で結果が失われました。再実行してください")
    if rpa_status == "error":
        return await _fail_outbound_job(db, job, str(rpa.get("error") or "送信に失敗しました"))
    if rpa_status != "completed":
        return await _fail_outbound_job(db, job, f"RPA が不明な状態を返しました: {rpa_status}")

    result = rpa.get("result") or {}
    results = result.get("results")
    if not isinstance(results, list):
        return await _fail_outbound_job(db, job, "individual-tasks-apply: 結果の構造が不正です")

    # 削除の返り (external_ref = 控えの id) と追加の返りを分ける。追加の昇格に削除の
    # 行を混ぜない (控えの id は staff_events に無い)。
    delete_refs = [str(r) for r in (job.params or {}).get("delete_refs") or []]
    delete_ref_set = set(delete_refs)
    add_results = [
        r
        for r in results
        if not (isinstance(r, dict) and str(r.get("external_ref") or "") in delete_ref_set)
    ]
    counts = await promote_sent_events(db, add_results)
    now = datetime.now(UTC)
    delete_counts = await settle_delete_results(
        db, job_id=job.id, delete_refs=delete_refs, results=results, now=now
    )
    delete_results = _delete_results_read(delete_refs, results)
    summary = {
        **counts,
        **delete_counts,
        "total": int(result.get("total") or len(results)),
        "ok": int(result.get("ok") or 0),
    }
    job.status = "completed"
    job.completed_at = now
    # report_meta は起動時に入れてある — 上書きせず残す (レポートの表紙が使う)。
    job.result_summary = {
        **(job.result_summary or {}),
        "summary": summary,
        "results": add_results,
        "delete_results": delete_results,
    }
    # 途中で確認画面が出て止まった: 送れた行は上で取り込み済み。残りの理由を付ける。
    stopped = human_check_reason(rpa)
    if stopped:
        job.result_summary = {
            **job.result_summary,
            "error": stopped,
            "error_code": HUMAN_CHECK_CODE,
        }
    # 連携結果レポートの明細を確定 (external_ref で突合)。
    from app.services.kaipoke.sync_report_items import finalize_event_items

    await finalize_event_items(db, job, results)
    await _commit_or_409(db)
    return EventsOutboundStatusRead(
        status="completed",
        error=stopped,
        summary=summary,
        results=add_results,
        delete_results=delete_results,
    )


def _delete_results_read(delete_refs: list[str], results: list[Any]) -> list[dict[str, Any]]:
    """控えごとの結果 (画面用)。返りに無い控えは not_returned (消せていない扱い)。"""
    from app.services.kaipoke.events_delete import NO_DELETE_RESULT
    from app.services.kaipoke.sync_report_items import reason_label, stop_reason

    by_ref = {
        str(r.get("external_ref") or ""): r
        for r in results
        if isinstance(r, dict) and r.get("external_ref") is not None
    }
    out: list[dict[str, Any]] = []
    for ref in delete_refs:
        r = by_ref.get(ref)
        if r is None:
            outcome, reason = "not_returned", NO_DELETE_RESULT
        else:
            raw = str(r.get("outcome") or "")
            outcome = raw if raw in ("deleted", "already_gone") else "failed"
            reason = str(r.get("reason") or r.get("error") or "") or (
                None if outcome != "failed" else "unknown"
            )
            reason = stop_reason(reason, str(r.get("error") or ""))
        out.append(
            {
                "deleteId": ref,
                "outcome": outcome,
                "reason": reason,
                "reasonLabel": reason_label(reason),
            }
        )
    return out


# --- 置換取り込み (週白紙化→カイポケ全挿入・2026-07-26 PO確定) --------------


@router.post(
    "/replace-inbound",
    response_model=ReplaceInboundResult,
    summary="Replace the week's visits with the kaipoke schedule (admin)",
)
async def replace_inbound(
    payload: ReplaceInboundRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> ReplaceInboundResult:
    """対象週のらく助訪問を白紙化し、カイポケ現況で丸ごと書き直す (全置換)。

    「カイポケは請求と紐づく最終的な正・らく助が受け入れる」(PO確定 2026-07-26)。
    差分突合をしないため名寄せ差 (氏名の空白違い) や同時刻衝突が構造的に発生しない。
    一度も同期していない週の初回整列・未打刻週のズレ一括解消に使う。

    安全装置: ゲート=差分取り込みと共有 / 実績(打刻)ガード=1件でもあれば422 /
    dry_run既定 / 白紙化と挿入は同一トランザクション / UI は
    「らく助側のこの週の情報はすべて削除される可能性がございます」を明記した
    確認ダイアログを必須とする。
    """
    await _raise_if_source_job_running(db)
    from app.services.diff.engine import parse_csv_from_content
    from app.services.kaipoke.inbound import inbound_week_eligible
    from app.services.kaipoke.local_diff import export_current_week_csv
    from app.services.kaipoke.replace_inbound import (
        ReplaceBlockedError,
        replace_week_from_kaipoke,
    )

    if payload.week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    eligible, _record = await inbound_week_eligible(db, payload.week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_EVENTS_GATE_DETAIL,
        )

    credentials = await _kaipoke_credentials(db)
    now = datetime.now(UTC)
    job = KaipokeJob(
        job_type="fetch",
        week_start=payload.week_start,
        params={
            "op": "replace-inbound",
            "week_start": payload.week_start.isoformat(),
            "dry_run": payload.dry_run,
        },
        status="running",
        started_at=now,
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    try:
        csv_content = await export_current_week_csv(
            kaipoke=kaipoke,
            week_start=payload.week_start,
            credentials=credentials,
            # 取得できた現況を保存 (●未送信の土台)。office は指定せず export する
            # 運用 (単一事業所) のため office_id=None で保存する。
            db=db,
            source_op="replace-inbound",
        )
    except KaipokeBusyError as exc:
        # busy = 単一スロットの一時的な競合 (リトライで解消) → 監査記録は残さない。
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        # API エラー = 恒常的な障害の可能性 → failed ジョブとして記録し調査可能にする。
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc)}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    entries = parse_csv_from_content(csv_content, "kaipoke")
    if not entries:
        # 空CSVでの白紙化は「週全滅」そのもの — 誤操作/取得失敗の疑いが濃いため拒否。
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": "empty kaipoke csv"}
        await _commit_or_409(db)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "カイポケの現況が0件でした。カイポケにこの週のスケジュールが"
                "入力されているか確認してください（0件での置換は安全のため拒否します）"
            ),
        )

    if not payload.dry_run:
        # 取り込み前スナップショット (PO 決定 2026-08-09: 「取り込み前に戻す」用)。
        from app.services.kaipoke.inbound_snapshot import snapshot_week

        await snapshot_week(db, payload.week_start, kind="replace", user_id=user.id)
    try:
        result = await replace_week_from_kaipoke(
            db,
            week_start=payload.week_start,
            entries=entries,
            dry_run=payload.dry_run,
            now=now,
        )
    except ReplaceBlockedError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    from app.services.kaipoke.sync_report_items import (
        build_report_meta,
        replace_contents,
        write_job_items,
    )

    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {
        "dry_run": payload.dry_run,
        "wiped": result.wiped,
        "inserted": result.inserted,
        "skipped": len(result.skipped),
        "sunday_skipped": result.sunday_skipped,
        "temp_courses": result.temp_courses,
        "courses_reassigned": result.courses_reassigned,
        "courses_created": result.courses_created,
        "report_meta": build_report_meta("replace-inbound", user=user),
    }
    # 連携結果レポートの明細 (設計 §2): 日ごとの消した/入れた + 対象外 + 新人単独。
    await write_job_items(db, job.id, replace_contents(result))

    job_id: UUID | None = None
    if payload.dry_run:
        # dry-run は visits を mutate しない (job 記録も残さない)。明示 rollback。
        await db.rollback()
    else:
        # 今日の同期の基準を、作り直した訪問の番号で置き直す (同じトランザクション・Q9)。
        from app.services.kaipoke.daily_sync.advance import rebase_days

        await rebase_days(db, result.per_day, now=now)
        if result.skipped or result.trainee_solo:
            from app.services.checkin.notify import (
                _active_admin_manager_users,
                _create_idempotent,
            )

            users = await _active_admin_manager_users(db)
            body_parts: list[str] = []
            if result.skipped:
                body_parts.append(
                    f"挿入できなかったカイポケ行が {len(result.skipped)} 件あります。"
                )
            if result.trainee_solo:
                solo = "・".join(
                    f"{name}（{count}件）" for name, count in sorted(result.trainee_solo.items())
                )
                body_parts.append(
                    f"⚠ 新人の単独訪問を取り込みました: {solo} — "
                    "実態に合わせて新人フラグの見直しを検討してください。"
                )
            await _create_idempotent(
                db,
                users=users,
                type_="kaipoke_import_result",
                reference_type="kaipoke_import",
                reference_id=job.id,
                title=(
                    f"置換取り込みの要確認（対象外 {len(result.skipped)} 件"
                    + (
                        f"・新人単独 {sum(result.trainee_solo.values())} 件"
                        if result.trainee_solo
                        else ""
                    )
                    + "）"
                ),
                body=(
                    f"週 {payload.week_start.isoformat()} の置換取り込み: "
                    + " ".join(body_parts)
                    + " 連携画面で内訳を確認してください。"
                ),
            )
        await _commit_or_409(db)
        job_id = job.id

    return ReplaceInboundResult(
        job_id=job_id,
        week_start=result.week_start,
        week_end=result.week_end,
        dry_run=payload.dry_run,
        wiped=result.wiped,
        inserted=result.inserted,
        sunday_skipped=result.sunday_skipped,
        temp_courses=result.temp_courses,
        courses_reassigned=result.courses_reassigned,
        courses_created=result.courses_created,
        skipped=[
            ReplaceInboundSkipRead(
                reason=s.reason,
                user_name=s.user_name,
                staff_name=s.staff_name,
                target_date=s.date,
                start=s.start,
                code=s.code,
            )
            for s in result.skipped
        ],
        trainee_solo=[
            ReplaceInboundTraineeSoloRead(staff_name=name, count=count)
            for name, count in sorted(result.trainee_solo.items())
        ],
        ng_conflicts=_ng_conflicts_read(result.ng_conflicts),
        leave_conflicts=_leave_conflicts_read(result.leave_conflicts),
    )


# --- smart-inbound (日単位ハイブリッド自動判別・2026-07-26 PO確定) ------------
# 「打刻あり日 = 差分 (実績の紐付けを守って直す) / なし日 = 置換 (カイポケで書き直す)」
# をシステムが自動判別し、作業者はモードを選ばない (handoff 2026-07-26 §6-b)。
# export は preview / apply それぞれ1回だけ実行し、差分計算と置換計画の両方に渡す。


def _replace_result_read(result, job_id) -> ReplaceInboundResult:
    """ReplaceResult (service) → ReplaceInboundResult (schema)。"""
    return ReplaceInboundResult(
        job_id=job_id,
        week_start=result.week_start,
        week_end=result.week_end,
        dry_run=result.dry_run,
        wiped=result.wiped,
        inserted=result.inserted,
        sunday_skipped=result.sunday_skipped,
        temp_courses=result.temp_courses,
        courses_reassigned=result.courses_reassigned,
        courses_created=result.courses_created,
        skipped=[
            ReplaceInboundSkipRead(
                reason=s.reason,
                user_name=s.user_name,
                staff_name=s.staff_name,
                target_date=s.date,
                start=s.start,
                code=s.code,
            )
            for s in result.skipped
        ],
        trainee_solo=[
            ReplaceInboundTraineeSoloRead(staff_name=name, count=count)
            for name, count in sorted(result.trainee_solo.items())
        ],
        ng_conflicts=_ng_conflicts_read(result.ng_conflicts),
        leave_conflicts=_leave_conflicts_read(result.leave_conflicts),
    )


async def _smart_classify(db, week_start: date) -> tuple[list[date], list[date]]:
    """週の各日を 打刻あり(差分担当) / なし(置換担当) に分類する。"""
    from app.services.kaipoke.replace_inbound import week_checkin_days

    protected = await week_checkin_days(db, week_start)
    week_days = [week_start + timedelta(days=i) for i in range(6)]  # 月〜土
    return (
        sorted(d for d in week_days if d in protected),
        sorted(d for d in week_days if d not in protected),
    )


def _smart_held_replace_days(
    sheet_items: list[Any],
    *,
    week_start: date,
    replace_days: list[date],
    protected_days: list[date],
    outcome_by_item: dict[str, str] | None,
) -> set[date]:
    """置換パートが白紙化してはいけない日 (= 未適用の跨ぎ date_change の移動元)。

    2026-09-11 レビュー指摘: 未適用/未選択の跨ぎ移動は元日を白紙化すると訪問が消える。
    差分シートは **週全体** で作られるため、date_change の移動元が置換担当日
    (打刻なし) に居ることがある。その item が実際に適用されていれば訪問は移動先に
    居るので元日を白紙化して構わない。しかし

      * 操作者が include を外した (移動を採らない判断)
      * 移動先が打刻日でも置換日でもない (日曜) / 週外 / 解決不能で結果行が出ない
      * 適用したが failed / skipped だった

    のいずれかだと訪問は **元日に残ったまま** で、置換が白紙化すると消えてしまう
    (カイポケ現況では別の日へ動いているので挿入もされない)。そういう日は置換の
    対象から外す = 「見送る」。

    **例外**: 移動先も置換担当日なら守らない。置換が元日を白紙化して移動先へ
    作り直す = それだけで完結しており、守ると元日の訪問と移動先への挿入で二重になる。

    ``outcome_by_item`` は差分パートの結果 (item_id → outcome)。プレビュー
    (差分を実行しない) では None を渡す — その場合は「移動先が打刻日なら適用される
    見込み」と見なし、実適用と同じ日集合を先に見せる (失敗は先読みできない)。
    """
    from app.services.kaipoke.inbound import day_to_date

    replace_set = set(replace_days)
    protected_set = set(protected_days)
    week_end = week_start + timedelta(days=6)
    held: set[date] = set()
    for it in sheet_items:
        if getattr(it, "action", None) != "date_change":
            continue
        try:
            before_day = int(str((it.before or {}).get("date")))
        except (TypeError, ValueError):
            continue
        before_date = day_to_date(before_day, week_start, week_end)
        if before_date is None or before_date not in replace_set:
            continue
        try:
            after_day = int(str((it.after or {}).get("date")))
        except (TypeError, ValueError):
            after_date = None
        else:
            after_date = day_to_date(after_day, week_start, week_end)
        if after_date is not None and after_date in replace_set:
            # 移動元も移動先も置換担当 = 置換パートだけで完結する (元日を白紙化し、
            # カイポケ現況から移動先へ作り直す)。ここで守ると二重になるので守らない。
            continue
        if not it.include:
            held.add(before_date)  # 操作者が外した = 移動しない → 元日を守る
            continue
        if outcome_by_item is not None:
            if outcome_by_item.get(str(it.id)) != "updated":
                held.add(before_date)
            continue
        if after_date is None or after_date not in protected_set:
            held.add(before_date)
    return held


_SMART_PREVIEW_EMPTY_DETAIL = (
    "カイポケの現況が0件でした。カイポケにこの週のスケジュールが"
    "入力されているか確認してください（0件での取り込みは安全のため拒否します）"
)

_SMART_PREVIEW_BUSY_MESSAGE = (
    "カイポケが別の処理を実行中のため、読み込みを中断しました。"
    "実行中の処理が終わってから、もう一度お試しください。"
)


class _SmartPreviewEmptyError(Exception):
    """カイポケの現況が 0 件 (0 件での取り込みは安全のため拒否する)。"""


async def _smart_preview_gate(db, week_start: date) -> None:
    """統合プレビューの入口チェック (月曜日・取り込みゲート)。同期版/非同期版で共通。"""
    from app.services.kaipoke.inbound import inbound_week_eligible

    if week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    eligible, _record = await inbound_week_eligible(db, week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_EVENTS_GATE_DETAIL,
        )


async def _rakusuke_adjusted_replaced(
    db: AsyncSession,
    *,
    week_start: date,
    target_days: set[date],
    entries: list[Any],
) -> list[RakusukeAdjustedReplacedRead]:
    """置換の対象日にある「らく助で調整した訪問」を挙げる (読むだけ・青ピン廃止 BP-6).

    source が ``manual_week`` (今週だけ) / ``manual`` (手で足した) の planned 訪問。
    置換は対象日の訪問を白紙化してカイポケ現況で作り直すので、その枠がカイポケに
    無ければ消え、あれば作り直される。
    """
    if not target_days:
        return []
    from app.models.visit import VISIT_SOURCE_MANUAL_WEEK, Visit
    from app.services.kaipoke.name_match import build_name_index
    from app.services.kaipoke.replace_inbound import _hhmm, _kaipoke_slot_keys

    rows = (
        await db.execute(
            select(Visit, Patient.name)
            .join(Patient, Patient.id == Visit.patient_id)
            .where(
                Visit.deleted_at.is_(None),
                Visit.status == "planned",
                Visit.source.in_((VISIT_SOURCE_MANUAL_WEEK, "manual")),
                Visit.visit_date.in_(sorted(target_days)),
            )
            .order_by(Visit.visit_date, Visit.start_time, Patient.name)
        )
    ).all()
    if not rows:
        return []
    patients = (await db.scalars(select(Patient).where(Patient.deleted_at.is_(None)))).all()
    kaipoke_slots = _kaipoke_slot_keys(
        entries,
        build_name_index({str(p.id): p.name for p in patients}),
        {str(p.id): p for p in patients},
        week_start,
        week_start + timedelta(days=6),
    )
    return [
        RakusukeAdjustedReplacedRead(
            visit_id=v.id,
            date=v.visit_date,
            start_time=v.start_time.strftime("%H:%M"),
            patient_label=f"{name}様",
            change=(
                "カイポケの内容で作り直されます"
                if (str(v.patient_id), v.visit_date, _hhmm(v.start_time)) in kaipoke_slots
                else "カイポケに無いため消えます"
            ),
        )
        for v, name in rows
    ]


async def _compute_smart_preview(
    db: AsyncSession,
    *,
    kaipoke: KaipokeClient,
    week_start: date,
    protected_days: list[date],
    replace_days: list[date],
    credentials: dict[str, str] | None,
    user_id: UUID | None,
    now: datetime,
    csv_content: str | None = None,
) -> tuple[SmartInboundPreviewRead, dict[str, Any]]:
    """統合プレビューの本体 (export → 差分シート作成 → 置換 dry-run)。

    同期版 (``POST /smart-inbound-preview``) とバックグラウンド版
    (``_run_smart_preview_job``) が同じ処理を通るように切り出したもの。
    差分シートは ``db`` に書くだけでコミットはしない (呼び出し側がジョブと一緒に
    コミットする)。export の失敗は ``KaipokeBusyError`` / ``KaipokeApiError`` の
    まま、0 件は ``_SmartPreviewEmptyError`` で返す。
    ``csv_content`` を渡すと、RPA を呼ばずにその週の CSV を使う (職員が選んだファイル)。

    戻り値は (画面に返すプレビュー, ジョブの ``result_summary`` に入れる要約)。
    """
    from app.services.diff.engine import parse_csv_from_content
    from app.services.kaipoke.local_diff import build_local_diff, export_current_week_csv
    from app.services.kaipoke.replace_inbound import replace_week_from_kaipoke

    if csv_content is None:
        csv_content = await export_current_week_csv(
            kaipoke=kaipoke,
            week_start=week_start,
            credentials=credentials,
            db=db,
            source_op="smart-preview",
        )

    entries = parse_csv_from_content(csv_content, "kaipoke")
    if not entries:
        raise _SmartPreviewEmptyError

    # 差分パート (打刻あり日) — シートは週全体で作り、適用時に日で絞る
    sheet = None
    sheet_items: list[Any] = []
    diff_summary: dict[str, int] = {}
    if protected_days:
        month = f"{week_start.year:04d}-{week_start.month:02d}"
        corrections, _meta = await build_local_diff(
            db,
            month=month,
            kaipoke=kaipoke,
            week_start=week_start,
            week_end=week_start + timedelta(days=6),
            direction="inbound",
            current_csv=csv_content,
        )
        sheet, diff_summary = await _build_inbound_sheet(
            db,
            corrections=corrections,
            month=month,
            week_start=week_start,
            week_end=week_start + timedelta(days=6),
            user_id=user_id,
            kaipoke_csv=csv_content,
        )
        await db.flush()  # items の id/include を確定させてから held 判定に使う
        sheet_items = list(
            (
                await db.scalars(
                    select(CorrectionSheetItem).where(CorrectionSheetItem.sheet_id == sheet.id)
                )
            ).all()
        )

    # 未適用の跨ぎ date_change の移動元は白紙化しない (2026-09-11 レビュー指摘)。
    # 実適用と同じ規則で先に間引く = プレビューの wiped と実適用の wiped が一致する。
    # ※ レスポンス schema (SmartInboundPreviewRead) は変えない (FE 改修が要るため)。
    #   見送った日は replace.perDay に出ない = 白紙化 0 件として見える。
    held_days = _smart_held_replace_days(
        sheet_items,
        week_start=week_start,
        replace_days=replace_days,
        protected_days=protected_days,
        outcome_by_item=None,
    )

    # 置換パート (打刻なし日) — dry-run で計画のみ
    replace_read = None
    if replace_days:
        plan = await replace_week_from_kaipoke(
            db,
            week_start=week_start,
            entries=entries,
            dry_run=True,
            now=now,
            target_days=set(replace_days) - held_days,
        )
        replace_read = _replace_result_read(plan, None)

    adjusted_replaced = await _rakusuke_adjusted_replaced(
        db,
        week_start=week_start,
        # 置換が実際に触る日だけ (らく助側の取消で見送った日は plan.per_day に出ない)。
        target_days=set(plan.per_day) if replace_days else set(),
        entries=entries,
    )

    summary: dict[str, Any] = {
        "protected_days": len(protected_days),
        "replace_days": len(replace_days),
        "diff_summary": diff_summary,
        "replace_wiped": replace_read.wiped if replace_read else 0,
        "replace_inserted": replace_read.inserted if replace_read else 0,
    }
    preview = SmartInboundPreviewRead(
        week_start=week_start,
        week_end=week_start + timedelta(days=5),
        protected_days=protected_days,
        replace_days=replace_days,
        sheet_id=sheet.id if sheet is not None else None,
        diff_summary=diff_summary,
        replace=replace_read,
        rakusuke_adjusted_replaced=adjusted_replaced,
    )
    return preview, summary


@router.post(
    "/smart-inbound-preview",
    response_model=SmartInboundPreviewRead,
    summary="日単位ハイブリッド取り込みの統合プレビュー (admin)",
)
async def smart_inbound_preview(
    payload: SmartInboundPreviewRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> SmartInboundPreviewRead:
    """打刻あり日=差分シート作成・なし日=置換dry-run、を1回のexportで実行する。

    **旧画面との互換のために残している (2026-10-01)**。月を跨ぐ週は export を
    2 本直列に回すため ~100s かかり、Cloudflare の ~100s 制限で 524 になる。
    新しい画面は ``POST /smart-inbound-preview/start`` (202) →
    ``GET /smart-inbound-preview/status/{job_id}`` のポーリングを使う。
    """
    await _raise_if_source_job_running(db)
    week_start = payload.week_start
    await _smart_preview_gate(db, week_start)

    protected_days, replace_days = await _smart_classify(db, week_start)
    credentials = await _kaipoke_credentials(db)
    now = datetime.now(UTC)
    job = KaipokeJob(
        job_type="fetch",
        week_start=week_start,
        params={
            "op": "smart-preview",
            "week_start": week_start.isoformat(),
            "protected_days": [d.isoformat() for d in protected_days],
        },
        status="running",
        started_at=now,
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()

    try:
        preview, summary = await _compute_smart_preview(
            db,
            kaipoke=kaipoke,
            week_start=week_start,
            protected_days=protected_days,
            replace_days=replace_days,
            credentials=credentials,
            user_id=user.id,
            now=now,
        )
    except KaipokeBusyError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy") from exc
    except KaipokeApiError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": str(exc)}
        await _commit_or_409(db)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except _SmartPreviewEmptyError as exc:
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {"error": "empty kaipoke csv"}
        await _commit_or_409(db)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_SMART_PREVIEW_EMPTY_DETAIL,
        ) from exc

    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = summary
    await _commit_or_409(db)

    return preview


# --- 統合プレビューのバックグラウンド実行 (smart-preview-async-2026-10-01) -----


def _is_smart_preview_async(job: KaipokeJob) -> bool:
    params = job.params or {}
    return params.get("op") == "smart-preview" and bool(params.get("async"))


def _job_started_before(job: KaipokeJob, cutoff: datetime) -> bool:
    started = job.started_at or job.created_at
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return started is not None and started < cutoff


_SMART_PREVIEW_ORPHAN_ERROR = (
    "前回の読み込みが中断されました（プロセス再起動の可能性）。もう一度読み込んでください"
)

_SMART_PREVIEW_CRASH_MESSAGE = (
    "訪問の読み込み中に予期しないエラーが発生しました。"
    "もう一度お試しいただき、続く場合は管理者にお知らせください"
)

_SMART_PREVIEW_START_BUSY_MESSAGE = (
    "カイポケが別の処理を実行中です。実行中の処理が終わってから、もう一度お試しください"
)

#: 統合プレビューの「確認して開始」を直列にする advisory lock のキー ("SMRTPRVW")。
_SMART_PREVIEW_START_LOCK_KEY = 0x534D5254_50525657

#: 画面へ戻ったときに、完了済みの結果を見せる期間 (PO 決定 2026-10-01)。
_SMART_PREVIEW_RESTORE_MINUTES = 30

#: この週の結果を古くする「後から走った取り込み」の op (dry-run はジョブを残さない)。
_INBOUND_APPLY_OPS = ("smart-apply", "replace-inbound", "apply-inbound")


async def _settle_smart_preview_failed(db: AsyncSession, job_id: UUID, error: str) -> None:
    """バックグラウンドのジョブを failed で決着させる (失敗した書込は捨ててから)。

    取消済み (cancelled) のジョブはそのまま残す — 人が止めた事実を上書きしない。
    """
    await db.rollback()
    job = await db.get(KaipokeJob, job_id)
    if job is None or job.status not in _ACTIVE_JOB_STATUSES:
        return
    job.status = "failed"
    job.completed_at = datetime.now(UTC)
    job.result_summary = {**(job.result_summary or {}), "error": error}
    await db.commit()


async def _run_smart_preview_job(
    *,
    job_id: UUID,
    week_start: date,
    protected_days: list[date],
    replace_days: list[date],
    user_id: UUID | None,
    client: KaipokeClient,
    credentials: dict[str, str] | None,
) -> None:
    """統合プレビューを実行し、``job_id`` のジョブを completed/failed で決着させる。

    plan-actual-compare (``run_plan_actual_job``) と同じ作り: リクエストのセッションは
    応答時点で閉じているので自前のセッションで動き、どの経路で落ちても running の
    まま残さない。完了時は ``result_summary.preview`` に同期版と同じ応答
    (``SmartInboundPreviewRead``) を丸ごと入れる — 画面はそれをそのまま表示し、
    ``sheetId`` を持って ❸取り込む (apply) へ進む。
    """
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as db:
        try:
            preview, summary = await _compute_smart_preview(
                db,
                kaipoke=client,
                week_start=week_start,
                protected_days=protected_days,
                replace_days=replace_days,
                credentials=credentials,
                user_id=user_id,
                now=datetime.now(UTC),
            )
            # 行を取り直してロックしてから決着させる (取消との競合を閉じる。
            # PostgreSQL は FOR UPDATE・SQLite は無視される)。
            job = await db.scalar(
                select(KaipokeJob)
                .where(KaipokeJob.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if job is None or job.status not in _ACTIVE_JOB_STATUSES:
                # 実行中に取消された (または消えた) — 作った差分シートも
                # 取得した現況CSVのスナップショットも残さない。
                await db.rollback()
                return
            job.status = "completed"
            job.completed_at = datetime.now(UTC)
            job.result_summary = {
                **summary,
                "preview": preview.model_dump(mode="json", by_alias=True),
            }
            await db.commit()
        except KaipokeBusyError:
            logger.warning("smart-preview job %s aborted: kaipoke busy", job_id)
            await _settle_smart_preview_failed(db, job_id, _SMART_PREVIEW_BUSY_MESSAGE)
        except KaipokeApiError as exc:
            logger.warning("smart-preview job %s failed: %s", job_id, exc)
            await _settle_smart_preview_failed(
                db, job_id, f"カイポケからの読み込みに失敗しました: {exc}"
            )
        except _SmartPreviewEmptyError:
            await _settle_smart_preview_failed(db, job_id, _SMART_PREVIEW_EMPTY_DETAIL)
        except HTTPException as exc:
            await _settle_smart_preview_failed(db, job_id, str(exc.detail))
        except Exception:  # noqa: BLE001 — 黙って死なせない (running が残る)
            # 詳細はログ (スタックトレース) に残し、画面には決まった文言だけを出す。
            logger.exception("smart-preview job %s crashed", job_id)
            await _settle_smart_preview_failed(db, job_id, _SMART_PREVIEW_CRASH_MESSAGE)


@router.post(
    "/smart-inbound-preview/start",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="統合プレビューをバックグラウンドで開始する (202・admin)",
)
async def smart_inbound_preview_start(
    payload: SmartInboundPreviewRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)],
) -> JobAccepted:
    """統合プレビューのジョブを立ててすぐ 202 を返し、実体はバックグラウンドで走らせる。

    月を跨ぐ週は export を 2 本直列に回すため ~100s かかり、同期版は Cloudflare の
    ~100s 制限で 524 になる。そこで plan-actual-compare と同じく「起動 (202) →
    ``GET /smart-inbound-preview/status/{job_id}`` のポーリング」に分ける。

    守り (plan-actual-compare と同じ):
      * 月曜日・取り込みゲートは同期で 422 を返す (202 の後に落とさない)。
      * RPA が塞がっていれば 409 (kaipoke busy)。
      * 統合プレビューが既に動いていれば 409 (export を奪い合って両方失敗するのを防ぐ)。
      * 10 分を超えて running のものは残骸 (プロセス再起動) とみなし failed にして進む。
    """
    await _raise_if_source_job_running(db)
    week_start = payload.week_start
    await _smart_preview_gate(db, week_start)

    try:
        raw = await kaipoke.status()
    except KaipokeApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    if bool((raw.get("current_task") or {}).get("running")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_SMART_PREVIEW_START_BUSY_MESSAGE
        )

    # 残骸の掃除 (コミット済み) → 二重起動の確認。
    _raise_if_smart_preview_running(await _settle_smart_preview_stale(db))

    # 「確認して開始」を直列にする: 2 人が同時に押しても 202 は 1 人だけ。
    # transaction 単位の lock なので、下の commit で自動的に外れる。
    if not await try_advisory_xact_lock(db, _SMART_PREVIEW_START_LOCK_KEY):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "ほかの方が訪問の読み込みを開始しています。少し待ってから、もう一度お試しください"
            ),
        )
    _raise_if_smart_preview_running(await _settle_smart_preview_stale(db))

    protected_days, replace_days = await _smart_classify(db, week_start)
    credentials = await _kaipoke_credentials(db)

    # running でコミットしてから 202 (バックグラウンドは自前のセッションで読む)。
    job = KaipokeJob(
        job_type="fetch",
        week_start=week_start,
        params={
            "op": "smart-preview",
            "week_start": week_start.isoformat(),
            "protected_days": [d.isoformat() for d in protected_days],
            "async": True,
        },
        status="running",
        started_at=datetime.now(UTC),
        created_by_user_id=user.id,
    )
    db.add(job)
    await _commit_or_409(db)

    # BackgroundTasks を使う理由は trigger_plan_actual_compare と同じ (セッションの寿命)。
    background.add_task(
        _run_smart_preview_job,
        job_id=job.id,
        week_start=week_start,
        protected_days=protected_days,
        replace_days=replace_days,
        user_id=user.id,
        client=kaipoke,
        credentials=credentials,
    )
    return JobAccepted(job_id=job.id, kaipoke_job_id=None, status="running")


@router.post(
    "/smart-inbound-preview/csv",
    response_model=SmartInboundPreviewStatusRead,
    summary="職員が選んだカイポケの CSV から統合プレビューを作る (RPA を使わない・admin)",
)
async def smart_inbound_preview_csv(
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
    week_start: Annotated[date, Form(alias="weekStart")],
    months: Annotated[list[str], Form(description="files と同じ順の対象月 (YYYY-MM)")],
    files: Annotated[list[UploadFile], File(description="カイポケのスケジュール表の CSV")],
    last_modified: Annotated[
        list[str] | None,
        Form(alias="lastModified", description="files と同じ順の保存した時刻 (ミリ秒)"),
    ] = None,
) -> SmartInboundPreviewStatusRead:
    """確認画面で連携が止まっている間の取り込みの入口。差分・置換・反映は今のまま。

    ファイルはここで確かめ (``manual_csv.build_week_csv``)、週に絞った中身をサーバーに
    置く。反映は画面から CSV を受け取らず、置いたものを使う (見せたものと同じ CSV)。
    ジョブは RPA で読んだときと同じ op で残すので、画面へ戻ったときの復元も同じ。
    """
    from app.services.kaipoke import manual_csv

    await _raise_if_source_job_running(db)
    await _smart_preview_gate(db, week_start)
    if len(months) != len(files) or len(set(months)) != len(months) or len(files) > 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="月ごとに 1 つずつ、CSV のファイルを選んでください",
        )
    contents = {
        m: await f.read(manual_csv.MAX_FILE_BYTES + 1) for m, f in zip(months, files, strict=True)
    }
    _raise_if_smart_preview_running(await _settle_smart_preview_stale(db))
    if not await try_advisory_xact_lock(db, _SMART_PREVIEW_START_LOCK_KEY):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "ほかの方が訪問の読み込みを開始しています。少し待ってから、もう一度お試しください"
            ),
        )
    try:
        csv_content, counts = await manual_csv.build_week_csv(
            db, week_start=week_start, files=contents
        )
    except manual_csv.ManualCsvError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    now = datetime.now(UTC)
    saved_at = {
        m: manual_csv.parse_saved_at(raw, now=now)
        for m, raw in zip_longest(months, (last_modified or [])[: len(months)])
    }
    warnings = await manual_csv.csv_warnings(
        db, week_start=week_start, csv_text=csv_content, saved_at=saved_at
    )
    protected_days, replace_days = await _smart_classify(db, week_start)
    preview, summary = await _compute_smart_preview(
        db,
        kaipoke=kaipoke,
        week_start=week_start,
        protected_days=protected_days,
        replace_days=replace_days,
        credentials=None,
        user_id=user.id,
        now=now,
        csv_content=csv_content,
    )
    if preview.sheet_id is not None:
        sheet = await db.get(CorrectionSheet, preview.sheet_id)
        if sheet is not None:
            sheet.origin = _MANUAL_CSV_SOURCE
    # 「最後に見たカイポケの姿」(plan) は反映のときだけ置き換える。違うファイルを
    # 読んだだけで、未送信の数が変わらないようにするため。
    held = await manual_csv.hold_upload(db, week_start=week_start, csv_text=csv_content)
    job = KaipokeJob(
        job_type="fetch",
        week_start=week_start,
        params={
            "op": "smart-preview",
            "week_start": week_start.isoformat(),
            "protected_days": [d.isoformat() for d in protected_days],
            "async": True,
            "source": _MANUAL_CSV_SOURCE,
        },
        status="completed",
        started_at=now,
        created_by_user_id=user.id,
    )
    db.add(job)
    await db.flush()
    preview.manual_csv = ManualCsvRead(
        preview_job_id=job.id,
        months=[
            ManualCsvMonthRead(month=m, rows=n, saved_at=saved_at.get(m)) for m, n in counts.items()
        ],
        week_rows=count_csv_rows(csv_content),
        warnings=[ManualCsvWarningRead(key=w.key, message=w.message) for w in warnings],
    )
    job.completed_at = datetime.now(UTC)
    job.result_summary = {
        **summary,
        "csv_sha256": held,
        "preview": preview.model_dump(mode="json", by_alias=True),
    }
    await _commit_or_409(db)
    return await _smart_preview_status_read(db, job)


#: ``KaipokeJob.params["source"]``・``CorrectionSheet.origin``: 職員が選んだ CSV から作った印。
_MANUAL_CSV_SOURCE = "manual-csv"

_MANUAL_CSV_STALE_DETAIL = (
    "読み込んでから時間がたったか、この週がほかの取り込みで変わりました。"
    "CSV をもう一度読み込んでください"
)


def _raise_if_manual_csv_sheet(origin: str | None) -> None:
    """職員の CSV から作ったシートを、確かめ (大きく減る・古い等) を通らない口で使わせない。

    送られてきた週ではなくシート自身の印で見る (別の週を渡しても抜けられない)。
    """
    if origin == _MANUAL_CSV_SOURCE:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                "保存した CSV から作った差分は、カイポケ連携の画面で CSV を読み込み、"
                "［入れ替えて取り込む］から取り込んでください"
            ),
        )


async def _manual_csv_for_apply(db: AsyncSession, payload: SmartInboundApplyRequest) -> str | None:
    """反映に使う職員の CSV。RPA で読み直す反映なら None。

    画面から来るのはプレビューのジョブの番号だけなので、週・シート・中身の一致を
    サーバーの記録で確かめ、警告 (大きく減る・別の月らしい・古い) も今の姿で見直す。
    """
    from app.services.kaipoke import manual_csv

    if payload.preview_job_id is None:
        if payload.sheet_id is not None:
            _raise_if_manual_csv_sheet(
                await db.scalar(
                    select(CorrectionSheet.origin).where(CorrectionSheet.id == payload.sheet_id)
                )
            )
        return None

    job = await db.get(KaipokeJob, payload.preview_job_id)
    summary = (job.result_summary or {}) if job is not None else {}
    shown = summary.get("preview") or {}
    if (
        job is None
        or (job.params or {}).get("op") != "smart-preview"
        or (job.params or {}).get("source") != _MANUAL_CSV_SOURCE
        or job.week_start != payload.week_start
        or shown.get("sheetId") != (str(payload.sheet_id) if payload.sheet_id else None)
        or not await _smart_preview_restorable(db, job)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_MANUAL_CSV_STALE_DETAIL)
    csv_content = await manual_csv.load_upload(
        db, week_start=payload.week_start, expected=summary.get("csv_sha256")
    )
    if csv_content is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_MANUAL_CSV_STALE_DETAIL)

    read = ManualCsvRead.model_validate(shown.get("manualCsv"))
    warnings = await manual_csv.csv_warnings(
        db,
        week_start=payload.week_start,
        csv_text=csv_content,
        saved_at={m.month: m.saved_at for m in read.months},
    )
    seen = {w.key for w in read.warnings}
    if any(w.key not in seen for w in warnings):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_MANUAL_CSV_STALE_DETAIL)
    if seen and not payload.confirm_shrink:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "選んだ CSV に、確かめが要る所があります。"
                "画面の注意を読んで、印を付けてから取り込んでください"
            ),
        )
    return csv_content


async def _settle_smart_preview_stale(db: AsyncSession) -> list[KaipokeJob]:
    return await _settle_stale_jobs(
        db,
        op="smart-preview",
        minutes=_SMART_PREVIEW_STALE_MINUTES,
        error=_SMART_PREVIEW_ORPHAN_ERROR,
    )


def _raise_if_smart_preview_running(alive: list[KaipokeJob]) -> None:
    if not alive:
        return
    other = alive[0].week_start
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            f"訪問の読み込みが既に実行中です（{other.month}/{other.day} の週）。"
            "完了してからもう一度お試しください"
            f"（{_SMART_PREVIEW_STALE_MINUTES} 分以上終わらない場合は、連携画面で"
            "実行中のジョブを取消してください）。"
        ),
    )


async def _smart_preview_status_read(
    db: AsyncSession, job: KaipokeJob
) -> SmartInboundPreviewStatusRead:
    """ジョブ行を画面向けの状況に読み替える (残骸の running はここでも failed に倒す)。"""
    summary = job.result_summary or {}
    if job.status in _ACTIVE_JOB_STATUSES:
        cutoff = datetime.now(UTC) - timedelta(minutes=_SMART_PREVIEW_STALE_MINUTES)
        if not _job_started_before(job, cutoff):
            return SmartInboundPreviewStatusRead(
                job_id=job.id, week_start=job.week_start, status="running"
            )
        # プロセス再起動でバックグラウンドが消えた — 画面を永遠に待たせない。
        job.status = "failed"
        job.completed_at = datetime.now(UTC)
        job.result_summary = {**summary, "error": _SMART_PREVIEW_ORPHAN_ERROR}
        await _commit_or_409(db)
        return SmartInboundPreviewStatusRead(
            job_id=job.id,
            week_start=job.week_start,
            status="failed",
            error=_SMART_PREVIEW_ORPHAN_ERROR,
        )
    stored = summary.get("preview")
    if job.status == "completed" and isinstance(stored, dict):
        return SmartInboundPreviewStatusRead(
            job_id=job.id,
            week_start=job.week_start,
            status="completed",
            preview=SmartInboundPreviewRead.model_validate(stored),
            completed_at=job.completed_at,
        )
    if job.status == "cancelled":
        error = "読み込みは取り消されました。もう一度読み込んでください"
    elif job.status == "completed":
        # preview 無しの completed = 汎用の後始末が先に閉じた等。結果は残っていない。
        error = "読み込みの結果を確認できませんでした。もう一度読み込んでください"
    else:
        error = str(summary.get("error") or "訪問の読み込みに失敗しました")
    return SmartInboundPreviewStatusRead(
        job_id=job.id, week_start=job.week_start, status="failed", error=error
    )


@router.get(
    "/smart-inbound-preview/status/{job_id}",
    response_model=SmartInboundPreviewStatusRead,
    summary="統合プレビューのバックグラウンド実行の状況 (admin)",
)
async def smart_inbound_preview_status(
    job_id: UUID,
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
) -> SmartInboundPreviewStatusRead:
    """ポーリング用 (RPA には触らない・軽量)。completed なら preview を返す。"""
    job = await db.scalar(select(KaipokeJob).where(KaipokeJob.id == job_id))
    if job is None or not _is_smart_preview_async(job):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="訪問の読み込みジョブが見つかりません",
        )
    return await _smart_preview_status_read(db, job)


async def _smart_preview_restorable(db: AsyncSession, job: KaipokeJob) -> bool:
    """完了済みの結果を、画面へ戻ったときに見せてよいか (PO 決定 2026-10-01)。

    * 完了から ``_SMART_PREVIEW_RESTORE_MINUTES`` 分以内
    * 差分シートがまだ取り込まれていない (applied / applying でない)
    * その後にこの週の取り込み (smart-apply 等) が走っていない
    のすべてを満たすときだけ。❸取り込むは実行時に分類と取得をやり直すので、
    古い結果を見せても適用内容は最新になる (表示は読み込んだ時刻を添える)。
    """
    stored = (job.result_summary or {}).get("preview")
    completed = job.completed_at
    if job.status != "completed" or not isinstance(stored, dict) or completed is None:
        return False
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=UTC)
    if datetime.now(UTC) - completed > timedelta(minutes=_SMART_PREVIEW_RESTORE_MINUTES):
        return False
    sheet_id = _safe_uuid(stored.get("sheetId"))
    if sheet_id is not None:
        sheet = await db.get(CorrectionSheet, sheet_id)
        if sheet is None or sheet.status in ("applied", "applying"):
            return False
    # 時刻の比較は Python 側で行う (タイムゾーン有無・精度の差を DB に持ち込まない)。
    applies = (
        await db.scalars(
            select(KaipokeJob)
            .where(
                KaipokeJob.week_start == job.week_start,
                KaipokeJob.status == "completed",
                KaipokeJob.id != job.id,
            )
            .order_by(KaipokeJob.created_at.desc())
            .limit(50)
        )
    ).all()
    for other in applies:
        if (other.params or {}).get("op") not in _INBOUND_APPLY_OPS:
            continue
        other_at = other.completed_at or other.created_at
        if other_at is not None and other_at.tzinfo is None:
            other_at = other_at.replace(tzinfo=UTC)
        if other_at is None or other_at >= completed:
            return False
    return True


@router.get(
    "/smart-inbound-preview/active",
    response_model=SmartInboundPreviewStatusRead | None,
    summary="指定週の統合プレビュー (実行中、または 30 分以内に完了したもの・admin)",
)
async def smart_inbound_preview_active(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[date, Query(alias="weekStart")],
) -> SmartInboundPreviewStatusRead | None:
    """画面を離れて戻ってきたときに使う。

    * 実行中のジョブがあれば running を返す (画面は待ち受けを再開する)。
    * なければ、30 分以内に完了した最新の結果を completed で返す
      (未取り込み・その後の取り込みなし、のときだけ)。画面は読み込んだ時刻を添えて表示する。
    * どちらもなければ null (残骸の running は failed に倒したうえで null)。
    """
    rows = (
        await db.scalars(
            select(KaipokeJob)
            .where(KaipokeJob.week_start == week_start)
            .order_by(KaipokeJob.created_at.desc())
            .limit(50)
        )
    ).all()
    mine = [j for j in rows if _is_smart_preview_async(j)]
    for job in mine:
        if job.status not in _ACTIVE_JOB_STATUSES:
            continue
        read = await _smart_preview_status_read(db, job)
        if read.status == "running":
            return read
    for job in mine:  # 新しい順 — 最新の完了だけを候補にする
        if job.status == "completed":
            if await _smart_preview_restorable(db, job):
                return await _smart_preview_status_read(db, job)
            return None
    return None


async def _fail_smart_apply(
    db: AsyncSession,
    *,
    week_start: date,
    user: User,
    detail: str,
    now: datetime,
    dry_run: bool,
) -> HTTPException:
    """smart-apply の 422 を **失敗ジョブとして履歴に残し**、返す例外を作る。

    2026-09-16 (mobile-staff-schedule-design §1 A-2): 従来は例外でジョブを作らずに
    抜けていたため、訪問の取込が丸ごと落ちても履歴には「イベント取込 完了」しか
    残らなかった (調査 §2-4)。メインの書込は rollback し、**別トランザクション**で
    failed 行だけを commit する。dry-run は「一切書き込まない」約束のため記録しない。
    """
    # rollback で ORM 属性が expire されるため、先に値を取り出しておく
    # (expire 後の user.id は同期コンテキストで再読込され MissingGreenlet になる)。
    user_id = user.id
    await db.rollback()
    if not dry_run:
        job = KaipokeJob(
            job_type="fetch",
            week_start=week_start,
            params={
                "op": "smart-apply",
                "week_start": week_start.isoformat(),
                "error": detail,
            },
            status="failed",
            started_at=now,
            completed_at=datetime.now(UTC),
            created_by_user_id=user_id,
        )
        job.result_summary = {"error": detail}
        db.add(job)
        try:
            await db.commit()
        except SQLAlchemyError:  # pragma: no cover - 履歴記録の失敗で 422 を潰さない
            logger.exception("failed to record smart-apply failure job")
            await db.rollback()
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


@router.post(
    "/smart-inbound-apply",
    response_model=SmartInboundApplyResult,
    summary="日単位ハイブリッド取り込みの適用 (admin)",
)
async def smart_inbound_apply(
    payload: SmartInboundApplyRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> SmartInboundApplyResult:
    """打刻あり日=差分シート適用・なし日=置換、を単一トランザクションで実行する。

    実行時に再分類・再取得する (プレビュー後に打刻やカイポケ入力が進んでも安全)。
    dry_run=True は一切書き込まない。
    """
    await _raise_if_source_job_running(db)
    from app.services.diff.engine import parse_csv_from_content
    from app.services.kaipoke.inbound import apply_inbound_items, inbound_week_eligible
    from app.services.kaipoke.local_diff import export_current_week_csv
    from app.services.kaipoke.replace_inbound import (
        ReplaceBlockedError,
        replace_week_from_kaipoke,
    )
    from app.services.kaipoke.sync_report_items import (
        build_report_meta,
        replace_contents,
        row_content_from_inbound_result,
        write_job_items,
    )

    week_start = payload.week_start
    if week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )
    eligible, _record = await inbound_week_eligible(db, week_start)
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_EVENTS_GATE_DETAIL,
        )

    manual_csv_content = await _manual_csv_for_apply(db, payload)

    # 実行時に再分類 (プレビュー後の打刻進行を安全側で反映)
    protected_days, replace_days = await _smart_classify(db, week_start)
    if manual_csv_content is None and replace_days:
        # この先で RPA を呼ぶ。確認画面で止まっている間は、控えを作る前に断る。
        await ensure_not_blocked(kaipoke)
    now = datetime.now(UTC)

    feasibility_before: set[str] | None = None
    if not payload.dry_run:
        # 取り込み前の実現性の指摘 (赤・黄の指紋) を覚えておく。取り込み後と比べて
        # 新しく出たものだけを知らせる (設計 schedule-feasibility-alerts-design-2026-11-01
        # §3-1)。失敗しても取り込みは止めない (None になり、結果に「確認できませんでした」)。
        from app.services.scheduling.feasibility_alerts import collect_import_baseline

        feasibility_before = await collect_import_baseline(db, week_start)

        # 取り込み前スナップショット (PO 決定 2026-08-09: 「取り込み前に戻す」用)。
        # 差分・置換のどちらの変異よりも前 = 取り込み前の盤面が丸ごと残る。
        from app.services.kaipoke.inbound_snapshot import snapshot_week

        await snapshot_week(db, week_start, kind="smart", user_id=user.id)

    # 置換対象日があるときのみ再取得 (差分のみの週は RPA 不要)
    entries = None
    if manual_csv_content is not None:
        entries = parse_csv_from_content(manual_csv_content, "kaipoke")
    elif replace_days:
        credentials = await _kaipoke_credentials(db)
        try:
            csv_content = await export_current_week_csv(
                kaipoke=kaipoke,
                week_start=week_start,
                credentials=credentials,
                db=db,
                source_op="smart-apply",
            )
        except KaipokeBusyError as exc:
            # 何も書かずに戻す。画面 (useInbound.ts) はこの detail の文字列で
            # 「❶を取り直さずに押し直せる」と判断するので、文言を変えないこと。
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="kaipoke busy"
            ) from exc
        except KaipokeApiError as exc:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        entries = parse_csv_from_content(csv_content, "kaipoke")
        if not entries:
            raise await _fail_smart_apply(
                db,
                week_start=week_start,
                user=user,
                now=now,
                dry_run=payload.dry_run,
                detail=(
                    "カイポケの現況が0件でした。カイポケにこの週のスケジュールが"
                    "入力されているか確認してください（0件での置換は安全のため拒否します）"
                ),
            )

    # 差分パート (打刻あり日・シートの include 項目を日で絞って適用)
    diff_result = None
    # レポート明細 (設計 §2) の材料: InboundItemResult と、その before/after を
    # 引くための sheet item。差分パートはブロック内スコープのため外へ持ち出す。
    diff_item_results: list[Any] = []
    diff_items_by_id: dict[str, Any] = {}
    # held 判定 (下) は **include=False も含めた** シート全体を見る必要がある。
    diff_sheet_items: list[Any] = []
    if payload.sheet_id is not None and protected_days:
        sheet = await db.scalar(
            select(CorrectionSheet)
            .where(CorrectionSheet.id == payload.sheet_id)
            .options(selectinload(CorrectionSheet.items))
            .with_for_update(of=CorrectionSheet)
            # 職員の CSV の反映では先にシートを読んでいる。行を押さえた後の状態で見る。
            .execution_options(populate_existing=True)
        )
        if sheet is None or sheet.direction != "inbound":
            raise await _fail_smart_apply(
                db,
                week_start=week_start,
                user=user,
                now=now,
                dry_run=payload.dry_run,
                detail="差分シートが見つかりません（プレビューを取り直してください）",
            )
        if sheet.status == "applied":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="sheet already applied"
            )
        diff_sheet_items = list(sheet.items)
        selected = [it for it in sheet.items if it.include]
        if selected:
            summary = await apply_inbound_items(
                db,
                items=selected,
                week_start=week_start,
                week_end=week_start + timedelta(days=6),
                days=protected_days,
                dry_run=payload.dry_run,
                now=now,
                # 「置換日 → 打刻日」へ動く date_change を差分パートで拾う
                # (smart 専用・手動 apply-inbound は従来どおり before 側だけ)。
                allow_incoming_date_change=True,
            )
            if not payload.dry_run:
                sheet.status = "applied"
            diff_item_results = list(summary.results)
            diff_items_by_id = {str(it.id): it for it in selected}
            diff_result = InboundApplyResult(
                job_id=None,
                dry_run=payload.dry_run,
                cancelled=summary.cancelled,
                updated=summary.updated,
                added=summary.added,
                skipped=summary.skipped,
                failed=summary.failed,
                results=[
                    InboundItemResultRead(
                        item_id=r.item_id,
                        action=r.action,
                        outcome=r.outcome,  # type: ignore[arg-type]
                        detail=r.detail,
                        patient_name=r.patient_name,
                        date=r.date,
                        reason=r.reason,
                    )
                    for r in summary.results
                ],
                ng_conflicts=_ng_conflicts_read(summary.ng_conflicts),
                leave_conflicts=_leave_conflicts_read(summary.leave_conflicts),
            )

    # 差分パートの書込を DB へ送り出してから置換パートへ入る (2026-09-11)。
    # セッションは autoflush=False のため、flush しないと置換の白紙化 SELECT が
    # 差分パートで動いた visit を DB 上の**移動前の日**で見てしまう:
    #   * 打刻日 → 置換日 の移動: 移動先の日で拾えず、同じ枠へカイポケ行を INSERT
    #     → UNIQUE (uq_visits_pds_group_active) 違反 → 409 で取込が丸ごとロールバック
    #   * 置換日 → 打刻日 の移動: 移動元の日で拾ってしまい (identity map が返すのは
    #     移動後のオブジェクト)、動かしたばかりの visit を白紙化で消す
    # dry_run では差分パートが何も書かないので不要。
    if not payload.dry_run and diff_result is not None and replace_days:
        try:
            await db.flush()
        except IntegrityError as exc:
            # 差分パートの書込が UNIQUE 等に触れた場合 (uq_visits_pds_group_active など)。
            # ここで握らないと置換パートの SELECT 時に同じ例外が出て 500 になる。
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "取り込みの差分反映が既存の予定と衝突しました"
                    "（同じ利用者・同じ日時の枠が重複）。"
                    "プレビューを取り直してから再実行してください"
                ),
            ) from exc

    # 未適用/未選択の跨ぎ date_change は移動元の日を白紙化しない (2026-09-11
    # レビュー指摘)。移動が採られなかった訪問は元日に残っているため、置換が
    # その日を白紙化すると訪問がそのまま消える (カイポケ現況では別の日へ動いて
    # いるので挿入もされない)。該当日は置換の対象から外して「見送る」。
    held_days = _smart_held_replace_days(
        diff_sheet_items,
        week_start=week_start,
        replace_days=replace_days,
        protected_days=protected_days,
        outcome_by_item={str(r.item_id): r.outcome for r in diff_item_results},
    )

    # 置換パート (打刻なし日)
    replace_read = None
    replace_plan = None  # レポート明細 (日ごとの内訳/対象外/新人単独) の材料
    if replace_days and entries is not None:
        try:
            plan = await replace_week_from_kaipoke(
                db,
                week_start=week_start,
                entries=entries,
                dry_run=payload.dry_run,
                now=now,
                target_days=set(replace_days) - held_days,
            )
        except ReplaceBlockedError as exc:
            raise await _fail_smart_apply(
                db,
                week_start=week_start,
                user=user,
                now=now,
                dry_run=payload.dry_run,
                detail=str(exc),
            ) from exc
        replace_plan = plan
        replace_read = _replace_result_read(plan, None)

    job_id: UUID | None = None
    feasibility_read: ImportFeasibilityRead | None = None
    if payload.dry_run:
        await db.rollback()
    else:
        # 今日の同期の基準を進める (同じトランザクション・§4-3 Q7・Q9): 置換した日は
        # 作り直した訪問で置き直し、差分の日は取り込んだ訪問の姿に進める。
        from app.services.kaipoke.daily_sync.advance import (
            advance_visits,
            applied_visit_ids,
            rebase_days,
        )

        if replace_plan is not None:
            await rebase_days(db, replace_plan.per_day, now=now)
        await advance_visits(db, applied_visit_ids(diff_item_results), now=now)
        if manual_csv_content is not None:
            from app.services.kaipoke import manual_csv

            await manual_csv.save_plan(
                db,
                week_start=week_start,
                csv_text=manual_csv_content,
                source_op=manual_csv.SOURCE_OP_APPLY,
            )
            await manual_csv.drop_upload(db, week_start=week_start)
        job = KaipokeJob(
            job_type="fetch",
            week_start=week_start,
            params={
                "op": "smart-apply",
                "week_start": week_start.isoformat(),
                "protected_days": [d.isoformat() for d in protected_days],
                "replace_days": [d.isoformat() for d in replace_days],
                # 跨ぎ date_change が未適用のため置換を見送った日 (監査用)。
                "held_days": [d.isoformat() for d in sorted(held_days)],
                **({"source": _MANUAL_CSV_SOURCE} if manual_csv_content is not None else {}),
            },
            status="completed",
            started_at=now,
            completed_at=datetime.now(UTC),
            created_by_user_id=user.id,
        )
        job.result_summary = {
            "diff": diff_result.model_dump(
                include={"cancelled", "updated", "added", "skipped", "failed"}
            )
            if diff_result
            else None,
            "replace": replace_read.model_dump(
                include={
                    "wiped",
                    "inserted",
                    "temp_courses",
                    "courses_reassigned",
                    "courses_created",
                }
            )
            if replace_read
            else None,
            "report_meta": build_report_meta("smart-apply", user=user),
        }
        db.add(job)
        await db.flush()
        # 連携結果レポートの明細 (設計 §2): 差分側は行単位、置換側は日単位
        # (+ 対象外・新人単独) — 1 ジョブに両方の kind が混ざる。
        await write_job_items(
            db,
            job.id,
            [
                row_content_from_inbound_result(r, diff_items_by_id.get(str(r.item_id)))
                for r in diff_item_results
            ]
            + (replace_contents(replace_plan) if replace_plan is not None else []),
        )
        # 要確認 (対象外/新人単独/差分失敗) は管理者へ恒久通知
        n_skipped = len(replace_read.skipped) if replace_read else 0
        n_trainee = sum(t.count for t in replace_read.trainee_solo) if replace_read else 0
        # 打刻済みのため取消/移動を見送った item (2026-10-01) は「失敗」と分けて数える
        # (取込の不具合ではなく、カイポケとの食い違いを人が確かめる項目のため)。
        from app.services.kaipoke.inbound import CHECKED_IN_REASON

        n_kept = sum(1 for r in diff_item_results if r.reason == CHECKED_IN_REASON)
        n_failed = (diff_result.failed if diff_result else 0) - n_kept
        _kept_label = f"・打刻済みのため見送り{n_kept}" if n_kept else ""
        # 置換を見送った日は通知本文にも出す (2026-09-11 レビュー指摘)。
        _held_note = (
            "\n日付変更が未適用のため置換を見送った日: "
            + "/".join(f"{d.month}/{d.day}" for d in sorted(held_days))
            if held_days
            else ""
        )
        if n_skipped or n_trainee or n_failed or n_kept:
            from app.services.checkin.notify import (
                _active_admin_manager_users,
                _create_idempotent,
            )

            users = await _active_admin_manager_users(db)
            await _create_idempotent(
                db,
                users=users,
                type_="kaipoke_import_result",
                reference_type="kaipoke_import",
                reference_id=job.id,
                title=(
                    f"取り込みの要確認（対象外{n_skipped}・新人単独{n_trainee}・失敗{n_failed}"
                    f"{_kept_label}）"
                ),
                body=(
                    f"週 {week_start.isoformat()} のハイブリッド取り込みに要確認項目があります。"
                    "連携画面で内訳を確認してください。" + _held_note
                ),
            )
        # 取り込み後の実現性の確認: 新しく出た赤・黄を記録し、ベルで 1 行知らせる。
        # 例外は中で握る (取り込みを止めない)。job.flush 済みなので取り込みの書込は判定に見える。
        from app.services.scheduling.feasibility_alerts import record_import_alerts_read

        feasibility_read = await record_import_alerts_read(
            db, week_start=week_start, job=job, before=feasibility_before
        )
        await _commit_or_409(db)
        job_id = job.id
        if replace_read is not None:
            replace_read = replace_read.model_copy(update={"job_id": job_id})

    return SmartInboundApplyResult(
        week_start=week_start,
        protected_days=protected_days,
        replace_days=replace_days,
        dry_run=payload.dry_run,
        diff=diff_result,
        replace=replace_read,
        feasibility=feasibility_read,
    )


# --- 実績だけ時刻が変わった訪問 (inbound-actual-gap-design-2026-12-07) ------------
# 取り込みの後に画面が ``/actual-gaps/check`` を呼び、カイポケの実績 CSV を読んで
# ずれを出す。取り込みの要求そのものには入れない (RPA の export が加わると、取り込みの
# 要求が Cloudflare の 100 秒を超えうるため。取り込みは実績の失敗と無関係に終わる)。


def _actual_gap_read(g) -> ActualGapRead:
    return ActualGapRead(
        visit_id=g.visit_id,
        visit_date=g.visit_date,
        patient_name=g.patient_name,
        staff_name=g.staff_name,
        plan_start=g.plan_start,
        plan_end=g.plan_end,
        actual_start=g.actual_start,
        actual_end=g.actual_end,
    )


def _overlap_read(o) -> ActualGapOverlapRead:
    return ActualGapOverlapRead(
        visit_id=o.visit_id,
        staff_name=o.staff_name,
        other_patient_name=o.other_patient_name,
        other_start=o.other_start,
        other_end=o.other_end,
    )


def _actual_gaps_read(
    week_start: date,
    result,
    *,
    months: list[str] | None = None,
    reapplied: list | None = None,
    reapply_skipped: list[tuple[Any, str]] | None = None,
    overlaps: list | None = None,
) -> ActualGapsRead:
    """``reapply_skipped`` = (ずれ, 合わせ直さなかった理由) の組。"""
    reapplied = reapplied or []
    return ActualGapsRead(
        week_start=week_start,
        checked=True,
        months=months or [],
        gaps=[_actual_gap_read(g) for g in result.gaps],
        unmatched=result.unmatched,
        checked_in=result.checked_in,
        already_aligned=result.already_aligned,
        kept_plan_count=result.kept_plan,
        reapplied_count=len(reapplied),
        reapplied=[_actual_gap_read(g) for g in reapplied],
        reapply_skipped=[
            ActualGapReapplySkippedRead(
                **_actual_gap_read(g).model_dump(by_alias=False), reason=reason
            )
            for g, reason in reapply_skipped or []
        ],
        overlaps=[_overlap_read(o) for o in overlaps or []],
    )


def _ensure_monday(week_start: date) -> None:
    if week_start.weekday() != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="weekStart は月曜日を指定してください",
        )


@router.get(
    "/kaipoke/actual-gaps",
    response_model=ActualGapsRead,
    summary="実績だけ時刻が変わった訪問の一覧 (置いてある写しから・RPA を呼ばない・admin)",
)
async def get_actual_gaps(
    db: DbDep,
    _user: Annotated[User, Depends(require_role("admin"))],
    week_start: Annotated[date, Query()],
    months: Annotated[list[ActualGapMonth] | None, Query(max_length=2)] = None,
) -> ActualGapsRead:
    """答えてあるずれは出さない (予定のままは数だけ。実績に合わせ直すのは ``/check`` だけ)。

    ``months`` = 最後の ``/check`` が返した読めた月。渡せばその月の写しだけを読む
    (``/check`` で読めなかった月の古い写しを混ぜない)。
    """
    from app.services.kaipoke.actual_gap_io import ActualGapNotChecked, list_week_gaps

    _ensure_monday(week_start)
    try:
        week = await list_week_gaps(db, week_start, jst_today(), months)
    except ActualGapNotChecked as exc:
        return ActualGapsRead(week_start=week_start, checked=False, message=exc.message)
    return _actual_gaps_read(
        week_start,
        week.result,
        months=months,
        reapply_skipped=[(g, "checked_in") for g in week.checked_in_answered],
    )


@router.post(
    "/kaipoke/actual-gaps/check",
    response_model=ActualGapsRead,
    summary="取り込みの後: カイポケの実績 CSV を読み、実績だけ時刻が変わった訪問を出す (admin)",
)
async def check_actual_gaps(
    payload: ActualGapsCheckRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> ActualGapsRead:
    """カイポケは読むだけ。実績が取れなくても失敗にせず ``checked=False`` で理由を返す。

    前に「実績に合わせる」と答えたずれで、合わせた後に取り込みがらく助の訪問を予定の時刻に
    書き戻したものは、合わせるときと同じ道でもう一度合わせる (§8)。打刻があれば合わせない。
    人が戻したものは合わせ直さず、その ``actual`` の答えを消して ``gaps`` で聞き直す
    (次の置換取込が訪問を刻印付きで作り直しても、人の判断を覆さないため)。
    自動の合わせ直しは「戻る」の redo 枝を消さない。
    返す ``months`` (読めた月) を、画面は GET・align・keep-plan へそのまま渡す。
    """
    from app.services.kaipoke.actual_gap_io import (
        MSG_ACTUAL_FAILED,
        MSG_BUSY,
        ActualGapNotChecked,
        align_visits,
        fetch_week_actuals,
        list_week_gaps,
    )

    week_start = payload.week_start
    user_id = user.id
    _ensure_monday(week_start)
    try:
        # 取り直し (段階 0) のジョブが RPA を使っている間は呼ばない (知らせなので 409 にはしない)。
        await _raise_if_source_job_running(db)
    except HTTPException:
        return ActualGapsRead(week_start=week_start, checked=False, message=MSG_BUSY)
    today = jst_today()
    try:
        # ほかの RPA のジョブ・RPA の作業が動いている間も export を呼ばず「見ていません」
        # (確かめは fetch_week_actuals の中で 1 回だけ)。
        months = await fetch_week_actuals(db, kaipoke, week_start, today)
        week = await list_week_gaps(db, week_start, today, months, forget_human_reverted=True)
    except ActualGapNotChecked as exc:
        return ActualGapsRead(week_start=week_start, checked=False, message=exc.message)
    except Exception:  # 知らせのための読み取り。取り込みの結果を壊さない
        logger.exception("actual-gaps check failed: week=%s", week_start)
        await db.rollback()
        return ActualGapsRead(week_start=week_start, checked=False, message=MSG_ACTUAL_FAILED)
    await db.commit()

    result = week.result
    reapplied: list = []
    reapply_skipped: list[tuple[Any, str]] = [(g, "checked_in") for g in week.checked_in_answered]
    overlaps: list = []
    if week.to_reapply:
        by_id = {g.visit_id: g for g in week.to_reapply}
        try:
            aligned = await align_visits(
                db,
                week_start=week_start,
                visit_ids=list(by_id),
                today=today,
                user_id=user_id,
                skip_checked_in=True,
                clear_redo=False,
                months=months,
            )
            await db.commit()
        except Exception:  # 合わせ直せなければ、人に聞く一覧へ戻す (取り込みの結果は壊さない)
            logger.exception("actual-gaps reapply failed: week=%s", week_start)
            await db.rollback()
            result.gaps = sorted(
                [*result.gaps, *week.to_reapply],
                key=lambda g: (g.visit_date, g.plan_start, g.patient_name),
            )
        else:
            reapplied = [by_id[v] for v in aligned.aligned if v in by_id]
            # 合わせ直さなかった行は理由と一緒に返す (no_longer_gap・not_planned・not_found も)。
            reapply_skipped += [(by_id[v], r) for v, r in aligned.skipped if v in by_id]
            overlaps = aligned.overlaps
    return _actual_gaps_read(
        week_start,
        result,
        months=months,
        reapplied=reapplied,
        reapply_skipped=reapply_skipped,
        overlaps=overlaps,
    )


@router.post(
    "/kaipoke/actual-gaps/align",
    response_model=ActualGapsAlignResult,
    summary="らく助の訪問を、カイポケの実績の時刻に合わせる (admin)",
)
async def align_actual_gaps(
    payload: ActualGapsAlignRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> ActualGapsAlignResult:
    """既存の「今週だけ移動」と同じ道で動かす (2 名訪問の組も一緒・操作の記録を残す)。

    打刻が付いた訪問が 1 件でもあれば何も変えずに 409。
    """
    from app.services.kaipoke.actual_gap_io import (
        ActualGapCheckedInError,
        ActualGapNotChecked,
        align_visits,
    )

    _ensure_monday(payload.week_start)
    try:
        result = await align_visits(
            db,
            week_start=payload.week_start,
            visit_ids=payload.visit_ids,
            today=jst_today(),
            user_id=user.id,
            months=payload.months,
        )
        await db.commit()
    except ActualGapCheckedInError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"打刻された訪問が {len(exc.visit_ids)} 件あります（QR の時刻が正です）。"
                "一覧を読み直してください"
            ),
        ) from exc
    except ActualGapNotChecked as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="同じ方・同じ時刻の訪問がすでにあるため、合わせられませんでした",
        ) from exc
    return ActualGapsAlignResult(
        aligned=result.aligned,
        skipped=[ActualGapSkippedRead(visit_id=v, reason=r) for v, r in result.skipped],
        overlaps=[_overlap_read(o) for o in result.overlaps],
    )


@router.post(
    "/kaipoke/actual-gaps/keep-plan",
    response_model=ActualGapsKeepPlanResult,
    summary="ずれを予定のままにすると覚える (訪問もカイポケも変えない・admin)",
)
async def keep_plan_actual_gaps(
    payload: ActualGapsAlignRequest,
    db: DbDep,
    user: Annotated[User, Depends(require_role("admin"))],
) -> ActualGapsKeepPlanResult:
    """取り込み直しても、同じずれ (日・利用者・担当・予定と実績の時刻) をもう聞かない。"""
    from app.services.kaipoke.actual_gap_io import ActualGapNotChecked, keep_plan

    _ensure_monday(payload.week_start)
    try:
        kept, skipped = await keep_plan(
            db,
            week_start=payload.week_start,
            visit_ids=payload.visit_ids,
            today=jst_today(),
            user_id=user.id,
            months=payload.months,
        )
        await db.commit()
    except ActualGapNotChecked as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except IntegrityError as exc:  # 同じずれを同時に答えた
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="同じずれへの答えを同時に受け取りました。一覧を読み直してください",
        ) from exc
    return ActualGapsKeepPlanResult(
        kept=kept,
        skipped=[ActualGapSkippedRead(visit_id=v, reason=r) for v, r in skipped],
    )
