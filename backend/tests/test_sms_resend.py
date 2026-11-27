"""記録の画面の［もう一度送る］(golive 設計 §3-2 B・PO 2026-11-27) の試験.

* 届かなかった・分からない・時間が過ぎた・連絡先が変わった 1 通だけが対象。
* いまの送り先 (番号を合わせた後の番号) といまの予定で作り直す。まとめた 1 通は同じ方々へ。
* 後で送ったお知らせが届いていれば送らない。二度押しでも 2 通目は作らない。
* 管理者だけ・送れる時間の中だけ。

お名前・番号・事業所はすべて見本。送るのは mock だけ (外へ出さない)。
"""

# ruff: noqa: F811 — fixture (base・_clock) を試験の部品から読み込み、引数で受け取る。

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.models import User
from app.models.patient_contact import PatientContact
from app.models.sms import PatientWeekNotice
from app.models.visit import Visit
from app.services.sms import changes as sms_changes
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
    _test_mode,
    _visit,
    base,
)

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

API = "/api/v1/sms/messages"
TUE = date(2026, 12, 1)
WED = date(2026, 12, 2)


async def _person(db, code: str, name: str, slots, phone: str = "09000000001"):
    p = await _patient(db, code, name)
    for d, t in slots:
        await _visit(db, p, d, t)
    await _contact(db, p, phone=phone)
    return p


class _Refuse:
    name = "kddi"

    async def send(self, phone, text):
        return SendResult(outcome="failed", error_code="http_400")  # type: ignore[arg-type]


async def _failed_week_message(db, monkeypatch):
    """週のお知らせを作って、受け付けられなかった (failed) ことにする."""
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    with monkeypatch.context() as m:
        m.setattr(sms_notices, "get_provider", lambda _s: _Refuse())
        await sms_notices.send_due_messages()
    msgs = await _messages(db)
    assert all(x.status == "failed" for x in msgs)
    return msgs


async def _plan(client, admin, mid):
    return await client.post(f"{API}/{mid}/resend/preview", headers=_bearer(admin))


async def _resend(client, admin, mid, plan: dict):
    tokens = {pid: it["token"] for it in plan["items"] for pid in it["patient_ids"]}
    body = {"tokens": tokens, "expected_count": plan["totals"]["messages"]}
    return await client.post(f"{API}/{mid}/resend", json=body, headers=_bearer(admin))


@pytest.mark.asyncio
async def test_resend_failed_uses_current_number_and_blocks_double_click(
    client, db, base, monkeypatch
) -> None:
    p = await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)

    # 一覧では［もう一度送る］の印が付く。
    res = await client.get(API, headers=_bearer(base["admin"]))
    assert res.json()["items"][0]["resendable"] is True

    # 番号を合わせる (別の番号へ)。予定も 1 件増える。
    contact = await db.scalar(select(PatientContact).where(PatientContact.patient_id == p.id))
    contact.phone = "09000000002"
    await db.commit()
    await _visit(db, p, WED, time(15, 0))

    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 200, res.text
    plan = res.json()
    assert plan["kind"] == "week" and plan["week_start"] == WEEK.isoformat()
    (item,) = plan["items"]
    assert item["patient_ids"] == [str(p.id)]
    assert item["destinations"][0]["phone_last4"] == "0002"
    assert "12/2(水)15:00" in item["body"]
    assert plan["totals"] == {
        "people": 1,
        "messages": 1,
        "segments": item["segments_est"],
        "yen": item["est_yen"],
    }

    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 200, res.text
    assert res.json()["message_count"] == 1
    msgs = await _messages(db)
    assert len(msgs) == 2
    new = next(m for m in msgs if m.id != failed.id)
    assert new.phone == "09000000002" and new.status == "accepted"
    notice = await db.scalar(select(PatientWeekNotice).execution_options(populate_existing=True))
    assert notice.told_version == 2

    # 二度押し (同じ印でもう一度) → 2 通目は作らない。
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 409
    assert len(await _messages(db)) == 2
    # 後で送ったお知らせが届いている → 開き直しても送らない。
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 409 and "届いています" in res.json()["detail"]


@pytest.mark.asyncio
async def test_resend_in_flight_second_click_is_conflict(client, db, base, monkeypatch) -> None:
    await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)
    plan = (await _plan(client, base["admin"], failed.id)).json()
    # 送る順番の処理を止めておく (応答の後の処理を何もしない)。
    monkeypatch.setattr(sms_notices, "send_due_messages", _noop)
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 200, res.text
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 409
    assert len(await _messages(db)) == 2


