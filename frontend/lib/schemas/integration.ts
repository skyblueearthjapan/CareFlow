/**
 * Integrations (連携センター) zod schemas — Phase 5-1 Wave 2-B.
 *
 * Mirrors backend `app/schemas/integrations.py`. Wave scope is schema + UI
 * only; the actual Playwright execution (fetch/push) lands in Phase 5-2.
 */
import { z } from 'zod';

const numericLike = z
  .union([z.number(), z.string()])
  .transform((v) => (typeof v === 'string' ? Number(v) : v))
  .pipe(z.number().finite());

export const KAIPOKE_JOB_TYPES = ['fetch', 'push'] as const;
export const KAIPOKE_JOB_STATUSES = [
  'pending',
  'running',
  'completed',
  'failed',
  'cancelled',
] as const;
// BE `KaipokeJobItemStatus` と同じ。連携結果レポートの明細 (backend sync_report_items) は
// 行の outcome をそのまま status に入れる
// (success / failed / skipped / excluded / unknown = 書けたか分からない・要目視 / pending)。
export const KAIPOKE_JOB_ITEM_STATUSES = [
  'pending',
  'running',
  'completed',
  'success',
  'failed',
  'skipped',
  'excluded',
  'unknown',
] as const;

export const KaipokeJobTypeSchema = z.enum(KAIPOKE_JOB_TYPES);
export const KaipokeJobStatusSchema = z.enum(KAIPOKE_JOB_STATUSES);
export const KaipokeJobItemStatusSchema = z.enum(KAIPOKE_JOB_ITEM_STATUSES);

export type KaipokeJobType = z.infer<typeof KaipokeJobTypeSchema>;
export type KaipokeJobStatus = z.infer<typeof KaipokeJobStatusSchema>;
export type KaipokeJobItemStatus = z.infer<typeof KaipokeJobItemStatusSchema>;

export const KaipokeJobItemReadSchema = z.object({
  id: z.string().uuid(),
  job_id: z.string().uuid(),
  seq: z.number().int(),
  status: KaipokeJobItemStatusSchema,
  content: z.record(z.unknown()).default({}),
  error_msg: z.string().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
});

export const KaipokeJobReadSchema = z.object({
  id: z.string().uuid(),
  job_type: KaipokeJobTypeSchema,
  status: KaipokeJobStatusSchema,
  week_start: z.string(),
  params: z.record(z.unknown()).default({}),
  result_summary: z.record(z.unknown()).nullable().optional(),
  started_at: z.string().nullable().optional(),
  completed_at: z.string().nullable().optional(),
  created_by_user_id: z.string().uuid().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
  items: z.array(KaipokeJobItemReadSchema).default([]),
});

export const KaipokeJobCreateSchema = z.object({
  job_type: KaipokeJobTypeSchema,
  week_start: z.string().regex(/^\d{4}-\d{2}-\d{2}$/, 'YYYY-MM-DD で入力してください'),
  params: z.record(z.unknown()).default({}),
});

export interface Paginated<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export type KaipokeJob = z.infer<typeof KaipokeJobReadSchema>;
export type KaipokeJobItem = z.infer<typeof KaipokeJobItemReadSchema>;
export type KaipokeJobCreate = z.infer<typeof KaipokeJobCreateSchema>;

export const GeocodingCacheReadSchema = z.object({
  id: z.string().uuid(),
  address_hash: z.string(),
  address: z.string(),
  lat: numericLike,
  lng: numericLike,
  provider: z.string(),
  looked_up_at: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type GeocodingCache = z.infer<typeof GeocodingCacheReadSchema>;

// --- Wave 4-A: kaipoke status + relay --------------------------------------

export const KaipokeStatusSchema = z.object({
  kaipoke: z.record(z.unknown()).default({}),
  loginRemainSec: z.number().int().nullable().optional(),
  lastSyncAt: z.string().nullable().optional(),
  runningJob: KaipokeJobReadSchema.nullable().optional(),
  reachable: z.boolean().default(true),
  error: z.string().nullable().optional(),
});
export type KaipokeStatus = z.infer<typeof KaipokeStatusSchema>;

/** カイポケの確認画面で連携が止まっているか。古い API では無い (= 止まっていない)。 */
export const HumanCheckSchema = z.object({
  blocked: z.boolean().default(false),
  since: z.string().nullable().optional(),
  /** 管理者が通したログインが切れて止まっている (確認画面が出たのではない)。 */
  lost: z.boolean().optional(),
});
export type HumanCheck = z.infer<typeof HumanCheckSchema>;

/** 確認を通してつなげるか。古い API では無い (= 使えない)。 */
export const HumanAssistSchema = z.object({
  enabled: z.boolean().default(false),
  active: z.boolean().default(false),
});
export type HumanAssist = z.infer<typeof HumanAssistSchema>;

/** 確認を通したログインを保っているか。古い API では無い (= 保っていない)。 */
export const SessionHoldSchema = z.object({
  held: z.boolean().default(false),
  since: z.string().nullable().optional(),
});
export type SessionHold = z.infer<typeof SessionHoldSchema>;

export const LiveSnapshotSchema = z.object({
  reachable: z.boolean().default(true),
  running: z.boolean().default(false),
  command: z.string().nullable().optional(),
  phase: z.string().nullable().optional(),
  processed: z.number().int().nullable().optional(),
  total: z.number().int().nullable().optional(),
  currentName: z.string().nullable().optional(),
  success: z.number().int().nullable().optional(),
  failed: z.number().int().nullable().optional(),
  skipped: z.number().int().nullable().optional(),
  /** 結果不明（要目視）の行数。新しい RPA のときだけ入り、そのとき failed は結果不明を除いた数。 */
  unknown: z.number().int().nullable().optional(),
  latestJob: KaipokeJobReadSchema.nullable().optional(),
  error: z.string().nullable().optional(),
  humanCheck: HumanCheckSchema.nullable().optional(),
  humanAssist: HumanAssistSchema.nullable().optional(),
  sessionHold: SessionHoldSchema.nullable().optional(),
});
export type LiveSnapshot = z.infer<typeof LiveSnapshotSchema>;

export const JobAcceptedSchema = z.object({
  jobId: z.string().uuid(),
  kaipokeJobId: z.string().nullable().optional(),
  status: KaipokeJobStatusSchema,
});
export type JobAccepted = z.infer<typeof JobAcceptedSchema>;

export const DiffAcceptedSchema = z.object({
  jobId: z.string().uuid(),
  sheetId: z.string().uuid(),
  summary: z.record(z.number().int()).default({}),
});
export type DiffAccepted = z.infer<typeof DiffAcceptedSchema>;

export const ExpandRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
  /** 任意。無ければ RPA の旗の既定（http は予定がある方を飛ばす・rpa は上書き）。 */
  mode: z.enum(['skip_existing', 'overwrite']).optional(),
  /** 任意。利用者の内部 ID。1 名ずつの上書きに使う。 */
  userIds: z.array(z.string().regex(/^\d+$/)).optional(),
  /** 月全体をもう一度展開する（展開済み・途中で止まった月）ときに、確かめた後で true。 */
  confirmReexpand: z.boolean().optional(),
});
export type ExpandRequest = z.infer<typeof ExpandRequestSchema>;

