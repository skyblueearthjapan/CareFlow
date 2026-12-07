"""実績とのずれへの答えの表 (取り込み直しても同じずれを二度聞かない).

Revision ID: 0114_actual_gap_choices
Revises: 0113_event_kaipoke_deletes
Create Date: 2026-12-07

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §8 (PO 12/7)。
新しい表 ``kaipoke_actual_gap_choices`` だけを作る (今ある表は変えない)。

* ずれ 1 件への答え = 1 行。``choice`` = actual (実績に合わせる) / plan (予定のままにする)。
* 目印 (UNIQUE) = 日・利用者・担当・予定の開始と終わり・実績の開始と終わり。
  訪問の id は使わない (取り込みで訪問が作り直されるため)。
* どちらの答えもカイポケへは書かない。

## downgrade
表を消す (答えは失われ、次の取り込みでずれをもう一度聞く。らく助の訪問は変えない)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0114_actual_gap_choices"
down_revision: str | Sequence[str] | None = "0113_event_kaipoke_deletes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "kaipoke_actual_gap_choices"
_TS = sa.DateTime(timezone=True)
_CHOICES = "choice IN ('actual', 'plan')"


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("visit_date", sa.Date(), nullable=False),
        sa.Column("patient_name", sa.String(255), nullable=False),
        sa.Column("staff_name", sa.String(255), nullable=False),
        sa.Column("plan_start", sa.Time(), nullable=False),
        sa.Column("plan_end", sa.Time(), nullable=False),
        sa.Column("actual_start", sa.Time(), nullable=False),
        sa.Column("actual_end", sa.Time(), nullable=False),
        sa.Column("choice", sa.String(8), nullable=False),
        sa.Column("chosen_by_user_id", _uuid(), nullable=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        # 名前はモデルの命名規約 (app.db.base.NAMING_CONVENTION) とそろえる。
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kaipoke_actual_gap_choices")),
        sa.ForeignKeyConstraint(
            ["chosen_by_user_id"],
            ["users.id"],
            name=op.f("fk_kaipoke_actual_gap_choices_chosen_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(_CHOICES, name=op.f("ck_kaipoke_actual_gap_choices_choice")),
        sa.UniqueConstraint(
            "visit_date",
            "patient_name",
            "staff_name",
            "plan_start",
            "plan_end",
            "actual_start",
            "actual_end",
            name=op.f("uq_kaipoke_actual_gap_choices_key"),
        ),
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
