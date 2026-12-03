import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { OptimizationResult } from '../types';
import BaselineExplainer, { isOneTruckPerStore } from './BaselineExplainer';

function result(overrides: Partial<OptimizationResult> = {}): OptimizationResult {
  return {
    routes: [], exceptions: [], considerations: [], relaxed_constraints: [],
    total_routes: 1, total_miles: 120.4, total_cost_usd: 800,
    average_weight_utilization: 0.5, average_cube_utilization: 0.5,
    naive_baseline: { total_routes: 1, total_miles: 240.9, total_cost_usd: 1000 },
    savings_usd: 200, savings_percent: 20,
    solver_status: 'ok', solve_seconds: 1,
    ...overrides,
  };
}

describe('BaselineExplainer', () => {
  it('uses singular words for one truck and one route and rounds the figures', () => {
    render(<BaselineExplainer result={result()} />);
    expect(screen.getByText('1 truck, 241 miles and $1,000')).toBeVisible();
    expect(screen.getByText('1 route, 120 miles and $800')).toBeVisible();
    expect(screen.getByText('$200 (20.0%)')).toBeVisible();
  });

  it('shows a Hide button only when it can be closed', () => {
    const onClose = vi.fn();
    const { rerender } = render(<BaselineExplainer result={result()} />);
    expect(screen.queryByRole('button', { name: 'Hide' })).not.toBeInTheDocument();
    rerender(<BaselineExplainer result={result()} onClose={onClose} />);
    fireEvent.click(screen.getByRole('button', { name: 'Hide' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('leaves out the figures when there is no baseline to compare with', () => {
    render(<BaselineExplainer result={result({
      naive_baseline: { total_routes: 0, total_miles: 0, total_cost_usd: 0 }, savings_usd: 0, savings_percent: 0,
    })} />);
    expect(screen.queryByText(/For this plan the baseline is/)).not.toBeInTheDocument();
    expect(screen.getByText(/It is not what Acme or the legacy router actually ran/)).toBeVisible();
  });

  it('treats a missing mode and the old mode name as one truck per store', () => {
    expect(isOneTruckPerStore(undefined)).toBe(true);
    expect(isOneTruckPerStore('one_truck_per_store')).toBe(true);
    expect(isOneTruckPerStore('one_truck_per_temp_group')).toBe(true);
    expect(isOneTruckPerStore('one_truck_per_stop')).toBe(false);
    expect(isOneTruckPerStore('k_stops_per_truck')).toBe(false);
  });
});
