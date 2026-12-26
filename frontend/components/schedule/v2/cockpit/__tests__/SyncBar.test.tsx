/**
 * SyncBar — カイポケ同期ストリップ (方向性A・docs/mockups/sync-strip-mock.html)。
 *
 * ① ストリップは常時 1 行: 状態バッジ + 件数チップ + 3 ボタン
 * ② パネルは押した時だけ直下に開く (同時に 1 つ)
 * ③ 行を選ぶと「何から何へ」表 + 盤面ゴースト (onSelectDiff)
 * ④ 全件は 2 段クリック / RPA 未対応の行は送れない / 当日以前は非表示
 * ⑤ 未確認 (phase=idle) のまま ⇩ を開くと同期確認を自動で始める
 *
 * 過去日判定は実時計基準のため、送れる分は常に「来週」を使う。
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const unsentMutateAsync = vi.fn();
const serviceOverrideMutateAsync = vi.fn();
const updateStaffMutateAsync = vi.fn();
const startApplyMutateAsync = vi.fn();
const sendEventsMutateAsync = vi.fn();
const diffLocalMutateAsync = vi.fn();
const crossItemsRefetch = vi.fn();
/** 月をまたぐ週で、diff-local のシートから読んだ行 (useCorrectionItems の中身)。 */
let crossItems: unknown[] | null = null;
/** 連携の画面で月をまとめて送る 1 回の状態 (null = 動いていない)。 */
let monthSendState: string | null = null;
/** SyncBar が useMonthSend に渡した月 (null = 問い合わせない)。 */
let monthSendArgs: (string | null)[] = [];
/** 月ごとの展開の状態 (useExpandStatus の中身)。無い月は「分からない」。 */
let expandedByMonth: Record<string, boolean> = {};
/** 今日の同期の旗 (useDailySyncBand の戻り値)。 */
const dailyBand = {
  on: false,
  offices: [] as { id: string; name: string }[],
  officeId: '',
  setOfficeId: vi.fn(),
};
/** useDailySyncBand に渡された拠点 (スケジュールで選んでいる拠点)。 */
let dailyBandArg: string | null | undefined;
const reconcileStub = {
  phase: 'idle' as string,
  error: null as string | null,
  fetchedAt: null as Date | null,
  stale: false,
  rpaRunning: false,
  humanCheck: null as { blocked: boolean; since: string | null } | null,
  busyKey: null as string | null,
  diffs: [] as unknown[],
  absorbOnlyCount: 0,
  eventChanges: [] as unknown[],
  visitItems: [] as unknown[],
  visitSheetId: null as string | null,
  inSheetId: null as string | null,
  visitsPlan: null as unknown,
  masterResult: null as unknown,
  runFetch: vi.fn(),
  fetchInboundDiff: vi.fn(),
  runMasterReconcile: vi.fn(),
  applyDiff: vi.fn(),
  applyAllDiffs: vi.fn(),
  overwriteDiff: vi.fn(),
  overwriteAllDiffs: vi.fn(),
};
const RECONCILE_DEFAULTS = { ...reconcileStub };
/** SyncBar が useKaipokeReconcile に渡した onReady (= 同期確認完了コールバック)。 */
let reconcileOnReady: (() => void) | null = null;

