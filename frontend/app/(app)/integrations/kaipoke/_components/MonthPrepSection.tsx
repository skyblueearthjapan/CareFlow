'use client';

/**
 * MonthPrepSection — 連携の画面の「月末の準備」(設計 renkei-page-redesign-design-2026-12-05.md §3-2)。
 *
 * 一番上で月を選び、手順の札を 1・2・3 と並べる。月はページが持つ (上の 1 行の札の決め方と合わせるため)。
 *   1 展開する          … ExpandMonthPanel (variant="step")。来月〜いまの月＋3 か月だけ
 *   2 月の予定を送る    … ［N月の予定をまとめて送る］(MonthSendPanel・段階 2)。週ごとの行
 *                          (WeeklyApplyControls) は［週ごとに送る（詳しく）］の中に残す
 *   3 この月の同期を始める … DailySyncMonthsCard (旗 kaipoke_daily_sync が ON の拠点があるときだけ)
 * 月の欄ではいまの月も選べる (PO 12/5)。いまの月は 2 で送るだけで、1 は「対象外」にする
 * (月をまたぐ週のいまの月の分や、いまの月の週をここから送れるように)。
 *
 * 札の状態は、分かることだけを出す：
 *   - 1：展開の記録が済んでいれば「済み」
 *   - 2：その月の最後のまとめて送るが、失敗・結果不明なしで終わり、その後に予定を変えていなければ「済み」
 *        (BE の step)。それ以外は最後に送った日時を出す。1 が済むまで畳む (カイポケで先に展開したときは開ける)
 *   - 3：この月の同期を始めていれば「済み」。1 が済むまでは中身 (ボタン) を出さない
 * 動いている操作の進み具合と［止める］は、その操作の札の中に出す。
 */
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useSession } from 'next-auth/react';

import { Card } from '@/components/ui/card';
import { fmtWhen } from '@/lib/format/when';
import { isAdminRole } from '@/lib/rbac';
import { useDailySyncMonths, useDailySyncOffices } from '@/lib/queries/dailySync';
import { useExpandStatus } from '@/lib/queries/integrations';
import { isMonthSendActive, useMonthSend } from '@/lib/queries/monthSend';
import type { LiveSnapshot } from '@/lib/schemas/integration';

import { DailySyncMonthsCard } from './DailySyncMonthsCard';
import { ExpandMonthPanel } from './ExpandMonthPanel';
import {
  excludedCount,
  excludedText,
  MonthSendPanel,
  nightWhen,
  sendLeftovers,
  shortMonth,
} from './MonthSendPanel';
import { currentMonth, monthLabel, prepMonths } from './expandMonth';
import { RunningProgress, runningTarget } from './RunningProgress';
import { WeeklyApplyCalendar } from './WeeklyApplyCalendar';
import { WeeklyApplyControls } from './WeeklyApplyControls';
import { useWeeklyApply } from './useWeeklyApply';

export type StepState = 'done' | 'now' | 'todo' | 'skip';

const STATE_TEXT: Record<StepState, string> = {
  done: '済み',
  now: 'いまここ',
  todo: 'まだ',
  skip: '対象外',
};

interface RunningProps {
  live: LiveSnapshot | undefined;
  stopPending: boolean;
  onStop: () => void;
}

