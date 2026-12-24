"""送信の前の確認 (send_check) の試験.

正典: ``docs/plans/kaipoke-send-required-fields-design-2026-12-24.md`` §B。
"""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import date, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models.correction_sheet import CorrectionSheet
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_job import KaipokeJobItem
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import Visit
from app.services.kaipoke import month_send as ms
from app.services.kaipoke import month_status as mst
from app.services.kaipoke.csv_builder import HEADER
from app.services.kaipoke.csv_snapshot import save_snapshot
from app.services.kaipoke.send_check import (
    BLOCKED_TEXT,
    INCOMPLETE_REASON,
    blocked_item_codes,
    load_masters,
)
from app.services.kaipoke.staff_qualifications import staff_qualifications_payload
from app.services.kaipoke.sync_report_items import REASON_LABELS
from tests.test_unsent_summary import (
    OFFICE_NAME,
    PATIENT_NAME,
    STAFF_NAME,
    UNSENT_URL,
    _add_visit,
    _bearer,
    _future_monday,
    _jst_today,
    _make_user,
    _month_of,
    _seed_master,
    stub_kaipoke,  # noqa: F401  (fixture)
)

APPLY_URL = "/api/v1/integrations/apply"


@pytest.fixture(autouse=True)
async def _clear_month_cache() -> AsyncIterator[None]:
    mst.clear_cache()
    yield
    mst.clear_cache()


def _item(id_: int, action: str = "add", **after: Any) -> SimpleNamespace:
    base = {
        "user_name": PATIENT_NAME,
        "date": "3",
        "start_time": "10:00",
        "end_time": "10:35",
        "staff1": STAFF_NAME,
        "staff2": "",
    }
    side = {**base, **after}
    if action == "delete":
        return SimpleNamespace(id=id_, action=action, before=side, after={})
    return SimpleNamespace(id=id_, action=action, before={}, after=side)


async def _codes(db, *items: SimpleNamespace) -> dict[Any, str]:
    return blocked_item_codes(items, await load_masters(db))


def _csv_row(
    d: date,
    *,
    staff: str = STAFF_NAME,
    job: str = "看護師",
    user: str = PATIENT_NAME,
    business: str = "医療保険",
    start: str = "10:00",
    end: str = "10:35",
) -> list[str]:
    return [
        *(staff, job, "", "", "", "", "", "", OFFICE_NAME, str(d.day)),
        *("月火水木金土日"[d.weekday()], user, business, "精神基本療養費Ⅰ・正看"),
        *(start, end, "35", ""),
    ]


async def _save(db, monday: date, rows: list[list[str]]) -> None:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows([HEADER, *rows])
    await save_snapshot(
        db,
        office_id=None,
        month=_month_of(monday),
        week_start=None,
        csv_text=buf.getvalue(),
        source_op="test",
    )
    await db.commit()


async def _unsent(client, admin, monday: date) -> dict[str, Any]:
    res = await client.post(
        UNSENT_URL, json={"week_start": monday.isoformat()}, headers=_bearer(admin)
    )
    assert res.status_code == 200, res.text
    return res.json()


def _by_code(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {e["code"]: e for e in entries}


# --- 判定 ---------------------------------------------------------------------------------


async def test_no_gap_blocks_nothing(db) -> None:
    await _seed_master(db)
    assert await _codes(db, _item(1), _item(2, "delete"), _item(3, "edit")) == {}


async def test_missing_qualification_of_first_and_second_staff(db) -> None:
    seeded = await _seed_master(db)
    db.add(Staff(name="新人　次郎", role="staff", primary_office_id=seeded["office"].id))
    await db.commit()
    codes = await _codes(
        db, _item(1, staff1="新人 次郎"), _item(2, staff2="新人　次郎", start_time="9:00"), _item(3)
    )
    assert codes == {1: "staff_qualification_missing", 2: "staff_qualification_missing"}


async def test_same_name_staff_with_different_qualifications(db) -> None:
    await _seed_master(db)
    db.add(Staff(name="田中 看護師", role="staff", qualification="准看護師"))
    await db.commit()
    assert await _codes(db, _item(1)) == {1: "staff_qualification_ambiguous"}


async def test_deleted_staff_and_unknown_names_do_not_block(db) -> None:
    await _seed_master(db)
    assert await _codes(db, _item(1, staff1="知らない 人", user_name="知らない 方")) == {}


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("insurance", "patient_insurance_missing"),
        ("primary_office_id", "patient_office_missing"),
    ],
)
async def test_patient_gap(db, field: str, code: str) -> None:
    seeded = await _seed_master(db)
    setattr(seeded["patient"], field, None)
    await db.commit()
    assert await _codes(db, _item(1)) == {1: code}
    # 消すだけの行は、保険も拠点も要らない。
    assert await _codes(db, _item(2, "delete")) == {}


