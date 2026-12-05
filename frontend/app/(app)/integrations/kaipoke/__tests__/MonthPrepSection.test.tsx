/**
 * 「月末の準備」の手順の札 (renkei-page-redesign-design-2026-12-05.md §3-2・§11)。
 *
 * - 月の欄は来月〜3 か月先だけ。選んだ月を 1・2・3 の札へ渡す。
 * - 札の状態：1 が済むまで 2 は「まだ」(カイポケで先に展開したときは開ける)。
 * - 3 は今日の同期の旗が ON の拠点があるときだけ。
 * - 動いている操作の進み具合と［止める］は、その操作の札の中に出す。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

const state = vi.hoisted(() => ({
  expand: {} as Record<string, { expanded: boolean; jobStatus?: string }>,
  offices: [] as Array<{ id: string; name: string }>,
  weeklyArgs: [] as unknown[],
  expandProps: [] as unknown[],
  syncProps: [] as unknown[],
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useExpandStatus: (month: string) => ({ data: state.expand[month] ?? { expanded: false } }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  useDailySyncOffices: () => state.offices,
}));
vi.mock('../_components/ExpandMonthPanel', () => ({
  ExpandMonthPanel: (props: { month: string; variant: string }) => {
    state.expandProps.push(props);
    return <div data-testid="expand-panel">{`${props.month}:${props.variant}`}</div>;
  },
}));
vi.mock('../_components/DailySyncMonthsCard', () => ({
  DailySyncMonthsCard: (props: { month: string }) => {
    state.syncProps.push(props);
    return <div data-testid="daily-sync-card">{props.month}</div>;
  },
}));
vi.mock('../_components/useWeeklyApply', () => ({
  useWeeklyApply: (args: { targetMonth: string }) => {
    state.weeklyArgs.push(args);
    return { weekStart: new Date(2027, 0, 4), targetMonth: args.targetMonth };
  },
}));
vi.mock('../_components/WeeklyApplyControls', () => ({
  WeeklyApplyControls: ({ vm }: { vm: { targetMonth: string } }) => (
    <div data-testid="weekly-controls">{vm.targetMonth}</div>
  ),
}));
vi.mock('../_components/WeeklyApplyCalendar', () => ({
  WeeklyApplyCalendar: () => <div data-testid="weekly-calendar" />,
}));

import { MonthPrepSection } from '../_components/MonthPrepSection';
import { expandableMonths } from '../_components/expandMonth';

const MONTHS = expandableMonths();
const FIRST = MONTHS[0] as string;

function renderPrep(live: unknown = undefined, onStop = vi.fn()) {
  return render(
    <MonthPrepSection
      running={Boolean((live as { running?: boolean } | undefined)?.running)}
      credentialsConfigured
      live={live as never}
      stopPending={false}
      onStop={onStop}
    />,
  );
}

beforeEach(() => {
  state.expand = {};
  state.offices = [];
  state.weeklyArgs = [];
  state.expandProps = [];
  state.syncProps = [];
});

describe('MonthPrepSection', () => {
  it('月の欄は来月から 3 か月先だけで、選んだ月を 1 の札へ渡す', () => {
    renderPrep();
    const options = within(screen.getByLabelText('月')).getAllByRole('option');
    expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual(MONTHS);
    expect(screen.getByTestId('expand-panel')).toHaveTextContent(`${FIRST}:step`);
    fireEvent.change(screen.getByLabelText('月'), { target: { value: MONTHS[2] } });
    expect(screen.getByTestId('expand-panel')).toHaveTextContent(`${MONTHS[2]}:step`);
  });

  it('1 が済んでいないと、2 は「まだ」で畳み、カイポケで先に展開したときは開ける', () => {
    renderPrep();
    expect(screen.getByTestId('prep-step-1')).toHaveAttribute('data-state', 'now');
    const step2 = screen.getByTestId('prep-step-2');
    expect(step2).toHaveAttribute('data-state', 'todo');
    expect(step2).toHaveTextContent('1 が済むと押せます。');
    expect(screen.queryByTestId('weekly-controls')).toBeNull();
    fireEvent.click(within(step2).getByRole('button', { name: /ここを開く/ }));
    expect(screen.getByTestId('prep-step-2')).toHaveAttribute('data-state', 'now');
    expect(screen.getByTestId('weekly-controls')).toHaveTextContent(FIRST);
  });

  it('1 が済んだ月は 1 が「済み」・2 が「いま」で、2 は選んだ月の週だけを扱う', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    renderPrep();
    expect(screen.getByTestId('prep-step-1')).toHaveAttribute('data-state', 'done');
    expect(screen.getByTestId('prep-step-2')).toHaveAttribute('data-state', 'now');
    expect(state.weeklyArgs.at(-1)).toMatchObject({ targetMonth: FIRST });
  });

  it('展開が動いている間は 1 を「済み」にしない', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'running' };
    renderPrep();
    expect(screen.getByTestId('prep-step-1')).toHaveAttribute('data-state', 'now');
  });

  it('今日の同期の旗が OFF なら 3 の札を出さず、ON なら選んだ月を渡す', () => {
    const { unmount } = renderPrep();
    expect(screen.queryByTestId('prep-step-3')).toBeNull();
    unmount();
    state.offices = [{ id: 'o1', name: '稲毛' }];
    renderPrep();
    expect(screen.getByTestId('prep-step-3')).toBeInTheDocument();
    expect(screen.getByTestId('daily-sync-card')).toHaveTextContent(FIRST);
  });

  it('番号は 1・2・3 だけで、丸数字や 01 を使わない', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    const { container } = renderPrep();
    expect(screen.getByRole('heading', { name: '1 展開する' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '2 月の予定を送る' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '3 この月の同期を始める' })).toBeInTheDocument();
    // (「2027-01」のような月の値は除く)
    expect(container.textContent).not.toMatch(/[①②③④❶❷❸]|(?<![-\d])0[1-4](?!\d)/);
  });

  it('展開が動いている間は、1 の札の中に進み具合と［止める］を出す', () => {
    const onStop = vi.fn();
    renderPrep(
      {
        reachable: true,
        running: true,
        command: 'expand',
        processed: 42,
        total: 118,
        logs: [],
        latestJob: { params: { op: 'expand' } },
      },
      onStop,
    );
    const step1 = screen.getByTestId('prep-step-1');
    expect(within(step1).getByTestId('running-progress')).toHaveTextContent(
      '月の展開をしています（42 / 118）',
    );
    expect(within(screen.getByTestId('prep-step-2')).queryByTestId('running-progress')).toBeNull();
    fireEvent.click(within(step1).getByRole('button', { name: '止める' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '止める' }));
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('事務の方の手順を、月の締めは連携の画面で行う形で出す', () => {
    renderPrep();
    expect(screen.getByTestId('prep-checklist')).toHaveTextContent(
      'この画面の「月の締め：実績を合わせる」で',
    );
  });
});
