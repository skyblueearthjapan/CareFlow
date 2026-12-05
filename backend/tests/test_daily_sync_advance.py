"""今日の同期: 今の連携の画面の取り込みの後に基準を進める (advance.py・API から).

正典: docs/plans/kaipoke-daily-sync-design-2026-12-05.md §4-3・§4-4・Q7・Q9・§10-4。

* 旗 (kaipoke_daily_sync) が OFF の拠点は、基準を始めた月でも基準の表に触れない。
* /smart-inbound-apply (差分の日と置換の日がまざる)・/replace-inbound の後に、基準が
  取り込んだ訪問の姿に書き直される。
* 基準を進める途中で失敗しても取り込みは通り、その拠点・月に「もう一度始める必要が
  ある」の印が付く。基準の表が無い (migration 前) ときも取り込みは通る。

カイポケはスタブ (ネットに出ない)。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from typing import Any

import pytest
from sqlalchemy import select, text

from app.middleware import audit
from app.models.kaipoke_sync import KaipokeSyncBaseRow, KaipokeSyncSetting
from app.models.office_feature_flag import OfficeFeatureFlag
from app.models.visit import Visit
from app.services.kaipoke import csv_builder
from app.services.kaipoke.daily_sync import advance, seed
from tests.test_kaipoke_inbound import MONTH, WEEK_START, _kp_row, _seed_course, _seed_week
from tests.test_kaipoke_smart_inbound import (
    _add_checkin,
    _apply,
    _bearer,
    _csv,
    _make_admin,
    _preview,
    stub_kaipoke,  # noqa: F401 — fixture
)

JUL = date(2026, 7, 1)
NOW = datetime(2026, 7, 6, 0, 0, tzinfo=UTC)
REPLACE_URL = "/api/v1/integrations/replace-inbound"


async def _no_audit(_payload: dict[str, Any]) -> None:
    return None


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch: pytest.MonkeyPatch):
    # 応答の後に別のタスクで書く監査ログが、試験の 1 本の接続 (StaticPool) と重ならないように。
    monkeypatch.setattr(audit, "_persist_async", _no_audit)
    yield


async def _start_month(db, office, *, flag: bool = True) -> None:
    if flag:
        db.add(
            OfficeFeatureFlag(office_id=office.id, feature_key="kaipoke_daily_sync", enabled_at=NOW)
        )
    db.add(
        KaipokeSyncSetting(
            office_id=office.id, kind="plan_month", effective_date=JUL, started_at=NOW
        )
    )
    await db.commit()


async def _bases(db, office) -> dict[Any, KaipokeSyncBaseRow]:
    rows = (
        await db.scalars(
            select(KaipokeSyncBaseRow)
            .where(KaipokeSyncBaseRow.office_id == office.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    return {b.visit_id: b for b in rows}


async def _setting_note(db, office) -> dict[str, Any]:
    setting = await db.scalar(
        select(KaipokeSyncSetting)
        .where(KaipokeSyncSetting.office_id == office.id, KaipokeSyncSetting.kind == "plan_month")
        .execution_options(populate_existing=True)
    )
    assert setting is not None
    return json.loads(setting.note) if setting.note else {}


async def _live_visits(db) -> list[Visit]:
    return list(
        (
            await db.scalars(
                select(Visit)
                .where(Visit.deleted_at.is_(None))
                .order_by(Visit.visit_date)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


async def _seeded_week(db) -> dict[str, Any]:
    """火・水・木の訪問と、7 月を始めた基準 (3 つともそろっている)。"""
    seeded = await _seed_week(db)
    await _seed_course(db, office=seeded["office"], staff=seeded["staff"], weekday=1, code="A")
    await _start_month(db, seeded["office"])
    ids = [seeded[k].id for k in ("tue", "wed", "thu")]
    assert await advance.advance_visits(db, ids, now=NOW) == 3
    await db.commit()
    return seeded


# --- 旗が OFF ------------------------------------------------------------------------


async def test_flag_off_started_month_does_nothing(db) -> None:
    seeded = await _seed_week(db)
    office = seeded["office"]
    await _start_month(db, office, flag=False)
    ids = [seeded[k].id for k in ("tue", "wed", "thu")]
    assert await advance.advance_visits(db, ids, now=NOW) == 0
    assert await advance.rebase_days(db, {date(2026, 7, 7)}, now=NOW) == 0
    await db.commit()
    assert await _bases(db, office) == {}


async def test_flag_off_replace_inbound_leaves_bases(client, db, stub_kaipoke) -> None:  # noqa: F811
    seeded = await _seed_week(db)
    office = seeded["office"]
    await _seed_course(db, office=office, staff=seeded["staff"], weekday=1, code="A")
    await _start_month(db, office, flag=False)
    # 旗を OFF にする前に置いた基準 (触られないこと)。
    db.add(
        KaipokeSyncBaseRow(
            office_id=office.id,
            month_start=JUL,
            visit_date=date(2026, 7, 7),
            visit_id=seeded["tue"].id,
            local_fingerprint="x" * 64,
            kaipoke_fingerprint="x" * 64,
            synced_at=NOW,
            synced_by="month_start",
        )
    )
    await db.commit()
    stub_kaipoke.by_month[MONTH] = _csv(_kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)))
    admin = await _make_admin(db)
    res = await client.post(
        REPLACE_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK_START.isoformat(), "dryRun": False},
    )
    assert res.status_code == 200, res.text
    bases = await _bases(db, office)
    assert list(bases) == [seeded["tue"].id]
    assert bases[seeded["tue"].id].synced_by == "month_start"


# --- API: 置換・差分と置換がまざる -----------------------------------------------------


async def test_replace_inbound_rewrites_bases(client, db, stub_kaipoke) -> None:  # noqa: F811
    seeded = await _seeded_week(db)
    office = seeded["office"]
    old_ids = {seeded[k].id for k in ("tue", "wed", "thu")}
    stub_kaipoke.by_month[MONTH] = _csv(
        _kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)),
        _kp_row(date(2026, 7, 10), time(9, 0), time(9, 30)),
    )
    admin = await _make_admin(db)
    res = await client.post(
        REPLACE_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK_START.isoformat(), "dryRun": False},
    )
    assert res.status_code == 200, res.text

    visits = await _live_visits(db)
    assert [v.visit_date for v in visits] == [date(2026, 7, 7), date(2026, 7, 10)]
    bases = await _bases(db, office)
    # 作り直した訪問の番号で置き直す (古い番号の基準は残らない・Q9)。
    assert set(bases) == {v.id for v in visits}
    assert old_ids.isdisjoint(bases)
    for v in visits:
        b = bases[v.id]
        assert b.synced_by == "screen"
        assert b.local_fingerprint == b.kaipoke_fingerprint is not None
    assert bases[visits[0].id].local_values["start"] == "14:00"
    assert "needs_reseed" not in await _setting_note(db, office)


async def test_smart_apply_mixed_days_rewrites_bases(client, db, stub_kaipoke) -> None:  # noqa: F811
    """火曜 = 打刻あり (差分の日)・ほかの日 = 置換の日。"""
    seeded = await _seeded_week(db)
    office = seeded["office"]
    await _add_checkin(db, seeded, "tue")
    tue_id, wed_id, thu_id = (seeded[k].id for k in ("tue", "wed", "thu"))
    before_tue = (await _bases(db, office))[tue_id].local_fingerprint
    stub_kaipoke.by_month[MONTH] = _csv(
        _kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)),  # 火: 時刻を変えた (差分)
        _kp_row(date(2026, 7, 10), time(9, 0), time(9, 30)),  # 金: 足した (置換)
    )
    admin = await _make_admin(db)
    res = await _preview(client, admin)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["protectedDays"] == [date(2026, 7, 7).isoformat()]
    res = await _apply(client, admin, sheet_id=body["sheetId"], dry_run=False)
    assert res.status_code == 200, res.text

    visits = await _live_visits(db)
    assert [v.visit_date for v in visits] == [date(2026, 7, 7), date(2026, 7, 10)]
    fri = visits[1]
    bases = await _bases(db, office)
    assert set(bases) == {tue_id, fri.id}
    assert wed_id not in bases and thu_id not in bases  # 置換で消えた日の基準は残らない
    tue = bases[tue_id]  # 差分の日: 同じ訪問の基準を今の姿に進める
    assert tue.synced_by == "screen"
    assert tue.local_values["start"] == "14:00"
    assert tue.local_fingerprint != before_tue
    assert tue.kaipoke_fingerprint == tue.local_fingerprint
    assert bases[fri.id].kaipoke_fingerprint == bases[fri.id].local_fingerprint


# --- 失敗しても取り込みは止めない -----------------------------------------------------


async def test_advance_failure_keeps_import_and_flags_month(
    client,
    db,
    stub_kaipoke,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seeded = await _seeded_week(db)
    office = seeded["office"]
    await _add_checkin(db, seeded, "tue")
    before = {vid: b.synced_at for vid, b in (await _bases(db, office)).items()}

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("基準の試験の失敗")

    monkeypatch.setattr(advance, "_upsert", _boom)
    stub_kaipoke.by_month[MONTH] = _csv(
        _kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)),
        _kp_row(date(2026, 7, 10), time(9, 0), time(9, 30)),
    )
    admin = await _make_admin(db)
    body = (await _preview(client, admin)).json()
    res = await _apply(client, admin, sheet_id=body["sheetId"], dry_run=False)
    assert res.status_code == 200, res.text  # 取り込みそのものは通る

    visits = await _live_visits(db)
    assert [(v.visit_date, v.start_time) for v in visits] == [
        (date(2026, 7, 7), time(14, 0)),
        (date(2026, 7, 10), time(9, 0)),
    ]
    # 基準は取り込みの前のまま (途中まで書いた分も戻る)。
    assert {vid: b.synced_at for vid, b in (await _bases(db, office)).items()} == before
    note = await _setting_note(db, office)
    assert note["needs_reseed"]["reason"]
    # 連携の画面の月の一覧にも出る。
    state = await seed.month_state(db, office.id, JUL)
    assert state["needs_reseed"] is True


async def test_missing_settings_table_keeps_import(client, db, stub_kaipoke) -> None:  # noqa: F811
    """migration 0111 を当てる前 (表が無い) でも、取り込みは 500 にならない。"""
    seeded = await _seed_week(db)
    await _seed_course(db, office=seeded["office"], staff=seeded["staff"], weekday=1, code="A")
    await db.execute(text("DROP TABLE kaipoke_sync_settings"))
    await db.commit()
    stub_kaipoke.by_month[MONTH] = _csv(_kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)))
    admin = await _make_admin(db)
    res = await client.post(
        REPLACE_URL,
        headers=_bearer(admin),
        json={"weekStart": WEEK_START.isoformat(), "dryRun": False},
    )
    assert res.status_code == 200, res.text
    assert [v.start_time for v in await _live_visits(db)] == [time(14, 0)]


# --- 作るのは要る行だけ・カイポケだけの基準は 1 つずつ消す ---------------------------------


async def test_advance_builds_only_needed_rows(db, monkeypatch: pytest.MonkeyPatch) -> None:
    seeded = await _seed_week(db)
    await _start_month(db, seeded["office"])
    seen: list[Any] = []
    real = advance.resolve_month_rows

    async def _spy(session, opts: csv_builder.BuildOptions):
        seen.append(opts.visit_ids)
        return await real(session, opts)

    monkeypatch.setattr(advance, "resolve_month_rows", _spy)
    assert await advance.advance_visits(db, [seeded["tue"].id], now=NOW) == 1
    assert seen == [frozenset({seeded["tue"].id})]


async def test_upsert_drops_one_kaipoke_only_base(db) -> None:
    seeded = await _seed_week(db)
    office = seeded["office"]
    await _start_month(db, office)
    assert await advance.advance_visits(db, [seeded["tue"].id], now=NOW) == 1
    await db.commit()
    fp = (await _bases(db, office))[seeded["tue"].id].kaipoke_fingerprint
    # 同じ中身のカイポケだけの行が 2 つ (カイポケで二重に入っている)。
    for _ in range(2):
        db.add(
            KaipokeSyncBaseRow(
                office_id=office.id,
                month_start=JUL,
                visit_date=date(2026, 7, 7),
                visit_id=None,
                kaipoke_fingerprint=fp,
                synced_at=NOW,
                synced_by="month_start",
            )
        )
    await db.commit()
    assert await advance.advance_visits(db, [seeded["tue"].id], now=NOW) == 1
    await db.commit()
    kp_only = [b for b in (await _bases(db, office)).values() if b.visit_id is None]
    # dict のキーが None で 1 つにまとまるので、数は表から数える。
    rows = (
        await db.scalars(
            select(KaipokeSyncBaseRow).where(
                KaipokeSyncBaseRow.office_id == office.id, KaipokeSyncBaseRow.visit_id.is_(None)
            )
        )
    ).all()
    assert len(rows) == 1 and len(kp_only) == 1


async def test_rebase_days_only_touches_flagged_office(db) -> None:
    seeded = await _seeded_week(db)
    office = seeded["office"]
    other = await _seed_other_office_base(db)
    assert await advance.rebase_days(db, {date(2026, 7, 7)}, now=NOW) == 1
    await db.commit()
    assert seeded["tue"].id in await _bases(db, office)
    # 旗の無い別の拠点の同じ日の基準は消さない。
    assert len(await _bases(db, other)) == 1


async def _seed_other_office_base(db):
    from app.models.office import Office

    other = Office(name="別の拠点", code="OTHER")
    db.add(other)
    await db.flush()
    db.add(
        KaipokeSyncSetting(
            office_id=other.id, kind="plan_month", effective_date=JUL, started_at=NOW
        )
    )
    db.add(
        KaipokeSyncBaseRow(
            office_id=other.id,
            month_start=JUL,
            visit_date=date(2026, 7, 7),
            visit_id=None,
            kaipoke_fingerprint="y" * 64,
            synced_at=NOW,
            synced_by="month_start",
        )
    )
    await db.commit()
    return other
