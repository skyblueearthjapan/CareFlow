import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { SyncedHScroll } from '../synced-h-scroll';

/** jsdom は PointerEvent を持たないので、素の Event に座標を載せて飛ばす。 */
function firePointer(
  el: Element,
  type: 'pointerdown' | 'pointermove' | 'pointerup',
  clientX: number,
  pointerId = 1,
) {
  const ev = new Event(type, { bubbles: true, cancelable: true });
  Object.assign(ev, { clientX, clientY: 10, pointerId, button: 0, isPrimary: true });
  fireEvent(el, ev);
}

/** jsdom はレイアウトを持たないので scrollWidth/clientWidth を固定する。 */
function mockSizes(scrollWidth: number, clientWidth: number) {
  Object.defineProperty(HTMLElement.prototype, 'scrollWidth', {
    configurable: true,
    get: () => scrollWidth,
  });
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get: () => clientWidth,
  });
}

describe('SyncedHScroll (案A: 上の1本に統一 + 空き部分ドラッグでパン)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    mockSizes(2400, 800);
  });
  afterEach(() => {
    mockSizes(0, 0);
  });

  it('本体はブラウザ既定バーを隠し、上のトラックだけ出す', () => {
    render(
      <SyncedHScroll data-testid="hs">
        <div>wide</div>
      </SyncedHScroll>,
    );
    const top = screen.getByTestId('hs-top-scrollbar');
    expect(top.className).toContain('h-3.5');
    const body = top.parentElement!.querySelector('.scrollbar-none');
    expect(body).not.toBeNull();
  });

  it('空き部分をドラッグすると横に動く(4px 未満は無視)', () => {
    render(
      <SyncedHScroll data-testid="hs">
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const body = screen.getByTestId('content').parentElement as HTMLDivElement;
    body.scrollLeft = 100;
    firePointer(body, 'pointerdown', 300, 1);
    firePointer(body, 'pointermove', 298, 1); // しきい値未満
    expect(body.scrollLeft).toBe(100);
    firePointer(body, 'pointermove', 250, 1);
    expect(body.scrollLeft).toBe(150); // 左へ 50px ドラッグ = 右へ 50px スクロール
    firePointer(body, 'pointerup', 0, 1);
  });

  it('ボタンやドラッグ要素の上ではパンしない', () => {
    render(
      <SyncedHScroll data-testid="hs">
        <div>
          <button type="button" data-testid="btn">
            操作
          </button>
          <span draggable="true" data-testid="grip">
            ⠿
          </span>
        </div>
      </SyncedHScroll>,
    );
    const btn = screen.getByTestId('btn');
    const body = btn.parentElement!.parentElement as HTMLDivElement;
    body.scrollLeft = 0;
    firePointer(btn, 'pointerdown', 300, 1);
    firePointer(body, 'pointermove', 200, 1);
    expect(body.scrollLeft).toBe(0);
    firePointer(screen.getByTestId('grip'), 'pointerdown', 300, 2);
    firePointer(body, 'pointermove', 200, 2);
    expect(body.scrollLeft).toBe(0);
  });

  it('初回だけヒントを出し、閉じると記憶される', () => {
    const { unmount } = render(
      <SyncedHScroll data-testid="hs">
        <div>wide</div>
      </SyncedHScroll>,
    );
    expect(screen.getByTestId('hs-hint')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('ヒントを閉じる'));
    expect(screen.queryByTestId('hs-hint')).not.toBeInTheDocument();
    unmount();
    render(
      <SyncedHScroll data-testid="hs">
        <div>wide</div>
      </SyncedHScroll>,
    );
    expect(screen.queryByTestId('hs-hint')).not.toBeInTheDocument();
  });
});

