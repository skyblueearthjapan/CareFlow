'use client';

/**
 * StaffWeekBoard — 「職員スケジュール」タブ (スタッフ×月〜土グリッド)。
 *
 * カイポケの職員スケジュール (職員×月〜土グリッド) と同じ構造で、
 * 行 = スタッフ (拠点→名前順)、セル = その日に担当するコース見出し +
 * 訪問明細 (時刻+患者名・常時表示 = 案B) + イベント (緑・📝メモ含む)。
 *
 * 2026-08-20 昇格 (kaipoke-event-two-way-design.md §6-c): 週ビュー内の
 * 読み取り専用サブモード (取り込み結果の突き合わせ用・PO要望 2026-07-26 案B) から、
 * トップレベルタブ「職員スケジュール」= イベント運用の家へ。二層の描き分け:
 *   - 投影 (読むだけ): 訪問・コースチップ — コースで決まる予定。編集はコース盤面で。
 *   - 正典 (ここが家): イベント — `onAddEvent`(セルの＋) / `onEventClick`(帯クリック
 *     → 編集/削除) を渡すと編集可能になる。未指定なら従来どおり読み取り専用。
 *
 * データはすべて CourseDayTablePanel が既に持つものを受け取るだけ (BE 追加なし)。
 * 「ズレは隠さず警告」の原則に従い、担当スタッフの居ないコースの訪問も
 * 「（担当なし）」行として必ず表示する。
 */
import * as React from 'react';
import { addDays, format } from 'date-fns';
import { useDroppable } from '@dnd-kit/core';

import type { WeekOverrideRead } from '@/lib/queries/staff-overrides';
import type { CourseTemplateRead } from '@/lib/schemas/v2/course_template';
import type { StaffRead } from '@/lib/schemas/staff';
import type { CockpitEventRead } from '@/lib/schemas/v2/cockpit';
import { InactiveVisitBadge } from '@/components/schedule/InactiveVisitBadge';
import { classifyVisitDisplay, VISIT_DISPLAY_CLASS } from '@/lib/schedule/visitVisibility';
import {
  resolveVisitRowKey,
  staffDayCountKey,
  weekVisitTotal,
  type StaffDayCount,
} from '@/lib/schedule/staffDayCount';
import { StaffDayCountBadge } from './StaffDayCountBadge';

import { compareByStaffCode } from '@/lib/kana-sort';
import { genderPalette } from '@/lib/scheduling/timeline';

import { getStaffEventsForWeekday } from './courseGrid';
import {
  applyCourseDragImage,
  buildStaffWeekCellDroppableId,
  COURSE_DND_MIME,
  readCourseDragPayload,
  readVisitDragPayload,
  UNASSIGNED_ROW_KEY,
  VISIT_DND_MIME,
  type BoardDragState,
} from './courseDnd';
import {
  weekdayOfIso,
  type CockpitMarker,
  type CockpitMarkersByCell,
} from './cockpit/reconcileMarkers';
import type { TimelineVisit } from './cockpit/StaffTimelineView';
import { suggestionBadgeClass, suggestionBadgeView } from './cockpit/suggestionBadge';
import { SyncedHScroll } from '@/components/ui/synced-h-scroll';
import {
  FeasibilityMark,
  useFeasibilityMarksData,
} from '@/components/schedule/feasibility/FeasibilityMark';
import { cn } from '@/lib/utils';

const WEEKDAY_LABELS = ['月', '火', '水', '木', '金', '土'] as const;

export interface StaffWeekBoardProps {
  templates: CourseTemplateRead[];
  officeNameById: Map<string, string>;
  /**
   * 全曜日 × 全 template の visits (CourseWeekOverview と同じ入力 +
   * 運転席で使う `status`(今週だけ取消) / `course_label`)。
   */
  visits: TimelineVisit[];
  /** `${templateId}:${weekday}` → assigned_staff_id。 */
  assignedStaffByTemplateWeekday: Map<string, string>;
  staffMap: Map<string, StaffRead>;
  staffEventsByStaff: Map<string, CockpitEventRead[]>;
  /** 対象週の月曜。列ヘッダの日付と event の日付一致判定に使う。 */
  weekStart: Date;
  /**
   * 患者名クリック → 患者詳細。運転席では訪問行そのものが
   * `renderVisitMenu` のトリガーになるため、患者名リンクは「Shift+クリック /
   * 中クリック相当」ではなく**行内の別ボタン**として共存する。
   */
  onPatientClick?: (patientId: string) => void;
  /** 職員スケジュールタブ: 訪問/イベントが無くても在籍スタッフ全員を行に出す。 */
  showAllStaff?: boolean;
  /** セルの「＋ イベント」→ 追加ダイアログ (スタッフ・日付は文脈から確定)。 */
  onAddEvent?: (staffId: string, date: Date) => void;
  /** イベント帯クリック → 編集/削除ダイアログ。 */
  onEventClick?: (ev: CockpitEventRead, staffId: string) => void;
  /**
   * 週空間 Phase E: 訪問行を `VisitActionMenu` (ポップオーバー) で包む。
   * 盤面は API を知らないままメニューだけ親から差し込める (結線は FE-C)。
   * 省略時は行をそのまま描く (従来どおり)。
   */
  renderVisitMenu?: (
    visit: TimelineVisit,
    weekday: number,
    trigger: React.ReactElement,
  ) => React.ReactNode;
  /** セルの「🛌 休みにする」→ 代替候補パネル (急な休み)。 */
  onMarkOff?: (staffId: string, weekday: number) => void;
  /**
   * セルの「＋訪問」→ 今週だけの訪問追加ダイアログ。
   * `staffId` は「（担当なし）」行では **null**
   * (`UNASSIGNED_KEY` を親へ漏らさない / add-visit-anywhere-design.md §3-4 D)。
   */
  onAddVisit?: (staffId: string | null, weekday: number) => void;
  /**
   * JST の「今日」(YYYY-MM-DD)。渡すと**その日以前**のセルではセルアクション
   * (🛌休み / ＋訪問 / ＋イベント) を出さない (`StaffTimelineView` の `isPast`
   * と同じ規則)。省略時は日付で絞らない (従来どおり)。
   */
  todayIso?: string;
  /**
   * ●未送信 (カイポケへまだ送っていない) の訪問 id / イベント id。
   * `null` = 同期バーがまだ数えていない (ドットを出さない = 断定しない)。
   */
  unsentVisitIds?: Set<string> | null;
  unsentEventIds?: Set<string> | null;
  // ─── 週空間 A1 (weekly-space-design.md §4): コース貼り付け DnD ───
  /** `${templateId}:${weekday}` → course_id。コース帯のドラッグ元解決に使う。 */
  courseIdByTemplateWeekday?: Map<string, string>;
  /** パレット/他セルからのコースドロップ = 今週のコース担当変更 (週のみ)。 */
  onCourseDrop?: (courseId: string, staffId: string, weekday: number) => void;
  /** 訪問 1 件のドロップ = その訪問だけ担当付け替え (週空間 A2・週のみ)。 */
  onVisitDrop?: (visitId: string, staffId: string, weekday: number) => void;
  /** ドラッグ中 payload (ドロップ可能セルのハイライト用・コース/訪問共通)。 */
  activeCourseDrag?: BoardDragState | null;
  /** セル内コース帯/訪問行のドラッグ開始/終了 (パレットと同じ通知)。 */
  onCourseDragChange?: (drag: BoardDragState | null) => void;
  /**
   * コース帯の「×」= 担当解除 (未割当へ戻す・今週のみ)。PO要望 2026-08-21。
   * courseId はコース行が引けないとき null (臨時テンプレ等)。呼び出し側は
   * コース行の担当が無い/一致しないとき visitIds の個別解除でフォールバックする
   * (取込由来 = visits.primary だけで帯が出ているケースで×が無反応になる不具合対応)。
   */
  onCourseUnassign?: (args: {
    courseId: string | null;
    staffId: string;
    weekday: number;
    visitIds: string[];
  }) => void;
  /** `${staffId}:${weekday}` → 休み/時間変更 (セル網掛け + ドロップ警告の表示根拠)。 */
  offByStaffWeekday?: Map<string, WeekOverrideRead>;
  /**
   * 「（担当なし）」行を未割当ゼロでも常に出す (パレット撤去後の置き場・
   * 担当解除のドロップ先。PO判断 2026-08-21: コースの表は不要)。
   */
  alwaysShowUnassignedRow?: boolean;
  /** 「（担当なし）」行へのコース帯ドロップ = 担当解除。 */
  onCourseUnassignDrop?: (courseId: string, fromStaffId?: string) => void;
  /** 「（担当なし）」行への訪問ドロップ = その 1 件だけ担当解除。 */
  onVisitUnassignDrop?: (visitId: string) => void;
  /**
   * カイポケ突合 (C1/Phase E) のゴーストマーカー。`${staffId}:${weekday}` で引く。
   * イベントはチップ、訪問 (kind='visit') はコース枠+患者カード風に描く:
   *   before = 青点線「今ここ」 / after = 紫実線「こう変わる・ここに入る」
   *   delete = 青の打消し。SyncBar (同期バー) が選択中の 1 件を供給する。
   */
  reconcileMarkersByCell?: CockpitMarkersByCell | null;
  /**
   * 「担当なし」からの投入提案 (Phase 2-B)。キーは `${templateId}:${weekday}`
   * (`courseIdByTemplateWeekday` と同じ引き方)。
   *   `'calc'` = 問い合わせ中 / `{ok:n}` = 丸ごと引き受けられる人数。
   * 未登録のコース帯は「提案を見る」ボタンのまま (自動計算はしない)。
   */
  suggestionBadges?: Map<string, { ok: number } | 'calc'>;
  /** バッジのクリック → コース提案ポップオーバー (親が開く)。 */
  onSuggestCourse?: (courseId: string, weekday: number, anchorEl: HTMLElement) => void;
  /** 2-D: 提案の候補行を hover 中のスタッフ。その行を薄くブランド色にする。 */
  highlightStaffId?: string | null;
  /**
   * トグル「非稼働を表示」(患者ステータス連動 Phase 3・design 2026-09-09 §3-4)。
   * true = 連動取消 (source='status_cancel') も打ち消し線つきで描く。既定 false。
   */
  showInactive?: boolean;
  /**
   * トグル「取消を表示」(PO 判断 2026-10-04)。既定 false = 取消済みの訪問
   * (status='cancelled'・今週だけ取消/取込の削除など) を盤面から隠す。
   * true = 打ち消し線 +「取消」バッジ・ドラッグ不可で描く (「取消をやめる」用)。
   * 連動取消 (source='status_cancel') は `showInactive` が受け持つ (こちらでは出さない)。
   */
  showCancelled?: boolean;
  /**
   * 曜日を選んだときはその曜日の列だけを出す (0=月..5=土・
   * schedule-unit-switch-design-2026-10-21.md D2)。未指定 = 月〜土。
   */
  onlyWeekday?: number;
  /**
   * 職員の 1 日の件数 (`countStaffDays` の結果・キーは `${rowKey}:${weekday}`)。
   * 渡されたら各セルの先頭に「N件」を出す (D6)。
   */
  dayCounts?: Map<string, StaffDayCount>;
  /** 件数の色の上限 (設定の「1コースの最大人数」)。null = 読めない → 色なし (D7)。 */
  countLimit?: number | null;
  /**
   * 同行の薄いカード (`${staffId}:${weekday}` → 同行する訪問)。読むだけ・動かせない (D8)。
   */
  companionVisitsByCell?: Map<string, TimelineVisit[]>;
}

