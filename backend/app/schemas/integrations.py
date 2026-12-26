"""Schemas for the 連携センター (integrations) endpoints — Phase 5-1.

Covers:
  - KaipokeJob / KaipokeJobItem (fetch/push background jobs)
  - GeocodingCache (admin read-only listing)
  - Wave 4-A: kaipoke status + relay (expand/export/diff/apply/stop)
              + correction sheets / items (差分プレビュー)
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.v2.feasibility import ImportFeasibilityRead

# --- Kaipoke jobs ----------------------------------------------------------

KaipokeJobType = Literal["fetch", "push"]
KaipokeJobStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
# 連携結果レポート (設計 sync-result-report-design.md §2) の明細で使う outcome を
# 追加: success (成功) / excluded (送らなかった) / unknown (RPA から結果が返らず要目視)。
KaipokeJobItemStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
    "skipped",
    "success",
    "excluded",
    "unknown",
]


class KaipokeJobBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_type: KaipokeJobType
    week_start: date
    params: dict[str, Any] = Field(default_factory=dict)


class KaipokeJobCreate(KaipokeJobBase):
    pass


class KaipokeJobItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: UUID
    job_id: UUID
    seq: int
    status: KaipokeJobItemStatus
    content: dict[str, Any] = Field(default_factory=dict)
    error_msg: str | None = None
    created_at: datetime
    updated_at: datetime


class KaipokeJobRead(KaipokeJobBase):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: UUID
    status: KaipokeJobStatus
    result_summary: dict[str, Any] | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_by_user_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    items: list[KaipokeJobItemRead] = Field(default_factory=list)


# --- Geocoding cache -------------------------------------------------------


class GeocodingCacheRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: UUID
    address_hash: str
    address: str
    lat: float
    lng: float
    provider: str
    looked_up_at: datetime
    created_at: datetime
    updated_at: datetime


# --- Wave 4-A: kaipoke status + relay -------------------------------------


class KaipokeStatusRead(BaseModel):
    """Combined: live kaipoke /status + the most recent DB-backed job row."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    kaipoke: dict[str, Any] = Field(
        default_factory=dict,
        description="Raw kaipoke /api/status response (or {} if unreachable)",
    )
    login_remain_sec: int | None = Field(default=None, alias="loginRemainSec")
    last_sync_at: datetime | None = Field(default=None, alias="lastSyncAt")
    running_job: KaipokeJobRead | None = Field(default=None, alias="runningJob")
    reachable: bool = True
    error: str | None = None


class HumanCheckRead(BaseModel):
    """カイポケの「人の確認」の画面で RPA が止まっているか (欄の無い古い RPA は blocked=False)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    blocked: bool = False
    since: datetime | None = None
    #: 管理者が通したログインが切れて止まっている (確認画面が出たのではない)。
    lost: bool = False


class HumanAssistRead(BaseModel):
    """管理者が確認を通してつなげるか (欄の無い古い RPA は enabled=False)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    enabled: bool = False
    active: bool = False


class SessionHoldRead(BaseModel):
    """確認を通したログインを保っているか (欄の無い古い RPA は held=False)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    held: bool = False
    since: datetime | None = None


class LiveSnapshotRead(BaseModel):
    """Merged live view of the single-slot kaipoke worker for the monitor UI.

    Combines kaipoke `/api/status` with the running command's progress
    (`/api/apply/result` while applying) and the tail of the ring-buffer log,
    plus the noVNC monitor URL. Polled by the ジョブセンター画面.
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    reachable: bool = True
    running: bool = False
    command: str | None = Field(
        default=None, description="Running op: expand|export|apply|diff, or null when idle"
    )
    phase: str | None = None
    processed: int | None = None
    total: int | None = None
    current_name: str | None = Field(default=None, alias="currentName")
    success: int | None = None
    failed: int | None = None
    skipped: int | None = None
    # 結果不明（要目視）の行数。RPA が unknown を返すときだけ入り、そのとき failed は
    # 結果不明を除いた数。古い RPA では None (failed に結果不明も含む)。
    unknown: int | None = None
    logs: list[str] = Field(default_factory=list)
    monitor_url: str | None = Field(default=None, alias="monitorUrl")
    latest_job: KaipokeJobRead | None = Field(default=None, alias="latestJob")
    human_check: HumanCheckRead = Field(default_factory=HumanCheckRead, alias="humanCheck")
    human_assist: HumanAssistRead = Field(default_factory=HumanAssistRead, alias="humanAssist")
    session_hold: SessionHoldRead = Field(default_factory=SessionHoldRead, alias="sessionHold")
    error: str | None = None


class WeekScheduleRow(BaseModel):
    """週スケジュール表示用の1訪問 (CareFlow 確定 visits 由来・K-2 UI)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    visit_date: str = Field(alias="visitDate")  # YYYY-MM-DD
    weekday: int = 0  # 0=月..6=日
    start_time: str = Field(alias="startTime")  # HH:MM
    end_time: str = Field(alias="endTime")  # HH:MM
    patient_name: str = Field(alias="patientName")
    # 患者性別 (male/female/unknown/None)。週ビューのカードを本体スケジュールと同じ
    # 性別ウォッシュ意匠で塗るための additive フィールド (既存挙動は不変)。
    patient_sex: str | None = Field(default=None, alias="patientSex")
    staff1: str = ""
    staff2: str = ""
    course_code: str = Field(default="", alias="courseCode")  # A/B/C/D..
    office_name: str = Field(default="", alias="officeName")


class ExpandUserRead(BaseModel):
    """展開の結果の 1 名分 (RPA の users[] の 1 件)。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    index: int | None = None
    name: str = ""
    user_id: str | None = Field(default=None, alias="userId")
    # success・overwritten・exists・skipped・failed・unknown・not_attempted
    status: str
    reason: str | None = None
    message: str | None = None


