/**
 * ダッシュボードの「キャンセル見込み ＋N」のボタンと窓、職員ごとのキャンセル (カードの 1 行・
 * 1 人を深く見る画面の内訳) — 本物の QueryClient と fetch のまねで確かめる。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4・§5。データは作り物。
 */
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { accessToken: 'token', refreshToken: null, user: { role: 'admin' } },
    status: 'authenticated',
  }),
  signOut: vi.fn(),
}));

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError, warning: vi.fn(), success: vi.fn() } }));

import {
  cancelCandidatesResponseSchema,
  cancelRateDetailSchema,
  cancelRatesResponseSchema,
  type CancelCandidate,
} from '@/lib/schemas/cancelRate';

import { useCancelRates } from '@/lib/queries/cancelRate';

import { CancelCandidatesButton } from '../CancelCandidatesButton';
import {
  StaffCancelLine,
  StaffCancelPanel,
  cancelCoverageText,
  cancelLineText,
  fmtCountRate,
} from '../StaffCancel';

// API の約束の例 (そのまま)
const CONTRACT_CANDIDATES = {
  month: '2026-12',
  undecided_count: 3,
  items: [
    {
      id: 'uuid',
      week_start: '2026-12-14',
      visit_date: '2026-12-16',
      start_time: '10:00',
      end_time: '11:00',
      patient: { id: 'uuid', name: '姓 名' },
      staff: [{ staff_id: 'uuid', name: '…', role: 'primary', counted: true }],
      flags: ['hospital_or_pause', 'two_staff', 'ambiguous_pairing'],
      state: 'provisional',
      decision: null,
      note: null,
      decided_by_name: null,
      decided_at: null,
    },
  ],
};
const CONTRACT_RATES = {
  month: '2026-12',
  undecided_count: 3,
  weeks_covered: ['2026-12-14'],
  weeks_pending: ['2026-12-21'],
  staff: [
    {
      staff_id: 'uuid',
      name: '…',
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
};
const CONTRACT_DETAIL = {
  staff_id: 'uuid',
  name: '…',
  month: '2026-12',
  patients: [
    {
      patient_id: null,
      name: '…',
      baseline_visits: 4,
      patient_cancels: 1,
      office_cancels: 0,
      total_cancels: 1,
    },
  ],
};

const ONE: CancelCandidate = {
  id: 'c-1',
  week_start: '2026-12-14',
  visit_date: '2026-12-16',
  start_time: '10:00',
  end_time: '11:00',
  patient: { id: 'p-1', name: '山田 一郎' },
  staff: [{ staff_id: 's-1', name: '佐藤 花子', role: 'primary', counted: true }],
  flags: ['hospital_or_pause'],
  state: 'provisional',
  decision: null,
  note: null,
  decided_by_name: null,
  decided_at: null,
};
const TWO: CancelCandidate = {
  ...ONE,
  id: 'c-2',
  visit_date: '2026-12-17',
  start_time: '14:00',
  end_time: '15:00',
  patient: { id: 'p-2', name: '田中 二郎' },
  staff: [
    { staff_id: 's-1', name: '佐藤 花子', role: 'primary', counted: true },
    { staff_id: 's-2', name: '鈴木 次郎', role: 'secondary', counted: true },
  ],
  flags: ['two_staff'],
  state: 'confirmed',
  decision: 'patient',
  note: '入院のため',
  decided_by_name: '事務 太郎',
  decided_at: '2026-12-18T09:05:00+09:00',
};
const RATES = {
  month: '2026-12',
  undecided_count: 1,
  weeks_covered: ['2026-12-21', '2026-12-14'],
  weeks_pending: ['2026-12-28'],
  staff: [
    {
      staff_id: 's-1',
      name: '佐藤 花子',
      baseline_visits: 40,
      patient_cancels: 2,
      office_cancels: 0,
      total_cancels: 2,
      rate_patient: 0.05,
      rate_office: 0,
      rate_total: 0.05,
      undecided: 1,
    },
    {
      staff_id: 's-2',
      name: '鈴木 次郎',
      baseline_visits: 0,
      patient_cancels: 0,
      office_cancels: 0,
      total_cancels: 0,
      rate_patient: null,
      rate_office: null,
      rate_total: null,
      undecided: 0,
    },
  ],
};

const fetchMock = vi.fn();
let candidates: CancelCandidate[];

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-12-20T03:00:00Z'));
  candidates = [ONE, TWO];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const u = new URL(String(url), 'http://x');
    if (init?.method === 'PUT') {
      const id = u.pathname.split('/').pop()!;
      const body = JSON.parse(String(init.body)) as {
        decision: CancelCandidate['decision'];
        note: string | null;
        counted_staff_ids?: string[];
      };
      const base = candidates.find((c) => c.id === id)!;
      const updated: CancelCandidate = {
        ...base,
        decision: body.decision,
        note: body.note,
        staff: body.counted_staff_ids
          ? base.staff.map((s) => ({
              ...s,
              counted: body.counted_staff_ids!.includes(s.staff_id ?? ''),
            }))
          : base.staff,
        decided_by_name: '管理 一子',
        decided_at: '2026-12-20T12:00:00+09:00',
      };
      candidates = candidates.map((c) => (c.id === id ? updated : c));
      return json(updated);
    }
    if (u.pathname.endsWith('/cancel-candidates')) {
      const only = u.searchParams.get('only_undecided') === 'true';
      const items = only ? candidates.filter((c) => c.decision == null) : candidates;
      return json({
        month: u.searchParams.get('month'),
        undecided_count: candidates.filter((c) => c.decision == null).length,
        items,
      });
    }
    if (u.pathname.endsWith('/cancel-rates')) return json(RATES);
    if (u.pathname.includes('/cancel-rates/s-1')) {
      return json({
        staff_id: 's-1',
        name: '佐藤 花子',
        month: '2026-12',
        patients: [
          {
            patient_id: 'p-1',
            name: '山田 一郎',
            baseline_visits: 4,
            patient_cancels: 2,
            office_cancels: 0,
            total_cancels: 2,
          },
        ],
      });
    }
    return json({ detail: 'not found' }, 404);
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** 1 人を深く見る画面のキャンセルの欄 (率は本物の hook で読む)。 */
function Panel({ staffId = 's-1' }: { staffId?: string }) {
  const rates = useCancelRates('2026-12');
  return (
    <StaffCancelPanel
      staffId={staffId}
      month="2026-12"
      rates={rates.data}
      ratesError={rates.isError ? rates.error : null}
    />
  );
}

function renderWith(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

/** ボタンを置いて窓を開く (withPanel: 職員の欄も一緒に置く)。 */
function renderSection({ withPanel = false }: { withPanel?: boolean } = {}) {
  const r = renderWith(
    <>
      <CancelCandidatesButton />
      {withPanel ? <Panel /> : null}
    </>,
  );
  fireEvent.click(screen.getByTestId('cancel-candidates-button'));
  return r;
}

function candidateCalls() {
  return fetchMock.mock.calls
    .map(([u]) => new URL(String(u), 'http://x'))
    .filter((u) => u.pathname.endsWith('/cancel-candidates'));
}

function putCalls() {
  return fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === 'PUT')
    .map(([url, init]) => ({
      url: String(url),
      body: JSON.parse(String((init as RequestInit).body)) as Record<string, unknown>,
    }));
}

describe('スキーマ', () => {
  it('API の約束の例を読める', () => {
    expect(cancelCandidatesResponseSchema.parse(CONTRACT_CANDIDATES).items[0]?.state).toBe(
      'provisional',
    );
    expect(cancelRatesResponseSchema.parse(CONTRACT_RATES).staff[0]?.rate_total).toBe(0.075);
    expect(cancelRateDetailSchema.parse(CONTRACT_DETAIL).patients).toHaveLength(1);
    // 率が null (元の予定が 0 件) でも読める
    expect(cancelRatesResponseSchema.parse(RATES).staff[1]?.rate_total).toBeNull();
    expect(cancelRatesResponseSchema.parse(CONTRACT_RATES).weeks_pending).toEqual(['2026-12-21']);
  });

  it('weeks_pending が無い古い返事も空として読む', () => {
    const { weeks_pending: _omit, ...old } = CONTRACT_RATES;
    void _omit;
    expect(cancelRatesResponseSchema.parse(old).weeks_pending).toEqual([]);
  });

  it('知らない判定は読まない', () => {
    const bad = {
      ...CONTRACT_CANDIDATES,
      items: [{ ...CONTRACT_CANDIDATES.items[0], decision: 'staff' }],
    };
    expect(() => cancelCandidatesResponseSchema.parse(bad)).toThrow();
  });
});

describe('キャンセル見込み', () => {
  it('行に日・時刻・患者様・職員・印・仮／確定を出し、今月を読む', async () => {
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    expect(rows).toHaveLength(2);
    expect(screen.getByTestId('cancel-month')).toHaveTextContent('2026年12月');
    expect(screen.getByTestId('cancel-undecided-count')).toHaveTextContent('未判定 1 件');

    const first = within(rows[0]!);
    expect(first.getByText('12/16（水）')).toBeInTheDocument();
    expect(first.getByText('10:00〜11:00')).toBeInTheDocument();
    expect(first.getByText('山田 一郎 様')).toBeInTheDocument();
    expect(first.getByText('元の予定：佐藤 花子')).toBeInTheDocument();
    expect(first.getByText('入院・休止の見込み')).toBeInTheDocument();
    expect(first.getByText('仮（QR で見た）')).toBeInTheDocument();
    expect(first.getByRole('button', { name: '未判定' })).toHaveAttribute('aria-pressed', 'true');

    const second = within(rows[1]!);
    expect(second.getByText('2 名訪問・確かめる')).toBeInTheDocument();
    expect(second.getByText('確定（カイポケの実績で確かめた）')).toBeInTheDocument();
    expect(second.getByRole('button', { name: 'キャンセル（患者様の都合）' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(second.getByText(/事務 太郎さんが 12\/18 9:05/)).toBeInTheDocument();
    expect(second.getByLabelText('メモ')).toHaveValue('入院のため');

    const url = candidateCalls().find((u) => u.searchParams.get('only_undecided') === 'false')!;
    expect(url.searchParams.get('month')).toBe('2026-12');
  });

  it('判定を選ぶと PUT で送り、選んだ人を出す', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[0]!).getByLabelText('メモ'), ' 家族から電話 ');
    await user.click(within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' }));

    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]).toEqual({
      url: expect.stringMatching(/\/api\/v1\/dashboard\/cancel-candidates\/c-1$/),
      body: { decision: 'office', note: '家族から電話' },
    });
    await waitFor(() =>
      expect(
        within(screen.getAllByTestId('cancel-candidate-row')[0]!).getByRole('button', {
          name: 'キャンセル（事業所の都合）',
        }),
      ).toHaveAttribute('aria-pressed', 'true'),
    );
    expect(screen.getByText(/管理 一子さんが 12\/20 12:00/)).toBeInTheDocument();
  });

  it('未判定に戻すと decision: null を送る', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.click(within(rows[1]!).getByRole('button', { name: '未判定に戻す' }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    // 数える職員はチェックを変えたときだけ送る
    expect(putCalls()[0]?.body).toEqual({ decision: null, note: '入院のため' });
  });

  it('判定を保存すると職員ごとのキャンセル率も読み直す', async () => {
    const user = userEvent.setup();
    renderSection({ withPanel: true });
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await screen.findByTestId('perf-cancel-summary');
    const ratesCalls = () =>
      fetchMock.mock.calls.filter(([u]) =>
        new URL(String(u), 'http://x').pathname.endsWith('/cancel-rates'),
      ).length;
    const before = ratesCalls();
    await user.click(within(rows[0]!).getByRole('button', { name: 'キャンセルではない' }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    await waitFor(() => expect(ratesCalls()).toBeGreaterThan(before));
  });

  it('メモは Enter で保存し、変えていなければ送らない', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '{Enter}');
    expect(putCalls()).toHaveLength(0);
    await user.type(input, '連絡待ち{Enter}');
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: null, note: '連絡待ち' });
    // 保存した後は判定の言葉を出さない (未判定のまま)
    expect(within(rows[0]!).queryByText(/に選びました/)).not.toBeInTheDocument();
  });

  it('メモを打って行の外へ移ると保存する', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[0]!).getByLabelText('メモ'), '電話あり');
    expect(putCalls()).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '未判定だけ' }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: null, note: '電話あり' });
  });

  it('判定ボタンを押してもメモの欄からフォーカスを外さず、判定とメモを 1 回で送る', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    const button = within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' });
    // mousedown の既定の動き (フォーカスの移動) を止めている
    expect(fireEvent.mouseDown(button)).toBe(false);
    // 別の行では止めない (この行のメモを、外へ移ったときに保存させるため)
    expect(fireEvent.mouseDown(within(rows[1]!).getByText('鈴木 次郎'))).toBe(true);
    await user.click(button);
    expect(input).toHaveFocus();
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: 'office', note: '電話あり' });
  });

  it('メモだけの保存の途中に押した判定は、保存が終わってからメモと一緒に送る', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');

    // 1 回目の PUT (メモだけ) を止めておく
    const base = fetchMock.getMockImplementation()!;
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async (url: string, init?: RequestInit) => {
      await gate;
      return base(url, init);
    });
    // Mac の Safari: ボタンにフォーカスが移らず、行の外へのフォーカスアウト (relatedTarget なし)
    fireEvent.focusOut(input, { relatedTarget: null });
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: null, note: '電話あり' });

    const button = within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(putCalls()).toHaveLength(1);
    // 待っている判定もすぐ押した形で出し、未判定に戻すを押せるようにする
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(within(rows[0]!).getByRole('button', { name: '未判定に戻す' })).toBeEnabled();
    await act(async () => release());

    await waitFor(() => expect(putCalls()).toHaveLength(2));
    expect(putCalls()[1]?.body).toEqual({ decision: 'office', note: '電話あり' });
    await waitFor(() =>
      expect(
        within(screen.getAllByTestId('cancel-candidate-row')[0]!).getByRole('button', {
          name: 'キャンセル（事業所の都合）',
        }),
      ).toHaveAttribute('aria-pressed', 'true'),
    );
  });

  it('メモを打ったまま Esc で窓を閉じても、メモを 1 回だけ保存する', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[0]!).getByLabelText('メモ'), '電話あり');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: null, note: '電話あり' });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(putCalls()).toHaveLength(1);
  });

  it('保存中に判定を押して Esc で閉じると、前の保存が終わってから新しい方を送る', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    const base = fetchMock.getMockImplementation()!;
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async (url: string, init?: RequestInit) => {
      await gate;
      return base(url, init);
    });
    fireEvent.focusOut(input, { relatedTarget: null });
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    fireEvent.click(within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' }));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    // 1 回目が終わるまで、2 回目は送らない
    expect(putCalls()).toHaveLength(1);
    await act(async () => release());
    await waitFor(() => expect(putCalls()).toHaveLength(2));
    expect(putCalls()[1]?.body).toEqual({ decision: 'office', note: '電話あり' });
    expect(candidates.find((c) => c.id === 'c-1')?.decision).toBe('office');
  });

  it('窓を閉じた後に保存ができなかったときは、知らせを出す (行が出ている間は出さない)', async () => {
    const user = userEvent.setup();
    toastError.mockClear();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async () => {
      await gate;
      return json({ detail: 'bad' }, 500);
    });
    fireEvent.focusOut(input, { relatedTarget: null });
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await act(async () => release());
    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1));
  });

  it('行が出ている間に保存ができなかったときは、行に出して知らせは出さない', async () => {
    const user = userEvent.setup();
    toastError.mockClear();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    fetchMock.mockImplementationOnce(async () => json({ detail: 'bad' }, 500));
    fireEvent.focusOut(input, { relatedTarget: null });
    expect(await within(rows[0]!).findByRole('alert')).toHaveTextContent('保存できませんでした');
    expect(toastError).not.toHaveBeenCalled();
  });

  it('メモの保存ができなかったときは、窓を閉じるとメモを送り直す', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    fetchMock.mockImplementationOnce(async () => json({ detail: 'bad' }, 422));
    fireEvent.focusOut(input, { relatedTarget: null });
    expect(await within(rows[0]!).findByRole('alert')).toHaveTextContent('保存できませんでした');
    expect(putCalls()).toHaveLength(1);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(putCalls()).toHaveLength(2));
    expect(putCalls()[1]?.body).toEqual({ decision: null, note: '電話あり' });
  });

  it('メモを打ったまま窓の外を押して閉じても、メモを 1 回だけ保存する', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[1]!).getByLabelText('メモ'), '・退院待ち');
    fireEvent.pointerDown(document.body);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: 'patient', note: '入院のため・退院待ち' });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(putCalls()).toHaveLength(1);
  });

  it('メモを保存した後に窓を閉じても、もう一度は送らない', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[0]!).getByLabelText('メモ'), '電話あり{Enter}');
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(putCalls()).toHaveLength(1);
  });

  it('ある行でメモを打ち、別の行の判定を押すと、前の行のメモも保存する', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.type(within(rows[0]!).getByLabelText('メモ'), '電話あり');
    await user.click(within(rows[1]!).getByRole('button', { name: 'キャンセルではない' }));
    await waitFor(() => expect(putCalls()).toHaveLength(2));
    const byRow = Object.fromEntries(putCalls().map((c) => [c.url.split('/').pop(), c.body]));
    expect(byRow['c-1']).toEqual({ decision: null, note: '電話あり' });
    expect(byRow['c-2']).toEqual({ decision: 'not_cancel', note: '入院のため' });
  });

  it('前の保存ができなかったときは、待っていた判定を送らず知らせを残す', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[0]!).getByLabelText('メモ');
    await user.type(input, '電話あり');
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async () => {
      await gate;
      return json({ detail: 'bad' }, 422);
    });
    fireEvent.focusOut(input, { relatedTarget: null });
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    fireEvent.click(within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' }));
    await act(async () => release());

    expect(await within(rows[0]!).findByRole('alert')).toHaveTextContent('保存できませんでした');
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(putCalls()).toHaveLength(1);
    expect(within(rows[0]!).getByRole('alert')).toBeInTheDocument();
    expect(
      within(rows[0]!).getByRole('button', { name: 'キャンセル（事業所の都合）' }),
    ).toHaveAttribute('aria-pressed', 'false');
  });

  it('選んである判定をもう一度押しても送らない', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.click(within(rows[1]!).getByRole('button', { name: 'キャンセル（患者様の都合）' }));
    await user.click(screen.getByTestId('cancel-month'));
    expect(putCalls()).toHaveLength(0);
  });

  it('2 名訪問でメモだけ保存するときは counted_staff_ids を送らない', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const input = within(rows[1]!).getByLabelText('メモ');
    await user.clear(input);
    await user.type(input, '退院待ち{Enter}');
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({ decision: 'patient', note: '退院待ち' });
  });

  it('判定の後に行った記録が見つかった行に印を出す (evidence_found)', async () => {
    candidates = [{ ...TWO, flags: ['evidence_found'] }];
    renderSection();
    const [row] = await screen.findAllByTestId('cancel-candidate-row');
    expect(within(row!).getByText('判定の後に行った記録が見つかりました')).toBeInTheDocument();
    expect(
      cancelCandidatesResponseSchema.parse({
        ...CONTRACT_CANDIDATES,
        items: [{ ...CONTRACT_CANDIDATES.items[0], flags: ['evidence_found'] }],
      }).items[0]?.flags,
    ).toEqual(['evidence_found']);
  });

  it('2 名訪問で数える職員がいないときは知らせる', async () => {
    candidates = [{ ...TWO, staff: TWO.staff.map((s) => ({ ...s, counted: false })) }];
    renderSection();
    const [row] = await screen.findAllByTestId('cancel-candidate-row');
    expect(within(row!).getByTestId('cancel-none-counted')).toHaveTextContent(
      '数える職員がいません（率に入りません）',
    );
  });

  it('2 名訪問はチェックを外した職員を数えない (counted_staff_ids)', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const two = within(rows[1]!);
    expect(two.getByRole('checkbox', { name: '佐藤 花子を数える' })).toBeChecked();
    await user.click(two.getByRole('checkbox', { name: '鈴木 次郎を数える' }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body).toEqual({
      decision: 'patient',
      note: '入院のため',
      counted_staff_ids: ['s-1'],
    });
    await waitFor(() =>
      expect(
        within(screen.getAllByTestId('cancel-candidate-row')[1]!).getByRole('checkbox', {
          name: '鈴木 次郎を数える',
        }),
      ).not.toBeChecked(),
    );
  });

  it('2 名訪問で保存中に 2 人目も外すと、2 人とも数えない', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    const two = within(rows[1]!);
    const base = fetchMock.getMockImplementation()!;
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    fetchMock.mockImplementationOnce(async (url: string, init?: RequestInit) => {
      await gate;
      return base(url, init);
    });
    await user.click(two.getByRole('checkbox', { name: '佐藤 花子を数える' }));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body.counted_staff_ids).toEqual(['s-2']);
    await user.click(two.getByRole('checkbox', { name: '鈴木 次郎を数える' }));
    expect(putCalls()).toHaveLength(1);
    expect(two.getByRole('checkbox', { name: '佐藤 花子を数える' })).not.toBeChecked();
    expect(two.getByRole('checkbox', { name: '鈴木 次郎を数える' })).not.toBeChecked();
    await act(async () => release());

    await waitFor(() => expect(putCalls()).toHaveLength(2));
    expect(putCalls()[1]?.body.counted_staff_ids).toEqual([]);
    await waitFor(() =>
      expect(
        within(screen.getAllByTestId('cancel-candidate-row')[1]!).getByTestId(
          'cancel-none-counted',
        ),
      ).toBeInTheDocument(),
    );
  });

  it('2 名訪問は職員の名前を押してもチェックが変わる', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    await user.click(within(rows[1]!).getByText('鈴木 次郎'));
    await waitFor(() => expect(putCalls()).toHaveLength(1));
    expect(putCalls()[0]?.body.counted_staff_ids).toEqual(['s-1']);
  });

  it('保存できないときは行に知らせる', async () => {
    const user = userEvent.setup();
    renderSection();
    const rows = await screen.findAllByTestId('cancel-candidate-row');
    fetchMock.mockImplementationOnce(async () => json({ detail: 'bad' }, 422));
    await user.click(within(rows[0]!).getByRole('button', { name: 'キャンセルではない' }));
    expect(await within(rows[0]!).findByRole('alert')).toHaveTextContent('保存できませんでした');
  });

  it('「未判定だけ」で only_undecided=true を読む', async () => {
    const user = userEvent.setup();
    renderSection();
    await screen.findAllByTestId('cancel-candidate-row');
    await user.click(screen.getByRole('button', { name: '未判定だけ' }));
    await waitFor(() => expect(screen.getAllByTestId('cancel-candidate-row')).toHaveLength(1));
    const last = candidateCalls().at(-1)!;
    expect(last.searchParams.get('only_undecided')).toBe('true');
    expect(last.searchParams.get('month')).toBe('2026-12');
  });

  it('前の月へ移れ、今月より先へは進めない', async () => {
    const user = userEvent.setup();
    renderSection();
    await screen.findAllByTestId('cancel-candidate-row');
    expect(screen.getByRole('button', { name: '次の月' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: '前の月' }));
    expect(screen.getByTestId('cancel-month')).toHaveTextContent('2026年11月');
    await waitFor(() =>
      expect(
        candidateCalls().some(
          (u) =>
            u.searchParams.get('month') === '2026-11' &&
            u.searchParams.get('only_undecided') === 'false',
        ),
      ).toBe(true),
    );
  });
});

