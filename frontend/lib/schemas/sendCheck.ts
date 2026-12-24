/**
 * カイポケへ送る前の確認 (送れない予定・確かめてほしいこと)。
 * 設計: docs/plans/kaipoke-send-required-fields-design-2026-12-24.md「API の取り決め」。
 * 判定と文は BE (`services/kaipoke/send_check.py`) が持ち、FE は表示だけ。
 * 旧 BE の応答では欠けるので、どの項目も既定に倒す。
 */
import { z } from 'zod';

export const sendCheckEntrySchema = z.object({
  code: z.string().catch(''),
  subject_type: z.enum(['staff', 'patient', 'office', 'visit']).catch('visit'),
  subject_id: z.string().nullable().catch(null),
  name: z.string().catch(''),
  /** 当てはまる送信の行の数。 */
  count: z.number().int().catch(0),
  /** 画面にそのまま出す日本語。 */
  message: z.string().catch(''),
});
export type SendCheckEntry = z.infer<typeof sendCheckEntrySchema>;

export const sendCheckSchema = z
  .object({
    /** 送らない (その予定だけ外して、残りは送る)。 */
    blocked: z.array(sendCheckEntrySchema).catch(() => []),
    /** 気をつける (送れるが、確かめてほしい)。 */
    notices: z.array(sendCheckEntrySchema).catch(() => []),
  })
  .catch(() => ({ blocked: [], notices: [] }));
export type SendCheck = z.infer<typeof sendCheckSchema>;
