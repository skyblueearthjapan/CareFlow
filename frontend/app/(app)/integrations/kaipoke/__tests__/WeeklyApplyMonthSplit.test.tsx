import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import type { CorrectionItem } from '@/lib/schemas/integration';

vi.mock('@/components/integrations/ReconcileReportButton', () => ({
  ReconcileReportButton: () => null,
}));
// ① 月の展開は自前で問い合わせる。ここでは ④ だけを見る。
const monthStatus = vi.hoisted(() => ({ months: [] as unknown[], asked: [] as string[][] }));
vi.mock('@/lib/queries/monthSend', () => ({
  useMonthStatus: (months: string[]) => {
    monthStatus.asked.push(months);
    return { data: { months: monthStatus.months } };
  },
}));
vi.mock('../_components/ExpandMonthPanel', () => ({
  ExpandMonthPanel: () => null,
}));

import { WeeklyApplyControls } from '../_components/WeeklyApplyControls';
import {
  buildMonthGroups,
  resolveItemDate,
  type WeeklyApplyVm,
} from '../_components/useWeeklyApply';

// 2026-11-30 (月) 〜 2026-12-06 (日): 11 月と 12 月にまたがる週。
const CROSS_WEEK = new Date(2026, 10, 30);
// 2026-12-07 (月) 〜 2026-12-13 (日): 12 月だけ。
const DEC_WEEK = new Date(2026, 11, 7);

let seq = 0;
function item(
  action: string,
  before: Record<string, unknown> | null,
  after: Record<string, unknown> | null,
  include = true,
): CorrectionItem {
  seq += 1;
  return {
    id: `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`,
    sheet_id: '00000000-0000-4000-8000-999999999999',
    action,
    before,
    after,
    include,
    created_at: '2026-11-18T00:00:00Z',
    updated_at: '2026-11-18T00:00:00Z',
    patient_status: null,
    inactive_patient: false,
  };
}

describe('resolveItemDate', () => {
  it('delete/edit/date_change は before、add は after の日を週内の日付にする', () => {
    expect(resolveItemDate(item('delete', { date: '30' }, null), CROSS_WEEK)).toEqual(
      new Date(2026, 10, 30),
    );
    expect(resolveItemDate(item('add', null, { date: '2' }), CROSS_WEEK)).toEqual(
      new Date(2026, 11, 2),
    );
    expect(
      resolveItemDate(item('date_change', { date: '30' }, { date: '1' }), CROSS_WEEK, 'after'),
    ).toEqual(new Date(2026, 11, 1));
  });

  it('週内に無い日・数字でない日は null', () => {
    expect(resolveItemDate(item('add', null, { date: '15' }), CROSS_WEEK)).toBeNull();
    expect(resolveItemDate(item('add', null, { date: '' }), CROSS_WEEK)).toBeNull();
  });
});

