/**
 * 「今週の運転席」(Phase E) の zod スキーマ — 契約書 `docs/plans/week-cockpit-design.md` §2。
 *
 * 対応 API:
 *   POST /api/v1/schedule/v2/substitute-candidates            (§2-1 BE-1)
 *   POST /api/v1/schedule/v2/visit-cancel-week                (§2-2 BE-3)
 *   POST /api/v1/staff/{staff_id}/events/{event_id}/cancel-week (§2-3 BE-3)
 *   POST /api/v1/integrations/unsent-summary                  (§2-4 BE-2)
 *   POST /api/v1/integrations/correction-sheets/{id}/reverse   (§2-5 BE-2)
 *
 * BE のフィールドは snake_case (既存 `lib/schemas/integration.ts` の
 * CorrectionItemRead と同じ流儀) で、そのまま写している。
 */
import { z } from 'zod';

import { CorrectionItemReadSchema } from '@/lib/schemas/integration';
import { sendCheckSchema } from '@/lib/schemas/sendCheck';
import { eventReadSchema } from '@/lib/schemas/staff-events';

const isoDateSchema = z.string().regex(/^\d{4}-\d{2}-\d{2}$/, '日付は YYYY-MM-DD 形式です');
const hhmmSchema = z.string().regex(/^\d{2}:\d{2}(:\d{2})?$/, '時刻は HH:MM 形式です');

// ───────────────────────────────────────────────────────────────────────────
// §2-1 代替候補 (急な休みの付け替え)
// ───────────────────────────────────────────────────────────────────────────

/** 候補が ◎/△/× になった理由コード (契約書 §2-1)。 */
export const SUBSTITUTE_REASON_CODES = [
  'off',
  'ng_staff',
  'gender',
  'trainee',
  'office',
  'event_overlap',
  'time_overlap',
  'not_working_day',
  // 同行 (メンター) で拘束されている (2026-08-22 レビュー追補・BE と同期)。
  'accompaniment',
] as const;
export type SubstituteReasonCode = (typeof SUBSTITUTE_REASON_CODES)[number];

/** 未知コードでも落とさない (BE 先行追加への寛容パース)。 */
export const substituteReasonSchema = z.object({
  code: z.string(),
  message: z.string(),
  visit_id: z.string().uuid().nullable().optional(),
});
export type SubstituteReason = z.infer<typeof substituteReasonSchema>;

/** ◎=ok / △=warn / ×=ng。 */
export const SUBSTITUTE_STATUS_VALUES = ['ok', 'warn', 'ng'] as const;
export const substituteStatusSchema = z.enum(SUBSTITUTE_STATUS_VALUES);
export type SubstituteStatus = z.infer<typeof substituteStatusSchema>;

/** 状態 → 盤面表示の記号 (モックの `.g` バッジと同じ)。 */
export const SUBSTITUTE_STATUS_MARK: Record<SubstituteStatus, string> = {
  ok: '◎',
  warn: '△',
  ng: '×',
};

export const substituteCandidateSchema = z.object({
  staff_id: z.string().uuid(),
  name: z.string(),
  // 契約は male|female|null。BE は str|None のため寛容に受ける (表示に使わない)。
  sex: z.string().nullable().optional(),
  office_name: z.string().nullable().optional(),
  status: substituteStatusSchema,
  reasons: z.array(substituteReasonSchema).default([]),
  /** 高いほど推奨 (継続性+/移動-/負荷-)。 */
  score: z.number(),
  /** その日の既存訪問数。 */
  load_today: z.number().int(),
});
export type SubstituteCandidate = z.infer<typeof substituteCandidateSchema>;

export const substituteGroupVisitSchema = z.object({
  visit_id: z.string().uuid(),
  patient_id: z.string().uuid(),
  patient_name: z.string(),
  start_time: hhmmSchema,
  end_time: hhmmSchema,
  /**
   * 訪問の状態。付替の対象になるのは planned だけ (BE staff-off-week と同じ規則)
   * なので、件数表示・青ピン判定も planned で数えて **対象集合を一致させる**。
   * 旧 BE (status 未返却) 互換のため既定は 'planned'。
   */
  status: z.string().default('planned').catch('planned'),
});
export type SubstituteGroupVisit = z.infer<typeof substituteGroupVisitSchema>;