async def _noop(**_kw) -> int:
    return 0


@pytest.mark.asyncio
async def test_resend_group_message_goes_to_same_people(
    client, db, base, monkeypatch, _clock
) -> None:
    a = await _person(db, "R-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "R-2", "見本 梨紗", [(WED, time(14, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)
    assert failed.dedupe_key.startswith("weekg:")
    plan = (await _plan(client, base["admin"], failed.id)).json()
    (item,) = plan["items"]
    assert set(item["patient_ids"]) == {str(a.id), str(b.id)}
    assert plan["totals"]["people"] == 2 and plan["totals"]["messages"] == 1
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 200, res.text
    # 同じ番号へは 600 秒あけて送る (前の 1 通を送った時刻から)。
    _clock["now"] = datetime(2026, 11, 25, 1, 10, tzinfo=UTC)
    assert await sms_notices.send_due_messages() == 1
    notices = (
        await db.scalars(select(PatientWeekNotice).execution_options(populate_existing=True))
    ).all()
    assert {n.patient_id for n in notices if n.told_version == 2} == {a.id, b.id}


@pytest.mark.asyncio
async def test_resend_only_for_not_arrived_rows(client, db, base) -> None:
    await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    await sms_notices.send_due_messages()
    (msg,) = await _messages(db)
    assert msg.status == "accepted"
    res = await client.get(API, headers=_bearer(base["admin"]))
    assert res.json()["items"][0]["resendable"] is False
    res = await _plan(client, base["admin"], msg.id)
    assert res.status_code == 409 and "対象ではありません" in res.json()["detail"]


@pytest.mark.asyncio
async def test_resend_expired_and_guards(client, db, base, monkeypatch, _clock) -> None:
    staff = User(email="sms-staff@example.com", password_hash=hash_password("pw"), role="staff")
    db.add(staff)
    await db.commit()
    await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    # 期限 (60 分) を過ぎてから順番の処理が回った → expired。
    _clock["now"] = datetime(2026, 11, 25, 2, 30, tzinfo=UTC)
    await sms_notices.send_due_messages()
    (msg,) = await _messages(db)
    assert msg.status == "skipped" and msg.skip_reason == "expired"

    res = await _plan(client, base["admin"], msg.id)
    assert res.status_code == 200, res.text
    plan = res.json()

    # 送れる時間の外では送らない。
    _clock["now"] = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)  # 21:00 JST
    res = await _resend(client, base["admin"], msg.id, plan)
    assert res.status_code == 422 and "送れるのは" in res.json()["detail"]

    # 管理者でなければ送れない (言葉は画面で合わせる)。
    _clock["now"] = datetime(2026, 11, 25, 2, 30, tzinfo=UTC)
    res = await _resend(client, staff, msg.id, plan)
    assert res.status_code == 403

    # 件数が違えば送らない。
    tokens = {pid: it["token"] for it in plan["items"] for pid in it["patient_ids"]}
    res = await client.post(
        f"{API}/{msg.id}/resend",
        json={"tokens": tokens, "expected_count": 5},
        headers=_bearer(base["admin"]),
    )
    assert res.status_code == 409
    assert len(await _messages(db)) == 1


# ---------------------------------------------------------------------------
# 変更のお知らせ: 受け付けられた後に届かなかった 1 通 (お伝えした内容が替わった後)
# ---------------------------------------------------------------------------


async def _week_told(db):
    """週のお知らせを送って、受け付けられた (お伝えした内容 = 版 1) ことにする."""
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()
    await sms_notices.send_due_messages()


async def _change_accepted_then_failed(db, _clock):
    """変更のお知らせを送って受け付けられた後、届かなかった (failed) と分かったことにする."""
    _clock["now"] = LATER
    pendings = await sms_changes.compute_pending(db, LATER)
    views = await sms_changes.build_pending_views(db, pendings, LATER)
    await sms_changes.create_change_batch(db, views=views, user_id=None, now=LATER)
    await db.commit()
    await sms_notices.send_due_messages()
    msg = next(m for m in await _messages(db) if m.kind == "change")
    assert msg.status == "accepted"
    notice = await db.scalar(select(PatientWeekNotice).execution_options(populate_existing=True))
    assert notice.told_version == msg.notice_version == 2
    # 届かなかった (届いたかの知らせで failed)。お伝えした内容は版 2 のまま。
    msg.status = "failed"
    await db.commit()
    return msg


