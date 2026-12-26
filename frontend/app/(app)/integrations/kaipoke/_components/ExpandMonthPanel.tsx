'use client';

/**
 * ExpandMonthPanel — 送る側 ① 月の展開 (設計 kaipoke-expand-month-select-design-2026-12-05.md §2-3)。
 *
 * 月は画面で選ぶ (来月〜いまの月＋3 か月)。展開は async で走り、結果 (状態ごとの利用者の
 * 一覧) は expand-status を読み直して出す。予定があるので飛ばした方 (rows_present) は、
 * 1 名ずつ［上書きして展開］できる (mode=overwrite・userIds=[その方])。
 *
 * 連携の画面の並べ直し (renkei-page-redesign §3-2・§3-4)：
 * - variant="step"：「月末の準備」の 1。月は上の欄で選ぶ (month を渡す)。展開した月は「済み」にし、
 *   月全体をもう一度展開する道は出さない。
 * - variant="trouble"：「困ったとき」の［1 名だけもう一度展開する］。月をここで選び、1 名ずつの上書きと、
 *   月全体をもう一度展開する道を出す。まだ展開していない月の展開ボタンは出さない。
 * - variant="legacy"：前の画面 (_legacy) の「① 展開」。月をここで選び、まだの月は展開し、展開済みの月は
 *   月全体をもう一度展開する道と 1 名ずつの上書きを出す (12/5 より前と同じ・renkei-old-screen-default §3-1)。
 * 月全体の展開の確かめでは、月の名前に印を付けるまで押せない。
 */
import { useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { fmtWhen } from '@/lib/format/when';
import { useExpandStatus, useStartExpand } from '@/lib/queries/integrations';
import type { ExpandStatus, ExpandUser } from '@/lib/schemas/integration';

import {
  EXPAND_STATUS_LABELS,
  canOverwriteOne,
  expandReasonText,
  expandableMonths,
  groupExpandUsers,
  monthLabel,
} from './expandMonth';

type Confirm = { kind: 'month'; again: boolean } | { kind: 'user'; user: ExpandUser };

export function ExpandMonthPanel({
  busy,
  credentialsConfigured,
  month: fixedMonth,
  variant = 'trouble',
}: {
  busy: boolean;
  credentialsConfigured: boolean;
  /** 渡すと、その月に決める (月を選ぶ欄を出さない)。 */
  month?: string;
  variant?: 'step' | 'trouble' | 'legacy';
}) {
  const months = expandableMonths();
  const [pickedMonth, setMonth] = useState<string>(months[0] as string);
  const month = fixedMonth ?? pickedMonth;
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  // 月全体の展開は、月の名前に印を付けてから押す (元に戻せず、試しもできないため)。
  const [monthChecked, setMonthChecked] = useState(false);
  const openConfirm = (c: Confirm) => {
    setMonthChecked(false);
    setConfirm(c);
  };
  const status = useExpandStatus(month);
  const expand = useStartExpand();

  const data = status.data;
  const running = Boolean(data?.running);
  const mainRunning = data?.jobStatus === 'running' || data?.jobStatus === 'pending';
  const runningUserIds = new Set(data?.runningUserIds ?? []);
  const humanCheck = useKaipokeBlocked();
  const blocked = !credentialsConfigured || busy || running || expand.isPending || humanCheck;

  const start = async () => {
    const c = confirm;
    setConfirm(null);
    if (c === null) return;
    try {
      if (c.kind === 'user') {
        await expand.mutateAsync({
          month,
          mode: 'overwrite',
          userIds: [c.user.userId as string],
        });
        toast.success(`${c.user.name} 様の上書きの展開を始めました。終わるとここに結果が出ます。`);
      } else {
        // 展開済み・途中で止まった月は、確かめた印を付けて送る (BE は無いと 409 で断る)。
        await expand.mutateAsync(c.again ? { month, confirmReexpand: true } : { month });
        toast.success(`${monthLabel(month)}の展開を始めました。終わるとここに結果が出ます。`);
      }
    } catch (e) {
      toast.error(apiErrorMessage(e, '展開を始められませんでした'));
    }
    void status.refetch();
  };

  return (
    <div className="space-y-3" data-testid="expand-month-panel">
      <div className="flex flex-wrap items-center gap-2">
        {fixedMonth === undefined && (
          <>
            <label htmlFor="expand-month" className="text-sm font-medium text-text-primary">
              展開する月
            </label>
            <select
              id="expand-month"
              value={month}
              onChange={(e) => setMonth(e.target.value)}
              disabled={expand.isPending}
              className="h-9 rounded-md border border-border-default bg-bg-base px-2 text-sm"
            >
              {months.map((m) => (
                <option key={m} value={m}>
                  {monthLabel(m)}
                </option>
              ))}
            </select>
          </>
        )}
        {status.isLoading ? (
          <span className="text-sm text-text-muted">確かめています…</span>
        ) : status.isError ? (
          // 展開は元に戻せない書き込み。状況が分からないときは押させない。
          <span className="text-sm text-error">
            展開の状況を読めませんでした。もう一度ページを開いてください。
          </span>
        ) : mainRunning ? (
          <span className="text-sm font-medium text-brand-primary" role="status">
            展開しています…（数秒ごとに確かめます）
          </span>
        ) : data?.expanded ? (
          <>
            <span className="inline-flex items-center gap-1 rounded bg-success-bg px-2 py-1 text-xs font-medium text-success">
              ✓ 展開済み
              {data.expandedAt ? `（${fmtWhen(data.expandedAt) ?? ''}）` : ''}
            </span>
            {variant !== 'step' && (
              <button
                type="button"
                onClick={() => openConfirm({ kind: 'month', again: true })}
                disabled={blocked}
                className="text-xs text-text-muted underline hover:text-error disabled:opacity-50"
              >
                月全体をもう一度展開
              </button>
            )}
          </>
        ) : variant !== 'trouble' ? (
          <>
            <Button
              size="sm"
              onClick={() => openConfirm({ kind: 'month', again: Boolean(data?.interrupted) })}
              disabled={blocked}
            >
              ⇧ この月を展開する
            </Button>
            <span className="text-xs text-text-muted">かかる時間の目安：15〜20 分</span>
          </>
        ) : (
          <span className="text-sm text-text-muted">
            この月はまだ展開していません。上の「月末の準備」の 1 で展開します。
          </span>
        )}
      </div>
      {data && !status.isError && !mainRunning && !data.expanded && data.interrupted && (
        <p
          className="rounded-md border border-warning bg-warning-bg px-3 py-2 text-sm text-warning-strong"
          data-testid="expand-interrupted"
        >
          この月は前に展開を始めて途中で止まっています。もう一度押すと上書きになることがあります
        </p>
      )}
      {data && !status.isError && data.notStarted && (
        <p
          className="rounded-md border border-border-default bg-bg-muted px-3 py-2 text-sm text-text-primary"
          data-testid="expand-not-started"
        >
          送っていません（カイポケには何も書いていません）
          {data.notStartedError ? `：${data.notStartedError}` : ''}
        </p>
      )}
      {fixedMonth === undefined && (
        <p className="text-xs text-text-muted">
          選べるのは来月から 3 か月先までです。いまの月と過ぎた月は展開しません。
        </p>
      )}

      {data && !status.isError && (
        <ExpandResult
          data={data}
          runningUserIds={runningUserIds}
          blocked={blocked}
          onOverwrite={(user) => openConfirm({ kind: 'user', user })}
        />
      )}

      <Dialog open={confirm !== null} onOpenChange={(o) => !o && setConfirm(null)}>
        <DialogContent className="max-w-2xl gap-4 text-sm">
          <DialogHeader>
            <DialogTitle>
              {confirm?.kind === 'user'
                ? `${confirm.user.name} 様だけ上書きして展開しますか？`
                : `${monthLabel(month)}を展開しますか？`}
            </DialogTitle>
            <DialogDescription asChild>
              <div className="space-y-2 text-sm text-text-secondary">
                <p className="font-medium text-error">
                  展開には試しの段がありません。押すとすぐカイポケに書きます。
                </p>
                <p>
                  対象の月：
                  <span className="font-medium text-text-primary">{monthLabel(month)}</span>
                </p>
                {confirm?.kind === 'user' ? (
                  <p>
                    この方の{monthLabel(month)}
                    の予定を、週間パターンで置き換えます。カイポケで手で足した予定や、らく助から送った変更も消えます。
                  </p>
                ) : (
                  <>
                    <p>
                      カイポケの週間パターンから、この月の予定を作ります。この月の予定がもうある方は飛ばし、終わった後に一覧でお知らせします（直接の送信のとき）。
                    </p>
                    <p className="text-warning-strong">
                      ロボットで動いているときは、予定がある方も上書きします。
                      {confirm?.kind === 'month' && confirm.again
                        ? data?.expanded
                          ? 'この月はもう展開しています。手で入れた予定や送った変更が消えることがあります。'
                          : 'この月は前に展開を始めて途中で止まっています。もう一度押すと上書きになることがあります。'
                        : ''}
                    </p>
                    <p className="text-text-muted">
                      かかる時間の目安：直接の送信で 1 名 6 秒ほど、ロボットで 1 名 40 秒ほど。
                    </p>
                    <label className="flex items-center gap-2 rounded-md border border-error bg-error-bg px-3 py-2 text-base font-bold text-text-primary">
                      <input
                        type="checkbox"
                        checked={monthChecked}
                        onChange={(e) => setMonthChecked(e.target.checked)}
                        data-testid="expand-confirm-month-check"
                      />
                      {monthLabel(month)}を展開します（元に戻せません）
                    </label>
                  </>
                )}
              </div>
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)}>
              やめる
            </Button>
            <Button
              variant="destructive"
              disabled={expand.isPending || (confirm?.kind === 'month' && !monthChecked)}
              onClick={() => void start()}
            >
              {confirm?.kind === 'user' ? '上書きして展開する' : '展開する'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function ExpandResult({
  data,
  runningUserIds,
  blocked,
  onOverwrite,
}: {
  data: ExpandStatus;
  runningUserIds: Set<string>;
  blocked: boolean;
  onOverwrite: (user: ExpandUser) => void;
}) {
  const users = data.users ?? [];
  const counts = data.counts ?? null;
  const groups = groupExpandUsers(users);

  const failed = data.jobStatus === 'failed' && (
    <p className="rounded-md border border-error bg-error-bg px-3 py-2 text-sm text-error">
      展開が止まりました：{data.error || '理由が分かりません'}。
      {counts
        ? '済んだ方は下に出しています。'
        : 'カイポケの画面で、どこまで書けたかを確かめてください。'}
    </p>
  );
  // 途中で止まっても、済んだ方の結果があれば続けて出す。
  if (failed && !counts) return failed;
  if (!counts && !data.resultUnknown) return null;

  return (
    <div className="space-y-3 rounded-md border border-border-default bg-bg-muted p-3">
      {failed}
      <p className="text-sm font-semibold text-text-primary">
        {data.jobStatus === 'running' || data.jobStatus === 'pending' ? '前の結果' : '展開の結果'}
        {data.engine === 'rpa' && (
          <span className="ml-2 text-xs font-normal text-text-muted">（ロボットで展開）</span>
        )}
        {data.engine === 'http' && (
          <span className="ml-2 text-xs font-normal text-text-muted">（直接の送信で展開）</span>
        )}
      </p>
      {data.resultUnknown && !counts && (
        <p className="text-sm text-warning-strong">
          結果を受け取れませんでした。カイポケの予定の画面で、この月の予定ができているかを確かめてください。
        </p>
      )}
      {counts && (
        <div className="flex flex-wrap gap-1.5" data-testid="expand-counts">
          {EXPAND_STATUS_LABELS.map(([key, label]) => (
            <span
              key={key}
              className="inline-flex items-center gap-1 rounded bg-bg-base px-2 py-1 text-sm"
            >
              {label}
              <span className="font-mono font-bold tabular-nums">{counts[key] ?? 0}</span>
            </span>
          ))}
        </div>
      )}
      {data.stopped && (
        <p className="text-sm text-warning-strong">
          途中で止まりました。「送っていない」の方は、もう一度展開すると送ります。
        </p>
      )}
      {groups.map((g) => (
        <section key={g.status} className="space-y-1">
          <h4 className="text-sm font-semibold text-text-primary">
            {g.label}（{g.users.length} 名）
          </h4>
          <ul className="divide-y divide-border-default rounded border border-border-default bg-bg-base">
            {g.users.map((u, i) => {
              const uid = u.userId ?? '';
              const overwriting = uid !== '' && runningUserIds.has(uid);
              return (
                <li
                  key={`${uid || u.name}-${i}`}
                  className="flex flex-wrap items-center gap-2 px-3 py-1.5 text-sm"
                  data-testid={`expand-user-${g.status}`}
                >
                  <span className="min-w-[8rem] font-medium">{u.name || '（名前なし）'} 様</span>
                  <span className="flex-1 text-text-secondary" title={u.message ?? undefined}>
                    {expandReasonText(u)}
                  </span>
                  {canOverwriteOne(u) &&
                    (overwriting ? (
                      <span className="text-xs text-brand-primary">上書きしています…</span>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={blocked}
                        onClick={() => onOverwrite(u)}
                      >
                        上書きして展開
                      </Button>
                    ))}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}