/** 1 日だけを出すときの氏名の列の幅 (px)。 */
const DAY_NAME_COL_PX = 200;

/** 測った幅の並びが同じか (同じなら state を変えず、描画を繰り返さない)。 */
function sameWidths(a: number[] | null, b: number[] | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  return a.every((w, i) => w === b[i]);
}

/** 「（担当なし）」行のキー (courseDnd の単一ソース)。 */
const UNASSIGNED_KEY = UNASSIGNED_ROW_KEY;

function hhmm(t: string | null | undefined): string {
  if (!t) return '';
  return t.slice(0, 5);
}

/**
 * このセル (`rowKey` × `wd`) にゴーストのどちら側を描くか。
 * `toMarkersByCell` は before/after 両方のセルに同じマーカーを置くため、
 * セル側で「自分はどちらの側か」を解き直す (両方が同セルなら 2 つ描く)。
 */
function ghostSidesFor(mk: CockpitMarker, rowKey: string, wd: number): ('before' | 'after')[] {
  const sides: ('before' | 'after')[] = [];
  if (mk.before && mk.before.staff_id === rowKey && weekdayOfIso(mk.before.date) === wd) {
    sides.push('before');
  }
  if (mk.after && mk.after.staff_id === rowKey && weekdayOfIso(mk.after.date) === wd) {
    sides.push('after');
  }
  return sides;
}

/** セル内のコース1枠 (見出し + 訪問明細)。 */
interface CellCourse {
  templateId: string;
  label: string; // 例: "稲毛A"
  visits: TimelineVisit[];
}

interface StaffWeekDropCellProps {
  /** staffId または `UNASSIGNED_ROW_KEY`。 */
  rowKey: string;
  weekday: number;
  /** 休み網掛け。 */
  off: boolean;
  /** ブラウザ標準 DnD のドラッグ中 = 候補セル (淡い破線)。 */
  dropHighlight: boolean;
  /** ブラウザ標準 DnD で今このセルに重なっている。 */
  dragOverHere: boolean;
  /** ブラウザ標準 DnD (コース帯/訪問帯) を受け付けるか。 */
  nativeDroppable: boolean;
  onNativeDragOver?: React.DragEventHandler<HTMLTableCellElement>;
  onNativeDragLeave?: React.DragEventHandler<HTMLTableCellElement>;
  onNativeDrop?: React.DragEventHandler<HTMLTableCellElement>;
  /** 列の最小幅など (週の 6 列は min-w-[11rem])。 */
  className?: string;
  children: React.ReactNode;
}

/**
 * 職員スケジュールの 1 セル (`docs/plans/dnd-all-views-design-2026-09-08.md` §2-1)。
 *
 * 2 種類の DnD が同居する:
 *   - **ブラウザ標準 DnD** (コース帯・訪問帯の付け替え) — 従来どおり
 *     `onDragOver`/`onDrop` で受ける。標準 drag は dnd-kit の active を作らないので
 *     両者は衝突しない。
 *   - **dnd-kit** (⭐/プールカードの配置) — `sw-cell:{rowKey}:{weekday}` の droppable。
 *     盤面 (`CourseDayTablePanel`) の `DndContext` 内に置かれているときだけ実際に
 *     drop が起きる (外側では isOver が立たない = 無害)。
 */
function StaffWeekDropCell({
  rowKey,
  weekday,
  off,
  dropHighlight,
  dragOverHere,
  nativeDroppable,
  onNativeDragOver,
  onNativeDragLeave,
  onNativeDrop,
  className,
  children,
}: StaffWeekDropCellProps) {
  const { isOver, setNodeRef } = useDroppable({
    id: buildStaffWeekCellDroppableId(rowKey, weekday),
    data: { rowKey, weekday },
  });
  // 重なり中の強調は標準 DnD と dnd-kit で同じ意匠にする (どちらで掴んでも同じ見え方)。
  const highlightStrong = dragOverHere || isOver;
  return (
    <td
      ref={setNodeRef}
      className={[
        'group/cell border-b border-r border-border-subtle px-2 py-1.5 transition-colors',
        className ?? '',
        off ? 'bg-amber-50' : '',
        // 候補セル (同じ曜日の列) は淡い破線、重なり中は強く光らせる。
        dropHighlight && !highlightStrong
          ? 'bg-brand-primary/5 outline-dashed outline-1 -outline-offset-2 outline-brand-primary/40'
          : '',
        highlightStrong
          ? 'bg-brand-primary/15 outline outline-2 -outline-offset-2 outline-brand-primary'
          : '',
      ]
        .filter(Boolean)
        .join(' ')}
      data-testid={`staff-week-cell-${rowKey}-${weekday}`}
      data-dnd-over={isOver ? 'true' : 'false'}
      onDragOver={nativeDroppable ? onNativeDragOver : undefined}
      onDragLeave={nativeDroppable ? onNativeDragLeave : undefined}
      onDrop={nativeDroppable ? onNativeDrop : undefined}
    >
      {children}
    </td>
  );
}

