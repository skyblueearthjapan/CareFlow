"""RK_MODE=web（管理者の PC から本人のアカウントで画面と同じ入口だけを使う）の試験。ネットワークには出ない。"""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rk import RkError  # noqa: E402
from rk import sqlrun  # noqa: E402
from rk.applyrun import apply_plan, undo_run  # noqa: E402
from rk.backup import recent_backup, run_backup  # noqa: E402
from rk.config import DEFAULT_BASE_URL, Config, load_config  # noqa: E402
from rk.opsbase import Op, Registry  # noqa: E402

NOW = datetime(2026, 12, 18, 1, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for k in ("RK_ENV", "RK_MODE", "RK_SSH", "RK_API_PORT", "RK_IDENTIFIER", "RK_PASSWORD", "RK_PG_CONTAINER",
              "RK_BASE_URL", "RK_RUNS_DIR"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _web(tmp_path, **kw):
    return Config(mode="web", base_url=DEFAULT_BASE_URL, runs_dir=tmp_path / "runs",
                  reports_dir=tmp_path / "reports", home=tmp_path / ".rakusuke", **kw)


def _no_subprocess(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("web で subprocess（ssh・psql・pg_dump）を呼んだ")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)


# ---------- 設定 ----------
def test_config_web_default_base_url(home, monkeypatch):
    monkeypatch.setenv("RK_MODE", "web")
    cfg = load_config()
    assert cfg.mode == "web" and cfg.base_url == DEFAULT_BASE_URL
    assert cfg.token_path == home / ".rakusuke" / "token.json"
    monkeypatch.setenv("RK_BASE_URL", "https://example.test/api/v1/")
    assert load_config().base_url == "https://example.test/api/v1"


def test_config_web_staging_needs_explicit_url(home, monkeypatch):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_ENV", "staging")
    with pytest.raises(RkError, match="RK_BASE_URL"):
        load_config()
    monkeypatch.setenv("RK_BASE_URL", "https://stg.example.test/api/v1")
    cfg = load_config()
    assert cfg.base_url == "https://stg.example.test/api/v1" and cfg.token_path.name == "token-staging.json"


@pytest.mark.parametrize("bad", [
    "http://carelink.kaipoke-api.net/api/v1",
    "https://user:pw@carelink.kaipoke-api.net/api/v1",
    "https://user@carelink.kaipoke-api.net/api/v1",
    "https://carelink.kaipoke-api.net/api/v1?x=1",
    "https://carelink.kaipoke-api.net/api/v1#a",
    "https://carelink.kaipoke-api.net /api/v1",
    " https://carelink.kaipoke-api.net/api/v1",
    "https://carelink.kaipoke-api.net/api/v1\n",
    "https://carelink.kaipoke-api.net:8443/api/v1",
    "https://127.0.0.1/api/v1",
    "https://localhost/api/v1",
    "https://carelink.kaipoke-api.net/../x",
    "ftp://carelink.kaipoke-api.net/api/v1",
])
def test_config_web_rejects_bad_base_url(home, monkeypatch, bad):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_BASE_URL", bad)
    with pytest.raises(RkError, match="RK_BASE_URL"):
        load_config()


def test_config_other_modes_unchanged(home, monkeypatch):
    monkeypatch.setenv("RK_BASE_URL", "http://bad")  # web 以外では読まない
    assert load_config().mode == "pc" and load_config().base_url == ""
    monkeypatch.setenv("RK_MODE", "vps")
    assert load_config().mode == "vps"
    monkeypatch.setenv("RK_MODE", "cloud")
    with pytest.raises(RkError, match="web"):
        load_config()


# ---------- つなぎ方 ----------
def test_open_api_web_uses_no_tunnel(tmp_path, monkeypatch):
    from rk import session
    _no_subprocess(monkeypatch)
    made = []

    class FakeHttp:
        def __init__(self, base_url, *a, **k):
            made.append(base_url)

    def no_tunnel(cfg):
        raise AssertionError("web で SSH のトンネルを張った")

    monkeypatch.setattr(session, "Http", FakeHttp)
    with session.open_api(_web(tmp_path), tunnel_factory=no_tunnel) as api:
        assert isinstance(api, session.RkApi)
    assert made == [DEFAULT_BASE_URL]


def test_ssh_paths_refuse_in_web(tmp_path, monkeypatch):
    from rk.transport import SshTunnel, remote_cmd
    _no_subprocess(monkeypatch)
    cfg = _web(tmp_path)
    with pytest.raises(RkError):
        remote_cmd(cfg, ["ls"])
    with pytest.raises(RkError):
        SshTunnel(cfg).__enter__()


def test_whoami_web_does_not_show_ssh(home, monkeypatch, capsys):
    from rk import cli, session

    class FakeApi:
        def get(self, path, params=None):
            return {"username": "kobayashi", "display_name": "小林", "role": "admin"}

    import contextlib

    @contextlib.contextmanager
    def fake_open(cfg, tunnel_factory=None):
        yield FakeApi()

    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setattr(session, "open_api", fake_open)
    assert cli.main(["whoami"]) == 0
    out = capsys.readouterr().out
    assert "RK_MODE=web" in out and "ssh" not in out and DEFAULT_BASE_URL in out


# ---------- SQL ----------
def test_run_sql_refused_in_web(tmp_path, monkeypatch):
    _no_subprocess(monkeypatch)

    def runner(*a):
        raise AssertionError("web で SQL を流した")
    with pytest.raises(RkError, match="この PC では集計の SQL は使えません"):
        sqlrun.run_sql(_web(tmp_path), "select 1", runner=runner)


@pytest.mark.parametrize("argv", [["sql", "week_visits"], ["sql", "--file", "x.sql"], ["sql", "--list"]])
def test_cli_sql_refused_in_web(home, monkeypatch, capsys, argv):
    from rk import cli
    _no_subprocess(monkeypatch)
    monkeypatch.setenv("RK_MODE", "web")
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "この PC では集計の SQL は使えません。画面と同じ読み口（rk get）で答えるか、" \
           "らく助の画面の右下のエージェントに頼んでください。" in err


def test_period_scope_refused_in_web(home, monkeypatch, capsys):
    from rk import cli
    _no_subprocess(monkeypatch)
    monkeypatch.setenv("RK_MODE", "web")
    assert cli.main(["period", "scope", "--month", "2026-12"]) == 1
    assert "集計の SQL は使えません" in capsys.readouterr().err


# ---------- backup ----------
def test_backup_web_writes_marker_without_ssh(tmp_path, monkeypatch):
    _no_subprocess(monkeypatch)

    def runner(*a):
        raise AssertionError("web で ssh/pg_dump を呼んだ")
    cfg = _web(tmp_path)
    rec = run_backup(cfg, "w51-absence", runner=runner, now=NOW)
    assert rec == {"kind": "web", "mode": "web", "label": "w51-absence", "at_utc": "2026-12-18T01:00:00Z"}
    lines = (cfg.runs_dir / "backups.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1]) == rec
    assert recent_backup(cfg, now=NOW + timedelta(minutes=29))["label"] == "w51-absence"
    assert recent_backup(cfg, now=NOW + timedelta(minutes=31)) is None
    with pytest.raises(RkError):
        run_backup(cfg, "Bad Label", runner=runner, now=NOW)


def test_cli_backup_web_message(home, monkeypatch, capsys, tmp_path):
    from rk import cli
    _no_subprocess(monkeypatch)
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_RUNS_DIR", str(tmp_path / "runs"))
    assert cli.main(["backup", "--label", "w51"]) == 0
    out = capsys.readouterr().out
    assert "サーバーの控え（pg_dump）を取れません" in out
    assert json.loads((tmp_path / "runs" / "backups.jsonl").read_text(encoding="utf-8"))["kind"] == "web"


# ---------- apply / undo ----------
class FakeApi:
    def __init__(self):
        self.staff = {"v1": "S1"}
        self.calls = []

    def get(self, path, params=None):
        self.calls.append(("GET", path, params))
        if path == "/auth/me":
            return {"id": "u1", "username": "kobayashi", "display_name": "小林", "role": "admin",
                    "access_token": "secret-should-not-be-kept"}
        if path == "/visits":
            return [{"id": "v1", "staff": self.staff["v1"], "date": "2026-12-16"}]
        return {"staff": self.staff[path.rsplit("/", 1)[-1]]}

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        self.staff[path.rsplit("/", 1)[-1]] = body["staff"]
        return {"ok": True}


class SetStaff(Op):
    name = "t-set-staff"
    summary = "担当を替える（試験）"

    def validate(self, op):
        return []

    def request(self, op):
        return ("PATCH", f"/t/{op['visit_id']}", {"staff": op["to"]})

    def snapshot(self, api, op):
        return api.get(f"/t/{op['visit_id']}")

    def inverse(self, op, before):
        return [{"op": "t-set-staff", "visit_id": op["visit_id"], "to": before["staff"]}]


@pytest.fixture
def reg():
    r = Registry()
    r.add(SetStaff)
    return r


def _plan():
    return {"kind": "staff-absence", "title": "試験の案", "target": {"date": "2026-12-16"},
            "summary": ["1 件"], "ops": [{"op": "t-set-staff", "visit_id": "v1", "to": "S9", "label": "v1 → S9"}],
            "checks": [], "warnings": []}


def _write_log(cfg, *recs):
    cfg.runs_dir.mkdir(parents=True, exist_ok=True)
    (cfg.runs_dir / "backups.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


AT = (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
DUMP = {"label": "d", "path": "/opt/carelink/backups/agent-d.sql.gz", "at_utc": AT, "size": 5_000_000}
MARK = {"kind": "web", "mode": "web", "label": "m", "at_utc": AT}


def test_web_apply_needs_web_marker_not_dump(tmp_path, reg):
    cfg = _web(tmp_path)
    api = FakeApi()
    _write_log(cfg, DUMP)
    with pytest.raises(RkError, match="印がありません"):
        apply_plan(cfg, _plan(), api, approved="今泉 12/18", registry=reg, now=NOW)
    with pytest.raises(RkError, match="--backup"):
        apply_plan(cfg, _plan(), api, approved="今泉 12/18", backup=DUMP["path"], registry=reg, now=NOW)
    with pytest.raises(RkError, match="approved"):
        apply_plan(cfg, _plan(), api, approved="", registry=reg, now=NOW)
    assert api.calls == []


def test_pc_apply_does_not_accept_web_marker(tmp_path, reg):
    cfg = Config(runs_dir=tmp_path / "runs", reports_dir=tmp_path / "reports")
    api = FakeApi()
    _write_log(cfg, MARK)
    with pytest.raises(RkError, match="バックアップ"):
        apply_plan(cfg, _plan(), api, approved="今泉", registry=reg, now=NOW)
    vps = Config(mode="vps", runs_dir=tmp_path / "runs", reports_dir=tmp_path / "reports")
    with pytest.raises(RkError, match="バックアップ"):
        apply_plan(vps, _plan(), api, approved="今泉", registry=reg, now=NOW)
    assert api.calls == []
    assert recent_backup(cfg, now=NOW) is None
    _write_log(cfg, MARK, DUMP)  # dump の記録は今までどおり通る
    assert recent_backup(cfg, now=NOW)["label"] == "d"


def test_web_apply_writes_before_json_and_user(tmp_path, reg):
    cfg = _web(tmp_path)
    api = FakeApi()
    _write_log(cfg, DUMP, MARK)
    res = apply_plan(cfg, _plan(), api, approved="今泉 12/18", registry=reg, now=NOW)
    assert res["ok"] and res["applied"] == 1 and res["mode"] == "web"
    run = Path(res["run_dir"])
    before = json.loads((run / "before.json").read_text(encoding="utf-8"))
    assert before["week_start"] == "2026-12-14" and before["week_end"] == "2026-12-20"
    assert before["visits"][0]["staff"] == "S1"  # 書く前の状態
    meta = json.loads((run / "meta.json").read_text(encoding="utf-8"))
    assert meta["mode"] == "web" and meta["backup"]["kind"] == "web"
    assert meta["user"] == {"id": "u1", "username": "kobayashi", "display_name": "小林", "role": "admin"}
    assert "secret-should-not-be-kept" not in "".join(p.read_text(encoding="utf-8") for p in run.iterdir())
    # 読み直しは書く前
    first_write = next(i for i, c in enumerate(api.calls) if c[0] == "PATCH")
    visits_read = next(i for i, c in enumerate(api.calls) if c[1] == "/visits")
    assert visits_read < first_write
    assert api.calls[visits_read][2]["week_start"] == "2026-12-14"

    from rk.applyrun import summary_ja
    assert "らく助の画面で合わせてください" not in summary_ja(res)  # 戻せる操作なので rk undo を案内
    assert "rk undo" in summary_ja(res)

    # undo も web の印で通り、before.json を残す
    und = undo_run(cfg, res["run_id"], api, approved="今泉 12/18", registry=reg, now=NOW + timedelta(seconds=5))
    assert und["ok"] and api.staff["v1"] == "S1"
    assert (Path(und["run_dir"]) / "before.json").exists()


def test_web_undo_refused_without_marker(tmp_path, reg):
    cfg = _web(tmp_path)
    api = FakeApi()
    _write_log(cfg, MARK)
    res = apply_plan(cfg, _plan(), api, approved="今泉", registry=reg, now=NOW)
    _write_log(cfg, DUMP)  # 印が消えて dump だけ
    with pytest.raises(RkError, match="印がありません"):
        undo_run(cfg, res["run_id"], api, approved="今泉", registry=reg, now=NOW)


def test_web_apply_stops_when_week_unreadable(tmp_path, reg):
    cfg = _web(tmp_path)

    class Bad(FakeApi):
        def get(self, path, params=None):
            if path == "/visits":
                return {"detail": "?"}
            return super().get(path, params)
    api = Bad()
    _write_log(cfg, MARK)
    with pytest.raises(RkError, match="読み直せません"):
        apply_plan(cfg, _plan(), api, approved="今泉", registry=reg, now=NOW)
    assert not any(c[0] == "PATCH" for c in api.calls)
    assert not [p for p in cfg.runs_dir.iterdir() if p.is_dir()]


def test_web_apply_basis_hash_needs_sql_refused(home, monkeypatch, capsys, tmp_path):
    from rk import cli
    _no_subprocess(monkeypatch)
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_RUNS_DIR", str(tmp_path / "runs"))
    plan = {"kind": "noop", "title": "試験", "target": {"date": "2026-12-16"}, "summary": ["0"],
            "ops": [{"op": "noop", "label": "何もしない"}], "checks": [], "warnings": [],
            "source": {"basis_hash": "abc"}}
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["backup", "--label", "x"]) == 0
    assert cli.main(["apply", str(f), "--approved", "今泉"]) == 1
    assert "SQL を使えません" in capsys.readouterr().err
