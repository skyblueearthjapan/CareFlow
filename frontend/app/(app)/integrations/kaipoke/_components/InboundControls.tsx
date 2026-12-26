'use client';

/**
 * InboundControls — 「困ったとき」の［入れ替えて取り込む］(smart-inbound・2026-07-26 →
 * 連携の画面の並べ直し renkei-page-redesign §3-4・12/5)。
 *
 * モード選択なしの 2 段: ［カイポケを読んで確かめる］→［⇩ 入れ替えて取り込む］。
 * システムが日単位で自動判別する (打刻あり日=🔒変わった分だけ・なし日=丸ごと入れ替え)。
 * イベント (個別業務) も同じボタンに相乗り。状態・ハンドラは useInbound が持つ。
 * 確かめの窓では、変わる件数を打ち込むまで［取り込む］を押せない (PO 12/5)。
 *
 * InboundSnapshotList：「困ったとき」の［この時点に戻す］(取り込み・週のコピーの前の写し)。
 */
import { useState } from 'react';
import { Input } from '@/components/ui/input';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import type {
  EventsInboundChange,
  EventsInboundPreview,
  SmartInboundPreview,
} from '@/lib/schemas/integration';

import { sinceLabel } from '@/components/integrations/KaipokeHumanCheck';
import { SyncReportButton } from '@/components/integrations/SyncReportButton';
import { EventVisitConflictNotice } from '@/components/schedule/v2/EventVisitConflictNotice';
import { ActualGapPanel } from './ActualGapPanel';
import { ImportFeasibilityPanel } from './ImportFeasibilityPanel';
import { ManualCsvSection } from './ManualCsvSection';
import { type InboundVm, fmtDayLabel, fmtRelativeWeek, fmtWeekLabel } from './useInbound';

const EVENT_ACTION_META: Record<string, { label: string; cls: string }> = {
  add: { label: '追加', cls: 'bg-info-bg text-info' },
  update: { label: '変更', cls: 'bg-warning-bg text-warning-strong' },
  // 同内容の手入力イベントを引き継ぐ (新しい行は作らない = 二重表示にならない)
  absorb: { label: '引き継ぎ', cls: 'bg-bg-muted text-text-secondary' },
  delete: { label: '削除', cls: 'bg-error-bg text-error' },
};

