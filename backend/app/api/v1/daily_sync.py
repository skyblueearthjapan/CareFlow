"""「今日の同期」の API (段階 0: 空のルーター).

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §7-2・§10-4。
口 (``read``・``run``・``log`` など) は段階 1c 以降で足す。登録は ``api/v1/__init__.py`` で
``prefix="/integrations/daily-sync"``。
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()
