/**
 * TanStack Query hooks for /api/v1/integrations/* — Phase 5-1 Wave 2-B + 4-A.
 *
 * Covers Kaipoke jobs (list/detail/create/cancel), geocoding cache (admin),
 * kaipoke status + relay (expand/export/diff/apply),
 * and correction-sheet editing. Mirrors backend `api/v1/integrations.py`.
 */
'use client';

import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { fetcher } from '@/lib/api/fetcher';
import { FEASIBILITY_MARKS_KEY } from '@/lib/queries/feasibility';
import { SMART_PREVIEW_DETACHED } from '@/lib/kaipokeOps';
import type {
  ActualGaps,
  ActualGapsAlignResult,
  ActualGapsKeepPlanResult,
  InboundSnapshotList,
  SnapshotRestoreResult,
  ApplyInboundRequest,
  ApplyInboundResult,
  ApplyRequest,
  CorrectionItem,
  CorrectionItemUpdate,
  CorrectionSheet,
  DiffAccepted,
  DiffInboundAccepted,
  DiffInboundRequest,
  DiffLocalRequest,
  DiffRequest,
  EventsInboundApplyRequest,
  EventsInboundApplyResult,
  EventsInboundPreview,
  EventsInboundPreviewRequest,
  EventsInboundStart,
  EventsInboundStatus,
  EventsOutboundPreview,
  EventsOutboundStart,
  EventsOutboundStatus,
  ExpandRequest,
  ExportRequest,
  GeocodingCache,
  InboundEligibility,
  JobAccepted,
  KaipokeCredentials,
  KaipokeJob,
  ExpandStatus,
  PlanActualCompareRequest,
  KaipokeStatus,
  LiveSnapshot,
  MasterReconcile,
  Paginated,
  ReplaceInboundRequest,
  ReplaceInboundResult,
  SmartInboundApplyRequest,
  SmartInboundApplyResult,
  SmartInboundPreview,
  SmartInboundPreviewStatus,
  SaveKaipokeCredentialsBody,
  TestKaipokeCredentialsResult,
  WeekSchedule,
} from '@/lib/schemas/integration';
import { MasterReconcileSchema } from '@/lib/schemas/integration';

// --- Kaipoke jobs ---------------------------------------------------------

export interface UseKaipokeJobsParams {
  weekStart?: string;
  status?: string;
  type?: string;
  limit?: number;
  offset?: number;
  /**
   * 実行中のジョブを追いかけたい画面だけポーリングする (既定 false = 従来どおり
   * 手動更新)。ジョブは BE 側で非同期に進むため、完了を待つ画面はここに ms を渡す。
   */
  refetchInterval?: number | false;
}

export function useKaipokeJobs(params: UseKaipokeJobsParams = {}) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  const {
    weekStart,
    status: jobStatus,
    type,
    limit = 50,
    offset = 0,
    refetchInterval = false,
  } = params;

  return useQuery<Paginated<KaipokeJob>>({
    queryKey: [
      'integrations',
      'kaipoke',
      'jobs',
      weekStart ?? null,
      jobStatus ?? null,
      type ?? null,
      limit,
      offset,
    ],
    queryFn: () => {
      const usp = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (weekStart) usp.set('week_start', weekStart);
      if (jobStatus) usp.set('status', jobStatus);
      if (type) usp.set('type', type);
      return fetcher<Paginated<KaipokeJob>>(`/api/v1/integrations/kaipoke/jobs?${usp.toString()}`, {
        accessToken,
        refreshToken,
      });
    },
    enabled: status === 'authenticated',
    refetchInterval,
  });
}

export function useKaipokeJob(id: string | undefined) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<KaipokeJob>({
    queryKey: ['integrations', 'kaipoke', 'jobs', 'detail', id],
    queryFn: () =>
      fetcher<KaipokeJob>(`/api/v1/integrations/kaipoke/jobs/${id}`, {
        accessToken,
        refreshToken,
      }),
    enabled: status === 'authenticated' && Boolean(id),
  });
}

export function useCancelKaipokeJob() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<KaipokeJob, Error, string>({
    mutationFn: (id) =>
      fetcher<KaipokeJob>(`/api/v1/integrations/kaipoke/jobs/${id}/cancel`, {
        method: 'POST',
        accessToken,
        refreshToken,
      }),
    onSuccess: (_data, id) => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs', 'detail', id] });
    },
  });
}

