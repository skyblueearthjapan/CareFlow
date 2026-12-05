/**
 * 今日の同期のジョブを見直す決まり (refetchInterval) と、開き直したときに読みを使い回す決まり。
 * 読めなかった (error) ジョブは見直さない。同じ流れ・拠点・範囲の読みは、動いている間と
 * 読み終えて 60 秒以内なら使い回す。
 */
import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('next-auth/react', () => ({ useSession: () => ({ data: null, status: 'loading' }) }));

import {
  DAILY_SYNC_POLL_MS,
  REUSE_READ_MS,
  clearRecentDailySyncReads,
  dailySyncReadKey,
  dailySyncReadSlot,
  monthJobPollMs,
  readPollMs,
  rememberDailySyncRead,
  reusableDailySyncRead,
  type DailySyncReadView,
  type MonthStartJobView,
} from '@/lib/queries/dailySync';

function readView(jobStatus: string, runStatus: string): DailySyncReadView {
  return {
    job: { id: 'job-1', status: jobStatus, done: 1, total: 1, error: null },
    run: {
      id: 'r',
      kind: 'plan_import',
      status: runStatus,
      sync_date: '2026-12-07',
      read_at: null,
      range: null,
      notes: {},
      counts: {},
      stop_reason: null,
      stop_reason_label: null,
      can_run: false,
    },
    items: [],
  };
}

function monthJob(status: string): MonthStartJobView {
  return {
    job: { id: 'job-1', status, error: null },
    state: { month: '2026-12', started: false, setting: null, base_rows: 0 },
  };
}

describe('読むジョブ', () => {
  it('まだ読めていない・読んでいる間は見直す', () => {
    expect(readPollMs({ status: 'pending', data: undefined })).toBe(DAILY_SYNC_POLL_MS);
    expect(readPollMs({ status: 'success', data: readView('running', 'reading') })).toBe(
      DAILY_SYNC_POLL_MS,
    );
    expect(readPollMs({ status: 'success', data: readView('completed', 'reading') })).toBe(
      DAILY_SYNC_POLL_MS,
    );
  });

  it('できた・止まった・読めなかったら見直さない', () => {
    expect(readPollMs({ status: 'success', data: readView('completed', 'ready') })).toBe(false);
    expect(readPollMs({ status: 'success', data: readView('failed', 'failed') })).toBe(false);
    expect(readPollMs({ status: 'error', data: undefined })).toBe(false);
    expect(readPollMs({ status: 'error', data: readView('running', 'reading') })).toBe(false);
  });
});

describe('始めるジョブ', () => {
  it('動いている間だけ見直し、読めなかったら止める', () => {
    expect(monthJobPollMs({ status: 'pending', data: undefined })).toBe(DAILY_SYNC_POLL_MS);
    expect(monthJobPollMs({ status: 'success', data: monthJob('running') })).toBe(
      DAILY_SYNC_POLL_MS,
    );
    expect(monthJobPollMs({ status: 'success', data: monthJob('completed') })).toBe(false);
    expect(monthJobPollMs({ status: 'error', data: undefined })).toBe(false);
  });
});

describe('開き直したときの読みの使い回し', () => {
  const slot = dailySyncReadSlot('plan_import', 'o1', 'today');

  beforeEach(() => {
    clearRecentDailySyncReads();
  });

  it('覚えていなければ使い回さない', () => {
    expect(reusableDailySyncRead(new QueryClient(), 'plan_import', slot)).toBeNull();
  });

  it('立てたばかり (まだ読めていない) なら 60 秒は使い回す', () => {
    const qc = new QueryClient();
    rememberDailySyncRead(slot, 'job-1', null);
    const now = Date.now();
    expect(reusableDailySyncRead(qc, 'plan_import', slot, now)?.jobId).toBe('job-1');
    expect(reusableDailySyncRead(qc, 'plan_import', slot, now + REUSE_READ_MS + 1)).toBeNull();
    // 範囲が違えば別の読み。
    expect(
      reusableDailySyncRead(qc, 'plan_import', dailySyncReadSlot('plan_import', 'o1', 'tomorrow')),
    ).toBeNull();
  });

  it('読んでいる間は使い回し、読み終えたら 60 秒まで', () => {
    const qc = new QueryClient();
    rememberDailySyncRead(slot, 'job-1', '夕方の注意');
    const key = dailySyncReadKey('plan_import', 'job-1');
    qc.setQueryData(key, readView('running', 'reading'));
    const later = Date.now() + 10 * REUSE_READ_MS;
    expect(reusableDailySyncRead(qc, 'plan_import', slot, later)?.evening).toBe('夕方の注意');

    qc.setQueryData(key, readView('completed', 'ready'));
    const done = qc.getQueryState(key)!.dataUpdatedAt;
    expect(reusableDailySyncRead(qc, 'plan_import', slot, done + 1000)?.jobId).toBe('job-1');
    expect(reusableDailySyncRead(qc, 'plan_import', slot, done + REUSE_READ_MS + 1)).toBeNull();
  });

  it('止まった読みは使い回さない', () => {
    const qc = new QueryClient();
    rememberDailySyncRead(slot, 'job-1', null);
    qc.setQueryData(dailySyncReadKey('plan_import', 'job-1'), readView('failed', 'failed'));
    expect(reusableDailySyncRead(qc, 'plan_import', slot)).toBeNull();
  });
});
