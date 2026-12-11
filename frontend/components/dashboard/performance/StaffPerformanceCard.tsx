/**
 * B: 人ごとのカード (1 人 1 枚)。押すとその人の C (1 人を深く見る) を開く。
 * 見た目の正典: docs/mockups/dashboard-staff-performance-mock.html (B)。
 */
'use client';

import * as React from 'react';

import { diff1, monthDay, r0, r1 } from '@/lib/dashboard-period';
import type { CancelRatesResponse } from '@/lib/schemas/cancelRate';
import type {
  DistanceLines,
  PerformanceMetrics,
  StaffPerformanceRow,
} from '@/lib/schemas/dashboard';
import { cn } from '@/lib/utils';

import { StaffCancelLine } from '../cancel/StaffCancel';

import { PERF_COLORS } from './colors';

/** 役割の札 (拠点・管理者・准看護師・新人)。 */
export function roleTags(row: StaffPerformanceRow): string[] {
  const tags: string[] = [];
  if (row.office_short) tags.push(row.office_short);
  if (row.is_manager) tags.push('管理者');
  if (row.qualification === '准看護師') tags.push('准看護師');
  if (row.is_trainee) tags.push('新人');
  return tags;
}

export function Tag({ children }: { children: React.ReactNode }) {
  return (
    <span className="rounded-full border border-border-default bg-bg-muted px-2 text-[11px] leading-5 text-text-secondary">
      {children}
    </span>
  );
}

/** 実績の一言 (5 件未満は「—」と理由)。 */
export function actualText(m: PerformanceMetrics, minSamples: number): string {
  if (m.actual_min != null) return `実績 ${r0(m.actual_min)} 分・QR ${m.actual_samples} 件`;
  if (m.actual_samples > 0)
    return `実績 —（QR ${m.actual_samples} 件・${minSamples} 件から出します）`;
  if (m.arrival_only > 0) return `実績 —（到着のみ ${m.arrival_only} 件）`;
  return '実績 —（QR の記録がありません）';
}

export type KmLevel = 'normal' | 'over_target' | 'caution' | 'heavy';

/** 1 日の距離 → 線の判定 (backend の day_km_level と同じ・線ちょうどは超えていない側)。 */
export function kmLevel(km: number | null | undefined, lines: DistanceLines): KmLevel {
  if (km == null) return 'normal';
  if (km > lines.heavy_km) return 'heavy';
  if (km > lines.caution_km) return 'caution';
  if (km > lines.target_km) return 'over_target';
  return 'normal';
}

/** 線の判定の枠と文字の色 (注意 = 橙・多い = 赤)。 */
export const KM_LEVEL_CLASS: Record<KmLevel, string> = {
  normal: 'border-border-default',
  over_target: 'border-border-default',
  caution: 'border-border-warning bg-warning-bg text-warning-strong',
  heavy: 'border-border-error bg-error-bg text-error',
};

/**
 * 訪問件数のうち、持ち主でなく一緒に回った訪問の内訳 (松岡さん 2026-11-28)。
 * 「うち 複 1 件・新人の同行 2 件」。どちらも 0 なら空。
 */
export function companionText(m: PerformanceMetrics): string {
  const parts: string[] = [];
  if (m.pair_visits > 0) parts.push(`複 ${m.pair_visits} 件`);
  if (m.trainee_visits > 0) parts.push(`新人の同行 ${m.trainee_visits} 件`);
  return parts.length > 0 ? `うち ${parts.join('・')}` : '';
}

/** 割合 (0〜1) → 「12%」。null は「—」。 */
export function pct(ratio: number | null | undefined): string {
  return ratio == null ? '—' : `${Math.round(ratio * 100)}%`;
}

/** 距離の見張りの 3 項目の一言 (遠いお宅・拠点の外・1 km 未満)。 */
export function distanceWatchText(m: PerformanceMetrics): string {
  return `遠いお宅 平均 ${r1(m.farthest_km_avg)} km（最大 ${r1(m.farthest_km_max)}）・拠点の外 ${pct(
    m.outside_ratio,
  )}・1 km 未満の移動 ${pct(m.short_leg_ratio)}`;
}

function Tile({
  k,
  v,
  unit,
  d,
  className,
}: {
  k: string;
  v: string;
  unit: string;
  d: string;
  className?: string;
}) {
  return (
    <div className={cn('rounded-md border border-border-default px-2.5 py-2', className)}>
      <div className="text-[11.5px] text-text-secondary">{k}</div>
      <div className="text-[22px] font-bold leading-tight tnum text-text-primary">
        {v}
        <small className="ml-0.5 text-xs font-medium text-text-secondary">{unit}</small>
      </div>
      <div className="text-[11.5px] text-text-secondary">{d}</div>
    </div>
  );
}