/** course ごとの束 (course_id=null は臨時/未所属をまとめたもの)。 */
export const substituteGroupSchema = z.object({
  course_id: z.string().uuid().nullable(),
  course_label: z.string(),
  visits: z.array(substituteGroupVisitSchema).default([]),
  candidates: z.array(substituteCandidateSchema).default([]),
});
export type SubstituteGroup = z.infer<typeof substituteGroupSchema>;

export const substituteCandidatesRequestSchema = z.object({
  staff_id: z.string().uuid(),
  date: isoDateSchema,
  course_id: z.string().uuid().nullable().optional(),
});
export type SubstituteCandidatesRequest = z.input<typeof substituteCandidatesRequestSchema>;

export const substituteCandidatesReadSchema = z.object({
  absent_staff: z.object({ id: z.string().uuid(), name: z.string() }),
  date: isoDateSchema,
  /** 0=月 .. 5=土。 */
  weekday: z.number().int().min(0).max(6),
  groups: z.array(substituteGroupSchema).default([]),
  warnings: z.array(z.string()).default([]),
});
export type SubstituteCandidatesRead = z.infer<typeof substituteCandidatesReadSchema>;

// ───────────────────────────────────────────────────────────────────────────
// 「担当なし」からの投入提案 (Phase 2-B/2-C) — POST /schedule/v2/assign-candidates
//
// 設計 `docs/plans/unassigned-suggestions-design.md` §2。急休 (substitute) の
// **逆操作** = 時刻は固定のまま「入れる人」を探す。判定ロジックは
// `substitute_candidates` と同じ単一ソースで、対象集合の作り方だけが違う。
//
//   course_id  … その日のそのコースの planned 訪問すべて (BE 互換・FE は未使用)
//   course_ids … 複数コースをまとめて 1 リクエストで (ツールバーの「◎ 提案を見る」)
//   visit_ids  … 指定した訪問だけ (コース提案 2-B / 患者1人の提案 2-C)
//
// FE のコース提案が `course_id` ではなく `visit_ids` を送るのは、
// 「（担当なし）行にある訪問」だけを評価・付け替えたいから。コースには既に
// 担当の付いた訪問が混ざっていることがあり (取込由来・個別付替の残り)、
// `course_id` だと**盤面に見えている束と評価対象がズレる**。
//
// 3 つは**排他** (2 つ以上を同時に渡すと BE は 422)。FE 側でも zod で弾いて、
// 誤った組み立てをネットワークまで持って行かない。
//
// レスポンスは substitute-candidates と同形 + `whole_ok_staff_ids`
// (= 全訪問 ◎ の交差 = 対象を丸ごと引き受けられる人) + `whole_ok_by_course`
// (= コース単位の内訳・course_ids のときのバッジの件数はこちらを使う)。
// 担当なしの訪問には「抜ける人」が居ないので `absent_staff` は null になる。
// ───────────────────────────────────────────────────────────────────────────

/** 空配列は「指定なし」として畳む (排他判定を `!= null` だけで書けるように)。 */
const optionalUuidList = z
  .array(z.string().uuid())
  .nullable()
  .optional()
  .transform((v) => (v != null && v.length > 0 ? v : undefined));

export const assignCandidatesRequestSchema = z
  .object({
    date: isoDateSchema,
    course_id: z.string().uuid().nullable().optional(),
    course_ids: optionalUuidList,
    visit_ids: optionalUuidList,
  })
  .refine(
    (v) => [v.course_id, v.course_ids, v.visit_ids].filter((x) => x != null).length === 1,
    'course_id / course_ids / visit_ids のいずれか 1 つだけを指定してください',
  );
export type AssignCandidatesRequest = z.input<typeof assignCandidatesRequestSchema>;

export const assignCandidatesReadSchema = substituteCandidatesReadSchema.extend({
  /** 担当なしの訪問が対象のときは「抜ける人」が居ない = null。 */
  absent_staff: z
    .object({ id: z.string().uuid(), name: z.string() })
    .nullable()
    .optional()
    .default(null),
  /** 対象全体で全訪問 ◎ の交差 (単一コース / 訪問指定のときに使う)。 */
  whole_ok_staff_ids: z.array(z.string().uuid()).default([]),
  /** course_id → そのコースを丸ごと引き受けられる人 (course_ids のときの内訳)。 */
  whole_ok_by_course: z.record(z.string(), z.array(z.string().uuid())).default({}),
});
export type AssignCandidatesRead = z.infer<typeof assignCandidatesReadSchema>;

