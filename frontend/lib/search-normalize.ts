/**
 * 一覧で探すための形にそろえる：全角／半角をそろえ、空白を除き、
 * ひらがなをカタカナにし、英字を小文字にする (ふりがなはカタカナで入っているため)。
 * 探す欄・「1 人を選ぶ」部品のどちらもこれを使う (設計 search-ui-unify-design-2026-12-05)。
 */
export function normalizeForSearch(text: string): string {
  return text
    .normalize('NFKC')
    .replace(/\s+/g, '')
    .replace(/[ぁ-ゖゝゞ]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) + 0x60))
    .toLowerCase();
}

/**
 * 探す文字が、渡した欄のどれかに入っているか (かなの違いを気にしない)。
 * 空の探す文字はすべて当てはまる。
 */
export function matchesSearchText(
  query: string,
  fields: ReadonlyArray<string | null | undefined>,
): boolean {
  const q = normalizeForSearch(query);
  if (!q) return true;
  return fields.some((v) => !!v && normalizeForSearch(v).includes(q));
}
