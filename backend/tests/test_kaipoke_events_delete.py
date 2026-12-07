"""イベントをカイポケから消す (控え・取り込みで戻さない・送る窓・結果) のテスト.

正典 = docs/plans/kaipoke-event-delete-design-2026-12-06.md §3-2・§4 (PO 12/6)。

検証観点:
  1. 消す: kaipoke 行だけ控えができる / manual・fixed・番号なし・形違いは作らない /
     同じ番号の「まだ消す」は 1 行
  2. 取り込み: 「まだ消す」の番号は add にしない (数える) / sent・withdrawn は今までどおり add /
     プレビュー後に消した行も apply で戻さない / 取り込みの削除・送信の重複片づけは控えを作らない
  3. プレビュー: 週の範囲 / 過ぎた日も送れて「過ぎた日の予定です」を添える (PO 12/6) /
     送っている途中の控えは送れない
  4. 送る: deletes は items と別 / 選んだものだけ / 3 件まで / 消すだけでも送れる /
     過ぎた日も送る / 月をまとめて送っている間は 409
  5. 結果: deleted・already_gone → sent / failed → failed と理由 / 返りに無い → そのまま
  6. 取りやめ: withdrawn → 次の取り込みで戻る / 2 回目は 409 / 送っている途中は 409
  7. 休みの送信が作った行は消さない (409・控えなし) / 同時に消して控えがぶつかったら 409
  8. カイポケで人が先に消した: 取り込みのプレビューは控えを書き換えない (読むだけ)。
     読めた日に番号が無い控えは数え、送る窓の行に「カイポケに見当たりません」を添える
  9. ●未送信の帯: 「まだ消す」の件数を別に返す (events には入れない)
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from app.api.v1 import integrations as integrations_module
from app.core.security import create_access_token, hash_password
from app.models import KaipokeJob, Staff, User
from app.models.staff import StaffEvent
from app.models.staff_event_kaipoke_delete import StaffEventKaipokeDelete
from app.services import kaipoke_client as kc_module

WEEK = date(2026, 12, 7)  # 月曜
TODAY = date(2026, 12, 8)  # 火曜 (12/7 は「今日より前」)
KID = "4601519"
PREVIEW_URL = "/api/v1/integrations/events-outbound-preview"
START_URL = "/api/v1/integrations/events-outbound-apply/start"


def _status_url(job_id: str) -> str:
    return f"/api/v1/integrations/events-outbound-apply/status/{job_id}"


def _withdraw_url(delete_id: str) -> str:
    return f"/api/v1/staff/event-kaipoke-deletes/{delete_id}/withdraw"


class StubKaipokeClient:
    """individual_tasks_apply / result だけ差し替える最小スタブ。

    ``delete_outcomes`` に入れた控えだけ削除の結果を返す (入れなければ返さない = 古い RPA)。
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.async_job_id: str | None = None
        self.delete_outcomes: dict[str, dict[str, Any]] = {}
        # 取り込みのプレビュー (同期版) が読む個別業務と、表示できた日
        self.tasks: list[dict[str, Any]] = []
        self.week_dates: list[str] | None = None
        # RPA を呼んだ順を残す (送るジョブの commit との前後を見る)
        self.order: list[str] | None = None

    async def individual_tasks(
        self, payload: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"success": True, "tasks": list(self.tasks)}
        if self.week_dates is not None:
            result["week_dates"] = list(self.week_dates)
        return {"success": True, "result": result}

    async def aclose(self) -> None:  # pragma: no cover
        pass

    async def individual_tasks_apply(
        self, payload: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        self.calls.append(dict(payload))
        if self.order is not None:
            self.order.append("rpa")
        self.async_job_id = str(payload.get("job_id") or "") or None
        return {"success": True, "async": True, "job_id": self.async_job_id}

    async def individual_tasks_apply_result(self) -> dict[str, Any]:
        last = self.calls[-1]
        results: list[dict[str, Any]] = []
        for n, it in enumerate(last.get("items") or [], start=1):
            results.append(
                {
                    "external_ref": it["external_ref"],
                    "outcome": "added",
                    "external_key": f"{900000 + n}:{it['staff_internal_id']}:{it['date']}",
                }
            )
        for d in last.get("deletes") or []:
            out = self.delete_outcomes.get(d["external_ref"])
            if out is not None:
                results.append({"external_ref": d["external_ref"], **out})
        return {
            "success": True,
            "status": "completed",
            "job_id": self.async_job_id,
            "result": {"success": True, "total": len(results), "ok": 0, "results": results},
        }


@pytest.fixture
def stub_kaipoke():
    stub = StubKaipokeClient()
    kc_module.set_test_client(stub)  # type: ignore[arg-type]
    try:
        yield stub
    finally:
        kc_module.set_test_client(None)


@pytest.fixture
def fixed_today(monkeypatch):
    monkeypatch.setattr(integrations_module, "jst_today", lambda: TODAY)


async def _admin(db, email: str = "ed-admin@example.com") -> User:
    user = User(email=email, password_hash=hash_password("x"), role="admin")
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=user.id, role=user.role, staff_id=user.staff_id)
    return {"Authorization": f"Bearer {token}"}


async def _staff(db, name: str = "消す 花子") -> Staff:
    s = Staff(name=name)
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


