/**
 * カイポケの確認画面 (「ロボットではありません」) で連携が止まっているときの操作
 * (設計 kaipoke-human-check-design-2026-12-26)。
 *   - 停止を解く (管理者だけ・カイポケへはつながない)
 *   - 職員がカイポケの画面で保存した CSV を読む (取り込みは今の smart-inbound-apply を使う)
 */
'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';

import { fetcher } from '@/lib/api/fetcher';
import type { HumanCheck, SmartInboundPreviewStatus } from '@/lib/schemas/integration';

export function useClearHumanCheck() {
  const { data: session } = useSession();
  const qc = useQueryClient();
  return useMutation<HumanCheck, Error, void>({
    mutationFn: () =>
      fetcher<HumanCheck>('/api/v1/integrations/human-check/clear', {
        method: 'POST',
        accessToken: session?.accessToken ?? null,
        refreshToken: session?.refreshToken ?? null,
      }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['integrations', 'live'] }),
  });
}

export interface ManualCsvPreviewVars {
  weekStart: string;
  /** 月 (YYYY-MM) ごとのファイル。月をまたぐ週は 2 つ。 */
  files: { month: string; file: File }[];
}

export function useManualCsvPreview() {
  const { data: session } = useSession();
  return useMutation<SmartInboundPreviewStatus, Error, ManualCsvPreviewVars>({
    mutationFn: ({ weekStart, files }) => {
      const form = new FormData();
      form.append('weekStart', weekStart);
      for (const { month, file } of files) {
        form.append('months', month);
        form.append('files', file);
        // 古いファイルでないかをサーバーが見る (ブラウザの申告なので、人の確かめと合わせて使う)。
        form.append('lastModified', String(file.lastModified));
      }
      return fetcher<SmartInboundPreviewStatus>('/api/v1/integrations/smart-inbound-preview/csv', {
        method: 'POST',
        body: form,
        accessToken: session?.accessToken ?? null,
        refreshToken: session?.refreshToken ?? null,
        signal: AbortSignal.timeout(90_000),
      });
    },
  });
}
