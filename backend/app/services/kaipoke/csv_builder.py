"""CareFlow visits → カイポケ18列CSV 生成 (K-1d・差分適用の心臓部).

現状 kaipoke-api 側の「最適化CSV」は旧 GAS 由来だった。これを CareFlow の
確定 visits から生成することで、差分の「正」を CareFlow に一本化する
(設計書 `docs/plans/kaipoke-csv-generation-design.md` §3)。

構成:
  * ``KaipokeCsvRow`` — 1 訪問ぶんの「解決済み」入力 (DB 参照を済ませた素の値)。
  * ``row_to_cells`` / ``build_csv`` — 純関数。18 列の並び・cp932 を保証。DB 非依存で
    ゴールデンテストしやすい。
  * ``build_month_csv`` — DB から対象月の visits を引いて ``KaipokeCsvRow`` へ解決し
    CSV を返す薄いオーケストレータ。

18 列 (diff/engine.py `_parse_kaipoke_rows` と厳密一致):
  職員名1, 職種1, 職員名2, 職種2, 同行2, 職員名3, 職種3, 同行3,
  事業所名, 日付, 曜日, 利用者, 業務種別, サービス内容,
  開始時間, 終了時間, 提供時間（分）, 備考
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import date, time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.office import Office
    from app.models.patient import Patient
    from app.models.staff import Staff
    from app.models.visit import Visit

# カイポケ18列ヘッダー (実 export と同一表記)。
HEADER: list[str] = [
    "職員名１",
    "職種１",
    "職員名２",
    "職種２",
    "同行２",
    "職員名３",
    "職種３",
    "同行３",
    "事業所名",
    "日付",
    "曜日",
    "利用者",
    "業務種別",
    "サービス内容",
    "開始時間",
    "終了時間",
    "提供時間（分）",
    "備考",
]

_WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]  # date.weekday(): 月=0

# patient.insurance → カイポケ「業務種別」。
_INSURANCE_TO_BUSINESS = {"medical": "医療保険", "care": "介護保険"}

# DEPRECATED (S2 / 2026-08-23): サービス内容の最終フォールバック。
# 事業所「よりより」= 精神科訪問看護 × 正看 の実データ既定値だったが、
# ``resolve_service_content`` が patient.visit_category × 職員1の資格から
# **必ず**値を作るようになったため、CSV 行生成からは到達しない。
# 削除しないのは外部からの import (scripts/backfill_kaipoke_fields.py 等) と
# ``BuildOptions.default_service_content`` の既定値のため。
# **新しいコードから参照しないこと** — 参照すると「どちらが正か」が二重になる。
DEFAULT_SERVICE_CONTENT = "精神基本療養費Ⅰ・正看"

# サービス内容のベース (kaipoke-service-content-design.md §2)。
# patient.visit_category: 'general' = 一般の訪問看護 / それ以外 = 精神科訪問看護 (既定)。
_SERVICE_BASE_GENERAL = "基本療養費Ⅰ"
_SERVICE_BASE_PSYCHIATRIC = "精神基本療養費Ⅰ"

# 職員1の資格 → サービス内容の後半。准看護師だけが「准看」、
# それ以外 (看護師 / PT・OT・ST / 未設定 / 未割当) は「正看」。
_GRADE_ASSISTANT_NURSE = "准看"
_GRADE_NURSE = "正看"
_QUALIFICATION_ASSISTANT_NURSE = "准看護師"

COMPANION_MARK = "○"

# 「カイポケのサービス内容に合わせる」で選べる 4 通り (区分 × 資格の全組み合わせ)。
# **ここが単一ソース** — FE (`lib/schemas/v2/cockpit.ts` の
# `KAIPOKE_SERVICE_CONTENT_PRESETS`) はこの並びを写している。片方だけ足すと
# 「画面には出るが BE の想定に無い値」ができるので、変更時は必ず両方直すこと。
# これ以外の値も API は受け付ける (例外運用の自由入力・FE は確認ダイアログを出す)。
SERVICE_CONTENT_PRESETS: tuple[str, ...] = (
    f"{_SERVICE_BASE_PSYCHIATRIC}・{_GRADE_NURSE}",
    f"{_SERVICE_BASE_PSYCHIATRIC}・{_GRADE_ASSISTANT_NURSE}",
    f"{_SERVICE_BASE_GENERAL}・{_GRADE_NURSE}",
    f"{_SERVICE_BASE_GENERAL}・{_GRADE_ASSISTANT_NURSE}",
)


def resolve_service_content(
    patient: Patient, primary_staff: Staff | None, visit: Visit | None = None
) -> str:
    """カイポケ「サービス内容」を決定する (設計 §2 の唯一の正典)。

    規則 = **患者の訪問看護区分 × 職員1の資格**、ただし上書きが 2 段ある::

        訪問上書き (visits.kaipoke_service_override) があればそのまま出力
        患者上書き (patients.kaipoke_service_content) があればそのまま出力
        base  = 'general' → 基本療養費Ⅰ / それ以外 → 精神基本療養費Ⅰ
        grade = 職員1が准看護師 → 准看 / それ以外 → 正看
        → f"{base}・{grade}"

    優先順位は **訪問上書き > 患者上書き > 分岐** の 3 段。狭い方が勝つ:
    訪問上書きは「この 1 件だけカイポケに合わせる」ための逃げ道で、患者上書きや
    マスタ (区分 / 資格) を動かさずに済ませるためにある。``BuildOptions
    .default_service_content`` (事業所既定) は **この関数では使わない**:
    区分と資格が揃えば必ず値が決まるため、事業所既定を挟むと「どちらが正か」が
    二重になり偽差分の温床になる。オプションは後方互換 (既存呼び出し) のために
    残してあるだけで、CSV 行生成の経路には効かない。

    Args:
        patient: ``visit_category`` / ``kaipoke_service_content`` を持つ患者。
        primary_staff: 職員1 (``visits.primary_staff_id``) のスタッフ。
            未割当 ('-' 行) は ``None`` を渡す → 患者ベース + 正看。
            同行 (職員2/3) は影響しない (カイポケの実態どおり)。
        visit: 対象の訪問 (``kaipoke_service_override`` を見るためだけに使う)。
            省略時は訪問上書きなしとして扱う (純関数テスト・旧呼び出し互換)。
    """
    if visit is not None and visit.kaipoke_service_override:
        return visit.kaipoke_service_override
    if patient.kaipoke_service_content:
        return patient.kaipoke_service_content
    # visit_category は NOT NULL DEFAULT 'psychiatric' (mig 0077)。ORM で新規生成
    # しただけの未 flush インスタンスは None になり得るので、既定側 (精神科) に倒す
    # ``!= "general"`` の形で判定する (None も精神科扱い = DB 既定と一致)。
    base = (
        _SERVICE_BASE_GENERAL if patient.visit_category == "general" else _SERVICE_BASE_PSYCHIATRIC
    )
    grade = (
        _GRADE_ASSISTANT_NURSE
        if primary_staff is not None
        and primary_staff.qualification == _QUALIFICATION_ASSISTANT_NURSE
        else _GRADE_NURSE
    )
    return f"{base}・{grade}"


@dataclass
class StaffCell:
    """CSV の職員名/職種 (+同行) 1 枠ぶん。"""

    name: str
    qualification: str = ""
    companion: bool = False  # True の場合、同行N 列に ○


@dataclass
class KaipokeCsvRow:
    """1 訪問ぶんの解決済み入力 (DB 参照済み)。"""

    patient_name: str
    visit_date: date
    start_time: time
    end_time: time
    office_name: str
    business_type: str  # 医療保険 / 介護保険 / イベント名
    service_content: str
    primary: StaffCell
    secondary: StaffCell | None = None
    tertiary: StaffCell | None = None
    remarks: str = ""
    # 元の訪問 (CSV には出さない)。今日の同期が訪問ごとの指紋を取るときに使う。
    visit_id: uuid.UUID | None = None


def _fmt_time(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


def _duration_min(start: time, end: time) -> int:
    """訪問時間(分)。日跨ぎは想定外(精神科訪問看護は日中のみ)のため0下限で防御。"""
    mins = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return max(mins, 0)


def business_type_from_insurance(insurance: str | None) -> str:
    """patient.insurance → カイポケ業務種別。未知/NULL は医療保険既定。"""
    return _INSURANCE_TO_BUSINESS.get((insurance or "").lower(), "医療保険")


def row_to_cells(row: KaipokeCsvRow) -> list[str]:
    """``KaipokeCsvRow`` を18列セルへ (HEADER と同じ並び)。"""
    sec = row.secondary
    ter = row.tertiary
    return [
        row.primary.name,
        row.primary.qualification,
        sec.name if sec else "",
        sec.qualification if sec else "",
        COMPANION_MARK if (sec and sec.companion) else "",
        ter.name if ter else "",
        ter.qualification if ter else "",
        COMPANION_MARK if (ter and ter.companion) else "",
        row.office_name,
        str(row.visit_date.day),
        _WEEKDAY_JA[row.visit_date.weekday()],
        row.patient_name,
        row.business_type,
        row.service_content,
        _fmt_time(row.start_time),
        _fmt_time(row.end_time),
        str(_duration_min(row.start_time, row.end_time)),
        row.remarks,
    ]


def build_csv(rows: list[KaipokeCsvRow], *, encoding: str = "cp932") -> bytes:
    """18列CSV をバイト列で返す (既定 cp932 = カイポケ互換)。

    cp932 で表現できない文字は '?' に置換せず ``errors='replace'`` で流す前に
    UTF-8 で保持したい場合は encoding='utf-8-sig' を指定する。
    """
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(HEADER)
    for r in rows:
        writer.writerow(row_to_cells(r))
    text = buf.getvalue()
    return text.encode(encoding, errors="replace")


# --- DB オーケストレータ ---------------------------------------------------


@dataclass
class BuildOptions:
    year: int
    month: int
    office_id: uuid.UUID | None = None  # None = 全拠点
    # DEPRECATED (S2 / 2026-08-23) — **到達不能。読まれない**。
    # サービス内容は ``resolve_service_content`` (患者上書き > 患者区分 × 職員1資格
    # の分岐) で必ず決まるため、事業所既定は行生成に一切効かない。既存の呼び出し側
    # (キーワード引数で渡している箇所) を壊さないためにフィールドだけ残す。
    # 値を変えても出力は変わらないので、指定している箇所は順次落としてよい。
    default_service_content: str = DEFAULT_SERVICE_CONTENT
    # 同行判定: mentor(指導者=影) を同行○ とみなす。secondary(第2看護師) は既定で非同行。
    mentor_as_companion: bool = True
    # 主担当未割当の訪問も職員名1='-' (カイポケの未割当表記) で行として含める。
    # 既定 False = 月次CSV出力(レセプト向け)は従来どおり除外。
    # 差分計算 (local_diff) は True — 未割当を除外すると「らく助側が空」に見え、
    # カイポケ全行が偽の delete になる実障害があった (2026-08-21 C2実機テスト:
    # 週117件全未割当 → 送信差分が delete127 だけになりカイポケ全消し提案に)。
    include_unassigned: bool = False
    # この訪問だけに絞る (None = 月の全部)。今日の同期が取り込んだ訪問の基準を進めるとき、
    # 月の全部を作らずに要る行だけを作るために使う。
    visit_ids: frozenset[uuid.UUID] | None = None


async def build_month_csv(
    db: AsyncSession, opts: BuildOptions, *, encoding: str = "cp932"
) -> bytes:
    """対象月の visits を解決して18列CSV を返す。

    薄いオーケストレータ: 対象 visits を引き、患者/スタッフ/拠点を解決して
    ``KaipokeCsvRow`` に落とし、``build_csv`` へ渡す。純関数側 (row_to_cells) を
    テストで固めてあるので、ここは「解決」の正しさに集中する。
    """
    rows = await resolve_month_rows(db, opts)
    return build_csv(rows, encoding=encoding)


async def resolve_month_rows(db: AsyncSession, opts: BuildOptions) -> list[KaipokeCsvRow]:
    """対象月の visits を ``KaipokeCsvRow`` のリストへ解決する。

    職員1 (= 職員名1・サービス内容の資格判定) の解決順:

        ``visits.primary_staff_id`` → (NULL かつ ``manual_staff_override`` が False なら)
        その訪問のコースの **在籍中の** 担当 ``courses.assigned_staff_id``
        → それでも無ければ未割当。

    コース担当へのフォールバックを入れた理由 (2026-09-03 W37 の実害):
    プール一括投入がコース担当 (``courses.assigned_staff_id``) だけを書き、そのコースに
    既にあった 5 件の訪問の ``primary_staff_id`` を NULL のまま残した。盤面はコース担当を
    表示するのに、この CSV は ``primary_staff_id`` しか見ていなかったため 職員名1='-'
    (担当なし) で出力され、週次差分がカイポケ側の担当を消した。ミラー自体は
    ``services/scheduling/course_staff_mirror.py`` で根治済みだが、過去データや別経路の
    取りこぼしに対する **安全網** としてここでも同じ正典 (コース担当) を見る
    (``feasibility_check`` の担当解決と同じ規則)。

    ``manual_staff_override=True`` の訪問は「この訪問だけ担当を外した/変えた」意思表示
    なのでフォールバックしない。コース担当が退職・削除済み (``staff.status != 'active'``
    / ``staff.deleted_at``) の場合もフォールバックしない (辞めた職員をカイポケへ押し込まない)。
    フォールバック後も担当が無い訪問は従来どおり ``include_unassigned`` に従って
    '-' 行にするか、除外する。
    """
    from calendar import monthrange

    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.course import Course
    from app.models.office import Office
    from app.models.staff import Staff
    from app.models.visit import VISIT_STATUS_CANCELLED, Visit
    from app.services.accompaniment import resolve_accompaniment_by_visit

    first = date(opts.year, opts.month, 1)
    last = date(opts.year, opts.month, monthrange(opts.year, opts.month)[1])

    # Visit.patient は lazy="noload" のため selectinload で明示ロードする。
    stmt = (
        select(Visit)
        .where(
            Visit.deleted_at.is_(None),
            Visit.visit_date >= first,
            Visit.visit_date <= last,
            # 「今週だけ取消」(週空間 Phase E) と取込の delete は同一表現。
            # 送信差分では delete になるので CSV には出さない。
            Visit.status != VISIT_STATUS_CANCELLED,
        )
        .options(selectinload(Visit.patient))
        .order_by(Visit.visit_date, Visit.start_time)
    )
    if opts.visit_ids is not None:
        stmt = stmt.where(Visit.id.in_(list(opts.visit_ids)))
    visits = list((await db.scalars(stmt)).all())

    # 同行 (設計 §9 / 一般化 決定#6): visit_id -> 同行者エントリ**全件**をバッチ解決
    # (N+1 回避)。唯一の正典 accompaniments を live JOIN で引く。
    #
    # 複数同行 (決定#5) を職員名2/3 へ配分する順序は**決定的**:
    #   secondary(要2名の正規2人目) → 同行[support 優先 → スタッフ名昇順 → id]
    #   → mentor(レガシー)
    # 同行内の並びは ``services/accompaniment._entry_sort_key`` と共有する。これで
    # 「同行者のうち誰を先に出すか」が月次CSV・週次反映 (local_diff の
    # Correction.staff2)・画面表示で一致し、実行のたびに別人がカイポケへ押される事故
    # (旧 last-wins) が構造的に起きない。
    #
    # 注意: **職員名2 が画面の代表 1 名と一致するのは secondary が居ない訪問だけ**。
    # 要2名の訪問では職員名2=secondary・職員名3=同行の先頭になる (下の配分どおり)。
    # 揃っているのは同行者どうしの順序であって、slot への割り付けではない。
    accompaniment_by_visit = await resolve_accompaniment_by_visit(db, visits)

    # 職員1 の安全網: primary_staff_id が NULL の訪問について、そのコースの担当
    # (courses.assigned_staff_id = 表示の正典) を一括ロードする (N+1 禁止・docstring 参照)。
    # **在籍中のスタッフに限る** (JOIN staff): 退職・削除済みが担当のまま残置された
    # コースをフォールバックに使うと、辞めた職員をカイポケへ押し込むことになる。
    # その場合は従来どおり未割当扱い ('-' or 除外) にして人手の判断に委ねる。
    fallback_course_ids = {
        v.course_id for v in visits if v.primary_staff_id is None and not v.manual_staff_override
    }
    fallback_course_ids.discard(None)
    course_staff_by_id: dict[uuid.UUID, uuid.UUID] = {}
    if fallback_course_ids:
        crows = (
            await db.execute(
                select(Course.id, Course.assigned_staff_id)
                .join(Staff, Staff.id == Course.assigned_staff_id)
                .where(
                    Course.id.in_(fallback_course_ids),
                    Course.deleted_at.is_(None),
                    Staff.deleted_at.is_(None),
                    Staff.status == "active",
                )
            )
        ).all()
        course_staff_by_id = {cid: sid for cid, sid in crows if sid is not None}

    def _primary_staff_id(v: Visit) -> uuid.UUID | None:
        """職員1 の staff_id (訪問の担当 → コース担当フォールバック)。"""
        if v.primary_staff_id is not None:
            return v.primary_staff_id
        if v.manual_staff_override:
            return None
        return course_staff_by_id.get(v.course_id) if v.course_id else None

    # スタッフを一括ロード (name/qualification 解決用)。同行スタッフも qualification
    # 解決のため staff_ids に含める。
    staff_ids = set()
    for v in visits:
        for sid in (_primary_staff_id(v), v.secondary_staff_id, v.mentor_staff_id):
            if sid:
                staff_ids.add(sid)
    for entries in accompaniment_by_visit.values():
        for entry in entries:
            staff_ids.add(entry.staff_id)
    staff_map: dict[uuid.UUID, Staff] = {}
    if staff_ids:
        srows = (await db.scalars(select(Staff).where(Staff.id.in_(staff_ids)))).all()
        staff_map = {s.id: s for s in srows}

    # 拠点を一括ロード (kaipoke_name/name 解決用)。Patient に primary_office
    # relationship が無いため id で引く。
    office_ids = {v.patient.primary_office_id for v in visits if v.patient}
    office_ids.discard(None)
    office_map: dict[uuid.UUID, Office] = {}
    if office_ids:
        orows = (await db.scalars(select(Office).where(Office.id.in_(office_ids)))).all()
        office_map = {o.id: o for o in orows}

    def _cell(sid, *, companion: bool) -> StaffCell | None:
        if not sid or sid not in staff_map:
            return None
        s = staff_map[sid]
        return StaffCell(name=s.name, qualification=s.qualification or "", companion=companion)

    result: list[KaipokeCsvRow] = []
    for v in visits:
        patient = v.patient
        if patient is None:
            continue
        if opts.office_id is not None and patient.primary_office_id != opts.office_id:
            continue
        office = office_map.get(patient.primary_office_id)
        office_name = (office.kaipoke_name or office.name) if office else ""

        primary_sid = _primary_staff_id(v)
        primary = _cell(primary_sid, companion=False)
        if primary is None:
            if not opts.include_unassigned:
                # 主担当未確定の訪問は転記対象外 (カイポケには職員必須)。
                continue
            # 差分計算用: カイポケの未割当表記 '-' で行として含める
            # (BuildOptions.include_unassigned の docstring 参照)。
            primary = StaffCell(name="-", qualification="")
        # サービス内容 = 訪問上書き > 患者上書き > 患者区分 × **職員1** の資格 (設計 §2)。
        # 未割当 ('-') は職員 None → 患者ベース + 正看。同行 (職員2/3) は無関係。
        service_content = resolve_service_content(
            patient,
            staff_map.get(primary_sid) if primary_sid else None,
            v,
        )
        secondary = _cell(v.secondary_staff_id, companion=False)
        # 同行者 (設計決定事項#4 / 一般化 決定#6): 新人同行も一般スタッフの同行も
        # 職員名2 へ「正規スタッフとして」載せる (kind で区別しない)。同行フラグ等の
        # 特別扱いはしない (companion=False = 同行N列に ○ を付けない)。
        accomp_entries = accompaniment_by_visit.get(v.id, [])
        mentor = _cell(v.mentor_staff_id, companion=opts.mentor_as_companion)
        # 職員名2/3 の解決順 (決定#6): secondary → 同行(決定的順序・複数可) →
        # mentor(レガシー)。同一人物が重複して載らないよう staff_id でデデュープ
        # (順序保持)。primary と同一人物も除外 (職員名1 との二重掲載防止)。
        # デデュープ後の先頭 2 名を職員名2/職員名3 に載せる。
        #
        # **3 人目以降は落ちる (現行踏襲・一般化 §6 の既存制限)**: カイポケCSV の枠が
        # 職員名3 までのため、secondary + 同行2名 のような 4 人目相当は転記されない。
        # さらに週次反映 (diff/apply) の Correction は 2 枠 (staff1/staff2) までなので、
        # 職員名3 は月次CSV にしか載らない。ここでエラーにせず黙って切り捨てるのは、
        # 3名同行が運用上ほぼ無い一方で失敗させると月次CSV 全体が出せなくなるため。
        # 順序が決定的なので「誰が落ちるか」は実行のたびに変わらず再現する。
        candidates: list[StaffCell] = []
        seen_ids = {primary_sid}
        pairs: list[tuple[uuid.UUID | None, StaffCell | None]] = [(v.secondary_staff_id, secondary)]
        pairs += [(e.staff_id, _cell(e.staff_id, companion=False)) for e in accomp_entries]
        pairs.append((v.mentor_staff_id, mentor))
        for sid, cell in pairs:
            if cell is not None and sid not in seen_ids:
                seen_ids.add(sid)
                candidates.append(cell)
        slot2 = candidates[0] if candidates else None
        slot3 = candidates[1] if len(candidates) >= 2 else None

        result.append(
            KaipokeCsvRow(
                patient_name=patient.name,
                visit_date=v.visit_date,
                start_time=v.start_time,
                end_time=v.end_time,
                office_name=office_name,
                business_type=business_type_from_insurance(patient.insurance),
                service_content=service_content,
                primary=primary,
                secondary=slot2,
                tertiary=slot3,
                # 備考は空にする。visit.note は CareFlow 内部メタデータ
                # (例: "reset_to_fixed_v2 iso_year=... iso_week=...") で、実カイポケの
                # 備考列は常に空。転記すると内部文字列がカイポケを汚染し差分も濁るため
                # 出さない (カイポケ向け備考が必要になれば専用フィールドを別途設ける)。
                remarks="",
                visit_id=v.id,
            )
        )
    return result