// --- Geocoding cache ------------------------------------------------------

export interface UseGeocodingCacheParams {
  q?: string;
  limit?: number;
  offset?: number;
}

export function useGeocodingCache(params: UseGeocodingCacheParams = {}) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  const { q, limit = 100, offset = 0 } = params;

  return useQuery<Paginated<GeocodingCache>>({
    queryKey: ['integrations', 'geocoding', 'cache', q ?? null, limit, offset],
    queryFn: () => {
      const usp = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (q) usp.set('q', q);
      return fetcher<Paginated<GeocodingCache>>(
        `/api/v1/integrations/geocoding/cache?${usp.toString()}`,
        { accessToken, refreshToken },
      );
    },
    enabled: status === 'authenticated',
  });
}

// --- Wave 4-A: kaipoke status + relay -------------------------------------

export function useKaipokeStatus(refetchMs = 60_000) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<KaipokeStatus>({
    queryKey: ['integrations', 'status'],
    queryFn: () =>
      fetcher<KaipokeStatus>('/api/v1/integrations/status', {
        accessToken,
        refreshToken,
      }),
    enabled: status === 'authenticated' && session?.user?.role === 'admin',
    refetchInterval: refetchMs,
  });
}

/**
 * Live single-slot worker snapshot for the monitor UI. Polls adaptively:
 * fast (2s) while a job is running, relaxed (15s) when idle — so the progress
 * panel feels live during execution without hammering the relay at rest.
 */
export function useKaipokeLive(enabled = true) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<LiveSnapshot>({
    queryKey: ['integrations', 'live'],
    queryFn: () =>
      // ロボットの手順のログと映像の URL は画面に出さない (12/5 PO) ので、ログは最小の 1 行だけ頼む。
      fetcher<LiveSnapshot>('/api/v1/integrations/live?tail=1', {
        accessToken,
        refreshToken,
      }),
    enabled: enabled && status === 'authenticated' && session?.user?.role === 'admin',
    refetchInterval: (query) => (query.state.data?.running ? 2_000 : 15_000),
  });
}

function useRelayMutation<TReq, TRes>(path: string) {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<TRes, Error, TReq>({
    mutationFn: (payload) =>
      fetcher<TRes>(`/api/v1/integrations/${path}`, {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'status'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'jobs'] });
      // Refresh the live snapshot immediately so the monitor reflects the new
      // job without waiting out the 15s idle poll interval.
      void qc.invalidateQueries({ queryKey: ['integrations', 'live'] });
    },
  });
}

export function useStartExpand() {
  return useRelayMutation<ExpandRequest, JobAccepted>('expand');
}

export function useStartExport() {
  return useRelayMutation<ExportRequest, JobAccepted>('export');
}

export function useStartDiff() {
  return useRelayMutation<DiffRequest, DiffAccepted>('diff');
}

export function useStartDiffLocal() {
  return useRelayMutation<DiffLocalRequest, DiffAccepted>('diff-local');
}

/**
 * 予実比較 (月) の開始 — カイポケから当月の実績を RPA で取得し、らく助の予定と突合する
 * (約3分)。RPA が他ジョブで塞がっていれば BE が 409 を返す (呼び出し側でトースト)。
 * 結果は `params.op = 'plan-actual-compare'` のジョブとして履歴に出る。
 */
export function useStartPlanActualCompare() {
  return useRelayMutation<PlanActualCompareRequest, JobAccepted>('plan-actual-compare');
}

/** 対象月の展開状況 (展開は月1回・2回目ブロック判定用)。 */
export function useExpandStatus(month: string | null) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<ExpandStatus>({
    queryKey: ['integrations', 'expand-status', month],
    queryFn: () =>
      fetcher<ExpandStatus>(`/api/v1/integrations/expand-status?month=${month}`, {
        accessToken,
        refreshToken,
      }),
    enabled: status === 'authenticated' && session?.user?.role === 'admin' && Boolean(month),
    // 展開が走っている間だけ読み直す (BE がこの問い合わせで RPA の結果を取りに行く)。
    refetchInterval: (query) => (query.state.data?.running ? 5_000 : false),
  });
}

