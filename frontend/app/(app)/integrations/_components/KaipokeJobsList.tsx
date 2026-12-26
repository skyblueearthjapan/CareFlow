'use client';

/**
 * KaipokeJobsList — 連携の画面「仕組みのようす」の「最近やったことの記録」
 * (設計 renkei-page-redesign-design-2026-12-05.md §3-5)。
 *
 * 押した操作を、日時・やったこと (どの週・どの月)・結果・押した人・A4 の表で出す。結果はふつうの言葉と
 * 件数で書き、英語の状態 (completed / failed など) やロボットの手順のログは出さない。
 * うまくいかなかった行 (失敗・結果不明・飛ばした) は、記録の下に 1 行ずつ理由を出し、
 * 全部は［詳しく］(/integrations/kaipoke/[id]) で見る。
 * 「結果不明」は書けたか分からない行で、失敗とは分けて出す (送り直すと二重になるため・要目視)。
 * 前にあった［fetch ジョブ登録］［push ジョブ登録］は使っていないので外した (12/5)。
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { PlanActualReportButton } from '@/components/integrations/PlanActualReportButton';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { isPlanActualJob, isReportableJob, jobMonth, jobOp, recordOpLabel } from '@/lib/kaipokeOps';
import type { KaipokeJob, KaipokeJobItem } from '@/lib/schemas/integration';
import { useAdminUsers } from '@/lib/queries/admin-users';
import { useKaipokeJobs } from '@/lib/queries/integrations';

const PAGE = 20;
/** 記録の下に出す、うまくいかなかった行の数 (残りは［詳しく］で見る)。 */
const PROBLEM_ROWS = 3;

export const STATUS_TEXT: Record<string, string> = {
  completed: '済み',
  failed: '失敗',
  running: '動いています',
  pending: '待っています',
  cancelled: '止めました',
};

function num(v: unknown): number | null {
  return typeof v === 'number' ? v : null;
}

function isFinished(job: Pick<KaipokeJob, 'status'>): boolean {
  return job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled';
}

/** 1 行の結果のうち、人が見ること。null = うまくいった行・まだの行。 */
export type ItemProblem = 'failed' | 'unknown' | 'skipped';

export function itemProblem(
  item: Pick<KaipokeJobItem, 'status'>,
  jobFinished: boolean,
): ItemProblem | null {
  const s = item.status;
  if (s === 'failed') return 'failed';
  // error = 送った後で書けたか分からない行 (古い記録)。失敗と言うと送り直されて二重になる
  if (s === 'unknown' || (s as string) === 'error') return 'unknown';
  if (s === 'skipped') return 'skipped';
  // 終わったのに結果の返らなかった行は、書けたか分からない (要目視)。
  if (jobFinished && (s === 'pending' || s === 'running')) return 'unknown';
  return null;
}

export const PROBLEM_TEXT: Record<ItemProblem, string> = {
  failed: '失敗',
  unknown: '結果不明（要目視）',
  skipped: '飛ばした',
};