describe('キャンセル見込みのボタン', () => {
  it('今月と前の月の未判定を合わせて ＋N と出し、押すと窓を開く', async () => {
    renderWith(<CancelCandidatesButton />);
    const button = screen.getByTestId('cancel-candidates-button');
    expect(button).toHaveTextContent('キャンセル見込み');
    // 未判定は各月 1 件 (まねの返事) → 今月 + 前の月 = 2。
    expect(await screen.findByTestId('cancel-candidates-badge')).toHaveTextContent('＋2');
    expect(button).toHaveAccessibleName('キャンセル見込み（未判定 2 件）');
    const months = candidateCalls().map((u) => u.searchParams.get('month'));
    expect(months).toEqual(expect.arrayContaining(['2026-12', '2026-11']));
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(button);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('キャンセル見込み')).toBeInTheDocument();
    expect(within(dialog).getByTestId('cancel-month')).toHaveTextContent('2026年12月');
    expect(await within(dialog).findAllByTestId('cancel-candidate-row')).toHaveLength(2);
  });

  it('未判定がなければ ＋N を出さない', async () => {
    candidates = [TWO];
    renderWith(<CancelCandidatesButton />);
    await waitFor(() => expect(candidateCalls().length).toBeGreaterThanOrEqual(2));
    // 返事を読み終えても出ない
    await act(async () => {});
    expect(screen.queryByTestId('cancel-candidates-badge')).toBeNull();
    expect(screen.getByTestId('cancel-candidates-button')).toHaveAccessibleName('キャンセル見込み');
  });

  it('今月に未判定がなく前の月にだけあるときは、前の月で開く', async () => {
    const base = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const u = new URL(String(url), 'http://x');
      if (u.pathname.endsWith('/cancel-candidates') && u.searchParams.get('month') === '2026-12') {
        return json({ month: '2026-12', undecided_count: 0, items: [] });
      }
      return base(url, init);
    });
    renderWith(<CancelCandidatesButton />);
    expect(await screen.findByTestId('cancel-candidates-badge')).toHaveTextContent('＋1');
    fireEvent.click(screen.getByTestId('cancel-candidates-button'));
    expect(await screen.findByTestId('cancel-month')).toHaveTextContent('2026年11月');
    expect(screen.getByRole('button', { name: '次の月' })).not.toBeDisabled();
  });
  it('今月の件数を読めなかったときは、前の月の件数に ? を付け、前の月で開かない', async () => {
    const base = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const u = new URL(String(url), 'http://x');
      if (u.pathname.endsWith('/cancel-candidates') && u.searchParams.get('month') === '2026-12') {
        return json({ detail: 'error' }, 500);
      }
      return base(url, init);
    });
    renderWith(<CancelCandidatesButton />);
    await waitFor(() =>
      expect(screen.getByTestId('cancel-candidates-badge')).toHaveTextContent('＋1?'),
    );
    const button = screen.getByTestId('cancel-candidates-button');
    expect(button).toHaveAttribute('title', '今月の件数を読めませんでした');
    expect(button).toHaveAccessibleName(
      'キャンセル見込み（未判定 1 件・今月の件数を読めませんでした）',
    );
    fireEvent.click(button);
    expect(await screen.findByTestId('cancel-month')).toHaveTextContent('2026年12月');
  });

  it('前の月の件数を読めなかったときは、今月の件数に ? を付ける', async () => {
    const base = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const u = new URL(String(url), 'http://x');
      if (u.pathname.endsWith('/cancel-candidates') && u.searchParams.get('month') === '2026-11') {
        return json({ detail: 'error' }, 500);
      }
      return base(url, init);
    });
    renderWith(<CancelCandidatesButton />);
    await waitFor(() =>
      expect(screen.getByTestId('cancel-candidates-badge')).toHaveTextContent('＋1?'),
    );
    expect(screen.getByTestId('cancel-candidates-button')).toHaveAttribute(
      'title',
      '前の月の件数を読めませんでした',
    );
  });

  it('どちらの月も読めなかったときは ＋? と出す', async () => {
    fetchMock.mockImplementation(async () => json({ detail: 'error' }, 500));
    renderWith(<CancelCandidatesButton />);
    await waitFor(() =>
      expect(screen.getByTestId('cancel-candidates-badge')).toHaveTextContent(/^＋\?$/),
    );
    const button = screen.getByTestId('cancel-candidates-button');
    expect(button).toHaveAttribute('title', '件数を読めませんでした');
    expect(button).toHaveAccessibleName('キャンセル見込み（件数を読めませんでした）');
  });

  it('月が替わった後に窓を開くと、新しい今月で開く', async () => {
    vi.setSystemTime(new Date('2026-11-30T14:00:00Z')); // JST 11/30 23:00
    renderWith(<CancelCandidatesButton />);
    await waitFor(() =>
      expect(candidateCalls().map((u) => u.searchParams.get('month'))).toContain('2026-11'),
    );
    vi.setSystemTime(new Date('2026-11-30T15:30:00Z')); // JST 12/1 0:30
    fireEvent.click(screen.getByTestId('cancel-candidates-button'));
    expect(await screen.findByTestId('cancel-month')).toHaveTextContent('2026年12月');
    expect(screen.getByRole('button', { name: '次の月' })).toBeDisabled();
  });

  it('画面に戻ると今月を読み直す', async () => {
    vi.setSystemTime(new Date('2026-11-30T14:00:00Z'));
    renderWith(<CancelCandidatesButton />);
    await waitFor(() => expect(candidateCalls().length).toBeGreaterThanOrEqual(2));
    vi.setSystemTime(new Date('2026-11-30T15:30:00Z'));
    fireEvent.focus(window);
    await waitFor(() =>
      expect(candidateCalls().map((u) => u.searchParams.get('month'))).toContain('2026-12'),
    );
  });
});

