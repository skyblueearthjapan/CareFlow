'use client';

/**
 * useWeeklyApply — 週次反映ワークフロー (送る側) の状態・派生値・ハンドラを集約するフック。
 *
 * 旧 WeeklyApplyPanel の中身を「操作部 (WeeklyApplyControls)」と
 * 「カレンダー部 (WeeklyApplyCalendar)」の 2 箇所に描き分けるため、ロジックは移動のみ
 * (中身は書き換えない) でここへ抽出した。
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

import { ApiError } from '@/lib/api-client';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { buildMonthGroups } from '@/lib/kaipoke/monthGroups';
import {
  useCorrectionItems,
  useExpandStatus,
  useStartApply,
  useStartDiffLocal,
  useWeekSchedule,
} from '@/lib/queries/integrations';

const WEEKDAY = ['日', '月', '火', '水', '木', '金', '土'];

function mondayOf(d: Date): Date {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const day = x.getDay();
  const diff = day === 0 ? -6 : 1 - day;
  x.setDate(x.getDate() + diff);
  return x;
}
function fmtDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function fmtMonth(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}
// 月ごとの数え方は帯 (SyncBar) と共有するため lib へ移した。今までの名前のまま出す。
export { buildMonthGroups, resolveItemDate, type ApplyMonthGroup } from '@/lib/kaipoke/monthGroups';

export function nextWeekMonday(): Date {
  const m = mondayOf(new Date());
  m.setDate(m.getDate() + 7);
  return m;
}

/** その月 ("YYYY-MM") の 1 日を含む週の月曜。 */
export function firstWeekOfMonth(month: string): Date {
  const [y, m] = month.split('-').map(Number);
  return mondayOf(new Date(y as number, (m as number) - 1, 1));
}

/** 月を選んだときに開く週：その月の最初の週。ただし過ぎた週は飛ばして今週から (いまの月を選んだとき)。 */
export function startWeekOfMonth(month: string, today: Date = new Date()): Date {
  const first = firstWeekOfMonth(month);
  const thisWeek = mondayOf(today);
  return first.getTime() < thisWeek.getTime() ? thisWeek : first;
}