class ExpandStatusRead(BaseModel):
    """対象月の展開状況と最後の結果 (設計 kaipoke-expand-month-select-design-2026-12-05.md §2-2)。

    ``expanded`` は月全体のジョブ (userIds なし) が completed / running / pending のとき true。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    month: str
    expanded: bool
    expanded_at: datetime | None = Field(default=None, alias="expandedAt")
    job_id: UUID | None = Field(default=None, alias="jobId")
    # 月全体の最後のジョブの状態 (pending/running/completed/failed)。無ければ null。
    job_status: str | None = Field(default=None, alias="jobStatus")
    # 月全体または 1 名ずつのジョブが走っているか (画面はこの間だけ読み直す)。
    running: bool = False
    running_user_ids: list[str] = Field(default_factory=list, alias="runningUserIds")
    engine: str | None = None
    mode: str | None = None
    counts: dict[str, int] | None = None
    users: list[ExpandUserRead] = Field(default_factory=list)
    error: str | None = None
    result_unknown: bool = Field(default=False, alias="resultUnknown")
    stopped: bool = False
    stop_reason: str | None = Field(default=None, alias="stopReason")
    not_visited_count: int = Field(default=0, alias="notVisitedCount")
    # いちばん新しい展開が送る前に断られた (RPA の断り・つながらない)。カイポケには書いていない。
    not_started: bool = Field(default=False, alias="notStarted")
    not_started_error: str | None = Field(default=None, alias="notStartedError")
    not_started_user_ids: list[str] = Field(default_factory=list, alias="notStartedUserIds")
    # 月全体の展開を始めて途中で止まった (一部を書いたかもしれない) が、展開済みのジョブは無い。
    interrupted: bool = False


class WeekScheduleRead(BaseModel):
    """対象週の CareFlow スケジュール (週ビュー表示用)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    week_start: str = Field(alias="weekStart")
    week_end: str = Field(alias="weekEnd")
    rows: list[WeekScheduleRow] = Field(default_factory=list)


class ReconcileSnapshotInfoRead(BaseModel):
    month: str
    fetched_at: datetime | None = None
    row_count: int = 0
    source_op: str = ""


class ReconcileReportRead(BaseModel):
    """らく助×カイポケ 週突合レポート (reconcile-report・read-only)。"""

    week_start: date
    week_end: date
    generated_at: datetime
    total: int
    counts: dict[str, int]
    snapshots: list[ReconcileSnapshotInfoRead]
    html: str | None = None


class PlanActualCompareRequest(BaseModel):
    """月次 予実比較: カイポケの 予定CSV / 実績CSV を取り直す (read-only・RPA は export のみ)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    month: str = Field(pattern=r"^\d{4}-\d{2}$")


class GeneratedCsvRead(BaseModel):
    """CareFlow visits から生成したカイポケ18列CSV (K-2a)。

    差分適用の「最適化CSV」側を CareFlow が供給するための出力。UI プレビュー
    および将来のローカル差分 (compare_schedules_from_content) の入力になる。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    month: str
    row_count: int = Field(alias="rowCount")
    csv_content: str = Field(alias="csvContent")


class IntegrationExpandRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    # 展開に試しの段は無い (RPA も断る)。true は 422 で断る。古い画面の dryRun:false は受ける。
    dry_run: bool = Field(default=False, alias="dryRun")
    # 任意。無ければ RPA の旗の既定 (http=skip_existing・rpa=上書き)。
    mode: Literal["skip_existing", "overwrite"] | None = None
    # 任意。利用者の内部 ID (数字) の並び。1 名ずつの上書きに使う。
    user_ids: list[Annotated[str, Field(pattern=r"^\d+$")]] | None = Field(
        default=None, alias="userIds", min_length=1, max_length=200
    )
    # 月全体をもう一度展開する (展開済み・途中で止まった月) ときは、画面で確かめた後に true を送る。
    confirm_reexpand: bool = Field(default=False, alias="confirmReexpand")


class IntegrationExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    format: Literal["csv", "xlsx"] = "csv"


class IntegrationDiffRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    # K-2b ローカル差分で対象拠点を絞る (None=全拠点)。従来の /diff では未使用。
    office_id: UUID | None = Field(default=None, alias="officeId")
    # K-2c 週スコープ (毎週運用): 対象週の開始日 (通常は月曜)。指定時は現況・最適化の
    # 両方をこの週レンジに絞り、対象週外のカイポケ既存予定を delete 差分にしない。
    # week_end 省略時は week_start + 6日 (月曜〜日曜の7日)。未指定なら月全体 (要注意)。
    week_start: date | None = Field(default=None, alias="weekStart")
    week_end: date | None = Field(default=None, alias="weekEnd")


class IntegrationApplyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    sheet_id: UUID = Field(alias="sheetId")
    # 不可逆な外部書込のため既定は dry_run=True (安全側)。実書込は明示的に
    # dryRun:false を送った時だけ。フィールド送り忘れで実書込が走らないようにする。
    dry_run: bool = Field(default=True, alias="dryRun")
    # 部分適用 (週空間C2・2026-08-21): 指定した item だけを送る。include フラグは
    # 見ない。部分適用はシートを applying/applied に遷移させない = 同じ計算結果
    # から 1 件ずつ複数回送れる (従来は 1 件送るとシート全体がロックされ 409)。
    item_ids: list[UUID] | None = Field(default=None, alias="itemIds")
    # 月を指定した送信 (月をまたぐ週・2026-11-18 PO): 週のシートのうち、実日付が
    # この月の行だけを送る。部分適用と同じく送った行は include=False・シートは
    # partial になり、残りの月をあとで同じシートから送れる。item_ids と同時には使えない。
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class JobAccepted(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID = Field(alias="jobId")
    kaipoke_job_id: str | None = Field(default=None, alias="kaipokeJobId")
    status: KaipokeJobStatus


# --- 接続設定: カイポケ ログイン情報 (C-1・汎用化) ---------------------------


class KaipokeCredentialsRead(BaseModel):
    """設定状態の読み出し。パスワードは絶対に返さない (書き込み専用)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    configured: bool
    corp_id: str | None = Field(default=None, alias="corpId")
    user_id: str | None = Field(default=None, alias="userId")
    updated_at: datetime | None = Field(default=None, alias="updatedAt")


class KaipokeCredentialsUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    corp_id: str = Field(alias="corpId", min_length=1, max_length=32)
    user_id: str = Field(alias="userId", min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class KaipokeLoginTestResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    ok: bool
    message: str = ""


# --- 逆反映 (カイポケ→CareFlow・R-1/R-2) -----------------------------------


class InboundEligibilityRead(BaseModel):
    """apply実績ゲートの判定結果 (週単位)。eligible=false の週は取り込み不可。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    eligible: bool
    # 直近の実apply 完了日時 (eligible=true のとき)。UI の説明表示用。
    last_applied_at: datetime | None = Field(default=None, alias="lastAppliedAt")


class InboundSnapshotRead(BaseModel):
    """取り込み前スナップショットの一覧行 (payload は返さない)。"""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)
    id: UUID
    week_start: date = Field(alias="weekStart")
    kind: str
    visits_count: int = Field(alias="visitsCount")
    created_at: datetime = Field(alias="createdAt")
    # この保存へ戻したことがあれば、その時刻 (payload の印・無ければ None)
    restored_at: datetime | None = Field(default=None, alias="restoredAt")
    # 週のコピー直前の保存のみ: 'replace' | 'add_only' (足すだけの週は戻せない)
    copy_mode: str | None = Field(default=None, alias="copyMode")


class InboundSnapshotListRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    snapshots: list[InboundSnapshotRead]
    # 対象週の有効訪問に打刻があるか (= 復元は打刻ガードで止まる)
    has_checkins: bool = Field(default=False, alias="hasCheckins")


class SnapshotRestoreResultRead(BaseModel):
    """「取り込み前に戻す」の実行結果。"""

    model_config = ConfigDict(populate_by_name=True)
    wiped: int
    restored: int
    courses_restored: int = Field(alias="coursesRestored")
    courses_removed: int = Field(alias="coursesRemoved")


class InboundApplyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    sheet_id: UUID = Field(alias="sheetId")
    # 逆反映も既定は dry_run=True (安全側)。実適用は明示的に dryRun:false。
    dry_run: bool = Field(default=True, alias="dryRun")
    # 取り込む日付 (曜日チップの複数選択)。None/空 = シートの週全体。
    days: list[date] | None = None


class InboundItemResultRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    item_id: str = Field(alias="itemId")
    action: str
    outcome: Literal["cancelled", "updated", "added", "skipped", "failed"]
    detail: str = ""
    patient_name: str = Field(default="", alias="patientName")
    date: str = ""
    # 機械可読な理由コード (追加のみ・既定 "")。患者ステータス連動 Phase 2 の
    # 非稼働スキップは "inactive_patient"。
    reason: str = ""
    # 今日の同期の N1 (追加のみ・既定 "")。手の取り込みの画面は読まない。
    visit_id: str = Field(default="", alias="visitId")
    moved_visit_id: str = Field(default="", alias="movedVisitId")
    # 2 名訪問で一緒に取消・移動した相方の訪問の番号 (追加のみ・既定 [])。
    partner_visit_ids: list[str] = Field(default_factory=list, alias="partnerVisitIds")


class NgConflictRead(BaseModel):
    """⛔ 取込後に生まれる NG スタッフ (patient_ng_staff) の組 — **警告のみ**。

    正典設計書 ``docs/plans/patient-ng-staff-design.md`` §6 末尾 / §11。
    カイポケは請求と紐づく最終的な「正」なので取り込みはブロックせず、dry-run
    (プレビュー) でのみ可視化する。実適用の応答では常に空。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    patient_id: UUID = Field(alias="patientId")
    patient_name: str = Field(default="", alias="patientName")
    staff_id: UUID = Field(alias="staffId")
    staff_name: str = Field(default="", alias="staffName")
    target_date: date = Field(alias="date")
    weekday: int = Field(ge=0, le=6, description="0=月 … 6=日")
    course_code: str | None = Field(default=None, alias="courseCode")


class LeaveConflictRead(BaseModel):
    """休む人の休みの時間帯に担当が付く訪問 (取込・置換の dry-run のみ・**警告のみ**).

    カイポケが正なので取り込みは止めず、後始末も呼ばない (休み設計 §4-2 H-b)。
    プレビューで「休みの時間帯に担当が付く訪問 N 件」を出す材料。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    staff_id: UUID = Field(alias="staffId")
    staff_name: str = Field(default="", alias="staffName")
    target_date: date = Field(alias="date")
    start_time: str = Field(alias="startTime", description="HH:MM")
    end_time: str = Field(alias="endTime", description="HH:MM")
    leave_type: str = Field(alias="leaveType", description="off / am_off / pm_off / paid_off")


class InboundApplyResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID | None = Field(default=None, alias="jobId")
    dry_run: bool = Field(alias="dryRun")
    cancelled: int = 0
    updated: int = 0
    added: int = 0
    skipped: int = 0
    failed: int = 0
    results: list[InboundItemResultRead] = Field(default_factory=list)
    # dry-run のみ非空 (警告・取込はブロックしない)。追加フィールドのみで後方互換。
    ng_conflicts: list[NgConflictRead] = Field(default_factory=list, alias="ngConflicts")
    # 休む人の休みの時間帯に担当が付く訪問 (dry-run のみ非空・休み設計 §4-2)。
    leave_conflicts: list[LeaveConflictRead] = Field(default_factory=list, alias="leaveConflicts")