@pytest.mark.parametrize(
    ("staff_qual", "insurance", "after"),
    [
        (None, "medical", {"start_time": "14:00", "end_time": "14:35"}),
        ("看護師", None, {"start_time": "14:00", "end_time": "14:35"}),
        ("看護師", None, {"date": "4"}),
        ("看護師", "medical", {"start_time": "14:00", "end_time": "13:35"}),
    ],
)
async def test_split_delete_waits_with_the_blocked_add(db, staff_qual, insurance, after) -> None:
    """正看/准看と時刻・日が同時に変わった訪問：add だけ外れて予定が消えないこと。"""
    seeded = await _seed_master(db)
    seeded["staff"].qualification = staff_qual
    seeded["patient"].insurance = insurance
    await db.commit()
    codes = await _codes(
        db, _item(1, **after), _item(2, "delete"), _item(3, "delete", user_name="別の 方")
    )
    assert set(codes) == {1, 2} and codes[1] == codes[2]


async def test_retired_same_name_staff_is_ignored(db) -> None:
    await _seed_master(db)
    db.add(Staff(name="田中 看護師", role="staff", qualification=None, status="retired"))
    await db.commit()
    assert await _codes(db, _item(1)) == {}
    assert await staff_qualifications_payload(db) == {STAFF_NAME: "看護師"}


async def test_same_name_inactive_patient_is_ignored(db) -> None:
    await _seed_master(db)
    db.add(Patient(code="PT-OLD", name="山田 花子", status="suspended"))
    await db.commit()
    assert await _codes(db, _item(1)) == {}


@pytest.mark.parametrize(
    ("start", "end", "blocked"),
    [("10:00", "10:00", True), ("10:00", "9:30", True), ("9:30", "10:00", False), ("", "", False)],
)
async def test_visit_time(db, start: str, end: str, blocked: bool) -> None:
    await _seed_master(db)
    codes = await _codes(db, _item(1, start_time=start, end_time=end))
    assert codes == ({1: "visit_time_invalid"} if blocked else {})


async def test_paired_delete_is_blocked_together(db) -> None:
    seeded = await _seed_master(db)
    seeded["staff"].qualification = None
    await db.commit()
    codes = await _codes(
        db, _item(1), _item(2, "delete"), _item(3, "delete", start_time="13:00"), _item(4, "edit")
    )
    assert set(codes) == {1, 2, 4}
    assert set(codes.values()) == {"staff_qualification_missing"}


def test_every_blocked_code_has_labels() -> None:
    assert BLOCKED_TEXT.keys() <= REASON_LABELS.keys()
    assert BLOCKED_TEXT.keys() <= ms.EXCLUDED_LABELS.keys()


def test_month_send_note_for_only_incomplete_rows() -> None:
    note = ms._nothing_from_detail(f"選択された修正はすべて送信対象外です（{INCOMPLETE_REASON}）")
    assert note.attention is True
    assert "登録に抜け" in note.note


# --- ●未送信 --------------------------------------------------------------------------------


async def test_unsent_without_gap_is_unchanged(client, db) -> None:
    admin = await _make_user(db, "sc-a@example.com")
    seeded = await _seed_master(db)
    monday = _future_monday()
    await _add_visit(db, seeded, monday)
    # 控えに職員・利用者が出ている (別の時刻の予定)。
    await _save(db, monday, [_csv_row(monday, start="15:00", end="15:35")])

    body = await _unsent(client, admin, monday)
    assert body["send_check"] == {"blocked": [], "notices": []}
    assert body["incomplete_count"] == 0
    assert body["sendable_count"] == len(body["items"])
    assert all(it["blocked_code"] is None for it in body["items"])


