'use client';

/**
 * SyncBar — スケジュールの画面の上の「カイポケ」の帯 (すべての拠点で 1 行だけ)。
 * 設計: docs/plans/renkei-page-redesign-design-2026-12-05.md §16 (連携の段階 3)。
 *
 * 普段は **1 行だけ**:
 *   「カイポケ」+ 状態 (✓カイポケと同じ / ⚠違いがあります / ?まだ読んでいません) +
 *   [⇩ カイポケから取り込む N] [⇧ カイポケへ送る M] [確かめる] [詳しく K ▾]
 *
 * ボタンを押した時だけ、その作業の欄が直下に開く (同時に 1 つ):
 *   ⇩取り込む … ［確かめる］で見つかった「カイポケ側が違う」予定をカード行で並べる。
 *                行を選ぶと「何から何へ」表 + 盤面ゴースト。まだ読んでいなければ開いた時に自動で読む。
 *   ⇧送る     … ●未送信 (らく助で変えた分) をカード行で並べる。今日と過去の日は出さない。
 *                送れない行 (准看/一般・担当なし) は薄く + 理由。月をまたぐ週は月ごとに分けて送る。
 *   確かめる   … 押すとカイポケを読む → らく助の作業中演出 → 3 つのまとめ。
 *   詳しく     … 名簿を確かめる・職種とサービス内容の違い・この週の記録。
 *
 * 今日の同期の旗が ON の拠点では、⇩・⇧ の欄に「今日の同期の一覧（見るだけ）」の入口を足す
 * (同じ名前のボタンは作らない・§16-2)。
 *
 * ロジックは従来どおり:
 *   ●未送信 = `useUnsentSummary` (RPA なし・保存済み CSV との差分)
 *   確かめる = `useKaipokeReconcile` (イベント → 訪問 → 全曜日差分の直列)
 * 当日以前 (JST) は実績が付いている可能性があるため送信対象外 (BE も 422)。
 */
import * as React from 'react';
import Link from 'next/link';
import { toast } from 'sonner';

import { RakusukeWorking } from '@/components/brand/Rakusuke';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  DailySyncDialog,
  OfficePicker,
  useDailySyncBand,
} from '@/components/daily-sync/DailySyncBar';
import { KaipokeHumanCheckNotice } from '@/components/integrations/KaipokeHumanCheck';
import { MonthSendCheck, SendCheckNotice } from '@/components/integrations/SendCheckNotice';
import { ApiError } from '@/lib/api-client';
import { fmtWhen } from '@/lib/format/when';
import { buildMonthGroups, looksUnexpanded } from '@/lib/kaipoke/monthGroups';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import {
  useCorrectionItems,
  useExpandStatus,
  useSendEventsOutbound,
  useStartApply,
  useStartDiffLocal,
} from '@/lib/queries/integrations';
import { useMonthSend } from '@/lib/queries/monthSend';
import { useUnsentSummary, useVisitServiceOverride } from '@/lib/queries/cockpit';
import { useUpdateStaff } from '@/lib/queries/staff';
import type { MasterReconcileQualification } from '@/lib/schemas/integration';
import { STAFF_QUALIFICATION_VALUES, type StaffQualification } from '@/lib/schemas/staff';
import { inactiveStatusLabel } from '@/lib/schemas/patient';
import type { CockpitCorrectionItem, UnsentSummaryRead } from '@/lib/schemas/v2/cockpit';
import { DiffDetailCard } from './DiffDetailCard';
import {
  correctionItemToMarker,
  fmtMd,
  itemField,
  itemSide,
  resolveDayInWeek,
  unsentEventKey,
  unsentEventToMarker,
  unsentVisitKey,
  type CockpitMarker,
  type CockpitMarkerSide,
} from './reconcileMarkers';
import { SyncStripRow, type SyncRowTone } from './SyncStripRow';
import { useKaipokeReconcile, type CockpitDiff, type ReconcilePhase } from './useKaipokeReconcile';
import { cn } from '@/lib/utils';

/** 全件ボタンの 2 段クリック猶予 (モックと同じ 3 秒)。 */
const ARM_MS = 3_000;

/** JST の「今日」(BE と同じ Asia/Tokyo 基準)。 */
export function todayIsoJst(): string {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
}

/** 開いている欄 (同時に 1 つ)。 */
type PanelKey = 'in' | 'out' | 'check' | 'more';

