"""探す文字のそろえ方 (画面の lib/search-normalize と同じ決まり・search-ui-unify-design-2026-12-05)。"""

from __future__ import annotations

from app.utils.search_text import matches_search_text, normalize_for_search, search_variants


def test_normalize_matches_the_frontend_rules() -> None:
    # 全角英数 → 半角・小文字。
    assert normalize_for_search("ＡＢＣ１２３") == "abc123"
    # 半角カナ → 全角カナ (NFKC)。
    assert normalize_for_search("ﾔﾏﾀﾞ") == "ヤマダ"
    # ひらがな → カタカナ (ゝゞ も)。
    assert normalize_for_search("やまだ ゝゞ") == "ヤマダヽヾ"
    # 空白 (全角の空白・改行も) を除く。
    assert normalize_for_search("山田　花子\n") == "山田花子"
    assert normalize_for_search(None) == ""
    assert normalize_for_search("") == ""


def test_matches_search_text_ignores_kana_width_spaces_and_case() -> None:
    needle = normalize_for_search("やまだ はなこ")
    assert matches_search_text(needle, ("ヤマダ　ハナコ", None))
    assert matches_search_text(needle, (None, "ﾔﾏﾀﾞﾊﾅｺ"))
    assert not matches_search_text(needle, ("ヤマダ タロウ",))
    assert matches_search_text(normalize_for_search("Abc"), ("xABCx",))


def test_search_variants_cover_kana_and_width_without_duplicates() -> None:
    variants = search_variants(" じょくそう ケア ")
    assert "じょくそう ケア" in variants
    assert "ジョクソウ ケア" in variants
    assert "じょくそう けあ" in variants
    assert "ジョクソウケア" in variants
    assert "じょくそうけあ" in variants
    assert len(variants) == len(set(variants))
    assert "" not in variants
    # 半角カナは全角へ。
    assert "ジョク" in search_variants("ｼﾞｮｸ")
