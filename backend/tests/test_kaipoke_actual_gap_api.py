"""/integrations/kaipoke/actual-gaps — 実績だけ時刻が変わった訪問の API (RPA はモック).

正典: docs/plans/inbound-actual-gap-design-2026-12-07.md §3-1・§4。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.api.v1 import integrations as integrations_api
from app.models.kaipoke_actual_gap_choice import KaipokeActualGapChoice
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot
from app.models.office import Office
from app.models.patient import Patient
from app.models.schedule_op_log import ScheduleOpLog
from app.models.staff import Staff
from app.models.visit import Visit
from app.models.visit_checkin import VisitCheckin
from app.services import kaipoke_client as kc_module
from app.services.kaipoke.csv_builder import KaipokeCsvRow, StaffCell, build_csv
from app.services.kaipoke.csv_snapshot import save_snapshot
from tests.test_kaipoke_replace_inbound import _bearer, _make_admin

BASE = "/api/v1/integrations/kaipoke/actual-gaps"
WEEK = date(2026, 12, 7)  # 月
TODAY = date(2026, 12, 7)
TUE = date(2026, 12, 8)
PATIENT = "加藤 花子"
STAFF = "本名 さくら"
STAFF2 = "相方 ゆり"


class StubClient:
    def __init__(self) -> None:
        self.by_month: dict[str, Any] = {}
        self.calls: list[dict[str, Any]] = []

    async def aclose(self) -> None:  # pragma: no cover
        pass

    async def status(self) -> dict[str, Any]:
        return {"current_task": {"running": False}}

    async def export(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict:
        self.calls.append(dict(payload))
        item = self.by_month.get(str(payload.get("month")))
        if isinstance(item, BaseException):
            raise item
        if item is None:
            return {"result": {"success": False, "error": "no data"}}
        return {"result": {"success": True, "csv_content": item, "division": "actual"}}


@pytest.fixture
def stub():
    s = StubClient()
    kc_module.set_test_client(s)  # type: ignore[arg-type]
    try:
        yield s
    finally:
        kc_module.set_test_client(None)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrations_api, "jst_today", lambda: TODAY)


def _csv(*rows: KaipokeCsvRow) -> str:
    return build_csv(list(rows), encoding="utf-8-sig").decode("utf-8-sig")


def _kp(d: date, start: time, end: time, *, patient: str = PATIENT, two: bool = False):
    return KaipokeCsvRow(
        patient_name=patient,
        visit_date=d,
        start_time=start,
        end_time=end,
        office_name="稲毛",
        business_type="医療保険",
        service_content="訪問看護基本療養費（Ⅰ）",
        primary=StaffCell(name=STAFF, qualification="看護師"),
        secondary=StaffCell(name=STAFF2, qualification="看護師") if two else None,
    )


async def _seed(db, *, two: bool = False) -> dict[str, Any]:
    office = Office(name="稲毛", code="INAGE")
    db.add(office)
    await db.flush()
    staff = Staff(name=STAFF, role="staff", primary_office_id=office.id)
    staff2 = Staff(name=STAFF2, role="staff", primary_office_id=office.id)
    db.add_all([staff, staff2])
    await db.flush()
    patient = Patient(
        code="PT-GAP-1",
        name=PATIENT,
        status="active",
        insurance="medical",
        primary_office_id=office.id,
    )
    other = Patient(
        code="PT-GAP-2",
        name="並木 太郎",
        status="active",
        insurance="medical",
        primary_office_id=office.id,
    )
    db.add_all([patient, other])
    await db.flush()
    visit = Visit(
        patient_id=patient.id,
        visit_date=WEEK,
        start_time=time(16, 35),
        end_time=time(17, 10),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=2 if two else 1,
        primary_staff_id=staff.id,
        secondary_staff_id=staff2.id if two else None,
    )
    # 同じ職員の別の訪問 (合わせた後に重なる)。
    neighbor = Visit(
        patient_id=other.id,
        visit_date=WEEK,
        start_time=time(15, 45),
        end_time=time(16, 20),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=staff.id,
    )
    db.add_all([visit, neighbor])
    await save_snapshot(
        db,
        office_id=None,
        month="2026-12",
        week_start=WEEK,
        csv_text=_csv(
            _kp(WEEK, time(16, 35), time(17, 10), two=two),
            _kp(WEEK, time(15, 45), time(16, 20), patient="並木 太郎"),
        ),
        source_op="smart-apply",
    )
    await db.commit()
    return {
        "visit": visit,
        "neighbor": neighbor,
        "patient": patient,
        "staff": staff,
        # 要求の後に属性を読み直さない (試験の DB は 1 本の接続を要求と分け合うため)。
        "visit_id": visit.id,
        "patient_id": patient.id,
        "staff_id": staff.id,
    }


def _actual_csv(two: bool = False) -> str:
    return _csv(
        _kp(WEEK, time(15, 30), time(16, 5), two=two),
        _kp(WEEK, time(15, 45), time(16, 20), patient="並木 太郎"),
    )


@pytest.mark.asyncio
async def test_check_fetches_actual_and_lists_gap(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()

    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["checked"] is True
    assert len(body["gaps"]) == 1
    g = body["gaps"][0]
    assert g["visitId"] == str(seeded["visit"].id)
    assert (g["planStart"], g["planEnd"], g["actualStart"], g["actualEnd"]) == (
        "16:35",
        "17:10",
        "15:30",
        "16:05",
    )
    # 読み取りだけ・実績の区分で 1 回
    assert [c["division"] for c in stub.calls] == ["actual"]
    snap = await db.scalar(
        select(KaipokeSourceSnapshot).where(KaipokeSourceSnapshot.kind == "actual_csv")
    )
    assert snap is not None and snap.status == "ok"

    # GET は置いてある写しから同じ一覧を返す (RPA を呼ばない)
    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": WEEK.isoformat()})
    assert res.status_code == 200, res.text
    assert len(res.json()["gaps"]) == 1
    assert len(stub.calls) == 1


@pytest.mark.asyncio
async def test_check_failure_says_not_checked(client, db, stub) -> None:
    await _seed(db)
    admin = await _make_admin(db)
    # 実績が取れない (export 失敗)
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["checked"] is False
    assert "見ていません" in body["message"]
    assert body["gaps"] == []


@pytest.mark.asyncio
async def test_check_empty_actual_says_not_checked(client, db, stub) -> None:
    await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _csv()  # ヘッダだけ
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    assert res.json()["checked"] is False
    assert "見ていません" in res.json()["message"]


@pytest.mark.asyncio
async def test_future_week_does_not_fetch(client, db, stub) -> None:
    admin = await _make_admin(db)
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": "2026-12-14"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["checked"] is False
    assert stub.calls == []


@pytest.mark.asyncio
async def test_align_moves_visit_and_reports_overlap(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    vid = seeded["visit"].id

    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(vid)]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["aligned"] == [str(vid)]
    # 並木様 15:45〜16:20 と重なる (止めずに知らせる)
    assert len(body["overlaps"]) == 1
    assert body["overlaps"][0]["otherPatientName"] == "並木 太郎"

    v = await db.scalar(
        select(Visit).where(Visit.id == vid).execution_options(populate_existing=True)
    )
    assert (v.start_time, v.end_time) == (time(15, 30), time(16, 5))
    assert v.source == "manual_week"
    # 変更の記録 (戻るで戻せる操作の記録)
    logs = (await db.scalars(select(ScheduleOpLog))).all()
    assert any(log.op_kind == "move_visit_week_only" for log in logs)

    # 合わせた後は一覧に出ない
    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": WEEK.isoformat()})
    assert res.json()["gaps"] == []
    assert res.json()["alreadyAligned"] == 1


@pytest.mark.asyncio
async def test_align_two_person_visit_moves_both_staff(client, db, stub) -> None:
    seeded = await _seed(db, two=True)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv(two=True)
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert len(res.json()["gaps"]) == 1
    vid = seeded["visit"].id
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(vid)]},
    )
    assert res.status_code == 200, res.text
    v = await db.scalar(
        select(Visit).where(Visit.id == vid).execution_options(populate_existing=True)
    )
    assert (v.start_time, v.end_time) == (time(15, 30), time(16, 5))
    assert v.secondary_staff_id is not None


@pytest.mark.asyncio
async def test_align_legacy_pair_moves_partner_row(client, db, stub) -> None:
    """古い 2 名訪問 (1 人 1 行・visit_group_id 共有) は相方の行も一緒に動く。"""
    seeded = await _seed(db)
    group = uuid.uuid4()
    seeded["visit"].visit_group_id = group
    partner = Visit(
        patient_id=seeded["patient"].id,
        visit_date=WEEK,
        start_time=time(16, 35),
        end_time=time(17, 10),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=None,
        visit_group_id=group,
    )
    db.add(partner)
    await db.commit()
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit"].id)]},
    )
    assert res.status_code == 200, res.text
    p = await db.scalar(
        select(Visit).where(Visit.id == partner.id).execution_options(populate_existing=True)
    )
    assert (p.start_time, p.end_time) == (time(15, 30), time(16, 5))


def _checkin(seeded: dict[str, Any]) -> VisitCheckin:
    return VisitCheckin(
        visit_id=seeded["visit_id"],
        patient_id=seeded["patient_id"],
        staff_id=seeded["staff_id"],
        kind="arrival",
        scanned_at=datetime(2026, 12, 7, 6, 30, tzinfo=UTC),
        match_status="match",
        threshold_snapshot={"v": 1},
    )


@pytest.mark.asyncio
async def test_checked_in_visit_is_not_listed(client, db, stub) -> None:
    """打刻のある訪問は QR の時刻が正なので一覧に出さず、checkedIn に数える。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    db.add(_checkin(seeded))
    await db.commit()
    stub.by_month["2026-12"] = _actual_csv()
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.json()["gaps"] == []
    assert res.json()["checkedIn"] == 1


