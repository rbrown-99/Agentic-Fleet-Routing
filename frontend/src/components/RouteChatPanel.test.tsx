import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { OptimizeResponse, Route } from '../types';
import ChatInterface from './ChatInterface';

function route(): Route {
  return {
    route_id: "R03-40'-AMBIENT",
    trailer_config: "40'",
    temperature_group: 'AMBIENT',
    stops: [],
    total_miles: 100,
    total_minutes: 480,
    total_weight_lbs: 10_000,
    total_cube: 800,
    weight_capacity_lbs: 40_000,
    cube_capacity: 1_800,
    weight_utilization: 0.25,
    cube_utilization: 0.44,
    estimated_cost_usd: 500,
    on_time: true,
    states_traversed: ['UT'],
  };
}

function response(): OptimizeResponse {
  const selected = route();
  return {
    session_id: 'session-1',
    result: {
      routes: [selected],
      exceptions: [],
      considerations: [],
      relaxed_constraints: [],
      total_routes: 1,
      total_miles: 100,
      total_cost_usd: 500,
      average_weight_utilization: 0.25,
      average_cube_utilization: 0.44,
      naive_baseline: { total_routes: 1, total_miles: 100, total_cost_usd: 600 },
      savings_usd: 100,
      savings_percent: 16.7,
      solver_status: 'OK',
      solve_seconds: 1,
    },
  };
}

describe('route chat panel', () => {
  it('stays focused on the selected route with route-specific suggestions', () => {
    const result = response();
    render(
      <ChatInterface
        variant="route"
        announceResults={false}
        sessionId={result.session_id}
        result={result}
        onResult={vi.fn()}
        activeMcp="R"
        uiContext={{ selectedRouteId: result.result.routes[0].route_id }}
      />,
    );

    expect(screen.getByText('Route copilot')).toBeVisible();
    expect(screen.getByText("R03-40'-GROCERY")).toBeVisible();
    expect(screen.getByText(/Ask about this route's freight/)).toBeVisible();
    expect(screen.getByRole('button', { name: /Explain R03-40'-GROCERY/ })).toBeVisible();
    expect(screen.getByRole('button', { name: 'What needs action?' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Can it consolidate?' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Delivery-window risk' })).toBeVisible();
    expect(screen.queryByRole('button', { name: /Expand chat/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Draft plan requires/)).not.toBeInTheDocument();
  });

  it('keeps only the latest automatic plan summary in global chat', async () => {
    const first = response();
    const second: OptimizeResponse = {
      ...first,
      result: {
        ...first.result,
        total_cost_usd: 550,
        savings_usd: 50,
        savings_percent: 8.3,
      },
    };
    const { container, rerender } = render(
      <ChatInterface
        sessionId={first.session_id}
        result={first}
        onResult={vi.fn()}
        activeMcp="R"
      />,
    );
    await waitFor(() => expect(container.querySelector('.messages')).toHaveTextContent('$500 cost'));

    rerender(
      <ChatInterface
        sessionId={second.session_id}
        result={second}
        onResult={vi.fn()}
        activeMcp="R"
      />,
    );

    await waitFor(() => {
      expect(container.querySelector('.messages')).toHaveTextContent('$550 cost');
      expect(container.querySelector('.messages')).not.toHaveTextContent('$500 cost');
    });
    expect(screen.getAllByText('Plan release-ready.')).toHaveLength(1);
  });
});