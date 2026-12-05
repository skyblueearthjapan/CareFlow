/**
 * #印の場所へ、読み込みが落ち着いてから移る (/integrations/kaipoke#month-close・/integrations#voice-usage)。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';

import { useScrollToHash } from '../useScrollToHash';

let resizeCb: (() => void) | null = null;

class FakeResizeObserver {
  constructor(cb: () => void) {
    resizeCb = cb;
  }
  observe() {}
  disconnect() {
    resizeCb = null;
  }
}

function Probe({ ready }: { ready: boolean }) {
  useScrollToHash(ready, 1000);
  return <div id="month-close">月の締め</div>;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('ResizeObserver', FakeResizeObserver);
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) =>
    window.setTimeout(() => cb(0), 0),
  );
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id));
  Element.prototype.scrollIntoView = vi.fn();
  window.history.replaceState(null, '', '/integrations/kaipoke#month-close');
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.history.replaceState(null, '', '/');
});

describe('useScrollToHash', () => {
  it('ready になるまで動かず、なってから合わせ、高さが変わる間は合わせ直す', () => {
    const { rerender } = render(<Probe ready={false} />);
    act(() => vi.runOnlyPendingTimers());
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();

    rerender(<Probe ready />);
    act(() => vi.advanceTimersByTime(1));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);

    // 上の欄が読み込まれて伸びた
    act(() => resizeCb?.());
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(2);

    // 落ち着いた後は合わせない
    act(() => vi.advanceTimersByTime(1000));
    act(() => resizeCb?.());
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it('人がホイールで動かしたら、そこでやめる', () => {
    render(<Probe ready />);
    act(() => vi.advanceTimersByTime(1));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
    act(() => {
      window.dispatchEvent(new Event('wheel'));
    });
    act(() => resizeCb?.());
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
  });
});
