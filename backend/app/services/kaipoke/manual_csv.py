"""職員がカイポケで保存した「スケジュール表」の CSV を、取り込みに使えるか確かめて週に絞る。

正典: ``docs/plans/kaipoke-human-check-design-2026-12-26.md`` 段階 2。カイポケの確認画面で
RPA が止まっている間の取り込みに使う。ここは確かめるだけで、取り込みの本体
(差分・置換・控え) は今の smart-inbound をそのまま使う。

* CSV の日付は「日」(1〜31) と曜日だけで、年月が無い。対象の月かどうかは **曜日が
  その月と合うか** でしか確かめられない (平年の 2 月と 3 月のように曜日の並びが同じ月は
  見分けられない。画面に読んだ月と件数を出し、人が確かめる)。
* 週の一部だけの CSV・担当などで絞った CSV は、列も事業所も合ってしまう。前回の控えと
  今のらく助の予定から大きく減っていないかを ``shrink_warnings`` で見る。
* 患者様の氏名は、断る理由にもログにも出さない。
"""

from __future__ import annotations

import csv
import hashlib
import io
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import delete, select

from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.office import Office
from app.services.kaipoke.csv_builder import (
    _WEEKDAY_JA,
    HEADER,
    BuildOptions,
    build_month_csv,
)
from app.services.kaipoke.csv_snapshot import count_csv_rows, get_latest, save_snapshot
from app.services.kaipoke.local_diff import (
    _DATE_COL,
    _OFFICE_COL,
    _keep_week_rows,
    _months_of,
    _rows_to_csv,
    _week_days,
)
from app.services.kaipoke.master_reconcile import normalize_person_name

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 1 つのファイルの上限。1 か月の CSV は 1MB に届かない。
MAX_FILE_BYTES: Final = 5 * 1024 * 1024
#: 反映まで中身を置く場所 (``kaipoke_csv_snapshots.division``)。「最後に見たカイポケの姿」
#: (``plan``) とは分ける (反映しなかった CSV が未送信の計算に混ざらないように)。
UPLOAD_DIVISION: Final = "upload"
#: ``source_op``: 読んだだけ／取り込んだ。
SOURCE_OP_PREVIEW: Final = "manual-csv-preview"
SOURCE_OP_APPLY: Final = "manual-csv"
#: 反映しなかった中身を残しておく時間。
_UPLOAD_KEEP: Final = timedelta(days=1)

_WEEKDAY_COL: Final = 10
_STAFF_COL: Final = 0
_NO_STAFF: Final = ("", "-", "－")
#: 全体がこの割合を下回ったら「大きく減る」とみなす。
_SHRINK_RATIO: Final = 0.8
#: 数が少ないと 1 件の取消でも割合が大きく動くので、これより少ない比べる元は割合で見ない。
_SHRINK_MIN_TOTAL: Final = 5
#: 1 日・1 人の予定がこの件数以上あったのに 0 件なら警告する。
_GONE_MIN: Final = 3


class ManualCsvError(ValueError):
    """取り込めない CSV (``str(exc)`` はそのまま画面に出す日本語の理由)。"""


@dataclass(frozen=True)
class ShrinkWarning:
    #: 種類と対象 (反映のときに、画面で見せたものと同じかを比べる)。
    key: str
    message: str


def week_months(week_start: date) -> list[str]:
    """週 (月〜日) がかかる月 (``YYYY-MM``)。月をまたぐ週は 2 つ。"""
    days = _week_days(week_start, week_start + timedelta(days=6))
    return [f"{y:04d}-{m:02d}" for y, m in _months_of(days)]


