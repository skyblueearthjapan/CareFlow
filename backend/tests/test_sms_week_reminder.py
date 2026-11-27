"""「来週のお知らせがまだ送られていません」のベル (golive 設計 §3-2 E) の試験.

* 変更の検知の cron (5 分おき) の中で見る。既定は毎週金曜 15:00 (日本時間)。
* 決めた時刻より前・設定が空・送る方がいない ときは出さない。同じ週には 1 回だけ。
* ベルは週の画面の［週のお知らせ］(来週) を開く。

お名前・番号・事業所はすべて見本。
"""

# ruff: noqa: F811 — fixture (base・_clock・_env) を試験の部品から読み込み、引数で受け取る。

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.notification import Notification
from app.services.sms import changes as sms_changes
from app.services.sms import notices as sms_notices
from tests.test_sms_changes import (  # noqa: F401 — 試験の部品 (fixture も読み込む)
    API,
    _clock,
    _contact,
    _env,
    _patient,
    _visit,
    base,
)

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

# 2026-11-27 (金) 15:05 JST = 06:05 UTC。来週の月曜は 11/30。
FRI_1505 = datetime(2026, 11, 27, 6, 5, tzinfo=UTC)
FRI_1455 = datetime(2026, 11, 27, 5, 55, tzinfo=UTC)
TARGET = date(2026, 11, 30)


async def _bells(db) -> list[Notification]:
    return list(
        (
            await db.scalars(
                select(Notification).where(Notification.type == sms_changes.NOTIFY_WEEK_REMINDER)
            )
        ).all()
    )


async def _someone_to_send(db, code: str = "W-1"):
    p = await _patient(db, code, "見本 一郎")
    await _visit(db, p, date(2026, 12, 1), time(10))
    await _contact(db, p)
    return p


def test_parse_and_window() -> None:
    assert sms_changes.parse_week_reminder("fri 15:00") == (4, time(15, 0))
    assert sms_changes.parse_week_reminder("Friday 9:30") == (4, time(9, 30))
    assert sms_changes.parse_week_reminder("") is None
    assert sms_changes.parse_week_reminder("xyz 15:00") is None
    assert sms_changes.week_reminder_window(FRI_1455, "fri 15:00") is None
    trigger, target = sms_changes.week_reminder_window(FRI_1505, "fri 15:00")
    assert target == TARGET and trigger.hour == 15
    # 土曜・日曜もその週のうち (cron が止まっていても後で出す)。月曜 0 時からは次の回。
    sun = datetime(2026, 11, 29, 14, 0, tzinfo=UTC)  # 11/29 23:00 JST
    assert sms_changes.week_reminder_window(sun, "fri 15:00")[1] == TARGET
    mon = datetime(2026, 11, 29, 15, 1, tzinfo=UTC)  # 11/30 0:01 JST
    assert sms_changes.week_reminder_window(mon, "fri 15:00") is None


@pytest.mark.asyncio
async def test_bell_once_per_week_after_the_time(client, db, base, _clock) -> None:
    await _someone_to_send(db)
    await _someone_to_send(db, "W-2")

    # 15:00 より前は出さない。
    _clock["now"] = FRI_1455
    res = await client.post(f"{API}/changes/detect/run", headers=base["h"])
    assert res.status_code == 200, res.text
    assert res.json()["week_reminder"] == 0
    assert await _bells(db) == []

    _clock["now"] = FRI_1505
    res = await client.post(f"{API}/changes/detect/run", headers=base["h"])
    assert res.json()["week_reminder"] == 1
    (bell,) = await _bells(db)
    assert bell.title == "来週のお知らせがまだ送られていません（2 名）"
    assert bell.user_id == base["admin_id"]
    assert bell.data["href"] == (
        "/schedule?unit=staff&day=week&view=timeline&week=2026-11-30&sms=week"
    )

    # 5 分後の回では出さない (同じ週には 1 回だけ)。
    _clock["now"] = datetime(2026, 11, 27, 6, 10, tzinfo=UTC)
    res = await client.post(f"{API}/changes/detect/run", headers=base["h"])
    assert res.json()["week_reminder"] == 0
    assert len(await _bells(db)) == 1


@pytest.mark.asyncio
async def test_no_bell_when_everyone_was_sent_or_setting_empty(
    client, db, base, _clock, monkeypatch
) -> None:
    await _someone_to_send(db)
    _clock["now"] = FRI_1505

    # 設定が空なら出さない。
    monkeypatch.setattr(get_settings(), "sms_week_reminder", "")
    assert await sms_changes.remind_week_notice(db, FRI_1505) == 0

    # 送り終えていれば出さない。
    monkeypatch.setattr(get_settings(), "sms_week_reminder", "fri 15:00")
    pv = await sms_notices.build_week_preview(db, TARGET, FRI_1505)
    await sms_notices.create_week_batch(
        db, preview=pv, rows=pv.sendable, user_id=None, now=FRI_1505
    )
    await db.commit()
    await sms_notices.send_due_messages()
    assert await sms_changes.remind_week_notice(db, FRI_1505) == 0
    assert await _bells(db) == []
