import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { Boxes, CalendarDays, FileSpreadsheet, Flag, MapPinned, PackageMinus, SlidersHorizontal, Tags, Truck } from 'lucide-react';
import InfoTip from './InfoTip';
import { parseFiles, optimizeAsync, fetchDemoBoard, fetchSyntheticBoardFile, syntheticBoardDownloadUrl, type BaselineOverrides, type OptimizeProgress, type RunChoices } from '../services/apiClient';
import { FALLBACK_DC_PROFILES } from '../services/apiClient';
import { useDemoAction, useDemoBridge } from '../demo/bridge';
import { layoverStoresToSend, readStoreNumbers, sameStores } from '../utils/layoverStores';
import { figureProblem, figureToSend, formatFigure, readFigure } from '../utils/truckLimits';
import { isAcmeMode, scrubBrandText } from '../utils/brandMode';
import type { CommodityGroup, DcProfile, OptimizeResponse, UnresolvedCommodity } from '../types';

interface Props {
  onResult: (r: OptimizeResponse) => void;
  onSession: (sid: string) => void;
  profiles?: DcProfile[];
  selectedProfileId?: string;
  onSelectedProfileIdChange?: (profileId: string) => void;
  /** Called whenever the upload+optimize pipeline starts / stops so the
   *  parent can swap the welcome card for a full-pane running overlay. */
  onBusyChange?: (busy: boolean) => void;
  onProgress?: (progress: OptimizeProgress) => void;
  /** Whether any question in the loaded catalog is a working assumption. The
   *  switch below only exists then; without one the run sends no choice and
   *  the backend keeps its default. */
  workingAssumptionsAvailable?: boolean;
  /** Whether the run may plan on working assumptions; Off uses confirmed rules only. */
  workingAssumptions?: boolean;
  onWorkingAssumptionsChange?: (on: boolean) => void;
}

/** A choice the parent may keep (so it survives leaving the tab) or the panel keeps itself. */
function useKeptChoice<T>(kept: T | undefined, initial: T, onChange?: (next: T) => void): [T, (next: T) => void] {
  const [own, setOwn] = useState(initial);
  return [kept ?? own, (next) => { setOwn(next); onChange?.(next); }];
}

/** The groups a router may name for a commodity code the DC has no group for. */
const COMMODITY_GROUP_OPTIONS: { value: CommodityGroup; label: string }[] = [
  { value: 'fresh', label: 'Fresh (cooler 34 to 38 F)' },
  { value: 'frozen', label: 'Frozen' },
  { value: 'grocery', label: 'Grocery (dry)' },
];

const SYNTHETIC_SAMPLE_BOARDS: {
  id: string;
  dc: 'slc' | 'denver';
  label: string;
  detail: string;
  files: string[];
}[] = [
  {
    id: 'slc-fresh-dispatch',
    dc: 'slc',
    label: 'Mountain West Fresh',
    detail: '25 stores · 5 states',
    files: ['slc-fresh-dispatch.xlsx'],
  },
  {
    id: 'slc-regional-network',
    dc: 'slc',
    label: 'Full Regional Network',
    detail: '52 stores · Relays & LCVs',
    files: ['slc-regional-network.xlsx'],
  },
  {
    id: 'slc-holiday-surge',
    dc: 'slc',
    label: 'Holiday Peak Surge',
    detail: '38 stores · Heavy cube/wt',
    files: ['slc-holiday-surge.xlsx'],
  },
  {
    id: 'denver-fresh-express',
    dc: 'denver',
    label: 'Night Fresh + 08:00 Express',
    detail: '34 stores + 4 Express stops',
    files: ['denver-fresh-express_12.2.26.xlsx'],
  },
  {
    id: 'denver-grocery-frozen',
    dc: 'denver',
    label: 'Grocery + Frozen Wave',
    detail: '2 boards · Nose-load bulkhead',
    files: ['denver-grocery_12.2.26.xlsx', 'denver-frozen_12.2.26.xlsx'],
  },
];
interface PendingNaming {
  parsed: any;
  unresolved: UnresolvedCommodity[];
  traffic?: 'live' | 'off';
}

/**
 * Upload panel — Acme planning inputs:
 *   * Routable Order Board(s) (one or many `.xlsx` workbooks, merged server-side)
 *   * Restrictions & Locations workbook
 *   * Driver Schedule workbook
 *
 * The canonical 3-file legacy path was removed 2026-06-04 — the customer
 * always brings the Acme format, so the toggle was dead weight.
 *
 * Revised operating workbooks can be applied after the solve from the plan
 * tools, keeping the initial run focused on orders + reference data.
 */
