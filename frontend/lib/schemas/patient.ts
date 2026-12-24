/**
 * Patient zod schemas — mirrors backend `app/schemas/v2/patient.py`
 * (PatientV2Base / PatientV2Create / PatientV2Update / PatientV2Read).
 *
 * v2 (W1-BE1 / §4.1): backend は §4.1 の 16 項目のみ受け付ける。
 * 削除済み (v2 schema に含めない):
 *   age / ng_time_start / ng_time_end / required_staff_count / area /
 *   ng_staff_ids / preferred_staff_ids / specified_type / continuous_request /
 *   weekday_priority。
 *
 * 値域:
 *   sex             ∈ male | female | unknown
 *   status          ∈ active | suspended | admitted | pending | cancelled
 *   insurance       ∈ medical | care
 *   sex_restriction ∈ female_only | male_only | null
 *
 * 追加 (§3.4):
 *   - special_weekly_pattern (JSONB)
 *   - special_week_active (適用週リスト [{iso_year, iso_week}, ...])
 *
 * Notes
 * ─────
 * - backend は ``extra="ignore"`` なので未知フィールドは黙殺されるが、
 *   送信側 (frontend) でも一致させて送信ペイロードを軽くする。
 * - 旧 v1 値 (例: ``男性`` / ``女性`` / ``医療保険``) が DB に残っている前提で
 *   ``patientReadToFormValues`` で v2 値に正規化する。
 * - `weekly_pattern` / `special_weekly_pattern` は JSONB (dict)。フォームは
 *   `WeeklyPatternEditor` (W3-C) で構造化。
 */
import { z } from 'zod';

// ---------------------------------------------------------------------------
// Enum 定義 (backend `app/schemas/v2/patient.py` と完全一致)
// ---------------------------------------------------------------------------

export const SEX_OPTIONS = ['male', 'female', 'unknown'] as const;
export const INSURANCE_OPTIONS = ['medical', 'care'] as const;
/**
 * 訪問看護区分 (kaipoke-service-content-design.md §1-1)。
 * psychiatric = 精神科 (既定) / general = 一般。保険区分 (医療/介護) とは別軸で、
 * カイポケ「サービス内容」のベース (精神基本療養費Ⅰ / 基本療養費Ⅰ) を決める。
 */
export const VISIT_CATEGORY_OPTIONS = ['psychiatric', 'general'] as const;
export const SEX_RESTRICTION_OPTIONS = ['female_only', 'male_only'] as const;
export const STATUS_OPTIONS = ['active', 'suspended', 'admitted', 'pending', 'cancelled'] as const;

export const sexEnum = z.enum(SEX_OPTIONS);
export const insuranceEnum = z.enum(INSURANCE_OPTIONS);
export const visitCategoryEnum = z.enum(VISIT_CATEGORY_OPTIONS);
export const sexRestrictionEnum = z.enum(SEX_RESTRICTION_OPTIONS);
export const statusEnum = z.enum(STATUS_OPTIONS);

// ---------------------------------------------------------------------------
// 表示用ラベル
// ---------------------------------------------------------------------------

export const SEX_LABEL: Record<(typeof SEX_OPTIONS)[number], string> = {
  male: '男性',
  female: '女性',
  unknown: '不明',
};

export const INSURANCE_LABEL: Record<(typeof INSURANCE_OPTIONS)[number], string> = {
  medical: '医療保険',
  care: '介護保険',
};

export const VISIT_CATEGORY_LABEL: Record<(typeof VISIT_CATEGORY_OPTIONS)[number], string> = {
  psychiatric: '精神科',
  general: '一般',
};

export const SEX_RESTRICTION_LABEL: Record<(typeof SEX_RESTRICTION_OPTIONS)[number], string> = {
  female_only: '女性のみ',
  male_only: '男性のみ',
};

export const STATUS_LABEL: Record<(typeof STATUS_OPTIONS)[number], string> = {
  active: '稼働中',
  suspended: '一時休止',
  admitted: '入院中',
  pending: '開始前',
  cancelled: '解約済み',
};

export type PatientStatus = (typeof STATUS_OPTIONS)[number];

/**
 * 予定に入れてよいステータスか (design 2026-09-09 §7-1)。
 * 「稼働中」だけが true。開始前 (pending) も非稼働として扱う (PO 決定)。
 * 判定は列挙ではなく `=== 'active'` (旧値 `inactive` 等が混じっても非稼働側に倒れる)。
 */
export function isSchedulableStatus(s: string | null | undefined): boolean {
  return s === 'active';
}

