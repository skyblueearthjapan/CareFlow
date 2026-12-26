/**
 * 連携のページの外で、確認画面で止まっている間に読むボタンを押せなくする囲い
 * (kaipoke-human-check-design-2026-12-26 段階 1)。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

const live = vi.hoisted(() => ({ data: undefined as unknown }));
vi.mock('@/lib/queries/integrations', () => ({
  useKaipokeLive: () => ({ data: live.data }),
  useStartDiffLocal: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock('@/lib/queries/reconcileReport', () => ({
  useReconcileReport: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

import { KaipokeBlockedGate } from '../KaipokeBlockedGate';
import { ReconcileToolbar } from '../ReconcileReportButton';

const show = () =>
  render(
    <KaipokeBlockedGate>
      <ReconcileToolbar weekStart="2026-12-21" canEdit />
    </KaipokeBlockedGate>,
  );

beforeEach(() => {
  live.data = undefined;
});

describe('KaipokeBlockedGate', () => {
  it('止まっている間は「カイポケを読む」を押せない。前に読んだ内容の A4 は開ける', () => {
    live.data = { humanCheck: { blocked: true, since: null } };
    show();
    expect(screen.getByTestId('reconcile-refresh-button')).toBeDisabled();
    expect(screen.getByTestId('reconcile-report-button')).toBeEnabled();
  });

  it.each([undefined, {}, { humanCheck: { blocked: false, since: null } }])(
    '読めない・欄が無い・止まっていないときは押せる (%o)',
    (data) => {
      live.data = data;
      show();
      expect(screen.getByTestId('reconcile-refresh-button')).toBeEnabled();
    },
  );
});
