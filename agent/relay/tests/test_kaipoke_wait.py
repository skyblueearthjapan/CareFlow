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
from rk.transport import RELAY_TOKEN_HEADER

H = {"Authorization": "Bearer tok-admin"}
H2 = {"Authorization": "Bearer tok-admin2"}
OLD, NEW, JOB = "sheet-old", "sheet-new", "job-1"


def item(i, name, start="09:30"):
    return {"id": f"it{i}", "action": "add", "include": True, "before": {},
            "after": {"user_name": name, "date": "14", "start_time": start, "staff1": "鈴木"}}


class Kaipoke:
    """backend のカイポケの口だけの偽物（Rig の偽の backend に重ねる）。"""

    def __init__(self, rig):
        self.blocked = self.lost = self.active = False
        self.enabled = self.reachable = True
        self.stop_on_apply = False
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
                    return inner.get(path, params)

                def call(self, method, path, body=None):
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
        return self.rig.sent_code(self.sid)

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
    assert set(rec) == {"card_id", "state", "request_seq", "opened_at", "approval", "sha", "plan_id", "job_id", "done"}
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