vi.mock('@/lib/queries/cockpit', () => ({
  useUnsentSummary: () => ({ mutateAsync: unsentMutateAsync }),
  useVisitServiceOverride: () => ({ mutateAsync: serviceOverrideMutateAsync }),
}));
vi.mock('@/lib/queries/staff', () => ({
  useUpdateStaff: () => ({ mutateAsync: updateStaffMutateAsync }),
}));
vi.mock('@/lib/queries/integrations', () => ({
  useStartApply: () => ({ mutateAsync: startApplyMutateAsync }),
  useSendEventsOutbound: () => ({ mutateAsync: sendEventsMutateAsync }),
  useStartDiffLocal: () => ({ mutateAsync: diffLocalMutateAsync }),
  useExpandStatus: (month: string | null) => ({
    data: month && month in expandedByMonth ? { expanded: expandedByMonth[month] } : undefined,
  }),
  useCorrectionItems: (sheetId: string | undefined) => ({
    data: sheetId && crossItems ? { items: crossItems } : undefined,
    refetch: crossItemsRefetch,
  }),
}));
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: (month: string | null) => {
    monthSendArgs.push(month);
    // 本物は month が null なら問い合わせない (enabled: false) ので、中身も返らない。
    return { data: month && monthSendState ? { active: { state: monthSendState } } : undefined };
  },
  useMonthStatus: () => ({ data: undefined }),
}));
vi.mock('@/components/daily-sync/DailySyncBar', () => ({
  useDailySyncBand: (officeId: string | null) => {
    dailyBandArg = officeId;
    return dailyBand;
  },
  OfficePicker: ({ offices, label }: { offices: unknown[]; label?: string }) =>
    offices.length >= 2 ? (
      <select aria-label={label ?? '拠点'} data-testid="office-picker" />
    ) : null,
  DailySyncDialog: ({ kind, officeId }: { kind: string | null; officeId: string }) =>
    kind ? <div data-testid="daily-sync-dialog" data-kind={kind} data-office={officeId} /> : null,
}));
vi.mock('../useKaipokeReconcile', () => ({
  useKaipokeReconcile: (opts: { onReady?: () => void }) => {
    // 「同期確認が終わった」を後からテストで起こせるよう控えておく。
    reconcileOnReady = opts?.onReady ?? null;
    return reconcileStub;
  },
}));
vi.mock('@/components/integrations/KaipokeHumanCheck', () => ({
  KaipokeHumanCheckNotice: ({ csvHref }: { csvHref: string }) => (
    <div data-testid="kaipoke-human-check" data-href={csvHref} />
  ),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

import { toast } from 'sonner';
import { SyncBar } from '../SyncBar';

const SHEET_ID = '00000000-0000-4000-8000-00000000beef';
const ITEM_FUTURE = '00000000-0000-4000-8000-00000000a001';
const ITEM_PAST = '00000000-0000-4000-8000-00000000a002';
const ITEM_RPA = '00000000-0000-4000-8000-00000000a003';
const ITEM_NA = '00000000-0000-4000-8000-00000000a006';
const ITEM_SVC_ADD = '00000000-0000-4000-8000-00000000a004';
const ITEM_SVC_DELETE = '00000000-0000-4000-8000-00000000a005';
const STAFF_MISSING = '00000000-0000-4000-8000-0000000000c3';
const DIFF_VISIT = '00000000-0000-4000-8000-00000000d001';
const DIFF_EVENT = '00000000-0000-4000-8000-00000000d002';

const today = new Date();
const nextMonday = new Date(today);
nextMonday.setDate(today.getDate() + ((8 - today.getDay()) % 7 || 7));
// 月をまたぐ週 (§16-3) は別の形になるので、ふつうの試験は月の中に収まる週を使う。
if (
  new Date(nextMonday.getFullYear(), nextMonday.getMonth(), nextMonday.getDate() + 6).getMonth() !==
  nextMonday.getMonth()
) {
  nextMonday.setDate(nextMonday.getDate() + 7);
}
const iso = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const WEEK_START = iso(nextMonday);
const FUTURE_DAY = iso(
  new Date(nextMonday.getFullYear(), nextMonday.getMonth(), nextMonday.getDate() + 2),
);

function item(id: string, dateIso: string) {
  const dom = String(Number.parseInt(dateIso.slice(8, 10), 10));
  return {
    id,
    sheet_id: SHEET_ID,
    patient_id: null,
    visit_id: null,
    action: 'edit',
    before: {
      user_name: '田中',
      date: dom,
      start_time: '10:00',
      end_time: '11:00',
      staff1: '職員A',
    },
    after: {
      user_name: '田中',
      date: dom,
      start_time: '10:30',
      end_time: '11:30',
      staff1: '職員A',
    },
    include: true,
    comment: null,
    created_at: '',
    updated_at: '',
    date_iso: dateIso,
  };
}

/**
 * BE の実形状に合わせた空側 (`diff/engine.py` の add/delete 生成)。
 *
 * 差分エンジンは **反対側を空文字で埋める**: delete の `after` は
 * `{date:'', start_time:'', ...}`、add の `before` も同様 (null ではない)。
 * `user_name` / `service_type` / `business_type` / `remarks` だけは
 * `correction_before_after` が両側に同じ値を入れる。
 */
function _empty(overrides: Record<string, string> = {}) {
  return {
    user_name: '田中',
    date: '',
    start_time: '',
    end_time: '',
    staff1: '',
    staff2: '',
    service_type: '',
    business_type: '医療保険',
    remarks: '',
    ...overrides,
  };
}

function _filled(dateIso: string, overrides: Record<string, string> = {}) {
  return _empty({
    date: String(Number.parseInt(dateIso.slice(8, 10), 10)),
    start_time: '10:00',
    end_time: '11:00',
    staff1: '職員A',
    ...overrides,
  });
}

/** RPA が登録できない add (准看/一般のサービス内容)。BE が rpa_unsupported を立てる。 */
function rpaUnsupportedItem(id: string, dateIso: string) {
  const base = item(id, dateIso);
  const after = _filled(dateIso, { service_type: '基本療養費Ⅰ・正看' });
  return {
    ...base,
    action: 'add',
    before: _empty({ service_type: '基本療養費Ⅰ・正看' }),
    after,
    rpa_unsupported: true,
  };
}

/** 担当が付いていない add (職員1 = '-')。BE が unassigned を立てる。 */
function unassignedItem(id: string, dateIso: string) {
  return {
    ...item(id, dateIso),
    action: 'add',
    before: _empty(),
    after: _filled(dateIso, { staff1: '-' }),
    unassigned: true,
  };
}

/**
 * サービス内容だけが違うペア (設計 §3-1): カイポケの編集ではサービス内容を
 * 直せないため、差分は必ず delete (カイポケの行) + add (らく助の行) で出る。
 * 日付・時刻・担当は同じで `service_type` だけが違う。
 *
 * BE は **ペアの両方** に `rpa_unsupported` を立てる (add だけ落として delete を
 * 送るとカイポケの行だけ消えるため — 2026-08-23 レビュー H1)。
 */
function servicePairAdd(overrides: Record<string, string> = {}) {
  const base = item(ITEM_SVC_ADD, FUTURE_DAY);
  const svc = '基本療養費Ⅰ・正看';
  return {
    ...base,
    action: 'add',
    // add は before が空側 (ここを読むと日付も時刻も空文字になる)。
    before: _empty({ service_type: svc }),
    after: _filled(FUTURE_DAY, { service_type: svc, ...overrides }),
    rpa_unsupported: true,
  };
}

function servicePairDelete(overrides: Record<string, string> = {}) {
  const base = item(ITEM_SVC_DELETE, FUTURE_DAY);
  const svc = '精神基本療養費Ⅰ・准看';
  return {
    ...base,
    action: 'delete',
    before: _filled(FUTURE_DAY, { service_type: svc, ...overrides }),
    // delete は after が空側。
    after: _empty({ service_type: svc }),
    rpa_unsupported: true,
  };
}

/** 🔄同期確認で見つかった訪問差分 (⇩取り込む パネルの 1 行)。 */
function visitDiff() {
  return {
    id: DIFF_VISIT,
    kind: 'visit',
    item: { id: DIFF_VISIT },
    marker: {
      kind: 'visit',
      action: 'update',
      externalId: DIFF_VISIT,
      title: '利用者D',
      patient_name: '利用者D',
      start: '10:30',
      end: '11:15',
      beforeStart: '10:00',
      beforeEnd: '10:45',
      before: {
        staff_id: null,
        staff_name: '職員L',
        date: FUTURE_DAY,
        start: '10:00',
        end: '10:45',
        course_label: '都賀A',
      },
      after: {
        staff_id: null,
        staff_name: '佐藤',
        date: FUTURE_DAY,
        start: '10:30',
        end: '11:15',
        course_label: '都賀B',
      },
    },
  };
}

/** 🔄同期確認で見つかったイベント差分 (カイポケにだけある)。 */
function eventDiff() {
  return {
    id: DIFF_EVENT,
    kind: 'event',
    change: { externalId: DIFF_EVENT },
    marker: {
      kind: 'event',
      action: 'add',
      externalId: DIFF_EVENT,
      title: '会議',
      start: '13:00',
      end: '14:00',
      beforeStart: null,
      beforeEnd: null,
      after: {
        staff_id: null,
        staff_name: '職員B',
        date: FUTURE_DAY,
        start: '13:00',
        end: '14:00',
      },
    },
  };
}

const EMPTY_SUMMARY = {
  week_start: WEEK_START,
  snapshot: {
    fetched_at: '2026-08-21T09:12:00+09:00',
    month: WEEK_START.slice(0, 7),
    row_count: 10,
  },
  sheet_id: SHEET_ID,
  items: [],
  events: [],
  sendable_count: 0,
  past_count: 0,
};

function renderBar() {
  const onSelectDiff = vi.fn();
  const view = render(<SyncBar weekStartIso={WEEK_START} canEdit onSelectDiff={onSelectDiff} />);
  return {
    onSelectDiff,
    /** stub の中身を書き換えたあと画面を作り直す (hook は再描画で読み直される)。 */
    refresh: () =>
      view.rerender(<SyncBar weekStartIso={WEEK_START} canEdit onSelectDiff={onSelectDiff} />),
  };
}

/** `reloadKey` を変えて「盤面を触った直後の数え直し」を再現する。 */
function renderBarWithReload() {
  const onSelectDiff = vi.fn();
  const view = render(
    <SyncBar weekStartIso={WEEK_START} canEdit reloadKey={0} onSelectDiff={onSelectDiff} />,
  );
  return (next: number) =>
    view.rerender(
      <SyncBar weekStartIso={WEEK_START} canEdit reloadKey={next} onSelectDiff={onSelectDiff} />,
    );
}

/** ⇧ 送る パネルを開く (未送信の読み込み完了を待ってから)。 */
async function openOutPanel() {
  await waitFor(() => expect(screen.getByTestId('sync-open-out')).toBeEnabled());
  fireEvent.click(screen.getByTestId('sync-open-out'));
  return screen.getByTestId('sync-panel-out');
}

/** ⇩ 取り込む パネルを開く。 */
async function openInPanel() {
  await waitFor(() => expect(screen.getByTestId('sync-open-in')).toBeEnabled());
  fireEvent.click(screen.getByTestId('sync-open-in'));
  return screen.getByTestId('sync-panel-in');
}

/** ［詳しく］の欄を開く (名簿・職種とサービス内容の違い)。 */
async function openMorePanel() {
  // まだ送っていない予定の数え (未送信) が終わってから開く。
  await waitFor(() => expect(screen.getByTestId('sync-open-out')).toBeEnabled());
  fireEvent.click(screen.getByTestId('sync-open-more'));
  return screen.getByTestId('sync-panel-more');
}

/** ［確かめる］の欄を開く。 */
async function openCheckPanel() {
  await waitFor(() => expect(screen.getByTestId('sync-open-check')).toBeEnabled());
  fireEvent.click(screen.getByTestId('sync-open-check'));
  return screen.getByTestId('sync-panel-check');
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(reconcileStub, RECONCILE_DEFAULTS);
  reconcileStub.diffs = [];
  startApplyMutateAsync.mockResolvedValue({ jobId: 'j1' });
  crossItems = null;
  monthSendState = null;
  monthSendArgs = [];
  expandedByMonth = {};
  Object.assign(dailyBand, { on: false, offices: [], officeId: '' });
  dailyBandArg = undefined;
});

describe('SyncBar — ストリップ (常時1行)', () => {
  it('差分ゼロなら ✓ カイポケと同じ・件数はすべて 0', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalledWith({ week_start: WEEK_START }));
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent('✓ カイポケと同じ'),
    );
    expect(screen.getByTestId('sync-open-in')).toHaveTextContent('⇩ カイポケから取り込む 0');
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 0');
    // 職種とサービス内容の違いが無ければ［詳しく］に数を出さない。
    expect(screen.queryByTestId('sync-more-count')).toBeNull();
  });

  it('違いがあれば ⚠ 違いがあります + ボタンの件数が揃う', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY), item(ITEM_PAST, '2020-01-06')],
      sendable_count: 1,
      past_count: 1,
    });
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    renderBar();
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent('⚠ 違いがあります'),
    );
    // ⇩ = 取り込む違い / ⇧ = 送れる未送信 (今日と過去の日は数えない)
    expect(screen.queryByTestId('sync-counts')).toBeNull();
    expect(screen.getByTestId('sync-open-in')).toHaveTextContent('⇩ カイポケから取り込む 2');
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 1');
  });

  it('カイポケの控えが無ければ ? まだ読んでいません', async () => {
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, snapshot: null, sheet_id: null });
    renderBar();
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent('? まだ読んでいません'),
    );
  });

  it('らく助が作業中はバッジが変わり 3 ボタンとも押せない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.busyKey = '__in_diff__';
    renderBar();
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalled());
    expect(screen.getByTestId('sync-status')).toHaveTextContent('らく助が読んでいます');
    for (const id of ['sync-open-in', 'sync-open-out', 'sync-open-check']) {
      expect(screen.getByTestId(id)).toBeDisabled();
    }
  });

  it('RPA 実行中も 3 ボタンとも押せない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.rpaRunning = true;
    renderBar();
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalled());
    for (const id of ['sync-open-in', 'sync-open-out', 'sync-open-check']) {
      expect(screen.getByTestId(id)).toBeDisabled();
    }
  });

  it('パネルは同時に 1 つだけ開く (もう一度押すと閉じる)', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    renderBar();

    await openInPanel();
    expect(screen.queryByTestId('sync-panel-out')).toBeNull();
    expect(screen.queryByTestId('sync-panel-check')).toBeNull();

    fireEvent.click(screen.getByTestId('sync-open-out'));
    expect(screen.queryByTestId('sync-panel-in')).toBeNull();
    expect(screen.getByTestId('sync-panel-out')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('sync-open-out'));
    expect(screen.queryByTestId('sync-panel-out')).toBeNull();
  });
});