/** 理由のコード → ふつうの言葉 (backend sync_report_items.REASON_LABELS と同じコード)。 */
const REASON_TEXT: Record<string, string> = {
  past: '今日と過ぎた日なので、送っていません',
  unassigned: '担当がいないので、送っていません',
  rpa_unsupported: 'この区分の予定は送れないので、送っていません',
  month_boundary: '月をまたぐ日の移動なので、カイポケで手で動かしてください',
  staff_qualification_missing:
    '担当の資格が未登録なので、送っていません（職員の登録で資格を入れてください）',
  staff_qualification_ambiguous:
    '同じ名前の職員で資格が食い違うので、送っていません（職員の登録を合わせてください）',
  patient_insurance_missing:
    '保険が未登録なので、送っていません（患者の登録で保険を入れてください）',
  patient_office_missing:
    '主担当拠点が未登録なので、送っていません（患者の登録で拠点を入れてください）',
  visit_time_invalid:
    '開始と終了の時刻が逆か同じなので、送っていません（予定の時刻を合わせてください）',
  user_not_found: 'カイポケで利用者の名前が見つかりません',
  entry_not_found: 'カイポケで、その予定が見つかりません',
  delete_button_not_found: 'カイポケで予定を消せませんでした',
  delete_not_accepted: 'カイポケが、予定を消すのを受け付けませんでした',
  delete_not_verified: '予定を消せたか、確かめられませんでした',
  staff_select_not_shown: 'カイポケで職員の欄が出ませんでした',
  register_failed: 'カイポケで登録が終わりませんでした',
  job_division_unset:
    '担当の職種が分かりません（何も変えていません。職員の登録で職種を確かめてください）',
  job_division_mismatch:
    '担当の職種が、らく助とカイポケで違います（何も変えていません。両方の職員の登録を確かめてください）',
  staff_not_found:
    'カイポケの職員の一覧に、担当が見つかりません（職員の登録や名前の書き方を確かめてください）',
  add_failed_nothing_deleted: '足せませんでした（前の予定はそのままです）',
  old_row_remains_duplicate:
    '足せましたが、前の予定が残っています（二重なのでカイポケで消してください）',
  add_failed_rolled_back: '足せなかったので、前の予定を入れ戻しました',
  rolled_back_without_staff:
    '前の予定を入れ戻しましたが、担当が空です（カイポケで担当を入れてください）',
  grade_change_rollback: '区分を変えられなかったので、前の予定を入れ戻しました',
  add_failed_row_lost: '足せず、前の予定も消えています（カイポケで入れてください）',
  add_may_have_registered: '登録できたかもしれません（カイポケで確かめてください）',
  add_failed_old_row_intact: '足せませんでした（前の予定は残っています）',
  invalid_date_from: '前の日付が読めませんでした',
  unknown: '理由が分かりません',
  no_rpa_result: '結果が返ってきませんでした（カイポケで確かめてください）',
  verify_failed: '書けたか確かめられませんでした（カイポケで確かめてください）',
  write_unverified: '前の行が書けたか分からないため、送っていません',
  human_check: 'カイポケの確認画面が出たため、送っていません',
  login_lost: 'カイポケとのつながりが切れたため、送っていません',
  login_held: '今のつながり方では送れない処理のため、送っていません',
  not_attempted_page_broken: '通信や画面の失敗が続いたので、送っていません',
  not_attempted_after_unknown: '前の行が書けたか分からないので、送っていません',
  already_applied: 'カイポケに同じ予定がもうあります（送らなくてよい行です）',
};

/** 1 行の理由をふつうの言葉で。コードが分からず、元の文に英字が混ざるときは出さない。 */
export function itemReasonText(item: Pick<KaipokeJobItem, 'status' | 'content' | 'error_msg'>) {
  const content = (item.content ?? {}) as Record<string, unknown>;
  const reason = typeof content.reason === 'string' ? content.reason : null;
  const raw =
    item.error_msg ?? (typeof content.reason_label === 'string' ? content.reason_label : '');
  const isUnknown = itemProblem(item, true) === 'unknown';
  // 結果不明の行は、BE が「〜を送ったが、書けたか分からない（要目視）」に言い換えた理由を出す
  // (理由のコードは register_failed のように失敗寄りの言い方なので、A4・通知と食い違わないように)。
  if (isUnknown && raw && !/[A-Za-z]/.test(raw)) return raw;
  if (reason && REASON_TEXT[reason]) return REASON_TEXT[reason] as string;
  if (raw && !/[A-Za-z]/.test(raw)) return raw;
  return isUnknown ? '書けたか分かりません（カイポケで確かめてください）' : '理由が分かりません';
}

/** 1 行の中身 (例「12/7 09:00 山田 様」)。 */
export function itemWhatText(item: Pick<KaipokeJobItem, 'content'>): string {
  const c = (item.content ?? {}) as Record<string, unknown>;
  const parts: string[] = [];
  const d = typeof c.date === 'string' ? c.date : '';
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(d);
  if (m) parts.push(`${Number(m[1])}/${Number(m[2])}`);
  if (typeof c.start === 'string' && c.start) parts.push(c.start);
  if (typeof c.user_name === 'string' && c.user_name) parts.push(`${c.user_name} 様`);
  else if (typeof c.staff_name === 'string' && c.staff_name) parts.push(c.staff_name);
  return parts.join(' ') || '（中身が分かりません）';
}

interface Counts {
  success: number;
  failed: number;
  unknown: number;
  skipped: number;
}

