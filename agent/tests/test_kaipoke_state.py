"""カイポケの確認画面で止まったときの返り（rk.kaipoke_state）の試験。本番にもカイポケにも触らない。"""

import contextlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import rk.config  # noqa: E402
import rk.session  # noqa: E402
import rk.transport  # noqa: E402
from rk import RkError  # noqa: E402
from rk.kaipoke_state import EXIT_CODE, HumanCheckNeeded, read_state  # noqa: E402
from rk.opsbase import ApiError  # noqa: E402
from rk.ops import kaipoke, kaipoke_import  # noqa: E402
from rk.ops.kaipoke import JST, KaipokeSend, split_rows  # noqa: E402
from rk.ops.kaipoke_import import KaipokeImport  # noqa: E402

STOP = "カイポケの確認画面が出たため、連携を止めています。カイポケの確認が済むまで、読み込みと送信はできません"
OLD, NEW = "sheet-old", "sheet-new"
NOON = datetime(2026, 10, 19, 10, 30, tzinfo=JST)


def live(blocked=False, enabled=True, lost=False, **kw):
    return {"reachable": True, "humanCheck": {"blocked": blocked, "lost": lost, "since": None},
            "humanAssist": {"enabled": enabled, "active": False}, "sessionHold": {"held": not blocked}, **kw}


def item(i, action="add", name="試験 花子", day="20", staff="鈴木", start="09:30"):
    side = {"user_name": name, "date": day, "start_time": start, "staff1": staff}
    return {"id": f"it{i}", "action": action, "include": True, "before": side if action != "add" else {},
            "after": side if action != "delete" else {}}


class Api:
    """live は順に返し、最後の値を続ける。"""

    def __init__(self, *lives, sheets=None, job=None, post=None):
        self.lives, self.sheets, self.job, self.post = list(lives), sheets or {}, job, post
        self.calls = []

    def get(self, path, params=None):
        self.calls.append(("GET", path))
        if path == "/integrations/live":
            got = self.lives.pop(0) if len(self.lives) > 1 else self.lives[0]
            if isinstance(got, Exception):
                raise got
            return got
        if path.startswith("/integrations/correction-sheets/"):
            sheet = path.split("/")[3]
            if sheet not in self.sheets:
                raise ApiError(404, {"detail": "Sheet not found"})
            return {"items": self.sheets[sheet], "total": len(self.sheets[sheet])}
        if path.startswith("/integrations/kaipoke/jobs/"):
            return self.job
        raise AssertionError(path)

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if isinstance(self.post, Exception):
            raise self.post
        return {"jobId": "job-1", "sheetId": NEW, "status": "running"}

    @property
    def robot(self):
        return [c for c in self.calls if c[0] == "POST"]


def op(**kw):
    return {"op": "kaipoke-send", "sheet_id": OLD, "month": "2026-10", "week_start": "2026-10-19",
            "week_end": "2026-10-25", "expected_item_count": 2, "diff_reviewed_at": NOON.isoformat(), **kw}


@pytest.fixture
def impl():
    x = KaipokeSend()
    x.clock = lambda: NOON
    return x


def run(monkeypatch, capsys, api, argv, mode="vps", module=kaipoke):
    cfg = type("Cfg", (), {"mode": mode})()
    monkeypatch.setattr(rk.config, "load_config", lambda: cfg)
    monkeypatch.setattr(rk.session, "open_api", lambda _cfg: contextlib.nullcontext(api))
    code = module.main(argv)
    return code, json.loads(capsys.readouterr().out)


def test_stopped_before_start_does_not_run_robot(impl):
    api = Api(live(blocked=True), sheets={OLD: [item(1), item(2)]})
    with pytest.raises(HumanCheckNeeded) as e:
        impl.execute(api, op())
    assert e.value.info["code"] == "human_check_needed" and e.value.info["work"] == "send"
    assert e.value.info["can_assist"] is True and not api.robot


def test_503_after_start_is_the_same_shape_and_not_retried(impl):
    api = Api(live(), live(blocked=True, enabled=False), sheets={OLD: [item(1), item(2)]},
              post=ApiError(503, {"detail": STOP}))
    with pytest.raises(HumanCheckNeeded) as e:
        impl.execute(api, op())
    assert "保存した CSV から取り込めます" in str(e.value) and len(api.robot) == 1


