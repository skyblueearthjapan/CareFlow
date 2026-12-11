/**
 * 職員ごとのキャンセル (管理者だけ)。スタッフ別の実績のカードに 1 行 (StaffCancelLine)、
 * 1 人を深く見る画面に患者様ごとの内訳 (StaffCancelPanel) を出す。
 *
 * 月 = ダッシュボードで選んだ期間の始めの日を含む月 (今月・先月はその月、今週・先週は週の月曜の月)。
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §5・§9
 * (職員の評価につながる数字なので、言葉は件数と率だけに留める)。
 */
'use client';

import * as React from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { monthDay } from '@/lib/dashboard-period';
import { fmtMonthJp, monthNumber } from '@/lib/leave-sheet';
import { useCancelRateDetail } from '@/lib/queries/cancelRate';
import type { CancelRateRow, CancelRatesResponse } from '@/lib/schemas/cancelRate';

/** 0.05 → '5.0%'、null → '—'。 */
export function fmtRate(rate: number | null): string {
  return rate == null ? '—' : `${(Math.round(rate * 1000) / 10).toFixed(1)}%`;
}

/** 件数と率を「2 件（5.0%）」の形で。 */
export function fmtCountRate(count: number, rate: number | null): string {
  return `${count} 件（${fmtRate(rate)}）`;
}

/** どの週から数えているか・集計中の週 (小さな注記に使う)。 */
export function cancelCoverageText(rates: CancelRatesResponse): string {
  const firstWeek = [...rates.weeks_covered].sort()[0];
  const pending = [...rates.weeks_pending].sort();
  const head = firstWeek
    ? `${monthDay(firstWeek)} の週から数えています`
    : pending.length > 0
      ? 'この月はまだ数えていません'
      : 'この月は元の予定の控えがないため、まだ数えていません';
  return pending.length > 0
    ? `${head}・集計中：${pending.map(monthDay).join('・')} の週（週が終わった次の日に数えます）`
    : head;
}

/** カードの 1 行の本文。元の予定が無ければ「—」。 */
export function cancelLineText(row: CancelRateRow | undefined): string {
  if (!row || row.baseline_visits === 0) return 'キャンセル —';
  if (row.total_cancels === 0) return 'キャンセル 0 件';
  return `キャンセル ${fmtCountRate(row.total_cancels, row.rate_total)}・患者様 ${row.patient_cancels}・事業所 ${row.office_cancels}`;
}

/** B: カードの 1 行「12月 キャンセル 3 件（7.5%）・患者様 2・事業所 1」。 */
export function StaffCancelLine({
  row,
  rates,
}: {
  row: CancelRateRow | undefined;
  rates: CancelRatesResponse;
}) {
  const base = row && row.baseline_visits > 0 ? `元の予定 ${row.baseline_visits} 件のうち。` : '';
  return (
    <p
      className="mt-1 text-xs tnum text-text-secondary"
      data-testid="perf-cancel-line"
      title={`${fmtMonthJp(rates.month)}・${base}${cancelCoverageText(rates)}`}
    >
      <span className="mr-1 text-text-muted">{monthNumber(rates.month)}月</span>
      {cancelLineText(row)}
    </p>
  );
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : '不明なエラー';
}

const TH_BASE = 'whitespace-nowrap px-2.5 py-1.5 text-xs font-medium text-text-secondary';
const TH = `${TH_BASE} text-right`;
const TD = 'whitespace-nowrap px-2.5 py-1.5 text-right text-[13px] tnum text-text-primary';

/** C: 1 人のキャンセルの件数・率・未判定と、患者様ごとの内訳。 */
export function StaffCancelPanel({
  staffId,
  month,
  rates,
  ratesError,
}: {
  staffId: string;
  month: string;
  rates: CancelRatesResponse | undefined;
  ratesError: unknown;
}) {
  const detail = useCancelRateDetail(staffId, month);
  const row = rates?.staff.find((s) => s.staff_id === staffId);
  const patients = detail.data?.patients ?? [];

  return (
    <Card className="space-y-2 px-4 py-3" data-testid="perf-cancel">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-sm font-bold text-text-primary">キャンセル（{fmtMonthJp(month)}）</h4>
        {rates ? (
          <p className="text-xs tnum text-text-muted" data-testid="perf-cancel-coverage">
            {cancelCoverageText(rates)}
          </p>
        ) : null}
      </div>
      {ratesError ? (
        <Alert variant="destructive">
          <AlertTitle>キャンセルの件数を読み込めませんでした</AlertTitle>
          <AlertDescription>{errorText(ratesError)}</AlertDescription>
        </Alert>
      ) : !rates ? (
        <Skeleton className="h-5 w-64" />
      ) : (
        <p className="text-sm tnum text-text-primary" data-testid="perf-cancel-summary">
          {row && row.baseline_visits > 0 ? (
            <>
              元の予定 {row.baseline_visits} 件・キャンセル{' '}
              <b>{fmtCountRate(row.total_cancels, row.rate_total)}</b>（患者様の都合{' '}
              {fmtCountRate(row.patient_cancels, row.rate_patient)}・事業所の都合{' '}
              {fmtCountRate(row.office_cancels, row.rate_office)}）
            </>
          ) : (
            'この月に数えられる元の予定はありません'
          )}
          {row && row.undecided > 0 ? (
            <span className="font-bold text-warning-strong">・未判定 {row.undecided} 件</span>
          ) : null}
        </p>
      )}
      {detail.isError ? (
        <Alert variant="destructive">
          <AlertTitle>患者様ごとの内訳を読み込めませんでした</AlertTitle>
          <AlertDescription>{errorText(detail.error)}</AlertDescription>
        </Alert>
      ) : row && row.baseline_visits > 0 && !detail.data ? (
        <Skeleton className="h-16 w-full" />
      ) : patients.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full max-w-3xl border-collapse" data-testid="cancel-rate-detail">
            <thead>
              <tr className="border-b border-border-default">
                <th className={`${TH_BASE} text-left`}>患者様</th>
                <th className={TH}>元の予定</th>
                <th className={TH}>患者様の都合</th>
                <th className={TH}>事業所の都合</th>
                <th className={TH}>合計</th>
              </tr>
            </thead>
            <tbody>
              {patients.map((p, i) => (
                <tr
                  key={p.patient_id ?? `${p.name}-${i}`}
                  className="border-b border-border-default last:border-b-0"
                >
                  <td className="min-w-[8rem] px-2.5 py-1.5 text-left text-[13px] text-text-primary">
                    {p.name} 様
                  </td>
                  <td className={TD}>{p.baseline_visits} 件</td>
                  <td className={TD}>{p.patient_cancels} 件</td>
                  <td className={TD}>{p.office_cancels} 件</td>
                  <td className={`${TD} font-bold`}>{p.total_cancels} 件</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <p className="text-xs text-text-secondary">
        率 = キャンセルの件数 ÷
        元の予定（週のお知らせを最初に送ったときの予定）の件数。件数が少ない月は率が大きく揺れるので、件数と並べて見てください。未判定が残っている間の数字は、その時点のものです。
      </p>
    </Card>
  );
}
