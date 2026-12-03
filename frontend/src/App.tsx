import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import FileUpload from './components/FileUpload';
import ChatInterface from './components/ChatInterface';
import RouteSummaryTable from './components/RouteSummaryTable';
import RouteDetailDrawer from './components/RouteDetailDrawer';
import type { RouteFixAction, StopMoveArgs } from './components/RouteDetailDrawer';
import OrderBoardDrawer from './components/OrderBoardDrawer';
import AppendOrdersPanel from './components/AppendOrdersPanel';
import CostComparison from './components/CostComparison';
import DownloadsPanel from './components/DownloadsPanel';
import KpiCards from './components/KpiCards';
import PlanBasis from './components/PlanBasis';
import PlanReadinessBanner from './components/PlanReadinessBanner';
import StaffingPanel from './components/StaffingPanel';
import WhatWouldSavePanel from './components/WhatWouldSavePanel';
import PlanHistoryPanel from './components/PlanHistoryPanel';
import LegacyComparePanel from './components/LegacyComparePanel';
import TakeStoreOutPanel from './components/TakeStoreOutPanel';
import WelcomeCard from './components/WelcomeCard';
import RunningOverlay from './components/RunningOverlay';
import PlanReviewPanel from './components/PlanReviewPanel';
import OversizeApprovalPanel from './components/OversizeApprovalPanel';
import BrandLogo from './components/BrandLogo';
import type { McpServerId } from './services/mcpClient';
import {
  acknowledgeFinding,
  changeRouteTrailer,
  getStaffing,
  fetchDcProfiles,
  fetchRecordedDemo,
  markPaired,
  moveStop,
  putStaffing,
  reoptimize,
  resetPlanEdits,
  undoPlanEdit,
  FALLBACK_DC_PROFILES,
  type OptimizeProgress,
} from './services/apiClient';
import type { DcContext, DcProfile, ExceptionItem, OptimizationResult, OptimizeResponse } from './types';
import { createDemoBridge, DemoBridgeContext } from './demo/bridge';
import { fleetDemo } from './demo/script';
import type { DemoExitReason, DemoMode, DemoSpeed } from './demo/types';
import { readSeenVersion } from './changelog/seen';
import HeaderStatus, { type Connection } from './components/HeaderStatus';
import { getArchitectureAgentStatus } from './services/architectureAgentClient';
import { readLastDc, rememberLastDc } from './utils/lastDc';
import { modelLabel } from './utils/modelLabel';
import { sameTotals, totalsOf } from './utils/planTotals';
import { getRunOrigin, RUN_ORIGIN_EVENT, setRunOrigin } from './services/runOrigin';
import type { PlanTotals } from './utils/planTotals';
import { splitWarnings } from './utils/warnings';
import { isAcmeMode, sanitizeForBrand } from './utils/brandMode';
import {
  Activity,
  ArrowDown,
  Bot,
  BookOpen,
  ChartColumn,
  ChevronDown,
  ClipboardList,
  History,
  LogOut,
  MessageCircleQuestion,
  MonitorPlay,
  Network,
  PanelLeftClose,
  PanelLeftOpen,
  Route as RouteIcon,
  Sparkles,
  type LucideIcon,
} from 'lucide-react';
import './app.css';

type Tab = 'optimizer' | 'demo' | 'questions' | 'activity' | 'architecture' | 'guide' | 'changelog';
const ArchitecturePage = lazy(() => import('./components/ArchitecturePage'));
const GuidePage = lazy(() => import('./components/GuidePage'));
const OpenQuestionsPage = lazy(() => import('./components/OpenQuestionsPage'));
const ActivityPage = lazy(() => import('./components/ActivityPage'));
const DemoPage = lazy(() => import('./components/DemoPage'));
const ChangelogPage = lazy(() => import('./components/ChangelogPage'));
const DemoRunner = lazy(() => import('./demo/DemoRunner'));
const QUESTIONS_HASH = '#questions';
const ACTIVITY_HASH = '#activity';
const DEMO_HASH = '#demo';
const DEMO_AUTOSTART_HASH = '#demo/autostart';
const CHANGELOG_HASH = '#changelog';
/** Tabs that keep their own hash, so links such as #changelog/v0.23 open them. */
const TAB_HASHES: Partial<Record<Tab, string>> = {
  demo: DEMO_HASH,
  questions: QUESTIONS_HASH,
  activity: ACTIVITY_HASH,
  changelog: CHANGELOG_HASH,
};

function tabFromHash(hash: string, acme: boolean = isAcmeMode()): Tab {
  if (hash.startsWith(DEMO_HASH)) return 'demo';
  if (!acme) {
    if (hash.startsWith(QUESTIONS_HASH)) return 'questions';
    if (hash.startsWith(ACTIVITY_HASH)) return 'activity';
    if (hash.startsWith(CHANGELOG_HASH)) return 'changelog';
  }
  return 'optimizer';
}

/** What the demo replaces, so exiting it brings the user's own plan back. */
interface DemoSnapshot {
  tab: Tab;
  resp?: OptimizeResponse;
  sessionId?: string;
  selectedProfileId: string;
  selectedRouteId?: string;
  drawerRouteId?: string;
  selectedStopCode?: string;
  lastMove?: { stop: string; from: string; to: string; atIso: string };
  pairedRouteIds: string[];
  dataOpen: boolean;
  demoRecorded: boolean;
}

function routeCarriesTemperature(routeTemp: string, orderTemp: string): boolean {
  if (routeTemp === orderTemp) return true;
  if (orderTemp === 'AMBIENT') {
    return routeTemp === 'COMBO_COOLER_AMBIENT' || routeTemp === 'COMBO_FREEZER_AMBIENT';
  }
  if (orderTemp === 'COOLER_34_38F') return routeTemp === 'COMBO_COOLER_AMBIENT';
  if (orderTemp === 'FREEZER_0F') return routeTemp === 'COMBO_FREEZER_AMBIENT';
  return false;
}

function profileToContext(profile: DcProfile): DcContext {
  return {
    profile_id: profile.id,
    label: profile.label,
    short_label: profile.short_label,
    dc_code: profile.dc_code,
    brand_tag: profile.brand_tag,
    program: profile.program,
    routing_session: null,
    equipment_summary: profile.equipment_summary,
    dry_trailer_limit: null,
    dry_trailers_used: null,
    assumptions: profile.assumptions,
    reference_sources: [],
  };
}

function slcContext(): DcContext {
  return profileToContext(FALLBACK_DC_PROFILES.profiles[0]);
}

