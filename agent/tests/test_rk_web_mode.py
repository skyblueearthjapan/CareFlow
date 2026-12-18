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
    monkeypatch.setenv("RK_BASE_URL", "https://carelink.kaipoke-api.net/api/v1/")
    assert load_config().base_url == DEFAULT_BASE_URL


@pytest.mark.parametrize("other", [
    "https://example.test/api/v1",
    "https://carelink.kaipoke-api.net.attacker.example/api/v1",
    "https://evil-carelink.kaipoke-api.net/api/v1",
    "https://xcarelink.kaipoke-api.net/api/v1",
    "https://kaipoke-api.net/api/v1",
    "https://carelink.kaipoke-api.network/api/v1",
])
def test_config_web_refuses_other_hosts(home, monkeypatch, other):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_BASE_URL", other)
    with pytest.raises(RkError, match="許可されていません"):
        load_config()


def _hosts_file(home, data):
    d = home / ".rakusuke"
    d.mkdir(exist_ok=True)
    (d / "web-hosts.json").write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_config_web_hosts_file_adds_host_env_alone_cannot(home, monkeypatch):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_BASE_URL", "https://stg.example.test/api/v1")
    with pytest.raises(RkError, match="web-hosts.json"):
        load_config()  # 環境変数だけでは足せない
    _hosts_file(home, {"hosts": ["STG.example.test"]})
    assert load_config().base_url == "https://stg.example.test/api/v1"
    # 書いたホストに似た名前は通らない
    monkeypatch.setenv("RK_BASE_URL", "https://stg.example.test.attacker.example/api/v1")
    with pytest.raises(RkError, match="許可されていません"):
        load_config()


@pytest.mark.parametrize("bad", ['{"hosts": ["https://x.example/api"]}', '{"hosts": "x.example"}',
                                 "not json", '{"hosts": ["x.exa mple"]}', '{"hosts": ["127.0.0.1"]}'])
def test_config_web_hosts_file_bad(home, monkeypatch, bad):
    monkeypatch.setenv("RK_MODE", "web")
    _hosts_file(home, bad)
    with pytest.raises(RkError, match="web-hosts.json"):
        load_config()


def test_config_web_staging_needs_explicit_url(home, monkeypatch):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_ENV", "staging")
    with pytest.raises(RkError, match="RK_BASE_URL"):
        load_config()
    monkeypatch.setenv("RK_BASE_URL", "https://stg.example.test/api/v1")
    with pytest.raises(RkError, match="許可されていません"):
        load_config()
    _hosts_file(home, ["stg.example.test"])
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
    made, heads = [], []

    class FakeHttp:
        def __init__(self, base_url, *a, **k):
            made.append(base_url)
            heads.append(k.get("headers") or {})

    def no_tunnel(cfg):
        raise AssertionError("web で SSH のトンネルを張った")

    monkeypatch.setattr(session, "Http", FakeHttp)
    with session.open_api(_web(tmp_path), tunnel_factory=no_tunnel) as api:
        assert isinstance(api, session.RkApi)
    assert made == [DEFAULT_BASE_URL]
    # 入口の Cloudflare は Python-urllib の名乗りを断る（1010）ので、rk の名乗りを付ける
    assert heads[0].get("User-Agent", "").startswith("rakusuke-rk/")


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
    (wk,) = before["weeks"]
    assert wk["week_start"] == "2026-12-14" and wk["week_end"] == "2026-12-20"
    assert wk["visits"][0]["staff"] == "S1"  # 書く前の状態
    # この操作は日が分からない → 案の週を読み、分からなかったことを残す
    assert before["unknown_day_ops"][0]["label"] == "v1 → S9" and "日の分からない操作" in before["warnings"][0]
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


# ---------- 管理者だけ・控えの範囲・undo の言葉 ----------
def test_web_apply_refused_for_non_admin(tmp_path, reg):
    cfg = _web(tmp_path)

    class Staff(FakeApi):
        def get(self, path, params=None):
            if path == "/auth/me":
                return {"id": "u2", "username": "nurse", "role": "staff"}
            return super().get(path, params)
    api = Staff()
    _write_log(cfg, MARK)
    with pytest.raises(RkError, match="管理者"):
        apply_plan(cfg, _plan(), api, approved="今泉", registry=reg, now=NOW)
    assert api.calls == []  # 週も読まず、書きもしない
    assert not [p for p in cfg.runs_dir.iterdir() if p.is_dir()]


