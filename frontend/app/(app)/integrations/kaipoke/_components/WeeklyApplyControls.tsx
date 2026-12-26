'use client';

/**
 * WeeklyApplyControls — 「月末の準備」の 2「月の予定を送る」の週ごとの行 (段階 1)。
 *
 * 週を選ぶ欄 + 「カイポケを読んで確かめる → 変わる中身 → 送る」+ 確認ダイアログ を描く。
 * 状態・ハンドラはすべて useWeeklyApply フックが持ち、ここは描画のみ。
 * 上の欄で月を選んでいるとき (vm.targetMonth) は、その月に重なる週だけを選べ、
 * 月をまたぐ週ではその月の日だけを送る。段階 2 で「月をまとめて送る」に替わる
 * (設計 renkei-page-redesign-design-2026-12-05.md §3-2・§10)。
 */
import { type ReactNode } from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Rakusuke } from '@/components/brand/Rakusuke';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';

import { WeekDiffView } from './WeekDiffView';
import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { MonthSendCheck } from '@/components/integrations/SendCheckNotice';
import { ReconcileReportButton } from '@/components/integrations/ReconcileReportButton';
import { type WeeklyApplyVm, nextWeekMonday } from './useWeeklyApply';

export function WeeklyApplyControls({ vm }: { vm: WeeklyApplyVm }) {
  const blocked = useKaipokeBlocked();
  const {
    busy,
    credentialsConfigured,
    weekStart,
    label,
    sheetId,
    summary,
    confirm,
    setConfirm,
    showDiffDetail,
    setShowDiffDetail,
    confirmMonth,
    setConfirmMonth,
    spansMonths,
    monthGroups,
    monthExpanded,
    setWeekStart,
    diffLocal,
    apply,
    itemsQuery,
    scheduleRows,
    items,
    total,
    unresolved,
    looksUnexpanded,
    targetMonth,
    canShift,
    resetDiff,
    shiftWeek,
    runDiff,
    runApply,
  } = vm;
  const confirmGroup =
    confirmMonth !== null ? monthGroups.find((g) => g.month === confirmMonth) : undefined;
  // 上で月を選んでいるときは、その月の日だけを送る (ほかの月の行は出さない)。
  const shownGroups = targetMonth
    ? monthGroups.filter((g) => g.month === targetMonth)
    : monthGroups;
  const monthNo = (m: string) => m.slice(5).replace(/^0/, '');

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-1.5">
        <span className="text-sm font-medium text-text-primary">週</span>
        <Button variant="outline" size="sm" onClick={() => shiftWeek(-1)} disabled={!canShift(-1)}>
          ◀ 前の週
        </Button>
        <span
          className="min-w-[210px] rounded-md border border-border-default bg-bg-muted px-3 py-1.5 text-center text-sm font-medium tabular-nums text-text-primary"
          data-testid="weekly-apply-week-label"
        >
          {label}
        </span>
        <Button variant="outline" size="sm" onClick={() => shiftWeek(1)} disabled={!canShift(1)}>
          次の週 ▶
        </Button>
        {!targetMonth && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setWeekStart(nextWeekMonday());
              resetDiff();
            }}
          >
            翌週
          </Button>
        )}
      </div>

      {/* 接続設定未完了の案内 */}
      {!credentialsConfigured && (
        <div className="mb-3 rounded-md border border-amber-500/50 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          先に右上の［設定］→［接続設定］を済ませてください。
        </div>
      )}

      {/* 読んで確かめる → 変わる中身 → 送る (番号は付けない・手順の札の 1・2・3 だけに番号を使う) */}
      <div className="space-y-2">
        <Step title="カイポケを読んで確かめる（この週）">
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              onClick={runDiff}
              disabled={
                !credentialsConfigured ||
                diffLocal.isPending ||
                scheduleRows.length === 0 ||
                busy ||
                blocked
              }
            >
              {diffLocal.isPending
                ? 'カイポケを読んでいます…（約 1 分）'
                : 'カイポケを読んで確かめる'}
            </Button>
            {/* 見比べた A4 (PO 要望 2026-09-01): 確かめたついでに A4 HTML を開ける */}
            <ReconcileReportButton
              weekStart={`${weekStart.getFullYear()}-${String(weekStart.getMonth() + 1).padStart(2, '0')}-${String(weekStart.getDate()).padStart(2, '0')}`}
              canEdit
            />
            {sheetId && (
              <div className="flex flex-wrap items-center gap-1.5 text-sm">
                <Chip label="追加" value={summary?.add ?? 0} tone="success" />
                <Chip
                  label="編集"
                  value={(summary?.edit ?? 0) + (summary?.update ?? 0)}
                  tone="warning"
                />
                <Chip label="削除" value={summary?.delete ?? 0} tone="error" />
                {unresolved > 0 && <Chip label="要確認" value={unresolved} tone="warning" />}
              </div>
            )}
          </div>
          {diffLocal.isError && (
            <Alert variant="destructive" className="mt-2">
              <AlertTitle>カイポケを読めませんでした</AlertTitle>
              <AlertDescription>
                {diffLocal.error instanceof Error ? diffLocal.error.message : '理由が分かりません'}
              </AlertDescription>
            </Alert>
          )}
          {looksUnexpanded && (
            <Alert variant="warning" className="mt-2">
              <AlertTitle>展開がまだかもしれません</AlertTitle>
              <AlertDescription>
                送る行がすべて「追加」です。カイポケにこの週の予定が無いのかもしれません。
                {'上の「1 展開する」が済んでいるかを確かめてください。'}
              </AlertDescription>
            </Alert>
          )}
        </Step>

        <Step title="変わる中身">
          {!sheetId ? (
            <p className="text-xs text-text-muted">
              上でカイポケを読むと、ここに変わる中身が出ます。
            </p>
          ) : total === 0 ? (
            <div className="flex items-center gap-2">
              <Rakusuke pose="cheer" className="h-10 shrink-0" />
              <p className="text-sm text-success">
                違いはありません。カイポケとらく助の予定はそろっています（送るものはありません）。
              </p>
            </div>
          ) : (
            <div>
              <button
                type="button"
                onClick={() => setShowDiffDetail((v) => !v)}
                className="text-xs font-medium text-brand-primary hover:underline"
              >
                {showDiffDetail ? '変更の詳細を隠す ▲' : `変更の詳細を見る（${total}件）▼`}
              </button>
              {showDiffDetail && (
                <div className="mt-2">
                  {itemsQuery.isLoading ? (
                    <Skeleton className="h-32 w-full" />
                  ) : (
                    <WeekDiffView weekStart={weekStart} items={items} />
                  )}
                </div>
              )}
            </div>
          )}
        </Step>

        <Step title="⇧ カイポケへ送る">
          {sheetId && total > 0 && (
            <MonthSendCheck
              months={targetMonth ? [targetMonth] : monthGroups.map((g) => g.month)}
            />
          )}
          {!sheetId || total === 0 ? (
            <p className="text-xs text-text-muted">
              違いがあるときに、試しに流す → 送る、の順で押せます。
            </p>
          ) : spansMonths ? (
            <div className="space-y-2">
              {targetMonth ? (
                <p className="text-xs text-warning-strong" data-testid="apply-target-month-note">
                  この週は月をまたぎます。上で選んだ {monthNo(targetMonth)}{' '}
                  月の日だけを送ります。ほかの月の日は、ここでは送りません。
                </p>
              ) : (
                <p className="text-xs text-warning-strong">
                  この週は月をまたぎます。カイポケの画面は月ごとのため、月ごとに分けて送ります。上の月が終わってから、下の月を押してください。
                </p>
              )}
              <p className="text-xs text-text-muted">
                カイポケで送れなかったときは、上の［カイポケを読んで確かめる］をもう一度押してから送ってください。
              </p>
              {shownGroups.map((g) => {
                const done = g.pending === 0;
                const notExpanded = !monthExpanded(g.month);
                // 送れない理由の内訳 (スケジュールの帯と同じ書き方)。
                const pastBlocked =
                  g.blocked - g.boundaryMoves - g.unsupported - g.unassigned - g.incomplete;
                const blockedReasons = [
                  pastBlocked > 0 ? `今日と過去の日 ${pastBlocked}` : '',
                  g.boundaryMoves > 0 ? `月の境をまたぐ日の移動 ${g.boundaryMoves}` : '',
                  g.unsupported > 0 ? `准看・一般 ${g.unsupported}` : '',
                  g.unassigned > 0 ? `担当なし ${g.unassigned}` : '',
                  g.incomplete > 0 ? `登録の抜け ${g.incomplete}` : '',
                ]
                  .filter(Boolean)
                  .join('・');
                return (
                  <div
                    key={g.month}
                    className="flex flex-wrap items-center gap-2"
                    data-testid={`apply-month-${g.month}`}
                  >
                    <span className="min-w-[10rem] whitespace-nowrap text-sm font-medium">
                      {g.label}
                    </span>
                    <span className="whitespace-nowrap text-xs text-text-muted">
                      {done
                        ? g.sent > 0
                          ? `送信済み ${g.sent} 件`
                          : g.blocked > 0
                            ? '送れる行なし'
                            : '違いなし'
                        : `${g.pending} 件`}
                      {!done && g.sent > 0 && `（送信済み ${g.sent} 件）`}
                      {g.blocked > 0 && `（送れない ${g.blocked} 件：${blockedReasons}）`}
                    </span>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setConfirmMonth(g.month);
                        setConfirm('dry');
                      }}
                      disabled={!credentialsConfigured || busy || blocked || done}
                    >
                      試しに流す
                    </Button>
                    <Button
                      variant="destructive"
                      size="sm"
                      onClick={() => {
                        setConfirmMonth(g.month);
                        setConfirm('real');
                      }}
                      disabled={!credentialsConfigured || busy || blocked || done}
                    >
                      ⇧ {monthNo(g.month)} 月分を送る
                    </Button>
                    {notExpanded && !done && (
                      <span className="text-xs text-error">
                        {monthNo(g.month)} 月の展開がまだです
                      </span>
                    )}
                    {g.boundaryMoves > 0 && (
                      <span className="text-xs text-text-muted">
                        月の境をまたぐ日の移動 {g.boundaryMoves}{' '}
                        件は送れません（カイポケで手で動かしてください）
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setConfirm('dry')}
                disabled={!credentialsConfigured || busy || blocked}
              >
                試しに流す（書かない）
              </Button>
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setConfirm('real')}
                disabled={!credentialsConfigured || busy || blocked}
              >
                ⇧ この週を送る
              </Button>
              <span className="text-xs text-text-muted">
                この週の外のカイポケの予定は変わりません。
              </span>
            </div>
          )}
        </Step>
      </div>

      {/* 確認ダイアログ */}
      <Dialog
        open={confirm !== null}
        onOpenChange={(o) => {
          if (!o) {
            setConfirm(null);
            setConfirmMonth(null);
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {confirm === 'real' &&
                (confirmGroup
                  ? `${confirmGroup.label}をカイポケへ送りますか？`
                  : 'この週をカイポケへ送りますか？')}
              {confirm === 'dry' &&
                (confirmGroup
                  ? `${confirmGroup.label}を試しに流しますか？`
                  : 'この週を試しに流しますか？')}
            </DialogTitle>
            <DialogDescription className="space-y-2">
              {(confirm === 'real' || confirm === 'dry') && (
                <>
                  <span className="block">
                    週：<span className="font-medium text-text-primary">{label}</span>（
                    {confirmGroup ? `${confirmGroup.label} ${confirmGroup.pending}` : total}
                    件）
                  </span>
                  {confirm === 'real' ? (
                    <span className="block text-error">
                      カイポケに書き込みます。この週の外の予定は変わりません。元に戻すボタンはありません。
                    </span>
                  ) : (
                    <span className="block">
                      カイポケには書きません。送るときの動きだけを試します。
                    </span>
                  )}
                  {unresolved > 0 && (
                    <span className="block text-warning-strong">
                      ※ らく助に登録のない利用者の {unresolved} 件は、送らずに飛ばします。
                    </span>
                  )}
                </>
              )}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => {
                setConfirm(null);
                setConfirmMonth(null);
              }}
            >
              やめる
            </Button>
            <Button
              variant={confirm === 'dry' ? 'default' : 'destructive'}
              disabled={apply.isPending}
              onClick={() => {
                void runApply(confirm === 'dry', confirmMonth);
              }}
            >
              {confirm === 'real' && '⇧ 送る'}
              {confirm === 'dry' && '試しに流す'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Step({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-border-default bg-bg-base p-3">
      <div className="min-w-0 space-y-1.5">
        <p className="text-sm font-semibold text-text-primary">{title}</p>
        {children}
      </div>
    </div>
  );
}

function Chip({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: 'success' | 'warning' | 'error';
}) {
  const cls =
    tone === 'success'
      ? 'bg-success-bg text-success'
      : tone === 'error'
        ? 'bg-error-bg text-error'
        : 'bg-warning-bg text-warning-strong';
  return (
    <span className={`inline-flex items-center gap-1 rounded px-2 py-1 text-xs ${cls}`}>
      {label} <span className="font-mono font-bold tabular-nums">{value}</span>
    </span>
  );
}
