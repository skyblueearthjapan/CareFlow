"""元の予定の控え (職員ごとのキャンセル率の段階 1) と migration 0115 の試験.

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2・§7。
お名前・番号・事業所はすべて見本。外へは送らない (窓口は mock か、差し替えた偽の kddi)。
"""

# ruff: noqa: I001
from __future__ import annotations

import importlib.util
import sys
import uuid
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, update

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.models import Office, Patient, Staff, User
from app.models.accompaniment import Accompaniment
from app.models.business_profile import BusinessProfile
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.notification import Notification
from app.models.patient_contact import PatientContact
from app.models.sms import PatientWeekNotice, SmsMessage
from app.models.visit import Visit
from app.models.week_baseline import WeekBaseline, WeekBaselineVisit
from app.services import week_baseline
from app.services.kaipoke.csv_builder import HEADER
from app.services.sms import notices as sms_notices
from app.services.sms.provider import SendResult

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT / "scripts"))

from backfill_week_baseline_from_csv import run as run_backfill  # noqa: E402

# 2026-11-25 (水) 10:00 JST = 01:00 UTC。来週の月曜は 11/30。
NOW = datetime(2026, 11, 25, 1, 0, tzinfo=UTC)
WEEK = date(2026, 11, 30)
ALLOW = "09000000001,09000000002,09000000003"

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

#: 本当の境 (控えの仕組みを入れる前に送った最後の週)。試験では既定で WEEK を新しい週にする。
REAL_LEGACY_LAST_WEEK = week_baseline.LEGACY_LAST_WEEK


@pytest.fixture(autouse=True)
def _new_week(monkeypatch):
    """WEEK (11/30) を、控えの仕組みを入れた後の週として扱う (前の週の試験は個別に戻す)."""
    monkeypatch.setattr(week_baseline, "LEGACY_LAST_WEEK", date(2026, 11, 23))


@pytest.fixture
def legacy_week(monkeypatch):
    monkeypatch.setattr(week_baseline, "LEGACY_LAST_WEEK", WEEK)


def test_legacy_last_week_is_the_week_of_12_14() -> None:
    assert REAL_LEGACY_LAST_WEEK == date(2026, 12, 14)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(sms_notices, "_now", lambda: NOW)
    monkeypatch.setattr(sms_notices, "SEND_INTERVAL_SECONDS", 0)


@pytest.fixture(autouse=True)
def _test_mode(monkeypatch):
    monkeypatch.setenv("SMS_SEND_MODE", "test")
    monkeypatch.setenv("SMS_TEST_ALLOWLIST", ALLOW)


class FakeKddi:
    """本番の窓口の代わり (外へは送らない)."""

    name = "kddi"
    configured = True

    async def send(self, phone, text):
        return SendResult(outcome="accepted", msg_id=f"k-{uuid.uuid4().hex}", status_raw="sent")


@pytest.fixture
def live_kddi(monkeypatch):
    monkeypatch.setattr(get_settings(), "sms_send_mode", "live")
    monkeypatch.setattr(sms_notices, "get_provider", lambda _s: FakeKddi())
    monkeypatch.setattr(sms_notices, "provider_config_error", lambda _s: False)


@pytest_asyncio.fixture
async def base(db):
    office = Office(name="見本拠点", short_label="見", code="blof")
    db.add(office)
    db.add(
        BusinessProfile(
            is_singleton=True, station_name="見本ステーション", contact_tel="000-000-0000"
        )
    )
    await db.flush()
    staff = {
        k: Staff(name=f"見本　職員{k}", role="staff", primary_office_id=office.id) for k in "ABT"
    }
    staff["T"].is_trainee = True
    db.add_all(staff.values())
    await db.commit()
    return {"office": office, "staff": staff}


async def _patient(db, code: str, name: str, *, status: str = "active") -> Patient:
    p = Patient(code=code, name=name, status=status, special_week_active=[])
    db.add(p)
    await db.commit()
    return p


async def _visit(db, patient, d: date, t: time, **kw) -> Visit:
    v = Visit(
        patient_id=patient.id,
        visit_date=d,
        start_time=t,
        end_time=time(t.hour + 1, t.minute),
        type="regular",
        status=kw.pop("status", "planned"),
        **kw,
    )
    db.add(v)
    await db.commit()
    return v


async def _contact(db, patient, phone: str) -> None:
    db.add(
        PatientContact(
            patient_id=patient.id,
            sort_order=0,
            relation="self",
            phone=phone,
            phone_kind="mobile",
            is_notify_target=True,
            notify_channel="sms",
            consent_status="confirmed",
        )
    )
    await db.commit()


