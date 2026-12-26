/**
 * 今日の同期の確かめの一覧 (見るだけ・段階 1): まとまり・印・向き・「昨日見送った」・
 * 押すボタンはまだ使えない、一覧を読めなかったときの［もう一度読む］、開き直したときの
 * 読みの使い回し、と、帯の今日の同期は管理者・旗 ON のときだけ on になること (連携の段階 3 §16-2)。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, renderHook, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { QueryClient } from '@tanstack/react-query';
import type * as ReactQuery from '@tanstack/react-query';

import {
  clearRecentDailySyncReads,
  type DailySyncItem,
  type DailySyncReadView,
} from '@/lib/queries/dailySync';
import type * as DailySyncQueries from '@/lib/queries/dailySync';

const { state } = vi.hoisted(() => ({
  state: {
    view: undefined as DailySyncReadView | undefined,
    viewError: null as Error | null,
    refetch: vi.fn(),
    startMutate: vi.fn(),
    patchMutate: vi.fn(),
    offices: [] as Array<{ id: string; name: string }>,
    role: 'admin',
  },
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: state.role } }, status: 'authenticated' }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@/lib/queries/dailySync', async (importOriginal) => ({
  // 使い回しの決まり (dailySyncReadSlot など) は本物を使い、問い合わせの口だけ差し替える。
  ...(await importOriginal<typeof DailySyncQueries>()),
  useStartDailySyncRead: () => ({ mutate: state.startMutate, isPending: false, isError: false }),
  useDailySyncRead: () => ({
    data: state.view,
    isError: state.viewError !== null,
    error: state.viewError,
    isFetching: false,
    refetch: state.refetch,
  }),
  usePatchDailySyncItem: () => ({ mutate: state.patchMutate, isPending: false }),
  useDailySyncOffices: (enabled: boolean) => (enabled ? state.offices : []),
}));

const qc = new QueryClient();
vi.mock('@tanstack/react-query', async (importOriginal) => ({
  ...(await importOriginal<typeof ReactQuery>()),
  useQueryClient: () => qc,
}));

import { KaipokeBlockedProvider } from '@/components/integrations/KaipokeHumanCheck';

import { DailySyncDialog, useDailySyncBand } from '../DailySyncBar';
import { DailySyncPanel, canCheck, describeItem, groupsFor } from '../DailySyncPanel';

function item(over: Partial<DailySyncItem>): DailySyncItem {
  return {
    id: crypto.randomUUID(),
    list_kind: 'plan_in',
    target_type: 'visit',
    target_date: '2026-12-09',
    visit_id: crypto.randomUUID(),
    direction: 'in',
    checked: true,
    skipped_yesterday: false,
    reason: null,
    reason_label: null,
    before: null,
    after: {
      local: { patient: '青木', start: '10:00', end: '11:00', staff: ['佐藤'] },
      kaipoke: { 利用者: '青木', 開始時間: '11:00', 終了時間: '12:00', 職員名１: '佐藤' },
    },
    overwritten: null,
    ...over,
  };
}

function view(items: DailySyncItem[]): DailySyncReadView {
  return {
    job: { id: 'j', status: 'completed', done: 1, total: 1, error: null },
    run: {
      id: 'r',
      kind: 'plan_import',
      status: 'ready',
      sync_date: '2026-12-07',
      read_at: '2026-12-07T00:00:00Z',
      range: {
        name: 'today',
        start: '2026-12-07',
        end: '2026-12-13',
        selected_start: '2026-12-07',
      },
      notes: {},
      counts: { total: items.length },
      stop_reason: null,
      stop_reason_label: null,
      can_run: false,
    },
    items,
  };
}

beforeEach(() => {
  state.view = undefined;
  state.viewError = null;
  state.refetch.mockReset();
  qc.clear();
  clearRecentDailySyncReads();
  state.startMutate.mockReset();
  state.patchMutate.mockReset();
  state.offices = [];
  state.role = 'admin';
});

describe('部品', () => {
  it('取り込むは向きを選ぶまとまりを持ち、実績は退出待ちを持つ', () => {
    expect(groupsFor('plan_import').map((g) => g.key)).toEqual([
      'main',
      'direction',
      'review',
      'untouchable',
    ]);
    expect(groupsFor('actual_send').map((g) => g.key)).toContain('exit_wait');
    expect(groupsFor('plan_send').map((g) => g.key)).not.toContain('direction');
  });

  it('印を付けられない行: 触れない・人が見る・送れない・向きなし', () => {
    expect(canCheck(item({}))).toBe(true);
    expect(canCheck(item({ list_kind: 'untouchable', direction: null }))).toBe(false);
    expect(
      canCheck(item({ list_kind: 'plan_out', direction: 'out', reason: 'not_sendable' })),
    ).toBe(false);
    expect(canCheck(item({ list_kind: 'unknown', direction: null }))).toBe(false);
  });

  it('予定は前・カイポケ・らく助を、実績はカイポケと送る値を並べる', () => {
    const plan = describeItem(item({}));
    expect(plan.who).toBe('青木');
    expect(plan.sides.map((s) => s.label)).toEqual(['カイポケの今', 'らく助の今']);
    expect(plan.sides[0]?.text).toBe('11:00〜12:00 佐藤');
    const actual = describeItem(
      item({
        target_type: 'actual',
        before: { start: '10:00', end: '11:00' },
        after: { patient: '石田', new_start: '10:00', new_end: '10:50', arrival: '10:00' },
      }),
    );
    expect(actual.who).toBe('石田');
    expect(actual.sides.map((s) => `${s.label}:${s.text}`)).toEqual([
      'カイポケの今:10:00〜11:00',
      '送る値:10:00〜10:50',
      'QR:10:00〜（退出なし）',
    ]);
  });
});

describe('DailySyncPanel', () => {
  it('カイポケの確認画面で止まっている間は、開いても読まず、読むボタンも押せない', () => {
    render(
      <KaipokeBlockedProvider value={true}>
        <DailySyncPanel kind="plan_import" officeId="o" autoRead />
      </KaipokeBlockedProvider>,
    );
    expect(state.startMutate).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'カイポケを読む' })).toBeDisabled();
    expect(screen.getByTestId('kaipoke-blocked-note')).toBeInTheDocument();
  });

  it('開くと読む・まとまりごとに出す・押すボタンはまだ使えない', async () => {
    const user = userEvent.setup();
    const changed = item({ skipped_yesterday: true });
    const unknown = item({
      list_kind: 'unknown',
      direction: null,
      checked: false,
      reason: 'month_start_differs',
      reason_label: '月の同期を始めたとき、らく助とカイポケの中身が違っていました',
    });
    const locked = item({
      list_kind: 'untouchable',
      direction: null,
      checked: false,
      reason: 'checked_in',
      reason_label: '打刻済みです',
    });
    state.view = view([changed, unknown, locked]);
    render(<DailySyncPanel kind="plan_import" officeId="o1" autoRead />);

    expect(state.startMutate).toHaveBeenCalledTimes(1);
    expect(state.startMutate.mock.calls[0]?.[0]).toEqual({
      kind: 'plan_import',
      officeId: 'o1',
      range: 'today',
      date: undefined,
    });
    const main = screen.getByRole('region', { name: /取り込む（カイポケで変わった予定）/ });
    expect(within(main).getByText('昨日見送った')).toBeInTheDocument();
    const dir = screen.getByRole('region', { name: /向きを選ぶ/ });
    expect(within(dir).getByText(/中身が違っていました/)).toBeInTheDocument();
    const untouchable = screen.getByRole('region', { name: /触れない/ });
    expect(within(untouchable).getByRole('checkbox')).toBeDisabled();
    const run = screen.getByRole('button', { name: '⇩ らく助へ取り込む' });
    expect(run).toBeDisabled();
    expect(screen.getByText('取り込むのは次の段で使えるようになります')).toBeInTheDocument();

    // 印を外す・向きを選ぶは BE に残す。
    await user.click(within(main).getByRole('checkbox'));
    expect(state.patchMutate.mock.calls[0]?.[0]).toEqual({ itemId: changed.id, checked: false });
    await user.click(within(dir).getByRole('button', { name: '⇧ らく助を正' }));
    expect(state.patchMutate.mock.calls[1]?.[0]).toEqual({ itemId: unknown.id, direction: 'out' });
    expect(within(dir).getByRole('checkbox')).toBeDisabled();
  });

  it('送るは「送るのは次の段で使えるようになります」・取り込みが残っていれば知らせる', () => {
    const v = view([
      item({ list_kind: 'plan_out', direction: 'out', reason: 'not_sendable', checked: false }),
    ]);
    v.run.kind = 'plan_send';
    v.run.notes = { pending_import_count: 2 };
    state.view = v;
    render(<DailySyncPanel kind="plan_send" officeId="o1" />);
    expect(state.startMutate).not.toHaveBeenCalled();
    expect(screen.getByText('送るのは次の段で使えるようになります')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '⇧ カイポケへ送る' })).toBeDisabled();
    expect(screen.getByText(/先に取り込んでください/)).toBeInTheDocument();
    expect(screen.getByRole('checkbox')).toBeDisabled();
  });

  it('一覧を読めなかったら回し続けず、理由と［もう一度読む］を出す', async () => {
    const user = userEvent.setup();
    state.startMutate.mockImplementation((_vars, opts) =>
      opts.onSuccess({ job_id: 'job-1', run_id: 'r', kind: 'plan_import', evening_warning: null }),
    );
    state.viewError = new Error('Internal Server Error');
    render(<DailySyncPanel kind="plan_import" officeId="o1" autoRead />);
    expect(screen.queryByText(/カイポケを読んでいます/)).toBeNull();
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Internal Server Error');
    await user.click(within(alert).getByRole('button', { name: 'もう一度読む' }));
    expect(state.refetch).toHaveBeenCalledTimes(1);
    // 読み直すボタンも押せる (回り続けない)。
    expect(screen.getByRole('button', { name: 'カイポケを読み直す' })).toBeEnabled();
  });

  it('開き直したとき、同じ範囲の読みが 60 秒以内なら二度読まない', () => {
    state.startMutate.mockImplementation((_vars, opts) =>
      opts.onSuccess({ job_id: 'job-1', run_id: 'r', kind: 'plan_import', evening_warning: null }),
    );
    state.view = view([]);
    const first = render(<DailySyncPanel kind="plan_import" officeId="o1" autoRead />);
    expect(state.startMutate).toHaveBeenCalledTimes(1);
    first.unmount();
    render(<DailySyncPanel kind="plan_import" officeId="o1" autoRead />);
    expect(state.startMutate).toHaveBeenCalledTimes(1);
    // 別の拠点は別の読み。
    render(<DailySyncPanel kind="plan_import" officeId="o2" autoRead />);
    expect(state.startMutate).toHaveBeenCalledTimes(2);
  });

  it('止まった一覧は理由を出す', () => {
    const v = view([]);
    v.run.status = 'failed';
    v.run.stop_reason_label = 'カイポケの事業所名が合いません';
    state.view = v;
    render(<DailySyncPanel kind="plan_import" officeId="o1" />);
    expect(screen.getByRole('alert')).toHaveTextContent('カイポケの事業所名が合いません');
  });
});

describe('useDailySyncBand・DailySyncDialog (帯の今日の同期)', () => {
  it('旗が ON の拠点が無ければ off', () => {
    const { result } = renderHook(() => useDailySyncBand(null));
    expect(result.current.on).toBe(false);
  });

  it('管理者でなければ off', () => {
    state.role = 'staff';
    state.offices = [{ id: 'o1', name: '稲毛' }];
    const { result } = renderHook(() => useDailySyncBand(null));
    expect(result.current.on).toBe(false);
  });

  it('全拠点のときは旗が ON の拠点を並べ、拠点を選ぶときはその拠点の旗だけで決める', () => {
    state.offices = [
      { id: 'o1', name: '稲毛' },
      { id: 'o2', name: '幕張' },
    ];
    const all = renderHook(() => useDailySyncBand(null));
    expect(all.result.current.on).toBe(true);
    expect(all.result.current.offices).toHaveLength(2);
    expect(all.result.current.officeId).toBe('o1');

    const picked = renderHook(() => useDailySyncBand('o2'));
    expect(picked.result.current.on).toBe(true);
    expect(picked.result.current.offices).toEqual([{ id: 'o2', name: '幕張' }]);
    expect(picked.result.current.officeId).toBe('o2');

    const other = renderHook(() => useDailySyncBand('o9'));
    expect(other.result.current.on).toBe(false);
  });

  it('窓を開くと確かめの一覧を読む', () => {
    state.offices = [{ id: 'o1', name: '稲毛' }];
    state.view = view([]);
    render(<DailySyncDialog kind="plan_send" officeId="o1" onClose={vi.fn()} />);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('今日の同期の一覧');
    expect(within(dialog).getByTestId('daily-sync-panel-plan_send')).toBeInTheDocument();
    expect(state.startMutate.mock.calls[0]?.[0]).toMatchObject({
      kind: 'plan_send',
      officeId: 'o1',
      range: 'day',
    });
  });

  it('kind が null の間は何も出さない', () => {
    render(<DailySyncDialog kind={null} officeId="o1" onClose={vi.fn()} />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
