"""今日の同期の一覧 (段階 1c・見るだけ): 範囲・予定の 2 つの一覧・実績の一覧・読む API.

正典: docs/plans/kaipoke-daily-sync-design-2026-12-05.md §3-2・§4・§5・§6-1・§10-4。
カイポケはモック (ネットに出ない)。今は JST 2026-12-07 (月) 8:30 (UTC では 12/6 23:30)。
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.models.kaipoke_job import KaipokeJob
from app.models.kaipoke_sync import (
    KaipokeActualSent,
    KaipokeDailySyncItem,
    KaipokeDailySyncRun,
    KaipokeSyncBaseRow,
    KaipokeSyncSetting,
)
from app.models.office import Office
from app.models.office_feature_flag import OfficeFeatureFlag
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.user import User
from app.models.visit import Visit
from app.models.visit_checkin import VisitCheckin
from app.services import kaipoke_client
from app.services.kaipoke import sources
from app.services.kaipoke.csv_builder import (
    HEADER,
    BuildOptions,
    resolve_month_rows,
    row_to_cells,
)
from app.services.kaipoke.daily_sync import lists, read
from app.services.kaipoke.daily_sync.fingerprint import (
    plan_facts_from_csv_row,
    plan_fingerprint_from_csv_row,
)

JST = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 12, 7, 8, 30, tzinfo=JST)
TODAY = date(2026, 12, 7)
DEC = date(2026, 12, 1)
KP_OFFICE = "稲毛ステーション"
NURSE = "佐藤 花子"


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sources, "RETRY_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(read, "utcnow", lambda: NOW.astimezone(UTC))
    yield
    kaipoke_client.set_test_client(None)


# --- 範囲 (DB を見ない) ---------------------------------------------------------------


def test_resolve_range_import() -> None:
    assert lists.resolve_range("plan_import", "today", None, TODAY) == (TODAY, TODAY)
    assert lists.resolve_range("plan_import", "tomorrow", None, TODAY) == (
        date(2026, 12, 8),
        date(2026, 12, 8),
    )
    # 今週 = 今日を含む週の月曜〜日曜 (PO 決定)。
    assert lists.resolve_range("plan_import", "this_week", None, date(2026, 12, 9)) == (
        date(2026, 12, 7),
        date(2026, 12, 13),
    )
    with pytest.raises(ValueError):
        lists.resolve_range("plan_import", "month", None, TODAY)


def test_resolve_range_send_and_actual() -> None:
    assert lists.resolve_range("plan_send", "day", None, TODAY) == (TODAY, TODAY)
    assert lists.resolve_range("plan_send", "week", date(2026, 12, 31), TODAY) == (
        date(2026, 12, 28),
        date(2027, 1, 3),
    )
    assert lists.resolve_range("plan_send", "month", date(2027, 1, 15), TODAY) == (
        date(2027, 1, 1),
        date(2027, 1, 31),
    )
    # 実績の既定は前の日。
    assert lists.resolve_range("actual_send", "day", None, TODAY) == (
        date(2026, 12, 6),
        date(2026, 12, 6),
    )
    with pytest.raises(ValueError):
        lists.resolve_range("actual_send", "today", None, TODAY)
    # 月をまたぐ週は 2 か月を読む。
    assert lists.months_between(date(2026, 11, 30), date(2026, 11, 29)) == []
    assert lists.months_between(date(2026, 12, 28), date(2027, 1, 3)) == [
        date(2026, 12, 1),
        date(2027, 1, 1),
    ]


def test_clip_actual_range() -> None:
    clip = lists.clip_actual_range
    assert clip(
        date(2026, 11, 23), date(2026, 11, 29), actual_start=date(2026, 11, 25), today=TODAY
    ) == (date(2026, 11, 25), date(2026, 11, 29))
    # 前の日まで。
    assert clip(date(2026, 12, 1), date(2026, 12, 31), actual_start=DEC, today=TODAY) == (
        DEC,
        date(2026, 12, 6),
    )
    assert clip(DEC, date(2026, 12, 31), actual_start=None, today=TODAY) is None
    assert (
        clip(date(2026, 11, 1), date(2026, 11, 20), actual_start=date(2026, 11, 25), today=TODAY)
        is None
    )


# --- 種 -------------------------------------------------------------------------------


async def _office(db, *flags: str) -> Office:
    office = Office(name="稲毛", kaipoke_name=KP_OFFICE)
    db.add(office)
    await db.flush()
    for key in flags:
        db.add(OfficeFeatureFlag(office_id=office.id, feature_key=key, enabled_at=NOW))
    await db.commit()
    return office


async def _nurse(db, name: str = NURSE) -> Staff:
    staff = Staff(name=name, qualification="看護師")
    db.add(staff)
    await db.commit()
    return staff


async def _patient(db, office: Office, name: str) -> Patient:
    patient = Patient(code=f"P{uuid.uuid4().hex[:6]}", name=name, primary_office_id=office.id)
    db.add(patient)
    await db.commit()
    return patient


async def _visit(
    db, patient: Patient, staff: Staff, day: date, start: str, *, minutes: int = 60, **extra: Any
) -> Visit:
    h, m = (int(x) for x in start.split(":"))
    begin = datetime.combine(day, time(h, m))
    visit = Visit(
        patient_id=patient.id,
        primary_staff_id=staff.id,
        visit_date=day,
        start_time=begin.time(),
        end_time=(begin + timedelta(minutes=minutes)).time(),
        type="regular",
        status=extra.pop("status", "planned"),
        **extra,
    )
    db.add(visit)
    await db.commit()
    return visit


async def _checkin(db, visit: Visit, staff: Staff, kind: str, at: str) -> None:
    h, m = (int(x) for x in at.split(":"))
    db.add(
        VisitCheckin(
            visit_id=visit.id,
            patient_id=visit.patient_id,
            staff_id=staff.id,
            kind=kind,
            scanned_at=datetime.combine(visit.visit_date, time(h, m), tzinfo=JST).astimezone(UTC),
            match_status="match",
            checkin_source="qr",
            threshold_snapshot={"v": 1},
        )
    )
    await db.commit()


async def _local_rows(db, office: Office, first: date = DEC) -> dict[uuid.UUID, dict[str, str]]:
    rows = await resolve_month_rows(
        db,
        BuildOptions(
            year=first.year, month=first.month, office_id=office.id, include_unassigned=True
        ),
    )
    return {r.visit_id: dict(zip(HEADER, row_to_cells(r), strict=True)) for r in rows}


def _with(row: dict[str, str], **changes: str) -> dict[str, str]:
    out = dict(row)
    for key, value in changes.items():
        out[{"start": "開始時間", "end": "終了時間", "day": "日付"}[key]] = value
    return out


async def _base(
    db, office: Office, visit_id: uuid.UUID | None, row: dict[str, str]
) -> KaipokeSyncBaseRow:
    """月の始まりで、らく助とカイポケが同じ姿 (``row``) だったとして基準を置く。"""
    facts = plan_facts_from_csv_row(row, DEC)
    fp = plan_fingerprint_from_csv_row(row, DEC)
    base = KaipokeSyncBaseRow(
        office_id=office.id,
        month_start=DEC,
        visit_date=facts.visit_date,
        visit_id=visit_id,
        local_fingerprint=fp,
        local_values=facts.as_dict(),
        kaipoke_row=dict(row),
        kaipoke_fingerprint=fp,
        synced_at=NOW,
        synced_by="month_start",
    )
    db.add(base)
    await db.commit()
    return base


async def _start_month(db, office: Office, first: date = DEC) -> None:
    db.add(
        KaipokeSyncSetting(
            office_id=office.id, kind="plan_month", effective_date=first, started_at=NOW
        )
    )
    await db.commit()


async def _move(db, visit: Visit, start: str, minutes: int = 60) -> None:
    h, m = (int(x) for x in start.split(":"))
    begin = datetime.combine(visit.visit_date, time(h, m))
    visit.start_time = begin.time()
    visit.end_time = (begin + timedelta(minutes=minutes)).time()
    await db.commit()


async def _plan_scenario(db) -> tuple[Office, dict[str, Any], list[dict[str, str]]]:
    """予定の場面 (今週 12/7〜12/13)。返り値はカイポケの今の CSV の行。"""
    office = await _office(db, "kaipoke_daily_sync")
    await _start_month(db, office)
    nurse = await _nurse(db)
    p = {n: await _patient(db, office, f"利用者{n}") for n in "一二三四五六七八九十" + "壱弐参"}
    v: dict[str, Any] = {
        "same": await _visit(db, p["一"], nurse, date(2026, 12, 8), "10:00"),
        "kp_changed": await _visit(db, p["二"], nurse, date(2026, 12, 9), "10:00"),
        "local_changed": await _visit(db, p["三"], nurse, date(2026, 12, 10), "10:00"),
        "both": await _visit(db, p["四"], nurse, date(2026, 12, 10), "13:00"),
        "gone": await _visit(db, p["五"], nurse, date(2026, 12, 11), "10:00"),
        "started": await _visit(db, p["六"], nurse, TODAY, "08:00"),
        "checked_in": await _visit(db, p["七"], nurse, date(2026, 12, 8), "09:00"),
        "pinned": await _visit(db, p["壱"], nurse, date(2026, 12, 12), "13:00", week_pinned=True),
        "today_later": await _visit(db, p["弐"], nurse, TODAY, "15:00"),
        "outside": await _visit(db, p["参"], nurse, date(2026, 12, 20), "10:00"),
        "relinked": await _visit(db, p["十"], nurse, date(2026, 12, 12), "10:00"),
    }
    local = await _local_rows(db, office)
    for key, visit in v.items():
        # 作り直された訪問 (relinked) は、基準の番号が消えた訪問のまま。
        await _base(db, office, uuid.uuid4() if key == "relinked" else visit.id, local[visit.id])
    kp_rows = [local[x.id] for x in v.values()]

    # カイポケで変えた。
    for key, start, end in (
        ("kp_changed", "11:00", "12:00"),
        ("both", "13:30", "14:30"),
        ("started", "08:15", "09:15"),
        ("checked_in", "09:30", "10:30"),
        ("pinned", "14:00", "15:00"),
        ("outside", "11:00", "12:00"),
    ):
        idx = kp_rows.index(local[v[key].id])
        kp_rows[idx] = _with(local[v[key].id], start=start, end=end)
    # カイポケで足した (らく助には無い)。
    added = _with(local[v["kp_changed"].id], start="15:00", end="16:00")
    added["利用者"] = p["八"].name
    kp_rows.append(added)

    # らく助で変えた・足した・消した。
    await _move(db, v["local_changed"], "14:00")
    await _move(db, v["both"], "15:00")
    await _move(db, v["today_later"], "16:00")
    v["local_added"] = await _visit(db, p["九"], nurse, date(2026, 12, 11), "16:00")
    await db.delete(v["gone"])
    await db.commit()
    await _checkin(db, v["checked_in"], nurse, "arrival", "09:00")
    # 他の拠点の行は見ない。
    other = dict(kp_rows[0])
    other["事業所名"] = "別の拠点"
    other["利用者"] = "別の方"
    kp_rows.append(other)
    return office, v, kp_rows


def _by_visit(items: list[lists.ItemDraft]) -> dict[uuid.UUID | None, lists.ItemDraft]:
    return {i.visit_id: i for i in items}


# --- 予定の一覧 -----------------------------------------------------------------------


async def test_plan_import_list(db) -> None:
    office, v, kp_rows = await _plan_scenario(db)
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    items = _by_visit(built.items)
    got = {
        key: (items[v[key].id].list_kind, items[v[key].id].direction, items[v[key].id].checked)
        for key in ("kp_changed", "both", "started", "checked_in", "pinned")
    }
    assert got == {
        "kp_changed": ("plan_in", "in", True),
        "both": ("conflict", "in", True),
        "started": ("untouchable", None, False),
        "checked_in": ("untouchable", None, False),
        "pinned": ("review", None, False),
    }
    assert items[v["started"].id].reason == "started"
    assert items[v["checked_in"].id].reason == "checked_in"
    assert items[v["pinned"].id].reason == "pinned_week"
    # 基準の訪問が消えて結び直せない → 向き不明 (印なし・向きなし)。B の削除にはしない。
    gone = items[v["gone"].id]
    assert (gone.list_kind, gone.direction, gone.checked, gone.reason) == (
        "unknown",
        None,
        False,
        "visit_missing",
    )
    # カイポケで足した行 (訪問はまだ無い)。
    added = items[None]
    assert (added.list_kind, added.direction, added.checked) == ("plan_in", "in", True)
    assert added.after_values is not None and added.after_values["kaipoke"]["開始時間"] == "15:00"
    # そろっている・作り直されて結び直せた・範囲の外・らく助だけの変更は出ない。
    for key in ("same", "relinked", "outside", "local_changed", "local_added", "today_later"):
        assert v[key].id not in items, key
    assert len(built.items) == 7


async def test_plan_send_list(db) -> None:
    office, v, kp_rows = await _plan_scenario(db)
    built = await lists.build_plan_list(
        db,
        kind="plan_send",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    items = _by_visit(built.items)
    assert set(items) == {v["local_changed"].id, v["local_added"].id, v["today_later"].id}
    for key in ("local_changed", "local_added"):
        assert (
            items[v[key].id].list_kind,
            items[v[key].id].direction,
            items[v[key].id].checked,
        ) == (
            "plan_out",
            "out",
            True,
        )
    # 今日の予定は送れない (灰色・印なし)。
    today_item = items[v["today_later"].id]
    assert (today_item.checked, today_item.reason) == (False, "not_sendable")
    # 取り込みが残っている件数 (カイポケで変えた 2・両方 1・向き不明 1)。
    assert built.notes["pending_import_count"] == 4


async def test_unchecked_yesterday_reappears_checked(db) -> None:
    office, v, kp_rows = await _plan_scenario(db)
    yesterday = KaipokeDailySyncRun(
        office_id=office.id,
        kind="plan_import",
        sync_date=date(2026, 12, 6),
        status="done",
        run_at=NOW - timedelta(days=1),
    )
    db.add(yesterday)
    await db.flush()
    for visit_id, checked in ((v["kp_changed"].id, False), (v["both"].id, True)):
        db.add(
            KaipokeDailySyncItem(
                run_id=yesterday.id,
                office_id=office.id,
                kind="plan_import",
                list_kind="plan_in",
                target_type="visit",
                visit_id=visit_id,
                direction="in",
                checked=checked,
            )
        )
    # 向き不明は昨日見送っても印を付けない。
    db.add(
        KaipokeDailySyncItem(
            run_id=yesterday.id,
            office_id=office.id,
            kind="plan_import",
            list_kind="unknown",
            target_type="visit",
            visit_id=v["gone"].id,
            direction=None,
            checked=False,
        )
    )
    run = KaipokeDailySyncRun(
        office_id=office.id,
        kind="plan_import",
        sync_date=TODAY,
        status="reading",
        stage_results={"range": {"start": TODAY.isoformat(), "end": "2026-12-13"}},
    )
    db.add(run)
    await db.commit()
    await read.build_and_store(db, run, {DEC: kp_rows}, now=NOW)

    stored = {
        i.visit_id: i
        for i in (
            await db.scalars(
                select(KaipokeDailySyncItem).where(KaipokeDailySyncItem.run_id == run.id)
            )
        ).all()
    }
    assert run.status == "ready"
    assert run.list_counts is not None and run.list_counts["total"] == 7
    assert (stored[v["kp_changed"].id].skipped_yesterday, stored[v["kp_changed"].id].checked) == (
        True,
        True,
    )
    assert stored[v["both"].id].skipped_yesterday is False
    assert (stored[v["gone"].id].skipped_yesterday, stored[v["gone"].id].checked) == (False, False)


# --- 実績の一覧 -----------------------------------------------------------------------


def _actual_row(
    patient: str,
    day: int,
    start: str,
    end: str,
    *,
    staff: tuple[str, ...] = (NURSE,),
    business: str = "医療保険",
    office: str = KP_OFFICE,
) -> dict[str, str]:
    names = [*staff, "", ""][:3]
    return {
        "職員名１": names[0],
        "職員名２": names[1],
        "職員名３": names[2],
        "事業所名": office,
        "日付": str(day),
        "利用者": patient,
        "業務種別": business,
        "サービス内容": "精神基本療養費Ⅰ・正看",
        "開始時間": start,
        "終了時間": end,
        "提供時間（分）": "60",
    }


async def _actual_scenario(db) -> tuple[Office, dict[str, Visit], list[dict[str, str]]]:
    office = await _office(db, "kaipoke_daily_sync")
    db.add(
        KaipokeSyncSetting(
            office_id=office.id,
            kind="actual_start",
            effective_date=date(2026, 11, 25),
            started_at=NOW,
        )
    )
    await db.commit()
    nurse = await _nurse(db)
    second = await _nurse(db, "鈴木 一郎")
    names = ("青木", "石田", "木下", "斉藤", "武藤", "藤原", "小西")
    p = {n: await _patient(db, office, n) for n in names}

    async def done(key: str, day: int, arr: str, dep: str | None, **extra: Any) -> Visit:
        visit = await _visit(
            db, p[key], nurse, date(2026, 12, day), arr, status="completed", **extra
        )
        await _checkin(db, visit, nurse, "arrival", arr)
        if dep is not None:
            await _checkin(db, visit, nurse, "departure", dep)
        return visit

    v = {
        "apply": await done("青木", 2, "10:00", "10:50"),
        "match": await done("石田", 3, "10:00", "10:45"),
        "exit_wait": await done("木下", 5, "11:00", None),
        "two_person": await done(
            "斉藤", 2, "13:00", "13:50", required_staff_count=2, secondary_staff_id=second.id
        ),
        "care": await done("武藤", 4, "09:00", "09:50"),
        "missing": await done("藤原", 4, "14:00", "14:50"),
        "edited": await done("小西", 6, "10:00", "10:50"),
    }
    db.add(
        KaipokeActualSent(
            office_id=office.id,
            visit_id=v["edited"].id,
            visit_date=date(2026, 12, 6),
            sent_values={"new_start": "10:00", "new_end": "10:50"},
            result="done",
            sent_at=NOW - timedelta(hours=20),
        )
    )
    await db.commit()
    kp_rows = [
        _actual_row("青木", 2, "10:00", "11:00"),
        _actual_row("石田", 3, "10:00", "10:45"),
        _actual_row("木下", 5, "11:00", "11:40"),
        _actual_row("斉藤", 2, "13:00", "14:00", staff=(NURSE, "鈴木 一郎")),
        _actual_row("武藤", 4, "09:00", "10:00", business="介護保険"),
        # 事務所が手直しした (送った 10:50 → 11:30)。
        _actual_row("小西", 6, "10:00", "11:30"),
        # 他の拠点の行は見ない。
        _actual_row("藤原", 4, "14:00", "15:00", office="別の拠点"),
    ]
    return office, v, kp_rows


async def test_actual_list(db) -> None:
    office, v, kp_rows = await _actual_scenario(db)
    built = await lists.build_actual_list(
        db, office=office, rows_by_month={DEC: kp_rows}, start=DEC, end=date(2026, 12, 6), now=NOW
    )
    items = _by_visit(built.items)
    got = {
        key: (items[visit.id].list_kind, items[visit.id].checked, items[visit.id].reason)
        for key, visit in v.items()
        if visit.id in items
    }
    assert got == {
        "apply": ("actual_out", True, None),
        "exit_wait": ("exit_wait", False, "exit_wait"),
        "two_person": ("review", False, "two_person"),
        "care": ("review", False, "care_insurance"),
        "missing": ("review", False, "missing_in_kaipoke"),
        "edited": ("actual_out", True, "kaipoke_edited"),
    }
    apply_item = items[v["apply"].id]
    assert apply_item.after_values is not None
    assert (apply_item.after_values["new_start"], apply_item.after_values["new_end"]) == (
        "10:00",
        "10:50",
    )
    assert apply_item.direction == "out"
    edited = items[v["edited"].id]
    assert edited.overwritten_values is not None and edited.overwritten_values["end"] == "11:30"


def test_is_psychiatric_30() -> None:
    psy = lists.is_psychiatric_30
    # サービス内容に「30分」は入らない。精神の行で、時間がちょうど 30 分かで見る。
    assert psy("精神基本療養費Ⅰ・正看", ("10:00", "10:30"))
    assert psy("精神基本療養費Ⅰ・准看", ("10:00", "11:00"), ("10:00", "10:30"))
    # 30 分の境をまたぐ (カイポケの今が 30 分 → 送る値は 40 分)。
    assert psy("精神基本療養費Ⅰ・正看", ("9:00", "9:30"), ("09:00", "09:40"))
    assert not psy("精神基本療養費Ⅰ・正看", ("10:00", "11:00"), ("10:00", "10:50"))
    assert not psy("基本療養費Ⅰ・正看", ("10:00", "10:30"))
    assert not psy("", ("10:00", "10:30"))
    assert not psy("精神基本療養費Ⅰ・正看", (None, "10:30"))
    # 夜中の 0 時をまたぐ (PlaywrightTest1 と同じく +24 時間で数える)。
    assert psy("精神基本療養費Ⅰ・正看", ("23:45", "00:15"))
    assert not psy("精神基本療養費Ⅰ・正看", ("23:45", "00:45"))


async def test_actual_psychiatric_30_goes_to_review(db) -> None:
    office, v, kp_rows = await _actual_scenario(db)
    # 青木様のカイポケの行を 30 分にする (送る値は 50 分 = 30 分の境をまたぐ)。
    kp_rows[0] = _actual_row("青木", 2, "10:00", "10:30")
    built = await lists.build_actual_list(
        db, office=office, rows_by_month={DEC: kp_rows}, start=DEC, end=date(2026, 12, 6), now=NOW
    )
    item = _by_visit(built.items)[v["apply"].id]
    assert (item.list_kind, item.checked, item.reason) == ("review", False, "psychiatric_30")


async def test_actual_exit_wait_ends_after_seven_days(db) -> None:
    office, v, kp_rows = await _actual_scenario(db)
    later = NOW + timedelta(days=7)  # 12/14: 12/5 の退出なしは 7 日を過ぎた
    built = await lists.build_actual_list(
        db, office=office, rows_by_month={DEC: kp_rows}, start=DEC, end=date(2026, 12, 6), now=later
    )
    item = _by_visit(built.items)[v["exit_wait"].id]
    assert (item.list_kind, item.checked) == ("actual_out", True)
    assert item.after_values is not None and item.after_values["new_end"] == "11:35"
    # 送り済みで 7 日より前の行は見直さない。
    assert v["edited"].id not in _by_visit(built.items)


# --- 読む API -------------------------------------------------------------------------


class FakeKaipoke:
    """RPA のモック (export だけ)。``fail`` なら失敗を返す。"""

    def __init__(
        self, csv_by_division: dict[str, str] | None = None, *, fail: bool = False
    ) -> None:
        self.csv_by_division = csv_by_division or {}
        self.fail = fail
        self.exports: list[dict[str, Any]] = []

    async def status(self) -> dict[str, Any]:
        return {"current_task": {"running": False}}

    async def export(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict:
        self.exports.append(dict(payload))
        if self.fail:
            return {"result": {"success": False, "error": "ログインできませんでした"}}
        division = payload["division"]
        return {
            "result": {
                "success": True,
                "csv_content": self.csv_by_division[division],
                "division": division,
            }
        }


def _csv_text(rows: list[dict[str, str]]) -> str:
    fields: list[str] = []
    for row in rows:
        fields.extend(k for k in row if k not in fields)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


async def _admin(db) -> dict[str, str]:
    user = User(
        email=f"admin-{uuid.uuid4().hex[:6]}@example.com",
        password_hash=hash_password("x"),
        role="admin",
    )
    db.add(user)
    await db.commit()
    token = create_access_token(subject=user.id, role=user.role, staff_id=user.staff_id)
    return {"Authorization": f"Bearer {token}"}


URL = "/api/v1/integrations/daily-sync"


async def test_read_needs_flag(client, db) -> None:
    office = await _office(db)
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "today"},
        headers=headers,
    )
    assert res.status_code == 404


async def test_read_rejects_bad_range_and_staff(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "month"},
        headers=headers,
    )
    assert res.status_code == 422
    staff_user = User(email="staff@example.com", password_hash=hash_password("x"), role="staff")
    db.add(staff_user)
    await db.commit()
    token = create_access_token(subject=staff_user.id, role="staff", staff_id=None)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "today"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 403


async def test_read_conflicts_with_running_job(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    headers = await _admin(db)
    db.add(
        KaipokeJob(
            job_type="push",
            status="running",
            week_start=date(2026, 12, 7),
            params={"op": "monthly-actual-apply"},
            started_at=datetime.now(UTC),
        )
    )
    await db.commit()
    res = await client.post(
        f"{URL}/plan_send/read",
        json={"office_id": str(office.id), "range": "week"},
        headers=headers,
    )
    assert res.status_code == 409


@pytest.mark.parametrize(
    ("kind", "body", "expected"),
    [
        ("plan_import", {"range": "this_week"}, 7),
        ("plan_send", {"range": "week"}, 3),
    ],
)
async def test_read_plan_flow(client, db, kind, body, expected) -> None:
    office, v, kp_rows = await _plan_scenario(db)
    fake = FakeKaipoke({"plan": "﻿" + _csv_text(kp_rows)})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/{kind}/read", json={"office_id": str(office.id), **body}, headers=headers
    )
    assert res.status_code == 202, res.text
    started = res.json()
    assert started["range"]["start"] == TODAY.isoformat()
    assert started["range"]["end"] == "2026-12-13"

    res = await client.get(f"{URL}/{kind}/read/{started['job_id']}", headers=headers)
    assert res.status_code == 200
    view = res.json()
    assert view["job"]["status"] == "completed"
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert view["run"]["counts"]["total"] == expected
    assert view["run"]["can_run"] is False  # 書く旗は既定 OFF
    assert len(view["items"]) == expected
    assert fake.exports == [{"month": "2026-12", "division": "plan", "async": False}]
    if kind == "plan_send":
        assert view["run"]["notes"]["pending_import_count"] == 4
        grey = next(i for i in view["items"] if i["visit_id"] == str(v["today_later"].id))
        assert grey["reason_label"].startswith("今日と過去の日")
    # 違う種類の口では引けない。
    other = "plan_send" if kind == "plan_import" else "plan_import"
    assert (
        await client.get(f"{URL}/{other}/read/{started['job_id']}", headers=headers)
    ).status_code == 404


async def test_read_skips_month_not_started(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    fake = FakeKaipoke({"plan": ""})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_send/read",
        json={"office_id": str(office.id), "range": "month", "date": "2027-01-10"},
        headers=headers,
    )
    assert res.status_code == 202
    view = (
        await client.get(f"{URL}/plan_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert view["run"]["notes"]["not_started_months"] == ["2027-01"]
    assert view["items"] == []
    assert fake.exports == []  # 始めていない月は読まない


async def test_read_failure_makes_no_list(client, db) -> None:
    office, _v, _rows = await _plan_scenario(db)
    kaipoke_client.set_test_client(FakeKaipoke(fail=True))  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "today"},
        headers=headers,
    )
    view = (
        await client.get(f"{URL}/plan_import/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "failed"
    assert "カイポケを読めませんでした" in view["run"]["stop_reason"]
    assert view["items"] == []
    # ジョブも失敗で決着する (理由は error と failed[] に)。
    assert view["job"]["status"] == "failed"
    assert "カイポケを読めませんでした" in view["job"]["error"]


async def test_read_actual_flow(client, db) -> None:
    office, v, kp_rows = await _actual_scenario(db)
    fake = FakeKaipoke({"actual": _csv_text(kp_rows)})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/actual_send/read",
        json={"office_id": str(office.id), "range": "month", "date": "2026-12-01"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    assert res.json()["range"]["end"] == "2026-12-06"  # 前の日まで
    view = (
        await client.get(f"{URL}/actual_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    kinds = sorted(i["list_kind"] for i in view["items"])
    assert kinds == ["actual_out", "actual_out", "exit_wait", "review", "review", "review"]
    # 送り済みの見直しで、範囲の前の 7 日 (11/30・月をまたぐ) も読む。
    assert view["run"]["range"]["lookback_start"] == "2026-11-30"
    assert fake.exports == [
        {"month": "2026-11", "division": "actual", "async": False},
        {"month": "2026-12", "division": "actual", "async": False},
    ]


async def test_read_actual_not_started(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    fake = FakeKaipoke({"actual": ""})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/actual_send/read",
        json={"office_id": str(office.id), "range": "week"},
        headers=headers,
    )
    view = (
        await client.get(f"{URL}/actual_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert view["run"]["notes"]["actual_not_started"] is True
    assert view["items"] == []
    assert fake.exports == []


# --- レビューの指摘 (678ca7ed の後) ---------------------------------------------------

JAN = date(2027, 1, 1)


async def test_office_name_is_normalized_like_csv(db) -> None:
    """拠点のカイポケの名前も CSV の事業所名と同じくそろえる (全角の空白・かっこ)。"""
    office, v, kp_rows = await _plan_scenario(db)
    office.kaipoke_name = "稲毛　ステーション（本店）"
    await db.commit()
    for row in kp_rows:
        if row["事業所名"] == KP_OFFICE:
            row["事業所名"] = "稲毛 ステーション(本店)"
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    assert len(built.items) == 7
    assert _by_visit(built.items)[v["kp_changed"].id].list_kind == "plan_in"


async def test_office_name_mismatch_stops_plan_list(db) -> None:
    office, _v, kp_rows = await _plan_scenario(db)
    for row in kp_rows:
        if row["事業所名"] == KP_OFFICE:
            row["事業所名"] = "稲毛ステーション本店"
    with pytest.raises(lists.OfficeNameMismatchError) as caught:
        await lists.build_plan_list(
            db,
            kind="plan_import",
            office=office,
            rows_by_month={DEC: kp_rows},
            start=TODAY,
            end=date(2026, 12, 13),
            now=NOW,
        )
    assert caught.value.expected == KP_OFFICE
    assert "稲毛ステーション本店" in caught.value.found


async def test_office_name_mismatch_stops_actual_list(db) -> None:
    office, _v, kp_rows = await _actual_scenario(db)
    for row in kp_rows:
        row["事業所名"] = "別の名前"
    with pytest.raises(lists.OfficeNameMismatchError):
        await lists.build_actual_list(
            db,
            office=office,
            rows_by_month={DEC: kp_rows},
            start=DEC,
            end=date(2026, 12, 6),
            now=NOW,
        )


async def test_read_office_name_mismatch_fails_run(client, db) -> None:
    office, _v, kp_rows = await _plan_scenario(db)
    for row in kp_rows:
        row["事業所名"] = "違う事業所"
    kaipoke_client.set_test_client(FakeKaipoke({"plan": _csv_text(kp_rows)}))  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "this_week"},
        headers=headers,
    )
    view = (
        await client.get(f"{URL}/plan_import/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "failed"
    assert view["run"]["stop_reason"] == "office_name_mismatch"
    assert view["run"]["stop_reason_label"].startswith("カイポケの事業所名が合いません")
    assert view["run"]["notes"]["office_names_in_csv"] == ["違う事業所"]
    assert view["items"] == []
    assert view["job"]["status"] == "failed"


async def _xy_scenario(db) -> tuple[Office, dict[str, Visit], list[dict[str, str]]]:
    """12/10 の利用者 X: 基準の訪問 X (10:00) と、基準の無い訪問。"""
    office = await _office(db, "kaipoke_daily_sync")
    await _start_month(db, office)
    nurse = await _nurse(db)
    px = await _patient(db, office, "利用者X")
    day = date(2026, 12, 10)
    x = await _visit(db, px, nurse, day, "10:00")
    local = await _local_rows(db, office)
    await _base(db, office, x.id, local[x.id])
    return office, {"x": x, "nurse": nurse, "patient": px}, [local[x.id]]  # type: ignore[dict-item]


async def test_both_added_pairs_before_day_patient(db) -> None:
    """カイポケで X を消し、Y を両方で同じ中身で足した: X は消えた、Y はそろっている。"""
    office, v, _rows = await _xy_scenario(db)
    y = await _visit(db, v["patient"], v["nurse"], date(2026, 12, 10), "14:00")  # type: ignore[arg-type]
    local = await _local_rows(db, office)
    kp_rows = [local[y.id]]  # X の行は消え、Y の行だけ
    for kind in ("plan_import", "plan_send"):
        built = await lists.build_plan_list(
            db,
            kind=kind,
            office=office,
            rows_by_month={DEC: kp_rows},
            start=TODAY,
            end=date(2026, 12, 13),
            now=NOW,
        )
        items = _by_visit(built.items)
        assert y.id not in items, kind
        assert built.notes["added_on_both_sides"] == 1
        if kind == "plan_import":
            gone = items[v["x"].id]
            assert (gone.list_kind, gone.direction) == ("plan_in", "in")
            assert gone.kaipoke_fingerprint == "absent"  # Y の行と取り違えない
        else:
            assert built.items == []


async def test_free_visit_on_same_day_patient_makes_unknown(db) -> None:
    """X をカイポケで 11:00 に、らく助では Z (15:00) を足した: どれと結ぶか決めない。"""
    office, v, rows = await _xy_scenario(db)
    z = await _visit(db, v["patient"], v["nurse"], date(2026, 12, 10), "15:00")  # type: ignore[arg-type]
    kp_rows = [_with(rows[0], start="11:00", end="12:00")]
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    got = sorted((i.list_kind, i.direction, i.checked, i.reason) for i in built.items)
    assert got == [("unknown", None, False, "kaipoke_ambiguous")] * 3
    assert {i.visit_id for i in built.items} == {v["x"].id, z.id, None}
    send = await lists.build_plan_list(
        db,
        kind="plan_send",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    assert send.items == []  # Z を「らく助で足した」として送らない


def test_boundary_months() -> None:
    assert lists.boundary_months(date(2026, 12, 31), date(2026, 12, 31)) == [JAN]
    assert lists.boundary_months(date(2027, 1, 2), date(2027, 1, 2)) == [DEC]
    assert lists.boundary_months(date(2026, 12, 15), date(2026, 12, 20)) == []
    assert lists.boundary_months(date(2026, 12, 7), date(2026, 12, 13)) == [date(2026, 11, 1)]
    assert lists.boundary_months(date(2026, 12, 8), date(2026, 12, 25)) == [JAN]
    assert lists.boundary_months(date(2026, 12, 8), date(2026, 12, 24)) == []


async def _boundary_scenario(
    db,
) -> tuple[Office, Visit, list[dict[str, str]], list[dict[str, str]]]:
    """12/31 10:00 の訪問を、カイポケで 1/2 10:00 へ移した (12 月の行を消して 1 月に足した)。"""
    office = await _office(db, "kaipoke_daily_sync")
    await _start_month(db, office)
    nurse = await _nurse(db)
    patient = await _patient(db, office, "利用者境")
    other = await _patient(db, office, "利用者他")
    visit = await _visit(db, patient, nurse, date(2026, 12, 31), "10:00")
    keep = await _visit(db, other, nurse, date(2026, 12, 20), "10:00")
    local = await _local_rows(db, office)
    await _base(db, office, visit.id, local[visit.id])
    await _base(db, office, keep.id, local[keep.id])
    dec_rows = [local[keep.id]]
    jan_rows = [_with(local[visit.id], day="2")]
    return office, visit, dec_rows, jan_rows


async def test_boundary_pair_across_months_is_seen(db) -> None:
    office, visit, dec_rows, jan_rows = await _boundary_scenario(db)
    await _start_month(db, office, JAN)
    # 1/1 (12/31 は過ぎた日) に 1/2 を見る: 12 月の「消した」と組になり、組ごと人が見る。
    now = datetime(2027, 1, 1, 9, 0, tzinfo=JST)
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: dec_rows, JAN: jan_rows},
        start=date(2027, 1, 2),
        end=date(2027, 1, 2),
        now=now,
    )
    added = _by_visit(built.items)[None]
    assert (added.list_kind, added.reason) == ("review", "pair_untouchable")
    # 12 月を読まないと、1/2 の行は「足した」に見えてしまう (隣の月を読む理由)。
    alone = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={JAN: jan_rows},
        start=date(2027, 1, 2),
        end=date(2027, 1, 2),
        now=now,
    )
    assert _by_visit(alone.items)[None].list_kind == "plan_in"
    # 読めなかった隣の月があれば、境の近くの行は人が見る。
    unseen = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={JAN: jan_rows},
        start=date(2027, 1, 2),
        end=date(2027, 1, 2),
        now=now,
        unseen_months=[DEC],
    )
    item = _by_visit(unseen.items)[None]
    assert (item.list_kind, item.reason) == ("review", "month_boundary_unseen")


async def test_boundary_month_not_started_marks_review(client, db) -> None:
    """12/31 を送る・取り込む: 1 月を始めていなければ、12/31 の消えた行は人が見る。"""
    office, visit, dec_rows, _jan = await _boundary_scenario(db)
    fake = FakeKaipoke({"plan": _csv_text(dec_rows)})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_send/read",
        json={"office_id": str(office.id), "range": "day", "date": "2026-12-31"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    view = (
        await client.get(f"{URL}/plan_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert view["run"]["notes"]["boundary_unseen_months"] == ["2027-01"]
    assert fake.exports == [{"month": "2026-12", "division": "plan", "async": False}]
    # 送るの一覧には出ない。取り込むの数 (人が見る) にも入らない。
    assert view["items"] == []
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: dec_rows},
        start=date(2026, 12, 31),
        end=date(2026, 12, 31),
        now=NOW,
        unseen_months=[JAN],
    )
    gone = _by_visit(built.items)[visit.id]
    assert (gone.list_kind, gone.checked, gone.reason) == ("review", False, "month_boundary_unseen")


async def test_boundary_month_started_is_read(client, db) -> None:
    office, visit, dec_rows, jan_rows = await _boundary_scenario(db)
    await _start_month(db, office, JAN)

    class PerMonth(FakeKaipoke):
        async def export(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict:
            self.exports.append(dict(payload))
            rows = dec_rows if payload["month"] == "2026-12" else jan_rows
            return {"result": {"success": True, "csv_content": _csv_text(rows), "division": "plan"}}

    fake = PerMonth()
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "this_week"},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    # 今週 (12/7〜12/13) は 11 月の境から 7 日以内だが、11 月は始めていない。
    view = (
        await client.get(f"{URL}/plan_import/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["notes"]["boundary_unseen_months"] == ["2026-11"]
    assert [e["month"] for e in fake.exports] == ["2026-12"]
    # 12/31 を送る: 1 月を始めていれば、1 月も読む。
    fake.exports.clear()
    res = await client.post(
        f"{URL}/plan_send/read",
        json={"office_id": str(office.id), "range": "day", "date": "2026-12-31"},
        headers=headers,
    )
    view = (
        await client.get(f"{URL}/plan_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert [e["month"] for e in fake.exports] == ["2026-12", "2027-01"]
    assert view["run"]["notes"]["boundary_unseen_months"] == []
    assert view["run"]["notes"]["pending_import_count"] == 1  # 12/31 の消えた行 (組の片方)
    del visit


async def test_build_and_store_marks_unseen_boundary(db) -> None:
    """読めなかった隣の月 (1 月) を渡すと、12/31 の消えた行は人が見る (回の notes にも残す)。"""
    office, visit, dec_rows, _jan = await _boundary_scenario(db)
    run = KaipokeDailySyncRun(
        office_id=office.id,
        kind="plan_import",
        sync_date=TODAY,
        status="reading",
        stage_results={"range": {"start": "2026-12-31", "end": "2026-12-31"}, "notes": {}},
    )
    db.add(run)
    await db.commit()
    await read.build_and_store(db, run, {DEC: dec_rows}, now=NOW, unseen_months=[JAN])
    stored = (
        await db.scalars(select(KaipokeDailySyncItem).where(KaipokeDailySyncItem.run_id == run.id))
    ).all()
    assert [(i.visit_id, i.list_kind, i.checked, i.reason) for i in stored] == [
        (visit.id, "review", False, "month_boundary_unseen")
    ]
    assert run.stage_results is not None
    assert run.stage_results["notes"]["boundary_unseen_months"] == ["2027-01"]


async def test_read_failure_of_adjacent_month_keeps_run(client, db) -> None:
    """隣の月 (1 月) が読めなくても、12/31 の一覧は作り、境の近くの行を人が見る。"""
    office, visit, dec_rows, _jan = await _boundary_scenario(db)
    await _start_month(db, office, JAN)

    class JanFails(FakeKaipoke):
        async def export(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict:
            self.exports.append(dict(payload))
            if payload["month"] == "2027-01":
                return {"result": {"success": False, "error": "ログインできませんでした"}}
            return {
                "result": {"success": True, "csv_content": _csv_text(dec_rows), "division": "plan"}
            }

    fake = JanFails()
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)
    # 送るの一覧で 12/31 を読む (送るは今日より後の日を範囲にできる)。
    res = await client.post(
        f"{URL}/plan_send/read",
        json={"office_id": str(office.id), "range": "day", "date": "2026-12-31"},
        headers=headers,
    )
    view = (
        await client.get(f"{URL}/plan_send/read/{res.json()['job_id']}", headers=headers)
    ).json()
    assert view["run"]["status"] == "ready", view["run"]["stop_reason"]
    assert [e["month"] for e in fake.exports] == ["2026-12", "2027-01"]
    assert view["run"]["notes"]["boundary_unseen_months"] == ["2027-01"]
    # 12/31 の消えた行は人が見る (取り込む行としては数えない)。
    assert view["run"]["notes"]["pending_import_count"] == 0
    del visit


async def test_get_read_needs_view_flag(client, db) -> None:
    office, _v, kp_rows = await _plan_scenario(db)
    kaipoke_client.set_test_client(FakeKaipoke({"plan": _csv_text(kp_rows)}))  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/plan_import/read",
        json={"office_id": str(office.id), "range": "today"},
        headers=headers,
    )
    job_id = res.json()["job_id"]
    assert (
        await client.get(f"{URL}/plan_import/read/{job_id}", headers=headers)
    ).status_code == 200
    flag = await db.scalar(
        select(OfficeFeatureFlag).where(
            OfficeFeatureFlag.office_id == office.id,
            OfficeFeatureFlag.feature_key == "kaipoke_daily_sync",
        )
    )
    assert flag is not None
    flag.enabled_at = None
    await db.commit()
    assert (
        await client.get(f"{URL}/plan_import/read/{job_id}", headers=headers)
    ).status_code == 404


async def test_skipped_yesterday_only_rows_a_person_unchecked(db) -> None:
    """前の日に灰色 (送れない) だった行は、人が外した行ではないので印を戻さない。"""
    office, v, kp_rows = await _plan_scenario(db)
    yesterday = KaipokeDailySyncRun(
        office_id=office.id,
        kind="plan_send",
        sync_date=date(2026, 12, 6),
        status="done",
        run_at=NOW - timedelta(days=1),
    )
    db.add(yesterday)
    await db.flush()
    for visit_id, reason in ((v["local_changed"].id, None), (v["local_added"].id, "not_sendable")):
        db.add(
            KaipokeDailySyncItem(
                run_id=yesterday.id,
                office_id=office.id,
                kind="plan_send",
                list_kind="plan_out",
                target_type="visit",
                visit_id=visit_id,
                direction="out",
                checked=False,
                reason=reason,
            )
        )
    run = KaipokeDailySyncRun(
        office_id=office.id,
        kind="plan_send",
        sync_date=TODAY,
        status="reading",
        stage_results={"range": {"start": TODAY.isoformat(), "end": "2026-12-13"}},
    )
    db.add(run)
    await db.commit()
    await read.build_and_store(db, run, {DEC: kp_rows}, now=NOW)
    stored = {
        i.visit_id: i
        for i in (
            await db.scalars(
                select(KaipokeDailySyncItem).where(KaipokeDailySyncItem.run_id == run.id)
            )
        ).all()
    }
    assert stored[v["local_changed"].id].skipped_yesterday is True
    assert stored[v["local_added"].id].skipped_yesterday is False


async def test_run_row_failure_settles_job(client, db, monkeypatch: pytest.MonkeyPatch) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    await _start_month(db, office)

    def broken(**_kwargs: Any) -> KaipokeDailySyncRun:
        raise RuntimeError("回を置けない")

    monkeypatch.setattr(read, "KaipokeDailySyncRun", broken)
    with pytest.raises(RuntimeError):
        await read.start_read(
            db,
            kind="plan_send",
            office_id=office.id,
            range_name="day",
            anchor=date(2026, 12, 10),
            user_id=None,
        )
    jobs = (await db.scalars(select(KaipokeJob).execution_options(populate_existing=True))).all()
    assert [j.status for j in jobs] == ["failed"]
    # 決着したので、次のジョブは 409 にならない。
    assert await sources.active_rpa_jobs(db) == []


async def test_actual_lookback_rechecks_sent_rows_before_range(db) -> None:
    """毎日「前の日」で押しても、範囲の前の 7 日の送り済みでカイポケの手直しを拾う。"""
    office, v, kp_rows = await _actual_scenario(db)
    # 12/2 の青木様を送り済みにし、事務所がカイポケで手直しした (10:50 → 11:00 のまま)。
    db.add(
        KaipokeActualSent(
            office_id=office.id,
            visit_id=v["apply"].id,
            visit_date=date(2026, 12, 2),
            sent_values={"new_start": "10:00", "new_end": "10:50"},
            result="done",
            sent_at=NOW - timedelta(days=4),
        )
    )
    await db.commit()
    lookback = lists.actual_lookback_start(
        date(2026, 12, 6), actual_start=date(2026, 11, 25), today=TODAY
    )
    assert lookback == date(2026, 11, 30)
    built = await lists.build_actual_list(
        db,
        office=office,
        rows_by_month={DEC: kp_rows},
        start=date(2026, 12, 6),
        end=date(2026, 12, 6),
        now=NOW,
        lookback_start=lookback,
    )
    items = _by_visit(built.items)
    apply_item = items[v["apply"].id]
    assert (apply_item.list_kind, apply_item.reason) == ("actual_out", "kaipoke_edited")
    # 範囲の前の日でまだ送っていない訪問は出さない (前の日に出ている)。
    for key in ("exit_wait", "two_person", "care", "missing"):
        assert v[key].id not in items, key
    assert v["edited"].id in items  # 12/6 は範囲の中


def test_actual_lookback_start() -> None:
    f = lists.actual_lookback_start
    # 前の日だけ → 今日から 7 日前まで (月をまたぐ)。
    assert f(date(2026, 12, 1), actual_start=date(2026, 11, 1), today=date(2026, 12, 2)) == date(
        2026, 11, 25
    )
    # 始めた日より前には戻らない。
    assert f(date(2026, 12, 6), actual_start=date(2026, 12, 4), today=TODAY) == date(2026, 12, 4)
    assert f(date(2026, 12, 6), actual_start=date(2026, 12, 6), today=TODAY) is None
    # 今日から 7 日より前の送り済みは見直さないので、古い範囲にはさかのぼりが無い。
    assert f(date(2026, 11, 1), actual_start=date(2026, 10, 1), today=TODAY) is None