async def _event(
    db,
    staff: Staff,
    d: date,
    *,
    source: str = "kaipoke",
    external_id: str | None = None,
    start: tuple[int, int] = (9, 0),
    end: tuple[int, int] = (9, 30),
    title: str = "朝会",
) -> StaffEvent:
    if source == "kaipoke" and external_id is None:
        external_id = f"555:{KID}:{d.isoformat()}"
    ev = StaffEvent(
        staff_id=staff.id,
        event_type="event",
        starts_at=datetime(d.year, d.month, d.day, *start),
        ends_at=datetime(d.year, d.month, d.day, *end),
        title=title,
        source=source,
        external_id=external_id,
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)
    return ev


async def _delete(client, admin: User, ev: StaffEvent) -> None:
    res = await client.delete(f"/api/v1/staff/{ev.staff_id}/events/{ev.id}", headers=_bearer(admin))
    assert res.status_code == 204, res.text


async def _tombstones(db) -> list[StaffEventKaipokeDelete]:
    stmt = select(StaffEventKaipokeDelete).execution_options(populate_existing=True)
    return list((await db.scalars(stmt)).all())


def _task(staff_name: str, d: date, task_id: str = "555") -> dict[str, Any]:
    return {
        "staff_kaipoke_id": KID,
        "staff_name": staff_name,
        "date": d.isoformat(),
        "start": "09:00",
        "end": "09:30",
        "title": "朝会",
        "kaipoke_task_id": task_id,
        "external_key": f"{task_id}:{KID}:{d.isoformat()}",
    }


# ---------------------------------------------------------------------------
# 1) 消す → 控え
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_kaipoke_event_records_tombstone(client, db) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    ev = await _event(db, staff, date(2026, 12, 9))

    await _delete(client, admin, ev)

    rows = await _tombstones(db)
    assert len(rows) == 1
    t = rows[0]
    assert t.status == "pending"
    assert t.external_id == f"555:{KID}:2026-12-09"
    assert t.staff_id == staff.id
    assert t.staff_event_id == ev.id
    assert t.event_date == date(2026, 12, 9)
    assert (t.start_time.hour, t.start_time.minute) == (9, 0)
    assert (t.end_time.hour, t.end_time.minute) == (9, 30)
    assert t.title == "朝会"
    assert t.requested_by_user_id == admin.id
    stmt = select(StaffEvent).where(StaffEvent.id == ev.id)
    assert await db.scalar(stmt.execution_options(populate_existing=True)) is None


@pytest.mark.asyncio
async def test_delete_non_kaipoke_or_bad_id_makes_no_tombstone(client, db) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    manual = await _event(db, staff, d, source="manual")
    fixed = await _event(db, staff, d, source="fixed", external_id=f"{staff.id}:{d}")
    # 職員の内部 ID が無い (番号の形が違う) kaipoke 行・番号の無い kaipoke 行
    bad = await _event(db, staff, d, external_id="555:abc:2026-12-09", title="形違い")
    none = await _event(db, staff, d, title="番号なし")
    none.external_id = None
    await db.commit()

    for ev in (manual, fixed, bad, none):
        await _delete(client, admin, ev)

    assert await _tombstones(db) == []


@pytest.mark.asyncio
async def test_same_external_id_keeps_one_pending(client, db) -> None:
    from app.services.kaipoke.events_delete import record_kaipoke_delete

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    ev = await _event(db, staff, d)
    await _delete(client, admin, ev)
    # 同じ番号の行がもう一度できて、また消した (控えは 2 行にしない)
    again = StaffEvent(
        staff_id=staff.id,
        event_type="event",
        starts_at=datetime(2026, 12, 9, 9, 0),
        ends_at=datetime(2026, 12, 9, 9, 30),
        title="朝会",
        source="kaipoke",
        external_id=ev.external_id,
    )
    (first,) = await _tombstones(db)
    got = await record_kaipoke_delete(db, again, user_id=admin.id, now=datetime.now(UTC))
    assert got is not None and got.id == first.id
    assert [r.status for r in await _tombstones(db)] == ["pending"]


# ---------------------------------------------------------------------------
# 2) 取り込みで戻さない
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inbound_plan_does_not_resurrect_pending_tombstone(client, db) -> None:
    from app.services.kaipoke.events_inbound import build_events_plan

    admin = await _admin(db)
    staff = await _staff(db)
    d1, d2, d3 = date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)
    evs = [await _event(db, staff, d) for d in (d1, d2, d3)]
    for ev in evs:
        await _delete(client, admin, ev)
    rows = {r.event_date: r for r in await _tombstones(db)}
    rows[d2].status = "sent"
    rows[d3].status = "withdrawn"
    await db.commit()

    plan = await build_events_plan(
        db, week_start=WEEK, tasks=[_task(staff.name, d) for d in (d1, d2, d3)]
    )
    adds = {c.date for c in plan.changes if c.action == "add"}
    assert adds == {d2, d3}
    assert plan.pending_kaipoke_deletes == 1


