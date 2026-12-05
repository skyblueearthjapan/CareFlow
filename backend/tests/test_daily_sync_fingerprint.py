"""今日の同期の指紋 (段階 1b・kaipoke-daily-sync-design-2026-12-05 §4-2・§5-6)."""

from __future__ import annotations

from datetime import date, time

import pytest

from app.services.kaipoke.daily_sync.fingerprint import (
    ABSENT_FINGERPRINT,
    event_facts,
    event_fingerprint,
    normalize_text,
    plan_facts_from_csv_row,
    plan_fingerprint,
    plan_fingerprint_from_csv_row,
)

MONTH = date(2026, 12, 1)


def _row(over: dict[str, str] | None = None) -> dict[str, str]:
    row = {
        "職員名１": "田中　看護師",
        "職種１": "看護師",
        "職員名２": "",
        "職種２": "",
        "同行２": "",
        "職員名３": "",
        "職種３": "",
        "同行３": "",
        "事業所名": "稲毛",
        "日付": "7",
        "曜日": "月",
        "利用者": "山田　花子",
        "業務種別": "医療保険",
        "サービス内容": "精神基本療養費Ⅰ・正看",
        "開始時間": "10:00",
        "終了時間": "10:35",
        "提供時間（分）": "35",
        "備考": "",
    }
    row.update(over or {})
    return row


def test_facts_from_csv_row() -> None:
    facts = plan_facts_from_csv_row(_row(), MONTH)
    assert facts.visit_date == date(2026, 12, 7)
    assert facts.patient == "山田花子"
    assert (facts.start, facts.end) == ("10:00", "10:35")
    assert facts.staff == ("田中看護師",)
    assert facts.companions == ()
    # 文言は NFKC でそろえる (Ⅰ → I)。らく助の側も同じにそろうので比べられる。
    assert (facts.service, facts.business) == (normalize_text("精神基本療養費Ⅰ・正看"), "医療保険")


def test_fingerprint_is_64_hex_and_stable() -> None:
    fp = plan_fingerprint_from_csv_row(_row(), MONTH)
    assert len(fp) == 64 and int(fp, 16) >= 0
    assert fp == plan_fingerprint_from_csv_row(_row(), MONTH)


def test_fingerprint_ignores_spelling_differences() -> None:
    """全角半角・空白・時刻の書き方・異体字・担当なし '-' では変わらない。"""
    base = plan_fingerprint_from_csv_row(_row(), MONTH)
    variant = _row(
        {
            "利用者": "山田 花子 ",
            "開始時間": "10:00:00",
            "終了時間": "10:35",
            "職員名１": "田中 看護師",
            "職員名２": "-",
            "備考": "メモ",  # 指紋に入れない列
        }
    )
    assert plan_fingerprint_from_csv_row(variant, MONTH) == base
    assert plan_fingerprint_from_csv_row(_row({"開始時間": "9:00"}), MONTH) == (
        plan_fingerprint_from_csv_row(_row({"開始時間": "09:00"}), MONTH)
    )


@pytest.mark.parametrize(
    "over",
    [
        {"日付": "8"},
        {"利用者": "鈴木　一郎"},
        {"開始時間": "10:30"},
        {"終了時間": "11:00"},
        {"職員名１": "佐藤　看護師"},
        {"職員名２": "佐藤　看護師"},  # 2 名訪問になった
        {"職員名３": "佐藤　看護師"},
        {"サービス内容": "精神基本療養費Ⅰ・准看"},  # 請求区分
        {"業務種別": "介護保険"},  # サービスの種類
    ],
)
def test_fingerprint_changes_with_each_field(over: dict[str, str]) -> None:
    assert plan_fingerprint_from_csv_row(_row(over), MONTH) != plan_fingerprint_from_csv_row(
        _row(), MONTH
    )


def test_companion_is_not_the_same_as_second_staff() -> None:
    """同行 (新人・2 名) の印が付いた担当 2 は、2 名訪問の担当 2 と別の指紋になる。"""
    second = plan_facts_from_csv_row(_row({"職員名２": "佐藤　看護師"}), MONTH)
    companion = plan_facts_from_csv_row(_row({"職員名２": "佐藤　看護師", "同行２": "○"}), MONTH)
    assert second.staff == ("田中看護師", "佐藤看護師") and second.companions == ()
    assert companion.staff == ("田中看護師",) and companion.companions == ("佐藤看護師",)
    assert plan_fingerprint(second) != plan_fingerprint(companion)


def test_companion_mark_real_csv_values() -> None:
    """カイポケの CSV (2026-12) の同行２・同行３ は '' か '○' だけ。'○' だけを同行として見る。"""
    row = _row({"職員名２": "佐藤", "同行２": "○", "職員名３": "鈴木", "同行３": ""})
    facts = plan_facts_from_csv_row(row, MONTH)
    assert facts.staff == ("田中看護師", "鈴木")
    assert facts.companions == ("佐藤",)


@pytest.mark.parametrize("mark", ["-", "×", "0", " "])
def test_non_circle_mark_is_not_companion(mark: str) -> None:
    facts = plan_facts_from_csv_row(_row({"職員名２": "佐藤", "同行２": mark}), MONTH)
    assert facts.staff == ("田中看護師", "佐藤")
    assert facts.companions == ()


def test_companions_order_does_not_matter() -> None:
    a = _row({"職員名２": "佐藤", "同行２": "○", "職員名３": "鈴木", "同行３": "○"})
    b = _row({"職員名２": "鈴木", "同行２": "○", "職員名３": "佐藤", "同行３": "○"})
    assert plan_fingerprint_from_csv_row(a, MONTH) == plan_fingerprint_from_csv_row(b, MONTH)


def test_absent_and_bad_day() -> None:
    assert plan_fingerprint(None) == ABSENT_FINGERPRINT
    with pytest.raises(ValueError):
        plan_facts_from_csv_row(_row({"日付": ""}), MONTH)
    with pytest.raises(ValueError):
        plan_facts_from_csv_row(_row({"日付": "31"}), date(2026, 11, 1))  # 11 月に 31 日は無い


def test_event_fingerprint() -> None:
    base = event_facts(
        staff="s1",
        event_date=date(2026, 12, 7),
        start=time(9, 0),
        end="9:30",
        kind="会議",
        title="朝会",
        memo="",
    )
    same = event_facts(
        staff="s1",
        event_date=date(2026, 12, 7),
        start="09:00",
        end="09:30",
        kind="会議",
        title=" 朝会 ",
        memo=None,
    )
    assert event_fingerprint(base) == event_fingerprint(same)
    for over in (
        {"staff": "s2"},
        {"event_date": date(2026, 12, 8)},
        {"start": "09:15"},
        {"end": "10:00"},
        {"kind": "研修"},
        {"title": "夕会"},
        {"memo": "持ち物あり"},
    ):
        kwargs = {
            "staff": "s1",
            "event_date": date(2026, 12, 7),
            "start": "09:00",
            "end": "09:30",
            "kind": "会議",
            "title": "朝会",
            "memo": "",
            **over,
        }
        assert event_fingerprint(event_facts(**kwargs)) != event_fingerprint(base), over
    assert event_fingerprint(None) == ABSENT_FINGERPRINT
    assert event_fingerprint(base) != plan_fingerprint_from_csv_row(_row(), MONTH)
