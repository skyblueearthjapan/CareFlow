'use client';

/**
 * SendEventsToKaipokeDialog — イベントをカイポケへ送る (Phase 3)。
 *
 * 正典 = docs/plans/kaipoke-event-two-way-design.md §3-①。
 * 職員スケジュールタブのツールバーから開く。当該週の manual イベントを
 * プレビュー → 選択 → RPA でカイポケの職員スケジュールへ登録する。
 * 送信成功行は BE で kaipoke 系へ昇格し、以後は取込と二重化しない。
 *
 * 「カイポケから消す」の段 (docs/plans/kaipoke-event-delete-design-2026-12-06.md §3-3):
 * らく助で消したカイポケ由来のイベント (控え) を出し、人が選んで送る (1 回 3 件まで)。
 * 過ぎた日も送れる (PO 12/6)。過ぎた日の行には「過ぎた日の予定です」と添える。
 * 送っている途中の控えは選べない (BE が理由を返す)。取りやめもここで行う。
 * 削除の結果が返らない (RPA が削除に対応する前) ときは、消せていない扱いで控えが残る。
 * 連携の画面で月をまとめて送っている間は、送るボタンを押せない (renkei-page-redesign §15-5)。
 */
import * as React from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { toast } from '@/components/ui/sonner';
import {
  useEventsOutboundPreview,
  useSendEventsOutbound,
  useWithdrawKaipokeDelete,
} from '@/lib/queries/integrations';
import { useMonthSend } from '@/lib/queries/monthSend';
import type {
  EventsOutboundDelete,
  EventsOutboundItem,
  EventsOutboundStatus,
} from '@/lib/schemas/integration';

const WEEKDAYS_JP = ['日', '月', '火', '水', '木', '金', '土'] as const;

function fmtJp(iso: string): string {
  const d = new Date(iso + 'T00:00:00');
  return `${d.getMonth() + 1}/${d.getDate()}（${WEEKDAYS_JP[d.getDay()]}）`;
}

/** 取りやめるボタンの読み上げ名 (行ごとに分ける)。 */
function withdrawLabel(d: EventsOutboundDelete): string {
  return `${fmtJp(d.date)} ${d.title}（${d.staffName}）を取りやめる`;
}

/** 削除の結果 (outcome) → 画面の一言。理由は reasonLabel を後ろに添える。 */
const DELETE_OUTCOME_LABEL: Record<string, string> = {
  deleted: 'カイポケから消しました',
  already_gone: 'カイポケにもう無かったため、済みにしました',
  failed: '消せませんでした',
  not_returned: 'まだ消せていません',
};

interface SendEventsToKaipokeDialogProps {
  open: boolean;
  onClose: () => void;
  /** 対象週の月曜 (YYYY-MM-DD)。 */
  weekStartIso: string;
}

