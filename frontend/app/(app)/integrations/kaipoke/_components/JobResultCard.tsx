'use client';

/**
 * JobResultCard — 直近ジョブの最終結果サマリ。
 *
 * latestJob.result_summary（reconcile 後の完了サマリ）を読み、成功/失敗/
 * 結果不明/スキップの内訳と行数・エラーを落ち着いたトーンで提示する。旧 GAS の
 * 「適用結果」シート（緑/赤/黄）を CareFlow のトーンで再構成したもの。
 *
 * 行の明細 (result.details) があれば、内訳は明細から数え直す。RPA の failed は
 * 「書けたか分からない」行 (status=error) も含むため、そのまま「失敗」と出すと
 * 送り直されて二重の行ができる。BE が各行に outcome と日本語の reason_label を
 * 付けて返す (sync_report_items.classify_apply_detail と同じ決まり)。
 */
import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';

import type { KaipokeJob } from '@/lib/schemas/integration';
import { commandLabel } from './JobProgressCard';

function num(v: unknown): number | null {
  return typeof v === 'number' ? v : null;
}

type Outcome = 'success' | 'failed' | 'unknown' | 'skipped';

/** 明細 1 行の結果。BE の outcome を使い、無ければ status から読む (error = 結果不明)。 */
function outcomeOf(d: Record<string, unknown>): Outcome {
  const v = typeof d.outcome === 'string' ? d.outcome : d.status;
  if (v === 'success' || v === 'skipped' || v === 'unknown') return v;
  if (v === 'error') return 'unknown';
  return 'failed';
}

const OUTCOME_VIEW: Record<Exclude<Outcome, 'success'>, { label: string; cls: string }> = {
  failed: { label: '失敗', cls: 'font-medium text-error' },
  unknown: { label: '結果不明（要目視）', cls: 'font-medium text-warning-strong' },
  skipped: { label: 'スキップ', cls: 'text-warning-strong' },
};

