"""「今日の同期」の API (段階 1c: 一覧を読むだけ).

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §7-2・§10-4。
登録は ``api/v1/__init__.py`` で ``prefix="/integrations/daily-sync"``。

* ``POST /{kind}/read`` — カイポケを読んで一覧を作るジョブを立てる (202)。
  ``kind`` = ``plan_import``・``plan_send``・``actual_send``。旗 ``kaipoke_daily_sync`` が
  その拠点で OFF なら 404。他のジョブが動いていれば 409。
* ``GET /{kind}/read/{job_id}`` — 進み具合と、できていれば一覧。

管理者だけ。らく助の訪問・イベント・実績とカイポケには書かない。
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from app.core.deps import DbDep, require_role
from app.models.user import User
from app.services.kaipoke.daily_sync import read as svc
from app.services.kaipoke.sources import RpaJobConflictError, evening_warning
from app.services.kaipoke_client import KaipokeClient, get_kaipoke_client

router = APIRouter()

AdminDep = Annotated[User, Depends(require_role("admin"))]
Kind = Literal["plan_import", "plan_send", "actual_send"]


def _kaipoke_dep() -> KaipokeClient:
    """RPA のクライアント (試験は ``kaipoke_client.set_test_client`` で差し替える)。"""
    return get_kaipoke_client()


KaipokeDep = Annotated[KaipokeClient, Depends(_kaipoke_dep)]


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
