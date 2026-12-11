"""キャンセル見込みの抜き出しと、人の判定・キャンセル率 (職員ごとのキャンセル率の段階 2).

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §3〜§5・
API: ``docs/plans/staff-cancel-rate-api-2026-12-11.md``。

## 抜き出し (:func:`extract_week`)

週が終わった (日本時間) 控えの週について、元の予定 (``week_baseline_visits``) の 1 件ずつに
「行った証拠」があるかを、**患者様と日**で見る (時刻・職員は見ない)。

証拠 (1 件 = 1 回の訪問):

* らく助の QR の読み取り (到着・退出。``scanned_at`` の日本時間の日・時刻)。同じ訪問の読み取りは 1 件。
* らく助で完了の訪問 (``visits.status='completed'``)。QR のある訪問と同じ訪問なら数えない。
* カイポケの実績の CSV (その月の最新の月まるごとの控え・``division='actual'``) の、訪問の行。
  患者様は名前で当てる (控えを CSV から埋めたときと同じ)。同じ患者様・同じ日で、らく助の
  証拠と CSV の行の多い方を使う (同じ訪問を二重に数えない)。

組み方 (患者様ごと・週ごと):

1. 同じ日: 予定と証拠を、時刻の近い順に組む。組めた予定は見込みにしない。
2. 残った予定と、残った証拠 (元の予定に無い証拠) を、日時の近い順に組む → 振替
   (``status='resolved'``・``resolution='transfer'``・見返す用に行を残す)。
3. 残った予定 → 見込み (``status='open'``)。組んだ相手との日時の差が、別の予定との差と
   :data:`AMBIGUOUS_MARGIN_MINUTES` 分以内なら ``ambiguous_pairing`` の印を付ける。

印: ``hospital_or_pause`` (その日に患者様が入院・休止。患者様の状態の履歴は無いので、毎日の
cron が控えた「その日の状態」 (``week_baseline_visits.patient_status_on_day``) で見る。控えが無い
行だけ、いまの状態と状態が変わった時刻で見る (変わった時刻が無ければ付けない)。一度付けたら
外さない) / ``two_staff`` (新人以外の 2 人) /
``ambiguous_pairing`` / ``evidence_found`` (人が判定した後で証拠が見つかった)。

状態: その月のカイポケの実績の控えが、月が終わった後に読まれていれば ``confirmed``、
それ以外は ``provisional``。

新人: 元の予定の行の ``primary_is_trainee`` / ``secondary_is_trainee`` で決める (その日の cron か、
初めての抜き出しで一度だけ控える)。見込みの職員とキャンセル率の分母は、どちらも
:func:`_baseline_staff` を通す (同じ行・同じ決まり)。

率の分母: 週が終わり (日本時間)、見込みを抜き出した週 (``week_baselines.candidates_extracted_at``)
だけ。まだの週は ``weeks_pending`` に出す。

流し直し: 人の判定・メモ・数える職員は変えない。判定の無い見込みに証拠が見つかれば
``resolved`` にする (実績 = ``actual_found``・振替 = ``transfer``)。判定済みの見込みに
証拠が見つかっても消さず、``evidence_found`` の印と証拠の日時を残す (人が見直す)。
証拠が消えた (判定の無い) 解決済みの見込みは、もう一度 ``open`` にする。
"""

from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cancel_candidate import (
    DECISION_OFFICE,
    DECISION_PATIENT,
    DECISIONS,
    FLAG_AMBIGUOUS_PAIRING,
    FLAG_EVIDENCE_FOUND,
    FLAG_HOSPITAL_OR_PAUSE,
    FLAG_TWO_STAFF,
    RESOLUTION_ACTUAL_FOUND,
    RESOLUTION_TRANSFER,
    ROLE_PRIMARY,
    ROLE_SECONDARY,
    STATE_CONFIRMED,
    STATE_PROVISIONAL,
    STATUS_OPEN,
    STATUS_RESOLVED,
    CancelCandidate,
    CancelCandidateDecision,
    CancelCandidateStaff,
)
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.user import User
from app.models.visit import VISIT_STATUS_COMPLETED, Visit
from app.models.visit_checkin import VisitCheckin
from app.models.week_baseline import WeekBaseline, WeekBaselineVisit
from app.services.kaipoke.csv_snapshot import get_latest
from app.services.kaipoke.name_match import build_name_index, match_name, normalize_name_key
from app.services.kaipoke.plan_actual_compare import VISIT_BUSINESS_TYPES
from app.services.week_baseline import _hhmm, _match_patient, monday_of

JST = ZoneInfo("Asia/Tokyo")

#: 組んだ相手との差が、別の予定との差とこの分数以内なら「迷う」 (ambiguous_pairing)。
AMBIGUOUS_MARGIN_MINUTES = 30

#: cron が見る週: いまの週からこの週数前まで (月の初めにカイポケの実績を読んだ後に確定へ直すため)。
LOOKBACK_WEEKS = 6

#: 入院・休止とみなす患者様の状態 (inactive は旧データの「一時休止」)。
PAUSED_STATUSES = frozenset({"admitted", "suspended", "inactive"})


