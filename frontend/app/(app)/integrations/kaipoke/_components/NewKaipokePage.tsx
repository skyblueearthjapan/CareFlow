'use client';

/**
 * カイポケ連携の新しい画面 — 月末の準備と、困ったときの道具 (設計 docs/plans/renkei-page-redesign-design-2026-12-05.md)。
 * 12/7 から既定は前の画面 (_legacy) で、この画面は［新しい画面を試す］か `?view=new` で開く
 * (renkei-old-screen-default-design-2026-12-07 §3-2)。中身は 12/7 までの page.tsx のまま。
 *
 * 「使うとき」の順に上から並べる (PO 12/5)：
 *   - 月末の準備 (MonthPrepSection)：月を選ぶ → 1 展開する → 2 月の予定を送る → 3 この月の同期を始める
 *   - 今月のようす (MonthStatusCard)：読むだけ
 *   - 月の締め：実績を合わせる (MonthlyActualTab)：終わった月の実績を合わせる (畳まない)
 *   - 困ったとき (TroubleTools・畳む)：入れ替えて取り込む・この時点に戻す・1 名だけ展開・見比べる
 *   - 仕組みのようす (KaipokeJobsList・畳む・既定は閉じる)：最近やったことの記録と A4
 * 毎日の取り込み・送るは、スケジュールの帯で行う。ライブモニターと実行ログは置かない (12/5 PO)。
 * 動いている操作は、ページの一番上の 1 行 (いつも［止める］を出す) と、その操作の札の中の
 * 進み具合・［止める］で出す。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useSession } from 'next-auth/react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { usePublishScreenContext, type ScreenContext } from '@/components/agent/screenContext';
import { RakusukeTitle } from '@/components/brand/Rakusuke';
import {
  blockedValue,
  KaipokeBlockedProvider,
  KaipokeHoldNote,
  KaipokeHumanCheckNotice,
} from '@/components/integrations/KaipokeHumanCheck';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { isoWeekFromLocalDate } from '@/lib/format/isoWeek';
import { useScrollToHash } from '@/lib/hooks/useScrollToHash';
import { useDailySyncOffices } from '@/lib/queries/dailySync';
import { useKaipokeCredentials, useKaipokeLive, useStopJob } from '@/lib/queries/integrations';
import { useMonthSend, useStopMonthSend } from '@/lib/queries/monthSend';

import { MonthlyActualTab } from '../../../records/_components/monthly-actual/MonthlyActualTab';
import { KaipokeJobsList } from '../../_components/KaipokeJobsList';
import { expandableMonths, prepMonths } from './expandMonth';
import { FoldSection, foldForHash } from './FoldSection';
import { IntegrationSettingsMenu } from './IntegrationSettingsMenu';
import { MonthPrepSection } from './MonthPrepSection';
import { MonthSendBanner } from './MonthSendBanner';
import { MonthStatusCard } from './MonthStatusCard';
import { RunningBanner, runningTarget, type RunningTarget } from './RunningProgress';
import { TroubleTools } from './TroubleTools';

const TARGET_ELEMENT: Record<Exclude<RunningTarget, null>, string> = {
  'prep-expand': 'prep-step-1',
  'prep-send': 'prep-step-2',
  'trouble-replace': 'trouble-replace',
};

/** らく助エージェントへの画面の文脈で、いま触っている欄。 */
type ActiveArea = 'month_prep' | 'month_close';

