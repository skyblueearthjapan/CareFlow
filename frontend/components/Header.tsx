'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { signOut, useSession } from 'next-auth/react';
import {
  Bell,
  BellOff,
  Check,
  KeyRound,
  LogOut,
  Menu,
  Settings,
  ShieldCheck,
  User,
} from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Skeleton } from '@/components/ui/skeleton';
import { useMarkAllRead, useMarkRead, useNotifications } from '@/lib/queries/notifications';
import { roleLabel } from '@/lib/schemas/staff';
import type { NotificationRead } from '@/lib/schemas/notification';
import { isAdminRole } from '@/lib/rbac';
import { cn } from '@/lib/utils';

/**
 * 「休み・勤務表」(/admin/leave) で開ける通知の種類 (backend/app/services/leave_notify.py):
 * 担当なしへ移した・新しい申請・承認した。開くのは管理者だけ。
 */
const LEAVE_SHEET_NOTIFICATION_TYPES: ReadonlySet<string> = new Set([
  'leave_unassigned',
  'leave_requested',
  'leave_approved',
]);

/**
 * 通知からその人・その日のマスを開く「休み・勤務表」の URL を作る。
 * `data` の staff_id・date を使う。`data` が無い古い通知だけ、題名・本文の最初の「M/D」から
 * 日付を読む (年は通知の時刻 JST の年で、半年より離れるなら前後の年)。日付が無ければ月を付けない。
 */
export function leaveSheetHrefFromNotice(
  n: Pick<NotificationRead, 'title' | 'body' | 'created_at'> & {
    type?: string;
    data?: Record<string, unknown> | null;
  },
): string {
  const date = typeof n.data?.date === 'string' ? n.data.date : null;
  // 担当なしの通知で 2 人以上をまとめたときは、先頭の 1 人に寄せず月だけで開く
  const items = n.data?.items;
  if (date && Array.isArray(items) && items.length >= 2) {
    return `/admin/leave?month=${date.slice(0, 7)}`;
  }
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) {
    const staff = typeof n.data?.staff_id === 'string' ? n.data.staff_id : null;
    return `/admin/leave?month=${date.slice(0, 7)}&date=${date}${
      staff ? `&staff=${encodeURIComponent(staff)}` : ''
    }`;
  }
  const m = /(\d{1,2})\/(\d{1,2})/.exec(`${n.title} ${n.body ?? ''}`);
  if (!m) return '/admin/leave';
  const month = Number(m[1]);
  const day = Number(m[2]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return '/admin/leave';
  const created = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tokyo' }).format(
    new Date(n.created_at),
  );
  const [cy = 0, cm = 1] = created.split('-').map(Number);
  let year = cy;
  if (month - cm > 6) year -= 1;
  else if (cm - month > 6) year += 1;
  const mm = String(month).padStart(2, '0');
  const dd = String(day).padStart(2, '0');
  return `/admin/leave?month=${year}-${mm}&date=${year}-${mm}-${dd}`;
}

/** カイポケ取り込み後に新しく出た無理・注意の通知 (backend feasibility_alerts.py)。 */
const FEASIBILITY_NOTIFICATION_TYPE = 'feasibility_after_import';

/**
 * 通知の `data.week_start` の週を、スケジュールの「職員・週・時間軸」で開く URL。
 * 週が読めないときは、その表示で今週を開く。
 */
export function scheduleWeekHrefFromNotice(n: { data?: Record<string, unknown> | null }): string {
  const ws = typeof n.data?.week_start === 'string' ? n.data.week_start : null;
  const base = '/schedule?unit=staff&day=week&view=timeline';
  return ws && /^\d{4}-\d{2}-\d{2}$/.test(ws) ? `${base}&week=${ws}` : base;
}

/**
 * SMS のお知らせのベル (type が sms_ で始まる) の開く先。サーバーが data.href に入れる
 * (お知らせ待ちは /schedule?sms=changes・ほかは /sms-notices)。アプリの中の道だけを開く。
 */
