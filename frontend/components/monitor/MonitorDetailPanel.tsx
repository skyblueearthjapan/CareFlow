'use client';

/**
 * 詳細パネル — 選択中の visit の予定/到着/退出/滞在/距離/GPS精度/理由/次距離。
 * 未訪問は即連絡ボックスを最上部に出す。visit 未選択で行 (職員) のみ選択時は
 * その人の 1 日の順路 (``MonitorRouteList``) を出す。
 *
 * 行 = 職員 (2026-10-01) からは、行の下に開くパネル (``page.tsx``) が
 * 「地図 / 順路 (MonitorRouteList) / この詳細」を横に並べて使う。
 *
 * 管理者には詳細の下に「実績の時刻を合わせる」枠 (打刻履歴の詳細と同じ部品
 * ``ActualTimeAdjustBox``) を出す。打刻なしの訪問は「到着・退出を手で入れる」。前日以前で
 * 退出が無い訪問は、滞在を数えず「退出未記録」と出す (pc-actual-time-edit-design-2026-10-06)。
 */
import { useState } from 'react';
import {
  Check,
  Circle,
  CircleCheck,
  CircleDot,
  CircleX,
  Clock,
  ExternalLink,
  MapPin,
  OctagonAlert,
  Timer,
  TriangleAlert,
  UserCheck,
  type LucideIcon,
} from 'lucide-react';

import { Button } from '@/components/ui/button';
import { LocationDriftNotice } from '@/components/patients/LocationDriftNotice';
import { ActualTimeAdjustBox } from '@/components/records/ActualTimeAdjustBox';
import { SignatureViewer } from '@/components/records/SignatureViewer';
import { targetFromMonitorVisit } from '@/components/records/actualTimeAdjust';
import { VisitRecordingLink } from '@/components/records/VisitRecordingLink';
import { VisitTasksBox } from '@/components/tasks/VisitTasksBox';
import { cn } from '@/lib/utils';
import { lateDeliveryLabel } from '@/lib/format/actualTime';
import {
  MAX_ROUTE_STOPS,
  googleMapsDayRouteUrl,
  googleMapsPlaceUrl,
  googleMapsRouteUrl,
} from '@/lib/maps';
import type { MonitorStaffRow, MonitorVisit } from '@/lib/schemas/monitor';

import { CourseTagChip, UnplannedChip } from './MonitorTimeline';
import {
  DEPARTURE_MISSING_LABEL,
  DEPARTURE_MISSING_REASON,
  LONG_INPROGRESS_REASON,
  MAP_MARKER_COLOR,
  STATUS_COLOR,
  STATUS_JUDGE,
  STATUS_LABEL,
  type DisplayStatus,
  actualArrivalIso,
  actualDepartureIso,
  adjustmentNotes,
  displayStatus,
  formatDistance,
  isDepartureMissing,
  isLongInprogress,
  isoToHm,
  isoToYmdHm,
} from './constants';

/** 判定見出しの status → lucide アイコン。 */
const STATUS_ICON: Record<DisplayStatus, LucideIcon> = {
  match: CircleCheck,
  review: TriangleAlert,
  mismatch: CircleX,
  inprogress: CircleDot,
  missing: TriangleAlert,
  future: Circle,
  awaiting: Clock,
};

interface MonitorDetailPanelProps {
  visit: MonitorVisit | null;
  row: MonitorStaffRow | null;
  onSelectVisit: (visitId: string) => void;
  /** 退出忘れしきい値 (分)。モニター応答の thresholds.max_inprogress_min を渡す。 */
  maxInprogressMin?: number;
  /** 確認済みにする (comment 任意)。admin/manager のみ呼ばれる。 */
  onReview?: (visitId: string, comment: string | null) => void;
  /** 確認を取り消す (undo)。 */
  onUnreview?: (visitId: string) => void;
  /** review/undo の実行中フラグ (ボタン無効化用)。 */
  reviewPending?: boolean;
  /** 札の色を拠点で揃えるための拠点 id の並び (モニター応答の offices 順)。 */
  officeIds?: readonly string[];
  /**
   * 実績の時刻を合わせる枠を出すか (管理者だけ)。出すかどうかの最終判断は訪問ごとの
   * ``adjust_allowed`` / ``manual_arrival_allowed`` (BE の判定)。
   */
  canAdjust?: boolean;
  /**
   * その職員の 1 日の訪問ぜんぶ (経路用)。「異常のみ」などで ``row.visits`` が
   * 絞られていても、経路の前後は本当の 1 日の順番で出す。省略時は ``row.visits``。
   */
  routeVisits?: MonitorVisit[];
  /**
   * 表示中の日 (YYYY-MM-DD)。渡したときだけ「事務所からのやること」の枠を出す
   * (管理者だけ・patient-tasks-design-2026-11-01 §3)。日付は付けるときの既定。
   */
  tasksDate?: string | null;
}