class RangeApi(FakeApi):
    """/visits を week_start〜week_end で絞って返す（日ごとに 1 件）。"""

    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def get(self, path, params=None):
        if path == "/visits":
            self.calls.append(("GET", path, params))
            got = [r for r in self.rows if params["week_start"] <= r["date"] <= params["week_end"]]
            return got[params["offset"]:params["offset"] + params["limit"]]
        return super().get(path, params)


def test_web_before_reads_every_week_the_ops_touch(tmp_path, reg, capsys):
    from rk.applyrun import read_week_before
    rows = [{"id": "a", "date": "2026-12-16"}, {"id": "b", "date": "2026-12-23"}, {"id": "c", "date": "2026-12-30"},
            {"id": "z", "date": "2027-01-06"}]
    api = RangeApi(rows)
    plan = {"kind": "x", "title": "t", "target": {"iso_year": 2026, "iso_week": 51},
            "ops": [{"op": "o", "date": "2026-12-16", "label": "一つ目"},
                    {"op": "o", "date_from": "2026-12-22", "date_to": "2026-12-23", "label": "二つ目"},
                    {"op": "o", "iso_year": 2026, "iso_week": 53, "weekday": 2, "label": "三つ目"}]}
    before = read_week_before(plan, api)
    assert [w["week_start"] for w in before["weeks"]] == ["2026-12-14", "2026-12-21", "2026-12-28"]
    assert [[v["id"] for v in w["visits"]] for w in before["weeks"]] == [["a"], ["b"], ["c"]]
    assert before["days"] == ["2026-12-16", "2026-12-22", "2026-12-23", "2026-12-30"]
    assert before["warnings"] == [] and before["unknown_day_ops"] == [] and before["count"] == 3


def test_web_before_warns_when_days_unknown(tmp_path):
    from rk.applyrun import read_week_before
    api = RangeApi([])
    warned = []
    plan = {"kind": "x", "title": "t", "target": {},
            "ops": [{"op": "patient-status", "patient_id": "p1", "label": "入院にする"}]}
    before = read_week_before(plan, api, warn=warned.append)
    assert before["weeks"] == [] and before["unknown_day_ops"][0]["label"] == "入院にする"
    assert warned == before["warnings"] and "案の週も分からない" in warned[0]
    assert not any(c[1] == "/visits" for c in api.calls)


def test_web_apply_prints_unknown_day_warning(tmp_path, reg, capsys):
    cfg = _web(tmp_path)
    _write_log(cfg, MARK)
    apply_plan(cfg, _plan(), FakeApi(), approved="今泉", registry=reg, now=NOW)
    assert "注意: 日の分からない操作が 1 件あります" in capsys.readouterr().err


def test_web_before_dedupes_and_rereads_per_day_when_paged(monkeypatch):
    from rk import applyrun
    monkeypatch.setattr(applyrun, "WEEK_PAGE", 2)

    class Shaky(RangeApi):
        """週をまとめて読むと、ページをまたいで同じ行が重なり 1 件が抜ける（並びの揺れ）。"""

        def get(self, path, params=None):
            if path == "/visits" and params["week_start"] != params["week_end"]:
                self.calls.append(("GET", path, params))
                pages = [[self.rows[0], self.rows[1]], [self.rows[1], self.rows[2]], [self.rows[3]]]
                k = params["offset"] // params["limit"]
                return pages[k] if k < len(pages) else []
            return super().get(path, params)
    rows = [{"id": "a", "date": "2026-12-14"}, {"id": "b", "date": "2026-12-14"},
            {"id": "c", "date": "2026-12-15"}, {"id": "d", "date": "2026-12-15"}, {"id": "e", "date": "2026-12-16"}]
    api = Shaky(rows)
    plan = {"kind": "x", "title": "t", "target": {}, "ops": [{"op": "o", "date": "2026-12-15", "label": "x"}]}
    before = applyrun.read_week_before(plan, api)
    (wk,) = before["weeks"]
    assert sorted(v["id"] for v in wk["visits"]) == ["a", "b", "c", "d", "e"]  # 日ごとに読み直した
    assert wk["count"] == 5 and any("日ごとに読んだ件数（5）" in n for n in wk["notes"])
    assert any("2026-12-14 の週" in w for w in before["warnings"])


