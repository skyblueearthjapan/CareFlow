"""今の画面での取り込みの後に、予定の基準を進める (§4-3・§4-4・Q7・Q9).

今の連携の画面 (``/apply-inbound``・``/smart-inbound-apply``・``/replace-inbound``) で
取り込んだ訪問は、らく助がカイポケの姿にそろったので、基準をその姿に進める。
呼び出し側の**同じトランザクションの中で**呼ぶ (commit は呼び出し側。失敗すれば一緒に戻る)。

* 進めるのは、基準を始めた月 (``plan_month``) の訪問だけ。始めていない月には基準を作らない。
* 差分の取り込み (``advance_visits``): 結果の ``outcome`` が取消・変更・追加の行の
  ``visit_id``・``moved_visit_id``・``partner_visit_ids`` だけ (見送り・失敗は進めない)。
  - 取消・論理削除になった訪問: 基準の行を消す (らく助・カイポケのどちらにも無い)。
  - それ以外: らく助の今の姿を、らく助とカイポケの両方の基準にする (カイポケの行の形は
    らく助から作った CSV の行)。同じ中身の「カイポケだけ」の基準 (訪問なし) は消す
    (取り込んで訪問ができたので、二重に結ばないため)。
  - 始めていない月へ動いた訪問: 基準の行を消す (見る月の外へ出た)。
* 置換の取り込み (``rebase_days``): 訪問が作り直されるので、その日の基準を全部消し、
  今の訪問で置き直す (Q9: 作り直した訪問の番号で基準を書き直す)。

取り込んだ後にカイポケとらく助の形が違って残る行 (映せない違い) は、次に一覧を開くと
「カイポケで変わった」として出る (隠さない側)。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta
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

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 基準を進める取り込みの結果 (見送り・失敗は進めない)。
APPLIED_OUTCOMES: Final = ("cancelled", "updated", "added")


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


class _Months:
    """拠点・月ごとの「始めたか」と、らく助の CSV の行 (訪問ごと) の控え。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._started: dict[tuple[uuid.UUID, date], bool] = {}
        self._rows: dict[tuple[uuid.UUID, date], dict[uuid.UUID, dict[str, str]]] = {}

    async def started(self, office_id: uuid.UUID, first: date) -> bool:
        key = (office_id, first)
        if key not in self._started:
            self._started[key] = (
                await self.db.scalar(
                    select(KaipokeSyncSetting.id).where(
                        KaipokeSyncSetting.office_id == office_id,
                        KaipokeSyncSetting.kind == "plan_month",
                        KaipokeSyncSetting.effective_date == first,
                    )
                )
            ) is not None
        return self._started[key]

    async def cells(
        self, office_id: uuid.UUID, first: date, visit_id: uuid.UUID
    ) -> dict[str, str] | None:
        key = (office_id, first)
        if key not in self._rows:
            # 同じセッションに読み込み済みの訪問は ``patient`` が読まれていない (noload) ことが
            # あり、``resolve_month_rows`` はそれを読み直さない (行が落ちる)。先に利用者ごと
            # 読み直しておく (呼び出し側で flush 済みなので、書きかけの値は失わない)。
            last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            await self.db.execute(
                select(Visit)
                .where(Visit.visit_date >= first, Visit.visit_date <= last)
                .options(selectinload(Visit.patient))
                .execution_options(populate_existing=True)
            )
            rows = await resolve_month_rows(
                self.db,
                BuildOptions(
                    year=first.year,
                    month=first.month,
                    office_id=office_id,
                    include_unassigned=True,
                ),
            )
            self._rows[key] = {
                r.visit_id: dict(zip(HEADER, row_to_cells(r), strict=True))
                for r in rows
                if r.visit_id is not None
            }
        return self._rows[key].get(visit_id)


async def _any_started(db: AsyncSession) -> bool:
    return (
        await db.scalar(
            select(KaipokeSyncSetting.id).where(KaipokeSyncSetting.kind == "plan_month").limit(1)
        )
    ) is not None


