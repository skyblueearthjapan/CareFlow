/**
 * 「今月のようす」(読むだけ・renkei-page-redesign §3-3) と、動いている操作の札の決め方 (§3-6)。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const state = vi.hoisted(() => ({
  offices: [] as Array<{ id: string; name: string }>,
  jobs: [] as unknown[],
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useExpandStatus: (month: string) => ({
    data: month.endsWith('-12')
      ? { expanded: true, expandedAt: '2026-11-28T15:20:00' }
      : { expanded: false },
    isLoading: false,
    isError: false,
  }),
  useKaipokeJobs: () => ({ data: { items: state.jobs } }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  useDailySyncOffices: () => state.offices,
  useDailySyncMonths: (id: string | null) => ({
    data: id
      ? {
          months: [
            { month: '2026-12', started: true },
            { month: '2027-01', started: false },
          ],
        }
      : undefined,
  }),
}));

import { MonthStatusCard, currentAndNextMonth, lastDone } from '../_components/MonthStatusCard';
import { runningLabel, runningTarget } from '../_components/RunningProgress';

function job(op: string, status: string, completed_at: string) {
  return { id: op + completed_at, status, params: { op }, completed_at, created_at: completed_at };
}

beforeEach(() => {
  state.offices = [];
  state.jobs = [];
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-12-05T10:00:00+09:00'));
});

describe('今月のようす', () => {
  it('JST の今月と来月', () => {
    expect(currentAndNextMonth(new Date('2026-12-31T16:00:00Z'))).toEqual(['2027-01', '2027-02']);
    expect(currentAndNextMonth(new Date('2026-12-05T01:00:00Z'))).toEqual(['2026-12', '2027-01']);
  });

  it('最近の「済み」だけを拾う', () => {
    const jobs = [
      job('apply', 'failed', '2026-12-05T01:00:00'),
      job('apply', 'completed', '2026-12-04T16:52:00'),
    ];
    expect(lastDone(jobs as never, new Set(['apply']))).toBe('12/4 16:52');
    expect(lastDone([] as never, new Set(['apply']))).toBeNull();
  });

  it('今月と来月の展開と、最近送った・取り込んだを出し、書くボタンを置かない', () => {
    state.jobs = [
      job('smart-apply', 'completed', '2026-12-05T10:12:00'),
      job('apply', 'completed', '2026-12-04T16:52:00'),
    ];
    render(<MonthStatusCard />);
    const card = screen.getByTestId('month-status');
    expect(card).toHaveTextContent('2026 年 12 月展開：済み（11/28 15:20）');
    expect(card).toHaveTextContent('2027 年 1 月展開：まだです');
    expect(screen.getByTestId('month-status-recent')).toHaveTextContent(
      '最近カイポケへ送った：12/4 16:52',
    );
    expect(screen.getByTestId('month-status-recent')).toHaveTextContent(
      '最近カイポケから取り込んだ：12/5 10:12',
    );
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getAllByRole('link', { name: 'スケジュールで見る →' })[0]).toHaveAttribute(
      'href',
      '/schedule',
    );
    // 旗が OFF なら同期の状態は出さない
    expect(card.textContent).not.toContain('この月の同期');
  });

  it('旗が ON の拠点があれば、月ごとの同期の状態も出す', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    render(<MonthStatusCard />);
    const card = screen.getByTestId('month-status');
    expect(card).toHaveTextContent('この月の同期：始めました');
    expect(card).toHaveTextContent('この月の同期：まだです');
  });
});

describe('動いている操作の札', () => {
  const base = { reachable: true, running: true, logs: [] };
  it('展開は 1、送る・読んで確かめるは 2、取り込みは困ったとき、ほかは決めない', () => {
    expect(runningTarget({ ...base, latestJob: { params: { op: 'expand' } } } as never)).toBe(
      'prep-expand',
    );
    expect(runningTarget({ ...base, latestJob: { params: { op: 'diff-local' } } } as never)).toBe(
      'prep-send',
    );
    expect(runningTarget({ ...base, command: 'apply', latestJob: null } as never)).toBe(
      'prep-send',
    );
    expect(
      runningTarget({ ...base, latestJob: { params: { op: 'smart-preview' } } } as never),
    ).toBe('trouble-replace');
    expect(
      runningTarget({ ...base, latestJob: { params: { op: 'plan-actual-compare' } } } as never),
    ).toBeNull();
    expect(runningTarget({ ...base, running: false } as never)).toBeNull();
  });

  it('名前はふつうの言葉 (英語のコマンド名を出さない)', () => {
    expect(runningLabel({ ...base, command: 'individual_tasks' } as never)).toBe('イベントを読む');
    expect(runningLabel({ ...base, command: 'something_new' } as never)).toBe(
      'カイポケとのやり取り',
    );
  });
});
