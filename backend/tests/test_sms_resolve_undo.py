"""変更のお知らせの「済みにする」を、その日のうちは元に戻せる (golive 設計 §3-2 C) の試験.

* 今日済みにしたものの一覧に出る・元に戻すと「お知らせ待ち」に戻る (前にお伝えした内容へ)。
* 翌日 (日本時間) は一覧に出ず、元に戻せない。
* 元に戻した版は月のまとめの「お電話で」に数えない。

お名前・番号・事業所はすべて見本。
"""

# ruff: noqa: F811 — fixture (base・_clock・_env) を試験の部品から読み込み、引数で受け取る。

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app.models.sms import PatientNoticeEvent, PatientWeekNotice
from tests.test_sms_changes import (  # noqa: F401 — 試験の部品 (fixture も読み込む)
    API,
    NOW,
    WEEK,
    _clock,
    _contact,
    _env,
    _patient,
    _pending,
    _told,
    base,
)

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

UNDO = f"{API}/changes/resolve/undo"
TODAY_LIST = f"{API}/changes/resolved-today"


async def _told_with_event(db, p, slots):
    """お伝えした内容と、その版の記録 (SMS で受け付けられた)."""
    n = await _told(db, p, WEEK, slots)
    db.add(
        PatientNoticeEvent(
            notice_id=n.id,
            patient_id=p.id,
            week_start=WEEK,
            version=1,
            kind="week",
            channel="sms",
            visits=n.visits,
            told_at=NOW - timedelta(days=1),
        )
    )
    await db.commit()
    return n


async def _resolve(client, base, p) -> dict:
    (row,) = (await client.get(f"{API}/changes/pending", headers=base["h"])).json()["items"]
    res = await client.post(
        f"{API}/changes/resolve",
        json={
            "patient_id": str(p.id),
            "week_start": WEEK.isoformat(),
            "channel": "phone",
            "reason": "phoned",
            "change_token": row["change_token"],
        },
        headers=base["h"],
    )
    assert res.status_code == 200, res.text
    return row


@pytest.mark.asyncio
async def test_undo_same_day_returns_to_pending(client, db, base) -> None:
    p = await _patient(db, "U-1", "見本 一郎")
    notice = await _told_with_event(db, p, [(date(2026, 12, 3), time(14))])
    await _contact(db, p)
    row = await _resolve(client, base, p)
    db.expire_all()
    assert await _pending(db) == []

    res = await client.get(TODAY_LIST, headers=base["h"])
    assert res.status_code == 200, res.text
    (item,) = res.json()["items"]
    assert item["patient_id"] == str(p.id) and item["version"] == 2
    assert item["channel"] == "phone" and item["channel_label"] == "お電話"
    assert item["reason_label"] == "お電話でお伝えした"

    body = {"patient_id": str(p.id), "week_start": WEEK.isoformat(), "version": 2}
    res = await client.post(UNDO, json=body, headers=base["h"])
    assert res.status_code == 200, res.text

    db.expire_all()
    await db.refresh(notice)
    assert notice.told_version == 1 and notice.last_channel == "sms"
    assert notice.visits == [{"date": "2026-12-03", "start": "14:00"}]
    assert notice.told_via == "kddi"
    (pending,) = await _pending(db)
    assert pending.notice.patient_id == p.id
    # 気づいた時刻は済ませる前のまま。
    again = (await client.get(f"{API}/changes/pending", headers=base["h"])).json()["items"]
    assert again[0]["detected_at"] == row["detected_at"]
    ev = await db.scalar(select(PatientNoticeEvent).where(PatientNoticeEvent.version == 2))
    assert ev.told_at is None  # お伝えしなかった版 (月のまとめに数えない)。

    # 一覧から消え、もう一度は戻せない。
    assert (await client.get(TODAY_LIST, headers=base["h"])).json()["items"] == []
    res = await client.post(UNDO, json=body, headers=base["h"])
    assert res.status_code == 409
    # 月のまとめの「お電話で」にも数えない。
    res = await client.get(f"{API}/patients/summary?month=2026-11", headers=base["h"])
    assert all(i["told_by_phone"] == 0 for i in res.json()["items"])


@pytest.mark.asyncio
async def test_undo_not_after_the_day_ends(client, db, base, _clock) -> None:
    p = await _patient(db, "U-1", "見本 一郎")
    await _told_with_event(db, p, [(date(2026, 12, 3), time(14))])
    await _contact(db, p)
    await _resolve(client, base, p)
    # 翌日 0:05 (日本時間) = 11/25 15:05 UTC。
    _clock["now"] = datetime(2026, 11, 25, 15, 5, tzinfo=UTC)
    assert (await client.get(TODAY_LIST, headers=base["h"])).json()["items"] == []
    res = await client.post(
        UNDO,
        json={"patient_id": str(p.id), "week_start": WEEK.isoformat(), "version": 2},
        headers=base["h"],
    )
    assert res.status_code == 409 and "元に戻せません" in res.json()["detail"]
    notice = await db.scalar(select(PatientWeekNotice).execution_options(populate_existing=True))
    assert notice.told_version == 2 and notice.last_channel == "phone"


@pytest.mark.asyncio
async def test_undo_works_early_morning_jst(client, db, base, _clock) -> None:
    """日本時間の 0〜9 時 (UTC ではまだ前の日) に済ませたものも、その日のうちは戻せる.

    DB とは UTC で比べる (SQLite は時差を落として持つ・PostgreSQL と同じ結果にする)。
    """
    # 11/26 8:00 JST = 11/25 23:00 UTC。
    _clock["now"] = datetime(2026, 11, 25, 23, 0, tzinfo=UTC)
    p = await _patient(db, "U-1", "見本 一郎")
    await _told_with_event(db, p, [(date(2026, 12, 3), time(14))])
    await _contact(db, p)
    await _resolve(client, base, p)
    (item,) = (await client.get(TODAY_LIST, headers=base["h"])).json()["items"]
    assert item["patient_id"] == str(p.id) and item["version"] == 2
    # 同じ日の 9:30 JST (UTC では日が替わった後) でも、まだ今日の分なので戻せる。
    _clock["now"] = datetime(2026, 11, 26, 0, 30, tzinfo=UTC)  # 9:30 JST
    res = await client.post(
        UNDO,
        json={"patient_id": str(p.id), "week_start": WEEK.isoformat(), "version": 2},
        headers=base["h"],
    )
    assert res.status_code == 200, res.text
