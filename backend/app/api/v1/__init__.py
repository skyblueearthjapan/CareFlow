"""v1 API router aggregation."""

from fastapi import APIRouter

from app.api.v1 import (
    acceptance_calendar,
    acceptance_matrix,
    accompaniments,
    admin,
    admin_checkin,
    admin_geocoding,
    admin_visit_recordings,
    admin_visit_signatures,
    agent,
    agent_transcribe,
    allocate,
    audit_logs,
    auth,
    business_profile,
    checkin_settings,
    cities,
    copy_week,
    course_templates,
    courses,
    daily_sync,
    dashboard,
    diff,
    event_templates,
    feasibility,
    geocoding,
    google_drive,
    health,
    integrations,
    leave,
    leave_kaipoke,
    monthly_actual,
    notifications,
    office_feature_flags,
    offices,
    op_log,
    patient_contacts,
    patient_fixed_visits,
    patient_location,
    patient_ng_staff,
    patient_qr,
    patient_same_address_links,
    patient_sync,
    patients,
    patients_excel,
    pending_requests,
    recurring_tasks,
    schedule,
    schedule_v2,
    scheduling_settings,
    shift_requests,
    sms,
    special_visits,
    staff,
    staff_event_defaults,
    staff_events,
    staff_excel,
    staff_overrides,
    staff_shift_confirmations,
    staff_shifts,
    substitute_candidates,
    sync_report,
    tasks,
    template_ws,
    visit_history,
    visit_monitor,
    visit_photos,
    visit_recordings,
    visit_review,
    visit_signatures,
    visits,
    week_clear,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(admin.router)
# Task #144: lat/lng 整合性 audit (定期 cron 用 admin endpoint).
api_router.include_router(admin_geocoding.router)
# QR チェックイン Phase 5-2 / 5-6: 未訪問通知 + GPS パージ (定期 cron 用 admin endpoint).
api_router.include_router(admin_checkin.router)
# 訪問の音声記録 Phase 1: 保持期間パージ (定期 cron 用 admin endpoint).
api_router.include_router(admin_visit_recordings.router)
# サインの画像のパージ (signature-checkin-design §5-1 Q5)。
api_router.include_router(admin_visit_signatures.router)
# W41+ patient master Excel import / export. Must be registered BEFORE
# patients.router so /patients/import-export/* paths are matched before the
# /patients/{patient_id} catch-all.
api_router.include_router(
    patients_excel.router,
    prefix="/patients/import-export",
    tags=["patients-excel"],
)
# W9-BE1: patient fixed-visit pattern sub-resource.
# Phase G-21 final H3: patients.router の **前** に登録すること.
# FastAPI 現行版は path specificity で fall-through するが、 ルート定義順依存に
# しないため明示的に patient_fixed_visits を先に登録する.
# 例: PATCH /patients/fixed-visits/{pfv_id}/pin が PATCH /patients/{patient_id}
# の path-param に吸われないよう保護する.
api_router.include_router(
    patient_fixed_visits.router, prefix="/patients", tags=["patient-fixed-visits"]
)
# QR 訪問チェックイン Phase 5-1: 患者 QR 発行 / 再発行 sub-resource.
# patients.router の **前** に登録し、/patients/{id}/qr が /patients/{id} の
# catch-all に吸われないようにする (patient_fixed_visits と同方針)。
api_router.include_router(patient_qr.router, prefix="/patients", tags=["patient-qr"])
# 登録の位置のずれと「打刻の場所に合わせる」(2026-10-17)。patient_qr と同方針で
# patients.router の **前** に登録する。
api_router.include_router(patient_location.router, prefix="/patients", tags=["patient-location"])
# NG スタッフ (患者×スタッフ割当禁止) sub-resource.
# patient_fixed_visits / patient_qr と同方針で patients.router の **前** に登録し、
# /patients/{id}/ng-staff が /patients/{id} の catch-all に吸われないようにする。
api_router.include_router(patient_ng_staff.router, prefix="/patients", tags=["patient-ng-staff"])
# 患者様の連絡先 (contacts-phone-email-design-2026-11-05 §5)。/patients/contacts/summary が
# /patients/{patient_id} に吸われないよう、patients.router の **前** に登録する。
api_router.include_router(patient_contacts.router, prefix="/patients", tags=["patient-contacts"])
api_router.include_router(patients.router, prefix="/patients", tags=["patients"])
# 今週 visits → 固定枠 (PFV) 個別反映 sub-resource.
# POST /patients/{patient_id}/sync-week-visits-to-fixed
api_router.include_router(patient_sync.router, prefix="/patients", tags=["patient-sync"])
# Sub-resource routers MUST be included BEFORE staff.router so that the more
# specific paths (/staff/{id}/shifts etc.) are matched before the generic
# /staff/{id} catch-all in staff.router.
# Staff master Excel import / export. Must be registered BEFORE staff.router so
# that /staff/import-export/* paths are matched before the /staff/{staff_id}
# catch-all (mirrors patients_excel.router placement).
api_router.include_router(
    staff_excel.router,
    prefix="/staff/import-export",
    tags=["staff-excel"],
)
api_router.include_router(staff_shifts.router, prefix="/staff", tags=["staff-shifts"])
api_router.include_router(staff_overrides.router, prefix="/staff", tags=["staff-overrides"])
api_router.include_router(
    staff_shift_confirmations.router, prefix="/staff", tags=["staff-shift-confirmations"]
)
api_router.include_router(
    staff_event_defaults.router, prefix="/staff", tags=["staff-event-defaults"]
)
# 一括登録 (staff-event-history-design.md §2 Phase 3): staff スコープを持たないため
# /staff-event-defaults/* として別に登録する。
api_router.include_router(
    staff_event_defaults.bulk_router,
    prefix="/staff-event-defaults",
    tags=["staff-event-defaults"],
)
api_router.include_router(staff_events.router, prefix="/staff", tags=["staff-events"])
# イベントひな形 (staff-event-history-design.md §2 Phase 2). 共通 + 個人の 1 リソース
# なので /staff 配下ではなくトップレベル (/event-templates) に置く。
api_router.include_router(
    event_templates.router, prefix="/event-templates", tags=["event-templates"]
)
# Wave 4-D: shift-request sub-resource (/staff/{id}/shift-requests).
api_router.include_router(shift_requests.router, prefix="/staff", tags=["shift-requests"])
# NG スタッフ逆引き (/staff/{id}/ng-patients). 実装は patient_ng_staff.py に同居
# (同じ patient_ng_staff テーブルが正典). staff.router の **前** に登録し、
# /staff/{staff_id} の catch-all に吸われないようにする。
api_router.include_router(patient_ng_staff.staff_router, prefix="/staff", tags=["patient-ng-staff"])
api_router.include_router(staff.router, prefix="/staff", tags=["staff"])
# Wave 4-D: visit photo sub-resource (/visits/{id}/photos[...]) — registered
# before visits.router so its routes are matched before the generic
# /visits/{visit_id} catch-all.
api_router.include_router(visit_photos.router, prefix="/visits", tags=["visit-photos"])
# /visits/{visit_id}/review (確認済み) — visits.router の前に登録 (Phase 5-3)。
api_router.include_router(visit_review.router, prefix="/visits", tags=["visit-review"])
# 事務所からのやること (patient-tasks-design-2026-11-01)。/tasks・/task-item-types・
# /visits/{visit_id}/tasks を持つので prefix は付けない (visits.router の前に登録)。
api_router.include_router(tasks.router, tags=["tasks"])
# 毎月のやること (patient-tasks-recurring-design-2026-11-02)。router 自身が prefix
# "/recurring-task-rules" を持つ (一覧と試し表示は一般も読める・ほかは管理者だけ)。
api_router.include_router(recurring_tasks.router, tags=["tasks"])
api_router.include_router(visits.router, prefix="/visits", tags=["visits"])
# 訪問の音声記録 (visit-voice-record-design-2026-09-17 §10-3)。router 自身が
# prefix "/visit-recordings" を持つのでここでは付けない。/visits/... とは
# パスが分かれているため visits.router との登録順には依存しない。
api_router.include_router(visit_recordings.router)
# サインの画像の取り出し (prefix "/visit-signatures" を持つ)。
api_router.include_router(visit_signatures.router)
# 月の実績 (訪問記録の「月の実績」タブ・admin・kaipoke-actual-write-design-2026-11-01 §5-3)。
# router 自身が prefix "/monthly-actual" を持つ。
api_router.include_router(monthly_actual.router)
# 打刻履歴 (visit-history-design-2026-09-30 §3・read-only)。router 自身が prefix
# "/visit-history" を持つ (visit_recordings と同じ作法)。
api_router.include_router(visit_history.router)
# QR 訪問チェックイン Phase 3: PC 訪問モニター集計 (admin/manager, read-only).
api_router.include_router(visit_monitor.router, prefix="/monitor", tags=["visit-monitor"])
# W2-BE4: Course CRUD (generate / fix / assign-staff は Wave 4 で追加).
api_router.include_router(courses.router, prefix="/courses", tags=["courses"])
# W15-BE1: 永続コーステンプレート CRUD.
api_router.include_router(
    course_templates.router, prefix="/course-templates", tags=["course-templates"]
)
# W15-BE1: 受入カレンダー (拠点単位の bulk upsert).
api_router.include_router(
    acceptance_calendar.router, prefix="/acceptance-calendar", tags=["acceptance-calendar"]
)
# 受け入れ枠マトリックス (拠点×曜日×時間帯 ○△× 自動算出, read-only).
api_router.include_router(
    acceptance_matrix.router, prefix="/acceptance-matrix", tags=["acceptance-matrix"]
)
api_router.include_router(offices.router, prefix="/offices", tags=["offices"])
api_router.include_router(cities.router, prefix="/cities", tags=["cities"])
api_router.include_router(diff.router, prefix="/diff", tags=["diff"])
api_router.include_router(allocate.router, prefix="/allocate", tags=["allocate"])
api_router.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])
# 今日の同期 (admin・docs/plans/kaipoke-daily-sync-design-2026-12-05.md §7-2)。段階 0 は空。
# /integrations/daily-sync/* が integrations.router の道に取られないよう、その前に登録する。
api_router.include_router(daily_sync.router, prefix="/integrations/daily-sync", tags=["daily-sync"])
api_router.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
# 連携結果レポート (sync-result-report-design.md §3): read-only の派生機能なので
# 巨大な integrations.router とは別ファイル。同じ prefix に乗せて最終パスを
# /api/v1/integrations/kaipoke/jobs/{id}/report にする。
api_router.include_router(sync_report.router, prefix="/integrations", tags=["integrations"])
# Geocoding relay: POST /geocode + GET /geocoding/cache (Wave 4-C).
api_router.include_router(geocoding.router, tags=["geocoding"])
# W6-MIG2: /special-weeks API は廃止（special_weekly_pattern を patients に統合済）.
# 旧ルーターは削除し、`/api/v1/special-weeks*` は FastAPI の既定 404 で応答する。
# Wave 4-F: HTTP audit-log read API (admin only).
api_router.include_router(audit_logs.router, prefix="/audit-logs", tags=["audit-logs"])
# Wave 4-D: notifications inbox + admin-create (W6 will add producer side).
api_router.include_router(notifications.router, prefix="/notifications", tags=["notifications"])
# Wave 4-D: cross-staff shift-request status update (admin/manager only).
api_router.include_router(
    shift_requests.status_router, prefix="/shift-requests", tags=["shift-requests"]
)
# W2-BE5: pending_requests (手動申請 + 承認フロー).
api_router.include_router(
    pending_requests.router, prefix="/pending-requests", tags=["pending-requests"]
)
# W3-BE-FIX: POST /schedule/fix (週レイアウト → patients.weekly_pattern).
# W4-BE7 で /schedule/generate-week が同じ router に追加される予定。
# 同行 (accompaniment): 週リンク一覧/一括置換 + 既定 GET/PUT + course-guard/future.
# ルートは絶対パス (/accompaniments[-defaults]) のため prefix なしで登録する。
# 旧 /trainee-accompaniments 系は同 router 内の互換エイリアス (一般化 §3-8)。
api_router.include_router(accompaniments.router, tags=["accompaniments"])
# 特別訪問週間 (special visit week): 期間 + マーク (○ 追加枠 / 固定訪問の日単位退避).
# ルートは絶対パス (/special-visit-periods[...] / /special-visit-marks[...]) のため
# prefix なしで登録する (accompaniments と同方針)。
api_router.include_router(special_visits.router, tags=["special-visits"])
api_router.include_router(schedule.router, prefix="/schedule", tags=["schedule"])
# W41 v2.0: auto-schedule v2 (差分追加 / 全面最適化 / 個別採用 / 固定枠に戻す).
# v1 (``/schedule/auto-allocate`` 等) は schedule.router にそのまま残し、UI 完成後の
# 別 PR で削除する.
api_router.include_router(schedule_v2.router, prefix="/schedule", tags=["schedule-v2"])
# 実現性チェック (移動/重なり/バッファ/同住所ルール・read-only・2026-08-31)
api_router.include_router(feasibility.router, prefix="/schedule", tags=["schedule-v2"])
# Phase E (週空間 運転席) BE-1: 急休の代替候補 (/schedule/v2/substitute-candidates) と
# Phase 2-A: 「担当なし」への投入提案 (/schedule/v2/assign-candidates). 判定は同一エンジン。
api_router.include_router(substitute_candidates.router, prefix="/schedule", tags=["schedule-v2"])
# 前の週をコピーして週を作る (/schedule/v2/copy-week[/preview|/sources])
# docs/plans/copy-week-design-2026-09-30.md
api_router.include_router(copy_week.router, prefix="/schedule", tags=["schedule-v2"])
# この週を空にする / 元に戻す (/schedule/v2/weeks/{y}/{w}/clear[/undo]・青ピン廃止 BP-4)
api_router.include_router(week_clear.router, prefix="/schedule", tags=["schedule-v2"])
# Wave U-3: 操作ジャーナル undo/redo エンドポイント (/schedule/v2/op-log/*)
api_router.include_router(op_log.router, prefix="/schedule", tags=["op-log"])
# Phase G-21 T2: 同住所紐付け CRUD (blocked / required の link 行管理).
api_router.include_router(
    patient_same_address_links.router,
    prefix="/patient-same-address-links",
    tags=["patient-same-address-links"],
)
# Phase G-21 T2: 拠点 feature flag CRUD (canary 3 phase 制御).
api_router.include_router(
    office_feature_flags.router,
    prefix="/office-feature-flags",
    tags=["office-feature-flags"],
)
# コースの作業場 (template workspace・拠点 feature flag template_workspace・管理者のみ)
api_router.include_router(template_ws.router, prefix="/template-ws", tags=["template-ws"])
# Phase G-88 Step2: 自動最適化設定 (事業所単位の単一行) の取得 / 部分更新.
api_router.include_router(
    scheduling_settings.router,
    prefix="/scheduling-settings",
    tags=["scheduling-settings"],
)
# QR 訪問チェックイン Phase 4: しきい値設定 (全社一律・単一行) の取得 / 部分更新 +
# 距離系のみの public 取得 (モバイル到着プレビュー同期).
api_router.include_router(
    checkin_settings.router,
    prefix="/checkin-settings",
    tags=["checkin-settings"],
)
# 別の事業所へ提供する準備 #1: 事業所の情報 (QR カードの事業所名・電話・ロゴ) の取得 / 部分更新.
api_router.include_router(
    business_profile.router,
    prefix="/business-profile",
    tags=["business-profile"],
)
# 休みのカイポケとの照合と送信 (admin のみ・休み・勤務表の設計 §7-4-3・§7-4-4)。
# /leave/compare/* と /leave/outbound/* だけを持つ。/leave の他の API (leave.py) より先に登録する
# (後の /leave/{...} のような道に /leave/compare/latest などが取られないように)。
api_router.include_router(leave_kaipoke.router, prefix="/leave", tags=["leave-kaipoke"])
# Google ドライブの接続 (勤務表のスプレッドシート・admin のみ・休み・勤務表の設計 §7-3)
api_router.include_router(google_drive.router, prefix="/google-drive", tags=["google-drive"])
# 「休み・勤務表」の月の API (admin・summary だけ職員も・休み・勤務表の設計 §5・#8)
api_router.include_router(leave.router, prefix="/leave", tags=["leave"])
# 予定のお知らせ (SMS・admin のみ・拠点の旗 sms_notify・docs/plans/sms-notify-design-2026-11-16.md)
api_router.include_router(sms.router, prefix="/sms", tags=["sms"])
# らく助 専門エージェント向けの読み取り専用 API (admin のみ・docs/plans/agent-skills/api-additions-2026-10-12.md)
api_router.include_router(agent.router, prefix="/agent", tags=["agent"])
# らく助エージェントへの声の入力 (admin のみ・音声は保存しない・docs/plans/voice-input-and-karte-engine-research-2026-10-13.md)
api_router.include_router(agent_transcribe.router, prefix="/agent", tags=["agent"])

__all__ = ["api_router"]