@pytest.mark.asyncio
async def test_inbound_apply_skips_tombstoned_add(client, db) -> None:
    """プレビューの後に消した行は、エコーバックの add でも戻さない。"""
    from app.services.kaipoke.events_inbound import (
        apply_events_changes,
        build_events_plan,
    )

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    plan = await build_events_plan(db, week_start=WEEK, tasks=[_task(staff.name, d)])
    assert [c.action for c in plan.changes] == ["add"]
    summary = await apply_events_changes(
        db, week_start=WEEK, changes=plan.changes, dry_run=False, now=datetime.now(UTC)
    )
    await db.commit()
    assert summary.added == 1
    ev = await db.scalar(select(StaffEvent).where(StaffEvent.source == "kaipoke"))
    assert ev is not None

    await _delete(client, admin, ev)
    summary = await apply_events_changes(
        db, week_start=WEEK, changes=plan.changes, dry_run=False, now=datetime.now(UTC)
    )
    await db.commit()
    assert summary.added == 0 and summary.skipped == 1
    assert "カイポケから消す予定" in summary.results[0].detail
    assert await db.scalar(select(StaffEvent).where(StaffEvent.source == "kaipoke")) is None


@pytest.mark.asyncio
async def test_inbound_delete_and_outbound_dedupe_make_no_tombstone(client, db) -> None:
    from app.services.kaipoke.events_inbound import (
        apply_events_changes,
        build_events_plan,
    )
    from app.services.kaipoke.events_outbound import promote_sent_events

    staff = await _staff(db)
    d = date(2026, 12, 9)
    await _event(db, staff, d)
    # カイポケで消えた → 取り込みの削除
    plan = await build_events_plan(db, week_start=WEEK, tasks=[])
    assert [c.action for c in plan.changes] == ["delete"]
    await apply_events_changes(
        db, week_start=WEEK, changes=plan.changes, dry_run=False, now=datetime.now(UTC)
    )
    await db.commit()

    # 送った後の重複の片づけ (manual 行を消す)
    kept = await _event(db, staff, d)
    manual = await _event(db, staff, d, source="manual")
    await promote_sent_events(
        db,
        [
            {
                "external_ref": str(manual.id),
                "outcome": "skipped_duplicate",
                "external_key": kept.external_id,
            }
        ],
    )
    await db.commit()

    assert await _tombstones(db) == []


# ---------------------------------------------------------------------------
# 3) プレビュー
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_lists_delete_rows(client, db, fixed_today) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    past = date(2026, 12, 7)
    future = date(2026, 12, 9)
    next_week = date(2026, 12, 15)
    evs = [await _event(db, staff, d) for d in (past, future, next_week)]
    for ev in evs:
        await _delete(client, admin, ev)

    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["maxDeletesPerSend"] == 3
    by_date = {r["date"]: r for r in body["deletes"]}
    assert set(by_date) == {past.isoformat(), future.isoformat()}  # 次の週は出さない
    assert by_date[future.isoformat()]["sendable"] is True
    assert by_date[future.isoformat()]["staffName"] == staff.name
    assert by_date[future.isoformat()]["start"] == "09:00"
    assert by_date[future.isoformat()]["status"] == "pending"
    # 過ぎた日も送れる (PO 12/6)。一言だけ添える
    assert by_date[past.isoformat()]["sendable"] is True
    assert by_date[past.isoformat()]["note"] == "過ぎた日の予定です"
    assert by_date[past.isoformat()]["reason"] is None
    assert by_date[future.isoformat()]["note"] is None
    assert body["deleteSendableCount"] == 2


@pytest.mark.asyncio
async def test_preview_shows_failed_with_reason_label(client, db, fixed_today) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)
    t.status = "failed"
    t.last_reason = "shared_detail"
    await db.commit()

    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    (row,) = res.json()["deletes"]
    assert row["status"] == "failed"
    assert row["sendable"] is True
    assert row["lastReason"] == "shared_detail"
    assert "続いた日" in row["lastReasonLabel"]


# ---------------------------------------------------------------------------
# 4) 送る・5) 結果
# ---------------------------------------------------------------------------


async def _four_tombstones(client, db, admin: User, staff: Staff) -> list[str]:
    evs = [await _event(db, staff, date(2026, 12, day)) for day in (8, 9, 10, 11)]
    for ev in evs:
        await _delete(client, admin, ev)
    rows = sorted(await _tombstones(db), key=lambda r: r.event_date)
    return [str(r.id) for r in rows]


@pytest.mark.asyncio
async def test_start_sends_deletes_separately_max_three(
    client, db, stub_kaipoke, fixed_today
) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    ids = await _four_tombstones(client, db, admin, staff)

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": ids},
    )
    assert res.status_code == 202, res.text
    assert res.json()["count"] == 0
    assert res.json()["deleteCount"] == 3
    body = stub_kaipoke.calls[-1]
    assert body["items"] == []
    assert [d["external_ref"] for d in body["deletes"]] == ids[:3]
    first = body["deletes"][0]
    assert first == {
        "external_ref": ids[0],
        "external_key": f"555:{KID}:2026-12-08",
        "date": "2026-12-08",
        "start": "09:00",
        "end": "09:30",
        "title": "朝会",
    }


@pytest.mark.asyncio
async def test_start_without_delete_ids_sends_no_deletes(
    client, db, stub_kaipoke, fixed_today
) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))

    # 追加も削除も選んでいない → 送るものなし
    res = await client.post(START_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    assert res.status_code == 422
    assert stub_kaipoke.calls == []


@pytest.mark.asyncio
async def test_start_sends_past_delete(client, db, stub_kaipoke, fixed_today) -> None:
    """過ぎた日の控えも、人が選べば送る (PO 12/6・Q3 を変えた)。"""
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 7)))
    (t,) = await _tombstones(db)

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    assert res.status_code == 202, res.text
    assert res.json()["deleteCount"] == 1
    assert [d["date"] for d in stub_kaipoke.calls[-1]["deletes"]] == ["2026-12-07"]