export default function FileUpload({
  onResult,
  onSession,
  profiles = FALLBACK_DC_PROFILES.profiles,
  selectedProfileId = FALLBACK_DC_PROFILES.default_profile,
  onSelectedProfileIdChange,
  onBusyChange,
  onProgress,
  workingAssumptionsAvailable = false,
  workingAssumptions,
  onWorkingAssumptionsChange,
}: Props) {
  const [orderBoards, setOrderBoards] = useState<File[]>([]);
  const [reference, setReference] = useState<File | null>(null);
  const [referenceFiles, setReferenceFiles] = useState<File[]>([]);
  // Defaults to ON — the built-in SLC Restrictions & Locations workbook and
  // Store Trailer Restrictions are the approved defaults for current SLC runs.
  // Unticking reveals the file picker so they can drop in a newer reference.
  const [useDefaultReference, setUseDefaultReference] = useState(true);
  const [driverSchedule, setDriverSchedule] = useState<File | null>(null);
  const [useDefaultDriverSchedule, setUseDefaultDriverSchedule] = useState(true);
  const [deliverySchedule, setDeliverySchedule] = useState<File | null>(null);
  const [runCommodity, setRunCommodity] = useState<'auto' | 'fresh' | 'frozen' | 'grocery'>('auto');
  const [deliveryDay, setDeliveryDay] = useState<'auto' | 'sun' | 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat'>('auto');
  const [leaveOutNotDue, setLeaveOutNotDue] = useState(false);
  const [includeStores, setIncludeStores] = useState('');
  // Denver: the stores that always lay over for this run. Null until the router types one, so the
  // DC's standing list applies; it is not kept between visits, so a stale list never carries into a run.
  const [layoverStoresText, setLayoverStoresText] = useState<string | null>(null);
  // Denver: plan the stores whose only Grocery freight is GR50 cross-dock. Off holds them out of the plan, the
  // default, so a run starts from what the legacy router's routed Grocery files carry.
  const [planCrossdockOnly, setPlanCrossdockOnly] = useState(false);
  // Denver: the cube and weight to plan a 53' to for this run. Blank takes the DC's figure (1,850 cube, 44,000 lb); like the
  // layover list, they are not kept between visits.
  const [truckCubeText, setTruckCubeText] = useState('');
  const [truckWeightText, setTruckWeightText] = useState('');
  const [firstRouteNumber, setFirstRouteNumber] = useState('');
  const [commodityMixingPolicy, setCommodityMixingPolicy] = useState<'open' | 'bulkhead'>('open');
  const [costModel, setCostModel] = useState<'legacy' | 'per_minute'>('per_minute');
  const [drivePerMinute, setDrivePerMinute] = useState('');
  const [nonDrivePerMinute, setNonDrivePerMinute] = useState('');
  const [fixedPerTrip, setFixedPerTrip] = useState('');
  // Optional pre-parse baseline knobs. Each field stays as a free-text
  // string so the user can clear it without us coercing a 0. We only ship
  // values that parse as a non-negative number; blanks fall through and
  // the backend keeps the workbook default.
  const [costPerMile, setCostPerMile] = useState<string>('');
  const [costPerStop, setCostPerStop] = useState<string>('');
  const [fixedCostPerRoute, setFixedCostPerRoute] = useState<string>('');
  const [maxDriverHours, setMaxDriverHours] = useState<string>('');
  // Working assumptions default to On, where that switch exists.
  const [assumptionsOn, setAssumptionsOn] = useKeptChoice<boolean>(workingAssumptions, true, onWorkingAssumptionsChange);
  // Hidden file input we trigger from the "+ Add another file" button so the
  // user can pick a fresh batch without the native picker replacing what
  // they already chose. New picks get merged + deduped into the existing list.
  const robAddRef = useRef<HTMLInputElement>(null);

  const [busy, setBusy] = useState(false);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // After Parse, a DC that stops for an unknown commodity code lists the codes here and the run waits until each has a
  // group; no group is chosen for the router.
  const [pending, setPending] = useState<PendingNaming | null>(null);
  const [groupChoices, setGroupChoices] = useState<Record<string, CommodityGroup>>({});
  const unnamedCodes = pending ? pending.unresolved.filter((item) => !groupChoices[item.code]).length : 0;
  const demo = useDemoBridge();
  // A panel that was replaced mid-run (for example when a demo exits) must
  // not push its late result into the plan the user has returned to.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const selectedProfile = profiles.find((profile) => profile.id === selectedProfileId) ?? profiles[0];
  const isSlc = selectedProfile.id === 'slc';
  const supportsSchedule = selectedProfile.features.driver_schedule_upload;
  const supportsComboList = selectedProfile.features.combo_list;
  const standingLayoverStores = selectedProfile.layover_stores ?? [];
  const hasLayoverStores = standingLayoverStores.length > 0;
  const crossdockOnly = selectedProfile.crossdock_only ?? null;
  const truckLimits = selectedProfile.truck_limits ?? null;
  const truckCubeProblem = truckLimits ? figureProblem(truckCubeText, 'cube', truckLimits.cube_range) : null;
  const truckWeightProblem = truckLimits ? figureProblem(truckWeightText, 'weight', truckLimits.weight_range) : null;
  const ownCube = truckLimits && !truckCubeProblem ? readFigure(truckCubeText) : null;
  const ownWeight = truckLimits && !truckWeightProblem ? readFigure(truckWeightText) : null;
  const truckCubeIsOwn = truckLimits !== null && ownCube !== null && ownCube !== truckLimits.max_cube;
  const truckWeightIsOwn = truckLimits !== null && ownWeight !== null && ownWeight !== truckLimits.max_weight_lbs;
  // One click to the confirmed cube only helps where the DC's standing cube is not already it.
  const offersConfirmedCube = truckLimits !== null && truckLimits.max_cube !== truckLimits.confirmed_cube && ownCube !== truckLimits.confirmed_cube;
  const hasTypedFigure = truckCubeText !== '' || truckWeightText !== '';
  const layoverText = layoverStoresText ?? standingLayoverStores.join(', ');
  const typedLayover = readStoreNumbers(layoverText);
  const layoverIsStanding = layoverStoresText === null
    || (typedLayover.invalid.length === 0 && sameStores(typedLayover.codes, standingLayoverStores));
  const referenceReady = isSlc
    ? (!!reference || useDefaultReference)
    : (useDefaultReference || referenceFiles.length > 0);

  // Bubble busy up so the parent can replace the welcome card with a
  // big running overlay (logo + progress bar) while we work.
  useEffect(() => {
    onBusyChange?.(busy);
  }, [busy, onBusyChange]);

  const ready = orderBoards.length > 0 && referenceReady;

  /** Merge new picks with the existing ROB list. Dedupes by (name, size)
   *  so the same workbook can't sneak in twice if the user re-clicks the
   *  picker. */
  function mergeOrderBoards(picks: File[]) {
    if (picks.length === 0) return;
    setPending(null);
    setOrderBoards((prev) => {
      const key = (f: File) => `${f.name}::${f.size}`;
      const seen = new Set(prev.map(key));
      const merged = [...prev];
      for (const f of picks) {
        if (!seen.has(key(f))) {
          merged.push(f);
          seen.add(key(f));
        }
      }
      return merged;
    });
  }

  function removeOrderBoard(idx: number) {
    setPending(null);
    setOrderBoards((prev) => prev.filter((_, i) => i !== idx));
  }

  function mergeReferenceFiles(picks: File[]) {
    if (picks.length === 0) return;
    setReferenceFiles((prev) => {
      const key = (f: File) => `${f.name}::${f.size}`;
      const seen = new Set(prev.map(key));
      const merged = [...prev];
      for (const f of picks) {
        if (!seen.has(key(f))) {
          merged.push(f);
          seen.add(key(f));
        }
      }
      return merged;
    });
  }

  function switchProfile(profileId: string) {
    onSelectedProfileIdChange?.(profileId);
    setErr(null);
    setPending(null);
    setReference(null);
    setReferenceFiles([]);
    setUseDefaultReference(true);
    setDriverSchedule(null);
    setUseDefaultDriverSchedule(true);
    setDeliverySchedule(null);
    setRunCommodity('auto');
    setDeliveryDay('auto');
    setLeaveOutNotDue(false);
    setIncludeStores('');
    setLayoverStoresText(null);
    setPlanCrossdockOnly(false);
    setCommodityMixingPolicy('open');
    setDrivePerMinute('');
    setNonDrivePerMinute('');
    setFixedPerTrip('');
  }

  async function go(options: { autoConfirm?: boolean; traffic?: 'live' | 'off' } = {}) {
    if (!ready) {
      demo?.emit('run:failed', 'The order board is not ready to run.');
      return;
    }
    setBusy(true);
    demo?.emit('run:started');
    onProgress?.({ status: 'running', stage: 'parsing', elapsedSeconds: 0 });
    setErr(null);
    try {
      const baseline = collectBaseline({
        costPerMile: costModel === 'legacy' ? costPerMile : '',
        costPerStop: costModel === 'legacy' ? costPerStop : '',
        fixedCostPerRoute: costModel === 'legacy' ? fixedCostPerRoute : '',
        maxDriverHours,
      });
      const parsed = await parseFiles({
        orderBoard: orderBoards,
        reference: isSlc ? reference ?? undefined : undefined,
        files: !isSlc ? referenceFiles : undefined,
        useDefaultReference: isSlc ? (!reference && useDefaultReference) : useDefaultReference,
        driverSchedule: supportsSchedule ? driverSchedule ?? undefined : undefined,
        useDefaultDriverSchedule: supportsSchedule ? (!driverSchedule && useDefaultDriverSchedule) : undefined,
        deliverySchedule: isSlc ? deliverySchedule ?? undefined : undefined,
        runCommodity: isSlc && runCommodity !== 'auto' ? runCommodity : undefined,
        deliveryDay: isSlc && deliveryDay !== 'auto' ? deliveryDay : undefined,
        scheduleMode: isSlc ? (leaveOutNotDue ? 'leave_out' : 'flag') : undefined,
        includeStores: isSlc && includeStores.trim() ? includeStores.trim() : undefined,
        firstRouteNumber: isSlc ? firstRouteNumberValue(firstRouteNumber) : undefined,
        layoverStores: layoverStoresToSend(layoverStoresText, standingLayoverStores),
        crossdockOnlyStores: crossdockOnly && planCrossdockOnly ? 'plan' : undefined,
        truckCube: truckLimits ? figureToSend(truckCubeText, 'cube', truckLimits.max_cube, truckLimits.cube_range) : undefined,
        truckWeightLbs: truckLimits ? figureToSend(truckWeightText, 'weight', truckLimits.max_weight_lbs, truckLimits.weight_range) : undefined,
        commodityMixingPolicy: supportsComboList ? commodityMixingPolicy : 'open',
        costModel,
        costCenter: selectedProfile.cost_center,
        dcProfile: selectedProfile.id,
        drivePerMinute: costModel === 'per_minute' ? rateValue(drivePerMinute) : undefined,
        nonDrivePerMinute: costModel === 'per_minute' ? rateValue(nonDrivePerMinute) : undefined,
        fixedPerTrip: costModel === 'per_minute' ? rateValue(fixedPerTrip) : undefined,
        baseline,
      });
      const unresolved: UnresolvedCommodity[] = parsed.unresolved_commodities ?? [];
      if (unresolved.length > 0 && !options.autoConfirm) {
        // A DC that stops for a commodity code it has no group for does not plan until a router names each.
        setPending({ parsed, unresolved, traffic: options.traffic });
        setGroupChoices({});
        return;
      }
      onSession(parsed.session_id);
      onProgress?.({ status: 'queued', stage: 'queued', elapsedSeconds: 0 });
      // The guided demo has no router to ask, so it plans such a code as Fresh, as every run did before the stop.
      const demoGroups: Record<string, CommodityGroup> | undefined = unresolved.length > 0
        ? Object.fromEntries(unresolved.map((item) => [item.code, 'fresh' as const]))
        : undefined;
      await planParsed(parsed, options, demoGroups);
    } catch (e: any) {
      const message = String(e.message || e);
      if (!mounted.current) return;
      setErr(message);
      demo?.emit('run:failed', message);
    } finally {
      setBusy(false);
      setElapsed(null);
    }
  }

  /** The router has named every unknown commodity code: plan the session that was parsed. */
  async function continueRun() {
    if (!pending || unnamedCodes > 0) return;
    const { parsed, traffic } = pending;
    setBusy(true);
    demo?.emit('run:started');
    setErr(null);
    try {
      onSession(parsed.session_id);
      onProgress?.({ status: 'queued', stage: 'queued', elapsedSeconds: 0 });
      await planParsed(parsed, { traffic }, groupChoices);
    } catch (e: any) {
      const message = String(e.message || e);
      if (!mounted.current) return;
      setErr(message);
      demo?.emit('run:failed', message);
    } finally {
      setBusy(false);
      setElapsed(null);
    }
  }

  /** Confirm what the parse holds out of the run, then plan the parsed session. `commodityGroups` names the codes a DC would otherwise stop for. */
  async function planParsed(
    parsed: any,
    options: { autoConfirm?: boolean; traffic?: 'live' | 'off' },
    commodityGroups?: Record<string, CommodityGroup>,
  ) {
    const confirmRun = (message: string) => options.autoConfirm || window.confirm(message);
    const held = parsed.run_setup?.held;
    if (held?.lines > 0) {
      const reasons = Object.values(held.by_reason ?? {})
        .map((reason: any) => `${reason.label}: ${reason.lines} line${reason.lines === 1 ? '' : 's'} / ${reason.store_count} store${reason.store_count === 1 ? '' : 's'}`)
        .join('\n');
      const ok = confirmRun(
        `${held.lines} line${held.lines === 1 ? '' : 's'} across ${held.store_count} store${held.store_count === 1 ? '' : 's'} will be held out of this run.\n\n` +
        `${reasons || 'Held by run setup filters.'}\n\n` +
        `Continue to optimize the remaining freight?`
      );
      if (!ok) {
        setBusy(false);
        demo?.emit('run:failed', 'The run was cancelled.');
        return;
      }
    }

    const pf = parsed.matrix_preflight;
    if (pf?.exceeds_cap) {
      const ok = confirmRun(
        `Heads up: this run has ${pf.matrix_locations} unique stops (DC + destinations), ` +
        `which is over the Azure Maps live-traffic cap of ${pf.azure_maps_cap} per run.\n\n` +
        `Strict routing will stop if truck-routed distance evidence is unavailable. ` +
        `It will not substitute estimated mileage for a dispatch-ready plan.\n\n` +
        `Continue?`
      );
      if (!ok) {
        setBusy(false);
        demo?.emit('run:failed', 'The run was cancelled.');
        return;
      }
    }

    // Without a working assumption in the catalog there is no switch, so the
    // run says nothing about it and the backend keeps its default. The search
    // depth is the backend's own setting (Thorough on the deployed site).
    const runChoices: RunChoices = workingAssumptionsAvailable
      ? { workingAssumptions: assumptionsOn ? 'on' : 'off' }
      : {};
    const r = await optimizeAsync(
      {
        sessionId: parsed.session_id,
        traffic: options.traffic ?? 'live',
        ...runChoices,
        ...(commodityGroups ? { commodityGroups } : {}),
      },
      (progress) => { setElapsed(progress.elapsedSeconds); onProgress?.(progress); },
    );
    if (!mounted.current) return;
    setPending(null);
    onResult(r);
    demo?.emit('run:done', r);
  }

  // Guided demo (Demo tab): the same controls a router uses, driven by the demo script.
  // Demo runs skip live traffic so the truck matrix is cached for a week.
  const goRef = useRef(go);
  goRef.current = go;
  useDemoAction('upload.selectDc', (profileId) => {
    if (typeof profileId === 'string' && profileId !== selectedProfile.id) switchProfile(profileId);
  });
  useDemoAction('upload.loadBoard', async () => {
    const board = await fetchDemoBoard();
    setErr(null);
    setOrderBoards([board]);
    return { name: board.name, size: board.size };
  });
  useDemoAction('upload.run', () => {
    void goRef.current({ autoConfirm: true, traffic: 'off' });
  });

  return (
    <div className="upload">
      <PhaseHead number={1} title="Orders" hint="Pick the DC and load its boards" />
      <section className="upload-step upload-step--dc" aria-labelledby="dc-picker-title">
        <div className="upload-step-head">
          <span className="upload-step-num">1</span>
          <div>
            <h4 id="dc-picker-title">Distribution center</h4>
            <p>Sets the reference data, rules and rates for the next run.</p>
          </div>
        </div>
        <div
          className="dc-segmented"
          role="radiogroup"
          aria-label="Distribution center"
          data-demo="dc-picker"
          style={{
            '--dc-count': profiles.length,
            '--dc-index': Math.max(0, profiles.findIndex((profile) => profile.id === selectedProfile.id)),
          } as CSSProperties}
        >
          <span className="dc-segmented-indicator" aria-hidden />
          {profiles.map((profile) => {
            const active = selectedProfile.id === profile.id;
            const meta = `${profile.dc_code} · ${profile.program}`;
            return (
              <button
                key={profile.id}
                type="button"
                role="radio"
                aria-checked={active}
                aria-label={`${profile.short_label} · ${meta}`}
                className={`dc-segment${active ? ' active' : ''}`}
                disabled={busy}
                onClick={() => switchProfile(profile.id)}
              >
                <span className="dc-segment-name">{profile.label}</span>
                <span className="dc-segment-meta">{meta}</span>
              </button>
            );
          })}
        </div>
        <p className="dc-picker-detail">{[selectedProfile.site, selectedProfile.equipment_summary].filter(Boolean).join(' · ')}</p>
      </section>

      <div className="upload-rob upload-rob--orders" data-demo="order-board">
        <div className="upload-rob-head">
          <span className="upload-step-num">2</span>
          <span className="upload-rob-label">
            Routable Order Board (XLSX)
            <span className="upload-rob-sublabel">one or several — they'll be merged</span>
          </span>
        </div>

        {orderBoards.length === 0 ? (
          <label className="upload-rob-empty upload-dropzone">
            <span className="upload-rob-empty-icon" aria-hidden>
              <FileSpreadsheet size={19} strokeWidth={1.9} />
            </span>
            <input
              className="upload-dropzone-input"
              type="file"
              accept=".xlsx"
              multiple
              disabled={busy}
              aria-label="Choose Routable Order Board files"
              onChange={(e) => {
                mergeOrderBoards(Array.from(e.target.files || []));
                // Reset value so re-picking the same file re-fires onChange.
                e.target.value = '';
              }}
            />
            <span className="upload-dropzone-title">Drop order boards here</span>
            <span className="upload-rob-empty-text">
              or click to choose one or more .xlsx files
            </span>
          </label>
        ) : (
          <ul className="upload-rob-list">
            {orderBoards.map((f, i) => (
              <li key={`${f.name}-${f.size}-${i}`} className="upload-rob-item">
                <span className="upload-rob-icon" aria-hidden>📄</span>
                <span className="upload-rob-name" title={f.name}>{f.name}</span>
                <span className="upload-rob-size">{formatBytes(f.size)}</span>
                <button
                  type="button"
                  className="upload-rob-remove"
                  onClick={() => removeOrderBoard(i)}
                  disabled={busy}
                  aria-label={`Remove ${f.name}`}
                  title="Remove this file"
                >×</button>
              </li>
            ))}
          </ul>
        )}

        {/* Hidden picker we trigger from the "+ Add another file" button.
            Lives outside the conditional above so re-renders don't blow
            the ref away while picking. */}
        <input
          ref={robAddRef}
          type="file"
          accept=".xlsx"
          multiple
          style={{ display: 'none' }}
          onChange={(e) => {
            mergeOrderBoards(Array.from(e.target.files || []));
            e.target.value = '';
          }}
        />

        {orderBoards.length > 0 && (
          <div className="upload-rob-actions">
            <button
              type="button"
              className="upload-rob-add"
              onClick={() => robAddRef.current?.click()}
              disabled={busy}
            >
              + Add another file
            </button>
            <span className="upload-rob-count">
              {orderBoards.length} file{orderBoards.length === 1 ? '' : 's'}
              {orderBoards.length > 1 ? ' — will be merged into one run' : ''}
            </span>
          </div>
        )}

        <div className="upload-sample-boards" aria-label="Synthetic sample order boards">
          <span className="upload-sample-boards-label">Or try a synthetic board:</span>
          <div className="upload-sample-boards-row">
            {SYNTHETIC_SAMPLE_BOARDS.filter((b) => b.dc === (isSlc ? 'slc' : 'denver')).map((board) => (
              <div key={board.id} className="upload-sample-chip-group">
                <button
                  type="button"
                  className="upload-sample-chip"
                  disabled={busy}
                  title={`Load synthetic sample (${board.detail})`}
                  onClick={async () => {
                    setErr(null);
                    try {
                      const loaded = await Promise.all(board.files.map((fname) => fetchSyntheticBoardFile(fname)));
                      setOrderBoards(loaded);
                    } catch (e) {
                      setErr(e instanceof Error ? e.message : 'Could not load synthetic sample board.');
                    }
                  }}
                >
                  <strong>{board.label}</strong>
                  <span>{board.detail}</span>
                </button>
                <a
                  className="upload-sample-dl"
                  href={syntheticBoardDownloadUrl(board.files[0])}
                  download={board.files[0]}
                  title={`Download ${board.files[0]} template`}
                  aria-label={`Download ${board.label} Excel template`}
                >
                  ↓ .xlsx
                </a>
              </div>
            ))}
          </div>
        </div>
      </div>

      {selectedProfile.sessions.length > 0 && (
        <div className="dc-session-hint" role="note">
          <span className="dc-session-hint-title">Upload one session at a time</span>
          <ul className="dc-session-list">
            {selectedProfile.sessions.map((session) => (
              <li key={session.id}>
                <strong>{session.label}</strong>
                <span>{Array.isArray(session.boards) ? session.boards.join(' + ') : session.boards}</span>
                <em>{session.dispatch}</em>
              </li>
            ))}
          </ul>
        </div>
      )}

      <PhaseHead number={2} title="Confirm assumptions" hint="Reference data, staffing, rules and costs" />

      {/* Restrictions & Locations picker — mirrors the ROB framed/dashed look,
          but single-file only. Renders the chip the same way the ROB list
          does so the two sections feel like one consistent pattern.
          Defaults to the built-in SLC reference and store trailer restrictions;
          untick to upload a different reference. An explicit upload overrides
          the bundled reference package. */}
      <div className="upload-rob upload-rob--reference">
        <div className="upload-rob-head">
          <span className="upload-step-num">3</span>
          <span className="upload-rob-label">
            {isSlc ? 'Restrictions & Locations (XLSX)' : 'Reference data (XLSX)'}
            <span className="upload-rob-sublabel">
              {isSlc
                ? reference
                  ? 'one file'
                  : useDefaultReference
                    ? 'using default'
                    : 'one file'
                : useDefaultReference
                  ? `${referenceFiles.length > 0 ? `${referenceFiles.length} override file${referenceFiles.length === 1 ? '' : 's'} + ` : ''}using default`
                  : `${referenceFiles.length || 'no'} file${referenceFiles.length === 1 ? '' : 's'}`}
            </span>
          </span>
        </div>

        <label className="upload-default-toggle" title={isSlc ? 'Use the approved SLC Restrictions & Locations workbook plus Store Trailer Restrictions. Untick to upload a different reference.' : 'Use the packaged Denver store list, delivery windows, and DC 05 dispatch sequence. Uploaded workbooks override matching components.'}>
          <input
            type="checkbox"
            checked={isSlc ? (useDefaultReference && !reference) : useDefaultReference}
            disabled={busy || (isSlc && !!reference)}
            onChange={(e) => {
              setUseDefaultReference(e.target.checked);
              if (e.target.checked && isSlc) setReference(null);
            }}
          />
          <span>
            Use default
            <span className="upload-default-toggle-sub">
              {selectedProfile.default_reference.label}
            </span>
          </span>
        </label>

        {isSlc ? (!reference ? (
          useDefaultReference ? (
            <ul className="upload-rob-list">
              <li
                className="upload-rob-item upload-rob-item-default"
                title={selectedProfile.default_reference.detail}
              >
                <span className="upload-rob-icon" aria-hidden>
                  <MapPinned size={17} strokeWidth={2} />
                </span>
                <span className="upload-rob-name">{selectedProfile.default_reference.label}</span>
                <span className="upload-rob-size">default</span>
              </li>
            </ul>
          ) : (
            <label className="upload-rob-empty upload-dropzone upload-dropzone--compact">
              <input
                className="upload-dropzone-input"
                type="file"
                accept=".xlsx"
                disabled={busy}
                aria-label="Choose the Restrictions & Locations workbook"
                onChange={(e) => {
                  setReference(e.target.files?.[0] || null);
                  e.target.value = '';
                }}
              />
              <span className="upload-rob-empty-text">
                Drop or choose the Restrictions &amp; Locations .xlsx
              </span>
            </label>
          )
        ) : (
          <ul className="upload-rob-list">
            <li className="upload-rob-item">
              <span className="upload-rob-icon" aria-hidden>📄</span>
              <span className="upload-rob-name" title={reference.name}>{reference.name}</span>
              <span className="upload-rob-size">{formatBytes(reference.size)}</span>
              <button
                type="button"
                className="upload-rob-remove"
                onClick={() => setReference(null)}
                disabled={busy}
                aria-label={`Remove ${reference.name}`}
                title="Remove this file"
              >×</button>
            </li>
          </ul>
        )) : (
          <>
            {useDefaultReference && (
              <ul className="upload-rob-list">
                <li className="upload-rob-item upload-rob-item-default" title={selectedProfile.default_reference.detail}>
                  <span className="upload-rob-icon" aria-hidden>
                    <MapPinned size={17} strokeWidth={2} />
                  </span>
                  <span className="upload-rob-name">{selectedProfile.default_reference.label}</span>
                  <span className="upload-rob-size">default</span>
                </li>
              </ul>
            )}
            {referenceFiles.length > 0 && (
              <ul className="upload-rob-list upload-reference-overrides">
                {referenceFiles.map((f, i) => (
                  <li key={`${f.name}-${f.size}-${i}`} className="upload-rob-item">
                    <span className="upload-rob-icon" aria-hidden>📄</span>
                    <span className="upload-rob-name" title={f.name}>{f.name}</span>
                    <span className="upload-rob-size">{formatBytes(f.size)}</span>
                    <button
                      type="button"
                      className="upload-rob-remove"
                      onClick={() => setReferenceFiles((prev) => prev.filter((_, idx) => idx !== i))}
                      disabled={busy}
                      aria-label={`Remove ${f.name}`}
                      title="Remove this file"
                    >×</button>
                  </li>
                ))}
              </ul>
            )}
            <label className="upload-rob-empty upload-dropzone upload-dropzone--compact">
              <input
                className="upload-dropzone-input"
                type="file"
                accept=".xlsx"
                multiple
                disabled={busy}
                aria-label={`Add ${selectedProfile.label} reference workbooks`}
                onChange={(e) => {
                  mergeReferenceFiles(Array.from(e.target.files || []));
                  e.target.value = '';
                }}
              />
              <span className="upload-rob-empty-text">
                {scrubBrandText(useDefaultReference
                  ? 'Optional: drop a newer store list, Legacy Router schedule or routing sequence to replace that part'
                  : 'Drop the store list and Legacy Router schedule (routing sequence optional)')}
              </span>
            </label>
          </>
        )}
      </div>

      <div className="upload-rob upload-rob--schedule">
        <div className="upload-rob-head">
          <span className="upload-step-num">4</span>
          <span className="upload-rob-label">
            {supportsSchedule ? 'Driver Schedule (XLSX)' : 'Run settings'}
            <span className="upload-rob-sublabel">
              {supportsSchedule
                ? driverSchedule ? 'one file' : useDefaultDriverSchedule ? 'using best-case default' : 'one file'
                : 'DC 05 sequence'}
            </span>
          </span>
        </div>

        {supportsSchedule ? (
        <>
        <label className="upload-default-toggle" title={scrubBrandText("Start relay turns and area doubles drivers from Acme's best-case driver resources (received 9/25, revised 9/30) for the run's delivery day and commodity. All known stores stay combo-eligible. Edit Daily staffing or upload the day's Driver Schedule for actual staffing.")}>
          <input
            type="checkbox"
            checked={useDefaultDriverSchedule && !driverSchedule}
            disabled={busy || !!driverSchedule}
            onChange={(e) => {
              setUseDefaultDriverSchedule(e.target.checked);
              if (e.target.checked) setDriverSchedule(null);
            }}
          />
          <span>
            Use best-case staffing
            <span className="upload-default-toggle-sub">Acme best-case driver counts · by delivery day</span>
          </span>
        </label>

        {!driverSchedule ? (
          useDefaultDriverSchedule ? (
            <ul className="upload-rob-list">
              <li className="upload-rob-item upload-rob-item-default" title="Relay turns and area doubles drivers if all drivers are available, by delivery day and commodity. Without a delivery day and commodity the counts stay simulated.">
                <span className="upload-rob-icon" aria-hidden>
                  <CalendarDays size={17} strokeWidth={2} />
                </span>
                <span className="upload-rob-name">Acme best-case driver resources</span>
                <span className="upload-rob-size">9/25</span>
              </li>
            </ul>
          ) : (
            <label className="upload-rob-empty upload-dropzone upload-dropzone--compact">
              <input
                className="upload-dropzone-input"
                type="file"
                accept=".xlsx"
                disabled={busy}
                aria-label="Choose the Driver Schedule workbook"
                onChange={(e) => {
                  setDriverSchedule(e.target.files?.[0] || null);
                  e.target.value = '';
                }}
              />
              <span className="upload-rob-empty-text">Drop or choose the Driver Schedule .xlsx</span>
            </label>
          )
        ) : (
          <ul className="upload-rob-list">
            <li className="upload-rob-item">
              <span className="upload-rob-icon" aria-hidden>
                <CalendarDays size={17} strokeWidth={2} />
              </span>
              <span className="upload-rob-name" title={driverSchedule.name}>{driverSchedule.name}</span>
              <span className="upload-rob-size">{formatBytes(driverSchedule.size)}</span>
              <button
                type="button"
                className="upload-rob-remove"
                onClick={() => setDriverSchedule(null)}
                disabled={busy}
                aria-label={`Remove ${driverSchedule.name}`}
                title="Remove this file"
              >×</button>
            </li>
          </ul>
        )}
        </>
        ) : (
          <div className="upload-info-row" role="note">
            <CalendarDays size={17} strokeWidth={2} aria-hidden />
            <span>{selectedProfile.dc_code} dispatch sequence sets the planned departure slots; it is reference only and does not cap staffing.</span>
          </div>
        )}
      </div>

      {isSlc && (
        <section className="mixing-policy routing-day" aria-labelledby="routing-day-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <CalendarDays size={18} strokeWidth={2} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Run setup</span>
              <h4 id="routing-day-title">Routing day</h4>
            </div>
          </div>
          <div className="baseline-grid routing-day-grid">
            <label className="baseline-field">
              <span className="baseline-field-label">Commodity</span>
              <select value={runCommodity} onChange={(event) => setRunCommodity(event.target.value as typeof runCommodity)} disabled={busy}>
                <option value="auto">From the order board</option>
                <option value="fresh">Fresh (5)</option>
                <option value="frozen">Frozen (2)</option>
                <option value="grocery">Grocery (3)</option>
              </select>
            </label>
            <label className="baseline-field">
              <span className="baseline-field-label">Delivery day</span>
              <select value={deliveryDay} onChange={(event) => setDeliveryDay(event.target.value as typeof deliveryDay)} disabled={busy} aria-describedby="routing-day-helper">
                <option value="auto">From the order board</option>
                <option value="sun">Sunday (1)</option>
                <option value="mon">Monday (2)</option>
                <option value="tue">Tuesday (3)</option>
                <option value="wed">Wednesday (4)</option>
                <option value="thu">Thursday (5)</option>
                <option value="fri">Friday (6)</option>
                <option value="sat">Saturday (7)</option>
              </select>
              <span id="routing-day-helper" className="baseline-field-default">The day the stores receive the freight, not the dispatch day.</span>
            </label>
          </div>
          <label className="routing-day-file upload-rob-empty upload-dropzone">
            <span className="upload-rob-empty-icon" aria-hidden>
              <FileSpreadsheet size={18} strokeWidth={1.9} />
            </span>
            <input
              className="upload-dropzone-input"
              type="file"
              accept=".xlsx,.xls"
              disabled={busy}
              aria-label="Choose Store Delivery Days workbook"
              onChange={(e) => {
                setDeliverySchedule(e.target.files?.[0] || null);
                e.target.value = '';
              }}
            />
            <span className="upload-dropzone-title">Store Delivery Days workbook</span>
            <span className="upload-rob-empty-text">{deliverySchedule ? deliverySchedule.name : 'Drop or choose .xlsx / .xls'}</span>
          </label>
          <label className="mixing-policy-toggle routing-day-checkbox">
            <input
              type="checkbox"
              checked={leaveOutNotDue}
              disabled={busy}
              onChange={(event) => setLeaveOutNotDue(event.target.checked)}
            />
            <span>Leave out stores that are not due</span>
          </label>
          <label className="baseline-field routing-day-include">
            <span className="baseline-field-label">Keep these stores anyway</span>
            <input
              type="text"
              value={includeStores}
              disabled={busy}
              placeholder="e.g. 4023, 42"
              onChange={(event) => setIncludeStores(event.target.value)}
            />
            <span className="baseline-field-default">Special deliveries or rush orders</span>
          </label>
          <label className="baseline-field routing-day-include">
            <span className="baseline-field-label">First route number</span>
            <input
              type="number"
              inputMode="numeric"
              min={1}
              max={99}
              step={1}
              value={firstRouteNumber}
              disabled={busy}
              placeholder="01"
              onChange={(event) => setFirstRouteNumber(event.target.value)}
            />
            <span className="baseline-field-default">Blank starts at 01. For a second session on the same day and commodity, enter the next unused number; WMS rejects duplicates.</span>
          </label>
          <p className="routing-day-numbering">Route numbers: day digit (Sun 1 to Sat 7), commodity digit (Fresh 5, Frozen 2, Grocery 3), then route order from the first route number, e.g. 4516. A set of doubles takes two numbers, lead then pup (4516/4517). Relay legs add R, then R1 for Butte (4516R, 4516R1).</p>
        </section>
      )}

      {hasLayoverStores && (
        <section className="mixing-policy routing-day layover-stores" aria-labelledby="layover-stores-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <MapPinned size={18} strokeWidth={2} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Run setup</span>
              <h4 id="layover-stores-title">Stores that always lay over</h4>
            </div>
          </div>
          <label className="baseline-field routing-day-include">
            <span className="baseline-field-label">Store numbers</span>
            <textarea
              rows={2}
              value={layoverText}
              disabled={busy}
              placeholder="e.g. 60, 62, 581"
              spellCheck={false}
              aria-describedby="layover-stores-status"
              onChange={(event) => setLayoverStoresText(event.target.value)}
            />
          </label>
          <p
            id="layover-stores-status"
            className={`layover-stores-status${typedLayover.invalid.length > 0 ? ' is-warning' : ''}`}
            data-testid="layover-stores-status"
          >
            {typedLayover.invalid.length > 0
              ? `Not a store number: ${typedLayover.invalid.join(', ')}. Type store numbers such as 60, 62, 581.`
              : layoverIsStanding
                ? `The standing list: ${standingLayoverStores.length} stores (${selectedProfile.layover_stores_source ?? 'set by the DC'}). A route that serves any of them lays over after its last delivery, whether or not the hours need it.`
                : typedLayover.codes.length === 0
                  ? 'No store lays over in this run; the standing list is not used.'
                  : `This run only: ${typedLayover.codes.length} store${typedLayover.codes.length === 1 ? '' : 's'} instead of the standing ${standingLayoverStores.length}.`}
          </p>
          {layoverStoresText !== null && (
            <button type="button" className="layover-stores-reset" disabled={busy} onClick={() => setLayoverStoresText(null)}>
              Use the standing list
            </button>
          )}
        </section>
      )}

      {crossdockOnly && (
        <section className="mixing-policy routing-day crossdock-only" aria-labelledby="crossdock-only-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <PackageMinus size={18} strokeWidth={2} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Run setup</span>
              <h4 id="crossdock-only-title">Cross-dock freight only</h4>
            </div>
          </div>
          <label className="mixing-policy-toggle">
            <input
              type="checkbox"
              role="switch"
              checked={planCrossdockOnly}
              disabled={busy}
              aria-describedby="crossdock-only-status"
              onChange={(event) => setPlanCrossdockOnly(event.target.checked)}
            />
            <span>Plan stores whose only Grocery freight is GR50 cross-dock</span>
          </label>
          <p id="crossdock-only-status" className="crossdock-only-status" data-testid="crossdock-only-status">
            {scrubBrandText(planCrossdockOnly
              ? 'Planned in this run: each such store gets a stop of its own, which can send a truck a long way for a few cube.'
              : `Held out by default: a store with no Grocery line but GR50 cross-dock gets no stop, as in the legacy router's routed Grocery files (${crossdockOnly.source}). The plan's notes name each store, and the Order board lists the lines as Cross-dock freight only.`)}
          </p>
        </section>
      )}

      {truckLimits && (
        <section className="mixing-policy routing-day truck-limits" aria-labelledby="truck-limits-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <Truck size={18} strokeWidth={2} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Run setup</span>
              <h4 id="truck-limits-title">Truck cube and weight</h4>
            </div>
          </div>
          <div className="baseline-grid routing-day-grid">
            <BaselineField
              label="Cube"
              unit="cube"
              placeholder={String(truckLimits.max_cube)}
              value={truckCubeText}
              onChange={setTruckCubeText}
              disabled={busy}
            />
            <BaselineField
              label="Weight"
              unit="lb"
              placeholder={String(truckLimits.max_weight_lbs)}
              value={truckWeightText}
              onChange={setTruckWeightText}
              disabled={busy}
            />
          </div>
          <p
            className={`truck-limits-status${truckCubeProblem || truckWeightProblem ? ' is-warning' : ''}`}
            data-testid="truck-limits-status"
          >
            {scrubBrandText(truckCubeProblem ?? truckWeightProblem ?? (truckCubeIsOwn || truckWeightIsOwn
              ? `This run only: ${[
                truckCubeIsOwn && ownCube !== null ? `${formatFigure(ownCube)} cube instead of ${formatFigure(truckLimits.max_cube)}` : '',
                truckWeightIsOwn && ownWeight !== null ? `${formatFigure(ownWeight)} lb instead of ${formatFigure(truckLimits.max_weight_lbs)}` : '',
              ].filter(Boolean).join(' and ')}. Acme confirmed ${formatFigure(truckLimits.confirmed_cube)} cube (${truckLimits.source}).`
              : `The site plans a 53' to ${formatFigure(truckLimits.max_cube)} cube and ${formatFigure(truckLimits.max_weight_lbs)} lb. Acme confirmed ${formatFigure(truckLimits.confirmed_cube)} cube (${truckLimits.source}); a plan above it says how many routes pass it.`))}
          </p>
          {(offersConfirmedCube || hasTypedFigure) && (
            <div className="truck-limits-actions">
              {offersConfirmedCube && (
                <button type="button" className="layover-stores-reset" disabled={busy} onClick={() => setTruckCubeText(String(truckLimits.confirmed_cube))}>
                  Plan to {formatFigure(truckLimits.confirmed_cube)} cube
                </button>
              )}
              {hasTypedFigure && (
                <button type="button" className="layover-stores-reset" disabled={busy} onClick={() => { setTruckCubeText(''); setTruckWeightText(''); }}>
                  Use the standing figures
                </button>
              )}
            </div>
          )}
        </section>
      )}

      {supportsComboList ? (
      <section className="mixing-policy" aria-labelledby="mixing-policy-title">
        <MixingPolicyHead>
          <InfoTip label="How commodity mixing works" title="Commodity mixing">
            <dl className="info-tip-modes">
              <div>
                <dt>Off · Open co-mingling</dt>
                <dd>Pilot default. Any commodity can share a trailer, for any store, except that store mail and Grocery Distributor never ride with Frozen. Routes that mix commodities are flagged so dispatch can review loading and temperature setpoints.</dd>
              </div>
              <div>
                <dt>On · Store-specific combo list</dt>
                <dd>Only stores on the routing day&apos;s combo-eligible list get mixed trailers: Grocery with Frozen, or Grocery with Fresh. Fresh and Frozen never share a trailer, and every other store&apos;s commodities travel on separate trailers.</dd>
              </div>
            </dl>
            <p className="info-tip-note">In both modes, store mail and Grocery Distributor ride with Fresh or Grocery but never with Frozen-board freight, and a set of doubles counts as one load. The list comes from the Driver Schedule; the best-case schedule lists every known store. It is kept in both modes, and the chosen mode is recorded with the run.</p>
          </InfoTip>
        </MixingPolicyHead>
        <label className="mixing-policy-toggle">
          <input type="checkbox" role="switch" checked={commodityMixingPolicy === 'bulkhead'} disabled={busy}
            aria-describedby="mixing-policy-mode"
            onChange={event => setCommodityMixingPolicy(event.target.checked ? 'bulkhead' : 'open')} />
          <span>Apply combo-eligible list</span>
        </label>
        <p className="mixing-policy-mode" id="mixing-policy-mode">
          {commodityMixingPolicy === 'open' ? (
            <><strong>Open co-mingling</strong><span>Pilot default. Any commodity can share a trailer, for any store, except store mail and Grocery Distributor with Frozen.</span></>
          ) : (
            <><strong>Store-specific combo list</strong><span>Only stores on the day&apos;s combo list can mix Grocery with Frozen or Fresh. Store mail and Grocery Distributor stay off Frozen.</span></>
          )}
        </p>
      </section>
      ) : (
        <section className="mixing-policy mixing-policy-static" aria-labelledby="mixing-policy-title">
          <MixingPolicyHead>
            <InfoTip label="How commodity mixing works" title={`Commodity mixing at ${selectedProfile.short_label}`}>
              <p>Each run plans one routing session. Everything on that session&apos;s boards may share a trailer; boards that don&apos;t form one session are rejected, not mixed.</p>
              {selectedProfile.sessions.length > 0 && (
                <ul>
                  {selectedProfile.sessions.map((session) => (
                    <li key={session.id}>
                      <strong>{session.label}:</strong> {Array.isArray(session.boards) ? session.boards.join(' + ') : session.boards} boards
                    </li>
                  ))}
                </ul>
              )}
              <p className="info-tip-note">Loading arrangement and temperature setpoints stay with the dispatcher. No store-specific combo list applies here.</p>
            </InfoTip>
          </MixingPolicyHead>
          <p className="mixing-policy-mode">
            <strong>Open co-mingling</strong>
            <span>{selectedProfile.label} uses open co-mingling within a session. The session you upload decides which commodities ride together.</span>
          </p>
        </section>
      )}

      {/* Baseline adjustments — cost rates + driver-hour cap. Sent to
          /api/parse as form fields; the backend splices them into the
          bundle's CostProxy table BEFORE storing the session, so the
          /api/optimize call that follows actually solves against these
          numbers (not just the naive baseline comparison). Blank inputs
          fall through to the workbook defaults. */}
      <section className="baseline-adjustments" aria-labelledby="baseline-adjustments-title">
        <div className="baseline-adjustments-head">
          <span className="baseline-adjustments-icon" aria-hidden>
            <SlidersHorizontal size={19} strokeWidth={1.9} />
          </span>
          <div>
            <span className="baseline-adjustments-eyebrow">Applied before solve</span>
            <h4 id="baseline-adjustments-title">Cost &amp; driver settings</h4>
          </div>
        </div>
        <label className="baseline-field">
          <span className="baseline-field-label">Cost model</span>
          <select value={costModel} onChange={event => setCostModel(event.target.value as 'legacy' | 'per_minute')} disabled={busy}>
            <option value="per_minute">Customer per-minute rates</option>
            <option value="legacy">Legacy mileage / hourly</option>
          </select>
        </label>
        {costModel === 'per_minute' && <p className="upload-addon-blurb">{selectedProfile.short_label} / {selectedProfile.rate_card.label}</p>}
        <div className="baseline-grid">
          {costModel === 'per_minute' ? <>
            <BaselineField label="Driving cost" unit="$ / min" placeholder={String(selectedProfile.rate_card.drive_per_minute)} value={drivePerMinute} onChange={setDrivePerMinute} disabled={busy} />
            <BaselineField label="Non-driving cost" unit="$ / min" placeholder={String(selectedProfile.rate_card.non_drive_per_minute)} value={nonDrivePerMinute} onChange={setNonDrivePerMinute} disabled={busy} />
            <BaselineField label="Overhead + fixed" unit="$ / trip" placeholder={String(selectedProfile.rate_card.fixed_per_trip)} value={fixedPerTrip} onChange={setFixedPerTrip} disabled={busy} />
          </> : <>
          <BaselineField
            label="Cost per mile"
            unit="$ / mi"
            placeholder="4"
            value={costPerMile}
            onChange={setCostPerMile}
            disabled={busy}
          />
          <BaselineField
            label="Cost per stop"
            unit="$ / stop"
            placeholder="30"
            value={costPerStop}
            onChange={setCostPerStop}
            disabled={busy}
          />
          <BaselineField
            label="Fixed per route"
            unit="$ / route"
            placeholder="150"
            value={fixedCostPerRoute}
            onChange={setFixedCostPerRoute}
            disabled={busy}
          />
          </>}
          <BaselineField
            label="Max driver hours"
            unit="hours"
            placeholder="11"
            value={maxDriverHours}
            onChange={setMaxDriverHours}
            disabled={busy}
          />
        </div>
      </section>

      {workingAssumptionsAvailable && (
        <section className="search-setup" aria-labelledby="working-assumptions-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <Flag size={18} strokeWidth={1.9} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Planning basis</span>
              <h4 id="working-assumptions-title">Working assumptions</h4>
            </div>
          </div>
          <div>
            <label className="mixing-policy-toggle">
              <input
                type="checkbox"
                role="switch"
                checked={assumptionsOn}
                disabled={busy}
                aria-describedby="working-assumptions-help"
                onChange={(event) => setAssumptionsOn(event.target.checked)}
              />
              <span>Working assumptions</span>
            </label>
            <p className="mixing-policy-mode" id="working-assumptions-help">
              <span>Off plans with confirmed rules only</span>
            </p>
          </div>
        </section>
      )}

      {pending && (
        <section className="mixing-policy routing-day commodity-groups" aria-labelledby="commodity-groups-title">
          <div className="setting-tile-head">
            <span className="setting-tile-icon" aria-hidden>
              <Tags size={18} strokeWidth={2} />
            </span>
            <div className="setting-tile-titles">
              <span className="setting-tile-eyebrow">Before the plan</span>
              <h4 id="commodity-groups-title">Name the commodity group</h4>
            </div>
          </div>
          <p className="commodity-groups-intro">
            {scrubBrandText(`The pilot has no group for ${pending.unresolved.length === 1 ? 'this commodity code' : 'these commodity codes'}, so the run waits until a router names ${pending.unresolved.length === 1 ? 'it' : 'each'}, as Acme SLC asked.`)}
          </p>
          <ul className="commodity-groups-list">
            {pending.unresolved.map((item) => (
              <li key={item.code}>
                <label className="baseline-field commodity-groups-row">
                  <span className="baseline-field-label">
                    <strong>{item.code}</strong>
                    <span className="commodity-groups-detail">{commodityDetail(item)}</span>
                  </span>
                  <select
                    value={groupChoices[item.code] ?? ''}
                    disabled={busy}
                    onChange={(event) => {
                      const group = event.target.value as CommodityGroup;
                      setGroupChoices((current) => ({ ...current, [item.code]: group }));
                    }}
                  >
                    <option value="" disabled>Choose a group</option>
                    {COMMODITY_GROUP_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>{option.label}</option>
                    ))}
                  </select>
                </label>
              </li>
            ))}
          </ul>
          <p className="commodity-groups-status" data-testid="commodity-groups-status">
            {unnamedCodes > 0
              ? `Name ${unnamedCodes === 1 ? '1 more code' : `${unnamedCodes} more codes`} to plan this run.`
              : 'Every code is named. Parse + Optimize plans them in the groups you chose.'}
          </p>
          <button
            type="button"
            className="layover-stores-reset"
            disabled={busy}
            onClick={() => { setPending(null); setGroupChoices({}); }}
          >
            Parse again
          </button>
        </section>
      )}

      <div className="upload-run">
        <button
          className="upload-cta"
          data-demo="run-optimize"
          disabled={!ready || busy || unnamedCodes > 0}
          onClick={() => void (pending ? continueRun() : go())}
        >
          <span className="upload-cta-step" aria-hidden>3</span>
          <span className="upload-cta-text">
            <span className="upload-cta-label">
              {busy
                ? (elapsed != null ? `Optimizing… ${Math.round(elapsed)}s` : 'Optimizing…')
                : 'Parse + Optimize'}
            </span>
            {!busy && (
              <span className="upload-cta-sub">
                {pending
                  ? (unnamedCodes > 0
                    ? `Parsed · name ${unnamedCodes === 1 ? '1 more code' : `${unnamedCodes} more codes`} first`
                    : 'Parsed · ready to optimize')
                  : orderBoards.length > 0
                    ? `${selectedProfile.short_label} · ${orderBoards.length} board${orderBoards.length === 1 ? '' : 's'}`
                    : `Add ${selectedProfile.short_label} order boards to start`}
              </span>
            )}
          </span>
        </button>
        {err && <div className="err" role="alert">{err}</div>}
      </div>
    </div>
  );
}