describe('buildMonthGroups', () => {
  it('月をまたぐ週は月ごとに分けて、未送信・送信済み・境をまたぐ移動を数える', () => {
    const items = [
      item('edit', { date: '30' }, { date: '30' }),
      item('date_change', { date: '30' }, { date: '1' }),
      item('add', null, { date: '1' }),
      item('delete', { date: '3' }, null),
      item('edit', { date: '5' }, { date: '5' }, false),
    ];
    const groups = buildMonthGroups(items, CROSS_WEEK, new Date(2026, 10, 18));
    expect(groups).toHaveLength(2);
    expect(groups[0]).toMatchObject({
      month: '2026-11',
      label: '11 月分（11/30）',
      pending: 1,
      blocked: 1,
      sent: 0,
      boundaryMoves: 1,
    });
    expect(groups[1]).toMatchObject({
      month: '2026-12',
      label: '12 月分（12/1〜12/6）',
      pending: 2,
      sent: 1,
      boundaryMoves: 0,
    });
  });

  it('今日以前の行は送れない行に数える', () => {
    const groups = buildMonthGroups(
      [item('add', null, { date: '30' }), item('add', null, { date: '1' })],
      CROSS_WEEK,
      new Date(2026, 10, 30),
    );
    expect(groups[0]).toMatchObject({ pending: 0, blocked: 1 });
    expect(groups[1]).toMatchObject({ pending: 1, blocked: 0 });
  });

  it('送れない理由は BE の apply と同じ順に 1 つだけ数える (過去 → 准看・一般 → 担当なし → 登録の抜け → 月の境)', () => {
    const flagged = (
      it: CorrectionItem,
      flags: { rpa_unsupported?: boolean; unassigned?: boolean; blocked_code?: string },
    ): CorrectionItem => ({ ...it, ...flags });
    const groups = buildMonthGroups(
      [
        // 11/30 は今日: 准看・一般でも「今日と過去の日」に数える
        flagged(item('add', null, { date: '30' }), { rpa_unsupported: true }),
        // 准看・一般で担当なし → 准看・一般
        flagged(item('add', null, { date: '2' }), { rpa_unsupported: true, unassigned: true }),
        // 担当なしで月の境をまたぐ移動 → 担当なし (12/1 → 11/30 は 12 月の行)
        flagged(item('date_change', { date: '1' }, { date: '30' }), { unassigned: true }),
        // 登録の抜けで月の境をまたぐ移動 → 登録の抜け
        flagged(item('date_change', { date: '2' }, { date: '30' }), {
          blocked_code: 'staff_qualification_missing',
        }),
        // 月の境をまたぐ移動だけ → 月の境
        item('date_change', { date: '3' }, { date: '30' }),
      ],
      CROSS_WEEK,
      new Date(2026, 10, 30),
    );
    expect(groups[0]).toMatchObject({
      blocked: 1,
      unsupported: 0,
      unassigned: 0,
      boundaryMoves: 0,
    });
    expect(groups[1]).toMatchObject({
      pending: 0,
      blocked: 4,
      unsupported: 1,
      unassigned: 1,
      incomplete: 1,
      boundaryMoves: 1,
    });
  });

  it('月をまたがない週は 1 つだけ', () => {
    const groups = buildMonthGroups(
      [item('add', null, { date: '8' })],
      DEC_WEEK,
      new Date(2026, 10, 18),
    );
    expect(groups).toHaveLength(1);
    expect(groups[0]).toMatchObject({ month: '2026-12', pending: 1 });
  });
});

function vmStub(overrides: Partial<WeeklyApplyVm>): WeeklyApplyVm {
  const mutation = { isPending: false };
  return {
    busy: false,
    credentialsConfigured: true,
    weekStart: CROSS_WEEK,
    weekEnd: new Date(2026, 11, 6),
    month: '2026-11',
    label: '11/30（月）〜 12/6（日）',
    sheetId: 'sheet-1',
    summary: { total: 4 },
    confirm: null,
    setConfirm: vi.fn(),
    showDiffDetail: false,
    setShowDiffDetail: vi.fn(),
    confirmMonth: null,
    setConfirmMonth: vi.fn(),
    spansMonths: true,
    monthGroups: [],
    monthExpanded: () => true,
    setWeekStart: vi.fn(),
    expandStatus: { data: { expanded: true }, isLoading: false },
    diffLocal: mutation,
    apply: mutation,
    schedule: { data: { rows: [] }, isLoading: false },
    itemsQuery: { isLoading: false },
    scheduleRows: [],
    items: [],
    total: 4,
    unresolved: 0,
    isExpanded: true,
    looksUnexpanded: false,
    targetMonth: undefined,
    canShift: () => true,
    resetDiff: vi.fn(),
    shiftWeek: vi.fn(),
    runDiff: vi.fn(),
    runApply: vi.fn(),
    ...overrides,
  } as unknown as WeeklyApplyVm;
}

