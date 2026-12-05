"""今日の同期の守り (§3-2・§4-4・§5-2・§5-4・§5-6).

* 「今日」「開始済み」は **JST** で決める。JST 0:00〜8:59 は UTC では前の日なので、
  UTC の日付を使うと「今日」を 1 日取り違える (今の手の取り込みの ``now.date()`` の罠)。
* 触れない行 (打刻済み・開始済み・過去の日) は、どの一覧でも印を付けない。
* 「人が見る」に回すもの: ピン (赤 = ``locked``・青 = ``week_pinned``)、コースの担当の交代で
  そのコースのその日に打刻済み・開始済みの訪問があるもの、新人の同行が付いた訪問の
  コースをまたぐ移動、名簿で 1 人に決まらない利用者・職員。
* 「消して足す」(予定: 区分と時刻の同時の変更・日の変更／イベント: 同じ業務 ID の同じ週)
  は 1 組として扱い、片方でも触れない行に当たれば組ごと「人が見る」にする。
* 向き不明の理由を画面の文言にする。

DB は見ない。
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final, Literal
from zoneinfo import ZoneInfo

JST: Final = ZoneInfo("Asia/Tokyo")

UntouchableReason = Literal["checked_in", "past", "started"]
ReviewReason = Literal[
    "pinned_locked",
    "pinned_week",
    "course_takeover_started",
    "trainee_course_move",
    "ambiguous_name",
    "pair_untouchable",
]
UnknownReason = Literal[
    "no_base",
    "replaced_inbound",
    "pooled",
    "restored_snapshot",
    "visit_missing",
    "relink_ambiguous",
    "kaipoke_ambiguous",
    "month_start_differs",
    "month_start_local_only",
    "month_start_kaipoke_only",
]

#: 触れない理由の画面の文言。
UNTOUCHABLE_LABELS: Final[Mapping[str, str]] = {
    "checked_in": "触れない（打刻済み）",
    "past": "触れない（過ぎた日）",
    "started": "触れない（開始の時刻を過ぎています）",
}
#: 「人が見る」の理由の画面の文言。
REVIEW_LABELS: Final[Mapping[str, str]] = {
    "pinned_locked": "赤ピンの付いた訪問への変更です",
    "pinned_week": "青ピンの付いた訪問への変更です",
    "course_takeover_started": "コースの担当の交代で、その日に打刻済み・開始済みの訪問があります",
    "trainee_course_move": "新人の同行が付いた訪問を、別のコースへ移す変更です",
    "ambiguous_name": "名簿で 1 人に決まらない利用者・職員がいます",
    "pair_untouchable": "「消して足す」の組の片方が、触れない行に当たっています",
}
#: 向き不明の理由の画面の文言 (§4-4)。
UNKNOWN_LABELS: Final[Mapping[str, str]] = {
    "no_base": "この予定の基準がありません",
    "replaced_inbound": "置換の取り込みで作り直されました",
    "pooled": "プールへ移しました（予定は論理削除）",
    "restored_snapshot": "写しから戻しました",
    "visit_missing": "らく助の訪問が見つかりません",
    "relink_ambiguous": "同じ中身の訪問が複数あり、結び直せません",
    "kaipoke_ambiguous": "カイポケの行を 1 つに決められません",
    "month_start_differs": "月の同期を始めたとき、らく助とカイポケの中身が違っていました",
    "month_start_local_only": "月の同期を始めたとき、カイポケに同じ予定がありませんでした",
    "month_start_kaipoke_only": "月の同期を始めたとき、らく助に同じ予定がありませんでした",
}


# --- JST の今日・開始済み ---------------------------------------------------------


def jst_now(now: datetime) -> datetime:
    """``now`` (タイムゾーン付き) を JST にする。タイムゾーンの無い時刻は受け付けない。"""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now にはタイムゾーンが要ります (UTC か JST)")
    return now.astimezone(JST)


def jst_today(now: datetime) -> date:
    """JST の今日 (UTC の 23:00 = JST の次の日の 8:00 も正しく次の日になる)。"""
    return jst_now(now).date()


def is_started(visit_date: date, start_time: time, now: datetime) -> bool:
    """JST で、その予定の開始の時刻を過ぎているか (ちょうども含む)。過去の日も真。"""
    local = jst_now(now)
    today = local.date()
    if visit_date != today:
        return visit_date < today
    return start_time.replace(tzinfo=None) <= local.time().replace(tzinfo=None)


def untouchable_reason(
    visit_date: date, start_time: time, now: datetime, *, checked_in: bool
) -> UntouchableReason | None:
    """触れない理由 (打刻済み → 過ぎた日 → 今日で開始済み の順)。触れてよければ ``None``。"""
    if checked_in:
        return "checked_in"
    today = jst_today(now)
    if visit_date < today:
        return "past"
    if is_started(visit_date, start_time, now):
        return "started"
    return None


def can_send_plan(visit_date: date, now: datetime, *, before_date: date | None = None) -> bool:
    """らく助の予定をカイポケへ送れるか (今の送信の決まり)。

    今日と過去の日は送らない (実績を守る)。日の変更で月をまたぐもの (動かす前と後の月が
    違う) も送らない。``before_date`` は日の変更の動かす前の日。
    """
    today = jst_today(now)
    if visit_date <= today:
        return False
    if before_date is not None:
        if before_date <= today:
            return False
        if (before_date.year, before_date.month) != (visit_date.year, visit_date.month):
            return False
    return True


# --- 人が見る ---------------------------------------------------------------------


def pin_reason(*, movability_locked: bool, week_pinned: bool) -> ReviewReason | None:
    """ピンの付いた訪問 (赤 = 固定訪問の ``movability='locked'``・青 = ``week_pinned``)。"""
    if movability_locked:
        return "pinned_locked"
    if week_pinned:
        return "pinned_week"
    return None


@dataclass(frozen=True)
class CourseDayVisit:
    """コースのその日の訪問 1 件 (担当の交代の守りに使う)。"""

    visit_date: date
    start_time: time
    checked_in: bool


def course_takeover_reason(
    course_day_visits: Iterable[CourseDayVisit], now: datetime
) -> ReviewReason | None:
    """コースの担当の交代 (``Course.assigned_staff_id`` を替える変更) を止めるか。

    そのコースのその日に、打刻済み・開始済み (JST) の訪問が 1 件でもあれば「人が見る」。
    交代はその日の訪問全部の担当を替えるので、もう始まった訪問の担当まで変わるため。
    """
    for v in course_day_visits:
        if untouchable_reason(v.visit_date, v.start_time, now, checked_in=v.checked_in):
            return "course_takeover_started"
    return None


def trainee_move_reason(
    *, has_trainee_accompaniment: bool, from_course: Hashable | None, to_course: Hashable | None
) -> ReviewReason | None:
    """新人の同行が付いた訪問をコースをまたいで動かす変更は「人が見る」(同行が外れないか未確認)。"""
    if has_trainee_accompaniment and from_course != to_course:
        return "trainee_course_move"
    return None


def name_reason(match_count: int) -> ReviewReason | None:
    """名簿で 1 人に決まらない (0 人・2 人以上) 利用者・職員は「人が見る」。"""
    return None if match_count == 1 else "ambiguous_name"


def review_reason(*reasons: ReviewReason | None) -> ReviewReason | None:
    """最初に見つかった「人が見る」の理由。"""
    return next((r for r in reasons if r is not None), None)


# --- 「消して足す」の組 -------------------------------------------------------------


@dataclass(frozen=True)
class PlanDeleteAdd:
    """「消して足す」の片方 (予定)。``key`` は一覧の行を表す呼び出し側の鍵。"""

    key: Hashable
    action: Literal["delete", "add"]
    patient: str
    visit_date: date
    start_time: time


def _iso_week(d: date) -> tuple[int, int]:
    iso = d.isocalendar()
    return iso[0], iso[1]


def _minutes(d: date, t: time) -> int:
    return d.toordinal() * 24 * 60 + t.hour * 60 + t.minute


def pair_plan_delete_adds(
    changes: Sequence[PlanDeleteAdd],
) -> list[tuple[Hashable, Hashable]]:
    """同じ利用者・同じ週の delete と add を 1 対 1 の組にする。

    組み方は、日時の差の小さい順 (同じ差なら並びの順) に 1 対 1 で割り当てる
    (先着で組まない: 9:00 と 10:00 の add と 9:40 の delete なら 10:00 と組む)。
    返すのは ``(delete の key, add の key)`` の並び。組にならない行は返さない。
    """
    deletes = [c for c in changes if c.action == "delete"]
    adds = [c for c in changes if c.action == "add"]
    candidates: list[tuple[int, int, int, PlanDeleteAdd, PlanDeleteAdd]] = []
    for i, d in enumerate(deletes):
        for j, a in enumerate(adds):
            if d.patient != a.patient or _iso_week(d.visit_date) != _iso_week(a.visit_date):
                continue
            gap = abs(_minutes(d.visit_date, d.start_time) - _minutes(a.visit_date, a.start_time))
            candidates.append((gap, i, j, d, a))
    used_d: set[int] = set()
    used_a: set[int] = set()
    pairs: list[tuple[Hashable, Hashable]] = []
    for _gap, i, j, d, a in sorted(candidates, key=lambda c: (c[0], c[1], c[2])):
        if i in used_d or j in used_a:
            continue
        used_d.add(i)
        used_a.add(j)
        pairs.append((d.key, a.key))
    return pairs


def event_business_id(external_id: str) -> str:
    """イベントの外部の番号 ``{業務ID}:{職員内部ID}:{YYYY-MM-DD}`` の業務 ID。"""
    return external_id.split(":", 1)[0]


def _event_date(external_id: str) -> date | None:
    parts = external_id.split(":")
    if len(parts) < 3:
        return None
    try:
        return date.fromisoformat(parts[-1])
    except ValueError:
        return None


def pair_event_delete_adds(
    deleted_external_ids: Sequence[str], added_external_ids: Sequence[str]
) -> list[tuple[str, str]]:
    """同じ業務 ID・同じ週の「消した」と「足した」を 1 対 1 の組にする (§5-6)。

    カイポケで職員や日付を変えると外部の番号が変わり、「消して足す」に見えるため。
    日付の差の小さい順に組む。日付の読めない番号は組まない。
    """
    candidates: list[tuple[int, int, int, str, str]] = []
    for i, d in enumerate(deleted_external_ids):
        dd = _event_date(d)
        if dd is None:
            continue
        for j, a in enumerate(added_external_ids):
            ad = _event_date(a)
            if ad is None or event_business_id(d) != event_business_id(a):
                continue
            if _iso_week(dd) != _iso_week(ad):
                continue
            candidates.append((abs(dd.toordinal() - ad.toordinal()), i, j, d, a))
    used_d: set[int] = set()
    used_a: set[int] = set()
    pairs: list[tuple[str, str]] = []
    for _gap, i, j, d, a in sorted(candidates, key=lambda c: (c[0], c[1], c[2])):
        if i in used_d or j in used_a:
            continue
        used_d.add(i)
        used_a.add(j)
        pairs.append((d, a))
    return pairs


def pairs_to_review(
    pairs: Iterable[tuple[Hashable, Hashable]], untouchable_keys: Iterable[Hashable]
) -> set[Hashable]:
    """片方でも触れない行に当たった組の、両方の key (組ごと「人が見る」にする)。"""
    blocked = set(untouchable_keys)
    out: set[Hashable] = set()
    for left, right in pairs:
        if left in blocked or right in blocked:
            out.update((left, right))
    return out


# --- 向き不明の理由 -----------------------------------------------------------------


@dataclass(frozen=True)
class MissingVisitEvidence:
    """基準の訪問が見つからない (結び直せない) ときの手がかり。"""

    #: 訪問の行は残っていて論理削除 (``deleted_at``) されている (プールへ移した)。
    soft_deleted: bool = False
    #: 基準の後に、その日に置換の取り込みがあった。
    replaced_inbound: bool = False
    #: 基準の後に、その週を写しから戻した。
    restored_snapshot: bool = False
    #: 同じ指紋の訪問が複数あって結び直せなかった。
    relink_ambiguous: bool = False


def missing_visit_reason(evidence: MissingVisitEvidence) -> UnknownReason:
    """基準の訪問が消えて結び直せないときの、向き不明の理由。

    作り直しの手がかり (置換 → 写しから戻す) を先に見る。行が論理削除で残っていれば
    プールへ移した。どれでもなければ「見つかりません」。
    """
    if evidence.relink_ambiguous:
        return "relink_ambiguous"
    if evidence.replaced_inbound:
        return "replaced_inbound"
    if evidence.restored_snapshot:
        return "restored_snapshot"
    if evidence.soft_deleted:
        return "pooled"
    return "visit_missing"


__all__ = [
    "JST",
    "REVIEW_LABELS",
    "UNKNOWN_LABELS",
    "UNTOUCHABLE_LABELS",
    "CourseDayVisit",
    "MissingVisitEvidence",
    "PlanDeleteAdd",
    "ReviewReason",
    "UnknownReason",
    "UntouchableReason",
    "can_send_plan",
    "course_takeover_reason",
    "event_business_id",
    "is_started",
    "jst_now",
    "jst_today",
    "missing_visit_reason",
    "name_reason",
    "pair_event_delete_adds",
    "pair_plan_delete_adds",
    "pairs_to_review",
    "pin_reason",
    "review_reason",
    "trainee_move_reason",
    "untouchable_reason",
]