/**
 * 非稼働のときだけ表示ラベルを返す (稼働中 / 不明は null)。
 * バッジの単一ソース (設計 §3-4)。コンポーネント側で値を列挙しないために使う。
 * 既知外の値は `normalizePatientStatus` が 'active' に倒すので null (偽バッジを出さない)。
 */
export function inactiveStatusLabel(s: string | null | undefined): string | null {
  if (isSchedulableStatus(s)) return null;
  if (s === null || s === undefined || s === '') return null;
  const normalized = normalizePatientStatus(s);
  return normalized === 'active' ? null : STATUS_LABEL[normalized];
}

/**
 * 予定のピッカー (提案・配置・＋訪問) に出してよい患者か (設計 §3-3)。
 *
 * `isSchedulableStatus` との違いは **未提供 / 未知の値を除外しない** こと。
 * status を返さない旧 BE / 部分的な DTO で候補が全滅する事故を防ぐ。
 * 本当に非稼働なら BE が 422 で止める (入口ガード) ので二重の安全網になる。
 */
export function isPlaceablePatientStatus(s: string | null | undefined): boolean {
  return inactiveStatusLabel(s) === null;
}

/** ステータス変更の向き (BE `StatusDirection` と同値)。 */
export type StatusDirection = 'deactivate' | 'reactivate' | 'none';

export function statusChangeDirection(
  from: string | null | undefined,
  to: string | null | undefined,
): StatusDirection {
  const a = isSchedulableStatus(from);
  const b = isSchedulableStatus(to);
  if (a === b) return 'none';
  return b ? 'reactivate' : 'deactivate';
}

/** HH:MM (24h) — backend stores `time` (Python). */
const timeStringSchema = z
  .string()
  .regex(/^([01]\d|2[0-3]):[0-5]\d$/, '時刻は HH:MM 形式で入力してください');
void timeStringSchema; // 互換のため一時的に保持 (未使用警告回避)

const optionalNullableString = z
  .string()
  .trim()
  .optional()
  .transform((v) => (v === '' ? undefined : v));

/**
 * カイポケ「サービス内容」上書き用の文字列。
 *
 * 3 値をそのまま通す schema:
 *   `undefined` = 触らない (PATCH のキーごと省略) /
 *   `null`      = 明示的にクリア /
 *   文字列      = その値に設定
 *
 * **空 → どれにするかはここでは決めない**。「変更時のみ送る」判定は
 * `lib/queries/patients.ts` の `prepareFormPayload` が `initial` と比較して行う
 * (S1 レビュー M5)。schema 側で一律 `null` に畳むと、氏名だけ直した保存でも
 * 上書きのクリアが毎回飛んでしまう。
 *
 * `null` を受けるのは、zodResolver が transform 後の値を onSubmit に渡すため
 * フォーム → create/update schema の 2 段パースで同じ値が 2 度通るから。
 */
const clearableOverrideString = z
  .union([z.string().trim().max(64), z.null()])
  .optional()
  .transform((v) => (v === '' ? null : v));

/**
 * 保険証の住所 (設計 2026-10-22)。空にしたことを PATCH で伝えるため `null` を通す
 * (`prepareFormPayload` が「前は入っていて、いま空」のときだけ null を入れる)。
 * 空文字は undefined (送らない) に畳む。
 */
const clearableAddressString = z
  .union([z.string().trim().max(255), z.null()])
  .optional()
  .transform((v) => (v === '' ? undefined : v));

const optionalEnum = <T extends readonly [string, ...string[]]>(values: T) =>
  z
    .union([z.enum(values as unknown as [string, ...string[]]), z.literal('')])
    .optional()
    .transform((v) => (v === '' || v === undefined ? undefined : (v as T[number])));

// ---------------------------------------------------------------------------
// Structured weekly_pattern (W3-C)
// ---------------------------------------------------------------------------

export const WEEKDAY_KEYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const;
export type WeekdayKey = (typeof WEEKDAY_KEYS)[number];

export const WEEKDAY_LABELS_JA: Record<WeekdayKey, string> = {
  Mon: '月',
  Tue: '火',
  Wed: '水',
  Thu: '木',
  Fri: '金',
  Sat: '土',
  Sun: '日',
};

export const VISIT_FREQUENCY_OPTIONS = ['every', 'biweekly', 'monthly'] as const;
export const VISIT_FREQUENCY_LABELS: Record<(typeof VISIT_FREQUENCY_OPTIONS)[number], string> = {
  every: '毎週',
  biweekly: '隔週（2 週おき）',
  monthly: '月の第何週',
};

export const TIME_TYPE_OPTIONS = ['固定', '午前', '午後', '終日', '時間帯'] as const;

