/**
 * キャンセル見込みと職員ごとのキャンセル率の TanStack Query hooks。
 * 読みは一般も (staff-view-all-design-2026-12-20)・判定の保存 (PUT) は管理者だけ。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4・§5。
 * 過去の集計なのでポーリングしない。判定を保存したら、見込みと率をまとめて読み直す。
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
import { toast } from 'sonner';

import { fetcher } from '@/lib/api/fetcher';
import { canViewAll } from '@/lib/rbac';
import {
  cancelCandidateSchema,
  cancelCandidatesResponseSchema,
  cancelRateDetailSchema,
  cancelRatesResponseSchema,
  type CancelCandidate,
  type CancelCandidatesResponse,
  type CancelDecisionInput,
  type CancelRateDetail,
  type CancelRatesResponse,
} from '@/lib/schemas/cancelRate';

const BASE = '/api/v1/dashboard';
const CANCEL_KEY = ['dashboard', 'cancel'] as const;

function useAuth() {
  const { data: session, status } = useSession();
  return {
    // 読みは全員分を見られる人 (一般も・staff-view-all-design-2026-12-20)。判定の PUT は管理者だけ。
    canRead: status === 'authenticated' && canViewAll(session?.user?.role),
    accessToken: session?.accessToken ?? null,
    refreshToken: session?.refreshToken ?? null,
  };
}

/** GET /cancel-candidates — その月のキャンセル見込み (まだ開いているものだけ)。 */
export function useCancelCandidates(
  month: string,
  onlyUndecided: boolean,
  options: { enabled?: boolean } = {},
): UseQueryResult<CancelCandidatesResponse, Error> {
  const { enabled = true } = options;
  const { canRead, accessToken, refreshToken } = useAuth();
  return useQuery<CancelCandidatesResponse, Error>({
    queryKey: [...CANCEL_KEY, 'candidates', { month, onlyUndecided }],
    enabled: enabled && canRead && Boolean(month),
    queryFn: async () => {
      const qs = new URLSearchParams({ month, only_undecided: String(onlyUndecided) });
      const raw = await fetcher<unknown>(`${BASE}/cancel-candidates?${qs.toString()}`, {
        accessToken,
        refreshToken,
      });
      return cancelCandidatesResponseSchema.parse(raw);
    },
  });
}

/**
 * PUT /cancel-candidates/{id} — 判定・メモ・数える職員を保存する。
 * scopeId を渡すと、同じ scopeId の保存は 1 つずつ順に送る (前の保存が終わる前に次を送り、
 * 古い方が後に届いて新しい方を上書きしないため)。
 */
/** 画面に出ている見込みの行の id。行が消えた後に保存が失敗したときだけ、知らせを出すために使う。 */
export const mountedCancelRows = new Set<string>();

export function useDecideCancelCandidate(
  scopeId?: string,
): UseMutationResult<CancelCandidate, Error, { id: string; body: CancelDecisionInput }> {
  const { accessToken, refreshToken } = useAuth();
  const qc = useQueryClient();
  return useMutation<CancelCandidate, Error, { id: string; body: CancelDecisionInput }>({
    ...(scopeId ? { scope: { id: scopeId } } : {}),
    mutationFn: async ({ id, body }) => {
      const raw = await fetcher<unknown>(`${BASE}/cancel-candidates/${encodeURIComponent(id)}`, {
        method: 'PUT',
        body: JSON.stringify(body),
        accessToken,
        refreshToken,
      });
      return cancelCandidateSchema.parse(raw);
    },
    onSuccess: (item) => {
      // 返ってきた行で先に差し替え、読み直しを待たずに画面へ出す。
      qc.setQueriesData<CancelCandidatesResponse>(
        { queryKey: [...CANCEL_KEY, 'candidates'] },
        (old) =>
          old ? { ...old, items: old.items.map((it) => (it.id === item.id ? item : it)) } : old,
      );
    },
    onError: (_err, { id }) => {
      // 行が出ている間は、その行に「保存できませんでした」と出る。窓を閉じた後の失敗は見えないので知らせる。
      if (!mountedCancelRows.has(id)) {
        toast.error('キャンセル見込みの保存ができませんでした。もう一度開いて選んでください。');
      }
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: CANCEL_KEY });
    },
  });
}

/** GET /cancel-rates — 職員ごとのキャンセル率。 */
export function useCancelRates(
  month: string,
  options: { enabled?: boolean } = {},
): UseQueryResult<CancelRatesResponse, Error> {
  const { enabled = true } = options;
  const { canRead, accessToken, refreshToken } = useAuth();
  return useQuery<CancelRatesResponse, Error>({
    queryKey: [...CANCEL_KEY, 'rates', month],
    enabled: enabled && canRead && Boolean(month),
    queryFn: async () => {
      const raw = await fetcher<unknown>(
        `${BASE}/cancel-rates?${new URLSearchParams({ month }).toString()}`,
        { accessToken, refreshToken },
      );
      return cancelRatesResponseSchema.parse(raw);
    },
  });
}

/** GET /cancel-rates/{staff_id} — 1 人の患者様ごとの内訳。staffId が null の間は呼ばない。 */
export function useCancelRateDetail(
  staffId: string | null,
  month: string,
): UseQueryResult<CancelRateDetail, Error> {
  const { canRead, accessToken, refreshToken } = useAuth();
  return useQuery<CancelRateDetail, Error>({
    queryKey: [...CANCEL_KEY, 'rate-detail', staffId, month],
    enabled: canRead && Boolean(staffId && month),
    queryFn: async () => {
      const raw = await fetcher<unknown>(
        `${BASE}/cancel-rates/${encodeURIComponent(staffId ?? '')}?${new URLSearchParams({ month }).toString()}`,
        { accessToken, refreshToken },
      );
      return cancelRateDetailSchema.parse(raw);
    },
  });
}
