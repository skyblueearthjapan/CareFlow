"""スタッフ別の実績 (ダッシュボード) の集計.

正典設計書: ``docs/plans/dashboard-staff-performance-design-2026-09-30.md`` (§3 数字の決め方・
§5 PO 確認済み)。1 か月で約 600 訪問なので、期間内の訪問・実績時刻・座標・イベントを
読み、Python 側で 職員 × 日 → 期間 / 週 に集計する。

数字の決め方 (§3):

* 訪問の持ち主 = 主担当 (``primary_staff_id``)。空ならコースの担当 (訪問モニターの行と
  同じ条件: 手動差し替えでない・コースが未削除)。取消・削除は除く。予定外の訪問は含む。
* 出勤日数 = 訪問が 1 件以上あった日数。1 日あたり = 件数 ÷ 出勤日数。
* 実績 = ``services/checkin/actuals.py`` (調整後) の到着〜退出 (``stay_minutes``)。
  到着・退出が揃った訪問が ``MIN_ACTUAL_SAMPLES`` 件以上あるときだけ平均を出す。
* 移動距離 = 所属拠点 → 1 件目 → … → 最後 → 所属拠点 を直線でつないだ合計 (日ごと)。
  座標の無い区間は飛ばし、その数を ``skipped_legs`` で返す。
* 1 日の内訳 = 訪問 (予定の合計) / 移動 (距離 ÷ ``scheduling_settings`` の移動速度) /
  会議・研修など (休み以外のイベントのうち、最初の訪問開始〜最後の訪問終了に重なる分) /
  合間 (訪問と訪問の間 − 訪問間の移動 − 会議・研修など。0 未満は 0)。
* チーム平均 = 表示中の拠点・期間で訪問のあった人の平均。

距離の見張り (``docs/reports/agent/2026-11-距離の分析.html``・PO 了承 2026-11-01):

* 1 日の距離の目安の線 = ``DAY_KM_TARGET`` (目安) / ``DAY_KM_CAUTION`` (注意) /
  ``DAY_KM_HEAVY`` (多い)。8〜10 月の 3 か月分から出した仮の値。設定の表に列を足すには
  migration が要るため、いまはここで 1 か所に持ち、応答の ``distance_lines`` で画面へ渡す。
* いちばん遠いお宅 = その日に回ったお宅のうち、拠点からの直線距離が最大のもの (km)。
* 拠点の外の利用者の割合 = 利用者の主の拠点が職員の拠点と違う訪問の割合 (どちらかの
  拠点が未登録の訪問は分母から外す)。
* 1 km 未満の移動の割合 = 訪問と訪問の間の区間 (拠点との行き帰りは除く・座標のある区間)
  のうち 1 km 未満のものの割合。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# 件名から休みのイベントかの予備の判定 (休みの正典は staff_weekly_overrides と
# staff_shifts.is_on。カイポケ取り込みの休みは件名だけで staff_events に入るため件名でも除く)。
from app.core.leave import (
    AM_OFF_UNTIL,
    FULL_DAY_OFF,
    LEAVE_TYPES,
    PM_OFF_FROM,
    is_leave_event,
)
from app.models.course import Course
from app.models.office import Office
from app.models.patient import Patient
from app.models.staff import Staff, StaffEvent, StaffShift, StaffWeeklyOverride
from app.models.visit import VISIT_STATUS_CANCELLED, Visit
from app.schemas.dashboard import (
    DistanceLines,
    PerformanceMetrics,
    PerformanceOffice,
    PerformanceWeek,
    StaffPerformanceResponse,
    StaffPerformanceRow,
    StaffPerformanceTeam,
)
from app.services.accompaniment import resolve_accompaniment_by_visit
from app.services.checkin.actuals import load_actuals, stay_minutes
from app.services.checkin.monitor import staff_code_sort_key
from app.services.office_labels import office_short
from app.services.scheduling.config import load_scheduling_config
from app.utils.geo import haversine_km

#: 実績の平均を出すのに要る「到着・退出が揃った訪問」の最小件数 (§3)。
MIN_ACTUAL_SAMPLES = 5
#: 1 回に集計できる最長の期間 (日)。
MAX_PERIOD_DAYS = 93
#: 業務ロールのうち「管理者」の札を付けるもの (``staff.role``・スケジュールエンジン用の軸)。
_MANAGER_ROLES = frozenset({"manager", "admin"})
#: 週間シフトで休みの曜日 (staff_shifts.is_on = False) の扱い = 終日の休み。
_SHIFT_OFF_KIND = "off"

#: 1 日の距離 (直線・拠点の行き帰りを含む) の目安の線 (km)。3 か月分の仮の値。
DAY_KM_TARGET = 22.0
DAY_KM_CAUTION = 28.0
DAY_KM_HEAVY = 36.0
#: 「近所の連続」とみなす訪問間の区間の長さ (km 未満)。
SHORT_LEG_KM = 1.0
#: 持ち主でなく一緒に回った訪問の区分 (``DayVisit.companion``)。
COMPANION_PAIR = "pair"  # 2 名訪問の 2 人目 (secondary_staff_id)・カイポケの「複」
COMPANION_TRAINEE = "trainee"  # 新人の同行 (同行リンク・メンター)

LatLng = tuple[float, float]


def distance_lines() -> DistanceLines:
    """画面に渡す 1 日の距離の目安の線。"""
    return DistanceLines(target_km=DAY_KM_TARGET, caution_km=DAY_KM_CAUTION, heavy_km=DAY_KM_HEAVY)


def day_km_level(km: float) -> str:
    """1 日の距離 → 線の判定 (線ちょうどは超えていない側)。

    ``"heavy"`` (多いの線を超えた) / ``"caution"`` (注意の線を超えた) /
    ``"over_target"`` (目安を超えた) / ``"normal"``。
    """
    if km > DAY_KM_HEAVY:
        return "heavy"
    if km > DAY_KM_CAUTION:
        return "caution"
    if km > DAY_KM_TARGET:
        return "over_target"
    return "normal"


def _leave_block_minutes(kind: str | None) -> tuple[int, int] | None:
    """休みの種別 → その日の休みの時間帯 (分)。休みでなければ None。

    境目は ``app/core/leave.py`` (午前休 = 13:00 まで休み・午後休 = 12:30 から休み)。
    有給は終日の休み。
    """
    if kind in FULL_DAY_OFF:
        return (0, 24 * 60)
    if kind == "am_off":
        return (0, _minute_of_day(AM_OFF_UNTIL))
    if kind == "pm_off":
        return (_minute_of_day(PM_OFF_FROM), 24 * 60)
    return None


def _minus_window(start: int, end: int, window: tuple[int, int] | None) -> list[tuple[int, int]]:
    """[start, end) から休みの時間帯を除いた残り。"""
    if window is None or end <= window[0] or start >= window[1]:
        return [(start, end)]
    parts = [(start, min(end, window[0])), (max(start, window[1]), end)]
    return [(s, e) for s, e in parts if e > s]


def _minute_of_day(t: time) -> int:
    return t.hour * 60 + t.minute


def _union_minutes(intervals: Iterable[tuple[int, int]], lo: int, hi: int) -> int:
    """区間の和集合のうち [lo, hi) に入る分数 (重なりは 1 回だけ数える)。"""
    clipped = sorted((max(s, lo), min(e, hi)) for s, e in intervals if min(e, hi) > max(s, lo))
    total = 0
    cur_s: int | None = None
    cur_e = 0
    for s, e in clipped:
        if cur_s is None or s > cur_e:
            if cur_s is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_s is not None:
        total += cur_e - cur_s
    return total


@dataclass
class DayVisit:
    """集計に使う 1 訪問ぶんの材料。"""

    start: int  # 開始 (その日の分)
    end: int
    patient_id: UUID
    point: LatLng | None
    #: 到着・退出が揃っているときの滞在分 (実績)。
    actual_min: int | None = None
    arrival_only: bool = False
    #: 未訪問 (no_show) の記録がある。件数には数えたまま、数だけ返す。
    no_show: bool = False
    #: 訪問の ID と実績の到着・退出 (``load_actuals`` の調整後・UTC aware)。月の実績の
    #: 看護師別 (``services/monthly_actual/staff_report.py``) が提供時間と一覧に使う。
    visit_id: UUID | None = None
    arrival_at: datetime | None = None
    departure_at: datetime | None = None
    #: 利用者の主の拠点 (``patients.primary_office_id``)。拠点の外の割合に使う。
    patient_office_id: UUID | None = None
    #: 持ち主でなく一緒に回った訪問の区分。``"pair"`` = 2 名訪問の 2 人目 (複)・
    #: ``"trainee"`` = 新人の同行 (同行リンク・メンター)。持ち主の訪問は None。
    companion: str | None = None


@dataclass
class DaySummary:
    """1 人 × 1 日の集計。"""

    day: date
    visits: int
    patients: set[UUID]
    plan_min: int
    actual_sum: int
    actual_n: int
    arrival_only: int
    km: float
    skipped_legs: int
    travel_min: float
    meeting_min: int
    idle_min: float
    no_show: int = 0
    #: 拠点からいちばん遠いお宅までの直線距離 (拠点か座標が無ければ None)。
    farthest_km: float | None = None
    #: 訪問と訪問の間の区間のうち座標のあるものの数と、そのうち 1 km 未満の数。
    between_legs: int = 0
    short_legs: int = 0
    #: 利用者と職員の拠点が両方わかる訪問の数と、そのうち拠点が違う数。
    office_known: int = 0
    outside: int = 0
    #: うち 2 名訪問の 2 人目 (複)・新人の同行の件数。
    pair_visits: int = 0
    trainee_visits: int = 0


def summarize_day(
    day: date,
    visits: list[DayVisit],
    office_point: LatLng | None,
    events: list[tuple[int, int]],
    speed_kmh: float,
    *,
    office_id: UUID | None = None,
) -> DaySummary:
    """1 人 × 1 日の訪問から、件数・距離・1 日の内訳を出す (``visits`` は 1 件以上)。"""
    vs = sorted(visits, key=lambda v: (v.start, v.end))
    # 距離: 拠点 → 1 件目 → … → 最後 → 拠点。座標の無い端点を含む区間は飛ばす。
    points: list[LatLng | None] = [office_point, *(v.point for v in vs), office_point]
    km = 0.0
    between_km = 0.0
    between_legs = 0
    short_legs = 0
    skipped = 0
    last_leg = len(points) - 2
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        if a is None or b is None:
            skipped += 1
            continue
        d = haversine_km(a[0], a[1], b[0], b[1])
        km += d
        if 0 < i < last_leg:
            between_km += d  # 訪問と訪問の間の区間 (拠点との行き帰りは合間に入らない)
            between_legs += 1
            if d < SHORT_LEG_KM:
                short_legs += 1
    # いちばん遠いお宅 (拠点からの直線)。
    farthest: float | None = None
    if office_point is not None:
        farthest = max(
            (
                haversine_km(office_point[0], office_point[1], v.point[0], v.point[1])
                for v in vs
                if v.point is not None
            ),
            default=None,
        )
    # 拠点の外の利用者: 職員と利用者の拠点が両方わかる訪問だけを数える。
    known = [v for v in vs if v.patient_office_id is not None] if office_id is not None else []
    # 訪問と訪問の間 (重なる訪問は重ねて 1 本の帯として扱う)。
    gaps: list[tuple[int, int]] = []
    run_end = vs[0].end
    for v in vs[1:]:
        if v.start > run_end:
            gaps.append((run_end, v.start))
        run_end = max(run_end, v.end)
    gap = sum(e - s for s, e in gaps)
    # 会議・研修など = 最初の訪問開始〜最後の訪問終了に重なる分 (設計 §5)。
    meeting = _union_minutes(events, vs[0].start, run_end)
    # 合間から引くのは、訪問と訪問の間に重なる分だけ (訪問と重なる朝会などは引かない)。
    meeting_in_gaps = sum(_union_minutes(events, s, e) for s, e in gaps)
    idle = max(0.0, gap - between_km / speed_kmh * 60 - meeting_in_gaps)
    actuals = [v.actual_min for v in vs if v.actual_min is not None]
    return DaySummary(
        day=day,
        visits=len(vs),
        patients={v.patient_id for v in vs},
        plan_min=sum(max(0, v.end - v.start) for v in vs),
        actual_sum=sum(actuals),
        actual_n=len(actuals),
        arrival_only=sum(1 for v in vs if v.arrival_only),
        km=km,
        skipped_legs=skipped,
        travel_min=km / speed_kmh * 60,
        meeting_min=meeting,
        idle_min=idle,
        no_show=sum(1 for v in vs if v.no_show),
        farthest_km=farthest,
        between_legs=between_legs,
        short_legs=short_legs,
        office_known=len(known),
        outside=sum(1 for v in known if v.patient_office_id != office_id),
        pair_visits=sum(1 for v in vs if v.companion == COMPANION_PAIR),
        trainee_visits=sum(1 for v in vs if v.companion == COMPANION_TRAINEE),
    )


def _r(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def _div(a: float, b: float) -> float | None:
    return a / b if b else None


def metrics_of(days: list[DaySummary]) -> PerformanceMetrics:
    """日ごとの集計を、1 人の期間 (全体 or 1 週) の数字にまとめる。"""
    n = len(days)
    visits = sum(d.visits for d in days)
    actual_n = sum(d.actual_n for d in days)
    actual_sum = sum(d.actual_sum for d in days)
    km = sum(d.km for d in days)
    patients: set[UUID] = set()
    for d in days:
        patients |= d.patients
    farthest = [d.farthest_km for d in days if d.farthest_km is not None]
    levels = [day_km_level(d.km) for d in days]
    return PerformanceMetrics(
        days=n,
        visits=visits,
        patients=len(patients),
        per_day=_r(_div(visits, n), 2),
        plan_min=_r(_div(sum(d.plan_min for d in days), visits)),
        actual_min=_r(actual_sum / actual_n) if actual_n >= MIN_ACTUAL_SAMPLES else None,
        actual_samples=actual_n,
        arrival_only=sum(d.arrival_only for d in days),
        qr_ratio=_r(_div(actual_n, visits), 3),
        km_total=round(km, 2),
        km_per_day=_r(_div(km, n), 2),
        km_per_visit=_r(_div(km, visits), 2),
        skipped_legs=sum(d.skipped_legs for d in days),
        visit_min_per_day=_r(_div(sum(d.plan_min for d in days), n)),
        travel_min_per_day=_r(_div(sum(d.travel_min for d in days), n)),
        meeting_min_per_day=_r(_div(sum(d.meeting_min for d in days), n)),
        idle_min_per_day=_r(_div(sum(d.idle_min for d in days), n)),
        meeting_min_total=sum(d.meeting_min for d in days),
        no_show_count=sum(d.no_show for d in days),
        days_over_caution=sum(1 for lv in levels if lv in ("caution", "heavy")),
        days_over_heavy=sum(1 for lv in levels if lv == "heavy"),
        farthest_km_avg=_r(_div(sum(farthest), len(farthest)), 2),
        farthest_km_max=_r(max(farthest, default=None), 2),
        outside_ratio=_r(_div(sum(d.outside for d in days), sum(d.office_known for d in days)), 3),
        short_leg_ratio=_r(
            _div(sum(d.short_legs for d in days), sum(d.between_legs for d in days)), 3
        ),
        pair_visits=sum(d.pair_visits for d in days),
        trainee_visits=sum(d.trainee_visits for d in days),
    )


_MEAN_FIELDS = (
    ("per_day", 2),
    ("plan_min", 1),
    ("km_per_day", 2),
    ("km_per_visit", 2),
    ("visit_min_per_day", 1),
    ("travel_min_per_day", 1),
    ("meeting_min_per_day", 1),
    ("idle_min_per_day", 1),
    ("farthest_km_avg", 2),
    ("outside_ratio", 3),
    ("short_leg_ratio", 3),
)


def team_metrics_of(
    people: list[PerformanceMetrics],
    days: list[DaySummary],
    person_days: list[DaySummary] | None = None,
) -> PerformanceMetrics:
    """チーム平均 = 訪問のあった人の平均 (§3)。いちばん遠いお宅の最大と、線を超えた日数は
    全員の日から出す (最大・合計)。

    件数などの数は合計。``days`` は持ち主の訪問だけの日 (2 名訪問・新人の同行を
    二重に数えないため・1 回 = 1 件)。``person_days`` は個人の日 (複・新人の同行を含む) で、
    「人 × 日」で数える のべ日数・線を超えた日数・いちばん遠いお宅の最大はこちらから出す
    (省くと ``days``)。``people`` は個人の数で、1 日あたりなどの平均はこちらから出す。
    実績の平均だけは、1 人ずつの平均 (5 件未満は出ない) を並べると記録の多い人に偏らない
    ため、全員の揃った訪問を合わせて 5 件以上のとき出す。
    """
    active = [m for m in people if m.visits > 0]
    per_person = metrics_of(person_days if person_days is not None else days)
    base = metrics_of(days).model_copy(
        update={
            "days": per_person.days,
            "days_over_caution": per_person.days_over_caution,
            "days_over_heavy": per_person.days_over_heavy,
            "farthest_km_max": per_person.farthest_km_max,
            "accompany_days": sum(m.accompany_days for m in people),
            "accompany_visits": sum(m.accompany_visits for m in people),
            "pair_visits": sum(m.pair_visits for m in people),
            "trainee_visits": sum(m.trainee_visits for m in people),
        }
    )
    values: dict[str, float | None] = {}
    for name, digits in _MEAN_FIELDS:
        xs = [getattr(m, name) for m in active if getattr(m, name) is not None]
        values[name] = round(sum(xs) / len(xs), digits) if xs else None
    return base.model_copy(update={**values, "staff_count": len(active)})


def week_ranges(date_from: date, date_to: date) -> list[tuple[date, date]]:
    """期間を週 (月〜日) に分ける。両端の週は期間に合わせて切る。"""
    weeks: list[tuple[date, date]] = []
    monday = date_from - timedelta(days=date_from.weekday())
    while monday <= date_to:
        weeks.append((max(monday, date_from), min(monday + timedelta(days=6), date_to)))
        monday += timedelta(days=7)
    return weeks


def _point(lat: object, lng: object) -> LatLng | None:
    if lat is None or lng is None:
        return None
    return (float(lat), float(lng))  # type: ignore[arg-type]


def _wall_clock(value: datetime) -> datetime:
    """イベントの時刻は壁時計 (JST) のまま保存されている (``api/v1/staff_events._combine``)。"""
    return value.replace(tzinfo=None)


@dataclass
class StaffDays:
    """期間の 職員 × 日 の訪問と、集計に要る材料 (``load_staff_days`` の結果)。"""

    speed_kmh: float
    offices: list[Office]
    office_by_id: dict[UUID, Office]
    staff_by_id: dict[UUID, Staff]
    #: 持ち主 → 日 → 訪問 (取消・削除を除く)。
    by_staff_day: dict[UUID, dict[date, list[DayVisit]]]
    #: (職員, 日) → 休み以外のイベント [(開始分, 終了分)]。
    events_by_day: dict[tuple[UUID, date], list[tuple[int, int]]]
    #: 職員 → 同行した日 → 件数 (副担当・メンター・同行リンク。持ち主本人は除く)。
    accompany: dict[UUID, dict[date, int]]
    #: 職員 → 日 → 一緒に回った訪問 (``companion`` 付き)。``days_of(with_companions=True)``
    #: のときだけ個人の数に入れる (ダッシュボード・松岡さん 2026-11-28)。
    companion_by_staff_day: dict[UUID, dict[date, list[DayVisit]]] = field(default_factory=dict)

    def staff_ids(self) -> set[UUID]:
        """訪問か同行が 1 件以上ある職員。"""
        return set(self.by_staff_day) | set(self.accompany)

    def office_of(self, sid: UUID) -> Office | None:
        staff = self.staff_by_id[sid]
        return self.office_by_id.get(staff.primary_office_id) if staff.primary_office_id else None

    def days_of(self, sid: UUID, *, with_companions: bool = False) -> list[DaySummary]:
        """1 人の日ごとの集計 (件数・距離・1 日の内訳)。日付順。

        ``with_companions`` = 2 名訪問の 2 人目 (複)・新人の同行も、その人の訪問として数える
        (件数・出勤日数・時間・距離。内訳は ``pair_visits`` / ``trainee_visits``)。
        """
        office = self.office_of(sid)
        office_point = _point(office.lat, office.lng) if office is not None else None
        by_day: dict[date, list[DayVisit]] = {
            d: list(vs) for d, vs in self.by_staff_day.get(sid, {}).items()
        }
        if with_companions:
            for d, vs in self.companion_by_staff_day.get(sid, {}).items():
                by_day.setdefault(d, []).extend(vs)
        return [
            summarize_day(
                d,
                vs,
                office_point,
                self.events_by_day.get((sid, d), []),
                self.speed_kmh,
                office_id=office.id if office is not None else None,
            )
            for d, vs in sorted(by_day.items())
            if vs
        ]

    def sort_key(self, sid: UUID) -> tuple:
        """拠点の並び → 職員コード順。"""
        staff = self.staff_by_id[sid]
        office = self.office_of(sid)
        return (
            office is None,
            office.sort_order if office is not None and office.sort_order is not None else 0,
            office.name if office is not None else "",
            staff_code_sort_key(staff.code, staff.name),
        )


def with_accompany(
    m: PerformanceMetrics, accompany: dict[date, int], ws: date, we: date
) -> PerformanceMetrics:
    """期間 [ws, we] の同行の日数・件数を足す。"""
    acc = {d: n for d, n in accompany.items() if ws <= d <= we}
    return m.model_copy(update={"accompany_days": len(acc), "accompany_visits": sum(acc.values())})


async def load_staff_days(
    db: AsyncSession,
    date_from: date,
    date_to: date,
    *,
    office_id: UUID | None = None,
) -> StaffDays:
    """期間 [date_from, date_to] の訪問・実績・座標・イベントを読み、職員 × 日 に分ける。

    ダッシュボード (``build_staff_performance``) と月の実績の看護師別
    (``services/monthly_actual/staff_report.py``) が同じ数え方をするための共通の入口
    (DB 読み取りのみ)。
    """
    speed = (await load_scheduling_config(db)).travel_speed_kmh

    visit_rows = (
        await db.execute(
            select(
                Visit.id,
                Visit.visit_date,
                Visit.start_time,
                Visit.end_time,
                Visit.patient_id,
                Visit.primary_staff_id,
                Visit.course_id,
                Visit.manual_staff_override,
                Visit.secondary_staff_id,
                Visit.mentor_staff_id,
                Patient.lat,
                Patient.lng,
                Patient.primary_office_id.label("patient_office_id"),
            )
            .join(Patient, Patient.id == Visit.patient_id)
            .where(
                Visit.deleted_at.is_(None),
                Visit.status != VISIT_STATUS_CANCELLED,
                Visit.visit_date >= date_from,
                Visit.visit_date <= date_to,
            )
        )
    ).all()

    # コースの担当 (主担当が空の訪問の持ち主)。
    course_ids = {r.course_id for r in visit_rows if r.course_id is not None}
    course_owner: dict[UUID, UUID] = {}
    if course_ids:
        for cid, assigned, deleted_at in (
            await db.execute(
                select(Course.id, Course.assigned_staff_id, Course.deleted_at).where(
                    Course.id.in_(course_ids)
                )
            )
        ).all():
            if assigned is not None and deleted_at is None:
                course_owner[cid] = assigned

    def owner_of(r) -> UUID | None:
        if r.primary_staff_id is not None:
            return r.primary_staff_id
        if r.manual_staff_override or r.course_id is None:
            return None
        return course_owner.get(r.course_id)

    owned_all = [(owner_of(r), r) for r in visit_rows]
    owned = [(sid, r) for sid, r in owned_all if sid is not None]

    # 同行 (PO 決定 2026-10-01 (c)): 訪問モニターの同行の札と同じ材料 = 副担当・メンター ∪
    # 同行リンク (``resolve_accompaniment_by_visit``・直リンク ∪ コースリンク)。
    # 持ち主本人は除く。件数・出勤日数・距離・時間には入れず、別に数える。
    accompaniment_by_visit = await resolve_accompaniment_by_visit(db, list(visit_rows))  # type: ignore[arg-type]
    companions: list[tuple[UUID, date]] = []
    # (職員, 訪問の行, 区分)。2 人目 (secondary) は「複」、それ以外 (メンター・同行リンク) は
    # 新人の同行。
    companion_rows: list[tuple[UUID, Any, str]] = []
    for owner, r in owned_all:
        ids = {r.secondary_staff_id, r.mentor_staff_id}
        ids.update(e.staff_id for e in accompaniment_by_visit.get(r.id, []))
        ids.discard(None)
        ids.discard(owner)
        companions.extend((sid, r.visit_date) for sid in ids if sid is not None)
        for sid in ids:
            if sid is None:
                continue
            kind = COMPANION_PAIR if sid == r.secondary_staff_id else COMPANION_TRAINEE
            companion_rows.append((sid, r, kind))

    staff_by_id: dict[UUID, Staff] = {}
    staff_ids = {sid for sid, _ in owned} | {sid for sid, _ in companions}
    if staff_ids:
        staff_by_id = {
            s.id: s for s in (await db.scalars(select(Staff).where(Staff.id.in_(staff_ids)))).all()
        }
    if office_id is not None:
        staff_by_id = {k: s for k, s in staff_by_id.items() if s.primary_office_id == office_id}
    owned = [(sid, r) for sid, r in owned if sid in staff_by_id]
    # 職員 → 同行した日 → 件数。
    accompany: dict[UUID, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    for sid, d in companions:
        if sid in staff_by_id:
            accompany[sid][d] += 1
    companion_rows = [(sid, r, kind) for sid, r, kind in companion_rows if sid in staff_by_id]

    offices = (await db.scalars(select(Office))).all()
    office_by_id = {o.id: o for o in offices}

    actuals = await load_actuals(
        db, list(dict.fromkeys([r.id for _, r in owned] + [r.id for _, r, _ in companion_rows]))
    )

    # 休みの正典: 週だけの休み (staff_weekly_overrides) → 無ければ週間シフトの休み
    # (staff_shifts.is_on = False)。``staff_event_defaults._load_off_keys`` と同じ正典で、
    # 半休 (am_off / pm_off) はその半日だけを休みとして扱う。
    leave_kind: dict[tuple[UUID, date], str] = {}
    if staff_by_id:
        staff_list = list(staff_by_id)
        shift_off = {
            (sid, wd)
            for sid, wd in (
                await db.execute(
                    select(StaffShift.staff_id, StaffShift.weekday).where(
                        StaffShift.staff_id.in_(staff_list), StaffShift.is_on.is_(False)
                    )
                )
            ).all()
        }
        period_days = [date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)]
        iso_weeks = {(d.isocalendar().year, d.isocalendar().week) for d in period_days}
        overrides: dict[tuple[UUID, date], str] = {}
        for sid, iy, iw, wd, kind in (
            await db.execute(
                select(
                    StaffWeeklyOverride.staff_id,
                    StaffWeeklyOverride.iso_year,
                    StaffWeeklyOverride.iso_week,
                    StaffWeeklyOverride.weekday,
                    StaffWeeklyOverride.override_type,
                ).where(
                    StaffWeeklyOverride.staff_id.in_(staff_list),
                    StaffWeeklyOverride.iso_year.in_({y for y, _ in iso_weeks}),
                    StaffWeeklyOverride.iso_week.in_({w for _, w in iso_weeks}),
                )
            )
        ).all():
            if (iy, iw) in iso_weeks:
                overrides[(sid, date.fromisocalendar(iy, iw, wd + 1))] = kind
        for d in period_days:
            for sid in staff_list:
                kind = overrides.get((sid, d))
                if kind is None and (sid, d.weekday()) in shift_off:
                    kind = _SHIFT_OFF_KIND
                if kind in LEAVE_TYPES:
                    leave_kind[(sid, d)] = kind

    # 休み以外のイベント (取消を除く): (職員, 日) → [(開始分, 終了分)]。日を跨ぐものは日ごとに切る。
    events_by_day: dict[tuple[UUID, date], list[tuple[int, int]]] = defaultdict(list)
    if staff_by_id:
        range_lo = datetime.combine(date_from, time.min)
        range_hi = datetime.combine(date_to + timedelta(days=1), time.min)
        for sid, starts_at, ends_at, title in (
            await db.execute(
                select(
                    StaffEvent.staff_id, StaffEvent.starts_at, StaffEvent.ends_at, StaffEvent.title
                ).where(
                    StaffEvent.staff_id.in_(list(staff_by_id)),
                    StaffEvent.cancelled_at.is_(None),
                    StaffEvent.starts_at < range_hi,
                    StaffEvent.ends_at > range_lo,
                )
            )
        ).all():
            if is_leave_event(title):
                continue
            s, e = _wall_clock(starts_at), _wall_clock(ends_at)
            d = s.date()
            while d <= e.date():
                day_lo = datetime.combine(d, time.min)
                lo = max(s, day_lo)
                hi = min(e, day_lo + timedelta(days=1))
                if hi > lo:
                    events_by_day[(sid, d)].extend(
                        _minus_window(
                            int((lo - day_lo).total_seconds() // 60),
                            int((hi - day_lo).total_seconds() // 60),
                            _leave_block_minutes(leave_kind.get((sid, d))),
                        )
                    )
                d += timedelta(days=1)

    def day_visit(r: Any, companion: str | None = None) -> DayVisit:
        a = actuals.get(r.id)
        actual_min: int | None = None
        arrival_only = False
        no_show = a is not None and a.no_show is not None
        if a is not None and a.arrival is not None:
            if a.departure is not None:
                actual_min = stay_minutes(a.arrival.at, a.departure.at)
            else:
                arrival_only = True
        return DayVisit(
            start=_minute_of_day(r.start_time),
            end=_minute_of_day(r.end_time),
            patient_id=r.patient_id,
            point=_point(r.lat, r.lng),
            actual_min=actual_min,
            arrival_only=arrival_only,
            no_show=no_show,
            visit_id=r.id,
            arrival_at=a.arrival.at if a is not None and a.arrival is not None else None,
            departure_at=a.departure.at if a is not None and a.departure is not None else None,
            patient_office_id=r.patient_office_id,
            companion=companion,
        )

    # 職員 × 日 → 訪問 (持ち主) と、一緒に回った訪問。
    by_staff_day: dict[UUID, dict[date, list[DayVisit]]] = defaultdict(lambda: defaultdict(list))
    for sid, r in owned:
        by_staff_day[sid][r.visit_date].append(day_visit(r))
    companion_by_staff_day: dict[UUID, dict[date, list[DayVisit]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for sid, r, kind in companion_rows:
        companion_by_staff_day[sid][r.visit_date].append(day_visit(r, kind))

    return StaffDays(
        speed_kmh=speed,
        offices=list(offices),
        office_by_id=office_by_id,
        staff_by_id=staff_by_id,
        by_staff_day=by_staff_day,
        events_by_day=events_by_day,
        accompany=accompany,
        companion_by_staff_day=companion_by_staff_day,
    )


async def build_staff_performance(
    db: AsyncSession,
    date_from: date,
    date_to: date,
    *,
    office_id: UUID | None = None,
) -> StaffPerformanceResponse:
    """期間 [date_from, date_to] のスタッフ別の実績を組み立てる (DB 読み取りのみ)。"""
    data = await load_staff_days(db, date_from, date_to, office_id=office_id)
    speed = data.speed_kmh
    offices = data.offices
    weeks = week_ranges(date_from, date_to)
    # チームの合計に使う、持ち主の訪問だけの日 (1 回 = 1 件)。
    all_days: list[DaySummary] = []
    rows: list[tuple[tuple, StaffPerformanceRow, list[DaySummary]]] = []

    for sid in data.staff_ids():
        staff = data.staff_by_id[sid]
        office = data.office_of(sid)
        acc = data.accompany.get(sid, {})
        # 個人の数は 2 名訪問の 2 人目 (複)・新人の同行を含む (松岡さん 2026-11-28)。
        days = data.days_of(sid, with_companions=True)
        all_days.extend(data.days_of(sid))
        rows.append(
            (
                data.sort_key(sid),
                StaffPerformanceRow(
                    staff_id=sid,
                    name=staff.name,
                    office_id=staff.primary_office_id,
                    office_short=office_short(office.short_label, office.name) if office else None,
                    is_manager=staff.role in _MANAGER_ROLES,
                    is_trainee=bool(staff.is_trainee),
                    qualification=staff.qualification,
                    period=with_accompany(metrics_of(days), acc, date_from, date_to),
                    weeks=[
                        with_accompany(
                            metrics_of([d for d in days if ws <= d.day <= we]), acc, ws, we
                        )
                        for ws, we in weeks
                    ],
                ),
                days,
            )
        )
    rows.sort(key=lambda x: x[0])
    staff_rows = [row for _, row, _ in rows]
    # 個人の日 (複・新人の同行を含む)。のべ日数・線を超えた日数はこちらで数える。
    person_days = [d for _, _, ds in rows for d in ds]

    team = StaffPerformanceTeam(
        period=team_metrics_of([row.period for row in staff_rows], all_days, person_days),
        weeks=[
            team_metrics_of(
                [row.weeks[i] for row in staff_rows],
                [d for d in all_days if ws <= d.day <= we],
                [d for d in person_days if ws <= d.day <= we],
            )
            for i, (ws, we) in enumerate(weeks)
        ],
    )

    return StaffPerformanceResponse(
        date_from=date_from,
        date_to=date_to,
        office_id=office_id,
        travel_speed_kmh=speed,
        min_actual_samples=MIN_ACTUAL_SAMPLES,
        distance_lines=distance_lines(),
        weeks=[PerformanceWeek(start=ws, end=we) for ws, we in weeks],
        offices=[
            PerformanceOffice(id=o.id, name=o.name, short_label=office_short(o.short_label, o.name))
            for o in sorted(
                (o for o in offices if o.deleted_at is None),
                key=lambda o: (o.sort_order is None, o.sort_order or 0, o.name),
            )
        ],
        team=team,
        staff=staff_rows,
    )


__all__ = [
    "COMPANION_PAIR",
    "COMPANION_TRAINEE",
    "DAY_KM_CAUTION",
    "DAY_KM_HEAVY",
    "DAY_KM_TARGET",
    "MAX_PERIOD_DAYS",
    "MIN_ACTUAL_SAMPLES",
    "DayVisit",
    "DaySummary",
    "StaffDays",
    "build_staff_performance",
    "day_km_level",
    "distance_lines",
    "is_leave_event",
    "load_staff_days",
    "metrics_of",
    "summarize_day",
    "team_metrics_of",
    "week_ranges",
    "with_accompany",
]