/**
 * サービス時間 `service_minutes` の共有プルダウン候補。
 *
 * 5 分刻み・範囲 15〜180 分 (Excel 取込ドロップダウン慣習に一致)。
 * 本機 (患者マスタ `WeeklyPatternEditor`) と子機 (現場ボード `SuggestSheet`) の
 * 両方から import して**完全に同一の選択肢**にし、定義のドリフトを防ぐ。
 *
 * value は number で統一する (onChange 側で `Number(...)` に揃える)。
 */
export const SERVICE_MINUTES_OPTIONS: number[] = (() => {
  const out: number[] = [];
  for (let m = 15; m <= 180; m += 5) out.push(m);
  return out;
})();

/** サービス時間の既定値 (基本 35 分)。新規作成時のデフォルトに使う。 */
export const DEFAULT_SERVICE_MINUTES = 35;

/**
 * 患者マスターの時刻の選択肢 (固定訪問の開始・希望の開始/終了で共通)。
 * 5 分刻み・08:00〜19:00 (川名様のご要望 2026-10-06)。
 */
export const PATIENT_TIME_OPTIONS: string[] = (() => {
  const out: string[] = [];
  for (let m = 8 * 60; m <= 19 * 60; m += 5) {
    out.push(`${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`);
  }
  return out;
})();

/**
 * 選択肢に今の値が無ければ足して並べ直す (範囲外・刻み外の既存データを
 * 開いただけで別の時刻に化けさせない)。`current` は HH:MM または HH:MM:SS。
 */
export function patientTimeOptionsWith(current: string | null | undefined): string[] {
  const v = (current ?? '').slice(0, 5);
  if (!/^\d{2}:\d{2}$/.test(v) || PATIENT_TIME_OPTIONS.includes(v)) return PATIENT_TIME_OPTIONS;
  return [...PATIENT_TIME_OPTIONS, v].sort();
}

export interface WeeklyPattern {
  frequency_per_week: number;
  visit_frequency: (typeof VISIT_FREQUENCY_OPTIONS)[number] | null;
  /**
   * 隔週の起点の週 (月曜の日付 YYYY-MM-DD)。この週が A の週。
   * 設計 docs/plans/biweekly-monthly-design-2026-10-30.md §3-1。
   */
  biweekly_anchor: string | null;
  /** 月の第何週 (例 "1,3")。visit_frequency='monthly' のときだけ使う。 */
  visit_weeks: string | null;
  preferred_weekdays: WeekdayKey[];
  service_minutes: number;
  time_type: (typeof TIME_TYPE_OPTIONS)[number];
  preferred_start: string | null;
  preferred_end: string | null;
  ng_weekdays: WeekdayKey[] | null;
  /**
   * サーバーから読んだ元の weekly_pattern (フォームが編集しないキーを残すため)。
   * `weeklyPatternFromServer` が付け、`weeklyPatternToWire` が送る前に外す。
   * 送るときは元の dict に「変えた欄だけ」を重ねる (entries・biweekly_anchor・
   * 未知のキーを保存で消さない。設計 §2-4)。
   */
  _source?: Record<string, unknown> | null;
}

export const emptyWeeklyPattern: WeeklyPattern = {
  frequency_per_week: 1,
  visit_frequency: null,
  biweekly_anchor: null,
  visit_weeks: null,
  preferred_weekdays: [],
  service_minutes: DEFAULT_SERVICE_MINUTES,
  time_type: '終日',
  preferred_start: null,
  preferred_end: null,
  ng_weekdays: null,
};

// ---------------------------------------------------------------------------
// v1 → v2 後方互換 (DB hot-fix 漏れ救済)
// ---------------------------------------------------------------------------

export function normalizePatientSex(
  v: string | null | undefined,
): (typeof SEX_OPTIONS)[number] | null {
  if (v === null || v === undefined || v === '') return null;
  if (v === 'male' || v === 'female' || v === 'unknown') return v;
  if (['M', 'm', '男', '男性', 'Male'].includes(v)) return 'male';
  if (['F', 'f', '女', '女性', 'Female'].includes(v)) return 'female';
  if (['X', 'x', 'その他', 'Other', 'other', '不明'].includes(v)) return 'unknown';
  return null;
}

export function normalizePatientInsurance(
  v: string | null | undefined,
): (typeof INSURANCE_OPTIONS)[number] | null {
  if (v === null || v === undefined || v === '') return null;
  if (v === 'medical' || v === 'care') return v;
  if (v === '医療保険') return 'medical';
  if (v === '介護保険') return 'care';
  return null;
}

/**
 * 訪問看護区分の正規化。未設定 (旧データ) / 未知の値は既定の ``psychiatric``
 * (精神科) に寄せる — backend の NOT NULL DEFAULT と同じ既定。
 */