async def _running_month_send(db) -> None:
    from app.models.kaipoke_month_send import KaipokeMonthSend

    now = datetime.now(UTC)
    db.add(
        KaipokeMonthSend(
            month="2026-12", state="running", mode="now", started_at=now, heartbeat_at=now
        )
    )
    await db.commit()


@pytest.mark.asyncio
async def test_start_waits_while_month_send_runs(client, db, stub_kaipoke, fixed_today) -> None:
    """月をまとめて送っている間は、消すも追加も送らない (409・設計 §3-3)。"""
    from app.services.kaipoke import month_send as ms

    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)
    await _running_month_send(db)

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == ms.MSG_SENDING_GUARD
    assert stub_kaipoke.calls == []


@pytest.mark.asyncio
async def test_start_commits_job_before_calling_rpa(
    client, db, stub_kaipoke, fixed_today, monkeypatch
) -> None:
    """送るジョブを commit して (月をまとめて送るの鍵を外して) から RPA を呼ぶ。

    RPA の起動 (最大 30 秒) の間、月をまとめて送るを鍵で待たせない。月をまとめて送るの
    「始める」は鍵の中で active_rpa_jobs を見るので、commit 済みのジョブで 409 になる。
    """
    from app.services.kaipoke.sources import active_rpa_jobs

    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)

    order: list[str] = []
    stub_kaipoke.order = order
    real_commit = integrations_module._commit_or_409

    async def spy_commit(db_) -> None:
        await real_commit(db_)
        order.append("commit")

    monkeypatch.setattr(integrations_module, "_commit_or_409", spy_commit)
    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    assert res.status_code == 202, res.text
    assert order[:2] == ["commit", "rpa"]
    jobs = [j for j in await active_rpa_jobs(db) if (j.params or {}).get("op") == "events-outbound"]
    assert [str(j.id) for j in jobs] == [res.json()["jobId"]]


@pytest.mark.asyncio
async def test_status_settles_delete_results(client, db, stub_kaipoke, fixed_today) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    # 追加も一緒に送る (内部 ID は取込済みの行から引く)
    await _event(db, staff, date(2026, 11, 2), title="過去取込")
    manual = await _event(db, staff, date(2026, 12, 12), source="manual", title="研修")
    ids = await _four_tombstones(client, db, admin, staff)

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={
            "weekStart": WEEK.isoformat(),
            "eventIds": [str(manual.id)],
            "deleteIds": ids[:3],
        },
    )
    assert res.status_code == 202, res.text
    job_id = res.json()["jobId"]
    stub_kaipoke.delete_outcomes = {
        ids[0]: {"outcome": "deleted"},
        ids[1]: {"outcome": "failed", "reason": "shared_detail"},
        # ids[2] は返らない (古い RPA と同じ)
    }

    res = await client.get(_status_url(job_id), headers=_bearer(admin))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "completed"
    assert body["summary"]["promoted"] == 1  # 追加の昇格は今までどおり
    assert body["summary"]["missing"] == 0  # 削除の返りを追加の昇格に混ぜない
    assert body["summary"]["deleted"] == 1
    assert body["summary"]["delete_failed"] == 1
    assert body["summary"]["delete_not_returned"] == 1
    assert [r["external_ref"] for r in body["results"]] == [str(manual.id)]
    by_id = {r["deleteId"]: r for r in body["deleteResults"]}
    assert by_id[ids[0]]["outcome"] == "deleted"
    assert by_id[ids[1]]["outcome"] == "failed"
    assert "続いた日" in by_id[ids[1]]["reasonLabel"]
    assert by_id[ids[2]]["outcome"] == "not_returned"
    assert "消せていない扱い" in by_id[ids[2]]["reasonLabel"]

    rows = {str(r.id): r for r in await _tombstones(db)}
    assert rows[ids[0]].status == "sent"
    assert rows[ids[0]].sent_at is not None
    assert rows[ids[1]].status == "failed"
    assert rows[ids[1]].last_reason == "shared_detail"
    assert rows[ids[2]].status == "pending"  # 送れたことにしない
    assert rows[ids[2]].last_reason == "no_delete_result"
    assert rows[ids[3]].status == "pending"  # 選ばれなかった (4 件目)
    assert all(rows[i].job_id is not None for i in ids[:3])

    # 連携結果レポートの明細も、削除の返りが無い行は「送れていない」扱い
    from app.models.kaipoke_job import KaipokeJobItem

    items = (
        await db.scalars(select(KaipokeJobItem).where(KaipokeJobItem.job_id.is_not(None)))
    ).all()
    by_ext = {(i.content or {}).get("external_id"): i for i in items}
    assert by_ext[ids[0]].status == "success"
    assert by_ext[ids[1]].status == "failed"
    assert by_ext[ids[2]].status == "skipped"
    assert by_ext[ids[2]].content["reason"] == "no_delete_result"

    # 完了後の再ポーリングも削除の結果を返す (冪等)
    res = await client.get(_status_url(job_id), headers=_bearer(admin))
    assert len(res.json()["deleteResults"]) == 3

    # 送れた控えは窓に出ない・失敗と未送信は出る
    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    shown = {r["deleteId"] for r in res.json()["deletes"]}
    assert shown == {ids[1], ids[2], ids[3]}


