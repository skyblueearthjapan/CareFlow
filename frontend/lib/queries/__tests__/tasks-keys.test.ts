/** やることの読み込みのキーは見る人ごとに分かれ、まとめて読み直せる (tasks-view-all-design-2026-12-23)。 */
import { describe, expect, it } from 'vitest';

import { tasksKeys } from '../tasks';

describe('tasksKeys', () => {
  it.each([
    ['一覧', (u: string) => tasksKeys.list({ status: 'open' }, u)],
    ['件数', (u: string) => tasksKeys.counts('2026-12-23', null, u)],
    ['訪問ごと', (u: string) => tasksKeys.visit('v1', u)],
    ['預かり', (u: string) => tasksKeys.held(u)],
  ])('%s: 人が違えばキーも違い、どれも tasks で始まる', (_label, key) => {
    expect(key('u1')).not.toEqual(key('u2'));
    expect(key('u1')).toEqual(key('u1'));
    expect(key('u1')[0]).toBe(tasksKeys.all[0]);
  });
});
