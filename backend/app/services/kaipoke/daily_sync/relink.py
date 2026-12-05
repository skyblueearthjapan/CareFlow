"""指紋がぴったり同じときだけ結ぶ (§4-4 結び直し・§4-5 月の始まり・§5-6 イベント).

あいまいな照合はしない。結ぶのは、同じ指紋が**左右にちょうど 1 つずつ**あるときだけ。
同じ指紋が片方に 2 つ以上あれば、どれと結ぶか決められないので結ばない
(``ambiguous``)。相手が無ければ ``no_match``。結べなかった行は向き不明 (印なし) にする。
「予定として無い」の指紋 (``ABSENT_FINGERPRINT``) と空の指紋では結ばない。

DB は見ない。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field
from typing import Literal, TypeGuard

from app.services.kaipoke.daily_sync.fingerprint import ABSENT_FINGERPRINT

UnmatchedReason = Literal["no_match", "ambiguous", "no_fingerprint"]


@dataclass
class ExactMatch[L: Hashable, R: Hashable]:
    """ぴったり同じ指紋で結んだ結果。"""

    pairs: dict[L, R] = field(default_factory=dict)
    left_unmatched: dict[L, UnmatchedReason] = field(default_factory=dict)
    right_unmatched: dict[R, UnmatchedReason] = field(default_factory=dict)


def _usable(fp: str | None) -> TypeGuard[str]:
    return bool(fp) and fp != ABSENT_FINGERPRINT


def match_exact[L: Hashable, R: Hashable](
    left: Mapping[L, str | None], right: Mapping[R, str | None]
) -> ExactMatch[L, R]:
    """``{鍵: 指紋}`` どうしを、指紋がぴったり同じで左右に 1 つずつのときだけ結ぶ。"""
    left_by_fp: dict[str, list[L]] = defaultdict(list)
    right_by_fp: dict[str, list[R]] = defaultdict(list)
    result: ExactMatch[L, R] = ExactMatch()
    for left_key, left_fp in left.items():
        if _usable(left_fp):
            left_by_fp[left_fp].append(left_key)
        else:
            result.left_unmatched[left_key] = "no_fingerprint"
    for right_key, right_fp in right.items():
        if _usable(right_fp):
            right_by_fp[right_fp].append(right_key)
        else:
            result.right_unmatched[right_key] = "no_fingerprint"
    for fp, lkeys in left_by_fp.items():
        rkeys = right_by_fp.get(fp, [])
        if len(lkeys) == 1 and len(rkeys) == 1:
            result.pairs[lkeys[0]] = rkeys[0]
            continue
        reason: UnmatchedReason = "no_match" if not rkeys else "ambiguous"
        for lk in lkeys:
            result.left_unmatched[lk] = reason if len(lkeys) == 1 else "ambiguous"
    matched_right = set(result.pairs.values())
    for fp, rkeys in right_by_fp.items():
        has_left = fp in left_by_fp
        for rk in rkeys:
            if rk in matched_right:
                continue
            result.right_unmatched[rk] = "ambiguous" if has_left else "no_match"
    return result


def relink_missing_visits[L: Hashable, R: Hashable](
    missing_bases: Mapping[L, str | None], free_visits: Mapping[R, str | None]
) -> ExactMatch[L, R]:
    """基準の訪問が消えたとき、基準の無い訪問から**らく助の指紋がぴったり同じもの**を探す。

    ``missing_bases`` = ``{基準の行の鍵: 基準のらく助の指紋}``、``free_visits`` =
    ``{基準の無い訪問の visit_id: 今のらく助の指紋}``。結べた組は基準の ``visit_id`` を
    書き換える。結べなかった基準は向き不明 (``B`` の削除にはしない・§4-4)。
    """
    return match_exact(missing_bases, free_visits)


__all__ = ["ExactMatch", "UnmatchedReason", "match_exact", "relink_missing_visits"]