// ───────────────────────────────────────────────────────────────────────────
// 🛌 休みにする (PO 決定 2026-08-23) — POST /schedule/v2/staff-off-week
//
// 休みの登録 + その日の担当 (訪問 / コース) の引き受けを **1 リクエスト**で行う。
// 旧実装は ①overrides → ②visit-assign を訪問ごとに呼ぶ 2 段階で、①が op_log の
// 対象外だったため「戻る」で②だけ戻り **休みだけ残る** 事故が起きていた。
// ───────────────────────────────────────────────────────────────────────────

export const staffOffWeekRequestSchema = z.object({
  staff_id: z.string().uuid(),
  date: isoDateSchema,
  /** 引き受け先。null = その日の予定を「担当なし」へ戻す。 */
  to_staff_id: z.string().uuid().nullable(),
  /** NG/性別 422 を確認ダイアログで通したときだけ true で再送。 */
  acknowledge_constraint_warnings: z.boolean().optional(),
  /** Wave U-3: 1 ユーザー操作 = 1 UUID (省略時は BE が採番)。 */
  op_group_id: z.string().uuid().nullish(),
});
export type StaffOffWeekRequest = z.input<typeof staffOffWeekRequestSchema>;

export const staffOffWeekResponseSchema = z.object({
  override_id: z.string().uuid(),
  moved_visit_ids: z.array(z.string().uuid()).default([]),
  moved_course_ids: z.array(z.string().uuid()).default([]),
  /** 打刻済み・完了・取消済みのため据え置いた訪問 (担当はそのまま)。 */
  skipped_visit_ids: z.array(z.string().uuid()).default([]),
  to_staff_id: z.string().uuid().nullable(),
  op_group_id: z.string().uuid(),
});
export type StaffOffWeekResponse = z.infer<typeof staffOffWeekResponseSchema>;

// ───────────────────────────────────────────────────────────────────────────
// §2-2 今週だけ取消 (訪問)
// ───────────────────────────────────────────────────────────────────────────

export const visitCancelWeekRequestSchema = z.object({
  visit_id: z.string().uuid(),
  /** true=planned→cancelled / false=cancelled→planned。 */
  cancel: z.boolean(),
  reason: z.string().max(200).nullable().optional(),
  /** Wave U-3: 1 ユーザー操作 = 1 UUID (ツールバー「戻る」で 1 手として扱う)。 */
  op_group_id: z.string().uuid().nullish(),
});
export type VisitCancelWeekRequest = z.input<typeof visitCancelWeekRequestSchema>;

/**
 * res=VisitRead。運転席が読むのは最小限のため寛容に受ける
 * (BE の VisitRead は項目が多く、増減で FE を壊さない)。
 */
export const visitCancelWeekResponseSchema = z
  .object({
    id: z.string().uuid(),
    status: z.string(),
  })
  .passthrough();
export type VisitCancelWeekResponse = z.infer<typeof visitCancelWeekResponseSchema>;

// ───────────────────────────────────────────────────────────────────────────
// この訪問だけカイポケのサービス内容に合わせる
// (kaipoke-service-content-design.md §2 / mig 0078)
// ───────────────────────────────────────────────────────────────────────────

/**
 * カイポケの新規登録ダイアログで選べる 4 通り (患者の区分 × 職員1の資格)。
 * 通常はマスタから自動で決まるので、ここは **例外的に 1 件だけ合わせる**
 * ときの選択肢。合致しない値は自由入力で入れる (確認ダイアログを挟む)。
 *
 * **単一ソースは BE** — `backend/app/services/kaipoke/csv_builder.py` の
 * `SERVICE_CONTENT_PRESETS` をこの並びのまま写している。区分や資格の語を
 * 変えるときは必ず両方を直すこと (片方だけだと「画面には出るが BE の
 * 想定に無い値」ができ、突合で永久に差分が残る)。
 */
export const KAIPOKE_SERVICE_CONTENT_PRESETS = [
  '精神基本療養費Ⅰ・正看',
  '精神基本療養費Ⅰ・准看',
  '基本療養費Ⅰ・正看',
  '基本療養費Ⅰ・准看',
] as const;

export const visitServiceOverrideRequestSchema = z
  .object({
    /** 盤面のカードから直接指定する経路。 */
    visit_id: z.string().uuid().nullish(),
    /** 同期バーの差分行 (CorrectionSheetItem) から指定する経路。BE が visit を解決する。 */
    item_id: z.string().uuid().nullish(),
    /** null / 空文字 = 解除 (自動判定へ戻す)。 */
    service_content: z.string().max(64).nullable(),
    /** Wave U-3: 1 ユーザー操作 = 1 UUID (ツールバー「戻る」で 1 手として扱う)。 */
    op_group_id: z.string().uuid().nullish(),
  })
  .refine((v) => (v.visit_id == null) !== (v.item_id == null), {
    message: 'visit_id か item_id のどちらか一方を指定してください',
  });
