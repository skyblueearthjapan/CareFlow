"""取り込みの結果に訪問の番号を返す (今日の同期の N1・段階 1a).

正典: ``docs/plans/kaipoke-daily-sync-design-2026-12-05.md`` §4-3・§10-4。
``apply_inbound_items`` の結果 (``InboundItemResult``) に ``visit_id`` を、日の変更では
``moved_visit_id`` も返す。追加・取消から戻した・予定外から昇格した・日の変更・時刻・
担当・取消のすべてで、dry_run では予定される番号を返す。
"""

from __future__ import annotations

import uuid
from datetime import date, time

import pytest
from sqlalchemy import select

from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import Visit
from app.schemas.integrations import InboundItemResultRead
from tests.test_kaipoke_inbound import _seed_week
from tests.test_kaipoke_inbound_fixes_20261001 import (
    EMPTY,
    TUE,
    _add_spec,
    _checkin,
    _date_change_item,
    _delete_spec,
    _run,
    _seed_unplanned,
    _sheet_items,
    _side,
)


def _edit_spec(seeded, visit: Visit, before: dict, after: dict) -> dict:
    return {
        "patient_id": seeded["patient"].id,
        "visit_id": visit.id,
        "action": "edit",
        "before": before,
        "after": after,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_time_change_returns_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    tue = seeded["tue"]
    items = await _sheet_items(
        db, [_edit_spec(seeded, tue, _side(7, "10:00", "10:35"), _side(7, "14:00", "14:35"))]
    )

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "updated"
    assert r.visit_id == str(tue.id)
    assert r.moved_visit_id == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_staff_change_returns_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    other = Staff(name="佐藤　看護師", role="staff", primary_office_id=seeded["office"].id)
    other.qualification = "看護師"
    db.add(other)
    await db.commit()
    tue = seeded["tue"]
    items = await _sheet_items(
        db,
        [
            _edit_spec(
                seeded,
                tue,
                _side(7, "10:00", "10:35"),
                _side(7, "10:00", "10:35", staff1="佐藤　看護師"),
            )
        ],
    )

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "updated", r.detail
    assert r.visit_id == str(tue.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_cancel_returns_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    wed = seeded["wed"]
    items = await _sheet_items(db, [_delete_spec(seeded, wed, "11:00", "11:35")])

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "cancelled"
    assert r.visit_id == str(wed.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_date_change_returns_visit_and_moved_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    tue = seeded["tue"]
    items = await _sheet_items(db, [_date_change_item(seeded, to_day=10)])

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "updated", r.detail
    assert r.visit_id == str(tue.id)
    # 今の日の変更は同じ行の日付を書き換える (動かした先も同じ番号)。
    assert r.moved_visit_id == str(tue.id)
    if not dry_run:
        await db.flush()
        await db.refresh(tue)
        assert tue.visit_date == date(2026, 7, 10)


@pytest.mark.asyncio
async def test_add_returns_new_visit_id_only_when_written(db) -> None:
    seeded = await _seed_week(db)
    items = await _sheet_items(db, [_add_spec(seeded, "16:00", "16:35")])

    (dry,) = (await _run(db, items, dry_run=True)).results
    assert dry.outcome == "added"
    assert dry.visit_id == ""  # 新しく作る訪問は、まだ番号が無い

    (real,) = (await _run(db, items, dry_run=False)).results
    assert real.outcome == "added"
    await db.flush()
    created = (
        await db.scalars(
            select(Visit).where(
                Visit.patient_id == seeded["patient"].id,
                Visit.visit_date == TUE,
                Visit.start_time == time(16, 0),
            )
        )
    ).one()
    assert real.visit_id == str(created.id)
    assert items[0].visit_id == created.id


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_revive_from_cancel_returns_revived_visit_id(db, dry_run: bool) -> None:
    """同じ枠の delete + add (取消から戻す) は、戻した訪問の番号を両方に返す。"""
    seeded = await _seed_week(db)
    tue = seeded["tue"]
    items = await _sheet_items(
        db,
        [
            _delete_spec(seeded, tue, "10:00", "10:35"),
            _add_spec(seeded, "10:00", "10:40"),
        ],
    )

    summary = await _run(db, items, dry_run=dry_run)

    by_action = {r.action: r for r in summary.results}
    assert by_action["delete"].outcome == "cancelled"
    assert by_action["add"].outcome == "added", by_action["add"].detail
    assert by_action["delete"].visit_id == str(tue.id)
    assert by_action["add"].visit_id == str(tue.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_promote_unplanned_returns_promoted_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    unplanned = await _seed_unplanned(db, seeded, time(11, 55), time(12, 29))
    items = await _sheet_items(
        db,
        [
            {
                "patient_id": seeded["patient"].id,
                "visit_id": unplanned.id,
                "action": "delete",
                "before": _side(7, "11:55", "12:29"),
                "after": EMPTY,
            },
            _add_spec(seeded, "12:10", "12:40"),
        ],
    )

    summary = await _run(db, items, dry_run=dry_run)

    by_action = {r.action: r for r in summary.results}
    assert by_action["add"].outcome == "updated", by_action["add"].detail
    assert by_action["add"].visit_id == str(unplanned.id)
    assert by_action["delete"].visit_id == str(unplanned.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_edit_path_promote_unplanned_returns_visit_id(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    unplanned = await _seed_unplanned(db, seeded, time(11, 55), time(12, 29))
    items = await _sheet_items(
        db,
        [_edit_spec(seeded, unplanned, _side(7, "11:55", "12:29"), _side(7, "12:00", "12:30"))],
    )

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "updated", r.detail
    assert r.visit_id == str(unplanned.id)


@pytest.mark.asyncio
async def test_checked_in_delete_keeps_and_returns_visit_id(db) -> None:
    """打刻済みで取り消さない (failed) ときも、どの訪問かを返す。"""
    seeded = await _seed_week(db)
    tue = seeded["tue"]
    await _checkin(db, tue, seeded["staff"].id)
    items = await _sheet_items(db, [_delete_spec(seeded, tue, "10:00", "10:35")])

    (r,) = (await _run(db, items, dry_run=True)).results

    assert (r.outcome, r.reason) == ("failed", "checked_in")
    assert r.visit_id == str(tue.id)


@pytest.mark.asyncio
async def test_unresolved_patient_has_empty_visit_id(db) -> None:
    seeded = await _seed_week(db)
    spec = _add_spec(seeded, "16:00", "16:35")
    spec["patient_id"] = None
    items = await _sheet_items(db, [spec])

    (r,) = (await _run(db, items, dry_run=True)).results

    assert r.outcome == "failed"
    assert (r.visit_id, r.moved_visit_id) == ("", "")


@pytest.mark.asyncio
async def test_result_dict_round_trips_to_read_schema(db) -> None:
    """``as_dict`` に載り、API の読み取りの形 (extra=forbid) でも受け付ける。"""
    seeded = await _seed_week(db)
    items = await _sheet_items(db, [_date_change_item(seeded, to_day=10)])

    summary = await _run(db, items, dry_run=True)

    (row,) = summary.as_dict()["results"]
    assert row["visit_id"] == str(seeded["tue"].id)
    read = InboundItemResultRead(**row)
    assert read.moved_visit_id == str(seeded["tue"].id)
    assert read.model_dump(by_alias=True)["visitId"] == str(seeded["tue"].id)


async def _group_with_partner(db, seeded, visit: Visit) -> Visit:
    """``visit`` に同じ visit_group の相方 (同じ建物の別の患者様・同じ時刻) を付ける。"""
    other = Patient(
        code="PT-INB-PARTNER",
        name="相方　花子",
        status="active",
        insurance="medical",
        primary_office_id=seeded["office"].id,
    )
    db.add(other)
    await db.flush()
    group_id = uuid.uuid4()
    visit.visit_group_id = group_id
    partner = Visit(
        patient_id=other.id,
        visit_date=visit.visit_date,
        start_time=visit.start_time,
        end_time=visit.end_time,
        type="regular",
        status="planned",
        source="auto",
        required_staff_count=1,
        primary_staff_id=seeded["staff"].id,
        visit_group_id=group_id,
    )
    db.add(partner)
    await db.commit()
    await db.refresh(partner)
    return partner


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_cancel_returns_partner_visit_ids(db, dry_run: bool) -> None:
    """2 名訪問の取消は相方も取り消すので、相方の番号も返す (相方の基準も進めるため)。"""
    seeded = await _seed_week(db)
    wed = seeded["wed"]
    partner = await _group_with_partner(db, seeded, wed)
    items = await _sheet_items(db, [_delete_spec(seeded, wed, "11:00", "11:35")])

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "cancelled"
    assert r.visit_id == str(wed.id)
    assert r.partner_visit_ids == [str(partner.id)]
    if not dry_run:
        await db.flush()
        await db.refresh(partner)
        assert partner.status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_time_change_returns_partner_visit_ids(db, dry_run: bool) -> None:
    seeded = await _seed_week(db)
    tue = seeded["tue"]
    partner = await _group_with_partner(db, seeded, tue)
    items = await _sheet_items(
        db, [_edit_spec(seeded, tue, _side(7, "10:00", "10:35"), _side(7, "14:00", "14:35"))]
    )

    (r,) = (await _run(db, items, dry_run=dry_run)).results

    assert r.outcome == "updated", r.detail
    assert r.visit_id == str(tue.id)
    assert r.partner_visit_ids == [str(partner.id)]
    if not dry_run:
        await db.flush()
        await db.refresh(partner)
        assert partner.start_time == time(14, 0)


@pytest.mark.asyncio
async def test_single_visit_has_no_partner_visit_ids(db) -> None:
    seeded = await _seed_week(db)
    items = await _sheet_items(db, [_delete_spec(seeded, seeded["wed"], "11:00", "11:35")])

    (r,) = (await _run(db, items, dry_run=True)).results

    assert r.partner_visit_ids == []


@pytest.mark.asyncio
async def test_partner_visit_ids_round_trip_to_read_schema(db) -> None:
    seeded = await _seed_week(db)
    wed = seeded["wed"]
    partner = await _group_with_partner(db, seeded, wed)
    items = await _sheet_items(db, [_delete_spec(seeded, wed, "11:00", "11:35")])

    (row,) = (await _run(db, items, dry_run=True)).as_dict()["results"]

    read = InboundItemResultRead(**row)
    assert read.model_dump(by_alias=True)["partnerVisitIds"] == [str(partner.id)]