@pytest.mark.asyncio
async def test_align_visit_checked_in_after_listing_is_409(client, db, stub) -> None:
    """一覧に出た後に打刻された訪問を合わせようとすると 409 で、何も変えない。

    合わせる側は一覧に頼らず、訪問の行を押さえて (FOR UPDATE) から打刻を確かめ直す。
    押さえている間に打刻の書き込みが待つこと (同時の要求) は PostgreSQL の働きで、
    SQLite のここでは確かめられない。ここで見るのは「確かめ直し」のほう。
    """
    from app.services.kaipoke.actual_gap_io import compute_week_gaps, fetch_week_actuals

    seeded = await _seed(db)
    admin = await _make_admin(db)
    vid = seeded["visit_id"]
    stub.by_month["2026-12"] = _actual_csv()
    # 一覧は試験の接続でそのまま作る (要求の後に同じ接続で commit すると SQLite が嫌うため)。
    await fetch_week_actuals(db, stub, WEEK, TODAY)  # type: ignore[arg-type]
    listed = await compute_week_gaps(db, WEEK, TODAY)
    assert [g.visit_id for g in listed.gaps] == [vid]
    db.add(_checkin(seeded))
    await db.commit()
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(vid)]},
    )
    assert res.status_code == 409, res.text
    assert "打刻" in res.json()["detail"]
    v = await db.scalar(
        select(Visit).where(Visit.id == vid).execution_options(populate_existing=True)
    )
    assert v.start_time == time(16, 35)