export function StaffWeekBoard({
  templates,
  officeNameById,
  visits: visitsProp,
  assignedStaffByTemplateWeekday,
  staffMap,
  staffEventsByStaff,
  weekStart,
  onPatientClick,
  showAllStaff = false,
  onAddEvent,
  onEventClick,
  courseIdByTemplateWeekday,
  onCourseDrop,
  onVisitDrop,
  activeCourseDrag,
  onCourseDragChange,
  onCourseUnassign,
  offByStaffWeekday,
  alwaysShowUnassignedRow = false,
  onCourseUnassignDrop,
  onVisitUnassignDrop,
  reconcileMarkersByCell,
  renderVisitMenu,
  onMarkOff,
  onAddVisit,
  todayIso,
  unsentVisitIds,
  unsentEventIds,
  suggestionBadges,
  onSuggestCourse,
  highlightStaffId,
  showInactive = false,
  showCancelled = false,
  onlyWeekday,
  dayCounts,
  countLimit = null,
  companionVisitsByCell,
}: StaffWeekBoardProps) {
  // 実現性の印 (管理者だけ・Provider の外では null)。訪問ごとの印はループの中で読む。
  const feasData = useFeasibilityMarksData();
  /** 1 日だけを出すか (氏名の列を固定幅・件数は行の頭・コースはカードを横並び)。 */
  const isDay = onlyWeekday != null;
  /**
   * 1 日だけのとき、セルの中の並び (イベント / コースのカード / 同行) を横に並べる箱で包む。
   * 週の 6 列は今のまま (包まずに縦に積む)。中身が無いときは何も描かない。
   */
  const dayWrap = (className: string, testId: string, nodes: React.ReactNode[]) =>
    isDay && nodes.length > 0 ? (
      <div className={className} data-testid={testId}>
        {nodes}
      </div>
    ) : (
      nodes
    );
  /** 出す曜日の列 (その曜日だけ / 月〜土)。 */
  const shownWeekdays = React.useMemo(
    () => (onlyWeekday != null ? [onlyWeekday] : [0, 1, 2, 3, 4, 5]),
    [onlyWeekday],
  );
  // ドラッグ中に実際に重なっているセル (`${rowKey}:${wd}`)。候補セルの
  // 淡い破線に対し、重なり中のセルだけ強く光らせる (PO指摘 2026-08-21)。
  const [dragOverCell, setDragOverCell] = React.useState<string | null>(null);
  React.useEffect(() => {
    // ドラッグが終わったら残像を消す。
    if (!activeCourseDrag) setDragOverCell(null);
  }, [activeCourseDrag]);
  const templateById = React.useMemo(() => {
    const m = new Map<string, CourseTemplateRead>();
    for (const t of templates) m.set(t.id, t);
    return m;
  }, [templates]);

  const courseLabel = React.useCallback(
    (templateId: string): string => {
      const tpl = templateById.get(templateId);
      if (!tpl) return '?';
      const office = officeNameById.get(tpl.office_id) ?? '';
      return `${office} ${tpl.label}`;
    },
    [templateById, officeNameById],
  );

  // 患者ステータス連動の取消 (source='status_cancel') は盤面から消す
  // (design 2026-09-09 §7-4)。それ以外の取消 (今週だけ取消 = manual_cancel・取込の削除など) も
  // 既定では消す (PO 判断 2026-10-04: 職員の行に取消線の訪問が並ぶと読みにくい)。
  // データは残す (週の作り直しで復活させない・カイポケ差分では削除になる)。
  const visits = React.useMemo(
    () =>
      visitsProp.filter((v) => {
        const kind = classifyVisitDisplay(v, { showInactive });
        if (kind === 'hidden') return false;
        if (kind !== 'status_cancel' && v.status === 'cancelled' && !showCancelled) return false;
        return true;
      }),
    [visitsProp, showInactive, showCancelled],
  );

  // (rowKey, weekday) → CellCourse[]。rowKey = staffId or UNASSIGNED_KEY。
  const { cellMap, rowKeys } = React.useMemo(() => {
    const cells = new Map<string, Map<string, CellCourse>>(); // `${row}:${wd}` → tplId → CellCourse
    const rows = new Set<string>();

    for (const v of visits) {
      // 行の帰属は訪問自身の primary を最優先 (2026-07-26)。コース担当経由だと
      // 臨時テンプレ (臨・臨2… を束ねる) で他スタッフの訪問が混ざるため。
      // 明示の担当なし (primary 空＋manual 真) はコース担当に読み替えない (休み設計 §3-2)。
      const staffId = resolveVisitRowKey(v, assignedStaffByTemplateWeekday);
      rows.add(staffId);
      const cellKey = `${staffId}:${v.weekday}`;
      let byTpl = cells.get(cellKey);
      if (!byTpl) {
        byTpl = new Map<string, CellCourse>();
        cells.set(cellKey, byTpl);
      }
      let cc = byTpl.get(v.course_template_id);
      if (!cc) {
        cc = {
          templateId: v.course_template_id,
          label: courseLabel(v.course_template_id),
          visits: [],
        };
        byTpl.set(v.course_template_id, cc);
      }
      cc.visits.push(v);
    }
    // 訪問は無いがイベントだけある週のスタッフも行に出す (休み週の可視化)。
    for (const [staffId, events] of staffEventsByStaff) {
      if (events.length > 0 && staffMap.has(staffId)) rows.add(staffId);
    }
    // 職員スケジュールタブ: 空の週でも在籍スタッフ全員を行に出す
    // (空セルからイベントを登録できるように)。退職・休職は出さない。
    if (showAllStaff) {
      for (const [staffId, s] of staffMap) {
        if (s.status === 'active') rows.add(staffId);
      }
    }
    // パレット撤去後の置き場: 未割当ゼロでも「（担当なし）」行を常設し、
    // コース/訪問の「戻し先」(担当解除ドロップ) として機能させる。
    if (alwaysShowUnassignedRow) rows.add(UNASSIGNED_KEY);

    // 並び: スタッフコード順 (PO 要望 2026-08-23・旧: 拠点名 → 氏名)。担当なしは末尾。
    // 行の並びは固定で、タイムラインの「入れ替え」は予定だけが行き来する。
    const sorted = Array.from(rows).sort((a, b) => {
      if (a === UNASSIGNED_KEY) return 1;
      if (b === UNASSIGNED_KEY) return -1;
      const sa = staffMap.get(a);
      const sb = staffMap.get(b);
      return compareByStaffCode(
        { code: sa?.code, name: sa?.name },
        { code: sb?.code, name: sb?.name },
      );
    });
    return { cellMap: cells, rowKeys: sorted };
  }, [
    visits,
    assignedStaffByTemplateWeekday,
    staffEventsByStaff,
    staffMap,
    officeNameById,
    courseLabel,
    showAllStaff,
    alwaysShowUnassignedRow,
  ]);

  /** その曜日の訪問の合計 (担当なしを含む・列の見出し用)。 */
  const dayTotal = (wd: number): number => {
    let n = 0;
    for (const rowKey of rowKeys) n += dayCounts?.get(staffDayCountKey(rowKey, wd))?.visits ?? 0;
    return n;
  };
  /** その曜日に出勤する職員 (在籍・終日の休み/有給でない)。 */
  const workingCount = (wd: number): number => {
    let n = 0;
    for (const [staffId, st] of staffMap) {
      if (st.status !== 'active') continue;
      const t = offByStaffWeekday?.get(`${staffId}:${wd}`)?.type;
      if (t === '休み' || t === '有給') continue;
      n += 1;
    }
    return n;
  };

  // ─── 見出し (上に残す) の列幅を本体の 1 行目に合わせる ───
  // 見出しは本体の表の外 (SyncedHScroll の sticky の箱) に描くので、列幅は本体の
  // 1 行目のセルの境目を測って当てる。測れない (幅 0・jsdom など) ときは当てない。
  // 縦線が 1px 未満もずれないよう、2 つの表はどちらも border-separate (間 0) にし、
  // 線はセルの右と下にだけ引く (border-collapse は線を隣のセルと分け合うため、
  // 表ごとに幅の配分が変わる)。幅は小数のまま当てる (丸めない)。
  //
  // 見出しの文字が列より長いとき: 文字は折り返さない箱 (data-head-label) で測り (列の幅に
  // 左右されない)、要る幅を本体の見えない見出し (thead の th の min-width・1 日だけのときは
  // colgroup と表の min-width) へ当てる。本体の列は max(中身, 見出し) に広がり、見出しの表は
  // その本体を測って当てるので、2 つの表は同じ幅のままそろう。
  const bodyTableRef = React.useRef<HTMLTableElement>(null);
  const headTableRef = React.useRef<HTMLTableElement>(null);
  const [headLayout, setHeadLayout] = React.useState<{ cols: number[]; width: number } | null>(
    null,
  );
  /** 見出しの文字が要る幅 (列ごと・余白と線を含む)。測れないときは null。 */
  const [headNeeds, setHeadNeeds] = React.useState<number[] | null>(null);
  const measureHead = React.useCallback(() => {
    const headRow = headTableRef.current?.tHead?.rows[0];
    if (headRow) {
      const needs = Array.from(headRow.cells).map((th) => {
        const label = th.querySelector<HTMLElement>('[data-head-label]');
        const w = label?.getBoundingClientRect().width ?? 0;
        if (!(w > 0)) return 0;
        const cs = window.getComputedStyle(th);
        const px = (v: string) => parseFloat(v) || 0;
        return Math.ceil(
          w +
            px(cs.paddingLeft) +
            px(cs.paddingRight) +
            px(cs.borderLeftWidth) +
            px(cs.borderRightWidth),
        );
      });
      const nextNeeds = needs.some((n) => n > 0) ? needs : null;
      setHeadNeeds((prev) => (sameWidths(prev, nextNeeds) ? prev : nextNeeds));
    }
    const table = bodyTableRef.current;
    const row = table?.tBodies[0]?.rows[0];
    if (!table || !row) return;
    const rects = Array.from(row.cells).map((c) => c.getBoundingClientRect());
    const width = table.getBoundingClientRect().width;
    const cols = rects.map((r, i) => (rects[i + 1]?.left ?? r.right) - r.left);
    const next = width > 0 && cols.every((w) => w > 0) ? { cols, width } : null;
    setHeadLayout((prev) => {
      if (prev === next) return prev;
      if (prev && next && prev.width === next.width && sameWidths(prev.cols, next.cols)) {
        return prev;
      }
      return next;
    });
  }, []);
  // 列の配分が変わりうるとき (行・曜日・件数・見出しの要る幅) だけ測る。ほかの中身の
  // 変化は、下の ResizeObserver が表と 1 行目のセル (列幅は列で共通) で拾う。
  React.useLayoutEffect(() => {
    measureHead();
  }, [measureHead, rowKeys, shownWeekdays, isDay, dayCounts, headNeeds]);
  React.useEffect(() => {
    const table = bodyTableRef.current;
    if (!table || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => measureHead());
    ro.observe(table);
    const row = table.tBodies[0]?.rows[0];
    if (row) Array.from(row.cells).forEach((c) => ro.observe(c));
    // 見出しの文字の幅 (字体の読み込み・日付の変化) も拾う。
    headTableRef.current
      ?.querySelectorAll<HTMLElement>('[data-head-label]')
      .forEach((el) => ro.observe(el));
    return () => ro.disconnect();
  }, [measureHead, rowKeys, shownWeekdays, isDay]);

  if (rowKeys.length === 0) {
    return (
      <p className="px-3 py-6 text-center text-sm text-text-muted" data-testid="staff-week-empty">
        この週にはまだ訪問がありません（「週を作る」または取り込みを実行してください）
      </p>
    );
  }

  // 見出しの文字 (見える見出しと、読み上げ用の本体の見出しで同じ文言)。
  const dayHeadLabel = (wd: number) =>
    `${format(addDays(weekStart, wd), 'M/d')}（${WEEKDAY_LABELS[wd]}）`;
  const daySummaryLabel = (wd: number) => `訪問 ${dayTotal(wd)}件 / 出勤 ${workingCount(wd)}人`;
  const showDaySummary = onlyWeekday != null && !!dayCounts;
  // 見出しの文字が要る幅を本体へ当てる (列の幅 = max(中身, 見出し))。
  const needPx = (i: number) => headNeeds?.[i] ?? 0;
  const dayNameColPx = Math.max(DAY_NAME_COL_PX, needPx(0));
  const dayTableMinPx = needPx(1) > 0 ? dayNameColPx + needPx(1) : undefined;

  // 日付・曜日の見出し。縦にスクロールしても上に残す (PO 決定 2026-12-05)。
  // 本体の表とは別の表なので、列幅は measureHead で測った本体の幅を当てる。
  // 読み上げは本体の表の見えない thead が受け持つので、こちらは aria-hidden にする
  // (同じ見出しを 2 度読ませない)。
  const stickyHeader = (
    <table
      ref={headTableRef}
      aria-hidden="true"
      className={cn(
        'border-separate border-spacing-0 text-xs',
        headLayout ? 'table-fixed' : isDay ? 'w-full table-fixed' : 'min-w-full',
      )}
      style={headLayout ? { width: headLayout.width } : undefined}
      data-testid="staff-week-head"
    >
      {headLayout ? (
        <colgroup>
          {headLayout.cols.map((w, i) => (
            <col key={i} style={{ width: w }} />
          ))}
        </colgroup>
      ) : isDay ? (
        <colgroup>
          <col style={{ width: dayNameColPx }} />
          <col />
        </colgroup>
      ) : null}
      <thead>
        <tr className="bg-bg-muted">
          <th
            scope="col"
            className="sticky left-0 z-[1] border-b border-r border-border-default bg-bg-muted px-3 py-2 text-left font-medium text-text-secondary"
          >
            <span data-head-label className="inline-block whitespace-nowrap align-top">
              職員氏名
            </span>
          </th>
          {shownWeekdays.map((wd) => (
            <th
              key={wd}
              scope="col"
              className="border-b border-r border-border-subtle border-b-border-default px-2 py-2 text-left font-medium text-text-secondary"
            >
              {/* 折り返さない箱で文字の幅を測る (列が狭いときは本体の列ごと広げる)。 */}
              <span data-head-label className="inline-block whitespace-nowrap align-top">
                {dayHeadLabel(wd)}
                {showDaySummary ? (
                  <span
                    className="tnum block text-[11px] font-normal text-text-muted"
                    data-testid={`staff-week-day-summary-${wd}`}
                  >
                    {daySummaryLabel(wd)}
                  </span>
                ) : null}
              </span>
            </th>
          ))}
        </tr>
      </thead>
    </table>
  );

  return (
    <SyncedHScroll data-testid="staff-week-board" stickyHeader={stickyHeader}>
      <table
        ref={bodyTableRef}
        className={
          isDay
            ? 'w-full table-fixed border-separate border-spacing-0 text-xs'
            : 'min-w-full border-separate border-spacing-0 text-xs'
        }
        data-layout={isDay ? 'day' : 'week'}
        style={isDay && dayTableMinPx ? { minWidth: dayTableMinPx } : undefined}
      >
        {/* 1 日だけのとき: 氏名の列は 200px に固め、残りの幅はすべてその日の列へ
            (PO 指摘 2026-10-21: 1:1 で広がって氏名の列が半分空いていた)。
            見出しの文字がそれより長いときだけ、その幅まで広げる。 */}
        {isDay ? (
          <colgroup>
            <col style={{ width: dayNameColPx }} data-testid="staff-week-col-name" />
            <col data-testid="staff-week-col-day" />
          </colgroup>
        ) : null}
        {/* 読み上げ用の見出し (見た目は上の sticky の見出し)。高さ・余白・線を 0 にし、
            文字は aria-label に持たせて列の幅に効かせない。週のときは見出しの文字が
            要る幅を min-width で当て、列を max(中身, 見出し) にする。 */}
        <thead data-testid="staff-week-body-head">
          <tr>
            <th
              scope="col"
              aria-label="職員氏名"
              className="h-0 border-0 p-0"
              style={!isDay && needPx(0) > 0 ? { minWidth: needPx(0) } : undefined}
            />
            {shownWeekdays.map((wd, i) => (
              <th
                key={wd}
                scope="col"
                aria-label={
                  showDaySummary ? `${dayHeadLabel(wd)} ${daySummaryLabel(wd)}` : dayHeadLabel(wd)
                }
                className="h-0 border-0 p-0"
                style={!isDay && needPx(i + 1) > 0 ? { minWidth: needPx(i + 1) } : undefined}
              />
            ))}
          </tr>
        </thead>
        <tbody>
          {rowKeys.map((rowKey) => {
            const staff = rowKey === UNASSIGNED_KEY ? null : staffMap.get(rowKey);
            const officeName = staff
              ? (officeNameById.get(staff.primary_office_id ?? '') ?? '')
              : '';
            return (
              <tr
                key={rowKey}
                className={[
                  'align-top',
                  // 2-D: 提案の候補を hover 中 = その人の行を薄くブランド色に。
                  highlightStaffId === rowKey ? 'bg-brand-primary/10' : '',
                ]
                  .filter(Boolean)
                  .join(' ')}
                data-highlight={highlightStaffId === rowKey ? 'true' : undefined}
                data-testid={`staff-week-row-${rowKey}`}
              >
                <td
                  className={cn(
                    'sticky left-0 z-[1] border-b border-r border-border-default border-b-border-subtle bg-bg-base px-3 py-2',
                    !isDay && 'min-w-[9rem]',
                  )}
                >
                  <span className="block font-bold text-text-primary">
                    {staff ? staff.name : '（担当なし）'}
                  </span>
                  {staff ? (
                    <span className="block text-[10px] text-text-muted">
                      {officeName}
                      {staff.is_trainee ? '・⚠新人' : ''}
                    </span>
                  ) : null}
                  {/* 1 日だけのときは件数を行の頭 (氏名の下) に出す = 目に入る位置。 */}
                  {isDay && dayCounts && onlyWeekday != null ? (
                    <span className="mt-1 block">
                      <StaffDayCountBadge
                        count={dayCounts.get(staffDayCountKey(rowKey, onlyWeekday))}
                        limit={countLimit}
                        unassigned={rowKey === UNASSIGNED_KEY}
                        testId={`staff-day-count-${rowKey}-${onlyWeekday}`}
                      />
                    </span>
                  ) : null}
                  {/* 週のリストでは氏名の下に「週 N件」(D6)。 */}
                  {onlyWeekday == null && dayCounts ? (
                    <span
                      className="tnum block text-[11px] font-bold text-text-secondary"
                      data-testid={`staff-week-total-${rowKey}`}
                    >
                      週 {weekVisitTotal(dayCounts, rowKey)}件
                    </span>
                  ) : null}
                  {staff ? null : (
                    <span className="block text-[10px] text-warning-strong">
                      スタッフ未割当の訪問
                      {onCourseUnassignDrop || onVisitUnassignDrop ? (
                        <span className="block font-normal text-text-muted">
                          ⤵ ここへドラッグで担当解除
                        </span>
                      ) : null}
                    </span>
                  )}
                </td>
                {shownWeekdays.map((wd) => {
                  const byTpl = cellMap.get(`${rowKey}:${wd}`);
                  // コース塊は「最も早い訪問の開始時刻」順に並べる (PO 要望 2026-09-01:
                  // 複数コースを 1 人の同日に割り当てるとラベル順が優先されて時間順に
                  // ならず読みにくい)。塊内の訪問は下の <ul> で時間順ソート済み。
                  // 開始時刻が同じ塊はラベル順で安定させる。
                  const earliestStart = (cc: CellCourse): string => {
                    let min = '';
                    for (const vv of cc.visits) {
                      const t = vv.start_time ?? '';
                      if (t && (min === '' || t < min)) min = t;
                    }
                    return min || '99:99';
                  };
                  const courses = byTpl
                    ? Array.from(byTpl.values()).sort(
                        (a, b) =>
                          earliestStart(a).localeCompare(earliestStart(b)) ||
                          a.label.localeCompare(b.label, 'ja'),
                      )
                    : [];
                  // 曜日一致で判定 (CourseWeekOverview と同じ呼び方)。
                  // staffEventsByStaff は親が当該週で取得済みのため週跨ぎ混入はない。
                  // getStaffEventsForWeekday は EventRead[] を返すが、渡している配列は
                  // CockpitEventRead[] (cancelled_at/source 付き) なので絞り戻す。
                  // 盤面だけは includeCancelled=true — 「今週だけ外した」ことを
                  // 打消線で見せるのがここの仕事 (他の経路は予定から除外する)。
                  const events =
                    rowKey !== UNASSIGNED_KEY
                      ? (getStaffEventsForWeekday(
                          rowKey,
                          wd,
                          staffEventsByStaff,
                          undefined,
                          true,
                        ) as CockpitEventRead[])
                      : [];
                  // 週空間 A1: 休み網掛け + コースドロップ受け入れ。
                  const off =
                    rowKey !== UNASSIGNED_KEY
                      ? offByStaffWeekday?.get(`${rowKey}:${wd}`)
                      : undefined;
                  const assignDroppable =
                    (!!onCourseDrop || !!onVisitDrop) && rowKey !== UNASSIGNED_KEY;
                  // 「（担当なし）」行は逆向き = 担当解除のドロップ先 (戻し先)。
                  const unassignDroppable =
                    rowKey === UNASSIGNED_KEY && (!!onCourseUnassignDrop || !!onVisitUnassignDrop);
                  const droppable = assignDroppable || unassignDroppable;
                  // セルアクション (🛌休み / ＋訪問 / ＋イベント) を出すか。
                  //   - 過去日 (今日を含む) では出さない (StaffTimelineView の isPast と同じ規則。
                  //     `todayIso` 未指定なら従来どおり日付で絞らない)。
                  //   - 「（担当なし）」行は人ではないので ＋訪問 だけ。
                  // 下の「—」プレースホルダとこのフラグを共有し、両者が食い違わないようにする。
                  const isPastCell =
                    todayIso != null && format(addDays(weekStart, wd), 'yyyy-MM-dd') <= todayIso;
                  const hasCellActions =
                    !isPastCell &&
                    (rowKey === UNASSIGNED_KEY
                      ? !!onAddVisit
                      : !!(onAddEvent || onMarkOff || onAddVisit));
                  // A2後段: 曜日跨ぎ移動に対応したため全曜日のセルがドロップ先。
                  const dropHighlight = droppable && activeCourseDrag != null;
                  const cellKey = `${rowKey}:${wd}`;
                  const dragOverHere = dropHighlight && dragOverCell === cellKey;
                  return (
                    <StaffWeekDropCell
                      key={wd}
                      rowKey={rowKey}
                      weekday={wd}
                      off={!!off}
                      // 列の最小幅は本体のセルで持つ (見出しを外へ出したため・今と同じ幅)。
                      className={isDay ? undefined : 'min-w-[11rem]'}
                      dropHighlight={dropHighlight}
                      dragOverHere={dragOverHere}
                      nativeDroppable={droppable}
                      onNativeDragOver={
                        droppable
                          ? (e) => {
                              if (
                                !e.dataTransfer.types.includes(COURSE_DND_MIME) &&
                                !e.dataTransfer.types.includes(VISIT_DND_MIME)
                              )
                                return;
                              e.preventDefault();
                              e.dataTransfer.dropEffect = 'move';
                              setDragOverCell(cellKey);
                            }
                          : undefined
                      }
                      onNativeDragLeave={
                        droppable
                          ? () => {
                              setDragOverCell((cur) => (cur === cellKey ? null : cur));
                            }
                          : undefined
                      }
                      onNativeDrop={
                        droppable
                          ? (e) => {
                              setDragOverCell(null);
                              if (unassignDroppable) {
                                // 戻し先 (担当なし行): コース帯/訪問を未割当へ。
                                const cp = onCourseUnassignDrop
                                  ? readCourseDragPayload(e.dataTransfer)
                                  : null;
                                if (cp) {
                                  e.preventDefault();
                                  onCourseUnassignDrop?.(cp.courseId, cp.fromStaffId);
                                  return;
                                }
                                const vp = onVisitUnassignDrop
                                  ? readVisitDragPayload(e.dataTransfer)
                                  : null;
                                if (vp) {
                                  e.preventDefault();
                                  onVisitUnassignDrop?.(vp.visitId);
                                }
                                return;
                              }
                              const coursePayload = onCourseDrop
                                ? readCourseDragPayload(e.dataTransfer)
                                : null;
                              if (coursePayload) {
                                e.preventDefault();
                                onCourseDrop?.(coursePayload.courseId, rowKey, wd);
                                return;
                              }
                              const visitPayload = onVisitDrop
                                ? readVisitDragPayload(e.dataTransfer)
                                : null;
                              if (visitPayload) {
                                e.preventDefault();
                                onVisitDrop?.(visitPayload.visitId, rowKey, wd);
                              }
                            }
                          : undefined
                      }
                    >
                      <div className="space-y-1.5">
                        {/* 件数 (D6) + 休み/時間変更バッジ (weekly-space-design.md §4-2:
                            隠さず表示・貼り付け自体は止めない)。 */}
                        {(dayCounts && !isDay) || off ? (
                          <div className="flex flex-wrap items-center gap-1">
                            {dayCounts && !isDay ? (
                              <StaffDayCountBadge
                                count={dayCounts.get(staffDayCountKey(rowKey, wd))}
                                limit={countLimit}
                                unassigned={rowKey === UNASSIGNED_KEY}
                                testId={`staff-day-count-${rowKey}-${wd}`}
                              />
                            ) : null}
                            {off ? (
                              <div
                                className="inline-flex items-center rounded bg-amber-100 px-1.5 py-px text-[10px] font-bold text-amber-800"
                                title={off.note ?? undefined}
                                data-testid={`staff-week-off-${rowKey}-${wd}`}
                              >
                                {off.type}
                                {off.type === '時間変更' && off.start_time && off.end_time
                                  ? ` ${off.start_time}〜${off.end_time}`
                                  : ''}
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                        {/* カイポケ突合 (C1/Phase E): 差分ゴースト。
                            訪問 (kind='visit') は「今ここ(青点線)→こう変わる(紫実線)」の
                            2 枚をコース枠+患者カード風に描く。イベント/旧形式は従来のチップ。 */}
                        {rowKey !== UNASSIGNED_KEY &&
                          (reconcileMarkersByCell?.get(`${rowKey}:${wd}`) ?? []).flatMap((mk) => {
                            const cockpit = mk as CockpitMarker;
                            const sides =
                              cockpit.kind === 'visit' ? ghostSidesFor(cockpit, rowKey, wd) : [];
                            if (sides.length > 0) {
                              return sides.map((side) => {
                                const s = side === 'before' ? cockpit.before! : cockpit.after!;
                                const isBefore = side === 'before';
                                const cancelled = isBefore && cockpit.action === 'delete';
                                const head = isBefore
                                  ? cancelled
                                    ? '🔵 取消（カイポケ側に無し）'
                                    : '🔵 今ここ'
                                  : cockpit.action === 'add'
                                    ? '🟣 ここに入る'
                                    : '🟣 こう変わる';
                                return (
                                  <div
                                    key={`rc-${cockpit.externalId}-${side}`}
                                    className="rounded px-1.5 py-0.5 text-[10px] font-medium"
                                    style={{
                                      border: isBefore
                                        ? '1px dashed var(--sched-ghost-before)'
                                        : '1px solid var(--sched-ghost-after)',
                                      background: isBefore
                                        ? 'var(--sched-ghost-before-bg)'
                                        : 'var(--sched-ghost-after-bg)',
                                      color: isBefore
                                        ? 'var(--sched-ghost-before)'
                                        : 'var(--sched-ghost-after)',
                                    }}
                                    title={
                                      isBefore
                                        ? 'らく助の今の予定（差分の「前」）'
                                        : 'この差分を取り込むとこうなります（差分の「後」）'
                                    }
                                    data-testid={`reconcile-ghost-${cockpit.externalId}-${side}`}
                                  >
                                    <span className="block">{head}</span>
                                    {s.course_label ? (
                                      <span className="block font-bold opacity-80">
                                        {s.course_label}
                                      </span>
                                    ) : null}
                                    <span className={cancelled ? 'block line-through' : 'block'}>
                                      <span className="tnum mr-1">
                                        {hhmm(s.start)}
                                        {s.end ? `〜${hhmm(s.end)}` : ''}
                                      </span>
                                      {cockpit.patient_name ?? cockpit.title}
                                    </span>
                                  </div>
                                );
                              });
                            }
                            const styles =
                              mk.action === 'add'
                                ? 'border-violet-400 bg-violet-50 text-violet-800'
                                : mk.action === 'update'
                                  ? 'border-amber-400 bg-amber-50 text-amber-800'
                                  : 'border-sky-400 bg-sky-50 text-sky-800';
                            const label =
                              mk.action === 'add'
                                ? `🟣 ${hhmm(mk.start)}〜${hhmm(mk.end)} ${mk.title}`
                                : mk.action === 'update'
                                  ? `🟡 ${mk.beforeStart ?? ''}→${hhmm(mk.start)}〜${hhmm(mk.end)} ${mk.title}`
                                  : `🔵 ${hhmm(mk.start)}〜${hhmm(mk.end)} ${mk.title}`;
                            return (
                              <div
                                key={`rc-${mk.externalId}`}
                                className={`rounded border border-dashed px-1.5 py-0.5 text-[10px] font-medium ${styles}`}
                                title={
                                  mk.action === 'add'
                                    ? 'カイポケにだけ存在します（突合パネルから取込できます）'
                                    : mk.action === 'update'
                                      ? 'カイポケ側と内容が違います（突合パネルから取込できます）'
                                      : 'らく助にだけ存在します（カイポケ側にありません）'
                                }
                                data-testid={`reconcile-ghost-${mk.externalId}`}
                              >
                                {label}
                              </div>
                            );
                          })}
                        {/* イベント (緑・カイポケの個別業務と同じ立ち位置)。📝 = ゼロ長メモ。
                            onEventClick があれば「正典」としてクリック編集可能 (§昇格)。 */}
                        {dayWrap(
                          'flex flex-wrap gap-1',
                          `staff-week-events-${rowKey}-${wd}`,
                          events.map((ev) => {
                            const isMemo = ev.start_time === ev.end_time;
                            // 今週だけ外したイベント (mig 0075) は行が残るので打消線で示す。
                            const cancelled = ev.cancelled_at != null;
                            const label = isMemo
                              ? `📝 ${ev.title || ev.type}`
                              : `${hhmm(ev.start_time)}〜${hhmm(ev.end_time)} ${ev.title || ev.type}`;
                            const chipStyle: React.CSSProperties = {
                              background: 'var(--sched-event-bg)',
                              borderColor: 'var(--sched-event-ln)',
                              borderLeftColor: 'var(--sched-event-bar)',
                              color: 'var(--sched-event-ink)',
                              ...(cancelled
                                ? { textDecoration: 'line-through', opacity: 0.6 }
                                : null),
                            };
                            const body = (
                              <>
                                {unsentEventIds?.has(ev.id) ? (
                                  <span
                                    className="mr-1 inline-block h-1.5 w-1.5 rounded-full align-middle"
                                    style={{ background: 'var(--sched-unsent-dot)' }}
                                    title="カイポケへまだ送っていません（同期バーの ●未送信）"
                                    aria-label="未送信"
                                    data-testid={`staff-week-event-unsent-${ev.id}`}
                                  />
                                ) : null}
                                {label}
                                {cancelled ? (
                                  <span className="ml-1 rounded bg-warning-bg px-1 text-[10px] font-bold no-underline text-warning-strong">
                                    今週除外
                                  </span>
                                ) : null}
                              </>
                            );
                            const editable = onEventClick && rowKey !== UNASSIGNED_KEY;
                            return editable ? (
                              <button
                                key={`ev-${ev.id}`}
                                type="button"
                                onClick={() => onEventClick(ev, rowKey)}
                                // イベント緑トークンで統一 (PO確定 2026-07-26)。
                                // 1 日だけのときは横に並べる (block w-full だと 1 行ずつ縦に積まれる)。
                                className={cn(
                                  'rounded border border-l-[3px] px-1.5 py-0.5 text-left text-[11px] font-medium hover:brightness-95 focus:outline-none focus-visible:ring-1 focus-visible:ring-brand-primary',
                                  isDay ? 'inline-flex w-auto items-center' : 'block w-full',
                                )}
                                style={chipStyle}
                                title={
                                  cancelled
                                    ? '今週だけ外しています（クリックで編集）'
                                    : ev.note
                                      ? `${ev.note}（クリックで編集）`
                                      : 'クリックで編集'
                                }
                                data-testid={`staff-week-event-${ev.id}`}
                              >
                                {body}
                              </button>
                            ) : (
                              <div
                                key={`ev-${ev.id}`}
                                className="rounded border border-l-[3px] px-1.5 py-0.5 text-[11px] font-medium"
                                style={chipStyle}
                                title={ev.note ?? undefined}
                                data-testid={`staff-week-event-${ev.id}`}
                              >
                                {body}
                              </div>
                            );
                          }),
                        )}
                        {/* コース見出し + 訪問明細 (案B: 常時表示)。
                            1 日だけのときはコースごとの小さなカードを横に並べて折り返す。
                            週空間 A1: 見出しチップは course_id が引ければドラッグ元になる
                            (別スタッフのセル/パレットへ = 今週のみの担当付替/解除)。 */}
                        {dayWrap(
                          'grid gap-1.5 [grid-template-columns:repeat(auto-fill,minmax(min(260px,100%),1fr))]',
                          `staff-week-course-cards-${rowKey}-${wd}`,
                          courses.map((cc) => {
                            const bandKey = `${cc.templateId}:${wd}`;
                            const bandCourseId = courseIdByTemplateWeekday?.get(bandKey) ?? null;
                            const chipCourseId = onCourseDrop ? bandCourseId : null;
                            // 提案バッジは「（担当なし）」行のコース帯だけ。コース行が
                            // 引けない帯 (臨時等) は assign-candidates の course_id が
                            // 作れないので出さない (訪問クリックの 1 件ずつ提案で拾う)。
                            const suggest =
                              onSuggestCourse && rowKey === UNASSIGNED_KEY && bandCourseId
                                ? suggestionBadgeView(suggestionBadges?.get(bandKey))
                                : null;
                            return (
                              <div
                                key={cc.templateId}
                                className={
                                  isDay
                                    ? 'min-w-0 rounded border border-border-subtle bg-bg-base p-1.5'
                                    : undefined
                                }
                                data-testid={
                                  isDay
                                    ? `staff-week-course-card-${cc.templateId}-${wd}`
                                    : undefined
                                }
                              >
                                <div className="mb-0.5 inline-flex items-center gap-0.5">
                                  <div
                                    className={[
                                      'inline-flex items-center rounded bg-bg-muted px-1.5 py-px text-[10px] font-bold text-text-secondary transition-opacity',
                                      chipCourseId ? 'cursor-grab active:cursor-grabbing' : '',
                                      // 持ち出し中のコースは半透明 (どれを掴んでいるか明示)。
                                      chipCourseId && activeCourseDrag?.courseId === chipCourseId
                                        ? 'opacity-40'
                                        : '',
                                    ]
                                      .filter(Boolean)
                                      .join(' ')}
                                    draggable={!!chipCourseId}
                                    onDragStart={
                                      chipCourseId
                                        ? (e) => {
                                            const payload = {
                                              courseId: chipCourseId,
                                              weekday: wd,
                                              // パレット戻し時の個別解除フォールバック用。
                                              ...(rowKey !== UNASSIGNED_KEY
                                                ? { fromStaffId: rowKey }
                                                : {}),
                                            };
                                            e.dataTransfer.setData(
                                              COURSE_DND_MIME,
                                              JSON.stringify(payload),
                                            );
                                            e.dataTransfer.effectAllowed = 'move';
                                            applyCourseDragImage(
                                              e.dataTransfer,
                                              cc.label,
                                              `${cc.visits.length}件 — 別スタッフへ付け替え / コースの表へ戻して解除`,
                                            );
                                            onCourseDragChange?.(payload);
                                          }
                                        : undefined
                                    }
                                    onDragEnd={
                                      chipCourseId ? () => onCourseDragChange?.(null) : undefined
                                    }
                                    title={
                                      chipCourseId
                                        ? `${cc.label} — 別のスタッフのセルへドラッグで担当付け替え（今週のみ）`
                                        : undefined
                                    }
                                    data-testid={`staff-week-course-chip-${cc.templateId}-${wd}`}
                                  >
                                    {chipCourseId ? '⠿ ' : ''}
                                    {cc.label}
                                  </div>
                                  {/* × = 担当解除 (未割当へ戻す・今週のみ)。ドラッグより
                                  直感的な「戻す」入口 (PO要望 2026-08-21)。undo は
                                  ツールバーの「戻る」でも可能。担当なし行には出さない。
                                  コース行が引けない帯 (臨時等) でも出す — 呼び出し側が
                                  訪問の個別解除でフォールバックする。 */}
                                  {onCourseUnassign && rowKey !== UNASSIGNED_KEY ? (
                                    <button
                                      type="button"
                                      onClick={() =>
                                        onCourseUnassign({
                                          courseId: chipCourseId,
                                          staffId: rowKey,
                                          weekday: wd,
                                          visitIds: cc.visits.map((vv) => vv.id),
                                        })
                                      }
                                      className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-red-300 bg-red-50 text-[11px] font-bold leading-none text-red-600 shadow-sm transition-colors hover:border-red-600 hover:bg-red-600 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-red-500"
                                      title={`${cc.label} の担当を解除して「コースの表」へ戻す（今週のみ）`}
                                      aria-label={`${cc.label} の担当を解除`}
                                      data-testid={`staff-week-course-unassign-${cc.templateId}-${wd}`}
                                    >
                                      ×
                                    </button>
                                  ) : null}
                                  {/* 「担当なし」= 誰に入れられるかの提案 (Phase 2-B)。
                                    帯の右端に置く (モックの `.badge` と同じ位置)。 */}
                                  {suggest && bandCourseId ? (
                                    <button
                                      type="button"
                                      disabled={suggest.busy}
                                      className={suggestionBadgeClass(suggest.tone)}
                                      onClick={(e) =>
                                        onSuggestCourse?.(bandCourseId, wd, e.currentTarget)
                                      }
                                      title={`${cc.label} を引き受けられる人を調べる（今週だけ・型は変わりません）`}
                                      data-testid={`staff-week-suggest-${cc.templateId}-${wd}`}
                                    >
                                      {suggest.label}
                                    </button>
                                  ) : null}
                                </div>
                                <ul className="space-y-0.5">
                                  {cc.visits
                                    .slice()
                                    .sort((a, b) =>
                                      (a.start_time ?? '').localeCompare(b.start_time ?? ''),
                                    )
                                    .map((v) => {
                                      // 週ビュー(リスト)と同じ視覚言語の性別ウォッシュカード行
                                      // (CourseWeekOverview の visit 行と同一スタイル・PO要望)。
                                      const pal = genderPalette(v.patient_sex);
                                      const sexStyle: React.CSSProperties =
                                        v.patient_sex_restriction === 'female_only'
                                          ? { color: '#dc2626', fontWeight: 600 }
                                          : v.patient_sex_restriction === 'male_only'
                                            ? { color: '#2563eb', fontWeight: 600 }
                                            : {};
                                      // 週空間 A2: 訪問行 1 件を掴んで別スタッフへ
                                      // (患者個別の貼り替え・今週のみ)。
                                      // 今週だけ取消 (D1) はドラッグ不可・打消線 + 「取消」バッジ。
                                      const cancelled = v.status === 'cancelled';
                                      // 表示の保険 (§3-4)。連動取消はトグル ON のときだけ
                                      // ここに来る = 「もう無い予定」なので、操作させない。
                                      const displayKind = classifyVisitDisplay(v, {
                                        showInactive: true,
                                      });
                                      const visitDraggable = !!onVisitDrop && !cancelled;
                                      const row = (
                                        <li
                                          key={v.id}
                                          className={[
                                            'flex items-center gap-1 rounded border border-l-[3px] px-1 py-0.5 text-[10px] text-text-primary transition-opacity',
                                            visitDraggable
                                              ? 'cursor-grab active:cursor-grabbing'
                                              : '',
                                            renderVisitMenu && !visitDraggable
                                              ? 'cursor-pointer'
                                              : '',
                                            cancelled ? 'line-through opacity-60' : '',
                                            // 非稼働患者の残骸 / 連動取消 (§3-4)。
                                            VISIT_DISPLAY_CLASS[displayKind],
                                            activeCourseDrag?.visitId === v.id ? 'opacity-40' : '',
                                          ]
                                            .filter(Boolean)
                                            .join(' ')}
                                          style={{
                                            background: pal.bg,
                                            borderColor: pal.ln,
                                            borderLeftColor: pal.bar,
                                          }}
                                          draggable={visitDraggable}
                                          onDragStart={
                                            visitDraggable
                                              ? (e) => {
                                                  const payload = { visitId: v.id, weekday: wd };
                                                  e.dataTransfer.setData(
                                                    VISIT_DND_MIME,
                                                    JSON.stringify(payload),
                                                  );
                                                  e.dataTransfer.effectAllowed = 'move';
                                                  applyCourseDragImage(
                                                    e.dataTransfer,
                                                    `${v.patient_name ?? '患者'}様 ${hhmm(v.start_time)}`,
                                                    'この訪問だけ別スタッフへ / コースの表へ戻して解除',
                                                  );
                                                  onCourseDragChange?.(payload);
                                                }
                                              : undefined
                                          }
                                          onDragEnd={
                                            visitDraggable
                                              ? () => onCourseDragChange?.(null)
                                              : undefined
                                          }
                                          title={
                                            visitDraggable
                                              ? `${v.patient_name ?? ''} — ドラッグでこの訪問だけ担当を付け替え（今週のみ）`
                                              : (v.patient_name ?? undefined)
                                          }
                                          data-testid={`staff-week-visit-${v.id}`}
                                          // 運転席: 行そのものがメニューのトリガー。
                                          // キーボードでも開けるようボタン相当にする。
                                          // 連動取消 (残骸点検で見えているだけ) は操作させない。
                                          {...(renderVisitMenu && displayKind !== 'status_cancel'
                                            ? { role: 'button', tabIndex: 0 }
                                            : {})}
                                        >
                                          {/* 行頭の性別ドット (週リストと同じ視覚言語)。 */}
                                          <i
                                            className="h-1.5 w-1.5 shrink-0 rounded-full"
                                            style={{ background: pal.bar }}
                                            aria-hidden="true"
                                          />
                                          {/* ●未送信 (カイポケへまだ送っていない)。 */}
                                          {unsentVisitIds?.has(v.id) ? (
                                            <i
                                              className="h-1.5 w-1.5 shrink-0 rounded-full"
                                              style={{ background: 'var(--sched-unsent-dot)' }}
                                              title="カイポケへまだ送っていません（同期バーの ●未送信）"
                                              aria-label="未送信"
                                              data-testid={`staff-week-visit-unsent-${v.id}`}
                                            />
                                          ) : null}
                                          <span className="min-w-0 flex-1 truncate">
                                            <span className="mr-1 tnum text-text-muted">
                                              {hhmm(v.start_time)}
                                              {v.end_time ? `〜${hhmm(v.end_time)}` : ''}
                                            </span>
                                            {onPatientClick ? (
                                              <button
                                                type="button"
                                                className="underline-offset-2 hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-brand-primary"
                                                style={sexStyle}
                                                onClick={(e) => {
                                                  // 行そのものが VisitActionMenu のトリガーなので、
                                                  // 患者名クリックはメニューを開かず詳細だけ出す。
                                                  e.stopPropagation();
                                                  onPatientClick(v.patient_id);
                                                }}
                                                aria-label={`${v.patient_name ?? ''} の詳細を開く`}
                                              >
                                                {v.patient_name ?? '（無名）'}
                                              </button>
                                            ) : (
                                              <span style={sexStyle}>
                                                {v.patient_name ?? '（無名）'}
                                              </span>
                                            )}
                                          </span>
                                          {cancelled ? (
                                            <span
                                              className="shrink-0 rounded bg-error-bg px-1 text-[9px] font-bold text-error no-underline"
                                              data-testid={`staff-week-visit-cancelled-${v.id}`}
                                            >
                                              取消
                                            </span>
                                          ) : null}
                                          {/* 非稼働患者のバッジ (「入院中」/「取消（連動）」・§3-4)。 */}
                                          <InactiveVisitBadge
                                            visit={v}
                                            kind={displayKind}
                                            testId={`staff-week-visit-inactive-${v.id}`}
                                          />
                                          {/* 実現性の印 (赤「！」/ 黄「△」)。押すと理由。
                                              押しても行のメニュー・ドラッグへは伝えない。 */}
                                          {feasData?.marks[v.id]?.length ? (
                                            <FeasibilityMark
                                              marks={feasData.marks[v.id]!}
                                              testId={`staff-week-feas-mark-${v.id}`}
                                              className="shrink-0 shadow-none"
                                            />
                                          ) : null}
                                        </li>
                                      );
                                      // 運転席: 行そのものが VisitActionMenu のトリガー。
                                      // 患者名リンク (onPatientClick) は行内の別ボタンとして共存する。
                                      // 連動取消 (残骸点検で見えているだけ) はメニューを出さない。
                                      return renderVisitMenu && displayKind !== 'status_cancel' ? (
                                        <React.Fragment key={v.id}>
                                          {renderVisitMenu(v, wd, row)}
                                        </React.Fragment>
                                      ) : (
                                        row
                                      );
                                    })}
                                </ul>
                              </div>
                            );
                          }),
                        )}
                        {/* 同行の薄いカード (D8): 読むだけ・ドラッグしない。元の訪問は担当の行にある。 */}
                        {dayWrap(
                          'flex flex-wrap gap-1',
                          `staff-week-companions-${rowKey}-${wd}`,
                          (companionVisitsByCell?.get(`${rowKey}:${wd}`) ?? []).map((cv) => (
                            <div
                              key={`acc-${cv.id}`}
                              className="rounded border border-dashed border-border-default bg-bg-base px-1.5 py-0.5 text-[10px] text-text-muted opacity-80"
                              title="同行（件数には入れません。動かすときは担当の行の訪問から）"
                              data-testid={`staff-week-companion-${rowKey}-${cv.id}`}
                            >
                              <span className="mr-1 font-bold">同行</span>
                              <span className="tnum mr-1">{hhmm(cv.start_time)}</span>
                              {cv.patient_name ?? '（無名）'}
                              {cv.course_label ? (
                                <span className="ml-1 opacity-80">{cv.course_label}</span>
                              ) : null}
                            </div>
                          )),
                        )}
                        {courses.length === 0 && events.length === 0 && !hasCellActions && (
                          <span className="text-[10px] text-text-muted">—</span>
                        )}
                        {/* セルのアクション (運転席): 🛌休みにする / ＋訪問 / ＋イベント。
                            常時出すと盤面が賑やかになるため、hover / フォーカス時のみ
                            濃く出す (DOM には常にあるのでキーボードでも届く)。 */}
                        {/* 「（担当なし）」行は人ではないので 🛌休み / ＋イベントは出さない。
                            ＋訪問だけ出し、担当なしのまま今週だけの訪問を足せるようにする
                            (add-visit-anywhere-design.md §3-4 D)。 */}
                        {hasCellActions ? (
                          <div
                            className="flex flex-wrap gap-1 opacity-40 transition-opacity focus-within:opacity-100 group-hover/cell:opacity-100"
                            data-testid={`staff-week-cell-actions-${rowKey}-${wd}`}
                          >
                            {onMarkOff && rowKey !== UNASSIGNED_KEY ? (
                              <button
                                type="button"
                                onClick={() => onMarkOff(rowKey, wd)}
                                className="rounded border border-dashed border-border-default px-1 py-0.5 text-[10px] text-text-muted/80 transition-colors hover:border-brand-primary hover:text-brand-primary focus:outline-none focus-visible:ring-1 focus-visible:ring-brand-primary"
                                title={`${staff?.name ?? ''} をこの日休みにして、予定の渡し先を選びます`}
                                aria-label={`${staff?.name ?? ''} ${format(addDays(weekStart, wd), 'M/d')} を休みにする`}
                                data-testid={`staff-week-off-action-${rowKey}-${wd}`}
                              >
                                🛌 休みにする
                              </button>
                            ) : null}
                            {onAddVisit ? (
                              <button
                                type="button"
                                onClick={() =>
                                  onAddVisit(rowKey === UNASSIGNED_KEY ? null : rowKey, wd)
                                }
                                className="rounded border border-dashed border-border-default px-1 py-0.5 text-[10px] text-text-muted/80 transition-colors hover:border-brand-primary hover:text-brand-primary focus:outline-none focus-visible:ring-1 focus-visible:ring-brand-primary"
                                title="今週だけの訪問を追加します（毎週の型は変わりません）"
                                aria-label={`${staff?.name ?? '（担当なし）'} ${format(addDays(weekStart, wd), 'M/d')} に訪問を追加`}
                                data-testid={`staff-week-add-visit-${rowKey}-${wd}`}
                              >
                                ＋訪問
                              </button>
                            ) : null}
                            {onAddEvent && rowKey !== UNASSIGNED_KEY ? (
                              <button
                                type="button"
                                onClick={() => onAddEvent(rowKey, addDays(weekStart, wd))}
                                className="rounded border border-dashed border-border-default px-1 py-0.5 text-[10px] text-text-muted/80 transition-colors hover:border-brand-primary hover:text-brand-primary focus:outline-none focus-visible:ring-1 focus-visible:ring-brand-primary"
                                aria-label={`${staff?.name ?? ''} ${format(addDays(weekStart, wd), 'M/d')} にイベントを追加`}
                                data-testid={`staff-week-add-${rowKey}-${wd}`}
                              >
                                ＋イベント
                              </button>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    </StaffWeekDropCell>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </SyncedHScroll>
  );
}
