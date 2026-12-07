/**
 * 実績とのずれの確かめ (inbound-actual-gap-design-2026-12-07 §8) — 確かめで前の答えどおり
 * 合わせ直したら、合わせるとき (useAlignActualGaps) と同じく訪問・盤・実現性の印を読み直す。
 */
import * as React from 'react';
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('next-auth/react', () => ({
  useSession: vi.fn(),
}));

vi.mock('@/lib/api/fetcher', () => ({
  fetcher: vi.fn(),
}));

import { useSession } from 'next-auth/react';
import { fetcher } from '@/lib/api/fetcher';

import { FEASIBILITY_MARKS_KEY } from '../feasibility';
import { useAlignActualGaps, useCheckActualGaps } from '../integrations';

let qc: QueryClient;

function wrapper({ children }: { children: React.ReactNode }) {
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function gaps(reappliedCount: number) {
  return {
    weekStart: '2026-12-07',
    checked: true,
    months: ['2026-12'],
    gaps: [],
    reappliedCount,
  };
}

function invalidatedKeys(spy: ReturnType<typeof vi.spyOn>): string[] {
  return spy.mock.calls.map((c) => JSON.stringify((c[0] as { queryKey?: unknown })?.queryKey));
}

const EXPECTED = [['visits'], ['board'], FEASIBILITY_MARKS_KEY].map((k) => JSON.stringify(k));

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

describe('useCheckActualGaps', () => {
  it('合わせ直した (reappliedCount > 0) ら、合わせるときと同じものを読み直す', async () => {
    (fetcher as Mock).mockResolvedValue(gaps(1));
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useCheckActualGaps(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ weekStart: '2026-12-07' });
    });
    expect(invalidatedKeys(spy).sort()).toEqual([...EXPECTED].sort());

    // 合わせる (useAlignActualGaps) と同じ組であること
    spy.mockClear();
    (fetcher as Mock).mockResolvedValue({ aligned: ['v1'], skipped: [], overlaps: [] });
    const align = renderHook(() => useAlignActualGaps(), { wrapper });
    await act(async () => {
      await align.result.current.mutateAsync({ weekStart: '2026-12-07', visitIds: ['v1'] });
    });
    expect(invalidatedKeys(spy).sort()).toEqual([...EXPECTED].sort());
  });

  it('合わせ直していなければ読み直さない', async () => {
    (fetcher as Mock).mockResolvedValue(gaps(0));
    const spy = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useCheckActualGaps(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ weekStart: '2026-12-07' });
    });
    expect(spy).not.toHaveBeenCalled();
  });

  it('出し直し (GET) は確かめで読めた月を渡す', async () => {
    (fetcher as Mock).mockResolvedValue(gaps(0));
    const { result } = renderHook(() => useCheckActualGaps(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({
        weekStart: '2026-11-30',
        reload: true,
        months: ['2026-11', '2026-12'],
      });
    });
    expect((fetcher as Mock).mock.calls[0]![0]).toBe(
      '/api/v1/integrations/kaipoke/actual-gaps?week_start=2026-11-30&months=2026-11&months=2026-12',
    );
  });
});
