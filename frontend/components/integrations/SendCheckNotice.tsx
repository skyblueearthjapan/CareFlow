'use client';

/**
 * SendCheckNotice — カイポケへ送る前の確認 (週の送信・月の送信の、送信ボタンの上に出す)。
 * 設計: docs/plans/kaipoke-send-required-fields-design-2026-12-24.md §C。
 *
 * - blocked … 送れない予定。相手ごとに理由と件数、登録を開くリンク。
 * - notices … 送れるが、確かめてほしいこと。送信ボタンは止めない。
 * 両方とも空なら何も出さない。判定と文は BE が持つ。
 */
import Link from 'next/link';

import { useMonthStatus } from '@/lib/queries/monthSend';
import { sendCheckSchema, type SendCheckEntry } from '@/lib/schemas/sendCheck';

/** これより多い一覧は折りたたむ。 */
const FOLD_OVER = 5;

const EDIT_LINK: Record<
  SendCheckEntry['subject_type'],
  { path: string; label: string } | undefined
> = {
  staff: { path: 'staff', label: '職員の登録を開く' },
  patient: { path: 'patients', label: '患者の登録を開く' },
  office: { path: 'offices', label: '拠点の登録を開く' },
  visit: undefined,
};

/** カイポケの控えに出ていない職員・利用者 (見出しでまとめて伝える)。 */
const NOT_SEEN_CODES = new Set(['staff_not_seen_in_kaipoke', 'patient_not_seen_in_kaipoke']);

export function SendCheckNotice({
  check,
  blockedCount,
  scopeLabel,
}: {
  /** BE の send_check (旧 BE では無い)。 */
  check: unknown;
  /**
   * 送れない予定の数 (分かるときだけ)。1 つの予定が 2 つの理由に当てはまることがあり、
   * 理由ごとの件数の合計は予定の数にならない。
   */
  blockedCount?: number;
  /** どの範囲の予定か (例「1月の予定」)。 */
  scopeLabel?: string;
}) {
  const { blocked, notices } = sendCheckSchema.parse(check);
  if (blocked.length === 0 && notices.length === 0) return null;
  const n = blockedCount || (blocked.length === 1 ? (blocked[0]?.count ?? 0) : 0);
  const scope = scopeLabel ? `${scopeLabel}に、` : '';
  const notSeen = notices.filter((e) => NOT_SEEN_CODES.has(e.code));
  const others = notices.filter((e) => !NOT_SEEN_CODES.has(e.code));

  return (
    <div className="space-y-2" data-testid="send-check">
      {blocked.length > 0 ? (
        <Group
          testId="send-check-blocked"
          className="border-border-error bg-error-bg"
          title={
            n > 0 ? `${scope}送れない予定が ${n} 件あります` : `${scope}送れない予定があります`
          }
          lead="この予定だけ外して、残りは送れます。登録や時刻を合わせると送れるようになります。"
          entries={blocked}
        />
      ) : null}
      {notSeen.length > 0 ? (
        <Group
          testId="send-check-not-seen"
          className="border-border-warning bg-warning-bg"
          title={`${scopeLabel ? `${scopeLabel}：` : ''}カイポケに登録があるか確かめてください`}
          entries={notSeen}
        />
      ) : null}
      {others.length > 0 ? (
        <Group
          testId="send-check-notices"
          className="border-border-warning bg-warning-bg"
          title={`${scopeLabel ? `${scopeLabel}：` : ''}送る前に確かめてください`}
          entries={others}
        />
      ) : null}
    </div>
  );
}

/** 選んだ月の確認 (今月のようすと同じ問い合わせ)。月ごとの API しか無い画面で使う。 */
export function MonthSendCheck({ months }: { months: string[] }) {
  const status = useMonthStatus(months);
  return (
    <>
      {(status.data?.months ?? [])
        .filter((m) => months.includes(m.month))
        .map((m) => (
          <SendCheckNotice
            key={m.month}
            check={m.send_check}
            scopeLabel={`${Number(m.month.slice(5))}月の予定`}
          />
        ))}
    </>
  );
}

function Group({
  testId,
  className,
  title,
  lead,
  entries,
}: {
  testId: string;
  className: string;
  title: string;
  lead?: string;
  entries: SendCheckEntry[];
}) {
  const list = (
    <ul className="mt-1 space-y-1">
      {entries.map((e, i) => {
        // 職種が空の予定はカイポケの側で合わせるので、らく助の登録は開かない。
        const link = e.code === 'kaipoke_job_blank' ? undefined : EDIT_LINK[e.subject_type];
        return (
          <li
            key={`${e.code}-${e.subject_id ?? e.name}-${i}`}
            className="flex flex-wrap items-baseline gap-x-2 text-text-primary"
          >
            {/* 相手の名前と件数は、BE の文に入っている (例「山口さん：資格が未登録です（3 件）」)。 */}
            <span>{e.message}</span>
            {link && e.subject_id ? (
              <Link
                href={`/${link.path}/${e.subject_id}/edit`}
                className="text-brand-primary underline underline-offset-2"
              >
                {link.label}
              </Link>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
  return (
    <div className={`rounded-md border px-3 py-2 text-[13px] ${className}`} data-testid={testId}>
      <p className="font-bold text-text-primary">{title}</p>
      {lead ? <p className="text-[12px] text-text-secondary">{lead}</p> : null}
      {entries.length > FOLD_OVER ? (
        <details>
          <summary className="cursor-pointer text-text-secondary">
            一覧を見る（{entries.length} 行）
          </summary>
          {list}
        </details>
      ) : (
        list
      )}
    </div>
  );
}
