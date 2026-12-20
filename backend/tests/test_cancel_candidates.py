"""キャンセル見込みの抜き出し・人の判定・キャンセル率 (段階 2) と migration 0116 の試験.

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §3〜§5・
API ``docs/plans/staff-cancel-rate-api-2026-12-11.md``。
お名前・事業所はすべて見本。外へは何も送らない。
"""

# ruff: noqa: I001
from __future__ import annotations

import csv
import importlib.util
import io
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
from sqlalchemy import create_engine, inspect, select

from app.core.security import create_access_token, hash_password
from app.models import Office, Patient, Staff, User
from app.models.cancel_candidate import (
    CancelCandidate,
    CancelCandidateDecision,
    CancelCandidateStaff,
)
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.visit import Visit
from app.models.visit_checkin import VisitCheckin
from app.models.week_baseline import WeekBaseline, WeekBaselineVisit
from app.services import cancel_candidates as cc
from app.services.cancel_candidates import _Slot, judge_patient_week, pair_nearest
from app.services.kaipoke.csv_builder import HEADER

_BACKEND_ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.usefixtures("sqlite_foreign_keys")

#: 12/7 (月)〜12/13 (日) の週。抜き出しは 12/15 (火) 00:20 JST = 12/14 15:20 UTC。
WEEK = date(2026, 12, 7)
NOW = datetime(2026, 12, 14, 15, 20, tzinfo=UTC)


def d(day: int) -> date:
    return date(2026, 12, day)