export const ExportRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
  format: z.enum(['csv', 'xlsx']).default('csv'),
});
export type ExportRequest = z.infer<typeof ExportRequestSchema>;

export const DiffRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
});
export type DiffRequest = z.infer<typeof DiffRequestSchema>;

// K-2b/2c: CareFlow 内ローカル差分 (週スコープ対応)。
export const DiffLocalRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
  officeId: z.string().uuid().optional(),
  weekStart: z
    .string()
    .regex(/^\d{4}-\d{2}-\d{2}$/)
    .optional(),
  weekEnd: z
    .string()
    .regex(/^\d{4}-\d{2}-\d{2}$/)
    .optional(),
});
export type DiffLocalRequest = z.infer<typeof DiffLocalRequestSchema>;

// --- マスタ相互突合 (Phase M・PO発案 2026-08-21) ----------------------------

export const MasterReconcileGroupSchema = z.object({
  matched: z.number().int().default(0),
  kaipokeOnly: z.array(z.string()).default([]),
  rakusukeOnly: z.array(z.string()).default([]),
  notationDiff: z.array(z.object({ kaipoke: z.string(), rakusuke: z.string() })).default([]),
});
/**
 * スタッフ 1 名ぶんの資格突合 (カイポケ「職種1」× らく助 `staff.qualification`)。
 * kaipoke-service-content-design.md §1-2 — サービス内容の正看/准看はここで決まる。
 *
 * status:
 *   match               = 一致 (画面には出さない)
 *   mismatch            = 両方あるが違う → 表示のみ (どちらが正かは人が判断する)
 *   missing_in_rakusuke = らく助が未設定 → 「カイポケの職種を採用」できる
 *   unknown_staff       = カイポケに居るがらく助に該当スタッフが無い
 *                         (画面では氏名側の「カイポケのみ」行に職種を添えて出す)
 *   ambiguous           = 同じ名前の在職スタッフが複数 → 誰の資格か決められず採用不可
 */
export const MasterReconcileQualificationSchema = z.object({
  staffId: z.string().uuid().nullable().default(null),
  name: z.string(),
  kaipokeQualification: z.string().nullable().default(null),
  rakusukeQualification: z.string().nullable().default(null),
  status: z.enum(['match', 'mismatch', 'missing_in_rakusuke', 'unknown_staff', 'ambiguous']),
});
export type MasterReconcileQualification = z.infer<typeof MasterReconcileQualificationSchema>;

export const MasterReconcileSchema = z.object({
  month: z.string(),
  patients: MasterReconcileGroupSchema,
  staff: MasterReconcileGroupSchema,
  /** 資格のズレ / 未設定。旧 BE 応答では欠けるので既定 []。 */
  staffQualifications: z.array(MasterReconcileQualificationSchema).default([]),
});
export type MasterReconcile = z.infer<typeof MasterReconcileSchema>;

export const ApplyRequestSchema = z.object({
  sheetId: z.string().uuid(),
  dryRun: z.boolean().optional(),
  /**
   * 部分適用 (週空間C2・2026-08-21): 指定 item だけ送る。include は見ない。
   * 部分適用はシートを applied にしない = 同じ計算結果から 1 件ずつ複数回送れる。
   */
  itemIds: z.array(z.string().uuid()).optional(),
  /**
   * 月を指定した送信 (月をまたぐ週・2026-11-18 PO): 実日付がこの月の行だけを送る。
   * 送った行は送信済みになり、残りの月を同じシートからあとで送れる。
   */
  month: z
    .string()
    .regex(/^\d{4}-\d{2}$/)
    .optional(),
});
export type ApplyRequest = z.infer<typeof ApplyRequestSchema>;

