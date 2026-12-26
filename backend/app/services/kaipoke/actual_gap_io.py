"""実績だけ時刻が変わった訪問 — 材料を読む・実績を取る・らく助の訪問を合わせる.

正典: ``docs/plans/inbound-actual-gap-design-2026-12-07.md`` §3-1。判定そのものは
``actual_gap.find_actual_gaps`` (純粋な関数) が持つ。ここは DB と RPA の出入りだけ。

* 実績の CSV は ``sources.fetch_month_csv(kind=actual_csv, wait=False)`` で取る
  (読み取りだけ・export の守りを通る・``kaipoke_source_snapshots`` に置く)。
* 予定の側は、取り込みで保存した週の現況 CSV (``kaipoke_csv_snapshots``) をそのまま使う。
* 合わせるときは、既存の「今週だけ移動」(``schedule_v2._apply_visit_move_week_only``)
  と同じ道を通る (2 名訪問の組も一緒に動く・``manual_week``・操作の記録)。
* 人の答え (実績に合わせる／予定のままにする) は ``kaipoke_actual_gap_choices`` に覚える
  (§8)。予定のままは一覧に出さず数だけ。実績に合わせた分が **取り込みで** 予定の時刻に
  戻っていれば、``/check`` のときに同じ道でもう一度合わせる (人が戻した分は合わせ直さず、
  もう一度聞く)。カイポケへは書かない。
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, or_, select

from app.models.kaipoke_actual_gap_choice import (
    CHOICE_ACTUAL,
    CHOICE_PLAN,
    KaipokeActualGapChoice,
)
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import VISIT_STATUS_CANCELLED, VISIT_STATUS_PLANNED, Visit
from app.services.kaipoke.actual_gap import (
    ActualGap,
    ActualGapResult,
    DatedRow,
    GapVisit,
    find_actual_gaps,
    month_dated_rows,
    week_dated_rows,
)
from app.services.kaipoke.inbound import NOTE_STAMP_PREFIX, load_checked_in_visit_ids
from app.services.kaipoke.plan_actual_compare import parse_rows
from app.services.kaipoke.sources import KIND_ACTUAL_CSV, STATUS_OK, fetch_month_csv
from app.services.kaipoke_client import KaipokeHumanCheckError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.kaipoke_client import KaipokeClient

#: 見ていない理由 (画面にそのまま出す)。
MSG_FUTURE = "まだ実績の無い週なので、ずれは見ていません"
MSG_ACTUAL_FAILED = "実績を読めなかったので、ずれは見ていません"
MSG_ACTUAL_EMPTY = "カイポケに実績がまだ無いので、ずれは見ていません"
MSG_NO_PLAN = "取り込みのときの予定が見つからないので、ずれは見ていません"
MSG_BUSY = "別の読み込み中なので、ずれは見ていません"

#: 合わせたとき訪問の ``note`` に足す行の頭 (取り込みの刻印 ``NOTE_STAMP_PREFIX`` とは別)。
ALIGN_NOTE_PREFIX = "カイポケの実績に合わせる"


class ActualGapNotChecked(Exception):  # noqa: N818 — 「見ていない」は失敗ではない
    """ずれを見られなかった (理由は ``message``)。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def past_week_days(week_start: date, today: date) -> list[date]:
    """週 (月〜日) のうち今日までの日。"""
    return [d for d in (week_start + timedelta(days=i) for i in range(7)) if d <= today]


def months_of(days: list[date]) -> list[str]:
    return sorted({f"{d.year:04d}-{d.month:02d}" for d in days})


def _hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def _rows_to_csv(rows: list[dict[str, Any]]) -> str:
    """``kaipoke_source_snapshots.rows`` (ヘッダ名の dict) → CSV の文字 (parse_rows に渡す)。"""
    header: list[str] = []
    for row in rows:
        for key in row:
            if key not in header:
                header.append(key)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(k, "") for k in header])
    return buf.getvalue()


