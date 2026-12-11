"""SQLAlchemy ORM models.

Importing this package registers all tables on `Base.metadata` so that
Alembic autogenerate can see them.
"""

from app.models.acceptance_calendar import AcceptanceCalendar
from app.models.acceptance_calendar_week import AcceptanceCalendarWeek
from app.models.accompaniment import Accompaniment, AccompanimentDefault
from app.models.audit_log import AuditLog
from app.models.business_profile import BusinessProfile
from app.models.cancel_candidate import (
    CancelCandidate,
    CancelCandidateDecision,
    CancelCandidateStaff,
)
from app.models.checkin_settings import CheckinSettings
from app.models.city import City
from app.models.correction_sheet import CorrectionSheet, CorrectionSheetItem
from app.models.course import Course
from app.models.course_template import CourseTemplate
from app.models.geocoding_cache import GeocodingCache
from app.models.inbound_snapshot import InboundSnapshot
from app.models.kaipoke_actual_gap_choice import KaipokeActualGapChoice
from app.models.kaipoke_credential import KaipokeCredential
from app.models.kaipoke_csv_snapshot import KaipokeCsvSnapshot
from app.models.kaipoke_job import KaipokeJob, KaipokeJobItem
from app.models.kaipoke_month_send import KaipokeMonthSend
from app.models.kaipoke_source_snapshot import KaipokeSourceSnapshot
from app.models.kaipoke_sync import (
    KaipokeActualSent,
    KaipokeDailySyncItem,
    KaipokeDailySyncRun,
    KaipokeSyncBaseRow,
    KaipokeSyncEventBase,
    KaipokeSyncSetting,
)
from app.models.leave import (
    GoogleDriveConnection,
    KaipokeLeaveJudgement,
    KinmuSheet,
    LeaveCompareRun,
    LeaveMonth,
    OfficeClosedDay,
    StaffLeaveKaipoke,
)
from app.models.monthly_actual import MonthlyActualRow, MonthlyActualRun
from app.models.notification import Notification
from app.models.office import Office, OfficeCity
from app.models.office_area_prompt_dismissal import OfficeAreaPromptDismissal
from app.models.office_feature_flag import OfficeFeatureFlag
from app.models.patient import Patient, PatientAllowedOffice
from app.models.patient_contact import PatientContact
from app.models.patient_fixed_visit import PatientFixedVisit
from app.models.patient_ng_staff import PatientNgStaff
from app.models.patient_same_address_link import PatientSameAddressLink
from app.models.patient_task import (
    PatientTask,
    RecurringTaskExclusion,
    RecurringTaskRule,
    TaskItemType,
)
from app.models.pending_request import PendingRequest
from app.models.revoked_qr_token import RevokedQrToken
from app.models.schedule_op_log import ScheduleOpLog
from app.models.scheduling_settings import SchedulingSettings
from app.models.shift_request import ShiftRequest
from app.models.sms import (
    PatientNoticeEvent,
    PatientWeekNotice,
    SmsBatch,
    SmsMessage,
    SmsStatusEvent,
)
from app.models.special_visit import SpecialVisitMark, SpecialVisitPeriod
from app.models.special_week import SpecialWeek, SpecialWeekItem
from app.models.staff import (
    EventTemplate,
    Staff,
    StaffEvent,
    StaffSecondaryOffice,
    StaffShift,
    StaffShiftConfirmation,
    StaffWeeklyOverride,
)
from app.models.staff_event_kaipoke_delete import StaffEventKaipokeDelete
from app.models.suggestion_dismissal import SuggestionDismissal
from app.models.template_draft import TemplateDraft, TemplateDraftSlot, TemplateDraftStep
from app.models.user import User
from app.models.visit import Visit
from app.models.visit_checkin import VisitCheckin
from app.models.visit_photo import VisitPhoto
from app.models.visit_recording import VisitRecording
from app.models.visit_review import VisitReview
from app.models.visit_signature import VisitSignature
from app.models.visit_staff_assignment import VisitStaffAssignment
from app.models.visit_time_adjustment import VisitTimeAdjustment
from app.models.week_baseline import WeekBaseline, WeekBaselineVisit

__all__ = [
    "AcceptanceCalendar",
    "AcceptanceCalendarWeek",
    "Accompaniment",
    "AccompanimentDefault",
    "AuditLog",
    "BusinessProfile",
    "CheckinSettings",
    "CancelCandidate",
    "CancelCandidateDecision",
    "CancelCandidateStaff",
    "City",
    "CorrectionSheet",
    "CorrectionSheetItem",
    "KaipokeActualGapChoice",
    "KaipokeCredential",
    "KaipokeCsvSnapshot",
    "Course",
    "CourseTemplate",
    "EventTemplate",
    "GeocodingCache",
    "InboundSnapshot",
    "KaipokeJob",
    "KaipokeJobItem",
    "KaipokeMonthSend",
    "KaipokeSourceSnapshot",
    "KaipokeActualSent",
    "KaipokeDailySyncItem",
    "KaipokeDailySyncRun",
    "KaipokeSyncBaseRow",
    "KaipokeSyncEventBase",
    "KaipokeSyncSetting",
    "GoogleDriveConnection",
    "KaipokeLeaveJudgement",
    "KinmuSheet",
    "LeaveCompareRun",
    "LeaveMonth",
    "OfficeClosedDay",
    "StaffLeaveKaipoke",
    "MonthlyActualRow",
    "MonthlyActualRun",
    "Notification",
    "Office",
    "OfficeAreaPromptDismissal",
    "OfficeCity",
    "OfficeFeatureFlag",
    "Patient",
    "PatientAllowedOffice",
    "PatientContact",
    "PatientFixedVisit",
    "PatientNgStaff",
    "PatientSameAddressLink",
    "PatientTask",
    "RecurringTaskExclusion",
    "RecurringTaskRule",
    "TaskItemType",
    "PendingRequest",
    "RevokedQrToken",
    "ScheduleOpLog",
    "SchedulingSettings",
    "ShiftRequest",
    "SpecialVisitMark",
    "SpecialVisitPeriod",
    "SpecialWeek",
    "SpecialWeekItem",
    "SmsBatch",
    "SmsMessage",
    "SmsStatusEvent",
    "PatientWeekNotice",
    "PatientNoticeEvent",
    "TemplateDraft",
    "TemplateDraftSlot",
    "TemplateDraftStep",
    "SuggestionDismissal",
    "Staff",
    "StaffEvent",
    "StaffEventKaipokeDelete",
    "StaffShiftConfirmation",
    "StaffSecondaryOffice",
    "StaffShift",
    "StaffWeeklyOverride",
    "User",
    "Visit",
    "VisitCheckin",
    "VisitPhoto",
    "VisitRecording",
    "VisitReview",
    "VisitSignature",
    "VisitStaffAssignment",
    "VisitTimeAdjustment",
    "WeekBaseline",
    "WeekBaselineVisit",
]