function contextForResult(result: OptimizationResult | undefined, selectedProfile: DcProfile): DcContext {
  return result?.dc_context ?? (result ? slcContext() : profileToContext(selectedProfile));
}

function formatPlanDate(value?: string): string {
  if (!value) return 'date pending';
  return value;
}

const READINESS_LABELS: Record<string, string> = {
  release_ready: 'Release ready',
  action_required: 'Action required',
  confirmation_required: 'Confirmation required',
  relay_artifacts_required: 'Relay legs required',
};

function PlanContextStrip({ result, context }: { result: OptimizationResult; context: DcContext }) {
  const session = context.routing_session;
  const windowLabel = session?.dispatch_window
    ? `departs ${session.dispatch_window[0]}–${session.dispatch_window[1]}${session.overnight ? ', delivers overnight' : ''}`
    : null;
  const status = result.readiness?.status;
  return (
    <section className="plan-context-strip" aria-label="Plan context" data-demo="plan-context">
      <span className="plan-context-dc"><strong>{context.label}</strong> · {context.dc_code} · {context.program}</span>
      {session && <span><strong>{session.label}</strong> session</span>}
      {session && <span>Dispatch {formatPlanDate(session.dispatch_date)} ({session.weekday})</span>}
      {windowLabel && <span>{windowLabel}</span>}
      <span>{result.total_routes} routes</span>
      <span>{result.total_miles.toLocaleString('en-US', { maximumFractionDigits: 0 })} mi</span>
      <span>{result.total_cost_usd.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })}</span>
      {status && (
        <span className={`plan-context-status plan-context-status--${status}`}>
          {READINESS_LABELS[status] ?? status}
        </span>
      )}
    </section>
  );
}

function AssumptionsCard({ context }: { context: DcContext }) {
  const hasAssumptions = context.assumptions.length > 0;
  const equipment: string[] = [];
  // Night sessions take no dry vans, so a limit of 0 is not worth showing.
  if (context.dry_trailer_limit && context.dry_trailers_used != null) {
    equipment.push(`Dry 53' trailers ${context.dry_trailers_used} of ${context.dry_trailer_limit}`);
  }
  if (context.multi_temp_trailer_limit != null && context.multi_temp_trailers_used) {
    equipment.push(`Multi-temp ${context.multi_temp_trailers_used} of ${context.multi_temp_trailer_limit}`);
  }
  if (!hasAssumptions && !equipment.length) return null;
  return (
    <details className="assumptions-card">
      <summary>
        <span className="assumptions-title">
          {context.label} provisional assumptions
          {hasAssumptions && <span className="assumptions-count">{context.assumptions.length}</span>}
        </span>
        <span className="assumptions-meta">
          {equipment.length
            ? `${equipment.join(' · ')} · awaiting customer confirmation`
            : 'Awaiting customer confirmation'}
        </span>
      </summary>
      {hasAssumptions && (
        <ul>
          {context.assumptions.map((assumption, index) => <li key={index}>{assumption}</li>)}
        </ul>
      )}
    </details>
  );
}

