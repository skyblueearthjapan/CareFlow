'use client';

/**
 * KaipokeConsole — 前の画面 (_legacy) の操作コンソール。並びは 12/5 より前 (f6d21277) のまま
 * (renkei-old-screen-default-design-2026-12-07 §3-1)。
 *
 * 上段: 左=ようす (ライブモニターの場所の一言・進み具合・止める・稼働状況と直近の記録)、
 *       右=操作 (① 月の展開・週の送信・予定と実績の見比べ・取り込み・この時点に戻す)。
 * 下段: 全幅の大きな表。タブで「送る（この週の予定）」「取り込みプレビュー」を切り替える。
 *
 * 中の操作の部品は今のもの (useWeeklyApply・useInbound・ExpandMonthPanel など) を差し込むので、
 * 今の守り (月ごとの送信・再展開の確かめ・結果不明の扱い) がそのまま効く。
 * ライブモニター (ロボットの画面の映像) と実行ログは戻さない (§3-4)。
 */
import { useEffect, useRef, useState } from 'react';

import { usePublishScreenContext } from '@/components/agent/screenContext';
import { PlanActualReportButton } from '@/components/integrations/PlanActualReportButton';
import { PlanActualReportCard } from '@/components/integrations/PlanActualReportCard';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { isoWeekFromLocalDate } from '@/lib/format/isoWeek';
import { isPlanActualJob, isReportableJob, jobMonth, recordOpLabel } from '@/lib/kaipokeOps';
import { useKaipokeJobs } from '@/lib/queries/integrations';
import type { KaipokeJob, LiveSnapshot } from '@/lib/schemas/integration';

import { STATUS_TEXT } from '../../_components/KaipokeJobsList';
import { EmergencyStopButton } from '../_components/EmergencyStopButton';
import { ExpandMonthPanel } from '../_components/ExpandMonthPanel';
import { InboundCalendar } from '../_components/InboundCalendar';
import { InboundControls, InboundSnapshotList } from '../_components/InboundControls';
import { runningText } from '../_components/RunningProgress';
import { WeeklyApplyCalendar } from '../_components/WeeklyApplyCalendar';
import { WeeklyApplyControls } from '../_components/WeeklyApplyControls';
import { fmtWeekLabel, useInbound } from '../_components/useInbound';
import { useWeeklyApply } from '../_components/useWeeklyApply';
import { JobProgressCard } from './JobProgressCard';
import { LiveStatusDot } from './LiveStatusDot';

