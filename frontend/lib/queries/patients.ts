/**
 * TanStack Query hooks for the Patient master.
 *
 * Endpoints (backend `app/api/v1/patients.py`)
 * ────────────────────────────────────────────
 *   GET    /api/v1/patients?limit&offset
 *   GET    /api/v1/patients/{id}
 *   POST   /api/v1/patients
 *   PATCH  /api/v1/patients/{id}
 *   DELETE /api/v1/patients/{id}
 *
 * NOTE: backend list takes `limit/offset` (not `page`) and has no
 * server-side `search`. We accept `page/search` here for caller ergonomics
 * and apply search client-side after fetch. When the backend grows search
 * support, swap `clientFilter` for a query param.
 */
'use client';

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { fetcher } from '@/lib/api/fetcher';
import { isAdminRole } from '@/lib/rbac';
import { invalidateScheduleAll } from '@/lib/queries/invalidateSchedule';
import { matchesSearchText, normalizeForSearch } from '@/lib/search-normalize';
import {
  normalizePatientInsurance,
  normalizePatientStatus,
  patientCreateSchema,
  patientUpdateSchema,
  type PatientCreate,
  type PatientFormValues,
  type PatientRead,
  type PatientStatus,
  type PatientUpdate,
  weeklyPatternToWire,
} from '@/lib/schemas/patient';
import {
  statusChangeRequestSchema,
  statusChangeResultSchema,
  statusImpactSchema,
  type StatusChangeRequest,
  type StatusChangeResult,
  type StatusImpact,
} from '@/lib/schemas/patientStatus';
import {
  patientVisitFrequencyPreviewSchema,
  type PatientVisitFrequencyPreview,
} from '@/lib/schemas/v2/patient';
import { compareByKana } from '@/lib/kana-sort';

export interface PatientsListParams {
  /** 1-indexed UI page. */
  page?: number;
  /** Items per page (default 20). */
  limit?: number;
  /** Free-text filter (matched against name/kana/code, client-side). */
  search?: string;
  /** When true, include soft-deleted rows (currently filtered server-side). */
  includeDeleted?: boolean;
  /** Filter by insurance label. */
  insurance?: string;
  /**
   * ステータスタブ (PO 決定 2026-08-09): 'active' 等の 5 値 or 'all'。
   * insurance と同じくクライアント側フィルタ。省略時は 'all' 相当。
   */
  status?: string;
  /**
   * 並び順 (PO要望 2026-08-21): 'code' (既定・登録ナンバー順) or
   * 'kana' (あいうえお順・kana昇順/未設定は末尾)。クライアント側ソート。
   */
  sort?: 'code' | 'kana';
  /**
   * id で絞る (一覧の「お知らせ」絞り込み・連絡先の設計 2026-11-05 §7)。
   * include = この id だけ / exclude = この id を除く。検索と同じくクライアント側。
   */
  idFilter?: { mode: 'include' | 'exclude'; ids: readonly string[] } | null;
  /**
   * 取得ゲート (default true)。`false` のときは fetch を抑止する。
   *
   * 現場ボード `/m` の提案シートでは「既存のお客様」モードのときだけ患者一覧
   * (最大 500 件) を取得すれば十分なため、新規モードでは `enabled: false` で
   * 無駄な取得を抑える (StageA MEDIUM 指摘の対処)。`authenticated` ゲートと
   * AND されるため、既存呼び出し (引数なし) は従来どおり取得する。
   */
  enabled?: boolean;
}

export interface PatientsListResult {
  items: PatientRead[];
  total: number;
  page: number;
  limit: number;
  /** True when the backend list returned exactly the hard cap (500), so the
   * client view may be silently truncated. */
  truncated: boolean;
  /**
   * ステータス別件数 (検索・保険区分フィルタ適用後 / ステータス絞り込み前)。
   * タブの件数バッジ用。key はステータス値 + 'all'。
   */
  statusCounts: Record<string, number>;
}

/** Backend hard cap for the list endpoint — keep in sync with the API. */
const PATIENT_LIST_HARD_CAP = 500;

const PATIENTS_KEY = ['patients'] as const;

