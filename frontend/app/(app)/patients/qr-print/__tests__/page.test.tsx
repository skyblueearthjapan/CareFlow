/**
 * QR 印刷ビューの vitest テスト.
 *
 * A4 1 枚 = A5 横カード 2 面 (2026-09-18 お客様要望) の構造を検証する。
 * 1. RBAC: staff は /dashboard へリダイレクト
 * 2. 個別モード: シート 1 枚・カード 1 面 + QR レンダ
 * 3. 一括モード: 選択 3 名 → シート 2 枚・カード 3 面 + 件数カウント
 * C. カードに お問い合わせ先 + ロゴが出る / 「訪問介護」表記が無い
 * P. カードに拠点名を載せない (PO 判断)
 * D. 一括で全解除すると「🖨 印刷」が disabled
 * A. 用紙 A4 1 枚 (クリアファイル用・2026-12-20) と A5 の切り替え・覚えた用紙の復元・
 *    A4 のお問い合わせ先の出し分け
 */
import * as React from 'react';
import { describe, it, expect, vi, beforeEach, type Mock } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

// ─── Mock next/navigation ─────────────────────────────────────────────────────
const mockReplace = vi.fn();
const mockGet = vi.fn();
vi.mock('next/navigation', () => ({
  useRouter: vi.fn(() => ({ replace: mockReplace, push: vi.fn() })),
  useSearchParams: vi.fn(() => ({ get: mockGet })),
}));

// ─── Mock next-auth ───────────────────────────────────────────────────────────
vi.mock('next-auth/react', () => ({ useSession: vi.fn() }));

// ─── Mock query hooks ─────────────────────────────────────────────────────────
vi.mock('@/lib/queries/patients', () => ({ usePatients: vi.fn() }));
vi.mock('@/lib/queries/offices', () => ({ useOffices: vi.fn() }));
vi.mock('@/lib/queries/patientQr', () => ({ usePatientQr: vi.fn() }));
vi.mock('@/lib/queries/businessProfile', () => ({ useBusinessProfile: vi.fn() }));

// ─── Mock qrcode.react (本物の SVG 生成は不要) ─────────────────────────────────
vi.mock('qrcode.react', () => ({
  QRCodeSVG: ({ value }: { value: string }) => <div data-testid="qrprint-qr" data-value={value} />,
}));

import { useSession } from 'next-auth/react';
import { usePatients } from '@/lib/queries/patients';
import { useOffices } from '@/lib/queries/offices';
import { usePatientQr } from '@/lib/queries/patientQr';
import { useBusinessProfile } from '@/lib/queries/businessProfile';

import QrPrintPage from '../page';

const OFFICE_ID = '00000000-0000-0000-0000-000000000010';

/**
 * mig 0089 が よりより様の DB に入れる事業所の情報 (以前 lib/qr-print-contact.ts と
 * page.tsx に直接書いていた値と同じ)。カードの見た目が変わらないことをこの値で確かめる。
 */
const SEEDED_PROFILE = {
  station_name: '訪問看護ステーション よりより',
  contact_tel: '043-215-8991',
  contact_hours: '9:00〜18:00',
  contact_days: '日曜・年末年始休暇を除く',
  logo_url: '/brand/yoriyori-logo-h.svg',
};

function makePatient(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    id: 'patient-0001',
    code: 'P001',
    name: '山田 花子',
    kana: null,
    sex: null,
    status: 'active',
    address: null,
    lat: null,
    lng: null,
    insurance: null,
    primary_office_id: OFFICE_ID,
    sex_restriction: null,
    special_weekly_pattern: null,
    requires_multiple_staff: false,
    weekly_pattern: null,
    note: null,
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    deleted_at: null,
    ...overrides,
  };
}

