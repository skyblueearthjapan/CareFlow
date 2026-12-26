/**
 * カイポケ連携の前の画面 (_legacy) — 12/5 より前の並びを既定に戻した画面
 * (renkei-old-screen-default-design-2026-12-07.md §3・§6)。
 *
 * 中の操作の部品 (週の送信・取り込み・展開) の中身は部品ごとの試験で縛る。ここでは前の並び・
 * 終わった後の結果の札・動いている間の進み具合と［止める］・まとめて送っている 1 行・
 * 置かないもの (ライブモニター・実行ログ・fetch／push の登録ボタン) と、管理者でないときを見る。
 */
import * as React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const idleQuery = { data: undefined, isLoading: false, isError: false, isSuccess: true };
const idleMutation = { mutateAsync: vi.fn(), mutate: vi.fn(), isPending: false, isError: false };

const state = vi.hoisted(() => ({
  role: 'admin' as string,
  live: undefined as unknown,
  credentials: { configured: true } as { configured: boolean },
  recent: [] as unknown[],
  monthSend: undefined as unknown,
  stopMutate: vi.fn(),
  stopMonthSend: vi.fn(),
  diffMutate: vi.fn(),
  scheduleRows: [] as unknown[],
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: state.role } }, status: 'authenticated' }),
}));

vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeLive: () => ({ ...idleQuery, data: state.live }),
  useKaipokeCredentials: () => ({ ...idleQuery, data: state.credentials }),
  useStopJob: () => ({ ...idleMutation, mutate: state.stopMutate }),
  useKaipokeJobs: () => ({
    ...idleQuery,
    data: { items: state.recent, total: state.recent.length, limit: 50, offset: 0 },
  }),
  useExpandStatus: () => ({ ...idleQuery, data: { expanded: false }, refetch: vi.fn() }),
  useStartExpand: () => ({ ...idleMutation }),
  useStartDiffLocal: () => ({ ...idleMutation, mutateAsync: state.diffMutate, error: null }),
  useStartApply: () => ({ ...idleMutation }),
  useWeekSchedule: () => ({ ...idleQuery, data: { rows: state.scheduleRows } }),
  useCorrectionItems: () => ({ ...idleQuery, data: { items: [] } }),
  useInboundEligibility: () => ({ ...idleQuery, data: { eligible: true } }),
  useInboundSnapshots: () => ({ ...idleQuery, data: { snapshots: [] } }),
  useStartPlanActualCompare: () => ({ ...idleMutation }),
  useRestoreInboundSnapshot: () => ({ ...idleMutation }),
  useActiveSmartInboundPreview: () => ({ ...idleQuery, data: null }),
  useSmartInboundPreview: () => ({ ...idleMutation, error: null }),
  useApplySmartInbound: () => ({ ...idleMutation, error: null }),
  useEventsInboundPreview: () => ({ ...idleMutation, error: null }),
  useApplyEventsInbound: () => ({ ...idleMutation, error: null }),
}));

vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: () => ({ data: state.monthSend }),
  useMonthStatus: () => ({ data: undefined }),
  useStopMonthSend: () => ({ mutate: state.stopMonthSend, isPending: false }),
}));

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock('@/components/records/VoiceUsageCard', () => ({
  VoiceUsageCard: () => <div data-testid="voice-usage-stub" />,
}));
vi.mock('../_components/IntegrationSettingsMenu', () => ({
  IntegrationSettingsMenu: () => <button type="button">設定</button>,
}));

// 取り込みの部品は本物を使い、前の画面が渡す typeCount だけを控える。
const inboundProps: Array<{ typeCount?: boolean }> = [];
vi.mock('../_components/InboundControls', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../_components/InboundControls')>();
  return {
    ...actual,
    InboundControls: (props: React.ComponentProps<typeof actual.InboundControls>) => {
      inboundProps.push({ typeCount: props.typeCount });
      return <actual.InboundControls {...props} />;
    },
  };
});

import { LegacyKaipokePage } from '../_legacy/LegacyKaipokePage';

const onUseNew = vi.fn();
const onPeekNew = vi.fn();

function renderPage() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const ui = () => (
    <QueryClientProvider client={qc}>
      <LegacyKaipokePage onUseNew={onUseNew} onPeekNew={onPeekNew} />
    </QueryClientProvider>
  );
  const result = render(ui());
  // 同じ QueryClient のまま描き直す (月をまとめて送り始めた後の姿を見る)。
  return { ...result, rerender: () => result.rerender(ui()) };
}

