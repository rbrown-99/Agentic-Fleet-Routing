import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { OptimizationResult } from '../types';
import DownloadsPanel from './DownloadsPanel';
import KpiCards from './KpiCards';
import PlanReadinessBanner from './PlanReadinessBanner';

function resultWithReadiness(
  status: 'action_required' | 'confirmation_required' | 'relay_artifacts_required' | 'release_ready',
): OptimizationResult {
  return {
    routes: [],
    exceptions: [],
    readiness: {
      status,
      release_ready: status === 'release_ready',
      action_route_ids: status === 'action_required' ? ['R03', 'R06'] : [],
      violation_checks: status === 'action_required' ? 5 : 0,
      provisional_relay_route_ids: status === 'action_required' || status === 'confirmation_required' ? ['R05'] : [],
      relay_artifact_route_ids: status === 'release_ready' ? [] : ['R05'],
    },
  } as unknown as OptimizationResult;
}

describe('PlanReadinessBanner', () => {
  it('separates hard route actions from relay confirmation', () => {
    render(<PlanReadinessBanner result={resultWithReadiness('action_required')} />);

    expect(screen.getByRole('alert')).toHaveTextContent('Draft plan: 2 routes require action');
    expect(screen.getByRole('alert')).toHaveTextContent('Resolve 5 violation checks before release');
    expect(screen.getByRole('alert')).toHaveTextContent('1 relay route also requires staffing confirmation');
  });

  it('says "requires" for a single route', () => {
    const result = resultWithReadiness('action_required');
    result.readiness!.action_route_ids = ['R03'];
    render(<PlanReadinessBanner result={result} />);

    expect(screen.getByRole('alert')).toHaveTextContent('Draft plan: 1 route requires action');
    expect(screen.getByRole('alert')).not.toHaveTextContent('1 route require action');
  });

  it('does not call a provisional relay plan release ready', () => {
    render(<PlanReadinessBanner result={resultWithReadiness('confirmation_required')} />);

    expect(screen.getByText('Staffing confirmation required')).toBeVisible();
    expect(screen.queryByText('Release ready')).not.toBeInTheDocument();
  });

  it('keeps explicitly staffed relays locked until per-driver legs exist', () => {
    render(<PlanReadinessBanner result={resultWithReadiness('relay_artifacts_required')} />);

    expect(screen.getByText('Relay driver artifacts required')).toBeVisible();
    expect(screen.getByText(/Generate and validate per-driver legs for 1 staffed relay route/)).toBeVisible();
    expect(screen.queryByText('Release ready')).not.toBeInTheDocument();
  });

  it('marks a plan ready only after blockers and assumptions are cleared', () => {
    render(<PlanReadinessBanner result={resultWithReadiness('release_ready')} />);

    expect(screen.getByText('Release ready')).toBeVisible();
  });

  it('labels draft metrics and locks driver artifacts while keeping review exports', () => {
    const result = resultWithReadiness('action_required');
    result.routes = [{
      route_id: 'R03', on_time: true, stops: [], trailer_config: '40+40',
      temperature_group: 'AMBIENT', total_miles: 100, total_minutes: 600,
      total_weight_lbs: 1000, total_cube: 100, weight_capacity_lbs: 40000,
      cube_capacity: 1800, weight_utilization: 0.025, cube_utilization: 0.056,
      estimated_cost_usd: 500, states_traversed: ['UT'],
    }];
    result.total_miles = 100;
    result.total_cost_usd = 500;
    result.savings_percent = 20;
    result.savings_usd = 100;
    result.average_cube_utilization = 0.056;
    result.exceptions = [];

    const { container } = render(
      <>
        <KpiCards result={result} />
        <DownloadsPanel result={result} sessionId="session-1" />
      </>,
    );

    expect(screen.getByText('1 direct from the DC')).toBeVisible();
    expect(screen.getByText('5 violation checks · 0 warnings')).toBeVisible();
    expect(screen.getByText('two-trailer sets across the plan')).toBeVisible();
    expect(screen.getAllByText('draft estimate; changes after repairs')).toHaveLength(2);
    expect(screen.getByText('Full dispatch packet (.zip)').closest('a')).toBeNull();
    expect(screen.getByText('Draft manifest workbook (.xlsx)').closest('a')).not.toBeNull();
    expect(container.querySelectorAll('[aria-disabled="true"]')).toHaveLength(2);
  });
});