export function MonthPrepSection({
  month,
  onMonthChange,
  onSendOpenChange,
  onSendWeekChange,
  running,
  credentialsConfigured,
  live,
  stopPending,
  onStop,
}: {
  /** 選んでいる月 ("YYYY-MM")。 */
  month: string;
  onMonthChange: (month: string) => void;
  /** 2 の札が開いているか (上の 1 行の［そこへ行く］の行き先を決めるため)。 */
  onSendOpenChange?: (open: boolean) => void;
  /** 2 の札で選んでいる週の月曜 (らく助エージェントへの画面の文脈)。閉じているときは null。 */
  onSendWeekChange?: (weekStart: Date | null) => void;
  running: boolean;
  credentialsConfigured: boolean;
} & RunningProps) {
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const months = prepMonths();
  const isCurrent = month === currentMonth();
  // 1 が「済み」でなくても、カイポケで先に展開したときに 2 を開ける (月を変えたら閉じ直す)。
  const [forceSend, setForceSend] = useState(false);
  useEffect(() => setForceSend(false), [month]);

  const expand = useExpandStatus(isCurrent ? null : month);
  const expandRunning =
    expand.data?.jobStatus === 'running' || expand.data?.jobStatus === 'pending';
  const expandDone = Boolean(expand.data?.expanded) && !expandRunning;
  const offices = useDailySyncOffices(isAdmin);
  const dailySyncOn = offices.length > 0;
  const syncOffice = offices[0] ?? null;
  const syncMonths = useDailySyncMonths(dailySyncOn ? (syncOffice?.id ?? null) : null);
  const syncStarted = Boolean(syncMonths.data?.months.find((x) => x.month === month)?.started);

  const monthSend = useMonthSend(month).data;
  const sendStep = monthSend?.step;
  const ownSendActive = isMonthSendActive(monthSend?.active) && monthSend?.active?.month === month;
  const monthSendActive = isMonthSendActive(monthSend?.active);
  const sendActive = monthSendActive ? (monthSend?.active ?? null) : null;
  // 週ごとの送信を止めるのは、まとめて送っている間だけ (予約だけなら BE も止めない)。
  const sendRunning = sendActive?.state === 'running';
  const sendExcluded = excludedCount(sendStep?.excluded);
  // 「その後に変えた」は下の一言で言うので、かっこの中には入れない。
  const sendRest = sendStep ? sendLeftovers({ ...sendStep, changed_after: false }) : [];

  const step1: StepState = isCurrent ? 'skip' : expandDone ? 'done' : 'now';
  const sendOpen =
    isCurrent || expandDone || forceSend || ownSendActive || Boolean(sendStep?.last_sent_at);
  const step2: StepState = sendStep?.state === 'done' ? 'done' : sendOpen ? 'now' : 'todo';
  const lastSent = fmtWhen(sendStep?.last_sent_at);
  const step3: StepState = syncStarted ? 'done' : sendOpen ? 'now' : 'todo';

  useEffect(() => {
    onSendOpenChange?.(sendOpen);
  }, [sendOpen, onSendOpenChange]);
  // 2 の札で選んでいる週 (進み具合をこの札に出すかを決める)。
  const [sendWeek, setSendWeek] = useState<Date | null>(null);
  const onWeekChange = useCallback(
    (weekStart: Date | null) => {
      setSendWeek(weekStart);
      onSendWeekChange?.(weekStart);
    },
    [onSendWeekChange],
  );
  useEffect(() => {
    if (!sendOpen) onWeekChange(null);
  }, [sendOpen, onWeekChange]);

  const target = runningTarget(live, {
    prepMonth: month,
    prepSendOpen: sendOpen,
    prepSendWeek: sendWeek,
  });
  const runningBlock = (t: typeof target) =>
    live && target === t ? (
      <RunningProgress live={live} stopPending={stopPending} onStop={onStop} />
    ) : null;

  return (
    <Card className="space-y-4 p-5" id="month-prep" data-testid="month-prep">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="font-serif text-lg font-bold text-text-primary">月末の準備</h2>
        <span className="text-sm text-text-muted">
          次の月の予定をカイポケに用意します（月に 1 回）
        </span>
        <label htmlFor="prep-month" className="ml-auto text-sm font-medium text-text-primary">
          月
        </label>
        <select
          id="prep-month"
          value={month}
          onChange={(e) => onMonthChange(e.target.value)}
          className="h-9 rounded-md border border-border-default bg-bg-base px-2 text-sm font-medium"
        >
          {months.map((m, i) => (
            <option key={m} value={m}>
              {i === 0 ? `${monthLabel(m)}（いまの月・送るだけ）` : monthLabel(m)}
            </option>
          ))}
        </select>
      </div>
      <p className="text-xs text-text-muted">
        展開できるのは来月から 3 か月先までです。いまの月は、2 で送るときだけ選びます。
      </p>

      <StepCard
        id="prep-step-1"
        no={1}
        title="展開する"
        state={step1}
        note={
          isCurrent ? (
            <>いまの月は、ここでは展開しません。展開は来月から 3 か月先までの月で行います。</>
          ) : expandDone ? (
            <>{monthLabel(month)}は展開しました。1 名だけもう一度展開するときは「困ったとき」へ。</>
          ) : (
            <>
              カイポケの週間パターンから、この月の予定をカイポケに作ります。元に戻せず、試しもできません。
            </>
          )
        }
      >
        {!isCurrent && (
          <>
            {runningBlock('prep-expand')}
            <ExpandMonthPanel
              busy={running}
              credentialsConfigured={credentialsConfigured}
              month={month}
              variant="step"
            />
          </>
        )}
      </StepCard>

      <StepCard
        id="prep-step-2"
        no={2}
        title="月の予定を送る"
        state={step2}
        note={
          step2 === 'done' ? (
            <>
              {lastSent} に{monthLabel(month)}
              の予定をまとめて送りました。その後に変えた予定はありません。
              {sendExcluded > 0 && sendStep
                ? `送らなかった予定があります（${excludedText(sendStep.excluded)}）。`
                : ''}
            </>
          ) : step2 === 'todo' ? (
            <span className="inline-flex flex-wrap items-center gap-2">
              1 が済むと開きます。
              <button
                type="button"
                className="text-xs text-text-secondary underline underline-offset-2 hover:text-text-primary"
                onClick={() => setForceSend(true)}
              >
                カイポケで先に展開したときは、ここを開く
              </button>
            </span>
          ) : ownSendActive && sendActive?.state === 'running' ? (
            <>いま{monthLabel(month)}の予定をまとめて送っています。</>
          ) : ownSendActive && sendActive?.state === 'scheduled' ? (
            <>
              {nightWhen(sendActive.scheduled_at)}に{monthLabel(month)}
              の予定をまとめて送る予約が入っています。
            </>
          ) : lastSent && sendStep ? (
            <>
              最後にまとめて送ったのは {lastSent} です
              {sendRest.length > 0 ? `（${sendRest.join('・')}）` : ''}。
              {sendStep.changed_after
                ? 'その後に変えた予定があるので、もう一度送ってください。'
                : '下の結果を見てください。'}
            </>
          ) : isCurrent ? (
            <>
              いまの月の明日からの予定を送ります。今日と過ぎた日は送れないので、カイポケで手で合わせてください。
            </>
          ) : (
            <>月の予定をまとめて送ります。送る直前に、週ごとにカイポケを読み直して比べます。</>
          )
        }
      >
        {sendOpen && (
          <>
            <MonthSendPanel
              month={month}
              busy={running}
              credentialsConfigured={credentialsConfigured}
            />
            <details
              className="rounded-md border border-border-default px-3 py-2"
              data-testid="prep-send-weekly"
            >
              <summary className="cursor-pointer text-sm text-text-secondary">
                週ごとに送る（詳しく）
              </summary>
              <div className="mt-3 space-y-3">
                <p className="text-xs text-text-muted">
                  1
                  週ずつ、カイポケを読んで確かめてから送ります。結果の分からない予定をカイポケで確かめた後などに使います。
                </p>
                {sendActive && sendRunning && (
                  <p
                    className="rounded-md bg-bg-muted px-3 py-2 text-xs text-text-secondary"
                    data-testid="prep-send-weekly-blocked"
                  >
                    いま{shortMonth(sendActive.month)}
                    の予定をまとめて送っているため、週ごとには送れません。終わるか、［止める］を押すと送れます。
                  </p>
                )}
                {sendActive && sendActive.state === 'scheduled' && (
                  <p
                    className="rounded-md bg-bg-muted px-3 py-2 text-xs text-text-secondary"
                    data-testid="prep-send-weekly-scheduled"
                  >
                    {nightWhen(sendActive.scheduled_at)}に{shortMonth(sendActive.month)}
                    の予定をまとめて送る予約が入っています。週ごとにも送れます。予約の時刻には、週ごとにカイポケを読み直して、まだ送っていない予定だけを送ります。
                  </p>
                )}
                {!sendRunning && runningBlock('prep-send')}
                <SendStep
                  month={month}
                  running={running || sendRunning}
                  credentialsConfigured={credentialsConfigured}
                  onWeekChange={onWeekChange}
                />
              </div>
            </details>
          </>
        )}
      </StepCard>

      {dailySyncOn && (
        <StepCard
          id="prep-step-3"
          no={3}
          title="この月の同期を始める"
          state={step3}
          note={
            step3 === 'done' ? (
              <>
                {monthLabel(month)}の同期は始めています
                {offices.length > 1 && syncOffice ? `（${syncOffice.name}）` : ''}。
              </>
            ) : step3 === 'todo' ? (
              <>1 の展開が済むと押せます。</>
            ) : (
              <>
                2
                で送り終えてから押します。カイポケの予定を読んで、らく助の訪問と結ぶだけで、どちらの予定にも書きません。
              </>
            )
          }
        >
          {step3 !== 'todo' && <DailySyncMonthsCard month={month} />}
        </StepCard>
      )}
      <details
        className="rounded-md border border-border-default px-3 py-2"
        data-testid="prep-checklist"
      >
        <summary className="cursor-pointer text-sm font-medium text-text-secondary">
          事務の方の手順を見る
        </summary>
        <div className="mt-2 grid gap-4 text-sm text-text-primary md:grid-cols-3">
          <div>
            <p className="font-bold">月末（次の月の準備・月に 1 回）</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              <li>らく助で次の月の予定を作り終える（スケジュールの画面）</li>
              <li>上で月を選び、1［この月を展開する］（15〜20 分・ほかの操作は待つ）</li>
              <li>2［N月の予定をまとめて送る］（夜なら［今夜 22 時に送る］）</li>
              <li>
                月をまたぐ週のいまの月の分や、いまの月の週を送るときは、月の欄でいまの月を選んで 2
                で送る
              </li>
              <li>3［この月の同期を始める］（今日の同期を使う拠点だけ）</li>
            </ul>
          </div>
          <div>
            <p className="font-bold">毎日（朝 9〜12 時）</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              <li>スケジュールの帯で［⇩ カイポケから取り込む］</li>
              <li>
                らく助で変えた予定は［⇧ カイポケへ送る］（今日と過去の日は、カイポケで手で合わせる）
              </li>
              <li>
                記録の画面の「実績を送る」で［⇧ 実績をカイポケへ送る］（今日の同期を使う拠点だけ）
              </li>
            </ul>
          </div>
          <div>
            <p className="font-bold">月の締め（月のはじめに前の月）</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              <li>
                この画面の「月の締め：実績を合わせる」で、読む → 試しに流す → ［⇧ 送る］（夜なら今夜
                22 時）
              </li>
              <li>休み・勤務表で［カイポケと比べる］→［この月を確定］</li>
              <li>気になるときは「困ったとき」→「予定と実績を見比べる」</li>
            </ul>
          </div>
        </div>
      </details>
    </Card>
  );
}