/** 対象週の CareFlow スケジュール (週ビュー表示用)。週が変わると自動で切り替わる。 */
export function useWeekSchedule(weekStart: string | null, weekEnd: string | null) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<WeekSchedule>({
    queryKey: ['integrations', 'week-schedule', weekStart, weekEnd],
    queryFn: () => {
      const usp = new URLSearchParams({ weekStart: weekStart!, weekEnd: weekEnd! });
      return fetcher<WeekSchedule>(`/api/v1/integrations/week-schedule?${usp.toString()}`, {
        accessToken,
        refreshToken,
      });
    },
    enabled:
      status === 'authenticated' &&
      session?.user?.role === 'admin' &&
      Boolean(weekStart) &&
      Boolean(weekEnd),
    staleTime: 60_000,
  });
}

export function useStartApply() {
  return useRelayMutation<ApplyRequest, JobAccepted>('apply');
}

/**
 * マスタ相互突合 (Phase M・PO発案 2026-08-21): カイポケ現況CSVに現れる氏名と
 * らく助の患者/スタッフマスタを突合し、①カイポケのみ ②らく助のみ ③表記ズレ
 * を返す (read-only・export 同期 ~50s)。
 */
export function useMasterReconcile() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<MasterReconcile, Error, { month: string }>({
    mutationFn: async (payload) => {
      const res = await fetcher<unknown>('/api/v1/integrations/master-reconcile', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
        signal: AbortSignal.timeout(150_000),
      });
      // zod で通す = 追加フィールド (staffQualifications) の既定値がここで効く。
      // 旧 BE (未デプロイ) 応答でも [] になり、画面が undefined で落ちない。
      return MasterReconcileSchema.parse(res);
    },
  });
}

export function useStopJob() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<KaipokeJob, Error, string>({
    mutationFn: (id) =>
      fetcher<KaipokeJob>(`/api/v1/integrations/jobs/${id}/stop`, {
        method: 'POST',
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations'] });
    },
  });
}

export function useIntegrationJobs(limit = 20) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<Paginated<KaipokeJob>>({
    queryKey: ['integrations', 'jobs', limit],
    queryFn: () =>
      fetcher<Paginated<KaipokeJob>>(`/api/v1/integrations/jobs?limit=${limit}`, {
        accessToken,
        refreshToken,
      }),
    enabled: status === 'authenticated' && session?.user?.role === 'admin',
    refetchInterval: 30_000,
  });
}

// --- Wave 4-A: correction sheets / items ---------------------------------

export function useCorrectionSheet(month?: string) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<CorrectionSheet>({
    queryKey: ['integrations', 'correction-sheets', 'latest', month ?? null],
    queryFn: () => {
      const usp = new URLSearchParams();
      if (month) usp.set('month', month);
      const q = usp.toString();
      return fetcher<CorrectionSheet>(
        `/api/v1/integrations/correction-sheets/latest${q ? `?${q}` : ''}`,
        { accessToken, refreshToken },
      );
    },
    enabled: status === 'authenticated' && session?.user?.role === 'admin',
    retry: false,
  });
}

export interface UseCorrectionItemsFilter {
  type?: string;
  include?: boolean;
  limit?: number;
  offset?: number;
}

export function useCorrectionItems(
  sheetId: string | undefined,
  filter: UseCorrectionItemsFilter = {},
) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const { type, include, limit = 100, offset = 0 } = filter;

  return useQuery<Paginated<CorrectionItem>>({
    queryKey: [
      'integrations',
      'correction-items',
      sheetId,
      type ?? null,
      include ?? null,
      limit,
      offset,
    ],
    queryFn: () => {
      const usp = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (type) usp.set('type', type);
      if (include !== undefined) usp.set('include', String(include));
      return fetcher<Paginated<CorrectionItem>>(
        `/api/v1/integrations/correction-sheets/${sheetId}/items?${usp.toString()}`,
        { accessToken, refreshToken },
      );
    },
    enabled: status === 'authenticated' && Boolean(sheetId),
  });
}

export function useUpdateCorrectionItem() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<CorrectionItem, Error, { id: string; patch: CorrectionItemUpdate }>({
    mutationFn: ({ id, patch }) =>
      fetcher<CorrectionItem>(`/api/v1/integrations/correction-items/${id}`, {
        method: 'PATCH',
        body: JSON.stringify(patch),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'correction-items'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'correction-sheets'] });
    },
  });
}