@pytest.mark.asyncio
async def test_align_unknown_visit_is_skipped(client, db, stub) -> None:
    seeded = await _seed(db)
    missing = uuid.uuid4()
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={
            "weekStart": WEEK.isoformat(),
            "visitIds": [str(seeded["neighbor"].id), str(missing)],
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["aligned"] == []
    reasons = {s["visitId"]: s["reason"] for s in res.json()["skipped"]}
    # ずれの一覧に無い訪問 = no_longer_gap・訪問そのものが無い = not_found
    assert reasons == {str(seeded["neighbor"].id): "no_longer_gap", str(missing): "not_found"}


@pytest.mark.asyncio
async def test_aligned_visit_shows_as_unsent_against_kaipoke_snapshot(client, db, stub) -> None:
    """合わせた訪問は、保存したカイポケの予定の写しと違う = ●未送信の差分に出る。"""
    from app.services.kaipoke.local_diff import build_local_diff

    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit"].id)]},
    )
    snap = await db.scalar(select(KaipokeCsvSnapshot).where(KaipokeCsvSnapshot.week_start == WEEK))
    corrections, _meta = await build_local_diff(
        db,
        month="2026-12",
        week_start=WEEK,
        week_end=date(2026, 12, 13),
        current_csv=snap.csv_text,
    )
    assert corrections, "合わせた訪問が未送信として出る"


@pytest.mark.asyncio
async def test_check_skips_while_source_job_runs(client, db, stub) -> None:
    """取り直しのジョブが RPA を使っている間は実績を読まず、「見ていません」を返す。"""
    from app.models.kaipoke_job import KaipokeJob

    await _seed(db)
    admin = await _make_admin(db)
    db.add(
        KaipokeJob(
            job_type="fetch",
            status="running",
            week_start=WEEK,
            params={"op": "acceptance-refresh"},
        )
    )
    await db.commit()
    stub.by_month["2026-12"] = _actual_csv()
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    assert res.json()["checked"] is False
    assert "見ていません" in res.json()["message"]
    assert stub.calls == []


@pytest.mark.asyncio
async def test_check_skips_while_rpa_busy(client, db, stub, monkeypatch) -> None:
    """RPA が作業中 (ジョブが無くても) なら export を呼ばず「見ていません」を返す。"""

    async def _busy_status() -> dict[str, Any]:
        return {"current_task": {"running": True}}

    await _seed(db)
    admin = await _make_admin(db)
    monkeypatch.setattr(stub, "status", _busy_status)
    stub.by_month["2026-12"] = _actual_csv()
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    assert res.json()["checked"] is False
    assert res.json()["message"] == "別の読み込み中なので、ずれは見ていません"
    assert stub.calls == []


@pytest.mark.asyncio
async def test_month_crossing_week_skips_empty_month(client, db, stub, monkeypatch) -> None:
    """月をまたぐ週 (11/30〜12/6): 11 月の実績が空でも、12 月の分でずれを見る。"""
    cross = date(2026, 11, 30)
    seeded = await _seed(db)
    await save_snapshot(
        db,
        office_id=None,
        month="2026-12",
        week_start=cross,
        csv_text=_csv(_kp(WEEK - timedelta(days=6), time(16, 35), time(17, 10))),
        source_op="smart-apply",
    )
    # 12/1 (火) の訪問
    v = seeded["visit"]
    v.visit_date = date(2026, 12, 1)
    await db.commit()
    admin = await _make_admin(db)
    stub.by_month["2026-11"] = _csv()  # ヘッダだけ = 空
    stub.by_month["2026-12"] = _csv(
        _kp(date(2026, 12, 1), time(15, 30), time(16, 5)),
    )
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": cross.isoformat()}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["checked"] is True, body
    assert [g["visitId"] for g in body["gaps"]] == [str(v.id)]
    assert sorted(c["month"] for c in stub.calls) == ["2026-11", "2026-12"]
    # GET も空の月を飛ばして同じ一覧を返す
    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": cross.isoformat()})
    assert res.json()["checked"] is True
    assert len(res.json()["gaps"]) == 1


@pytest.mark.asyncio
async def test_month_crossing_week_all_months_empty_not_checked(client, db, stub) -> None:
    admin = await _make_admin(db)
    stub.by_month["2026-11"] = _csv()
    stub.by_month["2026-12"] = _csv()
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": "2026-11-30"}
    )
    assert res.json()["checked"] is False
    assert res.json()["message"] == "カイポケに実績がまだ無いので、ずれは見ていません"