function authPair(session: ReturnType<typeof useSession>['data']): {
  accessToken: string | null;
  refreshToken: string | null;
} {
  return {
    accessToken: session?.accessToken ?? null,
    refreshToken: session?.refreshToken ?? null,
  };
}

/**
 * Drop `undefined` keys so PATCH semantics aren't polluted (only fields
 * the user actually changed go on the wire).
 */
function dropUndefined(payload: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(payload)) {
    if (v !== undefined) out[k] = v;
  }
  return out;
}

export interface PrepareFormPayloadOptions {
  /**
   * `true` のとき payload から `status` を落とす
   * (`docs/plans/patient-status-schedule-design-2026-09-09.md` §7-4)。
   *
   * ステータスの変更は `POST /patients/{id}/status-change`（連動処理つき）が担当する。
   * その直後に PATCH が `status` を再送すると、**変更前の値で上書きして巻き戻す**か、
   * 連動処理の無い経路で二重にステータスを書くことになる。ゲート
   * (`usePatientStatusGate`) を通った保存だけがこのフラグを立てる。
   */
  omitStatus?: boolean;
}

/**
 * Pre-process raw form values into a shape that matches the zod schemas:
 *
 * - `weekly_pattern` is a structured `WeeklyPattern` dict (W3-C) bound by
 *   `WeeklyPatternEditor`. We pass it through as a plain object.
 * - `special_week` (form checkbox boolean) → v2 backend では
 *   `special_weekly_pattern` (JSONB) として送る。`true` のときは
 *   `weekly_pattern` のコピーを設定し、`false` で初期も `false` なら
 *   送信しない (undefined)、`true→false` の差分時のみ明示的に `null` で
 *   クリアする。
 *
 * - `kaipoke_service_content` (カイポケ サービス内容の上書き) は
 *   **変更時のみ送る** (S1 レビュー M5)。空欄 → `null` を毎回送ると、
 *   氏名だけ直したつもりの保存が他画面/他人の設定した上書きを黙って消す。
 *   Create では空欄を送らない (undefined → `dropUndefined` で脱落)。
 *
 * - 住所 2 つ (設計 2026-10-22 §4-1): 「別の場所」で訪問先が空なら「同じ」に戻す、
 *   「同じ」なら訪問先 = 保険証の住所、保険証の住所が空で訪問先だけあれば「別の場所」。
 *
 * Clear-vs-unchanged semantics (PATCH only):
 * If `initial` is provided and a previously set field is now empty, we emit
 * explicit `null` so the backend clears the column. Without `initial`
 * (Create flow), empty values stay `undefined` and `dropUndefined` removes
 * them from the payload.
 */