export function JobResultCard({ job }: { job: KaipokeJob }) {
  const summary = (job.result_summary ?? {}) as Record<string, unknown>;
  const result = (summary.result ?? {}) as Record<string, unknown>;
  const op = commandLabel((job.params as Record<string, unknown>)?.op as string) ?? job.job_type;

  // 失敗/結果不明/スキップの個別明細。カイポケ result.details 由来。
  const details = Array.isArray(result.details)
    ? (result.details as Array<Record<string, unknown>>).filter((d) => typeof d.status === 'string')
    : [];
  const count = (o: Outcome) => details.filter((d) => outcomeOf(d) === o).length;
  const fromDetails = details.length > 0;

  // 明細が無いときは件数を読む。新しい RPA の failed は結果不明 (unknown) も含むので引く
  const unknown = fromDetails ? count('unknown') : num(result.unknown);
  const rawFailed = num(result.failed);
  const success = fromDetails ? count('success') : num(result.success);
  const failed = fromDetails
    ? count('failed')
    : rawFailed !== null && unknown !== null
      ? Math.max(0, rawFailed - unknown)
      : rawFailed;
  const skipped = fromDetails ? count('skipped') : num(result.skipped);
  const rowCount = num(result.row_count);
  const errorMsg = typeof summary.error === 'string' ? summary.error : null;
  const hasBreakdown = success !== null || failed !== null || skipped !== null;

  const problems = details.filter((d) => outcomeOf(d) !== 'success');
  const problemParts = [
    failed ? `失敗${failed}件` : null,
    unknown ? `結果不明${unknown}件` : null,
    skipped ? `スキップ${skipped}件` : null,
  ].filter(Boolean);

  const statusVariant =
    job.status === 'completed'
      ? 'success'
      : job.status === 'failed'
        ? 'destructive'
        : job.status === 'cancelled'
          ? 'warning'
          : 'secondary';

  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-serif text-lg font-bold text-text-primary">直近の実行結果 — {op}</h2>
        <Badge variant={statusVariant}>{job.status}</Badge>
      </div>

      {errorMsg && (
        <Alert variant="destructive" className="mb-3">
          <AlertTitle>エラーで終了しました</AlertTitle>
          <AlertDescription className="break-all">{errorMsg}</AlertDescription>
        </Alert>
      )}

      {hasBreakdown ? (
        <div className={`grid gap-3 ${unknown !== null ? 'grid-cols-4' : 'grid-cols-3'}`}>
          <ResultStat label="成功" value={success} tone="success" />
          <ResultStat label="失敗" value={failed} tone="error" />
          {unknown !== null && (
            <ResultStat label="結果不明（要目視）" value={unknown} tone="warning" />
          )}
          <ResultStat label="スキップ" value={skipped} tone="warning" />
        </div>
      ) : rowCount !== null ? (
        <p className="text-sm text-text-secondary">
          取得件数: <span className="font-mono font-medium text-text-primary">{rowCount}</span> 行
        </p>
      ) : (
        <p className="text-sm text-text-muted">この実行に詳細サマリはありません。</p>
      )}

      {/* 要対応: 失敗/結果不明/スキップの明細 */}
      {problems.length > 0 && (
        <div className="mt-4 rounded-lg border border-border-warning bg-warning-bg p-3">
          <p className="mb-2 text-sm font-semibold text-warning-strong">
            要対応 — {problemParts.join('・')}
          </p>
          <div className="max-h-56 overflow-y-auto rounded border border-border-warning bg-bg-base">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-bg-muted text-left text-text-secondary">
                <tr>
                  <th className="px-2 py-1 font-medium">利用者/職員</th>
                  <th className="px-2 py-1 font-medium">日</th>
                  <th className="px-2 py-1 font-medium">操作</th>
                  <th className="px-2 py-1 font-medium">状態</th>
                  <th className="px-2 py-1 font-medium">理由</th>
                </tr>
              </thead>
              <tbody>
                {problems.map((d, i) => {
                  const view = OUTCOME_VIEW[outcomeOf(d) as Exclude<Outcome, 'success'>];
                  return (
                    <tr key={i} className="border-t border-border-subtle">
                      <td className="px-2 py-1 text-text-primary">
                        {String(d.user ?? d.staff ?? '—')}
                      </td>
                      <td className="px-2 py-1 tabular-nums text-text-secondary">
                        {String(d.date ?? '')}
                      </td>
                      <td className="px-2 py-1 text-text-secondary">{String(d.action ?? '')}</td>
                      <td className="px-2 py-1">
                        <span className={view.cls}>{view.label}</span>
                      </td>
                      <td className="px-2 py-1 text-text-muted">
                        {String(d.reason_label ?? d.reason ?? '')}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {failed || skipped ? (
            <p className="mt-2 text-xs text-warning-strong">
              失敗・スキップの行はカイポケに未登録の可能性があります。カイポケ画面で手動確認・登録してください。
            </p>
          ) : null}
          {unknown ? (
            <p className="mt-2 text-xs font-medium text-warning-strong">
              結果不明（要目視）の行は、送り直すと二重の行になるおそれがあります。カイポケの画面で、書けているか確かめてから扱ってください。
            </p>
          ) : null}
        </div>
      )}

      {job.completed_at && <p className="mt-3 text-xs text-text-muted">完了: {job.completed_at}</p>}
    </Card>
  );
}

function ResultStat({
  label,
  value,
  tone,
}: {
  label: string;
  value: number | null;
  tone: 'success' | 'error' | 'warning';
}) {
  const toneClass =
    tone === 'success'
      ? 'bg-success-bg text-success'
      : tone === 'error'
        ? 'bg-error-bg text-error'
        : 'bg-warning-bg text-warning-strong';
  return (
    <div className={`rounded-lg px-4 py-3 text-center ${toneClass}`}>
      <div className="font-mono text-2xl font-bold tabular-nums leading-none">{value ?? 0}</div>
      <div className="mt-1.5 text-xs font-medium opacity-80">{label}</div>
    </div>
  );
}