@pytest.mark.asyncio
async def test_align_clears_redo_branch_once(client, db, stub) -> None:
    """合わせると、その週の自分の「やり直し」の枝 (戻した操作) を消す (ほかの移動と同じ)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    iso = WEEK.isocalendar()
    db.add(
        ScheduleOpLog(
            user_id=admin.id,
            iso_year=iso.year,
            iso_week=iso.week,
            op_group_id=uuid.uuid4(),
            op_kind="move_visit_week_only",
            label="前に戻した操作",
            forward_payload={},
            inverse_payload={},
            undone=True,
        )
    )
    await db.commit()
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit"].id)]},
    )
    assert res.status_code == 200, res.text
    logs = (await db.scalars(select(ScheduleOpLog).execution_options(populate_existing=True))).all()
    assert not any(log.undone for log in logs)
    assert any("カイポケの実績" in log.label for log in logs)


@pytest.mark.asyncio
async def test_align_legacy_pair_both_ids_moves_once(client, db, stub) -> None:
    """古い 2 名訪問の 2 行とも頼まれても、組は 1 回だけ動かし、記録も 1 つ。相方は合わせた数に入る。"""
    seeded = await _seed(db)
    group = uuid.uuid4()
    seeded["visit"].visit_group_id = group
    partner = Visit(
        patient_id=seeded["patient"].id,
        visit_date=WEEK,
        start_time=time(16, 35),
        end_time=time(17, 10),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=None,
        visit_group_id=group,
    )
    db.add(partner)
    await db.commit()
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    ids = [str(seeded["visit"].id), str(partner.id)]
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": ids},
    )
    assert res.status_code == 200, res.text
    assert res.json()["aligned"] == ids
    assert res.json()["skipped"] == []
    logs = (await db.scalars(select(ScheduleOpLog))).all()
    assert sum("カイポケの実績" in log.label for log in logs) == 1
    p = await db.scalar(
        select(Visit).where(Visit.id == partner.id).execution_options(populate_existing=True)
    )
    assert (p.start_time, p.end_time) == (time(15, 30), time(16, 5))


@pytest.mark.asyncio
async def test_staff_role_is_403_on_all_endpoints(client, db, stub) -> None:
    from app.core.security import hash_password
    from app.models.user import User

    user = User(email="gap-staff@example.com", password_hash=hash_password("x"), role="staff")
    db.add(user)
    await db.commit()
    await db.refresh(user)
    headers = _bearer(user)
    week = {"weekStart": WEEK.isoformat()}
    res = await client.get(BASE, headers=headers, params={"week_start": WEEK.isoformat()})
    assert res.status_code == 403
    res = await client.post(f"{BASE}/check", headers=headers, json=week)
    assert res.status_code == 403
    res = await client.post(
        f"{BASE}/align", headers=headers, json={**week, "visitIds": [str(uuid.uuid4())]}
    )
    assert res.status_code == 403
    res = await client.post(
        f"{BASE}/keep-plan", headers=headers, json={**week, "visitIds": [str(uuid.uuid4())]}
    )
    assert res.status_code == 403
    assert stub.calls == []
    assert (await db.scalars(select(KaipokeActualGapChoice))).all() == []


# --- 人の答えを覚える (§8・PO 12/7) ----------------------------------------------
# 試験の DB は接続 1 本を要求と分け合い、前の要求の後片づけ (ROLLBACK) と重なると、
# この session の書きかえが消えることがある。答え・取り込み直しは、要求を出す前に
# この session で直に作る (要求の後に書かない)。


async def _answer(db, stub, seeded: dict[str, Any], admin_id: uuid.UUID, choice: str) -> None:
    """要求を通さずに答える (実績を読み、合わせる／予定のままにする)。"""
    from app.services.kaipoke.actual_gap_io import align_visits, fetch_week_actuals, keep_plan

    await fetch_week_actuals(db, stub, WEEK, TODAY)
    if choice == "actual":
        res = await align_visits(
            db, week_start=WEEK, visit_ids=[seeded["visit_id"]], today=TODAY, user_id=admin_id
        )
        assert res.aligned == [seeded["visit_id"]]
    else:
        kept, _ = await keep_plan(
            db, week_start=WEEK, visit_ids=[seeded["visit_id"]], today=TODAY, user_id=admin_id
        )
        assert kept == [seeded["visit_id"]]
    await db.commit()


async def _reimport(db, seeded: dict[str, Any]) -> uuid.UUID:
    """置換取込の代わり: 訪問を消し、予定の時刻で作り直す (id が変わる・取り込みの刻印)。"""
    from app.services.kaipoke.inbound import _stamp_note

    old = await db.scalar(select(Visit).where(Visit.id == seeded["visit_id"]))
    old.deleted_at = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
    new = Visit(
        patient_id=seeded["patient_id"],
        visit_date=WEEK,
        start_time=time(16, 35),
        end_time=time(17, 10),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=seeded["staff_id"],
    )
    _stamp_note(new, "カイポケ置換取込", TODAY)  # replace_inbound と同じ刻印
    db.add(new)
    await db.commit()
    return new.id


async def _reimport_in_place(db, seeded: dict[str, Any]) -> None:
    """差分取込の代わり: 同じ訪問の時刻を予定へ書き換え、取り込みの刻印を足す (id は同じ)。"""
    from app.services.kaipoke.inbound import _stamp_note

    v = await db.scalar(
        select(Visit)
        .where(Visit.id == seeded["visit_id"])
        .execution_options(populate_existing=True)
    )
    v.start_time, v.end_time = time(16, 35), time(17, 10)
    v.source = "manual_week"
    _stamp_note(v, "15:30→16:35", TODAY)  # inbound の edit と同じ刻印
    await db.commit()


async def _undo(db, admin_id: uuid.UUID) -> None:
    """人が「戻る」を押した (合わせた移動を戻す・note は変えない)。"""
    from app.services.op_log_service import execute_undo

    iso = WEEK.isocalendar()
    # 要求が書いた訪問を読み直す (この session の古い値のまま動かさない)。
    await db.execute(select(Visit).execution_options(populate_existing=True))
    await execute_undo(db, user_id=admin_id, iso_year=iso.year, iso_week=iso.week)
    await db.commit()


async def _visit_times(db, vid: uuid.UUID) -> tuple[time, time]:
    v = await db.scalar(
        select(Visit).where(Visit.id == vid).execution_options(populate_existing=True)
    )
    return v.start_time, v.end_time


async def _choices(db) -> list[KaipokeActualGapChoice]:
    return list(
        (
            await db.scalars(
                select(KaipokeActualGapChoice).execution_options(populate_existing=True)
            )
        ).all()
    )


async def _check(client, admin) -> dict[str, Any]:
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.status_code == 200, res.text
    return res.json()


def _actual_csv_changed() -> str:
    """カイポケの実績の時刻が後で変わった (15:30 → 15:00)。"""
    return _csv(
        _kp(WEEK, time(15, 0), time(15, 35)),
        _kp(WEEK, time(15, 45), time(16, 20), patient="並木 太郎"),
    )


@pytest.mark.asyncio
async def test_align_records_actual_choice(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _check(client, admin)
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit_id"])]},
    )
    assert res.status_code == 200, res.text
    (c,) = await _choices(db)
    assert c.choice == "actual"
    assert c.chosen_by_user_id == admin_id
    # 目印は訪問の id ではなく、日・利用者・担当・予定と実績の時刻
    assert (c.visit_date, c.patient_name, c.staff_name) == (WEEK, PATIENT, STAFF)
    assert (c.plan_start, c.plan_end, c.actual_start, c.actual_end) == (
        time(16, 35),
        time(17, 10),
        time(15, 30),
        time(16, 5),
    )


@pytest.mark.asyncio
async def test_keep_plan_records_choice_and_hides_gap(client, db, stub) -> None:
    """［予定のままにする］を覚え、一覧に出さず数だけ出す。訪問は変えない。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _check(client, admin)
    res = await client.post(
        f"{BASE}/keep-plan",
        headers=_bearer(admin),
        json={
            "weekStart": WEEK.isoformat(),
            "visitIds": [str(seeded["visit_id"]), str(seeded["neighbor"].id)],
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["kept"] == [str(seeded["visit_id"])]
    assert res.json()["skipped"] == [
        {"visitId": str(seeded["neighbor"].id), "reason": "no_longer_gap"}
    ]
    (c,) = await _choices(db)
    assert (c.choice, c.chosen_by_user_id) == ("plan", admin_id)
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))

    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": WEEK.isoformat()})
    assert res.json()["gaps"] == []
    assert res.json()["keptPlanCount"] == 1
    body = await _check(client, admin)
    assert (body["gaps"], body["keptPlanCount"], body["reappliedCount"]) == ([], 1, 0)
    assert len(stub.calls) == 2  # 読むだけ (カイポケへは書かない)