describe('SyncedHScroll の stickyHeader (縦に固定する見出し・2026-12-05)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    mockSizes(2400, 800);
  });
  afterEach(() => {
    mockSizes(0, 0);
  });

  it('見出しは上のバーと同じ sticky の箱に入り、バーの下に並ぶ', () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div data-testid="head">見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const box = screen.getByTestId('hs-sticky');
    expect(box.className).toContain('sticky');
    expect(box.className).toContain('top-0');
    const bar = screen.getByTestId('hs-top-scrollbar');
    // バー自身は sticky にしない (外の箱ごと固定する)。
    expect(bar.className).not.toContain('sticky');
    expect(box.firstElementChild).toBe(bar);
    const head = screen.getByTestId('hs-header');
    expect(box.contains(head)).toBe(true);
    expect(head.className).toContain('overflow-hidden');
    expect(head).toContainElement(screen.getByTestId('head'));
    // 本体は sticky の箱の外。
    expect(box.contains(screen.getByTestId('content'))).toBe(false);
    // ドラッグの当たり判定が見出しの下のセルを外すための印。
    expect(box.getAttribute('data-dnd-cover')).toBe('true');
  });

  it('本体を横に動かすと見出しも同じ位置へ動く (上のバーから動かしても同じ)', async () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div>見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const body = screen.getByTestId('content').parentElement as HTMLDivElement;
    const head = screen.getByTestId('hs-header');
    const bar = screen.getByTestId('hs-top-scrollbar');
    body.scrollLeft = 120;
    fireEvent.scroll(body);
    expect(head.scrollLeft).toBe(120);
    expect(bar.scrollLeft).toBe(120);
    // 往復ループ止め (次のフレームで解除) が外れるのを待つ。
    await new Promise((r) => requestAnimationFrame(() => r(null)));

    bar.scrollLeft = 300;
    fireEvent.scroll(bar);
    expect(body.scrollLeft).toBe(300);
    // 上のバーからの同期では本体の scroll が続いて起きる (jsdom では手で起こす)。
    fireEvent.scroll(body);
    expect(head.scrollLeft).toBe(300);
  });

  it('見出しの上の横ホイールは本体へ渡す', () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div>見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const body = screen.getByTestId('content').parentElement as HTMLDivElement;
    const head = screen.getByTestId('hs-header');
    body.scrollLeft = 10;
    // fireEvent は既定の動きが止められたら false を返す (= ブラウザの「戻る」に抜けない)。
    expect(fireEvent.wheel(head, { deltaX: 40 })).toBe(false);
    expect(body.scrollLeft).toBe(50);
  });

  it('見出しの上の横ホイールは行単位・画面単位も px に直して渡す', () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div>見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const body = screen.getByTestId('content').parentElement as HTMLDivElement;
    const head = screen.getByTestId('hs-header');
    body.scrollLeft = 0;
    fireEvent.wheel(head, { deltaX: 3, deltaMode: 1 }); // 3 行 = 48px
    expect(body.scrollLeft).toBe(48);
    fireEvent.wheel(head, { deltaX: 1, deltaMode: 2 }); // 1 画面 = 本体の見えている幅 800px
    expect(body.scrollLeft).toBe(848);
  });

  it('縦向きが主のホイールは見出しの上でも止めない (外側の縦スクロールに任せる)', () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div>見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    const body = screen.getByTestId('content').parentElement as HTMLDivElement;
    body.scrollLeft = 10;
    expect(fireEvent.wheel(screen.getByTestId('hs-header'), { deltaX: 2, deltaY: 30 })).toBe(true);
    expect(body.scrollLeft).toBe(10);
  });

  it('見出しと本体の箱は横の行き止まりで「戻る」に抜けない (overscroll-x-contain)', () => {
    render(
      <SyncedHScroll data-testid="hs" stickyHeader={<div>見出し</div>}>
        <div data-testid="content">wide</div>
      </SyncedHScroll>,
    );
    expect(screen.getByTestId('hs-header').className).toContain('overscroll-x-contain');
    expect(screen.getByTestId('content').parentElement!.className).toContain(
      'overscroll-x-contain',
    );
  });

  it('stickyHeader が無いときは今までどおり (バー自身が sticky・見出しの箱なし)', () => {
    render(
      <SyncedHScroll data-testid="hs">
        <div>wide</div>
      </SyncedHScroll>,
    );
    expect(screen.getByTestId('hs-top-scrollbar').className).toContain('sticky');
    expect(screen.queryByTestId('hs-sticky')).not.toBeInTheDocument();
    expect(screen.queryByTestId('hs-header')).not.toBeInTheDocument();
    expect(document.querySelector('[data-dnd-cover]')).toBeNull();
  });
});