// K-2 UI: 週スケジュール表示 (CareFlow 確定 visits 由来・コース別)。
export const WeekScheduleRowSchema = z.object({
  visitDate: z.string(),
  weekday: z.number().int().default(0), // 0=月..6=日
  startTime: z.string(),
  endTime: z.string(),
  patientName: z.string(),
  // 患者性別 (male/female/unknown)。本体スケジュールと同じ性別ウォッシュ意匠で
  // 週ビューのカードを塗る。BE 加算フィールド (nullish で後方互換)。
  patientSex: z.string().nullish(),
  staff1: z.string().default(''),
  staff2: z.string().default(''),
  courseCode: z.string().default(''),
  officeName: z.string().default(''),
});
export type WeekScheduleRow = z.infer<typeof WeekScheduleRowSchema>;

export const WeekScheduleSchema = z.object({
  weekStart: z.string(),
  weekEnd: z.string(),
  rows: z.array(WeekScheduleRowSchema).default([]),
});
export type WeekSchedule = z.infer<typeof WeekScheduleSchema>;

/** 展開の結果の 1 名分。status は success・overwritten・exists・skipped・failed・unknown・not_attempted。 */
export const ExpandUserSchema = z.object({
  index: z.number().nullable().optional(),
  name: z.string().default(''),
  userId: z.string().nullable().optional(),
  status: z.string(),
  reason: z.string().nullable().optional(),
  message: z.string().nullable().optional(),
});
export type ExpandUser = z.infer<typeof ExpandUserSchema>;

export const ExpandStatusSchema = z.object({
  month: z.string(),
  expanded: z.boolean(),
  expandedAt: z.string().nullable().optional(),
  jobId: z.string().uuid().nullable().optional(),
  /** 月全体の最後のジョブの状態（pending/running/completed/failed）。 */
  jobStatus: z.string().nullable().optional(),
  running: z.boolean().optional(),
  runningUserIds: z.array(z.string()).optional(),
  engine: z.string().nullable().optional(),
  mode: z.string().nullable().optional(),
  counts: z.record(z.number()).nullable().optional(),
  users: z.array(ExpandUserSchema).optional(),
  error: z.string().nullable().optional(),
  resultUnknown: z.boolean().optional(),
  stopped: z.boolean().optional(),
  stopReason: z.string().nullable().optional(),
  notVisitedCount: z.number().optional(),
  /** いちばん新しい展開が送る前に断られた（カイポケには何も書いていない）。 */
  notStarted: z.boolean().optional(),
  notStartedError: z.string().nullable().optional(),
  notStartedUserIds: z.array(z.string()).optional(),
  /** 月全体の展開を始めて途中で止まった（一部を書いたかもしれない）。 */
  interrupted: z.boolean().optional(),
});
export type ExpandStatus = z.infer<typeof ExpandStatusSchema>;

// --- Wave 4-A: correction sheets / items (Phase C) -------------------------

export const CORRECTION_ACTIONS = ['add', 'delete', 'update', 'companion_change'] as const;

export const CorrectionItemReadSchema = z.object({
  id: z.string().uuid(),
  sheet_id: z.string().uuid(),
  patient_id: z.string().uuid().nullable().optional(),
  visit_id: z.string().uuid().nullable().optional(),
  action: z.string(),
  before: z.record(z.unknown()).nullable().optional(),
  after: z.record(z.unknown()).nullable().optional(),
  include: z.boolean(),
  comment: z.string().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
  /**
   * 入口ガード Phase 2 (設計 §3-3 / §7-3 (d))。らく助側の患者ステータスと
   * 「非稼働患者の行」判定。非稼働の add は BE が include=false で返す
   * (既定で取り込まない)。旧 BE は返さないので任意・既定 false。
   */
  patient_status: z.string().nullable().catch(null),
  inactive_patient: z.boolean().catch(false),
  /**
   * ⇧送信で BE が外す行の印 (准看・一般 / 担当なし・ペアの道連れを含む)。
   * 判定は BE の apply と同じ (rpa_capability)。旧 BE は返さないので既定 false。
   */
  rpa_unsupported: z.boolean().catch(false),
  unassigned: z.boolean().catch(false),
  /** 登録の抜けなどで BE が送らない行の理由 (send_check の code)。送れる行・旧 BE は null。 */
  blocked_code: z.string().nullable().catch(null),
});
export type CorrectionItem = z.infer<typeof CorrectionItemReadSchema>;

export const CorrectionSheetReadSchema = z.object({
  id: z.string().uuid(),
  target_month: z.string(),
  status: z.string(),
  created_by_user_id: z.string().uuid().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
  items: z.array(CorrectionItemReadSchema).default([]),
});
export type CorrectionSheet = z.infer<typeof CorrectionSheetReadSchema>;

export const CorrectionItemUpdateSchema = z.object({
  include: z.boolean().optional(),
  comment: z.string().nullable().optional(),
});
export type CorrectionItemUpdate = z.infer<typeof CorrectionItemUpdateSchema>;

export const CorrectionBulkSelectSchema = z.object({
  ids: z.array(z.string().uuid()),
  patch: CorrectionItemUpdateSchema,
});
export type CorrectionBulkSelect = z.infer<typeof CorrectionBulkSelectSchema>;

// --- Inbound sync (カイポケ → CareFlow) ------------------------------------

export const InboundEligibilitySchema = z.object({
  weekStart: z.string(),
  eligible: z.boolean(),
  lastAppliedAt: z.string().nullable(),
});
export type InboundEligibility = z.infer<typeof InboundEligibilitySchema>;

