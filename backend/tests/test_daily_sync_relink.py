"""ぴったり同じ指紋だけで結ぶ (段階 1b・kaipoke-daily-sync-design-2026-12-05 §4-4・§4-5・§5-6)."""

from __future__ import annotations

from datetime import date

from app.services.kaipoke.daily_sync.classify import classify, plan_mark
from app.services.kaipoke.daily_sync.fingerprint import (
    ABSENT_FINGERPRINT,
    plan_fingerprint_from_csv_row,
)
from app.services.kaipoke.daily_sync.relink import match_exact, relink_missing_visits

MONTH = date(2026, 12, 1)


def _csv(day: str, start: str, staff: str = "田中　看護師") -> dict[str, str]:
    return {
        "職員名１": staff,
        "日付": day,
        "利用者": "山田　花子",
        "業務種別": "医療保険",
        "サービス内容": "精神基本療養費Ⅰ・正看",
        "開始時間": start,
        "終了時間": "11:00",
    }


def test_relink_recreated_visit_by_exact_fingerprint() -> None:
    """置換・写しからの戻しで作り直された訪問を、指紋がぴったり同じなら結び直す。"""
    fp = plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH)
    other = plan_fingerprint_from_csv_row(_csv("8", "10:00"), MONTH)
    result = relink_missing_visits({"base-1": fp}, {"new-visit": fp, "other-visit": other})
    assert result.pairs == {"base-1": "new-visit"}
    assert result.left_unmatched == {}
    assert result.right_unmatched == {"other-visit": "no_match"}


def test_relink_does_not_use_fuzzy_matching() -> None:
    """時刻が少し違うだけでも結ばない (あいまいな照合はしない)。"""
    base = plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH)
    near = plan_fingerprint_from_csv_row(_csv("7", "10:05"), MONTH)
    result = relink_missing_visits({"base-1": base}, {"v": near})
    assert result.pairs == {}
    assert result.left_unmatched == {"base-1": "no_match"}


def test_relink_ambiguous_is_not_linked() -> None:
    fp = plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH)
    two_visits = relink_missing_visits({"base-1": fp}, {"v1": fp, "v2": fp})
    assert two_visits.pairs == {}
    assert two_visits.left_unmatched == {"base-1": "ambiguous"}
    assert two_visits.right_unmatched == {"v1": "ambiguous", "v2": "ambiguous"}
    two_bases = relink_missing_visits({"b1": fp, "b2": fp}, {"v1": fp})
    assert two_bases.pairs == {}
    assert two_bases.left_unmatched == {"b1": "ambiguous", "b2": "ambiguous"}
    assert two_bases.right_unmatched == {"v1": "ambiguous"}


def test_unlinked_base_becomes_unknown_not_b_delete() -> None:
    """結び直せなければ向き不明 (印なし)。「らく助で消した」(B) にはしない。"""
    base_local = plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH)
    base_kaipoke = base_local
    result = relink_missing_visits({"base-1": base_local}, {})
    assert result.left_unmatched == {"base-1": "no_match"}
    c = classify(
        base_local=base_local,
        base_kaipoke=base_kaipoke,
        local_now=None,  # 結び直せなかった
        kaipoke_now=base_kaipoke,
        local_missing_reason="replaced_inbound",
    )
    mark = plan_mark(c.outcome, unknown_reason=c.unknown_reason)
    assert mark is not None
    assert (mark.list_kind, mark.checked, mark.direction) == ("unknown", False, None)
    assert mark.reason == "replaced_inbound"


def test_month_start_links_only_exact_rows() -> None:
    """月の始まり: らく助の訪問とカイポケの行は、指紋がぴったり同じときだけ結ぶ。残りは向き不明。"""
    visits = {
        "v1": plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH),
        "v2": plan_fingerprint_from_csv_row(_csv("8", "10:00"), MONTH),
        "v3": plan_fingerprint_from_csv_row(_csv("9", "10:00"), MONTH),
    }
    kaipoke_rows = {
        "r1": plan_fingerprint_from_csv_row(_csv("7", "10:00"), MONTH),
        "r2": plan_fingerprint_from_csv_row(_csv("8", "10:00", staff="佐藤　看護師"), MONTH),
        "r3": plan_fingerprint_from_csv_row(_csv("9", "10:00"), MONTH),
        "r4": plan_fingerprint_from_csv_row(_csv("9", "10:00"), MONTH),  # 同じ行が 2 つ
    }
    result = match_exact(visits, kaipoke_rows)
    assert result.pairs == {"v1": "r1"}
    assert result.left_unmatched == {"v2": "no_match", "v3": "ambiguous"}
    assert result.right_unmatched == {"r2": "no_match", "r3": "ambiguous", "r4": "ambiguous"}


def test_absent_and_empty_fingerprints_never_link() -> None:
    result = match_exact({"a": ABSENT_FINGERPRINT, "b": None, "c": ""}, {"x": ABSENT_FINGERPRINT})
    assert result.pairs == {}
    assert result.left_unmatched == {
        "a": "no_fingerprint",
        "b": "no_fingerprint",
        "c": "no_fingerprint",
    }
    assert result.right_unmatched == {"x": "no_fingerprint"}


def test_event_base_links_manual_event_only_when_exact() -> None:
    """イベントの基準: manual の行はカイポケの行と指紋がぴったり同じときだけ結ぶ。"""
    from app.services.kaipoke.daily_sync.fingerprint import event_facts, event_fingerprint

    def fp(start: str) -> str:
        return event_fingerprint(
            event_facts(staff="s1", event_date=date(2026, 12, 7), start=start, end="10:00")
        )

    result = match_exact(
        {"manual-1": fp("09:00"), "manual-2": fp("09:30")},
        {"B1:S1:2026-12-07": fp("09:00")},
    )
    assert result.pairs == {"manual-1": "B1:S1:2026-12-07"}
    assert result.left_unmatched == {"manual-2": "no_match"}
