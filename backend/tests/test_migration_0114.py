"""alembic migration 0114 (実績とのずれへの答えの表) のテスト.

1. 0114 が 0113 から派生し、head が 1 つだけ (名前は見ない)。revision id は 32 文字以内。
2. SQLite で upgrade → 表・choice の CHECK・目印の UNIQUE・名前の付いた主キーと外部キーができる。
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
_REVISION = "0114_actual_gap_choices"
_TABLE = "kaipoke_actual_gap_choices"


def _run(engine: sa.Engine, fn_name: str) -> None:
    path = _BACKEND_ROOT / "alembic" / "versions" / f"{_REVISION}.py"
    spec = importlib.util.spec_from_file_location("migration_0114", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migration_0114"] = mod
    spec.loader.exec_module(mod)
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(mod, fn_name)()


def _insert(conn: sa.Connection, id_: str, choice: str, actual_start: str = "15:30:00") -> None:
    conn.execute(
        sa.text(
            f"INSERT INTO {_TABLE} (id, visit_date, patient_name, staff_name, plan_start, "
            "plan_end, actual_start, actual_end, choice) VALUES (:id, '2026-12-07', "
            "'加藤 花子', '本名 さくら', '16:35:00', '17:10:00', :astart, '16:05:00', :choice)"
        ),
        {"id": id_, "choice": choice, "astart": actual_start},
    )


def test_migration_0114_revision_chain() -> None:
    cfg = Config(str(_BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    rev = script.get_revision(_REVISION)
    assert rev is not None
    assert rev.down_revision == "0113_event_kaipoke_deletes"
    assert len(_REVISION) <= 32
    assert len(list(script.get_heads())) == 1


def test_migration_0114_upgrade_downgrade(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migration_0114.db'}")

    _run(engine, "upgrade")
    insp = inspect(engine)
    assert _TABLE in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    assert {
        "id",
        "visit_date",
        "patient_name",
        "staff_name",
        "plan_start",
        "plan_end",
        "actual_start",
        "actual_end",
        "choice",
        "chosen_by_user_id",
        "created_at",
        "updated_at",
    } <= cols
    # 主キー・外部キーの名前はモデルの命名規約とそろえる。
    assert insp.get_pk_constraint(_TABLE)["name"] == "pk_kaipoke_actual_gap_choices"
    (fk,) = insp.get_foreign_keys(_TABLE)
    assert fk["name"] == "fk_kaipoke_actual_gap_choices_chosen_by_user_id_users"
    assert (fk["constrained_columns"], fk["referred_table"]) == (["chosen_by_user_id"], "users")

    with engine.begin() as conn:
        _insert(conn, "a1", "plan")
        _insert(conn, "a2", "actual", actual_start="15:00:00")  # 実績の時刻が違えば別の目印
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert(conn, "a3", "actual")  # 同じ目印は 1 行だけ
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert(conn, "a4", "skip", actual_start="14:00:00")  # CHECK choice

    _run(engine, "downgrade")
    assert _TABLE not in inspect(engine).get_table_names()

    _run(engine, "upgrade")
    assert _TABLE in inspect(engine).get_table_names()
