"""［この月の同期を始める］と［実績の同期を始める］(§4-5・§5-3・Q8).

予定 (``plan``)
    * その月のカイポケの予定の CSV を読み (ジョブ ``daily-sync-read``・他のジョブが動いて
      いれば 409)、拠点の行に絞って、らく助の訪問と結んで基準 (``kaipoke_sync_base_rows``) を
      置く。設定 (``kaipoke_sync_settings.kind = plan_month``) も同じトランザクションで置く。
    * 結ぶ順: ①指紋がぴったり同じで左右に 1 つずつ → 基準 (そろっている)。
      ②残りの (日・利用者) に訪問とカイポケの行が 1 つずつ → 結ぶが、中身が違うので
      **向き不明の基準** (カイポケの指紋を空にする。次の日から「向きを選ぶ」に出る)。
      ③結べない訪問 → 向き不明の基準 (カイポケの行なし)。結べないカイポケの行 →
      向き不明の基準 (訪問なし・らく助の指紋を空にする)。
      (12/5 ディレクター決定: 結べない訪問を「らく助で足した」にしない。翌日の［送る］で
      カイポケの手の変更を送り返さないため。)
    * もう始めた月は、押しても何もしないで今の状態を返す (``needs_reseed_confirm``)。
      人が「もう一度始める」を選んだときだけ (``reseed=True``)、その月の基準を消して置き直す。
      ジョブは押したときの ``reseed`` を守る (読んでいる間に別の人が始めた月は置き直さない)。
    * 書くのは基準・設定の表だけ。らく助の訪問とカイポケには書かない。

実績 (``actual``)
    * 押した日 (JST) を「始めた日」として置く (``actual_start``)。C はその日以降の訪問だけを扱う。
    * もう始めていれば、今の状態を返す。``reseed=True`` のときだけ、押した日で置き直す。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import delete, func, select

from app.db.session import get_session_factory
from app.models.kaipoke_job import KaipokeJob
from app.models.kaipoke_sync import KaipokeSyncBaseRow, KaipokeSyncSetting
from app.models.office import Office
from app.services.kaipoke import sources
from app.services.kaipoke.csv_builder import BuildOptions, resolve_month_rows
from app.services.kaipoke.daily_sync import guards, lists
from app.services.kaipoke.daily_sync.advance import NEEDS_RESEED_KEY
from app.services.kaipoke.daily_sync.fingerprint import (
    PlanFacts,
    normalize_text,
    plan_facts_from_csv_row,
    plan_fingerprint,
)
from app.services.kaipoke.daily_sync.read import FLAG_VIEW, DailySyncError, flag_on, utcnow
from app.services.kaipoke.daily_sync.relink import match_exact
from app.services.kaipoke.sources import (
    KIND_PLAN_CSV,
    OP_DAILY_SYNC_READ,
    STATUS_OK,
    SourceFetchResult,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.kaipoke_client import KaipokeClient

logger = logging.getLogger(__name__)

FAMILY_PLAN: Final = "plan"
FAMILY_ACTUAL: Final = "actual"
#: ジョブの ``params.purpose`` (読む一覧のジョブと見分ける)。
PURPOSE_MONTH_START: Final = "month_start"


class AlreadyStartedError(Exception):
    """もう始めた月を、もう一度始めると選ばずに置こうとした。"""


#: もう始めた月を、確かめずに置こうとしたときのジョブの文言。
ALREADY_STARTED_LABEL: Final = (
    "この月はもう始めています（もう一度始めるときは、選び直してください）"
)


@dataclass
class SeedPlan:
    """月の始まりの結び方 (DB に書く前の形)。"""

    #: そろっている (指紋がぴったり同じ)。``(visit_id, local, kaipoke_row)``。
    paired: list[tuple[uuid.UUID, PlanFacts, dict[str, str]]] = field(default_factory=list)
    #: (日・利用者) で結んだが中身が違う (向き不明)。
    differs: list[tuple[uuid.UUID, PlanFacts, dict[str, str]]] = field(default_factory=list)
    #: カイポケの行と結べない訪問 (向き不明)。
    local_only: list[tuple[uuid.UUID, PlanFacts]] = field(default_factory=list)
    #: らく助の訪問と結べないカイポケの行 (向き不明)。
    kaipoke_only: list[tuple[PlanFacts, dict[str, str]]] = field(default_factory=list)
    #: 他の月の基準に結ばれている訪問 (動かした訪問・置かない)。
    based_elsewhere: int = 0
    unreadable_rows: int = 0

    def counts(self) -> dict[str, int]:
        return {
            "paired": len(self.paired),
            "differs": len(self.differs),
            "local_only": len(self.local_only),
            "kaipoke_only": len(self.kaipoke_only),
            "based_elsewhere": self.based_elsewhere,
            "unreadable_rows": self.unreadable_rows,
        }


def pair_month(
    locals_: dict[uuid.UUID, PlanFacts], kaipoke: list[tuple[PlanFacts, dict[str, str]]]
) -> SeedPlan:
    """らく助の訪問とカイポケの行を結ぶ (DB を見ない)。

    ①指紋がぴったり同じで 1 つずつ → ②(日・利用者) に 1 つずつ (向き不明) → ③残り。
    """
    plan = SeedPlan()
    local_fp = {vid: plan_fingerprint(f) for vid, f in locals_.items()}
    kp_fp = {i: plan_fingerprint(f) for i, (f, _row) in enumerate(kaipoke)}
    exact = match_exact(local_fp, kp_fp)
    for vid, idx in exact.pairs.items():
        plan.paired.append((vid, locals_[vid], kaipoke[idx][1]))
    used_kp = set(exact.pairs.values())
    by_key_local: dict[tuple[date, str], list[uuid.UUID]] = defaultdict(list)
    for vid, facts in locals_.items():
        if vid not in exact.pairs:
            by_key_local[(facts.visit_date, facts.patient)].append(vid)
    by_key_kp: dict[tuple[date, str], list[int]] = defaultdict(list)
    for idx, (facts, _row) in enumerate(kaipoke):
        if idx not in used_kp:
            by_key_kp[(facts.visit_date, facts.patient)].append(idx)
    for key, vids in by_key_local.items():
        idxs = by_key_kp.pop(key, [])
        if len(vids) == 1 and len(idxs) == 1:
            plan.differs.append((vids[0], locals_[vids[0]], kaipoke[idxs[0]][1]))
            continue
        plan.local_only.extend((vid, locals_[vid]) for vid in vids)
        plan.kaipoke_only.extend(kaipoke[i] for i in idxs)
    for idxs in by_key_kp.values():
        plan.kaipoke_only.extend(kaipoke[i] for i in idxs)
    return plan


# --- 状態 -------------------------------------------------------------------------


def _note(setting: KaipokeSyncSetting | None) -> dict[str, Any]:
    if setting is None or not setting.note:
        return {}
    try:
        value = json.loads(setting.note)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def plan_month_setting(
    db: AsyncSession, office_id: uuid.UUID, first: date
) -> KaipokeSyncSetting | None:
    return await db.scalar(
        select(KaipokeSyncSetting).where(
            KaipokeSyncSetting.office_id == office_id,
            KaipokeSyncSetting.kind == "plan_month",
            KaipokeSyncSetting.effective_date == first,
        )
    )


async def _actual_setting(db: AsyncSession, office_id: uuid.UUID) -> KaipokeSyncSetting | None:
    return await db.scalar(
        select(KaipokeSyncSetting)
        .where(KaipokeSyncSetting.office_id == office_id, KaipokeSyncSetting.kind == "actual_start")
        .order_by(KaipokeSyncSetting.effective_date.desc())
        .limit(1)
    )


def _setting_view(setting: KaipokeSyncSetting | None) -> dict[str, Any] | None:
    if setting is None:
        return None
    return {
        "effective_date": setting.effective_date.isoformat(),
        "started_at": setting.started_at.isoformat(),
        "started_by_user_id": str(setting.started_by_user_id)
        if setting.started_by_user_id
        else None,
        "counts": _note(setting).get("counts"),
    }


async def month_state(db: AsyncSession, office_id: uuid.UUID, first: date) -> dict[str, Any]:
    """1 か月の予定の同期の状態 (始めたか・いつ・誰が・結んだ数・今の基準の行の数)。"""
    setting = await plan_month_setting(db, office_id, first)
    base_rows = await db.scalar(
        select(func.count())
        .select_from(KaipokeSyncBaseRow)
        .where(KaipokeSyncBaseRow.office_id == office_id, KaipokeSyncBaseRow.month_start == first)
    )
    return {
        "month": lists.month_label(first),
        "started": setting is not None,
        "setting": _setting_view(setting),
        "base_rows": int(base_rows or 0),
        # 今の画面の取り込みの後に基準を進められなかった (advance.py)。もう一度始めると消える。
        "needs_reseed": bool(_note(setting).get(NEEDS_RESEED_KEY)),
    }


async def actual_state(db: AsyncSession, office_id: uuid.UUID) -> dict[str, Any]:
    setting = await _actual_setting(db, office_id)
    return {"started": setting is not None, "setting": _setting_view(setting)}


async def overview(
    db: AsyncSession, office_id: uuid.UUID, *, today: date, months_back: int = 1, ahead: int = 3
) -> dict[str, Any]:
    """連携の画面に出す、前の月〜3 か月先の予定の状態と、実績の状態。"""
    if not await flag_on(db, office_id, FLAG_VIEW):
        raise DailySyncError(404, "この拠点では今日の同期を使っていません")
    first = today.replace(day=1)
    for _ in range(months_back):
        first = (first - timedelta(days=1)).replace(day=1)
    months: list[dict[str, Any]] = []
    for _ in range(months_back + 1 + ahead):
        months.append(await month_state(db, office_id, first))
        first = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    running = next(
        (
            job
            for job in await sources.active_rpa_jobs(db)
            if (job.params or {}).get("purpose") == PURPOSE_MONTH_START
            and (job.params or {}).get("office_id") == str(office_id)
        ),
        None,
    )
    return {
        "today": today.isoformat(),
        "months": months,
        "actual": await actual_state(db, office_id),
        "running_job_id": str(running.id) if running is not None else None,
    }


# --- 実績 -------------------------------------------------------------------------


async def start_actual(
    db: AsyncSession, *, office_id: uuid.UUID, user_id: uuid.UUID | None, reseed: bool
) -> dict[str, Any]:
    """［実績の同期を始める］: 押した日 (JST) を始めた日として置く。"""
    office = await db.get(Office, office_id)
    if office is None or not await flag_on(db, office_id, FLAG_VIEW):
        raise DailySyncError(404, "この拠点では今日の同期を使っていません")
    current = await _actual_setting(db, office_id)
    if current is not None and not reseed:
        return {"done": False, "needs_reseed_confirm": True, **await actual_state(db, office_id)}
    now = utcnow()
    today = guards.jst_today(now)
    same_day = await db.scalar(
        select(KaipokeSyncSetting).where(
            KaipokeSyncSetting.office_id == office_id,
            KaipokeSyncSetting.kind == "actual_start",
            KaipokeSyncSetting.effective_date == today,
        )
    )
    if same_day is not None:
        same_day.started_at = now
        same_day.started_by_user_id = user_id
    else:
        db.add(
            KaipokeSyncSetting(
                office_id=office_id,
                kind="actual_start",
                effective_date=today,
                started_at=now,
                started_by_user_id=user_id,
            )
        )
    await db.commit()
    return {"done": True, "needs_reseed_confirm": False, **await actual_state(db, office_id)}


# --- 予定 -------------------------------------------------------------------------


def parse_month(value: str) -> date:
    try:
        year, mon = value.split("-")
        return date(int(year), int(mon), 1)
    except ValueError as exc:
        raise DailySyncError(422, f"月は YYYY-MM で指定してください: {value}") from exc


async def start_plan(
    db: AsyncSession,
    *,
    office_id: uuid.UUID,
    first: date,
    user_id: uuid.UUID | None,
    reseed: bool,
) -> dict[str, Any]:
    """［この月の同期を始める］: もう始めていれば状態だけ返す。始めるならジョブを立てる。"""
    office = await db.get(Office, office_id)
    if office is None or not await flag_on(db, office_id, FLAG_VIEW):
        raise DailySyncError(404, "この拠点では今日の同期を使っていません")
    state = await month_state(db, office_id, first)
    if state["started"] and not reseed:
        return {"job_id": None, "needs_reseed_confirm": True, "state": state}
    await db.commit()
    job = await sources.start_source_job(
        db,
        op=OP_DAILY_SYNC_READ,
        week_start=first - timedelta(days=first.weekday()),
        user_id=user_id,
        params={
            "purpose": PURPOSE_MONTH_START,
            "office_id": str(office_id),
            "month": first.isoformat(),
            "reseed": reseed,
        },
        total=1,
    )
    return {"job_id": str(job.id), "needs_reseed_confirm": False, "state": state}


async def _local_month(
    db: AsyncSession, office_id: uuid.UUID, first: date
) -> dict[uuid.UUID, PlanFacts]:
    from app.services.kaipoke.csv_builder import HEADER, row_to_cells

    rows = await resolve_month_rows(
        db,
        BuildOptions(
            year=first.year, month=first.month, office_id=office_id, include_unassigned=True
        ),
    )
    out: dict[uuid.UUID, PlanFacts] = {}
    for row in rows:
        if row.visit_id is None:
            continue
        cells = dict(zip(HEADER, row_to_cells(row), strict=True))
        out[row.visit_id] = plan_facts_from_csv_row(cells, first)
    return out


async def seed_plan_month(
    db: AsyncSession,
    *,
    office: Office,
    first: date,
    csv_rows: list[dict[str, Any]],
    user_id: uuid.UUID | None,
    now: datetime,
    reseed: bool = True,
) -> SeedPlan:
    """読んだカイポケの行から、その月の基準と設定を置き直して commit する。

    拠点の行に絞って 0 行なのに、訪問か今の基準があれば ``lists.OfficeNameMismatchError``
    (何も消さない・設計 §5-1)。``reseed=False`` でもう始めた月なら ``AlreadyStartedError``
    (ジョブを立てた後に別の人が始めたとき・何も書かない)。
    """
    if not reseed and await plan_month_setting(db, office.id, first) is not None:
        raise AlreadyStartedError
    office_name = normalize_text(office.kaipoke_name or office.name or "")
    kaipoke: list[tuple[PlanFacts, dict[str, str]]] = []
    unreadable = 0
    for raw in csv_rows:
        row = {str(k): str(v or "") for k, v in raw.items()}
        if normalize_text(row.get("事業所名")) != office_name:
            continue
        try:
            kaipoke.append((plan_facts_from_csv_row(row, first), row))
        except ValueError:
            unreadable += 1
    locals_ = await _local_month(db, office.id, first)
    has_bases = bool(
        await db.scalar(
            select(func.count())
            .select_from(KaipokeSyncBaseRow)
            .where(
                KaipokeSyncBaseRow.office_id == office.id, KaipokeSyncBaseRow.month_start == first
            )
        )
    )
    if not kaipoke and not unreadable and (locals_ or has_bases):
        names: list[str] = []
        for raw in csv_rows:
            name = normalize_text(raw.get("事業所名"))
            if name and name not in names:
                names.append(name)
        raise lists.OfficeNameMismatchError(office_name, names[:5])

    # その月の基準を消してから置き直す (もう一度始める)。他の月の基準に結ばれた訪問は置かない。
    await db.execute(
        delete(KaipokeSyncBaseRow)
        .where(KaipokeSyncBaseRow.office_id == office.id, KaipokeSyncBaseRow.month_start == first)
        .execution_options(synchronize_session=False)
    )
    elsewhere: set[uuid.UUID] = set()
    if locals_:
        elsewhere = {
            vid
            for vid in (
                await db.scalars(
                    select(KaipokeSyncBaseRow.visit_id).where(
                        KaipokeSyncBaseRow.visit_id.in_(list(locals_))
                    )
                )
            ).all()
            if vid is not None
        }
    plan = pair_month({k: v for k, v in locals_.items() if k not in elsewhere}, kaipoke)
    plan.based_elsewhere = len(elsewhere)
    plan.unreadable_rows = unreadable

    def add(
        *,
        visit_id: uuid.UUID | None,
        local: PlanFacts | None,
        row: dict[str, str] | None,
        local_fp: str | None,
        kaipoke_fp: str | None,
        visit_date: date,
    ) -> None:
        db.add(
            KaipokeSyncBaseRow(
                office_id=office.id,
                month_start=first,
                visit_date=visit_date,
                visit_id=visit_id,
                local_fingerprint=local_fp,
                local_values=local.as_dict() if local is not None else None,
                kaipoke_row=row,
                kaipoke_fingerprint=kaipoke_fp,
                synced_at=now,
                synced_by="month_start",
            )
        )

    for vid, local, row in plan.paired:
        fp = plan_fingerprint(local)
        add(
            visit_id=vid,
            local=local,
            row=row,
            local_fp=fp,
            kaipoke_fp=fp,
            visit_date=local.visit_date,
        )
    for vid, local, row in plan.differs:
        # 中身が違う: どちらが正か分からない → カイポケの指紋を空にして向き不明にする。
        add(
            visit_id=vid,
            local=local,
            row=row,
            local_fp=plan_fingerprint(local),
            kaipoke_fp=None,
            visit_date=local.visit_date,
        )
    for vid, local in plan.local_only:
        add(
            visit_id=vid,
            local=local,
            row=None,
            local_fp=plan_fingerprint(local),
            kaipoke_fp=None,
            visit_date=local.visit_date,
        )
    for facts, row in plan.kaipoke_only:
        add(
            visit_id=None,
            local=None,
            row=row,
            local_fp=None,
            kaipoke_fp=plan_fingerprint(facts),
            visit_date=facts.visit_date,
        )

    setting = await plan_month_setting(db, office.id, first)
    note = json.dumps({"counts": plan.counts()}, ensure_ascii=False)
    if setting is None:
        db.add(
            KaipokeSyncSetting(
                office_id=office.id,
                kind="plan_month",
                effective_date=first,
                started_at=now,
                started_by_user_id=user_id,
                note=note,
            )
        )
    else:
        setting.started_at = now
        setting.started_by_user_id = user_id
        setting.note = note
    await db.commit()
    return plan


async def run_plan_seed(
    db: AsyncSession, client: KaipokeClient, job_id: uuid.UUID
) -> dict[str, Any] | None:
    """ジョブ: その月の予定の CSV を読み、基準を置く。ジョブは必ず決着させる。"""
    job = await db.get(KaipokeJob, job_id, populate_existing=True)
    if job is None or job.status != "running":
        await db.rollback()
        return None
    params = job.params or {}
    office_id = uuid.UUID(str(params["office_id"]))
    first = date.fromisoformat(str(params["month"]))
    user_id = job.created_by_user_id
    # 押したときに人が「もう一度始める」と確かめたか (始めていない月は False で来る)。
    reseed = bool(params.get("reseed"))
    results: list[SourceFetchResult] = []
    error: str | None = None
    counts: dict[str, int] | None = None
    try:
        result = await sources.fetch_month_csv(
            db, client, KIND_PLAN_CSV, lists.month_label(first), job_id=job_id
        )
        results.append(result)
        if result.status != STATUS_OK:
            error = (
                f"カイポケを読めませんでした: {lists.month_label(first)}"
                f"（{'空でした' if result.status == sources.STATUS_EMPTY else result.error or '失敗'}）"
            )
        else:
            office = await db.get(Office, office_id)
            if office is None:
                error = "拠点が見つかりません"
            else:
                from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot

                snap = (
                    await db.get(KaipokeSourceSnapshot, result.snapshot_id)
                    if result.snapshot_id
                    else None
                )
                plan = await seed_plan_month(
                    db,
                    office=office,
                    first=first,
                    csv_rows=list(snap.rows or []) if snap is not None else [],
                    user_id=user_id,
                    now=utcnow(),
                    reseed=reseed,
                )
                counts = plan.counts()
    except lists.OfficeNameMismatchError:
        await db.rollback()
        error = lists.STOP_LABELS[lists.STOP_OFFICE_NAME_MISMATCH]
    except AlreadyStartedError:
        await db.rollback()
        error = ALREADY_STARTED_LABEL
    except sources.SourceJobCancelledError:
        await db.rollback()
        error = "止められました"
    except asyncio.CancelledError:
        await asyncio.shield(sources.finish_source_job(db, job_id, results, error="中断されました"))
        raise
    except Exception as exc:  # noqa: BLE001 — 黙って死なせない (running が残る)
        await db.rollback()
        logger.warning("daily sync month start job %s failed: %s", job_id, exc)
        error = f"基準を置く途中で失敗しました: {str(exc)[:200]}"
    await asyncio.shield(sources.finish_source_job(db, job_id, results, error=error))
    return {"counts": counts, "error": error}


async def run_plan_seed_job(*, job_id: uuid.UUID, client: KaipokeClient) -> None:
    async with get_session_factory()() as db:
        await run_plan_seed(db, client, job_id)


async def seed_job_view(db: AsyncSession, job_id: uuid.UUID) -> dict[str, Any]:
    """始めるジョブの進み具合と、その月の状態。"""
    job = await db.get(KaipokeJob, job_id, populate_existing=True)
    params = (job.params or {}) if job is not None else {}
    if job is None or params.get("purpose") != PURPOSE_MONTH_START:
        raise DailySyncError(404, "そのジョブはありません")
    office_id = uuid.UUID(str(params["office_id"]))
    if not await flag_on(db, office_id, FLAG_VIEW):
        raise DailySyncError(404, "そのジョブはありません")
    first = date.fromisoformat(str(params["month"]))
    summary = job.result_summary or {}
    return {
        "job": {
            "id": str(job.id),
            "status": job.status,
            "error": summary.get("error"),
        },
        "state": await month_state(db, office_id, first),
    }


__all__ = [
    "ALREADY_STARTED_LABEL",
    "AlreadyStartedError",
    "FAMILY_ACTUAL",
    "FAMILY_PLAN",
    "PURPOSE_MONTH_START",
    "SeedPlan",
    "actual_state",
    "month_state",
    "overview",
    "pair_month",
    "parse_month",
    "run_plan_seed",
    "run_plan_seed_job",
    "seed_job_view",
    "seed_plan_month",
    "start_actual",
    "start_plan",
]
