/**
 * 連携の画面の［この月の同期を始める］(今日の同期): 月ごとの状態・始める・もう一度始めるの確かめ・
 * 実績の同期を始める・もう一度始める必要がある月の知らせ・進み具合を読めなかったとき。
 * 旗が ON の拠点が無ければ出さない。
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
    job: { data: undefined, isError: false, error: null } as {
      data: unknown;
      isError: boolean;
      error: Error | null;
    },
    toastError: vi.fn(),
  },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: state.toastError } }));
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  dailySyncMonthsKey: (id: string | null) => ['daily-sync-months', id],
  useDailySyncOffices: () => state.offices,
  useDailySyncMonths: () => ({ data: state.overview, isError: false }),
  useDailySyncMonthJob: () => state.job,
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
  state.toastError.mockReset();
  state.job = { data: undefined, isError: false, error: null };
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

  it('もう始めた月は、確かめてからもう一度始める', async () => {
    const user = userEvent.setup();
    state.monthMutate.mockImplementation((vars, opts) => {
      if (!vars.reseed) {
        opts.onSuccess({ job_id: null, needs_reseed_confirm: true, state: OVERVIEW.months[0] });
      }
    });
    render(<DailySyncMonthsCard />);
    const rows = screen.getAllByRole('listitem');
    await user.click(within(rows[0]!).getByRole('button', { name: 'もう一度始める…' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('2026年12月の同期をもう一度始めますか')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'もう一度始める' }));
    expect(state.monthMutate.mock.calls[1]?.[0]).toEqual({
      officeId: 'o1',
      month: '2026-12',
      reseed: true,
    });
  });

  it('基準を進められなかった月は、もう一度始める必要があると出す', () => {
    state.overview = {
      ...OVERVIEW,
      months: [{ ...OVERVIEW.months[0]!, needs_reseed: true }, OVERVIEW.months[1]!],
    };
    render(<DailySyncMonthsCard />);
    const rows = screen.getAllByRole('listitem');
    expect(within(rows[0]!).getByText('この月はもう一度始める必要があります')).toBeInTheDocument();
    expect(within(rows[1]!).queryByText('この月はもう一度始める必要があります')).toBeNull();
  });

  it('進み具合を読めなかったら、ジョブを手放してボタンを戻し、知らせる', async () => {
    const user = userEvent.setup();
    state.monthMutate.mockImplementation((_vars, opts) => {
      opts.onSuccess({ job_id: 'job-1', needs_reseed_confirm: false, state: OVERVIEW.months[1] });
    });
    const { rerender } = render(<DailySyncMonthsCard />);
    const start = () =>
      within(screen.getAllByRole('listitem')[1]!).getByRole('button', {
        name: 'この月の同期を始める',
      });
    await user.click(start());
    expect(start()).toBeDisabled();
    expect(screen.getByText('カイポケの予定を読んでいます…')).toBeInTheDocument();

    state.job = { data: undefined, isError: true, error: new Error('Internal Server Error') };
    rerender(<DailySyncMonthsCard />);
    expect(state.toastError).toHaveBeenCalledTimes(1);
    expect(start()).toBeEnabled();
    expect(screen.queryByText('カイポケの予定を読んでいます…')).toBeNull();
  });

  it('実績の同期を始める', async () => {
    const user = userEvent.setup();
    render(<DailySyncMonthsCard />);
    await user.click(screen.getByRole('button', { name: '実績の同期を始める' }));
    expect(state.actualMutate.mock.calls[0]?.[0]).toEqual({ officeId: 'o1', reseed: false });
  });

  it('月末の準備の 3 (month を渡す) は選んだ月を前に出し、ほかの月と実績は［詳しく］の中', async () => {
    const user = userEvent.setup();
    render(<DailySyncMonthsCard month="2027-01" />);
    expect(screen.queryByRole('heading', { name: '今日の同期を始める' })).toBeNull();
    const details = screen.getByText('詳しく（ほかの月・実績の同期）').closest('details')!;
    // 選んだ月の行は［詳しく］の外
    const lists = screen.getAllByRole('list');
    expect(within(lists[0]!).getByText('2027年1月')).toBeInTheDocument();
    expect(within(lists[0]!).queryByText('2026年12月')).toBeNull();
    // ほかの月と実績は［詳しく］の中に残す (いまの月もここから始められる)
    expect(within(details).getByText('2026年12月')).toBeInTheDocument();
    expect(within(details).getByRole('button', { name: '実績の同期を始める' })).toBeInTheDocument();
    await user.click(within(lists[0]!).getByRole('button', { name: 'この月の同期を始める' }));
    expect(state.monthMutate.mock.calls[0]?.[0]).toEqual({
      officeId: 'o1',
      month: '2027-01',
      reseed: false,
    });
  });
});
