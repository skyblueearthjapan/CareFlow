/**
 * `/records` 訪問記録一覧の vitest（設計 §11-2 / モック ⑤）。
 *
 * 縛る挙動:
 *   1. 絞り込みは **BE パラメータ**で行う（期間タブ・状態・確認済みがクエリに乗る）
 *   2. 行クリックで詳細ダイアログが開く
 *   3. 0 件は らく助 (think) の空状態
 *   4. ページング（50 件・total）で offset が動く
 *   5. `?patient=` で初期フィルタが決まる（期間で切らない）
 *
 * 2026-09-30: `/records` は「打刻履歴」「音声記録」の 2 タブになった
 * （visit-history-design-2026-09-30 §4）。上の 1〜5 は音声記録タブの挙動なので、
 * 名指しの無いテストは `?tab=voice` で開く。タブの既定・切り替えは末尾の
 * `RecordsPage — タブ` で縛る。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, fireEvent } from '@testing-library/react';

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver ??= ResizeObserverStub;

const {
  mockUseVisitRecordings,
  mockUseVisitHistory,
  mockSearchParams,
  mockRole,
  mockSessionStatus,
  mockDailySyncOffices,
} = vi.hoisted(() => ({
  mockUseVisitRecordings: vi.fn(),
  mockUseVisitHistory: vi.fn(),
  mockSearchParams: { value: new Map<string, string>() },
  mockRole: { value: 'admin' as string },
  mockSessionStatus: { value: 'authenticated' as string },
  mockDailySyncOffices: { value: [] as Array<{ id: string; name: string }> },
}));

const live = vi.hoisted(() => ({ blocked: false }));
// 確認画面で止まっているか (月の実績・実績を送るを囲む KaipokeBlockedGate が読む)。
vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeLive: () => ({ data: { humanCheck: { blocked: live.blocked, since: null } } }),
}));
vi.mock('next/navigation', () => ({
  useSearchParams: () => ({ get: (k: string) => mockSearchParams.value.get(k) ?? null }),
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data:
      mockSessionStatus.value === 'loading'
        ? null
        : { user: { role: mockRole.value, staffId: 'st-1' }, accessToken: 'tok' },
    status: mockSessionStatus.value,
  }),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));
vi.mock('@/components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

// 実モジュールを土台に、フックだけ差し替える（共有ファクトリ・レビュー H-1）。
// 一覧は内側で RecordDetailDialog を開くので、ダイアログが使うフックも要る。
vi.mock('@/lib/queries/visit-recordings', async (importOriginal) => {
  const { visitRecordingsMock } = await import(
    '@/components/records/__tests__/visitRecordingsMock'
  );
  return visitRecordingsMock(importOriginal, {
    useVisitRecordings: (...a: unknown[]) => mockUseVisitRecordings(...a),
  });
});

// 月の実績タブ（管理者だけ）: 中身は monthlyActual.test.tsx で縛る。ここでは出し分けだけ見る。
vi.mock('../_components/monthly-actual/MonthlyActualTab', () => ({
  MonthlyActualTab: () => (
    <div data-testid="monthly-actual-tab" data-blocked={String(useKaipokeBlocked())} />
  ),
}));

// 実績を送るタブ（今日の同期の旗が ON の拠点があるときだけ）: ここでは出し分けだけ見る。
vi.mock('../_components/actual-send/ActualSendTab', () => ({
  ActualSendTab: () => <div data-testid="actual-send-tab" />,
}));
vi.mock('@/lib/queries/dailySync', () => ({
  useDailySyncOffices: (enabled: boolean) => (enabled ? mockDailySyncOffices.value : []),
}));

// 打刻履歴タブ: 純関数は本物のまま、ネットワークを踏むフックだけ差し替える。
vi.mock('@/lib/queries/visit-history', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  useVisitHistory: (...a: unknown[]) => mockUseVisitHistory(...a),
  useVisitHistoryExport: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useVisitHistoryReport: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock('@/lib/queries/offices', () => ({
  useOffices: () => ({ offices: [{ id: 'of-1', name: '都賀' }], allOffices: [] }),
}));
vi.mock('@/lib/queries/staff', () => ({
  useStaffList: () => ({ data: [{ id: 'st-1', name: '職員A 幸子' }] }),
}));
vi.mock('@/lib/queries/patients', () => ({
  usePatients: () => ({ data: { items: [] }, isLoading: false }),
}));
// 詳細ダイアログが読む、実績の時刻を合わせる上限 (未取得 = 既定)。
vi.mock('@/lib/queries/checkinSettings', () => ({
  useCheckinSettingsPublic: () => ({ data: undefined }),
}));

import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';

import RecordsPage from '../page';

/** 2026-09-17 (木)。今週 = 9/14(月)〜9/20(日)。 */
const NOW = new Date(2026, 8, 17, 10, 0, 0);

