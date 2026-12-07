'use client';

/**
 * JobResultCard — 前の画面 (_legacy) の、直近の操作の結果の札。操作が終わると自動で出る。
 *
 * f6d21277 の JobResultCard を戻したもの (renkei-old-screen-default-design-2026-12-07 §3-1・§3-5)。
 * 件数は「仕組みのようす」の記録と同じ数え方 (recordCounts) にし、結果不明（要目視）を
 * 失敗と分けて数える (送り直すと二重になるため・12/5 の決定 26c5dc65 と同じ)。
 * 英語の状態 (completed など) は出さず、今の言葉 (済み・失敗・止めました) で出す。
 */
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { recordOpLabel } from '@/lib/kaipokeOps';
import type { KaipokeJob } from '@/lib/schemas/integration';

import {
  type ItemProblem,
  PROBLEM_TEXT,
  STATUS_TEXT,
  detailOutcome,
  detailReasonText,
  detailWhatText,
  itemProblem,
  itemReasonText,
  itemWhatText,
  jobFailureText,
  recordCounts,
  resultDetails,
} from '../../_components/KaipokeJobsList';

interface Problem {
  key: string;
  p: ItemProblem;
  what: string;
  reason: string;
}

/** 人が見る行 (失敗・結果不明・飛ばした)。行の結果が無ければ、カイポケから返った明細から拾う。 */
function problemsOf(job: KaipokeJob): Problem[] {
  const items = job.items ?? [];
  if (items.length > 0) {
    return items.flatMap((it) => {
      const p = itemProblem(it, true);
      return p ? [{ key: it.id, p, what: itemWhatText(it), reason: itemReasonText(it) }] : [];
    });
  }
  return resultDetails(job).flatMap((d, i) => {
    const o = detailOutcome(d);
    return o === 'success'
      ? []
      : [
          {
            key: `d${i}`,
            p: o,
            what: detailWhatText(d) || '（中身が分かりません）',
            reason: detailReasonText(d, o),
          },
        ];
  });
}

export function JobResultCard({ job }: { job: KaipokeJob }) {
  const summary = (job.result_summary ?? {}) as Record<string, unknown>;
  const result = (summary.result ?? {}) as Record<string, unknown>;
  const rowCount = typeof result.row_count === 'number' ? result.row_count : null;
  const { success, failed, unknown, skipped } = recordCounts(job);
  const hasBreakdown = success !== null || failed !== null || unknown !== null || skipped !== null;
  const problems = problemsOf(job);

  const statusVariant =
    job.status === 'completed'
      ? 'success'
      : job.status === 'failed'
        ? 'destructive'
        : job.status === 'cancelled'
          ? 'warning'
          : 'secondary';

  return (
    <Card className="p-5" data-testid="legacy-job-result">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-serif text-lg font-bold text-text-primary">
          直近の結果 — {recordOpLabel(job)}
        </h2>
        <Badge variant={statusVariant}>{STATUS_TEXT[job.status] ?? '分かりません'}</Badge>
      </div>

      {job.status === 'failed' && (
        <Alert variant="destructive" className="mb-3">
          <AlertTitle>うまくいきませんでした</AlertTitle>
          <AlertDescription>{jobFailureText(job)}</AlertDescription>
        </Alert>
      )}

      {hasBreakdown ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <ResultStat id="success" label="済み" value={success} tone="success" />
          <ResultStat id="failed" label="失敗" value={failed} tone="error" />
          <ResultStat id="unknown" label="結果不明（要目視）" value={unknown} tone="warning" />
          <ResultStat id="skipped" label="飛ばした" value={skipped} tone="muted" />
        </div>
      ) : rowCount !== null ? (
        <p className="text-sm text-text-secondary">
          読んだ件数: <span className="font-mono font-medium text-text-primary">{rowCount}</span> 行
        </p>
      ) : (
        <p className="text-sm text-text-muted">この操作には、件数の記録がありません。</p>
      )}

      {problems.length > 0 && (
        <div
          className="mt-4 rounded-lg border border-border-warning bg-warning-bg p-3"
          data-testid="legacy-job-result-problems"
        >
          <p className="mb-2 text-sm font-semibold text-warning-strong">
            見てほしい行 — {problems.length} 件
          </p>
          <div className="max-h-56 overflow-y-auto rounded border border-border-warning bg-bg-base">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-bg-muted text-left text-text-secondary">
                <tr>
                  <th className="px-2 py-1 font-medium">結果</th>
                  <th className="px-2 py-1 font-medium">中身</th>
                  <th className="px-2 py-1 font-medium">理由</th>
                </tr>
              </thead>
              <tbody>
                {problems.map(({ key, p, what, reason }) => (
                  <tr key={key} className="border-t border-border-subtle">
                    <td className="whitespace-nowrap px-2 py-1">
                      <span
                        className={
                          p === 'failed'
                            ? 'font-medium text-error'
                            : p === 'unknown'
                              ? 'font-medium text-warning-strong'
                              : 'text-text-muted'
                        }
                      >
                        {PROBLEM_TEXT[p]}
                      </span>
                    </td>
                    <td className="tnum px-2 py-1 text-text-primary">{what}</td>
                    <td className="px-2 py-1 text-text-muted">{reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-warning-strong">
            失敗・結果不明の行は、カイポケの画面で確かめてください。結果不明の行を送り直すと、二重になることがあります。
          </p>
        </div>
      )}

      {job.completed_at && (
        <p className="mt-3 text-xs text-text-muted">終わった時刻: {fmtTime(job.completed_at)}</p>
      )}
    </Card>
  );
}

function fmtTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

function ResultStat({
  id,
  label,
  value,
  tone,
}: {
  id: string;
  label: string;
  value: number | null;
  tone: 'success' | 'error' | 'warning' | 'muted';
}) {
  const toneClass =
    tone === 'success'
      ? 'bg-success-bg text-success'
      : tone === 'error'
        ? 'bg-error-bg text-error'
        : tone === 'warning'
          ? 'bg-warning-bg text-warning-strong'
          : 'bg-bg-muted text-text-secondary';
  return (
    <div
      className={`rounded-lg px-4 py-3 text-center ${toneClass}`}
      data-testid={`legacy-result-${id}`}
    >
      <div className="font-mono text-2xl font-bold tabular-nums leading-none">{value ?? 0}</div>
      <div className="mt-1.5 text-xs font-medium opacity-80">{label}</div>
    </div>
  );
}
