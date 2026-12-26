'use client';

/**
 * MonthSendPanel — 2「月の予定を送る」の［N月の予定をまとめて送る］(設計 renkei-page-redesign §3-2・§15)。
 *
 * - 押す前：送る週と件数 (今月のようすと同じ数え方・保存済みのカイポケの写しから) を週ごとに出す。
 *   ［N月の予定をまとめて送る］(すぐ) と［今夜 22 時に送る］(予約) の 2 つ。
 * - 送っている間：週ごとの「済み／送っている／待ち」と［止める］。画面を閉じても続き、開き直すと同じ姿。
 * - 終わった後：週ごとの結果・送れなかった行 (理由) ・結果不明の行・［失敗した週だけもう一度送る］。
 * 中身は BE が持つ (GET /integrations/month-send)。カイポケは BE が週ごとに読み直してから送る。
 */
import { useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { SendCheckNotice } from '@/components/integrations/SendCheckNotice';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { fmtWhen } from '@/lib/format/when';
import {
  useMonthSend,
  useMonthStatus,
  useRetryMonthSend,
  useStartMonthSend,
  useStopMonthSend,
  type MonthSendRun,
  type MonthSendStep,
  type MonthSendWeek,
  type MonthStatusWeek,
} from '@/lib/queries/monthSend';

import { EmergencyStopButton } from './EmergencyStopButton';

/** "2027-01" → "1月" */
export function shortMonth(month: string): string {
  return `${Number(month.split('-')[1])}月`;
}

function md(iso: string): string {
  const [, m, d] = iso.split('-');
  return `${Number(m)}/${Number(d)}`;
}

/** "2026-12-28" → "12/28 の週" */
export function weekLabel(weekStart: string): string {
  return `${md(weekStart)} の週`;
}

const JST_OFFSET_MS = 9 * 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;

/** 日本の時刻での年・月・日・時・分 (端末の時計の地域によらない・BE の JST と合わせる)。 */
function jstParts(d: Date) {
  const j = new Date(d.getTime() + JST_OFFSET_MS);
  return {
    y: j.getUTCFullYear(),
    m: j.getUTCMonth() + 1,
    d: j.getUTCDate(),
    h: j.getUTCHours(),
    mi: j.getUTCMinutes(),
  };
}

/** "YYYY-MM-DD" (日本の日付)。 */
function ymd(d: Date): string {
  const p = jstParts(d);
  return `${p.y}-${String(p.m).padStart(2, '0')}-${String(p.d).padStart(2, '0')}`;
}

/** 明日 ("YYYY-MM-DD"・日本の日付)。 */
function tomorrowIso(now: Date = new Date()): string {
  return ymd(new Date(now.getTime() + DAY_MS));
}

/** 次の日本の 22 時 (BE の next_tonight と同じ：22 時を過ぎていれば翌日の 22 時)。 */
export function nextNight(now: Date = new Date()): Date {
  const p = jstParts(now);
  let at = Date.UTC(p.y, p.m - 1, p.d, 22) - JST_OFFSET_MS;
  if (at <= now.getTime()) at += DAY_MS;
  return new Date(at);
}

/** 予約の時刻の言い方 (日本の時刻)：「今夜 22 時」「明日（12/6）22 時」「12/8 22 時」。 */
export function nightWhen(at: string | Date | null | undefined, now: Date = new Date()): string {
  const d = at instanceof Date ? at : at ? new Date(at) : null;
  if (!d || Number.isNaN(d.getTime())) return '22 時';
  const p = jstParts(d);
  const hm = p.mi === 0 ? `${p.h} 時` : `${p.h}:${String(p.mi).padStart(2, '0')}`;
  if (ymd(d) === ymd(now)) return `今夜 ${hm}`;
  if (ymd(d) === tomorrowIso(now)) return `明日（${p.m}/${p.d}）${hm}`;
  return `${p.m}/${p.d} ${hm}`;
}

/** 送れた・失敗・結果不明の数 (失敗と結果不明は 1 件以上のときだけ)。 */
export function countsText(t: { sent: number; failed: number; unknown: number }): string {
  const parts = [`送れた ${t.sent} 件`];
  if (t.failed > 0) parts.push(`失敗 ${t.failed} 件`);
  if (t.unknown > 0) parts.push(`結果不明 ${t.unknown} 件`);
  return parts.join('・');
}

/** 2 の札が「済み」でないわけ (人が止めた・止まった・失敗・結果不明・その後に変えた)。 */
export function sendLeftovers(step: MonthSendStep): string[] {
  const t = step.totals;
  const out: string[] = [];
  if (step.run_state === 'stopped') out.push('途中で止めました');
  if (step.run_state === 'failed') out.push('途中で止まりました');
  if (t) {
    if (t.failed > 0) out.push(`失敗 ${t.failed} 件`);
    if (t.unknown > 0) out.push(`結果不明 ${t.unknown} 件`);
    if (t.week_errors > 0) out.push(`送れなかった週 ${t.week_errors}`);
    if (t.not_sent_weeks > 0) out.push(`送っていない週 ${t.not_sent_weeks}`);
    if (t.stopped_weeks > 0 && step.run_state !== 'stopped') {
      out.push(`途中で止めた週 ${t.stopped_weeks}`);
    }
  }
  if (step.changed_after) out.push('その後に予定を変えています');
  return out;
}

/** 担当なしなどで送らなかった行の合計。 */
export function excludedCount(excluded: Record<string, number> | undefined): number {
  return Object.values(excluded ?? {}).reduce((a, n) => a + n, 0);
}

/** 週の 1 行の状態の言葉。 */
export function weekStateText(w: MonthSendWeek): string {
  const c = w.counts;
  switch (w.state) {
    case 'waiting':
      return '待ち';
    case 'reading':
      return 'カイポケを読み直しています';
    case 'sending':
      return typeof w.processed === 'number' && typeof w.total === 'number' && w.total > 0
        ? `送っています ${w.processed} / ${w.total}`
        : '送っています';
    case 'stopped':
      return `止めました${c ? `（済み ${c.sent}）` : ''}`;
    case 'not_sent':
      return '送っていません';
    case 'failed':
      if (w.error) return '送れませんでした';
      return `済み ${c?.sent ?? 0}・失敗 ${c?.failed ?? 0}`;
    case 'done': {
      if (w.note) return w.note;
      const parts = [`済み ${c?.sent ?? 0}`];
      if (c && c.unknown > 0) parts.push(`結果不明 ${c.unknown}`);
      if (c && c.excluded > 0) parts.push(`送らなかった ${c.excluded}`);
      return parts.join('・');
    }
  }
}

function weekTone(w: MonthSendWeek): string {
  if (w.state === 'failed' || (w.counts && w.counts.failed > 0)) return 'bg-error-bg text-error';
  if ((w.counts && w.counts.unknown > 0) || w.attention) return 'bg-warning-bg text-warning-strong';
  if (w.state === 'done') return 'bg-success-bg text-success';
  if (w.state === 'reading' || w.state === 'sending') return 'bg-brand-primary text-white';
  return 'bg-bg-muted text-text-muted';
}

function WeekName({
  weekStart,
  from,
  to,
  crosses,
  month,
}: {
  weekStart: string;
  from: string;
  to: string;
  crosses: boolean;
  month: string;
}) {
  return (
    <>
      {weekLabel(weekStart)}
      {crosses && (
        <span className="ml-2 text-xs text-text-muted">
          {shortMonth(month)}の日だけ（{md(from)}〜{md(to)}）
        </span>
      )}
    </>
  );
}

type ConfirmKind = 'now' | 'tonight' | 'retry';

export function MonthSendPanel({
  month,
  busy,
  credentialsConfigured,
}: {
  month: string;
  /** ほかのカイポケの操作が動いている (この月の送信のほかに)。 */
  busy: boolean;
  credentialsConfigured: boolean;
}) {
  const overview = useMonthSend(month);
  const status = useMonthStatus([month]);
  const start = useStartMonthSend();
  const stop = useStopMonthSend();
  const retry = useRetryMonthSend();
  const [confirm, setConfirm] = useState<ConfirmKind | null>(null);

  const data = overview.data;
  const active = data?.active ?? null;
  const latest = data?.latest ?? null;
  const ownActive = active && active.month === month ? active : null;
  const otherActive = active && active.month !== month ? active : null;
  const label = shortMonth(month);

  const tomorrow = tomorrowIso();
  const previewWeeks: MonthStatusWeek[] = (status.data?.months[0]?.weeks ?? []).filter(
    (w) => w.date_to >= tomorrow,
  );
  const previewTotal = previewWeeks.reduce((s, w) => s + (w.unsent ?? 0), 0);
  const unread = previewWeeks.filter((w) => w.unsent === null).length;

  const pending = start.isPending || retry.isPending;
  const blocked = useKaipokeBlocked();
  const disabled = !credentialsConfigured || busy || Boolean(active) || pending || blocked;
  const night = nextNight();
  // 同じ夜に、月の締め (月の実績) の予約も入っているか (どちらを先に送るかを知らせる)。
  const actualSameNight = (data?.actual_schedules ?? []).find(
    (a) => a.scheduled_at && ymd(new Date(a.scheduled_at)) === ymd(night),
  );

  const onConfirm = async () => {
    const kind = confirm;
    setConfirm(null);
    try {
      if (kind === 'retry' && latest) {
        await retry.mutateAsync({ id: latest.id, mode: 'now' });
        toast.success('送れなかった週を、もう一度送り始めました。進み具合はこの札に出ます。');
      } else if (kind === 'now' || kind === 'tonight') {
        const res = await start.mutateAsync({ month, mode: kind });
        toast.success(
          kind === 'now'
            ? `${label}の予定を送り始めました。画面を閉じても続きます。`
            : `${nightWhen(res.active?.scheduled_at ?? nextNight())}に${label}の予定を送ります。`,
        );
      }
    } catch (e) {
      toast.error(apiErrorMessage(e, '始められませんでした'));
    }
  };

  const onStop = (run: MonthSendRun) => {
    stop.mutate(run.id, {
      onError: (e) => toast.error(apiErrorMessage(e, '止められませんでした')),
    });
  };

  if (overview.isLoading) {
    return <p className="text-sm text-text-muted">読み込んでいます…</p>;
  }

  return (
    <div className="space-y-3" data-testid="month-send">
      {otherActive && (
        <p className="rounded-md bg-bg-muted px-3 py-2 text-sm text-text-secondary">
          いま{shortMonth(otherActive.month)}の予定を
          {otherActive.state === 'scheduled'
            ? `${nightWhen(otherActive.scheduled_at)}に送る予約が入っています`
            : '送っています'}
          。終わるまで、この月はまとめて送れません。
        </p>
      )}

      {ownActive?.state === 'scheduled' && (
        <div
          className="flex flex-wrap items-center gap-3 rounded-md border border-brand-primary/40 p-3 text-sm"
          data-testid="month-send-scheduled"
        >
          <span className="text-text-primary">
            {nightWhen(ownActive.scheduled_at)}に{label}
            の予定を送ります
            {ownActive.created_by ? `（${ownActive.created_by} が予約しました）` : ''}。
          </span>
          <Button
            variant="outline"
            size="sm"
            className="ml-auto"
            disabled={stop.isPending}
            onClick={() => onStop(ownActive)}
          >
            予約を取り消す
          </Button>
        </div>
      )}

      {ownActive?.state === 'running' && (
        <RunningRun run={ownActive} stopPending={stop.isPending} onStop={() => onStop(ownActive)} />
      )}

      {!ownActive && (
        <>
          <p className="text-sm text-text-secondary">
            らく助で作った{label}
            の予定を、カイポケへまとめて送ります。週ごとに、送る直前にカイポケをもう一度読んで比べます。
          </p>
          {previewWeeks.length === 0 ? (
            <p className="text-sm text-text-muted" data-testid="month-send-no-days">
              明日から月末までに、送る日がありません。
            </p>
          ) : (
            <table className="w-full text-sm" data-testid="month-send-preview">
              <thead>
                <tr className="border-b border-border-default text-left text-xs text-text-muted">
                  <th className="py-1 font-medium">週</th>
                  <th className="py-1 text-right font-medium">送る件数（めやす）</th>
                </tr>
              </thead>
              <tbody>
                {previewWeeks.map((w) => (
                  <tr key={w.week_start} className="border-b border-border-default/60">
                    <td className="py-1.5">
                      <WeekName
                        weekStart={w.week_start}
                        from={w.date_from < tomorrow ? tomorrow : w.date_from}
                        to={w.date_to}
                        crosses={w.crosses_month}
                        month={month}
                      />
                    </td>
                    <td className="tnum py-1.5 text-right">
                      {w.unsent === null ? (
                        <span className="text-xs text-text-muted">まだ読んでいません</span>
                      ) : (
                        w.unsent
                      )}
                    </td>
                  </tr>
                ))}
                <tr className="font-bold">
                  <td className="py-1.5">{label}の合計</td>
                  <td className="tnum py-1.5 text-right">{previewTotal}</td>
                </tr>
              </tbody>
            </table>
          )}
          {unread > 0 && (
            <p className="text-xs text-text-muted">
              「まだ読んでいません」の週は、送るときにカイポケを読んで数えます。
            </p>
          )}
          <SendCheckNotice check={data?.send_check} scopeLabel={`${label}の予定`} />
          <div className="flex flex-wrap items-center gap-3">
            <Button
              disabled={disabled || previewWeeks.length === 0}
              onClick={() => setConfirm('now')}
              data-testid="month-send-now"
            >
              ⇧ {label}の予定をまとめて送る
            </Button>
            <Button
              variant="outline"
              disabled={disabled || previewWeeks.length === 0}
              onClick={() => setConfirm('tonight')}
              data-testid="month-send-tonight"
            >
              {nightWhen(night)}に送る
            </Button>
            <span className="text-xs text-text-muted">途中で画面を閉じても続きます。</span>
          </div>
          {busy && !active && (
            <p className="text-xs text-text-muted">ほかのカイポケの操作が終わると押せます。</p>
          )}
          <p className="text-xs text-text-muted">
            今日と過ぎた日は送りません。月をまたぐ週は、{label}の日だけを送ります。
          </p>
        </>
      )}

      {!ownActive && data?.last_schedule && <LastSchedule run={data.last_schedule} />}
      {!ownActive && latest && (
        <LastResult
          run={latest}
          step={data?.step}
          retryDisabled={disabled}
          onRetry={() => setConfirm('retry')}
        />
      )}

      <Dialog open={confirm !== null} onOpenChange={(o) => !o && setConfirm(null)}>
        <DialogContent className="max-w-lg gap-4 text-sm">
          <DialogHeader>
            <DialogTitle>
              {confirm === 'tonight'
                ? `${nightWhen(night)}に${label}の予定を送りますか？`
                : confirm === 'retry'
                  ? '送れなかった週を、もう一度送りますか？'
                  : `${label}の予定を、いまカイポケへまとめて送りますか？`}
            </DialogTitle>
            <DialogDescription asChild>
              <div className="space-y-2 text-text-secondary">
                {confirm === 'retry' && latest ? (
                  <p>
                    {latest.retry_weeks.map(weekLabel).join('・')}
                    を、カイポケを読み直してから送ります。結果不明の行がある週は送りません（カイポケの画面で確かめてから、［週ごとに送る（詳しく）］で送ってください）。
                  </p>
                ) : (
                  <p>
                    {previewWeeks.length} 週を、週ごとにカイポケを読み直してから送ります（めやす{' '}
                    {previewTotal} 件）。今日と過ぎた日は送りません。
                  </p>
                )}
                <p>
                  送っている間は、ほかのカイポケの操作は待ってください。画面を閉じても続きます。
                </p>
                {confirm === 'tonight' && actualSameNight?.scheduled_at && (
                  <p
                    className="rounded-md bg-warning-bg px-3 py-2 text-warning-strong"
                    data-testid="month-send-actual-same-night"
                  >
                    {nightWhen(actualSameNight.scheduled_at)}には、「月の締め：実績を合わせる」（
                    {shortMonth(actualSameNight.month)}の実績）の予約も入っています。
                    {new Date(actualSameNight.scheduled_at).getTime() <= night.getTime()
                      ? '実績を先に送り、終わってから予定を送り始めます。実績が長引いて予約の時刻から 3 時間を過ぎると、予定の予約は取り下げてお知らせします。'
                      : '予定を先に送り、終わってから実績を送ります。予定が長引いて 3 時間を過ぎると、実績の予約は取り下げてお知らせします。'}
                  </p>
                )}
                {confirm !== 'tonight' && data?.evening_warning && (
                  <p
                    className="rounded-md bg-warning-bg px-3 py-2 text-warning-strong"
                    data-testid="month-send-evening"
                  >
                    夕方（17〜18
                    時）は、カイポケが混み、事務所の送信・取り込みとも重なりやすい時間です。急がなければ［今夜
                    22 時に送る］を使ってください。
                  </p>
                )}
              </div>
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)}>
              やめる
            </Button>
            <Button onClick={() => void onConfirm()} data-testid="month-send-confirm">
              {confirm === 'tonight' ? '予約する' : '送る'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function RunningRun({
  run,
  stopPending,
  onStop,
}: {
  run: MonthSendRun;
  stopPending: boolean;
  onStop: () => void;
}) {
  const t = run.totals;
  return (
    <div
      className="space-y-2 rounded-md border border-brand-primary/40 p-3"
      data-testid="month-send-running"
    >
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-sm font-medium text-text-primary" role="status">
          {run.stop_requested
            ? '止めています（いま送っている 1 件が終わると止まります）'
            : `${shortMonth(run.month)}の予定を送っています`}
          <span className="tnum ml-2 text-text-secondary">（{countsText(t)}）</span>
        </p>
        <span className="text-xs text-text-muted">
          {fmtWhen(run.started_at)} から{run.created_by ? `・${run.created_by} が押しました` : ''}
        </span>
        <span className="ml-auto">
          {!run.stop_requested && <EmergencyStopButton pending={stopPending} onConfirm={onStop} />}
        </span>
      </div>
      <WeekTable run={run} />
      {(t.failed > 0 || t.unknown > 0) && <Failures run={run} />}
      <p className="text-xs text-text-muted">
        ［止める］を押しても、ここまで送った分は残ります。残りは送りません。
      </p>
    </div>
  );
}

function WeekTable({ run }: { run: MonthSendRun }) {
  return (
    <table className="w-full text-sm" data-testid="month-send-weeks">
      <thead>
        <tr className="border-b border-border-default text-left text-xs text-text-muted">
          <th className="py-1 font-medium">週</th>
          <th className="py-1 font-medium">状態</th>
        </tr>
      </thead>
      <tbody>
        {run.weeks.map((w) => (
          <tr key={w.week_start} className="border-b border-border-default/60 align-top">
            <td className="py-1.5">
              <WeekName
                weekStart={w.week_start}
                from={w.date_from}
                to={w.date_to}
                crosses={w.crosses_month}
                month={run.month}
              />
            </td>
            <td className="py-1.5">
              <span className={`rounded px-2 py-0.5 text-xs font-medium ${weekTone(w)}`}>
                {weekStateText(w)}
              </span>
              {w.error && <p className="mt-1 text-xs text-error">{w.error}</p>}
              {!w.error && w.state === 'done' && w.attention && !w.note && (
                <p className="mt-1 text-xs text-warning-strong">
                  送らなかった予定：{excludedText(w.excluded)}
                </p>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const EXCLUDED_TEXT: Record<string, string> = {
  unassigned: '担当が決まっていない',
  rpa_unsupported: '自動で送れない種類（カイポケで手で入れます）',
  month_boundary: '月をまたいで日付を変えた（カイポケで手で合わせます）',
  staff_qualification_missing: '担当の資格が未登録',
  staff_qualification_ambiguous: '同じ名前の職員で資格が食い違う',
  patient_insurance_missing: '患者様の保険が未登録',
  patient_office_missing: '患者様の主担当拠点が未登録',
  visit_time_invalid: '開始と終了の時刻が逆か同じ',
};

export function excludedText(excluded: Record<string, number>): string {
  return Object.entries(excluded)
    .map(([k, n]) => `${EXCLUDED_TEXT[k] ?? 'そのほか'} ${n} 件`)
    .join('・');
}

function Failures({ run }: { run: MonthSendRun }) {
  const rows = run.weeks.flatMap((w) => w.failures.map((f) => ({ ...f, week: w.week_start })));
  const failed = rows.filter((r) => r.outcome === 'failed');
  const unknown = rows.filter((r) => r.outcome === 'unknown');
  const Row = ({ r }: { r: (typeof rows)[number] }) => (
    <li className="grid grid-cols-[8rem_1fr] gap-2 py-1.5">
      <div className="tnum">
        <b>
          {r.date ? md(r.date) : '—'} {r.start ?? ''}
        </b>
        <br />
        <span className="text-xs text-text-muted">
          {r.user_name}
          {r.staff_name ? `・${r.staff_name}` : ''}
        </span>
      </div>
      <div className="text-xs text-text-secondary">{r.reason}</div>
    </li>
  );
  return (
    <div className="space-y-2" data-testid="month-send-failures">
      {failed.length > 0 && (
        <div className="rounded-md border border-error/40 p-3">
          <p className="text-sm font-bold text-error">送れなかった予定 {run.totals.failed} 件</p>
          <ul className="divide-y divide-border-default">
            {failed.map((r, i) => (
              <Row key={`f-${i}`} r={r} />
            ))}
          </ul>
        </div>
      )}
      {unknown.length > 0 && (
        <div className="rounded-md border border-warning/40 p-3">
          <p className="text-sm font-bold text-warning-strong">
            結果不明（要目視） {run.totals.unknown} 件
          </p>
          <p className="text-xs text-text-muted">
            書けたか分からない予定です。もう一度送ると二重になることがあるので、カイポケの画面で確かめてください。カイポケに無かった予定は、［週ごとに送る（詳しく）］でその週を読み直して送ります。
          </p>
          <ul className="divide-y divide-border-default">
            {unknown.map((r, i) => (
              <Row key={`u-${i}`} r={r} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

const END_TEXT: Record<string, string> = {
  completed: '送り終えました',
  stopped: '途中で止めました',
  failed: '途中で止まりました',
};

/** 送り始める前に終わった最後の予約 (取り消した・取り下げた)。「最後に送った」とは分けて出す。 */
function LastSchedule({ run }: { run: MonthSendRun }) {
  const when = fmtWhen(run.finished_at);
  return (
    <p className="text-xs text-text-muted" data-testid="month-send-last-schedule">
      {run.state === 'cancelled'
        ? `最後の予約は取り消しました${when ? `（${when}）` : ''}。`
        : `最後の予約は取り下げました${when ? `（${when}）` : ''}。${run.error ?? ''}`}
    </p>
  );
}

function LastResult({
  run: latest,
  step,
  retryDisabled,
  onRetry,
}: {
  run: MonthSendRun;
  /** 2 の札の状態。週ごとの最新の結果 (送り直しのもとの 1 回も合わせる) を持つ。 */
  step: MonthSendStep | undefined;
  retryDisabled: boolean;
  onRetry: () => void;
}) {
  // 送り直しは失敗した週だけを送るので、ほかの週はもとの 1 回の結果で見る
  // (上の 2 の札の一言と同じ数にする)。
  const stepWeeks = step?.weeks ?? [];
  const merged = Boolean(latest.retry_of && step?.totals && stepWeeks.length > 0);
  const run: MonthSendRun =
    merged && step?.totals ? { ...latest, weeks: stepWeeks, totals: step.totals } : latest;
  const t = run.totals;
  const clean =
    run.state === 'completed' && t.failed === 0 && t.unknown === 0 && t.week_errors === 0;
  return (
    <details
      className="rounded-md border border-border-default px-3 py-2"
      open={!clean}
      data-testid="month-send-last"
    >
      <summary className="cursor-pointer text-sm text-text-secondary">
        最後にまとめて送った結果：{fmtWhen(run.finished_at) ?? '—'} に{END_TEXT[run.state] ?? ''}（
        {countsText(t)}
        {t.week_errors > 0 ? `・送れなかった週 ${t.week_errors}` : ''}）
      </summary>
      <div className="mt-2 space-y-3">
        {merged && (
          <p className="text-xs text-text-muted" data-testid="month-send-last-merged">
            送り直す前の結果も合わせて、週ごとに一番新しい結果を出しています。
          </p>
        )}
        {run.error && <p className="text-sm text-error">{run.error}</p>}
        <WeekTable run={run} />
        {(t.failed > 0 || t.unknown > 0) && <Failures run={run} />}
        {run.retry_weeks.length > 0 && (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              disabled={retryDisabled}
              onClick={onRetry}
              data-testid="month-send-retry"
            >
              ⇧ 失敗した週だけもう一度送る（{run.retry_weeks.length} 週）
            </Button>
            <span className="text-xs text-text-muted">
              カイポケを読み直してから、送れなかった予定だけを送ります。
            </span>
          </div>
        )}
      </div>
    </details>
  );
}