/** "YYYY-MM-DD" に日数を足す (ローカル日付・時差の影響を受けない)。 */
function addDaysIso(isoDate: string, days: number): string {
  const [y, m, d] = isoDate.split('-').map(Number);
  const x = new Date(y as number, (m as number) - 1, (d as number) + days);
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`;
}

/** "YYYY-MM" → 「12」(月の数だけ)。 */
const monthNo = (m: string) => String(Number(m.slice(5, 7)));

type DiffAction = 'add' | 'update' | 'delete';

const ACTION_TAG: Record<DiffAction, { label: string; tone: SyncRowTone }> = {
  add: { label: '新規', tone: 'add' },
  update: { label: '変更', tone: 'update' },
  delete: { label: '取消', tone: 'delete' },
};

/** ⇩ 取り込む側の補足 (カイポケが正)。 */
const IN_NOTE: Record<DiffAction, string> = {
  add: 'カイポケにだけある',
  update: 'カイポケ側で変わっている',
  delete: 'カイポケで消えている',
};

/** ⇧ 送る側の補足 (らく助が正)。 */
const OUT_NOTE: Record<DiffAction, string> = {
  add: 'らく助にだけある',
  update: 'らく助で変えました',
  delete: 'らく助で取消しました',
};

/**
 * RPA 未対応の行に付ける理由 (S3 完了まで・kaipoke-service-content-design.md §3)。
 * 准看/一般のサービス内容は RPA が固定値で登録してしまうため送らない。
 * 判定そのものは BE (`rpa_unsupported`) が持ち、FE は表示だけ。
 */
const RPA_UNSUPPORTED_NOTE =
  '准看護師／一般の登録は、らく助からはまだ送れません。カイポケで直接登録してください';

/** 連携の画面の場所 (帯から飛ぶ先)。どれも新しい画面にだけある欄なので、`?view=new` でその回だけ
 *  新しい画面を開く (既定は前の画面・renkei-old-screen-default-design-2026-12-07 §3-3)。 */
const RENKEI_TROUBLE_HREF = '/integrations/kaipoke?view=new#trouble';
const RENKEI_PREP_SEND_HREF = '/integrations/kaipoke?view=new#prep-step-2';
const RENKEI_SYSTEM_HREF = '/integrations/kaipoke?view=new#system';

/**
 * 担当なしの行に付ける理由 (2026-09-03 の事故)。カイポケのスケジュール表CSVは
 * 職員未割当の行を出さないため、送っても確認できず add を繰り返す。
 * 判定そのものは BE (`unassigned`) が持ち、FE は表示だけ。
 */
const UNASSIGNED_NOTE = '担当が付いていない予定はカイポケへ送れません。先に担当を付けてください';

/** 送れない追加と一緒に待たせる取消の理由。取消そのものに抜けは無い (BE の `partner_deletes`)。 */
const WAITING_DELETE_NOTE =
  '同じ患者様に、カイポケへ送れない追加の予定があるため、この取消も待っています。先にその予定を合わせてください';

/** 登録の抜けなどで送れない行の理由 (判定は BE の `blocked_code`・相手ごとの理由は上の案内)。 */
const INCOMPLETE_NOTE =
  '登録の抜けか時刻の食い違いがあるため、カイポケへ送れません。上の「送れない予定」で理由を確かめてください';

/**
 * 非稼働患者の行 (患者ステータス連動・design 2026-09-09 §3-5)。判定は BE
 * (`correction_items.inactive_patient`) が持ち、FE は表示だけ。
 *
 * **同じフラグが向きの違う 2 種類の行に立つ**ので、action で読み替える:
 *   delete … カイポケに残っている非稼働患者の行 = 削除候補 (送れば消える)
 *   add    … らく助に無い (= 取り消した) 行をカイポケが持っている
 *            → 取り込むと復活してしまうので **取り込まない**
 * 種別タグ (新規/変更/取消) は置き換えず、その右に補助バッジとして足す。
 */
const INACTIVE_PATIENT_TAG: Record<'add' | 'delete' | 'update', string> = {
  delete: '非稼働患者（削除候補）',
  add: '非稼働患者（取り込まない）',
  update: '非稼働患者',
};
const INACTIVE_PATIENT_NOTE: Record<'add' | 'delete' | 'update', string> = {
  delete: '非稼働患者の行（削除候補）',
  add: '非稼働患者の行（取り込むと予定が復活します）',
  update: '非稼働患者の行',
};

/** 非稼働患者の補助バッジ (種別タグの右)。 */
function inactivePatientTag(action: DiffAction, testId: string) {
  return {
    label: INACTIVE_PATIENT_TAG[action],
    tone: 'inactive' as SyncRowTone,
    title: 'らく助では稼働中でない患者様の行です',
    testId,
  };
}

/** BE の差分 action → 表示上の 3 種別。 */
function diffAction(action: string): DiffAction {
  if (action === 'add') return 'add';
  if (action === 'delete') return 'delete';
  return 'update'; // edit / date_change
}

export interface SyncBarProps {
  /** 対象週の月曜 (YYYY-MM-DD)。 */
  weekStartIso: string;
  canEdit: boolean;
  /** CSV の氏名 → staff_id (ゴーストのセル解決用)。 */
  staffIdByName?: Map<string, string>;
  /** staff_id → 氏名 (差分カードの表示用)。 */
  staffNameById?: Map<string, string>;
  /** 選択中の差分を親へ (盤面ゴースト)。null = 選択解除。 */
  onSelectDiff: (marker: CockpitMarker | null) => void;
  /**
   * ●未送信の突合キー集合を親へ (盤面/タイムラインの ● ドット)。
   * 訪問 = `unsentVisitKey(日付, 開始時刻, 患者名)` / イベント = `unsentEventKey(id)`。
   * **未取得の間は呼ばない** — 親は「まだ分からない」と「送信済み」を区別する。
   */
  onUnsentChange?: (keys: Set<string>) => void;
  /** 値が変わると未送信を数え直す (盤面を操作した直後など)。 */
  reloadKey?: number;
  /** RPA が空いていれば自動で 1 回だけ［確かめる］を始める。 */
  autoStartReconcile?: boolean;
  /**
   * スケジュールで選んでいる拠点 (null = 全拠点)。今日の同期の旗の判定に使う
   * (選んだ拠点の旗だけで決める・§16-2)。
   */
  officeId?: string | null;
  className?: string;
  /**
   * 帯と同じ行の右に並べる道具 (職員の表示の「職員の道具」・
   * schedule-unit-switch-design-2026-10-21.md D3)。
   */
  extra?: React.ReactNode;
}

interface UnsentRow {
  id: string;
  kind: 'visit' | 'event';
  action: DiffAction;
  dateIso: string | null;
  /** 「久須見 様 14:00」など。 */
  headline: string;
  /** 「担当 熊澤 → 佐藤」など (無ければ空)。 */
  change: string;
  marker: CockpitMarker | null;
  /** 盤面の予定と突き合わせるキー (● ドット用)。解決できないときは null。 */
  matchKey: string | null;
  /**
   * RPA がカイポケへ正しく登録できない行 (S3 完了まで・BE 判定)。
   * true の間は送信対象から外す。
   */
  rpaUnsupported: boolean;
  /**
   * 担当が付いていない行 (職員1が空/'-'・BE 判定)。
   * カイポケへ送っても現況CSVに出てこないため送信対象から外す。
   */
  unassigned: boolean;
  /** 登録の抜けなどで BE が送らない行 (blocked_code)。送信対象から外す。 */
  incomplete: boolean;
  /** 非稼働患者の行 (§3-5・BE 判定)。カイポケ側の削除候補として色分けする。 */
  inactivePatient: boolean;
  /** らく助側の患者ステータス ('admitted' 等)。バッジのラベル解決に使う。 */
  patientStatus: string | null;
}

/**
 * 「サービス内容のズレ」= 同じ訪問 (日付/開始時刻/患者) について delete と add が
 * 両方立ち、**サービス内容だけ** が違うペア。
 *
 * カイポケの編集ダイアログはサービス内容を触れないため、差分エンジンは
 * この違いを必ず delete + add で表現する (設計 §3-1)。生のまま見せると
 * 「取消して新規登録する」ように読めて怖いので、1 行に束ねて
 * 「らく助はこう / カイポケはこう」と並べる。
 */
interface ServiceMismatchPair {
  key: string;
  dateIso: string;
  patientName: string;
  startTime: string;
  /** らく助が出したサービス内容 (add 側)。 */
  rakusuke: string;
  /** カイポケに入っているサービス内容 (delete 側)。 */
  kaipoke: string;
  addItemId: string;
  deleteItemId: string;
}

/** ペアかどうかの判定に使う「サービス内容以外」の項目。 */
const PAIR_SAME_FIELDS = ['end_time', 'staff1', 'staff2', 'business_type'] as const;

/** 差分の片側の担当者名 (staff_id で引けなければ CSV の氏名)。 */
function sideStaffName(
  side: CockpitMarkerSide | undefined,
  staffNameById?: Map<string, string>,
): string {
  if (!side) return '';
  if (side.staff_id && staffNameById?.has(side.staff_id)) return staffNameById.get(side.staff_id)!;
  return side.staff_name ?? '';
}

/** マーカー → 「誰が・何が・どう変わる」の 1 文 (カード行の中央)。 */
function describeMarker(
  m: CockpitMarker,
  staffNameById?: Map<string, string>,
): { headline: string; change: string } {
  const anchor = m.after ?? m.before;
  const start = anchor?.start ?? m.start ?? '';
  const headline =
    m.kind === 'visit'
      ? `${m.patient_name ?? m.title} 様 ${start}`.trim()
      : `${sideStaffName(anchor, staffNameById) || '（担当不明）'} ${start} ${m.title}`.trim();

  const chg: string[] = [];
  if (m.before && m.after) {
    if (m.before.date !== m.after.date) {
      chg.push(`日付 ${fmtMd(m.before.date)} → ${fmtMd(m.after.date)}`);
    }
    if (m.before.start !== m.after.start || m.before.end !== m.after.end) {
      chg.push(`時刻 ${m.before.start}〜${m.before.end} → ${m.after.start}〜${m.after.end}`);
    }
    const b = sideStaffName(m.before, staffNameById);
    const a = sideStaffName(m.after, staffNameById);
    if (b !== a) chg.push(`担当 ${b || '—'} → ${a || '—'}`);
    if ((m.before.course_label ?? '') !== (m.after.course_label ?? '')) {
      chg.push(`サービス ${m.before.course_label || '—'} → ${m.after.course_label || '—'}`);
    }
  }
  return { headline, change: chg.join('・') };
}

/** マーカーが載る日付 (after 優先 = 変わった後の置き場)。 */
function markerDateIso(m: CockpitMarker): string | null {
  return m.after?.date ?? m.before?.date ?? null;
}

type StepState = 'todo' | 'now' | 'done';

/** 同期確認の進捗チップ (ログイン → イベント → 訪問 → 差分計算)。 */
function progressSteps(
  phase: ReconcilePhase,
  busyKey: string | null,
): { label: string; state: StepState }[] {
  const started = phase !== 'idle';
  const diffing = busyKey === '__in_diff__';
  const ready = phase === 'ready';
  const st = (now: boolean, done: boolean): StepState => (now ? 'now' : done ? 'done' : 'todo');
  return [
    { label: 'ログイン', state: st(false, started) },
    { label: 'イベント', state: st(phase === 'events', phase === 'visits' || ready) },
    { label: '訪問', state: st(phase === 'visits', ready) },
    { label: '違いを数える', state: st(diffing, ready && !diffing) },
  ];
}

const STEP_CLS: Record<StepState, string> = {
  todo: 'border-border-default text-text-muted',
  now: 'border-brand-primary font-bold text-brand-primary',
  done: 'border-success text-success',
};

export function SyncBar({
  weekStartIso,
  canEdit,
  staffIdByName,
  staffNameById,
  onSelectDiff,
  onUnsentChange,
  reloadKey = 0,
  autoStartReconcile = false,
  officeId = null,
  className,
  extra,
}: SyncBarProps) {
  const todayIso = todayIsoJst();
  // 今日の同期 (旗が ON の拠点だけ・見るだけの一覧の入口)。
  const daily = useDailySyncBand(officeId);
  const [dailyOpen, setDailyOpen] = React.useState<'plan_import' | 'plan_send' | null>(null);
  // 旗が OFF になったら (拠点を切り替えたなど) 開いていた一覧の窓も閉じる。
  React.useEffect(() => {
    if (!daily.on) setDailyOpen(null);
  }, [daily.on]);

  // ─── ⇧ 送る: ●未送信 ───
  const unsentMut = useUnsentSummary();
  const serviceOverrideMut = useVisitServiceOverride();
  const startApplyMut = useStartApply();
  const sendEventsMut = useSendEventsOutbound();
  const [summary, setSummary] = React.useState<UnsentSummaryRead | null>(null);
  /**
   * 送信済みの行 (この画面で ⇧ を押したもの)。
   *
   * **item.id ではなく訪問キー** (`unsentVisitKey` / `unsentEventKey`) で持つ:
   * ●未送信は毎回シートを作り直すので item.id は再計算のたびに変わる。id で
   * 覚えると再計算した瞬間に「送ったはずの行」が復活して見え、二重送信を
   * 誘う (BE の再送ガードで 422 になるだけで、操作者には理由が分からない)。
   */
  const [sentKeys, setSentKeys] = React.useState<Set<string>>(new Set());
  const [unsentId, setUnsentId] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [armedKey, setArmedKey] = React.useState<string | null>(null);
  /** 開いているパネル (押した時だけ・同時に 1 つ)。 */
  const [openPanel, setOpenPanel] = React.useState<PanelKey | null>(null);
  // 資格の「カイポケの職種を採用」(👥名簿の詳細)。突合は ~1 分かかるので
  // 採用済みは結果を取り直さず、FE 側で行を消す。
  const updateStaffMut = useUpdateStaff();
  const [adoptingStaffId, setAdoptingStaffId] = React.useState<string | null>(null);
  const [adoptedStaffIds, setAdoptedStaffIds] = React.useState<Set<string>>(new Set());
  // 資格はマスタ = その職員の **全訪問** のサービス内容が変わる。押した瞬間に
  // 書き換えず、影響範囲を見せてから確定させる。
  const [adoptTarget, setAdoptTarget] = React.useState<MasterReconcileQualification | null>(null);

  /**
   * ●未送信を数え直す。
   *
   * `keepSent` (既定 true) の間は「この画面で送った」印を保持する。カイポケへの
   * 反映は RPA が非同期に行うため、送信直後に数え直しても **まだカイポケには
   * 入っていない** = 同じ行がもう一度未送信として返ってくる。ここで印を消すと
   * 送ったばかりの行が復活し、二重送信を誘う。
   *
   * 印を落としてよいのは **🔄同期確認が終わったとき** だけ = カイポケの現況を
   * 実際に見直した後なら、まだ残っている行は「本当にまだ送れていない」行。
   */
  const loadUnsent = React.useCallback(
    async ({ keepSent = true }: { keepSent?: boolean } = {}) => {
      setBusy('__unsent_load__');
      try {
        const res = await unsentMut.mutateAsync({ week_start: weekStartIso });
        // 競合ガード: 週を切り替えた直後に前の週の応答が届いても捨てる。
        if (res.week_start !== weekStartIso) return;
        setSummary(res);
        if (!keepSent) setSentKeys(new Set());
      } catch (err) {
        toast.error(
          `まだ送っていない予定を数えられませんでした: ${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setBusy(null);
      }
    },
    // unsentMut は毎レンダー新しい参照になるため依存に入れない
    // (入れると loadUnsent が毎回作り直され、useEffect が無限に走る)。
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [weekStartIso],
  );

  React.useEffect(() => {
    if (!canEdit) return;
    // 週が変われば別の話なので印も捨てる (reloadKey の再計算では保持)。
    setSentKeys(new Set());
    void loadUnsent({ keepSent: false });
    // reloadKey: 盤面を操作した直後に親が加算する (●未送信を数え直す)。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [weekStartIso, canEdit]);

  React.useEffect(() => {
    if (!canEdit || reloadKey === 0) return;
    void loadUnsent();
    // 盤面が変わった = 月をまたぐ週で読んだ結果はもう古い。そのまま送らせない。
    invalidateCrossRef.current();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey]);

  // ─── ⇩ 取り込む / 🔄 同期確認 (終わったら未送信も数え直す) ───
  const rec = useKaipokeReconcile({
    weekStartIso,
    canEdit,
    staffIdByName,
    autoStart: autoStartReconcile,
    // 確かめる＝カイポケの現況を見直した後なので、ここでだけ送信済みの印を落とす。
    // 月をまたぐ週で読んだ結果も、読み直した後は古いので捨てる。
    onReady: () => {
      void loadUnsent({ keepSent: false });
      invalidateCrossRef.current();
    },
  });
  const [inId, setInId] = React.useState<string | null>(null);

  /** 差分行 → 送信済み判定に使う訪問キー (解決できなければ null)。 */
  const visitSentKey = React.useCallback(
    (it: CockpitCorrectionItem): string | null => {
      const side = itemSide(it.action);
      const dateIso = it.date_iso ?? resolveDayInWeek(itemField(it, 'date', side), weekStartIso);
      const startTime = itemField(it, 'start_time', side);
      const who = itemField(it, 'user_name', side);
      return dateIso && startTime && who ? unsentVisitKey(dateIso, startTime, who) : null;
    },
    [weekStartIso],
  );

  const isSent = React.useCallback(
    (it: CockpitCorrectionItem): boolean => {
      const key = visitSentKey(it);
      return key != null && sentKeys.has(key);
    },
    [visitSentKey, sentKeys],
  );

  const unsentRows = React.useMemo<UnsentRow[]>(() => {
    if (!summary) return [];
    const rows: UnsentRow[] = [];
    for (const it of summary.items) {
      if (isSent(it)) continue;
      const side = itemSide(it.action);
      const dateIso = it.date_iso ?? resolveDayInWeek(itemField(it, 'date', side), weekStartIso);
      const who = itemField(it, 'user_name', side) || '（患者不明）';
      const staff = itemField(it, 'staff1', side);
      const startTime = itemField(it, 'start_time', side);
      const marker = correctionItemToMarker(it, { weekStartIso, staffIdByName });
      const desc = marker ? describeMarker(marker, staffNameById) : null;
      rows.push({
        id: it.id,
        kind: 'visit',
        action: diffAction(it.action),
        dateIso,
        // 日付/時刻/患者名で盤面の訪問と突き合わせる。**側は action で決まる**
        // (delete は before / add は after) — after 固定だと delete 行の
        // 日付と時刻が空文字になり突合できない。
        matchKey: dateIso && startTime ? unsentVisitKey(dateIso, startTime, who) : null,
        marker,
        rpaUnsupported: it.rpa_unsupported === true,
        unassigned: it.unassigned === true,
        incomplete: it.blocked_code != null,
        inactivePatient: it.inactive_patient === true,
        patientStatus: it.patient_status ?? null,
        headline: `${who} 様 ${startTime}`.trim(),
        change: desc?.change || (staff ? `担当 ${staff}` : ''),
      });
    }
    for (const ev of summary.events) {
      if (sentKeys.has(unsentEventKey(ev.id))) continue;
      rows.push({
        id: ev.id,
        kind: 'event',
        action: ev.kind === 'add' ? 'add' : 'delete',
        dateIso: ev.date,
        matchKey: unsentEventKey(ev.id),
        marker: unsentEventToMarker(ev),
        // イベントはサービス内容を持たない = RPA 未対応ガードの対象外。
        rpaUnsupported: false,
        // イベントは職員に紐づく = 担当なしになりようがない。
        unassigned: false,
        // 送る前の確認は訪問の行だけを見る。
        incomplete: false,
        // イベントは患者に紐づかない = 非稼働患者の行にはならない。
        inactivePatient: false,
        patientStatus: null,
        headline: `${ev.staff_name} ${ev.start_time} ${ev.title}`.trim(),
        change: '',
      });
    }
    return rows;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary, sentKeys, weekStartIso, staffIdByName, staffNameById]);

  // ─── サービス内容のズレ (delete + add のペアを 1 行に束ねる) ───
  const serviceMismatches = React.useMemo<ServiceMismatchPair[]>(() => {
    if (!summary) return [];
    // BE は反対側を空文字で埋める (delete の after は空 / add の before は空)。
    // side を明示しないと delete の日付・時刻が空文字になり、ペアが永久に
    // 成立しない (2026-08-23 レビュー C1)。
    const field = (it: (typeof summary.items)[number], key: string) =>
      itemField(it, key, itemSide(it.action));

    const groups = new Map<string, typeof summary.items>();
    for (const it of summary.items) {
      if (isSent(it)) continue;
      if (it.action !== 'add' && it.action !== 'delete') continue;
      const dateIso = it.date_iso ?? resolveDayInWeek(field(it, 'date'), weekStartIso);
      const startTime = field(it, 'start_time');
      const who = field(it, 'user_name');
      if (!dateIso || !startTime || !who) continue;
      const key = unsentVisitKey(dateIso, startTime, who);
      const bucket = groups.get(key);
      if (bucket) bucket.push(it);
      else groups.set(key, [it]);
    }

    const pairs: ServiceMismatchPair[] = [];
    for (const [key, items] of groups) {
      const adds = items.filter((i) => i.action === 'add');
      const deletes = items.filter((i) => i.action === 'delete');
      // 1 対 1 のときだけ束ねる。複数あるとどれとどれが同じ訪問か決められない
      // (当てずっぽうで束ねるより、生の delete/add のまま見せる方が安全)。
      const add = adds.length === 1 ? adds[0] : undefined;
      const del = deletes.length === 1 ? deletes[0] : undefined;
      if (!add || !del) continue;
      const rakusuke = field(add, 'service_type');
      const kaipoke = field(del, 'service_type');
      if (!rakusuke || !kaipoke || rakusuke === kaipoke) continue;
      // サービス内容 **だけ** が違うことを確かめる (担当や時刻も違うなら
      // それは本当の予定変更で、サービス内容の問題ではない)。
      // 比較は add.after vs delete.before = それぞれの「実体」側どうし。
      if (PAIR_SAME_FIELDS.some((f) => field(add, f) !== field(del, f))) continue;
      pairs.push({
        key,
        dateIso: add.date_iso ?? resolveDayInWeek(field(add, 'date'), weekStartIso) ?? '',
        patientName: field(add, 'user_name'),
        startTime: field(add, 'start_time'),
        rakusuke,
        kaipoke,
        addItemId: add.id,
        deleteItemId: del.id,
      });
    }
    return pairs.sort((a, b) => a.key.localeCompare(b.key));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary, sentKeys, weekStartIso]);

  /**
   * 「この訪問だけカイポケに合わせる」= 訪問単位の上書き (mig 0078)。
   * visit の特定は **BE 側**: delete 側 item の日付/開始時刻/患者名から引く
   * (氏名の正規化ルールを FE に二重化しない)。適用後は未送信を数え直す。
   */
  const applyServiceContent = async (pair: ServiceMismatchPair) => {
    setBusy(`__svc__${pair.key}`);
    try {
      await serviceOverrideMut.mutateAsync({
        item_id: pair.deleteItemId,
        service_content: pair.kaipoke,
      });
      toast.success(
        `${pair.patientName}様の ${fmtMd(pair.dateIso)} ${pair.startTime} の訪問を` +
          `カイポケのサービス内容「${pair.kaipoke}」に合わせました`,
      );
      await loadUnsent();
    } catch (err) {
      toast.error(
        `サービス内容の変更に失敗しました: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setBusy(null);
    }
  };

  // ─── 資格のズレ / 未設定 (👥名簿の突合結果から) ───
  // `match` は出さない (一致は見ても仕方がない)。`unknown_staff` は氏名側の
  // 「カイポケのみ」で既に見えているので、ここでは二重に出さない。
  const qualificationMismatches = (rec.masterResult?.staffQualifications ?? []).filter(
    (q) => q.status === 'mismatch',
  );
  // 採用済みは即座に消す (👥突合は ~1 分かかるので結果を取り直さない)。
  const qualificationMissing = (rec.masterResult?.staffQualifications ?? []).filter(
    (q) => q.status === 'missing_in_rakusuke' && !(q.staffId && adoptedStaffIds.has(q.staffId)),
  );
  // 同じ名前の在職スタッフが複数 = 誰の資格か決められない (採用ボタンは出さない)。
  const qualificationAmbiguous = (rec.masterResult?.staffQualifications ?? []).filter(
    (q) => q.status === 'ambiguous',
  );
  /** カイポケ側の職種 (氏名 → 職種)。「カイポケのみ」行に添えるのに使う。 */
  const kaipokeQualificationByName = new Map(
    (rec.masterResult?.staffQualifications ?? [])
      .filter((q) => q.status === 'unknown_staff' && q.kaipokeQualification)
      .map((q) => [q.name, q.kaipokeQualification as string]),
  );

  /** らく助が扱える資格か (カイポケに未知の職種があっても PATCH を投げない)。 */
  const isKnownQualification = (v: string | null): v is StaffQualification =>
    v != null && (STAFF_QUALIFICATION_VALUES as readonly string[]).includes(v);

  /** 「カイポケの職種を採用」= らく助の staff.qualification を埋める (既存 PATCH)。 */
  const adoptQualification = async (q: MasterReconcileQualification) => {
    const staffId = q.staffId;
    if (staffId == null || !isKnownQualification(q.kaipokeQualification)) return;
    setAdoptingStaffId(staffId);
    try {
      await updateStaffMut.mutateAsync({
        id: staffId,
        payload: { qualification: q.kaipokeQualification },
      });
      setAdoptedStaffIds((prev) => new Set(prev).add(staffId));
      toast.success(`${q.name} の資格を「${q.kaipokeQualification}」にしました`);
    } catch (err) {
      toast.error(`資格の更新に失敗しました: ${apiErrorMessage(err)}`);
    } finally {
      setAdoptingStaffId(null);
    }
  };

  /** BE の sendable 判定と同じ式 (date 不明は送信可・past = 当日以前のみ)。
   *  RPA 未対応 (准看/一般)・担当なし・登録の抜けの行は BE が apply でも弾くのでここでも外す
   *  = 「送れると見えたのに BE がスキップした」ズレを作らない。 */
  const isSendable = (r: UnsentRow) =>
    !r.rpaUnsupported &&
    !r.unassigned &&
    !r.incomplete &&
    (r.dateIso == null || r.dateIso > todayIso);
  const sendableRows = unsentRows.filter(isSendable);
  /** 当日以前は実績保護のため一覧に出さない (件数だけ注記する)。 */
  const pastRows = unsentRows.filter((r) => r.dateIso != null && r.dateIso <= todayIso);
  const outRows = unsentRows.filter((r) => r.dateIso == null || r.dateIso > todayIso);

  const selectedUnsent = outRows.find((r) => r.id === unsentId) ?? null;
  const selectedDiff: CockpitDiff | null = rec.diffs.find((d) => d.id === inId) ?? null;

  // ─── 選択中マーカーを親へ (盤面ゴースト・カードと必ず一致させる) ───
  const activeMarker =
    openPanel === 'in'
      ? (selectedDiff?.marker ?? null)
      : openPanel === 'out'
        ? (selectedUnsent?.marker ?? null)
        : null;
  const onSelectDiffRef = React.useRef(onSelectDiff);
  onSelectDiffRef.current = onSelectDiff;
  React.useEffect(() => {
    onSelectDiffRef.current(activeMarker);
  }, [activeMarker]);

  // ─── ●未送信のキー集合を親へ (盤面/タイムラインの ● ドット) ───
  // summary を一度も取れていない間は呼ばない = 親は「まだ分からない」を保てる。
  const onUnsentChangeRef = React.useRef(onUnsentChange);
  onUnsentChangeRef.current = onUnsentChange;
  const unsentKeysSignature = unsentRows
    .map((r) => r.matchKey)
    .filter((k): k is string => k != null)
    .sort()
    .join('\n');
  React.useEffect(() => {
    if (summary == null) return;
    onUnsentChangeRef.current?.(
      new Set(unsentKeysSignature === '' ? [] : unsentKeysSignature.split('\n')),
    );
  }, [unsentKeysSignature, summary]);

  /** 送信済みの印を付ける (訪問キー基準 — item.id は再計算で変わるため)。 */
  const markSent = (rows: UnsentRow[]) =>
    setSentKeys((prev) => {
      const next = new Set(prev);
      for (const r of rows) {
        if (r.matchKey != null) next.add(r.matchKey);
      }
      return next;
    });

  const sendUnsent = async (rows: UnsentRow[], key: string) => {
    if (rows.length === 0) return;
    const visitIds = rows.filter((r) => r.kind === 'visit').map((r) => r.id);
    const eventIds = rows.filter((r) => r.kind === 'event').map((r) => r.id);
    setBusy(key);
    try {
      if (visitIds.length > 0) {
        if (!summary?.sheet_id) {
          throw new Error(
            '送る準備ができていません。［確かめる］でカイポケを読んでから、もう一度押してください',
          );
        }
        await startApplyMut.mutateAsync({
          sheetId: summary.sheet_id,
          dryRun: false,
          itemIds: visitIds,
        });
      }
      if (eventIds.length > 0) {
        const res = await sendEventsMut.mutateAsync({ weekStart: weekStartIso, eventIds });
        if (res?.error) {
          // 途中で止まった (カイポケの確認画面など)。済んだ行だけを一覧から外す。
          const done = new Set(
            (res.results ?? []).filter((r) => r.outcome !== 'failed').map((r) => r.external_ref),
          );
          markSent(rows.filter((r) => r.kind === 'visit' || done.has(r.id)));
          toast.warning('イベントの送信が途中で止まりました。送れなかった分は一覧に残しています', {
            description: res.error,
          });
          return;
        }
      }
      markSent(rows);
      setUnsentId(null);
      toast.success(
        `カイポケへ ${rows.length} 件の送信を始めました（1件あたり約30〜60秒）。` +
          'そのまま見守っていて大丈夫です',
      );
    } catch (err) {
      toast.error(`送れませんでした: ${apiErrorMessage(err)}`);
    } finally {
      setBusy(null);
    }
  };

  /** 2 段クリック確認 (外部システムへの実書込・全件系)。 */
  const armTimerRef = React.useRef<number | null>(null);
  React.useEffect(
    () => () => {
      if (armTimerRef.current != null) window.clearTimeout(armTimerRef.current);
    },
    [],
  );
  const arm = (key: string, run: () => void) => {
    if (armTimerRef.current != null) window.clearTimeout(armTimerRef.current);
    if (armedKey === key) {
      armTimerRef.current = null;
      setArmedKey(null);
      run();
      return;
    }
    setArmedKey(key);
    armTimerRef.current = window.setTimeout(() => {
      armTimerRef.current = null;
      setArmedKey((cur) => (cur === key ? null : cur));
    }, ARM_MS);
  };

  // ─── 月をまたぐ週の ⇧ (段階 3 §16-3) ───
  // ●未送信の数え (unsent-summary) は、月をまたぐ週を安全のため空で返す (嘘の未送信を出さない)。
  // そのままだと ⇧ が「送るものはありません」に見えるので、連携の画面の 2 と同じ口で
  // カイポケを読んでから (diff-local)、月ごとに送る (apply の month)。
  const weekEndIso = addDaysIso(weekStartIso, 6);
  const weekMonth = weekStartIso.slice(0, 7);
  const weekEndMonth = weekEndIso.slice(0, 7);
  const monthCross = weekEndMonth !== weekMonth;
  const diffLocalMut = useStartDiffLocal();
  // 連携の画面で月をまとめて送っている間は、帯からカイポケへ送らせない (BE も 409 で止める・段階 2 §15-5)。
  // 問い合わせは送る・取り込むの欄を開いている間だけ (ページを開いた・週を変えただけでは聞かない)。
  const monthSending =
    useMonthSend(openPanel === 'out' || openPanel === 'in' ? weekMonth : null).data?.active
      ?.state === 'running';
  const [crossSheetId, setCrossSheetId] = React.useState<string | null>(null);
  /** true = 読んだ後に盤面が変わったので、読んだ結果を捨てた (もう一度読んでもらう)。 */
  const [crossStale, setCrossStale] = React.useState(false);
  /** 読むたび・捨てるたびに 1 つ進める。読んでいる間に進んだら、届いた結果は使わない。 */
  const crossGenRef = React.useRef(0);
  /** 読んだ (または読んでいる) 結果があるか。捨てたときに「もう一度」と伝えるかを決める。 */
  const crossActiveRef = React.useRef(false);
  const currentWeekRef = React.useRef(weekStartIso);
  currentWeekRef.current = weekStartIso;
  React.useEffect(() => {
    crossGenRef.current += 1;
    crossActiveRef.current = false;
    setCrossSheetId(null);
    setCrossStale(false);
  }, [weekStartIso]);
  /** 盤面が変わった・読み直したときに、月ごとに読んだ結果を捨てる (送れなくする)。 */
  const invalidateCrossRef = React.useRef(() => {});
  invalidateCrossRef.current = () => {
    crossGenRef.current += 1;
    if (crossActiveRef.current) {
      crossActiveRef.current = false;
      setCrossStale(true);
    }
    setCrossSheetId(null);
    setArmedKey((cur) => (cur?.startsWith('__cross__') ? null : cur));
  };
  const crossItemsQuery = useCorrectionItems(crossSheetId ?? undefined, { limit: 500 });
  const crossItems = crossItemsQuery.data?.items;
  const crossGroups = React.useMemo(() => {
    if (!crossSheetId || !crossItems) return [];
    const [y, m, d] = weekStartIso.split('-').map(Number);
    // 「今日」は BE の過去日ガードと同じ JST で決める (端末の時計の時差に左右されない)。
    const [ty, tm, td] = todayIso.split('-').map(Number);
    return buildMonthGroups(
      crossItems,
      new Date(y as number, (m as number) - 1, d as number),
      new Date(ty as number, (tm as number) - 1, td as number),
    );
  }, [crossSheetId, crossItems, weekStartIso, todayIso]);
  const crossRead = monthCross && crossSheetId != null && crossItems != null;
  const crossPending = crossGroups.reduce((n, g) => n + g.pending, 0);
  /** 送れない行のうち、手で合わせるもの (月の境の移動・准看／一般・担当なし・登録の抜け)。 */
  const crossManual = crossRead
    ? crossGroups.reduce(
        (n, g) => n + g.boundaryMoves + g.unsupported + g.unassigned + g.incomplete,
        0,
      )
    : 0;
  const crossIncomplete = crossGroups.reduce((n, g) => n + g.incomplete, 0);
  // その月の展開が済んでいるか (連携の画面 ④ の「展開を忘れていませんか」と同じ見方)。
  const startExpand = useExpandStatus(crossRead ? weekMonth : null);
  const endExpand = useExpandStatus(crossRead ? weekEndMonth : null);
  const monthExpanded = (m: string): boolean | undefined =>
    m === weekMonth
      ? startExpand.data?.expanded
      : m === weekEndMonth
        ? endExpand.data?.expanded
        : undefined;

  /** カイポケが前の操作で塞がっているときの 409 を、ふつうの言葉にする。 */
  const sendErrorMessage = (err: unknown, fallback: string): string => {
    const detail =
      err instanceof ApiError &&
      typeof (err.body as { detail?: unknown } | null)?.detail === 'string'
        ? (err.body as { detail: string }).detail
        : '';
    if (
      err instanceof ApiError &&
      err.status === 409 &&
      (detail === 'kaipoke busy' ||
        detail === 'apply already in progress' ||
        /running|実行中/.test(detail))
    ) {
      return 'カイポケで前の送信（または読み込み）がまだ動いています。終わってから、もう一度押してください。';
    }
    return apiErrorMessage(err, fallback);
  };

  /** 月をまたぐ週: カイポケを読んで月ごとに分ける (連携の画面の 2 と同じ diff-local)。 */
  const readCrossMonths = async () => {
    const week = weekStartIso;
    crossGenRef.current += 1;
    const gen = crossGenRef.current;
    crossActiveRef.current = true;
    setBusy('__cross_read__');
    setCrossSheetId(null);
    setCrossStale(false);
    try {
      const res = await diffLocalMut.mutateAsync({
        month: weekMonth,
        weekStart: week,
        weekEnd: weekEndIso,
      });
      // 読んでいる間に週を切り替えた・盤面が変わったら、届いた結果は捨てる。
      if (currentWeekRef.current === week && crossGenRef.current === gen) {
        setCrossSheetId(res.sheetId);
      }
    } catch (err) {
      // 読めなかったら「読んだ結果」は無い。後で盤面が変わっても「もう一度読んで」と出さない。
      if (crossGenRef.current === gen) crossActiveRef.current = false;
      toast.error(sendErrorMessage(err, 'カイポケを読めませんでした'));
    } finally {
      setBusy(null);
    }
  };

  /** 月をまたぐ週: その月の日の分だけを送る (連携の画面の 2 と同じ apply の month)。 */
  const sendCrossMonth = async (month: string) => {
    if (!crossSheetId) return;
    const group = crossGroups.find((g) => g.month === month);
    setBusy(`__cross_send__${month}`);
    try {
      await startApplyMut.mutateAsync({ sheetId: crossSheetId, dryRun: false, month });
      toast.success(
        `全拠点の${group?.label ?? `${monthNo(month)} 月分`}をカイポケへ送り始めました（1件あたり約30〜60秒）。` +
          'そのまま見守っていて大丈夫です',
      );
      // 送った行は送信済みになる。月ごとの件数を読み直す。
      void crossItemsQuery.refetch();
    } catch (err) {
      toast.error(sendErrorMessage(err, '送れませんでした'));
    } finally {
      setBusy(null);
    }
  };

  const fetching = rec.phase === 'events' || rec.phase === 'visits';
  // busy = らく助が何かしている間。同期確認系も送信系もこの間は押させない。
  const running = fetching || busy != null || rec.busyKey != null;
  const workingLabel =
    rec.phase === 'events'
      ? 'らく助がカイポケのイベントを読んでいます'
      : rec.phase === 'visits'
        ? 'らく助がカイポケの訪問を読んでいます'
        : rec.busyKey === '__in_diff__'
          ? 'らく助が全曜日の違いを数えています'
          : rec.busyKey === '__master__'
            ? 'らく助が名簿を見比べています'
            : busy === '__unsent_load__'
              ? 'らく助がまだ送っていない予定を数えています'
              : busy === '__cross_read__'
                ? 'らく助がカイポケのこの週の予定を読んでいます'
                : 'らく助がカイポケに入力しています';

  // ─── ストリップの状態バッジ・件数 ───
  // absorb (引き継ぎ) は盤面の見た目が変わらないためゴースト行にしないが、取り込む
  // 対象ではあるので件数には載せる (載せないと ⇩ が無効のままになる)。
  const absorbOnlyCount = rec.absorbOnlyCount;
  const inCount = rec.diffs.length + absorbOnlyCount;
  const outCount = sendableRows.length;
  const needsCheckCount =
    serviceMismatches.length +
    qualificationMismatches.length +
    qualificationMissing.length +
    qualificationAmbiguous.length;
  // 非稼働患者の取消まとめ / 残骸 (§3-5)。旧 BE 応答では欠けるので既定値に倒す。
  const inactiveGroups = summary?.inactive_groups ?? [];
  const inactiveResidue = summary?.inactive_residue ?? 0;
  // らく助で消したカイポケのイベント (まだカイポケから消していない)。帯からは送らず件数だけ出す
  // (［カイポケへ送る］の窓で人が選んで送る・kaipoke-event-delete-design §3-3)。
  const pendingDeleteCount = summary?.pending_delete_count ?? 0;
  const noSnapshot = summary != null && summary.snapshot == null;
  const checkedAt = rec.fetchedAt
    ? `${rec.fetchedAt.getHours()}:${String(rec.fetchedAt.getMinutes()).padStart(2, '0')}`
    : null;
  // 月をまたぐ週は、読んだ後なら月ごとの「送れる」件数も ⇧ に足す。読む前は分からない (?)。
  const outTotal = outCount + (crossRead ? crossPending : 0);
  // 内訳 (連携の画面の「今月のようす」と同じ言葉): 予定 (訪問) と職員の予定 (イベント)。
  const outEvents = sendableRows.filter((r) => r.kind === 'event').length;
  const outVisits = outTotal - outEvents;
  const outBreakdown = outEvents > 0 ? `予定 ${outVisits} 件・職員の予定 ${outEvents} 件` : null;
  // すっかり過ぎた週は送るものが無いので、月をまたいでいても ? にしない (送れるのは明日から)。
  const outUnknown = monthCross && !crossRead && weekEndIso > todayIso;
  /** ⇧ の数を出すのに使った、この週のカイポケの写しを読んだ時刻。 */
  const snapshotReadAt = fmtWhen(summary?.snapshot?.fetched_at);
  // 送っている間 (読む・数える・サービス内容を合わせる以外) は「送っています」と言う。
  const sending =
    busy != null &&
    busy !== '__unsent_load__' &&
    busy !== '__cross_read__' &&
    !busy.startsWith('__svc__');
  // 取り込む・詳しくの違いがあれば、月をまたぐ週で送る分が分からなくても ⚠ を先に出す。
  const otherDiffs = inCount + needsCheckCount > 0;
  const statusKind:
    | 'sending'
    | 'running'
    | 'diffCross'
    | 'cross'
    | 'unknown'
    | 'diff'
    | 'manual'
    | 'same' = sending
    ? 'sending'
    : running
      ? 'running'
      : outUnknown
        ? otherDiffs
          ? 'diffCross'
          : 'cross'
        : !monthCross && noSnapshot && rec.phase !== 'ready'
          ? 'unknown'
          : inCount + outTotal + needsCheckCount > 0
            ? 'diff'
            : crossManual > 0
              ? 'manual'
              : 'same';
  const statusText = {
    sending: 'らく助が送っています…',
    running: 'らく助が読んでいます…',
    diffCross: '⚠ 違いがあります・? 月をまたぐ週です',
    cross: '? 月をまたぐ週です',
    unknown: '? まだ読んでいません',
    diff: '⚠ 違いがあります',
    manual:
      crossIncomplete > 0
        ? `⚠ らく助から送れない予定が ${crossManual} 件あります`
        : `⚠ カイポケで手で合わせる予定が ${crossManual} 件あります`,
    same: '✓ カイポケと同じ',
  }[statusKind];
  const statusTitle =
    statusKind === 'manual'
      ? '月の境をまたぐ日の移動・准看護師／一般・担当なしの予定は、らく助から送れません。［⇧ カイポケへ送る］の欄で中身を見て、カイポケで手で合わせてください' +
        (crossIncomplete > 0 ? '。登録の抜けは、らく助の登録を合わせると送れます' : '')
      : statusKind === 'diffCross'
        ? 'カイポケから取り込む違いがあります。送る分は、月をまたぐ週のため［⇧ カイポケへ送る］の欄で読むまで分かりません'
        : undefined;
  const statusCls = {
    sending: 'bg-brand-primary-50 text-brand-primary-hover',
    running: 'bg-brand-primary-50 text-brand-primary-hover',
    diffCross: 'bg-warning-bg text-warning-strong',
    cross: 'bg-bg-base text-text-secondary',
    unknown: 'bg-bg-base text-text-secondary',
    diff: 'bg-warning-bg text-warning-strong',
    manual: 'bg-warning-bg text-warning-strong',
    same: 'bg-success-bg text-success',
  }[statusKind];

  const stripBtnCls = 'h-8 gap-1.5 px-3 text-[13px] font-bold';
  /** カイポケを使えない (ほかの操作が動いている・確認画面で止まっている)。 */
  const kaipokeUnavailable = rec.rpaRunning || Boolean(rec.humanCheck);
  const actionsDisabled = !canEdit || running || kaipokeUnavailable;
  /** カイポケへ送るボタン用。月をまとめて送っている間 (予約中は除く) も押させない。 */
  const sendDisabled = actionsDisabled || monthSending;
  const monthSendingNote = (testId: string) =>
    monthSending ? (
      <p
        className="mt-2 rounded bg-warning-bg px-2 py-1 text-[13px] text-warning-strong"
        role="status"
        data-testid={testId}
      >
        いま連携の画面で、月の予定をまとめてカイポケへ送っています。終わってから送ってください。
      </p>
    ) : null;

  /** 帯のボタン: 押した時だけ欄を開く (同時に 1 つ)。 */
  const togglePanel = (key: PanelKey) => {
    const next = openPanel === key ? null : key;
    setOpenPanel(next);
    // ⇩ は同期確認の結果を使う。まだなら開いた時に自動で始める。
    if (next === 'in' && rec.phase === 'idle' && canEdit && !kaipokeUnavailable && !running) {
      void rec.runFetch();
    }
  };

  /** らく助の作業中演出 (同期確認/取り込む/送る の各パネル共通)。 */
  // 月をまたぐ週を読んでいる間は、確かめるの段 (イベント・訪問…) と関係が無いので段を出さない。
  const crossReading = busy === '__cross_read__';
  const workingBlock = running ? (
    <div className="mt-2 space-y-2" data-testid="sync-working">
      <RakusukeWorking
        message={workingLabel}
        sub={
          crossReading ? '約 1 分。その間も盤面は見られます' : '約2〜3分。その間も盤面は見られます'
        }
        pose="calendar"
      />
      {crossReading ? null : (
        <div className="flex flex-wrap gap-1.5" data-testid="sync-progress">
          {progressSteps(rec.phase, rec.busyKey).map((s) => (
            <span
              key={s.label}
              className={cn('rounded-full border px-2.5 py-0.5 text-[12px]', STEP_CLS[s.state])}
            >
              {s.label}
            </span>
          ))}
        </div>
      )}
    </div>
  ) : null;

  const panelTitleCls = 'flex flex-wrap items-center gap-2 text-[15px] font-bold text-text-primary';
  const closeButton = (
    <Button
      type="button"
      size="sm"
      variant="ghost"
      className="ml-auto h-7 px-2 text-[12px] text-text-muted"
      data-testid="sync-panel-close"
      onClick={() => setOpenPanel(null)}
      title="パネルをたたみます（結果は残ります。ボタンでいつでも開けます）"
    >
      ▴ たたむ
    </Button>
  );

  /**
   * 今日の同期の一覧の入口 (旗が ON の拠点だけ・§16-2)。帯のボタンと同じ名前にしない。
   * 一覧は見るだけ (段階 1)。取り込む・送るは、この欄の今のボタンで行う。
   */
  const dailyEntry = (kind: 'plan_import' | 'plan_send') =>
    daily.on ? (
      <div
        className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-border-subtle bg-bg-muted px-2.5 py-1.5 text-[13px]"
        data-testid={`sync-daily-entry-${kind === 'plan_import' ? 'in' : 'out'}`}
      >
        <span className="font-bold text-text-primary">今日の同期の一覧</span>
        <span className="text-[12px] text-text-muted">
          {kind === 'plan_import'
            ? '見るだけ。今日・明日・今週のカイポケの変わった予定を読みます'
            : '見るだけ。日・週・月の範囲で、まだ送っていない予定を読みます'}
        </span>
        <span className="flex-1" />
        <OfficePicker
          offices={daily.offices}
          value={daily.officeId}
          onChange={daily.setOfficeId}
          label="一覧の拠点"
          compact
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-8 px-3 text-[13px]"
          disabled={Boolean(rec.humanCheck)}
          data-testid={`sync-daily-open-${kind === 'plan_import' ? 'in' : 'out'}`}
          onClick={() => setDailyOpen(kind)}
        >
          一覧を開く
        </Button>
      </div>
    ) : null;

  return (
    <section
      className={cn('rounded-lg border border-border-default bg-bg-muted', className)}
      data-testid="sync-bar"
      data-daily-sync={daily.on ? 'on' : 'off'}
      aria-label="カイポケ"
    >
      {/* ── 帯 (常に 1 行・すべての拠点で 1 つだけ・§16-1) ── */}
      <div
        className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 px-3 py-2"
        data-testid="sync-strip"
      >
        <span className="text-[13px] font-bold text-text-primary">カイポケ</span>
        <span
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[13px] font-bold',
            statusCls,
          )}
          data-testid="sync-status"
          title={statusTitle}
        >
          {statusText}
          {checkedAt ? (
            <small className="font-normal text-text-muted">
              この週を読んだ {checkedAt}
              {rec.stale ? '（少し前の結果です）' : ''}
            </small>
          ) : null}
        </span>
        <span className="flex-1" />

        <Button
          type="button"
          size="sm"
          variant={openPanel === 'in' ? 'default' : 'outline'}
          className={stripBtnCls}
          disabled={running || kaipokeUnavailable}
          aria-expanded={openPanel === 'in'}
          data-testid="sync-open-in"
          title="カイポケで変わった予定を、らく助へ取り込みます"
          onClick={() => togglePanel('in')}
        >
          ⇩ カイポケから取り込む <span className="tnum">{inCount}</span>
        </Button>
        <Button
          type="button"
          size="sm"
          variant={openPanel === 'out' ? 'default' : 'outline'}
          className={stripBtnCls}
          disabled={running || kaipokeUnavailable}
          aria-expanded={openPanel === 'out'}
          data-testid="sync-open-out"
          title={
            outUnknown
              ? 'この週は月をまたぎます。開くと、月ごとに分けて送れます（明日から先だけ）'
              : 'らく助で変えた予定をカイポケへ送ります（明日から先だけ）'
          }
          onClick={() => togglePanel('out')}
        >
          ⇧ カイポケへ送る{' '}
          {outUnknown ? (
            <span className="tnum" title="まだ数えていません">
              <span aria-hidden="true">?</span>
              <span className="sr-only">まだ数えていません</span>
            </span>
          ) : (
            <span className="tnum">{outTotal}</span>
          )}
          {!outUnknown && outBreakdown ? (
            <small
              className="font-normal text-[12px] text-text-muted"
              data-testid="sync-open-out-breakdown"
            >
              （{outBreakdown}）
            </small>
          ) : null}
        </Button>
        <Button
          type="button"
          size="sm"
          variant={openPanel === 'check' ? 'default' : 'outline'}
          className={stripBtnCls}
          disabled={!canEdit || running || kaipokeUnavailable}
          aria-expanded={openPanel === 'check'}
          data-testid="sync-open-check"
          title={
            rec.rpaRunning
              ? 'カイポケとのやり取りが動いています。終わってから押してください'
              : 'カイポケのこの週の予定を読んで、らく助と見比べます（見るだけ・2〜3 分）'
          }
          onClick={() => {
            // 結果があれば開閉だけ (もう一度読むのは欄の中の［もう一度読む］)。
            // まだ読んでいない (idle/error) ときだけ、開くと同時に読む。
            const next = openPanel === 'check' ? null : 'check';
            setOpenPanel(next);
            if (next === 'check' && (rec.phase === 'idle' || rec.phase === 'error')) {
              void rec.runFetch();
            }
          }}
        >
          確かめる
        </Button>
        <Button
          type="button"
          size="sm"
          variant={openPanel === 'more' ? 'default' : 'ghost'}
          className={stripBtnCls}
          aria-expanded={openPanel === 'more'}
          data-testid="sync-open-more"
          title="名簿を確かめる・職種とサービス内容の違い・この週の記録"
          onClick={() => setOpenPanel(openPanel === 'more' ? null : 'more')}
        >
          詳しく
          {needsCheckCount > 0 ? (
            <span
              className="tnum rounded-full bg-warning-bg px-1.5 text-warning-strong"
              data-testid="sync-more-count"
            >
              {needsCheckCount}
            </span>
          ) : null}
          <span aria-hidden>{openPanel === 'more' ? '▴' : '▾'}</span>
        </Button>
        {extra ? (
          <>
            <span aria-hidden className="h-5 w-px bg-border-default" />
            {extra}
          </>
        ) : null}
      </div>

      <KaipokeHumanCheckNotice
        blocked={Boolean(rec.humanCheck)}
        className="mx-3 mb-2 w-auto"
        since={rec.humanCheck?.since}
        lost={rec.humanCheck?.lost}
        assist={rec.humanAssist}
        csvHref={`/integrations/kaipoke?week=${weekStartIso}#trouble-csv`}
      />

      {/* 取り込み済みの知らせは ⇩ の欄に出すので、帯の下には重ねて出さない。 */}
      {rec.error && !(rec.sheetApplied && openPanel === 'in') ? (
        <p className="px-3 pb-2 text-[12px] text-error" data-testid="sync-error">
          {rec.error}
        </p>
      ) : null}

      {/* ── ⇩ 取り込む パネル ── */}
      {openPanel === 'in' ? (
        <div
          className="border-t border-border-subtle bg-bg-base px-3.5 py-3"
          data-testid="sync-panel-in"
        >
          <h3 className={panelTitleCls}>
            ⇩ カイポケから取り込む
            <small className="text-[12px] font-normal text-text-muted">
              カイポケで変わっている予定（らく助へ入れる）
            </small>
            {closeButton}
          </h3>

          {dailyEntry('plan_import')}

          {rec.diffs.some((d) => d.kind === 'visit')
            ? monthSendingNote('sync-in-month-sending')
            : null}

          {rec.sheetApplied ? (
            // 適用済みシートに ⇩ を押すと BE が 409 を返す。押させ続けても直らないので
            // ここで止めて再突合へ誘導する (2026-08-24 本番の実録)。
            <div
              className="mt-2 flex flex-wrap items-center gap-2 rounded-md bg-warning-bg px-2.5 py-2 text-[13px] text-warning-strong"
              data-testid="sync-in-sheet-applied"
            >
              <span>この違いはもう取り込みました。［確かめる］でもう一度読んでください</span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 px-2.5 text-[12px]"
                disabled={!canEdit || running || kaipokeUnavailable}
                data-testid="sync-in-refetch"
                onClick={() => void rec.runFetch()}
              >
                もう一度読む
              </Button>
            </div>
          ) : null}

          {/* 引き継ぎ (absorb) は行にしない = 盤面の見た目が変わらないため。
              ただし「何も出ていないのに件数がある」と見えないよう 1 行で伝える。 */}
          {absorbOnlyCount > 0 ? (
            <p className="mt-2 text-[13px] text-text-secondary" data-testid="sync-in-absorb-note">
              引き継ぎ {absorbOnlyCount} 件（盤面の見た目は変わりません）
            </p>
          ) : null}

          {running && inCount === 0 ? (
            workingBlock
          ) : inCount === 0 ? (
            <p className="mt-2 text-[13px] text-text-muted" data-testid="sync-in-empty">
              {rec.phase === 'ready'
                ? 'カイポケ側で変わっている予定はありません。'
                : '［確かめる］でカイポケを読むと、カイポケで変わった予定がここに並びます。'}
            </p>
          ) : rec.diffs.length === 0 ? null : (
            <ul className="mt-2 space-y-1.5">
              {rec.diffs.map((d) => {
                const act = d.marker.action;
                const desc = describeMarker(d.marker, staffNameById);
                const dateIso = markerDateIso(d.marker);
                const selected = selectedDiff?.id === d.id;
                // 訪問差分は取込差分シート経由のため、シート適用済みなら押せない。
                const inDisabled = actionsDisabled || (d.kind === 'visit' && rec.sheetApplied);
                return (
                  <SyncStripRow
                    key={d.id}
                    testId="sync-in-row"
                    dateLabel={dateIso ? fmtMd(dateIso) : '日付不明'}
                    kindLabel={d.kind === 'visit' ? '訪問' : 'イベント'}
                    tag={ACTION_TAG[act]}
                    extraTag={
                      d.marker.inactive_patient
                        ? inactivePatientTag(act, 'sync-in-inactive-tag')
                        : undefined
                    }
                    headline={desc.headline}
                    change={desc.change}
                    note={d.marker.inactive_patient ? INACTIVE_PATIENT_NOTE[act] : IN_NOTE[act]}
                    selected={selected}
                    onSelect={() => setInId(selected ? null : d.id)}
                    actions={[
                      {
                        label: '取り込む',
                        primary: true,
                        disabled: inDisabled,
                        testId: 'sync-in-apply',
                        title: 'らく助をカイポケに合わせます',
                        onClick: () => void rec.applyDiff(d),
                      },
                      ...(d.kind === 'visit'
                        ? [
                            {
                              label: '⇧ らく助の予定を送る',
                              disabled: sendDisabled,
                              testId: 'sync-in-over',
                              title: 'カイポケのほうを、らく助の予定に合わせて送ります',
                              onClick: () => void rec.overwriteDiff(d),
                            },
                          ]
                        : []),
                    ]}
                  >
                    {selected ? (
                      <DiffDetailCard
                        marker={d.marker}
                        direction="inbound"
                        staffNameById={staffNameById}
                        className="ml-6 border-brand-primary-light border-l-4 border-l-brand-primary"
                      />
                    ) : null}
                  </SyncStripRow>
                );
              })}
            </ul>
          )}

          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <small className="text-[12px] text-text-muted">
              行を選ぶと盤面に「今ここ → こう変わる」のゴーストが出ます。
              <Link
                href={RENKEI_TROUBLE_HREF}
                className="ml-1 text-brand-primary underline underline-offset-2"
                data-testid="sync-in-trouble-link"
              >
                入れ替えて取り込むは連携の［困ったとき］へ
              </Link>
            </small>
            <span className="flex-1" />
            <Button
              type="button"
              size="sm"
              variant={armedKey === '__in_all__' ? 'default' : 'outline'}
              className="h-8 px-3 text-[13px]"
              disabled={actionsDisabled || inCount === 0}
              data-testid="sync-in-apply-all"
              title="違いをすべて、らく助へ取り込みます（カイポケに合わせる）"
              onClick={() => arm('__in_all__', () => void rec.applyAllDiffs())}
            >
              <span aria-live="polite">
                {armedKey === '__in_all__'
                  ? `${inCount}件すべて取り込む？もう一度押す`
                  : `⇩ ${inCount}件すべて取り込む`}
              </span>
            </Button>
          </div>
        </div>
      ) : null}

      {/* ── ⇧ 送る パネル ── */}
      {openPanel === 'out' ? (
        <div
          className="border-t border-border-subtle bg-bg-base px-3.5 py-3"
          data-testid="sync-panel-out"
        >
          <h3 className={panelTitleCls}>
            ⇧ カイポケへ送る
            <small className="text-[12px] font-normal text-text-muted">
              らく助で変えた予定（明日から先だけ）
            </small>
            {snapshotReadAt ? (
              <small
                className="text-[12px] font-normal text-text-muted"
                data-testid="sync-out-snapshot-at"
              >
                {snapshotReadAt} に読んだこの週のカイポケと比べています
              </small>
            ) : null}
            {closeButton}
          </h3>

          {dailyEntry('plan_send')}

          {monthSendingNote('sync-out-month-sending')}

          {/* 月をまたぐ週 (§16-3): 「送るものはありません」に見せず、月ごとに分けて送る。 */}
          {monthCross ? (
            <div
              className="mt-2 space-y-2 rounded-md border border-border-subtle bg-bg-muted px-3 py-2.5"
              data-testid="sync-out-cross"
            >
              <p className="text-[13px] text-text-primary">
                この週は {monthNo(weekMonth)} 月と {monthNo(weekEndMonth)}{' '}
                月にまたがります。カイポケを読んでから、月ごとに分けて送ります（すべての拠点の分をまとめて読み、送ります）。
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-8 px-3 text-[13px]"
                  disabled={actionsDisabled}
                  data-testid="sync-out-cross-read"
                  title="カイポケのこの週の予定を読んで、らく助と見比べます（見るだけ・約 1 分）"
                  onClick={() => void readCrossMonths()}
                >
                  {crossSheetId ? 'もう一度読む' : 'カイポケを読んで月ごとに分ける（約 1 分）'}
                </Button>
                <Link
                  href={RENKEI_PREP_SEND_HREF}
                  className="text-[12px] text-brand-primary underline underline-offset-2"
                  data-testid="sync-out-cross-renkei-link"
                >
                  連携の画面の［月末の準備］の 2 からも送れます
                </Link>
              </div>
              {busy === '__cross_read__' ? workingBlock : null}
              {crossStale && !crossSheetId && busy !== '__cross_read__' ? (
                <p
                  className="rounded bg-warning-bg px-2 py-1 text-[13px] font-bold text-warning-strong"
                  role="status"
                  data-testid="sync-out-cross-stale"
                >
                  盤面が変わりました。もう一度読んでください
                </p>
              ) : null}
              {crossSheetId && !crossItems ? (
                <p className="text-[12px] text-text-muted">読んだ結果を数えています…</p>
              ) : null}
              {crossRead ? <MonthSendCheck months={[weekMonth, weekEndMonth]} /> : null}
              {crossRead ? (
                <ul className="space-y-1.5">
                  {crossGroups.map((g) => {
                    const key = `__cross__${g.month}`;
                    const breakdown = [
                      g.adds > 0 ? `追加 ${g.adds}` : '',
                      g.updates > 0 ? `変更 ${g.updates}` : '',
                      g.deletes > 0 ? `取消 ${g.deletes}` : '',
                    ]
                      .filter(Boolean)
                      .join('・');
                    const pastBlocked =
                      g.blocked - g.boundaryMoves - g.unsupported - g.unassigned - g.incomplete;
                    const blockedReasons = [
                      pastBlocked > 0 ? `今日と過去の日 ${pastBlocked}` : '',
                      g.boundaryMoves > 0 ? `月の境をまたぐ日の移動 ${g.boundaryMoves}` : '',
                      g.unsupported > 0 ? `准看・一般 ${g.unsupported}` : '',
                      g.unassigned > 0 ? `担当なし ${g.unassigned}` : '',
                      g.incomplete > 0 ? `登録の抜け ${g.incomplete}` : '',
                    ]
                      .filter(Boolean)
                      .join('・');
                    const unexpanded = looksUnexpanded(g, monthExpanded(g.month));
                    return (
                      <li
                        key={g.month}
                        className="flex flex-wrap items-center gap-2 rounded-md border border-border-subtle bg-bg-base px-2.5 py-1.5 text-[13px]"
                        data-testid={`sync-out-cross-month-${g.month}`}
                      >
                        <span className="font-bold text-text-primary">{g.label}</span>
                        <span className="text-text-secondary" data-testid="sync-out-cross-counts">
                          送れる <b className="tnum">{g.pending}</b> 件
                          {breakdown ? `（${breakdown}）` : ''}
                          {g.blocked > 0 ? `・送れない ${g.blocked} 件（${blockedReasons}）` : ''}
                          {g.sent > 0 ? `・送った ${g.sent} 件` : ''}
                        </span>
                        <span className="flex-1" />
                        <Button
                          type="button"
                          size="sm"
                          variant={armedKey === key ? 'default' : 'outline'}
                          className="h-8 px-3 text-[13px]"
                          disabled={sendDisabled || g.pending === 0}
                          data-testid={`sync-out-cross-send-${g.month}`}
                          title={`すべての拠点の ${monthNo(g.month)} 月分をまとめて送ります（連携の画面の［月末の準備］の 2 と同じ）`}
                          onClick={() => arm(key, () => void sendCrossMonth(g.month))}
                        >
                          <span aria-live="polite">
                            {armedKey === key
                              ? `全拠点の ${monthNo(g.month)} 月分 ${g.pending}件を送ります。もう一度押す`
                              : `⇧ ${monthNo(g.month)} 月分を送る ${g.pending}`}
                          </span>
                        </Button>
                        {g.blocked > 0 ? (
                          <small className="w-full text-[12px] text-text-muted">
                            送れない行（{blockedReasons}）は、カイポケで手で合わせてください。
                            {g.incomplete > 0
                              ? '登録の抜けは、らく助の登録を合わせてからもう一度読むと送れます。'
                              : ''}
                          </small>
                        ) : null}
                        {unexpanded ? (
                          <p
                            className="w-full rounded bg-warning-bg px-2 py-1 text-[12px] text-warning-strong"
                            role="alert"
                            data-testid={`sync-out-cross-unexpanded-${g.month}`}
                          >
                            <b>展開を忘れていませんか</b>　{monthNo(g.month)}{' '}
                            月分は送る行がすべて「追加」です。カイポケにこの月の予定がまだ無いのかもしれません。連携の画面の［月末の準備］の
                            1（展開）が済んでいるかを確かめてください。
                          </p>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              ) : null}
            </div>
          ) : null}

          {/* 非稼働患者の取消まとめ (§3-5)。1 患者 1 行に束ねて「なぜ大量の取消が
              出ているのか」を先に伝える。残骸 (取消漏れ) があれば警告も出す。 */}
          {inactiveGroups.length > 0 || inactiveResidue > 0 ? (
            <div className="mt-2 space-y-1" data-testid="sync-out-inactive">
              {inactiveGroups.map((g) => (
                <p
                  key={g.patient_id}
                  className="text-[13px] text-text-secondary"
                  data-testid="sync-out-inactive-group"
                >
                  {g.patient_name} 様 {g.status_label ?? inactiveStatusLabel(g.status) ?? '非稼働'}
                  の取消 {g.sendable_count} 件
                  {/* 過去日は実績保護で送れない (§3-5)。総数との差をそのまま書く。 */}
                  {g.count > g.sendable_count ? (
                    <small className="ml-1 text-[12px] text-text-muted">
                      （うち過去の日 {g.count - g.sendable_count} 件は送れません）
                    </small>
                  ) : null}
                </p>
              ))}
              {inactiveResidue > 0 ? (
                <p
                  className="rounded bg-warning-bg px-2 py-1 text-[13px] font-bold text-warning-strong"
                  role="alert"
                  data-testid="sync-out-inactive-residue"
                >
                  非稼働患者の予定が {inactiveResidue} 件残っています（要確認）
                </p>
              ) : null}
            </div>
          ) : null}

          {pendingDeleteCount > 0 ? (
            <p
              className="mt-2 text-[13px] text-text-secondary"
              data-testid="sync-out-pending-deletes"
            >
              {/* 「明日から先だけ」の見出しの下でも、消す件数は過ぎた日の分も数える (PO 12/6)。 */}
              カイポケから消す {pendingDeleteCount}{' '}
              件（過ぎた日の分も含みます。［カイポケへ送る］の窓で送ります）
            </p>
          ) : null}

          {summary ? (
            <div className="mt-2 empty:hidden">
              <SendCheckNotice check={summary.send_check} blockedCount={summary.incomplete_count} />
            </div>
          ) : null}

          {running && outRows.length === 0 ? (
            monthCross ? null : (
              workingBlock
            )
          ) : outRows.length === 0 ? (
            monthCross ? null : (
              <p className="mt-2 text-[13px] text-text-muted" data-testid="sync-out-empty">
                {noSnapshot
                  ? 'カイポケの控えがまだありません。［確かめる］でカイポケを読んでください。'
                  : pendingDeleteCount > 0
                    ? // 消す控えが残っているので「カイポケと同じ」とは言わない。
                      '送る予定の変更はありません。'
                    : '送るものはありません（カイポケと同じです）。'}
              </p>
            )
          ) : (
            <ul className="mt-2 space-y-1.5">
              {outRows.map((r) => {
                const selected = selectedUnsent?.id === r.id;
                return (
                  <SyncStripRow
                    key={r.id}
                    testId="sync-out-row"
                    dateLabel={r.dateIso ? fmtMd(r.dateIso) : '日付不明'}
                    kindLabel={r.kind === 'visit' ? '訪問' : 'イベント'}
                    tag={
                      r.rpaUnsupported
                        ? { label: '送れない', tone: 'na' }
                        : r.unassigned
                          ? { label: '担当なし', tone: 'na' }
                          : r.incomplete
                            ? { label: '登録の抜け', tone: 'na' }
                            : ACTION_TAG[r.action]
                    }
                    extraTag={
                      r.inactivePatient
                        ? inactivePatientTag(r.action, 'sync-out-inactive-tag')
                        : undefined
                    }
                    headline={r.headline}
                    change={r.change}
                    note={
                      r.action === 'delete' && (r.rpaUnsupported || r.unassigned || r.incomplete)
                        ? WAITING_DELETE_NOTE
                        : r.rpaUnsupported
                          ? RPA_UNSUPPORTED_NOTE
                          : r.unassigned
                            ? UNASSIGNED_NOTE
                            : r.incomplete
                              ? INCOMPLETE_NOTE
                              : r.inactivePatient
                                ? INACTIVE_PATIENT_NOTE[r.action]
                                : OUT_NOTE[r.action]
                    }
                    muted={r.rpaUnsupported || r.unassigned || r.incomplete}
                    selected={selected}
                    onSelect={() => setUnsentId(selected ? null : r.id)}
                    actions={[
                      {
                        label: '送る',
                        primary: true,
                        disabled: sendDisabled || r.rpaUnsupported || r.unassigned || r.incomplete,
                        testId: 'sync-out-send',
                        onClick: () => void sendUnsent([r], r.id),
                      },
                    ]}
                  >
                    {selected && r.marker ? (
                      <DiffDetailCard
                        marker={r.marker}
                        direction="outbound"
                        staffNameById={staffNameById}
                        className="ml-6 border-brand-primary-light border-l-4 border-l-brand-primary"
                      />
                    ) : null}
                  </SyncStripRow>
                );
              })}
            </ul>
          )}

          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <small className="text-[12px] text-text-muted" data-testid="sync-out-past-note">
              {pastRows.length > 0
                ? `今日と過去の日は送れません（${pastRows.length}件・出していません）。カイポケで手で合わせてください`
                : ''}
            </small>
            <span className="flex-1" />
            {/* 月をまたぐ週で、イベントも無いときは出さない (送るのは上の月ごとのボタン)。 */}
            {monthCross && sendableRows.length === 0 ? null : (
              <Button
                type="button"
                size="sm"
                variant={armedKey === '__unsent_all__' ? 'default' : 'outline'}
                className="h-8 px-3 text-[13px]"
                disabled={sendDisabled || sendableRows.length === 0}
                data-testid="sync-unsent-send-all"
                onClick={() =>
                  arm('__unsent_all__', () => void sendUnsent(sendableRows, '__unsent_all__'))
                }
              >
                <span aria-live="polite">
                  {armedKey === '__unsent_all__'
                    ? `${sendableRows.length}件すべて送る？もう一度押す`
                    : `⇧ ${sendableRows.length}件すべて送る`}
                </span>
              </Button>
            )}
          </div>
        </div>
      ) : null}

      {/* ── 確かめる 欄 ── */}
      {openPanel === 'check' ? (
        <div
          className="border-t border-border-subtle bg-bg-base px-3.5 py-3"
          data-testid="sync-panel-check"
        >
          <h3 className={panelTitleCls}>
            確かめる
            {checkedAt ? (
              <small className="text-[12px] font-normal text-text-muted">
                {checkedAt} に読みました
              </small>
            ) : null}
            {!running ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="ml-auto h-7 px-2 text-[12px]"
                disabled={!canEdit || kaipokeUnavailable}
                data-testid="sync-check-rerun"
                title="カイポケのこの週の予定をもう一度読んで見比べます（見るだけ・2〜3 分）"
                onClick={() => void rec.runFetch()}
              >
                もう一度読む
              </Button>
            ) : null}
            {closeButton}
          </h3>

          {running ? (
            workingBlock
          ) : (
            <>
              {/* 3 つのまとめ: どこへ進むかを 1 目で。 */}
              <div className="mt-2 grid gap-2 sm:grid-cols-3" data-testid="sync-summary">
                {[
                  { k: 'カイポケで変わっている', v: String(inCount), s: '件 → ⇩ 取り込む' },
                  {
                    k: 'らく助で変えた（まだ送っていない）',
                    v: outUnknown ? '?' : String(outTotal),
                    s: outUnknown
                      ? '月をまたぐ週は ⇧ の欄で月ごとに読みます'
                      : `件${outBreakdown ? `（${outBreakdown}）` : ''} → ⇧ 送る`,
                  },
                  { k: '職種とサービス内容の違い', v: String(needsCheckCount), s: '件 → 詳しく' },
                ].map((c) => (
                  <div
                    key={c.k}
                    className="rounded-lg border border-border-subtle bg-bg-base px-3 py-2"
                  >
                    <p className="text-[12px] text-text-muted">{c.k}</p>
                    <p className="text-[22px] font-bold text-text-primary">
                      <span className="tnum">{c.v}</span>
                      <small className="ml-1 text-[12px] font-normal text-text-muted">{c.s}</small>
                    </p>
                  </div>
                ))}
              </div>

              {/* 実績のない日の案内 (全曜日の取込差分をまだ計算できていないとき)。 */}
              {rec.inSheetId == null && (rec.visitsPlan?.replaceDays.length ?? 0) > 0 ? (
                <div
                  className="mt-3 flex flex-wrap items-center gap-2 border-t border-dashed border-border-subtle pt-2.5"
                  data-testid="sync-replace-days"
                >
                  <p className="text-[12px] text-text-muted">
                    🗓 打刻のない日（{rec.visitsPlan!.replaceDays.map((d) => fmtMd(d)).join('・')}
                    ）の違いは、［打刻のない日も確かめる］で 1
                    件ずつ取り込めます。打刻のない日を丸ごと入れ替えるときは、連携の画面の［困ったとき］へ
                    {rec.visitsPlan!.replace
                      ? `（入れ替える予定 ${rec.visitsPlan!.replace.inserted} 件）`
                      : ''}
                    。
                  </p>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2.5 text-[12px]"
                    disabled={actionsDisabled}
                    data-testid="sync-in-diff-button"
                    title="打刻のない日も含めて、全曜日の違いを数えます（見るだけ・約 1 分）"
                    onClick={() => void rec.fetchInboundDiff()}
                  >
                    打刻のない日も確かめる（約 1 分）
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </div>
      ) : null}

      {/* ── 詳しく 欄 (§16-1: 名簿・職種とサービス内容の違い・この週の記録) ── */}
      {openPanel === 'more' ? (
        <div
          className="border-t border-border-subtle bg-bg-base px-3.5 py-3"
          data-testid="sync-panel-more"
        >
          <h3 className={panelTitleCls}>
            詳しく
            {closeButton}
          </h3>

          {running ? workingBlock : null}

          <h4 className="mt-2 text-[13px] font-bold text-text-secondary">
            職種とサービス内容の違い
          </h4>
          {/* 職種とサービス内容の違い (今までの「要確認」)。 */}
          {needsCheckCount > 0 ? (
            <div className="mt-2" data-testid="sync-needs-check">
              <ul className="space-y-1.5" data-testid="sync-service-mismatch">
                {serviceMismatches.map((p) => (
                  <SyncStripRow
                    key={p.key}
                    testId="sync-service-mismatch-row"
                    dateLabel={p.dateIso ? fmtMd(p.dateIso) : '日付不明'}
                    kindLabel="訪問"
                    tag={{ label: 'サービス内容', tone: 'update' }}
                    headline={`${p.patientName} 様 ${p.startTime}`}
                    note={`らく助: ${p.rakusuke} ／ カイポケ: ${p.kaipoke}`}
                    actions={[
                      {
                        label: 'この訪問だけカイポケに合わせる',
                        primary: true,
                        disabled: actionsDisabled,
                        testId: 'sync-service-mismatch-apply',
                        title:
                          'この訪問だけカイポケのサービス内容に合わせます（マスタは変えません）',
                        onClick: () => void applyServiceContent(p),
                      },
                    ]}
                  />
                ))}
                {qualificationMismatches.map((q) => (
                  <SyncStripRow
                    key={`mm-${q.name}`}
                    testId="sync-master-qual-mismatch"
                    dateLabel="スタッフ"
                    kindLabel="資格"
                    tag={{ label: 'ズレ', tone: 'update' }}
                    headline={`${q.name} さん`}
                    note={`カイポケ「${q.kaipokeQualification}」⇔ らく助「${q.rakusukeQualification}」（どちらが正しいかご確認ください）`}
                  />
                ))}
                {qualificationMissing.map((q) => (
                  <SyncStripRow
                    key={`ms-${q.staffId ?? q.name}`}
                    testId="sync-master-qual-missing"
                    dateLabel="スタッフ"
                    kindLabel="資格"
                    tag={{ label: '未設定', tone: 'na' }}
                    headline={`${q.name} さん`}
                    note={`カイポケ: ${q.kaipokeQualification} ／ らく助: 未設定`}
                    actions={[
                      {
                        label: 'カイポケの職種を採用',
                        primary: true,
                        disabled:
                          !canEdit ||
                          adoptingStaffId != null ||
                          q.staffId == null ||
                          !isKnownQualification(q.kaipokeQualification),
                        testId: 'sync-master-qual-adopt',
                        onClick: () => setAdoptTarget(q),
                      },
                    ]}
                  />
                ))}
                {qualificationAmbiguous.map((q) => (
                  <SyncStripRow
                    key={`am-${q.name}`}
                    testId="sync-master-qual-ambiguous"
                    dateLabel="スタッフ"
                    kindLabel="資格"
                    tag={{ label: '判別不可', tone: 'na' }}
                    headline={`${q.name} さん`}
                    note={`同じ名前の在職スタッフが複数います（カイポケ「${q.kaipokeQualification}」）。スタッフマスタで表記を分けてから設定してください`}
                  />
                ))}
              </ul>
            </div>
          ) : (
            <p className="mt-2 text-[12px] text-text-muted" data-testid="sync-needs-check-empty">
              違いはありません。職種の違いは、下の［名簿を確かめる］で読むと出ます。
            </p>
          )}

          {/* 名簿を確かめる (Phase M・master-reconcile)。 */}
          <div
            className="mt-3 border-t border-dashed border-border-subtle pt-2.5"
            data-testid="sync-master"
          >
            <h4 className="mb-1 text-[13px] font-bold text-text-secondary">名簿を確かめる</h4>
            <small className="text-[12px] text-text-muted" data-testid="sync-master-summary">
              {rec.masterResult
                ? `名簿（患者・スタッフの氏名）の見比べ: 一致 ${
                    rec.masterResult.patients.matched + rec.masterResult.staff.matched
                  } / 表記ズレ ${
                    rec.masterResult.patients.notationDiff.length +
                    rec.masterResult.staff.notationDiff.length
                  }`
                : '名簿（患者・スタッフの氏名）の見比べはまだです'}
            </small>

            <div className="mt-2 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 px-2.5 text-[12px]"
                  disabled={actionsDisabled}
                  data-testid="sync-master-button"
                  title="カイポケのこの月の予定に出てくる名前と、らく助の患者様・職員の登録の名前を見比べます（約 1 分）"
                  onClick={() => void rec.runMasterReconcile()}
                >
                  名簿を確かめる（約 1 分）
                </Button>
              </div>
              {rec.masterResult == null ? (
                <p className="text-[12px] text-text-muted">
                  利用者・職員の名前の書き方を、カイポケと見比べます（見るだけ）。
                  取り込む・送るで名前が結び付かないときに使います。
                </p>
              ) : (
                <div className="space-y-1.5" data-testid="sync-master-result">
                  {(
                    [
                      { label: '患者', g: rec.masterResult.patients },
                      { label: 'スタッフ', g: rec.masterResult.staff },
                    ] as const
                  ).map(({ label, g }) => (
                    <div key={label} className="rounded border border-border-subtle px-2 py-1.5">
                      <p className="text-[12px] font-bold text-text-primary">
                        {label}: 一致 {g.matched} ・ 表記ズレ {g.notationDiff.length} ・
                        カイポケのみ {g.kaipokeOnly.length} ・ らく助のみ {g.rakusukeOnly.length}
                      </p>
                      {g.notationDiff.length > 0 ? (
                        <p className="mt-0.5 text-[12px] text-amber-800">
                          🟡
                          表記ズレ（同期では自動で合わせています。らく助の登録の名前をカイポケにそろえると安心です）:{' '}
                          {g.notationDiff
                            .map((d) => `カイポケ「${d.kaipoke}」⇔らく助「${d.rakusuke}」`)
                            .join(' / ')}
                        </p>
                      ) : null}
                      {g.kaipokeOnly.length > 0 ? (
                        <p className="mt-0.5 text-[12px] text-violet-800">
                          🟣 カイポケのみ（らく助未登録）:{' '}
                          {g.kaipokeOnly
                            .map((n) =>
                              // スタッフ側だけ、カイポケの職種を氏名に添える (資格未登録の
                              // 人を新規登録するとき、何の資格で作ればよいかが分かる)。
                              label === 'スタッフ' && kaipokeQualificationByName.get(n)
                                ? `${n}（${kaipokeQualificationByName.get(n)}）`
                                : n,
                            )
                            .join('、')}
                        </p>
                      ) : null}
                      {g.rakusukeOnly.length > 0 ? (
                        <p className="mt-0.5 text-[12px] text-sky-800">
                          🔵 らく助のみ（当月のカイポケスケジュールに未出現）:{' '}
                          {g.rakusukeOnly.join('、')}
                        </p>
                      ) : null}
                    </div>
                  ))}
                  <div
                    className="rounded border border-border-subtle px-2 py-1.5"
                    data-testid="sync-master-qualifications"
                  >
                    <p className="text-[12px] font-bold text-text-primary">
                      資格: ズレ {qualificationMismatches.length} ・ 未設定{' '}
                      {qualificationMissing.length}
                      {qualificationAmbiguous.length > 0
                        ? ` ・ 同名で判別不可 ${qualificationAmbiguous.length}`
                        : ''}
                    </p>
                    <p className="mt-0.5 text-[12px] text-text-muted">
                      {needsCheckCount > 0
                        ? '内容は上の「職種とサービス内容の違い」に出しています。'
                        : 'カイポケの職種と一致しています（正看/准看の判定は正しく出ます）。'}
                    </p>
                  </div>
                  <p className="text-[11px] text-text-muted">
                    ※ カイポケ側は「当月のスケジュールに現れた氏名」で判定します
                    （予定の無い方は判定できません）。
                  </p>
                </div>
              )}
            </div>
          </div>

          <p className="mt-3 border-t border-dashed border-border-subtle pt-2.5 text-[12px] text-text-muted">
            この週の記録（送った・取り込んだ結果の A4）は、
            <Link
              href={RENKEI_SYSTEM_HREF}
              className="text-brand-primary underline underline-offset-2"
              data-testid="sync-more-system-link"
            >
              連携の画面の［仕組みのようす］
            </Link>
            で見られます。
          </p>
        </div>
      ) : null}

      {/* 資格の採用はマスタ更新 = その職員の全訪問に効く。影響範囲を見せて確認する。 */}
      <Dialog
        open={adoptTarget != null}
        onOpenChange={(o) => {
          if (!o && adoptingStaffId == null) setAdoptTarget(null);
        }}
      >
        <DialogContent className="max-w-sm" data-testid="sync-master-qual-confirm-dialog">
          <DialogHeader>
            <DialogTitle className="text-sm">資格を設定しますか？</DialogTitle>
            <DialogDescription className="text-[11px]">
              {adoptTarget
                ? `${adoptTarget.name}さんの資格を「${adoptTarget.kaipokeQualification}」にします。この職員の全訪問のサービス内容が変わります。`
                : ''}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={adoptingStaffId != null}
              onClick={() => setAdoptTarget(null)}
            >
              やめる
            </Button>
            <Button
              type="button"
              disabled={adoptingStaffId != null}
              data-testid="sync-master-qual-confirm"
              onClick={() => {
                const q = adoptTarget;
                setAdoptTarget(null);
                if (q) void adoptQualification(q);
              }}
            >
              設定する
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {daily.on ? (
        <DailySyncDialog
          kind={dailyOpen}
          officeId={daily.officeId}
          onClose={() => setDailyOpen(null)}
        />
      ) : null}
    </section>
  );
}
