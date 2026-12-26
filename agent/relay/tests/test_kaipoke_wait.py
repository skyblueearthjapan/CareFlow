"""カイポケの確認を会話の中で人に渡す（relay.kaipoke_wait）。偽の backend だけ・カイポケにも本番にも触らない。"""

import json
import time
from contextlib import contextmanager
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from relaykit import T0, Rig, fake_auth
from relay import events as ev
from relay.approvals import Refused
from relay.checkpoint import create_checkpoint_app
from relay.public import create_public_app
from rk.opsbase import ApiError, load_all
from rk.ops.kaipoke_read import build_read_plan
from rk.transport import RELAY_TOKEN_HEADER

H = {"Authorization": "Bearer tok-admin"}
H2 = {"Authorization": "Bearer tok-admin2"}
OLD, NEW, JOB = "sheet-old", "sheet-new", "job-1"
READ_PATHS = {"/integrations/diff-local": "diff-local", "/integrations/smart-inbound-preview/start": "preview"}
PREVIEW = {"protectedDays": [], "replaceDays": ["2026-10-14"], "sheetId": None, "diffSummary": {},
           "replace": {"wiped": 5, "inserted": 6, "skipped": []},
           "rakusuke_adjusted_replaced": [{"visit_id": "v1", "date": "2026-10-14", "start_time": "09:30",
                                           "patient_label": "試験 花子様", "change": "カイポケに無いため消えます"}]}


def item(i, name, start="09:30"):
    return {"id": f"it{i}", "action": "add", "include": True, "before": {},
            "after": {"user_name": name, "date": "14", "start_time": start, "staff1": "鈴木"}}


class Kaipoke:
    """backend のカイポケの口だけの偽物（Rig の偽の backend に重ねる）。"""

    def __init__(self, rig):
        self.blocked = self.lost = self.active = False
        self.enabled = self.reachable = True
        self.stop_on_apply = False
        self.stop_on_read = self.fail_on_read = False
        self.writes: list[tuple] = []  # らく助・カイポケへの GET 以外の呼び出し（本文つき）
        self.sheets = {OLD: [item(1, "甲"), item(2, "乙")], NEW: [item(3, "甲"), item(4, "乙")]}
        self.job = None
        self.robot: list[str] = []
        base = rig.backend.api
        kp = self

        def api(approval=None, approver=None):
            inner = base(approval, approver)

            class _Api:
                def get(self, path, params=None):
                    if path == "/integrations/live":
                        return {"reachable": kp.reachable, "humanCheck": {"blocked": kp.blocked, "lost": kp.lost},
                                "humanAssist": {"enabled": kp.enabled, "active": kp.active}}
                    if path.startswith("/integrations/correction-sheets/"):
                        rows = kp.sheets[path.split("/")[3]]
                        return {"items": rows, "total": len(rows)}
                    if path == f"/integrations/kaipoke/jobs/{JOB}":
                        return kp.job
                    if path == f"/integrations/smart-inbound-preview/status/{JOB}":
                        return {"jobId": JOB, "status": "completed", "completedAt": "2026-10-12T03:00:00Z",
                                "preview": PREVIEW}
                    return inner.get(path, params)

                def call(self, method, path, body=None):
                    kp.writes.append((method, path, body))
                    if path in READ_PATHS and (kp.stop_on_read or kp.fail_on_read):
                        kp.robot.append(READ_PATHS[path])
                        kp.blocked = kp.blocked or kp.stop_on_read
                        raise ApiError(503 if kp.stop_on_read else 502, {"detail": "読めませんでした"})
                    if path == "/integrations/smart-inbound-preview/start":
                        kp.robot.append("preview")
                        return {"jobId": JOB, "status": "running"}
                    if path in ("/integrations/apply", "/integrations/diff-local"):
                        kp.robot.append(path.rsplit("/", 1)[-1])
                        if path.endswith("/apply") and kp.stop_on_apply:
                            kp.blocked = True
                            raise ApiError(503, {"detail": "カイポケの確認画面が出たため、連携を止めています"})
                        return {"jobId": JOB, "sheetId": NEW, "status": "running"}
                    return inner.call(method, path, body)

            return _Api()

        rig.svc.api_factory = api