export type VisitServiceOverrideRequest = z.input<typeof visitServiceOverrideRequestSchema>;

/** res=VisitRead。運転席が読むのは最小限のため寛容に受ける (cancel-week と同流儀)。 */
export const visitServiceOverrideResponseSchema = z
  .object({
    id: z.string().uuid(),
    kaipoke_service_override: z.string().nullable().default(null),
  })
  .passthrough();
export type VisitServiceOverrideResponse = z.infer<typeof visitServiceOverrideResponseSchema>;

// ───────────────────────────────────────────────────────────────────────────
// §2-3 固定イベントを今週だけ外す (staff_events.cancelled_at)
// ───────────────────────────────────────────────────────────────────────────

/**
 * EventRead 拡張 (BE `schemas/staff_events.py:EventRead` と同期):
 * `cancelled_at`(今週だけ除外) / `source`(manual|fixed|kaipoke) / `external_id`。
 */
export const cockpitEventReadSchema = eventReadSchema.extend({
  /** 非 null = 今週だけ外されている (行は残るので展開で再生成されない)。 */
  cancelled_at: z.string().nullable().optional(),
  /**
   * 出所。'fixed' = 固定イベント(朝会など・型由来)で「全員（固定）」帯が絞り込む。
   * 旧 BE 互換の既定は 'manual' (DB の default と同じ)。
   */
  source: z.string().default('manual'),
  /**
   * カイポケ個別業務の複合キー ("{業務ID}:{職員内部ID}:{YYYY-MM-DD}") /
   * 固定イベント展開キー ("{default_id}:{YYYY-MM-DD}")。未同期は null。
   */
  external_id: z.string().nullable().optional(),
});
export type CockpitEventRead = z.infer<typeof cockpitEventReadSchema>;

export const eventCancelWeekRequestSchema = z.object({
  staff_id: z.string().uuid(),
  event_id: z.string().uuid(),
  cancel: z.boolean(),
});
export type EventCancelWeekRequest = z.input<typeof eventCancelWeekRequestSchema>;

// ───────────────────────────────────────────────────────────────────────────
// §2-4 ●未送信サマリ (RPA を呼ばない・保存済み CSV との差分)
// ───────────────────────────────────────────────────────────────────────────

/**
 * CorrectionItemRead + `date_iso`(当週の実日付) + `rpa_unsupported`。
 *
 * `rpa_unsupported` = らく助では作れるが RPA がカイポケへ正しく登録できない行
 * (S3 完了まで・kaipoke-service-content-design.md §3)。**判定は BE が持つ** ―
 * FE がサービス内容の文字列を自前で見ると、S3 で門を開けたときに片方だけ
 * 古いルールで止め続ける。旧 BE 応答では欠けるので既定 false。
 */
export const cockpitCorrectionItemSchema = CorrectionItemReadSchema.extend({
  date_iso: z.string().nullable().optional(),
  rpa_unsupported: z.boolean().default(false),
  /** 担当なし (職員1が空/'-') = カイポケへ送れない行。BE 判定・旧応答では既定 false。 */
  unassigned: z.boolean().default(false),
});
export type CockpitCorrectionItem = z.infer<typeof cockpitCorrectionItemSchema>;

export const unsentEventSchema = z.object({
  id: z.string().uuid(),
  staff_id: z.string().uuid(),
  staff_name: z.string(),
  date: isoDateSchema,
  start_time: hhmmSchema,
  end_time: hhmmSchema,
  title: z.string(),
  /** add=カイポケへ登録 / delete=カイポケから削除。 */
  kind: z.enum(['add', 'delete']),
});
export type UnsentEvent = z.infer<typeof unsentEventSchema>;

/**
 * 非稼働患者ごとの取消まとめ (患者ステータス連動 Phase 3・design 2026-09-09 §3-5)。
 * ●未送信を「◯◯様 入院中の取消 N 件」の 1 行に束ねて見せるために BE が返す。
 */
