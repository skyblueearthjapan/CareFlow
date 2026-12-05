"""一覧の行の印と向きを残す (§3-3・Q2).

書くのは ``kaipoke_daily_sync_items`` (と回の ``unchecked_count``) だけ。らく助の訪問・
イベント・実績とカイポケには書かない。

* 印を付けられない行: 触れない・人が見る・退出待ち・送れない (``not_sendable``)。
* 向きを選べる行: 両方で変えた (``conflict``)・向き不明 (``unknown``) だけ。
  向きの無い行に印は付けられない (向き不明は人が向きを選ぶまで書かない)。
* 一覧ができた (``ready``) 回の行だけ。押した後・読み直した後の古い回は変えない。
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from sqlalchemy import func, select

from app.models.kaipoke_sync import KaipokeDailySyncItem, KaipokeDailySyncRun
from app.services.kaipoke.daily_sync.read import FLAG_VIEW, DailySyncError, flag_on

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 印を付けられない一覧。
LOCKED_LISTS: Final = ("untouchable", "review", "exit_wait")
#: 向きを選べる一覧。
DIRECTION_LISTS: Final = ("conflict", "unknown")
#: 印を付けられない理由 (灰色の行)。
LOCKED_REASONS: Final = ("not_sendable",)


async def update_item(
    db: AsyncSession,
    item_id: uuid.UUID,
    *,
    checked: bool | None,
    direction: str | None,
) -> KaipokeDailySyncItem:
    """行の印・向きを変えて commit する。``direction`` は ``in``・``out``・``none`` (外す)。"""
    item = await db.get(KaipokeDailySyncItem, item_id)
    if item is None or not await flag_on(db, item.office_id, FLAG_VIEW):
        raise DailySyncError(404, "その行はありません")
    run = await db.get(KaipokeDailySyncRun, item.run_id)
    if run is None or run.status != "ready":
        raise DailySyncError(409, "この一覧はもう変えられません。読み直してください")
    if direction is not None:
        if item.list_kind not in DIRECTION_LISTS:
            raise DailySyncError(422, "この行は向きを選べません")
        item.direction = None if direction == "none" else direction
        if item.direction is None:
            item.checked = False
    if checked is not None:
        if checked and (item.list_kind in LOCKED_LISTS or item.reason in LOCKED_REASONS):
            raise DailySyncError(422, "この行は印を付けられません")
        if checked and item.direction is None:
            raise DailySyncError(422, "先に向きを選んでください")
        item.checked = checked
    await db.flush()
    run.unchecked_count = int(
        await db.scalar(
            select(func.count())
            .select_from(KaipokeDailySyncItem)
            .where(
                KaipokeDailySyncItem.run_id == run.id,
                KaipokeDailySyncItem.checked.is_(False),
                KaipokeDailySyncItem.direction.is_not(None),
                KaipokeDailySyncItem.list_kind.not_in(LOCKED_LISTS),
                func.coalesce(KaipokeDailySyncItem.reason, "").not_in(LOCKED_REASONS),
            )
        )
        or 0
    )
    await db.commit()
    await db.refresh(item)
    return item


__all__ = ["DIRECTION_LISTS", "LOCKED_LISTS", "LOCKED_REASONS", "update_item"]
