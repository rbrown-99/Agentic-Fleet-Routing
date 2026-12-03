import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { OptimizationResult } from '../types';
import CostComparison from './CostComparison';

function result(): OptimizationResult {
  return {
    routes: [], exceptions: [], considerations: [], relaxed_constraints: [],
    total_routes: 30, total_miles: 29_653, total_cost_usd: 112_676,
    average_weight_utilization: 0.69, average_cube_utilization: 0.77,
    naive_baseline: {
      total_routes: 124,
      total_miles: 106_296,
      total_cost_usd: 403_650,
      description: 'One round-trip truck per store and temperature group',
      cost_breakdown: {
        miles_cost: 395_776,
        stop_cost: 2_914,
        fixed_cost: 4_960,
      },
      rate_card: {
        per_mile: 3.723328,
        per_stop: 23.5,
        fixed_per_route: 40,
      },
    },
    savings_usd: 290_974, savings_percent: 72.1,
    solver_status: 'OK', solve_seconds: 9.25,
  };
}

describe('CostComparison', () => {
  it('labels the active minute card and refreshes when the result changes', () => {
    const { rerender } = render(<CostComparison result={result()} sessionId="session-1" />);
    const current = result();
    current.cost_model = 'per_minute';
    current.naive_baseline = {
      total_routes: 1, total_miles: 100, total_cost_usd: 1029,
      cost_breakdown: { miles_cost: 465.6, stop_cost: 86.4, fixed_cost: 477 },
      rate_card: { drive_per_minute: 3.88, non_drive_per_minute: 2.88, fixed_per_trip: 477 },
      options: { drive_minutes: 120, non_drive_minutes: 30 },
    };
    rerender(<CostComparison result={current} sessionId="session-2" />);
    expect(screen.getByText('$3.88/min')).toBeVisible();
    expect(screen.getByText('$2.88/min')).toBeVisible();
    expect(screen.getByText('$477.00/trip')).toBeVisible();
    expect(screen.getByText('120.0 min')).toBeVisible();
    expect(screen.queryByText('$3.72/mi')).not.toBeInTheDocument();
  });

  it('keeps baseline controls visible and preserves cents in displayed rates', () => {
    render(<CostComparison result={result()} sessionId="session-1" />);

    expect(screen.getByText('Naive baseline: no planning')).toBeVisible();
    expect(screen.getByText(/not the legacy router.s plan or the previous plan/)).toBeVisible();
    expect(screen.getByLabelText('Baseline mode')).toBeVisible();
    expect(screen.queryByRole('button', { name: /Customize baseline/i })).not.toBeInTheDocument();
    expect(screen.getByText('$3.72/mi')).toBeVisible();
    expect(screen.getByText('$23.50/stop')).toBeVisible();
    expect(screen.getByText('$40.00/route')).toBeVisible();
  });
});