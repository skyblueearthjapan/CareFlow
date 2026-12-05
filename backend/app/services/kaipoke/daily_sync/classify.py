"""3 つの姿の見分け (5 通り) と、一覧の既定の印と向き (§3-2・§4-1・§5-6).

| カイポケ (今) | らく助 (今) | 見分け | 一覧 |
|---|---|---|---|
| 基準と違う | 基準と同じ | ``kaipoke_changed`` | A (⇩・印あり) |
| 基準と同じ | 基準と違う | ``local_changed`` | B (⇧・印あり。今日と過去は送れない) |
| 基準と違う | 基準と違う | ``both_changed`` | 向きを選ぶ (⇩・印あり) |
| 同じ | 同じ | ``in_sync`` | 出さない (基準を進める) |
| 結べない | — | ``unknown`` | 向きを選ぶ (印なし・向きなし) |

両方が変わっても、らく助とカイポケが**同じ中身**になっていれば ``in_sync`` (その場で
基準を進める・§4-3)。らく助の側は ``visit_id`` で引いた今の指紋を渡す (あいまいな照合は
しない)。今の指紋が ``None`` = 訪問が見つからない (結び直せなかった) は ``unknown``。
訪問が残っていて取消になったときだけ、らく助の指紋は ``ABSENT_FINGERPRINT`` になり、
``local_changed`` (B の削除) として出る。

DB は見ない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from app.services.kaipoke.daily_sync.guards import UnknownReason

Outcome = Literal["kaipoke_changed", "local_changed", "both_changed", "in_sync", "unknown"]
OUTCOMES: Final[tuple[Outcome, ...]] = (
    "kaipoke_changed",
    "local_changed",
    "both_changed",
    "in_sync",
    "unknown",
)
ListKind = Literal[
    "plan_in",
    "plan_out",
    "event",
    "conflict",
    "unknown",
    "review",
    "untouchable",
]
Direction = Literal["in", "out"]


@dataclass(frozen=True)
class Classification:
    outcome: Outcome
    #: ``unknown`` のときの理由 (画面の文言は ``guards.UNKNOWN_LABELS``)。
    unknown_reason: UnknownReason | None = None


def classify(
    *,
    base_local: str | None,
    base_kaipoke: str | None,
    local_now: str | None,
    kaipoke_now: str | None,
    local_missing_reason: UnknownReason = "visit_missing",
) -> Classification:
    """基準 (らく助・カイポケの指紋) と今の 2 つを比べて 5 通りに分ける。

    * ``base_local`` / ``base_kaipoke`` が ``None`` = 基準が無い → ``unknown`` (``no_base``)。
    * ``kaipoke_now`` が ``None`` = カイポケの行を 1 つに決められない → ``unknown``。
      カイポケで消えた行は ``ABSENT_FINGERPRINT`` で渡す (変わった、として見る)。
    * ``local_now`` が ``None`` = 基準の訪問が見つからない → ``unknown``
      (理由は ``local_missing_reason``・``guards.missing_visit_reason`` で決める)。
    """
    if base_local is None or base_kaipoke is None:
        return Classification("unknown", "no_base")
    if kaipoke_now is None:
        return Classification("unknown", "kaipoke_ambiguous")
    if local_now is None:
        return Classification("unknown", local_missing_reason)
    # 今の 2 つが同じなら、基準からどちらが動いていても、もうそろっている (基準を進める)。
    if local_now == kaipoke_now:
        return Classification("in_sync")
    kaipoke_changed = kaipoke_now != base_kaipoke
    local_changed = local_now != base_local
    if kaipoke_changed and local_changed:
        return Classification("both_changed")
    if kaipoke_changed:
        return Classification("kaipoke_changed")
    if local_changed:
        return Classification("local_changed")
    return Classification("in_sync")


@dataclass(frozen=True)
class Mark:
    """一覧の 1 行の既定 (一覧・向き・印・「昨日見送った」・理由)。"""

    list_kind: ListKind
    direction: Direction | None
    checked: bool
    skipped_yesterday: bool = False
    #: 灰色にする・人が見るなどの理由 (英字の印。画面の文言は呼び出し側)。
    reason: str | None = None


def plan_mark(
    outcome: Outcome,
    *,
    untouchable: str | None = None,
    review: str | None = None,
    can_send: bool = True,
    skipped_yesterday: bool = False,
    unknown_reason: str | None = None,
) -> Mark | None:
    """予定の行の既定 (§3-2)。``in_sync`` は出さない (``None``)。

    優先: 触れない (打刻済み・開始済み・過ぎた日) → 人が見る → 5 通りの既定。
    * 触れない・人が見る・向き不明は、印を付けない。向き不明は「昨日見送った」でも
      印を付けない (Q2 の例外)。
    * B (らく助で変えた) で送れない (今日・過去・月をまたぐ日の変更) 行は、印を付けず
      ``not_sendable`` (灰色) にする。事務所がカイポケで手で合わせる。
    * 印を外して見送った行は、次の日も印の付いた形で ``skipped_yesterday`` を付けて出す。
    """
    if outcome == "in_sync":
        return None
    if untouchable is not None:
        return Mark("untouchable", None, False, reason=untouchable)
    if review is not None:
        return Mark("review", None, False, reason=review)
    if outcome == "unknown":
        return Mark("unknown", None, False, reason=unknown_reason)
    if outcome == "kaipoke_changed":
        return Mark("plan_in", "in", True, skipped_yesterday)
    if outcome == "both_changed":
        # PO の決まり: 両方で変えたときはカイポケが正 (⇩)。⇧ は人が選べる (明日以降だけ)。
        return Mark("conflict", "in", True, skipped_yesterday)
    # local_changed
    if not can_send:
        return Mark("plan_out", "out", False, reason="not_sendable")
    return Mark("plan_out", "out", True, skipped_yesterday)


EventLocalSource = Literal["manual", "fixed", "kaipoke"]
EventLocalChange = Literal["added", "changed", "deleted"]


def event_mark(
    outcome: Outcome,
    *,
    local_change: EventLocalChange | None = None,
    local_source: EventLocalSource | None = None,
    can_send_edit: bool = False,
    can_send_delete: bool = False,
    untouchable: str | None = None,
    review: str | None = None,
    skipped_yesterday: bool = False,
    unknown_reason: str | None = None,
) -> Mark | None:
    """イベントの行の既定 (§5-6 の表)。

    * カイポケで足した・変えた・消した → ⇩・印あり。両方で変えた → ⇩・印あり。
    * らく助で足した: ``manual`` は ⇧・印あり、``fixed`` (固定のイベント・朝会など) は
      ⇧・**印なし** (9 月に朝会が二重になった形を避ける)。
    * らく助で変えた・消した: カイポケ側の口 (``can_send_edit`` / ``can_send_delete``) が
      まだ無ければ「人が見る」(カイポケで直してください)。口があれば ⇧・印あり。
    * 向き不明 → 印なし・向きなし。
    """
    if outcome == "in_sync":
        return None
    if untouchable is not None:
        return Mark("untouchable", None, False, reason=untouchable)
    if review is not None:
        return Mark("review", None, False, reason=review)
    if outcome == "unknown":
        return Mark("unknown", None, False, reason=unknown_reason)
    if outcome in ("kaipoke_changed", "both_changed"):
        kind: ListKind = "event" if outcome == "kaipoke_changed" else "conflict"
        return Mark(kind, "in", True, skipped_yesterday)
    # local_changed
    if local_change == "added":
        if local_source == "fixed":
            return Mark("event", "out", False, skipped_yesterday, reason="fixed_event")
        return Mark("event", "out", True, skipped_yesterday)
    if local_change == "changed" and not can_send_edit:
        return Mark("review", None, False, reason="event_edit_not_supported")
    if local_change == "deleted" and not can_send_delete:
        return Mark("review", None, False, reason="event_delete_not_supported")
    if local_change is None:
        # どう変えたか分からない変更は送らない (安全側)。
        return Mark("review", None, False, reason="event_change_unknown")
    return Mark("event", "out", True, skipped_yesterday)


__all__ = [
    "OUTCOMES",
    "Classification",
    "Direction",
    "EventLocalChange",
    "EventLocalSource",
    "ListKind",
    "Mark",
    "Outcome",
    "classify",
    "event_mark",
    "plan_mark",
]
