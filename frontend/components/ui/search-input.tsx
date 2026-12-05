'use client';

/**
 * 一覧の画面で共通に使う探す欄 (設計 search-ui-unify-design-2026-12-05 §2-1)。
 *
 * - 左に虫めがね、文字があるときだけ右に × (押すと待たずに空にする)。
 * - `onChange` は打ち終わって `debounceMs` (既定 300ms) 待ってから呼ぶ。
 *   空にしたとき (× でも、消して空になったときでも) は待たずにすぐ呼ぶ (一覧をすぐ戻す)。
 *   `debounceMs={0}` なら打つたびにすぐ呼ぶ (画面の側で待ちを持っているとき用)。
 * - 外から `value` が変わったら (「絞り込みを解除」など) 入力も合わせる。
 * - 置き場所は並びの左端。箱は `relative flex-1 min-w-[220px]` (className で変えられる)。
 */
import * as React from 'react';
import { Search, X } from 'lucide-react';

import { cn } from '@/lib/utils';

export const SEARCH_DEBOUNCE_MS = 300;

export interface SearchInputProps
  extends Omit<React.InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'size'> {
  /** 絞り込みに使っている文字 (onChange で最後に流した値)。 */
  value: string;
  /** 待った後 (× のときはすぐ) に呼ぶ。 */
  onChange: (value: string) => void;
  debounceMs?: number;
  /** `sm` は h-8・13px (訪問記録の小さめの並び用)。 */
  size?: 'default' | 'sm';
  /** 外側の箱 (幅・並びの調整)。 */
  className?: string;
  inputClassName?: string;
  /** × ボタンの読み上げ名。 */
  clearAriaLabel?: string;
}

export const SearchInput = React.forwardRef<HTMLInputElement, SearchInputProps>(
  (
    {
      value,
      onChange,
      debounceMs = SEARCH_DEBOUNCE_MS,
      size = 'default',
      className,
      inputClassName,
      clearAriaLabel = '検索の文字を消す',
      disabled,
      ...inputProps
    },
    ref,
  ) => {
    const [text, setText] = React.useState(value);
    const lastEmitted = React.useRef(value);
    const onChangeRef = React.useRef(onChange);
    onChangeRef.current = onChange;
    const innerRef = React.useRef<HTMLInputElement | null>(null);
    React.useImperativeHandle(ref, () => innerRef.current as HTMLInputElement);

    // 外から値が変わった (解除ボタンなど) → 入力も合わせる。
    React.useEffect(() => {
      if (value !== lastEmitted.current) {
        lastEmitted.current = value;
        setText(value);
      }
    }, [value]);

    // 打ち終わって待ってから流す。
    React.useEffect(() => {
      if (debounceMs <= 0 || text === lastEmitted.current) return;
      const id = window.setTimeout(() => {
        lastEmitted.current = text;
        onChangeRef.current(text);
      }, debounceMs);
      return () => window.clearTimeout(id);
    }, [text, debounceMs]);

    const emitNow = (next: string) => {
      lastEmitted.current = next;
      onChangeRef.current(next);
    };

    const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
      const next = e.target.value;
      setText(next);
      if (debounceMs <= 0) emitNow(next);
      // 空になったら待たない (一覧をすぐ元に戻す)。まだ何も流していなければ呼ばない。
      else if (next === '' && lastEmitted.current !== '') emitNow('');
    };

    const clear = () => {
      setText('');
      // 待っている途中の文字は流さない (effect は text === lastEmitted で何もしない)。
      emitNow('');
      innerRef.current?.focus();
    };

    const sm = size === 'sm';

    return (
      <div className={cn('relative min-w-[220px] flex-1', className)}>
        <Search
          aria-hidden="true"
          className={cn(
            'pointer-events-none absolute top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted',
            sm ? 'left-2.5' : 'left-3',
          )}
        />
        <input
          ref={innerRef}
          type="search"
          value={text}
          onChange={handleChange}
          disabled={disabled}
          className={cn(
            'flex w-full rounded-md border border-border-default bg-bg-base text-text-primary placeholder:text-text-muted',
            'focus-visible:outline-none focus-visible:border-brand-primary focus-visible:ring-2 focus-visible:ring-brand-primary-light',
            'disabled:cursor-not-allowed disabled:opacity-50',
            // ブラウザ既定の × は出さない (自前の × とそろえる)。
            '[&::-webkit-search-cancel-button]:appearance-none',
            sm ? 'h-8 pl-8 pr-8 text-[13px]' : 'h-10 py-2 pl-9 pr-9 text-sm',
            inputClassName,
          )}
          {...inputProps}
        />
        {text && !disabled ? (
          <button
            type="button"
            onClick={clear}
            aria-label={clearAriaLabel}
            className={cn(
              'absolute top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-sm text-text-muted hover:text-text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-primary',
              sm ? 'right-1' : 'right-2',
            )}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        ) : null}
      </div>
    );
  },
);
SearchInput.displayName = 'SearchInput';
