'use client';

/**
 * MonthStatusCard — 連携の画面の「今月のようす」(読むだけ・設計 renkei-page-redesign §3-3)。
 *
 * 段階 1 は、ページを開いたときに軽く読めるものだけを出す (遅い読み込みは足さない)：
 *   - 展開：expand-status (いまの月・次の月)
 *   - この月の同期：今日の同期の月の状態 (旗が ON の拠点があるときだけ・3 の札と同じ問い合わせ)
 *   - 最近送った・取り込んだ：連携の記録の最近 20 件 (「仕組みのようす」と同じ問い合わせ)。
 *     20 件の中に無いときは「まだ」と言わず、「最近 20 件の記録の中にはありません」と書く。
 *   - 未送信 (明日から)・カイポケとの違い (今日まで)・最後に読んだ時刻：GET /integrations/month-status
 *     (段階 2・保存済みのカイポケの写しで数えるだけ。カイポケは読まず、シートも知らせも作らない。
 *     知らせを作る unsent-summary は使わない)
 *   - 月の予定をまとめて送る：GET /integrations/month-send (送っている・予約・最後に送った)
 * 書く操作のボタンは置かず、スケジュールの帯のその週を開くリンクだけを付ける。
 */
import Link from 'next/link';
import { useSession } from 'next-auth/react';

import { Card } from '@/components/ui/card';
import { jobOp } from '@/lib/kaipokeOps';
import { isAdminRole } from '@/lib/rbac';
import { useDailySyncMonths, useDailySyncOffices } from '@/lib/queries/dailySync';
import { useExpandStatus, useKaipokeJobs } from '@/lib/queries/integrations';
import {
  useMonthSend,
  useMonthStatus,
  type MonthSendOverview,
  type MonthStatus,
} from '@/lib/queries/monthSend';
import type { KaipokeJob } from '@/lib/schemas/integration';

import { monthLabel } from './expandMonth';
import { countsText, excludedCount, nightWhen, sendLeftovers, weekLabel } from './MonthSendPanel';

/** JST の今月と来月 ("YYYY-MM")。 */
export function currentAndNextMonth(now: Date = new Date()): [string, string] {
  const jst = new Date(now.getTime() + 9 * 60 * 60 * 1000);
  const base = jst.getUTCFullYear() * 12 + jst.getUTCMonth();
  const fmt = (idx: number) => `${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, '0')}`;
  return [fmt(base), fmt(base + 1)];
}

function fmtWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

