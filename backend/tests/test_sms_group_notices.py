"""同じ番号の方々をまとめた週のお知らせ (golive 設計 §3-2 A・PO 2026-11-27) の試験.

* 同じ番号へ送る 2 名・3 名は 1 通にまとめ、頭にお名前の全体・行の後ろにどなたの訪問か。
* その週に予定の無い方は入れない。
* まとめると長すぎるときは、お一人ずつ (お名前の全体・同じ番号は 600 秒あける)。
* 受け付けられたら全員の「お伝えした内容」を替える・受け付けられなければ、だれも替えない。
* 見た内容の印 (token) は、まとめた行の全員にかかる (一部だけ・古い印は 409)。
* 変更のお知らせは 1 名ずつ。同じ番号に同じ姓のほかの方がいれば、お名前の全体。

お名前・番号・事業所はすべて見本。送るのは mock だけ (外へ出さない)。
"""

# ruff: noqa: F811 — fixture (base・_clock) を試験の部品から読み込み、引数で受け取る。

from __future__ import annotations

import io
from datetime import UTC, date, datetime, time

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.models.sms import PatientNoticeEvent, PatientWeekNotice, SmsBatch
from app.services.sms import composer as c
from app.services.sms import notices as sms_notices
from app.services.sms.provider import SendResult
from tests.test_sms_week_notices import (  # noqa: F401 — 試験の部品 (fixture も読み込む)
    NOW,
    WEEK,
    _bearer,
    _clock,
    _contact,
    _messages,
    _patient,
    _preview,
    _send,
    _test_mode,
    _visit,
    base,
)

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

TUE = date(2026, 12, 1)
WED = date(2026, 12, 2)
STATION = "見本ステーション"
TEL = "000-000-0000"


async def _person(db, code: str, name: str, slots, phone: str = "09000000001"):
    p = await _patient(db, code, name)
    for d, t in slots:
        await _visit(db, p, d, t)
    await _contact(db, p, phone=phone, relation="family")
    return p


async def _notices(db) -> dict:
    rows = (
        await db.scalars(select(PatientWeekNotice).execution_options(populate_existing=True))
    ).all()
    return {n.patient_id: n for n in rows}


def _row_of(data: dict, pid) -> dict:
    return next(r for r in data["rows"] if str(pid) in r["patient_ids"])


async def _send_rows(client, admin, rows: list[dict], **extra):
    ids = [pid for r in rows for pid in r["patient_ids"]]
    tokens = {pid: r["token"] for r in rows for pid in r["patient_ids"]}
    expected = sum(r["message_count"] for r in rows)
    return await _send(client, admin, ids, expected, tokens=tokens, **extra)


# ---------------------------------------------------------------------------
# 文面 (DB を読まない)
# ---------------------------------------------------------------------------


def test_group_text_same_surname_uses_given_names() -> None:
    body = c.compose_group_week_notice(
        station_name=STATION,
        contact_tel=TEL,
        members=[
            c.GroupMember("増島 英子", [(date(2026, 12, 8), time(10, 0))]),
            c.GroupMember(
                "増島　梨紗", [(date(2026, 12, 8), time(10, 0)), (date(2026, 12, 9), time(14, 30))]
            ),
        ],
        week_start=date(2026, 12, 7),
        today=date(2026, 12, 2),
    )
    assert body.split("\n") == [
        "見本ステーション です。増島 英子様・増島 梨紗様の来週のご訪問予定をお知らせします。",
        "・12/8(火)10:00 英子様・梨紗様",
        "・12/9(水)14:30 梨紗様",
        "時刻は前後することがあります。ご都合が悪いときは000-000-0000までご連絡ください。",
    ]


def test_group_text_different_surname_uses_full_names() -> None:
    body = c.compose_group_week_notice(
        station_name=STATION,
        contact_tel=TEL,
        members=[
            c.GroupMember("見本 一郎", [(date(2026, 12, 8), time(9, 0))]),
            c.GroupMember("試験 花子", [(date(2026, 12, 8), time(11, 0))]),
        ],
        week_start=date(2026, 12, 7),
        today=date(2026, 12, 2),
    )
    lines = body.split("\n")
    assert lines[0].startswith("見本ステーション です。見本 一郎様・試験 花子様の来週の")
    assert lines[1:3] == ["・12/8(火)9:00 見本 一郎様", "・12/8(火)11:00 試験 花子様"]