export function normalizeVisitCategory(
  v: string | null | undefined,
): (typeof VISIT_CATEGORY_OPTIONS)[number] {
  return v === 'general' ? 'general' : 'psychiatric';
}

export function normalizePatientStatus(
  v: string | null | undefined,
): (typeof STATUS_OPTIONS)[number] {
  if (
    v === 'active' ||
    v === 'suspended' ||
    v === 'admitted' ||
    v === 'pending' ||
    v === 'cancelled'
  ) {
    return v;
  }
  // v1 の ``inactive`` は v2 に対応する厳密な値がないので ``suspended`` に寄せる
  if (v === 'inactive') return 'suspended';
  return 'active';
}

export function normalizePatientSexRestriction(
  v: string | null | undefined,
): (typeof SEX_RESTRICTION_OPTIONS)[number] | null {
  if (v === null || v === undefined || v === '') return null;
  if (v === 'female_only' || v === 'male_only') return v;
  if (v === '女性のみ') return 'female_only';
  if (v === '男性のみ') return 'male_only';
  // v1 の ``なし`` は v2 では null
  return null;
}

// ---------------------------------------------------------------------------
// CRUD payloads (1:1 with backend pydantic models)
// ---------------------------------------------------------------------------

/** Shared base — fields common to Create/Read/Update. */
export const patientBaseSchema = z.object({
  code: z.string().min(1, 'コードは必須です').max(64),
  name: z.string().min(1, '氏名は必須です').max(120),
  kana: optionalNullableString,
  sex: optionalEnum(SEX_OPTIONS),
  status: statusEnum.default('active'),
  insurance: optionalEnum(INSURANCE_OPTIONS),
  /** 訪問看護区分 (精神科/一般). カイポケ「サービス内容」のベースを決める */
  visit_category: visitCategoryEnum.default('psychiatric'),
  /** カイポケ「サービス内容」の上書き (空 = 自動判定に任せる) */
  kaipoke_service_content: clearableOverrideString,
  /** 実際の訪問先の住所 (QR の判定・移動・地図はここで計算する。設計 2026-10-22 §3) */
  address: optionalNullableString,
  /**
   * 保険証の住所 (レセプト・カイポケと同じ)。座標は持たない。職員への応答では常に null。
   * 空にしたときは null で消す (PATCH)。旧 BE では欠ける (undefined)。
   */
  insurance_address: clearableAddressString,
  /** 実際の訪問先は保険証の住所と同じか (既定 true)。旧 BE では欠ける。 */
  visit_same_as_insurance: z.boolean().optional(),
  lat: z.preprocess(
    (v) => (v === '' || v === null || v === undefined ? undefined : v),
    z.coerce.number().min(-90).max(90).optional(),
  ),
  lng: z.preprocess(
    (v) => (v === '' || v === null || v === undefined ? undefined : v),
    z.coerce.number().min(-180).max(180).optional(),
  ),
  primary_office_id: z
    .union([z.string().uuid(), z.literal('')])
    .optional()
    .transform((v) => (v === '' || v === undefined ? undefined : v)),
  sex_restriction: optionalEnum(SEX_RESTRICTION_OPTIONS),
  /**
   * 2 名体制 (複数スタッフ) での訪問が必要な患者かどうか (Wave 18 Phase 0+A).
   *
   * BE migration 0024 で追加される `patients.requires_multiple_staff` を
   * フロント側で先行ミラー。FE は schema/UI を先に出し、BE 完成後の整合確認で
   * 値の往復を保証する。未対応 BE では空 (undefined) として扱い、PATCH 時にも
   * `dropUndefined` で除外されるため安全。
   */
  requires_multiple_staff: z
    .union([z.boolean(), z.literal('true'), z.literal('false'), z.literal('')])
    .optional()
    .transform((v) => {
      if (v === undefined || v === '') return undefined;
      if (v === true || v === 'true') return true;
      if (v === false || v === 'false') return false;
      return undefined;
    }),
  note: optionalNullableString,
  weekly_pattern: z.record(z.unknown()).nullish(),
  special_weekly_pattern: z.record(z.unknown()).nullish(),
  special_week_active: z
    .array(
      z.object({
        iso_year: z.number().int(),
        iso_week: z.number().int(),
      }),
    )
    .optional()
    .default([]),
});

/**
 * Phase G-86: 患者コードを任意化する Create/Form 用の上書きフィールド。
 * 空文字は `undefined` に畳んで wire から落とし、backend に自動採番させる
 * (`dropUndefined` が undefined キーを除外)。値が入っていれば従来どおり送る。
 * base (Read 共有) の必須 `code` には触れず、Create/Form 変種のみ緩める。
 */
