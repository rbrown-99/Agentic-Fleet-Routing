import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import {
  ArrowUpToLine,
  CheckCircle2,
  CircleAlert,
  GitMerge,
  Info,
  LoaderCircle,
  RadioTower,
  RefreshCw,
  Scissors,
  TriangleAlert,
  Truck,
} from 'lucide-react';
import type { Route, RouteDepot, RouteStop, ExceptionItem, StopOrderLine } from '../types';
import { exportUrls } from '../services/apiClient';
import { getStoreBrand, BRAND_LOGO_URL, BRAND_LABEL } from '../utils/storeBrand';
import { isAcmeMode, scrubLocationName } from '../utils/brandMode';
import { canAcceptFinding, exceptionLabel, exceptionMessage } from '../utils/exceptionPresentation';
import { canMoveBetweenRoutes, friendlyTemperatureLabel, routeDisplayId, routeNumberLabel } from '../utils/routeLabels';
import TrailerLoads from './TrailerLoads';
import RouteMap from './RouteMap';

export interface StopMoveArgs {
  stopLocationCode?: string;
  stopLocationCodes?: string[];
  moveAllStops?: boolean;
  toRouteId: string;
  targetIndex?: number;
  orderIds?: string[];
  splitCube?: number;
  splitPallets?: number;
  newTrailerConfig?: string;
  acknowledgeOverCubeReason?: string;
}

interface Props {
  route?: Route;
  depot?: RouteDepot | null;
  dcProfileId?: string;
  commodityMixingPolicy?: 'open' | 'bulkhead';
  /** All routes, used to build the "Move stop to..." drop list when DnD is wired in. */
  allRoutes: Route[];
  exceptions?: ExceptionItem[];
  onClose: () => void;
  /**
   * Move or split stops from `route` (the open drawer) to another route or `__new__`.
   */
  onMoveStop?: (args: StopMoveArgs) => void;
  /** Swap this route onto a different trailer equipment configuration. */
  onChangeTrailer?: (args: { routeId: string; trailerConfig: string }) => Promise<void> | void;
  /** Accept or clear a waivable finding directly inside the route drawer. */
  onAcceptFinding?: (item: ExceptionItem, reason: string) => Promise<void>;
  onClearFinding?: (item: ExceptionItem) => Promise<void>;
  /** Disable interactive controls while a move is in flight. */
  busy?: boolean;
  /** Session id, when present enables per-route XLSX export buttons. */
  sessionId?: string;
  /** Backend-owned release gate for all driver-facing artifacts. */
  releaseReady?: boolean;
  /** Currently-focused stop in the chat context, if any — mirrored back
   *  from App.tsx so we can highlight that row. */
  selectedStopCode?: string;
  /** Called when the dispatcher clicks a stop row. Lifts the location_code
   *  to App state so it ends up in the chat's UI context ("this stop"). */
  onSelectStop?: (locationCode: string | undefined) => void;
  /** Apply a supported hard-blocker remedy and return operator-facing status. */
  onApplyFix?: (action: RouteFixAction) => Promise<string>;
  /** Route-focused copilot chat rendered inside the drill-down workspace. */
  agentPanel?: ReactNode;
}

export type RouteFixAction =
  | {
      kind: 'add_relay_capacity';
      routeId: string;
      relayLane: string;
      relayYard?: string | null;
    }
  | {
      kind: 'replan_without_trailer';
      routeId: string;
      trailerConfig: string;
    }
  | {
      kind: 'prioritize_stop';
      routeId: string;
      locationCode: string;
    };

/**
 * Side drawer that shows the full breakdown for a selected route:
 *
 *   * Header KPIs — trailer, temp group, miles, hours, total weight/cube
 *     plus the utilization percentage and the route-level cost.
 *   * Trip table — DC → store₁ → … → DC sequence with per-leg arrival /
 *     depart times and what's delivered at each stop.
 *   * Per-stop orders — case-level breakdown (PO, commodity, weight, cube,
 *     cases) so a dispatcher can answer "what's actually on this truck?"
 *     without leaving the page.
 *   * Drag-and-drop — each stop is draggable; drop target is either
 *     another route's row in the summary table OR the "Move to…" dropdown
 *     inside this drawer.
 *
 * Closes on Esc or scrim click.
 */

function fixForFinding(item: ExceptionItem, route: Route): RouteFixAction | undefined {
  if (item.severity !== 'VIOLATION') return undefined;
  if (
    item.code === 'LAYOVER_REQUIRED'
    && route.relay_recommended
    && !route.relay_applied
    && route.relay_lane
  ) {
    return {
      kind: 'add_relay_capacity',
      routeId: route.route_id,
      relayLane: route.relay_lane,
      relayYard: route.relay_yard,
    };
  }
  if (item.code === 'STORE_TRAILER_LENGTH' || item.code === 'STATE_COMBO_LENGTH') {
    return {
      kind: 'replan_without_trailer',
      routeId: route.route_id,
      trailerConfig: route.trailer_config,
    };
  }
  if (item.code === 'DELIVERY_LATE' && item.location_code) {
    return {
      kind: 'prioritize_stop',
      routeId: route.route_id,
      locationCode: item.location_code,
    };
  }
  return undefined;
}

function fixKey(action: RouteFixAction): string {
  if (action.kind === 'add_relay_capacity') return `${action.kind}:${action.relayLane}`;
  if (action.kind === 'replan_without_trailer') return `${action.kind}:${action.trailerConfig}`;
  return `${action.kind}:${action.locationCode}`;
}

