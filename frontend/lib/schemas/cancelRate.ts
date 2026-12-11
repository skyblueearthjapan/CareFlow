/**
 * キャンセル見込みと職員ごとのキャンセル率 (管理者だけ) の zod スキーマ。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4・§5。
 *   GET /api/v1/dashboard/cancel-candidates?month=YYYY-MM&only_undecided=
 *   PUT /api/v1/dashboard/cancel-candidates/{id}
 *   GET /api/v1/dashboard/cancel-rates?month=YYYY-MM
 *   GET /api/v1/dashboard/cancel-rates/{staff_id}?month=YYYY-MM
 *
 * 印 (flags) は知らない値が増えても読めるよう文字列のまま受け、画面で知っているものだけ出す。
 * 今の値: hospital_or_pause / two_staff / ambiguous_pairing / evidence_found (判定の後に記録が見つかった)。
 */
import { z } from 'zod';

export const CANCEL_DECISIONS = ['patient', 'office', 'not_cancel'] as const;
export const cancelDecisionSchema = z.enum(CANCEL_DECISIONS);

export const cancelCandidateStaffSchema = z.object({
  staff_id: z.string().nullable(),
  name: z.string(),
  role: z.string(),
  counted: z.boolean(),
});

export const cancelCandidateSchema = z.object({
  id: z.string(),
  week_start: z.string(),
  visit_date: z.string(),
  start_time: z.string(),
  end_time: z.string(),
  patient: z.object({ id: z.string().nullable(), name: z.string() }),
  staff: z.array(cancelCandidateStaffSchema),
  flags: z.array(z.string()),
  state: z.enum(['provisional', 'confirmed']),
  decision: cancelDecisionSchema.nullable(),
  note: z.string().nullable(),
  decided_by_name: z.string().nullable(),
  decided_at: z.string().nullable(),
});

export const cancelCandidatesResponseSchema = z.object({
  month: z.string(),
  undecided_count: z.number(),
  items: z.array(cancelCandidateSchema),
});

export const cancelRateRowSchema = z.object({
  staff_id: z.string(),
  name: z.string(),
  baseline_visits: z.number(),
  patient_cancels: z.number(),
  office_cancels: z.number(),
  total_cancels: z.number(),
  rate_patient: z.number().nullable(),
  rate_office: z.number().nullable(),
  rate_total: z.number().nullable(),
  undecided: z.number(),
});

export const cancelRatesResponseSchema = z.object({
  month: z.string(),
  undecided_count: z.number(),
  weeks_covered: z.array(z.string()),
  /** まだ数えていない週 (週が終わっていない／まだ抜き出していない)。後から足した欄なので、無くても読む。 */
  weeks_pending: z.array(z.string()).default([]),
  staff: z.array(cancelRateRowSchema),
});

export const cancelRateDetailSchema = z.object({
  staff_id: z.string(),
  name: z.string(),
  month: z.string(),
  patients: z.array(
    z.object({
      patient_id: z.string().nullable(),
      name: z.string(),
      baseline_visits: z.number(),
      patient_cancels: z.number(),
      office_cancels: z.number(),
      total_cancels: z.number(),
    }),
  ),
});

export type CancelDecision = z.infer<typeof cancelDecisionSchema>;
export type CancelCandidate = z.infer<typeof cancelCandidateSchema>;
export type CancelCandidatesResponse = z.infer<typeof cancelCandidatesResponseSchema>;
export type CancelRateRow = z.infer<typeof cancelRateRowSchema>;
export type CancelRatesResponse = z.infer<typeof cancelRatesResponseSchema>;
export type CancelRateDetail = z.infer<typeof cancelRateDetailSchema>;

/** PUT の本文。counted_staff_ids は 2 名訪問のときだけ送る。 */
export interface CancelDecisionInput {
  decision: CancelDecision | null;
  note: string | null;
  counted_staff_ids?: string[];
}
