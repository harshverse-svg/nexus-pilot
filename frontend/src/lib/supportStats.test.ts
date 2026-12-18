import { describe, expect, it } from 'vitest';
import { monthStats } from './supportStats';

describe('monthStats', () => {
  const now = Date.UTC(2026, 11, 16, 12) ;
  const day = 86400;
  it('counts the last 30 days only, and the distinct days', () => {
    const t = now / 1000;
    const log = [{ ts: t }, { ts: t - 60 }, { ts: t - 2 * day }, { ts: t - 40 * day }];
    expect(monthStats(log, now)).toEqual({ done: 3, days: 2 });
  });
  it('is zero for a new user', () => {
    expect(monthStats([], now)).toEqual({ done: 0, days: 0 });
  });
});
