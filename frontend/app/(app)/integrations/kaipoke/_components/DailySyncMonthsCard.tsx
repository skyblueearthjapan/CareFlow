'use client';

/**
 * DailySyncMonthsCard — 連携の画面の［この月の同期を始める］(kaipoke-daily-sync-design §4-5・§5-3)。
 *
 * 予定: 月ごとに「始めた／まだ」と、結んだ数 (そろった・向き不明) を出す。月の予定を送り終えた
 * 後に押すと、カイポケの予定を読んで、らく助の訪問と結んだ基準を置く (書くのは今日の同期の表だけ)。
 * もう始めた月は［もう一度始める］で確かめてから置き直す。今の画面の取り込みの後に基準を
 * 進められなかった月は「この月はもう一度始める必要があります」と出す。
 * 実績: ［実績の同期を始める］を押した日から、実績を送るの一覧に出す。
 *
 * 管理者で、旗 `kaipoke_daily_sync` が ON の拠点があるときだけ出す。
 *
 * 連携の画面の「月末の準備」の 3 では month を渡す (renkei-page-redesign §3-2)：選んだ月の行だけを
 * 前に出し、ほかの月と実績の同期は［詳しく］の中へ置く (前の月・いまの月も、ここから始められる)。
 */
import * as React from 'react';
import { useSession } from 'next-auth/react';
import { toast } from 'sonner';

import { useKaipokeBlocked } from '@/components/integrations/KaipokeHumanCheck';
import { OfficePicker } from '@/components/daily-sync/DailySyncBar';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { isAdminRole } from '@/lib/rbac';
import {
  dailySyncMonthsKey,
  useDailySyncMonthJob,
  useDailySyncMonths,
  useDailySyncOffices,
  useStartDailySyncActual,
  useStartDailySyncMonth,
  type MonthStateView,
} from '@/lib/queries/dailySync';
import { useQueryClient } from '@tanstack/react-query';

function monthLabel(month: string): string {
  const [y, m] = month.split('-');
  return `${y}年${Number(m)}月`;
}

