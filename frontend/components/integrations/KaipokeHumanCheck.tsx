'use client';

/**
 * カイポケの確認画面が出て連携が止まっているときの知らせと、［停止を解く］
 * (設計 kaipoke-human-check-design-2026-12-26 段階 1)。
 *
 * 連携の画面では KaipokeBlockedProvider で囲み、読む・送る・展開のボタンが
 * useKaipokeBlocked() を見て押せなくなる。囲んでいない所では「止まっていない」。
 * ほかの画面では KaipokeBlockedGate で囲む。
 */
import { createContext, useContext, useState } from 'react';
import Link from 'next/link';
import { useSession } from 'next-auth/react';
import { toast } from 'sonner';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useClearHumanCheck } from '@/lib/queries/kaipokeHumanCheck';
import type { HumanAssist, HumanCheck, SessionHold } from '@/lib/schemas/integration';

import { KaipokeAssistButton, LIMIT_HINT } from './KaipokeAssist';

/** 止まっているか。lost = 管理者が通したログインが切れて止まっている。 */
type Blocked = boolean | 'lost';
const BlockedContext = createContext<Blocked>(false);
export const KaipokeBlockedProvider = BlockedContext.Provider;
export const useKaipokeBlocked = () => useContext(BlockedContext) !== false;

/** 停止の状態 → KaipokeBlockedProvider に渡す値。 */
export const blockedValue = (check: HumanCheck | null | undefined): Blocked =>
  check?.blocked === true && (check.lost === true ? 'lost' : true);

const stopTitle = (lost: boolean) =>
  lost
    ? 'カイポケとつながっていないため、連携を止めています'
    : 'カイポケの確認画面が出たため、連携を止めています';
/** 押せない理由の短い文 (ボタンの説明など)。 */
export const useKaipokeStopTitle = () => stopTitle(useContext(BlockedContext) === 'lost');

/** 押せない理由の 1 行。止まっていないときは何も出さない (大きな知らせが無い画面で使う)。 */
export function KaipokeBlockedNote() {
  const blocked = useKaipokeBlocked();
  const title = useKaipokeStopTitle();
  if (!blocked) return null;
  return (
    <p role="status" className="text-sm text-warning-strong" data-testid="kaipoke-blocked-note">
      {title}。確認が済むまで、読み込みと送信はできません。
    </p>
  );
}

/** 「12/26 14:05」。読めない時刻なら空。 */
export function sinceLabel(since: string | null | undefined): string {
  if (!since) return '';
  const d = new Date(since);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/** 確認を通したログインを保っている間の、小さな 1 行 (カイポケ連携のページ)。 */
export function KaipokeHoldNote({ hold }: { hold: SessionHold | null | undefined }) {
  if (!hold?.held) return null;
  const from = sinceLabel(hold.since);
  return (
    <p className="text-xs text-text-muted" data-testid="kaipoke-hold-note">
      つながっています{from && `（${from} から）`}
    </p>
  );
}

export function KaipokeHumanCheckNotice({
  blocked,
  since,
  lost,
  assist,
  className,
  csvHref,
  onOpenCsv,
}: {
  /** 止まっているか。止まっていないときは何も出さない (確認の窓が開いている間は残す)。 */
  blocked: boolean;
  since: string | null | undefined;
  /** 管理者が通したログインが切れて止まっているか。 */
  lost?: boolean;
  className?: string;
  /** 確認を通してつなげるか。使えるときは［停止を解く］の代わりに出す (解くだけではログインが無い)。 */
  assist?: HumanAssist | null;
  /** 保存した CSV を読み込む欄の場所。 */
  csvHref: string;
  /** 同じ画面の畳んだ欄の中にあるとき、開いてから移る。 */
  onOpenCsv?: () => void;
}) {
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';
  const [open, setOpen] = useState(false);
  const [assisting, setAssisting] = useState(false);
  const clear = useClearHumanCheck();
  const from = sinceLabel(since);

  const onClear = () =>
    clear.mutate(undefined, {
      onSuccess: (res) => {
        setOpen(false);
        if (res.blocked) toast.error('停止を解けませんでした。もう一度お試しください');
        else toast.success('停止を解きました。読み込みと送信を使えます');
      },
      onError: (e) => toast.error(apiErrorMessage(e, '停止を解けませんでした')),
    });

  if (!blocked && !assisting) return null;
  const canAssist = isAdmin && (assist?.enabled === true || assisting);

  return (
    <Alert variant="warning" className={className} data-testid="kaipoke-human-check">
      <AlertTitle>{stopTitle(lost === true)}</AlertTitle>
      <AlertDescription className="space-y-2">
        <p>
          {from && `${from} から止めています。`}
          カイポケの確認が済むまで、読み込み・送信・展開はできません。急ぐ予定は、カイポケで保存した
          CSV から取り込めます。
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Link
            href={csvHref}
            className="font-medium underline underline-offset-2"
            onClick={onOpenCsv}
            data-testid="kaipoke-human-check-csv"
          >
            保存した CSV を読み込む
          </Link>
          {/* 狭い画面・指だけの端末では、文字を打てず写しも小さいので始めさせない。 */}
          {canAssist && (
            <>
              <div className="hidden flex-wrap items-center gap-3 sm:[@media(any-pointer:fine)]:flex">
                <KaipokeAssistButton
                  busy={assist?.active === true && !assisting}
                  onOpenChange={setAssisting}
                />
              </div>
              <span className="sm:[@media(any-pointer:fine)]:hidden">
                カイポケの確認は、パソコンで行ってください。
              </span>
            </>
          )}
          {isAdmin && !canAssist && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setOpen(true)}
              data-testid="kaipoke-human-check-clear"
            >
              停止を解く…
            </Button>
          )}
        </div>
        {canAssist && (
          <p className="hidden text-xs sm:[@media(any-pointer:fine)]:block">{LIMIT_HINT}</p>
        )}
      </AlertDescription>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>連携の停止を解きますか？</DialogTitle>
            <DialogDescription>
              カイポケから自動の連携を続けてよいと回答をもらってから、停止を解いてください。解くと、読み込みと送信がまた使えます。待っている予約があれば動き始めます。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              止めたままにする
            </Button>
            <Button disabled={clear.isPending} onClick={onClear}>
              {clear.isPending ? '解いています…' : '停止を解く'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Alert>
  );
}
