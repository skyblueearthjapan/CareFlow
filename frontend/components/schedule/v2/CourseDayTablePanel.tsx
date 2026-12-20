'use client';

/**
 * CourseDayTablePanel — Wave 17 Phase B-2 メインパネル.
 *
 * Excel スケジュール枠組みに完全準拠した 1 画面構造
 * (Phase G-43 で Row 1 を flex 単一 toolbar 化。W-9/W-9b で両端配置に変更):
 *   ┌─ ヘッダー ────────────────────────────────────────────┐
 *   │  Row 1 (両端配置 toolbar, admin/manager only):                                 │
 *   │  [週を生成][週次ガイド] [新規患者登録][診断][最適化] │ [固定枠戻][全件保存] │
 *   │  (中段・右寄せ) [全件ピン留め][全件ピン留め解除] │ [今週全件固定][今週全件解除] │
 *   │  ─── border-t ────────────────────                                            │
 *   │  Row 2 (曜日タブ + 表示モード + 二次操作):                                      │
 *   │    [月][火][水][木][金][土][週] YYYY-Www                                       │
 *   │    [タイムライン | リスト] │ [戻る][進む][自動スタッフ割当][一斉スタッフ未割当] (右寄せ) │
 *   ├──────────────────────────────────────────────────────┤
 *   │  選択曜日の盤面 (縦タイムライン or 日リスト)             │
 *   │   - 本店 A / B / C / D / E / M + 都賀 A 等             │
 *   │   - タイムラインは 9:00〜18:00 の時間比例カード          │
 *   ├──────────────────────────────────────────────────────┤
 *   │  保留プール (DnD ソース)                                │
 *   └──────────────────────────────────────────────────────┘
 *
 * Phase 2 (2026-07): 旧「テーブル」表示 (CourseDayTable) を撤去し、日タブは
 *   [タイムライン | リスト] の 2 モードのみ。テーブルにしか無かった 4 機能
 *   (担当変更 / 訪問削除 / 「今週のみ」昇格 / プールへの DnD) は移設済み。
 *
 * 主な機能:
 *   - 曜日タブで月〜土を切替 (capacity_<wd> > 0 の曜日のみ表示)
 *   - Phase G-41: 「週を生成」「自動スタッフ割付」「全面最適化」「プール投入」 を Row 1 (右寄せ) に再収容.
 *     mutation pending 状態は内部で算出し、二次操作 (固定枠戻 / 一斉未割当) を多重実行から保護する.
 *   - 2026-07: 「自動スタッフ割付」を「自動スタッフ割当」に改称し、Row 2 の
 *     Group γ (一斉未割当の左隣) へ移動 (リセット→再割当の操作動線を隣接させる).
 *   - タイムライン列ヘッダの担当 dropdown で PATCH /api/v1/courses/{id}
 *   - プールカード → タイムライン列ドロップ → place-and-fix
 *
 * RBAC:
 *   - admin / manager: 編集可 (ドロップ + 担当変更 + 主要 4 + 二次操作 + 個別 reset)
 *   - staff: 閲覧のみ
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  DndContext,
  DragOverlay,
  PointerSensor,
  TouchSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { useSearchParams } from 'next/navigation';
import { format } from 'date-fns';
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Columns3,
  HeartPulse,
  ListChecks,
  Loader2,
  Redo2,
  RefreshCw,
  Route,
  Undo2,
  UserCheck,
  UserRound,
  Wrench,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  FEASIBILITY_FOCUS_EVENT,
  focusVisitCard,
  type FeasibilityFocusDetail,
} from '@/components/schedule/feasibility/FeasibilityBand';

import { Rakusuke } from '@/components/brand/Rakusuke';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { addDays, toWeekStart } from '@/components/schedule/WeekSelector';
import { ApiError } from '@/lib/api-client';
import { fetcher } from '@/lib/api/fetcher';
import {
  useAssignStaffOnly,
  useApplyStaffReview,
  type AutoCommittedNotice,
  type CrossOfficeNotice,
  type RescueSwapNotice,
  type ReviewItem,
  type SecondaryConstraintWarning,
  type StageAssignmentNotice,
  type UnresolvedGenderWarning,
  type UnresolvedNgWarning,
  type AssignStaffOnlyResponse,
} from '@/lib/queries/assign_staff_only';
import type { CopyWeekResult } from '@/lib/queries/copy_week';
import { useInboundSnapshots, useRestoreInboundSnapshot } from '@/lib/queries/integrations';
import {
  parseConstraintConfirmationDetail,
  type ConstraintWarning,
} from '@/lib/schemas/patient_ng_staff';
import { useStaffNgPatients } from '@/lib/queries/patient_ng_staff';
import { canViewAll } from '@/lib/rbac';
import { useCourses, useUpdateCourse, type CourseV2Read } from '@/lib/queries/courses';
import { useGenerateWeekOnly } from '@/lib/queries/generate_week';
import { useGenerateWeekPreview } from '@/lib/queries/week_clear';
import { useOffices } from '@/lib/queries/offices';
import { usePatients } from '@/lib/queries/patients';
import { useOpLogState, useUndoOpLog, useRedoOpLog, useInvalidateOpLog } from '@/lib/queries/opLog';
import { usePlaceAndFix } from '@/lib/queries/place_and_fix';
import { useStaffList } from '@/lib/queries/staff';
import {
  buildStaffEventsMap,
  useUpdateEventForDrag,
  useWeekStaffEvents,
} from '@/lib/queries/staff-events';
import { useWeekStaffOverrides, type WeekOverrideRead } from '@/lib/queries/staff-overrides';
import { useVisitAssignStaffWeek } from '@/lib/queries/visitAssignStaffWeek';
import { useCourseMoveWeekdayWeekOnly } from '@/lib/queries/courseMoveWeekday';
import type { EventRead } from '@/lib/schemas/staff-events';
import { useCreateVisit, useDeleteVisit, useVisits } from '@/lib/queries/visits';
import { useBulkSyncWeekToFixedMutation } from '@/lib/api/patientSync';
import type { PatientFixedVisitV2Read } from '@/lib/schemas/v2/patient_fixed_visit';
import { classifyVisitDisplay } from '@/lib/schedule/visitVisibility';
import { jstDateOf } from '@/lib/format/patientStatus';
import {
  courseCodeIndex,
  effectiveCapacity,
  type CourseTemplateRead,
} from '@/lib/schemas/v2/course_template';
import { useWeekdayStaffCapacityLookup } from '@/lib/queries/weekday_staff_capacity';
import { usePfvCoursePresenceLookup } from '@/lib/queries/pfv_course_presence';
import {
  SEX_RESTRICTION_LABEL,
  coerceWeeklyPattern,
  formatPreferredTimeLabel,
  isSchedulableStatus,
  normalizePatientSexRestriction,
  type PatientRead,
} from '@/lib/schemas/patient';
import { isoWeekFromLocalDate, mondayOfIsoWeek } from '@/lib/format/isoWeek';

import {
  buildSameAddressKey,
  haversineKm,
  type CourseListItem as ScheduleCourseListItem,
  type VisitListItem as ScheduleVisitListItem,
} from '../WeekdayScheduleCard';
import { TimelineDayList } from '@/components/schedule/timeline/TimelineDayList';
import { BulkFixToPatternButton } from './BulkFixToPatternButton';
import { AssignWarningDialog, type ApprovedReviewItem } from './AssignWarningDialog';
import { ConstraintOverrideConfirmDialog } from './ConstraintOverrideConfirmDialog';
import { ackFlag, useConstraintConfirmRetry } from './useConstraintConfirmRetry';
import { BulkPoolInsertDialog } from './BulkPoolInsertDialog';
import { ClearWeekButton } from './ClearWeekButton';
import { RegisterPatientButton } from './RegisterPatientButton';
import { ScheduleHealthDialog } from './ScheduleHealthDialog';
import { ScopeOptimizeDialog } from './ScopeOptimizeDialog';
import { ScheduleReviewBanner } from './ScheduleReviewBanner';
import { WeeklyRitualGuideDialog } from './WeeklyRitualGuideDialog';
import { MakeWeekDialog, weekRangeLabel } from './MakeWeekDialog';
import { UnassignAllStaffButton } from './UnassignAllStaffButton';
import {
  floorToCourseSlot,
  getStaffEventsForWeekday,
  parseEventDraggableId,
  toMinutes,
  type CourseGridVisit,
  type PartnerLocation,
} from './courseGrid';
import { CourseWeekOverview, type WeekOverviewVisit } from './CourseWeekOverview';
import { StaffWeekBoard } from './StaffWeekBoard';
import { compareByStaffCode } from '@/lib/kana-sort';
import {
  coverAwareCollisionDetection,
  resolveDropTarget,
  UNASSIGNED_ROW_KEY,
  type BoardDragState,
  type ResolvedDropTarget,
} from './courseDnd';
import {
  PlacementConfirmDialog,
  PlacementConflictConfirmDialog,
  type PlacementConfirmDialogProps,
  type PlacementCourseOption,
} from './PlacementConfirmDialog';
// ─── 週空間 Phase E「今週の運転席」(docs/plans/week-cockpit-design.md §3) ───
// 部品は FE-A/FE-B が作成済み。ここ (FE-C) は結線だけを行う。
import { SyncBar } from './cockpit/SyncBar';
import { SmsNoticeButton } from '@/components/sms/SmsNoticeButton';
import { StaffWeekTimelineStack } from './cockpit/StaffWeekTimelineStack';
import { FixedEventRow } from './cockpit/FixedEventRow';
import { VisitActionMenu } from './cockpit/VisitActionMenu';
import { SubstitutePanel } from './cockpit/SubstitutePanel';
// ＋訪問（任意日付の訪問追加）— docs/plans/add-visit-anywhere-design.md Phase 1/3/4。
// 旧 `AddVisitDialog`（その日 1 件だけ・プール患者のみ）はこのモーダルに置き換えた。
import {
  AddVisitAnywhereDialog,
  type AddVisitAnywhereInitial,
  type AddVisitPatientOption,
} from './cockpit/AddVisitAnywhereDialog';
import {
  AddVisitResultDialog,
  buildAddVisitResultRows,
  type AddVisitResultRow,
} from './cockpit/AddVisitResultDialog';
import { executeAddVisitPlan, type AddVisitExecDone } from '@/lib/scheduling/addVisitExecutor';
import type { AddVisitPlan, VisitLite } from '@/lib/scheduling/addVisitPlan';
import { useProposeSlots } from '@/lib/queries/fieldBoard';
import { useConfirmFixedVisits } from '@/lib/queries/propose_confirm';
import type { VisitRead } from '@/lib/schemas/visit';
import { ServiceContentDialog } from './cockpit/ServiceContentDialog';
import {
  allStaffFixedKeys,
  fixedEventKey,
  resolveVisitRowKey,
  StaffTimelineView,
  type StaffSwapPayload,
  type StaffTimelineRow,
  type TimelineMarker,
  type TimelineVisit,
  type VisitMovePayload,
} from './cockpit/StaffTimelineView';
import {
  parseIsoDate,
  toMarkersByCell,
  unsentEventKey,
  unsentVisitKey,
  weekdayOfIso,
  type CockpitMarker,
  type CockpitMarkersByCell,
} from './cockpit/reconcileMarkers';
import {
  ASSIGN_CANDIDATES_KEY,
  useAssignCandidatesFetcher,
  useEventCancelWeek,
  useStaffOffWeek,
  useVisitCancelWeek,
  useVisitServiceOverride,
} from '@/lib/queries/cockpit';
import { AssignSuggestionPopover } from './cockpit/AssignSuggestionPopover';
import type { SuggestionBadgeMap, SuggestionBadgeState } from './cockpit/suggestionBadge';
import type { CockpitEventRead } from '@/lib/schemas/v2/cockpit';
import { useVisitFrequencyWeek } from '@/lib/queries/poolOverview';
import { offWeekLabel } from '@/lib/scheduling/visit-frequency';
import type { PoolOverviewItem, VisitFrequencyWeekItem } from '@/lib/schemas/v2/poolOverview';
import { ChangeScopeChoice } from '@/components/schedule/v2/ChangeScopeChoice';
import {
  parseTlColDroppableId,
  parseTlPairDraggableId,
  parseTlVisitDraggableId,
  TimelineDayBoard,
  TlPairDragGhost,
  TlVisitDragGhost,
  type StaffEventFrame,
  type TimelineCourseColumn,
} from '@/components/schedule/timeline/TimelineDayBoard';
import {
  WeekTimelineBoard,
  type WeekTimelineOption,
} from '@/components/schedule/timeline/WeekTimelineBoard';
import { AccompanimentBar } from '@/components/schedule/timeline/accompaniment/AccompanimentBar';
import { useAccompanimentController } from '@/components/schedule/timeline/accompaniment/useAccompanimentController';
import type { AccompanimentWeekVisit } from '@/components/schedule/timeline/accompaniment/types';
import { useTraineeAccompaniments } from '@/lib/queries/trainee_accompaniments';
import {
  augmentAssignedSlotsWithAccompaniment,
  buildAccompanimentLinkIndex,
  planSecondStaffToggle,
  type FulfillmentVisit,
} from '@/lib/scheduling/accompanimentFulfillment';
import { PartnerCourseDialog } from './PartnerCourseDialog';
import { cn } from '@/lib/utils';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { visitAccompaniments } from '@/lib/schemas/trainee_accompaniment';
import {
  countStaffDays,
  isCountedVisit,
  staffDayCountKey,
  type DayCountCompanion,
} from '@/lib/schedule/staffDayCount';
import type {
  ScheduleDay,
  ScheduleUnit,
  ScheduleView,
  ScheduleViewState,
} from '@/lib/schedule/scheduleViewState';
import { useUIStore } from '@/lib/stores/ui';
import { type TimelineRowMeta } from './CourseMoveTimeline';
import { PatientCard, type PatientCardData } from './PatientCard';
import { PatientScheduleDetailDialog } from './PatientScheduleDetailDialog';
import {
  POOL_DROPPABLE_ID,
  PoolCollapsedStrip,
  buildPoolDraggableId,
  parsePoolDraggableId,
} from './PoolPanel';
import { PoolOverviewPane } from './PoolOverviewPane';
// ⭐特別訪問週間チケットの DnD (`special-ticket-dnd-design-2026-09-08.md`)。
import {
  SpecialTicketCard,
  parseSpecialTicketDraggableId,
  specialTicketWeekdayLabel,
} from './SpecialTicketPlacePanel';
import {
  useSpecialVisitPool,
  usePlaceSpecialMark,
  SPECIAL_VISIT_KEY,
} from '@/lib/queries/specialVisitWeek';
import type { SpecialPoolTicket } from '@/lib/schemas/specialVisitWeek';
import type { Movability, SlotIndex } from '@/lib/schemas/v2/patient_fixed_visit';
// Phase G-44: 「希望訪問パターン」 vs 「実 visit 数」 の共通 utility.
import { countWeekVisits, getDesiredWeeklyVisitCount } from '@/lib/scheduling/preferred-visits';
// Phase G-55: 空き時間帯 (≥60分) 算出の共有 util (mobile FieldBoard と共通).
import {
  computeFreeGaps,
  businessBlocksFromHours,
  BUSINESS_BLOCKS,
  fmtHM,
  parseHM,
  SAME_ADDRESS_PAIR_MIN_OCCUPANCY,
  type FreeGap,
} from '@/lib/scheduling/freeGaps';
// T-2 ②-b: タイムラインカード DnD (15分スナップ) → 二択 (この週だけ/固定パターン)。
import {
  genderPalette,
  snapYOffsetToMinutes,
  TL_DAY_END_MIN,
  TL_DAY_START_MIN,
} from '@/lib/scheduling/timeline';
import { TimelineMoveDialog } from '@/components/schedule/timeline/TimelineMoveDialog';
import { useVisitMoveWeekOnly } from '@/lib/queries/visitMoveWeekOnly';
import { useGuardedMutation } from '@/components/schedule/v2/patientNotActiveGateContext';
import type { ChangeScopeValue } from '@/components/schedule/v2/ChangeScopeChoice';
// T-2 ②-a: 空き枠クリック → 登録モーダル (訪問=place-and-fix / イベント=複数スタッフ一括登録).
import {
  SlotRegisterDialog,
  type SlotPatientOption,
} from '@/components/schedule/timeline/SlotRegisterDialog';
import { TimelineEventAddDialog } from '@/components/schedule/timeline/TimelineEventAddDialog';
import { EventEditDialog } from '@/app/(app)/staff/[id]/_components/EventEditDialog';
import { SendEventsToKaipokeDialog } from './SendEventsToKaipokeDialog';
import { ImportEventsFromKaipokeDialog } from './ImportEventsFromKaipokeDialog';
// Phase G-88: 営業時間設定を空き枠表示に反映 (取得前/失敗時は既定枠にフォールバック).
import { useSchedulingSettings } from '@/lib/queries/schedulingSettings';

// ─────────────────────────────────────────────────────────────────────────
// Constants
// ─────────────────────────────────────────────────────────────────────────

/** 表示曜日 (月〜土の 6 つ). 日曜は除外. */
export const DISPLAY_WEEKDAYS = [0, 1, 2, 3, 4, 5] as const;
const WEEKDAY_LABELS = ['月', '火', '水', '木', '金', '土'] as const;

/**
 * NG スタッフ / 性別制限 (patient-ng-staff-design.md §7-2) の確認ダイアログ文言。
 * 経路ごとに動詞を合わせる (BE は同一の 422 を返す)。
 */
const MOVE_CONSTRAINT_TEXT = {
  title: 'それでも移動しますか？',
  description: 'この移動先の担当者は、次の制約に抵触します',
  confirmLabel: '移動する',
} as const;
const PLACE_CONSTRAINT_TEXT = {
  title: 'それでも配置しますか？',
  description: 'この配置先の担当者は、次の制約に抵触します',
  confirmLabel: '配置する',
} as const;
/** 🛌 休みにする (staff-off-week) の 422 確認文言。その日の予定をまとめて渡す。 */
const OFF_CONSTRAINT_TEXT = {
  title: '確認して引き受けてもらいますか？',
  description:
    'この日の予定に、引き受ける方の NG スタッフ / 性別制限に該当する患者様が含まれます。内容を確認のうえ、この日の分だけ引き受けてもらいます。',
  confirmLabel: '引き受けてもらう',
} as const;
/** 訪問 1 件の担当付け替え (visit-assign-staff-week) の 422 確認文言。 */
const ASSIGN_CONSTRAINT_TEXT = {
  title: '確認して付け替えますか？',
  description:
    'この患者様の NG スタッフ / 性別制限に該当します。内容を確認のうえ、この訪問だけ付け替えます。',
  confirmLabel: '付け替える',
} as const;

// ─────────────────────────────────────────────────────────────────────────
// dnd-kit helpers (プール用 draggable id)
//
// W37 Phase 3-B: slot 番号付き id (`pool-patient:{id}:slot:0|1`) も解釈する.
// 構築は `buildPoolDraggableId(id, slot)` (PoolPanel から re-export)、
// 解析は `parsePoolDraggableId` を経由して旧形式と新形式を統一する。
// `parsePatientDraggableId` は patient_id だけが欲しい既存の drag end handler
// 用に薄いラッパとして残す (slot 情報は handleDragEnd で活用する Phase 3-C
// で `parsePoolDraggableId` を直接呼ぶ想定)。
// ─────────────────────────────────────────────────────────────────────────

function parsePatientDraggableId(id: string): string | null {
  const parsed = parsePoolDraggableId(id);
  return parsed ? parsed.patientId : null;
}

/**
 * ドロップ先の論理位置 (曜日 × コース × 時刻).
 *
 * Phase 2 で日テーブル (`course-day-cell:` droppable) を撤去したあとは、
 * タイムライン列 (`tl-col:`) へのドロップ Y 座標から合成する「仮想セル」だけが
 * この形を作る。プール配置 (パリティ①) / イベント移動 (パリティ②) の双方が
 * 旧テーブルと同一の後段フローを共有するための中間表現。
 */
type DropCell = { weekday: number; courseTemplateId: string; time: string };

// ─────────────────────────────────────────────────────────────────────────
// Error helpers
// ─────────────────────────────────────────────────────────────────────────

function formatErr(err: unknown): string {
  if (err instanceof ApiError) return `${err.status} ${err.message}`;
  if (err instanceof Error) return err.message;
  return '不明なエラー';
}

/**
 * ⭐ の曜日移動が衝突したときの 409 を読む
 * (`dnd-all-views-design-2026-09-08.md` §2-3)。BE の body:
 *   `{"detail": {"code": "special_mark_cell_conflict", "existing_mark_id": "..", ..}}`
 * `existing_mark_id` は競合の取りこぼし対策で **null のことがある** (BE 明示)。
 * その場合は「そちらを配置しますか？」を出せないので、呼び出し側が最新化を促す。
 * それ以外のエラーは null (= 通常のエラー処理へ)。
 */
function parseSpecialMarkCellConflict(err: unknown): { existingMarkId: string | null } | null {
  if (!(err instanceof ApiError) || err.status !== 409) return null;
  const body = err.body;
  if (typeof body !== 'object' || body === null) return null;
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail !== 'object' || detail === null) return null;
  const d = detail as { code?: unknown; existing_mark_id?: unknown };
  if (d.code !== 'special_mark_cell_conflict') return null;
  return {
    existingMarkId:
      typeof d.existing_mark_id === 'string' && d.existing_mark_id ? d.existing_mark_id : null,
  };
}

/**
 * 2 名で訪問を 1 行で持つ訪問 (本番の形: required_staff_count=2・visit_group_id なし・
 * 2 人目は secondary_staff_id) の 2 人目。1 行でない・2 人目がいなければ null。
 */
function pairSecondaryOf(v: {
  required_staff_count?: number | null;
  visit_group_id?: string | null;
  secondary_staff_id?: string | null;
}): string | null {
  if ((v.required_staff_count ?? 1) < 2 || v.visit_group_id) return null;
  return v.secondary_staff_id ?? null;
}

/** 文字コード順 (backend の Python の文字列比較と同じ順). */
function cmpCodeUnits(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * 2 名で訪問を 1 行で持つ訪問の「2 人目のコース」(その日の courses の 1 つ)。
 * backend の ``pair_visit.load_pair_partner_courses`` と同じ引き方:
 *   1. 固定訪問の slot_index=1 の行のひな形のコース (特別週で特別週の枠がある方は
 *      特別週の枠)。隔週の A/B は画面では週を判定しないため、同じ曜日の slot 0 と
 *      訪問する週 (visit_week) が違う slot 1 は使わず 2 へ回す (訪問がある =
 *      slot 0 の週なので、同じ週の枠なら slot 1 もその週に当たる)。
 *   2. 1 で引けなければ、その日のコースのうち担当が secondary_staff_id の人のコース
 *      (1 人目のコースと同じ拠点を先に、コースの記号・id の順)。
 * どちらでも引けない・1 人目のコースと同じなら null。
 * 1 人目のコースが無い (担当なしの行) 訪問は、``day`` (訪問日の曜日と ISO 週) を渡したとき
 * だけ同じ引き方をする (backend も訪問日で引き、拠点の優先なしでコースの記号・id の順)。
 */
export function resolvePairPartnerCourse(args: {
  visit: {
    course_id?: string | null;
    required_staff_count?: number | null;
    visit_group_id?: string | null;
    secondary_staff_id?: string | null;
  };
  pfvs: ReadonlyArray<
    Pick<PatientFixedVisitV2Read, 'mode' | 'weekday' | 'slot_index' | 'course_template_id'> & {
      visit_week?: string | null;
    }
  >;
  specialWeek: boolean;
  templates: CourseTemplateRead[];
  courses: CourseV2Read[];
  day?: { weekday: number; isoYear: number; isoWeek: number };
}): CourseV2Read | null {
  const { visit, pfvs, specialWeek, templates, courses, day } = args;
  if ((visit.required_staff_count ?? 1) < 2 || visit.visit_group_id) return null;
  const found = visit.course_id ? courses.find((c) => c.id === visit.course_id) : undefined;
  const primary = found
    ? {
        id: found.id,
        office_id: found.office_id,
        iso_year: found.iso_year,
        iso_week: found.iso_week,
        weekday: found.weekday,
      }
    : !visit.course_id && day
      ? {
          id: null,
          office_id: null,
          iso_year: day.isoYear,
          iso_week: day.isoWeek,
          weekday: day.weekday,
        }
      : null;
  if (!primary) return null;
  const { iso_year: isoYear, iso_week: isoWeek, weekday } = primary;
  const mode = specialWeek && pfvs.some((p) => p.mode === 'special') ? 'special' : 'normal';
  const slotOf = (idx: number) =>
    pfvs.find((p) => p.mode === mode && p.weekday === weekday && (p.slot_index ?? 0) === idx);
  const slot1 = slotOf(1);
  const slot0 = slotOf(0);
  const sameWeek =
    mode === 'special' ||
    !slot0 ||
    (slot1?.visit_week ?? 'every') === (slot0.visit_week ?? 'every');
  if (slot1?.course_template_id && sameWeek) {
    const tpl = templates.find((t) => t.id === slot1.course_template_id);
    const c = tpl
      ? findCourseForTemplate({ template: tpl, weekday, isoYear, isoWeek, courses })
      : null;
    if (c && c.id !== primary.id) return c;
  }
  const sec = visit.secondary_staff_id;
  if (!sec) return null;
  const cands = courses
    .filter(
      (c) =>
        !c.deleted_at &&
        c.id !== primary.id &&
        c.assigned_staff_id === sec &&
        c.iso_year === isoYear &&
        c.iso_week === isoWeek &&
        c.weekday === weekday,
    )
    .sort(
      (a, b) =>
        Number(a.office_id !== primary.office_id) - Number(b.office_id !== primary.office_id) ||
        cmpCodeUnits(String(a.code), String(b.code)) ||
        cmpCodeUnits(a.id, b.id),
    );
  return cands[0] ?? null;
}

/** Wave 39: 通算分 (= H*60+M) → "HH:MM". 範囲外チェックはしない (clamp は呼出側). */
function formatHHMM(totalMinutes: number): string {
  const m = Math.max(0, totalMinutes);
  const hh = Math.floor(m / 60);
  const mm = m % 60;
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

// ─────────────────────────────────────────────────────────────────────────
// Course resolution helpers
// ─────────────────────────────────────────────────────────────────────────

/**
 * (course_template, weekday, isoYear, isoWeek) に対応する週次コース行を引く。
 *
 * 一致条件 (CareFlow Wave Next 2 [H1] 対応):
 *   1. exact match: template.label (大文字) === course.code (大文字)
 *      → 例: label='A' & code='A', label='M' & code='M', label='M2' & code='M2'
 *   2. M overflow fallback: course.code が M-prefix (M2..M9) かつ
 *      template.label === 'M' の場合 (専用 M2/M3 template が同 office に
 *      seed されていなくても 'M' template に表示できるようにする).
 *   3. legacy 1-char match: code が 1 文字 (A-E, M) で template.label の
 *      先頭 1 文字と一致 (旧運用との後方互換: label='Aコース' → code='A').
 */
export function findCourseForTemplate(args: {
  template: CourseTemplateRead;
  weekday: number;
  isoYear: number;
  isoWeek: number;
  courses: CourseV2Read[];
}): CourseV2Read | null {
  const { template, weekday, isoYear, isoWeek, courses } = args;
  const labelUp = (template.label || '').trim().toUpperCase();
  const labelFirst = labelUp.slice(0, 1);
  const found = courses.find((c) => {
    if (c.office_id !== template.office_id) return false;
    if (c.iso_year !== isoYear || c.iso_week !== isoWeek || c.weekday !== weekday) return false;
    if (c.deleted_at) return false;
    const codeUp = String(c.code).toUpperCase();
    // 1) exact match
    if (codeUp === labelUp) return true;
    // 2) M overflow fallback: code='M2'/'M3' などで template.label='M' に流す.
    //    (M2/M3 専用 template があるならそちらが exact match で先に拾われる.)
    if (labelUp === 'M' && /^M\d+$/.test(codeUp)) {
      return true;
    }
    // 2b) 臨時コース fallback (カイポケ取り込み R-3): code='臨2'..'臨9' を
    //     label='臨時' (先頭 '臨') の template に流す。'臨' 自体は 3) で拾われる。
    //     codeUp/labelFirst は toUpperCase 済みだが CJK には no-op (無害)。
    if (labelFirst === '臨' && /^臨\d$/.test(codeUp)) {
      return true;
    }
    // 3) legacy 1-char fallback (label='Aコース' → code='A' 等)
    if (codeUp.length === 1 && codeUp === labelFirst) return true;
    return false;
  });
  return found ?? null;
}

// ─────────────────────────────────────────────────────────────────────────
// Component props
// ─────────────────────────────────────────────────────────────────────────

export interface CourseDayTablePanelProps {
  weekStart: Date;
  /** null = 全拠点モード, それ以外は単一拠点フィルタ. */
  officeId: string | null;
  canEdit: boolean;
  /**
   * 上部折りたたみ時のコンパクト行に「週の切替」を出すためのハンドラ (2026-08-23)。
   * 未指定なら週切替は描画しない (= 上部 Card が出ている前提の従来利用)。
   */
  onWeekChange?: (weekStart: Date) => void;
  /**
   * 上部折りたたみ時のコンパクト行 (週切替の右) に置く追加ツール
   * (例: 実現性チェックボタン・2026-08-31)。展開時はページ側のカードが同じものを描くため、
   * ここではコンパクト行にだけ出す。
   */
  compactExtra?: ReactNode;
  /**
   * 上部折りたたみ時のコンパクト行に「拠点フィルタ」を出すためのハンドラ (2026-08-23)。
   * 未指定なら拠点フィルタは描画しない。
   */
  onOfficeChange?: (officeId: string | null) => void;
  /**
   * 開いたときのタブ。スケジュール画面は 'staff'（職員スケジュール・PO 2026-10-13）を渡す。
   * 未指定は従来どおり 'week'（部品の試験は週ビュー前提）。
   */
  initialTab?: number | 'week' | 'staff';
  /**
   * 開いたときの「見る単位 × 曜日/週 × 形」(schedule-unit-switch-design-2026-10-21.md §2)。
   * 渡されたら initialTab より優先する (スケジュール画面は URL の値を渡す)。
   */
  initialViewState?: ScheduleViewState;
  /** 見る単位・曜日・形が変わったとき (ページが URL と見出しの説明文に使う)。 */
  onViewStateChange?: (state: ScheduleViewState) => void;
  /** 上部折りたたみ時の「ツール」一時展開に足す道具 (例: コースの作業場)。 */
  compactToolsExtra?: ReactNode;
}

/** 旧 initialTab → 見る単位 × 曜日/週 × 形 (部品の試験は initialTab を使い続ける)。 */
function viewStateFromInitialTab(tab: number | 'week' | 'staff'): ScheduleViewState {
  if (tab === 'staff') return { unit: 'staff', day: 'week', view: 'list' };
  if (tab === 'week') return { unit: 'course', day: 'week', view: 'list' };
  return { unit: 'course', day: tab, view: 'timeline' };
}

// ─────────────────────────────────────────────────────────────────────────
// Main component
// ─────────────────────────────────────────────────────────────────────────

export function CourseDayTablePanel({
  weekStart,
  officeId,
  canEdit,
  onWeekChange,
  initialTab = 'week',
  initialViewState,
  onViewStateChange,
  compactExtra,
  compactToolsExtra,
  onOfficeChange,
}: CourseDayTablePanelProps) {
  const { isoYear, isoWeek } = useMemo(() => isoWeekFromLocalDate(weekStart), [weekStart]);

  // ─── 上部折りたたみ (PO 要望 2026-08-23: 盤面を広く見せたい) ─────────
  // headerCollapsed = 見出し / 週セレクタ Card / ツールバー Row1・Row2 を隠し、
  // 週切替・曜日タブ・表示切替・戻る/進む・拠点フィルタを 1 行に集約する。
  // 全タブ共通・localStorage ('carelink-ui') に永続。
  const headerCollapsed = useUIStore((s) => s.scheduleHeaderCollapsed);
  const setHeaderCollapsed = useUIStore((s) => s.setScheduleHeaderCollapsed);
  // ─── トグル「非稼働を表示」(患者ステータス連動 Phase 3・design §3-4) ─────
  // 既定 OFF = 連動取消 (status_cancel) を隠す (= Phase 1/2 と同じ見え方)。
  // ON にすると残骸点検用に打ち消し線つきで出す。localStorage ('carelink-ui') に永続。
  const showInactive = useUIStore((s) => s.showInactiveVisits);
  const setShowInactive = useUIStore((s) => s.setShowInactiveVisits);
  // ─── トグル「取消を表示」(職員スケジュールのリスト盤・PO 判断 2026-10-04) ─────
  // 既定 OFF = 取消済みの訪問を盤面から隠す。ON で打ち消し線つきで出す (「取消をやめる」用)。
  const showCancelled = useUIStore((s) => s.showCancelledVisits);
  const setShowCancelled = useUIStore((s) => s.setShowCancelledVisits);
  // ─── 保留プールを細い帯に畳む (narrow-window-layout-design-2026-11-18.md C) ─────
  // 機械ごとに覚える。狭い窓の初回は AppShell が 1 度だけ畳む。
  const poolCollapsed = useUIStore((s) => s.schedulePoolCollapsed);
  const setPoolCollapsed = useUIStore((s) => s.setSchedulePoolCollapsed);
  // 畳んだままでも Row1/Row2 のボタン群をその場で一時展開する (「ツール」).
  const [compactToolsOpen, setCompactToolsOpen] = useState(false);
  // コンパクト表示の「その他 ▾」(一斉スタッフ未割当・非稼働を表示・拠点・D5)。
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  // 「その他 ▾」の中の一斉スタッフ未割当の確認。ダイアログは Popover の外に置き、
  // 開閉だけここで持つ (Popover が閉じても確認が消えないように)。
  const [unassignConfirmOpen, setUnassignConfirmOpen] = useState(false);
  // 「コース／職員」の切り替えの初回案内 (D9)。この端末で一度［わかった］を押したら出さない。
  const unitIntroSeen = useUIStore((s) => s.scheduleUnitIntroSeen);
  const setUnitIntroSeen = useUIStore((s) => s.setScheduleUnitIntroSeen);

  // ─── 見る単位 × 曜日/週 × 形 (schedule-unit-switch-design-2026-10-21.md §2) ─────
  // 曜日は 1 本 (コースと職員で同じ曜日を見る)。形は「曜日」と「週」で別々に覚える
  // (今どおり: 曜日の既定はタイムライン・週の既定はリスト。コースと職員では同じ値を使う)。
  // 既定は「職員・週・リスト」(今と同じ)。
  // 旧 activeTab / weekdayViewMode / weekViewMode / staffViewMode / staffTimelineDay は
  // ここから作る (盤面の分かれ道はそのまま読む)。
  const [viewState, setViewState] = useState<{
    unit: ScheduleUnit;
    day: ScheduleDay;
    dayView: ScheduleView;
    weekView: ScheduleView;
  }>(() => {
    const init = initialViewState ?? viewStateFromInitialTab(initialTab);
    return {
      unit: init.unit,
      day: init.day,
      dayView: init.day === 'week' ? 'timeline' : init.view,
      weekView: init.day === 'week' ? init.view : 'list',
    };
  });
  const { unit, day: selectedDay } = viewState;
  const view: ScheduleView = selectedDay === 'week' ? viewState.weekView : viewState.dayView;
  const setUnit = (next: ScheduleUnit) => setViewState((s) => ({ ...s, unit: next }));
  const setSelectedDay = (next: ScheduleDay) => setViewState((s) => ({ ...s, day: next }));
  const setView = (next: ScheduleView) =>
    setViewState((s) => (s.day === 'week' ? { ...s, weekView: next } : { ...s, dayView: next }));
  useEffect(() => {
    onViewStateChange?.({ unit, day: selectedDay, view });
  }, [unit, selectedDay, view, onViewStateChange]);
  // 職員の週もタイムライン (1 日の表 × 6 段の StaffWeekTimelineStack・PO 決定 2026-11-01) を持つ。
  const isStaffWeek = unit === 'staff' && selectedDay === 'week';
  const effectiveView: ScheduleView = view;
  const activeTab: number | 'week' | 'staff' = unit === 'staff' ? 'staff' : selectedDay;
  const activeWeekday = typeof activeTab === 'number' ? activeTab : 0;
  // timeline = 縦タイムライン (T-1) / list = 時刻順 visit リスト (月〜土)。
  // (曜日の形は週を見ている間も覚えたまま = 旧 weekdayViewMode と同じく独立)。
  const weekdayViewMode = viewState.dayView;
  // 週: timeline = 週タイムライン / overview = 全コース俯瞰 (ラベル「リスト」)。
  const weekViewMode: 'overview' | 'timeline' =
    viewState.weekView === 'timeline' ? 'timeline' : 'overview';
  // 職員: 曜日なら timeline / list (その曜日の列だけ)、週なら list (月〜土)。
  const staffViewMode = effectiveView;
  /** 職員タイムラインで見ている曜日 (0=月..5=土)。共通の曜日から作る。 */
  const staffTimelineDay = typeof selectedDay === 'number' ? selectedDay : 0;
  /** 職員の道具 (◎提案を見る) が対象にする曜日。 */
  const staffDays = useMemo(
    () => (typeof selectedDay === 'number' ? [selectedDay] : [0, 1, 2, 3, 4, 5]),
    [selectedDay],
  );

  // 一時展開した「ツール」はタブ/週を切り替えたら畳む (2026-08-23)。
  // 盤面のドラッグ開始でも畳む (handleDragStart)。
  // 職員の表示では activeTab が 'staff' のまま変わらないので、曜日 (selectedDay) でも畳む。
  useEffect(() => {
    setCompactToolsOpen(false);
    setMoreMenuOpen(false);
  }, [activeTab, selectedDay, weekStart]);
  // ベルの「来週のお知らせを開く」などで ?sms=week|changes が付いて来たら、畳んだままでも
  // ［予定のお知らせ］を出す (ボタンが隠れていると、ダイアログを開く処理が動かないため)。
  const smsParam = useSearchParams()?.get('sms') ?? null;
  useEffect(() => {
    if (smsParam && headerCollapsed) setCompactToolsOpen(true);
  }, [smsParam, headerCollapsed]);

  // ─── Master data ────────────────────────────────────────────────────
  const officesQuery = useOffices({ limit: 50 });
  const offices = officesQuery.allOffices;

  const staffListQuery = useStaffList({ limit: 200 });
  const allStaff = useMemo(() => staffListQuery.data ?? [], [staffListQuery.data]);

  // ─── 表示拠点 (course_templates / staff dropdown 用) ───────────────
  // 単一拠点モードならその office のみ。全拠点モードは全 office を対象。
  const officeIdsToFetch = useMemo(() => {
    if (officeId) return [officeId];
    return offices.map((o) => o.id);
  }, [officeId, offices]);

  const { data: session, status: sessionStatus } = useSession();
  const accessToken = session?.accessToken ?? null;
  const refreshToken = session?.refreshToken ?? null;
  // 読み取りの範囲 (一般も管理者と同じ範囲を見る・staff-view-all-design-2026-12-20)。
  // 操作の可否は canEdit のまま。
  const viewAll = canViewAll(session?.user?.role);

  // 各拠点のテンプレートを並列 fetch.
  const templatesQueries = useQueries({
    queries: officeIdsToFetch.map((oid) => ({
      queryKey: ['course-templates', 'list', oid],
      enabled: sessionStatus === 'authenticated' && Boolean(oid),
      queryFn: () =>
        fetcher<CourseTemplateRead[]>(
          `/api/v1/course-templates?office_id=${encodeURIComponent(oid)}`,
          { accessToken, refreshToken },
        ),
    })),
  });

  // Wave 18 Codex-fix 中-2: ``templatesQueries`` は ``useQueries`` が毎回新しい
  // 配列インスタンスを返すため、そのまま deps に置くと毎レンダーで useMemo が
  // 再評価され、結果として ``templates`` の参照が安定しない (= 下流の
  // ``courseTablesForActiveDay`` 等のキャッシュも壊れる)。
  //
  // データ識別子 (dataUpdatedAt + status) を join した stable key を deps に
  // することで、各 query の状態が変わったときだけ再計算するようにする。
  // ``q.data`` は TanStack Query が refetch ごとに新しい参照を返すため、
  // dataUpdatedAt のほうが安定 dep として正しい。
  const templatesDepKey = templatesQueries.map((q) => `${q.dataUpdatedAt}:${q.status}`).join(',');
  const templates = useMemo<CourseTemplateRead[]>(() => {
    return templatesQueries.flatMap((q) => q.data ?? []).filter((t) => !t.deleted_at);
    // ESLint exhaustive-deps を満たしつつ stable identity を維持するため、
    // ``templatesQueries`` ではなく派生 stable key (``templatesDepKey``) を deps に置く。
    // ``templatesQueries`` 自体は毎レンダー新インスタンスだが、中身が同じ
    // (= 同 dataUpdatedAt / status) なら計算結果も同じなので問題ない。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [templatesDepKey]);

  // ─── Patients (プール + 氏名 / 住所解決) ──────────────────────────
  const patientsQuery = usePatients({ limit: 500 });
  const allPatients = useMemo(() => patientsQuery.data?.items ?? [], [patientsQuery.data]);
  const patientById = useMemo(() => {
    const m = new Map<string, PatientRead>();
    for (const p of allPatients) m.set(p.id, p);
    return m;
  }, [allPatients]);
  // T-4: 提案系タイムライン (CourseMoveTimeline 等) のカード視覚言語用メタ。
  // 性別ウォッシュ・条件ピル・📍住所を患者マスタから FE join する (API 不変)。
  // note: allPatients は limit=500 — 超過分の患者は中立色になるだけ (安全な劣化)。
  const patientRowMetaById = useMemo(() => {
    const m = new Map<string, TimelineRowMeta>();
    for (const p of allPatients) {
      m.set(p.id, {
        sex: p.sex ?? null,
        address: p.address ?? null,
        condLabel:
          p.sex_restriction === 'female_only'
            ? '👩女性のみ'
            : p.sex_restriction === 'male_only'
              ? '👨男性のみ'
              : null,
      });
    }
    return m;
  }, [allPatients]);

  // ─── Visits (当週) ────────────────────────────────────────────────
  const weekStartStr = format(weekStart, 'yyyy-MM-dd');
  const weekEndStr = format(addDays(weekStart, 6), 'yyyy-MM-dd');
  const visitsQuery = useVisits({ week_start: weekStartStr, week_end: weekEndStr });
  const weekVisits = useMemo(() => visitsQuery.data?.items ?? [], [visitsQuery.data]);

  /**
   * visit_id → 訪問単位のサービス内容上書き (mig 0078)。盤面用の型
   * (WeekOverviewVisit) には持たせず、VisitActionMenu の表示だけに使う
   * (盤面の見た目は変わらない = カイポケへ送る値だけの話なので)。
   */
  const serviceOverrideByVisitId = useMemo(() => {
    const m = new Map<string, string | null>();
    for (const v of weekVisits) m.set(v.id, v.kaipoke_service_override ?? null);
    return m;
  }, [weekVisits]);

  // ─── Phase G-21 T4 reviewer C2: visit ↔ PFV 逆引き ──────────────
  // BE visits API は現状 `fixed_visit_id` / `is_pinned` を返さない. FE 側で
  // 当週 visit に出現する患者群の PFV を per-patient `useQueries` で並列 fetch
  // し、 `(patient_id, weekday, start_time, slot_index)` で join して
  // `pfvByVisitKey` を構築する. visitsByCourse builder 側でこの map を引いて
  // `CourseGridVisit.fixed_visit_id` / `is_pinned` を populate する.
  //
  // 並列 fetch 件数は当週出現患者の uniq 数 (= 通常 30 〜 80 件). TanStack Query
  // が同 queryKey で重複 fetch を抑止するため、 PatientFixedVisitsPanel と同じ
  // patient で開いていれば cache hit する.
  const pfvPatientIds = useMemo(() => {
    const s = new Set<string>();
    for (const v of weekVisits) s.add(v.patient_id);
    return Array.from(s).sort();
  }, [weekVisits]);

  const pfvQueries = useQueries({
    queries: pfvPatientIds.map((pid) => ({
      queryKey: ['patients', pid, 'fixed-visits', 'all'] as const,
      enabled: sessionStatus === 'authenticated' && Boolean(pid),
      queryFn: () =>
        fetcher<PatientFixedVisitV2Read[]>(`/api/v1/patients/${pid}/fixed-visits`, {
          accessToken,
          refreshToken,
        }),
      // 5 分 cache (= PFV は頻繁に変わらない / pin toggle 時は invalidate される).
      staleTime: 5 * 60 * 1000,
    })),
  });

  // `(patient_id, weekday, "HH:MM", slot_index) → PFV` のフラット lookup.
  // queries 配列は参照不安定なので dataUpdatedAt + status 派生キーで stable dep.
  const pfvQueriesDepKey = pfvQueries.map((q) => `${q.dataUpdatedAt}:${q.status}`).join(',');
  const pfvByVisitKey = useMemo(() => {
    const m = new Map<string, PatientFixedVisitV2Read>();
    pfvPatientIds.forEach((pid, i) => {
      const list = pfvQueries[i]?.data ?? [];
      for (const pfv of list) {
        // 当週は通常 mode のみ join 対象 (special week 切替は別 layer の責務).
        if (pfv.mode !== 'normal') continue;
        const hhmm = (pfv.start_time ?? '').slice(0, 5);
        const slot = pfv.slot_index ?? 0;
        m.set(`${pid}:${pfv.weekday}:${hhmm}:${slot}`, pfv);
      }
    });
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pfvPatientIds.join(','), pfvQueriesDepKey]);

  // `(patient_id, weekday, slot_index) → PFV` の **時刻を含まない** lookup (2026-08-08).
  //
  // 上の pfvByVisitKey は開始時刻まで含めた完全一致なので、型とズレている訪問は
  // 「固定枠なし」と区別がつかない。ズレを可視化し、ピン留めできない理由を正確に
  // 伝える (「固定訪問スケジュールは 13:00 です」) には、時刻抜きで引ける必要がある。
  const pfvByPatientWeekdaySlot = useMemo(() => {
    const m = new Map<string, PatientFixedVisitV2Read>();
    pfvPatientIds.forEach((pid, i) => {
      const list = pfvQueries[i]?.data ?? [];
      for (const pfv of list) {
        if (pfv.mode !== 'normal') continue;
        m.set(`${pid}:${pfv.weekday}:${pfv.slot_index ?? 0}`, pfv);
      }
    });
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pfvPatientIds.join(','), pfvQueriesDepKey]);

  // ─── Courses (当週: course_template の逆引き / 担当 dropdown 用) ──
  const coursesQuery = useCourses({ iso_year: isoYear, iso_week: isoWeek, limit: 200 });
  const courses = useMemo(() => coursesQuery.data ?? [], [coursesQuery.data]);

  // ─── Phase G-88: 営業時間設定 → 空き枠 (取得前/失敗時は既定枠にフォールバック) ──
  const schedulingSettingsQuery = useSchedulingSettings();
  const businessBlocks = useMemo(() => {
    const v = schedulingSettingsQuery.data?.values;
    return businessBlocksFromHours(v?.business_start, v?.business_end) ?? BUSINESS_BLOCKS;
  }, [schedulingSettingsQuery.data]);
  /**
   * 設定画面の「1コースの最大人数」(事業所全体で 1 つ)。件数の色と A〜E の定員に使う
   * (schedule-unit-switch-design-2026-10-21.md §3・§4)。読めないときは null。
   */
  const maxPatientsPerCourse: number | null =
    schedulingSettingsQuery.data?.values.max_patients_per_course ?? null;

  // ─── スタッフ数連動の有効定員 (週ビューのコース「休」/定員を auto-schedule と統一) ──
  // (office_id, weekday) → 稼働スタッフ数. A-E コースは effectiveCapacity で
  // index < min(staffCount, courseCodesMax) なら開講 (定員6), else 休 (定員0).
  // M系は従来の静的 capacity_<曜日> を使う (effectiveCapacity が両方扱う).
  const { staffCountFor, managerCountFor, courseCodesMax } = useWeekdayStaffCapacityLookup({
    iso_year: isoYear,
    iso_week: isoWeek,
    office_id: officeId,
  });

  // ─── PO 2026-07-09: PFV に含まれるコースを「正」として列を出す (和集合の根拠) ──
  // (course_template_id, weekday) → PFV 件数. スタッフ数連動が 0 でも PFV があれば
  // 列を隠さない (= 既存訪問を可視に保つ). effectiveCapacity と和集合で判定する.
  const { pfvCountFor } = usePfvCoursePresenceLookup();

  // Phase G-25: 担当 dropdown は全拠点解放 (= 拠点を超えて配置可能).
  // 自動算出 (run_v2_pipeline) は引き続き拠点内のみだが、 手動 dropdown は全 active staff を表示.
  // 各 option には 「氏名 (拠点名)」 形式で所属を併記 (= CourseDayTable 側で format).
  const staffByOffice = useMemo(() => {
    // 新人同行 §8: 新人 (is_trainee) はコース担当にできない → 担当 dropdown から除外。
    // BE PATCH /courses でも 422 で二重防御。フラグ OFF で自動的に候補へ復帰する。
    const allActive = [...allStaff]
      .filter((s) => s.status === 'active' && !s.is_trainee)
      .sort((a, b) => {
        // 主担当拠点 → kana/氏名 でソート
        const oa = a.primary_office_id ?? '';
        const ob = b.primary_office_id ?? '';
        if (oa !== ob) return oa.localeCompare(ob);
        return (a.kana ?? a.name).localeCompare(b.kana ?? b.name, 'ja');
      });
    // 全 course_template に同じリストを返す (= office_id で絞らない)
    const m = new Map<string, typeof allStaff>();
    // 既存 callsite が staffByOffice.get(office_id) で取得するため、 全 office_id に対して
    // 同じ list を返す map を構築する.
    const officeIds = new Set<string>();
    for (const s of allStaff) {
      if (s.primary_office_id) officeIds.add(s.primary_office_id);
    }
    for (const o of offices) {
      officeIds.add(o.id);
    }
    for (const oid of officeIds) {
      m.set(oid, allActive);
    }
    return m;
  }, [allStaff, offices]);

  // ─── Wave 27 Phase B-1: 当週全スタッフの events バッチ取得 ─────────────
  const allStaffIds = useMemo(() => allStaff.map((s) => s.id), [allStaff]);
  const weekStartDate = useMemo(() => weekStart, [weekStart]);
  const weekEndDate = useMemo(() => addDays(weekStart, 6), [weekStart]);
  const { data: staffEventsData } = useWeekStaffEvents(allStaffIds, weekStartDate, weekEndDate);

  /** staffId → EventRead[] のルックアップ Map */
  const staffEventsByStaff = useMemo(
    () => buildStaffEventsMap(allStaffIds, staffEventsData),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [allStaffIds.join(','), staffEventsData],
  );

  /**
   * Wave 39: 全スタッフ events を「event_id → {event, staffId}」にフラット化.
   * D&D で event をドロップした際:
   *   - drop 先 cell の course.assigned_staff_id を「移動先 staff_id」として PATCH
   *   - 元 staff_id (= URL パラメータ) は eventById から逆引きする
   *   - 衝突チェック (案 K) も同 Map を走査して判定する
   */
  const eventById = useMemo(() => {
    const m = new Map<string, { event: EventRead; staffId: string }>();
    for (const [staffId, events] of staffEventsByStaff.entries()) {
      for (const ev of events) {
        m.set(ev.id, { event: ev, staffId });
      }
    }
    return m;
  }, [staffEventsByStaff]);

  // ─── 当該週に visit が実在する course_id の集合 (列の表示条件 ③ の根拠) ──
  // course は曜日固定なので course_id を持つ visit があれば「その曜日に訪問実在」。
  const courseIdsWithVisits = useMemo(() => {
    const s = new Set<string>();
    for (const v of weekVisits) {
      const cid = v.course_id ?? null;
      if (cid) s.add(cid);
    }
    return s;
  }, [weekVisits]);

  // ─── 表示するコース一覧: 「拠点 × テンプレート」を活性曜日で表示判定 (和集合) ──
  // PO 2026-07-09: 列の表示条件は以下の和集合 (どれか 1 つでも真なら表示):
  //   ① スタッフ数連動 effectiveCapacity>0 (A-E は staff_count, M系は静的 capacity)。
  //   ② PFV presence: 固定訪問 (PFV) にこのテンプレ×曜日のコースが含まれる (= 正)。
  //   ③ 当該曜日にこのテンプレのコースへ実在する visit がある。
  // これによりスタッフ削除等で列ごと消えて既存訪問が管理画面から不可視になる事故を防ぐ。
  const courseTablesForActiveDay = useMemo(() => {
    const list: Array<{
      template: CourseTemplateRead;
      officeName: string;
    }> = [];
    for (const t of templates) {
      const staffCount = staffCountFor(t.office_id, activeWeekday);
      const capacityOpen = effectiveCapacity(t, activeWeekday, staffCount, courseCodesMax) > 0;
      const pfvOpen = pfvCountFor(t.id, activeWeekday) > 0;
      let visitOpen = false;
      if (!capacityOpen && !pfvOpen) {
        const course = findCourseForTemplate({
          template: t,
          weekday: activeWeekday,
          isoYear,
          isoWeek,
          courses,
        });
        visitOpen = course ? courseIdsWithVisits.has(course.id) : false;
      }
      if (!capacityOpen && !pfvOpen && !visitOpen) continue;
      const officeName = offices.find((o) => o.id === t.office_id)?.name ?? '';
      list.push({ template: t, officeName });
    }
    // 表示順: 拠点名 → label (A/B/C/.../M)
    list.sort((a, b) => {
      const oa = a.officeName.localeCompare(b.officeName, 'ja');
      if (oa !== 0) return oa;
      return (a.template.label || '').localeCompare(b.template.label || '', 'ja');
    });
    return list;
  }, [
    templates,
    offices,
    activeWeekday,
    staffCountFor,
    courseCodesMax,
    pfvCountFor,
    isoYear,
    isoWeek,
    courses,
    courseIdsWithVisits,
  ]);

  // ─── PO 2026-07-09: スタッフ不足バナー (表示 A-E 列数 > 稼働スタッフ数) ──
  // 列は PFV/visit の和集合でも出るため、稼働スタッフが足りない拠点を曜日単位で警告する。
  // A-E コースのみ対象 (M系は静的定員なので除外)。拠点ごとに 1 行。
  const staffShortageBanners = useMemo(() => {
    const aeCountByOffice = new Map<string, number>();
    for (const { template } of courseTablesForActiveDay) {
      if (courseCodeIndex(template.label) === null) continue; // M系は対象外
      aeCountByOffice.set(template.office_id, (aeCountByOffice.get(template.office_id) ?? 0) + 1);
    }
    const wdLabel = WEEKDAY_LABELS[activeWeekday] ?? '';
    const out: Array<{ officeId: string; message: string }> = [];
    for (const [oid, aeCount] of aeCountByOffice) {
      const staff = staffCountFor(oid, activeWeekday);
      if (aeCount > staff) {
        const officeName = offices.find((o) => o.id === oid)?.name ?? '';
        out.push({
          officeId: oid,
          message: `⚠ スタッフ不足: ${officeName} ${wdLabel}曜 は コース${aeCount}本 に対して稼働スタッフ ${staff}名 です。担当を確認してください。`,
        });
      }
    }
    out.sort((a, b) => a.message.localeCompare(b.message, 'ja'));
    return out;
  }, [courseTablesForActiveDay, staffCountFor, activeWeekday, offices]);

  // ─── Wave 18 Phase B-6 / Wave 37 P3-C: course_id → course_template_id の逆引き ──
  // (元 line 467 から移設: visitsByCourse / partner ラベル解決から参照されるため上に移動)
  //
  // CareFlow Wave Next 2 [H1]: M overflow (M2..M9) を考慮した照合.
  // findCourseForTemplate と同じ規則:
  //   1) exact match (label 大文字 === code 大文字)
  //   2) M overflow fallback (code が M2..M9, label が 'M')
  //   3) legacy 1-char fallback (code 長さ 1 で label 先頭文字一致)
  const courseTemplateByCourseId = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of courses) {
      const codeUp = String(c.code).toUpperCase();
      const tpl =
        // 1) exact label match を最優先
        templates.find(
          (t) => t.office_id === c.office_id && (t.label || '').trim().toUpperCase() === codeUp,
        ) ??
        // 2) M overflow (M2..M9) → 'M' template fallback
        (/^M\d+$/.test(codeUp)
          ? templates.find(
              (t) => t.office_id === c.office_id && (t.label || '').trim().toUpperCase() === 'M',
            )
          : undefined) ??
        // 2b) 臨時コース (臨2..臨9) → label 先頭 '臨' template fallback (R-3)
        (/^臨\d$/.test(codeUp)
          ? templates.find(
              (t) => t.office_id === c.office_id && (t.label || '').trim().slice(0, 1) === '臨',
            )
          : undefined) ??
        // 3) legacy 1-char fallback
        (codeUp.length === 1
          ? templates.find(
              (t) =>
                t.office_id === c.office_id &&
                (t.label || '').trim().slice(0, 1).toUpperCase() === codeUp,
            )
          : undefined);
      if (tpl) m.set(c.id, tpl.id);
    }
    return m;
  }, [courses, templates]);

  // ─── Wave 37 Phase 3-C / W37 hotfix M-3: course_id → course.code (A/B/C..) マップ ──
  // 同 group 内 visit を course.code 文字順で sort して slot 0/1 を決定論的に割当てる
  // (id 文字列順だと UUID 辞書順となりユーザーの「コース 1=A, 2=B」選択順と無関係に
  // ①/② が入れ替わるため). visit_group_id を持たない visit や course_id=null の
  // 場合はキーが取れず後段でフォールバック.
  const courseCodeByCourseId = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of courses) {
      m.set(c.id, String(c.code ?? ''));
    }
    return m;
  }, [courses]);

  // ─── Wave 37 Phase 3-C: visit_group_id → 同 group 内 visit[] のマップ ──
  // 同じ visit_group_id を持つ 2 visit が BE Phase 2-A で作成される (slot 0/1)。
  // W37 hotfix M-3: 各 group 内は course.code (A/B/C..) 順で sort.
  // course.code 同値 / 取得不能なら visit.id 昇順でフォールバック (決定論を維持).
  const visitsByGroupId = useMemo(() => {
    const m = new Map<string, typeof weekVisits>();
    for (const v of weekVisits) {
      const gid = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      if (!gid) continue;
      const arr = m.get(gid) ?? [];
      arr.push(v);
      m.set(gid, arr);
    }
    const codeOf = (v: (typeof weekVisits)[number]): string => {
      const cid = v.course_id ?? null;
      return cid ? (courseCodeByCourseId.get(cid) ?? '') : '';
    };
    for (const [k, arr] of m.entries()) {
      m.set(
        k,
        [...arr].sort((a, b) => {
          const ca = codeOf(a);
          const cb = codeOf(b);
          if (ca !== cb) return ca.localeCompare(cb);
          return a.id.localeCompare(b.id);
        }),
      );
    }
    return m;
  }, [weekVisits, courseCodeByCourseId]);

  // ─── Wave 38: 「相方の現在地」マップ ─────────────────────────────────
  //
  // 目的:
  //   - スケジュール側 visit セルに「相方: 本店-B 10:00」を併記する.
  //   - プール側残カードに「① 配置済み: 本店-A 15:00」を併記する.
  //
  // 構築ロジック:
  //   1) visit_group_id 持ち visit (= ペア両方が配置済み) について、
  //      「自身 → 相方の cellLabel + time」の対応を作る.
  //      → partnerLocationByVisit: Map<visit_id, PartnerLocation>
  //      → 相方が visit_group_id 経由で確実に取れるので kind:'cell' のみ.
  //
  //   2) patient.requires_multiple_staff=true で片方のみ配置済みの場合、
  //      pool 残側スロットから見て「相方 = 配置済み slot の cellLabel + time」
  //      を引けるようにする.
  //      → partnerLocationByPatientSlot: Map<`${patientId}:${slotIndex}`, label>
  //      → key の slotIndex は **配置済み側** (= プール側残カードから見ると
  //         partnerSlot, PoolPanel 側で `1 - 残カードslot` で引く).
  //
  // 注意:
  //   - 通常患者 (requires_multiple_staff=false) はこのマップに入れない.
  //   - course/template/office が解決できない (course_id=null 等) はスキップ.
  const courseById = useMemo(() => {
    const m = new Map<string, (typeof courses)[number]>();
    for (const c of courses) m.set(c.id, c);
    return m;
  }, [courses]);

  const officesById = useMemo(() => {
    const m = new Map<string, (typeof offices)[number]>();
    for (const o of offices) m.set(o.id, o);
    return m;
  }, [offices]);

  const templateById = useMemo(() => {
    const m = new Map<string, CourseTemplateRead>();
    for (const t of templates) m.set(t.id, t);
    return m;
  }, [templates]);

  /**
   * 1 visit から「セル位置」(cellLabel + time) を導出する Wave 38 ヘルパー.
   * 例: → `{cellLabel: '本店-A', time: '15:00'}` / 解決不能なら null.
   */
  const resolveCellLocationForVisit = (
    v: (typeof weekVisits)[number],
  ): { cellLabel: string; time: string } | null => {
    const cid = v.course_id ?? null;
    if (!cid) return null;
    const c = courseById.get(cid);
    if (!c) return null;
    const tplId = courseTemplateByCourseId.get(cid);
    const tpl = tplId ? templateById.get(tplId) : null;
    if (!tpl) return null;
    const officeName = officesById.get(tpl.office_id)?.name ?? '';
    const cellLabel = officeName ? `${officeName}-${tpl.label}` : (tpl.label ?? '');
    const startSlot = floorToCourseSlot(v.start_time ?? '');
    if (!startSlot) return null;
    return { cellLabel, time: startSlot };
  };

  /** visit_id → PartnerLocation (= 相方が別セルに配置済み). */
  const partnerLocationByVisit = useMemo(() => {
    const m = new Map<string, PartnerLocation>();
    for (const v of weekVisits) {
      const gid = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      if (!gid) continue;
      const groupVisits = visitsByGroupId.get(gid) ?? [];
      if (groupVisits.length !== 2) continue;
      const partner = groupVisits.find((gv) => gv.id !== v.id);
      if (!partner) continue;
      const loc = resolveCellLocationForVisit(partner);
      if (!loc) continue;
      m.set(v.id, { kind: 'cell', cellLabel: loc.cellLabel, time: loc.time });
    }
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    weekVisits,
    visitsByGroupId,
    courseById,
    templateById,
    officesById,
    courseTemplateByCourseId,
  ]);

  /**
   * `${patientId}:${slotIndex}` → cellLabel+time 文字列マップ.
   * - key の slotIndex は配置済み側 (= プール側残カードから見ると相方).
   * - 用途: PoolGroupedByWeekday に渡し、partnerAssigned=true の残カードに併記する.
   */
  const partnerLocationByPatientSlot = useMemo(() => {
    const m = new Map<string, string>();
    // multi-staff patient で「配置済み visit が 1 件のみ + visit_group_id なし」を抽出.
    // → その visit の cellLabel + time を `${patientId}:${assignedSlot}` で登録.
    // assignedSlotsByPatient の構築ロジック上、visit_group_id なしの単独 visit は
    // 必ず slot 0 を埋める (assignedSlotsByPatient 構築 line ~480 参照).
    const multiStaffPatientIds = new Set(
      allPatients
        .filter((p) => (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff)
        .map((p) => p.id),
    );
    for (const v of weekVisits) {
      if (!multiStaffPatientIds.has(v.patient_id)) continue;
      const gid = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      if (gid) continue; // group 持ちは partnerLocationByVisit 側で処理 (= 両方配置済み)
      if (pairSecondaryOf(v)) continue; // 2 名で 1 行・2 人目あり = 両方配置済み
      // 単独 visit = 片側のみ配置. assignedSlotsByPatient と同様に slot 0 とみなす.
      const loc = resolveCellLocationForVisit(v);
      if (!loc) continue;
      m.set(`${v.patient_id}:0`, `${loc.cellLabel} ${loc.time}`);
    }
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [weekVisits, allPatients, courseById, templateById, officesById, courseTemplateByCourseId]);

  // Phase G-6: patient_id → 同住所バケット key (lat/lng を 0.001 桁で round).
  // 曜日別テーブル (CourseDayTable) で同住所×同時刻ペア囲み (紫枠) に使う.
  // tolerance 0.001 ≒ 100m. lat/lng なし患者は null.
  const sameAddressKeyByPatientId = useMemo(() => {
    const m = new Map<string, string | null>();
    for (const p of allPatients) {
      const lat = (p as { lat?: number | null }).lat ?? null;
      const lng = (p as { lng?: number | null }).lng ?? null;
      m.set(p.id, buildSameAddressKey(lat, lng));
    }
    return m;
  }, [allPatients]);

  /**
   * 訪問 1 件の患者ステータス (表示の保険・design 2026-09-09 §3-4)。
   * BE が訪問 DTO に載せた値を優先し、旧応答では患者マスタから補う
   * (どちらも無ければ null = 「分からない」→ 従来表示)。
   */
  const patientStatusOfVisit = useCallback(
    (v: { patient_id: string; patient_status?: string | null }): string | null =>
      v.patient_status ?? (patientById.get(v.patient_id)?.status as string | null) ?? null,
    [patientById],
  );

  /**
   * ステータスが今の値になった日 (JST `YYYY-MM-DD`)。BE が訪問 DTO に載せた
   * `patient_status_since` を優先し、旧応答では患者マスタの `status_changed_at`
   * (timestamp) から JST 日付を作る。どちらも無ければ null (= 今日を起点)。
   */
  const patientStatusSinceOfVisit = useCallback(
    (v: { patient_id: string; patient_status_since?: string | null }): string | null =>
      v.patient_status_since ??
      jstDateOf(patientById.get(v.patient_id)?.status_changed_at as string | null | undefined) ??
      null,
    [patientById],
  );

  /** 盤面に載せる前の表示区分 (hidden = 描かない)。 */
  const visitDisplayOf = useCallback(
    (v: {
      patient_id: string;
      patient_status?: string | null;
      patient_status_since?: string | null;
      visit_date?: string | null;
      source?: string | null;
      status?: string | null;
    }) =>
      classifyVisitDisplay(
        {
          source: v.source,
          status: v.status,
          patient_status: patientStatusOfVisit(v),
          // 「入院中」バッジはステータスを変えた日以降の予定にだけ (2026-09-10)。
          visit_date: v.visit_date ?? null,
          patient_status_since: patientStatusSinceOfVisit(v),
        },
        { showInactive },
      ),
    [patientStatusOfVisit, patientStatusSinceOfVisit, showInactive],
  );

  // ─── Wave 32: staffId → StaffRead マップ (CourseWeekOverview 担当名表示用) ──
  const staffMap = useMemo(() => {
    const m = new Map<string, (typeof allStaff)[number]>();
    for (const s of allStaff) m.set(s.id, s);
    return m;
  }, [allStaff]);

  // ─── 2 名で訪問の 1 行 → 2 人目のコース (backend の load_pair_partner_courses と同じ) ──
  // 訪問は 1 人目のコースの 1 行。2 人目のコースの列にも薄い写しを出し、件数と空き時間に数える。
  const pairPartnerCourseByVisitId = useMemo(() => {
    const m = new Map<string, CourseV2Read>();
    const pfvsByPatient = new Map<string, PatientFixedVisitV2Read[]>();
    pfvPatientIds.forEach((pid, i) => pfvsByPatient.set(pid, pfvQueries[i]?.data ?? []));
    for (const v of weekVisits) {
      if (!pairSecondaryOf(v)) continue;
      const patient = patientById.get(v.patient_id) as
        | { special_week_active?: Array<{ iso_year: number; iso_week: number }> | null }
        | undefined;
      const specialWeek = (patient?.special_week_active ?? []).some(
        (r) => r.iso_year === isoYear && r.iso_week === isoWeek,
      );
      const c = resolvePairPartnerCourse({
        visit: v,
        pfvs: pfvsByPatient.get(v.patient_id) ?? [],
        specialWeek,
        templates,
        courses,
      });
      if (c) m.set(v.id, c);
    }
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    weekVisits,
    patientById,
    templates,
    courses,
    isoYear,
    isoWeek,
    pfvPatientIds,
    pfvQueriesDepKey,
  ]);

  /** 職員の名前 (「〇〇さん」の〇〇)。分からなければ null。 */
  const staffNameOf = useCallback(
    (id: string | null | undefined) => (id ? (staffMap.get(id)?.name ?? null) : null),
    [staffMap],
  );

  // ─── visits を (course_id, slot) → CourseGridVisit[] にバケット化 ──
  // course_id 経由で template に逆引きする (BE Layer 1 が visits.course_id を埋める前提)。
  const visitsByCourse = useMemo(() => {
    const m = new Map<string, CourseGridVisit[]>();
    for (const v of weekVisits) {
      // 患者ステータス連動の取消 (source='status_cancel') は盤面から消す
      // (design 2026-09-09 §7-4)。日ビュー (表 / タイムライン / リスト) はすべて
      // このバケットが入口。「今週だけ取消」= manual_cancel は打ち消し線で残す。
      // トグル「非稼働を表示」が ON のときだけ残骸点検用に通す (Phase 3 §3-4)。
      if (visitDisplayOf(v) === 'hidden') continue;
      const cid = v.course_id ?? null;
      if (!cid) continue;
      const slot = floorToCourseSlot(v.start_time ?? '');
      if (!slot) continue;
      const patient = patientById.get(v.patient_id);
      // Wave 18 Phase B-1: 患者マスタ由来の `requires_multiple_staff` を読む。
      // BE Phase 0+A 完成前は欠落可。安全に false にフォールバック。
      const requiresMulti =
        (patient as { requires_multiple_staff?: boolean | null } | undefined)
          ?.requires_multiple_staff === true;
      // Wave 18 Phase B-2: 「条件」表示の sex_restriction ラベル。
      const sexRestrict = normalizePatientSexRestriction(
        patient?.sex_restriction as string | null | undefined,
      );
      const sexLabel = sexRestrict ? SEX_RESTRICTION_LABEL[sexRestrict] : null;

      // Wave 37 Phase 3-C: visit_group_id 経由で slot 番号 (1/2) と partner ラベルを解決
      const groupId = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      let groupSlotLabel: 1 | 2 | undefined = undefined;
      let partnerLabel: string | null = null;
      let partnerMissing = false;
      if (groupId) {
        const groupVisits = visitsByGroupId.get(groupId) ?? [];
        if (groupVisits.length === 2) {
          const idx = groupVisits.findIndex((gv) => gv.id === v.id);
          groupSlotLabel = (idx === 0 ? 1 : 2) as 1 | 2;
          const partner = groupVisits[idx === 0 ? 1 : 0];
          if (partner) {
            const partnerPatient = patientById.get(partner.patient_id);
            const pname = partnerPatient?.name ?? partner.patient_name ?? partner.patient_id;
            const partnerCid = partner.course_id ?? null;
            const partnerTplId = partnerCid
              ? (courseTemplateByCourseId.get(partnerCid) ?? null)
              : null;
            const partnerTpl = partnerTplId ? templates.find((t) => t.id === partnerTplId) : null;
            const partnerOffice = partnerTpl
              ? (offices.find((o) => o.id === partnerTpl.office_id)?.name ?? '')
              : '';
            const partnerCourseLabel = partnerTpl
              ? `${partnerOffice ? partnerOffice + '-' : ''}${partnerTpl.label} コース`
              : '';
            const partnerSlotMark = idx === 0 ? '②' : '①';
            partnerLabel = partnerCourseLabel
              ? `${pname} ${partnerSlotMark} (${partnerCourseLabel})`
              : `${pname} ${partnerSlotMark}`;
          }
        } else if (groupVisits.length === 1) {
          // group 内に 1 件しかない異常系 (BE で 2 件作成される前提が崩れた場合)
          groupSlotLabel = 1;
          partnerMissing = requiresMulti;
        }
      } else if (requiresMulti) {
        // 2 名体制患者で visit_group_id が無い: 2 名で 1 行 (本番の形・2 人目は
        // secondary_staff_id) なら 2 人目がいれば足りている。いなければ 2 人目が未配置。
        partnerMissing = !pairSecondaryOf(v);
      }

      // Wave 38: 相方の現在地を導出.
      //  - visit_group_id 持ち → partnerLocationByVisit から cell 情報を引く.
      //  - requires_multiple_staff=true で group なし (orphan = partner pool) → kind:'pool'.
      //  - 通常患者 / multi だが既に上記両方のケースに該当しない → null.
      let partnerLocation: PartnerLocation | null = null;
      if (groupId) {
        partnerLocation = partnerLocationByVisit.get(v.id) ?? null;
      } else if (requiresMulti && !pairSecondaryOf(v)) {
        partnerLocation = { kind: 'pool' };
      }

      // Phase E-1: 「条件」列に出す time_type / preferred_start / preferred_end
      // (患者リスト / 患者詳細ページと同じ language を曜日別テーブルにも出す).
      const wp = patient?.weekly_pattern as
        | {
            time_type?: string | null;
            preferred_start?: string | null;
            preferred_end?: string | null;
          }
        | null
        | undefined;

      // ─── Phase G-21 T4 reviewer C2: visit → PFV 逆引き ──────────────
      // BE は visit に fixed_visit_id を持たない. 同 (patient_id, weekday, HH:MM)
      // で PFV を探し、 slot は visit_group_id 内 index に合わせる (group なしは 0).
      const visitDate = v.visit_date ? new Date(`${v.visit_date}T00:00:00`) : null;
      // visit_date.getDay(): 0=Sun..6=Sat → PFV.weekday は 0=Mon..6=Sun
      // 変換: (jsDay + 6) % 7 = 0(Mon)..6(Sun)
      const pfvWeekday =
        visitDate !== null && !Number.isNaN(visitDate.getTime())
          ? (visitDate.getDay() + 6) % 7
          : null;
      const visitHHMM = (v.start_time ?? '').slice(0, 5);
      // PFV slot は visit_group 内 index (assignedSlotsByPatient と同じ規則).
      let pfvSlot: 0 | 1 = 0;
      if (groupId) {
        const groupVisits = visitsByGroupId.get(groupId) ?? [];
        const idx = groupVisits.findIndex((gv) => gv.id === v.id);
        pfvSlot = idx === 1 ? 1 : 0;
      }
      let fixedVisitId: string | null = null;
      // 完全固定 (赤) の表示根拠 = movability==='locked' の 1 本だけ.
      let movability: Movability | null = null;
      // 2026-08-08 (PO 要望): 型とズレている場合の「型の開始時刻」.
      let masterStartTime: string | null = null;
      if (pfvWeekday !== null && visitHHMM) {
        const pfv = pfvByVisitKey.get(`${v.patient_id}:${pfvWeekday}:${visitHHMM}:${pfvSlot}`);
        if (pfv) {
          fixedVisitId = pfv.id;
          movability = pfv.movability ?? null;
        } else {
          // 完全一致が無い = 「固定枠が無い」か「固定枠はあるが時刻がズレている」。
          // 後者だけを拾って型の時刻を伝える (前者は従来どおり null のまま)。
          const byWd = pfvByPatientWeekdaySlot.get(`${v.patient_id}:${pfvWeekday}:${pfvSlot}`);
          if (byWd) {
            masterStartTime = (byWd.start_time ?? '').slice(0, 5) || null;
            // 完全固定は「その枠の性質」なのでズレていても伝える (盤面の一貫性).
            movability = byWd.movability ?? null;
          }
        }
      }
      // BE が将来 visit response に直接 fixed_visit_id を expose した
      // 場合のフォールバック (= 上書きできない PFV lookup より優先).
      const beFixedVisitId = (v as { fixed_visit_id?: string | null }).fixed_visit_id ?? null;
      if (beFixedVisitId) fixedVisitId = beFixedVisitId;

      // 2 名で 1 行 (本番の形): 1 人目のカードに 2 人目の名前を添える。
      const pairSecondary = pairSecondaryOf(v);
      const pairNote = pairSecondary
        ? `2 名（${staffNameOf(pairSecondary) ?? '2 人目'}さんと）`
        : null;
      const card: CourseGridVisit = {
        id: v.id,
        patient_id: v.patient_id,
        patient_name: patient?.name ?? v.patient_name ?? null,
        patient_address: patient?.address ?? null,
        patient_requires_multiple_staff: requiresMulti,
        patient_sex_restriction_label: sexLabel,
        // 旧フィールド (互換のため保持). 表示判定からは除外.
        required_staff_count: (v.required_staff_count ?? 1) as 1 | 2,
        start_slot: slot,
        visit_group_id: groupId,
        group_slot_label: groupSlotLabel,
        partner_label: partnerLabel,
        partner_missing: partnerMissing,
        partner_location: partnerLocation,
        patient_time_type: wp?.time_type ?? null,
        patient_preferred_start: wp?.preferred_start ?? null,
        patient_preferred_end: wp?.preferred_end ?? null,
        // Phase G-6: 同住所×同時刻ペア囲み用. 同 start_slot 内に同 key が複数あれば
        // CourseDayTable 側で紫枠装飾を付ける.
        same_address_group_id: sameAddressKeyByPatientId.get(v.patient_id) ?? null,
        // PFV lookup 結果 (型とのズレ表示用).
        fixed_visit_id: fixedVisitId,
        // 完全固定 (赤): 'locked' は曜日・時刻を固定。'unknown' は何も出さない。
        movability,
        // 型とのズレ (2026-08-08): ズレている場合のみ型の開始時刻が入る。
        master_start_time: masterStartTime,
        // Wave U-2: 「今週のみ」チップの根拠 (source='manual_week' でチップ表示).
        source: (v as { source?: string | null }).source ?? null,
        // R-2: キャンセル表示 ('cancelled' のとき grey + 打消し線 + バッジ).
        status: (v as { status?: string | null }).status ?? null,
        // 表示の保険 (§3-4): 非稼働患者の残骸バッジ / 連動取消の判定に使う。
        patient_status: patientStatusOfVisit(v),
        // バッジの日付条件 (2026-09-10): 起点日 + 訪問日をカードまで運ぶ。
        patient_status_since: patientStatusSinceOfVisit(v),
        visit_date: v.visit_date ?? null,
        // T-1 縦タイムライン: 実時刻 (時間比例描画) + 患者性別 (カード地色).
        start_time: v.start_time ?? null,
        end_time: v.end_time ?? null,
        patient_sex: (patient?.sex as string | null | undefined) ?? null,
        pair_note: pairNote,
      };
      const arr = m.get(cid) ?? [];
      arr.push(card);
      m.set(cid, arr);
      // 2 人目のコースの列にも薄い写しを出す (2 人目の時間がふさがっている)。
      // 動かす・消す・ピン・今週のみ・同住所の囲みは 1 人目のカードだけ。
      const partnerCourse = pairPartnerCourseByVisitId.get(v.id);
      if (partnerCourse) {
        const linked: CourseGridVisit = {
          ...card,
          pair_linked: true,
          pair_note: `2 名（${staffNameOf(v.primary_staff_id) ?? '1 人目'}さんと）`,
          same_address_group_id: null,
          fixed_visit_id: null,
          movability: null,
          master_start_time: null,
          source: null,
        };
        const parr = m.get(partnerCourse.id) ?? [];
        parr.push(linked);
        m.set(partnerCourse.id, parr);
      }
    }
    return m;
  }, [
    pairPartnerCourseByVisitId,
    staffNameOf,
    weekVisits,
    patientById,
    patientStatusOfVisit,
    patientStatusSinceOfVisit,
    visitDisplayOf,
    visitsByGroupId,
    courseTemplateByCourseId,
    templates,
    offices,
    partnerLocationByVisit,
    sameAddressKeyByPatientId,
    pfvByVisitKey,
    pfvByPatientWeekdaySlot,
  ]);

  // ─── Phase G-55: course_id → 空き時間帯 (≥60分) のマップ ───────────────
  // 親機 (デスクトップ) の日テーブルに「空き時間帯」を出すため、当週 visit の実時刻
  // (start_time/end_time) から営業枠の空きを算出する。mobile FieldBoard と同じ
  // 共有 util (computeFreeGaps) を使い、ロジックを二重化しない。
  // 頭数ゲート (remaining<=0 → 満員) は CourseDayTable 側で capacity を見て行うため、
  // ここでは時間 gap のみを course 単位で持つ。
  const freeGapsByCourse = useMemo(() => {
    const m = new Map<string, FreeGap[]>();
    // course_id → その course の生 visit (start_time/end_time + 同住所キー) を集約。
    // 同住所キーを渡すことで computeFreeGaps が同住所 2 名ペアの 90 分占有を反映する
    // (安永/菅原 16:00 ペア → 空きは 16:35 でなく占有後 17:30 から)。
    const rawByCourse = new Map<
      string,
      Array<{ start_time: string; end_time: string; same_address_key: string | null }>
    >();
    for (const v of weekVisits) {
      const cid = v.course_id ?? null;
      if (!cid) continue;
      // R-2: キャンセル visit は空き計算から除外 (= 空き扱い).
      if ((v as { status?: string | null }).status === 'cancelled') continue;
      const arr = rawByCourse.get(cid) ?? [];
      arr.push({
        start_time: v.start_time ?? '',
        end_time: v.end_time ?? '',
        same_address_key: sameAddressKeyByPatientId.get(v.patient_id) ?? null,
      });
      rawByCourse.set(cid, arr);
      // 2 名で 1 行: 2 人目のコースの時間もふさぐ (同住所の 90 分占有には入れない)。
      const partnerCid = pairPartnerCourseByVisitId.get(v.id)?.id;
      if (partnerCid) {
        const parr = rawByCourse.get(partnerCid) ?? [];
        parr.push({
          start_time: v.start_time ?? '',
          end_time: v.end_time ?? '',
          same_address_key: null,
        });
        rawByCourse.set(partnerCid, parr);
      }
    }
    for (const [cid, raw] of rawByCourse.entries()) {
      m.set(cid, computeFreeGaps(raw, businessBlocks));
    }
    return m;
  }, [weekVisits, businessBlocks, sameAddressKeyByPatientId, pairPartnerCourseByVisitId]);

  // ─── Phase G-55: (template_id, weekday) → 空き時間帯 のマップ (週ビュー用) ──
  // freeGapsByCourse は course_id 単位。週ビュー (CourseWeekOverview) は
  // (template, weekday) セル単位で gap を引くため、course → (template_id, weekday)
  // に解決し直す。key 形式は CourseWeekOverview の cellMap と同じ `${tpl.id}:${wd}`。
  const freeGapsByCell = useMemo(() => {
    const m = new Map<string, FreeGap[]>();
    for (const c of courses) {
      const templateId = courseTemplateByCourseId.get(c.id);
      if (!templateId) continue;
      const wd = c.weekday;
      if (wd == null || wd < 0 || wd > 5) continue;
      const gaps = freeGapsByCourse.get(c.id);
      if (gaps && gaps.length > 0) m.set(`${templateId}:${wd}`, gaps);
    }
    return m;
  }, [courses, courseTemplateByCourseId, freeGapsByCourse]);

  // ─── Wave 37 Phase 3-C: 患者ごとの「配置済み slot」マップ ───────────────
  //   - visit_group_id 持ち visit (= ペア配置済) → slot 0 / slot 1 の両方を埋める
  //   - 単独 visit (visit_group_id=null) → slot 0 のみ埋める
  //   - patient.requires_multiple_staff=true で visit が 1 件だけ + group_id なし
  //     → slot 0 のみ埋まり (slot 1 が未配置 = 「複数 ① のみ」表示の対象)
  // PoolGroupedByWeekday 側 (Phase 3-B) で「①/② どちらが空きか」表示するために使う。
  const assignedSlotsByPatient = useMemo(() => {
    const m = new Map<string, Set<SlotIndex>>();
    for (const v of weekVisits) {
      const gid = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      const set = m.get(v.patient_id) ?? new Set<SlotIndex>();
      if (gid) {
        // visit_group_id 持ち → group 内の 2 visit でそれぞれ slot 0/1 を埋める。
        // FE では visitsByGroupId 内の sort 順 (id 昇順) で 0/1 を割当て。
        const groupVisits = visitsByGroupId.get(gid) ?? [];
        const idx = groupVisits.findIndex((gv) => gv.id === v.id);
        set.add(idx === 1 ? 1 : 0);
      } else {
        // 単独 visit は slot 0 を埋める (2 名体制の片割れ初期配置)。
        set.add(0);
        // 2 名で 1 行 (本番の形): 2 人目 (secondary_staff_id) がいれば slot 1 も埋まっている。
        if (pairSecondaryOf(v)) set.add(1);
      }
      m.set(v.patient_id, set);
    }
    return m;
  }, [weekVisits, visitsByGroupId]);

  // ─── 新人同行の充足判定用: 患者ごとの「配置済み訪問」 ─────────────────
  //   複数名対応患者の 2 人目 (slot1) を新人同行で賄えているかを判定するため、
  //   assignedSlotsByPatient と同じ raw weekVisits を材料に、各訪問の
  //   id / course_id / course_template_id / weekday を解決したものを患者単位で集める。
  //   (course_id → template は courseTemplateByCourseId、weekday は visit_date から。)
  const placedVisitsByPatient = useMemo(() => {
    const m = new Map<string, FulfillmentVisit[]>();
    for (const v of weekVisits) {
      const courseId = v.course_id ?? null;
      const courseTemplateId = courseId ? (courseTemplateByCourseId.get(courseId) ?? null) : null;
      let weekday: number | null = null;
      if (v.visit_date) {
        const d = new Date(v.visit_date + 'T00:00:00');
        weekday = (d.getDay() + 6) % 7;
      } else if (courseId) {
        weekday = courses.find((c) => c.id === courseId)?.weekday ?? null;
      }
      const arr = m.get(v.patient_id) ?? [];
      arr.push({ id: v.id, courseId, courseTemplateId, weekday });
      m.set(v.patient_id, arr);
    }
    return m;
  }, [weekVisits, courseTemplateByCourseId, courses]);

  // ─── Pool patients ────────────────────────────────────────────────
  // Phase G-44: 「希望訪問パターン (= weekly_pattern.frequency_per_week) を
  // Source of Truth」に変更. 二値判定 (= 1 件でも visit があれば除外) ではなく
  // 「希望 N 件 vs 実 X 件」 の数値ベース判定にする.
  //
  //   - 希望未設定 (frequency_per_week=0 / null) → 既存挙動と同じく pool 対象外.
  //   - 不足あり (desired > actual) → pool に残す.
  //   - 過不足なし (actual >= desired) → pool から除外.
  //
  // W37 Phase 3-B/3-C 補完:
  //   - requires_multiple_staff=true 患者は slot 単位で配置判定するため、
  //     ここでは「frequency_per_week 判定」を回避し、PoolGroupedByWeekday 側に
  //     assignedSlotsByPatient (slot 0/1) で両方埋まっていれば 0 枚に丸める判定を
  //     委譲する (= 従来挙動の維持).
  //
  // patientShortageById: 各 patient の不足数 (= 希望 - 配置済) のマップ.
  // PatientCard の不足バッジ表示に直接渡す.
  // 訪問頻度 (biweekly-monthly-design-2026-10-30.md §3-3 / §4): 週ごとの判定を
  // 最初の表示から取る (GET visit-frequency-week)。お休みの週の方は希望 0 として
  // 「足りない」から外し、プールの上に「お休みの週 N名」と薄く出す (消えたように見せない)。
  // 訪問する週の希望回数は、その週に当たる枠の曜日数を上限にする
  // (例: 隔週・火=A・金=B・週 2 回 → どの週も希望 1)。毎週の方は返らない (今までどおり)。
  const frequencyWeekQuery = useVisitFrequencyWeek(weekStartStr, { enabled: viewAll });
  const frequencyWeekById = useMemo(() => {
    const m = new Map<string, VisitFrequencyWeekItem>();
    // 週を切り替えた直後の前の週の結果は使わない。
    if (frequencyWeekQuery.data?.week_start !== weekStartStr) return m;
    for (const it of frequencyWeekQuery.data.items) m.set(it.patient_id, it);
    return m;
  }, [frequencyWeekQuery.data, weekStartStr]);
  // 2 つ目の手がかり: 効果を計算した結果 (pool-overview の off_week)。
  // 週が変わったら消す。計算し直しで結果に出なかった方 (プールから外れた方) は保つ。
  const [overviewOffWeekIds, setOverviewOffWeekIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  useEffect(() => {
    setOverviewOffWeekIds(new Set());
  }, [isoYear, isoWeek]);
  const handlePoolOverviewItems = useCallback((items: PoolOverviewItem[]) => {
    setOverviewOffWeekIds((prev) => {
      const next = new Set(prev);
      for (const it of items) {
        if (it.off_week) next.add(it.patient_id);
        else next.delete(it.patient_id);
      }
      return next;
    });
  }, []);
  const offWeekPatientIds = useMemo<ReadonlySet<string>>(() => {
    const ids = new Set(overviewOffWeekIds);
    for (const it of frequencyWeekById.values()) {
      if (it.off_week) ids.add(it.patient_id);
    }
    return ids;
  }, [overviewOffWeekIds, frequencyWeekById]);
  // 保留プールの候補と同じく稼働中の方だけを「お休みの週」に出す。
  const offWeekPatients = useMemo(
    () => allPatients.filter((p) => p.status === 'active' && offWeekPatientIds.has(p.id)),
    [allPatients, offWeekPatientIds],
  );
  // 週のタブの「この週はお休み」は拠点の絞り込みに合わせる (主担当拠点で見る。
  // 主担当拠点の分からない方は外さない)。
  const weekOffWeekPatients = useMemo(
    () =>
      officeId
        ? offWeekPatients.filter((p) => !p.primary_office_id || p.primary_office_id === officeId)
        : offWeekPatients,
    [offWeekPatients, officeId],
  );

  const patientShortageById = useMemo(() => {
    const m = new Map<string, { desired: number; actual: number; shortage: number }>();
    for (const p of allPatients) {
      const desired = getDesiredWeeklyVisitCount(p, {
        offWeek: offWeekPatientIds.has(p.id),
        frequencyWeek: frequencyWeekById.get(p.id) ?? null,
      });
      if (desired === 0) continue;
      const actual = countWeekVisits(weekVisits, p.id);
      const shortage = Math.max(0, desired - actual);
      m.set(p.id, { desired, actual, shortage });
    }
    return m;
  }, [allPatients, weekVisits, offWeekPatientIds, frequencyWeekById]);

  const poolPatients = useMemo(() => {
    return allPatients
      .filter((p) => {
        if (p.status !== 'active') return false;
        // 訪問頻度: この週がお休みの週の方は候補にしない (「お休みの週 N名」に出す).
        if (offWeekPatientIds.has(p.id)) return false;
        const isMultiStaff =
          (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff === true;
        // 複数体制患者は slot 単位判定 (PoolGroupedByWeekday に委譲). 常に候補.
        if (isMultiStaff) return true;
        const info = patientShortageById.get(p.id);
        // 希望未設定 (frequency_per_week=0) → pool 対象外.
        if (!info) return false;
        // 不足あり (= 希望 > 実) → pool に残す.
        return info.shortage > 0;
      })
      .slice(0, 200);
  }, [allPatients, patientShortageById, offWeekPatientIds]);

  // W-3: 希望未登録 active 患者 (weekly_pattern 未設定 / frequency_per_week<=0)。
  // プールには載らないが存在する患者を可視化するための安全網。
  const unregisteredActivePatients = useMemo(() => {
    return allPatients.filter(
      (p) => isSchedulableStatus(p.status) && getDesiredWeeklyVisitCount(p) === 0,
    );
  }, [allPatients]);

  // ─── visit lookup (Wave 18 Phase B-5: 配置済みドラッグ用) ──────────
  const visitById = useMemo(() => {
    const m = new Map<string, (typeof weekVisits)[number]>();
    for (const v of weekVisits) m.set(v.id, v);
    return m;
  }, [weekVisits]);

  // ─── Wave 18 Phase B-6: 週間ビュー用 visits (template × weekday に解決) ──
  // courseTemplateByCourseId は上 (visitsByCourse 直前) に移設済み.
  const overviewVisits = useMemo<WeekOverviewVisit[]>(() => {
    const out: WeekOverviewVisit[] = [];
    for (const v of weekVisits) {
      // 日ビューと同じく、患者ステータス連動の取消は週ビュー系にも出さない
      // (design 2026-09-09 §7-4)。受け手 (CourseWeekOverview / WeekTimelineBoard /
      // StaffWeekBoard / StaffTimelineView) 側にも同じ門があるが、入口で落とす。
      // トグル「非稼働を表示」が ON のときだけ残骸点検用に通す (Phase 3 §3-4)。
      if (visitDisplayOf(v) === 'hidden') continue;
      const cid = v.course_id ?? null;
      if (!cid) continue;
      const templateId = courseTemplateByCourseId.get(cid);
      if (!templateId) continue;
      // visit_date → weekday (Mon=0..)
      let wd: number | null = null;
      if (v.visit_date) {
        // visit_date は 'YYYY-MM-DD' 文字列。ローカル時刻として解釈するため明示。
        const d = new Date(v.visit_date + 'T00:00:00');
        wd = (d.getDay() + 6) % 7;
      } else {
        // course_id 経由で逆引き
        const c = courses.find((cc) => cc.id === cid);
        wd = c?.weekday ?? null;
      }
      if (wd == null || wd < 0 || wd > 5) continue;
      const patient = patientById.get(v.patient_id);
      // Phase G-23 fix: 🔒 toggle 用 PFV id 逆引き
      // visitsByCourse builder と完全同じ key 形式 ({patient_id}:{weekday}:{HH:MM}:{slot})
      // を使う. visitHHMM = start_time の先頭 5 文字, slot は visit_group_id 内 index.
      const visitHHMM = (v.start_time ?? '').slice(0, 5);
      const groupId = (v as { visit_group_id?: string | null }).visit_group_id ?? null;
      let pfvSlot: 0 | 1 = 0;
      if (groupId) {
        const groupVisits = visitsByGroupId.get(groupId) ?? [];
        const idx = groupVisits.findIndex((gv) => gv.id === v.id);
        pfvSlot = idx === 1 ? 1 : 0;
      }
      const pfvHit = visitHHMM
        ? pfvByVisitKey.get(`${v.patient_id}:${wd}:${visitHHMM}:${pfvSlot}`)
        : undefined;
      // 2026-08-08: 完全一致が無いときだけ、時刻抜きで固定枠を引いてズレを判定する。
      const pfvByWd = pfvHit
        ? undefined
        : pfvByPatientWeekdaySlot.get(`${v.patient_id}:${wd}:${pfvSlot}`);
      const masterStartTime = pfvByWd ? (pfvByWd.start_time ?? '').slice(0, 5) || null : null;
      // BE が将来 fixed_visit_id を直接返した場合のフォールバック
      const beFixedVisitId = (v as { fixed_visit_id?: string | null }).fixed_visit_id ?? null;
      out.push({
        id: v.id,
        patient_id: v.patient_id,
        patient_name: patient?.name ?? v.patient_name ?? null,
        weekday: wd,
        course_template_id: templateId,
        start_time: v.start_time ?? null,
        // Phase G-15: 性別制限を週ビューに渡して赤/青色付け
        patient_sex_restriction:
          normalizePatientSexRestriction(patient?.sex_restriction as string | null | undefined) ??
          null,
        fixed_visit_id: beFixedVisitId ?? pfvHit?.id ?? null,
        // 完全固定 (赤): 週タイムラインでも movability==='locked' で出す。
        movability: pfvHit?.movability ?? pfvByWd?.movability ?? null,
        // 型とのズレ (2026-08-08): ズレている場合のみ型の開始時刻が入る。
        master_start_time: masterStartTime,
        // 「今週のみ」チップの根拠 (source)。
        source: (v as { source?: string | null }).source ?? null,
        // 取消の判定に source と status の両方が要る (2026-09-09)。status を落とすと
        // 受け手 (WeekTimelineBoard) の classifyVisitDisplay が永久に 'normal' になる。
        status: (v as { status?: string | null }).status ?? null,
        // 表示の保険 (§3-4): 非稼働患者の残骸バッジ / 連動取消の判定に使う。
        patient_status: patientStatusOfVisit(v),
        // バッジの日付条件 (2026-09-10): 起点日 + 訪問日を週ビューまで運ぶ。
        patient_status_since: patientStatusSinceOfVisit(v),
        visit_date: v.visit_date ?? null,
        // 週ビューの距離算出用 (コース合計 + 次までの距離).
        lat: (patient as { lat?: number | null } | undefined)?.lat ?? null,
        lng: (patient as { lng?: number | null } | undefined)?.lng ?? null,
        // T-3 週タイムライン: 実時刻 (時間比例) + 患者性別 (カード地色) + 2名判定.
        end_time: v.end_time ?? null,
        patient_sex: (patient?.sex as string | null | undefined) ?? null,
        patient_requires_multiple_staff:
          (patient as { requires_multiple_staff?: boolean | null } | undefined)
            ?.requires_multiple_staff === true,
        // 週タイムラインの同住所・同時刻ペア (90分占有ボックス) 判定用。
        same_address_key: sameAddressKeyByPatientId.get(v.patient_id) ?? null,
        // 週カードの📍住所行 (日ビューと情報統一・PO要望)。
        patient_address: patient?.address ?? null,
        // スタッフ別ビューの帰属用 (2026-07-26: 臨時テンプレ合算の誤帰属を防ぐため
        // コース担当ではなく訪問の primary で行を決める)。
        primary_staff_id: (v as { primary_staff_id?: string | null }).primary_staff_id ?? null,
        // 明示の担当なし (primary 空＋manual 真) を盤面で「（担当なし）」にする (休み設計 §3-2)。
        manual_staff_override:
          (v as { manual_staff_override?: boolean | null }).manual_staff_override === true,
      });
    }
    return out;
  }, [
    weekVisits,
    courseTemplateByCourseId,
    courses,
    patientById,
    pfvByVisitKey,
    pfvByPatientWeekdaySlot,
    visitsByGroupId,
    sameAddressKeyByPatientId,
    patientStatusOfVisit,
    patientStatusSinceOfVisit,
    visitDisplayOf,
  ]);

  // 2 名で訪問の 1 行: 2 人目のコースのセル (template×曜日) の件数 (週リストの「n 名 / 上限」)。
  // 日の盤面の薄い写しと同じく、2 人目のコースの埋まり具合にも数える。
  const pairLinkedCountByCell = useMemo(() => {
    const m = new Map<string, number>();
    for (const v of overviewVisits) {
      if (classifyVisitDisplay(v, { showInactive: false }) === 'hidden') continue;
      const partner = pairPartnerCourseByVisitId.get(v.id);
      if (!partner) continue;
      const tplId = courseTemplateByCourseId.get(partner.id);
      if (!tplId) continue;
      const key = `${tplId}:${v.weekday}`;
      m.set(key, (m.get(key) ?? 0) + 1);
    }
    // 1 人目のコースが無い (担当なしの行の) 2 名で訪問も、2 人目のコースが引ければ数える
    // (overviewVisits はコースの無い訪問を持たないので、週の予定から直接見る)。
    for (const v of weekVisits) {
      if (v.course_id || !v.visit_date || !pairSecondaryOf(v)) continue;
      const display = classifyVisitDisplay(
        {
          source: v.source,
          status: v.status,
          patient_status: patientStatusOfVisit(v),
          visit_date: v.visit_date,
          patient_status_since: patientStatusSinceOfVisit(v),
        },
        { showInactive: false },
      );
      if (display === 'hidden') continue;
      const d = new Date(v.visit_date + 'T00:00:00');
      const weekday = (d.getDay() + 6) % 7;
      if (weekday > 5) continue;
      const patient = patientById.get(v.patient_id) as
        | { special_week_active?: Array<{ iso_year: number; iso_week: number }> | null }
        | undefined;
      const specialWeek = (patient?.special_week_active ?? []).some(
        (r) => r.iso_year === isoYear && r.iso_week === isoWeek,
      );
      const pfvIdx = pfvPatientIds.indexOf(v.patient_id);
      const partner = resolvePairPartnerCourse({
        visit: v,
        pfvs: pfvIdx >= 0 ? (pfvQueries[pfvIdx]?.data ?? []) : [],
        specialWeek,
        templates,
        courses,
        day: { weekday, isoYear, isoWeek },
      });
      if (!partner) continue;
      const tplId = courseTemplateByCourseId.get(partner.id);
      if (!tplId) continue;
      const key = `${tplId}:${weekday}`;
      m.set(key, (m.get(key) ?? 0) + 1);
    }
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    overviewVisits,
    pairPartnerCourseByVisitId,
    courseTemplateByCourseId,
    weekVisits,
    patientById,
    patientStatusOfVisit,
    patientStatusSinceOfVisit,
    templates,
    courses,
    isoYear,
    isoWeek,
    pfvPatientIds,
    pfvQueriesDepKey,
  ]);

  const officeNameById = useMemo(() => {
    const m = new Map<string, string>();
    for (const o of offices) m.set(o.id, o.name);
    return m;
  }, [offices]);

  // 距離算出 (1 人目=拠点からの距離) 用の拠点座標 lookup.
  const officeLatLngById = useMemo(() => {
    const m = new Map<string, { lat: number | null; lng: number | null }>();
    for (const o of offices) {
      const lat = (o as { lat?: number | null }).lat ?? null;
      const lng = (o as { lng?: number | null }).lng ?? null;
      m.set(o.id, { lat, lng });
    }
    return m;
  }, [offices]);

  // Phase G-53: 週ビュー曜日ヘッダーの「拠点別 S/M」表示用. 略称は拠点マスタの
  // short_label (未設定なら name 先頭 1 文字 = BE office_labels.office_short と同じ規則).
  // 表示順は offices の並び (= 拠点マスタ順) をそのまま使う.
  const staffSummaryOffices = useMemo(() => {
    const shortLabel = (o: (typeof offices)[number]): string =>
      (o.short_label ?? '').trim() ||
      (o.name ?? '').slice(0, 1) ||
      (o.code ?? '').slice(0, 1) ||
      '?';
    return offices.map((o) => ({ id: o.id, label: shortLabel(o) }));
  }, [offices]);

  // Phase G-6: sameAddressKeyByPatientId は visitsByCourse より前に移動済み.
  // CourseWeekOverview (週ビュー) と CourseDayTable (テーブル表示 同住所×同時刻ペア囲み)
  // の両方で使う.

  // ─── Wave 28 Phase B-3: (template_id, weekday) → assigned_staff_id マップ ──
  // CourseWeekOverview で担当スタッフ別 event を表示するために必要。
  const assignedStaffByTemplateWeekday = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of courses) {
      if (!c.assigned_staff_id) continue;
      const tpl = templates.find(
        (t) =>
          t.office_id === c.office_id &&
          (t.label || '').trim().slice(0, 1).toUpperCase() === String(c.code).toUpperCase(),
      );
      if (tpl) {
        m.set(`${tpl.id}:${c.weekday}`, c.assigned_staff_id);
      }
    }
    return m;
  }, [courses, templates]);

  /**
   * スタッフ枠 (PO確定 2026-07-26): 曜日ごとに「その日コースを持たないが
   * イベントのあるスタッフ」を枠として盤面に編み込むための元データ。
   * 休みの人にもその日のスケジュールがある、をUIで表現する。
   * weekday → frames (スタッフ名順)。
   */
  const staffEventFramesByWeekday = useMemo(() => {
    const assignedByWd = new Map<number, Set<string>>();
    for (const [key, sid] of assignedStaffByTemplateWeekday.entries()) {
      const wd = Number(key.split(':')[1]);
      if (!assignedByWd.has(wd)) assignedByWd.set(wd, new Set());
      assignedByWd.get(wd)!.add(sid);
    }
    const out = new Map<number, StaffEventFrame[]>();
    for (let wd = 0; wd < 6; wd++) {
      const assigned = assignedByWd.get(wd) ?? new Set<string>();
      const frames: StaffEventFrame[] = [];
      for (const staffId of staffEventsByStaff.keys()) {
        if (assigned.has(staffId)) continue; // コースあり → 既存の列/セル内に出る
        const staff = staffMap.get(staffId);
        if (!staff) continue;
        const events = getStaffEventsForWeekday(staffId, wd, staffEventsByStaff);
        if (events.length > 0) frames.push({ staff, events });
      }
      frames.sort((a, b) => a.staff.name.localeCompare(b.staff.name, 'ja'));
      if (frames.length > 0) out.set(wd, frames);
    }
    return out;
  }, [assignedStaffByTemplateWeekday, staffEventsByStaff, staffMap]);

  // ─── DnD ──────────────────────────────────────────────────────────
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 5 } }),
  );
  const [activePatientId, setActivePatientId] = useState<string | null>(null);
  // タイムラインカードのドラッグ中はカード実寸ゴーストを DragOverlay に出す。
  const [activeTlVisit, setActiveTlVisit] = useState<CourseGridVisit | null>(null);
  // 同住所ペア (2名セット) ドラッグ中のペアボックス実寸ゴースト。
  const [activeTlPairVisits, setActiveTlPairVisits] = useState<CourseGridVisit[] | null>(null);
  // プールカードのゴースト用: renderCard が描画のたびに「draggableId → 表示中の
  // PatientCardData」を記録し、ドラッグ開始時にそのまま流用する (= 掴んだカードと
  // 完全に同じ情報でゴーストを出す。ref への書込は冪等でレンダーに影響しない)。
  const poolCardDataRef = useRef(new Map<string, PatientCardData>());
  const [activePoolCard, setActivePoolCard] = useState<PatientCardData | null>(null);
  // ⭐特別訪問週間チケットの DnD (設計 §2)。プール側セクション (SpecialVisitPoolSection)
  // と同じ引数で呼ぶことで React Query のキャッシュを共有する (追加リクエストにならない)。
  const specialPoolQuery = useSpecialVisitPool(isoYear, isoWeek, officeId);
  const specialTicketByMarkId = useMemo(() => {
    const m = new Map<string, SpecialPoolTicket>();
    for (const t of specialPoolQuery.data ?? []) m.set(t.mark.id, t);
    return m;
  }, [specialPoolQuery.data]);
  /** ドラッグ中の⭐チケット (DragOverlay のゴースト用)。 */
  const [activeSpecialTicket, setActiveSpecialTicket] = useState<SpecialPoolTicket | null>(null);
  // 非稼働患者の入口ガード: 422 patient_not_active を捕まえて「稼働中にして続ける」導線へ。
  const placeSpecialMut = useGuardedMutation(usePlaceSpecialMark());
  const placeAndFixMut = useGuardedMutation(usePlaceAndFix());
  const deleteVisitMut = useDeleteVisit();
  // ─── Wave U-3: 戻る/進む (undo/redo) ────────────────────────────────────
  const opLogStateQuery = useOpLogState(isoYear, isoWeek);
  const opLogState = opLogStateQuery.data;
  const undoMut = useUndoOpLog();
  const redoMut = useRedoOpLog();
  const invalidateOpLog = useInvalidateOpLog();
  // Wave 39: D&D で event を移動 (時刻スライド + 担当者変更) するための mutation.
  const updateEventDragMut = useUpdateEventForDrag();
  // Wave U-2 (D-2 既定B): DnD は「この週だけ」で即時反映し、成功トーストの
  //   「毎週の型にも登録」アクションで昇格させる。昇格は 1 患者の週→型同期。
  //   D&D は動的な患者を対象にするため (hooks 規則上バインド済みの単体版フックは
  //   使えない)、patient_ids 配列を渡せる bulk 版フックを 1 患者で流用する。
  const bulkSyncWeekToFixedMut = useBulkSyncWeekToFixedMutation();
  // 同住所ペアの2名セット移動でも一括昇格できるよう patient_ids 配列を受ける。
  const promoteWeekToFixed = useCallback(
    (patientIds: string[], label: string) => {
      bulkSyncWeekToFixedMut.mutate(
        { patient_ids: patientIds, iso_year: isoYear, iso_week: isoWeek, dry_run: false },
        {
          onSuccess: (res) => {
            if (res.transaction_applied) {
              toast.success(`${label} の今週の配置を固定訪問週間（毎週の型）に登録しました`);
            } else {
              toast.warning(`${label} の固定訪問週間への登録は行われませんでした`);
            }
          },
          onError: () => toast.error(`${label} の固定訪問週間への登録に失敗しました`),
        },
      );
    },
    [bulkSyncWeekToFixedMut, isoYear, isoWeek],
  );
  /** Wave U-2: 「この週だけ」配置の成功トーストに付ける昇格アクション。 */
  const promoteToastAction = useCallback(
    (patientIds: string[], label: string) => ({
      label: '毎週の型にも登録',
      onClick: () => promoteWeekToFixed(patientIds, label),
    }),
    [promoteWeekToFixed],
  );

  // ─── Wave U-3: undo/redo ハンドラ ──────────────────────────────────────
  const handleUndo = useCallback(async () => {
    try {
      await undoMut.mutateAsync({ iso_year: isoYear, iso_week: isoWeek });
    } catch (err) {
      // 409 は useUndoOpLog の onError で toast.warning を表示済みなのでスキップ
      if (err instanceof ApiError && err.status === 409) return;
      // 400 = 戻す操作が無い (スタックの先頭)。失敗ではないので赤くしない。
      if (err instanceof ApiError && err.status === 400) {
        toast.info('これ以上戻せません');
        return;
      }
      toast.error(`操作の取り消しに失敗しました: ${formatErr(err)}`);
    }
  }, [undoMut, isoYear, isoWeek]);

  const handleRedo = useCallback(async () => {
    try {
      await redoMut.mutateAsync({ iso_year: isoYear, iso_week: isoWeek });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) return;
      // 400 = やり直す操作が無い (戻した先が無い)。同じくお知らせ扱い。
      if (err instanceof ApiError && err.status === 400) {
        toast.info('これ以上やり直せません');
        return;
      }
      toast.error(`操作のやり直しに失敗しました: ${formatErr(err)}`);
    }
  }, [redoMut, isoYear, isoWeek]);

  // ─── Wave U-3: キーボードショートカット (Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z) ──
  useEffect(() => {
    if (!canEdit) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      // 入力要素にフォーカスがあるときは発火しない
      const target = e.target as HTMLElement;
      if (
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target.isContentEditable
      ) {
        return;
      }
      const undoRedoPending = undoMut.isPending || redoMut.isPending;
      if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        if (opLogState?.can_undo && !undoRedoPending) {
          void handleUndo();
        }
      } else if (
        (e.ctrlKey && e.key.toLowerCase() === 'y') ||
        (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'z')
      ) {
        e.preventDefault();
        if (opLogState?.can_redo && !undoRedoPending) {
          void handleRedo();
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [canEdit, opLogState, undoMut.isPending, redoMut.isPending, handleUndo, handleRedo]);

  // NG スタッフ / 性別制限 (§7-2) の確認 → acknowledge 再送。移動 / 配置 / 空き枠登録の
  // 3 経路で共用する (同時に 2 つは起きない)。コース担当変更は別 state (constraintConfirm)。
  const placementConstraintConfirm = useConstraintConfirmRetry();
  /** 週切替の後始末で使う安定参照 (useCallback([]) なのでレンダー間で不変)。 */
  const resetConstraintConfirm = placementConstraintConfirm.reset;

  // ─── T-2 ②-a: 空き枠クリック → 登録モーダル ──────────────────────────
  // タイムラインの空き枠クリックで開く。訪問=place-and-fix (fix_pattern=false =
  // この週だけ・プールDnDと同じ契約/トースト昇格)、会議・イベント=TimelineEventAddDialog
  // (D-1: 全スタッフから複数選択・カイポケ反映外) へ切替。canEdit のときだけ配線する。
  const [slotRegState, setSlotRegState] = useState<{
    col: TimelineCourseColumn;
    gap: FreeGap;
  } | null>(null);
  const [slotEventState, setSlotEventState] = useState<{
    /** 起動元の列の担当 (既定選択)。未割当列からは null = 選択なしで開く。 */
    staffId: string | null;
    date: string;
    startHM: string;
    endHM: string;
  } | null>(null);

  const handleFreeSlotClick = useCallback(
    (col: TimelineCourseColumn, gap: FreeGap) => {
      if (!canEdit) return;
      setSlotRegState({ col, gap });
    },
    [canEdit],
  );

  // NG スタッフ (§8-2 逆引き): 枠の担当を NG 指定している患者を 1 クエリで引く。
  // 患者ごとの ng-staff を N 本引くより安く、`ng_staff_count` では「誰を NG か」が
  // 分からない (この枠の担当が NG かは突合が要る) ため逆引きが正解。
  // 未割当コース (staffId=null) では実行されず、⛔ 注記も出ない。
  const slotStaffId = slotRegState?.col.assignedStaff?.id ?? null;
  const slotNgPatientsQuery = useStaffNgPatients(slotStaffId);
  const slotNgPatientIds = useMemo(
    () => new Set((slotNgPatientsQuery.data ?? []).map((r) => r.patient_id)),
    [slotNgPatientsQuery.data],
  );

  // 配置候補 = active 患者全員。**プール (不足あり) を先頭**に並べる
  // (add-visit-anywhere-design.md §1 欠陥 1 / §7 Phase 1「候補を全患者に広げる」)。
  // 2名体制はプールDnD (相方コース選択) に委譲するので従来どおり除外する。
  const slotPatientOptions = useMemo<SlotPatientOption[]>(() => {
    if (!slotRegState) return [];
    const poolIds = new Set(poolPatients.map((p) => p.id));
    return (
      allPatients
        .filter((p) => isSchedulableStatus(p.status))
        .filter(
          (p) =>
            (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff !== true,
        )
        // プール患者を先頭へ (安定ソート = 元の並びを崩さない)。
        .sort((a, b) => Number(poolIds.has(b.id)) - Number(poolIds.has(a.id)))
        .map((p) => {
          const wp = (p.weekly_pattern ?? null) as { service_minutes?: number } | null;
          return {
            id: p.id,
            name: p.name,
            // 基本の訪問時間 35 分にフォールバック (PO 決定 2026-08-09。旧 60 分)。
            defaultDurationMin: Math.max(1, Number(wp?.service_minutes ?? 35)),
            shortage: patientShortageById.get(p.id)?.shortage ?? 0,
            // この枠の担当をこの患者が NG 指定しているか (⛔ 注記 + 警告帯の材料)。
            ngWithSlotStaff: slotNgPatientIds.has(p.id),
          };
        })
    );
  }, [slotRegState, allPatients, poolPatients, patientShortageById, slotNgPatientIds]);

  // acknowledge=true は「NG スタッフ / 性別制限の確認ダイアログで OK した再送」(§7-2)。
  // 自己参照するため関数宣言で書く (useCallback だと自分を呼べない)。
  async function handleSlotRegisterVisit(
    {
      patientId,
      startHM,
      durationMin,
      courseTemplateId,
    }: {
      patientId: string;
      startHM: string;
      durationMin: number;
      /** 再送時は slotRegState が閉じている可能性があるため確定値を持ち回る。 */
      courseTemplateId: string;
    },
    acknowledge = false,
  ) {
    const patient = patientById.get(patientId);
    try {
      const opGroupId = crypto.randomUUID();
      await placeAndFixMut.mutateAsync({
        patient_id: patientId,
        course_template_id: courseTemplateId,
        iso_year: isoYear,
        iso_week: isoWeek,
        weekday: activeWeekday,
        start_time: startHM,
        duration_min: durationMin,
        staff_count: 1,
        fix_pattern: false,
        op_group_id: opGroupId,
        ...ackFlag(acknowledge),
      });
      invalidateOpLog(isoYear, isoWeek);
      const pname = patient?.name ?? patientId;
      toast.success(
        `${pname} を ${startHM} に配置しました（今週のみ・毎週の型は変更していません）`,
        {
          action: promoteToastAction([patientId], pname),
          // ②-c: op-log 記録済みのためトーストから直接 undo できる。
          cancel: { label: '元に戻す', onClick: () => void handleUndo() },
        },
      );
      setSlotRegState(null);
    } catch (err) {
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () =>
            handleSlotRegisterVisit({ patientId, startHM, durationMin, courseTemplateId }, true),
          PLACE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`配置に失敗しました: ${formatErr(err)}`);
    }
  }

  const handleSlotSwitchToEvent = useCallback(() => {
    if (!slotRegState) return;
    // D-1: 複数スタッフ選択ダイアログになったため、未割当コースからも起動できる
    // (既定選択なしで開く)。担当がいれば既定でチェックしておく。
    setSlotEventState({
      staffId: slotRegState.col.assignedStaff?.id ?? null,
      date: format(addDays(weekStart, activeWeekday), 'yyyy-MM-dd'),
      startHM: fmtHM(slotRegState.gap.startMin),
      endHM: fmtHM(slotRegState.gap.endMin),
    });
    setSlotRegState(null);
  }, [slotRegState, weekStart, activeWeekday]);

  // イベント帯クリック → 既存 EventEditDialog (編集+削除)。帯は担当スタッフの列内表示
  // (全幅帯で「全員に入った」ように誤読された PO 指摘 2026-07-08 の対応)。
  const [tlEventEdit, setTlEventEdit] = useState<{
    staffId: string;
    event: EventRead;
  } | null>(null);

  // イベントをカイポケへ送る (Phase 3・職員スケジュールタブのツールバーから)
  const [sendEventsOpen, setSendEventsOpen] = useState(false);
  // カイポケからイベントのみ取り込む (逆方向・同ツールバー)
  const [importEventsOpen, setImportEventsOpen] = useState(false);

  const handleTimelineEventClick = useCallback(
    (ev: EventRead, col: TimelineCourseColumn) => {
      if (!canEdit) return;
      const staff = col.assignedStaff;
      if (!staff) return;
      setTlEventEdit({ staffId: staff.id, event: ev });
    },
    [canEdit],
  );

  // ─── T-2 ②-b: タイムラインカード DnD → 二択 (この週だけ / 固定パターン) ──
  // week = 既存 visit-move-week-only をそのまま叩く (PFV 不変・op-log 記録・BE ピン422)。
  // pattern = 同じ移動 + 週→型同期 (promoteWeekToFixed = 既存トースト昇格と同義)。
  const visitMoveWeekOnlyMut = useGuardedMutation(useVisitMoveWeekOnly());
  // visits は 1 件 (単独カード) or 2 件 (同住所ペア = 2名セット移動)。
  const [tlMoveState, setTlMoveState] = useState<{
    visits: CourseGridVisit[];
    fromCol: TimelineCourseColumn;
    toCol: TimelineCourseColumn;
    newStartMin: number;
    /** 表示用の占有分 (ペアは90分占有)。 */
    durationMin: number;
  } | null>(null);

  /**
   * 移動の実処理。同住所ペアは 1 件ずつ順に投げるため、
   *   - `fromIndex` = まだ移していない先頭 (= 途中の 1 件が 422 でも既に成功した分を再送しない)
   *   - `acknowledge` = NG スタッフ / 性別制限の確認ダイアログで OK した再送 (§7-2)
   * を持ち回る。既存の「部分成功でも op-log を undo バーへ出す」方針は踏襲。
   * 自己参照するため関数宣言で書く。
   */
  async function applyTlMove(
    st: NonNullable<typeof tlMoveState>,
    scope: ChangeScopeValue,
    opts: { acknowledge?: boolean; fromIndex?: number; opGroupId?: string } = {},
  ) {
    const { acknowledge = false, fromIndex = 0 } = opts;
    if (st.visits.length === 0) return;
    const names = st.visits.map(
      (v) => patientById.get(v.patient_id)?.name ?? v.patient_name ?? v.patient_id,
    );
    const label = st.visits.length >= 2 ? `${names.join('・')}（同住所2名）` : names[0]!;
    const patientIds = st.visits.map((v) => v.patient_id);
    const courseChanged = st.toCol.template.id !== st.fromCol.template.id;
    // 2名セットは同一 op_group_id で連続移動 (undo で両方まとめて戻る)。
    const opGroupId = opts.opGroupId ?? crypto.randomUUID();
    let i = fromIndex;
    try {
      for (; i < st.visits.length; i++) {
        const v = st.visits[i]!;
        await visitMoveWeekOnlyMut.mutateAsync({
          iso_year: isoYear,
          iso_week: isoWeek,
          patient_id: v.patient_id,
          old_weekday: activeWeekday,
          old_start_time: (v.start_time ?? '').slice(0, 5),
          new_weekday: activeWeekday,
          new_start_time: fmtHM(st.newStartMin),
          ...(courseChanged ? { new_course_template_id: st.toCol.template.id } : {}),
          op_group_id: opGroupId,
          ...ackFlag(acknowledge),
        });
      }
      invalidateOpLog(isoYear, isoWeek);
      if (scope === 'pattern') {
        // 週→型同期の成功/失敗トーストは promoteWeekToFixed 側が出す。
        toast.success(`${label} を ${fmtHM(st.newStartMin)} に移動しました`);
        promoteWeekToFixed(patientIds, label);
      } else {
        toast.success(
          `${label} を ${fmtHM(st.newStartMin)} に移動しました（今週のみ・毎週の型は変更していません）`,
          {
            action: promoteToastAction(patientIds, label),
            // ②-c: op-log 記録済みのためトーストから直接 undo できる。
            cancel: { label: '元に戻す', onClick: () => void handleUndo() },
          },
        );
      }
      setTlMoveState(null);
    } catch (err) {
      // ペアの2件目で失敗した場合も、1件目の op-log を undo バーへ即時反映する
      // (レビューMED対応。Ctrl+Z で復旧可能)。
      invalidateOpLog(isoYear, isoWeek);
      // NG スタッフ / 性別制限の 422 は「確認して通す」フローへ (ブロックではない)。
      // 失敗した i 件目から ack 付きで再開する (成功済みは二重移動しない)。
      const failedIndex = i;
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () =>
            applyTlMove(st, scope, {
              acknowledge: true,
              fromIndex: failedIndex,
              opGroupId,
            }),
          MOVE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`移動に失敗しました: ${formatErr(err)}`);
    }
  }

  const handleTlMoveConfirm = async (scope: ChangeScopeValue) => {
    const st = tlMoveState;
    if (!st) return;
    await applyTlMove(st, scope);
  };

  // ─── Wave 37 Phase 3-C: 相方コース選択ダイアログの state ───────────────
  // requires_multiple_staff=true の患者を D&D したときにダイアログを表示する。
  // 確定後に staff_count=2 + course_template_ids: [primary, secondary] で
  // place-and-fix を呼ぶ。キャンセル時は何もしない (drop 取り消し)。
  const [partnerDialogState, setPartnerDialogState] = useState<{
    open: boolean;
    patientId: string;
    primaryTemplate: CourseTemplateRead;
    candidateTemplates: CourseTemplateRead[];
    primaryOfficeName: string;
    weekday: number;
    time: string;
    durationMin: number;
    contextLabel: string;
  } | null>(null);

  const closePartnerDialog = () => {
    setPartnerDialogState((prev) => (prev ? { ...prev, open: false } : null));
    // 完全クリアは少し遅延 (animation 終了後)。実害は無いため即座でも可。
    setTimeout(() => setPartnerDialogState(null), 200);
  };

  // ─── 2026-09-08: 「配置の確認」モーダル (dnd-all-views §2-2) ──────────────
  // 時間軸のないビュー (職員スケジュール) へ落としたとき / ⭐ を別曜日へ落としたときに
  // 開く。曜日ゲートを外した以上ここが唯一の砦なので、閉じたら place は飛ばさない。
  const [placementConfirm, setPlacementConfirm] = useState<
    | ({
        open: boolean;
        /** ⭐ の元チケット (プールカードなら null)。 */
        ticket: SpecialPoolTicket | null;
        patientId: string;
        durationMin: number;
      } & Pick<PlacementConfirmDialogProps, 'subject' | 'target' | 'defaultStart'>)
    | null
  >(null);

  /**
   * ⭐ の曜日移動が 409 で衝突したときの二段目の確認 (§2-3)。
   * 「そちらを配置しますか？」は Radix ダイアログで出す (window.confirm は使わない)。
   */
  const [placementConflict, setPlacementConflict] = useState<{
    open: boolean;
    weekdayLabel: string;
    existingMarkId: string;
    ticket: SpecialPoolTicket;
    courseTemplateId: string;
    startTime: string;
  } | null>(null);

  // モーダルの完全クリアは閉じるアニメーション後 (200ms)。連打・週切替で
  // タイマーが積もらないよう ref で 1 本だけ持ち、次を張る前に必ず捨てる。
  const placementConfirmCloseTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (placementConfirmCloseTimer.current !== null) {
        clearTimeout(placementConfirmCloseTimer.current);
      }
    },
    [],
  );

  const closePlacementConfirm = () => {
    setPlacementConfirm((prev) => (prev ? { ...prev, open: false } : null));
    if (placementConfirmCloseTimer.current !== null) {
      clearTimeout(placementConfirmCloseTimer.current);
    }
    placementConfirmCloseTimer.current = setTimeout(() => {
      placementConfirmCloseTimer.current = null;
      setPlacementConfirm(null);
    }, 200);
  };

  /**
   * ドロップ先 (曜日 × 行スタッフ) で選べるコース候補 (設計 §2-2)。
   *   - 列から確定しているビュー → その 1 件のみ (表示だけ)。
   *   - 職員スケジュール → staffId × weekday の担当コースを逆引き。
   *   - 0 件 (担当なし行 / その曜日にコースが無い職員) → その拠点の M を受け皿に。
   * 拠点跨ぎは候補から除外する (患者の主担当拠点、無ければ表示中の拠点で絞る)。
   * 「別拠点だったから外した」ときは `crossOfficeExcluded` で理由を返す
   * (黙って M に落とすと「なぜ M なのか」が読めない)。
   */
  const buildPlacementCourseOptions = (
    target: ResolvedDropTarget,
    primaryOfficeId: string | null,
  ): { options: PlacementCourseOption[]; crossOfficeExcluded: boolean } => {
    const officeName = (oid: string) => offices.find((o) => o.id === oid)?.name ?? '';
    const toOption = (t: CourseTemplateRead, label?: string): PlacementCourseOption => ({
      templateId: t.id,
      label: label ?? t.label,
      officeName: officeName(t.office_id),
    });
    if (target.courseTemplateId) {
      const tpl = templates.find((t) => t.id === target.courseTemplateId);
      return { options: tpl ? [toOption(tpl)] : [], crossOfficeExcluded: false };
    }
    const staffOfficeId = target.staffId
      ? (staffMap.get(target.staffId)?.primary_office_id ?? null)
      : null;
    const officeFilter = primaryOfficeId ?? officeId ?? null;
    const inOffice = (t: CourseTemplateRead) =>
      officeFilter == null || t.office_id === officeFilter;
    let crossOfficeExcluded = false;
    if (target.staffId) {
      const all = templates.filter(
        (t) => assignedStaffByTemplateWeekday.get(`${t.id}:${target.weekday}`) === target.staffId,
      );
      const mine = all.filter(inOffice);
      if (mine.length > 0) {
        return { options: mine.map((t) => toOption(t)), crossOfficeExcluded: false };
      }
      // その曜日のコースはあるが、患者/表示中の拠点と違うので候補にできない。
      crossOfficeExcluded = all.length > 0;
    }
    // M (受け皿) は 患者の主担当拠点 → 落とした職員の拠点 → 表示中の拠点 の順に探す。
    const isM = (t: CourseTemplateRead) => (t.label || '').trim().toUpperCase() === 'M';
    const mTpl =
      [primaryOfficeId, staffOfficeId, officeId]
        .filter((oid): oid is string => !!oid)
        .map((oid) => templates.find((t) => t.office_id === oid && isM(t)))
        .find((t) => t != null) ?? templates.find(isM);
    return {
      options: mTpl ? [toOption(mTpl, `${mTpl.label}（担当なし枠）`)] : [],
      crossOfficeExcluded,
    };
  };

  /** 患者の希望開始 ("HH:MM")。未登録なら null。 */
  const preferredStartOf = (patientId: string): string | null => {
    const p = patientById.get(patientId);
    const wp = (p?.weekly_pattern ?? null) as { preferred_start?: string | null } | null;
    return wp?.preferred_start ?? null;
  };

  /** ⭐ / プールカードのドロップを「配置の確認」モーダルに載せる。 */
  function openPlacementConfirm(
    args:
      | { kind: 'special'; ticket: SpecialPoolTicket; target: ResolvedDropTarget }
      | { kind: 'pool'; patientId: string; target: ResolvedDropTarget },
  ) {
    const target = args.target;
    // 行スタッフ (職員スケジュール) が無くても、週ビューは列でコースが確定している =
    // その曜日の担当も決まっている。staffId が null だからと「（担当なし）」と出すと
    // 実在の担当者が読めないので、コース×曜日から逆引きする。
    const targetStaffId =
      target.staffId ??
      (target.courseTemplateId
        ? (assignedStaffByTemplateWeekday.get(`${target.courseTemplateId}:${target.weekday}`) ??
          null)
        : null);
    const staffName = targetStaffId ? (staffMap.get(targetStaffId)?.name ?? null) : null;
    const isSpecial = args.kind === 'special';
    const patient = isSpecial ? null : patientById.get(args.patientId);
    const primaryOfficeId = isSpecial
      ? (args.ticket.patient.primary_office_id ?? null)
      : ((patient as { primary_office_id?: string | null } | undefined)?.primary_office_id ?? null);
    const { options, crossOfficeExcluded } = buildPlacementCourseOptions(target, primaryOfficeId);
    const wp = isSpecial
      ? null
      : ((patient?.weekly_pattern ?? null) as { service_minutes?: number } | null);
    const durationMin = isSpecial
      ? Math.max(1, Number(args.ticket.service_minutes ?? 60))
      : Math.max(1, Number(wp?.service_minutes ?? 60));
    const patientId = isSpecial ? args.ticket.patient.id : args.patientId;
    setPlacementConfirm({
      open: true,
      ticket: isSpecial ? args.ticket : null,
      patientId,
      durationMin,
      subject: isSpecial
        ? {
            kind: 'special',
            patientName: args.ticket.patient.name,
            patientId,
            markId: args.ticket.mark.id,
            ticketWeekday: args.ticket.mark.weekday,
            serviceMinutes: durationMin,
            requiresMultipleStaff: args.ticket.patient.requires_multiple_staff === true,
          }
        : {
            kind: 'pool',
            patientName: patient?.name ?? patientId,
            patientId,
            serviceMinutes: durationMin,
            requiresMultipleStaff:
              (patient as { requires_multiple_staff?: boolean | null } | undefined)
                ?.requires_multiple_staff === true,
          },
      target: {
        weekday: target.weekday,
        staffName,
        courseOptions: options,
        defaultTemplateId:
          target.courseTemplateId ?? (options.length === 1 ? options[0]!.templateId : null),
        crossOfficeExcluded,
      },
      defaultStart: {
        lastPlacement: isSpecial ? (args.ticket.last_placement?.start_time ?? null) : null,
        preferred: preferredStartOf(patientId),
      },
    });
  }

  /** 「配置する」= モーダルで決めたコース/時刻で実際に配置する。 */
  async function handlePlacementConfirm(args: { courseTemplateId: string; startHM: string }) {
    const st = placementConfirm;
    if (!st) return;
    // 営業時間ガードはタイムラインと同じ規則で盤面が単一ソース (モーダル経由でも
    // 枠からはみ出す組み合わせは通さない)。**モーダルは開いたまま**にして選び直させる。
    const startMin = toMinutes(args.startHM);
    if (
      startMin == null ||
      startMin < TL_DAY_START_MIN ||
      startMin + st.durationMin > TL_DAY_END_MIN
    ) {
      toast.warning('この位置には置けません（9:00〜18:00 の範囲に収まるように配置してください）');
      return;
    }
    closePlacementConfirm();
    const weekday = st.target.weekday;
    if (st.ticket) {
      await applySpecialTicketDrop(st.ticket, args.courseTemplateId, args.startHM, { weekday });
      return;
    }
    const cell: DropCell = {
      weekday,
      courseTemplateId: args.courseTemplateId,
      time: args.startHM,
    };
    if (st.subject.requiresMultipleStaff) {
      // 2 名体制のプール患者はタイムラインと同じ相方コース選択へ渡す。
      const primaryTemplate = templates.find((t) => t.id === cell.courseTemplateId);
      if (!primaryTemplate) {
        toast.error('drop 先のコーステンプレートが見つかりません');
        return;
      }
      const candidates = templates.filter(
        (t) =>
          t.id !== primaryTemplate.id &&
          t.office_id === primaryTemplate.office_id &&
          effectiveCapacity(
            t,
            cell.weekday,
            staffCountFor(primaryTemplate.office_id, cell.weekday),
            courseCodesMax,
          ) > 0,
      );
      setPartnerDialogState({
        open: true,
        patientId: st.patientId,
        primaryTemplate,
        candidateTemplates: candidates,
        primaryOfficeName: offices.find((o) => o.id === primaryTemplate.office_id)?.name ?? '',
        weekday: cell.weekday,
        time: cell.time,
        durationMin: st.durationMin,
        contextLabel: `${specialTicketWeekdayLabel(cell.weekday)} ${cell.time}`,
      });
      return;
    }
    await applyPoolDrop(st.patientId, cell, st.durationMin);
  }

  const handleDragStart = (e: DragStartEvent) => {
    // 盤面操作を始めたら一時展開した「ツール」は畳む (2026-08-23)。
    setCompactToolsOpen(false);
    const id = String(e.active.id);
    setActivePatientId(parsePatientDraggableId(id));
    // プールカード: 表示中と同一のデータでカード実寸ゴーストを出す (情報を落とさない)。
    setActivePoolCard(poolCardDataRef.current.get(id) ?? null);
    // ⭐チケット: プールのキャッシュから引いてカード実寸ゴーストを出す。
    const specialMarkId = parseSpecialTicketDraggableId(id);
    setActiveSpecialTicket(
      specialMarkId ? (specialTicketByMarkId.get(specialMarkId) ?? null) : null,
    );
    // T-2 ②-b改: タイムラインカードはカード実寸ゴースト (TlVisitDragGhost) を出すため
    // visit オブジェクトごと保持する (時間=面積のままドラッグ・A-1 PO要望)。
    const tlId = parseTlVisitDraggableId(id);
    if (tlId) {
      let found: CourseGridVisit | null = null;
      for (const c of timelineColumns) {
        // 2 人目のコースの写し (pair_linked) は掴めないので、1 人目のカードを探す。
        const v = c.visits.find((x) => x.id === tlId && !x.pair_linked);
        if (v) {
          found = v;
          break;
        }
      }
      setActiveTlVisit(found);
    } else {
      setActiveTlVisit(null);
    }
    // 同住所ペア (2名セット) のドラッグはペアボックス実寸ゴースト。
    const pairIds = parseTlPairDraggableId(id);
    if (pairIds) {
      const col = timelineColumns.find((c) =>
        c.visits.some((v) => v.id === pairIds[0] && !v.pair_linked),
      );
      const vs = pairIds
        .map((vid) => col?.visits.find((v) => v.id === vid && !v.pair_linked))
        .filter((v): v is CourseGridVisit => v != null);
      setActiveTlPairVisits(vs.length === 2 ? vs : null);
    } else {
      setActiveTlPairVisits(null);
    }
  };

  /**
   * DnD の受け口 (Phase 2 でテーブル DnD 撤去後の全経路):
   *   - pool-patient → tl-col: (T-6 パリティ①) スナップ位置から仮想セルを合成して
   *                             配置フローへ流す (2名体制=相方選択ダイアログも同一)。
   *   - tl-visit / tl-pair → tl-col:  15 分スナップ移動 (delete + place-and-fix)。
   *   - tl-visit / tl-pair → pool:    visit を delete (= プールに戻る)。
   *   - event → tl-col:        (T-6 パリティ②) 仮想セル合成 → 時刻スライド + 担当者変更。
   *
   * NOTE: 旧テーブル由来の id 名前空間 (`visit:` / `course-day-cell:`) は
   *       もはやどのコンポーネントも生成しないため、該当ブランチは削除済み。
   *       仮想セル ({weekday, courseTemplateId, time}) の合成は残す。
   */
  const handleDragEnd = async (e: DragEndEvent) => {
    setActivePatientId(null);
    setActiveTlVisit(null);
    setActiveTlPairVisits(null);
    setActivePoolCard(null);
    setActiveSpecialTicket(null);
    const { active, over } = e;
    const activeId = String(active.id);
    if (!over) {
      // 列の外で離した: プール / ⭐ カードだけは黙って戻さず「どこで離すか」を案内する
      // (何も起きないと「壊れている」と読まれるため)。
      if (
        canEdit &&
        (parsePatientDraggableId(activeId) || parseSpecialTicketDraggableId(activeId))
      ) {
        toast.warning('列の上で離してください（コースの列にカードを重ねると配置できます）');
      }
      return;
    }
    const overId = String(over.id);

    if (!canEdit) {
      toast.warning('編集権限がありません');
      return;
    }

    const patientId = parsePatientDraggableId(activeId);
    const eventId = parseEventDraggableId(activeId);
    const isPoolDrop = overId === POOL_DROPPABLE_ID;

    /**
     * 週ビュー (週タイムライン / 週リスト) の「休」列・セルへのドロップを止める。
     *
     * BE の `place` / `place-and-fix` は定員 0 の曜日でも
     * `_get_or_create_course_for_template_week` で proposed な Course を作ってしまう
     * (= 422 では止まらない) ため、**開講していない曜日の砦は FE にしかない**。
     * droppable 側が `data.open` を載せるので、ここで理由つきに断る。
     * `open` を持たない droppable (日タイムライン `tl-col:` / 職員スケジュール
     * `sw-cell:`) は従来どおり素通しする。
     */
    const isClosedWeekDrop = (target: ResolvedDropTarget): boolean => {
      if (target.kind !== 'wtl-col' && target.kind !== 'cwo-cell') return false;
      return (over.data?.current as { open?: boolean } | undefined)?.open === false;
    };
    const CLOSED_DROP_WARNING =
      'この曜日は開講していません（休）。開いている曜日・コースへ置いてください';

    // ─── T-2 ②-b: タイムラインカード → 列 (連続時間軸の15分スナップ移動) ───
    // ドロップ位置 = カードの translated top − 列 rect top → snapYOffsetToMinutes。
    const tlVisitId = parseTlVisitDraggableId(activeId);
    const tlPairIds = parseTlPairDraggableId(activeId);
    if (tlVisitId || tlPairIds) {
      const wantIds = tlPairIds ?? [tlVisitId!];

      // ─── G4: タイムラインカード → プール (訪問を外す) ───────────────────
      // 既存テーブルの visit→プールと同じ semantics: delete のみ (cascade=false =
      // 固定枠は保持)。同住所ペア (tl-pair) は 2 件とも外す (同一 op_group_id で
      // 1 操作 = undo でまとめて戻る。tlMove の作法に倣う)。
      if (isPoolDrop) {
        // 2 人目のコースの写し (pair_linked) は元の列にしない。
        const srcCol = timelineColumns.find((c) =>
          c.visits.some((v) => v.id === wantIds[0] && !v.pair_linked),
        );
        const poolVisits = wantIds
          .map((id) => srcCol?.visits.find((v) => v.id === id && !v.pair_linked))
          .filter((v): v is CourseGridVisit => v != null);
        if (poolVisits.length !== wantIds.length) return;
        // 2 名体制 (visit_group_id) は BE の cascade_partner で相方まで消えるため禁止
        // (既存テーブル visit→プールと同じガード)。
        if (poolVisits.some((v) => Boolean(v.visit_group_id))) {
          toast.warning(
            '2 名体制 (ペア配置済) の visit はプールへ戻せません / 別セルへ移動できません。× ボタンで一括削除してから再配置してください。',
          );
          return;
        }
        const names = poolVisits.map(
          (v) => patientById.get(v.patient_id)?.name ?? v.patient_name ?? v.patient_id,
        );
        const label = poolVisits.length >= 2 ? `${names.join('・')}（同住所2名）` : names[0]!;
        // 赤 (完全固定) は注意書きを見せたうえで人手操作を許す (PO 決定 2026-08-09)。
        if (poolVisits.some((v) => v.movability === 'locked')) {
          if (
            !window.confirm(
              `⚠ これは完全固定です。\n${label} をプールに戻しますか？\n(固定枠は保持されます)`,
            )
          )
            return;
        }
        // catch から参照するため try の外で数える (部分成功の件数を toast に出す)。
        let doneCount = 0;
        try {
          const opGroupId = crypto.randomUUID();
          for (const v of poolVisits) {
            await deleteVisitMut.mutateAsync({
              id: v.id,
              cascadeFixedVisit: false,
              op_group_id: opGroupId,
            });
            doneCount += 1;
          }
          invalidateOpLog(isoYear, isoWeek);
          toast.success(`${label} をプールに戻しました`);
        } catch (err) {
          // ペアの 2 件目で失敗しても 1 件目の op-log を undo バーへ即時反映する。
          invalidateOpLog(isoYear, isoWeek);
          // 部分成功を隠さない: 「何も起きていない」と誤読して undo を試さないのを防ぐ
          // (レビューMED)。doneCount は catch までに成功した削除件数。
          toast.error(
            doneCount > 0
              ? `プールへの戻しが途中で失敗しました（${doneCount}件は削除済み）。取り消すには「元に戻す」を使ってください: ${formatErr(err)}`
              : `プールへの戻しに失敗しました: ${formatErr(err)}`,
          );
        }
        return;
      }

      const colKey = parseTlColDroppableId(overId);
      if (!colKey) return; // タイムライン外へのドロップは無効 (何もしない)
      const toCol = timelineColumns.find((c) => c.key === colKey);
      const fromCol = timelineColumns.find((c) =>
        c.visits.some((v) => v.id === wantIds[0] && !v.pair_linked),
      );
      const visits = wantIds
        .map((id) => fromCol?.visits.find((v) => v.id === id && !v.pair_linked))
        .filter((v): v is CourseGridVisit => v != null);
      if (!toCol || !fromCol || visits.length !== wantIds.length) return;
      const oldStartMin = parseHM(visits[0]!.start_time);
      if (oldStartMin === null) return;
      // 占有分: 単独=実所要 / 同住所ペア=90分占有 (実所要が超えるならそちら)。
      let occupancyMin = 0;
      for (const v of visits) {
        const e = parseHM(v.end_time);
        if (e === null || e <= oldStartMin) return;
        occupancyMin = Math.max(occupancyMin, e - oldStartMin);
      }
      if (visits.length >= 2) {
        occupancyMin = Math.max(occupancyMin, SAME_ADDRESS_PAIR_MIN_OCCUPANCY);
      }
      const translatedTop = active.rect.current.translated?.top ?? null;
      const overTop = over.rect?.top ?? null;
      if (translatedTop === null || overTop === null) return;
      const newStartMin = snapYOffsetToMinutes(translatedTop - overTop);
      // 置けない場所 = 営業時間レンジ外 (ペアは90分占有ぶんで判定)。
      if (newStartMin < TL_DAY_START_MIN || newStartMin + occupancyMin > TL_DAY_END_MIN) {
        toast.warning('この位置には置けません（9:00〜18:00 の範囲に収まるように移動してください）');
        return;
      }
      // 同一コース・同時刻へのドロップは noop。
      if (toCol.key === fromCol.key && newStartMin === oldStartMin) return;
      setTlMoveState({ visits, fromCol, toCol, newStartMin, durationMin: occupancyMin });
      return;
    }

    // ─── T-6 パリティ②: イベント帯 → タイムライン列 (連続時間軸の15分スナップ移動) ───
    // 旧テーブルセルと同じ移動フロー (案X 同曜日 / 案Q 担当者変更 / 案K 衝突拒否) を
    // 流用するため、スナップ位置から仮想セルを合成して下の分岐へ流す (パリティ①と同型)。
    let eventCell: DropCell | null = null;
    if (eventId) {
      const colKey = parseTlColDroppableId(overId);
      const toCol = colKey ? timelineColumns.find((c) => c.key === colKey) : undefined;
      const translatedTop = active.rect.current.translated?.top ?? null;
      const overTop = over.rect?.top ?? null;
      if (toCol && translatedTop !== null && overTop !== null) {
        const startMin = snapYOffsetToMinutes(translatedTop - overTop);
        const entry = eventById.get(eventId);
        const evDur = entry
          ? Math.max(
              (toMinutes(entry.event.end_time) ?? 0) - (toMinutes(entry.event.start_time) ?? 0),
              0,
            )
          : 0;
        if (startMin < TL_DAY_START_MIN || startMin + evDur > TL_DAY_END_MIN) {
          toast.warning(
            'この位置には置けません（9:00〜18:00 の範囲に収まるように移動してください）',
          );
          return;
        }
        eventCell = {
          weekday: activeWeekday,
          courseTemplateId: toCol.template.id,
          time: formatHHMM(startMin),
        };
      }
    }

    // ─── Wave 39: スタッフイベント drop (時刻スライド + 担当者変更) ───
    // 案 X (同曜日内のみ) + 案 Q (drop 先 course の assigned_staff_id を新所有者に)
    // + 案 K (衝突時 rollback / 移動禁止) を実装する。
    if (eventId && eventCell) {
      const cell = eventCell; // 以下は旧テーブルセルと共通のイベント移動フロー。
      const eventEntry = eventById.get(eventId);
      if (!eventEntry) {
        toast.error('対象のイベントが見つかりません');
        return;
      }
      const { event: ev, staffId: currentStaffId } = eventEntry;

      // 案 X: drop 先 cell の weekday と event 日付の曜日が一致しない → 拒否
      const evDate = new Date(ev.date + 'T00:00:00');
      const evWeekday = (evDate.getDay() + 6) % 7; // Mon=0
      if (evWeekday !== cell.weekday) {
        toast.warning('別の曜日への移動はできません (同じ曜日内でのみスライド可能)');
        return;
      }

      // 案 Q: drop 先 course の assigned_staff_id を取得
      const targetTemplate = templates.find((t) => t.id === cell.courseTemplateId);
      const targetCourse = targetTemplate
        ? findCourseForTemplate({
            template: targetTemplate,
            weekday: cell.weekday,
            isoYear,
            isoWeek,
            courses,
          })
        : null;
      if (!targetCourse) {
        toast.warning('drop 先のコースが見つかりません (先に「週を作る」でコースを作ってください)');
        return;
      }
      const newStaffId = targetCourse.assigned_staff_id ?? null;
      if (!newStaffId) {
        toast.warning('drop 先コースに担当が未割当です。担当を設定してから移動してください');
        return;
      }

      // duration を維持して新 start/end を計算
      const oldStartMin = toMinutes(ev.start_time);
      const oldEndMin = toMinutes(ev.end_time);
      const newStartMin = toMinutes(cell.time);
      if (oldStartMin == null || oldEndMin == null || newStartMin == null) {
        toast.error('時刻の解析に失敗しました');
        return;
      }
      const durationMin = oldEndMin - oldStartMin;
      const newEndMin = newStartMin + durationMin;
      const newStart = formatHHMM(newStartMin);
      const newEnd = formatHHMM(newEndMin);

      // 案 K: 衝突チェック
      //  - 同 staff (newStaffId) の他 events で時間帯重複 → reject
      //  - 同 staff 担当の visit (= courses で newStaffId が assigned されている
      //    course に紐づく visit) で時間帯重複 → reject
      const newStaffEvents = staffEventsByStaff.get(newStaffId) ?? [];
      // 「今週だけ外した」イベント (cancelled_at) は予定ではないので衝突しない。
      const sameDateEvents = newStaffEvents.filter(
        (e) => e.id !== ev.id && e.date === ev.date && e.cancelled_at == null,
      );
      const hasEventOverlap = sameDateEvents.some((e) => {
        const oS = toMinutes(e.start_time) ?? 0;
        const oE = toMinutes(e.end_time) ?? 0;
        return newStartMin < oE && oS < newEndMin;
      });
      if (hasEventOverlap) {
        toast.warning('移動先のスタッフは同時間帯に他のイベントがあります');
        return;
      }

      // 担当 staff = newStaffId の courses → それらの visits の時間帯と重複チェック
      const newStaffCourseIds = new Set(
        courses.filter((c) => c.assigned_staff_id === newStaffId).map((c) => c.id),
      );
      const hasVisitOverlap = weekVisits.some((v) => {
        if (!v.visit_date || v.visit_date !== ev.date) return false;
        if (!v.course_id || !newStaffCourseIds.has(v.course_id)) return false;
        const vsMin = v.start_time ? toMinutes(v.start_time) : null;
        const veMin = v.end_time ? toMinutes(v.end_time) : null;
        if (vsMin == null || veMin == null) return false;
        return newStartMin < veMin && vsMin < newEndMin;
      });
      if (hasVisitOverlap) {
        toast.warning('移動先のスタッフは同時間帯に訪問予定があります');
        return;
      }

      // PATCH: new_staff_id (担当変更) + start_time/end_time (時刻スライド), date は据置.
      try {
        await updateEventDragMut.mutateAsync({
          staffId: currentStaffId,
          eventId,
          payload: {
            start_time: newStart,
            end_time: newEnd,
            ...(newStaffId !== currentStaffId ? { new_staff_id: newStaffId } : {}),
          },
        });
        toast.success(`イベントを ${newStart} に移動しました`);
      } catch (err) {
        toast.error(`イベントの移動に失敗しました: ${formatErr(err)}`);
      }
      return;
    }

    // ─── ⭐特別訪問週間チケット → タイムライン列 ─────────────────────────
    // `docs/plans/special-ticket-dnd-design-2026-09-08.md` §2。
    // プール患者と違い place は PFV を作らない (この週のみ) ため、成功トーストに
    // 昇格導線も undo も出さない (place は op-log を書かない = 取消はカレンダーの●)。
    const specialMarkId = parseSpecialTicketDraggableId(activeId);
    if (specialMarkId) {
      const ticket = specialTicketByMarkId.get(specialMarkId);
      if (!ticket) {
        toast.error('チケットが見つかりません。画面を更新してからやり直してください');
        return;
      }
      // プール本体へ戻すのは noop (掴んだ場所に戻しただけ)。
      if (isPoolDrop) return;
      // 2 名体制: place は 1 名分しか作らないため DnD を塞ぎ、従来の導線へ誘導する。
      if (ticket.patient.requires_multiple_staff) {
        toast.warning(
          '2名体制の患者はドラッグでは配置できません。カードをクリックして「配置先を決める」から入れてください',
        );
        return;
      }
      // 設計 (dnd-all-views §2-1): ドロップ先を 1 つの形に解決してから分岐する。
      const target = resolveDropTarget(
        overId,
        active.rect.current.translated ?? null,
        over.rect ?? null,
      );
      if (!target) {
        toast.warning('列の上で離してください（コースの列にカードを重ねると配置できます）');
        return;
      }
      // 休の列/セルは place も確認モーダルも通さない (BE は止めてくれない)。
      if (isClosedWeekDrop(target)) {
        toast.warning(CLOSED_DROP_WARNING);
        return;
      }
      const durationMin = Math.max(1, Number(ticket.service_minutes ?? 60));
      // 時間軸のある列 (日 `tl-col:` / 週 `wtl-col:`) × チケットと同じ曜日 =
      // 迷いようがないので従来どおり即配置 (週タイムラインも同じ 15 分スナップ)。
      if (
        target.time !== null &&
        target.courseTemplateId &&
        target.weekday === ticket.mark.weekday
      ) {
        const startMin = toMinutes(target.time) ?? 0;
        if (startMin < TL_DAY_START_MIN || startMin + durationMin > TL_DAY_END_MIN) {
          toast.warning(
            'この位置には置けません（9:00〜18:00 の範囲に収まるように配置してください）',
          );
          return;
        }
        await applySpecialTicketDrop(ticket, target.courseTemplateId, target.time);
        return;
      }
      // 時刻が決まらない (職員スケジュール `sw-cell:` / 週リスト `cwo-cell:`) /
      // 曜日が違う → 「配置の確認」モーダル (§2-2)。
      openPlacementConfirm({ kind: 'special', ticket, target });
      return;
    }

    // ─── プール患者 → タイムライン列 ───────────────────────────────
    // Wave 37 Phase 3-C: patient.requires_multiple_staff=true なら相方コース
    //   選択ダイアログを開き、確定後に staff_count=2 で place-and-fix を呼ぶ。
    //   従来通常患者 (false) は staff_count=1 + course_template_id (旧形式) で呼ぶ。
    // ─── T-6 パリティ①: プールカード → タイムライン列 (連続時間軸の15分スナップ配置) ───
    // 旧テーブルセル (course-day-cell) と完全に同じ配置フローを流用するため、ドロップの
    // スナップ位置から仮想セル {weekday, courseTemplateId, time} を合成して下の分岐へ流す。
    // これで 2名体制=相方コース選択ダイアログ / 通常=この週だけ place-and-fix +
    // 昇格トースト + undo、が旧テーブルと同一挙動になる。
    // 2026-09-08: 列 (日/週タイムライン = 時刻あり) と セル (職員スケジュール /
    // 週リスト = 時刻なし) を共通リゾルバで解決する。時刻が決まらないドロップは
    // 下の「配置の確認」モーダルへ回す (§2-2)。
    let poolCell: DropCell | null = null;
    const poolTarget =
      patientId && !isPoolDrop
        ? resolveDropTarget(overId, active.rect.current.translated ?? null, over.rect ?? null)
        : null;
    // 休の列/セルは place-and-fix も確認モーダルも通さない (⭐ と同じ砦)。
    if (poolTarget && isClosedWeekDrop(poolTarget)) {
      toast.warning(CLOSED_DROP_WARNING);
      return;
    }
    if (patientId && poolTarget && poolTarget.time !== null && poolTarget.courseTemplateId) {
      const startMin = toMinutes(poolTarget.time) ?? 0;
      const patient = patientById.get(patientId);
      const wp = (patient?.weekly_pattern ?? null) as { service_minutes?: number } | null;
      const durationMin = Math.max(1, Number(wp?.service_minutes ?? 60));
      if (startMin < TL_DAY_START_MIN || startMin + durationMin > TL_DAY_END_MIN) {
        toast.warning('この位置には置けません（9:00〜18:00 の範囲に収まるように配置してください）');
        return;
      }
      poolCell = {
        weekday: poolTarget.weekday,
        courseTemplateId: poolTarget.courseTemplateId,
        time: poolTarget.time,
      };
    }

    if (patientId && poolCell) {
      const cell = poolCell; // 以下は旧テーブルセルと共通の配置フロー。
      const patient = patientById.get(patientId);
      const wp = (patient?.weekly_pattern ?? null) as { service_minutes?: number } | null;
      const durationMin = Math.max(1, Number(wp?.service_minutes ?? 60));
      const requiresMulti =
        (patient as { requires_multiple_staff?: boolean | null } | undefined)
          ?.requires_multiple_staff === true;

      if (requiresMulti) {
        // 2 名体制: 相方コース選択ダイアログを表示
        const primaryTemplate = templates.find((t) => t.id === cell.courseTemplateId);
        if (!primaryTemplate) {
          toast.error('drop 先のコーステンプレートが見つかりません');
          return;
        }
        // 候補: 同じ office_id + 当該 weekday に開講 (effectiveCapacity>0) + primary を除外.
        // スタッフ数連動 (auto-schedule 統一): A-E は staff_count, M系は静的 capacity.
        const candidates = templates.filter(
          (t) =>
            t.id !== primaryTemplate.id &&
            t.office_id === primaryTemplate.office_id &&
            effectiveCapacity(
              t,
              cell.weekday,
              staffCountFor(t.office_id, cell.weekday),
              courseCodesMax,
            ) > 0,
        );
        const officeName = offices.find((o) => o.id === primaryTemplate.office_id)?.name ?? '';
        const wdLabel = ['月', '火', '水', '木', '金', '土', '日'][cell.weekday] ?? '';
        setPartnerDialogState({
          open: true,
          patientId,
          primaryTemplate,
          candidateTemplates: candidates,
          primaryOfficeName: officeName,
          weekday: cell.weekday,
          time: cell.time,
          durationMin,
          contextLabel: `${wdLabel} ${cell.time}`,
        });
        return;
      }

      // 通常患者 (1 名体制): Wave U-2 D-2 既定B = この週だけ配置 (fix_pattern=false)。
      // 型は変えず source=manual_week で今週のみ置く。トーストで昇格導線を出す。
      await applyPoolDrop(patientId, cell, durationMin);
      return;
    }

    // 時間軸のないビュー (職員スケジュール / 週リストのセル) → 「配置の確認」
    // モーダルでコースと開始時刻を決めてから配置する (§2-2)。週リストはコースが
    // 列で確定しているので、モーダルではコース名を表示するだけになる。
    if (patientId && poolTarget && !poolCell) {
      openPlacementConfirm({ kind: 'pool', patientId, target: poolTarget });
      return;
    }

    // プールカードだがタイムライン列を特定できなかった (列の外で離した)。
    // 黙って戻すと「壊れている」と読まれるので、離す場所を案内する
    // (プールへ戻すドロップは正規の操作なので除外)。
    if (patientId && !poolCell && !isPoolDrop) {
      toast.warning('列の上で離してください（コースの列にカードを重ねると配置できます）');
    }
  };

  /**
   * プールカード → 列 の 1 名体制配置 (place-and-fix)。
   * acknowledge=true は NG スタッフ / 性別制限の確認ダイアログで OK した再送 (§7-2)。
   */
  async function applyPoolDrop(
    patientId: string,
    cell: DropCell,
    durationMin: number,
    acknowledge = false,
  ) {
    const patient = patientById.get(patientId);
    try {
      const opGroupId = crypto.randomUUID();
      await placeAndFixMut.mutateAsync({
        patient_id: patientId,
        course_template_id: cell.courseTemplateId,
        iso_year: isoYear,
        iso_week: isoWeek,
        weekday: cell.weekday,
        start_time: cell.time,
        duration_min: durationMin,
        staff_count: 1,
        fix_pattern: false,
        op_group_id: opGroupId,
        ...ackFlag(acknowledge),
      });
      invalidateOpLog(isoYear, isoWeek);
      const pname = patient?.name ?? patientId;
      toast.success(
        `${pname} を ${cell.time} に配置しました（今週のみ・毎週の型は変更していません）`,
        {
          action: promoteToastAction([patientId], pname),
        },
      );
    } catch (err) {
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () => applyPoolDrop(patientId, cell, durationMin, true),
          PLACE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`配置に失敗しました: ${formatErr(err)}`);
    }
  }

  /**
   * ⭐チケット → 列 の配置 (`POST /special-visit-marks/{id}/place`)。
   * `applyPoolDrop` と同じ作法だが:
   *   - PFV は作らない (この週のみ) ので昇格アクションを出さない。
   *   - place は op-log を書かないので undo も約束しない (取消はカレンダーの●メニュー)。
   *   - invalidate は mutation フック側 (special-visit / visits / courses / field-board)。
   * acknowledge=true は NG スタッフ / 性別制限の確認ダイアログで OK した再送 (§7-2)。
   *
   * 2026-09-08 (`dnd-all-views-design-2026-09-08.md` §2-3): `weekday` を渡すと BE が
   * 同一トランザクションで ○ を その曜日へ移してから配置する。移動先に既に追加枠が
   * あると 409 `special_mark_cell_conflict` が返るので、「そちらを配置しますか？」と
   * 聞いてから **既存の mark へ** (weekday なしで) 配置し直す。
   */
  async function applySpecialTicketDrop(
    ticket: SpecialPoolTicket,
    courseTemplateId: string,
    startTime: string,
    opts: { weekday?: number; acknowledge?: boolean } = {},
  ) {
    const acknowledge = opts.acknowledge === true;
    // 同じ曜日なら weekday を送らない (BE の no-op 経路に触れない = 余計な差分を作らない)。
    const movedWeekday =
      opts.weekday != null && opts.weekday !== ticket.mark.weekday ? opts.weekday : null;
    try {
      await placeSpecialMut.mutateAsync({
        markId: ticket.mark.id,
        payload: {
          course_template_id: courseTemplateId,
          start_time: startTime,
          ...(movedWeekday != null ? { weekday: movedWeekday } : {}),
          ...ackFlag(acknowledge),
        },
      });
      const fromLabel = specialTicketWeekdayLabel(ticket.mark.weekday);
      if (movedWeekday != null) {
        // 曜日を動かしたことを隠さない (設計 §5-1: カレンダーの ○ の位置が変わる)。
        toast.success(
          `${ticket.patient.name} 様の ${fromLabel}曜の追加枠を ${specialTicketWeekdayLabel(movedWeekday)}曜 ${startTime} に配置しました（この週のみ）`,
        );
      } else {
        toast.success(
          `${ticket.patient.name} 様を ${fromLabel}曜 ${startTime} に配置しました（この週のみ・固定化しません）`,
        );
      }
    } catch (err) {
      // 409: 移動先の曜日に既に追加枠 (○) がある → そちらを配置するか聞く (§2-3)。
      const conflict = movedWeekday != null ? parseSpecialMarkCellConflict(err) : null;
      if (conflict) {
        const toLabel = specialTicketWeekdayLabel(movedWeekday!);
        if (conflict.existingMarkId == null) {
          // BE の取りこぼし対策 (どの ○ かが特定できない)。配置先を勝手に選ばず
          // 最新化を促す (プール/カレンダーを引き直せば正しい状態が見える)。
          void queryClient.invalidateQueries({ queryKey: SPECIAL_VISIT_KEY });
          toast.warning(`${toLabel}曜には既に追加枠があります。画面を更新して確認してください`);
          return;
        }
        // BE が返す既存 ○ は「未配置」とは限らない (除外しているのは cancelled のみ)。
        // プール一覧 = 未配置のチケットなので、そこに居ないなら既に ● になっている
        // → 二重配置を誘わず最新化を促す。
        if (!specialTicketByMarkId.has(conflict.existingMarkId)) {
          void queryClient.invalidateQueries({ queryKey: SPECIAL_VISIT_KEY });
          toast.warning(
            `${toLabel}曜には既に配置済みの追加枠があります。画面を更新して確認してください`,
          );
          return;
        }
        setPlacementConflict({
          open: true,
          weekdayLabel: toLabel,
          existingMarkId: conflict.existingMarkId,
          ticket,
          courseTemplateId,
          startTime,
        });
        return;
      }
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () =>
            applySpecialTicketDrop(ticket, courseTemplateId, startTime, {
              ...opts,
              acknowledge: true,
            }),
          PLACE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`配置に失敗しました: ${formatErr(err)}`);
    }
  }

  /**
   * 409 で案内された **移動先に既にある追加枠** をそのまま配置する (§2-3)。
   * 元のチケットは触らない (曜日移動を諦めただけ) ので weekday は送らない。
   */
  async function applyExistingSpecialMarkPlace(
    existingMarkId: string,
    ticket: SpecialPoolTicket,
    courseTemplateId: string,
    startTime: string,
    acknowledge = false,
  ) {
    try {
      await placeSpecialMut.mutateAsync({
        markId: existingMarkId,
        payload: {
          course_template_id: courseTemplateId,
          start_time: startTime,
          ...ackFlag(acknowledge),
        },
      });
      toast.success(
        `${ticket.patient.name} 様を ${startTime} に配置しました（この週のみ・固定化しません）`,
      );
    } catch (err) {
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () =>
            applyExistingSpecialMarkPlace(
              existingMarkId,
              ticket,
              courseTemplateId,
              startTime,
              true,
            ),
          PLACE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`配置に失敗しました: ${formatErr(err)}`);
    }
  }

  // ─── Wave 37 Phase 3-C: 相方コース確定ハンドラ ─────────────────────
  // ダイアログで 2 つ目の course_template_id を確定したら、staff_count=2 で
  // place-and-fix を呼び出す。BE Phase 2-A が 2 visit を visit_group_id 共有で作成。
  const handlePartnerConfirm = async (secondaryTemplateId: string) => {
    const ds = partnerDialogState;
    if (!ds) return;
    closePartnerDialog();
    await applyPartnerPlace(ds, secondaryTemplateId);
  };

  /** 2 名体制の配置本体。acknowledge=true は §7-2 の確認ダイアログ経由の再送。 */
  async function applyPartnerPlace(
    ds: NonNullable<typeof partnerDialogState>,
    secondaryTemplateId: string,
    acknowledge = false,
  ) {
    const patient = patientById.get(ds.patientId);
    try {
      const opGroupId = crypto.randomUUID();
      await placeAndFixMut.mutateAsync({
        patient_id: ds.patientId,
        // Wave 37 Phase 3-C: 新形式 (course_template_ids) を使う。
        // course_template_id (旧) は省略 (両方指定すると Zod superRefine でエラー).
        course_template_ids: [ds.primaryTemplate.id, secondaryTemplateId],
        iso_year: isoYear,
        iso_week: isoWeek,
        weekday: ds.weekday,
        start_time: ds.time,
        duration_min: ds.durationMin,
        staff_count: 2,
        // Wave U-2 D-2 既定B: この週だけ配置 (fix_pattern=false)。昇格は 1 患者の
        // 週→型同期で両 slot がまとめて上がる (bulk-sync は patient 単位)。
        fix_pattern: false,
        op_group_id: opGroupId,
        ...ackFlag(acknowledge),
      });
      invalidateOpLog(isoYear, isoWeek);
      const pname = patient?.name ?? ds.patientId;
      toast.success(
        `${pname} を ${ds.time} に 2 名体制で配置しました（今週のみ・毎週の型は変更していません）`,
        {
          action: promoteToastAction([ds.patientId], pname),
        },
      );
    } catch (err) {
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          () => applyPartnerPlace(ds, secondaryTemplateId, true),
          PLACE_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`2 名体制配置に失敗しました: ${formatErr(err)}`);
    }
  }

  // ─── Wave 36: visit × ボタン削除ハンドラ ────────────────────────
  const handleDeleteVisit = async (visitId: string, patientName: string) => {
    const targetVisit = timelineColumns.flatMap((c) => c.visits).find((x) => x.id === visitId);
    // 赤 (完全固定) は注意書きを見せたうえで人手削除を許す (PO 決定 2026-08-09)。
    const lockedNote = targetVisit?.movability === 'locked' ? '\n⚠ これは完全固定です。' : '';
    if (
      !window.confirm(`${patientName} の訪問を削除しますか？${lockedNote}\n(固定枠は保持されます)`)
    )
      return;
    try {
      await deleteVisitMut.mutateAsync({ id: visitId, cascadeFixedVisit: false });
      toast.success(`${patientName} の訪問を削除しました`);
    } catch (err) {
      toast.error(`削除に失敗: ${formatErr(err)}`);
    }
  };

  // ─── Phase G-40: 「週を生成」 / 「自動スタッフ割付」 / 「全面最適化」 / 「プール投入」 は
  //     page 側 (Card 1) へ移設済. ここでは mutation 中の pending 状態のみ props で受け取る. ───

  // ─── 患者スケジュール詳細ダイアログ (固定枠 vs 今週 + 個別反映) ───
  const [patientDetailId, setPatientDetailId] = useState<string | null>(null);
  // プール由来クリックか否か. true のとき詳細ダイアログ内に「プール投入の提案」
  // セクションを表示する (テーブル/週ビュー由来の通常クリックでは出さない =
  // 配置済み患者で重い diff-add を毎回走らせないため).
  const [patientDetailPoolMode, setPatientDetailPoolMode] = useState(false);
  // Wave Next 1 H5: useMemo は値メモ化用途. ハンドラは useCallback が正解.
  const handleOpenPatientDetail = useCallback((pid: string) => {
    setPatientDetailPoolMode(false);
    // W-5b: 直行フラグの取り残し防止 (非プール経路では常に自動展開しない)。
    setPatientDetailAutoOvercapacity(false);
    // W-14: 詰まり解消の自動探索フラグも非プール経路ではリセットする。
    setPatientDetailAutoUnblock(false);
    setPatientDetailId(pid);
  }, []);
  // 保留プールの患者カードクリック専用. プール投入提案セクションを有効化して開く.
  // W-5b: 定員超過候補まで自動展開するか (BulkPoolInsertDialog done 画面からの直行専用).
  const [patientDetailAutoOvercapacity, setPatientDetailAutoOvercapacity] = useState(false);
  // W-14: 詰まり解消探索を自動発火するか (同 done 画面「ずらせば入る手を探せます」導線).
  const [patientDetailAutoUnblock, setPatientDetailAutoUnblock] = useState(false);
  const handleOpenPoolPatientDetail = useCallback(
    (pid: string, opts?: { autoOvercapacity?: boolean; autoUnblock?: boolean }) => {
      setPatientDetailPoolMode(true);
      setPatientDetailAutoOvercapacity(opts?.autoOvercapacity ?? false);
      setPatientDetailAutoUnblock(opts?.autoUnblock ?? false);
      setPatientDetailId(pid);
    },
    [],
  );
  const handleClosePatientDetail = useCallback(() => {
    setPatientDetailId(null);
    setPatientDetailPoolMode(false);
    setPatientDetailAutoOvercapacity(false);
    setPatientDetailAutoUnblock(false);
  }, []);

  // 案1融合 (PO確定 2026-08-09): 患者マスタの「空き提案を見る」からの deep link。
  // /schedule?proposePatient={id} で開くと、その患者の提案ダイアログ (プール投入
  // 提案セクション有効) を直接開く。1 回だけ発火し、URL からは消す (戻る対策)。
  const proposeHandledRef = useRef(false);
  useEffect(() => {
    if (proposeHandledRef.current) return;
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    const pid = params.get('proposePatient');
    if (!pid) return;
    proposeHandledRef.current = true;
    handleOpenPoolPatientDetail(pid);
    params.delete('proposePatient');
    const qs = params.toString();
    window.history.replaceState(null, '', window.location.pathname + (qs ? `?${qs}` : ''));
  }, [handleOpenPoolPatientDetail]);

  // ─── Phase G-41 起源: 主要ボタン群を本 panel Row 1 に再収容 (現在は 週生成/新規患者登録/診断/最適化/週次ガイド) ───
  //   page 側 (Card 1) に置いた G-40 構成から戻し、 mutation/state/dialog を全部 panel 内で抱える.
  //   pending 中の `isProcessing` は二次操作 (固定枠戻 / 一斉未割当) の多重実行抑止にも利用する.
  const generateWeekMut = useGenerateWeekOnly();
  const assignStaffOnlyMut = useAssignStaffOnly();
  // Phase G-91: 確認レビューフローのダイアログ (連続 / 性別).
  const [assignWarningOpen, setAssignWarningOpen] = useState(false);
  const [reviewItems, setReviewItems] = useState<ReviewItem[]>([]);
  const [reviewApplying, setReviewApplying] = useState(false);
  // Wave N-2: 体制上不可避な連続のお知らせ (自動確定済み).
  const [autoCommittedNotices, setAutoCommittedNotices] = useState<AutoCommittedNotice[]>([]);
  // W-11: 性別制約を満たす候補ゼロで残った違反の警告 (手動調整が必要・承認不可).
  const [unresolvedWarnings, setUnresolvedWarnings] = useState<UnresolvedGenderWarning[]>([]);
  // NG スタッフ: NG 候補ゼロで残った違反 / 2 名体制 secondary の制約違反 (承認不可).
  const [unresolvedNgWarnings, setUnresolvedNgWarnings] = useState<UnresolvedNgWarning[]>([]);
  const [secondaryConstraintWarnings, setSecondaryConstraintWarnings] = useState<
    SecondaryConstraintWarning[]
  >([]);
  // 4段ソルバ Stage 2: マネージャー動員のお知らせ (確定済み).
  const [managerMobilizedNotices, setManagerMobilizedNotices] = useState<StageAssignmentNotice[]>(
    [],
  );
  // v2.0 新Stage 3: 拠点をまたぐ応援の警告 (確定済み).
  const [crossOfficeNotices, setCrossOfficeNotices] = useState<CrossOfficeNotice[]>([]);
  // v2.0 新Stage 3: 応援による入れ替えの報告 (確定済み).
  const [rescueSwapNotices, setRescueSwapNotices] = useState<RescueSwapNotice[]>([]);
  // プール一括投入ダイアログ (W-2). PoolOverviewPane の「一括投入」ボタンから開く.
  const [bulkPoolInsertOpen, setBulkPoolInsertOpen] = useState(false);
  // スケジュール健康診断ダイアログ (Schedule Advisor Phase 1).
  const [scheduleHealthOpen, setScheduleHealthOpen] = useState(false);
  // 範囲最適化ダイアログ (scope-optimization W1-W2).
  const [scopeOptimizeOpen, setScopeOptimizeOpen] = useState(false);
  // 健康診断からの導線用の範囲プリセット (ツールバーから開くときは null = 手動選択).
  const [scopeOptimizeInitialScope, setScopeOptimizeInitialScope] = useState<{
    weekdays: number[] | null;
    courseCodes: string[] | null;
  } | null>(null);
  // 健康診断の行が属する拠点 (全拠点表示でも対策計算へ引き継ぐ。処方箋フロー).
  const [scopeOptimizeInitialOfficeId, setScopeOptimizeInitialOfficeId] = useState<string | null>(
    null,
  );
  // P3-⑥: 週次ガイドダイアログ (案内のみ・実行ボタンなし).
  const [weeklyRitualGuideOpen, setWeeklyRitualGuideOpen] = useState(false);
  // 青ピン廃止 (BP-3): 「週を生成」は空の週でだけ押せる。押したら型から作る件数を
  // 確認ダイアログで見せる (件数は dry_run で取得)。
  const [generateWeekConfirmOpen, setGenerateWeekConfirmOpen] = useState(false);
  const [generateToAdd, setGenerateToAdd] = useState<number | null>(null);
  const generatePreviewMut = useGenerateWeekPreview();
  // 「週を作る」ダイアログ (固定訪問から生成 / 前の週をコピー・copy-week-design-2026-09-30.md)。
  const [makeWeekOpen, setMakeWeekOpen] = useState(false);
  const isProcessing = generateWeekMut.isPending || assignStaffOnlyMut.isPending;

  // 週生成の実処理 (mutation)。即実行と確認ダイアログの「再実行する」の両方から呼ぶ。
  const runGenerateWeek = async () => {
    try {
      const res = await generateWeekMut.mutateAsync({
        iso_year: isoYear,
        iso_week: isoWeek,
        office_id: officeId,
      });
      toast.success(`週次 visits を生成しました (visits=${res.visits_created})`);
    } catch (err) {
      toast.error(`週の生成に失敗しました: ${formatErr(err)}`);
    }
  };

  // 予定が入っている週では生成できない (取消の記録は数えない)。BE も 409 で同じ理由を返す。
  const generateBlockedReason = weekVisits.some((v) => v.status === 'planned')
    ? '予定が入っている週では生成できません。先に『この週を空にする』を押してください'
    : null;

  const handleGenerateWeek = () => {
    if (!canEdit) {
      toast.warning('編集権限がありません');
      return;
    }
    if (generateBlockedReason) {
      toast.warning(generateBlockedReason);
      return;
    }
    void (async () => {
      try {
        const res = await generatePreviewMut.mutateAsync({ isoYear, isoWeek, officeId });
        setGenerateToAdd(res.to_add);
        setGenerateWeekConfirmOpen(true);
      } catch (err) {
        toast.error(`週の生成の確認に失敗しました: ${formatErr(err)}`);
      }
    })();
  };

  const handleConfirmGenerateWeek = async () => {
    setGenerateWeekConfirmOpen(false);
    await runGenerateWeek();
  };

  // 「週を作る」: 作り方 (固定訪問から生成 / 前の週をコピー) はダイアログで選ぶ。
  const handleOpenMakeWeek = () => {
    if (!canEdit) {
      toast.warning('編集権限がありません');
      return;
    }
    setMakeWeekOpen(true);
  };
  // 写す先は今週以降だけ (§4-2)。今週の月曜 (ローカル) より前の週ならコピーを選べない。
  const isPastWeekForCopy = useMemo(() => {
    const now = new Date();
    const thisMonday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    thisMonday.setDate(thisMonday.getDate() - ((thisMonday.getDay() + 6) % 7));
    return weekStart.getTime() < thisMonday.getTime();
  }, [weekStart]);

  const handleCopied = (res: CopyWeekResult) => {
    const parts = [
      `${weekRangeLabel(res.source_week_start)} の週から ${res.created} 件を写しました`,
    ];
    if (res.filled > 0) parts.push(`固定訪問から ${res.filled} 件を補いました`);
    if (res.replaced > 0) parts.push(`今あった ${res.replaced} 件を置き換えました`);
    toast.success(parts.join('。'));
    if (res.differs_from_preview) {
      const e = res.expected_counts;
      const a = res.actual_counts;
      toast.warning(
        '確認画面の件数と、実際に写した件数が違いました（その間に週の内容が変わった可能性があります）。' +
          (e
            ? `確認画面: 写す ${e.copy_count}・補う ${e.fill_count}・置き換え ${e.replace_count} → 実際: 写す ${a.copy_count}・補う ${a.fill_count}・置き換え ${a.replace_count}。`
            : '') +
          '盤面をご確認ください。',
      );
    }
    if (res.needs_manual_staff.length > 0) {
      toast.warning(
        `担当を手で付ける必要がある訪問が ${res.needs_manual_staff.length} 件あります（コースなしで入れました）。「担当なし」から割り当ててください。`,
      );
    }
    if (res.assign_result) {
      presentAssignResult(res.assign_result);
    } else {
      toast.info('担当はまだ入っていません。「自動スタッフ割当」で割り当ててください。');
    }
  };

  // 「コピー前に戻す」: この週の一番新しい保存が「コピー直前」で、まだ戻しておらず、
  // 置き換えのコピー (足すだけの週は戻せない) で、今の週に打刻が無いときだけ出す
  // (その後に取り込みなどで保存が重なっていたら、連携画面の一覧から戻す)。
  // 仕組みは連携画面の「取り込み前に戻す」と同じ (スナップショットの復元)。
  const weekSnapshotsQuery = useInboundSnapshots(canEdit ? weekStartStr : null);
  const latestSnapshot = weekSnapshotsQuery.data?.snapshots?.[0] ?? null;
  const copySnapshot =
    latestSnapshot?.kind === 'copy_week' &&
    !latestSnapshot.restoredAt &&
    latestSnapshot.copyMode !== 'add_only' &&
    !weekSnapshotsQuery.data?.hasCheckins
      ? latestSnapshot
      : null;
  const copySnapshotLabel = useMemo(() => {
    if (!copySnapshot) return '';
    const t = new Date(copySnapshot.createdAt);
    return `${t.getMonth() + 1}/${t.getDate()} ${t.getHours()}:${String(t.getMinutes()).padStart(2, '0')}`;
  }, [copySnapshot]);
  const restoreSnapshotMut = useRestoreInboundSnapshot();
  const handleUndoCopy = async () => {
    if (!copySnapshot) return;
    const label = copySnapshotLabel;
    if (
      !window.confirm(
        `${weekRangeLabel(weekStartStr)} の週を「${label} 時点（コピー前）」の状態に戻しますか？
` +
          'この週の今の訪問はすべて置き換えられます（コピーの後に変えた内容も戻ります）。この操作は「戻る」の対象外です。',
      )
    )
      return;
    try {
      const r = await restoreSnapshotMut.mutateAsync({ snapshotId: copySnapshot.id });
      toast.success(`コピー前の状態に戻しました（${r.restored} 件）`);
    } catch (err) {
      toast.error(`戻せませんでした: ${formatErr(err)}`);
    }
  };

  const handleAssignStaff = async () => {
    if (!canEdit) {
      toast.warning('編集権限がありません');
      return;
    }
    try {
      const res = await assignStaffOnlyMut.mutateAsync({
        iso_year: isoYear,
        iso_week: isoWeek,
        office_id: officeId,
      });
      presentAssignResult(res);
    } catch (err) {
      toast.error(`自動スタッフ割当に失敗しました: ${formatErr(err)}`);
    }
  };

  // 自動スタッフ割当の結果 (レビュー・お知らせ・警告) を出す。「自動スタッフ割当」ボタンと
  // 「週を作る → 前の週をコピー」(続けて自動割当) の両方から使う。
  const presentAssignResult = (res: AssignStaffOnlyResponse) => {
    // Wave N-2 / W-11 / 4段ソルバ v2.0: 確認レビューフロー＋お知らせ＋残留違反＋Stage通知を統合処理。
    //   - review_items (要承認) / auto_committed_notices (確定済みお知らせ) /
    //     unresolved_warnings (性別候補ゼロの残留違反・要手動調整) /
    //     manager_mobilized_notices (Stage 2 動員) /
    //     cross_office_notices (新Stage 3 拠点跨ぎ救援・警告) /
    //     rescue_swap_notices (新Stage 3 入れ替え報告) のいずれかが
    //     1 件以上あればダイアログを開く。
    //   - toast:
    //       review あり                   → warning (不可避/残留/Stage件数を追記)
    //       review 0 + notices等あり      → warning (「確認してください」で誤誘導しない)
    //       すべて 0                      → success のみ (従来どおり)
    const items = res.review_items ?? [];
    const notices = res.auto_committed_notices ?? [];
    const unresolved = res.unresolved_warnings ?? [];
    const mobilized = res.manager_mobilized_notices ?? [];
    const crossOffice = res.cross_office_notices ?? [];
    const swaps = res.rescue_swap_notices ?? [];
    // NG スタッフ (patient-ng-staff-design.md §5): NG 残留 / secondary 制約違反.
    const unresolvedNg = res.unresolved_ng_warnings ?? [];
    const secondaryConstraints = res.secondary_constraint_warnings ?? [];
    if (
      items.length > 0 ||
      notices.length > 0 ||
      unresolved.length > 0 ||
      unresolvedNg.length > 0 ||
      secondaryConstraints.length > 0 ||
      mobilized.length > 0 ||
      crossOffice.length > 0 ||
      swaps.length > 0
    ) {
      setReviewItems(items);
      setAutoCommittedNotices(notices);
      setUnresolvedWarnings(unresolved);
      setUnresolvedNgWarnings(unresolvedNg);
      setSecondaryConstraintWarnings(secondaryConstraints);
      setManagerMobilizedNotices(mobilized);
      setCrossOfficeNotices(crossOffice);
      setRescueSwapNotices(swaps);
      setAssignWarningOpen(true);
      if (items.length > 0) {
        const suffixParts: string[] = [];
        if (notices.length > 0)
          suffixParts.push(`体制上不可避の連続 ${notices.length} 件は確定済み`);
        if (unresolved.length > 0)
          suffixParts.push(`性別制約を満たせない残留 ${unresolved.length} 件`);
        if (unresolvedNg.length > 0)
          suffixParts.push(`NGスタッフを避けられない残留 ${unresolvedNg.length} 件`);
        if (secondaryConstraints.length > 0)
          suffixParts.push(`2名体制の2人目未確定 ${secondaryConstraints.length} 件`);
        if (mobilized.length > 0)
          suffixParts.push(`マネージャー動員 ${mobilized.length} 件確定済み`);
        if (crossOffice.length > 0)
          suffixParts.push(`拠点をまたぐ応援 ${crossOffice.length} 件確定済み`);
        if (swaps.length > 0) suffixParts.push(`入れ替え ${swaps.length} 件`);
        const suffix = suffixParts.length > 0 ? `（うち${suffixParts.join('・')}）` : '';
        toast.warning(
          `自動スタッフ割当が完了しました (確定 ${res.courses_assigned} 件)。` +
            `レビューが必要なコースが ${items.length} 件あります。${suffix}`,
        );
      } else {
        // review は 0 だが notices / 残留違反 / Stage 通知があるため「問題なし」に見せない。
        const parts: string[] = [];
        if (notices.length > 0)
          parts.push(`体制上不可避の連続 ${notices.length} 件を自動確定しました`);
        if (unresolved.length > 0)
          parts.push(`性別制約を満たせない残留が ${unresolved.length} 件あります`);
        if (unresolvedNg.length > 0)
          parts.push(`NGスタッフを避けられない残留が ${unresolvedNg.length} 件あります`);
        if (secondaryConstraints.length > 0)
          parts.push(
            `2名体制の2人目が性別制限やNGスタッフに該当しているコースが ${secondaryConstraints.length} 件あります`,
          );
        if (mobilized.length > 0)
          parts.push(`マネージャー動員 ${mobilized.length} 件を自動確定しました`);
        if (crossOffice.length > 0)
          parts.push(`拠点をまたぐ応援 ${crossOffice.length} 件を自動確定しました`);
        if (swaps.length > 0) parts.push(`応援による入れ替えが ${swaps.length} 件あります`);
        toast.warning(
          `自動スタッフ割当が完了しました (確定 ${res.courses_assigned} 件)。` +
            `${parts.join('。')}。内容をご確認ください。`,
        );
      }
    } else {
      toast.success(`自動スタッフ割当が完了しました (確定 ${res.courses_assigned} 件)`);
    }
  };

  // ─── 担当 dropdown 変更 (PATCH /courses/{id}) ───────────────────
  const updateCourseMut = useUpdateCourse();

  // Phase G-91 (修正1): レビュー承認カードを apply する (= 専用 endpoint 1 回呼び出し).
  // 従来の PATCH /courses ループ (assigned_staff_id のみ) を廃し、
  // POST /apply-staff-review を 1 回呼ぶ。 BE が自動割付と同一の _persist 経由で
  // VSA INSERT / course_status / primary・secondary 同期 / 2 名体制 を全て反映する
  // (= apply 済コースの visit が未割当表示になるリグレッションを解消)。
  // 旧 trainee companion 注入は新人同行 Phase 2 で撤去済み。
  // 監査はミドルウェアが POST を自動記録する。
  const applyStaffReviewMut = useApplyStaffReview();

  // Phase G-91 (修正5): 部分失敗時は成功済 course を reviewItems から除去し、
  // 失敗分のみ残す (= 再 apply で成功分を二重反映しない)。
  const handleApplyReview = async (approvedList: ApprovedReviewItem[]) => {
    if (!canEdit) {
      toast.warning('編集権限がありません');
      return;
    }
    if (approvedList.length === 0) {
      setAssignWarningOpen(false);
      return;
    }
    setReviewApplying(true);
    try {
      const res = await applyStaffReviewMut.mutateAsync({
        iso_year: isoYear,
        iso_week: isoWeek,
        items: approvedList.map((a) => ({
          course_id: a.course_id,
          staff_id: a.candidate_staff_id,
          // NG スタッフ: BE の管理者お知らせ (§7-3) 判定用に理由を同送 (旧 BE は無視).
          reason: a.reason,
          also_violates: a.also_violates,
        })),
      });
      // 承認した course のうち成功したものを抽出 (= partner 自動補完分は無視)。
      const approvedIds = new Set(approvedList.map((a) => a.course_id));
      const succeededIds = new Set(
        res.results.filter((r) => r.ok && approvedIds.has(r.course_id)).map((r) => r.course_id),
      );
      const failedCount = approvedList.length - succeededIds.size;
      if (failedCount === 0) {
        toast.success(`レビュー内容を割り当てました (${approvedList.length} 件)`);
        setAssignWarningOpen(false);
        setReviewItems([]);
        setAutoCommittedNotices([]);
        setUnresolvedWarnings([]);
      } else {
        // 成功した course のみ reviewItems から除去する (= 失敗分 + 未承認分は残す)。
        // 未承認カードを誤って消さないよう、 succeeded だけを取り除く。
        setReviewItems((prev) => prev.filter((i) => !succeededIds.has(i.course_id)));
        toast.error(
          `一部の割り当てに失敗しました (成功 ${succeededIds.size} / 失敗 ${failedCount})`,
        );
      }
    } catch (err) {
      toast.error(`割り当てに失敗しました: ${formatErr(err)}`);
    } finally {
      setReviewApplying(false);
    }
  };

  // NG スタッフ / 性別制限に抵触する担当変更の確認ダイアログ (§7-2 acknowledge 方式).
  // BE が 422 `constraint_confirmation_required` を返したら、 内容を提示して
  // OK なら acknowledge_constraint_warnings: true を足して同じ PATCH を再送する。
  const [constraintConfirm, setConstraintConfirm] = useState<{
    courseId: string;
    staffId: string | null;
    warnings: ConstraintWarning[];
  } | null>(null);

  // 戻り値 (週空間 A1): 反映が成功したら true。422確認フローへ回った/失敗は false
  // (呼び出し側が「休みの日に貼った」警告トースト等を成功時だけ出すために使う)。
  // opGroupId (A2後段): 曜日移動+担当付替を 1 操作グループ = 「戻る」1回にするため
  // 呼び出し側から渡せる (省略時は単独操作として自動発行)。
  const handleChangeAssignedStaff = async (
    courseId: string,
    staffId: string | null,
    acknowledge = false,
    opGroupIdArg?: string,
  ): Promise<boolean> => {
    if (!canEdit) {
      toast.warning('編集権限がありません');
      return false;
    }
    try {
      const opGroupId = opGroupIdArg ?? crypto.randomUUID();
      await updateCourseMut.mutateAsync({
        id: courseId,
        patch: {
          assigned_staff_id: staffId,
          op_group_id: opGroupId,
          ...(acknowledge ? { acknowledge_constraint_warnings: true } : {}),
        },
      });
      invalidateOpLog(isoYear, isoWeek);
      setConstraintConfirm(null);
      toast.success(staffId ? '担当を更新しました' : '担当を未割当にしました');
      return true;
    } catch (err) {
      // 422 + 構造化 detail なら「確認して通す」フローへ (ブロックではない)。
      const detail =
        err instanceof ApiError && err.status === 422
          ? parseConstraintConfirmationDetail(err.body)
          : null;
      if (detail && !acknowledge) {
        setConstraintConfirm({ courseId, staffId, warnings: detail.warnings });
        return false;
      }
      const msg =
        err instanceof ApiError
          ? `${err.status} ${err.message}`
          : err instanceof Error
            ? err.message
            : '不明なエラー';
      setConstraintConfirm(null);
      toast.error(`担当の更新に失敗しました: ${msg}`);
      return false;
    }
  };

  // ─── 週空間 A1 (weekly-space-design.md §4): コースパレット + 貼り付け DnD ───

  // ドラッグ中 payload (盤面のドロップ可能セルのハイライト用・コース/訪問共通)。
  const [courseDrag, setCourseDrag] = useState<BoardDragState | null>(null);

  // ─── 週空間 Phase E「今週の運転席」(week-cockpit-design.md §3 結線) ───
  // 同期バー (SyncBar) で選択中の差分 1 件。盤面/タイムラインのゴーストの素。
  const [cockpitMarker, setCockpitMarker] = useState<CockpitMarker | null>(null);
  /** スタッフ入れ替え (氏名 ⠿ DnD) の確認ダイアログ。 */
  const [staffSwap, setStaffSwap] = useState<StaffSwapPayload | null>(null);
  const [staffSwapRunning, setStaffSwapRunning] = useState(false);
  /** 実行中フラグの同期版 (二重起動ガード・state 反映を待たない)。 */
  const staffSwapRunningRef = useRef(false);
  /** 急な休み: 代替候補パネル (スタッフ × 日)。 */
  const [offPanel, setOffPanel] = useState<{ staffId: string; date: string } | null>(null);
  /**
   * ＋訪問（任意日付の訪問追加）モーダル。`null` = 閉じている。
   * `initial` は開いた入口ごとの初期値（ツールバーからは空・行ボタンからは日付＋担当・
   * 曜日移動メニューからは「その週を変える」固定）。
   */
  const [addVisitState, setAddVisitState] = useState<{
    initial?: AddVisitAnywhereInitial;
  } | null>(null);
  /** ＋訪問の結果画面 (§3-3 ⑤ 部分失敗の列挙)。 */
  const [addVisitResult, setAddVisitResult] = useState<{
    patientName: string;
    rows: AddVisitResultRow[];
    /** 「元に戻す」で undo する週 (op-log は週ごとのスタック・H4)。 */
    undoWeeks: { isoYear: number; isoWeek: number }[];
  } | null>(null);
  const [addVisitSubmitting, setAddVisitSubmitting] = useState(false);
  /** 「📐 型も変える…」= ChangeScopeChoice の 2 択ダイアログ。 */
  const [masterScopeVisit, setMasterScopeVisit] = useState<TimelineVisit | null>(null);
  const [masterScope, setMasterScope] = useState<ChangeScopeValue>('pattern');
  /** 「🧾 カイポケのサービス内容に合わせる…」= 訪問単位の上書きダイアログ (§2)。 */
  const [serviceContentVisit, setServiceContentVisit] = useState<TimelineVisit | null>(null);
  /**
   * タイムラインでクリックした訪問。盤面 (リスト) は行そのものがメニューの
   * トリガーになるが、タイムラインのバーは絶対配置なので、選択中の 1 件を
   * 盤面上部のチップとして出し、そこにメニューをぶら下げる。
   */
  const [timelineMenuVisit, setTimelineMenuVisit] = useState<TimelineVisit | null>(null);
  /**
   * ●未送信の突合キー (同期バーが供給)。null = まだ数えていない
   * =「送信済みか未送信か分からない」— 断定せず「同期バーで確認」と出す。
   */
  const [unsentKeys, setUnsentKeys] = useState<Set<string> | null>(null);
  /** 盤面を操作したら同期バーに未送信を数え直させる (加算するだけ)。 */
  const [syncReloadKey, setSyncReloadKey] = useState(0);

  // ─── 「担当なし」からの投入提案 (Phase 2-B/2-C) ────────────────────────
  // 設計 `docs/plans/unassigned-suggestions-design.md`。自動計算はしない
  // (保留プールの「効果を表示」と同じ on-demand) — ツールバーの「◎ 提案を見る」
  // かコース帯のバッジを押したときだけ BE を叩く。
  /** `${templateId}:${weekday}` → 'calc' / {ok:n}。 */
  const [suggestionBadges, setSuggestionBadges] = useState<SuggestionBadgeMap>(
    () => new Map<string, SuggestionBadgeState>(),
  );
  /** 開いているコース提案ポップオーバー。 */
  const [suggestCourse, setSuggestCourse] = useState<{
    courseId: string;
    weekday: number;
    label: string;
    anchorEl: HTMLElement | null;
  } | null>(null);
  /** 2-D: 候補行 hover 中のスタッフ (盤面/タイムラインの行を光らせる)。 */
  const [highlightStaffId, setHighlightStaffId] = useState<string | null>(null);
  /** 割当実行中 (ポップオーバーのボタン二度押し防止)。 */
  const [suggestApplying, setSuggestApplying] = useState(false);
  const fetchAssignCandidates = useAssignCandidatesFetcher();

  // 当該週の全スタッフ休み/時間変更 (全員分を見られる人・セル網掛け + 貼り付け警告)。
  const weekOverridesQuery = useWeekStaffOverrides(isoYear, isoWeek, viewAll);
  const offByStaffWeekday = useMemo(() => {
    // 1 セル 1 件前提: DB は UNIQUE(staff, iso_year, iso_week, weekday) で
    // 同日複数 override を許さない (models/staff.py)。この制約を緩める場合は
    // 値を配列化してバッジ/警告も複数表示に変えること (レビュー指摘)。
    const m = new Map<string, WeekOverrideRead>();
    for (const o of weekOverridesQuery.data ?? []) {
      m.set(`${o.staff_id}:${o.weekday}`, o);
    }
    return m;
  }, [weekOverridesQuery.data]);

  // `${templateId}:${weekday}` → course_id (assignedStaffByTemplateWeekday と同じ
  // 突合ロジック・未割当コースも含む)。盤面のコース帯チップのドラッグ元解決に使う。
  const courseIdByTemplateWeekday = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of courses) {
      const tpl = templates.find(
        (t) =>
          t.office_id === c.office_id &&
          (t.label || '').trim().slice(0, 1).toUpperCase() === String(c.code).toUpperCase(),
      );
      if (tpl) m.set(`${tpl.id}:${c.weekday}`, c.id);
    }
    return m;
  }, [courses, templates]);

  const courseMoveWeekdayMut = useCourseMoveWeekdayWeekOnly();

  /** セル間のコースドロップ = 今週のコース担当変更 (+A2後段: 曜日跨ぎは丸ごと移動)。 */
  const handleCourseDropOnStaff = async (courseId: string, staffId: string, weekday: number) => {
    setCourseDrag(null);
    const course = courses.find((c) => c.id === courseId);
    if (!course) return;
    const staff = staffMap.get(staffId);
    if (staff?.is_trainee) {
      toast.error('新人はコース担当にできません（同行で割り当ててください）');
      return;
    }
    const crossWeekday = course.weekday !== weekday;
    const needReassign = course.assigned_staff_id !== staffId;
    if (!crossWeekday && !needReassign) return;

    // 曜日移動 + 担当付替を 1 操作グループにまとめる (「戻る」1回で両方戻る)。
    const opGroupId = crypto.randomUUID();

    if (crossWeekday) {
      // A2後段: コース丸ごと別曜日へスライド (今週のみ・担当は付いたまま)。
      try {
        const res = await courseMoveWeekdayMut.mutateAsync({
          course_id: courseId,
          to_weekday: weekday,
          op_group_id: opGroupId,
        });
        invalidateOpLog(isoYear, isoWeek);
        const wdLabel = '月火水木金土'[weekday] ?? '';
        toast.success(
          `コースを${wdLabel}曜へ移動しました（今週のみ・訪問 ${res.visits_moved} 件）`,
        );
        for (const w of res.warnings) toast.warning(w);
      } catch (err) {
        toast.error(`コースの曜日移動に失敗しました: ${formatErr(err)}`);
        return;
      }
    }

    let ok = true;
    if (needReassign) {
      ok = await handleChangeAssignedStaff(courseId, staffId, false, opGroupId);
    }
    // 休みの日への貼り付けは「行うが隠さず知らせる」(§4-2・ブロックしない)。
    const off = offByStaffWeekday.get(`${staffId}:${weekday}`);
    if (ok && off) {
      toast.warning(
        `${staff?.name ?? 'このスタッフ'}さんはこの日「${off.type}」の予定です。担当を確認してください`,
      );
    }
  };

  /** パレットへのドロップ = 担当解除 (未割当へ戻す・今週のみ)。
   *  コース行の担当が空でも、セル帯から掴んだ場合 (fromStaffId あり) は
   *  訪問の個別解除でフォールバックする (handleCourseBandUnassign と同じ整理)。 */
  const handleCourseUnassignDrop = (courseId: string, fromStaffId?: string) => {
    setCourseDrag(null);
    const course = courses.find((c) => c.id === courseId);
    if (course?.assigned_staff_id) {
      void handleChangeAssignedStaff(courseId, null);
      return;
    }
    if (fromStaffId) {
      const visitIds = weekVisits
        .filter((v) => (v.course_id ?? null) === courseId)
        .map((v) => v.id);
      void handleCourseBandUnassign({
        courseId,
        staffId: fromStaffId,
        weekday: course?.weekday ?? 0,
        visitIds,
      });
      return;
    }
    toast.info('このコースは既に未割当です');
  };

  // ─── 週空間 A2 (weekly-space-design.md §4-2): 患者個別の貼り替え ───

  const visitAssignMut = useVisitAssignStaffWeek();

  /** 訪問 1 件の担当変更 (共通実体)。NG/性別 422 は確認ダイアログ経由で再送。 */
  const doAssignVisitStaff = async (
    visitId: string,
    staffId: string | null,
    opts: { acknowledge?: boolean; silent?: boolean; opGroupId?: string } = {},
  ): Promise<boolean> => {
    const { acknowledge = false, silent = false, opGroupId } = opts;
    try {
      const res = await visitAssignMut.mutateAsync({
        visit_id: visitId,
        staff_id: staffId,
        op_group_id: opGroupId ?? crypto.randomUUID(),
        ...ackFlag(acknowledge),
      });
      invalidateOpLog(isoYear, isoWeek);
      // H2: 担当が動けば「誰が引き受けられるか」も ●未送信 も変わる。
      // 提案キャッシュ/バッジの破棄はここに畳んである (invalidateCockpitBoard)。
      invalidateCockpitBoard();
      if (res.changed && !silent) {
        toast.success(
          staffId
            ? 'この訪問の担当を付け替えました（今週のみ）'
            : 'この訪問を未割当に戻しました（今週のみ）',
        );
      }
      return res.changed;
    } catch (err) {
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          async () => {
            await doAssignVisitStaff(visitId, staffId, { ...opts, acknowledge: true });
          },
          ASSIGN_CONSTRAINT_TEXT,
        )
      ) {
        return false;
      }
      toast.error(`担当の付け替えに失敗しました: ${formatErr(err)}`);
      return false;
    }
  };

  /**
   * コース帯の一括解除 (×ボタン/パレット戻しの共通実体)。
   * ①コース行の担当がこの行スタッフなら course 解除 (伝播で visits も外れる)。
   * ②それ以外 (取込由来 = courses.assigned_staff_id が空/別人で、visits.primary
   *   だけで帯が出ているケース) は帯の訪問を個別に未割当へ — 従来ここが
   *   無反応だった (PO報告 2026-08-21)。個別解除は 1 op_group にまとめ
   *   「戻る」1 回で復元できるようにする。
   */
  const handleCourseBandUnassign = async (args: {
    courseId: string | null;
    staffId: string;
    weekday: number;
    visitIds: string[];
  }) => {
    setCourseDrag(null);
    const course = args.courseId ? courses.find((c) => c.id === args.courseId) : undefined;
    if (course?.assigned_staff_id && course.assigned_staff_id === args.staffId) {
      await handleChangeAssignedStaff(course.id, null);
      return;
    }
    // フォールバック: この帯 (このスタッフ行) の訪問を個別に未割当へ。
    const targets = args.visitIds.filter((id) => {
      const v = visitById.get(id);
      if (!v) return false;
      return (
        ((v as { primary_staff_id?: string | null }).primary_staff_id ?? null) === args.staffId
      );
    });
    if (targets.length === 0) {
      toast.info('解除できる担当が見つかりませんでした（既に未割当の可能性があります）');
      return;
    }
    const opGroupId = crypto.randomUUID();
    let done = 0;
    for (const id of targets) {
      const ok = await doAssignVisitStaff(id, null, { silent: true, opGroupId });
      if (ok) done += 1;
    }
    if (done > 0) {
      toast.success(`${done} 件の訪問を未割当に戻しました（今週のみ）`);
    }
  };

  /** 盤面セルへの訪問ドロップ = その訪問だけ今週の担当付け替え (+A2後段: 曜日跨ぎ移動)。 */
  const handleVisitDropOnStaff = async (visitId: string, staffId: string, weekday: number) => {
    setCourseDrag(null);
    const v = weekVisits.find((x) => x.id === visitId);
    if (!v) return;
    const vPrimary = (v as { primary_staff_id?: string | null }).primary_staff_id ?? null;
    const vWd = v.visit_date ? (new Date(`${v.visit_date}T00:00:00`).getDay() + 6) % 7 : null;
    const crossWeekday = vWd !== null && vWd !== weekday;
    if (!crossWeekday && vPrimary === staffId) return;
    const staff = staffMap.get(staffId);
    if (staff?.is_trainee) {
      toast.error('新人は担当にできません（同行で割り当ててください）');
      return;
    }

    const opGroupId = crypto.randomUUID();

    if (crossWeekday) {
      // A2後段: 同時刻のまま別曜日へ (visit-move-week-only)。移動先コースは BE が
      // 解決し、コースが変わる場合の NG/性別は 422 確認フローで通す。
      const startHM = (v.start_time ?? '').slice(0, 5);
      if (!startHM || vWd === null) {
        toast.error('この訪問の開始時刻が不明なため移動できません');
        return;
      }
      const doMove = async (acknowledge: boolean): Promise<boolean> => {
        try {
          const res = await visitMoveWeekOnlyMut.mutateAsync({
            iso_year: isoYear,
            iso_week: isoWeek,
            patient_id: v.patient_id,
            old_weekday: vWd,
            old_start_time: startHM,
            new_weekday: weekday,
            new_start_time: startHM,
            // 移動先の曜日の同じコースへ (無いと course_id が元の曜日のまま残る)。
            ...(courseTemplateByCourseId.get(v.course_id ?? '')
              ? { new_course_template_id: courseTemplateByCourseId.get(v.course_id ?? '') }
              : {}),
            op_group_id: opGroupId,
            ...ackFlag(acknowledge),
          });
          invalidateOpLog(isoYear, isoWeek);
          if (res.visits_moved === 0) {
            toast.warning('移動対象の訪問が見つかりませんでした');
            return false;
          }
          const wdLabel = '月火水木金土'[weekday] ?? '';
          toast.success(`${wdLabel}曜 ${startHM} へ移動しました（今週のみ）`);
          return true;
        } catch (err) {
          if (
            !acknowledge &&
            placementConstraintConfirm.capture(
              err,
              async () => {
                if (await doMove(true)) {
                  await doAssignVisitStaff(visitId, staffId, { opGroupId, silent: true });
                }
              },
              {
                title: '確認して移動しますか？',
                description:
                  '移動先コースの担当がこの患者様の NG スタッフ / 性別制限に該当します。内容を確認のうえ移動します。',
                confirmLabel: '移動する',
              },
            )
          ) {
            return false;
          }
          toast.error(`移動に失敗しました: ${formatErr(err)}`);
          return false;
        }
      };
      if (!(await doMove(false))) return;
      // 移動後、行スタッフに合わせて個別付替 (同一グループ =「戻る」1回)。
      await doAssignVisitStaff(visitId, staffId, { opGroupId, silent: true });
    } else {
      const ok = await doAssignVisitStaff(visitId, staffId, { opGroupId });
      if (!ok) return;
    }

    const off = offByStaffWeekday.get(`${staffId}:${weekday}`);
    if (off) {
      toast.warning(
        `${staff?.name ?? 'このスタッフ'}さんはこの日「${off.type}」の予定です。担当を確認してください`,
      );
    }
  };

  /** パレットへの訪問ドロップ = その訪問だけ未割当へ戻す。 */
  const handleVisitUnassignDrop = (visitId: string) => {
    setCourseDrag(null);
    const v = weekVisits.find((x) => x.id === visitId);
    if (!v) return;
    const vPrimary = (v as { primary_staff_id?: string | null }).primary_staff_id ?? null;
    if (vPrimary === null) return;
    void doAssignVisitStaff(visitId, null);
  };

  // ─────────────────────────────────────────────────────────────────────
  // 週空間 Phase E「今週の運転席」の結線 (docs/plans/week-cockpit-design.md §3)
  //
  // 憲法1: ここから出る操作はすべて「今週だけ」。マスタ (PFV/テンプレ/イベント
  // 既定) を触るのは「📐 型も変える…」で 'pattern' を選んだときだけ。
  // ─────────────────────────────────────────────────────────────────────

  const queryClient = useQueryClient();
  const visitCancelWeekMut = useVisitCancelWeek();
  const visitServiceOverrideMut = useVisitServiceOverride();
  const eventCancelWeekMut = useEventCancelWeek();
  const createVisitMut = useGuardedMutation(useCreateVisit());
  // ＋訪問（任意日付）: 提案 = propose-slots / 型の保存 = 患者を実行時に渡せる版。
  const proposeSlotsMut = useGuardedMutation(useProposeSlots());
  const confirmFixedVisitsMut = useConfirmFixedVisits();
  // 🛌 休みにする: 休みの登録 + その日の担当の引き受けを 1 リクエストで
  // (PO 決定 2026-08-23 — 「戻る」1 回で全部戻すため)。
  const staffOffWeekMut = useStaffOffWeek();

  const weekStartIso = useMemo(() => format(weekStart, 'yyyy-MM-dd'), [weekStart]);

  /**
   * 週を切り替えたら、前の週に対して開いていた作業状態を捨てる。
   * (代替候補パネル / タイムラインで選択中の訪問 / ＋訪問ダイアログ /
   *  同期バーのゴースト・未送信集計は、どれも「その週の話」)。
   */
  useEffect(() => {
    setOffPanel(null);
    setTimelineMenuVisit(null);
    setAddVisitState(null);
    setAddVisitResult(null);
    setMasterScopeVisit(null);
    setCockpitMarker(null);
    setUnsentKeys(null);
    setStaffSwap(null);
    setStaffSwapRunning(false);
    staffSwapRunningRef.current = false;
    // 別の週へ移ったら「確認して通す」待ちも捨てる (待っているキューは
    // onAbort 経由で中止される)。
    // フック戻り値のオブジェクトは毎レンダー新品なので、**安定な reset 関数**
    // だけを依存に取る (オブジェクトを取ると毎レンダー実行され、開いた直後の
    // 確認ダイアログを閉じてしまう)。
    resetConstraintConfirm();
  }, [weekStartIso, resetConstraintConfirm]);

  /** JST の「今日」(BE の過去日ガードと同じ Asia/Tokyo 基準)。 */
  const todayIsoJst = useMemo(
    () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date()),
    [],
  );

  /** 0=月..5=土 → その週の実日付 (YYYY-MM-DD)。 */
  const isoOfWeekday = useCallback(
    (weekday: number) => format(addDays(weekStart, weekday), 'yyyy-MM-dd'),
    [weekStart],
  );

  /**
   * 盤面操作の後始末 (§8): op-log + visits / courses / staff-events。
   * 各 mutation の onSuccess でも失効させているが、複数 API を跨ぐ操作
   * (休み+付け替え等) の取りこぼしを防ぐため最後にもう一度まとめて呼ぶ。
   */
  const invalidateCockpitBoard = useCallback(() => {
    invalidateOpLog(isoYear, isoWeek);
    void queryClient.invalidateQueries({ queryKey: ['visits'] });
    void queryClient.invalidateQueries({ queryKey: ['courses'] });
    void queryClient.invalidateQueries({ queryKey: ['staff', 'events'] });
    // 休み (staff_weekly_override) は週一括の別キー。useCreateOverride は
    // ['staff-overrides', staffId] しか失効させないため、盤面の網掛けが
    // 古いままになる (weekStaffOverridesKey = ['staff-overrides-week', ...])。
    void queryClient.invalidateQueries({ queryKey: ['staff-overrides-week'] });
    // 盤面が変われば ●未送信 も変わる。同期バーに数え直させる。
    setSyncReloadKey((k) => k + 1);
    // 盤面が 1 件でも動けば「誰が引き受けられるか」は変わる (設計 §6)。
    // 訪問の付替・休み・時刻移動・undo/redo・カイポケ取込 — 盤面を触る経路は
    // すべてここを通るので、提案の破棄もここに畳んで**取りこぼしを無くす**。
    // `refetchType:'none'` = 印を付けるだけ (閉じかけの画面で再取得させない)。
    void queryClient.invalidateQueries({
      queryKey: [ASSIGN_CANDIDATES_KEY],
      refetchType: 'none',
    });
    setSuggestionBadges((prev) =>
      prev.size === 0 ? prev : new Map<string, SuggestionBadgeState>(),
    );
  }, [queryClient, invalidateOpLog, isoYear, isoWeek]);

  /** テンプレ id → 「拠点 コース」表記。 */
  const cockpitCourseLabel = useCallback(
    (templateId: string): string | null => {
      const tpl = templates.find((t) => t.id === templateId);
      if (!tpl) return null;
      return `${officeNameById.get(tpl.office_id) ?? ''} ${tpl.label}`.trim();
    },
    [templates, officeNameById],
  );

  /**
   * 盤面/タイムラインに渡す訪問。`overviewVisits` に運転席で要る
   * `status`(今週だけ取消) と `course_label` を足しただけ (他タブには影響しない)。
   */
  const cockpitVisits = useMemo<TimelineVisit[]>(
    () =>
      overviewVisits.map((v) => ({
        ...v,
        status: (visitById.get(v.id) as { status?: string | null } | undefined)?.status ?? null,
        course_label: cockpitCourseLabel(v.course_template_id),
        // 🧾 バッジ用 (mig 0078)。盤面用の型には無いので visits API から引く。
        kaipoke_service_override: serviceOverrideByVisitId.get(v.id) ?? null,
      })),
    [overviewVisits, visitById, cockpitCourseLabel, serviceOverrideByVisitId],
  );

  // ─── 職員の 1 日の件数 (schedule-unit-switch-design-2026-10-21.md §3・D6〜D8) ───
  /** 同行 (訪問の accompaniments[] と旧 secondary_staff_id)。件数とは別に「＋同行 n」で数える。 */
  const companionRefs = useMemo(() => {
    const out: DayCountCompanion[] = [];
    for (const v of weekVisits) {
      for (const a of visitAccompaniments(v)) out.push({ staffId: a.staff_id, visitId: v.id });
      const second = (v as { secondary_staff_id?: string | null }).secondary_staff_id;
      if (second) out.push({ staffId: second, visitId: v.id });
    }
    return out;
  }, [weekVisits]);
  /** 2 名体制の組 → 盤面と同じ並び (visitsByGroupId = コースの記号の順) の訪問 id。 */
  const orderedGroupMembers = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const [gid, arr] of visitsByGroupId)
      m.set(
        gid,
        arr.map((v) => v.id),
      );
    return m;
  }, [visitsByGroupId]);
  const staffDayCounts = useMemo(
    () =>
      countStaffDays(cockpitVisits, {
        assignedStaffByTemplateWeekday,
        companions: companionRefs,
        orderedGroupMembers,
      }),
    [cockpitVisits, assignedStaffByTemplateWeekday, companionRefs, orderedGroupMembers],
  );
  /**
   * 同行の薄いカード (D8): `${staffId}:${weekday}` → その職員が同行する訪問。
   * 元の訪問は担当の行にそのまま出る (ここは読むだけ・動かせない)。
   */
  const companionVisitsByCell = useMemo(() => {
    const byId = new Map(cockpitVisits.map((v) => [v.id, v]));
    const m = new Map<string, TimelineVisit[]>();
    const seen = new Set<string>();
    for (const c of companionRefs) {
      const v = byId.get(c.visitId);
      if (!v || !isCountedVisit(v)) continue;
      if (resolveVisitRowKey(v, assignedStaffByTemplateWeekday) === c.staffId) continue;
      const dedupe = `${c.staffId}:${v.id}`;
      if (seen.has(dedupe)) continue;
      seen.add(dedupe);
      const key = staffDayCountKey(c.staffId, v.weekday);
      const arr = m.get(key) ?? [];
      arr.push(v);
      m.set(key, arr);
    }
    for (const arr of m.values()) {
      arr.sort((a, b) => (a.start_time ?? '').localeCompare(b.start_time ?? ''));
    }
    return m;
  }, [cockpitVisits, companionRefs, assignedStaffByTemplateWeekday]);

  /**
   * 盤面の「候補判定に効く形」の指紋 (H2 の取りこぼし対策)。
   *
   * 提案 (assign-candidates) は **担当・時刻・曜日・状態** から候補を出すので、
   * それらが 1 つでも動けばバッジは古い。呼び出し側で失効させて回るやり方だと、
   * 自分の関数を通らない経路 (同期バーの ⇩ 取込 apply・undo/redo・別タブの変更を
   * 拾った再取得) を取りこぼす。データ側の変化を単一の信号にして、
   * **どの経路で変わっても必ず捨てる**。
   */
  const cockpitBoardSignature = useMemo(
    () =>
      cockpitVisits
        .map(
          (v) =>
            `${v.id}:${v.weekday}:${v.primary_staff_id ?? ''}:${v.start_time ?? ''}:${v.end_time ?? ''}:${v.status ?? ''}`,
        )
        .sort()
        .join('|'),
    [cockpitVisits],
  );

  /**
   * ●未送信の訪問 id / イベント id。同期バーが供給したキー集合を、盤面の
   * 実データに突き合わせて解決する。null = まだ数えていない (断定しない)。
   */
  const unsentVisitIds = useMemo<Set<string> | null>(() => {
    if (!unsentKeys) return null;
    const s = new Set<string>();
    for (const v of cockpitVisits) {
      const key = unsentVisitKey(
        isoOfWeekday(v.weekday),
        (v.start_time ?? '').slice(0, 5),
        v.patient_name ?? '',
      );
      if (unsentKeys.has(key)) s.add(v.id);
    }
    return s;
  }, [unsentKeys, cockpitVisits, isoOfWeekday]);

  const unsentEventIds = useMemo<Set<string> | null>(() => {
    if (!unsentKeys) return null;
    const s = new Set<string>();
    for (const [, events] of staffEventsByStaff) {
      for (const ev of events) if (unsentKeys.has(unsentEventKey(ev.id))) s.add(ev.id);
    }
    return s;
  }, [unsentKeys, staffEventsByStaff]);

  /** 訪問 + イベントをまとめた id 集合 (タイムラインのバーは両方を描く)。 */
  const unsentBarIds = useMemo<Set<string> | null>(() => {
    if (unsentVisitIds == null && unsentEventIds == null) return null;
    return new Set([...(unsentVisitIds ?? []), ...(unsentEventIds ?? [])]);
  }, [unsentVisitIds, unsentEventIds]);

  /** ある訪問が ●未送信 か (null = まだ分からない)。 */
  const isVisitUnsent = useCallback(
    (visitId: string): boolean | null => (unsentVisitIds ? unsentVisitIds.has(visitId) : null),
    [unsentVisitIds],
  );

  /** 当週の固定イベント (source='fixed')。「全員（固定）」帯の材料。 */
  const fixedWeekEvents = useMemo<CockpitEventRead[]>(() => {
    const out: CockpitEventRead[] = [];
    for (const [, events] of staffEventsByStaff) {
      for (const ev of events) if (ev.source === 'fixed') out.push(ev);
    }
    return out;
  }, [staffEventsByStaff]);

  /**
   * 盤面 (StaffWeekBoard) へ渡すイベント。固定イベントは最上段の
   * 「全員（固定）」帯が担当するので、セル側からは外す (二重表示を防ぐ)。
   */
  const boardEventsByStaff = useMemo(() => {
    const m = new Map<string, CockpitEventRead[]>();
    for (const [staffId, events] of staffEventsByStaff) {
      m.set(
        staffId,
        events.filter((ev) => ev.source !== 'fixed'),
      );
    }
    return m;
  }, [staffEventsByStaff]);

  /** 出所チップの集計 (Row 2)。訪問の source + 固定イベント件数。 */
  const cockpitSourceCounts = useMemo(() => {
    let pattern = 0;
    let weekOnly = 0;
    let imported = 0;
    for (const v of cockpitVisits) {
      // 今週だけ取消した訪問は「この週の予定」ではないので数えない。
      if (v.status === 'cancelled') continue;
      const src = v.source ?? 'auto';
      // 'manual_cancel' = 今週だけ取消 (BE 付与)。取消は上で除外済みだが、
      // 取消解除の途中状態などで残っても「今週だけ」系として数える。
      if (src === 'manual_week' || src === 'manual_cancel') weekOnly += 1;
      else if (src === 'import' || src === 'kaipoke') imported += 1;
      else pattern += 1;
    }
    return {
      pattern,
      weekOnly,
      imported,
      // 固定イベントも「今週だけ外した」分は数えない。
      fixed: fixedWeekEvents.filter((ev) => ev.cancelled_at == null).length,
    };
  }, [cockpitVisits, fixedWeekEvents]);

  /** 氏名 → staff_id (突合 CSV には氏名しか無いのでゴーストの宛先解決に使う)。 */
  const staffIdByName = useMemo(() => {
    const m = new Map<string, string>();
    for (const s of allStaff) m.set(s.name, s.id);
    return m;
  }, [allStaff]);

  const staffNameById = useMemo(() => {
    const m = new Map<string, string>();
    for (const s of allStaff) m.set(s.id, s.name);
    return m;
  }, [allStaff]);

  /**
   * ゴーストの盤面索引 (選択中の 1 件だけ)。`toMarkersByCell` は既存 UI との
   * 互換のため `ReconcileMarkersByCell` を返すが、中身は `CockpitMarker`
   * (kind 付き) なので盤面用に絞り戻す。
   */
  const cockpitMarkersByCell = useMemo(
    () => (cockpitMarker ? (toMarkersByCell([cockpitMarker]) as CockpitMarkersByCell) : null),
    [cockpitMarker],
  );

  /** タイムライン用のゴースト (同じマーカーを行/時刻の形へ)。 */
  const cockpitTimelineMarkers = useMemo<TimelineMarker[]>(() => {
    const mk = cockpitMarker;
    if (!mk) return [];
    const anchor = mk.after ?? mk.before;
    if (!anchor) return [];
    return [
      {
        action: mk.action,
        externalId: mk.externalId,
        title: mk.title,
        start: anchor.start,
        end: anchor.end,
        beforeStart: mk.before?.start ?? null,
        beforeEnd: mk.before?.end ?? null,
        staffId: mk.after?.staff_id ?? mk.before?.staff_id ?? null,
        beforeStaffId: mk.before?.staff_id ?? null,
        weekday: weekdayOfIso(anchor.date),
        kind: mk.kind,
        patientName: mk.patient_name ?? null,
        courseLabel: mk.course_label ?? null,
      },
    ];
  }, [cockpitMarker]);

  /** 訪問メニューの担当候補 (在籍スタッフ)。 */
  const cockpitStaffOptions = useMemo(
    () => allStaff.filter((s) => s.status === 'active').map((s) => ({ id: s.id, name: s.name })),
    [allStaff],
  );

  /** 訪問の「今週だけ取消 / 取消をやめる」(§2-2)。 */
  const handleVisitCancelWeek = useCallback(
    async (visit: TimelineVisit, cancel: boolean) => {
      try {
        await visitCancelWeekMut.mutateAsync({
          visit_id: visit.id,
          cancel,
          op_group_id: crypto.randomUUID(),
        });
        invalidateCockpitBoard();
        toast.success(
          cancel
            ? `${visit.patient_name ?? 'この訪問'} を今週だけ取消しました（毎週の型は変わりません）`
            : `${visit.patient_name ?? 'この訪問'} の取消をやめました`,
          { cancel: { label: '元に戻す', onClick: () => void handleUndo() } },
        );
      } catch (err) {
        toast.error(`${cancel ? '今週だけの取消' : '取消の解除'}に失敗しました: ${formatErr(err)}`);
      }
    },
    [visitCancelWeekMut, invalidateCockpitBoard, handleUndo],
  );

  /**
   * 「この訪問だけカイポケのサービス内容に合わせる」(§2 / mig 0078)。
   * `serviceContent === null` は解除 = 自動判定 (区分 × 職員1の資格) へ戻す。
   * マスタ (患者の区分 / スタッフの資格) には触れない。
   */
  const handleVisitServiceOverride = useCallback(
    async (visit: TimelineVisit, serviceContent: string | null) => {
      try {
        await visitServiceOverrideMut.mutateAsync({
          visit_id: visit.id,
          service_content: serviceContent,
          op_group_id: crypto.randomUUID(),
        });
        invalidateCockpitBoard();
        toast.success(
          serviceContent
            ? `${visit.patient_name ?? 'この訪問'} のサービス内容を「${serviceContent}」に合わせました`
            : `${visit.patient_name ?? 'この訪問'} のサービス内容の上書きを解除しました`,
          { cancel: { label: '元に戻す', onClick: () => void handleUndo() } },
        );
      } catch (err) {
        toast.error(`サービス内容の変更に失敗しました: ${formatErr(err)}`);
      }
    },
    [visitServiceOverrideMut, invalidateCockpitBoard, handleUndo],
  );

  /**
   * 訪問 1 件の **開始時刻** を今週だけ動かす (visit-move-week-only)。
   *
   * 曜日跨ぎの移動はこの経路から外した (2026-09-07 レビュー L2)。移動先コースを
   * 決めないまま曜日を跨ぐと旧曜日のコース ID が残る (§1 欠陥 3) ため、曜日移動は
   * ＋訪問モーダル（提案でコースを決める）に一本化してある (§3-4 C)。
   * 担当も変える場合は呼び出し側が同じ op_group_id で assign を続けて呼ぶ。
   */
  const moveVisitWeekOnly = useCallback(
    async (
      visit: TimelineVisit,
      toStartHM: string,
      opGroupId: string,
      acknowledge = false,
      // 職員の週タイムラインから曜日をまたいで落としたときだけ (同じ時刻でも曜日は動かす)。
      toWeekday?: number,
      /**
       * 制約の確認 (422) を通して送り直し、動いたあとに続ける処理 (担当の付け替え)。
       * 確認を挟むと呼び出し側の続きは走らないので、ここで引き継ぐ。
       */
      afterAcknowledged?: () => Promise<void>,
    ): Promise<boolean> => {
      const crossWeekday = toWeekday !== undefined && toWeekday !== visit.weekday;
      const oldStart = (visit.start_time ?? '').slice(0, 5);
      if (!oldStart) {
        toast.error('この訪問の開始時刻が不明なため移動できません');
        return false;
      }
      try {
        const res = await visitMoveWeekOnlyMut.mutateAsync({
          iso_year: isoYear,
          iso_week: isoWeek,
          patient_id: visit.patient_id,
          old_weekday: visit.weekday,
          old_start_time: oldStart,
          new_weekday: toWeekday ?? visit.weekday,
          new_start_time: toStartHM,
          // 曜日をまたぐときは移動先の曜日の同じコースへ付け替える (無いと course_id が
          // 元の曜日のまま残り、NG/性別の確認も通らない・BE schedule_v2 の move)。
          ...(crossWeekday ? { new_course_template_id: visit.course_template_id } : {}),
          op_group_id: opGroupId,
          ...ackFlag(acknowledge),
        });
        invalidateCockpitBoard();
        if (res.visits_moved === 0) {
          toast.warning('移動対象の訪問が見つかりませんでした');
          return false;
        }
        const wdLabel = crossWeekday ? `${'月火水木金土'[toWeekday] ?? ''}曜 ` : '';
        toast.success(
          `${visit.patient_name ?? 'この訪問'} を ${wdLabel}${toStartHM} へ移動しました（今週のみ）`,
          { cancel: { label: '元に戻す', onClick: () => void handleUndo() } },
        );
        return true;
      } catch (err) {
        if (
          !acknowledge &&
          placementConstraintConfirm.capture(
            err,
            async () => {
              if (await moveVisitWeekOnly(visit, toStartHM, opGroupId, true, toWeekday)) {
                await afterAcknowledged?.();
              }
            },
            MOVE_CONSTRAINT_TEXT,
          )
        ) {
          return false;
        }
        toast.error(`移動に失敗しました: ${formatErr(err)}`);
        return false;
      }
    },
    [
      visitMoveWeekOnlyMut,
      isoYear,
      isoWeek,
      invalidateCockpitBoard,
      placementConstraintConfirm,
      handleUndo,
    ],
  );

  /**
   * タイムラインの DnD (D5): 横=時刻 / 縦=担当。
   * **変わった軸だけ**呼ぶ (toStart===null なら move を呼ばない /
   * toStaffId が無ければ assign を呼ばない)。両方なら同一 op_group_id。
   */
  const handleTimelineVisitMove = async (payload: VisitMovePayload) => {
    const { visit, toStart, toStaffId, toWeekday } = payload;
    const opGroupId = crypto.randomUUID();
    // 曜日をまたぐ処理 (toWeekday) は今は未使用 (入れる部品がない)。曜日をまたぐドラッグ
    // (案 C・A) を後で入れるときのため残す。今の週の 6 段 (案 B) は段の中だけを動かす。
    // 曜日だけ変わったときも move を呼ぶ (時刻は今のまま)。
    const moved = toStart != null || toWeekday !== undefined;
    // 曜日をまたぐとコースが付け替わり、BE は担当をそのコースの担当にする。落とした行の
    // 担当に必ず合わせ直す (部品は曜日が変わると toStaffId を必ず入れる)。同じ組 = 戻る 1 回。
    const assign =
      toStaffId !== undefined
        ? () =>
            doAssignVisitStaff(visit.id, toStaffId, { opGroupId, silent: moved }).then(() => {
              invalidateCockpitBoard();
            })
        : undefined;
    if (moved) {
      const startHM = toStart ?? payload.fromStart;
      const ok = await moveVisitWeekOnly(visit, startHM, opGroupId, false, toWeekday, assign);
      if (!ok) return;
    }
    if (assign) await assign();
    invalidateCockpitBoard();
  };

  /** 固定イベントの「今週だけ外す / 戻す」(§2-3)。 */
  const handleEventExclude = useCallback(
    async (eventId: string, staffId: string, cancel: boolean) => {
      const ev = staffEventsByStaff.get(staffId)?.find((e) => e.id === eventId);
      try {
        await eventCancelWeekMut.mutateAsync({ staff_id: staffId, event_id: eventId, cancel });
        invalidateCockpitBoard();
        toast.success(
          cancel
            ? `${staffNameById.get(staffId) ?? 'この方'} を今週だけ外しました`
            : `${staffNameById.get(staffId) ?? 'この方'} を戻しました`,
        );
        // カイポケ由来のイベントは、らく助側で外してもカイポケには残る
        // (送信の対象外 = 個別業務の削除は別経路)。誤解を生むので必ず知らせる。
        if (cancel && ev?.source === 'kaipoke') {
          toast.warning(
            'このイベントはカイポケ由来です。らく助の盤面から外しましたが、カイポケ側には残ります（カイポケで削除してください）',
          );
        }
      } catch (err) {
        toast.error(`${cancel ? '今週だけ外す' : '戻す'}操作に失敗しました: ${formatErr(err)}`);
      }
    },
    [eventCancelWeekMut, invalidateCockpitBoard, staffEventsByStaff, staffNameById],
  );

  /**
   * 🛌 休みにする (PO 決定 2026-08-23)。
   *
   * 休みの登録とその日の担当の引き受けを **新 API 1 回**で行う。旧実装は
   * ①overrides → ②visit-assign を訪問ごとに呼ぶ 2 段階で、①が op_log の対象外
   * だったため「戻る」で②だけ戻り **休みだけ残る** 半端な状態になっていた。
   * BE が 1 トランザクション + 同一 op_group_id で書くので「戻る」1 回で全部戻る。
   */
  const handleStaffOffWeek = async (
    toStaffId: string | null,
    opts: { opGroupId?: string; acknowledge?: boolean } = {},
  ): Promise<void> => {
    if (!offPanel) return;
    const { opGroupId = crypto.randomUUID(), acknowledge = false } = opts;
    const target = offPanel;
    const name = staffNameById.get(target.staffId) ?? 'このスタッフ';
    const d = parseIsoDate(target.date);
    const dateLabel = `${d.getMonth() + 1}/${d.getDate()}`;
    const toName = toStaffId ? (staffNameById.get(toStaffId) ?? '別のスタッフ') : '担当なし';
    try {
      const res = await staffOffWeekMut.mutateAsync({
        staff_id: target.staffId,
        date: target.date,
        to_staff_id: toStaffId,
        op_group_id: opGroupId,
        ...ackFlag(acknowledge),
      });
      setOffPanel(null);
      invalidateCockpitBoard();
      const moved = res.moved_visit_ids.length;
      const skipped = res.skipped_visit_ids.length;
      // 据え置き分は必ず伝える (「渡したつもり」で実績分が本人に残るのを防ぐ)。
      const skippedNote = skipped > 0 ? `。うち ${skipped}件は打刻済み・完了のため据え置き` : '';
      toast.success(
        moved > 0
          ? `${name}さん ${dateLabel} を休みに。予定 ${moved}件を${toName}へ（今週だけ・戻るで復元）${skippedNote}`
          : `${name}さん ${dateLabel} を休みにしました（今週だけ・戻るで復元）${skippedNote}`,
        { cancel: { label: '元に戻す', onClick: () => void handleUndo() } },
      );
    } catch (err) {
      // NG スタッフ / 性別制限 (§7-2): 確認して通す → **同じ op_group_id** で再送
      // (「戻る」1 回で戻せる 1 手として扱う)。acknowledge 済みでは再捕捉しない。
      if (
        !acknowledge &&
        placementConstraintConfirm.capture(
          err,
          async () => {
            await handleStaffOffWeek(toStaffId, { opGroupId, acknowledge: true });
          },
          OFF_CONSTRAINT_TEXT,
        )
      ) {
        return;
      }
      toast.error(`休みにできませんでした: ${formatErr(err)}`);
    }
  };

  // ─── 訪問単位の担当付け替えランナー (急な休み / スタッフ入れ替え 共通) ───
  //
  // レビュー 2026-08-22 (C1/C2/H1/H3): **コース経路 (PATCH /courses) は使わない**。
  //   ① op_log の inverse がコース更新では訪問の primary_staff_id を戻さない
  //   ② manual_staff_override=True の訪問はコース伝播で動かない = 片側だけ移る
  //   ③ 取消済み・実施済みの訪問まで巻き込む
  // どれも「入れ替えたつもりが片側だけ動く」事故になるので、常に
  // `visit-assign-staff-week` を訪問 1 件ずつ・同一 op_group_id で呼ぶ。

  /** ランナーに積む 1 件。 */
  type AssignQueueItem = { visitId: string; toStaffId: string | null };
  /**
   * ランナーの結末。`aborted` = 確認ダイアログを「やめる」で中止した。
   * `acknowledged` = 途中で NG/性別の確認を通した (= 後続の API にも
   * `acknowledge_constraint_warnings` を引き継いでよい)。確認していないのに
   * 付けると、まだ聞いていない警告を黙って握り潰すことになる。
   */
  type AssignQueueResult = {
    applied: number;
    failed: number;
    aborted: boolean;
    acknowledged: boolean;
  };

  /**
   * 訪問単位の付け替えを順に流す。
   *
   *   - 422 (`constraint_confirmation_required`) → **残りを中断**して確認ダイアログへ。
   *     OK ならその 1 件を acknowledge 付きで再送し、続きを再開する
   *     (opGroupId と途中経過を持ち回るので「戻る」1 回でまとめて戻せる)。
   *     「やめる」/ 週切替なら `onAbort` 経由で `finish({ aborted: true })`。
   *   - 409 (競合) → **そこで打ち切る**。他の誰かが同じ週を触っている状態で
   *     残りを流すと、片側だけ動いた盤面になるため。
   *   - それ以外の失敗 → 件数だけ数えて次へ (トーストは最後に 1 回集約する)。
   *
   * `finish` は成功・中断のどちらでも**ちょうど 1 回**呼ばれる。
   */
  const runAssignQueue = async (
    queue: AssignQueueItem[],
    opGroupId: string,
    finish: (r: AssignQueueResult) => void,
    from = 0,
    ackFirst = false,
    applied0 = 0,
    failed0 = 0,
    acknowledged0 = false,
  ): Promise<void> => {
    let applied = applied0;
    let failed = failed0;
    // 再開 (ackFirst) = 直前に確認ダイアログを「続ける」で通した、ということ。
    const acknowledged = acknowledged0 || ackFirst;
    let touched = false;
    const done = (r: AssignQueueResult) => {
      // op-log は 1 操作グループにつき 1 回失効させれば足りる (ループ内で毎回
      // 呼ぶと「戻る」ボタンの再取得が件数分走る)。
      if (touched) invalidateOpLog(isoYear, isoWeek);
      finish(r);
    };
    for (let i = from; i < queue.length; i += 1) {
      const item = queue[i];
      if (!item) continue;
      const acknowledge = ackFirst && i === from;
      try {
        const res = await visitAssignMut.mutateAsync({
          visit_id: item.visitId,
          staff_id: item.toStaffId,
          op_group_id: opGroupId,
          ...ackFlag(acknowledge),
        });
        touched = true;
        if (res.changed) applied += 1;
      } catch (err) {
        if (
          !acknowledge &&
          placementConstraintConfirm.capture(
            err,
            () => runAssignQueue(queue, opGroupId, finish, i, true, applied, failed, acknowledged),
            ASSIGN_CONSTRAINT_TEXT,
            // 「やめる」/ 週切替で確認を捨てたら、ここまでの結果で締める。
            () => {
              if (touched) invalidateOpLog(isoYear, isoWeek);
              finish({ applied, failed, aborted: true, acknowledged });
            },
          )
        ) {
          // 確認待ちの間も、ここまでに適用した分は盤面へ反映しておく。
          if (touched) invalidateOpLog(isoYear, isoWeek);
          invalidateCockpitBoard();
          return; // 残りは確認 (再開) か中止 (onAbort) のどちらかで決着する
        }
        failed += 1;
        if (err instanceof ApiError && err.status === 409) {
          // 競合。残りを流すと片側だけ動いた盤面になるので打ち切る。
          toast.error('他の操作と競合したため中断しました。画面を更新してやり直してください');
          done({ applied, failed, aborted: true, acknowledged });
          return;
        }
      }
    }
    done({ applied, failed, aborted: false, acknowledged });
  };

  // ─── 「担当なし」からの投入提案 (Phase 2-B・§3 実行は既存 API のみ) ────

  /** 「担当なし」に溜まっているコース帯 1 本。 */
  type UnassignedBand = {
    /** `${templateId}:${weekday}` (バッジ Map のキー)。 */
    key: string;
    templateId: string;
    courseId: string;
    weekday: number;
    label: string;
    /** 付け替えの対象 = planned だけ (BE と同じ規則)。 */
    visits: TimelineVisit[];
  };

  /**
   * その曜日の「担当なし」コース帯を集める。
   * `course_id` が引けない帯 (臨時テンプレ等) は `assign-candidates` の対象を
   * 作れないので外す — 訪問クリックの「1件ずつ」提案 (2-C) が受け皿になる。
   */
  const unassignedBandsFor = useCallback(
    (weekday: number): UnassignedBand[] => {
      const m = new Map<string, UnassignedBand>();
      for (const v of cockpitVisits) {
        if (v.weekday !== weekday) continue;
        if ((v.status ?? 'planned') !== 'planned') continue;
        if (resolveVisitRowKey(v, assignedStaffByTemplateWeekday) !== UNASSIGNED_ROW_KEY) continue;
        const key = `${v.course_template_id}:${weekday}`;
        const cur = m.get(key);
        if (cur) {
          cur.visits.push(v);
          continue;
        }
        const courseId = courseIdByTemplateWeekday.get(key);
        if (!courseId) continue;
        m.set(key, {
          key,
          templateId: v.course_template_id,
          courseId,
          weekday,
          label: v.course_label ?? cockpitCourseLabel(v.course_template_id) ?? 'このコース',
          visits: [v],
        });
      }
      for (const b of m.values()) {
        b.visits.sort((a, z) => (a.start_time ?? '').localeCompare(z.start_time ?? ''));
      }
      return [...m.values()].sort((a, b) => a.label.localeCompare(b.label, 'ja'));
    },
    [cockpitVisits, assignedStaffByTemplateWeekday, courseIdByTemplateWeekday, cockpitCourseLabel],
  );

  /**
   * 週を切り替えたら提案まわりを白紙に戻す (H1)。バッジ・開きっぱなしの
   * ポップオーバー・ハイライトは**その週の盤面に紐づく**ので、持ち越すと
   * 別の週のコースに前の週の人数が出る (誤読) / 消えた帯を指したまま残る。
   * 依存は `weekStartIso` (文字列) — Date は毎レンダー別物になりうる。
   */
  useEffect(() => {
    setSuggestionBadges((prev) =>
      prev.size === 0 ? prev : new Map<string, SuggestionBadgeState>(),
    );
    setSuggestCourse(null);
    setHighlightStaffId(null);
    setSuggestApplying(false);
  }, [weekStartIso]);

  /**
   * H2: 盤面 (担当・時刻・曜日・状態) が動いたら提案を捨てる。指紋が変わった
   * ときだけ走るので、候補を取りに行っただけでは消えない。`invalidateCockpitBoard`
   * を通らない経路 (⇩ 取込 apply・undo/redo・外部要因の再取得) もここで拾う。
   */
  // 依存は指紋**だけ**にする。`queryClient` を deps に入れると、
  // インスタンスを作り直す環境 (テストのラッパ等) で毎レンダー発火し、
  // 出したばかりのバッジを即座に消してしまう。
  const queryClientRef = useRef(queryClient);
  queryClientRef.current = queryClient;
  useEffect(() => {
    setSuggestionBadges((prev) =>
      prev.size === 0 ? prev : new Map<string, SuggestionBadgeState>(),
    );
    void queryClientRef.current.invalidateQueries({
      queryKey: [ASSIGN_CANDIDATES_KEY],
      refetchType: 'none',
    });
  }, [cockpitBoardSignature]);

  /**
   * ツールバーの「◎ 提案を見る」。タイムラインならその日・リストならその週の
   * 担当なしコースを **on-demand** で調べてバッジにする (自動計算はしない)。
   *
   * BE 契約 (2026-08-23 確定): 1 日ぶんは `course_ids` で **1 リクエスト**に
   * まとめ、`whole_ok_by_course[courseId]` を件数に使う (コース数分のファン
   * アウトはしない)。週 (リスト) は曜日ごとに 1 回 = 最大 6 回・直列。
   */
  const handleSeeSuggestions = useCallback(async () => {
    const days = staffDays;
    const byDay = days
      // 当日以前は実績が入っている可能性があり付け替えられない (L5)。
      // 提案を出しても押せないので、そもそも調べない。
      .filter((d) => isoOfWeekday(d) > todayIsoJst)
      .map((d) => ({ day: d, bands: unassignedBandsFor(d) }))
      .filter((x) => x.bands.length > 0);
    if (byDay.length === 0) {
      toast.info(
        days.every((d) => isoOfWeekday(d) <= todayIsoJst)
          ? '当日以前は担当を付け替えられないため、提案は出せません'
          : '担当なしのコースはありません',
      );
      return;
    }
    setSuggestionBadges((prev) => {
      const next = new Map(prev);
      for (const { bands } of byDay) for (const b of bands) next.set(b.key, 'calc');
      return next;
    });
    let failedDays = 0;
    for (const { day, bands } of byDay) {
      try {
        const res = await fetchAssignCandidates({
          date: isoOfWeekday(day),
          course_ids: bands.map((b) => b.courseId),
        });
        setSuggestionBadges((prev) => {
          const next = new Map(prev);
          for (const b of bands) {
            next.set(b.key, { ok: (res.whole_ok_by_course[b.courseId] ?? []).length });
          }
          return next;
        });
      } catch {
        // 失敗は「未計算」へ戻す — 0 名と読ませない (H4: 分からないと言う)。
        failedDays += 1;
        setSuggestionBadges((prev) => {
          const next = new Map(prev);
          for (const b of bands) next.delete(b.key);
          return next;
        });
      }
    }
    if (failedDays > 0) toast.error(`${failedDays} 日ぶんは候補を調べられませんでした`);
  }, [staffDays, unassignedBandsFor, fetchAssignCandidates, isoOfWeekday, todayIsoJst]);

  /** 「◎ 提案を見る」を押せる対象日があるか (L5: 全部が当日以前なら無効)。 */
  const suggestDaysAllPast = useMemo(
    () => staffDays.every((d) => isoOfWeekday(d) <= todayIsoJst),
    [staffDays, isoOfWeekday, todayIsoJst],
  );

  /** バッジ / コース帯クリック → 提案ポップオーバーを開く。 */
  const handleSuggestCourse = useCallback(
    (courseId: string, weekday: number, anchorEl: HTMLElement) => {
      if (isoOfWeekday(weekday) <= todayIsoJst) {
        // L5: 提案を見せても割り当てられない (BE も 422)。理由を言って開かない。
        toast.warning('当日以前は担当を付け替えられません（明日以降の予定のみ）');
        return;
      }
      const band = unassignedBandsFor(weekday).find((b) => b.courseId === courseId);
      setHighlightStaffId(null);
      setSuggestApplying(false);
      setSuggestCourse({ courseId, weekday, label: band?.label ?? 'このコース', anchorEl });
    },
    [unassignedBandsFor, isoOfWeekday, todayIsoJst],
  );

  /** ポップオーバーに出す対象コースの内訳 (件数・時間帯・訪問)。 */
  const suggestBand = useMemo(
    () =>
      suggestCourse
        ? (unassignedBandsFor(suggestCourse.weekday).find(
            (b) => b.courseId === suggestCourse.courseId,
          ) ?? null)
        : null,
    [suggestCourse, unassignedBandsFor],
  );

  /**
   * ◎ の [このコースを割り当てる]。訪問ごとに `visit-assign-staff-week` を
   * 同一 op_group_id で流し (§3)、**完了後に** `PATCH /courses` で
   * `assigned_staff_id` を合わせる (表示の正典・コース経路だけでは付替えない)。
   */
  const handleAssignCourseSuggestion = async (toStaffId: string) => {
    const sel = suggestCourse;
    const band = suggestBand;
    if (!sel || !band || suggestApplying) return;
    const staffName = staffNameById.get(toStaffId) ?? 'この方';
    /** 早期 return も必ずハイライトを消す (M3: 候補行の hover が残らないように)。 */
    const bail = (): void => setHighlightStaffId(null);
    if (isoOfWeekday(sel.weekday) <= todayIsoJst) {
      // L5: BE も 422 で弾く。押せてしまう経路が残っていても最後にここで止める。
      toast.warning('当日以前は担当を付け替えられません（明日以降の予定のみ）');
      bail();
      return;
    }
    if (staffMap.get(toStaffId)?.is_trainee === true) {
      toast.error('新人はコース担当にできません（同行で割り当ててください）');
      bail();
      return;
    }
    if (band.visits.length === 0) {
      setSuggestCourse(null);
      toast.info('割り当てる予定がありません');
      bail();
      return;
    }
    const opGroupId = crypto.randomUUID();
    const queue: AssignQueueItem[] = band.visits.map((v) => ({ visitId: v.id, toStaffId }));
    // L4: 「動いた件数」は BE の `changed` ではなく**送った件数**で数える。
    // 既に同じ担当が入っていた訪問 (changed=false) も、この操作の対象として
    // 引き受けたことに変わりはない。0件と出して「効かなかった」と誤読させない。
    const total = queue.length;
    const undoAction = { cancel: { label: '元に戻す', onClick: () => void handleUndo() } };
    setSuggestApplying(true);
    await runAssignQueue(queue, opGroupId, ({ applied, failed, aborted, acknowledged }) => {
      void (async () => {
        // 訪問が全部通ったときだけコース担当も合わせる (片側だけ動く事故を作らない)。
        // L4: `changed` が全部 false (既に同担当) でも、表示の正典である
        // courses.assigned_staff_id がズレている可能性があるので整合させる。
        const allApplied = !aborted && failed === 0;
        if (allApplied) {
          try {
            await updateCourseMut.mutateAsync({
              id: sel.courseId,
              patch: {
                assigned_staff_id: toStaffId,
                // 「戻る」1 回で訪問もコースもまとめて戻る。
                op_group_id: opGroupId,
                // M2: 直前の訪問付け替えで**実際に確認を通したときだけ**引き継ぐ。
                // 無条件に true にすると、まだ聞いていない警告 (コース経路でしか
                // 出ないもの) を黙って握り潰すことになる。
                ...(acknowledged ? { acknowledge_constraint_warnings: true } : {}),
              },
            });
          } catch (err) {
            toast.warning(
              `コース担当の反映に失敗しました（訪問の付け替えは済んでいます）: ${formatErr(err)}`,
            );
          }
        }
        setSuggestApplying(false);
        setSuggestCourse(null);
        setHighlightStaffId(null);
        // 提案キャッシュとバッジの破棄は invalidateCockpitBoard に畳んである。
        invalidateCockpitBoard();
        if (aborted) {
          toast.warning(
            applied > 0
              ? `割り当てを中止しました（${applied}件は反映済み・「戻る」で戻せます）`
              : '割り当てを中止しました',
            applied > 0 ? undoAction : undefined,
          );
          return;
        }
        if (failed > 0) {
          toast.error(
            applied > 0
              ? `${band.label} の割り当ては ${failed}件失敗しました（${applied}件は反映済み・「戻る」で戻せます）`
              : `${band.label} の割り当てに失敗しました（${failed}件）`,
            applied > 0 ? undoAction : undefined,
          );
          return;
        }
        toast.success(
          `${band.label} ${total}件 を ${staffName}さんへ（今週だけ・戻るで復元）`,
          undoAction,
        );
      })();
    });
  };

  /** 「1件ずつ分けて入れる」= ポップオーバーを閉じて最初の訪問のメニューを開く。 */
  const handleSplitSuggestion = () => {
    const first = suggestBand?.visits[0] ?? null;
    setSuggestCourse(null);
    setHighlightStaffId(null);
    if (first) setTimelineMenuVisit(first);
  };

  // ─── スタッフ入れ替え (氏名 ⠿ DnD / PO 要望 2026-08-22) ───────────────
  //
  // 「その日の 2 人の予定を丸ごと入れ替える」。憲法1 どおり**今週だけ**の操作で、
  // マスタ (PFV/テンプレ) は触らない。付け替えは上のランナー = 常に訪問単位。

  /** 入れ替え 1 人分の内訳。 */
  type StaffSwapSide = {
    /** 実際に動かす訪問 id (生存 = planned のみ・ペア除外後)。 */
    visitIds: string[];
    /** ダイアログに出すコース名 (重複除去前)。 */
    labels: string[];
    /** 2名体制ペアの両脚が当事者 2 人に載っていて対象外にした件数 (M4)。 */
    excludedPairs: number;
    /** その日のイベント件数 (入れ替えないことを注記する)。 */
    events: number;
  };

  /**
   * 入れ替えの下ごしらえ。ダイアログの表示と実行の**単一ソース**。
   * 除外するもの:
   *   - 取消済み / 実施済み (status が planned 以外) = 実績・今週だけの取消は動かさない
   *   - 2名体制ペアで両脚が当事者 2 人に載っているもの (入れ替えても同じ組・M4)
   *   - イベント (訪問ではないので担当付け替えの対象外)
   */
  const buildStaffSwapSide = useCallback(
    (staffId: string, partnerStaffId: string, day: number): StaffSwapSide => {
      const rowKeyOf = (v: TimelineVisit) => resolveVisitRowKey(v, assignedStaffByTemplateWeekday);
      const living = cockpitVisits.filter(
        (v) => v.weekday === day && (v.status ?? 'planned') === 'planned',
      );
      const mine = living.filter((v) => rowKeyOf(v) === staffId);
      const visitIds: string[] = [];
      const labels: string[] = [];
      let excludedPairs = 0;
      for (const v of mine) {
        const gid = (visitById.get(v.id) as { visit_group_id?: string | null } | undefined)
          ?.visit_group_id;
        if (gid) {
          // 2名体制ペア: 相方が当事者のもう一方なら、入れ替えても同じ組に戻るだけ
          // (かつ 2 名体制の検査に無駄に触れる) ので対象外にする。
          const mates = (visitsByGroupId.get(gid) ?? []).filter((m) => m.id !== v.id);
          const pairedWithPartner = mates.some((m) => {
            const mv = cockpitVisits.find((x) => x.id === m.id);
            return mv != null && rowKeyOf(mv) === partnerStaffId;
          });
          if (pairedWithPartner) {
            excludedPairs += 1;
            continue;
          }
        }
        visitIds.push(v.id);
        labels.push(cockpitCourseLabel(v.course_template_id) ?? '臨時');
      }
      const dayIso = isoOfWeekday(day);
      const events = (staffEventsByStaff.get(staffId) ?? []).filter(
        (ev) => ev.date === dayIso && ev.cancelled_at == null,
      ).length;
      return { visitIds, labels, excludedPairs, events };
    },
    [
      cockpitVisits,
      assignedStaffByTemplateWeekday,
      cockpitCourseLabel,
      visitById,
      visitsByGroupId,
      staffEventsByStaff,
      isoOfWeekday,
    ],
  );

  /** 確認ダイアログの中身 (staffSwap が立っている間だけ)。 */
  const staffSwapPlan = useMemo(() => {
    if (!staffSwap) return null;
    const { fromStaffId, toStaffId, day } = staffSwap;
    const a = buildStaffSwapSide(fromStaffId, toStaffId, day);
    const b = buildStaffSwapSide(toStaffId, fromStaffId, day);
    const dateIso = isoOfWeekday(day);
    const fromName = staffNameById.get(fromStaffId) ?? '（不明）';
    const toName = staffNameById.get(toStaffId) ?? '（不明）';
    const notes: string[] = [];
    const blockers: string[] = [];

    const offA = offByStaffWeekday.get(`${fromStaffId}:${day}`);
    const offB = offByStaffWeekday.get(`${toStaffId}:${day}`);
    if (offA) notes.push(`${fromName}さんはこの日「${offA.type}」です`);
    if (offB) notes.push(`${toName}さんはこの日「${offB.type}」です`);

    const skipped = cockpitVisits.filter(
      (v) =>
        v.weekday === day &&
        (v.status ?? 'planned') !== 'planned' &&
        [fromStaffId, toStaffId].includes(resolveVisitRowKey(v, assignedStaffByTemplateWeekday)),
    ).length;
    if (skipped > 0) notes.push(`取消済み・実施済みの訪問 ${skipped} 件は入れ替えません`);

    const pairs = a.excludedPairs + b.excludedPairs;
    if (pairs > 0)
      notes.push(`2名体制でお二人が組んでいる訪問 ${pairs} 件は入れ替えません（同じ組に戻るため）`);

    const events = a.events + b.events;
    if (events > 0) notes.push(`イベント ${events} 件は入れ替えません（訪問だけが対象です）`);

    // 実行不可 (M5 当日以前 / H2 新人)
    if (dateIso <= todayIsoJst)
      blockers.push('当日以前は入れ替えできません（実績が入っている可能性があります）');
    if (
      staffMap.get(fromStaffId)?.is_trainee === true ||
      staffMap.get(toStaffId)?.is_trainee === true
    )
      blockers.push('新人は担当にできません（同行で割り当ててください）');

    return {
      ...staffSwap,
      dateIso,
      fromName,
      toName,
      from: a,
      to: b,
      notes,
      blockers,
      blocked: blockers.length > 0,
      total: a.visitIds.length + b.visitIds.length,
    };
  }, [
    staffSwap,
    buildStaffSwapSide,
    isoOfWeekday,
    offByStaffWeekday,
    staffNameById,
    staffMap,
    cockpitVisits,
    assignedStaffByTemplateWeekday,
    todayIsoJst,
  ]);

  /**
   * 入れ替えの実行。A の当日訪問を B へ・B の当日訪問を A へ (同一 op_group_id)。
   * 実行中はダイアログを開いたまま (ボタンは無効) にして、二重起動を防ぐ。
   */
  const handleStaffSwapConfirm = async () => {
    const plan = staffSwapPlan;
    if (!plan || plan.blocked) return;
    if (staffSwapRunningRef.current) return; // 二重起動ガード (M1)
    const mdLabel = `${format(addDays(weekStart, plan.day), 'M/d')}(${WEEKDAY_LABELS[plan.day] ?? ''})`;
    if (plan.total === 0) {
      // どちらの行にも動かせる訪問が無い = 何もしない (H4)。
      setStaffSwap(null);
      toast.info(`${plan.fromName}・${plan.toName} の ${mdLabel} に入れ替えられる予定がありません`);
      return;
    }
    const queue: AssignQueueItem[] = [
      ...plan.from.visitIds.map((visitId) => ({ visitId, toStaffId: plan.toStaffId })),
      ...plan.to.visitIds.map((visitId) => ({ visitId, toStaffId: plan.fromStaffId })),
    ];
    staffSwapRunningRef.current = true;
    setStaffSwapRunning(true);
    const undoAction = { cancel: { label: '元に戻す', onClick: () => void handleUndo() } };
    await runAssignQueue(queue, crypto.randomUUID(), ({ applied, failed, aborted }) => {
      staffSwapRunningRef.current = false;
      setStaffSwapRunning(false);
      setStaffSwap(null); // 実行が決着してから閉じる
      invalidateCockpitBoard();
      if (aborted) {
        toast.warning(
          applied > 0
            ? `入れ替えを中止しました（${applied} 件は反映済み・「戻る」で戻せます）`
            : '入れ替えを中止しました',
          applied > 0 ? undoAction : undefined,
        );
        return;
      }
      if (failed > 0) {
        toast.error(
          applied > 0
            ? `${plan.fromName}↔${plan.toName} の ${mdLabel} の入れ替えは ${failed} 件失敗しました（${applied} 件は反映済み・「戻る」で戻せます）`
            : `${plan.fromName}↔${plan.toName} の ${mdLabel} の入れ替えに失敗しました（${failed} 件）`,
          applied > 0 ? undoAction : undefined,
        );
        return;
      }
      if (applied === 0) {
        toast.info(`${plan.fromName}・${plan.toName} の ${mdLabel} は変更ありませんでした`);
        return;
      }
      toast.success(
        `${plan.fromName}↔${plan.toName} の ${mdLabel} の予定を入れ替えました（今週だけ・●未送信）`,
        undoAction,
      );
    });
  };

  /** タイムラインの行 (在籍スタッフ。「（担当なし）」は部品側が足す)。 */
  const staffTimelineRows = useMemo<StaffTimelineRow[]>(
    () =>
      [...allStaff]
        .filter((s) => s.status === 'active')
        // スタッフコード順 (PO 要望 2026-08-23)。リスト盤面と同じ並び。
        .sort(compareByStaffCode)
        .map((s) => ({
          staffId: s.id,
          name: s.name,
          office: officeNameById.get(s.primary_office_id ?? '') ?? null,
          off: offByStaffWeekday.get(`${s.id}:${staffTimelineDay}`) ?? null,
          // 新人は担当になれない (同行で割り当てる) → 入れ替えの対象外 (H2)。
          isTrainee: s.is_trainee === true,
        })),
    [allStaff, officeNameById, offByStaffWeekday, staffTimelineDay],
  );

  /**
   * タイムライン先頭の「全員（固定）」帯 (曜日ごとに、その日の固定イベントを重複除去)。
   * 1 日の表は見ている曜日の分、週の 6 段は 6 曜日分を使う。
   * 帯に出すのは、表に出ている職員 (休みでない在籍の方) の全員が持つ固定イベントだけ
   * (`allStaffFixedKeys`・行から外すものと同じ決まり)。一部の人だけのものは各行に出る。
   */
  const staffTimelineFixedBandsByDay = useMemo(
    () =>
      [0, 1, 2, 3, 4, 5].map((wd) => {
        const dayIso = isoOfWeekday(wd);
        const dayRows = staffTimelineRows.map((r) => ({
          ...r,
          off: offByStaffWeekday.get(`${r.staffId}:${wd}`) ?? null,
        }));
        const allFixed = allStaffFixedKeys(dayRows, staffEventsByStaff, dayIso);
        const seen = new Map<string, { start: string; end: string; title: string }>();
        for (const ev of fixedWeekEvents) {
          if (ev.date !== dayIso || ev.cancelled_at) continue;
          const key = fixedEventKey(ev);
          if (!allFixed.has(key)) continue;
          if (!seen.has(key)) {
            seen.set(key, {
              start: ev.start_time.slice(0, 5),
              end: ev.end_time.slice(0, 5),
              title: ev.title,
            });
          }
        }
        return [...seen.values()];
      }),
    [fixedWeekEvents, isoOfWeekday, staffTimelineRows, offByStaffWeekday, staffEventsByStaff],
  );
  const staffTimelineFixedBands = staffTimelineFixedBandsByDay[staffTimelineDay];

  /**
   * 訪問メニュー (VisitActionMenu) の組み立て。盤面 (行がトリガー) と
   * タイムライン (上部チップがトリガー) で同じ結線を使う。
   */
  const renderCockpitVisitMenu = (
    visit: TimelineVisit,
    weekday: number,
    trigger: React.ReactElement,
    defaultOpen = false,
  ): React.ReactNode => {
    {
      const dateIso = isoOfWeekday(weekday);
      const startHM = (visit.start_time ?? '').slice(0, 5);
      return (
        <VisitActionMenu
          visit={{
            id: visit.id,
            patient_name: visit.patient_name ?? '（無名）',
            date: dateIso,
            start_time: startHM,
            end_time: (visit.end_time ?? '').slice(0, 5),
            course_label: visit.course_label ?? null,
            status: visit.status ?? 'planned',
            source: visit.source ?? 'auto',
            staff_id: visit.primary_staff_id ?? null,
            // ●未送信の正は同期バー (unsent-summary)。まだ数えていない間は
            // null = 「同期バーで確認」と出す (✓同期済 と言い切らない)。
            unsent: isVisitUnsent(visit.id),
            // 訪問単位のサービス内容上書き (mig 0078)。cockpitVisits で
            // visits API から載せてある (盤面の 🧾 バッジと同じ値)。
            kaipoke_service_override: visit.kaipoke_service_override ?? null,
          }}
          staffOptions={cockpitStaffOptions}
          isPast={dateIso <= todayIsoJst}
          canEdit={canEdit}
          defaultOpen={defaultOpen}
          onCancelToggle={(cancel) => void handleVisitCancelWeek(visit, cancel)}
          onChangeStaff={(staffId) => void doAssignVisitStaff(visit.id, staffId)}
          onChangeTime={(start) => void moveVisitWeekOnly(visit, start, crypto.randomUUID())}
          // §3-4 C: 曜日移動は「日付 → 提案 → 移動先コース」まで決めるモーダルへ。
          // 反映先は「その週を変える」で固定し、動かす元を**押した訪問に固定**する
          // (H1)。日付と希望担当はモーダル側で選ばせるので渡さない。
          onOpenMoveDialog={() =>
            setAddVisitState({
              initial: {
                patientId: visit.patient_id,
                lockedScope: 'week',
                sourceVisit: {
                  id: visit.id,
                  visit_date: dateIso,
                  start_time: startHM,
                  end_time: (visit.end_time ?? '').slice(0, 5),
                  primary_staff_id: visit.primary_staff_id ?? null,
                  staff_name: visit.primary_staff_id
                    ? (staffNameById.get(visit.primary_staff_id) ?? null)
                    : null,
                  course_id: null,
                  course_label: visit.course_label ?? null,
                  status: visit.status ?? 'planned',
                  source: visit.source ?? 'auto',
                },
              },
            })
          }
          onChangeMaster={() => {
            setMasterScope('pattern');
            setMasterScopeVisit(visit);
          }}
          onChangeServiceContent={() => setServiceContentVisit(visit)}
        >
          {trigger}
        </VisitActionMenu>
      );
    }
  };

  // ─── ＋訪問（任意日付の訪問追加）— add-visit-anywhere-design.md §3 ──────────

  /** モーダルの患者候補 = active 全員（保留プールは先頭・バッジは呼ばれた側で付く）。 */
  const addVisitPatients = useMemo<AddVisitPatientOption[]>(
    () =>
      allPatients
        .filter((p) => isSchedulableStatus(p.status))
        .map((p) => {
          const wp = coerceWeeklyPattern(p.weekly_pattern);
          return {
            id: p.id,
            name: p.name,
            status: p.status,
            primary_office_id: p.primary_office_id ?? null,
            lat: p.lat ?? null,
            lng: p.lng ?? null,
            // 基本の訪問時間 = 所要の初期値 (§3-3 ③・base-visit-minutes-design.md)。
            service_minutes: wp.service_minutes ?? null,
            hint: formatPreferredTimeLabel(wp) || null,
            sex_restriction: normalizePatientSexRestriction(p.sex_restriction),
            requires_multiple_staff:
              (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff === true,
          };
        }),
    [allPatients],
  );

  /** 保留プール（不足あり）の患者 id。候補の先頭に出すための印。 */
  const addVisitPoolIds = useMemo(() => new Set(poolPatients.map((p) => p.id)), [poolPatients]);

  /** モーダルに渡すコーステンプレート（M の解決は呼ばれた側が label で行う）。 */
  const addVisitCourseTemplates = useMemo(
    () => templates.map((t) => ({ id: t.id, label: t.label, office_id: t.office_id })),
    [templates],
  );

  /**
   * (b)「その週を変える」の動かす元候補 = その患者のその週の訪問。
   * 絞り込み（planned・当日以前）はモーダル側が `isMovableSourceVisit` で行う。
   */
  const loadPatientWeekVisits = useCallback(
    async (
      patientId: string,
      targetIsoYear: number,
      targetIsoWeek: number,
    ): Promise<VisitLite[]> => {
      const monday = mondayOfIsoWeek(targetIsoYear, targetIsoWeek);
      const isoOf = (offset: number) => {
        const d = new Date(monday);
        d.setUTCDate(monday.getUTCDate() + offset);
        return d.toISOString().slice(0, 10);
      };
      const qs = new URLSearchParams({
        limit: '500',
        offset: '0',
        week_start: isoOf(0),
        week_end: isoOf(6),
        patient_id: patientId,
      });
      const items = await fetcher<VisitRead[]>(`/api/v1/visits?${qs.toString()}`, {
        accessToken,
        refreshToken,
      });
      return (items ?? []).map((v) => {
        const courseId = v.course_id ?? null;
        const tplId = courseId ? (courseTemplateByCourseId.get(courseId) ?? null) : null;
        return {
          id: v.id,
          visit_date: v.visit_date,
          start_time: (v.start_time ?? '').slice(0, 5),
          end_time: (v.end_time ?? '').slice(0, 5),
          primary_staff_id: v.primary_staff_id ?? null,
          staff_name: v.primary_staff_id ? (staffNameById.get(v.primary_staff_id) ?? null) : null,
          course_id: courseId,
          course_label: tplId ? cockpitCourseLabel(tplId) : null,
          status: v.status ?? 'planned',
          source: v.source ?? 'auto',
        };
      });
    },
    [accessToken, refreshToken, courseTemplateByCourseId, staffNameById, cockpitCourseLabel],
  );

  /**
   * 段階的緩和 2 段目の対象拠点 (PO 決定 11)。
   * 患者の通常の固定訪問行の `sub_office_id` のうち主担当拠点以外。
   */
  const loadPatientSubOfficeIds = useCallback(
    async (patientId: string): Promise<string[]> => {
      const rows = await fetcher<PatientFixedVisitV2Read[]>(
        `/api/v1/patients/${patientId}/fixed-visits?mode=normal`,
        { accessToken, refreshToken },
      );
      const primary = allPatients.find((p) => p.id === patientId)?.primary_office_id ?? null;
      const out = new Set<string>();
      for (const row of rows ?? []) {
        const sub = row.sub_office_id ?? null;
        if (sub && sub !== primary) out.add(sub);
      }
      return Array.from(out);
    },
    [accessToken, refreshToken, allPatients],
  );

  /**
   * H4: 「＋訪問」の「元に戻す」— op-log は **(ユーザー × 週)** ごとのスタックなので、
   * 複数週にまたがる登録は週ごとに undo を投げる（新しい週から）。
   * 400 = その週にはもう戻す操作が無い = ここでは正常（他の週へ進む）。
   */
  const handleUndoWeeks = useCallback(
    async (weeks: { isoYear: number; isoWeek: number }[]) => {
      if (weeks.length === 0) return;
      const ordered = [...weeks].sort((a, b) => b.isoYear - a.isoYear || b.isoWeek - a.isoWeek);
      let undone = 0;
      for (const w of ordered) {
        try {
          await undoMut.mutateAsync({ iso_year: w.isoYear, iso_week: w.isoWeek });
          undone += 1;
        } catch (err) {
          if (err instanceof ApiError && err.status === 400) continue;
          if (err instanceof ApiError && err.status === 409) return;
          toast.error(`操作の取り消しに失敗しました: ${formatErr(err)}`);
          return;
        }
      }
      if (undone === 0) toast.info('これ以上戻せません');
      invalidateCockpitBoard();
    },
    [undoMut, invalidateCockpitBoard],
  );

  /** op-log で戻せる週 (place-and-fix / 移動のみ。型と臨は載らない・H4)。 */
  function undoableWeeksOf(done: AddVisitExecDone[]): { isoYear: number; isoWeek: number }[] {
    const seen = new Set<string>();
    const out: { isoYear: number; isoWeek: number }[] = [];
    for (const d of done) {
      if (d.kind !== 'new' && d.kind !== 'week') continue;
      const key = `${d.item.isoYear}-${d.item.isoWeek}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ isoYear: d.item.isoYear, isoWeek: d.item.isoWeek });
    }
    return out;
  }

  /** 患者名（結果画面・トーストの見出し）。 */
  const addVisitPatientName = useCallback(
    (patientId: string): string => allPatients.find((p) => p.id === patientId)?.name ?? '患者',
    [allPatients],
  );

  /**
   * 計画の実行 (§3-3 ⑤)。日付順に 1 件ずつ・最初の失敗で止め、結果画面に列挙する。
   *
   * NG スタッフ / 性別制限の 422 は確認ダイアログを通し、**止まった 1 件だけ**を
   * acknowledge して再開する（後続の別の日まで黙って通さない・M1）。
   * 自己参照するため関数宣言で書く（useCallback だと自分を呼べない）。
   */
  async function runAddVisitPlan(
    plan: AddVisitPlan,
    opGroupId: string,
    carried: AddVisitResultRow[],
    carriedDone: AddVisitExecDone[],
    startIndex: number,
    acknowledgeIndex: number | undefined,
  ): Promise<void> {
    const result = await executeAddVisitPlan(
      plan,
      {
        placeAndFix: (req) => placeAndFixMut.mutateAsync(req),
        moveWeekOnly: (req) => visitMoveWeekOnlyMut.mutateAsync(req),
        putFixedVisits: (patientId, body) => confirmFixedVisitsMut.mutateAsync({ patientId, body }),
        getFixedVisits: (patientId) =>
          fetcher<PatientFixedVisitV2Read[]>(
            `/api/v1/patients/${patientId}/fixed-visits?mode=normal`,
            { accessToken, refreshToken },
          ),
        createVisit: (body) => createVisitMut.mutateAsync(body),
        // note だけの PATCH。専用フックを足すと既存テストのモックを総取り替えに
        // なるため、他の 1 回きりの読み書きと同じく fetcher を直接使う。
        patchVisitNote: (visitId, note) =>
          fetcher(`/api/v1/visits/${visitId}`, {
            method: 'PATCH',
            body: JSON.stringify({ note }),
            accessToken,
            refreshToken,
          }),
      },
      { opGroupId, acknowledgeIndex, startIndex },
    );

    // 盤面・op-log を最新化 (成功が 1 件でもあれば盤面は変わっている)。
    invalidateCockpitBoard();
    invalidateOpLog(isoYear, isoWeek);

    // 前回までの行に今回の結果を重ねる (再開時に成功済みの日を塗り潰さない)。
    const fresh = buildAddVisitResultRows(result);
    const byKey = new Map(carried.map((r) => [`${r.date}|${r.startHM}`, r]));
    for (const row of fresh) {
      const key = `${row.date}|${row.startHM}`;
      const prev = byKey.get(key);
      if (prev && row.status === 'skipped' && prev.status !== 'skipped') continue;
      byKey.set(key, row);
    }
    const merged: AddVisitResultRow[] = result.ordered.map(
      (item) =>
        byKey.get(`${item.date}|${item.startHM}`) ?? {
          date: item.date,
          startHM: item.startHM,
          minutes: item.minutes,
          courseLabel: item.courseLabel,
          status: 'skipped' as const,
        },
    );
    const allDone = [...carriedDone, ...result.done];
    // 「元に戻す」= op-log の undo。**週ごとのスタック**なので、成功した週を
    // 全部たどる (H4)。型 (pattern) と臨 (new_manual) は op-log に載らない。
    const undoWeeks = undoableWeeksOf(allDone);
    const patientName = addVisitPatientName(plan.patientId);

    const failed = result.failed;
    if (failed && failed.kind === 'constraint') {
      // 確認 → 止まった日だけ acknowledge して再開 (§3-3 NG/性別・M1)。
      const captured = placementConstraintConfirm.capture(
        failed.error,
        async () => {
          await runAddVisitPlan(plan, opGroupId, merged, allDone, failed.index, failed.index);
        },
        PLACE_CONSTRAINT_TEXT,
        // 「やめる」= ここまでの結果を出して終わる。
        () => setAddVisitResult({ patientName, rows: merged, undoWeeks }),
      );
      if (captured) return;
    }

    const successCount = merged.filter(
      (r) =>
        r.status === 'new' ||
        r.status === 'new_manual' ||
        r.status === 'week' ||
        r.status === 'pattern',
    ).length;
    if (failed) {
      toast.error(`${successCount} 件まで登録し、途中で止まりました: ${failed.message}`);
    } else if (successCount > 0) {
      const weekOnly = merged.every((r) => r.status !== 'pattern');
      toast.success(
        weekOnly
          ? `${successCount} 件を登録しました（今週のみ）`
          : `${successCount} 件を登録しました（型も変更しました）`,
        undoWeeks.length > 0
          ? { cancel: { label: '元に戻す', onClick: () => void handleUndoWeeks(undoWeeks) } }
          : undefined,
      );
    }
    setAddVisitResult({ patientName, rows: merged, undoWeeks });
  }

  /** モーダルの「N 件を登録する」。解決するとモーダルが閉じ、結果画面が出る。 */
  const handleAddVisitExecute = async (plan: AddVisitPlan): Promise<void> => {
    setAddVisitSubmitting(true);
    try {
      await runAddVisitPlan(plan, crypto.randomUUID(), [], [], 0, undefined);
    } finally {
      setAddVisitSubmitting(false);
    }
  };

  // ─── 2026-W20: 月-土タブ「リスト表示」用 — Before/After 形式の CourseListItem[] ──
  // 視覚言語を全面最適化の Before/After と統一. 当該曜日に対応するコース群を
  // course_template ベースで時刻昇順に並べた visit リストへ変換する.
  //   - patient.address / weekly_pattern (time_type / preferred_*) / sex_restriction を素直に展開.
  //   - lat/lng で same_address_group_id (= bucket key) を導出.
  //   - 連続する visit の Haversine 距離を distance_to_next_km にセット.
  const weekdayListCourses = useMemo<ScheduleCourseListItem[]>(() => {
    if (weekdayViewMode !== 'list') return [];
    const out: ScheduleCourseListItem[] = [];
    for (const { template, officeName } of courseTablesForActiveDay) {
      const course = findCourseForTemplate({
        template,
        weekday: activeWeekday,
        isoYear,
        isoWeek,
        courses,
      });
      const courseVisits = course ? (visitsByCourse.get(course.id) ?? []) : [];
      // start_time 昇順 (CourseGridVisit.start_slot は HH:MM, 同 slot は visit.id 安定).
      const sorted = [...courseVisits].sort((a, b) => {
        if (a.start_slot !== b.start_slot) return a.start_slot.localeCompare(b.start_slot);
        return a.id.localeCompare(b.id);
      });

      // visit ごとに lat/lng を取得して連続距離 (haversine) を算出.
      const visitsWithCoords = sorted.map((cv) => {
        const p = patientById.get(cv.patient_id);
        const lat = (p as { lat?: number | null } | undefined)?.lat ?? null;
        const lng = (p as { lng?: number | null } | undefined)?.lng ?? null;
        return { cv, patient: p, lat, lng };
      });

      const officeCoord = officeLatLngById.get(template.office_id) ?? null;
      const visits: ScheduleVisitListItem[] = visitsWithCoords.map((row, i, arr) => {
        const { cv, patient, lat, lng } = row;
        // 距離 = 「ここに来るまでの移動距離」(前の患者から。1 人目は拠点から).
        //   distanceMode='to_reach' で WeekdayScheduleCard が全員ぶん表示する。
        let distance: number | null = null;
        if (lat != null && lng != null) {
          if (i === 0) {
            if (officeCoord && officeCoord.lat != null && officeCoord.lng != null) {
              distance = haversineKm({ lat: officeCoord.lat, lng: officeCoord.lng }, { lat, lng });
            }
          } else {
            const prev = arr[i - 1];
            if (prev && prev.lat != null && prev.lng != null) {
              distance = haversineKm({ lat: prev.lat, lng: prev.lng }, { lat, lng });
            }
          }
        }
        const wp = patient?.weekly_pattern as
          | {
              time_type?: string | null;
              preferred_start?: string | null;
              preferred_end?: string | null;
            }
          | null
          | undefined;
        // 2026-W20 後期: 実動時間 = visit.end_time - visit.start_time (分).
        // visitById から元 VisitRead を引いて HH:MM → 分計算する.
        // 失敗時は null (UI 側で表示スキップ).
        const fullVisit = visitById.get(cv.id) ?? null;
        const startMin = fullVisit?.start_time ? toMinutes(fullVisit.start_time) : null;
        const endMin = fullVisit?.end_time ? toMinutes(fullVisit.end_time) : null;
        const durationMin =
          startMin != null && endMin != null && endMin > startMin ? endMin - startMin : null;
        return {
          key: cv.id,
          patient_id: cv.patient_id,
          start_time: cv.start_slot,
          patient_name: cv.patient_name ?? cv.patient_id,
          address: cv.patient_address ?? null,
          area_label: null,
          time_type: wp?.time_type ?? null,
          preferred_start: wp?.preferred_start ?? null,
          preferred_end: wp?.preferred_end ?? null,
          sex_restriction:
            normalizePatientSexRestriction(patient?.sex_restriction as string | null | undefined) ??
            null,
          same_address_group_id: buildSameAddressKey(lat, lng),
          distance_to_next_km: distance,
          duration_min: durationMin,
          // Phase G-21 T4 reviewer C2: list view にも pin 状態を流し込む.
          fixed_visit_id: cv.fixed_visit_id ?? null,
          movability: cv.movability ?? null,
          // 型とのズレ (2026-08-08): 型ズレ表示に必要。
          master_start_time: cv.master_start_time ?? null,
          // T-1L: タイムライン兄弟リスト用の患者性別 (行頭ドット・左色帯).
          patient_sex: (patient?.sex as string | null | undefined) ?? null,
          // G2/G3: 日リストの × (訪問削除) と「今週のみ」チップ (固定昇格) の根拠.
          // 2 人目のコースの写しは消せない (訪問は 1 人目のコースの 1 行)。
          visit_id: cv.pair_linked ? null : cv.id,
          source: cv.source ?? null,
          pair_note: cv.pair_note ?? null,
          pair_linked: cv.pair_linked ?? false,
          // T-6撤去: 旧テーブルの ①/② バッジと「相方: ...」注記を日リストへ移設.
          group_slot_label: cv.group_slot_label,
          partner_location: cv.partner_location ?? null,
          partner_label: cv.partner_label ?? null,
        };
      });

      // Phase G-55: リストモードでも空き時間帯を時刻順 interleave で出すため、
      //   日テーブルと同じ実効定員 (effectiveCapacity) + 空き gap (freeGapsByCourse)
      //   を course 単位で添える。頭数ゲート (満員=非表示) は WeekdayScheduleCard 側で
      //   capacity から判定する (= 共有 freeGaps util と同 semantics)。
      const capMax = effectiveCapacity(
        template,
        activeWeekday,
        staffCountFor(template.office_id, activeWeekday),
        courseCodesMax,
        maxPatientsPerCourse,
      );
      const freeGaps = course ? (freeGapsByCourse.get(course.id) ?? []) : [];

      const plannedVisits = visits.filter(
        (v) => (v as { status?: string | null }).status !== 'cancelled',
      );
      const listStaffName = course?.assigned_staff_id
        ? (staffMap.get(course.assigned_staff_id)?.name ?? null)
        : null;
      // PO 2026-07-09: assigned_staff_id はあるが active 一覧に無い = 削除済み (stale)。
      const listStaffMissing =
        !!course?.assigned_staff_id && !staffMap.has(course.assigned_staff_id);
      out.push({
        key: `${template.id}:${activeWeekday}`,
        title: `${officeName ? `${officeName} ` : ''}${template.label} コース`,
        summary: `${plannedVisits.length}件`,
        visits,
        freeGaps,
        capacity: { filled: plannedVisits.length, max: capMax },
        // T-1L: TimelineDayList のグループ見出し用.
        office_name: officeName ?? null,
        course_code: template.label ?? null,
        staff_name: listStaffName,
        staff_missing: listStaffMissing,
        // 新人同行 (§7.2): コース丸ごと同行バッジ解決用 (resolveCourseId の引数).
        course_template_id: template.id,
        weekday: activeWeekday,
      });
    }
    return out;
  }, [
    weekdayViewMode,
    courseTablesForActiveDay,
    activeWeekday,
    isoYear,
    isoWeek,
    courses,
    visitsByCourse,
    patientById,
    visitById,
    freeGapsByCourse,
    staffCountFor,
    courseCodesMax,
    maxPatientsPerCourse,
    officeLatLngById,
    staffMap,
  ]);

  // ─── T-1: 縦タイムライン用の列データ (schedule-timeline-redesign-design.md) ──
  //   テーブルと同じ per-course データ (visits / freeGaps / capacity) をタイムライン列へ
  //   変換するだけ (表示専用・API 不変)。担当スタッフの sex はアバター色に使う。
  const timelineColumns = useMemo<TimelineCourseColumn[]>(() => {
    if (weekdayViewMode !== 'timeline') return [];
    const out: TimelineCourseColumn[] = [];
    for (const { template, officeName } of courseTablesForActiveDay) {
      const course = findCourseForTemplate({
        template,
        weekday: activeWeekday,
        isoYear,
        isoWeek,
        courses,
      });
      const visits = course ? (visitsByCourse.get(course.id) ?? []) : [];
      const assignedStaff = course?.assigned_staff_id
        ? (staffMap.get(course.assigned_staff_id) ?? null)
        : null;
      // PO 2026-07-09: assigned_staff_id はあるが active 一覧に無い = 削除済み (stale)。
      const assignedStaffMissing =
        !!course?.assigned_staff_id && !staffMap.has(course.assigned_staff_id);
      const capMax = effectiveCapacity(
        template,
        activeWeekday,
        staffCountFor(template.office_id, activeWeekday),
        courseCodesMax,
        maxPatientsPerCourse,
      );
      const freeGaps = course ? (freeGapsByCourse.get(course.id) ?? []) : [];
      const staffEvents = assignedStaff
        ? getStaffEventsForWeekday(assignedStaff.id, activeWeekday, staffEventsByStaff)
        : [];
      out.push({
        key: `${template.id}:${activeWeekday}`,
        template,
        course,
        officeName,
        visits,
        assignedStaff,
        assignedStaffMissing,
        freeGaps,
        capacity: {
          filled: visits.filter((v) => v.status !== 'cancelled').length,
          max: capMax,
        },
        staffEvents,
        // G1: 列ヘッダの担当スタッフ変更 select の選択肢 (テーブルと同じ供給元)。
        staffOptions: staffByOffice.get(template.office_id) ?? [],
      });
    }
    return out;
  }, [
    weekdayViewMode,
    courseTablesForActiveDay,
    activeWeekday,
    isoYear,
    isoWeek,
    courses,
    visitsByCourse,
    staffMap,
    freeGapsByCourse,
    staffEventsByStaff,
    staffCountFor,
    courseCodesMax,
    maxPatientsPerCourse,
    staffByOffice,
  ]);

  // ─── T-1: 現在時刻ライン (表示中の曜日が「今日」のときだけ出す) ──────────
  const timelineNowMinutes = useMemo<number | null>(() => {
    if (weekdayViewMode !== 'timeline') return null;
    const now = new Date();
    // 表示中の曜日の実日付 (週の月曜 + activeWeekday) が今日かどうか。
    const activeDate = addDays(weekStart, activeWeekday);
    const sameDay =
      activeDate.getFullYear() === now.getFullYear() &&
      activeDate.getMonth() === now.getMonth() &&
      activeDate.getDate() === now.getDate();
    if (!sameDay) return null;
    return now.getHours() * 60 + now.getMinutes();
  }, [weekdayViewMode, weekStart, activeWeekday]);

  // ─── T-3: 週タイムラインのコース選択肢 (拠点順・担当名つき) ──────────────
  const weekTimelineOptions = useMemo<WeekTimelineOption[]>(() => {
    const officeOrder = new Map(offices.map((o, i) => [o.id, i]));
    return templates
      .slice()
      .sort((a, b) => {
        const oa = officeOrder.get(a.office_id) ?? 99;
        const ob = officeOrder.get(b.office_id) ?? 99;
        return oa !== ob ? oa - ob : (a.label ?? '').localeCompare(b.label ?? '');
      })
      .map((t) => {
        const officeName = officeNameById.get(t.office_id) ?? '';
        return { templateId: t.id, label: `${officeName}${t.label}` };
      });
  }, [templates, offices, officeNameById]);

  // 週タイムライン (全コース縦積み): コース×曜日の実効定員 (受入可能数)。
  const weekTimelineCapacityByWeekday = useCallback(
    (templateId: string, weekday: number): number => {
      const t = templates.find((tpl) => tpl.id === templateId);
      if (!t) return 0;
      return effectiveCapacity(
        t,
        weekday,
        staffCountFor(t.office_id, weekday),
        courseCodesMax,
        maxPatientsPerCourse,
      );
    },
    [templates, staffCountFor, courseCodesMax, maxPatientsPerCourse],
  );

  // 週タイムライン: そのコース×曜日が開講しているか (週リストの「休」と同じ和集合)。
  // BE は定員 0 の曜日でも Course を作ってしまうので、休へのドロップを断る材料を
  // 列の droppable に載せるために使う (設計 §2-1 Phase 2)。
  const weekTimelineCourseOpen = useCallback(
    (templateId: string, weekday: number): boolean =>
      weekTimelineCapacityByWeekday(templateId, weekday) > 0 ||
      pfvCountFor(templateId, weekday) > 0,
    [weekTimelineCapacityByWeekday, pfvCountFor],
  );

  // 週タイムライン: コース×曜日の担当スタッフ (曜日ごとに担当が異なり得る)。
  // 日ビューヘッダと同じ性別色アバターを出すため name + sex を返す。
  const weekTimelineStaffByWeekday = useCallback(
    (templateId: string, weekday: number): { name: string; sex?: string | null } | null => {
      const staffId = assignedStaffByTemplateWeekday.get(`${templateId}:${weekday}`);
      if (!staffId) return null;
      const staff = staffMap.get(staffId);
      if (!staff) return null;
      return { name: staff.name, sex: (staff as { sex?: string | null }).sex ?? null };
    },
    [assignedStaffByTemplateWeekday, staffMap],
  );

  // 週の曜日ヘッダ日付 (0=Mon..5=Sat)。
  const weekdayDates = useMemo<(string | null)[]>(() => {
    return Array.from({ length: 6 }, (_, wd) => {
      const d = addDays(weekStart, wd);
      return `${d.getMonth() + 1}/${d.getDate()}`;
    });
  }, [weekStart]);

  // ─── 新人同行モード (§7.1/§7.2) ─────────────────────────────────────────
  const templateLabelById = useMemo(() => {
    const m = new Map<string, string>();
    for (const o of weekTimelineOptions) m.set(o.templateId, o.label);
    return m;
  }, [weekTimelineOptions]);

  // (course_template_id, weekday) → その週のコースインスタンス id。
  const resolveAccompanimentCourseId = useCallback(
    (templateId: string, weekday: number): string | null => {
      const t = templates.find((tpl) => tpl.id === templateId);
      if (!t) return null;
      return findCourseForTemplate({ template: t, weekday, isoYear, isoWeek, courses })?.id ?? null;
    },
    [templates, isoYear, isoWeek, courses],
  );

  // 週の全訪問を同行判定用の索引へ。コース id とラベルを解決して埋める。
  const accompanimentWeekVisits = useMemo<AccompanimentWeekVisit[]>(() => {
    return overviewVisits.map((v) => {
      const startMin = parseHM(v.start_time);
      const endMin = parseHM(v.end_time ?? null) ?? (startMin !== null ? startMin + 35 : null);
      return {
        visitId: v.id,
        patientId: v.patient_id,
        patientName: v.patient_name,
        weekday: v.weekday,
        courseId: resolveAccompanimentCourseId(v.course_template_id, v.weekday),
        courseTemplateId: v.course_template_id,
        courseLabel: templateLabelById.get(v.course_template_id) ?? null,
        startMin,
        endMin,
        // 同住所×同時刻ペア (90分占有) を重複判定から免除するためのキー。
        sameAddressKey: sameAddressKeyByPatientId.get(v.patient_id) ?? null,
      };
    });
  }, [overviewVisits, resolveAccompanimentCourseId, templateLabelById, sameAddressKeyByPatientId]);

  const weekdayDateLabel = useCallback(
    (weekday: number): string => {
      const date = weekdayDates[weekday] ?? '';
      const wd = WEEKDAY_LABELS[weekday] ?? '';
      return date ? `${date}(${wd})` : wd;
    },
    [weekdayDates],
  );

  // 同行者は新人に限らない (general-accompaniment-design.md 確定#1〜#8)。
  // active な全スタッフを候補にし、新人を先頭グループへ寄せて渡す (§4 セレクタ一般化)。
  const accompanimentStaffOptions = useMemo(() => {
    const actives = allStaff.filter((s) => s.status === 'active');
    return [...actives].sort((a, b) => {
      const at = a.is_trainee === true ? 0 : 1;
      const bt = b.is_trainee === true ? 0 : 1;
      if (at !== bt) return at - bt;
      return (a.name ?? '').localeCompare(b.name ?? '', 'ja');
    });
  }, [allStaff]);

  const accompaniment = useAccompanimentController({
    isoYear,
    isoWeek,
    canEdit,
    staffOptions: accompanimentStaffOptions,
    weekVisits: accompanimentWeekVisits,
    resolveCourseId: resolveAccompanimentCourseId,
    weekdayDateLabel,
  });

  // ─── 実現性の帯の行 → 職員・その日のタイムラインのカードへ移る ─────────────
  // (設計 schedule-feasibility-alerts-design-2026-11-01・PO 2026-11-01: 普段は職員の表示)。
  // 帯 (page.tsx) は窓のイベントで知らせる。いまの表示でカードが見えるならそのまま帯に任せ、
  // 見えないなら「職員・その日・タイムライン」へ切り替えてから、そのバーを光らせる。
  const [feasFocus, setFeasFocus] = useState<{ visitIds: string[]; seq: number } | null>(null);
  useEffect(() => {
    const onFocus = (ev: Event) => {
      const detail = (ev as CustomEvent<FeasibilityFocusDetail>).detail;
      if (!detail || detail.visitIds.length === 0) return;
      // 同行モード中は職員の表示へ移れない (切り替えボタンと同じ決まり)。
      if (accompaniment.active) return;
      const [y, m, d] = detail.day.split('-').map(Number);
      if (!y || !m || !d) return;
      const wd = Math.round(
        (Date.UTC(y, m - 1, d) -
          Date.UTC(weekStart.getFullYear(), weekStart.getMonth(), weekStart.getDate())) /
          86_400_000,
      );
      if (wd < 0 || wd > 5) return;
      // すでに職員・その日のタイムラインか、職員・週のタイムライン (6 段・その日の段にバーがある)
      // を見ている → 帯がそのままバーを探す。
      if (unit === 'staff' && view === 'timeline' && (selectedDay === wd || selectedDay === 'week'))
        return;
      // コースの表示で、印の付いたカードが今見えている → 帯がそのまま探す。
      if (
        unit === 'course' &&
        detail.visitIds.some((id) =>
          ['wtl-visit-', 'tl-visit-', 'tl-visit-linked-'].some(
            (p) => document.querySelector(`[data-testid="${p}${id}"]`) != null,
          ),
        )
      )
        return;
      ev.preventDefault();
      setViewState((s) => ({ ...s, unit: 'staff', day: wd, dayView: 'timeline' }));
      setFeasFocus((prev) => ({ visitIds: detail.visitIds, seq: (prev?.seq ?? 0) + 1 }));
    };
    window.addEventListener(FEASIBILITY_FOCUS_EVENT, onFocus);
    return () => window.removeEventListener(FEASIBILITY_FOCUS_EVENT, onFocus);
  }, [accompaniment.active, unit, selectedDay, view, weekStart]);
  // 切り替えた後、バーが描かれるのを少し待ってから移る (見つからなければ一言だけ)。
  useEffect(() => {
    if (!feasFocus) return;
    let tries = 0;
    let timer: number | undefined;
    const attempt = () => {
      if (focusVisitCard(feasFocus.visitIds, ['tl-bar-'])) return;
      tries += 1;
      if (tries < 20) {
        timer = window.setTimeout(attempt, 100);
      } else {
        toast.info(
          'このカードは職員・その日のタイムラインに見当たりません（取消や非稼働を隠しているときは出ません）',
        );
      }
    };
    attempt();
    return () => {
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [feasFocus]);

  // ─── 同行で「2人目 (slot1)」を充足した複数名対応患者をプールから消す ─────
  //   週の全同行リンク (保存済みサーバデータ) を取得し、複数名対応患者のうち
  //   配置済み訪問がすべて同行つきの患者について slot1 を上乗せする。これにより
  //   PoolPanel の②カード (2人目未配置) がプールから消える。同行を外して確定すれば
  //   invalidate → 再取得で復活する。kind (新人/一般) は見ない (確定#7)。
  //   ※ controller 内の displayQuery と同一キーのため React Query が dedupe する。
  const traineeAccompanimentsQuery = useTraineeAccompaniments({
    isoYear,
    isoWeek,
    enabled: accompanimentStaffOptions.length > 0,
  });
  const accompanimentLinkIndex = useMemo(
    () => buildAccompanimentLinkIndex(traineeAccompanimentsQuery.data),
    [traineeAccompanimentsQuery.data],
  );
  const multiStaffPatientIds = useMemo(
    () =>
      allPatients
        .filter(
          (p) =>
            (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff === true,
        )
        .map((p) => p.id),
    [allPatients],
  );
  // プールへ渡す「同行充足を織り込んだ」配置済み slot マップ。
  const assignedSlotsForPool = useMemo(
    () =>
      augmentAssignedSlotsWithAccompaniment(
        assignedSlotsByPatient,
        multiStaffPatientIds,
        placedVisitsByPatient,
        accompanimentLinkIndex,
      ),
    [assignedSlotsByPatient, multiStaffPatientIds, placedVisitsByPatient, accompanimentLinkIndex],
  );

  // ─── Wave U-3: undo/redo 中は両ボタン disabled ─────────────────────────
  const undoRedoPending = undoMut.isPending || redoMut.isPending;

  // ─── Render ──────────────────────────────────────────────────────
  if (officesQuery.isLoading || staffListQuery.isLoading) {
    return (
      <div className="space-y-2" data-testid="course-day-table-loading">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-64 w-full" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }

  const isoWeekLabel = `${isoYear}-W${String(isoWeek).padStart(2, '0')}`;
  // 畳んだ 1 行に出す短い週ラベル (例: 8/17(月) 〜 8/22(土) / W34).
  const compactWeekRangeLabel = `${format(weekStart, 'M/d')}(${WEEKDAY_LABELS[0]}) 〜 ${format(
    addDays(weekStart, 5),
    'M/d',
  )}(${WEEKDAY_LABELS[5]})`;
  const compactWeekNoLabel = `W${String(isoWeek).padStart(2, '0')}`;

  // ─── 戻る/進む (Wave U-3) ───────────────────────────────────────────
  // 展開時は Row 2 の左、折りたたみ時はコンパクト行の右に置くため JSX を共有する
  // (2 箇所に実体を持つと data-testid が重複するため必ず片方だけを描画する)。
  /** スケジュール診断 / スケジュール最適化 (Row 1 と コンパクト行で共用・同時に片方だけ描画)。 */
  const healthAndOptimizeButtons = (
    <>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => setScheduleHealthOpen(true)}
        disabled={!canEdit}
        data-testid="schedule-health-button"
      >
        <HeartPulse className="mr-1 h-4 w-4" aria-hidden />
        スケジュール診断
      </Button>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => {
          setScopeOptimizeInitialScope(null); // ツールバーからは手動選択で開く.
          setScopeOptimizeInitialOfficeId(null);
          setScopeOptimizeOpen(true);
        }}
        disabled={!canEdit}
        data-testid="scope-optimize-button"
      >
        <Route className="mr-1 h-4 w-4" aria-hidden />
        スケジュール最適化
      </Button>
    </>
  );

  const undoRedoButtons = (
    <div className="flex flex-wrap items-center gap-1.5">
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => void handleUndo()}
        disabled={!canEdit || !opLogState?.can_undo || undoRedoPending}
        title={opLogState?.undo_label != null ? `戻す: ${opLogState.undo_label}` : '戻す'}
        data-testid="schedule-undo-button"
      >
        {undoRedoPending ? (
          <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
        ) : (
          <Undo2 className="mr-1 h-4 w-4" aria-hidden />
        )}
        戻る
      </Button>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => void handleRedo()}
        disabled={!canEdit || !opLogState?.can_redo || undoRedoPending}
        title={opLogState?.redo_label != null ? `進む: ${opLogState.redo_label}` : '進む'}
        data-testid="schedule-redo-button"
      >
        {undoRedoPending ? (
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        ) : (
          <Redo2 className="mr-1 h-4 w-4" aria-hidden />
        )}
        進む
      </Button>
    </div>
  );

  // 一斉スタッフ未割当 / 非稼働を表示: ふつうの表示はタブの段、コンパクト表示は「その他 ▾」(D5)。
  const unassignAllButton = (
    <UnassignAllStaffButton
      isoYear={isoYear}
      isoWeek={isoWeek}
      officeId={officeId}
      disabled={!canEdit || isProcessing}
    />
  );
  // 非稼働を表示 (患者ステータス連動 Phase 3・design §3-4)。
  // ON にすると連動取消 (status_cancel) を打ち消し線つきで出す
  // = 残骸点検用。非稼働のまま残っている予定は OFF でもバッジ付きで出る。
  const showInactiveToggle = (
    <Button
      type="button"
      size="sm"
      variant={showInactive ? 'default' : 'ghost'}
      onClick={() => setShowInactive(!showInactive)}
      aria-pressed={showInactive}
      title={
        showInactive
          ? '非稼働（入院中など）の患者様の取消済み予定も表示しています'
          : '非稼働（入院中など）の患者様の取消済み予定も表示します'
      }
      data-testid="schedule-show-inactive-toggle"
    >
      {showInactive ? '非稼働を表示中' : '非稼働を表示'}
    </Button>
  );

  return (
    <DndContext
      sensors={sensors}
      // 職員の週リストの上に残る見出しの下に隠れたセルへは落とさない (2026-12-05)。
      collisionDetection={coverAwareCollisionDetection}
      onDragStart={handleDragStart}
      onDragEnd={handleDragEnd}
    >
      {/* lg 以上は flex 高さチェーン (ページ非スクロール)。ツールバー等は固定行、
          タイムライン領域とプールだけが内部スクロールする。 */}
      <section
        className="flex flex-col gap-3 lg:min-h-0 lg:flex-1"
        data-testid="course-day-table-panel"
      >
        {/*
          W-9b: Row 1 を justify-between の両端配置に変更。
            左グループ: [週を生成][週次ガイド]  ← 週次操作の入口ペアを左端 (曜日タブ真上) に配置.
            右グループ: [新規患者登録][診断][最適化] │ [固定枠戻][全件保存].
            ※ Row 1 は最上段なので border-t 不要.
            Row 2 (曜日タブ + テーブル/リスト + 二次操作):
              左: 曜日タブ (月〜土 + 週) + iso week label.
              右 (ml-auto): 3 グループを縦区切り線で分離 (α | γ | δ).
                α テーブル/リスト切替 (「週」タブ時のみ非表示)
                γ 自動スタッフ割当 🟢 + 一斉スタッフ未割当 (= 割当/リセットの対操作)
                δ 🔒 全件ロック + 🔓 全件解除 (= 一括設定)
          ボタンは基本 variant="outline" size="sm" で統一感を担保し、
          毎週必ず押す主要ボタン (自動スタッフ割当) のみ variant="default" (= brand-primary 緑) で目立たせる.
        */}
        {/* 上部ツールバーは常時固定 (親がページ非スクロールの flex 列のため sticky 不要。
            PO指摘 2026-07-08: sticky の「張り付くまで一瞬上がる」挙動を根絶)。 */}
        <Card className={cn('p-3 lg:shrink-0', headerCollapsed && 'flex flex-col')}>
          {/* Row 1: 両端配置 toolbar (canEdit のみ).
              W-9b: justify-between で左右グループに分割。
                左グループ = [週を生成][週次ガイド] (週次操作の入口ペアを曜日タブ真上・左端に配置).
                右グループ = [新規患者登録][診断][最適化] │ [固定枠戻][全件保存].
              狭幅では flex-wrap で左グループ→右グループ順に折り返す. */}
          {/* RB (PO決定 2026-07-08): 全ロール同一表示・操作は権限どおり。
              旧: canEdit で Row1 丸ごと非表示 → staff だけ画面構成が変わっていた。
              以後は常時表示し、編集系ボタンだけ disabled にする (BE RBAC は不変)。 */}
          {/* 2026-08-23: 上部折りたたみ時は Row 1 / Row 2 を隠す。
              「ツール」ボタンでその場だけ一時展開する (order-2 で曜日タブ行の下に出す)。 */}
          {!headerCollapsed || compactToolsOpen ? (
            <div
              className={cn(
                headerCollapsed &&
                  'order-2 mt-2 rounded border border-border-default bg-bg-muted/40 p-2',
              )}
              data-testid={headerCollapsed ? 'schedule-compact-tools-popover' : undefined}
            >
              <div
                className="flex flex-wrap items-center justify-between gap-2"
                role="toolbar"
                aria-label="スケジュール主要操作"
                data-testid="schedule-main-action-toolbar"
              >
                {/* 左グループ: 週次操作の起点ペア (W-9b PO 指示).
                    PO 2026-10-12: 「この週を空にする」を「週を作る」の左隣に置く。 */}
                <div className="flex flex-wrap items-center gap-2">
                  <ClearWeekButton canEdit={canEdit} isoYear={isoYear} isoWeek={isoWeek} />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={handleOpenMakeWeek}
                    disabled={!canEdit || generateWeekMut.isPending}
                    data-testid="generate-week-button"
                  >
                    {generateWeekMut.isPending ? (
                      <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
                    ) : (
                      <RefreshCw className="mr-1 h-4 w-4" aria-hidden />
                    )}
                    週を作る
                  </Button>
                  {copySnapshot ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => void handleUndoCopy()}
                      disabled={!canEdit || restoreSnapshotMut.isPending}
                      data-testid="undo-copy-week-button"
                    >
                      {restoreSnapshotMut.isPending ? (
                        <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
                      ) : null}
                      ↩ {copySnapshotLabel} のコピー前に戻す
                    </Button>
                  ) : null}
                  {/* PO 指示 (W-9): 「週次ガイド」を「週を生成」の右隣に配置。
                    週次操作の入口とその手順書を対のペアとして隣接。
                    P3-⑥: 案内のみ・variant=ghost で目立たせすぎない. */}
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={() => setWeeklyRitualGuideOpen(true)}
                    data-testid="weekly-ritual-guide-button"
                  >
                    <ListChecks className="mr-1 h-4 w-4" aria-hidden />
                    週次ガイド
                  </Button>
                  <SmsNoticeButton weekStart={weekStartStr} />
                  {/* コンパクト表示: 「コースの作業場」などページ上部の道具をここに入れる (D5)。 */}
                  {headerCollapsed ? compactToolsExtra : null}
                </div>

                {/* 右グループ: その他操作 + 書き戻し系. */}
                <div className="flex flex-wrap items-center gap-2">
                  {/* ＋訪問（任意日付の訪問追加）— 患者/日付は空で開く (§3-1 ①)。
                      行ボタンの＋訪問と同じモーダル。PO 2026-10-12: 新規患者登録の左隣へ。 */}
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => setAddVisitState({})}
                    disabled={!canEdit}
                    data-testid="add-visit-anywhere-button"
                  >
                    ＋訪問
                  </Button>
                  {/* PO 指示 2026-07-03: 「プール投入」ボタンは削除。保留プールの
                    「効果を表示」ボタン (PoolOverviewPane) が入口として十分なため。 */}
                  {/* W-4 (D-4): 旧「＋新規提案」を「＋新規患者登録」に置換。患者マスタの
                    登録フォームを再利用し、登録→希望登録→プール流入の入口を一本化する。 */}
                  <RegisterPatientButton disabled={!canEdit || isProcessing} />
                  {/* 診断/最適化: コンパクト表示中は右上の空きに常設するため、ここ(ツール)からは外す
                      (PO 要望 2026-08-23)。 */}
                  {!headerCollapsed ? healthAndOptimizeButtons : null}

                  {/* 主要ボタン群と「固定枠戻 / 全件保存」 の区切り線. */}
                  <span
                    aria-hidden
                    className="h-5 w-px bg-border-default"
                    data-testid="course-day-button-divider"
                  />

                  {/* 全件保存 (= データ書き戻し系). */}
                  <BulkFixToPatternButton canEdit={canEdit} isoYear={isoYear} isoWeek={isoWeek} />
                </div>
              </div>

              {/* Row 2 (中段): 左=戻る/進む (Wave U-3・PO指示 2026-08-21: 空いていた
              この行へ移設し、タブ行を 2 行に収める)。「この週を空にする」は Row 1 の
              「週を作る」の左隣へ移した (PO 2026-10-12)。
              完全固定 (赤) の付け外しは盤面では行わない — 患者マスタの
              固定訪問スケジュールで設定する (週全体 / 曜日ごと)。 */}
              <div
                className="mt-2 flex flex-wrap items-center justify-between gap-1.5"
                data-testid="course-day-bulk-pin-row"
              >
                {/* 戻る/進む (Wave U-3): 曜日/週/職員スケジュールの全タブ共通のため
                タブ行より上の共通段に置く。
                2026-08-23: 折りたたみ時はコンパクト行側に出すためここでは描画しない
                (data-testid の重複を避ける)。 */}
                {headerCollapsed ? <span /> : undoRedoButtons}
              </div>
            </div>
          ) : null}

          {/* Row 3: 曜日タブ (左) + 表示切替・二次操作 (右寄せ).
              中段 (一括ピン群) との間に border-t + mt-3 pt-3 で水平区切り線 + 余白.
              2026-08-23 折りたたみ時: 唯一の行になるため区切り線と上余白を落とし、
              order-1 で一時展開した「ツール」パネルより上に出す. */}
          <div
            className={cn(
              'flex flex-wrap items-center gap-2',
              headerCollapsed ? 'order-1' : 'mt-3 border-t border-border-default pt-3',
            )}
            data-testid="course-day-tab-row"
          >
            {/* 折りたたみ時のみ: [ツール] + 週切替 をタブの前に置く (2026-08-23)。 */}
            {headerCollapsed ? (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => setCompactToolsOpen((v) => !v)}
                  aria-expanded={compactToolsOpen}
                  aria-label={compactToolsOpen ? 'ツールを閉じる' : 'ツールを開く'}
                  title={
                    compactToolsOpen
                      ? 'ツールを閉じる'
                      : '週を生成 / 週次ガイド / 新規患者登録 / 診断 / 最適化 などを一時的に開く'
                  }
                  data-testid="schedule-compact-tools-button"
                >
                  {compactToolsOpen ? (
                    <ChevronDown className="mr-1 h-4 w-4" aria-hidden />
                  ) : (
                    <Wrench className="mr-1 h-4 w-4" aria-hidden />
                  )}
                  ツール
                </Button>

                {onWeekChange ? (
                  <div
                    className="flex flex-wrap items-center gap-1"
                    data-testid="schedule-compact-week-nav"
                  >
                    <Button
                      type="button"
                      size="icon"
                      variant="outline"
                      onClick={() => onWeekChange(addDays(weekStart, -7))}
                      aria-label="前週"
                      title="前週"
                      data-testid="schedule-compact-week-prev"
                    >
                      <ChevronLeft className="h-4 w-4" aria-hidden />
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => onWeekChange(toWeekStart(new Date()))}
                      title="今週へ"
                      data-testid="schedule-compact-week-today"
                    >
                      今週
                    </Button>
                    <Button
                      type="button"
                      size="icon"
                      variant="outline"
                      onClick={() => onWeekChange(addDays(weekStart, 7))}
                      aria-label="次週"
                      title="次週"
                      data-testid="schedule-compact-week-next"
                    >
                      <ChevronRight className="h-4 w-4" aria-hidden />
                    </Button>
                    <span
                      className="tnum text-xs text-text-secondary"
                      data-testid="schedule-compact-week-label"
                    >
                      {compactWeekRangeLabel}
                    </span>
                    <span className="tnum text-[11px] text-text-muted">{compactWeekNoLabel}</span>
                    {compactExtra}
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* 折りたたみ時: 1 段目は [ツール/週切替/実現性/差分最新化/突合] + 右端に診断/最適化。
                ここで行を区切り、曜日タブ群は 2 段目の左に置く (PO 要望 2026-09-01 ボタン配置変更)。 */}
            {headerCollapsed ? (
              <>
                <div
                  className="ml-auto flex items-center gap-2"
                  data-testid="schedule-compact-top-right"
                >
                  {healthAndOptimizeButtons}
                </div>
                <div className="basis-full" aria-hidden />
              </>
            ) : null}

            {/* 見る単位 [コース｜職員] + 曜日タブ + [タイムライン｜リスト]
                (schedule-unit-switch-design-2026-10-21.md D1・D2: コースでも職員でも
                同じ場所・同じ順番・同じ言葉。折りたたみ時は 2 段目の左)。 */}
            <div
              className="flex flex-wrap items-center gap-1.5"
              data-testid="schedule-unit-day-view-row"
            >
              <div
                role="group"
                aria-label="見る単位"
                className="inline-flex overflow-hidden rounded-md border-2 border-brand-primary"
                data-testid="schedule-unit-switch"
              >
                {(
                  [
                    { key: 'course', label: 'コース', Icon: Columns3 },
                    { key: 'staff', label: '職員', Icon: UserRound },
                  ] as const
                ).map(({ key, label, Icon }) => {
                  const on = unit === key;
                  // 同行モードの選択操作はコースの表示にしか無い (§2 同行モード)。
                  const blocked = key === 'staff' && accompaniment.active;
                  return (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={on}
                      onClick={() => setUnit(key)}
                      disabled={blocked}
                      title={
                        blocked
                          ? '同行モード中は「コース」の表示で選びます（職員の表示には同行の選択がありません）'
                          : key === 'course'
                            ? 'コースごとに、曜日と週の予定を見ます'
                            : '職員ごとに、曜日と週の予定と、その日の訪問の件数を見ます'
                      }
                      data-testid={`schedule-unit-${key}`}
                      className={cn(
                        'inline-flex min-h-8 items-center gap-1 px-3 text-[13px] font-bold disabled:cursor-not-allowed disabled:opacity-50',
                        on
                          ? 'bg-brand-primary text-white'
                          : 'bg-bg-base text-brand-primary-hover hover:bg-brand-primary-50',
                      )}
                    >
                      <Icon className="h-4 w-4" aria-hidden />
                      {label}
                    </button>
                  );
                })}
              </div>
              <span aria-hidden className="mx-1 h-6 w-px self-center bg-border-default" />
              <div
                role="tablist"
                aria-label="曜日タブ"
                className="flex flex-wrap gap-1"
                data-testid="course-day-tabs"
              >
                {DISPLAY_WEEKDAYS.map((wd) => {
                  const selected = selectedDay === wd;
                  // Phase G-45: 拠点 filter 選択時のみ、選択中の拠点が休業の曜日タブは
                  // 薄色 + 「(休)」表示 + tooltip. 全拠点モード (officeId=null) は
                  // 既存挙動 (= 何もしない).
                  const selectedOffice = officeId
                    ? (offices.find((o) => o.id === officeId) ?? null)
                    : null;
                  const officeNonOperating =
                    selectedOffice != null &&
                    Array.isArray(selectedOffice.operating_weekdays) &&
                    !selectedOffice.operating_weekdays.includes(wd);
                  // スタッフ数連動 (auto-schedule 統一): 拠点 filter 選択時、当該曜日に
                  // 開講するコース (A-E 開講 or M定員>0) が 1 つも無ければ「休」扱い.
                  const hasOpenCourseOnDay =
                    selectedOffice != null &&
                    templates.some(
                      (t) =>
                        t.office_id === selectedOffice.id &&
                        effectiveCapacity(
                          t,
                          wd,
                          staffCountFor(t.office_id, wd),
                          courseCodesMax,
                          maxPatientsPerCourse,
                        ) > 0,
                    );
                  const officeIsClosedOnDay =
                    selectedOffice != null && (officeNonOperating || !hasOpenCourseOnDay);
                  const closedClasses = officeIsClosedOnDay && !selected ? ' opacity-50' : '';
                  const tooltipTitle = officeIsClosedOnDay
                    ? officeNonOperating
                      ? `${selectedOffice?.name ?? '拠点'} は ${WEEKDAY_LABELS[wd]} 曜日は休業日です`
                      : `${selectedOffice?.name ?? '拠点'} は ${WEEKDAY_LABELS[wd]} 曜日に開講するコースがありません`
                    : undefined;
                  const isToday = isoOfWeekday(wd) === todayIsoJst;
                  return (
                    <button
                      key={wd}
                      type="button"
                      role="tab"
                      aria-selected={selected}
                      aria-controls={
                        unit === 'staff' ? 'course-staff-schedule-panel' : `course-day-panel-${wd}`
                      }
                      onClick={() => setSelectedDay(wd)}
                      data-testid={`course-day-tab-${wd}`}
                      data-closed={officeIsClosedOnDay ? 'true' : 'false'}
                      title={tooltipTitle}
                      className={
                        'rounded border px-3 py-1 text-xs font-semibold ' +
                        (selected
                          ? 'border-brand-primary bg-brand-primary text-white'
                          : 'border-border-default bg-bg-base text-text-secondary hover:bg-bg-muted') +
                        closedClasses
                      }
                    >
                      {WEEKDAY_LABELS[wd]}
                      {officeIsClosedOnDay ? (
                        <span className="ml-1 text-[10px] opacity-70">(休)</span>
                      ) : null}{' '}
                      <span className="tnum text-[10px] opacity-80">
                        {format(addDays(weekStart, wd), 'M/d')}
                      </span>
                      {isToday ? (
                        <span
                          className="ml-1 text-[10px]"
                          data-testid={`course-day-tab-today-${wd}`}
                        >
                          今日
                        </span>
                      ) : null}
                    </button>
                  );
                })}
                {/* Wave 18 Phase B-6: 「週」タブ */}
                <button
                  key="week"
                  type="button"
                  role="tab"
                  aria-selected={selectedDay === 'week'}
                  aria-controls={
                    unit === 'staff' ? 'course-staff-schedule-panel' : 'course-week-overview-panel'
                  }
                  onClick={() => setSelectedDay('week')}
                  data-testid="course-day-tab-week"
                  className={`rounded border px-3 py-1 text-xs font-semibold ${
                    selectedDay === 'week'
                      ? 'border-brand-primary bg-brand-primary text-white'
                      : 'border-border-default bg-bg-base text-text-secondary hover:bg-bg-muted'
                  }`}
                >
                  週
                </button>
              </div>
              <span aria-hidden className="mx-1 h-6 w-px self-center bg-border-default" />
              {/* 形: タイムライン / リスト。職員の週は時刻の軸が無いのでリストだけ (D2)。 */}
              <div
                role="group"
                aria-label="表示の形"
                className="inline-flex overflow-hidden rounded border border-border-default text-xs"
              >
                <button
                  type="button"
                  onClick={() => setView('timeline')}
                  aria-pressed={effectiveView === 'timeline'}
                  title={
                    unit !== 'staff'
                      ? undefined
                      : isStaffWeek
                        ? '週を職員×曜日の小さな時間軸で見る（帯をドラッグで今週だけ動かせます）'
                        : '1日分を時間軸で見る（横=時刻・縦=担当。ドラッグで今週だけ動かせます）'
                  }
                  data-testid="schedule-view-timeline"
                  className={
                    effectiveView === 'timeline'
                      ? 'bg-brand-primary px-2 py-1 text-white'
                      : 'bg-bg-base px-2 py-1 text-text-secondary hover:bg-bg-muted disabled:cursor-not-allowed disabled:opacity-50'
                  }
                >
                  タイムライン
                </button>
                <button
                  type="button"
                  onClick={() => setView('list')}
                  aria-pressed={effectiveView === 'list'}
                  // 同行モード中はリスト表示に選択操作が無いため切替を封じる。
                  disabled={accompaniment.active}
                  title={
                    accompaniment.active ? '同行モード中はタイムライン表示のみ使えます' : undefined
                  }
                  data-testid="schedule-view-list"
                  className={
                    effectiveView === 'list'
                      ? 'border-l border-border-default bg-brand-primary px-2 py-1 text-white'
                      : 'border-l border-border-default bg-bg-base px-2 py-1 text-text-secondary hover:bg-bg-muted disabled:cursor-not-allowed disabled:opacity-50'
                  }
                >
                  リスト
                </button>
              </div>
            </div>

            {/* 折りたたみ時はコンパクト行の週グループが W## を持つため二重表示を避ける。 */}
            {headerCollapsed ? null : (
              <span className="tnum text-[11px] text-text-muted">{isoWeekLabel}</span>
            )}

            <div
              className="ml-auto flex flex-wrap items-center gap-3"
              data-testid="course-day-row2-right-toolbar"
            >
              {/* RB (PO決定 2026-07-08): 全ロール常時表示・編集ボタンは disabled。
                  自動スタッフ割当 + 一斉スタッフ未割当 (割当⇄リセットの対操作) + 同行。
                  コンパクト表示では一斉スタッフ未割当を「その他 ▾」へ (D5)。 */}
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  onClick={handleAssignStaff}
                  disabled={!canEdit || assignStaffOnlyMut.isPending}
                  data-testid="assign-staff-only-button"
                >
                  {assignStaffOnlyMut.isPending ? (
                    <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
                  ) : (
                    <UserCheck className="mr-1 h-4 w-4" aria-hidden />
                  )}
                  自動スタッフ割当
                </Button>
                {headerCollapsed ? null : unassignAllButton}
                {/* 同行モード (§7.1)。active なスタッフが 1 人以上・編集権限ありのときのみ。 */}
                {accompaniment.available && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      // 同行の選択操作 (コース列ヘッダ/訪問カードのクリック) は
                      // タイムライン表示にのみ結線されている。開始時に表示を
                      // タイムラインへ切り替える (PO報告 2026-07-12)。
                      // 職員の表示には同行の選択操作が無いため「コース・週」へ移る (§2)。
                      setViewState((s) => ({
                        unit: 'course',
                        day: s.unit === 'staff' ? 'week' : s.day,
                        dayView: 'timeline',
                        weekView: 'timeline',
                      }));
                      accompaniment.enter();
                    }}
                    disabled={accompaniment.active}
                    data-testid="accompaniment-enter-button"
                    title="スタッフが他スタッフの訪問に同行する設定を編集します"
                  >
                    👥 同行
                  </Button>
                )}
              </div>

              {/* 折りたたみ時のみ: 戻る/進む + 「その他 ▾」(一斉スタッフ未割当・非稼働を表示・拠点・D5)。 */}
              {headerCollapsed ? (
                <>
                  <span
                    aria-hidden
                    className="h-5 w-px bg-border-default"
                    data-testid="course-day-button-divider"
                  />
                  {undoRedoButtons}
                  <Popover open={moreMenuOpen} onOpenChange={setMoreMenuOpen}>
                    <PopoverTrigger asChild>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        title="一斉スタッフ未割当・非稼働を表示・拠点"
                        data-testid="schedule-more-menu"
                      >
                        その他
                        <ChevronDown className="ml-1 h-4 w-4" aria-hidden />
                      </Button>
                    </PopoverTrigger>
                    <PopoverContent
                      align="end"
                      className="flex w-auto flex-col items-stretch gap-2 p-3"
                      data-testid="schedule-more-menu-content"
                    >
                      {/* ボタンだけここ。確認ダイアログは Popover の外 (下)。 */}
                      <UnassignAllStaffButton
                        part="button"
                        isoYear={isoYear}
                        isoWeek={isoWeek}
                        officeId={officeId}
                        disabled={!canEdit || isProcessing}
                        confirmOpen={unassignConfirmOpen}
                        onConfirmOpenChange={(open) => {
                          setUnassignConfirmOpen(open);
                          if (open) setMoreMenuOpen(false);
                        }}
                      />
                      {showInactiveToggle}
                      {onOfficeChange ? (
                        <label className="flex items-center gap-1 text-xs text-text-secondary">
                          拠点
                          <select
                            value={officeId ?? ''}
                            onChange={(e) =>
                              onOfficeChange(e.target.value === '' ? null : e.target.value)
                            }
                            className="rounded border border-border-default bg-bg-base px-1.5 py-1 text-xs"
                            aria-label="拠点フィルタ"
                            data-testid="schedule-compact-office-select"
                          >
                            <option value="">全拠点</option>
                            {offices.map((o) => (
                              <option key={o.id} value={o.id}>
                                {o.name}
                              </option>
                            ))}
                          </select>
                        </label>
                      ) : null}
                    </PopoverContent>
                  </Popover>
                  <UnassignAllStaffButton
                    part="dialog"
                    isoYear={isoYear}
                    isoWeek={isoWeek}
                    officeId={officeId}
                    confirmOpen={unassignConfirmOpen}
                    onConfirmOpenChange={setUnassignConfirmOpen}
                  />
                </>
              ) : (
                showInactiveToggle
              )}

              {/* 上部折りたたみトグル (PO 要望 2026-08-23)。ツールバー右端に常設。 */}
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  setCompactToolsOpen(false);
                  setMoreMenuOpen(false);
                  setHeaderCollapsed(!headerCollapsed);
                }}
                aria-pressed={headerCollapsed}
                aria-label={headerCollapsed ? '上部を表示' : 'コンパクト表示にする'}
                title={
                  headerCollapsed
                    ? '見出しと週セレクタを表示します'
                    : '上部を 1 行にまとめて盤面を広く使います'
                }
                data-testid="schedule-header-collapse-toggle"
              >
                {headerCollapsed ? (
                  <ChevronDown className="mr-1 h-4 w-4" aria-hidden />
                ) : (
                  <ChevronUp className="mr-1 h-4 w-4" aria-hidden />
                )}
                {headerCollapsed ? '上部を表示' : 'コンパクト表示'}
              </Button>
            </div>

            {/* 初めて開いたときだけの案内 (D9)。［わかった］でこの端末では二度と出さない。 */}
            {unitIntroSeen ? null : (
              <div
                role="note"
                className="flex basis-full flex-wrap items-center gap-2 rounded border border-brand-primary-light bg-brand-primary-50 px-3 py-1.5 text-xs text-text-primary"
                data-testid="schedule-unit-intro"
              >
                <span>
                  新しく「コース」と「職員」を切り替えられるようになりました。曜日・週と「タイムライン／リスト」は、どちらでも同じ場所にあります。職員では、その日の訪問の件数も見られます。
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="ml-auto"
                  onClick={() => setUnitIntroSeen(true)}
                  data-testid="schedule-unit-intro-ok"
                >
                  わかった
                </Button>
              </div>
            )}
          </div>
        </Card>

        {/* Schedule Advisor Phase 3: 見直しどきバナー (条件成立時のみ描画, admin/manager only).
            トレンド上の移動時間悪化を検知したら健康診断への導線を控えめに提示する. */}
        {canEdit ? (
          <ScheduleReviewBanner
            isoYear={isoYear}
            isoWeek={isoWeek}
            officeId={officeId}
            onOpenHealth={() => setScheduleHealthOpen(true)}
          />
        ) : null}

        {/* Wave 19: 2 ペイン レイアウト — メイン (1fr) + プール (320px)。
            lg 以上は残り高さを占有し、左右それぞれが内部スクロール。 */}
        <div
          // lg:grid-rows-[minmax(0,1fr)]: 行トラックを内容高でなくコンテナ高に固定する
          // (これが無いと行が内容ぶん伸びて下端がはみ出し、内部スクロールが効かない)。
          // プール列は 320px 固定 → clamp(248px, 22vw, 320px): 1280〜1440px の画面で盤面に
          // 幅を回す (mac-ui-crossplatform-design.md §2-B3)。1456px 以上では従来どおり 320px。
          // 保留プールを畳んだときは右の列を細い帯 (40px) にして盤面へ幅を回す (C)。
          className={cn(
            'grid grid-cols-1 gap-4 lg:min-h-0 lg:flex-1 lg:grid-rows-[minmax(0,1fr)]',
            poolCollapsed
              ? 'lg:grid-cols-[1fr_40px]'
              : 'lg:grid-cols-[1fr_clamp(248px,22vw,320px)]',
          )}
          data-testid="course-day-two-pane"
          data-pool-collapsed={poolCollapsed ? 'true' : 'false'}
        >
          {/* 左ペイン: 当該曜日の盤面 (lg 以上はこの中だけ縦スクロール)。
              日タイムラインだけは盤面内部でスクロールさせる (列ヘッダ固定のため)。 */}
          <div
            className={cn(
              'min-w-0 space-y-3 lg:min-h-0',
              // 日タイムライン/週リストはペインを固定高にして内部スクロールへ委譲
              // (ヘッダ行 sticky が内部スクロールで効く)。週タイムライン(縦積み)や
              // 日リストは従来のペインスクロール。
              (typeof activeTab === 'number' && weekdayViewMode === 'timeline') ||
                (activeTab === 'week' && weekViewMode === 'overview')
                ? 'lg:flex lg:flex-col lg:overflow-hidden'
                : 'lg:overflow-y-auto',
            )}
          >
            {/* 同期バー (Phase E): ●未送信 / 🔄突合 を盤面の上に常駐させる
                — 押した瞬間に目に入る位置 (PO指摘 2026-08-21)。旧
                KaipokeReconcilePanel はここに吸収された。
                コースでも職員でも出す (D4)。職員の表示では同じ行に「職員の道具」を並べる (D3)。 */}
            {/* カイポケの帯はすべての拠点で 1 行だけ (連携の段階 3 §16)。今日の同期の旗が ON の
                拠点では、帯の ⇩・⇧ の欄に今日の同期の一覧の入口が出る (同じ名前の行を 2 つ並べない)。 */}
            <SyncBar
              className="lg:shrink-0"
              weekStartIso={weekStartIso}
              officeId={officeId}
              canEdit={canEdit}
              staffIdByName={staffIdByName}
              staffNameById={staffNameById}
              onSelectDiff={setCockpitMarker}
              onUnsentChange={setUnsentKeys}
              reloadKey={syncReloadKey}
              extra={
                unit === 'staff' ? (
                  <div
                    className="inline-flex flex-wrap items-center gap-1.5"
                    role="group"
                    aria-label="職員の道具"
                    data-testid="staff-tools"
                  >
                    <span className="text-[12px] font-bold text-text-secondary">職員の道具</span>
                    {/* 取消を表示 (PO 判断 2026-10-04)。リスト盤だけ。既定 OFF = 取消済みの
                        訪問を隠す。ON で打ち消し線つきで出し「取消をやめる」を使えるようにする。 */}
                    {staffViewMode === 'list' ? (
                      <Button
                        type="button"
                        size="sm"
                        variant={showCancelled ? 'default' : 'ghost'}
                        onClick={() => setShowCancelled(!showCancelled)}
                        aria-pressed={showCancelled}
                        title={
                          showCancelled
                            ? '取消済みの訪問（今週だけ取消など）も表示しています'
                            : '取消済みの訪問（今週だけ取消など）も表示します'
                        }
                        data-testid="staff-tab-show-cancelled-toggle"
                      >
                        {showCancelled ? '取消を表示中' : '取消を表示'}
                      </Button>
                    ) : null}
                    {/* 出所チップ: この週の予定が「どこから来たか」の内訳。 */}
                    <span
                      className="inline-flex flex-wrap items-center gap-1 text-[10px] text-text-muted"
                      data-testid="staff-tab-source-chips"
                      title="この週の予定の出所（型どおり / 今週だけ / カイポケ由来 / 固定イベント）"
                    >
                      <span className="rounded bg-bg-base px-1 py-px">
                        型どおり {cockpitSourceCounts.pattern}
                      </span>
                      <span className="rounded bg-bg-base px-1 py-px">
                        今週だけ {cockpitSourceCounts.weekOnly}
                      </span>
                      <span className="rounded bg-bg-base px-1 py-px">
                        カイポケ由来 {cockpitSourceCounts.imported}
                      </span>
                      <span className="rounded bg-bg-base px-1 py-px">
                        🔒固定 {cockpitSourceCounts.fixed}
                      </span>
                    </span>
                    <Button
                      type="button"
                      size="sm"
                      variant="default"
                      disabled={!canEdit}
                      onClick={() =>
                        setSlotEventState({
                          staffId: null,
                          date: format(weekStart, 'yyyy-MM-dd'),
                          startHM: '09:00',
                          endHM: '10:00',
                        })
                      }
                      data-testid="staff-tab-add-event"
                      title="スタッフの打合せ・イベントを追加（複数スタッフ一括可）"
                    >
                      ＋イベント
                    </Button>
                    {/* 「担当なし」からの投入提案 (Phase 2-B)。保留プールの
                        「効果を表示」と同じ on-demand — 押したときだけ調べる。 */}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={!canEdit || suggestDaysAllPast}
                      onClick={() => void handleSeeSuggestions()}
                      data-testid="staff-tab-see-suggestions"
                      title={
                        suggestDaysAllPast
                          ? '当日以前は担当を付け替えられないため、提案は出せません（明日以降の予定のみ）'
                          : typeof selectedDay === 'number'
                            ? 'この日の「担当なし」コースを引き受けられる人を調べます'
                            : 'この週の「担当なし」コースを引き受けられる人を調べます'
                      }
                    >
                      ◎ 提案を見る
                    </Button>
                  </div>
                ) : null
              }
            />

            {/* 職員スケジュール (スタッフ×曜日・イベント運用の家・2026-08-20 昇格)。
                投影 = 訪問/コース (読むだけ) / 正典 = イベント (＋で追加・帯クリックで編集)。 */}
            {activeTab === 'staff' ? (
              <div
                id="course-staff-schedule-panel"
                role="tabpanel"
                aria-labelledby="course-day-tab-staff"
                data-testid="course-staff-schedule-panel"
                className="space-y-2"
              >
                {/* 盤面最上段の「全員（固定）」帯 (朝会など・source='fixed')。 */}
                <FixedEventRow
                  events={fixedWeekEvents}
                  staffMap={staffMap}
                  offByStaffWeekday={offByStaffWeekday}
                  weekStart={weekStart}
                  canEdit={canEdit}
                  onExclude={(eventId, staffId, cancel) =>
                    void handleEventExclude(eventId, staffId, cancel)
                  }
                />

                {/* 🛌 休みにする: 確認モーダル (実行は staff-off-week 1 回)。 */}
                {offPanel ? (
                  <SubstitutePanel
                    staff={{
                      id: offPanel.staffId,
                      name: staffNameById.get(offPanel.staffId) ?? '（不明）',
                    }}
                    date={offPanel.date}
                    canEdit={canEdit}
                    submitting={staffOffWeekMut.isPending}
                    onClose={() => setOffPanel(null)}
                    onApply={(toStaffId) => void handleStaffOffWeek(toStaffId)}
                  />
                ) : null}

                {staffViewMode === 'timeline' && isStaffWeek ? (
                  <StaffWeekTimelineStack
                    weekStart={weekStart}
                    staffRows={staffTimelineRows}
                    offByStaffWeekday={offByStaffWeekday}
                    visits={cockpitVisits}
                    events={staffEventsByStaff}
                    fixedAllDayByDay={staffTimelineFixedBandsByDay}
                    markers={cockpitTimelineMarkers}
                    unsentIds={unsentBarIds}
                    todayIso={todayIsoJst}
                    canEdit={canEdit}
                    showInactive={showInactive}
                    assignedStaffByTemplateWeekday={assignedStaffByTemplateWeekday}
                    dayCounts={staffDayCounts}
                    countLimit={maxPatientsPerCourse}
                    companionVisitsByCell={companionVisitsByCell}
                    courseIdByTemplateWeekday={courseIdByTemplateWeekday}
                    suggestionBadges={suggestionBadges}
                    onSuggestCourse={canEdit ? handleSuggestCourse : undefined}
                    highlightStaffId={highlightStaffId}
                    onVisitClick={(visit) => setTimelineMenuVisit(visit)}
                    // 1 日タイムラインと同じ結線 (move → assign・同じ op_group_id・戻るで戻せる)。
                    // 曜日をまたぐ移動はメニューの「📅 曜日を移動…」で行う (案 B)。
                    onVisitMove={(payload) => void handleTimelineVisitMove(payload)}
                    onEventClick={
                      canEdit ? (ev, staffId) => setTlEventEdit({ staffId, event: ev }) : undefined
                    }
                    onStaffSwap={
                      canEdit
                        ? (payload) => {
                            setStaffSwapRunning(false);
                            setStaffSwap(payload);
                          }
                        : undefined
                    }
                    onMarkOff={
                      canEdit
                        ? (staffId, dayIdx) => setOffPanel({ staffId, date: isoOfWeekday(dayIdx) })
                        : undefined
                    }
                    onAddVisit={
                      canEdit
                        ? (staffId, dayIdx) =>
                            setAddVisitState({
                              initial: { dates: [isoOfWeekday(dayIdx)], staffId },
                            })
                        : undefined
                    }
                    onAddEvent={
                      canEdit
                        ? (staffId, dayIdx) =>
                            setSlotEventState({
                              staffId,
                              date: isoOfWeekday(dayIdx),
                              startHM: '09:00',
                              endHM: '10:00',
                            })
                        : undefined
                    }
                  />
                ) : staffViewMode === 'timeline' ? (
                  <StaffTimelineView
                    showInactive={showInactive}
                    weekStart={weekStart}
                    day={staffTimelineDay}
                    dayCounts={staffDayCounts}
                    countLimit={maxPatientsPerCourse}
                    companionVisitsByCell={companionVisitsByCell}
                    staffRows={staffTimelineRows}
                    visits={cockpitVisits}
                    events={staffEventsByStaff}
                    fixedAllDay={staffTimelineFixedBands}
                    markers={cockpitTimelineMarkers}
                    unsentIds={unsentBarIds}
                    canEdit={canEdit}
                    // 当日以前 (JST) は実績の可能性があるためドラッグ不可。
                    isPast={isoOfWeekday(staffTimelineDay) <= todayIsoJst}
                    assignedStaffByTemplateWeekday={assignedStaffByTemplateWeekday}
                    alwaysShowUnassignedRow
                    // 「担当なし」からの投入提案 (Phase 2-B/2-D)。
                    courseIdByTemplateWeekday={courseIdByTemplateWeekday}
                    suggestionBadges={suggestionBadges}
                    onSuggestCourse={canEdit ? handleSuggestCourse : undefined}
                    highlightStaffId={highlightStaffId}
                    onVisitClick={(visit) => setTimelineMenuVisit(visit)}
                    onVisitMove={(payload) => void handleTimelineVisitMove(payload)}
                    onEventClick={
                      canEdit ? (ev, staffId) => setTlEventEdit({ staffId, event: ev }) : undefined
                    }
                    // 氏名 ⠿ の DnD = その日の 2 人の予定を丸ごと入れ替え (確認ダイアログ経由)。
                    onStaffSwap={
                      canEdit
                        ? (payload) => {
                            setStaffSwapRunning(false);
                            setStaffSwap(payload);
                          }
                        : undefined
                    }
                    // 行アクション (PO 2026-08-22): リスト盤面のセルと同じ結線を使う。
                    onMarkOff={
                      canEdit
                        ? (staffId, dayIdx) => setOffPanel({ staffId, date: isoOfWeekday(dayIdx) })
                        : undefined
                    }
                    onAddVisit={
                      canEdit
                        ? (staffId, dayIdx) =>
                            setAddVisitState({
                              initial: { dates: [isoOfWeekday(dayIdx)], staffId },
                            })
                        : undefined
                    }
                    onAddEvent={
                      canEdit
                        ? (staffId, dayIdx) =>
                            setSlotEventState({
                              staffId,
                              date: isoOfWeekday(dayIdx),
                              startHM: '09:00',
                              endHM: '10:00',
                            })
                        : undefined
                    }
                  />
                ) : (
                  <StaffWeekBoard
                    showInactive={showInactive}
                    showCancelled={showCancelled}
                    // 曜日を選んだときはその曜日の列だけ (D2)。
                    onlyWeekday={typeof selectedDay === 'number' ? selectedDay : undefined}
                    dayCounts={staffDayCounts}
                    countLimit={maxPatientsPerCourse}
                    companionVisitsByCell={companionVisitsByCell}
                    templates={templates}
                    officeNameById={officeNameById}
                    visits={cockpitVisits}
                    assignedStaffByTemplateWeekday={assignedStaffByTemplateWeekday}
                    staffMap={staffMap}
                    // 固定イベントは最上段の帯が担当 (セルに二重表示しない)。
                    staffEventsByStaff={boardEventsByStaff}
                    weekStart={weekStart}
                    onPatientClick={handleOpenPatientDetail}
                    showAllStaff
                    onAddEvent={
                      canEdit
                        ? (staffId, date) =>
                            setSlotEventState({
                              staffId,
                              date: format(date, 'yyyy-MM-dd'),
                              startHM: '09:00',
                              endHM: '10:00',
                            })
                        : undefined
                    }
                    onEventClick={
                      canEdit ? (ev, staffId) => setTlEventEdit({ staffId, event: ev }) : undefined
                    }
                    // 週空間 A1: コース貼り付け DnD (weekly-space-design.md §4)。
                    courseIdByTemplateWeekday={canEdit ? courseIdByTemplateWeekday : undefined}
                    onCourseDrop={
                      canEdit
                        ? (courseId, staffId, weekday) =>
                            void handleCourseDropOnStaff(courseId, staffId, weekday)
                        : undefined
                    }
                    onVisitDrop={
                      canEdit
                        ? (visitId, staffId, weekday) =>
                            void handleVisitDropOnStaff(visitId, staffId, weekday)
                        : undefined
                    }
                    activeCourseDrag={courseDrag}
                    onCourseDragChange={setCourseDrag}
                    onCourseUnassign={
                      canEdit ? (args) => void handleCourseBandUnassign(args) : undefined
                    }
                    offByStaffWeekday={offByStaffWeekday}
                    // パレット (コースの表) は PO 判断で撤去 (2026-08-21)。
                    // 未割当の置き場と戻し先は「（担当なし）」行が担う。
                    alwaysShowUnassignedRow
                    // 「担当なし」からの投入提案 (Phase 2-B/2-D)。
                    suggestionBadges={suggestionBadges}
                    onSuggestCourse={canEdit ? handleSuggestCourse : undefined}
                    highlightStaffId={highlightStaffId}
                    onCourseUnassignDrop={canEdit ? handleCourseUnassignDrop : undefined}
                    onVisitUnassignDrop={canEdit ? handleVisitUnassignDrop : undefined}
                    reconcileMarkersByCell={cockpitMarkersByCell}
                    // ●未送信ドット (同期バーの集計が唯一の正・null=未計測)。
                    unsentVisitIds={unsentVisitIds}
                    unsentEventIds={unsentEventIds}
                    // 運転席 (Phase E): 訪問行のメニュー + セルアクション。
                    renderVisitMenu={
                      canEdit
                        ? (visit, weekday, trigger) =>
                            renderCockpitVisitMenu(visit, weekday, trigger)
                        : undefined
                    }
                    onMarkOff={
                      canEdit
                        ? (staffId, weekday) =>
                            setOffPanel({ staffId, date: isoOfWeekday(weekday) })
                        : undefined
                    }
                    onAddVisit={
                      canEdit
                        ? (staffId, weekday) =>
                            setAddVisitState({
                              initial: { dates: [isoOfWeekday(weekday)], staffId },
                            })
                        : undefined
                    }
                    // 過去日 (今日を含む) はセルアクションを出さない (タイムラインと同じ規則)。
                    todayIso={todayIsoJst}
                  />
                )}

                {/* コース提案 (Phase 2-B): 「担当なし」のコースを誰に入れるか。 */}
                {suggestCourse && canEdit ? (
                  <AssignSuggestionPopover
                    key={`${suggestCourse.courseId}:${suggestCourse.weekday}`}
                    date={isoOfWeekday(suggestCourse.weekday)}
                    // M1: 評価対象は「（担当なし）行に見えている訪問」そのもの。
                    visitIds={suggestBand?.visits.map((v) => v.id) ?? []}
                    courseLabel={suggestCourse.label}
                    visits={{
                      count: suggestBand?.visits.length ?? 0,
                      startTime: (suggestBand?.visits[0]?.start_time ?? '').slice(0, 5) || null,
                      endTime:
                        (suggestBand?.visits[suggestBand.visits.length - 1]?.end_time ?? '').slice(
                          0,
                          5,
                        ) || null,
                    }}
                    anchorEl={suggestCourse.anchorEl}
                    canEdit={canEdit}
                    submitting={suggestApplying}
                    onHoverCandidate={setHighlightStaffId}
                    onAssignCourse={(toStaffId) => void handleAssignCourseSuggestion(toStaffId)}
                    onSplit={handleSplitSuggestion}
                    onClose={() => {
                      setSuggestCourse(null);
                      setHighlightStaffId(null);
                    }}
                  />
                ) : null}

                {/* タイムラインで選んだ訪問のメニュー (バーは絶対配置のため
                    トリガーをここに置く)。リスト盤面でも「1件ずつ分けて入れる」
                    (2-B → 2-C) の受け皿として同じチップを使う。 */}
                {timelineMenuVisit && canEdit ? (
                  <div
                    // 別の訪問を選び直したらメニューを開き直す (defaultOpen は
                    // 初回マウントにしか効かないので key で作り直す)。
                    key={timelineMenuVisit.id}
                    className="flex items-center gap-2"
                    data-testid="staff-timeline-visit-menu"
                  >
                    {renderCockpitVisitMenu(
                      timelineMenuVisit,
                      timelineMenuVisit.weekday,
                      <button
                        type="button"
                        className="rounded border border-brand-primary bg-brand-primary/5 px-2 py-1 text-[11px] font-bold text-text-primary"
                      >
                        選択中: {timelineMenuVisit.patient_name ?? '（無名）'}{' '}
                        {(timelineMenuVisit.start_time ?? '').slice(0, 5)} — メニュー
                      </button>,
                      true,
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => setTimelineMenuVisit(null)}
                      aria-label="選択を解除"
                    >
                      ×
                    </Button>
                  </div>
                ) : null}
                <p className="text-[11px] text-text-muted">
                  訪問の行をクリックすると「今週だけ取消 / 担当変更 / 時刻変更 /
                  曜日移動」が選べます（すべて今週のみ・毎週の型は変わりません）。
                  コース帯（⠿）や訪問の行はドラッグでスタッフ間・曜日間の移動もできます。担当を外すときはコース帯の「×」か「（担当なし）」行へドラッグ。
                  セルにマウスを乗せると「🛌 休みにする / ＋訪問 /
                  ＋イベント」が出ます。ツールバーの「戻る」で取り消せます（取消も戻せます）。
                  カイポケとのズレは上の同期ストリップ（⇩ カイポケから取り込む / ⇧ カイポケへ送る /
                  🔄 同期確認）で確認し、選んだ行は盤面にゴースト（青点線=今ここ /
                  紫実線=こう変わる）で出ます。
                </p>
              </div>
            ) : /* Wave 18 Phase B-6: 「週」タブ選択時は CourseWeekOverview を表示 */
            activeTab === 'week' ? (
              <div
                id="course-week-overview-panel"
                role="tabpanel"
                aria-labelledby="course-day-tab-week"
                data-testid="course-week-overview-panel"
                className={cn(
                  'space-y-2',
                  // 週リストは内部スクロール (曜日ヘッダ固定) のため高さを委譲する。
                  weekViewMode === 'overview' && 'lg:flex lg:min-h-0 lg:flex-1 lg:flex-col',
                )}
              >
                {/* 訪問頻度 (設計 2026-10-30 §4): この週がお休みの週の方を薄く添える
                    (週の予定から消えたように見せない)。保留プールの「お休みの週」と同じ方。 */}
                {weekOffWeekPatients.length > 0 ? (
                  <p
                    className="shrink-0 text-[11px] text-text-muted"
                    data-testid="week-off-week-note"
                  >
                    この週はお休み：
                    {weekOffWeekPatients
                      .map(
                        (p) =>
                          `${p.name}（${offWeekLabel(coerceWeeklyPattern(p.weekly_pattern))}）`,
                      )
                      .join('、')}
                  </p>
                ) : null}
                {weekViewMode === 'timeline' ? (
                  /* T-3改: 週タイムライン (全コース縦積み・縦スクロールで一元閲覧). */
                  <WeekTimelineBoard
                    showInactive={showInactive}
                    options={weekTimelineOptions}
                    visits={overviewVisits}
                    eventFramesByWeekday={staffEventFramesByWeekday}
                    weekdayDates={weekdayDates}
                    // 同行モード中は患者詳細を抑止 (§7.1 N-2)。
                    onPatientClick={accompaniment.active ? undefined : handleOpenPatientDetail}
                    capacityByWeekday={weekTimelineCapacityByWeekday}
                    staffByWeekday={weekTimelineStaffByWeekday}
                    accompaniment={accompaniment.binding}
                    // 設計 §2-1 Phase 2: 週タイムラインの列も ⭐/プールカードの受け皿に。
                    // 同曜日なら 15分スナップで即配置・別曜日は「配置の確認」モーダル。
                    courseOpenByWeekday={weekTimelineCourseOpen}
                    dndEnabled={canEdit && !accompaniment.active}
                  />
                ) : (
                  <CourseWeekOverview
                    showInactive={showInactive}
                    templates={templates}
                    officeNameById={officeNameById}
                    eventFramesByWeekday={staffEventFramesByWeekday}
                    // 週リストも「今週だけ取消」を打消線で見せる (status 付き)。
                    visits={cockpitVisits}
                    onJumpToDay={(wd) => setSelectedDay(wd)}
                    staffEventsByStaff={staffEventsByStaff}
                    assignedStaffByTemplateWeekday={assignedStaffByTemplateWeekday}
                    staffMap={staffMap}
                    sameAddressKeyByPatientId={sameAddressKeyByPatientId}
                    onPatientClick={handleOpenPatientDetail}
                    staffCountFor={staffCountFor}
                    courseCodesMax={courseCodesMax}
                    maxPatientsPerCourse={maxPatientsPerCourse}
                    pfvCountFor={pfvCountFor}
                    managerCountFor={managerCountFor}
                    staffSummaryOffices={staffSummaryOffices}
                    freeGapsByCell={freeGapsByCell}
                    officeLatLngById={officeLatLngById}
                    accompaniment={accompaniment.binding}
                    // 設計 §2-1 Phase 2: 週リストのセルも受け皿に。時間軸が無いので
                    // 必ず「配置の確認」モーダルでコース(表示のみ)と時刻を決める。
                    dndEnabled={canEdit && !accompaniment.active}
                    pairLinkedCountByCell={pairLinkedCountByCell}
                  />
                )}
              </div>
            ) : (
              /* メイン: 当該曜日の盤面 (タイムライン or リスト) */
              <div
                id={`course-day-panel-${activeWeekday}`}
                role="tabpanel"
                aria-labelledby={`course-day-tab-${activeWeekday}`}
                className={cn(
                  'space-y-3',
                  // 日タイムラインは盤面内部スクロール (lg:h-full) のため、左ペイン
                  // (lg:overflow-hidden) からの高さチェーンをここでも繋ぐ必要がある。
                  // これが無いと盤面が内容高で描画され、下端がペインに切り捨てられて
                  // スクロール不能になる (2026-07-08 下端切れの正体)。
                  weekdayViewMode === 'timeline' && 'lg:flex lg:min-h-0 lg:flex-1 lg:flex-col',
                )}
                data-testid="course-day-table-list"
              >
                {/* PO 2026-07-09: スタッフ不足バナー (表示 A-E 列数 > 稼働スタッフ数)。
                    列は PFV/visit の和集合でも出るため、担当が足りない拠点を曜日単位で警告。 */}
                {staffShortageBanners.length > 0 ? (
                  <div className="space-y-1.5" data-testid="staff-shortage-banner">
                    {staffShortageBanners.map((b) => (
                      <div
                        key={b.officeId}
                        role="alert"
                        className="rounded border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning"
                      >
                        {b.message}
                      </div>
                    ))}
                  </div>
                ) : null}
                {/* Phase G-36: 表示モード切替 (タイムライン ⇄ リスト) は Card 2 の Row 2 へ移設済. */}
                {courseTablesForActiveDay.length === 0 ? (
                  <Card className="p-4 text-sm text-text-muted">
                    {WEEKDAY_LABELS[activeWeekday]}曜日の表示対象コースがありません。 拠点マスタの
                    コーステンプレート (定員) を確認してください。
                  </Card>
                ) : weekdayViewMode === 'timeline' ? (
                  /* T-1: 縦タイムライン (時間比例カード・読み取り専用). */
                  <div data-testid="course-day-timeline-view" className="lg:min-h-0 lg:flex-1">
                    <TimelineDayBoard
                      showInactive={showInactive}
                      columns={timelineColumns}
                      // スタッフ枠 (PO確定 2026-07-26): コース無し・イベントありの
                      // スタッフを盤面の列として編み込む (休みの人もスケジュールの一員)。
                      staffFrames={staffEventFramesByWeekday.get(activeWeekday) ?? []}
                      weekdayLabel={WEEKDAY_LABELS[activeWeekday] ?? ''}
                      // 同行モード中は通常のクリック/DnD/空き枠/イベントを全て抑止 (§7.1 N-2)。
                      onPatientClick={accompaniment.active ? undefined : handleOpenPatientDetail}
                      nowMinutes={timelineNowMinutes}
                      // T-2 ②-a: canEdit のときだけ空き枠クリック登録を解禁。
                      onFreeSlotClick={
                        canEdit && !accompaniment.active ? handleFreeSlotClick : undefined
                      }
                      // イベント帯クリック → 編集/削除 (canEdit のみ)。
                      onEventClick={
                        canEdit && !accompaniment.active ? handleTimelineEventClick : undefined
                      }
                      // T-2 ②-b: カード DnD (15分スナップ移動) は canEdit のみ。
                      dndEnabled={canEdit && !accompaniment.active}
                      // G1: 列ヘッダの担当スタッフ変更 (テーブルの dropdown と同機能)。
                      onChangeAssignedStaff={
                        canEdit && !accompaniment.active
                          ? (col, staffId) => {
                              if (!col.course) {
                                toast.warning(
                                  '先に「週を作る」でコースを作ってから担当を設定してください',
                                );
                                return;
                              }
                              void handleChangeAssignedStaff(col.course.id, staffId);
                            }
                          : undefined
                      }
                      isStaffMutating={updateCourseMut.isPending}
                      // G2: カード右下の × (訪問削除)。確認ダイアログは既存ハンドラが持つ。
                      onDeleteVisit={
                        canEdit && !accompaniment.active
                          ? (visitId, patientName) => {
                              void handleDeleteVisit(visitId, patientName);
                            }
                          : undefined
                      }
                      // G3: 「今週のみ」チップ → 固定訪問週間 (毎週の型) へ昇格。
                      onPromoteWeekOnly={
                        canEdit && !accompaniment.active
                          ? (patientId, patientName) => promoteWeekToFixed([patientId], patientName)
                          : undefined
                      }
                      accompaniment={accompaniment.binding}
                      accompanimentWeekday={activeWeekday}
                    />
                  </div>
                ) : (
                  /* T-1L: タイムライン兄弟の日リスト (モック意匠の整列グリッド・全情報保持).
                     共有コア WeekdayScheduleCard は提案ダイアログ専用に温存. */
                  <div data-testid="course-day-list-view">
                    <TimelineDayList
                      courses={weekdayListCourses}
                      staffFrames={staffEventFramesByWeekday.get(activeWeekday) ?? []}
                      onPatientClick={handleOpenPatientDetail}
                      // G2: 行末の × (訪問削除)。確認ダイアログは既存ハンドラが持つ。
                      onDeleteVisit={
                        canEdit
                          ? (visitId, patientName) => {
                              void handleDeleteVisit(visitId, patientName);
                            }
                          : undefined
                      }
                      // G3: 「今週のみ」チップ → 固定訪問週間 (毎週の型) へ昇格。
                      onPromoteWeekOnly={
                        canEdit
                          ? (patientId, patientName) => promoteWeekToFixed([patientId], patientName)
                          : undefined
                      }
                      accompaniment={accompaniment.binding}
                    />
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 右ペイン: 保留プール (sticky で追従) */}
          <aside
            // lg 以上は左ペインと同じ高さに固定され、プールの中だけスクロールする。
            className="rounded lg:min-h-0 lg:overflow-y-auto"
            data-testid="course-day-pool-pane"
            // Wave 37 Phase 3-C: 配置済み slot マップを serialize してテスト・debug 用に露出.
            // 形式: "patientId:slot,...,patientId:slot"
            // 新人同行で 2 人目を充足した複数名対応患者は slot1 が上乗せされる
            // (assignedSlotsForPool) ため、②カードが消えた状態がここにも反映される。
            data-assigned-slots={Array.from(assignedSlotsForPool.entries())
              .flatMap(([pid, slots]) => Array.from(slots).map((s) => `${pid}:${s}`))
              .sort()
              .join(',')}
          >
            {/*
              保留プール
              - Wave 18 Phase B-3: 希望曜日別グループ
              - Wave 18 Phase B-4: 希望時間表示
              - W37 Phase 3-B + 3-C: 複数スタッフ対応患者は assignedSlotsByPatient
                に応じて slot 0 / slot 1 の片方のみ未配置のカードを残す。
                draggableId に slot を含む。
            */}
            {/* Stage P-2: PoolOverviewPane が PoolGroupedByWeekday をラップし、
                「効果を計算」ボタン・delta バッジ・効果順ソートを追加する。
                患者カードクリック→詳細ダイアログへの既存導線は変更しない。 */}
            {poolCollapsed ? (
              // 畳んだ欄 = 細い帯。押すと開く (C)。畳んでいる間はこの帯が drop を受ける。
              <PoolCollapsedStrip
                count={poolPatients.length}
                onExpand={() => setPoolCollapsed(false)}
                disabled={!canEdit}
              />
            ) : null}
            {/* 畳んでいる間も中身は残す (「効果を表示」の結果などを消さないため)。 */}
            <div className={poolCollapsed ? 'hidden' : undefined}>
              <PoolOverviewPane
                onCollapse={() => setPoolCollapsed(true)}
                dropDisabled={poolCollapsed}
                patients={poolPatients}
                disabled={!canEdit}
                assignedSlotsByPatient={assignedSlotsForPool}
                partnerLocationByPatientSlot={partnerLocationByPatientSlot}
                isoYear={isoYear}
                isoWeek={isoWeek}
                officeId={officeId}
                onBulkInsert={canEdit ? () => setBulkPoolInsertOpen(true) : undefined}
                /*
                 * ⭐ の曜日ゲートは撤去 (`dnd-all-views-design-2026-09-08.md` §2-4)。
                 * どのビュー・どの曜日でも掴め、落とした先が違う曜日なら
                 * 「配置の確認」モーダルが問い直す。掴めるか否かは canEdit のみ。
                 */
                unregisteredPatients={unregisteredActivePatients}
                offWeekPatients={offWeekPatients}
                onOverviewItems={handlePoolOverviewItems}
                onClickUnregisteredPatient={handleOpenPoolPatientDetail}
                onOpenUnblock={(pid) => handleOpenPoolPatientDetail(pid, { autoUnblock: true })}
                renderCard={(p, slotInfo) => {
                  const wp = coerceWeeklyPattern(p.weekly_pattern);
                  // Phase G-44: 不足表示用. 複数体制患者は slot 単位で表示しているので
                  // 数値ラベルは出さない (= 既存 partnerAssigned バッジで十分).
                  const isMultiStaff =
                    (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff ===
                    true;
                  const shortageInfo =
                    !isMultiStaff && patientShortageById.has(p.id)
                      ? (patientShortageById.get(p.id) ?? null)
                      : null;
                  const draggableId = buildPoolDraggableId(p.id, slotInfo.slotIndex);
                  const cardData: PatientCardData = {
                    id: p.id,
                    name: p.name,
                    // タイムラインカードと同じ性別ウォッシュ意匠 (A-1 PO要望)。
                    sex: (p as { sex?: string | null }).sex ?? null,
                    caption: p.kana ?? undefined,
                    preferredTimeLabel: formatPreferredTimeLabel(wp),
                    serviceMinutes: wp.service_minutes ?? undefined,
                    sexRestriction:
                      (p.sex_restriction as 'female_only' | 'male_only' | null | undefined) ?? null,
                    requiresMultipleStaff:
                      (p as { requires_multiple_staff?: boolean | null }).requires_multiple_staff ??
                      null,
                    patientStatus: p.status ?? null,
                    // NG スタッフあり バッジ (§8-2 Phase 2). 患者一覧 (usePatients) が
                    // 載せている派生カウントをそのまま渡す。
                    ngStaffCount: p.ng_staff_count ?? null,
                    slotIndex: slotInfo.slotIndex,
                    partnerAssigned: slotInfo.partnerAssigned,
                    // Wave 38: 相方の現在地ラベル ("本店-A 15:00" など) を素通しする.
                    partnerLocationLabel: slotInfo.partnerLocationLabel ?? null,
                    // Phase G-44: 「希望 N、配置 X、不足 Y」 のラベル表示.
                    shortageInfo,
                  };
                  // ドラッグ開始時にゴーストへ流用するため「表示中のデータ」を記録。
                  poolCardDataRef.current.set(draggableId, cardData);

                  // ── 同行モード連携 ─────────────────────────────────────
                  //   ②カード (複数名対応・2人目未配置) を、同行モード中にクリック
                  //   したら、その患者の配置済み訪問を個別リンクとして一括トグルする
                  //   (既にコース選択に内包される訪問はスキップ)。モード中は通常の
                  //   カードクリック (患者詳細) は抑止する。
                  //   ②カードは患者単位の操作なので「患者単位」に絞っているときだけ armed。
                  const isSecondStaffCard =
                    isMultiStaff &&
                    slotInfo.slotIndex === 1 &&
                    slotInfo.partnerAssigned === true &&
                    accompaniment.binding.isVisitArmed;
                  const accSelectableVisitIds =
                    accompaniment.active && isSecondStaffCard
                      ? (placedVisitsByPatient.get(p.id) ?? [])
                          .map((v) => v.id)
                          .filter((id) => !accompaniment.binding.isVisitInSelectedCourse(id))
                      : [];
                  const accSelected =
                    accSelectableVisitIds.length > 0 &&
                    accSelectableVisitIds.every((id) => accompaniment.binding.isVisitSelected(id));
                  const handlePoolCardClick = () => {
                    if (accompaniment.active) {
                      if (isSecondStaffCard) {
                        // 全選択済みなら解除、そうでなければ全選択 (タイムライン選択と同言語)。
                        const { toggleIds } = planSecondStaffToggle(
                          accSelectableVisitIds,
                          accompaniment.binding.isVisitSelected,
                        );
                        for (const id of toggleIds) accompaniment.binding.toggleVisit(id);
                      }
                      return; // モード中は患者詳細を開かない。
                    }
                    handleOpenPoolPatientDetail(p.id);
                  };
                  return (
                    <PatientCard
                      draggableId={draggableId}
                      patient={cardData}
                      disabled={!canEdit}
                      // 保留プールの患者カードクリックで詳細 + プール投入提案を開く.
                      // 同行モード中は②カードで訪問をトグル選択 (詳細は抑止)。
                      onCardClick={handlePoolCardClick}
                      selected={accSelected}
                    />
                  );
                }}
              />
            </div>
          </aside>
        </div>

        <DragOverlay>
          {/* タイムラインカード: カード実寸ゴースト (時間=面積のまま動く)。 */}
          {activeTlVisit ? <TlVisitDragGhost visit={activeTlVisit} /> : null}
          {/* 同住所ペア: 2名セットのままペアボックス実寸ゴースト。 */}
          {activeTlPairVisits ? <TlPairDragGhost visits={activeTlPairVisits} /> : null}
          {/* ⭐チケット: プールで見えているカードと同じ内容のゴースト。 */}
          {activeSpecialTicket ? <SpecialTicketCard ghost ticket={activeSpecialTicket} /> : null}
          {activePoolCard ? (
            // プールカード: 表示中と同一情報のカード実寸ゴースト (PatientCard 流用)。
            <PatientCard
              ghost
              draggableId={buildPoolDraggableId(activePoolCard.id, activePoolCard.slotIndex)}
              patient={activePoolCard}
            />
          ) : activePatientId ? (
            (() => {
              // フォールバック (ref 未登録時): 性別ウォッシュの簡易ゴースト。
              const p = patientById.get(activePatientId);
              const pal = genderPalette((p as { sex?: string | null } | undefined)?.sex);
              return (
                <div
                  className="flex h-full w-full cursor-grabbing items-center rounded-lg border border-l-[3px] px-2 py-1 text-xs font-bold shadow-[var(--shadow-md)]"
                  style={{
                    background: pal.bg,
                    borderColor: pal.ln,
                    borderLeftColor: pal.bar,
                    color: pal.ink,
                  }}
                >
                  {p?.name ?? activePatientId}
                </div>
              );
            })()
          ) : null}
        </DragOverlay>

        {/* T-2 ②-a: 空き枠クリック → 登録モーダル (訪問 / 会議・イベント切替) */}
        <SlotRegisterDialog
          open={slotRegState != null}
          context={
            slotRegState
              ? {
                  courseLabel: `${slotRegState.col.officeName}${slotRegState.col.template.label}`,
                  staffName: slotRegState.col.assignedStaff?.name ?? null,
                  weekdayLabel: WEEKDAY_LABELS[activeWeekday] ?? '',
                  gapStartMin: slotRegState.gap.startMin,
                  gapEndMin: slotRegState.gap.endMin,
                  canRegisterEvent: slotRegState.col.assignedStaff != null,
                }
              : null
          }
          patients={slotPatientOptions}
          busy={placeAndFixMut.isPending}
          onRegisterVisit={(args) => {
            const tplId = slotRegState?.col.template.id;
            if (!tplId) return;
            void handleSlotRegisterVisit({ ...args, courseTemplateId: tplId });
          }}
          onSwitchToEvent={handleSlotSwitchToEvent}
          onClose={() => setSlotRegState(null)}
        />
        {slotEventState ? (
          <TimelineEventAddDialog
            open
            onClose={() => setSlotEventState(null)}
            // D-1: 全登録スタッフ (他コース担当・管理職含む・在籍中のみ) から複数選択。
            staffOptions={allStaff
              .filter((s) => s.status === 'active')
              .map((s) => ({ id: s.id, name: s.name }))}
            defaultStaffIds={slotEventState.staffId ? [slotEventState.staffId] : []}
            defaultDate={slotEventState.date}
            defaultStart={slotEventState.startHM}
            defaultEnd={slotEventState.endHM}
          />
        ) : null}
        {/* イベント帯クリック → 編集/削除 (既存 EventEditDialog 流用) */}
        {tlEventEdit ? (
          <EventEditDialog
            staffId={tlEventEdit.staffId}
            event={tlEventEdit.event}
            open
            onOpenChange={(o) => {
              if (!o) setTlEventEdit(null);
            }}
          />
        ) : null}
        {/* イベントをカイポケへ送る (Phase 3・職員スケジュールタブ) */}
        <SendEventsToKaipokeDialog
          open={sendEventsOpen}
          onClose={() => setSendEventsOpen(false)}
          weekStartIso={format(weekStart, 'yyyy-MM-dd')}
        />
        {/* カイポケからイベントのみ取り込む (逆方向) */}
        <ImportEventsFromKaipokeDialog
          open={importEventsOpen}
          onClose={() => setImportEventsOpen(false)}
          weekStartIso={format(weekStart, 'yyyy-MM-dd')}
        />
        {/* T-2 ②-b: カード DnD 後の二択 (この週だけ / 固定パターン) */}
        {/* ＋訪問（任意日付の訪問追加）— 患者/日付(複数)/時刻/所要 → 提案 → 反映先。 */}
        {addVisitState ? (
          <AddVisitAnywhereDialog
            open
            onOpenChange={(o) => {
              if (!o) setAddVisitState(null);
            }}
            isoYear={isoYear}
            isoWeek={isoWeek}
            patients={addVisitPatients}
            poolPatientIds={addVisitPoolIds}
            staffOptions={cockpitStaffOptions}
            offices={offices}
            courseTemplates={addVisitCourseTemplates}
            initial={addVisitState.initial}
            todayIso={todayIsoJst}
            proposeSlots={(req) => proposeSlotsMut.mutateAsync(req)}
            loadPatientWeekVisits={loadPatientWeekVisits}
            loadPatientSubOfficeIds={loadPatientSubOfficeIds}
            onExecute={handleAddVisitExecute}
            submitting={addVisitSubmitting}
          />
        ) : null}

        {/* ＋訪問の結果画面 (§3-3 ⑤ / Phase 4)。部分失敗を日付ごとに列挙する。 */}
        {addVisitResult ? (
          <AddVisitResultDialog
            open
            onOpenChange={(o) => {
              if (!o) setAddVisitResult(null);
            }}
            patientName={addVisitResult.patientName}
            rows={addVisitResult.rows}
            onUndo={
              addVisitResult.undoWeeks.length > 0
                ? () => void handleUndoWeeks(addVisitResult.undoWeeks)
                : undefined
            }
          />
        ) : null}

        {/* 週空間 Phase E: 「📐 型も変える…」= 反映先の 2 択 (§2.4 共通部品)。 */}
        <Dialog
          open={masterScopeVisit != null}
          onOpenChange={(o) => {
            if (!o) setMasterScopeVisit(null);
          }}
        >
          <DialogContent className="max-w-sm" data-testid="cockpit-master-scope-dialog">
            <DialogHeader>
              <DialogTitle className="text-sm">反映先を選ぶ</DialogTitle>
              <DialogDescription className="text-[11px]">
                {masterScopeVisit?.patient_name ?? 'この患者'}様の今週の予定を毎週の型
                （固定訪問週間）に反映しますか？
              </DialogDescription>
            </DialogHeader>
            <ChangeScopeChoice
              value={masterScope}
              onChange={setMasterScope}
              disabled={bulkSyncWeekToFixedMut.isPending}
            />
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setMasterScopeVisit(null)}
                disabled={bulkSyncWeekToFixedMut.isPending}
              >
                やめる
              </Button>
              <Button
                type="button"
                disabled={bulkSyncWeekToFixedMut.isPending}
                data-testid="cockpit-master-scope-confirm"
                onClick={() => {
                  const v = masterScopeVisit;
                  setMasterScopeVisit(null);
                  if (!v) return;
                  if (masterScope === 'pattern') {
                    promoteWeekToFixed([v.patient_id], v.patient_name ?? 'この患者様');
                  } else {
                    toast.info('今週のままにしました（毎週の型は変わりません）');
                  }
                }}
              >
                決定
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* この訪問だけカイポケのサービス内容に合わせる (§2 / mig 0078)。 */}
        <ServiceContentDialog
          open={serviceContentVisit != null}
          onOpenChange={(o) => {
            if (!o) setServiceContentVisit(null);
          }}
          patientName={serviceContentVisit?.patient_name ?? 'この患者'}
          current={serviceContentVisit?.kaipoke_service_override ?? null}
          submitting={visitServiceOverrideMut.isPending}
          onSubmit={(serviceContent) => {
            const v = serviceContentVisit;
            setServiceContentVisit(null);
            if (!v) return;
            void handleVisitServiceOverride(v, serviceContent);
          }}
        />

        {/* 週空間 Phase E: スタッフ入れ替え (氏名 ⠿ DnD) の確認 (PO 要望 2026-08-22)。 */}
        <Dialog
          open={staffSwapPlan != null}
          onOpenChange={(o) => {
            // 実行中は閉じない (途中経過が見えないまま消えると誤解を生む)。
            if (!o && !staffSwapRunning) setStaffSwap(null);
          }}
        >
          <DialogContent className="max-w-md" data-testid="cockpit-staff-swap-dialog">
            <DialogHeader>
              <DialogTitle className="text-sm">
                {staffSwapPlan
                  ? `${staffSwapPlan.fromName}さん と ${staffSwapPlan.toName}さん の ${format(addDays(weekStart, staffSwapPlan.day), 'M/d')}(${WEEKDAY_LABELS[staffSwapPlan.day] ?? ''}) の予定を入れ替えますか？`
                  : ''}
              </DialogTitle>
              <DialogDescription className="text-[11px]">
                この日の担当だけを丸ごと交換します（今週だけ・毎週の型は変わりません）。
              </DialogDescription>
            </DialogHeader>
            {staffSwapPlan ? (
              <ul className="space-y-1 text-xs" data-testid="cockpit-staff-swap-summary">
                {(
                  [
                    [staffSwapPlan.fromName, staffSwapPlan.from],
                    [staffSwapPlan.toName, staffSwapPlan.to],
                  ] as const
                ).map(([name, side]) => (
                  <li key={name}>
                    <b>{name}</b>: {side.visitIds.length} 件
                    {side.labels.length > 0 ? `（${[...new Set(side.labels)].join('・')}）` : ''}
                  </li>
                ))}
                {staffSwapPlan.notes.map((n) => (
                  <li key={n} style={{ color: 'var(--warning-fg, #b45309)' }}>
                    ⚠ {n}
                  </li>
                ))}
                {staffSwapPlan.blockers.map((n) => (
                  <li key={n} style={{ color: 'var(--danger-fg, #b91c1c)' }}>
                    ✋ {n}
                  </li>
                ))}
              </ul>
            ) : null}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setStaffSwap(null)}
                disabled={staffSwapRunning}
              >
                やめる
              </Button>
              <Button
                type="button"
                data-testid="cockpit-staff-swap-confirm"
                disabled={staffSwapPlan?.blocked === true || staffSwapRunning}
                onClick={() => void handleStaffSwapConfirm()}
              >
                入れ替える
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        <TimelineMoveDialog
          open={tlMoveState != null}
          context={
            tlMoveState
              ? {
                  patientName: (() => {
                    const names = tlMoveState.visits.map(
                      (v) => patientById.get(v.patient_id)?.name ?? v.patient_name ?? v.patient_id,
                    );
                    return tlMoveState.visits.length >= 2
                      ? `${names.join('・')}（同住所2名セット）`
                      : (names[0] ?? '');
                  })(),
                  fromLabel: `${tlMoveState.fromCol.officeName}${tlMoveState.fromCol.template.label}`,
                  toLabel: `${tlMoveState.toCol.officeName}${tlMoveState.toCol.template.label}`,
                  weekdayLabel: WEEKDAY_LABELS[activeWeekday] ?? '',
                  oldTimeHM: (tlMoveState.visits[0]?.start_time ?? '').slice(0, 5),
                  newTimeHM: fmtHM(tlMoveState.newStartMin),
                  durationMin: tlMoveState.durationMin,
                  courseChanged: tlMoveState.toCol.template.id !== tlMoveState.fromCol.template.id,
                  // 完全固定 (赤) を含む移動は注意書き付きで許可 (PO 決定 2026-08-09)。
                  lockedNotice: tlMoveState.visits.some((v) => v.movability === 'locked'),
                }
              : null
          }
          busy={visitMoveWeekOnlyMut.isPending || bulkSyncWeekToFixedMut.isPending}
          onConfirm={(scope) => void handleTlMoveConfirm(scope)}
          onClose={() => setTlMoveState(null)}
        />

        {/* 2026-09-08: 配置の確認モーダル (時間軸のないビュー / ⭐ の曜日移動) */}
        {placementConfirm ? (
          <PlacementConfirmDialog
            open={placementConfirm.open}
            onOpenChange={(o) => {
              if (!o) closePlacementConfirm();
            }}
            subject={placementConfirm.subject}
            target={placementConfirm.target}
            defaultStart={placementConfirm.defaultStart}
            onConfirm={(args) => void handlePlacementConfirm(args)}
          />
        ) : null}

        {/* 409: 移動先の曜日に既に追加枠 (○) があるときの二段目の確認 (§2-3) */}
        {placementConflict ? (
          <PlacementConflictConfirmDialog
            open={placementConflict.open}
            weekdayLabel={placementConflict.weekdayLabel}
            onOpenChange={(o) => {
              if (!o) setPlacementConflict(null);
            }}
            onConfirm={() => {
              const c = placementConflict;
              setPlacementConflict(null);
              void applyExistingSpecialMarkPlace(
                c.existingMarkId,
                c.ticket,
                c.courseTemplateId,
                c.startTime,
              );
            }}
          />
        ) : null}

        {/* Wave 37 Phase 3-C: 相方コース選択ダイアログ */}
        {partnerDialogState ? (
          <PartnerCourseDialog
            open={partnerDialogState.open}
            primaryTemplate={partnerDialogState.primaryTemplate}
            candidateTemplates={partnerDialogState.candidateTemplates}
            primaryOfficeName={partnerDialogState.primaryOfficeName}
            contextLabel={partnerDialogState.contextLabel}
            onConfirm={(secondaryId) => void handlePartnerConfirm(secondaryId)}
            onCancel={() => closePartnerDialog()}
          />
        ) : null}

        {/* Schedule Advisor Phase 1: スケジュール健康診断ダイアログ (read-only). */}
        <ScheduleHealthDialog
          open={scheduleHealthOpen}
          onClose={() => setScheduleHealthOpen(false)}
          isoYear={isoYear}
          isoWeek={isoWeek}
          officeId={officeId}
          weekLabel={isoWeekLabel}
          // scope-optimization W2: 「移動が多いコース」から範囲最適化へのワンクリック導線.
          // 行の拠点 (courseOfficeId) を引き継ぐため、全拠点表示からでも対策計算できる.
          onOptimizeCourse={(courseCode, weekdayFilter, courseOfficeId) => {
            setScheduleHealthOpen(false);
            setScopeOptimizeInitialScope({
              weekdays: weekdayFilter === 'all' ? null : [weekdayFilter],
              courseCodes: [courseCode],
            });
            setScopeOptimizeInitialOfficeId(courseOfficeId);
            setScopeOptimizeOpen(true);
          }}
        />

        {/* scope-optimization W1-W3: 範囲最適化ダイアログ (simulate + 先頭N手適用 +
            タイムライン表示。全拠点モードではダイアログ内で拠点を選べる). */}
        <ScopeOptimizeDialog
          open={scopeOptimizeOpen}
          onClose={() => setScopeOptimizeOpen(false)}
          isoYear={isoYear}
          isoWeek={isoWeek}
          officeId={officeId}
          weekLabel={isoWeekLabel}
          canEdit={canEdit}
          initialScope={scopeOptimizeInitialScope}
          initialOfficeId={scopeOptimizeInitialOfficeId}
          offices={offices.map((o) => ({ id: o.id, name: o.name }))}
          patientMetaById={patientRowMetaById}
        />

        {/* W-2: プール一括投入ダイアログ (simulate → 見せる4点 → apply). */}
        <BulkPoolInsertDialog
          open={bulkPoolInsertOpen}
          onClose={() => setBulkPoolInsertOpen(false)}
          isoYear={isoYear}
          isoWeek={isoWeek}
          officeId={officeId}
          poolPatients={poolPatients.map((p) => ({
            id: p.id,
            name: p.name,
            primary_office_id: p.primary_office_id ?? null,
          }))}
          offices={offices.map((o) => ({ id: o.id, name: o.name }))}
          onOpenPatientDetail={handleOpenPoolPatientDetail}
        />

        {/* Phase G-91 / Wave N-2: 自動スタッフ割当の確認レビューフロー (連続 / 性別) + お知らせ. */}
        <AssignWarningDialog
          open={assignWarningOpen}
          onClose={() => {
            setAssignWarningOpen(false);
            // W-11 / 4段ソルバ v2.0: 整合のため review/notices/残留違反/Stage通知すべてクリアする。
            setReviewItems([]);
            setAutoCommittedNotices([]);
            setUnresolvedWarnings([]);
            setUnresolvedNgWarnings([]);
            setSecondaryConstraintWarnings([]);
            setManagerMobilizedNotices([]);
            setCrossOfficeNotices([]);
            setRescueSwapNotices([]);
          }}
          reviewItems={reviewItems}
          onApply={handleApplyReview}
          applying={reviewApplying}
          notices={autoCommittedNotices}
          unresolvedWarnings={unresolvedWarnings}
          unresolvedNgWarnings={unresolvedNgWarnings}
          secondaryConstraintWarnings={secondaryConstraintWarnings}
          managerMobilizedNotices={managerMobilizedNotices}
          crossOfficeNotices={crossOfficeNotices}
          rescueSwapNotices={rescueSwapNotices}
        />

        {/* NG スタッフ §7-2: 移動 / 配置 / 空き枠登録が NG / 性別に抵触したときの確認. */}
        <ConstraintOverrideConfirmDialog {...placementConstraintConfirm.dialogProps} />

        {/* NG スタッフ §7-2: 手動でのコース担当変更が NG / 性別に抵触したときの確認. */}
        <ConstraintOverrideConfirmDialog
          open={constraintConfirm !== null}
          warnings={constraintConfirm?.warnings ?? []}
          applying={updateCourseMut.isPending}
          onCancel={() => setConstraintConfirm(null)}
          onConfirm={() => {
            if (!constraintConfirm) return;
            void handleChangeAssignedStaff(
              constraintConfirm.courseId,
              constraintConfirm.staffId,
              true,
            );
          }}
        />

        {/* P3-⑥: 週次ガイドダイアログ (案内のみ・BE 変更なし). */}
        <WeeklyRitualGuideDialog
          open={weeklyRitualGuideOpen}
          onClose={() => setWeeklyRitualGuideOpen(false)}
        />

        {/* 「週を作る」: 固定訪問から生成 (= 下の確認付きの従来動作) / 前の週をコピー。 */}
        <MakeWeekDialog
          open={makeWeekOpen}
          onOpenChange={setMakeWeekOpen}
          targetWeekStart={weekStartStr}
          isPastWeek={isPastWeekForCopy}
          onChooseFixed={handleGenerateWeek}
          fixedDisabledReason={generateBlockedReason}
          onCopied={handleCopied}
        />

        {/* PO 2026-07-10: 生成済みの週への「週を生成」再実行の誤操作対策。
            当週に訪問が実在する場合のみ表示 (訪問 0 件は即実行で挙動不変)。 */}
        <Dialog
          open={generateWeekConfirmOpen}
          onOpenChange={(o) => {
            if (!o && !generateWeekMut.isPending) setGenerateWeekConfirmOpen(false);
          }}
        >
          <DialogContent className="max-w-md" data-testid="generate-week-confirm">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Rakusuke pose="think" className="h-10 shrink-0" />
                この週を型から作りますか？
              </DialogTitle>
              <DialogDescription data-testid="generate-week-confirm-text">
                型から {generateToAdd ?? 0} 件を作ります
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setGenerateWeekConfirmOpen(false)}
                disabled={generateWeekMut.isPending}
              >
                キャンセル
              </Button>
              <Button
                type="button"
                variant="destructive"
                onClick={handleConfirmGenerateWeek}
                disabled={generateWeekMut.isPending}
                data-testid="generate-week-confirm-ok"
              >
                {generateWeekMut.isPending ? (
                  <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />
                ) : (
                  <RefreshCw className="mr-1 h-4 w-4" aria-hidden />
                )}
                作成する
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* 患者スケジュール詳細 (固定枠 vs 今週 + 個別反映)
            条件付きレンダリングで unmount を保証 (hooks の lazy 起動). */}
        {patientDetailId !== null ? (
          <PatientScheduleDetailDialog
            patientId={patientDetailId}
            open
            onClose={handleClosePatientDetail}
            isoYear={isoYear}
            isoWeek={isoWeek}
            canEdit={canEdit}
            // プール由来クリックのときだけプール投入提案セクションを表示する.
            // (Stage P-3 以降は個別フロー専用。DiffAddDialog は廃止済み)
            enablePoolProposal={patientDetailPoolMode}
            officeId={officeId}
            autoRequestOvercapacity={patientDetailAutoOvercapacity}
            autoRequestUnblock={patientDetailAutoUnblock}
            patientMetaById={patientRowMetaById}
          />
        ) : null}

        {/* 同行モードの下部固定バー (§7.1)。active のときだけ描画。 */}
        {accompaniment.bar ? <AccompanimentBar {...accompaniment.bar} /> : null}

        {/* NG スタッフ §7-2: 同行登録が NG / 性別に抵触したときの確認 (ack 再送)。 */}
        <ConstraintOverrideConfirmDialog {...accompaniment.constraintDialogProps} />
      </section>
    </DndContext>
  );
}