const optionalPatientCode = z
  .string()
  .trim()
  .max(64)
  .optional()
  .transform((v) => (v === '' || v === undefined ? undefined : v));

/** Create: `code` は任意 (空欄で backend 自動採番)。他フィールドは base のまま。 */
export const patientCreateSchema = patientBaseSchema.extend({
  code: optionalPatientCode,
  /** 空のまま保存できる状態 (相談中など) では送らず、backend の既定に任せる。 */
  visit_category: optionalEnum(VISIT_CATEGORY_OPTIONS),
});

/**
 * Update: all fields optional. Hand-written (not `.partial()`) so that the
 * `status` defaults on the base schema do NOT leak into PATCH payloads
 * (which would silently overwrite server values).
 */
export const patientUpdateSchema = z.object({
  code: z.string().min(1).max(64).optional(),
  name: z.string().min(1).max(120).optional(),
  kana: optionalNullableString,
  sex: optionalEnum(SEX_OPTIONS),
  status: z
    .union([statusEnum, z.literal('')])
    .optional()
    .transform((v) =>
      v === '' || v === undefined ? undefined : (v as (typeof STATUS_OPTIONS)[number]),
    ),
  insurance: optionalEnum(INSURANCE_OPTIONS),
  visit_category: z
    .union([visitCategoryEnum, z.literal('')])
    .optional()
    .transform((v) =>
      v === '' || v === undefined ? undefined : (v as (typeof VISIT_CATEGORY_OPTIONS)[number]),
    ),
  kaipoke_service_content: clearableOverrideString,
  /** 実際の訪問先の住所 (QR の判定・移動・地図はここで計算する。設計 2026-10-22 §3) */
  address: optionalNullableString,
  /**
   * 保険証の住所 (レセプト・カイポケと同じ)。座標は持たない。職員への応答では常に null。
   * 空にしたときは null で消す (PATCH)。旧 BE では欠ける (undefined)。
   */
  insurance_address: clearableAddressString,
  /** 実際の訪問先は保険証の住所と同じか (既定 true)。旧 BE では欠ける。 */
  visit_same_as_insurance: z.boolean().optional(),
  lat: z.preprocess(
    (v) => (v === '' || v === null || v === undefined ? undefined : v),
    z.coerce.number().min(-90).max(90).optional(),
  ),
  lng: z.preprocess(
    (v) => (v === '' || v === null || v === undefined ? undefined : v),
    z.coerce.number().min(-180).max(180).optional(),
  ),
  primary_office_id: z
    .union([z.string().uuid(), z.literal('')])
    .optional()
    .transform((v) => (v === '' || v === undefined ? undefined : v)),
  sex_restriction: optionalEnum(SEX_RESTRICTION_OPTIONS),
  /** Wave 18: 2 名体制での訪問が必要かどうか. PATCH 時のみ送信. */
  requires_multiple_staff: z
    .union([z.boolean(), z.literal('true'), z.literal('false'), z.literal('')])
    .optional()
    .transform((v) => {
      if (v === undefined || v === '') return undefined;
      if (v === true || v === 'true') return true;
      if (v === false || v === 'false') return false;
      return undefined;
    }),
  note: optionalNullableString,
  weekly_pattern: z.record(z.unknown()).nullish(),
  special_weekly_pattern: z.record(z.unknown()).nullish(),
  special_week_active: z
    .array(
      z.object({
        iso_year: z.number().int(),
        iso_week: z.number().int(),
      }),
    )
    .optional(),
});

/** Read: server response. Includes server-generated fields. */
export const patientReadSchema = patientBaseSchema.extend({
  id: z.string().uuid(),
  created_at: z.string(),
  updated_at: z.string(),
  deleted_at: z.string().nullable().optional(),
  /** ステータス連動 (mig 0082)。最後に status が変わった時刻。旧 BE では欠ける (nullish)。 */
  status_changed_at: z.string().nullish(),
  status_changed_by: z.string().uuid().nullish(),
  /**
   * NG スタッフ登録件数 (派生値・`docs/plans/patient-ng-staff-design.md` §8-2 Phase 2)。
   * プールカードの「NGあり」バッジ判定に使う。正典は
   * `GET /patients/{id}/ng-staff`。未対応 BE では 0 に落ちる (後方互換)。
   */
  ng_staff_count: z.number().int().nonnegative().optional().default(0),
});

/** カイポケへの送信に要る患者の項目 (状態が「稼働中」のときだけ必須)。 */
const PATIENT_REQUIRED_MESSAGES = {
  insurance: '保険を選んでください（カイポケへの送信に要ります）',
  visit_category: '訪問看護区分を選んでください（カイポケへの送信に要ります）',
  primary_office_id: '主担当拠点を選んでください（カイポケへの送信に要ります）',
} as const;
export type PatientRequiredErrors = Partial<Record<keyof typeof PATIENT_REQUIRED_MESSAGES, string>>;

