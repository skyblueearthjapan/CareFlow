'use client';

/**
 * カイポケの確認を人に渡すカード (設計 agent-kaipoke-human-assist-design-2026-12-26)。
 *
 * ［確認を通してつなぐ］は、連携のページと同じ窓 (KaipokeAssist) をそのまま使う。
 * つながったかは中継がサーバーの状態で決める。ここは、つながって見えたときに見に行ってもらうだけ。
 */
import { useEffect, useState } from 'react';
import { useSession } from 'next-auth/react';

import { KaipokeAssistButton, LIMIT_HINT } from '@/components/integrations/KaipokeAssist';
import { useKaipokeLive } from '@/lib/queries/integrations';
import { isAdminRole } from '@/lib/rbac';

import type { TimelineItem } from './types';

const TITLE = {
  open: 'カイポケにつなぐには、確認が要ります',
  connected: 'カイポケにつながりました',
  expired: 'カイポケの確認を待つのをやめました',
  cancelled: 'カイポケの続きは、やめました',
} as const;

export function KaipokeCard({
  item,
  onCheck,
  onCancel,
}: {
  item: Extract<TimelineItem, { kind: 'kaipoke' }>;
  /** 中継に「つながったか見に行って」と頼む。 */
  onCheck: () => void;
  /** 待つのをやめる。前の了承の番号も、中継が使えなくする。 */
  onCancel: (cardId: string) => Promise<void>;
}) {
  const { data: session } = useSession();
  const [assisting, setAssisting] = useState(false);
  const [cancelling, setCancelling] = useState<'sending' | 'failed' | null>(null);
  const waiting = item.state === 'open';
  const isAdmin = isAdminRole(session?.user?.role);
  const live = useKaipokeLive(waiting || assisting);
  // カードが出る前に読んだ古い状態では決めない。出たらすぐ読み直す。
  const now = live.isFetchedAfterMount ? live.data : undefined;
  const { refetch } = live;
  useEffect(() => {
    if (waiting && isAdmin) void refetch();
  }, [waiting, isAdmin, refetch]);
  const connected =
    now != null &&
    now.reachable !== false &&
    now.humanCheck?.blocked !== true &&
    now.humanAssist?.active !== true;

  // 読み直すたびに見る (中継がまだと答えても、次の回でもう一度頼む)。
  const readAt = live.dataUpdatedAt;
  useEffect(() => {
    if (waiting && connected) onCheck();
  }, [waiting, connected, readAt, onCheck]);

  const usable = now ? now.humanAssist?.enabled === true : item.canAssist;
  const canAssist = assisting || (waiting && usable && isAdmin);

  const cancel = async () => {
    setCancelling('sending');
    try {
      await onCancel(item.cardId);
    } catch {
      setCancelling('failed');
    }
  };

  return (
    <div
      className={waiting ? 'rk-card rk-approve' : 'rk-card'}
      data-testid="rk-kaipoke"
      data-tone={item.state === 'connected' ? 'done' : undefined}
      data-assisting={assisting}
      // 窓の中の Esc が小窓まで届いて、らく助の作業を止めないようにする。
      onKeyDown={(e) => assisting && e.stopPropagation()}
    >
      <h3>{TITLE[item.state]}</h3>
      {item.state === 'expired' && (
        <p>時間がたちました。続けるときは、もう一度お願いしてください。</p>
      )}
      {item.state === 'cancelled' && (
        <p>前の了承は、もう使われません。続けるときは、もう一度お願いしてください。</p>
      )}
      {waiting && connected && !assisting && (
        <p role="status">つながったかを確かめています。少しお待ちください。</p>
      )}
      {waiting && !connected && !canAssist && (
        <p>連携は止まっています。急ぐ予定は、保存した CSV から取り込めます。</p>
      )}
      {canAssist && (assisting || !connected) && (
        <>
          <p>
            {item.lost
              ? 'カイポケとのつながりが切れたため、連携を止めています。'
              : 'カイポケの確認画面が出たため、連携を止めています。'}
            確認が通ると、続きを始めます。
          </p>
          {/* 狭い画面・指だけの端末では始めさせない (KaipokeHumanCheck と同じ分け方)。 */}
          <div className="hidden flex-col items-start gap-2 sm:[@media(any-pointer:fine)]:flex">
            <KaipokeAssistButton
              busy={now?.humanAssist?.active === true && !assisting}
              onOpenChange={setAssisting}
            />
            <p className="rk-note">{LIMIT_HINT}</p>
          </div>
          <p className="sm:[@media(any-pointer:fine)]:hidden">
            カイポケの確認は、パソコンで行ってください。
          </p>
        </>
      )}
      {waiting && !assisting && (
        <div className="rk-btns">
          <button
            type="button"
            className="rk-btn"
            disabled={cancelling === 'sending'}
            onClick={() => void cancel()}
          >
            続けない
          </button>
        </div>
      )}
      {waiting && cancelling === 'failed' && (
        <p role="alert">まだやめられていません。もう一度押すか、「やめて」と送ってください。</p>
      )}
    </div>
  );
}