@pytest.mark.asyncio
async def test_keep_plan_is_remembered_across_reimport(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "plan")
    new_id = await _reimport(db, seeded)

    body = await _check(client, admin)
    assert body["gaps"] == []
    assert body["keptPlanCount"] == 1
    assert body["reappliedCount"] == 0
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))


@pytest.mark.asyncio
async def test_reimport_after_align_reapplies_automatically(client, db, stub) -> None:
    """実績に合わせた後に取り込み直して予定の時刻に戻ったら、/check がもう一度合わせる。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)

    body = await _check(client, admin)
    assert body["gaps"] == []
    assert body["reappliedCount"] == 1
    assert [g["visitId"] for g in body["reapplied"]] == [str(new_id)]
    assert body["reapplied"][0]["actualStart"] == "15:30"
    assert body["reapplySkipped"] == []
    # 並木様と重なる (止めずに知らせる)
    assert [o["otherPatientName"] for o in body["overlaps"]] == ["並木 太郎"]
    assert await _visit_times(db, new_id) == (time(15, 30), time(16, 5))
    # 合わせるときと同じ道: 操作の記録が 2 回分 (人が合わせた分・合わせ直した分)
    logs = (await db.scalars(select(ScheduleOpLog))).all()
    assert sum("カイポケの実績" in log.label for log in logs) == 2
    # 答えは 1 行のまま
    assert [c.choice for c in await _choices(db)] == ["actual"]

    # GET ではもう合っているので出ない
    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": WEEK.isoformat()})
    assert res.json()["gaps"] == []
    assert res.json()["alreadyAligned"] == 1


@pytest.mark.asyncio
async def test_reapply_skips_visit_checked_in(client, db, stub) -> None:
    """合わせ直す前に打刻されていれば QR が正: 合わせず、reapplySkipped で知らせる。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    db.add(_checkin({**seeded, "visit_id": new_id}))
    await db.commit()

    body = await _check(client, admin)
    assert body["gaps"] == []
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["reapplySkipped"]] == [str(new_id)]
    assert body["checkedIn"] == 1
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))


@pytest.mark.asyncio
async def test_reapply_skips_checked_in_inside_align(db, stub) -> None:
    """一覧の後に打刻された (間に合わない) ときも、合わせ直しは 409 にせず飛ばす。"""
    from app.services.kaipoke.actual_gap_io import align_visits

    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    db.add(_checkin({**seeded, "visit_id": new_id}))
    await db.flush()
    res = await align_visits(
        db,
        week_start=WEEK,
        visit_ids=[new_id],
        today=TODAY,
        user_id=admin.id,
        skip_checked_in=True,
    )
    assert res.aligned == []
    assert res.skipped == [(new_id, "checked_in")]


