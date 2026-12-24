/**
 * PatientForm vitest unit tests — W12-FE (住所から主担当拠点を自動判定).
 *
 * テストケース:
 * 1. 初期 (空住所) → resolve 呼ばれない
 * 2. 住所入力 → debounce 600ms 後に resolve が呼ばれる
 * 3. confidence='exact' → primary_office_id が自動セットされる (自動判定バッジ表示)
 * 4. confidence='none'  → primary_office_id 不変、警告表示
 * 5. ユーザー手動選択後は住所変更で自動セットされない (officeMode='manual' 保護)
 * 住所 2 つ (設計 2026-10-22): 「保険証の住所と同じ／別の場所」の切り替えと送る中身
 *
 * NOTE: fake timers + async mutation のテストは、`act` で timer を進め
 * その後に Promise マイクロタスクを flush してから DOM を検査する。
 * `screen.findByText` (waitFor 内部) は real timer ポーリングに依存するため
 * fake timer 環境では使用せず `getByText` を使う。
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach, type Mock } from 'vitest';
import { render, screen, fireEvent, act, within } from '@testing-library/react';

// ─── Mock next-auth ───────────────────────────────────────────────────────────
vi.mock('next-auth/react', () => ({
  useSession: vi.fn(),
}));

// ─── Mock office query hooks ──────────────────────────────────────────────────
vi.mock('@/lib/queries/offices', () => ({
  useOffices: vi.fn(),
  useResolveOffice: vi.fn(),
  useAddOfficeAreaCity: vi.fn(),
  useDismissAreaPrompt: vi.fn(),
}));

// ─── Mock toast (sonner) ──────────────────────────────────────────────────────
vi.mock('@/components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

// ─── Mock AddressGeocodeField (住所入力 input を直接レンダー) ────────────────
vi.mock('@/components/AddressGeocodeField', () => ({
  AddressGeocodeField: ({
    formMethods,
    addressFieldName,
    disabled,
  }: {
    formMethods: { register: (name: string) => object };
    addressFieldName: string;
    disabled?: boolean;
  }) => (
    <input
      data-testid="address-input"
      disabled={disabled}
      {...formMethods.register(addressFieldName)}
    />
  ),
}));

// ─── Mock 住所 → 位置 (「同じ」のときに保険証の住所から求める) ──────────────
vi.mock('@/lib/queries/geocoding', () => ({
  useGeocode: vi.fn(),
}));

// ─── Mock OfficeCombobox ──────────────────────────────────────────────────────
vi.mock('@/components/master/OfficeCombobox', () => ({
  OfficeCombobox: ({
    value,
    onChange,
    disabled,
  }: {
    value: string;
    onChange: (v: string) => void;
    disabled?: boolean;
  }) => (
    <select
      data-testid="office-combobox"
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">-- 選択 --</option>
      <option value="office-uuid-1">稲毛拠点</option>
      <option value="office-uuid-2">都賀拠点</option>
      <option value="11111111-1111-4111-8111-111111111111">保存できる拠点</option>
    </select>
  ),
}));

// ─── Mock WeeklyPatternEditor (重くなるため stub) ────────────────────────────
vi.mock('../WeeklyPatternEditor', () => ({
  WeeklyPatternEditor: () => <div data-testid="weekly-pattern-editor" />,
}));

// ─── Mock 訪問条件 Card 内の関係セクション (react-query 実フックを避ける) ─────
vi.mock('@/components/patients/SameAddressLinksSection', () => ({
  SameAddressLinksSection: ({ patientId, embedded }: { patientId: string; embedded?: boolean }) => (
    <div
      data-testid="same-address-links-section"
      data-patient-id={patientId}
      data-embedded={embedded ? 'true' : 'false'}
    />
  ),
}));
vi.mock('@/components/patients/PatientNgStaffSection', () => ({
  PatientNgStaffSection: ({ patientId, embedded }: { patientId: string; embedded?: boolean }) => (
    <div
      data-testid="patient-ng-staff-section"
      data-patient-id={patientId}
      data-embedded={embedded ? 'true' : 'false'}
    />
  ),
}));

// ─── Mock UI components ──────────────────────────────────────────────────────
vi.mock('@/components/ui/card', () => ({
  Card: ({ children, className }: { children: React.ReactNode; className?: string }) => (
    <div className={className} data-testid="card">
      {children}
    </div>
  ),
}));
vi.mock('@/components/ui/alert', () => ({
  Alert: ({ children }: { children: React.ReactNode }) => <div role="alert">{children}</div>,
  AlertTitle: ({ children }: { children: React.ReactNode }) => <h4>{children}</h4>,
  AlertDescription: ({ children }: { children: React.ReactNode }) => <p>{children}</p>,
}));
vi.mock('@/components/ui/checkbox', () => ({
  Checkbox: ({
    checked,
    onCheckedChange,
    ...rest
  }: {
    checked?: boolean;
    onCheckedChange?: (v: boolean) => void;
    [key: string]: unknown;
  }) => (
    <input
      type="checkbox"
      checked={checked}
      onChange={(e) => onCheckedChange?.(e.target.checked)}
      // W18 Codex-fix 軽-1: data-testid / aria-label など、追加 props を
      // 透過させて requires-multiple-staff-checkbox を testing-library から
      // 拾えるようにする。
      {...rest}
    />
  ),
}));

// ─── Imports after mocks ──────────────────────────────────────────────────────
import { useSession } from 'next-auth/react';
import {
  useOffices,
  useResolveOffice,
  useAddOfficeAreaCity,
  useDismissAreaPrompt,
} from '@/lib/queries/offices';
import { toast } from '@/components/ui/sonner';
import { useGeocode } from '@/lib/queries/geocoding';
import { prepareFormPayload } from '@/lib/queries/patients';
import {
  emptyPatientFormValues,
  patientCreateSchema,
  patientReadToFormValues,
  type PatientFormValues,
  type PatientRead,
} from '@/lib/schemas/patient';
import { PatientForm } from '../PatientForm';

// ─── Helpers ──────────────────────────────────────────────────────────────────

function makeSession() {
  return {
    data: { accessToken: 'tok', refreshToken: 'ref', user: { role: 'admin' } },
    status: 'authenticated',
  };
}

function setupMocks(mutateAsync: Mock = vi.fn().mockResolvedValue(null)) {
  (useSession as Mock).mockReturnValue(makeSession());
  // 既定: 位置を求める問い合わせは返ってこない (調べている途中のまま)。
  (useGeocode as Mock).mockReturnValue({ mutate: vi.fn() });
  // W-7: 選択拠点名の解決に使うため combobox の option id と一致させて offices を返す。
  (useOffices as Mock).mockReturnValue({
    offices: [
      { id: 'office-uuid-1', name: '稲毛拠点' },
      { id: 'office-uuid-2', name: '都賀拠点' },
    ],
    isLoading: false,
  });
  (useResolveOffice as Mock).mockReturnValue({
    mutateAsync,
    isPending: false,
  });
  const addAreaCity = vi.fn().mockResolvedValue({
    office_id: 'office-uuid-1',
    city_id: 'city-1',
    city_name: '千葉市美浜区',
  });
  const dismissArea = vi.fn().mockResolvedValue(undefined);
  (useAddOfficeAreaCity as Mock).mockReturnValue({ mutateAsync: addAreaCity, isPending: false });
  (useDismissAreaPrompt as Mock).mockReturnValue({ mutateAsync: dismissArea, isPending: false });
  return { addAreaCity, dismissArea };
}

/** 稼働中のときに必須の 3 つ (保険・訪問看護区分・主担当拠点) のうち、空の欄を選ぶ。 */
function fillRequired() {
  const fill = (el: HTMLElement, value: string) => {
    if ((el as HTMLSelectElement).value === '') fireEvent.change(el, { target: { value } });
  };
  act(() => {
    fill(screen.getByLabelText(/保険区分/), 'medical');
    fill(screen.getByTestId('visit-category-select'), 'psychiatric');
    fill(screen.getByTestId('office-combobox'), '11111111-1111-4111-8111-111111111111');
  });
}

