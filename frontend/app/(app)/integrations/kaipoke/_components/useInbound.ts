'use client';

/**
 * useInbound — カイポケ → らく助 取り込み (逆方向同期) の状態・派生値・ハンドラを集約するフック。
 *
 * 2026-07-26 smart-inbound (PO確定・handoff §6-b): 差分/置換のモード選択を廃止し、
 * システムが日単位で自動判別する (打刻あり日=差分・なし日=置換)。作業者の操作は
 * ❶取得 → ❷統合プレビュー確認 → ❸取り込む、の3ステップのみ。
 * イベント (個別業務) は従来どおり週全体を upsert (❶❸に相乗り)。
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

import {
  useActiveSmartInboundPreview,
  useApplyEventsInbound,
  useApplySmartInbound,
  useCorrectionItems,
  useEventsInboundPreview,
  useInboundEligibility,
  useInboundSnapshots,
  useKaipokeJobs,
  useRestoreInboundSnapshot,
  useSmartInboundPreview,
} from '@/lib/queries/integrations';
import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { ApiError } from '@/lib/api-client';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import {
  INBOUND_HISTORY_OP_LABELS,
  isReportableJob,
  isSmartPreviewDetached,
  opLabel,
} from '@/lib/kaipokeOps';
import type {
  EventsInboundPreview,
  SmartInboundPreview,
  SmartInboundPreviewStatus,
} from '@/lib/schemas/integration';
import type { ImportFeasibility } from '@/lib/queries/feasibility';

// ──────────────────────────── 定数 ────────────────────────────

export const WEEKDAYS = ['月', '火', '水', '木', '金', '土'] as const;

// ──────────────────────────── ユーティリティ ────────────────────────────

function mondayOf(d: Date): Date {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const day = x.getDay();
  x.setDate(x.getDate() + (day === 0 ? -6 : 1 - day));
  return x;
}

export function fmtLocalDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function fmtWeekLabel(mon: Date): string {
  const sat = new Date(mon);
  sat.setDate(sat.getDate() + 5);
  return `${mon.getMonth() + 1}/${mon.getDate()}（月）〜 ${sat.getMonth() + 1}/${sat.getDate()}（土）`;
}

/** 'YYYY-MM-DD' → 'M/d（曜）' 表示。 */
export function fmtDayLabel(iso: string): string {
  const d = new Date(iso + 'T00:00:00');
  const wd = (d.getDay() + 6) % 7;
  return `${d.getMonth() + 1}/${d.getDate()}（${WEEKDAYS[wd] ?? '?'}）`;
}

/** 週オフセット (0=今週) の相対ラベル。過去は「n週前」。 */
/** 取り込みの実適用として履歴に出す op (dry-run はジョブ記録なし)。
 *  ラベルは lib/kaipokeOps.ts の辞書に一本化し、この画面の言い回しは
 *  INBOUND_HISTORY_OP_LABELS で上書きする (表示文言は従来どおり)。 */
export const INBOUND_APPLY_OPS = ['smart-apply', 'replace-inbound', 'apply-inbound'] as const;

export const INBOUND_APPLY_OP_LABELS: Record<string, string> = Object.fromEntries(
  INBOUND_APPLY_OPS.map((op) => [op, opLabel(op, INBOUND_HISTORY_OP_LABELS)!]),
);

/** 直近の取り込み履歴の 1 行。 */
export interface InboundHistoryRow {
  id: string;
  weekStart: string;
  opLabel: string;
  status: string;
  at: string;
  /** 連携結果レポート (📄) を開けるか = 完了済み × 対象 op。 */
  reportable: boolean;
  /** 失敗ジョブの理由 (params.error・2026-09-16 A-2)。成功時は空。 */
  error: string;
}

export function fmtRelativeWeek(offset: number): string {
  if (offset === 0) return '今週';
  if (offset === 1) return '来週';
  if (offset === -1) return '先週';
  return offset > 0 ? `${offset}週後` : `${-offset}週前`;
}

export function field(obj: unknown, key: string): string {
  if (obj && typeof obj === 'object' && key in obj) {
    const v = (obj as Record<string, unknown>)[key];
    return v == null ? '' : String(v);
  }
  return '';
}

/**
 * 訪問とイベントの取り込みで新しく出た無理・注意を 1 つにまとめる。
 * 片方だけ確認できなかったときは、確認できた方の一覧を出し、できなかった旨を message に残す。
 */
