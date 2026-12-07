'use client';

/**
 * 取り込みの後: カイポケで実績だけ時刻が変わっている訪問 (黄色の枠)。
 *
 * 設計 = docs/plans/inbound-actual-gap-design-2026-12-07.md §3-2。
 * 取り込みが終わったら、その週の今日までの日についてカイポケの実績を読み、
 * ずれがあるときだけ枠を出す。1 件ずつ［実績に合わせる］か［予定のままにする］を選ぶ。
 * ［予定のままにする］は、この画面を開いている間だけ一覧から外す (DB には残さない)。
 */
import { useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useAlignActualGaps, useCheckActualGaps } from '@/lib/queries/integrations';
import type { ActualGap, ActualGaps, ActualGapsAlignResult } from '@/lib/schemas/integration';

import { fmtDayLabel } from './useInbound';

/**
 * ［予定のままにする］の目印: 日・利用者・担当と、予定・実績の時刻の組。
 * 訪問の id は入れない (取り込み直すと訪問が作り直され id が変わるため)。
 * 予定・実績の時刻が変われば別のずれとして出し直す。
 */
export function actualGapKey(g: ActualGap): string {
  return [
    g.visitDate,
    g.patientName,
    g.staffName,
    `${g.planStart}-${g.planEnd}`,
    `${g.actualStart}-${g.actualEnd}`,
  ].join('|');
}

/**
 * 合わせなかった理由 → 知らせの文 (backend ``AlignResult.skipped`` の理由)。
 * 打刻のある訪問は 1 件でもあれば全体が 409 になり、エラーの知らせで出る。
 */
const SKIP_MESSAGES: Record<string, (n: number) => string> = {
  no_longer_gap: (n) => `${n} 件は、もうずれていないため合わせていません`,
  not_planned: (n) => `${n} 件は、予定の状態ではない（済み・取消など）ため合わせていません`,
  not_found: (n) => `${n} 件は、訪問が見つからないため合わせていません`,
};

function skipMessage(reason: string, n: number): string {
  return SKIP_MESSAGES[reason]?.(n) ?? `${n} 件は合わせていません`;
}

function staffLabel(name: string): string {
  return name
    .split('・')
    .filter(Boolean)
    .map((n) => `${n}さん`)
    .join('・');
}

