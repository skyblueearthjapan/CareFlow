/** やることの一覧で探す (患者様の名前・ふりがな・やることの名前・伝言)。 */
import { describe, expect, it } from 'vitest';

import { matchesTaskSearch, normalizeForTaskSearch } from '../taskFormat';

const base = {
  patient_name: '大髙　美穂',
  patient_kana: 'オオタカ　ミホ',
  item_type_name: '上限負担額確認',
  is_message: false,
  memo: null,
};

describe('matchesTaskSearch', () => {
  it('空の探す文字はすべて当てはまる', () => {
    expect(matchesTaskSearch(base, '')).toBe(true);
    expect(matchesTaskSearch(base, '  ')).toBe(true);
  });

  it('名前の一部・空白の有無を気にせず当てはまる', () => {
    expect(matchesTaskSearch(base, '大髙')).toBe(true);
    expect(matchesTaskSearch(base, '大髙美穂')).toBe(true);
    expect(matchesTaskSearch(base, '大髙 美穂')).toBe(true);
    expect(matchesTaskSearch(base, '青木')).toBe(false);
  });

  it('ふりがなはひらがな・カタカナ・半角カナのどれでも当てはまる', () => {
    expect(matchesTaskSearch(base, 'おおたか')).toBe(true);
    expect(matchesTaskSearch(base, 'オオタカミホ')).toBe(true);
    expect(matchesTaskSearch(base, 'ｵｵﾀｶ')).toBe(true);
  });

  it('やることの名前・伝言の中身・英字の大小でも当てはまる', () => {
    expect(matchesTaskSearch(base, '上限')).toBe(true);
    expect(matchesTaskSearch({ ...base, item_type_name: 'GAF 入力' }, 'gaf')).toBe(true);
    expect(
      matchesTaskSearch(
        { ...base, item_type_name: null, is_message: true, memo: '鍵の場所を確認' },
        '鍵',
      ),
    ).toBe(true);
    expect(matchesTaskSearch({ ...base, item_type_name: null, is_message: true }, '伝言')).toBe(
      true,
    );
  });

  it('ふりがなが無い (古い応答) ときは名前だけで探す', () => {
    expect(matchesTaskSearch({ ...base, patient_kana: undefined }, '大髙')).toBe(true);
    expect(matchesTaskSearch({ ...base, patient_kana: null }, 'おおたか')).toBe(false);
  });

  it('normalizeForTaskSearch: 全角英数・空白・ひらがな', () => {
    expect(normalizeForTaskSearch('ＧＡＦ　にゅうりょく')).toBe('gafニュウリョク');
  });
});
