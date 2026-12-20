/**
 * Patient detail page vitest unit tests (W37 Phase 3-D).
 *
 * テストケース:
 * 1. requires_multiple_staff=false → コース 1 列のみ (regression)
 * 2. requires_multiple_staff=true + slot 0/1 両方 → コース 1, コース 2 両表示
 * 3. requires_multiple_staff=true + slot 0 のみ → コース 2 = 「コース 2: 未設定」警告表示
 * 4. 編集ボタンクリックで編集画面遷移 (regression)
 * 5. requires_multiple_staff=true → ヘッダに「2 名対応」バッジ表示
 * 6. requires_multiple_staff=false → 「2 名対応」バッジ非表示
 * 12. 右上に QR の再発行ボタンが無く、「QRの管理 ›」でダイアログが開く
 * 14-15. 登録の位置のずれのお知らせは管理者だけ
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach, type Mock } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// ─── Mock next/navigation ─────────────────────────────────────────────────────
const mockPush = vi.fn();
vi.mock('next/navigation', () => ({
  useParams: vi.fn(() => ({ id: 'patient-0001' })),
  useRouter: vi.fn(() => ({ push: mockPush })),
}));

// ─── Mock next/link ───────────────────────────────────────────────────────────
vi.mock('next/link', () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => (
    <a href={href}>{children}</a>
  ),
}));

// ─── Mock next-auth ───────────────────────────────────────────────────────────
vi.mock('next-auth/react', () => ({
  useSession: vi.fn(),
}));

// ─── Mock patient query hooks ─────────────────────────────────────────────────
vi.mock('@/lib/queries/patients', () => ({
  usePatient: vi.fn(),
  usePatients: vi.fn(),
  useDeletePatient: vi.fn(),
}));

// ─── Mock patient QR query hooks ──────────────────────────────────────────────
vi.mock('@/lib/queries/patientQr', () => ({
  useRegeneratePatientQr: vi.fn(),
  usePatientQrStatus: vi.fn(),
}));

// ─── Mock patient_fixed_visits query hooks ─────────────────────────────────────
vi.mock('@/lib/queries/patient_fixed_visits', () => ({
  useFixedVisits: vi.fn(),
  useUpdateFixedVisits: vi.fn(),
  useDeleteFixedVisits: vi.fn(),
  useApplyFromWeek: vi.fn(),
  // 案Z (2026-08-09): 賢いマスタ用フック。詳細ページは readOnly なので未使用だが
  // モジュールモックには全 export が必要。
  useValidateFixedVisits: vi.fn(() => ({
    mutateAsync: vi.fn().mockResolvedValue({ warnings: [] }),
    isPending: false,
  })),
  useFixedVisitsCourseLoad: vi.fn(() => ({
    data: { course_max_minutes: 480, max_patients_per_course: 6, cells: [] },
    isLoading: false,
  })),
}));

// ─── Mock course_templates query ──────────────────────────────────────────────
vi.mock('@/lib/queries/course_templates', () => ({
  useCourseTemplates: vi.fn(),
}));

// ─── Mock offices query ───────────────────────────────────────────────────────
vi.mock('@/lib/queries/offices', () => ({
  useOffices: vi.fn(),
}));

// ─── Mock 訪問記録 (音声記録) の read hook ────────────────────────────────────
// 患者詳細に「訪問記録」カード (直近 5 件) が乗る (visit-voice-record-design §11-2)。
vi.mock('@/lib/queries/visit-recordings', () => ({
  useVisitRecordings: vi.fn(() => ({
    data: {
      items: [
        {
          id: 'rec-1',
          patient_id: 'patient-0001',
          patient_name: '山田 花子',
          staff_id: 'st-1',
          staff_name: '職員A 幸子',
          recorded_at: '2026-09-17T05:08:00Z',
          status: 'summarized',
          summary_text: '「足が重い」との訴え。',
          has_audio: true,
          reviewed_at: null,
        },
      ],
      total: 3,
    },
    isLoading: false,
  })),
  useVisitRecording: vi.fn(() => ({ data: null, isLoading: false })),
  useUpdateRecording: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
  useRetryRecording: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
  useDeleteRecording: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
  recordingAudioUrl: (id: string) => `/api/v1/visit-recordings/${id}/audio`,
}));

// ─── Mock NGスタッフ / 同住所紐付け の read hook ───────────────────────────────
// (訪問条件 Card の 2 行。他 export は実物のまま = PatientFixedVisitsPanel が使う)
vi.mock('@/lib/queries/patient_ng_staff', () => ({
  useNgStaffList: vi.fn(),
}));
vi.mock('@/lib/queries/g21', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/queries/g21')>();
  return { ...actual, useSameAddressCandidates: vi.fn() };
});

// ─── Mock 登録の位置のずれ (location-drift-align-2026-10-17) ───────────────────
vi.mock('@/lib/queries/patientLocation', () => ({
  usePatientLocationDrift: vi.fn(),
  useAlignPatientLocation: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
  useRevertPatientLocation: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
}));

// ─── Mock 連絡先 (管理者だけ・contacts-phone-email-design-2026-11-05) ─────────
vi.mock('@/lib/queries/patientContacts', () => ({
  usePatientContacts: vi.fn(() => ({
    data: [
      {
        id: 'c-1',
        sort_order: 0,
        relation: 'self',
        name: null,
        relation_note: null,
        phone: '08022223333',
        phone_display: '080-2222-3333',
        phone_kind: 'mobile',
        sms_capable: true,
        email: null,
        email_carrier: null,
        is_notify_target: true,
        notify_channel: 'sms',
        effective_channel: 'sms',
        consent_status: 'confirmed',
        consent_on: '2026-11-02',
      },
    ],
    isLoading: false,
    isError: false,
  })),
}));

// ─── Mock toast ───────────────────────────────────────────────────────────────
vi.mock('@/components/ui/sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

import { useSession } from 'next-auth/react';
import { usePatient, usePatients, useDeletePatient } from '@/lib/queries/patients';
import { usePatientQrStatus, useRegeneratePatientQr } from '@/lib/queries/patientQr';
import {
  useFixedVisits,
  useUpdateFixedVisits,
  useDeleteFixedVisits,
  useApplyFromWeek,
} from '@/lib/queries/patient_fixed_visits';
import { useCourseTemplates } from '@/lib/queries/course_templates';
import { useOffices } from '@/lib/queries/offices';
import { useNgStaffList } from '@/lib/queries/patient_ng_staff';
import { useSameAddressCandidates } from '@/lib/queries/g21';
import { usePatientLocationDrift } from '@/lib/queries/patientLocation';

import PatientDetailPage from '../page';

// PatientFixedVisitsPanel が内部で useQueries (course-templates 並列 fetch) を呼ぶため、
// QueryClientProvider で包んで描画する (retry 無効で fetch 失敗時も即 error 状態へ)。
function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <PatientDetailPage />
    </QueryClientProvider>,
  );
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

const PATIENT_ID = 'patient-0001';
const OFFICE_ID = '00000000-0000-0000-0000-000000000010';

const COURSE_TEMPLATES = [
  {
    id: 'aaaaaaaa-0000-0000-0000-000000000001',
    label: 'A',
    office_id: OFFICE_ID,
    capacity_mon: 5,
    capacity_tue: 5,
    capacity_wed: 5,
    capacity_thu: 5,
    capacity_fri: 5,
    capacity_sat: 0,
    capacity_sun: 0,
    notes: null,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
  },
  {
    id: 'bbbbbbbb-0000-0000-0000-000000000002',
    label: 'B',
    office_id: OFFICE_ID,
    capacity_mon: 3,
    capacity_tue: 3,
    capacity_wed: 3,
    capacity_thu: 3,
    capacity_fri: 3,
    capacity_sat: 0,
    capacity_sun: 0,
    notes: null,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
  },
];

function makePatient(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    id: PATIENT_ID,
    code: 'P001',
    name: 'テスト 患者',
    kana: 'テスト カンジャ',
    sex: 'male',
    status: 'active',
    address: null,
    lat: null,
    lng: null,
    insurance: 'kaigo',
    primary_office_id: OFFICE_ID,
    sex_restriction: null,
    special_weekly_pattern: false,
    requires_multiple_staff: false,
    weekly_pattern: null,
    note: null,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    deleted_at: null,
    ...overrides,
  };
}

function makeQueryResult<T>(data: T) {
  return { data, isLoading: false, isError: false, error: null };
}

function makeMutation(mutateAsyncFn: Mock = vi.fn().mockResolvedValue(undefined)) {
  return { mutateAsync: mutateAsyncFn, isPending: false, isError: false };
}

function setupMocks(
  opts: {
    patientOverrides?: Partial<Record<string, unknown>>;
    fixedVisitReads?: unknown[];
    role?: 'admin' | 'manager' | 'staff';
    ngStaff?: unknown[];
    sameAddressCandidates?: unknown[];
    locationDrift?: unknown;
  } = {},
) {
  const role = opts.role ?? 'admin';
  (useSession as Mock).mockReturnValue({
    data: { user: { role } },
    status: 'authenticated',
  });

  const patientRecord = makePatient(opts.patientOverrides ?? {});
  (usePatient as Mock).mockReturnValue(makeQueryResult(patientRecord));
  (usePatients as Mock).mockReturnValue(
    makeQueryResult({ items: [patientRecord], total: 1, page: 1, limit: 500, truncated: false }),
  );
  (useDeletePatient as Mock).mockReturnValue(makeMutation());
  (useRegeneratePatientQr as Mock).mockReturnValue(makeMutation());
  (usePatientQrStatus as Mock).mockReturnValue(
    makeQueryResult({
      version: 3,
      issued_at: '2026-10-07T03:46:51Z',
      last_scanned_at: null,
      last_scanned_staff_name: null,
      grace: [],
    }),
  );
  (useOffices as Mock).mockReturnValue({
    offices: [{ id: OFFICE_ID, name: '稲毛', address: null }],
    allOffices: [],
  });

  (useFixedVisits as Mock).mockReturnValue(makeQueryResult(opts.fixedVisitReads ?? []));
  (useUpdateFixedVisits as Mock).mockReturnValue(makeMutation());
  (useDeleteFixedVisits as Mock).mockReturnValue(makeMutation());
  (useApplyFromWeek as Mock).mockReturnValue(makeMutation());
  (useCourseTemplates as Mock).mockReturnValue(makeQueryResult(COURSE_TEMPLATES));
  (useNgStaffList as Mock).mockReturnValue(makeQueryResult(opts.ngStaff ?? []));
  (useSameAddressCandidates as Mock).mockReturnValue(
    makeQueryResult(opts.sameAddressCandidates ?? []),
  );
  (usePatientLocationDrift as Mock).mockReturnValue(makeQueryResult(opts.locationDrift ?? null));
}

// ─── Tests ────────────────────────────────────────────────────────────────────

describe('PatientDetailPage — W37 Phase 3-D', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('1. requires_multiple_staff=false → コース 2 列なし・コース 1 のみ表示 (regression)', async () => {
    setupMocks({
      patientOverrides: { requires_multiple_staff: false },
      fixedVisitReads: [
        {
          id: 'fv-001',
          patient_id: PATIENT_ID,
          weekday: 0,
          start_time: '09:00',
          duration_min: 30,
          mode: 'normal',
          course_template_id: 'aaaaaaaa-0000-0000-0000-000000000001',
          slot_index: 0,
          created_at: '2026-01-01T00:00:00',
          updated_at: '2026-01-01T00:00:00',
        },
      ],
    });

    renderPage();

    // コース 1 セルはある (「コース: A」形式)
    await waitFor(() => {
      expect(screen.getByTestId('ro-course-0')).toHaveTextContent('コース: A');
    });

    // コース 2 セルはない
    expect(screen.queryByTestId('ro-course2-0')).not.toBeInTheDocument();
    expect(screen.queryByTestId('ro-course2-missing-0')).not.toBeInTheDocument();
  });

  it('2. requires_multiple_staff=true + slot 0/1 両方 → コース 1 / コース 2 両表示', async () => {
    setupMocks({
      patientOverrides: { requires_multiple_staff: true },
      fixedVisitReads: [
        {
          id: 'fv-001',
          patient_id: PATIENT_ID,
          weekday: 0,
          start_time: '09:00',
          duration_min: 60,
          mode: 'normal',
          course_template_id: 'aaaaaaaa-0000-0000-0000-000000000001',
          slot_index: 0,
          created_at: '2026-01-01T00:00:00',
          updated_at: '2026-01-01T00:00:00',
        },
        {
          id: 'fv-002',
          patient_id: PATIENT_ID,
          weekday: 0,
          start_time: '09:00',
          duration_min: 60,
          mode: 'normal',
          course_template_id: 'bbbbbbbb-0000-0000-0000-000000000002',
          slot_index: 1,
          created_at: '2026-01-01T00:00:00',
          updated_at: '2026-01-01T00:00:00',
        },
      ],
    });

    renderPage();

    await waitFor(() => {
      expect(screen.getByTestId('ro-course1-0')).toHaveTextContent('コース 1: A');
      expect(screen.getByTestId('ro-course2-0')).toHaveTextContent('コース 2: B');
    });

    // 未設定警告は出ない
    expect(screen.queryByTestId('ro-course2-missing-0')).not.toBeInTheDocument();
  });

  it('3. requires_multiple_staff=true + slot 0 のみ → コース 2 = 未設定警告表示', async () => {
    setupMocks({
      patientOverrides: { requires_multiple_staff: true },
      fixedVisitReads: [
        {
          id: 'fv-001',
          patient_id: PATIENT_ID,
          weekday: 0,
          start_time: '09:00',
          duration_min: 30,
          mode: 'normal',
          course_template_id: 'aaaaaaaa-0000-0000-0000-000000000001',
          slot_index: 0,
          created_at: '2026-01-01T00:00:00',
          updated_at: '2026-01-01T00:00:00',
        },
      ],
    });

    renderPage();

    await waitFor(() => {
      expect(screen.getByTestId('ro-course1-0')).toHaveTextContent('コース 1: A');
      // コース 2 は「未設定」警告色表示
      expect(screen.getByTestId('ro-course2-missing-0')).toHaveTextContent('コース 2: 未設定');
    });

    // 正常なコース 2 セルはない
    expect(screen.queryByTestId('ro-course2-0')).not.toBeInTheDocument();
  });

  it('4. 編集ボタンクリックで編集画面へのリンクが正しい (regression)', () => {
    setupMocks({ patientOverrides: { requires_multiple_staff: false } });

    renderPage();

    const editLink = screen.getByRole('link', { name: '編集' });
    expect(editLink).toHaveAttribute('href', `/patients/${PATIENT_ID}/edit`);
  });

  it('5. requires_multiple_staff=true → ヘッダに「2 名対応」バッジ表示', () => {
    setupMocks({ patientOverrides: { requires_multiple_staff: true } });

    renderPage();

    expect(screen.getByTestId('badge-multiple-staff')).toBeInTheDocument();
    expect(screen.getByTestId('badge-multiple-staff')).toHaveTextContent('2 名対応');
  });

  it('6. requires_multiple_staff=false → 「2 名対応」バッジ非表示', () => {
    setupMocks({ patientOverrides: { requires_multiple_staff: false } });

    renderPage();

    expect(screen.queryByTestId('badge-multiple-staff')).not.toBeInTheDocument();
  });

  it('7. 全曜日 OFF (fixed visits 空) → 全曜日「訪問なし」表示', async () => {
    setupMocks({
      patientOverrides: { requires_multiple_staff: false },
      fixedVisitReads: [],
    });

    renderPage();

    await waitFor(() => {
      // ReadOnlyWeekGrid で 7 曜日すべて「訪問なし」
      const noVisitItems = screen.getAllByText('訪問なし');
      // normal / special の 2 タブ分、少なくとも 7 件以上 (通常タブのみ初期表示なら 7)
      expect(noVisitItems.length).toBeGreaterThanOrEqual(7);
    });
  });

  // ─── 2026-08-11: 訪問条件 Card に「同住所紐付け」行を追加 ────────────────────

  it('9. 訪問条件に「同住所紐付け」行 (氏名 + モード) が NGスタッフの隣に出る', () => {
    setupMocks({
      sameAddressCandidates: [
        { patient_id: 'p-a', patient_name: '山田 太郎', pair_mode: 'blocked' },
        { patient_id: 'p-b', patient_name: '佐藤 花子', pair_mode: 'required' },
        // 未設定 (pair_mode=null) の候補は列挙しない。
        { patient_id: 'p-c', patient_name: '未設定 三郎', pair_mode: null },
      ],
    });

    renderPage();

    expect(screen.getByText('同住所紐付け')).toBeInTheDocument();
    expect(screen.getByText('山田 太郎（ペア禁止）・佐藤 花子（ペア必須）')).toBeInTheDocument();
    expect(screen.queryByText(/未設定 三郎/)).not.toBeInTheDocument();
  });

  it('10. 同住所紐付けが 0 件なら「なし」', () => {
    setupMocks({ sameAddressCandidates: [] });

    renderPage();

    expect(screen.getByText('同住所紐付け')).toBeInTheDocument();
    // NGスタッフ / 同住所紐付け ともに 0 件 → 「なし」が 2 行ぶん出る。
    expect(screen.getAllByText('なし').length).toBeGreaterThanOrEqual(2);
  });

  it('8. requires_multiple_staff=true でも 保存ボタンなし (readOnly 確認)', () => {
    setupMocks({
      patientOverrides: { requires_multiple_staff: true },
      role: 'admin',
    });

    renderPage();

    // readOnly=true のため保存ボタンは表示されない
    expect(screen.queryByRole('button', { name: '保存' })).not.toBeInTheDocument();
  });

  it('11. 「訪問記録」カードが直近の記録と /records?patient= への導線を出す', () => {
    setupMocks({ role: 'admin' });

    renderPage();

    expect(screen.getByTestId('visit-records-card')).toBeInTheDocument();
    expect(screen.getByText('「足が重い」との訴え。')).toBeInTheDocument();
    // next/link はこのテストで素の <a> に差し替えられている (data-testid は落ちる)。
    expect(screen.getByRole('link', { name: /すべて見る/ })).toHaveAttribute(
      'href',
      '/records?patient=patient-0001',
    );
  });

  it('12. 右上に QR の再発行ボタンが無く、「QRの管理 ›」でダイアログが開く', async () => {
    setupMocks({ role: 'admin' });
    const user = userEvent.setup();

    renderPage();

    expect(screen.queryByRole('button', { name: 'QR再発行' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'QRを印刷' })).toBeInTheDocument();
    expect(screen.queryByTestId('qr-manage-dialog')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'QRの管理 ›' }));

    expect(await screen.findByTestId('qr-manage-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('qr-manage-version')).toHaveTextContent('第3版（10/7 発行）');
    // 再発行はたたまれていて、開くまで赤いボタンは出ない。
    expect(screen.queryByTestId('qr-manage-regenerate')).not.toBeInTheDocument();
  });

  it('13. 一般の権限では「QRの管理 ›」は押せない', () => {
    setupMocks({ role: 'staff' });

    renderPage();

    expect(screen.getByRole('button', { name: 'QRの管理 ›' })).toBeDisabled();
  });

  const DRIFT = { distance_m: 441, suggested_lat: 35.604, suggested_lng: 140.1, scans: 6, days: 3 };

  it('14. 管理者には登録の位置のずれのお知らせが住所に出る', () => {
    setupMocks({ role: 'admin', locationDrift: DRIFT });

    renderPage();

    expect(screen.getByTestId('location-drift-notice')).toHaveTextContent(
      '登録の位置が、実際に QR を読んだ場所と約 440m 離れています（打刻 6 回・3 日分）',
    );
    expect(usePatientLocationDrift).toHaveBeenCalledWith(PATIENT_ID, { enabled: true });
  });

  it('15. 一般の権限ではずれのお知らせを出さず、問い合わせもしない', () => {
    setupMocks({ role: 'staff', locationDrift: DRIFT });

    renderPage();

    expect(screen.queryByTestId('location-drift-notice')).not.toBeInTheDocument();
    expect(usePatientLocationDrift).toHaveBeenCalledWith(PATIENT_ID, { enabled: false });
  });

  // ─── 住所 2 つ (設計 2026-10-22・モック patient-two-addresses-mock の「詳細」) ───
  describe('住所 (保険証の住所・実際の訪問先)', () => {
    const INS = '千葉県千葉市花見川区こてはし台9-9-9';
    const VISIT = '千葉県千葉市稲毛区園生町99-9';

    function addressCard(): HTMLElement {
      return screen.getByRole('heading', { level: 2, name: '住所' }).parentElement as HTMLElement;
    }

    it('同じ: 2 行で「保険証の住所と同じ」・札なし', () => {
      setupMocks({
        patientOverrides: { insurance_address: INS, visit_same_as_insurance: true, address: INS },
      });
      renderPage();

      const card = addressCard();
      expect(card).toHaveTextContent(`保険証の住所${INS}`);
      expect(card).toHaveTextContent('実際の訪問先保険証の住所と同じ');
      expect(card.querySelector('a')?.getAttribute('href')).toContain(encodeURIComponent(INS));
      expect(screen.queryByTestId('badge-visit-separate')).not.toBeInTheDocument();
      expect(screen.queryByTestId('badge-insurance-missing')).not.toBeInTheDocument();
    });

    it('別: 訪問先の住所を出し、名前の横に「訪問先は別」', () => {
      setupMocks({
        patientOverrides: {
          insurance_address: INS,
          visit_same_as_insurance: false,
          address: VISIT,
        },
      });
      renderPage();

      const card = addressCard();
      expect(card).toHaveTextContent(`保険証の住所${INS}`);
      expect(card).toHaveTextContent(`実際の訪問先${VISIT}`);
      expect(card.querySelector('a')?.getAttribute('href')).toContain(encodeURIComponent(VISIT));
      expect(screen.getByTestId('badge-visit-separate')).toHaveTextContent('訪問先は別');
    });

    it('保険証の住所が空: 「未記入」と札を出す (訪問先は別の札は出さない)', () => {
      setupMocks({
        patientOverrides: {
          insurance_address: null,
          visit_same_as_insurance: false,
          address: VISIT,
        },
      });
      renderPage();

      const card = addressCard();
      expect(card).toHaveTextContent('保険証の住所未記入（レセプトに使う住所です）');
      expect(card).toHaveTextContent(`実際の訪問先${VISIT}`);
      expect(screen.getByTestId('badge-insurance-missing')).toHaveTextContent(
        '保険証の住所 未記入',
      );
      expect(screen.queryByTestId('badge-visit-separate')).not.toBeInTheDocument();
    });

    it('職員: 保険証の住所の行も札も出さず、訪問先だけ', () => {
      setupMocks({
        role: 'staff',
        patientOverrides: {
          insurance_address: null,
          visit_same_as_insurance: false,
          address: VISIT,
        },
      });
      renderPage();

      const card = addressCard();
      expect(card).not.toHaveTextContent('保険証の住所');
      expect(card).toHaveTextContent(`実際の訪問先${VISIT}`);
      expect(screen.queryByTestId('badge-visit-separate')).not.toBeInTheDocument();
      expect(screen.queryByTestId('badge-insurance-missing')).not.toBeInTheDocument();
      // 訪問先の地図のリンクは一般にも出す (staff-view-all-design-2026-12-20)。
      expect(within(card).getByRole('link', { name: '地図で見る' })).toHaveAttribute(
        'href',
        expect.stringContaining('google.com/maps'),
      );
    });

    it('職員: 訪問条件に NG スタッフの行を出さない (管理者だけ)', () => {
      setupMocks({ role: 'staff' });
      renderPage();
      expect(screen.queryByText('NGスタッフ')).not.toBeInTheDocument();
      expect(screen.getByText('同住所紐付け')).toBeInTheDocument();
    });
  });

  describe('連絡先 (管理者だけ)', () => {
    it('管理者: 住所の下に連絡先の表を出す', () => {
      setupMocks({ role: 'admin' });
      renderPage();
      const view = screen.getByTestId('patient-contacts-view');
      expect(view).toHaveTextContent('本人（テスト 患者 様）');
      expect(view).toHaveTextContent('080-2222-3333');
      expect(view).toHaveTextContent('携帯・SMS 可');
      expect(view).toHaveTextContent('同意 11/2 に確認');
    });

    it('職員: 連絡先を出さない', () => {
      setupMocks({ role: 'staff' });
      renderPage();
      expect(screen.queryByTestId('patient-contacts-view')).not.toBeInTheDocument();
      expect(screen.queryByRole('heading', { level: 2, name: '連絡先' })).not.toBeInTheDocument();
    });
  });
});