export function MonitorDetailPanel({
  visit,
  row,
  onSelectVisit,
  maxInprogressMin,
  onReview,
  onUnreview,
  reviewPending,
  officeIds = [],
  canAdjust = false,
  routeVisits,
  tasksDate = null,
}: MonitorDetailPanelProps) {
  if (visit) {
    return (
      <VisitDetail
        // 訪問を選び直したら作り直す (「サインを見る」を開いたまま次の訪問へ持ち越さない)。
        key={visit.visit_id}
        visit={visit}
        row={row}
        maxInprogressMin={maxInprogressMin}
        onReview={onReview}
        onUnreview={onUnreview}
        reviewPending={reviewPending}
        canAdjust={canAdjust}
        routeVisits={routeVisits}
        tasksDate={tasksDate}
      />
    );
  }
  if (row) {
    return (
      <div className="p-4">
        <h3 className="m-0 mb-1 text-[15px] font-bold text-text-primary">
          {row.staff_name ?? '担当なし'}
        </h3>
        <MonitorRouteList
          row={row}
          onSelectVisit={onSelectVisit}
          officeIds={officeIds}
          routeVisits={routeVisits}
        />
      </div>
    );
  }
  return (
    <div
      className="flex min-h-[240px] items-center justify-center px-6 py-8 text-center text-[13px] text-text-muted"
      data-testid="monitor-detail-empty"
    >
      職員の行を押すと、その人の 1 日の順路と地図を表示。
      <br />
      各訪問のカード／上部の要対応カードを押すと詳細。
    </div>
  );
}

/**
 * その人の 1 日の順路 (行 = 職員)。時刻順の訪問を番号つきで並べ、拠点をまたぐ所に
 * 「稲毛から都賀へ移動」を挟む。訪問を押すと、その訪問の詳細を開く。
 */