// URL クエリは UUID しか受理しない (L-3)。
const PATIENT_UUID = '11111111-1111-1111-1111-111111111111';
const STAFF_UUID = '22222222-2222-2222-2222-222222222222';
const VISIT_UUID = '33333333-3333-3333-3333-333333333333';

function makeRecording(over: Record<string, unknown> = {}) {
  return {
    id: 'rec-1',
    visit_id: 'v-1',
    patient_id: 'p-1',
    patient_name: '山田 花子',
    staff_id: 'st-1',
    staff_name: '職員A 幸子',
    office_id: 'of-1',
    office_name: '都賀',
    recorded_at: '2026-09-17T05:08:00Z',
    duration_sec: 1694,
    status: 'summarized',
    has_audio: true,
    summary_text: '「足が重い」とのご本人の訴え。\n顔色良好。',
    reviewed_at: null,
    ...over,
  };
}

/** 直近の `useVisitRecordings` 呼び出し引数。 */
function lastParams(): Record<string, unknown> {
  const calls = mockUseVisitRecordings.mock.calls;
  return (calls[calls.length - 1]?.[0] ?? {}) as Record<string, unknown>;
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(NOW);
  // 音声記録タブの挙動を縛るテストが大半なので、既定は `?tab=voice`。
  mockSearchParams.value = new Map([['tab', 'voice']]);
  mockRole.value = 'admin';
  mockSessionStatus.value = 'authenticated';
  mockDailySyncOffices.value = [];
  mockUseVisitRecordings.mockReset();
  mockUseVisitRecordings.mockReturnValue({
    data: { items: [makeRecording()], total: 1 },
    isLoading: false,
  });
  mockUseVisitHistory.mockReset();
  mockUseVisitHistory.mockReturnValue({
    data: {
      items: [],
      total: 0,
      summary: { visits: 0, with_arrival: 0, with_departure: 0, no_departure: 0, none: 0 },
    },
    isLoading: false,
  });
  window.history.replaceState(null, '', '/records');
});

afterEach(() => {
  vi.useRealTimers();
});