describe('SyncBar — ⇩ カイポケから取り込む', () => {
  it('差分をカード行で並べ、行を選ぶと詳細表 + 盤面ゴーストが出る', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    const { onSelectDiff } = renderBar();
    await openInPanel();

    const rows = screen.getAllByTestId('sync-in-row');
    expect(rows).toHaveLength(2);
    // 「誰が・何が・どう変わる」の 1 文
    expect(rows[0]).toHaveTextContent('利用者D 様 10:30');
    expect(rows[0]).toHaveTextContent('担当 職員L → 佐藤');
    expect(rows[0]).toHaveTextContent('カイポケ側で変わっている');
    expect(rows[1]).toHaveTextContent('カイポケにだけある');

    // 選ぶまで詳細は出さない
    expect(screen.queryByTestId('diff-detail-card')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /利用者D/ }));
    expect(await screen.findByTestId('diff-detail-card')).toBeInTheDocument();
    await waitFor(() =>
      expect(onSelectDiff).toHaveBeenCalledWith(expect.objectContaining({ kind: 'visit' })),
    );
  });

  it('訪問だけ「らく助を正にして上書き」が出る / 1件取込は applyDiff を呼ぶ', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    renderBar();
    await openInPanel();

    const rows = screen.getAllByTestId('sync-in-row');
    expect(within(rows[0]!).getByTestId('sync-in-over')).toBeInTheDocument();
    expect(within(rows[1]!).queryByTestId('sync-in-over')).toBeNull();

    fireEvent.click(within(rows[0]!).getByTestId('sync-in-apply'));
    expect(reconcileStub.applyDiff).toHaveBeenCalledWith(
      expect.objectContaining({ id: DIFF_VISIT }),
    );
    fireEvent.click(within(rows[0]!).getByTestId('sync-in-over'));
    expect(reconcileStub.overwriteDiff).toHaveBeenCalledWith(
      expect.objectContaining({ id: DIFF_VISIT }),
    );
  });

  it('「全件取り込む」は 2 段クリック (1回目は確認・2回目で実行)', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    renderBar();
    await openInPanel();

    const all = screen.getByTestId('sync-in-apply-all');
    expect(all).toHaveTextContent('⇩ 2件すべて取り込む');
    fireEvent.click(all);
    expect(all).toHaveTextContent('2件すべて取り込む？もう一度押す');
    expect(reconcileStub.applyAllDiffs).not.toHaveBeenCalled();
    fireEvent.click(all);
    expect(reconcileStub.applyAllDiffs).toHaveBeenCalled();
  });

  it('同期確認がまだ (phase=idle) なら開いた時に自動で始める', async () => {
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, snapshot: null, sheet_id: null });
    const { refresh } = renderBar();
    await openInPanel();
    expect(reconcileStub.runFetch).toHaveBeenCalled();
    // 作業中は取り込むパネルにも らく助の演出 + 進捗チップを出す (PO要望 2026-08-23)
    reconcileStub.phase = 'events';
    refresh();
    expect(screen.getByTestId('sync-working')).toBeInTheDocument();
    expect(screen.getByTestId('sync-progress')).toBeInTheDocument();
  });

  it('同期確認済みで差分ゼロなら「変わっている予定はありません」', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    renderBar();
    await openInPanel();
    expect(reconcileStub.runFetch).not.toHaveBeenCalled();
    expect(screen.getByTestId('sync-in-empty')).toHaveTextContent(
      'カイポケ側で変わっている予定はありません',
    );
  });

  it('引き継ぎ (absorb) だけの週も「差分なし」にせず、件数と ⇩ を出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [];
    reconcileStub.absorbOnlyCount = 2;
    renderBar();
    await openInPanel();

    // ゴースト行は出さないが「無い」ことにもしない。
    expect(screen.queryByTestId('sync-in-empty')).toBeNull();
    expect(screen.queryAllByTestId('sync-in-row')).toHaveLength(0);
    expect(screen.getByTestId('sync-in-absorb-note')).toHaveTextContent(
      '引き継ぎ 2 件（盤面の見た目は変わりません）',
    );

    const all = screen.getByTestId('sync-in-apply-all');
    expect(all).toBeEnabled();
    expect(all).toHaveTextContent('⇩ 2件すべて取り込む');
    expect(screen.getByTestId('sync-open-in')).toHaveTextContent('2');
  });

  it('ゴースト行 + 引き継ぎ が混在する週は両方を合算して数える', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    reconcileStub.absorbOnlyCount = 1;
    renderBar();
    await openInPanel();

    expect(screen.getAllByTestId('sync-in-row')).toHaveLength(2);
    expect(screen.getByTestId('sync-in-absorb-note')).toHaveTextContent('引き継ぎ 1 件');
    expect(screen.getByTestId('sync-in-apply-all')).toHaveTextContent('⇩ 3件すべて取り込む');
  });
});

describe('SyncBar — ⇧ カイポケへ送る', () => {
  it('行の「送る」が既存 apply の部分適用を呼ぶ / 当日以前は非表示', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY), item(ITEM_PAST, '2020-01-06')],
      sendable_count: 1,
      past_count: 1,
    });
    renderBar();
    await openOutPanel();

    const rows = screen.getAllByTestId('sync-out-row');
    expect(rows).toHaveLength(1);
    // 変更行は「今こうなっている」側 (before) を主語にし、変化点を右に添える。
    expect(rows[0]).toHaveTextContent('田中 様 10:00');
    expect(rows[0]).toHaveTextContent('時刻 10:00〜11:00 → 10:30〜11:30');
    expect(screen.getByTestId('sync-out-past-note')).toHaveTextContent(
      '今日と過去の日は送れません（1件・出していません）',
    );

    fireEvent.click(within(rows[0]!).getByTestId('sync-out-send'));
    await waitFor(() =>
      expect(startApplyMutateAsync).toHaveBeenCalledWith({
        sheetId: SHEET_ID,
        dryRun: false,
        itemIds: [ITEM_FUTURE],
      }),
    );
  });

  it('行を選ぶと詳細表 + 盤面ゴーストが出る', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
    });
    const { onSelectDiff } = renderBar();
    await openOutPanel();
    expect(screen.queryByTestId('diff-detail-card')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /田中/ }));
    expect(await screen.findByTestId('diff-detail-card')).toBeInTheDocument();
    await waitFor(() =>
      expect(onSelectDiff).toHaveBeenCalledWith(expect.objectContaining({ kind: 'visit' })),
    );
  });

  it('RPA 未対応 (准看/一般) の行は薄く出して送れない', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY), rpaUnsupportedItem(ITEM_RPA, FUTURE_DAY)],
      sendable_count: 1,
      rpa_unsupported_count: 1,
    });
    renderBar();
    await openOutPanel();

    // ⇧ の数は送れる分だけ数える
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 1');
    const rows = screen.getAllByTestId('sync-out-row');
    expect(rows).toHaveLength(2);
    const blocked = rows.find((r) => r.textContent?.includes('送れない'))!;
    expect(blocked).toHaveTextContent('准看護師／一般の登録は、らく助からはまだ送れません');
    expect(within(blocked).getByTestId('sync-out-send')).toBeDisabled();
    const ok = rows.find((r) => r !== blocked)!;
    expect(within(ok).getByTestId('sync-out-send')).toBeEnabled();
  });

  it('送れない追加と一緒に待たせる取消には、待っている理由を出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [{ ...unassignedItem(ITEM_NA, FUTURE_DAY), action: 'delete' }],
      sendable_count: 0,
      unassigned_count: 1,
    });
    renderBar();
    await openOutPanel();
    const row = screen.getByTestId('sync-out-row');
    expect(row).toHaveTextContent('この取消も待っています');
    expect(row).not.toHaveTextContent('先に担当を付けてください');
    expect(within(row).getByTestId('sync-out-send')).toBeDisabled();
  });

  it('担当なしの行は薄く出して送れない (2026-09-03 の二重登録事故)', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY), unassignedItem(ITEM_NA, FUTURE_DAY)],
      sendable_count: 1,
      unassigned_count: 1,
    });
    renderBar();
    await openOutPanel();

    // ⇧ の数は送れる分だけ数える
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 1');
    const rows = screen.getAllByTestId('sync-out-row');
    expect(rows).toHaveLength(2);
    const blocked = rows.find((r) => r.textContent?.includes('担当なし'))!;
    expect(blocked).toHaveTextContent('担当が付いていない予定はカイポケへ送れません');
    expect(within(blocked).getByTestId('sync-out-send')).toBeDisabled();
    const ok = rows.find((r) => r !== blocked)!;
    expect(within(ok).getByTestId('sync-out-send')).toBeEnabled();
  });

  it('登録の抜けの行は送れず、送る前の確認を一覧の上に出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [
        item(ITEM_FUTURE, FUTURE_DAY),
        { ...item(ITEM_NA, FUTURE_DAY), blocked_code: 'staff_qualification_missing' },
      ],
      sendable_count: 1,
      incomplete_count: 1,
      send_check: {
        blocked: [
          {
            code: 'staff_qualification_missing',
            subject_type: 'staff',
            subject_id: 'staff-1',
            name: '職員A',
            count: 1,
            message: '職員Aさん：資格が未登録です（1 件）',
          },
        ],
        notices: [],
      },
    });
    renderBar();
    await openOutPanel();

    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 1');
    const blocked = screen
      .getAllByTestId('sync-out-row')
      .find((r) => r.textContent?.includes('登録の抜け'))!;
    expect(within(blocked).getByTestId('sync-out-send')).toBeDisabled();
    const check = screen.getByTestId('send-check-blocked');
    expect(check).toHaveTextContent('送れない予定が 1 件あります');
    const all = screen.getByTestId('sync-unsent-send-all');
    expect(check.compareDocumentPosition(all)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    fireEvent.click(all);
    fireEvent.click(all);
    await waitFor(() =>
      expect(startApplyMutateAsync).toHaveBeenCalledWith({
        sheetId: SHEET_ID,
        dryRun: false,
        itemIds: [ITEM_FUTURE],
      }),
    );
  });

  it('確かめてほしいこと (notices) だけなら、送信ボタンは止めない', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
      send_check: {
        blocked: [],
        notices: [
          {
            code: 'staff_not_seen_in_kaipoke',
            subject_type: 'staff',
            subject_id: 'staff-1',
            name: '職員A',
            count: 1,
            message: '職員Aさん（1 件）',
          },
        ],
      },
    });
    renderBar();
    await openOutPanel();
    expect(screen.getByTestId('send-check-not-seen')).toBeInTheDocument();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeEnabled();
    expect(screen.getByTestId('sync-out-send')).toBeEnabled();
  });

  it('「全件送る」は担当なしを外して送る (混在時)', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY), unassignedItem(ITEM_NA, FUTURE_DAY)],
      sendable_count: 1,
      unassigned_count: 1,
    });
    renderBar();
    await openOutPanel();

    const all = screen.getByTestId('sync-unsent-send-all');
    expect(all).toHaveTextContent('⇧ 1件すべて送る');
    fireEvent.click(all);
    fireEvent.click(all);
    await waitFor(() =>
      expect(startApplyMutateAsync).toHaveBeenCalledWith({
        sheetId: SHEET_ID,
        dryRun: false,
        itemIds: [ITEM_FUTURE],
      }),
    );
  });

  it('担当なししか無ければ「全件送る」も押せない', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [unassignedItem(ITEM_NA, FUTURE_DAY)],
      sendable_count: 0,
      unassigned_count: 1,
    });
    renderBar();
    await openOutPanel();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeDisabled();
  });

  it('RPA 未対応しか無ければ「全件送る」も押せない', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [rpaUnsupportedItem(ITEM_RPA, FUTURE_DAY)],
      sendable_count: 0,
      rpa_unsupported_count: 1,
    });
    renderBar();
    await openOutPanel();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeDisabled();
  });

  it('「全件送る」は 2 段クリック (1回目は確認・2回目で実行)', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
    });
    renderBar();
    await openOutPanel();

    const all = screen.getByTestId('sync-unsent-send-all');
    expect(all).toHaveTextContent('⇧ 1件すべて送る');
    fireEvent.click(all);
    expect(all).toHaveTextContent('1件すべて送る？もう一度押す');
    expect(startApplyMutateAsync).not.toHaveBeenCalled();

    fireEvent.click(all);
    await waitFor(() =>
      expect(startApplyMutateAsync).toHaveBeenCalledWith({
        sheetId: SHEET_ID,
        dryRun: false,
        itemIds: [ITEM_FUTURE],
      }),
    );
  });

  it('控えが無いときは「［確かめる］でカイポケを読んで」と案内する', async () => {
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, snapshot: null, sheet_id: null });
    renderBar();
    await openOutPanel();
    expect(screen.getByTestId('sync-out-empty')).toHaveTextContent(
      '［確かめる］でカイポケを読んで',
    );
  });

  // ── 送信済みの印は訪問キー基準 / 再計算では消えない (M1) ──

  it('送信後に数え直しても、送った行は復活しない（item.id が変わっても）', async () => {
    const row = item(ITEM_FUTURE, FUTURE_DAY);
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, items: [row], sendable_count: 1 });
    const reload = renderBarWithReload();
    await openOutPanel();
    fireEvent.click(screen.getByTestId('sync-out-send'));
    await waitFor(() => expect(startApplyMutateAsync).toHaveBeenCalled());

    // RPA は非同期なので、直後の再計算でも同じ訪問が返る。●未送信は毎回シートを
    // 作り直すので item.id は変わる — キーで覚えていないと復活してしまう。
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [{ ...row, id: '00000000-0000-4000-8000-0000000000ff' }],
      sendable_count: 1,
    });
    reload(1);
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryAllByTestId('sync-out-row')).toHaveLength(0));
  });

  it('🔄同期確認が終わったときだけ送信済みの印を捨てる', async () => {
    const row = item(ITEM_FUTURE, FUTURE_DAY);
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, items: [row], sendable_count: 1 });
    renderBar();
    await openOutPanel();
    fireEvent.click(screen.getByTestId('sync-out-send'));
    await waitFor(() => expect(screen.queryAllByTestId('sync-out-row')).toHaveLength(0));

    // 同期確認完了 = カイポケの現況を見直した後。まだ残る行は本当に未送信。
    await act(async () => {
      await reconcileOnReady?.();
    });
    await waitFor(() => expect(screen.getAllByTestId('sync-out-row')).toHaveLength(1));
  });
});