async def _drop_base(db: AsyncSession, visit_id: uuid.UUID) -> None:
    await db.execute(
        delete(KaipokeSyncBaseRow)
        .where(KaipokeSyncBaseRow.visit_id == visit_id)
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
    # 同じ中身の「カイポケだけ」の基準は、取り込んで訪問ができたので消す。
    await db.execute(
        delete(KaipokeSyncBaseRow)
        .where(
            KaipokeSyncBaseRow.office_id == office_id,
            KaipokeSyncBaseRow.month_start == first,
            KaipokeSyncBaseRow.visit_id.is_(None),
            KaipokeSyncBaseRow.kaipoke_fingerprint == fp,
        )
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


async def _rebase_visit(
    db: AsyncSession, months: _Months, visit: Visit, office_id: uuid.UUID | None, now: datetime
) -> bool:
    if visit.deleted_at is not None or visit.status == VISIT_STATUS_CANCELLED or office_id is None:
        await _drop_base(db, visit.id)
        return True
    first = visit.visit_date.replace(day=1)
    if not await months.started(office_id, first):
        await _drop_base(db, visit.id)
        return True
    cells = await months.cells(office_id, first, visit.id)
    if cells is None:
        # CSV に出ない訪問 (担当の職員が辞めたなど): 基準はそのまま (次の一覧で見分ける)。
        return False
    await _upsert(db, visit=visit, office_id=office_id, first=first, cells=cells, now=now)
    return True


async def advance_visits(db: AsyncSession, visit_ids: Iterable[uuid.UUID], *, now: datetime) -> int:
    """取り込んだ訪問の基準を進める (呼び出し側のトランザクションの中・commit しない)。

    進めた (または消した) 訪問の数を返す。基準を始めた月が 1 つも無ければ何もしない。
    """
    ids = list(set(visit_ids))
    if not ids or not await _any_started(db):
        return 0
    await db.flush()
    rows = (
        await db.execute(
            select(Visit, Patient.primary_office_id)
            .join(Patient, Patient.id == Visit.patient_id)
            .where(Visit.id.in_(ids))
            .execution_options(populate_existing=True)
        )
    ).all()
    months = _Months(db)
    done = 0
    for visit, office_id in rows:
        done += int(await _rebase_visit(db, months, visit, office_id, now))
    await db.flush()
    return done


async def rebase_days(db: AsyncSession, days: Iterable[date], *, now: datetime) -> int:
    """置換の取り込みで作り直した日の基準を、今の訪問で置き直す (commit しない)。

    その日の基準 (始めた月のもの) を全部消し、その日の今の訪問の基準を置く。置いた数を返す。
    """
    targets = sorted(set(days))
    if not targets or not await _any_started(db):
        return 0
    await db.flush()
    await db.execute(
        delete(KaipokeSyncBaseRow)
        .where(KaipokeSyncBaseRow.visit_date.in_(targets))
        .execution_options(synchronize_session=False)
    )
    rows = (
        await db.execute(
            select(Visit, Patient.primary_office_id)
            .join(Patient, Patient.id == Visit.patient_id)
            .where(
                Visit.visit_date.in_(targets),
                Visit.deleted_at.is_(None),
                Visit.status != VISIT_STATUS_CANCELLED,
            )
            .execution_options(populate_existing=True)
        )
    ).all()
    months = _Months(db)
    placed = 0
    for visit, office_id in rows:
        if office_id is None:
            continue
        first = visit.visit_date.replace(day=1)
        if not await months.started(office_id, first):
            continue
        # 他の月の基準に結ばれていた (別の日から動いた) 訪問は、ここで置き直す。
        await _drop_base(db, visit.id)
        cells = await months.cells(office_id, first, visit.id)
        if cells is None:
            continue
        await _upsert(db, visit=visit, office_id=office_id, first=first, cells=cells, now=now)
        placed += 1
    await db.flush()
    return placed


__all__ = ["APPLIED_OUTCOMES", "advance_visits", "applied_visit_ids", "rebase_days"]
