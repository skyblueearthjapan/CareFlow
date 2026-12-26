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
        self.stop_on_second_apply = False
        self.job_reads = 0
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
                        kp.job_reads += 1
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
                        again = kp.stop_on_second_apply and kp.robot.count("apply") > 1
                        if path.endswith("/apply") and (kp.stop_on_apply or again):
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
def t(tmp_path, monkeypatch, request):
    @contextmanager
    def clients(rig):
        with TestClient(create_public_app(rig.svc, fake_auth, sweep_seconds=3600)) as pub, \
                TestClient(create_checkpoint_app(rig.svc)) as cp:
            yield pub, cp

    # 時計は 12:00（日本時間）。CLI の台本はふだん無し（質問の答え待ちを見る試験だけ渡す）
    rig = Rig(tmp_path, fixture=getattr(request, "param", None))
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
    t.kp.job = stopped_job()
    t.kp.robot.clear()
    return p, code


def stopped_job():
    rows = (("甲", "success", 1), ("乙", "unknown", 2))
    return {"id": JOB, "status": "failed", "result_summary": {"error_code": "human_check"},
                "params": {"op": "apply", "sheet_id": OLD},
                "items": [{"content": {"kind": "row", "user_name": n, "outcome": o, "action": "add",
                                       "ref": {"sheet_item_id": f"it{i}"}}} for n, o, i in rows]}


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
    assert last["type"] == "error" and last["level"] == "warn" and "もう一度お願いしてください" in last["message"]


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
                        "read", "read_done", "spent", "progress", "superseded", "stopped"}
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
    p = build_read_plan("diff", "2026-09-28")
    code = t.approve(p)
    for other in (build_read_plan("diff", "2026-10-05"), build_read_plan("import-preview", "2026-09-28")):
        assert t.apply(other, code).status_code == 409
    month = {**p, "ops": [{**p["ops"][0], "month": "2026-10"}]}
    assert t.apply(month, code).status_code == 400
    assert t.cp.post("/rk/plans", json={"plan": month}, headers=t.tok).status_code == 422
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
    for bad, status in ((mixed, 422), (disguised, 422), (reworded, 400)):
        assert t.cp.post("/rk/plans", json={"plan": bad}, headers=t.tok).status_code == status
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


# ---------- レビューの指摘（12-26） ----------
def cancel(t, card_id=None, headers=H):
    return t.pub.post(f"/agent-relay/sessions/{t.sid}/kaipoke-cancel",
                      json={"card_id": card_id or t.cards()[0]["card_id"]}, headers=headers)


