'use client';

/**
 * 取り込みの後: カイポケで実績だけ時刻が変わっている訪問 (黄色の枠)。
 *
 * 設計 = docs/plans/inbound-actual-gap-design-2026-12-07.md §3-2。
 * 取り込みが終わったら、その週の今日までの日についてカイポケの実績を読み、
 * ずれがあるときだけ枠を出す。1 件ずつ［実績に合わせる］か［予定のままにする］を選ぶ。
 * 答えは backend が覚える (§8)。予定のままにした分は数だけ出し、前に実績に合わせた分を
 * 取り込みが予定の時刻に書き戻していれば、確かめ (``/check``) のときにもう一度合わせて知らせる
 * (人が「戻る」などで戻した分は合わせ直さず、もう一度聞く)。合わせ直さなかった分は理由ごとに出す。
 * 確かめで読めた月 (``months``) を、出し直し・合わせる・予定のままにするへ渡す。
 * どちらの答えもカイポケへは書かない。
 */
import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import {
  useAlignActualGaps,
  useCheckActualGaps,
  useKeepPlanActualGaps,
} from '@/lib/queries/integrations';
import type {
  ActualGap,
  ActualGapOverlap,
  ActualGapReapplySkipped,
  ActualGaps,
  ActualGapsAlignResult,
} from '@/lib/schemas/integration';

import { fmtDayLabel } from './useInbound';

/**
 * ずれの目印: 日・利用者・担当と、予定・実績の時刻の組 (backend が答えを覚える目印と同じ)。
 * 訪問の id は入れない (取り込み直すと訪問が作り直され id が変わるため)。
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

/** 確かめで合わせ直さなかった理由 → 知らせの文 (backend ``reapplySkipped[].reason``)。 */
const REAPPLY_SKIP_MESSAGES: Record<string, (n: number) => string> = {
  checked_in: (n) =>
    `前に実績に合わせた ${n} 件は、打刻があるため、もう一度は合わせていません（QR の時刻が正です）。`,
  no_longer_gap: (n) =>
    `前に実績に合わせた ${n} 件は、もうずれていないため、もう一度は合わせていません。`,
  not_planned: (n) =>
    `前に実績に合わせた ${n} 件は、予定の状態ではない（済み・取消など）ため、もう一度は合わせていません。`,
  not_found: (n) =>
    `前に実績に合わせた ${n} 件は、訪問が見つからないため、もう一度は合わせていません。`,
};

function reapplySkipMessage(reason: string, n: number): string {
  return (
    REAPPLY_SKIP_MESSAGES[reason]?.(n) ??
    `前に実績に合わせた ${n} 件は、もう一度は合わせていません。`
  );
}

function groupByReason(rows: ActualGapReapplySkipped[]): [string, ActualGapReapplySkipped[]][] {
  const by = new Map<string, ActualGapReapplySkipped[]>();
  for (const r of rows) by.set(r.reason, [...(by.get(r.reason) ?? []), r]);
  return [...by];
}

function staffLabel(name: string): string {
  return name
    .split('・')
    .filter(Boolean)
    .map((n) => `${n}さん`)
    .join('・');
}

/** 前に実績に合わせたずれを、どう扱ったかの知らせ (確かめのときだけ・出し直しでは消さない)。 */
type ReapplyNote = Pick<ActualGaps, 'reapplied' | 'reapplySkipped' | 'overlaps'>;