async def fetch_week_actuals(
    db: AsyncSession, client: KaipokeClient, week_start: date, today: date
) -> list[str]:
    """週の今日までの日を含む月の実績 CSV を取って置き、取れた月 (``YYYY-MM``) を返す。

    RPA が塞がっていれば export を呼ばずに ``ActualGapNotChecked(MSG_BUSY)``
    (``fetch_month_csv(wait=False)`` は空きを待たないため、ここで 1 回だけ確かめる)。
    月をまたぐ週で片方の月が空・失敗なら、その月は飛ばして取れた月だけで見る。
    どの月も取れなければ ``ActualGapNotChecked``。
    """
    from app.services.kaipoke.sources import _MSG_JOB_RUNNING, _MSG_RPA_BUSY, _rpa_busy_reason

    days = past_week_days(week_start, today)
    if not days:
        raise ActualGapNotChecked(MSG_FUTURE)
    try:
        busy = await _rpa_busy_reason(db, client, job_id=None)
    except KaipokeHumanCheckError as exc:
        raise ActualGapNotChecked(str(exc)) from exc
    if busy is not None:
        # 状態を確かめられなかったときは「読めなかった」(塞がっているとは限らない)。
        raise ActualGapNotChecked(
            MSG_BUSY if busy in (_MSG_JOB_RUNNING, _MSG_RPA_BUSY) else MSG_ACTUAL_FAILED
        )
    fetched: list[str] = []
    failed = False
    for month in months_of(days):
        result = await fetch_month_csv(db, client, KIND_ACTUAL_CSV, month, wait=False)
        if result.status == STATUS_OK:
            fetched.append(month)
        elif result.human_check:
            raise ActualGapNotChecked(result.error or MSG_ACTUAL_FAILED)
        elif result.error is not None:
            failed = True
    if not fetched:
        raise ActualGapNotChecked(MSG_ACTUAL_FAILED if failed else MSG_ACTUAL_EMPTY)
    return fetched


async def _plan_rows(db: AsyncSession, week_start: date) -> list[DatedRow]:
    snap = await db.scalar(
        select(KaipokeCsvSnapshot)
        .where(
            KaipokeCsvSnapshot.week_start == week_start,
            KaipokeCsvSnapshot.division == "plan",
        )
        .order_by(KaipokeCsvSnapshot.fetched_at.desc())
        .limit(1)
    )
    if snap is not None:
        return week_dated_rows(parse_rows(snap.csv_text), week_start)
    # 週の写しが無ければ、月まるごとの写しで足りるか見る (両方の月とも要る)。
    out: list[DatedRow] = []
    for month in months_of([week_start + timedelta(days=i) for i in range(7)]):
        msnap = await db.scalar(
            select(KaipokeCsvSnapshot)
            .where(
                KaipokeCsvSnapshot.month == month,
                KaipokeCsvSnapshot.week_start.is_(None),
                KaipokeCsvSnapshot.division == "plan",
            )
            .order_by(KaipokeCsvSnapshot.fetched_at.desc())
            .limit(1)
        )
        if msnap is None:
            raise ActualGapNotChecked(MSG_NO_PLAN)
        year, mon = int(month[:4]), int(month[5:7])
        out += month_dated_rows(
            parse_rows(msnap.csv_text), year=year, month=mon, week_start=week_start
        )
    return out


async def _actual_rows(
    db: AsyncSession, week_start: date, today: date, months: list[str] | None = None
) -> list[DatedRow]:
    """置いてある実績の写し → 週の今日までの日の行。

    ``months`` を渡せばその月だけを読む (いま取れた月)。実績の無い月・読めなかった月は
    飛ばし、どの月も無いときだけ ``ActualGapNotChecked``。
    """
    days = past_week_days(week_start, today)
    if not days:
        raise ActualGapNotChecked(MSG_FUTURE)
    out: list[DatedRow] = []
    found = False
    for month in months_of(days):
        if months is not None and month not in months:
            continue
        year, mon = int(month[:4]), int(month[5:7])
        snap = await db.scalar(
            select(KaipokeSourceSnapshot).where(
                KaipokeSourceSnapshot.kind == KIND_ACTUAL_CSV,
                KaipokeSourceSnapshot.period_start == date(year, mon, 1),
            )
        )
        if snap is None or snap.status != STATUS_OK:
            continue
        found = True
        out += month_dated_rows(
            parse_rows(_rows_to_csv(snap.rows or [])), year=year, month=mon, week_start=week_start
        )
    if not found:
        raise ActualGapNotChecked(MSG_ACTUAL_FAILED)
    return out


