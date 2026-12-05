"""月をまとめてカイポケへ送る 1 回の表 (連携の画面の段階 2).

Revision ID: 0112_kaipoke_month_sends
Revises: 0111_kaipoke_daily_sync
Create Date: 2026-12-05

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15。
新しい表 ``kaipoke_month_sends`` だけを作る (今ある表は変えない)。

* 1 回 = 1 行。``state`` = scheduled / running / completed / stopped / failed / cancelled。
* ``weeks`` = 週ごとの状態・件数・失敗の行 (JSON)。週ごとの送信は今の ``kaipoke_jobs`` に残る。
* ``scheduled_at`` = 今夜 22 時の予約。月の実績の cron (``/monthly-actual/scheduled/run``) が始める。

## downgrade
表を消す (月をまとめて送った記録は失われる。週ごとの送信の記録は ``kaipoke_jobs`` に残る)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0112_kaipoke_month_sends"
down_revision: str | Sequence[str] | None = "0111_kaipoke_daily_sync"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_STATES = "state IN ('scheduled', 'running', 'completed', 'stopped', 'failed', 'cancelled')"
_MODES = "mode IN ('now', 'tonight')"


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def _json() -> sa.types.TypeEngine:
    return postgresql.JSONB() if _is_pg() else sa.JSON()


def upgrade() -> None:
    op.create_table(
        "kaipoke_month_sends",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("scheduled_at", _TS, nullable=True),
        sa.Column("started_at", _TS, nullable=True),
        sa.Column("finished_at", _TS, nullable=True),
        sa.Column("heartbeat_at", _TS, nullable=True),
        sa.Column("stop_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("retry_of", _uuid(), nullable=True),
        sa.Column("only_weeks", _json(), nullable=True),
        sa.Column("weeks", _json(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_by_user_id",
            _uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(_STATES, name=op.f("ck_kaipoke_month_sends_state")),
        sa.CheckConstraint(_MODES, name=op.f("ck_kaipoke_month_sends_mode")),
    )
    op.create_index("ix_kaipoke_month_sends_month", "kaipoke_month_sends", ["month", "created_at"])
    op.create_index("ix_kaipoke_month_sends_state", "kaipoke_month_sends", ["state"])


def downgrade() -> None:
    op.drop_index("ix_kaipoke_month_sends_state", table_name="kaipoke_month_sends")
    op.drop_index("ix_kaipoke_month_sends_month", table_name="kaipoke_month_sends")
    op.drop_table("kaipoke_month_sends")
