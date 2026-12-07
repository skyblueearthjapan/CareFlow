"""services/kaipoke/actual_gap.py — 実績だけ時刻が変わった訪問の判定 (純粋な関数).

正典: docs/plans/inbound-actual-gap-design-2026-12-07.md §2・§4。
"""

from __future__ import annotations

import uuid
from datetime import date

from app.services.kaipoke.actual_gap import (
    GapVisit,
    find_actual_gaps,
    month_dated_rows,
    week_dated_rows,
)
from app.services.kaipoke.plan_actual_compare import PARow

MON = date(2026, 12, 7)
TODAY = date(2026, 12, 7)
TUE = date(2026, 12, 8)


def _row(
    d: date,
    patient: str,
    staff1: str,
    start: str,
    end: str,
    staff2: str = "-",
    business: str = "医療保険",
) -> tuple[date, PARow]:
    return (
        d,
        PARow(
            day=d.day,
            patient=patient,
            staff1=staff1,
            staff2=staff2,
            start=start,
            end=end,
            service="訪問看護",
            business=business,
        ),
    )


def _visit(
    d: date, patient: str, start: str, end: str, *staff: str, vid: uuid.UUID | None = None
) -> GapVisit:
    return GapVisit(
        id=vid or uuid.uuid4(),
        visit_date=d,
        patient_name=patient,
        start=start,
        end=end,
        staff_names=tuple(staff),
    )


def test_time_gap_is_listed() -> None:
    """12/7 本名さん・加藤様: 予定 16:35〜17:10 / 実績 15:30〜16:05 → 1 件。"""
    v = _visit(MON, "加藤 花子", "16:35", "17:10", "本名 さくら")
    res = find_actual_gaps(
        [_row(MON, "加藤　花子", "本名　さくら", "16:35", "17:10")],
        [_row(MON, "加藤　花子", "本名　さくら", "15:30", "16:05")],
        [v],
        set(),
        TODAY,
    )
    assert len(res.gaps) == 1
    g = res.gaps[0]
    assert g.visit_id == v.id
    assert (g.plan_start, g.plan_end, g.actual_start, g.actual_end) == (
        "16:35",
        "17:10",
        "15:30",
        "16:05",
    )
    assert g.staff_name == "本名　さくら"
    assert res.unmatched == 0


def test_match_staff_diff_plan_only_actual_only_not_listed() -> None:
    visits = [
        _visit(MON, "A様", "09:00", "09:30", "職員1"),
        _visit(MON, "B様", "10:00", "10:30", "職員1"),
        _visit(MON, "C様", "11:00", "11:30", "職員1"),
    ]
    res = find_actual_gaps(
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),  # 一致
            _row(MON, "B様", "職員1", "10:00", "10:30"),  # 担当違い
            _row(MON, "C様", "職員1", "11:00", "11:30"),  # 予定のみ
        ],
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),
            _row(MON, "B様", "職員2", "10:00", "10:30"),
            _row(MON, "D様", "職員1", "13:00", "13:30"),  # 実績のみ
        ],
        visits,
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 0


def test_staff_and_time_both_differ_not_listed() -> None:
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員2", "10:00", "10:30")],
        [_visit(MON, "A様", "09:00", "09:30", "職員1")],
        set(),
        TODAY,
    )
    assert res.gaps == []


def test_checked_in_visit_excluded() -> None:
    v = _visit(MON, "A様", "09:00", "09:30", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員1", "10:00", "10:30")],
        [v],
        {v.id},
        TODAY,
    )
    assert res.gaps == []
    assert res.checked_in == 1
    # 実績に合わせると答えた分を「合わせ直さなかった」と知らせるため、ずれの中身は残す (§8)
    assert [(g.visit_id, g.actual_start) for g in res.checked_in_gaps] == [(v.id, "10:00")]


def test_checked_in_visit_at_actual_time_is_not_a_checked_in_gap() -> None:
    v = _visit(MON, "A様", "09:00", "09:30", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員1", "09:00", "09:40")],
        [_visit(MON, "A様", "09:00", "09:40", "職員1", vid=v.id)],
        {v.id},
        TODAY,
    )
    assert res.checked_in == 1
    assert res.checked_in_gaps == []


def test_future_days_not_checked() -> None:
    res = find_actual_gaps(
        [_row(TUE, "A様", "職員1", "09:00", "09:30")],
        [_row(TUE, "A様", "職員1", "10:00", "10:30")],
        [_visit(TUE, "A様", "09:00", "09:30", "職員1")],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 0


def test_same_patient_twice_a_day_paired_correctly() -> None:
    """午前・午後の 2 回: 午後は一致、午前だけ時刻ズレ → 午前の訪問だけが出る。"""
    am = _visit(MON, "A様", "09:00", "09:30", "職員1")
    pm = _visit(MON, "A様", "14:00", "14:30", "職員1")
    res = find_actual_gaps(
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),
            _row(MON, "A様", "職員1", "14:00", "14:30"),
        ],
        [
            _row(MON, "A様", "職員1", "14:00", "14:30"),
            _row(MON, "A様", "職員1", "09:40", "10:10"),
        ],
        [pm, am],
        set(),
        TODAY,
    )
    assert [g.visit_id for g in res.gaps] == [am.id]
    assert res.gaps[0].actual_start == "09:40"


