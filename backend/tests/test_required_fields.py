"""カイポケ送信に要る登録の項目を必須にする試験 (登録・変更・申請・Excel).

正典: ``docs/plans/kaipoke-send-required-fields-design-2026-12-24.md`` §A。
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.models.office import Office
from app.models.patient import Patient
from app.models.staff import Staff
from app.schemas.v2.patient_excel import PatientExcelImportRow
from app.services.patient_excel.importer import apply_required_check_to_row
from app.services.pending_request_applier import PendingRequestApplier, PendingRequestApplyError
from tests.test_pending_request_applier import _make_pending
from tests.test_unsent_summary import _bearer, _make_user

STAFF_URL = "/api/v1/staff"
PATIENT_URL = "/api/v1/patients"
OFFICE_URL = "/api/v1/offices"


@pytest.fixture
async def office(db) -> Office:
    row = Office(name="稲毛", code="INAGE", kaipoke_name="稲毛")
    db.add(row)
    await db.commit()
    return row


async def _add(db, row: Any) -> Any:
    db.add(row)
    await db.commit()
    return row


# --- 職員 ---------------------------------------------------------------------------------


async def test_staff_create_requires_qualification_and_office(client, db, office) -> None:
    headers = _bearer(await _make_user(db, "rq-a@example.com"))
    res = await client.post(STAFF_URL, json={"name": "佐藤"}, headers=headers)
    assert res.status_code == 422
    assert "資格・主担当拠点" in res.json()["detail"]
    body = {"name": "佐藤", "qualification": "看護師", "primary_office_id": str(office.id)}
    assert (await client.post(STAFF_URL, json=body, headers=headers)).status_code == 201


async def test_staff_patch_uses_the_merged_result(client, db, office) -> None:
    headers = _bearer(await _make_user(db, "rq-b@example.com"))
    staff = await _add(db, Staff(name="佐藤", role="staff"))
    url = f"{STAFF_URL}/{staff.id}"

    async def patch(**body: Any) -> int:
        return (await client.patch(url, json=body, headers=headers)).status_code

    # 過去の抜けがあっても、関係ない項目・休職・退職は止めない。
    assert await patch(note="メモ") == 200
    assert await patch(status="on_leave") == 200
    # 在籍へ戻すとき・片方だけ入れるときは止める。
    assert await patch(status="active") == 422
    assert await patch(qualification="看護師") == 422
    assert await patch(qualification="看護師", primary_office_id=str(office.id)) == 200
    assert await patch(status="active") == 200
    assert await patch(qualification=None) == 422
    # 退職者の変更は止めない。
    assert await patch(status="retired", qualification=None) == 200


# --- 患者 ---------------------------------------------------------------------------------


def _patient_body(office: Office, **over: Any) -> dict[str, Any]:
    return {
        "name": "山田",
        "status": "active",
        "insurance": "medical",
        "visit_category": "general",
        "primary_office_id": str(office.id),
        **over,
    }


@pytest.mark.parametrize(
    ("missing", "label"),
    [
        ("insurance", "保険"),
        ("visit_category", "訪問看護区分"),
        ("primary_office_id", "主担当拠点"),
    ],
)
async def test_active_patient_create_requires(client, db, office, missing: str, label: str) -> None:
    headers = _bearer(await _make_user(db, "rq-c@example.com"))
    body = _patient_body(office)
    del body[missing]
    res = await client.post(PATIENT_URL, json=body, headers=headers)
    assert res.status_code == 422
    assert label in res.json()["detail"]
    # 状態を省いたときの既定も稼働中。
    del body["status"]
    assert (await client.post(PATIENT_URL, json=body, headers=headers)).status_code == 422
    # 開始前の方は、決まる前でも保存できる。
    body["status"] = "pending"
    assert (await client.post(PATIENT_URL, json=body, headers=headers)).status_code == 201


async def test_active_patient_create_with_all(client, db, office) -> None:
    headers = _bearer(await _make_user(db, "rq-d@example.com"))
    res = await client.post(PATIENT_URL, json=_patient_body(office), headers=headers)
    assert res.status_code == 201, res.text


async def test_patient_patch_and_status_change(client, db, office) -> None:
    headers = _bearer(await _make_user(db, "rq-e@example.com"))
    patient = await _add(
        db, Patient(code="RQ-1", name="山田", status="active", special_week_active=[])
    )
    url = f"{PATIENT_URL}/{patient.id}"

    async def patch(**body: Any) -> int:
        return (await client.patch(url, json=body, headers=headers)).status_code

    async def change(status: str) -> int:
        res = await client.post(f"{url}/status-change", json={"status": status}, headers=headers)
        return res.status_code

    # 稼働中で過去の抜けがあっても、関係ない項目の変更と休止は止めない。
    assert await patch(note="メモ") == 200
    assert await patch(insurance="medical") == 422
    assert await patch(status="suspended") == 200
    # 稼働中へ戻すときは、どちらの入口でも止める。
    assert await patch(status="active") == 422
    assert await change("active") == 422
    await db.refresh(patient)
    assert patient.status == "suspended"
    # 稼働中でなければ片方だけでも保存できる。同じ変更で入れれば稼働中にできる。
    assert await patch(insurance="medical") == 200
    assert await patch(status="active", primary_office_id=str(office.id)) == 200
    assert await patch(insurance=None) == 422
    assert await change("admitted") == 200
    assert await change("active") == 200


# --- 拠点 ---------------------------------------------------------------------------------


async def test_office_requires_kaipoke_name(client, db) -> None:
    headers = _bearer(await _make_user(db, "rq-f@example.com"))
    for name in (None, "", "  "):
        body = {"name": "都賀", "kaipoke_name": name}
        assert (await client.post(OFFICE_URL, json=body, headers=headers)).status_code == 422
    body = {"name": "都賀", "kaipoke_name": "都賀"}
    res = await client.post(OFFICE_URL, json=body, headers=headers)
    assert res.status_code == 201
    url = f"{OFFICE_URL}/{res.json()['id']}"
    assert (await client.patch(url, json={"note": "x"}, headers=headers)).status_code == 200
    res = await client.patch(url, json={"kaipoke_name": None}, headers=headers)
    assert res.status_code == 422
    assert "カイポケの事業所名" in res.json()["detail"]


# --- 申請 ---------------------------------------------------------------------------------


async def test_pending_request_create(db, office) -> None:
    admin = await _make_user(db, "rq-g@example.com")

    async def approve(kind: str, payload: dict[str, Any]) -> None:
        row = await _make_pending(db, requester=admin, request_type=kind, payload=payload)
        await PendingRequestApplier().apply(db, row, actor=admin)

    with pytest.raises(PendingRequestApplyError, match="資格") as err:
        await approve("staff_create", {"name": "佐藤", "primary_office_id": str(office.id)})
    assert err.value.http_status == 422
    body = {"name": "佐藤", "primary_office_id": str(office.id), "qualification": "准看護師"}
    await approve("staff_create", body)
    assert (await db.scalar(select(Staff.qualification))) == "准看護師"

    with pytest.raises(PendingRequestApplyError, match="訪問看護区分"):
        await approve(
            "patient_create",
            {"name": "山田", "insurance": "medical", "primary_office_id": str(office.id)},
        )
    await approve("patient_create", _patient_body(office))
    assert (await db.scalar(select(Patient.visit_category))) == "general"
    await approve("patient_create", {"name": "鈴木", "status": "pending"})


async def test_pending_request_status_update(db) -> None:
    admin = await _make_user(db, "rq-h@example.com")
    staff = await _add(db, Staff(name="佐藤", role="staff", status="on_leave"))
    patient = await _add(db, Patient(code="RQ-2", name="山田", status="suspended"))
    for kind, payload in (
        ("staff_status_update", {"staff_id": str(staff.id), "status": "active"}),
        ("patient_status_update", {"patient_id": str(patient.id), "status": "active"}),
    ):
        row = await _make_pending(db, requester=admin, request_type=kind, payload=payload)
        with pytest.raises(PendingRequestApplyError) as err:
            await PendingRequestApplier().apply(db, row, actor=admin)
        assert err.value.http_status == 422


# --- Excel --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op", "current", "error"),
    [
        ({"_op": "new", "status": "active", "insurance": "medical"}, None, True),
        ({"_op": "new", "status": "pending"}, None, False),
        ({"_op": "new", "status": "active", "insurance": "care", "primary_office_id": 1}, 0, False),
        # 過去の抜けがある稼働中の方: 関係ない列の更新は通す。
        ({"_op": "update", "note": "x"}, {"status": "active"}, False),
        ({"_op": "update", "insurance": "medical"}, {"status": "active"}, True),
        ({"_op": "update", "insurance": None}, {"status": "suspended"}, False),
        ({"_op": "update", "status": "suspended"}, {"status": "active"}, False),
        ({"_op": "update", "status": "active"}, {"status": "pending"}, True),
        ({"_op": "resurrect", "_updates": {}}, {"status": "active"}, True),
        ({"_op": "delete"}, {"status": "active"}, False),
    ],
)
def test_excel_row_check(op: dict[str, Any], current: Any, error: bool) -> None:
    row = PatientExcelImportRow(row_number=2, operation="new")
    patient = Patient(name="山田", **current) if current else None
    got = apply_required_check_to_row(row, op, patient)
    assert (got is None) is error
    assert (row.operation == "error") is error
    assert bool(row.error_message) is error
