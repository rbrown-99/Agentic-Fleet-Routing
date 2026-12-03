import { describe, expect, it } from 'vitest';
import { sameTotals, totalsDelta, totalsOf } from './planTotals';

describe('planTotals', () => {
  it('reads routes, miles and cost from a plan, rounded as the cards show them', () => {
    expect(totalsOf({ routes: [{}, {}, {}] as never, total_miles: 20317.14, total_cost_usd: 93255.77 })).toEqual({
      routes: 3, miles: 20317, cost: 93256,
    });
  });

  it('compares versions and reports the change, fewer being negative', () => {
    const before = { routes: 20, miles: 20317, cost: 93256 };
    const now = { routes: 19, miles: 19486, cost: 89987 };
    expect(sameTotals(before, { ...before })).toBe(true);
    expect(sameTotals(before, now)).toBe(false);
    expect(totalsDelta(now, before)).toEqual({ routes: -1, miles: -831, cost: -3269 });
  });
});
