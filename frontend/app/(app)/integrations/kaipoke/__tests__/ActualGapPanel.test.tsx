/**
 * 取り込みの後: カイポケで実績だけ時刻が変わっている訪問 (設計
 * docs/plans/inbound-actual-gap-design-2026-12-07.md §3-2・§4)。
 *
 *   - ずれがあるときだけ黄色の枠を出す (件数は見出しに)
 *   - 0 件なら出さない／読めなかったら「見ていません」
 *   - ［実績に合わせる］は 1 件・［N 件とも］は確かめの窓のあとで全部を送る
 *   - ［予定のままにする］は keep-plan の API で覚え、その行を外して「聞いていません」の数を出す
 *   - 前に実績に合わせた分を確かめでもう一度合わせたら、その旨と打刻で飛ばした分を知らせる
 *   - 前の画面・新しい画面とも InboundControls の取り込みの後に出る
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const checkMutateAsync = vi.fn();
const alignMutateAsync = vi.fn();
const keepPlanMutateAsync = vi.fn();
const applySmartMutateAsync = vi.fn();
const smartPreviewMutateAsync = vi.fn();
const idleQuery = { data: undefined, isLoading: false, isError: false, isSuccess: true };
const idleMutation = { mutateAsync: vi.fn(), mutate: vi.fn(), isPending: false, isError: false };

vi.mock('@/lib/queries/integrations', () => ({
  useCheckActualGaps: () => ({ ...idleMutation, mutateAsync: checkMutateAsync }),
  useAlignActualGaps: () => ({ ...idleMutation, mutateAsync: alignMutateAsync }),
  useKeepPlanActualGaps: () => ({ ...idleMutation, mutateAsync: keepPlanMutateAsync }),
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
    keptPlanCount: 0,
    reappliedCount: 0,
    reapplied: [],
    reapplySkipped: [],
    overlaps: [],
    ...extra,
  };
}

function Panel() {
  return <ActualGapPanel weekStart={WEEK} />;
}

beforeEach(() => {
  checkMutateAsync.mockReset();
  alignMutateAsync.mockReset();
  keepPlanMutateAsync.mockReset();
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

  it('［予定のままにする］は API で覚え、その行を外して「聞いていません」の数を出す', async () => {
    checkMutateAsync
      .mockResolvedValueOnce(
        result([
          gap('v1', '加藤 花子', '16:35', '15:30'),
          gap('v2', '並木 太郎', '10:00', '10:30'),
        ]),
      )
      .mockResolvedValueOnce(
        result([gap('v2', '並木 太郎', '10:00', '10:30')], { keptPlanCount: 1 }),
      );
    keepPlanMutateAsync.mockResolvedValue({ kept: ['v1'], skipped: [] });
    const user = userEvent.setup();
    render(<Panel />);
    const rows = await screen.findAllByTestId('actual-gap-row');
    await user.click(within(rows[0]!).getByTestId('actual-gap-keep'));
    expect(keepPlanMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK, visitIds: ['v1'] });
    await waitFor(() =>
      expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true }),
    );
    expect(screen.getAllByTestId('actual-gap-row')).toHaveLength(1);
    expect(screen.getByTestId('actual-gap-title')).toHaveTextContent('1 件あります');
    expect(screen.getByTestId('actual-gap-kept-plan')).toHaveTextContent(
      '予定のままにした 1 件は聞いていません',
    );
    expect(alignMutateAsync).not.toHaveBeenCalled();
  });

  it('［予定のままにする］が送れなかったときは行を残す', async () => {
    checkMutateAsync
      .mockResolvedValueOnce(result([gap('v1', '加藤 花子', '16:35', '15:30')]))
      .mockResolvedValueOnce(result([gap('v1', '加藤 花子', '16:35', '15:30')]));
    keepPlanMutateAsync.mockRejectedValue(new Error('500'));
    const user = userEvent.setup();
    render(<Panel />);
    await user.click(await screen.findByTestId('actual-gap-keep'));
    await waitFor(() =>
      expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true }),
    );
    expect(screen.getAllByTestId('actual-gap-row')).toHaveLength(1);
    expect(screen.queryByTestId('actual-gap-kept-plan')).toBeNull();
  });

  it('ずれが 0 件でも、予定のままにした数を出す', async () => {
    checkMutateAsync.mockResolvedValue(result([], { keptPlanCount: 2 }));
    render(<Panel />);
    expect(await screen.findByTestId('actual-gap-kept-plan')).toHaveTextContent(
      '予定のままにした 2 件は聞いていません',
    );
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
  });

  it('前に実績に合わせた分をもう一度合わせたら知らせ、打刻で飛ばした分と重なりも出す', async () => {
    checkMutateAsync.mockResolvedValue(
      result([], {
        reappliedCount: 1,
        reapplied: [gap('v1', '加藤 花子', '16:35', '15:30')],
        reapplySkipped: [{ ...gap('v2', '並木 太郎', '10:00', '10:30'), reason: 'checked_in' }],
        overlaps: [
          {
            visitId: 'v1',
            staffName: '本名 さくら',
            otherPatientName: '並木 太郎',
            otherStart: '15:45',
            otherEnd: '16:20',
          },
        ],
      }),
    );
    render(<Panel />);
    const re = await screen.findByTestId('actual-gap-reapplied');
    expect(re).toHaveTextContent('前に実績に合わせた 1 件を、もう一度実績の時刻にしました');
    expect(re).toHaveTextContent('加藤 花子様');
    expect(re).toHaveTextContent('予定 16:35〜17:10 → 実績 15:30〜16:05');
    expect(screen.getByTestId('actual-gap-reapply-skipped')).toHaveTextContent(
      '前に実績に合わせた 1 件は、打刻があるため、もう一度は合わせていません',
    );
    expect(screen.getByTestId('actual-gap-overlaps')).toHaveTextContent(
      '本名 さくらさんの 並木 太郎様 15:45〜16:20',
    );
    expect(screen.queryByTestId('actual-gap-panel')).toBeNull();
    expect(document.body.textContent).not.toMatch(/直す|修正/);
  });

  it('合わせ直さなかった分は、打刻以外の理由も理由ごとに知らせる', async () => {
    checkMutateAsync.mockResolvedValue(
      result([], {
        reapplySkipped: [
          { ...gap('v1', '加藤 花子', '16:35', '15:30'), reason: 'not_planned' },
          { ...gap('v2', '並木 太郎', '10:00', '10:30'), reason: 'no_longer_gap' },
          { ...gap('v3', '森 一郎', '11:00', '11:30'), reason: 'not_found' },
        ],
      }),
    );
    render(<Panel />);
    const box = await screen.findByTestId('actual-gap-reapply-skipped');
    expect(within(box).getByTestId('actual-gap-reapply-skipped-not_planned')).toHaveTextContent(
      '前に実績に合わせた 1 件は、予定の状態ではない（済み・取消など）ため、もう一度は合わせていません。',
    );
    expect(within(box).getByTestId('actual-gap-reapply-skipped-not_planned')).toHaveTextContent(
      '加藤 花子様',
    );
    expect(within(box).getByTestId('actual-gap-reapply-skipped-no_longer_gap')).toHaveTextContent(
      'もうずれていないため、もう一度は合わせていません',
    );
    expect(within(box).getByTestId('actual-gap-reapply-skipped-not_found')).toHaveTextContent(
      '訪問が見つからないため、もう一度は合わせていません',
    );
    expect(document.body.textContent).not.toMatch(/直す|修正/);
  });

  it('確かめで読めた月を、出し直し・合わせる・予定のままにするへ渡す', async () => {
    const months = ['2026-12'];
    checkMutateAsync
      .mockResolvedValueOnce(
        result(
          [gap('v1', '加藤 花子', '16:35', '15:30'), gap('v2', '並木 太郎', '10:00', '10:30')],
          { months },
        ),
      )
      .mockResolvedValue(result([gap('v2', '並木 太郎', '10:00', '10:30')], { months }));
    alignMutateAsync.mockResolvedValue({ aligned: ['v1'], skipped: [], overlaps: [] });
    keepPlanMutateAsync.mockResolvedValue({ kept: ['v2'], skipped: [] });
    const user = userEvent.setup();
    render(<Panel />);
    const rows = await screen.findAllByTestId('actual-gap-row');
    await user.click(within(rows[0]!).getByTestId('actual-gap-align'));
    expect(alignMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK, visitIds: ['v1'], months });
    await waitFor(() =>
      expect(checkMutateAsync).toHaveBeenLastCalledWith({ weekStart: WEEK, reload: true, months }),
    );
    await waitFor(() => expect(screen.getAllByTestId('actual-gap-row')).toHaveLength(1));
    await user.click(screen.getByTestId('actual-gap-keep'));
    expect(keepPlanMutateAsync).toHaveBeenCalledWith({ weekStart: WEEK, visitIds: ['v2'], months });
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
