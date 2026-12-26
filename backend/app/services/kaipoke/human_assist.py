"""管理者が確認画面を自分で通すときの、らく助の側の決まり (案 B)。

正典: ``docs/plans/kaipoke-human-check-design-2026-12-26.md`` の「案 B の設計」と「取り決め」。

* 確認を通すのは人だけ。らく助は写しと操作を RPA へそのまま渡し、自分では押さない・解かない。
* 始めた本人だけが、写しを見て操作できる。だれが始めたかは監査の行 (``ACTION_START``) で見る
  (migration なし・再起動しても、別の worker でも同じ答えになる)。
* 監査に残すのは、だれが・いつ・始めた／やめた／通ったか だけ。座標・文字・写しは残さない。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import func, select

from app.models.audit_log import AuditLog
from app.models.notification import Notification
from app.models.user import User, normalize_user_role
from app.services.kaipoke.human_check import parse_human_check

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

AUDIT_TABLE: Final = "kaipoke_human_assist"
ACTION_START: Final = "kaipoke_assist_start"
ACTION_CANCEL: Final = "kaipoke_assist_cancel"
ACTION_PASSED: Final = "kaipoke_assist_passed"
ACTION_END: Final = "kaipoke_assist_end"  # 通らなかった・時間切れ

#: RPA が返す短い理由 → 画面の文。知らない理由は「確認が通りませんでした」。
_REASONS: Final = {
    "login_rejected": (
        "カイポケにログインできませんでした。接続設定のログイン情報が合っているかを確かめてください"
    ),
    "login_form_returned": "確認の後に、カイポケのログイン画面へ戻りました",
    "login_form_missing": "カイポケのログイン画面を開けませんでした",
    "sidebar_missing": "ログインの後の画面が、いつもと違いました",
    "office_link_missing": "カイポケで事業所の画面を開けませんでした",
    "call_timeout": "カイポケの画面から返事がありませんでした",
    "clear_failed": "確認は通りましたが、連携の停止を解けませんでした",
}

NOTIFY_HOLD_LOST: Final = "kaipoke_hold_lost"
_HOLD_LOST_NAMESPACE: Final = uuid.UUID("5f0c1f0e-6a0b-4b0e-9d35-2a7c6f1f7d11")


@dataclass(frozen=True)
class AssistAvailability:
    """``/api/status`` の ``human_assist``。欄が無い・形が違うときは「使えない」。"""

    enabled: bool = False
    active: bool = False


@dataclass(frozen=True)
class SessionHold:
    """``/api/status`` の ``session_hold``。欄が無い・形が違うときは「保っていない」。"""

    held: bool = False
    since: datetime | None = None
    lost_at: datetime | None = None


def parse_time(value: Any) -> datetime | None:
    try:
        got = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return got if got.tzinfo else got.replace(tzinfo=UTC)


def end_reason(value: Any) -> str:
    return _REASONS.get(str(value), "確認が通りませんでした")


def _section(raw: Any, key: str) -> dict[str, Any]:
    value = raw.get(key) if isinstance(raw, dict) else None
    return value if isinstance(value, dict) else {}


def parse_assist(raw: Any) -> AssistAvailability:
    value = _section(raw, "human_assist")
    enabled = value.get("enabled") is True
    return AssistAvailability(enabled=enabled, active=enabled and value.get("active") is True)


def parse_hold(raw: Any) -> SessionHold:
    value = _section(raw, "session_hold")
    return SessionHold(
        held=value.get("held") is True,
        since=parse_time(value.get("since")),
        lost_at=parse_time(value.get("lost_at")),
    )


async def _logged(db: AsyncSession, assist_id: str, *, action: str, user: User) -> bool:
    row = await db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.target_table == AUDIT_TABLE,
            AuditLog.target_id == assist_id,
            AuditLog.action == action,
            AuditLog.actor_user_id == user.id,
        )
        .limit(1)
    )
    return row is not None


async def is_owner(db: AsyncSession, assist_id: str, user: User) -> bool:
    """この確認を始めた本人か。"""
    return await _logged(db, assist_id, action=ACTION_START, user=user)


async def record(
    db: AsyncSession, assist_id: str, *, action: str, user: User, state: str | None = None
) -> None:
    """監査に 1 行残して commit する。同じ確認の同じできごとは 1 回だけ。"""
    if await _logged(db, assist_id, action=action, user=user):
        return
    db.add(
        AuditLog(
            actor_user_id=user.id,
            role=normalize_user_role(user.role),
            action=action,
            target_table=AUDIT_TABLE,
            target_id=assist_id,
            after={"state": state} if state else None,
        )
    )
    await db.commit()


async def _latest(db: AsyncSession, column: Any, *where: Any) -> datetime | None:
    got = await db.scalar(select(func.max(column)).where(*where))
    return got.replace(tzinfo=UTC) if got is not None and got.tzinfo is None else got


async def notify_hold_lost(db: AsyncSession, raw: Any) -> int:
    """保っていたログインが切れて停止に戻っていたら、管理者のベルへ 1 回だけ知らせる。

    5 分ごとの見回り (``reconcile-jobs``) から呼ぶ。RPA の再起動で切れると ``lost_at`` も消える
    ので、そのときは最後に確認が通った記録 (監査) を「保っていた」印として使う。それより後に
    もう知らせていれば何もしない。返却 = 新しく足した件数。失敗しても見回りは止めない。
    """
    from app.services.checkin.notify import _active_admin_manager_users, _create_idempotent

    hold, assist = parse_hold(raw), parse_assist(raw)
    if hold.held or not assist.enabled or assist.active or not parse_human_check(raw).blocked:
        return 0
    try:
        since = hold.lost_at or await _latest(
            db,
            AuditLog.created_at,
            AuditLog.target_table == AUDIT_TABLE,
            AuditLog.action == ACTION_PASSED,
        )
        if since is None:
            return 0
        told = await _latest(db, Notification.created_at, Notification.type == NOTIFY_HOLD_LOST)
        if told is not None and told >= since:
            return 0
        created = await _create_idempotent(
            db,
            users=await _active_admin_manager_users(db),
            type_=NOTIFY_HOLD_LOST,
            reference_type=NOTIFY_HOLD_LOST,
            reference_id=uuid.uuid5(_HOLD_LOST_NAMESPACE, since.astimezone(UTC).isoformat()),
            title="カイポケとのつながりが切れました。確認を通してつないでください",
            body=(
                "カイポケ連携の画面の［確認を通してつなぐ］からつなげます。"
                "つなぐまで、取り込みと送信は止まっています。"
            ),
        )
        await db.commit()
    except Exception:  # noqa: BLE001 — 知らせの失敗で、ジョブの照合を止めない
        logger.exception("kaipoke hold-lost notification failed")
        await db.rollback()
        return 0
    return created
