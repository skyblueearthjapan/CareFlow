"""一般 (staff) も管理者と同じ範囲を読める — 書き込みと伏せる欄は変えない (2026-12-20).

設計: docs/plans/staff-view-all-design-2026-12-20.md

検証観点:
  1. 一般で全員分の一覧・詳細が返る (患者・スタッフ・訪問・音声記録・勤務の申請・コース・休み)
  2. 一般で書き込みは 403 / 404 のまま (患者・スタッフ・コース・休み・勤務表・
     キャンセル見込みの判定・他人の音声記録の PATCH・他人の勤務の申請の POST)
  3. 一般で保険証の住所・患者様の連絡先・他人のスタッフ連絡先・NG スタッフ・
     カイポケ照合・SMS は見えない
  4. 「見るだけ開ける」(PO 2026-12-20): 訪問頻度・改善提案・コース負荷・訪問の写真・
     月の実績の読み取りは一般も 200。書き込みと、読むと DB やカイポケに触れる GET
     (status-impact・月の実績の一覧と反映の状態) は 403 のまま
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from uuid import uuid4

import pytest

from app.core.security import create_access_token, hash_password
from app.models import Patient, Staff, User, Visit
from app.models.visit_photo import VisitPhoto
from app.models.visit_recording import VisitRecording

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _make_staff(db, name: str, **kwargs) -> Staff:
    s = Staff(name=name, **kwargs)
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


async def _make_user(db, email: str, role: str, staff_id=None) -> User:
    user = User(
        email=email,
        password_hash=hash_password("x"),
        role=role,
        staff_id=staff_id,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


def _bearer(user: User) -> dict[str, str]:
    token = create_access_token(subject=user.id, role=user.role, staff_id=user.staff_id)
    return {"Authorization": f"Bearer {token}"}


async def _make_patient(db, code: str, **kwargs) -> Patient:
    p = Patient(code=code, name=f"試験{code}", special_week_active=[], **kwargs)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


async def _make_visit(db, patient: Patient, staff_id) -> Visit:
    v = Visit(
        patient_id=patient.id,
        primary_staff_id=staff_id,
        visit_date=date(2026, 12, 14),
        start_time=time(9, 0),
        end_time=time(10, 0),
        type="regular",
        status="planned",
        source="manual",
    )
    db.add(v)
    await db.commit()
    await db.refresh(v)
    return v


async def _setup(db):
    """一般 1 名 (本人) と、本人と関わらない別の職員・患者・訪問を作る."""
    me = await _make_staff(db, "本人 一般")
    other = await _make_staff(db, "他人 職員", phone="09012345678", phone_display="090-1234-5678")
    user = await _make_user(db, f"view-all-{uuid4().hex[:8]}@example.com", "staff", me.id)
    patient = await _make_patient(
        db, f"P-VA-{uuid4().hex[:6]}", address="試験市1-1", insurance_address="試験市2-2"
    )
    visit = await _make_visit(db, patient, other.id)
    return me, other, user, patient, visit


# ---------------------------------------------------------------------------
# 1. 全員分が読める
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_staff_reads_unrelated_patient_but_not_insurance_address(client, db) -> None:
    _me, _other, user, patient, _visit = await _setup(db)

    res = await client.get("/api/v1/patients", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert patient.code in {p["code"] for p in res.json()}

    res = await client.get(f"/api/v1/patients/{patient.id}", headers=_bearer(user))
    assert res.status_code == 200, res.text
    body = res.json()
    # 訪問先の住所は見せる (2026-12-20)。保険証の住所と NG スタッフの件数は伏せる。
    assert body["address"] == "試験市1-1"
    assert body["insurance_address"] is None
    assert body["ng_staff_count"] == 0


@pytest.mark.asyncio
async def test_staff_reads_other_staff_without_contacts(client, db) -> None:
    me, other, user, _patient, _visit = await _setup(db)

    res = await client.get("/api/v1/staff", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert {str(me.id), str(other.id)} <= {s["id"] for s in res.json()}

    res = await client.get(f"/api/v1/staff/{other.id}", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert res.json()["phone"] is None
    assert res.json()["phone_display"] is None


@pytest.mark.asyncio
async def test_staff_reads_unrelated_visit_without_adjust(client, db) -> None:
    """担当外の訪問も 404 にせず返す。合わせる (書き込み) の可否は本人の分だけのまま."""
    _me, _other, user, _patient, visit = await _setup(db)

    res = await client.get("/api/v1/visits", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert str(visit.id) in {v["id"] for v in res.json()}

    res = await client.get(f"/api/v1/visits/{visit.id}", headers=_bearer(user))
    assert res.status_code == 200, res.text
    assert res.json()["actual_adjust_allowed"] is False
    assert res.json()["actual_manual_arrival_allowed"] is False


@pytest.mark.asyncio
async def test_staff_reads_admin_only_lists_now_open(client, db) -> None:
    _me, other, user, _patient, _visit = await _setup(db)
    h = _bearer(user)

    for path in (
        "/api/v1/courses",
        "/api/v1/dashboard/cancel-rates",
        "/api/v1/dashboard/cancel-candidates",
        "/api/v1/dashboard/staff-performance",
        "/api/v1/staff/overrides-week?iso_year=2026&iso_week=51",
        f"/api/v1/staff/{other.id}/shift-requests",
        f"/api/v1/staff/{other.id}/shifts",
        "/api/v1/leave/closed-days?month=2026-12",
        "/api/v1/leave/month/2026-12/kinmu-sheets",
        "/api/v1/leave/month/2026-12",
        "/api/v1/visit-history?from=2026-12-14&to=2026-12-14",
    ):
        res = await client.get(path, headers=h)
        assert res.status_code == 200, (path, res.text)


@pytest.mark.asyncio
async def test_staff_reads_other_recording_but_cannot_patch(client, db) -> None:
    _me, other, user, _patient, _visit = await _setup(db)
    row = VisitRecording(
        staff_id=other.id,
        recorded_at=datetime.now(UTC),
        duration_sec=30,
        status="unlinked",
        consent_confirmed=True,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    h = _bearer(user)

    res = await client.get(f"/api/v1/visit-recordings/{row.id}", headers=h)
    assert res.status_code == 200, res.text

    res = await client.get("/api/v1/visit-recordings", headers=h)
    assert res.status_code == 200, res.text
    assert str(row.id) in {r["id"] for r in res.json()["items"]}

    res = await client.patch(
        f"/api/v1/visit-recordings/{row.id}", headers=h, json={"reviewed": True}
    )
    assert res.status_code == 404, res.text
    await db.refresh(row)
    assert row.reviewed_at is None


# ---------------------------------------------------------------------------
# 2. 書き込みは今までどおり
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_staff_cannot_submit_shift_request_for_other(client, db) -> None:
    _me, other, user, _patient, _visit = await _setup(db)
    res = await client.post(
        f"/api/v1/staff/{other.id}/shift-requests",
        headers=_bearer(user),
        json={"target_month": "2027-01-01", "content": "試験"},
    )
    assert res.status_code == 404, res.text


@pytest.mark.asyncio
async def test_staff_writes_stay_forbidden(client, db) -> None:
    _me, other, user, patient, _visit = await _setup(db)
    h = _bearer(user)

    cases = [
        ("POST", "/api/v1/patients", {}),
        ("PATCH", f"/api/v1/patients/{patient.id}", {"name": "変更"}),
        ("DELETE", f"/api/v1/patients/{patient.id}", None),
        ("POST", "/api/v1/staff", {}),
        ("PATCH", f"/api/v1/staff/{other.id}", {"name": "変更"}),
        ("POST", "/api/v1/courses", {}),
        ("PUT", f"/api/v1/dashboard/cancel-candidates/{uuid4()}", {}),
        ("POST", "/api/v1/leave/day", {}),
        ("PUT", "/api/v1/leave/closed-days", {}),
        ("POST", "/api/v1/leave/month/2026-12/confirm", {}),
        ("POST", "/api/v1/leave/month/2026-12/kinmu-sheets/rebuild", {}),
        ("PUT", f"/api/v1/staff/{other.id}/shifts", {}),
        ("POST", f"/api/v1/staff/{other.id}/overrides", {}),
    ]
    for method, path, body in cases:
        res = await client.request(method, path, headers=h, json=body)
        assert res.status_code == 403, (method, path, res.status_code, res.text)


# ---------------------------------------------------------------------------
# 3. 伏せたままのもの
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_staff_cannot_read_admin_only_details(client, db) -> None:
    _me, other, user, patient, _visit = await _setup(db)
    h = _bearer(user)

    for path in (
        f"/api/v1/patients/{patient.id}/ng-staff",
        f"/api/v1/staff/{other.id}/ng-patients",
        f"/api/v1/patients/{patient.id}/contacts",
        "/api/v1/patients/contacts/summary",
        "/api/v1/leave/compare/latest?month=2026-12",
        "/api/v1/sms/batches",
    ):
        res = await client.get(path, headers=h)
        assert res.status_code == 403, (path, res.text)


# ---------------------------------------------------------------------------
# 4. 見るだけ開ける (PO 2026-12-20)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_staff_reads_view_only_endpoints(client, db) -> None:
    _me, _other, user, patient, _visit = await _setup(db)
    h = _bearer(user)

    for path in (
        "/api/v1/schedule/v2/visit-frequency-week?week_start=2026-12-14",
        f"/api/v1/schedule/v2/improvement-suggestions?patient_id={patient.id}"
        "&iso_year=2026&iso_week=51",
        f"/api/v1/patients/{patient.id}/fixed-visits/course-load",
        f"/api/v1/patients/{patient.id}/visit-frequency-preview",
        "/api/v1/monthly-actual/2026-12/staff-summary",
        "/api/v1/monthly-actual/2026-12/report",
    ):
        res = await client.get(path, headers=h)
        assert res.status_code == 200, (path, res.text)

    # 月の一覧の Excel はカイポケとの突き合わせが入るので管理者だけ (2026-12-20 PO)。
    res = await client.get("/api/v1/monthly-actual/2026-12/export.xlsx", headers=h)
    assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_staff_still_forbidden_on_reads_with_side_effects(client, db) -> None:
    """読むと判定し直す・カイポケへ問い合わせる・試走で書く GET は開けない."""
    _me, _other, user, patient, _visit = await _setup(db)
    h = _bearer(user)

    for path in (
        f"/api/v1/patients/{patient.id}/status-impact?to=active",
        "/api/v1/monthly-actual/2026-12",
        "/api/v1/monthly-actual/2026-12/apply/status",
    ):
        res = await client.get(path, headers=h)
        assert res.status_code == 403, (path, res.text)


@pytest.mark.asyncio
async def test_staff_view_only_writes_stay_forbidden(client, db) -> None:
    _me, _other, user, patient, _visit = await _setup(db)
    h = _bearer(user)

    cases = [
        ("PUT", f"/api/v1/patients/{patient.id}/fixed-visits", {}),
        ("POST", f"/api/v1/patients/{patient.id}/status-change", {}),
        ("POST", "/api/v1/schedule/v2/improvement-suggestions/dismiss", {}),
        ("POST", "/api/v1/schedule/v2/improvement-suggestions/apply-swap", {}),
        ("POST", "/api/v1/monthly-actual/2026-12/judge", None),
        ("POST", "/api/v1/monthly-actual/2026-12/apply", {"dry_run": True}),
    ]
    for method, path, body in cases:
        res = await client.request(method, path, headers=h, json=body)
        assert res.status_code == 403, (method, path, res.status_code, res.text)


@pytest.mark.asyncio
async def test_staff_reads_photos_of_unrelated_visit_but_cannot_write(
    client, db, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("VISIT_PHOTOS_DIR", str(tmp_path))
    _me, _other, user, _patient, visit = await _setup(db)
    photo_id = uuid4()
    path = tmp_path / str(visit.id) / f"{photo_id}.jpg"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xd8\xff-test")
    db.add(
        VisitPhoto(
            id=photo_id,
            visit_id=visit.id,
            file_path=str(path),
            mime_type="image/jpeg",
            size_bytes=path.stat().st_size,
            uploaded_at=datetime.now(UTC),
        )
    )
    await db.commit()
    h = _bearer(user)

    res = await client.get(f"/api/v1/visits/{visit.id}/photos", headers=h)
    assert res.status_code == 200, res.text
    assert [p["id"] for p in res.json()] == [str(photo_id)]

    res = await client.get(f"/api/v1/visits/{visit.id}/photos/{photo_id}/download", headers=h)
    assert res.status_code == 200, res.text
    assert res.content == b"\xff\xd8\xff-test"

    # 担当外の訪問へのアップロードは今までどおり 404、削除は 403。
    res = await client.post(
        f"/api/v1/visits/{visit.id}/photos",
        headers=h,
        files={"file": ("a.jpg", b"\xff\xd8\xff", "image/jpeg")},
    )
    assert res.status_code == 404, res.text
    res = await client.delete(f"/api/v1/visits/{visit.id}/photos/{photo_id}", headers=h)
    assert res.status_code == 403, res.text
    assert path.exists()
    assert len(list((tmp_path / str(visit.id)).iterdir())) == 1
