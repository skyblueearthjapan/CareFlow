'use client';

/**
 * LegacyJobsList — 前の画面 (_legacy) のジョブ履歴。週・状態・種類で絞り込める。
 *
 * f6d21277 の KaipokeJobsList を戻したもの (renkei-old-screen-default-design-2026-12-07 §3-1・§3-4)。
 * ［fetch ジョブ登録］［push ジョブ登録］は戻さない (backend は「待ち」の行を作るだけで動かす仕組みが無い)。
 * やったことの名前・結果は今の言葉 (recordOpLabel・recordResultText) で出し、英語の状態は出さない。
 */
import { useState } from 'react';
import Link from 'next/link';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { PlanActualReportButton } from '@/components/integrations/PlanActualReportButton';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { isPlanActualJob, isReportableJob, jobMonth, recordOpLabel } from '@/lib/kaipokeOps';
import { KAIPOKE_JOB_STATUSES, KAIPOKE_JOB_TYPES } from '@/lib/schemas/integration';
import { useKaipokeJobs } from '@/lib/queries/integrations';

import { STATUS_TEXT, recordResultText } from '../../_components/KaipokeJobsList';

/** 種類の言い方 (push = らく助からカイポケへ・fetch = カイポケを読む／取り込む)。 */
export const JOB_TYPE_TEXT: Record<string, string> = {
  push: 'カイポケへ送る',
  fetch: 'カイポケを読む・取り込む',
};

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--';
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

export function LegacyJobsList() {
  const [weekStart, setWeekStart] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [typeFilter, setTypeFilter] = useState<string>('all');

  const { data, isLoading, isError } = useKaipokeJobs({
    weekStart: weekStart || undefined,
    status: statusFilter === 'all' ? undefined : statusFilter,
    type: typeFilter === 'all' ? undefined : typeFilter,
  });
  const jobs = data?.items;
  const total = data?.total ?? 0;

  return (
    <section className="space-y-4" data-testid="legacy-jobs-list">
      <header>
        <h2 className="font-serif text-xl font-bold text-text-primary">ジョブ履歴</h2>
        <p className="text-sm text-text-secondary">
          カイポケへ送った・カイポケを読んだ操作の記録です。［詳しく］で 1
          行ずつの結果を見られます。
        </p>
      </header>

      <Card className="p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <label className="text-sm">
            <span className="mb-1 block text-xs text-text-secondary">週のはじめの日</span>
            <Input
              type="date"
              value={weekStart}
              onChange={(e) => setWeekStart(e.target.value)}
              data-testid="legacy-jobs-week"
            />
          </label>
          <label className="text-sm">
            <span className="mb-1 block text-xs text-text-secondary">状態</span>
            <Select value={statusFilter} onValueChange={setStatusFilter}>
              <SelectTrigger data-testid="legacy-jobs-status">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">すべて</SelectItem>
                {KAIPOKE_JOB_STATUSES.map((s) => (
                  <SelectItem key={s} value={s}>
                    {STATUS_TEXT[s] ?? s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </label>
          <label className="text-sm">
            <span className="mb-1 block text-xs text-text-secondary">種類</span>
            <Select value={typeFilter} onValueChange={setTypeFilter}>
              <SelectTrigger data-testid="legacy-jobs-type">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">すべて</SelectItem>
                {KAIPOKE_JOB_TYPES.map((t) => (
                  <SelectItem key={t} value={t}>
                    {JOB_TYPE_TEXT[t] ?? t}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </label>
        </div>
      </Card>

      <Card className="p-4">
        {isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-3/4" />
          </div>
        ) : isError ? (
          <Alert variant="destructive">
            <AlertTitle>記録を読めませんでした</AlertTitle>
            <AlertDescription>少し待ってから、もう一度ページを開いてください。</AlertDescription>
          </Alert>
        ) : !jobs || jobs.length === 0 ? (
          <p className="text-sm text-text-muted">当てはまる記録はありません。</p>
        ) : (
          <div className="overflow-x-auto">
            <p className="mb-2 text-xs text-text-muted">全 {total} 件</p>
            <table className="w-full text-sm">
              <thead className="border-b border-border-default text-left text-text-secondary">
                <tr>
                  <th className="px-3 py-2 font-medium">内容</th>
                  <th className="px-3 py-2 font-medium">週</th>
                  <th className="px-3 py-2 font-medium">結果</th>
                  <th className="px-3 py-2 font-medium">始めた</th>
                  <th className="px-3 py-2 font-medium">終わった</th>
                  <th className="px-3 py-2 font-medium">
                    <span className="sr-only">詳しく・A4</span>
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
                      <td className="px-3 py-2">{recordOpLabel(job)}</td>
                      <td className="tnum px-3 py-2">{job.week_start}</td>
                      <td className="px-3 py-2">{recordResultText(job)}</td>
                      <td className="tnum px-3 py-2 text-text-secondary">
                        {fmtTime(job.started_at)}
                      </td>
                      <td className="tnum px-3 py-2 text-text-secondary">
                        {fmtTime(job.completed_at)}
                      </td>
                      <td className="px-3 py-2">
                        <span className="inline-flex items-center gap-3">
                          <Link
                            href={`/integrations/kaipoke/${job.id}`}
                            className="text-brand-primary hover:underline"
                          >
                            詳しく
                          </Link>
                          {isReportableJob(job) && <SyncReportButton jobId={job.id} />}
                          {planActualMonth && <PlanActualReportButton month={planActualMonth} />}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </section>
  );
}
