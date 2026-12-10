"""カイポケの予定の CSV の控えから、過去の週の「元の予定の控え」を埋める (一回限り).

正典: ``docs/plans/staff-cancel-rate-design-2026-12-10.md`` §2 (過去の週)。

12/14 の週は、週のお知らせ (12/9 11:51 JST) の 2 分前に事業所がカイポケから取り込んでおり、
そのときの予定の CSV (``kaipoke_csv_snapshots``・12/9 11:49 JST) が残っている。それを
その週の元の予定にする (``trigger_kind = csv_backfill``)。

* 患者様・職員は名前 (空白・全角半角・異体字はそろえる) で id に当てる。当たらない
  (無い・同じ名前が複数) ときは名前を残し、id は空にする。
* 医療保険・介護保険の行だけを入れる (イベントの行は入れない)。週の外の日の行は入れない。
* その週の控えがすでにあれば書かない (何回流しても同じ)。
* 出すのは件数だけ (患者様のお名前は出さない)。

## 使い方 (既定は dry-run・書き込みなし)

    python scripts/backfill_week_baseline_from_csv.py --week-start 2026-12-14 \
        --before 2026-12-09T11:51:00+09:00
    python scripts/backfill_week_baseline_from_csv.py --week-start 2026-12-14 --snapshot-id <uuid>
    python scripts/backfill_week_baseline_from_csv.py --week-start 2026-12-14 --snapshot-id <uuid> --apply

``--snapshot-id`` か ``--before`` のどちらかが要る。``--before`` は、その時刻より前に取った
予定の CSV の控えのうち、その週を含むもの (週の控え・月の控え) で最も新しいものを選ぶ。
``--snapshot-id`` で選んだ控えは、その週の週の控えか、その週の日を含む月の控えでなければ
止める。控えの時刻 (``taken_at``) は、選んだ CSV を取った時刻 (``fetched_at``) にする。

CSV の日付の欄は「日」だけ。月の控えはその月の日として読み、週の外の日の行は捨てる。
月をまたぐ週を月の控え 1 つから埋めると、もう片方の月の日は入らない (``partial_week``)。
"""

# ruff: noqa: I001
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND_ROOT))

from sqlalchemy import or_, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot  # noqa: E402
from app.services.week_baseline import backfill_from_csv  # noqa: E402


def _week_months(week_start: date) -> list[str]:
    return sorted({(week_start + timedelta(days=i)).strftime("%Y-%m") for i in range(7)})


async def pick_snapshot(
    db: AsyncSession,
    *,
    week_start: date,
    snapshot_id: UUID | None,
    before: datetime | None,
) -> KaipokeCsvSnapshot | None:
    """使う予定の CSV の控えを 1 つ選ぶ (id の指定が先)."""
    if snapshot_id is not None:
        return await db.get(KaipokeCsvSnapshot, snapshot_id)
    months = _week_months(week_start)
    stmt = select(KaipokeCsvSnapshot).where(
        KaipokeCsvSnapshot.division == "plan",
        or_(
            KaipokeCsvSnapshot.week_start == week_start,
            (KaipokeCsvSnapshot.week_start.is_(None)) & (KaipokeCsvSnapshot.month.in_(months)),
        ),
    )
    if before is not None:
        stmt = stmt.where(KaipokeCsvSnapshot.fetched_at < before)
    return await db.scalar(stmt.order_by(KaipokeCsvSnapshot.fetched_at.desc()).limit(1))


async def run(
    db: AsyncSession,
    *,
    week_start: date,
    snapshot_id: UUID | None,
    before: datetime | None,
    apply: bool,
) -> dict:
    snap = await pick_snapshot(db, week_start=week_start, snapshot_id=snapshot_id, before=before)
    if snap is None:
        return {"error": "snapshot_not_found"}
    if snap.division != "plan":
        return {"error": "snapshot_not_plan"}
    # 週の控えはその週のものだけ。月の控えはその週の日を含む月のものだけ。
    if snap.week_start is not None and snap.week_start != week_start:
        return {"error": "snapshot_week_mismatch"}
    if snap.week_start is None and snap.month not in _week_months(week_start):
        return {"error": "snapshot_month_mismatch"}
    month = None if snap.week_start is not None else snap.month
    result = await backfill_from_csv(
        db,
        week_start=week_start,
        csv_text=snap.csv_text,
        source_ref=str(snap.id),
        taken_at=snap.fetched_at,
        apply=apply,
        month=month,
    )
    out = result.as_dict()
    out["partial_week"] = month is not None and len(_week_months(week_start)) > 1
    out["snapshot"] = {
        "id": str(snap.id),
        "month": snap.month,
        "week_start": snap.week_start.isoformat() if snap.week_start else None,
        "fetched_at": snap.fetched_at.isoformat(),
        "row_count": snap.row_count,
        "source_op": snap.source_op,
    }
    return out


async def _main(args: argparse.Namespace) -> int:
    from app.db.session import dispose_engine, get_session_factory

    factory = get_session_factory()
    try:
        async with factory() as db:
            out = await run(
                db,
                week_start=args.week_start,
                snapshot_id=args.snapshot_id,
                before=args.before,
                apply=args.apply,
            )
            if "error" in out:
                print(f"[error] {out['error']}")
                return 2
            snap = out["snapshot"]
            print("=== 予定の CSV の控え ===")
            print(
                f"id={snap['id']} month={snap['month']} week_start={snap['week_start']} "
                f"fetched_at={snap['fetched_at']} row_count={snap['row_count']} "
                f"source_op={snap['source_op']}"
            )
            print(f"=== 週 {out['week_start']} の元の予定 ===")
            print(f"訪問の行: {out['rows']}  入れなかった行: {out['skipped']}")
            print(
                f"患者様: 当たった {out['patients_matched']}・当たらない {out['patients_unmatched']}"
            )
            print(f"職員: 当たった {out['staff_matched']}・当たらない {out['staff_unmatched']}")
            if out["partial_week"]:
                print(
                    "[注意] 月をまたぐ週を月の控え 1 つから読んだので、もう片方の月の日は入りません。"
                )
            if out["already_exists"]:
                print("この週の控えはすでにあります。書き込みはしていません。")
                return 0
            if not args.apply:
                print("[dry-run] 書き込みはしていません。書くときは --apply を付けてください。")
                return 0
            await db.commit()
            print(f"[apply] 控えを {out['rows']} 行で作りました。")
    finally:
        await dispose_engine()
    return 0


def _week_start(value: str) -> date:
    d = date.fromisoformat(value)
    if d.weekday() != 0:
        raise argparse.ArgumentTypeError("週の始まり (月曜日) の日付を指定してください")
    return d


def _aware(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise argparse.ArgumentTypeError("時刻はタイムゾーン付きで (例 2026-12-09T11:51:00+09:00)")
    return dt


def main() -> int:
    parser = argparse.ArgumentParser(
        description="カイポケの予定の CSV の控えから、過去の週の元の予定の控えを埋める"
    )
    parser.add_argument("--week-start", type=_week_start, required=True)
    parser.add_argument("--snapshot-id", type=UUID, default=None)
    parser.add_argument("--before", type=_aware, default=None)
    parser.add_argument(
        "--apply", action="store_true", help="実際に書く (既定は dry-run・書き込みなし)"
    )
    args = parser.parse_args()
    if args.snapshot_id is None and args.before is None:
        parser.error("--snapshot-id か --before のどちらかが必要です")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
