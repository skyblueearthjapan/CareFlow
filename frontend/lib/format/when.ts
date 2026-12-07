/**
 * カイポケを読んだ・送った時刻の短い書き方 (例「12/1 09:12」・端末の時計の時刻)。
 *
 * 連携の画面 (今月のようす・月の予定をまとめて送る) とスケジュールの帯で同じ書き方にする。
 * 空・読めない値は null (呼ぶ側が「—」「まだ」などを出す)。
 */
export function fmtWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}