async def test_unsent_counts_blocked_rows_once(client, db) -> None:
    admin = await _make_user(db, "sc-b@example.com")
    seeded = await _seed_master(db)
    seeded["staff"].qualification = None
    monday = _future_monday()
    await _add_visit(db, seeded, monday)
    await _add_visit(db, seeded, monday + timedelta(days=1))
    # 担当なしの訪問は「担当なし」だけで数える。
    unassigned = await _add_visit(db, seeded, monday + timedelta(days=2))
    unassigned.primary_staff_id = None
    await db.commit()
    await _save(db, monday, [])

    body = await _unsent(client, admin, monday)
    assert (body["incomplete_count"], body["unassigned_count"], body["sendable_count"]) == (2, 1, 0)
    (entry,) = body["send_check"]["blocked"]
    assert entry == {
        "code": "staff_qualification_missing",
        "subject_type": "staff",
        "subject_id": str(seeded["staff"].id),
        "name": STAFF_NAME,
        "count": 2,
        "message": f"{STAFF_NAME}さん：資格が未登録です（2 件）",
    }
    assert body["send_check"]["notices"] == []

    # シートの一覧にも同じ印が付く。
    res = await client.get(
        f"/api/v1/integrations/correction-sheets/{body['sheet_id']}/items", headers=_bearer(admin)
    )
    codes = [it["blocked_code"] for it in res.json()["items"]]
    assert sorted(c or "" for c in codes) == ["", *["staff_qualification_missing"] * 2]


async def test_notices_do_not_stop_sending(client, db) -> None:
    admin = await _make_user(db, "sc-c@example.com")
    seeded = await _seed_master(db)
    seeded["staff"].qualification = "理学療法士"
    seeded["patient"].insurance = "care"
    monday = _future_monday()
    tuesday = monday + timedelta(days=1)
    helpers = [
        Staff(name=f"同行　{n}", role="staff", qualification="看護師", primary_office_id=None)
        for n in ("一郎", "二郎")
    ]
    db.add_all(helpers)
    await db.flush()
    visit = await _add_visit(db, seeded, monday)
    visit.secondary_staff_id = helpers[0].id
    visit.mentor_staff_id = helpers[1].id
    await db.commit()
    # 控えは別の方の予定だけ。火曜の予定は職種が空。イベント・過ぎた日は数えない。
    await _save(
        db,
        monday,
        [
            _csv_row(tuesday, staff="同行　一郎", job="", user="別の　方"),
            _csv_row(tuesday, staff="同行　二郎", job="", user="", business="会議"),
        ],
    )

    body = await _unsent(client, admin, monday)
    notices = _by_code(body["send_check"]["notices"])
    assert body["send_check"]["blocked"] == []
    assert body["incomplete_count"] == 0
    assert body["sendable_count"] == len(body["items"])
    assert set(notices) == {
        "staff_not_seen_in_kaipoke",
        "patient_not_seen_in_kaipoke",
        "staff_qualification_other",
        "patient_care_insurance",
        "companion_over_limit",
        "kaipoke_job_blank",
    }
    assert notices["staff_not_seen_in_kaipoke"]["name"] == STAFF_NAME
    assert notices["patient_not_seen_in_kaipoke"]["subject_id"] == str(seeded["patient"].id)
    assert notices["kaipoke_job_blank"]["name"] == "同行　一郎"
    assert notices["kaipoke_job_blank"]["count"] == 1


@pytest.mark.parametrize("recent", [False, True])
async def test_not_seen_uses_recent_months_only(client, db, recent: bool) -> None:
    admin = await _make_user(db, "sc-d@example.com")
    seeded = await _seed_master(db)
    monday = _future_monday()
    await _add_visit(db, seeded, monday)
    others = [_csv_row(monday, staff="別　人", user="別　方")]
    # 空の控えと古い控えだけなら、見比べる名前が無いので何も言わない。
    await _save(db, monday, [])
    await _save(db, _jst_today() - timedelta(days=200), others)
    if recent:
        await _save(db, _jst_today() - timedelta(days=62), others)
    notices = _by_code((await _unsent(client, admin, monday))["send_check"]["notices"])
    expected = {"staff_not_seen_in_kaipoke", "patient_not_seen_in_kaipoke"} if recent else set()
    assert set(notices) == expected


