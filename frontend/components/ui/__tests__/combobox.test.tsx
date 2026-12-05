/**
 * Combobox (単一選択) — 外す・もう一度押して外す・ふりがなで探す
 * (設計 search-ui-unify-design-2026-12-05 §2-1)。
 */
import * as React from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

import { Combobox, type ComboboxOption } from '../combobox';

beforeAll(() => {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver ??= ResizeObserverStub;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const OPTIONS: ComboboxOption[] = [
  { value: 'p1', label: '大髙 美穂 (P-1)', keywords: 'オオタカ ミホ P-1' },
  { value: 'p2', label: '青木 さくら (P-2)', keywords: 'アオキ サクラ P-2' },
];

function Harness({
  clearable,
  initial = '',
  onChange,
}: {
  clearable?: boolean;
  initial?: string;
  onChange?: (v: string) => void;
}) {
  const [value, setValue] = React.useState(initial);
  return (
    <Combobox
      options={OPTIONS}
      value={value || undefined}
      onChange={(v) => {
        setValue(v);
        onChange?.(v);
      }}
      clearable={clearable}
      clearLabel="患者: すべて"
      placeholder="患者: すべて"
    />
  );
}

const trigger = () => screen.getByRole('combobox');
const open = () => fireEvent.click(trigger());
const listbox = () => within(screen.getByRole('listbox'));

describe('Combobox (単一選択)', () => {
  it('ひらがなで、ラベルに無いふりがな (keywords) に当たる', () => {
    render(<Harness />);
    open();
    fireEvent.change(screen.getByPlaceholderText('検索...'), { target: { value: 'おおたか' } });
    expect(listbox().getByText('大髙 美穂 (P-1)')).toBeTruthy();
    expect(listbox().queryByText('青木 さくら (P-2)')).toBeNull();
  });

  it('コードは大文字・小文字を問わず当たる', () => {
    render(<Harness />);
    open();
    fireEvent.change(screen.getByPlaceholderText('検索...'), { target: { value: 'p-2' } });
    expect(listbox().getByText('青木 さくら (P-2)')).toBeTruthy();
    expect(listbox().queryByText('大髙 美穂 (P-1)')).toBeNull();
  });

  it('clearable: 値があると × を出し、押すと外れる (開かない)', () => {
    const onChange = vi.fn();
    render(<Harness clearable initial="p1" onChange={onChange} />);
    expect(trigger().textContent).toContain('大髙 美穂');
    fireEvent.click(screen.getByTestId('combobox-clear'));
    expect(onChange).toHaveBeenCalledWith('');
    expect(trigger().textContent).toContain('患者: すべて');
    expect(screen.queryByTestId('combobox-clear')).toBeNull();
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('clearable: 先頭の「すべて」を選ぶと外れる', () => {
    const onChange = vi.fn();
    render(<Harness clearable initial="p2" onChange={onChange} />);
    open();
    const options = screen.getAllByRole('option');
    expect(options[0].textContent).toContain('患者: すべて');
    fireEvent.click(options[0]);
    expect(onChange).toHaveBeenCalledWith('');
  });

  it('clearable: 探している間は「すべて」を出さず、当たらなければ「該当なし」', () => {
    render(<Harness clearable initial="p1" />);
    open();
    fireEvent.change(screen.getByPlaceholderText('検索...'), { target: { value: 'ぞぞぞ' } });
    expect(screen.queryByRole('option')).toBeNull();
    expect(screen.getByText('該当なし')).toBeTruthy();
  });

  it('clearable: 選んだ方をもう一度押すと外れる', () => {
    const onChange = vi.fn();
    render(<Harness clearable initial="p1" onChange={onChange} />);
    open();
    fireEvent.click(listbox().getByText('大髙 美穂 (P-1)'));
    expect(onChange).toHaveBeenCalledWith('');
  });

  it('clearable でない (必ず選ぶ欄) ときは × も「すべて」も無く、もう一度押しても外れない', () => {
    const onChange = vi.fn();
    render(<Harness initial="p1" onChange={onChange} />);
    expect(screen.queryByTestId('combobox-clear')).toBeNull();
    open();
    expect(listbox().queryByText('患者: すべて')).toBeNull();
    fireEvent.click(listbox().getByText('大髙 美穂 (P-1)'));
    expect(onChange).toHaveBeenCalledWith('p1');
  });
});
