'use client';

/**
 * DailySyncPanel — 今日の同期の確かめの一覧 (見るだけ・段階 1)。
 * 設計: docs/plans/kaipoke-daily-sync-design-2026-12-05.md §3-2・§3-3。
 *
 * 範囲を選んで［カイポケを読む］→ 進み具合 → 一覧 (送る／取り込む・向きを選ぶ・人が見る・
 * 退出待ち・触れない)。行の印と向きは BE に残す (PATCH・今日の同期の表だけ)。
 * ［取り込む］［送る］はまだ押せない (次の段で使えるようになる)。
 *
 * 文字の大きさ・行の高さは add-visit-anywhere-design §3-5 の基準 (本文 14px・補足 12px・
 * チェックの行は 32px 以上でラベル全体を押せる)。
 */
import * as React from 'react';
import { toast } from 'sonner';

import { KaipokeBlockedNote, useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useQueryClient } from '@tanstack/react-query';

import {
  dailySyncReadSlot,
  rememberDailySyncRead,
  reusableDailySyncRead,
  useDailySyncRead,
  usePatchDailySyncItem,
  useStartDailySyncRead,
  type DailySyncItem,
  type DailySyncKind,
  type DailySyncRange,
} from '@/lib/queries/dailySync';
import { cn } from '@/lib/utils';

export const RANGE_OPTIONS: Record<
  DailySyncKind,
  ReadonlyArray<{ value: DailySyncRange; label: string }>
> = {
  plan_import: [
    { value: 'today', label: '今日' },
    { value: 'tomorrow', label: '明日' },
    { value: 'this_week', label: '今週' },
  ],
  plan_send: [
    { value: 'day', label: '日' },
    { value: 'week', label: '週' },
    { value: 'month', label: '月' },
  ],
  actual_send: [
    { value: 'day', label: '日' },
    { value: 'week', label: '週' },
    { value: 'month', label: '月' },
  ],
};

/** 押す (書く) ボタンの名前と、まだ押せない理由。 */
export const RUN_LABEL: Record<DailySyncKind, string> = {
  plan_import: '⇩ らく助へ取り込む',
  plan_send: '⇧ カイポケへ送る',
  actual_send: '⇧ 実績をカイポケへ送る',
};
export const NOT_YET_NOTE: Record<DailySyncKind, string> = {
  plan_import: '取り込むのは次の段で使えるようになります',
  plan_send: '送るのは次の段で使えるようになります',
  actual_send: '送るのは次の段で使えるようになります',
};

interface GroupDef {
  key: string;
  title: string;
  note: string;
  lists: readonly string[];
}

/** 一覧のまとまり (上から順に出す)。 */
export function groupsFor(kind: DailySyncKind): GroupDef[] {
  const main: GroupDef =
    kind === 'plan_import'
      ? {
          key: 'main',
          title: '取り込む（カイポケで変わった予定）',
          note: '印の付いた行を、らく助へ取り込みます。',
          lists: ['plan_in', 'event'],
        }
      : kind === 'plan_send'
        ? {
            key: 'main',
            title: '送る（らく助で変えて、まだ送っていない予定）',
            note: '今日と過去の日は送れません。灰色の行はカイポケで手で合わせてください。',
            lists: ['plan_out', 'event'],
          }
        : {
            key: 'main',
            title: '送る（カイポケの実績と違う行）',
            note: 'らく助の QR の実績を正として送ります。',
            lists: ['actual_out'],
          };
  const out: GroupDef[] = [main];
  if (kind === 'plan_import') {
    out.push({
      key: 'direction',
      title: '向きを選ぶ（両方で変わった・向き不明）',
      note: '両方で変わった行はカイポケを正にします。向き不明の行は、向きを選ぶまで書きません。',
      lists: ['conflict', 'unknown'],
    });
  }
  out.push({
    key: 'review',
    title: '人が見る',
    note: '自動では書きません。理由を見て、らく助かカイポケで合わせてください。',
    lists: ['review'],
  });
  if (kind === 'actual_send') {
    out.push({
      key: 'exit_wait',
      title: '退出待ち',
      note: '退出の QR を 7 日待っています。',
      lists: ['exit_wait'],
    });
  }
  out.push({
    key: 'untouchable',
    title: '触れない（打刻済み・始まった予定）',
    note: '印は付けられません。',
    lists: ['untouchable'],
  });
  return out;
}

const LOCKED_LISTS = new Set(['untouchable', 'review', 'exit_wait']);
const DIRECTION_LISTS = new Set(['conflict', 'unknown']);