/** A label that groups the setup blocks under it into one step (the glass theme shows it). */
function PhaseHead({ number, title, hint }: { number: number; title: string; hint: string }) {
  return (
    <div className="upload-phase">
      <span className="upload-phase-num" aria-hidden>{number}</span>
      <span className="upload-phase-text">
        <strong>{title}</strong>
        <small>{hint}</small>
      </span>
    </div>
  );
}

function rateValue(value: string): number | undefined {
  if (!value.trim()) return undefined;
  const number = Number(value);
  if (!Number.isFinite(number) || number < 0) throw new Error('Cost rates must be finite non-negative numbers.');
  return number;
}

function firstRouteNumberValue(value: string): number | undefined {
  if (!value.trim()) return undefined;
  const number = Number(value);
  if (!Number.isInteger(number) || number < 1 || number > 99) {
    throw new Error('First route number must be a whole number from 1 to 99.');
  }
  return number;
}

/** What a commodity code carries, for the step that asks a router to name its group. */
function commodityDetail(item: UnresolvedCommodity): string {
  const whole = (value: number) => Math.round(value).toLocaleString('en-US');
  return `${item.lines} line${item.lines === 1 ? '' : 's'} · ${whole(item.weight_lbs)} lb · ${whole(item.cube)} cube`;
}