export function mergeImportFeasibility(
  a: ImportFeasibility | null,
  b: ImportFeasibility | null,
): ImportFeasibility | null {
  if (!a) return b;
  if (!b) return a;
  const oks = [a, b].filter((f) => f.ok);
  if (oks.length === 0) return { ...a, message: a.message ?? b.message };
  return {
    ok: true,
    hardCount: oks.reduce((n, f) => n + f.hardCount, 0),
    softCount: oks.reduce((n, f) => n + f.softCount, 0),
    unassignedCount: Math.max(a.unassignedCount, b.unassignedCount),
    items: oks.flatMap((f) => f.items),
    message: oks.length < 2 ? ([a, b].find((f) => !f.ok)?.message ?? null) : null,
  };
}

// ──────────────────────────── フック ────────────────────────────

/**
 * 未来週の上限 (2026-08-09 撤廃・PO確定): 客先は「カイポケで先に計画を入れ、
 * らく助へ映す」運用のため無制限に開放。事故防止は時間ではなく内容ベース
 * (空CSV拒否 / dry-run / 大量キャンセル警告 / 未来週専用の警告表示) が担う。
 */
export const MAX_FUTURE_WEEKS = Number.POSITIVE_INFINITY;

/** URL の週として受け付ける、今週からの離れ (約 1 年)。これより先・前は打ち間違いとみなす。 */
const URL_WEEK_RANGE = 53;

/**
 * ?week=YYYY-MM-DD (スケジュールの帯の「保存した CSV を読み込む」から) → 今週から何週ずれているか。
 * 月曜でない・日付として読めない・離れすぎているときは今週 (0)。
 */
export function weekOffsetFromUrl(search: string, thisMonday: Date): number {
  const asked = new URLSearchParams(search).get('week') ?? '';
  const d = /^\d{4}-\d{2}-\d{2}$/.test(asked) ? new Date(`${asked}T00:00:00`) : null;
  // 2/30 のような無い日は別の日に読み替えられるので、書き直して同じかを見る。
  if (!d || Number.isNaN(d.getTime()) || fmtLocalDate(d) !== asked || d.getDay() !== 1) return 0;
  const offset = Math.round((d.getTime() - thisMonday.getTime()) / (7 * 24 * 60 * 60 * 1000));
  return Math.abs(offset) <= URL_WEEK_RANGE && offset <= MAX_FUTURE_WEEKS ? offset : 0;
}

