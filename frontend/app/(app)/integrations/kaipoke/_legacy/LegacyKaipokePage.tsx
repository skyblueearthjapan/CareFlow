'use client';

/**
 * カイポケ連携の前の画面 (既定) — 12/5 より前 (f6d21277) の並びに戻したもの
 * (設計 docs/plans/renkei-old-screen-default-design-2026-12-07.md)。
 *
 * 並び：見出し (右上に［新しい画面を試す］と［設定］) → 接続設定の案内 → 月をまとめて送っている 1 行
 * → 操作コンソール (左にようす・右に操作・下に大きな表) → 直近の結果の札 (終わると自動で出る)
 * → ジョブ履歴 → 音声記録の利用状況。
 * 送る仕組みは新しい画面と同じ (今の API・今の部品)。言葉は今の言葉で、並びだけ前に戻す (PO 12/7 Q3)。
 * 新しい機能で出すのは「月をまとめて送っています／今夜 22 時に送ります」の 1 行だけ (Q5)。
 */
import { useEffect, useRef } from 'react';
import Link from 'next/link';
import { useSession } from 'next-auth/react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { RakusukeTitle } from '@/components/brand/Rakusuke';
import {
  blockedValue,
  KaipokeBlockedProvider,
  KaipokeHoldNote,
  KaipokeHumanCheckNotice,
} from '@/components/integrations/KaipokeHumanCheck';
import { VoiceUsageCard } from '@/components/records/VoiceUsageCard';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useScrollToHash } from '@/lib/hooks/useScrollToHash';
import { useKaipokeCredentials, useKaipokeLive, useStopJob } from '@/lib/queries/integrations';
import { type MonthSendRun, useMonthSend, useStopMonthSend } from '@/lib/queries/monthSend';

import { EmergencyStopButton } from '../_components/EmergencyStopButton';
import { expandableMonths } from '../_components/expandMonth';
import { IntegrationSettingsMenu } from '../_components/IntegrationSettingsMenu';
import { countsText, nightWhen, shortMonth } from '../_components/MonthSendPanel';
import { JobResultCard } from './JobResultCard';
import { KaipokeConsole } from './KaipokeConsole';
import { LegacyJobsList } from './LegacyJobsList';

export function LegacyKaipokePage({
  onUseNew,
  onPeekNew,
}: {
  /** ［新しい画面を試す］：新しい画面に切り替えて覚える。 */
  onUseNew: () => void;
  /** 「新しい画面で見る」：覚えさせず、その回だけ新しい画面にする。 */
  onPeekNew: () => void;
}) {
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';
  const qc = useQueryClient();

  const liveQuery = useKaipokeLive();
  const live = liveQuery.data;
  const stop = useStopJob();
  const credQuery = useKaipokeCredentials();
  // 読込中 (data 未着) は true 扱いにして「まだです」の案内のちらつきを防ぐ。
  const credentialsConfigured = credQuery.data ? credQuery.data.configured : true;

  // 月をまとめて送る 1 回 (月を問わず、いま動いている・予約中の 1 回を BE が返す)。
  const monthSendActive = useMonthSend(expandableMonths()[0] as string).data?.active ?? null;
  const monthSendRun =
    monthSendActive?.state === 'running' || monthSendActive?.state === 'scheduled'
      ? monthSendActive
      : null;
  const stopMonthSend = useStopMonthSend();

  const running = Boolean(live?.running);
  // 月をまとめて送っている間は、週の送信などの書く操作を待たせる (backend も 409 で断る)。
  const busy = running || monthSendActive?.state === 'running';
  const blocked = live?.humanCheck?.blocked === true;
  const reachable = live?.reachable ?? true;
  const latestJob = live?.latestJob ?? null;
  const finishedJob =
    latestJob && !running && ['completed', 'failed', 'cancelled'].includes(latestJob.status)
      ? latestJob
      : null;

  // 動いていた操作が終わったら、ジョブ履歴を読み直す。
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
    }
    wasRunning.current = running;
  }, [running, qc]);

  // 帯の「保存した CSV を読み込む」(#trouble-csv) から来たとき、その場所へ移る。
  useScrollToHash(isAdmin);

  if (!isAdmin) {
    return (
      <section className="space-y-6">
        <Header />
        <Alert>
          <AlertTitle>管理者だけが使えます</AlertTitle>
          <AlertDescription>カイポケ連携の操作は、管理者だけが使えます。</AlertDescription>
        </Alert>
      </section>
    );
  }

  // 接続設定はダイアログの中に隠したため、まだのときはページ側で気づけるようにする。
  const credentialsMissing = credQuery.isSuccess && !credentialsConfigured;

  return (
    <KaipokeBlockedProvider value={blockedValue(live?.humanCheck)}>
      <section className="space-y-6" data-testid="kaipoke-legacy">
        <div className="flex items-start justify-between gap-4">
          <Header />
          <div className="flex shrink-0 items-center gap-2">
            <Button variant="outline" size="sm" onClick={onUseNew} data-testid="kaipoke-view-new">
              新しい画面を試す
            </Button>
            <IntegrationSettingsMenu needsAttention={credentialsMissing} />
          </div>
        </div>

        {!blocked && <KaipokeHoldNote hold={live?.sessionHold} />}

        {credentialsMissing && (
          <Alert variant="warning">
            <AlertTitle>接続設定がまだです</AlertTitle>
            <AlertDescription>
              右上の［設定］→［接続設定］から、カイポケのログイン情報を登録してください。
            </AlertDescription>
          </Alert>
        )}

        <KaipokeHumanCheckNotice
          blocked={blocked}
          since={live?.humanCheck?.since}
          lost={live?.humanCheck?.lost}
          assist={live?.humanAssist}
          csvHref="#trouble-csv"
        />

        {monthSendRun && (
          <MonthSendLine
            run={monthSendRun}
            stopPending={stopMonthSend.isPending}
            onGoTo={() => {
              // 新しい画面の「月末の準備」の 2 へ、送っている月を選んだ形で開く
              // (?month= と #印は新しい画面が開いてから読む)。
              const url = new URL(window.location.href);
              url.searchParams.set('view', 'new');
              url.searchParams.set('month', monthSendRun.month);
              url.hash = 'prep-step-2';
              window.history.replaceState(
                window.history.state,
                '',
                url.pathname + url.search + url.hash,
              );
              onPeekNew();
            }}
            onStop={() =>
              stopMonthSend.mutate(monthSendRun.id, {
                onError: (e) => toast.error(apiErrorMessage(e, '止められませんでした')),
              })
            }
          />
        )}

        <KaipokeConsole
          live={live}
          liveLoading={liveQuery.isLoading}
          running={running}
          busy={busy}
          reachable={reachable}
          latestJob={latestJob}
          credentialsConfigured={credentialsConfigured}
          stopPending={stop.isPending}
          onStop={() => {
            if (latestJob) stop.mutate(latestJob.id);
          }}
        />

        {/* 直近の結果 (終わったとき) */}
        {finishedJob && <JobResultCard job={finishedJob} />}

        <LegacyJobsList />

        <VoiceUsageCard />

        <p className="text-xs text-text-muted">
          地図の控え（住所の位置）は{' '}
          <Link className="text-brand-primary hover:underline" href="/integrations">
            連携ユーティリティ
          </Link>{' '}
          から。
        </p>
      </section>
    </KaipokeBlockedProvider>
  );
}

