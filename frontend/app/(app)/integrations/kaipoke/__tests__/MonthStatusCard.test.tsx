/**
 * 「今月のようす」(読むだけ・renkei-page-redesign §3-3) と、動いている操作の札の決め方 (§3-6)。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const state = vi.hoisted(() => ({
  offices: [] as Array<{ id: string; name: string }>,
  jobs: [] as unknown[],
  monthStatus: undefined as unknown,
  monthSend: {} as Record<string, unknown>,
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
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthStatus: () => ({ data: state.monthStatus, isError: false }),
  useMonthSend: (month: string) => ({ data: state.monthSend[month] }),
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

import {
  MonthStatusCard,
  currentAndNextMonth,
  lastDone,
  lastSentText,
  readTimesText,
  scheduleWeekDate,
  sendText,
} from '../_components/MonthStatusCard';
import { jobMonths, runningText, runningTarget } from '../_components/RunningProgress';

function job(op: string, status: string, completed_at: string) {
  return { id: op + completed_at, status, params: { op }, completed_at, created_at: completed_at };
}

beforeEach(() => {
  state.offices = [];
  state.jobs = [];
  state.monthStatus = undefined;
  state.monthSend = {};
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
      // 最近送ったは記録の 20 件ではなく、month-status の last_sent_at から出す。
      job('apply', 'completed', '2026-12-04T16:52:00'),
    ];
    state.monthStatus = { months: [], last_sent_at: '2026-11-20T14:59:00' };
    render(<MonthStatusCard />);
    const card = screen.getByTestId('month-status');
    expect(card).toHaveTextContent('2026 年 12 月展開：済み（11/28 15:20）');
    expect(card).toHaveTextContent('2027 年 1 月展開：まだです');
    expect(screen.getByTestId('month-status-recent')).toHaveTextContent(
      '最近カイポケへ予定を送った：11/20 14:59',
    );
    expect(screen.getByTestId('month-status-recent')).toHaveTextContent(
      '最近カイポケから取り込んだ：12/5 10:12',
    );
    expect(screen.queryByRole('button')).toBeNull();
    // いまの月は今日の週、来月はその月の 1 日の週を開く
    const links = screen.getAllByRole('link', { name: 'スケジュールで見る →' });
    expect(links[0]).toHaveAttribute('href', '/schedule?week=2026-12-05');
    expect(links[1]).toHaveAttribute('href', '/schedule?week=2027-01-01');
    // 旗が OFF なら同期の状態は出さない
    expect(card.textContent).not.toContain('この月の同期');
  });

  it('一度も送っていなければそう言い、取り込んだは最近 20 件に無いと書く', () => {
    state.monthStatus = { months: [], last_sent_at: null };
    render(<MonthStatusCard />);
    const recent = screen.getByTestId('month-status-recent');
    expect(recent).toHaveTextContent('最近カイポケへ予定を送った：まだ送った記録がありません');
    expect(recent).toHaveTextContent(
      '最近カイポケから取り込んだ：最近 20 件の記録の中にはありません',
    );
  });

  it('最近送ったの言葉：読む前・読めない・時刻', () => {
    expect(lastSentText(undefined)).toBe('—');
    expect(lastSentText(null)).toBe('まだ送った記録がありません');
    expect(lastSentText('2026-11-20T14:59:00')).toBe('11/20 14:59');
    expect(lastSentText('2026-11-20T14:59:00', true)).toBe('読めませんでした');
  });

  it('開く週の日：いまの月は今日、ほかの月は 1 日', () => {
    expect(scheduleWeekDate('2026-12', new Date(2026, 11, 5))).toBe('2026-12-05');
    expect(scheduleWeekDate('2027-01', new Date(2026, 11, 5))).toBe('2027-01-01');
  });

  it('旗が ON の拠点があれば、月ごとの同期の状態も出す', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    render(<MonthStatusCard />);
    const card = screen.getByTestId('month-status');
    expect(card).toHaveTextContent('この月の同期：始めました');
    expect(card).toHaveTextContent('この月の同期：まだです');
  });

  it('月ごとの未送信 (週の内訳)・今日までの違い・最後に読んだ時刻・まとめて送るのようすを出す', () => {
    const week = (ws: string, unsent: number | null) => ({
      week_start: ws,
      date_from: ws,
      date_to: ws,
      crosses_month: false,
      unsent,
      blocked: 0,
      past_diff: 0,
      read_at: null,
    });
    state.monthStatus = {
      months: [
        {
          month: '2026-12',
          unsent: 3,
          blocked: 1,
          past_diff: 6,
          unread_weeks: 0,
          read_at: '2026-12-05T10:12:00+09:00',
          weeks: [week('2026-12-07', 2), week('2026-12-14', 1), week('2026-12-21', 0)],
        },
        {
          month: '2027-01',
          unsent: 0,
          blocked: 0,
          past_diff: 0,
          unread_weeks: 1,
          unread_week_starts: ['2027-01-04'],
          read_at: null,
          weeks: [week('2027-01-04', null)],
        },
      ],
    };
    state.monthSend = {
      '2027-01': {
        month: '2027-01',
        active: {
          month: '2027-01',
          state: 'running',
          totals: { sent: 350, failed: 2, unknown: 2 },
        },
        latest: null,
        step: { state: 'running', last_sent_at: null },
      },
    };
    render(<MonthStatusCard />);
    const unsent = screen.getAllByTestId('month-status-unsent');
    expect(unsent[0]).toHaveTextContent('まだ送っていない（明日から）：3 件');
    expect(unsent[0]).toHaveTextContent('12/7 の週 2・12/14 の週 1');
    expect(unsent[0]).not.toHaveTextContent('12/21 の週');
    expect(unsent[0]).toHaveTextContent('担当なしなどで送れない 1 件');
    expect(unsent[1]).toHaveTextContent('まだ数えられません');
    // 今日までの違いは、いまの月だけ。
    expect(screen.getAllByTestId('month-status-diff')).toHaveLength(1);
    expect(screen.getByTestId('month-status-diff')).toHaveTextContent('6 件');
    const send = screen.getAllByTestId('month-status-send');
    expect(send[0]).toHaveTextContent('月の予定を送る：—');
    expect(send[1]).toHaveTextContent('送っています（送れた 350 件・失敗 2 件・結果不明 2 件）');
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('予定と職員の予定を合わせた数と内訳を出す (帯の ⇧ と同じ合計)', () => {
    const week = (ws: string, unsent: number | null, events: number, read_at: string | null) => ({
      week_start: ws,
      date_from: ws,
      date_to: ws,
      crosses_month: false,
      unsent,
      unsent_events: events,
      blocked: 0,
      past_diff: 0,
      read_at,
    });
    state.monthStatus = {
      months: [
        {
          month: '2026-12',
          unsent: 22,
          unsent_events: 31,
          blocked: 0,
          past_diff: 0,
          unread_weeks: 0,
          unread_week_starts: [],
          read_at: '2026-12-04T16:43:00',
          weeks: [
            week('2026-11-30', 0, 0, '2026-12-04T16:43:00'),
            week('2026-12-07', 22, 31, '2026-12-01T09:12:00'),
            week('2026-12-14', 0, 0, '2026-12-01T09:12:00'),
          ],
        },
      ],
      last_sent_at: null,
    };
    render(<MonthStatusCard />);
    const unsent = screen.getAllByTestId('month-status-unsent')[0];
    expect(unsent).toHaveTextContent('まだ送っていない（明日から）：53 件');
    expect(unsent).toHaveTextContent('（予定 22 件・職員の予定 31 件）');
    expect(unsent).toHaveTextContent('週ごと：12/7 の週 53');
    // 「最後に読んだ」は月でいちばん新しい時刻ではなく、週ごとに読んだ時刻を出す。
    expect(screen.getByTestId('month-status-read')).toHaveTextContent(
      'カイポケを読んだ時刻：11/30 の週は 12/4 16:43／12/7 の週・12/14 の週は 12/1 09:12',
    );
    expect(screen.getByTestId('month-status')).not.toHaveTextContent('最後に読んだ');
  });

  it('カイポケを読んでいない月は 0 件と言わず、読んでいない週を名指しし、重ねて書かない', () => {
    const week = (ws: string) => ({
      week_start: ws,
      date_from: ws,
      date_to: ws,
      crosses_month: ws === '2026-12-28',
      unsent: null,
      unsent_events: 0,
      blocked: null,
      past_diff: null,
      read_at: null,
    });
    state.monthStatus = {
      months: [
        {
          month: '2027-01',
          unsent: 0,
          unsent_events: 0,
          blocked: 0,
          past_diff: 0,
          unread_weeks: 1,
          unread_week_starts: ['2026-12-28'],
          read_at: null,
          weeks: [week('2026-12-28')],
        },
      ],
      last_sent_at: null,
    };
    render(<MonthStatusCard />);
    const unsent = screen.getByTestId('month-status-unsent');
    expect(unsent).toHaveTextContent(
      'まだ送っていない（明日から）：まだ数えられません（カイポケをまだ読んでいません：12/28 の週）',
    );
    expect(unsent).not.toHaveTextContent('0 件');
    const card = screen.getByTestId('month-status');
    expect(card.textContent?.match(/読んでいません/g)).toHaveLength(1);
    expect(screen.queryByTestId('month-status-read')).toBeNull();
  });

  it('一部の週だけ読んでいないときは、数えた分と数えていない週を出す', () => {
    state.monthStatus = {
      months: [
        {
          month: '2027-01',
          unsent: 4,
          unsent_events: 2,
          blocked: 0,
          past_diff: 0,
          unread_weeks: 1,
          unread_week_starts: ['2026-12-28'],
          read_at: '2026-12-03T08:00:00',
          weeks: [],
        },
      ],
      last_sent_at: null,
    };
    render(<MonthStatusCard />);
    const unsent = screen.getByTestId('month-status-unsent');
    expect(unsent).toHaveTextContent('6 件');
    expect(unsent).toHaveTextContent(
      'カイポケをまだ読んでいない週の予定は数えていません：12/28 の週',
    );
  });

  it('月をまたぐ週は「この月の分」と添える (帯の ⇧ は両方の月を数えるため)', () => {
    const week = (ws: string, crosses: boolean, unsent: number) => ({
      week_start: ws,
      date_from: ws,
      date_to: ws,
      crosses_month: crosses,
      unsent,
      unsent_events: 1,
      blocked: 0,
      past_diff: 0,
      read_at: '2026-12-01T09:12:00',
    });
    state.monthStatus = {
      months: [
        {
          month: '2026-12',
          unsent: 5,
          unsent_events: 2,
          blocked: 0,
          past_diff: 0,
          unread_weeks: 0,
          unread_week_starts: [],
          read_at: '2026-12-01T09:12:00',
          weeks: [week('2026-12-21', false, 2), week('2026-12-28', true, 3)],
        },
      ],
      last_sent_at: null,
    };
    render(<MonthStatusCard />);
    const unsent = screen.getAllByTestId('month-status-unsent')[0];
    expect(unsent).toHaveTextContent('週ごと：12/21 の週 3・12/28 の週 4（この月の分）');
    expect(unsent.textContent?.match(/この月の分/g)).toHaveLength(1);
  });

  it('読んだ時刻のまとめ：読んでいない週は出さない', () => {
    const w = (ws: string, read_at: string | null) =>
      ({ week_start: ws, read_at }) as Parameters<typeof readTimesText>[0][number];
    expect(readTimesText([w('2026-12-07', null)])).toBeNull();
    expect(readTimesText([w('2026-12-07', '2026-12-01T09:12:00'), w('2026-12-14', null)])).toBe(
      '12/7 の週は 12/1 09:12',
    );
  });

  it('まとめて送るのようすの言葉', () => {
    const base = {
      month: '2027-01',
      active: null,
      last_schedule: null,
      actual_schedules: [],
      evening_warning: null,
    };
    const totals = {
      sent: 690,
      failed: 0,
      unknown: 0,
      excluded: 0,
      planned: 690,
      processed: 690,
      week_errors: 0,
      not_sent_weeks: 0,
      stopped_weeks: 0,
    };
    const step = (over: Record<string, unknown>) => ({
      state: 'not_done',
      last_sent_at: '2026-12-05T11:00:00+09:00',
      changed_after: false,
      run_state: 'completed',
      totals,
      excluded: {},
      ...over,
    });
    const latest = { state: 'completed', finished_at: '2026-12-05T11:00:00+09:00', totals };
    expect(sendText(undefined)).toBe('—');
    expect(
      sendText({
        ...base,
        latest: null,
        step: step({ state: 'none', last_sent_at: null, run_state: null, totals: null }),
      } as never),
    ).toBe('まだです');
    // 予約のまま取り消した 1 回は「最後に送った」にしない。
    expect(
      sendText({
        ...base,
        latest: null,
        last_schedule: { state: 'cancelled', finished_at: '2026-12-05T09:00:00+09:00' },
        step: step({ state: 'none', last_sent_at: null, run_state: null, totals: null }),
      } as never),
    ).toBe('まだです（予約は取り消しました）');
    expect(
      sendText({
        ...base,
        active: { month: '2027-01', state: 'scheduled', scheduled_at: '2026-12-05T22:00:00+09:00' },
        latest: null,
        step: step({ state: 'scheduled', last_sent_at: null }),
      } as never),
    ).toBe('今夜 22 時に送ります');
    expect(
      sendText({
        ...base,
        latest,
        step: step({ totals: { ...totals, failed: 2, unknown: 1 } }),
      } as never),
    ).toBe('最後に送った 12/5 11:00（失敗 2 件・結果不明 1 件）');
    // 人が止めた 1 回は、失敗や結果不明があるとは言わない。
    expect(
      sendText({
        ...base,
        latest: { ...latest, state: 'stopped' },
        step: step({ run_state: 'stopped', totals: { ...totals, not_sent_weeks: 3 } }),
      } as never),
    ).toBe('最後に送った 12/5 11:00（途中で止めました・送っていない週 3）');
    expect(sendText({ ...base, latest, step: step({ changed_after: true }) } as never)).toBe(
      '最後に送った 12/5 11:00（その後に予定を変えています）',
    );
    // 済みでも、担当なしなどで送らなかった件数を添える。
    expect(
      sendText({
        ...base,
        latest,
        step: step({ state: 'done', excluded: { unassigned: 2, rpa_unsupported: 1 } }),
      } as never),
    ).toBe('済み（12/5 11:00・担当なしなどで送らなかった 3 件）');
  });

  it('22 時を過ぎてからの予約は「明日（12/6）22 時」と言い、今夜とは言わない', () => {
    vi.setSystemTime(new Date('2026-12-05T22:30:00+09:00'));
    expect(
      sendText({
        month: '2027-01',
        active: { month: '2027-01', state: 'scheduled', scheduled_at: '2026-12-06T22:00:00+09:00' },
        latest: null,
        last_schedule: null,
        actual_schedules: [],
        evening_warning: null,
        step: { state: 'scheduled', last_sent_at: null, changed_after: false },
      } as never),
    ).toBe('明日（12/6）22 時に送ります');
  });
});

describe('動いている操作の札', () => {
  const base = { reachable: true, running: true };
  const ctx = { prepMonth: '2027-01', prepSendOpen: true, prepSendWeek: new Date(2027, 0, 11) };
  const live = (params: Record<string, unknown>, week_start = '2026-12-07') =>
    ({ ...base, latestJob: { params, week_start } }) as never;

  it('展開は選んだ月のときだけ 1 へ', () => {
    expect(runningTarget(live({ op: 'expand', month: '2027-01' }), ctx)).toBe('prep-expand');
    expect(runningTarget(live({ op: 'expand', month: '2027-02' }), ctx)).toBeNull();
  });

  it('送る・読んで確かめるは、2 の札が開いていて、札で選んでいる週と同じ週のときだけ 2 へ', () => {
    expect(runningTarget(live({ op: 'apply', week_start: '2027-01-11' }), ctx)).toBe('prep-send');
    // 月をまたぐ週 (12/28〜1/3) も、札でその週を選んでいれば 2 へ
    expect(
      runningTarget(live({ op: 'apply', week_start: '2026-12-28' }), {
        ...ctx,
        prepSendWeek: new Date(2026, 11, 28),
      }),
    ).toBe('prep-send');
    // 札でほかの週を見ているときは、上の 1 行だけに出す
    expect(runningTarget(live({ op: 'apply', week_start: '2027-01-18' }), ctx)).toBeNull();
    // 読んで確かめるは週が分からないので、上の 1 行だけに出す
    expect(runningTarget(live({ op: 'diff-local', month: '2027-01' }), ctx)).toBeNull();
    // スケジュールの帯から送った、選んだ月の外の週
    expect(runningTarget(live({ op: 'apply', week_start: '2026-12-07' }), ctx)).toBeNull();
    // 週をまだ選んでいない
    expect(
      runningTarget(live({ op: 'apply', week_start: '2027-01-11' }), {
        ...ctx,
        prepSendWeek: null,
      }),
    ).toBeNull();
    // 2 の札が畳まれているときは寄せない
    expect(
      runningTarget(live({ op: 'apply', week_start: '2027-01-11' }), {
        ...ctx,
        prepSendOpen: false,
      }),
    ).toBeNull();
  });

  it('困ったときの入れ替えだけが出す操作は困ったときへ、帯の取り込みや分からない操作は寄せない', () => {
    expect(runningTarget(live({ op: 'smart-apply' }), ctx)).toBe('trouble-replace');
    expect(runningTarget(live({ op: 'replace-inbound' }), ctx)).toBe('trouble-replace');
    expect(runningTarget(live({ op: 'apply-inbound' }), ctx)).toBeNull();
    expect(runningTarget(live({ op: 'smart-preview' }), ctx)).toBeNull();
    expect(runningTarget(live({ op: 'plan-actual-compare' }), ctx)).toBeNull();
    expect(runningTarget({ ...base, command: 'apply', latestJob: null } as never, ctx)).toBeNull();
    expect(runningTarget({ ...base, running: false } as never, ctx)).toBeNull();
  });

  it('ジョブの月：月が書いてあればそれ、無ければ週の 7 日に重なる月', () => {
    expect(jobMonths({ params: { month: '2027-01' }, week_start: '2026-12-28' } as never)).toEqual([
      '2027-01',
    ]);
    expect(jobMonths({ params: {}, week_start: '2026-12-28' } as never)).toEqual([
      '2026-12',
      '2027-01',
    ]);
  });

  it('言い方は「〜しています」の形のふつうの言葉 (英語のコマンド名を出さない)', () => {
    expect(runningText(live({ op: 'replace-inbound' }))).toBe('入れ替えて取り込んでいます');
    expect(runningText(live({ op: 'apply' }))).toBe('カイポケへ送っています');
    expect(runningText({ ...base, command: 'individual_tasks' } as never)).toBe(
      'イベントを読んでいます',
    );
    expect(runningText({ ...base, command: 'something_new' } as never)).toBe(
      'カイポケとやり取りしています',
    );
  });
});
