/**
 * 保存した CSV からの取り込みと、連携が止まっているときのボタン
 * (kaipoke-human-check-design-2026-12-26 段階 1・2)。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  csv: vi.fn(),
  smart: vi.fn(),
  events: vi.fn(),
  apply: vi.fn(),
  applyEvents: vi.fn(),
  gaps: vi.fn(),
  active: null as unknown,
  csvError: null as Error | null,
}));
const idle = { mutate: vi.fn(), isPending: false, isError: false, error: null, reset: vi.fn() };

vi.mock('@/lib/queries/integrations', () => ({
  useInboundEligibility: () => ({ data: { eligible: true } }),
  useInboundSnapshots: () => ({ data: { snapshots: [] } }),
  useKaipokeJobs: () => ({ data: { items: [] } }),
  useRestoreInboundSnapshot: () => ({ ...idle, mutateAsync: vi.fn() }),
  useActiveSmartInboundPreview: () => ({ data: m.active }),
  useSmartInboundPreview: () => ({ ...idle, mutateAsync: m.smart }),
  useApplySmartInbound: () => ({ ...idle, mutateAsync: m.apply }),
  useEventsInboundPreview: () => ({ ...idle, mutateAsync: m.events }),
  useApplyEventsInbound: () => ({ ...idle, mutateAsync: m.applyEvents }),
  useCorrectionItems: () => ({ data: { items: [] } }),
}));
vi.mock('@/lib/queries/kaipokeHumanCheck', () => ({
  useManualCsvPreview: () => ({
    ...idle,
    mutateAsync: m.csv,
    isError: m.csvError !== null,
    error: m.csvError,
  }),
  useClearHumanCheck: () => idle,
}));
vi.mock('../_components/ActualGapPanel', () => ({
  ActualGapPanel: () => {
    m.gaps();
    return null;
  },
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

import { KaipokeBlockedProvider } from '@/components/integrations/KaipokeHumanCheck';
import { ApiError } from '@/lib/api-client';

import { InboundControls } from '../_components/InboundControls';
import { weekMonths } from '../_components/ManualCsvSection';
import { fmtLocalDate, useInbound } from '../_components/useInbound';

const monday = (() => {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  return d;
})();
const WEEK = fmtLocalDate(monday);
const MONTHS = weekMonths(monday);
const JOB = '11111111-1111-4111-8111-111111111111';

function status(warnings: { key: string; message: string }[] = []) {
  return {
    jobId: JOB,
    weekStart: WEEK,
    status: 'completed',
    completedAt: '2026-12-26T01:00:00Z',
    preview: {
      weekStart: WEEK,
      weekEnd: WEEK,
      protectedDays: [],
      replaceDays: [WEEK],
      sheetId: null,
      diffSummary: {},
      replace: null,
      manualCsv: {
        previewJobId: JOB,
        months: MONTHS.map((month) => ({ month, rows: 40 })),
        weekRows: 12,
        warnings,
      },
    },
  };
}

function Harness() {
  const vm = useInbound({ busy: false });
  return <InboundControls vm={vm} typeCount={false} />;
}
const show = (blocked: boolean) =>
  render(
    <KaipokeBlockedProvider value={blocked}>
      <Harness />
    </KaipokeBlockedProvider>,
  );

async function readFiles(user: ReturnType<typeof userEvent.setup>) {
  for (const month of MONTHS) {
    expect(screen.getByTestId('manual-csv-read')).toBeDisabled();
    await user.upload(
      screen.getByTestId(`manual-csv-file-${month}`),
      new File(['x'], `${month}.csv`, { type: 'text/csv' }),
    );
  }
  await user.click(screen.getByTestId('manual-csv-read'));
}

beforeEach(() => {
  vi.clearAllMocks();
  m.active = null;
  m.csvError = null;
  m.csv.mockResolvedValue(status());
  m.apply.mockResolvedValue({ diff: null, replace: null });
});

describe('保存した CSV からの取り込み', () => {
  it('週がかかる月を月〜日で数える (月またぎは 2 つ・年またぎも)', () => {
    expect(weekMonths(new Date(2026, 9, 26))).toEqual(['2026-10', '2026-11']);
    expect(weekMonths(new Date(2026, 11, 28))).toEqual(['2026-12', '2027-01']);
    expect(weekMonths(new Date(2026, 6, 6))).toEqual(['2026-07']);
  });

  it('ふだんは畳んであり、カイポケを読むボタンを押せる', () => {
    show(false);
    expect(screen.queryByTestId('manual-csv-read')).toBeNull();
    expect(screen.getByRole('button', { name: /^カイポケを読んで確かめる/ })).toBeEnabled();
  });

  it('止まっている間はカイポケを読めないが、CSV は読んで取り込める。カイポケは一度も呼ばない', async () => {
    const user = userEvent.setup();
    show(true);
    expect(screen.getByRole('button', { name: /^カイポケを読んで確かめる/ })).toBeDisabled();
    expect(screen.getByText(/イベントは含みません。/)).toBeInTheDocument();
    await readFiles(user);
    expect(m.csv).toHaveBeenCalledWith({
      weekStart: WEEK,
      files: MONTHS.map((month) => ({ month, file: expect.any(File) })),
    });
    expect(await screen.findByTestId('manual-csv-result')).toHaveTextContent('この週 12 件');
    await user.click(screen.getByTestId('smart-apply-button'));
    await user.click(screen.getByRole('button', { name: '取り込む' }));
    await waitFor(() =>
      expect(m.apply).toHaveBeenCalledWith({
        weekStart: WEEK,
        sheetId: null,
        dryRun: false,
        previewJobId: JOB,
        confirmShrink: false,
      }),
    );
    for (const fn of [m.smart, m.events, m.applyEvents, m.gaps]) expect(fn).not.toHaveBeenCalled();
  });

  it('予定が大きく減るときは、確かめた印を付けるまで取り込めない', async () => {
    const user = userEvent.setup();
    m.csv.mockResolvedValue(
      status([{ key: 'rakusuke:total', message: '40 件が 12 件に減ります' }]),
    );
    show(true);
    await readFiles(user);
    expect(await screen.findByTestId('manual-csv-shrink')).toHaveTextContent('40 件が 12 件に');
    await user.click(screen.getByTestId('smart-apply-button'));
    const go = screen.getByRole('button', { name: '取り込む' });
    expect(go).toBeDisabled();
    await user.click(screen.getByTestId('manual-csv-shrink-check'));
    await user.click(go);
    await waitFor(() =>
      expect(m.apply).toHaveBeenCalledWith(expect.objectContaining({ confirmShrink: true })),
    );
  });

  it('合わない CSV は、サーバーの理由を出す', () => {
    m.csvError = new ApiError('API 422', 422, { detail: '2026年11月の CSV が足りません' });
    show(true);
    expect(screen.getByTestId('manual-csv-error')).toHaveTextContent(
      '2026年11月の CSV が足りません',
    );
  });

  it('画面へ戻って CSV の結果を出し直すときも、イベントを読みに行かない', async () => {
    m.active = status();
    show(true);
    expect(await screen.findByTestId('manual-csv-result')).toBeInTheDocument();
    expect(m.events).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'もう一度読む' })).toBeNull();
  });
});