# ---------------------------------------------------------------------------
# 一覧と送る
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_on_one_number_become_one_message(client, db, base) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    data = await _preview(client, base["admin"])
    assert len(data["rows"]) == 1
    row = data["rows"][0]
    assert set(row["patient_ids"]) == {str(a.id), str(b.id)}
    # 並びは一覧と同じ (ふりがな → お名前の順)。
    names = [m["patient_name"] for m in row["members"]]
    assert set(names) == {"見本 英子", "見本 梨紗"}
    assert row["message_count"] == 1
    heads = "・".join(f"{n}様" for n in names)
    assert row["body"].startswith(
        f"見本ステーション です。{heads}の来週のご訪問予定をお知らせします。"
    )
    assert "・12/1(火)10:00 英子様" in row["body"] and "・12/2(水)14:00 梨紗様" in row["body"]
    assert data["totals"] == {
        "people": 2,
        "messages": 1,
        "segments": row["segments_est"],
        "yen": row["est_yen"],
    }

    res = await _send_rows(client, base["admin"], [row])
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["patient_count"] == 2 and out["message_count"] == 1

    (msg,) = await _messages(db)
    assert msg.status == "accepted" and msg.dedupe_key.startswith("weekg:")
    assert msg.not_before is None  # 1 通なので 10 分待たない。
    # 受け付けられた → 2 名とも「お伝えした内容」が替わる (お一人ずつの予定)。
    ns = await _notices(db)
    assert ns[a.id].told_version == 1 and ns[a.id].visits == [
        {"date": "2026-12-01", "start": "10:00"}
    ]
    assert ns[b.id].told_version == 1 and ns[b.id].visits == [
        {"date": "2026-12-02", "start": "14:00"}
    ]
    events = (await db.scalars(select(PatientNoticeEvent))).all()
    assert {e.patient_id for e in events} == {a.id, b.id}
    assert {e.batch_id for e in events} == {msg.batch_id}
    assert all(e.told_at is not None for e in events)

    # 次の一覧では 2 名とも「送信済み」。予定が変わると、まとめた行が「変わった」。
    data = await _preview(client, base["admin"])
    assert _row_of(data, a.id)["state"] == "already_sent_same"
    assert {m["state"] for m in _row_of(data, a.id)["members"]} == {"already_sent_same"}

    # 記録の一覧には 2 名のお名前が並ぶ。患者様ごとの履歴にも、まとめた 1 通が出る。
    res = await client.get("/api/v1/sms/messages", headers=_bearer(base["admin"]))
    assert res.json()["items"][0]["patient_name"] == "・".join(names)
    res = await client.get(f"/api/v1/sms/patients/{b.id}/recent", headers=_bearer(base["admin"]))
    assert [i["id"] for i in res.json()["items"]] == [str(msg.id)]
    res = await client.get(
        f"/api/v1/sms/messages?patient_id={b.id}", headers=_bearer(base["admin"])
    )
    assert res.json()["total"] == 1


@pytest.mark.asyncio
async def test_three_on_one_number_without_visits_is_left_out(client, db, base) -> None:
    a = await _person(db, "G-1", "見本 一郎", [(TUE, time(9, 0))])
    b = await _person(db, "G-2", "見本 二郎", [(WED, time(9, 0))])
    c3 = await _person(db, "G-3", "見本 三郎", [])  # この週は予定なし。
    d = await _person(db, "G-4", "見本 四郎", [(TUE, time(15, 0))])
    data = await _preview(client, base["admin"])
    (row,) = data["rows"]
    assert set(row["patient_ids"]) == {str(a.id), str(b.id), str(d.id)}
    assert str(c3.id) not in row["patient_ids"] and "三郎" not in row["body"]
    assert "見本 一郎様・見本 二郎様・見本 四郎様の" in row["body"]
    res = await _send_rows(client, base["admin"], [row])
    assert res.status_code == 200, res.text
    assert res.json()["patient_count"] == 3
    ns = await _notices(db)
    assert {pid for pid, n in ns.items() if n.told_version == 1} == {a.id, b.id, d.id}