class ExtractWeekError(ValueError):
    """抜き出しに指定した週が使えない (月曜でない・控えが無い・まだ終わっていない)."""


def today_jst(now: datetime) -> date:
    return now.astimezone(JST).date()


def month_bounds(month: str) -> tuple[date, date]:
    """``YYYY-MM`` → (1 日, 末日)."""
    y, m = int(month[:4]), int(month[5:7])
    first = date(y, m, 1)
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


# ---------------------------------------------------------------------------
# 組み方 (純粋な関数)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Slot:
    """予定 1 件 or 証拠 1 件の日時 (``ref`` は呼ぶ側の手がかり)."""

    ref: Any
    day: date
    at: time

    @property
    def minutes(self) -> int:
        return self.day.toordinal() * 1440 + self.at.hour * 60 + self.at.minute


def _dist(a: _Slot, b: _Slot) -> int:
    return abs(a.minutes - b.minutes)


def pair_nearest(plans: list[_Slot], evidence: list[_Slot]) -> tuple[dict[int, int], set[int]]:
    """日時の近い順に組む → ({予定の番号: 証拠の番号}, 迷う残りの予定の番号).

    差の小さい組から順に決める (同じ差なら予定の日時の早い方から)。残った予定のうち、
    組まれた証拠との差が、その証拠と組んだ予定の差と :data:`AMBIGUOUS_MARGIN_MINUTES`
    分以内のものを「迷う」とする (どちらの予定が実際の訪問か、らく助では決めきれない)。
    """
    order = sorted(
        (_dist(p, e), p.minutes, pi, ei)
        for pi, p in enumerate(plans)
        for ei, e in enumerate(evidence)
    )
    pairs: dict[int, int] = {}
    used: set[int] = set()
    for _d, _m, pi, ei in order:
        if pi in pairs or ei in used:
            continue
        pairs[pi] = ei
        used.add(ei)
    ambiguous: set[int] = set()
    for pi, p in enumerate(plans):
        if pi in pairs:
            continue
        for qi, ei in pairs.items():
            if _dist(p, evidence[ei]) - _dist(plans[qi], evidence[ei]) <= AMBIGUOUS_MARGIN_MINUTES:
                ambiguous.add(pi)
                break
    return pairs, ambiguous


@dataclass
class _Outcome:
    kind: str  # "went" / "transfer" / "candidate"
    evidence: _Slot | None = None
    ambiguous: bool = False


def judge_patient_week(plans: list[_Slot], evidence: list[_Slot]) -> list[_Outcome]:
    """1 人の患者様の 1 週の予定と証拠 → 予定ごとの結果 (§3 の判定の表)."""
    out: list[_Outcome] = [_Outcome("candidate") for _ in plans]
    left_e = set(range(len(evidence)))
    left_p: list[int] = []
    # 1. 同じ日 (時刻・職員が違っても行った)
    for day in sorted({p.day for p in plans}):
        pis = [i for i, p in enumerate(plans) if p.day == day]
        eis = [i for i in sorted(left_e) if evidence[i].day == day]
        pairs, amb = pair_nearest([plans[i] for i in pis], [evidence[i] for i in eis])
        for a, b in pairs.items():
            out[pis[a]] = _Outcome("went", evidence[eis[b]])
            left_e.discard(eis[b])
        for a, pi in enumerate(pis):
            if a not in pairs:
                left_p.append(pi)
                out[pi].ambiguous = a in amb
    # 2. 同じ週の別の日の、元の予定に無い証拠 → 振替
    eis = sorted(left_e)
    pairs, amb = pair_nearest([plans[i] for i in left_p], [evidence[i] for i in eis])
    for a, pi in enumerate(left_p):
        if a in pairs:
            out[pi] = _Outcome("transfer", evidence[eis[pairs[a]]])
        elif a in amb:
            out[pi].ambiguous = True
    return out


# ---------------------------------------------------------------------------
# 証拠を集める
# ---------------------------------------------------------------------------


def _patient_key(patient_id: uuid.UUID | None, name: str | None, fallback: str) -> str:
    if patient_id is not None:
        return str(patient_id)
    key = normalize_name_key(name or "")
    return f"name:{key}" if key else f"row:{fallback}"


def parse_actual_csv(csv_text: str, month: str) -> list[tuple[str, date, time]]:
    """カイポケの実績の CSV → [(利用者名, 日, 開始)] (訪問の行だけ・読めない行は捨てる)."""
    first, _last = month_bounds(month)
    out: list[tuple[str, date, time]] = []
    for raw in csv.DictReader(io.StringIO(csv_text or "")):
        row = {
            str(k or "").strip().lstrip("﻿"): str(v or "").strip()
            for k, v in raw.items()
            if k is not None
        }
        day = row.get("日付", "")
        if not day.isdigit() or row.get("業務種別", "") not in VISIT_BUSINESS_TYPES:
            continue
        start = _hhmm(row.get("開始時間", ""))
        if start is None:
            continue
        try:
            d = first.replace(day=int(day))
        except ValueError:
            continue
        out.append((" ".join(row.get("利用者", "").replace("　", " ").split()), d, start))
    return out


