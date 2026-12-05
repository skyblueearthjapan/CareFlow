/**
 * カイポケ連携の画面 — 「使うとき」の順の並び (renkei-page-redesign-design-2026-12-05.md §3)。
 *
 * 各欄の中身は部品ごとの試験で縛る。ここでは並び・畳み方・動いている間の 1 行・
 * 置かないもの (ライブモニター・英語の状態・登録のボタン) と、管理者でないときを見る。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

const state = vi.hoisted(() => ({
  role: 'admin' as string,
  live: undefined as unknown,
  credentials: { configured: true } as { configured: boolean },
  stopMutate: vi.fn(),
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: state.role } }, status: 'authenticated' }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeLive: () => ({ data: state.live, isLoading: false }),
  useKaipokeCredentials: () => ({ data: state.credentials, isSuccess: true }),
  useStopJob: () => ({ mutate: state.stopMutate, isPending: false }),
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
  MonthPrepSection: () => (
    <div data-testid="month-prep">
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
vi.mock('../_components/IntegrationSettingsMenu', () => ({
  IntegrationSettingsMenu: () => <button type="button">設定</button>,
}));

import KaipokeIntegrationPage from '../page';

function liveRunning(op: string | null, command: string | null = null) {
  return {
    reachable: true,
    running: true,
    command,
    processed: 42,
    total: 118,
    logs: ['raw robot log'],
    monitorUrl: 'http://example.invalid/vnc',
    latestJob: {
      id: '00000000-0000-4000-8000-000000000001',
      job_type: 'push',
      status: 'running',
      week_start: '2026-12-07',
      params: op ? { op } : {},
      created_at: '2026-12-05T00:00:00Z',
      updated_at: '2026-12-05T00:00:00Z',
      items: [],
    },
  };
}

beforeEach(() => {
  state.role = 'admin';
  state.live = { reachable: true, running: false, logs: [], latestJob: null };
  state.credentials = { configured: true };
  state.stopMutate.mockReset();
  Element.prototype.scrollIntoView = vi.fn();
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

  it('動いている間はページの上に 1 行を出し、［そこへ行く］で困ったときを開く', () => {
    state.live = liveRunning('replace-inbound');
    render(<KaipokeIntegrationPage />);
    const banner = screen.getByTestId('running-banner');
    expect(banner).toHaveTextContent('いま入れ替えて取り込むをしています（42 / 118）');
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

  it('出す札が分からない操作は、上の 1 行に［止める］を出し、確かめてから止める', () => {
    state.live = liveRunning('plan-actual-compare');
    render(<KaipokeIntegrationPage />);
    const banner = screen.getByTestId('running-banner');
    expect(within(banner).queryByRole('button', { name: 'そこへ行く' })).toBeNull();
    fireEvent.click(within(banner).getByRole('button', { name: '止める' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('ここまで送った分は残ります。残りは送りません。');
    fireEvent.click(within(dialog).getByRole('button', { name: '止める' }));
    expect(state.stopMutate).toHaveBeenCalledWith('00000000-0000-4000-8000-000000000001');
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
      logs: [],
      error: 'ECONNREFUSED',
      latestJob: null,
    };
    render(<KaipokeIntegrationPage />);
    expect(screen.getByTestId('kaipoke-unreachable')).toHaveTextContent(
      'カイポケとつなぐ仕組みに届きません',
    );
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