@pytest.mark.parametrize("err", [ApiError(503, {"detail": "混み合っています"}), ApiError(409, {"detail": "kaipoke busy"})])
def test_other_errors_stay_as_they_are(impl, err):
    with pytest.raises(ApiError) as e:
        impl.execute(Api(live(), sheets={OLD: [item(1), item(2)]}, post=err), op())
    assert e.value is err


@pytest.mark.parametrize("old", [{"reachable": True}, {"path": "x"}, None, ApiError(404, {})])
def test_old_backend_without_the_fields_is_not_stopped(old):
    assert read_state(Api(old))["blocked"] is False


def test_apply_result_carries_the_shape_and_counts_nothing_written(tmp_path, monkeypatch, impl):
    from rk import applyrun
    from rk.config import Config
    from rk.opsbase import Registry
    reg = Registry()
    reg._ops["kaipoke-send"] = impl
    monkeypatch.setattr(applyrun, "require_approval_and_backup", lambda *a, **k: {"path": "/b"})
    monkeypatch.setattr(applyrun, "record_apply", lambda *a, **k: None)
    plan = {"kind": "kaipoke-send", "title": "送る", "target": {"week_start": "2026-10-19"}, "summary": ["2 件"],
            "ops": [{**op(), "label": "2 件"}], "checks": [], "warnings": []}
    api = Api(live(blocked=True), sheets={OLD: [item(1), item(2)]})
    res = applyrun.apply_plan(Config(mode="vps", runs_dir=tmp_path), plan, api, "PO 10:30", registry=reg)
    assert (res["ok"], res["applied"], res["unknown"]) == (False, 0, 0)
    assert res["human_check"]["code"] == "human_check_needed" and not api.robot


# ---------- 途中まで送れた ----------
def stopped_job(*rows):
    items = [{"status": o, "content": {"kind": "row", "date": "2026-10-20", "start": "09:30", "user_name": n,
                                       "action": "add", "outcome": o, "reason_label": None,
                                       "reason": "user_not_found" if o == "failed" else None,
                                       "ref": {"sheet_item_id": f"it{i}"}}} for i, (n, o) in enumerate(rows, 1)]
    return {"id": "job-1", "status": "failed", "result_summary": {"error_code": "human_check"},
            "params": {"op": "apply", "sheet_id": OLD}, "items": items}


ROWS = (("甲", "success"), ("乙", "unknown"), ("丙", "unknown"), ("丁", "failed"), ("戊", "excluded"), ("己", "unknown"))


def test_split_keeps_unknown_apart():
    got = split_rows(stopped_job(*ROWS))
    assert {k: [r["利用者"] for r in v] for k, v in got.items()} == {
        "sent": ["甲"], "not_sent": ["丁"], "unknown": ["乙", "丙", "己"]}


def test_split_reads_details_when_there_are_no_items():
    job = {"result_summary": {"result": {"details": [{"user": "甲", "outcome": "skipped", "action": "add",
                                                      "reason": "", "message": "already_applied"},
                                                     {"user": "乙", "outcome": "unknown", "action": "add"}]}}}
    got = split_rows(job)
    assert [r["利用者"] for r in got["sent"]] == ["甲"] and [r["利用者"] for r in got["unknown"]] == ["乙"]


def test_recheck_settles_unknown_rows_by_reading_kaipoke(impl):
    names = [n for n, _ in ROWS]
    old = [item(i, name=n) for i, n in enumerate(names, 1)]
    # 読み直すと: 乙は消えた（送れていた）・丙と丁はまだある・己は別の形の違いになった
    fresh = [item(11, name="丙"), item(12, name="丁"), item(13, name="己", action="delete")]
    res = impl.recheck(Api(live(), sheets={OLD: old, NEW: fresh}, job=stopped_job(*ROWS)), op(), "job-1")
    assert {k: [r["利用者"] for r in v] for k, v in res["rows"].items()} == {
        "sent": ["甲", "乙"], "not_sent": ["丙", "丁"], "check": ["己"]}
    assert res["same"] is False and res["sheet_id"] == NEW


