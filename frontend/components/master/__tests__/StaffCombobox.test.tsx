/**
 * StaffCombobox — clearLabel は Combobox の clearable に乗る・ふりがなで探せる
 * (設計 search-ui-unify-design-2026-12-05 §2-1)。
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/components/ui/combobox', () => ({
  Combobox: ({
    options,
    clearable,
    clearLabel,
  }: {
    options: { value: string; label: string; keywords?: string }[];
    clearable?: boolean;
    clearLabel?: string;
  }) => (
    <ul
      data-testid="combobox-options"
      data-clearable={clearable ? 'yes' : 'no'}
      data-clear-label={clearLabel ?? ''}
    >
      {options.map((o) => (
        <li key={o.value} data-keywords={o.keywords ?? ''}>
          {o.label}
        </li>
      ))}
    </ul>
  ),
}));

vi.mock('@/lib/queries/staff', () => ({
  useStaffList: () => ({
    data: [{ id: 's1', name: '青木 看護', kana: 'アオキ カンゴ', code: 'S001', deleted_at: null }],
    isLoading: false,
  }),
}));

import { StaffCombobox } from '../StaffCombobox';

describe('StaffCombobox', () => {
  it('clearLabel を渡すと外せる (先頭の項目は Combobox が出す・候補には混ぜない)', () => {
    render(<StaffCombobox value="" onChange={() => undefined} clearLabel="― 全員" />);
    const ul = screen.getByTestId('combobox-options');
    expect(ul.getAttribute('data-clearable')).toBe('yes');
    expect(ul.getAttribute('data-clear-label')).toBe('― 全員');
    expect(ul.querySelectorAll('li')).toHaveLength(1);
  });

  it('既定は外せない・ふりがなとコードを keywords に入れる', () => {
    render(<StaffCombobox value="" onChange={() => undefined} />);
    const ul = screen.getByTestId('combobox-options');
    expect(ul.getAttribute('data-clearable')).toBe('no');
    expect(ul.querySelector('li')?.getAttribute('data-keywords')).toBe('アオキ カンゴ S001');
  });
});