export function smsHrefFromNotice(n: {
  type: string;
  data?: Record<string, unknown> | null;
}): string | null {
  if (!n.type.startsWith('sms_')) return null;
  const href = n.data?.href;
  if (typeof href !== 'string' || !href.startsWith('/') || href.startsWith('//')) return null;
  return href;
}

/** 「来週のお知らせがまだ送られていません」のベル (golive E・backend changes.remind_week_notice)。 */
export const SMS_WEEK_REMINDER_TYPE = 'sms_week_reminder';

/** 「カイポケとのつながりが切れました」のベル (backend kaipoke/human_assist.py)。 */
const KAIPOKE_LOST_NOTIFICATION_TYPE = 'kaipoke_hold_lost';

/** SMS のベルのリンクの言葉。 */
export function smsNoticeLinkLabel(n: {
  type: string;
  data?: Record<string, unknown> | null;
}): string {
  if (n.type === SMS_WEEK_REMINDER_TYPE) return '来週のお知らせを開く';
  return smsHrefFromNotice(n)?.startsWith('/schedule')
    ? '予定のお知らせを開く'
    : 'お知らせの記録を開く';
}

interface HeaderProps {
  title?: string;
  onToggleSidebar: () => void;
}

export function Header({ title = 'らく助', onToggleSidebar }: HeaderProps) {
  return (
    <header className="flex h-[60px] items-center justify-between border-b border-border-default bg-bg-base px-4">
      <div className="flex items-center gap-3">
        <Button variant="ghost" size="icon" onClick={onToggleSidebar} aria-label="サイドバーを開閉">
          <Menu className="h-5 w-5" strokeWidth={1.75} />
        </Button>
      </div>

      <div className="flex items-center gap-2">
        <div className="mr-2 flex items-center gap-2">
          {/* eslint-disable-next-line @next/next/no-img-element -- 静的ブランド画像 (AuthedPhoto と同じ素 img 流儀) */}
          <img src="/brand/rakusuke-icon-round.png" alt="" className="h-8 w-auto" />
          <span className="font-serif text-lg font-bold text-text-primary">{title}</span>
        </div>
        {/* 並び順は PO 指定 (2026-07-10): 最適化ルール設定を最右端に。 */}
        <NotificationButton />
        <UserMenuButton />
        <AdminUsersButton />
        <SchedulingSettingsButton />
      </div>
    </header>
  );
}

// ============================================================
// Notification button + popover
// ============================================================

