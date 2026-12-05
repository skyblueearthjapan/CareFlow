/**
 * StaffWeekBoard — 週ビュー「スタッフ別」(案B・PO要望 2026-07-26) の描画契約。
 *
 * ① 行 = スタッフ (拠点→名前順)・セルにコース見出し + 訪問明細 (時刻+患者名) 常時表示
 * ② イベント (緑) と 📝ゼロ長メモがセルに出る
 * ③ 担当スタッフの居ないコースの訪問は「（担当なし）」行に出る (隠さない)
 * ④ 新人スタッフには ⚠新人 表示
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';

import { StaffWeekBoard } from '../StaffWeekBoard';
import { COURSE_DND_MIME, VISIT_DND_MIME } from '../courseDnd';
import type { WeekOverviewVisit } from '../CourseWeekOverview';
import type { WeekOverrideRead } from '@/lib/queries/staff-overrides';
import type { CourseTemplateRead } from '@/lib/schemas/v2/course_template';
import type { StaffRead } from '@/lib/schemas/staff';
import type { EventRead } from '@/lib/schemas/staff-events';
import type { CockpitEventRead } from '@/lib/schemas/v2/cockpit';

const WEEK_START = new Date(2026, 6, 20); // 2026-07-20 (月)

const OFFICE_ID = '00000000-0000-4000-8000-00000000000f';
const TPL_A = '00000000-0000-4000-8000-0000000000aa';
const TPL_B = '00000000-0000-4000-8000-0000000000bb';
const STAFF_1 = '00000000-0000-4000-8000-000000000001';
const STAFF_2 = '00000000-0000-4000-8000-000000000002';

const templates = [
  { id: TPL_A, office_id: OFFICE_ID, label: 'A' },
  { id: TPL_B, office_id: OFFICE_ID, label: 'B' },
] as unknown as CourseTemplateRead[];

const staffMap = new Map<string, StaffRead>([
  [
    STAFF_1,
    {
      id: STAFF_1,
      name: '職員D　秋子',
      primary_office_id: OFFICE_ID,
      is_trainee: false,
      status: 'active',
    } as unknown as StaffRead,
  ],
  [
    STAFF_2,
    {
      id: STAFF_2,
      name: '職員B　桂子',
      primary_office_id: OFFICE_ID,
      is_trainee: true,
      status: 'active',
    } as unknown as StaffRead,
  ],
]);

function visit(partial: Partial<WeekOverviewVisit> & { id: string }): WeekOverviewVisit {
  return {
    patient_id: 'p-' + partial.id,
    patient_name: '患者',
    weekday: 0,
    course_template_id: TPL_A,
    start_time: '10:00',
    end_time: '10:35',
    ...partial,
  } as WeekOverviewVisit;
}

const visits: WeekOverviewVisit[] = [
  visit({ id: 'v1', patient_name: '利用者AG　冬子', weekday: 0, start_time: '09:00' }),
  visit({ id: 'v2', patient_name: '利用者AF　春菜', weekday: 0, start_time: '10:30' }),
  // 火曜はコースBを職員B(新人)が担当
  visit({ id: 'v3', patient_name: '小川　文代', weekday: 1, course_template_id: TPL_B }),
  // 水曜のコースBは担当なし
  visit({ id: 'v4', patient_name: '担当無　太郎', weekday: 2, course_template_id: TPL_B }),
];

const assigned = new Map<string, string>([
  [`${TPL_A}:0`, STAFF_1],
  [`${TPL_B}:1`, STAFF_2],
  // `${TPL_B}:2` は未割当
]);

const events = new Map<string, EventRead[]>([
  [
    STAFF_1,
    [
      {
        id: '00000000-0000-4000-8000-00000000e001',
        date: '2026-07-21',
        title: '休み',
        start_time: '09:00',
        end_time: '18:00',
        type: 'イベント',
        note: null,
      } as EventRead,
      {
        id: '00000000-0000-4000-8000-00000000e002',
        date: '2026-07-25',
        title: '清水様：歯科薬お渡し',
        start_time: '00:00',
        end_time: '00:00',
        type: 'イベント',
        note: null,
      } as EventRead,
    ],
  ],
]);

function renderBoard() {
  return render(
    <StaffWeekBoard
      templates={templates}
      officeNameById={new Map([[OFFICE_ID, '稲毛']])}
      visits={visits}
      assignedStaffByTemplateWeekday={assigned}
      staffMap={staffMap}
      staffEventsByStaff={events}
      weekStart={WEEK_START}
      onPatientClick={vi.fn()}
    />,
  );
}

describe('StaffWeekBoard', () => {
  it('① スタッフ行にコース見出しと訪問明細 (時刻+患者名) が常時表示される', () => {
    renderBoard();
    const row = screen.getByTestId(`staff-week-row-${STAFF_1}`);
    expect(within(row).getByText(/秋子/)).toBeInTheDocument();
    const monCell = screen.getByTestId(`staff-week-cell-${STAFF_1}-0`);
    expect(within(monCell).getByText('稲毛 A')).toBeInTheDocument();
    expect(within(monCell).getByText(/冬子/)).toBeInTheDocument();
    expect(within(monCell).getByText(/09:00〜10:35/)).toBeInTheDocument();
    // 列ヘッダに日付
    expect(screen.getByText('7/20（月）')).toBeInTheDocument();
  });

  it('② イベント (緑) と 📝メモがセルに出る', () => {
    renderBoard();
    const tueCell = screen.getByTestId(`staff-week-cell-${STAFF_1}-1`);
    expect(within(tueCell).getByText(/09:00〜18:00 休み/)).toBeInTheDocument();
    const satCell = screen.getByTestId(`staff-week-cell-${STAFF_1}-5`);
    expect(within(satCell).getByText(/📝 清水様：歯科薬お渡し/)).toBeInTheDocument();
  });

  it('③ 担当なしの訪問は「（担当なし）」行に出る', () => {
    renderBoard();
    const row = screen.getByTestId('staff-week-row-__unassigned__');
    expect(within(row).getByText('（担当なし）')).toBeInTheDocument();
    expect(within(row).getByText(/担当無/)).toBeInTheDocument();
  });

  it('④ 新人スタッフに ⚠新人 表示', () => {
    renderBoard();
    const row = screen.getByTestId(`staff-week-row-${STAFF_2}`);
    expect(within(row).getByText(/⚠新人/)).toBeInTheDocument();
    expect(within(row).getByText(/文代/)).toBeInTheDocument();
  });

  // ─── 職員スケジュールタブ昇格 (2026-08-20・kaipoke-event-two-way-design.md §6-c) ──

  it('⑤ onAddEvent 指定時: セルの＋クリックで (staffId, date) が飛ぶ・担当なし行には出ない', () => {
    const onAddEvent = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={events}
        weekStart={WEEK_START}
        onAddEvent={onAddEvent}
      />,
    );
    screen.getByTestId(`staff-week-add-${STAFF_1}-2`).click();
    expect(onAddEvent).toHaveBeenCalledTimes(1);
    const [staffId, date] = onAddEvent.mock.calls[0]!;
    expect(staffId).toBe(STAFF_1);
    expect((date as Date).getDate()).toBe(22); // 2026-07-20(月) + 2 = 水曜
    // 担当なし行には＋を出さない (イベントはスタッフ紐付きが正典)
    expect(screen.queryByTestId('staff-week-add-__unassigned__-0')).not.toBeInTheDocument();
  });

  it('⑥ onEventClick 指定時: イベント帯クリックで (event, staffId) が飛ぶ', () => {
    const onEventClick = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={events}
        weekStart={WEEK_START}
        onEventClick={onEventClick}
      />,
    );
    screen.getByTestId('staff-week-event-00000000-0000-4000-8000-00000000e001').click();
    expect(onEventClick).toHaveBeenCalledTimes(1);
    expect(onEventClick.mock.calls[0]![0].id).toBe('00000000-0000-4000-8000-00000000e001');
    expect(onEventClick.mock.calls[0]![1]).toBe(STAFF_1);
  });

  it('⑦ showAllStaff: 訪問もイベントも無い在籍スタッフの行も出る', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[]}
        assignedStaffByTemplateWeekday={new Map()}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        showAllStaff
      />,
    );
    expect(screen.getByTestId(`staff-week-row-${STAFF_1}`)).toBeInTheDocument();
    expect(screen.getByTestId(`staff-week-row-${STAFF_2}`)).toBeInTheDocument();
    expect(screen.queryByTestId('staff-week-empty')).not.toBeInTheDocument();
  });

  // ─── 週空間 A1 (weekly-space-design.md §4): コース貼り付け DnD + 休み表示 ──

  const COURSE_ID = '00000000-0000-4000-8000-00000000c001';

  const makeDataTransfer = (payload: object | null, mime: string = COURSE_DND_MIME) => ({
    types: payload ? [mime] : [],
    getData: (t: string) => (payload && t === mime ? JSON.stringify(payload) : ''),
    setData: vi.fn(),
    dropEffect: '',
    effectAllowed: '',
  });

  it('⑧ offByStaffWeekday: 休みバッジがセルに出る', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        offByStaffWeekday={
          new Map([
            [
              `${STAFF_1}:0`,
              {
                id: 'o1',
                staff_id: STAFF_1,
                date: '2026-07-20',
                weekday: 0,
                type: '休み',
                start_time: null,
                end_time: null,
                note: '私用',
              } as WeekOverrideRead,
            ],
          ])
        }
      />,
    );
    const badge = screen.getByTestId(`staff-week-off-${STAFF_1}-0`);
    expect(badge).toHaveTextContent('休み');
    // 他セルには出ない
    expect(screen.queryByTestId(`staff-week-off-${STAFF_1}-1`)).not.toBeInTheDocument();
  });

  it('⑨ onCourseDrop: セルへのドロップで (courseId, staffId, weekday) が飛ぶ', () => {
    const onCourseDrop = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onCourseDrop={onCourseDrop}
      />,
    );
    const cell = screen.getByTestId(`staff-week-cell-${STAFF_1}-0`);
    fireEvent.drop(cell, {
      dataTransfer: makeDataTransfer({ courseId: COURSE_ID, weekday: 0 }),
    });
    expect(onCourseDrop).toHaveBeenCalledWith(COURSE_ID, STAFF_1, 0);
    // 担当なし行はドロップ先にならない
    onCourseDrop.mockClear();
    const unassignedCell = screen.getByTestId('staff-week-cell-__unassigned__-2');
    fireEvent.drop(unassignedCell, {
      dataTransfer: makeDataTransfer({ courseId: COURSE_ID, weekday: 2 }),
    });
    expect(onCourseDrop).not.toHaveBeenCalled();
  });

  it('⑩ courseIdByTemplateWeekday: コース帯チップがドラッグ可能になり payload を積む', () => {
    const onCourseDrop = vi.fn();
    const onCourseDragChange = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onCourseDrop={onCourseDrop}
        onCourseDragChange={onCourseDragChange}
        courseIdByTemplateWeekday={new Map([[`${TPL_A}:0`, COURSE_ID]])}
      />,
    );
    const chip = screen.getByTestId(`staff-week-course-chip-${TPL_A}-0`);
    expect(chip).toHaveAttribute('draggable', 'true');
    const dt = makeDataTransfer(null);
    fireEvent.dragStart(chip, { dataTransfer: dt });
    expect(dt.setData).toHaveBeenCalledWith(
      COURSE_DND_MIME,
      JSON.stringify({ courseId: COURSE_ID, weekday: 0, fromStaffId: STAFF_1 }),
    );
    expect(onCourseDragChange).toHaveBeenCalledWith({
      courseId: COURSE_ID,
      weekday: 0,
      fromStaffId: STAFF_1,
    });
    // course_id が引けないチップ (火曜B) はドラッグ不可のまま
    const tueChip = screen.getByTestId(`staff-week-course-chip-${TPL_B}-1`);
    expect(tueChip).toHaveAttribute('draggable', 'false');
  });

  it('⑪ onCourseUnassign: コース帯の×クリックで courseId が飛ぶ・担当なし行には出ない', () => {
    const onCourseUnassign = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onCourseDrop={vi.fn()}
        onCourseUnassign={onCourseUnassign}
        courseIdByTemplateWeekday={
          new Map([
            [`${TPL_A}:0`, COURSE_ID],
            // 水曜B (担当なし行) にも course_id はあるが×は出ない
            [`${TPL_B}:2`, '00000000-0000-4000-8000-00000000c002'],
          ])
        }
      />,
    );
    screen.getByTestId(`staff-week-course-unassign-${TPL_A}-0`).click();
    expect(onCourseUnassign).toHaveBeenCalledWith({
      courseId: COURSE_ID,
      staffId: STAFF_1,
      weekday: 0,
      visitIds: ['v1', 'v2'],
    });
    // 担当なし行 (未割当) には解除ボタンを出さない
    expect(screen.queryByTestId(`staff-week-course-unassign-${TPL_B}-2`)).not.toBeInTheDocument();
  });

  it('⑫ activeCourseDrag: 掴んでいるコースのチップが半透明になる', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onCourseDrop={vi.fn()}
        courseIdByTemplateWeekday={new Map([[`${TPL_A}:0`, COURSE_ID]])}
        activeCourseDrag={{ courseId: COURSE_ID, weekday: 0 }}
      />,
    );
    expect(screen.getByTestId(`staff-week-course-chip-${TPL_A}-0`).className).toContain(
      'opacity-40',
    );
  });

  // ─── 週空間 A2: 患者個別の貼り替え (訪問行の DnD) ──

  it('⑬ onVisitDrop: 訪問行がドラッグ可能になり payload を積む', () => {
    const onVisitDrop = vi.fn();
    const onCourseDragChange = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onVisitDrop={onVisitDrop}
        onCourseDragChange={onCourseDragChange}
      />,
    );
    const row = screen.getByTestId('staff-week-visit-v1');
    expect(row).toHaveAttribute('draggable', 'true');
    const dt = makeDataTransfer(null);
    fireEvent.dragStart(row, { dataTransfer: dt });
    expect(dt.setData).toHaveBeenCalledWith(
      VISIT_DND_MIME,
      JSON.stringify({ visitId: 'v1', weekday: 0 }),
    );
    expect(onCourseDragChange).toHaveBeenCalledWith({ visitId: 'v1', weekday: 0 });
  });

  it('⑭ onVisitDrop: 訪問 payload のセルドロップで (visitId, staffId, weekday) が飛ぶ', () => {
    const onVisitDrop = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onVisitDrop={onVisitDrop}
      />,
    );
    const cell = screen.getByTestId(`staff-week-cell-${STAFF_2}-0`);
    fireEvent.drop(cell, {
      dataTransfer: makeDataTransfer({ visitId: 'v1', weekday: 0 }, VISIT_DND_MIME),
    });
    expect(onVisitDrop).toHaveBeenCalledWith('v1', STAFF_2, 0);
  });

  // ─── パレット撤去 (PO判断 2026-08-21): （担当なし）行が置き場+戻し先 ──

  it('⑮ alwaysShowUnassignedRow: 未割当ゼロでも（担当なし）行が出る + 戻し先ヒント表示', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          // 全訪問が担当あり = 従来なら（担当なし）行は出ない構成
          visit({ id: 'v1', weekday: 0 }),
        ]}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        onCourseUnassignDrop={vi.fn()}
      />,
    );
    const row = screen.getByTestId('staff-week-row-__unassigned__');
    expect(within(row).getByText('（担当なし）')).toBeInTheDocument();
    expect(within(row).getByText(/ここへドラッグで担当解除/)).toBeInTheDocument();
  });

  it('⑯ （担当なし）行へのドロップ: コース帯→onCourseUnassignDrop / 訪問→onVisitUnassignDrop', () => {
    const onCourseUnassignDrop = vi.fn();
    const onVisitUnassignDrop = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        onCourseUnassignDrop={onCourseUnassignDrop}
        onVisitUnassignDrop={onVisitUnassignDrop}
      />,
    );
    const cell = screen.getByTestId('staff-week-cell-__unassigned__-0');
    fireEvent.drop(cell, {
      dataTransfer: makeDataTransfer({
        courseId: COURSE_ID,
        weekday: 0,
        fromStaffId: STAFF_1,
      }),
    });
    expect(onCourseUnassignDrop).toHaveBeenCalledWith(COURSE_ID, STAFF_1);
    fireEvent.drop(cell, {
      dataTransfer: makeDataTransfer({ visitId: 'v1', weekday: 0 }, VISIT_DND_MIME),
    });
    expect(onVisitUnassignDrop).toHaveBeenCalledWith('v1');
  });

  // ─── 週空間 Phase E (運転席) ────────────────────────────────────────────

  it('⑰ showCancelled=true: status=cancelled の訪問は打消線 +「取消」バッジ・ドラッグ不可', () => {
    render(
      <StaffWeekBoard
        showCancelled
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          { ...visit({ id: 'v1', patient_name: '利用者AG　冬子' }), status: 'cancelled' },
          visit({ id: 'v2', patient_name: '利用者AF　春菜', start_time: '10:30' }),
        ]}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onVisitDrop={vi.fn()}
      />,
    );
    const cancelled = screen.getByTestId('staff-week-visit-v1');
    expect(cancelled.className).toContain('line-through');
    expect(within(cancelled).getByTestId('staff-week-visit-cancelled-v1')).toHaveTextContent(
      '取消',
    );
    expect(cancelled).not.toHaveAttribute('draggable', 'true');
    // 取消していない訪問は従来どおり掴める。
    expect(screen.getByTestId('staff-week-visit-v2')).toHaveAttribute('draggable', 'true');
  });

  it('⑰-b 既定 (showCancelled 未指定) では取消済みの訪問を盤面に出さない (PO 判断 2026-10-04)', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          {
            ...visit({ id: 'v1', patient_name: '利用者AG　冬子', source: 'manual_cancel' }),
            status: 'cancelled',
          },
          // 取込の削除など source を問わず取消は隠す。
          {
            ...visit({ id: 'v3', patient_name: '浜野　一郎', start_time: '13:00' }),
            status: 'cancelled',
          },
          visit({ id: 'v2', patient_name: '利用者AF　春菜', start_time: '10:30' }),
        ]}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onVisitDrop={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('staff-week-visit-v1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('staff-week-visit-v3')).not.toBeInTheDocument();
    expect(screen.queryByText(/職員F/)).not.toBeInTheDocument();
    // 取消していない訪問はそのまま出る。
    expect(screen.getByTestId('staff-week-visit-v2')).toHaveAttribute('draggable', 'true');
  });

  it('⑱ cancelled_at のイベント (固定帯の今週除外) は打消線 +「今週除外」', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={
          new Map([
            [
              STAFF_1,
              [
                {
                  id: '00000000-0000-4000-8000-00000000e003',
                  date: '2026-07-20',
                  title: '朝会',
                  start_time: '09:00',
                  end_time: '09:15',
                  type: 'イベント',
                  note: null,
                  source: 'fixed',
                  cancelled_at: '2026-07-19T00:00:00Z',
                } as unknown as CockpitEventRead,
              ],
            ],
          ])
        }
        weekStart={WEEK_START}
      />,
    );
    const chip = screen.getByTestId('staff-week-event-00000000-0000-4000-8000-00000000e003');
    expect(chip).toHaveTextContent('今週除外');
    expect(chip.style.textDecoration).toBe('line-through');
  });

  it('⑲ 訪問マーカー (kind=visit) は before=今ここ / after=こう変わる の 2 枚で描く', () => {
    const marker = {
      kind: 'visit' as const,
      action: 'update' as const,
      externalId: 'diff-1',
      title: '利用者AG　冬子',
      patient_name: '利用者AG　冬子',
      start: '11:00',
      end: '11:30',
      beforeStart: '09:00',
      beforeEnd: '09:35',
      before: {
        staff_id: STAFF_1,
        date: '2026-07-20',
        start: '09:00',
        end: '09:35',
        course_label: '身体1',
      },
      after: {
        staff_id: STAFF_1,
        date: '2026-07-20',
        start: '11:00',
        end: '11:30',
        course_label: '身体1',
      },
    };
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        reconcileMarkersByCell={new Map([[`${STAFF_1}:0`, [marker]]])}
      />,
    );
    const before = screen.getByTestId('reconcile-ghost-diff-1-before');
    const after = screen.getByTestId('reconcile-ghost-diff-1-after');
    expect(before).toHaveTextContent('今ここ');
    expect(before).toHaveTextContent('09:00〜09:35');
    expect(after).toHaveTextContent('こう変わる');
    expect(after).toHaveTextContent('11:00〜11:30');
    expect(after).toHaveTextContent('身体1');
  });

  it('⑲b renderVisitMenu 指定時、訪問行はボタン相当 (role/tabIndex) + ●未送信ドット', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        renderVisitMenu={(_v, _wd, trigger) => trigger}
        unsentVisitIds={new Set(['v1'])}
      />,
    );
    const row = screen.getByTestId('staff-week-visit-v1');
    expect(row).toHaveAttribute('role', 'button');
    expect(row).toHaveAttribute('tabindex', '0');
    expect(screen.getByTestId('staff-week-visit-unsent-v1')).toBeInTheDocument();
    // 未送信でない訪問にはドットを出さない。
    expect(screen.queryByTestId('staff-week-visit-unsent-v2')).not.toBeInTheDocument();
  });

  it('⑳ セルアクション: 🛌休みにする / ＋訪問 / ＋イベント が (staffId, weekday) を返す', () => {
    const onMarkOff = vi.fn();
    const onAddVisit = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        onMarkOff={onMarkOff}
        onAddVisit={onAddVisit}
      />,
    );
    fireEvent.click(screen.getByTestId(`staff-week-off-action-${STAFF_1}-0`));
    expect(onMarkOff).toHaveBeenCalledWith(STAFF_1, 0);
    fireEvent.click(screen.getByTestId(`staff-week-add-visit-${STAFF_1}-3`));
    expect(onAddVisit).toHaveBeenCalledWith(STAFF_1, 3);
    // 「（担当なし）」行に 🛌休み は出さない (人ではないので意味が無い)。
    expect(screen.queryByTestId('staff-week-off-action-__unassigned__-0')).not.toBeInTheDocument();
  });

  it('⑳-b 「（担当なし）」行は ＋訪問 だけ出し、staffId は null で飛ぶ', () => {
    // add-visit-anywhere-design.md §1 欠陥 4 / §3-4 D:
    // 担当なし行にも今週だけの訪問を足せる。ただし 🛌休み / ＋イベントは出さない。
    const onAddVisit = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        onMarkOff={vi.fn()}
        onAddEvent={vi.fn()}
        onAddVisit={onAddVisit}
      />,
    );
    expect(screen.getByTestId('staff-week-add-visit-__unassigned__-2')).toBeInTheDocument();
    expect(screen.queryByTestId('staff-week-off-action-__unassigned__-2')).not.toBeInTheDocument();
    expect(screen.queryByTestId('staff-week-add-__unassigned__-2')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('staff-week-add-visit-__unassigned__-2'));
    expect(onAddVisit).toHaveBeenCalledWith(null, 2);
  });

  it('⑳-c onAddVisit 未指定なら「（担当なし）」行にセルアクションを出さない', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        onMarkOff={vi.fn()}
        onAddEvent={vi.fn()}
      />,
    );
    expect(
      screen.queryByTestId('staff-week-cell-actions-__unassigned__-2'),
    ).not.toBeInTheDocument();
  });

  it('⑳-d todayIso を渡すと当日以前のセルにはアクションを出さない', () => {
    // WEEK_START = 2026-07-20(月)。水 (7/22) を「今日」にすると 月〜水は出ない。
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        todayIso="2026-07-22"
        onMarkOff={vi.fn()}
        onAddVisit={vi.fn()}
      />,
    );
    expect(screen.queryByTestId(`staff-week-add-visit-${STAFF_1}-0`)).not.toBeInTheDocument();
    expect(screen.queryByTestId(`staff-week-add-visit-${STAFF_1}-2`)).not.toBeInTheDocument();
    expect(screen.getByTestId(`staff-week-add-visit-${STAFF_1}-3`)).toBeInTheDocument();
    expect(screen.queryByTestId('staff-week-add-visit-__unassigned__-2')).not.toBeInTheDocument();
    expect(screen.getByTestId('staff-week-add-visit-__unassigned__-3')).toBeInTheDocument();
  });

  // ─── 「担当なし」からの投入提案 (Phase 2-B・unassigned-suggestions-design.md) ──

  const COURSE_B_WED = '00000000-0000-4000-8000-0000000000c2';

  function renderSuggest(
    badges: Map<string, { ok: number } | 'calc'>,
    extra: Partial<React.ComponentProps<typeof StaffWeekBoard>> = {},
  ) {
    const onSuggestCourse = vi.fn();
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        alwaysShowUnassignedRow
        courseIdByTemplateWeekday={new Map([[`${TPL_B}:2`, COURSE_B_WED]])}
        suggestionBadges={badges}
        onSuggestCourse={onSuggestCourse}
        {...extra}
      />,
    );
    return onSuggestCourse;
  }

  it('㉑ 未計算のコース帯は「提案を見る」・クリックで (courseId, weekday) が飛ぶ', () => {
    const onSuggestCourse = renderSuggest(new Map());
    const badge = screen.getByTestId(`staff-week-suggest-${TPL_B}-2`);
    expect(badge).toHaveTextContent('提案を見る');
    fireEvent.click(badge);
    expect(onSuggestCourse).toHaveBeenCalledTimes(1);
    expect(onSuggestCourse.mock.calls[0]?.slice(0, 2)).toEqual([COURSE_B_WED, 2]);
    // 第 3 引数はアンカー要素 (ポップオーバーの位置合わせ)。
    expect(onSuggestCourse.mock.calls[0]?.[2]).toBe(badge);
  });

  it('㉒ バッジは ◎N名 / ◎0名（1件ずつ） / 確認中… を出し分ける', () => {
    renderSuggest(new Map([[`${TPL_B}:2`, { ok: 2 }]]));
    expect(screen.getByTestId(`staff-week-suggest-${TPL_B}-2`)).toHaveTextContent('◎ 2名 引受可');
    cleanup();

    renderSuggest(new Map([[`${TPL_B}:2`, { ok: 0 }]]));
    expect(screen.getByTestId(`staff-week-suggest-${TPL_B}-2`)).toHaveTextContent(
      '◎ 0名（1件ずつ）',
    );
    cleanup();

    renderSuggest(new Map([[`${TPL_B}:2`, 'calc']]));
    const calc = screen.getByTestId(`staff-week-suggest-${TPL_B}-2`);
    expect(calc).toHaveTextContent('確認中…');
    expect(calc).toBeDisabled();
  });

  it('㉓ 担当ありの行にはバッジを出さない (提案は「担当なし」専用)', () => {
    renderSuggest(new Map(), {
      courseIdByTemplateWeekday: new Map([
        [`${TPL_B}:2`, COURSE_B_WED],
        [`${TPL_A}:0`, '00000000-0000-4000-8000-0000000000c1'],
      ]),
    });
    expect(screen.getByTestId(`staff-week-suggest-${TPL_B}-2`)).toBeInTheDocument();
    expect(screen.queryByTestId(`staff-week-suggest-${TPL_A}-0`)).not.toBeInTheDocument();
  });

  it('㉔ 2-D: highlightStaffId の行だけ印が付く', () => {
    renderSuggest(new Map(), { highlightStaffId: STAFF_2 });
    expect(screen.getByTestId(`staff-week-row-${STAFF_2}`)).toHaveAttribute(
      'data-highlight',
      'true',
    );
    expect(screen.getByTestId(`staff-week-row-${STAFF_1}`)).not.toHaveAttribute('data-highlight');
  });

  it('セル内のコース塊は「最も早い訪問の開始時刻」順に並ぶ (PO 要望 2026-09-01)', () => {
    // 同じスタッフ・同じ日に A(14:00) と B(09:00) → ラベル順なら A が先だが
    // 時間順で B が先に描画される。
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          visit({ id: 'ta1', patient_name: '午後　花子', weekday: 0, start_time: '14:00' }),
          visit({
            id: 'tb1',
            patient_name: '朝一　太郎',
            weekday: 0,
            start_time: '09:00',
            course_template_id: TPL_B,
          }),
        ]}
        assignedStaffByTemplateWeekday={
          new Map([
            [`${TPL_A}:0`, STAFF_1],
            [`${TPL_B}:0`, STAFF_1],
          ])
        }
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onPatientClick={vi.fn()}
      />,
    );
    const chipB = screen.getByTestId(`staff-week-course-chip-${TPL_B}-0`);
    const chipA = screen.getByTestId(`staff-week-course-chip-${TPL_A}-0`);
    // B が A より前 (DOM 順)
    expect(chipB.compareDocumentPosition(chipA) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

// ─── 非稼働患者 (患者ステータス連動 Phase 3・design 2026-09-09 §3-4) ─────────

describe('StaffWeekBoard — 非稼働患者', () => {
  function renderWith(vs: WeekOverviewVisit[], showInactive = false) {
    return render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={vs}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        onPatientClick={vi.fn()}
        showInactive={showInactive}
      />,
    );
  }

  it('連動取消は既定で出さず、showInactive=true で打ち消し線つきで出す', () => {
    const statusCancel = visit({
      id: 'sc1',
      patient_name: '利用者B　太郎',
      source: 'status_cancel',
      status: 'cancelled',
      patient_status: 'admitted',
    });
    renderWith([statusCancel]);
    expect(screen.queryByText(/利用者B/)).not.toBeInTheDocument();

    cleanup();
    renderWith([statusCancel], true);
    expect(screen.getByText(/利用者B/)).toBeInTheDocument();
    expect(screen.getByTestId('staff-week-visit-inactive-sc1')).toHaveTextContent('取消（連動）');
  });

  it('連動取消は「取消を表示」(showCancelled) だけでは出ない (非稼働トグルが受け持つ)', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          visit({
            id: 'sc1',
            patient_name: '利用者B　太郎',
            source: 'status_cancel',
            status: 'cancelled',
            patient_status: 'admitted',
          }),
        ]}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        showCancelled
      />,
    );
    expect(screen.queryByText(/利用者B/)).not.toBeInTheDocument();
  });

  it('連動取消の行には操作メニューを出さない (もう無い予定なので触らせない)', () => {
    const renderVisitMenu = vi.fn((_v, _wd, trigger: React.ReactNode) => trigger);
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={[
          visit({ id: 'v1', patient_name: '利用者AG　冬子', weekday: 0, start_time: '09:00' }),
          visit({
            id: 'sc1',
            patient_name: '利用者B　太郎',
            source: 'status_cancel',
            status: 'cancelled',
            patient_status: 'admitted',
          }),
        ]}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={new Map()}
        weekStart={WEEK_START}
        renderVisitMenu={renderVisitMenu}
        showInactive
      />,
    );
    // 通常の訪問はメニューのトリガーになる。
    expect(screen.getByTestId('staff-week-visit-v1')).toHaveAttribute('role', 'button');
    // 連動取消は行としては見えるが、renderVisitMenu には渡さない。
    expect(screen.getByTestId('staff-week-visit-sc1')).not.toHaveAttribute('role', 'button');
    expect(renderVisitMenu.mock.calls.map((c) => (c[0] as { id: string }).id)).toEqual(['v1']);
  });

  it('非稼働患者の予定が残っていたらバッジで見せる (トグル OFF でも)', () => {
    renderWith([
      visit({
        id: 'res1',
        patient_name: '利用者F　花子',
        source: 'auto',
        status: 'planned',
        patient_status: 'suspended',
      }),
    ]);
    expect(screen.getByTestId('staff-week-visit-inactive-res1')).toHaveTextContent('一時休止');
  });
});

describe('StaffWeekBoard — 1 日だけの表示 (PO 指摘 2026-10-21)', () => {
  const dayEvents = new Map<string, EventRead[]>([
    [
      STAFF_1,
      [
        {
          id: '00000000-0000-4000-8000-00000000e101',
          date: '2026-07-20',
          title: '面談',
          start_time: '13:00',
          end_time: '13:30',
          type: 'イベント',
          note: null,
        } as EventRead,
      ],
    ],
  ]);
  const dayVisits: WeekOverviewVisit[] = [
    visit({ id: 'd1', patient_name: '利用者A', weekday: 0, start_time: '09:00' }),
    visit({
      id: 'd2',
      patient_name: '利用者B',
      weekday: 0,
      start_time: '11:00',
      course_template_id: TPL_B,
      primary_staff_id: STAFF_1,
    }),
  ];

  function renderDay(onlyWeekday?: number) {
    return render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={dayVisits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={dayEvents}
        weekStart={WEEK_START}
        onPatientClick={vi.fn()}
        alwaysShowUnassignedRow
        onlyWeekday={onlyWeekday}
        dayCounts={new Map([[`${STAFF_1}:0`, { visits: 2, patients: 2, companions: 1 }]])}
        countLimit={6}
      />,
    );
  }

  it('氏名の列は 200px に固め、残りをその日の列へ (週の 6 列は今のまま)', () => {
    renderDay(0);
    const table = screen.getByTestId('staff-week-board').querySelector('table[data-layout]')!;
    expect(table.dataset.layout).toBe('day');
    expect(table.className).toContain('table-fixed');
    expect(table.className).toContain('w-full');
    expect(screen.getByTestId('staff-week-col-name').style.width).toBe('200px');
    cleanup();

    renderDay(undefined);
    const weekTable = screen.getByTestId('staff-week-board').querySelector('table[data-layout]')!;
    expect(weekTable.dataset.layout).toBe('week');
    expect(screen.queryByTestId('staff-week-col-name')).not.toBeInTheDocument();
  });

  it('件数のバッジは氏名の列 (行の頭) に出し、セルの先頭には出さない', () => {
    renderDay(0);
    const nameCell = screen.getByTestId(`staff-week-row-${STAFF_1}`).querySelector('td')!;
    const badge = screen.getByTestId(`staff-day-count-${STAFF_1}-0`);
    expect(nameCell.contains(badge)).toBe(true);
    expect(badge).toHaveTextContent('2件');
    expect(badge).toHaveTextContent('＋同行 1');
    expect(screen.getByTestId(`staff-week-cell-${STAFF_1}-0`).contains(badge)).toBe(false);
    // 担当なしの行も同じ形 (行の頭に「担当なし N件」)。
    const unNameCell = screen.getByTestId('staff-week-row-__unassigned__').querySelector('td')!;
    expect(unNameCell).toContainElement(screen.getByTestId('staff-day-count-__unassigned__-0'));
  });

  it('管理者 (onEventClick あり) でもイベントのボタンは横に並ぶ (w-full にしない)', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={dayVisits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={dayEvents}
        weekStart={WEEK_START}
        onPatientClick={vi.fn()}
        onEventClick={vi.fn()}
        onlyWeekday={0}
      />,
    );
    const btn = screen.getByTestId('staff-week-event-00000000-0000-4000-8000-00000000e101');
    expect(btn.tagName).toBe('BUTTON');
    expect(btn.className).toContain('inline-flex');
    expect(btn.className).not.toContain('w-full');
    expect(btn.parentElement?.className).toContain('flex-wrap');
  });

  it('コースはカードを横に並べて折り返し、イベントはその上に 1 行で横並び', () => {
    renderDay(0);
    const cell = screen.getByTestId(`staff-week-cell-${STAFF_1}-0`);
    const cards = within(cell).getByTestId(`staff-week-course-cards-${STAFF_1}-0`);
    expect(cards.className).toContain('grid');
    expect(cards.className).toContain('repeat(auto-fill,minmax(min(260px,100%),1fr))');
    expect(within(cards).getByTestId(`staff-week-course-card-${TPL_A}-0`)).toBeInTheDocument();
    expect(within(cards).getByTestId(`staff-week-course-card-${TPL_B}-0`)).toBeInTheDocument();
    const ev = within(cell).getByTestId(`staff-week-events-${STAFF_1}-0`);
    expect(ev.className).toContain('flex-wrap');
    // イベントの並びはカードの並びより上。
    expect(ev.compareDocumentPosition(cards) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // ドロップ先のセル (testid / droppable) はそのまま。
    expect(cell.tagName).toBe('TD');
  });
});

describe('StaffWeekBoard — 日付の見出しを上に残す (2026-12-05)', () => {
  it('見出しは sticky の箱に出て、本体の表には見出しを持たない', () => {
    renderBoard();
    const box = screen.getByTestId('staff-week-board-sticky');
    expect(box.className).toContain('sticky');
    const head = screen.getByTestId('staff-week-head');
    expect(box.contains(head)).toBe(true);
    expect(within(head).getByText('職員氏名')).toBeInTheDocument();
    expect(within(head).getByText('7/20（月）')).toBeInTheDocument();
    // 見える見出しは読み上げない (本体の見えない thead が受け持つ)。
    expect(head.getAttribute('aria-hidden')).toBe('true');
    expect(within(head).getAllByRole('columnheader', { hidden: true })).toHaveLength(7);
    const body = screen.getByTestId('staff-week-board').querySelector('table[data-layout]')!;
    expect(box.contains(body)).toBe(false);
    // 列の最小幅は本体のセルで持つ (今と同じ幅)。
    expect(screen.getByTestId(`staff-week-cell-${STAFF_1}-0`).className).toContain('min-w-[11rem]');
    expect(
      screen.getByTestId(`staff-week-row-${STAFF_1}`).querySelector('td')!.className,
    ).toContain('min-w-[9rem]');
  });

  it('本体の 1 行目のセルの幅を測って見出しの列と表の幅に当てる', () => {
    const widths = [150, 180, 190, 176, 176, 176, 200];
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        if (this.tagName === 'TABLE' && this.dataset.layout) {
          return { left: 0, right: 1248, width: 1248, top: 0, bottom: 0, height: 0 } as DOMRect;
        }
        if (this.tagName === 'TD') {
          const row = this.parentElement as HTMLTableRowElement;
          const i = Array.from(row.cells).indexOf(this as HTMLTableCellElement);
          const left = widths.slice(0, i).reduce((a, b) => a + b, 0);
          return {
            left,
            right: left + widths[i],
            width: widths[i],
            top: 0,
            bottom: 0,
            height: 0,
          } as DOMRect;
        }
        return { left: 0, right: 0, width: 0, top: 0, bottom: 0, height: 0 } as DOMRect;
      });
    try {
      renderBoard();
      const head = screen.getByTestId('staff-week-head');
      expect(head.style.width).toBe('1248px');
      expect(head.className).toContain('table-fixed');
      const cols = Array.from(head.querySelectorAll('col')).map((c) => c.style.width);
      expect(cols).toEqual(widths.map((w) => `${w}px`));
    } finally {
      spy.mockRestore();
    }
  });

  it('測った幅は小数のまま (丸めずに) 見出しの列と表の幅に当て、2 つの表は同じ線の引き方', () => {
    // 75% 表示などでは幅が小数になる。丸めると縦線が 1px 未満ずれる。
    const widths = [144.5, 176.25, 176.25, 176.333, 176.25, 176.25, 176.25];
    const total = widths.reduce((a, b) => a + b, 0);
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        if (this.tagName === 'TABLE' && this.dataset.layout) {
          return { left: 0, right: total, width: total, top: 0, bottom: 0, height: 0 } as DOMRect;
        }
        if (this.tagName === 'TD') {
          const row = this.parentElement as HTMLTableRowElement;
          const i = Array.from(row.cells).indexOf(this as HTMLTableCellElement);
          const left = widths.slice(0, i).reduce((a, b) => a + b, 0);
          return {
            left,
            right: left + widths[i],
            width: widths[i],
            top: 0,
            bottom: 0,
            height: 0,
          } as DOMRect;
        }
        return { left: 0, right: 0, width: 0, top: 0, bottom: 0, height: 0 } as DOMRect;
      });
    try {
      renderBoard();
      const head = screen.getByTestId('staff-week-head');
      expect(parseFloat(head.style.width)).toBeCloseTo(total, 6);
      const cols = Array.from(head.querySelectorAll('col')).map((c) => parseFloat(c.style.width));
      expect(cols).toHaveLength(widths.length);
      cols.forEach((w, i) => expect(w).toBeCloseTo(widths[i], 6));
      // 見出しの列の合計 = 本体の表の幅 (右端もそろう)。
      expect(cols.reduce((a, b) => a + b, 0)).toBeCloseTo(total, 6);
      // 線の引き方をそろえる: どちらも border-separate (間 0)・線はセルの右と下だけ。
      const body = screen.getByTestId('staff-week-board').querySelector('table[data-layout]')!;
      for (const t of [head, body]) {
        expect(t.className).toContain('border-separate');
        expect(t.className).toContain('border-spacing-0');
        expect(t.className).not.toContain('border-collapse');
      }
      const headCells = Array.from(head.querySelectorAll('th'));
      const bodyCells = Array.from(
        screen.getByTestId(`staff-week-row-${STAFF_1}`).querySelectorAll('td'),
      );
      for (const c of [...headCells, ...bodyCells]) {
        expect(c.className).toMatch(/(^|\s)border-r(\s|$)/);
        expect(c.className).toMatch(/(^|\s)border-b(\s|$)/);
        expect(c.className).not.toMatch(/(^|\s)border-l(\s|$)/);
      }
    } finally {
      spy.mockRestore();
    }
  });

  it('1 日だけのときも見出し (日付と件数) は上の箱に出て、氏名の列は 200px', () => {
    render(
      <StaffWeekBoard
        templates={templates}
        officeNameById={new Map([[OFFICE_ID, '稲毛']])}
        visits={visits}
        assignedStaffByTemplateWeekday={assigned}
        staffMap={staffMap}
        staffEventsByStaff={events}
        weekStart={WEEK_START}
        onPatientClick={vi.fn()}
        onlyWeekday={0}
        dayCounts={new Map([[`${STAFF_1}:0`, { visits: 2, patients: 2, companions: 0 }]])}
      />,
    );
    const head = screen.getByTestId('staff-week-head');
    expect(within(head).getAllByRole('columnheader', { hidden: true })).toHaveLength(2);
    // 読み上げ用の本体の見出しには、日付と件数が入る。
    const bodyTable = screen.getByTestId('staff-week-board').querySelector('table[data-layout]')!;
    expect(within(bodyTable as HTMLElement).getAllByRole('columnheader')[1]).toHaveAccessibleName(
      /^7\/20（月） 訪問 \d+件 \/ 出勤 \d+人$/,
    );
    expect(head).toContainElement(screen.getByTestId('staff-week-day-summary-0'));
    // 測れないとき (jsdom) は本体と同じ形 (氏名 200px・残りはその日) で描く。
    expect(head.className).toContain('w-full');
    expect(head.querySelector('col')!.style.width).toBe('200px');
    // 1 日のときは週の最小幅を付けない。
    expect(screen.getByTestId(`staff-week-cell-${STAFF_1}-0`).className).not.toContain(
      'min-w-[11rem]',
    );
  });

  it('本体のセルは読み上げ用の見えない見出し (列見出し) を持つ', () => {
    renderBoard();
    const body = screen
      .getByTestId('staff-week-board')
      .querySelector('table[data-layout]') as HTMLTableElement;
    const ths = within(body).getAllByRole('columnheader');
    expect(ths.map((th) => th.getAttribute('aria-label'))).toEqual([
      '職員氏名',
      '7/20（月）',
      '7/21（火）',
      '7/22（水）',
      '7/23（木）',
      '7/24（金）',
      '7/25（土）',
    ]);
    for (const th of ths) {
      expect(th.getAttribute('scope')).toBe('col');
      // 見えない (高さ・余白・線が 0・文字を持たない) ので列の幅に効かない。
      expect(th.className).toContain('h-0');
      expect(th.className).toContain('p-0');
      expect(th.className).toContain('border-0');
      expect(th.textContent).toBe('');
    }
    // 各行のセルの数 = 列見出しの数 (どのセルにも列見出しがある)。
    const row = screen.getByTestId(`staff-week-row-${STAFF_1}`) as HTMLTableRowElement;
    expect(row.cells).toHaveLength(ths.length);
    expect(body.tHead!.rows[0].cells[1]).toBe(ths[1]);
  });

  it('見出しの文字が列より長いときは、本体の列をその幅まで広げる (見出しの表は本体を測る)', () => {
    // 2 列目 (月曜) の見出しの文字だけ 260px 要る。ほかは 0 (= 当てない)。
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        if (this.dataset.headLabel != null && this.textContent?.startsWith('7/20')) {
          return { left: 0, right: 260, width: 260, top: 0, bottom: 0, height: 0 } as DOMRect;
        }
        return { left: 0, right: 0, width: 0, top: 0, bottom: 0, height: 0 } as DOMRect;
      });
    try {
      renderBoard();
      const body = screen
        .getByTestId('staff-week-board')
        .querySelector('table[data-layout]') as HTMLTableElement;
      const ths = Array.from(body.tHead!.rows[0].cells);
      expect(ths[1].style.minWidth).toBe('260px');
      expect(ths[0].style.minWidth).toBe('');
      expect(ths[2].style.minWidth).toBe('');
      // 本体のセルの最小幅 (11rem) はそのまま。列は max(中身, 見出し) になる。
      expect(screen.getByTestId(`staff-week-cell-${STAFF_1}-0`).className).toContain(
        'min-w-[11rem]',
      );
      // 見える見出しの文字は折り返さない箱で測る。
      const label = screen.getByTestId('staff-week-head').querySelector('[data-head-label]')!;
      expect(label.className).toContain('whitespace-nowrap');
    } finally {
      spy.mockRestore();
    }
  });

  it('1 日だけのとき、見出しの文字が長ければ氏名の列 (200px) と表の最小幅を広げる', () => {
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        if (this.dataset.headLabel != null) {
          const w = this.textContent === '職員氏名' ? 230 : 400;
          return { left: 0, right: w, width: w, top: 0, bottom: 0, height: 0 } as DOMRect;
        }
        return { left: 0, right: 0, width: 0, top: 0, bottom: 0, height: 0 } as DOMRect;
      });
    try {
      render(
        <StaffWeekBoard
          templates={templates}
          officeNameById={new Map([[OFFICE_ID, '稲毛']])}
          visits={visits}
          assignedStaffByTemplateWeekday={assigned}
          staffMap={staffMap}
          staffEventsByStaff={events}
          weekStart={WEEK_START}
          onPatientClick={vi.fn()}
          onlyWeekday={0}
        />,
      );
      expect(screen.getByTestId('staff-week-col-name').style.width).toBe('230px');
      const body = screen
        .getByTestId('staff-week-board')
        .querySelector('table[data-layout]') as HTMLTableElement;
      expect(body.style.minWidth).toBe('630px');
    } finally {
      spy.mockRestore();
    }
  });
});