/** 必須の抜け (欄名 → 日本語の誤り)。稼働中でなければ空のまま保存できる。 */
export function patientRequiredErrors(v: {
  status?: string;
  insurance?: string;
  visit_category?: string;
  primary_office_id?: string;
}): PatientRequiredErrors {
  const out: PatientRequiredErrors = {};
  if (!isSchedulableStatus(v.status)) return out;
  for (const key of ['insurance', 'visit_category', 'primary_office_id'] as const) {
    if (!v[key]) out[key] = PATIENT_REQUIRED_MESSAGES[key];
  }
  return out;
}

/**
 * Form-input schema — matches the actual shape that react-hook-form binds
 * to (`weekly_pattern` is a structured dict via WeeklyPatternEditor,
 * `special_week` is a checkbox boolean). The submit handler converts these
 * into the `dict | null` payload expected by `patientCreateSchema` /
 * `patientUpdateSchema`.
 *
 * Defined separately from `patientCreateSchema` so that resolver validation
 * does not reject the structured/checkbox values before our custom parsing
 * runs.
 */
export const patientFormSchema = patientBaseSchema
  .omit({
    weekly_pattern: true,
    special_weekly_pattern: true,
    special_week_active: true,
    requires_multiple_staff: true,
  })
  .extend({
    // Phase G-86: フォームでも患者コードは任意 (空欄で backend 自動採番)。
    code: optionalPatientCode,
    weekly_pattern: z.record(z.unknown()).optional(),
    special_week: z.boolean().optional().default(false),
    /** Wave 18: フォームでは plain boolean でバインド。送信時に PATCH 経由で BE に渡す。 */
    requires_multiple_staff: z.boolean().optional().default(false),
    /** 新規は未選択 ('') で始める (選び忘れに気づけるように)。 */
    visit_category: optionalEnum(VISIT_CATEGORY_OPTIONS),
  })
  .superRefine((v, ctx) => {
    for (const [key, message] of Object.entries(patientRequiredErrors(v))) {
      ctx.addIssue({ code: z.ZodIssueCode.custom, path: [key], message });
    }
  });

export type PatientCreate = z.infer<typeof patientCreateSchema>;
export type PatientUpdate = z.infer<typeof patientUpdateSchema>;
export type PatientRead = z.infer<typeof patientReadSchema>;

/**
 * react-hook-form input type — fields can be empty strings before zod
 * coercion runs. Used as `useForm<PatientFormValues>` so HTML inputs bind
 * cleanly without `as any`.
 */
export type PatientFormValues = {
  code: string;
  name: string;
  kana: string;
  sex: '' | (typeof SEX_OPTIONS)[number];
  status: (typeof STATUS_OPTIONS)[number];
  insurance: '' | (typeof INSURANCE_OPTIONS)[number];
  /** 訪問看護区分 (精神科/一般)。新規は未選択 ('') で始める。 */
  visit_category: '' | (typeof VISIT_CATEGORY_OPTIONS)[number];
  /** カイポケ「サービス内容」の上書き (空 = 自動判定) */
  kaipoke_service_content: string;
  /** 保険証の住所 (レセプト・カイポケと同じ)。 */
  insurance_address: string;
  /** 実際の訪問先は保険証の住所と同じか。true のとき `address` は保険証の住所を写す。 */
  visit_same_as_insurance: boolean;
  /** 実際の訪問先の住所。 */
  address: string;
  lat: string;
  lng: string;
  primary_office_id: string;
  sex_restriction: '' | (typeof SEX_RESTRICTION_OPTIONS)[number];
  /** Wave 18: 2 名体制必須フラグ (checkbox)。boolean に正規化。 */
  requires_multiple_staff: boolean;
  note: string;
  weekly_pattern: WeeklyPattern;
  special_week: boolean;
};

export const emptyPatientFormValues: PatientFormValues = {
  code: '',
  name: '',
  kana: '',
  sex: '',
  status: 'active',
  insurance: '',
  visit_category: '',
  kaipoke_service_content: '',
  insurance_address: '',
  visit_same_as_insurance: true,
  address: '',
  lat: '',
  lng: '',
  primary_office_id: '',
  sex_restriction: '',
  requires_multiple_staff: false,
  note: '',
  weekly_pattern: emptyWeeklyPattern,
  special_week: false,
};

