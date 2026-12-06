/**
 * SendEventsToKaipokeDialog — 「カイポケから消す」の段 (kaipoke-event-delete-design-2026-12-06 §3-3)。
 *
 * 縛る挙動:
 *   1. 消す行が出る。初めは選ばない。選ぶと deleteIds で送る (items とは別)
 *   2. 1 回 3 件まで (4 件目は選べない)
 *   3. 今日より前の行は選べず「カイポケで消してください」を出す
 *   4. 前に送れなかった理由 (lastReasonLabel) を出す
 *   5. 取りやめると行が消え、取りやめの API を呼ぶ
 *   6. 結果: 消せた・返りが無い (まだ消せていない) を言い分ける
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver ??= ResizeObserverStub;

const { mockPreview, mockSend, mockWithdraw } = vi.hoisted(() => ({
  mockPreview: vi.fn(),
  mockSend: vi.fn(),
  mockWithdraw: vi.fn(),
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

    fireEvent.click(within(section).getByLabelText(/朝会1/));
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
      fireEvent.click(within(section).getByLabelText(new RegExp(`朝会${n}`)));
    const fourth = within(section).getByLabelText(/朝会4/);
    expect(fourth.closest('li')?.querySelector('button[role="checkbox"]')).toBeDisabled();
    expect(screen.getByTestId('send-events-execute')).toHaveTextContent('消す 3件');
  });

  it('3. 今日より前は選べず「カイポケで消してください」と出す / 4. 前の理由を出す', async () => {
    mockPreview.mockResolvedValue(
      previewWith([
        del(1, {
          sendable: false,
          reason: 'カイポケで消してください（今日より前の日は送りません）',
        }),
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
    expect(section).toHaveTextContent('カイポケで消してください（今日より前の日は送りません）');
    expect(within(section).queryByLabelText(/朝会1/)).toBeNull();
    expect(section).toHaveTextContent('前に送ったとき: 続いた日（2 日以上）のイベント');
  });

  it('5. 取りやめると API を呼び、行が消える', async () => {
    mockPreview.mockResolvedValue(previewWith([del(1)]));
    mockWithdraw.mockResolvedValue(undefined);
    renderDialog();
    const section = await screen.findByTestId('send-events-deletes');
    fireEvent.click(within(section).getByRole('button', { name: '取りやめる' }));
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
    fireEvent.click(within(section).getByLabelText(/朝会1/));
    fireEvent.click(screen.getByTestId('send-events-execute'));
    const results = await screen.findByTestId('send-events-delete-results');
    expect(results).toHaveTextContent('まだ消せていません');
    expect(results).toHaveTextContent('消せていない扱い');
    expect(results).not.toHaveTextContent('カイポケから消しました');
  });
});
