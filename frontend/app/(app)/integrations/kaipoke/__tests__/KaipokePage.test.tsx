/**
 * カイポケ連携の画面 — 「使うとき」の順の並び (renkei-page-redesign-design-2026-12-05.md §3)。
 *
 * 各欄の中身は部品ごとの試験で縛る。ここでは並び・畳み方・動いている間の 1 行・
 * 置かないもの (ライブモニター・英語の状態・登録のボタン) と、管理者でないときを見る。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render as rtlRender, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';

const state = vi.hoisted(() => ({
  role: 'admin' as string,
  live: undefined as unknown,
  credentials: { configured: true } as { configured: boolean },
  stopMutate: vi.fn(),
  dailySyncOffices: [] as Array<{ id: string; name: string }>,
  monthSend: undefined as unknown,
  stopMonthSend: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: state.toastError } }));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: state.role } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeLive: () => ({ data: state.live, isLoading: false }),
  useKaipokeCredentials: () => ({ data: state.credentials, isSuccess: true }),
  useStopJob: () => ({ mutate: state.stopMutate, isPending: false }),
}));
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: () => ({ data: state.monthSend }),
  useStopMonthSend: () => ({ mutate: state.stopMonthSend, isPending: false }),
}));
vi.mock('@/lib/queries/dailySync', () => ({
  useDailySyncOffices: () => state.dailySyncOffices,
}));
vi.mock('@/components/brand/Rakusuke', () => ({
  RakusukeTitle: ({ title, subtitle }: { title: string; subtitle: string }) => (
    <div>
      <h1>{title}</h1>
      <p>{subtitle}</p>
    </div>
  ),
}));
vi.mock('../_components/MonthPrepSection', () => ({
  MonthPrepSection: ({ month }: { month: string }) => (
    <div data-testid="month-prep" data-month={month}>
      <div id="prep-step-1" />
      <div id="prep-step-2" />
    </div>
  ),
}));
vi.mock('../_components/MonthStatusCard', () => ({
  MonthStatusCard: () => <div data-testid="month-status" />,
}));
vi.mock('../../../records/_components/monthly-actual/MonthlyActualTab', () => ({
  MonthlyActualTab: () => <div data-testid="monthly-actual-tab" />,
}));
vi.mock('../_components/TroubleTools', () => ({
  TroubleTools: () => (
    <div data-testid="trouble-tools">
      <div id="trouble-replace" />
    </div>
  ),
}));
vi.mock('../../_components/KaipokeJobsList', () => ({
  KaipokeJobsList: () => <div data-testid="recent-records" />,
}));
// 前の画面 (既定) の中身は LegacyKaipokePage.test.tsx で縛る。ここでは切り替えだけ見る。
vi.mock('../_legacy/LegacyKaipokePage', () => ({
  LegacyKaipokePage: ({ onUseNew }: { onUseNew: () => void }) => (
    <button type="button" data-testid="legacy-stub" onClick={onUseNew}>
      新しい画面を試す
    </button>
  ),
}));
vi.mock('../_components/IntegrationSettingsMenu', () => ({
  IntegrationSettingsMenu: () => <button type="button">設定</button>,
}));

import { currentScreenContext } from '@/components/agent/screenContext';
import { expandableMonths, prepMonths } from '../_components/expandMonth';
import KaipokeIntegrationPage from '../page';

function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function liveRunning(
  op: string | null,
  command: string | null = null,
  extraParams: Record<string, unknown> = {},
) {
  return {
    reachable: true,
    running: true,
    command,
    processed: 42,
    total: 118,
    latestJob: {
      id: '00000000-0000-4000-8000-000000000001',
      job_type: 'push',
      status: 'running',
      week_start: '2026-12-07',
      params: op ? { op, ...extraParams } : {},
      created_at: '2026-12-05T00:00:00Z',
      updated_at: '2026-12-05T00:00:00Z',
      items: [],
    },
  };
}

beforeEach(() => {
  state.role = 'admin';
  state.live = { reachable: true, running: false, latestJob: null };
  state.credentials = { configured: true };
  state.dailySyncOffices = [];
  state.stopMutate.mockReset();
  state.monthSend = undefined;
  state.stopMonthSend.mockReset();
  window.history.replaceState(null, '', '/integrations/kaipoke');
  // 12/7 から既定は前の画面。この試験は新しい画面を見るので、覚えた値を new にしておく。
  window.localStorage.setItem('rakusuke.kaipoke.view', 'new');
  Element.prototype.scrollIntoView = vi.fn();
});

describe('前の画面と新しい画面の切り替え (renkei-old-screen-default §3-2)', () => {
  it('何も覚えていなければ前の画面。［新しい画面を試す］で新しい画面になり、覚える', () => {
    window.localStorage.removeItem('rakusuke.kaipoke.view');
    render(<KaipokeIntegrationPage />);
    expect(screen.queryByTestId('month-prep')).toBeNull();
    fireEvent.click(screen.getByTestId('legacy-stub'));
    expect(screen.getByTestId('month-prep')).toBeInTheDocument();
    expect(window.localStorage.getItem('rakusuke.kaipoke.view')).toBe('new');
  });

  it('［前の画面に戻す］で前の画面になり、覚える', () => {
    render(<KaipokeIntegrationPage />);
    fireEvent.click(screen.getByRole('button', { name: '前の画面に戻す' }));
    expect(screen.getByTestId('legacy-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('month-prep')).toBeNull();
    expect(window.localStorage.getItem('rakusuke.kaipoke.view')).toBe('old');
  });

  it('?view=new はその回だけ新しい画面で開き、覚えた値 (前の画面) は変えない', () => {
    window.localStorage.setItem('rakusuke.kaipoke.view', 'old');
    window.history.replaceState(null, '', '/integrations/kaipoke?view=new#trouble');
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('month-prep')).toBeInTheDocument();
    expect(within(screen.getByTestId('fold-trouble')).getAllByRole('button')[0]!).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(window.localStorage.getItem('rakusuke.kaipoke.view')).toBe('old');
  });

  it('?month= が月の欄で選べる月なら、月末の準備をその月で開く (前の画面の「新しい画面で見る」)', () => {
    const month = prepMonths()[0] as string;
    window.history.replaceState(
      null,
      '',
      `/integrations/kaipoke?view=new&month=${month}#prep-step-2`,
    );
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('month-prep')).toHaveAttribute('data-month', month);
  });

  it('?month= が選べない月や壊れた値なら、いつもどおり来月で開く', () => {
    for (const bad of ['2020-01', 'abc']) {
      window.history.replaceState(null, '', `/integrations/kaipoke?view=new&month=${bad}`);
      const { unmount } = render(<KaipokeIntegrationPage />);
      expect(screen.getByTestId('month-prep')).toHaveAttribute('data-month', expandableMonths()[0]);
      unmount();
    }
  });
});

describe('#印で開く・月をまとめて送る間の 1 行', () => {
  it('#trouble で開くと「困ったとき」を開く (#system は「仕組みのようす」)', () => {
    window.history.replaceState(null, '', '/integrations/kaipoke#trouble');
    const { unmount } = render(<KaipokeIntegrationPage />);
    const trouble = within(screen.getByTestId('fold-trouble')).getAllByRole('button')[0]!;
    expect(trouble).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('trouble-tools')).toBeVisible();
    const system = within(screen.getByTestId('fold-system')).getAllByRole('button')[0]!;
    expect(system).toHaveAttribute('aria-expanded', 'false');
    unmount();

    window.history.replaceState(null, '', '/integrations/kaipoke#system');
    render(<KaipokeIntegrationPage />);
    expect(within(screen.getByTestId('fold-system')).getAllByRole('button')[0]!).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(within(screen.getByTestId('fold-trouble')).getAllByRole('button')[0]!).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('#trouble-replace でも「困ったとき」を開き、あとから #trouble に変わっても開く', () => {
    window.history.replaceState(null, '', '/integrations/kaipoke#trouble-replace');
    const { unmount } = render(<KaipokeIntegrationPage />);
    expect(within(screen.getByTestId('fold-trouble')).getAllByRole('button')[0]!).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    unmount();

    render(<KaipokeIntegrationPage />);
    const trouble = within(screen.getByTestId('fold-trouble')).getAllByRole('button')[0]!;
    fireEvent.click(trouble); // 閉じる
    expect(trouble).toHaveAttribute('aria-expanded', 'false');
    window.history.replaceState(null, '', '/integrations/kaipoke#trouble');
    fireEvent(window, new HashChangeEvent('hashchange'));
    expect(trouble).toHaveAttribute('aria-expanded', 'true');
  });

  it('月をまとめて送っている間は、上の 1 行がその 1 回を言い、［止める］はその 1 回を止める', () => {
    state.live = liveRunning('apply');
    state.monthSend = {
      month: '2027-01',
      active: {
        id: 'run-1',
        month: '2027-01',
        state: 'running',
        stop_requested: false,
        totals: { sent: 350, failed: 2, unknown: 2 },
      },
      latest: null,
      step: { state: 'running', last_sent_at: null, changed_after: false },
      evening_warning: null,
    };
    render(<KaipokeIntegrationPage />);
    expect(screen.queryByTestId('running-banner')).toBeNull();
    const banner = screen.getByTestId('month-send-banner');
    expect(banner).toHaveTextContent(
      'いま1月の予定をまとめて送っています（送れた 350 件・失敗 2 件・結果不明 2 件）',
    );
    fireEvent.click(within(banner).getByRole('button', { name: '止める' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '止める' }));
    expect(state.stopMonthSend).toHaveBeenCalledWith('run-1', expect.anything());
    expect(state.stopMutate).not.toHaveBeenCalled();
    // 止められなかったときは知らせる。
    const opts = state.stopMonthSend.mock.calls[0]?.[1] as { onError: (e: Error) => void };
    opts.onError(new Error('もう終わっています'));
    expect(state.toastError).toHaveBeenCalledWith('もう終わっています');
  });
});

describe('カイポケ連携の画面', () => {
  it('上から 月末の準備 → 今月のようす → 月の締め → 困ったとき → 仕組みのようす の順に並ぶ', () => {
    const { container } = render(<KaipokeIntegrationPage />);
    const ids = ['month-prep', 'month-status', 'month-close', 'fold-trouble', 'fold-system'];
    const nodes = ids.map((id) => screen.getByTestId(id));
    for (let i = 1; i < nodes.length; i += 1) {
      expect(
        nodes[i - 1]!.compareDocumentPosition(nodes[i]!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
    expect(screen.getByRole('heading', { name: 'カイポケ連携' })).toBeInTheDocument();
    expect(container.textContent).toContain(
      '月末の準備と、困ったときの道具です。毎日の取り込み・送るは、スケジュールの帯で行います。',
    );
  });

  it('月の締めは畳まずに出し、月の実績の流れをそのまま置く', () => {
    render(<KaipokeIntegrationPage />);
    const close = screen.getByTestId('month-close');
    expect(
      within(close).getByRole('heading', { name: '月の締め：実績を合わせる' }),
    ).toBeInTheDocument();
    expect(within(close).getByTestId('monthly-actual-tab')).toBeInTheDocument();
    expect(close).toHaveAttribute('id', 'month-close');
    // 毎日の実績の送信の案内は、今日の同期を使う拠点があるときだけ
    expect(close).not.toHaveTextContent('実績を送る');
  });

  it('今日の同期を使う拠点があるときは、月の締めに毎日の実績の送信の案内を出す', () => {
    state.dailySyncOffices = [{ id: 'o1', name: '稲毛' }];
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('month-close')).toHaveTextContent(
      '毎日の実績の送信は、記録の画面の「実績を送る」で行います。',
    );
  });

  it('困ったとき・仕組みのようすは既定で閉じ、押すと開く', () => {
    render(<KaipokeIntegrationPage />);
    const trouble = screen.getByRole('button', { name: /困ったとき/ });
    const system = screen.getByRole('button', { name: /仕組みのようす/ });
    expect(trouble).toHaveAttribute('aria-expanded', 'false');
    expect(system).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('trouble-tools')).toBeNull();
    expect(screen.queryByTestId('recent-records')).toBeNull();
    fireEvent.click(system);
    expect(screen.getByTestId('recent-records')).toBeInTheDocument();
    fireEvent.click(trouble);
    expect(screen.getByTestId('trouble-tools')).toBeInTheDocument();
  });

  it('動いている間はページの上に 1 行を出し、［止める］と［そこへ行く］を並べ、［そこへ行く］で困ったときを開く', () => {
    state.live = liveRunning('replace-inbound');
    render(<KaipokeIntegrationPage />);
    const banner = screen.getByTestId('running-banner');
    expect(banner).toHaveTextContent('いま入れ替えて取り込んでいます（42 / 118）');
    expect(within(banner).getByRole('button', { name: '止める' })).toBeInTheDocument();
    // 動いていても仕組みのようすは自動で開かない (12/5 PO)
    expect(screen.getByRole('button', { name: /仕組みのようす/ })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
    fireEvent.click(within(banner).getByRole('button', { name: 'そこへ行く' }));
    expect(screen.getByRole('button', { name: /困ったとき/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
  });

  it('スケジュールの帯から送った週 (選んだ月の外) は 2 の札へ寄せず、上の 1 行の［止める］で止められる', () => {
    state.live = liveRunning('apply', null, { week_start: '2026-12-07' });
    render(<KaipokeIntegrationPage />);
    const banner = screen.getByTestId('running-banner');
    expect(banner).toHaveTextContent('いまカイポケへ送っています（42 / 118）');
    expect(within(banner).queryByRole('button', { name: 'そこへ行く' })).toBeNull();
    fireEvent.click(within(banner).getByRole('button', { name: '止める' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '止める' }));
    expect(state.stopMutate).toHaveBeenCalledWith('00000000-0000-4000-8000-000000000001');
  });

  it('出す札が分からない操作は、上の 1 行に［止める］を出し、確かめてから止める', () => {
    state.live = liveRunning('plan-actual-compare');
    render(<KaipokeIntegrationPage />);
    const banner = screen.getByTestId('running-banner');
    expect(banner).toHaveTextContent('いま予定と実績を見比べています');
    expect(within(banner).queryByRole('button', { name: 'そこへ行く' })).toBeNull();
    fireEvent.click(within(banner).getByRole('button', { name: '止める' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('ここまで送った分は残ります。残りは送りません。');
    fireEvent.click(within(dialog).getByRole('button', { name: '止める' }));
    expect(state.stopMutate).toHaveBeenCalledWith('00000000-0000-4000-8000-000000000001');
  });

  it('ページを開いたときから、らく助エージェントへ「月末の準備・送る」の文脈を出し、月の締めを触るとそちらに替える', () => {
    render(<KaipokeIntegrationPage />);
    expect(currentScreenContext('/integrations/kaipoke')).toMatchObject({
      screen: 'integrations',
      tab: 'month_prep',
      direction: 'send',
    });
    fireEvent.pointerDown(screen.getByTestId('monthly-actual-tab'));
    expect(currentScreenContext('/integrations/kaipoke')).toEqual({
      screen: 'integrations',
      tab: 'month_close',
    });
  });

  it('動いていなければ 1 行を出さない', () => {
    render(<KaipokeIntegrationPage />);
    expect(screen.queryByTestId('running-banner')).toBeNull();
  });

  it('ライブモニター・実行ログ・英語の状態・登録のボタン・使わない言葉を画面に出さない', () => {
    state.live = liveRunning('apply', 'apply');
    const { container } = render(<KaipokeIntegrationPage />);
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/ライブモニター|稼働状況|kaipoke-api|raw robot log|非常停止/);
    expect(text).not.toMatch(
      /completed|running|fetch|push|ジョブ|RPA|dry-run|本番反映|反映|突合|ワークフロー|修正|直す|直し/,
    );
    expect(container.querySelector('iframe')).toBeNull();
    expect(text).not.toMatch(/音声記録の利用状況|Geocoding/);
  });

  it('つながらないときは英語の状態でなく、ふつうの言葉で知らせる', () => {
    state.live = {
      reachable: false,
      running: false,
      error: 'ECONNREFUSED',
      latestJob: null,
    };
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('kaipoke-unreachable')).toHaveTextContent(
      'カイポケとつなぐ仕組みに届きません',
    );
    // 管理者だけの画面なので「管理者に知らせて」とは書かず、することを書く
    expect(screen.getByTestId('kaipoke-unreachable')).not.toHaveTextContent('管理者に');
    expect(screen.getByTestId('kaipoke-unreachable')).toHaveTextContent('保守の担当');
    expect(screen.queryByText(/ECONNREFUSED/)).toBeNull();
  });

  it('管理者でないときは「管理者だけが使えます」だけを出し、ボタンを出さない', () => {
    state.role = 'staff';
    render(<KaipokeIntegrationPage />);
    expect(screen.getByText('管理者だけが使えます')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByTestId('month-prep')).toBeNull();
  });
});

describe('カイポケの確認画面で止まっているとき', () => {
  it('つながっている間は小さく出し、確認を通してつなげるときはそのボタンを出す', () => {
    window.history.replaceState(null, '', '/integrations/kaipoke?view=new');
    const live = { reachable: true, running: false, latestJob: null };
    const since = new Date(2026, 11, 26, 14, 5).toISOString();
    state.live = { ...live, sessionHold: { held: true, since } };
    const { unmount } = render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('kaipoke-hold-note')).toHaveTextContent('12/26 14:05 から');
    unmount();
    state.live = {
      ...live,
      humanCheck: { blocked: true, since: null },
      humanAssist: { enabled: true, active: false },
      sessionHold: { held: false, since: null },
    };
    render(<KaipokeIntegrationPage />);
    expect(screen.queryByTestId('kaipoke-hold-note')).toBeNull();
    expect(screen.getByTestId('kaipoke-assist-open')).toBeInTheDocument();
  });

  it('新しい画面にも知らせを出し、CSV の入口を押すと「困ったとき」が開く', async () => {
    window.history.replaceState(null, '', '/integrations/kaipoke?view=new');
    state.live = {
      reachable: true,
      running: false,
      latestJob: null,
      humanCheck: { blocked: true, since: null },
    };
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('kaipoke-human-check')).toBeInTheDocument();
    expect(screen.queryByTestId('trouble-tools')).toBeNull();
    fireEvent.click(screen.getByTestId('kaipoke-human-check-csv'));
    expect(await screen.findByTestId('trouble-tools')).toBeInTheDocument();
  });
});
