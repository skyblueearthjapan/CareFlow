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

from app.services.kaipoke_client import (
    HUMAN_CHECK_CODE,
    HUMAN_CHECK_MESSAGE,
    KaipokeHumanCheckError,
)

if TYPE_CHECKING:
    from app.services.kaipoke_client import KaipokeClient

logger = logging.getLogger(__name__)

#: 状態を読むだけの待ち (秒)。RPA につながらないときに、始めるボタンを長く待たせない。
_STATUS_TIMEOUT: Final = 10.0

#: 通したログインが切れた・RPA が入れ替わったために止まっているとき。
NOT_CONNECTED_MESSAGE: Final = (
    "カイポケとつながっていないため、連携を止めています。"
    "管理者が確認を通してつなぐまで、読み込みと送信はできません"
)


@dataclass(frozen=True)
class HumanCheckState:
    blocked: bool = False
    since: datetime | None = None
    #: 管理者が通したログインが切れて止まっている (確認画面が出たのではない)。
    lost: bool = False

    @property
    def message(self) -> str:
        """停止の理由 (画面・予約の理由に出す文)。"""
        return NOT_CONNECTED_MESSAGE if self.lost else HUMAN_CHECK_MESSAGE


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
    assist, hold = raw.get("human_assist"), raw.get("session_hold")
    lost = (
        isinstance(assist, dict)
        and assist.get("enabled") is True
        and isinstance(hold, dict)
        and hold.get("held") is not True
        # つながっている間に確認画面が出て止まったときは、確認画面の文のままにする。
        and hold.get("lost_reason") not in (None, "", HUMAN_CHECK_CODE)
    )
    return HumanCheckState(blocked=True, since=since, lost=lost)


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
    state = parse_human_check(raw)
    if state.blocked:
        raise KaipokeHumanCheckError({"error_code": HUMAN_CHECK_CODE, "error": state.message})


async def ensure_not_blocked(client: KaipokeClient) -> None:
    """停止中なら 503 (日本語の理由つき)。カイポケへ行く操作を始める口の前で呼ぶ。"""
    state = await read_human_check(client)
    if state.blocked:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=state.message)
