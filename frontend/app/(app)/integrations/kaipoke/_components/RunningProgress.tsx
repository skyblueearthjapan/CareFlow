'use client';

/**
 * 動いている操作の進み具合と［止める］(設計 renkei-page-redesign §3-6)。
 *
 * - RunningProgress：その操作の札 (月末の準備の 1・2、困ったときの入れ替え) の中に出す。
 * - RunningBanner：ページの一番上の 1 行。札が画面の外にあっても気づけるようにする。
 *   ［止める］はいつもこの 1 行に出す (札が進み具合を出していないときでも止められるように)。
 *   その操作の札が分かるときだけ、横に［そこへ行く］を出す。
 *
 * 値は /integrations/live の読み取り (useKaipokeLive) をそのまま使う。映像の URL とログは使わない。
 */
import type { LiveSnapshot } from '@/lib/schemas/integration';
import { jobMonth, jobOp } from '@/lib/kaipokeOps';

import { EmergencyStopButton } from './EmergencyStopButton';

/** 動いている操作の言い方 (「〜しています」の形)。 */
const OP_RUNNING_TEXT: Record<string, string> = {
  expand: '月を展開しています',
  apply: 'カイポケへ送っています',
  'diff-local': 'カイポケを読んで確かめています',
  diff: 'カイポケを読んで確かめています',
  'events-outbound': 'イベントをカイポケへ送っています',
  'smart-preview': 'カイポケを読んで確かめています（取り込む前）',
  'events-preview': 'イベントを読んで確かめています',
  'diff-inbound': 'カイポケを読んで確かめています（取り込む前）',
  'smart-apply': 'カイポケから取り込んでいます',
  'replace-inbound': '入れ替えて取り込んでいます',
  'apply-inbound': 'カイポケから取り込んでいます',
  'apply-events': 'イベントを取り込んでいます',
  'plan-actual-compare': '予定と実績を見比べています',
  export: 'カイポケの予定を読んでいます',
  'login-test': '接続を確かめています',
};

const COMMAND_RUNNING_TEXT: Record<string, string> = {
  expand: '月を展開しています',
  export: 'カイポケの予定を読んでいます',
  apply: 'カイポケへ送っています',
  diff: 'カイポケを読んで確かめています',
  individual_tasks: 'イベントを読んでいます',
};

/** 動いている操作を「〜しています」の形で言う。分からなければ「カイポケとやり取りしています」。 */
export function runningText(live: LiveSnapshot | undefined): string {
  const op = jobOp(live?.latestJob);
  if (op && OP_RUNNING_TEXT[op]) return OP_RUNNING_TEXT[op] as string;
  if (live?.command && COMMAND_RUNNING_TEXT[live.command]) {
    return COMMAND_RUNNING_TEXT[live.command] as string;
  }
  return 'カイポケとやり取りしています';
}

/** 動いている操作を出す札。 */
export type RunningTarget = 'prep-expand' | 'prep-send' | 'trouble-replace' | null;

/** 札を決めるための、いまの画面のようす。 */
export interface RunningTargetContext {
  /** 「月末の準備」で選んでいる月 ("YYYY-MM")。 */
  prepMonth: string | null;
  /** 2「月の予定を送る」の札が開いていて、進み具合を出せるか。 */
  prepSendOpen: boolean;
  /** 2 の札で選んでいる週の月曜。2 の札には、この週を送っているときだけ出す。 */
  prepSendWeek: Date | null;
}

/** 2 の札が出す操作 (週ごとに読んで確かめる → 送る)。 */
const PREP_SEND_OPS = new Set(['apply', 'diff-local']);
/** 困ったときの［入れ替えて取り込む］だけが出す操作 (帯の取り込みは別の op)。 */
const TROUBLE_REPLACE_OPS = new Set(['smart-apply', 'replace-inbound']);

function monthOf(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}

function dayOf(d: Date): string {
  return `${monthOf(d)}-${String(d.getDate()).padStart(2, '0')}`;
}

/** ジョブが送っている週の月曜 ("YYYY-MM-DD")。週が書いていなければ null (読んで確かめるは月だけ)。 */
function jobWeek(job: LiveSnapshot['latestJob']): string | null {
  const raw = job?.params?.week_start as unknown;
  return typeof raw === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : null;
}

