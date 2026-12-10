"""元の予定の控え (週の頭と行の表).

Revision ID: 0115_week_baselines
Revises: 0114_actual_gap_choices
Create Date: 2026-12-11

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2・§6 (職員ごとのキャンセル率の段階 1)。
新しい表 2 つだけを作る (今ある表は変えない)。

* ``week_baselines``: 週 1 行 (``week_start`` が UNIQUE)。``trigger_kind`` = sms_first_send /
  no_sms_monday / sms_send_missed / csv_backfill。
* ``week_baseline_visits``: 控えた訪問 1 件 = 1 行。訪問・患者様・職員の id に外部キーは張らない
  (訪問が後で消えても控えは残す)。

## downgrade
表を消す (控えは失われる。らく助の訪問・SMS の記録は変えない)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0115_week_baselines"
down_revision: str | Sequence[str] | None = "0114_actual_gap_choices"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HEAD = "week_baselines"
_ROWS = "week_baseline_visits"
_TS = sa.DateTime(timezone=True)
_TRIGGERS = "trigger_kind IN ('sms_first_send', 'no_sms_monday', 'sms_send_missed', 'csv_backfill')"


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def upgrade() -> None:
    op.create_table(
        _HEAD,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("taken_at", _TS, nullable=False),
        sa.Column("trigger_kind", sa.String(16), nullable=False),
        sa.Column("source_ref", sa.String(64), nullable=True),
        sa.Column("visit_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        # 名前はモデルの命名規約 (app.db.base.NAMING_CONVENTION) とそろえる。
        sa.PrimaryKeyConstraint("id", name=op.f("pk_week_baselines")),
        sa.UniqueConstraint("week_start", name=op.f("uq_week_baselines_week_start")),
        sa.CheckConstraint(_TRIGGERS, name=op.f("ck_week_baselines_trigger_kind")),
    )
    op.create_table(
        _ROWS,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("baseline_id", _uuid(), nullable=False),
        sa.Column("visit_id", _uuid(), nullable=True),
        sa.Column("patient_id", _uuid(), nullable=True),
        sa.Column("patient_name", sa.String(120), nullable=True),
        sa.Column("visit_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=True),
        sa.Column("primary_staff_id", _uuid(), nullable=True),
        sa.Column("primary_staff_name", sa.String(120), nullable=True),
        sa.Column("secondary_staff_id", _uuid(), nullable=True),
        sa.Column("secondary_staff_name", sa.String(120), nullable=True),
        sa.Column("mentor_staff_id", _uuid(), nullable=True),
        sa.Column("companion_staff_id", _uuid(), nullable=True),
        sa.Column("companion_staff_name", sa.String(120), nullable=True),
        sa.Column("companion_kind", sa.String(8), nullable=True),
        sa.Column("course_id", _uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_week_baseline_visits")),
        sa.ForeignKeyConstraint(
            ["baseline_id"],
            [f"{_HEAD}.id"],
            name=op.f("fk_week_baseline_visits_baseline_id_week_baselines"),
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_week_baseline_visits_baseline_id", _ROWS, ["baseline_id"])
    op.create_index("ix_week_baseline_visits_visit_date", _ROWS, ["visit_date"])


def downgrade() -> None:
    op.drop_index("ix_week_baseline_visits_visit_date", table_name=_ROWS)
    op.drop_index("ix_week_baseline_visits_baseline_id", table_name=_ROWS)
    op.drop_table(_ROWS)
    op.drop_table(_HEAD)