def test_recheck_same_changed_and_missing_sheet(impl):
    old = [item(1, name="甲"), item(2, name="乙")]
    api = Api(live(), sheets={OLD: old, NEW: [item(8, name="乙"), item(9, name="甲"), item(10, name="新")]})
    res = impl.recheck(api, op())
    assert res["same"] is True and res["new"] == 1 and res["changed"] == []  # 了承に無い違いは数だけ（送らない）
    api.sheets[NEW] = [item(8, name="甲"), item(9, name="乙", start="10:00")]
    res = impl.recheck(api, op())
    assert res["same"] is False and [r["利用者"] for r in res["changed"]] == ["乙"]
    del api.sheets[OLD]
    assert impl.recheck(api, op())["same"] is False


def test_import_recheck_and_needs(monkeypatch):
    imp = KaipokeImport()
    imp.clock = lambda: NOON
    preview = {"protectedDays": [], "replaceDays": ["2026-10-20"], "sheetId": None, "diffSummary": {},
               "replace": {"wiped": 3, "inserted": 3}, "rakusuke_adjusted_replaced": []}
    done = {"job_id": "p1", "preview": preview}
    approved = kaipoke_import.build_import_op("2026-10-19", done, NOON.isoformat())
    assert imp.needs_kaipoke(approved) and not imp.needs_kaipoke({**approved, "replace_days": []})
    monkeypatch.setattr(kaipoke_import, "run_preview", lambda api, ws: done)
    # 入れ替えの日の時刻と担当は下見の結果に無い = 比べられないので、件数が同じでも続けない
    res = imp.recheck(Api(live()), approved)
    assert res["same"] is False and any("比べられません" in w for w in res["why"]) and len(res["why"]) == 1
    # 案の期待の欄が空でも、比べる項目は省かない
    assert len(imp.recheck(Api(live()), {**approved, "expected": {}})["why"]) == 2
    # 入れ替えの日が無ければ、項目も差分の行も全部比べられる
    same = {"job_id": "p3", "preview": {**preview, "replaceDays": [], "protectedDays": ["2026-10-20"], "sheetId": OLD}}
    monkeypatch.setattr(kaipoke_import, "run_preview", lambda api, ws: same)
    only_diff = kaipoke_import.build_import_op("2026-10-19", same, NOON.isoformat())
    assert imp.recheck(Api(live(), sheets={OLD: [item(1)]}), only_diff)["same"] is True
    changed = {"job_id": "p2", "preview": {**preview, "replace": {"wiped": 3, "inserted": 4}}}
    monkeypatch.setattr(kaipoke_import, "run_preview", lambda api, ws: changed)
    res = imp.recheck(Api(live()), approved)
    assert res["same"] is False and res["new_op"]["preview_job_id"] == "p2"


# ---------- コマンド ----------
def test_commands_stop_before_robot(monkeypatch, capsys):
    api = Api(live(blocked=True, lost=True))
    code, out = run(monkeypatch, capsys, api, ["diff", "--month", "2026-10", "--week-start", "2026-10-19",
                                               "--approved", "PO 10:30"])
    assert code == EXIT_CODE and out["code"] == "human_check_needed" and out["lost"] is True
    code, out = run(monkeypatch, capsys, api, ["preview", "--week-start", "2026-10-19", "--approved", "PO 10:30"],
                    module=kaipoke_import)
    assert code == EXIT_CODE and out["work"] == "import"
    code, out = run(monkeypatch, capsys, api, ["state", "--for", "send"])
    assert code == EXIT_CODE and out["work"] == "send"
    assert not api.robot
    code, out = run(monkeypatch, capsys, Api(live()), ["state"])
    assert code == 0 and out["connected"] is True


def test_job_command_shows_rows_and_never_resends(monkeypatch, capsys):
    api = Api(live(blocked=True), job=stopped_job(*ROWS))
    code, out = run(monkeypatch, capsys, api, ["job", "--id", "job-1"])
    assert code == EXIT_CODE and out["job_id"] == "job-1"
    assert [len(out[k]) for k in ("sent", "not_sent", "unknown")] == [1, 1, 3] and not api.robot
    code, out = run(monkeypatch, capsys, Api(live(), job=stopped_job(*ROWS)), ["job", "--id", "job-1"])
    assert code == 0 and len(out["stopped"]["unknown"]) == 3


