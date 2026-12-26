"""カイポケの「人の確認」の画面 (CAPTCHA) で RPA が止まっているかを読む・止まっている間は始めない。

正典: ``docs/plans/kaipoke-human-check-design-2026-12-26.md``。

* 停止の正は RPA の ``GET /api/status`` の ``human_check`` (``{blocked, since}``)。
  らく助は控えを持たない。
* 欄の無い古い RPA・つながらないときは「停止していない」とみなす (画面も送信も今までどおり)。
* 確認の画面は解かない・避けない。解くのは管理者が画面のボタンを押したときだけ。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from fastapi import HTTPException, status

from app.services.kaipoke_client import HUMAN_CHECK_MESSAGE, KaipokeHumanCheckError

if TYPE_CHECKING:
    from app.services.kaipoke_client import KaipokeClient

logger = logging.getLogger(__name__)

#: 状態を読むだけの待ち (秒)。RPA につながらないときに、始めるボタンを長く待たせない。
_STATUS_TIMEOUT: Final = 10.0


@dataclass(frozen=True)
class HumanCheckState:
    blocked: bool = False
    since: datetime | None = None


def parse_human_check(raw: Any) -> HumanCheckState:
    """``/api/status`` の応答 → 停止の状態。欄が無い・形が違うときは「停止していない」。"""
    value = raw.get("human_check") if isinstance(raw, dict) else None
    if not isinstance(value, dict) or value.get("blocked") is not True:
        return HumanCheckState()
    since: datetime | None = None
    try:
        since = datetime.fromisoformat(str(value.get("since")))
    except ValueError:
        pass
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return HumanCheckState(blocked=True, since=since)


async def read_human_check(client: KaipokeClient) -> HumanCheckState:
    """RPA に停止の状態を聞く。読めなければ「停止していない」。"""
    try:
        raw = await asyncio.wait_for(client.status(), _STATUS_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — 確かめられないだけで、始めるのは止めない
        logger.info("kaipoke human-check state is unknown: %s", type(exc).__name__)
        return HumanCheckState()
    return parse_human_check(raw)


def raise_if_blocked(raw: Any) -> None:
    """読んだ ``/api/status`` が停止中なら ``KaipokeHumanCheckError``。"""
    if parse_human_check(raw).blocked:
        raise KaipokeHumanCheckError()


async def ensure_not_blocked(client: KaipokeClient) -> None:
    """停止中なら 503 (日本語の理由つき)。カイポケへ行く操作を始める口の前で呼ぶ。"""
    if (await read_human_check(client)).blocked:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=HUMAN_CHECK_MESSAGE)