@dataclass
class _Evidence:
    #: (患者様の鍵, 日) → 証拠の時刻の並び。
    slots: dict[tuple[str, date], list[time]]
    #: カイポケの実績が月の後に読まれた月 (YYYY-MM)。
    confirmed_months: set[str]


async def _collect_evidence(db: AsyncSession, first: date, last: date) -> _Evidence:
    start_utc = datetime.combine(first, time(0), JST).astimezone(UTC)
    end_utc = datetime.combine(last + timedelta(days=1), time(0), JST).astimezone(UTC)

    # らく助: 訪問 1 件 = 証拠 1 件 (QR の最初の読み取り、無ければ完了の訪問の開始)
    by_visit: dict[uuid.UUID, tuple[str, date, time]] = {}
    scans = await db.execute(
        select(VisitCheckin.visit_id, VisitCheckin.patient_id, VisitCheckin.scanned_at)
        .where(
            VisitCheckin.kind.in_(("arrival", "departure")),
            VisitCheckin.scanned_at >= start_utc,
            VisitCheckin.scanned_at < end_utc,
        )
        .order_by(VisitCheckin.scanned_at)
    )
    for visit_id, patient_id, scanned_at in scans.all():
        if visit_id in by_visit:
            continue
        if scanned_at.tzinfo is None:
            scanned_at = scanned_at.replace(tzinfo=UTC)
        local = scanned_at.astimezone(JST)
        by_visit[visit_id] = (str(patient_id), local.date(), local.time().replace(second=0))
    done = await db.execute(
        select(Visit.id, Visit.patient_id, Visit.visit_date, Visit.start_time).where(
            Visit.status == VISIT_STATUS_COMPLETED,
            Visit.deleted_at.is_(None),
            Visit.visit_date >= first,
            Visit.visit_date <= last,
        )
    )
    for visit_id, patient_id, visit_date, start in done.all():
        by_visit.setdefault(visit_id, (str(patient_id), visit_date, start))
    raku: dict[tuple[str, date], list[time]] = defaultdict(list)
    for key, d, t in by_visit.values():
        if first <= d <= last:
            raku[(key, d)].append(t)

    # カイポケの実績 (その月の最新の月まるごとの控え)
    kp: dict[tuple[str, date], list[time]] = defaultdict(list)
    csv_months: set[str] = set()
    confirmed: set[str] = set()
    months = sorted({_ym(first + timedelta(days=i)) for i in range((last - first).days + 1)})
    patients: list[Any] | None = None
    for month in months:
        snap = await get_latest(db, month=month, division="actual", month_only=True)
        if snap is None:
            continue
        csv_months.add(month)
        fetched = snap.fetched_at if snap.fetched_at.tzinfo else snap.fetched_at.replace(tzinfo=UTC)
        if fetched.astimezone(JST).date() > month_bounds(month)[1]:
            confirmed.add(month)
        if patients is None:
            patients = list(
                (
                    await db.execute(
                        select(Patient.id, Patient.name, Patient.status).where(
                            Patient.deleted_at.is_(None)
                        )
                    )
                ).all()
            )
            all_index = build_name_index({str(pid): n for pid, n, _ in patients})
            active_index = build_name_index(
                {str(pid): n for pid, n, st in patients if st == "active"}
            )
        for name, d, t in parse_actual_csv(snap.csv_text, month):
            if not (first <= d <= last):
                continue
            pid = _match_patient(name, all_index, active_index)
            key = pid if pid is not None else _patient_key(None, name, name)
            kp[(key, d)].append(t)

    slots: dict[tuple[str, date], list[time]] = {}
    for k in set(raku) | set(kp):
        r, c = raku.get(k, []), kp.get(k, [])
        slots[k] = c if _ym(k[1]) in csv_months and len(c) >= len(r) else r
    return _Evidence(slots=slots, confirmed_months=confirmed)


# ---------------------------------------------------------------------------
# 抜き出し
# ---------------------------------------------------------------------------


def _paused_on(patient: Any, day: date) -> bool:
    """いまの状態で見る (その日の控えが無い行の手当て). 変わった時刻が無ければ分からないので偽."""
    if patient is None or patient.status not in PAUSED_STATUSES:
        return False
    changed = patient.status_changed_at
    if changed is None:
        return False
    if changed.tzinfo is None:
        changed = changed.replace(tzinfo=UTC)
    return changed.astimezone(JST).date() <= day


def _paused_for(row: WeekBaselineVisit, patient: Any) -> bool:
    """その日に入院・休止だったか. 控えたその日の状態があればそれで、無ければいまの状態で."""
    if row.patient_status_on_day is not None:
        return row.patient_status_on_day in PAUSED_STATUSES
    return _paused_on(patient, row.visit_date)


