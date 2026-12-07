"""カイポケで実績だけ時刻が変わった訪問を見つける (純粋な関数だけ・DB も RPA も触らない).

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §2・§4。

取り込んだ週のうち **今日までの日** について、カイポケの予定の行と実績の行を
月の予実比較と同じ 6 段の組み方 (``plan_actual_compare._pair_group``) で組み、
次をすべて満たすものだけを「ずれ」として返す。

1. 組んだ結果が「時刻ズレ」(担当は同じ・時刻だけ違う)。担当違い・相違・予定のみ・
   実績のみは出さない (取り違えのおそれがあるため。月の予実比較で見る)。
2. 予定の行に当たるらく助の訪問が 1 件に決まる (日・利用者・開始時刻・担当)。
   決まらなければ出さず、``unmatched`` に数える。
3. その訪問に QR の打刻が無い (打刻があれば QR が正。``checked_in`` に数える)。
4. その訪問の時刻が、まだ実績の時刻と違う (合わせた後は ``already_aligned`` に数える)。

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
            if v.id in checked_in_ids:
                result.checked_in += 1
                continue
            if (v.start, v.end) == (a.start, a.end):
                result.already_aligned += 1
                continue
            result.gaps.append(
                ActualGap(
                    visit_id=v.id,
                    visit_date=d,
                    patient_name=v.patient_name,
                    staff_name=_staff_label(p),
                    plan_start=p.start,
                    plan_end=p.end,
                    actual_start=a.start,
                    actual_end=a.end,
                )
            )

    result.gaps.sort(key=lambda g: (g.visit_date, g.plan_start, g.patient_name))
    return result