export function useBulkUpdateItems() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<
    { updated: number },
    Error,
    { sheetId: string; ids: string[]; patch: CorrectionItemUpdate }
  >({
    mutationFn: ({ sheetId, ids, patch }) =>
      fetcher<{ updated: number }>(`/api/v1/integrations/correction-sheets/${sheetId}/items/bulk`, {
        method: 'POST',
        body: JSON.stringify({ ids, patch }),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'correction-items'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'correction-sheets'] });
    },
  });
}

// --- Inbound sync (カイポケ → CareFlow) ------------------------------------

/** apply 実績ゲート確認: 対象週に dry_run=false の apply 完了ジョブが存在するか。 */
export function useInboundEligibility(weekStart: string | null) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<InboundEligibility>({
    queryKey: ['integrations', 'inbound-eligibility', weekStart],
    queryFn: () =>
      fetcher<InboundEligibility>(
        `/api/v1/integrations/inbound-eligibility?weekStart=${weekStart}`,
        { accessToken, refreshToken },
      ),
    enabled: status === 'authenticated' && session?.user?.role === 'admin' && Boolean(weekStart),
  });
}

/** 取り込み前スナップショット一覧 (直近5世代・新しい順)。 */
export function useInboundSnapshots(weekStart: string | null) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<InboundSnapshotList>({
    queryKey: ['integrations', 'inbound-snapshots', weekStart],
    queryFn: () =>
      fetcher<InboundSnapshotList>(
        `/api/v1/integrations/inbound-snapshots?weekStart=${weekStart}`,
        { accessToken, refreshToken },
      ),
    enabled: status === 'authenticated' && session?.user?.role === 'admin' && Boolean(weekStart),
  });
}

/** 「取り込み前に戻す」— 週を白紙化してスナップショットの盤面を書き戻す。 */
export function useRestoreInboundSnapshot() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<SnapshotRestoreResult, Error, { snapshotId: string }>({
    mutationFn: ({ snapshotId }) =>
      fetcher<SnapshotRestoreResult>(
        `/api/v1/integrations/inbound-snapshots/${snapshotId}/restore`,
        { method: 'POST', accessToken, refreshToken },
      ),
    onSuccess: () => {
      // 盤面全体が入れ替わるため訪問系を広く invalidate。
      void qc.invalidateQueries({ queryKey: ['integrations'] });
      void qc.invalidateQueries({ queryKey: ['visits'] });
      void qc.invalidateQueries({ queryKey: ['courses'] });
      void qc.invalidateQueries({ queryKey: ['schedule'] });
    },
  });
}

/** カイポケ現況を export → 逆向き CorrectionSheet を作成する（〜1分）。 */
export function useStartDiffInbound() {
  return useRelayMutation<DiffInboundRequest, DiffInboundAccepted>('diff-inbound');
}

/**
 * 逆向きシートを CareFlow visits へ適用する（dry_run 既定 true）。
 * apply 成功後に board/visits 系クエリを invalidate する。
 */
export function useApplyInbound() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<ApplyInboundResult, Error, ApplyInboundRequest>({
    mutationFn: (payload) =>
      fetcher<ApplyInboundResult>('/api/v1/integrations/apply-inbound', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'live'] });
      // 取り込み後は visits / board 系を再取得して最新状態を反映する。
      void qc.invalidateQueries({ queryKey: ['visits'] });
      void qc.invalidateQueries({ queryKey: ['board'] });
    },
  });
}

// --- Credentials (カイポケ接続設定・admin専用) ---------------------------------

/** カイポケ接続設定を取得する（パスワードは絶対に返らない）。admin専用。 */
export function useKaipokeCredentials() {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<KaipokeCredentials>({
    queryKey: ['integrations', 'credentials'],
    queryFn: () =>
      fetcher<KaipokeCredentials>('/api/v1/integrations/credentials', {
        accessToken,
        refreshToken,
      }),
    enabled: status === 'authenticated' && session?.user?.role === 'admin',
  });
}

/** カイポケ接続設定を保存する（PUT）。成功後に GET を invalidate。 */
export function useSaveKaipokeCredentials() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<KaipokeCredentials, Error, SaveKaipokeCredentialsBody>({
    mutationFn: (payload) =>
      fetcher<KaipokeCredentials>('/api/v1/integrations/credentials', {
        method: 'PUT',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'credentials'] });
    },
  });
}