describe('SyncBar — ⇧ の内訳と読んだ時刻 (renkei-month-status-fix)', () => {
  const event = (n: number) => ({
    id: `00000000-0000-4000-8000-0000000000d${n}`,
    staff_id: '00000000-0000-4000-8000-0000000000e2',
    staff_name: '職員B',
    date: FUTURE_DAY,
    start_time: `0${n}:00`,
    end_time: `0${n}:30`,
    title: '朝会',
    kind: 'add',
  });

  it('職員の予定があれば、⇧ の数に予定と職員の予定の内訳を添える', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      events: [event(1), event(2)],
      sendable_count: 3,
    });
    renderBar();
    await waitFor(() =>
      expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 3'),
    );
    expect(screen.getByTestId('sync-open-out-breakdown')).toHaveTextContent(
      '（予定 1 件・職員の予定 2 件）',
    );
    const panel = await openCheckPanel();
    expect(within(panel).getByTestId('sync-summary')).toHaveTextContent(
      '件（予定 1 件・職員の予定 2 件） → ⇧ 送る',
    );
  });

  it('職員の予定が無ければ内訳を出さない', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
    });
    renderBar();
    await waitFor(() =>
      expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 1'),
    );
    expect(screen.queryByTestId('sync-open-out-breakdown')).toBeNull();
  });

  it('⇧ の欄に、数えるのに使ったこの週のカイポケを読んだ時刻を出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    const panel = await openOutPanel();
    const at = new Date(EMPTY_SUMMARY.snapshot.fetched_at);
    expect(within(panel).getByTestId('sync-out-snapshot-at')).toHaveTextContent(
      // 時は 2 桁 (連携の画面の「今月のようす」と同じ「12/1 09:12」)。
      `${at.getMonth() + 1}/${at.getDate()} ${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')} に読んだこの週のカイポケと比べています`,
    );
  });
});

describe('SyncBar — 連携の画面で月をまとめて送っている間 (§15-5)', () => {
  const EVENT_ID = '00000000-0000-4000-8000-0000000000e1';
  const EVENT_REST = '00000000-0000-4000-8000-0000000000e3';
  const summaryWithEvent = {
    ...EMPTY_SUMMARY,
    items: [item(ITEM_FUTURE, FUTURE_DAY)],
    events: [
      {
        id: EVENT_ID,
        staff_id: '00000000-0000-4000-8000-0000000000e2',
        staff_name: '職員B',
        date: FUTURE_DAY,
        start_time: '13:00',
        end_time: '14:00',
        title: '会議',
        kind: 'add',
      },
    ],
    sendable_count: 1,
  };

  it('欄を開くまでは月をまとめて送るようすを問い合わせない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await waitFor(() => expect(screen.getByTestId('sync-open-out')).toBeEnabled());
    expect(monthSendArgs.length).toBeGreaterThan(0);
    expect(monthSendArgs.every((m) => m === null)).toBe(true);

    // ［確かめる］・［詳しく］の欄でも問い合わせない。
    await openCheckPanel();
    expect(monthSendArgs.at(-1)).toBeNull();
    fireEvent.click(screen.getByTestId('sync-open-check'));
    await openMorePanel();
    expect(monthSendArgs.at(-1)).toBeNull();
  });

  it('送る欄・取り込む欄を開いている間だけ、この週の月で問い合わせる', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await openOutPanel();
    expect(monthSendArgs.at(-1)).toBe(WEEK_START.slice(0, 7));
    fireEvent.click(screen.getByTestId('sync-open-out'));
    expect(monthSendArgs.at(-1)).toBeNull();
    await openInPanel();
    expect(monthSendArgs.at(-1)).toBe(WEEK_START.slice(0, 7));
  });

  it('送っている間は、行の［送る］・［すべて送る］(イベントも) を止めて 1 行で伝える', async () => {
    monthSendState = 'running';
    unsentMutateAsync.mockResolvedValue(summaryWithEvent);
    renderBar();
    await openOutPanel();
    expect(screen.getByTestId('sync-out-month-sending')).toHaveTextContent(
      'いま連携の画面で、月の予定をまとめてカイポケへ送っています。終わってから送ってください。',
    );
    const sends = screen.getAllByTestId('sync-out-send');
    expect(sends).toHaveLength(2);
    for (const b of sends) expect(b).toBeDisabled();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeDisabled();
    fireEvent.click(screen.getByTestId('sync-unsent-send-all'));
    expect(startApplyMutateAsync).not.toHaveBeenCalled();
    expect(sendEventsMutateAsync).not.toHaveBeenCalled();
  });

  it('イベントの送信が途中で止まったら、送信を始めたとは言わず理由を出す', async () => {
    sendEventsMutateAsync.mockResolvedValueOnce({
      status: 'completed',
      error: 'カイポケの確認画面が出ました',
      results: [
        { external_ref: EVENT_ID, outcome: 'added' },
        { external_ref: EVENT_REST, outcome: 'failed' },
      ],
    });
    unsentMutateAsync.mockResolvedValue({
      ...summaryWithEvent,
      items: [],
      events: [
        ...summaryWithEvent.events,
        { ...summaryWithEvent.events[0], id: EVENT_REST, title: '研修' },
      ],
      sendable_count: 0,
    });
    renderBar();
    await openOutPanel();
    vi.mocked(toast.success).mockClear();
    expect(screen.getAllByTestId('sync-out-send')).toHaveLength(2);
    fireEvent.click(screen.getAllByTestId('sync-out-send')[0]!);
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining('途中で止まりました'), {
        description: 'カイポケの確認画面が出ました',
      }),
    );
    expect(toast.success).not.toHaveBeenCalled();
    // 済んだ行だけが一覧から外れる。
    expect(screen.getAllByTestId('sync-out-send')).toHaveLength(1);
  });

  it('予約中 (まだ送っていない) は、行の［送る］・［すべて送る］を押せる', async () => {
    monthSendState = 'scheduled';
    unsentMutateAsync.mockResolvedValue(summaryWithEvent);
    renderBar();
    await openOutPanel();
    expect(screen.queryByTestId('sync-out-month-sending')).toBeNull();
    for (const b of screen.getAllByTestId('sync-out-send')) expect(b).toBeEnabled();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeEnabled();
  });

  it('送っている間は［⇧ らく助の予定を送る］を止め、取り込む・読み直すは押せる', async () => {
    monthSendState = 'running';
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    renderBar();
    await openInPanel();
    expect(screen.getByTestId('sync-in-month-sending')).toHaveTextContent(
      'いま連携の画面で、月の予定をまとめてカイポケへ送っています。終わってから送ってください。',
    );
    const rows = screen.getAllByTestId('sync-in-row');
    expect(within(rows[0]!).getByTestId('sync-in-over')).toBeDisabled();
    for (const b of screen.getAllByTestId('sync-in-apply')) expect(b).toBeEnabled();
    expect(screen.getByTestId('sync-in-apply-all')).toBeEnabled();
  });
});