@pytest.mark.asyncio
async def test_already_gone_counts_as_sent(client, db, stub_kaipoke, fixed_today) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)
    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    job_id = res.json()["jobId"]
    stub_kaipoke.delete_outcomes = {str(t.id): {"outcome": "already_gone"}}
    res = await client.get(_status_url(job_id), headers=_bearer(admin))
    assert res.json()["summary"]["already_gone"] == 1
    (t,) = await _tombstones(db)
    assert t.status == "sent"
    assert t.last_reason == "already_gone"


@pytest.mark.asyncio
async def test_settle_never_turns_withdrawn_into_sent(client, db) -> None:
    """結果が届く前に取りやめた控えは、deleted・already_gone が返っても取りやめのまま。

    送っている途中の取りやめは 409 で止めるが、止めをすり抜けた場合も守る。
    """
    from app.services.kaipoke.events_delete import settle_delete_results

    admin = await _admin(db)
    staff = await _staff(db)
    evs = [await _event(db, staff, d) for d in (date(2026, 12, 9), date(2026, 12, 10))]
    for ev in evs:
        await _delete(client, admin, ev)
    t1, t2 = sorted(await _tombstones(db), key=lambda r: r.event_date)
    refs = [str(t1.id), str(t2.id)]
    job = await _running_outbound_job(db, refs)
    for t in (t1, t2):
        t.status = "withdrawn"
    await db.commit()

    counts = await settle_delete_results(
        db,
        job_id=job.id,
        delete_refs=refs,
        results=[
            {"external_ref": refs[0], "outcome": "deleted"},
            {"external_ref": refs[1], "outcome": "already_gone"},
        ],
        now=datetime.now(UTC),
    )
    await db.commit()
    assert counts["deleted"] == 0
    assert counts["already_gone"] == 0
    rows = {r.id: r for r in await _tombstones(db)}
    for t in (t1, t2):
        assert rows[t.id].status == "withdrawn"
        assert rows[t.id].sent_at is None
    assert rows[t1.id].last_reason == "deleted"  # 結果の理由だけ残す


# ---------------------------------------------------------------------------
# 6) 取りやめ
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_withdraw_lets_inbound_bring_event_back(client, db) -> None:
    from app.services.kaipoke.events_inbound import build_events_plan

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    await _delete(client, admin, await _event(db, staff, d))
    (t,) = await _tombstones(db)

    res = await client.post(_withdraw_url(str(t.id)), headers=_bearer(admin))
    assert res.status_code == 204, res.text
    (t,) = await _tombstones(db)
    assert t.status == "withdrawn"

    plan = await build_events_plan(db, week_start=WEEK, tasks=[_task(staff.name, d)])
    assert [c.action for c in plan.changes] == ["add"]
    assert plan.pending_kaipoke_deletes == 0

    res = await client.post(_withdraw_url(str(t.id)), headers=_bearer(admin))
    assert res.status_code == 409


async def _running_outbound_job(db, delete_ids: list[str]) -> KaipokeJob:
    job = KaipokeJob(
        job_type="push",
        week_start=WEEK,
        params={"op": "events-outbound", "delete_refs": delete_ids, "async": True},
        status="running",
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.commit()
    return job


@pytest.mark.asyncio
async def test_running_send_blocks_withdraw_and_resend(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """送っている途中のジョブに入っている控えは、取りやめ 409・窓でも送れない。"""
    admin = await _admin(db)
    staff = await _staff(db)
    evs = [await _event(db, staff, d) for d in (date(2026, 12, 9), date(2026, 12, 10))]
    for ev in evs:
        await _delete(client, admin, ev)
    in_flight, other = sorted(await _tombstones(db), key=lambda r: r.event_date)
    await _running_outbound_job(db, [str(in_flight.id)])

    res = await client.post(_withdraw_url(str(in_flight.id)), headers=_bearer(admin))
    assert res.status_code == 409, res.text
    assert "送っている途中" in res.json()["detail"]
    res = await client.post(_withdraw_url(str(other.id)), headers=_bearer(admin))
    assert res.status_code == 204, res.text

    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    (row,) = res.json()["deletes"]
    assert row["deleteId"] == str(in_flight.id)
    assert row["sendable"] is False
    assert "送っている途中" in row["reason"]


@pytest.mark.asyncio
async def test_start_with_only_running_deletes_is_409(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """選んだ控えがどれも送っている途中なら、422 ではなく 409 と「待ってください」を返す。"""
    from app.services.kaipoke.events_delete import RUNNING_REASON

    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)
    await _running_outbound_job(db, [str(t.id)])

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == RUNNING_REASON
    assert stub_kaipoke.calls == []


@pytest.mark.asyncio
async def test_start_returns_count_of_running_deletes_skipped(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """ほかの行と一緒に送るとき、送っている途中の控えは送らず、その件数を返す。"""
    admin = await _admin(db)
    staff = await _staff(db)
    evs = [await _event(db, staff, d) for d in (date(2026, 12, 9), date(2026, 12, 10))]
    for ev in evs:
        await _delete(client, admin, ev)
    in_flight, other = sorted(await _tombstones(db), key=lambda r: r.event_date)
    await _running_outbound_job(db, [str(in_flight.id)])

    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={
            "weekStart": WEEK.isoformat(),
            "eventIds": [],
            "deleteIds": [str(in_flight.id), str(other.id)],
        },
    )
    assert res.status_code == 202, res.text
    assert res.json()["deleteCount"] == 1
    assert res.json()["deleteSkippedRunning"] == 1
    assert [d["external_ref"] for d in stub_kaipoke.calls[-1]["deletes"]] == [str(other.id)]

    # 送っている途中の控えが無ければ 0
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 11)))
    (third,) = [t for t in await _tombstones(db) if t.event_date == date(2026, 12, 11)]
    await db.execute(update(KaipokeJob).values(status="completed"))
    await db.commit()
    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(third.id)]},
    )
    assert res.status_code == 202, res.text
    assert res.json()["deleteSkippedRunning"] == 0


