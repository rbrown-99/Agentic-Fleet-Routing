import { useMemo, useState } from 'react';
import { PlusCircle, RotateCcw, Undo2 } from 'lucide-react';
import type { EngineSolveSummary, Route, ExceptionItem, TrailerBody } from '../types';
import { canMoveBetweenRoutes, routeDisplayId, routeNumberLabel, temperatureBlockLabel } from '../utils/routeLabels';

const RELAY_REMEDIED_CODES = new Set([
  'DRIVER_HOURS_EXCEEDED',
  'ON_DUTY_WINDOW_EXCEEDED',
  'LAYOVER_REQUIRED',
  'HOS_RECLUSTER_REQUIRED',
  'LAYOVER_SUGGESTED',
  'LAYOVER_AFTER_DELIVERY',
]);

interface Props {
  routes: Route[];
  commodityMixingPolicy?: 'open' | 'bulkhead';
  exceptions?: ExceptionItem[];
  /** route_ids currently marked as paired-driver / team / sleeper-cab. */
  pairedRouteIds?: string[];
  /**
   * Called when the user toggles a single route's paired-driver state or
   * clicks "Convert all candidates". If omitted, the UI degrades to read-only
   * pills (e.g. when no sessionId is available yet).
   */
  onTogglePaired?: (args: { routeIds: string[]; mode: 'add' | 'remove' | 'replace' }) => void;
  /** Disable interactive controls while a paired-driver update is in flight. */
  pairedBusy?: boolean;
  /** Currently selected route (highlights row, drives map fade + drawer). */
  selectedRouteId?: string;
  /** Click a row to select / deselect (or open the drill-down drawer). */
  onSelectRoute?: (routeId: string) => void;
  /** Optional drop handler for cross-route drag-and-drop. When the user
   * drops a stop dragged from another route onto this row, this fires
   * with the dragged payload. The table accepts drops on any non-source
   * row whose temperature_group matches the source.
   */
  onDropStop?: (args: { stopLocationCode: string; fromRouteId: string; toRouteId: string }) => void;
  /** Backend origin code shown at the start/end of the Sequence column. */
  depotCode?: string;
  /** Engine-solve baseline and undo/reset state for manual router edits. */
  engineSolve?: EngineSolveSummary | null;
  editBusy?: boolean;
  onUndoEdit?: () => void;
  onResetEdits?: () => void;
}

/** Acme's real route-board uses an `R` prefix on the trailer column
 *  for reefer trailers (so a 53' reefer reads "R53"). Combo / doubles get
 *  the same `R` prefix when the temp group needs cold chain (e.g.
 *  "R40+40" for a frozen-pair LCV). Strict ambient routes stay un-prefixed.
 *  Cold-chain detection covers both pure cold groups and the synthetic
 *  combo groups produced by `combine_compatible_demands`. */
function trailerLabel(trailer: string, temp: string, body?: TrailerBody | null): string {
  // An assigned body (Denver dry vans, reefers, multi-temp) overrides the
  // temperature heuristic: a Grocery load can still ride a reefer.
  const isReefer = body
    ? body !== 'dry'
    : temp === 'COOLER_34_38F'
      || temp === 'FREEZER_0F'
      || temp.startsWith('COMBO_');
  if (!isReefer) return trailer;
  // Don't double-prefix if the customer's own naming already starts with R.
  if (/^r\d/i.test(trailer)) return trailer;
  return `R${trailer}`;
}

const TRAILER_BODY_LABELS: Record<TrailerBody, string> = {
  dry: 'Dry van',
  reefer: 'Reefer',
  multi_temp: 'Multi-temp',
};

/** Short label for the right-hand temp column: maps the verbose internal
 *  literal (COOLER_34_38F) to the dispatcher-friendly block name
 *  (FRESH/FROZEN/GROCERY) the route board on Aaron's screenshot uses. */
/** Bar fill color for the weight/cube capacity cells (matches the
 *  red/orange/green bars on the dispatcher screenshot). */
function utilFillColor(pct: number): string {
  if (pct >= 1.0) return 'var(--util-bar-red, #FCA5A5)';
  if (pct >= 0.85) return 'var(--util-bar-amber, #FDBA74)';
  return 'var(--util-bar-green, #86EFAC)';
}

