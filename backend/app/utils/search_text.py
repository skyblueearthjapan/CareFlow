"""探す文字のそろえ方 (画面の ``frontend/lib/search-normalize.ts`` と同じ決まり)。

画面の探す欄は、かなの違いを気にせずに当てる (search-ui-unify-design-2026-12-05)。
サーバーで探す欄も同じそろえ方にして、画面ごとに当たり方が変わらないようにする。

* :func:`normalize_for_search` — 全角／半角をそろえ (NFKC)、空白を除き、
  ひらがなをカタカナにし、英字を小文字にする。人の名前のように短い文字を
  Python の中で比べるときに使う。
* :func:`search_variants` — SQL の ``ILIKE`` で長い文 (要約・文字起こし) を探すとき用。
  列の側はそろえられないので、探す文字の側を「そのまま・NFKC・空白なし・カタカナ・
  ひらがな」の形に広げ、どれかに当たればよいとする。
"""

from __future__ import annotations

import re
import unicodedata

# ひらがな (ぁ〜ゖ・ゝゞ) ↔ カタカナ (ァ〜ヶ・ヽヾ) は 0x60 ずれている。
_HIRAGANA = [*range(0x3041, 0x3097), 0x309D, 0x309E]
_HIRA_TO_KATA = {cp: cp + 0x60 for cp in _HIRAGANA}
_KATA_TO_HIRA = {cp + 0x60: cp for cp in _HIRAGANA}
_SPACES = re.compile(r"\s+")


def normalize_for_search(text: str | None) -> str:
    """探すための形にそろえる (NFKC・空白を除く・ひらがな→カタカナ・casefold)。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = _SPACES.sub("", s)
    return s.translate(_HIRA_TO_KATA).casefold()


def matches_search_text(needle: str, fields: tuple[str | None, ...]) -> bool:
    """そろえ済みの ``needle`` が、どれかの欄 (そろえる前) に入っているか。"""
    return any(needle in normalize_for_search(f) for f in fields if f)


def search_variants(text: str) -> list[str]:
    """``ILIKE`` に渡す探す文字の形 (重なりは除く・空は除く・元の順)。

    大文字・小文字は ``ILIKE`` が見るので、ここではかな・全角半角・空白だけを広げる。
    """
    base = unicodedata.normalize("NFKC", text).strip()
    compact = _SPACES.sub("", base)
    candidates = [
        text.strip(),
        base,
        compact,
        base.translate(_HIRA_TO_KATA),
        base.translate(_KATA_TO_HIRA),
        compact.translate(_HIRA_TO_KATA),
        compact.translate(_KATA_TO_HIRA),
    ]
    return [c for c in dict.fromkeys(candidates) if c]
