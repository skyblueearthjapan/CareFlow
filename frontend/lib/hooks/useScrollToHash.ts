'use client';

/**
 * 道の #印 (例 /integrations/kaipoke#month-close) の場所へ、読み込みが落ち着いてから移る。
 *
 * ページの上の欄が後から読み込まれて伸びると、ブラウザが最初に合わせた位置がずれる。
 * ready になってから合わせ、しばらく (settleMs) はページの高さが変わるたびに合わせ直す。
 * 人がホイール・指・キーで動かしたら、そこでやめる。
 */
import { useEffect } from 'react';

export function useScrollToHash(ready: boolean, settleMs = 2500): void {
  useEffect(() => {
    if (!ready || typeof window === 'undefined') return;
    const id = decodeURIComponent(window.location.hash.replace(/^#/, ''));
    if (!id) return;
    let stopped = false;
    const scroll = () => {
      if (stopped) return;
      document.getElementById(id)?.scrollIntoView({ block: 'start' });
    };
    const frame = window.requestAnimationFrame(scroll);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scroll) : null;
    ro?.observe(document.body);
    const stop = () => {
      stopped = true;
      ro?.disconnect();
    };
    const timer = window.setTimeout(stop, settleMs);
    const events = ['wheel', 'touchstart', 'keydown'] as const;
    for (const e of events) window.addEventListener(e, stop, { passive: true, once: true });
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
      for (const e of events) window.removeEventListener(e, stop);
      stop();
    };
  }, [ready, settleMs]);
}
