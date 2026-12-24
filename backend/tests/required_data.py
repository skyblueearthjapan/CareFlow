"""登録に要る項目 (カイポケ送信のため必須) の試験用の値。中身を見ない試験で足す。"""

from __future__ import annotations

from typing import Any

#: 拠点の行は要らない (試験の SQLite は外部キーを見ない)。
OFFICE_ID = "00000000-0000-0000-0000-0000000000a1"

STAFF_REQUIRED_DATA: dict[str, Any] = {"qualification": "看護師", "primary_office_id": OFFICE_ID}
PATIENT_REQUIRED_DATA: dict[str, Any] = {
    "insurance": "medical",
    "visit_category": "psychiatric",
    "primary_office_id": OFFICE_ID,
}