/**
 * カイポケ接続テストを実行する（実ログイン試行・約60秒）。
 * タイムアウトは90秒に設定。409(busy)・422(未設定)はエラーとして伝播する。
 */
export function useTestKaipokeCredentials() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<TestKaipokeCredentialsResult, Error, void>({
    mutationFn: () =>
      fetcher<TestKaipokeCredentialsResult>('/api/v1/integrations/credentials/test', {
        method: 'POST',
        accessToken,
        refreshToken,
        signal: AbortSignal.timeout(90_000),
      }),
  });
}

// --- イベント取り込み (個別業務・kaipoke-event-inbound-design.md E-2) -------

const EVENTS_PREVIEW_POLL_INTERVAL_MS = 4_000;
const EVENTS_PREVIEW_POLL_DEADLINE_MS = 8 * 60_000;
// ポーリング1回の一時的な失敗 (電波・BE再起動等) をここまで連続で許容する
const EVENTS_PREVIEW_POLL_MAX_CONSECUTIVE_ERRORS = 3;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * カイポケ個別業務(イベント)を取得して staff_events との差分計画を返す。
 *
 * 2026-08-17 (kaipoke-events-async-preview-design.md): RPA 同期取得 (~60-140s) が
 * Cloudflare の ~100s 制限を跨ぐと成功時でも 524 になるため、「start (202) →
 * status ポーリング」へ内部を変更。mutateAsync が完成プレビューを返す外部
 * インターフェースは従来と同一 (呼び出し側は無改修)。
 */
export function useEventsInboundPreview() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<EventsInboundPreview, Error, EventsInboundPreviewRequest>({
    mutationFn: async (payload) => {
      const start = await fetcher<EventsInboundStart>(
        '/api/v1/integrations/events-inbound-preview/start',
        {
          method: 'POST',
          body: JSON.stringify(payload),
          accessToken,
          refreshToken,
          signal: AbortSignal.timeout(45_000),
        },
      );

      const deadline = Date.now() + EVENTS_PREVIEW_POLL_DEADLINE_MS;
      let consecutiveErrors = 0;
      for (;;) {
        await sleep(EVENTS_PREVIEW_POLL_INTERVAL_MS);
        let st: EventsInboundStatus;
        try {
          st = await fetcher<EventsInboundStatus>(
            `/api/v1/integrations/events-inbound-preview/status/${start.jobId}`,
            { accessToken, refreshToken, signal: AbortSignal.timeout(30_000) },
          );
          consecutiveErrors = 0;
        } catch (e) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= EVENTS_PREVIEW_POLL_MAX_CONSECUTIVE_ERRORS) {
            throw e instanceof Error ? e : new Error('イベント取得の状態確認に失敗しました');
          }
          continue;
        }
        if (st.status === 'completed' && st.preview) {
          return st.preview;
        }
        if (st.status === 'failed' || (st.status === 'completed' && !st.preview)) {
          throw new Error(st.error || 'イベント取得に失敗しました');
        }
        if (Date.now() > deadline) {
          throw new Error(
            'イベント取得がタイムアウトしました（8分）。連携の実行状況を確認のうえ再実行してください',
          );
        }
      }
    },
  });
}

/**
 * プレビューの changes をエコーバックして staff_events へ適用する (dry_run 既定 true)。
 * 実適用後は staff-events 系クエリを invalidate してイベント帯を最新化する。
 */
export function useApplyEventsInbound() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<EventsInboundApplyResult, Error, EventsInboundApplyRequest>({
    mutationFn: (payload) =>
      fetcher<EventsInboundApplyResult>('/api/v1/integrations/events-inbound-apply', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
        // apply は DB 書込のみ (RPA 非経由) だが、明示タイムアウトで preview と揃える。
        signal: AbortSignal.timeout(30_000),
      }),
    onSuccess: (res) => {
      if (res.dryRun) return;
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      // イベント帯 (スケジュール画面) を最新化する。
      void qc.invalidateQueries({ queryKey: ['staff', 'events'] });
      // 実現性の印と、取り込み後の確認のベルを読み直す。
      void qc.invalidateQueries({ queryKey: FEASIBILITY_MARKS_KEY });
      void qc.invalidateQueries({ queryKey: ['notifications'] });
    },
  });
}

