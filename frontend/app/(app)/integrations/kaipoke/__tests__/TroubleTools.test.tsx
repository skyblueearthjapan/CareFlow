/**
 * 「困ったとき」の中身 (renkei-page-redesign §3-4)。
 * 黄色の帯・4 枚の札 (入れ替えて取り込む・この時点に戻す・1 名だけもう一度展開する・予定と実績を見比べる)・
 * 1 つの useInbound を入れ替えと写しの札で分け合うこと・動いている間の進み具合を見る。
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

const state = vi.hoisted(() => ({ inboundArgs: [] as unknown[], expandProps: [] as unknown[] }));

vi.mock('../_components/useInbound', () => ({
  useInbound: (args: unknown) => {
    state.inboundArgs.push(args);
    return { weekStart: new Date(2026, 11, 7), marker: 'vm' };
  },
  fmtWeekLabel: () => '12/7（月）〜 12/12（土）',
}));
vi.mock('../_components/InboundControls', () => ({
  InboundControls: ({ vm }: { vm: { marker: string } }) => (
    <div data-testid="inbound-controls">{vm.marker}</div>
  ),
  InboundSnapshotList: ({ vm }: { vm: { marker: string } }) => (
    <div data-testid="inbound-snapshots">{vm.marker}</div>
  ),
}));
vi.mock('../_components/InboundCalendar', () => ({
  InboundCalendar: () => <div data-testid="inbound-calendar" />,
}));
vi.mock('../_components/ExpandMonthPanel', () => ({
  ExpandMonthPanel: (props: { variant: string; busy: boolean }) => {
    state.expandProps.push(props);
    return <div data-testid="expand-panel">{props.variant}</div>;
  },
}));
vi.mock('@/components/integrations/PlanActualReportCard', () => ({
  PlanActualReportCard: () => <div data-testid="plan-actual-card" />,
}));

import { TroubleTools } from '../_components/TroubleTools';

describe('TroubleTools', () => {
  it('黄色の帯と 4 枚の札を出し、写しの札は入れ替えの札と同じ週を使う', () => {
    render(
      <TroubleTools
        running={false}
        credentialsConfigured
        live={undefined}
        stopPending={false}
        onStop={vi.fn()}
      />,
    );
    expect(
      screen.getByText('ふだんは使いません。押す前に、何が変わるかを読んでください。'),
    ).toBeInTheDocument();
    expect(within(screen.getByTestId('trouble-replace')).getByRole('heading')).toHaveTextContent(
      '入れ替えて取り込む⇩ らく助へ',
    );
    expect(within(screen.getByTestId('trouble-restore')).getByRole('heading')).toHaveTextContent(
      'この時点に戻す',
    );
    expect(screen.getByTestId('trouble-restore')).toHaveTextContent('12/7（月）〜 12/12（土）');
    expect(
      within(screen.getByTestId('trouble-expand-one')).getByTestId('expand-panel'),
    ).toHaveTextContent('trouble');
    expect(screen.getByTestId('plan-actual-card')).toBeInTheDocument();
    // 1 つの useInbound を 2 枚の札で分け合う
    expect(state.inboundArgs).toHaveLength(1);
    expect(screen.getByTestId('inbound-controls')).toHaveTextContent('vm');
    expect(screen.getByTestId('inbound-snapshots')).toHaveTextContent('vm');
    // 札に番号は付けない
    expect(screen.getByTestId('trouble-tools').textContent).not.toMatch(/[①②③④❶❷❸]/);
  });

  it('動いている間は書くボタンを押せない形で渡し、入れ替えが動いていれば札の中に進み具合を出す', () => {
    render(
      <TroubleTools
        running
        credentialsConfigured
        live={
          {
            reachable: true,
            running: true,
            logs: [],
            processed: 3,
            total: 10,
            latestJob: { params: { op: 'smart-apply' } },
          } as never
        }
        stopPending={false}
        onStop={vi.fn()}
      />,
    );
    expect(state.inboundArgs.at(-1)).toMatchObject({ busy: true });
    expect(state.expandProps.at(-1)).toMatchObject({ busy: true });
    expect(
      within(screen.getByTestId('trouble-replace')).getByTestId('running-progress'),
    ).toHaveTextContent('カイポケから取り込むをしています（3 / 10）');
  });
});