/** 「スケジュールで見る」で開く週の日 ("YYYY-MM-DD")：いまの月は今日、ほかの月はその月の 1 日。 */
export function scheduleWeekDate(month: string, now: Date = new Date()): string {
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(
    now.getDate(),
  ).padStart(2, '0')}`;
  return today.startsWith(month) ? today : `${month}-01`;
}

/** 記録の数 (「最近 N 件の記録の中にはありません」の N)。 */
const RECENT_LIMIT = 20;

const SEND_OPS = new Set(['apply', 'events-outbound']);
const INBOUND_OPS = new Set(['smart-apply', 'apply-inbound', 'replace-inbound', 'apply-events']);

/** 記録のうち、いちばん新しい「済み」の時刻 (並びは新しい順で来る)。 */
export function lastDone(jobs: KaipokeJob[], ops: Set<string>): string | null {
  const job = jobs.find((j) => j.status === 'completed' && ops.has(jobOp(j) ?? ''));
  return job ? fmtWhen(job.completed_at ?? job.created_at) : null;
}

export function MonthStatusCard() {
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const [thisMonth, nextMonth] = currentAndNextMonth();
  const offices = useDailySyncOffices(isAdmin);
  const office = offices[0] ?? null;
  const overview = useDailySyncMonths(office?.id ?? null);
  // 「仕組みのようす」の記録と同じ問い合わせ (同じキー) なので、二度は読まない。
  const jobs = useKaipokeJobs({ limit: RECENT_LIMIT }).data?.items ?? [];
  const none = `最近 ${RECENT_LIMIT} 件の記録の中にはありません`;
  const lastSent = lastDone(jobs, SEND_OPS);
  const lastIn = lastDone(jobs, INBOUND_OPS);
  const monthCounts = useMonthStatus([thisMonth, nextMonth]);

  return (
    <Card className="space-y-3 p-5" data-testid="month-status">
      <div className="flex flex-wrap items-baseline gap-3">
        <h2 className="font-serif text-lg font-bold text-text-primary">今月のようす</h2>
        <span className="text-sm text-text-muted">
          読むだけです。ボタンはスケジュールの帯にあります。
        </span>
      </div>
      <ul className="divide-y divide-border-default rounded-md border border-border-default">
        {[thisMonth, nextMonth].map((m) => (
          <MonthRow
            key={m}
            month={m}
            isCurrent={m === thisMonth}
            counts={monthCounts.data?.months.find((x) => x.month === m)}
            countsError={monthCounts.isError}
            sync={
              office
                ? (overview.data?.months.find((x) => x.month === m)?.started ?? null)
                : undefined
            }
          />
        ))}
      </ul>
      <p className="text-sm text-text-secondary" data-testid="month-status-recent">
        最近カイポケへ送った：{lastSent ?? none}　／　最近カイポケから取り込んだ：
        {lastIn ?? none}
      </p>
      {office && offices.length > 1 && (
        <p className="text-xs text-text-muted">同期の状態は {office.name} のものです。</p>
      )}
    </Card>
  );
}

function MonthRow({
  month,
  isCurrent,
  counts,
  countsError,
  sync,
}: {
  month: string;
  isCurrent: boolean;
  /** 未送信・違い (読み込み中は undefined)。 */
  counts: MonthStatus | undefined;
  countsError: boolean;
  /** この月の同期を始めたか。undefined = 旗が OFF (出さない)・null = 分からない。 */
  sync: boolean | null | undefined;
}) {
  const expand = useExpandStatus(month);
  const expanded = expand.data?.expanded;
  const at = fmtWhen(expand.data?.expandedAt);
  const send = useMonthSend(month).data;
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 text-sm">
      <span className="w-28 font-bold text-text-primary">{monthLabel(month)}</span>
      <span className="text-text-secondary">
        展開：
        {expand.isLoading
          ? '確かめています…'
          : expand.isError
            ? '読めませんでした'
            : expanded
              ? `済み${at ? `（${at}）` : ''}`
              : 'まだです'}
      </span>
      <UnsentText counts={counts} error={countsError} isCurrent={isCurrent} />
      <span className="text-text-secondary" data-testid="month-status-send">
        月の予定を送る：{sendText(send)}
      </span>
      {sync !== undefined && (
        <span className="text-text-secondary">
          この月の同期：{sync === null ? '—' : sync ? '始めました' : 'まだです'}
        </span>
      )}
      <Link
        href={`/schedule?week=${scheduleWeekDate(month)}`}
        className="ml-auto text-sm font-medium text-brand-primary underline underline-offset-2"
      >
        スケジュールで見る →
      </Link>
    </li>
  );
}

function UnsentText({
  counts,
  error,
  isCurrent,
}: {
  counts: MonthStatus | undefined;
  error: boolean;
  isCurrent: boolean;
}) {
  if (error) return <span className="text-text-secondary">まだ送っていない：読めませんでした</span>;
  if (!counts) return <span className="text-text-muted">まだ送っていない：数えています…</span>;
  const weeks = counts.weeks.filter((w) => (w.unsent ?? 0) > 0);
  const read = fmtWhen(counts.read_at);
  return (
    <>
      <span className="text-text-secondary" data-testid="month-status-unsent">
        まだ送っていない（明日から）：
        <b className={counts.unsent > 0 ? 'text-warning-strong' : 'text-text-primary'}>
          {counts.unsent} 件
        </b>
        {weeks.length > 0 && (
          <span className="ml-1 text-xs text-text-muted">
            （{weeks.map((w) => `${weekLabel(w.week_start)} ${w.unsent}`).join('・')}）
          </span>
        )}
        {counts.blocked > 0 && (
          <span className="ml-1 text-xs text-text-muted">
            ほかに担当なしなどで送れない {counts.blocked} 件
          </span>
        )}
        {counts.unread_weeks > 0 && (
          <span className="ml-1 text-xs text-text-muted">
            まだカイポケを読んでいない週 {counts.unread_weeks}
          </span>
        )}
      </span>
      {isCurrent && (
        <span className="text-text-secondary" data-testid="month-status-diff">
          カイポケとの違い（今日まで）：<b className="text-text-primary">{counts.past_diff} 件</b>
        </span>
      )}
      <span className="text-xs text-text-muted">
        {read ? `カイポケを最後に読んだ：${read}` : 'この月のカイポケはまだ読んでいません'}
      </span>
    </>
  );
}

/** 月の予定をまとめて送るのようす。 */
export function sendText(send: MonthSendOverview | undefined): string {
  if (!send) return '—';
  const active = send.active && send.active.month === send.month ? send.active : null;
  if (active?.state === 'running') return `送っています（${countsText(active.totals)}）`;
  if (active?.state === 'scheduled') return `${nightWhen(active.scheduled_at)}に送ります`;
  const step = send.step;
  const when = fmtWhen(step.last_sent_at);
  if (step.state === 'done') {
    const n = excludedCount(step.excluded);
    const parts = [when, n > 0 ? `担当なしなどで送らなかった ${n} 件` : null].filter(Boolean);
    return `済み${parts.length ? `（${parts.join('・')}）` : ''}`;
  }
  if (!send.latest || !when) {
    const ended = send.last_schedule;
    if (ended?.state === 'cancelled') return 'まだです（予約は取り消しました）';
    if (ended) return 'まだです（予約を取り下げました）';
    return 'まだです';
  }
  const left = sendLeftovers(step);
  return `最後に送った ${when}${left.length ? `（${left.join('・')}）` : ''}`;
}
