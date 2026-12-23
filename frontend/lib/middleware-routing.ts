/**
 * Wave 40 — pure routing decision used by `middleware.ts`.
 *
 * Lives in `lib/` (no NextAuth / next/server imports) so it can be unit-tested
 * under vitest+jsdom without dragging the Next.js server runtime in.
 */

import { canViewAll } from './rbac';

const PUBLIC_PATHS = ['/login'];
const ADMIN_PREFIX = '/admin';
const COMMON_PREFIXES = ['/dashboard', '/patients', '/staff', '/schedule', '/records', '/tasks'];
/**
 * /admin の外にある管理者だけのページ (お知らせの記録・sms-notify-design §5-4)。
 * タスク管理 (/tasks) は一般も見るだけで開く (tasks-view-all-design-2026-12-23)。
 */
const ADMIN_ONLY_PATHS = ['/sms-notices'];
/** /admin の中で、一般も見るだけで開けるページ (staff-view-all-design-2026-12-20)。 */
const VIEW_ALL_ADMIN_PATHS = ['/admin/leave'];

/**
 * Path of the forced-password-change screen. The middleware is the only
 * place this constant is consumed at runtime; tests assert on it.
 */
export const FORCED_PASSWORD_PATH = '/settings/password/forced';

export type RouteDecision =
  | { kind: 'next' }
  | { kind: 'redirect'; to: string; preserveCallback?: boolean };

export interface RouteContext {
  pathname: string;
  session: { user?: { role?: string; mustChangePassword?: boolean } } | null;
}

/**
 * Pure routing decision used by the NextAuth middleware. Pinned by
 * `__tests__/middleware.test.ts`.
 */
export function decideRoute({ pathname, session }: RouteContext): RouteDecision {
  if (PUBLIC_PATHS.some((p) => pathname.startsWith(p))) {
    return { kind: 'next' };
  }

  if (!session) {
    return { kind: 'redirect', to: '/login', preserveCallback: true };
  }

  const role = session.user?.role;
  const mustChangePassword = session.user?.mustChangePassword === true;

  // Wave 40 — forced password change. Send everything except the forced page
  // (and /api/auth/*, excluded by the route matcher) to the forced screen.
  if (mustChangePassword && pathname !== FORCED_PASSWORD_PATH) {
    return { kind: 'redirect', to: FORCED_PASSWORD_PATH };
  }
  // After clearing the flag, don't strand the user on the forced page.
  if (!mustChangePassword && pathname === FORCED_PASSWORD_PATH) {
    return { kind: 'redirect', to: '/dashboard' };
  }

  // PW運用 (PO決定 2026-07-08): パスワードは全員共通のため、自己変更ページは
  // admin のみ。強制変更ページ (FORCED_PASSWORD_PATH) は上で処理済みなので
  // ここに来る /settings/password/forced は mustChangePassword=false の離脱リダイレクト後だけ。
  // 直リンク対策として非 forced の /settings/password を admin 以外から遮断する。
  if (pathname === '/settings/password' && role !== 'admin') {
    return { kind: 'redirect', to: '/dashboard' };
  }

  // 休み・勤務表は一般も「見るだけ」で開く (staff-view-all-design-2026-12-20)。
  // ほかの /admin は管理者だけ。二軸分離 (2026-08-09): 旧 'manager' は admin の別名として許容。
  const isViewOnlyAdminPage = VIEW_ALL_ADMIN_PATHS.some(
    (p) => pathname === p || pathname.startsWith(`${p}/`),
  );
  if (
    pathname.startsWith(ADMIN_PREFIX) &&
    !(isViewOnlyAdminPage && canViewAll(role)) &&
    !['admin', 'manager'].includes(role ?? '')
  ) {
    return { kind: 'redirect', to: '/dashboard' };
  }

  if (
    ADMIN_ONLY_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`)) &&
    !['admin', 'manager'].includes(role ?? '')
  ) {
    return { kind: 'redirect', to: '/dashboard' };
  }

  if (
    COMMON_PREFIXES.some((p) => pathname.startsWith(p)) &&
    !['admin', 'manager', 'staff'].includes(role ?? '')
  ) {
    return { kind: 'redirect', to: '/login' };
  }

  return { kind: 'next' };
}
