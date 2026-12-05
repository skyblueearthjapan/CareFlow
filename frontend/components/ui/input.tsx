import * as React from 'react';
import { cn } from '@/lib/utils';

/**
 * 絞り込みの並びの部品 (探す欄・選択・1 人を選ぶ部品・札) で光り方をそろえる：
 * 枠をブランド色にし、外に薄い輪を出す (search-ui-unify-design-2026-12-05 §2-1)。
 */
export const inputFocusCls =
  'focus-visible:outline-none focus-visible:border-brand-primary focus-visible:ring-2 focus-visible:ring-brand-primary-light';

export type InputProps = React.InputHTMLAttributes<HTMLInputElement>;

export const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ className, type = 'text', ...props }, ref) => (
    <input
      ref={ref}
      type={type}
      className={cn(
        'flex h-10 w-full rounded-md border border-border-default bg-bg-base px-3 py-2 text-sm text-text-primary placeholder:text-text-muted',
        inputFocusCls,
        'disabled:cursor-not-allowed disabled:opacity-50',
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = 'Input';
