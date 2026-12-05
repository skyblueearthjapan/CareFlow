/**
 * 連携の画面の［この月の同期を始める］(今日の同期): 月ごとの状態・始める・始め直すの確かめ・
 * 実績の同期を始める。旗が ON の拠点が無ければ出さない。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import type { MonthsOverview } from '@/lib/queries/dailySync';

const { state } = vi.hoisted(() => ({
  state: {
    offices: [] as Array<{ id: string; name: string }>,
    overview: undefined as MonthsOverview | undefined,
    monthMutate: vi.fn(),
    actualMutate: vi.fn(),
  },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  dailySyncMonthsKey: (id: string | null) => ['daily-sync-months', id],
  useDailySyncOffices: () => state.offices,
  useDailySyncMonths: () => ({ data: state.overview, isError: false }),
  useDailySyncMonthJob: () => ({ data: undefined }),
  useStartDailySyncMonth: () => ({ mutate: state.monthMutate, isPending: false }),
  useStartDailySyncActual: () => ({ mutate: state.actualMutate, isPending: false }),
}));

import { DailySyncMonthsCard, countsText } from '../_components/DailySyncMonthsCard';

const OVERVIEW: MonthsOverview = {
  today: '2026-12-07',
  running_job_id: null,
  actual: { started: false, setting: null },
  months: [
    {
      month: '2026-12',
      started: true,
      base_rows: 4,
      setting: {
        effective_date: '2026-12-01',
        started_at: '2026-12-05T01:00:00Z',
        started_by_user_id: null,
        counts: { paired: 10, differs: 1, local_only: 2, kaipoke_only: 0 },
      },
    },
    { month: '2027-01', started: false, base_rows: 0, setting: null },
  ],
};

beforeEach(() => {
  state.offices = [{ id: 'o1', name: '稲毛' }];
  state.overview = OVERVIEW;
  state.monthMutate.mockReset();
  state.actualMutate.mockReset();
});

describe('DailySyncMonthsCard', () => {
  it('結んだ数の説明', () => {
    expect(countsText({ paired: 10, differs: 1, local_only: 2, kaipoke_only: 3 })).toBe(
      'そろった 10 件・向き不明 6 件',
    );
    expect(countsText(null)).toBe('');
  });

  it('旗が ON の拠点が無ければ出さない', () => {
    state.offices = [];
    const { container } = render(<DailySyncMonthsCard />);
    expect(container).toBeEmptyDOMElement();
  });

  it('月ごとの状態を出し、まだの月を始める', async () => {
    const user = userEvent.setup();
    render(<DailySyncMonthsCard />);
    const rows = screen.getAllByRole('listitem');
    expect(within(rows[0]!).getByText('始めました')).toBeInTheDocument();
    expect(within(rows[0]!).getByText(/そろった 10 件・向き不明 3 件/)).toBeInTheDocument();
    expect(within(rows[1]!).getByText('まだです')).toBeInTheDocument();
    await user.click(within(rows[1]!).getByRole('button', { name: 'この月の同期を始める' }));
    expect(state.monthMutate.mock.calls[0]?.[0]).toEqual({
      officeId: 'o1',
      month: '2027-01',
      reseed: false,
    });
  });

  it('もう始めた月は、確かめてから始め直す', async () => {
    const user = userEvent.setup();
    state.monthMutate.mockImplementation((vars, opts) => {
      if (!vars.reseed) {
        opts.onSuccess({ job_id: null, needs_reseed_confirm: true, state: OVERVIEW.months[0] });
      }
    });
    render(<DailySyncMonthsCard />);
    const rows = screen.getAllByRole('listitem');
    await user.click(within(rows[0]!).getByRole('button', { name: '始め直す…' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('2026年12月の同期を始め直しますか')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: '始め直す' }));
    expect(state.monthMutate.mock.calls[1]?.[0]).toEqual({
      officeId: 'o1',
      month: '2026-12',
      reseed: true,
    });
  });

  it('実績の同期を始める', async () => {
    const user = userEvent.setup();
    render(<DailySyncMonthsCard />);
    await user.click(screen.getByRole('button', { name: '実績の同期を始める' }));
    expect(state.actualMutate.mock.calls[0]?.[0]).toEqual({ officeId: 'o1', reseed: false });
  });
});