export function useInbound({
  busy,
  credentialsConfigured = true,
}: {
  busy: boolean;
  credentialsConfigured?: boolean;
}) {
  const thisMonday = useMemo(() => mondayOf(new Date()), []);
  // カイポケの確認画面で連携が止まっている間は、カイポケを読む操作を押させない。
  const blocked = useKaipokeBlocked();

  // 0=今週・負=過去週 (無制限)・正=未来週 (MAX_FUTURE_WEEKS まで)
  // 開いたときに 1 回だけ URL の週を読む。
  const [weekOffset, setWeekOffset] = useState(() =>
    typeof window === 'undefined' ? 0 : weekOffsetFromUrl(window.location.search, thisMonday),
  );
  const weekStart = useMemo(() => {
    const m = new Date(thisMonday);
    m.setDate(m.getDate() + weekOffset * 7);
    return m;
  }, [thisMonday, weekOffset]);
  const weekStartStr = fmtLocalDate(weekStart);

  // smart 統合プレビュー (差分シートID・置換計画・日別分類)
  const [smartPlan, setSmartPlan] = useState<SmartInboundPreview | null>(null);
  // イベント (個別業務) — smart と同じ❶❸ボタンに相乗り
  const [eventsPlan, setEventsPlan] = useState<EventsInboundPreview | null>(null);
  const [eventsError, setEventsError] = useState<string | null>(null);
  // ❸取り込みの失敗内容 (画面に残す Alert・2026-09-16 A-3)。toast だけだと
  // 「訪問は失敗・イベントは成功」の部分失敗が数秒で消えて成功に見えてしまう
  // (本番 9/15 の W38/W39 取込が丸ごと落ちたのに気付けなかった原因)。
  const [applyError, setApplyError] = useState<string | null>(null);
  // 訪問 apply が「カイポケが別の処理中 (409 kaipoke busy)」で止まった。サーバーは何も
  // 書かずに戻している (rollback) ので、❶を取り直さずにそのまま❸を押し直してよい。
  const [applyRetryable, setApplyRetryable] = useState(false);
  // 取り込みで新しく出た無理・注意 (設計 schedule-feasibility-alerts-design-2026-11-01 §3-4)。
  // 成功後は計画を消す (resetPlan) が、これはトーストと違って画面に残す。
  // 次の読み込み・週の切り替え・次の取り込みで消す。
  const [importFeasibility, setImportFeasibility] = useState<ImportFeasibility | null>(null);
  // 取り込みの後に、カイポケで実績だけ時刻が変わった訪問を確かめる週 (設計
  // inbound-actual-gap-design-2026-12-07 §3-2)。今日までの日を含む週の訪問を取り込んだときだけ。
  // 次の読み込み・週の切り替え・次の取り込みで消す。
  const [actualGapWeek, setActualGapWeek] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  // 取り込み対象 (kaipoke-event-two-way-design.md §3-③): false = 訪問＋イベント (従来) /
  // true = イベントのみ (訪問には一切触れない・RPA 1オペで所要も約半分)
  const [eventsOnly, setEventsOnlyState] = useState(false);

  const currentElig = useInboundEligibility(weekStartStr);
  const eligible = currentElig.data?.eligible ?? false;

  // 直近の取り込み履歴 (PO 要望 2026-08-09: どの週を取り込んだかを枠内に出す)。
  // 実適用のみジョブ記録が残る (dry-run は残らない) ため、そのまま「取り込んだ週」の履歴になる。
  const jobsQuery = useKaipokeJobs({ limit: 50 });
  const inboundHistory: InboundHistoryRow[] = useMemo(
    () =>
      (jobsQuery.data?.items ?? [])
        .filter(
          (j) =>
            typeof j.params?.op === 'string' && Object.hasOwn(INBOUND_APPLY_OP_LABELS, j.params.op),
        )
        .slice(0, 5)
        .map((j) => ({
          id: j.id,
          weekStart: j.week_start,
          opLabel: INBOUND_APPLY_OP_LABELS[String(j.params.op)]!,
          status: j.status,
          at: j.completed_at ?? j.created_at,
          reportable: isReportableJob(j),
          error: field(j.params, 'error'),
        })),
    [jobsQuery.data],
  );

  // 取り込み前スナップショット (PO 決定 2026-08-09: 「取り込み前に戻す」)。
  const snapshotsQuery = useInboundSnapshots(weekStartStr);
  const snapshots = snapshotsQuery.data?.snapshots ?? [];
  const restoreMut = useRestoreInboundSnapshot();
  const restoreSnapshot = async (snapshotId: string, takenLabel: string) => {
    if (
      !window.confirm(
        `この週のらく助の予定を「${takenLabel}」の時点に戻しますか？\n` +
          'いまのこの週の訪問は、すべて写しの内容に入れ替わります。元に戻すボタンはありません。',
      )
    )
      return;
    try {
      const r = await restoreMut.mutateAsync({ snapshotId });
      resetPlan();
      toast.success(
        `${takenLabel} の時点に戻しました（戻した ${r.restored} 件・入れ替えた ${r.wiped} 件）`,
      );
    } catch (e) {
      toast.error(`戻せませんでした：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const smartPreview = useSmartInboundPreview();
  const applySmart = useApplySmartInbound();
  const eventsPreview = useEventsInboundPreview();
  const applyEvents = useApplyEventsInbound();

  // 非同期の続き (再開・イベント取得) から現在のモードを読むための ref (古い closure 対策)。
  const eventsOnlyRef = useRef(eventsOnly);
  eventsOnlyRef.current = eventsOnly;

  /** ❶の後半: イベント (個別業務) を取得する。runDiff と再開の両方で使う。 */
  const loadEvents = async (visitsOk: boolean) => {
    try {
      const plan = await eventsPreview.mutateAsync({ weekStart: weekStartStr });
      setEventsPlan(plan);
      setEventsError(null);
    } catch (e) {
      setEventsError(e instanceof Error ? e.message : 'イベント取得に失敗しました');
      if (visitsOk) {
        toast.warning('イベント（個別業務）を読めませんでした。訪問の結果だけを出しています。');
      }
    }
  };

  // 画面へ戻ったとき (smart-preview-async-2026-10-01):
  //   * この週の訪問の読み込みがサーバーで動いていれば、待ち受けを再開する
  //   * 離れている間に完了していれば (30 分以内・未取り込み)、その結果を時刻つきで出す
  // どちらも訪問が揃ったら、❶と同じ順でイベントも取得する (訪問だけで❸へ進ませない)。
  // 同じジョブを二重に扱わないよう、扱った id を覚える。
  const activePreview = useActiveSmartInboundPreview(weekStartStr);
  const resumedJobIds = useRef<Set<string>>(new Set());
  const [resumed, setResumed] = useState(false);
  // 完了済みの結果を出しているときの読み込み時刻 (ISO)。新しく読み込めば消える。
  const [restoredAt, setRestoredAt] = useState<string | null>(null);
  useEffect(() => {
    const job = activePreview.data;
    if (!job || (job.status !== 'running' && job.status !== 'completed')) return;
    if (smartPreview.isPending || resumedJobIds.current.has(job.jobId)) return;
    if (eventsOnlyRef.current) return; // イベントのみモードでは訪問の結果を出さない
    resumedJobIds.current.add(job.jobId);

    if (job.status === 'completed') {
      if (!job.preview) return;
      setSmartPlan(job.preview);
      setRestoredAt(job.completedAt ?? null);
      // 保存した CSV にはイベントが入っていない (カイポケも読まない)。
      if (!job.preview.manualCsv) void loadEvents(true);
      return;
    }

    setResumed(true);
    void (async () => {
      let plan: SmartInboundPreview;
      try {
        plan = await smartPreview.mutateAsync({ weekStart: job.weekStart, resumeJobId: job.jobId });
      } catch {
        // 離脱 (detached) は何もしない。失敗は Alert (smartPreview.isError) で出し、
        // 「もう一度読み込む」へ誘導する (イベントだけを勝手に取りに行かない)。
        return;
      } finally {
        setResumed(false);
      }
      if (eventsOnlyRef.current) return;
      setSmartPlan(plan);
      await loadEvents(true);
    })();
    // mutation / loadEvents は毎レンダー新しい参照になるため依存に入れない。
    // isPending は入れる: ❶の実行中に届いた再開候補を、終わってから拾い直すため。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePreview.data, smartPreview.isPending]);

  // 取り込みプレビュータブ (InboundCalendar) 用の差分アイテム
  const sheetId = smartPlan?.sheetId ?? null;
  const itemsQuery = useCorrectionItems(sheetId ?? undefined, { limit: 500 });
  const items = useMemo(() => itemsQuery.data?.items ?? [], [itemsQuery.data?.items]);

  const resetPlan = () => {
    setSmartPlan(null);
    setRestoredAt(null);
    setEventsPlan(null);
    setEventsError(null);
    setApplyError(null);
    setApplyRetryable(false);
  };

  // モード切替時は取得済みプランを破棄する (「訪問＋イベント」で取得したプランを
  // 「イベントのみ」で❸実行する混成状態を作らない)
  const setEventsOnly = (v: boolean) => {
    setEventsOnlyState(v);
    resetPlan();
  };

  const canGoNext = weekOffset < MAX_FUTURE_WEEKS;

  const changeWeek = (delta: number) => {
    setWeekOffset((o) => Math.min(MAX_FUTURE_WEEKS, o + delta));
    resetPlan();
    setImportFeasibility(null);
    setActualGapWeek(null);
  };

  const goToThisWeek = () => {
    setWeekOffset(0);
    resetPlan();
    setImportFeasibility(null);
    setActualGapWeek(null);
  };

  const runDiff = async () => {
    resetPlan();
    setImportFeasibility(null);
    setActualGapWeek(null);
    // ❶ 訪問(smart) → イベント を直列で取得 (RPA は単一スロットのため並列不可)。
    // 片方が失敗しても他方は続行し、失敗側は Alert / eventsError で明示する。
    // イベントのみモードでは訪問取得を丸ごとスキップする (訪問盤面に一切触れない)。
    let visitsOk = false;
    if (!eventsOnly) {
      try {
        const plan = await smartPreview.mutateAsync({ weekStart: weekStartStr });
        // 待っている間にイベントのみへ切り替えたら、訪問の結果は出さない。
        if (!eventsOnlyRef.current) {
          setSmartPlan(plan);
          visitsOk = true;
        }
      } catch (e) {
        // 画面を離れた = この画面ではもう何も始めない (戻れば読み込みを再開できる)。
        if (isSmartPreviewDetached(e)) return;
        // エラーは Alert で表示。イベント取得は続行する。
      }
    }
    await loadEvents(visitsOk);
  };

  /** 訪問の読み込みだけをやり直す (失敗 Alert の「もう一度読み込む」)。イベントの結果は残す。 */
  const retrySmartPreview = async () => {
    setApplyError(null);
    setApplyRetryable(false);
    try {
      const plan = await smartPreview.mutateAsync({ weekStart: weekStartStr });
      if (!eventsOnlyRef.current) {
        setSmartPlan(plan);
        setRestoredAt(null);
      }
    } catch {
      // エラーは Alert で表示する。
    }
  };

  /**
   * 職員が保存した CSV を読む。カイポケは呼ばず、イベントも読まない。
   * 失敗はファイルを選ぶ欄に出すので、ここでは止めるだけ。
   */
  const [readingCsv, setReadingCsv] = useState(false);
  const readManualCsv = async (read: (week: string) => Promise<SmartInboundPreviewStatus>) => {
    resetPlan();
    setImportFeasibility(null);
    setActualGapWeek(null);
    setReadingCsv(true);
    try {
      const status = await read(weekStartStr);
      resumedJobIds.current.add(status.jobId);
      if (status.preview) setSmartPlan(status.preview);
    } catch {
      // 理由は ManualCsvSection が出す。
    } finally {
      setReadingCsv(false);
    }
  };

  const manualCsv = smartPlan?.manualCsv ?? null;

  const runApply = async (confirmShrink = false) => {
    // イベントのみモードでは訪問 apply を実行しない (smartPlan はモード切替で
    // 破棄されるため通常 null だが、二重の安全のためモードでも封じる)
    const hasVisitTarget = !eventsOnly && smartPlan !== null;
    const hasEventTarget = (eventsPlan?.changes.length ?? 0) > 0;
    if (!hasVisitTarget && !hasEventTarget) return;
    setConfirm(false);
    setApplyError(null);
    setApplyRetryable(false);
    setImportFeasibility(null);
    setActualGapWeek(null);
    const parts: string[] = [];
    let failed = false;
    let feasibility: ImportFeasibility | null = null;

    // 訪問 (smart: 差分=実績日・置換=クリーン日を単一トランザクションで)
    if (hasVisitTarget) {
      try {
        const res = await applySmart.mutateAsync({
          weekStart: weekStartStr,
          sheetId: smartPlan?.sheetId ?? null,
          dryRun: false,
          ...(manualCsv
            ? {
                previewJobId: manualCsv.previewJobId,
                confirmShrink: manualCsv.warnings.length > 0 && confirmShrink,
              }
            : {}),
        });
        if (res.diff) {
          parts.push(
            `実績日(差分): キャンセル ${res.diff.cancelled} / 更新 ${res.diff.updated} / 追加 ${res.diff.added}` +
              (res.diff.failed > 0 ? ` / 失敗 ${res.diff.failed}` : ''),
          );
        }
        if (res.replace) {
          parts.push(
            `置換: 削除 ${res.replace.wiped} / 挿入 ${res.replace.inserted}` +
              (res.replace.skipped.length > 0 ? ` / 対象外 ${res.replace.skipped.length}` : ''),
          );
        }
        feasibility = res.feasibility ?? null;
        setImportFeasibility(feasibility);
        // 今日までの日を含む週なら、カイポケの実績とのずれを確かめる (失敗しても取り込みは済んでいる)。
        // 確かめはカイポケを読むので、保存した CSV から取り込んだときはしない。
        if (!manualCsv && weekStart.getTime() <= Date.now()) setActualGapWeek(weekStartStr);
      } catch (e) {
        failed = true;
        if (e instanceof ApiError && e.status === 409 && apiErrorMessage(e) === 'kaipoke busy') {
          // 本番 2026-10-02: ❶直後のイベント読み込み (RPA 約 30 秒) と重なった。
          setApplyRetryable(true);
          setApplyError(
            'カイポケが別の読み込み中でした（イベントの読み込みなど）。何も取り込んでいません。1 分ほど待ってから、もう一度「❸ らく助へ取り込む」を押してください',
          );
          return;
        }
        // `e.message` は "API 422 Unprocessable Entity (/api/v1/...)" という機械向け
        // 文字列で、理由 (BE の detail) は body 側にある。現場が読めるのは detail の方。
        setApplyError(apiErrorMessage(e, '取り込みに失敗しました'));
      }
    }

    // 訪問 apply が失敗したらイベント apply へ進まない (2026-09-16 A-3)。
    // 訪問だけ落ちてイベントだけ入る「部分適用」を作らない — カイポケとらく助の
    // 週が中途半端にズレ、成功トーストで気付けなくなる (調査 §5)。
    if (failed) {
      return;
    }

    // イベント (週丸ごと・プレビューの changes をエコーバック)
    if (hasEventTarget && eventsPlan) {
      try {
        const res = await applyEvents.mutateAsync({
          weekStart: weekStartStr,
          dryRun: false,
          changes: eventsPlan.changes,
        });
        // イベントの取り込みで新しく出た無理・注意 (訪問の分と合わせて出す)。
        feasibility = mergeImportFeasibility(feasibility, res.feasibility ?? null);
        setImportFeasibility(feasibility);
        parts.push(
          `イベント: 追加 ${res.added} / 更新 ${res.updated} / 削除 ${res.deleted}` +
            (res.absorbed > 0 ? ` / 引き継ぎ ${res.absorbed}` : '') +
            (res.failed > 0 ? ` / 失敗 ${res.failed}` : ''),
        );
      } catch (e) {
        failed = true;
        // 訪問は既に適用済み = 取り消せない。何が入ったかを Alert 本文に含めないと
        // 「全部失敗した」と誤読され、二重取り込みを誘発する (2026-09-16 A-3)。
        const applied = parts.length > 0 ? `訪問は適用済み（${parts.join(' ｜ ')}）。` : '';
        setApplyError(
          `${applied}イベントの取込に失敗: ${apiErrorMessage(e, 'イベントの取り込みに失敗しました')}`,
        );
      }
    }

    // 部分失敗で成功トーストを出さない — 数秒で消える成功表示が、画面に残る
    // Alert より先に目に入ると「取り込めた」と誤認される (2026-09-16 A-3)。
    if (!failed && parts.length > 0) {
      const feasNote =
        feasibility && feasibility.ok && feasibility.hardCount + feasibility.softCount > 0
          ? ` ｜ 新しく出た 無理 ${feasibility.hardCount}・注意 ${feasibility.softCount}`
          : '';
      toast.success(`取り込み完了 — ${parts.join(' ｜ ')}${feasNote}`);
    }
    if (!failed) {
      resetPlan();
    }
  };

  const hasEventChanges = (eventsPlan?.changes.length ?? 0) > 0;
  const fetching = smartPreview.isPending || eventsPreview.isPending || readingCsv;
  const applying = applySmart.isPending || applyEvents.isPending;
  const canApply = smartPlan !== null || hasEventChanges;

  return {
    busy,
    blocked,
    credentialsConfigured,
    weekOffset,
    weekStart,
    currentElig,
    eligible,
    canGoNext,
    changeWeek,
    goToThisWeek,
    // smart 取り込み
    smartPreview,
    retrySmartPreview,
    readManualCsv,
    readingCsv,
    /** 表示中の結果が保存した CSV のものなら、その中身 (月と件数・保存した時刻・警告) */
    manualCsv,
    /** 画面へ戻って、実行中だった訪問の読み込みの待ち受けを再開している */
    resumed,
    /** 表示中の訪問の結果が「離れている間に完了したもの」なら、その読み込み時刻 (ISO) */
    restoredAt,
    applySmart,
    smartPlan,
    sheetId,
    itemsQuery,
    items,
    // イベント (個別業務)
    eventsPreview,
    applyEvents,
    eventsPlan,
    eventsError,
    applyError,
    applyRetryable,
    /** 取り込みで新しく出た無理・注意 (成功後も画面に残す) */
    importFeasibility,
    /** 実績だけ時刻が変わった訪問を確かめる週 (取り込みの後だけ) */
    actualGapWeek,
    hasEventChanges,
    // 取り込み対象モード (③イベントのみ取込)
    eventsOnly,
    setEventsOnly,
    // 操作
    confirm,
    setConfirm,
    runDiff,
    runApply,
    fetching,
    applying,
    canApply,
    // 取り込み前に戻す
    snapshots,
    restoreSnapshot,
    restoring: restoreMut.isPending,
    // 直近の取り込み履歴
    inboundHistory,
  };
}

export type InboundVm = ReturnType<typeof useInbound>;