def test_message_while_waiting_kills_the_send_approval(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.say("やっぱり送らないで")
    assert t.rig.store.get_approval(code)["decision"] != "approve"
    t.kp.blocked = False
    t.check()
    assert len(t.told()) == 1 and code not in t.told()[0] and "前の了承は使えません" in t.told()[0]
    assert t.apply(p, code).status_code == 409 and not t.kp.robot and not t.kp.writes


def test_message_between_approval_and_the_stop_also_needs_a_new_approval(t):
    p = send_plan()
    code = t.approve(p)
    t.say("ちょっと待って")  # カードが無くても、その場で番号が使えなくなる
    t.kp.blocked = True
    assert t.apply(p, code).status_code == 409
    t.kp.blocked = False
    t.check()
    assert not t.told() and t.apply(p, code).status_code == 409 and not t.kp.robot
    assert t.apply(p, t.approve(p)).status_code == 200


def test_message_while_waiting_kills_the_read_approval(t):
    p = build_read_plan("diff", WEEK)
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.say("読まなくていいです")
    t.kp.blocked = False
    t.check()
    assert code not in t.told()[0] and t.apply(p, code).status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("make", [send_plan, lambda: build_read_plan("diff", WEEK)])
def test_cancel_button_ends_the_wait_and_the_approval(t, make):
    p = make()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    assert cancel(t, "kw_other").status_code == 409 and cancel(t, headers=H2).status_code == 404
    assert cancel(t).status_code == 200
    assert t.cards()[-1]["state"] == "cancelled" and ev.validate(t.cards()[-1]) == []
    assert cancel(t).status_code == 409 and not t.rig.svc.kaipoke.waiting_sessions()
    t.kp.blocked = False
    t.check()
    assert not t.told() and t.apply(p, code).status_code == 409 and not t.kp.robot


def _boom(calls, clock=None):
    def boom(*a, **k):
        calls.append(1)
        raise TimeoutError
    return boom


def test_failed_recheck_before_apply_runs_only_once(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    calls = []
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", _boom(calls))
    assert t.apply(p, code).status_code == 409
    assert t.apply(p, code).status_code == 409 and len(calls) == 1 and not t.kp.writes  # 確かめないまま送りもしない


def test_failed_recheck_of_a_stopped_send_runs_only_once_and_does_not_say_nothing_was_written(t, monkeypatch):
    _stop_midway(t)
    t.wait(job_id=JOB)
    t.kp.blocked = False
    t.check()
    calls = []
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", _boom(calls))
    r = t.recheck()
    assert r.status_code == 409 and "まだ何も書いていません" not in r.json()["rk_error"]
    assert "前の送信で送れた行があるかもしれません" in r.json()["rk_error"]
    assert t.recheck().status_code == 403 and len(calls) == 1


@pytest.mark.parametrize("kind", ["apply", "recheck"])
def test_two_rechecks_at_the_same_time_run_once(t, monkeypatch, kind):
    import threading
    if kind == "apply":
        p = send_plan()
        code = t.approve(p)
        t.kp.blocked = True
        t.apply(p, code)
    else:
        _stop_midway(t)
        t.wait(job_id=JOB)
    t.kp.blocked = False
    calls, gate = [], threading.Event()

    def slow(*a, **k):
        calls.append(1)
        gate.wait(5)
        return {"same": True, "ops": []}
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", slow)
    out = []
    go = (lambda: out.append(t.apply(p, code).status_code)) if kind == "apply" else (
        lambda: out.append(t.recheck().status_code))
    ths = [threading.Thread(target=go) for _ in range(2)]
    ths[0].start()
    for _ in range(200):
        if calls:
            break
        time.sleep(0.01)
    ths[1].start()
    ths[1].join(3)
    gate.set()
    for th in ths:
        th.join(5)
    assert len(calls) == 1 and sorted(out)[0] == 200 and sorted(out)[1] in (403, 409)


def test_expired_wait_forgets_everything(t):
    p, code = _stop_reading(t)
    t.kp.blocked = True
    t.rig.clock.advance(minutes=61)
    t.check()
    assert t.cards()[-1]["state"] == "expired"
    rec = t.rig.store.get_setting("kaipoke_wait:" + t.sid)
    assert not any(rec.get(k) for k in ("read", "approval", "sha", "plan_id", "job_id"))
    t.kp.blocked = False
    assert t.apply(p, code).status_code == 409 and t.kp.robot == ["diff-local"]


def test_nothing_runs_while_a_person_is_operating_or_the_state_is_unreadable(t):
    p = build_read_plan("diff", WEEK)
    code = t.approve(p)
    t.kp.active = True
    assert t.apply(p, code).status_code == 503 and t.cards()[-1]["type"] == "kaipoke.assist.request"
    t.kp.active, t.kp.reachable = False, False
    r = t.apply(p, code)
    assert r.status_code == 503 and "human_check" not in r.json() and not t.kp.robot and not consumed(t, code)
    t.kp.reachable = True
    assert t.apply(p, code).status_code == 200


@pytest.mark.parametrize("flag,value", [("active", True), ("reachable", False)])
def test_send_and_recheck_use_the_same_connected_test(t, flag, value):
    p = send_plan()
    code = t.approve(p)
    ok = getattr(t.kp, flag)
    setattr(t.kp, flag, value)
    assert t.apply(p, code).status_code == 503 and not t.kp.robot and not consumed(t, code)
    setattr(t.kp, flag, ok)
    assert t.apply(p, code).status_code == 200
    _p, _ = _stop_midway_after(t)
    setattr(t.kp, flag, value)
    assert t.recheck().status_code == 503 and not t.kp.robot
    setattr(t.kp, flag, ok)
    assert t.recheck().status_code == 200


def _stop_midway_after(t):
    """もう送った案（直前の apply）が途中で止まったことにする。"""
    t.kp.job = stopped_job()
    t.kp.robot.clear()
    assert t.wait(job_id=JOB).status_code == 200
    return None, None


def test_kaipoke_plans_are_one_kind_only(t):
    from relaykit import plan
    p = send_plan()
    for bad in ({**p, "ops": [*plan()["ops"], *p["ops"]]},):
        r = t.cp.post("/rk/plans", json={"plan": bad}, headers=t.tok)
        assert r.status_code == 422 and "分けて" in r.json()["rk_error"]
    assert "plan" not in types(t)


def test_resume_text_says_how_many_are_done(t):
    p = send_plan()
    p["ops"] = [p["ops"][0], {**p["ops"][0], "label": "2 つ目"}]
    code = t.approve(p)
    t.kp.stop_on_second_apply = True
    r = t.apply(p, code).json()
    assert r["applied"] == 1 and r["human_check"]
    t.kp.blocked = False
    t.check()
    assert "2 件のうち 1 件" in t.told()[0] and "何も書いていません）" not in t.told()[0]


def test_one_failing_conversation_does_not_stop_the_others(t, monkeypatch):
    real = t.rig.svc._send_cli
    sid2 = t.pub.post("/agent-relay/sessions", json={}, headers=H).json()["id"]
    tok2 = {RELAY_TOKEN_HEADER: t.rig.svc.issue_rk_token(sid2)}
    t.kp.blocked = True
    t.wait()
    t.cp.post("/rk/kaipoke-wait", json={"work": "read"}, headers=tok2)
    told = []

    async def send(session, text):
        if session["id"] == t.sid:
            raise RuntimeError("係が止まっている")
        told.append(session["id"])
    monkeypatch.setattr(t.rig.svc, "_send_cli", send)
    t.kp.blocked = False
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    assert told == [sid2] and real is not None
    assert "続けるときは、もう一度お願いしてください" in t.rig.store.list_events(t.sid)[-1]["message"]


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
def test_waiting_question_comes_first(t):
    def asked():
        return [e for e in t.rig.store.list_events(t.sid) if e["type"] == "question"]
    for _ in range(200):
        if asked():
            break
        time.sleep(0.01)
    t.kp.blocked = True
    t.wait()
    t.kp.blocked = False
    t.check()
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    lines = [e for e in t.rig.store.list_events(t.sid) if e["type"] == "error" and "先に質問へお答えください" in e["message"]]
    assert len(lines) == 1 and not t.told()
    r = t.pub.post(f"/agent-relay/sessions/{t.sid}/answers", headers=H,
                   json={"question_id": asked()[0]["question_id"], "choice": "赤"})
    assert r.status_code == 200
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    assert len(t.told()) == 1


def test_send_that_stops_after_the_agent_finished_gets_a_card(t):
    p = send_plan()
    t.apply(p, t.approve(p))
    t.kp.job = {"id": JOB, "status": "running", "params": {"op": "apply", "sheet_id": OLD}}
    t.pub.portal.call(t.rig.svc.sweep)
    assert not t.cards()
    t.kp.blocked, t.kp.job = True, stopped_job()
    t.pub.portal.call(t.rig.svc.sweep)
    t.pub.portal.call(t.rig.svc.sweep)
    assert len(t.cards()) == 1
    t.kp.blocked = False
    t.check()
    assert f"--job {JOB}" in t.told()[0]
    n = t.kp.job_reads
    t.pub.portal.call(t.rig.svc.sweep)
    assert t.kp.job_reads == n  # 終わった送信は、もう見に行かない


def test_sends_from_other_places_are_not_watched(t):
    t.kp.blocked, t.kp.job = True, stopped_job()
    t.pub.portal.call(t.rig.svc.sweep)
    assert not t.cards() and t.kp.job_reads == 0


def test_cancelled_send_does_not_come_back(t):
    p = send_plan()
    t.apply(p, t.approve(p))
    t.kp.blocked, t.kp.job = True, stopped_job()
    t.wait(job_id=JOB)
    assert cancel(t).status_code == 200
    t.pub.portal.call(t.rig.svc.sweep)
    assert [c.get("state") for c in t.cards()] == [None, "cancelled"]
    assert t.recheck().status_code == 403


def test_message_during_the_recheck_stops_the_send(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False

    def slow(*a, **k):
        t.say("やっぱりやめて")
        return {"same": True, "ops": []}
    monkeypatch.setattr("relay.kaipoke_wait.recheck_plan", slow)
    r = t.apply(p, code)
    assert r.status_code == 409 and "新しい依頼" in r.json()["rk_error"] and not t.kp.robot
    assert t.apply(p, code).status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("job,want", [(None, "まだ何も書いていません"), (JOB, "前の送信で送れた行があるかもしれません")])
def test_failed_read_of_a_stopped_send_does_not_say_nothing_was_written(t, job, want):
    p = build_read_plan("diff", WEEK, job)
    code = t.approve(p)
    t.kp.fail_on_read = True
    r = t.apply(p, code)
    assert r.status_code == 409 and want in r.json()["rk_error"]


# ---------- 再レビューの指摘（12-26） ----------
STOPS = {"cancel": lambda t: cancel(t), "say": lambda t: t.say("やっぱり送らないで")}


@pytest.mark.parametrize("make", [send_plan, lambda: build_read_plan("diff", WEEK)])
@pytest.mark.parametrize("how", list(STOPS))
def test_stop_also_kills_an_approval_the_wait_does_not_know(t, how, make):
    """場面 1: 了承の後、AI が先に状態を見て、番号なしでカードが出た。"""
    p = make()
    code = t.approve(p)
    t.kp.blocked = True
    t.wait()
    STOPS[how](t)
    t.kp.blocked = False
    t.check()
    assert t.apply(p, code).status_code == 409 and not t.kp.robot and not t.kp.writes


def test_message_right_after_connecting_also_kills_it(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.wait()
    t.kp.blocked = False
    t.check()
    t.say("やっぱり送らないで")
    assert t.apply(p, code).status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("how", [*STOPS, None])
@pytest.mark.parametrize("known_first", [False, True])
def test_a_second_stopped_send_does_not_hide_the_first_approval(t, how, known_first):
    """場面 2: 送信 A の途中で止まり、了承済みの案 B も止まった。どちらを先に知っても、B の番号は残さない。"""
    a = send_plan("A")
    t.apply(a, t.approve(a))
    b = send_plan("B")
    code = t.approve(b)
    t.kp.robot.clear()
    t.kp.blocked, t.kp.job = True, stopped_job()
    if known_first:
        t.pub.portal.call(t.rig.svc.sweep)
    assert t.apply(b, code).status_code == 503
    t.pub.portal.call(t.rig.svc.sweep)
    if how:
        STOPS[how](t)
    t.kp.blocked = False
    t.check()
    assert all(code not in s for s in t.told())
    if how is None:  # A を確かめるのが先。B は新しい了承から
        assert f"--job {JOB}" in t.told()[0] and "前の了承は使えません" in t.told()[0]
    assert t.apply(b, code).status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("paused", [True, False])
def test_message_during_the_backup_stops_the_send(t, monkeypatch, paused):
    p = send_plan()
    code = t.approve(p)
    if paused:
        t.kp.blocked = True
        t.apply(p, code)
        t.kp.blocked = False
        t.check()
    real = t.rig.svc.backup_taker.take

    def slow(label):
        t.say("やっぱり送らないで")
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    r = t.apply(p, code)
    assert r.status_code == 409 and "送っていません" in r.json()["rk_error"] and "apply" not in t.kp.robot
    assert t.apply(p, code).status_code == 409 and "apply" not in t.kp.robot


def test_cancel_during_the_backup_stops_the_send(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    t.check()
    card, real = t.cards()[0]["card_id"], t.rig.svc.backup_taker.take

    def slow(label):  # つながった直後に、画面にまだ残っていた［続けない］が押された
        assert cancel(t, card).status_code == 200
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    assert t.apply(p, code).status_code == 409 and "apply" not in t.kp.robot


def test_long_stopped_relay_does_not_suddenly_continue(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.rig.clock.advance(minutes=61)
    t.kp.blocked = False  # 中継が止まっていた間に、つながっていた
    t.check()
    assert t.cards()[-1]["state"] == "expired" and not t.told()
    assert t.rig.store.get_approval(code)["decision"] != "approve"


def _question(t):
    for _ in range(200):
        q = [e for e in t.rig.store.list_events(t.sid) if e["type"] == "question"]
        if q:
            return q[0]["question_id"]
        time.sleep(0.01)
    raise AssertionError("質問が来ない")


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
def test_question_left_for_an_hour_forgets_the_approval(t):
    q = _question(t)
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    t.check()
    t.rig.clock.advance(minutes=61)
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    rec = t.rig.store.get_setting("kaipoke_wait:" + t.sid)
    assert not rec["approval"] and not rec["resume"] and t.rig.store.get_approval(code)["decision"] != "approve"
    t.pub.post(f"/agent-relay/sessions/{t.sid}/answers", json={"question_id": q, "choice": "赤"}, headers=H)
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    assert not t.told()


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
@pytest.mark.parametrize("choice,kept", [
    ("やめる", False), ("今は送らない", False), ("いいえ、送りません", False), ("見送る", False), ("保留", False),
    ("ここを直してほしい", False), ("あとで", False), ("赤", False), ("送る、でも明日", False), ("送る, 待つ", False),
    (["送る", "待つ"], False), ("表の全部を送る（9 件）", False), ("", False),
    ("この案で反映する", True), ("続ける", True), ("送る", True), ("取り込む", True),
    ("カイポケを読む", True), (" 送る （おすすめ） ", True), ("続ける(Recommended)", True), (["送る"], True)])
@pytest.mark.parametrize("card", [True, False])
def test_only_a_clear_yes_on_the_question_card_keeps_the_approval(t, choice, kept, card):
    """はっきり続ける答え（決まった選択肢と丸ごと一致）だけ番号を残す。知らない言い方は止める。"""
    q = _question(t)
    text = next(e for e in t.rig.store.list_events(t.sid) if e["type"] == "question")["questions"][0]["question"]
    p = send_plan()
    code = t.approve(p)
    if card:
        t.kp.blocked = True
        t.apply(p, code)
        t.kp.blocked = False
        t.check()
    r = t.pub.post(f"/agent-relay/sessions/{t.sid}/answers", json={"question_id": q, "answers": {text: choice}}, headers=H)
    assert r.status_code == 200
    if card:
        t.pub.portal.call(t.rig.svc.kaipoke.check)
        assert len(t.told()) == 1 and (code in t.told()[0]) is kept
    assert (t.apply(p, code).status_code == 200) is kept


@pytest.mark.parametrize("make", [send_plan, lambda: build_read_plan("diff", WEEK)])
def test_card_closed_by_someone_else_stops_the_continuation(t, monkeypatch, make):
    p = make()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    monkeypatch.setattr(t.rig.svc.kaipoke, "_take", lambda *a: False)
    assert t.apply(p, code).status_code == 409 and not t.kp.robot
    assert t.apply(p, code).status_code == 409 and not t.kp.robot


def test_card_closed_by_someone_else_stops_the_recheck(t, monkeypatch):
    _stop_midway(t)
    t.wait(job_id=JOB)
    t.kp.blocked = False
    monkeypatch.setattr(t.rig.svc.kaipoke, "_take", lambda *a: False)
    assert t.recheck().status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("card_before", [False, True])
def test_talking_before_the_approval_does_not_block_the_send(t, card_before):
    """案を見て質問してから了承した。了承は文より後なので、そのまま送れる。"""
    if card_before:  # 前にカードが出て、つながった会話でも同じ
        t.kp.blocked = True
        t.wait()
        t.kp.blocked = False
        t.check()
    p = send_plan()
    v = t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok).json()["version"]
    t.say("これは何件ですか")
    assert t.pub.post(f"/agent-relay/sessions/{t.sid}/plans/{v}/approve", json={}, headers=H).status_code == 200
    assert t.apply(p, t.rig.sent_code(t.sid)).status_code == 200 and t.kp.robot == ["apply"]


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
@pytest.mark.parametrize("before", ["draft", "none"])
def test_answer_before_the_approval_does_not_kill_the_later_approval(t, before):
    q = _question(t)
    p = send_plan()
    if before == "draft":  # 案は出ているが、まだ了承していない
        v = t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok).json()["version"]
    r = t.pub.post(f"/agent-relay/sessions/{t.sid}/answers", json={"question_id": q, "choice": "赤"}, headers=H)
    assert r.status_code == 200
    if before == "draft":
        assert t.pub.post(f"/agent-relay/sessions/{t.sid}/plans/{v}/approve", json={}, headers=H).status_code == 200
        code = t.rig.sent_code(t.sid)
    else:
        code = t.approve(p)
    assert t.apply(p, code).status_code == 200


@pytest.mark.parametrize("with_job", [False, True])
@pytest.mark.parametrize("where", ["before", "while"])
def test_a_stopped_read_does_not_forget_the_stopped_send(t, with_job, where):
    a = send_plan("A")
    t.apply(a, t.approve(a))
    t.kp.blocked, t.kp.job = True, stopped_job()
    t.wait(job_id=JOB)
    t.kp.blocked = False
    t.check()
    p = build_read_plan("diff", WEEK, JOB if with_job else None)
    code = t.approve(p)
    t.kp.blocked, t.kp.stop_on_read = where == "before", where == "while"
    assert t.apply(p, code).status_code == 503
    t.kp.blocked = t.kp.stop_on_read = False
    t.check()
    said = t.told()[-1]
    assert code in said and JOB in said and "前のシートは送り直さない" in said
    assert t.rig.store.get_setting("kaipoke_wait:" + t.sid)["job_id"] == JOB
    assert t.apply(p, code).status_code == 200
    left = t.rig.store.get_setting("kaipoke_wait:" + t.sid)["job_id"]
    assert left == (None if with_job else JOB)  # --job つきで読めたら、確かめ終わり


def stop(t):
    r = t.pub.post(f"/agent-relay/sessions/{t.sid}/stop", json={}, headers=H)
    assert r.status_code == 200


def _lines(t, word):
    return [e for e in t.rig.store.list_events(t.sid) if e["type"] == "error" and word in e["message"]]


def test_stop_button_during_the_backup_stops_the_send(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    real = t.rig.svc.backup_taker.take

    def slow(label):
        stop(t)
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    r = t.apply(p, code)
    assert r.status_code == 409 and "まだ何も送っていません" in r.json()["rk_error"] and not t.kp.robot
    assert not _lines(t, "止められません")


def test_stop_button_before_apply_kills_the_approval(t):
    p = send_plan()
    code = t.approve(p)
    stop(t)
    assert t.apply(p, code).status_code == 409 and not t.kp.robot


@pytest.mark.parametrize("when", ["while", "after"])
def test_stop_button_after_the_send_started_says_it_goes_on(t, monkeypatch, when):
    p = send_plan()
    code = t.approve(p)
    if when == "while":
        real = t.rig.svc.kaipoke.watching

        def watching(*a):
            stop(t)
            return real(*a)
        monkeypatch.setattr(t.rig.svc.kaipoke, "watching", watching)
    assert t.apply(p, code).status_code == 200
    if when == "after":
        stop(t)
    (line,) = _lines(t, "止められません")
    assert line["level"] == "warn" and ev.validate(line) == []
    t.kp.job = {"id": JOB, "status": "completed", "params": {"op": "apply", "sheet_id": OLD}}
    t.pub.portal.call(t.rig.svc.sweep)
    stop(t)
    assert len(_lines(t, "止められません")) == 1  # 終わった後は言わない


def test_refusal_before_an_import_says_nothing_was_written(t, monkeypatch):
    from rk.ops.kaipoke_import import build_import_op
    o = build_import_op(WEEK, {"job_id": JOB, "preview": PREVIEW}, "2026-10-12T12:00:00+09:00")
    p = {"kind": "kaipoke-import", "title": "取り込む", "target": {"week_start": WEEK}, "summary": ["6 件"],
         "ops": [{**o, "label": "6 件"}], "checks": [], "warnings": []}
    monkeypatch.setattr(load_all().get("kaipoke-import"), "clock", t.rig.clock, raising=False)
    code = t.approve(p)
    real = t.rig.svc.backup_taker.take

    def slow(label):
        t.say("やっぱりやめて")
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    r = t.apply(p, code)
    assert r.status_code == 409 and "まだ何も書いていません" in r.json()["rk_error"] and "送って" not in r.json()["rk_error"]


VOID = "前の了承は使えなくなりました"


def test_reading_the_stopped_send_without_a_record_still_counts_as_checked(t):
    """待ちの記録が無いまま --job つきで読めたら、見回りがその送信のカードをもう一度出さない。"""
    a = send_plan("A")
    assert t.apply(a, t.approve(a)).json()["ok"]
    t.kp.job = stopped_job()
    assert t.rig.store.get_setting("kaipoke_wait:" + t.sid) is None
    p = build_read_plan("diff", WEEK, JOB)
    assert t.apply(p, t.approve(p)).status_code == 200
    t.pub.portal.call(t.rig.svc.sweep)
    assert not t.cards()


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
@pytest.mark.parametrize("card,kept", [("open", True), ("connected", False), (None, False)])
def test_wait_keeps_the_approval_only_while_the_card_is_open(t, card, kept):
    q = _question(t)
    p = send_plan()
    code = t.approve(p)
    if card:
        t.kp.blocked = True
        t.apply(p, code)
    if card == "connected":
        t.kp.blocked = False
        t.check()
    r = t.pub.post(f"/agent-relay/sessions/{t.sid}/answers", json={"question_id": q, "choice": "待つ"}, headers=H)
    assert r.status_code == 200
    assert (t.rig.store.get_approval(code)["decision"] == "approve") is kept
    assert len(_lines(t, VOID)) == (0 if kept else 1)


@pytest.mark.parametrize("card", [True, False])
def test_voided_approval_is_told_once(t, card):
    p = send_plan()
    code = t.approve(p)
    if card:
        t.kp.blocked = True
        t.apply(p, code)
    assert not _lines(t, VOID)
    t.say("少し待って")
    (line,) = _lines(t, VOID)
    assert line["message"] == "前の了承は使えなくなりました。続けるときは、もう一度了承してください"
    assert line["level"] == "warn" and ev.validate(line) == []
    t.say("やっぱり別の件")
    stop(t)
    assert t.apply(p, code).status_code == 409
    assert len(_lines(t, VOID)) == 1
    t.kp.blocked = False
    t.approve(send_plan("つぎ"))
    t.say("やめて")
    assert len(_lines(t, VOID)) == 2  # 別の番号なら、また伝える


def test_nothing_is_told_when_there_was_no_live_approval(t):
    t.say("こんにちは")
    p = send_plan()
    t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok)  # 了承の前
    t.say("ちょっと質問")
    assert t.apply(p, t.approve(p)).status_code == 200  # 使い終わった番号
    t.say("ありがとう")
    t.approve(send_plan("つぎ"))
    t.rig.clock.advance(minutes=61)  # 期限が切れていた番号
    t.say("おはよう")
    assert not _lines(t, VOID)


def test_a_superseded_plan_is_not_told_again(t):
    t.approve(send_plan("A"))
    t.cp.post("/rk/plans", json={"plan": send_plan("B")}, headers=t.tok)  # A は前の案になった
    t.say("質問です")
    assert not _lines(t, VOID)


def test_voided_second_read_is_told_once(t):
    _stop_reading(t)
    t.say("読まなくていいです")
    t.say("別の件")
    assert len(_lines(t, VOID)) == 1


def test_refusal_during_the_backup_is_told_once(t, monkeypatch):
    p = send_plan()
    code = t.approve(p)
    real = t.rig.svc.backup_taker.take

    def slow(label):
        t.say("やっぱりやめて")
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    assert t.apply(p, code).status_code == 409
    t.say("別の件")
    assert len(_lines(t, VOID)) == 1


def test_cancel_card_already_says_it(t):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    assert cancel(t).status_code == 200
    t.say("別の件")
    assert t.rig.store.get_approval(code)["decision"] != "approve" and not _lines(t, VOID)


def test_waiting_too_long_tells_the_approval_is_gone(t):
    _stop_reading(t)
    t.kp.blocked = True
    t.rig.clock.advance(minutes=61)
    t.pub.portal.call(t.rig.svc.kaipoke.check)
    assert t.cards()[-1]["state"] == "expired" and len(_lines(t, VOID)) == 1


@pytest.mark.parametrize("how", ["read", "recheck"])
def test_stop_button_while_reading_says_nothing_changes(t, monkeypatch, how):
    if how == "recheck":
        a = send_plan("A")
        t.apply(a, t.approve(a))
        t.kp.blocked, t.kp.job = True, stopped_job()
        t.wait(job_id=JOB)
        t.kp.blocked = False
        t.check()
        t.rig.store.set_setting("kaipoke_jobs:" + t.sid, [])
    p = build_read_plan("diff", WEEK)
    code = None if how == "recheck" else t.approve(p)
    real = t.rig.svc.kaipoke._robot_api

    def api():
        stop(t)
        return real()
    monkeypatch.setattr(t.rig.svc.kaipoke, "_robot_api", api)
    r = t.recheck() if how == "recheck" else t.apply(p, code)
    assert r.status_code == 200, r.text
    text = "カイポケの読み取りは、もう始まっています。らく助の予定も、カイポケの予定も変わりません"
    (line,) = _lines(t, "読み取りは")
    assert line["message"] == text and line["level"] == "warn"
    assert not _lines(t, "止められません") and not _lines(t, VOID)
    stop(t)
    assert len(_lines(t, "読み取りは")) == 1  # 読み終わった後は言わない


def test_reading_a_checked_send_again_forgets_it_too(t):
    """確かめ終わった送信をもう一度 --job つきで読んで止まっても、読み終えたら「前のシートは…」を残さない。"""
    a = send_plan("A")
    assert t.apply(a, t.approve(a)).json()["ok"]
    t.kp.job = stopped_job()
    p = build_read_plan("diff", WEEK, JOB)
    assert t.apply(p, t.approve(p)).status_code == 200
    p = build_read_plan("diff", WEEK, JOB)
    code = t.approve(p)
    t.kp.blocked = True
    assert t.apply(p, code).status_code == 503
    t.kp.blocked = False
    t.check()
    assert t.apply(p, code).status_code == 200
    rec = t.rig.store.get_setting("kaipoke_wait:" + t.sid)
    assert rec["job_id"] is None and rec["done"] == [JOB]


@pytest.mark.parametrize("live", [True, False])
def test_cancel_at_the_moment_of_connecting_tells_it(t, live):
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    t.apply(p, code)
    t.kp.blocked = False
    t.check()  # つながって、カードは「つながりました」になった
    if not live:
        assert t.apply(p, code).status_code == 200
    assert cancel(t).status_code == 200
    assert len(_lines(t, VOID)) == (1 if live else 0)


@pytest.mark.parametrize("how", ["say", "expired"])
def test_second_read_replaced_by_a_new_plan_is_not_told(t, how):
    _stop_reading(t)
    t.cp.post("/rk/plans", json={"plan": send_plan("つぎ")}, headers=t.tok)  # 読む案は前の案になった
    if how == "say":
        t.say("別の件")
    else:
        t.kp.blocked = True
        t.rig.clock.advance(minutes=61)
        t.pub.portal.call(t.rig.svc.kaipoke.check)
        assert t.cards()[-1]["state"] == "expired"
    assert not _lines(t, VOID)


def _broken(t, monkeypatch, name, when, times=99):
    """store の書き込みを、when に当たるときだけ times 回こわす。"""
    real, left = getattr(t.rig.store, name), [times]

    def call(*a, **k):
        if when(*a, **k) and left[0] > 0:
            left[0] -= 1
            raise OSError("DB に書けない")
        return real(*a, **k)
    monkeypatch.setattr(t.rig.store, name, call)
    return left


def _stops(t, monkeypatch):
    """AI の係に「止めて」が届いた回数（印は止まった後に戻るので、呼ばれたことを数える）。"""
    runner, calls = t.rig.runners[-1], []
    real = runner.stop

    async def spy():
        calls.append(1)
        await real()
    monkeypatch.setattr(runner, "stop", spy)
    return calls


NOT_WATCHED = "この送信は見張れません。どこまで送れたかは、カイポケ連携の画面で確かめてください"


@pytest.mark.parametrize("times,lines", [(1, 0), (2, 1)])
def test_failing_to_remember_the_send_does_not_break_the_result(t, monkeypatch, times, lines):
    p = send_plan()
    code = t.approve(p)
    left = _broken(t, monkeypatch, "set_setting", lambda key, *_: key.startswith("kaipoke_jobs:"), times)
    r = t.apply(p, code)
    assert r.status_code == 200 and r.json()["ok"] and left[0] == 0
    got = _lines(t, "見張れません")
    assert [e["message"] for e in got] == [NOT_WATCHED] * lines and all(ev.validate(e) == [] for e in got)
    jobs = t.rig.store.get_setting("kaipoke_jobs:" + t.sid) or []
    assert [j["job_id"] for j in jobs] == ([] if lines else [JOB])


def test_failing_to_tell_it_too_only_logs(t, monkeypatch, caplog):
    p = send_plan()
    code = t.approve(p)
    _broken(t, monkeypatch, "set_setting", lambda key, *_: key.startswith("kaipoke_jobs:"))
    _broken(t, monkeypatch, "append_event", lambda sid, turn, e: "見張れません" in str(e.get("message")))
    r = t.apply(p, code)
    assert r.status_code == 200 and r.json()["ok"]
    assert JOB in caplog.text


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)  # AI がまだ動いている（質問の答え待ち）
@pytest.mark.parametrize("name,when", [
    ("set_setting", lambda key, *_: key.startswith("kaipoke_wait:")),
    ("replace_open_approvals", lambda *_: True),
])
def test_stop_goes_on_when_the_approval_cannot_be_voided(t, monkeypatch, name, when):
    """番号の無効化に失敗しても AI は止め、始まる前の送信も止める。新しい了承で解ける。"""
    _question(t)
    calls = _stops(t, monkeypatch)
    p = send_plan()
    code = t.approve(p)
    real = t.rig.svc.backup_taker.take

    def slow(label):
        with monkeypatch.context() as m:
            _broken(t, m, name, when)
            t.pub.post(f"/agent-relay/sessions/{t.sid}/stop", json={}, headers=H)
        return real(label)
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", slow)
    r = t.apply(p, code)
    assert r.status_code == 409 and "まだ何も送っていません" in r.json()["rk_error"] and not t.kp.robot
    assert calls == [1]
    monkeypatch.setattr(t.rig.svc.backup_taker, "take", real)
    p = send_plan("つぎ")
    assert t.apply(p, t.approve(p)).status_code == 200


def test_unvoided_approval_cannot_start_after_the_stop(t, monkeypatch):
    p, r = send_plan(), build_read_plan("diff", WEEK)
    for x in (p, r):
        code = t.approve(x)
        with monkeypatch.context() as m:
            _broken(t, m, "set_setting", lambda key, *_: key.startswith("kaipoke_wait:"))
            stop(t)
        assert t.rig.store.get_approval(code)["decision"] == "approve"
        assert t.apply(x, code).status_code == 409 and not t.kp.robot
    v = t.cp.post("/rk/plans", json={"plan": p}, headers=t.tok).json()["version"]
    assert t.pub.post(f"/agent-relay/sessions/{t.sid}/plans/{v}/approve", json={}, headers=H).status_code == 200
    assert t.apply(p, t.rig.sent_code(t.sid)).status_code == 200


@pytest.mark.parametrize("t", ["claude_ask_then_tool.jsonl"], indirect=True)
def test_runner_stops_even_when_stop_pressed_raises(t, monkeypatch):
    _question(t)
    calls = _stops(t, monkeypatch)

    def boom(*a):
        raise OSError("DB に書けない")
    monkeypatch.setattr(t.rig.svc.kaipoke, "stop_pressed", boom)
    with pytest.raises(OSError):
        t.pub.post(f"/agent-relay/sessions/{t.sid}/stop", json={}, headers=H)
    assert calls == [1]


def test_connecting_after_an_unsaved_stop_does_not_tell_the_ai_to_go_on(t, monkeypatch):
    """待っている間の［止める］が DB に残らなくても、つながった後に「続きを始めて」と伝えない。"""
    p = send_plan()
    code = t.approve(p)
    t.kp.blocked = True
    assert t.apply(p, code).status_code != 200 and t.cards()
    with monkeypatch.context() as m:
        _broken(t, m, "set_setting", lambda key, *_: key.startswith("kaipoke_wait:"))
        stop(t)
    t.kp.blocked = False
    t.check()
    told = t.told()[-1]
    assert code not in told and "続きを始めてください" not in told and "もう一度 rk plan submit" in told