function setupCommon(
  opts: {
    role?: 'admin' | 'manager' | 'staff';
    mode?: 'single' | 'bulk';
    patientId?: string;
    patients?: unknown[];
    profile?: typeof SEEDED_PROFILE | Record<string, string | null>;
    /** 事業所の情報の取得状態 (既定 = 読み込み済み)。 */
    profileState?: 'loaded' | 'loading' | 'error';
    /** URL の ?paper。 */
    paper?: string;
  } = {},
) {
  const profileState = opts.profileState ?? 'loaded';
  (useBusinessProfile as Mock).mockReturnValue({
    data: profileState === 'loaded' ? (opts.profile ?? SEEDED_PROFILE) : undefined,
    isLoading: profileState === 'loading',
    isError: profileState === 'error',
  });
  const role = opts.role ?? 'admin';
  (useSession as Mock).mockReturnValue({
    data: { user: { role }, accessToken: 't', refreshToken: 'r' },
    status: 'authenticated',
  });

  mockGet.mockImplementation((key: string) => {
    if (key === 'mode') return opts.mode ?? 'single';
    if (key === 'patient') return opts.patientId ?? '';
    if (key === 'paper') return opts.paper ?? null;
    return null;
  });

  const items = opts.patients ?? [makePatient()];
  (usePatients as Mock).mockReturnValue({
    data: { items, total: items.length, page: 1, limit: 500, truncated: false },
    isLoading: false,
    isError: false,
    error: null,
  });
  (useOffices as Mock).mockReturnValue({
    offices: [{ id: OFFICE_ID, name: '稲毛', address: null }],
    allOffices: [],
  });
  (usePatientQr as Mock).mockReturnValue({
    data: { token: 'tok-abc123', version: 1 },
    isLoading: false,
    isError: false,
  });
}

