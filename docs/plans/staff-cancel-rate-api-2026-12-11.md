# Cancel candidates / rates — API contract (stage 2, shared by backend and frontend)

All endpoints: admin only (`require_role("admin")`), under the existing dashboard router `/api/v1/dashboard`.
Dates ISO `YYYY-MM-DD`, times `HH:MM`, datetimes ISO with offset. Month `YYYY-MM` (JST month of visit_date).

## GET /api/v1/dashboard/cancel-candidates?month=YYYY-MM&only_undecided=false
Response:
```json
{
  "month": "2026-12",
  "undecided_count": 3,
  "items": [
    {
      "id": "uuid",
      "week_start": "2026-12-14",
      "visit_date": "2026-12-16",
      "start_time": "10:00",
      "end_time": "11:00",
      "patient": {"id": "uuid|null", "name": "姓 名"},
      "staff": [
        {"staff_id": "uuid|null", "name": "…", "role": "primary|secondary", "counted": true}
      ],
      "flags": ["hospital_or_pause", "two_staff", "ambiguous_pairing"],
      "state": "provisional|confirmed",
      "decision": null,
      "note": null,
      "decided_by_name": null,
      "decided_at": null
    }
  ]
}
```
- `decision`: `null` (未判定) | `"patient"` (キャンセル・患者様の都合) | `"office"` (キャンセル・事業所の都合) | `"not_cancel"` (キャンセルではない)
- Only candidates still open are listed (auto-resolved ones — actual found, 振替 — are not listed here).
- Trainee companions are never in `staff`.
- `state`: `provisional` = from QR/らく助 only (週の翌日); `confirmed` = checked against the monthly Kaipoke actual CSV.
- Sorted by visit_date, start_time.

## PUT /api/v1/dashboard/cancel-candidates/{id}
Body: `{"decision": "patient|office|not_cancel|null", "note": "string|null", "counted_staff_ids": ["uuid", ...]}`
- `counted_staff_ids` optional; when given, sets `counted` for the candidate's staff (others false). Only meaningful for two_staff.
- Records who/when; re-deciding allowed (history kept). Returns the updated item (same shape as above).
- 404 unknown id, 422 bad decision / staff id not on the candidate.

## GET /api/v1/dashboard/cancel-rates?month=YYYY-MM
```json
{
  "month": "2026-12",
  "undecided_count": 3,
  "weeks_covered": ["2026-12-14"],
  "staff": [
    {
      "staff_id": "uuid", "name": "…",
      "baseline_visits": 40,
      "patient_cancels": 2, "office_cancels": 1, "total_cancels": 3,
      "rate_patient": 0.05, "rate_office": 0.025, "rate_total": 0.075,
      "undecided": 1
    }
  ]
}
```
- Denominator: baseline visits in that month where the staff is primary or secondary (trainee companions excluded), only weeks that have a baseline (`weeks_covered`).
- Numerator: candidates with decision patient/office where that staff is `counted`.
- Rates are null when baseline_visits is 0. Sorted by rate_total desc, then name.

## GET /api/v1/dashboard/cancel-rates/{staff_id}?month=YYYY-MM
```json
{"staff_id": "uuid", "name": "…", "month": "2026-12",
 "patients": [{"patient_id": "uuid|null", "name": "…", "baseline_visits": 4, "patient_cancels": 1, "office_cancels": 0, "total_cancels": 1}]}
```
Sorted by total_cancels desc.

## POST /api/v1/dashboard/cancel-candidates/extract/run  (cron, admin token)
Optional query `week_start=YYYY-MM-DD`. Extracts/refreshes candidates for every baseline week that has ended (JST) and is not older than ~6 weeks, idempotent, preserving human decisions. Returns counts per week.

---

## Implementation notes (backend, stage 2 — 2026-12-11)

The shapes above are implemented exactly. Additions and clarifications (no field was removed or renamed):

- **Extra flag value `evidence_found`** (additive): when a human has already decided a candidate and a later
  extraction finds "went" evidence (actual CSV row, QR, completed visit, or a 振替), the candidate is **not**
  auto-resolved; it stays listed with `flags` containing `"evidence_found"` so the admin can re-check.
  Frontends should show unknown flags generically (or label this one: 「判定の後で実績が見つかりました」).
- `month` is optional on the GET endpoints; omitted = current JST month. Invalid format → 422.
- `PUT`: `decision` is required in the body (may be `null`). `note` omitted = keep current note; `note: null` = clear.
  `counted_staff_ids` omitted = keep current counted flags. `note` max 2000 chars.
  PUT on an auto-resolved candidate (not listed) → 404, same as unknown id.
- `undecided_count` = open candidates in that month with `decision = null` (all staff).
  Per-staff `undecided` = those open undecided candidates where that staff is `counted`.
- `staff[].name` / `patient.name` = current name in らく助; falls back to the name stored in the baseline
  (CSV-backfilled rows that did not match an id: `staff_id`/`patient.id` = null).
- `cancel-rates` lists every non-trainee staff that appears in that month's baseline visits (or on a counted
  candidate). Staff rows without an id (name-only CSV rows) are not listed. Rates are rounded to 4 decimals.
- `cancel-rates/{staff_id}`: 404 when the staff id is unknown. Ties on `total_cancels` are ordered by
  `baseline_visits` desc, then name.
- `weeks_covered` = baseline weeks (`week_start`) overlapping the month.
- `decided_at` is returned in JST (`+09:00`).
- Extraction run response: `{"weeks": [{"week_start", "baseline_visits", "candidates" (open), "transfers",
  "resolved" (actual found), "created" (new rows this run), "decided" (open and already decided)}]}`.
  With `week_start`: 422 when not a Monday, the week has not ended (JST), or no baseline exists for it.
  Without: every baseline week that has ended and starts within 6 weeks before the current week.
