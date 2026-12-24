"""カイポケへ送る前の確認 (登録の抜けの判定はここ 1 か所)。

正典: ``docs/plans/kaipoke-send-required-fields-design-2026-12-24.md`` §B。

* **送らない** (``blocked``): その行と、同じ訪問の delete を外す (``rpa_capability`` の
  担当なしと同じ理屈)。delete だけの行は職種も保険も要らないので外さない。
* **気をつける** (``notices``): 送れるが確かめてほしいこと。送信は止めない。
* 見るのは らく助の登録と、保存済みのカイポケの控えだけ。カイポケは読みに行かない。
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import select

from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.patient import Patient
from app.models.staff import Staff
from app.models.visit import VISIT_STATUS_CANCELLED, Visit
from app.services.kaipoke.master_reconcile import normalize_person_name
from app.services.kaipoke.rpa_capability import pair_key
from app.services.kaipoke.staff_qualifications import SENDABLE_QUALIFICATIONS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 送らない理由 → 画面の文。
BLOCKED_TEXT: Final = {
    "staff_qualification_missing": "資格が未登録です",
    "staff_qualification_ambiguous": "同じ名前の職員で、資格が食い違っています",
    "patient_insurance_missing": "保険が未登録です",
    "patient_office_missing": "主担当拠点が未登録です",
    "visit_time_invalid": "開始と終了の時刻が、逆か同じです",
}
#: 気をつけること → 画面の文。
NOTICE_TEXT: Final = {
    "staff_not_seen_in_kaipoke": "最近のカイポケの控えに、職員として出ていません",
    "patient_not_seen_in_kaipoke": "最近のカイポケの控えに、利用者として出ていません",
    "staff_qualification_other": (
        "資格が看護師・准看護師ではないため、送った後にカイポケの内容を確かめてください"
    ),
    "patient_care_insurance": "保険が介護のため、送った後にカイポケの内容を確かめてください",
    "companion_over_limit": "3 人目から後の担当・同行者は、カイポケに載りません",
    "kaipoke_job_blank": "カイポケの予定で、職種が空になっています",
}
#: apply が全部外したときの 422 の理由 (``month_send`` がこの文で見分ける)。
INCOMPLETE_REASON: Final = "職員・患者様の登録か、予定の時刻に抜けがあります"

#: 「控えに出ていない」を見る控えの範囲 (今月から何か月前まで)。
SEEN_MONTHS_BACK: Final = 3

_WRITE_ACTIONS: Final = ("add", "edit", "date_change")
_TIME_RE: Final = re.compile(r"(\d{1,2}):(\d{2})")
# カイポケ 18 列 CSV の列 (``csv_builder.HEADER``)。
_STAFF_JOB_COLS: Final = ((0, 1), (2, 3), (5, 6))
_DAY_COL: Final = 9
_USER_COL: Final = 11
_BUSINESS_COL: Final = 12


@dataclass(frozen=True)
class _StaffRow:
    id: UUID
    name: str
    qualification: str | None


@dataclass(frozen=True)
class _PatientRow:
    id: UUID
    name: str
    status: str | None
    insurance: str | None
    primary_office_id: UUID | None


@dataclass
class SendMasters:
    """氏名 (正規化) → らく助の登録。"""

    staff: dict[str, list[_StaffRow]] = field(default_factory=dict)
    patients: dict[str, list[_PatientRow]] = field(default_factory=dict)


@dataclass(frozen=True)
class SendRow:
    """送る候補の 1 行 (過ぎた日・担当なし・自動で送れない種類は、呼び出し側が除いておく)。"""

    item: Any
    #: 変えた後の実日付 (決まらなければ None)。
    after_date: date | None
    blocked: bool


@dataclass(frozen=True)
class _Finding:
    code: str
    subject_type: str
    subject_id: UUID | None
    name: str
    detail: str = ""


def empty_send_check() -> dict[str, list[dict[str, Any]]]:
    return {"blocked": [], "notices": []}


async def load_masters(db: AsyncSession) -> SendMasters:
    masters = SendMasters()
    staff = await db.execute(
        select(Staff.id, Staff.name, Staff.qualification)
        .where(Staff.deleted_at.is_(None))
        .order_by(Staff.created_at)
    )
    for s in staff:
        masters.staff.setdefault(normalize_person_name(s.name), []).append(_StaffRow(*s))
    patients = await db.execute(
        select(
            Patient.id, Patient.name, Patient.status, Patient.insurance, Patient.primary_office_id
        )
        .where(Patient.deleted_at.is_(None))
        .order_by(Patient.created_at)
    )
    for p in patients:
        masters.patients.setdefault(normalize_person_name(p.name), []).append(_PatientRow(*p))
    return masters


def _staff_names(item: Any) -> list[str]:
    after = item.after or {}
    names = [str(after.get(k) or "").strip() for k in ("staff1", "staff2")]
    return [n for n in dict.fromkeys(names) if n not in ("", "-")]


def _user_name(item: Any) -> str:
    return str((item.after or {}).get("user_name") or (item.before or {}).get("user_name") or "")


def _patients_of(item: Any, masters: SendMasters) -> list[_PatientRow]:
    """その行の患者。同姓同名は稼働中の方を優先する。"""
    found = masters.patients.get(normalize_person_name(_user_name(item)), [])
    return [p for p in found if p.status == "active"] or found


def _minutes(value: Any) -> int | None:
    m = _TIME_RE.match(str(value or "").strip())
    return int(m[1]) * 60 + int(m[2]) if m else None


def _blocked_findings(item: Any, masters: SendMasters) -> list[_Finding]:
    if item.action not in _WRITE_ACTIONS:
        return []
    out: list[_Finding] = []
    for name in _staff_names(item):
        found = masters.staff.get(normalize_person_name(name), [])
        quals = {s.qualification or None for s in found}
        if quals == {None}:
            out.append(_Finding("staff_qualification_missing", "staff", found[0].id, name))
        elif len(quals) > 1:
            out.append(_Finding("staff_qualification_ambiguous", "staff", None, name))
    # 同姓同名で片方にだけ抜けがあるときは、どちらの方か決められないので止めない。
    patients = _patients_of(item, masters)
    if patients and all(not p.insurance for p in patients):
        p = patients[0]
        out.append(_Finding("patient_insurance_missing", "patient", p.id, p.name))
    if patients and all(p.primary_office_id is None for p in patients):
        p = patients[0]
        out.append(_Finding("patient_office_missing", "patient", p.id, p.name))
    after = item.after or {}
    start, end = _minutes(after.get("start_time")), _minutes(after.get("end_time"))
    if start is not None and end is not None and start >= end:
        detail = f"{after.get('date')} 日 {after.get('start_time')}〜{after.get('end_time')}"
        out.append(_Finding("visit_time_invalid", "visit", None, _user_name(item), detail))
    return out


def blocked_item_codes(items: Iterable[Any], masters: SendMasters) -> dict[Any, str]:
    """送らない行の id → 理由 (**同じ訪問の delete を巻き込む**)。シート全体の行で決める。

    delete だけ送るとカイポケから予定が消えて作り直されないため
    (``rpa_capability.unassigned_item_ids`` と同じ)。
    """
    rows = list(items)
    codes: dict[Any, str] = {}
    by_key: dict[str, str] = {}
    for it in rows:
        findings = _blocked_findings(it, masters)
        if not findings:
            continue
        codes[it.id] = findings[0].code
        key = pair_key(it.action, it.before, it.after)
        if key is not None:
            by_key.setdefault(key, findings[0].code)
    if by_key:
        for it in rows:
            if it.action != "delete":
                continue
            key = pair_key(it.action, it.before, it.after)
            if key is not None and key in by_key:
                codes[it.id] = by_key[key]
    return codes


# --- 気をつけること -----------------------------------------------------------------------


def _csv_rows(csv_text: str) -> list[list[str]]:
    rows = list(csv.reader(io.StringIO(csv_text)))[1:]
    return [[c.strip() for c in r] for r in rows if len(r) >= 18]


async def _seen_names(db: AsyncSession, today: date) -> tuple[set[str], set[str]] | None:
    """最近の控えに出てくる (職員, 利用者) の正規化した氏名。控えが無ければ None。"""
    base = today.year * 12 + today.month - 1 - SEEN_MONTHS_BACK
    since = f"{base // 12:04d}-{base % 12 + 1:02d}"
    texts = await db.scalars(
        select(KaipokeCsvSnapshot.csv_text).where(KaipokeCsvSnapshot.month >= since)
    )
    staff: set[str] = set()
    users: set[str] = set()
    for text in texts:
        for r in _csv_rows(text):
            staff.update(r[name_col] for name_col, _job_col in _STAFF_JOB_COLS)
            users.add(r[_USER_COL])
    if not staff and not users:
        return None
    return {normalize_person_name(n) for n in staff}, {normalize_person_name(n) for n in users}


def _notice_findings(
    item: Any, masters: SendMasters, seen: tuple[set[str], set[str]] | None
) -> list[_Finding]:
    if item.action not in _WRITE_ACTIONS:
        return []
    out: list[_Finding] = []
    for name in _staff_names(item):
        key = normalize_person_name(name)
        found = masters.staff.get(key, [])
        sid = found[0].id if len(found) == 1 else None
        if seen is not None and key not in seen[0]:
            out.append(_Finding("staff_not_seen_in_kaipoke", "staff", sid, name))
        if any(s.qualification not in SENDABLE_QUALIFICATIONS for s in found):
            out.append(_Finding("staff_qualification_other", "staff", sid, name))
    name = _user_name(item)
    patients = _patients_of(item, masters)
    pid = patients[0].id if len(patients) == 1 else None
    if seen is not None and normalize_person_name(name) not in seen[1]:
        out.append(_Finding("patient_not_seen_in_kaipoke", "patient", pid, name))
    if any(p.insurance == "care" for p in patients):
        out.append(_Finding("patient_care_insurance", "patient", pid, name))
    return out


async def _companion_findings(db: AsyncSession, rows: list[SendRow]) -> list[_Finding]:
    """送信は職員 2 人までなので、3 人目がいる訪問を知らせる (並びは ``csv_builder`` が正)。"""
    from app.services.kaipoke.csv_builder import BuildOptions, resolve_month_rows

    wanted = {
        (
            normalize_person_name(_user_name(r.item)),
            r.after_date,
            _minutes((r.item.after or {}).get("start_time")),
        )
        for r in rows
        if r.item.action in _WRITE_ACTIONS and r.after_date is not None
    }
    if not wanted:
        return []
    visits = await db.execute(
        select(Visit.id, Visit.visit_date, Visit.start_time, Patient.name)
        .join(Patient, Patient.id == Visit.patient_id)
        .where(
            Visit.deleted_at.is_(None),
            Visit.status != VISIT_STATUS_CANCELLED,
            Visit.visit_date.in_({d for _name, d, _start in wanted}),
        )
    )
    by_month: dict[tuple[int, int], set[UUID]] = {}
    for vid, d, start, name in visits:
        if (normalize_person_name(name), d, start.hour * 60 + start.minute) in wanted:
            by_month.setdefault((d.year, d.month), set()).add(vid)
    out: list[_Finding] = []
    for (y, m), ids in sorted(by_month.items()):
        opts = BuildOptions(year=y, month=m, include_unassigned=True, visit_ids=frozenset(ids))
        for row in await resolve_month_rows(db, opts):
            if row.tertiary is not None:
                out.append(_Finding("companion_over_limit", "visit", None, row.patient_name))
    return out


def _job_blank_findings(
    csv_text: str, days: Mapping[int, date], masters: SendMasters
) -> Iterator[_Finding]:
    """控えの ``days`` の日の予定で、担当の職種が空のもの (イベントは職種を持たないので除く)。"""
    for r in _csv_rows(csv_text):
        if not r[_DAY_COL].isdigit() or int(r[_DAY_COL]) not in days or not r[_USER_COL]:
            continue
        if r[_BUSINESS_COL] not in ("医療保険", "介護保険", ""):
            continue
        for name_col, job_col in _STAFF_JOB_COLS:
            name = r[name_col]
            if name not in ("", "-") and r[job_col] in ("", "-"):
                found = masters.staff.get(normalize_person_name(name), [])
                sid = found[0].id if len(found) == 1 else None
                yield _Finding("kaipoke_job_blank", "staff", sid, name)


def _entries(findings: Iterable[_Finding], texts: Mapping[str, str]) -> list[dict[str, Any]]:
    """同じ相手・同じ理由を 1 行にまとめる (並びは理由の順 → 件数の多い順)。"""
    grouped: dict[tuple[str, str], list[_Finding]] = {}
    for f in findings:
        grouped.setdefault((f.code, normalize_person_name(f.name)), []).append(f)
    out: list[dict[str, Any]] = []
    for (code, _name), fs in grouped.items():
        first = fs[0]
        who = f"{first.name}さん" if first.subject_type == "staff" else f"{first.name}様"
        details = "、".join(f.detail for f in fs if f.detail)
        out.append(
            {
                "code": code,
                "subject_type": first.subject_type,
                "subject_id": str(first.subject_id) if first.subject_id else None,
                "name": first.name,
                "count": len(fs),
                "message": f"{who}：{texts[code]}（{details or f'{len(fs)} 件'}）",
            }
        )
    order = list(texts)
    return sorted(out, key=lambda e: (order.index(e["code"]), -e["count"], e["name"]))


async def build_send_check(
    db: AsyncSession,
    masters: SendMasters,
    rows: list[SendRow],
    *,
    today: date,
    snapshots: Iterable[tuple[str, Mapping[int, date]]] = (),
) -> dict[str, list[dict[str, Any]]]:
    """画面に出す ``send_check``。

    ``snapshots`` は、比べるのに使った控えの (CSV, 送る範囲の「日」→ 実日付)。
    """
    blocked = [f for r in rows if r.blocked for f in _blocked_findings(r.item, masters)]
    sending = [r for r in rows if not r.blocked]
    # 送る行が無ければ、名前を探すための控えは読まない。
    seen = await _seen_names(db, today) if sending else None
    notices = [f for r in sending for f in _notice_findings(r.item, masters, seen)]
    notices += await _companion_findings(db, sending)
    for text, days in snapshots:
        notices += _job_blank_findings(text, days, masters)
    return {
        "blocked": _entries(blocked, BLOCKED_TEXT),
        "notices": _entries(notices, NOTICE_TEXT),
    }
