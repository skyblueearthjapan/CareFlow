/**
 * InboundControls — smart-inbound (日単位ハイブリッド自動判別) の描画契約 (2026-07-27)。
 *
 * ① イベント差分（追加/変更/削除・📝メモ・未登録職員）が表示される
 * ② イベント差分のみでも ❸「取り込む」が押せる（訪問プランなしでも取り込める）
 * ③ smart 統合プレビュー: 日別バッジ（🔒差分/置換）・置換サマリ・対象外・新人警告
 * ④ イベント取得失敗 (eventsError) が Alert で明示される
 * ⑤ 確認ダイアログ: 「すべて消えることがあります」の文言が置換日ありのとき表示される
 */
import * as React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

import {
  InboundControls,
  InboundSnapshotList,
  inboundAffectedCount,
} from '../_components/InboundControls';
import type { InboundVm } from '../_components/useInbound';
import type { EventsInboundPreview, SmartInboundPreview } from '@/lib/schemas/integration';

const idleMutation = {
  mutateAsync: vi.fn(),
  mutate: vi.fn(),
  isPending: false,
  isError: false,
  error: null,
};
const eligQuery = { data: { eligible: true }, isLoading: false };

const MONDAY = new Date(2026, 6, 20); // 2026-07-20 (月)

const EVENTS_PLAN: EventsInboundPreview = {
  weekStart: '2026-07-20',
  weekEnd: '2026-07-25',
  fetchedTotal: 4,
  sundaySkipped: 1,
  memoCount: 1,
  adds: 2,
  updates: 1,
  deletes: 0,
  changes: [
    {
      action: 'add',
      externalId: '690499216:4601519:2026-07-20',
      staffId: '11111111-1111-4111-8111-111111111111',
      staffName: '職員D　秋子',
      date: '2026-07-20',
      start: '09:00',
      end: '18:00',
      title: '休み',
      isMemo: false,
    },
    {
      action: 'add',
      externalId: '674969993:4465191:2026-07-25',
      staffId: '22222222-2222-4222-8222-222222222222',
      staffName: '職員A　千恵',
      date: '2026-07-25',
      start: '00:00',
      end: '00:00',
      title: '清水様：歯科薬お渡し',
      isMemo: true,
    },
    {
      action: 'update',
      externalId: '695430472:4465191:2026-07-21',
      staffId: '22222222-2222-4222-8222-222222222222',
      staffName: '職員A　千恵',
      date: '2026-07-21',
      start: '10:00',
      end: '11:00',
      title: 'ケア会議：利用者Aあい様',
      isMemo: false,
      beforeStart: '09:30',
      beforeEnd: '10:30',
    },
  ],
  unmatched: [{ staffName: '菅野　頼子', count: 2 }],
};

/** 打刻あり火曜=差分・他は置換、の混在週プラン。 */
const SMART_PLAN: SmartInboundPreview = {
  weekStart: '2026-07-20',
  weekEnd: '2026-07-25',
  protectedDays: ['2026-07-20', '2026-07-21'],
  replaceDays: ['2026-07-22', '2026-07-23', '2026-07-24', '2026-07-25'],
  sheetId: 'a4dd44a1-0000-4000-8000-000000000000',
  diffSummary: { delete: 3, edit: 2, add: 1 },
  replace: {
    jobId: null,
    weekStart: '2026-07-20',
    weekEnd: '2026-07-25',
    dryRun: true,
    wiped: 78,
    inserted: 71,
    sundaySkipped: 0,
    tempCourses: 2,
    coursesReassigned: 8,
    coursesCreated: 1,
    skipped: [
      {
        reason: '患者を名寄せできません（らく助未登録の可能性）',
        userName: '利用者AE　幸子',
        staffName: '職員A　千恵',
        date: '2026-07-24',
        start: '10:00',
      },
    ],
    traineeSolo: [{ staffName: '職員B　桂子', count: 17 }],
    ngConflicts: [],
  },
};

