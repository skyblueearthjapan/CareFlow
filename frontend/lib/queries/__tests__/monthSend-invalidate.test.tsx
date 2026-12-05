/**
 * 月をまとめて送る (renkei-page-redesign §15) — 送り終えたら、今月のようすの数を読み直す。
 *
 * - 送っている → 終わった に変わったら MONTH_STATUS_KEY を無効化する。
 * - 始める・止める・送り直すの後も MONTH_STATUS_KEY を無効化する。
 */
import * as React from 'react';
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('next-auth/react', () => ({
  useSession: vi.fn(),
}));

vi.mock('@/lib/api/fetcher', () => ({
  fetcher: vi.fn(),
}));

import { useSession } from 'next-auth/react';
import { fetcher } from '@/lib/api/fetcher';

import { MONTH_STATUS_KEY, useMonthSend, useStopMonthSend } from '../monthSend';

let qc: QueryClient;

function wrapper({ children }: { children: React.ReactNode }) {
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function overview(state: string | null) {
  return {
    month: '2027-01',
    active: state ? { id: 'run-1', month: '2027-01', state } : null,
    latest: null,
    last_schedule: null,
    step: { state: 'none', last_sent_at: null, changed_after: false },
    actual_schedules: [],
    evening_warning: null,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  (useSession as Mock).mockReturnValue({
    data: { user: { role: 'admin' }, accessToken: 'a', refreshToken: 'r' },
    status: 'authenticated',
  });
});

function statusInvalidations(spy: ReturnType<typeof vi.spyOn>): number {
  return spy.mock.calls.filter(
    (c) =>
      JSON.stringify((c[0] as { queryKey?: unknown })?.queryKey) ===
      JSON.stringify(MONTH_STATUS_KEY),
  ).length;
}

describe('useMonthSend', () => {
  it('送っている 1 回が終わったら、今月のようすを読み直す', async () => {
    (fetcher as Mock).mockResolvedValueOnce(overview('running'));
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useMonthSend('2027-01'), { wrapper });
    await waitFor(() => expect(result.current.data?.active?.state).toBe('running'));
    expect(statusInvalidations(spy)).toBe(0);

    (fetcher as Mock).mockResolvedValueOnce(overview(null));
    await act(async () => {
      await result.current.refetch();
    });
    await waitFor(() => expect(result.current.data?.active).toBeNull());
    expect(statusInvalidations(spy)).toBe(1);
  });

  it('予約のまま読み直しても、今月のようすは読み直さない', async () => {
    (fetcher as Mock).mockResolvedValue(overview('scheduled'));
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useMonthSend('2027-01'), { wrapper });
    await waitFor(() => expect(result.current.data?.active?.state).toBe('scheduled'));
    await act(async () => {
      await result.current.refetch();
    });
    expect(statusInvalidations(spy)).toBe(0);
  });
});

describe('月をまとめて送るの操作', () => {
  it('止めた後も、今月のようすを読み直す', async () => {
    (fetcher as Mock).mockResolvedValue(overview(null));
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useStopMonthSend(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('run-1');
    });
    expect(statusInvalidations(spy)).toBe(1);
  });
});
