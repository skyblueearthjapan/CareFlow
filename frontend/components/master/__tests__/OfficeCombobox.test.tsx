/**
 * OfficeCombobox — 絞り込みの用途では外せる (StaffCombobox・PatientCombobox とそろえる)。
 * かなの違いは Combobox がそろえる (combobox.test.tsx)。
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/components/ui/combobox', () => ({
  Combobox: ({
    options,
    clearable,
    clearLabel,
    searchPlaceholder,
  }: {
    options: { value: string; label: string }[];
    clearable?: boolean;
    clearLabel?: string;
    searchPlaceholder?: string;
  }) => (
    <ul
      data-testid="combobox-options"
      data-clearable={clearable ? 'yes' : 'no'}
      data-clear-label={clearLabel ?? ''}
      data-search-placeholder={searchPlaceholder ?? ''}
    >
      {options.map((o) => (
        <li key={o.value}>{o.label}</li>
      ))}
    </ul>
  ),
}));

vi.mock('@/lib/queries/offices', () => ({
  useOffices: () => ({
    offices: [
      { id: 'o1', name: '東拠点', address: '東京都', deleted_at: null },
      { id: 'o2', name: '旧拠点', address: null, deleted_at: '2026-01-01T00:00:00Z' },
    ],
    isLoading: false,
  }),
}));

import { OfficeCombobox } from '../OfficeCombobox';

describe('OfficeCombobox', () => {
  it('既定は外せない (主担当拠点は必ず選ぶ欄)・消した拠点は出さない', () => {
    render(<OfficeCombobox value="" onChange={() => undefined} />);
    const ul = screen.getByTestId('combobox-options');
    expect(ul.getAttribute('data-clearable')).toBe('no');
    expect(ul.getAttribute('data-search-placeholder')).toBe('拠点名・住所で検索');
    expect(Array.from(ul.querySelectorAll('li')).map((li) => li.textContent)).toEqual([
      '東拠点 (東京都)',
    ]);
  });

  it('clearable / clearLabel で外せる (候補には混ぜない)', () => {
    const { unmount } = render(<OfficeCombobox value="o1" onChange={() => undefined} clearable />);
    expect(screen.getByTestId('combobox-options').getAttribute('data-clearable')).toBe('yes');
    unmount();

    render(<OfficeCombobox value="o1" onChange={() => undefined} clearLabel="拠点: すべて" />);
    const ul = screen.getByTestId('combobox-options');
    expect(ul.getAttribute('data-clearable')).toBe('yes');
    expect(ul.getAttribute('data-clear-label')).toBe('拠点: すべて');
    expect(ul.querySelectorAll('li')).toHaveLength(1);
  });
});
