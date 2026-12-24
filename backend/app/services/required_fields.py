"""カイポケ送信に要る登録の項目がそろっているかの確認 (登録・変更・申請・Excel で共通)。

正典: ``docs/plans/kaipoke-send-required-fields-design-2026-12-24.md`` §A。
DB の制約は付けない (過去の行と退職者を守るため)。変更では、送られた項目を合わせた後の姿で
見る。ただし、この項目にも状態にも触れない変更は、過去の抜けがあっても止めない (呼び出し側)。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

#: 項目 → 画面の名前。
STAFF_REQUIRED: Final = {"qualification": "資格", "primary_office_id": "主担当拠点"}
#: 患者は状態が「稼働中」のときだけ。
PATIENT_REQUIRED: Final = {"insurance": "保険", "primary_office_id": "主担当拠点"}
#: 訪問看護区分は DB の既定が精神科で、省いたことが後から分からないので、新規のときだけ見る。
PATIENT_REQUIRED_NEW: Final = {
    "insurance": "保険",
    "visit_category": "訪問看護区分",
    "primary_office_id": "主担当拠点",
}

OFFICE_KAIPOKE_NAME_MESSAGE: Final = (
    "カイポケの事業所名を入れてください（カイポケの送信に使います）"
)


def _missing(labels: dict[str, str], value_of: Callable[[str], Any]) -> str:
    return "・".join(label for key, label in labels.items() if not value_of(key))


def staff_required_error(value_of: Callable[[str], Any]) -> str | None:
    """職員の抜け (無ければ None)。``value_of`` は項目名から値を返す関数。"""
    names = _missing(STAFF_REQUIRED, value_of)
    return f"職員の{names}を入れてください（カイポケの送信に使います）" if names else None


def patient_required_error(value_of: Callable[[str], Any], *, new: bool = False) -> str | None:
    """「稼働中」の患者の抜け (無ければ None)。稼働中かどうかは呼び出し側が見る。"""
    names = _missing(PATIENT_REQUIRED_NEW if new else PATIENT_REQUIRED, value_of)
    if not names:
        return None
    return f"状態が「稼働中」の患者様は、{names}を入れてください（カイポケの送信に使います）"