def _norm(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def _label(month: str) -> str:
    return f"{int(month[:4])}年{int(month[5:7])}月"


def _decode(raw: bytes, label: str) -> str:
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ManualCsvError(
        f"{label}のファイルの文字を読めませんでした。カイポケで保存した CSV をそのまま選んでください"
    )


def _month_rows(raw: bytes, month: str, office_names: set[str]) -> list[list[str]]:
    """1 か月の CSV を確かめて明細の行を返す。合わなければ ``ManualCsvError``。"""
    label = _label(month)
    if len(raw) > MAX_FILE_BYTES:
        raise ManualCsvError(
            f"{label}のファイルが大きすぎます（{MAX_FILE_BYTES // 1024 // 1024}MB まで）"
        )
    try:
        rows = list(csv.reader(io.StringIO(_decode(raw, label), newline=""), strict=True))
    except csv.Error as exc:
        raise ManualCsvError(
            f"{label}のファイルを CSV として読めませんでした。"
            "カイポケで保存した CSV をそのまま選んでください"
        ) from exc
    rows = [r for r in rows if any(c.strip() for c in r)]
    header = [_norm(c) for c in rows[0]] if rows else []
    if header != [_norm(c) for c in HEADER]:
        if any(c.startswith("記録") for c in header):
            raise ManualCsvError(
                f"{label}のファイルは実績の CSV です。"
                "予定実績区分を「予定」にして、もう一度保存してください"
            )
        raise ManualCsvError(
            f"{label}のファイルの列が、カイポケの「スケジュール表」の CSV と違います。"
            "ファイルを確かめてください"
        )
    body = rows[1:]
    if not body:
        raise ManualCsvError(
            f"{label}のファイルに予定が 1 件もありません。カイポケでもう一度保存してください"
        )
    year, mon = int(month[:4]), int(month[5:7])
    for line, r in enumerate(body, start=2):
        if len(r) != len(HEADER):
            raise ManualCsvError(
                f"{label}のファイルの {line} 行目の列の数が違います。"
                "カイポケで保存した CSV をそのまま選んでください"
            )
        try:
            day = date(year, mon, int(r[_DATE_COL].strip()))
        except ValueError as exc:
            raise ManualCsvError(
                f"{label}のファイルではないようです（{line} 行目の日付が{label}にありません）"
            ) from exc
        if r[_WEEKDAY_COL].strip() != _WEEKDAY_JA[day.weekday()]:
            raise ManualCsvError(
                f"{label}のファイルではないようです（{line} 行目の曜日が{label}と合いません）。"
                "サービス提供年月を確かめて、もう一度保存してください"
            )
        if _norm(r[_OFFICE_COL]) not in office_names:
            raise ManualCsvError(
                f"{label}のファイルの {line} 行目の事業所名が、らく助に登録した事業所と違います。"
                "事業所の設定の「カイポケの事業所名」も確かめてください"
            )
    return body


async def build_week_csv(
    db: AsyncSession, *, week_start: date, files: dict[str, bytes]
) -> tuple[str, dict[str, int]]:
    """月ごとのファイル → (週の CSV, 月ごとの件数)。合わなければ ``ManualCsvError``。"""
    needed = week_months(week_start)
    missing = [m for m in needed if m not in files]
    if missing:
        raise ManualCsvError(
            f"{'と'.join(_label(m) for m in missing)}の CSV が足りません。"
            "月をまたぐ週は、2 か月分のファイルを選んでください"
            if len(needed) > 1
            else f"{_label(missing[0])}の CSV を選んでください"
        )
    if set(files) - set(needed):
        raise ManualCsvError(
            "この週に要らない月の CSV が入っています。ファイルをもう一度選んでください"
        )
    digests = {hashlib.sha256(raw).digest() for raw in files.values()}
    if len(digests) != len(files):
        raise ManualCsvError(
            "2 か月に同じファイルが選ばれています。月ごとのファイルを選んでください"
        )

    offices = (await db.scalars(select(Office).where(Office.deleted_at.is_(None)))).all()
    names = {_norm(o.kaipoke_name or o.name) for o in offices}
    counts: dict[str, int] = {}
    merged: list[list[str]] = []
    days = _week_days(week_start, week_start + timedelta(days=6))
    for month in needed:
        body = _month_rows(files[month], month, names)
        counts[month] = len(body)
        allowed = {d.day for d in days if f"{d.year:04d}-{d.month:02d}" == month}
        merged.extend(_keep_week_rows(_rows_to_csv(HEADER, body), allowed)[1])
    if not merged:
        raise ManualCsvError(
            "選んだ CSV に、この週の予定が 1 件もありません"
            "（0 件での取り込みは、予定が消えるため行いません）"
        )
    return _rows_to_csv(HEADER, merged), counts


# --- 大きく減っていないか -------------------------------------------------------------


def _staffed(rows: list[list[str]]) -> list[list[str]]:
    """担当のある行だけ (カイポケの CSV には担当なしの行が出ないため、比べる側もそろえる)。"""
    return [r for r in rows if r[_STAFF_COL].strip() not in _NO_STAFF]


def _week_rows(csv_text: str, days: list[date]) -> list[list[str]]:
    return _staffed(_keep_week_rows(csv_text, {d.day for d in days})[1])


async def _previous_rows(db: AsyncSession, days: list[date]) -> list[list[str]] | None:
    """前回カイポケから読んだ控えの、この週の行。使える控えが無ければ None。"""
    months = week_months(days[0])
    snap = await get_latest(db, month=months[0], week_start=days[0])
    if snap is None:
        return None
    if len(months) == 1 or snap.week_start == days[0]:
        return _week_rows(snap.csv_text, days)
    out: list[list[str]] = []
    for month in months:
        whole = await get_latest(db, month=month, month_only=True)
        if whole is None:
            return None
        out += _week_rows(
            whole.csv_text, [d for d in days if f"{d.year:04d}-{d.month:02d}" == month]
        )
    return out


async def _rakusuke_rows(db: AsyncSession, days: list[date]) -> list[list[str]]:
    """今のらく助の予定の、この週の行 (カイポケへ送るときと同じ作り方・担当なしを除く)。"""
    out: list[list[str]] = []
    for year, mon in _months_of(days):
        raw = await build_month_csv(db, BuildOptions(year=year, month=mon), encoding="utf-8-sig")
        in_month = [d for d in days if (d.year, d.month) == (year, mon)]
        out += _week_rows(raw.decode("utf-8-sig"), in_month)
    return out


def compare_rows(
    base: list[list[str]], new: list[list[str]], days: list[date], *, kind: str, label: str
) -> list[ShrinkWarning]:
    """``base`` より ``new`` が大きく減っているところ。"""
    out: list[ShrinkWarning] = []
    if len(base) >= _SHRINK_MIN_TOTAL and len(new) < len(base) * _SHRINK_RATIO:
        out.append(
            ShrinkWarning(
                f"{kind}:total", f"{label}は {len(base)} 件ですが、CSV は {len(new)} 件です"
            )
        )
    base_days = Counter(int(r[_DATE_COL]) for r in base)
    new_days = {int(r[_DATE_COL]) for r in new}
    for d in days:
        if base_days[d.day] >= _GONE_MIN and d.day not in new_days:
            out.append(
                ShrinkWarning(
                    f"{kind}:day:{d.isoformat()}",
                    f"{d.month}/{d.day}（{_WEEKDAY_JA[d.weekday()]}）は{label}では"
                    f" {base_days[d.day]} 件ですが、CSV には 1 件もありません",
                )
            )
    shown = {normalize_person_name(r[_STAFF_COL]): r[_STAFF_COL].strip() for r in base}
    base_staff = Counter(normalize_person_name(r[_STAFF_COL]) for r in base)
    new_staff = {normalize_person_name(r[_STAFF_COL]) for r in new}
    for key, count in sorted(base_staff.items()):
        if count >= _GONE_MIN and key not in new_staff:
            out.append(
                ShrinkWarning(
                    f"{kind}:staff:{key}",
                    f"{shown[key]}さんは{label}では {count} 件ですが、CSV には 1 件もありません",
                )
            )
    return out


async def shrink_warnings(
    db: AsyncSession, *, week_start: date, csv_text: str
) -> list[ShrinkWarning]:
    """週の CSV が、前回の控え・今のらく助の予定から大きく減っていないか。"""
    days = _week_days(week_start, week_start + timedelta(days=6))
    new = _week_rows(csv_text, days)
    previous = await _previous_rows(db, days)
    out: list[ShrinkWarning] = []
    if previous is not None:
        out += compare_rows(
            previous, new, days, kind="previous", label="前回カイポケから読んだ予定"
        )
    return out + compare_rows(
        await _rakusuke_rows(db, days), new, days, kind="rakusuke", label="今のらく助の予定"
    )


# --- 反映まで中身を置く ---------------------------------------------------------------


def digest(csv_text: str) -> str:
    return hashlib.sha256(csv_text.encode("utf-8")).hexdigest()


async def hold_upload(db: AsyncSession, *, week_start: date, csv_text: str) -> str:
    """プレビューで見せた CSV を反映まで置き、照らし合わせの値を返す。commit は呼び出し側。"""
    await db.execute(
        delete(KaipokeCsvSnapshot).where(
            KaipokeCsvSnapshot.division == UPLOAD_DIVISION,
            KaipokeCsvSnapshot.fetched_at < datetime.now(UTC) - _UPLOAD_KEEP,
        )
    )
    await save_snapshot(
        db,
        office_id=None,
        month=week_months(week_start)[0],
        week_start=week_start,
        csv_text=csv_text,
        source_op=SOURCE_OP_PREVIEW,
        division=UPLOAD_DIVISION,
    )
    return digest(csv_text)


async def load_upload(db: AsyncSession, *, week_start: date, expected: Any) -> str | None:
    """置いてある CSV。プレビューで見せたものと違う・もう無いときは None。"""
    snap = await get_latest(
        db, month=week_months(week_start)[0], week_start=week_start, division=UPLOAD_DIVISION
    )
    if snap is None or count_csv_rows(snap.csv_text) == 0 or digest(snap.csv_text) != expected:
        return None
    return snap.csv_text


async def drop_upload(db: AsyncSession, *, week_start: date) -> None:
    await db.execute(
        delete(KaipokeCsvSnapshot).where(
            KaipokeCsvSnapshot.division == UPLOAD_DIVISION,
            KaipokeCsvSnapshot.week_start == week_start,
        )
    )


async def save_plan(db: AsyncSession, *, week_start: date, csv_text: str, source_op: str) -> None:
    """「最後に見たカイポケの姿」として残す (RPA で読んだときと同じ形・同じキー)。"""
    await save_snapshot(
        db,
        office_id=None,
        month=week_months(week_start)[0],
        week_start=week_start,
        csv_text=csv_text,
        source_op=source_op,
    )
