'use client';

/**
 * TroubleTools — 連携の画面の「困ったとき」の中身 (設計 renkei-page-redesign §3-4)。
 *
 * ふだんは使わない強い操作を集める。それぞれ 1 枚の札にし、何が変わるかを先に書く。
 *   - 入れ替えて取り込む   … InboundControls (確かめの窓で件数を打ち込む)
 *   - この時点に戻す       … InboundSnapshotList (上の札で選んだ週の写し)
 *   - 1 名だけもう一度展開する … ExpandMonthPanel (variant="trouble")
 *   - 予定と実績を見比べる … PlanActualReportCard (読むだけ)
 * 動いている操作があるとき (busy) は、書くボタンを押せない (各部品の今のガードのまま)。
 */
import type { ReactNode } from 'react';

import { usePublishScreenContext } from '@/components/agent/screenContext';
import { PlanActualReportCard } from '@/components/integrations/PlanActualReportCard';
import { isoWeekFromLocalDate } from '@/lib/format/isoWeek';
import type { LiveSnapshot } from '@/lib/schemas/integration';

import { ExpandMonthPanel } from './ExpandMonthPanel';
import { InboundCalendar } from './InboundCalendar';
import { InboundControls, InboundSnapshotList } from './InboundControls';
import { RunningProgress, runningTarget } from './RunningProgress';
import { fmtWeekLabel, useInbound } from './useInbound';

export function TroubleTools({
  running,
  credentialsConfigured,
  live,
  stopPending,
  onStop,
}: {
  running: boolean;
  credentialsConfigured: boolean;
  live: LiveSnapshot | undefined;
  stopPending: boolean;
  onStop: () => void;
}) {
  const inbound = useInbound({ busy: running, credentialsConfigured });
  // らく助エージェントへの画面の文脈 (取り込む向きと、選んでいる週)。開いている間だけ上に積む。
  const ctxWeek = isoWeekFromLocalDate(inbound.weekStart);
  usePublishScreenContext({
    screen: 'integrations',
    direction: 'receive',
    iso_year: ctxWeek.isoYear,
    iso_week: ctxWeek.isoWeek,
  });

  return (
    <div className="space-y-4" data-testid="trouble-tools">
      <p className="rounded-md border border-warning bg-warning-bg px-4 py-2 text-sm font-medium text-warning-strong">
        ふだんは使いません。押す前に、何が変わるかを読んでください。
      </p>

      <ToolCard id="trouble-replace" title="入れ替えて取り込む" badge="⇩ らく助へ">
        {live && runningTarget(live) === 'trouble-replace' && (
          <RunningProgress live={live} stopPending={stopPending} onStop={onStop} />
        )}
        <InboundControls vm={inbound} />
        <details className="rounded-md border border-border-default px-3 py-2">
          <summary className="cursor-pointer text-sm text-text-secondary">
            取り込む中身を週の表で見る
          </summary>
          <div className="mt-3 min-h-[200px]">
            <InboundCalendar vm={inbound} />
          </div>
        </details>
      </ToolCard>

      <ToolCard id="trouble-restore" title="この時点に戻す">
        <p className="text-xs text-text-muted">
          週は上の「入れ替えて取り込む」で選んだ週です（{fmtWeekLabel(inbound.weekStart)}）。
        </p>
        <InboundSnapshotList vm={inbound} />
      </ToolCard>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <ToolCard id="trouble-expand-one" title="1 名だけもう一度展開する" badge="⇧ カイポケへ">
          <p className="text-sm text-text-secondary">
            選んだ方だけ、カイポケの月の予定を週間パターンで上書きします。元には戻せません。月の展開の結果で「予定があるので飛ばした」方に、ボタンが出ます。
          </p>
          <ExpandMonthPanel
            busy={running}
            credentialsConfigured={credentialsConfigured}
            variant="trouble"
          />
        </ToolCard>

        <ToolCard id="trouble-compare">
          <PlanActualReportCard credentialsConfigured={credentialsConfigured} />
          <p className="text-sm text-text-secondary">
            カイポケの月の実績を読み、らく助の予定と並べた A4 を出します。
          </p>
        </ToolCard>
      </div>
    </div>
  );
}

function ToolCard({
  id,
  title,
  badge,
  children,
}: {
  id: string;
  title?: string;
  badge?: string;
  children: ReactNode;
}) {
  return (
    <div
      id={id}
      className="scroll-mt-4 space-y-3 rounded-lg border border-border-default bg-bg-base p-4"
      data-testid={id}
    >
      {title && (
        <h3 className="flex flex-wrap items-center gap-2 text-base font-bold text-text-primary">
          {title}
          {badge && (
            <span className="rounded border border-border-default px-1.5 py-0.5 text-xs font-medium text-text-secondary">
              {badge}
            </span>
          )}
        </h3>
      )}
      {children}
    </div>
  );
}