// 取り込み前スナップショット (PO 決定 2026-08-09: 「取り込み前に戻す」)
export const InboundSnapshotSchema = z.object({
  id: z.string().uuid(),
  weekStart: z.string(),
  kind: z.string(),
  visitsCount: z.number().int(),
  createdAt: z.string(),
  // この保存へ戻したことがあればその時刻 (週のコピーの「コピー前に戻す」を二度出さない)
  restoredAt: z.string().nullable().optional(),
  // 週のコピー直前の保存のみ: 'replace' | 'add_only' (足すだけの週は戻せない)
  copyMode: z.string().nullable().optional(),
});
export type InboundSnapshot = z.infer<typeof InboundSnapshotSchema>;

export const InboundSnapshotListSchema = z.object({
  snapshots: z.array(InboundSnapshotSchema),
  // 対象週に打刻があるか (= 復元は打刻ガードで止まる)
  hasCheckins: z.boolean().optional(),
});
export type InboundSnapshotList = z.infer<typeof InboundSnapshotListSchema>;

export const SnapshotRestoreResultSchema = z.object({
  wiped: z.number().int(),
  restored: z.number().int(),
  coursesRestored: z.number().int(),
  coursesRemoved: z.number().int(),
});
export type SnapshotRestoreResult = z.infer<typeof SnapshotRestoreResultSchema>;

export const DiffInboundRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
  weekStart: z.string().regex(/^\d{4}-\d{2}-\d{2}$/, 'YYYY-MM-DD で入力してください'),
});
export type DiffInboundRequest = z.infer<typeof DiffInboundRequestSchema>;

// BE は diff-local と同じ DiffAccepted レスポンスを返すため型を共有する。
export const DiffInboundAcceptedSchema = DiffAcceptedSchema;
export type DiffInboundAccepted = DiffAccepted;

export const ApplyInboundRequestSchema = z.object({
  sheetId: z.string().uuid(),
  dryRun: z.boolean().optional(),
  days: z.array(z.string().regex(/^\d{4}-\d{2}-\d{2}$/)).optional(),
});
export type ApplyInboundRequest = z.infer<typeof ApplyInboundRequestSchema>;

export const APPLY_INBOUND_OUTCOMES = [
  'cancelled',
  'updated',
  'added',
  'skipped',
  'failed',
] as const;

export const ApplyInboundResultItemSchema = z.object({
  itemId: z.string().uuid(),
  action: z.string(),
  outcome: z.enum(APPLY_INBOUND_OUTCOMES),
  detail: z.string().nullable().optional(),
  patientName: z.string().nullable().optional(),
  date: z.string().nullable().optional(),
});
export type ApplyInboundResultItem = z.infer<typeof ApplyInboundResultItemSchema>;

// ⛔ NG スタッフ衝突 1 件 (patient-ng-staff-design.md §9 Phase 3)。
// dry-run のみ BE が集計して返す (実適用時は常に空)。取込はブロックしない (カイポケが正)。
export const NgConflictSchema = z.object({
  patientId: z.string(),
  patientName: z.string().default(''),
  staffId: z.string(),
  staffName: z.string().default(''),
  date: z.string().default(''),
  weekday: z.number().int().nullable().optional(),
  courseCode: z.string().nullable().optional(),
});
export type NgConflict = z.infer<typeof NgConflictSchema>;

export const ApplyInboundResultSchema = z.object({
  jobId: z.string().uuid().nullable(),
  dryRun: z.boolean(),
  cancelled: z.number().int().default(0),
  updated: z.number().int().default(0),
  added: z.number().int().default(0),
  skipped: z.number().int().default(0),
  failed: z.number().int().default(0),
  results: z.array(ApplyInboundResultItemSchema).default([]),
  // ⛔ NG スタッフ衝突 (dry-run のみ・旧 BE は返さないため default [])
  ngConflicts: z.array(NgConflictSchema).default([]),
});
export type ApplyInboundResult = z.infer<typeof ApplyInboundResultSchema>;

// --- Credentials (カイポケ接続設定・admin専用) ---------------------------------

export const KaipokeCredentialsSchema = z.object({
  configured: z.boolean(),
  corpId: z.string().nullable(),
  userId: z.string().nullable(),
  updatedAt: z.string().nullable(),
});
export type KaipokeCredentials = z.infer<typeof KaipokeCredentialsSchema>;

export const SaveKaipokeCredentialsBodySchema = z.object({
  corpId: z.string().min(1, '法人IDを入力してください'),
  userId: z.string().min(1, 'ユーザーIDを入力してください'),
  password: z.string().min(1, 'パスワードを入力してください'),
});
export type SaveKaipokeCredentialsBody = z.infer<typeof SaveKaipokeCredentialsBodySchema>;

export const TestKaipokeCredentialsResultSchema = z.object({
  ok: z.boolean(),
  message: z.string(),
});
export type TestKaipokeCredentialsResult = z.infer<typeof TestKaipokeCredentialsResultSchema>;

// --- イベント取り込み (個別業務・kaipoke-event-inbound-design.md E-2) -------

// absorb = 同内容の手入力 (manual) / 固定展開 (fixed) 行を引き継ぐ (行は増えない・2026-09-16)
export const EVENTS_INBOUND_ACTIONS = ['add', 'update', 'absorb', 'delete'] as const;

export const EventsInboundChangeSchema = z.object({
  action: z.enum(EVENTS_INBOUND_ACTIONS),
  externalId: z.string(),
  staffId: z.string().uuid(),
  staffName: z.string().default(''),
  date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  start: z.string().regex(/^\d{2}:\d{2}$/),
  end: z.string().regex(/^\d{2}:\d{2}$/),
  title: z.string().default(''),
  isMemo: z.boolean().default(false),
  beforeStart: z.string().nullable().optional(),
  beforeEnd: z.string().nullable().optional(),
  beforeTitle: z.string().nullable().optional(),
});
export type EventsInboundChange = z.infer<typeof EventsInboundChangeSchema>;

