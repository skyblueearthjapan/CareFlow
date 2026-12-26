"""月をまとめて送る (連携の画面の段階 2) と 今月のようす の試験.

正典: ``docs/plans/renkei-page-redesign-design-2026-12-05.md`` §15。

守りたい性質:
  * 週は「選んだ月に重なる月曜」のうち、明日以降で選んだ月の日がある週だけ (月をまたぐ週を含む)。
  * 週ごとに「読み直して比べる → 選んだ月の日だけ送る」を順に回す。
  * 409 は 1 回だけ読み直して送る。2 回目の 409 はその週を失敗にして次の週へ進む。
  * ［止める］: 予約は取り消し、送っている途中は今の週を止めて残りを送らない。
  * 行ごとの結果 (成功・失敗・結果不明・送らなかった) を数える。結果不明の週は送り直さない。
  * 一度に 1 本。今夜 22 時の予約・3 時間の取り下げ・見張りが止まった 1 回の後始末。
  * ``month-status`` はカイポケを呼ばず、シートも知らせも作らない。
"""

from __future__ import annotations

import asyncio
import time as time_mod
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update

from app.core.security import create_access_token, hash_password
from app.models import User
from app.models.correction_sheet import CorrectionSheet
from app.models.kaipoke_job import KaipokeJob
from app.models.kaipoke_month_send import KaipokeMonthSend
from app.models.notification import Notification
from app.models.office import Office
from app.models.patient import Patient
from app.models.staff import Staff, StaffEvent
from app.models.visit import Visit
from app.services import kaipoke_client as kc_module
from app.services.kaipoke import month_send as ms
from app.services.kaipoke import month_status as mst
from app.services.kaipoke.csv_builder import HEADER
from app.services.kaipoke.csv_snapshot import save_snapshot
from app.services.kaipoke.sync_report_items import write_job_items

JST = ZoneInfo("Asia/Tokyo")
BASE = "/api/v1/integrations"


def _today() -> date:
    return datetime.now(JST).date()


def _next_month(today: date | None = None) -> str:
    t = today or _today()
    y, m = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
    return f"{y:04d}-{m:02d}"


# --- 共通 -------------------------------------------------------------------------------


