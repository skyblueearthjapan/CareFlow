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

import { KaipokeJobsList, recordResultText } from '../KaipokeJobsList';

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

const USERS = {
  items: [
    {
      id: '00000000-0000-4000-8000-0000000000u1',
      display_name: '事務A',
      username: 'jimu-a',
      role: 'admin',
    },
  ],
  total: 1,
  limit: 500,
  offset: 0,
};

/** 記録の一覧と、押した人の名前の一覧を、道で分けて返す。 */
function serve(jobs: unknown) {
  fetcherMock.mockImplementation((url: string) =>
    Promise.resolve(String(url).startsWith('/api/v1/admin/users') ? USERS : jobs),
  );
}

function item(over: Record<string, unknown>) {
  return {
    id: `00000000-0000-4000-8000-0000000001${String(over.seq ?? 0).padStart(2, '0')}`,
    job_id: '00000000-0000-4000-8000-000000000001',
    seq: 1,
    status: 'success',
    content: {},
    error_msg: null,
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    ...over,
  };
}

describe('KaipokeJobsList — 最近やったことの記録', () => {
  beforeEach(() => fetcherMock.mockReset());

  it('ふつうの言葉で出し、完了 × 対象の行だけ A4 を出す・登録のボタンと英語の状態は出さない', async () => {
    serve({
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

    expect(await screen.findAllByText('⇧ カイポケへ送る')).not.toHaveLength(0);
    expect(screen.getByText('⇩ カイポケから取り込む')).toBeInTheDocument();
    expect(screen.getByText('カイポケを読んで確かめる（取り込む前）')).toBeInTheDocument();
    expect(screen.getByText('カイポケを読む')).toBeInTheDocument();
    expect(screen.getByText('済み 172 件・失敗 2 件')).toBeInTheDocument();
    expect(screen.getByText('動いています')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'やったこと' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '押した人' })).toBeInTheDocument();
    // どの週の操作か
    expect(screen.getAllByText('（8/31 の週）').length).toBeGreaterThan(0);
    // ［詳しく］で 1 回の操作の詳しい記録へ
    expect(screen.getAllByRole('link', { name: '詳しく' })[0]).toHaveAttribute(
      'href',
      '/integrations/kaipoke/00000000-0000-4000-8000-00000000000a',
    );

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
    serve({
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
    // 行の結果が無い失敗は、記録の理由を 1 行で出す (英語の理由は［詳しく］へ)
    expect(screen.getByTestId('record-problems')).toHaveTextContent(
      '失敗の理由：理由は［詳しく］で見られます。',
    );
  });

  it('押した人の名前と、月の操作は月を出す', async () => {
    serve({
      items: [
        job({
          params: { op: 'expand', month: '2027-01' },
          job_type: 'fetch',
          created_by_user_id: '00000000-0000-4000-8000-0000000000u1',
        }),
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    expect(await screen.findByText('（1月）')).toBeInTheDocument();
    expect(await screen.findByText('事務A')).toBeInTheDocument();
  });

  it('うまくいかなかった行を理由つきで出し、書けたか分からない行は失敗と分けて「結果不明（要目視）」にする', async () => {
    serve({
      items: [
        job({
          items: [
            item({ seq: 1, status: 'success' }),
            item({
              seq: 2,
              status: 'failed',
              content: {
                date: '2026-12-08',
                start: '09:00',
                user_name: '山田花子',
                reason: 'user_not_found',
              },
              error_msg: 'カイポケに利用者が見つからない（氏名表記の違い等）',
            }),
            item({
              seq: 3,
              status: 'unknown',
              content: {
                date: '2026-12-09',
                start: '10:30',
                user_name: '佐藤一郎',
                reason: 'verify_failed',
              },
            }),
            item({
              seq: 4,
              status: 'skipped',
              content: { date: '2026-12-05', user_name: '鈴木', reason: 'past' },
            }),
            item({
              seq: 5,
              status: 'failed',
              content: { reason: 'no_rpa_result' },
              error_msg: 'RPA から結果が返らなかった（要目視）',
            }),
          ],
        }),
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    expect(
      await screen.findByText('済み 1 件・失敗 2 件・結果不明 1 件（要目視）・飛ばした 1 件'),
    ).toBeInTheDocument();
    const problems = screen.getByTestId('record-problems');
    const lines = within(problems).getAllByRole('listitem');
    expect(lines).toHaveLength(3);
    expect(lines[0]).toHaveTextContent(
      '失敗12/8 09:00 山田花子 様カイポケで利用者の名前が見つかりません',
    );
    expect(lines[1]).toHaveTextContent('結果不明（要目視）12/9 10:30 佐藤一郎 様');
    expect(lines[1]).not.toHaveTextContent('失敗');
    expect(lines[2]).toHaveTextContent('飛ばした12/5 鈴木 様今日と過ぎた日なので、送っていません');
    expect(problems).toHaveTextContent('ほかに 1 行あります。［詳しく］で全部を見られます。');
    expect(problems.textContent).not.toMatch(/RPA/);
  });

  it('結果不明の行の理由は BE が言い換えた「送ったが、書けたか分からない」を出し、止めて送っていない行は失敗', async () => {
    serve({
      items: [
        job({
          items: [
            item({
              seq: 1,
              status: 'unknown',
              content: { date: '2026-12-08', user_name: '山田花子', reason: 'register_failed' },
              error_msg: '変更を送ったが、書けたか分からない（要目視）',
            }),
            item({
              seq: 2,
              status: 'failed',
              content: {
                date: '2026-12-09',
                user_name: '佐藤一郎',
                reason: 'not_attempted_after_unknown',
              },
              error_msg: '前の行が書けたか分からないため送っていない',
            }),
          ],
        }),
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    expect(
      await screen.findByText('済み 0 件・失敗 1 件・結果不明 1 件（要目視）'),
    ).toBeInTheDocument();
    const lines = within(screen.getByTestId('record-problems')).getAllByRole('listitem');
    expect(lines[0]).toHaveTextContent(
      '結果不明（要目視）12/8 山田花子 様変更を送ったが、書けたか分からない（要目視）',
    );
    expect(lines[0]).not.toHaveTextContent('登録が終わりませんでした');
    expect(lines[1]).toHaveTextContent(
      '失敗12/9 佐藤一郎 様前の行が書けたか分からないので、送っていません',
    );
  });

  it('行の結果が無い記録は、BE が outcome を足した明細から 失敗 / 結果不明 / 飛ばした を数え直す', async () => {
    serve({
      items: [
        job({
          result_summary: {
            result: {
              success: 1,
              failed: 3, // RPA の failed は error の行も含む
              skipped: 0,
              details: [
                { user: 'A', date: '3', action: 'add', status: 'success', outcome: 'success' },
                { user: 'B', date: '4', action: 'edit', status: 'error', outcome: 'unknown' },
                { user: 'C', date: '5', action: 'add', status: 'failed', outcome: 'failed' },
                {
                  user: 'D',
                  date: '6',
                  action: 'add',
                  status: 'skipped',
                  reason: 'not_attempted_page_broken',
                  outcome: 'failed',
                },
              ],
            },
          },
        }),
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    const text = await screen.findByText('済み 1 件・失敗 2 件・結果不明 1 件（要目視）');
    expect(text.className).toContain('text-error');
  });

  it('outcome の無い古い明細でも status=error は結果不明・明細も unknown も無ければ件数のまま', () => {
    expect(
      recordResultText({
        status: 'completed',
        result_summary: {
          result: { details: [{ user: 'B', date: '4', action: 'delete', status: 'error' }] },
        },
        items: [],
      }),
    ).toBe('済み 0 件・結果不明 1 件（要目視）');
    expect(
      recordResultText({
        status: 'completed',
        result_summary: { result: { success: 2, failed: 3, unknown: 1, skipped: 0 } },
        items: [],
      }),
    ).toBe('済み 2 件・失敗 2 件・結果不明 1 件（要目視）');
    expect(
      recordResultText({
        status: 'completed',
        result_summary: { result: { success: 2, failed: 1, skipped: 0 } },
        items: [],
      }),
    ).toBe('済み 2 件・失敗 1 件');
  });
  it('行の結果が無い記録も、明細の失敗・結果不明を 3 行まで理由つきで出す', async () => {
    serve({
      items: [
        job({
          result_summary: {
            result: {
              details: [
                { user: 'A', date: '2026-12-08', status: 'success', outcome: 'success' },
                {
                  user: 'B',
                  date: '2026-12-09',
                  status: 'error',
                  outcome: 'unknown',
                  reason_label: '変更を送ったが、書けたか分からない（要目視）',
                },
                {
                  user: 'C',
                  date: '10',
                  status: 'failed',
                  outcome: 'failed',
                  reason_label: 'カイポケに利用者が見つからない（氏名表記の違い等）',
                },
                { user: 'D', date: '11', status: 'skipped', outcome: 'skipped' },
                {
                  user: 'E',
                  date: '12',
                  status: 'failed',
                  outcome: 'failed',
                  reason_label: 'RPA error',
                },
                { user: 'F', date: '13', status: 'error', outcome: 'unknown' },
              ],
            },
          },
        }),
      ],
      total: 1,
      limit: 20,
      offset: 0,
    });
    render(wrap(<KaipokeJobsList />));
    const problems = await screen.findByTestId('record-problems');
    const lines = within(problems).getAllByRole('listitem');
    expect(lines).toHaveLength(3);
    expect(lines[0]).toHaveTextContent(
      '結果不明（要目視）12/9 B変更を送ったが、書けたか分からない（要目視）',
    );
    expect(within(lines[0]!).getByText('結果不明（要目視）').className).toContain(
      'text-warning-strong',
    );
    expect(lines[1]).toHaveTextContent(
      '失敗10日 Cカイポケに利用者が見つからない（氏名表記の違い等）',
    );
    expect(within(lines[1]!).getByText('失敗').className).toContain('text-error');
    expect(lines[2]).toHaveTextContent('失敗12日 E理由が分かりません');
    expect(problems).toHaveTextContent('ほかに 1 行あります。［詳しく］で全部を見られます。');
    expect(problems.textContent).not.toMatch(/RPA|11日 D/);
  });
});