function SendStep({
  month,
  running,
  credentialsConfigured,
  onWeekChange,
}: {
  month: string;
  running: boolean;
  credentialsConfigured: boolean;
  onWeekChange?: (weekStart: Date | null) => void;
}) {
  const weekly = useWeeklyApply({ busy: running, credentialsConfigured, targetMonth: month });
  // らく助エージェントへの画面の文脈 (選んでいる週) はページがまとめて出す。
  const weekKey = weekly.weekStart.getTime();
  useEffect(() => {
    onWeekChange?.(new Date(weekKey));
  }, [weekKey, onWeekChange]);
  return (
    <div className="space-y-3">
      <WeeklyApplyControls vm={weekly} />
      <details className="rounded-md border border-border-default px-3 py-2">
        <summary className="cursor-pointer text-sm text-text-secondary">
          この週の予定（コース別）を見る
        </summary>
        <div className="mt-3 min-h-[200px]">
          <WeeklyApplyCalendar vm={weekly} />
        </div>
      </details>
    </div>
  );
}

function StepCard({
  id,
  no,
  title,
  state,
  note,
  children,
}: {
  id: string;
  no: number;
  title: string;
  state: StepState;
  note: ReactNode;
  children: ReactNode;
}) {
  const muted = state === 'todo' || state === 'skip';
  const badge =
    state === 'done'
      ? 'bg-success-bg text-success'
      : state === 'now'
        ? 'bg-brand-primary text-white'
        : 'bg-bg-muted text-text-muted';
  return (
    <div
      id={id}
      className={[
        'scroll-mt-4 rounded-lg border p-4',
        state === 'now' ? 'border-brand-primary/50' : 'border-border-default',
        muted ? 'bg-bg-muted/40' : 'bg-bg-base',
      ].join(' ')}
      data-testid={id}
      data-state={state}
    >
      <div className="mb-2 flex flex-wrap items-center gap-3">
        {/* 番号は丸の中だけに出す (見出しには付けない・見本どおり)。読み上げには番号を残す。 */}
        <span
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-sm font-bold ${badge}`}
          aria-hidden
        >
          {state === 'done' ? '✓' : no}
        </span>
        <h3 className={`text-base font-bold ${muted ? 'text-text-muted' : 'text-text-primary'}`}>
          <span className="sr-only">{no} </span>
          {title}
        </h3>
        <span className={`rounded px-2 py-0.5 text-xs font-medium ${badge}`}>
          {STATE_TEXT[state]}
        </span>
      </div>
      <p className="mb-3 text-sm text-text-secondary">{note}</p>
      {children && <div className="space-y-3">{children}</div>}
    </div>
  );
}