def test_twice_a_day_with_one_actual_is_not_listed() -> None:
    """同じ方・同じ職員の 1 日 2 回 (9:00・14:00) に実績が 14:20 の 1 行だけ。

    貪欲に組むと「9:00 → 14:20」になりうる。どちらの回か決まらないので出さず、
    ``unmatched`` に数える。
    """
    am = _visit(MON, "A様", "09:00", "09:30", "職員1")
    pm = _visit(MON, "A様", "14:00", "14:30", "職員1")
    res = find_actual_gaps(
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),
            _row(MON, "A様", "職員1", "14:00", "14:30"),
        ],
        [_row(MON, "A様", "職員1", "14:20", "14:50")],
        [am, pm],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 1


def test_duplicate_plan_rows_not_listed() -> None:
    """予定側に同じ担当・同じ時刻の行が 2 本 (重複) → 組み違えのおそれがあるので出さない。"""
    v = _visit(MON, "A様", "09:00", "09:30", "職員1")
    res = find_actual_gaps(
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),
            _row(MON, "A様", "職員1", "09:00", "09:30"),
        ],
        [
            _row(MON, "A様", "職員1", "10:00", "10:30"),
            _row(MON, "A様", "職員1", "11:00", "11:30"),
        ],
        [v],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 2


def test_two_person_staff_swap_is_not_a_gap() -> None:
    """2 名訪問で職員名１・２が入れ替わっただけ (時刻は同じ) → 出さない。"""
    v = _visit(MON, "A様", "09:00", "09:30", "職員1", "職員2")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30", staff2="職員2")],
        [_row(MON, "A様", "職員2", "09:00", "09:30", staff2="職員1")],
        [v],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 0


def test_two_person_swap_with_time_gap_maps_to_the_one_visit() -> None:
    v = _visit(MON, "A様", "09:00", "09:30", "職員2", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30", staff2="職員2")],
        [_row(MON, "A様", "職員2", "10:00", "10:30", staff2="職員1")],
        [v],
        set(),
        TODAY,
    )
    assert [g.visit_id for g in res.gaps] == [v.id]
    assert res.gaps[0].staff_name == "職員1・職員2"


def test_legacy_pair_rows_pick_primary() -> None:
    """古い 2 名訪問 (1 人 1 行): 主担当が合う方の訪問に決める。"""
    v1 = _visit(MON, "A様", "09:00", "09:30", "職員1", "職員2")
    v2 = _visit(MON, "A様", "09:00", "09:30", "職員2", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30", staff2="職員2")],
        [_row(MON, "A様", "職員1", "10:00", "10:30", staff2="職員2")],
        [v2, v1],
        set(),
        TODAY,
    )
    assert [g.visit_id for g in res.gaps] == [v1.id]


def test_already_aligned_not_listed() -> None:
    """一度合わせた後: 訪問は実績の時刻にある (予定の写しは古いまま) → 出さない。"""
    v = _visit(MON, "A様", "10:00", "10:30", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員1", "10:00", "10:30")],
        [v],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.already_aligned == 1
    assert res.unmatched == 0


def test_visit_end_already_at_actual() -> None:
    """開始は同じで終わりだけ違う → 訪問の終わりが実績にそろっていれば出さない。"""
    v = _visit(MON, "A様", "09:00", "09:45", "職員1")
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員1", "09:00", "09:45")],
        [v],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.already_aligned == 1


def test_unmatched_counted() -> None:
    """らく助に当たる訪問が無い (担当が違う・無い) → 出さずに数える。"""
    res = find_actual_gaps(
        [
            _row(MON, "A様", "職員1", "09:00", "09:30"),
            _row(MON, "B様", "職員1", "11:00", "11:30"),
        ],
        [
            _row(MON, "A様", "職員1", "10:00", "10:30"),
            _row(MON, "B様", "職員1", "12:00", "12:30"),
        ],
        [_visit(MON, "A様", "09:00", "09:30", "職員9")],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 2


def test_ambiguous_visits_counted_unmatched() -> None:
    """同じ方・同じ時刻・同じ担当の訪問が 2 件 → 1 件に決まらない。"""
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30")],
        [_row(MON, "A様", "職員1", "10:00", "10:30")],
        [
            _visit(MON, "A様", "09:00", "09:30", "職員1"),
            _visit(MON, "A様", "09:00", "09:30", "職員1"),
        ],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 1


def test_event_rows_ignored() -> None:
    res = find_actual_gaps(
        [_row(MON, "A様", "職員1", "09:00", "09:30", business="個別業務")],
        [_row(MON, "A様", "職員1", "10:00", "10:30", business="個別業務")],
        [_visit(MON, "A様", "09:00", "09:30", "職員1")],
        set(),
        TODAY,
    )
    assert res.gaps == []
    assert res.unmatched == 0


def test_dated_rows_week_and_month() -> None:
    """月をまたぐ週: 週の CSV は日の数字で決まり、月の CSV は別の月の同じ日を混ぜない。"""
    week_start = date(2026, 11, 30)
    rows = [
        PARow(day=30, patient="A", staff1="x", staff2="", start="", end="", service=""),
        PARow(day=1, patient="A", staff1="x", staff2="", start="", end="", service=""),
        PARow(day=15, patient="A", staff1="x", staff2="", start="", end="", service=""),
    ]
    assert [d for d, _ in week_dated_rows(rows, week_start)] == [
        date(2026, 11, 30),
        date(2026, 12, 1),
    ]
    assert [d for d, _ in month_dated_rows(rows, year=2026, month=11, week_start=week_start)] == [
        date(2026, 11, 30)
    ]
    assert [d for d, _ in month_dated_rows(rows, year=2026, month=12, week_start=week_start)] == [
        date(2026, 12, 1)
    ]
