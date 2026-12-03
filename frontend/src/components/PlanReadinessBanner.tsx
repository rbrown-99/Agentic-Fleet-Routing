import { CircleCheck, ClipboardCheck, FileWarning, ShieldAlert } from 'lucide-react';
import type { OptimizationResult } from '../types';
import { getPlanReadiness } from '../utils/planReadiness';

interface Props {
  result: OptimizationResult;
}

export default function PlanReadinessBanner({ result }: Props) {
  const readiness = getPlanReadiness(result);
  const actions = readiness.action_route_ids.length;
  const provisional = readiness.provisional_relay_route_ids.length;
  const jumpRouteIds = [...new Set([
    ...readiness.action_route_ids,
    ...readiness.provisional_relay_route_ids,
    ...readiness.relay_artifact_route_ids,
  ].filter((id) => !id.startsWith('PLAN:')))].slice(0, 6);
  const jumpLinks = jumpRouteIds.length > 0 ? (
    <div className="readiness-jumps" aria-label="Jump to blocked routes">
      {jumpRouteIds.map((id) => <a key={id} href={`#route-${id}`}>{id}</a>)}
    </div>
  ) : null;

  if (readiness.status === 'action_required') {
    return (
      <section className="plan-readiness plan-readiness-action" role="alert" data-demo="readiness-banner">
        <ShieldAlert size={20} strokeWidth={2} aria-hidden />
        <div>
          <strong>Draft plan: {actions} route{actions === 1 ? ' requires' : 's require'} action</strong>
          <span>
            What blocks dispatch: Resolve {readiness.violation_checks} violation check{readiness.violation_checks === 1 ? '' : 's'} before release.
            {provisional > 0 && ` ${provisional} relay route${provisional === 1 ? ' also requires' : 's also require'} staffing confirmation.`}
          </span>
          {jumpLinks}
        </div>
      </section>
    );
  }

  if (readiness.status === 'confirmation_required') {
    return (
      <section className="plan-readiness plan-readiness-confirm" role="status" data-demo="readiness-banner">
        <ClipboardCheck size={20} strokeWidth={2} aria-hidden />
        <div>
          <strong>Staffing confirmation required</strong>
          <span>
            What blocks dispatch: Confirm {provisional} provisionally planned relay route{provisional === 1 ? '' : 's'} in Daily staffing before release.
          </span>
          {jumpLinks}
        </div>
      </section>
    );
  }

  if (readiness.status === 'relay_artifacts_required') {
    const relayArtifacts = readiness.relay_artifact_route_ids.length;
    return (
      <section className="plan-readiness plan-readiness-confirm" role="alert" data-demo="readiness-banner">
        <FileWarning size={20} strokeWidth={2} aria-hidden />
        <div>
          <strong>Relay driver artifacts required</strong>
          <span>
            What blocks dispatch: Generate and validate per-driver legs for {relayArtifacts} staffed relay route{relayArtifacts === 1 ? '' : 's'} before release.
          </span>
          {jumpLinks}
        </div>
      </section>
    );
  }

  const relayRoutes = result.routes.filter((route) => route.relay_applied || route.relay_recommended).length;
  const warnings = result.exceptions.filter((finding) => finding.severity === 'WARNING' && !finding.acknowledged).length;
  return (
    <section className="plan-readiness plan-readiness-ready" role="status" data-demo="readiness-banner">
      <CircleCheck size={20} strokeWidth={2} aria-hidden />
      <div>
        <strong>Release ready</strong>
        <span>
          No hard validator blockers remain{relayRoutes > 0 ? ' and relay capacity is confirmed' : ''}.
          {warnings > 0 && ` Review ${warnings} warning${warnings === 1 ? '' : 's'} in Analysis & exceptions before dispatch.`}
        </span>
      </div>
    </section>
  );
}