/**
 * Wave 18 Phase B-4: WeeklyPattern を 「プールカード表示用の希望時間ラベル」に
 * 整形する。
 *   - time_type='固定' で preferred_start のみ → "09:30 (固定)"
 *   - time_type='時間帯' で 両端あり → "09:30〜10:00 (時間帯)"
 *   - time_type='午前' / '午後' / '終日' → そのままラベル化 (時刻なし → 'なし' を返さない)
 *   - 何も無い → null
 */
export function formatPreferredTimeLabel(wp: WeeklyPattern | null | undefined): string | null {
  if (!wp) return null;
  const start = wp.preferred_start ?? null;
  const end = wp.preferred_end ?? null;
  const tt = wp.time_type;
  if (tt === '固定') {
    if (start) return `${start} (固定)`;
    // 時刻未入力の固定: 中途半端なラベル '固定' を表示しないため null を返す。
    // PatientCard 側で null の場合は時間表示を省略する。
    return null;
  }
  if (tt === '時間帯') {
    if (start && end) return `${start}〜${end} (時間帯)`;
    if (start) return `${start}〜 (時間帯)`;
    return '時間帯';
  }
  if (tt === '午前' || tt === '午後' || tt === '終日') {
    return tt;
  }
  return null;
}

/**
 * Coerce an arbitrary JSONB blob (from server) into a structured
 * `WeeklyPattern`. Unknown / missing keys fall back to `emptyWeeklyPattern`
 * defaults so the editor always has a valid shape to bind to.
 */
export function coerceWeeklyPattern(raw: unknown): WeeklyPattern {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return { ...emptyWeeklyPattern };
  }
  const r = raw as Record<string, unknown>;
  const isWeekday = (v: unknown): v is WeekdayKey =>
    typeof v === 'string' && (WEEKDAY_KEYS as readonly string[]).includes(v);
  const filterWeekdays = (arr: unknown): WeekdayKey[] =>
    Array.isArray(arr) ? arr.filter(isWeekday) : [];

  const freq = Number(r.frequency_per_week);
  const minutes = Number(r.service_minutes);

  const visitFreq = VISIT_FREQUENCY_OPTIONS.includes(
    r.visit_frequency as (typeof VISIT_FREQUENCY_OPTIONS)[number],
  )
    ? (r.visit_frequency as (typeof VISIT_FREQUENCY_OPTIONS)[number])
    : null;

  const timeType = TIME_TYPE_OPTIONS.includes(r.time_type as (typeof TIME_TYPE_OPTIONS)[number])
    ? (r.time_type as (typeof TIME_TYPE_OPTIONS)[number])
    : '終日';

  const ngWeekdaysRaw = r.ng_weekdays;
  const ngWeekdays =
    ngWeekdaysRaw === null || ngWeekdaysRaw === undefined ? null : filterWeekdays(ngWeekdaysRaw);

  return {
    frequency_per_week: Number.isFinite(freq) ? Math.min(7, Math.max(1, freq)) : 1,
    visit_frequency: visitFreq,
    biweekly_anchor:
      typeof r.biweekly_anchor === 'string' && r.biweekly_anchor ? r.biweekly_anchor : null,
    visit_weeks: typeof r.visit_weeks === 'string' ? r.visit_weeks : null,
    preferred_weekdays: filterWeekdays(r.preferred_weekdays),
    service_minutes: Number.isFinite(minutes)
      ? Math.min(180, Math.max(1, minutes))
      : DEFAULT_SERVICE_MINUTES,
    time_type: timeType,
    preferred_start:
      typeof r.preferred_start === 'string' && r.preferred_start ? r.preferred_start : null,
    preferred_end: typeof r.preferred_end === 'string' && r.preferred_end ? r.preferred_end : null,
    ng_weekdays: ngWeekdays,
  };
}

/** フォームが編集する weekly_pattern のキー (これ以外は元の値をそのまま送る)。 */
const WEEKLY_PATTERN_FORM_KEYS = [
  'frequency_per_week',
  'visit_frequency',
  'biweekly_anchor',
  'visit_weeks',
  'preferred_weekdays',
  'service_minutes',
  'time_type',
  'preferred_start',
  'preferred_end',
  'ng_weekdays',
] as const satisfies ReadonlyArray<keyof WeeklyPattern>;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

/**
 * サーバーの weekly_pattern をフォーム用に整え、元の dict を `_source` に持たせる。
 * 保存は `weeklyPatternToWire` で元の dict に変えた欄だけを重ねる。
 */
export function weeklyPatternFromServer(raw: unknown): WeeklyPattern {
  return {
    ...coerceWeeklyPattern(raw),
    _source: isPlainObject(raw) ? { ...raw } : null,
  };
}

