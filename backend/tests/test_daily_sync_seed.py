"""今日の同期: 月の同期を始める・実績の同期を始める・行の印・今の画面の後に基準を進める.

正典: docs/plans/kaipoke-daily-sync-design-2026-12-05.md §3-3・§4-3・§4-4・§4-5・§5-3。
カイポケはモック (ネットに出ない)。今は JST 2026-12-07 (月) 8:30。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.middleware import audit
from app.models.kaipoke_sync import (
    KaipokeDailySyncItem,
    KaipokeDailySyncRun,
    KaipokeSyncBaseRow,
    KaipokeSyncSetting,
)
from app.models.office_feature_flag import OfficeFeatureFlag
from app.models.patient import Patient
from app.models.visit import Visit
from app.services import kaipoke_client
from app.services.kaipoke import sources
from app.services.kaipoke.daily_sync import advance, lists, read, seed
from app.services.kaipoke.daily_sync.fingerprint import plan_facts_from_csv_row
from tests.test_daily_sync_read import (
    DEC,
    NOW,
    TODAY,
    URL,
    FakeKaipoke,
    _admin,
    _csv_text,
    _local_rows,
    _move,
    _nurse,
    _office,
    _patient,
    _visit,
    _with,
)
from tests.test_kaipoke_inbound import stub_kaipoke  # noqa: F401 — fixture


async def _no_audit(_payload: dict[str, Any]) -> None:
    return None


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch):
    # 書く API の後の監査ログは、応答の後に別のタスクで書かれる。試験の DB は 1 本の接続
    # (StaticPool) を分け合うので、その書き込みが試験の commit と重なると
    # "cannot commit transaction - SQL statements in progress" で落ちる (test_patch_item)。
    # ここでは監査ログを見ないので書かない。
    monkeypatch.setattr(audit, "_persist_async", _no_audit)
    monkeypatch.setattr(sources, "RETRY_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(read, "utcnow", lambda: NOW.astimezone(UTC))
    monkeypatch.setattr(seed, "utcnow", lambda: NOW.astimezone(UTC))
    yield
    kaipoke_client.set_test_client(None)


# --- 結び方 (DB を見ない) -------------------------------------------------------------


def _facts(day: int, patient: str, start: str) -> Any:
    row = {
        "日付": str(day),
        "利用者": patient,
        "開始時間": start,
        "終了時間": "23:00",
        "職員名１": "佐藤 花子",
        "業務種別": "医療保険",
        "サービス内容": "基本療養費Ⅰ・正看",
    }
    return plan_facts_from_csv_row(row, DEC), row


def test_pair_month() -> None:
    same, same_row = _facts(8, "一", "10:00")
    local_diff, _ = _facts(9, "二", "10:00")
    kp_diff, kp_diff_row = _facts(9, "二", "11:00")
    twin_a, _ = _facts(10, "三", "09:00")
    twin_b, _ = _facts(10, "三", "13:00")
    kp_twin, kp_twin_row = _facts(10, "三", "15:00")
    only_local, _ = _facts(11, "四", "10:00")
    only_kp, only_kp_row = _facts(12, "五", "10:00")
    ids = {k: uuid.uuid4() for k in ("same", "diff", "a", "b", "local")}
    plan = seed.pair_month(
        {
            ids["same"]: same,
            ids["diff"]: local_diff,
            ids["a"]: twin_a,
            ids["b"]: twin_b,
            ids["local"]: only_local,
        },
        [(same, same_row), (kp_diff, kp_diff_row), (kp_twin, kp_twin_row), (only_kp, only_kp_row)],
    )
    assert [p[0] for p in plan.paired] == [ids["same"]]
    # (日・利用者) に 1 つずつ → 結ぶが向き不明。
    assert [(p[0], p[2]) for p in plan.differs] == [(ids["diff"], kp_diff_row)]
    # (日・利用者) に訪問が 2 つ → 結ばない (あいまいにしない)。
    assert {vid for vid, _ in plan.local_only} == {ids["a"], ids["b"], ids["local"]}
    assert [row for _, row in plan.kaipoke_only] == [kp_twin_row, only_kp_row]
    assert plan.counts()["paired"] == 1


# --- 月の同期を始める -----------------------------------------------------------------


async def _seed_scenario(db) -> tuple[Any, dict[str, Visit], list[dict[str, str]]]:
    office = await _office(db, "kaipoke_daily_sync")
    nurse = await _nurse(db)
    p = {n: await _patient(db, office, f"利用者{n}") for n in "一二三四五"}
    v = {
        "same": await _visit(db, p["一"], nurse, date(2026, 12, 8), "10:00"),
        "differs": await _visit(db, p["二"], nurse, date(2026, 12, 9), "10:00"),
        "local_only": await _visit(db, p["三"], nurse, date(2026, 12, 10), "10:00"),
    }
    local = await _local_rows(db, office)
    kp_only = _with(local[v["same"].id], day="11")
    kp_only["利用者"] = p["四"].name
    other = dict(local[v["same"].id])
    other["事業所名"] = "別の拠点"
    kp_rows = [
        local[v["same"].id],
        _with(local[v["differs"].id], start="11:00", end="12:00"),
        kp_only,
        other,
    ]
    return office, v, kp_rows


async def _bases(db, office) -> list[KaipokeSyncBaseRow]:
    # commit・rollback の後は ``office`` が期限切れになるので、番号でも渡せる。
    office_id = office if isinstance(office, uuid.UUID) else office.id
    return list(
        (
            await db.scalars(
                select(KaipokeSyncBaseRow)
                .where(KaipokeSyncBaseRow.office_id == office_id)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


async def test_month_start_needs_flag(client, db) -> None:
    office = await _office(db)
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/months/2026-12/start", json={"office_id": str(office.id)}, headers=headers
    )
    assert res.status_code == 404
    res = await client.get(f"{URL}/months", params={"office_id": str(office.id)}, headers=headers)
    assert res.status_code == 404


async def test_month_start_flow(client, db) -> None:
    office, v, kp_rows = await _seed_scenario(db)
    fake = FakeKaipoke({"plan": "﻿" + _csv_text(kp_rows)})
    kaipoke_client.set_test_client(fake)  # type: ignore[arg-type]
    headers = await _admin(db)

    res = await client.post(
        f"{URL}/months/2026-12/start", json={"office_id": str(office.id)}, headers=headers
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["needs_reseed_confirm"] is False and body["job_id"]
    res = await client.get(f"{URL}/months/start/{body['job_id']}", headers=headers)
    view = res.json()
    assert view["job"]["status"] == "completed", view
    assert view["state"]["started"] is True
    assert view["state"]["setting"]["counts"] == {
        "paired": 1,
        "differs": 1,
        "local_only": 1,
        "kaipoke_only": 1,
        "based_elsewhere": 0,
        "unreadable_rows": 0,
    }
    assert fake.exports == [{"month": "2026-12", "division": "plan", "async": False}]

    bases = {b.visit_id: b for b in await _bases(db, office)}
    assert len(bases) == 4
    same = bases[v["same"].id]
    assert same.local_fingerprint == same.kaipoke_fingerprint is not None
    differs = bases[v["differs"].id]
    assert differs.local_fingerprint and differs.kaipoke_fingerprint is None
    assert differs.kaipoke_row is not None and differs.kaipoke_row["開始時間"] == "11:00"
    local_only = bases[v["local_only"].id]
    assert local_only.kaipoke_fingerprint is None and local_only.kaipoke_row is None
    kp_only = bases[None]
    assert kp_only.local_fingerprint is None and kp_only.kaipoke_fingerprint

    # 取り込むの一覧: そろった行は出ず、残りは向き不明 (理由つき)。
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    got = {(i.visit_id, i.list_kind, i.checked, i.reason) for i in built.items}
    assert got == {
        (v["differs"].id, "unknown", False, "month_start_differs"),
        (v["local_only"].id, "unknown", False, "month_start_local_only"),
        (None, "unknown", False, "month_start_kaipoke_only"),
    }
    # 送るの一覧にも出さない (向き不明は取り込むの一覧で選ぶ)。
    built = await lists.build_plan_list(
        db,
        kind="plan_send",
        office=office,
        rows_by_month={DEC: kp_rows},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    assert built.items == []

    # もう一度押す: 何もしないで状態を返す。
    res = await client.post(
        f"{URL}/months/2026-12/start", json={"office_id": str(office.id)}, headers=headers
    )
    again = res.json()
    assert again["needs_reseed_confirm"] is True and again["job_id"] is None
    assert again["state"]["base_rows"] == 4
    assert len(fake.exports) == 1

    # 始め直す (人が確かめた): 置き直す (同じ数のまま・二重にしない)。
    kaipoke_client.set_test_client(FakeKaipoke({"plan": "﻿" + _csv_text(kp_rows[:1])}))  # type: ignore[arg-type]
    res = await client.post(
        f"{URL}/months/2026-12/start",
        json={"office_id": str(office.id), "reseed": True},
        headers=headers,
    )
    assert res.json()["job_id"]
    after = await _bases(db, office)
    assert len(after) == 3  # same (そろう)・differs と local_only (カイポケに無い)
    assert {b.visit_id for b in after} == {v["same"].id, v["differs"].id, v["local_only"].id}

    res = await client.get(f"{URL}/months", params={"office_id": str(office.id)}, headers=headers)
    overview = res.json()
    assert [m["month"] for m in overview["months"]] == [
        "2026-11",
        "2026-12",
        "2027-01",
        "2027-02",
        "2027-03",
    ]
    assert overview["months"][1]["started"] is True
    assert overview["months"][1]["base_rows"] == 3
    assert overview["actual"]["started"] is False


async def test_month_start_fails_on_office_name_mismatch(client, db) -> None:
    office, _v, kp_rows = await _seed_scenario(db)
    for row in kp_rows:
        row["事業所名"] = "別の拠点"
    kaipoke_client.set_test_client(FakeKaipoke({"plan": "﻿" + _csv_text(kp_rows)}))  # type: ignore[arg-type]
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/months/2026-12/start", json={"office_id": str(office.id)}, headers=headers
    )
    view = (await client.get(f"{URL}/months/start/{res.json()['job_id']}", headers=headers)).json()
    assert view["job"]["status"] == "failed"
    assert view["job"]["error"] == "カイポケの事業所名が合いません"
    assert view["state"]["started"] is False
    assert await _bases(db, office) == []


async def test_month_start_keeps_bases_when_office_rows_vanish(db) -> None:
    """拠点の行が 0 行なら、訪問が無くても今の基準があれば止める (消さない・§5-1)。"""
    office, v, kp_rows = await _seed_scenario(db)
    office_id = office.id
    await seed.seed_plan_month(
        db, office=office, first=DEC, csv_rows=kp_rows, user_id=None, now=NOW
    )
    for visit in v.values():
        await db.delete(visit)
    await db.commit()
    before = len(await _bases(db, office_id))
    assert before == 4
    others = [dict(r, 事業所名="別の拠点") for r in kp_rows]
    with pytest.raises(lists.OfficeNameMismatchError):
        await seed.seed_plan_month(
            db, office=office, first=DEC, csv_rows=others, user_id=None, now=NOW
        )
    await db.rollback()
    assert len(await _bases(db, office_id)) == before


async def test_month_start_job_honors_reseed_flag(client, db) -> None:
    """ジョブを立てた後に別の人が始めた月は、もう一度始めると選んでいなければ置き直さない。"""
    from app.models.kaipoke_job import KaipokeJob

    office, _v, kp_rows = await _seed_scenario(db)
    office_id = office.id
    fake = FakeKaipoke({"plan": "﻿" + _csv_text(kp_rows)})
    headers = await _admin(db)
    # 別の人が先に始めた (カイポケの 1 行だけで)。
    await seed.seed_plan_month(
        db, office=office, first=DEC, csv_rows=kp_rows[:1], user_id=None, now=NOW
    )
    before = {b.visit_id for b in await _bases(db, office_id)}
    # 押したときはまだ始めていなかった (reseed=False) ジョブ。
    job = KaipokeJob(
        job_type="fetch",
        week_start=date(2026, 11, 30),
        status="running",
        params={
            "op": sources.OP_DAILY_SYNC_READ,
            "purpose": seed.PURPOSE_MONTH_START,
            "office_id": str(office_id),
            "month": DEC.isoformat(),
            "reseed": False,
        },
    )
    db.add(job)
    await db.commit()
    out = await seed.run_plan_seed(db, fake, job.id)  # type: ignore[arg-type]
    assert out is not None and out["error"] == seed.ALREADY_STARTED_LABEL
    assert {b.visit_id for b in await _bases(db, office_id)} == before
    view = (await client.get(f"{URL}/months/start/{job.id}", headers=headers)).json()
    assert view["job"]["status"] == "failed"
    assert view["job"]["error"] == seed.ALREADY_STARTED_LABEL


async def test_month_start_rejects_bad_month(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/months/12月/start", json={"office_id": str(office.id)}, headers=headers
    )
    assert res.status_code == 422


# --- 実績の同期を始める ---------------------------------------------------------------


async def test_actual_start(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    headers = await _admin(db)
    res = await client.post(
        f"{URL}/actual/start", json={"office_id": str(office.id)}, headers=headers
    )
    body = res.json()
    assert (body["done"], body["started"]) == (True, True)
    assert body["setting"]["effective_date"] == TODAY.isoformat()  # 押した日 (JST)
    assert await lists.actual_start_date(db, office.id) == TODAY

    res = await client.post(
        f"{URL}/actual/start", json={"office_id": str(office.id)}, headers=headers
    )
    assert (res.json()["done"], res.json()["needs_reseed_confirm"]) == (False, True)
    res = await client.post(
        f"{URL}/actual/start", json={"office_id": str(office.id), "reseed": True}, headers=headers
    )
    assert res.json()["done"] is True
    rows = (
        await db.scalars(
            select(KaipokeSyncSetting).where(
                KaipokeSyncSetting.office_id == office.id,
                KaipokeSyncSetting.kind == "actual_start",
            )
        )
    ).all()
    assert len(rows) == 1  # 同じ日の始め直しは 1 行のまま


# --- 行の印と向き ---------------------------------------------------------------------


async def _run_with_items(db, office, *specs: dict[str, Any]) -> list[KaipokeDailySyncItem]:
    run = KaipokeDailySyncRun(office_id=office.id, kind="plan_import", sync_date=TODAY)
    run.status = "ready"
    db.add(run)
    await db.flush()
    out = []
    for spec in specs:
        item = KaipokeDailySyncItem(
            run_id=run.id,
            office_id=office.id,
            kind="plan_import",
            target_type="visit",
            target_date=date(2026, 12, 9),
            **spec,
        )
        db.add(item)
        out.append(item)
    await db.commit()
    return out


async def test_patch_item(client, db) -> None:
    office = await _office(db, "kaipoke_daily_sync")
    headers = await _admin(db)
    plan_in, conflict, unknown, untouchable = await _run_with_items(
        db,
        office,
        {"list_kind": "plan_in", "direction": "in", "checked": True},
        {"list_kind": "conflict", "direction": "in", "checked": True},
        {"list_kind": "unknown", "direction": None, "checked": False},
        {"list_kind": "untouchable", "direction": None, "checked": False, "reason": "checked_in"},
    )

    async def patch(item: KaipokeDailySyncItem, **body: Any) -> Any:
        return await client.patch(f"{URL}/items/{item.id}", json=body, headers=headers)

    res = await patch(plan_in, checked=False)
    assert res.status_code == 200 and res.json()["checked"] is False
    run = await db.get(KaipokeDailySyncRun, plan_in.run_id, populate_existing=True)
    assert run is not None and run.unchecked_count == 1
    assert (await patch(plan_in, direction="out")).status_code == 422  # 向きは選べない
    assert (await patch(untouchable, checked=True)).status_code == 422
    assert (await patch(unknown, checked=True)).status_code == 422  # 向きが先
    res = await patch(unknown, direction="in", checked=True)
    assert (res.json()["direction"], res.json()["checked"]) == ("in", True)
    res = await patch(conflict, direction="none")
    assert (res.json()["direction"], res.json()["checked"]) == (None, False)

    # 押した後の回は変えない。前の読み取りで開いたままの取引を先に閉じ、新しい取引で
    # ORM から書く。
    run_id, plan_in_id = plan_in.run_id, plan_in.id
    await db.rollback()
    done_run = await db.get(KaipokeDailySyncRun, run_id, populate_existing=True)
    assert done_run is not None
    done_run.status = "done"
    await db.commit()
    res = await client.patch(f"{URL}/items/{plan_in_id}", json={"checked": True}, headers=headers)
    assert res.status_code == 409


async def test_patch_item_needs_flag(client, db) -> None:
    office = await _office(db)
    headers = await _admin(db)
    (item,) = await _run_with_items(db, office, {"list_kind": "plan_in", "direction": "in"})
    res = await client.patch(f"{URL}/items/{item.id}", json={"checked": True}, headers=headers)
    assert res.status_code == 404


# --- 今の画面の後に基準を進める -------------------------------------------------------


async def _seeded(db) -> tuple[Any, dict[str, Visit], Any]:
    office, v, kp_rows = await _seed_scenario(db)
    plan = await seed.seed_plan_month(
        db, office=office, first=DEC, csv_rows=kp_rows, user_id=None, now=NOW
    )
    assert plan.counts()["paired"] == 1
    return office, v, kp_rows


async def test_advance_visits_after_inbound(db) -> None:
    office, v, _kp_rows = await _seeded(db)
    nurse = await _nurse(db, "鈴木 一郎")
    patient = await _patient(db, office, "利用者六")
    added = await _visit(db, patient, nurse, date(2026, 12, 12), "10:00")
    # 取り込みで: differs をカイポケの姿 (11:00) に、same を取消。
    await _move(db, v["differs"], "11:00")
    v["same"].status = "cancelled"
    await db.commit()

    class R:
        def __init__(self, outcome: str, visit_id: uuid.UUID, **extra: Any) -> None:
            self.outcome, self.visit_id = outcome, str(visit_id)
            self.moved_visit_id = extra.get("moved", "")
            self.partner_visit_ids = extra.get("partners", [])

    results = [
        R("updated", v["differs"].id),
        R("cancelled", v["same"].id),
        R("added", added.id),
        R("failed", v["local_only"].id),  # 失敗は進めない
    ]
    ids = advance.applied_visit_ids(results)
    assert ids == {v["differs"].id, v["same"].id, added.id}
    before_local_only = next(
        b for b in await _bases(db, office) if b.visit_id == v["local_only"].id
    )
    assert await advance.advance_visits(db, ids, now=NOW + timedelta(hours=1)) == 3
    await db.commit()

    bases = {b.visit_id: b for b in await _bases(db, office)}
    assert v["same"].id not in bases  # 取消は基準を消す
    differs = bases[v["differs"].id]
    assert differs.synced_by == "screen"
    assert differs.local_fingerprint == differs.kaipoke_fingerprint is not None
    assert bases[added.id].kaipoke_fingerprint == bases[added.id].local_fingerprint
    assert bases[v["local_only"].id].synced_at == before_local_only.synced_at
    # 取り込んだ訪問は、次の一覧でそろっている (出ない)。
    local = await _local_rows(db, office)
    built = await lists.build_plan_list(
        db,
        kind="plan_import",
        office=office,
        rows_by_month={DEC: [local[v["differs"].id], local[added.id]]},
        start=TODAY,
        end=date(2026, 12, 13),
        now=NOW,
    )
    assert {i.visit_id for i in built.items}.isdisjoint({v["differs"].id, added.id})


async def test_advance_visits_skips_month_not_started(db) -> None:
    office, v, _kp = await _seed_scenario(db)
    assert await advance.advance_visits(db, [v["same"].id], now=NOW) == 0
    assert await _bases(db, office) == []


async def test_rebase_days_after_replace(db) -> None:
    office, v, _kp_rows = await _seeded(db)
    nurse = await _nurse(db, "鈴木 一郎")
    # 置換で 12/9 の訪問が作り直された (古い訪問は消え、新しい番号の訪問ができた)。
    patient = await db.get(Patient, v["differs"].patient_id)
    assert patient is not None
    await db.delete(v["differs"])
    await db.commit()
    remade = await _visit(db, patient, nurse, date(2026, 12, 9), "11:00")
    placed = await advance.rebase_days(db, {date(2026, 12, 9)}, now=NOW)
    await db.commit()
    assert placed == 1
    bases = {b.visit_id: b for b in await _bases(db, office)}
    assert v["differs"].id not in bases
    assert bases[remade.id].local_fingerprint == bases[remade.id].kaipoke_fingerprint
    assert v["same"].id in bases  # 他の日はそのまま


async def test_apply_inbound_screen_advances_bases(
    client,
    db,
    stub_kaipoke,  # noqa: F811
) -> None:
    """今の連携の画面の［取り込む］(/apply-inbound) の後に、基準が進む (Q7)。"""
    from tests.test_kaipoke_inbound import (
        _bearer,
        _make_admin,
        _run_diff_inbound,
        _seed_real_apply,
        _seed_week,
    )

    seeded = await _seed_week(db)
    await _seed_real_apply(db)
    office = seeded["office"]
    db.add(OfficeFeatureFlag(office_id=office.id, feature_key=read.FLAG_VIEW, enabled_at=NOW))
    db.add(
        KaipokeSyncSetting(
            office_id=office.id,
            kind="plan_month",
            effective_date=date(2026, 7, 1),
            started_at=NOW,
        )
    )
    await db.commit()
    keys = ("tue", "wed", "thu")
    assert await advance.advance_visits(db, [seeded[k].id for k in keys], now=NOW) == 3
    await db.commit()
    before = {b.visit_id: (b.local_fingerprint, b.synced_at) for b in await _bases(db, office)}

    admin = await _make_admin(db)
    body = await _run_diff_inbound(client, db, stub_kaipoke, admin)
    res = await client.post(
        "/api/v1/integrations/apply-inbound",
        headers=_bearer(admin),
        json={"sheetId": body["sheetId"], "dryRun": False},
    )
    assert res.status_code == 200, res.text

    bases = {b.visit_id: b for b in await _bases(db, office)}
    assert seeded["wed"].id not in bases  # 取り消した → 基準を消す
    tue = bases[seeded["tue"].id]
    assert tue.synced_by == "screen"
    assert tue.local_values is not None and tue.local_values["start"] == "14:00"
    assert tue.local_fingerprint != before[seeded["tue"].id][0]
    assert tue.kaipoke_fingerprint == tue.local_fingerprint
    # 変えていない訪問の基準はそのまま。
    assert bases[seeded["thu"].id].local_fingerprint == before[seeded["thu"].id][0]