describe('SyncBar — 確かめる・詳しく', () => {
  it('結果がある状態では［確かめる］は読み直さず開閉だけ (たたんでも結果は残る)。読み直しは［もう一度読む］', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    renderBar();
    await openCheckPanel();
    expect(reconcileStub.runFetch).not.toHaveBeenCalled();
    // たたむ → 再び開いても再実行しない
    fireEvent.click(screen.getByTestId('sync-panel-close'));
    expect(screen.queryByTestId('sync-panel-check')).not.toBeInTheDocument();
    await openCheckPanel();
    expect(reconcileStub.runFetch).not.toHaveBeenCalled();
    // 再確認ボタンで実行
    fireEvent.click(screen.getByTestId('sync-check-rerun'));
    expect(reconcileStub.runFetch).toHaveBeenCalledTimes(1);
  });

  it('押すと実行し、作業中はらく助の演出と進捗チップを出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    const { refresh } = renderBar();
    await openCheckPanel();
    expect(reconcileStub.runFetch).toHaveBeenCalled();

    reconcileStub.phase = 'visits';
    refresh();
    expect(screen.getByTestId('sync-working')).toBeInTheDocument();
    const steps = screen.getByTestId('sync-progress');
    expect(steps).toHaveTextContent('ログイン');
    expect(steps).toHaveTextContent('違いを数える');
    // 作業中はサマリを出さない
    expect(screen.queryByTestId('sync-summary')).toBeNull();
  });

  it('完了後はサマリ 3 カードを出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [item(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
    });
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff(), eventDiff()];
    renderBar();
    await openCheckPanel();
    const summary = screen.getByTestId('sync-summary');
    expect(summary).toHaveTextContent('カイポケで変わっている');
    expect(summary).toHaveTextContent('らく助で変えた（まだ送っていない）');
    expect(summary).toHaveTextContent('職種とサービス内容の違い');
  });

  it('打刻のない日があれば［打刻のない日も確かめる］の案内を出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.visitsPlan = { replaceDays: ['2026-08-19'], replace: { inserted: 4 } };
    renderBar();
    await openCheckPanel();
    expect(screen.getByTestId('sync-replace-days')).toHaveTextContent('打刻のない日');
    expect(screen.getByTestId('sync-in-diff-button')).toHaveTextContent('打刻のない日も確かめる');
    fireEvent.click(screen.getByTestId('sync-in-diff-button'));
    expect(reconcileStub.fetchInboundDiff).toHaveBeenCalled();
  });

  // ── 要確認: サービス内容のズレ (kaipoke-service-content-design.md §2 / §3-1) ──

  it('サービス内容だけが違う delete+add を 1 行に束ね、合わせるボタンで上書きする', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [servicePairAdd(), servicePairDelete()],
      sendable_count: 2,
    });
    serviceOverrideMutateAsync.mockResolvedValue({
      id: 'v1',
      kaipoke_service_override: '精神基本療養費Ⅰ・准看',
    });
    reconcileStub.phase = 'ready';
    renderBar();
    await openMorePanel();

    const row = screen.getByTestId('sync-service-mismatch-row');
    expect(row).toHaveTextContent('田中');
    expect(row).toHaveTextContent('らく助: 基本療養費Ⅰ・正看');
    expect(row).toHaveTextContent('カイポケ: 精神基本療養費Ⅰ・准看');

    fireEvent.click(screen.getByTestId('sync-service-mismatch-apply'));
    // visit の特定は BE 側 = delete 側 item の id を渡す。
    await waitFor(() =>
      expect(serviceOverrideMutateAsync).toHaveBeenCalledWith({
        item_id: ITEM_SVC_DELETE,
        service_content: '精神基本療養費Ⅰ・准看',
      }),
    );
    // 適用後は未送信を数え直す (初回ロード + 再計算 = 2 回)。
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalledTimes(2));
  });

  it('担当も違うなら束ねない（本当の予定変更まで「サービス内容のズレ」にしない）', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [servicePairAdd(), servicePairDelete({ staff1: '別人' })],
      sendable_count: 2,
    });
    reconcileStub.phase = 'ready';
    renderBar();
    await openMorePanel();
    expect(screen.queryByTestId('sync-service-mismatch-row')).toBeNull();
  });

  it('ペアの両方が BE のフラグどおり送信対象から外れる（片肺送信の防止）', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [servicePairAdd(), servicePairDelete()],
      // BE はペアの両方を rpa_unsupported に数える。
      sendable_count: 0,
      rpa_unsupported_count: 2,
    });
    renderBar();
    await openOutPanel();
    // 2 行とも「自動送信不可」= FE がサービス内容を自前で判定していない証拠。
    const sends = screen.getAllByTestId('sync-out-send');
    expect(sends).toHaveLength(2);
    for (const b of sends) expect(b).toBeDisabled();
    expect(screen.getByTestId('sync-unsent-send-all')).toBeDisabled();
  });

  // ── 要確認: 資格のズレ / 未設定 (§1-2) ──

  it('資格のズレは表示のみ・未設定は「カイポケの職種を採用」で埋められる', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    updateStaffMutateAsync.mockResolvedValue({ id: STAFF_MISSING });
    reconcileStub.phase = 'ready';
    reconcileStub.masterResult = {
      month: '2026-08',
      patients: { matched: 0, notationDiff: [], kaipokeOnly: [], rakusukeOnly: [] },
      staff: { matched: 0, notationDiff: [], kaipokeOnly: [], rakusukeOnly: [] },
      staffQualifications: [
        {
          staffId: '00000000-0000-4000-8000-0000000000c1',
          name: '一致 太郎',
          kaipokeQualification: '看護師',
          rakusukeQualification: '看護師',
          status: 'match',
        },
        {
          staffId: '00000000-0000-4000-8000-0000000000c2',
          name: 'ズレ 花子',
          kaipokeQualification: '准看護師',
          rakusukeQualification: '看護師',
          status: 'mismatch',
        },
        {
          staffId: STAFF_MISSING,
          name: '未設定 次郎',
          kaipokeQualification: '准看護師',
          rakusukeQualification: null,
          status: 'missing_in_rakusuke',
        },
      ],
    };
    renderBar();
    await openMorePanel();

    // 一致は出さない
    expect(screen.getByTestId('sync-needs-check')).not.toHaveTextContent('一致 太郎');
    // ズレはボタン無し (どちらが正かは人が判断する)
    expect(screen.getByTestId('sync-master-qual-mismatch')).toHaveTextContent(
      'カイポケ「准看護師」⇔ らく助「看護師」',
    );

    // 採用は確認ダイアログを挟む (マスタ更新 = その職員の全訪問に効く)。
    fireEvent.click(screen.getByTestId('sync-master-qual-adopt'));
    expect(updateStaffMutateAsync).not.toHaveBeenCalled();
    const dialog = await screen.findByTestId('sync-master-qual-confirm-dialog');
    expect(dialog).toHaveTextContent(
      '未設定 次郎さんの資格を「准看護師」にします。この職員の全訪問のサービス内容が変わります。',
    );

    fireEvent.click(screen.getByTestId('sync-master-qual-confirm'));
    await waitFor(() =>
      expect(updateStaffMutateAsync).toHaveBeenCalledWith({
        id: STAFF_MISSING,
        payload: { qualification: '准看護師' },
      }),
    );
    // 採用済みは行が消える (👥突合は ~1 分かかるので取り直さない)
    await waitFor(() => expect(screen.queryByTestId('sync-master-qual-missing')).toBeNull());
  });

  it('同名で判別できない資格は採用ボタンを出さず、注意だけ出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.masterResult = {
      month: '2026-08',
      patients: { matched: 0, notationDiff: [], kaipokeOnly: [], rakusukeOnly: [] },
      staff: { matched: 0, notationDiff: [], kaipokeOnly: [], rakusukeOnly: [] },
      staffQualifications: [
        {
          staffId: null,
          name: '職員A　千恵',
          kaipokeQualification: '准看護師',
          rakusukeQualification: null,
          status: 'ambiguous',
        },
      ],
    };
    renderBar();
    await openMorePanel();
    expect(screen.getByTestId('sync-master-qual-ambiguous')).toHaveTextContent(
      '同じ名前の在職スタッフが複数います',
    );
    expect(screen.queryByTestId('sync-master-qual-adopt')).toBeNull();
  });

  // ── 名簿を確かめる (［詳しく］の中) ──

  it('［詳しく］の名簿を確かめるに見比べの結果を出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.masterResult = {
      month: '2026-08',
      patients: {
        matched: 12,
        notationDiff: [{ kaipoke: '高橋', rakusuke: '髙橋' }],
        kaipokeOnly: ['新井'],
        rakusukeOnly: [],
      },
      staff: { matched: 5, notationDiff: [], kaipokeOnly: [], rakusukeOnly: ['職員L'] },
    };
    renderBar();
    await openMorePanel();

    const res = screen.getByTestId('sync-master-result');
    expect(res).toHaveTextContent('患者: 一致 12');
    expect(res).toHaveTextContent('カイポケ「高橋」⇔らく助「髙橋」');
    // 言葉は「合わせる／そろえる」(「マスタ修正推奨」は使わない・renkei-page-redesign §4-2)
    expect(res).toHaveTextContent('らく助の登録の名前をカイポケにそろえると安心です');
    expect(res.textContent).not.toMatch(/修正|突合/);
    expect(res).toHaveTextContent('らく助のみ（当月のカイポケスケジュールに未出現）: 職員L');
    fireEvent.click(screen.getByTestId('sync-master-button'));
    expect(reconcileStub.runMasterReconcile).toHaveBeenCalled();
  });

  it('らく助未登録のスタッフはカイポケの職種を氏名に添えて出す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    reconcileStub.masterResult = {
      month: '2026-08',
      patients: { matched: 0, notationDiff: [], kaipokeOnly: ['新井'], rakusukeOnly: [] },
      staff: { matched: 0, notationDiff: [], kaipokeOnly: ['新人　太郎'], rakusukeOnly: [] },
      staffQualifications: [
        {
          staffId: null,
          name: '新人　太郎',
          kaipokeQualification: '准看護師',
          rakusukeQualification: null,
          status: 'unknown_staff',
        },
      ],
    };
    renderBar();
    await openMorePanel();

    const res = screen.getByTestId('sync-master-result');
    // スタッフ側だけ職種を添える (患者側はそのまま)。
    // toHaveTextContent は全角スペースを半角へ潰すので、氏名は正規表現で見る。
    expect(res).toHaveTextContent(/新人\s*太郎（准看護師）/);
    expect(res).toHaveTextContent('カイポケのみ（らく助未登録）: 新井');
    // 要確認には二重に出さない。
    expect(screen.queryByTestId('sync-master-qual-missing')).toBeNull();
  });
});

