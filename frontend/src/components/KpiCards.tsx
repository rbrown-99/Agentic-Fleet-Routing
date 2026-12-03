import { useState } from 'react';
import type { OptimizationResult } from '../types';
import { getPlanReadiness } from '../utils/planReadiness';
import BaselineExplainer, { isOneTruckPerStore } from './BaselineExplainer';
import { sameTotals, totalsDelta, totalsOf } from '../utils/planTotals';
import type { PlanTotals } from '../utils/planTotals';
import { describeRouteTypes, routeTypeHint, summarizeRouteTypes } from '../utils/routeTypes';
import { isAcmeMode, scrubBrandText } from '../utils/brandMode';

interface Props {
  result: OptimizationResult;
  /** The plan's totals before the last re-solve or edit; the cards show what changed. */
  compareTo?: PlanTotals;
}

function fmtMoney(n: number) {
  return n.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
}

interface Delta { text: string; good: boolean }

/** "−1 route", "+$420": null when the figure did not move. Less is better for every one of these cards. */
function delta(change: number, text: (magnitude: number) => string): Delta | null {
  if (change === 0) return null;
  return { text: `${change < 0 ? '−' : '+'}${text(Math.abs(change))}`, good: change < 0 };
}

export default function KpiCards({ result, compareTo }: Props) {
  const [baselineOpen, setBaselineOpen] = useState(false);
  const total = result.routes.length;
  const warnings = result.exceptions.filter((item) => item.severity === 'WARNING');
  const readiness = getPlanReadiness(result);
  const actions = readiness.action_route_ids.length;
  const provisional = readiness.provisional_relay_route_ids.length;
  const relayArtifacts = readiness.relay_artifact_route_ids.length;
  const isDraft = !readiness.release_ready;

  // Delivery-level on-time: stops served within their window. This is the
  // metric Fleet Operations' SLT tracks, so surface it as its own card.
  let stops = 0;
  let onTimeStops = 0;
  for (const r of result.routes) {
    for (const s of r.stops) {
      stops += 1;
      if (s.on_time) onTimeStops += 1;
    }
  }
  const onTimePct = stops > 0 ? (onTimeStops / stops) * 100 : 100;

  const doublesSets = result.doubles_sets ?? 0;
  const doublesSavings = result.doubles_savings_usd ?? 0;
  const yardOpportunities = result.yard_linehaul_opportunities ?? [];
  const engineSolve = result.engine_solve;
  const showEngineDelta = Boolean(
    engineSolve && ((engineSolve.manual_edits ?? 0) > 0 || Math.abs(result.total_miles - engineSolve.total_miles) > 0.05),
  );
  // Count ALL doubles in the plan (any two-trailer set), not just the ones the
  // consolidation pass formed, so the KPI matches the trailer descriptions in
  // the table (Fleet Operations 2026-07-08).
  const doublesTotal = result.routes.filter(
    (r) => /\d+\s*[+\-xX]\s*\d+/.test(r.trailer_config),
  ).length;
  const actionsSub = actions > 0
    ? `${readiness.violation_checks} violation checks · ${warnings.length} warnings`
    : provisional > 0
      ? `${provisional} relay route${provisional === 1 ? ' needs' : 's need'} staffing confirmation`
      : relayArtifacts > 0
        ? `${relayArtifacts} staffed relay route${relayArtifacts === 1 ? ' needs' : 's need'} driver artifacts`
      : `${warnings.length} warning${warnings.length === 1 ? '' : 's'} to review · release ready`;

  const routeTypes = summarizeRouteTypes(result.routes, result.exceptions);
  const now = totalsOf(result);
  const change = compareTo && !sameTotals(now, compareTo) ? totalsDelta(now, compareTo) : undefined;
  const routeDelta = change && delta(change.routes, (n) => `${n} route${n === 1 ? '' : 's'}`);
  const milesDelta = change && delta(change.miles, (n) => `${n.toLocaleString('en-US')} mi`);
  const costDelta = change && delta(change.cost, (n) => fmtMoney(n));
  const baselineName = isOneTruckPerStore(result.naive_baseline?.mode) ? 'one truck per store' : 'a simple baseline';
  const cards: {
    label: string; value: string; sub: string; title?: string; good?: boolean; warn?: boolean; delta?: Delta | null;
    action?: { label: string; expanded: boolean; controls: string; onClick: () => void };
  }[] = [
    { label: 'Routes',        value: total.toString(),
                              sub: describeRouteTypes(routeTypes),
                              title: routeTypeHint(routeTypes),
                              delta: routeDelta },
    { label: 'On-time',       value: `${onTimePct.toFixed(0)}%`,
                              sub: `${onTimeStops}/${stops} deliveries within window`,
                              good: onTimePct >= 99.5, warn: onTimePct < 95 },
    { label: 'Total miles',   value: result.total_miles.toLocaleString('en-US', { maximumFractionDigits: 0 }),
                              sub: isDraft ? 'draft estimate; changes after repairs' : 'across the released plan',
                              delta: milesDelta },
    { label: 'Total cost',    value: fmtMoney(result.total_cost_usd),
                              sub: isDraft ? 'draft estimate; changes after repairs' : 'released plan estimate',
                              delta: costDelta },
    { label: 'Savings',       value: `${result.savings_percent.toFixed(1)}%`,
                              sub: `${fmtMoney(result.savings_usd)} vs. the naive baseline (${baselineName})`,
                              title: scrubBrandText('Compared with a simple "no planning" version of the same day, not with Legacy Router\'s plan or the previous plan.'),
                              good: result.savings_percent > 0,
                              action: {
                                label: 'What is the naive baseline?',
                                expanded: baselineOpen,
                                controls: 'baseline-explainer',
                                onClick: () => setBaselineOpen((open) => !open),
                              } },
    ...(doublesTotal > 0 ? [{
      label: 'Doubles',       value: `${doublesTotal} set${doublesTotal === 1 ? '' : 's'}`,
                              sub: doublesSets > 0
                                ? `${doublesSets} formed by consolidation, ${fmtMoney(doublesSavings)} saved`
                                : 'two-trailer sets across the plan',
                              good: true,
    }] : []),
                            ...(yardOpportunities.length > 0 ? [{
                              label: 'Yard linehaul',
                              value: `${yardOpportunities.reduce((sum, item) => sum + item.current_single_routes, 0)} → ${yardOpportunities.reduce((sum, item) => sum + item.minimum_sets_by_aggregate_capacity, 0)}`,
                              sub: `${yardOpportunities.map((item) => `${item.yard}: ${item.minimum_sets_by_aggregate_capacity} ${item.set_config}`).join(' · ')} · review only${yardOpportunities.some((item) => item.requires_downstream_repack) ? ', repack required' : ''}`,
                              warn: true,
                            }] : []),
    { label: 'Cube fill',     value: `${(result.average_cube_utilization * 100).toFixed(0)}%`,
                              sub: 'average trailer cube utilization' },
    { label: 'Actions',       value: actions.toString(),
                              sub: actionsSub,
                              warn: actions > 0 || provisional > 0 || relayArtifacts > 0 },
  ];

  return (
    <>
      <div className="kpis" data-demo="kpi-cards">
        {cards.map(c => (
          <div key={c.label} className={`kpi ${c.good ? 'kpi-good' : ''} ${c.warn ? 'kpi-warn' : ''}`} title={c.title}>
            <div className="kpi-value">{c.value}</div>
            {c.delta && (
              <div className={`kpi-delta kpi-delta--${c.delta.good ? 'good' : 'bad'}`} title="Compared with the plan before the last change">
                {c.delta.text} <span>vs before</span>
              </div>
            )}
            <div className="kpi-label">{c.label}</div>
            <div className="kpi-sub">{c.sub}</div>
            {c.action && (
              <button
                type="button"
                className="kpi-link"
                aria-expanded={c.action.expanded}
                aria-controls={c.action.controls}
                onClick={c.action.onClick}
              >
                {c.action.expanded ? 'Hide the explanation' : c.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
      {baselineOpen && (
        <BaselineExplainer id="baseline-explainer" result={result} onClose={() => setBaselineOpen(false)} />
      )}
      {showEngineDelta && engineSolve && (() => {
        const variance = variancePercent(engineSolve.total_miles, result.total_miles);
        const within = variance != null && Math.abs(variance) <= ENGINE_VARIANCE_TARGET_PCT;
        return (
          <div
            className={`engine-solve-delta${variance != null && !within ? ' is-over' : ''}`}
            role="status"
            title={scrubBrandText('Operating policy: the engine solve is measured against the final plan the router approves. This plan is that final plan once the router approves it.')}
          >
            Engine solve vs this plan: {engineSolve.total_miles.toLocaleString('en-US', { maximumFractionDigits: 1 })} vs {result.total_miles.toLocaleString('en-US', { maximumFractionDigits: 1 })} mi ({formatPercent(variance)}) after {engineSolve.manual_edits} manual change{engineSolve.manual_edits === 1 ? '' : 's'}
            <span>{variance == null ? `${isAcmeMode() ? 'Acme' : 'Acme'} target: within 1%` : within ? 'Within the 1% target' : 'Over the 1% target'}</span>
          </div>
        );
      })()}
    </>
  );
}

// Operating policy: the initial engine solve is successful while it stays
// within 1% of the final plan the router approves.
const ENGINE_VARIANCE_TARGET_PCT = 1;

function variancePercent(engine: number, final: number): number | null {
  if (!Number.isFinite(engine) || !Number.isFinite(final) || final === 0) return null;
  return ((engine - final) / final) * 100;
}

function formatPercent(pct: number | null): string {
  if (pct == null) return '—';
  return `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`;
}