async def _week_visits(db: AsyncSession, week_start: date, today: date) -> list[GapVisit]:
    rows = (
        await db.execute(
            select(Visit, Patient.name)
            .join(Patient, Patient.id == Visit.patient_id)
            .where(
                Visit.visit_date >= week_start,
                Visit.visit_date <= min(week_start + timedelta(days=6), today),
                Visit.deleted_at.is_(None),
                Visit.status != VISIT_STATUS_CANCELLED,
            )
        )
    ).all()
    staff_ids = {sid for v, _ in rows for sid in (v.primary_staff_id, v.secondary_staff_id) if sid}
    names: dict[uuid.UUID, str] = {}
    if staff_ids:
        names = dict(
            (await db.execute(select(Staff.id, Staff.name).where(Staff.id.in_(staff_ids)))).all()
        )
    return [
        GapVisit(
            id=v.id,
            visit_date=v.visit_date,
            patient_name=patient_name,
            start=_hhmm(v.start_time),
            end=_hhmm(v.end_time),
            staff_names=tuple(
                names.get(sid, "") for sid in (v.primary_staff_id, v.secondary_staff_id) if sid
            ),
        )
        for v, patient_name in rows
    ]


async def compute_week_gaps(
    db: AsyncSession, week_start: date, today: date, months: list[str] | None = None
) -> ActualGapResult:
    """置いてある予定・実績の写しと、いまのらく助の訪問からずれを出す (RPA は呼ばない)。

    ``months`` は実績を読む月 (``fetch_week_actuals`` が返した月)。省けば置いてある月すべて。
    """
    actual = await _actual_rows(db, week_start, today, months)
    plan = await _plan_rows(db, week_start)
    visits = await _week_visits(db, week_start, today)
    checked = await load_checked_in_visit_ids(db, [v.id for v in visits])
    return find_actual_gaps(plan, actual, visits, checked, today)


# --- 人の答え (§8) ---------------------------------------------------------------

#: ずれの目印 = 日・利用者・担当・予定の開始と終わり・実績の開始と終わり (訪問の id は使わない)。
GapKey = tuple[date, str, str, str, str, str, str]


def gap_key(g: ActualGap) -> GapKey:
    return (
        g.visit_date,
        g.patient_name,
        g.staff_name,
        g.plan_start,
        g.plan_end,
        g.actual_start,
        g.actual_end,
    )


def _choice_key(c: KaipokeActualGapChoice) -> GapKey:
    return (
        c.visit_date,
        c.patient_name,
        c.staff_name,
        _hhmm(c.plan_start),
        _hhmm(c.plan_end),
        _hhmm(c.actual_start),
        _hhmm(c.actual_end),
    )


async def _choice_rows(db: AsyncSession, days: set[date]) -> dict[GapKey, KaipokeActualGapChoice]:
    if not days:
        return {}
    rows = (
        await db.scalars(
            select(KaipokeActualGapChoice).where(KaipokeActualGapChoice.visit_date.in_(days))
        )
    ).all()
    return {_choice_key(c): c for c in rows}


async def record_choices(
    db: AsyncSession, gaps: list[ActualGap], choice: str, user_id: uuid.UUID
) -> None:
    """答えを覚える (同じ目印があれば答えを置き換える)。commit は呼び出し側。"""
    if not gaps:
        return
    existing = await _choice_rows(db, {g.visit_date for g in gaps})
    for g in gaps:
        key = gap_key(g)
        row = existing.get(key)
        if row is None:
            row = KaipokeActualGapChoice(
                visit_date=g.visit_date,
                patient_name=g.patient_name,
                staff_name=g.staff_name,
                plan_start=time.fromisoformat(g.plan_start),
                plan_end=time.fromisoformat(g.plan_end),
                actual_start=time.fromisoformat(g.actual_start),
                actual_end=time.fromisoformat(g.actual_end),
                choice=choice,
                chosen_by_user_id=user_id,
            )
            db.add(row)
            existing[key] = row
        else:
            # 同じ答えでも答え直した時刻にする (値が変わらないと onupdate が効かないため)。
            row.choice = choice
            row.chosen_by_user_id = user_id
            row.updated_at = datetime.now(UTC)
    await db.flush()