@pytest.mark.asyncio
async def test_single_patient_text_is_unchanged(client, db, base) -> None:
    a = await _person(db, "G-1", "見本 一郎", [(TUE, time(9, 0))], phone="09000000001")
    await _person(db, "G-2", "試験 花子", [(TUE, time(11, 0))], phone="09000000002")
    data = await _preview(client, base["admin"])
    assert len(data["rows"]) == 2
    row = _row_of(data, a.id)
    assert row["members"] == [] and row["patient_ids"] == [str(a.id)]
    assert row["body"].startswith("見本ステーション です。見本様の来週の")


@pytest.mark.asyncio
async def test_overflow_falls_back_to_separate_with_full_names(client, db, base, _clock) -> None:
    # 2 名とも毎日 5 回 → まとめると 660 字を超える (お一人ずつなら収まる)。
    days = [date(2026, 11, 30)] + [date(2026, 12, i) for i in range(1, 7)]
    slots = [(d, time(8 + h, 0)) for d in days for h in range(5)]
    a = await _person(db, "G-1", "見本 英子", slots)
    b = await _person(db, "G-2", "見本 梨紗", slots)
    data = await _preview(client, base["admin"])
    assert len(data["rows"]) == 2
    ra, rb = _row_of(data, a.id), _row_of(data, b.id)
    assert ra["members"] == [] and rb["members"] == []
    assert ra["body"].startswith("見本ステーション です。見本 英子様の来週の")
    assert rb["body"].startswith("見本ステーション です。見本 梨紗様の来週の")
    assert c.text_length(ra["body"]) <= c.MAX_SMS_CHARS

    res = await _send_rows(client, base["admin"], [ra, rb])
    assert res.status_code == 200, res.text
    msgs = await _messages(db)
    assert len(msgs) == 2 and all(m.dedupe_key.startswith("week:") for m in msgs)
    queued = [m for m in msgs if m.status == "queued"]
    assert len(queued) == 1
    assert sms_notices.aware(queued[0].not_before) == datetime(2026, 11, 25, 1, 10, tzinfo=UTC)


@pytest.mark.asyncio
async def test_partial_overlap_uses_full_name_without_grouping(client, db, base) -> None:
    # A は 2 つの番号・B は 1 つ (A と同じ) → 番号の組が違うのでまとめない。お名前の全体を入れる。
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(9, 0))])
    await _contact(db, a, phone="09000000002", relation="self", order=1)
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(9, 0))])
    data = await _preview(client, base["admin"])
    assert len(data["rows"]) == 2
    assert _row_of(data, a.id)["body"].startswith("見本ステーション です。見本 英子様の")
    assert _row_of(data, b.id)["body"].startswith("見本ステーション です。見本 梨紗様の")


@pytest.mark.asyncio
async def test_failed_group_message_updates_nobody(db, base, monkeypatch) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    result = await sms_notices.create_week_batch(
        db, preview=pv, rows=pv.sendable, user_id=None, now=NOW
    )
    await db.commit()
    assert len(result.messages) == 1 and result.patient_count == 2

    class Refuse:
        name = "kddi"

        async def send(self, phone, text):
            return SendResult(outcome="failed", error_code="http_400")  # type: ignore[arg-type]

    monkeypatch.setattr(sms_notices, "get_provider", lambda _s: Refuse())
    assert await sms_notices.send_due_messages() == 1
    (msg,) = await _messages(db)
    assert msg.status == "failed"
    ns = await _notices(db)
    assert ns[a.id].told_version is None and ns[b.id].told_version is None
    assert ns[a.id].visits == [] and ns[b.id].visits == []
    events = (await db.scalars(select(PatientNoticeEvent))).all()
    assert len(events) == 2 and all(e.told_at is None for e in events)
    # 次の一覧では、まとめた行が「前回は届いていません」(2 名とも)。
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    (row,) = pv.rows
    assert row.is_group and row.state == "not_delivered"
    assert {m.state for m in row.members} == {"not_delivered"}


@pytest.mark.asyncio
async def test_group_in_flight_blocks_every_member(db, base) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    attempts = await sms_notices.load_attempts(db, WEEK, [a.id, b.id])
    assert [m.status for m in attempts[a.id]] == ["queued"]
    assert [m.status for m in attempts[b.id]] == ["queued"]
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    assert pv.rows[0].state == "sending"
    batches = (await db.scalars(select(SmsBatch))).all()
    assert len(batches) == 1 and batches[0].patient_count == 2