/** ISO 日時 → 'HH:MM' (端末の時刻で表示)。読めなければ '--:--'。 */
function fmtClock(iso: string): string {
  // BE はタイムゾーン無しの UTC で返すことがあるので、無ければ UTC とみなす。
  const d = new Date(/([zZ]|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return '--:--';
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/** 取り込みで変わる件数 (確かめの窓で打ち込む数)。訪問の入れ替え・変わった分と、イベントの行。 */
export function inboundAffectedCount(
  smartPlan: SmartInboundPreview | null,
  eventsPlan: EventsInboundPreview | null,
): number {
  let n = 0;
  if (smartPlan) {
    if (smartPlan.replace) n += smartPlan.replace.wiped + smartPlan.replace.inserted;
    const d = smartPlan.diffSummary ?? {};
    n += (d.add ?? 0) + (d.delete ?? 0) + (d.edit ?? 0) + (d.date_change ?? 0);
  }
  if (eventsPlan) n += eventsPlan.changes.length;
  return n;
}

/** 写しの一覧 (この時点に戻す)。打刻のある週は戻せないことを先に書く。 */
export function InboundSnapshotList({ vm }: { vm: InboundVm }) {
  const { snapshots, restoreSnapshot, restoring, busy, fetching, applying } = vm;
  return (
    <div className="space-y-2" data-testid="inbound-snapshot-section">
      <p className="text-sm text-text-secondary">
        取り込む前・週のコピーの前に、らく助の予定の写しを自動で残しています（最近 5
        回分）。間違えたときは、ここから戻せます。カイポケは変わりません。
        <span className="font-medium text-text-primary">
          打刻の記録がある週は戻せません（打刻を守るため）。
        </span>
      </p>
      {snapshots.length === 0 ? (
        <p className="text-sm text-text-muted">まだ写しはありません。</p>
      ) : (
        <ul className="space-y-1">
          {snapshots.map((sn) => {
            const taken = new Date(sn.createdAt);
            const label = `${taken.getMonth() + 1}/${taken.getDate()} ${String(taken.getHours()).padStart(2, '0')}:${String(taken.getMinutes()).padStart(2, '0')}`;
            return (
              <li key={sn.id} className="flex flex-wrap items-center gap-2 text-sm">
                <span className="tnum font-medium text-text-primary">{label}</span>
                <span className="text-text-muted">
                  {/* 週のコピー (copy-week-design-2026-09-30.md) も同じ仕組みで保存する */}
                  {sn.kind === 'copy_week' ? '週のコピーの前' : '取り込む前'}・訪問 {sn.visitsCount}{' '}
                  件{sn.restoredAt ? '（この時点へ戻したことがあります）' : ''}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-7 px-2 text-xs"
                  disabled={restoring || busy || fetching || applying}
                  onClick={() => void restoreSnapshot(sn.id, label)}
                  data-testid={`inbound-snapshot-restore-${sn.id}`}
                >
                  {restoring ? '戻しています…' : 'この時点に戻す'}
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function InboundControls({
  vm,
  typeCount = true,
}: {
  vm: InboundVm;
  /** 確かめの窓で、変わる件数の打ち込みを求めるか (前の画面では求めない・PO 12/7)。 */
  typeCount?: boolean;
}) {
  const {
    busy,
    blocked,
    readingCsv,
    manualCsv,
    credentialsConfigured,
    weekOffset,
    weekStart,
    eligible,
    canGoNext,
    changeWeek,
    goToThisWeek,
    smartPreview,
    retrySmartPreview,
    resumed,
    restoredAt,
    smartPlan,
    eventsPlan,
    eventsError,
    applyError,
    applyRetryable,
    importFeasibility,
    hasEventChanges,
    eventsOnly,
    setEventsOnly,
    confirm,
    setConfirm,
    runDiff,
    runApply,
    fetching,
    applying,
    canApply,
    inboundHistory,
  } = vm;
  // 確かめの窓で打ち込んだ件数。窓を開くたびに空へ戻す。
  const [typedCount, setTypedCount] = useState('');
  // 保存した CSV で予定が大きく減るとき、カイポケの画面で確かめた印。窓を開くたびに外す。
  const [shrinkChecked, setShrinkChecked] = useState(false);
  const shrinkOk = !manualCsv?.warnings.length || shrinkChecked;
  const affected = inboundAffectedCount(smartPlan, eventsPlan);
  const countOk = !typeCount || affected === 0 || typedCount.trim() === String(affected);
  // ボタンと確かめの窓の言葉は、その週で実際にすることに合わせる
  // (イベントだけ・打刻のある日だけの週は、丸ごと入れ替えない)。
  const action: 'replace' | 'diff' | 'events' =
    !eventsOnly && smartPlan ? (smartPlan.replaceDays.length > 0 ? 'replace' : 'diff') : 'events';
  const ACTION_TEXT = {
    replace: {
      button: '⇩ 入れ替えて取り込む',
      title: '打刻のない日を、カイポケの内容で丸ごと入れ替えます（打刻のある日は変わった分だけ）',
      confirm: 'カイポケの内容で入れ替えて取り込みますか？',
    },
    diff: {
      button: '⇩ 変わった分を取り込む',
      title: 'この週は打刻のある日だけなので、行を残したまま変わった分だけを取り込みます',
      confirm: '変わった分を取り込みますか？',
    },
    events: {
      button: '⇩ イベントを取り込む',
      title: 'イベント（個別業務）だけを取り込みます。訪問の予定には触れません',
      confirm: 'イベントを取り込みますか？',
    },
  }[action];

  return (
    <div className="flex flex-col">
      {/* ── ヘッダー ── */}
      <p className="mb-4 text-sm text-text-secondary">
        <strong className="text-text-primary">
          打刻のない日を、カイポケの内容で丸ごと入れ替えます。訪問を新しく作るので、ピンと新人の同行が外れます。
        </strong>
        打刻のある日は（🔒）行を残したまま、変わった分だけ取り込みます。どちらにするかは、らく助が日ごとに決めます。
      </p>

      {/* 接続設定未完了の案内 */}
      {!credentialsConfigured && (
        <div className="mb-4 rounded-md border border-amber-500/50 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          先に右上の［設定］→［接続設定］を済ませてください。
        </div>
      )}

      {/* ── 週送りナビ（過去・未来とも無制限 / 2026-08-09 開放） ── */}
      <div className="mb-5">
        <p className="mb-2 text-xs font-medium text-text-secondary">週</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => changeWeek(-1)}
            disabled={fetching || applying || busy}
            data-testid="inbound-week-prev"
          >
            ◀ 前の週
          </Button>
          <span
            className="inline-flex items-center gap-2 rounded-md border border-border-default bg-bg-base px-3 py-1.5 text-sm"
            data-testid="inbound-week-label"
          >
            <span
              className={[
                'rounded px-1.5 py-0.5 text-xs font-medium',
                weekOffset === 0
                  ? 'bg-brand-primary text-white'
                  : weekOffset > 0
                    ? 'bg-info-bg text-info'
                    : 'bg-bg-muted text-text-secondary',
              ].join(' ')}
            >
              {fmtRelativeWeek(weekOffset)}
            </span>
            <span className="font-medium tabular-nums text-text-primary">
              {fmtWeekLabel(weekStart)}
            </span>
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => changeWeek(1)}
            disabled={!canGoNext || fetching || applying || busy}
            data-testid="inbound-week-next"
          >
            次の週 ▶
          </Button>
          {weekOffset !== 0 && (
            <button
              type="button"
              onClick={goToThisWeek}
              disabled={fetching || applying || busy}
              className="text-xs text-text-secondary underline underline-offset-2 hover:text-text-primary"
            >
              今週へ戻る
            </button>
          )}
        </div>
        <p className="mt-2 text-xs text-text-muted">
          過ぎた週もこれからの週も取り込めます（過ぎた週はカイポケに請求の元として残っています。
          これからの週は、カイポケに入れた予定をらく助へ移せます）。
        </p>
        {/* 未来週専用の警告 (2026-08-09 開放とセットの安全装置)。 */}
        {weekOffset > 0 && !eventsOnly && (
          <p
            className="mt-1 rounded-md border border-amber-500/50 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900"
            data-testid="inbound-future-week-warning"
          >
            ⚠
            これからの週です。カイポケの内容でらく助のこの週の予定を上書きします（消える・取り消しになる予定があります）。
            カイポケにこの週の予定が入っているかを確かめてから取り込んでください。
            取り込む直前の予定は毎回自動で写しを残すので、間違えたときは下の「この時点に戻す」で戻せます。
          </p>
        )}
      </div>

      {/* ── 取り込む対象 (③イベントのみ取込・kaipoke-event-two-way-design.md) ── */}
      <div className="mb-5">
        <p className="mb-2 text-xs font-medium text-text-secondary">取り込む対象</p>
        <div className="inline-flex overflow-hidden rounded-md border border-border-default text-xs font-medium">
          <button
            type="button"
            onClick={() => setEventsOnly(false)}
            aria-pressed={!eventsOnly}
            disabled={fetching || applying || busy}
            data-testid="inbound-target-both"
            className={
              !eventsOnly
                ? 'bg-brand-primary px-3 py-1.5 text-white'
                : 'bg-bg-base px-3 py-1.5 text-text-secondary hover:bg-bg-muted disabled:opacity-50'
            }
          >
            訪問＋イベント
          </button>
          <button
            type="button"
            onClick={() => setEventsOnly(true)}
            aria-pressed={eventsOnly}
            disabled={fetching || applying || busy}
            data-testid="inbound-target-events-only"
            className={
              eventsOnly
                ? 'bg-brand-primary px-3 py-1.5 text-white'
                : 'bg-bg-base px-3 py-1.5 text-text-secondary hover:bg-bg-muted disabled:opacity-50'
            }
          >
            イベントのみ
          </button>
        </div>
        {eventsOnly && (
          <p className="mt-1.5 text-xs text-text-muted" data-testid="inbound-events-only-note">
            イベント（個別業務）だけを取り込みます。<b>訪問の予定には触れません</b>。
            読むのがイベントだけなので、かかる時間も半分ほどです。
          </p>
        )}
      </div>

      {/* ── 操作エリア（eligible でない場合はグレーアウト） ── */}
      <div className={eligible ? '' : 'pointer-events-none opacity-40'}>
        {/* カイポケを読んで確かめる（訪問 → イベントを直列で読む） */}
        <div className="mb-5 space-y-2">
          <Button
            size="sm"
            onClick={() => void runDiff()}
            disabled={!credentialsConfigured || !eligible || fetching || busy || blocked}
          >
            {fetching && !readingCsv
              ? eventsOnly
                ? 'イベントを読んでいます…'
                : smartPreview.isPending
                  ? '訪問を読んでいます…（1/2）'
                  : 'イベントを読んでいます…（2/2）'
              : eventsOnly
                ? 'カイポケを読んで確かめる（イベントのみ）'
                : 'カイポケを読んで確かめる（訪問＋イベント）'}
          </Button>
          {fetching && !readingCsv && (
            <p className="text-xs text-text-muted" role="status">
              {smartPreview.isPending
                ? `${resumed ? '前回の読み込みを再開しました。' : ''}カイポケから予定を読み込んでいます（1〜2 分かかることがあります）。この画面を離れても読み込みは続きます。`
                : 'カイポケからイベント（個別業務）を読んでいます。1 分ほどかかります。'}
            </p>
          )}
          {smartPreview.isError && !smartPreview.isPending && !manualCsv && (
            <Alert variant="destructive">
              <AlertTitle>訪問を読めませんでした</AlertTitle>
              <AlertDescription>
                <span className="whitespace-pre-line">
                  {apiErrorMessage(smartPreview.error, '不明なエラー')}
                </span>
                <div className="mt-2">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => void retrySmartPreview()}
                    disabled={
                      !credentialsConfigured || !eligible || fetching || applying || busy || blocked
                    }
                  >
                    もう一度読み込む
                  </Button>
                </div>
              </AlertDescription>
            </Alert>
          )}
          {eventsError && (
            <Alert variant="destructive">
              <AlertTitle>イベント（個別業務）を読めませんでした</AlertTitle>
              <AlertDescription>
                {eventsError}
                {smartPlan ? ' — 訪問は読めたので、訪問だけ取り込めます。' : ''}
              </AlertDescription>
            </Alert>
          )}

          {/* 画面へ戻ったとき、離れている間に完了していた結果 (PO 決定 2026-10-01) */}
          {smartPlan && restoredAt && (
            <div
              className="flex flex-wrap items-center gap-2 text-xs text-text-secondary"
              data-testid="smart-restored-note"
            >
              <span>{fmtClock(restoredAt)} に読み込んだ結果です</span>
              {!manualCsv && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void runDiff()}
                  disabled={
                    !credentialsConfigured || !eligible || fetching || applying || busy || blocked
                  }
                >
                  もう一度読む
                </Button>
              )}
            </div>
          )}

          {/* 保存した CSV から (カイポケへはつながない・イベントは入っていない) */}
          {!eventsOnly && <ManualCsvSection vm={vm} />}

          {/* 読んだ結果 */}
          {manualCsv && (
            <div className="space-y-2" data-testid="manual-csv-result">
              <p className="text-xs text-text-secondary">
                保存した CSV を読んだ結果です（
                {manualCsv.months
                  .map(
                    (m) =>
                      `${Number(m.month.slice(5, 7))}月分 ${m.rows} 件・` +
                      (sinceLabel(m.savedAt)
                        ? `${sinceLabel(m.savedAt)} に保存`
                        : '保存した時刻は不明'),
                  )
                  .join('、')}
                、この週 {manualCsv.weekRows}{' '}
                件）。月・件数・保存した時刻が合っているかを確かめてください。イベントは含みません。
              </p>
              {manualCsv.warnings.length > 0 && <CsvWarning warnings={manualCsv.warnings} />}
            </div>
          )}
          {smartPlan && <SmartPlanPanel plan={smartPlan} />}
        </div>

        {/* イベント（個別業務）差分 */}
        {eventsPlan && <EventsPlanSection plan={eventsPlan} />}

        {/* 入れ替えて取り込む */}
        {(smartPlan !== null || eventsPlan !== null) && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="destructive"
                size="sm"
                onClick={() => {
                  setTypedCount('');
                  setShrinkChecked(false);
                  setConfirm(true);
                }}
                disabled={
                  // 保存した CSV からの取り込みは、カイポケへつながない。
                  (!credentialsConfigured && !manualCsv) ||
                  !canApply ||
                  fetching ||
                  applying ||
                  busy ||
                  (blocked && !manualCsv) ||
                  (!!applyError && !applyRetryable)
                }
                data-testid="smart-apply-button"
                title={ACTION_TEXT.title}
              >
                {applying ? '取り込んでいます…' : ACTION_TEXT.button}
              </Button>
              {/* 読む操作の後半 (イベントの読み込み) が終わるまでは押せない — 読み込み中は
                  カイポケが塞がっていて、押すと kaipoke busy で落ちる (本番 2026-10-02)。 */}
              {fetching && canApply && (
                <span className="text-xs text-text-muted" data-testid="smart-apply-wait">
                  読み込みが終わると押せます
                </span>
              )}
              {!canApply && (
                <span className="text-xs text-text-muted">取り込む対象がありません</span>
              )}
            </div>
            {/* 取り込みの失敗は toast ではなく画面に残す (2026-09-16 A-3)。
                訪問が失敗した時点でイベントの取り込みも実行していない。
                失敗後は取り込むを押せなくする — 古い読み取り結果 (sheetId / changes) のまま
                再実行すると、カイポケ側が既に動いている場合に二重適用になる。 */}
            {applyError && (
              <Alert variant="destructive" data-testid="smart-apply-error">
                <AlertTitle>取り込みに失敗しました</AlertTitle>
                <AlertDescription>
                  {applyError}
                  {!applyRetryable &&
                    (manualCsv
                      ? ' — CSV をもう一度読み込んでから、取り込んでください'
                      : ' — ［カイポケを読んで確かめる］をもう一度押してから、取り込んでください')}
                </AlertDescription>
              </Alert>
            )}
          </div>
        )}
      </div>

      {/* ── 取り込み後の確認 (新しく出た無理・注意)。成功後も次の読み込みまで残す ── */}
      <ImportFeasibilityPanel feasibility={importFeasibility} />

      {/* ── 取り込みの後: カイポケで実績だけ時刻が変わっている訪問 (今日までの日を含む週だけ) ── */}
      {vm.actualGapWeek ? <ActualGapPanel weekStart={vm.actualGapWeek} /> : null}

      {/* ── 確認ダイアログ ── */}
      {/* ── 直近の取り込み (PO 要望 2026-08-09: どの週を取り込んだかを枠内で見える化)。
          高さは中身に任せる (h-full にすると、CSV の欄を開いたとき下の欄に重なる)。 ── */}
      {inboundHistory.length > 0 && (
        <div className="border-t border-border-default pt-3" data-testid="inbound-history-section">
          <p className="mb-2 text-xs font-medium text-text-secondary">最近の取り込み</p>
          <ul className="space-y-1.5">
            {inboundHistory.map((h) => {
              const at = new Date(h.at);
              const atLabel = `${at.getMonth() + 1}/${at.getDate()} ${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
              const mon = new Date(h.weekStart + 'T00:00:00');
              return (
                <li key={h.id} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
                  <span className="tnum shrink-0 text-text-muted">{atLabel}</span>
                  <span className="tnum min-w-0 flex-1 truncate font-medium text-text-primary">
                    {fmtWeekLabel(mon)} の週
                  </span>
                  <span className="text-text-secondary">{h.opLabel}</span>
                  <span
                    className={
                      h.status === 'failed'
                        ? 'font-bold text-error'
                        : h.status === 'completed'
                          ? 'text-success'
                          : 'text-text-muted'
                    }
                  >
                    {h.status === 'completed'
                      ? '済み'
                      : h.status === 'failed'
                        ? '失敗'
                        : h.status === 'running'
                          ? '動いています'
                          : '待っています'}
                  </span>
                  {/* 失敗の理由 (2026-09-16 A-2: 422 も履歴に残るようになった) */}
                  {h.status === 'failed' && h.error && (
                    <span
                      className="w-full truncate text-text-secondary"
                      title={h.error}
                      data-testid="inbound-history-error"
                    >
                      {h.error}
                    </span>
                  )}
                  {/* 取り込み結果を A4 の報告書で開く (完了ジョブのみ) */}
                  {h.reportable && (
                    <SyncReportButton
                      jobId={h.id}
                      label="A4"
                      className="h-6 shrink-0 px-2 text-[11px]"
                    />
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <Dialog open={confirm} onOpenChange={(o) => !o && setConfirm(false)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{ACTION_TEXT.confirm}</DialogTitle>
            <DialogDescription className="space-y-2">
              <span className="block">
                週：{' '}
                <span className="font-medium text-text-primary">{fmtWeekLabel(weekStart)}</span>
              </span>
              {smartPlan && smartPlan.protectedDays.length > 0 && (
                <span className="block">
                  🔒実績のある日（{smartPlan.protectedDays.map(fmtDayLabel).join('・')}）:{' '}
                  <span className="font-medium text-text-primary">
                    行を残したまま、変わった分だけ取り込みます（打刻の記録は守ります）
                  </span>
                </span>
              )}
              {smartPlan && smartPlan.replaceDays.length > 0 && smartPlan.replace && (
                <>
                  <span className="block">
                    入れ替える日（{smartPlan.replaceDays.map(fmtDayLabel).join('・')}）:{' '}
                    <span className="font-medium text-text-primary">
                      らく助の {smartPlan.replace.wiped} 件を削除 → カイポケの{' '}
                      {smartPlan.replace.inserted} 件で入れ替え
                    </span>
                  </span>
                  <span className="block font-medium text-error">
                    ⚠
                    入れ替える日のらく助の訪問の予定は、すべて消えることがあります。ピンと新人の同行も外れます。
                  </span>
                </>
              )}
              {manualCsv && (
                <span className="block">
                  保存した CSV
                  から取り込みます。イベントは含みません（らく助のイベントは変わりません）。
                </span>
              )}
              {hasEventChanges && eventsPlan && (
                <span className="block">
                  イベント:{' '}
                  <span className="font-medium text-text-primary">
                    追加 {eventsPlan.adds} / 変更 {eventsPlan.updates} / 削除 {eventsPlan.deletes}
                    {eventsPlan.absorbs > 0 ? ` / 引き継ぎ ${eventsPlan.absorbs}` : ''}
                    （週全体）
                  </span>
                </span>
              )}
              {eventsPlan && (eventsPlan.pendingKaipokeDeletes ?? 0) > 0 && (
                <span
                  className="block text-text-secondary"
                  data-testid="confirm-event-pending-deletes"
                >
                  {`らく助で消したイベント ${eventsPlan.pendingKaipokeDeletes} 件は、カイポケから消す予定のため取り込みません（職員スケジュールの［カイポケへ送る］で消します）`}
                </span>
              )}
              {eventsPlan && (eventsPlan.kaipokeDeletesNotFound ?? 0) > 0 && (
                <span
                  className="block text-text-secondary"
                  data-testid="confirm-event-deletes-not-found"
                >
                  {`カイポケから消す予定のイベント ${eventsPlan.kaipokeDeletesNotFound} 件は、カイポケに見当たりません（［カイポケへ送る］で送ると済みになります）`}
                </span>
              )}
              {eventsPlan && (eventsPlan.uncoveredDays?.length ?? 0) > 0 && (
                <span
                  className="block font-medium text-warning-strong"
                  data-testid="confirm-event-uncovered"
                >
                  ⚠ {eventsPlan.uncoveredDays.map((d) => d.slice(5).replace('-', '/')).join('・')}{' '}
                  はカイポケの表示週に含まれないため、イベントは対象外です（追加・削除しません）
                </span>
              )}
              {hasEventChanges && eventsPlan && (eventsPlan.conflicts?.length ?? 0) > 0 && (
                <span
                  className="block font-medium text-warning-strong"
                  data-testid="confirm-event-conflicts"
                >
                  ⚠ 訪問と重なるイベントが {eventsPlan.conflicts?.length} 件あります
                  （取り込み後に警告一覧をご確認ください）
                </span>
              )}
              {eventsOnly && (
                <span
                  className="block font-medium text-text-primary"
                  data-testid="confirm-events-only"
                >
                  イベントだけを取り込みます。訪問の予定には触れません。
                </span>
              )}
              {weekOffset > 0 && !eventsOnly && (
                <span className="block font-medium text-error" data-testid="confirm-future-week">
                  ⚠
                  これからの週への取り込みです。らく助のこの週の予定は、カイポケの内容で上書きします。
                </span>
              )}
              <span className="block text-error">
                らく助の予定に書き込みます。元に戻すボタンはありません（定期のパターンは変わりません）。
              </span>
              {!eventsOnly && (
                <span className="block text-text-secondary">
                  取り込む直前の予定は自動で写しを残します。間違えたときは「この時点に戻す」で戻せます（打刻の記録がある週を除く）。
                </span>
              )}
            </DialogDescription>
          </DialogHeader>
          {affected > 0 && (
            <div className="space-y-1.5 rounded-md border border-error bg-error-bg px-3 py-2 text-sm">
              <p className="text-text-primary">
                変わる件数は{' '}
                <span className="tnum font-bold" data-testid="inbound-confirm-expected">
                  {affected}
                </span>{' '}
                件です。{typeCount && '続けるときは、この件数を打ち込んでください。'}
              </p>
              {typeCount && (
                <label className="flex items-center gap-2">
                  <Input
                    inputMode="numeric"
                    value={typedCount}
                    onChange={(e) => setTypedCount(e.target.value)}
                    aria-label="変わる件数"
                    className="h-8 w-24"
                    data-testid="inbound-confirm-count"
                  />
                  件
                </label>
              )}
            </div>
          )}
          {manualCsv && manualCsv.warnings.length > 0 && (
            <div className="space-y-2">
              <CsvWarning warnings={manualCsv.warnings} />
              <label className="flex items-center gap-2 text-sm font-medium text-text-primary">
                <Checkbox
                  checked={shrinkChecked}
                  onCheckedChange={(v) => setShrinkChecked(v === true)}
                  data-testid="manual-csv-shrink-check"
                />
                カイポケの画面と見比べて、この CSV の内容で合っていることを確かめました
              </label>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(false)}>
              やめる
            </Button>
            <Button
              variant="destructive"
              disabled={applying || !countOk || !shrinkOk}
              onClick={() => void runApply(shrinkChecked)}
            >
              取り込む
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** 保存した CSV が違うものらしいときの強い警告 (絞った・古い・ほかの月の CSV を止める)。 */
function CsvWarning({ warnings }: { warnings: { key: string; message: string }[] }) {
  return (
    <Alert variant="destructive" data-testid="manual-csv-shrink">
      <AlertTitle>この CSV で合っているか、確かめてください</AlertTitle>
      <AlertDescription>
        <p>
          職員や担当で絞った CSV・古い CSV・ほかの月の CSV かもしれません。このまま取り込むと、CSV
          に無い予定がらく助から消えます。
        </p>
        <ul className="ml-5 list-disc">
          {warnings.map((w) => (
            <li key={w.key}>{w.message}</li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}

/** ❷ 統合プレビュー: 日別の自動判別バッジ + 差分/置換のサマリ。 */
function SmartPlanPanel({ plan }: { plan: SmartInboundPreview }) {
  const diff = plan.diffSummary;
  return (
    <div className="space-y-2" data-testid="smart-plan-panel">
      {/* 日別バッジ (なぜその方式なのかが見える) */}
      <div className="flex flex-wrap items-center gap-1.5">
        {plan.protectedDays.map((d) => (
          <span
            key={d}
            className="inline-flex items-center gap-1 rounded border border-info/40 bg-info-bg px-2 py-0.5 text-[11px] font-medium text-info"
            title="打刻の記録があるため、行を残したまま変わった分だけ取り込みます"
          >
            🔒 {fmtDayLabel(d)} 変わった分
          </span>
        ))}
        {plan.replaceDays.map((d) => (
          <span
            key={d}
            className="inline-flex items-center gap-1 rounded border border-border-default bg-bg-muted px-2 py-0.5 text-[11px] font-medium text-text-secondary"
            title="打刻の記録がないため、カイポケの内容で丸ごと入れ替えます"
          >
            {fmtDayLabel(d)} 入れ替え
          </span>
        ))}
      </div>

      {/* 打刻のある日 (変わった分) のまとめ */}
      {plan.protectedDays.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs font-medium text-text-secondary">打刻のある日の変わった分:</span>
          <SummaryChip label="キャンセル候補" value={diff.delete ?? 0} tone="error" />
          <SummaryChip
            label="時間変更"
            value={(diff.edit ?? 0) + (diff.date_change ?? 0)}
            tone="warning"
          />
          <SummaryChip label="カイポケのみ" value={diff.add ?? 0} tone="success" />
          {(diff.unresolved_patient ?? 0) > 0 && (
            <SummaryChip label="要確認" value={diff.unresolved_patient ?? 0} tone="warning" />
          )}
          {/* 入口ガード Phase 2 (設計 §3-3): 非稼働患者の行は取り込まない
              (既定でチェックを外して返る)。何件外れたかをサマリに出して隠さない。 */}
          {(diff.inactive_patient ?? 0) > 0 && (
            <SummaryChip
              label="非稼働患者"
              value={diff.inactive_patient ?? 0}
              tone="warning"
              testId="inbound-summary-inactive-patient"
            />
          )}
          {/* 打刻済みの訪問はカイポケに無くても取り消さない (2026-10-01)。
              取り込み後も「要確認」として残るので、件数を先に見せる。 */}
          {(diff.checked_in_delete ?? 0) > 0 && (
            <SummaryChip
              label="打刻済みのため取り消しません（要確認）"
              value={diff.checked_in_delete ?? 0}
              tone="warning"
              testId="inbound-summary-checked-in-delete"
            />
          )}
          {/* 打刻済みの訪問は別の日へも動かさない (日付変更も同じく要確認)。 */}
          {(diff.checked_in_move ?? 0) > 0 && (
            <SummaryChip
              label="打刻済みのため日付を動かしません（要確認）"
              value={diff.checked_in_move ?? 0}
              tone="warning"
              testId="inbound-summary-checked-in-move"
            />
          )}
          {/* 予定外の訪問がカイポケの予定と一致 → 予定として扱う (2026-10-01)。 */}
          {(diff.unplanned_promote ?? 0) > 0 && (
            <SummaryChip
              label="予定外の訪問を予定へ"
              value={diff.unplanned_promote ?? 0}
              tone="success"
              testId="inbound-summary-unplanned-promote"
            />
          )}
        </div>
      )}

      {/* 入れ替える日のまとめ */}
      {plan.replace && (
        <div className="flex flex-wrap items-center gap-1.5" data-testid="replace-plan-panel">
          <span className="text-xs font-medium text-text-secondary">入れ替える日:</span>
          <SummaryChip label="削除（白紙化）" value={plan.replace.wiped} tone="error" />
          <SummaryChip label="カイポケから挿入" value={plan.replace.inserted} tone="success" />
          {plan.replace.coursesReassigned > 0 && (
            <SummaryChip
              label="コース担当変更"
              value={plan.replace.coursesReassigned}
              tone="warning"
            />
          )}
          {plan.replace.coursesCreated > 0 && (
            <SummaryChip label="コース新設" value={plan.replace.coursesCreated} tone="success" />
          )}
          {plan.replace.tempCourses > 0 && (
            <SummaryChip label="臨時コース" value={plan.replace.tempCourses} tone="warning" />
          )}
          {plan.replace.skipped.length > 0 && (
            <SummaryChip label="対象外" value={plan.replace.skipped.length} tone="warning" />
          )}
        </div>
      )}

      {/* BP-6: らく助で調整した訪問がカイポケの内容に合わせて変わる件数。
          落ち着いた 1 行 + 押したときだけ一覧。0 件なら何も出さない。 */}
      <AdjustedReplacedLine items={plan.rakusukeAdjustedReplaced ?? []} />

      {/* ⚠新人の単独訪問 (取り込むが新人フラグ見直しを促す) */}
      {plan.replace && plan.replace.traineeSolo.length > 0 && (
        <Alert data-testid="trainee-solo-warning">
          <AlertTitle>
            ⚠ 新人の単独訪問が含まれています（
            {plan.replace.traineeSolo.reduce((n, t) => n + t.count, 0)}件）
          </AlertTitle>
          <AlertDescription>
            {plan.replace.traineeSolo.map((t) => `${t.staffName}（${t.count}件）`).join('・')} —
            カイポケの実態どおり取り込みますが、実際に独り立ちしているなら
            スタッフ編集で新人フラグをOFFにすることを検討してください。
          </AlertDescription>
        </Alert>
      )}

      {/* ⛔ NG スタッフ衝突 (取り込むが管理者に確認を促す・patient-ng-staff-design.md §9) */}
      {plan.replace && plan.replace.ngConflicts.length > 0 && (
        <Alert data-testid="ng-conflict-warning">
          <AlertTitle>
            ⛔ NGスタッフの組み合わせが含まれています（{plan.replace.ngConflicts.length}件）
          </AlertTitle>
          <AlertDescription>
            {plan.replace.ngConflicts
              .map(
                (c) =>
                  `${c.patientName || '利用者'}様 ← ${c.staffName || '担当者'}（${c.date}${
                    c.courseCode ? `・コース${c.courseCode}` : ''
                  }）`,
              )
              .join('・')}{' '}
            — カイポケの実態どおり取り込みますが、取り込み後に担当の調整をご検討ください。
          </AlertDescription>
        </Alert>
      )}

      {/* 対象外の一覧 (隠さない) */}
      {plan.replace && plan.replace.skipped.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-border-default">
          <table className="min-w-full text-xs">
            <thead>
              <tr className="border-b border-border-default bg-bg-muted">
                <th className="px-3 py-2 text-left font-medium text-text-secondary">利用者</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">担当</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">日付</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">
                  挿入できない理由
                </th>
              </tr>
            </thead>
            <tbody>
              {plan.replace.skipped.map((s, i) => (
                <tr
                  key={`${s.userName}-${s.date}-${s.start}-${i}`}
                  className="border-b border-border-subtle"
                >
                  <td className="px-3 py-2 text-text-primary">{s.userName || '—'}</td>
                  <td className="px-3 py-2 text-text-secondary">{s.staffName || '—'}</td>
                  <td className="px-3 py-2 tabular-nums text-text-secondary">
                    {s.date} {s.start}
                  </td>
                  <td className="px-3 py-2 text-text-muted">{s.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** らく助で調整した訪問のうち、カイポケの内容に合わせて変わるもの (BP-6)。 */
function AdjustedReplacedLine({
  items,
}: {
  items: SmartInboundPreview['rakusukeAdjustedReplaced'];
}) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  return (
    <div className="text-xs text-text-secondary" data-testid="adjusted-replaced">
      <p>
        らく助で調整した訪問のうち {items.length} 件が、カイポケの内容に合わせて変わります{' '}
        <button
          type="button"
          className="underline underline-offset-2"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          data-testid="adjusted-replaced-toggle"
        >
          {open ? '▾ 閉じる' : '▸ 見る'}
        </button>
      </p>
      {open && (
        <div className="mt-1 space-y-1" data-testid="adjusted-replaced-list">
          <ul className="space-y-0.5">
            {items.map((it, i) => (
              <li key={`${it.visitId}-${i}`}>
                {it.date} {it.startTime} {it.patientLabel} — {it.change}
              </li>
            ))}
          </ul>
          <p className="text-[11px] text-text-muted">「この時点に戻す」で戻せます。</p>
        </div>
      )}
    </div>
  );
}

/** イベント（個別業務）差分のプレビューセクション。週丸ごと取り込み。 */
function EventsPlanSection({ plan }: { plan: EventsInboundPreview }) {
  const hasChanges = plan.changes.length > 0;
  return (
    <div className="mb-5 space-y-2" data-testid="events-plan-section">
      <p className="text-xs font-medium text-text-secondary">
        イベント（個別業務） — 休み・面談・会議など職員の予定（週全体をまとめて取り込み）
      </p>
      <div className="flex flex-wrap items-center gap-1.5">
        <SummaryChip label="追加" value={plan.adds} tone="success" />
        <SummaryChip label="変更" value={plan.updates} tone="warning" />
        <SummaryChip label="削除" value={plan.deletes} tone="error" />
        {/* 引き継ぎ = 手入力済みの同じ予定をカイポケ管理へ移す (行は増えない)。
            二重表示 (手入力 + 取込) の根治・2026-09-16 */}
        {plan.absorbs > 0 && (
          <SummaryChip
            label="引き継ぎ"
            value={plan.absorbs}
            tone="muted"
            testId="events-summary-absorbs"
          />
        )}
        {plan.memoCount > 0 && (
          <span className="inline-flex items-center gap-1 rounded bg-bg-muted px-2 py-1 text-xs text-text-secondary">
            📝 メモ <span className="font-mono font-bold tabular-nums">{plan.memoCount}</span>
          </span>
        )}
      </div>
      {/* 訪問との時間重なり (案A・2026-08-21): 取り込みは行い、隠さず警告する */}
      <EventVisitConflictNotice conflicts={plan.conflicts} />
      {plan.unmatched.length > 0 && (
        <p className="text-xs text-text-muted">
          らく助未登録のため対象外:{' '}
          {plan.unmatched.map((u) => `${u.staffName}（${u.count}件）`).join('・')}
        </p>
      )}
      {!hasChanges && (
        <p className="text-xs text-text-muted">イベントの差分はありません（らく助と一致）。</p>
      )}
      {hasChanges && (
        <div className="overflow-x-auto rounded-lg border border-border-default">
          <table className="min-w-full text-xs">
            <thead>
              <tr className="border-b border-border-default bg-bg-muted">
                <th className="px-3 py-2 text-left font-medium text-text-secondary">職員</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">日付</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">時間</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">内容</th>
                <th className="px-3 py-2 text-left font-medium text-text-secondary">操作</th>
              </tr>
            </thead>
            <tbody>
              {plan.changes.map((c) => (
                <EventChangeRow key={`${c.action}-${c.externalId}`} change={c} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function EventChangeRow({ change }: { change: EventsInboundChange }) {
  const meta = EVENT_ACTION_META[change.action] ?? {
    label: change.action,
    cls: 'bg-bg-muted text-text-muted',
  };
  const timeLabel = change.isMemo ? '📝 メモ' : `${change.start}〜${change.end}`;
  const beforeTime =
    change.action === 'update' && change.beforeStart && change.beforeEnd
      ? `${change.beforeStart}〜${change.beforeEnd} → `
      : '';
  return (
    <tr className="border-b border-border-subtle">
      <td className="px-3 py-2 text-text-primary">{change.staffName}</td>
      <td className="px-3 py-2 tabular-nums text-text-secondary">{change.date}</td>
      <td className="px-3 py-2 tabular-nums text-text-secondary">
        {beforeTime}
        {timeLabel}
      </td>
      <td className="px-3 py-2 text-text-primary">{change.title || '—'}</td>
      <td className="px-3 py-2">
        <span
          className={`inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium ${meta.cls}`}
        >
          {meta.label}
        </span>
      </td>
    </tr>
  );
}

function SummaryChip({
  label,
  value,
  tone,
  testId,
}: {
  label: string;
  value: number;
  tone: 'success' | 'warning' | 'error' | 'muted';
  testId?: string;
}) {
  const cls =
    tone === 'success'
      ? 'bg-success-bg text-success'
      : tone === 'error'
        ? 'bg-error-bg text-error'
        : tone === 'muted'
          ? 'bg-bg-muted text-text-secondary'
          : 'bg-warning-bg text-warning-strong';
  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-2 py-1 text-xs ${cls}`}
      data-testid={testId}
    >
      {label} <span className="font-mono font-bold tabular-nums">{value}</span>
    </span>
  );
}