def test_relay_mode_reports_once_and_reads_are_refused_by_the_gate_first(monkeypatch, capsys):
    sent = []

    class Client:
        def request(self, method, path, body=None, params=None):
            sent.append((path, body))
            return {"card": True}

    monkeypatch.setattr(rk.transport, "relay_client", lambda cfg: Client())
    api = Api(live(blocked=True), job=stopped_job(*ROWS))
    code, out = run(monkeypatch, capsys, api, ["job", "--id", "job-1"], mode="relay")
    assert code == EXIT_CODE and out["card"] is True
    assert sent == [("/rk/kaipoke-wait", {"work": "send", "job_id": "job-1"})]
    # 差分は会話の中では関所が断る → 人に確認を通してもらう前に断る（カードを出さない）
    gate = Api(live(blocked=True), post=RkError("この画面からはできません"))
    with pytest.raises(RkError, match="この画面から"):
        run(monkeypatch, capsys, gate, ["diff", "--month", "2026-10", "--week-start", "2026-10-19",
                                        "--approved", "x"], mode="relay")
    assert len(sent) == 1


def test_relay_answer_becomes_the_same_shape():
    class Conn:
        def request(self, *a, **k):
            pass

        def getresponse(self):
            raw = json.dumps({"rk_error": "止まっています", "human_check": {"code": "human_check_needed", "card": True}})
            return type("R", (), {"status": 503, "read": lambda s: raw.encode(), "getheader": lambda s, k: None})()

        def close(self):
            pass

    with pytest.raises(HumanCheckNeeded) as e:
        rk.transport.RelayClient("http://x", "t", conn_factory=Conn).request("POST", "/rk/apply", {})
    assert e.value.info["card"] is True


def test_human_check_paths_are_still_refused():
    for path in ("/integrations/human-check/assist/start", "/integrations/human%2Dcheck/clear"):
        with pytest.raises(RkError, match="自分で通します"):
            rk.transport.normalize_path(path)


# ---------- レビューの指摘（12-26） ----------
REPORT_ITEMS = Path(__file__).resolve().parents[2] / "backend/app/services/kaipoke/sync_report_items.py"
#: 書いたかもしれない・一部を書いた理由。カイポケを読み直すまで、送れたとも送れていないとも言わない
UNSURE = {"delete_not_accepted", "delete_not_verified", "register_failed", "add_failed_nothing_deleted",
          "old_row_remains_duplicate", "add_failed_rolled_back", "rolled_back_without_staff", "grade_change_rollback",
          "add_failed_row_lost", "add_may_have_registered", "add_failed_old_row_intact", "unknown", "no_rpa_result",
          # 例外の後の 2 回目に付きうる（1 回目で書けていることがある）
          "entry_not_found", "ambiguous_entry", "delete_button_not_found", "staff_select_not_shown", "staff_not_found",
          "job_division_unset", "job_division_mismatch"}
#: イベントの送信だけの理由（訪問の行には出ない）
EVENTS_ONLY = {"already_gone", "shared_detail", "event_expect_mismatch", "delete_not_enabled", "event_delete_guard",
               "no_delete_result"}


def _row(outcome, reason=None):
    job = stopped_job(("甲", outcome))
    job["items"][0]["content"]["reason"] = reason
    return next(k for k, v in split_rows(job).items() if v)


@pytest.mark.parametrize("outcome,reason,want", [
    ("success", None, "sent"), ("skipped", "already_applied", "sent"), ("skipped", "user_not_found", "not_sent"),
    ("skipped", "user_not_confirmed_on_retry", "unknown"), ("skipped", None, "unknown"), ("skipped", "new_code", "unknown"),
    ("failed", "human_check", "not_sent"), ("failed", "not_attempted_page_broken", "not_sent"),
    ("failed", "not_attempted_after_unknown", "not_sent"), ("failed", "ambiguous_entry", "unknown"),
    ("failed", "entry_not_found", "unknown"), ("failed", "staff_not_found", "unknown"),
    ("failed", "job_division_unset", "unknown"), ("failed", "delete_button_not_found", "unknown"),
    ("failed", "register_failed", "unknown"), ("failed", "old_row_remains_duplicate", "unknown"),
    ("failed", "old_row_remains_ambiguous", "unknown"), ("failed", "recovery_failed", "unknown"),
    ("failed", "delete_error", "unknown"), ("failed", None, "unknown"),
    ("failed", "login_lost", "not_sent"), ("failed", "login_held", "not_sent"), ("unknown", "login_lost", "unknown"),
    ("unknown", "user_not_found", "unknown"), ("pending", None, "unknown")])