/** 週ごとの 1 日あたり件数の小さな棒。 */
function MiniBars({ weeks, labels }: { weeks: PerformanceMetrics[]; labels: string[] }) {
  const max = Math.max(1, ...weeks.map((w) => w.per_day ?? 0));
  return (
    <div
      className="flex h-24 items-end gap-1 border-b border-border-strong"
      role="img"
      aria-label="週ごとの 1 日あたり件数"
    >
      {weeks.map((w, i) => {
        const v = w.per_day ?? 0;
        return (
          <div
            key={labels[i]}
            className="flex min-w-0 flex-1 flex-col items-center justify-end"
            title={`${labels[i]} の週: 1 日あたり ${r1(w.per_day)} 件（${w.visits} 件 / ${w.days} 日）`}
          >
            <span className="text-[10.5px] tnum text-text-secondary">{v ? r1(v) : ''}</span>
            <div
              className="w-full max-w-[22px] rounded-t"
              style={{
                height: `${(v / max) * 64}px`,
                minHeight: 1,
                backgroundColor: PERF_COLORS.self,
              }}
            />
          </div>
        );
      })}
    </div>
  );
}

export interface StaffPerformanceCardProps {
  row: StaffPerformanceRow;
  team: PerformanceMetrics;
  weekStarts: string[];
  minActualSamples: number;
  distanceLines: DistanceLines;
  /** 期間の月のキャンセルの件数と率 (読み込めるまでは無し = 行を出さない)。 */
  cancelRates?: CancelRatesResponse | undefined;
  onOpen: (staffId: string) => void;
}

export function StaffPerformanceCard({
  row,
  team,
  weekStarts,
  minActualSamples,
  distanceLines,
  cancelRates,
  onOpen,
}: StaffPerformanceCardProps) {
  const m = row.period;
  const labels = weekStarts.map(monthDay);
  const perDayDiff = diff1(m.per_day, team.per_day);
  const kmDiff = diff1(m.km_per_day, team.km_per_day);
  const level = kmLevel(m.km_per_day, distanceLines);
  return (
    // カード全体を押せるように、見出しのボタンを枠いっぱいに広げる (article の中に
    // 見出し・表を置くため、ボタンで全体を包まない = HTML として正しい形)。
    <article
      data-testid="perf-staff-card"
      className="relative rounded-lg border border-border-default bg-bg-base px-4 py-3.5 shadow-outer-card transition-colors focus-within:border-brand-primary hover:border-brand-primary-light"
    >
      <h3 className="text-base font-bold text-text-primary">
        <button
          type="button"
          onClick={() => onOpen(row.staff_id)}
          aria-label={`${row.name}の実績をくわしく見る`}
          className="text-left after:absolute after:inset-0 after:rounded-lg after:content-[''] focus-visible:outline-none"
        >
          {row.name}
        </button>
      </h3>
      <div className="mt-0.5 flex flex-wrap gap-1">
        {roleTags(row).map((t) => (
          <Tag key={t}>{t}</Tag>
        ))}
        <Tag>出勤 {m.days} 日</Tag>
      </div>
      {companionText(m) ? (
        <p className="mt-1 text-xs tnum text-text-secondary" data-testid="perf-accompany">
          {companionText(m)}（訪問 {m.visits} 件に含めています）
        </p>
      ) : null}
      {cancelRates ? (
        <StaffCancelLine
          row={cancelRates.staff.find((s) => s.staff_id === row.staff_id)}
          rates={cancelRates}
        />
      ) : null}
      <div className="my-2.5 grid grid-cols-2 gap-2">
        <Tile
          k="訪問"
          v={String(m.visits)}
          unit="件"
          d={`利用者 ${m.patients} 名${m.no_show_count > 0 ? `・うち不在 ${m.no_show_count} 件` : ''}`}
        />
        <Tile
          k="1 日あたり"
          v={r1(m.per_day)}
          unit="件"
          d={`平均 ${r1(team.per_day)}${perDayDiff ? `（${perDayDiff}）` : ''}`}
        />
        <Tile
          k="1 回あたり"
          v={r0(m.plan_min)}
          unit="分（予定）"
          d={actualText(m, minActualSamples)}
        />
        <Tile
          k="移動（直線）"
          v={r1(m.km_per_day)}
          unit="km/日"
          d={`平均 ${r1(team.km_per_day)}${kmDiff ? `（${kmDiff}）` : ''}・${r1(m.km_per_visit)} km/件`}
          className={KM_LEVEL_CLASS[level]}
        />
      </div>
      <p className="mb-2 text-xs tnum text-text-secondary" data-testid="perf-distance-watch">
        <span
          className={cn(
            m.days_over_caution > 0 && 'font-bold text-warning-strong',
            m.days_over_heavy > 0 && 'text-error',
          )}
        >
          {distanceLines.caution_km} km 超え {m.days_over_caution} 日
          {m.days_over_heavy > 0
            ? `（うち ${distanceLines.heavy_km} km 超え ${m.days_over_heavy} 日）`
            : ''}
        </span>
        ・{distanceWatchText(m)}
      </p>
      <div className="mb-0.5 text-[11.5px] text-text-secondary">週ごとの 1 日あたり件数</div>
      <MiniBars weeks={row.weeks} labels={labels} />
      <div className="mt-1 flex gap-1">
        {labels.map((l) => (
          <span key={l} className="flex-1 text-center text-[10.5px] tnum text-text-secondary">
            {l}
          </span>
        ))}
      </div>
    </article>
  );
}
