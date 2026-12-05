/**
 * 「仕組みのようす」の記録の［詳しく］(renkei-page-redesign §3-5)。
 * やったこと・結果・押した人と行ごとの理由をふつうの言葉で出し、英語の状態や「ジョブ」を出さない。
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

/** 試験ごとに記録を差し替える (null = 下の行の結果がある記録)。 */
const holder = vi.hoisted(() => ({ job: null as Record<string, unknown> | null }));

vi.mock('next/navigation', () => ({
  useParams: () => ({ id: '00000000-0000-4000-8000-000000000001' }),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/admin-users', () => ({
  useAdminUsers: () => ({
    data: { items: [{ id: 'u1', display_name: '事務A', username: 'jimu-a' }] },
  }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeJob: () => ({
    isLoading: false,
    isError: false,
    data: holder.job ?? {
      id: '00000000-0000-4000-8000-000000000001',
      job_type: 'push',
      status: 'completed',
      week_start: '2026-12-07',
      params: { op: 'apply', week_start: '2026-12-07' },
      result_summary: null,
      created_by_user_id: 'u1',
      created_at: '2026-12-04T07:50:00Z',
      updated_at: '2026-12-04T07:52:00Z',
      started_at: '2026-12-04T07:50:00Z',
      completed_at: '2026-12-04T07:52:00Z',
      items: [
        {
          id: 'i1',
          job_id: 'j',
          seq: 1,
          status: 'success',
          content: { date: '2026-12-08', start: '09:00', user_name: '山田花子' },
          error_msg: null,
          created_at: '',
          updated_at: '',
        },
        {
          id: 'i2',
          job_id: 'j',
          seq: 2,
          status: 'unknown',
          content: {
            date: '2026-12-09',
            start: '10:30',
            user_name: '佐藤一郎',
            reason: 'verify_failed',
          },
          error_msg: null,
          created_at: '',
          updated_at: '',
        },
      ],
    },
  }),
  useCancelKaipokeJob: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
}));
vi.mock('@/components/integrations/SyncReportButton', () => ({
  SyncReportButton: () => <button type="button">A4</button>,
}));
vi.mock('@/components/integrations/PlanActualReportButton', () => ({
  PlanActualReportButton: () => null,
}));

import KaipokeJobDetailPage from '../page';

describe('やったことの詳しい記録', () => {
  it('ふつうの言葉で出し、書けたか分からない行は「結果不明（要目視）」にする', () => {
    const { container } = render(<KaipokeJobDetailPage />);
    expect(
      screen.getByRole('heading', {
        name: 'やったことの詳しい記録：⇧ カイポケへ送る（12/7 の週）',
      }),
    ).toBeInTheDocument();
    expect(screen.getByText('事務A')).toBeInTheDocument();
    expect(screen.getByText('済み 1 件・結果不明 1 件（要目視）')).toBeInTheDocument();
    const rows = screen.getAllByRole('row');
    expect(within(rows[2]!).getByText('結果不明（要目視）')).toBeInTheDocument();
    expect(rows[2]).toHaveTextContent('書けたか確かめられませんでした');
    expect(screen.getByRole('link', { name: 'カイポケ連携の画面へ戻る' })).toHaveAttribute(
      'href',
      '/integrations/kaipoke',
    );
    // 元の記録は畳んだ欄の中だけ。見える言葉に英語の状態や「ジョブ」を出さない
    const details = container.querySelector('details');
    const visible = (container.textContent ?? '').replace(details?.textContent ?? '', '');
    expect(visible).not.toMatch(/ジョブ|completed|push|items|seq|キャンセル/);
  });

  it('行の結果が無い古い記録は、BE が outcome と理由を足した明細で出し、結果不明を失敗と分ける', () => {
    holder.job = {
      id: '00000000-0000-4000-8000-000000000001',
      job_type: 'push',
      status: 'completed',
      week_start: '2026-12-07',
      params: { op: 'apply', week_start: '2026-12-07' },
      result_summary: {
        result: {
          success: 1,
          failed: 2,
          details: [
            { user: 'A', date: '8', action: 'add', status: 'success', outcome: 'success' },
            {
              user: 'B',
              date: '9',
              action: 'edit',
              status: 'error',
              reason: 'register_failed',
              outcome: 'unknown',
              reason_label: '変更を送ったが、書けたか分からない（要目視）',
            },
            {
              user: 'C',
              date: '10',
              action: 'add',
              status: 'failed',
              reason: 'user_not_found',
              outcome: 'failed',
              reason_label: 'カイポケに利用者が見つからない（氏名表記の違い等）',
            },
          ],
        },
      },
      created_by_user_id: 'u1',
      created_at: '2026-12-04T07:50:00Z',
      updated_at: '2026-12-04T07:52:00Z',
      started_at: '2026-12-04T07:50:00Z',
      completed_at: '2026-12-04T07:52:00Z',
      items: [],
    };
    try {
      render(<KaipokeJobDetailPage />);
      expect(screen.getByText('済み 1 件・失敗 1 件・結果不明 1 件（要目視）')).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: '行ごとの結果（3 行）' })).toBeInTheDocument();
      const rowB = screen.getByText('9日 B').closest('tr') as HTMLElement;
      const status = within(rowB).getByText('結果不明（要目視）');
      expect(status.className).toContain('text-warning-strong');
      expect(status.className).not.toContain('text-error');
      expect(rowB).toHaveTextContent('変更を送ったが、書けたか分からない（要目視）');
      const rowC = screen.getByText('10日 C').closest('tr') as HTMLElement;
      expect(within(rowC).getByText('失敗').className).toContain('text-error');
      expect(screen.queryByText('register_failed')).not.toBeInTheDocument();
      expect(screen.queryByText('行ごとの結果は残っていません。')).not.toBeInTheDocument();
    } finally {
      holder.job = null;
    }
  });
  it('明細の日付は ISO なら「M/D」、日の数だけなら「N日」で出す', () => {
    holder.job = {
      id: '00000000-0000-4000-8000-000000000001',
      job_type: 'push',
      status: 'completed',
      week_start: '2026-12-07',
      params: { op: 'apply', week_start: '2026-12-07' },
      result_summary: {
        result: {
          details: [
            { user: 'A', date: '2026-12-09', status: 'failed', outcome: 'failed' },
            { user: 'B', date: '9', status: 'success', outcome: 'success' },
          ],
        },
      },
      created_by_user_id: 'u1',
      created_at: '2026-12-04T07:50:00Z',
      updated_at: '2026-12-04T07:52:00Z',
      started_at: '2026-12-04T07:50:00Z',
      completed_at: '2026-12-04T07:52:00Z',
      items: [],
    };
    try {
      render(<KaipokeJobDetailPage />);
      expect(screen.getByText('12/9 A')).toBeInTheDocument();
      expect(screen.getByText('9日 B')).toBeInTheDocument();
      expect(screen.queryByText(/2026-12-09日/)).not.toBeInTheDocument();
    } finally {
      holder.job = null;
    }
  });
});
