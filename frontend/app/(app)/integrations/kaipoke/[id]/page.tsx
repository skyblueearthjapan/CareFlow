'use client';

/**
 * /integrations/kaipoke/[id] — 「仕組みのようす」の記録の［詳しく］(renkei-page-redesign §3-5)。
 *
 * 1 回の操作の、やったこと・結果・押した人と、行ごとの結果と理由をふつうの言葉で出す。
 * 元の記録 (英語のまま) は、調べる人のために一番下の畳んだ欄にだけ置く。
 */
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useSession } from 'next-auth/react';

import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { isReportableJob, recordOpLabel } from '@/lib/kaipokeOps';
import { useCancelKaipokeJob, useKaipokeJob } from '@/lib/queries/integrations';
import type { KaipokeJob } from '@/lib/schemas/integration';

import {
  PROBLEM_TEXT,
  detailOutcome,
  itemProblem,
  itemReasonText,
  itemWhatText,
  recordResultText,
  recordTargetText,
  useWhoPressed,
} from '../../_components/KaipokeJobsList';
import { EmergencyStopButton } from '../_components/EmergencyStopButton';

function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

function isFinished(job: KaipokeJob): boolean {
  return job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled';
}

export default function KaipokeJobDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id;
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';

  const { data: job, isLoading, isError } = useKaipokeJob(id);
  const cancel = useCancelKaipokeJob();
  const whoPressed = useWhoPressed();

  const canStop = job && (job.status === 'pending' || job.status === 'running');
  const target = job ? recordTargetText(job) : null;

  return (
    <section className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="font-serif text-2xl font-bold text-text-primary">
          やったことの詳しい記録
          {job ? `：${recordOpLabel(job)}${target ? `（${target}）` : ''}` : ''}
        </h1>
        <div className="flex gap-2">
          <Button variant="outline" asChild>
            <Link href="/integrations/kaipoke">カイポケ連携の画面へ戻る</Link>
          </Button>
          {/* 終わった送る・取り込むは A4 の結果報告書を開ける */}
          {job && isReportableJob(job) && <SyncReportButton jobId={job.id} label="A4" size="md" />}
          {isAdmin && id && canStop && (
            <EmergencyStopButton pending={cancel.isPending} onConfirm={() => cancel.mutate(id)} />
          )}
        </div>
      </header>

      <Card className="p-5">
        {isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-8 w-2/3" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : isError ? (
          <Alert variant="destructive">
            <AlertTitle>記録を読めませんでした</AlertTitle>
            <AlertDescription>少し待ってから、もう一度ページを開いてください。</AlertDescription>
          </Alert>
        ) : !job ? (
          <p className="text-sm text-text-muted">この記録は見つかりません。</p>
        ) : (
          <div className="space-y-4">
            <dl className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <Field label="結果" value={recordResultText(job)} />
              <Field label="押した人" value={whoPressed(job)} />
              <Field label="対象" value={target ?? '—'} />
              <Field label="押した時刻" value={fmtDateTime(job.created_at)} />
              <Field label="始まり" value={fmtDateTime(job.started_at)} />
              <Field label="終わり" value={fmtDateTime(job.completed_at)} />
            </dl>

            <section>
              <h2 className="mb-2 font-serif text-lg font-bold text-text-primary">
                行ごとの結果（{job.items.length || resultDetails(job).length} 行）
              </h2>
              {job.items.length === 0 ? (
                <DetailRows job={job} />
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="border-b border-border-default text-left text-text-secondary">
                      <tr>
                        <th className="px-3 py-2 font-medium">番号</th>
                        <th className="px-3 py-2 font-medium">結果</th>
                        <th className="px-3 py-2 font-medium">中身</th>
                        <th className="px-3 py-2 font-medium">理由</th>
                      </tr>
                    </thead>
                    <tbody>
                      {job.items.map((item) => {
                        const p = itemProblem(item, isFinished(job));
                        return (
                          <tr
                            key={item.id}
                            className="border-b border-border-default last:border-0"
                          >
                            <td className="tnum px-3 py-2">{item.seq}</td>
                            <td
                              className={
                                p === 'failed'
                                  ? 'px-3 py-2 font-bold text-error'
                                  : p === 'unknown'
                                    ? 'px-3 py-2 font-bold text-warning-strong'
                                    : 'px-3 py-2 text-text-secondary'
                              }
                            >
                              {p
                                ? PROBLEM_TEXT[p]
                                : item.status === 'pending' || item.status === 'running'
                                  ? 'まだ'
                                  : '済み'}
                            </td>
                            <td className="tnum px-3 py-2">{itemWhatText(item)}</td>
                            <td className="px-3 py-2 text-text-secondary">
                              {p ? itemReasonText(item) : '—'}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <details className="rounded-md border border-border-default px-3 py-2">
              <summary className="cursor-pointer text-sm text-text-secondary">
                元の記録（調べる人向け）
              </summary>
              <pre className="mt-2 overflow-x-auto whitespace-pre-wrap rounded bg-bg-muted p-2 text-xs">
                {JSON.stringify(
                  {
                    id: job.id,
                    job_type: job.job_type,
                    status: job.status,
                    week_start: job.week_start,
                    params: job.params,
                    result_summary: job.result_summary,
                  },
                  null,
                  2,
                )}
              </pre>
            </details>
          </div>
        )}

        {cancel.isError && (
          <Alert variant="destructive" className="mt-4">
            <AlertTitle>止められませんでした</AlertTitle>
            <AlertDescription>
              もう終わっているかもしれません。ページを開き直して、結果を確かめてください。
            </AlertDescription>
          </Alert>
        )}
      </Card>
    </section>
  );
}

/** カイポケから返った明細 (result.details)。BE が各行に outcome と reason_label を足して返す。 */
function resultDetails(job: KaipokeJob): Array<Record<string, unknown>> {
  const result = ((job.result_summary ?? {}) as Record<string, unknown>).result as
    | Record<string, unknown>
    | undefined;
  const raw = result?.details;
  return Array.isArray(raw)
    ? (raw as Array<Record<string, unknown>>).filter(
        (d) => !!d && typeof d === 'object' && typeof d.status === 'string',
      )
    : [];
}

/**
 * 行の結果を残していない古い記録は、カイポケから返った明細で出す
 * (結果と理由は A4・通知と同じ決まり。BE の sync_report_items.classify_apply_detail)。
 */
function DetailRows({ job }: { job: KaipokeJob }) {
  const details = resultDetails(job);
  if (details.length === 0) {
    return <p className="text-sm text-text-muted">行ごとの結果は残っていません。</p>;
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="border-b border-border-default text-left text-text-secondary">
          <tr>
            <th className="px-3 py-2 font-medium">結果</th>
            <th className="px-3 py-2 font-medium">中身</th>
            <th className="px-3 py-2 font-medium">理由</th>
          </tr>
        </thead>
        <tbody>
          {details.map((d, i) => {
            const o = detailOutcome(d);
            const label = typeof d.reason_label === 'string' ? d.reason_label : '';
            const what = [d.date ? `${String(d.date)}日` : '', String(d.user ?? d.staff ?? '')]
              .filter(Boolean)
              .join(' ');
            return (
              <tr key={i} className="border-b border-border-default last:border-0">
                <td
                  className={
                    o === 'failed'
                      ? 'px-3 py-2 font-bold text-error'
                      : o === 'unknown'
                        ? 'px-3 py-2 font-bold text-warning-strong'
                        : 'px-3 py-2 text-text-secondary'
                  }
                >
                  {o === 'success' ? '済み' : PROBLEM_TEXT[o]}
                </td>
                <td className="tnum px-3 py-2">{what || '（中身が分かりません）'}</td>
                <td className="px-3 py-2 text-text-secondary">
                  {o === 'success' ? '—' : label && !/[A-Za-z]/.test(label) ? label : '—'}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs font-medium text-text-secondary">{label}</dt>
      <dd className="mt-1 text-sm text-text-primary">{value}</dd>
    </div>
  );
}
