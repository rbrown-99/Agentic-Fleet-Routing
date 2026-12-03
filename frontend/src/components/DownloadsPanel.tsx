import type { OptimizationResult } from '../types';
import { exportUrls } from '../services/apiClient';
import { getPlanReadiness, lockedArtifactsReason } from '../utils/planReadiness';
import { routeDisplayId } from '../utils/routeLabels';
import { isAcmeMode } from '../utils/brandMode';
import DayReportControls from './DayReportControls';

interface Props {
  sessionId?: string;
  result: OptimizationResult;
}

/**
 * Post-run dispatcher artifacts. Renders only when a session is available.
 *
 *   • Manifest workbook        — one sheet per route + summary + exceptions
 *   • Routed trips summary     — the plan in the legacy router's Routed Trips, Routed Order Summary and
 *                                Daily Routing Summary layouts (plus a plan overview), so routers
 *                                can read the plan beside the routing SLC and Denver get from Legacy Router
 *   • Exceptions workbook      — validator findings, sorted by severity
 *   • All driver sheets (zip)  — one PDF per route, ready to print/email
 *   • All driver schedules (zip) — one XLSX per route in the customer
 *                                  "Driver Schedule.xlsx" template style
 *   • Today's report           — add each commodity session as it is finalized, then one day
 *                                report workbook and a comparison with the legacy router's Daily Routing
 *                                Summary (DayReportControls)
 *
 * Plus a quick-pick of the busiest route's driver PDF so a dispatcher can
 * verify the printable format with one click.
 */
export default function DownloadsPanel({ sessionId, result }: Props) {
  if (!sessionId) return null;
  const urls = exportUrls(sessionId);
  const readiness = getPlanReadiness(result);
  const driverArtifactsLocked = !readiness.release_ready;
  const lockedReason = readiness.status === 'action_required'
    ? `Resolve ${readiness.violation_checks} violation checks before generating driver artifacts.`
    : readiness.status === 'confirmation_required'
      ? `Confirm ${readiness.provisional_relay_route_ids.length} provisional relay routes before generating driver artifacts.`
      : `Generate per-driver legs for ${readiness.relay_artifact_route_ids.length} staffed relay route${readiness.relay_artifact_route_ids.length === 1 ? '' : 's'} before release.`;
  // The card says what to do; hovering it names the routes that block it.
  const lockedTooltip = lockedArtifactsReason(readiness);

  // Surface the busiest route as a one-click PDF preview
  const busiest = [...result.routes].sort(
    (a, b) => (b.cube_utilization || 0) - (a.cube_utilization || 0),
  )[0];

  return (
    <div className="downloads-panel" data-demo="downloads">
      <div className="downloads-head">
        <h4 aria-level={2}>Take it with you</h4>
        <span className="downloads-sub">
          {readiness.release_ready
            ? 'Dispatch-ready exports for the released plan'
            : 'Review exports are available; driver artifacts unlock after release checks'}
        </span>
      </div>

      <div className="downloads-grid">
        {driverArtifactsLocked ? (
        <div className="dl-card dl-card-disabled" aria-disabled="true" title={lockedTooltip}>
          <span className="dl-icon" aria-hidden>📦</span>
          <span className="dl-text">
            <span className="dl-title">Full dispatch packet (.zip)</span>
            <span className="dl-sub">{lockedReason}</span>
          </span>
          <span className="dl-arrow" aria-hidden>Locked</span>
        </div>
        ) : (
          <a className="dl-card dl-card-primary" href={urls.allSheetsZip} download>
            <span className="dl-icon" aria-hidden>📦</span>
            <span className="dl-text">
              <span className="dl-title">Full dispatch packet (.zip)</span>
              <span className="dl-sub">Manifest workbook + {result.routes.length} driver PDFs in one file</span>
            </span>
            <span className="dl-arrow" aria-hidden>↓</span>
          </a>
        )}

        {driverArtifactsLocked ? (
        <div className="dl-card dl-card-disabled" aria-disabled="true" title={lockedTooltip}>
          <span className="dl-icon" aria-hidden>📅</span>
          <span className="dl-text">
            <span className="dl-title">All driver schedules (.zip)</span>
            <span className="dl-sub">{lockedReason}</span>
          </span>
          <span className="dl-arrow" aria-hidden>Locked</span>
        </div>
        ) : (
          <a className="dl-card" href={urls.allDriverSchedulesZip} download>
            <span className="dl-icon" aria-hidden>📅</span>
            <span className="dl-text">
              <span className="dl-title">All driver schedules (.zip)</span>
              <span className="dl-sub">{result.routes.length} XLSX file{result.routes.length === 1 ? '' : 's'} · one per route · customer template format</span>
            </span>
            <span className="dl-arrow" aria-hidden>↓</span>
          </a>
        )}

        <a className="dl-card" href={urls.manifestXlsx} download>
          <span className="dl-icon" aria-hidden>📊</span>
          <span className="dl-text">
            <span className="dl-title">{readiness.release_ready ? 'Manifest workbook (.xlsx)' : 'Draft manifest workbook (.xlsx)'}</span>
            <span className="dl-sub">Summary · per-route sheets · exceptions</span>
          </span>
          <span className="dl-arrow" aria-hidden>↓</span>
        </a>

        <a className="dl-card" href={urls.routedTripsXlsx} download>
          <span className="dl-icon" aria-hidden>🚚</span>
          <span className="dl-text">
            <span className="dl-title">{readiness.release_ready ? 'Routed trips summary (.xlsx)' : 'Draft routed trips summary (.xlsx)'}</span>
            <span className="dl-sub">{isAcmeMode() ? 'Standard dispatch layout' : 'Legacy Router layout'} · trips, routed order summary and daily routing summary</span>
          </span>
          <span className="dl-arrow" aria-hidden>↓</span>
        </a>

        <a className="dl-card" href={urls.exceptionsXlsx} download>
          <span className="dl-icon" aria-hidden>⚠</span>
          <span className="dl-text">
            <span className="dl-title">Exception report (.xlsx)</span>
            <span className="dl-sub">
              {result.exceptions.length} findings · sorted by severity
            </span>
          </span>
          <span className="dl-arrow" aria-hidden>↓</span>
        </a>

        <a className="dl-card" href={urls.manifestJson} download>
          <span className="dl-icon" aria-hidden>🔌</span>
          <span className="dl-text">
            <span className="dl-title">{readiness.release_ready ? 'Plan JSON (.json)' : 'Draft plan JSON (.json)'}</span>
            <span className="dl-sub">
              {readiness.release_ready ? 'WMS/TMS-ready · schema v1.1 · machine ingest' : 'Schema v1.1 · machine review · not released'}
            </span>
          </span>
          <span className="dl-arrow" aria-hidden>↓</span>
        </a>

        {busiest && !driverArtifactsLocked && (
          <a
            className="dl-card"
            href={urls.driverSheetPdf(busiest.route_id)}
            target="_blank"
            rel="noreferrer"
          >
            <span className="dl-icon" aria-hidden>📄</span>
            <span className="dl-text">
              <span className="dl-title">Busiest route driver sheet (.pdf)</span>
              <span className="dl-sub">
                {routeDisplayId(busiest.route_id, busiest.temperature_group)} · busiest of the day · opens in browser
              </span>
            </span>
            <span className="dl-arrow" aria-hidden>↗</span>
          </a>
        )}
      </div>

      <DayReportControls sessionId={sessionId} result={result} />
    </div>
  );
}
