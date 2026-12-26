"""職員が保存したカイポケの CSV の取り込み (kaipoke-human-check-design-2026-12-26 段階 2)。"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from app.models.audit_log import AuditLog
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_job import KaipokeJob
from app.models.staff import StaffEvent
from app.models.user import User
from app.models.visit import Visit
from app.services.kaipoke import manual_csv
from app.services.kaipoke.csv_builder import build_csv
from tests.test_kaipoke_human_check import Rpa, rpa  # noqa: F401 — fixture
from tests.test_kaipoke_inbound import (
    MONTH,
    PATIENT_NAME,
    STAFF_NAME,
    WEEK_START,
    _kp_row,
    _seed_course,
    _seed_week,
)
from tests.test_kaipoke_smart_inbound import _add_checkin, _bearer, _make_admin

BASE = "/api/v1/integrations"
URL = f"{BASE}/smart-inbound-preview/csv"
APPLY = "/api/v1/integrations/smart-inbound-apply"
ACTIVE = "/api/v1/integrations/smart-inbound-preview/active"
CROSS_MONDAY = date(2026, 10, 26)  # 10/26〜11/1

NINE, NINE_END = time(9, 0), time(9, 35)


def _bytes(*rows: Any, encoding: str = "cp932") -> bytes:
    return build_csv(list(rows), encoding=encoding)


def _week_file(encoding: str = "cp932") -> bytes:
    """7/6 の週: 火が時刻変更・木はそのまま・金が増えた (水は無くなった)。別の週の行も入る。"""
    return _bytes(
        _kp_row(date(2026, 7, 7), time(14, 0), time(14, 35)),
        _kp_row(date(2026, 7, 9), NINE, NINE_END),
        _kp_row(date(2026, 7, 10), NINE, NINE_END),
        _kp_row(date(2026, 7, 20), NINE, NINE_END),
        encoding=encoding,
    )


def _ms(at: datetime) -> str:
    return str(int(at.timestamp() * 1000))


async def _send(
    client,
    user,
    files: dict[str, bytes],
    week: date = WEEK_START,
    saved: datetime | str | None = "now",
) -> httpx.Response:
    at = datetime.now(UTC) if saved == "now" else saved
    data: dict[str, Any] = {"weekStart": week.isoformat(), "months": list(files)}
    if at is not None:
        data["lastModified"] = [at if isinstance(at, str) else _ms(at)] * len(files)
    return await client.post(
        URL,
        headers=_bearer(user),
        data=data,
        files=[("files", (f"{m}.csv", raw, "text/csv")) for m, raw in files.items()],
    )


async def _apply(client, user, preview: dict[str, Any], **extra: Any) -> httpx.Response:
    return await client.post(
        APPLY,
        headers=_bearer(user),
        json={
            "weekStart": preview["weekStart"],
            "sheetId": preview["sheetId"],
            "dryRun": False,
            "previewJobId": preview["manualCsv"]["previewJobId"],
            **extra,
        },
    )


async def _visits(db) -> list[tuple[date, str]]:
    rows = await db.execute(
        select(Visit.visit_date, Visit.start_time).where(
            Visit.deleted_at.is_(None), Visit.status == "planned"
        )
    )
    return sorted((d, t.strftime("%H:%M")) for d, t in rows)


async def _snaps(db) -> dict[str, tuple[str, int]]:
    rows = await db.execute(
        select(
            KaipokeCsvSnapshot.division, KaipokeCsvSnapshot.source_op, KaipokeCsvSnapshot.row_count
        )
    )
    return {division: (op, count) for division, op, count in rows}


# --- 読む → 取り込む (停止中でも動く) -------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["cp932", "utf-8-sig"])
async def test_preview_and_apply_while_blocked(client, db, rpa: Rpa, encoding) -> None:  # noqa: F811
    seeded = await _seed_week(db)
    await _seed_course(db, office=seeded["office"], staff=seeded["staff"], weekday=1, code="A")
    await _add_checkin(db, seeded, "tue")  # 火 = 差分・ほかの日 = 置換
    event = StaffEvent(
        staff_id=seeded["staff"].id,
        event_type="other",
        starts_at=datetime(2026, 7, 10, 9, 0),
        ends_at=datetime(2026, 7, 10, 10, 0),
        title="会議",
        source="kaipoke",
        external_id="k-1",
    )
    db.add(event)
    await db.commit()
    admin = await _make_admin(db)

    res = await _send(client, admin, {MONTH: _week_file(encoding)})
    assert res.status_code == 200, res.text
    body = res.json()
    preview = body["preview"]
    assert body["status"] == "completed"
    assert preview["protectedDays"] == ["2026-07-07"] and len(preview["replaceDays"]) == 5
    assert preview["sheetId"] is not None
    assert preview["replace"]["wiped"] == 2 and preview["replace"]["inserted"] == 2
    month = preview["manualCsv"]["months"][0]
    assert (month["month"], month["rows"]) == (MONTH, 4) and month["savedAt"] is not None
    assert preview["manualCsv"]["weekRows"] == 3
    assert preview["manualCsv"]["warnings"] == []
    # 読んだだけでは「最後に見たカイポケの姿」(plan) を置き換えない。
    assert await _snaps(db) == {"upload": ("manual-csv-preview", 3)}

    # 画面へ戻ったときの復元も、RPA で読んだときと同じ口で出る。
    active = await client.get(
        ACTIVE, params={"weekStart": WEEK_START.isoformat()}, headers=_bearer(admin)
    )
    assert active.json()["jobId"] == body["jobId"]
    assert active.json()["preview"]["manualCsv"] == preview["manualCsv"]

    res = await _apply(client, admin, preview)
    assert res.status_code == 200, res.text
    assert res.json()["diff"]["updated"] == 1 and res.json()["replace"]["inserted"] == 2
    assert await _visits(db) == [
        (date(2026, 7, 7), "14:00"),
        (date(2026, 7, 9), "09:00"),
        (date(2026, 7, 10), "09:00"),
    ]
    assert await _snaps(db) == {"plan": ("manual-csv", 3)}
    # イベントは触らない。RPA は一度も呼ばない。
    assert (await db.scalars(select(StaffEvent.title))).all() == ["会議"]
    assert rpa.calls == []
    job = await db.get(KaipokeJob, UUID(body["jobId"]))
    assert job.params["source"] == "manual-csv"

    # 同じプレビューは 2 度使えない。
    assert (await _apply(client, admin, preview)).status_code == 409


@pytest.mark.asyncio
async def test_cross_month_week_needs_both_files(client, db, rpa: Rpa) -> None:  # noqa: F811
    await _seed_week(db)
    admin = await _make_admin(db)
    oct_file = _bytes(
        _kp_row(date(2026, 10, 1), NINE, NINE_END),  # 11/1 と同じ「1 日」。混ざってはいけない
        _kp_row(date(2026, 10, 27), NINE, NINE_END),
    )
    nov_file = _bytes(
        _kp_row(date(2026, 11, 1), NINE, NINE_END), _kp_row(date(2026, 11, 27), NINE, NINE_END)
    )
    res = await _send(client, admin, {"2026-10": oct_file}, CROSS_MONDAY)
    assert res.status_code == 422 and "2026年11月の CSV が足りません" in res.json()["detail"]

    res = await _send(client, admin, {"2026-10": oct_file, "2026-11": nov_file}, CROSS_MONDAY)
    assert res.status_code == 200, res.text
    preview = res.json()["preview"]
    assert preview["manualCsv"]["weekRows"] == 2
    assert preview["replace"]["inserted"] == 1  # 10/27 だけ (11/1 は日曜で対象外)


# --- 合わない CSV は取り込まない --------------------------------------------------------


def _edit(raw: bytes, old: str, new: str) -> bytes:
    text = raw.decode("cp932")
    assert old in text
    return text.replace(old, new).encode("cp932")


_GOOD = _week_file()
_BAD: list[tuple[str, bytes, str]] = [
    ("empty", b"", "列が"),
    ("encoding", b"\x81\xff\xfe\x00" * 10, "文字を読めません"),
    ("header", _edit(_GOOD, "事業所名", "拠点"), "列が"),
    ("actual", _edit(_GOOD, ",備考", ",記録Ⅱ開始時間,記録Ⅱ終了時間,備考"), "実績の CSV です"),
    ("no rows", _bytes(), "1 件もありません"),
    ("short row", _GOOD + b"a,b,c\r\n", "列の数が違います"),
    ("other month", _bytes(_kp_row(date(2026, 8, 7), NINE, NINE_END)), "ファイルではないようです"),
    ("no such day", _edit(_GOOD, ",20,月,", ",32,月,"), "ファイルではないようです"),
    ("office", _edit(_GOOD, "稲毛", "別の事業所"), "事業所名が"),
    ("other week", _bytes(_kp_row(date(2026, 7, 20), NINE, NINE_END)), "この週の予定が 1 件も"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "raw", "reason"), _BAD, ids=[b[0] for b in _BAD])
async def test_bad_files_are_refused_without_patient_names(
    client, db, caplog, name, raw, reason
) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    before = await _visits(db)
    with caplog.at_level(logging.INFO):
        res = await _send(client, admin, {MONTH: raw})
    assert res.status_code == 422, res.text
    assert reason in res.json()["detail"]
    assert "山田" not in res.json()["detail"] and "山田" not in caplog.text
    assert await _visits(db) == before
    assert await _snaps(db) == {}
    assert (await db.scalars(select(KaipokeJob))).all() == []


@pytest.mark.asyncio
async def test_too_large_same_file_and_wrong_month_set(client, db, monkeypatch) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    res = await _send(client, admin, {MONTH: _GOOD, "2026-08": _GOOD + b"\r\n"})
    assert res.status_code == 422 and "要らない月" in res.json()["detail"]
    res = await _send(client, admin, {"2026-10": _GOOD, "2026-11": _GOOD}, CROSS_MONDAY)
    assert res.status_code == 422 and "同じファイル" in res.json()["detail"]
    monkeypatch.setattr(manual_csv, "MAX_FILE_BYTES", 100)
    res = await _send(client, admin, {MONTH: _GOOD})
    assert res.status_code == 422 and "大きすぎます" in res.json()["detail"]


@pytest.mark.asyncio
async def test_kaipoke_office_name_is_used_when_registered(client, db) -> None:
    seeded = await _seed_week(db)
    seeded["office"].kaipoke_name = "試験ステーション　本店"
    await db.commit()
    admin = await _make_admin(db)
    assert (await _send(client, admin, {MONTH: _GOOD})).status_code == 422
    ok = _edit(_GOOD, "稲毛", "試験ステーション 本店")  # 空白の幅の違いは同じとみなす
    assert (await _send(client, admin, {MONTH: ok})).status_code == 200


@pytest.mark.asyncio
async def test_staff_role_cannot_upload(client, db) -> None:
    user = User(email="csv-staff@example.com", password_hash="x", role="staff")
    db.add(user)
    await db.commit()
    assert (await _send(client, user, {MONTH: _GOOD})).status_code == 403


# --- 反映はサーバーの控えで確かめ直す -------------------------------------------------


@pytest.mark.asyncio
async def test_apply_refuses_replaced_or_foreign_preview(client, db) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    first = (await _send(client, admin, {MONTH: _GOOD})).json()["preview"]
    other = _bytes(
        _kp_row(date(2026, 7, 7), NINE, NINE_END), _kp_row(date(2026, 7, 9), NINE, NINE_END)
    )
    second = (await _send(client, admin, {MONTH: other})).json()["preview"]
    before = await _visits(db)
    # 前のプレビュー (中身が入れ替わった)・違う週・違うシート。
    assert (await _apply(client, admin, first)).status_code == 409
    assert (await _apply(client, admin, second, weekStart="2026-07-13")).status_code == 409
    assert (await _apply(client, admin, second, sheetId=str(UUID(int=1)))).status_code == 409
    assert await _visits(db) == before
    assert (await _apply(client, admin, second)).status_code == 200


@pytest.mark.asyncio
async def test_apply_refuses_after_thirty_minutes(client, db) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    preview = (await _send(client, admin, {MONTH: _GOOD})).json()["preview"]
    job = await db.get(KaipokeJob, UUID(preview["manualCsv"]["previewJobId"]))
    job.completed_at = datetime.now(UTC) - timedelta(minutes=31)
    await db.commit()
    res = await _apply(client, admin, preview)
    assert res.status_code == 409 and "もう一度読み込んで" in res.json()["detail"]


@pytest.mark.asyncio
async def test_sheet_from_csv_cannot_be_applied_without_the_check(client, db, rpa: Rpa) -> None:  # noqa: F811
    seeded = await _seed_week(db)
    await _add_checkin(db, seeded, "tue")
    admin = await _make_admin(db)
    preview = (await _send(client, admin, {MONTH: _GOOD})).json()["preview"]
    assert preview["sheetId"] is not None
    before = await _visits(db)
    assert (await _apply(client, admin, preview, previewJobId=None)).status_code == 409
    # 別の週を渡しても、シート自身の印で断る。
    res = await _apply(client, admin, preview, previewJobId=None, weekStart="2026-07-13")
    assert res.status_code == 409
    # 反転 (カイポケへの上書き送信) にも使わせない。
    res = await client.post(
        f"{BASE}/correction-sheets/{preview['sheetId']}/reverse", headers=_bearer(admin)
    )
    assert res.status_code == 409, res.text
    assert await _visits(db) == before
    assert rpa.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_apply_inbound_cannot_skip_the_shrink_check(client, db, dry_run) -> None:
    """18 件の週に 4 件だけの CSV (14 件が消える) を、確かめの無い口で反映させない。"""
    seeded = await _seed_week(db)
    await _seed_many(db, seeded)
    await _add_checkin(db, seeded, "tue")
    admin = await _make_admin(db)
    before = await _visits(db)
    assert len(before) == 18
    four = _bytes(*[_kp_row(date(2026, 7, 6 + i), time(13, 0), time(13, 35)) for i in range(4)])
    preview = (await _send(client, admin, {MONTH: four})).json()["preview"]
    assert "rakusuke:total" in {w["key"] for w in preview["manualCsv"]["warnings"]}
    res = await client.post(
        f"{BASE}/apply-inbound",
        headers=_bearer(admin),
        json={"sheetId": preview["sheetId"], "dryRun": dry_run},
    )
    assert res.status_code == 409, res.text
    assert "入れ替えて取り込む" in res.json()["detail"]
    assert await _visits(db) == before


# --- 大きく減るとき -------------------------------------------------------------------


async def _seed_many(db, seeded, per_day: int = 3) -> None:
    """月〜金に 3 件ずつ足す (週の予定を 18 件にする)。"""
    for offset in range(5):
        for i in range(per_day):
            db.add(
                Visit(
                    patient_id=seeded["patient"].id,
                    visit_date=WEEK_START + timedelta(days=offset),
                    start_time=time(13 + i, 0),
                    end_time=time(13 + i, 35),
                    type="regular",
                    status="planned",
                    source="auto",
                    required_staff_count=1,
                    primary_staff_id=seeded["staff"].id,
                )
            )
    await db.commit()


@pytest.mark.asyncio
async def test_shrink_needs_confirmation_and_keeps_the_last_snapshot(client, db) -> None:
    seeded = await _seed_week(db)
    await _seed_many(db, seeded)
    admin = await _make_admin(db)
    preview = (await _send(client, admin, {MONTH: _GOOD})).json()["preview"]
    keys = {w["key"] for w in preview["manualCsv"]["warnings"]}
    assert {"rakusuke:total", "rakusuke:day:2026-07-06", "rakusuke:day:2026-07-08"} <= keys
    assert not any(PATIENT_NAME[:2] in w["message"] for w in preview["manualCsv"]["warnings"])
    # 警告があるうちは「最後に見たカイポケの姿」を置き換えない。
    assert set(await _snaps(db)) == {"upload"}

    before = await _visits(db)
    res = await _apply(client, admin, preview)
    assert res.status_code == 422 and "印を付けて" in res.json()["detail"]
    assert await _visits(db) == before
    res = await _apply(client, admin, preview, confirmShrink=True)
    assert res.status_code == 200, res.text
    assert await _snaps(db) == {"plan": ("manual-csv", 3)}


@pytest.mark.asyncio
async def test_new_kind_of_shrink_at_apply_asks_to_read_again(client, db) -> None:
    seeded = await _seed_week(db)
    admin = await _make_admin(db)
    preview = (await _send(client, admin, {MONTH: _GOOD})).json()["preview"]
    assert preview["manualCsv"]["warnings"] == []
    await _seed_many(db, seeded)  # 見せた後に、らく助の予定が増えた
    res = await _apply(client, admin, preview, confirmShrink=True)
    assert res.status_code == 409, res.text


def test_compare_rows_finds_a_missing_staff_member() -> None:
    days = [WEEK_START + timedelta(days=i) for i in range(7)]

    def rows(*names: str) -> list[list[str]]:
        text = _bytes(
            *[
                _kp_row(days[i % 5], time(8 + i, 0), time(8 + i, 30), staff_name=n)
                for i, n in enumerate(names)
            ],
            encoding="utf-8-sig",
        ).decode("utf-8-sig")
        return manual_csv._week_rows(text, days)

    a, b = STAFF_NAME, "鈴木　試験"
    got = manual_csv.compare_rows(
        rows(*[a] * 8, *[b] * 3), rows(*[a] * 10), days, kind="previous", label="前回"
    )
    assert [w.key for w in got] == ["previous:staff:鈴木試験"]
    assert manual_csv.compare_rows(rows(a, a), rows(a), days, kind="previous", label="前回") == []


def _table(*cells: tuple[int, int, str]) -> list[list[str]]:
    """(週の何日目, 開始の時, 担当) → 比べる行。"""
    days = [WEEK_START + timedelta(days=i) for i in range(7)]
    text = _bytes(
        *[_kp_row(days[d], time(h, 0), time(h, 30), staff_name=n) for d, h, n in cells],
        encoding="utf-8-sig",
    ).decode("utf-8-sig")
    return manual_csv._week_rows(text, days)


def _keys(base: list[list[str]], new: list[list[str]]) -> list[str]:
    days = [WEEK_START + timedelta(days=i) for i in range(7)]
    return [w.key for w in manual_csv.compare_rows(base, new, days, kind="p", label="前回")]


def test_compare_rows_finds_a_day_or_staff_that_mostly_disappears() -> None:
    a, b = STAFF_NAME, "鈴木　試験"
    rest = [(d, h, a) for d in range(1, 5) for h in range(8, 14)]
    monday = [(0, h, b) for h in range(8, 13)]
    base = _table(*rest, *monday)
    assert _keys(base, _table(*rest, *monday[:2])) == ["p:day:2026-07-06", "p:staff:鈴木試験"]
    assert _keys(base, _table(*rest, *monday[:3])) == []  # 5 件中 3 件はふつうの取消の範囲
    few = _table(*rest, *monday[:4])  # 4 件の日は割合で見ない
    assert _keys(few, _table(*rest, *monday[:1])) == []


def test_compare_rows_finds_another_month_with_the_same_weekdays() -> None:
    a = STAFF_NAME
    base = _table(*[(d, h, a) for d in range(5) for h in range(8, 12)])
    moved = _table(*[(d, h + (1 if h == 11 else 0), a) for d in range(5) for h in range(8, 12)])
    assert _keys(base, moved) == ["p:match"]  # 20 件中 15 件だけ同じ
    ok = _table(
        *[(d, 12 if (d, h) in ((0, 8), (1, 8)) else h, a) for d in range(5) for h in range(8, 12)]
    )
    assert _keys(base, ok) == []


def test_compare_rows_finds_a_missing_office() -> None:
    """前回のカイポケの控えとだけ、5 件から比べる (らく助とは事業所の付き方がふだんから違う)。"""
    a = STAFF_NAME
    days = [WEEK_START + timedelta(days=i) for i in range(7)]
    base = _table(*[(d, h, a) for d in range(5) for h in range(8, 12)])
    new = [list(r) for r in base]
    for r in base[:4]:
        r[manual_csv._OFFICE_COL] = "試験の 2 つ目"

    def offices(kind: str) -> list[str]:
        found = manual_csv.compare_rows(base, new, days, kind=kind, label="x")
        return [w.key for w in found if ":office:" in w.key]

    assert offices("previous") == []
    base[4][manual_csv._OFFICE_COL] = "試験の 2 つ目"
    assert offices("previous") == ["previous:office:試験の2つ目"]
    assert offices("rakusuke") == []


@pytest.mark.parametrize("raw", [None, "", "x", "9" * 40, "4102444800000"])
def test_unreadable_or_future_saved_time_is_unknown(raw) -> None:
    now = datetime(2026, 7, 6, tzinfo=UTC)
    assert manual_csv.parse_saved_at(raw, now=now) is None


@pytest.mark.asyncio
async def test_unknown_saved_time_needs_confirmation(client, db) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    preview = (await _send(client, admin, {MONTH: _GOOD}, saved=None)).json()["preview"]
    assert preview["manualCsv"]["months"][0]["savedAt"] is None
    assert [w["key"] for w in preview["manualCsv"]["warnings"]] == [f"saved_at:unknown:{MONTH}"]
    assert (await _apply(client, admin, preview)).status_code == 422
    assert (await _apply(client, admin, preview, confirmShrink=True)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "extra", "summary", "warned"),
    [
        ("apply", {}, {}, True),
        ("apply", {"dry_run": True}, {}, False),
        ("apply", {}, {"error": "x", "body": {}}, False),  # RPA が受け付けていない
        ("apply", {}, {"error": "x", "body": {"error": "network", "connect": True}}, False),
        # 返事が無いだけで、書き始めているかもしれない
        ("apply", {}, {"error": "x", "body": {"error": "timeout"}}, True),
        ("apply", {}, {"error": "x", "body": {"error": "network"}}, True),
        ("smart-apply", {}, {}, True),
        ("expand", {"month": MONTH}, {}, True),
        ("smart-preview", {}, {}, False),
    ],
)
async def test_older_than_the_last_send_needs_confirmation(
    client, db, op, extra, summary, warned
) -> None:
    await _seed_week(db)
    admin = await _make_admin(db)
    now = datetime.now(UTC)
    db.add(
        KaipokeJob(
            job_type="push",
            week_start=date(2026, 7, 1) if op == "expand" else WEEK_START,
            params={"op": op, **extra},
            status="failed" if summary else "completed",
            completed_at=now - timedelta(hours=1),
            result_summary=summary,
        )
    )
    await db.commit()
    res = await _send(client, admin, {MONTH: _GOOD}, saved=now - timedelta(hours=2))
    warnings = res.json()["preview"]["manualCsv"]["warnings"]
    assert [w["key"].rsplit(":", 3)[0][:12] for w in warnings] == (
        ["saved_at:old"] if warned else []
    )
    # 送信の後に保存したものなら出ない。
    res = await _send(client, admin, {MONTH: _GOOD}, saved=now - timedelta(minutes=30))
    assert res.json()["preview"]["manualCsv"]["warnings"] == []


@pytest.mark.asyncio
async def test_purge_removes_only_old_uploads(db) -> None:
    for division, hours in (("upload", 25), ("plan", 25)):
        db.add(
            KaipokeCsvSnapshot(
                month=MONTH,
                week_start=WEEK_START,
                fetched_at=datetime.now(UTC) - timedelta(hours=hours),
                csv_text="x",
                row_count=1,
                source_op="manual-csv-preview",
                division=division,
            )
        )
    await db.commit()
    assert await manual_csv.purge_uploads(db) == 1
    assert set(await _snaps(db)) == {"plan"}


@pytest.mark.asyncio
async def test_audit_log_does_not_keep_the_file(client, db) -> None:
    import asyncio

    await _seed_week(db)
    admin = await _make_admin(db)
    await _send(client, admin, {MONTH: _GOOD})
    await asyncio.sleep(0.05)
    rows = (await db.scalars(select(AuditLog).where(AuditLog.path == URL))).all()
    assert all("山田" not in str(vars(r)) for r in rows)
    from app.middleware.audit import _skips_body_buffering

    assert _skips_body_buffering("POST", URL, "multipart/form-data; boundary=x") == {
        "_multipart": True
    }