/** 行の結果から数える (行に結果が無ければ null)。 */
function countsFromItems(job: Pick<KaipokeJob, 'status' | 'items'>): Counts | null {
  const items = job.items ?? [];
  const finished = isFinished(job);
  const c: Counts = { success: 0, failed: 0, unknown: 0, skipped: 0 };
  let settled = 0;
  for (const it of items) {
    const p = itemProblem(it, finished);
    if (p) {
      c[p] += 1;
      settled += 1;
    } else if (it.status === 'success' || it.status === 'completed') {
      c.success += 1;
      settled += 1;
    }
  }
  return settled > 0 ? c : null;
}

/** 明細 (result.details) 1 行の結果。BE の outcome を使い、無ければ status から読む (error = 結果不明)。 */
export function detailOutcome(d: Record<string, unknown>): keyof Counts {
  const v = typeof d.outcome === 'string' ? d.outcome : d.status;
  if (v === 'success' || v === 'skipped' || v === 'unknown') return v;
  if (v === 'error') return 'unknown';
  return 'failed';
}

/** カイポケから返った明細 (result.details)。BE が各行に outcome と reason_label を足して返す。 */
export function resultDetails(
  job: Pick<KaipokeJob, 'result_summary'>,
): Array<Record<string, unknown>> {
  const result = ((job.result_summary ?? {}) as Record<string, unknown>).result as
    | Record<string, unknown>
    | undefined;
  const raw = result?.details;
  return Array.isArray(raw)
    ? (raw as Array<Record<string, unknown>>).filter(
        (d) => !!d && typeof d === 'object' && typeof d.status === 'string',
      )
    : [];
}

/** 明細 1 行の中身 (例「12/9 山田」)。日付は YYYY-MM-DD なら「M/D」、日の数だけなら「N日」。 */
export function detailWhatText(d: Record<string, unknown>): string {
  const rawDate = d.date === null || d.date === undefined ? '' : String(d.date).trim();
  const iso = /^\d{4}-(\d{2})-(\d{2})/.exec(rawDate);
  const date = iso
    ? `${Number(iso[1])}/${Number(iso[2])}`
    : /^\d{1,2}$/.test(rawDate)
      ? `${Number(rawDate)}日`
      : rawDate;
  return [date, String(d.user ?? d.staff ?? '')].filter(Boolean).join(' ');
}

/** 明細 1 行の理由。英字の混ざる理由は出さない。 */
export function detailReasonText(d: Record<string, unknown>, o: ItemProblem): string {
  const label = typeof d.reason_label === 'string' ? d.reason_label : '';
  if (label && !/[A-Za-z]/.test(label)) return label;
  return o === 'unknown'
    ? '書けたか分かりません（カイポケで確かめてください）'
    : '理由が分かりません';
}

type MaybeCounts = { [K in keyof Counts]: number | null };

/**
 * 行の結果が無い記録 (古い記録・行を残さない操作) の件数。result.details があれば、BE と同じ決まり
 * (sync_report_items.classify_apply_detail・BE が outcome を足して返す) で数え直す。明細も無いときは
 * 件数を読み、RPA の failed は書けたか分からない行も含むので unknown を引く (unknown が無ければそのまま)。
 */
function countsFromResult(job: Pick<KaipokeJob, 'result_summary'>): MaybeCounts {
  const summary = (job.result_summary ?? {}) as Record<string, unknown>;
  const result = (summary.result ?? {}) as Record<string, unknown>;
  const details = resultDetails(job);
  if (details.length > 0) {
    const c: Counts = { success: 0, failed: 0, unknown: 0, skipped: 0 };
    for (const d of details) c[detailOutcome(d)] += 1;
    return c;
  }
  const unknown = num(result.unknown);
  const rawFailed = num(result.failed);
  return {
    success: num(result.success),
    failed: rawFailed !== null && unknown !== null ? Math.max(0, rawFailed - unknown) : rawFailed,
    unknown,
    skipped: num(result.skipped),
  };
}

/** 記録の件数。終わった記録は行の結果から、行の結果が無ければ result から数える。 */
export function recordCounts(
  job: Pick<KaipokeJob, 'status' | 'result_summary'> & { items?: KaipokeJob['items'] },
): MaybeCounts {
  const fromItems = isFinished(job)
    ? countsFromItems({ status: job.status, items: job.items ?? [] })
    : null;
  return fromItems ?? countsFromResult(job);
}

