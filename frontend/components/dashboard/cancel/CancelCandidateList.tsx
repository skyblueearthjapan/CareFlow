/**
 * キャンセル見込みの一覧。1 行ずつ、管理者が「患者様の都合／事業所の都合／
 * キャンセルではない」を選ぶ。2 名訪問は数える職員を選べる (初めは 2 人とも)。
 * 一般は見るだけ (readOnly・staff-view-all-design-2026-12-20)。判定もメモも送らない。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4。
 */
'use client';

import * as React from 'react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Skeleton } from '@/components/ui/skeleton';
import { fmtClock, fmtDateTimeShort, fmtDayJp } from '@/lib/leave-sheet';
import {
  mountedCancelRows,
  useCancelCandidates,
  useDecideCancelCandidate,
} from '@/lib/queries/cancelRate';
import type { CancelCandidate, CancelDecision } from '@/lib/schemas/cancelRate';
import { cn } from '@/lib/utils';

export const CANCEL_FLAG_LABEL: Record<string, string> = {
  hospital_or_pause: '入院・休止の見込み',
  two_staff: '2 名訪問・確かめる',
  ambiguous_pairing: '組み合わせを確かめる',
  evidence_found: '判定の後に行った記録が見つかりました',
};

export const CANCEL_STATE_LABEL: Record<CancelCandidate['state'], string> = {
  provisional: '仮（QR で見た）',
  confirmed: '確定（カイポケの実績で確かめた）',
};

const DECISION_CHOICES: { key: CancelDecision | null; label: string }[] = [
  { key: 'patient', label: 'キャンセル（患者様の都合）' },
  { key: 'office', label: 'キャンセル（事業所の都合）' },
  { key: 'not_cancel', label: 'キャンセルではない' },
  { key: null, label: '未判定に戻す' },
];

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : '不明なエラー';
}

/** staff: 職員の id → 数えるか (変えた人だけ)。 */
type SaveInput = { decision?: CancelDecision | null; staff?: Record<string, boolean> };

/** 押してもメモの欄からフォーカスを外さない (Mac の Safari はボタンにフォーカスが移らず、
 * 先にメモだけの保存が始まって押した判定が届かないため)。判定とメモを一緒に送る。
 * 止めるのは同じ行の中にフォーカスがあるときだけ (別の行のメモは、外へ移って保存させる)。 */
function keepFocus(e: React.MouseEvent<HTMLElement>) {
  const row = e.currentTarget.closest('li');
  if (row && row.contains(document.activeElement)) e.preventDefault();
}

