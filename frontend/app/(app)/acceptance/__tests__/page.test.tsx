/**
 * /acceptance — 拠点の切り替え (「全て」が先頭・既定、選んだ拠点はこのブラウザに残す)。
 */
import * as React from 'react';
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

vi.mock('next-auth/react', () => ({ useSession: vi.fn() }));
vi.mock('@/lib/queries/integrations', () => ({ useKaipokeLive: () => ({ data: undefined }) }));
vi.mock('@/lib/queries/offices', () => ({ useOffices: vi.fn() }));
vi.mock('@/lib/queries/acceptance_strict', () => ({
  useStrictAcceptance: vi.fn(),
  useStrictRefreshJob: vi.fn(() => ({ data: null })),
  useStartStrictRefresh: vi.fn(() => ({ isPending: false, mutate: vi.fn() })),
}));
vi.mock('@/lib/queries/acceptance_matrix', () => ({
  useSetStandingOverride: vi.fn(() => ({ isPending: false, mutate: vi.fn() })),
  useClearStandingOverride: vi.fn(() => ({ isPending: false, mutate: vi.fn() })),
}));
vi.mock('@/components/acceptance/StrictAcceptanceBoard', () => ({
  StrictAcceptanceBoard: () => <div data-testid="board" />,
}));
vi.mock('@/components/acceptance/MonthAcceptanceBoard', () => ({
  MonthAcceptanceBoard: ({ officeId }: { officeId: string | null }) => (
    <div data-testid="month-board">{officeId ?? 'all'}</div>
  ),
}));

import { useSession } from 'next-auth/react';
import { useStrictAcceptance } from '@/lib/queries/acceptance_strict';
import { useOffices } from '@/lib/queries/offices';

import AcceptanceMatrixPage from '../page';

const OFFICES = [
  { id: 'office-1', name: '拠点イ' },
  { id: 'office-2', name: '拠点ロ' },
];

function lastCall(): [string | null, { allOffices?: boolean }] {
  const calls = (useStrictAcceptance as Mock).mock.calls;
  return calls[calls.length - 1] as [string | null, { allOffices?: boolean }];
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  (useSession as Mock).mockReturnValue({ data: { user: { role: 'admin' } } });
  (useOffices as Mock).mockReturnValue({ allOffices: OFFICES, isSuccess: true });
  (useStrictAcceptance as Mock).mockReturnValue({ data: undefined, isLoading: false });
});

describe('AcceptanceMatrixPage の拠点', () => {
  it('「全て」が先頭で既定・office_id を付けない', () => {
    render(<AcceptanceMatrixPage />);
    const select = screen.getByLabelText('拠点') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.text)).toEqual(['全て', '拠点イ', '拠点ロ']);
    expect(select.value).toBe('');
    expect(lastCall()[0]).toBeNull();
    expect(lastCall()[1].allOffices).toBe(true);
  });

  it('拠点を選ぶと office_id を付け、残す。「全て」に戻すと外す', () => {
    render(<AcceptanceMatrixPage />);
    const select = screen.getByLabelText('拠点');
    fireEvent.change(select, { target: { value: 'office-2' } });
    expect(lastCall()[0]).toBe('office-2');
    expect(lastCall()[1].allOffices).toBe(false);
    expect(window.localStorage.getItem('acceptance.strict.officeId')).toBe('office-2');
    fireEvent.change(select, { target: { value: '' } });
    expect(lastCall()[1].allOffices).toBe(true);
    expect(window.localStorage.getItem('acceptance.strict.officeId')).toBeNull();
  });

  it('残した拠点で開く・一覧に無い拠点なら「全て」', () => {
    window.localStorage.setItem('acceptance.strict.officeId', 'office-1');
    const { unmount } = render(<AcceptanceMatrixPage />);
    expect((screen.getByLabelText('拠点') as HTMLSelectElement).value).toBe('office-1');
    expect(lastCall()[0]).toBe('office-1');
    unmount();
    window.localStorage.setItem('acceptance.strict.officeId', 'office-gone');
    render(<AcceptanceMatrixPage />);
    expect((screen.getByLabelText('拠点') as HTMLSelectElement).value).toBe('');
    expect(lastCall()[1].allOffices).toBe(true);
  });

  it('残した拠点を読み終えるまでは読み込まない (最初の描画で「全て」を読まない)', () => {
    window.localStorage.setItem('acceptance.strict.officeId', 'office-1');
    render(<AcceptanceMatrixPage />);
    const calls = (useStrictAcceptance as Mock).mock.calls as [
      string | null,
      { allOffices?: boolean; enabled?: boolean },
    ][];
    expect(calls[0]?.[1].enabled).toBe(false);
    // 読み込みを許したのは、残した拠点に決まってからだけ。
    const enabledCalls = calls.filter(([, o]) => o.enabled);
    expect(enabledCalls.length).toBeGreaterThan(0);
    expect(enabledCalls.every(([id, o]) => id === 'office-1' && !o.allOffices)).toBe(true);
  });

  it('「月で見る」に切り替えると月の表を出し、週の読み込みを止める', () => {
    (useStrictAcceptance as Mock).mockReturnValue({ data: undefined, isLoading: true });
    render(<AcceptanceMatrixPage />);
    expect(screen.queryByTestId('month-board')).toBeNull();
    fireEvent.change(screen.getByLabelText('拠点'), { target: { value: 'office-1' } });
    fireEvent.click(screen.getByRole('button', { name: '月で見る' }));
    expect(screen.getByTestId('month-board')).toHaveTextContent('office-1');
    expect(screen.queryByText('読み込み中…')).toBeNull();
    expect((lastCall()[1] as { enabled?: boolean }).enabled).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '週で見る' }));
    expect(screen.queryByTestId('month-board')).toBeNull();
  });
});