// ─── 非稼働患者 (患者ステータス連動 Phase 3・design 2026-09-09 §3-5) ─────────

describe('SyncBar — 非稼働患者', () => {
  /**
   * 非稼働患者の行 (BE が inactive_patient を立てる)。**同じフラグが向きの違う
   * 2 種類の行に立つ**: delete = カイポケに残っている行 (削除候補) /
   * add = らく助で取り消した行をカイポケが持っている (取り込むと復活する)。
   */
  function inactiveItem(id: string, dateIso: string, action: 'add' | 'delete' = 'delete') {
    return {
      ...item(id, dateIso),
      action,
      before: action === 'delete' ? _filled(dateIso) : _empty(),
      after: action === 'delete' ? _empty() : _filled(dateIso),
      inactive_patient: true,
      patient_status: 'admitted',
    };
  }

  it('●未送信の非稼働患者 (delete) は種別タグを保ったまま「削除候補」を足す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [inactiveItem(ITEM_FUTURE, FUTURE_DAY)],
      sendable_count: 1,
    });
    renderBar();
    await openOutPanel();

    const row = screen.getByTestId('sync-out-row');
    // 種別 (取消) は置き換えない = どちら向きの差分かが読み取れる。
    expect(row).toHaveTextContent('取消');
    expect(screen.getByTestId('sync-out-inactive-tag')).toHaveTextContent('非稼働患者（削除候補）');
    expect(row).toHaveTextContent('非稼働患者の行（削除候補）');
  });

  it('未送信サマリの inactive_groups は送信できる件数で束ねて出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      inactive_groups: [
        {
          patient_id: 'p1',
          patient_name: '利用者B',
          status: 'admitted',
          status_label: '入院中',
          count: 4,
          sendable_count: 4,
        },
      ],
      inactive_residue: 0,
    });
    renderBar();
    await openOutPanel();

    const line = screen.getByTestId('sync-out-inactive-group');
    expect(line).toHaveTextContent('利用者B 様 入院中の取消 4 件');
    expect(line).not.toHaveTextContent('送れません');
    expect(screen.queryByTestId('sync-out-inactive-residue')).toBeNull();
  });

  it('過去の日を含むときは「（うち過去の日 M 件は送れません）」を添える', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      inactive_groups: [
        {
          patient_id: 'p1',
          patient_name: '利用者B',
          status: 'admitted',
          status_label: '入院中',
          count: 4,
          sendable_count: 1,
        },
      ],
      inactive_residue: 0,
    });
    renderBar();
    await openOutPanel();

    const line = screen.getByTestId('sync-out-inactive-group');
    expect(line).toHaveTextContent('利用者B 様 入院中の取消 1 件');
    expect(line).toHaveTextContent('（うち過去の日 3 件は送れません）');
  });

  it('inactive_residue > 0 なら「非稼働患者の予定が N 件残っています（要確認）」を出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      inactive_groups: [],
      inactive_residue: 3,
    });
    renderBar();
    await openOutPanel();

    const warn = screen.getByTestId('sync-out-inactive-residue');
    expect(warn).toHaveTextContent('非稼働患者の予定が 3 件残っています（要確認）');
    expect(warn).toHaveAttribute('role', 'alert');
  });

  it('カイポケから消す控えは件数だけ別の行で出し、帯の行 (送る) には混ぜない', async () => {
    unsentMutateAsync.mockResolvedValue({ ...EMPTY_SUMMARY, pending_delete_count: 2 });
    renderBar();
    await openOutPanel();

    // 見出しは「明日から先だけ」でも、消す件数は過ぎた日の分を含むと書く
    expect(screen.getByTestId('sync-out-pending-deletes')).toHaveTextContent(
      'カイポケから消す 2 件（過ぎた日の分も含みます。［カイポケへ送る］の窓で送ります）',
    );
    expect(screen.queryByTestId('sync-out-row')).toBeNull();
    // 消す控えが残っているので「カイポケと同じです」とは言わない
    const empty = screen.getByTestId('sync-out-empty');
    expect(empty).toHaveTextContent('送る予定の変更はありません。');
    expect(empty).not.toHaveTextContent('カイポケと同じ');
  });

  it('pending_delete_count が 0・無い旧 BE 応答では消す行を出さない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await openOutPanel();

    expect(screen.queryByTestId('sync-out-pending-deletes')).toBeNull();
    expect(screen.getByTestId('sync-out-empty')).toHaveTextContent(
      '送るものはありません（カイポケと同じです）。',
    );
  });

  it('inactive_groups / inactive_residue が無い旧 BE 応答でも何も出さない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await openOutPanel();

    expect(screen.queryByTestId('sync-out-inactive')).toBeNull();
  });

  it('⇩ 取込差分 (delete) は「非稼働患者（削除候補）」を種別タグの隣に足す', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    const diff = visitDiff();
    reconcileStub.diffs = [
      {
        ...diff,
        marker: {
          ...diff.marker,
          action: 'delete',
          inactive_patient: true,
          patient_status: 'admitted',
        },
      },
    ];
    reconcileStub.phase = 'ready';
    renderBar();
    await openInPanel();

    const row = screen.getByTestId('sync-in-row');
    expect(row).toHaveTextContent('取消');
    expect(screen.getByTestId('sync-in-inactive-tag')).toHaveTextContent('非稼働患者（削除候補）');
    expect(row).toHaveTextContent('非稼働患者の行（削除候補）');

    // 行を選ぶと詳細カードにステータスのバッジが出る。
    fireEvent.click(within(row).getByText(/利用者D/));
    expect(screen.getByTestId('diff-detail-inactive')).toHaveTextContent('入院中');
  });

  it('⇩ 取込差分 (add) は「非稼働患者（取り込まない）」= 復活させない案内にする', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    const diff = visitDiff();
    reconcileStub.diffs = [
      {
        ...diff,
        marker: {
          ...diff.marker,
          action: 'add',
          inactive_patient: true,
          patient_status: 'admitted',
        },
      },
    ];
    reconcileStub.phase = 'ready';
    renderBar();
    await openInPanel();

    const row = screen.getByTestId('sync-in-row');
    // 種別は「新規」のまま (取込方向が読める)。
    expect(row).toHaveTextContent('新規');
    expect(screen.getByTestId('sync-in-inactive-tag')).toHaveTextContent(
      '非稼働患者（取り込まない）',
    );
    expect(row).toHaveTextContent('非稼働患者の行（取り込むと予定が復活します）');
  });
});

