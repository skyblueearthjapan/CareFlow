/** /dashboard: スタッフ別の実績 (B カード → C 1 人) + 今日の運用。一般も同じ表示を見るだけ
 * (staff-view-all-design-2026-12-20)。
 *
 * 設計: docs/plans/dashboard-staff-performance-design-2026-09-30.md §4〜§6。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

const useSession = vi.fn();
vi.mock('next-auth/react', () => ({
  useSession: () => useSession(),
}));

const useDashboardKpi = vi.fn();
const useDashboardTrend = vi.fn();
const useStaffPerformance = vi.fn();
vi.mock('@/lib/queries/dashboard', () => ({
  useDashboardKpi: () => useDashboardKpi(),
  useDashboardTrend: (...a: unknown[]) => useDashboardTrend(...a),
  useStaffPerformance: (...a: unknown[]) => useStaffPerformance(...a),
}));

// キャンセル見込み・キャンセル率 (読みは一般も・判定は管理者だけ)
const useCancelCandidates = vi.fn();
const useCancelRates = vi.fn();
const useCancelRateDetail = vi.fn();
vi.mock('@/lib/queries/cancelRate', () => ({
  useCancelCandidates: (...a: unknown[]) => useCancelCandidates(...a),
  useCancelRates: (...a: unknown[]) => useCancelRates(...a),
  useCancelRateDetail: (...a: unknown[]) => useCancelRateDetail(...a),
  useDecideCancelCandidate: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  mountedCancelRows: new Set<string>(),
}));

// 「M月の休み」のカード (休み・勤務表の月の API)
const useLeaveMonthSummary = vi.fn();
vi.mock('@/lib/queries/leave', () => ({
  useLeaveMonthSummary: (...a: unknown[]) => useLeaveMonthSummary(...a),
}));

import type { PerformanceMetrics, StaffPerformanceResponse } from '@/lib/schemas/dashboard';

import DashboardPage from '../page';

beforeAll(() => {
  // recharts の ResponsiveContainer が使う (jsdom には無い)。
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

function metrics(over: Partial<PerformanceMetrics> = {}): PerformanceMetrics {
  return {
    days: 4,
    visits: 20,
    patients: 12,
    per_day: 5,
    plan_min: 36,
    actual_min: null,
    actual_samples: 0,
    arrival_only: 0,
    qr_ratio: 0,
    km_total: 100,
    km_per_day: 25,
    km_per_visit: 5,
    skipped_legs: 0,
    visit_min_per_day: 180,
    travel_min_per_day: 75,
    meeting_min_per_day: 30,
    idle_min_per_day: 60,
    meeting_min_total: 120,
    no_show_count: 0,
    accompany_days: 0,
    accompany_visits: 0,
    pair_visits: 0,
    trainee_visits: 0,
    days_over_caution: 0,
    days_over_heavy: 0,
    farthest_km_avg: 6.2,
    farthest_km_max: 9.1,
    outside_ratio: 0.15,
    short_leg_ratio: 0.2,
    staff_count: null,
    ...over,
  };
}

const OFFICE_A = '11111111-1111-4111-8111-111111111111';
const OFFICE_B = '22222222-2222-4222-8222-222222222222';
const S1 = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const S2 = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';

const PERF: StaffPerformanceResponse = {
  date_from: '2026-09-01',
  date_to: '2026-09-13',
  office_id: null,
  travel_speed_kmh: 20,
  min_actual_samples: 5,
  distance_lines: { target_km: 22, caution_km: 28, heavy_km: 36 },
  weeks: [
    { start: '2026-09-01', end: '2026-09-06' },
    { start: '2026-09-07', end: '2026-09-13' },
  ],
  offices: [
    { id: OFFICE_A, name: '第一ステーション', short_label: '一' },
    { id: OFFICE_B, name: '第二ステーション', short_label: '二' },
  ],
  team: {
    period: metrics({
      visits: 40,
      days: 8,
      staff_count: 2,
      qr_ratio: 0.1,
      actual_samples: 4,
      no_show_count: 2,
    }),
    weeks: [metrics({ staff_count: 2 }), metrics({ staff_count: 2 })],
  },
  staff: [
    {
      staff_id: S1,
      name: '佐藤 花子',
      office_id: OFFICE_A,
      office_short: '一',
      is_manager: true,
      is_trainee: false,
      qualification: '准看護師',
      period: metrics({
        per_day: 5.5,
        actual_min: 41,
        actual_samples: 6,
        qr_ratio: 0.3,
        km_per_day: 30,
        days_over_caution: 3,
        days_over_heavy: 1,
      }),
      weeks: [metrics({ per_day: 5 }), metrics({ per_day: 6 })],
    },
    {
      staff_id: S2,
      name: '鈴木 次郎',
      office_id: OFFICE_B,
      office_short: '二',
      is_manager: false,
      is_trainee: true,
      qualification: '看護師',
      period: metrics({
        per_day: 4.5,
        arrival_only: 3,
        no_show_count: 2,
        accompany_days: 2,
        accompany_visits: 3,
        pair_visits: 1,
        trainee_visits: 2,
      }),
      weeks: [
        metrics({
          per_day: 4,
          no_show_count: 2,
          accompany_days: 1,
          accompany_visits: 2,
          pair_visits: 1,
          trainee_visits: 1,
        }),
        metrics({ days: 0, visits: 0, per_day: null }),
      ],
    },
  ],
};

const KPI = {
  today_visits: 12,
  today_completed: 3,
  today_unassigned: 1,
  today_overlapping: 0,
  this_week_visits: 48,
  this_week_completion_rate: 0.5,
};

beforeEach(() => {
  useDashboardKpi.mockReturnValue({ data: KPI, isLoading: false, isError: false });
  useDashboardTrend.mockReturnValue({
    data: { items: [], days: 7, start_date: '2026-09-24', end_date: '2026-09-30' },
    isLoading: false,
    isError: false,
  });
  useStaffPerformance.mockReset();
  useStaffPerformance.mockReturnValue({ data: PERF, isLoading: false, isError: false });
  useCancelCandidates.mockReset();
  useCancelCandidates.mockReturnValue({
    data: { month: '2026-12', undecided_count: 0, items: [] },
    isError: false,
  });
  useCancelRates.mockReset();
  useCancelRates.mockReturnValue({
    data: {
      month: '2026-09',
      undecided_count: 1,
      weeks_covered: ['2026-09-07'],
      weeks_pending: [],
      staff: [
        {
          staff_id: S1,
          name: '佐藤 花子',
          baseline_visits: 40,
          patient_cancels: 2,
          office_cancels: 1,
          total_cancels: 3,
          rate_patient: 0.05,
          rate_office: 0.025,
          rate_total: 0.075,
          undecided: 1,
        },
      ],
    },
    isError: false,
  });
  useCancelRateDetail.mockReset();
  useCancelRateDetail.mockReturnValue({
    data: {
      staff_id: S1,
      name: '佐藤 花子',
      month: '2026-09',
      patients: [
        {
          patient_id: 'p-1',
          name: '山田 一郎',
          baseline_visits: 8,
          patient_cancels: 2,
          office_cancels: 1,
          total_cancels: 3,
        },
      ],
    },
    isError: false,
  });
  useLeaveMonthSummary.mockReset();
  useLeaveMonthSummary.mockReturnValue({
    data: {
      confirmed: false,
      pending_count: 2,
      short_staff_count: 1,
      kaipoke_action_count: 1,
    },
    isLoading: false,
    isError: false,
  });
});

function asRole(role: 'admin' | 'staff') {
  useSession.mockReturnValue({ data: { user: { role } }, status: 'authenticated' });
}

describe('管理者', () => {
  it('「M月の休み：申請中 N 件・足りない人 N 人・カイポケで要対応 N 件」から休み・勤務表へ', () => {
    asRole('admin');
    render(<DashboardPage />);
    const card = screen.getByTestId('leave-dashboard-card');
    expect(card).toHaveTextContent('申請中 2 件・足りない人 1 人・カイポケで要対応 1 件');
    const month = String(useLeaveMonthSummary.mock.calls[0]?.[0]);
    expect(month).toMatch(/^\d{4}-\d{2}$/);
    expect(card).toHaveTextContent(`${Number(month.slice(5))}月の休み`);
    expect(within(card).getByRole('link', { name: /休み・勤務表で開く/ })).toHaveAttribute(
      'href',
      `/admin/leave?month=${month}`,
    );
  });

  it('チーム全体の数字・QR の注意書き・今日の運用・注意の 3 点を出す', () => {
    asRole('admin');
    render(<DashboardPage />);
    expect(
      screen.getByText('スタッフごとの訪問の実績を、件数・時間・移動で見ます。'),
    ).toBeInTheDocument();
    expect(screen.getByText('1 人 1 日あたり')).toBeInTheDocument();
    expect(screen.getByText('QR で時間が取れた訪問')).toBeInTheDocument();
    // 上段: 不在の件数 (訪問件数には含めたまま)。
    expect(
      screen.getByText('2 人・のべ 8 日・うち不在 2 件（2 名訪問・新人の同行も 1 件と数えます）'),
    ).toBeInTheDocument();
    // 管理者の画面では 7 日のトレンドを呼ばない。
    expect(useDashboardTrend).toHaveBeenLastCalledWith(7, { enabled: false });
    expect(screen.getByRole('note')).toHaveTextContent('QR の到着と退出が揃った訪問（10%）');
    // 今日の運用は小さく残す。
    const ops = screen.getByTestId('ops-summary');
    expect(within(ops).getByText('今日の訪問')).toBeInTheDocument();
    expect(within(ops).getByText('12 件')).toBeInTheDocument();
    const caveats = screen.getByTestId('perf-caveats');
    expect(caveats).toHaveTextContent('実績の時間は参考値です。');
    expect(caveats).toHaveTextContent('役割の札');
    expect(caveats).toHaveTextContent('距離は直線です。');
    expect(caveats).toHaveTextContent('拠点との行き帰りを含みます。');
    expect(screen.getByTestId('perf-distance-lines')).toHaveTextContent(
      '目安 22 km・注意 28 km・多い 36 km',
    );
    // 実績は「今月」から始まる。
    const params = useStaffPerformance.mock.calls.at(-1)?.[0] as { from: string; enabled: boolean };
    expect(params.from).toMatch(/^\d{4}-\d{2}-01$/);
    expect(params.enabled).toBe(true);
  });

  it('B: 1 人 1 枚のカードに役割の札と実績を出す', () => {
    asRole('admin');
    render(<DashboardPage />);
    const cards = screen.getAllByTestId('perf-staff-card');
    expect(cards).toHaveLength(2);
    const first = within(cards[0]!);
    expect(first.getByText('佐藤 花子')).toBeInTheDocument();
    for (const tag of ['一', '管理者', '准看護師', '出勤 4 日']) {
      expect(first.getByText(tag)).toBeInTheDocument();
    }
    expect(first.getByText('実績 41 分・QR 6 件')).toBeInTheDocument();
    const second = within(cards[1]!);
    expect(second.getByText('新人')).toBeInTheDocument();
    expect(second.queryByText('准看護師')).not.toBeInTheDocument();
    expect(second.getByText('実績 —（到着のみ 3 件）')).toBeInTheDocument();
    // 不在は 訪問 の横に、N > 0 のときだけ。
    expect(second.getByText('利用者 12 名・うち不在 2 件')).toBeInTheDocument();
    expect(first.queryByText(/うち不在/)).not.toBeInTheDocument();
    // 複 (2 名訪問の 2 人目)・新人の同行は訪問件数に入れ、内訳を N > 0 のときだけ出す。
    expect(second.getByTestId('perf-accompany')).toHaveTextContent(
      'うち 複 1 件・新人の同行 2 件（訪問 20 件に含めています）',
    );
    expect(first.queryByTestId('perf-accompany')).not.toBeInTheDocument();
    // 距離の見張り: 注意の線を超えた日数と 3 項目。1 日 30 km は注意の色。
    expect(first.getByTestId('perf-distance-watch')).toHaveTextContent(
      '28 km 超え 3 日（うち 36 km 超え 1 日）・遠いお宅 平均 6.2 km（最大 9.1）・拠点の外 15%・1 km 未満の移動 20%',
    );
    expect(second.getByTestId('perf-distance-watch')).toHaveTextContent('28 km 超え 0 日・');
    expect(first.getByText('移動（直線）').parentElement).toHaveClass('bg-warning-bg');
    expect(second.getByText('移動（直線）').parentElement).not.toHaveClass('bg-warning-bg');
    // カードは article・押す所は名前付きのボタン。
    expect(cards[0]!.tagName).toBe('ARTICLE');
    expect(
      screen.getByRole('button', { name: '佐藤 花子の実績をくわしく見る' }),
    ).toBeInTheDocument();
  });

  it('見出しの横に「キャンセル見込み ＋N」を置き、押すと窓で一覧を開く', () => {
    asRole('admin');
    useCancelCandidates.mockReturnValue({
      data: { month: '2026-12', undecided_count: 2, items: [] },
      isError: false,
    });
    render(<DashboardPage />);
    // 大きな欄は置かない。
    expect(screen.queryByTestId('cancel-candidates')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cancel-rates')).not.toBeInTheDocument();
    // 今月と前の月の未判定を合わせる (2 + 2)。
    const button = screen.getByTestId('cancel-candidates-button');
    expect(button.closest('header')).not.toBeNull();
    expect(screen.getByTestId('cancel-candidates-badge')).toHaveTextContent('＋4');
    const months = useCancelCandidates.mock.calls.map((c) => `${String(c[0])}:${String(c[1])}`);
    expect(new Set(months).size).toBeGreaterThanOrEqual(2);
    expect(months.every((m) => /^\d{4}-\d{2}:true$/.test(m))).toBe(true);
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByTestId('cancel-candidates')).toBeInTheDocument();
    expect(within(dialog).getByText('この月のキャンセル見込みはありません。')).toBeInTheDocument();
  });

  it('カードにその月のキャンセルを 1 行で出す (率の月 = 期間の始めの月)', () => {
    asRole('admin');
    render(<DashboardPage />);
    const cards = screen.getAllByTestId('perf-staff-card');
    expect(within(cards[0]!).getByTestId('perf-cancel-line')).toHaveTextContent(
      '9月キャンセル 3 件（7.5%）・患者様 2・事業所 1',
    );
    // 率の行が無い職員は「—」
    expect(within(cards[1]!).getByTestId('perf-cancel-line')).toHaveTextContent('キャンセル —');
    const params = useStaffPerformance.mock.calls.at(-1)?.[0] as { from: string };
    expect(useCancelRates.mock.calls.at(-1)?.[0]).toBe(params.from.slice(0, 7));
    expect(screen.getByTestId('perf-cancel-caveat')).toHaveTextContent(
      'キャンセルは月ごとに数えます。',
    );
  });

  it('1 人を深く見る画面に、キャンセルの件数・未判定と患者様ごとの内訳を出す', () => {
    asRole('admin');
    render(<DashboardPage />);
    fireEvent.click(screen.getByRole('button', { name: '佐藤 花子の実績をくわしく見る' }));
    const panel = screen.getByTestId('perf-cancel');
    expect(within(panel).getByTestId('perf-cancel-summary')).toHaveTextContent(
      '元の予定 40 件・キャンセル 3 件（7.5%）（患者様の都合 2 件（5.0%）・事業所の都合 1 件（2.5%））・未判定 1 件',
    );
    expect(within(panel).getByTestId('perf-cancel-coverage')).toHaveTextContent(
      '9/7 の週から数えています',
    );
    expect(within(panel).getByTestId('cancel-rate-detail')).toHaveTextContent(
      '山田 一郎 様8 件2 件1 件3 件',
    );
    expect(useCancelRateDetail.mock.calls.at(-1)?.[0]).toBe(S1);
  });

  it('チームの実績の時間は「全員の QR 記録の平均」と書く', () => {
    asRole('admin');
    useStaffPerformance.mockReturnValue({
      data: {
        ...PERF,
        team: { ...PERF.team, period: { ...PERF.team.period, actual_min: 38, actual_samples: 9 } },
      },
      isLoading: false,
      isError: false,
    });
    render(<DashboardPage />);
    expect(screen.getByText('実績 38 分（全員の QR 記録の平均・9 件）')).toBeInTheDocument();
  });

  it('カードを押すと C (1 人を深く見る) が開き、戻れる', () => {
    asRole('admin');
    render(<DashboardPage />);
    fireEvent.click(screen.getByRole('button', { name: '鈴木 次郎の実績をくわしく見る' }));
    const deep = screen.getByTestId('perf-deep-view');
    expect(within(deep).getAllByTestId('perf-line-chart')).toHaveLength(4);
    expect(within(deep).getByText('1 日あたりの訪問件数')).toBeInTheDocument();
    expect(within(deep).getByText('1 日あたりの訪問の合間')).toBeInTheDocument();
    // 凡例 (系列が 2 本以上)。
    expect(within(deep).getAllByText('チーム平均').length).toBeGreaterThan(0);
    // 凡例と週の表の見出しの両方。
    expect(within(deep).getAllByText('実績（QR）')).toHaveLength(2);
    // 1 日の内訳: 会議・研修などを合間と分けて出す。
    const breakdown = screen.getByTestId('perf-breakdown');
    expect(breakdown).toHaveTextContent('会議・研修など 0:30');
    expect(breakdown).toHaveTextContent('訪問の合間 1:00');
    expect(breakdown).toHaveTextContent('時速 20km');
    expect(deep).toHaveTextContent('うち不在 2 件（訪問件数に含めています）');
    expect(deep).toHaveTextContent('うち 複 1 件・新人の同行 2 件（訪問件数に含めています）');
    expect(within(deep).getByText('会議・研修など（週計）')).toBeInTheDocument();
    // 移動距離の見張り (3 項目と定義)・推移の目安の線の凡例。
    const distance = screen.getByTestId('perf-distance');
    expect(distance).toHaveTextContent('いちばん遠いお宅6.2 km');
    expect(distance).toHaveTextContent('拠点の外の利用者15%');
    expect(distance).toHaveTextContent('1 km 未満の移動20%');
    expect(distance).toHaveTextContent('拠点との行き帰りを含みます');
    expect(within(deep).getByText('注意 28 km')).toBeInTheDocument();
    expect(within(deep).getByText('28 km 超え')).toBeInTheDocument();
    // 週ごとの表 (訪問の無い週は「—」)。
    const rows = within(screen.getByTestId('perf-week-table')).getAllByRole('row');
    expect(rows).toHaveLength(3);
    expect(rows[2]).toHaveTextContent('9/7 の週');
    expect(rows[2]).toHaveTextContent('—');
    // 週ごとの不在と、うち 複・新人。
    const head = within(rows[0]!)
      .getAllByRole('columnheader')
      .map((th) => th.textContent);
    expect(head).toEqual(expect.arrayContaining(['うち不在', 'うち 複・新人']));
    expect(rows[1]).toHaveTextContent('2 件');
    expect(rows[1]).toHaveTextContent('複 1・新人 1');

    // 戻るボタンは上と下の 2 か所にある。
    const backs = screen.getAllByRole('button', { name: /全員のカードに戻る/ });
    expect(backs).toHaveLength(2);
    fireEvent.click(backs[1]!);
    expect(screen.queryByTestId('perf-deep-view')).not.toBeInTheDocument();
    expect(screen.getAllByTestId('perf-staff-card')).toHaveLength(2);

    // Esc キーでも戻れる。
    fireEvent.click(screen.getByRole('button', { name: '鈴木 次郎の実績をくわしく見る' }));
    expect(screen.getByTestId('perf-deep-view')).toBeInTheDocument();
    // らく助の窓や開いているダイアログで Esc を押したときは戻らない。
    const agent = document.createElement('section');
    agent.className = 'rk-agent';
    const agentButton = document.createElement('button');
    agent.appendChild(agentButton);
    document.body.appendChild(agent);
    fireEvent.keyDown(agentButton, { key: 'Escape' });
    expect(screen.getByTestId('perf-deep-view')).toBeInTheDocument();
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    document.body.appendChild(dialog);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('perf-deep-view')).toBeInTheDocument();
    agent.remove();
    dialog.remove();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('perf-deep-view')).not.toBeInTheDocument();
  });

  describe('期間 (今日 = 2026-10-01 JST)', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['Date'] });
      vi.setSystemTime(new Date('2026-10-01T03:00:00Z'));
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    const last = () => useStaffPerformance.mock.calls.at(-1)?.[0] as Record<string, unknown>;

    it('今月は今日まで・先月は 9/1〜9/30・拠点で絞り込む', () => {
      asRole('admin');
      render(<DashboardPage />);
      expect(last()).toMatchObject({ from: '2026-10-01', to: '2026-10-01', officeId: null });
      fireEvent.click(screen.getByRole('button', { name: '第二ステーション' }));
      expect(last().officeId).toBe(OFFICE_B);
      fireEvent.click(screen.getByRole('button', { name: '先月' }));
      expect(last()).toMatchObject({ from: '2026-09-01', to: '2026-09-30', enabled: true });
      expect(screen.getByText('9/1〜9/30')).toBeInTheDocument();
    });

    it('任意は 93 日までにする', () => {
      asRole('admin');
      render(<DashboardPage />);
      fireEvent.click(screen.getByRole('button', { name: '任意' }));
      fireEvent.change(screen.getByLabelText('期間の始め'), { target: { value: '2026-05-01' } });
      fireEvent.change(screen.getByLabelText('期間の終わり'), { target: { value: '2026-09-30' } });
      expect(screen.getByText('期間は 93 日以内で選んでください。')).toBeInTheDocument();
      expect(last().enabled).toBe(false);
      fireEvent.change(screen.getByLabelText('期間の始め'), { target: { value: '2026-07-01' } });
      expect(last()).toMatchObject({ from: '2026-07-01', to: '2026-09-30', enabled: true });
    });
  });

  it('QR の割合が取れないときは % を付けない', () => {
    asRole('admin');
    useStaffPerformance.mockReturnValue({
      data: { ...PERF, team: { ...PERF.team, period: { ...PERF.team.period, qr_ratio: null } } },
      isLoading: false,
      isError: false,
    });
    render(<DashboardPage />);
    const tile = screen.getByText('QR で時間が取れた訪問').parentElement!;
    expect(tile).toHaveTextContent('—');
    expect(tile).not.toHaveTextContent('%');
  });
});

describe('権限が分かる前', () => {
  it('枠だけ出し、staff の画面も実績も出さない', () => {
    useSession.mockReturnValue({ data: null, status: 'loading' });
    render(<DashboardPage />);
    expect(screen.getByTestId('dashboard-loading')).toBeInTheDocument();
    expect(screen.queryByText('今週完了率')).not.toBeInTheDocument();
    expect(useStaffPerformance).not.toHaveBeenCalled();
    expect(screen.queryByTestId('leave-dashboard-card')).not.toBeInTheDocument();
    expect(useLeaveMonthSummary).not.toHaveBeenCalled();
    expect(useDashboardTrend).toHaveBeenLastCalledWith(7, { enabled: false });
  });
});

describe('staff ロール (一般も管理者と同じ範囲を見るだけ・staff-view-all-design-2026-12-20)', () => {
  it('管理者と同じ全員分の表示を出し、7 日のトレンドは呼ばない', () => {
    asRole('staff');
    render(<DashboardPage />);
    expect(
      screen.getByText('スタッフごとの訪問の実績を、件数・時間・移動で見ます。'),
    ).toBeInTheDocument();
    expect(screen.queryByText('本日の概要と直近 7 日間の訪問トレンド')).not.toBeInTheDocument();
    expect(useDashboardTrend).toHaveBeenLastCalledWith(7, { enabled: false });
    expect(screen.getAllByTestId('perf-staff-card').length).toBeGreaterThan(0);
    expect(screen.getByTestId('ops-summary')).toBeInTheDocument();
    // 休みのカードは入口だけ (月の要約は一般には件数を返さないので出さない)。
    const leaveCard = screen.getByTestId('leave-dashboard-card');
    expect(leaveCard).not.toHaveTextContent('申請中');
    expect(within(leaveCard).getByRole('link', { name: /休み・勤務表で開く/ })).toBeInTheDocument();
    expect(useLeaveMonthSummary.mock.calls.at(-1)?.[1]).toBe(false);
    expect(screen.getAllByTestId('perf-cancel-line').length).toBeGreaterThan(0);
    const params = useStaffPerformance.mock.calls.at(-1)?.[0] as { enabled: boolean };
    expect(params.enabled).toBe(true);
    expect(useCancelRates).toHaveBeenCalled();
  });

  it('キャンセル見込みは見るだけ (判定・数える職員・メモを出さない)', () => {
    asRole('staff');
    useCancelCandidates.mockReturnValue({
      data: {
        month: '2026-12',
        undecided_count: 1,
        items: [
          {
            id: 'c-1',
            week_start: '2026-11-30',
            visit_date: '2026-12-03',
            start_time: '10:00:00',
            end_time: '11:00:00',
            patient: { id: 'p-1', name: '山田 一郎' },
            staff: [{ staff_id: S1, name: '佐藤 花子', counted: true }],
            state: 'provisional',
            flags: [],
            decision: 'patient',
            note: '入院',
            decided_at: '2026-12-04T01:00:00Z',
            decided_by_name: '管理 太郎',
          },
        ],
      },
      isError: false,
    });
    render(<DashboardPage />);
    fireEvent.click(screen.getByTestId('cancel-candidates-button'));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByTestId('cancel-candidate-row')).toHaveTextContent('山田 一郎 様');
    expect(within(dialog).getByTestId('cancel-readonly-decision')).toHaveTextContent(
      '判定：キャンセル（患者様の都合）',
    );
    expect(within(dialog).getByTestId('cancel-readonly-decision')).toHaveTextContent('メモ：入院');
    expect(within(dialog).queryByRole('group', { name: '判定' })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('textbox', { name: 'メモ' })).not.toBeInTheDocument();
    expect(
      within(dialog).queryByRole('button', { name: 'キャンセル（事業所の都合）' }),
    ).not.toBeInTheDocument();
  });
});
