/** 「やること」ページの「毎月のやること」タブ (patient-tasks-recurring-design §3-1)。 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import type {
  RecurringCandidate,
  RecurringPreview,
  RecurringTaskRuleRead,
} from '@/lib/schemas/recurring-task';

const saveMutate = vi.fn();
const cancelOpenMutate = vi.fn();
let rules: RecurringTaskRuleRead[] = [];
let candidates: RecurringCandidate[] = [];
let preview: RecurringPreview | undefined;

const ITEM = '00000000-0000-0000-0000-0000000000a1';
const P1 = '00000000-0000-0000-0000-000000000001';
const P2 = '00000000-0000-0000-0000-000000000002';
const P3 = '00000000-0000-0000-0000-000000000003';

vi.mock('@/lib/queries/recurringTasks', () => ({
  useRecurringRules: () => ({ data: rules, isLoading: false, isError: false }),
  useRecurringCandidates: (cats: string[]) => ({
    data: candidates.filter((c) => cats.includes(c.visit_category)),
    isLoading: false,
  }),
  useRecurringPreview: () => ({ data: preview, isLoading: false, isError: false }),
  useSaveRecurringRule: () => ({ mutate: saveMutate, isPending: false }),
  useCancelRecurringOpen: () => ({ mutate: cancelOpenMutate, isPending: false }),
}));

vi.mock('@/lib/queries/tasks', () => ({
  useTaskItemTypes: () => ({
    data: [{ id: ITEM, name: '評価の入力', sort_order: 0, is_active: true }],
  }),
}));

vi.mock('@/components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

import { RecurringTasksPanel } from '../RecurringTasksPanel';

function makeRule(over: Partial<RecurringTaskRuleRead> = {}): RecurringTaskRuleRead {
  return {
    id: '00000000-0000-0000-0000-0000000000f1',
    item_type_id: ITEM,
    item_type_name: '評価の入力',
    item_type_active: true,
    memo: null,
    day_of_month: 1,
    due_day: null,
    target_categories: ['psychiatric'],
    start_month: '2026-12-01',
    is_active: true,
    excluded_patients: [{ patient_id: P2, name: '石田 健' }],
    target_count: 84,
    open_count: 0,
    created_at: '2026-11-02T00:00:00Z',
    ...over,
  };
}

describe('RecurringTasksPanel', () => {
  beforeEach(() => {
    saveMutate.mockReset();
    cancelOpenMutate.mockReset();
    rules = [];
    candidates = [
      {
        patient_id: P1,
        name: '青木 さくら',
        kana: null,
        visit_category: 'psychiatric',
        status: 'active',
      },
      {
        patient_id: P2,
        name: '石田 健',
        kana: null,
        visit_category: 'psychiatric',
        status: 'active',
      },
      {
        patient_id: P3,
        name: '加藤 みのり',
        kana: null,
        visit_category: 'general',
        status: 'active',
      },
    ];
    preview = undefined;
  });

  it('設定の一覧に項目・対象・何日から・人数・状態を出す', () => {
    rules = [makeRule()];
    render(<RecurringTasksPanel />);
    const row = screen.getByTestId(`recurring-row-${rules[0]!.id}`);
    expect(row.textContent).toContain('評価の入力');
    expect(row.textContent).toContain('精神科の方・1 名を外す');
    expect(row.textContent).toContain('毎月 1 日から');
    expect(row.textContent).toContain('84 名');
    expect(row.textContent).toContain('有効');
    // 有効な設定には「まとめて取り消す」を出さない
    expect(screen.queryByTestId(`recurring-cancel-open-${rules[0]!.id}`)).toBeNull();
  });

  it('停止中で未完了が残る設定は、確かめてからまとめて取り消す', () => {
    rules = [makeRule({ is_active: false, open_count: 3 })];
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<RecurringTasksPanel />);
    fireEvent.click(screen.getByTestId(`recurring-cancel-open-${rules[0]!.id}`));
    expect(confirm).toHaveBeenCalled();
    expect(cancelOpenMutate).toHaveBeenCalledWith(rules[0]!.id, expect.any(Object));
    confirm.mockRestore();
  });

  it('作る欄: 区分と外す方で人数が変わり、保存で送る', () => {
    render(<RecurringTasksPanel />);
    fireEvent.click(screen.getByTestId('recurring-add-open'));
    expect(screen.getByTestId('recurring-active-count').textContent).toContain('2 名');

    fireEvent.click(screen.getByTestId(`recurring-patient-${P2}`)); // 外す
    expect(screen.getByTestId('recurring-active-count').textContent).toContain('1 名');
    fireEvent.click(screen.getByTestId('recurring-category-general'));
    expect(screen.getByTestId('recurring-active-count').textContent).toContain('2 名');

    // 項目も伝言も空なら保存できない
    expect(screen.getByTestId('recurring-save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('recurring-item'), { target: { value: ITEM } });
    fireEvent.change(screen.getByTestId('recurring-day'), { target: { value: '3' } });
    fireEvent.click(screen.getByTestId('recurring-save'));
    expect(saveMutate).toHaveBeenCalledTimes(1);
    const [vars] = saveMutate.mock.calls[0]!;
    expect(vars.id).toBeNull();
    expect(vars.payload).toMatchObject({
      item_type_id: ITEM,
      memo: null,
      day_of_month: 3,
      due_day: null,
      target_categories: ['psychiatric', 'general'],
      is_active: true,
      excluded_patient_ids: [P2],
    });
    expect(vars.payload.start_month).toMatch(/^\d{4}-\d{2}-01$/);
  });

  it('変える欄: 候補に出ない外した方も名前つきで並べ、外す指定を解ける', () => {
    const GONE = '00000000-0000-0000-0000-000000000009';
    rules = [
      makeRule({
        excluded_patients: [
          { patient_id: P2, name: '石田 健' },
          { patient_id: GONE, name: '終了 太郎' },
        ],
      }),
    ];
    render(<RecurringTasksPanel />);
    fireEvent.click(screen.getByTestId(`recurring-edit-${rules[0]!.id}`));
    const off = screen.getByTestId('recurring-off-list');
    expect(off.textContent).toContain('終了 太郎 様');
    // 候補に出る方 (石田様) は上の一覧だけに出す
    expect(off.textContent).not.toContain('石田 健');
    const box = screen.getByTestId(`recurring-off-patient-${GONE}`);
    expect(box).not.toBeChecked();
    fireEvent.click(box); // 外す指定を解く
    expect(screen.getByTestId(`recurring-off-patient-${GONE}`)).toBeChecked();
    fireEvent.click(screen.getByTestId('recurring-save'));
    const [vars] = saveMutate.mock.calls[0]!;
    expect(vars.id).toBe(rules[0]!.id);
    expect(vars.payload.excluded_patient_ids).toEqual([P2]);
  });

  it('来月の試し表示: 出る訪問・訪問が無い方・外す方・先月の残り', () => {
    rules = [makeRule()];
    preview = {
      rule_id: rules[0]!.id,
      month: '2026-12-01',
      start_date: '2026-12-01',
      is_active: true,
      item_is_active: true,
      counts: { create: 2, excluded: 1 },
      prev_open_count: 1,
      rows: [
        {
          patient_id: P1,
          patient_name: '青木 さくら',
          status: 'active',
          visit_category: 'psychiatric',
          result: 'create',
          visit: {
            visit_id: '00000000-0000-0000-0000-00000000aa01',
            visit_date: '2026-12-01',
            start_time: '10:00',
            end_time: '10:30',
            staff: [
              {
                staff_id: '00000000-0000-0000-0000-00000000bb01',
                name: '佐藤 花子',
                role: 'primary',
              },
            ],
          },
          prev_open: true,
        },
        {
          patient_id: P3,
          patient_name: '上野 ゆり',
          status: 'active',
          visit_category: 'psychiatric',
          result: 'create',
          visit: null,
          prev_open: false,
        },
        {
          patient_id: P2,
          patient_name: '石田 健',
          status: 'active',
          visit_category: 'psychiatric',
          result: 'excluded',
          visit: null,
          prev_open: false,
        },
      ],
    };
    render(<RecurringTasksPanel />);
    const box = screen.getByTestId('recurring-preview');
    expect(box.textContent).toContain('作る 2 名');
    expect(screen.getByTestId(`recurring-preview-row-${P1}`).textContent).toContain(
      '12/1（火） 10:00・佐藤 花子',
    );
    expect(screen.getByTestId(`recurring-preview-row-${P1}`).textContent).toContain(
      '先月までの分が残っています',
    );
    expect(screen.getByTestId(`recurring-preview-row-${P3}`).textContent).toContain(
      '訪問が入ったら出ます',
    );
    expect(screen.getByTestId(`recurring-preview-row-${P2}`).textContent).toContain(
      '個別に外した方',
    );
  });

  it('一覧に「毎月何日まで」を出す (なし・N 日・末日)', () => {
    rules = [
      makeRule({ id: '00000000-0000-0000-0000-0000000000f1', due_day: null }),
      makeRule({ id: '00000000-0000-0000-0000-0000000000f2', due_day: 15 }),
      makeRule({ id: '00000000-0000-0000-0000-0000000000f3', due_day: 0 }),
    ];
    render(<RecurringTasksPanel />);
    expect(
      screen.getByTestId('recurring-due-00000000-0000-0000-0000-0000000000f1').textContent,
    ).toBe('なし');
    expect(
      screen.getByTestId('recurring-due-00000000-0000-0000-0000-0000000000f2').textContent,
    ).toBe('毎月 15 日まで');
    expect(
      screen.getByTestId('recurring-due-00000000-0000-0000-0000-0000000000f3').textContent,
    ).toBe('毎月 末日 まで');
  });

  it('「まで」が「から」より前なら注意を出して保存できない・末日や後の日なら保存できる', () => {
    rules = [makeRule({ due_day: null })];
    render(<RecurringTasksPanel />);
    fireEvent.click(screen.getByTestId(`recurring-edit-${rules[0]!.id}`));
    expect(screen.getByTestId('recurring-due-day')).toHaveValue('');
    fireEvent.change(screen.getByTestId('recurring-day'), { target: { value: '10' } });
    fireEvent.change(screen.getByTestId('recurring-due-day'), { target: { value: '5' } });
    expect(screen.getByTestId('recurring-due-before').textContent).toContain(
      '「まで」（5 日）が「から」（10 日）より前です',
    );
    expect(screen.getByTestId('recurring-save')).toBeDisabled();

    // 末日 (0) は前にならない
    fireEvent.change(screen.getByTestId('recurring-due-day'), { target: { value: '0' } });
    expect(screen.queryByTestId('recurring-due-before')).toBeNull();
    expect(screen.getByTestId('recurring-save')).toBeEnabled();

    // 同じ日も保存できる
    fireEvent.change(screen.getByTestId('recurring-due-day'), { target: { value: '10' } });
    fireEvent.click(screen.getByTestId('recurring-save'));
    const [vars] = saveMutate.mock.calls[0]!;
    expect(vars.payload).toMatchObject({ day_of_month: 10, due_day: 10 });
  });

  it('保存済みの「まで」を変える欄に出し、「なし」に戻せる', () => {
    rules = [makeRule({ due_day: 0 })];
    render(<RecurringTasksPanel />);
    fireEvent.click(screen.getByTestId(`recurring-edit-${rules[0]!.id}`));
    expect(screen.getByTestId('recurring-due-day')).toHaveValue('0');
    fireEvent.change(screen.getByTestId('recurring-due-day'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('recurring-save'));
    const [vars] = saveMutate.mock.calls[0]!;
    expect(vars.payload.due_day).toBeNull();
  });

  it('見るだけ (一般): 設定と来月の出方は見え、作る・変える・まとめて取り消すを出さない', () => {
    rules = [makeRule({ is_active: false, open_count: 3 })];
    render(<RecurringTasksPanel readOnly />);
    const row = screen.getByTestId(`recurring-row-${rules[0]!.id}`);
    expect(row).toHaveTextContent('評価の入力');
    expect(screen.getByRole('button', { name: '来月の出方' })).toBeInTheDocument();
    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(screen.getByTestId('recurring-preview')).toBeInTheDocument();
  });
});