export function prepareFormPayload(
  values: PatientFormValues,
  initial?: PatientFormValues,
  options?: PrepareFormPayloadOptions,
): Record<string, unknown> {
  // `special_week` (boolean) は `special_weekly_pattern` (JSONB) に変換するので
  // wire 上には含めない。`kaipoke_service_content` は下で差分判定して足す。
  const { special_week, kaipoke_service_content: _override, ...rest } = values;
  void special_week;
  void _override;

  // Treat the structured weekly_pattern as a JSONB dict. We always emit it
  // (it has sane defaults from `emptyWeeklyPattern`); on Create the schema
  // accepts the dict, on Update it overwrites **wholesale** (backend PATCH).
  // そのため、読んだときの元の dict に「フォームで変えた欄だけ」を重ねて送る
  // (entries・biweekly_anchor・未知のキーを消さない。設計 2026-10-30 §2-4)。
  const weekly_pattern: Record<string, unknown> | null | undefined = values.weekly_pattern
    ? weeklyPatternToWire(values.weekly_pattern)
    : values.weekly_pattern;

  let special_weekly_pattern: Record<string, unknown> | null | undefined;
  if (values.special_week) {
    // チェック済み → 通常パターンと同じ shape を special にも適用
    // (フォームの欄だけ。内部の `_source` は送らない)。
    const { _source: _ignored, ...specialFields } = values.weekly_pattern;
    void _ignored;
    special_weekly_pattern = specialFields as unknown as Record<string, unknown>;
  } else if (initial && initial.special_week) {
    // Was true, now unchecked → explicit null to clear the JSONB column.
    special_weekly_pattern = null;
  }

  // カイポケ サービス内容の上書き: 変更が無ければキーごと送らない (M5)。
  // 値は zodResolver の transform を経て null になり得るため ?? '' で揃える。
  const nextOverride = (values.kaipoke_service_content ?? '').trim();
  let kaipoke_service_content: string | null | undefined;
  if (!initial) {
    // Create: 空欄は送らない (backend の NULL 既定に任せる)。
    kaipoke_service_content = nextOverride === '' ? undefined : nextOverride;
  } else if (nextOverride !== (initial.kaipoke_service_content ?? '').trim()) {
    // Update: 変わったときだけ。空にしたなら明示的な null でクリアする。
    kaipoke_service_content = nextOverride === '' ? null : nextOverride;
  }

  // 住所 2 つ (設計 2026-10-22 §4-1)。サーバーと同じきまりで送る中身をそろえる。
  // 値は zodResolver の transform で undefined になり得るため ?? '' で揃える。
  const insuranceAddress = (values.insurance_address ?? '').trim();
  let visitAddress = (values.address ?? '').trim();
  let visitSame = values.visit_same_as_insurance !== false;
  // 2. 「別の場所」で訪問先が空 → 「同じ」に戻す。
  if (!visitSame && !visitAddress) visitSame = true;
  // 1. 「同じ」→ 訪問先は保険証の住所を写す (位置はフォームが保険証の住所から求めたもの)。
  if (visitSame && insuranceAddress) visitAddress = insuranceAddress;
  // 4. 保険証の住所が空で訪問先だけある → 推測で埋めず「別の場所」扱い。
  if (!insuranceAddress && visitAddress) visitSame = false;
  // 保険証の住所を空にした (PATCH) ときだけ null で消す。Create の空欄は送らない。
  const insurance_address =
    insuranceAddress !== ''
      ? insuranceAddress
      : initial && (initial.insurance_address ?? '').trim() !== ''
        ? null
        : undefined;

  const payload: Record<string, unknown> = {
    ...rest,
    address: visitAddress,
    insurance_address,
    visit_same_as_insurance: visitSame,
    weekly_pattern,
    special_weekly_pattern,
    kaipoke_service_content,
  };
  if (options?.omitStatus) delete payload.status;
  return payload;
}

/** GET /api/v1/patients — list (with client-side search/pagination wrapper). */
export function usePatients(
  params: PatientsListParams = {},
): UseQueryResult<PatientsListResult, Error> {
  const { data: session, status } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  const page = Math.max(1, params.page ?? 1);
  const limit = Math.max(1, params.limit ?? 20);
  // かなの違い (ひらがな／カタカナ・全角／半角・空白) を気にせず当てる。
  const search = normalizeForSearch(params.search ?? '');
  const insurance = params.insurance ?? '';
  const statusFilter = params.status && params.status !== 'all' ? params.status : '';
  const sort = params.sort ?? 'code';
  const gate = params.enabled ?? true;
  const idFilter = params.idFilter ?? null;
  const idFilterKey = idFilter ? `${idFilter.mode}:${[...idFilter.ids].sort().join(',')}` : '';

  return useQuery<PatientsListResult, Error>({
    queryKey: [
      ...PATIENTS_KEY,
      { page, limit, search, insurance, statusFilter, sort, idFilterKey },
    ],
    enabled: status === 'authenticated' && gate,
    queryFn: async () => {
      // Fetch a generous window so the client-side search across pages
      // remains usable until backend search lands. Capped at the backend
      // hard limit (500) to keep payloads bounded.
      const all = await fetcher<PatientRead[]>(
        `/api/v1/patients?limit=${PATIENT_LIST_HARD_CAP}&offset=0`,
        { accessToken, refreshToken },
      );
      const truncated = all.length === PATIENT_LIST_HARD_CAP;
      const idSet = idFilter ? new Set(idFilter.ids) : null;
      const filtered = all.filter((p) => {
        if (idFilter && idSet) {
          if (idFilter.mode === 'include' ? !idSet.has(p.id) : idSet.has(p.id)) return false;
        }
        if (insurance) {
          // 旧 v1 値 (``医療保険`` / ``介護保険``) も v2 値に正規化して比較
          const norm = normalizePatientInsurance(p.insurance as string | null | undefined);
          if (norm !== insurance) return false;
        }
        return matchesSearchText(search, [p.name, p.kana, p.code]);
      });
      // ステータス別件数 (タブのバッジ用)。検索・保険区分の適用後に数える =
      // バッジの数字と切替後の表示件数が常に一致する。
      const statusCounts: Record<string, number> = { all: filtered.length };
      for (const p of filtered) {
        const st = normalizePatientStatus(p.status as string | null | undefined);
        statusCounts[st] = (statusCounts[st] ?? 0) + 1;
      }
      const byStatus = statusFilter
        ? filtered.filter(
            (p) => normalizePatientStatus(p.status as string | null | undefined) === statusFilter,
          )
        : filtered;
      // あいうえお順 (PO要望 2026-08-21)。'code' は BE の既定順 (code昇順) のまま。
      const ordered = sort === 'kana' ? [...byStatus].sort(compareByKana) : byStatus;
      const start = (page - 1) * limit;
      const slice = ordered.slice(start, start + limit);
      return {
        items: slice,
        total: byStatus.length,
        page,
        limit,
        truncated,
        statusCounts,
      };
    },
  });
}

