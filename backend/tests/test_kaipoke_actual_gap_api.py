"""/integrations/kaipoke/actual-gaps — 実績だけ時刻が変わった訪問の API (RPA はモック).

正典: docs/plans/inbound-actual-gap-design-2026-12-07.md §3-1・§4。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any

import pytest
from sqlalchemy import select

from app.api.v1 import integrations as integrations_api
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
    return {"visit": visit, "neighbor": neighbor, "patient": patient, "staff": staff}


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
    import uuid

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


@pytest.mark.asyncio
async def test_align_checked_in_visit_is_409(client, db, stub) -> None:
    """打刻の付いた訪問を合わせようとすると 409 で、何も変えない。

    (一覧の後に打刻された場合と同じ: 合わせる側は一覧に頼らず打刻を確かめ直す。)
    """
    seeded = await _seed(db)
    admin = await _make_admin(db)
    vid = seeded["visit"].id
    db.add(
        VisitCheckin(
            visit_id=vid,
            patient_id=seeded["patient"].id,
            staff_id=seeded["staff"].id,
            kind="arrival",
            scanned_at=datetime(2026, 12, 7, 6, 30, tzinfo=UTC),
            match_status="match",
            threshold_snapshot={"v": 1},
        )
    )
    await db.commit()
    stub.by_month["2026-12"] = _actual_csv()
    res = await client.post(
        f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()}
    )
    assert res.json()["gaps"] == []
    assert res.json()["checkedIn"] == 1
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
    admin = await _make_admin(db)
    stub.by_month["2026-12"] = _actual_csv()
    await client.post(f"{BASE}/check", headers=_bearer(admin), json={"weekStart": WEEK.isoformat()})
    res = await client.post(
        f"{BASE}/align",
        headers=_bearer(admin),
        json={"weekStart": WEEK.isoformat(), "visitIds": [str(seeded["neighbor"].id)]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["aligned"] == []
    assert res.json()["skipped"][0]["reason"] == "not_found"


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
