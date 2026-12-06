"""イベントをカイポケから消す控えの表 (イベントの削除をカイポケへ送る).

Revision ID: 0113_event_kaipoke_deletes
Revises: 0112_kaipoke_month_sends
Create Date: 2026-12-06

正典: ``docs/plans/kaipoke-event-delete-design-2026-12-06.md`` §3-1 (PO 12/6 案 A)。
新しい表 ``staff_event_kaipoke_deletes`` だけを作る (今ある表は変えない)。

* らく助でカイポケ由来のイベント (``staff_events.source='kaipoke'``・番号あり) を消したとき 1 行。
* ``status`` = pending (送る前) / sent (消せた・もう無かった) / failed (送れなかった) /
  withdrawn (取りやめ)。
* 同じ ``external_id`` で「まだ消す」(pending・failed) の行は 1 つだけ (部分 UNIQUE)。
* ``staff_event_id`` に外部キーを張らない (イベントの行はもう消えている。戻すときの手がかり)。

## downgrade
表を消す (まだ送っていない控えは失われ、次の取り込みでイベントがらく助に戻る)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0113_event_kaipoke_deletes"
down_revision: str | Sequence[str] | None = "0112_kaipoke_month_sends"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "staff_event_kaipoke_deletes"
_TS = sa.DateTime(timezone=True)
_STATUSES = "status IN ('pending', 'sent', 'failed', 'withdrawn')"
_ACTIVE = "status IN ('pending', 'failed')"


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column(
            "staff_id",
            _uuid(),
            sa.ForeignKey("staff.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("staff_event_id", _uuid(), nullable=True),
        sa.Column("external_id", sa.String(64), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("requested_at", _TS, nullable=False),
        sa.Column(
            "requested_by_user_id",
            _uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("sent_at", _TS, nullable=True),
        sa.Column(
            "job_id",
            _uuid(),
            sa.ForeignKey("kaipoke_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_reason", sa.String(64), nullable=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(_STATUSES, name=op.f("ck_staff_event_kaipoke_deletes_status")),
    )
    op.create_index(
        "uq_staff_event_kaipoke_deletes_active_external",
        _TABLE,
        ["external_id"],
        unique=True,
        postgresql_where=sa.text(_ACTIVE),
        sqlite_where=sa.text(_ACTIVE),
    )
    op.create_index("ix_staff_event_kaipoke_deletes_date", _TABLE, ["event_date", "status"])


def downgrade() -> None:
    op.drop_index("ix_staff_event_kaipoke_deletes_date", table_name=_TABLE)
    op.drop_index("uq_staff_event_kaipoke_deletes_active_external", table_name=_TABLE)
    op.drop_table(_TABLE)