def send_plan(title="週42 を送る"):
    return {"kind": "kaipoke-send", "title": title, "target": {"week_start": "2026-10-12"}, "summary": ["2 件"],
            "ops": [{"op": "kaipoke-send", "label": "2 件", "sheet_id": OLD, "month": "2026-10",
                     "week_start": "2026-10-12", "week_end": "2026-10-18", "expected_item_count": 2,
                     "diff_reviewed_at": "2026-10-12T12:00:00+09:00"}], "checks": [], "warnings": []}


class Talk:
    def __init__(self, rig, pub, cp):
        self.rig, self.pub, self.cp = rig, pub, cp
        self.kp = Kaipoke(rig)
        self.sid = pub.post("/agent-relay/sessions", json={}, headers=H).json()["id"]
        self.say("来週の予定をカイポケへ送って")
        self.tok = {RELAY_TOKEN_HEADER: rig.svc.issue_rk_token(self.sid)}  # 偽の CLI が終わっても使える合言葉

    def say(self, text):
        r = self.pub.post(f"/agent-relay/sessions/{self.sid}/messages", json={"text": text}, headers=H)
        assert r.status_code == 200, r.text

    def approve(self, p):
        r = self.cp.post("/rk/plans", json={"plan": p}, headers=self.tok)
        assert r.status_code == 200, r.text
        v = r.json()["version"]
        r = self.pub.post(f"/agent-relay/sessions/{self.sid}/plans/{v}/approve", json={}, headers=H)
        assert r.status_code == 200, r.text
        return self.rig.sent_code(self.sid, kind="読んで" if p["kind"] == "kaipoke-read" else "反映")

    def apply(self, p, code):
        return self.cp.post("/rk/apply", json={"plan": p, "approval": code}, headers=self.tok)

    def wait(self, work="send", job_id=None, status=200):
        r = self.cp.post("/rk/kaipoke-wait", json={"work": work, "job_id": job_id}, headers=self.tok)
        assert r.status_code == status, r.text
        return r

    def recheck(self, job_id=JOB):
        return self.cp.post("/rk/kaipoke-recheck", json={"job_id": job_id}, headers=self.tok)

    def check(self, headers=H):
        return self.pub.post(f"/agent-relay/sessions/{self.sid}/kaipoke-check", headers=headers)

    def cards(self):
        return [e for e in self.rig.store.list_events(self.sid) if e["type"].startswith("kaipoke.")]

    def told(self):
        """中継が CLI に伝えた「つながりました」の文。"""
        sent = [m["message"]["content"][0]["text"] for m in self.rig.runners[-1].sent if m.get("type") == "user"]
        return [s for s in sent if "カイポケにつながりました" in s]


@pytest.fixture
def t(tmp_path, monkeypatch):
    @contextmanager
    def clients(rig):
        with TestClient(create_public_app(rig.svc, fake_auth, sweep_seconds=3600)) as pub, \
                TestClient(create_checkpoint_app(rig.svc)) as cp:
            yield pub, cp

    rig = Rig(tmp_path)  # 時計は 12:00（日本時間）
    monkeypatch.setattr(load_all().get("kaipoke-send"), "clock", rig.clock, raising=False)
    with clients(rig) as (pub, cp):
        yield Talk(rig, pub, cp)


def consumed(t, code):
    return t.rig.store.get_approval(code)["consumed_at"] is not None


def test_starts_stopped_one_card_and_continues_after_a_person_passes(t):
    t.kp.blocked = True
    assert t.wait("read").json() == {"card": True}
    t.wait("read")
    t.wait("send")  # 何度知らせても 1 枚
    cards = t.cards()
    assert [c["type"] for c in cards] == ["kaipoke.assist.request"]
    assert cards[0]["can_assist"] is True and ev.validate(cards[0]) == []
    # 写し・座標・文字にあたるものは記録に無い（決まった欄だけ）
    assert set(cards[0]) == {"seq", "ts", "session_id", "turn_id", "type", "card_id", "can_assist", "lost"}
    # 画面が「通った」と言っても、サーバーの状態が止まったままなら続けない（やめた・時間切れも同じ）
    assert t.check().json() == {"connected": False}
    assert len(t.cards()) == 1 and not t.told()
    # 別の管理者が、別の画面で通した → 状態を読んで気づく
    t.kp.blocked = False
    assert t.check().json() == {"connected": True}
    assert [c.get("state") for c in t.cards()] == [None, "connected"]
    assert ev.validate(t.cards()[-1]) == [] and "はじめから取り直して" in t.told()[0]
    t.check()
    assert len(t.told()) == 1 and len(t.cards()) == 2 and not t.kp.robot


