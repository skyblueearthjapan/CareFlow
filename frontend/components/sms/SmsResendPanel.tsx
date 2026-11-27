'use client';

/**
 * お知らせの記録 — 届かなかった 1 通を［もう一度送る］(golive 設計 §3-2 B)。
 *
 * - 押すと、いまの送り先・いまの予定で作り直した中身をサーバーから受け取り (resend/preview)、
 *   送り先 (番号の末尾)・本文・通数・見込みの金額を見せてから送る。
 * - 送るときに渡すのは、見た中身の印 (tokens) と件数だけ。本文はサーバーが作り直す。
 *   二度押しの 2 回目は、サーバーが 409 で止める (2 通目は作らない)。こちらも送っているあいだは押せない。
 * - 送れないとき (後で送ったお知らせが届いている・送れる時間の外など) はサーバーの言葉を出す。
 */
import { useRef, useState } from 'react';
import { Loader2, RotateCw } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { ApiError } from '@/lib/api-client';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useResendPreview, useResendSmsMessage, useSmsStatus } from '@/lib/queries/sms';
import type { SmsResendPlan } from '@/lib/schemas/sms';

import { SendConfirmPanel } from './SendConfirmPanel';
import { SMS_SEND_UNKNOWN_MESSAGE } from './smsLabels';

export interface SmsResendPanelProps {
  messageId: string;
  /** 送り終えたとき (一覧を閉じるなど)。 */
  onDone?: () => void;
}

export function SmsResendPanel({ messageId, onDone }: SmsResendPanelProps) {
  const previewMut = useResendPreview();
  const sendMut = useResendSmsMessage();
  const status = useSmsStatus(true);
  const [plan, setPlan] = useState<SmsResendPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const sendingRef = useRef(false);

  const openPlan = async () => {
    setError(null);
    setDone(null);
    try {
      setPlan(await previewMut.mutateAsync(messageId));
    } catch (e) {
      setPlan(null);
      setError(apiErrorMessage(e, 'もう一度送る中身を作れませんでした'));
    }
  };

  const handleSend = async () => {
    const p = plan;
    if (!p || sendingRef.current) return;
    sendingRef.current = true;
    setError(null);
    try {
      const tokens: Record<string, string> = {};
      for (const it of p.items) for (const id of it.patient_ids) tokens[id] = it.token;
      const res = await sendMut.mutateAsync({
        messageId,
        body: { tokens, expected_count: p.totals.messages },
      });
      const msg = `もう一度送るお知らせ（${res.message_count} 件）を受け付けました`;
      setDone(msg);
      toast.success(msg);
      setPlan(null);
      onDone?.();
    } catch (e) {
      const msg =
        !(e instanceof ApiError) || e.status >= 500
          ? SMS_SEND_UNKNOWN_MESSAGE
          : apiErrorMessage(e, '送れませんでした');
      setError(msg);
      toast.error(msg);
      setPlan(null);
    } finally {
      sendingRef.current = false;
    }
  };

  return (
    <section className="space-y-2" data-testid="sms-resend">
      {!plan ? (
        <Button
          type="button"
          variant="outline"
          onClick={() => void openPlan()}
          disabled={previewMut.isPending || sendMut.isPending}
          data-testid="sms-resend-open"
        >
          {previewMut.isPending ? (
            <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
          ) : (
            <RotateCw className="mr-1 h-4 w-4" aria-hidden />
          )}
          もう一度送る
        </Button>
      ) : (
        <div className="space-y-2" data-testid="sms-resend-plan">
          <p className="text-sm text-text-secondary">
            いまの送り先と、いまの予定で作り直しました。中身を確かめてください。
          </p>
          {plan.items.map((it) => (
            <div
              key={it.patient_ids.join(',')}
              className="rounded border border-border-default p-2 text-sm"
            >
              <p className="font-bold text-text-primary">{it.patient_name} 様</p>
              <p className="text-text-secondary">
                送り先:{' '}
                {it.destinations
                  .map((d) => `${d.relation_label}（末尾 ${d.phone_last4}）`)
                  .join('、')}
              </p>
              <pre
                className="mt-1 whitespace-pre-wrap break-words rounded border border-border-default bg-bg-muted/50 p-2 font-mono text-sm leading-relaxed text-text-primary"
                data-testid="sms-resend-body"
              >
                {it.body}
              </pre>
            </div>
          ))}
          {!plan.within_send_hours ? (
            <p className="text-sm text-amber-900" data-testid="sms-resend-hours">
              お知らせを送れるのは {plan.send_hours}（日本時間）です
            </p>
          ) : null}
          <SendConfirmPanel
            people={plan.totals.people}
            messages={plan.totals.messages}
            segments={plan.totals.segments}
            yen={plan.totals.yen}
            pending={sendMut.isPending}
            blocked={!plan.within_send_hours}
            status={status.data}
            onConfirm={() => void handleSend()}
            onBack={() => setPlan(null)}
            testId="sms-resend-confirm"
          />
        </div>
      )}
      {error ? (
        <p role="alert" className="text-sm text-red-700" data-testid="sms-resend-error">
          {error}
        </p>
      ) : null}
      {done ? (
        <p role="status" className="text-sm text-emerald-900" data-testid="sms-resend-done">
          {done}
        </p>
      ) : null}
    </section>
  );
}
