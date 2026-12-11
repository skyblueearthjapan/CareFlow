/**
 * ダッシュボード (管理者だけ) の「キャンセル見込み」と「職員ごとのキャンセル率」。
 * 月を選ぶと両方がその月になる。staff ロールの画面には置かない (page.tsx で出し分け)。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4・§5。
 */
'use client';

import * as React from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { todayJst } from '@/lib/dashboard-period';
import { addMonths, fmtMonthJp } from '@/lib/leave-sheet';

import { CancelCandidateList } from './CancelCandidateList';
import { CancelRatesTable } from './CancelRatesTable';

export function CancelSection() {
  const thisMonth = todayJst().slice(0, 7);
  const [month, setMonth] = React.useState(thisMonth);

  return (
    <section className="space-y-3" aria-label="キャンセル見込みとキャンセル率">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-text-secondary">キャンセルを見る月</span>
        {/* 月の前後のボタンと月の名前は狭い画面でも 1 行にまとめる。 */}
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label="前の月"
            onClick={() => setMonth((m) => addMonths(m, -1))}
          >
            <ChevronLeft className="h-4 w-4" />
          </Button>
          <span
            className="min-w-[7rem] text-center text-sm font-bold tnum"
            data-testid="cancel-month"
          >
            {fmtMonthJp(month)}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label="次の月"
            disabled={month >= thisMonth}
            onClick={() => setMonth((m) => addMonths(m, 1))}
          >
            <ChevronRight className="h-4 w-4" />
          </Button>
        </div>
      </div>
      <CancelCandidateList month={month} />
      <CancelRatesTable month={month} />
    </section>
  );
}