/**
 * フォームの WeeklyPattern を送る dict にする (PATCH は weekly_pattern を丸ごと置き換える)。
 *
 * - `_source` (サーバーの元の dict) があるとき: 元の dict を土台にし、フォームの欄のうち
 *   **元の値から変えたものだけ**を重ねる。entries・未知のキーは残り、空だった
 *   frequency_per_week に既定の 1 を書かない (開いて保存しただけで値が増えない)。
 * - 無いとき (新規作成): フォームの欄をそのまま送る。
 * どちらも `_source` 自体は送らない。
 */
export function weeklyPatternToWire(wp: WeeklyPattern): Record<string, unknown> {
  const { _source, ...fields } = wp;
  if (!isPlainObject(_source)) return { ...fields };
  const base = coerceWeeklyPattern(_source);
  const out: Record<string, unknown> = { ..._source };
  for (const key of WEEKLY_PATTERN_FORM_KEYS) {
    const next = fields[key];
    if (JSON.stringify(next ?? null) !== JSON.stringify(base[key] ?? null)) {
      out[key] = next;
    }
  }
  return out;
}

/**
 * Map a server `PatientRead` into form-friendly string values.
 *
 * 旧 v1 値 (例: ``男性`` / ``医療保険`` / ``inactive``) が DB に残っていても
 * v2 値に正規化してフォームに渡す。 ``patientReadSchema`` は ``passthrough``
 * 寄り (asymmetric) で、未知キーは握りつぶす想定。
 */
export function patientReadToFormValues(p: PatientRead): PatientFormValues {
  return {
    code: p.code,
    name: p.name,
    kana: p.kana ?? '',
    sex:
      (normalizePatientSex(p.sex as string | null | undefined) as PatientFormValues['sex']) ?? '',
    status: normalizePatientStatus(p.status as string | null | undefined),
    insurance:
      (normalizePatientInsurance(
        p.insurance as string | null | undefined,
      ) as PatientFormValues['insurance']) ?? '',
    visit_category: normalizeVisitCategory(
      (p as { visit_category?: string | null }).visit_category,
    ),
    kaipoke_service_content:
      (p as { kaipoke_service_content?: string | null }).kaipoke_service_content ?? '',
    insurance_address: p.insurance_address ?? '',
    visit_same_as_insurance: visitSameAsInsurance(p),
    address: p.address ?? '',
    lat: p.lat !== undefined && p.lat !== null ? String(p.lat) : '',
    lng: p.lng !== undefined && p.lng !== null ? String(p.lng) : '',
    primary_office_id: p.primary_office_id ?? '',
    sex_restriction:
      (normalizePatientSexRestriction(
        p.sex_restriction as string | null | undefined,
      ) as PatientFormValues['sex_restriction']) ?? '',
    requires_multiple_staff:
      (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff === true,
    note: p.note ?? '',
    weekly_pattern: weeklyPatternFromServer(p.weekly_pattern),
    special_week: !!p.special_weekly_pattern,
  };
}

/**
 * 応答から「訪問先は保険証の住所と同じか」を決める (設計 2026-10-22 §4-1)。
 * 保険証の住所が空で訪問先だけあるときは「別の場所」(推測で埋めない)。
 * 旧 BE で値が欠けるときは「同じ」とみなす。
 */
export function visitSameAsInsurance(
  p: Pick<PatientRead, 'address' | 'insurance_address' | 'visit_same_as_insurance'>,
): boolean {
  const insurance = (p.insurance_address ?? '').trim();
  const visit = (p.address ?? '').trim();
  if (!insurance) return !visit;
  return p.visit_same_as_insurance !== false;
}

/**
 * 一覧・詳細の「住所」の見え方 (設計 2026-10-22 §4-2)。管理者の画面だけで使う
 * (職員への応答は insurance_address が null なので、札が誤って出ないよう呼び出し側で絞る)。
 *
 * - `visitIsSeparate`: 訪問先が保険証の住所と別 → 「訪問先は別」の札。
 * - `insuranceMissing`: 保険証の住所が未記入 → 「保険証の住所 未記入」の札。
 *   応答にキー自体が無い (旧 BE) ときは分からないので出さない。
 */
export function patientAddressView(
  p: Pick<PatientRead, 'address' | 'insurance_address' | 'visit_same_as_insurance'>,
): {
  insuranceAddress: string | null;
  visitAddress: string | null;
  visitIsSeparate: boolean;
  insuranceMissing: boolean;
} {
  const insuranceAddress = (p.insurance_address ?? '').trim() || null;
  const visitAddress = (p.address ?? '').trim() || null;
  return {
    insuranceAddress,
    visitAddress,
    visitIsSeparate: insuranceAddress !== null && !visitSameAsInsurance(p),
    insuranceMissing: p.insurance_address !== undefined && insuranceAddress === null,
  };
}
