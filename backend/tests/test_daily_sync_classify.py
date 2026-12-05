"""3 つの姿の見分けと既定の印 (段階 1b・kaipoke-daily-sync-design-2026-12-05 §3-2・§4・§5-6)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.services.kaipoke.daily_sync.classify import OUTCOMES, Mark, classify, event_mark, plan_mark
from app.services.kaipoke.daily_sync.fingerprint import ABSENT_FINGERPRINT
from app.services.kaipoke.daily_sync.guards import can_send_plan

B_L, B_K = "base-local", "base-kaipoke"


# --- 3 つの姿の 5 通り ------------------------------------------------------------


@pytest.mark.parametrize(
    ("local_now", "kaipoke_now", "outcome"),
    [
        (B_L, "kaipoke-new", "kaipoke_changed"),
        ("local-new", B_K, "local_changed"),
        ("local-new", "kaipoke-new", "both_changed"),
        (B_L, B_K, "in_sync"),
        ("same-new", "same-new", "in_sync"),  # 両方が同じ中身へ変わった → その場で進める
    ],
)
def test_classify_three_way(local_now: str, kaipoke_now: str, outcome: str) -> None:
    c = classify(base_local=B_L, base_kaipoke=B_K, local_now=local_now, kaipoke_now=kaipoke_now)
    assert c.outcome == outcome
    assert c.unknown_reason is None


@pytest.mark.parametrize(
    ("local_now", "kaipoke_now"),
    [
        (B_K, B_K),  # らく助だけ動いたが、カイポケの今の姿と同じになった
        (B_L, B_L),  # カイポケだけ動いたが、らく助の今の姿と同じになった
        (ABSENT_FINGERPRINT, ABSENT_FINGERPRINT),  # 両方で消えた
    ],
)
def test_classify_equal_now_is_in_sync_before_one_side_changed(
    local_now: str, kaipoke_now: str
) -> None:
    """今の 2 つが同じなら、片方だけ基準から動いていても in_sync (送る・取り込むを出さない)。"""
    c = classify(base_local=B_L, base_kaipoke=B_K, local_now=local_now, kaipoke_now=kaipoke_now)
    assert c.outcome == "in_sync"


def test_classify_unknown_cases() -> None:
    no_base = classify(base_local=None, base_kaipoke=None, local_now="x", kaipoke_now="y")
    assert (no_base.outcome, no_base.unknown_reason) == ("unknown", "no_base")
    ambiguous = classify(base_local=B_L, base_kaipoke=B_K, local_now=B_L, kaipoke_now=None)
    assert (ambiguous.outcome, ambiguous.unknown_reason) == ("unknown", "kaipoke_ambiguous")
    gone = classify(
        base_local=B_L,
        base_kaipoke=B_K,
        local_now=None,
        kaipoke_now=B_K,
        local_missing_reason="replaced_inbound",
    )
    assert (gone.outcome, gone.unknown_reason) == ("unknown", "replaced_inbound")
    assert set(OUTCOMES) == {
        "kaipoke_changed",
        "local_changed",
        "both_changed",
        "in_sync",
        "unknown",
    }


def test_missing_visit_is_unknown_not_a_b_delete() -> None:
    """基準の訪問が消えて結び直せない → 向き不明 (B の削除にはしない・§4-4)。"""
    c = classify(base_local=B_L, base_kaipoke=B_K, local_now=None, kaipoke_now=B_K)
    assert c.outcome == "unknown"
    mark = plan_mark(c.outcome, unknown_reason=c.unknown_reason)
    assert mark == Mark("unknown", None, False, reason="visit_missing")


def test_cancelled_visit_is_b_delete_and_kaipoke_delete_is_a() -> None:
    """訪問が残って取消になったときだけ B (らく助で消した)。カイポケで消えた行は A。"""
    local_cancel = classify(
        base_local=B_L, base_kaipoke=B_K, local_now=ABSENT_FINGERPRINT, kaipoke_now=B_K
    )
    assert local_cancel.outcome == "local_changed"
    kaipoke_delete = classify(
        base_local=B_L, base_kaipoke=B_K, local_now=B_L, kaipoke_now=ABSENT_FINGERPRINT
    )
    assert kaipoke_delete.outcome == "kaipoke_changed"


# --- 予定の既定の印と向き ----------------------------------------------------------


def test_plan_mark_defaults() -> None:
    assert plan_mark("kaipoke_changed") == Mark("plan_in", "in", True)
    assert plan_mark("local_changed") == Mark("plan_out", "out", True)
    assert plan_mark("both_changed") == Mark("conflict", "in", True)  # カイポケが正
    assert plan_mark("unknown") == Mark("unknown", None, False)
    assert plan_mark("in_sync") is None


def test_plan_mark_unknown_is_never_checked_even_if_skipped_yesterday() -> None:
    """向き不明は印なし・向きなし。昨日見送った・らく助で変えた訪問でも印を付けない。"""
    mark = plan_mark("unknown", skipped_yesterday=True, unknown_reason="pooled")
    assert mark is not None
    assert (mark.checked, mark.direction, mark.skipped_yesterday) == (False, None, False)


@pytest.mark.parametrize("outcome", ["kaipoke_changed", "local_changed", "both_changed"])
def test_plan_mark_skipped_yesterday_comes_back_checked(outcome: str) -> None:
    mark = plan_mark(outcome, skipped_yesterday=True)  # type: ignore[arg-type]
    assert mark is not None
    assert mark.checked is True
    assert mark.skipped_yesterday is True


def test_plan_mark_b_today_and_past_are_not_sendable() -> None:
    now = datetime(2026, 12, 6, 23, 30, tzinfo=UTC)  # JST 12/7 (月) 8:30
    today = date(2026, 12, 7)
    for d, sendable in ((today, False), (date(2026, 12, 6), False), (date(2026, 12, 8), True)):
        mark = plan_mark("local_changed", can_send=can_send_plan(d, now))
        assert mark is not None
        assert mark.checked is sendable
        assert mark.reason == (None if sendable else "not_sendable")
        assert mark.list_kind == "plan_out"


@pytest.mark.parametrize("outcome", ["kaipoke_changed", "local_changed", "both_changed"])
def test_plan_mark_untouchable_and_review_are_never_checked(outcome: str) -> None:
    untouchable = plan_mark(outcome, untouchable="checked_in", skipped_yesterday=True)  # type: ignore[arg-type]
    assert untouchable == Mark("untouchable", None, False, reason="checked_in")
    for reason in (
        "pinned_locked",
        "pinned_week",
        "course_takeover_started",
        "trainee_course_move",
    ):
        review = plan_mark(outcome, review=reason)  # type: ignore[arg-type]
        assert review == Mark("review", None, False, reason=reason)


def test_plan_mark_untouchable_wins_over_review() -> None:
    mark = plan_mark("kaipoke_changed", untouchable="started", review="pinned_week")
    assert mark is not None and mark.list_kind == "untouchable"


# --- イベントの既定の向き ----------------------------------------------------------


def test_event_mark_defaults() -> None:
    assert event_mark("kaipoke_changed") == Mark("event", "in", True)
    assert event_mark("both_changed") == Mark("conflict", "in", True)
    assert event_mark("unknown") == Mark("unknown", None, False)
    assert event_mark("in_sync") is None
    assert event_mark("local_changed", local_change="added", local_source="manual") == Mark(
        "event", "out", True
    )


def test_event_mark_fixed_event_is_unchecked() -> None:
    """固定のイベント (朝会など) をらく助で足した行は印なし (9 月の朝会の二重を避ける)。"""
    mark = event_mark("local_changed", local_change="added", local_source="fixed")
    assert mark == Mark("event", "out", False, reason="fixed_event")


def test_event_mark_edit_and_delete_go_to_review_until_kaipoke_supports_them() -> None:
    edit = event_mark("local_changed", local_change="changed")
    delete = event_mark("local_changed", local_change="deleted")
    assert edit == Mark("review", None, False, reason="event_edit_not_supported")
    assert delete == Mark("review", None, False, reason="event_delete_not_supported")
    assert event_mark("local_changed", local_change="changed", can_send_edit=True) == Mark(
        "event", "out", True
    )
    assert event_mark("local_changed", local_change="deleted", can_send_delete=True) == Mark(
        "event", "out", True
    )
    unknown_change = event_mark("local_changed")
    assert unknown_change is not None and unknown_change.list_kind == "review"
