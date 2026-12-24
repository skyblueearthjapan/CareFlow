/**
 * 月をまたぐ週を月ごとに分けて送るための数え方 (連携の画面 ④ とスケジュールの帯で共有)。
 *
 * 判定は BE の apply と同じ規則に合わせる:
 *   - 行の「日」は週の中の実日付に解決する (resolve_item_date と同じ)。
 *   - 今日と過去の日は送らない (実績保護)。
 *   - 月の境をまたぐ日の移動 (date_change) は送らない (カイポケで手で動かす)。
 *   - 准看・一般 (rpa_unsupported) と担当なし (unassigned)、登録の抜け (blocked_code) は送らない
 *     (印は BE が付ける・ペアの道連れを含む)。
 */
import type { CorrectionItem } from '@/lib/schemas/integration';

function fmtDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function fmtMonth(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}

/**
 * 差分の行の「日」(1-31) を週内の実日付へ解決する (BE の resolve_item_date と同じ規則)。
 * delete/edit/date_change は before、add は after の日を見る。週内で一意に決まらなければ null。
 */
export function resolveItemDate(
  item: Pick<CorrectionItem, 'action' | 'before' | 'after'>,
  weekStart: Date,
  side: 'auto' | 'after' = 'auto',
): Date | null {
  const useBefore = side === 'auto' && ['delete', 'edit', 'date_change'].includes(item.action);
  const src = useBefore ? item.before : item.after;
  const raw = String(src?.date ?? '').trim();
  if (!/^\d+$/.test(raw)) return null;
  const day = Number(raw);
  const matches: Date[] = [];
  for (let i = 0; i < 7; i += 1) {
    const d = new Date(weekStart.getFullYear(), weekStart.getMonth(), weekStart.getDate() + i);
    if (d.getDate() === day) matches.push(d);
  }
  return matches.length === 1 ? (matches[0] ?? null) : null;
}

/** 月をまたぐ週の、月ごとの送信の単位。 */
export interface ApplyMonthGroup {
  /** "YYYY-MM" */
  month: string;
  /** 例「11 月分（11/30）」「12 月分（12/1〜12/6）」 */
  label: string;
  /** まだ送っていない、送れる行の数 */
  pending: number;
  /**
   * まだ送っていないが、送れない行の数
   * (今日と過去の日・月の境をまたぐ日の移動・准看／一般・担当なし)
   */
  blocked: number;
  /** 送信済みの行の数 */
  sent: number;
  /**
   * 送れない行のうち、月の境をまたぐ日の移動 (送らずにカイポケで手で動かす) の数
   * (今日と過去の日・准看／一般・担当なしを除く)
   */
  boundaryMoves: number;
  /** 送れる行のうち、追加・変更・取消の数 */
  adds: number;
  updates: number;
  deletes: number;
  /** 送れない行のうち、准看・一般 (RPA が登録できない) の数 (今日と過去の日を除く) */
  unsupported: number;
  /** 送れない行のうち、担当なしの数 (今日と過去の日・准看／一般を除く) */
  unassigned: number;
  /** 送れない行のうち、登録の抜けなど (blocked_code) の数 (上の理由の行を除く) */
  incomplete: number;
  /** まだ送っていない行 (送れる・送れない) のうち「追加」の数 (展開忘れの見張りに使う) */
  unsentAdds: number;
}

/** 週の 7 日を月ごとに分け、差分の行を数える。週が 1 つの月なら 1 要素。 */
export function buildMonthGroups(
  items: CorrectionItem[],
  weekStart: Date,
  today: Date = new Date(),
): ApplyMonthGroup[] {
  // BE の過去日ガードと同じく、今日以前の行は送らない。
  const todayKey = fmtDate(today);
  const days: Date[] = [];
  for (let i = 0; i < 7; i += 1) {
    days.push(new Date(weekStart.getFullYear(), weekStart.getMonth(), weekStart.getDate() + i));
  }
  const months = Array.from(new Set(days.map(fmtMonth)));
  return months.map((m) => {
    const inMonth = days.filter((d) => fmtMonth(d) === m);
    // 週の日から作った月なので、その月の日は必ず 1 日以上ある。
    const first = inMonth[0] as Date;
    const last = inMonth[inMonth.length - 1] as Date;
    const range =
      inMonth.length === 1
        ? `${first.getMonth() + 1}/${first.getDate()}`
        : `${first.getMonth() + 1}/${first.getDate()}〜${last.getMonth() + 1}/${last.getDate()}`;
    let pending = 0;
    let blocked = 0;
    let sent = 0;
    let boundaryMoves = 0;
    let adds = 0;
    let updates = 0;
    let deletes = 0;
    let unsupported = 0;
    let unassigned = 0;
    let incomplete = 0;
    let unsentAdds = 0;
    for (const it of items) {
      const d = resolveItemDate(it, weekStart);
      if (d === null || fmtMonth(d) !== m) continue;
      if (!it.include) {
        sent += 1;
        continue;
      }
      if (it.action === 'add') unsentAdds += 1;
      const after = it.action === 'date_change' ? resolveItemDate(it, weekStart, 'after') : null;
      const crosses = after !== null && fmtMonth(after) !== m;
      // 送れない理由は BE の apply と同じ順に 1 つだけ数える
      // (今日と過去の日 → 准看・一般 → 担当なし → 登録の抜け → 月の境)。
      if (fmtDate(d) <= todayKey) {
        blocked += 1;
      } else if (it.rpa_unsupported) {
        blocked += 1;
        unsupported += 1;
      } else if (it.unassigned) {
        blocked += 1;
        unassigned += 1;
      } else if (it.blocked_code) {
        blocked += 1;
        incomplete += 1;
      } else if (crosses) {
        blocked += 1;
        boundaryMoves += 1;
      } else {
        pending += 1;
        if (it.action === 'add') adds += 1;
        else if (it.action === 'delete') deletes += 1;
        else updates += 1;
      }
    }
    return {
      month: m,
      label: `${first.getMonth() + 1} 月分（${range}）`,
      pending,
      blocked,
      sent,
      boundaryMoves,
      adds,
      updates,
      deletes,
      unsupported,
      unassigned,
      incomplete,
      unsentAdds,
    };
  });
}

/**
 * その月の分が「展開を忘れていそう」か (連携の画面 ④ の looksUnexpanded と同じ見方を月ごとに)。
 * まだ送っていない行がすべて「追加」で、その月の展開が済んでいないとき。
 * 展開の状態が分からない (undefined) ときは出さない。
 */
export function looksUnexpanded(group: ApplyMonthGroup, expanded: boolean | undefined): boolean {
  const unsent = group.pending + group.blocked;
  return expanded === false && unsent > 0 && group.unsentAdds === unsent;
}