/** GET /api/v1/patients/{id} — single record. */
export function usePatient(id: string | null | undefined): UseQueryResult<PatientRead, Error> {
  const { data: session, status } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  return useQuery<PatientRead, Error>({
    queryKey: [...PATIENTS_KEY, id],
    enabled: status === 'authenticated' && !!id,
    queryFn: () => fetcher<PatientRead>(`/api/v1/patients/${id}`, { accessToken, refreshToken }),
  });
}

/** POST /api/v1/patients — create. */
export function useCreatePatient(): UseMutationResult<PatientRead, Error, PatientFormValues> {
  const qc = useQueryClient();
  const { data: session } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  return useMutation<PatientRead, Error, PatientFormValues>({
    mutationFn: async (values) => {
      const prepared = prepareFormPayload(values);
      const parsed: PatientCreate = patientCreateSchema.parse(prepared);
      const body = dropUndefined(parsed as unknown as Record<string, unknown>);
      return fetcher<PatientRead>('/api/v1/patients', {
        method: 'POST',
        body: JSON.stringify(body),
        accessToken,
        refreshToken,
      });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PATIENTS_KEY });
    },
  });
}

/**
 * `useUpdatePatient` の mutation 変数。
 *
 * 素の `PatientFormValues` をそのまま渡す既存呼び出しはそのまま動く
 * (`__omitStatus` は任意)。ステータス変更ゲート
 * (`lib/hooks/usePatientStatusGate.ts`) を通った保存だけが `__omitStatus: true`
 * を足し、PATCH の payload から `status` を落とす。
 */
export type PatientUpdateInput = PatientFormValues & { __omitStatus?: boolean };

/** PATCH /api/v1/patients/{id} — update.
 *
 * Pass `initial` (the form values derived from the loaded record) so we can
 * tell "user cleared a previously-set JSON field" apart from "field stays
 * unchanged" and emit explicit `null` to clear it server-side.
 */
export function useUpdatePatient(
  id: string,
  initial?: PatientFormValues,
): UseMutationResult<PatientRead, Error, PatientUpdateInput> {
  const qc = useQueryClient();
  const { data: session } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  return useMutation<PatientRead, Error, PatientUpdateInput>({
    mutationFn: async (input) => {
      const { __omitStatus, ...values } = input as PatientUpdateInput;
      const prepared = prepareFormPayload(values as PatientFormValues, initial, {
        omitStatus: __omitStatus === true,
      });
      const parsed: PatientUpdate = patientUpdateSchema.parse(prepared);
      const body = dropUndefined(parsed as unknown as Record<string, unknown>);
      return fetcher<PatientRead>(`/api/v1/patients/${id}`, {
        method: 'PATCH',
        body: JSON.stringify(body),
        accessToken,
        refreshToken,
      });
    },
    onSuccess: (data) => {
      void qc.invalidateQueries({ queryKey: PATIENTS_KEY });
      qc.setQueryData([...PATIENTS_KEY, id], data);
    },
  });
}

