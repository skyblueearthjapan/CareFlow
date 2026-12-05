'use client';

/**
 * カイポケ連携 — 月末の準備と、困ったときの道具 (設計 docs/plans/renkei-page-redesign-design-2026-12-05.md)。
 *
 * 「使うとき」の順に上から並べる (PO 12/5)：
 *   - 月末の準備 (MonthPrepSection)：月を選ぶ → 1 展開する → 2 月の予定を送る → 3 この月の同期を始める
 *   - 今月のようす (MonthStatusCard)：読むだけ
 *   - 月の締め：実績を合わせる (MonthlyActualTab)：終わった月の実績を合わせる (畳まない)
 *   - 困ったとき (TroubleTools・畳む)：入れ替えて取り込む・この時点に戻す・1 名だけ展開・見比べる
 *   - 仕組みのようす (KaipokeJobsList・畳む・既定は閉じる)：最近やったことの記録と A4
 * 毎日の取り込み・送るは、スケジュールの帯で行う。ライブモニターと実行ログは置かない (12/5 PO)。
 * 動いている操作は、ページの一番上の 1 行と、その操作の札の中の進み具合・［止める］で出す。
 */
import { useState } from 'react';
import { useSession } from 'next-auth/react';

import { RakusukeTitle } from '@/components/brand/Rakusuke';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card } from '@/components/ui/card';
import { useKaipokeCredentials, useKaipokeLive, useStopJob } from '@/lib/queries/integrations';

import { MonthlyActualTab } from '../../records/_components/monthly-actual/MonthlyActualTab';
import { KaipokeJobsList } from '../_components/KaipokeJobsList';
import { FoldSection } from './_components/FoldSection';
import { IntegrationSettingsMenu } from './_components/IntegrationSettingsMenu';
import { MonthPrepSection } from './_components/MonthPrepSection';
import { MonthStatusCard } from './_components/MonthStatusCard';
import { RunningBanner, type RunningTarget } from './_components/RunningProgress';
import { TroubleTools } from './_components/TroubleTools';

const TARGET_ELEMENT: Record<Exclude<RunningTarget, null>, string> = {
  'prep-expand': 'prep-step-1',
  'prep-send': 'prep-step-2',
  'trouble-replace': 'trouble-replace',
};

export default function KaipokeIntegrationPage() {
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';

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

  const running = Boolean(live?.running);
  const reachable = live?.reachable ?? true;
  const latestJob = live?.latestJob ?? null;
  const onStop = () => {
    if (latestJob) stop.mutate(latestJob.id);
  };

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

  const goTo = (target: Exclude<RunningTarget, null>) => {
    if (target === 'trouble-replace') setTroubleOpen(true);
    // 畳んだ欄を開いた後で探す (描き終わってから)。
    window.setTimeout(() => {
      document
        .getElementById(TARGET_ELEMENT[target])
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 0);
  };

  return (
    <section className="space-y-6">
      {/* 右上に「設定」→「接続設定」などを格納 (PO要望: 認証情報を表側に出さない)。 */}
      <div className="flex items-start justify-between gap-4">
        <Header />
        <IntegrationSettingsMenu needsAttention={credentialsMissing} />
      </div>

      {credentialsMissing && (
        <Alert variant="warning">
          <AlertTitle>接続設定がまだです</AlertTitle>
          <AlertDescription>
            右上の［設定］→［接続設定］から、カイポケのログイン情報を登録してください。
          </AlertDescription>
        </Alert>
      )}

      {!reachable && (
        <Alert variant="warning" data-testid="kaipoke-unreachable">
          <AlertTitle>カイポケとつなぐ仕組みに届きません</AlertTitle>
          <AlertDescription>
            少し待ってから、もう一度ページを開いてください。続くときは管理者に知らせてください。
          </AlertDescription>
        </Alert>
      )}

      {running && live && (
        <RunningBanner live={live} stopPending={stop.isPending} onStop={onStop} onGoTo={goTo} />
      )}

      <MonthPrepSection
        running={running}
        credentialsConfigured={credentialsConfigured}
        live={live}
        stopPending={stop.isPending}
        onStop={onStop}
      />

      <MonthStatusCard />

      <Card id="month-close" className="scroll-mt-4 space-y-3 p-5" data-testid="month-close">
        <div className="flex flex-wrap items-baseline gap-3">
          <h2 className="font-serif text-lg font-bold text-text-primary">
            月の締め：実績を合わせる
          </h2>
          <span className="text-sm text-text-muted">月のはじめに、終わった月を 1 回</span>
        </div>
        <p className="text-sm text-text-secondary">
          終わった月の実績の時刻を、らく助の QR
          の実績に合わせてカイポケへ送ります。毎日の実績の送信は、記録の画面の「実績を送る」で行います。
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
          running={running}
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
