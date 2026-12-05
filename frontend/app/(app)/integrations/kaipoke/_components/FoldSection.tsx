'use client';

/**
 * FoldSection — 連携の画面の畳む欄（「困ったとき」「仕組みのようす」）。
 *
 * 開け閉めはページが持つ (動いている操作の［そこへ行く］で開けるため)。中身は一度開いたら
 * 描いたままにし、閉じても入力や読み込みの途中を失わない。開くまでは描かない
 * (開かない限り、その欄の問い合わせは飛ばない)。
 */
import { useState, type ReactNode } from 'react';

/** #印 → 開く畳んだ欄 (#trouble・#trouble-replace は「困ったとき」、#system は「仕組みのようす」)。 */
export function foldForHash(hash: string): 'trouble' | 'system' | null {
  const id = decodeURIComponent(hash.replace(/^#/, ''));
  if (id === 'trouble' || id.startsWith('trouble-')) return 'trouble';
  if (id === 'system' || id.startsWith('system-')) return 'system';
  return null;
}

export function FoldSection({
  id,
  title,
  summary,
  open,
  onOpenChange,
  children,
}: {
  id: string;
  title: string;
  /** 閉じているときに見出しの横に出す中身の一覧。 */
  summary: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
}) {
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);

  return (
    <section
      id={id}
      className="scroll-mt-4 rounded-lg border border-border-default bg-bg-base"
      data-testid={`fold-${id}`}
    >
      <h2>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={`${id}-body`}
          onClick={() => onOpenChange(!open)}
          className="flex w-full flex-wrap items-baseline gap-x-3 gap-y-1 px-5 py-4 text-left"
        >
          <span className="font-serif text-lg font-bold text-text-primary">
            {open ? '▾' : '▸'} {title}
          </span>
          <span className="text-sm font-normal text-text-muted">{summary}</span>
        </button>
      </h2>
      {mounted && (
        <div id={`${id}-body`} hidden={!open} className="border-t border-border-default p-5">
          {children}
        </div>
      )}
    </section>
  );
}
