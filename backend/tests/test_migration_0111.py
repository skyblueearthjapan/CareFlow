"""alembic migration 0111 (今日の同期の表 6 つ) のテスト.

1. 0111 が 0110 から派生し、head が単一。revision id は 32 文字以内。
2. SQLite で upgrade → 6 つの表・流れ (kind) の CHECK・部分 UNIQUE ができる。
3. downgrade で表が消え、再 upgrade で戻る。
4. 旗 6 つが FeatureKey に入り、op 2 つが SOURCE_OPS に入る (使わない間は動きを変えない)。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import get_args

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_REVISION = "0111_kaipoke_daily_sync"
_TABLES = {
    "kaipoke_sync_base_rows",
    "kaipoke_sync_event_base",
    "kaipoke_sync_settings",
    "kaipoke_daily_sync_runs",
    "kaipoke_daily_sync_items",
    "kaipoke_actual_sent",
}


def _run(engine: sa.Engine, fn_name: str) -> None:
    path = _BACKEND_ROOT / "alembic" / "versions" / f"{_REVISION}.py"
    spec = importlib.util.spec_from_file_location("migration_0111", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migration_0111"] = mod
    spec.loader.exec_module(mod)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(mod, fn_name)()


def _insert_run(conn: sa.Connection, id_: str, kind: str) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO kaipoke_daily_sync_runs (id, office_id, kind, sync_date) "
            "VALUES (:id, 'o1', :kind, '2026-12-05')"
        ),
        {"id": id_, "kind": kind},
    )


def _insert_base(conn: sa.Connection, id_: str, visit_id: str | None) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO kaipoke_sync_base_rows "
            "(id, office_id, month_start, visit_date, visit_id, synced_at, synced_by) "
            "VALUES (:id, 'o1', '2026-12-01', '2026-12-07', :visit_id, "
            "'2026-12-05 00:00:00', 'month_start')"
        ),
        {"id": id_, "visit_id": visit_id},
    )


def test_migration_0111_revision_chain() -> None:
    cfg = Config(str(_BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    rev = script.get_revision(_REVISION)
    assert rev is not None
    assert rev.down_revision == "0110_sms_notify"
    assert len(_REVISION) <= 32
    assert len(list(script.get_heads())) == 1


def test_migration_0111_upgrade_downgrade(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migration_0111.db'}")

    _run(engine, "upgrade")
    insp = inspect(engine)
    assert _TABLES <= set(insp.get_table_names())
    run_cols = {c["name"] for c in insp.get_columns("kaipoke_daily_sync_runs")}
    assert {"kind", "sync_date", "stage", "rpa_job_ids", "stop_reason"} <= run_cols
    item_cols = {c["name"] for c in insp.get_columns("kaipoke_daily_sync_items")}
    assert {"kind", "list_kind", "direction", "checked", "skipped_yesterday"} <= item_cols
    assert {"restore_row", "overwritten_values", "result", "state"} <= item_cols

    with engine.begin() as conn:
        for i, kind in enumerate(("plan_import", "plan_send", "actual_send")):
            _insert_run(conn, f"r{i}", kind)
        _insert_base(conn, "b1", "v1")
        _insert_base(conn, "b2", None)
        _insert_base(conn, "b3", None)  # visit_id NULL は何行でも
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert_run(conn, "rx", "events")  # CHECK kind
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert_base(conn, "b4", "v1")  # 部分 UNIQUE visit_id

    _run(engine, "downgrade")
    assert not (_TABLES & set(inspect(engine).get_table_names()))

    _run(engine, "upgrade")
    assert _TABLES <= set(inspect(engine).get_table_names())


def test_daily_sync_flags_and_ops_registered() -> None:
    from app.schemas.office_feature_flag import FeatureKey
    from app.services.kaipoke import sources

    keys = set(get_args(FeatureKey))
    assert {
        "kaipoke_daily_sync",
        "kaipoke_daily_sync_import",
        "kaipoke_daily_sync_send",
        "kaipoke_daily_sync_actual",
        "kaipoke_daily_sync_events_import",
        "kaipoke_daily_sync_events_send",
    } <= keys
    # §6-1: kind ごとに 1 本のジョブ。取り込みは "fetch" (sync_report では inbound)。
    assert sources._JOB_TYPES["daily-plan-import"] == "fetch"
    assert sources._JOB_TYPES["daily-plan-send"] == "push"
    assert sources._JOB_TYPES["daily-actual-send"] == "push"
    assert sources._JOB_TYPES["daily-sync-read"] == "fetch"
    assert "daily-sync" not in sources.SOURCE_OPS
    assert set(sources.SOURCE_OPS) == set(sources._JOB_TYPES)
