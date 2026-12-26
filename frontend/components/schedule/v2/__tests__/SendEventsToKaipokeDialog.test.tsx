/**
 * SendEventsToKaipokeDialog — 「カイポケから消す」の段 (kaipoke-event-delete-design-2026-12-06 §3-3)。
 *
 * 縛る挙動:
 *   1. 消す行が出る。初めは選ばない。選ぶと deleteIds で送る (items とは別)
 *   2. 1 回 3 件まで (4 件目は選べない)・3 件選ぶと「次の回に」と出す
 *   3. 過ぎた日の行も選べて「過ぎた日の予定です」と添える (PO 12/6)。送っている途中の行は選べない
 *   4. 前に送れなかった理由 (lastReasonLabel) を出す
 *   5. 取りやめると行が消え、取りやめの API を呼ぶ (ボタンの読み上げ名は行ごと)
 *   6. 結果: 消せた・返りが無い (まだ消せていない) を言い分ける
 *   7. 月をまとめて送っている間は送るボタンを押せない
 *   9. 送っている途中のため送らなかった控えがあれば、送った後に件数と「もう一度」を出す
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { toast } from '@/components/ui/sonner';

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver ??= ResizeObserverStub;

const { mockPreview, mockSend, mockWithdraw, monthSend } = vi.hoisted(() => ({
  mockPreview: vi.fn(),
  mockSend: vi.fn(),
  mockWithdraw: vi.fn(),
  monthSend: { state: null as string | null, month: '2026-12', asked: [] as (string | null)[] },
}));

// BE の active は聞いた月に限らず、いま動いている 1 回 (どの月でも 1 本だけ)。
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthSend: (month: string | null) => {
    monthSend.asked.push(month);
    return {
      data: {
        active: monthSend.state ? { state: monthSend.state, month: monthSend.month } : null,
      },
    };
  },
}));

vi.mock('@/components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock('@/lib/queries/integrations', () => ({
  useEventsOutboundPreview: () => ({ mutateAsync: mockPreview, isPending: false }),
  useSendEventsOutbound: () => ({ mutateAsync: mockSend, isPending: false }),
  useWithdrawKaipokeDelete: () => ({ mutateAsync: mockWithdraw, isPending: false }),
}));

import { SendEventsToKaipokeDialog } from '../SendEventsToKaipokeDialog';

const STAFF = '11111111-1111-1111-1111-111111111111';

function del(n: number, over: Record<string, unknown> = {}) {
  return {
    deleteId: `00000000-0000-0000-0000-00000000000${n}`,
    staffId: STAFF,
    staffName: '消す 花子',
    externalId: `555:4601519:2026-12-0${n + 7}`,
    date: `2026-12-0${n + 7}`,
    start: '09:00',
    end: '09:30',
    title: `朝会${n}`,
    status: 'pending',
    sendable: true,
    reason: null,
    lastReason: null,
    lastReasonLabel: null,
    ...over,
  };
}

function previewWith(deletes: ReturnType<typeof del>[]) {
  return {
    weekStart: '2026-12-07',
    weekEnd: '2026-12-12',
    items: [],
    sendableCount: 0,
    deletes,
    deleteSendableCount: deletes.filter((d) => d.sendable).length,
    maxDeletesPerSend: 3,
  };
}

function renderDialog() {
  return render(<SendEventsToKaipokeDialog open onClose={vi.fn()} weekStartIso="2026-12-07" />);
}

describe('SendEventsToKaipokeDialog — カイポケから消す', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    monthSend.state = null;
    monthSend.month = '2026-12';
    monthSend.asked = [];
  });

  it('1. 消す行は初めは選ばず、選ぶと deleteIds で送る', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1), del(2)]));
    mockSend.mockResolvedValue({
      status: 'completed',
      summary: { promoted: 0, deduped: 0, failed: 0, deleted: 1, delete_not_returned: 0 },
      results: [],
      deleteResults: [{ deleteId: del(1).deleteId, outcome: 'deleted', reason: 'deleted' }],
    });
    renderDialog();

    const section = await screen.findByTestId('send-events-deletes');
    expect(within(section).getByText('朝会1')).toBeInTheDocument();
    const execute = screen.getByTestId('send-events-execute');
    expect(execute).toBeDisabled();

    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    expect(execute).toHaveTextContent('追加 0件・消す 1件');
    fireEvent.click(execute);

    await waitFor(() => expect(mockSend).toHaveBeenCalled());
    expect(mockSend.mock.calls[0][0]).toEqual({
      weekStart: '2026-12-07',
      eventIds: [],
      deleteIds: [del(1).deleteId],
    });
    const results = await screen.findByTestId('send-events-delete-results');
    expect(results).toHaveTextContent('カイポケから消しました');
  });

  it('2. 1 回 3 件まで (4 件目は選べない)', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1), del(2), del(3), del(4)]));
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    for (const n of [1, 2, 3])
      fireEvent.click(within(section).getByRole('checkbox', { name: new RegExp(`朝会${n}`) }));
    expect(within(section).getByRole('checkbox', { name: /朝会4/ })).toBeDisabled();
    expect(screen.getByTestId('send-events-execute')).toHaveTextContent('消す 3件');
    expect(screen.getByTestId('send-events-delete-limit')).toHaveTextContent(
      '3 件まで選べます。ほかは次の回に送ってください',
    );
  });

  it('2b. 3 件に届くまでは「次の回に」を出さない', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1), del(2), del(3)]));
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    expect(screen.queryByTestId('send-events-delete-limit')).toBeNull();
  });

  it('3. 過ぎた日も選べて一言を添える・送っている途中は選べない / 4. 前の理由を出す', async () => {
    mockPreview.mockResolvedValue(
      previewWith([
        del(1, {
          sendable: false,
          reason: 'いまカイポケへ送っている途中です。終わるまでお待ちください',
        }),
        del(3, { note: '過ぎた日の予定です' }),
        del(2, {
          status: 'failed',
          lastReason: 'shared_detail',
          lastReasonLabel:
            '続いた日（2 日以上）のイベントのため送っていません。カイポケで消してください',
        }),
      ]),
    );
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    expect(section).toHaveTextContent('送っている途中です');
    expect(within(section).queryByRole('checkbox', { name: /朝会1/ })).toBeNull();
    // 過ぎた日の行は選べる
    const past = within(section).getByRole('checkbox', { name: /朝会3/ });
    expect(past.closest('li')).toHaveTextContent('過ぎた日の予定です');
    fireEvent.click(past);
    expect(screen.getByTestId('send-events-execute')).toHaveTextContent('消す 1件');
    expect(section).toHaveTextContent('前に送ったとき: 続いた日（2 日以上）のイベント');
  });

  it('5. 取りやめると API を呼び、行が消える', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    mockWithdraw.mockResolvedValue(undefined);
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(
      within(section).getByRole('button', { name: '12/8（火） 朝会1（消す 花子）を取りやめる' }),
    );
    await waitFor(() => expect(mockWithdraw).toHaveBeenCalledWith(del(1).deleteId));
    await waitFor(() => expect(screen.queryByTestId('send-events-deletes')).toBeNull());
  });

  it('6. 削除の返りが無いときは「まだ消せていません」と出す (送れたことにしない)', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    mockSend.mockResolvedValue({
      status: 'completed',
      summary: { promoted: 0, deduped: 0, failed: 0, deleted: 0, delete_not_returned: 1 },
      results: [],
      deleteResults: [
        {
          deleteId: del(1).deleteId,
          outcome: 'not_returned',
          reason: 'no_delete_result',
          reasonLabel:
            '削除の結果が返りませんでした。消せていない扱いにし、次の［カイポケへ送る］にまた出します',
        },
      ],
    });
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    fireEvent.click(screen.getByTestId('send-events-execute'));
    const results = await screen.findByTestId('send-events-delete-results');
    expect(results).toHaveTextContent('まだ消せていません');
    expect(results).toHaveTextContent('消せていない扱い');
    expect(results).not.toHaveTextContent('カイポケから消しました');
  });

  it('6-2. 途中で止まったときは理由を出し、済んだ削除の結果も残す', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    mockSend.mockResolvedValue({
      status: 'completed',
      error: 'カイポケの確認画面が出ました',
      summary: { promoted: 0, deduped: 0, failed: 0, deleted: 1 },
      results: [],
      deleteResults: [{ deleteId: del(1).deleteId, outcome: 'deleted' }],
    });
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    fireEvent.click(screen.getByTestId('send-events-execute'));
    expect(await screen.findByTestId('send-events-delete-results')).toHaveTextContent(
      'カイポケから消しました',
    );
    expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining('途中で止まりました'), {
      description: 'カイポケの確認画面が出ました',
    });
  });

  it('7. 月をまとめて送っている間は送るボタンを押せない', async () => {
    monthSend.state = 'running';
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    expect(screen.getByTestId('send-events-execute')).toBeDisabled();
    expect(screen.getByTestId('send-events-month-sending')).toHaveTextContent(
      '月の予定をまとめてカイポケへ送っています',
    );
    fireEvent.click(screen.getByTestId('send-events-execute'));
    expect(mockSend).not.toHaveBeenCalled();
  });

  it('8. 月をまたぐ週は、翌月をまとめて送っている間も送るボタンを押せない', async () => {
    monthSend.state = 'running';
    monthSend.month = '2027-01';
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    render(<SendEventsToKaipokeDialog open onClose={vi.fn()} weekStartIso="2026-12-28" />);
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    expect(monthSend.asked).toContain('2026-12');
    expect(screen.getByTestId('send-events-execute')).toBeDisabled();
    expect(screen.getByTestId('send-events-month-sending')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('send-events-execute'));
    expect(mockSend).not.toHaveBeenCalled();
  });

  // 件数は backend の返り (deleteSkippedRunning) から出す。画面では送っている途中の控えを
  // 選べないため、この画面を開いた後に別の画面が送り始めたときだけ起きる。
  it('9. 送っている途中で送らなかった控えの件数 (backend の返り) を、送った後に出す', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1), del(2)]));
    mockSend.mockResolvedValue({
      status: 'completed',
      summary: { promoted: 0, deduped: 0, failed: 0, deleted: 1, delete_not_returned: 0 },
      results: [],
      deleteResults: [{ deleteId: del(2).deleteId, outcome: 'deleted', reason: 'deleted' }],
      deleteSkippedRunning: 1,
    });
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会2/ }));
    fireEvent.click(screen.getByTestId('send-events-execute'));
    const note = await screen.findByTestId('send-events-delete-skipped-running');
    expect(note).toHaveTextContent(
      '消す予定 1 件は送っている途中のため、今回は送りませんでした。終わってから、もう一度送ってください。',
    );
  });

  it('9b. 送らなかった控えが無ければ、その一言は出さない', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    mockSend.mockResolvedValue({
      status: 'completed',
      summary: { promoted: 0, deduped: 0, failed: 0, deleted: 1, delete_not_returned: 0 },
      results: [],
      deleteResults: [{ deleteId: del(1).deleteId, outcome: 'deleted', reason: 'deleted' }],
      deleteSkippedRunning: 0,
    });
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('checkbox', { name: /朝会1/ }));
    fireEvent.click(screen.getByTestId('send-events-execute'));
    await screen.findByTestId('send-events-delete-results');
    expect(screen.queryByTestId('send-events-delete-skipped-running')).toBeNull();
  });
});