export function ActualGapPanel({
  weekStart,
}: {
  /** 取り込んだ週の月曜 (YYYY-MM-DD) */
  weekStart: string;
}) {
  const check = useCheckActualGaps();
  const align = useAlignActualGaps();
  const keepPlan = useKeepPlanActualGaps();
  const [data, setData] = useState<ActualGaps | null>(null);
  const [failed, setFailed] = useState(false);
  const [lastAlign, setLastAlign] = useState<ActualGapsAlignResult | null>(null);
  const [reapply, setReapply] = useState<ReapplyNote | null>(null);
  /** 確かめで読めた月。出し直し・合わせる・予定のままにするは、この月の写しだけを使う。 */
  const [months, setMonths] = useState<string[]>([]);
  const monthsArg = months.length > 0 ? { months } : {};

  useEffect(() => {
    let alive = true;
    setData(null);
    setFailed(false);
    setLastAlign(null);
    setReapply(null);
    setMonths([]);
    check
      .mutateAsync({ weekStart })
      .then((res) => {
        if (!alive) return;
        setData(res);
        setMonths(res.months ?? []);
        setReapply({
          reapplied: res.reapplied ?? [],
          reapplySkipped: res.reapplySkipped ?? [],
          overlaps: res.overlaps ?? [],
        });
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

  const gaps = data?.gaps ?? [];

  /** 置いてある写しから一覧を出し直す (GET・カイポケは呼ばない)。 */
  const reload = async () => {
    try {
      const res = await check.mutateAsync({ weekStart, reload: true, ...monthsArg });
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
        ...monthsArg,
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

  const runKeepPlan = async (g: ActualGap) => {
    try {
      const res = await keepPlan.mutateAsync({
        weekStart,
        visitIds: [g.visitId],
        ...monthsArg,
      });
      const kept = new Set(res.kept);
      setData((d) =>
        d
          ? {
              ...d,
              gaps: d.gaps.filter((x) => !kept.has(x.visitId)),
              keptPlanCount: d.keptPlanCount + kept.size,
            }
          : d,
      );
      if (kept.size > 0) {
        toast.success('予定のままにしました。もう一度取り込んでも、このずれはもう聞きません');
      }
      if (res.skipped.length > 0) toast.warning(skipMessage('no_longer_gap', res.skipped.length));
    } catch (e) {
      toast.error(apiErrorMessage(e, '予定のままにできませんでした'));
    }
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

  const overlaps: ActualGapOverlap[] = [
    ...(reapply?.overlaps ?? []),
    ...(lastAlign?.overlaps ?? []),
  ];
  const reapplied = reapply?.reapplied ?? [];
  const reapplySkipped = reapply?.reapplySkipped ?? [];
  const keptPlanCount = data?.keptPlanCount ?? 0;
  const gapLine = (g: ActualGap) =>
    `${fmtDayLabel(g.visitDate)} ${g.patientName}様 ${staffLabel(g.staffName)}　` +
    `予定 ${g.planStart}〜${g.planEnd} → 実績 ${g.actualStart}〜${g.actualEnd}`;

  const notes =
    reapplied.length > 0 ||
    reapplySkipped.length > 0 ||
    overlaps.length > 0 ||
    keptPlanCount > 0 ? (
      <div className="space-y-1 text-xs">
        {reapplied.length > 0 ? (
          <div className="text-text-primary" data-testid="actual-gap-reapplied">
            <p>前に実績に合わせた {reapplied.length} 件を、もう一度実績の時刻にしました。</p>
            <ul className="ml-3 text-text-secondary">
              {reapplied.slice(0, 5).map((g) => (
                <li key={actualGapKey(g)}>{gapLine(g)}</li>
              ))}
              {reapplied.length > 5 ? <li>ほか {reapplied.length - 5} 件</li> : null}
            </ul>
          </div>
        ) : null}
        {reapplySkipped.length > 0 ? (
          <div className="text-warning-strong" data-testid="actual-gap-reapply-skipped">
            {groupByReason(reapplySkipped).map(([reason, rows]) => (
              <div key={reason} data-testid={`actual-gap-reapply-skipped-${reason}`}>
                <p>{reapplySkipMessage(reason, rows.length)}</p>
                <ul className="ml-3">
                  {rows.slice(0, 5).map((g) => (
                    <li key={actualGapKey(g)}>{gapLine(g)}</li>
                  ))}
                  {rows.length > 5 ? <li>ほか {rows.length - 5} 件</li> : null}
                </ul>
              </div>
            ))}
          </div>
        ) : null}
        {overlaps.length > 0 ? (
          <ul className="text-warning-strong" data-testid="actual-gap-overlaps">
            {overlaps.map((o) => (
              <li key={`${o.visitId}-${o.staffName}-${o.otherStart}`}>
                {o.staffName}さんの {o.otherPatientName}様 {o.otherStart}〜{o.otherEnd}{' '}
                と時刻が重なっています。スケジュール画面で確かめてください。
              </li>
            ))}
          </ul>
        ) : null}
        {keptPlanCount > 0 ? (
          <p className="text-text-secondary" data-testid="actual-gap-kept-plan">
            予定のままにした {keptPlanCount} 件は聞いていません。
          </p>
        ) : null}
      </div>
    ) : null;

  if (!data || gaps.length === 0) {
    return notes ? <div className="mb-4">{notes}</div> : null;
  }

  const busy = align.isPending || keepPlan.isPending;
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
            <span className="text-text-primary">{gapLine(g)}</span>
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
              onClick={() => void runKeepPlan(g)}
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
      {notes ? <div className="mt-1">{notes}</div> : null}
      <p className="mt-2 text-xs text-text-secondary">
        訪問の前に時刻が変わったときは、カイポケの予定の行を変えてください。
        合わせるのはらく助の訪問だけで、カイポケへは送りません。選んだ答えは覚えておき、
        もう一度取り込んでも同じずれは聞きません。
      </p>
    </div>
  );
}