function CandidateRow({ item, readOnly }: { item: CancelCandidate; readOnly: boolean }) {
  // 同じ行の保存は順に送る (窓を閉じたときの保存が、送り中の保存を追い越さないため)。
  const decide = useDecideCancelCandidate(`cancel-candidate-${item.id}`);
  const isTwoStaff = item.flags.includes('two_staff');
  const savedNote = item.note ?? '';
  // 打ちかけのメモ。null の間は保存済みのメモを出す (保存中に打った文字を上書きしないため)。
  const [draft, setDraft] = React.useState<string | null>(null);
  const note = draft ?? savedNote;
  const noteChanged = note.trim() !== savedNote.trim();

  // 保存中に押された判定・チェック。保存が終わったら、そのときのメモと一緒に送る (押した分を捨てない)。
  // 押した判定・チェックは、保存中・待っている間もすぐ画面に出す。
  const [queued, setQueued] = React.useState<SaveInput | null>(null);
  const sending = decide.isPending ? decide.variables?.body : undefined;
  const decision =
    queued?.decision !== undefined ? queued.decision : sending ? sending.decision : item.decision;
  const isCounted = (s: CancelCandidate['staff'][number]) => {
    // 職員の id がない人は送る中身に入らないので、いまの値のまま見せる (保存中のちらつきを出さない)。
    if (!s.staff_id) return s.counted;
    const q = queued?.staff?.[s.staff_id];
    if (q !== undefined) return q;
    if (sending?.counted_staff_ids) return sending.counted_staff_ids.includes(s.staff_id);
    return s.counted;
  };
  const noneCounted = item.staff.every((s) => !isCounted(s));

  // 最後に送ったメモ (窓を閉じたときに、同じメモを 2 回送らないため)。保存できなければ null に戻す。
  const sentNote = React.useRef<string | null>(null);

  function save(next: SaveInput, base: CancelCandidate = item) {
    if (decide.isPending) {
      setQueued((q) => ({
        ...q,
        ...next,
        ...(next.staff ? { staff: { ...q?.staff, ...next.staff } } : {}),
      }));
      return;
    }
    const text = (draft ?? base.note ?? '').trim();
    sentNote.current = text;
    const counted = next.staff
      ? base.staff
          .filter((s) => s.staff_id && (next.staff![s.staff_id] ?? s.counted))
          .map((s) => s.staff_id!)
      : null;
    decide.mutate(
      {
        id: item.id,
        body: {
          decision: next.decision !== undefined ? next.decision : base.decision,
          note: text === '' ? null : text,
          // 数える職員はチェックを変えたときだけ送る (職員の id がない人を外さないため)。
          // 返ってきた職員の状態に、変えた人だけを重ねる (前の保存の分を古い値で戻さないため)。
          ...(counted ? { counted_staff_ids: counted } : {}),
        },
      },
      {
        onSuccess: (updated) =>
          setDraft((d) => (d != null && d.trim() === (updated.note ?? '') ? null : d)),
        // 保存できなかったメモは送っていない扱いに戻す (窓を閉じたときに送り直すため)。
        onError: () => {
          if (sentNote.current === text) sentNote.current = null;
        },
      },
    );
  }

  React.useEffect(() => {
    if (decide.isPending || !queued) return;
    const next = queued;
    setQueued(null);
    // 前の保存ができなかったときは、待っていた分を送らない (知らせを残す)。
    if (decide.isError) return;
    // 一覧の行が保存の返事に追いつく前でも、返ってきた値を元にする (メモ・判定を古い値で送らない)。
    const fresh = decide.data?.id === item.id ? decide.data : item;
    const freshNote = (fresh.note ?? '').trim();
    const sameDecision = next.decision === undefined || next.decision === fresh.decision;
    // 保存中に押して元に戻したチェックは、返ってきた値と同じなので送らない。
    const changedStaff = next.staff
      ? Object.fromEntries(
          Object.entries(next.staff).filter(
            ([id, on]) => fresh.staff.find((s) => s.staff_id === id)?.counted !== on,
          ),
        )
      : undefined;
    const staff = changedStaff && Object.keys(changedStaff).length > 0 ? changedStaff : undefined;
    if (sameDecision && !staff && (draft ?? freshNote).trim() === freshNote) return;
    save({ ...next, staff }, fresh);
    // 保存が終わったときと、待ちが増えたときだけ見る (メモ・行はそのときの値を読む)。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [decide.isPending, queued]);

  // 窓を Esc や外のクリックで閉じると、行はフォーカスが外れる前に消える。打ちかけのメモと
  // 保存中に押して待っている判定・チェックは、消えるときに送る (送り始めた保存は消えた後も続く)。
  const flushOnUnmount = React.useRef<() => void>(() => {});
  React.useEffect(() => {
    flushOnUnmount.current = () => {
      const noteDirty = draft != null && draft.trim() !== (sentNote.current ?? savedNote).trim();
      const pendingQueue = queued != null && !decide.isError;
      if (!noteDirty && !pendingQueue) return;
      decide.mutate({
        id: item.id,
        body: {
          decision,
          note: (draft ?? sentNote.current ?? savedNote).trim() || null,
          ...(queued?.staff
            ? {
                counted_staff_ids: item.staff
                  .filter((s) => s.staff_id && isCounted(s))
                  .map((s) => s.staff_id!),
              }
            : {}),
        },
      });
    };
  });
  React.useEffect(() => {
    mountedCancelRows.add(item.id);
    return () => {
      mountedCancelRows.delete(item.id);
      flushOnUnmount.current();
    };
  }, [item.id]);

  function saveNoteIfChanged() {
    if (noteChanged) save({});
  }

  function toggleStaff(staffId: string, checked: boolean) {
    save({ staff: { [staffId]: checked } });
  }

  const flags = item.flags.filter((f) => CANCEL_FLAG_LABEL[f]);

  if (readOnly) {
    const decisionLabel = DECISION_CHOICES.find((c) => c.key !== null && c.key === item.decision);
    return (
      <li
        className="space-y-1.5 border-b border-border-default px-4 py-3 last:border-b-0"
        data-testid="cancel-candidate-row"
      >
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-text-primary">
          <span className="font-bold tnum">{fmtDayJp(item.visit_date)}</span>
          <span className="tnum text-text-secondary">
            {fmtClock(item.start_time)}〜{fmtClock(item.end_time)}
          </span>
          <span className="font-bold">{item.patient.name} 様</span>
          <span className="text-text-secondary">
            元の予定：
            {item.staff
              .map((s) => (isTwoStaff && !s.counted ? `${s.name}（数えない）` : s.name))
              .join('・') || '担当なし'}
          </span>
          {flags.map((f) => (
            <Badge key={f} variant="warning">
              {CANCEL_FLAG_LABEL[f]}
            </Badge>
          ))}
          <Badge variant={item.state === 'confirmed' ? 'info' : 'secondary'}>
            {CANCEL_STATE_LABEL[item.state]}
          </Badge>
        </div>
        <p className="text-sm text-text-primary" data-testid="cancel-readonly-decision">
          判定：{decisionLabel ? decisionLabel.label : '未判定'}
          {item.note ? <span className="ml-3 text-text-secondary">メモ：{item.note}</span> : null}
        </p>
        {item.decision != null && item.decided_at && (
          <p className="text-xs text-text-muted">
            {item.decided_by_name ?? '（名前なし）'}さんが {fmtDateTimeShort(item.decided_at)}{' '}
            に選びました。
          </p>
        )}
      </li>
    );
  }

  return (
    <li
      className="space-y-2 border-b border-border-default px-4 py-3 last:border-b-0"
      data-testid="cancel-candidate-row"
      onBlur={(e) => {
        // 行の外へ移ったら、打ちかけのメモを保存する (行の中の判定ボタンはメモも一緒に送る)。
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) saveNoteIfChanged();
      }}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-text-primary">
        <span className="font-bold tnum">{fmtDayJp(item.visit_date)}</span>
        <span className="tnum text-text-secondary">
          {fmtClock(item.start_time)}〜{fmtClock(item.end_time)}
        </span>
        <span className="font-bold">{item.patient.name} 様</span>
        {!isTwoStaff && (
          <span className="text-text-secondary">
            元の予定：{item.staff.map((s) => s.name).join('・') || '担当なし'}
          </span>
        )}
        {flags.map((f) => (
          <Badge key={f} variant="warning">
            {CANCEL_FLAG_LABEL[f]}
          </Badge>
        ))}
        <Badge variant={item.state === 'confirmed' ? 'info' : 'secondary'}>
          {CANCEL_STATE_LABEL[item.state]}
        </Badge>
      </div>

      {isTwoStaff && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
          <span className="text-text-secondary">元の予定（数える職員にチェック）：</span>
          {item.staff.map((s, i) => (
            <label
              key={s.staff_id ?? `${s.name}-${i}`}
              className="flex items-center gap-1.5"
              onMouseDown={keepFocus}
            >
              <Checkbox
                aria-label={`${s.name}を数える`}
                checked={isCounted(s)}
                disabled={!s.staff_id}
                onCheckedChange={(v) => s.staff_id && toggleStaff(s.staff_id, v === true)}
              />
              {s.name}
            </label>
          ))}
          {noneCounted && (
            <span className="text-warning-strong" data-testid="cancel-none-counted">
              数える職員がいません（率に入りません）
            </span>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="判定" className="flex flex-wrap gap-1.5">
          {DECISION_CHOICES.map((c) => {
            const active = decision === c.key;
            return (
              <Button
                key={c.key ?? 'undecided'}
                type="button"
                size="sm"
                variant={active ? 'default' : 'outline'}
                aria-pressed={active}
                disabled={c.key === null && decision === null}
                onMouseDown={keepFocus}
                onClick={() => {
                  if (!active) save({ decision: c.key });
                }}
              >
                {c.key === null && decision === null ? '未判定' : c.label}
              </Button>
            );
          })}
        </div>
        <form
          className="flex flex-1 items-center gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            saveNoteIfChanged();
          }}
        >
          <input
            type="text"
            aria-label="メモ"
            placeholder="メモ（任意・一言）"
            maxLength={200}
            value={note}
            onChange={(e) => setDraft(e.target.value)}
            className="min-w-[12rem] flex-1 rounded-md border border-border-default bg-bg-base px-2 py-1 text-sm"
          />
          {noteChanged && (
            <Button type="submit" size="sm" variant="outline" disabled={decide.isPending}>
              メモを保存
            </Button>
          )}
        </form>
      </div>

      {item.decision != null && item.decided_at && (
        <p className="text-xs text-text-muted">
          {item.decided_by_name ?? '（名前なし）'}さんが {fmtDateTimeShort(item.decided_at)}{' '}
          に選びました。
        </p>
      )}
      {decide.isError && (
        <p className="text-xs text-error" role="alert">
          保存できませんでした：{errorText(decide.error)}
        </p>
      )}
    </li>
  );
}

/**
 * ダッシュボードの「キャンセル見込み」の窓の中身。toolbar には月の切り替えを入れる。
 */
export function CancelCandidateList({
  month,
  toolbar,
  readOnly = false,
}: {
  month: string;
  toolbar?: React.ReactNode;
  /** 一般の画面では見るだけ (判定・数える職員・メモを出さない)。 */
  readOnly?: boolean;
}) {
  const [onlyUndecided, setOnlyUndecided] = React.useState(false);
  const query = useCancelCandidates(month, onlyUndecided);
  const data = query.data;

  return (
    <div className="space-y-3" data-testid="cancel-candidates">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {toolbar}
        {data && (
          <span
            className={cn(
              'whitespace-nowrap text-sm tnum',
              data.undecided_count > 0 ? 'font-bold text-warning-strong' : 'text-text-muted',
            )}
            data-testid="cancel-undecided-count"
          >
            未判定 {data.undecided_count} 件
          </span>
        )}
        <Button
          type="button"
          size="sm"
          variant={onlyUndecided ? 'default' : 'outline'}
          aria-pressed={onlyUndecided}
          className="ml-auto"
          onClick={() => setOnlyUndecided((v) => !v)}
        >
          未判定だけ
        </Button>
      </div>
      <p className="text-xs text-text-muted">
        元の予定（週のお知らせを最初に送ったときの予定）にあって、行った記録が見つからない訪問です。
        {readOnly
          ? '見るだけです。どれに当たるかは管理者が選びます。'
          : 'どれに当たるかを選んでください。いつでも選び直せます。'}
      </p>

      {query.isError ? (
        <div>
          <Alert variant="destructive">
            <AlertTitle>キャンセル見込みを読み込めませんでした</AlertTitle>
            <AlertDescription>{errorText(query.error)}</AlertDescription>
          </Alert>
        </div>
      ) : !data ? (
        <div className="space-y-2">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : data.items.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-text-muted">
          {onlyUndecided
            ? '未判定のキャンセル見込みはありません。'
            : 'この月のキャンセル見込みはありません。'}
        </p>
      ) : (
        <ul className="rounded-md border border-border-default">
          {data.items.map((it) => (
            <CandidateRow key={it.id} item={it} readOnly={readOnly} />
          ))}
        </ul>
      )}
    </div>
  );
}
