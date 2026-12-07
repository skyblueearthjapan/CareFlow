import { describe, expect, it } from 'vitest';

import { fmtWhen } from '../when';

describe('fmtWhen', () => {
  it('時を 2 桁にそろえて「月/日 時:分」にする', () => {
    expect(fmtWhen(new Date(2026, 11, 1, 9, 12).toISOString())).toBe('12/1 09:12');
    expect(fmtWhen(new Date(2026, 0, 5, 23, 5).toISOString())).toBe('1/5 23:05');
  });

  it('空・読めない値は null', () => {
    expect(fmtWhen(null)).toBeNull();
    expect(fmtWhen(undefined)).toBeNull();
    expect(fmtWhen('')).toBeNull();
    expect(fmtWhen('not-a-date')).toBeNull();
  });
});