def test_web_undo_json_wording_for_irreversible(tmp_path):
    cfg = _web(tmp_path)

    class OneWay(SetStaff):
        name = "t-one-way"

        def inverse(self, op, before):
            return None
    r = Registry()
    r.add(OneWay)
    _write_log(cfg, MARK)
    plan = _plan()
    plan["ops"][0]["op"] = "t-one-way"
    res = apply_plan(cfg, plan, FakeApi(), approved="今泉", registry=r, now=NOW)
    undo = json.loads((Path(res["run_dir"]) / "undo.json").read_text(encoding="utf-8"))
    assert undo["warnings"] == ["戻せない操作が 1 件あります（この PC からはサーバーの控えを取れないため、"
                                "戻すのは画面の取り消しになります）"]
    assert "None" not in json.dumps(undo, ensure_ascii=False)


def test_web_basis_refusal_points_to_widget(home, monkeypatch, capsys, tmp_path):
    from rk import cli
    _no_subprocess(monkeypatch)
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_RUNS_DIR", str(tmp_path / "runs"))
    plan = {"kind": "noop", "title": "試験", "target": {"date": "2026-12-16"}, "summary": ["0"],
            "ops": [{"op": "noop", "label": "何もしない"}], "checks": [], "warnings": [],
            "source": {"basis_hash": "abc"}}
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    cli.main(["backup", "--label", "x"])
    assert cli.main(["apply", str(f), "--approved", "今泉"]) == 1
    err = capsys.readouterr().err
    assert "SQL が使える所（らく助の画面の右下のエージェント）で案を作り直すか" in err
    assert "この PC で案を作り直す" not in err


# ---------- トークンの入口 ----------
def _jwt(exp):
    import base64
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"x.{body}.y"


class TokHttp:
    def __init__(self, acc):
        self.acc = acc
        self.calls = []

    def request(self, method, path, body=None, params=None, token=None):
        self.calls.append(path)
        return {"access_token": self.acc, "refresh_token": _jwt(2_000_000)}


def test_token_bound_to_origin(home, monkeypatch):
    from rk.auth import TokenManager
    monkeypatch.setenv("RK_IDENTIFIER", "a")
    monkeypatch.setenv("RK_PASSWORD", "b")
    now = 1_000_000.0
    pc = load_config()
    # origin の無い古い token.json（pc で取ったもの）は pc・vps ではそのまま使える
    pc.home.mkdir(parents=True, exist_ok=True)
    old = _jwt(now + 3000)
    pc.token_path.write_text(json.dumps({"access_token": old, "access_expires_at": now + 3000,
                                         "refresh_token": _jwt(now + 9e5), "refresh_expires_at": now + 9e5}))
    assert TokenManager(pc, TokHttp("new"), now=lambda: now).access_token() == old
    monkeypatch.setenv("RK_MODE", "vps")
    assert TokenManager(load_config(), TokHttp("new"), now=lambda: now).access_token() == old
    # web は origin の無いトークンを使わない（refresh も送らず、ログインし直す）
    monkeypatch.setenv("RK_MODE", "web")
    web = load_config()
    acc = _jwt(now + 3600)
    http = TokHttp(acc)
    tm = TokenManager(web, http, now=lambda: now)
    assert tm.access_token() == acc and http.calls == ["/auth/login"]
    assert json.loads(web.token_path.read_text())["origin"] == f"web:{DEFAULT_BASE_URL}"
    assert TokenManager(web, TokHttp("x"), now=lambda: now).access_token() == acc  # 同じ入口では使い回す
    # 入口が変わったら（許可した試験の入口へ）、前の入口のトークンは使わない
    _hosts_file(home, {"hosts": ["stg.example.test"]})
    monkeypatch.setenv("RK_BASE_URL", "https://stg.example.test/api/v1")
    other = load_config()
    h2 = TokHttp(_jwt(now + 1800))
    assert TokenManager(other, h2, now=lambda: now).access_token() == _jwt(now + 1800)
    assert h2.calls == ["/auth/login"]
    # web で取ったトークンは pc では使わない
    monkeypatch.delenv("RK_MODE")
    monkeypatch.delenv("RK_BASE_URL")
    h3 = TokHttp(_jwt(now + 1200))
    assert TokenManager(load_config(), h3, now=lambda: now).access_token() == _jwt(now + 1200)
    assert h3.calls == ["/auth/login"]


