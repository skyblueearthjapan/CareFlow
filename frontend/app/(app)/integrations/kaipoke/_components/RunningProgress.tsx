'use client';

/**
 * 動いている操作の進み具合と［止める］(設計 renkei-page-redesign §3-6)。
 *
 * - RunningProgress：その操作の札 (月末の準備の 1・2、困ったときの入れ替え) の中に出す。
 * - RunningBanner：ページの一番上の 1 行。札が画面の外にあっても気づけるようにする。
 *   出す札が分からない操作 (スケジュールの帯から押した取り込みなど) は、この 1 行に［止める］を出す。
 *
 * 値は /integrations/live の読み取り (useKaipokeLive) をそのまま使う。映像の URL とログは使わない。
 */
import type { LiveSnapshot } from '@/lib/schemas/integration';
import { jobOp } from '@/lib/kaipokeOps';

import { EmergencyStopButton } from './EmergencyStopButton';

const COMMAND_LABELS: Record<string, string> = {
  expand: '月の展開',
  export: 'カイポケの予定を読む',
  apply: 'カイポケへ送る',
  diff: 'カイポケを読んで確かめる',
  individual_tasks: 'イベントを読む',
};

const OP_LABELS: Record<string, string> = {
  expand: '月の展開',
  apply: 'カイポケへ送る',
  'diff-local': 'カイポケを読んで確かめる',
  diff: 'カイポケを読んで確かめる',
  'events-outbound': 'イベントをカイポケへ送る',
  'smart-preview': 'カイポケを読んで確かめる（取り込む前）',
  'events-preview': 'イベントを読んで確かめる',
  'diff-inbound': 'カイポケを読んで確かめる（取り込む前）',
  'smart-apply': 'カイポケから取り込む',
  'replace-inbound': '入れ替えて取り込む',
  'apply-inbound': 'カイポケから取り込む',
  'apply-events': 'イベントを取り込む',
  'plan-actual-compare': '予定と実績を見比べる',
};

/** 動いている操作の名前 (ふつうの言葉)。分からなければ「カイポケとのやり取り」。 */
export function runningLabel(live: LiveSnapshot | undefined): string {
  const op = jobOp(live?.latestJob);
  if (op && OP_LABELS[op]) return OP_LABELS[op] as string;
  if (live?.command && COMMAND_LABELS[live.command]) return COMMAND_LABELS[live.command] as string;
  return 'カイポケとのやり取り';
}

/** 動いている操作を出す札。 */
export type RunningTarget = 'prep-expand' | 'prep-send' | 'trouble-replace' | null;

const SEND_OPS = new Set(['apply', 'diff-local', 'diff', 'events-outbound']);
const INBOUND_OPS = new Set([
  'smart-preview',
  'events-preview',
  'diff-inbound',
  'smart-apply',
  'replace-inbound',
  'apply-inbound',
  'apply-events',
]);

export function runningTarget(live: LiveSnapshot | undefined): RunningTarget {
  if (!live?.running) return null;
  const op = jobOp(live.latestJob);
  if (op === 'expand' || (!op && live.command === 'expand')) return 'prep-expand';
  if ((op && SEND_OPS.has(op)) || (!op && (live.command === 'apply' || live.command === 'diff')))
    return 'prep-send';
  if (op && INBOUND_OPS.has(op)) return 'trouble-replace';
  return null;
}

function countText(live: LiveSnapshot): string | null {
  const { processed, total } = live;
  return typeof processed === 'number' && typeof total === 'number' && total > 0
    ? `${processed} / ${total}`
    : null;
}

interface StopProps {
  live: LiveSnapshot;
  stopPending: boolean;
  onStop: () => void;
}

/** 札の中の進み具合と［止める］。 */
export function RunningProgress({ live, stopPending, onStop }: StopProps) {
  const { processed, total, currentName, failed } = live;
  const hasCount = typeof processed === 'number' && typeof total === 'number' && total > 0;
  const pct = hasCount ? Math.min(100, Math.round((processed! / total!) * 100)) : null;
  const count = countText(live);

  return (
    <div
      className="space-y-2 rounded-md border border-brand-primary/40 bg-bg-base p-3"
      data-testid="running-progress"
    >
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-sm font-medium text-text-primary" role="status">
          {runningLabel(live)}をしています
          {count && <span className="tnum ml-2 text-text-secondary">（{count}）</span>}
        </p>
        <span className="ml-auto">
          <EmergencyStopButton pending={stopPending} onConfirm={onStop} />
        </span>
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-bg-muted">
        <div
          className={`h-full rounded-full bg-brand-primary transition-all duration-500 ease-out ${
            pct === null ? 'animate-pulse' : ''
          }`}
          style={{ width: pct !== null ? `${pct}%` : '40%' }}
        />
      </div>
      {(currentName || (typeof failed === 'number' && failed > 0)) && (
        <p className="text-xs text-text-secondary">
          {currentName && <>いま：{currentName} 様</>}
          {typeof failed === 'number' && failed > 0 && (
            <span className="ml-3 font-bold text-error">失敗 {failed} 件</span>
          )}
        </p>
      )}
      <p className="text-xs text-text-muted">
        この画面を閉じても続きます。終わると、ここと「仕組みのようす」に結果が出ます。
      </p>
    </div>
  );
}

/** ページの一番上の 1 行。 */
export function RunningBanner({
  live,
  stopPending,
  onStop,
  onGoTo,
}: StopProps & { onGoTo: ((target: Exclude<RunningTarget, null>) => void) | null }) {
  const target = runningTarget(live);
  const count = countText(live);
  return (
    <div
      className="flex flex-wrap items-center gap-3 rounded-md border border-brand-primary/40 bg-brand-primary/5 px-4 py-2 text-sm"
      data-testid="running-banner"
      role="status"
    >
      <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-brand-primary" aria-hidden />
      <span className="text-text-primary">
        いま{runningLabel(live)}をしています
        {count && <span className="tnum">（{count}）</span>}
        。終わるまで、ほかの書く操作は待ってください。
      </span>
      <span className="ml-auto">
        {target && onGoTo ? (
          <button
            type="button"
            className="text-sm font-medium text-brand-primary underline underline-offset-2"
            onClick={() => onGoTo(target)}
          >
            そこへ行く
          </button>
        ) : (
          <EmergencyStopButton pending={stopPending} onConfirm={onStop} />
        )}
      </span>
    </div>
  );
}