/** resolve 結果に W-7 の matched_city を含めたモック値を作る。 */
function noneWithCity(overrides: Record<string, unknown> = {}) {
  return {
    office_id: null,
    office_name: null,
    matched_city_id: 'city-1',
    confidence: 'none',
    matched_city: { id: 'city-1', name: '千葉市美浜区', prefecture: '千葉県' },
    prompt_dismissed: false,
    ...overrides,
  };
}

/** 発火4条件を揃える: 住所入力→resolve(none+city)→拠点を手動選択。callout を出す。 */
async function renderWithCalloutFired(_mutateAsync: Mock) {
  render(<PatientForm onSubmit={vi.fn()} />);
  const addressInput = screen.getByTestId('insurance-address-input');
  act(() => {
    fireEvent.change(addressInput, { target: { value: '千葉県千葉市美浜区' } });
  });
  await flushDebounceAndMutation();
  // 拠点を手動選択 (officeMode='manual' かつ値あり)
  const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
  act(() => {
    fireEvent.change(combobox, { target: { value: 'office-uuid-1' } });
  });
}

/** fake timer 環境で debounce + async mutation を flush するユーティリティ */
async function flushDebounceAndMutation(ms = 700) {
  // 1. タイマーを進めて setTimeout callback を実行キューに積む
  act(() => {
    vi.advanceTimersByTime(ms);
  });
  // 2. Promise マイクロタスクを複数ラウンド flush
  await act(async () => {
    await Promise.resolve();
  });
  await act(async () => {
    await Promise.resolve();
  });
}

// ─── Tests ────────────────────────────────────────────────────────────────────