export function useWeeklyApply({
  busy,
  credentialsConfigured = true,
  targetMonth,
}: {
  busy: boolean;
  credentialsConfigured?: boolean;
  /** 連携の画面の「月末の準備」で選んだ月 ("YYYY-MM")。渡すと、その月に重なる週だけを選べる。 */
  targetMonth?: string;
}) {
  const [weekStart, setWeekStart] = useState<Date>(() =>
    targetMonth ? startWeekOfMonth(targetMonth) : nextWeekMonday(),
  );
  const [sheetId, setSheetId] = useState<string | null>(null);
  const [summary, setSummary] = useState<Record<string, number> | null>(null);
  // 月の展開は ① の ExpandMonthPanel が持つ (月を選ぶ・12/5)。ここは送信の確認だけ。
  const [confirm, setConfirm] = useState<null | 'dry' | 'real'>(null);
  const [showDiffDetail, setShowDiffDetail] = useState(false);
  // 月をまたぐ週で、確認ダイアログが対象にしている月 ("YYYY-MM")。null = 週全体。
  const [confirmMonth, setConfirmMonth] = useState<string | null>(null);

  const weekEnd = useMemo(() => {
    const e = new Date(weekStart);
    e.setDate(e.getDate() + 6);
    return e;
  }, [weekStart]);
  const month = fmtMonth(weekStart);
  const endMonth = fmtMonth(weekEnd);

  const expandStatus = useExpandStatus(month);
  // 月をまたぐ週では、2 つ目の月の展開も確かめる (同じ月なら同じ問い合わせ)。
  const endExpandStatus = useExpandStatus(endMonth);
  const diffLocal = useStartDiffLocal();
  const apply = useStartApply();
  const schedule = useWeekSchedule(fmtDate(weekStart), fmtDate(weekEnd));
  const itemsQuery = useCorrectionItems(sheetId ?? undefined, { limit: 500 });

  const scheduleRows = schedule.data?.rows ?? [];
  const items = itemsQuery.data?.items ?? [];
  const total = summary?.total ?? 0;
  const unresolved = summary?.unresolved_patient ?? 0;
  const isExpanded = expandStatus.data?.expanded ?? false;
  const spansMonths = endMonth !== month;
  const itemsData = itemsQuery.data?.items;
  const monthGroups = useMemo(
    () => buildMonthGroups(itemsData ?? [], weekStart),
    [itemsData, weekStart],
  );
  /** その月の展開が済んでいるか (分からないときは true = 警告を出さない)。 */
  const monthExpanded = (m: string): boolean =>
    m === month
      ? (expandStatus.data?.expanded ?? true)
      : m === endMonth
        ? (endExpandStatus.data?.expanded ?? true)
        : true;

  const label = `${weekStart.getMonth() + 1}/${weekStart.getDate()}（${WEEKDAY[weekStart.getDay()]}）〜 ${weekEnd.getMonth() + 1}/${weekEnd.getDate()}（${WEEKDAY[weekEnd.getDay()]}）`;

  const resetDiff = () => {
    setSheetId(null);
    setSummary(null);
    setShowDiffDetail(false);
  };
  // 選んだ月が変わったら、その月の最初の週 (いまの月なら今週) へ移る (前の週の読み取り結果は捨てる)。
  const prevTarget = useRef(targetMonth);
  useEffect(() => {
    if (!targetMonth || prevTarget.current === targetMonth) return;
    prevTarget.current = targetMonth;
    setWeekStart(startWeekOfMonth(targetMonth));
    setSheetId(null);
    setSummary(null);
    setShowDiffDetail(false);
  }, [targetMonth]);

  /** 前の週・次の週へ行けるか (選んだ月に重なる週の中だけ)。月が無ければいつでも行ける。 */
  const canShift = (delta: number): boolean => {
    if (!targetMonth) return true;
    const n = new Date(weekStart);
    n.setDate(n.getDate() + delta * 7);
    const end = new Date(n);
    end.setDate(end.getDate() + 6);
    return fmtMonth(n) === targetMonth || fmtMonth(end) === targetMonth;
  };

  const shiftWeek = (delta: number) => {
    const n = new Date(weekStart);
    n.setDate(n.getDate() + delta * 7);
    setWeekStart(n);
    resetDiff();
  };

  const runDiff = async () => {
    resetDiff();
    try {
      const res = await diffLocal.mutateAsync({
        month,
        weekStart: fmtDate(weekStart),
        weekEnd: fmtDate(weekEnd),
      });
      setSheetId(res.sheetId);
      setSummary(res.summary ?? {});
    } catch {
      // 下の Alert で表示。
    }
  };

  const runApply = async (dryRun: boolean, applyMonth: string | null = null) => {
    if (!sheetId) return;
    setConfirm(null);
    setConfirmMonth(null);
    const target = applyMonth ? monthGroups.find((g) => g.month === applyMonth) : undefined;
    const prefix = target ? `${target.label}の` : '';
    try {
      await apply.mutateAsync(
        applyMonth ? { sheetId, dryRun, month: applyMonth } : { sheetId, dryRun },
      );
      toast.success(
        dryRun
          ? `${prefix}試しに流し始めました（カイポケには書きません）。進み具合はこの札に出ます。`
          : `${prefix}カイポケへ送り始めました。進み具合はこの札に出ます。`,
      );
      // 送った行は送信済み (include=false) になる。月ごとのボタンの件数を読み直す。
      if (!dryRun) void itemsQuery.refetch();
    } catch (e) {
      const detail =
        e instanceof ApiError && typeof (e.body as { detail?: unknown } | null)?.detail === 'string'
          ? (e.body as { detail: string }).detail
          : '';
      if (
        e instanceof ApiError &&
        e.status === 409 &&
        (detail === 'kaipoke busy' ||
          detail === 'apply already in progress' ||
          /running|実行中/.test(detail))
      ) {
        toast.error(
          'カイポケで前の送信（または読み込み）がまだ動いています。ページの上の 1 行が消えてから、もう一度押してください。',
        );
      } else {
        toast.error(apiErrorMessage(e, '送れませんでした'));
      }
    }
  };

  // 差分が「追加ばかり」= カイポケがこの週空 → 展開忘れの可能性を警告。
  const looksUnexpanded =
    sheetId != null && total > 0 && (summary?.add ?? 0) === total && !isExpanded;

  return {
    busy,
    credentialsConfigured,
    weekStart,
    weekEnd,
    month,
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
    expandStatus,
    diffLocal,
    apply,
    schedule,
    itemsQuery,
    scheduleRows,
    items,
    total,
    unresolved,
    isExpanded,
    looksUnexpanded,
    targetMonth,
    canShift,
    resetDiff,
    shiftWeek,
    runDiff,
    runApply,
  };
}

export type WeeklyApplyVm = ReturnType<typeof useWeeklyApply>;
