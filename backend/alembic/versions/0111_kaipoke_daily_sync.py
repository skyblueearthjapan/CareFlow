"""「今日の同期」の表 (段階 0 の土台).

Revision ID: 0111_kaipoke_daily_sync
Revises: 0110_sms_notify
Create Date: 2026-12-05

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §7-3・§10-4。
新しい表だけを作る (今ある表は変えない)。

1. ``kaipoke_sync_base_rows``: 予定の基準。らく助の訪問 (``visit_id``) とらく助の指紋、
   結んだカイポケの行とその指紋、拠点、そろった時刻、そろえたできごと。
   ``local_pending`` = 行ごとに戻した「らく助の未送信」の印 (§4-3)。
   ``held_*`` = 映せない違いを、カイポケの中身が変わるまで止めておく印 (§5-5)。
2. ``kaipoke_sync_event_base``: イベントの基準 (``external_id``・``staff_event_id``・指紋)。
3. ``kaipoke_sync_settings``: 月ごとの同期の始まり (``plan_month``) と、
   実績の同期を始めた日 (``actual_start``)。
4. ``kaipoke_daily_sync_runs``: 読んだ・押した回ごとの記録 (読んだ・押した・段・結果・RPA の job_id)。
   ``kind`` = 流れ (``plan_import``: カイポケの予定・イベントをらく助へ／``plan_send``:
   らく助の予定をカイポケへ／``actual_send``: QR の実績をカイポケへ)。12/5 の PO の決定で
   画面を流れごとに分けたため、鍵は流れごとに数える。行は読む・押すたびに 1 つ作るので、
   同じ日・同じ流れに何行あってもよい (UNIQUE は張らない・引くのは拠点・流れ・日の索引)。
5. ``kaipoke_daily_sync_items``: 行ごと (流れ・一覧・向き・印・前と後・戻すための行の中身・結果)。
6. ``kaipoke_actual_sent``: 実績の送った値の控え (前のカイポケの値・送った値・決まり・結果)。

``visit_id``・``staff_event_id`` には外部キーを張らない: 置換の取り込みや写しからの戻しで
訪問が作り直され、イベントは取り込みで本当に消える (§4-4・§5-6)。外部キーの SET NULL だと、
消えた番号 (なぜ向き不明かの手がかり) が失われるため、番号はそのまま持つ。

## downgrade
6 つの表を消す (基準と同期の記録は失われる)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0111_kaipoke_daily_sync"
down_revision: str | Sequence[str] | None = "0110_sms_notify"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_SYNCED_BY = "synced_by IN ('month_start', 'daily_sync', 'screen', 'revert', 'relink')"
_SETTING_KINDS = "kind IN ('plan_month', 'actual_start')"
#: 流れの種類 (12/5 PO: 画面を流れごとに分ける)。
_FLOW_KINDS = "kind IN ('plan_import', 'plan_send', 'actual_send')"
_RUN_STATUSES = "status IN ('reading', 'ready', 'running', 'done', 'failed', 'stopped')"
_LIST_KINDS = (
    "list_kind IN ('plan_in', 'plan_out', 'actual_out', 'event', 'conflict', 'unknown', "
    "'review', 'exit_wait', 'untouchable')"
)
_TARGET_TYPES = "target_type IN ('visit', 'event', 'actual')"
_DIRECTIONS = "direction IS NULL OR direction IN ('in', 'out')"
_ITEM_RESULTS = (
    "result IS NULL OR result IN ('pending', 'done', 'failed', 'unknown', 'not_tried', 'stopped')"
)
_ITEM_STATES = "state IN ('open', 'applied', 'reverted', 'held')"
_SENT_RESULTS = "result IN ('pending', 'done', 'failed', 'unknown', 'not_tried', 'stopped')"


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def _json() -> sa.types.TypeEngine:
    return postgresql.JSONB() if _is_pg() else sa.JSON()


def _user_fk(name: str) -> sa.Column:
    return sa.Column(name, _uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


def _office_fk() -> sa.Column:
    return sa.Column(
        "office_id", _uuid(), sa.ForeignKey("offices.id", ondelete="CASCADE"), nullable=False
    )


def _job_fk(name: str) -> sa.Column:
    return sa.Column(
        name, _uuid(), sa.ForeignKey("kaipoke_jobs.id", ondelete="SET NULL"), nullable=True
    )


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
    ]


def upgrade() -> None:
    op.create_table(
        "kaipoke_sync_base_rows",
        sa.Column("id", _uuid(), primary_key=True),
        _office_fk(),
        sa.Column("month_start", sa.Date(), nullable=False),
        sa.Column("visit_date", sa.Date(), nullable=False),
        sa.Column("visit_id", _uuid(), nullable=True),
        sa.Column("local_fingerprint", sa.String(64), nullable=True),
        sa.Column("local_values", _json(), nullable=True),
        sa.Column("kaipoke_row", _json(), nullable=True),
        sa.Column("kaipoke_fingerprint", sa.String(64), nullable=True),
        sa.Column("synced_at", _TS, nullable=False),
        sa.Column("synced_by", sa.String(16), nullable=False),
        sa.Column("local_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("held_kaipoke_fingerprint", sa.String(64), nullable=True),
        sa.Column("held_reason", sa.String(64), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(_SYNCED_BY, name=op.f("ck_kaipoke_sync_base_rows_synced_by")),
    )
    op.create_index(
        "uq_kaipoke_sync_base_rows_visit_id",
        "kaipoke_sync_base_rows",
        ["visit_id"],
        unique=True,
        postgresql_where=sa.text("visit_id IS NOT NULL"),
        sqlite_where=sa.text("visit_id IS NOT NULL"),
    )
    op.create_index(
        "ix_kaipoke_sync_base_rows_office_date",
        "kaipoke_sync_base_rows",
        ["office_id", "visit_date"],
    )

    op.create_table(
        "kaipoke_sync_event_base",
        sa.Column("id", _uuid(), primary_key=True),
        _office_fk(),
        sa.Column("month_start", sa.Date(), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("external_id", sa.String(64), nullable=True),
        sa.Column("staff_event_id", _uuid(), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=True),
        sa.Column("event_values", _json(), nullable=True),
        sa.Column("synced_at", _TS, nullable=False),
        sa.Column("synced_by", sa.String(16), nullable=False),
        sa.Column("local_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
        sa.CheckConstraint(_SYNCED_BY, name=op.f("ck_kaipoke_sync_event_base_synced_by")),
    )
    op.create_index(
        "uq_kaipoke_sync_event_base_staff_event_id",
        "kaipoke_sync_event_base",
        ["staff_event_id"],
        unique=True,
        postgresql_where=sa.text("staff_event_id IS NOT NULL"),
        sqlite_where=sa.text("staff_event_id IS NOT NULL"),
    )
    op.create_index(
        "ix_kaipoke_sync_event_base_external_id", "kaipoke_sync_event_base", ["external_id"]
    )
    op.create_index(
        "ix_kaipoke_sync_event_base_office_date",
        "kaipoke_sync_event_base",
        ["office_id", "event_date"],
    )

    op.create_table(
        "kaipoke_sync_settings",
        sa.Column("id", _uuid(), primary_key=True),
        _office_fk(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("started_at", _TS, nullable=False),
        _user_fk("started_by_user_id"),
        sa.Column("note", sa.Text(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(_SETTING_KINDS, name=op.f("ck_kaipoke_sync_settings_kind")),
        sa.UniqueConstraint(
            "office_id",
            "kind",
            "effective_date",
            name=op.f("uq_kaipoke_sync_settings_office_kind_date"),
        ),
    )

    op.create_table(
        "kaipoke_daily_sync_runs",
        sa.Column("id", _uuid(), primary_key=True),
        _office_fk(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("sync_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="reading"),
        _job_fk("read_job_id"),
        _job_fk("run_job_id"),
        sa.Column("read_at", _TS, nullable=True),
        _user_fk("read_by_user_id"),
        sa.Column("run_at", _TS, nullable=True),
        _user_fk("run_by_user_id"),
        sa.Column("finished_at", _TS, nullable=True),
        sa.Column("list_counts", _json(), nullable=True),
        sa.Column("unchecked_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("direction_changed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stage", sa.String(32), nullable=True),
        sa.Column("stage_results", _json(), nullable=True),
        sa.Column("rpa_job_ids", _json(), nullable=True),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("compare_result", _json(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(_FLOW_KINDS, name=op.f("ck_kaipoke_daily_sync_runs_kind")),
        sa.CheckConstraint(_RUN_STATUSES, name=op.f("ck_kaipoke_daily_sync_runs_status")),
    )
    op.create_index(
        "ix_kaipoke_daily_sync_runs_office_kind_date",
        "kaipoke_daily_sync_runs",
        ["office_id", "kind", "sync_date"],
    )

    op.create_table(
        "kaipoke_daily_sync_items",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column(
            "run_id",
            _uuid(),
            sa.ForeignKey("kaipoke_daily_sync_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _office_fk(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("list_kind", sa.String(16), nullable=False),
        sa.Column("target_type", sa.String(8), nullable=False),
        sa.Column("target_date", sa.Date(), nullable=True),
        sa.Column("visit_id", _uuid(), nullable=True),
        sa.Column("staff_event_id", _uuid(), nullable=True),
        sa.Column("external_id", sa.String(64), nullable=True),
        sa.Column("direction", sa.String(8), nullable=True),
        sa.Column("checked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("skipped_yesterday", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("before_values", _json(), nullable=True),
        sa.Column("after_values", _json(), nullable=True),
        sa.Column("overwritten_values", _json(), nullable=True),
        sa.Column("restore_row", _json(), nullable=True),
        sa.Column("base_fingerprint", sa.String(64), nullable=True),
        sa.Column("kaipoke_fingerprint", sa.String(64), nullable=True),
        sa.Column("local_fingerprint", sa.String(64), nullable=True),
        sa.Column("result", sa.String(16), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="open"),
        sa.Column("reverted_at", _TS, nullable=True),
        _user_fk("reverted_by_user_id"),
        *_timestamps(),
        sa.CheckConstraint(_FLOW_KINDS, name=op.f("ck_kaipoke_daily_sync_items_kind")),
        sa.CheckConstraint(_LIST_KINDS, name=op.f("ck_kaipoke_daily_sync_items_list_kind")),
        sa.CheckConstraint(_TARGET_TYPES, name=op.f("ck_kaipoke_daily_sync_items_target_type")),
        sa.CheckConstraint(_DIRECTIONS, name=op.f("ck_kaipoke_daily_sync_items_direction")),
        sa.CheckConstraint(_ITEM_RESULTS, name=op.f("ck_kaipoke_daily_sync_items_result")),
        sa.CheckConstraint(_ITEM_STATES, name=op.f("ck_kaipoke_daily_sync_items_state")),
    )
    # 回ごとに流れの行を引く。run_id だけで引くときもこの索引の先頭を使う。
    op.create_index(
        "ix_kaipoke_daily_sync_items_run_kind", "kaipoke_daily_sync_items", ["run_id", "kind"]
    )
    op.create_index(
        "ix_kaipoke_daily_sync_items_visit_id", "kaipoke_daily_sync_items", ["visit_id"]
    )
    op.create_index(
        "ix_kaipoke_daily_sync_items_office_date",
        "kaipoke_daily_sync_items",
        ["office_id", "target_date"],
    )

    op.create_table(
        "kaipoke_actual_sent",
        sa.Column("id", _uuid(), primary_key=True),
        _office_fk(),
        sa.Column("visit_id", _uuid(), nullable=True),
        sa.Column("visit_date", sa.Date(), nullable=False),
        sa.Column(
            "run_id",
            _uuid(),
            sa.ForeignKey("kaipoke_daily_sync_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "item_id",
            _uuid(),
            sa.ForeignKey("kaipoke_daily_sync_items.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kaipoke_before", _json(), nullable=True),
        sa.Column("sent_values", _json(), nullable=False),
        sa.Column("rule", sa.String(32), nullable=True),
        sa.Column("result", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("sent_at", _TS, nullable=True),
        *_timestamps(),
        sa.CheckConstraint(_SENT_RESULTS, name=op.f("ck_kaipoke_actual_sent_result")),
    )
    op.create_index("ix_kaipoke_actual_sent_visit_id", "kaipoke_actual_sent", ["visit_id"])
    op.create_index(
        "ix_kaipoke_actual_sent_office_date", "kaipoke_actual_sent", ["office_id", "visit_date"]
    )


def downgrade() -> None:
    """注意: 基準と同期の記録は失われる."""
    op.drop_index("ix_kaipoke_actual_sent_office_date", table_name="kaipoke_actual_sent")
    op.drop_index("ix_kaipoke_actual_sent_visit_id", table_name="kaipoke_actual_sent")
    op.drop_table("kaipoke_actual_sent")
    for name in (
        "ix_kaipoke_daily_sync_items_office_date",
        "ix_kaipoke_daily_sync_items_visit_id",
        "ix_kaipoke_daily_sync_items_run_kind",
    ):
        op.drop_index(name, table_name="kaipoke_daily_sync_items")
    op.drop_table("kaipoke_daily_sync_items")
    op.drop_index(
        "ix_kaipoke_daily_sync_runs_office_kind_date", table_name="kaipoke_daily_sync_runs"
    )
    op.drop_table("kaipoke_daily_sync_runs")
    op.drop_table("kaipoke_sync_settings")
    for name in (
        "ix_kaipoke_sync_event_base_office_date",
        "ix_kaipoke_sync_event_base_external_id",
        "uq_kaipoke_sync_event_base_staff_event_id",
    ):
        op.drop_index(name, table_name="kaipoke_sync_event_base")
    op.drop_table("kaipoke_sync_event_base")
    for name in (
        "ix_kaipoke_sync_base_rows_office_date",
        "uq_kaipoke_sync_base_rows_visit_id",
    ):
        op.drop_index(name, table_name="kaipoke_sync_base_rows")
    op.drop_table("kaipoke_sync_base_rows")
