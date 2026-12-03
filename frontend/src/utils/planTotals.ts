import type { OptimizationResult } from '../types';

/** The totals a router compares from one version of a plan to the next. */
export interface PlanTotals {
  routes: number;
  miles: number;
  cost: number;
}

export function totalsOf(result: Pick<OptimizationResult, 'routes' | 'total_miles' | 'total_cost_usd'>): PlanTotals {
  return {
    routes: result.routes.length,
    miles: Math.round(result.total_miles),
    cost: Math.round(result.total_cost_usd),
  };
}

export function sameTotals(a: PlanTotals, b: PlanTotals): boolean {
  return a.routes === b.routes && a.miles === b.miles && a.cost === b.cost;
}

/** What changed from ``before`` to ``now``; negative means fewer routes, fewer miles, less cost. */
export function totalsDelta(now: PlanTotals, before: PlanTotals): PlanTotals {
  return { routes: now.routes - before.routes, miles: now.miles - before.miles, cost: now.cost - before.cost };
}
