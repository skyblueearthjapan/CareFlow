/**
 * 今日の同期 (docs/plans/kaipoke-daily-sync-design-2026-12-05.md §7-2) の問い合わせ。
 *
 *   POST  /api/v1/integrations/daily-sync/{kind}/read            一覧を作るジョブを立てる
 *   GET   /api/v1/integrations/daily-sync/{kind}/read/{job_id}   進み具合と一覧
 *   PATCH /api/v1/integrations/daily-sync/items/{item_id}        行の印・向きを残す
 *   GET   /api/v1/integrations/daily-sync/months                 月の同期の状態
 *   POST  /api/v1/integrations/daily-sync/months/{month}/start   この月の同期を始める
 *   GET   /api/v1/integrations/daily-sync/months/start/{job_id}  始めるジョブの進み具合
 *   POST  /api/v1/integrations/daily-sync/actual/start           実績の同期を始める
 *
 * すべて管理者だけ。旗 `kaipoke_daily_sync` が拠点で OFF なら BE は 404 を返し、画面は何も出さない。
 */
'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { fetcher } from '@/lib/api/fetcher';

const BASE = '/api/v1/integrations/daily-sync';
export const DAILY_SYNC_FLAG = 'kaipoke_daily_sync' as const;

export type DailySyncKind = 'plan_import' | 'plan_send' | 'actual_send';
export type DailySyncRange = 'today' | 'tomorrow' | 'this_week' | 'day' | 'week' | 'month';

export interface DailySyncItem {
  id: string;
  list_kind: string;
  target_type: string;
  target_date: string | null;
  visit_id: string | null;
  direction: 'in' | 'out' | null;
  checked: boolean;
  skipped_yesterday: boolean;
  reason: string | null;
  reason_label: string | null;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  overwritten: Record<string, unknown> | null;
}

export interface DailySyncReadView {
  job: {
    id: string;
    status: string | null;
    done: number | null;
    total: number | null;
    error: string | null;
  };
  run: {
    id: string;
    kind: DailySyncKind;
    status: string;
    sync_date: string;
    read_at: string | null;
    range: { name: string; start: string; end: string; selected_start: string } | null;
    notes: Record<string, unknown>;
    counts: Record<string, number>;
    stop_reason: string | null;
    stop_reason_label: string | null;
    can_run: boolean;
  };
  items: DailySyncItem[];
}

export interface DailySyncReadStarted {
  job_id: string;
  run_id: string;
  kind: DailySyncKind;
  evening_warning: string | null;
}

export interface MonthSettingView {
  effective_date: string;
  started_at: string;
  started_by_user_id: string | null;
  counts: Record<string, number> | null;
}

export interface MonthStateView {
  month: string;
  started: boolean;
  setting: MonthSettingView | null;
  base_rows: number;
}

export interface MonthsOverview {
  today: string;
  months: MonthStateView[];
  actual: { started: boolean; setting: MonthSettingView | null };
  running_job_id: string | null;
}

export interface MonthStartResult {
  job_id: string | null;
  needs_reseed_confirm: boolean;
  state: MonthStateView;
}

export interface MonthStartJobView {
  job: { id: string; status: string; error: string | null };
  state: MonthStateView;
}

export interface ActualStartResult {
  done: boolean;
  needs_reseed_confirm: boolean;
  started: boolean;
  setting: MonthSettingView | null;
}

function useAuth() {
  const { data: session, status } = useSession();
  return {
    ready: status === 'authenticated',
    accessToken: session?.accessToken ?? null,
    refreshToken: session?.refreshToken ?? null,
  };
}

export interface DailySyncOffice {
  id: string;
  name: string;
}

interface FlagRow {
  office_id: string;
  feature_key?: string;
  enabled_at?: string | null;
}

interface OfficeRow {
  id: string;
  name: string;
}

/**
 * 旗 `kaipoke_daily_sync` が ON の拠点 (名前つき)。`enabled` が false (管理者でない) の間は
 * 問い合わせない。取れない・エラーは空 (出さない側に倒す)。
 */
