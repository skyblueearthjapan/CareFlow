'use client';

/**
 * MonthPrepSection — 連携の画面の「月末の準備」(設計 renkei-page-redesign-design-2026-12-05.md §3-2)。
 *
 * 一番上で月を選び (来月〜いまの月＋3 か月)、手順の札を 1・2・3 と並べる。
 *   1 展開する          … ExpandMonthPanel (variant="step")
 *   2 月の予定を送る    … 段階 1 は週ごとの行 (WeeklyApplyControls)。段階 2 で「まとめて送る」に替わる
 *   3 この月の同期を始める … DailySyncMonthsCard (旗 kaipoke_daily_sync が ON の拠点があるときだけ)
 * 札の状態は「済み」「いま」「まだ」の 3 つ。2 は 1 が済むまで畳む (カイポケで先に展開したときは開ける)。
 * 動いている操作の進み具合と［止める］は、その操作の札の中に出す。
 */
import { useEffect, useState, type ReactNode } from 'react';
import { useSession } from 'next-auth/react';

import { usePublishScreenContext } from '@/components/agent/screenContext';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { isoWeekFromLocalDate } from '@/lib/format/isoWeek';
import { isAdminRole } from '@/lib/rbac';
import { useDailySyncOffices } from '@/lib/queries/dailySync';
import { useExpandStatus } from '@/lib/queries/integrations';
import type { LiveSnapshot } from '@/lib/schemas/integration';

import { DailySyncMonthsCard } from './DailySyncMonthsCard';
import { ExpandMonthPanel } from './ExpandMonthPanel';
import { expandableMonths, monthLabel } from './expandMonth';
import { RunningProgress, runningTarget } from './RunningProgress';
import { WeeklyApplyCalendar } from './WeeklyApplyCalendar';
import { WeeklyApplyControls } from './WeeklyApplyControls';
import { useWeeklyApply } from './useWeeklyApply';

export type StepState = 'done' | 'now' | 'todo';

const STATE_TEXT: Record<StepState, string> = { done: '済み', now: 'いま', todo: 'まだ' };

interface RunningProps {
  live: LiveSnapshot | undefined;
  stopPending: boolean;
  onStop: () => void;
}

export function MonthPrepSection({
  running,
  credentialsConfigured,
  live,
  stopPending,
  onStop,
}: { running: boolean; credentialsConfigured: boolean } & RunningProps) {
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const months = expandableMonths();
  const [month, setMonth] = useState<string>(months[0] as string);
  // 1 が「済み」でなくても、カイポケで先に展開したときに 2 を開ける (月を変えたら閉じ直す)。
  const [forceSend, setForceSend] = useState(false);
  useEffect(() => setForceSend(false), [month]);

  const expand = useExpandStatus(month);
  const expandRunning =
    expand.data?.jobStatus === 'running' || expand.data?.jobStatus === 'pending';
  const expandDone = Boolean(expand.data?.expanded) && !expandRunning;
  const dailySyncOn = useDailySyncOffices(isAdmin).length > 0;

  const target = runningTarget(live);
  const runningBlock = (t: typeof target) =>
    live && target === t ? (
      <RunningProgress live={live} stopPending={stopPending} onStop={onStop} />
    ) : null;

  const step1: StepState = expandDone ? 'done' : 'now';
  const step2: StepState = expandDone || forceSend ? 'now' : 'todo';
  const step3: StepState = expandDone ? 'now' : 'todo';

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
          onChange={(e) => setMonth(e.target.value)}
          className="h-9 rounded-md border border-border-default bg-bg-base px-2 text-sm font-medium"
        >
          {months.map((m) => (
            <option key={m} value={m}>
              {monthLabel(m)}
            </option>
          ))}
        </select>
      </div>
      <p className="text-xs text-text-muted">
        選べるのは来月から 3 か月先までです。いまの月と過ぎた月は、ここでは扱いません。
      </p>

      <StepCard
        id="prep-step-1"
        no={1}
        title="展開する"
        state={step1}
        note={
          expandDone ? (
            <>{monthLabel(month)}は展開しました。1 名だけもう一度展開するときは「困ったとき」へ。</>
          ) : (
            <>
              カイポケの週間パターンから、この月の予定をカイポケに作ります。元に戻せず、試しもできません。
            </>
          )
        }
      >
        {runningBlock('prep-expand')}
        <ExpandMonthPanel
          busy={running}
          credentialsConfigured={credentialsConfigured}
          month={month}
          variant="step"
        />
      </StepCard>

      <StepCard
        id="prep-step-2"
        no={2}
        title="月の予定を送る"
        state={step2}
        note={
          step2 === 'todo' ? (
            <span className="inline-flex flex-wrap items-center gap-2">
              1 が済むと押せます。
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 px-2 text-xs"
                onClick={() => setForceSend(true)}
              >
                カイポケで先に展開したときは、ここを開く
              </Button>
            </span>
          ) : (
            <>いまは週ごとに送ります。週を選び、カイポケを読んで確かめてから送ります。</>
          )
        }
      >
        {step2 !== 'todo' && (
          <>
            {runningBlock('prep-send')}
            <SendStep
              month={month}
              running={running}
              credentialsConfigured={credentialsConfigured}
            />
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
            <>
              2
              で送り終えてから押します。カイポケの予定を読んで、らく助の訪問と結ぶだけで、どちらの予定にも書きません。
            </>
          }
        >
          <DailySyncMonthsCard month={month} />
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
              <li>2 週ごとに、カイポケを読んで確かめてから［⇧ 送る］</li>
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
}: {
  month: string;
  running: boolean;
  credentialsConfigured: boolean;
}) {
  const weekly = useWeeklyApply({ busy: running, credentialsConfigured, targetMonth: month });
  // らく助エージェントへの画面の文脈 (送る向きと、選んでいる週)
  const ctxWeek = isoWeekFromLocalDate(weekly.weekStart);
  usePublishScreenContext({
    screen: 'integrations',
    direction: 'send',
    iso_year: ctxWeek.isoYear,
    iso_week: ctxWeek.isoWeek,
  });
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
        state === 'todo' ? 'bg-bg-muted/40' : 'bg-bg-base',
      ].join(' ')}
      data-testid={id}
      data-state={state}
    >
      <div className="mb-2 flex flex-wrap items-center gap-3">
        <span
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-sm font-bold ${badge}`}
          aria-hidden
        >
          {state === 'done' ? '✓' : no}
        </span>
        <h3
          className={`text-base font-bold ${state === 'todo' ? 'text-text-muted' : 'text-text-primary'}`}
        >
          {no} {title}
        </h3>
        <span className={`rounded px-2 py-0.5 text-xs font-medium ${badge}`}>
          {STATE_TEXT[state]}
        </span>
      </div>
      <p className="mb-3 text-sm text-text-secondary">{note}</p>
      <div className="space-y-3">{children}</div>
    </div>
  );
}
