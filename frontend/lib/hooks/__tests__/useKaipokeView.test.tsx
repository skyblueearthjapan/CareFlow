/**
 * useKaipokeView — カイポケ連携の画面の切り替え
 * (docs/plans/renkei-old-screen-default-design-2026-12-07.md §3-2・§6)。
 *
 * 固定したいこと:
 *   1. 何も覚えていなければ前の画面 (old)。
 *   2. setView で覚え、開き直しても覚えている。
 *   3. ?view=new / ?view=old はその回だけで、覚えた値を変えない。
 *   4. setView を呼ぶと、その回だけの指定 (?view=) を URL から外す (#印は残す)。
 *   5. 同じページのまま ?view= が変わったら、それに付いていく (useSearchParams)。
 *   6. 描く前 (サーバーで描くとき) は null。
 */
import { act, renderHook } from '@testing-library/react';
import { renderToString } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// useSearchParams は Next のルーターの外では null。既定は null (今の URL を読む) にし、
// 付いていく試験だけ値を渡す。
const nav = vi.hoisted(() => ({ params: null as URLSearchParams | null }));
vi.mock('next/navigation', () => ({ useSearchParams: () => nav.params }));

import { KAIPOKE_VIEW_KEY, useKaipokeView } from '@/lib/hooks/useKaipokeView';

beforeEach(() => {
  nav.params = null;
  window.localStorage.clear();
  window.history.replaceState(null, '', '/integrations/kaipoke');
});

describe('useKaipokeView', () => {
  it('何も覚えていなければ前の画面', () => {
    const { result } = renderHook(() => useKaipokeView());
    expect(result.current.view).toBe('old');
  });

  it('setView で覚え、開き直しても覚えている', () => {
    const first = renderHook(() => useKaipokeView());
    act(() => first.result.current.setView('new'));
    expect(first.result.current.view).toBe('new');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('new');
    first.unmount();

    const again = renderHook(() => useKaipokeView());
    expect(again.result.current.view).toBe('new');
  });

  it('?view=new はその回だけで、覚えた値を変えない', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'old');
    window.history.replaceState(null, '', '/integrations/kaipoke?view=new#trouble');
    const once = renderHook(() => useKaipokeView());
    expect(once.result.current.view).toBe('new');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('old');
    once.unmount();

    window.history.replaceState(null, '', '/integrations/kaipoke');
    const next = renderHook(() => useKaipokeView());
    expect(next.result.current.view).toBe('old');
  });

  it('?view=old でも、その回だけ前の画面で開く', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'new');
    window.history.replaceState(null, '', '/integrations/kaipoke?view=old');
    const { result } = renderHook(() => useKaipokeView());
    expect(result.current.view).toBe('old');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('new');
  });

  it('覚えた値が壊れていれば前の画面', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'something');
    const { result } = renderHook(() => useKaipokeView());
    expect(result.current.view).toBe('old');
  });

  it('setView を呼ぶと ?view= を URL から外し、#印は残す', () => {
    window.history.replaceState(null, '', '/integrations/kaipoke?view=new#trouble');
    const { result } = renderHook(() => useKaipokeView());
    act(() => result.current.setView('old'));
    expect(result.current.view).toBe('old');
    expect(window.location.search).toBe('');
    expect(window.location.hash).toBe('#trouble');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('old');
  });

  it('setView を呼ぶと ?month=・?week= (1 回だけの指定) も一緒に外す', () => {
    window.history.replaceState(
      null,
      '',
      '/integrations/kaipoke?view=new&month=2026-12&week=2026-12-21#prep-step-2',
    );
    const { result } = renderHook(() => useKaipokeView());
    act(() => result.current.setView('old'));
    expect(window.location.search).toBe('');
    expect(window.location.hash).toBe('#prep-step-2');
  });

  it('同じページのまま ?view= が変わると、それに付いていく (覚えた値は変えない)', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'old');
    nav.params = new URLSearchParams('');
    const { result, rerender } = renderHook(() => useKaipokeView());
    expect(result.current.view).toBe('old');

    nav.params = new URLSearchParams('view=new');
    rerender();
    expect(result.current.view).toBe('new');

    nav.params = new URLSearchParams('');
    rerender();
    expect(result.current.view).toBe('old');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('old');
  });

  it('描く前 (サーバーで描くとき) は null で、URL もブラウザの値も読まない', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'new');
    nav.params = new URLSearchParams('view=new');
    function Probe() {
      return <span>{String(useKaipokeView().view)}</span>;
    }
    expect(renderToString(<Probe />)).toContain('null');
  });

  it('{ once: true } は覚えさせず、その回だけ切り替える', () => {
    window.localStorage.setItem(KAIPOKE_VIEW_KEY, 'old');
    const { result } = renderHook(() => useKaipokeView());
    act(() => result.current.setView('new', { once: true }));
    expect(result.current.view).toBe('new');
    expect(window.localStorage.getItem(KAIPOKE_VIEW_KEY)).toBe('old');
  });
});