@dataclass
class WeekGaps:
    """人に聞くずれと、答えてあるずれ。"""

    #: ``gaps`` = まだ答えていないずれだけ。``kept_plan`` = 予定のままと答えた数。
    result: ActualGapResult
    #: 実績に合わせると答えたのに、らく助の訪問が予定の時刻に戻っているずれ (合わせ直す)。
    to_reapply: list[ActualGap] = field(default_factory=list)
    #: 実績に合わせると答えたのに、もう打刻があるので合わせ直さないずれ。
    checked_in_answered: list[ActualGap] = field(default_factory=list)


def _import_wrote_last(note: str | None) -> bool:
    """訪問の ``note`` の最後の行が取り込みの刻印 (``カイポケ取込 m/d: …``) か。

    取り込みは訪問を書くとき必ずこの行を足す: 置換取込は訪問を消して作り直し
    (新しい id・``note`` はこの 1 行)、差分取込は同じ訪問の時刻を書き換えてこの行を足す。
    人の移動・「戻る」は ``note`` を変えず、合わせるとき (``align_visits``) は
    ``ALIGN_NOTE_PREFIX`` の行を足す。なので、合わせた後に最後の行が取り込みの刻印なら、
    合わせた後に取り込みが書いた訪問。"""
    lines = [line for line in (note or "").splitlines() if line.strip()]
    return bool(lines) and lines[-1].startswith(f"{NOTE_STAMP_PREFIX} ")


async def list_week_gaps(
    db: AsyncSession,
    week_start: date,
    today: date,
    months: list[str] | None = None,
    *,
    forget_human_reverted: bool = False,
) -> WeekGaps:
    """ずれを出し、人の答えで分ける (RPA は呼ばない・訪問は変えない)。

    ``actual`` と答えたのに予定の時刻にあるずれは、合わせた後に **取り込みが** 訪問を
    書いた (``_import_wrote_last``) ときだけ合わせ直しへ回す。人が「戻る」や移動で
    予定の時刻へ戻したものは、ふつうのずれとして聞く (人の判断を自動で覆さない)。
    訪問の作られた時刻 (``created_at``) は使わない: 差分取込は訪問を作り直さず、
    その場で時刻を書き換えるため。

    ``forget_human_reverted=True`` (``POST /check`` だけ) なら、人が戻したずれの
    ``actual`` の答えを消す (flush まで・commit は呼び出し側)。消さないと、次の置換取込が
    訪問を刻印付きで作り直したとき、人が戻したものを自動で合わせ直してしまうため。
    """
    result = await compute_week_gaps(db, week_start, today, months)
    choice_rows = await _choice_rows(db, {week_start + timedelta(days=i) for i in range(7)})
    choices = {k: c.choice for k, c in choice_rows.items()}
    out = WeekGaps(result=result)
    answered_actual = [g for g in result.gaps if choices.get(gap_key(g)) == CHOICE_ACTUAL]
    notes: dict[uuid.UUID, str | None] = {}
    if answered_actual:
        notes = dict(
            (
                await db.execute(
                    select(Visit.id, Visit.note).where(
                        Visit.id.in_([g.visit_id for g in answered_actual])
                    )
                )
            ).all()
        )
    ask: list[ActualGap] = []
    human_reverted: list[ActualGap] = []
    for g in result.gaps:
        answer = choices.get(gap_key(g))
        if answer == CHOICE_PLAN:
            result.kept_plan += 1
        elif answer == CHOICE_ACTUAL and _import_wrote_last(notes.get(g.visit_id)):
            out.to_reapply.append(g)
        else:
            if answer == CHOICE_ACTUAL:
                human_reverted.append(g)
            ask.append(g)
    result.gaps = ask
    if forget_human_reverted and human_reverted:
        # 1 文で消す: 同時の /check が同じ行を消しても StaleDataError にならない。
        # 行ごとに「読んだときの updated_at より新しくない」ものだけ消すので、読んだ後に
        # ［実績に合わせる］で覚え直した答えは、時計や commit の順に関係なく残る。
        seen = [choice_rows[gap_key(g)] for g in human_reverted]
        await db.execute(
            delete(KaipokeActualGapChoice)
            .where(
                KaipokeActualGapChoice.choice == CHOICE_ACTUAL,
                or_(
                    *(
                        and_(
                            KaipokeActualGapChoice.id == c.id,
                            KaipokeActualGapChoice.updated_at <= c.updated_at,
                        )
                        for c in seen
                    )
                ),
            )
            .execution_options(synchronize_session="fetch")
        )
    out.checked_in_answered = [
        g for g in result.checked_in_gaps if choices.get(gap_key(g)) == CHOICE_ACTUAL
    ]
    return out


