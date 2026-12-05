'use client';

/**
 * 月をまとめて送っている間の、ページの一番上の 1 行 (設計 renkei-page-redesign §3-6・§15)。
 * ［止める］は週の送信 1 つではなく、月をまとめて送る 1 回を止める (残りの週も送らない)。
 */
import type { MonthSendRun } from '@/lib/queries/monthSend';

import { EmergencyStopButton } from './EmergencyStopButton';
import { shortMonth } from './MonthSendPanel';

export function MonthSendBanner({
  run,
  stopPending,
  onStop,
  onGoTo,
}: {
  run: MonthSendRun;
  stopPending: boolean;
  onStop: () => void;
  onGoTo: () => void;
}) {
  const t = run.totals;
  const done = t.sent + t.failed + t.unknown;
  return (
    <div
      className="flex flex-wrap items-center gap-3 rounded-md border border-brand-primary/40 bg-brand-primary/5 px-4 py-2 text-sm"
      data-testid="month-send-banner"
      role="status"
    >
      <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-brand-primary" aria-hidden />
      <span className="text-text-primary">
        {run.stop_requested ? (
          <>{shortMonth(run.month)}の予定をまとめて送るのを止めています。</>
        ) : (
          <>
            いま{shortMonth(run.month)}の予定をまとめて送っています
            <span className="tnum">（送った {done} 件）</span>
            。終わるまで、ほかの書く操作は待ってください。
          </>
        )}
      </span>
      <span className="ml-auto flex items-center gap-3">
        <button
          type="button"
          className="text-sm font-medium text-brand-primary underline underline-offset-2"
          onClick={onGoTo}
        >
          そこへ行く
        </button>
        {!run.stop_requested && <EmergencyStopButton pending={stopPending} onConfirm={onStop} />}
      </span>
    </div>
  );
}