function NotificationButton() {
  const [open, setOpen] = useState(false);
  const { data: session } = useSession();
  const isAdmin = isAdminRole(session?.user?.role);
  const { data, isLoading, isError, refetch } = useNotifications({ limit: 30 });
  const markRead = useMarkRead();
  const markAllRead = useMarkAllRead();

  // 開いたタイミングで最新化（バックグラウンドポーリングは 60 秒間隔のため）
  useEffect(() => {
    if (open) void refetch();
  }, [open, refetch]);

  const items = data?.items ?? [];
  const unreadCount = items.filter((n) => n.read_at == null).length;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label="通知" className="relative">
          <Bell className="h-5 w-5" strokeWidth={1.75} />
          {unreadCount > 0 && (
            <span
              aria-label={`未読 ${unreadCount} 件`}
              className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-error px-1 text-[10px] font-bold leading-none text-white"
            >
              {unreadCount > 99 ? '99+' : unreadCount}
            </span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 max-w-[calc(100vw-2rem)] p-0">
        <div className="flex items-center justify-between border-b border-border-default px-3 py-2">
          <div className="flex items-center gap-2 text-sm font-medium">
            <Bell className="h-4 w-4 text-brand-primary" strokeWidth={1.75} />
            通知
          </div>
          {unreadCount > 0 && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => markAllRead.mutate()}
              disabled={markAllRead.isPending}
              className="h-7 px-2 text-xs"
            >
              <Check className="mr-1 h-3 w-3" />
              すべて既読
            </Button>
          )}
        </div>

        <div className="max-h-96 overflow-y-auto p-2">
          {isLoading && (
            <div className="space-y-2">
              <Skeleton className="h-14 w-full" />
              <Skeleton className="h-14 w-full" />
              <Skeleton className="h-14 w-full" />
            </div>
          )}

          {isError && (
            <p className="px-2 py-4 text-sm text-text-muted">通知の取得に失敗しました。</p>
          )}

          {!isLoading && !isError && items.length === 0 && (
            <div className="flex flex-col items-center justify-center gap-2 py-8 text-text-muted">
              <BellOff className="h-6 w-6" />
              <p className="text-sm">通知はありません</p>
            </div>
          )}

          {items.length > 0 && (
            <ul className="space-y-1">
              {items.map((n) => (
                <li key={n.id}>
                  <NotificationRow
                    item={n}
                    onTap={(id) => {
                      if (n.read_at == null) markRead.mutate(id);
                    }}
                  />
                  {isAdmin && LEAVE_SHEET_NOTIFICATION_TYPES.has(n.type) && (
                    <Link
                      href={leaveSheetHrefFromNotice(n)}
                      onClick={() => {
                        if (n.read_at == null) markRead.mutate(n.id);
                        setOpen(false);
                      }}
                      className="mt-1 inline-flex items-center px-2 text-xs font-medium text-brand-primary underline-offset-2 hover:underline"
                    >
                      休み・勤務表で開く
                    </Link>
                  )}
                  {isAdmin && n.type === FEASIBILITY_NOTIFICATION_TYPE && (
                    <Link
                      href={scheduleWeekHrefFromNotice(n)}
                      onClick={() => {
                        if (n.read_at == null) markRead.mutate(n.id);
                        setOpen(false);
                      }}
                      data-testid={`notification-open-week-${n.id}`}
                      className="mt-1 inline-flex items-center px-2 text-xs font-medium text-brand-primary underline-offset-2 hover:underline"
                    >
                      スケジュールでこの週を開く
                    </Link>
                  )}
                  {isAdmin && n.type === KAIPOKE_LOST_NOTIFICATION_TYPE && (
                    <Link
                      href="/integrations/kaipoke"
                      onClick={() => {
                        if (n.read_at == null) markRead.mutate(n.id);
                        setOpen(false);
                      }}
                      data-testid={`notification-open-kaipoke-${n.id}`}
                      className="mt-1 inline-flex items-center px-2 text-xs font-medium text-brand-primary underline-offset-2 hover:underline"
                    >
                      カイポケ連携を開く
                    </Link>
                  )}
                  {isAdmin && smsHrefFromNotice(n) && (
                    <Link
                      href={smsHrefFromNotice(n) ?? '/sms-notices'}
                      onClick={() => {
                        if (n.read_at == null) markRead.mutate(n.id);
                        setOpen(false);
                      }}
                      data-testid={`notification-open-sms-${n.id}`}
                      className="mt-1 inline-flex items-center px-2 text-xs font-medium text-brand-primary underline-offset-2 hover:underline"
                    >
                      {smsNoticeLinkLabel(n)}
                    </Link>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function NotificationRow({ item, onTap }: { item: NotificationRead; onTap: (id: string) => void }) {
  const unread = item.read_at == null;
  return (
    <button
      type="button"
      onClick={() => onTap(item.id)}
      className={cn(
        'flex w-full flex-col items-start gap-1 rounded-md border border-border-default p-2 text-left transition-colors',
        unread ? 'bg-bg-base' : 'bg-bg-muted text-text-secondary',
        'hover:bg-bg-muted',
      )}
    >
      <div className="flex w-full items-center justify-between gap-2">
        <span className="text-sm font-medium">{item.title}</span>
        {unread && (
          <Badge variant="info" className="shrink-0 text-[10px]">
            未読
          </Badge>
        )}
      </div>
      {item.body && (
        <p className="line-clamp-3 whitespace-pre-wrap text-xs text-text-muted">{item.body}</p>
      )}
      <span className="text-[10px] text-text-muted">{formatRelative(item.created_at)}</span>
    </button>
  );
}

function formatRelative(iso: string): string {
  const now = Date.now();
  const t = new Date(iso).getTime();
  const diffSec = Math.max(0, Math.floor((now - t) / 1000));
  if (diffSec < 60) return 'たった今';
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}分前`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour}時間前`;
  const diffDay = Math.floor(diffHour / 24);
  if (diffDay < 30) return `${diffDay}日前`;
  return iso.slice(0, 10);
}

// ============================================================
// User menu button + popover
// ============================================================

function UserMenuButton() {
  const [open, setOpen] = useState(false);
  const { data: session, status } = useSession();
  const user = session?.user;
  const role = user?.role;
  // 名前 (users.display_name) → ログイン ID (大文字) → メール (PO 2026-10-13)。
  const accountName =
    user?.displayName || (user?.username ? user.username.toUpperCase() : null) || user?.email;
  const initial = (accountName ?? '?').slice(0, 1).toUpperCase();

  const handleSignOut = () => {
    setOpen(false);
    void signOut({ callbackUrl: '/login' });
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label="ユーザーメニュー">
          <User className="h-5 w-5" strokeWidth={1.75} />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 p-0">
        {status === 'loading' || !user ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-5 w-32" />
            <Skeleton className="h-4 w-48" />
          </div>
        ) : (
          <>
            <div className="flex items-center gap-3 border-b border-border-default p-4">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-brand-primary/15 font-serif text-base font-bold text-brand-primary">
                {initial}
              </div>
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-text-primary">
                  {accountName ?? '--'}
                </p>
                <p className="truncate text-xs text-text-muted">{user.email ?? '--'}</p>
              </div>
              {role && (
                <Badge variant="secondary" className="shrink-0">
                  {roleLabel(role)}
                </Badge>
              )}
            </div>
            <div className="p-2">
              {/* PW運用 (PO決定 2026-07-08): パスワードは全員共通のため、自己変更の
                  入口は admin のみに限定 (誤変更で共通PWから外れるのを防ぐ)。
                  センシティブ系と同じく「非表示」で統一 (RBAC UI統一の例外カテゴリ)。 */}
              {role === 'admin' && (
                <Button
                  type="button"
                  variant="ghost"
                  className="w-full justify-start text-sm"
                  asChild
                >
                  <Link href="/settings/password" onClick={() => setOpen(false)}>
                    <KeyRound className="mr-2 h-4 w-4" strokeWidth={1.75} />
                    パスワード変更
                  </Link>
                </Button>
              )}
              <Button
                type="button"
                variant="ghost"
                className="w-full justify-start text-sm"
                onClick={handleSignOut}
              >
                <LogOut className="mr-2 h-4 w-4" strokeWidth={1.75} />
                ログアウト
              </Button>
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}

// ============================================================
// Admin: Users management quick-access button
// ============================================================

function AdminUsersButton() {
  const { data: session } = useSession();
  if (session?.user?.role !== 'admin') return null;
  return (
    <Button variant="ghost" size="icon" asChild aria-label="ユーザー管理" title="ユーザー管理">
      <Link href="/admin/users">
        <ShieldCheck className="h-5 w-5" strokeWidth={1.75} />
      </Link>
    </Button>
  );
}

// ============================================================
// 監査ログ — Sidebar から移設したクイックアクセス
// 申請履歴はサイドバー (休み・勤務表の下・連携の上) にある (Sidebar.tsx 参照)
// ============================================================

// ============================================================
// 最適化ルール設定 (Phase G-88) — admin/manager のみ
// ============================================================

function SchedulingSettingsButton() {
  // RB (PO決定 2026-07-08): 全ロール表示 (設定ページは閲覧可・保存は BE RBAC どおり)。
  return (
    <Button
      variant="ghost"
      size="icon"
      asChild
      aria-label="最適化ルール設定"
      title="最適化ルール設定"
    >
      <Link href="/settings/scheduling">
        <Settings className="h-5 w-5" strokeWidth={1.75} />
      </Link>
    </Button>
  );
}

// AuditLogsButton は撤去 (PO要望 2026-07-10)。監査ログへの入口はサイドバーに一本化。