function job(over: Record<string, unknown> = {}) {
  return {
    id: '00000000-0000-4000-8000-000000000001',
    job_type: 'push',
    status: 'completed',
    week_start: '2026-12-07',
    params: { op: 'apply', week_start: '2026-12-07' },
    created_at: '2026-12-05T00:00:00Z',
    updated_at: '2026-12-05T00:00:00Z',
    completed_at: '2026-12-05T01:00:00Z',
    items: [],
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, '', '/integrations/kaipoke');
  state.role = 'admin';
  state.live = { reachable: true, running: false, latestJob: null };
  state.credentials = { configured: true };
  state.recent = [];
  state.monthSend = undefined;
  state.scheduleRows = [];
});

describe('前の画面の並び', () => {
  it('左にようす・右に操作・下に「送る」「取り込みプレビュー」のタブ。［翌週］が出て、右上に［新しい画面を試す］', async () => {
    const user = userEvent.setup();
    renderPage();
    expect(screen.getByTestId('kaipoke-legacy')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '稼働状況' })).toBeInTheDocument();
    expect(screen.getByTestId('legacy-weekly-apply')).toBeInTheDocument();
    expect(screen.getByText('① 月の展開（月を選ぶ）')).toBeInTheDocument();
    // 月を選ばない使い方なので［翌週］が出る (どの週も選べる)。
    expect(
      within(screen.getByTestId('legacy-weekly-apply')).getByRole('button', { name: '翌週' }),
    ).toBeInTheDocument();
    // 取り込みと「この時点に戻す」は右の列にいつも出す (畳まない)。
    const inbound = within(screen.getByTestId('legacy-inbound'));
    expect(inbound.getByText('この時点に戻す')).toBeInTheDocument();
    // 下段のタブ
    expect(screen.getByTestId('kaipoke-tab-send')).toHaveAttribute('data-state', 'active');
    await user.click(screen.getByTestId('kaipoke-tab-inbound'));
    expect(screen.getByTestId('kaipoke-tab-inbound')).toHaveAttribute('data-state', 'active');
    // ジョブ履歴は絞り込み付き
    expect(screen.getByTestId('legacy-jobs-list')).toBeInTheDocument();
    expect(screen.getByTestId('legacy-jobs-status')).toBeInTheDocument();
    expect(screen.getByTestId('legacy-jobs-type')).toBeInTheDocument();
    // 右上の切り替え
    await user.click(screen.getByTestId('kaipoke-view-new'));
    expect(onUseNew).toHaveBeenCalledTimes(1);
  });

  it('取り込みの確かめの窓では、変わる件数の打ち込みを求めない (typeCount=false・PO 12/7)', () => {
    inboundProps.length = 0;
    renderPage();
    expect(inboundProps.length).toBeGreaterThan(0);
    expect(inboundProps.every((p) => p.typeCount === false)).toBe(true);
  });

  it('ライブモニター・実行ログ・fetch／push の登録ボタンは置かず、ライブモニターの場所に一言だけ出す', () => {
    renderPage();
    expect(screen.getByTestId('live-monitor-note')).toHaveTextContent(
      'ロボットの画面の映像は出していません',
    );
    expect(screen.queryByText(/実行ログ/)).toBeNull();
    expect(screen.queryByRole('button', { name: /ジョブ登録/ })).toBeNull();
    expect(screen.queryByText(/completed|failed|running/)).toBeNull();
  });

  it('直近の記録は今の言葉で出し、完了した送信にだけ A4 のボタンが出る', () => {
    state.recent = [
      job({ id: 'job-done' }),
      job({
        id: 'job-running',
        job_type: 'fetch',
        status: 'running',
        params: { op: 'smart-apply' },
        completed_at: null,
      }),
    ];
    renderPage();
    const list = within(screen.getByTestId('recent-jobs-list'));
    expect(list.getByText('⇧ カイポケへ送る')).toBeInTheDocument();
    expect(list.getByText('⇩ カイポケから取り込む')).toBeInTheDocument();
    expect(list.getAllByTestId('sync-report-button')).toHaveLength(1);
  });
});

