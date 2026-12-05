/**
 * SearchInput — 一覧の画面で共通に使う探す欄 (設計 search-ui-unify-design-2026-12-05 §2-1)。
 */
import * as React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';

import { SearchInput } from '../search-input';

function Harness({ onChange, debounceMs }: { onChange: (v: string) => void; debounceMs?: number }) {
  const [value, setValue] = React.useState('');
  return (
    <>
      <SearchInput
        value={value}
        onChange={(v) => {
          setValue(v);
          onChange(v);
        }}
        debounceMs={debounceMs}
        aria-label="検索"
      />
      <button type="button" onClick={() => setValue('')}>
        解除
      </button>
      <span data-testid="applied">{value}</span>
    </>
  );
}

describe('SearchInput', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('打ち終わって 300ms 待ってから 1 回だけ流す', () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const box = screen.getByLabelText('検索');

    fireEvent.change(box, { target: { value: 'お' } });
    act(() => vi.advanceTimersByTime(200));
    fireEvent.change(box, { target: { value: 'おお' } });
    act(() => vi.advanceTimersByTime(299));
    expect(onChange).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(1));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith('おお');
  });

  it('文字があるときだけ × を出し、押すと待たずに空にする', () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const box = screen.getByLabelText('検索') as HTMLInputElement;
    expect(screen.queryByRole('button', { name: '探す文字を消す' })).toBeNull();

    fireEvent.change(box, { target: { value: '青木' } });
    act(() => vi.advanceTimersByTime(300));
    expect(screen.getByTestId('applied').textContent).toBe('青木');

    fireEvent.click(screen.getByRole('button', { name: '探す文字を消す' }));
    expect(box.value).toBe('');
    expect(screen.getByTestId('applied').textContent).toBe('');
    expect(onChange).toHaveBeenLastCalledWith('');
    expect(screen.queryByRole('button', { name: '探す文字を消す' })).toBeNull();
  });

  it('外から値が変わったら (解除など) 入力も合わせる', () => {
    render(<Harness onChange={() => undefined} />);
    const box = screen.getByLabelText('検索') as HTMLInputElement;
    fireEvent.change(box, { target: { value: '山田' } });
    act(() => vi.advanceTimersByTime(300));
    fireEvent.click(screen.getByRole('button', { name: '解除' }));
    expect(box.value).toBe('');
  });

  it('debounceMs=0 は打つたびにすぐ流す', () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} debounceMs={0} />);
    fireEvent.change(screen.getByLabelText('検索'), { target: { value: 'あ' } });
    expect(onChange).toHaveBeenCalledWith('あ');
  });

  it('左端の虫めがね・h-10・pl-9 の形', () => {
    render(<Harness onChange={() => undefined} />);
    const box = screen.getByLabelText('検索');
    expect(box.className).toContain('h-10');
    expect(box.className).toContain('pl-9');
  });
});
