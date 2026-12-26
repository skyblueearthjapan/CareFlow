"""「今日の同期」の API (段階 1c: 一覧を読むだけ).

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §7-2・§10-4。
登録は ``api/v1/__init__.py`` で ``prefix="/integrations/daily-sync"``。

* ``POST /{kind}/read`` — カイポケを読んで一覧を作るジョブを立てる (202)。
  ``kind`` = ``plan_import``・``plan_send``・``actual_send``。旗 ``kaipoke_daily_sync`` が
  その拠点で OFF なら 404。他のジョブが動いていれば 409。
* ``GET /{kind}/read/{job_id}`` — 進み具合と、できていれば一覧。
* ``PATCH /items/{item_id}`` — 一覧の行の印・向きを残す (``kaipoke_daily_sync_items`` だけ)。
* ``GET /months`` — 連携の画面の［この月の同期を始める］の状態 (前の月〜3 か月先・実績)。
* ``POST /months/{month}/start``・``GET /months/start/{job_id}`` — 月の予定の基準を置く
  (カイポケの CSV を読むジョブ)。もう始めた月は ``reseed`` が無ければ状態だけ返す。
* ``POST /actual/start`` — 実績の同期を始めた日 (押した日・JST) を置く。

管理者だけ。らく助の訪問・イベント・実績とカイポケには書かない (書くのは今日の同期の表だけ)。
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from app.core.deps import DbDep, require_role
from app.models.user import User
from app.services.kaipoke.daily_sync import guards, seed
from app.services.kaipoke.daily_sync import items as items_svc
from app.services.kaipoke.daily_sync import read as svc
from app.services.kaipoke.human_check import ensure_not_blocked
from app.services.kaipoke.sources import RpaJobConflictError, evening_warning
from app.services.kaipoke_client import KaipokeClient, get_kaipoke_client

router = APIRouter()

AdminDep = Annotated[User, Depends(require_role("admin"))]
Kind = Literal["plan_import", "plan_send", "actual_send"]


def _kaipoke_dep() -> KaipokeClient:
    """RPA のクライアント (試験は ``kaipoke_client.set_test_client`` で差し替える)。"""
    return get_kaipoke_client()


async def _kaipoke_ready_dep(
    kaipoke: Annotated[KaipokeClient, Depends(_kaipoke_dep)],
) -> KaipokeClient:
    """カイポケへ行く操作を始める口用: 確認画面で止まっている間は 503 で断る。"""
    await ensure_not_blocked(kaipoke)
    return kaipoke


KaipokeDep = Annotated[KaipokeClient, Depends(_kaipoke_ready_dep)]


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    office_id: uuid.UUID
    #: 取り込む＝today・tomorrow・this_week／送る・実績＝day・week・month。
    range: Literal["today", "tomorrow", "this_week", "day", "week", "month"]
    #: 送る・実績の範囲の中の 1 日 (省略は送る＝今日・実績＝前の日・JST)。
    date: dt.date | None = None


def _raise(exc: svc.DailySyncError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.post(
    "/{kind}/read",
    status_code=status.HTTP_202_ACCEPTED,
    summary="今日の同期: カイポケを読んで確かめの一覧を作る (ジョブ・admin・見るだけ)",
)
async def start_read(
    kind: Kind,
    body: ReadRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: AdminDep,
    kaipoke: KaipokeDep,
) -> dict[str, Any]:
    try:
        job, run = await svc.start_read(
            db,
            kind=kind,
            office_id=body.office_id,
            range_name=body.range,
            anchor=body.date,
            user_id=user.id,
        )
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc
    except RpaJobConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    background.add_task(svc.run_read_job, job_id=job.id, client=kaipoke)
    return {
        "job_id": str(job.id),
        "run_id": str(run.id),
        "kind": kind,
        "status": job.status,
        "range": (run.stage_results or {}).get("range"),
        "evening_warning": evening_warning(),
    }


@router.get(
    "/{kind}/read/{job_id}",
    summary="今日の同期: 読むジョブの進み具合と確かめの一覧 (admin)",
)
async def get_read(kind: Kind, job_id: uuid.UUID, db: DbDep, _user: AdminDep) -> dict[str, Any]:
    try:
        return await svc.read_view(db, kind=kind, job_id=job_id)
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool | None = None
    #: 向きを選ぶ行 (両方で変えた・向き不明) だけ。``none`` = 向きを外す (印も外れる)。
    direction: Literal["in", "out", "none"] | None = None


@router.patch(
    "/items/{item_id}",
    summary="今日の同期: 一覧の行の印・向きを残す (admin・今日の同期の表だけに書く)",
)
async def patch_item(
    item_id: uuid.UUID, body: ItemPatch, db: DbDep, _user: AdminDep
) -> dict[str, Any]:
    try:
        item = await items_svc.update_item(
            db, item_id, checked=body.checked, direction=body.direction
        )
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc
    return svc.item_view(item)


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    office_id: uuid.UUID
    #: もう始めた月・実績を、置き直すと人が確かめたときだけ True。
    reseed: bool = False


@router.get("/months", summary="今日の同期: 月の同期の状態 (前の月〜3 か月先・実績・admin)")
async def get_months(office_id: uuid.UUID, db: DbDep, _user: AdminDep) -> dict[str, Any]:
    try:
        return await seed.overview(db, office_id, today=guards.jst_today(svc.utcnow()))
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc


@router.post(
    "/months/{month}/start",
    summary="今日の同期: この月の同期を始める (カイポケの予定を読んで基準を置く・admin)",
)
async def start_month(
    month: str,
    body: StartRequest,
    background: BackgroundTasks,
    db: DbDep,
    user: AdminDep,
    kaipoke: KaipokeDep,
) -> dict[str, Any]:
    try:
        first = seed.parse_month(month)
        started = await seed.start_plan(
            db, office_id=body.office_id, first=first, user_id=user.id, reseed=body.reseed
        )
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc
    except RpaJobConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if started["job_id"] is not None:
        background.add_task(
            seed.run_plan_seed_job, job_id=uuid.UUID(started["job_id"]), client=kaipoke
        )
    return {**started, "evening_warning": evening_warning()}


@router.get(
    "/months/start/{job_id}",
    summary="今日の同期: この月の同期を始めるジョブの進み具合 (admin)",
)
async def get_month_start(job_id: uuid.UUID, db: DbDep, _user: AdminDep) -> dict[str, Any]:
    try:
        return await seed.seed_job_view(db, job_id)
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc


@router.post(
    "/actual/start",
    summary="今日の同期: 実績の同期を始める (押した日を始めた日にする・admin)",
)
async def start_actual(body: StartRequest, db: DbDep, user: AdminDep) -> dict[str, Any]:
    try:
        return await seed.start_actual(
            db, office_id=body.office_id, user_id=user.id, reseed=body.reseed
        )
    except svc.DailySyncError as exc:
        raise _raise(exc) from exc
