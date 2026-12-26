/**
 * 月の展開：選べる月・結果の言葉 (設計 docs/plans/kaipoke-expand-month-select-design-2026-12-05.md)。
 *
 * 画面 (ExpandMonthPanel) から描画を外した純粋な部品。BE の
 * `app/services/kaipoke/expand_month.py` と同じ規則・同じ並び。
 */
import type { ExpandUser } from '@/lib/schemas/integration';

/** 展開できる月 ("YYYY-MM")：来月〜いまの月＋3 か月 (JST・PO 12/5)。 */
export function expandableMonths(now: Date = new Date()): string[] {
  // JST の年月を UTC の部品から読む (端末の時刻帯に左右されない)。
  const jst = new Date(now.getTime() + 9 * 60 * 60 * 1000);
  const base = jst.getUTCFullYear() * 12 + jst.getUTCMonth();
  return [1, 2, 3].map((k) => {
    const idx = base + k;
    return `${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, '0')}`;
  });
}

/** いまの月 ("YYYY-MM"・JST)。 */
export function currentMonth(now: Date = new Date()): string {
  const jst = new Date(now.getTime() + 9 * 60 * 60 * 1000);
  return `${jst.getUTCFullYear()}-${String(jst.getUTCMonth() + 1).padStart(2, '0')}`;
}

/**
 * 「月末の準備」の月の欄に出す月：いまの月＋展開できる月 (PO 12/5)。
 * いまの月は 2「月の予定を送る」だけに使う (1 の展開は来月から)。
 */
export function prepMonths(now: Date = new Date()): string[] {
  return [currentMonth(now), ...expandableMonths(now)];
}

/** "2027-01" → "2027 年 1 月" */
export function monthLabel(month: string): string {
  const [y, m] = month.split('-');
  return `${y} 年 ${Number(m)} 月`;
}

/** 結果の数の並びと名前 (画面の数・一覧の見出し)。 */
export const EXPAND_STATUS_LABELS: ReadonlyArray<readonly [string, string]> = [
  ['success', '新しく展開'],
  ['overwritten', '上書き'],
  ['exists', '予定があるので飛ばした'],
  ['skipped', 'パターンなし'],
  ['failed', '失敗'],
  ['unknown', '分からない'],
  ['not_attempted', '送っていない'],
];

const KNOWN = new Set(EXPAND_STATUS_LABELS.map(([k]) => k));

/** 知らない status (RPA の error など) は失敗に寄せる。 */
export function normalizeStatus(status: string | null | undefined): string {
  return status && KNOWN.has(status) ? status : 'failed';
}

const REASON_TEXT: Record<string, string> = {
  rows_present: 'この月の予定がもうカイポケにあるため、送っていません',
  no_pattern: '週間パターンが無いため、送っていません',
  write_unverified: '前の方が書けたか分からないため、送っていません',
  page_broken: '通信の失敗が続いたため、送っていません',
  stopped: '止める合図で送っていません',
  user_not_found: 'カイポケの利用者の一覧に見つかりませんでした',
  not_sent: '送る前に止めました',
  human_check: 'カイポケの確認画面が出たため、送っていません',
  login_lost: 'カイポケとのつながりが切れたため、送っていません',
  login_held: '今のつながり方では送れない処理のため、送っていません',
};

const STATUS_TEXT: Record<string, string> = {
  success: '週間パターンどおりに予定を作りました',
  overwritten: '予定を週間パターンで置き換えました',
  exists: 'この月の予定がもうカイポケにあります',
  skipped: '週間パターンが無いため、飛ばしました',
  failed: '展開できませんでした',
  unknown: '書けたか分かりません。カイポケの画面で確かめてください',
  not_attempted: '送っていません',
};

/** 1 名分の理由をふつうの言葉で。 */
export function expandReasonText(user: Pick<ExpandUser, 'status' | 'reason'>): string {
  const status = normalizeStatus(user.status);
  // 分からない (unknown) は理由のコードより「確かめてください」を先に出す。
  if (status !== 'unknown' && user.reason && REASON_TEXT[user.reason]) {
    return REASON_TEXT[user.reason] as string;
  }
  return STATUS_TEXT[status] ?? '展開できませんでした';
}

/** 状態ごとに分ける (EXPAND_STATUS_LABELS の並び・空の状態は出さない)。 */
export function groupExpandUsers(
  users: ExpandUser[],
): Array<{ status: string; label: string; users: ExpandUser[] }> {
  return EXPAND_STATUS_LABELS.map(([status, label]) => ({
    status,
    label,
    users: users.filter((u) => normalizeStatus(u.status) === status),
  })).filter((g) => g.users.length > 0);
}

/** 1 名ずつの［上書きして展開］を出す方か (予定があるので飛ばした・内部 ID が分かる方)。 */
export function canOverwriteOne(user: ExpandUser): boolean {
  return normalizeStatus(user.status) === 'exists' && Boolean(user.userId);
}