// --- イベント送信 (outbound・らく助→カイポケ・Phase 3) ------------------------
// 正典 = docs/plans/kaipoke-event-two-way-design.md §3-①。

/** 送信プレビュー (read-only・RPA 不使用・即応答)。 */
export function useEventsOutboundPreview() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<EventsOutboundPreview, Error, { weekStart: string }>({
    mutationFn: (payload) =>
      fetcher<EventsOutboundPreview>('/api/v1/integrations/events-outbound-preview', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
        signal: AbortSignal.timeout(30_000),
      }),
  });
}

const OUTBOUND_POLL_INTERVAL_MS = 4_000;
const OUTBOUND_POLL_DEADLINE_MS = 10 * 60_000; // 1件≈40s×件数のため長め
const OUTBOUND_POLL_MAX_CONSECUTIVE_ERRORS = 3;

/**
 * イベント送信の実行: start (202) → status ポーリング → 完了サマリを返す。
 * 完了時に BE 側で manual 行が kaipoke 系へ昇格するため staff-events を invalidate。
 */
export function useSendEventsOutbound() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<
    EventsOutboundStatus & { deleteSkippedRunning?: number },
    Error,
    { weekStart: string; eventIds?: string[]; deleteIds?: string[] }
  >({
    mutationFn: async (payload) => {
      const start = await fetcher<EventsOutboundStart>(
        '/api/v1/integrations/events-outbound-apply/start',
        {
          method: 'POST',
          body: JSON.stringify(payload),
          accessToken,
          refreshToken,
          signal: AbortSignal.timeout(45_000),
        },
      );
      const deadline = Date.now() + OUTBOUND_POLL_DEADLINE_MS;
      let consecutiveErrors = 0;
      for (;;) {
        await new Promise((r) => setTimeout(r, OUTBOUND_POLL_INTERVAL_MS));
        let st: EventsOutboundStatus;
        try {
          st = await fetcher<EventsOutboundStatus>(
            `/api/v1/integrations/events-outbound-apply/status/${start.jobId}`,
            { accessToken, refreshToken, signal: AbortSignal.timeout(30_000) },
          );
          consecutiveErrors = 0;
        } catch (e) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= OUTBOUND_POLL_MAX_CONSECUTIVE_ERRORS) {
            throw e instanceof Error ? e : new Error('送信状態の確認に失敗しました');
          }
          continue;
        }
        // 起動のときに、送っている途中で送らなかった控えの件数を結果に添える。
        if (st.status === 'completed') {
          return { ...st, deleteSkippedRunning: start.deleteSkippedRunning ?? 0 };
        }
        if (st.status === 'failed') {
          throw new Error(st.error || 'カイポケへの送信に失敗しました');
        }
        if (Date.now() > deadline) {
          throw new Error('送信がタイムアウトしました（10分）。連携の実行状況を確認してください');
        }
      }
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['staff', 'events'] });
    },
  });
}

/**
 * カイポケから消す控えを取りやめる (docs/plans/kaipoke-event-delete-design-2026-12-06.md §3-2)。
 * 取りやめると、次のカイポケからの取り込みでイベントがらく助に戻る。
 */
export function useWithdrawKaipokeDelete() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<void, Error, string>({
    mutationFn: async (deleteId) => {
      await fetcher<void>(`/api/v1/staff/event-kaipoke-deletes/${deleteId}/withdraw`, {
        method: 'POST',
        accessToken,
        refreshToken,
      });
    },
  });
}

// --- 置換取り込み (週白紙化→カイポケ全挿入・2026-07-26 PO確定) --------------

/**
 * 対象週のらく助訪問を白紙化してカイポケ現況で書き直す (dryRun 既定 true)。
 * RPA export を伴うため 〜2分 (月跨ぎ週は両月取得で更に+1分)。
 * 実適用後は visits/board 系を invalidate する。
 */
export function useReplaceInbound() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<ReplaceInboundResult, Error, ReplaceInboundRequest>({
    mutationFn: (payload) =>
      fetcher<ReplaceInboundResult>('/api/v1/integrations/replace-inbound', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
        signal: AbortSignal.timeout(240_000),
      }),
    onSuccess: (res) => {
      if (res.dryRun) return;
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['visits'] });
      void qc.invalidateQueries({ queryKey: ['board'] });
    },
  });
}

