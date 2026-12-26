'use client';

/**
 * 連携のページの外 (スケジュール・記録・休み・受け入れ枠) で、カイポケの確認画面で止まっている間に
 * 読む・送るボタンを押せなくするための囲い (設計 kaipoke-human-check-design-2026-12-26 段階 1)。
 *
 * 停止の状態は useKaipokeLive (管理者だけ読む) から取る。中の部品は useKaipokeBlocked() を見る。
 */
import type { ReactNode } from 'react';

import { useKaipokeLive } from '@/lib/queries/integrations';

import { blockedValue, KaipokeBlockedProvider } from './KaipokeHumanCheck';

export function KaipokeBlockedGate({ children }: { children: ReactNode }) {
  const live = useKaipokeLive();
  return (
    <KaipokeBlockedProvider value={blockedValue(live.data?.humanCheck)}>
      {children}
    </KaipokeBlockedProvider>
  );
}