def test_while_a_person_is_still_operating_it_is_not_connected(t):
    t.kp.blocked = True
    t.wait()
    t.kp.blocked, t.kp.active = False, True
    assert t.check().json() == {"connected": False}


def test_card_needs_the_real_state(t):
    assert t.wait().json() == {"card": False}
    assert not t.cards()
    t.wait("clear", status=400)


def test_other_people_cannot_poke_the_conversation(t):
    t.kp.blocked = True
    t.wait()
    assert t.check(H2).status_code == 404


def test_new_request_keeps_the_open_card_and_a_later_request_gets_a_new_one(t):
    t.kp.blocked = True
    t.wait()
    t.say("まだですか")
    t.wait()
    a, b = t.cards()
    assert a["card_id"] == b["card_id"]  # 待っている間は同じカード（画面では 1 枚のまま下へ）
    t.kp.blocked = False
    t.check()
    t.kp.blocked = True
    t.say("再来週も送って")
    t.wait()
    assert t.cards()[-1]["card_id"] != a["card_id"]


def test_blocked_again_in_the_same_request_reopens_the_same_card(t):
    t.kp.blocked = True
    t.wait()
    t.kp.blocked = False
    t.check()
    t.kp.blocked = True
    t.wait()
    assert len({c["card_id"] for c in t.cards()}) == 1 and t.cards()[-1]["type"] == "kaipoke.assist.request"


def test_flag_off_or_old_rpa_has_no_button(t):
    t.kp.blocked, t.kp.enabled = True, False
    t.wait()
    assert t.cards()[0]["can_assist"] is False


def test_unreachable_is_not_connected_and_the_wait_ends_after_an_hour(t):
    t.kp.blocked = True
    t.wait()
    t.kp.blocked, t.kp.reachable = False, False
    assert t.check().json() == {"connected": False}
    t.rig.clock.advance(minutes=61)
    t.check()
    assert t.cards()[-1]["state"] == "expired"
    t.kp.reachable = True
    t.check()
    assert not t.told()


def test_sweep_continues_even_if_nobody_tells_and_list_shows_waiting(t):
    t.kp.blocked = True
    t.wait()

    def needs_you():
        rows = t.pub.get("/agent-relay/sessions", headers=H).json()
        return next(s for s in rows if s["id"] == t.sid)["needs_you"]

    assert needs_you() is True
    t.kp.blocked = False
    t.pub.portal.call(t.rig.svc.sweep)  # 30 秒ごとの見回り（待ちは DB の記録から読む）
    assert len(t.told()) == 1
    assert not t.rig.svc.kaipoke.waiting_sessions()