describe('SyncBar — 1 行の帯 (連携の段階 3 §16)', () => {
  it('旗 OFF: 帯は 1 つ・同じ名前のボタンは 1 つずつ・今日の同期の入口は出さない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    render(
      <SyncBar weekStartIso={WEEK_START} canEdit officeId="office-1" onSelectDiff={vi.fn()} />,
    );
    // スケジュールで選んでいる拠点で旗を決める。
    expect(dailyBandArg).toBe('office-1');
    expect(screen.getAllByTestId('sync-bar')).toHaveLength(1);
    expect(screen.getByTestId('sync-bar')).toHaveAttribute('data-daily-sync', 'off');
    expect(screen.getByTestId('sync-strip')).toHaveTextContent('カイポケ');
    expect(screen.getAllByRole('button', { name: /⇩ カイポケから取り込む/ })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: /⇧ カイポケへ送る/ })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: /^確かめる$/ })).toHaveLength(1);
    expect(screen.queryByTestId('office-picker')).toBeNull();

    await openInPanel();
    expect(screen.queryByTestId('sync-daily-entry-in')).toBeNull();
    // 入れ替えて取り込むは帯に置かず、連携の［困ったとき］へ案内する。
    expect(screen.getByTestId('sync-in-trouble-link')).toHaveAttribute(
      'href',
      '/integrations/kaipoke?view=new#trouble',
    );
    expect(screen.getByTestId('sync-in-trouble-link')).toHaveTextContent(
      '入れ替えて取り込むは連携の［困ったとき］へ',
    );
    fireEvent.click(screen.getByTestId('sync-open-out'));
    expect(screen.queryByTestId('sync-daily-entry-out')).toBeNull();
    expect(screen.queryByTestId('daily-sync-dialog')).toBeNull();
  });

  it('旗 ON: 帯は 1 つのまま・⇩⇧ の欄の［一覧を開く］で今日の同期の窓を開く', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    Object.assign(dailyBand, {
      on: true,
      offices: [
        { id: 'o1', name: '本店' },
        { id: 'o2', name: '支店' },
      ],
      officeId: 'o1',
    });
    renderBar();
    expect(screen.getAllByTestId('sync-bar')).toHaveLength(1);
    expect(screen.getByTestId('sync-bar')).toHaveAttribute('data-daily-sync', 'on');
    // 拠点を選ぶ欄は帯には置かず、今日の同期の一覧の行に置く (一覧の拠点を選ぶ欄)。
    expect(screen.queryByTestId('office-picker')).toBeNull();

    await openInPanel();
    // 帯のボタンと同じ名前のボタンは作らない。
    expect(screen.getAllByRole('button', { name: /⇩ カイポケから取り込む/ })).toHaveLength(1);
    const entryIn = screen.getByTestId('sync-daily-entry-in');
    expect(entryIn).toHaveTextContent('今日の同期の一覧');
    // 全拠点で、旗が ON の拠点が 2 つあれば「一覧の拠点」を出す。
    expect(within(entryIn).getByRole('combobox', { name: '一覧の拠点' })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('sync-daily-open-in'));
    const dialog = screen.getByTestId('daily-sync-dialog');
    expect(dialog).toHaveAttribute('data-kind', 'plan_import');
    expect(dialog).toHaveAttribute('data-office', 'o1');

    // 今の帯の取り込む働きは残る (今日の同期はまだ見るだけ)。
    expect(screen.getByTestId('sync-in-apply-all')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('sync-open-out'));
    expect(screen.getAllByRole('button', { name: /⇧ カイポケへ送る/ })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('sync-daily-open-out'));
    expect(screen.getByTestId('daily-sync-dialog')).toHaveAttribute('data-kind', 'plan_send');
  });

  it('旗 ON の拠点が 1 つだけなら「一覧の拠点」は出さない', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    Object.assign(dailyBand, { on: true, offices: [{ id: 'o1', name: '本店' }], officeId: 'o1' });
    renderBar();
    const panel = await openInPanel();
    expect(within(panel).getByTestId('sync-daily-entry-in')).toBeInTheDocument();
    expect(screen.queryByTestId('office-picker')).toBeNull();
  });

  it('旗が OFF になったら、開いていた今日の同期の窓を閉じる', async () => {
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    reconcileStub.phase = 'ready';
    Object.assign(dailyBand, { on: true, offices: [{ id: 'o1', name: '本店' }], officeId: 'o1' });
    const { refresh } = renderBar();
    await openInPanel();
    fireEvent.click(screen.getByTestId('sync-daily-open-in'));
    expect(screen.getByTestId('daily-sync-dialog')).toBeInTheDocument();
    // 拠点を切り替えて旗が OFF の拠点になった。
    Object.assign(dailyBand, { on: false, offices: [], officeId: '' });
    refresh();
    expect(screen.queryByTestId('daily-sync-dialog')).toBeNull();
    // もう一度 ON に戻っても、勝手に窓は開かない。
    Object.assign(dailyBand, { on: true, offices: [{ id: 'o1', name: '本店' }], officeId: 'o1' });
    refresh();
    expect(screen.queryByTestId('daily-sync-dialog')).toBeNull();
  });

  it('［詳しく］に名簿を確かめる・職種とサービス内容の違い・この週の記録を出す', async () => {
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      items: [servicePairAdd(), servicePairDelete()],
      sendable_count: 0,
      rpa_unsupported_count: 2,
    });
    renderBar();
    await waitFor(() => expect(screen.getByTestId('sync-more-count')).toHaveTextContent('1'));
    const more = await openMorePanel();
    expect(more).toHaveTextContent('職種とサービス内容の違い');
    expect(more).toHaveTextContent('名簿を確かめる');
    expect(screen.getByTestId('sync-service-mismatch-row')).toBeInTheDocument();
    expect(screen.getByTestId('sync-master-button')).toHaveTextContent('名簿を確かめる（約 1 分）');
    expect(screen.getByTestId('sync-more-system-link')).toHaveAttribute(
      'href',
      '/integrations/kaipoke?view=new#system',
    );
    // 帯の中の言葉: 「修正」「突合」「差分」「同期確認」は出さない。
    expect(screen.getByTestId('sync-bar').textContent).not.toMatch(/修正|突合|差分|同期確認/);
  });
});

