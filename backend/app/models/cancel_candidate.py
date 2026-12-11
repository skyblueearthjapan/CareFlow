"""キャンセル見込み (cancel_candidates ほか 2 表) — mig 0116.

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §3〜§5・
API: ``docs/plans/staff-cancel-rate-api-2026-12-11.md``。

* ``cancel_candidates``: 元の予定 (``week_baseline_visits``) 1 件 = 見込み 1 行まで
  (``baseline_visit_id`` が UNIQUE・抜き出しを何回流しても 1 行)。行った証拠がある訪問は
  行を作らない。振替や、後から実績が見つかった見込みは ``status='resolved'`` で残す (見返す用)。
* ``cancel_candidate_staff``: 見込みの職員 (1 人目・2 人目。新人の同行は入れない)。
  ``counted`` = キャンセル率に数えるか (初めは真・2 名訪問で管理者が外す)。
* ``cancel_candidate_decisions``: 人の判定の履歴 (誰が・いつ・前→後)。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

JSONBish = JSONB().with_variant(JSON(), "sqlite")

STATE_PROVISIONAL = "provisional"
STATE_CONFIRMED = "confirmed"

STATUS_OPEN = "open"
STATUS_RESOLVED = "resolved"

RESOLUTION_ACTUAL_FOUND = "actual_found"
RESOLUTION_TRANSFER = "transfer"

DECISION_PATIENT = "patient"
DECISION_OFFICE = "office"
DECISION_NOT_CANCEL = "not_cancel"
DECISIONS = (DECISION_PATIENT, DECISION_OFFICE, DECISION_NOT_CANCEL)
CANCEL_DECISIONS = (DECISION_PATIENT, DECISION_OFFICE)

FLAG_HOSPITAL_OR_PAUSE = "hospital_or_pause"
FLAG_TWO_STAFF = "two_staff"
FLAG_AMBIGUOUS_PAIRING = "ambiguous_pairing"
#: 人が判定した後に、行った証拠 (実績・振替) が見つかった (自動では消さず、印だけ付ける)。
FLAG_EVIDENCE_FOUND = "evidence_found"

ROLE_PRIMARY = "primary"
ROLE_SECONDARY = "secondary"


class CancelCandidate(Base):
    """キャンセル見込み 1 件 (元の予定の訪問 1 件に 1 行まで)."""

    __tablename__ = "cancel_candidates"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    baseline_visit_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("week_baseline_visits.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    # 元の予定の写し (並べ替え・月で絞るため)。
    visit_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    patient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)

    #: provisional = QR・らく助だけで見た / confirmed = その月のカイポケの実績 (月の後に読んだもの) で確かめた。
    state: Mapped[str] = mapped_column(String(12), nullable=False, default=STATE_PROVISIONAL)
    #: open = 一覧に出す / resolved = 行った証拠が見つかった・振替 (一覧に出さない・記録は残す)。
    status: Mapped[str] = mapped_column(String(12), nullable=False, default=STATUS_OPEN)
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: 証拠の日時 (振替先の日・見つかった実績の日)。
    evidence_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    evidence_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    flags: Mapped[list] = mapped_column(JSONBish, nullable=False, default=list)

    decision: Mapped[str | None] = mapped_column(String(12), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("state IN ('provisional', 'confirmed')", name="state"),
        CheckConstraint("status IN ('open', 'resolved')", name="status"),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('actual_found', 'transfer')", name="resolution"
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('patient', 'office', 'not_cancel')", name="decision"
        ),
        Index("ix_cancel_candidates_week_start", "week_start"),
        Index("ix_cancel_candidates_visit_date", "visit_date"),
    )


class CancelCandidateStaff(Base):
    """見込みの職員 (1 人目・2 人目)."""

    __tablename__ = "cancel_candidate_staff"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cancel_candidates.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: 外部キーは張らない (控えと同じ・職員が後で消えても残す)。CSV から埋めた名前だけの行は NULL。
    staff_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    staff_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    counted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=func.true()
    )

    __table_args__ = (
        CheckConstraint("role IN ('primary', 'secondary')", name="role"),
        UniqueConstraint("candidate_id", "role"),
        Index("ix_cancel_candidate_staff_staff_id", "staff_id"),
    )


class CancelCandidateDecision(Base):
    """人の判定の履歴 (1 回の保存 = 1 行)."""

    __tablename__ = "cancel_candidate_decisions"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cancel_candidates.id", ondelete="CASCADE"),
        nullable=False,
    )
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    old_decision: Mapped[str | None] = mapped_column(String(12), nullable=True)
    new_decision: Mapped[str | None] = mapped_column(String(12), nullable=True)
    old_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: 数える職員の id (文字の配列)。変えなかったときも、その時点の値を入れる。
    old_counted: Mapped[list | None] = mapped_column(JSONBish, nullable=True)
    new_counted: Mapped[list | None] = mapped_column(JSONBish, nullable=True)

    __table_args__ = (Index("ix_cancel_candidate_decisions_candidate_id", "candidate_id"),)
