'use client';

/**
 * カイポケ連携の画面を、前の画面 (old) と新しい画面 (new) のどちらで開くか
 * (設計 docs/plans/renkei-old-screen-default-design-2026-12-07.md §3-2)。
 *
 * - 人ごとにブラウザへ覚えさせる (localStorage `rakusuke.kaipoke.view`)。何も無ければ前の画面。
 * - URL に `?view=new` / `?view=old` があれば、その回だけその画面で開く (覚えた値は変えない)。
 *   スケジュールの帯から新しい画面の欄 (#trouble など) へ飛ぶリンクに使う。
 * - 切り替えのボタンで setView を呼ぶと覚えさせ、その回だけの指定 (?view=) は外す。
 *   `{ once: true }` を付けると覚えさせず、その回だけ切り替える (前の画面の「新しい画面で見る」)。
 *
 * 描く前 (ブラウザの値を読む前) は view が null。読み終えてから、どちらかを描く。
 */
import { useCallback, useEffect, useState } from 'react';

export type KaipokeView = 'old' | 'new';

export const KAIPOKE_VIEW_KEY = 'rakusuke.kaipoke.view';

function parseView(v: string | null | undefined): KaipokeView | null {
  return v === 'old' || v === 'new' ? v : null;
}

function readStored(): KaipokeView | null {
  try {
    return parseView(window.localStorage.getItem(KAIPOKE_VIEW_KEY));
  } catch {
    return null;
  }
}

export function useKaipokeView(): {
  view: KaipokeView | null;
  setView: (v: KaipokeView, opts?: { once?: boolean }) => void;
} {
  const [view, setViewState] = useState<KaipokeView | null>(null);

  useEffect(() => {
    const once = parseView(new URLSearchParams(window.location.search).get('view'));
    setViewState(once ?? readStored() ?? 'old');
  }, []);

  const setView = useCallback((v: KaipokeView, opts?: { once?: boolean }) => {
    if (opts?.once) {
      setViewState(v);
      return;
    }
    try {
      window.localStorage.setItem(KAIPOKE_VIEW_KEY, v);
    } catch {
      // 覚えさせられなくても (プライベートの窓など)、この回は切り替える。
    }
    const url = new URL(window.location.href);
    if (url.searchParams.has('view')) {
      url.searchParams.delete('view');
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
    }
    setViewState(v);
  }, []);

  return { view, setView };
}