describe('PatientForm — W12-FE 住所→拠点自動判定', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.runOnlyPendingTimers();
    vi.useRealTimers();
  });

  it('1. 初期 (空住所) → resolve が呼ばれない', async () => {
    const mutateAsync = vi.fn();
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    await flushDebounceAndMutation();

    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('2. 住所入力 → debounce 600ms 後に resolve が呼ばれる', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: null,
      office_name: null,
      matched_city_id: null,
      confidence: 'none',
    });
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    const addressInput = screen.getByTestId('insurance-address-input');

    act(() => {
      fireEvent.change(addressInput, { target: { value: '千葉県千葉市稲毛区' } });
    });

    // 400ms 未満ではまだ呼ばれない
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(mutateAsync).not.toHaveBeenCalled();

    // 残り分進めて flush
    await flushDebounceAndMutation(300);

    expect(mutateAsync).toHaveBeenCalledWith('千葉県千葉市稲毛区');
  });

  it('3. confidence="exact" → 自動判定バッジが表示される', async () => {
    const officeId = 'aaaaaaaa-0000-0000-0000-000000000001';
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: officeId,
      office_name: '稲毛拠点',
      matched_city_id: 'cccccccc-0000-0000-0000-000000000001',
      confidence: 'exact',
    });
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    const addressInput = screen.getByTestId('insurance-address-input');

    act(() => {
      fireEvent.change(addressInput, { target: { value: '千葉県千葉市稲毛区穴川' } });
    });

    await flushDebounceAndMutation();

    // 自動判定バッジが表示される
    const badge = screen.getByText(
      (text) => text.includes('稲毛拠点') && text.includes('自動判定'),
    );
    expect(badge).toBeInTheDocument();
    expect(badge.textContent).toContain('exact');
  });

  it('4. confidence="none" → 警告が表示され primary_office_id は空のまま', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: null,
      office_name: null,
      matched_city_id: null,
      confidence: 'none',
    });
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    const addressInput = screen.getByTestId('insurance-address-input');

    act(() => {
      fireEvent.change(addressInput, { target: { value: '北海道札幌市' } });
    });

    await flushDebounceAndMutation();

    // エリア外警告が表示される
    const warning = screen.getByText((text) => text.includes('拠点エリア外'));
    expect(warning).toBeInTheDocument();

    // OfficeCombobox の値は空のまま
    const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
    expect(combobox.value).toBe('');
  });

  // ─── Wave 18 Codex-fix 軽-1: requires_multiple_staff checkbox round-trip ───
  // BE migration 0024 で追加された患者単位の「2 名同行必須」フラグが
  // PatientForm から正しく送られているかを担保する。

  it('6. requires_multiple_staff: 既定 false でレンダーされる', async () => {
    setupMocks();

    render(<PatientForm onSubmit={vi.fn()} />);

    const checkbox = screen.getByTestId('requires-multiple-staff-checkbox') as HTMLInputElement;
    expect(checkbox).toBeInTheDocument();
    expect(checkbox.checked).toBe(false);
  });

  it('7. requires_multiple_staff: toggle で onChange が反応する', async () => {
    setupMocks();

    render(<PatientForm onSubmit={vi.fn()} />);

    const checkbox = screen.getByTestId('requires-multiple-staff-checkbox') as HTMLInputElement;
    expect(checkbox.checked).toBe(false);

    act(() => {
      fireEvent.click(checkbox);
    });

    expect(checkbox.checked).toBe(true);

    // 再 toggle で false に戻る
    act(() => {
      fireEvent.click(checkbox);
    });
    expect(checkbox.checked).toBe(false);
  });

  it('8. requires_multiple_staff: form submit ペイロードに含まれる', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<PatientForm onSubmit={onSubmit} />);

    // 必須フィールド (code / name) を入力する
    // Field コンポーネントは label の中に span (* マーカー含む) を入れているため、
    // テキスト一致は完全一致ではなく部分一致 (regex) で安全に取る。
    const codeInput = screen.getByLabelText(/患者コード/) as HTMLInputElement;
    const nameInput = screen.getByLabelText(/氏名/) as HTMLInputElement;
    act(() => {
      fireEvent.change(codeInput, { target: { value: 'P-9999' } });
      fireEvent.change(nameInput, { target: { value: 'テスト患者' } });
    });

    // checkbox をチェック
    const checkbox = screen.getByTestId('requires-multiple-staff-checkbox') as HTMLInputElement;
    act(() => {
      fireEvent.click(checkbox);
    });
    expect(checkbox.checked).toBe(true);

    // submit
    fillRequired();
    const submitBtn = screen.getByRole('button', { name: '保存' });
    await act(async () => {
      fireEvent.click(submitBtn);
    });
    // RHF の async validation を flush
    await flushDebounceAndMutation(0);
    await act(async () => {
      await Promise.resolve();
    });

    expect(onSubmit).toHaveBeenCalled();
    const submittedValues = onSubmit.mock.calls[0]?.[0] as
      | { requires_multiple_staff?: boolean }
      | undefined;
    expect(submittedValues?.requires_multiple_staff).toBe(true);
  });

  // ─── S1: 訪問看護区分 + カイポケ サービス内容の上書き ─────────────────────
  // 設計 docs/plans/kaipoke-service-content-design.md §1-1。
  // 区分 (精神科/一般) はカイポケ「サービス内容」のベースを決めるため、
  // フォームから入力でき、保存 payload に載ることを固定する。

  it('10. 訪問看護区分: 新規は未選択で始まる (選び忘れに気づけるように)', async () => {
    setupMocks();

    render(<PatientForm onSubmit={vi.fn()} />);

    const select = screen.getByTestId('visit-category-select') as HTMLSelectElement;
    expect(select).toBeInTheDocument();
    expect(select.value).toBe('');
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['', 'psychiatric', 'general']);
  });

  it('11. 訪問看護区分: 「一般」に変更すると submit ペイロードに載る', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<PatientForm onSubmit={onSubmit} />);

    const nameInput = screen.getByLabelText(/氏名/) as HTMLInputElement;
    const select = screen.getByTestId('visit-category-select') as HTMLSelectElement;
    act(() => {
      fireEvent.change(nameInput, { target: { value: 'テスト患者' } });
      fireEvent.change(select, { target: { value: 'general' } });
    });
    expect(select.value).toBe('general');

    fillRequired();
    const submitBtn = screen.getByRole('button', { name: '保存' });
    await act(async () => {
      fireEvent.click(submitBtn);
    });
    await flushDebounceAndMutation(0);
    await act(async () => {
      await Promise.resolve();
    });

    expect(onSubmit).toHaveBeenCalled();
    const submitted = onSubmit.mock.calls[0]?.[0] as { visit_category?: string } | undefined;
    expect(submitted?.visit_category).toBe('general');
  });

  it('12. 詳細設定: サービス内容の上書きが submit ペイロードに載る', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<PatientForm onSubmit={onSubmit} />);

    const nameInput = screen.getByLabelText(/氏名/) as HTMLInputElement;
    const override = screen.getByTestId('kaipoke-service-content-input') as HTMLInputElement;
    act(() => {
      fireEvent.change(nameInput, { target: { value: 'テスト患者' } });
      fireEvent.change(override, { target: { value: '精神基本療養費Ⅲ・正看' } });
    });

    fillRequired();
    const submitBtn = screen.getByRole('button', { name: '保存' });
    await act(async () => {
      fireEvent.click(submitBtn);
    });
    await flushDebounceAndMutation(0);
    await act(async () => {
      await Promise.resolve();
    });

    expect(onSubmit).toHaveBeenCalled();
    const submitted = onSubmit.mock.calls[0]?.[0] as
      | { kaipoke_service_content?: string | null }
      | undefined;
    expect(submitted?.kaipoke_service_content).toBe('精神基本療養費Ⅲ・正看');
  });

  it('13. 詳細設定: 上書きが空欄なら null (自動判定に任せる)', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<PatientForm onSubmit={onSubmit} />);

    const nameInput = screen.getByLabelText(/氏名/) as HTMLInputElement;
    act(() => {
      fireEvent.change(nameInput, { target: { value: 'テスト患者' } });
    });

    fillRequired();
    const submitBtn = screen.getByRole('button', { name: '保存' });
    await act(async () => {
      fireEvent.click(submitBtn);
    });
    await flushDebounceAndMutation(0);
    await act(async () => {
      await Promise.resolve();
    });

    const submitted = onSubmit.mock.calls[0]?.[0] as
      | { kaipoke_service_content?: string | null }
      | undefined;
    expect(submitted?.kaipoke_service_content).toBeNull();
  });

  // ─── Phase G-86: 患者コードの自動採番 (必須→任意) ───────────────────────────
  // code 空 (未入力) でも氏名さえあれば form validation が通り submit できる。
  // backend は空 code を自動採番する契約。

  it('9. 患者コード空でも氏名があれば submit できる (自動採番)', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(<PatientForm onSubmit={onSubmit} />);

    // 氏名のみ入力 (患者コードは空のまま)。
    const nameInput = screen.getByLabelText(/氏名/) as HTMLInputElement;
    act(() => {
      fireEvent.change(nameInput, { target: { value: 'テスト患者' } });
    });

    // 患者コードが空であることを確認。
    const codeInput = screen.getByLabelText(/患者コード/) as HTMLInputElement;
    expect(codeInput.value).toBe('');

    fillRequired();
    const submitBtn = screen.getByRole('button', { name: '保存' });
    await act(async () => {
      fireEvent.click(submitBtn);
    });
    await flushDebounceAndMutation(0);
    await act(async () => {
      await Promise.resolve();
    });

    // validation を通過し onSubmit が呼ばれる (code 空でブロックされない)。
    expect(onSubmit).toHaveBeenCalled();
  });

  // ─── カイポケへの送信に要る項目 (kaipoke-send-required-fields-design-2026-12-24 §A) ───

  async function saveWithName() {
    act(() => {
      fireEvent.change(screen.getByLabelText(/氏名/), { target: { value: 'テスト患者' } });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '保存' }));
    });
    await flushDebounceAndMutation(0);
  }

  it('必須: 稼働中で保険・訪問看護区分・主担当拠点が空なら保存せず、欄ごとに出す', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<PatientForm onSubmit={onSubmit} />);

    await saveWithName();

    expect(onSubmit).not.toHaveBeenCalled();
    for (const label of ['保険', '訪問看護区分', '主担当拠点']) {
      expect(
        screen.getByText(`${label}を選んでください（カイポケへの送信に要ります）`),
      ).toBeInTheDocument();
    }
  });

  it('必須: 相談中なら 3 つとも空のまま保存でき、訪問看護区分は送らない', async () => {
    setupMocks();
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<PatientForm onSubmit={onSubmit} />);
    act(() => {
      fireEvent.change(screen.getByLabelText(/^(状態|ステータス)/), {
        target: { value: 'pending' },
      });
    });

    await saveWithName();

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const submitted = onSubmit.mock.calls[0]?.[0] as PatientFormValues;
    const body = JSON.parse(
      JSON.stringify(patientCreateSchema.parse(prepareFormPayload(submitted))),
    ) as Record<string, unknown>;
    expect(body.status).toBe('pending');
    expect(body).not.toHaveProperty('visit_category');
  });

  it('5. ユーザー手動選択後は住所変更で auto-set されない', async () => {
    const officeId = 'bbbbbbbb-0000-0000-0000-000000000002';
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: officeId,
      office_name: '都賀拠点',
      matched_city_id: 'dddddddd-0000-0000-0000-000000000002',
      confidence: 'fuzzy',
    });
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    // ユーザーが手動で選択
    const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
    act(() => {
      fireEvent.change(combobox, { target: { value: 'office-uuid-1' } });
    });

    // 「自動判定に戻す」リンクが表示されることを確認
    expect(screen.getByText('自動判定に戻す')).toBeInTheDocument();

    // 住所を変更して debounce 経過
    const addressInput = screen.getByTestId('insurance-address-input');
    act(() => {
      fireEvent.change(addressInput, { target: { value: '千葉県千葉市若葉区' } });
    });

    await flushDebounceAndMutation();

    // resolve は呼ばれているが、手動選択値が上書きされない
    expect(mutateAsync).toHaveBeenCalledWith('千葉県千葉市若葉区');
    // combobox はユーザー手動選択の値のまま
    expect(combobox.value).toBe('office-uuid-1');
  });

  // ─── W-6 項目4: 編集ページの拠点自動上書きバグ修正 ──────────────────────────

  it('項目4: 編集モード (primary_office_id 既設定) は manual 初期化で住所 watch が上書きしない', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: 'office-uuid-1',
      office_name: '稲毛拠点',
      matched_city_id: 'cccccccc-0000-0000-0000-000000000001',
      confidence: 'exact',
    });
    setupMocks(mutateAsync);

    render(
      <PatientForm
        onSubmit={vi.fn()}
        defaultValues={{
          ...emptyPatientFormValues,
          name: '既存 患者',
          insurance_address: '千葉県千葉市稲毛区',
          address: '千葉県千葉市稲毛区',
          primary_office_id: 'office-uuid-2',
        }}
      />,
    );

    // 編集モードは manual 初期化 → 最初から「自動判定に戻す」リンクが出る。
    expect(screen.getByText('自動判定に戻す')).toBeInTheDocument();

    // 住所 watch の初回発火で resolve は走るが、手動設定済みの拠点は上書きされない。
    await flushDebounceAndMutation();
    expect(mutateAsync).toHaveBeenCalled();
    const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
    expect(combobox.value).toBe('office-uuid-2');
  });

  it('項目4: 新規作成 (defaultValues 無し) は auto 初期化で住所から自動セットされる', async () => {
    const mutateAsync = vi.fn().mockResolvedValue({
      office_id: 'office-uuid-1',
      office_name: '稲毛拠点',
      matched_city_id: 'cccccccc-0000-0000-0000-000000000001',
      confidence: 'exact',
    });
    setupMocks(mutateAsync);

    render(<PatientForm onSubmit={vi.fn()} />);

    // 手動選択していないので「自動判定に戻す」は出ない (= auto)。
    expect(screen.queryByText('自動判定に戻す')).not.toBeInTheDocument();

    const addressInput = screen.getByTestId('insurance-address-input');
    act(() => {
      fireEvent.change(addressInput, { target: { value: '千葉県千葉市稲毛区穴川' } });
    });
    await flushDebounceAndMutation();

    // auto なので resolve 結果で自動セットされる。
    const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
    expect(combobox.value).toBe('office-uuid-1');
  });

  // ─── 2026-08-11: 「訪問条件」への同住所紐付け / NGスタッフ統合 ────────────────

  describe('訪問条件セクション統合', () => {
    it('patientId あり → 同住所紐付け / NGスタッフ が「訪問条件」Card の中に embedded で並ぶ', () => {
      setupMocks();

      render(<PatientForm onSubmit={vi.fn()} patientId="patient-0001" />);

      const visitConditionCard = screen
        .getByRole('heading', { level: 2, name: '訪問条件' })
        .closest('[data-testid="card"]') as HTMLElement;
      expect(visitConditionCard).not.toBeNull();

      const scoped = within(visitConditionCard);
      const sameAddress = scoped.getByTestId('same-address-links-section');
      const ngStaff = scoped.getByTestId('patient-ng-staff-section');

      // 患者 ID が伝搬し、embedded (Card 二重描画なし) で描かれる。
      expect(sameAddress).toHaveAttribute('data-patient-id', 'patient-0001');
      expect(sameAddress).toHaveAttribute('data-embedded', 'true');
      expect(ngStaff).toHaveAttribute('data-patient-id', 'patient-0001');
      expect(ngStaff).toHaveAttribute('data-embedded', 'true');

      // 並び順は「同住所紐付け → NGスタッフ」を維持。
      expect(sameAddress.compareDocumentPosition(ngStaff)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    });

    it('patientId なし (新規作成) → 両セクションとも描画されない', () => {
      setupMocks();

      render(<PatientForm onSubmit={vi.fn()} />);

      expect(screen.queryByTestId('same-address-links-section')).not.toBeInTheDocument();
      expect(screen.queryByTestId('patient-ng-staff-section')).not.toBeInTheDocument();
    });
  });

  // ─── W-7: 地域ルールの学習 (未カバー地域の呼びかけ) ──────────────────────────

  describe('W-7 地域ルール呼びかけ', () => {
    it('発火4条件が揃うと callout が表示される', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity());
      setupMocks(mutateAsync);

      await renderWithCalloutFired(mutateAsync);

      const callout = screen.getByTestId('region-rule-callout');
      expect(callout).toBeInTheDocument();
      expect(callout.textContent).toContain('千葉市美浜区');
      expect(callout.textContent).toContain('稲毛拠点');
    });

    it('confidence=exact なら callout は出ない', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(
        noneWithCity({
          confidence: 'exact',
          office_id: 'office-uuid-1',
          office_name: '稲毛拠点',
        }),
      );
      setupMocks(mutateAsync);

      render(<PatientForm onSubmit={vi.fn()} />);
      const addressInput = screen.getByTestId('insurance-address-input');
      act(() => {
        fireEvent.change(addressInput, { target: { value: '千葉県千葉市稲毛区' } });
      });
      await flushDebounceAndMutation();
      const combobox = screen.getByTestId('office-combobox') as HTMLSelectElement;
      act(() => {
        fireEvent.change(combobox, { target: { value: 'office-uuid-1' } });
      });

      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });

    it('prompt_dismissed=true なら callout は出ない', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity({ prompt_dismissed: true }));
      setupMocks(mutateAsync);

      await renderWithCalloutFired(mutateAsync);

      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });

    it('matched_city=null なら callout は出ない', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity({ matched_city: null }));
      setupMocks(mutateAsync);

      await renderWithCalloutFired(mutateAsync);

      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });

    it('拠点未選択なら callout は出ない (手動選択していない)', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity());
      setupMocks(mutateAsync);

      render(<PatientForm onSubmit={vi.fn()} />);
      const addressInput = screen.getByTestId('insurance-address-input');
      act(() => {
        fireEvent.change(addressInput, { target: { value: '千葉県千葉市美浜区' } });
      });
      await flushDebounceAndMutation();

      // 拠点を選んでいない → 発火しない
      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });

    it('[担当地域に登録する] → area-cities mutation が呼ばれ callout が消える', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity());
      const { addAreaCity } = setupMocks(mutateAsync);

      await renderWithCalloutFired(mutateAsync);
      expect(screen.getByTestId('region-rule-callout')).toBeInTheDocument();

      const registerBtn = screen.getByTestId('region-rule-register');
      await act(async () => {
        fireEvent.click(registerBtn);
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(addAreaCity).toHaveBeenCalledWith({ officeId: 'office-uuid-1', cityId: 'city-1' });
      expect(toast.success as Mock).toHaveBeenCalled();
      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });

    it('[今回だけ] → dismissals mutation が呼ばれ callout が消える', async () => {
      const mutateAsync = vi.fn().mockResolvedValue(noneWithCity());
      const { dismissArea } = setupMocks(mutateAsync);

      await renderWithCalloutFired(mutateAsync);
      expect(screen.getByTestId('region-rule-callout')).toBeInTheDocument();

      const dismissBtn = screen.getByTestId('region-rule-dismiss');
      await act(async () => {
        fireEvent.click(dismissBtn);
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(dismissArea).toHaveBeenCalledWith('city-1');
      expect(screen.queryByTestId('region-rule-callout')).not.toBeInTheDocument();
    });
  });
  // ─── 住所 2 つ (設計 2026-10-22・モック patient-two-addresses-mock) ──────────

  describe('住所 2 つ (保険証の住所・実際の訪問先)', () => {
    const INSURANCE = '千葉県千葉市花見川区こてはし台9-9-9';
    const VISIT = '千葉県千葉市稲毛区園生町99-9';

    function sameButton() {
      return screen.getByRole('button', { name: '保険証の住所と同じ' });
    }
    function separateButton() {
      return screen.getByRole('button', { name: '別の場所' });
    }
    function typeInto(testId: string, value: string) {
      act(() => {
        fireEvent.change(screen.getByTestId(testId), { target: { value } });
      });
    }
    async function submitAndGetValues(onSubmit: Mock): Promise<PatientFormValues> {
      fillRequired();
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '保存' }));
      });
      await flushDebounceAndMutation(0);
      expect(onSubmit).toHaveBeenCalled();
      return onSubmit.mock.calls[0]?.[0] as PatientFormValues;
    }

    it('既定は「保険証の住所と同じ」・カード名は「住所」・計算は訪問先でと知らせる', () => {
      setupMocks();
      render(<PatientForm onSubmit={vi.fn()} />);

      expect(screen.getByRole('heading', { level: 2, name: '住所' })).toBeInTheDocument();
      expect(screen.queryByRole('heading', { level: 2, name: '連絡先' })).not.toBeInTheDocument();
      expect(sameButton()).toHaveAttribute('aria-pressed', 'true');
      expect(separateButton()).toHaveAttribute('aria-pressed', 'false');
      expect(screen.getByTestId('visit-same-pane')).toBeInTheDocument();
      expect(screen.queryByTestId('address-input')).not.toBeInTheDocument();
      expect(
        screen.getByText('レセプトに使う住所です。カイポケと同じ住所を入れます。'),
      ).toBeInTheDocument();
      expect(screen.getByText(/移動時間、ならし、地図のリンクは/)).toBeInTheDocument();
    });

    /** 「こてはし台」を含む住所だけ位置が見つかる。 */
    function mockGeocode() {
      (useGeocode as Mock).mockReturnValue({
        mutate: (
          req: { address: string },
          cb: { onSuccess: (r: unknown) => void; onError: (e: Error) => void },
        ) => {
          if (req.address.includes('こてはし台')) {
            cb.onSuccess({ lat: 35.6712, lng: 140.0712, cached: true, address_hash: 'h' });
          } else {
            cb.onError(new Error('404'));
          }
        },
      });
    }
    function position() {
      return screen.getByTestId('visit-same-position').textContent ?? '';
    }
    async function clickSave() {
      fillRequired();
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '保存' }));
      });
      await flushDebounceAndMutation(0);
    }
    function typeName() {
      act(() => {
        fireEvent.change(screen.getByLabelText(/氏名/), { target: { value: 'テスト患者' } });
      });
    }
    const INSURANCE_READ = {
      id: '11111111-1111-4111-8111-111111111111',
      code: 'P901',
      name: '青木 一郎',
      status: 'active',
      visit_category: 'psychiatric',
      special_week_active: [],
      ng_staff_count: 0,
      created_at: '2026-10-22T00:00:00Z',
      updated_at: '2026-10-22T00:00:00Z',
    };

    it('「同じ」: 保険証の住所を打ち直すと表示が追従し、位置が決まるまでは古い位置を見せない', async () => {
      setupMocks();
      mockGeocode();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(<PatientForm onSubmit={onSubmit} />);

      expect(screen.getByTestId('visit-same-pane').textContent).toContain('保険証の住所が空です');

      typeInto('insurance-address-input', INSURANCE);
      expect(screen.getByTestId('visit-same-pane').textContent).toContain(INSURANCE);
      expect(position()).toContain('位置が未確定（調べています…）');
      await flushDebounceAndMutation(900);
      expect(position()).toContain('位置 35.6712・140.0712（住所から自動）');
      const link = within(screen.getByTestId('visit-same-pane')).getByRole('link', {
        name: '地図で見る',
      });
      expect(link.getAttribute('href')).toContain(encodeURIComponent(INSURANCE));

      // 打ち直した直後は、前の住所の位置を「住所から自動」と出さない。
      typeInto('insurance-address-input', `${INSURANCE} グリーンハイツ101`);
      expect(screen.getByTestId('visit-same-pane').textContent).toContain(
        `${INSURANCE} グリーンハイツ101`,
      );
      expect(position()).toContain('位置が未確定（調べています…）');
      await flushDebounceAndMutation(900);
      expect(position()).toContain('（住所から自動）');

      typeName();
      await clickSave();
      expect(onSubmit).toHaveBeenCalledTimes(1);
      const values = onSubmit.mock.calls[0]?.[0] as PatientFormValues;
      expect(prepareFormPayload(values)).toMatchObject({
        insurance_address: `${INSURANCE} グリーンハイツ101`,
        address: `${INSURANCE} グリーンハイツ101`,
        visit_same_as_insurance: true,
        lat: 35.6712,
        lng: 140.0712,
      });
    });

    it('「同じ」: 位置が見つからないと lat/lng を空にして「未確定」と出し、保存を止める', async () => {
      setupMocks();
      mockGeocode();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(
        <PatientForm
          onSubmit={onSubmit}
          defaultValues={patientReadToFormValues({
            ...INSURANCE_READ,
            insurance_address: INSURANCE,
            visit_same_as_insurance: true,
            address: INSURANCE,
            lat: 35.6712,
            lng: 140.0712,
          } as unknown as PatientRead)}
        />,
      );
      expect(position()).toContain('（住所から自動）');

      typeInto('insurance-address-input', '千葉県どこにもない町1-2-3');
      await flushDebounceAndMutation(900);
      expect(position()).toContain('位置が未確定（見つかりませんでした）');

      await clickSave();
      expect(onSubmit).not.toHaveBeenCalled();
      expect(screen.getByTestId('same-position-block').textContent).toContain(
        '保険証の住所の位置が決まっていません',
      );
      // 「別の場所」にすると止まらない (別の場所の緯度・経度で送れる)。lat/lng は空になっている。
      act(() => {
        fireEvent.click(separateButton());
      });
      expect(screen.queryByTestId('same-position-block')).not.toBeInTheDocument();
      await clickSave();
      expect(onSubmit).toHaveBeenCalledTimes(1);
      const values = onSubmit.mock.calls[0]?.[0] as PatientFormValues;
      expect(prepareFormPayload(values).lat).toBeUndefined();
    });

    it('「同じ」: 位置を調べている途中は保存を止め、決まったら送れる', async () => {
      setupMocks();
      mockGeocode();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(<PatientForm onSubmit={onSubmit} />);
      typeName();
      typeInto('insurance-address-input', INSURANCE);

      await clickSave();
      expect(onSubmit).not.toHaveBeenCalled();
      expect(screen.getByTestId('same-position-block').textContent).toContain(
        '少し待ってから、もう一度押してください',
      );

      await flushDebounceAndMutation(900);
      expect(screen.queryByTestId('same-position-block')).not.toBeInTheDocument();
      await clickSave();
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    it('別 → 同じ: 別の場所の位置は送らず、保険証の住所の位置が決まるまで保存を止める', async () => {
      setupMocks();
      mockGeocode();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(
        <PatientForm
          onSubmit={onSubmit}
          defaultValues={patientReadToFormValues({
            ...INSURANCE_READ,
            insurance_address: INSURANCE,
            visit_same_as_insurance: false,
            address: VISIT,
            lat: 35.6461,
            lng: 140.1093,
          } as unknown as PatientRead)}
        />,
      );
      act(() => {
        fireEvent.click(sameButton());
      });
      expect(position()).toContain('位置が未確定（調べています…）');
      await clickSave();
      expect(onSubmit).not.toHaveBeenCalled();

      await flushDebounceAndMutation(900);
      expect(position()).toContain('位置 35.6712・140.0712（住所から自動）');
      await clickSave();
      expect(onSubmit).toHaveBeenCalledTimes(1);
      const values = onSubmit.mock.calls[0]?.[0] as PatientFormValues;
      expect(prepareFormPayload(values)).toMatchObject({
        address: INSURANCE,
        visit_same_as_insurance: true,
        lat: 35.6712,
        lng: 140.0712,
      });
    });

    it('同じ → 別: 訪問先の欄は今の住所と位置が入った状態で始まる (開いたままの保存は止めない)', async () => {
      setupMocks();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(
        <PatientForm
          onSubmit={onSubmit}
          defaultValues={patientReadToFormValues({
            ...INSURANCE_READ,
            insurance_address: INSURANCE,
            visit_same_as_insurance: true,
            address: INSURANCE,
            lat: 35.6712,
            lng: 140.0712,
          } as unknown as PatientRead)}
        />,
      );
      // 開いた時点の位置は、その住所の位置として決まっている → そのまま保存できる。
      await clickSave();
      expect(onSubmit).toHaveBeenCalledTimes(1);

      act(() => {
        fireEvent.click(separateButton());
      });
      expect((screen.getByTestId('address-input') as HTMLInputElement).value).toBe(INSURANCE);
      await clickSave();
      const values = onSubmit.mock.calls[1]?.[0] as PatientFormValues;
      expect(Number(values.lat)).toBe(35.6712);
      expect(Number(values.lng)).toBe(140.0712);
    });

    it('「別の場所」: 訪問先の住所の欄が出て、入れた訪問先がそのまま送られる', async () => {
      setupMocks();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(<PatientForm onSubmit={onSubmit} />);
      typeName();
      typeInto('insurance-address-input', INSURANCE);

      act(() => {
        fireEvent.click(separateButton());
      });
      expect(separateButton()).toHaveAttribute('aria-pressed', 'true');
      expect(screen.queryByTestId('visit-same-pane')).not.toBeInTheDocument();
      expect(screen.getByTestId('visit-separate-pane')).toBeInTheDocument();
      expect(
        screen.getByText(/空のまま保存すると「保険証の住所と同じ」に戻ります/),
      ).toBeInTheDocument();

      typeInto('address-input', VISIT);
      const values = await submitAndGetValues(onSubmit);
      expect(prepareFormPayload(values)).toMatchObject({
        insurance_address: INSURANCE,
        address: VISIT,
        visit_same_as_insurance: false,
      });
    });

    it('同じ → 別 → 訪問先を空にして保存すると「同じ」に戻って送られる', async () => {
      setupMocks();
      const onSubmit = vi.fn().mockResolvedValue(undefined);
      render(<PatientForm onSubmit={onSubmit} />);
      typeName();
      typeInto('insurance-address-input', INSURANCE);
      act(() => {
        fireEvent.click(separateButton());
      });
      expect((screen.getByTestId('address-input') as HTMLInputElement).value).toBe(INSURANCE);
      typeInto('address-input', '');

      const values = await submitAndGetValues(onSubmit);
      expect(prepareFormPayload(values)).toMatchObject({
        insurance_address: INSURANCE,
        address: INSURANCE,
        visit_same_as_insurance: true,
      });
    });

    it('編集: 応答が「別の場所」なら切り替えも別で開き、同じ→別で元の訪問先に戻る', () => {
      setupMocks();
      const read = {
        id: '11111111-1111-4111-8111-111111111111',
        code: 'P902',
        name: '山田 花子',
        status: 'active',
        visit_category: 'psychiatric',
        insurance_address: INSURANCE,
        visit_same_as_insurance: false,
        address: VISIT,
        lat: 35.6461,
        lng: 140.1093,
        special_week_active: [],
        ng_staff_count: 0,
        created_at: '2026-10-22T00:00:00Z',
        updated_at: '2026-10-22T00:00:00Z',
      } as unknown as PatientRead;
      render(<PatientForm onSubmit={vi.fn()} defaultValues={patientReadToFormValues(read)} />);

      expect(separateButton()).toHaveAttribute('aria-pressed', 'true');
      expect((screen.getByTestId('address-input') as HTMLInputElement).value).toBe(VISIT);

      act(() => {
        fireEvent.click(sameButton());
      });
      expect(screen.getByTestId('visit-same-pane').textContent).toContain(INSURANCE);
      act(() => {
        fireEvent.click(separateButton());
      });
      expect((screen.getByTestId('address-input') as HTMLInputElement).value).toBe(VISIT);
    });

    it('保険証の住所が空で訪問先だけある → 黄色で「未記入」と知らせる', () => {
      setupMocks();
      const read = {
        id: '11111111-1111-4111-8111-111111111111',
        code: 'P903',
        name: '佐藤 次郎',
        status: 'active',
        insurance_address: null,
        visit_same_as_insurance: true,
        address: VISIT,
        special_week_active: [],
        ng_staff_count: 0,
        created_at: '2026-10-22T00:00:00Z',
        updated_at: '2026-10-22T00:00:00Z',
      } as unknown as PatientRead;
      render(<PatientForm onSubmit={vi.fn()} defaultValues={patientReadToFormValues(read)} />);

      // 推測で埋めず「別の場所」扱いで開く。
      expect(separateButton()).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByTestId('insurance-address-missing').textContent).toContain(
        '保険証の住所が未記入です',
      );

      typeInto('insurance-address-input', INSURANCE);
      expect(screen.queryByTestId('insurance-address-missing')).not.toBeInTheDocument();
    });
  });
});