async def _week_setup(db, base) -> dict:
    """SMS の方 2 名・SMS の無い方 1 名・控えに入れない訪問 (取消・削除・予定外・週の外)."""
    s = base["staff"]
    p1 = await _patient(db, "B-1", "見本 一郎")
    p2 = await _patient(db, "B-2", "見本 二郎")
    p3 = await _patient(db, "B-3", "見本 三郎")  # 連絡先なし (SMS は送らない)
    await _contact(db, p1, "09000000001")
    await _contact(db, p2, "09000000002")
    v1 = await _visit(
        db,
        p1,
        date(2026, 12, 1),
        time(10, 0),
        primary_staff_id=s["A"].id,
        secondary_staff_id=s["B"].id,
    )
    v2 = await _visit(db, p2, date(2026, 12, 2), time(11, 0), primary_staff_id=s["B"].id)
    v3 = await _visit(db, p3, date(2026, 12, 6), time(9, 30), primary_staff_id=s["A"].id)
    db.add(
        Accompaniment(
            accompanying_staff_id=s["T"].id,
            target_type="visit",
            visit_id=v2.id,
            source="manual",
            kind="trainee",
        )
    )
    await _visit(db, p1, date(2026, 12, 3), time(10, 0), status="cancelled")
    await _visit(db, p2, date(2026, 12, 3), time(14, 0), deleted_at=NOW)
    await _visit(db, p3, date(2026, 12, 4), time(15, 0), is_unplanned=True)
    await _visit(db, p1, date(2026, 12, 7), time(10, 0))  # 次の週
    await db.commit()
    return {"p1": p1, "p2": p2, "p3": p3, "v1": v1, "v2": v2, "v3": v3}


async def _queue_week(db) -> None:
    pv = await sms_notices.build_week_preview(db, WEEK, NOW)
    assert pv.sendable
    await sms_notices.create_week_batch(db, preview=pv, rows=pv.sendable, user_id=None, now=NOW)
    await db.commit()


async def _headers(db) -> list[WeekBaseline]:
    return list(
        (await db.scalars(select(WeekBaseline).execution_options(populate_existing=True))).all()
    )


async def _rows(db, header: WeekBaseline) -> list[WeekBaselineVisit]:
    return list(
        (
            await db.scalars(
                select(WeekBaselineVisit)
                .where(WeekBaselineVisit.baseline_id == header.id)
                .order_by(WeekBaselineVisit.visit_date)
            )
        ).all()
    )


# ---------------------------------------------------------------------------
# 最初の送信で控える
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_live_send_snapshots_whole_week_once(db, base, live_kddi) -> None:
    w = await _week_setup(db, base)
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2

    msgs = list((await db.scalars(select(SmsMessage))).all())
    assert {m.status for m in msgs} == {"accepted"} and {m.provider for m in msgs} == {"kddi"}
    (header,) = await _headers(db)
    assert header.week_start == WEEK and header.trigger_kind == "sms_first_send"
    assert header.source_ref == str(msgs[0].batch_id)
    assert sms_notices.aware(header.taken_at) == NOW
    rows = await _rows(db, header)
    # SMS の無い方 (p3) も入る。取消・削除・予定外・次の週は入らない。
    assert header.visit_count == 3
    assert [r.visit_id for r in rows] == [w["v1"].id, w["v2"].id, w["v3"].id]
    assert {r.patient_id for r in rows} == {w["p1"].id, w["p2"].id, w["p3"].id}
    s = base["staff"]
    r1, r2, _ = rows
    assert (r1.primary_staff_id, r1.secondary_staff_id) == (s["A"].id, s["B"].id)
    assert (r1.primary_staff_name, r1.secondary_staff_name) == (s["A"].name, s["B"].name)
    assert r1.start_time == time(10, 0) and r1.end_time == time(11, 0)
    assert (r2.companion_staff_id, r2.companion_kind) == (s["T"].id, "trainee")
    assert r1.companion_staff_id is None and r1.patient_name is None

    # 2 回目の送信 (別の batch) では控えを替えない。
    await _visit(db, w["p3"], date(2026, 12, 5), time(13, 0))
    again = await week_baseline.snapshot_on_week_send(
        db,
        kind="week",
        week_start=WEEK,
        message_id=None,
        batch_id=uuid.uuid4(),
        provider_name="kddi",
        live=True,
        now=NOW,
    )
    await db.commit()
    assert again is None
    (header,) = await _headers(db)
    assert header.visit_count == 3 and len(await _rows(db, header)) == 3


@pytest.mark.asyncio
async def test_mock_send_does_not_snapshot(db, base) -> None:
    await _week_setup(db, base)
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2
    msgs = list((await db.scalars(select(SmsMessage))).all())
    assert {m.status for m in msgs} == {"accepted"} and {m.provider for m in msgs} == {"mock"}
    assert await _headers(db) == []


@pytest.mark.asyncio
async def test_test_mode_kddi_send_does_not_snapshot(db, base, monkeypatch) -> None:
    """試しの状態 (test・一覧の番号だけ) で本番の窓口へ送っても数えない."""
    await _week_setup(db, base)
    monkeypatch.setattr(sms_notices, "get_provider", lambda _s: FakeKddi())
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2
    msgs = list((await db.scalars(select(SmsMessage))).all())
    assert {m.provider for m in msgs} == {"kddi"} and {m.status for m in msgs} == {"accepted"}
    assert await _headers(db) == []

    # 後の本番の送信では、試しの送信の記録があっても控える (前に本番の窓口で受け付けた
    # 記録があるので、遅れて控えた ``sms_send_missed``)。
    out = await _live_send(db)
    await db.commit()
    assert out is not None and out.trigger_kind == "sms_send_missed"
    (header,) = await _headers(db)
    assert header.visit_count == 3