describe('職員ごとのキャンセル', () => {
  const S1 = RATES.staff[0]!;
  const S2 = RATES.staff[1]!;

  it('カードの 1 行: 件数と率と内訳・0 件・元の予定が無いときは「—」', () => {
    expect(cancelLineText({ ...S1, office_cancels: 1, total_cancels: 3, rate_total: 0.075 })).toBe(
      'キャンセル 3 件（7.5%）・患者様 2・事業所 1',
    );
    expect(cancelLineText({ ...S1, patient_cancels: 0, total_cancels: 0, rate_total: 0 })).toBe(
      'キャンセル 0 件',
    );
    expect(cancelLineText(S2)).toBe('キャンセル —');
    expect(cancelLineText(undefined)).toBe('キャンセル —');
    expect(fmtCountRate(3, 0.075)).toBe('3 件（7.5%）');
  });

  it('カードの 1 行は月を添え、数えた週と集計中の週は押さえ字 (title) に入れる', () => {
    render(<StaffCancelLine row={S1} rates={RATES} />);
    const line = screen.getByTestId('perf-cancel-line');
    expect(line).toHaveTextContent('12月キャンセル 2 件（5.0%）・患者様 2・事業所 0');
    expect(line).toHaveAttribute(
      'title',
      '2026年12月・元の予定 40 件のうち。12/14 の週から数えています・集計中：12/28 の週（週が終わった次の日に数えます）',
    );
  });

  it('数えた週の書き方: まだ無い・控えが無い・集計中が無い', () => {
    expect(
      cancelCoverageText({
        ...RATES,
        weeks_covered: [],
        weeks_pending: ['2026-12-21', '2026-12-14'],
      }),
    ).toBe('この月はまだ数えていません・集計中：12/14・12/21 の週（週が終わった次の日に数えます）');
    expect(cancelCoverageText({ ...RATES, weeks_covered: [], weeks_pending: [] })).toBe(
      'この月は元の予定の控えがないため、まだ数えていません',
    );
    expect(cancelCoverageText({ ...RATES, weeks_pending: [] })).toBe('12/14 の週から数えています');
  });

  it('1 人を深く見る画面: 件数・率・未判定と患者様ごとの内訳を出す', async () => {
    renderWith(<Panel />);
    const summary = await screen.findByTestId('perf-cancel-summary');
    expect(summary).toHaveTextContent(
      '元の予定 40 件・キャンセル 2 件（5.0%）（患者様の都合 2 件（5.0%）・事業所の都合 0 件（0.0%））・未判定 1 件',
    );
    expect(screen.getByTestId('perf-cancel-coverage')).toHaveTextContent(
      '12/14 の週から数えています',
    );
    const table = await screen.findByTestId('cancel-rate-detail');
    expect(table).toHaveTextContent('山田 一郎 様4 件2 件0 件2 件');
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).includes('/cancel-rates/s-1?month=2026-12')),
    ).toBe(true);
  });

  it('元の予定が無い職員は、数えられる予定が無いと出す', async () => {
    renderWith(<Panel staffId="s-2" />);
    expect(await screen.findByTestId('perf-cancel-summary')).toHaveTextContent(
      'この月に数えられる元の予定はありません',
    );
  });
});