// ---------------------------------------------------------------------------
// 訪問頻度の「次の訪問」(docs/plans/biweekly-monthly-design-2026-10-30.md §4)
// ---------------------------------------------------------------------------

/** 保存前の頻度で試すときの値 (どれも省略せず渡す: 空は「未設定」で試す)。 */
export interface VisitFrequencyPreviewParams {
  visit_frequency: 'every' | 'biweekly' | 'monthly' | null;
  biweekly_anchor: string | null;
  visit_weeks: string | null;
  /**
   * 保存前の希望曜日 (例 ['Tue','Fri'])。固定訪問の通常の枠が無い方のときだけ backend が
   * 使う (枠のある方は枠の曜日が正)。省略 (undefined) は保存済みの希望曜日で並べる。
   */
  preferred_weekdays?: readonly string[];
}

/** `['patients']` の下に置かない (患者の保存で無駄に取り直さない)。 */
export const VISIT_FREQUENCY_PREVIEW_KEY = ['visit-frequency-preview'] as const;

/**
 * GET /api/v1/patients/{id}/visit-frequency-preview (admin・読み取りのみ)。
 *
 * 保存前の値をクエリで渡し、その値で「次の訪問」を並べてもらう (保存はしない)。
 * 頻度が未設定 (null) のときは `every` で試す (未設定は毎週と同じ)。
 * 権限が無い (403) などのときは表示を出さないだけにする (retry しない)。
 */
export function useVisitFrequencyPreview(
  id: string | null | undefined,
  params: VisitFrequencyPreviewParams,
  opts?: { enabled?: boolean },
): UseQueryResult<PatientVisitFrequencyPreview, Error> {
  const { data: session, status } = useSession();
  const { accessToken, refreshToken } = authPair(session);
  const gate = opts?.enabled ?? true;
  const freq = params.visit_frequency ?? 'every';
  const anchor = params.biweekly_anchor ?? '';
  const weeks = params.visit_weeks ?? '';
  const weekdays = params.preferred_weekdays ? params.preferred_weekdays.join(',') : null;

  return useQuery<PatientVisitFrequencyPreview, Error>({
    queryKey: [
      ...VISIT_FREQUENCY_PREVIEW_KEY,
      id ?? '__none__',
      freq,
      anchor,
      weeks,
      weekdays ?? '__saved__',
    ],
    enabled: status === 'authenticated' && !!id && gate,
    retry: false,
    queryFn: async () => {
      const qs = new URLSearchParams({
        visit_frequency: freq,
        biweekly_anchor: anchor,
        visit_weeks: weeks,
      });
      if (weekdays !== null) qs.set('preferred_weekdays', weekdays);
      const raw = await fetcher<unknown>(
        `/api/v1/patients/${id}/visit-frequency-preview?${qs.toString()}`,
        { accessToken, refreshToken },
      );
      return patientVisitFrequencyPreviewSchema.parse(raw);
    },
  });
}

// ---------------------------------------------------------------------------
// ステータス連動 (docs/plans/patient-status-schedule-design-2026-09-09.md §7-3/§7-4)
// ---------------------------------------------------------------------------

/**
 * 特別訪問週間の扱い。zod (`statusChangeRequestSchema`) から導出してドリフトを防ぐ。
 */
export type SpecialPeriodAction = NonNullable<StatusChangeRequest['special_period_action']>;

/**
 * `usePatientStatusImpact` の query キー (テスト・手動 invalidate 用)。
 *
 * **`['patients']` の下に置かない**: status-change 成功時に `['patients']` を
 * invalidate するため、その配下だと確認ダイアログを開いたまま影響 GET が
 * 再発火して「変更後の 0 件」に書き換わってしまう。
 */
export const PATIENT_STATUS_IMPACT_KEY = ['patient-status-impact'] as const;

export function patientStatusImpactKey(
  id: string | null | undefined,
  to: string | null | undefined,
  fromDate: string | null | undefined,
  specialPeriodAction: string | null | undefined,
): unknown[] {
  return [
    ...PATIENT_STATUS_IMPACT_KEY,
    id ?? '__none__',
    to ?? null,
    fromDate ?? null,
    specialPeriodAction ?? null,
  ];
}