function makeVm(overrides: Partial<InboundVm> = {}): InboundVm {
  return {
    busy: false,
    credentialsConfigured: true,
    weekOffset: 0,
    weekStart: MONDAY,
    currentElig: eligQuery,
    eligible: true,
    canGoNext: true,
    changeWeek: vi.fn(),
    goToThisWeek: vi.fn(),
    smartPreview: { ...idleMutation },
    applySmart: { ...idleMutation },
    smartPlan: null,
    sheetId: null,
    itemsQuery: { data: { items: [] } },
    items: [],
    eventsPreview: { ...idleMutation },
    applyEvents: { ...idleMutation },
    eventsPlan: null,
    eventsError: null,
    hasEventChanges: false,
    confirm: false,
    setConfirm: vi.fn(),
    runDiff: vi.fn(),
    runApply: vi.fn(),
    fetching: false,
    applying: false,
    canApply: false,
    snapshots: [],
    restoreSnapshot: vi.fn(),
    restoring: false,
    inboundHistory: [],
    ...overrides,
  } as unknown as InboundVm;
}

describe('InboundControls — smart-inbound', () => {
  it('① イベント差分（チップ・行・📝メモ・未登録職員）が表示される', () => {
    render(
      <InboundControls
        vm={makeVm({ eventsPlan: EVENTS_PLAN, hasEventChanges: true, canApply: true })}
      />,
    );
    const section = screen.getByTestId('events-plan-section');
    expect(section).toBeInTheDocument();
    expect(screen.getByText('休み')).toBeInTheDocument();
    expect(screen.getByText('ケア会議：利用者Aあい様')).toBeInTheDocument();
    // update 行は before → after の時刻を併記
    expect(screen.getByText(/09:30〜10:30 → 10:00〜11:00/)).toBeInTheDocument();
    // メモ系は 📝 表示 (サマリチップ + 行の2箇所)
    expect(screen.getAllByText(/📝 メモ/).length).toBeGreaterThanOrEqual(2);
    // 未登録職員の可視化 (全角空白は Testing Library が正規化するため部分一致)
    expect(screen.getByText(/らく助未登録のため対象外/)).toBeInTheDocument();
    expect(screen.getByText(/頼子（2件）/)).toBeInTheDocument();
  });

  it('①b 吸収 (absorb) は「引き継ぎ」ラベルと集計チップで見える', () => {
    // 手入力済みの同じ予定をカイポケ管理へ引き継ぐ行 (行は増えない・2026-09-16)
    const planWithAbsorb: EventsInboundPreview = {
      ...EVENTS_PLAN,
      adds: 1,
      absorbs: 1,
      changes: [
        ...EVENTS_PLAN.changes.slice(1),
        {
          action: 'absorb',
          externalId: '690499216:4601519:2026-07-20',
          staffId: '11111111-1111-4111-8111-111111111111',
          staffName: '職員D　秋子',
          date: '2026-07-20',
          start: '09:00',
          end: '09:15',
          title: '朝会',
          isMemo: false,
          beforeStart: '09:00',
          beforeEnd: '09:15',
          beforeTitle: '朝会',
        },
      ],
    };
    render(
      <InboundControls
        vm={makeVm({ eventsPlan: planWithAbsorb, hasEventChanges: true, canApply: true })}
      />,
    );
    // 集計チップ「引き継ぎ 1」 + 行の action ラベル「引き継ぎ」の 2 箇所
    expect(screen.getByTestId('events-summary-absorbs')).toHaveTextContent(/引き継ぎ\s*1/);
    expect(screen.getAllByText('引き継ぎ')).toHaveLength(2);
    expect(screen.getByText('朝会')).toBeInTheDocument();
  });

  it('② イベント差分のみでも ❸「取り込む」が押せる', () => {
    render(
      <InboundControls
        vm={makeVm({ eventsPlan: EVENTS_PLAN, hasEventChanges: true, canApply: true })}
      />,
    );
    expect(screen.getByTestId('smart-apply-button')).toBeEnabled();
    // イベントだけの週は「入れ替え」と言わず、することをそのまま書く
    expect(screen.getByTestId('smart-apply-button')).toHaveTextContent('⇩ イベントを取り込む');
    expect(screen.getByTestId('smart-apply-button')).toHaveAttribute(
      'title',
      'イベント（個別業務）だけを取り込みます。訪問の予定には触れません',
    );
  });

  it('打刻のある日だけの週は「変わった分を取り込む」と書き、入れ替えの週は「入れ替えて取り込む」', () => {
    const { unmount } = render(
      <InboundControls
        vm={makeVm({ smartPlan: { ...SMART_PLAN, replaceDays: [] }, canApply: true })}
      />,
    );
    expect(screen.getByTestId('smart-apply-button')).toHaveTextContent('⇩ 変わった分を取り込む');
    unmount();
    render(<InboundControls vm={makeVm({ smartPlan: SMART_PLAN, canApply: true })} />);
    expect(screen.getByTestId('smart-apply-button')).toHaveTextContent('⇩ 入れ替えて取り込む');
  });

  it('②b 取り込む対象がなければ ❸ は無効', () => {
    render(
      <InboundControls
        vm={makeVm({
          eventsPlan: { ...EVENTS_PLAN, changes: [], adds: 0, updates: 0 },
          canApply: false,
        })}
      />,
    );
    expect(screen.getByTestId('smart-apply-button')).toBeDisabled();
    expect(screen.getByText(/イベントの差分はありません/)).toBeInTheDocument();
    expect(screen.getByText(/取り込む対象がありません/)).toBeInTheDocument();
  });

  it('③ smart 統合プレビュー: 日別バッジ・差分/置換サマリ・対象外・新人警告', () => {
    render(<InboundControls vm={makeVm({ smartPlan: SMART_PLAN, canApply: true })} />);
    expect(screen.getByTestId('smart-plan-panel')).toBeInTheDocument();
    // 日別バッジ: 実績日は 🔒差分・それ以外は置換 (自動判別が見える)
    expect(screen.getByText(/🔒 7\/20（月） 変わった分/)).toBeInTheDocument();
    expect(screen.getByText(/🔒 7\/21（火） 変わった分/)).toBeInTheDocument();
    expect(screen.getByText(/7\/22（水） 入れ替え/)).toBeInTheDocument();
    // 実績日の差分サマリ
    expect(screen.getByText('打刻のある日の変わった分:')).toBeInTheDocument();
    expect(screen.getByText('キャンセル候補')).toBeInTheDocument();
    // 置換サマリ (削除/挿入/コース担当変更/コース新設/臨時/対象外)
    expect(screen.getByTestId('replace-plan-panel')).toBeInTheDocument();
    expect(screen.getByText('削除（白紙化）')).toBeInTheDocument();
    expect(screen.getByText('コース担当変更')).toBeInTheDocument();
    expect(screen.getByText('コース新設')).toBeInTheDocument();
    // 対象外の一覧 (隠さない)
    expect(screen.getByText(/患者を名寄せできません/)).toBeInTheDocument();
    // ⚠新人の単独訪問 警告 (取り込むが新人フラグ見直しを促す・PO指示 2026-07-26)
    expect(screen.getByTestId('trainee-solo-warning')).toBeInTheDocument();
    expect(screen.getByText(/新人の単独訪問が含まれています（17件）/)).toBeInTheDocument();
    expect(screen.getByText(/新人フラグをOFFにすることを検討/)).toBeInTheDocument();
    // ❸ が有効
    expect(screen.getByTestId('smart-apply-button')).toBeEnabled();
  });

  it('③c ⛔NGスタッフ衝突: dry-run で検出されると警告 Alert が出る（取込はブロックしない）', () => {
    const planWithNg = {
      ...SMART_PLAN,
      replace: {
        ...SMART_PLAN.replace!,
        ngConflicts: [
          {
            patientId: 'p-1',
            patientName: '山田　花子',
            staffId: 's-1',
            staffName: '田中　看護師',
            date: '2026-07-22',
            weekday: 2,
            courseCode: 'A',
          },
        ],
      },
    };
    render(<InboundControls vm={makeVm({ smartPlan: planWithNg, canApply: true })} />);
    const ngAlert = screen.getByTestId('ng-conflict-warning');
    expect(ngAlert).toBeInTheDocument();
    expect(ngAlert.textContent).toContain('NGスタッフの組み合わせが含まれています（1件）');
    expect(ngAlert.textContent).toContain('山田　花子様 ← 田中　看護師（2026-07-22・コースA）');
    // 取込自体はブロックしない
    expect(screen.getByTestId('smart-apply-button')).toBeEnabled();
  });

  it('③b プレビュー前は ❸ 実行エリアが出ない（モード選択も存在しない）', () => {
    render(<InboundControls vm={makeVm()} />);
    expect(screen.queryByTestId('smart-apply-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('inbound-mode-toggle')).not.toBeInTheDocument();
  });

  it('④ イベント取得失敗は Alert で明示される（訪問は取得済みの文言つき）', () => {
    render(<InboundControls vm={makeVm({ smartPlan: SMART_PLAN, eventsError: 'RPA 502' })} />);
    expect(screen.getByText(/イベント（個別業務）を読めませんでした/)).toBeInTheDocument();
    expect(screen.getByText(/訪問だけ取り込めます/)).toBeInTheDocument();
  });

  it('⑤-2 確かめの窓：変わる件数を打ち込むまで［取り込む］を押せない (PO 12/5)', () => {
    const runApply = vi.fn();
    render(
      <InboundControls
        vm={makeVm({
          smartPlan: SMART_PLAN,
          eventsPlan: EVENTS_PLAN,
          hasEventChanges: true,
          canApply: true,
          confirm: true,
          runApply,
        })}
      />,
    );
    const expected = inboundAffectedCount(SMART_PLAN, EVENTS_PLAN);
    // 入れ替え (消える 78・入る 71) ＋ 打刻のある日の変わった分 (6) ＋ イベントの行
    expect(expected).toBe(78 + 71 + 6 + EVENTS_PLAN.changes.length);
    expect(screen.getByTestId('inbound-confirm-expected')).toHaveTextContent(String(expected));
    const ok = screen.getByRole('button', { name: '取り込む' });
    expect(ok).toBeDisabled();
    fireEvent.change(screen.getByTestId('inbound-confirm-count'), { target: { value: '1' } });
    expect(ok).toBeDisabled();
    fireEvent.change(screen.getByTestId('inbound-confirm-count'), {
      target: { value: String(expected) },
    });
    expect(ok).toBeEnabled();
    fireEvent.click(ok);
    expect(runApply).toHaveBeenCalledTimes(1);
  });

  it('⑤-3 前の画面 (typeCount=false)：件数は見せるが、打ち込まずに［取り込む］を押せる (PO 12/7)', () => {
    const runApply = vi.fn();
    render(
      <InboundControls
        typeCount={false}
        vm={makeVm({
          smartPlan: SMART_PLAN,
          eventsPlan: EVENTS_PLAN,
          hasEventChanges: true,
          canApply: true,
          confirm: true,
          runApply,
        })}
      />,
    );
    const expected = inboundAffectedCount(SMART_PLAN, EVENTS_PLAN);
    expect(screen.getByTestId('inbound-confirm-expected')).toHaveTextContent(String(expected));
    expect(screen.queryByTestId('inbound-confirm-count')).not.toBeInTheDocument();
    expect(screen.queryByText(/この件数を打ち込んでください/)).not.toBeInTheDocument();
    const ok = screen.getByRole('button', { name: '取り込む' });
    expect(ok).toBeEnabled();
    fireEvent.click(ok);
    expect(runApply).toHaveBeenCalledTimes(1);
  });

  it('⑤ 確認ダイアログ: 置換日ありのとき PO指示の削除警告文言と🔒保護日が表示される', () => {
    render(
      <InboundControls
        vm={makeVm({
          smartPlan: SMART_PLAN,
          eventsPlan: EVENTS_PLAN,
          hasEventChanges: true,
          canApply: true,
          confirm: true,
        })}
      />,
    );
    // PO指示の文言 (2026-07-25)
    expect(screen.getAllByText(/すべて消えることがあります/).length).toBeGreaterThan(0);
    // 🔒実績日は行を守る旨
    expect(
      screen.getByText(/行を残したまま、変わった分だけ取り込みます（打刻の記録は守ります）/),
    ).toBeInTheDocument();
    // 置換規模とイベント件数
    expect(screen.getByText(/78 件を削除/)).toBeInTheDocument();
    expect(screen.getByText(/追加 2 \/ 変更 1 \/ 削除 0/)).toBeInTheDocument();
  });

  it('⑧ 最近の取り込み履歴が週・種別・成否つきで出る', () => {
    render(
      <InboundControls
        vm={makeVm({
          inboundHistory: [
            {
              id: 'h1',
              weekStart: '2026-08-17',
              opLabel: '取り込み',
              status: 'completed',
              at: '2026-08-09T21:30:00+09:00',
            },
            {
              id: 'h2',
              weekStart: '2026-08-03',
              opLabel: '入れ替えて取り込み',
              status: 'failed',
              at: '2026-08-08T10:00:00+09:00',
            },
          ],
        })}
      />,
    );
    const section = screen.getByTestId('inbound-history-section');
    expect(section).toBeInTheDocument();
    expect(section).toHaveTextContent('8/17（月）〜 8/22（土） の週');
    expect(section).toHaveTextContent('取り込み');
    expect(section).toHaveTextContent('済み');
    expect(section).toHaveTextContent('入れ替えて取り込み');
    expect(section).toHaveTextContent('失敗');
  });

  it('⑦ 写しの一覧（この時点に戻す）を出して戻す操作を呼べる・打刻のある週は戻せないと先に書く', () => {
    const restoreSnapshot = vi.fn();
    render(
      <InboundSnapshotList
        vm={makeVm({
          snapshots: [
            {
              id: '11111111-1111-1111-1111-111111111111',
              weekStart: '2026-07-06',
              kind: 'smart',
              visitsCount: 35,
              createdAt: '2026-08-09T21:30:00+09:00',
            },
          ],
          restoreSnapshot,
        })}
      />,
    );
    expect(screen.getByTestId('inbound-snapshot-section')).toBeInTheDocument();
    expect(screen.getByText(/訪問 35 件/)).toBeInTheDocument();
    fireEvent.click(
      screen.getByTestId('inbound-snapshot-restore-11111111-1111-1111-1111-111111111111'),
    );
    expect(restoreSnapshot).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/打刻の記録がある週は戻せません/)).toBeInTheDocument();
    expect(screen.getByText(/取り込む前・訪問 35 件/)).toBeInTheDocument();
  });

  it('⑦-2 写しが無いときも札を出し、まだ無いと書く', () => {
    render(<InboundSnapshotList vm={makeVm({ snapshots: [] })} />);
    expect(screen.getByText('まだ写しはありません。')).toBeInTheDocument();
  });

  it('⑦-3 取り込む札には写しの一覧を出さない（「この時点に戻す」の札へ分けた）', () => {
    render(
      <InboundControls
        vm={makeVm({
          snapshots: [
            {
              id: '11111111-1111-1111-1111-111111111111',
              weekStart: '2026-07-06',
              kind: 'smart',
              visitsCount: 35,
              createdAt: '2026-08-09T21:30:00+09:00',
            },
          ],
        })}
      />,
    );
    expect(screen.queryByTestId('inbound-snapshot-section')).not.toBeInTheDocument();
  });

  it('⑥ 週送り: 過去へも未来へも進める（2026-08-09 開放）+ 未来週警告が出る', () => {
    const changeWeek = vi.fn();
    render(
      <InboundControls
        vm={makeVm({ weekOffset: 1, canGoNext: true, changeWeek, goToThisWeek: vi.fn() })}
      />,
    );
    // 相対ラベルと「今週へ戻る」
    expect(screen.getByTestId('inbound-week-label')).toHaveTextContent('来週');
    expect(screen.getByText('今週へ戻る')).toBeInTheDocument();
    // 未来週専用の警告 (開放とセットの安全装置)
    expect(screen.getByTestId('inbound-future-week-warning')).toBeInTheDocument();
    // 未来方向・過去方向とも有効
    expect(screen.getByTestId('inbound-week-next')).toBeEnabled();
    const prev = screen.getByTestId('inbound-week-prev');
    expect(prev).toBeEnabled();
    fireEvent.click(prev);
    expect(changeWeek).toHaveBeenCalledWith(-1);
  });

  it('⑥b 過去週: 「n週前」ラベルが出る', () => {
    render(<InboundControls vm={makeVm({ weekOffset: -3 })} />);
    expect(screen.getByTestId('inbound-week-label')).toHaveTextContent('3週前');
  });

  it('⑤b 全日置換（打刻ゼロ週）: 🔒行は出ず、置換警告のみ', () => {
    const cleanPlan: SmartInboundPreview = {
      ...SMART_PLAN,
      protectedDays: [],
      replaceDays: [
        '2026-07-20',
        '2026-07-21',
        '2026-07-22',
        '2026-07-23',
        '2026-07-24',
        '2026-07-25',
      ],
      sheetId: null,
      diffSummary: {},
    };
    render(
      <InboundControls vm={makeVm({ smartPlan: cleanPlan, canApply: true, confirm: true })} />,
    );
    expect(
      screen.queryByText(/行を残したまま、変わった分だけ取り込みます（打刻の記録は守ります）/),
    ).not.toBeInTheDocument();
    expect(screen.getAllByText(/すべて消えることがあります/).length).toBeGreaterThan(0);
  });
  // ─── Phase 2 (入口ガード): 非稼働患者の行は取り込まない ─────────
  // 設計 = docs/plans/patient-status-schedule-design-2026-09-09.md §3-3
  it('⑥ diffSummary.inactive_patient > 0 → 「非稼働患者 N」チップを要確認の隣に出す', () => {
    const plan: SmartInboundPreview = {
      ...SMART_PLAN,
      diffSummary: { ...SMART_PLAN.diffSummary, unresolved_patient: 1, inactive_patient: 3 },
    };
    render(<InboundControls vm={makeVm({ smartPlan: plan, canApply: true })} />);
    const chip = screen.getByTestId('inbound-summary-inactive-patient');
    expect(chip).toHaveTextContent('非稼働患者');
    expect(chip).toHaveTextContent('3');
  });

  it('⑥b inactive_patient が 0 / 未提供ならチップを出さない', () => {
    const { unmount } = render(
      <InboundControls
        vm={makeVm({
          smartPlan: {
            ...SMART_PLAN,
            diffSummary: { ...SMART_PLAN.diffSummary, inactive_patient: 0 },
          },
          canApply: true,
        })}
      />,
    );
    expect(screen.queryByTestId('inbound-summary-inactive-patient')).toBeNull();
    unmount();

    render(<InboundControls vm={makeVm({ smartPlan: SMART_PLAN, canApply: true })} />);
    expect(screen.queryByTestId('inbound-summary-inactive-patient')).toBeNull();
  });

  // ─── 取込の不具合 6 件の根治 (2026-10-01・docs/plans/inbound-fixes-2026-10-01.md) ───
  it('⑦ 打刻済みのため取り消さない件数・予定外訪問の昇格件数をチップで出す', () => {
    const plan: SmartInboundPreview = {
      ...SMART_PLAN,
      diffSummary: {
        ...SMART_PLAN.diffSummary,
        checked_in_delete: 1,
        checked_in_move: 3,
        unplanned_promote: 2,
      },
    };
    render(<InboundControls vm={makeVm({ smartPlan: plan, canApply: true })} />);
    const kept = screen.getByTestId('inbound-summary-checked-in-delete');
    expect(kept).toHaveTextContent('打刻済みのため取り消しません（要確認）');
    expect(kept).toHaveTextContent('1');
    expect(screen.getByTestId('inbound-summary-checked-in-move')).toHaveTextContent('3');
    expect(screen.getByTestId('inbound-summary-unplanned-promote')).toHaveTextContent('2');
  });

  it('⑦b 件数が無ければ新しいチップは出さない', () => {
    render(<InboundControls vm={makeVm({ smartPlan: SMART_PLAN, canApply: true })} />);
    expect(screen.queryByTestId('inbound-summary-checked-in-delete')).toBeNull();
    expect(screen.queryByTestId('inbound-summary-checked-in-move')).toBeNull();
    expect(screen.queryByTestId('inbound-summary-unplanned-promote')).toBeNull();
  });
});