@pytest.mark.asyncio
async def test_changed_actual_time_is_asked_again(client, db, stub) -> None:
    """カイポケの実績の時刻が後で変わると目印が合わないので、もう一度聞く (PO 12/7・意図どおり)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    stub.by_month["2026-12"] = _actual_csv_changed()

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [(g["visitId"], g["actualStart"]) for g in body["gaps"]] == [(str(new_id), "15:00")]
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))


@pytest.mark.asyncio
async def test_keep_plan_then_actual_changes_is_asked_again(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "plan")
    stub.by_month["2026-12"] = _actual_csv_changed()

    body = await _check(client, admin)
    assert body["keptPlanCount"] == 0
    assert [g["actualStart"] for g in body["gaps"]] == ["15:00"]


# --- 人が戻した訪問を自動で合わせ直さない (2 回目のレビュー) ---------------------------


@pytest.mark.asyncio
async def test_undo_then_check_does_not_move_and_lists_gap(client, db, stub) -> None:
    """合わせた後に人が「戻る」で予定の時刻へ戻したら、/check は動かさず、ふつうのずれで聞く。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    await _undo(db, admin.id)
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert body["reapplySkipped"] == []
    assert [g["visitId"] for g in body["gaps"]] == [str(seeded["visit_id"])]
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))
    # GET も同じくふつうのずれで出す
    res = await client.get(
        BASE,
        headers=_bearer(admin),
        params={"week_start": WEEK.isoformat(), "months": body["months"]},
    )
    assert [g["visitId"] for g in res.json()["gaps"]] == [str(seeded["visit_id"])]


@pytest.mark.asyncio
async def test_reimport_in_place_after_align_reapplies(client, db, stub) -> None:
    """差分取込 (同じ訪問の時刻をその場で書き換える) で戻ったときも、/check がもう一度合わせる。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    await _reimport_in_place(db, seeded)

    body = await _check(client, admin)
    assert body["gaps"] == []
    assert [g["visitId"] for g in body["reapplied"]] == [str(seeded["visit_id"])]
    assert await _visit_times(db, seeded["visit_id"]) == (time(15, 30), time(16, 5))


@pytest.mark.asyncio
async def test_undo_after_reapply_is_not_reapplied_again(client, db, stub) -> None:
    """取り込み → 自動で合わせ直し → 人が戻す、の後の /check は動かさない (合わせ直しも note に行を足す)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _reimport_in_place(db, seeded)
    assert (await _check(client, admin))["reappliedCount"] == 1
    await _undo(db, admin_id)
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["gaps"]] == [str(seeded["visit_id"])]
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))


@pytest.mark.asyncio
async def test_keep_plan_after_undo_overwrites_choice(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _undo(db, admin_id)

    res = await client.post(
        f"{BASE}/keep-plan",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit_id"])]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["kept"] == [str(seeded["visit_id"])]
    assert [c.choice for c in await _choices(db)] == ["plan"]
    body = await _check(client, admin)
    assert (body["gaps"], body["keptPlanCount"], body["reappliedCount"]) == ([], 1, 0)


@pytest.mark.asyncio
async def test_align_after_undo_rerecords_actual_with_new_updated_at(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _undo(db, admin_id)
    old = datetime(2026, 1, 1, tzinfo=UTC)
    (c,) = await _choices(db)
    c.updated_at = old
    await db.commit()

    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit_id"])]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["aligned"] == [str(seeded["visit_id"])]
    (c,) = await _choices(db)
    assert c.choice == "actual"
    assert c.updated_at.replace(tzinfo=UTC) > old


@pytest.mark.asyncio
async def test_reapply_keeps_redo_branch(client, db, stub) -> None:
    """自動の合わせ直しは「戻る」の redo 枝を消さない (人が押したときだけ消す)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    iso = WEEK.isocalendar()
    db.add(
        ScheduleOpLog(
            user_id=admin.id,
            iso_year=iso.year,
            iso_week=iso.week,
            op_group_id=uuid.uuid4(),
            op_kind="move_visit_week_only",
            label="前に戻した操作",
            forward_payload={},
            inverse_payload={},
            undone=True,
        )
    )
    await db.commit()

    body = await _check(client, admin)
    assert [g["visitId"] for g in body["reapplied"]] == [str(new_id)]
    logs = (await db.scalars(select(ScheduleOpLog).execution_options(populate_existing=True))).all()
    assert [log.label for log in logs if log.undone] == ["前に戻した操作"]


@pytest.mark.asyncio
async def test_reapply_not_planned_is_reported_with_reason(client, db, stub) -> None:
    """合わせ直せなかった行 (予定の状態でない) は消えず、理由と一緒に reapplySkipped で返す。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    v = await db.scalar(select(Visit).where(Visit.id == new_id))
    v.status = "completed"
    await db.commit()

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [(g["visitId"], g["reason"]) for g in body["reapplySkipped"]] == [
        (str(new_id), "not_planned")
    ]
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))


@pytest.mark.asyncio
async def test_reapply_checked_in_has_reason(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    db.add(_checkin({**seeded, "visit_id": new_id}))
    await db.commit()

    body = await _check(client, admin)
    assert [(g["visitId"], g["reason"]) for g in body["reapplySkipped"]] == [
        (str(new_id), "checked_in")
    ]


@pytest.mark.asyncio
async def test_reapply_failure_rolls_back_and_asks(client, db, stub, monkeypatch) -> None:
    """合わせ直しが例外で止まれば戻し (訪問も答えも変えない)、そのずれを人に聞く一覧へ戻す。"""
    from app.services.kaipoke import actual_gap_io

    seeded = await _seed(db)
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin.id, "actual")
    new_id = await _reimport(db, seeded)
    real_align = actual_gap_io.align_visits

    async def _boom(db_, **kwargs: Any) -> Any:
        await real_align(db_, **kwargs)  # 動かした後で失敗 → rollback で消えること
        raise RuntimeError("boom")

    monkeypatch.setattr(actual_gap_io, "align_visits", _boom)

    body = await _check(client, admin)
    assert body["checked"] is True
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["gaps"]] == [str(new_id)]
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))
    logs = (await db.scalars(select(ScheduleOpLog))).all()
    assert sum("カイポケの実績" in log.label for log in logs) == 1  # 人が合わせた分だけ