export default function RouteSummaryTable({
  routes,
  commodityMixingPolicy = 'bulkhead',
  exceptions = [],
  pairedRouteIds = [],
  onTogglePaired,
  pairedBusy = false,
  selectedRouteId,
  onSelectRoute,
  onDropStop,
  depotCode = 'DC',
  engineSolve,
  editBusy = false,
  onUndoEdit,
  onResetEdits,
}: Props) {
  const [filter, setFilter] = useState<'all' | 'action' | 'on_time'>('all');
  const [query, setQuery] = useState('');
  const [newRouteDropHover, setNewRouteDropHover] = useState(false);
  const pairedSet = new Set(pairedRouteIds);

  // Build per-route flag set so we can show window / HOS findings inline.
  const flagsByRoute: Record<string, {
    atRisk: boolean; hosAction: boolean; hosMargin: boolean; reclusterRequired: boolean;
    offInterstate: boolean; lowUtil: boolean;
    violationCount: number; unresolvedViolationCount: number; warningCount: number;
  }> = {};
  const relayAppliedSet = new Set(routes.filter((r) => r.relay_applied).map((r) => r.route_id));
  for (const r of routes) {
    flagsByRoute[r.route_id] = {
      atRisk: false, hosAction: false, hosMargin: false, reclusterRequired: false,
      offInterstate: false, lowUtil: false,
      violationCount: 0, unresolvedViolationCount: 0, warningCount: 0,
    };
  }
  for (const e of exceptions) {
    if (!e.route_id || !flagsByRoute[e.route_id]) continue;
    if (e.severity === 'VIOLATION') {
      flagsByRoute[e.route_id].violationCount += 1;
      const remediedByRelay = relayAppliedSet.has(e.route_id) && RELAY_REMEDIED_CODES.has(e.code);
      if (!remediedByRelay) flagsByRoute[e.route_id].unresolvedViolationCount += 1;
    }
    if (e.severity === 'WARNING') flagsByRoute[e.route_id].warningCount += 1;
    if (e.code === 'WINDOW_AT_RISK' || e.code === 'DELIVERY_LATE') flagsByRoute[e.route_id].atRisk = true;
    if (
      e.code === 'LAYOVER_REQUIRED'
      || e.code === 'HOS_RECLUSTER_REQUIRED'
      || e.code === 'DRIVER_HOURS_EXCEEDED'
      || e.code === 'ON_DUTY_WINDOW_EXCEEDED'
    ) flagsByRoute[e.route_id].hosAction = true;
    if (e.code === 'HOS_RECLUSTER_REQUIRED') flagsByRoute[e.route_id].reclusterRequired = true;
    if (e.code === 'LAYOVER_SUGGESTED') flagsByRoute[e.route_id].hosMargin = true;
    if (e.code === 'LCB_OFF_INTERSTATE') flagsByRoute[e.route_id].offInterstate = true;
    if (e.code === 'LOW_UTILIZATION') flagsByRoute[e.route_id].lowUtil = true;
  }

  // "Near-empty" routes: both weight AND cube utilization under 10%. Keep
  // them prominent for equipment/consolidation review, but do not turn them
  // into release blockers. The customer confirmed that some far-Frozen
  // low-volume lanes are normal operating freight.
  const NEAR_EMPTY_THRESHOLD = 0.10;
  const nearEmptyRoutes = routes.filter(
    (r) =>
      r.weight_utilization < NEAR_EMPTY_THRESHOLD &&
      r.cube_utilization < NEAR_EMPTY_THRESHOLD,
  );
  const nearEmptySet = new Set(nearEmptyRoutes.map((r) => r.route_id));

  function routeTone(route: Route): 'critical' | 'warning' | 'resolved' | 'ok' {
    const flags = flagsByRoute[route.route_id];
    if (!route.on_time || flags.unresolvedViolationCount > 0) {
      return 'critical';
    }
    if (
      nearEmptySet.has(route.route_id) ||
      flags.atRisk ||
      flags.offInterstate ||
      flags.warningCount > 0 ||
      (!route.relay_applied && (route.relay_recommended || flags.hosAction || flags.hosMargin))
    ) {
      return 'warning';
    }
    if (route.relay_applied) return 'resolved';
    return 'ok';
  }

  const toneRank = { critical: 0, warning: 1, resolved: 2, ok: 3 } as const;
  const originalOrder = new Map(routes.map((route, index) => [route.route_id, index]));
  const sortedRoutes = [...routes].sort((left, right) => {
    const rankDelta = toneRank[routeTone(left)] - toneRank[routeTone(right)];
    if (rankDelta !== 0) return rankDelta;
    const violationDelta = flagsByRoute[right.route_id].unresolvedViolationCount
      - flagsByRoute[left.route_id].unresolvedViolationCount;
    if (violationDelta !== 0) return violationDelta;
    return (originalOrder.get(left.route_id) ?? 0) - (originalOrder.get(right.route_id) ?? 0);
  });
  const normalizedQuery = query.trim().toLowerCase();
  const visibleRoutes = useMemo(() => sortedRoutes.filter((route) => {
    const tone = routeTone(route);
    if (filter === 'action' && !(tone === 'critical' || tone === 'warning')) return false;
    if (filter === 'on_time' && !route.on_time) return false;
    if (!normalizedQuery) return true;
    return route.route_id.toLowerCase().includes(normalizedQuery)
      || (route.route_number ?? '').toLowerCase().includes(normalizedQuery)
      || (route.pup_route_number ?? '').toLowerCase().includes(normalizedQuery)
      || routeDisplayId(route.route_id, route.temperature_group).toLowerCase().includes(normalizedQuery)
      || route.stops.some((stop) =>
        stop.location_code.toLowerCase().includes(normalizedQuery)
        || stop.location_name.toLowerCase().includes(normalizedQuery),
      );
  // sortedRoutes is intentionally derived every render; these UI controls are small.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [filter, normalizedQuery, routes, exceptions, pairedRouteIds, selectedRouteId]);
  const toneCounts = sortedRoutes.reduce(
    (counts, route) => {
      counts[routeTone(route)] += 1;
      return counts;
    },
    { critical: 0, warning: 0, resolved: 0, ok: 0 },
  );

  const canMutate = !!onTogglePaired;
  // SLC does not currently staff teams. Preserve explicit paired routes for
  // future/manual modeling, but do not recommend bulk conversion for every HOS
  // finding; relays or re-cluster/split are the confirmed default remedies.
  const showPairedBanner = pairedSet.size > 0;

  return (
    <div className="route-table" data-demo="route-table">
      <div className="route-table-toolbar">
        <div className="route-table-order">
          <strong>{routes.length} routes</strong>
          <span>Release blockers first</span>
        </div>
        <div className="route-table-legend" aria-label="Route status legend">
          {toneCounts.critical > 0 && <span><i className="legend-critical" />{toneCounts.critical} action</span>}
          {toneCounts.warning > 0 && <span><i className="legend-warning" />{toneCounts.warning} review</span>}
          {toneCounts.resolved > 0 && <span><i className="legend-resolved" />{toneCounts.resolved} relay planned</span>}
          {toneCounts.ok > 0 && <span><i className="legend-ok" />{toneCounts.ok} clean</span>}
        </div>
        <div className="route-table-filters" aria-label="Route quick filters">
          {[
            ['all', 'All'],
            ['action', 'Needs action'],
            ['on_time', 'On time'],
          ].map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={filter === value ? 'active' : undefined}
              onClick={() => setFilter(value as typeof filter)}
            >
              {label}
            </button>
          ))}
          <label className="route-search">
            <span className="sr-only">Search routes or stores</span>
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search route/store"
            />
          </label>
        </div>
      </div>

      {(((engineSolve?.undo_count ?? 0) > 0 || (engineSolve?.manual_edits ?? 0) > 0) && (onUndoEdit || onResetEdits) || onDropStop) && (
        <div className="manual-edits-bar" aria-label="Manual route editing tools">
          {onDropStop && (
            <div
              className={`new-route-dropzone${newRouteDropHover ? ' is-hover' : ''}`}
              onDragOver={(e) => {
                if (!e.dataTransfer.types.includes('application/x-route-id')) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = 'move';
                setNewRouteDropHover(true);
              }}
              onDragLeave={() => setNewRouteDropHover(false)}
              onDrop={(e) => {
                setNewRouteDropHover(false);
                const stop = e.dataTransfer.getData('application/x-stop-code');
                const fromRouteId = e.dataTransfer.getData('application/x-route-id');
                if (!stop || !fromRouteId) return;
                e.preventDefault();
                onDropStop({ stopLocationCode: stop, fromRouteId, toRouteId: '__new__' });
              }}
              title="Drag any stop from an open route drawer and drop it here to create a new truck route"
            >
              <PlusCircle size={14} aria-hidden />
              <span>Drop stop here to create a <strong>new route</strong> · or click a route to split / merge stops</span>
            </div>
          )}
          {((engineSolve?.undo_count ?? 0) > 0 || (engineSolve?.manual_edits ?? 0) > 0) && (onUndoEdit || onResetEdits) && (
            <div className="manual-edits-actions">
              <span className="manual-edits-status">
                <strong>{engineSolve?.manual_edits ?? engineSolve?.undo_count ?? 0}</strong> manual edit{(engineSolve?.manual_edits ?? engineSolve?.undo_count ?? 0) === 1 ? '' : 's'}
                {engineSolve?.last_edit_label ? ` · ${engineSolve.last_edit_label}` : ''}
              </span>
              {onUndoEdit && (engineSolve?.undo_count ?? 0) > 0 && (
                <button
                  type="button"
                  className="manual-edit-btn"
                  disabled={editBusy}
                  onClick={onUndoEdit}
                  title={engineSolve?.last_edit_label ? `Undo: ${engineSolve.last_edit_label}` : 'Undo last manual edit'}
                >
                  <Undo2 size={13} aria-hidden />
                  Undo ({engineSolve?.undo_count})
                </button>
              )}
              {onResetEdits && engineSolve?.can_reset && (
                <button
                  type="button"
                  className="manual-edit-btn manual-edit-btn-reset"
                  disabled={editBusy}
                  onClick={onResetEdits}
                  title="Restore the initial engine solve before any manual changes"
                >
                  <RotateCcw size={13} aria-hidden />
                  Reset to engine solve
                </button>
              )}
            </div>
          )}
        </div>
      )}
      {nearEmptyRoutes.length > 0 && (
        <div className="near-empty-banner" role="status">
          <strong>{nearEmptyRoutes.length}</strong>
          {' route'}{nearEmptyRoutes.length === 1 ? ' is' : 's are'}
          {' '}running <strong>nearly empty</strong> (under 10% on both weight
          and cube). Low-volume freight may be expected; review equipment choice
          and consolidation opportunities:&nbsp;
          <span className="near-empty-list">
            {nearEmptyRoutes.slice(0, 5).map((r) => r.route_id).join(', ')}
            {nearEmptyRoutes.length > 5 ? ` + ${nearEmptyRoutes.length - 5} more` : ''}
          </span>
        </div>
      )}

      {showPairedBanner && (
        <div className="paired-banner" role="status">
          <strong>{pairedSet.size}</strong>
          {' route'}{pairedSet.size === 1 ? '' : 's'}
          {' '}running under the manual paired-driver model. SLC does not normally
          {' '}staff teams; use relay turns or re-cluster/split for normal planning.
          {canMutate && (
            <button
              type="button"
              className="paired-banner-btn paired-banner-btn-secondary"
              disabled={pairedBusy}
              onClick={() => onTogglePaired!({ routeIds: [], mode: 'replace' })}
            >
              Revert all
            </button>
          )}
        </div>
      )}

      <div className="route-table-scroll">
      <table>
        <thead>
          <tr>
            <th>Route</th>
            <th>Plan</th>
            <th>Sequence</th>
            <th>Trailer</th>
            <th>Temp</th>
            <th>Stops</th>
            <th>Miles</th>
            <th>Drive / duty</th>
            <th>Weight</th>
            <th>Cube</th>
            <th>Cost</th>
            <th>States</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {visibleRoutes.map((r) => {
            const f = flagsByRoute[r.route_id];
            const isPaired = pairedSet.has(r.route_id);
            const isNearEmpty = nearEmptySet.has(r.route_id);
            const isSelected = selectedRouteId === r.route_id;
            const tone = routeTone(r);
            const rowClasses = [
              `route-row-${tone}`,
              isPaired ? 'route-row-paired' : '',
              isNearEmpty && !isPaired ? 'route-row-near-empty' : '',
              isSelected ? 'route-row-selected' : '',
            ].filter(Boolean).join(' ');
            const weightLbs = r.total_weight_lbs;
            const cubeAmount = r.total_cube;
            return (
              <tr
                key={r.route_id}
                id={`route-${r.route_id}`}
                data-demo="route-row"
                data-demo-key={r.route_id}
                className={rowClasses || undefined}
                onClick={(e) => {
                  // Avoid hijacking clicks on the interactive paired button
                  // inside the row.
                  const target = e.target as HTMLElement;
                  if (target.closest('button')) return;
                  onSelectRoute?.(r.route_id);
                }}
                onDragOver={(e) => {
                  if (!onDropStop) return;
                  // Allow drop only if source route is different + same temp group
                  const fromRoute = e.dataTransfer.types.includes('application/x-route-id');
                  if (!fromRoute) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = 'move';
                  (e.currentTarget as HTMLTableRowElement).classList.add('route-row-drop-target');
                }}
                onDragLeave={(e) => {
                  (e.currentTarget as HTMLTableRowElement).classList.remove('route-row-drop-target');
                }}
                onDrop={(e) => {
                  (e.currentTarget as HTMLTableRowElement).classList.remove('route-row-drop-target');
                  if (!onDropStop) return;
                  const stop = e.dataTransfer.getData('application/x-stop-code');
                  const fromRouteId = e.dataTransfer.getData('application/x-route-id');
                  if (!stop || !fromRouteId) return;
                  if (fromRouteId === r.route_id) return;
                  const source = routes.find(candidate => candidate.route_id === fromRouteId);
                  if (!source || !canMoveBetweenRoutes(source, r, commodityMixingPolicy)) {
                    alert('This move is unavailable under the current mixing policy or yard-pairing plan.');
                    return;
                  }
                  e.preventDefault();
                  onDropStop({ stopLocationCode: stop, fromRouteId, toRouteId: r.route_id });
                }}
                style={onSelectRoute ? { cursor: 'pointer' } : undefined}
                tabIndex={onSelectRoute ? 0 : undefined}
                onKeyDown={(e) => {
                  // Enter or Space on the row itself opens the route; keys on a control inside it keep their own meaning.
                  if (!onSelectRoute || e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelectRoute(r.route_id);
                  }
                }}
                title={onSelectRoute ? 'Click or press Enter for full detail · drop a stop here to move it' : undefined}
              >
                <td className="route-id-cell">
                  {f.unresolvedViolationCount > 0 && (
                    <span
                      className="route-warn-icon"
                      title={`${f.unresolvedViolationCount} unresolved violation${f.unresolvedViolationCount === 1 ? '' : 's'}`}
                      aria-label={`${f.unresolvedViolationCount} unresolved violation${f.unresolvedViolationCount === 1 ? '' : 's'}`}
                    >
                      ⚠
                    </span>
                  )}
                  {r.route_number ? (
                    <span className="route-number-stack">
                      <span
                        className="route-number-label"
                        title={r.pup_route_number ? `Lead trailer ${r.route_number}, pup ${r.pup_route_number}` : undefined}
                      >
                        Route {routeNumberLabel(r)}{isSelected ? ' ▸' : ''}
                      </span>
                      <span className="route-id-secondary">
                        {routeDisplayId(r.route_id, r.temperature_group)}
                        {(r.relay_route_numbers?.length ?? 0) > 1 && ` · legs ${r.relay_route_numbers!.join(' / ')}`}
                      </span>
                    </span>
                  ) : (
                    <span className="route-id-label">{routeDisplayId(r.route_id, r.temperature_group)}{isSelected ? ' ▸' : ''}</span>
                  )}
                </td>
                <td className="plan-cell">
                  {r.planned_departure ? (
                    <span className="plan-time" title={`Wave slot ${r.wave_slot ?? 0}`}>
                      {r.planned_departure}
                      {typeof r.wave_slot === 'number' && r.wave_slot > 0 && (
                        <span className="plan-slot">+{r.wave_slot}</span>
                      )}
                    </span>
                  ) : (
                    <span className="plan-empty" title="No Driver Schedule loaded">—</span>
                  )}
                </td>
                <td className="sequence-cell">
                  <div className="sequence-flow">
                    <span className="seq-depot">{depotCode}</span>
                    {r.stops.map((s, i) => {
                      const isXdock = s.is_crossdock === true;
                      const xdTitle = isXdock
                        ? (s.cross_dock_for && s.cross_dock_for.length > 0
                            ? `Cross-dock load for ${s.cross_dock_for.join(', ')}`
                            : 'Cross-dock load')
                        : `Stop ${i + 1}`;
                      return (
                        <span key={`${s.location_code}-${i}`} className="seq-stop-group">
                          <span className="seq-sep" aria-hidden> | </span>
                          <span
                            className={`seq-stop${isXdock ? ' seq-stop-xdock' : ''}`}
                            title={xdTitle}
                          >
                            {isXdock ? <span className="seq-xdock-mark" aria-hidden>*</span> : null}
                            {s.location_code}
                          </span>
                        </span>
                      );
                    })}
                    <span className="seq-stop-group">
                      <span className="seq-sep" aria-hidden> | </span>
                      <span className="seq-depot">{depotCode}</span>
                    </span>
                  </div>
                </td>
                <td className="trailer-cell">
                  {trailerLabel(r.trailer_config, r.temperature_group, r.trailer_body)}
                  {r.trailer_body && (
                    <span className={`equipment-pill equipment-${r.trailer_body}`} title={`${TRAILER_BODY_LABELS[r.trailer_body]} ${r.trailer_config} trailer body`}>
                      {TRAILER_BODY_LABELS[r.trailer_body]}
                    </span>
                  )}
                  {r.rightsized_from && (
                    <span className="rightsize-pill" title={`Right-sized from ${r.rightsized_from}`}>↓</span>
                  )}
                  {r.consolidated_set && (
                    <span
                      className="set-pill"
                      title={r.break_yard === 'Sundries'
                        ? 'Doubles set: one Sundries receiving driver delivers both trailers sequentially; cumulative driver checks apply.'
                        : 'Saved set plan needs re-optimization under the confirmed relay policy.'}
                    >
                      ⇄ {r.break_yard ?? 'set'}
                    </span>
                  )}
                  {r.intact_set && !r.consolidated_set && (
                    <span className="set-pill" title="Both trailers remain one delivery load for one delivery driver; no Butte split-to-singles credit.">
                      Intact set
                    </span>
                  )}
                  {r.linehaul_partner_route_id && (
                    <span
                      className="set-pill is-linehaul"
                      title="Saved independent paired-load plan needs re-optimization under the confirmed driver-cycle policy."
                    >
                      ⇉ {r.linehaul_yard ?? 'set'}
                    </span>
                  )}
                </td>
                <td>
                  <div className="temp-cell">
                    <span className="temp-internal" title="Solver temperature group">{r.temperature_group}</span>
                    <span className="temp-block" title="Dispatcher block (Fresh / Frozen / Grocery)">{temperatureBlockLabel(r.temperature_group)}</span>
                  </div>
                </td>
                <td>{r.stops.length}</td>
                <td>{r.total_miles.toFixed(0)}</td>
                <td>
                  <div className="hos-hours" title="Estimated driving / total on-duty hours">
                    <strong>{(routeDriveMinutes(r) / 60).toFixed(1)}</strong>
                    <span>{(r.total_minutes / 60).toFixed(1)} duty</span>
                  </div>
                </td>
                <td>
                  <div className="util-cell util-cell-bar">
                    <div
                      className="util-bar"
                      title={`${(r.weight_utilization * 100).toFixed(0)}% of ${r.weight_capacity_lbs.toLocaleString()} lb`}
                    >
                      <span
                        className="util-bar-fill"
                        style={{
                          width: `${Math.min(100, r.weight_utilization * 100).toFixed(1)}%`,
                          background: utilFillColor(r.weight_utilization),
                        }}
                      />
                      <span className="util-bar-label">
                        {weightLbs.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                      </span>
                    </div>
                    <div className="util-sublabels">
                      <span className="util-actual">{weightLbs.toLocaleString(undefined, { maximumFractionDigits: 0 })} lb</span>
                      <span className="util-pct">{(r.weight_utilization * 100).toFixed(0)}%</span>
                    </div>
                  </div>
                </td>
                <td>
                  <div className="util-cell util-cell-bar">
                    <div
                      className="util-bar"
                      title={`${(r.cube_utilization * 100).toFixed(0)}% of ${r.cube_capacity.toLocaleString()} ft³`}
                    >
                      <span
                        className="util-bar-fill"
                        style={{
                          width: `${Math.min(100, r.cube_utilization * 100).toFixed(1)}%`,
                          background: utilFillColor(r.cube_utilization),
                        }}
                      />
                      <span className="util-bar-label">
                        {cubeAmount.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                      </span>
                    </div>
                    <div className="util-sublabels">
                      <span className="util-actual">{cubeAmount.toLocaleString(undefined, { maximumFractionDigits: 0 })} ft³</span>
                      <span className="util-pct">{(r.cube_utilization * 100).toFixed(0)}%</span>
                    </div>
                  </div>
                </td>
                <td>${r.estimated_cost_usd.toFixed(0)}</td>
                <td>{r.states_traversed.join(', ')}</td>
                <td className="route-status-cell">
                  <div className="route-status-stack">
                    <span className={`status-pill ${r.on_time ? 'status-ok' : 'status-late'}`}>
                      {r.on_time ? 'On time' : 'Late'}
                    </span>
                    {f.atRisk && r.on_time && (
                      <span className="status-pill status-warn" title="One or more stops arrive close to window close">
                        Window risk
                      </span>
                    )}
                    {/* HOS-action pill suppressed on paired routes (the
                        team cap absorbs the long duration) and on relay routes
                        (Fleet Operations 2026-07-08: a layover is not acceptable — the
                        relay replaces it). */}
                    {f.hosAction && !isPaired && !r.relay_recommended && (
                      <span
                        className="status-pill status-violation"
                        title={f.reclusterRequired
                          ? 'A delivery on this route falls outside the solo HOS limits (11h driving / 14h duty) and no relay lane covers it. A layover is allowed only after the final delivery, so re-cluster or split the route before release.'
                          : 'Driving or duty time exceeds HOS limits. Use a configured relay turn, or split/re-cluster.'}
                      >
                        {f.reclusterRequired ? 'Deliveries past HOS' : 'HOS action'}
                      </span>
                    )}
                    {f.hosMargin && !f.hosAction && !isPaired && !r.relay_recommended && (
                      <span className="status-pill status-warn" title="Route is near the driving or on-duty HOS limit.">
                        HOS margin
                      </span>
                    )}
                    {isPaired && (
                      <span
                        className="status-pill status-paired-active"
                        title="Running as a paired-driver / sleeper-cab team route under the ~20h cap."
                      >
                        Paired driver
                      </span>
                    )}
                    {r.relay_applied && (
                      <span
                        className={`status-pill ${r.relay_capacity_assumed ? 'status-relay-assumed' : 'status-relay-active'}`}
                        title={r.relay_capacity_assumed
                          ? `Relay planned through ${r.relay_yard} under the default ample-turn assumption. Confirm actual capacity in Daily Staffing.`
                          : `Relay coverage calculated: line-haul to ${r.relay_yard}, trailer exchange, then an explicit HOS-qualified turn from Daily Staffing.`}
                      >
                        {r.relay_capacity_assumed ? 'Relay planned' : 'Relay'} · {r.relay_yard}
                      </span>
                    )}
                    {r.relay_recommended && !r.relay_applied && (
                      <span
                        className="status-pill status-relay-needed"
                        title={`Over a single driver's HOS on the ${r.relay_lane} lane. A layover would miss the window — enter an available relay turn in Daily Staffing (break at ${r.relay_yard}) to run it as a relay.`}
                      >
                        Relay needed · {r.relay_yard}
                      </span>
                    )}
                    {f.offInterstate && (
                      <span className="status-pill status-warn" title="LCB combo with multiple stops in an interstate-only state">
                        Off-IS
                      </span>
                    )}
                    {isNearEmpty && (
                      <span
                        className="status-pill status-near-empty"
                        title={`Only ${(r.weight_utilization * 100).toFixed(1)}% weight and ${(r.cube_utilization * 100).toFixed(1)}% cube — truck running nearly empty. Investigate before dispatch.`}
                      >
                        Near-empty
                      </span>
                    )}
                    {/* Suppress soft "Low util" pill when the louder
                        "Near-empty" pill is already displayed. */}
                    {f.lowUtil && !isNearEmpty && (
                      <span className="status-pill status-info" title="Both weight and cube utilization below 55%">
                        Low util
                      </span>
                    )}
                    {canMutate && isPaired && (
                      <button
                        type="button"
                        className="paired-row-btn"
                        disabled={pairedBusy}
                        onClick={() =>
                          onTogglePaired!({
                            routeIds: [r.route_id],
                            mode: 'remove',
                          })
                        }
                      >
                        Revert to solo
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      </div>
    </div>
  );
}

function routeDriveMinutes(route: Route): number {
  const service = route.stops.reduce(
    (total, stop) => total + Math.max(0, stop.departure_minutes_from_start - stop.arrival_minutes_from_start),
    0,
  );
  return Math.max(0, route.total_minutes - service);
}
