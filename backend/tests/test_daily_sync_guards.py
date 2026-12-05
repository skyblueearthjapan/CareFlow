"""今日の同期の守り (段階 1b・kaipoke-daily-sync-design-2026-12-05 §5-2・§5-4・§4-4)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from app.services.kaipoke.daily_sync.guards import (
    UNKNOWN_LABELS,
    CourseDayVisit,
    MissingVisitEvidence,
    PlanDeleteAdd,
    can_send_plan,
    course_takeover_reason,
    event_business_id,
    is_started,
    jst_today,
    missing_visit_reason,
    name_reason,
    pair_event_delete_adds,
    pair_plan_delete_adds,
    pairs_to_review,
    pin_reason,
    review_reason,
    trainee_move_reason,
    untouchable_reason,
)

# JST 2026-12-07 (月) 08:30 = UTC 2026-12-06 (日) 23:30。
JST_0830_MON = datetime(2026, 12, 6, 23, 30, tzinfo=UTC)
MON = date(2026, 12, 7)
SUN = date(2026, 12, 6)


# --- JST の今日 ---------------------------------------------------------------------


def test_jst_today_at_8am_is_next_day_of_utc() -> None:
    """JST 8 時台は UTC では前の日。今日は JST の日にする。"""
    assert JST_0830_MON.date() == SUN  # UTC の日付だと取り違える
    assert jst_today(JST_0830_MON) == MON
    assert jst_today(datetime(2026, 12, 7, 0, 0, tzinfo=UTC)) == MON  # JST 9:00
    assert jst_today(datetime(2026, 12, 7, 15, 0, tzinfo=UTC)) == date(2026, 12, 8)  # JST 0:00
    jst = timezone(timedelta(hours=9))
    assert jst_today(datetime(2026, 12, 7, 8, 30, tzinfo=jst)) == MON


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError):
        jst_today(datetime(2026, 12, 7, 8, 30))


def test_is_started_uses_jst_clock() -> None:
    # JST 8:30 の時点: 今日 (月) の 8:00 は開始済み・9:00 はまだ。昨日 (日) は過去。
    assert is_started(MON, time(8, 0), JST_0830_MON)
    assert is_started(MON, time(8, 30), JST_0830_MON)  # ちょうども開始済み
    assert not is_started(MON, time(9, 0), JST_0830_MON)
    assert is_started(SUN, time(23, 0), JST_0830_MON)
    assert not is_started(date(2026, 12, 8), time(0, 0), JST_0830_MON)


def test_untouchable_reason() -> None:
    tue = date(2026, 12, 8)
    assert untouchable_reason(tue, time(9, 0), JST_0830_MON, checked_in=True) == "checked_in"
    assert untouchable_reason(SUN, time(23, 59), JST_0830_MON, checked_in=False) == "past"
    assert untouchable_reason(MON, time(8, 0), JST_0830_MON, checked_in=False) == "started"
    assert untouchable_reason(MON, time(9, 0), JST_0830_MON, checked_in=False) is None
    assert untouchable_reason(tue, time(9, 0), JST_0830_MON, checked_in=False) is None


def test_can_send_plan_today_and_past_are_not_sendable() -> None:
    assert not can_send_plan(MON, JST_0830_MON)  # 今日 (JST) は送れない
    assert not can_send_plan(SUN, JST_0830_MON)  # 過去
    assert can_send_plan(date(2026, 12, 8), JST_0830_MON)
    # UTC の日付 (日曜) で決めると月曜を「明日」と取り違えて送ってしまう。
    assert not can_send_plan(MON, JST_0830_MON)


def test_can_send_plan_date_change() -> None:
    # 月をまたぐ日の変更は送らない。
    assert not can_send_plan(date(2027, 1, 4), JST_0830_MON, before_date=date(2026, 12, 31))
    # 動かす前が今日・過去でも送らない。
    assert not can_send_plan(date(2026, 12, 9), JST_0830_MON, before_date=MON)
    assert can_send_plan(date(2026, 12, 9), JST_0830_MON, before_date=date(2026, 12, 8))


# --- 人が見る -----------------------------------------------------------------------


def test_pin_reason() -> None:
    assert pin_reason(movability_locked=True, week_pinned=True) == "pinned_locked"
    assert pin_reason(movability_locked=False, week_pinned=True) == "pinned_week"
    assert pin_reason(movability_locked=False, week_pinned=False) is None


def test_course_takeover_blocked_when_any_visit_started_or_checked_in() -> None:
    later = CourseDayVisit(MON, time(13, 0), checked_in=False)
    started = CourseDayVisit(MON, time(8, 0), checked_in=False)
    checked = CourseDayVisit(MON, time(14, 0), checked_in=True)
    assert course_takeover_reason([later], JST_0830_MON) is None
    assert course_takeover_reason([later, started], JST_0830_MON) == "course_takeover_started"
    assert course_takeover_reason([later, checked], JST_0830_MON) == "course_takeover_started"
    tomorrow = CourseDayVisit(date(2026, 12, 8), time(8, 0), checked_in=False)
    assert course_takeover_reason([tomorrow], JST_0830_MON) is None


def test_trainee_and_name_reasons() -> None:
    assert (
        trainee_move_reason(has_trainee_accompaniment=True, from_course="A", to_course="B")
        == "trainee_course_move"
    )
    assert (
        trainee_move_reason(has_trainee_accompaniment=True, from_course="A", to_course="A") is None
    )
    assert (
        trainee_move_reason(has_trainee_accompaniment=False, from_course="A", to_course="B") is None
    )
    assert name_reason(1) is None
    assert name_reason(0) == "ambiguous_name"
    assert name_reason(2) == "ambiguous_name"
    assert review_reason(None, "pinned_week", "ambiguous_name") == "pinned_week"
    assert review_reason(None, None) is None


# --- 「消して足す」の組 ---------------------------------------------------------------


def _pd(key: str, action: str, d: date, hh: int, mm: int = 0, patient: str = "山田花子"):
    return PlanDeleteAdd(key, action, patient, d, time(hh, mm))  # type: ignore[arg-type]


def test_pair_plan_delete_adds_nearest_one_to_one() -> None:
    """9:00 と 10:00 の add に 9:40 の delete → 近い 10:00 と組む (先着で組まない)。"""
    changes = [
        _pd("a9", "add", MON, 9, 0),
        _pd("a10", "add", MON, 10, 0),
        _pd("d940", "delete", MON, 9, 40),
    ]
    assert pair_plan_delete_adds(changes) == [("d940", "a10")]


def test_pair_plan_delete_adds_date_change_same_week_only() -> None:
    changes = [
        _pd("d", "delete", MON, 10),
        _pd("a_same_week", "add", date(2026, 12, 10), 10),
        _pd("a_next_week", "add", date(2026, 12, 14), 10),
        _pd("a_other", "add", MON, 10, patient="鈴木一郎"),
    ]
    assert pair_plan_delete_adds(changes) == [("d", "a_same_week")]


def test_pair_untouchable_sends_whole_pair_to_review() -> None:
    pairs = [("d1", "a1"), ("d2", "a2")]
    assert pairs_to_review(pairs, {"a1"}) == {"d1", "a1"}
    assert pairs_to_review(pairs, set()) == set()


def test_pair_event_delete_adds_same_business_id_same_week() -> None:
    deleted = ["B1:S1:2026-12-07", "B2:S1:2026-12-07", "B3:S1:bad"]
    added = ["B1:S2:2026-12-07", "B2:S1:2026-12-14", "B3:S1:2026-12-07"]
    assert pair_event_delete_adds(deleted, added) == [("B1:S1:2026-12-07", "B1:S2:2026-12-07")]
    assert event_business_id("B1:S1:2026-12-07") == "B1"


# --- 向き不明の理由 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [
        (MissingVisitEvidence(replaced_inbound=True, soft_deleted=True), "replaced_inbound"),
        (MissingVisitEvidence(restored_snapshot=True), "restored_snapshot"),
        (MissingVisitEvidence(soft_deleted=True), "pooled"),
        (MissingVisitEvidence(relink_ambiguous=True, replaced_inbound=True), "relink_ambiguous"),
        (MissingVisitEvidence(), "visit_missing"),
    ],
)
def test_missing_visit_reason(evidence: MissingVisitEvidence, reason: str) -> None:
    assert missing_visit_reason(evidence) == reason
    assert UNKNOWN_LABELS[reason]


def test_unknown_labels_match_design_wording() -> None:
    assert UNKNOWN_LABELS["replaced_inbound"] == "置換の取り込みで作り直されました"
    assert UNKNOWN_LABELS["pooled"] == "プールへ移しました（予定は論理削除）"
    assert UNKNOWN_LABELS["restored_snapshot"] == "写しから戻しました"
    assert UNKNOWN_LABELS["kaipoke_ambiguous"] == "カイポケの行を 1 つに決められません"