@pytest.mark.asyncio
async def test_keep_plan_integrity_error_is_409(client, db, stub, monkeypatch) -> None:
    from sqlalchemy.exc import IntegrityError

    from app.services.kaipoke import actual_gap_io

    seeded = await _seed(db)
    admin = await _make_admin(db)

    async def _race(*args: Any, **kwargs: Any) -> Any:
        raise IntegrityError("INSERT", {}, Exception("unique"))

    monkeypatch.setattr(actual_gap_io, "keep_plan", _race)
    res = await client.post(
        f"{BASE}/keep-plan",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["visit_id"])]},
    )
    assert res.status_code == 409
    assert "同時" in res.json()["detail"]


@pytest.mark.asyncio
async def test_failed_month_is_not_read_from_old_snapshot(client, db, stub) -> None:
    """月をまたぐ週で 11 月が読めなかったら、11 月の古い写しは GET・align・keep-plan でも読まない。"""
    from app.services.kaipoke.sources import parse_csv_rows

    cross = date(2026, 11, 30)
    seeded = await _seed(db)
    patient_id, staff_id = seeded["patient_id"], seeded["staff_id"]
    # 11/30 (月) にも予定 16:35 の訪問。11 月の実績の写しは前に読んだ古いもの (15:30)。
    nov = Visit(
        patient_id=patient_id,
        visit_date=cross,
        start_time=time(16, 35),
        end_time=time(17, 10),
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=staff_id,
    )
    db.add(nov)
    seeded["visit"].visit_date = date(2026, 12, 1)
    await save_snapshot(
        db,
        office_id=None,
        month="2026-12",
        week_start=cross,
        csv_text=_csv(
            _kp(cross, time(16, 35), time(17, 10)),
            _kp(date(2026, 12, 1), time(16, 35), time(17, 10)),
        ),
        source_op="smart-apply",
    )
    db.add(
        KaipokeSourceSnapshot(
            kind="actual_csv",
            period_start=date(2026, 11, 1),
            status="ok",
            rows=parse_csv_rows(_csv(_kp(cross, time(15, 30), time(16, 5)))),
            row_count=1,
            fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
    )
    await db.commit()
    nov_id, dec_id = nov.id, seeded["visit_id"]
    admin = await _make_admin(db)
    # 11 月は読めない (export の失敗・古い ok の写しはそのまま残る)
    stub.by_month["2026-12"] = _csv(_kp(date(2026, 12, 1), time(15, 30), time(16, 5)))

    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": cross.isoformat()}
    )
    body = res.json()
    assert body["checked"] is True, body
    assert body["months"] == ["2026-12"]
    assert [g["visitId"] for g in body["gaps"]] == [str(dec_id)]

    res = await client.get(
        BASE,
        headers=_bearer(admin),
        params={"week_start": cross.isoformat(), "months": body["months"]},
    )
    assert [g["visitId"] for g in res.json()["gaps"]] == [str(dec_id)]
    req = {"weekStart": cross.isoformat(), "visitIds": [str(nov_id)], "months": body["months"]}
    res = await client.post(f"{BASE}/keep-plan", headers=_bearer(admin), json=req)
    assert res.json() == {
        "kept": [],
        "skipped": [{"visitId": str(nov_id), "reason": "no_longer_gap"}],
    }
    res = await client.post(f"{BASE}/align", headers=_bearer(admin), json=req)
    assert res.json()["aligned"] == []
    assert res.json()["skipped"] == [{"visitId": str(nov_id), "reason": "no_longer_gap"}]
    assert await _visit_times(db, nov_id) == (time(16, 35), time(17, 10))


# --- 人が戻した答えを外す・取り込み前に戻す (最後のレビュー) ------------------------


@pytest.mark.asyncio
async def test_undo_then_check_forgets_actual_and_replace_does_not_reapply(
    client, db, stub
) -> None:
    """合わせた → 人が戻す → /check で答えを外して聞く → 置換取込 → /check でも動かさない。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _undo(db, admin_id)

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["gaps"]] == [str(seeded["visit_id"])]
    assert await _choices(db) == []

    new_id = await _reimport(db, seeded)
    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert body["reapplySkipped"] == []
    assert [g["visitId"] for g in body["gaps"]] == [str(new_id)]
    assert await _visit_times(db, new_id) == (time(16, 35), time(17, 10))
    assert await _choices(db) == []


@pytest.mark.asyncio
async def test_get_does_not_forget_actual_choice(client, db, stub) -> None:
    """答えを外すのは /check だけ (GET は読むだけ)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _undo(db, admin_id)

    res = await client.get(BASE, headers=_bearer(admin), params={"week_start": WEEK.isoformat()})
    assert [g["visitId"] for g in res.json()["gaps"]] == [str(seeded["visit_id"])]
    assert [c.choice for c in await _choices(db)] == ["actual"]