async def test_without_snapshot_send_check_is_empty(client, db) -> None:
    admin = await _make_user(db, "sc-e@example.com")
    seeded = await _seed_master(db)
    seeded["staff"].qualification = None
    monday = _future_monday()
    await _add_visit(db, seeded, monday)
    body = await _unsent(client, admin, monday)
    assert body["snapshot"] is None
    assert body["send_check"] == {"blocked": [], "notices": []}


# --- 送信 ---------------------------------------------------------------------------------


async def test_apply_excludes_blocked_rows_with_reason(client, db, stub_kaipoke) -> None:  # noqa: F811
    admin = await _make_user(db, "sc-f@example.com")
    seeded = await _seed_master(db)
    newcomer = Staff(name="新人　次郎", role="staff", primary_office_id=seeded["office"].id)
    db.add(newcomer)
    await db.flush()
    monday = _future_monday()
    ok = await _add_visit(db, seeded, monday)
    pair = await _add_visit(db, seeded, monday + timedelta(days=1))
    pair.secondary_staff_id = newcomer.id
    await db.commit()
    await _save(db, monday, [])
    summary = await _unsent(client, admin, monday)
    assert (summary["sendable_count"], summary["incomplete_count"]) == (1, 1)

    stub_kaipoke.responses["apply"] = {"jobId": "job-sc"}
    res = await client.post(
        APPLY_URL,
        json={"sheet_id": summary["sheet_id"], "dry_run": False},
        headers=_bearer(admin),
    )
    assert res.status_code == 202, res.text
    (sent,) = [p for name, p in stub_kaipoke.calls if name == "apply"]
    assert [c["date_to"] for c in sent["correction_data"]] == [str(ok.visit_date.day)]
    items = (
        await db.scalars(
            select(KaipokeJobItem).where(KaipokeJobItem.job_id == UUID(res.json()["jobId"]))
        )
    ).all()
    (excluded,) = [i for i in items if i.status == "excluded"]
    assert excluded.content["reason"] == "staff_qualification_missing"
    assert "資格が未登録" in excluded.content["reason_label"]


async def test_apply_refuses_when_every_row_is_blocked(client, db, stub_kaipoke) -> None:  # noqa: F811
    admin = await _make_user(db, "sc-g@example.com")
    seeded = await _seed_master(db)
    seeded["patient"].insurance = None
    monday = _future_monday()
    await _add_visit(db, seeded, monday)
    await _save(db, monday, [])
    summary = await _unsent(client, admin, monday)
    res = await client.post(
        APPLY_URL,
        json={"sheet_id": summary["sheet_id"], "dry_run": False},
        headers=_bearer(admin),
    )
    assert res.status_code == 422
    assert INCOMPLETE_REASON in res.json()["detail"]
    assert [name for name, _ in stub_kaipoke.calls if name == "apply"] == []
    sheet = await db.scalar(
        select(CorrectionSheet).where(CorrectionSheet.id == UUID(summary["sheet_id"]))
    )
    assert sheet.status == "ready"


# --- 月の状態・月の送信 -----------------------------------------------------------------------


async def test_month_status_and_overview_group_over_weeks(db) -> None:
    seeded = await _seed_master(db)
    seeded["staff"].qualification = None
    monday = _future_monday()
    month = _month_of(monday)
    days = [monday, monday + timedelta(days=1)]
    if _month_of(monday + timedelta(days=13)) == month:
        days.append(monday + timedelta(days=7))
    for d in days:
        await _add_visit(db, seeded, d, time(10, 0))
    await _save(db, monday, [])

    got = await mst.month_status(db, month)
    assert (got["unsent"], got["blocked"]) == (0, len(days))
    (entry,) = got["send_check"]["blocked"]
    assert entry["count"] == len(days)
    assert (await ms.overview(db, month))["send_check"] == got["send_check"]

    # 資格を入れると、送れる件数に戻る。
    seeded["staff"].qualification = "看護師"
    await db.commit()
    mst.clear_cache()
    got = await mst.month_status(db, month)
    assert (got["unsent"], got["blocked"]) == (len(days), 0)
    assert got["send_check"]["blocked"] == []
    assert await db.scalar(select(KaipokeCsvSnapshot.row_count)) == 0
    assert len((await db.scalars(select(Visit))).all()) == len(days)