export const EventsInboundUnmatchedSchema = z.object({
  staffName: z.string(),
  count: z.number().int(),
});
export type EventsInboundUnmatched = z.infer<typeof EventsInboundUnmatchedSchema>;

/** 取込イベント × 既存訪問の時間重なり (案A・隠さず警告)。 */
export const EventsInboundConflictSchema = z.object({
  staffName: z.string(),
  date: z.string(),
  eventTitle: z.string(),
  eventStart: z.string(),
  eventEnd: z.string(),
  patientName: z.string(),
  visitStart: z.string(),
  visitEnd: z.string(),
});
export type EventsInboundConflict = z.infer<typeof EventsInboundConflictSchema>;

export const EventsInboundPreviewSchema = z.object({
  weekStart: z.string(),
  weekEnd: z.string(),
  fetchedTotal: z.number().int().default(0),
  sundaySkipped: z.number().int().default(0),
  memoCount: z.number().int().default(0),
  adds: z.number().int().default(0),
  updates: z.number().int().default(0),
  deletes: z.number().int().default(0),
  absorbs: z.number().int().default(0),
  changes: z.array(EventsInboundChangeSchema).default([]),
  unmatched: z.array(EventsInboundUnmatchedSchema).default([]),
  // 月跨ぎ週で RPA の表示週に含まれなかった対象日 (追加/削除の判定対象外・2026-09-01)
  uncoveredDays: z.array(z.string()).default([]),
  conflicts: z.array(EventsInboundConflictSchema).default([]),
  // らく助で消して「カイポケから消す予定」のため戻さなかった件数 (2026-12-06)
  pendingKaipokeDeletes: z.number().int().default(0),
  // 「カイポケから消す」控えのうち、読めた日にカイポケで見当たらなかった件数 (書き換えない)
  kaipokeDeletesNotFound: z.number().int().default(0),
});
export type EventsInboundPreview = z.infer<typeof EventsInboundPreviewSchema>;

export const EventsInboundPreviewRequestSchema = z.object({
  weekStart: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
});
export type EventsInboundPreviewRequest = z.infer<typeof EventsInboundPreviewRequestSchema>;

/** 非同期プレビュー起動 (202) の応答。jobId で status をポーリングする。 */
export const EventsInboundStartSchema = z.object({
  jobId: z.string(),
  status: z.literal('running').default('running'),
});
export type EventsInboundStart = z.infer<typeof EventsInboundStartSchema>;

/** 非同期プレビューの進行状況。completed のとき preview が入る。 */
export const EventsInboundStatusSchema = z.object({
  status: z.enum(['running', 'completed', 'failed']),
  error: z.string().nullable().optional(),
  preview: EventsInboundPreviewSchema.nullable().optional(),
});
export type EventsInboundStatus = z.infer<typeof EventsInboundStatusSchema>;

/** イベント送信 (outbound・らく助→カイポケ・Phase 3) — プレビュー1行 */
export const EventsOutboundItemSchema = z.object({
  eventId: z.string().uuid(),
  staffId: z.string().uuid(),
  staffName: z.string(),
  date: z.string(),
  start: z.string(),
  end: z.string(),
  title: z.string(),
  isMemo: z.boolean().default(false),
  sendable: z.boolean(),
  reason: z.string().nullable().optional(),
});
export type EventsOutboundItem = z.infer<typeof EventsOutboundItemSchema>;

/**
 * カイポケから消す控えの 1 行 (docs/plans/kaipoke-event-delete-design-2026-12-06.md §3-3)。
 * status = pending (送る前) / failed (前に送れなかった)。
 */
export const EventsOutboundDeleteSchema = z.object({
  deleteId: z.string().uuid(),
  staffId: z.string().uuid(),
  staffName: z.string(),
  externalId: z.string(),
  date: z.string(),
  start: z.string(),
  end: z.string(),
  title: z.string(),
  status: z.string(),
  sendable: z.boolean(),
  /** 送れない理由 (送っている途中の控え)。 */
  reason: z.string().nullable().optional(),
  /** 送れる行に添える一言 (過ぎた日の予定です・PO 12/6)。 */
  note: z.string().nullable().optional(),
  lastReason: z.string().nullable().optional(),
  lastReasonLabel: z.string().nullable().optional(),
});
export type EventsOutboundDelete = z.infer<typeof EventsOutboundDeleteSchema>;

export const EventsOutboundPreviewSchema = z.object({
  weekStart: z.string(),
  weekEnd: z.string(),
  items: z.array(EventsOutboundItemSchema).default([]),
  sendableCount: z.number().int().default(0),
  deletes: z.array(EventsOutboundDeleteSchema).default([]),
  deleteSendableCount: z.number().int().default(0),
  /** 1 回に送る削除の上限 (PO 12/6: 3 件)。 */
  maxDeletesPerSend: z.number().int().default(3),
});
export type EventsOutboundPreview = z.infer<typeof EventsOutboundPreviewSchema>;

export const EventsOutboundStartSchema = z.object({
  jobId: z.string(),
  status: z.literal('running').default('running'),
  count: z.number().int(),
  deleteCount: z.number().int().default(0),
  /** 選んだ控えのうち、送っている途中のため今回は送らなかった件数 (古い BE は返さない)。 */
  deleteSkippedRunning: z.number().int().optional(),
});
export type EventsOutboundStart = z.infer<typeof EventsOutboundStartSchema>;

