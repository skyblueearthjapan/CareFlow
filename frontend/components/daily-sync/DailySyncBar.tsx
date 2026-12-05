'use client';

/**
 * DailySyncBar — スケジュールの画面の上の帯に置く「今日の同期」のボタン 2 つ (§3-1)。
 *
 *   ［⇩ カイポケから取り込む］(今日／明日／今週) ［⇧ カイポケへ送る］(日／週／月)
 *
 * 押すと確かめの一覧の窓が開き、カイポケを読む (見るだけ・段階 1)。
 * 管理者で、旗 `kaipoke_daily_sync` が ON の拠点があるときだけ出す (既定は何も出さない)。
 */
import * as React from 'react';
import { useSession } from 'next-auth/react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { isAdminRole } from '@/lib/rbac';
import { useDailySyncOffices, type DailySyncKind } from '@/lib/queries/dailySync';
import { cn } from '@/lib/utils';

import { DailySyncPanel } from './DailySyncPanel';

const TITLES: Record<Exclude<DailySyncKind, 'actual_send'>, { title: string; desc: string }> = {
  plan_import: {
    title: '⇩ カイポケから取り込む',
    desc: 'カイポケで変わった予定を確かめます。印の付いた行を、らく助へ取り込みます。',
  },
  plan_send: {
    title: '⇧ カイポケへ送る',
    desc: 'らく助で変えて、まだカイポケへ送っていない予定を確かめます。',
  },
};

/** 拠点を選ぶ (旗が ON の拠点が 2 つ以上のときだけ出す)。 */
export function OfficePicker({
  offices,
  value,
  onChange,
}: {
  offices: ReadonlyArray<{ id: string; name: string }>;
  value: string;
  onChange: (id: string) => void;
}) {
  if (offices.length < 2) return null;
  return (
    <label className="flex items-center gap-2 text-sm">
      <span>拠点</span>
      <select
        aria-label="拠点"
        className="h-9 rounded-md border border-border-default px-2 text-sm"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {offices.map((o) => (
          <option key={o.id} value={o.id}>
            {o.name}
          </option>
        ))}
      </select>
    </label>
  );
}

export function DailySyncBar({ className }: { className?: string }) {
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const offices = useDailySyncOffices(isAdmin);
  const [officeId, setOfficeId] = React.useState<string>('');
  const [open, setOpen] = React.useState<Exclude<DailySyncKind, 'actual_send'> | null>(null);

  const current = offices.find((o) => o.id === officeId)?.id ?? offices[0]?.id ?? '';
  if (!isAdmin || offices.length === 0) return null;

  return (
    <div
      className={cn(
        'flex flex-wrap items-center gap-2 rounded-md border border-border-default bg-bg-base px-3 py-2 text-sm',
        className,
      )}
      role="group"
      aria-label="今日の同期"
      data-testid="daily-sync-bar"
    >
      <span className="font-bold">今日の同期</span>
      <span className="text-xs text-text-secondary">確かめの一覧（見るだけ）</span>
      <OfficePicker offices={offices} value={current} onChange={setOfficeId} />
      <Button type="button" variant="outline" onClick={() => setOpen('plan_import')}>
        ⇩ カイポケから取り込む
      </Button>
      <Button type="button" variant="outline" onClick={() => setOpen('plan_send')}>
        ⇧ カイポケへ送る
      </Button>
      <Dialog open={open !== null} onOpenChange={(v) => (v ? undefined : setOpen(null))}>
        <DialogContent className="max-h-[90vh] max-w-5xl">
          {open ? (
            <>
              <DialogHeader>
                <DialogTitle>{TITLES[open].title}</DialogTitle>
                <DialogDescription className="text-sm">{TITLES[open].desc}</DialogDescription>
              </DialogHeader>
              <DailySyncPanel key={`${open}-${current}`} kind={open} officeId={current} autoRead />
            </>
          ) : null}
        </DialogContent>
      </Dialog>
    </div>
  );
}