export function NewKaipokePage({ onUseOld }: { onUseOld: () => void }) {
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';
  const qc = useQueryClient();
  // 今日の同期の旗が ON の拠点があるか (毎日の実績の送信の案内を出すかどうか)。
  const dailySyncOn = useDailySyncOffices(isAdmin).length > 0;

  const liveQuery = useKaipokeLive();
  const live = liveQuery.data;
  const stop = useStopJob();
  const credQuery = useKaipokeCredentials();
  // 読込中 (data 未着) は true 扱いにして「未設定」バナーの誤フラッシュを防ぐ
  // (明示的に configured=false と判った時だけガードを出す。BE 側は常に安全)。
  const credentialsConfigured = credQuery.data ? credQuery.data.configured : true;
  const [troubleOpen, setTroubleOpen] = useState(false);
  // 仕組みのようすは既定で閉じ、動いているものがあっても自動では開かない (12/5 PO)。
  const [systemOpen, setSystemOpen] = useState(false);
  // 「月末の準備」の月と、2 の札が開いているか (上の 1 行の［そこへ行く］の行き先に使う)。
  // 前の画面の「新しい画面で見る」は ?month= で送っている月を渡す。開いたときに 1 回だけ読み、
  // 月の欄で選べる月のときだけ使う (それ以外は来月)。
  const [prepMonth, setPrepMonth] = useState<string>(() => {
    const asked =
      typeof window === 'undefined'
        ? null
        : new URLSearchParams(window.location.search).get('month');
    return asked && prepMonths().includes(asked) ? asked : (expandableMonths()[0] as string);
  });
  const [prepSendOpen, setPrepSendOpen] = useState(false);
  const [sendWeek, setSendWeek] = useState<Date | null>(null);
  const [activeArea, setActiveArea] = useState<ActiveArea>('month_prep');

  // 月をまとめて送る 1 回 (月を問わず、いま送っている 1 回を BE が返す)。
  const monthSendData = useMonthSend(prepMonth).data;
  const sendRun = monthSendData?.active?.state === 'running' ? monthSendData.active : null;
  const stopMonthSend = useStopMonthSend();
  const running = Boolean(live?.running);
  // 月をまとめて送る間は、週と週の合間でカイポケが空いて見えても、ほかの書く操作を待たせる。
  const writeBusy = running || Boolean(sendRun);
  const blocked = live?.humanCheck?.blocked === true;
  const reachable = live?.reachable ?? true;
  const latestJob = live?.latestJob ?? null;
  const onStop = () => {
    if (latestJob) stop.mutate(latestJob.id);
  };
  const target = runningTarget(live, { prepMonth, prepSendOpen, prepSendWeek: sendWeek });

  // 動いていた操作が終わったら、記録 (仕組みのようす・今月のようす) を読み直す。
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) {
      void qc.invalidateQueries({ queryKey: ['integrations', 'kaipoke', 'jobs'] });
    }
    wasRunning.current = running;
  }, [running, qc]);

  // #trouble などで開いたとき、畳んだ欄を開く (開いてから、その場所へ移る)。
  useEffect(() => {
    const openFold = () => {
      const fold = foldForHash(window.location.hash);
      if (fold === 'trouble') setTroubleOpen(true);
      if (fold === 'system') setSystemOpen(true);
    };
    openFold();
    window.addEventListener('hashchange', openFold);
    return () => window.removeEventListener('hashchange', openFold);
  }, []);
  // #month-close などで開いたとき、上の欄が読み込まれてから、その場所へ移る。
  useScrollToHash(isAdmin);

  // らく助エージェントへの画面の文脈。ページを開いたときから出す (月末の準備・送る向き)。
  // 月の締めの欄を触ったら、そちらの文脈に替える。困ったときを開くと、その中が上に重ねる。
  const ctxWeek = sendWeek ? isoWeekFromLocalDate(sendWeek) : null;
  const screenCtx: Partial<ScreenContext> =
    activeArea === 'month_close'
      ? { screen: 'integrations', tab: 'month_close' }
      : {
          screen: 'integrations',
          tab: 'month_prep',
          direction: 'send',
          period: prepMonth,
          ...(ctxWeek ? { iso_year: ctxWeek.isoYear, iso_week: ctxWeek.isoWeek } : {}),
        };
  usePublishScreenContext(isAdmin ? screenCtx : null);
  const onPrepArea = useCallback(() => setActiveArea('month_prep'), []);
  const onCloseArea = useCallback(() => setActiveArea('month_close'), []);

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

  // 接続設定はダイアログの中に隠したため、未設定のときはページ側で気づけるようにする。
  const credentialsMissing = credQuery.isSuccess && !credentialsConfigured;

  const goTo = (t: Exclude<RunningTarget, null>) => {
    if (t === 'trouble-replace') setTroubleOpen(true);
    // 畳んだ欄を開いた後で探す (描き終わってから)。
    window.setTimeout(() => {
      document
        .getElementById(TARGET_ELEMENT[t])
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 0);
  };

  return (
    <KaipokeBlockedProvider value={blockedValue(live?.humanCheck)}>
      <section className="space-y-6">
        {/* 右上に「設定」→「接続設定」などを格納 (PO要望: 認証情報を表側に出さない)。 */}
        <div className="flex items-start justify-between gap-4">
          <Header />
          <div className="flex shrink-0 items-center gap-2">
            <Button variant="outline" size="sm" onClick={onUseOld} data-testid="kaipoke-view-old">
              前の画面に戻す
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
          onOpenCsv={() => {
            setTroubleOpen(true);
            // 畳んだ欄を開いた後で移る (描き終わってから)。
            window.setTimeout(() => {
              document.getElementById('trouble-csv')?.scrollIntoView({ block: 'start' });
            }, 0);
          }}
        />

        {!reachable && (
          <Alert variant="warning" data-testid="kaipoke-unreachable">
            <AlertTitle>カイポケとつなぐ仕組みに届きません</AlertTitle>
            <AlertDescription>
              少し待ってから、もう一度ページを開いてください。何度開いても続くときは、カイポケとつなぐ仕組みが止まっています。らく助の保守の担当へ、この画面が出ていることを伝えてください。
            </AlertDescription>
          </Alert>
        )}

        {sendRun ? (
          <MonthSendBanner
            run={sendRun}
            stopPending={stopMonthSend.isPending}
            onStop={() =>
              stopMonthSend.mutate(sendRun.id, {
                onError: (e) => toast.error(apiErrorMessage(e, '止められませんでした')),
              })
            }
            onGoTo={() => {
              setPrepMonth(sendRun.month);
              goTo('prep-send');
            }}
          />
        ) : (
          running &&
          live && (
            <RunningBanner
              live={live}
              target={target}
              stopPending={stop.isPending}
              onStop={onStop}
              onGoTo={goTo}
            />
          )
        )}

        <div onPointerDownCapture={onPrepArea} onFocusCapture={onPrepArea}>
          <MonthPrepSection
            month={prepMonth}
            onMonthChange={setPrepMonth}
            onSendOpenChange={setPrepSendOpen}
            onSendWeekChange={setSendWeek}
            running={running}
            credentialsConfigured={credentialsConfigured}
            live={live}
            stopPending={stop.isPending}
            onStop={onStop}
          />
        </div>

        <MonthStatusCard />

        <Card
          id="month-close"
          className="scroll-mt-4 space-y-3 p-5"
          data-testid="month-close"
          onPointerDownCapture={onCloseArea}
          onFocusCapture={onCloseArea}
        >
          <div className="flex flex-wrap items-baseline gap-3">
            <h2 className="font-serif text-lg font-bold text-text-primary">
              月の締め：実績を合わせる
            </h2>
            <span className="text-sm text-text-muted">月のはじめに、終わった月を 1 回</span>
          </div>
          <p className="text-sm text-text-secondary">
            終わった月の実績の時刻を、らく助の QR の実績に合わせてカイポケへ送ります。
            {dailySyncOn && '毎日の実績の送信は、記録の画面の「実績を送る」で行います。'}
          </p>
          <MonthlyActualTab />
        </Card>

        <FoldSection
          id="trouble"
          title="困ったとき"
          summary="入れ替えて取り込む・この時点に戻す・1 名だけもう一度展開する・予定と実績を見比べる"
          open={troubleOpen}
          onOpenChange={setTroubleOpen}
        >
          <TroubleTools
            running={writeBusy}
            credentialsConfigured={credentialsConfigured}
            live={live}
            stopPending={stop.isPending}
            onStop={onStop}
          />
        </FoldSection>

        <FoldSection
          id="system"
          title="仕組みのようす"
          summary="最近やったことの記録と結果（A4）"
          open={systemOpen}
          onOpenChange={setSystemOpen}
        >
          <p className="mb-3 text-sm text-text-muted">
            動いている間の進み具合と［止める］は、その操作の札と、ページの一番上の 1 行に出ます。
          </p>
          <KaipokeJobsList />
        </FoldSection>
      </section>
    </KaipokeBlockedProvider>
  );
}

function Header() {
  return (
    <header>
      <RakusukeTitle
        pose="idea"
        title="カイポケ連携"
        subtitle="月末の準備と、困ったときの道具です。毎日の取り込み・送るは、スケジュールの帯で行います。"
      />
    </header>
  );
}
