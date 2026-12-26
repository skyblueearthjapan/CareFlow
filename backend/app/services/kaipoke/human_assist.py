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
from datetime import UTC, datetime, timedelta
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
    "office_number_mismatch": (
        "カイポケの事業所番号が、連携の設定と違います。らく助の保守の担当へ伝えてください"
    ),
    "office_number_unset": (
        "カイポケの事業所番号が、連携の設定に入っていません。らく助の保守の担当へ伝えてください"
    ),
    "login_failed": "カイポケにログインできませんでした",
    "hold_check_failed": (
        "今のつながりが続いているかを確かめられませんでした。少し待ってからお試しください"
    ),
    "state_not_saved": (
        "確認は通りましたが、つながりを残せませんでした。らく助の保守の担当へ伝えてください"
    ),
    "login_held": "別のつながりが残っているため、始められませんでした",
    **dict.fromkeys(("call_timeout", "assist_timeout"), "カイポケの画面から返事がありませんでした"),
    **dict.fromkeys(
        ("browser_lost", "browser_disconnected"), "連携用のブラウザーが途中で閉じました"
    ),
    **dict.fromkeys(
        ("session_closed", "abandoned", "shutdown"),
        "カイポケ連携のプログラムが途中で止まりました",
    ),
    **dict.fromkeys(
        ("heartbeat_session_lost", "heartbeat_failed", "session_lost", "account_changed"),
        "今までのつながりが切れました",
    ),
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
    """監査に 1 行残して commit する。同じ確認の同じできごとは 1 回だけ。

    状態の問い合わせとやめるが重なっても 2 行にならないよう、始めた行を押さえてから見る。
    """
    await db.execute(
        select(AuditLog.id)
        .where(
            AuditLog.target_table == AUDIT_TABLE,
            AuditLog.target_id == assist_id,
            AuditLog.action == ACTION_START,
        )
        .with_for_update()
    )
    if await _logged(db, assist_id, action=action, user=user):
        await db.commit()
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


#: 状態の問い合わせが「通った」を残すのを待つ間 (これより新しいつながりは補わない)。
_FILL_AFTER: Final = timedelta(minutes=2)
#: 始めてからつながるまでの長さ (RPA は始めて 5 分で閉じる。続きのログインの分を足す)。
_START_BEFORE: Final = timedelta(minutes=10)


async def fill_passed(db: AsyncSession, raw: Any) -> None:
    """つながっているのに「通った」の記録が無ければ、見回りで 1 行だけ補う。

    通った直後に画面が閉じると、記録が抜ける。だれが通したかは、始めた記録がその時間に 1 つだけ
    あるときに書く (無い・いくつもあるときは空のまま)。失敗しても見回りは止めない。
    """
    hold = parse_hold(raw)
    if not hold.held or hold.since is None or datetime.now(UTC) - hold.since < _FILL_AFTER:
        return
    try:
        ours = AuditLog.target_table == AUDIT_TABLE
        passed = await _latest(db, AuditLog.created_at, ours, AuditLog.action == ACTION_PASSED)
        if passed is not None and passed >= hold.since:
            return
        ended = select(AuditLog.target_id).where(
            ours, AuditLog.action.in_((ACTION_CANCEL, ACTION_END, ACTION_PASSED))
        )
        starts = (
            await db.scalars(
                select(AuditLog).where(
                    ours,
                    AuditLog.action == ACTION_START,
                    AuditLog.created_at >= hold.since - _START_BEFORE,
                    AuditLog.created_at <= hold.since,
                    AuditLog.target_id.not_in(ended),
                )
            )
        ).all()
        known = starts[0] if len(starts) == 1 else None
        db.add(
            AuditLog(
                actor_user_id=known.actor_user_id if known else None,
                role=known.role if known else None,
                action=ACTION_PASSED,
                target_table=AUDIT_TABLE,
                target_id=known.target_id if known else f"hold {hold.since.isoformat()}"[:64],
                after={"state": "passed", "filled": True},
                created_at=hold.since,
            )
        )
        await db.commit()
    except Exception:  # noqa: BLE001 — 記録の失敗で、ジョブの照合を止めない
        logger.exception("kaipoke assist passed record could not be filled")
        await db.rollback()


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