async def _outbound_jobs(db) -> list[KaipokeJob]:
    stmt = (
        select(KaipokeJob)
        .where(KaipokeJob.job_type == "push")
        .execution_options(populate_existing=True)
    )
    return [
        j for j in (await db.scalars(stmt)).all() if (j.params or {}).get("op") == "events-outbound"
    ]


async def _job_item_statuses(db, job: KaipokeJob) -> list[str]:
    from app.models import KaipokeJobItem

    stmt = (
        select(KaipokeJobItem.status)
        .where(KaipokeJobItem.job_id == job.id)
        .execution_options(populate_existing=True)
    )
    return list((await db.scalars(stmt)).all())


@pytest.mark.asyncio
async def test_start_rpa_api_error_keeps_report_meta(
    client, db, stub_kaipoke, fixed_today, monkeypatch
) -> None:
    """RPA の起動が 502/504 で失敗: ジョブは失敗・report_meta は残し・明細は pending のままにしない。"""
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)

    async def boom(payload, *, timeout=None):
        raise kc_module.KaipokeApiError(504, None)

    monkeypatch.setattr(stub_kaipoke, "individual_tasks_apply", boom)
    res = await client.post(
        START_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
    )
    assert res.status_code == 502, res.text
    (job,) = await _outbound_jobs(db)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "report_meta" in job.result_summary
    assert "504" in job.result_summary["error"]
    statuses = await _job_item_statuses(db, job)
    assert statuses and "pending" not in statuses


@pytest.mark.asyncio
async def test_start_unexpected_error_does_not_leave_job_running(
    client, db, stub_kaipoke, fixed_today, monkeypatch
) -> None:
    """RPA の呼び出しで思わぬ例外: ジョブを running のまま残さず失敗にして、例外はそのまま上げる。"""
    from app.services.kaipoke.sources import active_rpa_jobs

    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)

    async def boom(payload, *, timeout=None):
        raise RuntimeError("思わぬ例外")

    monkeypatch.setattr(stub_kaipoke, "individual_tasks_apply", boom)
    with pytest.raises(RuntimeError, match="思わぬ例外"):
        await client.post(
            START_URL,
            headers=_bearer(admin),
            json={"weekStart": WEEK.isoformat(), "eventIds": [], "deleteIds": [str(t.id)]},
        )
    (job,) = await _outbound_jobs(db)
    assert job.status == "failed"
    assert "report_meta" in job.result_summary
    assert job.result_summary["error"]
    assert "pending" not in await _job_item_statuses(db, job)
    assert [j for j in await active_rpa_jobs(db) if j.id == job.id] == []
    # 控えは「まだ消す」のまま (もう一度送れる)
    (t,) = await _tombstones(db)
    assert t.status == "pending"


@pytest.mark.asyncio
async def test_background_cleanup_failure_is_logged(caplog) -> None:
    """守った片づけが裏で失敗したら、待つ側が取り消された後でも記録が残り、参照も外れる。"""
    import asyncio
    import logging

    async def fail() -> None:
        raise RuntimeError("片づけの失敗")

    async def ok() -> None:
        return None

    failed = asyncio.ensure_future(fail())
    failed.set_name("events-outbound-cleanup job=J1")
    done = asyncio.ensure_future(ok())
    for task in (failed, done):
        integrations_module._BACKGROUND_CLEANUPS.add(task)
        task.add_done_callback(integrations_module._finish_background_cleanup)
    with caplog.at_level(logging.ERROR, logger=integrations_module.logger.name):
        await asyncio.gather(failed, done, return_exceptions=True)
        await asyncio.sleep(0)
    assert failed not in integrations_module._BACKGROUND_CLEANUPS
    assert done not in integrations_module._BACKGROUND_CLEANUPS
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert "片づけに失敗" in errors[0].getMessage()
    assert "job=J1" in errors[0].getMessage()


@pytest.mark.asyncio
async def test_background_cleanup_cancel_is_logged(caplog) -> None:
    """守った片づけ自体が取り消されたら、裏で続いているとは言わず、取り消されたと記録する。"""
    import asyncio
    import logging

    async def slow() -> None:
        await asyncio.sleep(10)

    task = asyncio.ensure_future(slow())
    task.set_name("events-outbound-cleanup job=J2")
    integrations_module._BACKGROUND_CLEANUPS.add(task)
    task.add_done_callback(integrations_module._finish_background_cleanup)
    with caplog.at_level(logging.WARNING, logger=integrations_module.logger.name):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)
    assert task not in integrations_module._BACKGROUND_CLEANUPS
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("取り消されました" in m and "job=J2" in m for m in msgs)


