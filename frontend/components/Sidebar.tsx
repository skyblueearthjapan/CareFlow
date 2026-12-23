'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useSession } from 'next-auth/react';
import {
  LayoutDashboard,
  Users,
  UserCircle2,
  CalendarDays,
  Grid3x3,
  Building2,
  Plug,
  ScrollText,
  Inbox,
  MapPin,
  FileText,
  ToggleRight,
  CalendarHeart,
  ClipboardList,
  MessageSquareText,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { canViewAll, isAdminRole } from '@/lib/rbac';
import { upcomingLeaveMonth } from '@/lib/leave-sheet';
import { useLeaveMonthSummary } from '@/lib/queries/leave';
import { useTasks } from '@/lib/queries/tasks';
import { useSmsEnabled } from '@/lib/queries/sms';

/** メニューの未処理の休みの申請の件数を読み直す間隔 (60 秒に 1 回まで・PO 決定)。 */
const LEAVE_PENDING_POLL_MS = 60_000;
/** メニューの「タスク管理」の未完了の件数を読み直す間隔 (休みの申請と同じ 60 秒)。 */
const TASKS_OPEN_POLL_MS = 60_000;

interface SidebarProps {
  collapsed: boolean;
}

const NAV_ITEMS = [
  { href: '/dashboard', label: 'ダッシュボード', icon: LayoutDashboard },
  { href: '/schedule', label: 'スケジュール', icon: CalendarDays },
  { href: '/acceptance', label: '受け入れ枠', icon: Grid3x3 },
  // RB (PO決定 2026-07-08): PC版は全ロール同一表示。モニターは閲覧を staff にも開放
  // (BE GET も staff 許可済み。確認済み操作等の書込みは admin/manager のまま)。
  { href: '/monitor', label: '訪問モニター', icon: MapPin },
  // 事務所からのやること (patient-tasks-design-2026-11-01 §2-6)。一般は見るだけ
  // (tasks-view-all-design-2026-12-23)・未完了の件数のバッジは管理者だけ。
  { href: '/tasks', label: 'タスク管理', icon: ClipboardList, viewAll: true },
  // 訪問記録 (打刻履歴 + 音声記録の 2 タブ)。全ロール同一表示 — 一般も全員の分を見る
  // (staff-view-all-design-2026-12-20)。音声専用ではなくなったので書類のアイコン。
  { href: '/records', label: '訪問記録', icon: FileText },
  // 現場ボード (/m) は PC 盤(親機サイドバー)では不要のため非表示。
  // モバイル現場ビュー自体は /m に存在し、モバイル導線 (MobileShell) から開ける。
  { href: '/offices', label: '拠点', icon: Building2 },
  { href: '/staff', label: 'スタッフ', icon: UserCircle2 },
  { href: '/patients', label: '患者', icon: Users },
  // 休み・勤務表 (leave-and-kinmu-sheet-design §5): 全員×日付の月の表。
  // 一般も見るだけで開く (staff-view-all-design-2026-12-20)。申請中の件数のバッジは管理者だけ。
  { href: '/admin/leave', label: '休み・勤務表', icon: CalendarHeart, viewAll: true },
  // 申請履歴ページ右カラムに「休み・月確定」パネルを同居 (staff-shift-confirmation-design.md §3・
  // 2026-08-18 サブ配置へ移設。独立ページ /admin/staff-leave は廃止)
  { href: '/admin/pending-requests', label: '申請履歴', icon: Inbox, adminOnly: true },
  // 「連携」= カイポケ ジョブセンター（操作卓）を直接開く。Geocoding キャッシュ等の
  // 管理ユーティリティはジョブセンター画面内のリンクから /integrations へ。
  // 連携はページ側が admin 限定 (認証情報等のセンシティブ) のためメニューも admin のみに揃える
  // (旧: manager にも表示されるが中身で拒否される矛盾があった)。
  { href: '/integrations/kaipoke', label: '連携', icon: Plug, adminOnly: true, strictAdmin: true },
  // Wave 4-F: admin audit logs (admin role only). User management was moved
  // to the header rightmost button so admins can reach it from any screen.
  {
    href: '/admin/audit-logs',
    label: '監査ログ',
    icon: ScrollText,
    adminOnly: true,
    strictAdmin: true,
  },
  // 予定のお知らせ (SMS) の記録 (sms-notify-design-2026-11-16 §5-4)。管理者だけ・旗 sms_notify が ON のときだけ
  {
    href: '/sms-notices',
    label: 'お知らせの記録',
    icon: MessageSquareText,
    adminOnly: true,
    strictAdmin: true,
    smsOnly: true,
  },
  // 機能の切り替え（拠点ごとの機能の旗）。PO 2026-10-13: 旗の ON/OFF は画面から（DB を直接触らない）
  {
    href: '/admin/feature-flags',
    label: '機能の切り替え',
    icon: ToggleRight,
    adminOnly: true,
    strictAdmin: true,
  },
  // 特別訪問週間 は患者マスタの設定として取り込む方針となったため、
  // 独立したサイドバー項目は削除（v2 設計 §3.4 参照）。
  // /special-weeks 配下のページ自体は v2 実装時にデプリケート予定。
] as const;

export function Sidebar({ collapsed }: SidebarProps) {
  const pathname = usePathname();
  const { data: session } = useSession();
  const role = session?.user?.role;
  const width = collapsed ? 'w-[72px]' : 'w-[232px]';
  const isAdmin = isAdminRole(role);
  // 「休み・勤務表」の未処理の申請の件数 = 月をまたいだ申請中 (summary の pending_total・管理者だけ)
  const leaveSummary = useLeaveMonthSummary(upcomingLeaveMonth(), isAdmin, LEAVE_PENDING_POLL_MS);
  const leavePendingCount = isAdmin ? (leaveSummary.data?.pending_total ?? 0) : 0;
  // 「タスク管理」の未完了の件数 (管理者だけ)
  const openTasks = useTasks(
    { status: 'open' },
    { enabled: isAdmin, refetchInterval: TASKS_OPEN_POLL_MS },
  );
  const openTaskCount = isAdmin ? (openTasks.data?.length ?? 0) : 0;

  // 「お知らせの記録」は旗 sms_notify が ON の拠点があるときだけ (GET /sms/status の enabled)
  const smsEnabled = useSmsEnabled(isAdmin);

  const items = NAV_ITEMS.filter((item) => {
    if ('smsOnly' in item && item.smsOnly && !smsEnabled) return false;
    if ('viewAll' in item && item.viewAll) return canViewAll(role);
    // strictAdmin = 管理者のみ表示。ロール二軸(mig 0069)以降アカウント権限は
    // admin/staff の2値で、旧セッション JWT に残る 'manager' は admin の別名
    // (lib/rbac.ts) — 生比較だと旧トークン保持者からメニューが消えるため
    // isAdminRole() で判定する (2026-08-24)。
    if ('strictAdmin' in item && item.strictAdmin) {
      return isAdminRole(role);
    }
    if ('adminOnly' in item && item.adminOnly) {
      return role !== 'staff';
    }
    return true;
  });

  return (
    <aside
      className={cn(
        'flex h-full flex-col border-r border-border-default bg-bg-base transition-[width] duration-200 ease-out',
        width,
      )}
      aria-label="Primary navigation"
    >
      {/* Brand area: 60px to align with header */}
      <div className="flex h-[60px] items-center gap-2 border-b border-border-default px-4">
        {/* eslint-disable-next-line @next/next/no-img-element -- 静的ブランド画像 */}
        <img src="/brand/rakusuke-icon-round.png" alt="らく助" className="h-9 w-auto shrink-0" />
        {!collapsed && (
          <span className="min-w-0">
            <span className="block font-serif text-lg font-bold leading-tight text-text-primary">
              らく助
            </span>
            <span className="block truncate text-[10px] leading-tight text-text-muted">
              訪問看護 楽々スケジュール
            </span>
          </span>
        )}
      </div>

      <nav className="flex-1 overflow-y-auto p-3">
        <ul className="space-y-1">
          {items.map(({ href, label, icon: Icon }) => {
            const active = pathname?.startsWith(href);
            const badge =
              href === '/admin/leave' ? leavePendingCount : href === '/tasks' ? openTaskCount : 0;
            const badgeLabel =
              href === '/tasks' ? `未完了のタスク ${badge} 件` : `未処理の申請 ${badge} 件`;
            return (
              <li key={href}>
                <Link
                  href={href}
                  className={cn(
                    'relative flex h-11 items-center gap-3 rounded-md px-3 text-sm transition-colors',
                    active
                      ? 'bg-brand-primary-light text-brand-primary-hover font-medium'
                      : 'text-text-secondary hover:bg-bg-muted',
                  )}
                  title={collapsed ? label : undefined}
                >
                  <Icon className="h-5 w-5 shrink-0" strokeWidth={1.75} />
                  {!collapsed && <span>{label}</span>}
                  {badge > 0 &&
                    (collapsed ? (
                      <span
                        data-testid="nav-badge-dot"
                        className="absolute right-2 top-2 h-2 w-2 rounded-full bg-brand-primary"
                      >
                        <span className="sr-only">{badgeLabel}</span>
                      </span>
                    ) : (
                      <span className="ml-auto rounded-full bg-brand-primary px-2 text-xs font-bold leading-5 text-white tnum">
                        <span aria-hidden>{badge > 99 ? '99+' : badge}</span>
                        <span className="sr-only">{badgeLabel}</span>
                      </span>
                    ))}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>

      {/* Footer card slot */}
      <div className="border-t border-border-default p-3">
        {!collapsed && <p className="text-xs text-text-muted">v0.1.0 — D2 Foundation</p>}
      </div>
    </aside>
  );
}
