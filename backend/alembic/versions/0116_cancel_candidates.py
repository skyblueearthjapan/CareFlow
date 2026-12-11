"""キャンセル見込みと人の判定の表.

Revision ID: 0116_cancel_candidates
Revises: 0115_week_baselines
Create Date: 2026-12-11

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §3〜§5 (職員ごとのキャンセル率の段階 2)・
API ``docs/plans/staff-cancel-rate-api-2026-12-11.md``。新しい表 3 つを作り、0115 の控えの表に
空を許す欄を足す (今ある行の値は変えない)。

* ``cancel_candidates``: 元の予定の訪問 1 件 (``week_baseline_visits``) に 1 行まで
  (``baseline_visit_id`` が UNIQUE・抜き出しを何回流しても 1 行)。
* ``cancel_candidate_staff``: 見込みの職員 (1 人目・2 人目・数えるか)。
* ``cancel_candidate_decisions``: 人の判定の履歴。
* ``week_baselines.candidates_extracted_at``: 見込みを抜き出した週の印 (率の分母に入れる週)。
* ``week_baseline_visits.patient_status_on_day``: その日の患者様の状態 (毎日の cron が控える。
  患者様の状態の履歴が無いため、短い入院・休止を見落とさないように)。
* ``week_baseline_visits.primary_is_trainee`` / ``secondary_is_trainee``: その時点で新人だったか
  (率の分母と見込みの職員を同じ値で決める)。

## downgrade
表と足した欄を消す (見込みと人の判定は失われる。元の予定の控えの行は変えない)。
"""

# ruff: noqa: I001
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0116_cancel_candidates"
down_revision: str | Sequence[str] | None = "0115_week_baselines"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CAND = "cancel_candidates"
_STAFF = "cancel_candidate_staff"
_HIST = "cancel_candidate_decisions"
_TS = sa.DateTime(timezone=True)


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _uuid() -> sa.types.TypeEngine:
    return postgresql.UUID(as_uuid=True) if _is_pg() else sa.Uuid()


def _json() -> sa.types.TypeEngine:
    return postgresql.JSONB() if _is_pg() else sa.JSON()


def upgrade() -> None:
    op.create_table(
        _CAND,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("baseline_visit_id", _uuid(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("visit_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=True),
        sa.Column("patient_id", _uuid(), nullable=True),
        sa.Column("patient_name", sa.String(120), nullable=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("resolution", sa.String(16), nullable=True),
        sa.Column("evidence_date", sa.Date(), nullable=True),
        sa.Column("evidence_time", sa.Time(), nullable=True),
        sa.Column("flags", _json(), nullable=False),
        sa.Column("decision", sa.String(12), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("decided_by_user_id", _uuid(), nullable=True),
        sa.Column("decided_at", _TS, nullable=True),
        sa.Column("extracted_at", _TS, nullable=False),
        sa.Column("refreshed_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        # 名前はモデルの命名規約 (app.db.base.NAMING_CONVENTION) とそろえる。
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cancel_candidates")),
        sa.UniqueConstraint(
            "baseline_visit_id", name=op.f("uq_cancel_candidates_baseline_visit_id")
        ),
        sa.ForeignKeyConstraint(
            ["baseline_visit_id"],
            ["week_baseline_visits.id"],
            name=op.f("fk_cancel_candidates_baseline_visit_id_week_baseline_visits"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"],
            ["users.id"],
            name=op.f("fk_cancel_candidates_decided_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "state IN ('provisional', 'confirmed')", name=op.f("ck_cancel_candidates_state")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'resolved')", name=op.f("ck_cancel_candidates_status")
        ),
        sa.CheckConstraint(
            "resolution IS NULL OR resolution IN ('actual_found', 'transfer')",
            name=op.f("ck_cancel_candidates_resolution"),
        ),
        sa.CheckConstraint(
            "decision IS NULL OR decision IN ('patient', 'office', 'not_cancel')",
            name=op.f("ck_cancel_candidates_decision"),
        ),
    )
    op.create_index("ix_cancel_candidates_week_start", _CAND, ["week_start"])
    op.create_index("ix_cancel_candidates_visit_date", _CAND, ["visit_date"])

    op.create_table(
        _STAFF,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("candidate_id", _uuid(), nullable=False),
        sa.Column("staff_id", _uuid(), nullable=True),
        sa.Column("staff_name", sa.String(120), nullable=True),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("counted", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cancel_candidate_staff")),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            [f"{_CAND}.id"],
            name=op.f("fk_cancel_candidate_staff_candidate_id_cancel_candidates"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "candidate_id", "role", name=op.f("uq_cancel_candidate_staff_candidate_id_role")
        ),
        sa.CheckConstraint(
            "role IN ('primary', 'secondary')", name=op.f("ck_cancel_candidate_staff_role")
        ),
    )
    op.create_index("ix_cancel_candidate_staff_staff_id", _STAFF, ["staff_id"])

    op.create_table(
        _HIST,
        sa.Column("id", _uuid(), nullable=False),
        sa.Column("candidate_id", _uuid(), nullable=False),
        sa.Column("changed_by_user_id", _uuid(), nullable=True),
        sa.Column("changed_at", _TS, nullable=False),
        sa.Column("old_decision", sa.String(12), nullable=True),
        sa.Column("new_decision", sa.String(12), nullable=True),
        sa.Column("old_note", sa.Text(), nullable=True),
        sa.Column("new_note", sa.Text(), nullable=True),
        sa.Column("old_counted", _json(), nullable=True),
        sa.Column("new_counted", _json(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cancel_candidate_decisions")),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            [f"{_CAND}.id"],
            name=op.f("fk_cancel_candidate_decisions_candidate_id_cancel_candidates"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by_user_id"],
            ["users.id"],
            name=op.f("fk_cancel_candidate_decisions_changed_by_user_id_users"),
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_cancel_candidate_decisions_candidate_id", _HIST, ["candidate_id"])

    with op.batch_alter_table("week_baselines") as batch:
        batch.add_column(sa.Column("candidates_extracted_at", _TS, nullable=True))
    with op.batch_alter_table("week_baseline_visits") as batch:
        batch.add_column(sa.Column("patient_status_on_day", sa.String(16), nullable=True))
        batch.add_column(sa.Column("primary_is_trainee", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("secondary_is_trainee", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_index("ix_cancel_candidate_decisions_candidate_id", table_name=_HIST)
    op.drop_table(_HIST)
    op.drop_index("ix_cancel_candidate_staff_staff_id", table_name=_STAFF)
    op.drop_table(_STAFF)
    op.drop_index("ix_cancel_candidates_visit_date", table_name=_CAND)
    op.drop_index("ix_cancel_candidates_week_start", table_name=_CAND)
    op.drop_table(_CAND)

    with op.batch_alter_table("week_baseline_visits") as batch:
        batch.drop_column("secondary_is_trainee")
        batch.drop_column("primary_is_trainee")
        batch.drop_column("patient_status_on_day")
    with op.batch_alter_table("week_baselines") as batch:
        batch.drop_column("candidates_extracted_at")