async def _live_send(db, *, week: date = WEEK, message_id: uuid.UUID | None = None):
    """本番の週のお知らせ 1 通が受け付けられた形で、控えの合図を呼ぶ."""
    return await week_baseline.snapshot_on_week_send(
        db,
        kind="week",
        week_start=week,
        message_id=message_id,
        batch_id=uuid.uuid4(),
        provider_name="kddi",
        live=True,
        now=NOW,
    )


@pytest.mark.asyncio
async def test_change_notice_does_not_snapshot(db, base, live_kddi) -> None:
    await _week_setup(db, base)
    await _queue_week(db)
    await db.execute(update(SmsMessage).values(kind="change"))
    await db.commit()
    await sms_notices.send_due_messages()
    assert await _headers(db) == []
    assert not week_baseline.counts_as_first_send("change", "kddi", True)
    assert week_baseline.counts_as_first_send("week", "kddi", True)
    assert not week_baseline.counts_as_first_send("week", "mock", True)
    assert not week_baseline.counts_as_first_send("week", "kddi", False)


async def _accepted_message(db, *, provider: str, week: date = WEEK) -> SmsMessage:
    """前に受け付けた週のお知らせ 1 通 (控えの仕組みを入れる前の送信の形)."""
    from app.models.sms import SmsBatch

    batch = SmsBatch(id=uuid.uuid4(), kind="week", week_start=week, created_at=NOW)
    db.add(batch)
    await db.flush()
    msg = SmsMessage(
        batch_id=batch.id,
        kind="week",
        week_start=week,
        dedupe_key=f"old:{uuid.uuid4()}",
        status="delivered",
        provider=provider,
        accepted_at=NOW,
    )
    db.add(msg)
    await db.commit()
    return msg


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_week")
async def test_week_sent_before_baselines_is_not_snapshotted_later(db, base, live_kddi) -> None:
    """控えの仕組みを入れる前に本番で送った週は、後の送り直しで控えない (12/14 の週の形)."""
    await _week_setup(db, base)
    await _accepted_message(db, provider="kddi")
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2
    assert await _headers(db) == []
    # 月曜の手当ても「お知らせなし」と取り違えない。
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    assert out == {"skipped": "sent_without_baseline", "week_start": "2026-11-30"}
    assert await _headers(db) == []


@pytest.mark.asyncio
async def test_new_week_earlier_kddi_send_does_not_block_snapshot(db, base, live_kddi) -> None:
    """控えの仕組みを入れた後の週は、前の本番の窓口の送信の記録があっても控える.

    最初の送信ではないので、種類は ``sms_send_missed`` (遅れて控えた)。
    """
    await _week_setup(db, base)
    await _accepted_message(db, provider="kddi")
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2
    (header,) = await _headers(db)
    assert header.trigger_kind == "sms_send_missed" and header.visit_count == 3


@pytest.mark.asyncio
async def test_non_monday_week_start_is_skipped(db, base) -> None:
    await _week_setup(db, base)
    assert await _live_send(db, week=date(2026, 12, 1)) is None
    assert await _headers(db) == []


@pytest.mark.asyncio
async def test_earlier_mock_send_does_not_block_first_real_send(db, base, live_kddi) -> None:
    """mock の記録 (12/7 の週の 11/17 の試しの形) があっても、本番の最初の送信で控える."""
    await _week_setup(db, base)
    await _accepted_message(db, provider="mock")
    await _queue_week(db)
    assert await sms_notices.send_due_messages() == 2
    (header,) = await _headers(db)
    assert header.trigger_kind == "sms_first_send" and header.visit_count == 3


def _misses_once(real):
    """最初の確かめだけ「無い」と答える (確かめた後に別の回が先に作った形)."""
    calls = {"n": 0}

    async def fake(*a, **kw):
        calls["n"] += 1
        return False if calls["n"] == 1 else await real(*a, **kw)

    return fake


async def _integrity_boom(*_a, **_kw):
    raise sa.exc.IntegrityError("INSERT", {}, Exception("not unique: something else"))


