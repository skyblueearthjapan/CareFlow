/**
 * 月の展開 (12/5)：月の選びは来月〜＋3 か月・確認の文言・結果の数と一覧・
 * 予定があるので飛ばした方の［上書きして展開］(mode overwrite・userIds)。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import type { ExpandStatus } from '@/lib/schemas/integration';

import {
  expandReasonText,
  expandableMonths,
  groupExpandUsers,
  monthLabel,
} from '../_components/expandMonth';

const { state } = vi.hoisted(() => ({
  state: {
    data: undefined as ExpandStatus | undefined,
    mutateAsync: vi.fn(),
    refetch: vi.fn(),
  },
}));

vi.mock('@/lib/queries/integrations', () => ({
  useExpandStatus: () => ({
    data: state.data,
    isLoading: false,
    isError: false,
    refetch: state.refetch,
  }),
  useStartExpand: () => ({ mutateAsync: state.mutateAsync, isPending: false }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { ExpandMonthPanel } from '../_components/ExpandMonthPanel';

describe('expandMonth の部品', () => {
  it('選べる月は JST の来月〜＋3 か月', () => {
    // 2026-12-31 15:30 UTC = 2027-01-01 00:30 JST
    expect(expandableMonths(new Date(Date.UTC(2026, 11, 31, 15, 30)))).toEqual([
      '2027-02',
      '2027-03',
      '2027-04',
    ]);
    expect(expandableMonths(new Date(Date.UTC(2026, 11, 5, 1)))).toEqual([
      '2027-01',
      '2027-02',
      '2027-03',
    ]);
    expect(monthLabel('2027-01')).toBe('2027 年 1 月');
  });

  it('理由はふつうの言葉・知らない status は失敗', () => {
    expect(expandReasonText({ status: 'exists', reason: 'rows_present' })).toContain(
      '予定がもうカイポケにある',
    );
    expect(expandReasonText({ status: 'unknown', reason: 'write_unverified' })).toContain(
      '確かめてください',
    );
    const groups = groupExpandUsers([
      { name: 'A', status: 'error' },
      { name: 'B', status: 'success' },
    ]);
    expect(groups.map((g) => g.status)).toEqual(['success', 'failed']);
  });
});

const RESULT: ExpandStatus = {
  month: '2027-01',
  expanded: true,
  jobStatus: 'completed',
  running: false,
  runningUserIds: [],
  engine: 'http',
  mode: 'skip_existing',
  counts: {
    success: 1,
    overwritten: 0,
    exists: 1,
    skipped: 1,
    failed: 0,
    unknown: 0,
    not_attempted: 0,
  },
  users: [
    { index: 1, name: '山田', userId: '101', status: 'success' },
    { index: 2, name: '佐藤', userId: '102', status: 'exists', reason: 'rows_present' },
    { index: 3, name: '鈴木', userId: '103', status: 'skipped', reason: 'no_pattern' },
  ],
};

describe('ExpandMonthPanel', () => {
  beforeEach(() => {
    state.data = undefined;
    state.mutateAsync = vi.fn().mockResolvedValue({ jobId: 'x', status: 'running' });
  });

  it('月の選びは 3 つだけで、いまの月は無い', () => {
    state.data = { month: 'x', expanded: false };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    const options = within(screen.getByLabelText('展開する月')).getAllByRole('option');
    const months = expandableMonths();
    expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual(months);
  });

  it('展開の確認で、試しの段が無いことを書き、選んだ月を送る', async () => {
    state.data = { month: 'x', expanded: false };
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured variant="step" />);
    const months = expandableMonths();
    await user.selectOptions(screen.getByLabelText('展開する月'), months[2] as string);
    await user.click(screen.getByRole('button', { name: '⇧ この月を展開する' }));
    expect(
      screen.getByText('展開には試しの段がありません。押すとすぐカイポケに書きます。'),
    ).toBeInTheDocument();
    // 月の名前に印を付けるまで押せない
    expect(screen.getByRole('button', { name: '展開する' })).toBeDisabled();
    await user.click(screen.getByTestId('expand-confirm-month-check'));
    await user.click(screen.getByRole('button', { name: '展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({ month: months[2] });
  });

  it('走っている間は押せず、読み直しの表示を出す', () => {
    state.data = { month: 'x', expanded: true, jobStatus: 'running', running: true };
    render(<ExpandMonthPanel busy={false} credentialsConfigured variant="step" />);
    expect(screen.getByRole('status')).toHaveTextContent('展開しています');
    expect(screen.queryByRole('button', { name: '⇧ この月を展開する' })).not.toBeInTheDocument();
  });

  it('結果の数と一覧を出し、飛ばした方だけ上書きでき、mode overwrite と userIds を送る', async () => {
    state.data = RESULT;
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    const counts = screen.getByTestId('expand-counts');
    expect(counts).toHaveTextContent('予定があるので飛ばした1');
    expect(counts).toHaveTextContent('パターンなし1');
    expect(screen.getByText('予定があるので飛ばした（1 名）')).toBeInTheDocument();
    expect(screen.getByText('週間パターンが無いため、送っていません')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button', { name: '上書きして展開' });
    expect(buttons).toHaveLength(1);
    await user.click(buttons[0] as HTMLElement);
    expect(screen.getByText('佐藤 様だけ上書きして展開しますか？')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '上書きして展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({
      month: expandableMonths()[0],
      mode: 'overwrite',
      userIds: ['102'],
    });
  });

  it('1 名の上書きが走っている方は「上書きしています」', () => {
    state.data = { ...RESULT, running: true, runningUserIds: ['102'] };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.getByText('上書きしています…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '上書きして展開' })).not.toBeInTheDocument();
  });

  it('ロボット (rpa) の結果も一覧を出す (内部 ID が無いので上書きのボタンは無い)', () => {
    state.data = {
      ...RESULT,
      engine: 'rpa',
      users: [
        { index: 1, name: '山田', status: 'overwritten' },
        { index: 2, name: '佐藤', status: 'failed' },
      ],
      counts: { success: 0, overwritten: 1, failed: 1 },
    };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.getByText('（ロボットで展開）')).toBeInTheDocument();
    expect(screen.getByText('上書き（1 名）')).toBeInTheDocument();
    expect(screen.getByText('失敗（1 名）')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '上書きして展開' })).not.toBeInTheDocument();
  });

  it('失敗したときは理由を出す', () => {
    state.data = { month: 'x', expanded: false, jobStatus: 'failed', error: 'ログインできません' };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.getByText(/展開が止まりました：ログインできません/)).toBeInTheDocument();
  });

  it('確認画面で途中で止まったときは、理由と、済んだ方・送っていない方の両方を出す', () => {
    state.data = {
      month: 'x',
      expanded: false,
      jobStatus: 'failed',
      error: 'カイポケの確認画面が出ました',
      counts: { success: 1, not_attempted: 1 },
      users: [
        { index: 1, name: '試験 一郎', userId: '101', status: 'success' },
        {
          index: 2,
          name: '試験 二郎',
          userId: '102',
          status: 'not_attempted',
          reason: 'human_check',
        },
        {
          index: 3,
          name: '試験 三郎',
          userId: '103',
          status: 'not_attempted',
          reason: 'login_lost',
        },
      ],
    };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(
      screen.getByText(/展開が止まりました：カイポケの確認画面が出ました/),
    ).toBeInTheDocument();
    expect(screen.getByTestId('expand-user-success')).toHaveTextContent('試験 一郎');
    const notSent = screen.getAllByTestId('expand-user-not_attempted');
    expect(notSent[0]).toHaveTextContent('カイポケの確認画面が出たため、送っていません');
    expect(notSent[1]).toHaveTextContent('カイポケとのつながりが切れたため、送っていません');
  });

  // ---- レビュー指摘 (12/5) ----

  it('送る前に断られたときは「送っていません」と理由を出し、前の結果はそのまま', () => {
    state.data = {
      ...RESULT,
      notStarted: true,
      notStartedError: 'カイポケの展開につながりませんでした',
    };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.getByTestId('expand-not-started')).toHaveTextContent(
      '送っていません（カイポケには何も書いていません）：カイポケの展開につながりませんでした',
    );
    expect(screen.getByTestId('expand-counts')).toHaveTextContent('新しく展開1');
    expect(screen.queryByText(/展開が止まりました/)).not.toBeInTheDocument();
  });

  it('途中で止まった月は注意を出し、確かめた後に confirmReexpand を送る', async () => {
    state.data = {
      month: 'x',
      expanded: false,
      interrupted: true,
      jobStatus: 'failed',
      error: '途中で切れました',
    };
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured variant="step" />);
    expect(screen.getByTestId('expand-interrupted')).toHaveTextContent(
      'この月は前に展開を始めて途中で止まっています。もう一度押すと上書きになることがあります',
    );
    await user.click(screen.getByRole('button', { name: '⇧ この月を展開する' }));
    expect(screen.getAllByText(/前に展開を始めて途中で止まっています/).length).toBeGreaterThan(1);
    await user.click(screen.getByTestId('expand-confirm-month-check'));
    await user.click(screen.getByRole('button', { name: '展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({
      month: expandableMonths()[0],
      confirmReexpand: true,
    });
  });

  it('展開済みの月をもう一度展開するときは confirmReexpand を送る', async () => {
    state.data = RESULT;
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.queryByTestId('expand-interrupted')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '月全体をもう一度展開' }));
    await user.click(screen.getByTestId('expand-confirm-month-check'));
    await user.click(screen.getByRole('button', { name: '展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({
      month: expandableMonths()[0],
      confirmReexpand: true,
    });
  });

  it('手順の札 (step) は上で選んだ月に決め、月の欄を出さず、展開した月は「済み」だけ', () => {
    state.data = { ...RESULT, expandedAt: '2026-12-03T15:20:00' };
    render(<ExpandMonthPanel busy={false} credentialsConfigured month="2027-01" variant="step" />);
    expect(screen.queryByLabelText('展開する月')).not.toBeInTheDocument();
    expect(screen.getByText(/✓ 展開済み/)).toHaveTextContent('12/3 15:20');
    expect(screen.queryByRole('button', { name: '月全体をもう一度展開' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '⇧ この月を展開する' })).not.toBeInTheDocument();
    // 1 名ずつの上書きは手順の札の結果の中にも残す
    expect(screen.getAllByRole('button', { name: '上書きして展開' })).toHaveLength(1);
  });

  it('困ったとき (trouble) は、まだ展開していない月の展開ボタンを出さない', () => {
    state.data = { month: 'x', expanded: false };
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    expect(screen.queryByRole('button', { name: /この月を展開する/ })).not.toBeInTheDocument();
    expect(screen.getByText(/上の「月末の準備」の 1 で展開します/)).toBeInTheDocument();
  });

  it('前の画面 (legacy) は、展開済みの月に月全体をもう一度展開する道と 1 名ずつの上書きを出す', async () => {
    state.data = RESULT;
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured variant="legacy" />);
    // 月はここで選ぶ
    expect(screen.getByLabelText('展開する月')).toBeInTheDocument();
    expect(screen.getByText(/✓ 展開済み/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '⇧ この月を展開する' })).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '上書きして展開' })).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: '月全体をもう一度展開' }));
    await user.click(screen.getByTestId('expand-confirm-month-check'));
    await user.click(screen.getByRole('button', { name: '展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({
      month: expandableMonths()[0],
      confirmReexpand: true,
    });
  });

  it('前の画面 (legacy) は、まだ展開していない月に展開のボタンを出す', async () => {
    state.data = { month: 'x', expanded: false };
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured variant="legacy" />);
    expect(screen.queryByRole('button', { name: '月全体をもう一度展開' })).not.toBeInTheDocument();
    expect(screen.queryByText(/上の「月末の準備」の 1 で展開します/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '⇧ この月を展開する' }));
    await user.click(screen.getByTestId('expand-confirm-month-check'));
    await user.click(screen.getByRole('button', { name: '展開する' }));
    expect(state.mutateAsync).toHaveBeenCalledWith({ month: expandableMonths()[0] });
  });

  it('1 名の上書きの確かめには月の印が要らない', async () => {
    state.data = RESULT;
    const user = userEvent.setup();
    render(<ExpandMonthPanel busy={false} credentialsConfigured />);
    await user.click(screen.getByRole('button', { name: '上書きして展開' }));
    expect(screen.queryByTestId('expand-confirm-month-check')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上書きして展開する' })).toBeEnabled();
  });
});