async def _fill_trainee(db: AsyncSession, rows: list[WeekBaselineVisit]) -> None:
    """新人かどうかがまだ控えていない行に、いまの値を一度だけ控える (flush しない).

    職員の id が無い行 (CSV の控えで名前だけ) は、控えと同じ名前の当て方 (空白・異体字を
    そろえる) で、辞めた人も含めて 1 人に決まり、その人が稼働中のときだけその職員の値を
    控える。決まらなければ空のまま。
    """
    slots = [
        (r, sid, name, attr)
        for r in rows
        for sid, name, attr in (
            (r.primary_staff_id, r.primary_staff_name, "primary_is_trainee"),
            (r.secondary_staff_id, r.secondary_staff_name, "secondary_is_trainee"),
        )
        if getattr(r, attr) is None and (sid is not None or name)
    ]
    if not slots:
        return
    by_name: dict[str, uuid.UUID] = {}
    if any(sid is None for _r, sid, _n, _a in slots):
        # 同じ名前の人がいないかは辞めた人も含めて見る (辞めた同姓同名の人を取り違えないため)。
        everyone = (
            await db.execute(select(Staff.id, Staff.name, Staff.status, Staff.deleted_at))
        ).all()
        index = build_name_index({str(i): n for i, n, _st, _del in everyone})
        active = {str(i) for i, _n, st, dl in everyone if st == "active" and dl is None}
        for _r, sid, name, _a in slots:
            if sid is None and name:
                hit = match_name(name, index)
                if hit is not None and hit in active:
                    by_name[name] = uuid.UUID(hit)
    need = {sid for _r, sid, _n, _a in slots if sid is not None} | set(by_name.values())
    if not need:
        return
    trainees = set(
        (
            await db.scalars(select(Staff.id).where(Staff.id.in_(need), Staff.is_trainee.is_(True)))
        ).all()
    )
    for r, sid, name, attr in slots:
        sid = sid if sid is not None else by_name.get(name or "")
        if sid is not None:
            setattr(r, attr, sid in trainees)


def _baseline_staff(row: WeekBaselineVisit) -> list[tuple[str, uuid.UUID | None, str | None]]:
    """元の予定の職員 (行に控えた新人を除く) → [(役, id, 名前)].

    見込みの職員と、キャンセル率の分母の両方がこれを通す (同じ行・同じ決まり)。
    """
    out = []
    for role, sid, name, trainee in (
        (ROLE_PRIMARY, row.primary_staff_id, row.primary_staff_name, row.primary_is_trainee),
        (
            ROLE_SECONDARY,
            row.secondary_staff_id,
            row.secondary_staff_name,
            row.secondary_is_trainee,
        ),
    ):
        if sid is None and not name:
            continue
        if trainee:
            continue
        out.append((role, sid, name))
    return out


def _two_staff(row: WeekBaselineVisit) -> bool:
    """新人以外の 2 人か. id の無い職員は、新人でないと控えてあるときだけ数える."""
    known = [
        sid
        for sid, trainee in (
            (row.primary_staff_id, row.primary_is_trainee),
            (row.secondary_staff_id, row.secondary_is_trainee),
        )
        if trainee is False or (sid is not None and trainee is None)
    ]
    return len(known) >= 2


async def record_day_facts(db: AsyncSession, now: datetime) -> int:
    """前日と当日 (日本時間) の元の予定に、その日の患者様の状態と新人かどうかを控える (commit しない).

    状態の決まり (控えた行の数を返す):

    * 当日の行: 控えが無ければいまの状態を入れる。控えがあっても、いまが入院・休止で控えが
      そうでなければ入れ替える。
    * 前日の行: その日の終わりの状態に合わせる (入院・休止へも、戻った方へも)。状態が
      変わった時刻が今日 (日本時間) より前か空なら、いまの状態がその日の終わりの状態なので
      それを入れる (前日の途中で入院した・退院した、のどちらも)。今日になってから変わった
      ときは、その日の終わりの状態が分からないので控えをそのままにする。
    """
    today = today_jst(now)
    rows = list(
        (
            await db.scalars(
                select(WeekBaselineVisit).where(
                    WeekBaselineVisit.visit_date >= today - timedelta(days=1),
                    WeekBaselineVisit.visit_date <= today,
                )
            )
        ).all()
    )
    if not rows:
        return 0
    await _fill_trainee(db, rows)
    pids = {r.patient_id for r in rows if r.patient_id}
    status: dict[uuid.UUID, tuple[str, datetime | None]] = {}
    if pids:
        status = {
            pid: (st, changed)
            for pid, st, changed in (
                await db.execute(
                    select(Patient.id, Patient.status, Patient.status_changed_at).where(
                        Patient.id.in_(pids)
                    )
                )
            ).all()
        }
    n = 0
    for r in rows:
        if r.patient_id not in status:
            continue
        st, changed = status[r.patient_id]
        old = r.patient_status_on_day
        if r.visit_date < today:
            if changed is not None:
                if changed.tzinfo is None:
                    changed = changed.replace(tzinfo=UTC)
                if changed.astimezone(JST).date() >= today:
                    continue
            new = st
        elif old is None or (st in PAUSED_STATUSES and old not in PAUSED_STATUSES):
            new = st
        else:
            continue
        if new != old:
            r.patient_status_on_day = new
            n += 1
    await db.flush()
    return n