/** 結果を「済み 172 件・失敗 2 件・結果不明 1 件（要目視）」のように言葉と件数で書く。 */
export function recordResultText(
  job: Pick<KaipokeJob, 'status' | 'result_summary'> & { items?: KaipokeJob['items'] },
): string {
  const base = STATUS_TEXT[job.status] ?? '分かりません';
  const { success, failed, unknown, skipped } = recordCounts(job);
  const parts = [job.status === 'completed' && success !== null ? `済み ${success} 件` : base];
  if (failed !== null && failed > 0) parts.push(`失敗 ${failed} 件`);
  if (unknown !== null && unknown > 0) parts.push(`結果不明 ${unknown} 件（要目視）`);
  if (skipped !== null && skipped > 0) parts.push(`飛ばした ${skipped} 件`);
  return parts.join('・');
}

const MONTH_OPS = new Set(['expand', 'plan-actual-compare', 'export', 'diff', 'diff-local']);

/** どの週・どの月の操作か (例「12/7 の週」「1月」)。分からなければ null。 */
export function recordTargetText(job: Pick<KaipokeJob, 'params' | 'week_start'>): string | null {
  const month = jobMonth(job);
  const op = jobOp(job);
  if (month && (!op || MONTH_OPS.has(op))) return `${Number(month.slice(5))}月`;
  const ws = typeof job.params?.week_start === 'string' ? job.params.week_start : job.week_start;
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(ws ?? '');
  return m ? `${Number(m[1])}/${Number(m[2])} の週` : null;
}

/** 行の結果が無いまま失敗した記録の理由。日本語の理由だけを出し、英語の理由は［詳しく］へ回す。 */
export function jobFailureText(job: Pick<KaipokeJob, 'result_summary'>): string {
  const err = ((job.result_summary ?? {}) as Record<string, unknown>).error;
  if (typeof err === 'string' && err.trim() && !/[A-Za-z]/.test(err)) return err.trim();
  return '理由は［詳しく］で見られます。';
}

