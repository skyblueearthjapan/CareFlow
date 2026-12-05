import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { fetcherMock } = vi.hoisted(() => ({ fetcherMock: vi.fn() }));
vi.mock('@/lib/api/fetcher', () => ({ fetcher: (...args: unknown[]) => fetcherMock(...args) }));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { accessToken: 'at', refreshToken: 'rt', user: { role: 'admin' } },
    status: 'authenticated',
  }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() } }));

import { KaipokeJobsList } from '../KaipokeJobsList';

function wrap(ui: ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

function job(over: Record<string, unknown>) {
  return {
    id: '00000000-0000-4000-8000-000000000001',
    job_type: 'push',
    status: 'completed',
    week_start: '2026-08-31',
    params: { op: 'apply' },
    result_summary: null,
    started_at: null,
    completed_at: null,
    created_by_user_id: null,
    created_at: '2026-09-03T00:00:00Z',
    updated_at: '2026-09-03T00:00:00Z',
    items: [],
    ...over,
  };
}

describe('KaipokeJobsList — 最近やったことの記録', () => {
  beforeEach(() => fetcherMock.mockReset());

  it('ふつうの言葉で出し、完了 × 対象の行だけ A4 を出す・登録のボタンと英語の状態は出さない', async () => {
    fetcherMock.mockResolvedValue({
      items: [
        job({
          id: '00000000-0000-4000-8000-00000000000a',
          params: { op: 'apply' },
          result_summary: { result: { success: 172, failed: 2 } },
        }),
        job({
          id: '00000000-0000-4000-8000-00000000000b',
          job_type: 'fetch',
          params: { op: 'smart-apply' },
          status: 'running',
        }),
        job({
          id: '00000000-0000-4000-8000-00000000000c',
          job_type: 'fetch',
          params: { op: 'smart-preview' },
        }),
        job({ id: '00000000-0000-4000-8000-00000000000d', job_type: 'fetch', params: {} }),
      ],
      total: 4,
      limit: 20,
      offset: 0,
    });

    render(wrap(<KaipokeJobsList />));

    expect(await screen.findByText('⇧ カイポケへ送る')).toBeInTheDocument();
    expect(screen.getByText('⇩ カイポケから取り込む')).toBeInTheDocument();
    expect(screen.getByText('カイポケを読んで確かめる（取り込む前）')).toBeInTheDocument();
    expect(screen.getByText('カイポケを読む')).toBeInTheDocument();
    expect(screen.getByText('済み 172 件・失敗 2 件')).toBeInTheDocument();
    expect(screen.getByText('動いています')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'やったこと' })).toBeInTheDocument();

    await waitFor(() => expect(screen.getAllByTestId('sync-report-button')).toHaveLength(1));
    expect(screen.getByTestId('sync-report-button')).toHaveTextContent('A4');
    // 使っていない登録のボタン・英語の状態・ロボットの言葉は出さない
    expect(screen.queryByText(/ジョブ登録/)).not.toBeInTheDocument();
    expect(screen.queryByText(/completed|running|fetch|push/)).not.toBeInTheDocument();
    expect(screen.queryByText(/もっと見る/)).not.toBeInTheDocument();
    const rows = screen.getAllByRole('row');
    expect(rows).toHaveLength(5);
    expect(within(rows[1]!).getByText('済み 172 件・失敗 2 件')).toBeInTheDocument();
  });

  it('失敗した対象の行にも A4 を出し、20 件より多ければ［もっと見る］', async () => {
    fetcherMock.mockResolvedValue({
      items: [job({ status: 'failed', params: { op: 'events-outbound' } })],
      total: 30,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    expect(await screen.findByTestId('sync-report-button')).toBeInTheDocument();
    expect(screen.getByText('⇧ イベントをカイポケへ送る')).toBeInTheDocument();
    expect(screen.getByText('失敗')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'もっと見る' })).toBeInTheDocument();
  });
});
