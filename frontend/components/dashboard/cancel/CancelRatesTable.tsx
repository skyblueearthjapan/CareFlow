/**
 * 職員ごとのキャンセル率 (管理者だけ)。件数と率を並べ、職員を押すと患者様ごとの内訳を開く。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §5・§9
 * (職員の評価につながる数字なので、言葉は「キャンセルの多い」に留める)。
 */
'use client';

import * as React from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card } from '@/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { monthDay } from '@/lib/dashboard-period';
import { fmtMonthJp } from '@/lib/leave-sheet';
import { useCancelRateDetail, useCancelRates } from '@/lib/queries/cancelRate';
import type { CancelRateRow } from '@/lib/schemas/cancelRate';

/** 0.05 → '5.0%'、null → '—'。 */
export function fmtRate(rate: number | null): string {
  return rate == null ? '—' : `${(Math.round(rate * 1000) / 10).toFixed(1)}%`;
}

/** 件数と率を「2 件（5.0%）」の形で。 */
export function fmtCountRate(count: number, rate: number | null): string {
  return `${count} 件（${fmtRate(rate)}）`;
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : '不明なエラー';
}

// 狭い画面でも数と見出しを 1 行に保ち、入りきらない分は横に送る (縦に 1 字ずつ折れないため)。
const TH = 'whitespace-nowrap px-3 py-2 text-left text-xs font-bold text-text-secondary';
const TD = 'whitespace-nowrap px-3 py-2 text-sm tnum text-text-primary';

function DetailDialog({
  staff,
  open,
  month,
  onClose,
}: {
  staff: CancelRateRow | null;
  open: boolean;
  month: string;
  onClose: () => void;
}) {
  const query = useCancelRateDetail(staff?.staff_id ?? null, month);
  const data = query.data;
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{staff?.name}さんの患者様ごとの内訳</DialogTitle>
          <DialogDescription className="text-xs">
            {fmtMonthJp(month)}
            ・元の予定の件数と、選んだキャンセルの件数です。同じ患者様に偏っていないかを見る手がかりにしてください。
          </DialogDescription>
        </DialogHeader>
        {query.isError ? (
          <Alert variant="destructive">
            <AlertTitle>内訳を読み込めませんでした</AlertTitle>
            <AlertDescription>{errorText(query.error)}</AlertDescription>
          </Alert>
        ) : !data ? (
          <Skeleton className="h-32 w-full" />
        ) : data.patients.length === 0 ? (
          <p className="text-sm text-text-muted">この月の元の予定はありません。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full" data-testid="cancel-rate-detail">
              <thead>
                <tr className="border-b border-border-default">
                  <th className={TH}>患者様</th>
                  <th className={TH}>元の予定</th>
                  <th className={TH}>患者様の都合</th>
                  <th className={TH}>事業所の都合</th>
                  <th className={TH}>合計</th>
                </tr>
              </thead>
              <tbody>
                {data.patients.map((p, i) => (
                  <tr
                    key={p.patient_id ?? `${p.name}-${i}`}
                    className="border-b border-border-default"
                  >
                    <td className="min-w-[8rem] px-3 py-2 text-sm text-text-primary">
                      {p.name} 様
                    </td>
                    <td className={TD}>{p.baseline_visits} 件</td>
                    <td className={TD}>{p.patient_cancels} 件</td>
                    <td className={TD}>{p.office_cancels} 件</td>
                    <td className={TD}>{p.total_cancels} 件</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function CancelRatesTable({ month }: { month: string }) {
  const query = useCancelRates(month);
  const data = query.data;
  // 閉じても最後に選んだ職員を残す (閉じる途中で題が消えたり、読み込み中に戻ったりしないため)。
  const [selected, setSelected] = React.useState<CancelRateRow | null>(null);
  const [detailOpen, setDetailOpen] = React.useState(false);
  const firstWeek = data ? [...data.weeks_covered].sort()[0] : undefined;
  const pendingWeeks = data ? [...data.weeks_pending].sort() : [];

  return (
    <Card className="overflow-hidden" data-testid="cancel-rates">
      <div className="flex flex-wrap items-baseline gap-3 border-b border-border-default px-4 py-3">
        <h2 className="font-serif text-lg font-bold text-text-primary">職員ごとのキャンセル率</h2>
        {data && (
          <span className="text-sm tnum text-text-secondary" data-testid="cancel-rates-note">
            {data.undecided_count > 0 && (
              <b className="text-warning-strong">未判定 {data.undecided_count} 件・</b>
            )}
            {firstWeek
              ? `${monthDay(firstWeek)} の週から数えています`
              : pendingWeeks.length > 0
                ? 'この月はまだ数えていません'
                : 'この月は元の予定の控えがないため、まだ数えていません'}
          </span>
        )}
        {pendingWeeks.length > 0 && (
          <span className="text-xs tnum text-text-muted" data-testid="cancel-rates-pending">
            集計中：{pendingWeeks.map(monthDay).join('・')} の週（週が終わった次の日に数えます）
          </span>
        )}
      </div>
      <p className="px-4 pt-2 text-xs text-text-muted">
        キャンセルの件数 ÷
        元の予定の件数です。件数が少ない月は率が大きく揺れるので、件数と並べて見てください。
        未判定が残っている間の数字は、その時点のものです。職員を押すと、患者様ごとの内訳を開きます。
      </p>

      {query.isError ? (
        <div className="p-4">
          <Alert variant="destructive">
            <AlertTitle>キャンセル率を読み込めませんでした</AlertTitle>
            <AlertDescription>{errorText(query.error)}</AlertDescription>
          </Alert>
        </div>
      ) : !data ? (
        <div className="p-4">
          <Skeleton className="h-32 w-full" />
        </div>
      ) : data.staff.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-text-muted">
          この月に数えられる元の予定はありません。
        </p>
      ) : (
        <div className="overflow-x-auto p-2">
          <table className="w-full">
            <thead>
              <tr className="border-b border-border-default">
                <th className={TH}>職員</th>
                <th className={TH}>元の予定</th>
                <th className={TH}>患者様の都合</th>
                <th className={TH}>事業所の都合</th>
                <th className={TH}>合計</th>
                <th className={TH}>未判定</th>
              </tr>
            </thead>
            <tbody>
              {data.staff.map((s) => (
                <tr
                  key={s.staff_id}
                  className="border-b border-border-default last:border-b-0"
                  data-testid="cancel-rate-row"
                >
                  <td className="whitespace-nowrap px-3 py-2 text-sm">
                    <button
                      type="button"
                      className="font-bold text-brand-primary underline-offset-2 hover:underline"
                      onClick={() => {
                        setSelected(s);
                        setDetailOpen(true);
                      }}
                    >
                      {s.name}
                    </button>
                  </td>
                  <td className={TD}>{s.baseline_visits} 件</td>
                  <td className={TD}>{fmtCountRate(s.patient_cancels, s.rate_patient)}</td>
                  <td className={TD}>{fmtCountRate(s.office_cancels, s.rate_office)}</td>
                  <td className={`${TD} font-bold`}>
                    {fmtCountRate(s.total_cancels, s.rate_total)}
                  </td>
                  <td className={TD}>
                    {s.undecided > 0 ? (
                      <span className="text-warning-strong">{s.undecided} 件</span>
                    ) : (
                      '—'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <DetailDialog
        staff={selected}
        open={detailOpen}
        month={month}
        onClose={() => setDetailOpen(false)}
      />
    </Card>
  );
}
