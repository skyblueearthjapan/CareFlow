/**
 * ダッシュボードの見出しの横に置く「キャンセル見込み ＋N」のボタン。
 * 押すと窓が開き、月を選んでキャンセル見込みを 1 件ずつ選ぶ。
 * 一般 (readOnly) は窓の中を見るだけ (staff-view-all-design-2026-12-20・判定の PUT は管理者だけ)。
 *
 * ＋N = 今月と前の月の未判定の件数の合計 (月の終わりの週は、次の月に入ってから選ぶことが多いため)。
 * 窓を開いたときの月は今月。今月に未判定がなく前の月にだけあるときは、前の月で開く。
 *
 * 設計: docs/plans/staff-cancel-rate-design-2026-12-10.md §4。
 */
'use client';

import * as React from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { todayJst } from '@/lib/dashboard-period';
import { addMonths, fmtMonthJp } from '@/lib/leave-sheet';
import { useCancelCandidates } from '@/lib/queries/cancelRate';

import { CancelCandidateList } from './CancelCandidateList';

export function CancelCandidatesButton({ readOnly = false }: { readOnly?: boolean }) {
  // 今月は、窓を開いたときと画面に戻ったときに読み直す (開いたまま月が替わっても今月を合わせる)。
  const [thisMonth, setThisMonth] = React.useState(() => todayJst().slice(0, 7));
  React.useEffect(() => {
    const onFocus = () => setThisMonth(todayJst().slice(0, 7));
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, []);
  const prevMonth = addMonths(thisMonth, -1);
  // 件数だけを見る (未判定だけを読む。窓の「未判定だけ」と同じ読み込みを使い回す)。
  const current = useCancelCandidates(thisMonth, true);
  const previous = useCancelCandidates(prevMonth, true);
  const currentCount = current.data?.undecided_count ?? 0;
  const previousCount = previous.data?.undecided_count ?? 0;
  // 読めなかった月があるときは「？」を付ける (0 件と見分けるため)。読めた月の件数だけを出す。
  const count = (current.isError ? 0 : currentCount) + (previous.isError ? 0 : previousCount);
  const failed = current.isError || previous.isError;
  const bothFailed = current.isError && previous.isError;
  const failedText = bothFailed
    ? '件数を読めませんでした'
    : current.isError
      ? '今月の件数を読めませんでした'
      : '前の月の件数を読めませんでした';

  const [open, setOpen] = React.useState(false);
  const [month, setMonth] = React.useState(thisMonth);

  function openDialog() {
    const nowMonth = todayJst().slice(0, 7);
    setThisMonth(nowMonth);
    // 前の月で開くのは、今月の件数を読めて 0 件のときだけ。
    const onlyPrevious =
      nowMonth === thisMonth && current.isSuccess && currentCount === 0 && previousCount > 0;
    setMonth(onlyPrevious ? prevMonth : nowMonth);
    setOpen(true);
  }

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="md"
        onClick={openDialog}
        aria-label={
          failed
            ? bothFailed
              ? `キャンセル見込み（${failedText}）`
              : `キャンセル見込み（未判定 ${count} 件・${failedText}）`
            : count > 0
              ? `キャンセル見込み（未判定 ${count} 件）`
              : 'キャンセル見込み'
        }
        title={failed ? failedText : undefined}
        data-testid="cancel-candidates-button"
      >
        キャンセル見込み
        {(failed || count > 0) && (
          <span
            className="rounded-full bg-warning-bg px-2 text-sm font-bold tnum text-warning-strong"
            data-testid="cancel-candidates-badge"
          >
            {bothFailed ? '＋?' : failed ? `＋${count}?` : `＋${count}`}
          </span>
        )}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-4xl">
          <DialogHeader>
            <DialogTitle className="font-serif text-xl">キャンセル見込み</DialogTitle>
            <DialogDescription className="text-sm">
              {readOnly
                ? '管理者が選んだ結果は、職員のカードに出るキャンセルの件数と率に入ります。'
                : '選んだ結果は、職員のカードに出るキャンセルの件数と率に入ります。'}
            </DialogDescription>
          </DialogHeader>
          <CancelCandidateList
            month={month}
            readOnly={readOnly}
            toolbar={
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  aria-label="前の月"
                  onClick={() => setMonth((m) => addMonths(m, -1))}
                >
                  <ChevronLeft className="h-4 w-4" />
                </Button>
                <span
                  className="min-w-[7rem] text-center text-base font-bold tnum"
                  data-testid="cancel-month"
                >
                  {fmtMonthJp(month)}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  aria-label="次の月"
                  disabled={month >= thisMonth}
                  onClick={() => setMonth((m) => addMonths(m, 1))}
                >
                  <ChevronRight className="h-4 w-4" />
                </Button>
              </div>
            }
          />
        </DialogContent>
      </Dialog>
    </>
  );
}