# ---------------------------------------------------------------------------
# 7) 休みの行・同時に消す
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_leave_event_is_refused(client, db) -> None:
    """らく助の休みの送信が作った行は、イベントとして消さない (409・控えなし)。"""
    from app.models.leave import StaffLeaveKaipoke

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    ev = await _event(db, staff, d, title="休み")
    db.add(
        StaffLeaveKaipoke(
            staff_id=staff.id, leave_date=d, sent_type=None, kaipoke_external_id=ev.external_id
        )
    )
    await db.commit()

    res = await client.delete(f"/api/v1/staff/{staff.id}/events/{ev.id}", headers=_bearer(admin))
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert "休みは休みの画面で取り消し" in detail
    assert "カイポケの休みはカイポケで消してください" in detail
    assert await _tombstones(db) == []
    stmt = select(StaffEvent).where(StaffEvent.id == ev.id)
    assert await db.scalar(stmt.execution_options(populate_existing=True)) is not None


@pytest.mark.asyncio
async def test_concurrent_delete_conflict_is_409(client, db, monkeypatch) -> None:
    """同じ番号の控えを同時に置いて部分 UNIQUE にぶつかったら 409 (500 にしない)。"""
    from app.services.kaipoke import events_delete

    admin = await _admin(db)
    staff = await _staff(db)
    ev = await _event(db, staff, date(2026, 12, 9))

    async def racing(db_, ev_, **_kw):
        # 2 つのリクエストが「もうあるか」の確かめをすり抜けて、同じ番号の控えを置いた
        for _ in range(2):
            db_.add(
                StaffEventKaipokeDelete(
                    staff_id=ev_.staff_id,
                    external_id=ev_.external_id,
                    event_date=ev_.starts_at.date(),
                    start_time=ev_.starts_at.time(),
                    end_time=ev_.ends_at.time(),
                    title=ev_.title,
                    status="pending",
                    requested_at=datetime.now(UTC),
                )
            )
            await db_.flush()

    monkeypatch.setattr(events_delete, "record_kaipoke_delete", racing)
    res = await client.delete(f"/api/v1/staff/{staff.id}/events/{ev.id}", headers=_bearer(admin))
    assert res.status_code == 409, res.text
    assert "ほかの人が同じイベントを消しています" in res.json()["detail"]


# ---------------------------------------------------------------------------
# 8) カイポケで人が先に消した
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inbound_preview_writes_nothing_and_marks_not_found(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """取り込みのプレビューは控えを書き換えない。見当たらない控えは数え、送る窓に添える。"""
    from app.services.kaipoke.events_delete import NOT_FOUND_NOTE, PAST_DATE_NOTE

    admin = await _admin(db)
    staff = await _staff(db)
    d_gone, d_kept, d_uncovered, d_keyless, d_next = (
        date(2026, 12, 9),
        date(2026, 12, 10),
        date(2026, 12, 7),
        date(2026, 12, 11),
        date(2026, 12, 15),
    )
    evs = [await _event(db, staff, d) for d in (d_gone, d_kept, d_uncovered, d_keyless, d_next)]
    for ev in evs:
        await _delete(client, admin, ev)

    # カイポケには 12/10 だけ残っている。12/7 は表示されなかった日 (読めていない)。
    # 12/11 は番号の無い行があった日 (その日は「見当たらない」と言えない)。
    keyless = {**_task("名寄せできない人", d_keyless, "777"), "external_key": None}
    stub_kaipoke.tasks = [_task("名寄せできない人", d_kept), keyless]
    stub_kaipoke.week_dates = [date(2026, 12, day).isoformat() for day in range(8, 14)]
    res = await client.post(
        "/api/v1/integrations/events-inbound-preview",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat()},
    )
    assert res.status_code == 200, res.text
    assert res.json()["kaipokeDeletesNotFound"] == 1

    # プレビューは控えを書き換えない (済みにするのは送ったときの already_gone だけ)
    rows = await _tombstones(db)
    assert len(rows) == 5
    assert all(r.status == "pending" for r in rows)
    assert all(r.sent_at is None and r.last_reason is None for r in rows)

    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    notes = {r["date"]: r["note"] for r in res.json()["deletes"]}
    assert notes == {
        d_uncovered.isoformat(): PAST_DATE_NOTE,  # 読めていない日には添えない
        d_gone.isoformat(): NOT_FOUND_NOTE,
        d_kept.isoformat(): None,  # 名寄せできなくても、カイポケにある番号は見当たる
        d_keyless.isoformat(): None,
    }
    assert NOT_FOUND_NOTE == "カイポケに見当たりません（送ると済みになります）"
    # 見当たらない控えも送れる (送ると RPA が already_gone を返して済みになる)
    assert all(r["sendable"] for r in res.json()["deletes"])