export default function RouteDetailDrawer({
  route,
  depot,
  dcProfileId,
  commodityMixingPolicy = 'bulkhead',
  allRoutes,
  exceptions = [],
  onClose,
  onMoveStop,
  onChangeTrailer,
  onAcceptFinding,
  onClearFinding,
  busy = false,
  sessionId,
  releaseReady = false,
  selectedStopCode,
  onSelectStop,
  onApplyFix,
  agentPanel,
}: Props) {
  // All hooks MUST live above the `if (!route) return null` early-out below,
  // or React throws "Rendered more hooks than during the previous render"
  // the second time the drawer mounts.
  const [downloadErr, setDownloadErr] = useState<string | null>(null);
  const [fixBusy, setFixBusy] = useState<string | null>(null);
  const [fixFeedback, setFixFeedback] = useState<{
    tone: 'ok' | 'error';
    text: string;
  } | null>(null);
  const [mergeTargetId, setMergeTargetId] = useState('');
  const [mergeOverCubeReason, setMergeOverCubeReason] = useState('Warehouse approved: product mix & stackability fit trailer');

  // Esc-to-close
  useEffect(() => {
    if (!route) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [route, onClose]);

  // Clear any prior download error when the drawer opens onto a different
  // route — stale red callouts from a previous route would be confusing.
  useEffect(() => {
    setDownloadErr(null);
    setFixBusy(null);
    setFixFeedback(null);
    setMergeTargetId('');
  }, [route?.route_id]);

  if (!route) return null;

  const standardTrailers = dcProfileId === 'denver'
    ? ["53'", "26'"]
    : ["53'", "48'", "45'", "40'", "34'", "30'", "28'", "48+28", "40+28", "40+40", "45+45", "48+40", "53+28"];
  const trailerOptions = Array.from(new Set([
    route.trailer_config,
    ...allRoutes.map((r) => r.trailer_config),
    ...standardTrailers,
  ]));

  const routeExceptions = exceptions.filter((e) => e.route_id === route.route_id);
  const violations = routeExceptions.filter((e) => e.severity === 'VIOLATION');
  const warnings = routeExceptions.filter((e) => e.severity === 'WARNING');
  const planningNotes = routeExceptions.filter((e) =>
    e.severity === 'INFO' && (e.code === 'LAYOVER_SUGGESTED' || e.code === 'LAYOVER_AFTER_DELIVERY')
  );
  const hosAction = violations.find((item) =>
    item.code === 'LAYOVER_REQUIRED' || item.code === 'HOS_RECLUSTER_REQUIRED'
  );
  const groupedHosCodes = hosAction
    ? violations
        .filter((item) =>
          item.code === 'DRIVER_HOURS_EXCEEDED'
          || item.code === 'ON_DUTY_WINDOW_EXCEEDED'
        )
        .map((item) => item.code)
    : [];
  const reviewViolations = hosAction
    ? violations.filter((item) =>
        item.code !== 'DRIVER_HOURS_EXCEEDED'
        && item.code !== 'ON_DUTY_WINDOW_EXCEEDED'
      )
    : violations;
  const seenFixes = new Set<string>();
  const violationFixes = reviewViolations.map((item) => {
    const action = fixForFinding(item, route);
    if (!action || !onApplyFix) return undefined;
    const key = fixKey(action);
    if (seenFixes.has(key)) return undefined;
    seenFixes.add(key);
    return action;
  });
  const serviceMinutes = route.stops.reduce(
    (total, stop) => total + Math.max(0, stop.departure_minutes_from_start - stop.arrival_minutes_from_start),
    0,
  );
  const driveMinutes = Math.max(0, route.total_minutes - serviceMinutes);
  const aggregateHos = Boolean(route.relay_artifacts_ready || route.consolidated_set);
  const hosKpiSub = route.consolidated_set
    ? `Aggregate across the ${route.break_yard ?? 'yard'} handoff, not one driver shift`
    : route.relay_artifacts_ready
      ? `${route.relay_driver_count ?? 0} validated driver legs; longest ${(route.relay_max_leg_drive_hours ?? 0).toFixed(1)}h`
      : route.relay_capacity_assumed
        ? `Provisional ${route.relay_yard ?? 'yard'} relay; confirm turns and generate driver legs`
        : route.relay_applied
          ? route.relay_max_leg_drive_hours != null
            ? `Longest generated leg ${route.relay_max_leg_drive_hours.toFixed(1)}h; release blocked`
            : 'Staffed relay; generated delivery equipment still fails execution checks'
      : '11h drive / 14h duty limits';

  // Routes that could receive a moved stop (same temp group, not this one).
  const moveTargets = allRoutes.filter(
    target => canMoveBetweenRoutes(route, target, commodityMixingPolicy),
  );
  // Relay routes can be reordered: the delivery driver
  // then runs the stops in this order. Yard-paired and consolidated loads
  // still have to be replanned.
  const sameRouteReorderBlocked = Boolean(route.consolidated_set || route.linehaul_partner_route_id);
  const reorderDisabledTitle = sameRouteReorderBlocked
    ? 'Yard-paired or consolidated routes cannot be reordered.'
    : busy
      ? 'A stop move is already in progress.'
      : undefined;
  const reorderTitle = route.relay_applied
    ? 'The relay delivery driver runs the stops in this order.'
    : undefined;

  const scheduleUrl = sessionId && releaseReady
    ? exportUrls(sessionId).driverScheduleXlsx(route.route_id)
    : undefined;
  // Mirror the backend's `_safe()` so the saved file name matches the
  // Content-Disposition the server emits — and so the browser doesn't
  // fall back to `R02-45+45-AMBIENT.xlsx` (which Edge sometimes refuses
  // because `+` in a download-attribute filename interacts badly with
  // the platform's safe-filename rules).
  const safeRouteId = route.route_id.replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 80) || 'route';
  const scheduleFilename = `driver-schedule-${safeRouteId}.xlsx`;

  /** Fetch + save as blob. Replaces the previous `<a download>` link so a
   *  non-2xx response shows the operator the real error (route not found,
   *  session lost, etc.) instead of Edge's generic "Couldn't download —
   *  No file" message. */
  async function downloadSchedule(e: React.MouseEvent) {
    e.preventDefault();
    if (!scheduleUrl) return;
    setDownloadErr(null);
    try {
      const res = await fetch(scheduleUrl, { credentials: 'same-origin' });
      if (!res.ok) {
        const body = await res.text().catch(() => '');
        throw new Error(
          `Download failed (${res.status}): ${body.slice(0, 220) || res.statusText}`,
        );
      }
      const blob = await res.blob();
      // Sanity check — when the SPA fallback rewrites a 404 to index.html,
      // the response is text/html, not xlsx. Surface that clearly instead
      // of saving a renamed HTML page.
      const ct = res.headers.get('content-type') || '';
      if (!ct.includes('spreadsheetml') && !ct.includes('octet-stream') && !ct.includes('xlsx')) {
        throw new Error(`Unexpected response type "${ct}" — the API didn't return an XLSX. Try refreshing the page (the session may have expired).`);
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = scheduleFilename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoke after the click so the browser has time to start the save.
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err: any) {
      setDownloadErr(String(err?.message || err));
    }
  }

  async function applyFix(action: RouteFixAction) {
    if (!onApplyFix || fixBusy) return;
    const key = fixKey(action);
    setFixBusy(key);
    setFixFeedback(null);
    try {
      const text = await onApplyFix(action);
      setFixFeedback({ tone: 'ok', text });
    } catch (err: any) {
      setFixFeedback({ tone: 'error', text: String(err?.message || err) });
    } finally {
      setFixBusy(null);
    }
  }

  return (
    <div className="route-drawer" role="dialog" aria-label={`Route ${route.route_number ?? route.route_id} detail`}>
      <header className="drawer-header" role="group" aria-label="Route summary">
          <div>
            <div className="drawer-title">
              <span className="drawer-route-id">
                {route.route_number ? `Route ${routeNumberLabel(route)}` : routeDisplayId(route.route_id, route.temperature_group)}
              </span>
            </div>
            <div className="drawer-sub">
              {route.route_number ? `${routeDisplayId(route.route_id, route.temperature_group)} · ` : ''}
              {(route.relay_route_numbers?.length ?? 0) > 1 ? `Relay legs ${route.relay_route_numbers!.join(' / ')} · ` : ''}
              {route.trailer_config} · {friendlyTemperatureLabel(route.temperature_group)} ·{' '}
              {route.states_traversed.join(', ') || '—'}
            </div>
          </div>
          <div className="drawer-header-btns">
            <button
              type="button"
              className="drawer-close"
              onClick={onClose}
              aria-label="Close detail (Esc)"
            >
              ✕
            </button>
          </div>
        </header>

        <div className="drawer-workspace">
          <section className="drawer-map-pane" data-demo="route-drawer-map" aria-label={`Map for ${route.route_id}`}>
            <div className="drawer-map-head">
              <span>Route map</span>
              <small>Selected route only · stop sequence, not road geometry</small>
            </div>
            <div className="drawer-map-canvas">
              <RouteMap
                routes={allRoutes}
                depot={depot}
                selectedRouteId={route.route_id}
                isolateSelected
                height="100%"
              />
            </div>
          </section>

        <div className="drawer-detail-pane">

        {(onChangeTrailer || (onMoveStop && moveTargets.length > 0)) && !sameRouteReorderBlocked && (
          <section className="drawer-manual-toolbar" aria-label="Manual route equipment and consolidation">
            {onChangeTrailer && trailerOptions.length > 1 && (
              <label className="drawer-manual-field">
                <span className="drawer-manual-label"><Truck size={13} aria-hidden /> Equipment</span>
                <select
                  className="drawer-move-select"
                  value={route.trailer_config}
                  disabled={busy}
                  onChange={(e) => {
                    if (e.target.value && e.target.value !== route.trailer_config) {
                      void onChangeTrailer({ routeId: route.route_id, trailerConfig: e.target.value });
                    }
                  }}
                >
                  {trailerOptions.map((cfg) => (
                    <option key={cfg} value={cfg}>{cfg}</option>
                  ))}
                </select>
              </label>
            )}
            {onMoveStop && moveTargets.length > 0 && (
              <div className="drawer-manual-merge">
                <label className="drawer-manual-field">
                  <span className="drawer-manual-label"><GitMerge size={13} aria-hidden /> Move entire route into</span>
                  <select
                    className="drawer-move-select"
                    value={mergeTargetId}
                    disabled={busy}
                    onChange={(e) => {
                      const chosen = e.target.value;
                      if (!chosen) {
                        setMergeTargetId('');
                        return;
                      }
                      const target = moveTargets.find((t) => t.route_id === chosen);
                      if (target && target.total_cube + route.total_cube > target.cube_capacity + 0.5) {
                        setMergeTargetId(chosen);
                      } else {
                        setMergeTargetId('');
                        onMoveStop({ moveAllStops: true, toRouteId: chosen });
                      }
                    }}
                  >
                    <option value="">— choose destination route —</option>
                    {moveTargets.map((t) => {
                      const projCube = t.total_cube + route.total_cube;
                      const pct = t.cube_capacity > 0 ? Math.round((projCube / t.cube_capacity) * 100) : 0;
                      const over = projCube > t.cube_capacity + 0.5;
                      return (
                        <option key={t.route_id} value={t.route_id}>
                          {routeDisplayId(t.route_id, t.temperature_group)} ({t.trailer_config}) → {Math.round(projCube).toLocaleString()}/{Math.round(t.cube_capacity).toLocaleString()} ft³ ({pct}%{over ? ' OVER CUBE' : ''})
                        </option>
                      );
                    })}
                  </select>
                </label>
                {mergeTargetId && (() => {
                  const target = moveTargets.find((t) => t.route_id === mergeTargetId);
                  if (!target) return null;
                  const overAmt = Math.round(target.total_cube + route.total_cube - target.cube_capacity);
                  return (
                    <div className="drawer-overcube-prompt" role="region" aria-label="Warehouse over-cube confirmation">
                      <p>
                        <strong>+{overAmt.toLocaleString()} ft³ over {target.trailer_config} cube cap.</strong>{' '}
                        Confirm warehouse fit to merge and mark approved, or merge and keep flagged:
                      </p>
                      <input
                        type="text"
                        className="drawer-overcube-input"
                        value={mergeOverCubeReason}
                        onChange={(e) => setMergeOverCubeReason(e.target.value)}
                        placeholder="Warehouse approval reason"
                        aria-label="Warehouse approval reason"
                      />
                      <div className="drawer-overcube-btns">
                        <button
                          type="button"
                          className="drawer-overcube-btn is-primary"
                          disabled={busy || !mergeOverCubeReason.trim()}
                          onClick={() => {
                            const dest = mergeTargetId;
                            setMergeTargetId('');
                            onMoveStop({
                              moveAllStops: true,
                              toRouteId: dest,
                              acknowledgeOverCubeReason: mergeOverCubeReason.trim(),
                            });
                          }}
                        >
                          Merge + approve with warehouse
                        </button>
                        <button
                          type="button"
                          className="drawer-overcube-btn"
                          disabled={busy}
                          onClick={() => {
                            const dest = mergeTargetId;
                            setMergeTargetId('');
                            onMoveStop({ moveAllStops: true, toRouteId: dest });
                          }}
                        >
                          Merge (leave flagged)
                        </button>
                        <button
                          type="button"
                          className="drawer-overcube-btn"
                          onClick={() => setMergeTargetId('')}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  );
                })()}
              </div>
            )}
          </section>
        )}

        {scheduleUrl && (
          <div className="drawer-actions">
            <a
              className="drawer-action drawer-action-primary"
              href={scheduleUrl}
              onClick={downloadSchedule}
              download={scheduleFilename}
              title="Driver schedule XLSX in the customer template format"
            >
              <span className="drawer-action-icon" aria-hidden>📅</span>
              <span className="drawer-action-text">
                <span className="drawer-action-title">Driver schedule (.xlsx)</span>
                <span className="drawer-action-sub">
                  Email this to the driver · customer template format
                </span>
              </span>
              <span className="drawer-action-arrow" aria-hidden>↓</span>
            </a>
            {downloadErr && (
              <div className="drawer-action-err" role="alert">
                {downloadErr}
              </div>
            )}
          </div>
        )}
        {sessionId && !releaseReady && (
          <div className="drawer-action drawer-action-locked" role="status">
            Driver schedule locked until all plan release checks pass.
          </div>
        )}

        <div className="drawer-kpis">
          {(() => {
            const margins = route.stops
              .map((stop) => stop.window_margin_minutes)
              .filter((value): value is number => value != null);
            const tightest = margins.length > 0 ? Math.min(...margins) : null;
            const lateStops = margins.filter((value) => value < 0).length;
            const scheduleSub = tightest == null
              ? 'Window margin unavailable'
              : tightest >= 0
                ? `All ${route.stops.length} stops in window · tightest +${tightest.toFixed(0)} min`
                : `${lateStops} late stop${lateStops === 1 ? '' : 's'} · worst ${Math.abs(tightest).toFixed(0)} min`;
            return (
              <Kpi
                label="Schedule"
                value={route.on_time ? 'On time' : 'Late'}
                sub={scheduleSub}
                severity={route.on_time ? 'ok' : 'late'}
              />
            );
          })()}
          <Kpi label="Stops" value={String(route.stops.length)} />
          <Kpi label="Miles" value={route.total_miles.toFixed(0)} />
          <Kpi
            label={aggregateHos ? 'Aggregate drive / duty' : 'Drive / duty'}
            value={`${(driveMinutes / 60).toFixed(1)} / ${(route.total_minutes / 60).toFixed(1)}h`}
            sub={hosKpiSub}
          />
          <Kpi
            label="Weight"
            value={`${route.total_weight_lbs.toLocaleString(undefined, { maximumFractionDigits: 0 })} lb`}
            sub={`${(route.weight_utilization * 100).toFixed(1)}% of cap`}
          />
          <Kpi
            label="Cube"
            value={`${route.total_cube.toLocaleString(undefined, { maximumFractionDigits: 0 })} ft³`}
            sub={`${(route.cube_utilization * 100).toFixed(1)}% of cap`}
          />
          <Kpi
            label="Cost"
            value={`$${route.estimated_cost_usd.toFixed(0)}`}
            sub="Estimated route cost"
          />
        </div>

        {route.intact_set && !route.consolidated_set && (
          <div className="drawer-set-note">
            <strong>Intact set.</strong> Both trailers stay on one delivery load
            handled by one delivery driver. No Butte split-to-singles saving or
            break/reconnect charge is assumed. HOS, equipment and relay staffing
            checks still apply.
          </div>
        )}

        {route.consolidated_set && route.break_yard === 'Sundries' && (
          <div className="drawer-set-note">
            <strong>Doubles set.</strong> This load runs as a set of doubles on
            the line-haul to Sundries. The same receiving driver delivers the
            two trailers sequentially, returning to Sundries between tours.
            The complete driver cycle must be validated before release.
            Cost math shows the selected rate model;
            unconfirmed yard-activity durations are not included.
          </div>
        )}

        {route.consolidated_set && route.break_yard !== 'Sundries' && (
          <div className="note" role="alert">
            This saved set plan assumes an outdated yard split. Re-optimize under
            the confirmed policy: Butte loads stay intact, and exchange points
            are not delivery bases.
          </div>
        )}

        {route.linehaul_partner_route_id && (
          <div className="note" role="alert">
            This saved paired-load plan assumes separate deliveries after a yard break.
            Re-optimize: Butte loads stay together, and one Boise receiving driver
            performs both trailer tours with a shared driver clock.
          </div>
        )}

        {(route.relay_applied || route.relay_recommended) && (
          <div className={`drawer-relay-note ${route.relay_capacity_assumed ? 'is-assumed' : route.relay_artifacts_ready ? 'is-covered' : 'needs-turn'}`}>
            {route.relay_yard === 'Butte' && (
              <p>Three-driver cycle: SLC–Idaho Falls–SLC; Butte–Idaho Falls–Butte;
                then Butte–stores–Butte with the intact delivery load.</p>
            )}
            {route.relay_yard === 'Sundries' && (
              <p>Two-driver cycle: SLC–Bliss–SLC; the Sundries driver collects the load,
                returns to the yard, and delivers both trailers sequentially with
                a yard return between tours. Stores 4139, 22940, 130 and 165 are delivered on
                the way, once with both trailers: 4139 and 22940 by the SLC driver before Bliss,
                130 and 165 by the Sundries driver between Bliss and the yard.</p>
            )}
            <strong>{route.relay_artifacts_ready ? 'Relay execution ready.' : route.relay_capacity_assumed ? 'Relay planned.' : route.relay_applied ? 'Relay execution blocked.' : 'Relay turn required.'}</strong>{' '}
            {route.relay_artifacts_ready
              ? `${route.relay_driver_count ?? 0} driver legs are materialized through ${route.relay_yard ?? 'the relay yard'}; the longest leg is ${(route.relay_max_leg_drive_hours ?? 0).toFixed(1)}h and plan cost/miles include the relay execution.`
              : route.relay_capacity_assumed
              ? `The plan assumes an available turn on the ${route.relay_lane ?? 'configured'} lane, based at ${route.relay_yard ?? 'the relay yard'}. Confirm or reduce yard capacity in Daily staffing.`
              : route.relay_applied
                ? route.relay_block_message
                  ?? `Staffing covers the ${route.relay_lane ?? 'configured'} turn through ${route.relay_yard ?? 'the relay yard'}, but its generated execution still fails release checks.`
              : `This route exceeds the solo-driver limit on the ${route.relay_lane ?? 'configured'} lane. Add an available turn in Daily staffing for the ${route.relay_yard ?? 'relay'} yard, or re-cluster the route before dispatch.`}
          </div>
        )}

        {agentPanel && (
          <section className="drawer-agent-panel" aria-label="Route copilot panel">
            {agentPanel}
          </section>
        )}

        {route.cost_breakdown && (
          <section className="drawer-cost" data-demo="route-cost" aria-labelledby="route-cost-math-title">
            <div className="drawer-cost-head">
              <h4 id="route-cost-math-title" className="drawer-cost-title" aria-level={3}>Cost math</h4>
              <span className="drawer-cost-sum">
                {route.cost_breakdown.total.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })}
              </span>
            </div>
            <div className="drawer-cost-body">
              <table className="drawer-cost-table">
                <tbody>
                  {route.cost_breakdown.lines.map((ln, i) => (
                    <tr key={i}>
                      <td className="dc-label">{ln.label}</td>
                      <td className="dc-detail">{ln.detail}</td>
                      <td className="dc-amt">{ln.amount.toLocaleString('en-US', { style: 'currency', currency: 'USD' })}</td>
                    </tr>
                  ))}
                  <tr className="dc-total-row">
                    <td className="dc-label">Total</td>
                    <td className="dc-detail" />
                    <td className="dc-amt">{route.cost_breakdown.total.toLocaleString('en-US', { style: 'currency', currency: 'USD' })}</td>
                  </tr>
                </tbody>
              </table>
              {route.cost_breakdown.vs_singles_usd != null && (
                <div className="drawer-cost-vs">
                  As two separate singles this freight would cost{' '}
                  <strong>{route.cost_breakdown.vs_singles_usd.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })}</strong>.
                  Running it as one set saves{' '}
                  <strong>{(route.cost_breakdown.saved_vs_singles_usd ?? 0).toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })}</strong>.
                </div>
              )}
              {route.layover_decision && (
                <div className="drawer-cost-vs" data-testid="layover-decision">
                  <strong>Layover check.</strong> {route.layover_decision}
                </div>
              )}
              {route.butte_shift_decision && (
                <div className="drawer-cost-vs" data-testid="butte-shift-decision">
                  <strong>Butte shift check.</strong> {route.butte_shift_decision}
                </div>
              )}
              {route.corridor_decision && (
                <div className="drawer-cost-vs" data-testid="corridor-decision">
                  <strong>Montana corridor check.</strong> {route.corridor_decision}
                </div>
              )}
              {route.frozen_last_decision && (
                <div className="drawer-cost-vs" data-testid="frozen-last-decision">
                  <strong>Frozen last-stop check.</strong> {route.frozen_last_decision}
                </div>
              )}
            </div>
          </section>
        )}

        {fixFeedback && (
          <div
            className={`drawer-fix-feedback is-${fixFeedback.tone}`}
            role={fixFeedback.tone === 'error' ? 'alert' : 'status'}
          >
            {fixFeedback.text}
          </div>
        )}

        {(reviewViolations.length > 0 || warnings.length > 0 || planningNotes.length > 0) && (
          <div className="drawer-findings" data-demo="route-findings">
            <div className="drawer-findings-head">
              <div>
                <span className="drawer-findings-eyebrow">Route review</span>
                <h4 aria-level={3}>What needs attention</h4>
              </div>
              <div className="drawer-findings-counts" aria-label="Route finding counts">
                {reviewViolations.length > 0 && <span className="is-violation">{reviewViolations.length} action{reviewViolations.length === 1 ? '' : 's'}</span>}
                {warnings.length > 0 && <span className="is-warning">{warnings.length} warning{warnings.length === 1 ? '' : 's'}</span>}
                {planningNotes.length > 0 && <span className="is-info">{planningNotes.length} planning note{planningNotes.length === 1 ? '' : 's'}</span>}
              </div>
            </div>
            <div className="drawer-findings-list">
              {reviewViolations.map((item, index) => (
                <DrawerFinding
                  key={`v${index}`}
                  item={item}
                  relatedCodes={item.code === hosAction?.code
                    ? groupedHosCodes
                    : []}
                  action={violationFixes[index]}
                  actionBusy={violationFixes[index] != null && fixBusy === fixKey(violationFixes[index]!)}
                  actionsDisabled={fixBusy != null || busy}
                  onApplyFix={applyFix}
                  onAcceptFinding={onAcceptFinding}
                  onClearFinding={onClearFinding}
                />
              ))}
              {warnings.map((item, index) => (
                <DrawerFinding key={`w${index}`} item={item} />
              ))}
              {planningNotes.map((item, index) => (
                <DrawerFinding key={`i${index}`} item={item} />
              ))}
            </div>
          </div>
        )}

        {(route.trailer_loads?.length ?? 0) === 2 && (
          <TrailerLoads loads={route.trailer_loads!} trailerConfig={route.trailer_config} />
        )}

        <div className="drawer-section">
          <h4 aria-level={3}>
            Trip <span className="drawer-hint">Drag a stop onto another route in the table to move it.</span>
          </h4>
          <ol className="drawer-stops">
            <li className="drawer-stop drawer-stop-dc">
              <span className="drawer-seq">DC</span>
              <span className="drawer-stop-body">
                <strong>{depot?.location_code ?? 'DC'}</strong> · {depot?.location_name ?? 'Origin not recorded in this saved plan'}
              </span>
            </li>
            {route.stops.map((s, idx) => (
              <li
                key={s.location_code}
                className={`drawer-stop${selectedStopCode === s.location_code ? ' drawer-stop-selected' : ''}`}
                data-demo="route-stop"
                data-demo-key={s.location_code}
                draggable={!!onMoveStop && !busy}
                onClick={() => {
                  if (!onSelectStop) return;
                  // Click toggles the focus pin so a second click clears it.
                  onSelectStop(selectedStopCode === s.location_code ? undefined : s.location_code);
                }}
                onDragStart={(e) => {
                  if (!onMoveStop) return;
                  e.dataTransfer.setData('application/x-stop-code', s.location_code);
                  e.dataTransfer.setData('application/x-route-id', route.route_id);
                  e.dataTransfer.setData('application/x-temp-group', route.temperature_group);
                  e.dataTransfer.effectAllowed = 'move';
                }}
                title={onMoveStop ? 'Click to focus the chat on this stop. Drag onto another route in the table — or use the move dropdown below.' : 'Click to focus the chat on this stop.'}
              >
                <span className="drawer-seq">{s.sequence}</span>
                <span className="drawer-stop-body">
                  <div className="drawer-stop-head">
                    <strong>{s.location_code}</strong>
                    {(() => {
                      const acme = isAcmeMode();
                      const brand = getStoreBrand({ location_code: s.location_code, location_name: s.location_name }, acme);
                      return brand ? (
                        <span
                          className={`stop-brand-logo stop-brand-logo-${brand}`}
                          role="img"
                          aria-label={BRAND_LABEL[brand]}
                          title={BRAND_LABEL[brand]}
                        >
                          <img src={BRAND_LOGO_URL[brand]} alt={BRAND_LABEL[brand]} />
                        </span>
                      ) : null;
                    })()}
                    <span className="drawer-stop-name">{scrubLocationName(s.location_code, s.location_name)}</span>
                    <span className={`drawer-stop-status ${s.on_time ? 'ok' : 'late'}`}>
                      {s.on_time
                        ? `On time${s.window_margin_minutes != null ? ` · +${s.window_margin_minutes.toFixed(0)} min` : ''}`
                        : `Late${s.window_margin_minutes != null ? ` · ${Math.abs(s.window_margin_minutes).toFixed(0)} min` : ''}`}
                    </span>
                  </div>
                  <div className="drawer-stop-meta">
                    Arr {minutesToClock(s.arrival_minutes_from_start)} →
                    Dep {minutesToClock(s.departure_minutes_from_start)} ·{' '}
                    {s.window_close_minutes != null && <>Window closes {minutesToClock(s.window_close_minutes)} · </>}
                    {s.weight_delivered_lbs.toLocaleString(undefined, { maximumFractionDigits: 0 })} lb ·{' '}
                    {s.cube_delivered.toLocaleString(undefined, { maximumFractionDigits: 0 })} ft³
                  </div>
                  {s.orders && s.orders.length > 0 && (
                    <details className="drawer-stop-orders">
                      <summary>{s.orders.length} order line{s.orders.length === 1 ? '' : 's'}</summary>
                      <table className="drawer-orders-table">
                        <thead>
                          <tr>
                            <th>Order</th>
                            <th>Commodity</th>
                            <th>Weight</th>
                            <th>Cube</th>
                            <th>Cases</th>
                          </tr>
                        </thead>
                        <tbody>
                          {s.orders.map((o: StopOrderLine) => (
                            <tr key={o.order_id}>
                              <td><code>{o.order_id}</code></td>
                              <td>{o.commodity_group}</td>
                              <td>{o.weight_lbs.toLocaleString(undefined, { maximumFractionDigits: 0 })} lb</td>
                              <td>{o.cube.toLocaleString(undefined, { maximumFractionDigits: 1 })}</td>
                              <td>{o.cases}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </details>
                  )}
                  {onMoveStop && route.stops.length > 1 && (
                    <div className="drawer-reorder-row" aria-label={`Reorder stop ${s.location_code}`}>
                      <button
                        type="button"
                        className="drawer-reorder-btn"
                        disabled={busy || sameRouteReorderBlocked || idx === 0}
                        title={idx === 0 ? 'Already first stop' : reorderDisabledTitle || (reorderTitle ? `Move stop up. ${reorderTitle}` : 'Move stop up')}
                        onClick={() => onMoveStop({
                          stopLocationCode: s.location_code,
                          toRouteId: route.route_id,
                          targetIndex: idx - 1,
                        })}
                      >
                        Move up
                      </button>
                      <button
                        type="button"
                        className="drawer-reorder-btn"
                        disabled={busy || sameRouteReorderBlocked || idx === route.stops.length - 1}
                        title={idx === route.stops.length - 1 ? 'Already last stop' : reorderDisabledTitle || (reorderTitle ? `Move stop down. ${reorderTitle}` : 'Move stop down')}
                        onClick={() => onMoveStop({
                          stopLocationCode: s.location_code,
                          toRouteId: route.route_id,
                          targetIndex: idx + 1,
                        })}
                      >
                        Move down
                      </button>
                    </div>
                  )}
                  {onMoveStop && (
                    <MoveSelect
                      busy={busy}
                      stop={s}
                      sourceRoute={route}
                      trailerOptions={trailerOptions}
                      targets={moveTargets}
                      onMove={onMoveStop}
                    />
                  )}
                </span>
              </li>
            ))}
            <li className="drawer-stop drawer-stop-dc">
              <span className="drawer-seq">DC</span>
              <span className="drawer-stop-body">
                <strong>{depot?.location_code ?? 'DC'}</strong> · Return to depot
              </span>
            </li>
          </ol>
        </div>
          </div>
        </div>
    </div>
  );
}

function DrawerFinding({
  item,
  relatedCodes = [],
  action,
  actionBusy = false,
  actionsDisabled = false,
  onApplyFix,
  onAcceptFinding,
  onClearFinding,
}: {
  item: ExceptionItem;
  relatedCodes?: string[];
  action?: RouteFixAction;
  actionBusy?: boolean;
  actionsDisabled?: boolean;
  onApplyFix?: (action: RouteFixAction) => void;
  onAcceptFinding?: (item: ExceptionItem, reason: string) => Promise<void>;
  onClearFinding?: (item: ExceptionItem) => Promise<void>;
}) {
  const isViolation = item.severity === 'VIOLATION';
  const isWarning = item.severity === 'WARNING';
  const Icon = isViolation ? CircleAlert : isWarning ? TriangleAlert : Info;
  const auditCodes = [item.code, ...relatedCodes];
  const waivable = isViolation && canAcceptFinding(item);
  const isCubeOver = item.code === 'CUBE_OVER_CAPACITY';
  const [acceptOpen, setAcceptOpen] = useState(false);
  const [reason, setReason] = useState(
    isCubeOver ? 'Warehouse approved: product mix & stackability fit trailer' : '',
  );
  const [ackBusy, setAckBusy] = useState(false);

  return (
    <article className={`drawer-finding ${isViolation ? (item.acknowledged ? 'drawer-finding-ack' : 'drawer-finding-v') : isWarning ? 'drawer-finding-w' : 'drawer-finding-i'}`}>
      <span className="drawer-finding-icon" aria-hidden>
        {item.acknowledged ? <CheckCircle2 size={16} strokeWidth={2.2} /> : <Icon size={16} strokeWidth={2.2} />}
      </span>
      <div className="drawer-finding-copy">
        <div className="drawer-finding-topline">
          <strong>{exceptionLabel(item.code)}</strong>
          <code title={auditCodes.join(' · ')}>
            {relatedCodes.length > 0 ? `${auditCodes.length} HOS checks` : item.code}
          </code>
        </div>
        <p>{exceptionMessage(item)}</p>
        {item.code === 'WEIGHT_OVER_CAPACITY' && !item.acknowledged && (
          <p className="drawer-finding-legal-note">
            Note: weight caps reflect legal axle / bridge limits rather than planning cube.
          </p>
        )}
        {item.acknowledged && (
          <div className="drawer-ack-banner">
            <span><strong>Accepted:</strong> {item.acknowledged_reason || 'Approved by router'}</span>
            {onClearFinding && (
              <button
                type="button"
                className="drawer-ack-clear"
                disabled={ackBusy || actionsDisabled}
                onClick={async () => {
                  setAckBusy(true);
                  try {
                    await onClearFinding(item);
                  } finally {
                    setAckBusy(false);
                  }
                }}
              >
                Clear
              </button>
            )}
          </div>
        )}
        <div className="drawer-finding-actions">
          {action && onApplyFix && (
            <button
              type="button"
              className="drawer-fix-btn"
              disabled={actionsDisabled}
              onClick={() => onApplyFix(action)}
            >
              {actionBusy ? (
                <LoaderCircle className="drawer-fix-spinner" size={14} aria-hidden />
              ) : action.kind === 'add_relay_capacity' ? (
                <RadioTower size={14} aria-hidden />
              ) : action.kind === 'replan_without_trailer' ? (
                <RefreshCw size={14} aria-hidden />
              ) : (
                <ArrowUpToLine size={14} aria-hidden />
              )}
              {actionBusy
                ? 'Applying fix...'
                : action.kind === 'add_relay_capacity'
                  ? `Cover ${action.relayLane} with relay turns`
                  : action.kind === 'replan_without_trailer'
                    ? `Replan without ${action.trailerConfig}`
                    : `Replan with ${action.locationCode} first`}
            </button>
          )}
          {waivable && !item.acknowledged && onAcceptFinding && !acceptOpen && (
            <button
              type="button"
              className="drawer-fix-btn drawer-accept-trigger"
              disabled={actionsDisabled || ackBusy}
              onClick={() => setAcceptOpen(true)}
            >
              <CheckCircle2 size={14} aria-hidden />
              {isCubeOver ? 'Accept (warehouse approved)…' : 'Accept with reason…'}
            </button>
          )}
        </div>
        {waivable && !item.acknowledged && onAcceptFinding && acceptOpen && (
          <div className="drawer-ack-form">
            {isCubeOver && (
              <div className="drawer-ack-presets">
                {[
                  'Warehouse approved: product mix & stackability fit trailer',
                  'Warehouse approved: consolidate overhang to avoid leave-off',
                ].map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className={`drawer-ack-chip${reason === preset ? ' is-active' : ''}`}
                    onClick={() => setReason(preset)}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            )}
            <div className="drawer-ack-row">
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Reason for accepting this finding..."
                aria-label={`Reason for accepting ${item.code}`}
              />
              <button
                type="button"
                className="drawer-overcube-btn is-primary"
                disabled={ackBusy || !reason.trim()}
                onClick={async () => {
                  setAckBusy(true);
                  try {
                    await onAcceptFinding(item, reason.trim());
                    setAcceptOpen(false);
                  } finally {
                    setAckBusy(false);
                  }
                }}
              >
                {ackBusy ? 'Saving…' : 'Confirm accept'}
              </button>
              <button
                type="button"
                className="drawer-overcube-btn"
                disabled={ackBusy}
                onClick={() => setAcceptOpen(false)}
              >
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>
    </article>
  );
}

function Kpi({
  label,
  value,
  sub,
  severity,
}: { label: string; value: string; sub?: string; severity?: 'ok' | 'late' }) {
  return (
    <div className={`drawer-kpi ${severity ? `drawer-kpi-${severity}` : ''}`}>
      <span className="drawer-kpi-label">{label}</span>
      <span className="drawer-kpi-value">{value}</span>
      {sub && <span className="drawer-kpi-sub">{sub}</span>}
    </div>
  );
}

function MoveSelect({
  busy,
  stop,
  sourceRoute,
  trailerOptions,
  targets,
  onMove,
}: {
  busy: boolean;
  stop: RouteStop;
  sourceRoute: Route;
  trailerOptions: string[];
  targets: Route[];
  onMove: (args: StopMoveArgs) => void;
}) {
  const stopCode = stop.location_code;
  const lines = stop.orders ?? [];
  const canMoveWholeToNew = sourceRoute.stops.length > 1;
  const [pendingTargetId, setPendingTargetId] = useState<string>('');
  const [newTrailer, setNewTrailer] = useState<string>(trailerOptions[0] ?? "53'");
  const [overCubeReason, setOverCubeReason] = useState('Warehouse approved: product mix & stackability fit trailer');

  const explicitPallets = lines.reduce((sum, l) => sum + (l.pallets ?? 0), 0);
  const totalPallets = explicitPallets > 0
    ? Math.round(explicitPallets * 10) / 10
    : Math.max(0.5, Math.round((stop.cube_delivered / 70) * 10) / 10);

  const [splitOpen, setSplitOpen] = useState(false);
  const [splitMode, setSplitMode] = useState<'cube' | 'pallets'>(explicitPallets > 0 ? 'pallets' : 'cube');
  const [splitCubeInput, setSplitCubeInput] = useState<string>(() => String(Math.max(10, Math.round(stop.cube_delivered / 2))));
  const [splitPalletsInput, setSplitPalletsInput] = useState<string>(() => String(Math.max(1, Math.round(totalPallets / 2))));
  const [splitTarget, setSplitTarget] = useState<string>('__new__');
  const [splitApproveOver, setSplitApproveOver] = useState(true);

  useEffect(() => {
    setPendingTargetId('');
    setSplitOpen(false);
    setSplitMode(explicitPallets > 0 ? 'pallets' : 'cube');
    setSplitCubeInput(String(Math.max(10, Math.round(stop.cube_delivered / 2))));
    setSplitPalletsInput(String(Math.max(1, Math.round(totalPallets / 2))));
    setSplitTarget(targets[0]?.route_id ?? '__new__');
  // Reset per-stop controls when stop or route changes.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stopCode, sourceRoute.route_id, stop.cube_delivered]);

  const movingPallets = Math.min(totalPallets, Math.max(0, Number(splitPalletsInput) || 0));
  const movingCube = splitMode === 'pallets'
    ? (totalPallets > 0 ? stop.cube_delivered * (movingPallets / totalPallets) : 0)
    : Math.min(stop.cube_delivered, Math.max(0, Number(splitCubeInput) || 0));
  const movingWeight = stop.cube_delivered > 0
    ? stop.weight_delivered_lbs * (movingCube / stop.cube_delivered)
    : 0;
  const splitTargetRoute = splitTarget !== '__new__' ? targets.find((t) => t.route_id === splitTarget) : undefined;
  const splitOverCube = splitTargetRoute != null && (splitTargetRoute.total_cube + movingCube > splitTargetRoute.cube_capacity + 0.5);

  const pendingTarget = pendingTargetId && pendingTargetId !== '__new__'
    ? targets.find((t) => t.route_id === pendingTargetId)
    : undefined;

  return (
    <div className="drawer-stop-edit-stack">
      <div className="drawer-move-row" data-demo="move-select" data-demo-key={stopCode}>
        <label className="drawer-move-label" htmlFor={`move-${stopCode}`}>
          Move to:
        </label>
        <select
          id={`move-${stopCode}`}
          className="drawer-move-select"
          value={pendingTargetId}
          disabled={busy}
          onChange={(e) => {
            const v = e.target.value;
            if (!v) {
              setPendingTargetId('');
              return;
            }
            if (v === '__new__') {
              setPendingTargetId('__new__');
              return;
            }
            const dest = targets.find((r) => r.route_id === v);
            if (dest && dest.total_cube + stop.cube_delivered > dest.cube_capacity + 0.5) {
              setPendingTargetId(v);
              return;
            }
            setPendingTargetId('');
            onMove({ stopLocationCode: stopCode, toRouteId: v });
          }}
        >
          <option value="">— choose a route —</option>
          {canMoveWholeToNew && (
            <option value="__new__">+ New route (spin off onto its own truck)…</option>
          )}
          {targets.map((r) => {
            const projCube = r.total_cube + stop.cube_delivered;
            const projPct = r.cube_capacity > 0 ? Math.round((projCube / r.cube_capacity) * 100) : 0;
            const over = projCube > r.cube_capacity + 0.5;
            const merges = r.stops.some((st) => st.location_code === stopCode);
            return (
              <option key={r.route_id} value={r.route_id}>
                {routeDisplayId(r.route_id, r.temperature_group)} ({r.trailer_config} · {(r.cube_utilization * 100).toFixed(0)}% → {projPct}% cube{over ? ' OVER' : ''}{merges ? ' · merges split' : ''})
              </option>
            );
          })}
        </select>
        {stop.cube_delivered > 1 && (
          <button
            type="button"
            className={`drawer-split-btn${splitOpen ? ' is-open' : ''}`}
            disabled={busy}
            onClick={() => setSplitOpen((prev) => !prev)}
            title="Move only part of this stop (selected orders or a cube/pallet slice) to another route"
          >
            <Scissors size={12} aria-hidden />
            {splitOpen ? 'Close split' : 'Split / move part…'}
          </button>
        )}
      </div>

      {pendingTargetId === '__new__' && (
        <div className="drawer-overcube-prompt" role="region" aria-label={`Create new route for ${stopCode}`}>
          <div className="drawer-overcube-btns">
            <label className="drawer-manual-field">
              <span>New route trailer:</span>
              <select
                className="drawer-move-select"
                value={newTrailer}
                onChange={(e) => setNewTrailer(e.target.value)}
              >
                {trailerOptions.map((cfg) => (
                  <option key={cfg} value={cfg}>{cfg}</option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="drawer-overcube-btn is-primary"
              disabled={busy}
              onClick={() => {
                setPendingTargetId('');
                onMove({ stopLocationCode: stopCode, toRouteId: '__new__', newTrailerConfig: newTrailer });
              }}
            >
              Create {newTrailer} route
            </button>
            <button type="button" className="drawer-overcube-btn" onClick={() => setPendingTargetId('')}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {pendingTarget && (
        <div className="drawer-overcube-prompt" role="region" aria-label={`Over-cube confirmation for ${stopCode}`}>
          <p>
            <strong>
              +{Math.round(pendingTarget.total_cube + stop.cube_delivered - pendingTarget.cube_capacity).toLocaleString()} ft³ over {pendingTarget.trailer_config} cap
            </strong>{' '}
            ({Math.round(pendingTarget.total_cube + stop.cube_delivered).toLocaleString()} / {Math.round(pendingTarget.cube_capacity).toLocaleString()} ft³).
          </p>
          <input
            type="text"
            className="drawer-overcube-input"
            value={overCubeReason}
            onChange={(e) => setOverCubeReason(e.target.value)}
            placeholder="Warehouse approval reason..."
            aria-label="Warehouse approval reason"
          />
          <div className="drawer-overcube-btns">
            <button
              type="button"
              className="drawer-overcube-btn is-primary"
              disabled={busy || !overCubeReason.trim()}
              onClick={() => {
                const dest = pendingTarget.route_id;
                setPendingTargetId('');
                onMove({
                  stopLocationCode: stopCode,
                  toRouteId: dest,
                  acknowledgeOverCubeReason: overCubeReason.trim(),
                });
              }}
            >
              Move + approve with warehouse
            </button>
            <button
              type="button"
              className="drawer-overcube-btn"
              disabled={busy}
              onClick={() => {
                const dest = pendingTarget.route_id;
                setPendingTargetId('');
                onMove({ stopLocationCode: stopCode, toRouteId: dest });
              }}
            >
              Move (leave flagged)
            </button>
            <button type="button" className="drawer-overcube-btn" onClick={() => setPendingTargetId('')}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {splitOpen && (
        <div className="drawer-split-panel" role="region" aria-label={`Move portion of stop ${stopCode}`}>
          <div className="drawer-split-modes">
            <button
              type="button"
              className={splitMode === 'pallets' ? 'is-active' : undefined}
              onClick={() => setSplitMode('pallets')}
            >
              Split by pallets ({totalPallets} {explicitPallets > 0 ? 'pal' : 'est. pal'})
            </button>
            <button
              type="button"
              className={splitMode === 'cube' ? 'is-active' : undefined}
              onClick={() => setSplitMode('cube')}
            >
              Split by cube
            </button>
          </div>

          {splitMode === 'pallets' ? (
            <div className="drawer-split-cube-row">
              <label>
                <span>Pallets to move:</span>
                <input
                  type="number"
                  min={0.5}
                  max={Math.max(0.5, Math.round((totalPallets - 0.5) * 10) / 10)}
                  step={1}
                  value={splitPalletsInput}
                  onChange={(e) => setSplitPalletsInput(e.target.value)}
                  aria-label={`Pallets to move from ${stopCode}`}
                />
              </label>
              <div className="drawer-split-presets">
                {[0.25, 0.5, 0.75].map((pct) => (
                  <button
                    key={pct}
                    type="button"
                    onClick={() => setSplitPalletsInput(String(Math.max(0.5, Math.round(totalPallets * pct * 2) / 2)))}
                  >
                    {Math.round(pct * 100)}%
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="drawer-split-cube-row">
              <label>
                <span>Cube to move:</span>
                <input
                  type="number"
                  min={1}
                  max={Math.max(1, Math.floor(stop.cube_delivered - 1))}
                  step={10}
                  value={splitCubeInput}
                  onChange={(e) => setSplitCubeInput(e.target.value)}
                  aria-label={`Cube to move from ${stopCode}`}
                />
              </label>
              <div className="drawer-split-presets">
                {[0.25, 0.5, 0.75].map((pct) => (
                  <button
                    key={pct}
                    type="button"
                    onClick={() => setSplitCubeInput(String(Math.max(1, Math.round(stop.cube_delivered * pct))))}
                  >
                    {Math.round(pct * 100)}%
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="drawer-split-summary">
            Moving <strong>{Math.round(movingCube).toLocaleString()} ft³</strong> ({Math.round(movingWeight).toLocaleString()} lb) ·
            Keeping <strong>{Math.max(0, Math.round(stop.cube_delivered - movingCube)).toLocaleString()} ft³</strong> on this route
          </div>

          <div className="drawer-split-dest">
            <label className="drawer-manual-field">
              <span>Send slice to:</span>
              <select
                className="drawer-move-select"
                value={splitTarget}
                onChange={(e) => setSplitTarget(e.target.value)}
              >
                <option value="__new__">+ New route ({newTrailer})</option>
                {targets.map((r) => {
                  const proj = r.total_cube + movingCube;
                  const pct = r.cube_capacity > 0 ? Math.round((proj / r.cube_capacity) * 100) : 0;
                  return (
                    <option key={r.route_id} value={r.route_id}>
                      {routeDisplayId(r.route_id, r.temperature_group)} ({r.trailer_config}) → {Math.round(proj).toLocaleString()}/{Math.round(r.cube_capacity).toLocaleString()} ft³ ({pct}%)
                    </option>
                  );
                })}
              </select>
            </label>
            {splitTarget === '__new__' && (
              <select
                className="drawer-move-select"
                value={newTrailer}
                onChange={(e) => setNewTrailer(e.target.value)}
                aria-label="Trailer for new route"
              >
                {trailerOptions.map((cfg) => (
                  <option key={cfg} value={cfg}>{cfg}</option>
                ))}
              </select>
            )}
          </div>

          {splitOverCube && splitTargetRoute && (
            <div className="drawer-split-overcube">
              <label className="drawer-split-approve-check">
                <input
                  type="checkbox"
                  checked={splitApproveOver}
                  onChange={(e) => setSplitApproveOver(e.target.checked)}
                />
                <span>
                  Approve +{Math.round(splitTargetRoute.total_cube + movingCube - splitTargetRoute.cube_capacity)} ft³ over-cube with warehouse
                </span>
              </label>
              {splitApproveOver && (
                <input
                  type="text"
                  className="drawer-overcube-input"
                  value={overCubeReason}
                  onChange={(e) => setOverCubeReason(e.target.value)}
                  placeholder="Warehouse approval reason..."
                />
              )}
            </div>
          )}

          <div className="drawer-overcube-btns">
            <button
              type="button"
              className="drawer-overcube-btn is-primary"
              disabled={
                busy
                || movingCube <= 0
                || (splitMode === 'pallets' && movingPallets <= 0)
                || (splitOverCube && splitApproveOver && !overCubeReason.trim())
              }
              onClick={() => {
                setSplitOpen(false);
                onMove({
                  stopLocationCode: stopCode,
                  toRouteId: splitTarget,
                  newTrailerConfig: splitTarget === '__new__' ? newTrailer : undefined,
                  splitPallets: splitMode === 'pallets' ? movingPallets : undefined,
                  splitCube: splitMode === 'cube' ? movingCube : undefined,
                  acknowledgeOverCubeReason: splitOverCube && splitApproveOver ? overCubeReason.trim() : undefined,
                });
              }}
            >
              Move portion
            </button>
            <button type="button" className="drawer-overcube-btn" onClick={() => setSplitOpen(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function minutesToClock(m: number): string {
  if (!Number.isFinite(m) || m < 0) return '—';
  const total = Math.round(m);
  const dayOffset = Math.floor(total / 1440);
  const hh = Math.floor(total / 60) % 24;
  const mm = total % 60;
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}${dayOffset > 0 ? ` (+${dayOffset})` : ''}`;
}