class MasterReconcileRequest(BaseModel):
    """マスタ相互突合 (Phase M) — 対象月のカイポケ現況CSVを名簿の近似として使う。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    month: str = Field(pattern=r"^\d{4}-\d{2}$")


class MasterReconcileNotation(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    kaipoke: str
    rakusuke: str


class MasterReconcileGroup(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    matched: int = 0
    kaipoke_only: list[str] = Field(default_factory=list, alias="kaipokeOnly")
    rakusuke_only: list[str] = Field(default_factory=list, alias="rakusukeOnly")
    notation_diff: list[MasterReconcileNotation] = Field(default_factory=list, alias="notationDiff")


class MasterReconcileQualification(BaseModel):
    """スタッフ 1 名ぶんの資格突合 (カイポケ「職種1」× らく助 ``staff.qualification``)。

    ``status``:
      * ``match``               — 一致 (画面には出さない)
      * ``mismatch``            — 両方あるが違う → 表示のみ (どちらが正かは人が判断)
      * ``missing_in_rakusuke`` — らく助が未設定 → 「カイポケの職種を採用」できる
      * ``unknown_staff``       — カイポケに居るがらく助に該当スタッフが無い
        (画面では氏名側の「カイポケのみ」行に職種を添えて出す)
      * ``ambiguous``           — 同じ名前の在職スタッフが複数 → 採用不可
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    staff_id: UUID | None = Field(default=None, alias="staffId")
    name: str
    kaipoke_qualification: str | None = Field(default=None, alias="kaipokeQualification")
    rakusuke_qualification: str | None = Field(default=None, alias="rakusukeQualification")
    status: Literal["match", "mismatch", "missing_in_rakusuke", "unknown_staff", "ambiguous"]


class MasterReconcileRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    month: str
    patients: MasterReconcileGroup
    staff: MasterReconcileGroup
    # 資格のズレ / 未設定 (追加フィールドのみ = 既存クライアント後方互換)。
    staff_qualifications: list[MasterReconcileQualification] = Field(
        default_factory=list, alias="staffQualifications"
    )


