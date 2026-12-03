import type { OptimizationResult, PlanReadiness } from '../types';

export function getPlanReadiness(result: OptimizationResult): PlanReadiness {
  if (result.readiness) return result.readiness;

  const violations = result.exceptions.filter((item) => item.severity === 'VIOLATION');
  const actionRouteIds = [...new Set(
    violations.map((item) => item.route_id || `PLAN:${item.code}:${item.location_code || ''}`),
  )].sort();
  const provisionalRelayRouteIds = result.routes
    .filter((route) => route.relay_applied && route.relay_capacity_assumed)
    .map((route) => route.route_id)
    .sort();
  const relayArtifactRouteIds = result.routes
    .filter((route) =>
      route.relay_applied
      && !route.relay_capacity_assumed
      && !route.relay_artifacts_ready
    )
    .map((route) => route.route_id)
    .sort();
  const status: PlanReadiness['status'] = violations.length > 0
    ? 'action_required'
    : provisionalRelayRouteIds.length > 0
      ? 'confirmation_required'
      : relayArtifactRouteIds.length > 0
        ? 'relay_artifacts_required'
      : 'release_ready';

  return {
    status,
    release_ready: status === 'release_ready',
    action_route_ids: actionRouteIds,
    violation_checks: violations.length,
    provisional_relay_route_ids: provisionalRelayRouteIds,
    relay_artifact_route_ids: relayArtifactRouteIds,
  };
}

const NAMED_LIMIT = 4;

function named(ids: readonly string[]): string {
  const shown = ids.slice(0, NAMED_LIMIT).join(', ');
  return ids.length > NAMED_LIMIT ? `${shown} and ${ids.length - NAMED_LIMIT} more` : shown;
}

/**
 * Why the driver artifacts are locked, naming the routes that block them, for the locked exports' tooltip.
 * A finding on the whole plan, which has no route, is counted apart ("PLAN:" ids). Empty when nothing blocks.
 */
export function lockedArtifactsReason(readiness: PlanReadiness): string {
  if (readiness.release_ready) return '';
  if (readiness.status === 'action_required') {
    const routes = readiness.action_route_ids.filter((id) => !id.startsWith('PLAN:'));
    const planWide = readiness.action_route_ids.length - routes.length;
    const where = [
      routes.length ? `on route${routes.length === 1 ? '' : 's'} ${named(routes)}` : '',
      planWide ? `${routes.length ? 'and ' : 'on '}${planWide} plan-wide finding${planWide === 1 ? '' : 's'}` : '',
    ].filter(Boolean).join(' ');
    return `Resolve ${readiness.violation_checks} violation check${readiness.violation_checks === 1 ? '' : 's'}${where ? ` ${where}` : ''} before generating driver artifacts.`;
  }
  if (readiness.status === 'confirmation_required') {
    const ids = readiness.provisional_relay_route_ids;
    return `Confirm ${ids.length} provisional relay route${ids.length === 1 ? '' : 's'} (${named(ids)}) before generating driver artifacts.`;
  }
  const ids = readiness.relay_artifact_route_ids;
  return `Generate per-driver legs for ${ids.length} staffed relay route${ids.length === 1 ? '' : 's'} (${named(ids)}) before release.`;
}