describe('QrPrintPage — Phase 5-1', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it('1. staff は /dashboard へリダイレクト', () => {
    setupCommon({ role: 'staff' });
    render(<QrPrintPage />);
    expect(mockReplace).toHaveBeenCalledWith('/dashboard');
  });

  it('2. 個別モード: シート 1 枚・カード 1 面 + QR レンダ', async () => {
    setupCommon({ mode: 'single', patientId: 'patient-0001' });
    render(<QrPrintPage />);

    await waitFor(() => {
      const sheets = screen.getAllByTestId('qrprint-sheet');
      expect(sheets).toHaveLength(1);
    });
    // 下半分は白紙 = カードは 1 面だけ。
    expect(screen.getAllByTestId('qrprint-card')).toHaveLength(1);
    expect(screen.getByText('山田 花子 様')).toBeInTheDocument();
    expect(screen.getByText('印刷 1枚')).toBeInTheDocument();
    // QR が URL を符号化している。
    const qr = screen.getByTestId('qrprint-qr');
    expect(qr.getAttribute('data-value')).toContain('/q/tok-abc123');
    // 発行日 + QR バージョン印字。
    expect(screen.getByText(/QR v1/)).toBeInTheDocument();
    // 1 面だけでも切り取り線は出る (A5 に切り分けてパウチするため)。
    expect(screen.getByText(/ここで切り取り/)).toBeInTheDocument();
  });

  it('3. 一括モード: 選択 3 名 → シート 2 枚・カード 3 面 + 件数カウント', async () => {
    const patients = [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎' }),
      makePatient({ id: 'p3', code: 'P003', name: '鈴木 二郎' }),
    ];
    setupCommon({ mode: 'bulk', patients });
    render(<QrPrintPage />);

    // 3 名 = A4 2 枚 (2 面 + 1 面)。
    await waitFor(() => {
      expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(2);
    });
    expect(screen.getAllByTestId('qrprint-card')).toHaveLength(3);
    // 初期は全選択 → コンパクト行は無し。
    expect(screen.queryAllByTestId('qrprint-selrow')).toHaveLength(0);
    expect(screen.getByText('表示 3名 / 印刷 3名（A4 2枚）')).toBeInTheDocument();
    // 拠点チップ + 全選択/全解除ボタンが出る。
    expect(screen.getByText('全拠点')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '全選択' })).toBeInTheDocument();
  });

  it('C. カード: お問い合わせ先 + ロゴが各面に出る / 「訪問介護」表記は無い', async () => {
    const patients = [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎' }),
    ];
    setupCommon({ mode: 'bulk', patients });
    const { container } = render(<QrPrintPage />);

    await waitFor(() => {
      expect(screen.getAllByTestId('qrprint-card')).toHaveLength(2);
    });

    // 連絡先ブロックはカードごとに 1 つ (2 名 = 2 つ)。
    expect(screen.getAllByText('お問い合わせ先')).toHaveLength(2);
    expect(screen.getAllByText('TEL 043-215-8991')).toHaveLength(2);
    expect(screen.getAllByText('対応時間 9:00〜18:00')).toHaveLength(2);
    expect(screen.getAllByText('対応日 日曜・年末年始休暇を除く')).toHaveLength(2);
    expect(screen.getAllByText('訪問看護ステーション よりより')).toHaveLength(2);
    // ロゴは装飾 (alt="") なので src で確認する。
    expect(container.querySelectorAll('img[src$="yoriyori-logo-h.svg"]')).toHaveLength(2);

    // 「訪問介護」→「訪問看護」に統一済み。CareFlow 表記も撤去。
    expect(container.textContent).not.toContain('訪問介護');
    expect(container.textContent).not.toContain('CareFlow');
  });

  it('C2. 事業所の情報が未設定: ロゴもお問い合わせ先も載せない (別の事業所の初期状態)', async () => {
    setupCommon({
      mode: 'bulk',
      patients: [makePatient()],
      profile: {
        station_name: null,
        contact_tel: null,
        contact_hours: null,
        contact_days: null,
        logo_url: null,
      },
    });
    const { container } = render(<QrPrintPage />);

    const card = await screen.findByTestId('qrprint-card');
    expect(card.querySelector('img')).toBeNull();
    expect(card.textContent).not.toContain('お問い合わせ先');
    expect(card.textContent).not.toContain('TEL');
    expect(container.textContent).not.toContain('よりより');
    // 未設定は目立つ警告を出す (印刷自体は止めない)。
    expect(screen.getByTestId('qrprint-profile-empty')).toHaveTextContent(
      'お問い合わせ先が未設定です（設定 → 事業所の情報）',
    );
    expect(screen.getByTestId('qrprint-print')).toBeEnabled();
  });

  it('C4. 事業所の情報を読み込み中は印刷できない', async () => {
    setupCommon({ mode: 'bulk', patients: [makePatient()], profileState: 'loading' });
    render(<QrPrintPage />);
    await screen.findByTestId('qrprint-card');
    expect(screen.getByTestId('qrprint-profile-loading')).toBeInTheDocument();
    expect(screen.getByTestId('qrprint-print')).toBeDisabled();
  });

  it('C5. 事業所の情報を読み込めないときは警告を出し、印刷できない', async () => {
    setupCommon({ mode: 'bulk', patients: [makePatient()], profileState: 'error' });
    render(<QrPrintPage />);
    await screen.findByTestId('qrprint-card');
    expect(screen.getByTestId('qrprint-profile-error')).toHaveAttribute('role', 'alert');
    expect(screen.getByTestId('qrprint-print')).toBeDisabled();
    expect(screen.queryByTestId('qrprint-profile-empty')).toBeNull();
  });

  it('C6. 設定済みなら警告は出ず、印刷できる', async () => {
    setupCommon({ mode: 'bulk', patients: [makePatient()] });
    render(<QrPrintPage />);
    await screen.findByTestId('qrprint-card');
    expect(screen.queryByTestId('qrprint-profile-empty')).toBeNull();
    expect(screen.queryByTestId('qrprint-profile-error')).toBeNull();
    expect(screen.getByTestId('qrprint-print')).toBeEnabled();
  });

  it('C3. お問い合わせ先の設定画面へ行ける', async () => {
    setupCommon({ mode: 'bulk', patients: [makePatient()] });
    render(<QrPrintPage />);
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-contact-settings')).toHaveAttribute(
        'href',
        '/settings/business',
      );
    });
  });

  it('P. カード: 拠点名は載せない (PO 判断 2026-09-18・ご利用者様には社内区分は不要)', async () => {
    setupCommon({ mode: 'bulk', patients: [makePatient()] });
    render(<QrPrintPage />);

    const card = await screen.findByTestId('qrprint-card');
    // 拠点名「稲毛」はカードの中には出ない (絞り込みチップ/未選択行には出てよい)。
    expect(card.textContent).not.toContain('稲毛');
  });

  it('D. 一括: 全解除すると「🖨 印刷」が disabled になる', async () => {
    const patients = [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎' }),
    ];
    setupCommon({ mode: 'bulk', patients });
    render(<QrPrintPage />);

    // 初期は全選択 → 押せる。
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-print')).toBeEnabled();
    });

    // 全解除 → 刷る中身が無いので塞がれる (押しても白紙が出るだけ)。
    fireEvent.click(screen.getByRole('button', { name: '全解除' }));
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-print')).toBeDisabled();
    });
    expect(screen.queryAllByTestId('qrprint-card')).toHaveLength(0);
    expect(screen.getAllByTestId('qrprint-selrow')).toHaveLength(2);
  });

  it('B. 戻るボタン: 一括=患者マスタへ (status引き継ぎ)・個別=患者詳細へ (PO要望 2026-08-10)', async () => {
    // 一括モード (既定タブ=稼働中) → /patients (稼働中は既定なので ?status なし)
    setupCommon({ mode: 'bulk', patients: [makePatient()] });
    const { unmount } = render(<QrPrintPage />);
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-back')).toHaveAttribute('href', '/patients');
    });
    expect(screen.getByTestId('qrprint-back')).toHaveTextContent('患者マスタへ戻る');

    // 解約済みタブへ切替 → 戻り先にも status が付く
    fireEvent.click(screen.getByTestId('qrprint-status-cancelled'));
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-back')).toHaveAttribute(
        'href',
        '/patients?status=cancelled',
      );
    });
    unmount();

    // 個別モード (patient 指定) → その患者の詳細へ戻る
    setupCommon({ mode: 'single', patients: [makePatient()], patientId: 'patient-0001' });
    render(<QrPrintPage />);
    await waitFor(() => {
      expect(screen.getByTestId('qrprint-back')).toHaveAttribute('href', '/patients/patient-0001');
    });
    expect(screen.getByTestId('qrprint-back')).toHaveTextContent('患者詳細へ戻る');
  });

  it('S. 一括: ステータス絞り込み (既定=稼働中・切替で対象が変わる・PO要望 2026-08-10)', async () => {
    const patients = [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子', status: 'active' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎', status: 'cancelled' }),
      makePatient({ id: 'p3', code: 'P003', name: '鈴木 二郎', status: 'active' }),
    ];
    setupCommon({ mode: 'bulk', patients });
    render(<QrPrintPage />);

    // 既定は「稼働中」だけ → 2 名 (解約済みの佐藤は対象外)。
    await waitFor(() => {
      expect(screen.getByText('表示 2名 / 印刷 2名（A4 1枚）')).toBeInTheDocument();
    });
    // 件数バッジつきのステータスチップ。
    expect(screen.getByTestId('qrprint-status-active')).toHaveTextContent('稼働中 2');
    expect(screen.getByTestId('qrprint-status-cancelled')).toHaveTextContent('解約済み 1');

    // 「解約済み」タブへ切替 → 1 名だけになり選択も作り直される。
    fireEvent.click(screen.getByTestId('qrprint-status-cancelled'));
    await waitFor(() => {
      expect(screen.getByText('表示 1名 / 印刷 1名（A4 1枚）')).toBeInTheDocument();
    });

    // 「すべて」で 3 名 = A4 2 枚。
    fireEvent.click(screen.getByTestId('qrprint-status-all'));
    await waitFor(() => {
      expect(screen.getByText('表示 3名 / 印刷 3名（A4 2枚）')).toBeInTheDocument();
    });
  });

  it('4. 一括: 選択解除でカード→コンパクト行に変わり GET 対象 (= カード) が減る', async () => {
    const patients = [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎' }),
    ];
    setupCommon({ mode: 'bulk', patients });
    render(<QrPrintPage />);

    // 2 名 = A4 1 枚にカード 2 面。
    await waitFor(() => {
      expect(screen.getAllByTestId('qrprint-card')).toHaveLength(2);
    });
    expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(1);

    // 1 名のチェックを外す → カードは 1 面、未選択はコンパクト行に。
    const uncheck = screen.getByLabelText('佐藤 一郎 を印刷対象にする');
    fireEvent.click(uncheck);

    await waitFor(() => {
      expect(screen.getAllByTestId('qrprint-card')).toHaveLength(1);
    });
    expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(1);
    expect(screen.getAllByTestId('qrprint-selrow')).toHaveLength(1);
    expect(screen.getByText('表示 2名 / 印刷 1名（A4 1枚）')).toBeInTheDocument();
  });

  it('5. 一括: 上限超過で警告＋選択は上限まで頭打ち', async () => {
    const patients = Array.from({ length: 61 }, (_, i) =>
      makePatient({ id: `p${i}`, code: `P${i}`, name: `患者 ${i}` }),
    );
    setupCommon({ mode: 'bulk', patients });
    render(<QrPrintPage />);

    // 上限 (60) までしか選択されない → カード 60 面 = A4 30 枚、残り 1 はコンパクト行。
    await waitFor(() => {
      expect(screen.getAllByTestId('qrprint-card')).toHaveLength(60);
    });
    expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(30);
    expect(screen.getAllByTestId('qrprint-selrow')).toHaveLength(1);
    expect(screen.getByText('表示 61名 / 印刷 60名（A4 30枚）')).toBeInTheDocument();
    // 上限警告 (拠点で絞り込みを促す)。
    expect(screen.getByRole('alert')).toHaveTextContent(/印刷上限/);
  });
  describe('A. 用紙 A4 1 枚 / A5 カード', () => {
    const three = () => [
      makePatient({ id: 'p1', code: 'P001', name: '山田 花子' }),
      makePatient({ id: 'p2', code: 'P002', name: '佐藤 一郎' }),
      makePatient({ id: 'p3', code: 'P003', name: '鈴木 二郎' }),
    ];

    it('A1. 既定は A5。切り替えで A4 シート / A5 シートを描き分ける', async () => {
      setupCommon({ mode: 'single', patientId: 'patient-0001' });
      render(<QrPrintPage />);

      await screen.findByTestId('qrprint-card');
      expect(screen.getByTestId('qrprint-paper-a5')).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByTestId('qrprint-paper-a4')).toHaveTextContent(
        'A4 1 枚（クリアファイル用）',
      );
      expect(screen.getByTestId('qrprint-paper-a5')).toHaveTextContent('A5 カード（切ってパウチ）');
      expect(screen.getByTestId('qrprint-sheet')).toHaveAttribute('data-paper', 'a5');
      expect(screen.queryByTestId('qrprint-a4')).toBeNull();

      fireEvent.click(screen.getByTestId('qrprint-paper-a4'));
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(screen.getByTestId('qrprint-paper-a4')).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByTestId('qrprint-sheet')).toHaveAttribute('data-paper', 'a4');
      expect(screen.queryByTestId('qrprint-card')).toBeNull();
      // A4 は 1 名 1 シート・切り取り線なし。
      expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(1);
      expect(screen.queryByText(/ここで切り取り/)).toBeNull();
      // 見本どおりの中身。
      expect(a4).toHaveTextContent('訪問の記録用 QR コード');
      expect(a4).toHaveTextContent('山田 花子 様');
      expect(a4).toHaveTextContent('お願い');
      expect(a4).toHaveTextContent('このクリアファイルのまま');
      expect(a4).toHaveTextContent('らく助 訪問チェックイン');
      expect(a4).toHaveTextContent('QR v1');
      expect(screen.getByTestId('qrprint-qr').getAttribute('data-value')).toContain(
        '/q/tok-abc123',
      );
      expect(screen.getByTestId('qrprint-hint')).toHaveTextContent('A4 のクリアファイル');
      // 拠点名は載せない。
      expect(a4.textContent).not.toContain('稲毛');

      // A5 へ戻すと今までのカードと切り取り線。
      fireEvent.click(screen.getByTestId('qrprint-paper-a5'));
      await screen.findByTestId('qrprint-card');
      expect(screen.getByText(/ここで切り取り/)).toBeInTheDocument();
      expect(screen.getByTestId('qrprint-hint')).toHaveTextContent('パウチ');
    });

    it('A2. 一括で 3 名選ぶと A4 は 3 シート・A5 は 2 シート (QR は選んだ人の分だけ取る)', async () => {
      setupCommon({ mode: 'bulk', patients: three() });
      render(<QrPrintPage />);

      await waitFor(() => {
        expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(2);
      });
      expect(screen.getByText('表示 3名 / 印刷 3名（A4 2枚）')).toBeInTheDocument();

      fireEvent.click(screen.getByTestId('qrprint-paper-a4'));
      await waitFor(() => {
        expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(3);
      });
      expect(screen.getAllByTestId('qrprint-a4')).toHaveLength(3);
      expect(screen.queryByText(/ここで切り取り/)).toBeNull();
      expect(screen.getByText('表示 3名 / 印刷 3名（A4 3枚）')).toBeInTheDocument();
      expect(screen.getByTestId('qrprint-hint')).toHaveTextContent('1 名につき A4 1 枚');

      // A4 でもチェックを外すとシートが減り、未選択の行へ移る。
      fireEvent.click(screen.getByLabelText('佐藤 一郎 を印刷対象にする'));
      await waitFor(() => {
        expect(screen.getAllByTestId('qrprint-sheet')).toHaveLength(2);
      });
      expect(screen.getAllByTestId('qrprint-selrow')).toHaveLength(1);
      expect(screen.getByText('表示 3名 / 印刷 2名（A4 2枚）')).toBeInTheDocument();

      // 外した後の描画では、QR は選んだ 2 名の分だけ取りに行く (外した人は呼ばない)。
      (usePatientQr as Mock).mockClear();
      fireEvent.click(screen.getByTestId('qrprint-paper-a5'));
      fireEvent.click(screen.getByTestId('qrprint-paper-a4'));
      await waitFor(() => {
        expect(screen.getAllByTestId('qrprint-a4')).toHaveLength(2);
      });
      const qrIds = new Set((usePatientQr as Mock).mock.calls.map((c) => c[0]));
      expect(qrIds).toEqual(new Set(['p1', 'p3']));

      // 全解除で印刷できない (A5 と同じ)。
      fireEvent.click(screen.getByRole('button', { name: '全解除' }));
      await waitFor(() => {
        expect(screen.getByTestId('qrprint-print')).toBeDisabled();
      });
    });

    it('A3. 選んだ用紙を覚えて、次に開いたとき復元する', async () => {
      setupCommon({ mode: 'bulk', patients: three() });
      const { unmount } = render(<QrPrintPage />);
      await screen.findAllByTestId('qrprint-card');
      fireEvent.click(screen.getByTestId('qrprint-paper-a4'));
      expect(window.localStorage.getItem('qrprint-paper')).toBe('a4');
      unmount();

      setupCommon({ mode: 'bulk', patients: three() });
      render(<QrPrintPage />);
      await waitFor(() => {
        expect(screen.getAllByTestId('qrprint-a4')).toHaveLength(3);
      });
      expect(screen.getByTestId('qrprint-paper-a4')).toHaveAttribute('aria-pressed', 'true');
    });

    it('A4. 覚えた値が不正なら A5', async () => {
      window.localStorage.setItem('qrprint-paper', 'b5');
      setupCommon({ mode: 'single', patientId: 'patient-0001' });
      render(<QrPrintPage />);
      await screen.findByTestId('qrprint-card');
      expect(screen.getByTestId('qrprint-paper-a5')).toHaveAttribute('aria-pressed', 'true');
      expect(screen.queryByTestId('qrprint-a4')).toBeNull();
    });

    it('A5. URL の ?paper が覚えた値より優先される', async () => {
      window.localStorage.setItem('qrprint-paper', 'a5');
      setupCommon({ mode: 'single', patientId: 'patient-0001', paper: 'a4' });
      render(<QrPrintPage />);
      expect(await screen.findByTestId('qrprint-a4')).toBeInTheDocument();
    });

    it('A6. A4: 事業所の情報がそろっていればロゴ・事業所名・お問い合わせ先が全部出る', async () => {
      window.localStorage.setItem('qrprint-paper', 'a4');
      setupCommon({ mode: 'single', patientId: 'patient-0001' });
      render(<QrPrintPage />);
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(a4.querySelectorAll('img[src$="yoriyori-logo-h.svg"]')).toHaveLength(1);
      const contact = screen.getByTestId('qrprint-a4-contact');
      expect(contact).toHaveTextContent('お問い合わせ先');
      expect(contact).toHaveTextContent('TEL 043-215-8991');
      expect(contact).toHaveTextContent('対応時間 9:00〜18:00');
      expect(contact).toHaveTextContent('対応日 日曜・年末年始休暇を除く');
      expect(contact).toHaveTextContent('訪問看護ステーション よりより');
      // 上の見出しと下の枠で事業所名は 2 回。
      expect(screen.getAllByText('訪問看護ステーション よりより')).toHaveLength(2);
    });

    it('A7. A4: 欠けた項目は出さない (TEL だけ)', async () => {
      window.localStorage.setItem('qrprint-paper', 'a4');
      setupCommon({
        mode: 'single',
        patientId: 'patient-0001',
        profile: {
          station_name: null,
          contact_tel: '000-0000-0000',
          contact_hours: null,
          contact_days: null,
          logo_url: null,
        },
      });
      render(<QrPrintPage />);
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(a4.querySelector('img')).toBeNull();
      const contact = screen.getByTestId('qrprint-a4-contact');
      expect(contact).toHaveTextContent('TEL 000-0000-0000');
      expect(contact.textContent).not.toContain('対応時間');
      expect(contact.textContent).not.toContain('対応日');
    });

    it('A8. A4: 事業所の情報が未設定ならロゴもお問い合わせ先も出さない', async () => {
      window.localStorage.setItem('qrprint-paper', 'a4');
      setupCommon({
        mode: 'single',
        patientId: 'patient-0001',
        profile: {
          station_name: null,
          contact_tel: null,
          contact_hours: null,
          contact_days: null,
          logo_url: null,
        },
      });
      render(<QrPrintPage />);
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(a4.querySelector('img')).toBeNull();
      expect(screen.queryByTestId('qrprint-a4-contact')).toBeNull();
      expect(a4.textContent).not.toContain('TEL');
      expect(screen.getByTestId('qrprint-profile-empty')).toBeInTheDocument();
      // 下の枠が無いので「下のお問い合わせ先」とは書かず、事業所へ連絡と書く。
      expect(a4.textContent).not.toContain('下のお問い合わせ先');
      expect(a4).toHaveTextContent('読めないときは、事業所へご連絡ください。');
    });

    it('A9. A4: 事業所名だけならお問い合わせ先の枠は出さない (事業所名は上の見出しに出る)', async () => {
      window.localStorage.setItem('qrprint-paper', 'a4');
      setupCommon({
        mode: 'single',
        patientId: 'patient-0001',
        profile: {
          station_name: '訪問看護ステーション よりより',
          contact_tel: null,
          contact_hours: null,
          contact_days: null,
          logo_url: null,
        },
      });
      render(<QrPrintPage />);
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(screen.queryByTestId('qrprint-a4-contact')).toBeNull();
      expect(screen.getAllByText('訪問看護ステーション よりより')).toHaveLength(1);
      expect(a4.textContent).not.toContain('下のお問い合わせ先');
      expect(a4).toHaveTextContent('読めないときは、事業所へご連絡ください。');
    });

    it('A10. A4: お問い合わせ先の枠があるときは「下のお問い合わせ先」と書く', async () => {
      window.localStorage.setItem('qrprint-paper', 'a4');
      setupCommon({ mode: 'single', patientId: 'patient-0001' });
      render(<QrPrintPage />);
      const a4 = await screen.findByTestId('qrprint-a4');
      expect(a4).toHaveTextContent('下のお問い合わせ先へご連絡ください。');
    });
  });
});