function formatBytes(b: number): string {
  if (!Number.isFinite(b) || b <= 0) return '';
  const KB = 1024, MB = KB * 1024;
  if (b >= MB) return `${(b / MB).toFixed(1)} MB`;
  if (b >= KB) return `${Math.round(b / KB)} KB`;
  return `${b} B`;
}

/** Build the BaselineOverrides payload from the raw text inputs. Empty
 *  strings and unparseable / negative values are dropped so the backend
 *  keeps the workbook default for that field. */
function collectBaseline(raw: {
  costPerMile: string; costPerStop: string;
  fixedCostPerRoute: string; maxDriverHours: string;
}): BaselineOverrides | undefined {
  const out: BaselineOverrides = {};
  const pick = (s: string): number | undefined => {
    const t = s.trim();
    if (!t) return undefined;
    const n = Number(t);
    return Number.isFinite(n) && n >= 0 ? n : undefined;
  };
  const m = pick(raw.costPerMile);     if (m !== undefined) out.costPerMile = m;
  const s = pick(raw.costPerStop);     if (s !== undefined) out.costPerStop = s;
  const f = pick(raw.fixedCostPerRoute); if (f !== undefined) out.fixedCostPerRoute = f;
  const h = pick(raw.maxDriverHours);  if (h !== undefined) out.maxDriverHours = h;
  return Object.keys(out).length > 0 ? out : undefined;
}

interface BaselineFieldProps {
  label: string;
  unit: string;
  placeholder: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
}

function MixingPolicyHead({ children }: { children: ReactNode }) {
  return (
    <div className="setting-tile-head">
      <span className="setting-tile-icon" aria-hidden>
        <Boxes size={18} strokeWidth={1.9} />
      </span>
      <div className="setting-tile-titles">
        <span className="setting-tile-eyebrow">Loading rule</span>
        <h4 id="mixing-policy-title">Commodity mixing</h4>
      </div>
      {children}
    </div>
  );
}

function BaselineField({ label, unit, placeholder, value, onChange, disabled }: BaselineFieldProps) {
  return (
    <label className="baseline-field">
      <span className="baseline-field-label">{label}</span>
      <span className="baseline-field-input">
        <input
          type="number"
          inputMode="decimal"
          min={0}
          step="any"
          placeholder={placeholder}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
        />
        <span className="baseline-field-unit">{unit}</span>
      </span>
      <span className="baseline-field-default">default {placeholder}</span>
    </label>
  );
}