export const unsentInactiveGroupSchema = z.object({
  /** 要素ごとに寛容にする (1 件の型崩れでグループ全体を捨てないため)。 */
  patient_id: z.string().catch(''),
  patient_name: z.string().catch(''),
  /** 生のステータス値 ('admitted' 等)。表示は `status_label` / ラベル関数を使う。 */
  status: z.string().nullish().catch(null),
  /** BE が付ける表示ラベル (「入院中」)。欠けたら FE 側でラベルを引き直す。 */
  status_label: z.string().nullish().catch(null),
  /** 取消の総件数 (過去日を含む)。 */
  count: z.number().int().catch(0),
  /**
   * そのうち **送信できる** 件数 (明日以降)。過去日は実績保護で送れないため
   * `count` と食い違うことがある。旧 BE 応答では欠けるので既定 0。
   */
  sendable_count: z.number().int().catch(0),
});
export type UnsentInactiveGroup = z.infer<typeof unsentInactiveGroupSchema>;

export const unsentSnapshotSchema = z.object({
  fetched_at: z.string().nullable(),
  month: z.string(),
  row_count: z.number().int(),
});
export type UnsentSnapshot = z.infer<typeof unsentSnapshotSchema>;

export const unsentSummaryRequestSchema = z.object({
  week_start: isoDateSchema,
});
export type UnsentSummaryRequest = z.input<typeof unsentSummaryRequestSchema>;

export const unsentSummaryReadSchema = z.object({
  week_start: isoDateSchema,
  /** null = 保存済み CSV が無い → 「🔄突合でカイポケ現況を取得してください」。 */
  snapshot: unsentSnapshotSchema.nullable(),
  /** 生成した outbound シート (direction='outbound', origin='cached')。 */
  sheet_id: z.string().uuid().nullable(),
  items: z.array(cockpitCorrectionItemSchema).default([]),
  events: z.array(unsentEventSchema).default([]),
  sendable_count: z.number().int(),
  /** 当日以前 = 実績保護のため送信対象外。 */
  past_count: z.number().int(),
  /**
   * RPA 未対応 (准看/一般) で送れない件数。**過去日とは二重に数えない**ので
   * `sendable = items+events - past_count - rpa_unsupported_count` が成立する。
   * 旧 BE 応答では欠けるので既定 0。
   */
  rpa_unsupported_count: z.number().int().default(0),
  /**
   * 担当なしで送れない件数。past / rpa_unsupported とも二重に数えないので
   * `sendable = items+events - past_count - rpa_unsupported_count - unassigned_count`。
   * 旧 BE 応答では欠けるので既定 0。
   */
  unassigned_count: z.number().int().default(0),
  /** 登録の抜けなど (items[].blocked_code) で送れない件数。上のどれとも二重に数えない。 */
  incomplete_count: z.number().int().catch(0),
  /** 送る前の確認 (送れない予定・確かめてほしいこと)。旧 BE 応答では空。 */
  send_check: sendCheckSchema,
  /**
   * 非稼働患者ごとの取消まとめ (§3-5)。旧 BE 応答では欠けるので既定 []。
   * 「◯◯様 入院中の取消 N 件」の 1 行に束ねて出す。
   */
  inactive_groups: z.array(unsentInactiveGroupSchema).catch(() => []),
  /**
   * 非稼働患者の予定が **まだ残っている** 件数 (取消漏れ = 不整合)。
   * 0 でない間は「要確認」の警告を出す。旧 BE 応答では欠けるので既定 0。
   */
  inactive_residue: z.number().int().catch(0),
  /**
   * らく助で消して「カイポケから消す」控え (まだ消す) のこの週の件数
   * (kaipoke-event-delete-design §3-3)。帯からは送らず、［カイポケへ送る］の窓で送る。
   * events / sendable_count には入らない。旧 BE 応答では欠けるので既定 0。
   */
  pending_delete_count: z.number().int().catch(0),
});
export type UnsentSummaryRead = z.infer<typeof unsentSummaryReadSchema>;

// ───────────────────────────────────────────────────────────────────────────
// §2-5 ⇧上書き (inbound シートを反転して outbound シートを作る)
// ───────────────────────────────────────────────────────────────────────────

export const reverseSheetRequestSchema = z.object({
  sheet_id: z.string().uuid(),
});
export type ReverseSheetRequest = z.input<typeof reverseSheetRequestSchema>;

export const reverseSheetResponseSchema = z.object({
  sheet_id: z.string().uuid(),
  item_count: z.number().int(),
});
export type ReverseSheetResponse = z.infer<typeof reverseSheetResponseSchema>;