def test_rows_are_told_as_they_are(outcome, reason, want):
    assert _row(outcome, reason) == want


def test_every_reason_code_of_the_report_is_sorted():
    import ast
    tree = ast.parse(REPORT_ITEMS.read_text(encoding="utf-8"))
    labels = next(n.value for n in tree.body if isinstance(n, ast.AnnAssign) and n.target.id == "REASON_LABELS")
    codes = {k.value for k in labels.keys}
    assert len(codes) > 30
    assert codes - UNSURE - EVENTS_ONLY - {"already_applied"} <= kaipoke.NOT_SENT_REASONS
    assert not kaipoke.NOT_SENT_REASONS & (UNSURE | {"already_applied"})


def test_conflict_is_returned_as_it_is(impl):
    """409（ほかの作業中など）は、文に「確認画面」が入っていても停止と取り違えない。"""
    err = ApiError(409, {"detail": STOP})
    with pytest.raises(ApiError) as e:
        impl.execute(Api(live(), sheets={OLD: [item(1), item(2)]}, post=err), op())
    assert e.value is err


@pytest.mark.parametrize("now,same", [(1, False), (2, True), (3, False)])
def test_recheck_counts_identical_rows(impl, now, same):
    old = [item(1), item(2)]  # 同じ中身の行が 2 つ
    fresh = [item(10 + i) for i in range(now)]
    res = impl.recheck(Api(live(), sheets={OLD: old, NEW: fresh}), op())
    assert res["same"] is same


def _moved(to_day):
    it = item(1, action="date_change", name="甲", day="20")
    return {**it, "after": {**it["after"], "date": to_day}}


@pytest.mark.parametrize("fresh,want", [
    ([], "sent"), ([item(9, action="delete", name="甲", day="20")], "check"),
    ([item(9, action="add", name="甲", day="22")], "check"), ([item(9, action="add", name="甲", day="23")], "sent")])
def test_moved_row_looks_at_both_days(impl, fresh, want):
    res = impl.recheck(Api(live(), sheets={OLD: [_moved("22")], NEW: fresh}, job=stopped_job(("甲", "unknown"))),
                       op(), "job-1")
    assert [k for k, v in res["rows"].items() if v] == [want]


def test_move_out_of_the_week_is_left_to_a_person(impl):
    res = impl.recheck(Api(live(), sheets={OLD: [_moved("28")], NEW: []}, job=stopped_job(("甲", "unknown"))), op(), "job-1")
    assert res["rows"]["check"]  # 読んだのはこの週だけなので、新しい日を確かめられない


def test_two_sends_of_one_week_read_kaipoke_once(monkeypatch, impl):
    from rk import kaipoke_state
    monkeypatch.setattr(kaipoke_state, "kaipoke_ops", lambda plan: [(impl, o) for o in plan["ops"]])
    api = Api(live(), sheets={OLD: [item(1)], "other": [item(2, name="乙")], NEW: [item(9)]},
              job=stopped_job(("甲", "unknown")))
    plan = {"ops": [op(), op(sheet_id="other", month="2026-11")]}
    res = kaipoke_state.recheck_plan(api, plan, "job-1")
    assert len(api.robot) == 1 and res["same"] is False
    assert "rows" in res["ops"][0] and "rows" not in res["ops"][1]  # 止まった送信の行は、その差分シートとだけ比べる


@pytest.mark.parametrize("now,want", [(0, "sent"), (1, "check"), (2, "not_sent"), (3, "check")])
def test_identical_rows_are_settled_by_count(impl, now, want):
    old = [item(1, name="甲"), item(2, name="甲")]  # 同じ中身の行が 2 つ。1 つだけ送れたかもしれない
    fresh = [item(10 + i, name="甲") for i in range(now)]
    res = impl.recheck(Api(live(), sheets={OLD: old, NEW: fresh}, job=stopped_job(("甲", "unknown"), ("甲", "unknown"))),
                       op(), "job-1")
    assert {k: len(v) for k, v in res["rows"].items() if v} == {want: 2}