export function ActualGapPanel({
  weekStart,
  kept,
  onKeep,
}: {
  /** 取り込んだ週の月曜 (YYYY-MM-DD) */
  weekStart: string;
  /** ［予定のままにする］を選んだずれの目印 (この画面を開いている間だけ) */
  kept: ReadonlySet<string>;
  onKeep: (key: string) => void;
}) {
  const check = useCheckActualGaps();
  const align = useAlignActualGaps();
  const [data, setData] = useState<ActualGaps | null>(null);
  const [failed, setFailed] = useState(false);
  const [lastAlign, setLastAlign] = useState<ActualGapsAlignResult | null>(null);

  useEffect(() => {
    let alive = true;
    setData(null);
    setFailed(false);
    setLastAlign(null);
    check
      .mutateAsync({ weekStart })
      .then((res) => {
        if (alive) setData(res);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
    // mutation は毎レンダー新しい参照になるため依存に入れない (週が変わったときだけ読む)。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [weekStart]);

  const gaps = useMemo(
    () => (data?.gaps ?? []).filter((g) => !kept.has(actualGapKey(g))),
    [data, kept],
  );

  /** 置いてある写しから一覧を出し直す (GET・カイポケは呼ばない)。 */
  const reload = async () => {
    try {
      const res = await check.mutateAsync({ weekStart, reload: true });
      if (res.checked) setData(res);
    } catch {
      // 出し直せなくても、いまの一覧を残す。
    }
  };

  const runAlign = async (targets: ActualGap[]) => {
    try {
      const res = await align.mutateAsync({
        weekStart,
        visitIds: targets.map((g) => g.visitId),
      });
      setLastAlign(res);
      const done = new Set(res.aligned);
      setData((d) => (d ? { ...d, gaps: d.gaps.filter((g) => !done.has(g.visitId)) } : d));
      if (res.aligned.length > 0) {
        toast.success(`${res.aligned.length} 件をカイポケの実績の時刻に合わせました`);
      }
      const skippedBy = new Map<string, number>();
      for (const s of res.skipped) skippedBy.set(s.reason, (skippedBy.get(s.reason) ?? 0) + 1);
      for (const [reason, n] of skippedBy) toast.warning(skipMessage(reason, n));
    } catch (e) {
      toast.error(apiErrorMessage(e, '実績の時刻に合わせられませんでした'));
    }
    // 合わせなかった行 (打刻された・もうずれていない など) を一覧に合わせるため、出し直す。
    await reload();
  };

  const alignAll = () => {
    if (
      !window.confirm(
        `${gaps.length} 件の訪問を、カイポケの実績の時刻に合わせますか？\n` +
          'らく助の訪問の時刻が、下の一覧の「実績」の時刻に変わります。',
      )
    )
      return;
    void runAlign(gaps);
  };

  if (check.isPending && !data) {
    return (
      <p className="mb-4 text-xs text-text-secondary" data-testid="actual-gap-loading">
        カイポケの実績を読んで、時刻のずれを確かめています…
      </p>
    );
  }
  if (failed || (data && !data.checked)) {
    return (
      <p className="mb-4 text-xs text-text-secondary" data-testid="actual-gap-not-checked">
        {data?.message ?? '実績を読めなかったので、ずれは見ていません'}
      </p>
    );
  }

  const overlapNote =
    lastAlign && lastAlign.overlaps.length > 0 ? (
      <ul className="mt-1 text-xs text-warning-strong" data-testid="actual-gap-overlaps">
        {lastAlign.overlaps.map((o) => (
          <li key={`${o.visitId}-${o.staffName}-${o.otherStart}`}>
            {o.staffName}さんの {o.otherPatientName}様 {o.otherStart}〜{o.otherEnd}{' '}
            と時刻が重なっています。スケジュール画面で確かめてください。
          </li>
        ))}
      </ul>
    ) : null;

  if (!data || gaps.length === 0) {
    return overlapNote ? <div className="mb-4">{overlapNote}</div> : null;
  }

  const busy = align.isPending;
  return (
    <div
      className="mb-4 rounded-md border border-warning/40 bg-warning-bg px-3 py-2 text-sm"
      data-testid="actual-gap-panel"
      role="region"
      aria-label="実績だけ時刻が変わっている訪問"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-bold text-warning-strong" data-testid="actual-gap-title">
          カイポケで実績だけ時刻が変わっている訪問が {gaps.length} 件あります
        </span>
        {gaps.length > 1 ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={alignAll}
            data-testid="actual-gap-align-all"
          >
            {gaps.length} 件とも実績に合わせる
          </Button>
        ) : null}
      </div>
      <ul className="mt-2 space-y-1">
        {gaps.map((g) => (
          <li
            key={actualGapKey(g)}
            className="flex flex-wrap items-center gap-x-3 gap-y-1"
            data-testid="actual-gap-row"
          >
            <span className="text-text-primary">
              {fmtDayLabel(g.visitDate)} {g.patientName}様 {staffLabel(g.staffName)}
              {'　'}予定 {g.planStart}〜{g.planEnd} → 実績 {g.actualStart}〜{g.actualEnd}
            </span>
            <Button
              type="button"
              size="sm"
              disabled={busy}
              onClick={() => void runAlign([g])}
              data-testid="actual-gap-align"
            >
              実績に合わせる
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => onKeep(actualGapKey(g))}
              data-testid="actual-gap-keep"
            >
              予定のままにする
            </Button>
          </li>
        ))}
      </ul>
      {data.unmatched > 0 ? (
        <p className="mt-1 text-xs text-text-secondary" data-testid="actual-gap-unmatched">
          ほかに、らく助の訪問と組めなかったずれが {data.unmatched}{' '}
          件あります（月の予実比較で確かめてください）。
        </p>
      ) : null}
      {overlapNote}
      <p className="mt-2 text-xs text-text-secondary">
        訪問の前に時刻が変わったときは、カイポケの予定の行を変えてください。
        合わせるのはらく助の訪問だけです。今日までの日はカイポケへ送らないため、
        もう一度取り込むと予定の時刻に戻ります。
      </p>
    </div>
  );
}