describe('動いている間・終わった後', () => {
  it('動いている間は進み具合の札と［止める］が出る', async () => {
    const user = userEvent.setup();
    const running = job({ status: 'running', completed_at: null });
    state.live = {
      reachable: true,
      running: true,
      processed: 42,
      total: 118,
      latestJob: running,
    };
    renderPage();
    const progress = screen.getByTestId('legacy-job-progress');
    expect(progress).toHaveTextContent('カイポケへ送っています');
    expect(progress).toHaveTextContent('42');
    await user.click(screen.getAllByRole('button', { name: /止める/ })[0]!);
    // 確かめの窓で［止める］を押すと、動いているジョブを止める。
    expect(state.stopMutate).not.toHaveBeenCalled();
    const dialog = screen.getByRole('dialog');
    await user.click(
      within(dialog)
        .getAllByRole('button', { name: /止める/ })
        .at(-1)!,
    );
    expect(state.stopMutate).toHaveBeenCalledWith(running.id);
    expect(screen.queryByTestId('legacy-job-result')).toBeNull();
  });

  it('終わったら結果の札が自動で出て、済み・失敗・結果不明・飛ばしたを分けて数える', () => {
    state.live = {
      reachable: true,
      running: false,
      latestJob: job({
        status: 'completed',
        result_summary: { result: { success: 10, failed: 3, unknown: 2, skipped: 1 } },
      }),
    };
    renderPage();
    const card = screen.getByTestId('legacy-job-result');
    expect(within(card).getByText('⇧ カイポケへ送る', { exact: false })).toBeInTheDocument();
    expect(screen.getByTestId('legacy-result-success')).toHaveTextContent('10済み');
    // RPA の failed は結果不明を含むので、失敗は 3 - 2 = 1 件。
    expect(screen.getByTestId('legacy-result-failed')).toHaveTextContent('1失敗');
    expect(screen.getByTestId('legacy-result-unknown')).toHaveTextContent('2結果不明（要目視）');
    expect(screen.getByTestId('legacy-result-skipped')).toHaveTextContent('1飛ばした');
  });

  it('カイポケとつなぐ仕組みに届かないときは、稼働状況の札に案内を出す', () => {
    state.live = { reachable: false, running: false, latestJob: null };
    renderPage();
    expect(screen.getByTestId('kaipoke-unreachable')).toHaveTextContent(
      'カイポケとつなぐ仕組みに届きません',
    );
  });
});