describe('RecordsPage — 音声記録タブ', () => {
  it('開いた瞬間は「今週」— BE へ今週の from/to と新しい順で問い合わせる', () => {
    render(<RecordsPage />);
    const p = lastParams();
    expect(p.from).toBe('2026-09-14');
    expect(p.to).toBe('2026-09-20');
    expect(p.order).toBe('recorded_at_desc');
    expect(p.limit).toBe(50);
    expect(p.offset).toBe(0);
    expect(p.unscoped).toBe(true);
  });

  it('期間タブ「今月」で from/to が月初〜月末になる', () => {
    render(<RecordsPage />);
    fireEvent.click(screen.getByRole('tab', { name: '今月' }));
    const p = lastParams();
    expect(p.from).toBe('2026-09-01');
    expect(p.to).toBe('2026-09-30');
  });

  it('期間タブ「すべて」は期間を付けない', () => {
    render(<RecordsPage />);
    fireEvent.click(screen.getByRole('tab', { name: 'すべて' }));
    const p = lastParams();
    expect(p.from).toBeNull();
    expect(p.to).toBeNull();
  });

  it('状態・確認済み・スタッフ・拠点は BE パラメータに乗る', () => {
    render(<RecordsPage />);
    fireEvent.change(screen.getByLabelText('状態'), { target: { value: 'failed' } });
    expect(lastParams().status).toBe('failed');

    fireEvent.change(screen.getByLabelText('確認済み'), { target: { value: 'no' } });
    expect(lastParams().reviewed).toBe(false);

    fireEvent.change(screen.getByLabelText('スタッフ'), { target: { value: 'st-1' } });
    expect(lastParams().staffId).toBe('st-1');

    fireEvent.change(screen.getByLabelText('拠点'), { target: { value: 'of-1' } });
    expect(lastParams().officeId).toBe('of-1');
  });

  it('検索は 300ms デバウンスして q に乗る', () => {
    render(<RecordsPage />);
    fireEvent.change(screen.getByLabelText('訪問記録を検索'), { target: { value: '浮腫' } });
    expect(lastParams().q).toBeNull();
    act(() => {
      vi.advanceTimersByTime(350);
    });
    expect(lastParams().q).toBe('浮腫');
  });

  it('× で消すと待たずに q を外す', () => {
    render(<RecordsPage />);
    const box = screen.getByLabelText('訪問記録を検索') as HTMLInputElement;
    fireEvent.change(box, { target: { value: '浮腫' } });
    act(() => {
      vi.advanceTimersByTime(350);
    });
    expect(lastParams().q).toBe('浮腫');
    fireEvent.click(screen.getByRole('button', { name: '検索の文字を消す' }));
    expect(box.value).toBe('');
    expect(lastParams().q).toBeNull();
  });

  it('消して空にしたときも待たずに q を外す', () => {
    render(<RecordsPage />);
    const box = screen.getByLabelText('訪問記録を検索');
    fireEvent.change(box, { target: { value: '浮腫' } });
    act(() => {
      vi.advanceTimersByTime(350);
    });
    fireEvent.change(box, { target: { value: '' } });
    expect(lastParams().q).toBeNull();
  });

  it('1 文字の間は q を送らず「2 文字以上」を案内する (M-1)', () => {
    render(<RecordsPage />);
    fireEvent.change(screen.getByLabelText('訪問記録を検索'), { target: { value: '足' } });
    act(() => {
      vi.advanceTimersByTime(350);
    });
    expect(lastParams().q).toBeNull();
    expect(screen.getByTestId('records-search-hint')).toHaveTextContent('2 文字以上');

    // 2 文字目で送られ、案内は消える。
    fireEvent.change(screen.getByLabelText('訪問記録を検索'), { target: { value: '足が' } });
    act(() => {
      vi.advanceTimersByTime(350);
    });
    expect(lastParams().q).toBe('足が');
    expect(screen.queryByTestId('records-search-hint')).not.toBeInTheDocument();
  });

  it('患者様を選ぶ部品は 1 つ・探す欄は左端で患者名を勧めない (PO 12/5)', () => {
    render(<RecordsPage />);
    expect(screen.getAllByText('患者: すべて')).toHaveLength(1);
    const box = screen.getByLabelText('訪問記録を検索') as HTMLInputElement;
    expect(box.placeholder).toBe('要約・スタッフ名で検索');
    const bar = screen.getByTestId('records-filter-bar');
    // 1 段目の先頭が探す欄 (期間タブより前)。
    expect(bar.firstElementChild?.firstElementChild?.contains(box)).toBe(true);
  });

  it('絞り込みの並びの部品はどれも h-10 (一覧の並びとそろえる・PO 12/5)', () => {
    render(<RecordsPage />);
    const tall = (el: Element | null) => expect(el?.className).toMatch(/(^|\s)h-10(\s|$)/);
    tall(screen.getByLabelText('訪問記録を検索'));
    tall(screen.getByText('患者: すべて').closest('button'));
    for (const name of ['スタッフ', '拠点', '状態', '確認済み']) tall(screen.getByLabelText(name));
    tall(screen.getByRole('tablist', { name: '期間' }));
  });

  it('検索欄は 100 文字で切る (M-1)', () => {
    render(<RecordsPage />);
    const box = screen.getByLabelText('訪問記録を検索') as HTMLInputElement;
    fireEvent.change(box, { target: { value: 'あ'.repeat(150) } });
    expect(box.value).toHaveLength(100);
    act(() => {
      vi.advanceTimersByTime(350);
    });
    expect(String(lastParams().q)).toHaveLength(100);
  });

  it('読み込み失敗は detail 付きで出し、表は描かない (M-2)', () => {
    mockUseVisitRecordings.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      error: new Error('BE が落ちています'),
    });
    render(<RecordsPage />);
    expect(screen.getByTestId('records-error')).toHaveTextContent('BE が落ちています');
    expect(screen.queryByTestId('records-table')).not.toBeInTheDocument();
    expect(screen.queryByTestId('records-empty')).not.toBeInTheDocument();
  });

  it('staff ロールも全員分を見る：スタッフ / 拠点セレクトが使える (staff-view-all-design-2026-12-20)', () => {
    mockRole.value = 'staff';
    render(<RecordsPage />);
    expect(screen.getByLabelText('スタッフ')).not.toBeDisabled();
    expect(screen.getByLabelText('拠点')).not.toBeDisabled();
    expect(screen.getByLabelText('スタッフ')).not.toHaveAttribute('title');
    fireEvent.change(screen.getByLabelText('スタッフ'), { target: { value: 'st-1' } });
    expect(lastParams().staffId).toBe('st-1');
    expect(screen.getByLabelText('状態')).not.toBeDisabled();
  });

  it('セッション取得中は staffScoped 判定を保留する (N-3)', () => {
    // role が未定の一瞬で管理者にセレクトを無効化して見せない。
    mockSessionStatus.value = 'loading';
    render(<RecordsPage />);
    expect(screen.getByLabelText('スタッフ')).not.toBeDisabled();
    expect(screen.getByLabelText('拠点')).not.toBeDisabled();
  });

  it('UUID でない ?patient / ?staff / ?visit は無視する (L-3)', () => {
    mockSearchParams.value = new Map([
      ['patient', "'; drop"],
      ['staff', '123'],
      ['visit', 'not-a-uuid'],
    ]);
    render(<RecordsPage />);
    const p = lastParams();
    expect(p.patientId).toBeNull();
    expect(p.staffId).toBeNull();
    expect(p.visitId).toBeNull();
    // 名指しが 1 つも無い = 既定の「今週」に戻る。
    expect(p.from).toBe('2026-09-14');
  });

  it('行クリックで詳細ダイアログが開く', () => {
    render(<RecordsPage />);
    expect(screen.queryByTestId('record-detail-dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('records-row-rec-1'));
    expect(screen.getByTestId('record-detail-dialog')).toBeInTheDocument();
  });

  it('要約の 1 行目だけを一覧に出す', () => {
    render(<RecordsPage />);
    expect(screen.getByText('「足が重い」とのご本人の訴え。')).toBeInTheDocument();
    expect(screen.queryByText('顔色良好。')).not.toBeInTheDocument();
  });

  it('0 件は空状態（らく助）を出し、表は描かない', () => {
    mockUseVisitRecordings.mockReturnValue({ data: { items: [], total: 0 }, isLoading: false });
    render(<RecordsPage />);
    expect(screen.getByTestId('records-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('records-table')).not.toBeInTheDocument();
  });

  it('50 件を超えるときだけページャを出し、「次へ」で offset が動く', () => {
    mockUseVisitRecordings.mockReturnValue({
      data: { items: [makeRecording()], total: 120 },
      isLoading: false,
    });
    render(<RecordsPage />);
    expect(screen.getByTestId('records-pager')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '次へ' }));
    expect(lastParams().offset).toBe(50);
  });

  it('?patient= で初期フィルタが決まり、期間では切らない', () => {
    mockSearchParams.value = new Map([['patient', PATIENT_UUID]]);
    render(<RecordsPage />);
    const p = lastParams();
    expect(p.patientId).toBe(PATIENT_UUID);
    expect(p.from).toBeNull();
    expect(p.to).toBeNull();
  });

  it('?staff= で初期フィルタが決まる', () => {
    mockSearchParams.value = new Map([['staff', STAFF_UUID]]);
    render(<RecordsPage />);
    expect(lastParams().staffId).toBe(STAFF_UUID);
  });

  it('?visit= は訪問で絞り、1 件目の詳細を自動で開く', () => {
    mockSearchParams.value = new Map([['visit', VISIT_UUID]]);
    render(<RecordsPage />);
    expect(lastParams().visitId).toBe(VISIT_UUID);
    expect(screen.getByTestId('record-detail-dialog')).toBeInTheDocument();
  });
});

