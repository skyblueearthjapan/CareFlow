'use client';

/**
 * JobProgressCard — 前の画面 (_legacy) の、動いている操作の進み具合（件数・いまの対象・結果の内訳）。
 *
 * f6d21277 の JobProgressCard を戻したもの (renkei-old-screen-default-design-2026-12-07 §3-1)。
 * 値は /integrations/live の読み取り (useKaipokeLive) をそのまま使う。言葉は今の言葉
 * (runningText・「飛ばした」・「結果不明（要目視）」) に合わせた。
 */
import { Card } from '@/components/ui/card';
import { RakusukeWorking } from '@/components/brand/Rakusuke';
import type { LiveSnapshot } from '@/lib/schemas/integration';

import { runningText } from '../_components/RunningProgress';

export function JobProgressCard({ live }: { live: LiveSnapshot }) {
  const { processed, total, currentName, success, failed, skipped, unknown } = live;
  const hasCount = typeof processed === 'number' && typeof total === 'number' && total > 0;
  const pct = hasCount ? Math.min(100, Math.round((processed! / total!) * 100)) : null;
  const label = runningText(live);

  return (
    <Card className="p-5" data-testid="legacy-job-progress">
      <div className="mb-3 flex items-baseline justify-between gap-2">
        <h2 className="font-serif text-lg font-bold text-text-primary">いま — {label}</h2>
        {hasCount && (
          <span className="font-mono text-sm tabular-nums text-text-secondary">
            {processed} <span className="text-text-muted">/</span> {total}
            {pct !== null && <span className="ml-2 text-brand-primary">{pct}%</span>}
          </span>
        )}
      </div>

      <RakusukeWorking
        className="mb-3"
        message="らく助が代わりに進めています"
        sub="そのまま見守っていて大丈夫です。終わったら結果をお知らせします"
      />

      <div className="h-2 w-full overflow-hidden rounded-full bg-bg-muted">
        <div
          className={`h-full rounded-full bg-brand-primary transition-all duration-500 ease-out ${
            pct === null ? 'animate-pulse' : ''
          }`}
          style={{ width: pct !== null ? `${pct}%` : '40%' }}
        />
      </div>

      {currentName && (
        <p className="mt-3 text-sm text-text-secondary">
          いまの対象: <span className="font-medium text-text-primary">{currentName}</span> 様
        </p>
      )}

      {(typeof success === 'number' ||
        typeof failed === 'number' ||
        typeof skipped === 'number' ||
        typeof unknown === 'number') && (
        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
          <MiniStat label="済み" value={success} tone="success" />
          <MiniStat label="失敗" value={failed} tone="error" />
          <MiniStat label="結果不明（要目視）" value={unknown} tone="warning" />
          <MiniStat label="飛ばした" value={skipped} tone="muted" />
        </div>
      )}
    </Card>
  );
}

function MiniStat({
  label,
  value,
  tone,
}: {
  label: string;
  value: number | null | undefined;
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
    <div className={`rounded-md px-3 py-2 text-center ${toneClass}`}>
      <div className="font-mono text-lg font-bold tabular-nums leading-none">{value ?? 0}</div>
      <div className="mt-1 text-[11px] font-medium opacity-80">{label}</div>
    </div>
  );
}