# ---------- 転送（30x）で Authorization を外へ出さない ----------
def _server(handler_factory):
    import http.server
    import threading
    srv = http.server.HTTPServer(("127.0.0.1", 0), handler_factory)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _recorder(log):
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path, self.headers.get("Authorization")))
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    return H


def _redirector(log, location_of):
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path, self.headers.get("Authorization")))
            self.send_response(302)
            self.send_header("Location", location_of(self))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass
    return H


@pytest.mark.parametrize("follow", [True, False])
def test_http_never_sends_authorization_to_other_origin(follow):
    from rk.transport import Http
    got_elsewhere: list = []
    first: list = []
    other = _server(_recorder(got_elsewhere))
    src = _server(_redirector(first, lambda h: f"http://127.0.0.1:{other.server_port}/api/v1/me"))
    try:
        http = Http(f"http://127.0.0.1:{src.server_port}/api/v1", timeout=5, follow_redirects=follow)
        with pytest.raises(RkError, match="転送"):
            http.request("GET", "/auth/me", token="tok-secret")
    finally:
        src.shutdown()
        other.shutdown()
    assert first == [("/api/v1/auth/me", "Bearer tok-secret")]
    assert got_elsewhere == []  # 転送先へは 1 度も行かない（Authorization も送らない）


def test_http_web_does_not_follow_same_origin_redirect_but_pc_does():
    from rk.transport import Http
    log: list = []
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path, self.headers.get("Authorization")))
            if self.path.endswith("/old"):
                self.send_response(307)
                self.send_header("Location", "/api/v1/new")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b'{"ok": 1}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = _server(H)
    try:
        base = f"http://127.0.0.1:{srv.server_port}/api/v1"
        with pytest.raises(RkError, match="転送"):
            Http(base, timeout=5, follow_redirects=False).request("GET", "/old", token="t")
        assert log == [("/api/v1/old", "Bearer t")]
        log.clear()
        assert Http(base, timeout=5).request("GET", "/old", token="t") == {"ok": 1}  # pc・vps は同じ入口へは今までどおり
        assert [p for p, _ in log] == ["/api/v1/old", "/api/v1/new"]
    finally:
        srv.shutdown()


def test_open_api_web_disables_redirects(tmp_path, monkeypatch):
    from rk import session
    made = []

    class FakeHttp:
        def __init__(self, base_url, *a, **k):
            made.append((base_url, k.get("follow_redirects", True)))
    monkeypatch.setattr(session, "Http", FakeHttp)
    with session.open_api(_web(tmp_path)):
        pass
    assert made == [(DEFAULT_BASE_URL, False)]


def test_web_before_treats_bad_date_as_unknown(tmp_path):
    from rk.applyrun import read_week_before
    api = RangeApi([])
    warned = []
    plan = {"kind": "x", "title": "t", "target": {},
            "ops": [{"op": "o", "date": "2026-13-40", "label": "壊れた日"}]}
    before = read_week_before(plan, api, warn=warned.append)
    assert before["unknown_day_ops"][0]["label"] == "壊れた日" and warned


def test_config_web_host_case_is_normalized(home, monkeypatch):
    monkeypatch.setenv("RK_MODE", "web")
    monkeypatch.setenv("RK_BASE_URL", "https://CareLink.Kaipoke-API.net/api/v1")
    assert load_config().base_url == DEFAULT_BASE_URL


def test_http_sends_extra_user_agent(monkeypatch):
    import urllib.request
    from rk.transport import Http
    seen = {}

    class Resp:
        status = 200
        headers = {}

        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    http = Http("https://carelink.kaipoke-api.net/api/v1", follow_redirects=False,
                headers={"User-Agent": "rakusuke-rk/1.0"})

    def fake_open(req, timeout=None):
        seen["ua"] = req.get_header("User-agent")
        return Resp()

    monkeypatch.setattr(http, "_opener", type("O", (), {"open": staticmethod(fake_open)})())
    http.request("GET", "/auth/me", token="t")
    assert seen["ua"] == "rakusuke-rk/1.0"


def test_is_iso_date_rejects_non_str():
    from datetime import date as _d
    from rk.applyrun import _is_iso_date
    assert _is_iso_date("2026-12-18") and not _is_iso_date(20261218) and not _is_iso_date(_d(2026, 12, 18))