def test_stop_before_apply_keeps_the_approval_and_sends_when_same(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    r = t.apply(p, code)
    assert r.status_code == 503 and r.json()["human_check"]["code"] == "human_check_needed"
    assert not consumed(t, code) and not t.kp.robot and not t.rig.svc.backup_taker.taken
    t.kp.blocked = False
    t.check()
    assert f"--approved {code}" in t.told()[0]
    r = t.apply(p, code)
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert t.kp.robot == ["diff-local", "apply"]  # 読み直してから 1 回だけ送る
    assert consumed(t, code)
    assert t.apply(p, code).status_code == 409 and t.kp.robot.count("apply") == 1  # 二重に送らない


def test_not_stopped_sends_as_before(t):
    p = send_plan()
    assert t.apply(p, t.approve(p)).json()["ok"] and t.kp.robot == ["apply"] and not t.cards()


def test_apply_before_anyone_noticed_still_rechecks(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    assert t.apply(p, code).status_code == 200 and t.kp.robot == ["diff-local", "apply"]
    assert t.cards()[-1]["state"] == "connected"
    t.check()
    assert not t.told()  # もう続いているので、あらためて伝えない


def test_blocked_twice_still_rechecks(t):
    p = send_plan()
    code = t.approve(p)
    for _ in range(2):
        t.kp.blocked = True
        t.apply(p, code)
        t.kp.blocked = False
        t.check()
    t.kp.blocked = True
    t.wait()  # 承認のことを言わない知らせが間に入っても、読み直しを忘れない
    t.kp.blocked = False
    t.check()
    assert t.apply(p, code).status_code == 200 and t.kp.robot == ["diff-local", "apply"]


def test_changed_content_needs_a_new_approval(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    t.kp.sheets[NEW] = [item(3, "甲"), item(4, "乙", start="10:00")]  # お客様がカイポケで変えた
    r = t.apply(p, code)
    assert r.status_code == 409 and "了承された中身と違いました" in r.json()["rk_error"] and NEW in r.json()["rk_error"]
    assert t.kp.robot == ["diff-local"] and not consumed(t, code)
    assert t.rig.store.get_plan(t.sid, 1)["status"] == "stale"
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]  # 同じ番号では読み直しもしない


def test_approval_expired_while_waiting(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.rig.clock.advance(minutes=16)
    t.kp.blocked = False
    r = t.apply(p, code)
    assert r.status_code == 409 and "期限が切れました" in r.json()["rk_error"]
    assert t.kp.robot == ["diff-local"] and not consumed(t, code)


def test_approval_that_expires_during_the_recheck_is_refused(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False

    def slow(*a, **k):
        t.rig.clock.advance(minutes=16)
        return {"same": True, "ops": []}
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", slow)
    r = t.apply(p, code)
    assert r.status_code in (409, 410) and "期限" in r.json()["rk_error"] and not t.kp.robot


def test_wrong_code_opens_no_card(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    assert t.apply(send_plan(title="書き換えた"), code).status_code == 409
    assert t.apply(p, "ap_madeupmadeup1234").status_code == 403
    assert not t.cards()


def test_recheck_failure_writes_nothing(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False

    def boom(*a, **k):
        raise TimeoutError
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", boom)
    r = t.apply(p, code)
    assert r.status_code == 409 and "まだ何も書いていません" in r.json()["rk_error"]
    assert not consumed(t, code) and not t.kp.robot


def test_stopped_right_at_the_start_needs_a_new_approval(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.stop_on_apply = True
    r = t.apply(p, code)
    assert r.status_code == 200 and r.json()["applied"] == 0 and r.json()["unknown"] == 0
    assert r.json()["human_check"]["card"] is True and consumed(t, code)
    t.kp.blocked = False
    t.check()
    assert "何も書いていません" in t.told()[0]
    assert t.recheck(None).json()["same"] is True
    assert t.apply(p, code).status_code == 409


def _stop_midway(t):
    p = send_plan()
    code = t.approve(p)
    assert t.apply(p, code).json()["ok"]
    t.kp.blocked = True
    rows = (("甲", "success", 1), ("乙", "unknown", 2))
    t.kp.job = {"id": JOB, "status": "failed", "result_summary": {"error_code": "human_check"},
                "params": {"op": "apply", "sheet_id": OLD},
                "items": [{"content": {"kind": "row", "user_name": n, "outcome": o, "action": "add",
                                       "ref": {"sheet_item_id": f"it{i}"}}} for n, o, i in rows]}
    t.kp.robot.clear()
    return p, code


def test_partly_sent_is_read_back_and_never_resent(t):
    p, code = _stop_midway(t)
    assert t.wait(job_id=JOB).json() == {"card": True}
    r = t.recheck()
    assert r.status_code == 503 and "human_check" in r.json() and not t.kp.robot  # まだ止まっている
    t.kp.blocked = False
    t.check()
    assert f"--job {JOB}" in t.told()[0] and "送り直さない" in t.told()[0]
    t.kp.sheets[NEW] = [item(9, "乙")]  # 読み直すと、甲は入っている・乙はまだ
    got = t.recheck()
    assert got.status_code == 200, got.text
    rows = got.json()["ops"][0]["rows"]
    assert [[x["利用者"] for x in rows[k]] for k in ("sent", "not_sent", "check")] == [["甲"], ["乙"], []]
    assert t.recheck().status_code == 403  # 1 回だけ
    t.wait(job_id=JOB)
    assert t.recheck().status_code == 403
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]


def test_partly_sent_but_already_connected_again(t):
    _stop_midway(t)
    t.kp.blocked = False
    assert t.wait(job_id=JOB).json() == {"card": False}
    assert not t.cards() and t.recheck().status_code == 200


def test_recheck_is_only_for_what_was_approved_here(t):
    assert t.recheck().status_code == 403
    t.kp.blocked = True
    t.kp.job = {"id": JOB, "result_summary": {"error_code": "human_check"}, "params": {"sheet_id": "someone-else"}}
    t.wait(job_id=JOB)
    t.kp.blocked = False
    t.check()
    assert t.recheck().status_code == 403 and not t.kp.robot


def test_other_consultation_busy_leaves_one_line(t, monkeypatch):
    async def busy(*a, **k):
        raise Refused("ほかの相談が作業中です", 409)
    t.kp.blocked = True
    t.wait()
    t.kp.blocked = False
    monkeypatch.setattr(t.rig.svc, "_send_cli", busy)
    t.check()
    last = t.rig.store.list_events(t.sid)[-1]
    assert last["type"] == "error" and last["level"] == "warn" and "続けて" in last["message"]


def test_agent_cannot_reach_the_check_screen_or_robot_reads(t):
    for path in ("human-check/assist/start", "human-check/clear", "human%2Dcheck/assist/x/frame"):
        for method in ("GET", "POST"):
            r = t.cp.request(method, f"/rk/api/v1/integrations/{path}", json={}, headers=t.tok)
            assert r.status_code == 400 and "自分で通します" in r.json()["rk_error"]
    assert t.cp.post("/rk/api/v1/integrations/diff-local", json={}, headers=t.tok).status_code == 403


def test_the_wait_record_has_no_person_or_screen(t):
    t.kp.blocked = True
    t.wait()
    rec = t.rig.store.get_setting("kaipoke_wait:" + t.sid)
    assert datetime.fromisoformat(rec["opened_at"]) == T0
    assert set(rec) == {"card_id", "state", "request_seq", "opened_at", "approval", "sha", "plan_id", "job_id", "done",
                        "read", "read_done"}
    assert "u-admin" not in json.dumps(rec)


def test_codex_seat_is_told_the_same_way(t):
    """続きの知らせは _send_cli → runner.send（Codex の席も同じ口）。Codex の会話で最後まで届くことを見る。"""
    t.rig.store.update_session(t.sid, provider="codex")
    t.kp.blocked = True
    t.wait()
    t.kp.blocked = False
    t.check()
    for _ in range(50):
        if t.told():
            break
        time.sleep(0.01)
    assert len(t.told()) == 1


# ---------- カイポケを読む案（了承 → 1 回だけ読む） ----------
WEEK = "2026-10-12"


def types(t):
    return [e["type"] for e in t.rig.store.list_events(t.sid)]


def test_read_diff_needs_approval_and_works_once(t):
    p = build_read_plan("diff", WEEK)
    r = t.cp.post("/rk/api/v1/integrations/diff-local", json={}, headers=t.tok)
    assert r.status_code == 403 and "kaipoke_read" in r.json()["rk_error"]
    assert t.apply(p, "").status_code == 400 and t.apply(p, "ap_madeupmadeup1234").status_code == 403
    assert not t.kp.robot
    code = t.approve(p)
    got = t.apply(p, code)
    assert got.status_code == 200, got.text
    assert got.json()["sheet_id"] == NEW and got.json()["summary"]["total"] == 2 and "別の案" in got.json()["next"]
    # らく助にもカイポケにも、了承された 1 回の読み取りのほかは何も送っていない
    assert t.kp.writes == [("POST", "/integrations/diff-local",
                            {"month": "2026-10", "weekStart": WEEK, "weekEnd": "2026-10-18"})]
    assert consumed(t, code) and not t.rig.svc.backup_taker.taken
    assert "run.result" not in types(t) and "run.progress" not in types(t)
    evs = t.rig.store.list_events(t.sid)
    assert next(e for e in evs if e["type"] == "plan")["purpose"] == "read"
    assert "鈴木" not in json.dumps(evs, ensure_ascii=False)  # 会話の記録に読んだ中身を残さない
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]
    assert t.recheck(None).status_code == 403  # 了承の無い読み直しの口も開かない


def test_read_preview_returns_what_would_be_replaced(t):
    p = build_read_plan("import-preview", WEEK)
    r = t.apply(p, t.approve(p))
    assert r.status_code == 200, r.text
    assert t.kp.writes == [("POST", "/integrations/smart-inbound-preview/start", {"weekStart": WEEK})]
    d = r.json()
    assert d["summary"]["adjusted_replaced"][0]["change"] == "カイポケに無いため消えます"
    assert d["op"]["op"] == "kaipoke-import" and d["op"]["week_start"] == WEEK
    assert "試験 花子" not in json.dumps(t.rig.store.list_events(t.sid), ensure_ascii=False)


def test_read_approval_is_only_for_that_kind_week_and_month(t):
    p = build_read_plan("diff", "2026-09-28", "2026-09")
    code = t.approve(p)
    for other in (build_read_plan("diff", "2026-10-05"), build_read_plan("diff", "2026-09-28", "2026-10"),
                  build_read_plan("import-preview", "2026-09-28", "2026-09")):
        assert t.apply(other, code).status_code == 409
    assert t.cp.post("/rk/plans", json={"plan": build_read_plan("diff", WEEK, "2026-12")},
                     headers=t.tok).status_code == 422
    assert not t.kp.robot and not consumed(t, code)


def test_read_approval_expires(t):
    p = build_read_plan("diff", WEEK)
    code = t.approve(p)
    t.rig.clock.advance(minutes=16)
    assert t.apply(p, code).status_code == 410 and not t.kp.robot


def test_read_approval_can_never_write(t):
    p = build_read_plan("diff", WEEK)
    send = send_plan()
    mixed = {**p, "ops": [*p["ops"], *send["ops"]]}
    disguised = {**send, "ops": [*send["ops"], *p["ops"]]}
    reworded = {**p, "summary": ["何も変わりません。すぐ終わります"]}
    for bad in (mixed, disguised, reworded):
        assert t.cp.post("/rk/plans", json={"plan": bad}, headers=t.tok).status_code == 400
    code = t.approve(p)
    assert t.apply(send, code).status_code == 409
    for bad in (mixed, disguised):
        assert t.apply(bad, code).status_code == 400
    assert not t.kp.writes and not consumed(t, code)


def test_relay_lets_only_the_approved_read_through(t, monkeypatch):
    """読む部品に誤りがあっても、中継が渡す口では書けない。"""
    from rk.ops import kaipoke_read

    def bad_items(api, sheet):
        return api.call("PATCH", f"/integrations/correction-sheets/{sheet}", {"x": 1})
    monkeypatch.setattr(kaipoke_read, "list_items", bad_items)
    p = build_read_plan("diff", WEEK)
    r = t.apply(p, t.approve(p))
    assert r.status_code == 409 and [w[1] for w in t.kp.writes] == ["/integrations/diff-local"]


def test_stopped_shows_the_card_before_asking_for_approval(t):
    t.kp.blocked = True
    for p in (build_read_plan("diff", WEEK), send_plan()):
        r = t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok)
        assert r.status_code == 503 and r.json()["human_check"]["card"] is True
    assert "approval.request" not in types(t) and "plan" not in types(t) and len(t.cards()) == 1
    t.kp.blocked = False
    t.check()
    assert "もう一度 rk plan submit" in t.told()[0]
    p = build_read_plan("diff", WEEK)
    assert t.apply(p, t.approve(p)).status_code == 200


def test_stopped_and_flag_off_only_tells(t):
    t.kp.blocked, t.kp.enabled = True, False
    r = t.cp.post("/rk/plans", json={"plan": build_read_plan("diff", WEEK)}, headers=t.tok)
    assert r.status_code == 503 and t.cards()[0]["can_assist"] is False and "approval.request" not in types(t)


def test_plans_without_kaipoke_do_not_look_at_the_connection(t):
    from relaykit import plan
    t.kp.blocked = True
    assert t.cp.post("/rk/plans", json={"plan": plan()}, headers=t.tok).status_code == 200 and not t.cards()


@pytest.mark.parametrize("minutes", [1, 16])  # 了承の期限を過ぎて待っていても、同じ依頼の 1 回だけは続けられる
def test_stop_after_approval_before_reading(t, minutes):
    p = build_read_plan("diff", WEEK)
    code = t.approve(p)
    t.kp.blocked = True
    assert t.apply(p, code).status_code == 503 and not t.kp.robot and not consumed(t, code)
    t.rig.clock.advance(minutes=minutes)
    t.kp.blocked = False
    t.check()
    assert f"--approved {code}" in t.told()[0] and "1 回だけ" in t.told()[0]
    assert t.apply(p, code).status_code == 200
    assert t.apply(p, code).status_code in (409, 410) and t.kp.robot == ["diff-local"]


def _stop_reading(t, read="diff"):
    p = build_read_plan(read, WEEK)
    code = t.approve(p)
    t.kp.stop_on_read = True
    r = t.apply(p, code)
    assert r.status_code == 503 and r.json()["human_check"]["card"] is True and consumed(t, code)
    t.kp.stop_on_read = t.kp.blocked = False
    return p, code


@pytest.mark.parametrize("read,robot", [("diff", "diff-local"), ("import-preview", "preview")])
def test_stop_while_reading_allows_one_more_read(t, read, robot):
    p, code = _stop_reading(t, read)
    t.check()
    assert f"--approved {code}" in t.told()[0]
    other = build_read_plan("import-preview" if read == "diff" else "diff", WEEK)
    assert t.apply(other, code).status_code == 409
    assert t.apply(build_read_plan(read, "2026-10-19"), code).status_code == 409
    assert t.apply(p, code).status_code == 200
    assert t.apply(p, code).status_code == 409 and t.kp.robot == [robot, robot]


def test_stop_during_the_one_more_read_needs_a_new_approval(t):
    p, code = _stop_reading(t)
    t.check()
    t.kp.stop_on_read = True
    assert t.apply(p, code).status_code == 503
    t.kp.stop_on_read = t.kp.blocked = False
    t.check()
    assert code not in t.told()[-1] and "もう一度 rk plan submit" in t.told()[-1]
    assert t.apply(p, code).status_code == 409 and t.recheck(None).status_code == 403
    assert t.kp.robot == ["diff-local"] * 2
    assert t.apply(p, t.approve(p)).status_code == 200  # 新しい了承なら読める


def test_one_more_read_is_not_for_another_request(t):
    p, code = _stop_reading(t)
    t.check()
    t.say("やっぱり別の件をお願い")
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]


def test_one_more_read_is_not_for_another_conversation(t):
    p, code = _stop_reading(t)
    sid = t.pub.post("/agent-relay/sessions", json={}, headers=H).json()["id"]
    tok = {RELAY_TOKEN_HEADER: t.rig.svc.issue_rk_token(sid)}
    r = t.cp.post("/rk/apply", json={"plan": p, "approval": code}, headers=tok)
    assert r.status_code == 403 and t.kp.robot == ["diff-local"]


def test_a_read_that_failed_for_another_reason_is_not_repeated(t):
    p = build_read_plan("diff", WEEK)
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)  # 読む前に止まり、つながった
    t.kp.blocked, t.kp.fail_on_read = False, True
    r = t.apply(p, code)
    assert r.status_code == 409 and "まだ何も書いていません" in r.json()["rk_error"]
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]


def test_send_recheck_after_a_new_request_needs_a_read_approval(t):
    _stop_midway(t)
    t.wait(job_id=JOB)
    t.kp.blocked = False
    t.check()
    t.say("別の件です")
    r = t.recheck()
    assert r.status_code == 403 and f"--job {JOB}" in r.json()["rk_error"] and not t.kp.robot
    t.kp.sheets[NEW] = [item(9, "乙")]
    p = build_read_plan("diff", WEEK, job_id=JOB)
    r = t.apply(p, t.approve(p))
    assert r.status_code == 200, r.text
    assert [[x["利用者"] for x in r.json()["rows"][k]] for k in ("sent", "not_sent", "check")] == [["甲"], ["乙"], []]


def test_codex_seat_reads_the_same_way(t):
    t.rig.store.update_session(t.sid, provider="codex")
    p, code = _stop_reading(t)
    t.check()
    for _ in range(50):
        if t.told():
            break
        time.sleep(0.01)
    assert f"--approved {code}" in t.told()[0] and t.apply(p, code).status_code == 200


def test_rejected_read_is_not_read(t):
    p = build_read_plan("diff", WEEK)
    v = t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok).json()["version"]
    assert t.pub.post(f"/agent-relay/sessions/{t.sid}/plans/{v}/reject", json={}, headers=H).status_code == 200
    assert t.apply(p, "ap_madeupmadeup1234").status_code == 403 and not t.kp.robot
