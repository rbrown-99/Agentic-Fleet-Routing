import { describe, expect, it } from 'vitest';
import { ask, getSuggestions, summarize } from './agentClient';
import type { OptimizeResponse } from '../types';


function hosResult(): OptimizeResponse {
  return {
    session_id: 'hos-test',
    result: {
      routes: [
        {
          route_id: 'R01-MT',
          states_traversed: ['MT'],
          relay_recommended: true,
          relay_applied: false,
          relay_lane: 'Montana',
          relay_yard: 'Butte',
        },
        {
          route_id: 'R02-WY',
          states_traversed: ['WY'],
          relay_recommended: false,
          relay_applied: false,
        },
      ],
      exceptions: [
        { severity: 'VIOLATION', code: 'DRIVER_HOURS_EXCEEDED', route_id: 'R01-MT', message: 'R01 exceeds 11h.' },
        { severity: 'VIOLATION', code: 'LAYOVER_REQUIRED', route_id: 'R01-MT', message: 'R01 needs HOS action.' },
        { severity: 'VIOLATION', code: 'DRIVER_HOURS_EXCEEDED', route_id: 'R02-WY', message: 'R02 exceeds 11h.' },
        { severity: 'VIOLATION', code: 'LAYOVER_REQUIRED', route_id: 'R02-WY', message: 'R02 needs HOS action.' },
      ],
    },
  } as unknown as OptimizeResponse;
}


describe('agentClient HOS guidance', () => {
  it('deduplicates legacy HOS codes and recommends lane-specific non-team actions', async () => {
    const reply = await ask('Which routes need HOS action?', { result: hosResult() });

    expect(reply.text).toContain('**2 routes** require HOS action');
    expect(reply.text.match(/^• \*\*/gm)).toHaveLength(2);
    expect(reply.text).toContain('available relay turn at Butte');
    expect(reply.text).toContain('Re-cluster the Wyoming run');
    expect(reply.text).not.toContain('**4 routes**');
  });

  it('does not offer a synthetic run before real documents are loaded', () => {
    const suggestions = getSuggestions({ hasResult: false });

    expect(suggestions.map((suggestion) => suggestion.label)).toEqual(['What can you do?']);
    expect(suggestions.map((suggestion) => suggestion.prompt).join(' ')).not.toMatch(/sample|scenario/i);
  });
});

describe('agentClient plan summary', () => {
  function plan(actionRouteIds: string[]): OptimizeResponse {
    return {
      session_id: 'summary-test',
      result: {
        routes: [],
        exceptions: [],
        total_routes: 5,
        total_miles: 1000,
        total_cost_usd: 5000,
        naive_baseline: { total_routes: 9, total_miles: 2000, total_cost_usd: 9000 },
        savings_percent: 44.4,
        savings_usd: 4000,
        average_cube_utilization: 0.8,
        average_weight_utilization: 0.8,
        solve_seconds: 1,
        solver_status: 'OK',
        readiness: {
          status: 'action_required',
          release_ready: false,
          action_route_ids: actionRouteIds,
          violation_checks: actionRouteIds.length,
          provisional_relay_route_ids: [],
          relay_artifact_route_ids: [],
        },
      },
    } as unknown as OptimizeResponse;
  }

  it('says "needs" for one route and "need" for several', () => {
    expect(summarize(plan(['R01']))).toContain('**1 route needs action**');
    expect(summarize(plan(['R01', 'R02']))).toContain('**2 routes need action**');
  });

  it('says what the savings are measured against', () => {
    expect(summarize(plan([]))).toContain(
      'Savings **44.4%** ($4000) against the naive baseline of $9000: one truck per store, no planning, same rates. Not the legacy router\'s plan.',
    );
  });
});