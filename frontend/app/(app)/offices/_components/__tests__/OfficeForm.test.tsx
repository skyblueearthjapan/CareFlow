/**
 * OfficeForm vitest unit tests — Phase G-45 regression + new field 反映.
 *
 * 既存 OfficeForm 挙動 (= 拠点名必須 / onSubmit payload 構造) を維持しつつ、
 * 新規 `operating_weekdays` フィールドの挙動を検証:
 *
 *   1. 初期値 `operating_weekdays` が undefined のとき default [0..5] が payload に乗る.
 *   2. `initial.operating_weekdays = [0,1,2,3,4]` を渡すと反映され、 onSubmit にもそのまま乗る.
 *   3. OperatingWeekdaysField の toggle クリックで payload が変化する.
 *   4. 0 個チェック状態で submit すると validation error (= onSubmit 呼ばれない).
 *
 * 重い子コンポーネント (`useCities` / `AddressGeocodeField`) は本テストの責務外なので
 * 浅く mock する.
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';

// ─── Mocks ─────────────────────────────────────────────────────────────────────

vi.mock('@/lib/queries/cities', () => ({
  useCities: () => ({
    cities: [],
    allCities: [],
    isLoading: false,
  }),
}));

vi.mock('@/components/AddressGeocodeField', () => ({
  AddressGeocodeField: () => <div data-testid="address-geocode-stub" />,
}));

// 後 import (mock 前に import すると hoist 順で fail する).
import { OfficeForm } from '../OfficeForm';

describe('OfficeForm (Phase G-45)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('uses default operating_weekdays = [0..5] when initial is not provided', async () => {
    const onSubmit = vi.fn();
    render(<OfficeForm onSubmit={onSubmit} />);

    // 拠点名を入れて submit.
    fireEvent.change(screen.getByRole('textbox', { name: /拠点名/ }) as HTMLInputElement, {
      target: { value: 'g45-test-office' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: /カイポケ上の事業所名/ }), {
      target: { value: 'カイポケの事業所' },
    });
    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const arg = onSubmit.mock.calls[0]![0];
    expect(arg.name).toBe('g45-test-office');
    expect(arg.operating_weekdays).toEqual([0, 1, 2, 3, 4, 5]);
  });

  it('respects initial.operating_weekdays and passes it through onSubmit', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{
          name: 'tsuga',
          kaipoke_name: 'カイポケの事業所',
          operating_weekdays: [0, 1, 2, 3, 4],
        }}
        onSubmit={onSubmit}
      />,
    );

    // 初期値 [0..4] に応じた toggle 状態を検証 (Sat=5 / Sun=6 が unchecked).
    expect(screen.getByTestId('operating-weekdays-toggle-4').getAttribute('aria-checked')).toBe(
      'true',
    );
    expect(screen.getByTestId('operating-weekdays-toggle-5').getAttribute('aria-checked')).toBe(
      'false',
    );

    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0]![0].operating_weekdays).toEqual([0, 1, 2, 3, 4]);
  });

  it('toggling a weekday updates the payload before submit', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{
          name: 'mut',
          kaipoke_name: 'カイポケの事業所',
          operating_weekdays: [0, 1, 2, 3, 4, 5],
        }}
        onSubmit={onSubmit}
      />,
    );

    // 土曜 (=5) を外す.
    fireEvent.click(screen.getByTestId('operating-weekdays-toggle-5'));

    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0]![0].operating_weekdays).toEqual([0, 1, 2, 3, 4]);
  });

  it('blocks submit when operating_weekdays becomes empty (= 0 days)', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{ name: 'empty', kaipoke_name: 'カイポケの事業所', operating_weekdays: [0] }}
        onSubmit={onSubmit}
      />,
    );

    // 唯一の 月 toggle を外して 0 個状態にする.
    fireEvent.click(screen.getByTestId('operating-weekdays-toggle-0'));

    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });

    // validation error が表示されて onSubmit は呼ばれない.
    expect(onSubmit).not.toHaveBeenCalled();
    // 入力エラー Alert タイトルが見える.
    expect(screen.getByText('入力エラー')).toBeInTheDocument();
  });

  // Phase G-46.1: 未保存変更ガード用 onDirtyChange callback.
  it('notifies onDirtyChange when form values diverge from initial (G-46.1)', async () => {
    const onDirtyChange = vi.fn();
    render(
      <OfficeForm
        initial={{ name: 'g46-1-init', operating_weekdays: [0, 1, 2, 3, 4] }}
        onSubmit={vi.fn()}
        onDirtyChange={onDirtyChange}
      />,
    );

    // 初期 mount では false が一度 (= 初期スナップショットと一致).
    expect(onDirtyChange).toHaveBeenLastCalledWith(false);

    // 拠点名を変更 → true 通知.
    fireEvent.change(screen.getByRole('textbox', { name: /拠点名/ }) as HTMLInputElement, {
      target: { value: 'g46-1-changed' },
    });
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);

    // 元の値に戻すと再び false (= snapshot 一致).
    fireEvent.change(screen.getByRole('textbox', { name: /拠点名/ }) as HTMLInputElement, {
      target: { value: 'g46-1-init' },
    });
    expect(onDirtyChange).toHaveBeenLastCalledWith(false);
  });
});

describe('OfficeForm — 略称・並び順・カイポケ上の事業所名 (別の事業所へ提供する準備 #4)', () => {
  it('既存の値をそのまま送り返す (編集しても今の値は変わらない)', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{
          name: '都賀',
          code: 'TSUGA',
          short_label: '津',
          sort_order: 2,
          kaipoke_name: '(ST)よりより都賀支店',
        }}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.getByRole('textbox', { name: '略称' })).toHaveValue('津');
    expect(screen.getByRole('spinbutton', { name: '並び順' })).toHaveValue(2);
    expect(screen.getByRole('textbox', { name: /カイポケ上の事業所名/ })).toHaveValue(
      '(ST)よりより都賀支店',
    );

    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });
    const arg = onSubmit.mock.calls[0]![0];
    expect(arg.short_label).toBe('津');
    expect(arg.sort_order).toBe(2);
    expect(arg.kaipoke_name).toBe('(ST)よりより都賀支店');
  });

  it('空欄は null (略称は拠点名の 1 文字目・並び順は名前順)', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{
          name: '幕張',
          kaipoke_name: 'カイポケの事業所',
          short_label: '幕',
          sort_order: 3,
        }}
        onSubmit={onSubmit}
      />,
    );
    fireEvent.change(screen.getByRole('textbox', { name: '略称' }), { target: { value: '' } });
    fireEvent.change(screen.getByRole('spinbutton', { name: '並び順' }), {
      target: { value: '' },
    });
    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });
    // 使っている略称を消すときは確認してから保存する。
    expect(onSubmit).not.toHaveBeenCalled();
    const dialog = screen.getByTestId('short-label-confirm');
    expect(dialog).toHaveTextContent('拠点名の 1 文字目「幕」を使います');
    expect(dialog).toHaveTextContent('取り込むとコースを見分けられなくなります');
    await act(async () => {
      fireEvent.click(screen.getByTestId('short-label-confirm-ok'));
    });
    const arg = onSubmit.mock.calls[0]![0];
    expect(arg.short_label).toBeNull();
    expect(arg.sort_order).toBeNull();
  });

  it('カイポケ上の事業所名が空なら保存せず、欄のそばに出す', async () => {
    const onSubmit = vi.fn();
    render(<OfficeForm initial={{ name: '幕張', kaipoke_name: '' }} onSubmit={onSubmit} />);
    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(
      screen.getByText('カイポケ上の事業所名を入れてください（カイポケへの送信に要ります）'),
    ).toBeInTheDocument();
  });

  it('使っている略称を変えて「やめる」と保存しない', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{ name: '都賀', kaipoke_name: 'カイポケの事業所', short_label: '津' }}
        onSubmit={onSubmit}
      />,
    );
    fireEvent.change(screen.getByRole('textbox', { name: '略称' }), { target: { value: '都' } });
    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });
    expect(screen.getByTestId('short-label-confirm')).toHaveTextContent('新しい略称は「都」です');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'やめる' }));
    });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.queryByTestId('short-label-confirm')).toBeNull();
  });

  it('略称の無かった拠点に略称を入れるときは確認しない', async () => {
    const onSubmit = vi.fn();
    render(
      <OfficeForm
        initial={{ name: '幕張', kaipoke_name: 'カイポケの事業所' }}
        onSubmit={onSubmit}
      />,
    );
    fireEvent.change(screen.getByRole('textbox', { name: '略称' }), { target: { value: '幕' } });
    await act(async () => {
      fireEvent.submit(screen.getByRole('button', { name: '作成' }).closest('form')!);
    });
    expect(screen.queryByTestId('short-label-confirm')).toBeNull();
    expect(onSubmit.mock.calls[0]![0].short_label).toBe('幕');
  });
});