async def extract_week(db: AsyncSession, baseline: WeekBaseline, now: datetime) -> dict[str, Any]:
    """その週の見込みを作る・見直す (commit しない)."""
    first = baseline.week_start
    last = first + timedelta(days=6)
    rows = list(
        (
            await db.scalars(
                select(WeekBaselineVisit)
                .where(WeekBaselineVisit.baseline_id == baseline.id)
                .order_by(
                    WeekBaselineVisit.visit_date,
                    WeekBaselineVisit.start_time,
                    WeekBaselineVisit.id,
                )
            )
        ).all()
    )
    evidence = await _collect_evidence(db, first, last)

    pids = {r.patient_id for r in rows if r.patient_id}
    patients = {}
    if pids:
        patients = {
            p.id: p for p in (await db.scalars(select(Patient).where(Patient.id.in_(pids))))
        }
    await _fill_trainee(db, rows)
    # 人の判定 (PUT) と同時に流れても、判定を上書きしないように行を押さえる (SQLite では何もしない)。
    existing = (
        {
            c.baseline_visit_id: c
            for c in (
                await db.scalars(
                    select(CancelCandidate)
                    .where(CancelCandidate.baseline_visit_id.in_([r.id for r in rows]))
                    .with_for_update()
                )
            ).all()
        }
        if rows
        else {}
    )

    # 患者様ごとに組む
    by_patient: dict[str, list[WeekBaselineVisit]] = defaultdict(list)
    for r in rows:
        by_patient[_patient_key(r.patient_id, r.patient_name, str(r.id))].append(r)
    outcome: dict[uuid.UUID, _Outcome] = {}
    for key, plist in by_patient.items():
        plans = [_Slot(r.id, r.visit_date, r.start_time) for r in plist]
        ev = [
            _Slot(None, d, t)
            for (k, d), times in sorted(evidence.slots.items())
            if k == key
            for t in sorted(times)
        ]
        for r, o in zip(plist, judge_patient_week(plans, ev), strict=True):
            outcome[r.id] = o

    counts = {"candidates": 0, "transfers": 0, "resolved": 0, "created": 0, "decided": 0}
    new_staff: list[CancelCandidateStaff] = []
    for r in rows:
        o = outcome[r.id]
        cand = existing.get(r.id)
        if o.kind == "went" and cand is None:
            continue
        confirmed = _ym(r.visit_date) in evidence.confirmed_months
        is_new = cand is None
        if cand is None:
            cand = CancelCandidate(
                id=uuid.uuid4(),
                baseline_visit_id=r.id,
                week_start=first,
                visit_date=r.visit_date,
                start_time=r.start_time,
                end_time=r.end_time,
                patient_id=r.patient_id,
                patient_name=r.patient_name,
                state=STATE_PROVISIONAL,
                status=STATUS_OPEN,
                flags=[],
                extracted_at=now,
                refreshed_at=now,
            )
            db.add(cand)
            new_staff.extend(
                CancelCandidateStaff(
                    candidate_id=cand.id, staff_id=sid, staff_name=name, role=role, counted=True
                )
                for role, sid, name in _baseline_staff(r)
            )
            counts["created"] += 1

        flags: list[str] = []
        if FLAG_HOSPITAL_OR_PAUSE in (cand.flags or []) or _paused_for(
            r, patients.get(r.patient_id)
        ):
            flags.append(FLAG_HOSPITAL_OR_PAUSE)
        if _two_staff(r):
            flags.append(FLAG_TWO_STAFF)
        if o.ambiguous:
            flags.append(FLAG_AMBIGUOUS_PAIRING)

        decided = cand.decision is not None
        if o.kind != "candidate" and not decided and not is_new:
            # 自動で解決するのは、判定がまだ無いときだけ (同時の PUT の判定を消さない)。
            res = await db.execute(
                update(CancelCandidate)
                .where(CancelCandidate.id == cand.id, CancelCandidate.decision.is_(None))
                .values(
                    status=STATUS_RESOLVED,
                    resolution=(
                        RESOLUTION_TRANSFER if o.kind == "transfer" else RESOLUTION_ACTUAL_FOUND
                    ),
                    evidence_date=o.evidence.day if o.evidence else None,
                    evidence_time=o.evidence.at if o.evidence else None,
                )
            )
            if res.rowcount == 0:
                await db.refresh(cand)
                decided = cand.decision is not None
        if o.kind == "candidate":
            cand.status = STATUS_OPEN
            cand.resolution = None
            cand.evidence_date = None
            cand.evidence_time = None
        elif decided:
            # 人が判定した後で証拠が見つかった: 消さずに印を付ける
            cand.status = STATUS_OPEN
            cand.resolution = None
            cand.evidence_date = o.evidence.day if o.evidence else None
            cand.evidence_time = o.evidence.at if o.evidence else None
            flags.append(FLAG_EVIDENCE_FOUND)
        else:
            cand.status = STATUS_RESOLVED
            cand.resolution = (
                RESOLUTION_TRANSFER if o.kind == "transfer" else RESOLUTION_ACTUAL_FOUND
            )
            cand.evidence_date = o.evidence.day if o.evidence else None
            cand.evidence_time = o.evidence.at if o.evidence else None
        cand.flags = flags
        if confirmed:
            cand.state = STATE_CONFIRMED
        cand.refreshed_at = now

        if cand.status == STATUS_OPEN:
            counts["candidates"] += 1
            if decided:
                counts["decided"] += 1
        elif cand.resolution == RESOLUTION_TRANSFER:
            counts["transfers"] += 1
        else:
            counts["resolved"] += 1
    await db.flush()  # 見込みを先に書く (職員の行が外部キーで指すため)
    if new_staff:
        db.add_all(new_staff)
    if baseline.candidates_extracted_at is None:
        baseline.candidates_extracted_at = now
    await db.flush()
    return {"week_start": first.isoformat(), "baseline_visits": len(rows), **counts}