function whenText(job: KaipokeJob): string {
  const d = new Date(job.completed_at ?? job.started_at ?? job.created_at);
  if (Number.isNaN(d.getTime())) return '--';
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

/** 押した人の名前 (アカウントの呼び名 → 記録に残した名前)。分からなければ「—」。 */
export function useWhoPressed(): (job: KaipokeJob) => string {
  const users = useAdminUsers({ includeDeleted: true, limit: 500 }).data?.items;
  const names = useMemo(() => {
    const map = new Map<string, string>();
    for (const u of users ?? []) {
      const name = u.display_name || u.username || (u.email ? u.email.split('@')[0] : '');
      if (name) map.set(u.id, name);
    }
    return map;
  }, [users]);
  return (job) => {
    const byId = job.created_by_user_id ? names.get(job.created_by_user_id) : undefined;
    if (byId) return byId;
    const meta = ((job.result_summary ?? {}) as Record<string, unknown>).report_meta as
      | Record<string, unknown>
      | undefined;
    const executor = typeof meta?.executor_name === 'string' ? meta.executor_name : '';
    return executor || '—';
  };
}

export function KaipokeJobsList() {
  const [limit, setLimit] = useState(PAGE);
  const { data, isLoading, isError } = useKaipokeJobs({ limit });
  const whoPressed = useWhoPressed();
  const jobs = data?.items;
  const total = data?.total ?? 0;

  return (
    <section className="space-y-3" data-testid="recent-records">
      <h3 className="text-base font-bold text-text-primary">最近やったことの記録</h3>
      {isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-3/4" />
        </div>
      ) : isError ? (
        <Alert variant="destructive">
          <AlertTitle>記録を読めませんでした</AlertTitle>
          <AlertDescription>少し待ってから、もう一度ページを開いてください。</AlertDescription>
        </Alert>
      ) : !jobs || jobs.length === 0 ? (
        <p className="text-sm text-text-muted">まだ記録はありません。</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-border-default text-left text-text-secondary">
              <tr>
                <th className="px-3 py-2 font-medium">日時</th>
                <th className="px-3 py-2 font-medium">やったこと</th>
                <th className="px-3 py-2 font-medium">結果</th>
                <th className="px-3 py-2 font-medium">押した人</th>
                <th className="px-3 py-2 font-medium">
                  <span className="sr-only">A4・詳しく</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <JobRows key={job.id} job={job} who={whoPressed(job)} />
              ))}
            </tbody>
          </table>
          {total > jobs.length && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="mt-2"
              onClick={() => setLimit((n) => n + PAGE)}
            >
              もっと見る
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

function JobRows({ job, who }: { job: KaipokeJob; who: string }) {
  // 予定と実績の見比べは月ごとの専用の A4 (jobs/{id}/report ではない)。
  const planActualMonth = isPlanActualJob(job) && job.status === 'completed' ? jobMonth(job) : null;
  const finished = isFinished(job);
  const items = job.items ?? [];
  // 行の結果が無い記録は、カイポケから返った明細の失敗・結果不明の行を同じ形で出す。
  const problems: Array<{ key: string; p: ItemProblem; what: string; reason: string }> =
    items.length > 0
      ? items.flatMap((it) => {
          const p = itemProblem(it, finished);
          return p ? [{ key: it.id, p, what: itemWhatText(it), reason: itemReasonText(it) }] : [];
        })
      : resultDetails(job).flatMap((d, i) => {
          const o = detailOutcome(d);
          return o === 'failed' || o === 'unknown'
            ? [
                {
                  key: `d${i}`,
                  p: o,
                  what: detailWhatText(d) || '（中身が分かりません）',
                  reason: detailReasonText(d, o),
                },
              ]
            : [];
        });
  const counts = recordCounts(job);
  const hasFailed = job.status === 'failed' || (counts.failed ?? 0) > 0;
  const hasUnknown = (counts.unknown ?? 0) > 0;
  const target = recordTargetText(job);
  const shown = problems.slice(0, PROBLEM_ROWS);
  const rest = problems.length - shown.length;
  // 行の結果が無いまま失敗した記録は、記録そのものの理由を 1 行で出す。
  const failedWithoutRows = job.status === 'failed' && problems.length === 0;
  const hasSubRow = problems.length > 0 || failedWithoutRows;

  return (
    <>
      <tr
        className={hasSubRow ? 'text-sm' : 'border-b border-border-default text-sm last:border-0'}
      >
        <td className="tnum whitespace-nowrap px-3 py-2 text-text-secondary">{whenText(job)}</td>
        <td className="px-3 py-2 text-text-primary">
          {recordOpLabel(job)}
          {target && <span className="ml-1 text-text-secondary">（{target}）</span>}
        </td>
        <td
          className={
            hasFailed
              ? 'px-3 py-2 font-bold text-error'
              : hasUnknown
                ? 'px-3 py-2 font-bold text-warning-strong'
                : 'px-3 py-2 text-text-secondary'
          }
        >
          {recordResultText(job)}
        </td>
        <td className="whitespace-nowrap px-3 py-2 text-text-secondary">{who}</td>
        <td className="whitespace-nowrap px-3 py-2">
          <span className="inline-flex items-center gap-2">
            {isReportableJob(job) && (
              <SyncReportButton jobId={job.id} label="A4" className="h-7 px-2 text-xs" />
            )}
            {planActualMonth && (
              <PlanActualReportButton
                month={planActualMonth}
                label="A4"
                className="h-7 px-2 text-xs"
              />
            )}
            <Link
              href={`/integrations/kaipoke/${job.id}`}
              className="text-xs font-medium text-brand-primary underline underline-offset-2"
            >
              詳しく
            </Link>
          </span>
        </td>
      </tr>
      {hasSubRow && (
        <tr className="border-b border-border-default last:border-0" data-testid="record-problems">
          <td />
          <td colSpan={4} className="px-3 pb-2">
            {failedWithoutRows && (
              <p className="text-xs text-text-secondary">失敗の理由：{jobFailureText(job)}</p>
            )}
            {shown.length > 0 && (
              <ul className="space-y-0.5 text-xs">
                {shown.map(({ key, p, what, reason }) => (
                  <li key={key} className="flex flex-wrap gap-x-2">
                    <span
                      className={
                        p === 'failed'
                          ? 'font-bold text-error'
                          : p === 'unknown'
                            ? 'font-bold text-warning-strong'
                            : 'text-text-muted'
                      }
                    >
                      {PROBLEM_TEXT[p]}
                    </span>
                    <span className="tnum text-text-primary">{what}</span>
                    <span className="text-text-secondary">{reason}</span>
                  </li>
                ))}
              </ul>
            )}
            {rest > 0 && (
              <p className="mt-0.5 text-xs text-text-muted">
                ほかに {rest} 行あります。［詳しく］で全部を見られます。
              </p>
            )}
          </td>
        </tr>
      )}
    </>
  );
}