@pytest.mark.asyncio
async def test_not_found_note_follows_latest_read(client, db, stub_kaipoke, fixed_today) -> None:
    """読み直してカイポケに番号があれば、もう添えない (最後に読んだ結果で決める)。"""
    from app.services.kaipoke.events_delete import NOT_FOUND_NOTE

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    await _delete(client, admin, await _event(db, staff, d))
    url = "/api/v1/integrations/events-inbound-preview"

    stub_kaipoke.tasks = []
    res = await client.post(url, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    assert res.status_code == 200, res.text
    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert [r["note"] for r in res.json()["deletes"]] == [NOT_FOUND_NOTE]

    stub_kaipoke.tasks = [_task("名寄せできない人", d)]
    res = await client.post(url, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    assert res.status_code == 200, res.text
    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert [r["note"] for r in res.json()["deletes"]] == [None]


async def _set_last_read_at(db, at: datetime) -> None:
    """最後に完了した読み (completed_at が一番新しい fetch ジョブ) の読み始めを at にする。"""
    stmt = (
        select(KaipokeJob)
        .where(KaipokeJob.job_type == "fetch")
        .order_by(KaipokeJob.completed_at.desc())
        .limit(1)
    )
    job = await db.scalar(stmt.execution_options(populate_existing=True))
    job.started_at = at
    await db.commit()


@pytest.mark.asyncio
async def test_not_found_note_skips_tombstone_after_read(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """読んだ後にらく助から送って番号が付き、それを消した控えには、まだ添えない。

    10:00 読む → 10:10 送って番号 (source=kaipoke) → 10:20 消す: その読みに番号が無いのは
    当たり前なので添えない。番号の無いまま読み直したら (10:30) 添える。
    """
    from app.services.kaipoke.events_delete import NOT_FOUND_NOTE

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    url = "/api/v1/integrations/events-inbound-preview"
    stub_kaipoke.tasks = []

    res = await client.post(url, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    assert res.status_code == 200, res.text
    await _set_last_read_at(db, datetime(2026, 12, 8, 10, 0, tzinfo=UTC))

    # 10:10 らく助から送って番号が付いた行 (promote_sent_events の後の形)
    ev = await _event(db, staff, d, external_id=f"901:{KID}:{d.isoformat()}")
    await _delete(client, admin, ev)
    (t,) = await _tombstones(db)
    t.requested_at = datetime(2026, 12, 8, 10, 20, tzinfo=UTC)
    await db.commit()

    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert [r["note"] for r in res.json()["deletes"]] == [None]

    res = await client.post(url, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    assert res.status_code == 200, res.text
    await _set_last_read_at(db, datetime(2026, 12, 8, 10, 30, tzinfo=UTC))
    res = await client.post(
        PREVIEW_URL, headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert [r["note"] for r in res.json()["deletes"]] == [NOT_FOUND_NOTE]


@pytest.mark.asyncio
async def test_inbound_not_found_count_skips_tombstone_placed_during_read(client, db) -> None:
    """読みの途中 (読み始めた後) に置いた控えは、取り込みの「見当たらない」にも数えない。

    送る窓の「見当たりません」(build_delete_rows) と同じ決め方にそろえる。
    """
    from app.services.kaipoke.events_delete import find_not_found_deletes
    from app.services.kaipoke.events_inbound import build_events_plan

    admin = await _admin(db)
    staff = await _staff(db)
    d = date(2026, 12, 9)
    await _delete(client, admin, await _event(db, staff, d))
    (t,) = await _tombstones(db)
    t.requested_at = datetime(2026, 12, 8, 10, 20, tzinfo=UTC)
    await db.commit()

    read_10 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    read_1030 = datetime(2026, 12, 8, 10, 30, tzinfo=UTC)
    plan = await build_events_plan(db, week_start=WEEK, tasks=[], read_started_at=read_10)
    assert plan.kaipoke_deletes_not_found == 0
    plan = await build_events_plan(db, week_start=WEEK, tasks=[], read_started_at=read_1030)
    assert plan.kaipoke_deletes_not_found == 1

    # 時刻の無い (naive) 読み始めも UTC として比べる
    naive = await find_not_found_deletes(
        db, seen_keys=set(), days={d}, read_started_at=read_10.replace(tzinfo=None)
    )
    assert naive == []
    assert await find_not_found_deletes(db, seen_keys=set(), days={d}) == [t.external_id]


@pytest.mark.asyncio
async def test_inbound_preview_counts_only_tombstones_before_read(
    client, db, stub_kaipoke, fixed_today
) -> None:
    """取り込みのプレビュー (API) が、読みのジョブの読み始めを数え方に渡す。"""
    admin = await _admin(db)
    staff = await _staff(db)
    await _delete(client, admin, await _event(db, staff, date(2026, 12, 9)))
    (t,) = await _tombstones(db)
    # 控えを未来に置いた形 (読み始めより後) にする
    t.requested_at = datetime.now(UTC) + timedelta(hours=1)
    await db.commit()

    stub_kaipoke.tasks = []
    res = await client.post(
        "/api/v1/integrations/events-inbound-preview",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat()},
    )
    assert res.status_code == 200, res.text
    assert res.json()["kaipokeDeletesNotFound"] == 0


# ---------------------------------------------------------------------------
# 9) ●未送信の帯
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unsent_summary_counts_pending_deletes(client, db) -> None:
    admin = await _admin(db)
    staff = await _staff(db)
    evs = [
        await _event(db, staff, d)
        for d in (date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 15))
    ]
    for ev in evs:
        await _delete(client, admin, ev)
    rows = sorted(await _tombstones(db), key=lambda r: r.event_date)
    rows[1].status = "withdrawn"
    await db.commit()

    res = await client.post(
        "/api/v1/integrations/unsent-summary",
        headers=_bearer(admin),
        json={"week_start": WEEK.isoformat()},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["pending_delete_count"] == 1
    # 帯の行 (events) には入れない (帯からは送らない)
    assert body["events"] == []


@pytest.mark.asyncio
async def test_withdraw_requires_admin(client, db) -> None:
    staff_user = User(email="ed-staff@example.com", password_hash=hash_password("x"), role="staff")
    db.add(staff_user)
    await db.commit()
    await db.refresh(staff_user)
    res = await client.post(
        _withdraw_url("00000000-0000-0000-0000-000000000001"), headers=_bearer(staff_user)
    )
    assert res.status_code == 403
