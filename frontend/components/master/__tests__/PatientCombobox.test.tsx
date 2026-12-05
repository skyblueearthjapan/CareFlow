/**
 * PatientCombobox — 非稼働患者の除外 (Phase 2 / 設計 §3-3「FE ピッカー除外」)。
 *
 * 既定 (`includeInactive` 省略) では稼働中の患者様しか選べない。
 * ステータスを問わない用途 (実績の参照・マスタの修正など) だけ
 * `includeInactive` を true にし、そのときはラベルに状態を添えて見分けられるようにする。
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

const { mocks } = vi.hoisted(() => ({
  mocks: { items: [] as Record<string, unknown>[] },
}));

// Combobox 本体 (cmdk / popover) は描画せず、渡された options を露出するだけの stub。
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
        <li key={o.value} data-value={o.value} data-keywords={o.keywords ?? ''}>
          {o.label}
        </li>
      ))}
    </ul>
  ),
}));

vi.mock('@/lib/queries/patients', () => ({
  usePatients: () => ({ data: { items: mocks.items }, isLoading: false }),
}));

import { PatientCombobox } from '../PatientCombobox';

const PATIENTS = [
  { id: 'p1', name: '稼働 太郎', code: 'A-1', status: 'active', deleted_at: null },
  { id: 'p2', name: '入院 花子', code: 'A-2', status: 'admitted', deleted_at: null },
  { id: 'p3', name: '休止 次郎', code: null, status: 'suspended', deleted_at: null },
  { id: 'p4', name: '開始前 三郎', code: 'A-4', status: 'pending', deleted_at: null },
];

function renderCombobox(includeInactive?: boolean) {
  mocks.items = PATIENTS;
  return render(
    <PatientCombobox value="" onChange={() => undefined} includeInactive={includeInactive} />,
  );
}

function labels(): string[] {
  return Array.from(screen.getByTestId('combobox-options').querySelectorAll('li')).map(
    (li) => li.textContent ?? '',
  );
}

describe('PatientCombobox', () => {
  it('既定では非稼働 (入院中・一時休止・開始前) を候補から外す', () => {
    renderCombobox();
    expect(labels()).toEqual(['稼働 太郎 (A-1)']);
  });

  it('includeInactive=true なら全員出し、ラベルに状態を添える', () => {
    renderCombobox(true);
    expect(labels()).toEqual([
      '稼働 太郎 (A-1)',
      '入院 花子 (A-2)【入院中】',
      '休止 次郎【一時休止】',
      '開始前 三郎 (A-4)【開始前】',
    ]);
  });

  it('ふりがな・コードを探す文字 (keywords) として渡す', () => {
    mocks.items = [{ ...PATIENTS[0], kana: 'カドウ タロウ' }];
    render(<PatientCombobox value="" onChange={() => undefined} />);
    const li = screen.getByTestId('combobox-options').querySelector('li');
    expect(li?.getAttribute('data-keywords')).toBe('カドウ タロウ A-1');
  });

  it('clearable と clearLabel は絞り込みの用途だけ渡す (既定は外せない)', () => {
    mocks.items = PATIENTS;
    const { unmount } = render(<PatientCombobox value="" onChange={() => undefined} />);
    expect(screen.getByTestId('combobox-options').getAttribute('data-clearable')).toBe('no');
    unmount();
    render(
      <PatientCombobox value="" onChange={() => undefined} clearable clearLabel="患者: すべて" />,
    );
    const ul = screen.getByTestId('combobox-options');
    expect(ul.getAttribute('data-clearable')).toBe('yes');
    expect(ul.getAttribute('data-clear-label')).toBe('患者: すべて');
  });
});
