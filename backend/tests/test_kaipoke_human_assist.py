"""管理者が確認画面を自分で通す中継 (kaipoke-human-check-design-2026-12-26 案 B)。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.middleware import audit
from app.models.audit_log import AuditLog
from app.models.notification import Notification
from app.models.user import User
from app.services import kaipoke_client as kc
from app.services.kaipoke.human_assist import parse_assist, parse_hold
from app.services.kaipoke.human_check import parse_human_check
from tests.test_kaipoke_smart_inbound import _bearer

BASE = "/api/v1/integrations"
ASSIST = f"{BASE}/human-check/assist"
RPA = "/api/human-check/assist"
JPEG = b"\xff\xd8\xff-sample-frame"
SCREEN = {"Sec-Fetch-Site": "same-origin"}


class Rpa:
    """取り決めどおりに答える作り物 (外へは出ない)。"""

    def __init__(self) -> None:
        self.state = "waiting_human"
        self.reason: str | None = None
        self.frame_headers = {"X-Frame-Seq": "7"}
        self.status: dict[str, Any] = {"current_task": {"running": False}}
        self.replies: dict[str, httpx.Response] = {}
        self.calls: list[tuple[str, str, Any]] = []

    def handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append((req.method, path, json.loads(req.content) if req.content else None))
        if path in self.replies:
            return self.replies[path]
        if path == "/api/status":
            return httpx.Response(200, json=self.status)
        if path == f"{RPA}/start":
            return httpx.Response(202, json={"assist_id": "a-1", "state": "starting"})
        if path == f"{RPA}/a-1/frame":
            headers = {"content-type": "image/jpeg", **self.frame_headers}
            return httpx.Response(200, content=JPEG, headers=headers)
        if path == f"{RPA}/a-1":
            expires = datetime.now(UTC) + timedelta(seconds=200)
            return httpx.Response(
                200,
                json={
                    "state": self.state,
                    "reason": self.reason,
                    "expires_at": expires.isoformat(),
                    "width": 1280,
                    "height": 720,
                    "frame_seq": 3,
                    "not_in_contract": 1,
                },
            )
        if path == f"{RPA}/a-1/cancel":
            # 先に終わっていれば、その状態のまま返る (RPA が 1 つに決める)。
            if self.state in ("starting", "waiting_human"):
                self.state = "cancelled"
            return httpx.Response(200, json={"success": True, "state": self.state})
        if path == f"{RPA}/a-1/input":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"status": "no_result"})

    def paths(self) -> list[str]:
        return [p for _, p, _ in self.calls]


@pytest.fixture
def rpa():
    r = Rpa()
    kc.set_test_client(
        kc.KaipokeClient(
            base_url="http://rpa.test",
            token="t",
            client=httpx.AsyncClient(transport=httpx.MockTransport(r.handle)),
        )
    )
    try:
        yield r
    finally:
        kc.set_test_client(None)


async def _user(db, name: str, role: str = "admin") -> dict[str, str]:
    user = User(email=f"{name}@example.com", password_hash="x", role=role)
    db.add(user)
    await db.commit()
    return {**_bearer(user), **SCREEN}


async def _start(client, headers) -> None:
    res = await client.post(f"{ASSIST}/start", headers=headers)
    assert res.status_code == 202, res.text
    assert res.json()["assistId"] == "a-1" and res.json()["state"] == "starting"


async def _audit(db) -> list[AuditLog]:
    return list(
        (
            await db.scalars(
                select(AuditLog)
                .where(AuditLog.target_table == "kaipoke_human_assist")
                .order_by(AuditLog.id)
            )
        ).all()
    )


# --- 中継 ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_relay_start_status_frame_input(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _start(client, me)

    res = await client.get(f"{ASSIST}/a-1", headers=me)
    body = res.json()
    assert (body["state"], body["width"], body["height"]) == ("waiting_human", 1280, 720)
    assert 190 <= body["remainingSec"] <= 200
    assert res.headers["cache-control"] == "no-store"

    frame = await client.get(f"{ASSIST}/a-1/frame", headers=me)
    assert frame.content == JPEG
    assert frame.headers["content-type"] == "image/jpeg"
    assert frame.headers["cache-control"] == "no-store"
    assert frame.headers["x-frame-seq"] == "7"
    for odd in ({}, {"X-Frame-Seq": "x"}):
        rpa.frame_headers = odd
        frame = await client.get(f"{ASSIST}/a-1/frame", headers=me)
        assert frame.content == JPEG and "x-frame-seq" not in frame.headers

    inputs = [
        {"type": "click", "x": 10, "y": 20, "frame_seq": 7},
        {"type": "drag", "points": [[1, 2]] * 200, "frame_seq": 0},
        {"type": "text", "text": "ab"},
        {"type": "key", "key": "Enter"},
    ]
    for one in inputs:
        res = await client.post(f"{ASSIST}/a-1/input", json=one, headers=me)
        assert res.status_code == 204, res.text
    assert [b for _, p, b in rpa.calls if p.endswith("/input")] == inputs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {"type": "click", "x": -1, "y": 0},
        {"type": "click", "x": 1},
        {"type": "drag", "points": [[1, 2]]},
        {"type": "drag", "points": [[1, 2]] * 201},
        {"type": "text", "text": ""},
        {"type": "key", "key": "F12"},
        {"type": "eval", "text": "x"},
        {"type": "click", "x": 1, "y": 1, "extra": 1},
    ],
)
async def test_odd_input_is_not_relayed(client, db, rpa, bad) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    res = await client.post(f"{ASSIST}/a-1/input", json=bad, headers=me)
    assert res.status_code == 422
    assert not any(p.endswith("/input") for p in rpa.paths())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "code", "text"),
    [
        (httpx.Response(404, json={"error": "x"}), 404, "使えません"),
        (httpx.Response(409, json={"error": "ほかの人が確認中です"}), 409, "ほかの人が確認中です"),
        (httpx.Response(409, json={}), 409, "ほかの人が確認を通しているか"),
        (httpx.Response(429, json={"error": "30 分休みます"}), 429, "30 分休みます"),
        (httpx.Response(500, json={"error": "x"}), 502, "やり取りできません"),
    ],
)
async def test_start_refusals_carry_the_reason(client, db, rpa, reply, code, text) -> None:
    rpa.replies[f"{RPA}/start"] = reply
    me = await _user(db, "me")
    res = await client.post(f"{ASSIST}/start", headers=me)
    assert res.status_code == code and text in res.json()["detail"], res.text
    assert rpa.paths() == [f"{RPA}/start"]  # やり直さない
    assert await _audit(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("rpa_code", "code"), [(500, 502), (400, 400), (404, 404)])
async def test_input_is_sent_once_even_when_refused(client, db, rpa, rpa_code, code) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.replies[f"{RPA}/a-1/input"] = httpx.Response(rpa_code, json={})
    res = await client.post(
        f"{ASSIST}/a-1/input", json={"type": "click", "x": 1, "y": 1}, headers=me
    )
    assert res.status_code == code
    assert rpa.paths().count(f"{RPA}/a-1/input") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("画面が変わりました。もう一度押してください", None),
        ("確認画面を操作できませんでした（TimeoutError）", "確認画面を操作できませんでした"),
        (None, "確認画面が変わったため、操作を渡せませんでした"),
    ],
)
async def test_input_conflict_carries_the_reason(client, db, rpa, given, shown) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.replies[f"{RPA}/a-1/input"] = httpx.Response(409, json={"error": given})
    res = await client.post(f"{ASSIST}/a-1/input", json={"type": "key", "key": "Tab"}, headers=me)
    assert res.status_code == 409 and res.json()["detail"] == (shown or given)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (httpx.Response(409, json={"error": "x"}), 409),
        (httpx.Response(200, text="<html>", headers={"content-type": "text/html"}), 502),
    ],
)
async def test_frame_that_is_not_a_picture_is_not_passed(client, db, rpa, reply, code) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.replies[f"{RPA}/a-1/frame"] = reply
    res = await client.get(f"{ASSIST}/a-1/frame", headers=me)
    assert res.status_code == code and b"<html>" not in res.content


# --- だれが使えるか ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_staff_cannot_use_it(client, db, rpa) -> None:
    staff = await _user(db, "staff", role="staff")
    assert (await client.post(f"{ASSIST}/start", headers=staff)).status_code == 403
    assert (await client.get(f"{ASSIST}/a-1/frame", headers=staff)).status_code == 403
    assert rpa.calls == []


@pytest.mark.asyncio
async def test_only_the_person_who_started_can_see_and_operate(client, db, rpa) -> None:
    await _start(client, await _user(db, "me"))
    rpa.calls.clear()
    other = await _user(db, "other")
    for res in (
        await client.get(f"{ASSIST}/a-1", headers=other),
        await client.get(f"{ASSIST}/a-1/frame", headers=other),
        await client.post(
            f"{ASSIST}/a-1/input", json={"type": "click", "x": 1, "y": 1}, headers=other
        ),
        await client.post(f"{ASSIST}/a-1/cancel", headers=other),
    ):
        assert res.status_code == 403 and "本人だけ" in res.json()["detail"]
    assert rpa.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool",
    [
        {"Sec-Fetch-Site": ""},
        {"Sec-Fetch-Site": "cross-site"},
        {"User-Agent": "rakusuke-rk/1.0"},
    ],
)
async def test_tools_cannot_start_or_operate(client, db, rpa, tool) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.calls.clear()
    headers = {**me, **tool}
    click = {"type": "click", "x": 1, "y": 1}
    for res in (
        await client.post(f"{ASSIST}/start", headers=headers),
        await client.get(f"{ASSIST}/a-1/frame", headers=headers),
        await client.post(f"{ASSIST}/a-1/input", json=click, headers=headers),
    ):
        assert res.status_code == 403 and "ご自身で操作" in res.json()["detail"]
    assert rpa.calls == []


# --- 監査 ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_keeps_who_started_and_passed_only(client, db, rpa, monkeypatch) -> None:
    saved: list[dict[str, Any]] = []

    async def keep(payload: dict[str, Any]) -> None:
        saved.append(payload)

    monkeypatch.setattr(audit, "_persist_async", keep)
    me = await _user(db, "me")
    await _start(client, me)
    for one in ({"type": "text", "text": "himitsu"}, {"type": "click", "x": 4321, "y": 1234}):
        await client.post(f"{ASSIST}/a-1/input", json=one, headers=me)
    rpa.state = "passed"
    for _ in range(3):
        await client.get(f"{ASSIST}/a-1", headers=me)
    await client.post(f"{ASSIST}/a-1/cancel", headers=me)
    await asyncio.sleep(0)

    rows = await _audit(db)
    assert [(r.action, r.after) for r in rows] == [
        ("kaipoke_assist_start", None),
        ("kaipoke_assist_passed", {"state": "passed"}),
    ]
    assert all(r.actor_user_id and r.request_body is None for r in rows)
    # 監査の middleware: 渡した操作は 1 行も残さず、始めた・やめたも本文は残さない。
    assert [p["path"].rsplit("/", 1)[-1] for p in saved] == ["start", "cancel"]
    assert all(p["request_body"] == {"_omitted": True} for p in saved)
    assert not any(w in repr(saved) for w in ("himitsu", "4321", "1234"))


@pytest.mark.asyncio
async def test_cancel_is_relayed_and_recorded_once(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    res = await client.post(f"{ASSIST}/a-1/cancel", headers=me)
    assert res.json()["state"] == "cancelled"
    assert f"{RPA}/a-1/cancel" in rpa.paths()
    assert [r.action for r in await _audit(db)] == ["kaipoke_assist_start", "kaipoke_assist_cancel"]


@pytest.mark.asyncio
async def test_cancel_that_lost_the_race_says_passed(client, db, rpa) -> None:
    """やめると通るが重なったら、RPA が決めた方だけを返し、記録も 1 行だけ。"""
    me = await _user(db, "me")
    await _start(client, me)
    rpa.state = "passed"
    res = await client.post(f"{ASSIST}/a-1/cancel", headers=me)
    await client.get(f"{ASSIST}/a-1", headers=me)
    assert res.json()["state"] == "passed"
    assert [r.action for r in await _audit(db)] == ["kaipoke_assist_start", "kaipoke_assist_passed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rollback_fails", [False, True])
async def test_start_that_cannot_be_recorded_is_cancelled(
    client, db, rpa, monkeypatch, rollback_fails
) -> None:
    from app.api.v1 import kaipoke_assist

    me = await _user(db, "me")

    async def broken(*_a, **_k):
        if rollback_fails:
            monkeypatch.setattr(db, "rollback", down)
        raise RuntimeError("db")

    async def down():
        monkeypatch.undo()
        assert rpa.paths() == [f"{RPA}/start", f"{RPA}/a-1/cancel"]  # 先に「やめる」を送っている
        raise RuntimeError("db is gone")

    monkeypatch.setattr(kaipoke_assist, "record", broken)
    res = await client.post(f"{ASSIST}/start", headers=me)
    assert res.status_code == 502 and "記録を残せなかった" in res.json()["detail"]
    assert rpa.paths() == [f"{RPA}/start", f"{RPA}/a-1/cancel"]


@pytest.mark.asyncio
async def test_refused_input_is_audited_without_the_body(client, db, rpa, monkeypatch) -> None:
    saved: list[dict[str, Any]] = []

    async def keep(payload: dict[str, Any]) -> None:
        saved.append(payload)

    monkeypatch.setattr(audit, "_persist_async", keep)
    me, other = await _user(db, "me"), await _user(db, "other")
    await _start(client, me)
    saved.clear()
    body = {"type": "text", "text": "himitsu"}
    click = {"type": "click", "x": 4321, "y": 1234}
    await client.post(f"{ASSIST}/a-1/input", json=body, headers=me)  # 渡せた分は残さない
    tool = {**me, "User-Agent": "rakusuke-rk/1.0"}
    assert (await client.post(f"{ASSIST}/a-1/input", json=body, headers=other)).status_code == 403
    assert (await client.post(f"{ASSIST}/a-1/input", json=click, headers=tool)).status_code == 403
    await asyncio.sleep(0)
    assert [(p["status_code"], p["request_body"]) for p in saved] == [(403, {"_omitted": True})] * 2
    assert all(p["actor_user_id"] for p in saved)
    assert not any(w in repr(saved) for w in ("himitsu", "4321", "1234"))


# --- 状態を画面へ・切れたときのベル ---------------------------------------------------------


@pytest.mark.asyncio
async def test_live_carries_assist_and_hold(client, db, rpa) -> None:
    me = await _user(db, "me")
    live = (await client.get(f"{BASE}/live", headers=me)).json()
    assert live["humanAssist"] == {"enabled": False, "active": False}
    assert live["sessionHold"] == {"held": False, "since": None}

    rpa.status |= {
        "human_assist": {"enabled": True, "active": True},
        "session_hold": {"held": True, "since": "2026-12-26T14:05:00+09:00", "lost_at": None},
    }
    live = (await client.get(f"{BASE}/live", headers=me)).json()
    assert live["humanAssist"] == {"enabled": True, "active": True}
    assert live["sessionHold"]["held"] is True
    assert live["sessionHold"]["since"].startswith("2026-12-26T14:05:00")

    rpa.replies["/api/status"] = httpx.Response(500, json={})
    live = (await client.get(f"{BASE}/live", headers=me)).json()
    assert live["reachable"] is False and live["humanAssist"]["enabled"] is False


@pytest.mark.parametrize("raw", [None, {}, {"human_assist": 1, "session_hold": "x"}, []])
def test_unknown_shapes_are_unavailable(raw) -> None:
    assert parse_assist(raw).enabled is False
    assert parse_hold(raw).held is False and parse_hold(raw).lost_at is None


async def _patrol(client, db, rpa, headers, **status: Any) -> int:
    """見回りを 1 回。いま届いている「切れた」の知らせの数を返す。"""
    rpa.status = {
        "current_task": {"running": False},
        "human_check": {"blocked": True, "since": None},
        "human_assist": {"enabled": True, "active": False},
        "session_hold": {"held": False, "since": None, "lost_at": None},
        **status,
    }
    res = await client.post(f"{BASE}/reconcile-jobs", headers=headers)
    assert res.status_code == 200, res.text
    rows = await db.scalars(select(Notification).where(Notification.type == "kaipoke_hold_lost"))
    return len(rows.all())


def _lost(minutes: int) -> dict[str, Any]:
    at = datetime.now(UTC) + timedelta(minutes=minutes)
    return {"held": False, "since": None, "lost_at": at.isoformat()}


@pytest.mark.asyncio
async def test_bell_rings_once_per_lost_connection(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _user(db, "other")
    await _user(db, "staff", role="staff")
    held = {"held": True, "since": None, "lost_at": None}
    first = _lost(-1)

    # 保ったことがない停止・つながっている間・通し直している間・使えない RPA では知らせない。
    assert await _patrol(client, db, rpa, me) == 0
    assert (
        await _patrol(client, db, rpa, me, human_check={"blocked": False}, session_hold=held) == 0
    )
    busy = {"enabled": True, "active": True}
    assert await _patrol(client, db, rpa, me, session_hold=first, human_assist=busy) == 0
    assert await _patrol(client, db, rpa, me, session_hold=first, human_assist=None) == 0
    # 切れたら管理者 2 人に 1 通ずつ。何度見回っても増えない。
    for _ in range(3):
        assert await _patrol(client, db, rpa, me, session_hold=first) == 2
    # つなぎ直した後に、また切れたら、もう 1 回。
    assert await _patrol(client, db, rpa, me, session_hold=held) == 2
    second = _lost(5)
    for _ in range(2):
        assert await _patrol(client, db, rpa, me, session_hold=second) == 4
    note = await db.scalar(select(Notification).where(Notification.type == "kaipoke_hold_lost"))
    assert note.title == "カイポケとのつながりが切れました。確認を通してつないでください"


async def _passed(db) -> list[AuditLog]:
    return [r for r in await _audit(db) if r.action == "kaipoke_assist_passed"]


@pytest.mark.asyncio
async def test_patrol_fills_a_missing_passed_record_once(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    start = (await _audit(db))[0]
    since = datetime.now(UTC) - timedelta(minutes=5)
    start.created_at = since - timedelta(minutes=1)
    await db.commit()
    working = {"human_check": {"blocked": False}}

    fresh = {"held": True, "since": datetime.now(UTC).isoformat()}
    await _patrol(client, db, rpa, me, session_hold=fresh, **working)
    assert await _passed(db) == []  # つながったばかりは、画面からの記録を待つ
    held = {"held": True, "since": since.isoformat()}
    for _ in range(3):
        await _patrol(client, db, rpa, me, session_hold=held, **working)
    (row,) = await _passed(db)
    assert (row.target_id, row.actor_user_id) == ("a-1", start.actor_user_id)
    assert row.after == {"state": "passed", "filled": True}
    # 補った記録も「前は保っていた」印になる (再起動のベル)。
    assert await _patrol(client, db, rpa, me) == 1


@pytest.mark.asyncio
async def test_patrol_does_not_guess_who_passed(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    await client.post(f"{ASSIST}/a-1/cancel", headers=me)  # やめた回は「通した人」にしない
    held = {"held": True, "since": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()}
    for _ in range(2):
        await _patrol(client, db, rpa, me, session_hold=held, human_check={"blocked": False})
    (row,) = await _passed(db)
    assert row.actor_user_id is None and row.target_id.startswith("hold ")


@pytest.mark.asyncio
async def test_stop_says_not_connected_when_the_login_was_lost(client, db, rpa) -> None:
    me = await _user(db, "me")
    lost = {"held": False, "lost_at": None, "lost_reason": "restarted"}
    await _patrol(client, db, rpa, me, session_hold=lost)
    live = (await client.get(f"{BASE}/live", headers=me)).json()
    assert live["humanCheck"]["blocked"] is True and live["humanCheck"]["lost"] is True
    assert parse_human_check(rpa.status).message.startswith("カイポケとつながっていないため")
    # 旗が切のとき・確認画面で止まったときは、今までの文。
    for other in (
        {"human_assist": {"enabled": False}},
        {"session_hold": {"held": False}},
        {"session_hold": {"held": False, "lost_reason": "human_check"}},
    ):
        state = parse_human_check({**rpa.status, **other})
        assert state.blocked and not state.lost and "確認画面が出たため" in state.message


@pytest.mark.asyncio
async def test_bell_rings_once_when_the_rpa_restarted(client, db, rpa) -> None:
    """再起動で lost_at が消えても、最後に通った記録から 1 回だけ知らせる。"""
    me = await _user(db, "me")
    await _start(client, me)
    rpa.state = "passed"
    await client.get(f"{ASSIST}/a-1", headers=me)
    passed = await db.scalar(select(AuditLog).where(AuditLog.action == "kaipoke_assist_passed"))
    passed.created_at = datetime.now(UTC) - timedelta(hours=2)
    await db.commit()
    for _ in range(3):
        assert await _patrol(client, db, rpa, me) == 1


@pytest.mark.asyncio
async def test_bell_does_not_ring_twice_when_restarted_after_a_loss(client, db, rpa) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.state = "passed"
    await client.get(f"{ASSIST}/a-1", headers=me)
    passed = await db.scalar(select(AuditLog).where(AuditLog.action == "kaipoke_assist_passed"))
    passed.created_at = datetime.now(UTC) - timedelta(hours=2)
    await db.commit()
    assert await _patrol(client, db, rpa, me, session_hold=_lost(-1)) == 1
    assert await _patrol(client, db, rpa, me) == 1  # その後の再起動


# --- 始めるとき・通らなかった理由 -----------------------------------------------------------


@pytest.mark.asyncio
async def test_start_uses_the_saved_credentials(client, db, rpa, monkeypatch) -> None:
    from app.api.v1 import kaipoke_assist

    saved = {"corp_id": "c", "user_id": "u", "password": "p"}

    async def payload(_db):
        return saved

    monkeypatch.setattr(kaipoke_assist, "get_credentials_payload", payload)
    me = await _user(db, "me")
    res = await client.post(f"{ASSIST}/start", headers=me)
    assert rpa.calls[-1] == ("POST", f"{RPA}/start", {"credentials": saved})
    assert "password" not in res.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "text"),
    [
        ("login_rejected", "接続設定"),
        ("office_number_mismatch", "事業所番号"),
        ("office_number_unset", "保守の担当へ伝えて"),
        ("hold_check_failed", "今のつながり"),
        ("state_not_saved", "つながりを残せません"),
        ("login_failed", "ログインできません"),
        ("browser_lost", "途中で閉じました"),
        ("assist_timeout", "返事がありません"),
        ("shutdown", "途中で止まりました"),
        ("TimeoutError", "確認が通りませんでした"),
        (None, "通りません"),
    ],
)
async def test_failed_reason_is_japanese(client, db, rpa, code, text) -> None:
    me = await _user(db, "me")
    await _start(client, me)
    rpa.state, rpa.reason = "failed", code
    body = (await client.get(f"{ASSIST}/a-1", headers=me)).json()
    assert body["state"] == "failed" and text in body["reason"]
    assert [r.after for r in await _audit(db)] == [None, {"state": "failed"}]