/**
 * GET /api/v1/patients/{id}/status-impact?to=&from_date=&special_period_action=
 *
 * 「このステータスにしたら何件消える / 何件作られるか」を **実行と同じ関数の
 * dry-run** で返す read-only API（設計 §7-3 (a)）。表示と実行がズレないのが要点。
 *
 * `special_period_action`（既定 `keep`）まで含めて BE が数えるので、`end` を選んだ
 * ときの `visits.total` は ⭐ 配置分を **含んだ** 数字になる。FE 側で
 * `placed_future_visits` を足してはいけない（二重計上・実行結果とのズレの元）。
 * ラジオを切り替えるとキーが変わり、自動で数え直しに行く。
 *
 * `to` / `fromDate` が未確定の間、または `opts.enabled === false` の間は取得しない
 * （＝ダイアログが閉じている間は 1 度も飛ばさない）。
 */
export function usePatientStatusImpact(
  id: string | null | undefined,
  to: PatientStatus | null | undefined,
  fromDate: string | null | undefined,
  opts?: { enabled?: boolean; specialPeriodAction?: SpecialPeriodAction },
): UseQueryResult<StatusImpact, Error> {
  const { data: session, status } = useSession();
  const { accessToken, refreshToken } = authPair(session);
  const gate = opts?.enabled ?? true;
  const specialPeriodAction: SpecialPeriodAction = opts?.specialPeriodAction ?? 'keep';

  return useQuery<StatusImpact, Error>({
    queryKey: patientStatusImpactKey(id, to, fromDate, specialPeriodAction),
    // status-impact は管理者だけ (一般には 403・staff-view-all-design-2026-12-20)。
    enabled:
      status === 'authenticated' &&
      isAdminRole(session?.user?.role) &&
      !!id &&
      !!to &&
      !!fromDate &&
      gate,
    queryFn: async () => {
      const qs = new URLSearchParams({
        to: to ?? '',
        from_date: fromDate ?? '',
        special_period_action: specialPeriodAction,
      });
      const raw = await fetcher<unknown>(`/api/v1/patients/${id}/status-impact?${qs.toString()}`, {
        accessToken,
        refreshToken,
      });
      return statusImpactSchema.parse(raw);
    },
  });
}

/**
 * POST /api/v1/patients/{id}/status-change — ステータス変更 + 予定の連動処理（設計 §7-3 (b)）。
 *
 * 1 回で「未来の planned の取消 / 特別訪問期間の終了 / 未処理申請の却下 /
 * 復帰時の型からの再生成」まで起きるため、成功時は患者マスタに加えて
 * **スケジュール系のキャッシュを全部**失効させる（`invalidateScheduleAll`）。
 *
 * FE は必ずこの API を使う（PATCH に status を載せない）。PATCH 側の連動は
 * API 直叩き・Excel 取込・申請適用のための安全網。
 */
export function useChangePatientStatus(
  id: string,
): UseMutationResult<StatusChangeResult, Error, StatusChangeRequest> {
  const qc = useQueryClient();
  const { data: session } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  return useMutation<StatusChangeResult, Error, StatusChangeRequest>({
    mutationFn: async (values) => {
      const body = statusChangeRequestSchema.parse(values);
      const raw = await fetcher<unknown>(`/api/v1/patients/${id}/status-change`, {
        method: 'POST',
        body: JSON.stringify(body),
        accessToken,
        refreshToken,
      });
      return statusChangeResultSchema.parse(raw);
    },
    onSuccess: () => {
      // setQueryData で patient を書き込むと、直後の invalidate による再取得と
      // 二重の真実になる。invalidate 1 本に寄せる（サーバーが正）。
      void qc.invalidateQueries({ queryKey: PATIENTS_KEY });
      invalidateScheduleAll(qc);
    },
  });
}

/** DELETE /api/v1/patients/{id} — soft-delete (admin only). */
export function useDeletePatient(): UseMutationResult<void, Error, string> {
  const qc = useQueryClient();
  const { data: session } = useSession();
  const { accessToken, refreshToken } = authPair(session);

  return useMutation<void, Error, string>({
    mutationFn: async (id) => {
      await fetcher<void>(`/api/v1/patients/${id}`, {
        method: 'DELETE',
        accessToken,
        refreshToken,
      });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: PATIENTS_KEY });
    },
  });
}
