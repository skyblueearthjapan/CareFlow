/**
 * 探す文字のそろえ方 (設計 search-ui-unify-design-2026-12-05 §2-1)。
 */
import { describe, expect, it } from 'vitest';

import { matchesSearchText, normalizeForSearch } from '../search-normalize';

describe('normalizeForSearch', () => {
  it('全角英数・半角カナ・空白・ひらがな・大文字をそろえる', () => {
    expect(normalizeForSearch('ＧＡＦ　にゅうりょく')).toBe('gafニュウリョク');
    expect(normalizeForSearch('ｵｵﾀｶ ﾐﾎ')).toBe('オオタカミホ');
    expect(normalizeForSearch('S-007')).toBe('s-007');
  });
});

describe('matchesSearchText', () => {
  const fields = ['大髙 美穂', 'オオタカ　ミホ', 'P-012'];

  it('空の探す文字はすべて当てはまる', () => {
    expect(matchesSearchText('', fields)).toBe(true);
    expect(matchesSearchText('  ', fields)).toBe(true);
  });

  it('ひらがな・カタカナ・半角カナのどれでもふりがなに当たる', () => {
    expect(matchesSearchText('おおたか', fields)).toBe(true);
    expect(matchesSearchText('オオタカミホ', fields)).toBe(true);
    expect(matchesSearchText('ｵｵﾀｶ', fields)).toBe(true);
  });

  it('名前は空白の有無を問わず、コードは大文字・小文字を問わない', () => {
    expect(matchesSearchText('大髙美穂', fields)).toBe(true);
    expect(matchesSearchText('p-012', fields)).toBe(true);
    expect(matchesSearchText('青木', fields)).toBe(false);
  });

  it('null / undefined の欄は飛ばす', () => {
    expect(matchesSearchText('あ', [null, undefined])).toBe(false);
  });
});
