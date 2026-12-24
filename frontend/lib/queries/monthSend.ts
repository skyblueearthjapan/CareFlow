/**
 * 月をまとめてカイポケへ送る (連携の画面の 2「月の予定を送る」) と 今月のようす の問い合わせ。
 * 設計: docs/plans/renkei-page-redesign-design-2026-12-05.md §15。
 * BE: GET /integrations/month-send・POST /month-send/start・/{id}/stop・/{id}/retry・
 *     DELETE /{id}/schedule・GET /integrations/month-status (いずれも snake_case の JSON)。
 */
'use client';

import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { fetcher } from '@/lib/api/fetcher';
import type { SendCheck } from '@/lib/schemas/sendCheck';

export type MonthSendState =
  | 'scheduled'
  | 'running'
  | 'completed'
  | 'stopped'
  | 'failed'
  | 'cancelled';

export type MonthSendWeekState =
  | 'waiting'
  | 'reading'
  | 'sending'
  | 'done'
  | 'failed'
  | 'stopped'
  | 'not_sent';

export interface MonthSendCounts {
  sent: number;
  failed: number;
  unknown: number;
  excluded: number;
  past: number;
}

export interface MonthSendFailure {
  date: string | null;
  start: string | null;
  user_name: string;
  staff_name: string;
  action: string | null;
  outcome: 'failed' | 'unknown';
  reason: string;
}

export interface MonthSendWeek {
  week_start: string;
  date_from: string;
  date_to: string;
  crosses_month: boolean;
  state: MonthSendWeekState;
  apply_job_id: string | null;
  processed: number | null;
  total: number | null;
  counts: MonthSendCounts | null;
  excluded: Record<string, number>;
  failures: MonthSendFailure[];
  note: string | null;
  attention: boolean;
  error: string | null;
  retried: boolean;
  unknown_possible?: boolean;
}

export interface MonthSendTotals {
  sent: number;
  failed: number;
  unknown: number;
  excluded: number;
  planned: number;
  processed: number;
  week_errors: number;
}

export interface MonthSendRun {
  id: string;
  month: string;
  state: MonthSendState;
  mode: 'now' | 'tonight';
  scheduled_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  stop_requested: boolean;
  retry_of: string | null;
  error: string | null;
  weeks: MonthSendWeek[];
  totals: MonthSendTotals;
  retry_weeks: string[];
  created_by: string | null;
}

export interface MonthSendStepTotals extends MonthSendTotals {
  /** 送っていない週 (途中で止めた・止まった 1 回の残り)。 */
  not_sent_weeks: number;
  /** ［止める］で止めた週。 */
  stopped_weeks: number;
}

export interface MonthSendStep {
  state: 'none' | 'done' | 'not_done' | 'scheduled' | 'running';
  /** 送り始めた最後の 1 回が終わった時刻 (取り消した予約は入れない)。 */
  last_sent_at: string | null;
  /** はじめの 1 回を送り始めた後に、その月の明日以降の予定を変えたか。 */
  changed_after: boolean;
  /** 送り始めた最後の 1 回の状態。 */
  run_state: MonthSendState | null;
  /** 送り直しのもとの 1 回も合わせた、週ごとの最新の結果の合計。 */
  totals: MonthSendStepTotals | null;
  /** 担当なしなどで送らなかった行 (理由ごと)。 */
  excluded: Record<string, number>;
  /** 週ごとの最新の結果 (送り直しのもとの 1 回も合わせる・週の月曜の順)。totals はこれの合計。 */
  weeks?: MonthSendWeek[];
}

export interface MonthSendOverview {
  month: string;
  /** いま動いている (予約中を含む) 1 回。月を問わない。 */
  active: MonthSendRun | null;
  /** その月の送り始めた最後の 1 回 (予約のまま終わった 1 回は入れない)。 */
  latest: MonthSendRun | null;
  /** 送り始める前に取り消した・取り下げた最後の予約 (latest より新しいときだけ)。 */
  last_schedule: MonthSendRun | null;
  step: MonthSendStep;
  /** 月の締め (月の実績) の夜の予約。 */
  actual_schedules: { month: string; scheduled_at: string | null }[];
  evening_warning: string | null;
  /** 送る前の確認 (送れない予定・確かめてほしいこと)。旧 BE では無い。 */
  send_check?: SendCheck;
}

export interface MonthStatusWeek {
  week_start: string;
  date_from: string;
  date_to: string;
  crosses_month: boolean;
  /** 予定 (訪問) のまだ送っていない数。カイポケを読んでいない週は null。 */
  unsent: number | null;
  /** 職員の予定 (朝会など) のまだ送っていない数。カイポケを読まなくても数える。 */
  unsent_events?: number;
  blocked: number | null;
  past_diff: number | null;
  read_at: string | null;
}