export function useDailySyncOffices(enabled: boolean): DailySyncOffice[] {
  const auth = useAuth();
  const flags = useQuery<FlagRow[], Error>({
    queryKey: ['office-feature-flags', DAILY_SYNC_FLAG],
    enabled: enabled && auth.ready,
    retry: false,
    staleTime: 5 * 60_000,
    queryFn: () =>
      fetcher<FlagRow[]>(`/api/v1/office-feature-flags?feature_key=${DAILY_SYNC_FLAG}`, {
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
  });
  const on = enabled
    ? (flags.data ?? []).filter((f) => f.feature_key === DAILY_SYNC_FLAG && !!f.enabled_at)
    : [];
  const offices = useQuery<OfficeRow[] | { items?: OfficeRow[] }, Error>({
    queryKey: ['offices', 'daily-sync'],
    enabled: enabled && auth.ready && on.length > 0,
    retry: false,
    staleTime: 5 * 60_000,
    queryFn: () =>
      fetcher<OfficeRow[] | { items?: OfficeRow[] }>('/api/v1/offices?limit=100&offset=0', {
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
  });
  const list = Array.isArray(offices.data) ? offices.data : (offices.data?.items ?? []);
  return on.map((f) => ({
    id: f.office_id,
    name: list.find((o) => o.id === f.office_id)?.name ?? '拠点',
  }));
}

/** 一覧を作るジョブを立てる。 */
export function useStartDailySyncRead() {
  const auth = useAuth();
  return useMutation<
    DailySyncReadStarted,
    Error,
    { kind: DailySyncKind; officeId: string; range: DailySyncRange; date?: string }
  >({
    mutationFn: ({ kind, officeId, range, date }) =>
      fetcher<DailySyncReadStarted>(`${BASE}/${kind}/read`, {
        method: 'POST',
        body: JSON.stringify({ office_id: officeId, range, ...(date ? { date } : {}) }),
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
  });
}

const RUNNING = new Set(['running', 'pending']);

export const dailySyncReadKey = (kind: DailySyncKind, jobId: string | null) =>
  ['daily-sync-read', kind, jobId] as const;

/** 読むジョブの進み具合と一覧 (読んでいる間は 2 秒ごとに見直す)。 */
export function useDailySyncRead(kind: DailySyncKind, jobId: string | null) {
  const auth = useAuth();
  return useQuery<DailySyncReadView, Error>({
    queryKey: dailySyncReadKey(kind, jobId),
    enabled: auth.ready && !!jobId,
    retry: false,
    queryFn: () =>
      fetcher<DailySyncReadView>(`${BASE}/${kind}/read/${jobId}`, {
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
    refetchInterval: (q) => {
      const data = q.state.data;
      if (!data) return 2000;
      return RUNNING.has(data.job.status ?? '') || data.run.status === 'reading' ? 2000 : false;
    },
  });
}

/** 行の印・向きを残す (今日の同期の表だけに書く)。 */
export function usePatchDailySyncItem(kind: DailySyncKind, jobId: string | null) {
  const auth = useAuth();
  const qc = useQueryClient();
  return useMutation<
    DailySyncItem,
    Error,
    { itemId: string; checked?: boolean; direction?: 'in' | 'out' | 'none' }
  >({
    mutationFn: ({ itemId, ...body }) =>
      fetcher<DailySyncItem>(`${BASE}/items/${itemId}`, {
        method: 'PATCH',
        body: JSON.stringify(body),
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
    onSuccess: (item) => {
      qc.setQueryData<DailySyncReadView>(dailySyncReadKey(kind, jobId), (prev) =>
        prev
          ? { ...prev, items: prev.items.map((i) => (i.id === item.id ? { ...i, ...item } : i)) }
          : prev,
      );
    },
  });
}

export const dailySyncMonthsKey = (officeId: string | null) =>
  ['daily-sync-months', officeId] as const;

/** 月の同期の状態 (前の月〜3 か月先・実績)。 */
export function useDailySyncMonths(officeId: string | null) {
  const auth = useAuth();
  return useQuery<MonthsOverview, Error>({
    queryKey: dailySyncMonthsKey(officeId),
    enabled: auth.ready && !!officeId,
    retry: false,
    queryFn: () =>
      fetcher<MonthsOverview>(`${BASE}/months?office_id=${encodeURIComponent(officeId ?? '')}`, {
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
  });
}

/** この月の同期を始める (もう始めた月は reseed が無ければ状態だけ返る)。 */
export function useStartDailySyncMonth() {
  const auth = useAuth();
  return useMutation<
    MonthStartResult,
    Error,
    { officeId: string; month: string; reseed?: boolean }
  >({
    mutationFn: ({ officeId, month, reseed }) =>
      fetcher<MonthStartResult>(`${BASE}/months/${month}/start`, {
        method: 'POST',
        body: JSON.stringify({ office_id: officeId, reseed: !!reseed }),
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
  });
}

/** 始めるジョブの進み具合 (動いている間は 2 秒ごと)。 */
export function useDailySyncMonthJob(jobId: string | null) {
  const auth = useAuth();
  return useQuery<MonthStartJobView, Error>({
    queryKey: ['daily-sync-month-job', jobId],
    enabled: auth.ready && !!jobId,
    retry: false,
    queryFn: () =>
      fetcher<MonthStartJobView>(`${BASE}/months/start/${jobId}`, {
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
    refetchInterval: (q) => (RUNNING.has(q.state.data?.job.status ?? 'running') ? 2000 : false),
  });
}

/** 実績の同期を始める (押した日を始めた日にする)。 */
export function useStartDailySyncActual() {
  const auth = useAuth();
  const qc = useQueryClient();
  return useMutation<ActualStartResult, Error, { officeId: string; reseed?: boolean }>({
    mutationFn: ({ officeId, reseed }) =>
      fetcher<ActualStartResult>(`${BASE}/actual/start`, {
        method: 'POST',
        body: JSON.stringify({ office_id: officeId, reseed: !!reseed }),
        accessToken: auth.accessToken,
        refreshToken: auth.refreshToken,
      }),
    onSuccess: (_res, vars) => {
      void qc.invalidateQueries({ queryKey: dailySyncMonthsKey(vars.officeId) });
    },
  });
}
