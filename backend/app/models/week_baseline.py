"""元の予定の控え (week_baselines / week_baseline_visits) — mig 0115.

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2 (職員ごとのキャンセル率)。

週ごとに「決まった時点の予定」を控え、あとで実績と比べてキャンセル見込みを出す基準にする。

* 週の頭 (``week_baselines``) は週 1 行 (``week_start`` が UNIQUE)。一度控えたら替えない。
* ``trigger_kind`` = いつ控えたか:
  ``sms_first_send`` (その週の週のお知らせを本番の窓口で最初に送った時点) /
  ``no_sms_monday`` (お知らせを送らないまま週が始まった・月曜 0:00 日本時間の手当て) /
  ``sms_send_missed`` (お知らせを本番の窓口で送ったのに控えが無いまま週が始まった・月曜の手当て) /
  ``csv_backfill`` (カイポケの予定の CSV の控えから埋めた・12/14 の週だけ)。
* 行 (``week_baseline_visits``) は訪問 1 件 = 1 行。取消の訪問は入れない。SMS の有無に
  かかわらず、その週の全員の訪問を入れる。
* id の欄に外部キーは張らない (訪問・職員が後で消えても、控えはそのまま残す)。
  名前の欄は、控えた時点の名前 (CSV から埋めた行で id に結び付かなかったときの手がかり)。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

TRIGGER_SMS_FIRST_SEND = "sms_first_send"
TRIGGER_NO_SMS_MONDAY = "no_sms_monday"
TRIGGER_SMS_SEND_MISSED = "sms_send_missed"
TRIGGER_CSV_BACKFILL = "csv_backfill"
TRIGGERS = (
    TRIGGER_SMS_FIRST_SEND,
    TRIGGER_NO_SMS_MONDAY,
    TRIGGER_SMS_SEND_MISSED,
    TRIGGER_CSV_BACKFILL,
)


class WeekBaseline(Base):
    """週の頭 (週 1 行)."""

    __tablename__ = "week_baselines"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    week_start: Mapped[date] = mapped_column(Date, nullable=False, unique=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trigger_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    #: 控えのもと (sms_batches.id・kaipoke_csv_snapshots.id など。後で消える行もあるので文字で持つ)。
    source_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    visit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: キャンセル見込みを初めて抜き出した時刻 (mig 0116)。NULL の週はキャンセル率の分母に入れない。
    candidates_extracted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "trigger_kind IN ('sms_first_send', 'no_sms_monday', 'sms_send_missed', 'csv_backfill')",
            name="trigger_kind",
        ),
    )


class WeekBaselineVisit(Base):
    """控えた訪問 1 件."""

    __tablename__ = "week_baseline_visits"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    baseline_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("week_baselines.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: らく助の訪問の id (CSV から埋めた行は NULL)。
    visit_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    #: CSV から埋めた行で、患者様に結び付かなかったときだけ入れる。
    patient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    visit_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    primary_staff_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    primary_staff_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    secondary_staff_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    secondary_staff_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: ``visits.mentor_staff_id`` をそのまま。
    mentor_staff_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    #: 同行 (accompaniments の先頭・新人は kind=trainee)。CSV では「同行２」に印のある職員名２。
    companion_staff_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    companion_staff_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    companion_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    course_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    #: その日の患者様の状態 (mig 0116)。毎日の cron が前日と当日の分を控える。NULL = 控えが無い。
    patient_status_on_day: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: 1 人目・2 人目が新人だったか (mig 0116)。その日の cron か、初めての抜き出しで一度だけ控える。
    #: キャンセル率の分母と見込みの職員は、どちらもこの値で新人を除く。NULL = 新人ではない扱い。
    primary_is_trainee: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    secondary_is_trainee: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    __table_args__ = (
        Index("ix_week_baseline_visits_baseline_id", "baseline_id"),
        Index("ix_week_baseline_visits_visit_date", "visit_date"),
    )
