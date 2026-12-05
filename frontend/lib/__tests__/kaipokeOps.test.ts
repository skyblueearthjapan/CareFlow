import { describe, expect, it } from 'vitest';

import {
  INBOUND_HISTORY_OP_LABELS,
  KAIPOKE_OP_LABELS,
  PLAN_ACTUAL_OP,
  RECORD_OP_LABELS,
  REPORTABLE_OPS,
  isPlanActualJob,
  isReportableJob,
  jobMonth,
  jobOp,
  opLabel,
  recordOpLabel,
} from '../kaipokeOps';

describe('kaipokeOps', () => {
  it('jobOp は params.op を安全に取り出す', () => {
    expect(jobOp({ params: { op: 'apply' } })).toBe('apply');
    expect(jobOp({ params: {} })).toBeNull();
    expect(jobOp({ params: { op: 123 } as unknown as Record<string, unknown> })).toBeNull();
    expect(jobOp({})).toBeNull();
    expect(jobOp(null)).toBeNull();
  });

  it('opLabel は辞書のラベル・未知の op は op 名・op 無しは null', () => {
    expect(opLabel('apply')).toBe('訪問をカイポケへ送信');
    expect(opLabel('smart-apply')).toBe('カイポケから取込（自動判別）');
    expect(opLabel('unknown-op')).toBe('unknown-op');
    expect(opLabel(undefined)).toBeNull();
  });

  it('画面ごとの override が正典より優先され、正典は override の影響を受けない', () => {
    expect(opLabel('smart-apply', INBOUND_HISTORY_OP_LABELS)).toBe('取り込み');
    expect(opLabel('replace-inbound', INBOUND_HISTORY_OP_LABELS)).toBe('入れ替えて取り込み');
    expect(opLabel('apply-inbound', INBOUND_HISTORY_OP_LABELS)).toBe('取り込み（変わった分）');
    expect(opLabel('apply-events', INBOUND_HISTORY_OP_LABELS)).toBe('イベントの取り込み');
    for (const label of Object.values(INBOUND_HISTORY_OP_LABELS)) {
      expect(label).not.toMatch(/取込|反映|置換/);
    }
    expect(opLabel('smart-apply')).toBe('カイポケから取込（自動判別）');
    expect(opLabel(null)).toBeNull();
  });

  it('最近やったことの言葉：書く操作に向きを付け、使わない言葉を出さない', () => {
    expect(recordOpLabel({ params: { op: 'apply' } })).toBe('⇧ カイポケへ送る');
    expect(recordOpLabel({ params: { op: 'expand' } })).toBe('⇧ 月を展開する');
    expect(recordOpLabel({ params: { op: 'replace-inbound' } })).toBe('⇩ 入れ替えて取り込む');
    expect(recordOpLabel({ params: { op: 'diff-local' } })).toBe(
      'カイポケを読んで確かめる（送る前）',
    );
    expect(recordOpLabel({ params: { op: 'unknown-op' } })).toBe('そのほかの操作');
    expect(recordOpLabel({ job_type: 'push', params: {} })).toBe('⇧ カイポケへ送る');
    expect(recordOpLabel({ job_type: 'fetch', params: {} })).toBe('カイポケを読む');
    for (const label of Object.values(RECORD_OP_LABELS)) {
      expect(label).not.toMatch(/反映|突合|差分|プレビュー|RPA|ジョブ|dry-run|直|修正/);
    }
  });

  it('REPORTABLE_OPS は実書込の 6 op のみ', () => {
    expect([...REPORTABLE_OPS].sort()).toEqual(
      [
        'apply',
        'apply-events',
        'apply-inbound',
        'events-outbound',
        'replace-inbound',
        'smart-apply',
      ].sort(),
    );
    // プレビュー・計算系は対象外
    for (const op of ['diff', 'diff-local', 'diff-inbound', 'smart-preview', 'export', 'expand']) {
      expect(REPORTABLE_OPS.has(op)).toBe(false);
      expect(KAIPOKE_OP_LABELS[op]).toBeTruthy(); // ラベルは持つ
    }
  });

  it('予実比較のラベルは正典「予実比較（月）」・最近やったことは「予定と実績を見比べる」', () => {
    expect(opLabel(jobOp({ params: { op: PLAN_ACTUAL_OP } }))).toBe('予実比較（月）');
    expect(recordOpLabel({ params: { op: PLAN_ACTUAL_OP } })).toBe('予定と実績を見比べる');
  });

  it('予実比較は専用エンドポイントなので REPORTABLE_OPS に入れない', () => {
    expect(REPORTABLE_OPS.has(PLAN_ACTUAL_OP)).toBe(false);
    expect(isReportableJob({ status: 'completed', params: { op: PLAN_ACTUAL_OP } })).toBe(false);
  });

  it('isPlanActualJob は op だけで判定する (状態は呼び出し側)', () => {
    expect(isPlanActualJob({ status: 'completed', params: { op: PLAN_ACTUAL_OP } })).toBe(true);
    expect(isPlanActualJob({ status: 'running', params: { op: PLAN_ACTUAL_OP } })).toBe(true);
    expect(isPlanActualJob({ status: 'completed', params: { op: 'apply' } })).toBe(false);
    expect(isPlanActualJob(null)).toBe(false);
  });

  it('jobMonth は params.month (YYYY-MM) だけを返す', () => {
    expect(jobMonth({ params: { month: '2026-08' } })).toBe('2026-08');
    expect(jobMonth({ params: { month: '2026-08-01' } })).toBeNull();
    expect(
      jobMonth({ params: { month: 202608 } as unknown as Record<string, unknown> }),
    ).toBeNull();
    expect(jobMonth({ params: {} })).toBeNull();
    expect(jobMonth(null)).toBeNull();
  });

  it('isReportableJob は completed / failed かつ対象 op のときだけ true', () => {
    expect(isReportableJob({ status: 'completed', params: { op: 'apply' } })).toBe(true);
    expect(isReportableJob({ status: 'failed', params: { op: 'smart-apply' } })).toBe(true);
    expect(isReportableJob({ status: 'running', params: { op: 'apply' } })).toBe(false);
    expect(isReportableJob({ status: 'pending', params: { op: 'apply' } })).toBe(false);
    expect(isReportableJob({ status: 'completed', params: { op: 'smart-preview' } })).toBe(false);
    expect(isReportableJob({ status: 'completed', params: {} })).toBe(false);
    expect(isReportableJob(null)).toBe(false);
  });
});
