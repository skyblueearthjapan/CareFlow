/**
 * /tasks — やることの一覧の期日と「何回目の訪問待ち」(patient-tasks-due-design-2026-11-04 §3・§6)。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

import type { PatientTaskRead, TaskListStatus } from '@/lib/schemas/patient-task';

const setDueMutate = vi.fn();
const useTasksMock = vi.fn();

let role = 'admin';
const routerReplace = vi.fn();
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role } }, status: 'authenticated' }),
}));
vi.mock('next/navigation', () => ({ useRouter: () => ({ replace: routerReplace }) }));
vi.mock('@/lib/queries/staff', () => ({ useStaffList: () => ({ data: [] }) }));
vi.mock('@/lib/queries/tasks', () => ({
  useTasks: (p: { status?: TaskListStatus }, o?: { enabled?: boolean }) => useTasksMock(p, o),
  useCompleteTask: () => ({ mutate: vi.fn(), isPending: false }),
  useReopenTask: () => ({ mutate: vi.fn(), isPending: false }),
  useCancelTask: () => ({ mutate: vi.fn(), isPending: false }),
  useSetTaskDue: () => ({ mutate: setDueMutate, isPending: false }),
}));
const addTaskDialogProps = vi.fn();
vi.mock('@/components/tasks/AddTaskDialog', () => ({
  AddTaskDialog: (p: { defaultDate: string }) => {
    addTaskDialogProps(p);
    return null;
  },
}));
vi.mock('@/components/tasks/RecurringTasksPanel', () => ({
  RecurringTasksPanel: (p: { readOnly?: boolean }) => (
    <div data-testid="recurring-mock">{p.readOnly ? '見るだけ' : '変えられる'}</div>
  ),
}));
vi.mock('@/components/tasks/TaskItemTypesSettings', () => ({
  TaskItemTypesSettings: () => <div data-testid="item-types-mock" />,
}));
vi.mock('@/components/brand/Rakusuke', () => ({
  RakusukeTitle: ({ title }: { title: string }) => <h1>{title}</h1>,
}));
vi.mock('@/components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

import TasksPage from '../page';

function makeTask(over: Partial<PatientTaskRead> = {}): PatientTaskRead {
  return {
    id: 't1',
    patient_id: '00000000-0000-0000-0000-000000000001',
    patient_name: '青木 さくら',
    start_date: '2026-11-02',
    item_type_id: '00000000-0000-0000-0000-0000000000a1',
    item_type_name: '計画書サイン',
    is_message: false,
    memo: null,
    created_by: null,
    created_by_name: null,
    created_at: '2026-11-01T00:00:00Z',
    status: 'open',
    due_date: null,
    overdue: false,
    visit_round: 1,
    carried_over: false,
    done_at: null,
    done_by_user_id: null,
    done_by_staff_id: null,
    done_by_name: null,
    done_visit_id: null,
    cancelled_at: null,
    next_visit: null,
    done_visit: null,
    can_reopen: false,
    ...over,
  };
}

const OPEN = [
  makeTask({ id: 'a', due_date: null, visit_round: 1 }),
  makeTask({ id: 'b', due_date: '2026-11-03', overdue: true, visit_round: 2 }),
  makeTask({ id: 'c', due_date: '2026-11-04', visit_round: 1 }),
  makeTask({ id: 'd', due_date: '2026-11-10', visit_round: 3 }),
  // 預かり中 (2 回目以降には数えない)。11/2 の訪問から 2 日。
  makeTask({
    id: 'h',
    visit_round: 2,
    held_by: {
      staff_id: '00000000-0000-0000-0000-0000000000b1',
      staff_name: '佐藤 花子',
      staff_active: true,
      visit_id: '00000000-0000-0000-0000-0000000000c1',
      visit_date: '2026-11-02',
      start_time: '10:00',
    },
  }),
  // 在籍していない人の預かり・今日の訪問から。
  makeTask({
    id: 'g',
    held_by: {
      staff_id: '00000000-0000-0000-0000-0000000000b2',
      staff_name: '鈴木 一郎',
      staff_active: false,
      visit_id: '00000000-0000-0000-0000-0000000000c2',
      visit_date: '2026-11-04',
      start_time: '14:00',
    },
  }),
];
const DONE = [
  makeTask({
    id: 'z',
    status: 'done',
    due_date: '2026-11-05',
    done_by_name: '佐藤 花子',
    done_at: '2026-11-03T05:00:00Z',
  }),
];

describe('TasksPage の期日と何回目の訪問待ち', () => {
  beforeEach(() => {
    // 今日 = 2026-11-04 (JST)。タイマーは本物のまま (Date だけ止める)。
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-04T00:00:00Z'));
    setDueMutate.mockReset();
    useTasksMock.mockImplementation((p: { status?: TaskListStatus }) => ({
      data: p.status === 'done' ? DONE : p.status === 'all' ? [...OPEN, ...DONE] : OPEN,
      isLoading: false,
      isError: false,
    }));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('上の件数: 未完了・期日を過ぎた・2 回目以降の訪問待ち・完了', () => {
    render(<TasksPage />);
    expect(screen.getByTestId('tasks-stat-open').textContent).toContain('6');
    expect(screen.getByTestId('tasks-stat-overdue').textContent).toContain('1');
    expect(screen.getByTestId('tasks-stat-waiting2plus').textContent).toContain('2');
    expect(screen.getByTestId('tasks-stat-done').textContent).toContain('1');
  });

  it('絞り込みに「2 回目以降」があり、status=waiting2plus で読む', () => {
    render(<TasksPage />);
    fireEvent.click(screen.getByRole('button', { name: '2 回目以降' }));
    expect(useTasksMock).toHaveBeenCalledWith(expect.objectContaining({ status: 'waiting2plus' }), {
      enabled: true,
    });
  });

  it('期日の欄: なし・今日まで・あと N 日・過ぎた日数', () => {
    render(<TasksPage />);
    expect(screen.getByTestId('tasks-due-a').textContent).toBe('なし');
    expect(screen.getByTestId('tasks-due-b').textContent).toContain('11/3（火） まで');
    expect(screen.getByTestId('tasks-due-b').textContent).toContain('1 日過ぎた');
    expect(screen.getByTestId('tasks-due-c').textContent).toContain('今日まで');
    expect(screen.getByTestId('tasks-due-d').textContent).toContain('11/10（火） まで');
    expect(screen.getByTestId('tasks-due-d').textContent).toContain('あと 6 日');
  });

  it('状態の札: N 回目の訪問待ち (1 回目は灰・2 回目以降は橙)・期日を過ぎたは先頭に赤', () => {
    render(<TasksPage />);
    const rowB = screen.getByTestId('tasks-row-b');
    const text = rowB.textContent ?? '';
    expect(text).toContain('期日を過ぎた');
    expect(text.indexOf('期日を過ぎた')).toBeLessThan(text.indexOf('2 回目の訪問待ち'));
    expect(within(rowB).getByTestId('task-round').dataset.round).toBe('2');
    expect(screen.getByTestId('tasks-row-a').textContent).toContain('1 回目の訪問待ち');
    expect(screen.getByTestId('tasks-row-a').textContent).not.toContain('期日を過ぎた');
    expect(screen.getByTestId('tasks-row-d').textContent).toContain('3 回目の訪問待ち');
  });

  it('急ぐ順に並べる: 期日を過ぎた → 今日まで → 回数の多い順', () => {
    render(<TasksPage />);
    const ids = screen
      .getAllByTestId(/^tasks-row-/)
      .map((el) => el.getAttribute('data-testid')?.replace('tasks-row-', ''));
    expect(ids).toEqual(['b', 'c', 'd', 'h', 'g', 'a']);
  });

  it('期日の欄を押すと日付を選べ、PATCH で期日を変える', () => {
    render(<TasksPage />);
    fireEvent.click(screen.getByTestId('tasks-due-a'));
    const input = screen.getByTestId('tasks-due-input-a');
    // 日付 (11/2) より前は決められない
    fireEvent.change(input, { target: { value: '2026-11-01' } });
    expect(screen.getByTestId('tasks-due-save-a')).toBeDisabled();
    expect(screen.getByRole('alert').textContent).toContain('より前です');
    fireEvent.change(input, { target: { value: '2026-11-12' } });
    fireEvent.click(screen.getByTestId('tasks-due-save-a'));
    expect(setDueMutate).toHaveBeenCalledWith(
      { taskId: 'a', dueDate: '2026-11-12' },
      expect.any(Object),
    );
  });

  it('期日のあるものは「なし」に戻せる', () => {
    render(<TasksPage />);
    fireEvent.click(screen.getByTestId('tasks-due-d'));
    fireEvent.click(screen.getByTestId('tasks-due-clear-d'));
    expect(setDueMutate).toHaveBeenCalledWith({ taskId: 'd', dueDate: null }, expect.any(Object));
  });

  it('完了の行の期日は押せない', () => {
    render(<TasksPage />);
    // 絞り込みの「完了」(行の「完了」ボタンと分けるため aria-pressed のあるもの)。
    const chip = screen
      .getAllByRole('button', { name: '完了' })
      .find((b) => b.hasAttribute('aria-pressed'));
    fireEvent.click(chip!);
    const cell = screen.getByTestId('tasks-due-z');
    expect(cell.tagName).not.toBe('BUTTON');
    expect(cell.textContent).toContain('11/5（木） まで');
    expect(cell.textContent).not.toContain('あと');
  });
});

describe('TasksPage の預かり中', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-04T00:00:00Z'));
    useTasksMock.mockImplementation((p: { status?: TaskListStatus }) => ({
      data: p.status === 'done' ? DONE : OPEN,
      isLoading: false,
      isError: false,
    }));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('上の件数に「預かり中」・2 回目以降は預かり中を除く', () => {
    render(<TasksPage />);
    const held = screen.getByTestId('tasks-stat-held').textContent ?? '';
    expect(held).toContain('預かり中');
    expect(held).toContain('2');
    // b・d だけ (h は visit_round 2 でも預かり中なので数えない)
    expect(screen.getByTestId('tasks-stat-waiting2plus').textContent).toContain('2');
  });

  it('絞り込みに「預かり中」があり、status=held で読む', () => {
    render(<TasksPage />);
    fireEvent.click(screen.getByRole('button', { name: '預かり中' }));
    expect(useTasksMock).toHaveBeenCalledWith(expect.objectContaining({ status: 'held' }), {
      enabled: true,
    });
  });

  it('出す訪問の欄に「〇〇さんが預かり中」と日数・状態は青の「預かり中」', () => {
    render(<TasksPage />);
    const cell = screen.getByTestId('tasks-held-h');
    expect(cell.textContent).toContain('佐藤 花子さんが預かり中');
    expect(cell.textContent).toContain('11/2（月）の訪問から・2 日');
    const row = screen.getByTestId('tasks-row-h');
    expect(within(row).getByTestId('task-held').textContent).toBe('預かり中');
    expect(row.textContent).not.toContain('回目の訪問待ち');
  });

  it('在籍していない人は「（在籍なし）」・当日は「今日から」', () => {
    render(<TasksPage />);
    const cell = screen.getByTestId('tasks-held-g');
    expect(cell.textContent).toContain('鈴木 一郎さんが預かり中（在籍なし）');
    expect(cell.textContent).toContain('11/4（水）の訪問から・今日から');
  });
});

describe('TasksPage の探す欄', () => {
  beforeEach(() => {
    useTasksMock.mockImplementation(() => ({
      data: [
        makeTask({ id: 'x', patient_name: '大髙 美穂', patient_kana: 'オオタカ　ミホ' }),
        makeTask({ id: 'y', patient_name: '青木 さくら', item_type_name: 'GAF 入力' }),
      ],
      isLoading: false,
      isError: false,
    }));
  });
  afterEach(() => {
    useTasksMock.mockReset();
    vi.useRealTimers();
  });

  // 探す欄は 300ms 待ってから絞る (共通の SearchInput・PO 12/5)。
  const typeSearch = (box: HTMLElement, value: string) => {
    fireEvent.change(box, { target: { value } });
    act(() => {
      vi.advanceTimersByTime(300);
    });
  };

  it('名前・ふりがな・やることの名前で絞り、件数も合わせる', () => {
    vi.useFakeTimers();
    render(<TasksPage />);
    const box = screen.getByTestId('tasks-search');
    const table = () => within(screen.getByTestId('tasks-table'));
    expect(table().getAllByRole('row')).toHaveLength(3);

    typeSearch(box, 'おおたか');
    expect(table().getByText('大髙 美穂')).toBeTruthy();
    expect(table().queryByText('青木 さくら')).toBeNull();
    expect(screen.getByText('1 件')).toBeTruthy();

    typeSearch(box, 'gaf');
    expect(table().getByText('青木 さくら')).toBeTruthy();
    expect(table().queryByText('大髙 美穂')).toBeNull();

    typeSearch(box, '該当なし');
    expect(screen.getByText('該当するやることはありません。')).toBeTruthy();

    // × で待たずに全部へ戻る。
    fireEvent.click(screen.getByRole('button', { name: '検索の文字を消す' }));
    expect(table().getAllByRole('row')).toHaveLength(3);
  });

  it('探す欄は並びの左端 (状態の札・看護師より前)', () => {
    render(<TasksPage />);
    const row = screen.getByTestId('tasks-filter-row');
    const box = screen.getByTestId('tasks-search');
    const staff = screen.getByTestId('tasks-staff-filter');
    const firstChip = within(row).getAllByRole('button')[0];
    // 先頭の要素が探す欄の箱。
    expect(row.firstElementChild?.contains(box)).toBe(true);
    expect(box.compareDocumentPosition(firstChip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(box.compareDocumentPosition(staff) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(staff.className).toContain('h-10');
  });

  it('並びの部品はどれも h-10 (状態の札も探す欄・看護師とそろえる)', () => {
    render(<TasksPage />);
    const row = screen.getByTestId('tasks-filter-row');
    const tall = (el: Element) => expect(el.className).toMatch(/(^|\s)h-10(\s|$)/);
    tall(screen.getByTestId('tasks-search'));
    tall(screen.getByTestId('tasks-staff-filter'));
    const chips = within(row)
      .getAllByRole('button')
      .filter((b) => b.hasAttribute('aria-pressed'));
    expect(chips).toHaveLength(6);
    chips.forEach(tall);
  });
});

describe('TasksPage のやることを付ける日付の既定', () => {
  beforeEach(() => {
    addTaskDialogProps.mockReset();
    useTasksMock.mockImplementation(() => ({ data: [], isLoading: false, isError: false }));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  function lastDefaultDate(): string {
    expect(addTaskDialogProps).toHaveBeenCalled();
    const calls = addTaskDialogProps.mock.calls;
    return (calls[calls.length - 1]?.[0] as { defaultDate: string }).defaultDate;
  }

  it('既定は翌日 (JST)', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // JST 2026-11-04 09:00
    vi.setSystemTime(new Date('2026-11-04T00:00:00Z'));
    render(<TasksPage />);
    expect(lastDefaultDate()).toBe('2026-11-05');
  });

  it('UTC 15:00 以降 (JST では翌日) でも JST の翌日', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // UTC 2026-11-04 15:30 = JST 2026-11-05 00:30
    vi.setSystemTime(new Date('2026-11-04T15:30:00Z'));
    render(<TasksPage />);
    expect(lastDefaultDate()).toBe('2026-11-06');
  });

  it('JST の 12/31 23:59 は翌日の 1/1 (月末・年末をまたぐ)', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // UTC 2026-12-31 14:59 = JST 2026-12-31 23:59
    vi.setSystemTime(new Date('2026-12-31T14:59:00Z'));
    render(<TasksPage />);
    expect(lastDefaultDate()).toBe('2027-01-01');
  });

  it('UTC 12/31 15:30 (JST 1/1 00:30) は JST の翌日の 1/2', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-31T15:30:00Z'));
    render(<TasksPage />);
    expect(lastDefaultDate()).toBe('2027-01-02');
  });
});

// tasks-view-all-design-2026-12-23: 一般は見るだけ。
describe('TasksPage の一般 (見るだけ)', () => {
  const mine = makeTask({ id: 'mine', status: 'done', can_reopen: true });

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-04T00:00:00Z'));
    routerReplace.mockReset();
    addTaskDialogProps.mockReset();
    useTasksMock.mockReset();
    useTasksMock.mockImplementation((p: { status?: TaskListStatus }) => ({
      data: p.status === 'done' ? [mine] : p.status === 'all' ? [...OPEN, mine] : OPEN,
      isLoading: false,
      isError: false,
    }));
  });
  afterEach(() => {
    role = 'admin';
    vi.useRealTimers();
  });

  it('一般: 一覧と件数を読み、ダッシュボードへ戻さない', () => {
    role = 'staff';
    render(<TasksPage />);
    expect(routerReplace).not.toHaveBeenCalled();
    expect(screen.getByTestId('tasks-stat-open')).toHaveTextContent(String(OPEN.length));
    expect(screen.getAllByTestId(/^tasks-row-/)).toHaveLength(OPEN.length);
    expect(useTasksMock.mock.calls.every(([, o]) => o?.enabled === true)).toBe(true);
    expect(screen.getByTestId('tasks-readonly-note')).toHaveTextContent('見るだけ');
  });

  it('一般: 操作 (付ける・完了・戻す・取り消す・期日・項目の設定) を出さない', () => {
    role = 'staff';
    render(<TasksPage />);
    // 「すべて」= 未完了と、自分で完了にした (can_reopen) 行の両方で確かめる。
    fireEvent.click(screen.getByRole('button', { name: 'すべて' }));
    expect(screen.getByTestId('tasks-row-mine')).toBeInTheDocument();
    expect(within(screen.getByTestId('tasks-table')).queryAllByRole('button')).toHaveLength(0);
    expect(screen.getAllByRole('columnheader')).toHaveLength(6);
    expect(screen.queryByTestId('tasks-add-open')).toBeNull();
    expect(screen.queryByTestId('item-types-mock')).toBeNull();
    expect(addTaskDialogProps).not.toHaveBeenCalled();
    // 期日は読める。
    expect(screen.getByTestId('tasks-due-d')).toHaveTextContent('あと 6 日');
  });

  it('毎月のやること: 一般は見るだけ・管理者は変えられる', () => {
    role = 'staff';
    const { unmount } = render(<TasksPage />);
    fireEvent.click(screen.getByTestId('tasks-tab-recurring'));
    expect(screen.getByTestId('recurring-mock')).toHaveTextContent('見るだけ');
    unmount();
    role = 'admin';
    render(<TasksPage />);
    expect(screen.getByTestId('tasks-add-open')).toBeInTheDocument();
    expect(screen.getByTestId('item-types-mock')).toBeInTheDocument();
    expect(screen.getAllByRole('columnheader')).toHaveLength(7);
    expect(screen.queryByTestId('tasks-readonly-note')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks-tab-recurring'));
    expect(screen.getByTestId('recurring-mock')).toHaveTextContent('変えられる');
  });

  it('管理者で開いていた期日の欄は、一般に変わると閉じる', () => {
    const { rerender } = render(<TasksPage />);
    fireEvent.click(screen.getByTestId('tasks-due-d'));
    expect(screen.getByTestId('tasks-due-edit-d')).toBeInTheDocument();
    role = 'staff';
    rerender(<TasksPage />);
    expect(screen.queryByTestId('tasks-due-edit-d')).toBeNull();
    expect(within(screen.getByTestId('tasks-table')).queryAllByRole('button')).toHaveLength(0);
  });

  it('権限の分からない人はダッシュボードへ戻し、読みに行かない', () => {
    role = 'other';
    render(<TasksPage />);
    expect(routerReplace).toHaveBeenCalledWith('/dashboard');
    expect(useTasksMock.mock.calls.every(([, o]) => o?.enabled === false)).toBe(true);
  });
});
