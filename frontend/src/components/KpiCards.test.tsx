import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import KpiCards from './KpiCards';
import type { OptimizationResult } from '../types';

function result(overrides: Partial<OptimizationResult> = {}): OptimizationResult {
  return {
    routes: [],
    exceptions: [],
    considerations: [],
    relaxed_constraints: [],
    total_routes: 2,
    total_miles: 1240.1,
    total_cost_usd: 5000,
    average_weight_utilization: 0.5,
    average_cube_utilization: 0.5,
    naive_baseline: { total_routes: 3, total_miles: 1500, total_cost_usd: 7000 },
    savings_usd: 2000,
    savings_percent: 28.5,
    solver_status: 'ok',
    solve_seconds: 1,
    readiness: { status: 'release_ready', release_ready: true, action_route_ids: [], violation_checks: 0, provisional_relay_route_ids: [], relay_artifact_route_ids: [] },
    ...overrides,
  };
}

describe('KpiCards', () => {
  it('measures the engine solve against this plan and the 1% target', () => {
    render(<KpiCards result={result({
      engine_solve: {
        total_miles: 1234.5,
        total_routes: 2,
        total_cost_usd: 4900,
        manual_edits: 3,
      },
    })} />);

    expect(screen.getByText(/Engine solve vs this plan: 1,234.5 vs 1,240.1 mi \(-0.45%\) after 3 manual changes/)).toBeVisible();
    expect(screen.getByText('Within the 1% target')).toBeVisible();
    expect(screen.getByRole('status')).not.toHaveClass('is-over');
  });

  it('flags an engine solve more than 1% away from this plan', () => {
    render(<KpiCards result={result({
      engine_solve: {
        total_miles: 1200,
        total_routes: 2,
        total_cost_usd: 4900,
        manual_edits: 1,
      },
    })} />);

    expect(screen.getByText(/Engine solve vs this plan: 1,200 vs 1,240.1 mi \(-3.23%\) after 1 manual change$/)).toBeVisible();
    expect(screen.getByText('Over the 1% target')).toBeVisible();
    expect(screen.getByRole('status')).toHaveClass('is-over');
  });

  it('shows what a re-solve changed on the routes, miles and cost cards', () => {
    render(<KpiCards
      result={result({ routes: [{ stops: [] }, { stops: [] }, { stops: [] }] as never, total_miles: 19485.6, total_cost_usd: 89986.67 })}
      compareTo={{ routes: 4, miles: 20317, cost: 93256 }}
    />);

    expect(screen.getByText('−1 route')).toHaveClass('kpi-delta--good');
    expect(screen.getByText('−831 mi')).toHaveClass('kpi-delta--good');
    expect(screen.getByText('−$3,269')).toHaveClass('kpi-delta--good');
    expect(screen.getAllByText('vs before')).toHaveLength(3);
  });

  it('marks a change for the worse in red and skips figures that did not move', () => {
    render(<KpiCards
      result={result({ routes: [{ stops: [] }, { stops: [] }] as never, total_miles: 1000, total_cost_usd: 5420 })}
      compareTo={{ routes: 2, miles: 1000, cost: 5000 }}
    />);

    expect(screen.getByText('+$420')).toHaveClass('kpi-delta--bad');
    expect(screen.queryByText(/ mi$/)).not.toBeInTheDocument();
    expect(screen.queryByText(/route/, { selector: '.kpi-delta' })).not.toBeInTheDocument();
    expect(screen.getAllByText('vs before')).toHaveLength(1);
  });

  it('shows no change figures on a first plan or when nothing moved', () => {
    const { rerender } = render(<KpiCards result={result({ routes: [{ stops: [] }] as never, total_miles: 500, total_cost_usd: 900 })} />);
    expect(screen.queryByText('vs before')).not.toBeInTheDocument();
    rerender(<KpiCards
      result={result({ routes: [{ stops: [] }] as never, total_miles: 500, total_cost_usd: 900 })}
      compareTo={{ routes: 1, miles: 500, cost: 900 }}
    />);
    expect(screen.queryByText('vs before')).not.toBeInTheDocument();
  });

  it('names what the savings are measured against and explains it on request', () => {
    render(<KpiCards result={result({
      total_routes: 22, total_miles: 20990.05, total_cost_usd: 95643.03,
      naive_baseline: { total_routes: 48, total_miles: 41556.93, total_cost_usd: 170617.06, mode: 'one_truck_per_store' },
      savings_usd: 74974.03, savings_percent: 43.94,
    })} />);

    expect(screen.getByText('$74,974 vs. the naive baseline (one truck per store)')).toBeVisible();
    expect(screen.getByText('Savings').closest('.kpi')).toHaveAttribute('title', expect.stringMatching(/not with (?:the )?legacy router.s plan/i));
    const toggle = screen.getByRole('button', { name: 'What is the naive baseline?' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('region', { name: 'What is the naive baseline?' })).not.toBeInTheDocument();

    fireEvent.click(toggle);
    const panel = screen.getByRole('region', { name: 'What is the naive baseline?' });
    expect(screen.getByRole('button', { name: 'Hide the explanation' })).toHaveAttribute('aria-expanded', 'true');
    expect(within(panel).getByText(/It is not what Acme or the legacy router actually ran, and it is not the previous plan/)).toBeVisible();
    expect(within(panel).getByText('One truck per store.')).toBeVisible();
    expect(within(panel).getByText('The same rates as the plan.')).toBeVisible();
    expect(within(panel).getByText(/It ignores delivery windows, driver hours and who is available/)).toBeVisible();
    expect(within(panel).getByText('48 trucks, 41,557 miles and $170,617')).toBeVisible();
    expect(within(panel).getByText('22 routes, 20,990 miles and $95,643')).toBeVisible();
    expect(within(panel).getByText('$74,974 (43.9%)')).toBeVisible();

    fireEvent.click(within(panel).getByRole('button', { name: 'Hide' }));
    expect(screen.queryByRole('region', { name: 'What is the naive baseline?' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'What is the naive baseline?' })).toHaveAttribute('aria-expanded', 'false');
  });

  it('keeps the card and the explainer working for a result with no baseline at all', () => {
    const { naive_baseline: _dropped, ...rest } = result();
    render(<KpiCards result={rest as unknown as OptimizationResult} />);
    expect(screen.getByText('$2,000 vs. the naive baseline (one truck per store)')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'What is the naive baseline?' }));
    const panel = screen.getByRole('region', { name: 'What is the naive baseline?' });
    expect(within(panel).getByText(/It is not what Acme or the legacy router actually ran/)).toBeVisible();
    expect(within(panel).queryByText(/For this plan the baseline is/)).not.toBeInTheDocument();
  });

  it('describes a baseline that is not one truck per store in the server\'s own words', () => {
    render(<KpiCards result={result({
      naive_baseline: {
        total_routes: 6, total_miles: 900, total_cost_usd: 6000, mode: 'k_stops_per_truck',
        description: 'Hand-grouped 4-stop trucks (distance-sorted from depot), round-trip',
      },
    })} />);

    expect(screen.getByText('$2,000 vs. the naive baseline (a simple baseline)')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'What is the naive baseline?' }));
    const panel = screen.getByRole('region', { name: 'What is the naive baseline?' });
    expect(within(panel).getByText('The baseline used here.')).toBeVisible();
    expect(within(panel).getByText(/Hand-grouped 4-stop trucks/)).toBeVisible();
    expect(within(panel).queryByText('One truck per store.')).not.toBeInTheDocument();
  });
});
