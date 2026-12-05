"""今の画面での取り込みの後に、予定の基準を進める (§4-3・§4-4・Q7・Q9).

今の連携の画面 (``/apply-inbound``・``/smart-inbound-apply``・``/replace-inbound``) で
取り込んだ訪問は、らく助がカイポケの姿にそろったので、基準をその姿に進める。
呼び出し側の**同じトランザクションの中で**呼ぶ (commit は呼び出し側)。

* 基準を進めることで、取り込みそのものを止めない (12/5 ディレクター決定)。基準の仕事は
  ``begin_nested`` (SAVEPOINT) の中で行い、途中で失敗したらその分だけ戻して記録に残し、
  その拠点・月の設定に「もう一度始める必要がある」(``needs_reseed``) の印を付ける。
  基準の表が無い (migration 0111 を当てる前) ときも、黙って何もしない。
* 進めるのは、今日の同期の旗 (``kaipoke_daily_sync``) が ON の拠点で、基準を始めた月
  (``plan_month``) の訪問だけ。旗が OFF の拠点は、基準の表に一切触れない (前と同じ動き)。
* 作るのは、取り込んだ訪問・置き直す日の行だけ (月の全部は作らない)。
* 差分の取り込み (``advance_visits``): 結果の ``outcome`` が取消・変更・追加の行の
  ``visit_id``・``moved_visit_id``・``partner_visit_ids`` だけ (見送り・失敗は進めない)。
  - 取消・論理削除になった訪問: 基準の行を消す (らく助・カイポケのどちらにも無い)。
  - それ以外: らく助の今の姿を、らく助とカイポケの両方の基準にする (カイポケの行の形は
    らく助から作った CSV の行)。同じ中身の「カイポケだけ」の基準 (訪問なし) を 1 つ消す
    (取り込んで訪問ができたので、二重に結ばないため。同じ中身が 2 つあれば 1 つは残す)。
  - 始めていない月へ動いた訪問: 基準の行を消す (見る月の外へ出た)。
* 置換の取り込み (``rebase_days``): 訪問が作り直されるので、その日の基準を拠点ごとに
  消し、今の訪問で置き直す (Q9: 作り直した訪問の番号で基準を書き直す)。

取り込んだ後にカイポケとらく助の形が違って残る行 (映せない違い) は、次に一覧を開くと
「カイポケで変わった」として出る (隠さない側)。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.models.kaipoke_sync import KaipokeSyncBaseRow, KaipokeSyncSetting
from app.models.patient import Patient
from app.models.visit import VISIT_STATUS_CANCELLED, Visit
from app.services.kaipoke.csv_builder import (
    HEADER,
    BuildOptions,
    resolve_month_rows,
    row_to_cells,
)
from app.services.kaipoke.daily_sync.fingerprint import (
    plan_facts_from_csv_row,
    plan_fingerprint,
)
from app.services.kaipoke.daily_sync.read import FLAG_VIEW, flag_on

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

#: 基準を進める取り込みの結果 (見送り・失敗は進めない)。
APPLIED_OUTCOMES: Final = ("cancelled", "updated", "added")
#: 設定 (``kaipoke_sync_settings.note`` の JSON) の「もう一度始める必要がある」の鍵。
NEEDS_RESEED_KEY: Final = "needs_reseed"

#: (拠点, 月の 1 日)。
_MonthKey = tuple[uuid.UUID, date]


def applied_visit_ids(results: Iterable[Any]) -> set[uuid.UUID]:
    """``InboundItemResult`` の並びから、基準を進める訪問の番号を集める。"""
    out: set[uuid.UUID] = set()
    for r in results:
        if getattr(r, "outcome", None) not in APPLIED_OUTCOMES:
            continue
        for raw in (
            getattr(r, "visit_id", ""),
            getattr(r, "moved_visit_id", ""),
            *(getattr(r, "partner_visit_ids", None) or []),
        ):
            if raw:
                try:
                    out.add(uuid.UUID(str(raw)))
                except ValueError:
                    continue
    return out


async def _savepoint[T](
    db: AsyncSession, what: str, work: Callable[[], Awaitable[T]]
) -> tuple[bool, T | None]:
    """``work`` を SAVEPOINT の中で行う。失敗すればその分だけ戻し、記録して ``(False, None)``。

    取り込み (呼び出し側のトランザクション) は止めない。表が無い (migration 前) のときも同じ。
    """
    try:
        async with db.begin_nested():
            return True, await work()
    except Exception:  # noqa: BLE001 — 基準のことで取り込みを止めない (12/5 ディレクター決定)
        logger.warning("daily sync: 基準を進められませんでした (%s)", what, exc_info=True)
        return False, None


def _month_first(day: date) -> date:
    return day.replace(day=1)


async def _active_months(db: AsyncSession, firsts: Iterable[date]) -> set[_MonthKey]:
    """旗が ON の拠点で、基準を始めた (拠点, 月) を集める (1 回の呼び出しで 1 度だけ読む)。"""
    wanted = sorted(set(firsts))
    if not wanted:
        return set()
    rows = (
        await db.execute(
            select(KaipokeSyncSetting.office_id, KaipokeSyncSetting.effective_date).where(
                KaipokeSyncSetting.kind == "plan_month",
                KaipokeSyncSetting.effective_date.in_(wanted),
            )
        )
    ).all()
    flags: dict[uuid.UUID, bool] = {}
    out: set[_MonthKey] = set()
    for office_id, first in rows:
        if office_id not in flags:
            flags[office_id] = await flag_on(db, office_id, FLAG_VIEW)
        if flags[office_id]:
            out.add((office_id, first))
    return out


async def _cells(
    db: AsyncSession, key: _MonthKey, visit_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, str]]:
    """その拠点・月の、渡した訪問だけの CSV の行 (訪問ごと)。月の全部は作らない。"""
    office_id, first = key
    ids = frozenset(visit_ids)
    if not ids:
        return {}
    # 同じセッションに読み込み済みの訪問は ``patient`` が読まれていない (noload) ことが
    # あり、``resolve_month_rows`` はそれを読み直さない (行が落ちる)。その訪問だけ利用者
    # ごと読み直しておく (呼び出し側で flush 済みなので、書きかけの値は失わない)。
    await db.execute(
        select(Visit)
        .where(Visit.id.in_(list(ids)))
        .options(selectinload(Visit.patient))
        .execution_options(populate_existing=True)
    )
    rows = await resolve_month_rows(
        db,
        BuildOptions(
            year=first.year,
            month=first.month,
            office_id=office_id,
            include_unassigned=True,
            visit_ids=ids,
        ),
    )
    return {
        r.visit_id: dict(zip(HEADER, row_to_cells(r), strict=True))
        for r in rows
        if r.visit_id is not None
    }


async def _drop_base(db: AsyncSession, visit_id: uuid.UUID, offices: set[uuid.UUID]) -> None:
    """訪問の基準を消す (旗が ON で基準を始めた拠点の行だけ)。"""
    await db.execute(
        delete(KaipokeSyncBaseRow)
        .where(KaipokeSyncBaseRow.visit_id == visit_id, KaipokeSyncBaseRow.office_id.in_(offices))
        .execution_options(synchronize_session=False)
    )


async def _upsert(
    db: AsyncSession,
    *,
    visit: Visit,
    office_id: uuid.UUID,
    first: date,
    cells: dict[str, str],
    now: datetime,
) -> None:
    facts = plan_facts_from_csv_row(cells, first)
    fp = plan_fingerprint(facts)
    # 同じ中身の「カイポケだけ」の基準を 1 つ消す (取り込んだ 1 行で訪問が 1 つできた)。
    # 同じ中身が 2 つあれば、もう 1 つはまだ結べていないカイポケの行として残す。
    kp_only = await db.scalar(
        select(KaipokeSyncBaseRow.id)
        .where(
            KaipokeSyncBaseRow.office_id == office_id,
            KaipokeSyncBaseRow.month_start == first,
            KaipokeSyncBaseRow.visit_id.is_(None),
            KaipokeSyncBaseRow.kaipoke_fingerprint == fp,
        )
        .order_by(KaipokeSyncBaseRow.synced_at, KaipokeSyncBaseRow.id)
        .limit(1)
    )
    if kp_only is not None:
        await db.execute(
            delete(KaipokeSyncBaseRow)
            .where(KaipokeSyncBaseRow.id == kp_only)
            .execution_options(synchronize_session=False)
        )
    base = await db.scalar(
        select(KaipokeSyncBaseRow).where(KaipokeSyncBaseRow.visit_id == visit.id)
    )
    if base is None:
        base = KaipokeSyncBaseRow(office_id=office_id, visit_id=visit.id)
        db.add(base)
    base.office_id = office_id
    base.month_start = first
    base.visit_date = facts.visit_date
    base.local_fingerprint = fp
    base.local_values = facts.as_dict()
    base.kaipoke_row = dict(cells)
    base.kaipoke_fingerprint = fp
    base.synced_at = now
    base.synced_by = "screen"
    base.local_pending = False
    base.held_kaipoke_fingerprint = None
    base.held_reason = None


async def mark_needs_reseed(
    db: AsyncSession, keys: Iterable[_MonthKey], *, reason: str, now: datetime
) -> None:
    """拠点・月の設定に「もう一度始める必要がある」の印を付ける (note の JSON・commit しない)。

    印は、その月をもう一度始める (``seed_plan_month`` が note を書き直す) と消える。
    """
    for office_id, first in sorted(set(keys)):
        setting = await db.scalar(
            select(KaipokeSyncSetting).where(
                KaipokeSyncSetting.office_id == office_id,
                KaipokeSyncSetting.kind == "plan_month",
                KaipokeSyncSetting.effective_date == first,
            )
        )
        if setting is None:
            continue
        try:
            note = json.loads(setting.note) if setting.note else {}
        except ValueError:
            note = {}
        if not isinstance(note, dict):
            note = {}
        note[NEEDS_RESEED_KEY] = {"at": now.isoformat(), "reason": reason[:200]}
        setting.note = json.dumps(note, ensure_ascii=False)
    await db.flush()


async def _fail(db: AsyncSession, keys: set[_MonthKey], what: str, now: datetime) -> None:
    if not keys:
        return
    await _savepoint(
        db,
        f"{what}: 印を付ける",
        lambda: mark_needs_reseed(db, keys, reason=f"{what}で基準を進められませんでした", now=now),
    )


# --- 差分の取り込み -------------------------------------------------------------------


async def _active_offices(db: AsyncSession) -> set[uuid.UUID]:
    """旗が ON で、基準を始めた月が 1 つでもある拠点 (無ければ訪問を読み直さずに終える)。"""
    offices = (
        await db.scalars(
            select(KaipokeSyncSetting.office_id)
            .where(KaipokeSyncSetting.kind == "plan_month")
            .distinct()
        )
    ).all()
    return {o for o in offices if await flag_on(db, o, FLAG_VIEW)}


async def _plan_visits(
    db: AsyncSession, ids: list[uuid.UUID]
) -> tuple[set[_MonthKey], list[tuple[Visit, uuid.UUID | None]]]:
    # 旗が OFF・基準を始めていないときは、ここで終える (訪問の読み直しをしない = 今までと同じ)。
    if not await _active_offices(db):
        return set(), []
    rows = [
        (visit, office_id)
        for visit, office_id in (
            await db.execute(
                select(Visit, Patient.primary_office_id)
                .join(Patient, Patient.id == Visit.patient_id)
                .where(Visit.id.in_(ids))
                .execution_options(populate_existing=True)
            )
        ).all()
    ]
    # 今の基準がある月 (他の月から動いた訪問の元の月) も見る。
    based = (
        await db.execute(
            select(KaipokeSyncBaseRow.month_start).where(KaipokeSyncBaseRow.visit_id.in_(ids))
        )
    ).all()
    firsts = {_month_first(v.visit_date) for v, _o in rows} | {m for (m,) in based}
    return await _active_months(db, firsts), rows


async def advance_visits(db: AsyncSession, visit_ids: Iterable[uuid.UUID], *, now: datetime) -> int:
    """取り込んだ訪問の基準を進める (呼び出し側のトランザクションの中・commit しない)。

    進めた (または消した) 訪問の数を返す。旗が ON で基準を始めた月が無ければ何もしない。
    途中で失敗したら基準の分だけ戻し、その拠点・月に印を付けて 0 を返す (取り込みは続ける)。
    """
    ids = list(set(visit_ids))
    if not ids:
        return 0
    ok, planned = await _savepoint(db, "取り込んだ訪問を読む", lambda: _plan_visits(db, ids))
    if not ok or planned is None:
        return 0
    active, rows = planned
    if not active:
        return 0
    offices = {o for o, _f in active}
    # 失敗したら印を付ける月: 訪問の今の月と、今の基準の月。
    affected: set[_MonthKey] = {
        (o, _month_first(v.visit_date)) for v, o in rows if o is not None
    } & active

    async def work() -> int:
        affected.update(
            (o, m)
            for o, m in (
                await db.execute(
                    select(KaipokeSyncBaseRow.office_id, KaipokeSyncBaseRow.month_start).where(
                        KaipokeSyncBaseRow.visit_id.in_(ids)
                    )
                )
            ).all()
            if (o, m) in active
        )
        done = 0
        keep: dict[_MonthKey, list[Visit]] = defaultdict(list)
        for visit, office_id in rows:
            key = (office_id, _month_first(visit.visit_date)) if office_id is not None else None
            if (
                visit.deleted_at is not None
                or visit.status == VISIT_STATUS_CANCELLED
                or key is None
                or key not in active
            ):
                # 取消・消した・始めていない月 (旗 OFF を含む) へ動いた: 基準の行を消す。
                await _drop_base(db, visit.id, offices)
                done += 1
                continue
            keep[key].append(visit)
        for key, visits in keep.items():
            cells_by = await _cells(db, key, (v.id for v in visits))
            for visit in visits:
                cells = cells_by.get(visit.id)
                if cells is None:
                    # CSV に出ない訪問 (担当の職員が辞めたなど): 基準はそのまま
                    # (次の一覧で見分ける)。
                    continue
                await _upsert(db, visit=visit, office_id=key[0], first=key[1], cells=cells, now=now)
                done += 1
        await db.flush()
        return done

    ok, done = await _savepoint(db, "取り込んだ訪問の基準を進める", work)
    if not ok:
        await _fail(db, affected, "取り込み", now)
        return 0
    return done or 0


# --- 置換の取り込み -------------------------------------------------------------------


async def rebase_days(db: AsyncSession, days: Iterable[date], *, now: datetime) -> int:
    """置換の取り込みで作り直した日の基準を、今の訪問で置き直す (commit しない)。

    旗が ON で基準を始めた拠点・月ごとに、その日の基準を消し、その拠点のその日の今の訪問の
    基準を置く。置いた数を返す。途中で失敗したら戻して印を付ける (取り込みは続ける)。
    """
    targets = sorted(set(days))
    if not targets:
        return 0
    ok, active = await _savepoint(
        db, "置き直す月を読む", lambda: _active_months(db, (_month_first(d) for d in targets))
    )
    if not ok or not active:
        return 0
    days_of: dict[_MonthKey, list[date]] = {
        key: [d for d in targets if _month_first(d) == key[1]] for key in active
    }

    async def work() -> int:
        placed = 0
        for key, key_days in sorted(days_of.items()):
            office_id, first = key
            await db.execute(
                delete(KaipokeSyncBaseRow)
                .where(
                    KaipokeSyncBaseRow.office_id == office_id,
                    KaipokeSyncBaseRow.visit_date.in_(key_days),
                )
                .execution_options(synchronize_session=False)
            )
            visits = list(
                (
                    await db.scalars(
                        select(Visit)
                        .join(Patient, Patient.id == Visit.patient_id)
                        .where(
                            Patient.primary_office_id == office_id,
                            Visit.visit_date.in_(key_days),
                            Visit.deleted_at.is_(None),
                            Visit.status != VISIT_STATUS_CANCELLED,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).all()
            )
            cells_by = await _cells(db, key, (v.id for v in visits))
            for visit in visits:
                # 他の月の基準に結ばれていた (別の日から動いた) 訪問は、ここで置き直す。
                await _drop_base(db, visit.id, {office_id})
                cells = cells_by.get(visit.id)
                if cells is None:
                    continue
                await _upsert(
                    db, visit=visit, office_id=office_id, first=first, cells=cells, now=now
                )
                placed += 1
        await db.flush()
        return placed

    ok, placed = await _savepoint(db, "置き直した日の基準を置く", work)
    if not ok:
        await _fail(db, set(days_of), "置換の取り込み", now)
        return 0
    return placed or 0


__all__ = [
    "APPLIED_OUTCOMES",
    "NEEDS_RESEED_KEY",
    "advance_visits",
    "applied_visit_ids",
    "mark_needs_reseed",
    "rebase_days",
]
