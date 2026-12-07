"""実績とのずれへの答え (kaipoke_actual_gap_choices) — mig 0114.

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §8 (PO 12/7)。

取り込みの後に出す「カイポケで実績だけ時刻が変わった訪問」に、人が選んだ答えを 1 行置く。
取り込み直しても同じずれを二度聞かない。どちらの答えもカイポケへは書かない。

* ``choice`` = ``actual`` (実績に合わせる) / ``plan`` (予定のままにする)。
* 目印は画面の［予定のままにする］と同じ: 日・利用者・担当と、予定・実績の時刻の組。
  訪問の id は使わない (取り込みで訪問が作り直され、id が変わるため)。
  カイポケの実績の時刻が後で変われば目印が合わず、もう一度聞く。
* ``office_id`` は持たない: ずれは拠点で絞らず、実績の写し (``kaipoke_source_snapshots``)
  も ``office_id`` を常に NULL で置くため。
"""

from __future__ import annotations

import uuid
from datetime import date, time

from sqlalchemy import CheckConstraint, Date, ForeignKey, String, Time, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

CHOICE_ACTUAL = "actual"
CHOICE_PLAN = "plan"


class KaipokeActualGapChoice(Base, TimestampMixin):
    """ずれ 1 件への答え。"""

    __tablename__ = "kaipoke_actual_gap_choices"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    visit_date: Mapped[date] = mapped_column(Date, nullable=False)
    #: らく助の利用者名 (ずれの一覧の ``patient_name``)。
    patient_name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: カイポケの予定の行の担当 (「・」でつなぐ。ずれの一覧の ``staff_name``)。
    staff_name: Mapped[str] = mapped_column(String(255), nullable=False)
    plan_start: Mapped[time] = mapped_column(Time, nullable=False)
    plan_end: Mapped[time] = mapped_column(Time, nullable=False)
    actual_start: Mapped[time] = mapped_column(Time, nullable=False)
    actual_end: Mapped[time] = mapped_column(Time, nullable=False)
    choice: Mapped[str] = mapped_column(String(8), nullable=False)
    chosen_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("choice IN ('actual', 'plan')", name="choice"),
        UniqueConstraint(
            "visit_date",
            "patient_name",
            "staff_name",
            "plan_start",
            "plan_end",
            "actual_start",
            "actual_end",
            name="uq_kaipoke_actual_gap_choices_key",
        ),
    )