async def run_extraction(
    db: AsyncSession, now: datetime, *, week_start: date | None = None
) -> dict[str, Any]:
    """週が終わった控えの週の見込みを作る・見直す (commit しない・何回流しても同じ).

    ``week_start`` を省くと、終わった週のうち、いまの週から :data:`LOOKBACK_WEEKS` 週前までの
    控えの週をすべて見る。指定すると、その週だけ (月曜・控えがある・終わっている週)。
    """
    today = today_jst(now)
    if week_start is not None:
        if week_start.weekday() != 0:
            raise ExtractWeekError("week_start は月曜の日付にしてください")
        if week_start + timedelta(days=7) > today:
            raise ExtractWeekError("week_start は、終わった週にしてください")
        baselines = list(
            await db.scalars(select(WeekBaseline).where(WeekBaseline.week_start == week_start))
        )
        if not baselines:
            raise ExtractWeekError("その週の元の予定の控えがありません")
    else:
        oldest = monday_of(today) - timedelta(weeks=LOOKBACK_WEEKS)
        baselines = list(
            (
                await db.scalars(
                    select(WeekBaseline)
                    .where(
                        WeekBaseline.week_start >= oldest,
                        WeekBaseline.week_start <= today - timedelta(days=7),
                    )
                    .order_by(WeekBaseline.week_start)
                )
            ).all()
        )
    recorded = await record_day_facts(db, now)
    weeks = []
    for b in baselines:
        week_iso = b.week_start.isoformat()
        for attempt in (1, 2):
            try:
                async with db.begin_nested():
                    weeks.append(await extract_week(db, b, now))
                break
            except IntegrityError:
                # 同時に流れた抜き出しが先に見込みを作った: その週だけ戻し、もう一度 (今度は見直し)。
                if attempt == 2:
                    weeks.append({"week_start": week_iso, "error": "conflict"})
                else:
                    await db.refresh(b)
    return {"weeks": weeks, "day_status_recorded": recorded}


# ---------------------------------------------------------------------------
# 一覧・判定・率
# ---------------------------------------------------------------------------


async def _staff_rows(
    db: AsyncSession, ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CancelCandidateStaff]]:
    out: dict[uuid.UUID, list[CancelCandidateStaff]] = defaultdict(list)
    if not ids:
        return out
    rows = await db.scalars(
        select(CancelCandidateStaff).where(CancelCandidateStaff.candidate_id.in_(ids))
    )
    for s in rows.all():
        out[s.candidate_id].append(s)
    for v in out.values():
        v.sort(key=lambda s: 0 if s.role == ROLE_PRIMARY else 1)
    return out