export const EventsOutboundStatusSchema = z.object({
  status: z.enum(['running', 'completed', 'failed']),
  error: z.string().nullable().optional(),
  summary: z.record(z.unknown()).nullable().optional(),
  results: z.array(z.record(z.unknown())).nullable().optional(),
  /**
   * カイポケから消す控えの結果。outcome = deleted / already_gone / failed /
   * not_returned (返りが無い = 消せていない扱い。控えは残り、次にまた出る)。
   */
  deleteResults: z
    .array(
      z.object({
        deleteId: z.string(),
        outcome: z.string(),
        reason: z.string().nullable().optional(),
        reasonLabel: z.string().nullable().optional(),
      }),
    )
    .nullable()
    .optional(),
});
export type EventsOutboundStatus = z.infer<typeof EventsOutboundStatusSchema>;

export const EventsInboundApplyRequestSchema = z.object({
  weekStart: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  dryRun: z.boolean().optional(),
  changes: z.array(EventsInboundChangeSchema),
});
export type EventsInboundApplyRequest = z.infer<typeof EventsInboundApplyRequestSchema>;

export const EVENTS_INBOUND_OUTCOMES = [
  'added',
  'updated',
  'absorbed',
  'deleted',
  'skipped',
  'failed',
] as const;

export const EventsInboundApplyItemSchema = z.object({
  action: z.string(),
  externalId: z.string(),
  staffName: z.string().default(''),
  date: z.string().default(''),
  title: z.string().default(''),
  outcome: z.enum(EVENTS_INBOUND_OUTCOMES),
  detail: z.string().nullable().optional(),
});
export type EventsInboundApplyItem = z.infer<typeof EventsInboundApplyItemSchema>;

/**
 * 取り込みで新しく出た無理・注意 (設計 schedule-feasibility-alerts-design-2026-11-01)。
 * 訪問 (smart-inbound-apply)・イベント (events-inbound-apply) の応答で共通。
 */
export const ImportFeasibilitySchema = z.object({
  ok: z.boolean(),
  hardCount: z.number().default(0),
  softCount: z.number().default(0),
  unassignedCount: z.number().default(0),
  items: z
    .array(
      z.object({
        tier: z.enum(['hard', 'soft']),
        kind: z.string(),
        day: z.string(),
        at: z.string(),
        staff: z.string(),
        patientName: z.string(),
        reason: z.string(),
        visitIds: z.array(z.string()).default([]),
      }),
    )
    .default([]),
  message: z.string().nullable().default(null),
});

export const EventsInboundApplyResultSchema = z.object({
  jobId: z.string().uuid().nullable(),
  dryRun: z.boolean(),
  added: z.number().int().default(0),
  updated: z.number().int().default(0),
  absorbed: z.number().int().default(0),
  deleted: z.number().int().default(0),
  skipped: z.number().int().default(0),
  failed: z.number().int().default(0),
  results: z.array(EventsInboundApplyItemSchema).default([]),
  conflicts: z.array(EventsInboundConflictSchema).default([]),
  /** 取り込みで新しく出た無理・注意。dry_run・古い BE では無い。 */
  feasibility: ImportFeasibilitySchema.nullable().optional(),
});
export type EventsInboundApplyResult = z.infer<typeof EventsInboundApplyResultSchema>;

// --- 置換取り込み (週白紙化→カイポケ全挿入・2026-07-26 PO確定) --------------

export const ReplaceInboundRequestSchema = z.object({
  weekStart: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  dryRun: z.boolean().optional(),
});
export type ReplaceInboundRequest = z.infer<typeof ReplaceInboundRequestSchema>;

export const ReplaceInboundSkipSchema = z.object({
  reason: z.string(),
  userName: z.string().default(''),
  staffName: z.string().default(''),
  date: z.string().default(''),
  start: z.string().default(''),
});
export type ReplaceInboundSkip = z.infer<typeof ReplaceInboundSkipSchema>;

export const ReplaceInboundTraineeSoloSchema = z.object({
  staffName: z.string(),
  count: z.number().int(),
});
export type ReplaceInboundTraineeSolo = z.infer<typeof ReplaceInboundTraineeSoloSchema>;

export const ReplaceInboundResultSchema = z.object({
  jobId: z.string().uuid().nullable(),
  weekStart: z.string(),
  weekEnd: z.string(),
  dryRun: z.boolean(),
  wiped: z.number().int().default(0),
  inserted: z.number().int().default(0),
  sundaySkipped: z.number().int().default(0),
  tempCourses: z.number().int().default(0),
  // コース担当をカイポケの現実へ付け替えた数 (臨時コース乱立の根治・2026-07-26)
  coursesReassigned: z.number().int().default(0),
  // 未使用テンプレートから新設したコース行の数 (例: 稲毛E)
  coursesCreated: z.number().int().default(0),
  skipped: z.array(ReplaceInboundSkipSchema).default([]),
  // ⚠新人の単独訪問 (取り込み済み・新人フラグ見直しの判断材料)
  traineeSolo: z.array(ReplaceInboundTraineeSoloSchema).default([]),
  // ⛔ NG スタッフ衝突 (dry-run のみ・旧 BE は返さないため default [])
  ngConflicts: z.array(NgConflictSchema).default([]),
});
export type ReplaceInboundResult = z.infer<typeof ReplaceInboundResultSchema>;

// --- smart-inbound (日単位ハイブリッド自動判別・2026-07-26 PO確定) -----------

/**
 * らく助で調整した訪問のうち、カイポケの内容に合わせて置き換わるもの (BP-6)。
 * BE は snake_case (`visit_id` など) で返す。camelCase でも受けられるよう両方読む。
 */