function fmtDateTime(iso: string): string {
  return new Date(iso).toLocaleString('ja-JP', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** 結んだ数の説明 (そろった・向き不明)。 */
export function countsText(counts: Record<string, number> | null | undefined): string {
  if (!counts) return '';
  const unknown = (counts.differs ?? 0) + (counts.local_only ?? 0) + (counts.kaipoke_only ?? 0);
  return `そろった ${counts.paired ?? 0} 件・向き不明 ${unknown} 件`;
}

type Confirm = { kind: 'plan'; month: string } | { kind: 'actual' };

export function DailySyncMonthsCard({ month }: { month?: string } = {}) {
  const blocked = useKaipokeBlocked();
  const { data: session, status } = useSession();
  const isAdmin = status === 'authenticated' && isAdminRole(session?.user?.role);
  const offices = useDailySyncOffices(isAdmin);
  const [officeId, setOfficeId] = React.useState('');
  const current = offices.find((o) => o.id === officeId)?.id ?? offices[0]?.id ?? null;
  const qc = useQueryClient();
  const overview = useDailySyncMonths(current);
  const startMonth = useStartDailySyncMonth();
  const startActual = useStartDailySyncActual();
  const [jobId, setJobId] = React.useState<string | null>(null);
  const job = useDailySyncMonthJob(jobId);
  const [confirm, setConfirm] = React.useState<Confirm | null>(null);

  const jobStatus = job.data?.job.status;
  React.useEffect(() => {
    if (!jobStatus || jobStatus === 'running' || !current) return;
    void qc.invalidateQueries({ queryKey: dailySyncMonthsKey(current) });
    if (jobStatus === 'failed') {
      toast.error(job.data?.job.error ?? '同期を始められませんでした');
    } else {
      toast.success(`${monthLabel(job.data?.state.month ?? '')}の同期を始めました`);
    }
    setJobId(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 決着したときだけ
  }, [jobStatus]);

  // 進み具合を読めなかった (404・500・つながらない) ときは、ジョブを手放してボタンを戻す。
  const jobFailed = !!jobId && job.isError;
  React.useEffect(() => {
    if (!jobFailed) return;
    toast.error(apiErrorMessage(job.error, '進み具合を読めませんでした。もう一度押してください'));
    setJobId(null);
    if (current) void qc.invalidateQueries({ queryKey: dailySyncMonthsKey(current) });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 読めなかったときだけ
  }, [jobFailed]);

  if (!isAdmin || !current) return null;

  const running = !!jobId || !!overview.data?.running_job_id;

  const onStartMonth = (m: MonthStateView, reseed = false) => {
    startMonth.mutate(
      { officeId: current, month: m.month, reseed },
      {
        onSuccess: (res) => {
          if (res.needs_reseed_confirm) {
            setConfirm({ kind: 'plan', month: m.month });
            return;
          }
          setJobId(res.job_id);
        },
        onError: (e) => toast.error(apiErrorMessage(e, '同期を始められませんでした')),
      },
    );
  };

  const onStartActual = (reseed = false) => {
    startActual.mutate(
      { officeId: current, reseed },
      {
        onSuccess: (res) => {
          if (res.needs_reseed_confirm) {
            setConfirm({ kind: 'actual' });
            return;
          }
          toast.success('実績の同期を始めました');
        },
        onError: (e) => toast.error(apiErrorMessage(e, '実績の同期を始められませんでした')),
      },
    );
  };

  const actual = overview.data?.actual;
  const allMonths = overview.data?.months ?? [];
  const mainMonths = month ? allMonths.filter((m) => m.month === month) : allMonths;
  const otherMonths = month ? allMonths.filter((m) => m.month !== month) : [];

  const monthRow = (m: MonthStateView) => (
    <li key={m.month} className="flex flex-wrap items-center gap-3 px-3 py-2">
      <span className="w-24 font-bold">{monthLabel(m.month)}</span>
      {m.started && m.setting ? (
        <>
          <Badge variant="success">始めました</Badge>
          <span className="text-text-secondary">
            {fmtDateTime(m.setting.started_at)}・{countsText(m.setting.counts)}
          </span>
          {m.needs_reseed ? (
            <span role="status" className="font-bold text-warning">
              この月はもう一度始める必要があります
            </span>
          ) : null}
        </>
      ) : (
        <Badge variant="secondary">まだです</Badge>
      )}
      <Button
        type="button"
        size="sm"
        variant={m.started ? 'outline' : 'default'}
        className="ml-auto"
        disabled={running || startMonth.isPending || blocked}
        onClick={() => onStartMonth(m)}
      >
        {m.started ? 'もう一度始める…' : 'この月の同期を始める'}
      </Button>
    </li>
  );

  const actualRow = (
    <div className="flex flex-wrap items-center gap-3 rounded-md border border-border-default px-3 py-2">
      <span className="font-bold">実績</span>
      {actual?.started && actual.setting ? (
        <>
          <Badge variant="success">始めました</Badge>
          <span className="text-text-secondary">
            {actual.setting.effective_date} から実績を送るの一覧に出します
          </span>
        </>
      ) : (
        <Badge variant="secondary">まだです</Badge>
      )}
      <Button
        type="button"
        size="sm"
        variant={actual?.started ? 'outline' : 'default'}
        className="ml-auto"
        disabled={startActual.isPending || blocked}
        onClick={() => onStartActual()}
      >
        {actual?.started ? 'もう一度始める…' : '実績の同期を始める'}
      </Button>
    </div>
  );

  return (
    <section
      aria-label="今日の同期を始める"
      className={
        month
          ? 'flex flex-col gap-3 text-sm'
          : 'flex flex-col gap-3 rounded-md border border-border-default bg-bg-base p-4 text-sm'
      }
      data-testid="daily-sync-months"
    >
      {/* 見出しも拠点の欄も無いとき (札の中・1 拠点) は、空の行を作らない。 */}
      {(!month || offices.length > 1) && (
        <div className="flex flex-wrap items-center gap-3">
          {!month && <h2 className="text-base font-bold">今日の同期を始める</h2>}
          <OfficePicker offices={offices} value={current} onChange={setOfficeId} />
        </div>
      )}
      <p className="text-text-secondary">
        月の予定をカイポケへ送り終えたら［この月の同期を始める］を押します。カイポケの予定を読んで、らく助の訪問と結びます。結べない予定は「向き不明」として、取り込むの一覧で向きを選びます。どちらの予定にも書きません。
      </p>
      {overview.isError ? (
        <p role="alert" className="text-error">
          {apiErrorMessage(overview.error, '状態を読めませんでした')}
        </p>
      ) : null}
      {running ? (
        <p aria-live="polite" className="text-text-secondary">
          カイポケの予定を読んでいます…
        </p>
      ) : null}
      <ul className="flex flex-col divide-y divide-border-default rounded-md border border-border-default">
        {mainMonths.map(monthRow)}
      </ul>
      {month ? (
        <details className="rounded-md border border-border-default px-3 py-2">
          <summary className="cursor-pointer text-text-secondary">
            詳しく（ほかの月・実績の同期）
          </summary>
          <div className="mt-2 flex flex-col gap-3">
            {otherMonths.length > 0 && (
              <ul className="flex flex-col divide-y divide-border-default rounded-md border border-border-default">
                {otherMonths.map(monthRow)}
              </ul>
            )}
            {actualRow}
          </div>
        </details>
      ) : (
        actualRow
      )}

      <Dialog open={confirm !== null} onOpenChange={(v) => (v ? undefined : setConfirm(null))}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>
              {confirm?.kind === 'plan'
                ? `${monthLabel(confirm.month)}の同期をもう一度始めますか`
                : '実績の同期をもう一度始めますか'}
            </DialogTitle>
            <DialogDescription className="text-sm">
              {confirm?.kind === 'plan'
                ? 'この月はもう始めています。もう一度始めると、この月の基準を消して、カイポケの予定をもう一度読んで結びます。らく助の予定とカイポケには書きません。'
                : '実績はもう始めています。もう一度始めると、今日を始めた日にします。今日より前の実績は、連携の画面の「月の締め」で確かめてください。'}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setConfirm(null)}>
              やめる
            </Button>
            <Button
              type="button"
              onClick={() => {
                const c = confirm;
                setConfirm(null);
                if (c?.kind === 'plan') {
                  const m = overview.data?.months.find((x) => x.month === c.month);
                  if (m) onStartMonth(m, true);
                } else if (c?.kind === 'actual') {
                  onStartActual(true);
                }
              }}
            >
              もう一度始める
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