async def _patient_names(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(select(Patient.id, Patient.name).where(Patient.id.in_(ids)))
    return dict(rows.all())


async def _staff_names(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(select(Staff.id, Staff.name).where(Staff.id.in_(ids)))
    return dict(rows.all())


async def _user_names(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(
        select(User.id, User.display_name, User.username, User.email).where(User.id.in_(ids))
    )
    return {uid: dn or un or em or "" for uid, dn, un, em in rows.all()}


def _hm(t: time | None) -> str | None:
    return t.strftime("%H:%M") if t else None


async def serialize(db: AsyncSession, cands: list[CancelCandidate]) -> list[dict[str, Any]]:
    staff = await _staff_rows(db, [c.id for c in cands])
    pnames = await _patient_names(db, {c.patient_id for c in cands if c.patient_id})
    snames = await _staff_names(db, {s.staff_id for v in staff.values() for s in v if s.staff_id})
    unames = await _user_names(db, {c.decided_by_user_id for c in cands if c.decided_by_user_id})
    out = []
    for c in cands:
        decided_at = c.decided_at
        if decided_at is not None and decided_at.tzinfo is None:
            decided_at = decided_at.replace(tzinfo=UTC)
        out.append(
            {
                "id": str(c.id),
                "week_start": c.week_start.isoformat(),
                "visit_date": c.visit_date.isoformat(),
                "start_time": _hm(c.start_time),
                "end_time": _hm(c.end_time),
                "patient": {
                    "id": str(c.patient_id) if c.patient_id else None,
                    "name": (pnames.get(c.patient_id) if c.patient_id else None)
                    or c.patient_name
                    or "",
                },
                "staff": [
                    {
                        "staff_id": str(s.staff_id) if s.staff_id else None,
                        "name": (snames.get(s.staff_id) if s.staff_id else None)
                        or s.staff_name
                        or "",
                        "role": s.role,
                        "counted": bool(s.counted),
                    }
                    for s in staff.get(c.id, [])
                ],
                "flags": list(c.flags or []),
                "state": c.state,
                "decision": c.decision,
                "note": c.note,
                "decided_by_name": unames.get(c.decided_by_user_id)
                if c.decided_by_user_id
                else None,
                "decided_at": decided_at.astimezone(JST).isoformat() if decided_at else None,
            }
        )
    return out


async def undecided_count(db: AsyncSession, first: date, last: date) -> int:
    n = await db.scalar(
        select(func.count()).where(
            CancelCandidate.status == STATUS_OPEN,
            CancelCandidate.decision.is_(None),
            CancelCandidate.visit_date >= first,
            CancelCandidate.visit_date <= last,
        )
    )
    return int(n or 0)


async def list_candidates(db: AsyncSession, month: str, *, only_undecided: bool) -> dict[str, Any]:
    first, last = month_bounds(month)
    stmt = select(CancelCandidate).where(
        CancelCandidate.status == STATUS_OPEN,
        CancelCandidate.visit_date >= first,
        CancelCandidate.visit_date <= last,
    )
    if only_undecided:
        stmt = stmt.where(CancelCandidate.decision.is_(None))
    cands = list(
        (
            await db.scalars(
                stmt.order_by(
                    CancelCandidate.visit_date, CancelCandidate.start_time, CancelCandidate.id
                )
            )
        ).all()
    )
    return {
        "month": month,
        "undecided_count": await undecided_count(db, first, last),
        "items": await serialize(db, cands),
    }


class DecisionError(ValueError):
    """判定の値が正しくない (422)."""


_UNSET: Any = object()


async def decide(
    db: AsyncSession,
    cand: CancelCandidate,
    *,
    user_id: uuid.UUID | None,
    decision: str | None,
    note: str | None | Any = _UNSET,
    counted_staff_ids: list[uuid.UUID] | None = None,
    now: datetime,
) -> None:
    """人の判定を保存し、履歴を 1 行足す (commit しない)."""
    if decision is not None and decision not in DECISIONS:
        raise DecisionError("decision は patient・office・not_cancel・null のどれかです")
    staff = (await _staff_rows(db, [cand.id])).get(cand.id, [])
    if counted_staff_ids is not None:
        on_candidate = {s.staff_id for s in staff if s.staff_id}
        unknown = set(counted_staff_ids) - on_candidate
        if unknown:
            raise DecisionError("counted_staff_ids に、この見込みに無い職員があります")
    old_counted = sorted(str(s.staff_id) for s in staff if s.counted and s.staff_id)
    history = CancelCandidateDecision(
        candidate_id=cand.id,
        changed_by_user_id=user_id,
        changed_at=now,
        old_decision=cand.decision,
        new_decision=decision,
        old_note=cand.note,
        new_note=cand.note if note is _UNSET else note,
        old_counted=old_counted,
    )
    if counted_staff_ids is not None:
        keep = set(counted_staff_ids)
        for s in staff:
            s.counted = s.staff_id in keep
    history.new_counted = sorted(str(s.staff_id) for s in staff if s.counted and s.staff_id)
    changed = cand.decision != decision
    cand.decision = decision
    if note is not _UNSET:
        cand.note = note
    # 誰が・いつは、判定が変わったときだけ入れ替える (メモ・数える職員だけの保存では変えない)。
    # 判定を外したら、誰が・いつも外す (履歴の行は残る)。
    if changed:
        cand.decided_by_user_id = user_id if decision is not None else None
        cand.decided_at = now if decision is not None else None
    db.add(history)
    await db.flush()


@dataclass
class _Tally:
    baseline_visits: int = 0
    patient_cancels: int = 0
    office_cancels: int = 0
    undecided: int = 0

    @property
    def total(self) -> int:
        return self.patient_cancels + self.office_cancels


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


@dataclass
class _MonthData:
    weeks_covered: list[date]
    weeks_pending: list[date]
    rows: list[WeekBaselineVisit]
    cands: list[CancelCandidate]
    staff: dict[uuid.UUID, list[CancelCandidateStaff]]


async def _month_data(db: AsyncSession, month: str, now: datetime) -> _MonthData:
    """率に数える週 (終わって抜き出した週) の元の予定と、開いている見込み."""
    first, last = month_bounds(month)
    today = today_jst(now)
    heads = (
        await db.execute(
            select(WeekBaseline.id, WeekBaseline.week_start, WeekBaseline.candidates_extracted_at)
            .where(
                WeekBaseline.week_start <= last,
                WeekBaseline.week_start >= first - timedelta(days=6),
            )
            .order_by(WeekBaseline.week_start)
        )
    ).all()
    counted = {
        bid: ws
        for bid, ws, extracted in heads
        if extracted is not None and ws + timedelta(days=7) <= today
    }
    pending = [ws for bid, ws, _ in heads if bid not in counted]
    rows: list[WeekBaselineVisit] = []
    cands: list[CancelCandidate] = []
    if counted:
        rows = list(
            (
                await db.scalars(
                    select(WeekBaselineVisit).where(
                        WeekBaselineVisit.baseline_id.in_(list(counted)),
                        WeekBaselineVisit.visit_date >= first,
                        WeekBaselineVisit.visit_date <= last,
                    )
                )
            ).all()
        )
        cands = list(
            (
                await db.scalars(
                    select(CancelCandidate).where(
                        CancelCandidate.status == STATUS_OPEN,
                        CancelCandidate.week_start.in_(list(counted.values())),
                        CancelCandidate.visit_date >= first,
                        CancelCandidate.visit_date <= last,
                    )
                )
            ).all()
        )
    staff = await _staff_rows(db, [c.id for c in cands])
    return _MonthData(sorted(counted.values()), pending, rows, cands, staff)


def _count_cancel(t: _Tally, decision: str | None) -> None:
    if decision == DECISION_PATIENT:
        t.patient_cancels += 1
    elif decision == DECISION_OFFICE:
        t.office_cancels += 1
    elif decision is None:
        t.undecided += 1


async def cancel_rates(db: AsyncSession, month: str, now: datetime | None = None) -> dict[str, Any]:
    first, last = month_bounds(month)
    md = await _month_data(db, month, now or datetime.now(UTC))
    tally: dict[uuid.UUID, _Tally] = defaultdict(_Tally)
    fallback_names: dict[uuid.UUID, str] = {}
    for r in md.rows:
        for _role, sid, name in _baseline_staff(r):
            if sid is None:
                continue
            tally[sid].baseline_visits += 1
            if name:
                fallback_names.setdefault(sid, name)
    for c in md.cands:
        for s in md.staff.get(c.id, []):
            if s.staff_id is None or not s.counted:
                continue
            _count_cancel(tally[s.staff_id], c.decision)
            if s.staff_name:
                fallback_names.setdefault(s.staff_id, s.staff_name)
    names = await _staff_names(db, set(tally))
    items = []
    for sid, t in tally.items():
        items.append(
            {
                "staff_id": str(sid),
                "name": names.get(sid) or fallback_names.get(sid) or "",
                "baseline_visits": t.baseline_visits,
                "patient_cancels": t.patient_cancels,
                "office_cancels": t.office_cancels,
                "total_cancels": t.total,
                "rate_patient": _rate(t.patient_cancels, t.baseline_visits),
                "rate_office": _rate(t.office_cancels, t.baseline_visits),
                "rate_total": _rate(t.total, t.baseline_visits),
                "undecided": t.undecided,
            }
        )
    items.sort(
        key=lambda x: (
            x["rate_total"] is None,
            -(x["rate_total"] or 0.0),
            x["name"],
        )
    )
    return {
        "month": month,
        "undecided_count": await undecided_count(db, first, last),
        "weeks_covered": [w.isoformat() for w in md.weeks_covered],
        "weeks_pending": [w.isoformat() for w in md.weeks_pending],
        "staff": items,
    }


async def staff_cancel_detail(
    db: AsyncSession, staff_id: uuid.UUID, month: str, now: datetime | None = None
) -> dict[str, Any] | None:
    """職員 1 人の患者様ごとの内訳. 職員が無ければ None."""
    staff_row = await db.get(Staff, staff_id)
    if staff_row is None:
        return None
    md = await _month_data(db, month, now or datetime.now(UTC))
    tally: dict[str, _Tally] = defaultdict(_Tally)
    pid_of: dict[str, uuid.UUID | None] = {}
    pname_of: dict[str, str | None] = {}
    for r in md.rows:
        if not any(sid == staff_id for _role, sid, _name in _baseline_staff(r)):
            continue
        key = _patient_key(r.patient_id, r.patient_name, str(r.id))
        tally[key].baseline_visits += 1
        pid_of[key], pname_of[key] = r.patient_id, r.patient_name
    for c in md.cands:
        if not any(s.staff_id == staff_id and s.counted for s in md.staff.get(c.id, [])):
            continue
        key = _patient_key(c.patient_id, c.patient_name, str(c.baseline_visit_id))
        _count_cancel(tally[key], c.decision)
        pid_of.setdefault(key, c.patient_id)
        pname_of.setdefault(key, c.patient_name)
    pnames = await _patient_names(db, {p for p in pid_of.values() if p})
    patients = [
        {
            "patient_id": str(pid_of[k]) if pid_of.get(k) else None,
            "name": (pnames.get(pid_of[k]) if pid_of.get(k) else None) or pname_of.get(k) or "",
            "baseline_visits": t.baseline_visits,
            "patient_cancels": t.patient_cancels,
            "office_cancels": t.office_cancels,
            "total_cancels": t.total,
        }
        for k, t in tally.items()
    ]
    patients.sort(key=lambda x: (-x["total_cancels"], -x["baseline_visits"], x["name"]))
    return {
        "staff_id": str(staff_id),
        "name": staff_row.name,
        "month": month,
        "patients": patients,
    }