class StubKaipoke:
    """呼ばれたら記録するだけ (month-status・始めるときに呼ばれないことを確かめる)。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def aclose(self) -> None:  # pragma: no cover
        pass

    def __getattr__(self, name: str):
        async def _call(*_a: Any, **_k: Any) -> dict[str, Any]:
            self.calls.append(name)
            return {}

        return _call


@pytest.fixture
def stub_kaipoke():
    stub = StubKaipoke()
    kc_module.set_test_client(stub)  # type: ignore[arg-type]
    try:
        yield stub
    finally:
        kc_module.set_test_client(None)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(ms, "POLL_SECONDS", 0.0)
    monkeypatch.setattr(ms, "IDLE_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(ms, "CONFLICT_WAIT_SECONDS", 0.0)


@pytest.fixture
def no_background(monkeypatch) -> list[uuid.UUID]:
    """API が背景で送り始めるのを止める (始めた 1 回の id だけを控える)。"""
    started: list[uuid.UUID] = []

    async def _fake(*, run_id: uuid.UUID, client: Any, steps: Any = None) -> None:
        started.append(run_id)

    monkeypatch.setattr(ms, "run_month_send_job", _fake)
    return started


async def _admin(db, email: str = "ms-admin@example.com") -> User:
    user = User(email=email, password_hash=hash_password("x-x-x-x-x-x"), role="admin")
    user.name = "事務A"
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=user.id, role=user.role, staff_id=user.staff_id)
    return {"Authorization": f"Bearer {token}"}


def _row(date_iso: str, outcome: str, reason: str | None = None, name: str = "山田 花子"):
    return {
        "kind": "row",
        "direction": "outbound",
        "date": date_iso,
        "start": "10:00",
        "end": "10:35",
        "user_name": name,
        "action": "add",
        "before": None,
        "after": {"staff1": "田中 看護師"},
        "outcome": outcome,
        "reason": reason,
    }


class FakeSteps:
    """カイポケを呼ばない週ごとの 1 歩。週ごとの行の結果 (outcome) を決めておける。"""

    def __init__(self, db, outcomes: dict[str, list[tuple[str, str | None]]] | None = None):
        self.db = db
        self.outcomes = outcomes or {}
        self.calls: list[tuple[str, str]] = []
        self.diff_conflicts: dict[str, int] = {}
        self.apply_conflicts: dict[str, int] = {}
        self.apply_nothing: dict[str, ms.StepNothingError] = {}
        self.on_poll = None
        self.job_status = "completed"
        self.stopped: list[uuid.UUID] = []
        self._week_of_sheet: dict[uuid.UUID, str] = {}

    async def busy(self, _db) -> str | None:
        return None

    async def diff(self, _db, _user, monday: date) -> uuid.UUID:
        key = monday.isoformat()
        self.calls.append(("diff", key))
        if self.diff_conflicts.get(key, 0) > 0:
            self.diff_conflicts[key] -= 1
            raise ms.StepConflictError("kaipoke busy")
        sheet_id = uuid.uuid4()
        self._week_of_sheet[sheet_id] = key
        return sheet_id

    async def apply(self, db, _user, sheet_id: uuid.UUID, month: str) -> uuid.UUID:
        key = self._week_of_sheet[sheet_id]
        self.calls.append(("apply", f"{key}:{month}"))
        if self.apply_conflicts.get(key, 0) > 0:
            self.apply_conflicts[key] -= 1
            raise ms.StepConflictError("kaipoke busy")
        if key in self.apply_nothing:
            raise self.apply_nothing[key]
        job = KaipokeJob(
            job_type="push",
            status="running",
            week_start=date.fromisoformat(key),
            params={"op": "apply", "week_start": key, "month": month},
        )
        db.add(job)
        await db.flush()
        rows = self.outcomes.get(key, [("success", None)])
        await write_job_items(db, job.id, [_row(key, o, r) for (o, r) in rows])
        await db.commit()
        return job.id

    async def poll(self, db, _user, job_id: uuid.UUID):
        if self.on_poll is not None:
            await self.on_poll(db, job_id)
        job = await db.get(KaipokeJob, job_id, populate_existing=True)
        if job.status == "running" and self.job_status != "running":
            job.status = self.job_status
        await db.commit()
        return job.status not in ("pending", "running"), None, None

    async def stop_job(self, db, _user, job_id: uuid.UUID) -> None:
        self.stopped.append(job_id)
        job = await db.get(KaipokeJob, job_id, populate_existing=True)
        job.status = "cancelled"
        await db.commit()

    def steps(self) -> ms.Steps:
        return ms.Steps(
            busy=self.busy, diff=self.diff, apply=self.apply, poll=self.poll, stop_job=self.stop_job
        )


async def _start_now(db, user: User, month: str | None = None) -> KaipokeMonthSend:
    return await ms.start(db, month=month or _next_month(), mode="now", user_id=user.id)


# --- 週の並び ------------------------------------------------------------------------


def test_weeks_of_month_includes_crossing_weeks_and_skips_past_days() -> None:
    # 2027 年 1 月: 1/1 は金曜。12/28 の週 (1/1〜1/3) と 1/25 の週 (1/25〜1/31) を含む。
    weeks = ms.weeks_of_month("2027-01", date(2026, 12, 5))
    assert [w["week_start"] for w in weeks] == [
        "2026-12-28",
        "2027-01-04",
        "2027-01-11",
        "2027-01-18",
        "2027-01-25",
    ]
    assert weeks[0]["date_from"] == "2027-01-01"
    assert weeks[0]["date_to"] == "2027-01-03"
    assert weeks[0]["crosses_month"] is True
    assert weeks[-1]["date_to"] == "2027-01-31"

    # いまの月: 今日と過ぎた日は送らない (明日から)。週の途中なら明日から。
    cur = ms.weeks_of_month("2026-12", date(2026, 12, 9))  # 水曜
    assert cur[0]["week_start"] == "2026-12-07"
    assert cur[0]["date_from"] == "2026-12-10"
    # 12/28 の週は 12 月の日 (12/28〜12/31) だけ。
    assert cur[-1]["week_start"] == "2026-12-28"
    assert cur[-1]["date_to"] == "2026-12-31"

    # 月末の日: 明日が次の月なら送る週は無い。
    assert ms.weeks_of_month("2026-12", date(2026, 12, 31)) == []


# --- 順に送る・数える ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sends_week_by_week_and_counts_rows(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    month = run.month
    fake = FakeSteps(
        db,
        {
            weeks[0]: [("success", None), ("excluded", "past"), ("excluded", "unassigned")],
            weeks[1]: [
                ("success", None),
                ("failed", "user_not_found"),
                ("unknown", "register_failed"),
            ],
        },
    )
    done = await ms.run_month_send(db, run.id, fake.steps())

    assert done is not None and done.state == "completed"
    # 週ごとに 読み直す → 送る の順。送る月は選んだ月。
    expected = []
    for w in weeks:
        expected += [("diff", w), ("apply", f"{w}:{month}")]
    assert fake.calls == expected
    w0, w1 = done.weeks[0], done.weeks[1]
    assert w0["state"] == "done"
    assert w0["counts"] == {"sent": 1, "failed": 0, "unknown": 0, "excluded": 1, "past": 1}
    assert w0["excluded"] == {"unassigned": 1}
    assert w0["attention"] is True
    assert w1["state"] == "failed"
    assert w1["counts"]["failed"] == 1 and w1["counts"]["unknown"] == 1
    reasons = {f["outcome"]: f["reason"] for f in w1["failures"]}
    assert "利用者様が見つかりません" in reasons["failed"]
    assert "カイポケの画面で確かめて" in reasons["unknown"]
    t = ms.totals(done.weeks)
    assert t["sent"] == len(weeks)  # どの週も成功は 1 件ずつ
    assert t["failed"] == 1 and t["unknown"] == 1
    # 結果不明の行がある週は送り直さない (二重の行を防ぐ)。
    assert ms.retry_weeks(done) == []


@pytest.mark.asyncio
async def test_conflict_is_retried_once_then_week_fails_and_next_week_continues(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    fake = FakeSteps(db)
    fake.diff_conflicts[weeks[0]] = 1  # 1 回目の読み直しで 409 → もう 1 回で通る
    fake.apply_conflicts[weeks[1]] = 2  # 送るのが 2 回とも 409 → その週は失敗
    done = await ms.run_month_send(db, run.id, fake.steps())

    assert done.state == "completed"
    assert done.weeks[0]["state"] == "done" and done.weeks[0]["retried"] is True
    assert [c for c in fake.calls if c[1].startswith(weeks[0])].count(("diff", weeks[0])) == 2
    assert done.weeks[1]["state"] == "failed"
    assert done.weeks[1]["error"] == ms.MSG_BUSY
    # 409 の後は読み直してから送る (2 回とも diff → apply)。
    w1_calls = [c[0] for c in fake.calls if c[1].startswith(weeks[1])]
    assert w1_calls == ["diff", "apply", "diff", "apply"]
    # 次の週へ進んでいる。
    assert done.weeks[2]["state"] == "done"
    # 失敗した週だけもう一度送る: 送れなかった週だけ。
    assert ms.retry_weeks(done) == [weeks[1]]


@pytest.mark.asyncio
async def test_nothing_to_send_is_done_with_a_plain_note(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    fake = FakeSteps(db)
    fake.apply_nothing[weeks[0]] = ms._nothing_from_detail(
        "2027 年 1 月分の送っていない行はありません（送信済みか、差分がありません）"
    )
    fake.apply_nothing[weeks[1]] = ms._nothing_from_detail(
        "選択された修正はすべて送信対象外です（担当なし…）"
    )
    done = await ms.run_month_send(db, run.id, fake.steps())
    assert done.weeks[0]["state"] == "done"
    assert done.weeks[0]["note"] == "送る予定はありませんでした"
    assert done.weeks[0]["attention"] is False
    assert done.weeks[1]["attention"] is True
    assert "修正" not in done.weeks[1]["note"]


@pytest.mark.asyncio
async def test_stop_while_sending_stops_the_week_and_skips_the_rest(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    fake = FakeSteps(db, {weeks[0]: [("success", None), ("pending", None)]})
    fake.job_status = "running"

    async def press_stop(db_, _job_id):
        await ms.request_stop(db_, run_id=run.id)

    fake.on_poll = press_stop
    done = await ms.run_month_send(db, run.id, fake.steps())

    assert done.state == "stopped"
    assert len(fake.stopped) == 1
    assert done.weeks[0]["state"] == "stopped"
    # 止めたときにまだ結果の無かった行は「結果不明」。送った分は残る。
    assert done.weeks[0]["counts"]["sent"] == 1
    assert done.weeks[0]["counts"]["unknown"] == 1
    assert "止めたときに送っていました" in done.weeks[0]["failures"][0]["reason"]
    assert all(w["state"] == "not_sent" for w in done.weeks[1:])
    assert ("diff", weeks[1]) not in fake.calls
    # ［止める］で止めた 1 回の「送っていない週」は、失敗した週の送り直しに入れない。
    assert ms.retry_weeks(done) == []


@pytest.mark.asyncio
async def test_job_stopped_elsewhere_stops_the_month_send(db, fast) -> None:
    """上の 1 行の［止める］で週の送信が止められたら、月の送信も止める。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    fake = FakeSteps(db)
    fake.job_status = "cancelled"
    done = await ms.run_month_send(db, run.id, fake.steps())
    assert done.state == "stopped"
    assert done.weeks[0]["state"] == "stopped"
    assert done.weeks[1]["state"] == "not_sent"


