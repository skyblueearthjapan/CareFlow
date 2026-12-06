"""alembic migration 0113 (イベントをカイポケから消す控えの表) のテスト.

1. 0113 が 0112 から派生し、head が 1 つだけ (名前は見ない)。revision id は 32 文字以内。
2. SQLite で upgrade → 表・status の CHECK・「まだ消す」(pending・failed) の部分 UNIQUE ができる。
3. downgrade で表が消え、再 upgrade で戻る。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_REVISION = "0113_event_kaipoke_deletes"
_TABLE = "staff_event_kaipoke_deletes"


def _run(engine: sa.Engine, fn_name: str) -> None:
    path = _BACKEND_ROOT / "alembic" / "versions" / f"{_REVISION}.py"
    spec = importlib.util.spec_from_file_location("migration_0113", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migration_0113"] = mod
    spec.loader.exec_module(mod)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(mod, fn_name)()


def _insert(conn: sa.Connection, id_: str, status: str, ext: str = "1:2:2026-12-08") -> None:
    conn.execute(
        sa.text(
            f"INSERT INTO {_TABLE} (id, staff_id, external_id, event_date, start_time, "
            "end_time, title, status, requested_at) VALUES (:id, 's1', :ext, '2026-12-08', "
            "'09:00:00', '10:00:00', '朝会', :status, '2026-12-06 00:00:00')"
        ),
        {"id": id_, "status": status, "ext": ext},
    )


def test_migration_0113_revision_chain() -> None:
    cfg = Config(str(_BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    rev = script.get_revision(_REVISION)
    assert rev is not None
    assert rev.down_revision == "0112_kaipoke_month_sends"
    assert len(_REVISION) <= 32
    # head の名前は見ない (次の migration で落ちないように)。head が 1 つだけかを見る
    # (ほかの migration の試験と同じ決まり)。
    assert len(list(script.get_heads())) == 1


def test_migration_0113_upgrade_downgrade(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migration_0113.db'}")

    _run(engine, "upgrade")
    insp = inspect(engine)
    assert _TABLE in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    assert {
        "staff_id",
        "staff_event_id",
        "external_id",
        "event_date",
        "start_time",
        "end_time",
        "title",
        "status",
        "requested_at",
        "requested_by_user_id",
        "sent_at",
        "job_id",
        "last_reason",
    } <= cols

    with engine.begin() as conn:
        _insert(conn, "a1", "pending")
        _insert(conn, "a2", "sent")  # 済んだ行は何行でも
        _insert(conn, "a3", "withdrawn")
        _insert(conn, "a4", "pending", ext="1:2:2026-12-09")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert(conn, "a5", "pending")  # 同じ番号の「まだ消す」は 1 行だけ
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert(conn, "a6", "failed")  # failed も「まだ消す」
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert(conn, "a7", "deleted", ext="1:2:2026-12-10")  # CHECK status

    _run(engine, "downgrade")
    assert _TABLE not in inspect(engine).get_table_names()

    _run(engine, "upgrade")
    assert _TABLE in inspect(engine).get_table_names()
