'use client';

/**
 * /integrations — 管理の画面「使った量と地図の控え」(管理者だけ)。
 *
 * カイポケ連携の画面から、カイポケと関係のない 2 つをここへ移した (renkei-page-redesign §8・12/5)：
 *   - 使った量：音声記録の利用状況 (VoiceUsageCard)  … #voice-usage
 *   - 地図の控え：住所の位置の控え (GeocodingCacheList) … #geocoding
 * 入口はカイポケ連携の画面の右上［設定］の中。
 */
import { Suspense } from 'react';
import Link from 'next/link';
import { useSession } from 'next-auth/react';

import { RakusukeTitle } from '@/components/brand/Rakusuke';
import { VoiceUsageCard } from '@/components/records/VoiceUsageCard';
import { Card } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { useScrollToHash } from '@/lib/hooks/useScrollToHash';

import { GeocodingCacheList } from './_components/GeocodingCacheList';

function IntegrationsPageInner() {
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === 'admin';
  // ［設定］の「使った量」(#voice-usage) から開いたとき、読み込みが落ち着いてからその場所へ移る。
  useScrollToHash(isAdmin);

  if (!isAdmin) {
    return (
      <section className="space-y-4">
        <Header />
        <Card className="p-5">
          <p className="text-sm text-text-muted">この画面は管理者だけが使えます。</p>
        </Card>
      </section>
    );
  }

  return (
    <section className="space-y-4">
      <Header />
      <div id="voice-usage" className="scroll-mt-4">
        <VoiceUsageCard />
      </div>
      <Card id="geocoding" className="scroll-mt-4 p-5">
        <GeocodingCacheList />
      </Card>
    </section>
  );
}

function Header() {
  return (
    <header className="space-y-1">
      <p className="text-xs text-text-muted">
        <Link className="text-brand-primary hover:underline" href="/integrations/kaipoke">
          ← カイポケ連携
        </Link>
      </p>
      <RakusukeTitle
        pose="idea"
        title="使った量と地図の控え"
        subtitle="音声記録の使った量と、住所から調べた地図の位置の控え（管理者だけ）"
      />
    </header>
  );
}

export default function IntegrationsPage() {
  return (
    <Suspense
      fallback={
        <div className="space-y-3">
          <Skeleton className="h-8 w-48" />
          <Skeleton className="h-32 w-full" />
        </div>
      }
    >
      <IntegrationsPageInner />
    </Suspense>
  );
}
