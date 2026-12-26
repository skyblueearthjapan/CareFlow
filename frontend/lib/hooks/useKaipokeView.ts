'use client';

/**
 * カイポケ連携の画面を、前の画面 (old) と新しい画面 (new) のどちらで開くか
 * (設計 docs/plans/renkei-old-screen-default-design-2026-12-07.md §3-2)。
 *
 * - 人ごとにブラウザへ覚えさせる (localStorage `rakusuke.kaipoke.view`)。何も無ければ前の画面。
 * - URL に `?view=new` / `?view=old` があれば、その回だけその画面で開く (覚えた値は変えない)。
 *   スケジュールの帯から新しい画面の欄 (#trouble など) へ飛ぶリンクに使う。
 *   同じページのまま URL が変わったとき (リンクで ?view= だけ変わったなど) も、それに付いていく。
 * - 切り替えのボタンで setView を呼ぶと覚えさせ、その回だけの指定 (?view=) は外す。
 *   `{ once: true }` を付けると覚えさせず、その回だけ切り替える (前の画面の「新しい画面で見る」)。
 *
 * 描く前 (ブラウザの値を読む前) は view が null。読み終えてから、どちらかを描く。
 */
import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';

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
  const searchParams = useSearchParams();
  // 覚えた画面 (その回だけの切り替えも含む)。ブラウザの値を読み終えるまでは null。
  // 同じ値を選び直しても描き直すよう、毎回新しい入れ物にする (?view= を外した後の URL を読み直すため)。
  const [chosen, setChosen] = useState<{ view: KaipokeView } | null>(null);

  useEffect(() => {
    setChosen({ view: readStored() ?? 'old' });
  }, []);

  const setView = useCallback((v: KaipokeView, opts?: { once?: boolean }) => {
    if (opts?.once) {
      setChosen({ view: v });
      return;
    }
    try {
      window.localStorage.setItem(KAIPOKE_VIEW_KEY, v);
    } catch {
      // 覚えさせられなくても (プライベートの窓など)、この回は切り替える。
    }
    const url = new URL(window.location.href);
    // ?month= (「新しい画面で見る」から)・?week= (スケジュールの「保存した CSV を読み込む」から) は
    // 1 回だけの指定なので、切り替えたら一緒に外す
    const once = ['view', 'month', 'week'].filter((k) => url.searchParams.has(k));
    if (once.length > 0) {
      once.forEach((k) => url.searchParams.delete(k));
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
    }
    setChosen({ view: v });
  }, []);

  if (chosen === null) return { view: null, setView };
  // 読み終えた後 (ブラウザの中) だけ URL を見る。useSearchParams は Next のルーターの外
  // (試験など) では null なので、そのときは今の URL を読む。
  const search = searchParams ?? new URLSearchParams(window.location.search);
  return { view: parseView(search.get('view')) ?? chosen.view, setView };
}