export const RakusukeAdjustedReplacedSchema = z
  .object({
    visit_id: z.string().optional(),
    visitId: z.string().optional(),
    date: z.string().default(''),
    start_time: z.string().optional(),
    startTime: z.string().optional(),
    patient_label: z.string().optional(),
    patientLabel: z.string().optional(),
    change: z.string().default(''),
  })
  .transform((v) => ({
    visitId: v.visitId ?? v.visit_id ?? '',
    date: v.date,
    startTime: v.startTime ?? v.start_time ?? '',
    patientLabel: v.patientLabel ?? v.patient_label ?? '',
    change: v.change,
  }));
export type RakusukeAdjustedReplaced = z.infer<typeof RakusukeAdjustedReplacedSchema>;

/** 職員が保存した CSV から作ったプレビューの出どころ (RPA で読んだときは無い)。 */
export const ManualCsvSchema = z.object({
  previewJobId: z.string().uuid(),
  months: z
    .array(
      z.object({
        month: z.string(),
        rows: z.number().int(),
        /** ファイルを保存した時刻 (ブラウザの申告)。分からなければ null。 */
        savedAt: z.string().nullable().optional(),
      }),
    )
    .default([]),
  weekRows: z.number().int().default(0),
  /** 大きく減る・ほかの月らしい・古いなど。あれば人が確かめてから取り込む。 */
  warnings: z.array(z.object({ key: z.string(), message: z.string() })).default([]),
});
export type ManualCsv = z.infer<typeof ManualCsvSchema>;

export const SmartInboundPreviewSchema = z
  .object({
    weekStart: z.string(),
    weekEnd: z.string(),
    /** 打刻実績のある日 (差分モード担当・行を残して直す) */
    protectedDays: z.array(z.string()).default([]),
    /** 打刻の無い日 (置換モード担当・白紙化して書き直す) */
    replaceDays: z.array(z.string()).default([]),
    sheetId: z.string().uuid().nullable(),
    diffSummary: z.record(z.string(), z.number()).default({}),
    replace: ReplaceInboundResultSchema.nullable(),
    rakusuke_adjusted_replaced: z.array(RakusukeAdjustedReplacedSchema).optional(),
    rakusukeAdjustedReplaced: z.array(RakusukeAdjustedReplacedSchema).optional(),
    manualCsv: ManualCsvSchema.nullable().optional(),
  })
  .transform(({ rakusuke_adjusted_replaced, rakusukeAdjustedReplaced, ...rest }) => ({
    ...rest,
    rakusukeAdjustedReplaced: rakusukeAdjustedReplaced ?? rakusuke_adjusted_replaced ?? [],
  }));
export type SmartInboundPreview = z.infer<typeof SmartInboundPreviewSchema>;

/**
 * 統合プレビューのバックグラウンド実行の状況 (smart-preview-async-2026-10-01)。
 * completed のとき preview に同期版と同じ SmartInboundPreview が入る。
 */
export const SmartInboundPreviewStatusSchema = z.object({
  jobId: z.string().uuid(),
  weekStart: z.string(),
  status: z.enum(['running', 'completed', 'failed']),
  error: z.string().nullable().optional(),
  preview: SmartInboundPreviewSchema.nullable().optional(),
  /** completed のときの完了時刻 (「HH:MM に読み込んだ結果です」に使う) */
  completedAt: z.string().nullable().optional(),
});
export type SmartInboundPreviewStatus = z.infer<typeof SmartInboundPreviewStatusSchema>;

export const SmartInboundApplyRequestSchema = z.object({
  weekStart: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  sheetId: z.string().uuid().nullable(),
  dryRun: z.boolean().optional(),
  /** 保存した CSV から取り込むときだけ (プレビューの manualCsv.previewJobId)。 */
  previewJobId: z.string().uuid().optional(),
  /** 大きく減ると分かったうえで取り込む。 */
  confirmShrink: z.boolean().optional(),
});
export type SmartInboundApplyRequest = z.infer<typeof SmartInboundApplyRequestSchema>;

export const SmartInboundApplyResultSchema = z.object({
  weekStart: z.string(),
  protectedDays: z.array(z.string()).default([]),
  replaceDays: z.array(z.string()).default([]),
  dryRun: z.boolean(),
  diff: ApplyInboundResultSchema.nullable(),
  replace: ReplaceInboundResultSchema.nullable(),
  /**
   * 取り込みで新しく出た無理・注意 (設計 schedule-feasibility-alerts-design-2026-11-01)。
   * dry_run・古い BE では無い。
   */
  feasibility: ImportFeasibilitySchema.nullable().optional(),
});
export type SmartInboundApplyResult = z.infer<typeof SmartInboundApplyResultSchema>;

// --- 予実比較レポート (月) — カイポケの予定 × 実績 --------------------------
//
// RPA で当月の実績 CSV を取得し、らく助の予定と突合する (op = 'plan-actual-compare')。
// BE は章立て・区分を増やす可能性があるため、スキーマは全面的に寛容にする:
//   - 件数キーは全て任意 + `.catch(0)` (欠落・型違いでも画面を落とさない)
//   - `.passthrough()` で未知のキーを捨てない (後から増えた区分も素通しする)

/** 突合区分の表示順 (BE の `counts` キーと同じ文字列)。 */
export const PLAN_ACTUAL_COUNT_KEYS = [
  '一致',
  '時刻ズレ',
  '担当違い',
  '相違',
  '予定のみ',
  '実績のみ',
  '重複',
] as const;
export type PlanActualCountKey = (typeof PLAN_ACTUAL_COUNT_KEYS)[number];

/** 件数 1 個ぶん: 数値でなければ 0、欠けていれば undefined。 */
const planActualCount = z.number().catch(0).optional();