describe('RecordsPage — タブ', () => {
  // `?visit=` は詳細ダイアログが自動で開く（背面は aria-hidden）ので hidden も拾う。
  const tab = (name: string) => screen.getByRole('tab', { name, hidden: true });

  it('既定は打刻履歴 — 音声記録の一覧は描かず、問い合わせも飛ばさない', () => {
    mockSearchParams.value = new Map();
    render(<RecordsPage />);
    expect(tab('打刻履歴')).toHaveAttribute('aria-selected', 'true');
    expect(tab('音声記録')).toHaveAttribute('aria-selected', 'false');
    expect(screen.getByTestId('history-tab')).toBeInTheDocument();
    expect(screen.queryByTestId('records-filter-bar')).not.toBeInTheDocument();
    expect(mockUseVisitHistory).toHaveBeenCalled();
    expect(mockUseVisitRecordings).not.toHaveBeenCalled();
  });

  it('?tab=voice は音声記録、?tab=history は打刻履歴を開く', () => {
    mockSearchParams.value = new Map([['tab', 'voice']]);
    const voice = render(<RecordsPage />);
    expect(tab('音声記録')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('records-filter-bar')).toBeInTheDocument();
    expect(screen.queryByTestId('history-tab')).not.toBeInTheDocument();
    expect(mockUseVisitHistory).not.toHaveBeenCalled();
    voice.unmount();

    mockSearchParams.value = new Map([['tab', 'history']]);
    render(<RecordsPage />);
    expect(tab('打刻履歴')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('history-tab')).toBeInTheDocument();
  });

  it('知らない ?tab= は既定（打刻履歴）に落とす', () => {
    mockSearchParams.value = new Map([['tab', 'nope']]);
    render(<RecordsPage />);
    expect(tab('打刻履歴')).toHaveAttribute('aria-selected', 'true');
  });

  it.each([
    ['patient', PATIENT_UUID],
    ['staff', STAFF_UUID],
    ['visit', VISIT_UUID],
  ])('既存の導線 ?%s= は従来どおり音声記録を開く', (key, value) => {
    mockSearchParams.value = new Map([[key, value]]);
    render(<RecordsPage />);
    expect(tab('音声記録')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('records-filter-bar')).toBeInTheDocument();
    expect(screen.queryByTestId('history-tab')).not.toBeInTheDocument();
  });

  it('?tab= の明示は導線のクエリより優先する', () => {
    mockSearchParams.value = new Map([
      ['patient', PATIENT_UUID],
      ['tab', 'history'],
    ]);
    render(<RecordsPage />);
    expect(tab('打刻履歴')).toHaveAttribute('aria-selected', 'true');
  });

  it('タブを押すと切り替わり、URL の ?tab= が他のクエリを残したまま変わる', () => {
    mockSearchParams.value = new Map([['patient', PATIENT_UUID]]);
    window.history.replaceState(null, '', `/records?patient=${PATIENT_UUID}`);
    render(<RecordsPage />);

    fireEvent.click(tab('打刻履歴'));
    expect(tab('打刻履歴')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('history-tab')).toBeVisible();
    const params = new URLSearchParams(window.location.search);
    expect(params.get('tab')).toBe('history');
    expect(params.get('patient')).toBe(PATIENT_UUID);

    fireEvent.click(tab('音声記録'));
    expect(new URLSearchParams(window.location.search).get('tab')).toBe('voice');
  });

  it('タブを行き来しても、音声記録の絞り込みは残る（畳むだけで外さない）', () => {
    render(<RecordsPage />);
    fireEvent.change(screen.getByLabelText('状態'), { target: { value: 'failed' } });

    fireEvent.click(tab('打刻履歴'));
    expect(screen.getByTestId('records-filter-bar')).not.toBeVisible();

    fireEvent.click(tab('音声記録'));
    expect(screen.getByTestId('records-filter-bar')).toBeVisible();
    expect(screen.getByLabelText('状態')).toHaveValue('failed');
  });

  it('見出しの説明文はタブに合わせて変わる', () => {
    mockSearchParams.value = new Map();
    render(<RecordsPage />);
    expect(screen.getByText(/QR で読み取った到着・退出の時刻/)).toBeInTheDocument();
    fireEvent.click(tab('音声記録'));
    expect(screen.getByText(/現場で録音した音声の要約/)).toBeInTheDocument();
  });
});

