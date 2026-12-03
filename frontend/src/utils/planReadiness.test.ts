import { describe, expect, it } from 'vitest';
import type { PlanReadiness } from '../types';
import { lockedArtifactsReason } from './planReadiness';

function readiness(over: Partial<PlanReadiness>): PlanReadiness {
  return {
    status: 'action_required', release_ready: false, action_route_ids: [], violation_checks: 0,
    provisional_relay_route_ids: [], relay_artifact_route_ids: [], ...over,
  };
}

describe('lockedArtifactsReason', () => {
  it('names the routes behind the violation checks', () => {
    expect(lockedArtifactsReason(readiness({ action_route_ids: ['R03'], violation_checks: 2 }))).toBe(
      'Resolve 2 violation checks on route R03 before generating driver artifacts.',
    );
  });

  it('names the first four routes and counts the rest', () => {
    const ids = ['R01', 'R02', 'R03', 'R04', 'R05', 'R06'];
    expect(lockedArtifactsReason(readiness({ action_route_ids: ids, violation_checks: 7 }))).toBe(
      'Resolve 7 violation checks on routes R01, R02, R03, R04 and 2 more before generating driver artifacts.',
    );
  });

  it('counts findings on the whole plan apart from routes', () => {
    expect(lockedArtifactsReason(readiness({
      action_route_ids: ['R03', 'PLAN:STORE_GROUPS_OVERRIDE:22901'], violation_checks: 2,
    }))).toBe('Resolve 2 violation checks on route R03 and 1 plan-wide finding before generating driver artifacts.');
    expect(lockedArtifactsReason(readiness({
      action_route_ids: ['PLAN:RELAY_POLICY_REPLAN_REQUIRED:'], violation_checks: 1,
    }))).toBe('Resolve 1 violation check on 1 plan-wide finding before generating driver artifacts.');
  });

  it('names the relay routes that need confirming or their driver legs', () => {
    expect(lockedArtifactsReason(readiness({
      status: 'confirmation_required', provisional_relay_route_ids: ['R09', 'R10'],
    }))).toBe('Confirm 2 provisional relay routes (R09, R10) before generating driver artifacts.');
    expect(lockedArtifactsReason(readiness({
      status: 'relay_artifacts_required', relay_artifact_route_ids: ['R11'],
    }))).toBe('Generate per-driver legs for 1 staffed relay route (R11) before release.');
  });

  it('is empty once the plan is release ready', () => {
    expect(lockedArtifactsReason(readiness({ status: 'release_ready', release_ready: true }))).toBe('');
  });
});