export const PlanActualCountsSchema = z
  .object({
    一致: planActualCount,
    時刻ズレ: planActualCount,
    担当違い: planActualCount,
    相違: planActualCount,
    予定のみ: planActualCount,
    実績のみ: planActualCount,
    重複: planActualCount,
    /** 職員名1 があるのに職種が空の行 (カイポケ画面の赤い「未」)。区分ではなく内数。 */
    職種未設定: planActualCount,
    /** 同じ担当が同じ日に別々の時刻で複数行 (二重登録の疑い)。区分ではなく内数。 */
    同日複数: planActualCount,
    /** 突合から外したイベント行 (訪問ではないので区分に混ぜない)。 */
    events_skipped: planActualCount,
  })
  .passthrough();
export type PlanActualCounts = z.infer<typeof PlanActualCountsSchema>;

/** スタッフ 1 名ぶんの内訳。件数は `counts` の中 (BE 契約)。 */
export const PlanActualByStaffSchema = z
  .object({
    staff: z.string().catch(''),
    counts: PlanActualCountsSchema.default({}).catch({}),
    duplicates: z.number().catch(0).optional(),
    /** 職種未設定 / 同日複数 の内数 (重複と同じ扱い・BE が古ければ欠ける)。 */
    untyped: z.number().catch(0).optional(),
    multi_same_day: z.number().catch(0).optional(),
    total: z.number().catch(0).optional(),
  })
  .passthrough();
export type PlanActualByStaff = z.infer<typeof PlanActualByStaffSchema>;

/**
 * ジョブの `result_summary` / レポート API (format=json) の中身。
 * 失敗したジョブは `error` に理由が入る (counts は空)。
 */
export const PlanActualSummarySchema = z
  .object({
    month: z.string().catch(''),
    plan_rows: z.number().catch(0).optional(),
    actual_rows: z.number().catch(0).optional(),
    counts: PlanActualCountsSchema.default({}).catch({}),
    by_staff: z.array(PlanActualByStaffSchema).default([]).catch([]),
    error: z.string().nullish(),
  })
  .passthrough();
export type PlanActualSummary = z.infer<typeof PlanActualSummarySchema>;

export const PlanActualCompareRequestSchema = z.object({
  month: z.string().regex(/^\d{4}-\d{2}$/, 'YYYY-MM で入力してください'),
});
export type PlanActualCompareRequest = z.infer<typeof PlanActualCompareRequestSchema>;

// --- 実績だけ時刻が変わった訪問 (inbound-actual-gap-design-2026-12-07) -------------

export const ActualGapSchema = z.object({
  visitId: z.string(),
  visitDate: z.string(),
  patientName: z.string(),
  staffName: z.string(),
  planStart: z.string(),
  planEnd: z.string(),
  actualStart: z.string(),
  actualEnd: z.string(),
});
export type ActualGap = z.infer<typeof ActualGapSchema>;

const ActualGapOverlapSchema = z.object({
  visitId: z.string(),
  staffName: z.string(),
  otherPatientName: z.string(),
  otherStart: z.string(),
  otherEnd: z.string(),
});
export type ActualGapOverlap = z.infer<typeof ActualGapOverlapSchema>;

/**
 * 前に実績に合わせたが、確かめ (/check) で合わせ直さなかったずれと理由
 * (checked_in・no_longer_gap・not_planned・not_found)。
 */
const ActualGapReapplySkippedSchema = ActualGapSchema.extend({
  reason: z.string().default('checked_in'),
});
export type ActualGapReapplySkipped = z.infer<typeof ActualGapReapplySkippedSchema>;

export const ActualGapsSchema = z.object({
  weekStart: z.string(),
  /** false = 実績を読めなかった・まだ無い (message に理由) */
  checked: z.boolean(),
  message: z.string().nullable().optional(),
  /** 実績を読んだ月 (YYYY-MM)。GET・合わせる・予定のままにするへそのまま渡す */
  months: z.array(z.string()).default([]),
  gaps: z.array(ActualGapSchema).default([]),
  /** 時刻ズレだが、らく助の訪問が 1 件に決まらなかった数 */
  unmatched: z.number().default(0),
  checkedIn: z.number().default(0),
  alreadyAligned: z.number().default(0),
  /** 「予定のままにする」と答えてあるので出さなかった数 (§8) */
  keptPlanCount: z.number().default(0),
  /** 前に実績に合わせたのに予定の時刻に戻っていたので、/check がもう一度合わせた数と中身 */
  reappliedCount: z.number().default(0),
  reapplied: z.array(ActualGapSchema).default([]),
  /** 前に実績に合わせたが、合わせ直さなかったずれ (理由つき) */
  reapplySkipped: z.array(ActualGapReapplySkippedSchema).default([]),
  overlaps: z.array(ActualGapOverlapSchema).default([]),
});
export type ActualGaps = z.infer<typeof ActualGapsSchema>;

export const ActualGapsAlignResultSchema = z.object({
  aligned: z.array(z.string()).default([]),
  skipped: z.array(z.object({ visitId: z.string(), reason: z.string() })).default([]),
  overlaps: z.array(ActualGapOverlapSchema).default([]),
});
export type ActualGapsAlignResult = z.infer<typeof ActualGapsAlignResultSchema>;

/** ［予定のままにする］を覚えた結果 (訪問もカイポケも変えない)。 */
export const ActualGapsKeepPlanResultSchema = z.object({
  kept: z.array(z.string()).default([]),
  skipped: z.array(z.object({ visitId: z.string(), reason: z.string() })).default([]),
});
export type ActualGapsKeepPlanResult = z.infer<typeof ActualGapsKeepPlanResultSchema>;