describe('PatientForm — 連絡先カード (contacts-phone-email-design-2026-11-05 §7)', () => {
  beforeEach(() => {
    setupMocks();
  });

  it('contacts を渡さない (管理者以外) ときはカードを出さない', () => {
    render(<PatientForm onSubmit={vi.fn()} />);
    expect(screen.queryByTestId('patient-contacts-card')).not.toBeInTheDocument();
  });

  it('住所の下に出し、ご本人の名前はフォームの氏名を使う', () => {
    const onChange = vi.fn();
    render(
      <PatientForm
        onSubmit={vi.fn()}
        defaultValues={{ ...emptyPatientFormValues, name: '見本 花子' }}
        contacts={{
          value: [
            {
              key: 'k1',
              relation: 'self',
              name: '',
              relation_note: '',
              phone: '',
              email: '',
              is_notify_target: true,
              notify_channel: 'sms',
              consent_status: 'unconfirmed',
              consent_on: null,
            },
          ],
          onChange,
          errorMessage: '連絡先を保存できませんでした。',
          onRetry: vi.fn(),
        }}
      />,
    );
    const headings = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(headings.indexOf('連絡先')).toBe(headings.indexOf('住所') + 1);
    expect((screen.getByTestId('contact-self-name-0') as HTMLInputElement).value).toBe(
      '本人（見本 花子 様）',
    );
    expect(screen.getByTestId('contacts-error')).toHaveTextContent(
      '連絡先を保存できませんでした。',
    );
    expect(screen.getByTestId('contacts-retry')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('contacts-add'));
    expect(onChange).toHaveBeenCalled();
  });
});