@pytest.mark.asyncio
async def test_stop_before_start_of_week_sends_nothing(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    await ms.request_stop(db, run_id=run.id)
    fake = FakeSteps(db)
    done = await ms.run_month_send(db, run.id, fake.steps())
    assert done.state == "stopped"
    assert fake.calls == []


# --- 一度に 1 本・予約・後始末 -------------------------------------------------------------


@pytest.mark.asyncio
async def test_only_one_month_send_at_a_time(db) -> None:
    user = await _admin(db)
    await _start_now(db, user)
    with pytest.raises(ms.MonthSendError) as e:
        await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_month_outside_the_window_is_refused(db) -> None:
    user = await _admin(db)
    with pytest.raises(ms.MonthSendError) as e:
        await ms.start(db, month="2020-01", mode="now", user_id=user.id)
    assert e.value.status_code == 422


@pytest.mark.asyncio
async def test_now_is_refused_while_another_kaipoke_job_runs(db) -> None:
    user = await _admin(db)
    db.add(
        KaipokeJob(job_type="push", status="running", week_start=_today(), params={"op": "apply"})
    )
    await db.commit()
    with pytest.raises(ms.MonthSendError) as e:
        await _start_now(db, user)
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_tonight_schedule_runs_when_due_and_drops_after_three_hours(db) -> None:
    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    assert run.state == "scheduled"
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    assert at.astimezone(JST).time() == time(22, 0)
    assert run.weeks == []

    # まだ時刻の前: 始めない。
    tick = await ms.run_due(db, now=at - timedelta(minutes=1))
    assert tick.started == []
    # 時刻を過ぎた: 週を決めて始める。
    tick = await ms.run_due(db, now=at + timedelta(minutes=5))
    assert tick.started == [str(run.id)]
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "running" and len(got.weeks) >= 4

    # 別の予約: 3 時間を過ぎても始められなければ取り下げて知らせる。
    got.state = "completed"
    await db.commit()
    late = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    late_at = (
        late.scheduled_at if late.scheduled_at.tzinfo else late.scheduled_at.replace(tzinfo=UTC)
    )
    tick = await ms.run_due(db, now=late_at + timedelta(hours=3, minutes=1))
    assert tick.dropped == [str(late.id)]
    late = await db.get(KaipokeMonthSend, late.id, populate_existing=True)
    assert late.state == "failed" and "3 時間" in late.error
    n = await db.scalar(
        select(func.count()).select_from(Notification).where(Notification.reference_id == late.id)
    )
    assert n == 1


@pytest.mark.asyncio
async def test_schedule_waits_while_kaipoke_is_busy(db) -> None:
    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    db.add(
        KaipokeJob(job_type="push", status="running", week_start=_today(), params={"op": "apply"})
    )
    await db.commit()
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    tick = await ms.run_due(db, now=at + timedelta(minutes=1))
    assert tick.waiting == [str(run.id)]
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "scheduled"


@pytest.mark.asyncio
async def test_stale_run_is_closed_and_interrupted_weeks_can_be_resent(db) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [dict(w) for w in run.weeks]
    weeks[0]["state"] = "done"
    weeks[0]["counts"] = {"sent": 3, "failed": 0, "unknown": 0, "excluded": 0, "past": 0}
    weeks[1]["state"] = "sending"
    run.weeks = weeks
    run.heartbeat_at = datetime.now(UTC) - timedelta(minutes=ms.STALE_MINUTES + 1)
    await db.commit()

    view = await ms.overview(db, run.month)
    assert view["active"] is None
    latest = view["latest"]
    assert latest["state"] == "failed"
    assert latest["weeks"][1]["state"] == "failed"
    # 送っている途中で止まった週は結果が分からないので送り直さない。送っていない週は送り直す。
    assert weeks[1]["week_start"] not in latest["retry_weeks"]
    assert latest["retry_weeks"] == [w["week_start"] for w in weeks[2:]]


@pytest.mark.asyncio
async def test_step_state_done_only_when_clean_and_unchanged(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    done = await ms.run_month_send(db, run.id, FakeSteps(db).steps())
    step = await ms.step_state(db, done, _today())
    assert step["state"] == "done"

    # 送った後に、その月の明日以降の訪問を変えた → 済みにしない。
    # (試験の SQLite の更新時刻は秒までなので、送り始めを 1 分前にしておく)
    done.started_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()
    office = Office(name="稲毛", code="INAGE")
    db.add(office)
    await db.flush()
    patient = Patient(
        code="PT-MS-1",
        name="山田　花子",
        status="active",
        insurance="medical",
        primary_office_id=office.id,
    )
    db.add(patient)
    await db.flush()
    first = date.fromisoformat(f"{done.month}-01")
    db.add(
        Visit(
            patient_id=patient.id,
            visit_date=first + timedelta(days=9),
            start_time=time(10, 0),
            end_time=time(10, 35),
            type="regular",
            status="planned",
            source="auto",
            required_staff_count=1,
        )
    )
    await db.commit()
    step = await ms.step_state(db, done, _today())
    assert step["state"] == "not_done" and step["changed_after"] is True
    assert step["last_sent_at"] is not None


# --- API ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_start_get_stop_and_retry(client, db, stub_kaipoke, no_background) -> None:
    user = await _admin(db)
    month = _next_month()
    res = await client.post(
        f"{BASE}/month-send/start", json={"month": month, "mode": "now"}, headers=_bearer(user)
    )
    assert res.status_code == 202, res.text
    body = res.json()
    run_id = body["active"]["id"]
    assert body["active"]["state"] == "running"
    assert len(no_background) == 1
    # 始めるときは止まっていないかを見るだけで、カイポケへは行かない (背景で順に呼ぶ)。
    assert set(stub_kaipoke.calls) == {"status"}

    # 2 本目は 409。
    res = await client.post(
        f"{BASE}/month-send/start", json={"month": month, "mode": "tonight"}, headers=_bearer(user)
    )
    assert res.status_code == 409

    # 開き直しても同じ姿。
    res = await client.get(f"{BASE}/month-send", params={"month": month}, headers=_bearer(user))
    assert res.status_code == 200
    assert res.json()["active"]["id"] == run_id
    assert res.json()["step"]["state"] == "running"

    # 止める (送っている途中は印だけ)。
    res = await client.post(f"{BASE}/month-send/{run_id}/stop", headers=_bearer(user))
    assert res.status_code == 200
    assert res.json()["active"]["stop_requested"] is True

    # 送り直しは、終わるまで 409。
    res = await client.post(
        f"{BASE}/month-send/{run_id}/retry", json={"mode": "now"}, headers=_bearer(user)
    )
    assert res.status_code == 409


@pytest.mark.asyncio
async def test_api_tonight_and_cancel_schedule(client, db, stub_kaipoke, no_background) -> None:
    user = await _admin(db)
    month = _next_month()
    res = await client.post(
        f"{BASE}/month-send/start", json={"month": month, "mode": "tonight"}, headers=_bearer(user)
    )
    assert res.status_code == 202, res.text
    active = res.json()["active"]
    assert active["state"] == "scheduled" and active["scheduled_at"]
    assert no_background == []  # 予約は背景で始めない (cron が始める)

    res = await client.delete(f"{BASE}/month-send/{active['id']}/schedule", headers=_bearer(user))
    assert res.status_code == 200
    body = res.json()
    assert body["active"] is None
    # 取り消した予約は「最後に送った」に入れず、分けて返す。
    assert body["latest"] is None
    assert body["last_schedule"]["state"] == "cancelled"
    assert body["step"]["state"] == "none" and body["step"]["last_sent_at"] is None


@pytest.mark.asyncio
async def test_api_retry_creates_a_run_with_failed_weeks_only(
    client, db, stub_kaipoke, no_background, fast
) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    fake = FakeSteps(db, {weeks[1]: [("failed", "entry_not_found")]})
    await ms.run_month_send(db, run.id, fake.steps())

    res = await client.post(
        f"{BASE}/month-send/{run.id}/retry", json={"mode": "now"}, headers=_bearer(user)
    )
    assert res.status_code == 202, res.text
    active = res.json()["active"]
    assert active["retry_of"] == str(run.id)
    assert [w["week_start"] for w in active["weeks"]] == [weeks[1]]


@pytest.mark.asyncio
async def test_api_requires_admin(client, db) -> None:
    staff_user = User(
        email="ms-staff@example.com", password_hash=hash_password("x-x-x-x"), role="staff"
    )
    db.add(staff_user)
    await db.commit()
    await db.refresh(staff_user)
    res = await client.get(
        f"{BASE}/month-send", params={"month": _next_month()}, headers=_bearer(staff_user)
    )
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_scheduled_cron_starts_month_send(client, db, stub_kaipoke, no_background) -> None:
    """今ある月の実績の cron (``/monthly-actual/scheduled/run``) が予約も始める。"""
    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    run.scheduled_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()
    res = await client.post("/api/v1/monthly-actual/scheduled/run", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert res.json()["month_send"]["started"] == [str(run.id)]
    assert no_background == [run.id]


# --- 今月のようす -----------------------------------------------------------------------


async def _seed_visit(db, d: date) -> None:
    office = Office(name="稲毛", code=f"IN-{d.isoformat()}")
    db.add(office)
    await db.flush()
    staff = Staff(name="田中　看護師", role="staff", primary_office_id=office.id)
    staff.qualification = "看護師"
    db.add(staff)
    await db.flush()
    patient = Patient(
        code=f"PT-{d.isoformat()}",
        name="山田　花子",
        status="active",
        insurance="medical",
        primary_office_id=office.id,
    )
    db.add(patient)
    await db.flush()
    db.add(
        Visit(
            patient_id=patient.id,
            visit_date=d,
            start_time=time(10, 0),
            end_time=time(10, 35),
            type="regular",
            status="planned",
            source="auto",
            required_staff_count=1,
            primary_staff_id=staff.id,
        )
    )
    await db.commit()


@pytest.mark.asyncio
async def test_month_status_counts_without_kaipoke_sheets_or_notifications(
    client, db, stub_kaipoke
) -> None:
    mst.clear_cache()
    user = await _admin(db)
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    # 月をまたがない週の水曜に 1 件 (カイポケの写しは空 = 未送信 1)。
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    await _seed_visit(db, monday + timedelta(days=2))
    await save_snapshot(
        db,
        office_id=None,
        month=month,
        week_start=None,
        csv_text=",".join(HEADER) + "\r\n",
        source_op="test",
    )
    await db.commit()

    res = await client.get(f"{BASE}/month-status", params=[("month", month)], headers=_bearer(user))
    assert res.status_code == 200, res.text
    m = res.json()["months"][0]
    assert m["month"] == month
    assert m["unsent"] == 1
    assert m["past_diff"] == 0
    assert m["read_at"] is not None
    week = next(w for w in m["weeks"] if w["week_start"] == monday.isoformat())
    assert week["unsent"] == 1
    # 月をまたぐ週は、その週の写しが無ければ数えない (偽の違いを出さない)。
    crossing = [w for w in m["weeks"] if w["crosses_month"]]
    assert all(w["unsent"] is None for w in crossing)

    # 副作用が無い: カイポケを呼ばない・シートも知らせも作らない。
    assert stub_kaipoke.calls == []
    assert await db.scalar(select(func.count()).select_from(CorrectionSheet)) == 0
    assert await db.scalar(select(func.count()).select_from(Notification)) == 0


@pytest.mark.asyncio
async def test_month_status_rejects_bad_month(client, db, stub_kaipoke) -> None:
    user = await _admin(db)
    res = await client.get(
        f"{BASE}/month-status", params=[("month", "2026-13")], headers=_bearer(user)
    )
    assert res.status_code == 422


async def _seed_events(db, monday: date) -> list[StaffEvent]:
    """職員 1 人に、カイポケから取り込んだ行 (職員の内部 ID) と、らく助で入れた職員の予定を作る。"""
    staff = Staff(name="佐藤　看護師", role="staff")
    db.add(staff)
    await db.flush()

    def _at(d: date, h: int) -> datetime:
        return datetime.combine(d, time(h, 0))

    tue, sun = monday + timedelta(days=1), monday + timedelta(days=6)
    rows = [
        # カイポケ由来 (送らない・職員の内部 ID の出どころ)。
        StaffEvent(
            staff_id=staff.id,
            event_type="meeting",
            starts_at=_at(monday, 8),
            ends_at=_at(monday, 9),
            title="朝会",
            source="kaipoke",
            external_id=f"900:12345:{monday.isoformat()}",
        ),
        # 送れる (火曜・固定)。
        StaffEvent(
            staff_id=staff.id,
            event_type="meeting",
            starts_at=_at(tue, 8),
            ends_at=_at(tue, 9),
            title="朝会",
            source="fixed",
        ),
        # 送れない (日曜)。
        StaffEvent(
            staff_id=staff.id,
            event_type="meeting",
            starts_at=_at(sun, 8),
            ends_at=_at(sun, 9),
            title="朝会",
            source="manual",
        ),
        # 今週だけ外した (送らない)。
        StaffEvent(
            staff_id=staff.id,
            event_type="meeting",
            starts_at=_at(tue, 13),
            ends_at=_at(tue, 14),
            title="会議",
            source="manual",
            cancelled_at=datetime.now(UTC),
        ),
    ]
    db.add_all(rows)
    await db.commit()
    return rows


@pytest.mark.asyncio
async def test_month_status_counts_staff_events_and_names_unread_weeks(db) -> None:
    mst.clear_cache()
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    rows = await _seed_events(db, monday)

    got = await mst.month_status(db, month)
    # カイポケを読んでいなくても、職員の予定は帯と同じ見方で数える (送れる 1 件だけ)。
    assert got["unsent_events"] == 1
    week = next(w for w in got["weeks"] if w["week_start"] == monday.isoformat())
    assert week["unsent_events"] == 1
    assert week["unsent"] is None
    # 読んでいない週を名指しする (選んだ月に重なる月曜すべて・どれもまだ先)。
    assert got["unread_week_starts"] == [w["week_start"] for w in got["weeks"]]
    assert got["unread_weeks"] == len(got["weeks"])
    assert got["read_at"] is None

    # 職員の予定を消したら、10 分の覚えを使わずに数え直す。
    await db.delete(rows[1])
    await db.commit()
    again = await mst.month_status(db, month)
    assert again["unsent_events"] == 0


@pytest.mark.asyncio
async def test_month_status_does_not_count_staff_events_of_today_or_other_months(db) -> None:
    mst.clear_cache()
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    await _seed_events(db, monday)
    # 同じ職員の予定でも、ほかの月を選べば数えない。
    other = _next_month(first)
    got = await mst.month_status(db, other)
    assert got["unsent_events"] == 0
    # 今日を火曜の後にすると、過ぎた日は数えない。
    later = datetime.combine(monday + timedelta(days=2), time(12, 0), tzinfo=JST)
    past = await mst.month_status(db, month, now=later)
    assert past["unsent_events"] == 0


@pytest.mark.asyncio
async def test_month_status_last_sent_at_is_the_latest_finished_send(
    client, db, stub_kaipoke
) -> None:
    mst.clear_cache()
    user = await _admin(db)
    month = _next_month()
    res = await client.get(f"{BASE}/month-status", params=[("month", month)], headers=_bearer(user))
    assert res.status_code == 200, res.text
    # 一度も送っていなければ null。
    assert res.json()["last_sent_at"] is None

    base = datetime(2026, 11, 20, 5, 59, tzinfo=UTC)

    def _job(op: str, status_: str, minutes: int, *, dry_run: bool | None = None) -> KaipokeJob:
        params: dict[str, object] = {"op": op}
        if dry_run is not None:
            params["dry_run"] = dry_run
        return KaipokeJob(
            job_type="push",
            status=status_,
            week_start=date(2026, 11, 16),
            params=params,
            completed_at=base + timedelta(minutes=minutes),
        )

    db.add_all(
        [
            _job("apply", "completed", 0),
            _job("events-outbound", "completed", 10),
            # 送り終えていない・取り込み・読むだけは数えない。
            _job("apply", "failed", 20),
            _job("smart-apply", "completed", 30),
            _job("diff-local", "completed", 40),
            # 試し (dry_run) の apply は送っていないので進めない。
            _job("apply", "completed", 50, dry_run=True),
        ]
    )
    await db.commit()
    res = await client.get(f"{BASE}/month-status", params=[("month", month)], headers=_bearer(user))
    sent = datetime.fromisoformat(res.json()["last_sent_at"])
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    assert sent == base + timedelta(minutes=10)

    # 本当に送った apply (dry_run=False) は進める。
    db.add(_job("apply", "completed", 60, dry_run=False))
    await db.commit()
    res = await client.get(f"{BASE}/month-status", params=[("month", month)], headers=_bearer(user))
    sent = datetime.fromisoformat(res.json()["last_sent_at"])
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    assert sent == base + timedelta(minutes=60)


@pytest.mark.asyncio
async def test_month_status_reads_staff_maps_once_and_counts_like_each_week(
    db, monkeypatch
) -> None:
    """職員の対応表は月で 1 度だけ読み、数は週ごとに組んだときと変わらない。"""
    from app.services.kaipoke import events_outbound as eo

    mst.clear_cache()
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    await _seed_events(db, monday)
    await _seed_events(db, monday + timedelta(days=7))

    # 週ごとに読み直したときの数 (前の作り) を先に出しておく。
    _, last = mst.month_bounds(month)
    today = mst.jst_today()
    expected = 0
    for mon in mst._mondays(month):
        plan = await eo.build_outbound_plan(db, mon)
        expected += sum(
            1
            for i in plan.items
            if i.sendable and mst._ym(i.target_date) == month and i.target_date > today
        )

    calls = 0
    real = eo.build_staff_internal_map

    async def _counting(session):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return await real(session)

    monkeypatch.setattr(eo, "build_staff_internal_map", _counting)
    got = await mst.month_status(db, month)
    assert calls == 1
    assert got["unsent_events"] == expected == 2
    assert sum(w["unsent_events"] for w in got["weeks"]) == expected


@pytest.mark.asyncio
async def test_month_status_does_not_read_staff_maps_for_a_past_month(db, monkeypatch) -> None:
    """どの週も過ぎた月では、職員の対応表を読まない (数は 0 のまま)。"""
    from app.services.kaipoke import events_outbound as eo

    mst.clear_cache()
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    await _seed_events(db, monday)

    calls = 0
    real = eo.load_staff_maps

    async def _counting(session):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return await real(session)

    monkeypatch.setattr(eo, "load_staff_maps", _counting)
    # 今日を月の最後の週の日曜より後にすると、どの週も過ぎている。
    sunday = mst._mondays(month)[-1] + timedelta(days=6)
    later = datetime.combine(sunday + timedelta(days=1), time(12, 0), tzinfo=JST)
    got = await mst.month_status(db, month, now=later)
    assert calls == 0
    assert got["unsent_events"] == 0
    assert all(w["unsent_events"] == 0 for w in got["weeks"])


# --- 既定の 1 歩 (今の口の関数をそのまま呼ぶ) ---------------------------------------------


class FlowKaipoke:
    """diff-local の export・apply・空いた後の結果を返すだけのカイポケ (書いた行は覚える)。"""

    def __init__(self, day: int) -> None:
        self.day = day
        self.calls: list[str] = []
        self.applied: list[dict[str, Any]] = []

    async def aclose(self) -> None:  # pragma: no cover
        pass

    async def status(self) -> dict[str, Any]:
        self.calls.append("status")
        return {"current_task": {"running": False}}

    async def export(self, payload: dict[str, Any], *, timeout: float | None = None):
        self.calls.append("export")
        return {"result": {"success": True, "csv_content": ",".join(HEADER) + "\r\n"}}

    async def apply(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("apply")
        self.applied.append(payload)
        return {"jobId": "rpa-1"}

    async def apply_result(self) -> dict[str, Any]:
        self.calls.append("apply_result")
        return {
            "status": "completed",
            "result": {
                "success": 1,
                "failed": 0,
                "details": [
                    {
                        "date": str(self.day),
                        "user": "山田　花子",
                        "action": "add",
                        "status": "success",
                    }
                ],
            },
        }

    async def export_result(self) -> dict[str, Any]:
        return {}

    async def stop(self) -> dict[str, Any]:  # pragma: no cover
        return {}


@pytest.mark.asyncio
async def test_default_steps_use_the_existing_diff_and_apply(db, fast) -> None:
    mst.clear_cache()
    user = await _admin(db)
    month = _next_month()
    first = date.fromisoformat(f"{month}-01")
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    visit_day = monday + timedelta(days=2)
    await _seed_visit(db, visit_day)
    run = await ms.start(
        db, month=month, mode="now", user_id=user.id, only_weeks=[monday.isoformat()]
    )
    kp = FlowKaipoke(visit_day.day)
    done = await ms.run_month_send(db, run.id, ms.default_steps(kp))  # type: ignore[arg-type]

    assert done.state == "completed", done.error
    week = done.weeks[0]
    assert week["state"] == "done", week
    assert week["counts"]["sent"] == 1
    # 送ったのは選んだ月の画面 (apply の month)・本番 (dry_run=False)。
    assert len(kp.applied) == 1
    assert kp.applied[0]["month"] == month
    assert kp.applied[0]["dry_run"] is False
    job = await db.get(KaipokeJob, uuid.UUID(week["apply_job_id"]), populate_existing=True)
    assert job.status == "completed"
    assert job.params["partial"] is True


# --- レビューの指摘 (H1・M2〜M11・L19) ----------------------------------------------------


async def _stale(db, run: KaipokeMonthSend) -> None:
    run.heartbeat_at = datetime.now(UTC) - timedelta(minutes=ms.STALE_MINUTES + 1)
    await db.commit()


@pytest.mark.asyncio
async def test_cron_settles_a_stale_run_before_reading_active(
    client, db, stub_kaipoke, no_background
) -> None:
    """H1: 見張りが止まった 1 回は、画面を開かなくても cron が閉じる。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    await _stale(db, run)
    res = await client.post("/api/v1/monthly-actual/scheduled/run", headers=_bearer(user))
    assert res.status_code == 200, res.text
    # 閉じたので、月の実績の予約を止めない。
    assert "held" not in res.json()
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "failed" and got.error == ms.MSG_STALE


@pytest.mark.asyncio
async def test_run_due_settles_a_stale_run_first(db) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    await _stale(db, run)
    await ms.run_due(db)
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "failed"


class _BoomSteps(FakeSteps):
    def __init__(self, db, exc: BaseException) -> None:
        super().__init__(db)
        self.exc = exc

    async def apply(self, db, _user, sheet_id, month):  # type: ignore[override]
        raise self.exc


@pytest.mark.asyncio
async def test_crash_closes_weeks_and_hides_the_detail(db, fast) -> None:
    """M6: 思わぬ失敗の中身は画面に出さない。送っている途中の週は結果不明のおそれ。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    done = await ms.run_month_send(
        db, run.id, _BoomSteps(db, RuntimeError("secret detail")).steps()
    )
    assert done.state == "failed"
    assert done.error == ms.MSG_CRASH and "secret" not in done.error
    w0 = done.weeks[0]
    assert w0["state"] == "failed" and w0["unknown_possible"] is True
    assert all(w["state"] == "not_sent" for w in done.weeks[1:])


@pytest.mark.asyncio
async def test_cancel_closes_weeks_like_the_exception_path(db, fast) -> None:
    """M5: らく助が止まるとき (CancelledError) も、送っている途中の週を同じに閉じる。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    with pytest.raises(asyncio.CancelledError):
        await ms.run_month_send(db, run.id, _BoomSteps(db, asyncio.CancelledError()).steps())
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "failed" and got.error == ms.MSG_STALE
    w0 = got.weeks[0]
    assert w0["state"] == "failed" and w0["unknown_possible"] is True
    assert all(w["state"] == "not_sent" for w in got.weeks[1:])
    # 結果の分からない週は送り直しに入れない。送っていない週は入れる。
    assert w0["week_start"] not in ms.retry_weeks(got)


class _DirtyCancelSteps(FakeSteps):
    """書きかけの変更をセッションに残したまま止まる (CancelledError)。"""

    async def apply(self, db, _user, sheet_id, month):  # type: ignore[override]
        # 必須の欄が空の行。捨てずに書くと、閉じる UPDATE の前の autoflush で失敗する。
        db.add(KaipokeJob(job_type=None, status="running", params={}))  # type: ignore[arg-type]
        raise asyncio.CancelledError()


@pytest.mark.asyncio
async def test_cancel_rolls_back_the_unfinished_write_before_closing(db, fast) -> None:
    user = await _admin(db)
    run_id = (await _start_now(db, user)).id
    with pytest.raises(asyncio.CancelledError):
        await ms.run_month_send(db, run_id, _DirtyCancelSteps(db).steps())
    got = await db.get(KaipokeMonthSend, run_id, populate_existing=True)
    assert got.state == "failed" and got.error == ms.MSG_STALE
    assert got.weeks[0]["unknown_possible"] is True


@pytest.mark.asyncio
async def test_guards_take_the_start_lock_before_checking(db, monkeypatch) -> None:
    """週ごとの送信の止め・予約の始まりは、「始める」と同じ鍵を取ってから確かめる。"""
    taken: list[str] = []

    async def fake_lock(_db) -> None:
        taken.append("lock")

    monkeypatch.setattr(ms, "_take_start_lock", fake_lock)
    await ms.ensure_not_sending(db)
    assert taken == ["lock"]
    # まとめて送る本体の中の apply は止めない (鍵も取らない)。
    token = ms._IN_RUNNER.set(True)
    try:
        await ms.ensure_not_sending(db)
    finally:
        ms._IN_RUNNER.reset(token)
    assert taken == ["lock"]

    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    assert taken == ["lock", "lock"]
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    taken.clear()
    tick = await ms.run_due(db, now=at + timedelta(minutes=1))
    assert taken == ["lock"] and tick.started == [str(run.id)]


class _FakeOrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


class _FakePgSession:
    """PG のふりをするセッション。advisory lock を取る文で ``error`` を投げる。"""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.sql: list[str] = []
        self.rolled_back = False

    def get_bind(self):
        class _Bind:
            class dialect:  # noqa: N801
                name = "postgresql"

        return _Bind()

    async def execute(self, stmt, *_a: Any, **_k: Any) -> None:
        self.sql.append(str(stmt))
        if "pg_advisory_xact_lock" in str(stmt):
            raise self.error

    async def rollback(self) -> None:
        self.rolled_back = True


@pytest.mark.asyncio
async def test_start_lock_waits_ten_seconds_then_409() -> None:
    """L1: PG では lock_timeout を 10 秒にしてから鍵を取る。待ちきれなければ 409。"""
    from sqlalchemy.exc import OperationalError

    fake = _FakePgSession(OperationalError("SELECT 1", {}, _FakeOrigError("55P03")))
    with pytest.raises(ms.MonthSendError) as info:
        await ms._take_start_lock(fake)  # type: ignore[arg-type]
    assert info.value.status_code == 409 and info.value.detail == ms.MSG_LOCK_BUSY
    assert fake.sql[0] == "SET LOCAL lock_timeout = '10s'"
    assert "pg_advisory_xact_lock" in fake.sql[1]
    assert fake.rolled_back is True

    # ほかの DB の失敗は 409 にしない (そのまま投げる)。
    other = _FakePgSession(OperationalError("SELECT 1", {}, _FakeOrigError("08006")))
    with pytest.raises(OperationalError):
        await ms._take_start_lock(other)  # type: ignore[arg-type]
    assert other.rolled_back is False


@pytest.mark.asyncio
async def test_start_lock_does_nothing_on_sqlite(db) -> None:
    await ms._take_start_lock(db)  # SET LOCAL も advisory lock も流さない (SQLite に無い)


class _BrokenSession:
    """rollback か UPDATE で失敗するセッション (止まるときの閉じを新しいセッションに任せる)。"""

    def __init__(self, *, fail_rollback: bool) -> None:
        self.fail_rollback = fail_rollback

    async def rollback(self) -> None:
        if self.fail_rollback:
            raise RuntimeError("connection is gone")

    async def execute(self, *_a: Any, **_k: Any) -> None:
        raise RuntimeError("connection is gone")

    async def commit(self) -> None:  # pragma: no cover
        raise RuntimeError("connection is gone")


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_rollback", [True, False])
async def test_close_cancelled_retries_with_a_fresh_session(db, fail_rollback) -> None:
    """L2: 捨てる・閉じるが失敗しても、新しいセッションで「途中で止まりました」に閉じる。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    run_id = run.id
    weeks = [dict(w) for w in run.weeks]
    await ms._close_cancelled(
        _BrokenSession(fail_rollback=fail_rollback),  # type: ignore[arg-type]
        run_id,
        weeks,
    )
    got = await db.get(KaipokeMonthSend, run_id, populate_existing=True)
    assert got.state == "failed" and got.error == ms.MSG_STALE
    assert all(w["state"] != "waiting" for w in got.weeks)


@pytest.mark.asyncio
async def test_due_tick_waits_when_the_start_lock_is_busy(db, monkeypatch) -> None:
    """L1: 予約の始まりで鍵が 10 秒取れなければ、次の回まで待つ (cron を落とさない)。"""
    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)

    async def busy(_db) -> None:
        raise ms.MonthSendError(409, ms.MSG_LOCK_BUSY)

    monkeypatch.setattr(ms, "_take_start_lock", busy)
    tick = await ms.run_due(db, now=at + timedelta(minutes=1))
    assert tick.started == [] and tick.waiting == [str(run.id)]
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "scheduled"


@pytest.mark.asyncio
async def test_step_returns_latest_week_results_across_the_retry_chain(db, fast) -> None:
    """もとの 1 回で結果不明 2 件・送り直しはきれい → 札の数も週の行も、結果不明 2 件のまま。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    first = await ms.run_month_send(
        db,
        run.id,
        FakeSteps(
            db,
            {
                weeks[0]: [("unknown", "register_failed"), ("unknown", "register_failed")],
                weeks[1]: [("failed", "user_not_found")],
            },
        ).steps(),
    )
    again = await ms.retry(db, run_id=first.id, mode="now", user_id=user.id)
    await ms.run_month_send(db, again.id, FakeSteps(db).steps())
    view = await ms.overview(db, run.month)
    assert view["latest"]["id"] == str(again.id)
    assert view["latest"]["totals"]["unknown"] == 0
    step = view["step"]
    assert step["totals"]["unknown"] == 2 and step["totals"]["failed"] == 0
    by_week = {w["week_start"]: w for w in step["weeks"]}
    assert [w["week_start"] for w in step["weeks"]] == sorted(by_week)
    assert set(by_week) == set(weeks)
    rows = by_week[weeks[0]]["failures"]
    assert [r["outcome"] for r in rows] == ["unknown", "unknown"]
    assert by_week[weeks[1]]["counts"]["failed"] == 0
    assert sum(len(w["failures"]) for w in step["weeks"]) == 2


async def _seed_changed_visit(db, month: str) -> None:
    office = Office(name="稲毛", code="INAGE-CH")
    db.add(office)
    await db.flush()
    patient = Patient(
        code="PT-MS-CH",
        name="山田　花子",
        status="active",
        insurance="medical",
        primary_office_id=office.id,
    )
    db.add(patient)
    await db.flush()
    first = date.fromisoformat(f"{month}-01")
    db.add(
        Visit(
            patient_id=patient.id,
            visit_date=first + timedelta(days=9),
            start_time=time(10, 0),
            end_time=time(10, 35),
            type="regular",
            status="planned",
            source="auto",
            required_staff_count=1,
        )
    )
    await db.commit()


@pytest.mark.asyncio
async def test_step_follows_the_retry_chain(db, fast) -> None:
    """M4・M7: 送り直しの後は、もとの 1 回の週も合わせて見る。変えたかは、もとの送り始めから。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    first = await ms.run_month_send(
        db,
        run.id,
        FakeSteps(
            db,
            {
                weeks[0]: [("success", None), ("excluded", "unassigned")],
                weeks[1]: [("failed", "entry_not_found")],
            },
        ).steps(),
    )
    assert ms.retry_weeks(first) == [weeks[1]]
    again = await ms.retry(db, run_id=first.id, mode="now", user_id=user.id)
    again = await ms.run_month_send(db, again.id, FakeSteps(db).steps())
    assert again.state == "completed"

    step = await ms.step_state(db, again, _today())
    assert step["state"] == "done"
    # 担当なしで送らなかった行は、もとの 1 回の週から数える (済みは止めない)。
    assert step["excluded"] == {"unassigned": 1}
    assert step["totals"]["failed"] == 0

    # もとの 1 回を送り始めた後・送り直しの前に変えた → 済みにしない。
    first.started_at = datetime.now(UTC) - timedelta(minutes=1)
    again.started_at = datetime.now(UTC) + timedelta(minutes=1)
    await db.commit()
    await _seed_changed_visit(db, run.month)
    step = await ms.step_state(db, again, _today())
    assert step["state"] == "not_done" and step["changed_after"] is True


@pytest.mark.asyncio
async def test_unknown_week_left_out_of_the_retry_keeps_not_done(db, fast) -> None:
    user = await _admin(db)
    run = await _start_now(db, user)
    weeks = [w["week_start"] for w in run.weeks]
    first = await ms.run_month_send(
        db,
        run.id,
        FakeSteps(
            db,
            {weeks[0]: [("unknown", "register_failed")], weeks[1]: [("failed", "user_not_found")]},
        ).steps(),
    )
    again = await ms.retry(db, run_id=first.id, mode="now", user_id=user.id)
    again = await ms.run_month_send(db, again.id, FakeSteps(db).steps())
    step = await ms.step_state(db, again, _today())
    assert step["state"] == "not_done"
    assert step["totals"]["unknown"] == 1 and step["totals"]["failed"] == 0


@pytest.mark.asyncio
async def test_cancelled_schedule_does_not_hide_the_last_send(db, fast) -> None:
    """M2: 取り消した予約は「最後に送った」にしない。前に送った 1 回をそのまま返す。"""
    user = await _admin(db)
    run = await _start_now(db, user)
    sent = await ms.run_month_send(db, run.id, FakeSteps(db).steps())
    sched = await ms.start(db, month=run.month, mode="tonight", user_id=user.id)
    view = await ms.overview(db, run.month)
    assert view["step"]["state"] == "scheduled"
    assert view["step"]["last_sent_at"] is not None
    await ms.cancel_schedule(db, run_id=sched.id)
    view = await ms.overview(db, run.month)
    assert view["latest"]["id"] == str(sent.id)
    assert view["last_schedule"]["state"] == "cancelled"
    assert view["step"]["state"] == "done"


@pytest.mark.asyncio
async def test_stop_and_cancel_are_state_conditional(db) -> None:
    """M11: 予約が送り始めた直後の［止める］は印になり、取り消しにはならない。"""
    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)
    await db.execute(
        update(KaipokeMonthSend)
        .where(KaipokeMonthSend.id == run.id)
        .values(state="running", started_at=datetime.now(UTC))
    )
    await db.commit()

    with pytest.raises(ms.MonthSendError) as e:
        await ms.cancel_schedule(db, run_id=run.id)
    assert e.value.status_code == 409
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "running" and got.stop_requested is False

    got = await ms.request_stop(db, run_id=run.id)
    assert got.state == "running" and got.stop_requested is True

    await db.execute(
        update(KaipokeMonthSend).where(KaipokeMonthSend.id == run.id).values(state="stopped")
    )
    await db.commit()
    with pytest.raises(ms.MonthSendError) as e:
        await ms.request_stop(db, run_id=run.id)
    assert e.value.status_code == 409
    with pytest.raises(ms.MonthSendError) as e:
        await ms.request_stop(db, run_id=uuid.uuid4())
    assert e.value.status_code == 404


@pytest.mark.asyncio
async def test_run_due_does_not_start_a_schedule_cancelled_meanwhile(db, monkeypatch) -> None:
    """M11: 予約を読んだ後・始める前に取り消されたら、始めない。"""
    from app.services.kaipoke import sources

    user = await _admin(db)
    run = await ms.start(db, month=_next_month(), mode="tonight", user_id=user.id)

    async def cancel_meanwhile(db_, **_k):
        await ms.cancel_schedule(db_, run_id=run.id)
        return []

    monkeypatch.setattr(sources, "active_rpa_jobs", cancel_meanwhile)
    at = run.scheduled_at if run.scheduled_at.tzinfo else run.scheduled_at.replace(tzinfo=UTC)
    tick = await ms.run_due(db, now=at + timedelta(minutes=1))
    assert tick.started == []
    got = await db.get(KaipokeMonthSend, run.id, populate_existing=True)
    assert got.state == "cancelled" and got.started_at is None


@pytest.mark.asyncio
async def test_week_and_actual_sends_wait_while_a_month_send_runs(client, db, stub_kaipoke) -> None:
    """M9: まとめて送っている間は、週ごとの送信と月の実績の送信を 409 で止める。"""
    user = await _admin(db)
    await _start_now(db, user)
    res = await client.post(
        f"{BASE}/apply",
        json={"sheetId": str(uuid.uuid4()), "dryRun": False},
        headers=_bearer(user),
    )
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == ms.MSG_SENDING_GUARD
    t = _today()
    prev = f"{t.year - (t.month == 1):04d}-{(t.month - 2) % 12 + 1:02d}"
    res = await client.post(
        f"/api/v1/monthly-actual/{prev}/apply", json={"dry_run": False}, headers=_bearer(user)
    )
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == ms.MSG_SENDING_GUARD
    # 止まっていないかを見るだけで、カイポケへは行かない。
    assert set(stub_kaipoke.calls) == {"status"}


@pytest.mark.asyncio
async def test_overview_lists_monthly_actual_schedules(db) -> None:
    """M10: 22 時に月の実績の予約も入っているかを画面に知らせる。"""
    from app.models.monthly_actual import MonthlyActualRun

    at = datetime.now(UTC) + timedelta(hours=2)
    db.add(MonthlyActualRun(month="2026-11", scheduled_at=at))
    await db.commit()
    view = await ms.overview(db, _next_month())
    assert [s["month"] for s in view["actual_schedules"]] == ["2026-11"]
    assert view["actual_schedules"][0]["scheduled_at"] is not None


@pytest.mark.asyncio
async def test_month_status_timing_with_800_visits(db) -> None:
    """L19: 800 件の訪問で、今月のようす (1 か月) を数える時間を測る (目安 2 秒以内)。"""
    mst.clear_cache()
    month = _next_month()
    first, last = ms.month_bounds(month)
    office = Office(name="稲毛", code="IN-PERF")
    db.add(office)
    await db.flush()
    staff = []
    for i in range(10):
        st = Staff(name=f"職員　{i:02d}", role="staff", primary_office_id=office.id)
        st.qualification = "看護師"
        db.add(st)
        staff.append(st)
    patients = []
    for i in range(40):
        pt = Patient(
            code=f"PT-PERF-{i:03d}",
            name=f"利用者　{i:03d}",
            status="active",
            insurance="medical",
            primary_office_id=office.id,
        )
        db.add(pt)
        patients.append(pt)
    await db.flush()
    days = (last - first).days + 1
    for n in range(800):
        db.add(
            Visit(
                patient_id=patients[n % 40].id,
                visit_date=first + timedelta(days=n % days),
                start_time=time(8 + (n // days) % 10, 0),
                end_time=time(8 + (n // days) % 10, 35),
                type="regular",
                status="planned",
                source="auto",
                required_staff_count=1,
                primary_staff_id=staff[n % 10].id,
            )
        )
    await db.commit()
    await save_snapshot(
        db,
        office_id=None,
        month=month,
        week_start=None,
        csv_text=",".join(HEADER) + "\r\n",
        source_op="test",
    )
    await db.commit()

    t0 = time_mod.perf_counter()
    got = await mst.month_status(db, month)
    elapsed = time_mod.perf_counter() - t0
    print(f"month_status 800 visits: {elapsed:.2f}s unsent={got['unsent']}")
    assert got["unsent"] > 0
    assert elapsed < 10.0  # 試験の機械の揺れを見込む。本番の目安は 2 秒以内。
    # 2 回目は前の答えを使う。
    t0 = time_mod.perf_counter()
    await mst.month_status(db, month)
    assert time_mod.perf_counter() - t0 < 1.0