async def _bells(db) -> list[Notification]:
    return list(
        (
            await db.scalars(
                select(Notification)
                .where(Notification.type == week_baseline.NOTIFY_SNAPSHOT_FAILED)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


@pytest.mark.asyncio
async def test_snapshot_failure_does_not_break_send(db, base, live_kddi, monkeypatch) -> None:
    """控えに失敗しても送信は続き、ベルは週に 1 回だけ。次の本番の送信で控える."""
    await _week_setup(db, base)
    admin = User(email="bl-bell@example.com", password_hash=hash_password("pw"), role="admin")
    db.add(admin)
    await db.commit()
    await _queue_week(db)

    real = week_baseline.snapshot_week

    async def boom(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(week_baseline, "snapshot_week", boom)
    assert await sms_notices.send_due_messages() == 2
    msgs = list(
        (await db.scalars(select(SmsMessage).execution_options(populate_existing=True))).all()
    )
    assert {m.status for m in msgs} == {"accepted"}
    notices = list(
        (
            await db.scalars(select(PatientWeekNotice).execution_options(populate_existing=True))
        ).all()
    )
    assert {n.told_version for n in notices} == {1}
    assert await _headers(db) == []
    # 2 通とも失敗したが、ベルは管理者 1 人に 1 つだけ。
    (bell,) = await _bells(db)
    assert bell.user_id == admin.id and "11/30" in bell.title

    # 次の本番の送信 (失敗が直った後) で控える (遅れて控えた ``sms_send_missed``)。
    # ベルは増えない。
    monkeypatch.setattr(week_baseline, "snapshot_week", real)
    out = await _live_send(db, message_id=msgs[0].id)
    await db.commit()
    assert out is not None and out.trigger_kind == "sms_send_missed"
    (header,) = await _headers(db)
    assert header.visit_count == 3
    assert len(await _bells(db)) == 1


@pytest.mark.asyncio
async def test_send_path_unique_violation_is_not_a_failure(db, base, monkeypatch) -> None:
    """同じ週の控えを別の回が先に作っていた (UNIQUE の違反) ときは、ベルを出さない."""
    await _week_setup(db, base)
    db.add(User(email="bl-u@example.com", password_hash=hash_password("pw"), role="admin"))
    await db.commit()
    assert await _live_send(db) is not None
    await db.commit()

    monkeypatch.setattr(
        week_baseline, "baseline_exists", _misses_once(week_baseline.baseline_exists)
    )
    assert await _live_send(db) is None
    await db.commit()
    assert len(await _headers(db)) == 1
    assert await _bells(db) == []


@pytest.mark.asyncio
async def test_send_path_integrity_error_without_baseline_is_a_failure(
    db, base, monkeypatch
) -> None:
    """UNIQUE 以外の違反などで控えが無いままなら、失敗として log とベル (週に 1 回)."""
    await _week_setup(db, base)
    db.add(User(email="bl-ie@example.com", password_hash=hash_password("pw"), role="admin"))
    await db.commit()
    monkeypatch.setattr(week_baseline, "snapshot_week", _integrity_boom)
    assert await _live_send(db) is None
    assert await _live_send(db) is None
    await db.commit()
    assert await _headers(db) == []
    (bell,) = await _bells(db)
    assert "11/30" in bell.title


@pytest.mark.asyncio
async def test_first_send_of_week_is_first_send_even_after_mock(db, base) -> None:
    """その週の最初の本番の窓口の送信 (自分の 1 通だけ) なら ``sms_first_send``."""
    await _week_setup(db, base)
    await _accepted_message(db, provider="mock")
    own = await _accepted_message(db, provider="kddi")
    out = await _live_send(db, message_id=own.id)
    await db.commit()
    assert out is not None and out.trigger_kind == "sms_first_send"


@pytest.mark.asyncio
async def test_snapshot_failure_inside_savepoint_keeps_outer_work(db, base) -> None:
    """控えの途中で失敗しても、savepoint だけが戻り、同じ transaction の前の変更は残る."""
    w = await _week_setup(db, base)
    w["p1"].name = "見本 一郎（変更）"

    real = week_baseline.snapshot_week

    async def half_then_boom(session, week_start, **kw):
        await real(session, week_start, **kw)
        raise RuntimeError("boom after flush")

    week_baseline_snapshot = week_baseline.snapshot_week
    week_baseline.snapshot_week = half_then_boom  # type: ignore[assignment]
    try:
        out = await week_baseline.snapshot_on_week_send(
            db,
            kind="week",
            week_start=WEEK,
            message_id=None,
            batch_id=None,
            provider_name="kddi",
            live=True,
            now=NOW,
        )
    finally:
        week_baseline.snapshot_week = week_baseline_snapshot  # type: ignore[assignment]
    await db.commit()
    assert out is None
    assert await _headers(db) == []
    assert list((await db.scalars(select(WeekBaselineVisit))).all()) == []
    p1 = await db.get(Patient, w["p1"].id, populate_existing=True)
    assert p1.name == "見本 一郎（変更）"


# ---------------------------------------------------------------------------
# 月曜 0:00 の手当て
# ---------------------------------------------------------------------------

# 2026-11-30 (月) 00:01 JST = 11-29 15:01 UTC。
MONDAY = datetime(2026, 11, 29, 15, 1, tzinfo=UTC)


@pytest.mark.asyncio
async def test_monday_fallback_creates_once(db, base) -> None:
    await _week_setup(db, base)
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    await db.commit()
    assert out == {
        "created": True,
        "week_start": "2026-11-30",
        "trigger_kind": "no_sms_monday",
        "visits": 3,
    }
    (header,) = await _headers(db)
    assert header.trigger_kind == "no_sms_monday" and header.source_ref is None
    assert sms_notices.aware(header.taken_at) == MONDAY

    out = await week_baseline.run_monday_fallback(db, MONDAY)
    assert out == {"skipped": "exists", "week_start": "2026-11-30"}
    # 日本時間の日曜 23:59 (= 前の週) と火曜は何もしない。
    sunday = datetime(2026, 11, 29, 14, 59, tzinfo=UTC)
    assert (await week_baseline.run_monday_fallback(db, sunday))["skipped"] == "not_monday"
    tuesday = datetime(2026, 11, 30, 15, 1, tzinfo=UTC)
    assert (await week_baseline.run_monday_fallback(db, tuesday))["skipped"] == "not_monday"
    assert len(await _headers(db)) == 1


@pytest.mark.asyncio
async def test_monday_fallback_runs_any_time_on_monday(db, base) -> None:
    await _week_setup(db, base)
    late = datetime(2026, 11, 30, 14, 59, tzinfo=UTC)  # 月曜 23:59 JST
    out = await week_baseline.run_monday_fallback(db, late)
    await db.commit()
    assert out["created"] is True
    (header,) = await _headers(db)
    assert sms_notices.aware(header.taken_at) == late


@pytest.mark.asyncio
async def test_monday_fallback_send_missed_on_new_week(db, base) -> None:
    """新しい週で、本番の窓口で送ったのに控えが無い → 月曜に ``sms_send_missed`` で控える."""
    await _week_setup(db, base)
    await _accepted_message(db, provider="kddi")
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    await db.commit()
    assert out["created"] is True and out["trigger_kind"] == "sms_send_missed"
    (header,) = await _headers(db)
    assert header.trigger_kind == "sms_send_missed" and header.visit_count == 3


@pytest.mark.asyncio
async def test_monday_fallback_manual_week_start(db, base) -> None:
    """cron を逃した週を、後から week_start を指定して控える (控えの時刻は流した時刻)."""
    await _week_setup(db, base)
    wednesday = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
    assert (await week_baseline.run_monday_fallback(db, wednesday))["skipped"] == "not_monday"
    out = await week_baseline.run_monday_fallback(db, wednesday, week_start=WEEK)
    await db.commit()
    assert out["created"] is True and out["trigger_kind"] == "no_sms_monday"
    (header,) = await _headers(db)
    assert sms_notices.aware(header.taken_at) == wednesday
    again = await week_baseline.run_monday_fallback(db, wednesday, week_start=WEEK)
    assert again == {"skipped": "exists", "week_start": "2026-11-30"}

    with pytest.raises(week_baseline.FallbackWeekError):
        await week_baseline.run_monday_fallback(db, wednesday, week_start=date(2026, 12, 1))
    with pytest.raises(week_baseline.FallbackWeekError):  # まだ来ていない週
        await week_baseline.run_monday_fallback(db, wednesday, week_start=date(2026, 12, 7))
    with pytest.raises(week_baseline.FallbackWeekError):  # 控えの仕組みを入れる前の週
        await week_baseline.run_monday_fallback(db, wednesday, week_start=date(2026, 11, 23))


@pytest.mark.asyncio
async def test_monday_fallback_manual_week_start_lower_bound(db, base, monkeypatch) -> None:
    """指定できるのは本当の境 (12/14 の週) より後の週だけ (12/21 の週から)."""
    monkeypatch.setattr(week_baseline, "LEGACY_LAST_WEEK", REAL_LEGACY_LAST_WEEK)
    wednesday = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
    for old in (date(2026, 12, 14), date(2026, 12, 7)):
        with pytest.raises(week_baseline.FallbackWeekError):
            await week_baseline.run_monday_fallback(db, wednesday, week_start=old)
    out = await week_baseline.run_monday_fallback(db, wednesday, week_start=date(2026, 12, 21))
    await db.commit()
    assert out["created"] is True and out["week_start"] == "2026-12-21"


@pytest.mark.asyncio
async def test_monday_fallback_integrity_error_without_baseline_is_error(
    db, base, monkeypatch
) -> None:
    """違反の後に確かめ直して控えが無ければ、exists にせず失敗を返す."""
    await _week_setup(db, base)
    monkeypatch.setattr(week_baseline, "snapshot_week", _integrity_boom)
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    await db.commit()
    assert out == {"error": "integrity_error", "week_start": "2026-11-30"}
    assert await _headers(db) == []


@pytest.mark.asyncio
async def test_monday_fallback_unique_violation_is_exists(db, base, monkeypatch) -> None:
    """同時に流して、確かめた後に別の回が先に作った (UNIQUE の違反) → 500 にせず exists."""
    w = await _week_setup(db, base)
    assert (await week_baseline.run_monday_fallback(db, MONDAY))["created"] is True
    await db.commit()

    monkeypatch.setattr(
        week_baseline, "baseline_exists", _misses_once(week_baseline.baseline_exists)
    )
    w["p1"].name = "見本 一郎（変更）"
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    await db.commit()
    assert out == {"skipped": "exists", "week_start": "2026-11-30"}
    assert len(await _headers(db)) == 1
    # savepoint だけが戻り、同じ transaction の前の変更は残る。
    p1 = await db.get(Patient, w["p1"].id, populate_existing=True)
    assert p1.name == "見本 一郎（変更）"


@pytest.mark.asyncio
async def test_monday_fallback_skips_week_already_snapshotted_by_sms(db, base, live_kddi) -> None:
    await _week_setup(db, base)
    await _queue_week(db)
    await sms_notices.send_due_messages()
    out = await week_baseline.run_monday_fallback(db, MONDAY)
    assert out["skipped"] == "exists"
    (header,) = await _headers(db)
    assert header.trigger_kind == "sms_first_send"


@pytest.mark.asyncio
async def test_monday_endpoint_is_admin_only(client, db, base, monkeypatch) -> None:
    from app.api.v1 import dashboard as dashboard_api

    admin = User(email="bl-admin@example.com", password_hash=hash_password("pw"), role="admin")
    staff_user = User(email="bl-staff@example.com", password_hash=hash_password("pw"), role="staff")
    db.add_all([admin, staff_user])
    await db.commit()

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: D102
            return MONDAY

    monkeypatch.setattr(dashboard_api, "datetime", _Clock)
    url = "/api/v1/dashboard/cancel-baseline/monday/run"

    def bearer(u: User) -> dict[str, str]:
        token = create_access_token(subject=u.id, role=u.role, staff_id=u.staff_id)
        return {"Authorization": f"Bearer {token}"}

    res = await client.post(url, headers=bearer(staff_user))
    assert res.status_code == 403
    res = await client.post(url, headers=bearer(admin))
    assert res.status_code == 200, res.text
    assert res.json()["created"] is True
    res = await client.post(url, headers=bearer(admin))
    assert res.json()["skipped"] == "exists"
    # 週の指定: 月曜でない・まだ来ていない週・控えの仕組みを入れる前の週は 422。
    for bad in ("2026-12-01", "2026-12-07", "2026-11-23"):
        res = await client.post(url, params={"week_start": bad}, headers=bearer(admin))
        assert res.status_code == 422, bad
    res = await client.post(url, params={"week_start": "2026-11-30"}, headers=bearer(admin))
    assert res.status_code == 200 and res.json()["skipped"] == "exists"


# ---------------------------------------------------------------------------
# カイポケの予定の CSV から埋める
# ---------------------------------------------------------------------------


def _csv(rows: list[dict[str, str]]) -> str:
    import csv
    import io

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADER)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in HEADER})
    return buf.getvalue()


def _row(
    day: int,
    patient: str,
    staff1: str,
    start: str = "10:00",
    *,
    end: str = "10:30",
    business: str = "医療保険",
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    # 列名はキーの文字で渡す (Python の名前は NFKC でそろえられ、全角の数字が半角になるため)。
    return {
        "職員名１": staff1,
        "日付": str(day),
        "利用者": patient,
        "業務種別": business,
        "開始時間": start,
        "終了時間": end,
        **(extra or {}),
    }


def _sample_csv() -> str:
    return _csv(
        [
            # 職員名２ に同行の印 → 同行。名前の空白の違いは見ない。
            _row(1, "見本　一郎", "見本　職員A", extra={"職員名２": "見本 職員T", "同行２": "○"}),
            # 印なしの職員名２ → 2 人目。前ゼロの無い時刻。
            _row(
                2,
                "見本二郎",
                "見本職員B",
                start="9:05",
                end="9:35",
                extra={"職員名２": "見本　職員A"},
            ),
            # らく助に無い患者様・職員。
            _row(3, "架空　花子", "架空　職員"),
            # 同じ名前の方が 2 人 (稼働中は 1 人) → 稼働中の方に当てる。
            _row(4, "見本　同名", "-"),
            # イベントの行・週の外の日・時刻が読めない行は入れない。
            _row(2, "", "見本　職員A", business="朝会"),
            _row(29, "見本　一郎", "見本　職員A"),
            _row(5, "見本　一郎", "見本　職員A", start="あとで"),
        ]
    )


@pytest.mark.asyncio
async def test_parse_plan_csv() -> None:
    parsed = week_baseline.parse_plan_csv(_sample_csv(), WEEK)
    assert len(parsed.rows) == 4
    assert dict(parsed.skipped) == {"not_visit": 1, "out_of_week": 1, "bad_time": 1}
    r1, r2, r3, r4 = parsed.rows
    assert r1.visit_date == date(2026, 12, 1) and r1.companion == "見本 職員T"
    assert r1.secondary is None and r1.primary == "見本 職員A"
    assert r2.start_time == time(9, 5) and r2.end_time == time(9, 35)
    assert r2.secondary == "見本 職員A" and r2.companion is None
    assert r4.primary is None and r4.visit_date == date(2026, 12, 4)
    # 月をまたぐ週 (11/30〜12/6): 日の数だけで、その週の日に当てる。
    assert r3.visit_date == date(2026, 12, 3)


@pytest.mark.asyncio
async def test_parse_plan_csv_month_snapshot_uses_its_month() -> None:
    """月の控えは、その月の日として読む (月をまたぐ週で、別の月の同じ日に当てない)."""
    text = _csv([_row(30, "見本　一郎", "見本　職員A"), _row(1, "見本　二郎", "見本　職員B")])
    dec = week_baseline.parse_plan_csv(text, WEEK, "2026-12")
    assert [r.visit_date for r in dec.rows] == [date(2026, 12, 1)]
    assert dict(dec.skipped) == {"out_of_week": 1}  # 12/30 は週の外
    nov = week_baseline.parse_plan_csv(text, WEEK, "2026-11")
    assert [r.visit_date for r in nov.rows] == [date(2026, 11, 30)]
    assert dict(nov.skipped) == {"out_of_week": 1}  # 11/1 は週の外
    # 月に無い日 (11/31) も週の外として捨てる。
    bad = week_baseline.parse_plan_csv(_csv([_row(31, "見本", "見本")]), WEEK, "2026-11")
    assert bad.rows == [] and dict(bad.skipped) == {"out_of_week": 1}


@pytest.mark.asyncio
async def test_backfill_script_rejects_snapshot_of_other_week(db, base) -> None:
    other_week = KaipokeCsvSnapshot(
        month="2026-12",
        week_start=date(2026, 12, 7),
        fetched_at=NOW,
        csv_text=_sample_csv(),
        row_count=7,
        source_op="smart-preview",
    )
    other_month = KaipokeCsvSnapshot(
        month="2026-10",
        week_start=None,
        fetched_at=NOW,
        csv_text=_sample_csv(),
        row_count=7,
        source_op="diff-inbound",
    )
    db.add_all([other_week, other_month])
    await db.commit()
    out = await run_backfill(
        db, week_start=WEEK, snapshot_id=other_week.id, before=None, apply=True
    )
    assert out == {"error": "snapshot_week_mismatch"}
    out = await run_backfill(
        db, week_start=WEEK, snapshot_id=other_month.id, before=None, apply=True
    )
    assert out == {"error": "snapshot_month_mismatch"}
    assert await _headers(db) == []


@pytest.mark.asyncio
async def test_backfill_from_csv_dry_run_apply_and_idempotent(db, base) -> None:
    s = base["staff"]
    p1 = await _patient(db, "C-1", "見本 一郎")
    p2 = await _patient(db, "C-2", "見本 二郎")
    same_active = await _patient(db, "C-3", "見本 同名")
    await _patient(db, "C-4", "見本　同名", status="inactive")
    fetched = datetime(2026, 11, 25, 2, 49, tzinfo=UTC)

    dry = await week_baseline.backfill_from_csv(
        db,
        week_start=WEEK,
        csv_text=_sample_csv(),
        source_ref="snap-1",
        taken_at=fetched,
        apply=False,
    )
    assert dry.as_dict() == {
        "week_start": "2026-11-30",
        "rows": 4,
        "skipped": {"not_visit": 1, "out_of_week": 1, "bad_time": 1},
        "patients_matched": 3,
        "patients_unmatched": 1,
        "staff_matched": 4,
        "staff_unmatched": 1,
        "already_exists": False,
        "written": False,
    }
    assert await _headers(db) == []

    done = await week_baseline.backfill_from_csv(
        db,
        week_start=WEEK,
        csv_text=_sample_csv(),
        source_ref="snap-1",
        taken_at=fetched,
        apply=True,
    )
    await db.commit()
    assert done.written
    (header,) = await _headers(db)
    assert header.trigger_kind == "csv_backfill" and header.source_ref == "snap-1"
    assert sms_notices.aware(header.taken_at) == fetched and header.visit_count == 4
    rows = await _rows(db, header)
    by_date = {r.visit_date: r for r in rows}
    r1 = by_date[date(2026, 12, 1)]
    assert r1.visit_id is None and r1.patient_id == p1.id and r1.patient_name is None
    assert (r1.primary_staff_id, r1.companion_staff_id) == (s["A"].id, s["T"].id)
    assert r1.primary_staff_name == "見本 職員A"
    r2 = by_date[date(2026, 12, 2)]
    assert (r2.patient_id, r2.primary_staff_id) == (p2.id, s["B"].id)
    assert r2.secondary_staff_id == s["A"].id
    r3 = by_date[date(2026, 12, 3)]
    assert r3.patient_id is None and r3.patient_name == "架空 花子"
    assert r3.primary_staff_id is None and r3.primary_staff_name == "架空 職員"
    assert by_date[date(2026, 12, 4)].patient_id == same_active.id

    again = await week_baseline.backfill_from_csv(
        db,
        week_start=WEEK,
        csv_text=_sample_csv(),
        source_ref="snap-2",
        taken_at=NOW,
        apply=True,
    )
    assert again.already_exists and not again.written
    assert len(await _headers(db)) == 1


@pytest.mark.asyncio
async def test_backfill_script_picks_latest_snapshot_before(db, base) -> None:
    await _patient(db, "D-1", "見本 一郎")
    old = KaipokeCsvSnapshot(
        month="2026-11",
        week_start=WEEK,
        fetched_at=datetime(2026, 11, 25, 2, 0, tzinfo=UTC),
        csv_text=_csv([_row(1, "見本　一郎", "見本　職員A")]),
        row_count=1,
        source_op="smart-preview",
    )
    newer = KaipokeCsvSnapshot(
        month="2026-12",
        week_start=None,
        fetched_at=datetime(2026, 11, 25, 2, 49, tzinfo=UTC),
        csv_text=_sample_csv(),
        row_count=7,
        source_op="diff-inbound",
    )
    after = KaipokeCsvSnapshot(
        month="2026-11",
        week_start=WEEK,
        fetched_at=datetime(2026, 11, 25, 3, 0, tzinfo=UTC),
        csv_text=_csv([]),
        row_count=0,
        source_op="smart-preview",
    )
    actual = KaipokeCsvSnapshot(
        month="2026-12",
        week_start=None,
        fetched_at=datetime(2026, 11, 25, 2, 50, tzinfo=UTC),
        csv_text=_csv([]),
        row_count=0,
        source_op="monthly-actual",
        division="actual",
    )
    db.add_all([old, newer, after, actual])
    await db.commit()
    before = datetime(2026, 11, 25, 2, 51, tzinfo=UTC)

    out = await run_backfill(db, week_start=WEEK, snapshot_id=None, before=before, apply=False)
    assert out["snapshot"]["id"] == str(newer.id) and out["rows"] == 4
    # 12 月の月の控えから読んだ: 29 日は 12/29 (週の外)・11/30 の日は入らない。
    assert out["partial_week"] is True
    assert out["written"] is False and await _headers(db) == []
    # 出すのは件数だけ (患者様のお名前は出さない)。
    assert "見本" not in str(out) and "架空" not in str(out)

    out = await run_backfill(db, week_start=WEEK, snapshot_id=old.id, before=None, apply=True)
    await db.commit()
    assert out["written"] is True and out["rows"] == 1 and out["partial_week"] is False
    (header,) = await _headers(db)
    assert header.source_ref == str(old.id)

    missing = await run_backfill(
        db, week_start=WEEK, snapshot_id=uuid.uuid4(), before=None, apply=True
    )
    assert missing == {"error": "snapshot_not_found"}


# ---------------------------------------------------------------------------
# migration 0115
# ---------------------------------------------------------------------------


def _load_migration() -> object:
    path = _BACKEND_ROOT / "alembic" / "versions" / "0115_week_baselines.py"
    spec = importlib.util.spec_from_file_location("migration_0115", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migration_0115"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_migration_0115_revision_chain_single_head() -> None:
    cfg = Config(str(_BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    rev = script.get_revision("0115_week_baselines")
    assert rev is not None and rev.down_revision == "0114_actual_gap_choices"
    assert script.get_heads() == ["0115_week_baselines"]


def test_migration_0115_sqlite_roundtrip(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migration_0115.db'}")
    migration = _load_migration()

    def run(step) -> None:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                step()

    run(migration.upgrade)
    names = set(inspect(engine).get_table_names())
    assert {"week_baselines", "week_baseline_visits"} <= names
    cols = {c["name"] for c in inspect(engine).get_columns("week_baseline_visits")}
    assert {
        "visit_id",
        "patient_id",
        "patient_name",
        "primary_staff_id",
        "primary_staff_name",
        "secondary_staff_id",
        "secondary_staff_name",
        "mentor_staff_id",
        "companion_staff_id",
        "companion_staff_name",
        "companion_kind",
        "course_id",
    } <= cols
    ins = (
        "INSERT INTO week_baselines (id, week_start, taken_at, trigger_kind) "
        "VALUES ('{id}', '{ws}', '2026-12-09 02:49:00', '{tk}')"
    )
    with engine.begin() as conn:
        conn.execute(sa.text(ins.format(id="h1", ws="2026-12-14", tk="csv_backfill")))
        conn.execute(sa.text(ins.format(id="h4", ws="2026-12-28", tk="sms_send_missed")))
    with pytest.raises(sa.exc.IntegrityError):  # 同じ週は 1 行だけ
        with engine.begin() as conn:
            conn.execute(sa.text(ins.format(id="h2", ws="2026-12-14", tk="no_sms_monday")))
    with pytest.raises(sa.exc.IntegrityError):  # 知らない種類
        with engine.begin() as conn:
            conn.execute(sa.text(ins.format(id="h3", ws="2026-12-21", tk="other")))

    run(migration.downgrade)
    names = set(inspect(engine).get_table_names())
    assert not ({"week_baselines", "week_baseline_visits"} & names)
    run(migration.upgrade)
    assert {"week_baselines", "week_baseline_visits"} <= set(inspect(engine).get_table_names())
    engine.dispose()
