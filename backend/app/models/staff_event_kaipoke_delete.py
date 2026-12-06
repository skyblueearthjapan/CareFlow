"""イベントをカイポケから消す控え (staff_event_kaipoke_deletes) — mig 0113.

正典: ``docs/plans/kaipoke-event-delete-design-2026-12-06.md`` §3-1 (PO 12/6 案 A)。

らく助でカイポケ由来のイベント (``source='kaipoke'``・番号あり) を消したときに 1 行置く。
職員スケジュールの［カイポケへ送る］の窓に「消す」行として出し、人が選んで送る。
控えが「まだ消す」(pending・failed) の間は、カイポケからの取り込みでイベントを戻さない。

``staff_event_id`` に外部キーを張らない: イベントの行はもう消えている (戻すときの手がかり)。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, String, Time, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

#: 控えの状態。pending = 送る前 / sent = 消せた・もう無かった / failed = 送れなかった /
#: withdrawn = 取りやめ。
DELETE_STATUSES: tuple[str, ...] = ("pending", "sent", "failed", "withdrawn")
#: 「まだカイポケから消す」状態 (窓に出す・取り込みで戻さない)。
ACTIVE_DELETE_STATUSES: tuple[str, ...] = ("pending", "failed")


class StaffEventKaipokeDelete(Base, TimestampMixin):
    """カイポケから消す控え 1 件。"""

    __tablename__ = "staff_event_kaipoke_deletes"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    staff_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("staff.id", ondelete="CASCADE"), nullable=False
    )
    staff_event_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    #: カイポケの番号 "{業務ID}:{職員内部ID}:{YYYY-MM-DD}" (``RE_EXTERNAL_ID`` に合うものだけ)。
    external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 消す前の値 (RPA が「カイポケ側も同じか」を確かめる)。
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("kaipoke_jobs.id", ondelete="SET NULL"), nullable=True
    )
    #: 送った結果の理由コード (deleted / already_gone / RPA の失敗理由 / 結果が返らなかった)。
    last_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'withdrawn')", name="status"),
        Index(
            "uq_staff_event_kaipoke_deletes_active_external",
            "external_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'failed')"),
            sqlite_where=text("status IN ('pending', 'failed')"),
        ),
        Index("ix_staff_event_kaipoke_deletes_date", "event_date", "status"),
    )