class DiffAccepted(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID = Field(alias="jobId")
    sheet_id: UUID = Field(alias="sheetId")
    summary: dict[str, int] = Field(default_factory=dict)


class JobItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    manually_handled: bool | None = Field(default=None, alias="manuallyHandled")
    comment: str | None = None


# --- Correction sheets / items (Phase C) ----------------------------------

CorrectionAction = Literal[
    "add",
    "delete",
    "update",
    "companion_change",
]


class CorrectionItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: UUID
    sheet_id: UUID
    patient_id: UUID | None = None
    visit_id: UUID | None = None
    action: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    include: bool
    comment: str | None = None
    created_at: datetime
    updated_at: datetime
    # 患者ステータス連動 Phase 2 (設計 §7-3(d)): 非稼働患者の行を可視化する。
    # DB 列ではなく **読み出し時に patients から補完** する (常に最新)。
    patient_status: str | None = None
    # 非稼働患者に関わる行 (Phase 3 §3-5 で delete まで拡張)。向き × action で意味が
    # 変わる (人が取るべき行動は逆になる):
    #   inbound  add    — 取り込むと「入院中なのに予定が復活」する行。既定
    #                     include=False (自動選択しない) で作られ、適用時も skip。
    #   inbound  delete — らく助にだけ残った残骸 → **らく助側を取消**する行。通す。
    #   outbound delete — カイポケに残った行 → **カイポケ側の削除候補**。⇧送信で消す。
    # edit / date_change には立てない (「残骸を直す」行なので判断を迷わせない)。
    inactive_patient: bool = False
    # 請求区分 (正看/准看) が変わる行 (2026-09-11)。差分エンジンが立てた印を
    # before/after に載せて運び、読み出し時に写す (DB 列は増やさない)。
    # RPA にとっては「削除 → 再追加」の経路指定。**FE の「請求区分変更」バッジは
    # 未実装** (このフィールドは先に出しておくだけ・zod が不明キーを落とすので
    # 旧 FE でも安全) — バッジ表示は後続タスク。
    grade_change: bool = False
    # その行の変更前 (カイポケ現況) のサービス内容。RPA が再追加に失敗したときの
    # 復旧用。印の無い行では None。
    service_type_from: str | None = None
    # ⇧送信で BE が外す行の印 (``rpa_capability`` の判定をシート全体で行った結果)。
    # 読み出し時に付けるだけで DB 列ではない。FE の「送れない」件数を apply の
    # 除外 (准看・一般 / 担当なし・ペアの道連れを含む) とそろえるために使う。
    rpa_unsupported: bool = False
    unassigned: bool = False
    # 登録の抜けなどで送らない理由 (``send_check``)。送れる行は None。
    blocked_code: str | None = None


class CorrectionSheetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: UUID
    target_month: str
    status: str
    direction: str = "outbound"
    # NULL=通常 / 'cached'=保存CSVからの再計算 (●未送信) / 'reverse'=inbound反転 (⇧上書き)
    origin: str | None = None
    week_start: date | None = None
    week_end: date | None = None
    created_by_user_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    items: list[CorrectionItemRead] = Field(default_factory=list)


class CorrectionItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    include: bool | None = None
    comment: str | None = None


class CorrectionBulkSelect(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    ids: list[UUID]
    patch: CorrectionItemUpdate


# --- イベント取り込み (個別業務・kaipoke-event-inbound-design.md E-1) --------


class EventsInboundPreviewRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")


class EventsInboundChange(BaseModel):
    """プレビュー→適用でエコーバックされる1変更。

    apply は upsert 意味論 (add=既存なら update / update=消えていれば add /
    delete=消えていれば skip) のため、プレビュー後にカイポケ側が動いても安全。
    absorb = 同内容の手入力 (manual) / 固定展開 (fixed) 行を引き継ぐ (行は増えない)。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    action: Literal["add", "update", "absorb", "delete"]
    external_id: str = Field(alias="externalId", max_length=40)
    staff_id: UUID = Field(alias="staffId")
    staff_name: str = Field(default="", alias="staffName")
    target_date: date = Field(alias="date")
    # 実在時刻のみ許可 (25:99 等を弾く — apply 側 time() の ValueError 500 防止)
    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    title: str = Field(default="", max_length=255)
    is_memo: bool = Field(default=False, alias="isMemo")
    before_start: str | None = Field(default=None, alias="beforeStart")
    before_end: str | None = Field(default=None, alias="beforeEnd")
    before_title: str | None = Field(default=None, alias="beforeTitle")


class EventsInboundUnmatchedRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    staff_name: str = Field(alias="staffName")
    count: int


class EventsInboundConflictRead(BaseModel):
    """取込イベント × 既存訪問の時間重なり (案A・警告表示用)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    staff_name: str = Field(alias="staffName")
    target_date: date = Field(alias="date")
    event_title: str = Field(alias="eventTitle")
    event_start: str = Field(alias="eventStart")
    event_end: str = Field(alias="eventEnd")
    patient_name: str = Field(alias="patientName")
    visit_start: str = Field(alias="visitStart")
    visit_end: str = Field(alias="visitEnd")


class EventsInboundPreviewRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    week_end: date = Field(alias="weekEnd")
    fetched_total: int = Field(alias="fetchedTotal")
    sunday_skipped: int = Field(alias="sundaySkipped")
    memo_count: int = Field(alias="memoCount")
    # 月跨ぎ週で RPA の表示週に含まれなかった対象日 (追加/削除の判定対象外・UI で明示)
    uncovered_days: list[date] = Field(default_factory=list, alias="uncoveredDays")
    adds: int = 0
    updates: int = 0
    deletes: int = 0
    # 手入力/固定展開の同内容行を引き継ぐ件数 (新規行は作らない・2026-09-16)
    absorbs: int = 0
    changes: list[EventsInboundChange] = Field(default_factory=list)
    unmatched: list[EventsInboundUnmatchedRead] = Field(default_factory=list)
    # 訪問との時間重なり (取り込みは行う・隠さず警告 = 案A)
    conflicts: list[EventsInboundConflictRead] = Field(default_factory=list)
    # らく助で消して「カイポケから消す予定」のため戻さなかった件数 (kaipoke-event-delete §3-2)
    pending_kaipoke_deletes: int = Field(default=0, alias="pendingKaipokeDeletes")
    # 「まだ消す」控えのうち、読めた日にカイポケで見当たらなかった件数 (書き換えない・
    # 送ると RPA が already_gone を返して済みになる)
    kaipoke_deletes_not_found: int = Field(default=0, alias="kaipokeDeletesNotFound")


class EventsInboundStartRead(BaseModel):
    """非同期プレビュー起動の応答 (202)。job_id で status をポーリングする。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID = Field(alias="jobId")
    status: Literal["running"] = "running"


class EventsInboundStatusRead(BaseModel):
    """非同期プレビューの進行状況。completed のとき preview が入る。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    status: Literal["running", "completed", "failed"]
    error: str | None = None
    preview: EventsInboundPreviewRead | None = None


class EventsInboundApplyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    # 既定は dry_run=True (安全側)。実適用は明示的に dryRun:false。
    dry_run: bool = Field(default=True, alias="dryRun")
    changes: list[EventsInboundChange]


# --- イベント送信 (outbound・らく助→カイポケ・Phase 3) ------------------------


class EventsOutboundItemRead(BaseModel):
    """送信プレビューの 1 行 (manual イベント)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    event_id: UUID = Field(alias="eventId")
    staff_id: UUID = Field(alias="staffId")
    staff_name: str = Field(alias="staffName")
    target_date: date = Field(alias="date")
    start: str
    end: str
    title: str
    is_memo: bool = Field(alias="isMemo")
    sendable: bool
    reason: str | None = None


class EventsOutboundDeleteRead(BaseModel):
    """送信プレビューの「カイポケから消す」1 行 (kaipoke-event-delete-design §3-2)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    delete_id: UUID = Field(alias="deleteId")
    staff_id: UUID = Field(alias="staffId")
    staff_name: str = Field(alias="staffName")
    external_id: str = Field(alias="externalId")
    target_date: date = Field(alias="date")
    start: str
    end: str
    title: str
    # pending (送る前) / failed (前に送れなかった)
    status: str
    sendable: bool
    # 送れない理由 (送っている途中の控え)
    reason: str | None = None
    # 送れる行に添える一言 (過ぎた日の予定です)
    note: str | None = None
    # 前に送ったときの理由コードと、その日本語
    last_reason: str | None = Field(default=None, alias="lastReason")
    last_reason_label: str | None = Field(default=None, alias="lastReasonLabel")


class EventsOutboundPreviewRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    week_end: date = Field(alias="weekEnd")
    items: list[EventsOutboundItemRead] = Field(default_factory=list)
    sendable_count: int = Field(alias="sendableCount")
    deletes: list[EventsOutboundDeleteRead] = Field(default_factory=list)
    delete_sendable_count: int = Field(default=0, alias="deleteSendableCount")
    # 1 回に送る削除の上限 (PO 12/6 Q4)
    max_deletes_per_send: int = Field(default=3, alias="maxDeletesPerSend")


class EventsOutboundStartRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    # 省略時は sendable 全件。指定時はその中から sendable のものだけ送る。
    event_ids: list[UUID] | None = Field(default=None, alias="eventIds")
    # カイポケから消す控え。省略時は送らない (人が選んだものだけ・PO 12/6 Q5)。
    # 送れるものの中から 1 回 3 件まで (Q4)。
    delete_ids: list[UUID] | None = Field(default=None, alias="deleteIds")


class EventsOutboundStartRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID = Field(alias="jobId")
    status: Literal["running"] = "running"
    count: int
    delete_count: int = Field(default=0, alias="deleteCount")
    # 選んだ控えのうち、送っている途中のため今回は送らなかった件数 (無ければ 0)。
    delete_skipped_running: int = Field(default=0, alias="deleteSkippedRunning")


class EventsOutboundStatusRead(BaseModel):
    """送信の進行状況。completed のとき summary (counts) と results (行別) が入る。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    status: Literal["running", "completed", "failed"]
    error: str | None = None
    summary: dict[str, Any] | None = None
    results: list[dict[str, Any]] | None = None
    # カイポケから消す控えの結果 (deleteId・outcome・reason・reasonLabel)。
    # outcome = deleted / already_gone / failed / not_returned (返りに無い = 消せていない扱い)。
    delete_results: list[dict[str, Any]] | None = Field(default=None, alias="deleteResults")


class EventsInboundApplyItemRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    action: str
    external_id: str = Field(alias="externalId")
    staff_name: str = Field(alias="staffName")
    target_date: str = Field(alias="date")
    title: str = ""
    outcome: Literal["added", "updated", "absorbed", "deleted", "skipped", "failed"]
    detail: str = ""


class EventsInboundApplyResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID | None = Field(default=None, alias="jobId")
    dry_run: bool = Field(alias="dryRun")
    added: int = 0
    updated: int = 0
    absorbed: int = 0
    deleted: int = 0
    skipped: int = 0
    failed: int = 0
    results: list[EventsInboundApplyItemRead] = Field(default_factory=list)
    # 取り込んだイベントと訪問の時間重なり (案A・実適用時のみ算出)
    conflicts: list[EventsInboundConflictRead] = Field(default_factory=list)
    # 取り込みで新しく出た無理・注意 (設計 schedule-feasibility-alerts-design-2026-11-01)。
    # dry_run では判定しないので None。
    feasibility: ImportFeasibilityRead | None = None


# --- 置換取り込み (週白紙化→カイポケ全挿入・2026-07-26 PO確定) --------------


class ReplaceInboundRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    # 既定は dry_run=True (安全側)。実適用は明示的に dryRun:false。
    dry_run: bool = Field(default=True, alias="dryRun")


class ReplaceInboundSkipRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    reason: str
    user_name: str = Field(alias="userName")
    staff_name: str = Field(alias="staffName")
    target_date: str = Field(alias="date")
    start: str = ""
    # 機械可読な理由コード (追加のみ・既定 "")。患者ステータス連動 Phase 2 の
    # 非稼働スキップは "inactive_patient"。
    code: str = ""


class ReplaceInboundTraineeSoloRead(BaseModel):
    """⚠新人の単独訪問 (取り込み済み・新人フラグ見直しの判断材料)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    staff_name: str = Field(alias="staffName")
    count: int


class ReplaceInboundResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID | None = Field(default=None, alias="jobId")
    week_start: date = Field(alias="weekStart")
    week_end: date = Field(alias="weekEnd")
    dry_run: bool = Field(alias="dryRun")
    wiped: int = 0
    inserted: int = 0
    sunday_skipped: int = Field(default=0, alias="sundaySkipped")
    temp_courses: int = Field(default=0, alias="tempCourses")
    # コース担当をカイポケの現実へ付け替えた数 (臨時コース乱立の根治・2026-07-26)
    courses_reassigned: int = Field(default=0, alias="coursesReassigned")
    # 未使用テンプレートから新設したコース行の数 (例: 稲毛E・2026-07-26)
    courses_created: int = Field(default=0, alias="coursesCreated")
    skipped: list[ReplaceInboundSkipRead] = Field(default_factory=list)
    trainee_solo: list[ReplaceInboundTraineeSoloRead] = Field(
        default_factory=list, alias="traineeSolo"
    )
    # dry-run のみ非空 (警告・取込はブロックしない)。追加フィールドのみで後方互換。
    ng_conflicts: list[NgConflictRead] = Field(default_factory=list, alias="ngConflicts")
    # 休む人の休みの時間帯に担当が付く訪問 (dry-run のみ非空・休み設計 §4-2)。
    leave_conflicts: list[LeaveConflictRead] = Field(default_factory=list, alias="leaveConflicts")


# --- smart-inbound (日単位ハイブリッド自動判別・2026-07-26 PO確定) ------------


class SmartInboundPreviewRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")


class RakusukeAdjustedReplacedRead(BaseModel):
    """取込で置き換わる「らく助で調整した訪問」1 件 (青ピン廃止 BP-6・読み取りだけ)."""

    model_config = ConfigDict(extra="forbid")
    visit_id: UUID
    date: date
    start_time: str = Field(description="HH:MM")
    patient_label: str
    change: str = Field(description="どう変わるか (利用者向け日本語)")


class ManualCsvMonthRead(BaseModel):
    """確かめた 1 か月分のファイル (件数はその月の全部の行)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    month: str
    rows: int
    #: ファイルを保存した時刻 (ブラウザの申告。分からなければ None)。
    saved_at: datetime | None = Field(default=None, alias="savedAt")


class ManualCsvWarningRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    message: str


class ManualCsvRead(BaseModel):
    """職員が選んだ CSV から作ったプレビューの出どころ (RPA で読んだときは付かない)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    #: 反映のときに ``previewJobId`` として渡す。
    preview_job_id: UUID = Field(alias="previewJobId")
    months: list[ManualCsvMonthRead]
    week_rows: int = Field(alias="weekRows")
    #: 大きく減る・別の月らしい・古いなど。あれば人が確かめてから反映する。
    warnings: list[ManualCsvWarningRead] = Field(default_factory=list)


class SmartInboundPreviewRead(BaseModel):
    """統合プレビュー: 打刻あり日=差分 (🔒実績保護)・なし日=置換、をシステムが自動判別。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    week_end: date = Field(alias="weekEnd")
    # 打刻実績のある日 (差分モード担当・行を残して直す)
    protected_days: list[date] = Field(default_factory=list, alias="protectedDays")
    # 打刻の無い日 (置換モード担当・白紙化して書き直す)
    replace_days: list[date] = Field(default_factory=list, alias="replaceDays")
    sheet_id: UUID | None = Field(default=None, alias="sheetId")
    diff_summary: dict[str, int] = Field(default_factory=dict, alias="diffSummary")
    replace: ReplaceInboundResult | None = None
    # 置換で上書きされる「らく助で調整した訪問」(source が manual_week / manual)。
    # 0 件なら画面は何も出さない。キーは snake_case のまま返す。
    rakusuke_adjusted_replaced: list[RakusukeAdjustedReplacedRead] = Field(default_factory=list)
    manual_csv: ManualCsvRead | None = Field(default=None, alias="manualCsv")


class SmartInboundPreviewStatusRead(BaseModel):
    """統合プレビューのバックグラウンド実行の状況 (smart-preview-async-2026-10-01)。

    completed のとき ``preview`` に同期版と同じ ``SmartInboundPreviewRead`` が入る。
    取消されたジョブも画面から見れば「結果が出なかった」ので failed として返す。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    job_id: UUID = Field(alias="jobId")
    week_start: date = Field(alias="weekStart")
    status: Literal["running", "completed", "failed"]
    error: str | None = None
    preview: SmartInboundPreviewRead | None = None
    # completed のときの完了時刻 (画面の「HH:MM に読み込んだ結果です」に使う)
    completed_at: datetime | None = Field(default=None, alias="completedAt")


class SmartInboundApplyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    sheet_id: UUID | None = Field(default=None, alias="sheetId")
    dry_run: bool = Field(default=True, alias="dryRun")
    # 職員が選んだ CSV のプレビューを反映するとき (無ければ今までどおり RPA で読み直す)。
    preview_job_id: UUID | None = Field(default=None, alias="previewJobId")
    # CSV の警告 (大きく減る・別の月らしい・古い) を人が確かめた印。警告があるのに無ければ反映しない。
    confirm_shrink: bool = Field(default=False, alias="confirmShrink")


class SmartInboundApplyResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    protected_days: list[date] = Field(default_factory=list, alias="protectedDays")
    replace_days: list[date] = Field(default_factory=list, alias="replaceDays")
    dry_run: bool = Field(alias="dryRun")
    diff: InboundApplyResult | None = None
    replace: ReplaceInboundResult | None = None
    # 取り込みで新しく出た無理・注意 (設計 schedule-feasibility-alerts-design-2026-11-01)。
    # dry_run では判定しないので None。
    feasibility: ImportFeasibilityRead | None = None


# --- 週空間「今週の運転席」Phase E (week-cockpit-design.md §2-4 / §2-5) --------


class UnsentSummaryRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")


class UnsentSnapshotRead(BaseModel):
    """未送信計算に使った「最後に取得したカイポケ現況」のメタ (§2-4)。"""

    model_config = ConfigDict(from_attributes=True, extra="forbid")
    fetched_at: datetime | None = None
    month: str
    row_count: int


class SendCheckEntry(BaseModel):
    """送信の前の確認の 1 行 (同じ相手・同じ理由をまとめたもの)。"""

    model_config = ConfigDict(extra="forbid")

    code: str
    subject_type: Literal["staff", "patient", "office", "visit"]
    subject_id: UUID | None = None
    name: str
    count: int
    # 画面にそのまま出す文 (名前と件数を含む)。
    message: str


class SendCheckRead(BaseModel):
    """送信の前の確認。blocked = 送らない / notices = 送れるが確かめてほしい。"""

    model_config = ConfigDict(extra="forbid")

    blocked: list[SendCheckEntry] = Field(default_factory=list)
    notices: list[SendCheckEntry] = Field(default_factory=list)


class UnsentItemRead(CorrectionItemRead):
    """CorrectionItemRead + 実日付 + RPA 未対応フラグ。

    CSV の日付列は「日」(1-31) しか持たないため、盤面と突き合わせるには週から
    実日付を解決する必要がある (BE/FE で過去日判定を一致させるための共有値)。

    ``rpa_unsupported`` は「らく助では作れるが RPA がカイポケへ正しく登録
    できない行」の印 (S3 完了まで・kaipoke-service-content-design.md §3)。
    **判定は BE だけが持つ** — FE がサービス内容の文字列を自前で判定すると、
    S3 で門を開けたときに片方だけ古いルールのまま残る。

    ``unassigned`` は「らく助側で担当が付いていない行」の印 (職員1が空/'-')。
    カイポケのスケジュール表CSVは職員未割当の行を出さないため、送っても
    らく助からは確認できず add を繰り返す (2026-09-03 の事故)。
    """

    date_iso: date | None = None
    rpa_unsupported: bool = False
    unassigned: bool = False


class UnsentEventRead(BaseModel):
    """未送信のイベント (staff_events のうちカイポケへ未昇格のもの)。"""

    model_config = ConfigDict(extra="forbid")
    id: UUID
    staff_id: UUID
    staff_name: str
    date: date
    start_time: str  # HH:MM
    end_time: str  # HH:MM
    title: str
    kind: Literal["add", "delete"] = "add"


class InactiveGroup(BaseModel):
    """非稼働患者ごとの未送信取消のまとめ (「◯◯様 入院中の取消 N 件」・§3-5)。

    未送信 delete のうち、らく助側の患者が ``active`` 以外のものを患者単位で束ねる。
    FE は同期バーの ● に 1 行ずつ出し、「カイポケの週間パターンを停止してください」の
    案内へ繋ぐ。

    件数が 2 つあるのは、過去日は送れないため:

    * ``count``          — その患者の未送信 delete の **総数** (過去日を含む)。
    * ``sendable_count`` — うち **今すぐ送れる** 件数 (日付 > 当日 JST)。
      判定は ``UnsentSummaryRead.sendable_count`` と同じ規則。

    ``sendable_count == 0`` なら「残ってはいるが今回は送れない」= 案内の出し方が
    変わるため、FE は必ずこちらを見て文言を決める。
    """

    model_config = ConfigDict(extra="forbid")
    patient_id: str
    patient_name: str
    status: str
    status_label: str
    count: int
    sendable_count: int = 0


class UnsentSummaryRead(BaseModel):
    """●未送信サマリ (RPA を一切呼ばずに算出する・§2-4)。"""

    model_config = ConfigDict(extra="forbid")
    week_start: date
    snapshot: UnsentSnapshotRead | None = None
    sheet_id: UUID | None = None
    items: list[UnsentItemRead] = Field(default_factory=list)
    events: list[UnsentEventRead] = Field(default_factory=list)
    # JST 当日基準。past = 当日以前 (実績保護のため送信対象外) / sendable = 明日以降。
    sendable_count: int = 0
    past_count: int = 0
    # RPA 未対応 (准看/一般) で送れない件数 (S3 完了まで・§3)。
    # **過去日と二重に数えない**: 「過去日ではないのに RPA の都合で送れない」件数
    # だけを数える。これで sendable = 全体 - past - rpa_unsupported が常に成立し、
    # FE が引き算で負数を出さない。
    rpa_unsupported_count: int = 0
    # 担当なし (職員1が空/'-') で送れない件数。past / rpa_unsupported とも
    # 二重に数えない = sendable = 全体 - past - rpa_unsupported - unassigned - incomplete。
    unassigned_count: int = 0
    # 登録の抜けなどで送らない件数 (上のどれとも二重に数えない)。
    incomplete_count: int = 0
    send_check: SendCheckRead = Field(default_factory=SendCheckRead)
    # 患者ステータス連動 Phase 3 §3-5 (非破壊追加・既定 空/0)。
    # ``inactive_groups`` = 未送信 delete のうち非稼働患者ぶんを患者単位でまとめた
    # もの (「◯◯様 入院中の取消 N 件」)。sendable_count 等の既存の数え方は変えない
    # (= 内数。送れる件数の意味を動かさない)。
    inactive_groups: list[InactiveGroup] = Field(default_factory=list)
    # ``inactive_residue`` = 対象週に **まだ planned で残っている** 非稼働患者の
    # 訪問数 (残骸)。Phase 1 の連動が効いていれば 0。> 0 なら取りこぼしのサイン。
    inactive_residue: int = 0
    # 未送信を算出できなかった/信用できない理由 (FE がバーに出す)。
    warnings: list[str] = Field(default_factory=list)
    # らく助で消して「カイポケから消す」控え (まだ消す) のこの週の件数
    # (kaipoke-event-delete-design §3-3)。帯からは送らない (［カイポケへ送る］の窓で送る)。
    # items / events / sendable_count には入れない。
    pending_delete_count: int = 0


class ReverseSheetResult(BaseModel):
    """⇧上書き: inbound シートを反転して作った outbound シート (§2-5)。"""

    model_config = ConfigDict(extra="forbid")
    sheet_id: UUID
    item_count: int


# --- 実績だけ時刻が変わった訪問 (inbound-actual-gap-design-2026-12-07) ----------


class ActualGapRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    visit_id: UUID = Field(alias="visitId")
    visit_date: date = Field(alias="visitDate")
    patient_name: str = Field(alias="patientName")
    staff_name: str = Field(alias="staffName")
    plan_start: str = Field(alias="planStart")
    plan_end: str = Field(alias="planEnd")
    actual_start: str = Field(alias="actualStart")
    actual_end: str = Field(alias="actualEnd")


class ActualGapReapplySkippedRead(ActualGapRead):
    """前に実績に合わせると答えたが、``/check`` で合わせ直さなかったずれと理由。

    ``reason`` = ``checked_in`` (打刻がある) / ``no_longer_gap`` (もうずれでない) /
    ``not_planned`` (予定の状態でない) / ``not_found`` (訪問が無い)。
    """

    reason: str


class ActualGapOverlapRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    visit_id: UUID = Field(alias="visitId")
    staff_name: str = Field(alias="staffName")
    other_patient_name: str = Field(alias="otherPatientName")
    other_start: str = Field(alias="otherStart")
    other_end: str = Field(alias="otherEnd")


#: 実績を読む月 (``YYYY-MM``)。
ActualGapMonth = Annotated[str, Field(pattern=r"^\d{4}-\d{2}$")]


class ActualGapsRead(BaseModel):
    """週のずれの一覧。``checked=False`` のときは ``message`` に見ていない理由。

    ``gaps`` はまだ答えていないずれだけ (§8)。予定のままと答えた分は ``kept_plan_count``、
    ``/check`` で実績の時刻に合わせ直した分は ``reapplied`` (合わせ直さなかった分は理由と
    一緒に ``reapply_skipped``・重なりは ``overlaps``)。``months`` = 実績を読んだ月 (``YYYY-MM``)。
    画面は GET・align・keep-plan にこれを渡し、``/check`` で読めなかった月の古い写しを混ぜない。
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    checked: bool
    message: str | None = None
    months: list[ActualGapMonth] = Field(default_factory=list)
    gaps: list[ActualGapRead] = Field(default_factory=list)
    unmatched: int = 0
    checked_in: int = Field(default=0, alias="checkedIn")
    already_aligned: int = Field(default=0, alias="alreadyAligned")
    kept_plan_count: int = Field(default=0, alias="keptPlanCount")
    reapplied_count: int = Field(default=0, alias="reappliedCount")
    reapplied: list[ActualGapRead] = Field(default_factory=list)
    reapply_skipped: list[ActualGapReapplySkippedRead] = Field(
        default_factory=list, alias="reapplySkipped"
    )
    overlaps: list[ActualGapOverlapRead] = Field(default_factory=list)


class ActualGapsCheckRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")


class ActualGapsAlignRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    week_start: date = Field(alias="weekStart")
    visit_ids: list[UUID] = Field(alias="visitIds", min_length=1, max_length=200)
    #: 最後の ``/check`` で読めた月 (``YYYY-MM``)。省けば置いてある月すべて。
    months: list[ActualGapMonth] | None = Field(default=None, max_length=2)


class ActualGapSkippedRead(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    visit_id: UUID = Field(alias="visitId")
    reason: str


class ActualGapsAlignResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    aligned: list[UUID] = Field(default_factory=list)
    skipped: list[ActualGapSkippedRead] = Field(default_factory=list)
    overlaps: list[ActualGapOverlapRead] = Field(default_factory=list)


class ActualGapsKeepPlanResult(BaseModel):
    """［予定のままにする］を覚えた結果 (訪問もカイポケも変えない)。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    kept: list[UUID] = Field(default_factory=list)
    skipped: list[ActualGapSkippedRead] = Field(default_factory=list)
