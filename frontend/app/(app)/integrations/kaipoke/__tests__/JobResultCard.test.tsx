/**
 * JobResultCard / JobProgressCard — 書けたか分からない行 (status=error) を
 * 「失敗」と出さず「結果不明（要目視）」で分けて数えることを固める。
 */
import * as React from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';

import type { KaipokeJob, LiveSnapshot } from '@/lib/schemas/integration';
import { JobResultCard } from '../_components/JobResultCard';
import { JobProgressCard } from '../_components/JobProgressCard';

function job(result: Record<string, unknown>): KaipokeJob {
  return {
    id: '00000000-0000-0000-0000-000000000001',
    job_type: 'push',
    status: 'completed',
    week_start: '2026-12-07',
    params: { op: 'apply' },
    result_summary: { result },
    completed_at: '2026-12-05T10:00:00Z',
    created_at: '2026-12-05T09:00:00Z',
    updated_at: '2026-12-05T10:00:00Z',
    items: [],
  } as KaipokeJob;
}

function stat(label: string): string {
  return within(
    screen.getByText(label, { selector: 'div' }).parentElement as HTMLElement,
  ).getAllByText(/^\d+$/)[0].textContent as string;
}

describe('JobResultCard', () => {
  it('明細から 失敗 / 結果不明 / スキップ を数え直し、理由は日本語で出す', () => {
    render(
      <JobResultCard
        job={job({
          success: 1,
          failed: 3, // RPA の failed は error の行も含む
          skipped: 0,
          details: [
            { user: 'A', date: '3', action: 'add', status: 'success', outcome: 'success' },
            {
              user: 'B',
              date: '4',
              action: 'edit',
              status: 'error',
              reason: 'register_failed',
              outcome: 'unknown',
              reason_label: '変更を送ったが、書けたか分からない（要目視）',
            },
            {
              user: 'C',
              date: '5',
              action: 'add',
              status: 'failed',
              reason: 'user_not_found',
              outcome: 'failed',
              reason_label: 'カイポケに利用者が見つからない（氏名表記の違い等）',
            },
            {
              user: 'D',
              date: '6',
              action: 'add',
              status: 'skipped',
              reason: 'not_attempted_page_broken',
              outcome: 'failed',
              reason_label: '前の行が書けたか分からないため送っていない',
            },
          ],
        })}
      />,
    );

    expect(stat('成功')).toBe('1');
    expect(stat('失敗')).toBe('2');
    expect(stat('結果不明（要目視）')).toBe('1');
    expect(stat('スキップ')).toBe('0');
    expect(screen.getByText('要対応 — 失敗2件・結果不明1件')).toBeInTheDocument();

    const row = screen.getByText('B').closest('tr') as HTMLElement;
    const status = within(row).getByText('結果不明（要目視）');
    expect(status.className).toContain('text-warning-strong');
    expect(status.className).not.toContain('text-error');
    expect(
      within(row).getByText('変更を送ったが、書けたか分からない（要目視）'),
    ).toBeInTheDocument();
    expect(screen.queryByText('register_failed')).not.toBeInTheDocument();
    expect(
      screen.getByText(/カイポケの画面で、書けているか確かめてから扱ってください/),
    ).toBeInTheDocument();
  });

  it('outcome の無い古い明細でも status=error は結果不明として出す', () => {
    render(
      <JobResultCard
        job={job({
          details: [{ user: 'B', date: '4', action: 'delete', status: 'error', reason: 'x' }],
        })}
      />,
    );
    expect(stat('失敗')).toBe('0');
    expect(stat('結果不明（要目視）')).toBe('1');
    expect(screen.queryByText(/未登録の可能性があります/)).not.toBeInTheDocument();
  });

  it('明細が無く unknown も無い古い結果は 3 つのまま', () => {
    render(<JobResultCard job={job({ success: 2, failed: 1, skipped: 0 })} />);
    expect(stat('失敗')).toBe('1');
    expect(screen.queryByText('結果不明（要目視）')).not.toBeInTheDocument();
  });
});

describe('JobProgressCard', () => {
  const base = {
    reachable: true,
    running: true,
    command: 'apply',
    processed: 3,
    total: 9,
    success: 1,
    failed: 1,
    skipped: 0,
    logs: [],
  } as unknown as LiveSnapshot;

  it('unknown があれば 結果不明 を別に出す', () => {
    render(<JobProgressCard live={{ ...base, unknown: 2 }} />);
    expect(stat('結果不明（要目視）')).toBe('2');
    expect(stat('失敗')).toBe('1');
  });

  it('unknown が無い古い RPA では今までどおり', () => {
    render(<JobProgressCard live={base} />);
    expect(screen.queryByText('結果不明（要目視）')).not.toBeInTheDocument();
  });
});
