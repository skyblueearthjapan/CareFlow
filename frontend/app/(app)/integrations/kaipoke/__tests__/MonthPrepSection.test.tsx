/**
 * 「月末の準備」の手順の札 (renkei-page-redesign-design-2026-12-05.md §3-2・§11)。
 *
 * - 月の欄はいまの月＋来月〜3 か月先。選んだ月を 1・2・3 の札へ渡す。いまの月は 2 で送るだけ (PO 12/5)。
 * - 札の状態：1 が済むまで 2 は「まだ」(カイポケで先に展開したときは開ける)。
 * - 3 は今日の同期の旗が ON の拠点があるときだけ。始めた月は「済み」、1 が済むまではボタンを出さない。
 * - 動いている操作の進み具合と［止める］は、その操作の札の中に出す。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';

import type * as MonthSendPanelModule from '../_components/MonthSendPanel';

const state = vi.hoisted(() => ({
  expand: {} as Record<string, { expanded: boolean; jobStatus?: string }>,
  offices: [] as Array<{ id: string; name: string }>,
  syncMonths: [] as Array<{ month: string; started: boolean }>,
  weeklyArgs: [] as unknown[],
  expandProps: [] as unknown[],
  syncProps: [] as unknown[],
  monthSend: null as null | {
    active: { month: string; state: string; scheduled_at?: string | null } | null;
    step: {
      state: string;
      last_sent_at: string | null;
      changed_after: boolean;
      run_state?: string | null;
      totals?: Record<string, number> | null;
      excluded?: Record<string, number>;
    };
  },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: 'admin' } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useExpandStatus: (month: string) => ({ data: state.expand[month] ?? { expanded: false } }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  useDailySyncOffices: () => state.offices,
  useDailySyncMonths: (id: string | null) => ({
    data: id ? { months: state.syncMonths } : undefined,
  }),
}));
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: () => ({ data: state.monthSend ?? undefined }),
  isMonthSendActive: (run: { state: string } | null | undefined) =>
    run?.state === 'running' || run?.state === 'scheduled',
}));
vi.mock('../_components/MonthSendPanel', async (importOriginal) => ({
  ...(await importOriginal<typeof MonthSendPanelModule>()),
  MonthSendPanel: (props: { month: string }) => (
    <div data-testid="month-send-panel">{props.month}</div>
  ),
}));
vi.mock('@/lib/format/when', () => ({
  fmtWhen: (iso: string | null | undefined) => (iso ? '12/5 10:31' : null),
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
import { currentMonth, expandableMonths } from '../_components/expandMonth';

const MONTHS = expandableMonths();
const FIRST = MONTHS[0] as string;
const CURRENT = currentMonth();

function Harness({
  live,
  onStop,
  onSendOpenChange,
}: {
  live: unknown;
  onStop: () => void;
  onSendOpenChange?: (open: boolean) => void;
}) {
  const [month, setMonth] = useState(FIRST);
  return (
    <MonthPrepSection
      month={month}
      onMonthChange={setMonth}
      onSendOpenChange={onSendOpenChange}
      running={Boolean((live as { running?: boolean } | undefined)?.running)}
      credentialsConfigured
      live={live as never}
      stopPending={false}
      onStop={onStop}
    />
  );
}

function renderPrep(
  live: unknown = undefined,
  onStop = vi.fn(),
  onSendOpenChange?: (open: boolean) => void,
) {
  return render(<Harness live={live} onStop={onStop} onSendOpenChange={onSendOpenChange} />);
}

beforeEach(() => {
  state.expand = {};
  state.monthSend = null;
  state.offices = [];
  state.syncMonths = [];
  state.weeklyArgs = [];
  state.expandProps = [];
  state.syncProps = [];
});

describe('MonthPrepSection', () => {
  it('月の欄はいまの月＋来月から 3 か月先で、既定は来月・選んだ月を 1 の札へ渡す', () => {
    renderPrep();
    const options = within(screen.getByLabelText('月')).getAllByRole('option');
    expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual([CURRENT, ...MONTHS]);
    expect(options[0]).toHaveTextContent('いまの月・送るだけ');
    expect(screen.getByLabelText('月')).toHaveValue(FIRST);
    expect(screen.getByTestId('expand-panel')).toHaveTextContent(`${FIRST}:step`);
    fireEvent.change(screen.getByLabelText('月'), { target: { value: MONTHS[2] } });
    expect(screen.getByTestId('expand-panel')).toHaveTextContent(`${MONTHS[2]}:step`);
  });

  it('いまの月を選ぶと、1 は「対象外」で展開を出さず、2 で送れる', () => {
    const onSendOpenChange = vi.fn();
    renderPrep(undefined, vi.fn(), onSendOpenChange);
    expect(onSendOpenChange).toHaveBeenLastCalledWith(false);
    fireEvent.change(screen.getByLabelText('月'), { target: { value: CURRENT } });
    const step1 = screen.getByTestId('prep-step-1');
    expect(step1).toHaveAttribute('data-state', 'skip');
    expect(step1).toHaveTextContent('対象外');
    expect(within(step1).queryByTestId('expand-panel')).toBeNull();
    expect(screen.getByTestId('prep-step-2')).toHaveAttribute('data-state', 'now');
    expect(screen.getByTestId('weekly-controls')).toHaveTextContent(CURRENT);
    expect(onSendOpenChange).toHaveBeenLastCalledWith(true);
  });

  it('1 が済んでいないと、2 は「まだ」で畳み、カイポケで先に展開したときは開ける', () => {
    renderPrep();
    expect(screen.getByTestId('prep-step-1')).toHaveAttribute('data-state', 'now');
    const step2 = screen.getByTestId('prep-step-2');
    expect(step2).toHaveAttribute('data-state', 'todo');
    expect(step2).toHaveTextContent('1 が済むと開きます。');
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

  it('2 はまとめて送る札を出し、週ごとに送るは［詳しく］の中に残す', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    renderPrep();
    const step2 = screen.getByTestId('prep-step-2');
    expect(within(step2).getByTestId('month-send-panel')).toHaveTextContent(FIRST);
    const weekly = within(step2).getByTestId('prep-send-weekly');
    expect(weekly.tagName).toBe('DETAILS');
    expect(weekly).not.toHaveAttribute('open');
    expect(weekly).toHaveTextContent('週ごとに送る（詳しく）');
  });

  it('まとめて送った後に変えていなければ 2 は「済み」、変えていれば送った日時を出す', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    state.monthSend = {
      active: null,
      step: { state: 'done', last_sent_at: '2026-12-05T10:31:00+09:00', changed_after: false },
    };
    const { unmount } = renderPrep();
    expect(screen.getByTestId('prep-step-2')).toHaveAttribute('data-state', 'done');
    expect(screen.getByTestId('prep-step-2')).toHaveTextContent('12/5 10:31 に');
    unmount();

    state.monthSend = {
      active: null,
      step: { state: 'not_done', last_sent_at: '2026-12-05T10:31:00+09:00', changed_after: true },
    };
    renderPrep();
    const step2 = screen.getByTestId('prep-step-2');
    expect(step2).toHaveAttribute('data-state', 'now');
    expect(step2).toHaveTextContent('最後にまとめて送ったのは 12/5 10:31 です。');
    expect(step2).toHaveTextContent('その後に変えた予定があるので、もう一度送ってください');
  });

  const TOTALS = {
    sent: 10,
    failed: 0,
    unknown: 0,
    excluded: 0,
    planned: 10,
    processed: 10,
    week_errors: 0,
    not_sent_weeks: 0,
    stopped_weeks: 0,
  };

  it('済みの札に、担当なしなどで送らなかった件数を添える', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    state.monthSend = {
      active: null,
      step: {
        state: 'done',
        last_sent_at: '2026-12-05T10:31:00+09:00',
        changed_after: false,
        run_state: 'completed',
        totals: { ...TOTALS, excluded: 2 },
        excluded: { unassigned: 2 },
      },
    };
    renderPrep();
    expect(screen.getByTestId('prep-step-2')).toHaveTextContent(
      '送らなかった予定があります（担当が決まっていない 2 件）',
    );
  });

  it('人が止めた 1 回は「止めました」と言い、失敗や結果不明があるとは言わない', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    state.monthSend = {
      active: null,
      step: {
        state: 'not_done',
        last_sent_at: '2026-12-05T10:31:00+09:00',
        changed_after: false,
        run_state: 'stopped',
        totals: { ...TOTALS, not_sent_weeks: 2, stopped_weeks: 1 },
        excluded: {},
      },
    };
    renderPrep();
    const note = screen.getByText(/最後にまとめて送ったのは/);
    expect(note).toHaveTextContent(
      '最後にまとめて送ったのは 12/5 10:31 です（途中で止めました・送っていない週 2）。下の結果を見てください。',
    );
    expect(note).not.toHaveTextContent('失敗');
    expect(note).not.toHaveTextContent('結果不明');
  });

  it('予約が入っているだけなら、週ごとの送信は止めず、予約があることだけを知らせる', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    state.monthSend = {
      active: { month: FIRST, state: 'scheduled', scheduled_at: '2026-12-05T13:00:00Z' },
      step: { state: 'scheduled', last_sent_at: null, changed_after: false },
    };
    renderPrep();
    expect(screen.queryByTestId('prep-send-weekly-blocked')).toBeNull();
    const note = screen.getByTestId('prep-send-weekly-scheduled');
    expect(note).toHaveTextContent('22 時に');
    expect(note).toHaveTextContent('週ごとにも送れます');
    expect(note).not.toHaveTextContent('送れません');
    expect(state.weeklyArgs.at(-1)).toMatchObject({ busy: false });
  });

  it('まとめて送っている間は、週ごとに送れないわけを出し、週ごとの送信を止める', () => {
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    state.monthSend = {
      active: { month: FIRST, state: 'running' },
      step: { state: 'running', last_sent_at: null, changed_after: false },
    };
    renderPrep();
    const note = screen.getByTestId('prep-send-weekly-blocked');
    expect(note).toHaveTextContent('まとめて送っているため、週ごとには送れません');
    expect(screen.queryByTestId('prep-send-weekly-scheduled')).toBeNull();
    expect(state.weeklyArgs.at(-1)).toMatchObject({ busy: true });
  });

  it('この月をまとめて送っている間は、1 が済んでいなくても 2 を開く', () => {
    state.monthSend = {
      active: { month: FIRST, state: 'running' },
      step: { state: 'running', last_sent_at: null, changed_after: false },
    };
    renderPrep();
    expect(screen.getByTestId('prep-step-2')).toHaveAttribute('data-state', 'now');
    expect(screen.getByTestId('month-send-panel')).toBeInTheDocument();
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
    state.expand[FIRST] = { expanded: true, jobStatus: 'completed' };
    renderPrep();
    expect(screen.getByTestId('prep-step-3')).toHaveAttribute('data-state', 'now');
    expect(screen.getByTestId('daily-sync-card')).toHaveTextContent(FIRST);
  });

  it('3 は、1 が済むまでは「まだ」でボタン (同期の欄) を出さない', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    renderPrep();
    const step3 = screen.getByTestId('prep-step-3');
    expect(step3).toHaveAttribute('data-state', 'todo');
    expect(within(step3).queryByTestId('daily-sync-card')).toBeNull();
    expect(within(step3).queryByRole('button')).toBeNull();
  });

  it('この月の同期を始めていれば、3 は「済み」', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    state.syncMonths = [{ month: FIRST, started: true }];
    renderPrep();
    expect(screen.getByTestId('prep-step-3')).toHaveAttribute('data-state', 'done');
    expect(screen.getByTestId('prep-step-3')).toHaveTextContent('済み');
  });

  it('番号は 1・2・3 だけで (丸の中に 1 回だけ)、丸数字や 01 を使わない', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    const { container } = renderPrep();
    expect(screen.getByRole('heading', { name: '1 展開する' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '2 月の予定を送る' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '3 この月の同期を始める' })).toBeInTheDocument();
    // 見出しの見える文字には番号を付けない (丸の中と二重にしない・見本どおり)
    const step1Heading = within(screen.getByTestId('prep-step-1')).getByRole('heading');
    expect(step1Heading.querySelector('.sr-only')).toHaveTextContent('1');
    expect(step1Heading.textContent?.replace(/^1 /, '')).toBe('展開する');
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
        latestJob: { params: { op: 'expand', month: FIRST } },
      },
      onStop,
    );
    const step1 = screen.getByTestId('prep-step-1');
    expect(within(step1).getByTestId('running-progress')).toHaveTextContent(
      '月を展開しています（42 / 118）',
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
    expect(screen.getByTestId('prep-checklist')).toHaveTextContent(
      '月の欄でいまの月を選んで 2 で送る',
    );
  });

  it('ほかの月の展開が動いているときは、1 の札に出さない (上の 1 行だけ)', () => {
    renderPrep({
      reachable: true,
      running: true,
      latestJob: { params: { op: 'expand', month: MONTHS[2] } },
    });
    expect(screen.queryByTestId('running-progress')).toBeNull();
  });
});