function jobTimeLabel(job: KaipokeJob): string {
  const d = new Date(job.completed_at ?? job.created_at);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

const JOB_STATUS_CLS: Record<string, string> = {
  completed: 'text-success',
  failed: 'text-error font-bold',
  running: 'text-info',
  pending: 'text-text-muted',
  cancelled: 'text-text-muted',
};

interface Props {
  live: LiveSnapshot | undefined;
  liveLoading?: boolean;
  /** カイポケの操作が動いている (live.running)。 */
  running: boolean;
  /** 書く操作を待たせるか (動いている・月をまとめて送っている)。 */
  busy: boolean;
  reachable: boolean;
  latestJob: NonNullable<LiveSnapshot['latestJob']> | null;
  credentialsConfigured: boolean;
  stopPending: boolean;
  onStop: () => void;
}

export function KaipokeConsole({
  live,
  liveLoading = false,
  running,
  busy,
  reachable,
  latestJob,
  credentialsConfigured,
  stopPending,
  onStop,
}: Props) {
  // targetMonth を渡さないので、前と同じく［翌週］が出て、どの週も選べる (月をまたぐ週は月ごとのボタン)。
  const weekly = useWeeklyApply({ busy, credentialsConfigured });
  const inbound = useInbound({ busy, credentialsConfigured });
  // 稼働状況の札の「直近の記録」(最新 5 件)。
  const recentJobs = useKaipokeJobs({ limit: 5 }).data?.items ?? [];

  const [tab, setTab] = useState<'send' | 'inbound'>('send');
  // らく助エージェントへの画面の文脈 (向きと、そのタブで選んでいる週)。
  const ctxWeek = isoWeekFromLocalDate(tab === 'send' ? weekly.weekStart : inbound.weekStart);
  usePublishScreenContext({
    screen: 'integrations',
    direction: tab === 'send' ? 'send' : 'receive',
    iso_year: ctxWeek.isoYear,
    iso_week: ctxWeek.isoWeek,
  });

  // 取り込みで「カイポケを読んで確かめる」が済んで sheetId が入ったら「取り込みプレビュー」タブへ移る。
  // 新しい sheetId に変わったときだけ切り替え、人が手で戻したタブはそのままにする。
  const prevInboundSheet = useRef<string | null>(null);
  useEffect(() => {
    if (inbound.sheetId && prevInboundSheet.current !== inbound.sheetId) {
      setTab('inbound');
    }
    prevInboundSheet.current = inbound.sheetId;
  }, [inbound.sheetId]);

  const statusTone = !reachable ? 'error' : running ? 'running' : 'idle';
  const statusLabel = !reachable ? '届きません' : running ? '動いています' : '待っています';

  return (
    <div className="space-y-6">
      {/* ── 上段: 左=ようす / 右=操作 ── */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1.05fr_1fr]">
        {/* 左カラム。稼働状況の札を flex-1 にして、右カラムと下辺をそろえる。 */}
        <div className="flex min-w-0 flex-col gap-4">
          {/* ライブモニターの場所 (映像は出さない・§3-4) */}
          <Card className="p-4" data-testid="live-monitor-note">
            <p className="text-sm text-text-secondary">
              いまはカイポケへの送信の多くが、ブラウザを使わない直接の送信です。そのため、ロボットの画面の映像は出していません。動いている間の進み具合は、この欄に出ます。
            </p>
          </Card>

          {running && live && <JobProgressCard live={live} />}

          {running && latestJob && (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border-warning bg-warning-bg px-4 py-3">
              <p className="text-sm text-warning-strong">
                {runningText(live)}。必要なときは［止める］で止められます。
              </p>
              <EmergencyStopButton pending={stopPending} onConfirm={onStop} />
            </div>
          )}

          <Card className="flex-1 p-5">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="font-serif text-lg font-bold text-text-primary">稼働状況</h2>
              <LiveStatusDot tone={statusTone} label={statusLabel} />
            </div>
            {liveLoading ? (
              <Skeleton className="h-20 w-full" />
            ) : !reachable ? (
              <Alert variant="destructive" data-testid="kaipoke-unreachable">
                <AlertTitle>カイポケとつなぐ仕組みに届きません</AlertTitle>
                <AlertDescription>
                  少し待ってから、もう一度ページを開いてください。何度開いても続くときは、カイポケとつなぐ仕組みが止まっています。らく助の保守の担当へ、この画面が出ていることを伝えてください。
                </AlertDescription>
              </Alert>
            ) : (
              <>
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
                  <dt className="text-text-secondary">いまの状態</dt>
                  <dd className="text-text-primary">
                    {running ? runningText(live) : '待っています'}
                  </dd>
                  <dt className="text-text-secondary">直近の操作</dt>
                  <dd className="text-text-primary">
                    {latestJob
                      ? `${recordOpLabel(latestJob)}（${STATUS_TEXT[latestJob.status] ?? '分かりません'}）`
                      : 'なし'}
                  </dd>
                </dl>
                {recentJobs.length > 0 && (
                  <div
                    className="mt-4 border-t border-border-default pt-3"
                    data-testid="recent-jobs-list"
                  >
                    <p className="mb-2 text-xs font-medium text-text-secondary">直近の記録</p>
                    <ul className="space-y-1.5">
                      {recentJobs.map((job) => {
                        // 予定と実績の見比べは月ごとの専用の A4 (jobs/{id}/report ではない)。
                        const planActualMonth =
                          isPlanActualJob(job) && job.status === 'completed' ? jobMonth(job) : null;
                        return (
                          <li
                            key={job.id}
                            className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs"
                          >
                            <span className="tnum shrink-0 text-text-muted">
                              {jobTimeLabel(job)}
                            </span>
                            <span className="min-w-0 flex-1 truncate text-text-primary">
                              {recordOpLabel(job)}
                            </span>
                            <span className={JOB_STATUS_CLS[job.status] ?? 'text-text-muted'}>
                              {STATUS_TEXT[job.status] ?? '分かりません'}
                            </span>
                            {isReportableJob(job) && (
                              <SyncReportButton
                                jobId={job.id}
                                className="h-6 shrink-0 px-2 text-[11px]"
                              />
                            )}
                            {planActualMonth && (
                              <PlanActualReportButton
                                month={planActualMonth}
                                className="h-6 shrink-0 px-2 text-[11px]"
                              />
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}
              </>
            )}
          </Card>
        </div>

        {/* 右カラム: 送る操作・見比べ・取り込みの操作。最後の札を flex-1 で下まで伸ばす。 */}
        <div className="flex min-w-0 flex-col gap-4">
          <Card className="space-y-4 p-5" data-testid="legacy-weekly-apply">
            <h2 className="font-serif text-lg font-bold text-text-primary">
              週の予定をカイポケへ送る
            </h2>
            <div className="space-y-2 rounded-md border border-border-default p-3">
              <h3 className="text-sm font-bold text-text-primary">① 月の展開（月を選ぶ）</h3>
              <ExpandMonthPanel
                busy={busy}
                credentialsConfigured={credentialsConfigured}
                variant="legacy"
              />
            </div>
            <WeeklyApplyControls vm={weekly} />
          </Card>

          <Card className="p-5">
            <PlanActualReportCard credentialsConfigured={credentialsConfigured} />
          </Card>

          <Card className="flex-1 space-y-4 p-5" data-testid="legacy-inbound">
            <InboundControls vm={inbound} typeCount={false} />
            <div className="space-y-2 border-t border-border-default pt-3">
              <h3 className="text-sm font-bold text-text-primary">この時点に戻す</h3>
              <p className="text-xs text-text-muted">
                週は上の取り込みで選んだ週です（{fmtWeekLabel(inbound.weekStart)}）。
              </p>
              <InboundSnapshotList vm={inbound} />
            </div>
          </Card>
        </div>
      </div>

      {/* ── 下段: 全幅の大きな表 (タブで切り替える) ── */}
      <Card className="p-5">
        <Tabs value={tab} onValueChange={(v) => setTab(v as 'send' | 'inbound')}>
          <TabsList>
            <TabsTrigger value="send" data-testid="kaipoke-tab-send">
              送る（この週の予定）
            </TabsTrigger>
            <TabsTrigger value="inbound" data-testid="kaipoke-tab-inbound">
              取り込みプレビュー
            </TabsTrigger>
          </TabsList>
          <TabsContent value="send" className="mt-4 min-h-[460px]">
            <WeeklyApplyCalendar vm={weekly} />
          </TabsContent>
          <TabsContent value="inbound" className="mt-4 min-h-[460px]">
            <InboundCalendar vm={inbound} />
          </TabsContent>
        </Tabs>
      </Card>
    </div>
  );
}