/** 印を付けられる行か。 */
export function canCheck(item: DailySyncItem): boolean {
  if (LOCKED_LISTS.has(item.list_kind)) return false;
  if (item.reason === 'not_sendable') return false;
  return item.direction !== null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function str(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function fmtDate(iso: string | null): string {
  if (!iso) return '';
  const [, m, d] = iso.split('-');
  const wd = '日月火水木金土'[new Date(`${iso}T00:00:00`).getDay()];
  return `${Number(m)}/${Number(d)}（${wd}）`;
}

interface Side {
  label: string;
  text: string;
}

/** 行の「誰の」と、前 → 後の姿。 */
export function describeItem(item: DailySyncItem): { who: string; sides: Side[] } {
  const before = asRecord(item.before);
  const after = asRecord(item.after);
  if (item.target_type === 'actual') {
    const who = str(after?.patient);
    const sides: Side[] = [];
    if (before)
      sides.push({ label: 'カイポケの今', text: `${str(before.start)}〜${str(before.end)}` });
    else sides.push({ label: 'カイポケの今', text: 'ありません' });
    if (after?.new_start || after?.new_end) {
      sides.push({ label: '送る値', text: `${str(after?.new_start)}〜${str(after?.new_end)}` });
    }
    const arrival = str(after?.arrival);
    if (arrival) {
      sides.push({ label: 'QR', text: `${arrival}〜${str(after?.departure) || '（退出なし）'}` });
    }
    const over = asRecord(item.overwritten);
    if (over) sides.push({ label: '手直し', text: `${str(over.start)}〜${str(over.end)}` });
    return { who, sides };
  }
  const local = asRecord(after?.local);
  const kp = asRecord(after?.kaipoke);
  const baseLocal = asRecord(before?.local);
  const baseKp = asRecord(before?.kaipoke);
  const who =
    str(local?.patient) ||
    str(kp?.['利用者']) ||
    str(baseLocal?.patient) ||
    str(baseKp?.['利用者']);
  const kpText = (row: Record<string, unknown> | null) =>
    row
      ? `${str(row['開始時間'])}〜${str(row['終了時間'])} ${str(row['職員名１'])}`.trim()
      : 'ありません';
  const localText = (row: Record<string, unknown> | null) => {
    if (!row) return 'ありません';
    const staff = Array.isArray(row.staff) ? (row.staff as unknown[]).map(str).join('・') : '';
    return `${str(row.start)}〜${str(row.end)} ${staff}`.trim();
  };
  const sides: Side[] = [];
  if (before)
    sides.push({ label: '前（基準）', text: baseLocal ? localText(baseLocal) : kpText(baseKp) });
  sides.push({ label: 'カイポケの今', text: kpText(kp) });
  sides.push({ label: 'らく助の今', text: localText(local) });
  return { who, sides };
}

export interface DailySyncPanelProps {
  kind: DailySyncKind;
  officeId: string;
  /** 開いたときに読む (スケジュールの窓)。実績のタブは押してから読む。 */
  autoRead?: boolean;
}

export function DailySyncPanel({ kind, officeId, autoRead = false }: DailySyncPanelProps) {
  const ranges = RANGE_OPTIONS[kind];
  const [range, setRange] = React.useState<DailySyncRange>(ranges[0]?.value ?? 'day');
  const [anchor, setAnchor] = React.useState('');
  const [jobId, setJobId] = React.useState<string | null>(null);
  const [evening, setEvening] = React.useState<string | null>(null);
  const blocked = useKaipokeBlocked();
  const start = useStartDailySyncRead();
  const view = useDailySyncRead(kind, jobId);
  const patch = usePatchDailySyncItem(kind, jobId);

  const qc = useQueryClient();
  const date = kind === 'plan_import' ? undefined : anchor || undefined;
  const slot = dailySyncReadSlot(kind, officeId, range, date);

  const read = React.useCallback(() => {
    start.mutate(
      { kind, officeId, range, date },
      {
        onSuccess: (res) => {
          rememberDailySyncRead(slot, res.job_id, res.evening_warning);
          setJobId(res.job_id);
          setEvening(res.evening_warning);
        },
      },
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- start は毎回同じ口
  }, [kind, officeId, range, date, slot]);

  // 開いたら読む (設計: ⇧ は開くたびに読み直す)。ただし同じ流れ・拠点・範囲の読みが
  // まだ動いている・読み終えて 60 秒以内なら、それを使い回す (開き直しで二重に読まない)。
  const autoStarted = React.useRef(false);
  React.useEffect(() => {
    if (!autoRead || autoStarted.current) return;
    autoStarted.current = true;
    const recent = reusableDailySyncRead(qc, kind, slot);
    if (recent) {
      setJobId(recent.jobId);
      setEvening(recent.evening);
      return;
    }
    if (!blocked) read(); // 止まっている間はカイポケを読みに行かない
  }, [autoRead, read, qc, kind, slot, blocked]);

  const data = view.data;
  // 一覧を読めなかった (404・500・つながらない) ときは回し続けず、理由と［もう一度読む］を出す。
  const viewFailed = !!jobId && view.isError;
  const reading =
    start.isPending ||
    (!!jobId &&
      !viewFailed &&
      (!data || data.run.status === 'reading' || data.job.status === 'running'));
  const ready = data?.run.status === 'ready';
  const failed = data?.run.status === 'failed';

  const onPatch = (
    item: DailySyncItem,
    body: { checked?: boolean; direction?: 'in' | 'out' | 'none' },
  ) => {
    patch.mutate(
      { itemId: item.id, ...body },
      { onError: (e) => toast.error(apiErrorMessage(e, '印を残せませんでした')) },
    );
  };

  const items = data?.items ?? [];
  const checkedCount = items.filter((i) => i.checked).length;
  const pendingImport = Number(data?.run.notes?.pending_import_count ?? 0);
  const notStarted = (data?.run.notes?.not_started_months as string[] | undefined) ?? [];
  const actualNotStarted = data?.run.notes?.actual_not_started === true;

  return (
    <div className="flex flex-col gap-4 text-sm" data-testid={`daily-sync-panel-${kind}`}>
      {/* 範囲 */}
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-base font-bold">範囲</span>
        <div role="radiogroup" aria-label="範囲" className="inline-flex gap-1.5">
          {ranges.map((r) => (
            <label
              key={r.value}
              className={cn(
                'flex h-9 cursor-pointer items-center gap-1.5 rounded-md border px-3',
                range === r.value
                  ? 'border-brand-primary bg-brand-primary/10 font-bold text-brand-primary-hover'
                  : 'border-border-default',
              )}
            >
              <input
                type="radio"
                name={`daily-sync-range-${kind}`}
                className="h-4 w-4"
                value={r.value}
                checked={range === r.value}
                onChange={() => setRange(r.value)}
              />
              {r.label}
            </label>
          ))}
        </div>
        {kind !== 'plan_import' ? (
          <label className="flex items-center gap-2">
            <span>基準の日</span>
            <input
              type="date"
              aria-label="基準の日"
              className="h-9 rounded-md border border-border-default px-2 text-sm"
              value={anchor}
              onChange={(e) => setAnchor(e.target.value)}
            />
            <span className="text-xs text-text-secondary">
              {kind === 'plan_send' ? '空なら今日' : '空なら前の日'}
            </span>
          </label>
        ) : null}
        <Button type="button" onClick={read} disabled={reading || blocked}>
          {jobId ? 'カイポケを読み直す' : 'カイポケを読む'}
        </Button>
      </div>
      <KaipokeBlockedNote />
      {evening ? <p className="text-xs text-warning">{evening}</p> : null}

      {start.isError ? (
        <p role="alert" className="text-error">
          {apiErrorMessage(start.error, 'カイポケを読めませんでした')}
        </p>
      ) : null}

      {reading ? (
        <p aria-live="polite" className="text-text-secondary">
          カイポケを読んでいます
          {data?.job.total ? `（${data.job.done ?? 0} / ${data.job.total}）` : ''}…
        </p>
      ) : null}

      {viewFailed ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-error">
          <span>{apiErrorMessage(view.error, '一覧を読めませんでした')}</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={view.isFetching}
            onClick={() => void view.refetch()}
          >
            もう一度読む
          </Button>
        </div>
      ) : null}

      {failed ? (
        <p role="alert" className="text-error">
          {data?.run.stop_reason_label ?? data?.job.error ?? '一覧を作れませんでした'}
        </p>
      ) : null}

      {ready && data ? (
        <>
          <div className="flex flex-wrap items-center gap-2" aria-label="件数">
            <span className="font-bold">
              {data.run.range
                ? `${fmtDate(data.run.range.start)}〜${fmtDate(data.run.range.end)}`
                : ''}
            </span>
            <Badge variant="secondary">全部 {data.run.counts.total ?? items.length} 件</Badge>
            <Badge variant="info">印あり {checkedCount} 件</Badge>
            {data.run.read_at ? (
              <span className="text-xs text-text-secondary">
                {new Date(data.run.read_at).toLocaleTimeString('ja-JP', {
                  hour: '2-digit',
                  minute: '2-digit',
                })}{' '}
                に読みました
              </span>
            ) : null}
          </div>
          {notStarted.length > 0 ? (
            <p className="text-warning">
              {notStarted.join('・')}{' '}
              はまだ同期を始めていないので出していません（連携の画面の［この月の同期を始める］）。
            </p>
          ) : null}
          {actualNotStarted ? (
            <p className="text-warning">
              実績の同期をまだ始めていません（連携の画面の［実績の同期を始める］）。
            </p>
          ) : null}
          {kind === 'plan_send' && pendingImport > 0 ? (
            <p className="text-warning">
              カイポケで変わった予定が {pendingImport} 件あります。先に取り込んでください。
            </p>
          ) : null}
          {items.length === 0 ? (
            <p className="text-text-secondary">違いはありません。そろっています。</p>
          ) : (
            groupsFor(kind).map((g) => {
              const rows = items.filter((i) => g.lists.includes(i.list_kind));
              if (rows.length === 0) return null;
              return (
                <section key={g.key} aria-label={g.title} className="flex flex-col gap-1.5">
                  <h3 className="text-base font-bold">
                    {g.title}
                    <span className="ml-2 text-sm font-normal text-text-secondary">
                      {rows.length} 件
                    </span>
                  </h3>
                  <p className="text-xs text-text-secondary">{g.note}</p>
                  <ul className="flex flex-col divide-y divide-border-default rounded-md border border-border-default">
                    {rows.map((item) => (
                      <ItemRow
                        key={item.id}
                        item={item}
                        busy={patch.isPending}
                        onPatch={(body) => onPatch(item, body)}
                      />
                    ))}
                  </ul>
                </section>
              );
            })
          )}
        </>
      ) : null}

      <div className="flex flex-wrap items-center justify-end gap-3 border-t border-border-default pt-3">
        <span className="text-xs text-text-secondary">{NOT_YET_NOTE[kind]}</span>
        <Button type="button" disabled title={NOT_YET_NOTE[kind]}>
          {RUN_LABEL[kind]}
        </Button>
      </div>
    </div>
  );
}

function ItemRow({
  item,
  busy,
  onPatch,
}: {
  item: DailySyncItem;
  busy: boolean;
  onPatch: (body: { checked?: boolean; direction?: 'in' | 'out' | 'none' }) => void;
}) {
  const { who, sides } = describeItem(item);
  const checkable = canCheck(item);
  const grey = item.reason === 'not_sendable' || LOCKED_LISTS.has(item.list_kind);
  const id = `daily-sync-item-${item.id}`;
  return (
    <li
      className={cn('flex flex-col gap-1 px-3 py-2', grey && 'bg-bg-muted/60 text-text-secondary')}
    >
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={id} className="flex min-h-8 cursor-pointer items-center gap-2 py-1.5">
          <Checkbox
            id={id}
            className="h-4 w-4"
            checked={item.checked}
            disabled={!checkable || busy}
            onCheckedChange={(v) => onPatch({ checked: v === true })}
            aria-label={`${who || '行'}の印`}
          />
          <span className="font-bold">{fmtDate(item.target_date)}</span>
          <span className="font-bold">{who}</span>
        </label>
        {item.direction ? (
          <Badge variant="outline">{item.direction === 'in' ? '⇩ らく助へ' : '⇧ カイポケへ'}</Badge>
        ) : null}
        {item.skipped_yesterday ? <Badge variant="warning">昨日見送った</Badge> : null}
        {DIRECTION_LISTS.has(item.list_kind) ? (
          <div role="group" aria-label="向きを選ぶ" className="ml-auto inline-flex gap-1">
            {(
              [
                ['in', '⇩ カイポケを正'],
                ['out', '⇧ らく助を正'],
                ['none', '選ばない'],
              ] as const
            ).map(([dir, label]) => {
              const active = (item.direction ?? 'none') === dir;
              return (
                <Button
                  key={dir}
                  type="button"
                  size="sm"
                  variant={active ? 'default' : 'outline'}
                  aria-pressed={active}
                  disabled={busy}
                  onClick={() => onPatch({ direction: dir })}
                >
                  {label}
                </Button>
              );
            })}
          </div>
        ) : null}
      </div>
      <dl className="ml-6 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
        {sides.map((s) => (
          <React.Fragment key={s.label}>
            <dt className="text-text-secondary">{s.label}</dt>
            <dd>{s.text}</dd>
          </React.Fragment>
        ))}
      </dl>
      {item.reason_label ? (
        <p className="ml-6 text-xs text-text-secondary">理由：{item.reason_label}</p>
      ) : null}
    </li>
  );
}