/** ジョブが扱う月 ("YYYY-MM")。月が書いてあればそれ、無ければ週の 7 日に重なる月。 */
export function jobMonths(job: LiveSnapshot['latestJob']): string[] {
  const m = jobMonth(job);
  if (m) return [m];
  const raw = (job?.params?.week_start as unknown) ?? job?.week_start;
  if (typeof raw !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(raw)) return [];
  const [y, mo, d] = raw.split('-').map(Number);
  const start = new Date(y as number, (mo as number) - 1, d as number);
  const end = new Date(start);
  end.setDate(end.getDate() + 6);
  return Array.from(new Set([monthOf(start), monthOf(end)]));
}

/**
 * 動いている操作を、どの札に出すか。分からないとき・その札が進み具合を出せないときは null
 * (ページの上の 1 行だけに出す)。スケジュールの帯から押した送る・取り込むは、選んでいる月の
 * 札へは寄せない。2 の札へは、札で選んでいる週と同じ週を送っているときだけ寄せる
 * (ほかの週を見ているのに、その札に別の週の進み具合が出ると取り違えるため)。
 */
export function runningTarget(
  live: LiveSnapshot | undefined,
  ctx: RunningTargetContext,
): RunningTarget {
  if (!live?.running) return null;
  const job = live.latestJob;
  const op = jobOp(job);
  if (!op || !ctx.prepMonth) {
    return op && TROUBLE_REPLACE_OPS.has(op) ? 'trouble-replace' : null;
  }
  const inPrepMonth = jobMonths(job).includes(ctx.prepMonth);
  if (op === 'expand') return inPrepMonth ? 'prep-expand' : null;
  if (PREP_SEND_OPS.has(op)) {
    const week = jobWeek(job);
    const sameWeek = week !== null && ctx.prepSendWeek !== null && week === dayOf(ctx.prepSendWeek);
    return ctx.prepSendOpen && sameWeek ? 'prep-send' : null;
  }
  if (TROUBLE_REPLACE_OPS.has(op)) return 'trouble-replace';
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
  const { processed, total, currentName, failed, unknown } = live;
  const hasCount = typeof processed === 'number' && typeof total === 'number' && total > 0;
  const pct = hasCount ? Math.min(100, Math.round((processed! / total!) * 100)) : null;
  const count = countText(live);
  // 新しい RPA は書けたか分からない行を unknown で返し、BE が failed から引いて渡す。
  // 失敗と出すと送り直されて二重の行になるので、結果不明（要目視）として分けて出す。
  const hasFailed = typeof failed === 'number' && failed > 0;
  const hasUnknown = typeof unknown === 'number' && unknown > 0;

  return (
    <div
      className="space-y-2 rounded-md border border-brand-primary/40 bg-bg-base p-3"
      data-testid="running-progress"
    >
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-sm font-medium text-text-primary" role="status">
          {runningText(live)}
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
      {(currentName || hasFailed || hasUnknown) && (
        <p className="text-xs text-text-secondary">
          {currentName && <>いま：{currentName} 様</>}
          {hasFailed && <span className="ml-3 font-bold text-error">失敗 {failed} 件</span>}
          {hasUnknown && (
            <span className="ml-3 font-bold text-warning-strong">
              結果不明 {unknown} 件（要目視）
            </span>
          )}
        </p>
      )}
      <p className="text-xs text-text-muted">
        この画面を閉じても続きます。終わった結果は「仕組みのようす」の記録に出ます。
      </p>
    </div>
  );
}

/** ページの一番上の 1 行。［止める］はいつも出し、札が分かるときは［そこへ行く］も出す。 */
export function RunningBanner({
  live,
  target,
  stopPending,
  onStop,
  onGoTo,
}: StopProps & {
  target: RunningTarget;
  onGoTo: (target: Exclude<RunningTarget, null>) => void;
}) {
  const count = countText(live);
  return (
    <div
      className="flex flex-wrap items-center gap-3 rounded-md border border-brand-primary/40 bg-brand-primary/5 px-4 py-2 text-sm"
      data-testid="running-banner"
      role="status"
    >
      <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-brand-primary" aria-hidden />
      <span className="text-text-primary">
        いま{runningText(live)}
        {count && <span className="tnum">（{count}）</span>}
        。終わるまで、ほかの書く操作は待ってください。
      </span>
      <span className="ml-auto flex items-center gap-3">
        {target && (
          <button
            type="button"
            className="text-sm font-medium text-brand-primary underline underline-offset-2"
            onClick={() => onGoTo(target)}
          >
            そこへ行く
          </button>
        )}
        <EmergencyStopButton pending={stopPending} onConfirm={onStop} />
      </span>
    </div>
  );
}
