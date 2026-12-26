'use client';

/**
 * ManualCsvSection — 職員がカイポケの画面で保存した CSV から取り込む入口
 * (設計 kaipoke-human-check-design-2026-12-26 段階 2)。
 *
 * ここでは CSV を選んで読むところまで。読んだ結果・確かめの窓・取り込みは InboundControls の
 * 今の流れをそのまま使う。カイポケへはつながないので、連携が止まっていても使える。
 */
import { useState } from 'react';

import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useManualCsvPreview } from '@/lib/queries/kaipokeHumanCheck';

import { type InboundVm, fmtLocalDate } from './useInbound';

/** 週 (月〜日) がかかる月 (YYYY-MM)。月をまたぐ週は 2 つ。 */
export function weekMonths(weekStart: Date): string[] {
  const sunday = new Date(weekStart);
  sunday.setDate(sunday.getDate() + 6);
  return [...new Set([weekStart, sunday].map((d) => fmtLocalDate(d).slice(0, 7)))];
}

const monthLabel = (m: string) => `${Number(m.slice(0, 4))}年${Number(m.slice(5, 7))}月`;

export function ManualCsvSection({ vm }: { vm: InboundVm }) {
  const blocked = useKaipokeBlocked();
  // 止まっている間は開いておく。人が開け閉めしたら、それに従う。
  const [picked, setPicked] = useState<boolean | null>(null);
  const open = picked ?? blocked;
  return (
    <div
      id="trouble-csv"
      className="mb-5 scroll-mt-4 rounded-md border border-border-default px-3 py-2"
      data-testid="manual-csv-section"
    >
      <button
        type="button"
        className="text-sm font-medium text-text-primary"
        aria-expanded={open}
        onClick={() => setPicked(!open)}
        data-testid="manual-csv-toggle"
      >
        {open ? '▾' : '▸'} 保存した CSV を読み込む（カイポケにつながらないとき）
      </button>
      {open && <ManualCsvForm key={fmtLocalDate(vm.weekStart)} vm={vm} />}
    </div>
  );
}

function ManualCsvForm({ vm }: { vm: InboundVm }) {
  const { weekStart, busy, fetching, applying, readManualCsv } = vm;
  const months = weekMonths(weekStart);
  const [files, setFiles] = useState<Record<string, File | undefined>>({});
  const preview = useManualCsvPreview();
  const chosen = months.flatMap((month) => {
    const file = files[month];
    return file ? [{ month, file }] : [];
  });

  return (
    <div className="mt-2 space-y-3 text-sm">
      <div className="text-text-secondary">
        <p>カイポケの画面で、次の順に CSV を保存します。</p>
        <ol className="ml-5 list-decimal">
          <li>訪問看護の画面で、上の「各種情報出力」を開き、「スケジュール表」を選びます。</li>
          <li>
            サービス提供年月を{months.map(monthLabel).join('と')}
            にし、予定実績区分は「予定」にします。
          </li>
          <li>職員や担当で絞らず、全員分のまま「CSV出力」を押します。</li>
        </ol>
        {months.length > 1 && <p>この週は月をまたぐので、CSV は月ごとに 2 つ要ります。</p>}
        <p className="font-medium text-text-primary">
          イベントは含みません。取り込んでも、らく助のイベントは変わりません。
        </p>
      </div>
      {months.map((m) => (
        <label key={m} className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{monthLabel(m)}の CSV</span>
          <input
            type="file"
            accept=".csv,text/csv"
            disabled={busy || fetching || applying}
            onChange={(e) => {
              const file = e.target.files?.[0];
              preview.reset();
              setFiles((prev) => ({ ...prev, [m]: file }));
            }}
            data-testid={`manual-csv-file-${m}`}
          />
        </label>
      ))}
      <Button
        size="sm"
        disabled={chosen.length < months.length || busy || fetching || applying}
        onClick={() =>
          void readManualCsv((week) => preview.mutateAsync({ weekStart: week, files: chosen }))
        }
        data-testid="manual-csv-read"
      >
        {preview.isPending ? 'CSV を読んでいます…' : 'CSV を読んで確かめる'}
      </Button>
      {preview.isError && (
        <Alert variant="destructive" data-testid="manual-csv-error">
          <AlertTitle>この CSV は取り込めません</AlertTitle>
          <AlertDescription className="whitespace-pre-line">
            {apiErrorMessage(preview.error, 'CSV を読めませんでした')}
          </AlertDescription>
        </Alert>
      )}
    </div>
  );
}
