"""確認を通してつなぐ (案 B): RPA の assist の API の中継 (管理者だけ)。

正典: ``docs/plans/kaipoke-human-check-design-2026-12-26.md``。``integrations.router`` が
``/integrations/human-check/assist`` に載せる。

* 確認を通すのは人だけ。らく助の画面 (ブラウザ) 以外からの呼び出しは断る (``_screen_only``)。
* 写しと操作は、始めた本人だけ。写しは RPA から来た画像をそのまま返し、保存しない・控えさせない。
* 座標・文字は監査にもログにも残さない (``middleware/audit.py`` も本文を取らない)。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Annotated, Any, Final, get_args

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request, Response, status

from app.core.deps import DbDep, require_role
from app.models.user import User
from app.schemas.kaipoke_assist import AssistInput, AssistRead, AssistState
from app.services.kaipoke.credentials import get_credentials_payload
from app.services.kaipoke.human_assist import (
    ACTION_CANCEL,
    ACTION_END,
    ACTION_PASSED,
    ACTION_START,
    end_reason,
    is_owner,
    parse_time,
    record,
)
from app.services.kaipoke_client import KaipokeApiError, KaipokeClient, get_kaipoke_client

logger = logging.getLogger(__name__)

_NO_STORE: Final = {"Cache-Control": "no-store"}
_STATES: Final = frozenset(get_args(AssistState))
#: 終わった状態 → 監査に残すできごと。
_ENDED: Final = {
    "passed": ACTION_PASSED,
    "failed": ACTION_END,
    "expired": ACTION_END,
    "cancelled": ACTION_CANCEL,
}

MSG_SCREEN_ONLY = "この確認は、らく助の画面からご自身で操作してください"
MSG_NOT_OWNER = "この確認は、始めた本人だけが見て操作できます"
MSG_UNAVAILABLE = "今は［確認を通してつなぐ］を使えません"
MSG_GONE = "この確認は続けられません。もう一度［確認を通してつなぐ］を押してください"
MSG_BUSY = "ほかの人が確認を通しているか、カイポケ連携の処理が動いています"
MSG_REST = "確認が続けて通らなかったため、しばらく休んでいます"
MSG_UNREACHABLE = (
    "カイポケ連携のプログラムとやり取りできませんでした。少し待ってから、もう一度お試しください"
)
MSG_NOT_NOW = "確認画面が変わったため、操作を渡せませんでした"
MSG_NOT_RECORDED = (
    "始めた記録を残せなかったため、確認を始めませんでした。少し待ってから、もう一度お試しください"
)
MSG_BAD_INPUT = "この操作は、確認画面へ渡せません"


def _error(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail, headers=_NO_STORE)


def _screen_only(request: Request) -> None:
    """らく助の画面から呼ばれたときだけ通す。エージェントや rk などの道具からは 403。

    ``Sec-Fetch-Site`` はブラウザが自分で付け、画面のプログラムからは変えられない見出し。
    """
    agent = request.headers.get("user-agent", "").lower()
    if request.headers.get("sec-fetch-site") != "same-origin" or agent.startswith("rakusuke"):
        raise _error(status.HTTP_403_FORBIDDEN, MSG_SCREEN_ONLY)


router = APIRouter(dependencies=[Depends(_screen_only)])

AdminDep = Annotated[User, Depends(require_role("admin"))]
KaipokeDep = Annotated[KaipokeClient, Depends(get_kaipoke_client)]
AssistId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


async def _owned_id(assist_id: AssistId, db: DbDep, user: AdminDep) -> str:
    if not await is_owner(db, assist_id, user):
        raise _error(status.HTTP_403_FORBIDDEN, MSG_NOT_OWNER)
    return assist_id


OwnedId = Annotated[str, Depends(_owned_id)]


def _relay_error(exc: KaipokeApiError, *, not_found: str, conflict: str) -> HTTPException:
    """RPA の断り → 画面の文。409・429 は RPA の日本語の理由をそのまま使う。"""
    given = exc.body.get("error") if isinstance(exc.body, dict) else None
    # 後ろに付く例外の名前 (英字) は、画面に出さない。
    reason = re.sub(r"（[A-Za-z_]+）", "", given).strip() if isinstance(given, str) else ""
    if exc.status_code == 400:
        return _error(status.HTTP_400_BAD_REQUEST, MSG_BAD_INPUT)
    if exc.status_code == 404:
        return _error(status.HTTP_404_NOT_FOUND, not_found)
    if exc.status_code == 409:
        return _error(status.HTTP_409_CONFLICT, reason or conflict)
    if exc.status_code == 429:
        return _error(status.HTTP_429_TOO_MANY_REQUESTS, reason or MSG_REST)
    return _error(status.HTTP_502_BAD_GATEWAY, MSG_UNREACHABLE)


def _positive(value: Any) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _read(assist_id: str, raw: dict[str, Any]) -> AssistRead:
    state = raw.get("state")
    if state not in _STATES:
        raise _error(status.HTTP_502_BAD_GATEWAY, MSG_UNREACHABLE)
    expires = parse_time(raw.get("expires_at"))
    return AssistRead(
        assist_id=assist_id,
        state=state,
        reason=end_reason(raw.get("reason")) if state == "failed" else None,
        remaining_sec=(
            max(0, int((expires - datetime.now(UTC)).total_seconds())) if expires else None
        ),
        width=_positive(raw.get("width")),
        height=_positive(raw.get("height")),
    )


async def _settle(
    db: DbDep, asked: Awaitable[dict[str, Any]], assist_id: str, user: User
) -> AssistRead:
    """RPA の返りの状態を返す。終わっていたら、どう終わったかを監査に 1 回だけ残す。"""
    try:
        got = _read(assist_id, await asked)
    except KaipokeApiError as exc:
        raise _relay_error(exc, not_found=MSG_GONE, conflict=MSG_GONE) from exc
    if action := _ENDED.get(got.state):
        await record(db, assist_id, action=action, user=user, state=got.state)
    return got


@router.post(
    "/start",
    response_model=AssistRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="確認を通してつなぐ: 始める (admin・画面からだけ)",
)
async def start_assist(
    response: Response, db: DbDep, user: AdminDep, kaipoke: KaipokeDep
) -> AssistRead:
    response.headers.update(_NO_STORE)
    # ログイン情報は、ほかの読み書きと同じくアプリ内設定の分を渡す (無ければ RPA の設定を使う)。
    credentials = await get_credentials_payload(db)
    try:
        raw = await kaipoke.assist_start({"credentials": credentials} if credentials else {})
    except KaipokeApiError as exc:
        raise _relay_error(exc, not_found=MSG_UNAVAILABLE, conflict=MSG_BUSY) from exc
    assist_id = raw.get("assist_id")
    if not isinstance(assist_id, str) or not 0 < len(assist_id) <= 64:
        raise _error(status.HTTP_502_BAD_GATEWAY, MSG_UNREACHABLE)
    try:
        got = _read(assist_id, raw)
        await record(db, assist_id, action=ACTION_START, user=user)
    except Exception as exc:
        # 記録が無いと本人も見られない。RPA に残さず、やめてから断る (DB の片づけより先に送る)。
        try:
            await kaipoke.assist_cancel(assist_id)
        except KaipokeApiError:
            logger.warning("kaipoke assist could not be cancelled after a failed start")
        if isinstance(exc, HTTPException):
            raise
        logger.exception("kaipoke assist start could not be recorded")
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001 — DB につながらなくても、断りの文は返す
            logger.warning("kaipoke assist start could not be rolled back")
        raise _error(status.HTTP_502_BAD_GATEWAY, MSG_NOT_RECORDED) from exc
    return got


@router.get("/{assist_id}", response_model=AssistRead, summary="確認の状態 (始めた本人だけ)")
async def get_assist(
    assist_id: OwnedId, response: Response, db: DbDep, user: AdminDep, kaipoke: KaipokeDep
) -> AssistRead:
    response.headers.update(_NO_STORE)
    return await _settle(db, kaipoke.assist_status(assist_id), assist_id, user)


@router.get(
    "/{assist_id}/frame",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
    summary="確認画面の写し (始めた本人だけ・保存しない)",
)
async def get_assist_frame(assist_id: OwnedId, kaipoke: KaipokeDep) -> Response:
    try:
        image, seq = await kaipoke.assist_frame(assist_id)
    except KaipokeApiError as exc:
        raise _relay_error(
            exc, not_found=MSG_GONE, conflict="確認画面の写しはまだありません"
        ) from exc
    headers = _NO_STORE if seq is None else {**_NO_STORE, "X-Frame-Seq": str(seq)}
    return Response(content=image, media_type="image/jpeg", headers=headers)


@router.post(
    "/{assist_id}/input",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="確認画面への操作を渡す (始めた本人だけ・残さない)",
)
async def post_assist_input(
    assist_id: OwnedId, payload: Annotated[AssistInput, Body()], kaipoke: KaipokeDep
) -> Response:
    try:
        await kaipoke.assist_input(assist_id, payload.model_dump(mode="json", exclude_none=True))
    except KaipokeApiError as exc:
        raise _relay_error(exc, not_found=MSG_GONE, conflict=MSG_NOT_NOW) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)


@router.post("/{assist_id}/cancel", response_model=AssistRead, summary="確認をやめる (本人だけ)")
async def cancel_assist(
    assist_id: OwnedId, response: Response, db: DbDep, user: AdminDep, kaipoke: KaipokeDep
) -> AssistRead:
    """窓を閉じたとき。通ったのと重なったら、RPA が先に決めた方の状態が返る。"""
    response.headers.update(_NO_STORE)
    return await _settle(db, kaipoke.assist_cancel(assist_id), assist_id, user)
