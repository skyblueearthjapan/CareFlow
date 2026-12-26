"""送っている途中でカイポケの確認画面が出たとき、済んだ行を捨てずに残りの理由を残す。

RPA は ``status: "completed"``・一番上に ``error_code: "human_check"``・済んだ行の結果を返す
(``error`` は ``result`` の中。月の実績の ``error`` は件数)。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.models.correction_sheet import CorrectionSheet
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_job import KaipokeJob, KaipokeJobItem
from app.models.monthly_actual import MonthlyActualRow
from app.models.staff import StaffEvent
from app.models.staff_event_kaipoke_delete import StaffEventKaipokeDelete
from app.services import kaipoke_client as kc
from app.services.kaipoke import leave_outbound as lo
from app.services.kaipoke import sources
from app.services.kaipoke.human_check import NOT_CONNECTED_MESSAGE
from app.services.kaipoke.sync_report_items import REASON_LABELS, classify_apply_detail
from app.services.monthly_actual import service as svc
from tests import test_kaipoke_events_outbound as eo
from tests import test_leave_outbound as leave
from tests import test_monthly_actual_api as ma
from tests import test_monthly_actual_kiroku2 as k2
from tests.test_kaipoke_human_check import BASE, REASON, Rpa, rpa  # noqa: F401 — fixture
from tests.test_kaipoke_smart_inbound import _bearer, _make_admin

NOT_SENT = "カイポケの確認画面が出たため、送っていません"
LOST = "カイポケのログインが切れたため送っていません"
HELD = "保っているログインでは動かせない処理のため、新しいログインはせずに止めました"


def _partial(job_id: str | None, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": True,
        "status": "completed",
        "job_id": job_id,
        "result": {
            "error": REASON,
            **result,
            "stopped": True,
            "stop_reason": "human_check",
            "error_code": "human_check",
        },
        "error_code": "human_check",
    }


async def _through(body: dict[str, Any]) -> dict[str, Any]:
    """本物の KaipokeClient の読み方を通す (外へは出ない)。"""
    client = kc.KaipokeClient(
        base_url="http://rpa.test",
        token="t",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body))
        ),
    )
    return await client.individual_tasks_apply_result()


@pytest.mark.asyncio
async def test_client_keeps_a_completed_result() -> None:
    body = _partial("j", {"results": [{"outcome": "added"}]})
    got = await _through(body)
    assert got == body
    assert kc.human_check_reason(got) == REASON
    # 月の実績の "error" は件数なので、理由は決まった文になる。
    assert kc.human_check_reason(_partial("j", {"error": 1})) == kc.HUMAN_CHECK_MESSAGE


@pytest.mark.asyncio
async def test_events_keep_sent_rows_and_deletes(client, db) -> None:
    stub = eo.StubKaipokeClient()
    kc.set_test_client(stub)  # type: ignore[arg-type]
    try:
        admin = await eo._make_user(db, "hc-events@example.com", "admin")
        staff = await eo._make_staff(db, "紐付 済子", kaipoke_internal="4601519")
        done = await eo._manual_event(db, staff, date(2026, 9, 9), "09:00", "09:15", "朝会")
        rest = await eo._manual_event(db, staff, date(2026, 9, 10), "09:00", "09:15", "研修")
        res = await client.post(
            eo.START_URL, headers=eo._bearer(admin), json={"weekStart": eo.WEEK.isoformat()}
        )
        job_id = res.json()["jobId"]
        job = await db.get(KaipokeJob, uuid.UUID(job_id))
        gone = StaffEventKaipokeDelete(
            external_id="5:4601519:2026-09-11",
            staff_id=staff.id,
            event_date=date(2026, 9, 11),
            start_time=time(9, 0),
            end_time=time(10, 0),
            requested_at=datetime.now(UTC),
            title="面談",
            status="pending",
            job_id=job.id,
        )
        db.add(gone)
        await db.flush()
        job.params = {**job.params, "delete_refs": [str(gone.id)]}
        await db.commit()
        key = "900001:4601519:2026-09-09"
        stub.result_responses = [
            await _through(
                _partial(
                    job_id,
                    {
                        "total": 3,
                        "ok": 2,
                        "results": [
                            {"external_ref": str(gone.id), "outcome": "deleted"},
                            {
                                "external_ref": str(done.id),
                                "outcome": "added",
                                "external_key": key,
                            },
                            {
                                "external_ref": str(rest.id),
                                "outcome": "failed",
                                "reason": "not_attempted_page_broken",
                                "error": NOT_SENT,
                            },
                        ],
                    },
                )
            )
        ]
        for _ in range(2):  # 2 回目は残した結果から (冪等)
            body = (await client.get(eo._status_url(job_id), headers=eo._bearer(admin))).json()
            assert body["status"] == "completed" and body["error"] == REASON
            assert body["summary"]["promoted"] == 1 and body["summary"]["deleted"] == 1
            assert body["deleteResults"][0]["outcome"] == "deleted"
        for row in (done, rest, gone, job):
            await db.refresh(row)
        assert (done.source, done.external_id) == ("kaipoke", key)
        assert (rest.source, rest.external_id) == ("manual", None)
        reasons = {
            (i.content or {}).get("reason")
            for i in await db.scalars(select(KaipokeJobItem).where(KaipokeJobItem.job_id == job.id))
        }
        assert "human_check" in reasons and "not_attempted_page_broken" not in reasons
        assert gone.status == "sent" and gone.sent_at is not None
        assert job.result_summary["error_code"] == "human_check"
    finally:
        kc.set_test_client(None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("note", "shown"),
    [
        (NOT_SENT, NOT_SENT),
        (LOST, "カイポケとのつながりが切れたため、送っていません"),
        (HELD, "今のつながり方では送れない処理のため、送っていません"),
    ],
)
async def test_leave_keeps_sent_day_and_external_id(db, monkeypatch, note, shown) -> None:
    monkeypatch.setattr(lo, "APPLY_POLL_SECONDS", 0.0)
    monkeypatch.setattr(sources, "RETRY_INTERVAL_SECONDS", 0.0)
    staff = await leave._staff(db)
    db.add_all(
        [leave._override(staff.id, d, "off") for d in (leave.WED, leave.THU, leave.NEXT_WED)]
    )
    await db.commit()
    await leave._compared(db)
    started = await leave._start(db)

    class Stopping(leave._Rpa):
        """1 週目の 2 件目で確認画面が出て、その後は停止中になる RPA。"""

        blocked = False

        async def status(self) -> dict[str, Any]:
            return {
                "current_task": {"running": False},
                "human_check": {"blocked": self.blocked, "since": None, "persisted": True},
            }

        async def individual_tasks_apply_result(self) -> dict[str, Any]:
            normal = await super().individual_tasks_apply_result()
            self.blocked = True
            results = normal["result"]["results"]
            results[1] = {
                "external_ref": results[1]["external_ref"],
                "outcome": "failed",
                "reason": "not_attempted_page_broken",
                "error": note,
            }
            return await _through(_partial(normal["job_id"], {"results": results}))

    fake = Stopping()
    job = await lo.run_leave_outbound(db, fake, started.job.id)  # type: ignore[arg-type]
    first = await leave._record(db, staff.id, leave.WED)
    assert first.sent_type == "off" and first.sent_at is not None
    assert first.kaipoke_external_id.endswith(leave.WED.isoformat())
    for day in (leave.THU, leave.NEXT_WED):
        assert (await leave._record(db, staff.id, day)).sent_type is None
    assert len(fake.applied) == 1  # 次の週は頼まない
    assert [i["outcome"] for i in job.result_summary["items"]] == ["sent", "failed", "failed"]
    assert job.result_summary["items"][1]["reason"] == shown
    assert REASON in str(job.result_summary["failed"])
    events = await db.scalars(select(StaffEvent.external_id).where(StaffEvent.title == "休み"))
    assert first.kaipoke_external_id in events.all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stale_poll", "note", "reason", "care_note"),
    [
        (False, NOT_SENT, "human_check", None),
        (True, NOT_SENT, "human_check", None),
        (False, LOST, "login_lost", None),
        # 確認画面が出た行が 1 つでもあれば、ジョブの理由は確認画面。
        (False, LOST, "login_lost", NOT_SENT),
    ],
)
async def test_monthly_actual_keeps_done_rows_and_skips_the_next_phase(
    client, db, monkeypatch, stale_poll, note, reason, care_note
) -> None:
    monkeypatch.setattr(svc, "APPLY_POLL_SECONDS", 0.0)
    monkeypatch.setattr(sources, "RETRY_INTERVAL_SECONDS", 0.0)

    async def no_background(*, job_id, client):
        return None

    monkeypatch.setattr(svc, "run_apply_job", no_background)

    class Stopping(k2.FakeKaipoke):
        async def actual_time_result(self) -> dict[str, Any]:
            normal = await super().actual_time_result()
            if normal["result"]["dry_run"]:
                return normal
            details = normal["result"]["details"]
            assert len(details) == 2
            details.sort(key=lambda d: "care_record_status" in d)  # 記録書Ⅱもある行を後に
            details[1] = {
                **details[1],
                "status": "skipped",
                "reason": "human_check",
                "message": note,
                "care_record_status": "skipped",
                "care_record_reason": "human_check",
                "care_record_detail": {"message": care_note} if care_note else None,
            }
            return await _through(
                _partial(
                    normal["job_id"],
                    {"total": 2, "success": 1, "skipped": 1, "error": 0, "details": details},
                )
            )

    fake = Stopping()
    try:
        admin, _ = await k2._setup(client, db, fake)
        await k2._apply(client, db, admin, fake, dry_run=True)
        fake.calls.clear()
        res = await client.post(
            f"{ma.URL}/apply", json={"dry_run": False}, headers=ma._bearer(admin)
        )
        job_id = uuid.UUID(res.json()["job_id"])
        if stale_poll:
            # 背景が止まっていて、状態の API が決着させるとき。
            items = svc.build_rpa_items(
                await svc._rows_of_job(db, await db.get(KaipokeJob, job_id))
            )
            job = await db.get(KaipokeJob, job_id)
            actual_ids, _, _ = svc.job_row_ids(job)
            await fake.actual_time_apply(
                {
                    "job_id": svc.rpa_job_id(job_id, svc.PHASE_ACTUAL),
                    "dry_run": False,
                    "items": [i for i in items if i["item_id"] in actual_ids],
                }
            )
            assert await svc._touch(db, job_id, rpa_started=True)
            monkeypatch.setattr(svc, "STALE_POLLER_MINUTES", -1)
            await svc.poll_apply_status(db, fake, await svc.get_run(db, ma.MONTH))  # type: ignore[arg-type]
            job = await db.get(KaipokeJob, job_id, populate_existing=True)
        else:
            job = await svc.run_apply(db, fake, job_id)  # type: ignore[arg-type]
        assert fake.calls == ["actual"] and fake.exports == []  # 記録書Ⅱの口・確かめへ進まない
        assert job.status == "failed"
        assert job.result_summary["error"] == (
            NOT_CONNECTED_MESSAGE
            if reason == "login_lost" and not care_note
            else kc.HUMAN_CHECK_MESSAGE
        )
        rows = {
            r.apply_status: r
            for r in (
                await db.scalars(
                    select(MonthlyActualRow).where(MonthlyActualRow.applied_at.is_not(None))
                )
            ).all()
        }
        assert set(rows) == {"success", "skipped"}
        assert rows["skipped"].apply_reason == reason
        assert rows["skipped"].apply_message == note
        # 文の無い記録書Ⅱも同じ訳
        assert rows["skipped"].care_record_reason == ("human_check" if care_note else reason)
        assert "success" in str(job.result_summary["sent_results"])
        waiting = await db.scalars(
            select(MonthlyActualRow).where(MonthlyActualRow.care_record_status == "queued")
        )
        assert waiting.all() == []  # 送っていない記録書Ⅱは待ちのまま残さない
    finally:
        kc.set_test_client(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [True, False])
async def test_monthly_actual_job_reason_when_it_stops_after_the_last_row(
    client, db, monkeypatch, lost
) -> None:
    """最後の行を書いた後に切れたら、送っていない行が無くても、ジョブの理由はつながり切れ。"""
    monkeypatch.setattr(svc, "APPLY_POLL_SECONDS", 0.0)
    monkeypatch.setattr(sources, "RETRY_INTERVAL_SECONDS", 0.0)

    async def no_background(*, job_id, client):
        return None

    monkeypatch.setattr(svc, "run_apply_job", no_background)

    class Stopping(k2.FakeKaipoke):
        async def actual_time_result(self) -> dict[str, Any]:
            normal = await super().actual_time_result()
            if normal["result"]["dry_run"]:
                return normal
            out = _partial(normal["job_id"], {**normal["result"], "error": 0})
            if lost:
                out["result"]["login_lost"] = True
            return await _through(out)

    fake = Stopping()
    try:
        admin, _ = await k2._setup(client, db, fake)
        await k2._apply(client, db, admin, fake, dry_run=True)
        res = await client.post(
            f"{ma.URL}/apply", json={"dry_run": False}, headers=ma._bearer(admin)
        )
        job = await svc.run_apply(db, fake, uuid.UUID(res.json()["job_id"]))  # type: ignore[arg-type]
        assert job.status == "failed"
        assert job.result_summary["error"] == (
            NOT_CONNECTED_MESSAGE if lost else kc.HUMAN_CHECK_MESSAGE
        )
    finally:
        kc.set_test_client(None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("note", "reason"), [(NOT_SENT, "human_check"), (LOST, "login_lost")])
async def test_expand_keeps_done_users_and_is_not_expanded(
    client,
    db,
    rpa: Rpa,  # noqa: F811
    note,
    reason,
) -> None:
    admin = await _make_admin(db)
    job = KaipokeJob(
        job_type="fetch",
        status="running",
        week_start=date(2026, 12, 28),
        params={"op": "expand", "month": "2027-01", "async": True},
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.commit()
    users = [
        {"index": 1, "name": "試験 一郎", "user_id": "101", "status": "success"},
        {
            "index": 2,
            "name": "試験 二郎",
            "user_id": "102",
            "status": "not_attempted",
            "reason": "human_check",
            "message": note,
        },
    ]
    rpa.replies["/api/expand/result"] = httpx.Response(
        200, json=_partial(str(job.id), {"success": 1, "not_attempted": 1, "users": users})
    )
    res = await client.get(
        f"{BASE}/expand-status", params={"month": "2027-01"}, headers=_bearer(admin)
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["jobStatus"] == "failed" and body["error"] == REASON
    assert body["expanded"] is False and body["interrupted"] is True
    assert [(u["userId"], u["status"]) for u in body["users"]] == [
        ("101", "success"),
        ("102", "not_attempted"),
    ]
    assert body["users"][1]["reason"] == reason


@pytest.mark.asyncio
async def test_week_send_keeps_details_with_the_reason(client, db, rpa: Rpa) -> None:  # noqa: F811
    admin = await _make_admin(db)
    monday = date(2026, 12, 21)
    sheet = CorrectionSheet(target_month="2026-12", week_start=monday, status="applying")
    snap = KaipokeCsvSnapshot(
        month="2026-12",
        week_start=monday,
        fetched_at=datetime.now(UTC),
        csv_text="x",
        row_count=1,
        source_op="diff-local",
        division="plan",
    )
    db.add_all([sheet, snap])
    await db.flush()
    job = KaipokeJob(
        job_type="push",
        status="running",
        week_start=monday,
        params={"op": "apply", "month": "2026-12", "dry_run": False, "sheet_id": str(sheet.id)},
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.commit()
    details = [
        {"date": "22", "user": "試験　一郎", "action": "add", "status": "success"},
        {
            "date": "23",
            "user": "試験　二郎",
            "action": "add",
            "status": "skipped",
            "reason": "not_attempted_page_broken",
            "message": NOT_SENT,
        },
    ]
    rpa.replies["/api/apply/result"] = httpx.Response(
        200, json=_partial(None, {"success": 1, "skipped": 1, "details": details})
    )
    assert (await client.get(f"{BASE}/live", headers=_bearer(admin))).status_code == 200
    await db.refresh(job)
    assert job.status == "failed"
    assert job.result_summary["error"] == REASON
    assert job.result_summary["error_code"] == "human_check"
    assert [d["status"] for d in job.result_summary["result"]["details"]] == ["success", "skipped"]
    # 送れた行があるので、送る前の姿 (保存した CSV) は捨てる。残すと同じ行をもう一度送れてしまう。
    await db.refresh(sheet)
    assert sheet.status == "failed"
    assert (await db.scalars(select(KaipokeCsvSnapshot.id))).all() == []

    # 停止を解いた後も、同じシートは送り直せない (読み直しを求める)。
    rpa.blocked = False
    rpa.calls.clear()
    res = await client.post(
        f"{BASE}/apply",
        headers=_bearer(admin),
        json={"sheetId": str(sheet.id), "month": "2026-12", "dryRun": False},
    )
    assert res.status_code == 409 and "読み直して" in res.json()["detail"], res.text
    assert rpa.work == []


@pytest.mark.parametrize(
    ("reason", "message", "want"),
    [
        ("not_attempted_page_broken", NOT_SENT, "human_check"),
        ("not_attempted_page_broken", NOT_SENT.replace("、", ""), "human_check"),
        ("not_attempted_page_broken", LOST, "login_lost"),
        ("not_attempted_page_broken", HELD, "login_held"),
        ("not_attempted_page_broken", "通信の失敗が続いたため", "not_attempted_page_broken"),
        ("not_attempted_page_broken", "前の行が書いたか分からない", "not_attempted_after_unknown"),
    ],
)
def test_row_reason_is_read_from_the_message(reason, message, want) -> None:
    outcome, got, label = classify_apply_detail(
        {"status": "skipped", "reason": reason, "message": message}
    )
    assert (outcome, got) == ("failed", want)
    assert label == REASON_LABELS[want]


@pytest.mark.asyncio
async def test_unknown_status_fields_are_ignored(client, db, rpa: Rpa) -> None:  # noqa: F811
    admin = await _make_admin(db)
    state = {"blocked": True, "since": "2026-12-26T09:00:00+09:00", "persisted": False, "x": [1]}
    rpa.replies["/api/status"] = httpx.Response(
        200, json={"current_task": {"running": False}, "human_check": state}
    )
    live = (await client.get(f"{BASE}/live", headers=_bearer(admin))).json()
    assert live["humanCheck"]["blocked"] is True
    rpa.replies["/api/human-check/clear"] = httpx.Response(
        200, json={"success": True, "human_check": {**state, "blocked": False, "since": None}}
    )
    res = await client.post(f"{BASE}/human-check/clear", headers=_bearer(admin))
    assert res.status_code == 200, res.text
