'use client';

/**
 * 「実績を送る」タブ (kaipoke-daily-sync-design §3-1・§3-2 の C)。
 *
 * ［⇧ 実績をカイポケへ送る］の確かめの一覧 (範囲＝日／週／月)。見るだけ (段階 1)。
 * 管理者で、旗 `kaipoke_daily_sync` が ON の拠点があるときだけタブが出る (records/page.tsx)。
 */
import * as React from 'react';

import { OfficePicker } from '@/components/daily-sync/DailySyncBar';
import { DailySyncPanel } from '@/components/daily-sync/DailySyncPanel';
import type { DailySyncOffice } from '@/lib/queries/dailySync';

export function ActualSendTab({ offices }: { offices: ReadonlyArray<DailySyncOffice> }) {
  const [officeId, setOfficeId] = React.useState('');
  const current = offices.find((o) => o.id === officeId)?.id ?? offices[0]?.id ?? '';
  if (!current) return null;
  return (
    <div className="flex flex-col gap-3 rounded-md border border-border-default bg-bg-base p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-base font-bold">⇧ 実績をカイポケへ送る</h2>
        <OfficePicker offices={offices} value={current} onChange={setOfficeId} />
      </div>
      <p className="text-sm text-text-secondary">
        前の日までの QR
        の実績で、カイポケの実績と違う行を確かめます。実績の同期を始めた日より前は出しません。
      </p>
      <DailySyncPanel key={current} kind="actual_send" officeId={current} />
    </div>
  );
}
