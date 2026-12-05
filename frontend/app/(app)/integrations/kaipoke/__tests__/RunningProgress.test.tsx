/**
 * RunningProgress — 送っている途中の件数で、書けたか分からない行 (unknown) を
 * 「失敗」と出さず「結果不明（要目視）」で分けて出すことを固める。
 * (BE の _apply_counts が unknown を failed から引いて渡す)
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import type { LiveSnapshot } from '@/lib/schemas/integration';
import { RunningProgress } from '../_components/RunningProgress';

const base = {
  reachable: true,
  running: true,
  command: 'apply',
  processed: 3,
  total: 9,
  success: 1,
  failed: 1,
  skipped: 0,
} as unknown as LiveSnapshot;

describe('RunningProgress', () => {
  it('unknown があれば 結果不明 を失敗と別に出す', () => {
    render(<RunningProgress live={{ ...base, unknown: 2 }} stopPending={false} onStop={vi.fn()} />);
    const unknown = screen.getByText('結果不明 2 件（要目視）');
    expect(unknown.className).toContain('text-warning-strong');
    expect(unknown.className).not.toContain('text-error');
    expect(screen.getByText('失敗 1 件')).toBeInTheDocument();
  });

  it('unknown が無い古い RPA では今までどおり失敗だけ', () => {
    render(<RunningProgress live={base} stopPending={false} onStop={vi.fn()} />);
    expect(screen.getByText('失敗 1 件')).toBeInTheDocument();
    expect(screen.queryByText(/結果不明/)).not.toBeInTheDocument();
  });

  it('失敗が無く結果不明だけのときも出す', () => {
    render(
      <RunningProgress
        live={{ ...base, failed: 0, unknown: 1 }}
        stopPending={false}
        onStop={vi.fn()}
      />,
    );
    expect(screen.getByText('結果不明 1 件（要目視）')).toBeInTheDocument();
    expect(screen.queryByText(/失敗/)).not.toBeInTheDocument();
  });
});