// --- smart-inbound (日単位ハイブリッド自動判別・2026-07-26 PO確定) -----------

const SMART_PREVIEW_POLL_INTERVAL_MS = 3_000;
// BE は 10 分を超えた running を残骸として failed に倒す。それより少し長く待つ。
const SMART_PREVIEW_POLL_DEADLINE_MS = 12 * 60_000;
// ポーリング1回の一時的な失敗 (電波・BE再起動等) をここまで連続で許容する
const SMART_PREVIEW_POLL_MAX_CONSECUTIVE_ERRORS = 3;

export interface SmartInboundPreviewVars {
  weekStart: string;
  /** 実行中のジョブを待ち受け直す (画面へ戻ったとき)。指定時は新しく開始しない。 */
  resumeJobId?: string;
}

function detachedError(): Error {
  const e = new Error('画面を離れたため、読み込みの待ち受けをやめました');
  e.name = SMART_PREVIEW_DETACHED;
  return e;
}

/**
 * 打刻あり日=差分・なし日=置換をシステムが自動判別する統合プレビュー。
 *
 * 2026-10-01 (smart-preview-async-2026-10-01.md): 月を跨ぐ週は RPA の export が
 * 2 本 (~100s) になり、Cloudflare の ~100s 制限で 524 になるため、全ての週で
 * 「start (202) → status を 3 秒ごとにポーリング」へ変更。mutateAsync が完成
 * プレビューを返す外部インターフェースは従来と同一。
 *
 * `resumeJobId` を渡すと、既に動いているジョブの待ち受けだけを行う。
 * 画面を離れる (アンマウント) と待ち受けをやめ、`SMART_PREVIEW_DETACHED` 名の
 * エラーで終わる (ジョブはサーバー側で続く)。
 */
export function useSmartInboundPreview() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  return useMutation<SmartInboundPreview, Error, SmartInboundPreviewVars>({
    mutationFn: async ({ weekStart, resumeJobId }) => {
      let jobId = resumeJobId;
      if (!jobId) {
        const start = await fetcher<JobAccepted>(
          '/api/v1/integrations/smart-inbound-preview/start',
          {
            method: 'POST',
            body: JSON.stringify({ weekStart }),
            accessToken,
            refreshToken,
            signal: AbortSignal.timeout(45_000),
          },
        );
        jobId = start.jobId;
      }

      const deadline = Date.now() + SMART_PREVIEW_POLL_DEADLINE_MS;
      let consecutiveErrors = 0;
      for (;;) {
        if (!aliveRef.current) throw detachedError();
        let st: SmartInboundPreviewStatus;
        try {
          st = await fetcher<SmartInboundPreviewStatus>(
            `/api/v1/integrations/smart-inbound-preview/status/${jobId}`,
            { accessToken, refreshToken, signal: AbortSignal.timeout(30_000) },
          );
          consecutiveErrors = 0;
        } catch (e) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= SMART_PREVIEW_POLL_MAX_CONSECUTIVE_ERRORS) {
            throw e instanceof Error ? e : new Error('訪問の読み込みの状態確認に失敗しました');
          }
          await sleep(SMART_PREVIEW_POLL_INTERVAL_MS);
          continue;
        }
        if (st.status === 'completed' && st.preview) {
          return st.preview;
        }
        if (st.status === 'failed' || st.status === 'completed') {
          throw new Error(st.error || '訪問の読み込みに失敗しました');
        }
        if (Date.now() > deadline) {
          throw new Error(
            '訪問の読み込みが時間内に終わりませんでした（12分）。連携の実行状況を確認のうえ、もう一度お試しください',
          );
        }
        await sleep(SMART_PREVIEW_POLL_INTERVAL_MS);
      }
    },
  });
}

/**
 * この週で実行中の統合プレビュー (画面へ戻ったときの再開用)。無ければ null。
 * 画面を開いたとき・週を切り替えたときに 1 回だけ確かめる (ポーリングはしない)。
 */