describe('RecordsPage — 実績を送るタブ（今日の同期）', () => {
  it('旗が ON の拠点が無ければタブを出さず、?tab=actual_send でも打刻履歴を開く', () => {
    mockSearchParams.value = new Map([['tab', 'actual_send']]);
    render(<RecordsPage />);
    expect(screen.queryByRole('tab', { name: '実績を送る' })).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '打刻履歴' })).toHaveAttribute('aria-selected', 'true');
  });

  it('管理者で旗が ON の拠点があれば、?tab=actual_send で開く', () => {
    mockDailySyncOffices.value = [{ id: 'of-1', name: '都賀' }];
    mockSearchParams.value = new Map([['tab', 'actual_send']]);
    render(<RecordsPage />);
    expect(screen.getByRole('tab', { name: '実績を送る' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.getByTestId('actual-send-tab')).toBeInTheDocument();
  });

  it('管理者以外には出さない', () => {
    mockRole.value = 'staff';
    mockDailySyncOffices.value = [{ id: 'of-1', name: '都賀' }];
    render(<RecordsPage />);
    expect(screen.queryByRole('tab', { name: '実績を送る' })).not.toBeInTheDocument();
  });
});

describe('RecordsPage — 月の実績タブ（管理者だけ）', () => {
  it('管理者には「月の実績」のタブが出て、?tab=monthly で開く・中身は前のとおりこのタブで使う (12/7)', () => {
    mockSearchParams.value = new Map([['tab', 'monthly']]);
    render(<RecordsPage />);
    expect(screen.getByRole('tab', { name: '月の実績' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('monthly-actual-tab')).toBeInTheDocument();
    // 12/5〜12/7 に出していた連携の画面への案内は外した。
    expect(screen.queryByTestId('monthly-moved-note')).not.toBeInTheDocument();
  });

  it('カイポケの確認画面で止まっている間は、月の実績の上に理由を出す', () => {
    mockSearchParams.value = new Map([['tab', 'monthly']]);
    live.blocked = true;
    try {
      render(<RecordsPage />);
      expect(screen.getByTestId('kaipoke-blocked-note')).toHaveTextContent('連携を止めています');
      expect(screen.getByTestId('monthly-actual-tab')).toHaveAttribute('data-blocked', 'true');
    } finally {
      live.blocked = false;
    }
  });

  it('管理者以外にはタブを出さず、?tab=monthly でも打刻履歴を開く', () => {
    mockRole.value = 'staff';
    mockSearchParams.value = new Map([['tab', 'monthly']]);
    render(<RecordsPage />);
    expect(screen.queryByRole('tab', { name: '月の実績' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('monthly-actual-tab')).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '打刻履歴' })).toHaveAttribute('aria-selected', 'true');
  });

  it('セッションの読み込み中は「月の実績」を出さない', () => {
    mockSessionStatus.value = 'loading';
    mockSearchParams.value = new Map();
    render(<RecordsPage />);
    expect(screen.queryByRole('tab', { name: '月の実績' })).not.toBeInTheDocument();
  });
});
