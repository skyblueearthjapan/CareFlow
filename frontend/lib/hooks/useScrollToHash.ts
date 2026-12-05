'use client';

/**
 * 道の #印 (例 /integrations/kaipoke#month-close) の場所へ、読み込みが落ち着いてから移る。
 *
 * ページの上の欄が後から読み込まれて伸びると、ブラウザが最初に合わせた位置がずれる。
 * ready になってから合わせ、しばらく (settleMs) はページの高さが変わるたびに合わせ直す。
 * 人がホイール・指・キーで動かしたら、そこでやめる。スクロールバーをつかんだとき (押した時点) や、
 * こちらが合わせた位置から人が動かしたとき (#印の場所が合わせた所から動いた) もやめる。
 */
import { useEffect } from 'react';

export function useScrollToHash(ready: boolean, settleMs = 2500): void {
  useEffect(() => {
    if (!ready || typeof window === 'undefined') return;
    const id = decodeURIComponent(window.location.hash.replace(/^#/, ''));
    if (!id) return;
    let stopped = false;
    // こちらが合わせた直後の、#印の場所の画面の上からの位置。
    let alignedTop: number | null = null;
    const scroll = () => {
      if (stopped) return;
      const el = document.getElementById(id);
      if (!el) return;
      el.scrollIntoView({ block: 'start' });
      alignedTop = el.getBoundingClientRect().top;
    };
    const frame = window.requestAnimationFrame(scroll);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scroll) : null;
    ro?.observe(document.body);
    const stop = () => {
      stopped = true;
      ro?.disconnect();
    };
    // 合わせた所から #印の場所が動いたスクロールは人のもの (こちらの scrollIntoView では動かない)。
    const onScroll = () => {
      if (stopped || alignedTop === null) return;
      const el = document.getElementById(id);
      if (el && Math.abs(el.getBoundingClientRect().top - alignedTop) > 2) stop();
    };
    const timer = window.setTimeout(stop, settleMs);
    const events = ['wheel', 'touchstart', 'keydown'] as const;
    for (const e of events) window.addEventListener(e, stop, { passive: true, once: true });
    // スクロールバーをつかむ・ページを押す。
    const pressEvents = ['pointerdown', 'mousedown'] as const;
    for (const e of pressEvents) document.addEventListener(e, stop, { passive: true, once: true });
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
      for (const e of events) window.removeEventListener(e, stop);
      for (const e of pressEvents) document.removeEventListener(e, stop);
      window.removeEventListener('scroll', onScroll);
      stop();
    };
  }, [ready, settleMs]);
}