export function useActiveSmartInboundPreview(weekStart: string | null) {
  const { data: session, status } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useQuery<SmartInboundPreviewStatus | null>({
    queryKey: ['integrations', 'smart-preview', 'active', weekStart],
    queryFn: () =>
      fetcher<SmartInboundPreviewStatus | null>(
        `/api/v1/integrations/smart-inbound-preview/active?weekStart=${weekStart}`,
        { accessToken, refreshToken },
      ),
    enabled: status === 'authenticated' && Boolean(weekStart),
    refetchOnMount: 'always',
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/** 統合適用 (差分=実績日・置換=クリーン日・単一トランザクション)。 */
export function useApplySmartInbound() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<SmartInboundApplyResult, Error, SmartInboundApplyRequest>({
    mutationFn: (payload) =>
      fetcher<SmartInboundApplyResult>('/api/v1/integrations/smart-inbound-apply', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
        signal: AbortSignal.timeout(240_000),
      }),
    onSuccess: (res) => {
      if (res.dryRun) return;
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
      void qc.invalidateQueries({ queryKey: ['visits'] });
      void qc.invalidateQueries({ queryKey: ['board'] });
      // 実現性の印と、取り込み後の確認のベルを読み直す。
      void qc.invalidateQueries({ queryKey: FEASIBILITY_MARKS_KEY });
      void qc.invalidateQueries({ queryKey: ['notifications'] });
    },
  });
}

// --- 実績だけ時刻が変わった訪問 (inbound-actual-gap-design-2026-12-07) -------------

/**
 * 取り込みの後のずれの確かめ。``reload=false`` はカイポケの実績 CSV を読む (POST check)、
 * ``reload=true`` は置いてある写しから出し直す (GET・カイポケを呼ばない)。
 * ``months`` = 確かめで読めた月。出し直しはその月の写しだけを読む。
 * 確かめで前の答えどおり合わせ直した (reappliedCount > 0) ら、合わせるときと同じく
 * 訪問・盤・実現性の印を読み直す。
 */
export function useCheckActualGaps() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<ActualGaps, Error, { weekStart: string; reload?: boolean; months?: string[] }>(
    {
      mutationFn: ({ weekStart, reload, months }) =>
        reload
          ? fetcher<ActualGaps>(
              `/api/v1/integrations/kaipoke/actual-gaps?week_start=${encodeURIComponent(weekStart)}` +
                (months ?? []).map((m) => `&months=${encodeURIComponent(m)}`).join(''),
              { accessToken, refreshToken },
            )
          : fetcher<ActualGaps>('/api/v1/integrations/kaipoke/actual-gaps/check', {
              method: 'POST',
              body: JSON.stringify({ weekStart }),
              accessToken,
              refreshToken,
              signal: AbortSignal.timeout(240_000),
            }),
      onSuccess: (res) => {
        if ((res.reappliedCount ?? 0) <= 0) return;
        void qc.invalidateQueries({ queryKey: ['visits'] });
        void qc.invalidateQueries({ queryKey: ['board'] });
        void qc.invalidateQueries({ queryKey: FEASIBILITY_MARKS_KEY });
      },
    },
  );
}

/** 合わせる・予定のままにするの要求 (``months`` = 確かめで読めた月)。 */
type ActualGapsActionRequest = { weekStart: string; visitIds: string[]; months?: string[] };

/** らく助の訪問を、カイポケの実績の時刻に合わせる。 */
export function useAlignActualGaps() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  const qc = useQueryClient();

  return useMutation<ActualGapsAlignResult, Error, ActualGapsActionRequest>({
    mutationFn: (payload) =>
      fetcher<ActualGapsAlignResult>('/api/v1/integrations/kaipoke/actual-gaps/align', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['visits'] });
      void qc.invalidateQueries({ queryKey: ['board'] });
      void qc.invalidateQueries({ queryKey: FEASIBILITY_MARKS_KEY });
    },
  });
}

/** ずれを「予定のままにする」と覚える (訪問もカイポケも変えない・取り込み直しても聞かない)。 */
export function useKeepPlanActualGaps() {
  const { data: session } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;

  return useMutation<ActualGapsKeepPlanResult, Error, ActualGapsActionRequest>({
    mutationFn: (payload) =>
      fetcher<ActualGapsKeepPlanResult>('/api/v1/integrations/kaipoke/actual-gaps/keep-plan', {
        method: 'POST',
        body: JSON.stringify(payload),
        accessToken,
        refreshToken,
      }),
  });
}