export interface MonthStatus {
  month: string;
  /** 予定 (訪問) のまだ送っていない数 (読んだ週だけ)。 */
  unsent: number;
  /** 職員の予定のまだ送っていない数。 */
  unsent_events?: number;
  blocked: number;
  past_diff: number;
  unread_weeks: number;
  /** カイポケをまだ読んでいない週の月曜 (明日以降の日がある週)。 */
  unread_week_starts?: string[];
  read_at: string | null;
  weeks: MonthStatusWeek[];
  /** 送る前の確認 (その月の明日からの予定)。旧 BE では無い。 */
  send_check?: SendCheck;
}

export const MONTH_SEND_KEY = ['integrations', 'month-send'] as const;
export const MONTH_STATUS_KEY = ['integrations', 'month-status'] as const;

function useAuth() {
  const { data: session, status } = useSession();
  return {
    accessToken: session?.accessToken ?? null,
    refreshToken: session?.refreshToken ?? null,
    isAdmin: status === 'authenticated' && session?.user?.role === 'admin',
  };
}

/** いま動いているか (予約中を含む)。 */
export function isMonthSendActive(run: MonthSendRun | null | undefined): boolean {
  return run?.state === 'running' || run?.state === 'scheduled';
}

/** 月をまとめて送る 1 回のようす。送っている間は 5 秒おき、予約中は 1 分おきに読み直す。 */
export function useMonthSend(month: string | null) {
  const { accessToken, refreshToken, isAdmin } = useAuth();
  const qc = useQueryClient();
  const query = useQuery<MonthSendOverview>({
    queryKey: [...MONTH_SEND_KEY, month],
    queryFn: () =>
      fetcher<MonthSendOverview>(`/api/v1/integrations/month-send?month=${month}`, {
        accessToken,
        refreshToken,
      }),
    enabled: isAdmin && Boolean(month),
    refetchInterval: (query) => {
      const state = query.state.data?.active?.state;
      return state === 'running' ? 5_000 : state === 'scheduled' ? 60_000 : false;
    },
  });
  // 送り終えたら (送っている → 終わった)、今月のようすの数と記録を読み直す。
  const activeState = query.data?.active?.state ?? null;
  const prevState = useRef<string | null>(activeState);
  useEffect(() => {
    if (prevState.current === 'running' && activeState !== 'running') {
      void qc.invalidateQueries({ queryKey: MONTH_STATUS_KEY });
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
    }
    prevState.current = activeState;
  }, [activeState, qc]);
  return query;
}

export interface MonthStatusResponse {
  months: MonthStatus[];
  /** 最後にカイポケへ予定を送り終えた時刻 (一度も無ければ null)。 */
  last_sent_at?: string | null;
}

/** 今月のようす (月ごとの未送信・カイポケとの違い)。BE は保存済みの写しで数えるだけ。 */
export function useMonthStatus(months: string[]) {
  const { accessToken, refreshToken, isAdmin } = useAuth();
  return useQuery<MonthStatusResponse>({
    queryKey: [...MONTH_STATUS_KEY, ...months],
    queryFn: () => {
      const usp = new URLSearchParams();
      for (const m of months) usp.append('month', m);
      return fetcher<MonthStatusResponse>(`/api/v1/integrations/month-status?${usp.toString()}`, {
        accessToken,
        refreshToken,
      });
    },
    enabled: isAdmin && months.length > 0,
    staleTime: 60_000,
  });
}

function useMonthSendMutation<TVars>(
  build: (v: TVars) => { path: string; method: string; body?: unknown },
) {
  const { accessToken, refreshToken } = useAuth();
  const qc = useQueryClient();
  return useMutation<MonthSendOverview, Error, TVars>({
    mutationFn: (vars) => {
      const { path, method, body } = build(vars);
      return fetcher<MonthSendOverview>(`/api/v1/integrations/${path}`, {
        method,
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        accessToken,
        refreshToken,
      });
    },
    onSuccess: (data) => {
      qc.setQueryData([...MONTH_SEND_KEY, data.month], data);
      void qc.invalidateQueries({ queryKey: MONTH_SEND_KEY });
      void qc.invalidateQueries({ queryKey: MONTH_STATUS_KEY });
      void qc.invalidateQueries({ queryKey: ['integrations', 'live'] });
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
    },
  });
}

export function useStartMonthSend() {
  return useMonthSendMutation<{ month: string; mode: 'now' | 'tonight' }>((v) => ({
    path: 'month-send/start',
    method: 'POST',
    body: v,
  }));
}

export function useStopMonthSend() {
  return useMonthSendMutation<string>((id) => ({
    path: `month-send/${id}/stop`,
    method: 'POST',
  }));
}

export function useRetryMonthSend() {
  return useMonthSendMutation<{ id: string; mode: 'now' | 'tonight' }>((v) => ({
    path: `month-send/${v.id}/retry`,
    method: 'POST',
    body: { mode: v.mode },
  }));
}