async def keep_plan(
    db: AsyncSession,
    *,
    week_start: date,
    visit_ids: list[uuid.UUID],
    today: date,
    user_id: uuid.UUID,
    months: list[str] | None = None,
) -> tuple[list[uuid.UUID], list[tuple[uuid.UUID, str]]]:
    """［予定のままにする］を覚える。訪問もカイポケも変えない。commit は呼び出し側。

    目印は画面から受け取らず、合わせるときと同じく置いてある写しから出し直したずれで決める
    (``months`` = 最後の ``/check`` で読めた月だけ)。
    戻り値 = (覚えた訪問の id, 覚えなかった訪問の id と理由 ``no_longer_gap``)。
    """
    gaps = {g.visit_id: g for g in (await compute_week_gaps(db, week_start, today, months)).gaps}
    kept: list[ActualGap] = []
    skipped: list[tuple[uuid.UUID, str]] = []
    for vid in dict.fromkeys(visit_ids):
        g = gaps.get(vid)
        if g is None:
            skipped.append((vid, "no_longer_gap"))
        else:
            kept.append(g)
    await record_choices(db, kept, CHOICE_PLAN, user_id)
    return [g.visit_id for g in kept], skipped


# --- 合わせる ------------------------------------------------------------------


class ActualGapCheckedInError(Exception):
    """合わせようとした訪問 (2 名訪問の組を含む) に打刻が付いている。"""

    def __init__(self, visit_ids: list[uuid.UUID]) -> None:
        super().__init__(f"checked in: {visit_ids}")
        self.visit_ids = visit_ids


@dataclass
class AlignOverlap:
    visit_id: uuid.UUID
    staff_name: str
    other_patient_name: str
    other_start: str
    other_end: str


@dataclass
class AlignResult:
    aligned: list[uuid.UUID] = field(default_factory=list)
    #: 合わせなかった訪問 → 理由 (``not_found`` = 訪問が無い / ``no_longer_gap`` =
    #: もうずれの一覧に無い (合わせ済み・予定や実績が変わった) / ``not_planned`` = 予定でない /
    #: ``checked_in`` = 打刻がある (``skip_checked_in=True`` のときだけ))。
    skipped: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    overlaps: list[AlignOverlap] = field(default_factory=list)


