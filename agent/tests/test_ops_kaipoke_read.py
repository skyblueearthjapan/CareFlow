"""rk/ops/kaipoke_read.py の試験（偽の Api だけ・本番にもカイポケにも触らない）。"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rk import RkError  # noqa: E402
from rk.kaipoke_state import kaipoke_ops  # noqa: E402
from rk.ops import kaipoke_read  # noqa: E402
from rk.ops.kaipoke_read import KaipokeRead, OneReadApi, build_read_plan, main, read_op  # noqa: E402
from rk.plan import check_plan  # noqa: E402

WEEK = "2026-10-19"


@pytest.mark.parametrize("read", ["diff", "import-preview"])
def test_plan_is_valid_and_says_it_only_reads(read):
    p = build_read_plan(read, WEEK)
    assert check_plan(p) == [] and read_op(p) == p["ops"][0] and len(kaipoke_ops(p)) == 1
    assert p["summary"][0] == "カイポケを読んで確かめます（10/19〜10/25 の週）。らく助の予定も、カイポケの予定も変わりません。"


@pytest.mark.parametrize("change", [
    {"week_start": "2026-10-20"}, {"week_end": "2026-10-26"}, {"month": "2026-11"}, {"read": "export"},
    {"read": "import-preview", "job_id": "j"}, {"sheet_id": "s"}])
def test_validate_fixes_kind_week_and_month(change):
    assert KaipokeRead().validate({**build_read_plan("diff", WEEK)["ops"][0], **change})


def test_read_op_ignores_other_plans_and_refuses_mixed_ones():
    p = build_read_plan("diff", WEEK)
    assert read_op({"kind": "week", "ops": [{"op": "visit-move"}]}) is None
    for bad in ({**p, "ops": p["ops"] * 2}, {**p, "ops": []}, {**p, "kind": "week"}, {**p, "title": "別の題"},
                {**p, "ops": [{**p["ops"][0], "label": "別の文"}]}):
        with pytest.raises(RkError, match="作ったまま"):
            read_op(bad)


def test_one_read_api_lets_only_the_approved_call_through_once():
    calls = []
    api = SimpleNamespace(get=lambda path, params=None: path, call=lambda *a: calls.append(a) or {})
    op = build_read_plan("diff", WEEK)["ops"][0]
    ok = KaipokeRead().request(op)
    one = OneReadApi(api, op)
    assert one.get("/integrations/live") == "/integrations/live"
    for bad in (("POST", "/integrations/apply", {}), ("PATCH", "/visits/v1", {}), ("DELETE", ok[1], ok[2]),
                ("POST", ok[1], {**ok[2], "month": "2026-11"}),
                ("POST", "/integrations/smart-inbound-apply", {"weekStart": WEEK})):
        with pytest.raises(RkError, match="何もできません"):
            one.call(*bad)
    one.call(*ok)
    with pytest.raises(RkError):
        one.call(*ok)
    assert calls == [ok]


def test_it_never_runs_in_the_writing_path():
    with pytest.raises(RkError):
        KaipokeRead().execute(None, {})


def test_command_writes_the_plan_only_in_the_conversation(tmp_path, monkeypatch, capsys):
    out = tmp_path / "plan.json"
    argv = ["diff", "--week-start", WEEK, "--out", str(out)]
    monkeypatch.setattr("rk.config.load_config", lambda: SimpleNamespace(mode="web"))
    with pytest.raises(SystemExit, match="会話の中だけ"):
        main(argv)
    assert not out.exists()
    monkeypatch.setattr("rk.config.load_config", lambda: SimpleNamespace(mode="relay"))
    assert main(argv) == 0 and "rk plan submit" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8")) == kaipoke_read.build_read_plan("diff", WEEK)


def test_week_across_two_months_is_read_once_and_split_for_sending():
    p = build_read_plan("diff", "2026-09-28")
    assert len(p["ops"]) == 1 and check_plan(p) == []
    rows = [{"id": i, "action": "add", "include": inc, "before": {}, "after": {"user_name": "試験", "date": d, "staff1": "鈴木"}}
            for i, d, inc in (("a", "29", True), ("b", "1", True), ("c", "2", False),
                              ("d", "", True), ("e", "15", True), ("f", "", False))]
    calls = []

    def get(path, params=None):
        return {"items": rows, "total": len(rows)}

    def call(*a):
        calls.append(a)
        return {"sheetId": "sh"}
    res = kaipoke_read.run_read(SimpleNamespace(get=get, call=call), p["ops"][0])
    assert len(calls) == 1 and res["send_by_month"] == {"2026-09": ["a"], "2026-10": ["b"], "other": 2}
