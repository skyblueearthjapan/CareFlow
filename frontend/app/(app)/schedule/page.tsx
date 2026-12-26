'use client';

/**
 * /schedule — Wave 17 Phase B: (曜日 × コース) テーブル N 個構造.
 *
 * Wave 16 の「スタッフ × 時刻 × 曜日」(StaffWeekTablePanel) を完全に置換し、
 * Excel スケジュール枠組みに完全準拠した「曜日タブ + コーステーブル N 個」
 * 構造に刷新した。
 *
 * レイアウト (Phase G-41 で Card 1 は表示制御 only に再整理):
 *   ┌──────────────────────────────────────────────────────────────┐
 *   │ Card 1 (表示制御 only)                                        │
 *   │  < 今週 > YYYY-Www      拠点 ▼                                │
 *   ├──────────────────────────────────────────────────────────────┤
 *   │ CourseDayTablePanel (Card 2: 操作 + 曜日 + テーブル/リスト)    │
 *   │  Row 1: 主要 4 ボタン (右寄せ)                                 │
 *   │   [週を生成][自動割付 🟢][全面最適化 🟢][プール投入]            │
 *   │  Row 2: 曜日タブ + テーブル/リスト + 二次操作                  │
 *   │  (コーステーブル本体)                                         │
 *   └──────────────────────────────────────────────────────────────┘
 *
 * RBAC:
 *   - admin / manager: 全操作可
 *   - staff: 閲覧のみ
 */
import { Suspense, useCallback, useMemo, useState } from 'react';
import { useSearchParams } from 'next/navigation';

import { RakusukeTitle } from '@/components/brand/Rakusuke';
import { usePublishScreenContext } from '@/components/agent/screenContext';
import { CourseDayTablePanel } from '@/components/schedule/v2/CourseDayTablePanel';
import { FeasibilityCheckButton } from '@/components/schedule/FeasibilityCheckButton';
import { FeasibilityBand } from '@/components/schedule/feasibility/FeasibilityBand';
import { FeasibilityMarksProvider } from '@/components/schedule/feasibility/FeasibilityMark';
import { TemplateWorkspaceLink } from '@/components/template-ws/TemplateWorkspaceLink';
import { KaipokeBlockedGate } from '@/components/integrations/KaipokeBlockedGate';
import { ReconcileToolbar } from '@/components/integrations/ReconcileReportButton';
import { useDragAutoScroll } from '@/lib/hooks/useDragAutoScroll';
import { WeekSelector, toWeekStart } from '@/components/schedule/WeekSelector';
import { Card } from '@/components/ui/card';
import { useOffices } from '@/lib/queries/offices';
import { isoWeekFromLocalDate } from '@/lib/format/isoWeek';
import { useSession } from 'next-auth/react';
import { canViewAll, isAdminRole } from '@/lib/rbac';
import { useUIStore } from '@/lib/stores/ui';
import {
  parseScheduleViewParams,
  writeScheduleViewParams,
  type ScheduleUnit,
  type ScheduleViewState,
} from '@/lib/schedule/scheduleViewState';

/** 見出しの説明文 (見る単位に合わせる・schedule-unit-switch-design-2026-10-21.md §2)。 */
const SUBTITLE_BY_UNIT: Record<ScheduleUnit, string> = {
  course: 'コースごとに、曜日と週の予定を見ます。',
  staff: '職員ごとに、曜日と週の予定と、その日の訪問の件数を見ます。',
};

// ─────────────────────────────────────────────────────────────────────────
// Page
// ─────────────────────────────────────────────────────────────────────────

export default function SchedulePage() {
  // useSearchParams を使うため Suspense で包む (打刻履歴 /records と同じ)。
  return (
    <Suspense fallback={null}>
      <SchedulePageKeyed />
    </Suspense>
  );
}

/**
 * ?week=YYYY-MM-DD (通知のベルから週を開くとき) が変わったら、画面を開き直して
 * 週と表示 (unit/day/view) を URL から読み直す。スケジュールを開いたままベルを押したとき用。
 */
function SchedulePageKeyed() {
  const searchParams = useSearchParams();
  return (
    <KaipokeBlockedGate>
      <SchedulePageInner key={searchParams?.get('week') ?? ''} />
    </KaipokeBlockedGate>
  );
}