describe('月をまとめて送っている間の 1 行', () => {
  const run = {
    id: 'run-1',
    month: '2026-12',
    state: 'running',
    mode: 'now',
    scheduled_at: null,
    started_at: '2026-12-07T00:00:00Z',
    finished_at: null,
    stop_requested: false,
    retry_of: null,
    error: null,
    weeks: [],
    totals: {
      sent: 5,
      failed: 0,
      unknown: 0,
      excluded: 0,
      planned: 40,
      processed: 5,
      week_errors: 0,
    },
    retry_weeks: [],
    created_by: null,
  };

  it('送っている間は 1 行と［止める］が出て、止めると月をまとめて送る 1 回を止める', async () => {
    const user = userEvent.setup();
    state.monthSend = { active: run };
    renderPage();
    const line = screen.getByTestId('legacy-month-send-line');
    expect(line).toHaveTextContent('12月の予定をまとめて送っています');
    expect(within(line).queryByRole('button', { name: '予約を取り消す' })).toBeNull();
    // 「新しい画面で見る」は覚えさせず、その回だけ新しい画面の「月末の準備」の 2 へ。
    // 送っている月も URL で渡し、新しい画面の月の欄をその月にする。
    await user.click(within(line).getByRole('button', { name: '新しい画面で見る' }));
    expect(onPeekNew).toHaveBeenCalledTimes(1);
    expect(onUseNew).not.toHaveBeenCalled();
    const params = new URLSearchParams(window.location.search);
    expect(params.get('view')).toBe('new');
    expect(params.get('month')).toBe('2026-12');
    expect(window.location.hash).toBe('#prep-step-2');
    await user.click(within(line).getByRole('button', { name: /止める/ }));
    const dialog = screen.getByRole('dialog');
    await user.click(
      within(dialog)
        .getAllByRole('button', { name: /止める/ })
        .at(-1)!,
    );
    expect(state.stopMonthSend).toHaveBeenCalledWith('run-1', expect.anything());
  });

  it('今夜送る予約が入っているときも 1 行を出し、ボタンは［予約を取り消す］(確かめの窓なし)', async () => {
    const user = userEvent.setup();
    state.monthSend = {
      active: { ...run, state: 'scheduled', scheduled_at: '2026-12-07T13:00:00Z' },
    };
    renderPage();
    const line = screen.getByTestId('legacy-month-send-line');
    expect(line).toHaveTextContent('12月の予定をまとめて送ります');
    expect(within(line).queryByRole('button', { name: '止める' })).toBeNull();
    await user.click(within(line).getByRole('button', { name: '予約を取り消す' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(state.stopMonthSend).toHaveBeenCalledWith('run-1', expect.anything());
  });

  it('まとめて送っている間は、［この週を送る］と月の展開を押せない', async () => {
    // 週が月をまたがない日に決める (Date だけを止め、userEvent のタイマーは本物のまま)。
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-08T03:00:00Z'));
    try {
      const user = userEvent.setup();
      state.scheduleRows = [
        {
          patientName: '山田',
          startTime: '09:00',
          weekday: 1,
          courseCode: 'A',
          officeName: '本店',
          staff1: '佐藤',
        },
      ];
      state.diffMutate.mockResolvedValue({
        sheetId: 'sheet-1',
        summary: { total: 3, add: 1, update: 2 },
      });
      const page = renderPage();
      const weekly = within(screen.getByTestId('legacy-weekly-apply'));
      await user.click(weekly.getByRole('button', { name: 'カイポケを読んで確かめる' }));
      // 送っていないときは押せる
      expect(await weekly.findByRole('button', { name: '⇧ この週を送る' })).toBeEnabled();
      expect(weekly.getByRole('button', { name: '⇧ この月を展開する' })).toBeEnabled();

      state.monthSend = { active: run };
      page.rerender();
      expect(screen.getByTestId('legacy-month-send-line')).toBeInTheDocument();
      expect(weekly.getByRole('button', { name: '⇧ この週を送る' })).toBeDisabled();
      expect(weekly.getByRole('button', { name: '試しに流す（書かない）' })).toBeDisabled();
      expect(weekly.getByRole('button', { name: '⇧ この月を展開する' })).toBeDisabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('何も動いていなければ 1 行は出ない', () => {
    renderPage();
    expect(screen.queryByTestId('legacy-month-send-line')).toBeNull();
  });
});

describe('案内', () => {
  it('管理者でなければ「管理者だけ」の案内だけを出す', () => {
    state.role = 'staff';
    renderPage();
    expect(screen.getByText('管理者だけが使えます')).toBeInTheDocument();
    expect(screen.queryByTestId('kaipoke-legacy')).toBeNull();
  });

  it('接続設定がまだなら案内を出す', () => {
    state.credentials = { configured: false };
    renderPage();
    expect(screen.getByText('接続設定がまだです')).toBeInTheDocument();
  });
});

describe('カイポケの確認画面で止まっているとき', () => {
  it('つながっている間は小さく出し、確認を通してつなげるときはそのボタンを出す', () => {
    const live = { reachable: true, running: false, latestJob: null };
    const since = new Date(2026, 11, 26, 14, 5).toISOString();
    state.live = { ...live, sessionHold: { held: true, since } };
    const { unmount } = renderPage();
    expect(screen.getByTestId('kaipoke-hold-note')).toHaveTextContent('12/26 14:05 から');
    unmount();
    state.live = {
      ...live,
      humanCheck: { blocked: true, since: null },
      humanAssist: { enabled: true, active: false },
      sessionHold: { held: false, since: null },
    };
    renderPage();
    expect(screen.queryByTestId('kaipoke-hold-note')).toBeNull();
    expect(screen.getByTestId('kaipoke-assist-open')).toBeInTheDocument();
  });

  it('知らせを出し、読む・送る・展開を押せなくする。CSV の入口は押せる', () => {
    state.live = {
      reachable: true,
      running: false,
      latestJob: null,
      humanCheck: { blocked: true, since: '2026-12-26T05:05:00Z' },
    };
    state.scheduleRows = [{}];
    renderPage();
    expect(screen.getByTestId('kaipoke-human-check')).toBeInTheDocument();
    const send = within(screen.getByTestId('legacy-weekly-apply'));
    expect(send.getByRole('button', { name: 'カイポケを読んで確かめる' })).toBeDisabled();
    expect(send.getByRole('button', { name: /展開/ })).toBeDisabled();
    expect(screen.getByTestId('plan-actual-start-button')).toBeDisabled();
    const inbound = within(screen.getByTestId('legacy-inbound'));
    expect(inbound.getByRole('button', { name: /^カイポケを読んで確かめる/ })).toBeDisabled();
    expect(inbound.getByTestId('manual-csv-toggle')).toBeEnabled();
    expect(inbound.getByTestId('manual-csv-section')).toHaveAttribute('id', 'trouble-csv');
  });

  it('欄の無い古い応答では、止まっていないとして扱う', () => {
    renderPage();
    expect(screen.queryByTestId('kaipoke-human-check')).toBeNull();
    expect(screen.getByTestId('plan-actual-start-button')).toBeEnabled();
  });
});