describe('WeeklyApplyControls の送る行', () => {
  it('月をまたぐ週は月ごとのボタンを出し、送り終えた月は押せない', () => {
    render(
      <WeeklyApplyControls
        vm={vmStub({
          monthGroups: [
            {
              month: '2026-11',
              label: '11 月分（11/30）',
              pending: 0,
              blocked: 0,
              sent: 24,
              boundaryMoves: 0,
            },
            {
              month: '2026-12',
              label: '12 月分（12/1〜12/6）',
              pending: 142,
              blocked: 0,
              sent: 0,
              boundaryMoves: 0,
            },
          ],
          monthExpanded: (m: string) => m !== '2026-12',
        })}
      />,
    );
    expect(screen.getByText('⇧ 11 月分を送る')).toBeDisabled();
    expect(screen.getByText('⇧ 12 月分を送る')).toBeEnabled();
    expect(screen.getByText('送信済み 24 件')).toBeInTheDocument();
    expect(screen.getByText('142 件')).toBeInTheDocument();
    expect(screen.getByText('12 月の展開がまだです')).toBeInTheDocument();
    expect(screen.queryByText('⇧ この週を送る')).not.toBeInTheDocument();
  });

  it('送れる行が無い月は、送れない理由の内訳を出す', () => {
    render(
      <WeeklyApplyControls
        vm={vmStub({
          monthGroups: [
            {
              month: '2026-12',
              label: '12 月分（12/1〜12/6）',
              pending: 0,
              blocked: 6,
              sent: 0,
              boundaryMoves: 1,
              adds: 0,
              updates: 0,
              deletes: 0,
              unsupported: 2,
              unassigned: 1,
              incomplete: 1,
              unsentAdds: 0,
            },
          ],
        })}
      />,
    );
    expect(screen.getByTestId('apply-month-2026-12')).toHaveTextContent(
      '送れる行なし（送れない 6 件：今日と過去の日 1・月の境をまたぐ日の移動 1・准看・一般 2・担当なし 1・登録の抜け 1）',
    );
    expect(screen.getByText('⇧ 12 月分を送る')).toBeDisabled();
  });

  it('月をまたがない週は今までどおり 1 つのボタン', () => {
    render(<WeeklyApplyControls vm={vmStub({ spansMonths: false, weekStart: DEC_WEEK })} />);
    expect(screen.getByText('⇧ この週を送る')).toBeInTheDocument();
    expect(screen.queryByText(/月分を送る/)).not.toBeInTheDocument();
  });

  it('上で月を選んでいるときは、月をまたぐ週でもその月の行だけを出す', () => {
    render(
      <WeeklyApplyControls
        vm={vmStub({
          targetMonth: '2026-12',
          monthGroups: [
            {
              month: '2026-11',
              label: '11 月分（11/30）',
              pending: 3,
              blocked: 0,
              sent: 0,
              boundaryMoves: 0,
            },
            {
              month: '2026-12',
              label: '12 月分（12/1〜12/6）',
              pending: 142,
              blocked: 0,
              sent: 0,
              boundaryMoves: 0,
            },
          ],
        })}
      />,
    );
    expect(screen.getByText('⇧ 12 月分を送る')).toBeEnabled();
    expect(screen.queryByText('⇧ 11 月分を送る')).not.toBeInTheDocument();
    expect(screen.getByTestId('apply-target-month-note')).toHaveTextContent(
      '12 月の日だけを送ります',
    );
    // 月を選んでいるときは、月の外へ出る［翌週］を出さない
    expect(screen.queryByRole('button', { name: '翌週' })).not.toBeInTheDocument();
  });

  it('送る前の確認を、選んでいる月の分だけ送信ボタンの上に出す (注意では止めない)', () => {
    monthStatus.asked.length = 0;
    monthStatus.months = [
      {
        month: '2026-12',
        send_check: {
          blocked: [],
          notices: [
            {
              code: 'staff_not_seen_in_kaipoke',
              subject_type: 'staff',
              subject_id: null,
              name: '職員A',
              count: 2,
              message: '職員Aさん（2 件）',
            },
          ],
        },
      },
    ];
    render(
      <WeeklyApplyControls
        vm={vmStub({
          targetMonth: '2026-12',
          monthGroups: [
            {
              month: '2026-12',
              label: '12 月分（12/1〜12/6）',
              pending: 3,
              blocked: 0,
              sent: 0,
              boundaryMoves: 0,
              adds: 0,
              updates: 3,
              deletes: 0,
              unsupported: 0,
              unassigned: 0,
              incomplete: 0,
              unsentAdds: 0,
            },
          ],
        })}
      />,
    );
    monthStatus.months = [];
    expect(monthStatus.asked[0]).toEqual(['2026-12']);
    const notice = screen.getByTestId('send-check');
    expect(notice).toHaveTextContent('12月の予定：カイポケに登録があるか確かめてください');
    const send = screen.getByText('⇧ 12 月分を送る');
    expect(send).toBeEnabled();
    expect(notice.compareDocumentPosition(send)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('月の外の週へは進めない', () => {
    render(
      <WeeklyApplyControls
        vm={vmStub({ targetMonth: '2026-12', canShift: (d: number) => d < 0 })}
      />,
    );
    expect(screen.getByRole('button', { name: '次の週 ▶' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '◀ 前の週' })).toBeEnabled();
  });

  it('画面に使わない言葉 (反映・dry-run・本番・差分を計算) を出さない', () => {
    const { container } = render(<WeeklyApplyControls vm={vmStub({})} />);
    expect(container.textContent).not.toMatch(/反映|dry-run|本番|差分を計算|突合|①|②|④/);
  });
});