/**
 * 月をまとめて送っている・今夜送る予約が入っている間の 1 行 (設計 §4)。
 * 送っている間は、この画面の［この週を送る］や月の実績の送信が断られるので、その理由をここで伝える。
 * 送っている間は［止める］(確かめてから止める)。予約中は［予約を取り消す］(月末の準備の 2 と同じ言葉)。
 */
function MonthSendLine({
  run,
  stopPending,
  onGoTo,
  onStop,
}: {
  run: MonthSendRun;
  stopPending: boolean;
  onGoTo: () => void;
  onStop: () => void;
}) {
  const label = shortMonth(run.month);
  return (
    <div
      className="flex flex-wrap items-center gap-3 rounded-md border border-brand-primary/40 bg-brand-primary/5 px-4 py-2 text-sm"
      data-testid="legacy-month-send-line"
      role="status"
    >
      {run.state === 'running' && (
        <span
          className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-brand-primary"
          aria-hidden
        />
      )}
      <span className="text-text-primary">
        {run.stop_requested ? (
          <>{label}の予定をまとめて送るのを止めています。</>
        ) : run.state === 'running' ? (
          <>
            いま{label}の予定をまとめて送っています
            <span className="tnum">（{countsText(run.totals)}）</span>
            。終わるまで、週の送信などの書く操作は待ってください。
          </>
        ) : (
          <>
            {nightWhen(run.scheduled_at)}に{label}
            の予定をまとめて送ります。送っている間は、週の送信などの書く操作は待ってください。
          </>
        )}
      </span>
      <span className="ml-auto flex items-center gap-3">
        <button
          type="button"
          className="text-sm font-medium text-brand-primary underline underline-offset-2"
          onClick={onGoTo}
        >
          新しい画面で見る
        </button>
        {!run.stop_requested &&
          (run.state === 'scheduled' ? (
            <Button variant="outline" size="sm" disabled={stopPending} onClick={onStop}>
              予約を取り消す
            </Button>
          ) : (
            <EmergencyStopButton pending={stopPending} onConfirm={onStop} />
          ))}
      </span>
    </div>
  );
}

function Header() {
  return (
    <header>
      <RakusukeTitle
        pose="idea"
        title="カイポケ連携"
        subtitle="らく助の週の予定をカイポケへ送り、カイポケの予定をらく助へ取り込みます。"
      />
    </header>
  );
}
