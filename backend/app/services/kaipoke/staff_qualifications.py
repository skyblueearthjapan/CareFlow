"""カイポケへの送信に添える職員の職種 (kaipoke-staff-qualification-send-design-2026-12-24)。

カイポケに担当を登録するには職種が要る。送信側 (RPA) は氏名から職種を引くので、
らく助の職員の登録 (``staff.qualification``) を正として送信のたびに渡す。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.staff import Staff
from app.services.kaipoke.master_reconcile import normalize_person_name

#: カイポケの職種の欄と同じ書き方のものだけを渡す。
SENDABLE_QUALIFICATIONS: Final = ("看護師", "准看護師")


def prefer_not_retired(rows: Iterable[Any]) -> list[Any]:
    """同じ氏名に在籍 (休職を含む) の職員がいれば、退職した方の行を除く。

    再入職で登録を作り直したとき、前の登録の資格と比べて食い違いにしないため。
    ``rows`` は ``name`` と ``status`` を持つ行。
    """
    found = list(rows)
    current = {normalize_person_name(r.name) for r in found if r.status != "retired"}
    return [
        r for r in found if r.status != "retired" or normalize_person_name(r.name) not in current
    ]


async def staff_qualifications_payload(db: AsyncSession) -> dict[str, str]:
    """削除済みでない職員の 氏名 → 職種。

    職種が未登録の職員は入れない。同姓同名で職種が食い違うときも、どちらか
    分からないので入れない (送信側はカイポケの既定を見て、無ければ登録せずに止める)。
    異体字・空白だけが違う氏名も、送信側では同じ人に見えるので同姓同名として扱う。
    """
    rows = await db.execute(
        select(Staff.name, Staff.qualification, Staff.status).where(Staff.deleted_at.is_(None))
    )
    found: dict[str, tuple[str, set[str | None]]] = {}
    for name, qualification, _status in prefer_not_retired(rows):
        found.setdefault(normalize_person_name(name), (name, set()))[1].add(qualification)
    out: dict[str, str] = {}
    for name, quals in found.values():
        if len(quals) != 1:
            continue
        (qual,) = quals
        if qual in SENDABLE_QUALIFICATIONS:
            out[name] = qual
    return out