def jst(day: int, hour: int, minute: int = 0) -> datetime:
    """12 月の日本時間 → UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=cc.JST).astimezone(UTC)


@pytest_asyncio.fixture
async def base(db):
    office = Office(name="見本拠点", short_label="見", code="ccof")
    db.add(office)
    await db.flush()
    staff = {
        k: Staff(name=f"見本　職員{k}", role="staff", primary_office_id=office.id) for k in "ABCT"
    }
    staff["T"].is_trainee = True
    db.add_all(staff.values())
    await db.commit()
    return {"office": office, "staff": staff}


async def _patient(db, code: str, name: str, **kw) -> Patient:
    p = Patient(code=code, name=name, special_week_active=[], **kw)
    db.add(p)
    await db.commit()
    return p


async def _visit(db, patient, day: date, t: time, **kw) -> Visit:
    v = Visit(
        patient_id=patient.id,
        visit_date=day,
        start_time=t,
        end_time=time(t.hour + 1, t.minute),
        type="regular",
        status=kw.pop("status", "planned"),
        **kw,
    )
    db.add(v)
    await db.commit()
    return v


async def _qr(db, visit: Visit, at: datetime, kind: str = "arrival") -> None:
    db.add(
        VisitCheckin(
            visit_id=visit.id,
            patient_id=visit.patient_id,
            kind=kind,
            scanned_at=at,
            match_status="match",
            threshold_snapshot={"v": 1},
        )
    )
    await db.commit()


async def _baseline(db, rows: list[dict], week: date = WEEK) -> WeekBaseline:
    header = WeekBaseline(
        id=uuid.uuid4(),
        week_start=week,
        taken_at=NOW,
        trigger_kind="no_sms_monday",
        visit_count=len(rows),
    )
    db.add(header)
    await db.flush()
    for r in rows:
        db.add(WeekBaselineVisit(baseline_id=header.id, **r))
    await db.commit()
    return header


def _row(patient, day: date, t: time, primary=None, secondary=None, **kw) -> dict:
    return {
        "patient_id": patient.id if patient else None,
        "visit_date": day,
        "start_time": t,
        "end_time": time(t.hour + 1, t.minute),
        "primary_staff_id": primary.id if primary else None,
        "primary_staff_name": primary.name if primary else None,
        "secondary_staff_id": secondary.id if secondary else None,
        "secondary_staff_name": secondary.name if secondary else None,
        **kw,
    }


async def _cands(db, *, status: str | None = None) -> list[CancelCandidate]:
    stmt = select(CancelCandidate).order_by(CancelCandidate.visit_date, CancelCandidate.start_time)
    if status:
        stmt = stmt.where(CancelCandidate.status == status)
    return list((await db.scalars(stmt.execution_options(populate_existing=True))).all())


async def _extract(db) -> dict:
    out = await cc.run_extraction(db, NOW)
    await db.commit()
    return out


def _actual_csv(rows: list[tuple[int, str, str]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADER)
    w.writeheader()
    for day, patient, start in rows:
        w.writerow(
            {
                "職員名１": "見本　職員A",
                "日付": str(day),
                "利用者": patient,
                "業務種別": "医療保険",
                "開始時間": start,
                "終了時間": "",
            }
        )
    return buf.getvalue()


async def _actual_snapshot(db, rows, fetched_at: datetime, month: str = "2026-12") -> None:
    db.add(
        KaipokeCsvSnapshot(
            month=month,
            week_start=None,
            fetched_at=fetched_at,
            csv_text=_actual_csv(rows),
            row_count=len(rows),
            source_op="monthly-actual",
            division="actual",
        )
    )
    await db.commit()


# ---------------------------------------------------------------------------
# 組み方 (純粋な関数)
# ---------------------------------------------------------------------------


def test_pair_nearest_picks_closest_and_flags_ties() -> None:
    plans = [_Slot(1, d(8), time(9)), _Slot(2, d(8), time(14))]
    pairs, amb = pair_nearest(plans, [_Slot(None, d(8), time(13))])
    assert pairs == {1: 0} and amb == set()  # 14:00 に近い・9:00 は迷わない (差 4 時間 vs 1 時間)
    pairs, amb = pair_nearest(plans, [_Slot(None, d(8), time(11, 30))])
    assert len(pairs) == 1 and amb == {1 - next(iter(pairs))}  # ちょうど真ん中 → 迷う


def test_judge_transfer_then_candidate() -> None:
    # 火・木の予定、証拠は水 (元の予定に無い) だけ → 1 件は振替、もう 1 件は見込み (差が同じなので迷う)
    plans = [_Slot(1, d(8), time(10)), _Slot(2, d(10), time(10))]
    out = judge_patient_week(plans, [_Slot(None, d(9), time(10))])
    kinds = sorted(o.kind for o in out)
    assert kinds == ["candidate", "transfer"]
    assert next(o for o in out if o.kind == "candidate").ambiguous is True


def test_judge_same_day_wins_over_transfer() -> None:
    plans = [_Slot(1, d(8), time(10)), _Slot(2, d(10), time(10))]
    out = judge_patient_week(plans, [_Slot(None, d(10), time(15))])
    assert [o.kind for o in out] == ["candidate", "went"]
    assert out[0].ambiguous is False


# ---------------------------------------------------------------------------
# 抜き出し (§3 の判定の表)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_judgment_table(db, base) -> None:
    s = base["staff"]
    p_time = await _patient(db, "C-1", "見本 時刻")  # 同じ日・時刻違い (QR)
    p_staff = await _patient(db, "C-2", "見本 担当")  # 同じ日・別の職員 (完了の訪問)
    p_move = await _patient(db, "C-3", "見本 振替")  # 同じ週の別の日 → 振替
    p_hosp = await _patient(db, "C-4", "見本 入院", status="admitted", status_changed_at=jst(7, 9))
    p_none = await _patient(db, "C-5", "見本 無し")  # どれにも当たらない
    p_late = await _patient(
        db, "C-6", "見本 後入院", status="suspended", status_changed_at=jst(20, 9)
    )

    v_time = await _visit(db, p_time, d(8), time(15), primary_staff_id=s["A"].id)
    await _qr(db, v_time, jst(8, 15, 5))
    await _visit(db, p_staff, d(9), time(13), primary_staff_id=s["C"].id, status="completed")
    await _visit(db, p_move, d(11), time(10), primary_staff_id=s["A"].id, status="completed")

    await _baseline(
        db,
        [
            _row(p_time, d(8), time(10), s["A"]),
            _row(p_staff, d(9), time(10), s["B"]),
            _row(p_move, d(9), time(10), s["A"]),
            _row(p_hosp, d(10), time(10), s["A"]),
            _row(p_none, d(10), time(14), s["B"]),
            _row(p_late, d(11), time(14), s["B"]),
        ],
    )
    out = await _extract(db)
    (week,) = out["weeks"]
    assert week["week_start"] == "2026-12-07"
    assert week["candidates"] == 3 and week["transfers"] == 1

    cands = await _cands(db)
    by_patient = {c.patient_id: c for c in cands}
    assert p_time.id not in by_patient and p_staff.id not in by_patient
    move = by_patient[p_move.id]
    assert (move.status, move.resolution) == ("resolved", "transfer")
    assert move.evidence_date == d(11)
    hosp = by_patient[p_hosp.id]
    assert hosp.status == "open" and "hospital_or_pause" in hosp.flags
    assert by_patient[p_none.id].flags == []
    assert by_patient[p_late.id].flags == []  # 入院・休止はその日より後
    assert all(c.state == "provisional" for c in cands)


@pytest.mark.asyncio
async def test_nearest_pairing_leftover_is_candidate(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-7", "見本 二回")
    v = await _visit(db, p, d(8), time(14), primary_staff_id=s["A"].id)
    await _qr(db, v, jst(8, 13, 50))
    await _qr(db, v, jst(8, 15, 0), kind="departure")  # 同じ訪問の読み取りは 1 件
    await _baseline(db, [_row(p, d(8), time(9), s["A"]), _row(p, d(8), time(14), s["B"])])
    await _extract(db)
    (c,) = await _cands(db)
    assert c.start_time == time(9) and c.status == "open" and c.flags == []


@pytest.mark.asyncio
async def test_ambiguous_pairing_flag(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-8", "見本 迷う")
    await _visit(db, p, d(8), time(11, 30), status="completed")
    await _baseline(db, [_row(p, d(8), time(9), s["A"]), _row(p, d(8), time(14), s["B"])])
    await _extract(db)
    (c,) = await _cands(db)
    assert c.flags == ["ambiguous_pairing"]


@pytest.mark.asyncio
async def test_two_staff_and_trainee(db, base) -> None:
    s = base["staff"]
    p1 = await _patient(db, "C-9", "見本 二名")
    p2 = await _patient(db, "C-10", "見本 新人")
    p3 = await _patient(db, "C-11", "見本 同行")
    await _baseline(
        db,
        [
            _row(p1, d(8), time(10), s["A"], s["B"]),
            _row(p2, d(8), time(11), s["A"], s["T"]),  # 2 人目が新人
            _row(
                p3,
                d(8),
                time(12),
                s["B"],
                companion_staff_id=s["T"].id,
                companion_staff_name=s["T"].name,
                companion_kind="trainee",
            ),
        ],
    )
    await _extract(db)
    c1, c2, c3 = await _cands(db)
    assert c1.flags == ["two_staff"] and c2.flags == [] and c3.flags == []
    rows = (await db.scalars(select(CancelCandidateStaff))).all()
    by_cand: dict = {}
    for r in rows:
        by_cand.setdefault(r.candidate_id, []).append(r)
    assert {(r.role, r.staff_id, r.counted) for r in by_cand[c1.id]} == {
        ("primary", s["A"].id, True),
        ("secondary", s["B"].id, True),
    }
    assert [r.staff_id for r in by_cand[c2.id]] == [s["A"].id]
    assert [r.staff_id for r in by_cand[c3.id]] == [s["B"].id]


@pytest.mark.asyncio
async def test_rerun_keeps_decisions_and_resolves_new_evidence(db, base) -> None:
    s = base["staff"]
    p1 = await _patient(db, "C-12", "見本 判定")
    p2 = await _patient(db, "C-13", "見本 未判定")
    await _baseline(
        db,
        [_row(p1, d(8), time(10), s["A"], s["B"]), _row(p2, d(9), time(10), s["A"])],
    )
    await _extract(db)
    c1, c2 = await _cands(db)
    await cc.decide(
        db,
        c1,
        user_id=None,
        decision="patient",
        note="ご家族の都合",
        counted_staff_ids=[s["A"].id],
        now=NOW,
    )
    await db.commit()

    out = await _extract(db)  # 何も変わっていない
    assert out["weeks"][0]["created"] == 0
    c1, c2 = await _cands(db)
    assert (c1.decision, c1.note, c1.status) == ("patient", "ご家族の都合", "open")
    counted = {
        r.staff_id: r.counted
        for r in (
            await db.scalars(
                select(CancelCandidateStaff)
                .where(CancelCandidateStaff.candidate_id == c1.id)
                .execution_options(populate_existing=True)
            )
        ).all()
    }
    assert counted == {s["A"].id: True, s["B"].id: False}

    # 後から行った証拠が見つかった: 判定済みは消さずに印・未判定は解決
    await _visit(db, p1, d(8), time(10), status="completed")
    await _visit(db, p2, d(9), time(11), status="completed")
    await _extract(db)
    c1, c2 = await _cands(db)
    assert c1.status == "open" and "evidence_found" in c1.flags and c1.evidence_date == d(8)
    assert c1.decision == "patient"
    assert (c2.status, c2.resolution) == ("resolved", "actual_found")
    assert len(await _cands(db)) == 2  # 1 訪問 1 行のまま


@pytest.mark.asyncio
async def test_actual_csv_confirms_and_resolves(db, base) -> None:
    s = base["staff"]
    p1 = await _patient(db, "C-14", "見本　実績")
    p2 = await _patient(db, "C-15", "見本 実績無し")
    await _baseline(db, [_row(p1, d(8), time(10), s["A"]), _row(p2, d(9), time(10), s["A"])])
    await _extract(db)
    assert len(await _cands(db, status="open")) == 2

    # 月の途中に読んだ実績: 証拠には使うが、確定にはしない
    await _actual_snapshot(db, [(8, "見本 実績", "10:30")], jst(14, 9))
    await _extract(db)
    (c2,) = await _cands(db, status="open")
    assert c2.patient_id == p2.id and c2.state == "provisional"
    (c1,) = await _cands(db, status="resolved")
    assert c1.resolution == "actual_found" and c1.evidence_time == time(10, 30)

    # 月の後に読んだ実績 → 確定
    await _actual_snapshot(db, [(8, "見本 実績", "10:30")], datetime(2027, 1, 2, 1, 0, tzinfo=UTC))
    await _extract(db)
    (c2,) = await _cands(db, status="open")
    assert c2.state == "confirmed"


@pytest.mark.asyncio
async def test_run_extraction_week_selection(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-16", "見本 週")
    await _baseline(db, [_row(p, d(8), time(10), s["A"])])
    await _baseline(db, [_row(p, d(15), time(10), s["A"])], week=date(2026, 12, 14))  # まだ途中
    await _baseline(db, [_row(p, date(2026, 10, 27), time(10), s["A"])], week=date(2026, 10, 26))
    out = await _extract(db)
    assert [w["week_start"] for w in out["weeks"]] == ["2026-12-07"]  # 古い週・途中の週は見ない
    for bad in (date(2026, 12, 8), date(2026, 12, 14), date(2026, 11, 30)):
        with pytest.raises(cc.ExtractWeekError):
            await cc.run_extraction(db, NOW, week_start=bad)
    out = await cc.run_extraction(db, NOW, week_start=date(2026, 10, 26))
    assert out["weeks"][0]["candidates"] == 1


@pytest.mark.asyncio
async def test_month_crossing_week_split_and_confirmed_per_month(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-30", "見本 月またぎ")
    week = date(2026, 11, 30)  # 11/30 (月)〜12/6 (日)
    await _baseline(
        db, [_row(p, date(2026, 11, 30), time(10), s["A"]), _row(p, d(2), time(10), s["A"])], week
    )
    # 11 月の実績は月の後に読んだ (確定)・12 月の実績はまだ無い
    await _actual_snapshot(db, [(10, "見本 別人", "10:00")], jst(2, 9), month="2026-11")
    await cc.run_extraction(db, NOW, week_start=week)
    await db.commit()
    nov, dec = await _cands(db)
    assert (nov.visit_date, nov.state) == (date(2026, 11, 30), "confirmed")
    assert (dec.visit_date, dec.state) == (d(2), "provisional")
    for c in (nov, dec):
        await cc.decide(db, c, user_id=None, decision="patient", now=NOW)
    await db.commit()

    r_nov = await cc.cancel_rates(db, "2026-11", now=NOW)
    r_dec = await cc.cancel_rates(db, "2026-12", now=NOW)
    assert r_nov["weeks_covered"] == ["2026-11-30"] and r_dec["weeks_covered"] == ["2026-11-30"]
    for r in (r_nov, r_dec):
        (a,) = r["staff"]
        assert (a["baseline_visits"], a["patient_cancels"]) == (1, 1)  # 月ごとに 1 件ずつ
    assert [
        c["visit_date"]
        for c in (await cc.list_candidates(db, "2026-11", only_undecided=False))["items"]
    ] == ["2026-11-30"]


@pytest.mark.asyncio
async def test_qr_near_jst_midnight_counts_for_jst_date(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-31", "見本 深夜")
    v = await _visit(db, p, d(9), time(9), primary_staff_id=s["A"].id)
    at = jst(9, 0, 10)  # 12/9 00:10 JST = 12/8 15:10 UTC
    assert at.date() == d(8)
    await _qr(db, v, at)
    await _baseline(db, [_row(p, d(8), time(10), s["A"]), _row(p, d(9), time(9), s["A"])])
    await _extract(db)
    (c,) = await _cands(db)
    assert (c.visit_date, c.status, c.resolution) == (d(8), "open", None)


@pytest.mark.asyncio
async def test_denominator_only_ended_and_extracted_weeks(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-32", "見本 分母")
    await _baseline(db, [_row(p, date(2026, 12, 1), time(10), s["A"])], week=date(2026, 11, 30))
    await _baseline(db, [_row(p, d(8), time(10), s["A"])])
    await _baseline(db, [_row(p, d(15), time(10), s["A"])], week=date(2026, 12, 14))  # まだ途中
    await cc.run_extraction(db, NOW, week_start=WEEK)  # 11/30 の週はまだ抜き出していない
    await db.commit()
    rates = await cc.cancel_rates(db, "2026-12", now=NOW)
    assert rates["weeks_covered"] == ["2026-12-07"]
    assert rates["weeks_pending"] == ["2026-11-30", "2026-12-14"]
    (a,) = rates["staff"]
    assert a["baseline_visits"] == 1
    detail = await cc.staff_cancel_detail(db, s["A"].id, "2026-12", now=NOW)
    assert [x["baseline_visits"] for x in detail["patients"]] == [1]

    await _extract(db)  # 11/30 の週も抜き出した → 数える
    rates = await cc.cancel_rates(db, "2026-12", now=NOW)
    assert rates["weeks_covered"] == ["2026-11-30", "2026-12-07"]
    assert rates["weeks_pending"] == ["2026-12-14"]
    assert rates["staff"][0]["baseline_visits"] == 2


@pytest.mark.asyncio
async def test_status_changed_at_null_is_not_flagged(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-33", "見本 不明", status="admitted")
    assert p.status_changed_at is None
    await _baseline(db, [_row(p, d(8), time(10), s["A"])])
    await _extract(db)
    (c,) = await _cands(db)
    assert c.flags == []


@pytest.mark.asyncio
async def test_recorded_day_status_flags_short_stay(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-34", "見本 短期")
    q = await _patient(db, "C-35", "見本 当日")
    await _baseline(db, [_row(p, d(10), time(10), s["A"]), _row(q, d(9), time(10), s["A"])])
    # 12/10 00:20 JST の cron: 当日 (12/10) は稼働中、前日 (12/9) は控えだけ
    assert await cc.record_day_facts(db, jst(10, 0, 20)) == 2
    await db.commit()
    # 12/10 の日中に入院し、12/11 の cron でまだ入院中 → 前日 (12/10) の控えを入院に
    p.status, p.status_changed_at = "admitted", jst(10, 8)
    await db.commit()
    assert await cc.record_day_facts(db, jst(11, 0, 20)) == 1
    await db.commit()
    # 12/12 に退院 (いまの状態だけでは分からない)
    p.status, p.status_changed_at = "active", jst(12, 9)
    await db.commit()
    rows = {
        r.patient_id: r
        for r in (
            await db.scalars(select(WeekBaselineVisit).execution_options(populate_existing=True))
        ).all()
    }
    assert rows[p.id].patient_status_on_day == "admitted"
    assert rows[q.id].patient_status_on_day == "active"
    assert rows[p.id].primary_is_trainee is False
    await _extract(db)
    by = {c.patient_id: c for c in await _cands(db)}
    assert by[p.id].flags == ["hospital_or_pause"] and by[q.id].flags == []


@pytest.mark.asyncio
async def test_yesterday_status_follows_end_of_day_both_ways(db, base) -> None:
    s = base["staff"]
    back = await _patient(db, "C-34b", "見本 退院", status="admitted", status_changed_at=jst(1, 9))
    gone = await _patient(db, "C-34c", "見本 入院")
    late = await _patient(db, "C-34d", "見本 夜中")
    await _baseline(
        db,
        [
            _row(back, d(10), time(15), s["A"]),
            _row(gone, d(10), time(15), s["A"]),
            _row(late, d(10), time(15), s["A"]),
        ],
    )
    # 12/10 00:20: 当日の控え (退院前なので入院中・ほかは稼働中)
    assert await cc.record_day_facts(db, jst(10, 0, 20)) == 3
    await db.commit()
    # 12/10 の日中に退院・入院。late は 12/11 になってから (00:10) 入院
    back.status, back.status_changed_at = "active", jst(10, 11)
    gone.status, gone.status_changed_at = "paused", jst(10, 13)
    late.status, late.status_changed_at = "admitted", jst(11, 0, 10)
    await db.commit()
    # 12/11 00:20: 前日 (12/10) はその日の終わりの状態へ (両方向)・今日変わった人は控えのまま
    assert await cc.record_day_facts(db, jst(11, 0, 20)) == 2
    await db.commit()
    rows = {
        r.patient_id: r.patient_status_on_day
        for r in (
            await db.scalars(select(WeekBaselineVisit).execution_options(populate_existing=True))
        ).all()
    }
    assert rows == {back.id: "active", gone.id: "paused", late.id: "active"}


@pytest.mark.asyncio
async def test_csv_name_only_staff_trainee_and_two_staff(db, base) -> None:
    s = base["staff"]
    p1 = await _patient(db, "C-60", "見本 名前新人")
    p2 = await _patient(db, "C-61", "見本 名前不明")
    p3 = await _patient(db, "C-62", "見本 名前二名")

    def named(p, t, second: str) -> dict:
        r = _row(p, d(8), t, s["A"])
        r.update(secondary_staff_id=None, secondary_staff_name=second)
        return r

    await _baseline(
        db,
        [
            named(p1, time(10), "見本 職員T"),  # 名前で新人と分かる (空白の違いはそろえる)
            named(p2, time(11), "見本 誰か"),  # 当たらない → 新人か分からない
            named(p3, time(12), "見本 職員B"),  # 名前で新人でないと分かる
        ],
    )
    await _extract(db)
    c1, c2, c3 = await _cands(db)
    rows = {
        r.patient_id: r
        for r in (
            await db.scalars(select(WeekBaselineVisit).execution_options(populate_existing=True))
        ).all()
    }
    assert rows[p1.id].secondary_is_trainee is True
    assert rows[p2.id].secondary_is_trainee is None
    assert rows[p3.id].secondary_is_trainee is False
    assert c1.flags == [] and c2.flags == [] and c3.flags == ["two_staff"]
    staff = await cc._staff_rows(db, [c1.id])
    assert [x.staff_id for x in staff[c1.id]] == [s["A"].id]


@pytest.mark.asyncio
async def test_csv_name_only_trainee_ignores_retired_namesake_and_retired_hit(db, base) -> None:
    """名前の当たりは辞めた人も含めて 1 人に決まり、その人が稼働中のときだけ控える."""
    s = base["staff"]
    office = base["office"]
    # 稼働中の新人 T と同じ名前の辞めた人がいる → 誰か決まらないので空のまま。
    db.add(Staff(name="見本　職員T", role="staff", primary_office_id=office.id, status="retired"))
    # 辞めた人だけに当たる名前 → 稼働中ではないので空のまま。
    db.add(
        Staff(
            name="見本　辞めた人",
            role="staff",
            primary_office_id=office.id,
            status="retired",
            is_trainee=True,
        )
    )
    await db.commit()
    p1 = await _patient(db, "C-63", "見本 同名")
    p2 = await _patient(db, "C-64", "見本 辞めた")

    def named(p, t, second: str) -> dict:
        r = _row(p, d(8), t, s["A"])
        r.update(secondary_staff_id=None, secondary_staff_name=second)
        return r

    await _baseline(db, [named(p1, time(10), "見本 職員T"), named(p2, time(11), "見本 辞めた人")])
    await _extract(db)
    rows = {
        r.patient_id: r
        for r in (
            await db.scalars(select(WeekBaselineVisit).execution_options(populate_existing=True))
        ).all()
    }
    assert rows[p1.id].secondary_is_trainee is None
    assert rows[p2.id].secondary_is_trainee is None


@pytest.mark.asyncio
async def test_note_only_change_keeps_decided_by_and_at(db, base) -> None:
    s = base["staff"]
    u1 = User(email="cc-keep1@example.com", password_hash=hash_password("pw"), role="admin")
    u2 = User(email="cc-keep2@example.com", password_hash=hash_password("pw"), role="admin")
    db.add_all([u1, u2])
    p = await _patient(db, "C-63", "見本 メモだけ")
    await _baseline(db, [_row(p, d(8), time(10), s["A"], s["B"])])
    await _extract(db)
    (c,) = await _cands(db)
    t1 = datetime(2026, 12, 15, 1, 0, tzinfo=UTC)
    await cc.decide(db, c, user_id=u1.id, decision="office", now=t1)
    await db.commit()
    later = datetime(2026, 12, 16, 1, 0, tzinfo=UTC)
    await cc.decide(db, c, user_id=u2.id, decision="office", note="一言", now=later)
    await cc.decide(
        db, c, user_id=u2.id, decision="office", counted_staff_ids=[s["A"].id], now=later
    )
    await db.commit()
    (c,) = await _cands(db)
    assert c.decided_by_user_id == u1.id
    assert c.decided_at.replace(tzinfo=c.decided_at.tzinfo or UTC) == t1
    assert c.note == "一言"
    hist = (
        await db.scalars(
            select(CancelCandidateDecision).where(CancelCandidateDecision.candidate_id == c.id)
        )
    ).all()
    assert len(hist) == 3
    await cc.decide(db, c, user_id=u2.id, decision="patient", now=later)
    await db.commit()
    (c,) = await _cands(db)
    assert c.decided_by_user_id == u2.id


@pytest.mark.asyncio
async def test_decision_null_clears_decided_by_and_at(db, base) -> None:
    s = base["staff"]
    u = User(email="cc-clear@example.com", password_hash=hash_password("pw"), role="admin")
    db.add(u)
    p = await _patient(db, "C-36", "見本 外す")
    await _baseline(db, [_row(p, d(8), time(10), s["A"])])
    await _extract(db)
    (c,) = await _cands(db)
    await cc.decide(db, c, user_id=u.id, decision="office", now=NOW)
    await db.commit()
    assert c.decided_by_user_id == u.id and c.decided_at is not None
    await cc.decide(db, c, user_id=u.id, decision=None, now=NOW)
    await db.commit()
    (c,) = await _cands(db)
    assert (c.decision, c.decided_by_user_id, c.decided_at) == (None, None, None)
    hist = (
        await db.scalars(
            select(CancelCandidateDecision).where(CancelCandidateDecision.candidate_id == c.id)
        )
    ).all()
    assert sorted((h.old_decision or "", h.new_decision or "") for h in hist) == [
        ("", "office"),
        ("office", ""),
    ]


@pytest.mark.asyncio
async def test_trainee_rule_same_for_candidates_and_denominator(db, base) -> None:
    s = base["staff"]
    p = await _patient(db, "C-37", "見本 新人一致")
    await _baseline(
        db,
        [
            _row(p, d(8), time(10), s["T"]),  # 新人だけ
            _row(p, d(9), time(10), s["A"], s["T"]),  # 2 人目が新人
            _row(p, d(10), time(10), s["B"]),
        ],
    )
    await _extract(db)
    # 抜き出しの後で、新人が新人でなくなり、B が新人になっても、控えた値で数える
    s["T"].is_trainee = False
    s["B"].is_trainee = True
    await db.commit()
    await _extract(db)
    c8, c9, c10 = await _cands(db)
    staff = await cc._staff_rows(db, [c8.id, c9.id, c10.id])
    assert staff.get(c8.id, []) == []
    assert [x.staff_id for x in staff[c9.id]] == [s["A"].id] and c9.flags == []
    assert [x.staff_id for x in staff[c10.id]] == [s["B"].id]
    for c in (c8, c9, c10):
        await cc.decide(db, c, user_id=None, decision="patient", now=NOW)
    await db.commit()
    rates = await cc.cancel_rates(db, "2026-12", now=NOW)
    by = {r["staff_id"]: r for r in rates["staff"]}
    assert str(s["T"].id) not in by
    assert (by[str(s["A"].id)]["baseline_visits"], by[str(s["A"].id)]["patient_cancels"]) == (1, 1)
    assert (by[str(s["B"].id)]["baseline_visits"], by[str(s["B"].id)]["patient_cancels"]) == (1, 1)


@pytest.mark.asyncio
async def test_extraction_conflict_is_retried_then_reported(db, base, monkeypatch) -> None:
    s = base["staff"]
    p = await _patient(db, "C-38", "見本 同時")
    await _baseline(db, [_row(p, d(8), time(10), s["A"])])
    real = cc.extract_week
    calls = {"n": 0}

    async def flaky(db_, baseline, now):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sa.exc.IntegrityError("insert", {}, Exception("unique"))
        return await real(db_, baseline, now)

    monkeypatch.setattr(cc, "extract_week", flaky)
    out = await _extract(db)
    assert out["weeks"][0]["candidates"] == 1 and calls["n"] == 2

    async def always(db_, baseline, now):
        raise sa.exc.IntegrityError("insert", {}, Exception("unique"))

    monkeypatch.setattr(cc, "extract_week", always)
    out = await _extract(db)
    assert out["weeks"] == [{"week_start": "2026-12-07", "error": "conflict"}]
    assert len(await _cands(db)) == 1


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def _bearer(u: User) -> dict[str, str]:
    token = create_access_token(subject=u.id, role=u.role, staff_id=u.staff_id)
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def users(db):
    admin = User(
        email="cc-admin@example.com",
        password_hash=hash_password("pw"),
        role="admin",
        display_name="見本 管理者",
    )
    staff_user = User(email="cc-staff@example.com", password_hash=hash_password("pw"), role="staff")
    db.add_all([admin, staff_user])
    await db.commit()
    return {"admin": _bearer(admin), "staff": _bearer(staff_user)}


@pytest.fixture
def api_clock(monkeypatch):
    from app.api.v1 import dashboard as dashboard_api

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: D102
            return NOW.astimezone(tz) if tz else NOW

    monkeypatch.setattr(dashboard_api, "datetime", _Clock)


@pytest.mark.asyncio
async def test_api_staff_forbidden(client, db, base, users) -> None:
    """一般は見込み・率を読める (2026-12-20 PO)。判定・抜き出しは admin だけ."""
    sid = base["staff"]["A"].id
    h = users["staff"]
    assert (await client.get("/api/v1/dashboard/cancel-candidates", headers=h)).status_code == 200
    res = await client.put(
        f"/api/v1/dashboard/cancel-candidates/{uuid.uuid4()}", json={"decision": None}, headers=h
    )
    assert res.status_code == 403
    assert (await client.get("/api/v1/dashboard/cancel-rates", headers=h)).status_code == 200
    assert (await client.get(f"/api/v1/dashboard/cancel-rates/{sid}", headers=h)).status_code == 200
    res = await client.post("/api/v1/dashboard/cancel-candidates/extract/run", headers=h)
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_api_flow(client, db, base, users, api_clock) -> None:
    s = base["staff"]
    h = users["admin"]
    p1 = await _patient(db, "C-20", "見本 一子")
    p2 = await _patient(db, "C-21", "見本 二子")
    p3 = await _patient(db, "C-22", "見本 三子")
    # 分母: A = 5 件 (1 人目 4・2 人目 1)、B = 2 件、C = 1 件、新人 T は数えない
    await _baseline(
        db,
        [
            _row(p1, d(8), time(10), s["A"], s["B"]),  # 見込み (2 名)
            _row(p2, d(9), time(10), s["A"]),  # 見込み
            _row(p3, d(10), time(10), s["A"], s["T"]),  # 見込み (新人は出さない)
            _row(p3, d(11), time(10), s["A"]),  # 行った
            _row(p2, d(12), time(10), s["C"], s["A"]),  # 行った
            _row(p1, d(13), time(10), s["B"]),  # 見込み → 未判定のまま
        ],
    )
    await _visit(db, p3, d(11), time(10), status="completed")
    await _visit(db, p2, d(12), time(10), status="completed")

    res = await client.post("/api/v1/dashboard/cancel-candidates/extract/run", headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["weeks"][0]["candidates"] == 4
    res = await client.post(
        "/api/v1/dashboard/cancel-candidates/extract/run",
        params={"week_start": "2026-12-14"},
        headers=h,
    )
    assert res.status_code == 422

    res = await client.get(
        "/api/v1/dashboard/cancel-candidates", params={"month": "2026-12"}, headers=h
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["month"] == "2026-12" and body["undecided_count"] == 4
    items = body["items"]
    assert [i["visit_date"] for i in items] == [
        "2026-12-08",
        "2026-12-09",
        "2026-12-10",
        "2026-12-13",
    ]
    first = items[0]
    assert set(first) == {
        "id",
        "week_start",
        "visit_date",
        "start_time",
        "end_time",
        "patient",
        "staff",
        "flags",
        "state",
        "decision",
        "note",
        "decided_by_name",
        "decided_at",
    }
    assert first["start_time"] == "10:00" and first["end_time"] == "11:00"
    assert first["patient"] == {"id": str(p1.id), "name": "見本 一子"}
    assert first["flags"] == ["two_staff"] and first["state"] == "provisional"
    assert [(x["staff_id"], x["role"], x["counted"]) for x in first["staff"]] == [
        (str(s["A"].id), "primary", True),
        (str(s["B"].id), "secondary", True),
    ]
    assert [x["staff_id"] for x in items[2]["staff"]] == [str(s["A"].id)]  # 新人なし
    assert res.json()["month"] == "2026-12"
    bad_month = await client.get(
        "/api/v1/dashboard/cancel-candidates", params={"month": "2026-13"}, headers=h
    )
    assert bad_month.status_code == 422

    url = "/api/v1/dashboard/cancel-candidates/{}"
    # 判定: 2 名のうち A だけを数える・患者様の都合
    res = await client.put(
        url.format(first["id"]),
        json={"decision": "patient", "note": "体調", "counted_staff_ids": [str(s["A"].id)]},
        headers=h,
    )
    assert res.status_code == 200, res.text
    item = res.json()
    assert item["decision"] == "patient" and item["note"] == "体調"
    assert item["decided_by_name"] == "見本 管理者" and item["decided_at"].startswith("2026-12-15")
    assert [x["counted"] for x in item["staff"]] == [True, False]
    # 選び直し (メモは省くとそのまま)
    res = await client.put(url.format(first["id"]), json={"decision": "office"}, headers=h)
    assert res.status_code == 200 and res.json()["note"] == "体調"
    assert res.json()["decision"] == "office"
    res = await client.put(url.format(items[1]["id"]), json={"decision": "patient"}, headers=h)
    res = await client.put(url.format(items[2]["id"]), json={"decision": "not_cancel"}, headers=h)
    assert res.status_code == 200

    hist = (
        await db.scalars(
            select(CancelCandidateDecision)
            .where(CancelCandidateDecision.candidate_id == uuid.UUID(first["id"]))
            .order_by(CancelCandidateDecision.changed_at, CancelCandidateDecision.new_decision)
        )
    ).all()
    assert len(hist) == 2
    assert {(h_.old_decision, h_.new_decision) for h_ in hist} == {
        (None, "patient"),
        ("patient", "office"),
    }
    assert any(h_.old_counted == sorted([str(s["A"].id), str(s["B"].id)]) for h_ in hist)

    # 誤り
    assert (
        await client.put(url.format(first["id"]), json={"decision": "x"}, headers=h)
    ).status_code == 422
    res = await client.put(
        url.format(first["id"]),
        json={"decision": "patient", "counted_staff_ids": [str(s["C"].id)]},
        headers=h,
    )
    assert res.status_code == 422
    res = await client.put(url.format(uuid.uuid4()), json={"decision": None}, headers=h)
    assert res.status_code == 404

    res = await client.get(
        "/api/v1/dashboard/cancel-candidates",
        params={"month": "2026-12", "only_undecided": "true"},
        headers=h,
    )
    assert [i["visit_date"] for i in res.json()["items"]] == ["2026-12-13"]

    # 率
    res = await client.get("/api/v1/dashboard/cancel-rates", params={"month": "2026-12"}, headers=h)
    assert res.status_code == 200, res.text
    rates = res.json()
    assert rates["undecided_count"] == 1 and rates["weeks_covered"] == ["2026-12-07"]
    by = {r["staff_id"]: r for r in rates["staff"]}
    assert str(s["T"].id) not in by
    a = by[str(s["A"].id)]
    assert (
        a["baseline_visits"],
        a["patient_cancels"],
        a["office_cancels"],
        a["total_cancels"],
    ) == (
        5,
        1,
        1,
        2,
    )
    assert (a["rate_patient"], a["rate_office"], a["rate_total"], a["undecided"]) == (
        0.2,
        0.2,
        0.4,
        0,
    )
    b = by[str(s["B"].id)]  # 2 名の見込みは数えない (外した)・12/13 は未判定
    assert (b["baseline_visits"], b["total_cancels"], b["rate_total"], b["undecided"]) == (
        2,
        0,
        0.0,
        1,
    )
    c = by[str(s["C"].id)]
    assert (c["baseline_visits"], c["rate_total"]) == (1, 0.0)
    assert rates["staff"][0]["staff_id"] == str(s["A"].id)  # 率の高い順

    res = await client.get(
        f"/api/v1/dashboard/cancel-rates/{s['A'].id}", params={"month": "2026-12"}, headers=h
    )
    assert res.status_code == 200, res.text
    detail = res.json()
    assert detail["name"] == s["A"].name and detail["month"] == "2026-12"
    pts = {x["patient_id"]: x for x in detail["patients"]}
    assert (pts[str(p1.id)]["office_cancels"], pts[str(p1.id)]["baseline_visits"]) == (1, 1)
    assert (pts[str(p2.id)]["patient_cancels"], pts[str(p2.id)]["baseline_visits"]) == (1, 2)
    assert (pts[str(p3.id)]["total_cancels"], pts[str(p3.id)]["baseline_visits"]) == (0, 2)
    assert detail["patients"][-1]["patient_id"] == str(p3.id)
    res = await client.get(f"/api/v1/dashboard/cancel-rates/{uuid.uuid4()}", headers=h)
    assert res.status_code == 404

    # 別の月は空・率は分母 0 で null
    res = await client.get("/api/v1/dashboard/cancel-rates", params={"month": "2027-01"}, headers=h)
    assert res.json()["staff"] == [] and res.json()["weeks_covered"] == []


def test_rate_is_null_when_no_baseline() -> None:
    assert cc._rate(0, 0) is None
    assert cc._rate(1, 4) == 0.25


# ---------------------------------------------------------------------------
# migration 0116
# ---------------------------------------------------------------------------


def _load(name: str) -> object:
    path = _BACKEND_ROOT / "alembic" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"migration_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_migration_0116_revision_chain_single_head() -> None:
    cfg = Config(str(_BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    rev = script.get_revision("0116_cancel_candidates")
    assert rev is not None and rev.down_revision == "0115_week_baselines"
    assert len(list(script.get_heads())) == 1


def test_migration_0116_sqlite_roundtrip(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'migration_0116.db'}")
    m115 = _load("0115_week_baselines")
    m116 = _load("0116_cancel_candidates")
    tables = {"cancel_candidates", "cancel_candidate_staff", "cancel_candidate_decisions"}

    def run(step) -> None:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                step()

    with engine.begin() as conn:  # 外部キーの先 (users) だけ置く
        conn.execute(sa.text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
    run(m115.upgrade)
    run(m116.upgrade)
    assert tables <= set(inspect(engine).get_table_names())
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO week_baselines (id, week_start, taken_at, trigger_kind) "
                "VALUES ('h1', '2026-12-07', '2026-12-07 00:00:00', 'no_sms_monday')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO week_baseline_visits (id, baseline_id, visit_date, start_time) "
                "VALUES ('r1', 'h1', '2026-12-08', '10:00:00')"
            )
        )
    ins = (
        "INSERT INTO cancel_candidates (id, baseline_visit_id, week_start, visit_date, start_time,"
        " state, status, flags, decision, extracted_at, refreshed_at) VALUES ('{id}', 'r1',"
        " '2026-12-07', '2026-12-08', '10:00:00', '{state}', 'open', '[]', {decision},"
        " '2026-12-15 00:00:00', '2026-12-15 00:00:00')"
    )
    with engine.begin() as conn:
        conn.execute(sa.text(ins.format(id="c1", state="provisional", decision="NULL")))
    for bad in (
        ins.format(id="c2", state="provisional", decision="NULL"),  # 同じ予定に 2 行
    ):
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as conn:
                conn.execute(sa.text(bad))
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM cancel_candidates"))
    for bad in (
        ins.format(id="c3", state="other", decision="NULL"),
        ins.format(id="c4", state="provisional", decision="'maybe'"),
    ):
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as conn:
                conn.execute(sa.text(bad))

    added = {"patient_status_on_day", "primary_is_trainee", "secondary_is_trainee"}
    assert added <= {c["name"] for c in inspect(engine).get_columns("week_baseline_visits")}
    head_cols = {c["name"] for c in inspect(engine).get_columns("week_baselines")}
    assert "candidates_extracted_at" in head_cols

    run(m116.downgrade)
    assert not (tables & set(inspect(engine).get_table_names()))
    assert not (added & {c["name"] for c in inspect(engine).get_columns("week_baseline_visits")})
    head_cols = {c["name"] for c in inspect(engine).get_columns("week_baselines")}
    assert "candidates_extracted_at" not in head_cols
    with engine.connect() as conn:  # 控えの行は残る
        assert conn.execute(sa.text("SELECT count(*) FROM week_baseline_visits")).scalar() == 1
    run(m116.upgrade)
    assert tables <= set(inspect(engine).get_table_names())
    engine.dispose()
