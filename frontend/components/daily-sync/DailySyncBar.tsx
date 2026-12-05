'use client';

/**
 * 今日の同期の、帯まわりの部品 (§3-1・連携の段階 3 §16-2)。
 *
 * 帯そのものは `SyncBar` の 1 行だけ (同じ名前のボタンを 2 行並べない)。ここには
 * 旗の判定 (`useDailySyncBand`)・拠点を選ぶ欄 (`OfficePicker`)・確かめの一覧の窓
 * (`DailySyncDialog`) を置く。窓を開くとカイポケを読む (見るだけ・段階 1)。
 */
import * as React from 'react';
import { useSession } from 'next-auth/react';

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
  label = '拠点',
  compact = false,
}: {
  offices: ReadonlyArray<{ id: string; name: string }>;
  value: string;
  onChange: (id: string) => void;
  /** 欄の名前 (帯の中では「一覧の拠点」)。 */
  label?: string;
  /** 帯の中に置くとき (高さ h-8・文字 13px で帯のボタンにそろえる)。 */
  compact?: boolean;
}) {
  if (offices.length < 2) return null;
  return (
    <label className={cn('flex items-center gap-2', compact ? 'text-[13px]' : 'text-sm')}>
      <span>{label}</span>
      <select
        aria-label={label}
        className={cn(
          'rounded-md border border-border-default px-2',
          compact ? 'h-8 text-[13px]' : 'h-9 text-sm',
        )}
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

/**
 * 帯 (スケジュールの画面の上の 1 行) で使う、今日の同期の拠点。
 *
 * 管理者で、旗 `kaipoke_daily_sync` が ON の拠点があるときだけ `on` になる。
 * スケジュールで拠点を 1 つ選んでいるときは、その拠点の旗だけで決める (段階 3 §16-2)。
 * 「全拠点」のときは旗が ON の拠点を並べ、2 つ以上なら帯に拠点を選ぶ欄を出す。
 */
export function useDailySyncBand(scheduleOfficeId: string | null = null) {
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const flagged = useDailySyncOffices(isAdmin);
  const offices = scheduleOfficeId ? flagged.filter((o) => o.id === scheduleOfficeId) : flagged;
  const [picked, setPicked] = React.useState<string>('');
  const officeId = offices.find((o) => o.id === picked)?.id ?? offices[0]?.id ?? '';
  return {
    on: isAdmin && offices.length > 0,
    offices,
    officeId,
    setOfficeId: setPicked,
  };
}

/**
 * 今日の同期の確かめの一覧の窓 (見るだけ・段階 1)。帯の ⇩・⇧ の欄の［一覧を開く］から開く。
 * `kind` が null の間は閉じている。
 */
export function DailySyncDialog({
  kind,
  officeId,
  onClose,
}: {
  kind: Exclude<DailySyncKind, 'actual_send'> | null;
  officeId: string;
  onClose: () => void;
}) {
  return (
    <Dialog open={kind !== null} onOpenChange={(v) => (v ? undefined : onClose())}>
      <DialogContent className="max-h-[90vh] max-w-5xl" data-testid="daily-sync-dialog">
        {kind ? (
          <>
            <DialogHeader>
              <DialogTitle>{TITLES[kind].title}（今日の同期の一覧）</DialogTitle>
              <DialogDescription className="text-sm">{TITLES[kind].desc}</DialogDescription>
            </DialogHeader>
            <DailySyncPanel key={`${kind}-${officeId}`} kind={kind} officeId={officeId} autoRead />
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
