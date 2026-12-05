'use client';

/**
 * KaipokeJobsList — 連携の画面「仕組みのようす」の「最近やったことの記録」
 * (設計 renkei-page-redesign-design-2026-12-05.md §3-5)。
 *
 * 押した操作を、日時・やったこと・結果・A4 の表で出す。結果はふつうの言葉と件数で書き、
 * 英語の状態 (completed / failed など) やロボットの手順のログは出さない。
 * 前にあった［fetch ジョブ登録］［push ジョブ登録］は使っていないので外した (12/5)。
 */
import { useState } from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { PlanActualReportButton } from '@/components/integrations/PlanActualReportButton';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { isPlanActualJob, isReportableJob, jobMonth, recordOpLabel } from '@/lib/kaipokeOps';
import type { KaipokeJob } from '@/lib/schemas/integration';
import { useKaipokeJobs } from '@/lib/queries/integrations';

const PAGE = 20;

const STATUS_TEXT: Record<string, string> = {
  completed: '済み',
  failed: '失敗',
  running: '動いています',
  pending: '待っています',
  cancelled: '止めました',
};

function num(v: unknown): number | null {
  return typeof v === 'number' ? v : null;
}

/** 結果を「済み 172 件・失敗 2 件」のように言葉と件数で書く。 */
export function recordResultText(job: Pick<KaipokeJob, 'status' | 'result_summary'>): string {
  const base = STATUS_TEXT[job.status] ?? '分かりません';
  const summary = (job.result_summary ?? {}) as Record<string, unknown>;
  const result = (summary.result ?? {}) as Record<string, unknown>;
  const success = num(result.success);
  const failed = num(result.failed);
  const skipped = num(result.skipped);
  const parts = [job.status === 'completed' && success !== null ? `済み ${success} 件` : base];
  if (failed !== null && failed > 0) parts.push(`失敗 ${failed} 件`);
  if (skipped !== null && skipped > 0) parts.push(`飛ばした ${skipped} 件`);
  return parts.join('・');
}

function whenText(job: KaipokeJob): string {
  const d = new Date(job.completed_at ?? job.started_at ?? job.created_at);
  if (Number.isNaN(d.getTime())) return '--';
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

export function KaipokeJobsList() {
  const [limit, setLimit] = useState(PAGE);
  const { data, isLoading, isError } = useKaipokeJobs({ limit });
  const jobs = data?.items;
  const total = data?.total ?? 0;

  return (
    <section className="space-y-3" data-testid="recent-records">
      <h3 className="text-base font-bold text-text-primary">最近やったことの記録</h3>
      {isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-3/4" />
        </div>
      ) : isError ? (
        <Alert variant="destructive">
          <AlertTitle>記録を読めませんでした</AlertTitle>
          <AlertDescription>少し待ってから、もう一度ページを開いてください。</AlertDescription>
        </Alert>
      ) : !jobs || jobs.length === 0 ? (
        <p className="text-sm text-text-muted">まだ記録はありません。</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-border-default text-left text-text-secondary">
              <tr>
                <th className="px-3 py-2 font-medium">日時</th>
                <th className="px-3 py-2 font-medium">やったこと</th>
                <th className="px-3 py-2 font-medium">結果</th>
                <th className="px-3 py-2 font-medium">
                  <span className="sr-only">A4</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => {
                // 予定と実績の見比べは月ごとの専用の A4 (jobs/{id}/report ではない)。
                const planActualMonth =
                  isPlanActualJob(job) && job.status === 'completed' ? jobMonth(job) : null;
                return (
                  <tr key={job.id} className="border-b border-border-default last:border-0">
                    <td className="tnum whitespace-nowrap px-3 py-2 text-text-secondary">
                      {whenText(job)}
                    </td>
                    <td className="px-3 py-2 text-text-primary">{recordOpLabel(job)}</td>
                    <td
                      className={
                        job.status === 'failed'
                          ? 'px-3 py-2 font-bold text-error'
                          : 'px-3 py-2 text-text-secondary'
                      }
                    >
                      {recordResultText(job)}
                    </td>
                    <td className="px-3 py-2">
                      {isReportableJob(job) && (
                        <SyncReportButton jobId={job.id} label="A4" className="h-7 px-2 text-xs" />
                      )}
                      {planActualMonth && (
                        <PlanActualReportButton
                          month={planActualMonth}
                          label="A4"
                          className="h-7 px-2 text-xs"
                        />
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {total > jobs.length && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="mt-2"
              onClick={() => setLimit((n) => n + PAGE)}
            >
              もっと見る
            </Button>
          )}
        </div>
      )}
    </section>
  );
}