export function MonitorRouteList({
  row,
  onSelectVisit,
  selectedVisitId = null,
  officeIds = [],
  routeVisits,
}: {
  row: MonitorStaffRow;
  onSelectVisit: (visitId: string) => void;
  selectedVisitId?: string | null;
  officeIds?: readonly string[];
  /** その職員の 1 日の訪問ぜんぶ (経路用・省略時は ``row.visits``)。 */
  routeVisits?: MonitorVisit[];
}) {
  const unassigned = row.staff_id == null;
  // 1 日の順路をまとめて Google マップの経路で (PO 要望 2026-10-17)。担当なしの行は出さない。
  const dayRoute = unassigned
    ? null
    : googleMapsDayRouteUrl(routeStops(routeVisits ?? row.visits).map((v) => v.patient_address));
  return (
    <div data-testid="monitor-detail-route">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-sm text-text-secondary">
        <span>
          {unassigned
            ? `担当が決まっていない訪問 ${row.visits.length}件（1 人の順路ではありません）`
            : `${row.office_name ?? '所属なし'} ・ 1 日の順路 ・ 訪問 ${row.visits.length}件`}
        </span>
        {dayRoute && (
          <a
            href={dayRoute.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-brand-primary px-2 py-0.5 text-xs font-semibold text-brand-primary-hover hover:bg-brand-primary-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-primary"
            title={
              dayRoute.truncated
                ? `Google マップで開けるのは ${MAX_ROUTE_STOPS} か所までです。最初の ${MAX_ROUTE_STOPS} か所を開きます`
                : undefined
            }
            data-testid="monitor-route-day-map"
          >
            {dayRoute.truncated ? `経路を地図で（${MAX_ROUTE_STOPS} か所まで）` : '経路を地図で'}
            <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </a>
        )}
      </div>
      {row.visits.length === 0 ? (
        <div className="rounded-md border border-border-default bg-bg-base px-3 py-2.5 text-sm text-text-secondary">
          この日の訪問はありません。
        </div>
      ) : (
        <ol className="m-0 flex list-none flex-col gap-1 p-0">
          {row.visits.map((v, i) => {
            const st = displayStatus(v);
            const prev = i > 0 ? row.visits[i - 1] : undefined;
            const hop =
              prev &&
              prev.course_office_id &&
              v.course_office_id &&
              prev.course_office_id !== v.course_office_id;
            const sel = v.visit_id === selectedVisitId;
            return (
              <li key={v.visit_id}>
                {hop && (
                  <div
                    className="px-1.5 pb-1 text-xs font-bold text-warning-strong"
                    data-testid={`monitor-route-hop-${v.visit_id}`}
                  >
                    ↓ {prev.course_office_name ?? '—'}から{v.course_office_name ?? '—'}へ移動
                  </div>
                )}
                <button
                  type="button"
                  onClick={() => onSelectVisit(v.visit_id)}
                  aria-pressed={sel}
                  className={cn(
                    'flex min-h-11 w-full items-center gap-2 rounded-md border px-2.5 py-1.5 text-left',
                    sel
                      ? 'border-brand-primary bg-brand-primary-50'
                      : 'border-border-default bg-bg-base hover:bg-bg-muted',
                  )}
                >
                  <span
                    className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold text-white"
                    style={{ backgroundColor: MAP_MARKER_COLOR[st] }}
                  >
                    {i + 1}
                  </span>
                  <span className="w-11 shrink-0 text-sm tabular-nums text-text-secondary">
                    {v.start_time}
                  </span>
                  {v.is_unplanned ? (
                    <UnplannedChip className="text-xs" />
                  ) : v.course_tag ? (
                    <CourseTagChip
                      label={v.course_tag}
                      officeId={v.course_office_id}
                      officeIds={officeIds}
                      mismatch={!!v.course_staff_mismatch}
                      className="text-xs"
                    />
                  ) : null}
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold text-text-primary">
                    {v.patient_name ?? '—'}
                  </span>
                  <span className="shrink-0 text-xs" style={{ color: STATUS_COLOR[st] }}>
                    {STATUS_LABEL[st]}
                  </span>
                </button>
                {v.distance_to_next_m != null && (
                  <div className="py-0.5 pl-[38px] text-xs text-text-muted">
                    ↓ 次まで {formatDistance(v.distance_to_next_m)}
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

function VisitDetail({
  visit,
  row,
  maxInprogressMin,
  onReview,
  onUnreview,
  reviewPending,
  canAdjust,
  routeVisits,
  tasksDate,
}: {
  visit: MonitorVisit;
  row: MonitorStaffRow | null;
  maxInprogressMin?: number;
  onReview?: (visitId: string, comment: string | null) => void;
  onUnreview?: (visitId: string) => void;
  reviewPending?: boolean;
  canAdjust?: boolean;
  routeVisits?: MonitorVisit[];
  tasksDate?: string | null;
}) {
  const st = displayStatus(visit);
  const txt = STATUS_JUDGE[st];
  // 同じ職員の 1 日の順路で前後の訪問 (BE の「次の訪問まで」と同じ時刻順)。
  // 担当なしの行は 1 人の順路ではないので経路を出さない。
  const route =
    row && row.staff_id != null ? neighborVisits(routeVisits ?? row.visits, visit.visit_id) : null;
  const fromPrevUrl = route?.prev
    ? googleMapsRouteUrl(route.prev.patient_address, visit.patient_address)
    : null;
  const toNextUrl = route?.next
    ? googleMapsRouteUrl(visit.patient_address, route.next.patient_address)
    : null;
  const JudgeIcon = STATUS_ICON[st];
  // サインで記録 (signature-checkin-design §5-1): 退出 =「サイン」、そのときのボタンで
  // 記録した到着 =「QRなし（サイン）」。画像は「サインを見る」で (見た記録が残る)。
  const signatureId = visit.departure?.signature_id ?? null;
  const signedDeparture = visit.departure?.checkin_source === 'signature';
  const [viewSignature, setViewSignature] = useState(false);
  // 到着・退出は実績時刻 (調整後。無ければ読取時刻・設計 2026-09-30 §8-1)。
  // 滞在・到着ズレは BE が同じ実績時刻から出している。
  const departureIso = actualDepartureIso(visit);
  const arrivalIso = actualArrivalIso(visit);
  const arrive = arrivalIso != null ? isoToHm(arrivalIso) : '—';
  // 前日以前で退出が無い =「退出未記録」(滞在は数えない・当日の訪問中は従来どおり)。
  const departureMissing = isDepartureMissing(visit);
  const depart =
    departureIso != null
      ? isoToHm(departureIso)
      : departureMissing
        ? DEPARTURE_MISSING_LABEL
        : visit.phase === 'inprogress'
          ? '（滞在中）'
          : '—';
  const adjustNotes = adjustmentNotes(visit);
  const arrivalNote = adjustNotes.find((n) => n.kind === 'arrival');
  const departureNote = adjustNotes.find((n) => n.kind === 'departure');
  // 圏外で退避して後から届いた打刻 (設計 checkin-late-delivery-design-2026-10-01)。
  // 注意色にしない — 電波の届かない場所で読んだだけで、看護師の誤りではない。
  const arrivalLate = lateDeliveryLabel(visit.arrival_late_received_at);
  const departureLate = lateDeliveryLabel(visit.departure_late_received_at);
  const stay = departureMissing
    ? DEPARTURE_MISSING_LABEL
    : visit.stay_minutes != null
      ? `${visit.stay_minutes}分`
      : '—';
  // 合わせる枠 (管理者だけ・訪問ごとの可否は BE の判定)。
  const adjustTarget = targetFromMonitorVisit(visit);
  const showAdjust =
    !!canAdjust &&
    (adjustTarget.arrivalAt ? !!visit.adjust_allowed : !!visit.manual_arrival_allowed);
  const delay =
    visit.arrival_delay_min != null
      ? `${visit.arrival_delay_min >= 0 ? '+' : ''}${visit.arrival_delay_min}分`
      : '—';
  const dist = visit.arrival?.distance_m;
  const acc = visit.arrival?.accuracy_m;
  const distColor =
    st === 'mismatch'
      ? 'var(--error)'
      : st === 'review'
        ? 'var(--warning)'
        : 'var(--brand-primary-hover)';

  const judgeClass: Record<string, string> = {
    match: 'bg-brand-primary-50 text-brand-primary-hover',
    review: 'bg-warning-bg text-warning-strong',
    mismatch: 'bg-error-bg text-error',
    inprogress: 'bg-brand-primary-50 text-brand-primary-hover',
    missing: 'bg-error-bg text-error',
    future: 'bg-bg-muted text-text-secondary',
    awaiting: 'bg-bg-muted text-text-secondary',
  };

  return (
    <div className="p-4" data-testid="monitor-detail-visit">
      <h3 className="m-0 flex items-center gap-2 text-[15px] font-bold text-text-primary">
        {visit.patient_name ?? '—'} さん
        {visit.visit_group_id != null && (
          <span className="rounded-full bg-c-coupled-bg px-2 py-0.5 text-[11px] font-bold text-c-coupled">
            2名体制
          </span>
        )}
      </h3>
      <div className="mb-3 text-xs text-text-secondary">
        {/* 訪問単位の担当 (= モバイル「今日の訪問」と同一ソース) を優先表示。
            主担当が空でコース担当の行に入っている訪問は、その行の職員を出す。
            コースは訪問ごとの札 (「稲D」) と拠点。 */}
        {[
          visit.staff_name
            ? `担当: ${visit.staff_name}`
            : row?.staff_name
              ? `担当: ${row.staff_name}（コース担当）`
              : '担当なし',
          visit.is_unplanned ? '予定外' : visit.course_tag ? `コース ${visit.course_tag}` : null,
          visit.course_office_name,
        ]
          .filter(Boolean)
          .join(' ／ ')}
      </div>

      {/* 住所と「地図を開く」(PO 決定 2026-10-17: PC は場所を地図で見る・新しいタブ)。 */}
      {visit.patient_address?.trim() && (
        <div
          className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-secondary"
          data-testid="monitor-detail-address"
        >
          <MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span className="min-w-0 break-all">{visit.patient_address}</span>
          <a
            href={googleMapsPlaceUrl(visit.patient_address) ?? undefined}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-brand-primary px-2 py-0.5 font-semibold text-brand-primary-hover hover:bg-brand-primary-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-primary"
            data-testid="monitor-detail-map-link"
          >
            地図を開く
            <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </a>
        </div>
      )}

      {/* 登録の位置のずれ (location-drift-align-2026-10-17)。一般にも入るが、合わせるのは
          管理者だけ (staff-view-all-design-2026-12-20)。 */}
      <LocationDriftNotice
        className="mb-3"
        readOnly={!canAdjust}
        patientId={visit.patient_id}
        drift={visit.location_drift}
        registered={
          visit.patient_lat != null && visit.patient_lng != null
            ? { lat: visit.patient_lat, lng: visit.patient_lng }
            : null
        }
      />

      {/* 患者さんの家から家への経路 (PO 要望 2026-10-17)。押すと Google マップの経路が開く。 */}
      {(fromPrevUrl || toNextUrl) && (
        <div
          className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-secondary"
          data-testid="monitor-detail-routes"
        >
          <span>経路</span>
          {fromPrevUrl && route?.prev && (
            <RouteLink
              href={fromPrevUrl}
              label={`${route.prev.patient_name ?? '—'} さんから`}
              title={`前の訪問 ${route.prev.patient_name ?? '—'} さんの家から ${visit.patient_name ?? '—'} さんの家への経路`}
              testId="monitor-detail-route-prev"
            />
          )}
          {toNextUrl && route?.next && (
            <RouteLink
              href={toNextUrl}
              label={`${route.next.patient_name ?? '—'} さんへ`}
              title={`${visit.patient_name ?? '—'} さんの家から次の訪問 ${route.next.patient_name ?? '—'} さんの家への経路`}
              testId="monitor-detail-route-next"
            />
          )}
        </div>
      )}

      {/* 🎙 記録を見る (音声記録がある訪問だけ・visit-voice-record-design §11-2)。 */}
      <div className="mb-3">
        <VisitRecordingLink visitId={visit.visit_id} />
      </div>

      {/* 事務所からのやること (管理者だけ・patient-tasks-design §3)。 */}
      {tasksDate && (
        <VisitTasksBox
          visitId={visit.visit_id}
          visitDate={tasksDate}
          patientId={visit.patient_id}
          patientName={visit.patient_name ?? null}
        />
      )}

      {/* 同行 (§7.3): 担当乖離とは別枠の情報表示 (複数名対応・確定#5)。 */}
      {(visit.accompaniment_staff_names?.length ?? 0) > 0 || visit.accompaniment_staff_name ? (
        <div
          className="mb-3 text-xs font-medium text-info"
          data-testid="monitor-detail-accompaniment"
        >
          同行:{' '}
          {(visit.accompaniment_staff_names?.length ?? 0) > 0
            ? visit.accompaniment_staff_names!.join('・')
            : visit.accompaniment_staff_name}
        </div>
      ) : null}

      {/* 予定外訪問 (qr-open-checkin-design.md §6): 予定に無い実績。「予定外」の札と同じ配色。 */}
      {visit.is_unplanned && (
        <div
          className="mb-3 rounded border border-unplanned bg-unplanned-bg p-3 text-[13px] leading-relaxed text-unplanned"
          data-testid="monitor-detail-unplanned"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold">
            <MapPin className="h-3.5 w-3.5" />
            予定外訪問
          </span>
          <div>予定に無い訪問の実績です（QR打刻で記録）。</div>
          {visit.actual_staff_name && <div>実際の訪問: {visit.actual_staff_name}</div>}
        </div>
      )}

      {/* 代行 (§6 #7): 予定側の担当は書き換えず「予定 / 実際」を並記する。
          予定外と併発しうるので (バッジ / チップと同じく) 排他にしない。
          「実際の訪問」は substitute_staff_name (代行した人)。actual_staff_name は最新
          打刻者のため、代行後に担当本人が打ち直すと担当本人名になり矛盾する。 */}
      {visit.is_substitute && (
        <div
          className="mb-3 rounded border border-info bg-info-bg p-3 text-[13px] leading-relaxed text-text-primary"
          data-testid="monitor-detail-substitute"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold text-info-strong">
            <UserCheck className="h-3.5 w-3.5" />
            代行
          </span>
          <div>予定の担当: {visit.staff_name ?? '—'}</div>
          {visit.substitute_staff_name ? (
            <div>実際の訪問: {visit.substitute_staff_name}</div>
          ) : (
            <div>担当外のスタッフが訪問しました（代行者名は記録なし）。</div>
          )}
        </div>
      )}

      <div
        className={cn(
          'mb-3 flex items-center gap-2.5 rounded px-3 py-2.5 text-[13px] font-semibold',
          judgeClass[st],
        )}
      >
        <JudgeIcon className="h-[18px] w-[18px] shrink-0" /> {txt}
        {dist != null && `（${Math.round(dist)}m）`}
      </div>

      {(onReview || onUnreview) && (
        <ReviewSection
          visit={visit}
          onReview={onReview}
          onUnreview={onUnreview}
          reviewPending={reviewPending}
        />
      )}

      {visit.pair_waiting && (
        <div
          className="mb-3 rounded border border-border-default bg-bg-muted p-3 text-[13px] leading-relaxed text-text-secondary"
          data-testid="monitor-pair-waiting-note"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold">
            <Clock className="h-3.5 w-3.5" />
            ペア待ち
          </span>
          同住所・同時刻の相方を対応中のため到着待ちです（未訪問ではありません）。
        </div>
      )}

      {isLongInprogress(visit, maxInprogressMin) && (
        <div
          className="mb-3 rounded border border-border-warning bg-warning-bg p-3 text-[13px] leading-relaxed text-warning-strong"
          data-testid="monitor-long-inprogress"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold">
            <Timer className="h-3.5 w-3.5" />
            要確認
          </span>
          {LONG_INPROGRESS_REASON}（滞在 {visit.stay_minutes}分）
        </div>
      )}

      {departureMissing && (
        <div
          className="mb-3 rounded border border-border-warning bg-warning-bg p-3 text-[13px] leading-relaxed text-warning-strong"
          data-testid="monitor-departure-missing"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold">
            <Timer className="h-3.5 w-3.5" />
            {DEPARTURE_MISSING_LABEL}
          </span>
          {DEPARTURE_MISSING_REASON}（滞在時間は数えません）。
          {showAdjust && '下の枠で退出の時刻を記録できます。'}
        </div>
      )}

      {visit.phase === 'missing' && (
        <div
          className="mb-3 rounded-md border border-border-error bg-error-bg p-3"
          data-testid="monitor-callbox"
        >
          <div className="mb-1.5 flex items-center gap-1 text-[13px] font-bold text-error">
            <OctagonAlert className="h-4 w-4" />
            未訪問 — 即対応
          </div>
          <div className="mb-2 text-xs text-text-secondary">
            予定 {visit.start_time}–{visit.end_time} を過ぎても到着スキャンがありません。
          </div>
          <div className="text-xs text-text-secondary">
            {visit.reason ? `理由: ${visit.reason}` : '理由未入力 — スタッフへ確認してください。'}
          </div>
        </div>
      )}

      {visit.phase !== 'missing' && visit.reason && (
        <div
          className={cn(
            'mb-3 rounded border p-3 text-[13px] leading-relaxed',
            st === 'mismatch'
              ? 'border-border-error bg-error-bg'
              : 'border-border-warning bg-warning-bg',
          )}
        >
          <span className="mb-1 block text-[11px] font-bold text-text-secondary">
            {st === 'mismatch' ? '場所違いの理由' : '理由'}（スタッフ入力）
          </span>
          {visit.reason}
        </div>
      )}

      {/* 実績の時刻の調整 (閲覧のみ)。読取時刻・理由・誰がいつ合わせたかを出す。
          注意色にしない — 遅れて記録されるのは看護師の誤りではない (PO 決定)。 */}
      {adjustNotes.length > 0 && (
        <div
          className="mb-3 rounded border border-brand-primary-light bg-brand-primary-50 p-3 text-[13px] leading-relaxed text-text-primary"
          data-testid="monitor-detail-adjusted"
        >
          <span className="mb-1 flex items-center gap-1 text-[11px] font-bold text-brand-primary-hover">
            <Clock className="h-3.5 w-3.5" />
            時刻の調整
          </span>
          {adjustNotes.map((n) => (
            <div key={n.kind} className="mb-1 last:mb-0">
              <div className="tabular-nums">
                {n.label} {n.at}
                {n.manual ? '（手入力・読み取りなし）' : n.readAt ? `（読取 ${n.readAt}）` : ''}
              </div>
              {(n.reason || n.by) && (
                <div className="text-xs text-text-secondary">
                  {[n.reason ? `理由: ${n.reason}` : null, n.by].filter(Boolean).join(' ／ ')}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {visit.phase !== 'missing' && (
        <div className="mb-3 rounded-md border border-border-default bg-bg-base px-3.5 py-1.5">
          <Kv k="予定時刻" v={`${visit.start_time} – ${visit.end_time}`} />
          <Kv
            k={
              arrivalNote?.manual
                ? '到着（手入力）'
                : arrivalNote
                  ? '到着（調整後）'
                  : '到着（QR/GPS）'
            }
            v={arrive}
          />
          {arrivalNote?.readAt && <Kv k="到着の読取時刻" v={arrivalNote.readAt} />}
          {arrivalLate && <Kv k="到着の記録" v={arrivalLate} />}
          <Kv
            k={
              departureNote?.manual
                ? '退出（手入力）'
                : departureNote
                  ? '退出（調整後）'
                  : '退出（QR/GPS）'
            }
            v={depart}
          />
          {departureNote?.readAt && <Kv k="退出の読取時刻" v={departureNote.readAt} />}
          {departureLate && <Kv k="退出の記録" v={departureLate} />}
          {signedDeparture && (
            <Kv
              k="記録の方法"
              v={`到着 ${
                visit.arrival?.checkin_source === 'qr'
                  ? 'QR'
                  : visit.arrival?.checkin_source === 'manual'
                    ? 'QRなし（サイン）'
                    : '記録なし'
              }・退出 サイン`}
            />
          )}
          {signatureId && (
            <div className="flex items-center justify-between border-b border-border-default/40 py-2 text-[13px] last:border-b-0">
              <span className="text-text-secondary">サイン</span>
              <button
                type="button"
                onClick={() => setViewSignature(true)}
                className="inline-flex h-8 items-center rounded-md border border-brand-primary px-2.5 text-[13px] font-semibold text-brand-primary-hover hover:bg-brand-primary-50"
                data-testid="monitor-view-signature"
              >
                サインを見る
              </button>
              <SignatureViewer
                signatureId={viewSignature ? signatureId : null}
                onClose={() => setViewSignature(false)}
                title={`サイン — ${visit.patient_name ?? ''} 様`}
                meta={depart !== '—' ? `退出 ${depart} にサイン` : undefined}
              />
            </div>
          )}
          {/* 未訪問の記録の後に到着が入った訪問: いまの状態ではなく履歴として出す。 */}
          {visit.no_show != null && arrivalIso != null && (
            <Kv
              k="未訪問の記録（履歴）"
              v={visit.no_show.reason ? `あり（理由: ${visit.no_show.reason}）` : 'あり'}
            />
          )}
          <Kv k="滞在時間" v={stay} />
          <Kv k="到着ズレ" v={delay} />
          {dist != null && (
            <Kv k="訪問先の住所からの距離" v={`${Math.round(dist)}m`} vColor={distColor} />
          )}
          {acc != null && <Kv k="GPS精度" v={`±${Math.round(acc)}m`} />}
          {visit.distance_to_next_m != null && (
            <Kv k="次の訪問まで" v={formatDistance(visit.distance_to_next_m)} />
          )}
        </div>
      )}

      {/* 実績の時刻を合わせる (管理者だけ・打刻履歴の詳細と同じ部品)。保存すると
          モニターを取り直し、バーに「調整」「手入力」の印が付く。 */}
      {showAdjust && (
        <ActualTimeAdjustBox
          // 取り直したモニターで時刻が変わったら、入力欄を新しい値から作り直す。
          key={[
            visit.visit_id,
            adjustTarget.arrivalAt,
            adjustTarget.departureAt,
            adjustTarget.arrivalAdjusted,
            adjustTarget.departureAdjusted,
            adjustTarget.arrivalManual,
            adjustTarget.departureManual,
          ].join('|')}
          target={adjustTarget}
          naReason="この訪問の実績は、いまは合わせられません"
          testIdPrefix="monitor-adjust"
        />
      )}
    </div>
  );
}

/**
 * 「確認済みにする」セクション (Phase 5-3)。
 *
 * - 未確認: 「✓ 確認済みにする」ボタン → クリックで理由 (任意) 入力フォームを開き、
 *   確定で review を送る。
 * - 確認済み: 確認者 / 日時 / 理由を表示し「確認を取り消す (undo)」ボタンを出す。
 */
function ReviewSection({
  visit,
  onReview,
  onUnreview,
  reviewPending,
}: {
  visit: MonitorVisit;
  onReview?: (visitId: string, comment: string | null) => void;
  onUnreview?: (visitId: string) => void;
  reviewPending?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState('');

  if (visit.reviewed) {
    return (
      <div
        className="mb-3 rounded border border-brand-primary-light bg-brand-primary-50 p-3"
        data-testid="monitor-review-done"
      >
        <div className="mb-1 flex items-center gap-1.5 text-[13px] font-bold text-brand-primary-hover">
          <Check className="h-3.5 w-3.5" />
          確認済み
        </div>
        <div className="text-xs text-text-secondary">
          {visit.reviewed_by_name ?? '—'}
          {visit.reviewed_at != null && ` ／ ${isoToYmdHm(visit.reviewed_at)}`}
        </div>
        {visit.review_comment && (
          <div className="mt-1.5 whitespace-pre-wrap text-xs text-text-primary">
            {visit.review_comment}
          </div>
        )}
        {onUnreview && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="monitor-review-undo"
            disabled={reviewPending}
            onClick={() => onUnreview(visit.visit_id)}
            className="mt-2 h-7 px-2.5 text-xs font-semibold text-text-secondary"
          >
            確認を取り消す
          </Button>
        )}
      </div>
    );
  }

  if (!onReview) return null;

  if (!open) {
    return (
      <Button
        type="button"
        variant="outline"
        data-testid="monitor-review-button"
        onClick={() => setOpen(true)}
        className="mb-3 h-auto w-full gap-1.5 rounded border-brand-primary-light bg-brand-primary-50 px-3 py-2 text-[13px] font-bold text-brand-primary-hover hover:bg-brand-primary-light hover:text-brand-primary-hover"
      >
        <Check className="h-3.5 w-3.5" />
        確認済みにする
      </Button>
    );
  }

  return (
    <div
      className="mb-3 rounded border border-brand-primary-light bg-brand-primary-50 p-3"
      data-testid="monitor-review-form"
    >
      <label className="mb-1 block text-[11px] font-bold text-text-secondary">
        確認理由（任意）
      </label>
      <textarea
        data-testid="monitor-review-comment"
        value={comment}
        onChange={(e) => setComment(e.target.value)}
        rows={2}
        placeholder="例: 電話で在宅を確認済み"
        className="mb-2 w-full resize-none rounded-md border border-border-default bg-bg-base px-2 py-1.5 text-xs"
      />
      <div className="flex gap-2">
        <Button
          type="button"
          variant="default"
          size="sm"
          data-testid="monitor-review-submit"
          disabled={reviewPending}
          onClick={() => {
            onReview(visit.visit_id, comment.trim() || null);
            setOpen(false);
            setComment('');
          }}
          className="h-7 px-3 text-xs font-bold"
        >
          確定
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            setOpen(false);
            setComment('');
          }}
          className="h-7 px-3 text-xs font-semibold text-text-secondary"
        >
          キャンセル
        </Button>
      </div>
    </div>
  );
}

/**
 * 経路に入れる訪問を時刻順に (BE の「次の訪問まで」と同じ並び)。
 * 稼働中でない患者の残骸 (入院中など・行かない家) は外す。
 */
function routeStops(visits: readonly MonitorVisit[]): MonitorVisit[] {
  return visits
    .filter((v) => v.patient_status == null || v.patient_status === 'active')
    .sort(
      (a, b) => a.start_time.localeCompare(b.start_time) || a.end_time.localeCompare(b.end_time),
    );
}

/**
 * この訪問の前と後ろで、住所のある一番近い訪問 (無ければ null)。
 * 住所の無い方は 1 日の経路と同じく飛ばす。
 */
function neighborVisits(
  visits: readonly MonitorVisit[],
  visitId: string,
): { prev: MonitorVisit | null; next: MonitorVisit | null } {
  const ordered = routeStops(visits);
  const i = ordered.findIndex((v) => v.visit_id === visitId);
  if (i < 0) return { prev: null, next: null };
  const hasAddr = (v: MonitorVisit) => !!v.patient_address?.trim();
  const prev = ordered.slice(0, i).reverse().find(hasAddr) ?? null;
  const next = ordered.slice(i + 1).find(hasAddr) ?? null;
  return { prev, next };
}

function RouteLink({
  href,
  label,
  title,
  testId,
}: {
  href: string;
  label: string;
  title: string;
  testId: string;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={title}
      aria-label={title}
      className="inline-flex max-w-full items-center gap-1 rounded-md border border-border-default px-2 py-0.5 font-semibold text-brand-primary-hover hover:border-brand-primary hover:bg-brand-primary-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-primary"
      data-testid={testId}
    >
      <span className="min-w-0 truncate">{label}</span>
      <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  );
}

function Kv({ k, v, vColor }: { k: string; v: string; vColor?: string }) {
  return (
    <div className="flex justify-between border-b border-border-default/40 py-2 text-[13px] last:border-b-0">
      <span className="text-text-secondary">{k}</span>
      <span className="font-semibold tabular-nums" style={vColor ? { color: vColor } : undefined}>
        {v}
      </span>
    </div>
  );
}