/** ?week=YYYY-MM-DD → その週の月曜 (読めなければ今週)。 */
function initialWeekStart(week: string | null | undefined): Date {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(week ?? '');
  if (m) {
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    if (!Number.isNaN(d.getTime())) return toWeekStart(d);
  }
  return toWeekStart(new Date());
}

function SchedulePageInner() {
  const searchParams = useSearchParams();
  // 見る単位 × 曜日/週 × 形は URL の ?unit&day&view に残す (再読み込み・ブックマーク用)。
  // 無いときは今と同じ「職員・週・リスト」。
  const [initialViewState] = useState<ScheduleViewState>(() =>
    // 試験など App Router の外では null になりうるので空の値で読む。
    parseScheduleViewParams(searchParams ?? new URLSearchParams()),
  );
  const [unit, setUnit] = useState<ScheduleUnit>(initialViewState.unit);
  const handleViewStateChange = useCallback((next: ScheduleViewState) => {
    setUnit(next.unit);
    // 他のクエリは残す (records/page.tsx と同じ流儀)。
    const params = new URLSearchParams(window.location.search);
    writeScheduleViewParams(params, next);
    window.history.replaceState(null, '', `${window.location.pathname}?${params.toString()}`);
  }, []);
  const { data: session } = useSession();
  const role = session?.user?.role ?? 'staff';
  const canEdit = isAdminRole(role);
  // 読み取りの範囲 (一般も管理者と同じデータを見る・staff-view-all-design-2026-12-20)。
  const viewAll = canViewAll(role);

  // 週 state.
  // ドラッグ中のエッジ自動スクロール (全 DnD 面共通・PO 報告 2026-09-02)。
  useDragAutoScroll();
  const [weekStart, setWeekStart] = useState<Date>(() =>
    initialWeekStart(searchParams?.get('week')),
  );
  const { isoYear, isoWeek } = useMemo(() => isoWeekFromLocalDate(weekStart), [weekStart]);
  // らく助エージェントへの画面の文脈(見ている週)
  usePublishScreenContext({ screen: 'schedule', iso_year: isoYear, iso_week: isoWeek });
  // 突合レポート用 (ローカル日付の YYYY-MM-DD。toISOString は UTC ずれするので使わない)
  const weekStartYmd = useMemo(
    () =>
      `${weekStart.getFullYear()}-${String(weekStart.getMonth() + 1).padStart(2, '0')}-${String(
        weekStart.getDate(),
      ).padStart(2, '0')}`,
    [weekStart],
  );
  // 実現性の印・帯の期間 (月〜日)。
  const weekEndYmd = useMemo(() => {
    const e = new Date(weekStart);
    e.setDate(e.getDate() + 6);
    return `${e.getFullYear()}-${String(e.getMonth() + 1).padStart(2, '0')}-${String(
      e.getDate(),
    ).padStart(2, '0')}`;
  }, [weekStart]);

  // 拠点フィルタ. null = 全拠点.
  const [officeId, setOfficeId] = useState<string | null>(null);
  const officesQuery = useOffices({ limit: 50 });

  const isoWeekLabel = `${isoYear}-W${String(isoWeek).padStart(2, '0')}`;

  // 上部折りたたみ (PO 要望 2026-08-23: 盤面を広く見せたい)。
  // 畳むと見出し + 週セレクタ Card を隠し、週切替 / 拠点フィルタは
  // CourseDayTablePanel のコンパクト行へ移す (props で委譲)。
  const headerCollapsed = useUIStore((s) => s.scheduleHeaderCollapsed);

  return (
    // lg 以上ではページ自体をスクロールさせず (h-full 固定)、Panel 内の
    // タイムライン領域とプールだけを内部スクロールにする (sticky のような
    // 「張り付くまで一瞬上がる」挙動を根絶するため・PO指摘 2026-07-08)。
    <section
      className="flex flex-col gap-3 lg:h-full lg:min-h-0"
      data-testid="schedule-page-course-day"
    >
      {headerCollapsed ? null : (
        <header className="space-y-1 lg:shrink-0" data-testid="schedule-page-header">
          <RakusukeTitle pose="calendar" title="スケジュール" subtitle={SUBTITLE_BY_UNIT[unit]} />
        </header>
      )}

      {/* Phase G-41: Card 1 は表示制御のみ.
          左: WeekSelector + iso week label.
          右 (ml-auto): 拠点フィルタ.
          主要 4 ボタン (週を生成 / 自動割付 / 全面最適化 / プール投入) は CourseDayTablePanel Row 1 へ移設. */}
      {headerCollapsed ? null : (
        <Card
          className="flex flex-wrap items-center gap-3 p-3 lg:shrink-0"
          data-testid="schedule-week-selector-card"
        >
          <div className="flex flex-wrap items-center gap-3">
            <WeekSelector weekStart={weekStart} onChange={setWeekStart} />
            <span className="tnum text-xs text-text-muted">{isoWeekLabel}</span>
          </div>

          {/* ml-auto で右端に拠点フィルタを寄せる. */}
          <div className="ml-auto flex flex-wrap items-center gap-3">
            {/* コースの作業場 (管理者・拠点の feature flag ON のときだけ) */}
            <TemplateWorkspaceLink canEdit={canEdit} />
            {/* 実現性チェック (read-only): 移動/重なり/バッファ/同住所ルールを判定して A4 レポートを開く. */}
            <FeasibilityCheckButton
              isoYear={isoYear}
              isoWeek={isoWeek}
              officeId={officeId}
              visible={viewAll}
            />
            {/* らく助×カイポケ: 差分最新化 → 突合レポート (PO 要望の流れ) */}
            <ReconcileToolbar weekStart={weekStartYmd} canEdit={canEdit} />
            {/* 拠点フィルタ */}
            <label className="flex items-center gap-1 text-xs text-text-secondary">
              拠点
              <select
                value={officeId ?? ''}
                onChange={(e) => setOfficeId(e.target.value === '' ? null : e.target.value)}
                className="rounded border border-border-default bg-bg-base px-1.5 py-1 text-xs"
                aria-label="拠点フィルタ"
              >
                <option value="">全拠点</option>
                {officesQuery.allOffices.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </Card>
      )}

      {/* メイン: CourseDayTablePanel (Card 2).
          Phase G-41: 主要 4 ボタン + 曜日タブ + テーブル/リスト + 二次操作を 1 つの Card にまとめる.
          2026-08-23: 上部を畳んだときは週切替 / 拠点フィルタも Panel のコンパクト行が担うため
          onWeekChange / onOfficeChange を渡す.
          実現性の印と帯 (設計 schedule-feasibility-alerts-design-2026-11-01・一般も見るだけで出す):
          週の印を 1 回で取り、帯は週の上、印は盤面のカード (職員の時間軸・週・コースの時間軸) に出す.
          帯の行を押すと、盤面が職員・その日のタイムラインへ切り替えて、そのカードへ移る. */}
      <FeasibilityMarksProvider
        dateFrom={weekStartYmd}
        dateTo={weekEndYmd}
        officeId={officeId}
        enabled={viewAll}
      >
        <FeasibilityBand
          scopeLabel="この週"
          className="lg:shrink-0"
          cardTestIdPrefixes={[
            'wtl-visit-',
            'staff-week-visit-',
            'tl-visit-linked-',
            'tl-visit-',
            'tl-bar-',
          ]}
          notFoundMessage="このカードは今の表示にありません。職員・その日のタイムラインで見られます"
        />
        <CourseDayTablePanel
          weekStart={weekStart}
          officeId={officeId}
          canEdit={canEdit}
          onWeekChange={setWeekStart}
          onOfficeChange={setOfficeId}
          initialViewState={initialViewState}
          onViewStateChange={handleViewStateChange}
          // コンパクト表示では「コースの作業場」を「ツール」の一時展開に入れる (D5)。
          compactToolsExtra={headerCollapsed ? <TemplateWorkspaceLink canEdit={canEdit} /> : null}
          compactExtra={
            headerCollapsed ? (
              <>
                <FeasibilityCheckButton
                  isoYear={isoYear}
                  isoWeek={isoWeek}
                  officeId={officeId}
                  visible={viewAll}
                />
                <ReconcileToolbar weekStart={weekStartYmd} canEdit={canEdit} />
              </>
            ) : null
          }
        />
      </FeasibilityMarksProvider>
    </section>
  );
}
