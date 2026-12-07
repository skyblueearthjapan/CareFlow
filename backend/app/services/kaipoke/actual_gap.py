"""カイポケで実績だけ時刻が変わった訪問を見つける (純粋な関数だけ・DB も RPA も触らない).

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §2・§4。

取り込んだ週のうち **今日までの日** について、カイポケの予定の行と実績の行を
月の予実比較と同じ 6 段の組み方 (``plan_actual_compare._pair_group``) で組み、
次をすべて満たすものだけを「ずれ」として返す。

1. 組んだ結果が「時刻ズレ」(担当は同じ・時刻だけ違う)。担当違い・相違・予定のみ・
   実績のみは出さない (取り違えのおそれがあるため。月の予実比較で見る)。
2. 組み違えのおそれが無い: 重複 (予定側・実績側) の目印が無く、その組の職員ごとに
   (日・利用者) の予定の行と実績の行の数が同じ。同じ方・同じ職員で 1 日 2 回の予定に
   実績が 1 行だけのとき、貪欲な組み方は別の回と組みうる (9:00 の予定 × 14:20 の実績)。
   この条件に掛かれば出さず、``unmatched`` に数える。
3. 予定の行に当たるらく助の訪問が 1 件に決まる (日・利用者・開始時刻・担当)。
   決まらなければ出さず、``unmatched`` に数える。
4. その訪問に QR の打刻が無い (打刻があれば QR が正。``checked_in`` に数える)。
5. その訪問の時刻が、まだ実績の時刻と違う (合わせた後は ``already_aligned`` に数える)。

予定の時刻の訪問が無く、実績の時刻の訪問がある (一度合わせた後) ときも
``already_aligned`` に数える (予定の CSV は取り込みのときのままなので)。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.services.kaipoke.name_match import normalize_name_key
from app.services.kaipoke.plan_actual_compare import (
    CAT_TIME,
    TAG_DUP_ACTUAL,
    TAG_DUP_PLAN,
    PARow,
    _pair_group,
    _staff_key,
)

#: 日付の付いた CSV の行。
DatedRow = tuple[date, PARow]


@dataclass(frozen=True)
class GapVisit:
    """判定に使うらく助の訪問 (取消・削除済みは呼び出し側で除く)。"""

    id: uuid.UUID
    visit_date: date
    patient_name: str
    #: ``HH:MM``
    start: str
    end: str
    #: 主担当が先・2 人目が後 (担当なしは空)。
    staff_names: tuple[str, ...] = ()

    @property
    def patient_key(self) -> str:
        return normalize_name_key(self.patient_name)

    @property
    def staff_keys(self) -> frozenset[str]:
        keys = [_staff_key(n) for n in self.staff_names if (n or "").strip()]
        return frozenset(keys) if keys else frozenset({_staff_key("")})

    @property
    def primary_key(self) -> str:
        return _staff_key(self.staff_names[0] if self.staff_names else "")


@dataclass(frozen=True)
class ActualGap:
    """1 件のずれ (らく助の訪問 1 件に決まったもの)。"""

    visit_id: uuid.UUID
    visit_date: date
    patient_name: str
    staff_name: str
    plan_start: str
    plan_end: str
    actual_start: str
    actual_end: str


@dataclass
class ActualGapResult:
    gaps: list[ActualGap] = field(default_factory=list)
    #: 時刻ズレだが、らく助の訪問が 1 件に決まらなかった数。
    unmatched: int = 0
    #: 打刻があるので出さなかった数。
    checked_in: int = 0
    #: もう実績の時刻になっているので出さなかった数。
    already_aligned: int = 0
    #: 打刻があるので出さなかったずれ (実績に合わせると答えた分を「合わせ直さなかった」と
    #: 知らせるのに使う。``checked_in`` の数には、実績の時刻と同じものも入る)。
    checked_in_gaps: list[ActualGap] = field(default_factory=list)
    #: 「予定のままにする」と答えてあるので出さなかった数 (``actual_gap_io`` が数える)。
    kept_plan: int = 0


def week_dated_rows(rows: list[PARow], week_start: date) -> list[DatedRow]:
    """週の CSV (日の数字だけ) → その週の日付を付ける。週に無い日は捨てる。

    週は 7 日なので、月をまたいでも日の数字は週の中で 1 つの日に決まる。
    """
    by_day = {
        (week_start + timedelta(days=i)).day: week_start + timedelta(days=i) for i in range(7)
    }
    return [(by_day[r.day], r) for r in rows if r.day in by_day]


def month_dated_rows(
    rows: list[PARow], *, year: int, month: int, week_start: date
) -> list[DatedRow]:
    """月の CSV → その月に属する週の日の行だけに日付を付ける (別の月の同じ日を混ぜない)。"""
    allowed = {
        d.day: d
        for d in (week_start + timedelta(days=i) for i in range(7))
        if (d.year, d.month) == (year, month)
    }
    return [(allowed[r.day], r) for r in rows if r.day in allowed]


def _staff_label(row: PARow) -> str:
    names = [n for n in (row.staff_label, row.staff2.strip()) if n and n not in ("-", "－")]
    return "・".join(names)


def _ambiguous(
    tags: list[str], p: PARow, a: PARow, plans: list[PARow], actuals: list[PARow]
) -> bool:
    """組み違えのおそれがあるか (重複の目印・職員ごとの予定と実績の行の数の違い)。

    同日複数 (同じ職員が別々の時刻に 2 行以上) の目印だけでは止めない。予定と実績が
    同じ数なら、時刻の順に組むので取り違えない (午前・午後とも実績がある運用)。
    """
    if TAG_DUP_PLAN in tags or TAG_DUP_ACTUAL in tags:
        return True
    for k in p.staff_set | a.staff_set:
        n_plan = sum(1 for r in plans if k in r.staff_set)
        n_actual = sum(1 for r in actuals if k in r.staff_set)
        if n_plan != n_actual:
            return True
    return False


def _pick_visit(
    candidates: list[GapVisit], *, staff_key: str, start: str, end: str | None = None
) -> list[GapVisit]:
    hits = [
        v
        for v in candidates
        if v.start == start and (end is None or v.end == end) and staff_key in v.staff_keys
    ]
    if len(hits) > 1:
        # 2 名訪問の古い形 (1 人 1 行の組) は、主担当が合う方に寄せる。
        primary = [v for v in hits if v.primary_key == staff_key]
        if primary:
            hits = primary
    return hits


def find_actual_gaps(
    plan_rows: list[DatedRow],
    actual_rows: list[DatedRow],
    visits: list[GapVisit],
    checked_in_ids: set[uuid.UUID],
    today: date,
) -> ActualGapResult:
    """予定の行 × 実績の行 × らく助の訪問 → 実績だけ時刻が違う訪問の一覧。"""
    result = ActualGapResult()

    plans: dict[tuple[date, str], list[PARow]] = defaultdict(list)
    actuals: dict[tuple[date, str], list[PARow]] = defaultdict(list)
    display: dict[tuple[date, str], str] = {}
    for bucket, rows in ((plans, plan_rows), (actuals, actual_rows)):
        for d, r in rows:
            if d > today or not r.is_visit:
                continue
            key = (d, normalize_name_key(r.patient))
            display.setdefault(key, r.patient)
            bucket[key].append(r)

    visits_by_key: dict[tuple[date, str], list[GapVisit]] = defaultdict(list)
    for v in visits:
        visits_by_key[(v.visit_date, v.patient_key)].append(v)

    used: set[uuid.UUID] = set()
    for key in sorted(set(plans) & set(actuals)):
        d, _patient = key
        entries = _pair_group(d.day, display[key], plans[key], actuals[key])
        for e in entries:
            if e.category != CAT_TIME or e.plan is None or e.actual is None:
                continue
            p, a = e.plan, e.actual
            if _ambiguous(e.tags, p, a, plans[key], actuals[key]):
                result.unmatched += 1
                continue
            candidates = [v for v in visits_by_key.get(key, []) if v.id not in used]
            hits = _pick_visit(candidates, staff_key=p.staff_key, start=p.start)
            if len(hits) != 1:
                if not hits and _pick_visit(
                    candidates, staff_key=p.staff_key, start=a.start, end=a.end
                ):
                    result.already_aligned += 1
                else:
                    result.unmatched += 1
                continue
            v = hits[0]
            used.add(v.id)
            gap = ActualGap(
                visit_id=v.id,
                visit_date=d,
                patient_name=v.patient_name,
                staff_name=_staff_label(p),
                plan_start=p.start,
                plan_end=p.end,
                actual_start=a.start,
                actual_end=a.end,
            )
            if v.id in checked_in_ids:
                result.checked_in += 1
                if (v.start, v.end) != (a.start, a.end):
                    result.checked_in_gaps.append(gap)
                continue
            if (v.start, v.end) == (a.start, a.end):
                result.already_aligned += 1
                continue
            result.gaps.append(gap)

    result.gaps.sort(key=lambda g: (g.visit_date, g.plan_start, g.patient_name))
    return result
