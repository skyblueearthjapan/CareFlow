/**
 * 取り込みの後: カイポケで実績だけ時刻が変わっている訪問 (設計
 * docs/plans/inbound-actual-gap-design-2026-12-07.md §3-2・§4)。
 *
 *   - ずれがあるときだけ黄色の枠を出す (件数は見出しに)
 *   - 0 件なら出さない／読めなかったら「見ていません」
 *   - ［実績に合わせる］は 1 件・［N 件とも］は確かめの窓のあとで全部を送る
 *   - ［予定のままにする］はその行を外し、API は呼ばない
 *   - 前の画面・新しい画面とも InboundControls の取り込みの後に出る
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const checkMutateAsync = vi.fn();
const alignMutateAsync = vi.fn();
const applySmartMutateAsync = vi.fn();
const smartPreviewMutateAsync = vi.fn();
const idleQuery = { data: undefined, isLoading: false, isError: false, isSuccess: true };
const idleMutation = { mutateAsync: vi.fn(), mutate: vi.fn(), isPending: false, isError: false };

vi.mock('@/lib/queries/integrations', () => ({
  useCheckActualGaps: () => ({ ...idleMutation, mutateAsync: checkMutateAsync }),
  useAlignActualGaps: () => ({ ...idleMutation, mutateAsync: alignMutateAsync }),
  useInboundEligibility: () => ({ ...idleQuery, data: { eligible: true } }),
  useInboundSnapshots: () => ({ ...idleQuery, data: { snapshots: [] } }),
  useKaipokeJobs: () => ({ ...idleQuery, data: { items: [], total: 0, limit: 50, offset: 0 } }),
  useRestoreInboundSnapshot: () => ({ ...idleMutation }),
  useActiveSmartInboundPreview: () => ({ ...idleQuery, data: null }),
  useSmartInboundPreview: () => ({
    ...idleMutation,
    mutateAsync: smartPreviewMutateAsync,
    error: null,
  }),
  useApplySmartInbound: () => ({
    ...idleMutation,
    mutateAsync: applySmartMutateAsync,
    error: null,
  }),
  useEventsInboundPreview: () => ({
    ...idleMutation,
    mutateAsync: vi.fn().mockRejectedValue(new Error('no events')),
    error: null,
  }),
  useApplyEventsInbound: () => ({ ...idleMutation, error: null }),
  useCorrectionItems: () => ({ ...idleQuery, data: { items: [] } }),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

import { ActualGapPanel } from '../_components/ActualGapPanel';
import { InboundControls } from '../_components/InboundControls';
import { useInbound } from '../_components/useInbound';

const WEEK = '2026-12-07';

function gap(id: string, patient: string, planStart: string, actualStart: string) {
  return {
    visitId: id,
    visitDate: WEEK,
    patientName: patient,
    staffName: '本名 さくら',
    planStart,
    planEnd: '17:10',
    actualStart,
    actualEnd: '16:05',
  };
}

function result(gaps: ReturnType<typeof gap>[], extra: Record<string, unknown> = {}) {
  return {
    weekStart: WEEK,
    checked: true,
    gaps,
    unmatched: 0,
    checkedIn: 0,
    alreadyAligned: 0,
    ...extra,
  };
}

function Panel() {
  const [kept, setKept] = React.useState<ReadonlySet<string>>(() => new Set());
  return (
    <ActualGapPanel
      weekStart={WEEK}
      kept={kept}
      onKeep={(k) => setKept((p) => new Set(p).add(k))}
    />
  );
}

beforeEach(() => {
  checkMutateAsync.mockReset();
  alignMutateAsync.mockReset();
  applySmartMutateAsync.mockReset();
  smartPreviewMutateAsync.mockReset();
});

describe('ActualGapPanel', () => {
  it('ずれがあれば件数つきの黄色の枠を出し、予定と実績の時刻を並べる', async () => {
    checkMutateAsync.mockResolvedValue(
      result([gap('v1', '加藤 花子', '16:35', '15:30'), gap('v2', '並木 太郎', '10:00', '10:30')]),
    );
    render(<Panel />);
    expect(await screen.findByTestId('actual-gap-panel')).toBeInTheDocument();
    expect(checkMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK });
    expect(screen.getByTestId('actual-gap-title')).toHaveTextContent(
      'カイポケで実績だけ時刻が変わっている訪問が 2 件あります',
    );
    const rows = screen.getAllByTestId('actual-gap-row');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('加藤 花子様');
    expect(rows[0]).toHaveTextContent('本名 さくらさん');
    expect(rows[0]).toHaveTextContent('予定 16:35〜17:10 → 実績 15:30〜16:05');
    // 文言は「合わせる」。「直す／修正」は使わない。
    const panel = screen.getByTestId('actual-gap-panel');
    expect(panel.textContent).not.toMatch(/直す|修正/);
    expect(panel).toHaveTextContent(
      '訪問の前に時刻が変わったときは、カイポケの予定の行を変えてください。',
    );
  });

  it('0 件なら枠を出さない', async () => {
    checkMutateAsync.mockResolvedValue(result([]));
    render(<Panel />);
    await waitFor(() => expect(checkMutateAsync).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByTestId('actual-gap-loading')).toBeNull());
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
  });

  it('実績を読めなかったときは「見ていません」を出す', async () => {
    checkMutateAsync.mockResolvedValue(
      result([], { checked: false, message: '実績を読めなかったので、ずれは見ていません' }),
    );
    render(<Panel />);
    expect(await screen.findByTestId('actual-gap-not-checked')).toHaveTextContent(
      '実績を読めなかったので、ずれは見ていません',
    );
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
  });

  it('［実績に合わせる］はその 1 件を送り、合わせた後に一覧を出し直す', async () => {
    checkMutateAsync
      .mockResolvedValueOnce(
        result([
          gap('v1', '加藤 花子', '16:35', '15:30'),
          gap('v2', '並木 太郎', '10:00', '10:30'),
        ]),
      )
      .mockResolvedValueOnce(result([gap('v2', '並木 太郎', '10:00', '10:30')]));
    alignMutateAsync.mockResolvedValue({ aligned: ['v1'], skipped: [], overlaps: [] });
    const user = userEvent.setup();
    render(<Panel />);
    const rows = await screen.findAllByTestId('actual-gap-row');
    await user.click(within(rows[0]!).getByTestId('actual-gap-align'));
    expect(alignMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK, visitIds: ['v1'] });
    await waitFor(() =>
      expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true }),
    );
    await waitFor(() => expect(screen.getAllByTestId('actual-gap-row')).toHaveLength(1));
    expect(screen.getByTestId('actual-gap-row')).toHaveTextContent('並木 太郎様');
  });

  it('合わせなかった行は出し直した一覧に合わせ、理由ごとに知らせる', async () => {
    const { toast } = await import('sonner');
    vi.mocked(toast.warning).mockClear();
    checkMutateAsync
      .mockResolvedValueOnce(
        result([
          gap('v1', '加藤 花子', '16:35', '15:30'),
          gap('v2', '並木 太郎', '10:00', '10:30'),
          gap('v3', '小俣 一郎', '11:00', '11:30'),
        ]),
      )
      // 出し直し: v2 はもうずれていない・v3 は予定でない (どちらも一覧から消える)
      .mockResolvedValueOnce(result([], { alreadyAligned: 1 }));
    alignMutateAsync.mockResolvedValue({
      aligned: ['v1'],
      skipped: [
        { visitId: 'v2', reason: 'no_longer_gap' },
        { visitId: 'v3', reason: 'not_planned' },
      ],
      overlaps: [],
    });
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const user = userEvent.setup();
    render(<Panel />);
    await user.click(await screen.findByTestId('actual-gap-align-all'));
    await waitFor(() => expect(screen.queryByTestId('actual-gap-panel')).toBeNull());
    expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true });
    expect(toast.warning).toHaveBeenCalledWith('1 件は、もうずれていないため合わせていません');
    expect(toast.warning).toHaveBeenCalledWith(
      '1 件は、予定の状態ではない（済み・取消など）ため合わせていません',
    );
    confirmSpy.mockRestore();
  });

  it('［N 件とも実績に合わせる］は確かめの窓のあとで全部を送り、重なりを知らせる', async () => {
    checkMutateAsync
      .mockResolvedValueOnce(
        result([
          gap('v1', '加藤 花子', '16:35', '15:30'),
          gap('v2', '並木 太郎', '10:00', '10:30'),
        ]),
      )
      .mockResolvedValueOnce(result([], { alreadyAligned: 2 }));
    alignMutateAsync.mockResolvedValue({
      aligned: ['v1', 'v2'],
      skipped: [],
      overlaps: [
        {
          visitId: 'v1',
          staffName: '本名 さくら',
          otherPatientName: '並木 太郎',
          otherStart: '15:45',
          otherEnd: '16:20',
        },
      ],
    });
    const confirmSpy = vi.spyOn(window, 'confirm');
    const user = userEvent.setup();
    render(<Panel />);
    const all = await screen.findByTestId('actual-gap-align-all');
    expect(all).toHaveTextContent('2 件とも実績に合わせる');

    confirmSpy.mockReturnValueOnce(false);
    await user.click(all);
    expect(alignMutateAsync).not.toHaveBeenCalled();

    confirmSpy.mockReturnValueOnce(true);
    await user.click(all);
    expect(alignMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK, visitIds: ['v1', 'v2'] });
    expect(await screen.findByTestId('actual-gap-overlaps')).toHaveTextContent(
      '本名 さくらさんの 並木 太郎様 15:45〜16:20',
    );
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
    confirmSpy.mockRestore();
  });

  it('［予定のままにする］はその行を外し、API は呼ばない', async () => {
    checkMutateAsync.mockResolvedValue(
      result([gap('v1', '加藤 花子', '16:35', '15:30'), gap('v2', '並木 太郎', '10:00', '10:30')]),
    );
    const user = userEvent.setup();
    render(<Panel />);
    const rows = await screen.findAllByTestId('actual-gap-row');
    await user.click(within(rows[0]!).getByTestId('actual-gap-keep'));
    expect(screen.getAllByTestId('actual-gap-row')).toHaveLength(1);
    expect(screen.getByTestId('actual-gap-title')).toHaveTextContent('1 件あります');
    expect(alignMutateAsync).not.toHaveBeenCalled();
  });

  it('合わせられなかった (打刻済みの 409) ときは、置いてある写しから一覧を出し直す', async () => {
    checkMutateAsync
      .mockResolvedValueOnce(result([gap('v1', '加藤 花子', '16:35', '15:30')]))
      .mockResolvedValueOnce(result([], { checkedIn: 1 }));
    alignMutateAsync.mockRejectedValue(new Error('409'));
    const user = userEvent.setup();
    render(<Panel />);
    await user.click(await screen.findByTestId('actual-gap-align'));
    await waitFor(() =>
      expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true }),
    );
    await waitFor(() => expect(screen.queryByTestId('actual-gap-panel')).toBeNull());
  });
});

describe('InboundControls — 取り込みの後にずれを確かめる', () => {
  function Harness() {
    const vm = useInbound({ busy: false, credentialsConfigured: true });
    return <InboundControls vm={vm} typeCount={false} />;
  }

  it('今週の訪問を取り込んだら、その週のずれを確かめて枠を出す', async () => {
    const monday = (() => {
      const x = new Date();
      const day = x.getDay();
      x.setDate(x.getDate() + (day === 0 ? -6 : 1 - day));
      return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(
        x.getDate(),
      ).padStart(2, '0')}`;
    })();
    smartPreviewMutateAsync.mockResolvedValue({
      weekStart: monday,
      weekEnd: monday,
      protectedDays: [],
      replaceDays: [monday],
      sheetId: null,
      diffSummary: {},
      replace: null,
    });
    applySmartMutateAsync.mockResolvedValue({
      weekStart: monday,
      protectedDays: [],
      replaceDays: [monday],
      dryRun: false,
      diff: null,
      replace: null,
      feasibility: null,
    });
    checkMutateAsync.mockResolvedValue(result([gap('v1', '加藤 花子', '16:35', '15:30')]));
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
    await user.click(screen.getByRole('button', { name: /（訪問＋イベント）/ }));
    await waitFor(() => expect(screen.getByTestId('smart-apply-button')).toBeInTheDocument());
    await user.click(screen.getByTestId('smart-apply-button'));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: /取り込む/ }));
    expect(await screen.findByTestId('actual-gap-panel')).toBeInTheDocument();
    expect(checkMutateAsync).toHaveBeenCalledWith({ weekStart: monday });
  });
});
