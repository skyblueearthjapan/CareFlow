/**
 * 2「月の予定を送る」の［N月の予定をまとめて送る］(renkei-page-redesign §3-2・§15)。
 *
 * - 押す前：送る週と件数 (めやす)・月をまたぐ週はその月の日だけ・［まとめて送る］と［今夜 22 時に送る］。
 * - 夕方 (17〜18 時) に［すぐ送る］を押すと、確かめの窓に注意を出す。
 * - 予約中：時刻と［予約を取り消す］。送っている途中：週ごとの状態・失敗と結果不明の行・［止める］。
 * - 終わった後：［失敗した週だけもう一度送る］(結果不明だけの週は BE が入れない)。
 * - ほかの月を送っている間は押せない。画面に機械の言葉を出さない。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

import type { MonthSendOverview, MonthSendRun, MonthSendWeek } from '@/lib/queries/monthSend';

const state = vi.hoisted(() => ({
  overview: undefined as unknown,
  status: undefined as unknown,
  start: vi.fn(),
  stop: vi.fn(),
  retry: vi.fn(),
}));

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: () => ({ data: state.overview, isLoading: false }),
  useMonthStatus: () => ({ data: state.status }),
  useStartMonthSend: () => ({ mutateAsync: state.start, isPending: false }),
  useStopMonthSend: () => ({ mutate: state.stop, isPending: false }),
  useRetryMonthSend: () => ({ mutateAsync: state.retry, isPending: false }),
}));

import { MonthSendPanel, nextNight, nightWhen, weekStateText } from '../_components/MonthSendPanel';

const MONTH = '2027-01';

function statusWeek(ws: string, from: string, to: string, unsent: number | null, crosses = false) {
  return {
    week_start: ws,
    date_from: from,
    date_to: to,
    crosses_month: crosses,
    unsent,
    blocked: 0,
    past_diff: 0,
    read_at: null,
  };
}

function week(over: Partial<MonthSendWeek> = {}): MonthSendWeek {
  return {
    week_start: '2027-01-04',
    date_from: '2027-01-04',
    date_to: '2027-01-10',
    crosses_month: false,
    state: 'waiting',
    apply_job_id: null,
    processed: null,
    total: null,
    counts: null,
    excluded: {},
    failures: [],
    note: null,
    attention: false,
    error: null,
    retried: false,
    ...over,
  };
}

function run(over: Partial<MonthSendRun> = {}): MonthSendRun {
  return {
    id: 'run-1',
    month: MONTH,
    state: 'running',
    mode: 'now',
    scheduled_at: null,
    started_at: '2026-12-05T10:31:00+09:00',
    finished_at: null,
    stop_requested: false,
    retry_of: null,
    error: null,
    weeks: [],
    totals: {
      sent: 0,
      failed: 0,
      unknown: 0,
      excluded: 0,
      planned: 0,
      processed: 0,
      week_errors: 0,
    },
    retry_weeks: [],
    created_by: '事務A',
    ...over,
  };
}

function overview(over: Partial<MonthSendOverview> = {}): MonthSendOverview {
  return {
    month: MONTH,
    active: null,
    latest: null,
    last_schedule: null,
    step: {
      state: 'none',
      last_sent_at: null,
      changed_after: false,
      run_state: null,
      totals: null,
      excluded: {},
    },
    actual_schedules: [],
    evening_warning: null,
    ...over,
  };
}

function renderPanel(busy = false) {
  return render(<MonthSendPanel month={MONTH} busy={busy} credentialsConfigured />);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-12-05T10:00:00+09:00'));
  state.overview = overview();
  state.status = {
    months: [
      {
        month: MONTH,
        unsent: 190,
        blocked: 0,
        past_diff: 0,
        unread_weeks: 1,
        read_at: null,
        weeks: [
          statusWeek('2026-12-28', '2027-01-01', '2027-01-03', 18, true),
          statusWeek('2027-01-04', '2027-01-04', '2027-01-10', 172),
          statusWeek('2027-01-11', '2027-01-11', '2027-01-17', null),
        ],
      },
    ],
  };
  state.start.mockReset().mockResolvedValue(overview());
  state.stop.mockReset();
  state.retry.mockReset().mockResolvedValue(overview());
});

describe('MonthSendPanel', () => {
  it('押す前は、週ごとの送る件数と合計・月をまたぐ週はその月の日だけを出す', () => {
    renderPanel();
    const table = screen.getByTestId('month-send-preview');
    expect(table).toHaveTextContent('12/28 の週');
    expect(table).toHaveTextContent('1月の日だけ（1/1〜1/3）');
    expect(table).toHaveTextContent('172');
    expect(table).toHaveTextContent('まだ読んでいません');
    expect(table).toHaveTextContent('1月の合計190');
    expect(screen.getByTestId('month-send-now')).toHaveTextContent('1月の予定をまとめて送る');
    expect(screen.getByTestId('month-send-tonight')).toHaveTextContent('今夜 22 時に送る');
  });

  it('送る前の確認を送信ボタンの上に出し、送れない予定や注意があってもボタンは押せる', () => {
    state.overview = overview({
      send_check: {
        blocked: [
          {
            code: 'patient_insurance_missing',
            subject_type: 'patient',
            subject_id: 'p-1',
            name: '利用者B',
            count: 2,
            message: '利用者B様：保険が未登録です（2 件）',
          },
        ],
        notices: [],
      },
    });
    renderPanel();
    const check = screen.getByTestId('send-check');
    expect(check).toHaveTextContent('1月の予定に、送れない予定が 2 件あります');
    const send = screen.getByTestId('month-send-now');
    expect(send).toBeEnabled();
    expect(check.compareDocumentPosition(send)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('確かめの窓の件数の言い方 (めやす)', () => {
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-now'));
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '3 週を、週ごとにカイポケを読み直してから送ります（めやす 190 件）。',
    );
  });

  it('22 時を過ぎると、予約は「明日（12/6）22 時」と言い、今夜とは言わない', () => {
    vi.setSystemTime(new Date('2026-12-05T22:10:00+09:00'));
    renderPanel();
    expect(screen.getByTestId('month-send-tonight')).toHaveTextContent('明日（12/6）22 時に送る');
    fireEvent.click(screen.getByTestId('month-send-tonight'));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('明日（12/6）22 時に1月の予定を送りますか？');
    expect(dialog).not.toHaveTextContent('今夜');
  });

  it('同じ夜に月の締め (実績) の予約があれば、どちらを先に送るかを確かめの窓に出す', () => {
    state.overview = overview({
      actual_schedules: [{ month: '2026-11', scheduled_at: '2026-12-05T22:00:00+09:00' }],
    });
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-tonight'));
    const note = screen.getByTestId('month-send-actual-same-night');
    expect(note).toHaveTextContent(
      '「月の締め：実績を合わせる」（11月の実績）の予約も入っています',
    );
    expect(note).toHaveTextContent('実績を先に送り、終わってから予定を送り始めます');
    // すぐ送るときは出さない。
    fireEvent.click(screen.getByRole('button', { name: 'やめる' }));
    fireEvent.click(screen.getByTestId('month-send-now'));
    expect(screen.queryByTestId('month-send-actual-same-night')).toBeNull();
  });

  it('取り消した予約は「最後にまとめて送った」と言わず、分けて出す', () => {
    state.overview = overview({
      last_schedule: run({
        state: 'cancelled',
        mode: 'tonight',
        started_at: null,
        finished_at: '2026-12-05T09:00:00+09:00',
      }),
    });
    renderPanel();
    expect(screen.getByTestId('month-send-last-schedule')).toHaveTextContent(
      '最後の予約は取り消しました（12/5 09:00）。',
    );
    expect(screen.queryByTestId('month-send-last')).toBeNull();
    expect(document.body.textContent).not.toContain('最後にまとめて送った');
  });

  it('［今夜 22 時に送る］は確かめてから tonight で予約する', async () => {
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-tonight'));
    expect(screen.getByRole('dialog')).toHaveTextContent('今夜 22 時に1月の予定を送りますか？');
    await act(async () => {
      fireEvent.click(screen.getByTestId('month-send-confirm'));
    });
    expect(state.start).toHaveBeenCalledWith({ month: MONTH, mode: 'tonight' });
  });

  it('夕方に［すぐ送る］を押すと、確かめの窓に今夜へ回す案内を出す', async () => {
    state.overview = overview({ evening_warning: '夕方は…' });
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-now'));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByTestId('month-send-evening')).toHaveTextContent('今夜');
    await act(async () => {
      fireEvent.click(screen.getByTestId('month-send-confirm'));
    });
    expect(state.start).toHaveBeenCalledWith({ month: MONTH, mode: 'now' });
  });

  it('夕方でなければ、確かめの窓に注意を出さない', () => {
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-now'));
    expect(screen.queryByTestId('month-send-evening')).toBeNull();
  });

  it('予約中は時刻と［予約を取り消す］を出し、送るボタンを出さない', () => {
    state.overview = overview({
      active: run({
        state: 'scheduled',
        mode: 'tonight',
        scheduled_at: '2026-12-05T22:00:00+09:00',
        started_at: null,
      }),
    });
    renderPanel();
    expect(screen.getByTestId('month-send-scheduled')).toHaveTextContent(
      '今夜 22 時に1月の予定を送ります',
    );
    expect(screen.queryByTestId('month-send-now')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '予約を取り消す' }));
    expect(state.stop).toHaveBeenCalledWith('run-1', expect.anything());
  });

  it('送っている途中は週ごとの状態・失敗と結果不明の行・［止める］を出す', () => {
    state.overview = overview({
      active: run({
        weeks: [
          week({
            week_start: '2026-12-28',
            date_from: '2027-01-01',
            date_to: '2027-01-03',
            crosses_month: true,
            state: 'done',
            counts: { sent: 18, failed: 0, unknown: 0, excluded: 0, past: 0 },
          }),
          week({
            state: 'failed',
            counts: { sent: 170, failed: 1, unknown: 1, excluded: 0, past: 0 },
            failures: [
              {
                date: '2027-01-06',
                start: '10:00',
                user_name: '利用者B',
                staff_name: '看護師A',
                action: 'add',
                outcome: 'failed',
                reason: 'カイポケに利用者様が見つかりません（名前の書き方の違いなど）',
              },
              {
                date: '2027-01-08',
                start: '14:30',
                user_name: '利用者C',
                staff_name: '看護師D',
                action: 'edit',
                outcome: 'unknown',
                reason: '書けたか分からない（カイポケの画面で確かめてください）',
              },
            ],
          }),
          week({ week_start: '2027-01-11', state: 'sending', processed: 96, total: 168 }),
          week({ week_start: '2027-01-18' }),
        ],
        totals: {
          sent: 188,
          failed: 1,
          unknown: 1,
          excluded: 0,
          planned: 0,
          processed: 0,
          week_errors: 0,
        },
      }),
    });
    renderPanel(true);
    const box = screen.getByTestId('month-send-running');
    expect(box).toHaveTextContent(
      '1月の予定を送っています（送れた 188 件・失敗 1 件・結果不明 1 件）',
    );
    const weeks = screen.getByTestId('month-send-weeks');
    expect(weeks).toHaveTextContent('済み 18');
    expect(weeks).toHaveTextContent('済み 170・失敗 1');
    expect(weeks).toHaveTextContent('送っています 96 / 168');
    expect(weeks).toHaveTextContent('待ち');
    const fails = screen.getByTestId('month-send-failures');
    expect(fails).toHaveTextContent('送れなかった予定 1 件');
    expect(fails).toHaveTextContent('1/6 10:00');
    expect(fails).toHaveTextContent('結果不明（要目視） 1 件');
    expect(within(box).getByRole('button', { name: '止める' })).toBeInTheDocument();
  });

  it('［止める］は確かめてから、この 1 回を止める', () => {
    state.overview = overview({ active: run({ weeks: [week({ state: 'sending' })] }) });
    renderPanel(true);
    fireEvent.click(
      within(screen.getByTestId('month-send-running')).getByRole('button', { name: '止める' }),
    );
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '止める' }));
    expect(state.stop).toHaveBeenCalledWith('run-1', expect.anything());
  });

  it('終わった後は結果と［失敗した週だけもう一度送る］を出し、押すと送り直す', async () => {
    state.overview = overview({
      latest: run({
        state: 'completed',
        finished_at: '2026-12-05T11:00:00+09:00',
        weeks: [
          week({
            state: 'failed',
            error: 'カイポケのほかの送信・取り込みが動いていたため、送れませんでした',
          }),
        ],
        totals: {
          sent: 500,
          failed: 0,
          unknown: 0,
          excluded: 0,
          planned: 0,
          processed: 0,
          week_errors: 1,
        },
        retry_weeks: ['2027-01-04'],
      }),
      step: { state: 'not_done', last_sent_at: '2026-12-05T11:00:00+09:00', changed_after: false },
    });
    renderPanel();
    const last = screen.getByTestId('month-send-last');
    expect(last).toHaveAttribute('open');
    expect(last).toHaveTextContent('送れなかった週 1');
    fireEvent.click(screen.getByTestId('month-send-retry'));
    expect(screen.getByRole('dialog')).toHaveTextContent('1/4 の週');
    await act(async () => {
      fireEvent.click(screen.getByTestId('month-send-confirm'));
    });
    expect(state.retry).toHaveBeenCalledWith({ id: 'run-1', mode: 'now' });
  });

  it('結果不明だけが残った 1 回は、送り直しのボタンを出さず、カイポケで確かめる案内を出す', () => {
    state.overview = overview({
      latest: run({
        state: 'completed',
        finished_at: '2026-12-05T11:00:00+09:00',
        weeks: [
          week({
            state: 'done',
            counts: { sent: 3, failed: 0, unknown: 1, excluded: 0, past: 0 },
            failures: [
              {
                date: '2027-01-08',
                start: '14:30',
                user_name: '利用者C',
                staff_name: '',
                action: 'edit',
                outcome: 'unknown',
                reason: '書けたか分からない（カイポケの画面で確かめてください）',
              },
            ],
          }),
        ],
        totals: {
          sent: 3,
          failed: 0,
          unknown: 1,
          excluded: 0,
          planned: 0,
          processed: 0,
          week_errors: 0,
        },
        retry_weeks: [],
      }),
    });
    renderPanel();
    expect(screen.queryByTestId('month-send-retry')).toBeNull();
    expect(screen.getByTestId('month-send-failures')).toHaveTextContent(
      'カイポケの画面で確かめてください',
    );
  });

  it('送り直した後も、下の結果はもとの 1 回の結果不明を合わせて出し、上の札と同じ数にする', () => {
    const unknownRow = (date: string) => ({
      date,
      start: '10:00',
      user_name: '利用者D',
      staff_name: '',
      action: 'add',
      outcome: 'unknown' as const,
      reason: '書けたか分からない（カイポケの画面で確かめてください）',
    });
    const unknownWeek = week({
      state: 'done',
      counts: { sent: 5, failed: 0, unknown: 2, excluded: 0, past: 0 },
      failures: [unknownRow('2027-01-05'), unknownRow('2027-01-06')],
    });
    const retriedWeek = week({
      week_start: '2027-01-11',
      date_from: '2027-01-11',
      date_to: '2027-01-17',
      state: 'done',
      counts: { sent: 4, failed: 0, unknown: 0, excluded: 0, past: 0 },
    });
    state.overview = overview({
      // 送り直しの 1 回は、送り直した週だけを持つ (結果不明 0)。
      latest: run({
        id: 'run-2',
        state: 'completed',
        retry_of: 'run-1',
        finished_at: '2026-12-05T12:00:00+09:00',
        weeks: [retriedWeek],
        totals: {
          sent: 4,
          failed: 0,
          unknown: 0,
          excluded: 0,
          planned: 4,
          processed: 4,
          week_errors: 0,
        },
      }),
      step: {
        state: 'not_done',
        last_sent_at: '2026-12-05T12:00:00+09:00',
        changed_after: false,
        run_state: 'completed',
        totals: {
          sent: 9,
          failed: 0,
          unknown: 2,
          excluded: 0,
          planned: 9,
          processed: 9,
          week_errors: 0,
          not_sent_weeks: 0,
          stopped_weeks: 0,
        },
        excluded: {},
        weeks: [unknownWeek, retriedWeek],
      },
    });
    renderPanel();
    const last = screen.getByTestId('month-send-last');
    expect(last).toHaveAttribute('open');
    expect(last).toHaveTextContent('結果不明 2 件');
    expect(screen.getByTestId('month-send-last-merged')).toBeInTheDocument();
    const failures = screen.getByTestId('month-send-failures');
    expect(failures).toHaveTextContent('結果不明（要目視） 2 件');
    expect(within(failures).getAllByText('利用者D')).toHaveLength(2);
    expect(within(screen.getByTestId('month-send-weeks')).getByText('1/4 の週')).toBeTruthy();
  });

  it('端末の時計が日本以外でも、今夜・明日は日本の時刻で言う', () => {
    const tz = process.env.TZ;
    process.env.TZ = 'America/New_York';
    try {
      // 日本の 21:30 (ニューヨークは同じ日の朝 7:30)。
      vi.setSystemTime(new Date('2026-12-05T21:30:00+09:00'));
      expect(nextNight().toISOString()).toBe('2026-12-05T13:00:00.000Z');
      expect(nightWhen(nextNight())).toBe('今夜 22 時');
      // 日本の 23:00 (ニューヨークはまだ 12/5 の朝)。
      vi.setSystemTime(new Date('2026-12-05T23:00:00+09:00'));
      expect(nextNight().toISOString()).toBe('2026-12-06T13:00:00.000Z');
      expect(nightWhen(nextNight())).toBe('明日（12/6）22 時');
      expect(nightWhen('2026-12-08T13:00:00Z')).toBe('12/8 22 時');
    } finally {
      process.env.TZ = tz;
    }
  });

  it('ほかの月を送っている間は、この月を押せない', () => {
    state.overview = overview({ active: run({ month: '2026-12' }) });
    renderPanel(true);
    expect(screen.getByTestId('month-send')).toHaveTextContent('いま12月の予定を送っています');
    expect(screen.getByTestId('month-send-now')).toBeDisabled();
    expect(screen.getByTestId('month-send-tonight')).toBeDisabled();
  });

  it('画面に機械の言葉や「直す」を出さない', () => {
    state.overview = overview({
      latest: run({
        state: 'failed',
        error: '途中で止まりました',
        finished_at: '2026-12-05T11:00:00+09:00',
        weeks: [week({ state: 'not_sent' })],
      }),
    });
    renderPanel();
    fireEvent.click(screen.getByTestId('month-send-now'));
    const text = document.body.textContent ?? '';
    for (const word of [
      'RPA',
      'ジョブ',
      '差分',
      '入れ替',
      'dry',
      '反映',
      '突合',
      '修正',
      '直す',
      '楽スケ',
      'ワークフロー',
    ]) {
      expect(text).not.toContain(word);
    }
  });

  it('週の状態の言葉', () => {
    expect(weekStateText(week({ state: 'reading' }))).toBe('カイポケを読み直しています');
    expect(weekStateText(week({ state: 'not_sent' }))).toBe('送っていません');
    expect(
      weekStateText(
        week({ state: 'done', counts: { sent: 5, failed: 0, unknown: 0, excluded: 2, past: 3 } }),
      ),
    ).toBe('済み 5・送らなかった 2');
    expect(weekStateText(week({ state: 'done', note: '送る予定はありませんでした' }))).toBe(
      '送る予定はありませんでした',
    );
  });
});
