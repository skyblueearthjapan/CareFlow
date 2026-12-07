"""取り込み前スナップショットと復元 — PO 決定 2026-08-09.

「間違えて取り込んでも、取り込む前に戻せる」を成立させる:

  * ``snapshot_week``  — 実適用 (dry_run=false) の直前に対象週の盤面
    (visits + スタッフ割当 + 同行リンク(訪問単位) + コース) を JSONB へ保存。
    取り込みと同一トランザクション = 取り込みが失敗すれば残らない。
    週ごとに直近 ``KEEP_PER_WEEK`` 世代のみ保持。
  * ``restore_snapshot`` — 週を白紙化 (soft delete) してスナップショットを
    書き戻す。置換取り込みと同じ単一トランザクション方式。

安全装置:
  * 打刻ガード — 対象週の有効訪問に打刻が 1 件でもあれば復元不可
    (実績記録の紐付け先を消さない。``SnapshotRestoreBlockedError``)。
  * コースは id を保って復元する (soft delete の解除 or 同 id で再作成)。
    スナップショットに無い週内コース (取り込みが作ったもの) は soft delete。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models.accompaniment import ACCOMPANIMENT_KIND_TRAINEE, Accompaniment
from app.models.course import Course
from app.models.inbound_snapshot import InboundSnapshot
from app.models.patient import Patient
from app.models.visit import Visit
from app.models.visit_checkin import VisitCheckin
from app.models.visit_staff_assignment import VisitStaffAssignment

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

# 週ごとに保持する世代数 (それ以前は保存時に自動削除)。
KEEP_PER_WEEK = 5

# 戻した訪問の ``note`` に足す行の日付は JST (サーバは UTC)。
_JST = ZoneInfo("Asia/Tokyo")

# 復元で書き戻す Visit のカラム (id / created / deleted 系は除く)。
_VISIT_FIELDS: tuple[str, ...] = (
    "patient_id",
    "primary_staff_id",
    "secondary_staff_id",
    "mentor_staff_id",
    "visit_date",
    "start_time",
    "end_time",
    "type",
    "status",
    "source",
    "note",
    "kaipoke_id",
    "course_id",
    "required_staff_count",
    "visit_group_id",
    "manual_staff_override",
    # 週のコピー (copy-week-design-2026-09-30.md) で保存する盤面にも同じ復元を使うため、
    # 訪問単位のサービス内容上書きと予定外の印も戻す (旧スナップショットは無い = 既定値)。
    "kaipoke_service_override",
    "is_unplanned",
)

_COURSE_FIELDS: tuple[str, ...] = (
    "id",
    "iso_year",
    "iso_week",
    "weekday",
    "code",
    "course_status",
    "assigned_staff_id",
    "template_id",
    "office_id",
    "note",
)


class SnapshotRestoreBlockedError(RuntimeError):
    """打刻ガード: 打刻の付いた週は復元できない。"""


def _dump(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (date, time, datetime)):
        return value.isoformat()
    return value


def _load_uuid(value: Any) -> uuid.UUID | None:
    return uuid.UUID(value) if isinstance(value, str) and value else None


async def _week_visits(db: AsyncSession, week_start: date) -> list[Visit]:
    week_end = week_start + timedelta(days=6)
    return list(
        (
            await db.scalars(
                select(Visit).where(
                    Visit.visit_date >= week_start,
                    Visit.visit_date <= week_end,
                    Visit.deleted_at.is_(None),
                )
            )
        ).all()
    )


async def _week_courses(db: AsyncSession, week_start: date) -> list[Course]:
    iso = week_start.isocalendar()
    return list(
        (
            await db.scalars(
                select(Course).where(
                    Course.iso_year == iso.year,
                    Course.iso_week == iso.week,
                    Course.deleted_at.is_(None),
                )
            )
        ).all()
    )


async def snapshot_week(
    db: AsyncSession,
    week_start: date,
    *,
    kind: str,
    user_id: uuid.UUID | None,
) -> InboundSnapshot:
    """対象週の盤面を丸ごと保存し、古い世代 (KEEP_PER_WEEK 超) を剪定する。"""
    visits = await _week_visits(db, week_start)
    visit_ids = [v.id for v in visits]

    assignment_rows: list[VisitStaffAssignment] = []
    accompaniment_rows: list[Accompaniment] = []
    if visit_ids:
        assignment_rows = list(
            (
                await db.scalars(
                    select(VisitStaffAssignment).where(VisitStaffAssignment.visit_id.in_(visit_ids))
                )
            ).all()
        )
        accompaniment_rows = list(
            (
                await db.scalars(
                    select(Accompaniment).where(
                        Accompaniment.target_type == "visit",
                        Accompaniment.visit_id.in_(visit_ids),
                    )
                )
            ).all()
        )

    # visit_id → payload 内 index (復元時は新 UUID になるため位置で参照する)。
    index_of = {v.id: i for i, v in enumerate(visits)}
    payload = {
        # "id" は「空にする」の元に戻す (消した訪問だけ戻す) が使う。復元は新 UUID で作る。
        "visits": [
            {"id": str(v.id), **{f: _dump(getattr(v, f)) for f in _VISIT_FIELDS}} for v in visits
        ],
        "assignments": [
            {"visit_index": index_of[a.visit_id], "staff_id": _dump(a.staff_id)}
            for a in assignment_rows
            if a.visit_id in index_of
        ],
        # mig 0072 で列名が trainee_staff_id → accompanying_staff_id へ変わった。
        # **旧キーも書き続ける**理由は「本番に残る **mig 0072 以前に取った**
        # スナップショットを、新コードの復元側が読めるようにする」ことと対で、
        # ペイロードの形を新旧どちらの読み手でも壊さないため。
        #
        # 注意: これは「アプリだけ旧デプロイへ戻す」ケースの保険にはならない。
        # 旧コードは旧テーブル (trainee_accompaniments) を読むので、mig を戻さない
        # 限り復元以前に動かない。migration 込みでロールバックする前提。
        # 復元側は新キー優先 → 旧キーの順で読む。
        "accompaniments": [
            {
                "visit_index": index_of[a.visit_id],
                "accompanying_staff_id": _dump(a.accompanying_staff_id),
                "trainee_staff_id": _dump(a.accompanying_staff_id),
                "kind": a.kind,
                "source": a.source,
            }
            for a in accompaniment_rows
            if a.visit_id is not None and a.visit_id in index_of
        ],
        "courses": [
            {f: _dump(getattr(c, f)) for f in _COURSE_FIELDS}
            for c in await _week_courses(db, week_start)
        ],
    }

    snap = InboundSnapshot(
        week_start=week_start,
        kind=kind,
        payload=payload,
        visits_count=len(visits),
        created_by_user_id=user_id,
    )
    db.add(snap)
    await db.flush()

    # 剪定: 直近 KEEP_PER_WEEK 世代のみ残す。
    olds = (
        await db.scalars(
            select(InboundSnapshot)
            .where(InboundSnapshot.week_start == week_start)
            .order_by(InboundSnapshot.created_at.desc(), InboundSnapshot.id.desc())
            .offset(KEEP_PER_WEEK)
        )
    ).all()
    for row in olds:
        await db.delete(row)
    return snap


def _visit_from_payload(vdata: dict) -> Visit:
    """保存した 1 訪問から Visit を作る (新 UUID・未追加)."""
    return Visit(
        patient_id=_load_uuid(vdata.get("patient_id")),
        primary_staff_id=_load_uuid(vdata.get("primary_staff_id")),
        secondary_staff_id=_load_uuid(vdata.get("secondary_staff_id")),
        mentor_staff_id=_load_uuid(vdata.get("mentor_staff_id")),
        visit_date=date.fromisoformat(vdata["visit_date"]),
        start_time=time.fromisoformat(vdata["start_time"]),
        end_time=time.fromisoformat(vdata["end_time"]),
        type=vdata.get("type") or "regular",
        status=vdata.get("status") or "planned",
        source=vdata.get("source") or "manual",
        note=vdata.get("note"),
        kaipoke_id=vdata.get("kaipoke_id"),
        course_id=_load_uuid(vdata.get("course_id")),
        required_staff_count=int(vdata.get("required_staff_count") or 1),
        visit_group_id=_load_uuid(vdata.get("visit_group_id")),
        manual_staff_override=bool(vdata.get("manual_staff_override")),
        kaipoke_service_override=vdata.get("kaipoke_service_override"),
        is_unplanned=bool(vdata.get("is_unplanned")),
    )


def _restore_links(db: AsyncSession, payload: dict, new_by_index: dict[int, Visit]) -> None:
    """スタッフ割当・同行リンクを書き戻す (index → 新 visit に含まれるものだけ)."""
    for adata in payload.get("assignments") or []:
        idx = adata.get("visit_index")
        sid = _load_uuid(adata.get("staff_id"))
        if isinstance(idx, int) and idx in new_by_index and sid is not None:
            db.add(VisitStaffAssignment(visit_id=new_by_index[idx].id, staff_id=sid))
    for tdata in payload.get("accompaniments") or []:
        idx = tdata.get("visit_index")
        # 新キー優先 → 旧キー (mig 0072 以前に取ったスナップショットの復元)。
        tid = _load_uuid(tdata.get("accompanying_staff_id")) or _load_uuid(
            tdata.get("trainee_staff_id")
        )
        if isinstance(idx, int) and idx in new_by_index and tid is not None:
            db.add(
                Accompaniment(
                    accompanying_staff_id=tid,
                    target_type="visit",
                    visit_id=new_by_index[idx].id,
                    source=tdata.get("source") or "manual",
                    kind=tdata.get("kind") or ACCOMPANIMENT_KIND_TRAINEE,
                    created_by=None,
                )
            )


@dataclass
class RestoreResult:
    wiped: int = 0
    restored: int = 0
    courses_restored: int = 0
    courses_removed: int = 0


async def restore_snapshot(
    db: AsyncSession, snap: InboundSnapshot, *, now: datetime
) -> RestoreResult:
    """週を白紙化してスナップショットの盤面を書き戻す (単一トランザクション)。"""
    week_start = snap.week_start
    current = await _week_visits(db, week_start)

    # 打刻ガード: 有効訪問に打刻が 1 件でもあれば復元不可。
    if current:
        checkin = await db.scalar(
            select(VisitCheckin.id)
            .where(VisitCheckin.visit_id.in_([v.id for v in current]))
            .limit(1)
        )
        if checkin is not None:
            raise SnapshotRestoreBlockedError(
                "この週には打刻（訪問実績）が記録されています。実績の紐付け先を守るため、"
                "保存した時点への復元はできません"
            )

    result = RestoreResult(wiped=len(current))
    # 戻した印 (スケジュール画面の「コピー前に戻す」を同じ保存で二度出さないため)。
    # 保存そのものは残す (連携画面の一覧から同じ時点へもう一度戻すこともできる)。
    snap.payload = {**(snap.payload or {}), "restored_at": now.isoformat()}

    # 1) 白紙化 (soft delete)。
    for v in current:
        v.deleted_at = now

    # 2) コース復元: id を保って戻す (visits の course_id 参照を生かすため)。
    snap_courses: list[dict] = list(snap.payload.get("courses") or [])
    snap_course_ids = {c.get("id") for c in snap_courses}
    iso = week_start.isocalendar()
    week_courses_all = list(
        (
            await db.scalars(
                select(Course).where(Course.iso_year == iso.year, Course.iso_week == iso.week)
            )
        ).all()
    )
    by_id = {str(c.id): c for c in week_courses_all}
    for cdata in snap_courses:
        existing = by_id.get(str(cdata.get("id")))
        if existing is not None:
            existing.assigned_staff_id = _load_uuid(cdata.get("assigned_staff_id"))
            existing.course_status = cdata.get("course_status") or existing.course_status
            existing.note = cdata.get("note")
            existing.deleted_at = None
        else:
            db.add(
                Course(
                    id=_load_uuid(cdata.get("id")) or uuid.uuid4(),
                    iso_year=int(cdata["iso_year"]),
                    iso_week=int(cdata["iso_week"]),
                    weekday=int(cdata["weekday"]),
                    code=str(cdata.get("code") or ""),
                    course_status=str(cdata.get("course_status") or "planned"),
                    assigned_staff_id=_load_uuid(cdata.get("assigned_staff_id")),
                    template_id=_load_uuid(cdata.get("template_id")),
                    office_id=_load_uuid(cdata.get("office_id")),
                    note=cdata.get("note"),
                )
            )
        result.courses_restored += 1
    # スナップショットに無い週内コース = 取り込みが後から作ったもの → 畳む。
    for c in week_courses_all:
        if str(c.id) not in snap_course_ids and c.deleted_at is None:
            c.deleted_at = now
            result.courses_removed += 1
    await db.flush()

    # 3) 訪問の書き戻し (新 UUID で INSERT)。
    # 戻した行を note の最後に足す。保存した note の最後が取り込みの刻印 (``カイポケ取込 …``)
    # のままだと、実績とのずれの合わせ直しが「取り込みが書いた訪問」と取り違えるため。
    today = now.astimezone(_JST).date()
    label = "コピー前に戻す" if snap.kind == "copy_week" else "取り込み前に戻す"
    stamp = f"{label} {today.month}/{today.day}"
    new_visits: list[Visit] = []
    for vdata in snap.payload.get("visits") or []:
        v = _visit_from_payload(vdata)
        lines = [line for line in (v.note or "").splitlines() if line.strip()]
        if not lines:
            v.note = stamp
        elif lines[-1] != stamp:  # 同じ日に戻し直しても同じ行を重ねない。
            v.note = f"{v.note}\n{stamp}"
        db.add(v)
        new_visits.append(v)
    await db.flush()
    result.restored = len(new_visits)

    # 4) スタッフ割当・同行リンクの書き戻し (index → 新 visit)。
    _restore_links(db, snap.payload, dict(enumerate(new_visits)))
    await db.flush()
    return result


class ClearUndoBlockedError(RuntimeError):
    """「空にする」を元に戻せない (もう戻した / 空にした後に予定が入った)."""


async def restore_cleared_visits(db: AsyncSession, snap: InboundSnapshot, *, now: datetime) -> int:
    """「この週を空にする」で消した訪問だけを書き戻す (残した訪問には触れない).

    ``restore_snapshot`` は週を白紙化して全部作り直すため、残した打刻付きの訪問を
    二重にしてしまう。こちらは ``payload['cleared_visit_ids']`` の訪問だけを新 UUID で
    作り直し、担当を外したコースの担当 (``payload['cleared_courses']``) を戻す。
    空にした後に予定が入っている (残した訪問以外が 1 件でもある) 週は戻さない。
    期間で空にした (``payload['date_from']``・``date_to`` がある) ときは、範囲の中の日の
    訪問だけでこれを判定する (範囲の外の追加・編集では止めない)。
    """
    payload = snap.payload or {}
    if payload.get("restored_at"):
        raise ClearUndoBlockedError("この『空にする』はすでに元に戻しています")
    kept_ids = set(payload.get("kept_visit_ids") or [])
    cleared_ids = set(payload.get("cleared_visit_ids") or [])
    current = await _week_visits(db, snap.week_start)
    office_id = _load_uuid(payload.get("office_id"))
    if office_id is not None:
        # 事業所限定で空にした場合は、その事業所の訪問だけを「変わったか」の判定に使う。
        in_office = set(
            (
                await db.scalars(select(Patient.id).where(Patient.primary_office_id == office_id))
            ).all()
        )
        current = [v for v in current if v.patient_id in in_office]
    if payload.get("date_from") and payload.get("date_to"):
        # 期間で空にした場合は、範囲の中の日だけを判定に使う (範囲の外の追加・編集では
        # 止めない)。範囲の外から中へ動いた訪問は、残した訪問ではないので止める。
        lo = date.fromisoformat(payload["date_from"])
        hi = date.fromisoformat(payload["date_to"])
        current = [v for v in current if lo <= v.visit_date <= hi]
    if any(str(v.id) not in kept_ids for v in current):
        raise ClearUndoBlockedError(
            "空にした後に予定が入っているため、元に戻せません（先に『この週を空にする』を押してください）"
        )
    new_by_index: dict[int, Visit] = {}
    for i, vdata in enumerate(payload.get("visits") or []):
        if vdata.get("id") in cleared_ids:
            v = _visit_from_payload(vdata)
            db.add(v)
            new_by_index[i] = v
    await db.flush()
    _restore_links(db, payload, new_by_index)
    for cdata in payload.get("cleared_courses") or []:
        course = await db.get(Course, _load_uuid(cdata.get("id")))
        if course is not None and course.deleted_at is None and course.assigned_staff_id is None:
            course.assigned_staff_id = _load_uuid(cdata.get("assigned_staff_id"))
            course.course_status = cdata.get("course_status") or course.course_status
            at = cdata.get("staff_assigned_at")
            course.staff_assigned_at = datetime.fromisoformat(at) if at else None
    snap.payload = {**payload, "restored_at": now.isoformat()}
    await db.flush()
    return len(new_by_index)
