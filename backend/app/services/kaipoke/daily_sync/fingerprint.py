"""予定とイベントの中身の指紋 (今日の同期の基準・§4-2・§5-6).

* 予定の指紋は、日付・利用者・開始・終了・担当 1〜3・同行 (新人・2 名)・請求区分と
  サービスの種類 (CSV の「サービス内容」と「業務種別」) から作る。
* らく助の訪問もカイポケの行も、**同じ形 (カイポケの CSV の 1 行)** にそろえてから
  指紋を取る。らく助の側は送るときと同じ CSV の行 (``csv_builder``) を作って渡す
  (段階 1c)。同じ形なので、らく助とカイポケの指紋をそのまま比べられる
  (月の始まり・結び直しの「ぴったり同じ」・§4-5)。
* 名前は照合キー (``normalize_name_key``: 全角半角・空白・異体字) にそろえ、時刻は
  ``HH:MM`` にそろえる。表記の揺れで違いに見えないようにするため。
* 指紋は sha256 の 16 進 64 文字 (表の列 ``String(64)`` に入る)。
* ``ABSENT_FINGERPRINT`` は「予定として無い」を表す。らく助の側で使うのは、訪問が残っていて
  取消 (``status = cancelled``) になったときだけ。プールへ移した (論理削除)・作り直された
  などで訪問が見つからないときは ``None`` (分からない) で、向き不明にする (§4-4)。
  カイポケの側では、結んだ行が消えたときに使う。
* 同行の印は ``○`` (``csv_builder.COMPANION_MARK``) だけを同行として見る。

DB は見ない。
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, time
from typing import Final

from app.services.kaipoke.csv_builder import COMPANION_MARK
from app.services.kaipoke.name_match import normalize_name_key

#: カイポケ CSV の列 (``csv_builder.HEADER`` と同じ表記)。
COL_DAY: Final = "日付"
COL_PATIENT: Final = "利用者"
COL_BUSINESS: Final = "業務種別"
COL_SERVICE: Final = "サービス内容"
COL_START: Final = "開始時間"
COL_END: Final = "終了時間"
#: (職員名, 同行の印) の列。1 枠目は同行の列を持たない。
STAFF_COLUMNS: Final = (("職員名１", None), ("職員名２", "同行２"), ("職員名３", "同行３"))
#: CSV で「担当なし」を表す値。
NO_STAFF: Final = "-"

#: 「予定として無い」の指紋 (らく助で取消 ``status = cancelled``／カイポケの行が消えた)。
#: プールへ移した (論理削除)・作り直された訪問は ``None`` (分からない) で、これを使わない (§4-4)。
ABSENT_FINGERPRINT: Final = "absent"


def normalize_text(value: object) -> str:
    """文言の揺れ (全角半角・前後と連続の空白) をそろえる。"""
    if value is None:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(value)).split())


def normalize_hhmm(value: object) -> str:
    """``9:00`` / ``09:00`` / ``09:00:00`` / ``time`` を ``HH:MM`` にそろえる。

    読めない値は空白だけそろえて返す (違いとしては見えるようにする)。
    """
    if isinstance(value, time):
        return f"{value.hour:02d}:{value.minute:02d}"
    text = normalize_text(value)
    parts = text.split(":")
    if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
        hour, minute = int(parts[0]), int(parts[1])
        if 0 <= hour <= 24 and 0 <= minute < 60:
            return f"{hour:02d}:{minute:02d}"
    return text


def _staff_key(name: object) -> str:
    text = normalize_text(name)
    if text in ("", NO_STAFF):
        return ""
    return normalize_name_key(text)


@dataclass(frozen=True)
class PlanFacts:
    """予定 1 件の指紋のもとの値 (そろえた後)。"""

    visit_date: date
    patient: str
    start: str
    end: str
    #: 同行でない担当 (枠の順)。1 枠目が担当 1。
    staff: tuple[str, ...]
    #: 同行の職員 (新人・2 名の同行。並びは問わないので並べ替える)。
    companions: tuple[str, ...]
    #: サービス内容 (請求区分の正看／准看と、サービスの種類を含む文言)。
    service: str
    #: 業務種別 (医療保険／介護保険)。
    business: str

    def as_dict(self) -> dict[str, object]:
        return {
            "visit_date": self.visit_date.isoformat(),
            "patient": self.patient,
            "start": self.start,
            "end": self.end,
            "staff": list(self.staff),
            "companions": list(self.companions),
            "service": self.service,
            "business": self.business,
        }


def plan_facts_from_csv_row(row: Mapping[str, object], month_start: date) -> PlanFacts:
    """カイポケ CSV の 1 行 (ヘッダー名で引ける辞書) から予定の値を作る。

    CSV の「日付」は日 (1〜31) だけなので、年月は ``month_start`` (その月の 1 日) から取る。
    日が読めない・その月に無い日は ``ValueError``。
    """
    raw_day = normalize_text(row.get(COL_DAY))
    if not raw_day.isdigit():
        raise ValueError(f"日付が読めません: {raw_day!r}")
    visit_date = month_start.replace(day=int(raw_day))
    staff: list[str] = []
    companions: list[str] = []
    for name_col, companion_col in STAFF_COLUMNS:
        key = _staff_key(row.get(name_col))
        if not key:
            continue
        is_companion = (
            companion_col is not None and normalize_text(row.get(companion_col)) == COMPANION_MARK
        )
        (companions if is_companion else staff).append(key)
    return PlanFacts(
        visit_date=visit_date,
        patient=normalize_name_key(normalize_text(row.get(COL_PATIENT))),
        start=normalize_hhmm(row.get(COL_START)),
        end=normalize_hhmm(row.get(COL_END)),
        staff=tuple(staff),
        companions=tuple(sorted(companions)),
        service=normalize_text(row.get(COL_SERVICE)),
        business=normalize_text(row.get(COL_BUSINESS)),
    )


def _digest(payload: Mapping[str, object]) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_fingerprint(facts: PlanFacts | None) -> str:
    """予定の指紋。``None`` (予定として無い) は ``ABSENT_FINGERPRINT``。"""
    if facts is None:
        return ABSENT_FINGERPRINT
    return _digest({"kind": "plan", **facts.as_dict()})


def plan_fingerprint_from_csv_row(row: Mapping[str, object], month_start: date) -> str:
    return plan_fingerprint(plan_facts_from_csv_row(row, month_start))


@dataclass(frozen=True)
class EventFacts:
    """イベント 1 件の指紋のもとの値 (職員・日付・開始・終了・種類・題・メモ)。"""

    #: 職員を表す鍵 (呼び出し側がらく助とカイポケで同じ鍵にそろえて渡す: 例 staff.id)。
    staff: str
    event_date: date
    start: str
    end: str
    kind: str
    title: str
    memo: str


def event_facts(
    *,
    staff: object,
    event_date: date,
    start: object,
    end: object,
    kind: object = "",
    title: object = "",
    memo: object = "",
) -> EventFacts:
    """イベントの値をそろえる (空白・全角半角・時刻の書き方)。"""
    return EventFacts(
        staff=normalize_text(staff),
        event_date=event_date,
        start=normalize_hhmm(start),
        end=normalize_hhmm(end),
        kind=normalize_text(kind),
        title=normalize_text(title),
        memo=normalize_text(memo),
    )


def event_fingerprint(facts: EventFacts | None) -> str:
    """イベントの指紋。``None`` (イベントとして無い) は ``ABSENT_FINGERPRINT``。"""
    if facts is None:
        return ABSENT_FINGERPRINT
    return _digest(
        {
            "kind": "event",
            "staff": facts.staff,
            "event_date": facts.event_date.isoformat(),
            "start": facts.start,
            "end": facts.end,
            "event_kind": facts.kind,
            "title": facts.title,
            "memo": facts.memo,
        }
    )


__all__ = [
    "ABSENT_FINGERPRINT",
    "EventFacts",
    "PlanFacts",
    "event_facts",
    "event_fingerprint",
    "normalize_hhmm",
    "normalize_text",
    "plan_facts_from_csv_row",
    "plan_fingerprint",
    "plan_fingerprint_from_csv_row",
]