export default function App({ onLock }: { onLock?: () => Promise<void> } = {}) {
  const [resp, setResp] = useState<OptimizeResponse | undefined>();
  const [sessionId, setSessionId] = useState<string | undefined>();
  // Mirrors FileUpload's internal busy so the right pane can swap the
  // welcome card for a full-pane running overlay during parse + optimize.
  const [uploadBusy, setUploadBusy] = useState(false);
  const [runProgress, setRunProgress] = useState<OptimizeProgress>();
  const [tab, setTab] = useState<Tab>(() => tabFromHash(window.location.hash));
  // The changelog version this browser last opened; the header pill shows a dot until it matches.
  const [seenVersion, setSeenVersion] = useState(readSeenVersion);
  // Whether this browser marks its runs as ours (?origin=engineering), so the Activity tab leaves them out.
  const [engineeringBrowser, setEngineeringBrowser] = useState(() => getRunOrigin() === 'engineering');
  useEffect(() => {
    const sync = () => setEngineeringBrowser(getRunOrigin() === 'engineering');
    window.addEventListener(RUN_ORIGIN_EVENT, sync);
    return () => window.removeEventListener(RUN_ORIGIN_EVENT, sync);
  }, []);
  // Chat always routes to the in-repo R-MCP server. The N-MCP option (and
  // the visible toggle) were removed 2026-06-05; R-MCP covers every tool
  // the chat surface uses today.
  const activeMcp: McpServerId = 'R';
  // Paired-driver markings, kept on the client between mark-paired calls so
  // the orange pills survive even if the backend response shape varies.
  // Reset whenever a fresh `handleResult` lands without a paired set (i.e.
  // a re-solve or a new upload).
  const [pairedRouteIds, setPairedRouteIds] = useState<string[]>([]);
  const [pairedBusy, setPairedBusy] = useState(false);
  const [resultRevision, setResultRevision] = useState(0);
  // The totals before the last re-solve or edit of this session, for the change figures on the KPI cards. The ref
  // holds the plan on show, so a result that moves nothing (a paired-driver mark) keeps the figures from the change before.
  const [compareTo, setCompareTo] = useState<PlanTotals | undefined>();
  const shownTotals = useRef<{ sessionId: string; totals: PlanTotals } | undefined>(undefined);
  const [dcProfiles, setDcProfiles] = useState(FALLBACK_DC_PROFILES.profiles);
  const [selectedProfileId, setSelectedProfileId] = useState(FALLBACK_DC_PROFILES.default_profile);
  // Once the router picks a DC the remembered one no longer overrides it when the profile list loads again.
  const pickedProfile = useRef(false);
  // The model the server runs the Copilot on; the pill shows the shipped one until the server says.
  const [modelDeployment, setModelDeployment] = useState<string | null>(null);
  // What the header status says: the first answer from the server decides it, and an unanswered server is retried.
  const [connection, setConnection] = useState<Connection>('checking');
  // The Working assumptions choice lives here, like the DC, so it survives a visit to another tab.
  const [workingAssumptions, setWorkingAssumptions] = useState(true);
  // Plan setup offers the Working assumptions switch only while some question in the catalog is one.
  const [workingAssumptionsAvailable, setWorkingAssumptionsAvailable] = useState(false);

  // Drill-down + drag-drop state. selectedRouteId drives the table row
  // highlight and the route workspace map.
  const [selectedRouteId, setSelectedRouteId] = useState<string | undefined>();
  // Which route detail workspace is open. Kept separate so repeated row
  // clicks can toggle the workspace without losing table selection state.
  const [drawerRouteId, setDrawerRouteId] = useState<string | undefined>();
  const [selectedStopCode, setSelectedStopCode] = useState<string | undefined>();
  const [moveBusy, setMoveBusy] = useState(false);
  // Captured on every successful /api/move-stops. Surfaced to the chat
  // via uiContext.lastMove so questions like "what did I just change?"
  // can answer without a tool call. Cleared on a fresh upload/re-solve.
  const [lastMove, setLastMove] = useState<{ stop: string; from: string; to: string; atIso: string } | undefined>();

  const [dataOpen, setDataOpen] = useState(true);
  const [setupRailCollapsed, setSetupRailCollapsed] = useState(() => (
    window.localStorage.getItem('acme.setupRailCollapsed') === 'true'
  ));
  // Guided demo (Demo tab). The bridge lets the demo script drive the same
  // controls a router uses; the snapshot brings the user's plan back on exit.
  const [demoBridge] = useState(createDemoBridge);
  const [demo, setDemo] = useState<{ key: number; speed: DemoSpeed; mode: DemoMode } | null>(null);
  const [demoRecorded, setDemoRecorded] = useState(false);
  const [uploadKey, setUploadKey] = useState(0);
  const demoSnapshot = useRef<DemoSnapshot | null>(null);
  const demoActive = useRef(false);
  const demoRecordedRef = useRef(false);
  demoActive.current = demo !== null;
  demoRecordedRef.current = demoRecorded;
  useEffect(() => {
    let alive = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const load = () => {
      fetchDcProfiles().then((response) => {
        if (!alive) return;
        // The client hands back its built-in profiles when the server does not answer.
        if (response === FALLBACK_DC_PROFILES) {
          setConnection('offline');
          retry = setTimeout(load, 15_000);
          return;
        }
        setConnection('online');
        setDcProfiles(response.profiles);
        setSelectedProfileId((current) => {
          // The last DC the router picked comes back, unless they have picked one since the page opened.
          const remembered = readLastDc();
          if (!pickedProfile.current && remembered && response.profiles.some((profile) => profile.id === remembered)) {
            return remembered;
          }
          return response.profiles.some((profile) => profile.id === current) ? current : response.default_profile;
        });
        // The backend says whether any question is a working assumption; without one the
        // switch stays hidden and runs keep the backend's default.
        setWorkingAssumptionsAvailable(response.working_assumptions_available === true);
      });
    };
    load();
    return () => {
      alive = false;
      if (retry) clearTimeout(retry);
    };
  }, []);
  useEffect(() => {
    let alive = true;
    getArchitectureAgentStatus()
      .then((status) => { if (alive && status.model) setModelDeployment(status.model); })
      .catch(() => { /* the pill keeps the shipped model's name */ });
    return () => { alive = false; };
  }, []);
  useEffect(() => {
    if (resp) {
      setDataOpen(false);
      requestAnimationFrame(() => {
        const rail = document.querySelector('aside.left') as HTMLElement | null;
        rail?.scrollTo?.({ top: 0 });
      });
    }
  }, [resp]);

  // Order Board side-pane. Off by default — opens from the route-board
  // toolbar. Renders the raw parsed orders the
  // solver consumed (Acme's dispatcher panel beside the route
  // table). Auto-closes when the session ID changes so a new run doesn't
  // show stale orders.
  const [orderBoardOpen, setOrderBoardOpen] = useState(false);
  useEffect(() => { setOrderBoardOpen(false); }, [sessionId]);

  // If the selected route disappears (e.g. after a re-solve), drop the
  // selection so the drawer doesn't open onto a stale route. Also clears
  // any stop highlight tied to that route.
  useEffect(() => {
    if (!resp || !selectedRouteId) return;
    const stillThere = resp.result.routes.some((r) => r.route_id === selectedRouteId);
    if (!stillThere) {
      setSelectedRouteId(undefined);
      setDrawerRouteId(undefined);
      setSelectedStopCode(undefined);
    }
  }, [resp, selectedRouteId]);

  // Clearing the selected route also clears the focused stop — otherwise
  // the chat header pill would show "· STOP-X" with no route context.
  useEffect(() => {
    if (!selectedRouteId) setSelectedStopCode(undefined);
  }, [selectedRouteId]);

  function handleResult(r: OptimizeResponse) {
    // A re-solve or an edit of the plan on show keeps its session; compare it with what was on show. A new session
    // (an upload) starts without a comparison.
    const totals = totalsOf(r.result);
    const shown = shownTotals.current;
    if (shown && shown.sessionId === r.session_id) {
      if (!sameTotals(shown.totals, totals)) setCompareTo(shown.totals);
    } else {
      setCompareTo(undefined);
    }
    shownTotals.current = { sessionId: r.session_id, totals };
    setResp((previous) => ({
      ...r,
      input_context: r.input_context ?? previous?.input_context,
    }));
    setSessionId(r.session_id);
    setResultRevision((revision) => revision + 1);
    // The backend echoes the current paired set on /api/mark-paired responses
    // and clears it on /api/reoptimize. Mirror that here so the orange pills
    // stay accurate without an extra round-trip.
    setPairedRouteIds(r.paired_route_ids ?? []);
    setDemoRecorded(false);
    demoBridge.emit('result:updated', r);
  }

  function handleUploadResult(r: OptimizeResponse) {
    // A live demo run that finishes after the demo fell back to its recorded
    // plan must not replace the plan the demo is narrating.
    if (demoActive.current && demoRecordedRef.current) return;
    handleResult(r);
  }

  async function handleTogglePaired({
    routeIds,
    mode,
  }: {
    routeIds: string[];
    mode: 'add' | 'remove' | 'replace';
  }) {
    if (!sessionId || !resp) return;
    setPairedBusy(true);
    try {
      const r = await markPaired(sessionId, { route_ids: routeIds, mode });
      // /api/mark-paired returns the same envelope shape (session_id +
      // result), so just feed it back through handleResult.
      handleResult(r);
    } catch (e: any) {
      alert(e.message || e);
    } finally {
      setPairedBusy(false);
    }
  }

  async function applyMove(args: {
    stopLocationCode?: string;
    stopLocationCodes?: string[];
    moveAllStops?: boolean;
    fromRouteId: string;
    toRouteId: string;
    targetIndex?: number;
    orderIds?: string[];
    splitCube?: number;
    splitPallets?: number;
    newTrailerConfig?: string;
    acknowledgeOverCubeReason?: string;
  }): Promise<OptimizeResponse> {
    if (!sessionId) throw new Error('This plan has no live session to edit.');
    if (moveBusy) throw new Error('A stop move is already in progress.');
    setMoveBusy(true);
    try {
      const r = await moveStop(sessionId, {
        stop_location_code: args.stopLocationCode,
        stop_location_codes: args.stopLocationCodes,
        move_all_stops: args.moveAllStops,
        from_route_id: args.fromRouteId,
        to_route_id: args.toRouteId,
        target_index: args.targetIndex,
        order_ids: args.orderIds,
        split_cube: args.splitCube,
        split_pallets: args.splitPallets,
        new_trailer_config: args.newTrailerConfig,
        acknowledge_over_cube_reason: args.acknowledgeOverCubeReason,
      });
      handleResult(r);
      const resolvedTargetId = r.to_route_id ?? args.toRouteId;
      const movedCode = r.moved_stop ?? args.stopLocationCode ?? args.stopLocationCodes?.[0];
      // Keep the destination route selected so the drawer follows the stop (including newly spun-off routes).
      setSelectedRouteId(resolvedTargetId);
      setDrawerRouteId(resolvedTargetId);
      if (movedCode) setSelectedStopCode(movedCode);
      setLastMove({
        stop: movedCode ?? 'all stops',
        from: args.fromRouteId,
        to: resolvedTargetId,
        atIso: new Date().toISOString(),
      });
      return r;
    } finally {
      setMoveBusy(false);
    }
  }

  async function handleMoveStop(args: {
    stopLocationCode?: string;
    stopLocationCodes?: string[];
    moveAllStops?: boolean;
    fromRouteId: string;
    toRouteId: string;
    targetIndex?: number;
    orderIds?: string[];
    splitCube?: number;
    splitPallets?: number;
    newTrailerConfig?: string;
    acknowledgeOverCubeReason?: string;
  }) {
    if (!sessionId || moveBusy) return;
    try {
      await applyMove(args);
    } catch (e: any) {
      alert(`Move failed: ${e.message || e}`);
    }
  }

  async function handleChangeTrailer({ routeId, trailerConfig }: { routeId: string; trailerConfig: string }) {
    if (!sessionId || moveBusy) return;
    setMoveBusy(true);
    try {
      const r = await changeRouteTrailer(sessionId, { route_id: routeId, trailer_config: trailerConfig });
      handleResult(r);
      setSelectedRouteId(r.route_id);
      setDrawerRouteId(r.route_id);
    } catch (e: any) {
      alert(`Trailer change failed: ${e.message || e}`);
    } finally {
      setMoveBusy(false);
    }
  }

  async function handleUndoEdit() {
    if (!sessionId || moveBusy) return;
    setMoveBusy(true);
    try {
      const r = await undoPlanEdit(sessionId);
      handleResult(r);
      if (drawerRouteId && !r.result.routes.some((rt) => rt.route_id === drawerRouteId)) {
        setDrawerRouteId(undefined);
        setSelectedRouteId(undefined);
      }
    } catch (e: any) {
      alert(`Undo failed: ${e.message || e}`);
    } finally {
      setMoveBusy(false);
    }
  }

  async function handleResetEdits() {
    if (!sessionId || moveBusy) return;
    setMoveBusy(true);
    try {
      const r = await resetPlanEdits(sessionId);
      handleResult(r);
      setDrawerRouteId(undefined);
      setSelectedRouteId(undefined);
    } catch (e: any) {
      alert(`Reset failed: ${e.message || e}`);
    } finally {
      setMoveBusy(false);
    }
  }

  async function handleDrawerAcceptFinding(item: ExceptionItem, reason: string) {
    if (!sessionId || !resp) return;
    const out = await acknowledgeFinding(sessionId, {
      route_id: item.route_id ?? null,
      code: item.code,
      reason,
    });
    handleResult({ ...resp, result: out.result });
  }

  async function handleDrawerClearFinding(item: ExceptionItem) {
    if (!sessionId || !resp) return;
    const out = await acknowledgeFinding(sessionId, {
      route_id: item.route_id ?? null,
      code: item.code,
      clear: true,
    });
    handleResult({ ...resp, result: out.result });
  }

  async function handleRouteFix(action: RouteFixAction): Promise<string> {
    if (!sessionId || !resp) throw new Error('The plan session is no longer available.');

    if (action.kind === 'add_relay_capacity') {
      const staffing = await getStaffing(sessionId);
      const laneCoverage = staffing.relay_coverage?.by_lane?.[action.relayLane];
      const requiredTurns = laneCoverage?.recommended ?? 0;
      if (requiredTurns <= 0) {
        throw new Error(`No relay-eligible ${action.relayLane} routes remain in this plan.`);
      }
      const relayDrivers = {
        ...(staffing.relay_drivers ?? {}),
        [action.relayLane]: requiredTurns,
      };
      const out = await putStaffing(sessionId, [], {
        revalidate: true,
        relayDrivers,
      });
      if (!out.result) throw new Error('Relay capacity was saved, but the plan was not revalidated.');
      const updated = { ...resp, session_id: sessionId, result: out.result };
      handleResult(updated);
      const fixedRoute = out.result.routes.find((route) => route.route_id === action.routeId);
      if (!fixedRoute?.relay_applied) {
        throw new Error('Relay turns were updated, but this route is still uncovered. Review Daily staffing.');
      }
      return `${requiredTurns} ${action.relayLane} relay turn${requiredTurns === 1 ? '' : 's'} now cover every eligible route on the lane.`;
    }

    if (action.kind === 'replan_without_trailer') {
      const updated = await reoptimize(sessionId, {
        remove_trailer_configs: [action.trailerConfig],
        persist_changes: true,
        extra_consideration: `Route ${action.routeId} required a legal trailer configuration`,
      });
      handleResult(updated);
      setLastMove(undefined);
      return `Plan rebuilt without ${action.trailerConfig}. Review the updated action routes before dispatch.`;
    }

    const updated = await reoptimize(sessionId, {
      priority_first: [action.locationCode],
      persist_changes: true,
      extra_consideration: `Prioritized late stop ${action.locationCode} from ${action.routeId}`,
    });
    handleResult(updated);
    setLastMove(undefined);
    return `Plan rebuilt with ${action.locationCode} first on its assigned route. Confirm its new arrival time.`;
  }

  async function loadRecordedPlan(): Promise<OptimizeResponse> {
    const recorded = await fetchRecordedDemo();
    // The recording has no live session, so session tools stay hidden.
    const response = { ...recorded.response, session_id: '' };
    setResp(response);
    setSessionId(undefined);
    setCompareTo(undefined);
    shownTotals.current = undefined;
    setResultRevision((revision) => revision + 1);
    setPairedRouteIds([]);
    setDemoRecorded(true);
    demoRecordedRef.current = true;
    return response;
  }

  function selectTab(next: Tab, hash?: string) {
    setTab(next);
    if (next !== 'optimizer') {
      setDrawerRouteId(undefined);
      setOrderBoardOpen(false);
    }
    const current = window.location.hash;
    const own = TAB_HASHES[next];
    if (hash) {
      if (current !== hash) window.history.replaceState(null, '', hash);
    } else if (own) {
      if (!current.startsWith(own)) window.history.replaceState(null, '', own);
    } else if (Object.values(TAB_HASHES).some((prefix) => current.startsWith(prefix))) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search);
    }
  }

  function openCurrentVersion() {
    if (demo) endDemo('takeover');
    selectTab('changelog', `${CHANGELOG_HASH}/${__APP_VERSION__}`);
    // replaceState fires no event; tell an already-open Changelog to scroll.
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  }

  /** The Questions tab reads the question from the link when it opens. */
  function openQuestion(questionId: string) {
    if (isAcmeMode()) return;
    if (demo) endDemo('takeover');
    selectTab('questions', `${QUESTIONS_HASH}/${encodeURIComponent(questionId)}`);
  }

  function clearWorkspace() {
    setResp(undefined);
    setSessionId(undefined);
    setCompareTo(undefined);
    shownTotals.current = undefined;
    setSelectedRouteId(undefined);
    setDrawerRouteId(undefined);
    setSelectedStopCode(undefined);
    setLastMove(undefined);
    setPairedRouteIds([]);
    setOrderBoardOpen(false);
    setDemoRecorded(false);
    demoRecordedRef.current = false;
    setUploadKey((key) => key + 1);
    setDataOpen(true);
    setSetupRailCollapsed(false);
  }

  function startDemo(options: { speed: DemoSpeed; mode: DemoMode }) {
    if (!demoSnapshot.current) {
      demoSnapshot.current = {
        tab, resp, sessionId, selectedProfileId, selectedRouteId, drawerRouteId,
        selectedStopCode, lastMove, pairedRouteIds, dataOpen, demoRecorded,
      };
    }
    clearWorkspace();
    selectTab('optimizer');
    setDemo({ key: Date.now(), ...options });
  }

  function endDemo(reason: DemoExitReason) {
    const snapshot = demoSnapshot.current;
    demoSnapshot.current = null;
    setDemo(null);
    if (reason === 'takeover') return;
    setUploadKey((key) => key + 1);
    setSetupRailCollapsed(window.localStorage.getItem('acme.setupRailCollapsed') === 'true');
    if (snapshot) {
      setResp(snapshot.resp);
      setSessionId(snapshot.sessionId);
      setCompareTo(undefined);
      shownTotals.current = snapshot.resp && snapshot.sessionId
        ? { sessionId: snapshot.sessionId, totals: totalsOf(snapshot.resp.result) }
        : undefined;
      setSelectedProfileId(snapshot.selectedProfileId);
      setSelectedRouteId(snapshot.selectedRouteId);
      setDrawerRouteId(snapshot.drawerRouteId);
      setSelectedStopCode(snapshot.selectedStopCode);
      setLastMove(snapshot.lastMove);
      setPairedRouteIds(snapshot.pairedRouteIds);
      setDataOpen(snapshot.dataOpen);
      setDemoRecorded(snapshot.demoRecorded);
      demoRecordedRef.current = snapshot.demoRecorded;
      setResultRevision((revision) => revision + 1);
    }
    if (reason === 'architecture') selectTab('architecture');
    else if (reason === 'feedback' && !isAcmeMode()) selectTab('questions');
    else selectTab(snapshot?.tab ?? 'demo');
  }

  // Demo script actions that act on the plan. The ref keeps the latest
  // closures (session, busy flags) behind stable registrations.
  const demoActions = useRef({ applyMove, loadRecordedPlan });
  demoActions.current = { applyMove, loadRecordedPlan };
  useEffect(() => {
    const offs = [
      demoBridge.register('plan.openRoute', (routeId) => {
        if (typeof routeId !== 'string') throw new Error('No route to open.');
        setSelectedRouteId(routeId);
        setDrawerRouteId(routeId);
      }),
      demoBridge.register('plan.closeRoute', () => {
        setDrawerRouteId(undefined);
        setSelectedRouteId(undefined);
        setSelectedStopCode(undefined);
      }),
      demoBridge.register('plan.moveStop', (args) => {
        const move = args as { stop?: string; from?: string; to?: string; targetIndex?: number };
        if (!move.stop || !move.from || !move.to) throw new Error('The demo has no store to move.');
        return demoActions.current.applyMove({
          stopLocationCode: move.stop,
          fromRouteId: move.from,
          toRouteId: move.to,
          targetIndex: move.targetIndex,
        });
      }),
      demoBridge.register('demo.loadRecorded', () => demoActions.current.loadRecordedPlan()),
    ];
    return () => offs.forEach((off) => off());
  }, [demoBridge]);

  // #demo/autostart starts the demo as soon as the page opens, for presenters.
  useEffect(() => {
    if (window.location.hash.startsWith(DEMO_AUTOSTART_HASH)) startDemo({ speed: 1, mode: 'live' });
    // Only on first load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const acme = isAcmeMode();
  const allTabs: { id: Tab; label: string; icon: LucideIcon }[] = [
    { id: 'optimizer',    label: 'Optimizer',    icon: RouteIcon },
    { id: 'demo',         label: 'Demo',         icon: MonitorPlay },
    { id: 'questions',    label: 'Questions',    icon: MessageCircleQuestion },
    { id: 'activity',     label: 'Activity',     icon: ChartColumn },
    { id: 'architecture', label: 'Architecture', icon: Network },
    { id: 'guide',        label: 'Guide',        icon: BookOpen },
    { id: 'changelog',    label: 'Changelog',    icon: History },
  ];
  const tabs = acme
    ? allTabs.filter((t) => t.id !== 'questions' && t.id !== 'activity' && t.id !== 'changelog')
    : allTabs;
  const versionUnseen = !acme && seenVersion !== __APP_VERSION__;
  const buildLabel = `${__APP_VERSION__} · build ${__BUILD_SHA__} · ${__BUILD_TIME__.slice(0, 16).replace('T', ' ')} UTC`;

  const drawerRoute = resp?.result.routes.find((r) => r.route_id === drawerRouteId);
  const rawSelectedProfile = dcProfiles.find((profile) => profile.id === selectedProfileId) ?? dcProfiles[0] ?? FALLBACK_DC_PROFILES.profiles[0];
  const selectedProfile = sanitizeForBrand(rawSelectedProfile, acme);
  const activeDcContext = sanitizeForBrand(contextForResult(resp?.result, selectedProfile), acme);
  const activeProfileIsSlc = activeDcContext.profile_id === 'slc';
  const showRailToggle = Boolean(resp);

  function toggleSetupRail() {
    setSetupRailCollapsed((current) => {
      const next = !current;
      window.localStorage.setItem('acme.setupRailCollapsed', String(next));
      return next;
    });
  }

  // "[" shows or hides the setup panel, as the header button does, unless the router is typing somewhere.
  const toggleSetupRailRef = useRef(toggleSetupRail);
  toggleSetupRailRef.current = toggleSetupRail;
  useEffect(() => {
    if (!showRailToggle || tab !== 'optimizer') return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== '[' || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) return;
      event.preventDefault();
      toggleSetupRailRef.current();
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showRailToggle, tab]);

  return (
    <DemoBridgeContext.Provider value={demoBridge}>
    <div className="app look-glass">
      {tab === 'optimizer' && resp && (
        <a
          className="skip-link"
          href="#plan-results"
          onClick={(event) => {
            event.preventDefault();
            const target = document.getElementById('plan-results');
            target?.focus({ preventScroll: true });
            target?.scrollIntoView?.({ block: 'start' });
          }}
        >
          Skip to plan results
        </a>
      )}
      <div className="brand-bar" aria-hidden />
      <header>
        <div className="brand">
          {showRailToggle && (
            <button
              type="button"
              className="rail-toggle"
              onClick={toggleSetupRail}
              aria-expanded={!setupRailCollapsed}
              aria-controls="setup-panel"
              aria-label={setupRailCollapsed ? 'Show setup panel' : 'Hide setup panel'}
              aria-keyshortcuts="["
              title={`${setupRailCollapsed ? 'Show setup panel' : 'Hide setup panel'} (press [)`}
            >
              {setupRailCollapsed ? <PanelLeftOpen size={18} aria-hidden /> : <PanelLeftClose size={18} aria-hidden />}
            </button>
          )}
          <BrandLogo height={42} />
          <span className="brand-tag">{activeDcContext.brand_tag} · Route Optimization</span>
        </div>
        <nav className="tab-nav">
          {tabs.map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.id}
                className={`tab-btn ${tab === t.id ? 'active' : ''}`}
                aria-current={tab === t.id ? 'page' : undefined}
                data-demo={`tab-${t.id}`}
                onClick={() => {
                  // Leaving mid-demo hands the plan to the user, like Take over.
                  if (demo) endDemo('takeover');
                  selectTab(t.id);
                }}
              >
                <Icon className="tab-icon" size={16} strokeWidth={2} aria-hidden />
                <span>{t.label}</span>
              </button>
            );
          })}
        </nav>
        <div className="header-actions">
          {engineeringBrowser && !acme && (
            <button
              type="button"
              className="origin-pill"
              title="Runs from this browser are marked as engineering and left out of the Activity counts. Click to turn the mark off."
              aria-label="Runs from this browser are marked as engineering. Turn the mark off."
              onClick={() => setRunOrigin(null)}
            >
              Engineering runs
            </button>
          )}
          {acme ? (
            <span className="version-pill" title={buildLabel}>
              <span className="version-pill-label">{__APP_VERSION__}</span>
            </span>
          ) : (
            <a
              className="version-pill"
              href={`${CHANGELOG_HASH}/${__APP_VERSION__}`}
              title={`${buildLabel}. Open the changelog.`}
              aria-label={`Version ${__APP_VERSION__}${versionUnseen ? ', new changes' : ''}. Open the changelog.`}
              onClick={(event) => {
                event.preventDefault();
                openCurrentVersion();
              }}
            >
              <span className="version-pill-label">{__APP_VERSION__}</span>
              {versionUnseen && <span className="version-pill-dot" aria-hidden />}
            </a>
          )}
          {onLock && (
            <button type="button" className="header-lock" aria-label="Lock workspace" title="Lock workspace"
              onClick={() => void onLock().catch(error => alert(error.message || 'Sign-out failed. Please retry.'))}>
              <LogOut size={17} aria-hidden="true" />
            </button>
          )}
          <span
            className="model-pill"
            title={`Copilot and architecture agent LLM: ${modelLabel(modelDeployment)} (deployed in Microsoft Foundry; the approved rollbacks are named in the Architecture tab)`}
          >
            <Bot size={15} strokeWidth={2.2} aria-hidden />
            <span className="header-pill-label">{modelLabel(modelDeployment)}</span>
            <span className="model-pill-flare">
              <Sparkles size={10} strokeWidth={2.4} aria-hidden />
              Upgraded
            </span>
          </span>
          <span
            className="upload-traffic-pill upload-traffic-pill--header"
            title={
              'Azure Maps truck-profile routing with congestion-aware travel times.\n' +
              'The synchronous matrix is chunked, cached in Managed Redis, and reserved against a shared transaction limit.\n' +
              'Production strict mode fails the solve instead of releasing haversine mileage when routing evidence is unavailable.'
            }
          >
            <Activity size={15} strokeWidth={2.2} aria-hidden />
            <span className="header-pill-label">Azure Live Traffic</span>
          </span>
          <HeaderStatus connection={connection} busy={uploadBusy} routes={resp ? resp.result.routes.length : undefined} />
        </div>
      </header>

      {tab === 'optimizer' && (
        <div className={`grid${showRailToggle && setupRailCollapsed ? ' grid--rail-collapsed' : ''}`}>
          <aside id="setup-panel" className={`left ${resp ? 'left--plan' : 'left--setup'}`} aria-hidden={showRailToggle && setupRailCollapsed ? true : undefined}>
            <details
              className="data-workspace"
              open={dataOpen}
              onToggle={(e) => setDataOpen((e.currentTarget as HTMLDetailsElement).open)}
            >
              <summary>
                <span className="data-workspace-title">
                  <ClipboardList size={16} strokeWidth={2} aria-hidden />
                  <span>
                    {resp ? 'Current plan' : 'Plan setup'}
                    <small>
                      {resp
                        ? [
                          `${activeDcContext.short_label} · ${activeDcContext.dc_code}`,
                          activeDcContext.routing_session?.label,
                          activeDcContext.routing_session?.dispatch_date,
                        ].filter(Boolean).join(' · ')
                        : 'Choose the DC, then load order boards'}
                    </small>
                  </span>
                </span>
                {resp && <span className="data-workspace-cta">{dataOpen ? 'Hide' : 'New run'}</span>}
                <ChevronDown className="data-workspace-caret" size={16} strokeWidth={2} aria-hidden />
              </summary>
              <FileUpload
                key={uploadKey}
                onResult={handleUploadResult}
                onSession={setSessionId}
                onBusyChange={setUploadBusy}
                onProgress={setRunProgress}
                profiles={acme ? sanitizeForBrand(dcProfiles, true) : dcProfiles}
                selectedProfileId={selectedProfileId}
                onSelectedProfileIdChange={(profileId) => {
                  pickedProfile.current = true;
                  rememberLastDc(profileId);
                  setSelectedProfileId(profileId);
                }}
                workingAssumptionsAvailable={workingAssumptionsAvailable}
                workingAssumptions={workingAssumptions}
                onWorkingAssumptionsChange={setWorkingAssumptions}
              />
            </details>
            <ChatInterface
              sessionId={sessionId}
              result={resp}
              onResult={handleResult}
              activeMcp={activeMcp}
              uiContext={{
                selectedRouteId,
                selectedStopCode,
                lastMove,
              }}
              onClearFocus={() => {
                setSelectedRouteId(undefined);
                setDrawerRouteId(undefined);
                setSelectedStopCode(undefined);
              }}
            />
            {resp && (
              <a
                className="mobile-results-jump"
                href="#plan-results"
              >
                <ArrowDown size={15} strokeWidth={2} aria-hidden />
                View plan results
              </a>
            )}
            {sessionId && resp && (
              <section className="plan-tools">
                <h3 className="plan-tools-head">Plan tools</h3>
                <AppendOrdersPanel sessionId={sessionId} onResult={handleResult} dcContext={activeDcContext} />
                <TakeStoreOutPanel sessionId={sessionId} resp={resp} onResult={handleResult} />
                {activeProfileIsSlc ? (
                  <StaffingPanel
                    sessionId={sessionId}
                    onResult={handleResult}
                    resultRevision={resultRevision}
                  />
                ) : (
                  <div className="plan-tool-note">
                    {activeDcContext.label} plans use the {activeDcContext.dc_code} dispatch sequence as
                    reference; SLC relay and direct-doubles staffing do not apply.
                  </div>
                )}
                <WhatWouldSavePanel sessionId={sessionId} resultRevision={resultRevision} onOpenQuestion={openQuestion} />
                <PlanHistoryPanel sessionId={sessionId} resultRevision={resultRevision} />
                <LegacyComparePanel
                  sessionId={sessionId}
                  resultRevision={resultRevision}
                  layout={activeProfileIsSlc ? 'slc' : 'denver'}
                  onOpenQuestion={openQuestion}
                />
              </section>
            )}
          </aside>

          <main id="plan-results" tabIndex={-1} className={`right${!resp || (uploadBusy && !demoRecorded) ? ' right--bg' : ''}`}>
            <h1 className="sr-only">Route optimizer</h1>
            <div className="right-scroll" tabIndex={resp ? undefined : 0}>
            {uploadBusy && !demoRecorded && <RunningOverlay progress={runProgress} dc={selectedProfile} />}
            {resp && (!uploadBusy || demoRecorded) ? (
              <>
                {(() => {
                  const { attention, applied } = splitWarnings(resp.result.warnings);
                  return (
                    <>
                      {attention.length > 0 && (
                        <div className="data-warnings" role="status">
                          <strong>Needs your attention ({attention.length}):</strong>
                          <ul>
                            {attention.map((w, i) => <li key={i}>{w}</li>)}
                          </ul>
                        </div>
                      )}
                      {applied.length > 0 && (
                        <details className="data-applied">
                          <summary>Applied from your files and {acme ? 'operating rules' : "Acme's answers"} ({applied.length})</summary>
                          <ul>
                            {applied.map((w, i) => <li key={i}>{w}</li>)}
                          </ul>
                        </details>
                      )}
                    </>
                  );
                })()}
                <PlanContextStrip result={resp.result} context={activeDcContext} />
                <PlanReadinessBanner result={resp.result} />
                <AssumptionsCard context={activeDcContext} />
                <KpiCards result={resp.result} compareTo={compareTo} />
                <PlanBasis result={resp.result} onOpenQuestion={openQuestion} />
                <CostComparison result={resp.result} sessionId={sessionId} />
                <DownloadsPanel result={resp.result} sessionId={sessionId} />
                <div className="route-board-controls">
                  <span>{activeDcContext.short_label} / {resp.result.commodity_mixing_policy === 'open' ? 'Open co-mingling' : 'Store-specific combo list'}</span>
                  {sessionId && (
                    <button
                      type="button"
                      className={`orderboard-toggle${orderBoardOpen ? ' active' : ''}`}
                      onClick={() => setOrderBoardOpen((v) => !v)}
                      title="Show the raw Routable Order Board the solver consumed"
                    >
                      <ClipboardList size={14} strokeWidth={2} aria-hidden />
                      {orderBoardOpen ? 'Close board' : 'Order Board'}
                    </button>
                  )}
                </div>
                <RouteSummaryTable
                  routes={resp.result.routes}
                  depotCode={resp.result.depot?.location_code}
                  commodityMixingPolicy={resp.result.commodity_mixing_policy}
                  exceptions={resp.result.exceptions}
                  pairedRouteIds={pairedRouteIds}
                  onTogglePaired={sessionId ? handleTogglePaired : undefined}
                  pairedBusy={pairedBusy}
                  selectedRouteId={selectedRouteId}
                  onSelectRoute={(id) => {
                    setSelectedRouteId(id);
                    setDrawerRouteId((prev) => (prev === id ? undefined : id));
                  }}
                  onDropStop={sessionId ? (args) => handleMoveStop({
                    stopLocationCode: args.stopLocationCode,
                    fromRouteId: args.fromRouteId,
                    toRouteId: args.toRouteId,
                  }) : undefined}
                  engineSolve={resp.result.engine_solve}
                  editBusy={moveBusy}
                  onUndoEdit={sessionId ? handleUndoEdit : undefined}
                  onResetEdits={sessionId ? handleResetEdits : undefined}
                />
                <PlanReviewPanel
                  sessionId={sessionId}
                  routes={resp.result.routes}
                  exceptions={resp.result.exceptions}
                  onResult={(result) => handleResult({
                    ...resp,
                    result: result as typeof resp.result,
                  })}
                />
                <OversizeApprovalPanel
                  sessionId={sessionId}
                  opportunities={resp.result.oversize_set_opportunities || []}
                  onResult={(result) => handleResult({
                    ...resp,
                    result: result as typeof resp.result,
                  })}
                />
                {resp.input_context && !resp.input_context.customer_acceptance_ready && (
                  <div className="note" role="status">
                    <strong>Planning assumption:</strong>{' '}
                    {resp.input_context.driver_schedule_source === 'best_case_default'
                      ? resp.input_context.best_case_resources?.applied
                        ? `This plan starts from ${acme ? "Acme's" : "Acme's"} best-case driver counts for ${resp.input_context.best_case_resources.label} (all drivers available) and is not a customer acceptance run.`
                        : 'This plan uses simulated best-case staffing and is not a customer acceptance run.'
                      : 'This plan does not use an uploaded operating-day Driver Schedule and is not a customer acceptance run.'}{' '}
                    Enter the day&apos;s actual staffing, or upload the Driver Schedule for the routing day, before comparing this plan with the current router.
                  </div>
                )}
                {demoRecorded ? (
                  <div className="note" role="status">
                    <strong>Recorded demo plan:</strong> saved from the demo board with straight-line
                    distances, so miles and costs are estimates. Live runs use Azure Maps truck routing.
                  </div>
                ) : resp.distance_source === 'haversine_fallback' && (
                  <div className="note">
                    Distance fallback: this run used straight-line distances.
                    Set <code>AZURE_MAPS_KEY</code> in the backend to enable
                    truck-routed mileage.
                  </div>
                )}
              </>
            ) : uploadBusy && !demoRecorded ? null : (
              <WelcomeCard profile={selectedProfile} />
            )}
            </div>
          </main>
          <RouteDetailDrawer
            route={drawerRoute}
            depot={resp?.result.depot}
            dcProfileId={activeDcContext.profile_id}
            commodityMixingPolicy={resp?.result.commodity_mixing_policy}
            allRoutes={resp?.result.routes ?? []}
            exceptions={resp?.result.exceptions}
            onClose={() => {
              setDrawerRouteId(undefined);
              setSelectedRouteId(undefined);
            }}
            onMoveStop={sessionId ? (args: StopMoveArgs) =>
              handleMoveStop({
                ...args,
                fromRouteId: drawerRouteId!,
              }) : undefined}
            onChangeTrailer={sessionId ? handleChangeTrailer : undefined}
            onAcceptFinding={sessionId ? handleDrawerAcceptFinding : undefined}
            onClearFinding={sessionId ? handleDrawerClearFinding : undefined}
            busy={moveBusy}
            sessionId={sessionId}
            releaseReady={resp?.result.readiness?.release_ready ?? false}
            selectedStopCode={selectedStopCode}
            onSelectStop={setSelectedStopCode}
            onApplyFix={sessionId ? handleRouteFix : undefined}
            agentPanel={drawerRoute && resp ? (
              <ChatInterface
                key={`route-chat-${drawerRoute.route_id}`}
                variant="route"
                announceResults={false}
                sessionId={sessionId}
                result={resp}
                onResult={handleResult}
                activeMcp={activeMcp}
                uiContext={{
                  selectedRouteId: drawerRoute.route_id,
                  selectedStopCode,
                  lastMove,
                }}
              />
            ) : undefined}
          />
          <OrderBoardDrawer
            sessionId={sessionId}
            open={orderBoardOpen}
            onClose={() => setOrderBoardOpen(false)}
            onPickDestination={(code, temperatureGroup) => {
              // Prefer the route carrying this order's temperature block. A
              // store may appear on separate Fresh/Frozen/Grocery routes, so
              // selecting the first route by store alone can focus the wrong load.
              if (!resp) return;
              const storeRoutes = resp.result.routes.filter((r) =>
                r.stops.some((s) => s.location_code === code),
              );
              const hit = storeRoutes.find((r) =>
                r.stops.some(stop => stop.location_code === code && stop.orders?.some(order => order.temperature_group === temperatureGroup))
                  || routeCarriesTemperature(r.temperature_group, temperatureGroup),
              ) ?? storeRoutes[0];
              if (hit) {
                setSelectedRouteId(hit.route_id);
                setDrawerRouteId(hit.route_id);
                setSelectedStopCode(code);
              }
            }}
          />
        </div>
      )}

      {tab === 'demo' && (
        <main className="single-pane">
          <Suspense fallback={<p role="status">Loading demo...</p>}>
            <DemoPage script={fleetDemo} onStart={startDemo} />
          </Suspense>
        </main>
      )}

      {tab === 'questions' && (
        <main className="single-pane single-pane--wide">
          <Suspense fallback={<p role="status">Loading questions...</p>}><OpenQuestionsPage /></Suspense>
        </main>
      )}

      {tab === 'activity' && (
        <main className="single-pane">
          <Suspense fallback={<p role="status">Loading activity...</p>}><ActivityPage /></Suspense>
        </main>
      )}

      {tab === 'architecture' && (
        <main className="single-pane">
          <Suspense fallback={<p role="status">Loading architecture...</p>}><ArchitecturePage /></Suspense>
        </main>
      )}

      {tab === 'guide' && (
        <main className="single-pane">
          <Suspense fallback={<p role="status">Loading guide...</p>}><GuidePage /></Suspense>
        </main>
      )}

      {tab === 'changelog' && (
        <main className="single-pane">
          <Suspense fallback={<p role="status">Loading changelog...</p>}>
            <ChangelogPage lastSeen={seenVersion} onSeen={setSeenVersion} onOpenQuestion={openQuestion} />
          </Suspense>
        </main>
      )}

      <footer>
        <span>{acme ? 'Acme Retail Group' : 'Acme Retail Group'} — {activeDcContext.short_label} Logistics Planning</span>
        <span className="footer-right">
          <span
            className="build-stamp"
            title={`Built ${__BUILD_TIME__}`}
            aria-label={`Version ${__APP_VERSION__}, build ${__BUILD_SHA__}, ${__BUILD_TIME__}`}
          >
            {__APP_VERSION__} · build {__BUILD_SHA__}
          </span>
        </span>
      </footer>
      {demo && (
        <Suspense fallback={null}>
          <DemoRunner
            key={demo.key}
            script={fleetDemo}
            speed={demo.speed}
            mode={demo.mode}
            onExit={endDemo}
            onRestart={() => startDemo({ speed: demo.speed, mode: demo.mode })}
          />
        </Suspense>
      )}
    </div>
    </DemoBridgeContext.Provider>
  );
}
