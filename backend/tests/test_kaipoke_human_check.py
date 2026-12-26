"""カイポケの確認画面で RPA が止まったとき (kaipoke-human-check-design-2026-12-26 段階 1)。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.models.kaipoke_job import KaipokeJob
from app.models.kaipoke_month_send import KaipokeMonthSend
from app.models.monthly_actual import MonthlyActualRun
from app.services import kaipoke_client as kc
from app.services.kaipoke import month_send as ms
from app.services.kaipoke import sources
from app.services.kaipoke.human_check import parse_human_check, read_human_check
from app.services.monthly_actual import service as svc
from tests.test_kaipoke_smart_inbound import _bearer, _make_admin
from tests.test_month_send import FakeSteps, _next_month

BASE = "/api/v1/integrations"
REASON = "確認の画面が出ました（試験の理由）"
BLOCKED = {"success": False, "error_code": "human_check", "error": REASON}


class Rpa:
    """HTTP の口を差し替えた本物の KaipokeClient を作る (外へは出ない)。"""

    def __init__(self) -> None:
        self.blocked = True
        self.known = True  # False = human_check の欄が無い古い RPA
        self.calls: list[str] = []
        self.replies: dict[str, httpx.Response] = {}
        self.client = kc.KaipokeClient(
            base_url="http://rpa.test",
            token="t",
            client=httpx.AsyncClient(transport=httpx.MockTransport(self._handle)),
        )

    def _handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append(path)
        if path in self.replies:
            return self.replies[path]
        if path == "/api/status":
            body: dict[str, Any] = {"current_task": {"running": False}}
            if self.known:
                body["human_check"] = {
                    "blocked": self.blocked,
                    "since": "2026-12-26T09:00:00+09:00" if self.blocked else None,
                }
            return httpx.Response(200, json=body)
        if path == "/api/human-check/clear":
            if not self.known:
                return httpx.Response(404, json={"error": "not found"})
            self.blocked = False
            return httpx.Response(200, json={"success": True})
        if req.method == "POST" and self.blocked:
            return httpx.Response(503, json=BLOCKED)
        return httpx.Response(200, json={"status": "no_result"})

    @property
    def work(self) -> list[str]:
        """状態を読む以外の POST の口 (カイポケへ行くもの)。"""
        return [c for c in self.calls if c != "/api/status" and not c.endswith("/result")]


@pytest.fixture
def rpa():
    r = Rpa()
    kc.set_test_client(r.client)
    try:
        yield r
    finally:
        kc.set_test_client(None)


# --- RPA の応答の読み方 ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_503_is_the_japanese_reason_and_not_retried(rpa) -> None:
    with pytest.raises(kc.KaipokeHumanCheckError) as err:
        await rpa.client.export({"month": "2026-12"})
    assert str(err.value) == REASON
    assert rpa.calls == ["/api/export"]  # 503 でもやり直さない


@pytest.mark.asyncio
async def test_sync_200_with_the_code_inside_result_also_raises(rpa) -> None:
    rpa.replies["/api/export"] = httpx.Response(200, json={"success": False, "result": BLOCKED})
    with pytest.raises(kc.KaipokeHumanCheckError, match="試験の理由"):
        await rpa.client.export({"month": "2026-12"})


@pytest.mark.asyncio
async def test_result_poll_returns_error_with_details_kept(rpa) -> None:
    rpa.replies["/api/apply/result"] = httpx.Response(
        200, json={"status": "error", "result": {**BLOCKED, "details": [{"status": "success"}]}}
    )
    got = await rpa.client.apply_result()
    assert (got["status"], got["error_code"], got["error"]) == ("error", "human_check", REASON)
    assert got["result"]["details"] == [{"status": "success"}]


@pytest.mark.asyncio
async def test_other_503_is_still_retried_and_generic(rpa) -> None:
    rpa.replies["/api/export"] = httpx.Response(503, json={"error": "x"})
    with pytest.raises(kc.KaipokeApiError) as err:
        await rpa.client.export({"month": "2026-12"})
    assert not isinstance(err.value, kc.KaipokeHumanCheckError)
    assert rpa.calls == ["/api/export"] * 2


@pytest.mark.parametrize(
    "raw", [None, {}, {"human_check": None}, {"human_check": True}, {"human_check": {"blocked": 1}}]
)
def test_unknown_shapes_are_not_blocked(raw) -> None:
    assert parse_human_check(raw).blocked is False


def test_unreadable_since_still_blocks() -> None:
    state = parse_human_check({"human_check": {"blocked": True, "since": None}})
    assert state.blocked is True and state.since is None


@pytest.mark.asyncio
async def test_unreachable_rpa_is_not_blocked(rpa) -> None:
    rpa.replies["/api/status"] = httpx.Response(500, json={})
    assert (await read_human_check(rpa.client)).blocked is False


# --- 画面へ渡す・解く ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_carries_the_state_and_clear_releases_it(client, db, rpa) -> None:
    admin = await _make_admin(db)
    live = (await client.get(f"{BASE}/live", headers=_bearer(admin))).json()
    assert live["humanCheck"]["blocked"] is True
    assert live["humanCheck"]["since"].startswith("2026-12-26T09:00:00")

    res = await client.post(f"{BASE}/human-check/clear", headers=_bearer(admin))
    assert res.status_code == 200, res.text
    live = (await client.get(f"{BASE}/live", headers=_bearer(admin))).json()
    assert live["humanCheck"] == {"blocked": False, "since": None, "lost": False}


@pytest.mark.asyncio
async def test_old_rpa_is_not_blocked_and_clear_explains(client, db, rpa) -> None:
    rpa.known = False
    admin = await _make_admin(db)
    live = (await client.get(f"{BASE}/live", headers=_bearer(admin))).json()
    assert live["reachable"] is True and live["humanCheck"]["blocked"] is False
    res = await client.post(f"{BASE}/human-check/clear", headers=_bearer(admin))
    assert res.status_code == 502
    assert "停止を解く機能がありません" in res.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "code", "text"),
    [
        (httpx.Response(409, json={"error": "別のタスクが実行中です"}), 409, "まだ動いている"),
        (
            httpx.Response(409, json={"error": "x", "human_check": {"blocked": True}}),
            409,
            "確認を通してつなぐ",
        ),
        (httpx.Response(500, json={"error": "消せません"}), 502, "開発の担当"),
        (httpx.ConnectError("x"), 502, "つながらず"),
        (httpx.ReadTimeout("x"), 502, "解けたか分かりません"),
    ],
)
async def test_clear_failure_reasons_are_separate(client, db, reply, code, text) -> None:
    def handle(_req: httpx.Request) -> httpx.Response:
        if isinstance(reply, Exception):
            raise reply
        return reply

    kc.set_test_client(
        kc.KaipokeClient(
            base_url="http://rpa.test",
            token="t",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
    )
    try:
        admin = await _make_admin(db)
        res = await client.post(f"{BASE}/human-check/clear", headers=_bearer(admin))
    finally:
        kc.set_test_client(None)
    assert res.status_code == code and text in res.json()["detail"], res.text


@pytest.mark.asyncio
async def test_clear_is_admin_only(client, db, rpa) -> None:
    from app.models.user import User

    user = User(email="hc-staff@example.com", password_hash="x", role="staff")
    db.add(user)
    await db.commit()
    res = await client.post(f"{BASE}/human-check/clear", headers=_bearer(user))
    assert res.status_code == 403
    assert rpa.calls == []


# --- 止まっている間は始めない ---------------------------------------------------------


@pytest.mark.asyncio
async def test_start_endpoints_refuse_without_touching_kaipoke(client, db, rpa) -> None:
    admin = await _make_admin(db)
    month = _next_month()
    week = {"weekStart": "2026-07-06"}
    posts: list[tuple[str, dict[str, Any]]] = [
        (f"{BASE}/export", {"month": month}),
        (f"{BASE}/expand", {"month": month}),
        (f"{BASE}/diff-local", {"month": month}),
        (f"{BASE}/apply", {"sheetId": str(uuid.uuid4()), "dryRun": False}),
        (f"{BASE}/smart-inbound-preview", week),
        (f"{BASE}/smart-inbound-preview/start", week),
        (f"{BASE}/events-inbound-preview/start", week),
        (f"{BASE}/events-outbound-apply/start", week),
        (f"{BASE}/month-send/start", {"month": month, "mode": "tonight"}),
        ("/api/v1/monthly-actual/2026-11/refresh", {}),
        ("/api/v1/monthly-actual/2026-11/apply", {"dry_run": True}),
        ("/api/v1/monthly-actual/2026-11/schedule", {}),
    ]
    for url, body in posts:
        res = await client.post(url, json=body, headers=_bearer(admin))
        assert res.status_code == 503, (url, res.status_code, res.text)
        assert "連携を止めています" in res.json()["detail"], url
    assert rpa.work == []
    assert (await db.scalars(select(KaipokeJob))).all() == []


@pytest.mark.asyncio
async def test_smart_apply_by_rpa_refuses_before_writing(client, db, rpa) -> None:
    admin = await _make_admin(db)
    res = await client.post(
        f"{BASE}/smart-inbound-apply",
        json={"weekStart": "2026-07-06", "sheetId": None, "dryRun": False},
        headers=_bearer(admin),
    )
    assert res.status_code == 503, res.text
    assert rpa.work == []


# --- 動いている途中で止まったとき -----------------------------------------------------


@pytest.mark.asyncio
async def test_background_preview_fails_with_the_reason(client, db, rpa) -> None:
    """始めた時は動いていて、読む途中で確認画面が出た。"""
    rpa.blocked = False
    rpa.replies["/api/export"] = httpx.Response(503, json=BLOCKED)
    admin = await _make_admin(db)
    res = await client.post(
        f"{BASE}/smart-inbound-preview/start",
        json={"weekStart": "2026-07-06"},
        headers=_bearer(admin),
    )
    assert res.status_code == 202, res.text
    st = await client.get(
        f"{BASE}/smart-inbound-preview/status/{res.json()['jobId']}", headers=_bearer(admin)
    )
    assert st.json()["status"] == "failed"
    assert REASON in st.json()["error"]


@pytest.mark.asyncio
async def test_live_closes_a_send_with_the_reason_and_partial_result(client, db, rpa) -> None:
    admin = await _make_admin(db)
    job = KaipokeJob(
        job_type="push",
        status="running",
        week_start=date(2026, 12, 21),
        params={"op": "apply", "month": "2026-12", "dry_run": False},
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.commit()
    details = [{"date": "22", "user": "試験　花子", "action": "add", "status": "success"}]
    rpa.replies["/api/apply/result"] = httpx.Response(
        200, json={"status": "error", "error": REASON, "result": {**BLOCKED, "details": details}}
    )
    res = await client.get(f"{BASE}/live", headers=_bearer(admin))
    assert res.status_code == 200, res.text
    await db.refresh(job)
    assert job.status == "failed"
    assert job.result_summary["error"] == REASON
    assert job.result_summary["error_code"] == "human_check"
    assert len(job.result_summary["result"]["details"]) == 1


@pytest.mark.asyncio
async def test_source_job_stops_at_once_without_waiting(db, rpa, monkeypatch) -> None:
    async def no_sleep(_s: float) -> None:
        raise AssertionError("確認画面で止まっているときは待たない")

    monkeypatch.setattr(sources.asyncio, "sleep", no_sleep)
    plan = [
        sources.SourceSpec(sources.KIND_PLAN_CSV, date(2026, 11, 1)),
        sources.SourceSpec(sources.KIND_PLAN_CSV, date(2026, 12, 1)),
    ]
    job = await sources.start_source_job(
        db,
        op=sources.OP_ACCEPTANCE_REFRESH,
        week_start=date(2026, 11, 2),
        user_id=None,
        total=len(plan),
    )
    done = await sources.run_source_job(db, rpa.client, job.id, plan)
    assert done is not None and done.status == "failed"
    assert "連携を止めています" in done.result_summary["error"]
    assert len(done.result_summary["results"]) == 1  # 2 本目は取りに行かない
    assert rpa.work == []


@pytest.mark.asyncio
async def test_month_send_stops_and_leaves_the_rest_unsent(db) -> None:
    user = await _make_admin(db)
    run = await ms.start(db, month=_next_month(), mode="now", user_id=user.id)
    weeks = [w["week_start"] for w in run.weeks]
    steps = FakeSteps(db)
    normal = steps.diff

    async def diff(db_, user_, monday: date) -> uuid.UUID:
        if monday.isoformat() == weeks[1]:
            raise kc.KaipokeHumanCheckError(BLOCKED)
        return await normal(db_, user_, monday)

    steps.diff = diff  # type: ignore[method-assign]
    ms_poll, ms.POLL_SECONDS = ms.POLL_SECONDS, 0.0
    try:
        done = await ms.run_month_send(db, run.id, steps)  # type: ignore[arg-type]
    finally:
        ms.POLL_SECONDS = ms_poll
    assert done is not None and done.state == "failed"
    assert done.error == REASON
    states = [w["state"] for w in done.weeks]
    assert states[0] == ms.W_DONE
    assert set(states[1:]) == {ms.W_NOT_SENT}


@pytest.mark.asyncio
async def test_month_send_stopped_inside_the_last_week_is_not_completed(db) -> None:
    user = await _make_admin(db)
    run = await ms.start(db, month=_next_month(), mode="now", user_id=user.id)
    last = run.weeks[-1]["week_start"]
    steps = FakeSteps(db, {last: [("success", None), ("failed", "human_check")]})

    async def on_poll(db_, job_id: uuid.UUID) -> None:
        job = await db_.get(KaipokeJob, job_id)
        if job.week_start.isoformat() == last:
            job.status = "failed"
            job.result_summary = {"error": REASON, "error_code": "human_check"}
            await db_.commit()

    steps.on_poll = on_poll
    ms_poll, ms.POLL_SECONDS = ms.POLL_SECONDS, 0.0
    try:
        done = await ms.run_month_send(db, run.id, steps)  # type: ignore[arg-type]
        assert done is not None and (done.state, done.error) == ("failed", kc.HUMAN_CHECK_MESSAGE)
        week = done.weeks[-1]
        assert week["state"] == ms.W_FAILED and week["counts"]["failed"] == 1
        assert "確認画面" in week["failures"][0]["reason"]

        # 送り直しは、止まったシートを使わず、カイポケを読み直した新しいシートから作る。
        assert ms.retry_weeks(done) == [last]
        steps.on_poll, steps.calls, steps.outcomes = None, [], {}
        again = await ms.retry(db, run_id=run.id, mode="now", user_id=user.id)
        done = await ms.run_month_send(db, again.id, steps)  # type: ignore[arg-type]
        assert done is not None and done.state == "completed"
        assert [c[0] for c in steps.calls] == ["diff", "apply"]
    finally:
        ms.POLL_SECONDS = ms_poll


# --- 予約 ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_month_send_schedule_waits_then_starts_after_clear(db, rpa) -> None:
    user = await _make_admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    tick = await ms.run_due(db, now=at + timedelta(minutes=1), client=rpa.client)
    assert tick.waiting == [str(run.id)] and tick.started == []
    rpa.blocked = False
    tick = await ms.run_due(db, now=at + timedelta(minutes=30), client=rpa.client)
    assert tick.started == [str(run.id)]


@pytest.mark.asyncio
async def test_month_send_schedule_drop_tells_why(db, rpa) -> None:
    user = await _make_admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    tick = await ms.run_due(db, now=at + timedelta(hours=3, minutes=1), client=rpa.client)
    assert tick.dropped == [str(run.id)]
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert "カイポケの確認画面" in got.error


@pytest.mark.asyncio
async def test_monthly_actual_schedule_is_kept_while_blocked(db, rpa) -> None:
    at = datetime.now(UTC) - timedelta(minutes=1)
    db.add(MonthlyActualRun(month="2026-11", scheduled_at=at, scheduled_dry_run=True))
    await db.commit()
    tick = await svc.run_due_schedules(db, client=rpa.client)
    assert tick.waiting == [{"month": "2026-11"}]
    run = await svc.get_run(db, "2026-11")
    assert run is not None and run.scheduled_at is not None