describe('SyncBar — 月をまたぐ週の ⇧ (段階 3 §16-3)', () => {
  /** 来週から先で、月をまたぐ最初の週の月曜。 */
  const crossMonday = (() => {
    const d = new Date(nextMonday);
    while (new Date(d.getFullYear(), d.getMonth(), d.getDate() + 6).getMonth() === d.getMonth()) {
      d.setDate(d.getDate() + 7);
    }
    return d;
  })();
  const CROSS_WEEK = iso(crossMonday);
  const CROSS_END = iso(
    new Date(crossMonday.getFullYear(), crossMonday.getMonth(), crossMonday.getDate() + 6),
  );
  const M1 = CROSS_WEEK.slice(0, 7);
  const M2 = CROSS_END.slice(0, 7);
  const n1 = String(Number(M1.slice(5)));
  const n2 = String(Number(M2.slice(5)));

  /** diff-local のシートの行 (週の 1 日目 = 前の月・7 日目 = 次の月)。 */
  function crossItem(id: string, dateIso: string, include = true) {
    return { ...item(id, dateIso), include };
  }

  function renderCross() {
    // 未送信の数えは、月をまたぐ週を安全のため空で返す (BE の今の動き)。
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      week_start: CROSS_WEEK,
      snapshot: null,
      sheet_id: null,
      warnings: ['月をまたぐ週の未送信は判定できません。'],
    });
    return render(<SyncBar weekStartIso={CROSS_WEEK} canEdit onSelectDiff={vi.fn()} />);
  }

  it('読む前は「送るものはありません」を出さず、月ごとに分ける案内を出す', async () => {
    renderCross();
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent('? 月をまたぐ週です'),
    );
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る ?');
    await openOutPanel();
    expect(screen.queryByTestId('sync-out-empty')).toBeNull();
    expect(screen.queryByTestId('sync-unsent-send-all')).toBeNull();
    const cross = screen.getByTestId('sync-out-cross');
    expect(cross).toHaveTextContent(`この週は ${n1} 月と ${n2} 月にまたがります`);
    expect(screen.getByTestId('sync-out-cross-renkei-link')).toHaveAttribute(
      'href',
      '/integrations/kaipoke?view=new#prep-step-2',
    );
  });

  it('［カイポケを読んで月ごとに分ける］→ 月ごとの［⇧ N 月分を送る］は連携の画面の 2 と同じ口と中身で送る', async () => {
    diffLocalMutateAsync.mockResolvedValue({ jobId: 'j-diff', sheetId: SHEET_ID, summary: {} });
    const view = renderCross();
    await openOutPanel();

    fireEvent.click(screen.getByTestId('sync-out-cross-read'));
    await waitFor(() =>
      expect(diffLocalMutateAsync).toHaveBeenCalledWith({
        month: M1,
        weekStart: CROSS_WEEK,
        weekEnd: CROSS_END,
      }),
    );
    // 読んだシートの行: 前の月 1 件 (送った 1 件)・次の月 2 件。
    crossItems = [
      crossItem('00000000-0000-4000-8000-0000000000f1', CROSS_WEEK),
      crossItem('00000000-0000-4000-8000-0000000000f2', CROSS_WEEK, false),
      crossItem('00000000-0000-4000-8000-0000000000f3', CROSS_END),
      crossItem('00000000-0000-4000-8000-0000000000f4', CROSS_END),
    ];
    view.rerender(<SyncBar weekStartIso={CROSS_WEEK} canEdit onSelectDiff={vi.fn()} />);

    const row1 = await screen.findByTestId(`sync-out-cross-month-${M1}`);
    expect(row1).toHaveTextContent('送れる 1 件');
    expect(row1).toHaveTextContent('送った 1 件');
    const row2 = screen.getByTestId(`sync-out-cross-month-${M2}`);
    expect(row2).toHaveTextContent('送れる 2 件（変更 2）');
    // 読んだ後は ⇧ の数に、月ごとの送れる件数を足す。
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 3');
    expect(screen.getByTestId('sync-status')).toHaveTextContent('⚠ 違いがあります');

    const send2 = screen.getByTestId(`sync-out-cross-send-${M2}`);
    expect(send2).toHaveTextContent(`⇧ ${n2} 月分を送る 2`);
    // 2 段の確かめ (1 回目は確かめ・2 回目で送る)。
    fireEvent.click(send2);
    // 送るのは全拠点のその月の分 (連携の画面の 2 と同じ) とはっきり言う。
    expect(send2).toHaveTextContent(`全拠点の ${n2} 月分 2件を送ります。もう一度押す`);
    expect(startApplyMutateAsync).not.toHaveBeenCalled();
    fireEvent.click(send2);
    await waitFor(() =>
      expect(startApplyMutateAsync).toHaveBeenCalledWith({
        sheetId: SHEET_ID,
        dryRun: false,
        month: M2,
      }),
    );
    // 送った後は月ごとの件数を読み直す。
    await waitFor(() => expect(crossItemsRefetch).toHaveBeenCalled());
  });

  /** 読んで、月ごとの行が出るところまで進める。 */
  async function readCross(items: unknown[], reloadKey = 0) {
    diffLocalMutateAsync.mockResolvedValue({ jobId: 'j-diff', sheetId: SHEET_ID, summary: {} });
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      week_start: CROSS_WEEK,
      snapshot: null,
      sheet_id: null,
    });
    const onSelectDiff = vi.fn();
    const view = render(
      <SyncBar
        weekStartIso={CROSS_WEEK}
        canEdit
        reloadKey={reloadKey}
        onSelectDiff={onSelectDiff}
      />,
    );
    await openOutPanel();
    fireEvent.click(screen.getByTestId('sync-out-cross-read'));
    await waitFor(() => expect(diffLocalMutateAsync).toHaveBeenCalled());
    crossItems = items;
    const rerender = (key: number) =>
      view.rerender(
        <SyncBar weekStartIso={CROSS_WEEK} canEdit reloadKey={key} onSelectDiff={onSelectDiff} />,
      );
    rerender(reloadKey);
    await screen.findByTestId(`sync-out-cross-month-${M2}`);
    return rerender;
  }

  it('連携の画面で月をまとめて送っている間は、帯から月ごとに送らせない', async () => {
    monthSendState = 'running';
    await readCross([crossItem('00000000-0000-4000-8000-0000000000f3', CROSS_END)]);
    expect(screen.getByTestId('sync-out-month-sending')).toHaveTextContent(
      'いま連携の画面で、月の予定をまとめてカイポケへ送っています',
    );
    expect(screen.getByTestId(`sync-out-cross-send-${M2}`)).toBeDisabled();
  });

  it('月をまとめて送る予約中 (まだ送っていない) は、帯から月ごとに送れる', async () => {
    monthSendState = 'scheduled';
    await readCross([crossItem('00000000-0000-4000-8000-0000000000f3', CROSS_END)]);
    expect(screen.queryByTestId('sync-out-month-sending')).toBeNull();
    expect(screen.getByTestId(`sync-out-cross-send-${M2}`)).not.toBeDisabled();
  });

  it('読んだ後に盤面が変わったら (reloadKey)、読んだ結果を捨てて送れなくし「もう一度読んで」と出す', async () => {
    const rerender = await readCross([
      crossItem('00000000-0000-4000-8000-0000000000f3', CROSS_END),
    ]);
    const send2 = screen.getByTestId(`sync-out-cross-send-${M2}`);
    // 1 回目 (確かめ) を押した後に盤面が変わる。
    fireEvent.click(send2);
    rerender(1);
    await waitFor(() =>
      expect(screen.getByTestId('sync-out-cross-stale')).toHaveTextContent(
        '盤面が変わりました。もう一度読んでください',
      ),
    );
    expect(screen.queryByTestId(`sync-out-cross-send-${M2}`)).toBeNull();
    expect(screen.queryByTestId(`sync-out-cross-month-${M2}`)).toBeNull();
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る ?');
    expect(startApplyMutateAsync).not.toHaveBeenCalled();
  });

  it('［確かめる］で読み直したときも、月ごとに読んだ結果を捨てる', async () => {
    await readCross([crossItem('00000000-0000-4000-8000-0000000000f3', CROSS_END)]);
    act(() => reconcileOnReady?.());
    await waitFor(() => expect(screen.getByTestId('sync-out-cross-stale')).toBeInTheDocument());
    expect(screen.queryByTestId(`sync-out-cross-send-${M2}`)).toBeNull();
  });

  it('読んでいる間は、確かめるの段 (イベント・訪問…) を出さず、約 1 分と出す', async () => {
    diffLocalMutateAsync.mockReturnValue(new Promise(() => {}));
    renderCross();
    await openOutPanel();
    fireEvent.click(screen.getByTestId('sync-out-cross-read'));
    await waitFor(() => expect(screen.getByTestId('sync-working')).toBeInTheDocument());
    expect(screen.getByTestId('sync-working')).toHaveTextContent('約 1 分');
    expect(screen.queryByTestId('sync-progress')).toBeNull();
  });

  it('読む前の ? は「まだ数えていません」と読み上げる', async () => {
    renderCross();
    // 役割のない span に aria-label は付けず、読み上げ用の文を中に置く。
    const hidden = await screen.findByText('まだ数えていません');
    expect(hidden).toHaveClass('sr-only');
    expect(screen.getByTestId('sync-open-out')).toContainElement(hidden);
  });

  it('読めなかった後に盤面が変わっても「盤面が変わりました」と出さない', async () => {
    diffLocalMutateAsync.mockRejectedValue(new Error('boom'));
    const onSelectDiff = vi.fn();
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      week_start: CROSS_WEEK,
      snapshot: null,
      sheet_id: null,
    });
    const view = render(
      <SyncBar weekStartIso={CROSS_WEEK} canEdit reloadKey={0} onSelectDiff={onSelectDiff} />,
    );
    await openOutPanel();
    fireEvent.click(screen.getByTestId('sync-out-cross-read'));
    await waitFor(() => expect(diffLocalMutateAsync).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByTestId('sync-out-cross-read')).not.toBeDisabled());
    view.rerender(
      <SyncBar weekStartIso={CROSS_WEEK} canEdit reloadKey={1} onSelectDiff={onSelectDiff} />,
    );
    await waitFor(() => expect(screen.getByTestId('sync-out-cross-read')).toBeInTheDocument());
    expect(screen.queryByTestId('sync-out-cross-stale')).toBeNull();
  });

  it('取り込む違いがあれば、月をまたぐ週でも ⚠ を先に出す', async () => {
    reconcileStub.phase = 'ready';
    reconcileStub.diffs = [visitDiff()];
    renderCross();
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent(
        '⚠ 違いがあります・? 月をまたぐ週です',
      ),
    );
  });

  it('送れる行が無くても、月の境の移動・准看／一般・担当なしが残れば「カイポケと同じ」と言わない', async () => {
    const moveOut = {
      ...crossItem('00000000-0000-4000-8000-0000000000f5', CROSS_WEEK),
      action: 'date_change',
      after: {
        ...crossItem('00000000-0000-4000-8000-0000000000f5', CROSS_END).after,
      },
    };
    const junkan = {
      ...crossItem('00000000-0000-4000-8000-0000000000f6', CROSS_END),
      action: 'add',
      rpa_unsupported: true,
    };
    const noStaff = {
      ...crossItem('00000000-0000-4000-8000-0000000000f7', CROSS_END),
      unassigned: true,
    };
    await readCross([moveOut, junkan, noStaff]);
    expect(screen.getByTestId('sync-status')).toHaveTextContent(
      '⚠ カイポケで手で合わせる予定が 3 件あります',
    );
    expect(screen.getByTestId('sync-status')).not.toHaveTextContent('カイポケと同じ');
    const row1 = screen.getByTestId(`sync-out-cross-month-${M1}`);
    expect(row1).toHaveTextContent('送れない 1 件（月の境をまたぐ日の移動 1）');
    const row2 = screen.getByTestId(`sync-out-cross-month-${M2}`);
    expect(row2).toHaveTextContent('送れる 0 件');
    expect(row2).toHaveTextContent('送れない 2 件（准看・一般 1・担当なし 1）');
    expect(screen.getByTestId(`sync-out-cross-send-${M2}`)).toBeDisabled();
  });

  it('月をまたぐ週でも、登録の抜けの行は送れない行に数える', async () => {
    await readCross([
      {
        ...crossItem('00000000-0000-4000-8000-0000000000f8', CROSS_END),
        blocked_code: 'patient_insurance_missing',
      },
    ]);
    expect(screen.getByTestId('sync-status')).toHaveTextContent(
      '⚠ らく助から送れない予定が 1 件あります',
    );
    expect(screen.getByTestId(`sync-out-cross-month-${M2}`)).toHaveTextContent(
      '送れない 1 件（登録の抜け 1）',
    );
    expect(screen.getByTestId(`sync-out-cross-send-${M2}`)).toBeDisabled();
  });

  it('すっかり過ぎた月をまたぐ週では ? を出さない (送れるのは明日から)', async () => {
    // 先週より前で、月をまたぐ最初の週の月曜。
    const d = new Date(nextMonday);
    d.setDate(d.getDate() - 14);
    while (new Date(d.getFullYear(), d.getMonth(), d.getDate() + 6).getMonth() === d.getMonth()) {
      d.setDate(d.getDate() - 7);
    }
    const pastWeek = iso(d);
    unsentMutateAsync.mockResolvedValue({
      ...EMPTY_SUMMARY,
      week_start: pastWeek,
      snapshot: null,
      sheet_id: null,
    });
    render(<SyncBar weekStartIso={pastWeek} canEdit onSelectDiff={vi.fn()} />);
    await waitFor(() =>
      expect(screen.getByTestId('sync-status')).toHaveTextContent('✓ カイポケと同じ'),
    );
    expect(screen.getByTestId('sync-status')).not.toHaveTextContent('月をまたぐ週です');
    expect(screen.getByTestId('sync-open-out')).toHaveTextContent('⇧ カイポケへ送る 0');
  });

  it('その月の展開が済んでいなくて送る行がすべて追加なら「展開を忘れていませんか」と出す', async () => {
    expandedByMonth = { [M1]: true, [M2]: false };
    const add = (id: string, dateIso: string) => {
      const base = crossItem(id, dateIso);
      return { ...base, action: 'add', before: {} };
    };
    await readCross([
      add('00000000-0000-4000-8000-0000000000f8', CROSS_WEEK),
      add('00000000-0000-4000-8000-0000000000f9', CROSS_END),
    ]);
    const row2 = screen.getByTestId(`sync-out-cross-month-${M2}`);
    expect(row2).toHaveTextContent('送れる 1 件（追加 1）');
    expect(screen.getByTestId(`sync-out-cross-unexpanded-${M2}`)).toHaveTextContent(
      '展開を忘れていませんか',
    );
    // 展開が済んでいる月には出さない。
    expect(screen.queryByTestId(`sync-out-cross-unexpanded-${M1}`)).toBeNull();
  });
});

describe('SyncBar — カイポケの確認画面で止まっているとき', () => {
  it('知らせと CSV の入口を出し、取り込む・送る・確かめるを押せなくする', async () => {
    reconcileStub.humanCheck = { blocked: true, since: null };
    unsentMutateAsync.mockResolvedValue(EMPTY_SUMMARY);
    renderBar();
    await waitFor(() => expect(unsentMutateAsync).toHaveBeenCalled());
    expect(screen.getByTestId('kaipoke-human-check')).toHaveAttribute(
      'data-href',
      `/integrations/kaipoke?week=${WEEK_START}#trouble-csv`,
    );
    for (const id of ['sync-open-in', 'sync-open-out', 'sync-open-check']) {
      expect(screen.getByTestId(id)).toBeDisabled();
    }
    expect(screen.getByTestId('sync-open-more')).toBeEnabled();
  });
});