@pytest.mark.asyncio
async def test_restore_snapshot_is_not_reapplied(client, db, stub) -> None:
    """取り込み前に戻すで、取り込みの刻印が最後の note の訪問が戻っても、合わせ直さない。"""
    from app.models.inbound_snapshot import InboundSnapshot
    from app.services.kaipoke.inbound import _stamp_note
    from app.services.kaipoke.inbound_snapshot import restore_snapshot, snapshot_week

    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    _stamp_note(seeded["visit"], "カイポケ置換取込", TODAY)
    await snapshot_week(db, WEEK, kind="replace", user_id=admin_id)
    await db.commit()
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")

    await db.execute(select(Visit).execution_options(populate_existing=True))
    snap = await db.scalar(select(InboundSnapshot))
    await restore_snapshot(db, snap, now=datetime(2026, 12, 7, 16, 0, tzinfo=UTC))  # JST 12/8
    await db.commit()
    restored = await db.scalar(
        select(Visit).where(Visit.patient_id == seeded["patient_id"], Visit.deleted_at.is_(None))
    )
    restored_id = restored.id
    assert restored.note.splitlines()[-1] == "取り込み前に戻す 12/8"

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["gaps"]] == [str(restored_id)]
    assert await _visit_times(db, restored_id) == (time(16, 35), time(17, 10))
    # 人が戻したものと同じく、/check が actual の答えを外す
    assert await _choices(db) == []


@pytest.mark.asyncio
async def test_choice_updated_after_read_is_not_forgotten(db, stub, monkeypatch) -> None:
    """人が戻したずれの答えを外すとき、読んだ後に覚え直した答え (updated_at が新しい) は残し、
    読んだときのままの答えは消す (境目の両側)。"""
    from sqlalchemy import update

    from app.models.kaipoke_actual_gap_choice import KaipokeActualGapChoice
    from app.services.kaipoke import actual_gap_io
    from app.services.kaipoke.actual_gap_io import list_week_gaps

    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _undo(db, admin_id)
    # 答えを少し過去の時刻にしておく (覚え直しの時刻も「今より前」にして、時計の時刻で
    # 比べる作りでは消えてしまう場合を作るため)
    (c,) = await _choices(db)
    c.updated_at = datetime.now(UTC) - timedelta(minutes=10)
    await db.commit()

    real_choice_rows = actual_gap_io._choice_rows

    async def rows_then_realigned(session, days):
        rows = await real_choice_rows(session, days)
        # 読んだ直後に、別の要求が［実績に合わせる］で覚え直したのと同じ (ORM の写しは古いまま)。
        # 覚え直しの時刻は読んだ値より新しいが今より前 (PG の now() はトランザクションの始まり)。
        await session.execute(
            update(KaipokeActualGapChoice)
            .values(updated_at=datetime.now(UTC) - timedelta(minutes=5))
            .execution_options(synchronize_session=False)
        )
        return rows

    monkeypatch.setattr(actual_gap_io, "_choice_rows", rows_then_realigned)
    out = await list_week_gaps(db, WEEK, TODAY, forget_human_reverted=True)
    await db.commit()
    assert [g.visit_id for g in out.result.gaps] == [seeded["visit_id"]]
    assert [c.choice for c in await _choices(db)] == ["actual"]

    # 覚え直しが無ければ (読んだときのまま) 消える
    monkeypatch.setattr(actual_gap_io, "_choice_rows", real_choice_rows)
    db.expire_all()
    await list_week_gaps(db, WEEK, TODAY, forget_human_reverted=True)
    await db.commit()
    assert await _choices(db) == []


@pytest.mark.asyncio
async def test_note_line_added_after_import_is_asked_again(client, db, stub) -> None:
    """取り込みの刻印の後に人が note へ行を足すと、人が戻したものとして合わせ直さず聞く (意図どおり)。"""
    seeded = await _seed(db)
    admin = await _make_admin(db)
    admin_id = admin.id
    stub.by_month["2026-12"] = _actual_csv()
    await _answer(db, stub, seeded, admin_id, "actual")
    await _reimport_in_place(db, seeded)
    v = await db.scalar(select(Visit).where(Visit.id == seeded["visit_id"]))
    v.note = f"{v.note}\n鍵はポストの中"
    await db.commit()

    body = await _check(client, admin)
    assert body["reappliedCount"] == 0
    assert [g["visitId"] for g in body["gaps"]] == [str(seeded["visit_id"])]
    assert await _visit_times(db, seeded["visit_id"]) == (time(16, 35), time(17, 10))
    assert await _choices(db) == []


@pytest.mark.asyncio
async def test_months_must_be_year_month(client, db, stub) -> None:
    seeded = await _seed(db)
    admin = await _make_admin(db)
    res = await client.get(
        BASE,
        headers=_bearer(admin),
        params={"week_start": WEEK.isoformat(), "months": ["2026-1"]},
    )
    assert res.status_code == 422
    for path in ("align", "keep-plan"):
        res = await client.post(
            f"{BASE}/{path}",
            headers=_bearer(admin),
            json={
                "weekStart": WEEK.isoformat(),
                "visitIds": [str(seeded["visit_id"])],
                "months": ["2026/12"],
            },
        )
        assert res.status_code == 422, path


def test_months_response_must_be_year_month() -> None:
    from pydantic import ValidationError

    from app.schemas.integrations import ActualGapsRead

    assert ActualGapsRead(weekStart=WEEK, checked=True, months=["2026-12"]).months == ["2026-12"]
    with pytest.raises(ValidationError):
        ActualGapsRead(weekStart=WEEK, checked=True, months=["12月"])