@pytest.mark.asyncio
async def test_group_token_check(client, db, base) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    row = (await _preview(client, base["admin"]))["rows"][0]
    token = row["token"]

    # 一部の方だけでは送らない。
    res = await _send(client, base["admin"], [a.id], 1, tokens={str(a.id): token})
    assert res.status_code == 409
    # 印が合わなければ送らない。
    res = await _send(
        client, base["admin"], [a.id, b.id], 1, tokens={str(a.id): token, str(b.id): "0" * 32}
    )
    assert res.status_code == 409
    # 見た後に、まとめた方のお一人の予定が変わった → 409・だれにも送らない。
    await _visit(db, b, date(2026, 12, 3), time(9, 0))
    res = await _send(
        client, base["admin"], [a.id, b.id], 1, tokens={str(a.id): token, str(b.id): token}
    )
    assert res.status_code == 409 and "一覧を開き直してください" in res.json()["detail"]
    assert await _messages(db) == []


@pytest.mark.asyncio
async def test_member_superseded_skips_the_group_message(db, base) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    # 送る前に、お一人の版が上がった (ほかの操作) → まとめた 1 通は送らない。
    notice = (await _notices(db))[a.id]
    notice.version = notice.version + 1
    await db.commit()
    assert await sms_notices.send_due_messages() == 1
    (msg,) = await _messages(db)
    assert msg.status == "skipped" and msg.skip_reason == "superseded"


@pytest.mark.asyncio
async def test_change_notice_uses_full_name_for_same_surname_on_one_number(
    client, db, base
) -> None:
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    other = await _person(db, "G-3", "試験 一郎", [(TUE, time(16, 0))], phone="09000000002")
    rows = (await _preview(client, base["admin"]))["rows"]
    res = await _send_rows(client, base["admin"], rows)
    assert res.status_code == 200, res.text

    await _visit(db, a, date(2026, 12, 4), time(11, 0))
    await _visit(db, other, date(2026, 12, 4), time(11, 0))
    res = await client.get("/api/v1/sms/changes/pending", headers=_bearer(base["admin"]))
    assert res.status_code == 200, res.text
    items = {i["patient_id"]: i for i in res.json()["items"]}
    assert set(items) == {str(a.id), str(other.id)}
    # 変更のお知らせは 1 名ずつ。同じ番号に同じ姓の方 (梨紗様) がいるので、お名前の全体。
    assert items[str(a.id)]["body"].startswith("【見本ステーション】見本 英子様 ")
    # 番号を分け合う方がいなければ、いままでどおり姓だけ。
    assert items[str(other.id)]["body"].startswith("【見本ステーション】試験様 ")
    assert str(b.id) not in items


@pytest.mark.asyncio
async def test_group_message_in_reports_counts_once_and_lists_all_names(client, db, base) -> None:
    """記録の Excel にはまとめた方全員のお名前・患者様ごとの通数の合計は実際の通数と同じ."""
    a = await _person(db, "G-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "G-2", "見本 梨紗", [(WED, time(14, 0))])
    data = await _preview(client, base["admin"])
    (row,) = data["rows"]
    names = [m["patient_name"] for m in row["members"]]
    res = await _send_rows(client, base["admin"], [row])
    assert res.status_code == 200, res.text
    (msg,) = await _messages(db)
    msg.status = "delivered"
    msg.status_decided_at = NOW
    await db.commit()

    h = _bearer(base["admin"])
    res = await client.get("/api/v1/sms/patients/summary?month=2026-11", headers=h)
    items = {i["patient_id"]: i for i in res.json()["items"]}
    assert set(items) == {str(a.id), str(b.id)}
    assert sum(i["messages"] for i in items.values()) == 1
    assert sum(i["segments"] for i in items.values()) == msg.segments_est
    assert sum(i["delivered"] for i in items.values()) == 1
    assert all(i["last_delivered_at"] is not None for i in items.values())

    res = await client.get("/api/v1/sms/summary/export?month=2026-11", headers=h)
    assert res.status_code == 200
    rows = list(load_workbook(io.BytesIO(res.content)).active.iter_rows(values_only=True))
    assert len(rows) == 2 and rows[1][1] == "・".join(names)