def _overlaps(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    return a_start < b_end and b_start < a_end


async def align_visits(
    db: AsyncSession,
    *,
    week_start: date,
    visit_ids: list[uuid.UUID],
    today: date,
    user_id: uuid.UUID,
    skip_checked_in: bool = False,
    clear_redo: bool = True,
    months: list[str] | None = None,
) -> AlignResult:
    """ずれの訪問を実績の時刻に合わせ、答え (``actual``) を覚える。commit は呼び出し側。

    実績の時刻は画面から受け取らず、置いてある写しから出し直したずれの一覧で決める。
    打刻が 1 つでも付いていれば (2 名訪問の組を含む) 何も変えずに
    ``ActualGapCheckedInError`` を投げる。``skip_checked_in=True`` (取り込みの後に
    合わせ直すとき) は投げずに、打刻のある訪問だけ ``checked_in`` で飛ばす。
    ``clear_redo=False`` (自動の合わせ直し) は「戻る」の redo 枝を消さない (人が押した
    ときだけ消す)。``months`` = 最後の ``/check`` で読めた月 (省けば置いてある月すべて)。
    合わせた訪問の ``note`` に ``ALIGN_NOTE_PREFIX`` の行を足す (``_import_wrote_last``)。
    """
    from app.api.v1.schedule_v2 import _apply_visit_move_week_only
    from app.services.op_log_service import (
        clear_redo_branch,
        fmt_time,
        fmt_weekday,
        record_op,
    )

    requested = list(dict.fromkeys(visit_ids))
    # 訪問の行を FOR UPDATE で押さえてから打刻を確かめる。打刻の行は訪問を外部キーで
    # 指すので、PostgreSQL では押さえている間の打刻の書き込みが commit まで待つ
    # (確かめた後に打刻が入って時刻だけ動く、を防ぐ)。SQLite では何もしない。
    targets = list(
        (
            await db.scalars(
                select(Visit)
                .where(Visit.id.in_(requested), Visit.deleted_at.is_(None))
                .order_by(Visit.id)
                .with_for_update()
            )
        ).all()
    )
    # 2 名訪問の組 (同じ方・日・開始) も押さえて打刻を確かめる (組ごと動くため)。
    group_of: dict[uuid.UUID, set[uuid.UUID]] = {}
    for v in targets:
        group_of[v.id] = set(
            (
                await db.scalars(
                    select(Visit.id)
                    .where(
                        Visit.patient_id == v.patient_id,
                        Visit.visit_date == v.visit_date,
                        Visit.start_time == v.start_time,
                        Visit.deleted_at.is_(None),
                    )
                    .order_by(Visit.id)
                    .with_for_update()
                )
            ).all()
        )
    group_ids = set().union(*group_of.values())
    checked = await load_checked_in_visit_ids(db, list(group_ids))
    if checked and not skip_checked_in:
        raise ActualGapCheckedInError(sorted(checked, key=str))
    blocked = {vid for vid, ids in group_of.items() if ids & checked}

    gaps = {g.visit_id: g for g in (await compute_week_gaps(db, week_start, today, months)).gaps}
    by_id = {v.id: v for v in targets}
    result = AlignResult()
    op_group = uuid.uuid4()
    moved_ids: set[uuid.UUID] = set()
    #: 実際に動かした訪問 (組の相手として一緒に動いたものは入れない・重なりを 2 度出さない)。
    moved_heads: list[Visit] = []
    cleared_weeks: set[tuple[int, int]] = set()
    #: 合わせたずれ (答え ``actual`` を覚える)。
    answered: list[ActualGap] = []
    for vid in requested:
        if vid in moved_ids:
            # 古い 2 名訪問 (1 人 1 行) の相手: 先の訪問と組で動いた。もう一度は動かさない。
            result.aligned.append(vid)
            if vid in gaps:
                answered.append(gaps[vid])
            continue
        gap = gaps.get(vid)
        visit = by_id.get(vid)
        if visit is None:
            result.skipped.append((vid, "not_found"))
            continue
        if vid in blocked:
            result.skipped.append((vid, "checked_in"))
            continue
        if gap is None:
            result.skipped.append((vid, "no_longer_gap"))
            continue
        if visit.status != VISIT_STATUS_PLANNED:
            result.skipped.append((vid, "not_planned"))
            continue
        old_start = visit.start_time
        new_start = time.fromisoformat(gap.actual_start)
        new_end = time.fromisoformat(gap.actual_end)
        group = list(
            (
                await db.scalars(
                    select(Visit).where(
                        Visit.patient_id == visit.patient_id,
                        Visit.visit_date == visit.visit_date,
                        Visit.start_time == old_start,
                        Visit.status == VISIT_STATUS_PLANNED,
                        Visit.deleted_at.is_(None),
                    )
                )
            ).all()
        )
        iso_year, iso_week, iso_wd = visit.visit_date.isocalendar()
        weekday = iso_wd - 1
        # 「戻る」の redo 枝は週ごとに 1 回だけ消す (各 record_op は clear_redo=False)。
        # 自動の合わせ直し (clear_redo=False) は消さない: 人が押していない操作で、
        # 人の「やり直し」を失わせないため。
        if clear_redo and (iso_year, iso_week) not in cleared_weeks:
            await clear_redo_branch(db, user_id=user_id, iso_year=iso_year, iso_week=iso_week)
            cleared_weeks.add((iso_year, iso_week))
        journal = partial(
            record_op,
            db,
            user_id=user_id,
            iso_year=iso_year,
            iso_week=iso_week,
            op_group_id=op_group,
            strict=True,
            clear_redo=False,
        )
        counters: dict[str, Any] = {"visits": 0, "patients": set()}
        await _apply_visit_move_week_only(
            db,
            patient_id=visit.patient_id,
            old_weekday=weekday,
            old_start=old_start,
            new_weekday=weekday,
            new_start=new_start,
            new_course=None,
            iso_year=iso_year,
            iso_week=iso_week,
            counters=counters,
            journal=journal,
        )
        # 「今週だけ移動」は長さを保つので、終わりの時刻は実績にそろえる。
        # note の最後に合わせた行を足す (この後に取り込みが書けば、取り込みの刻印が最後になる)。
        stamp = (
            f"{ALIGN_NOTE_PREFIX} {today.month}/{today.day}: {_hhmm(old_start)}→{gap.actual_start}"
        )
        for g in group:
            g.end_time = new_end
            g.note = f"{g.note}\n{stamp}" if g.note else stamp
            moved_ids.add(g.id)
        await db.flush()
        await record_op(
            db,
            user_id=user_id,
            iso_year=iso_year,
            iso_week=iso_week,
            op_group_id=op_group,
            op_kind="move_visit_week_only",
            label=(
                f"{gap.patient_name}様を {fmt_weekday(weekday)}{_hhmm(old_start)}→"
                f"{fmt_weekday(weekday)}{gap.actual_start} に合わせる（カイポケの実績）"
            ),
            forward_payload={
                "op": "move_visit_week_only",
                "patient_id": str(visit.patient_id),
                "iso_year": iso_year,
                "iso_week": iso_week,
                "from_weekday": weekday,
                "from_start": fmt_time(old_start),
                "to_weekday": weekday,
                "to_start": fmt_time(new_start),
            },
            inverse_payload={
                "op": "move_visit_week_only",
                "patient_id": str(visit.patient_id),
                "iso_year": iso_year,
                "iso_week": iso_week,
                "from_weekday": weekday,
                "from_start": fmt_time(new_start),
                "to_weekday": weekday,
                "to_start": fmt_time(old_start),
            },
            clear_redo=False,
        )
        moved_heads.append(visit)
        result.aligned.append(vid)
        answered.append(gap)

    await record_choices(db, answered, CHOICE_ACTUAL, user_id)
    result.overlaps = await _find_overlaps(db, moved_heads, moved_ids)
    return result


async def _find_overlaps(
    db: AsyncSession, aligned: list[Visit], moved_ids: set[uuid.UUID]
) -> list[AlignOverlap]:
    """合わせた訪問と、同じ職員の別の訪問の重なり (止めずに知らせるだけ)。"""
    out: list[AlignOverlap] = []
    for v in aligned:
        for sid in (v.primary_staff_id, v.secondary_staff_id):
            if sid is None:
                continue
            others = (
                await db.execute(
                    select(Visit, Patient.name)
                    .join(Patient, Patient.id == Visit.patient_id)
                    .where(
                        Visit.visit_date == v.visit_date,
                        Visit.deleted_at.is_(None),
                        Visit.status != VISIT_STATUS_CANCELLED,
                        Visit.id.notin_(moved_ids),
                        or_(Visit.primary_staff_id == sid, Visit.secondary_staff_id == sid),
                    )
                )
            ).all()
            staff_name = await db.scalar(select(Staff.name).where(Staff.id == sid)) or ""
            for o, pname in others:
                if _overlaps(v.start_time, v.end_time, o.start_time, o.end_time):
                    out.append(
                        AlignOverlap(
                            visit_id=v.id,
                            staff_name=staff_name,
                            other_patient_name=pname,
                            other_start=_hhmm(o.start_time),
                            other_end=_hhmm(o.end_time),
                        )
                    )
    return out