#: 同じ番号へは 600 秒あけて送るので、変更のお知らせは 11 分後に送る (10:11 JST)。
LATER = datetime(2026, 11, 25, 1, 11, tzinfo=UTC)
#: もう一度送るのは、さらに 11 分後 (10:22 JST)。
AGAIN = datetime(2026, 11, 25, 1, 22, tzinfo=UTC)


@pytest.mark.asyncio
async def test_resend_change_accepted_then_failed(client, db, base, _clock) -> None:
    p = await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    await _week_told(db)
    visit = await db.scalar(select(Visit).where(Visit.patient_id == p.id))
    visit.start_time = time(13, 0)
    visit.end_time = time(14, 0)
    await db.commit()
    failed = await _change_accepted_then_failed(db, _clock)
    # お伝えした内容は替わっているので、お知らせ待ちには出ない。
    assert await sms_changes.compute_pending(db, LATER) == []

    _clock["now"] = AGAIN
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 200, res.text
    plan = res.json()
    assert plan["kind"] == "change"
    (item,) = plan["items"]
    assert item["patient_ids"] == [str(p.id)]
    assert item["body"] == failed.body  # 届かなかった版と同じ変更 (10:00 → 13:00)。
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 200, res.text
    msgs = [m for m in await _messages(db) if m.kind == "change"]
    assert len(msgs) == 2
    new = next(m for m in msgs if m.id != failed.id)
    assert new.status == "accepted" and new.body == failed.body and new.notice_version == 3
    notice = await db.scalar(select(PatientWeekNotice).execution_options(populate_existing=True))
    assert notice.told_version == 3
    assert notice.visits == [{"date": TUE.isoformat(), "start": "13:00"}]

    # 二度押し → 2 通目は作らない。
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 409
    assert len([m for m in await _messages(db) if m.kind == "change"]) == 2


@pytest.mark.asyncio
async def test_resend_change_blocked_when_schedule_changed_again(client, db, base, _clock) -> None:
    p = await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    await _week_told(db)
    visit = await db.scalar(select(Visit).where(Visit.patient_id == p.id))
    visit.start_time = time(13, 0)
    visit.end_time = time(14, 0)
    await db.commit()
    failed = await _change_accepted_then_failed(db, _clock)
    # その後に予定がまた変わった → 前の文面 (13:00) は送らない。
    await _visit(db, p, WED, time(15, 0))
    _clock["now"] = AGAIN
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert "また変わりました" in detail and "［変更のお知らせ］" in detail
    assert len([m for m in await _messages(db) if m.kind == "change"]) == 1


# ---------------------------------------------------------------------------
# まとめた 1 通: 一覧に行が無くなった方を飛ばす
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resend_group_skips_member_without_row(client, db, base, monkeypatch) -> None:
    a = await _person(db, "R-1", "見本 英子", [(TUE, time(10, 0))])
    b = await _person(db, "R-2", "見本 梨紗", [(WED, time(14, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)
    assert failed.dedupe_key.startswith("weekg:")
    # 梨紗様は稼働中でなくなった (一覧に行が無い) → 英子様だけの、ふつうの 1 名の文面で送る。
    b.status = "inactive"
    await db.commit()
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 200, res.text
    plan = res.json()
    (item,) = plan["items"]
    assert item["patient_ids"] == [str(a.id)]
    assert "梨紗" not in item["body"] and "12/1(火)10:00" in item["body"]
    assert plan["totals"]["people"] == 1 and plan["totals"]["messages"] == 1
    res = await _resend(client, base["admin"], failed.id, plan)
    assert res.status_code == 200, res.text


@pytest.mark.asyncio
async def test_resend_group_nobody_left(client, db, base, monkeypatch) -> None:
    await _person(db, "R-1", "見本 英子", [(TUE, time(10, 0))])
    await _person(db, "R-2", "見本 梨紗", [(WED, time(14, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)
    # お二人とも、この週の訪問が取消になった。
    for v in (await db.scalars(select(Visit))).all():
        v.status = "cancelled"
    await db.commit()
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 422
    assert "どなたにも" in res.json()["detail"]


@pytest.mark.asyncio
async def test_resend_single_inactive_reason(client, db, base, monkeypatch) -> None:
    p = await _person(db, "R-1", "見本 一郎", [(TUE, time(10, 0))])
    (failed,) = await _failed_week_message(db, monkeypatch)
    p.status = "inactive"
    await db.commit()
    res = await _plan(client, base["admin"], failed.id)
    assert res.status_code == 422 and "稼働中ではありません" in res.json()["detail"]