export function SendEventsToKaipokeDialog({
  open,
  onClose,
  weekStartIso,
}: SendEventsToKaipokeDialogProps) {
  const preview = useEventsOutboundPreview();
  const send = useSendEventsOutbound();
  const withdraw = useWithdrawKaipokeDelete();
  const [items, setItems] = React.useState<EventsOutboundItem[] | null>(null);
  const [checked, setChecked] = React.useState<Set<string>>(new Set());
  const [deletes, setDeletes] = React.useState<EventsOutboundDelete[]>([]);
  // 消す行は人が選ぶ (初めは選ばない・PO 12/6 Q5)。
  const [checkedDeletes, setCheckedDeletes] = React.useState<Set<string>>(new Set());
  const [maxDeletes, setMaxDeletes] = React.useState(3);
  const [done, setDone] = React.useState<
    (EventsOutboundStatus & { deleteSkippedRunning?: number }) | null
  >(null);
  // 連携の画面で月をまとめて送っている間は送らせない (BE も 409)。聞くのは窓を開いている間だけ。
  // active は聞いた月に限らず「いま動いている 1 回」(どの月でも 1 本だけ・BE の active_run) なので、
  // 月をまたぐ週でも週の初めの月で聞けば翌月の分も見える。月は比べない。
  const monthSending =
    useMonthSend(open ? weekStartIso.slice(0, 7) : null).data?.active?.state === 'running';

  // 開くたびにプレビューを取り直す (盤面の最新 manual イベントを反映)
  React.useEffect(() => {
    if (!open) return;
    setItems(null);
    setDone(null);
    setChecked(new Set());
    setDeletes([]);
    setCheckedDeletes(new Set());
    preview
      .mutateAsync({ weekStart: weekStartIso })
      .then((p) => {
        setItems(p.items);
        setChecked(new Set(p.items.filter((i) => i.sendable).map((i) => i.eventId)));
        setDeletes(p.deletes ?? []);
        setMaxDeletes(p.maxDeletesPerSend ?? 3);
      })
      .catch(() => setItems([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, weekStartIso]);

  const sendable = (items ?? []).filter((i) => i.sendable);
  const unsendable = (items ?? []).filter((i) => !i.sendable);
  const selectedCount = sendable.filter((i) => checked.has(i.eventId)).length;
  const sendableDeletes = deletes.filter((d) => d.sendable);
  const unsendableDeletes = deletes.filter((d) => !d.sendable);
  const selectedDeleteIds = sendableDeletes
    .filter((d) => checkedDeletes.has(d.deleteId))
    .map((d) => d.deleteId);
  const selectedDeleteCount = selectedDeleteIds.length;
  const totalSelected = selectedCount + selectedDeleteCount;
  const deleteLimitReached = selectedDeleteCount >= maxDeletes;

  const toggleDelete = (id: string) => {
    setCheckedDeletes((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else if (next.size < maxDeletes) next.add(id);
      return next;
    });
  };

  async function handleWithdraw(row: EventsOutboundDelete) {
    if (withdraw.isPending || send.isPending) return;
    try {
      await withdraw.mutateAsync(row.deleteId);
      setDeletes((prev) => prev.filter((d) => d.deleteId !== row.deleteId));
      setCheckedDeletes((prev) => {
        const next = new Set(prev);
        next.delete(row.deleteId);
        return next;
      });
      toast.success('カイポケから消すのを取りやめました', {
        description: '次にカイポケから取り込むと、このイベントはらく助に戻ります。',
      });
    } catch (e) {
      toast.error('取りやめられませんでした', {
        description: e instanceof Error ? e.message : String(e),
      });
    }
  }

  const toggle = (id: string) => {
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  async function handleSend() {
    if (totalSelected === 0 || send.isPending || monthSending) return;
    try {
      const res = await send.mutateAsync({
        weekStart: weekStartIso,
        eventIds: sendable.filter((i) => checked.has(i.eventId)).map((i) => i.eventId),
        ...(selectedDeleteCount > 0 ? { deleteIds: selectedDeleteIds } : {}),
      });
      setDone(res);
      const s = (res.summary ?? {}) as Record<string, number>;
      const parts = [`登録 ${s.promoted ?? 0}`, `既存と統合 ${s.deduped ?? 0}`];
      if (selectedDeleteCount > 0) {
        parts.push(`消した ${(s.deleted ?? 0) + (s.already_gone ?? 0)}`);
      }
      const okMsg = `カイポケへ送信しました — ${parts.join(' / ')}`;
      const notDone = (s.failed ?? 0) + (s.delete_failed ?? 0) + (s.delete_not_returned ?? 0);
      if (res.error) {
        // 送っている途中で止まった (カイポケの確認画面など)。済んだ分は下の結果に出る。
        toast.warning(`${okMsg} / 途中で止まりました`, { description: res.error });
      } else if (notDone > 0) {
        toast.warning(`${okMsg} / できなかった ${notDone} 件（下の結果をご確認ください）`);
      } else {
        toast.success(okMsg);
      }
    } catch (e) {
      toast.error('カイポケへの送信に失敗しました', {
        description: e instanceof Error ? e.message : String(e),
      });
    }
  }

  const summary = (done?.summary ?? null) as Record<string, number> | null;
  const deleteById = new Map(deletes.map((d) => [d.deleteId, d]));
  const deleteResults = done?.deleteResults ?? [];
  const deleteSkippedRunning = done?.deleteSkippedRunning ?? 0;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && send.isPending) return; // 送信中は閉じない
        if (!next) onClose();
      }}
    >
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>イベントをカイポケへ送る</DialogTitle>
          <DialogDescription>
            この週のらく助のイベント（手動登録分）を、カイポケの職員スケジュール
            （個別業務）へ登録します。カイポケ側に同じ予定が既にある場合は
            自動でスキップして統合します。
          </DialogDescription>
        </DialogHeader>

        {items === null && (
          <div className="space-y-2">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
          </div>
        )}

        {items !== null && !done && (
          <div className="space-y-3">
            {sendable.length === 0 && deletes.length === 0 && (
              <p className="text-sm text-text-muted">
                この週に送信できるイベントはありません（カイポケ由来・送信済みのイベントは
                対象外です）。
              </p>
            )}
            {sendable.length > 0 && (
              <ul className="max-h-64 space-y-1.5 overflow-y-auto pr-1">
                {sendable.map((i) => (
                  <li key={i.eventId} className="flex items-center gap-2 text-sm">
                    <Checkbox
                      id={`send-ev-${i.eventId}`}
                      checked={checked.has(i.eventId)}
                      onCheckedChange={() => toggle(i.eventId)}
                      disabled={send.isPending}
                    />
                    <label
                      htmlFor={`send-ev-${i.eventId}`}
                      className="min-w-0 flex-1 cursor-pointer truncate"
                    >
                      <span className="tnum mr-1 text-text-muted">
                        {fmtJp(i.date)} {i.isMemo ? '📝' : `${i.start}〜${i.end}`}
                      </span>
                      <span className="font-medium text-text-primary">{i.title}</span>
                      <span className="ml-1 text-xs text-text-muted">（{i.staffName}）</span>
                    </label>
                  </li>
                ))}
              </ul>
            )}
            {unsendable.length > 0 && (
              <div className="rounded-md border border-border-default bg-bg-muted/40 p-2">
                <p className="mb-1 text-xs font-medium text-text-secondary">
                  送信できないイベント（{unsendable.length}）
                </p>
                <ul className="space-y-0.5">
                  {unsendable.map((i) => (
                    <li key={i.eventId} className="truncate text-xs text-text-muted">
                      {fmtJp(i.date)} {i.title}（{i.staffName}）— {i.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {deletes.length > 0 && (
              <section
                className="space-y-1.5 rounded-md border border-border-default p-2"
                data-testid="send-events-deletes"
              >
                <p className="text-sm font-medium text-text-primary">
                  カイポケから消す（{deletes.length}）
                </p>
                <p className="text-xs text-text-muted">
                  らく助で消したカイポケのイベントです。選んだものだけカイポケから消します（1 回{' '}
                  {maxDeletes} 件まで。多いときは何回かに分けて送ってください）。
                </p>
                {sendableDeletes.length > 0 && (
                  <ul className="max-h-48 space-y-1.5 overflow-y-auto pr-1">
                    {sendableDeletes.map((d) => {
                      const isChecked = checkedDeletes.has(d.deleteId);
                      return (
                        <li key={d.deleteId} className="text-sm">
                          <div className="flex items-center gap-2">
                            <Checkbox
                              id={`send-del-${d.deleteId}`}
                              checked={isChecked}
                              onCheckedChange={() => toggleDelete(d.deleteId)}
                              disabled={send.isPending || (!isChecked && deleteLimitReached)}
                            />
                            <label
                              htmlFor={`send-del-${d.deleteId}`}
                              className="min-w-0 flex-1 cursor-pointer truncate"
                            >
                              <span className="tnum mr-1 text-text-muted">
                                {fmtJp(d.date)} {d.start}〜{d.end}
                              </span>
                              <span className="font-medium text-text-primary">{d.title}</span>
                              <span className="ml-1 text-xs text-text-muted">
                                （{d.staffName}）
                              </span>
                            </label>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              aria-label={withdrawLabel(d)}
                              onClick={() => void handleWithdraw(d)}
                              disabled={send.isPending || withdraw.isPending}
                            >
                              取りやめる
                            </Button>
                          </div>
                          {d.note && <p className="ml-6 text-xs text-text-muted">{d.note}</p>}
                          {d.lastReasonLabel && (
                            <p className="ml-6 text-xs text-warning-strong">
                              前に送ったとき: {d.lastReasonLabel}
                            </p>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
                {unsendableDeletes.length > 0 && (
                  <ul className="space-y-1">
                    {unsendableDeletes.map((d) => (
                      <li
                        key={d.deleteId}
                        className="flex items-center gap-2 text-xs text-text-muted"
                      >
                        <span className="min-w-0 flex-1 truncate">
                          {fmtJp(d.date)} {d.start}〜{d.end} {d.title}（{d.staffName}）— {d.reason}
                        </span>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          aria-label={withdrawLabel(d)}
                          onClick={() => void handleWithdraw(d)}
                          disabled={send.isPending || withdraw.isPending}
                        >
                          取りやめる
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
                {deleteLimitReached && (
                  <p className="text-xs text-warning-strong" data-testid="send-events-delete-limit">
                    {maxDeletes} 件まで選べます。ほかは次の回に送ってください
                  </p>
                )}
                <p className="text-xs text-text-muted">
                  取りやめると、次にカイポケから取り込んだときにイベントがらく助に戻ります。
                </p>
              </section>
            )}
            {monthSending && !send.isPending && (
              <p
                className="rounded bg-warning-bg px-2 py-1 text-[13px] text-warning-strong"
                role="status"
                data-testid="send-events-month-sending"
              >
                いま連携の画面で、月の予定をまとめてカイポケへ送っています。終わってから送ってください。
              </p>
            )}
            {send.isPending && (
              <Alert>
                <AlertTitle>カイポケへ送っています…</AlertTitle>
                <AlertDescription>
                  1件あたり約40秒かかります（{totalSelected}件）。このまましばらくお待ちください。
                </AlertDescription>
              </Alert>
            )}
          </div>
        )}

        {done && summary && (
          <div className="space-y-2" data-testid="send-events-result">
            <p className="text-sm text-text-primary">
              送信結果: 登録 <b>{summary.promoted ?? 0}</b> / 既存と統合{' '}
              <b>{summary.deduped ?? 0}</b> / 失敗{' '}
              <b className={summary.failed ? 'text-error' : ''}>{summary.failed ?? 0}</b>
            </p>
            {(summary.failed ?? 0) > 0 && (
              <p className="text-xs text-text-muted">
                失敗したイベントはらく助側に残っています。もう一度「カイポケへ送る」を
                実行すると失敗分だけ再送されます。
              </p>
            )}
            {deleteResults.length > 0 && (
              <ul className="space-y-1" data-testid="send-events-delete-results">
                {deleteResults.map((r) => {
                  const row = deleteById.get(r.deleteId);
                  const ok = r.outcome === 'deleted' || r.outcome === 'already_gone';
                  return (
                    <li
                      key={r.deleteId}
                      className={`text-xs ${ok ? 'text-text-secondary' : 'text-warning-strong'}`}
                    >
                      {row ? `${fmtJp(row.date)} ${row.title}（${row.staffName}）: ` : ''}
                      {DELETE_OUTCOME_LABEL[r.outcome] ?? r.outcome}
                      {!ok && r.reasonLabel ? ` — ${r.reasonLabel}` : ''}
                    </li>
                  );
                })}
              </ul>
            )}
            {deleteResults.some((r) => r.outcome !== 'deleted' && r.outcome !== 'already_gone') && (
              <p className="text-xs text-text-muted">
                消せなかったイベントは、次に「カイポケへ送る」を開いたときにまた出ます。
              </p>
            )}
            {deleteSkippedRunning > 0 && (
              <p
                className="text-xs text-warning-strong"
                role="status"
                data-testid="send-events-delete-skipped-running"
              >
                消す予定 {deleteSkippedRunning}{' '}
                件は送っている途中のため、今回は送りませんでした。終わってから、もう一度送ってください。
              </p>
            )}
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={send.isPending}>
            {done ? '閉じる' : 'やめる'}
          </Button>
          {!done && (
            <Button
              type="button"
              onClick={() => void handleSend()}
              disabled={totalSelected === 0 || send.isPending || monthSending || items === null}
              data-testid="send-events-execute"
            >
              {send.isPending
                ? '送信中…'
                : selectedDeleteCount > 0
                  ? `カイポケへ送る（追加 ${selectedCount}件・消す ${selectedDeleteCount}件）`
                  : `カイポケへ送る（${selectedCount}件）`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
