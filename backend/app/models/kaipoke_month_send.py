"""月をまとめてカイポケへ送る 1 回 (連携の画面の 2「月の予定を送る」) — mig 0112.

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15。

1 回 = 1 行。週ごとの状態・件数・失敗の行は ``weeks`` (JSON) に持つ。週ごとの送信そのものは
今の ``kaipoke_jobs`` (op="apply") に残り、行ごとの結果は ``kaipoke_job_items`` が正。
``kaipoke_jobs`` に入れないのは、``_reconcile_latest_job`` が「いちばん新しい動いている
ジョブ」を閉じる作りで、週ごとの送信と取り合いになるため。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, false
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.models.pending_request import JSONBish

#: ``kaipoke_month_sends.state`` の値。scheduled / running が「動いている」。
MONTH_SEND_STATES = ("scheduled", "running", "completed", "stopped", "failed", "cancelled")
#: ``kaipoke_month_sends.mode`` の値 (すぐ送る／今夜 22 時)。
MONTH_SEND_MODES = ("now", "tonight")


class KaipokeMonthSend(Base, TimestampMixin):
    """月をまとめて送る 1 回."""

    __tablename__ = "kaipoke_month_sends"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    #: ``YYYY-MM`` (送る月)。
    month: Mapped[str] = mapped_column(String(7), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="now")
    #: 予約の時刻 (今夜 22 時)。すぐ送るは NULL。
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: 見張りが生きている印 (10 秒ごと)。20 分止まれば「途中で止まりました」。
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: ［止める］が押された。
    stop_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: 送り直しのときは元の 1 回。週はその 1 回の失敗した週だけ。
    retry_of: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    #: 送り直しで送る週 (月曜の ``YYYY-MM-DD``)。NULL = 月に重なる週すべて。
    only_weeks: Mapped[list | None] = mapped_column(JSONBish, nullable=True)
    #: 週ごとの状態・件数・失敗の行 (``services/kaipoke/month_send.py`` の ``week_entry``)。
    weeks: Mapped[list] = mapped_column(JSONBish, nullable=False, default=list)
    #: 1 回が止まった・取り下げた理由 (画面にそのまま出す)。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('scheduled', 'running', 'completed', 'stopped', 'failed', 'cancelled')",
            name="ck_kaipoke_month_sends_state",
        ),
        CheckConstraint("mode IN ('now', 'tonight')", name="ck_kaipoke_month_sends_mode"),
        Index("ix_kaipoke_month_sends_month", "month", "created_at"),
        Index("ix_kaipoke_month_sends_state", "state"),
    )
