'use client';

/**
 * EmergencyStopButton — 動いている操作の［止める］（確認ダイアログ付き・設計 renkei-page-redesign §3-6）。
 *
 * kaipoke は単一スロットで、停止は「現在処理中の1件が完了してから」効く
 * グレースフル停止。旧 GAS の巨大赤ボタンを、CareFlow のトーンで落ち着いた
 * 確認フローに置き換えたもの。
 */
import { useState } from 'react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

export function EmergencyStopButton({
  onConfirm,
  pending,
}: {
  onConfirm: () => void;
  pending: boolean;
}) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="border-error text-error hover:bg-error-bg"
        onClick={() => setOpen(true)}
        disabled={pending}
      >
        止める
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>止めますか？</DialogTitle>
            <DialogDescription>
              いま動いている 1
              件が終わったところで止めます。ここまで送った分は残ります。残りは送りません。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              続ける
            </Button>
            <Button
              variant="destructive"
              disabled={pending}
              onClick={() => {
                onConfirm();
                setOpen(false);
              }}
            >
              止める
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
