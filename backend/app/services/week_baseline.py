"""元の予定の控え (職員ごとのキャンセル率の段階 1).

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2。

* :func:`snapshot_week` — その週のらく助の訪問 (全員・取消を除く) を控える。週に 1 回だけ。
* :func:`snapshot_on_week_send` — 週のお知らせが本番の窓口 (``kddi``・``live``) で受け付けられた
  ときに呼ぶ。その週の控えがまだ無ければ控える (送るたびに確かめるので、1 回目が失敗しても
  次の送信で控える)。控えに失敗しても SMS の送信は止めない (savepoint の中で行い、失敗は
  log に残し、管理者へ週に 1 回だけベルを出す)。
* :func:`run_monday_fallback` — 月曜 (日本時間) の手当て。その週の控えが無ければ控える。
  cron を逃した週は ``week_start`` を指定して後から流せる。
* :func:`parse_plan_csv` / :func:`backfill_from_csv` — カイポケの予定の CSV の控え
  (``kaipoke_csv_snapshots``) から、過去の週を埋める (12/14 の週だけの一回限り)。

控えは一度作ったら替えない (同じ週の 2 回目以降は何もしない)。

控えの仕組みを入れる前に送った週 (:data:`LEGACY_LAST_WEEK` まで) は、後の送り直しや月曜の
手当てでは控えない (CSV から埋める)。それより後の週は、本番の窓口の送信の記録があっても
控えが無ければ控える (試しの状態で本番の窓口へ送った記録と、本番の送信を区別できないため)。
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import Notification
from app.models.patient import Patient
from app.models.sms import SmsMessage
from app.models.staff import Staff
from app.models.visit import VISIT_STATUS_CANCELLED, Visit
from app.models.week_baseline import (
    TRIGGER_CSV_BACKFILL,
    TRIGGER_NO_SMS_MONDAY,
    TRIGGER_SMS_FIRST_SEND,
    TRIGGER_SMS_SEND_MISSED,
    WeekBaseline,
    WeekBaselineVisit,
)
from app.services.accompaniment import resolve_accompaniment_by_visit
from app.services.kaipoke.csv_builder import COMPANION_MARK
from app.services.kaipoke.name_match import build_name_index, match_name, normalize_name_key
from app.services.kaipoke.plan_actual_compare import VISIT_BUSINESS_TYPES

logger = logging.getLogger(__name__)

JST = ZoneInfo("Asia/Tokyo")

#: 本番の窓口 (これ以外の窓口で受け付けた送信は、控えの合図に数えない)。
REAL_PROVIDER = "kddi"

#: 控えの仕組みを入れる前に週のお知らせを送った最後の週 (12/14 の週・12/9 に送った)。
#: この週までは、本番の窓口の送信の記録があれば「控えずに送った週」とみなし、送り直しや
#: 月曜の手当てでは控えない (CSV から埋める)。
LEGACY_LAST_WEEK = date(2026, 12, 14)

#: 送信のときに控えられなかったことを知らせるベルの種類。
NOTIFY_SNAPSHOT_FAILED = "week_baseline_failed"


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def is_legacy_week(week_start: date) -> bool:
    return week_start <= LEGACY_LAST_WEEK


async def baseline_exists(db: AsyncSession, week_start: date) -> bool:
    found = await db.scalar(
        select(WeekBaseline.id).where(WeekBaseline.week_start == week_start).limit(1)
    )
    return found is not None


# ---------------------------------------------------------------------------
# らく助の訪問から控える
# ---------------------------------------------------------------------------


async def snapshot_week(
    db: AsyncSession,
    week_start: date,
    *,
    trigger_kind: str,
    source_ref: str | None,
    now: datetime,
) -> WeekBaseline:
    """その週のらく助の訪問を控える (commit しない).

    控えがすでにあるかは呼ぶ側が確かめる (同時に作ると UNIQUE の違反で ``IntegrityError``)。
    控える訪問: 週の 7 日・取消でない・削除されていない・打刻だけの予定外でない。
    患者様の状態や SMS の有無では絞らない (全員)。
    """
    last = week_start + timedelta(days=6)
    visits = list(
        (
            await db.scalars(
                select(Visit)
                .where(
                    Visit.visit_date >= week_start,
                    Visit.visit_date <= last,
                    Visit.status != VISIT_STATUS_CANCELLED,
                    Visit.deleted_at.is_(None),
                    Visit.is_unplanned.is_(False),
                )
                .order_by(Visit.visit_date, Visit.start_time, Visit.id)
            )
        ).all()
    )
    companions = await resolve_accompaniment_by_visit(db, visits)
    staff_ids = {sid for v in visits for sid in (v.primary_staff_id, v.secondary_staff_id) if sid}
    names: dict[uuid.UUID, str] = {}
    if staff_ids:
        rows = await db.execute(select(Staff.id, Staff.name).where(Staff.id.in_(staff_ids)))
        names = {sid: name for sid, name in rows.all()}

    header = WeekBaseline(
        id=uuid.uuid4(),
        week_start=week_start,
        taken_at=now,
        trigger_kind=trigger_kind,
        source_ref=source_ref,
        visit_count=len(visits),
        created_at=now,
    )
    db.add(header)
    await db.flush()  # 行が外部キーで頭を指すので、頭を先に書く。
    for v in visits:
        entries = companions.get(v.id)
        comp = entries[0] if entries else None
        db.add(
            WeekBaselineVisit(
                baseline_id=header.id,
                visit_id=v.id,
                patient_id=v.patient_id,
                visit_date=v.visit_date,
                start_time=v.start_time,
                end_time=v.end_time,
                primary_staff_id=v.primary_staff_id,
                primary_staff_name=names.get(v.primary_staff_id) if v.primary_staff_id else None,
                secondary_staff_id=v.secondary_staff_id,
                secondary_staff_name=(
                    names.get(v.secondary_staff_id) if v.secondary_staff_id else None
                ),
                mentor_staff_id=v.mentor_staff_id,
                companion_staff_id=comp.staff_id if comp else None,
                companion_staff_name=comp.staff_name if comp else None,
                companion_kind=comp.kind if comp else None,
                course_id=v.course_id,
            )
        )
    await db.flush()
    return header


def counts_as_first_send(kind: str | None, provider_name: str | None, live: bool) -> bool:
    """控えの合図に数える送信か: 週のお知らせ・本番の窓口 (kddi)・全員に送る設定 (live).

    mock (模擬) の受付や、試しの状態 (test・一覧の番号だけ) の送信は数えない。
    変更のお知らせ (``change``) も数えない。
    """
    return kind == "week" and provider_name == REAL_PROVIDER and live


async def earlier_real_send_exists(
    db: AsyncSession, week_start: date, *, exclude_message_id: uuid.UUID | None = None
) -> bool:
    """その週の週のお知らせを、本番の窓口ですでに受け付けたことがあるか.

    mock の受付は数えない。送信の記録には試しの状態 (test) か本番 (live) かが残らないので、
    試しの状態で本番の窓口へ送った記録も数える (控えるかどうかの決め手には、控えの仕組みを
    入れる前の週 (:func:`is_legacy_week`) でだけ使う)。
    """
    stmt = select(SmsMessage.id).where(
        SmsMessage.kind == "week",
        SmsMessage.week_start == week_start,
        SmsMessage.provider == REAL_PROVIDER,
        SmsMessage.accepted_at.is_not(None),
    )
    if exclude_message_id is not None:
        stmt = stmt.where(SmsMessage.id != exclude_message_id)
    return await db.scalar(stmt.limit(1)) is not None


async def _exists_after_conflict(db: AsyncSession, week_start: date) -> bool:
    """UNIQUE などの違反の後 (savepoint は戻した後) に、その週の控えがあるかを確かめ直す.

    別の回が先に作ったのなら真。確かめられないときは偽 (失敗として扱う)。
    """
    try:
        async with db.begin_nested():
            return await baseline_exists(db, week_start)
    except Exception:  # noqa: BLE001 — 確かめ直せないときは失敗として扱う
        logger.exception("week baseline re-check failed (week_start=%s)", week_start)
        return False


async def _bell_snapshot_failed(db: AsyncSession, week_start: date, now: datetime) -> None:
    """控えられなかったことを管理者へ知らせる (週に 1 回だけ・commit しない・失敗しても続ける)."""
    from app.services.sms.notices import add_bell  # notices がこの module を読むため、ここで読む

    title = f"{week_start.month}/{week_start.day} の週の元の予定を控えられませんでした"
    try:
        async with db.begin_nested():
            sent = await db.scalar(
                select(Notification.id)
                .where(Notification.type == NOTIFY_SNAPSHOT_FAILED, Notification.title == title)
                .limit(1)
            )
            if sent is not None:
                return
            await add_bell(
                db,
                type_=NOTIFY_SNAPSHOT_FAILED,
                title=title,
                body=(
                    "お知らせは送れています。次にお知らせを送るとき、または月曜の手当てで、"
                    "らく助がもう一度控えます。"
                ),
                now=now,
            )
            await db.flush()
    except Exception:  # noqa: BLE001 — ベルの失敗で SMS の送信を止めない
        logger.exception("week baseline failure bell failed (week_start=%s)", week_start)


async def snapshot_on_week_send(
    db: AsyncSession,
    *,
    kind: str | None,
    week_start: date | None,
    message_id: uuid.UUID | None,
    batch_id: uuid.UUID | None,
    provider_name: str | None,
    live: bool,
    now: datetime,
) -> WeekBaseline | None:
    """週のお知らせが受け付けられたときに呼ぶ (commit しない).

    本番の送信のたびに、その週の控えが無ければ控える (前の回の失敗や、試しの状態の送信が
    あっても、次の本番の送信で控える)。その週の最初の本番の窓口の送信なら ``sms_first_send``、
    前にも本番の窓口で受け付けていれば ``sms_send_missed`` (遅れて控えた)。
    控えの仕組みを入れる前の週 (:func:`is_legacy_week`) だけは、前に本番の窓口で送って
    いれば控えない。
    失敗しても例外を外へ出さない (SMS の送信を止めない・savepoint だけを戻す)。失敗は log に
    残し、管理者へベルを出す (週に 1 回だけ)。
    """
    if week_start is None or not counts_as_first_send(kind, provider_name, live):
        return None
    if week_start.weekday() != 0:
        logger.warning("week baseline: week_start %s is not a Monday; skipped", week_start)
        return None
    try:
        # 確かめる問い合わせも savepoint の中で行う (PostgreSQL では失敗した文が
        # transaction 全体を止めるため、外で失敗すると送信の記録まで書けなくなる)。
        async with db.begin_nested():
            if await baseline_exists(db, week_start):
                return None
            earlier = await earlier_real_send_exists(db, week_start, exclude_message_id=message_id)
            if earlier and is_legacy_week(week_start):
                return None
            return await snapshot_week(
                db,
                week_start,
                trigger_kind=TRIGGER_SMS_SEND_MISSED if earlier else TRIGGER_SMS_FIRST_SEND,
                source_ref=str(batch_id) if batch_id else None,
                now=now,
            )
    except IntegrityError:
        # 同じ週の控えを別の回が先に作った (UNIQUE) なら失敗ではない。控えが無ければ失敗。
        if await _exists_after_conflict(db, week_start):
            return None
        logger.exception("week baseline snapshot failed (week_start=%s)", week_start)
        await _bell_snapshot_failed(db, week_start, now)
        return None
    except Exception:  # noqa: BLE001 — 控えの失敗で SMS の送信を止めない
        logger.exception("week baseline snapshot failed (week_start=%s)", week_start)
        await _bell_snapshot_failed(db, week_start, now)
        return None


class FallbackWeekError(ValueError):
    """月曜の手当てに指定した週が使えない (月曜でない・いまの週より先・仕組みを入れる前の週)."""


async def run_monday_fallback(
    db: AsyncSession, now: datetime, *, week_start: date | None = None
) -> dict[str, Any]:
    """月曜 (日本時間) の手当て: その週の控えが無ければ控える (commit しない).

    ``week_start`` を省くと、日本時間の月曜 (何時でも) にだけ、その週を控える。月曜でなければ
    何もしない (前の週を後から控えて、基準の意味が変わるのを防ぐ)。cron を逃した週は
    ``week_start`` (月曜・:data:`LEGACY_LAST_WEEK` より後・いまの週まで) を指定して流す。
    控えの時刻は流した時刻 (``now``)。古い週を、いまの (実績に近い) 予定で控えないため、
    控えの仕組みを入れる前の週は指定できない。

    控えの種類は、その週を本番の窓口で送った記録が無ければ ``no_sms_monday``、あれば
    ``sms_send_missed`` (送ったのに控えが無い)。ただし控えの仕組みを入れる前の週
    (:func:`is_legacy_week`) で送った記録があれば控えない (``sent_without_baseline``・
    CSV から埋める)。同時に流しても 2 つは作らない (UNIQUE の違反は、確かめ直して控えが
    あれば ``exists``・無ければ ``{"error": "integrity_error"}``)。
    """
    current = monday_of(now.astimezone(JST).date())
    if week_start is None:
        if now.astimezone(JST).weekday() != 0:
            return {"skipped": "not_monday", "week_start": current.isoformat()}
        week_start = current
    elif week_start.weekday() != 0:
        raise FallbackWeekError("week_start は月曜の日付にしてください")
    elif week_start > current:
        raise FallbackWeekError("week_start は、いまの週か前の週にしてください")
    elif is_legacy_week(week_start):
        first = LEGACY_LAST_WEEK + timedelta(days=7)
        raise FallbackWeekError(
            f"week_start は {first.isoformat()} 以降の週にしてください"
            " (それより前の週は CSV から埋めます)"
        )
    ws = week_start.isoformat()
    if await baseline_exists(db, week_start):
        return {"skipped": "exists", "week_start": ws}
    sent = await earlier_real_send_exists(db, week_start)
    if sent and is_legacy_week(week_start):
        logger.warning("week baseline: %s was sent before baselines existed; skipped", week_start)
        return {"skipped": "sent_without_baseline", "week_start": ws}
    kind = TRIGGER_SMS_SEND_MISSED if sent else TRIGGER_NO_SMS_MONDAY
    try:
        async with db.begin_nested():
            header = await snapshot_week(
                db, week_start, trigger_kind=kind, source_ref=None, now=now
            )
    except IntegrityError:
        if await _exists_after_conflict(db, week_start):
            return {"skipped": "exists", "week_start": ws}
        logger.exception("week baseline monday fallback failed (week_start=%s)", week_start)
        return {"error": "integrity_error", "week_start": ws}
    if sent:
        logger.warning("week baseline: %s was sent but had no baseline; snapshotted now", ws)
    return {
        "created": True,
        "week_start": ws,
        "trigger_kind": kind,
        "visits": header.visit_count,
    }


# ---------------------------------------------------------------------------
# カイポケの予定の CSV から埋める (過去の週・一回限り)
# ---------------------------------------------------------------------------

_NO_STAFF = "-"


@dataclass
class CsvPlanRow:
    """CSV の訪問 1 行 (名前は CSV のまま)."""

    visit_date: date
    start_time: time
    end_time: time | None
    patient: str
    primary: str | None
    secondary: str | None
    companion: str | None


@dataclass
class CsvParseResult:
    rows: list[CsvPlanRow] = field(default_factory=list)
    #: 訪問でない行 (イベントなど)・週の外の日・時刻が読めない行の数。
    skipped: Counter[str] = field(default_factory=Counter)


def _hhmm(value: str) -> time | None:
    parts = (value or "").strip().split(":")
    if len(parts) not in (2, 3) or not all(p.strip().isdigit() for p in parts):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if 0 <= hour < 24 and 0 <= minute < 60:
        return time(hour, minute)
    return None


def _staff_cell(value: str | None) -> str | None:
    text = " ".join((value or "").replace("　", " ").split())
    return None if text in ("", _NO_STAFF) else text


def _csv_date(day_text: str, week_start: date, month: str | None) -> date | None:
    """日付の欄 (「日」だけ) → その週の日付. 週の外・読めない日は None.

    ``month`` (YYYY-MM) は月まるごとの CSV の月: その月の日として読み、週の外なら捨てる
    (11/30 の週に 12 月の CSV の 30 日を当てない)。``None`` は週の CSV (その週の行だけを
    月ごとに絞って結合したもの): 週の 7 日のうち同じ日に当てる (週は 7 日なので一意)。
    """
    if not day_text.isdigit():
        return None
    day = int(day_text)
    last = week_start + timedelta(days=6)
    if month is None:
        for i in range(7):
            d = week_start + timedelta(days=i)
            if d.day == day:
                return d
        return None
    year, mon = (int(x) for x in month.split("-"))
    try:
        d = date(year, mon, day)
    except ValueError:
        return None
    return d if week_start <= d <= last else None


def parse_plan_csv(csv_text: str, week_start: date, month: str | None = None) -> CsvParseResult:
    """カイポケの予定の CSV → その週の訪問の行 (医療保険・介護保険の行だけ).

    日付の欄は「日」だけ。月まるごとの CSV は ``month`` (YYYY-MM) を渡し、その月の日として
    読む。週の CSV は ``month`` を省く (:func:`_csv_date`)。
    職員名２・３ は、同行の欄に印 (○) があれば同行、無ければ 2 人目。
    """
    from app.services.kaipoke.sources import parse_csv_rows

    out = CsvParseResult()
    for row in parse_csv_rows(csv_text):
        if (row.get("業務種別") or "").strip() not in VISIT_BUSINESS_TYPES:
            out.skipped["not_visit"] += 1
            continue
        visit_date = _csv_date((row.get("日付") or "").strip(), week_start, month)
        if visit_date is None:
            out.skipped["out_of_week"] += 1
            continue
        start = _hhmm(row.get("開始時間") or "")
        if start is None:
            out.skipped["bad_time"] += 1
            continue
        secondary: str | None = None
        companion: str | None = None
        for name_col, mark_col in (("職員名２", "同行２"), ("職員名３", "同行３")):
            name = _staff_cell(row.get(name_col))
            if name is None:
                continue
            if (row.get(mark_col) or "").strip() == COMPANION_MARK:
                companion = companion or name
            else:
                secondary = secondary or name
        out.rows.append(
            CsvPlanRow(
                visit_date=visit_date,
                start_time=start,
                end_time=_hhmm(row.get("終了時間") or ""),
                patient=" ".join((row.get("利用者") or "").replace("　", " ").split()),
                primary=_staff_cell(row.get("職員名１")),
                secondary=secondary,
                companion=companion,
            )
        )
    return out


def _match_patient(name: str, all_index: dict, active_index: dict) -> str | None:
    """名前 (空白は見ない) で患者様を 1 人に決める. 同じ名前が複数なら稼働中の方だけで決める."""
    hit = match_name(name, all_index)
    if hit is None and len(all_index.get(normalize_name_key(name), [])) > 1:
        hit = match_name(name, active_index)
    return hit


@dataclass
class BackfillResult:
    week_start: date
    rows: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    patients_matched: int = 0
    patients_unmatched: int = 0
    staff_matched: int = 0
    staff_unmatched: int = 0
    already_exists: bool = False
    written: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "week_start": self.week_start.isoformat(),
            "rows": self.rows,
            "skipped": dict(self.skipped),
            "patients_matched": self.patients_matched,
            "patients_unmatched": self.patients_unmatched,
            "staff_matched": self.staff_matched,
            "staff_unmatched": self.staff_unmatched,
            "already_exists": self.already_exists,
            "written": self.written,
        }


async def backfill_from_csv(
    db: AsyncSession,
    *,
    week_start: date,
    csv_text: str,
    source_ref: str | None,
    taken_at: datetime,
    apply: bool,
    month: str | None = None,
) -> BackfillResult:
    """CSV からその週の控えを作る (commit しない). ``apply`` が偽なら数えるだけ.

    患者様・職員は名前 (空白・全角半角・異体字はそろえる) で id に当てる。当たらない
    (無い・同じ名前が複数) ときは、名前を残して id は空にする。
    控えがすでにある週には書かない。``month`` は月まるごとの CSV の月 (:func:`parse_plan_csv`)。
    """
    result = BackfillResult(week_start=week_start)
    result.already_exists = await baseline_exists(db, week_start)
    parsed = parse_plan_csv(csv_text, week_start, month)
    result.rows = len(parsed.rows)
    result.skipped = dict(parsed.skipped)

    patients = (
        await db.execute(
            select(Patient.id, Patient.name, Patient.status).where(Patient.deleted_at.is_(None))
        )
    ).all()
    all_index = build_name_index({str(pid): name for pid, name, _ in patients})
    active_index = build_name_index(
        {str(pid): name for pid, name, st in patients if st == "active"}
    )
    staff = (await db.execute(select(Staff.id, Staff.name).where(Staff.deleted_at.is_(None)))).all()
    staff_index = build_name_index({str(sid): name for sid, name in staff})

    def staff_id(name: str | None) -> uuid.UUID | None:
        if name is None:
            return None
        hit = match_name(name, staff_index)
        if hit is None:
            result.staff_unmatched += 1
            return None
        result.staff_matched += 1
        return uuid.UUID(hit)

    drafts: list[WeekBaselineVisit] = []
    for r in parsed.rows:
        pid = _match_patient(r.patient, all_index, active_index)
        if pid is None:
            result.patients_unmatched += 1
        else:
            result.patients_matched += 1
        drafts.append(
            WeekBaselineVisit(
                visit_id=None,
                patient_id=uuid.UUID(pid) if pid else None,
                patient_name=None if pid else (r.patient or None),
                visit_date=r.visit_date,
                start_time=r.start_time,
                end_time=r.end_time,
                primary_staff_id=staff_id(r.primary),
                primary_staff_name=r.primary,
                secondary_staff_id=staff_id(r.secondary),
                secondary_staff_name=r.secondary,
                companion_staff_id=staff_id(r.companion),
                companion_staff_name=r.companion,
                companion_kind=None,
            )
        )

    if not apply or result.already_exists:
        return result
    header = WeekBaseline(
        id=uuid.uuid4(),
        week_start=week_start,
        taken_at=taken_at,
        trigger_kind=TRIGGER_CSV_BACKFILL,
        source_ref=source_ref,
        visit_count=len(drafts),
        created_at=taken_at,
    )
    db.add(header)
    await db.flush()
    for d in drafts:
        d.baseline_id = header.id
    db.add_all(drafts)
    await db.flush()
    result.written = True
    return result
