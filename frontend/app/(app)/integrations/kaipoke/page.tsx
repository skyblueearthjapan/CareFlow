'use client';

/**
 * カイポケ連携 — 前の画面 (既定) と新しい画面を描き分けるだけ
 * (設計 docs/plans/renkei-old-screen-default-design-2026-12-07.md §3-2)。
 *
 * - 前の画面 (_legacy/LegacyKaipokePage)：左にようす・右に操作・下に大きな表 (12/5 より前の並び)。
 * - 新しい画面 (_components/NewKaipokePage)：月末の準備・月の締め・困ったとき (12/5 の並び)。
 * どちらを開くかは人ごとにブラウザへ覚えさせる (useKaipokeView)。送る仕組みはどちらも同じ。
 */
import { Suspense } from 'react';

import { useKaipokeView } from '@/lib/hooks/useKaipokeView';

import { NewKaipokePage } from './_components/NewKaipokePage';
import { LegacyKaipokePage } from './_legacy/LegacyKaipokePage';

export default function KaipokeIntegrationPage() {
  // useKaipokeView が useSearchParams を使うため Suspense で包む (打刻履歴 /records と同じ)。
  return (
    <Suspense fallback={null}>
      <KaipokeIntegrationView />
    </Suspense>
  );
}

function KaipokeIntegrationView() {
  const { view, setView } = useKaipokeView();
  if (view === null) return null;
  return view === 'new' ? (
    <NewKaipokePage onUseOld={() => setView('old')} />
  ) : (
    <LegacyKaipokePage
      onUseNew={() => setView('new')}
      onPeekNew={() => setView('new', { once: true })}
    />
  );
}
