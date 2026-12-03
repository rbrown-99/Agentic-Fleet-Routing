import type {
  CommodityGroup,
  DcProfile,
  DcProfilesResponse,
  DirectDoublesStaffing,
  OpenQuestionAnswerInput,
  OpenQuestionResponse,
  OpenQuestionsResponse,
  OptimizeResponse,
  OrdersResponse,
} from '../types';
import { getRunOrigin, RUN_ORIGIN_HEADER } from './runOrigin';
import { isAcmeMode, sanitizeForBrand } from '../utils/brandMode';

// In production the Static Web App proxies /api/* to the linked Container
// App backend (same-origin), so VITE_BACKEND_URL is left unset and BASE
// resolves to '' — every fetch becomes a relative '/api/…' request that the
// browser sees as same-origin. For local dev set VITE_BACKEND_URL in your
// .env to point at http://localhost:8000.
export const BASE = (import.meta.env.VITE_BACKEND_URL as string) ?? '';
export const SITE_ACCESS_EXPIRED_EVENT = 'site-access-expired';

export const SLC_DC_PROFILE: DcProfile = {
  id: 'slc',
  label: 'Salt Lake City',
  short_label: 'SLC',
  dc_code: '52-DC',
  site: 'Salt Lake City, UT',
  brand_tag: 'SLC Distribution Center',
  program: 'Pilot',
  cost_center: 'slc',
  rate_card: {
    label: 'SLC rate card',
    drive_per_minute: 3.20,
    non_drive_per_minute: 1.84,
    fixed_per_trip: 477,
  },
  default_reference: {
    label: 'SLC reference + trailer restrictions',
    detail: 'Restrictions & Locations (2026-03-02), Store Trailer Restrictions (2026-06-05) and Store Groups (2026-09-24)',
  },
  equipment_summary: 'Singles and doubles from the SLC cube chart',
  features: {
    combo_list: true,
    driver_schedule_upload: true,
    store_groups: true,
    relays: true,
    doubles: true,
    routing_sessions: false,
  },
  sessions: [],
  assumptions: [],
};

export const FALLBACK_DC_PROFILES: DcProfilesResponse = {
  default_profile: 'slc',
  profiles: [SLC_DC_PROFILE],
};

export async function apiFetch(url: string, init: RequestInit = {}): Promise<Response> {
  // A browser marked as ours (?origin=engineering), or the generic /acme demo flavor, marks runs as engineering so
  // external demos never count as Acme team runs on the Activity tab.
  const acme = isAcmeMode();
  const origin = acme ? 'engineering' : getRunOrigin();
  if (origin) {
    const headers = new Headers(init.headers);
    headers.set(RUN_ORIGIN_HEADER, origin);
    init = { ...init, headers };
  }
  const response = await fetch(url, { ...init, credentials: 'include' });
  if (response.status === 401) window.dispatchEvent(new Event(SITE_ACCESS_EXPIRED_EVENT));
  if (!acme) return response;
  const origJson = response.json.bind(response);
  return Object.defineProperty(response, 'json', {
    configurable: true,
    value: async () => sanitizeForBrand(await origJson(), true),
  });
}

export interface SiteAccessStatus {
  required: boolean;
  configured: boolean;
  authenticated: boolean;
}

async function accessRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(`${BASE}/api/auth/${path}`, {
    ...init, credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'Site access is unavailable. Please retry.');
  }
  return response;
}

export async function getSiteAccess(): Promise<SiteAccessStatus> {
  return (await accessRequest('session')).json();
}

export async function unlockSite(password: string): Promise<void> {
  const response = await accessRequest('login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  });
  if ((await response.json()).authenticated !== true) throw new Error('Sign-in was not confirmed. Please retry.');
}

export async function lockSite(): Promise<void> {
  await accessRequest('logout', { method: 'POST' });
}

/**
 * Build a rich error message that includes the HTTP status and a short slice
 * of the response body. SWA's reverse proxy emits opaque bodies like
 * "Backend call failure" on 502; the operation name + status + URL is the
 * minimum context we need to triage a customer screenshot without guessing.
 */
async function describeFailure(op: string, url: string, r: Response): Promise<Error> {
  let body = '';
  let limit = 240;
  try { body = (await r.text()).trim(); } catch { /* body already consumed / unreadable */ }
  try {
    const parsed = JSON.parse(body);
    if (typeof parsed?.detail === 'string') body = parsed.detail;
    // A refusal that says what to change, such as the commodity codes a router has not named, is kept whole.
    else if (typeof parsed?.detail?.message === 'string') { body = parsed.detail.message; limit = 1000; }
    else if (Array.isArray(parsed?.detail)) body = parsed.detail.map((item: any) => item?.msg || String(item)).join('; ');
  } catch { /* keep original text */ }
  if (body.length > limit) body = body.slice(0, limit) + '…';
  const where = url.replace(/^https?:\/\/[^/]+/, '') || url;
  const detail = body ? ` — ${body}` : '';
  return new Error(`${op} failed (HTTP ${r.status} on ${where})${detail}`);
}

export async function fetchDcProfiles(): Promise<DcProfilesResponse> {
  const url = `${BASE}/api/dc-profiles`;
  try {
    const r = await apiFetch(url, { cache: 'no-store' });
    if (!r.ok) return FALLBACK_DC_PROFILES;
    const data = await r.json();
    if (!Array.isArray(data?.profiles) || data.profiles.length === 0) return FALLBACK_DC_PROFILES;
    return {
      default_profile: typeof data.default_profile === 'string' ? data.default_profile : 'slc',
      profiles: data.profiles,
      working_assumptions_available: data.working_assumptions_available === true,
    };
  } catch {
    return FALLBACK_DC_PROFILES;
  }
}

/**
 * Hard ceiling on a single backend call. Real optimize runs cap around
 * 30-45s (solver budget + Azure Maps matrix); 2 minutes is comfortable
 * headroom that still aborts a genuinely hung request instead of letting
 * the progress bar sit forever.
 */
export const LONG_CALL_TIMEOUT_MS = 120_000;

export async function fetchOpenQuestions(): Promise<OpenQuestionsResponse> {
  const url = `${BASE}/api/open-questions`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(30_000) });
  if (!r.ok) throw await describeFailure('Loading questions', url, r);
  return r.json();
}

export async function postOpenQuestionAnswer(
  questionId: string,
  body: OpenQuestionAnswerInput,
): Promise<OpenQuestionResponse> {
  const url = `${BASE}/api/open-questions/${encodeURIComponent(questionId)}/responses`;
  const form = new FormData();
  form.append('author_name', body.author_name);
  if (body.author_org) form.append('author_org', body.author_org);
  form.append('answer', body.answer);
  if (body.topic) form.append('topic', body.topic);
  if (body.stance) form.append('stance', body.stance);
  for (const file of body.files ?? []) form.append('files', file, file.name);
  const r = await apiFetch(url, {
    method: 'POST',
    body: form,
    signal: AbortSignal.timeout(body.files?.length ? 180_000 : 30_000),
  });
  if (!r.ok) throw await describeFailure('Saving your answer', url, r);
  return r.json();
}

export const openQuestionMediaUrl = (name: string) =>
  `${BASE}/api/open-questions/media/${encodeURIComponent(name)}`;

export const openQuestionAttachmentUrl = (id: string) =>
  `${BASE}/api/open-questions/attachments/${encodeURIComponent(id)}`;

export const openQuestionExportUrl = (format: 'csv' | 'json') =>
  `${BASE}/api/open-questions/export.${format}`;

const XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
export const DEMO_BOARD_FILENAME = 'SLC demo board - 2026-03-02 Fresh, 25 stores.xlsx';

/** The Demo tab's order board, served behind the site gate like every sample. */
export async function fetchDemoBoard(): Promise<File> {
  const url = `${BASE}/api/demo/board`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(30_000) });
  if (!r.ok) throw await describeFailure('Loading the demo board', url, r);
  const blob = await r.blob();
  return new File([blob], DEMO_BOARD_FILENAME, { type: XLSX_TYPE });
}

export async function fetchSyntheticBoardFile(filename: string): Promise<File> {
  const url = `${BASE}/api/samples/boards/${encodeURIComponent(filename)}`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(30_000) });
  if (!r.ok) throw await describeFailure(`Loading synthetic board ${filename}`, url, r);
  const blob = await r.blob();
  return new File([blob], filename, { type: XLSX_TYPE });
}

export function syntheticBoardDownloadUrl(filename: string): string {
  return `${BASE}/api/samples/boards/${encodeURIComponent(filename)}`;
}

export interface RecordedDemo {
  recorded: { board: string; recorded_on: string; distances: string; note: string };
  response: OptimizeResponse;
}

/** A plan recorded from the demo board, used when a live demo run cannot finish. */
export async function fetchRecordedDemo(): Promise<RecordedDemo> {
  const url = `${BASE}/api/demo/recorded`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(30_000) });
  if (!r.ok) throw await describeFailure('Loading the recorded demo plan', url, r);
  return r.json();
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs: number = LONG_CALL_TIMEOUT_MS,
): Promise<Response> {
  const ctrl = new AbortController();
  const t = window.setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await apiFetch(url, { ...init, signal: ctrl.signal });
  } catch (e: any) {
    if (e?.name === 'AbortError') {
      throw new Error(
        `request timed out after ${Math.round(timeoutMs / 1000)}s — backend did not respond`,
      );
    }
    throw e;
  } finally {
    window.clearTimeout(t);
  }
}

/**
 * Wrap a long-running POST with one transparent retry on 5xx. The SWA
 * linked-backend proxy occasionally emits "Backend call failure" (500/502)
 * during cold-start races or transient upstream resets even when the
 * backend itself is healthy. A single quick retry hides this from users
 * without changing semantics — the underlying operations (parse / optimize /
 * reoptimize) are all idempotent w.r.t. an already-created session.
 */
async function postWithRetry(
  url: string,
  init: RequestInit,
  timeoutMs: number = LONG_CALL_TIMEOUT_MS,
): Promise<Response> {
  const first = await fetchWithTimeout(url, init, timeoutMs);
  if (first.status < 500) return first;
  // Drain the body so the connection can be reused and the error isn't lost.
  try { await first.clone().text(); } catch { /* ignore */ }
  // Brief backoff lets a rolling revision finish coming up.
  await new Promise((res) => window.setTimeout(res, 1500));
  return fetchWithTimeout(url, init, timeoutMs);
}

/** Upload the current customer workbook set.
 *  `orderBoard` accepts one OR many ROB files — the backend merges them.
 *  `storeTrailerRestrictions` is the optional per-store length-cap add-on.
 *  `driverSchedule` supplies daily equipment/driver capacity, departure slots,
 *  combo eligibility, and relay-turn staffing inputs.
 *  When `useDefaultReference` is true and no `reference` file is provided,
 *  the backend injects the shipped SLC Restrictions & Locations workbook plus
 *  Store Trailer Restrictions. The approved Store Groups policy is also loaded
 *  with the default reference; an explicit `storeGroups` workbook takes precedence.
 *  `baseline` carries optional pre-parse cost / driver-hour overrides that
 *  splice into the bundle's CostProxy table so the actual VRP solve uses
 *  the operator's rates instead of the workbook defaults.
 */
export async function parseFiles(opts: {
  orders?: File; locations?: File; constraints?: File;
  orderBoard?: File | File[]; reference?: File;
  files?: File | File[];
  storeTrailerRestrictions?: File; driverSchedule?: File;
  deliverySchedule?: File;
  storeGroups?: File;
  useDefaultReference?: boolean;
  useDefaultDriverSchedule?: boolean;
  commodityMixingPolicy?: 'open' | 'bulkhead';
  costModel?: 'legacy' | 'per_minute';
  costCenter?: string;
  dcProfile?: string;
  drivePerMinute?: number;
  nonDrivePerMinute?: number;
  fixedPerTrip?: number;
  baseline?: BaselineOverrides;
  runCommodity?: string;
  deliveryDay?: string;
  scheduleMode?: 'flag' | 'leave_out';
  includeStores?: string;
  firstRouteNumber?: number;
  /** Denver: the stores that always lay over for this run. Left out takes the DC's standing list; the word "none" means no stores. */
  layoverStores?: string;
  /** Denver: "plan" gives a store with only GR50 cross-dock freight a stop of its own; left out holds those lines out. */
  crossdockOnlyStores?: 'hold' | 'plan';
  /** Denver: plan a 53' to this cube or weight for this run; left out takes the DC's standing figure (1,850 cube, 44,000 lb). */
  truckCube?: number;
  truckWeightLbs?: number;
}) {
  const fd = new FormData();
  if (opts.orders) fd.append('orders', opts.orders);
  if (opts.locations) fd.append('locations', opts.locations);
  if (opts.constraints) fd.append('constraints', opts.constraints);
  if (opts.orderBoard) {
    const obs = Array.isArray(opts.orderBoard) ? opts.orderBoard : [opts.orderBoard];
    for (const f of obs) fd.append('order_board', f);
  }
  if (opts.reference) fd.append('reference', opts.reference);
  if (opts.files) {
    const files = Array.isArray(opts.files) ? opts.files : [opts.files];
    for (const f of files) fd.append('files', f);
  }
  if (opts.storeTrailerRestrictions) fd.append('store_trailer_restrictions', opts.storeTrailerRestrictions);
  if (opts.driverSchedule) fd.append('driver_schedule', opts.driverSchedule);
  if (opts.deliverySchedule) fd.append('delivery_schedule', opts.deliverySchedule);
  if (opts.storeGroups) fd.append('store_groups', opts.storeGroups);
  if (opts.useDefaultReference) fd.append('use_default_reference', 'true');
  if (opts.useDefaultDriverSchedule) fd.append('use_default_driver_schedule', 'true');
  fd.append('commodity_mixing_policy', opts.commodityMixingPolicy ?? 'open');
  fd.append('cost_model', opts.costModel ?? 'per_minute');
  fd.append('dc_profile', opts.dcProfile ?? 'slc');
  fd.append('cost_center', opts.costCenter ?? 'slc');
  if (opts.runCommodity) fd.append('run_commodity', opts.runCommodity);
  if (opts.deliveryDay) fd.append('delivery_day', opts.deliveryDay);
  if (opts.scheduleMode) fd.append('schedule_mode', opts.scheduleMode);
  if (opts.includeStores) fd.append('include_stores', opts.includeStores);
  if (opts.firstRouteNumber != null) fd.append('first_route_number', String(opts.firstRouteNumber));
  if (opts.layoverStores !== undefined) fd.append('layover_stores', opts.layoverStores);
  if (opts.crossdockOnlyStores !== undefined) fd.append('crossdock_only_stores', opts.crossdockOnlyStores);
  if (opts.truckCube != null) fd.append('truck_cube', String(opts.truckCube));
  if (opts.truckWeightLbs != null) fd.append('truck_weight_lbs', String(opts.truckWeightLbs));
  if (opts.drivePerMinute != null) fd.append('drive_per_minute', String(opts.drivePerMinute));
  if (opts.nonDrivePerMinute != null) fd.append('non_drive_per_minute', String(opts.nonDrivePerMinute));
  if (opts.fixedPerTrip != null) fd.append('fixed_per_trip', String(opts.fixedPerTrip));
  if (opts.baseline) {
    if (opts.baseline.costPerMile != null) fd.append('cost_per_mile', String(opts.baseline.costPerMile));
    if (opts.baseline.costPerStop != null) fd.append('cost_per_stop', String(opts.baseline.costPerStop));
    if (opts.baseline.fixedCostPerRoute != null) fd.append('fixed_cost_per_route', String(opts.baseline.fixedCostPerRoute));
    if (opts.baseline.maxDriverHours != null) fd.append('max_driver_hours', String(opts.baseline.maxDriverHours));
  }
  const url = `${BASE}/api/parse`;
  const r = await apiFetch(url, { method: 'POST', body: fd });
  if (!r.ok) throw await describeFailure('parse', url, r);
  return r.json();
}

/** Optional pre-parse baseline knobs passed to /api/parse. Each is mapped to
 *  a matching CostProxy row inside the bundle before the session is stored,
 *  so /api/optimize downstream solves with these rates. Defaults (when a
 *  field is null/undefined) come from the workbook cost model: $3.63-3.73/mi
 *  loaded, $31.50/hr on short hauls, $23.50/delivery, $40 yard pay, 11h max
 *  driver hours. */
export interface BaselineOverrides {
  costPerMile?: number;
  costPerStop?: number;
  fixedCostPerRoute?: number;
  maxDriverHours?: number;
}

/** Choices a run carries to /api/optimize and /api/optimize/async. Left out,
 *  the backend applies its own defaults. How hard a plan is searched is the
 *  backend's own setting (Thorough on the deployed site), not a run choice. */
export interface RunChoices {
  /** "off" plans with confirmed rules only. */
  workingAssumptions?: 'on' | 'off';
  /** The group a router named for each commodity code the DC has no group for, by code. A DC that stops for such a code
   *  refuses the run until each is named. */
  commodityGroups?: Record<string, CommodityGroup>;
}

function appendRunChoices(fd: FormData, opts: RunChoices) {
  if (opts.workingAssumptions) fd.append('working_assumptions', opts.workingAssumptions);
  if (opts.commodityGroups && Object.keys(opts.commodityGroups).length > 0) {
    fd.append('commodity_groups', JSON.stringify(opts.commodityGroups));
  }
}

export async function optimize(opts: {
  sessionId?: string;
  orders?: File; locations?: File; constraints?: File;
  orderBoard?: File | File[]; reference?: File;
  storeTrailerRestrictions?: File;
  /** "off" (default), "auto", or "live" — when set, asks Azure Maps for congestion-aware travel times. */
  traffic?: 'off' | 'auto' | 'live';
  /** ISO8601 depart timestamp (used with traffic != "off"). */
  departureTime?: string;
} & RunChoices): Promise<OptimizeResponse> {
  const fd = new FormData();
  if (opts.sessionId) fd.append('session_id', opts.sessionId);
  if (opts.orders) fd.append('orders', opts.orders);
  if (opts.locations) fd.append('locations', opts.locations);
  if (opts.constraints) fd.append('constraints', opts.constraints);
  if (opts.orderBoard) {
    const obs = Array.isArray(opts.orderBoard) ? opts.orderBoard : [opts.orderBoard];
    for (const f of obs) fd.append('order_board', f);
  }
  if (opts.reference) fd.append('reference', opts.reference);
  if (opts.storeTrailerRestrictions) fd.append('store_trailer_restrictions', opts.storeTrailerRestrictions);
  if (opts.traffic) fd.append('traffic', opts.traffic);
  if (opts.departureTime) fd.append('departure_time', opts.departureTime);
  appendRunChoices(fd, opts);
  const url = `${BASE}/api/optimize`;
  const r = await postWithRetry(url, { method: 'POST', body: fd });
  if (!r.ok) throw await describeFailure('optimize', url, r);
  return r.json();
}

/** How long to keep polling an async optimize before giving up. Generous:
 *  the point of the job endpoint is that a long board is allowed to take its
 *  time. A dead worker is reported by the backend as a failed job, so this
 *  only fires if the browser genuinely loses contact. */
export const ASYNC_JOB_TIMEOUT_MS = 15 * 60_000;
const ASYNC_POLL_INTERVAL_MS = 2_000;
// A re-solve that has nothing to solve (a staffing save) finishes in well under a second.
const ASYNC_FIRST_POLL_MS = 500;

export interface OptimizeProgress {
  status: 'queued' | 'running' | 'done' | 'failed';
  stage?: string;
  elapsedSeconds: number;
  /** What a long job has finished so far (the constraint sweep's checks); absent for a plain solve. */
  progress?: SweepProgress;
}

export type SweepVerdict = 'saves_route' | 'trade_off' | 'saves_money' | 'clears_findings' | 'no_change' | 'no_gain';

export interface SweepTotals {
  routes: number;
  cost_usd: number;
  miles: number;
  violations: number;
}

export interface SweepCheck {
  id: string;
  kind: 'staffing' | 'area_rule' | 'windows';
  label: string;
  detail: string;
  question_id: string | null;
  status: 'checked' | 'failed' | 'not_run';
  reason?: string;
  routes?: number;
  cost_usd?: number;
  miles?: number;
  violations?: number;
  delta?: SweepTotals;
  verdict?: SweepVerdict;
  headline?: string;
}

export interface SweepProgress {
  done: number;
  total: number;
  checks: SweepCheck[];
}

export interface SweepResponse {
  session_id: string;
  search: 'standard';
  plan: SweepTotals;
  control: SweepTotals;
  checks: SweepCheck[];
  best: SweepCheck | null;
  left_out: { id: string; label: string; reason: string }[];
  solves: number;
  elapsed_seconds: number;
  read_only: boolean;
  note: string;
}

/**
 * Optimize via the background job endpoint, polling until it finishes.
 *
 * The Static Web App front door drops any single request at ~45 s, which a
 * full replenishment board can exceed. Submitting a job and polling keeps
 * every individual request short, so the front door is never the limit.
 *
 * Falls back to the blocking /api/optimize when the job endpoint is missing,
 * so a frontend deploy that lands before the backend still works.
 */
export async function optimizeAsync(
  opts: { sessionId: string; traffic?: 'off' | 'auto' | 'live'; departureTime?: string } & RunChoices,
  onProgress?: (p: OptimizeProgress) => void,
): Promise<OptimizeResponse> {
  const fd = new FormData();
  fd.append('session_id', opts.sessionId);
  if (opts.traffic) fd.append('traffic', opts.traffic);
  if (opts.departureTime) fd.append('departure_time', opts.departureTime);
  appendRunChoices(fd, opts);

  const submitUrl = `${BASE}/api/optimize/async`;
  const accepted = await postWithRetry(submitUrl, { method: 'POST', body: fd }, 60_000);
  if (accepted.status === 404 || accepted.status === 405) {
    return optimize(opts);
  }
  if (!accepted.ok) throw await describeFailure('optimize', submitUrl, accepted);
  const { job_id: jobId } = await accepted.json();
  onProgress?.({ status: 'queued', stage: 'queued', elapsedSeconds: 0 });
  return pollJob<OptimizeResponse>(jobId, 'optimize', onProgress);
}

/** Poll the shared job endpoint until the job finishes and return its response. */
async function pollJob<T>(
  jobId: string,
  label: string,
  onProgress?: (p: OptimizeProgress) => void,
): Promise<T> {
  const deadline = Date.now() + ASYNC_JOB_TIMEOUT_MS;
  const pollUrl = `${BASE}/api/optimize/jobs/${jobId}`;
  // A 404 normally means the job is gone, but it can also mean this poll was
  // load-balanced to a replica that cannot see it (Redis degraded to the
  // per-replica fallback). Tolerate a few before giving up.
  let notFound = 0;
  let first = true;
  for (;;) {
    await new Promise((res) => window.setTimeout(res, first ? ASYNC_FIRST_POLL_MS : ASYNC_POLL_INTERVAL_MS));
    first = false;
    if (Date.now() > deadline) {
      throw new Error(
        `${label} did not finish within ${Math.round(ASYNC_JOB_TIMEOUT_MS / 60_000)} minutes`,
      );
    }
    let r: Response;
    try {
      r = await fetchWithTimeout(pollUrl, {}, 30_000);
    } catch {
      continue; // a dropped poll is not a failed run; keep watching
    }
    if (r.status >= 500) continue;
    if (r.status === 404) {
      if (++notFound <= 5) continue;
      throw new Error(
        `${label} job could not be found — the backend may have restarted mid-run; please re-run`,
      );
    }
    notFound = 0;
    if (!r.ok) throw await describeFailure(label, pollUrl, r);
    const job = await r.json();
    onProgress?.({
      status: job.status,
      stage: job.stage,
      elapsedSeconds: job.elapsed_seconds ?? 0,
      progress: job.progress ?? undefined,
    });
    if (job.status === 'done') return job.response as T;
    if (job.status === 'failed') throw new Error(`${label} failed — ${job.error}`);
  }
}

/**
 * Run a re-solve (re-optimize, a staffing re-plan, appended orders) as a background job and poll it.
 *
 * The blocking routes have to answer inside the front door's ~45 s, so they run the standard search; the job
 * routes have no such limit and repeat the plan's own search (Thorough on the pilot), so a re-solve keeps what the
 * first one found. Falls back to the blocking route when the job route is missing, so a front-end deploy that lands
 * before the backend still works.
 */
export async function resolveAsJob<T>(
  label: string,
  submitUrl: string,
  submit: () => Promise<Response>,
  blocking: () => Promise<T>,
  onProgress?: (p: OptimizeProgress) => void,
): Promise<T> {
  const accepted = await submit();
  if (accepted.status === 404 || accepted.status === 405) return blocking();
  if (!accepted.ok) throw await describeFailure(label, submitUrl, accepted);
  const { job_id: jobId } = await accepted.json();
  onProgress?.({ status: 'queued', stage: 'queued', elapsedSeconds: 0 });
  return pollJob<T>(jobId, label, onProgress);
}

export async function reoptimize(sessionId: string, body: any, onProgress?: (p: OptimizeProgress) => void) {
  const url = `${BASE}/api/reoptimize/${sessionId}`;
  const init: RequestInit = {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
  return resolveAsJob<any>(
    'reoptimize',
    `${url}/async`,
    () => postWithRetry(`${url}/async`, init, 60_000),
    async () => {
      const r = await postWithRetry(url, init);
      if (!r.ok) throw await describeFailure('reoptimize', url, r);
      return r.json();
    },
    onProgress,
  );
}

/**
 * Start the read-only constraint sweep for a plan and poll it to the end. It re-solves copies of the plan, so it takes
 * minutes; the checks finished so far arrive with each poll as `progress`.
 */
export async function runSweep(sessionId: string, onProgress?: (p: OptimizeProgress) => void): Promise<SweepResponse> {
  const url = `${BASE}/api/sweep/${sessionId}/async`;
  const accepted = await postWithRetry(url, { method: 'POST' }, 60_000);
  if (!accepted.ok) throw await describeFailure('sweep', url, accepted);
  const { job_id: jobId } = await accepted.json();
  onProgress?.({ status: 'queued', stage: 'queued', elapsedSeconds: 0 });
  return pollJob<SweepResponse>(jobId, 'sweep', onProgress);
}

export type PlanEventKind =
  | 'first_solve' | 'resolve' | 'router_edit' | 'staffing_change' | 'orders_appended' | 'approval' | 'acknowledgement' | 'export';

/** One step in how a plan came to be: a plain sentence and the plan's headline numbers as they stood after it. */
export interface PlanEvent {
  id: string;
  seq: number;
  ts: string;
  kind: PlanEventKind | string;
  summary: string;
  actor?: string;
  /** Which DC the plan is for, which delivery days its board has and where the run came from; each only when known. */
  dc?: string;
  board_dates?: string[];
  origin?: string;
  plan?: { routes: number; miles: number; cost_usd: number; violations: number; status: string };
}

export interface PlanEventsResponse {
  session_id: string;
  count: number;
  events: PlanEvent[];
  source: 'log' | 'cosmos';
}

/** GET /api/sessions/{id}/events: the plan's history, oldest first. A session nobody has a record of is an empty history. */
export async function fetchPlanEvents(sessionId: string): Promise<PlanEventsResponse> {
  const url = `${BASE}/api/sessions/${encodeURIComponent(sessionId)}/events`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(15_000) });
  if (r.status === 404) return { session_id: sessionId, count: 0, events: [], source: 'log' };
  if (!r.ok) throw await describeFailure('plan history', url, r);
  return r.json();
}

/**
 * One week of one DC's activity. A week from before tracking began has no run counts (they were not recorded, which
 * is not the same as none); the week tracking began in is `partial`, counted from `tracking_since`; `answers` is null
 * when the Questions answers could not be read.
 */
export interface ActivityWeek {
  week_start: string;
  tracked: boolean;
  partial: boolean;
  runs: number | null;
  resolves: number | null;
  exports: number | null;
  boards: number | null;
  answers: number | null;
}

/** One run, with the plan's numbers as they last stood. `origin` is null for a run made before runs were stamped. */
export interface ActivityRun {
  run_id: string;
  started_at: string;
  last_event_at: string;
  origin: string | null;
  board_dates: string[];
  routes: number | null;
  miles: number | null;
  cost_usd: number | null;
  violations: number | null;
  status: string | null;
  resolves: number;
  exports: number;
}

export interface ActivityDc {
  id: string;
  name: string;
  label: string;
  last_run_at: string | null;
  days_since_last_run: number | null;
  weeks: ActivityWeek[];
  recent_runs: ActivityRun[];
}

export interface ActivityResponse {
  generated_at: string;
  timezone: string;
  tracking_since: string;
  weeks: number;
  include_hidden: boolean;
  dcs: ActivityDc[];
  general_feedback: { week_start: string; answers: number | null }[];
  answers_available: boolean;
  /** False when the log held more events than were read, so the counts may be too low. */
  events_complete: boolean;
  non_team_runs: { engineering: number; demo: number; untagged: number };
  unattributed_runs: number;
}

/** GET /api/activity: how much routing each DC's team does in the tool, week by week. Read-only. */
export async function fetchActivity(options: { weeks?: number; includeHidden?: boolean } = {}): Promise<ActivityResponse> {
  const query = new URLSearchParams();
  if (options.weeks) query.set('weeks', String(options.weeks));
  if (options.includeHidden) query.set('include_hidden', 'true');
  const text = query.toString();
  const url = `${BASE}/api/activity${text ? `?${text}` : ''}`;
  const r = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.timeout(30_000) });
  if (!r.ok) throw await describeFailure('Loading activity', url, r);
  return r.json();
}

/** One limit a Legacy Router load breaks, in a plain sentence; `over` is by how much, `store` the store it is about. */
export interface LegacyFinding {
  code: string;
  detail: string;
  over?: number;
  store?: string;
}

/** Something the plan would allow but is worth knowing, such as a load that needs a three-axle trailer. */
export interface LegacyNote {
  code: string;
  detail: string;
  store?: string;
}

/** One row of the by-area and by-trailer tables; a positive `difference` is the plan using more routes. */
export interface LegacyCountRow {
  name: string;
  legacy_router: number;
  plan: number;
  difference: number;
}

/** One of the legacy router's loads, audited against the limits the plan enforces. The caps are absent for a trailer the reference does not rate. */
export interface LegacyLoad {
  route: string;
  config: string;
  /** the legacy router's own name for the trailer when it is not plain lengths ("R53", which `config` reads as a 53'). */
  trailer_label?: string;
  stores: string[];
  stops: number;
  states: string[];
  weight_lbs: number;
  weight_cap?: number;
  cube: number;
  cube_cap?: number;
  max_stops?: number;
  config_used?: string;
  findings: LegacyFinding[];
  notes: LegacyNote[];
  flagged: boolean;
  /** Shortest round trip on the plan's road matrix; null when the load could not be priced. */
  miles: number | null;
  /** The plan route that serves exactly these stores, when there is one. */
  plan_route: string | null;
  /** The load priced as one trip on the plan's rate card; null when the plan could not be priced that way. */
  cost_usd?: number | null;
}

export interface LegacyReadoutLine {
  text: string;
  question_ids?: string[];
}

export interface LegacyMiles {
  basis: string;
  legacy_router: number | null;
  plan: number | null;
  plan_reported: number;
  available: boolean;
}

/**
 * the legacy router's loads priced the way the plan is, on the plan's own per-minute rate card, beside the plan's total cost
 *. When `available` is false only `plan_usd` and the reason in `cost_basis` are set.
 */
export interface LegacyCost {
  available: boolean;
  /** How the loads were priced, in a sentence or two: one trip each, the rate card, and what a relay is. */
  cost_basis: string;
  plan_usd: number;
  legacy_router_usd: number | null;
  rates?: { start: number; drive_per_minute: number; stop_per_minute: number; service_minutes: number };
  /** Plan minus Legacy Router. */
  difference_usd?: number;
  difference_pct?: number;
  legacy_router?: { loads: number; starts_usd: number; driving_usd: number; stops_usd: number };
  /** The plan's routes priced one trip each, as the legacy router's loads are. */
  plan_same_basis_usd?: number | null;
  plan_relay_routes?: number;
  /** What the plan's relay routes cost beyond one trip each; null when the routes could not be priced. */
  plan_relay_extra_usd?: number | null;
}

export interface LegacyFreight {
  legacy_router_weight_lbs: number;
  plan_weight_lbs: number;
  legacy_router_cube: number;
  plan_cube: number;
  only_in_legacy_router: string[];
  only_in_plan: string[];
  same: boolean;
  /** Denver: the cube of the stores only one side has, and the stores both have with a different cube (and how far apart). */
  only_in_legacy_router_cube?: number;
  only_in_plan_cube?: number;
  stores_that_differ?: string[];
  differing_cube?: number;
}

export interface LegacyCompareResponse {
  session_id: string;
  file_name: string | null;
  legacy_router: {
    title: string | null;
    schedule_label: string | null;
    batch_id: string | null;
    loads: number;
    doubles: number;
    singles: number;
    one_stop_loads: number;
    stores: number;
  };
  plan: {
    routes: number;
    doubles: number;
    singles: number;
    one_stop_routes: number;
    stores: number;
    cost_usd: number;
    reported_miles: number;
    findings_to_fix: number | null;
  };
  areas: LegacyCountRow[];
  trailers: LegacyCountRow[];
  limits: {
    loads_flagged: number;
    finding_counts: Record<string, number>;
    loads_needing_three_axle: string[];
    loads_with_pup_drop_set: string[];
    pair_warnings: { severity: string; code: string; route: string; detail: string }[];
    corridor_crossings: { route: string; stores: string[]; detail: string }[];
  };
  /** Each store that more than one load (Legacy Router) or route (plan) serves, with the ids of those loads or routes. */
  splits: {
    legacy_router: Record<string, string[]>;
    plan: Record<string, string[]>;
  };
  exact: { count: number; loads: { route: string; plan_route: string }[] };
  miles: LegacyMiles;
  /** Absent from an answer made before the cost was priced. */
  cost?: LegacyCost;
  freight: LegacyFreight;
  /** Stores in the summary that this session's store list does not have. */
  unknown_stores: string[];
  loads: LegacyLoad[];
  /** The Question that decides each kind of finding that appears, keyed by finding code. */
  questions: Record<string, string>;
  readout: LegacyReadoutLine[];
}

/** One side of the Denver comparison: the legacy router's routes, or the plan's. */
export interface DenverSide {
  routes: number;
  stops: number;
  stores: number;
  cube: number;
  weight_lbs: number;
  /** Average and largest load are over the routes the reference rates (not a Acme Express truck), the same routes the fill is. */
  avg_cube: number;
  avg_weight_lbs: number;
  rated_routes?: number;
  /** Average share of the trailer's cube rating, 0 to 1; null when no trailer rating applies. */
  avg_fill: number | null;
  max_cube: number;
  over_rating: number;
  extra_stops: number;
  single_stop_routes: number;
  /** Routes of 400 miles or more, out and back; null when the routes could not be priced. */
  long_routes: number | null;
  miles: number | null;
  drive_hours: number | null;
  layover_routes: number | null;
  rating_cube: number | null;
}

export interface DenverTripSide {
  band: string;
  routes: number;
  avg_fill: number | null;
  miles: number;
  avg_stops: number | null;
  cube: number;
}

export interface DenverTripBand {
  band: string;
  legacy_router: DenverTripSide;
  plan: DenverTripSide;
}

export interface DenverCostSide {
  starts_usd: number;
  driving_usd: number;
  stops_usd: number;
  total_usd: number;
  miles: number;
  driving_hours: number;
}

export interface DenverCost {
  basis: string;
  available: boolean;
  rates: { start: number; drive_per_minute: number; stop_per_minute: number; service_minutes: number };
  legacy_router: DenverCostSide | null;
  plan: DenverCostSide | null;
  plan_reported_usd: number;
  plan_reported_miles: number;
  /** Plan minus Legacy Router; present only when both sides could be priced. */
  difference?: {
    starts_usd: number;
    driving_usd: number;
    stops_usd: number;
    total_usd: number;
    miles: number;
    driving_hours: number;
    total_pct: number;
  };
  per_100_cube?: { legacy_router: number; plan: number };
  /** The same routes priced with their stores in the order each file lists them (the plan's own order for the plan). */
  listed?: {
    legacy_router: DenverCostSide;
    plan: DenverCostSide;
    difference: { total_usd: number; miles: number; total_pct: number };
  };
}

export interface DenverFinding {
  code: string;
  detail: string;
  over?: number;
}

/** One of the legacy router's Denver routes, read against the limits the plan enforces. */
export interface DenverLoad {
  route: string;
  batch: string | null;
  dispatch: string | null;
  trailer: string | null;
  stores: string[];
  stops: number;
  cube: number;
  weight_lbs: number;
  pallets: number | null;
  notes: string | null;
  /** Share of the cube rating, 0 to 1; null for a trailer the reference does not rate. */
  fill: number | null;
  frozen_share: number | null;
  frozen_only: boolean;
  findings: DenverFinding[];
  flagged: boolean;
  miles: number | null;
  drive_hours: number | null;
  total_usd: number | null;
  layover: boolean;
}

/** The answer for a Denver session: the legacy router's routed batch files set against the plan. */
export interface DenverCompareResponse {
  dc: 'denver';
  session_id: string;
  file_name: string | null;
  file_names: string[];
  files: { name: string | null; batch: string | null; routes: number; stores: number; cube: number }[];
  legacy_router: DenverSide;
  plan: DenverSide;
  loading: {
    rating_cube: number | null;
    bands: { band: string; legacy_router: number; plan: number }[];
    routes_at_legacy_router_fill: number;
    cube_above_rating: number;
  };
  trips: DenverTripBand[];
  cost: DenverCost;
  limits: { loads_flagged: number; finding_counts: Record<string, number>; combo_routes: number };
  splits: { legacy_router: Record<string, string[]>; plan: Record<string, string[]> };
  exact: { count: number; loads: { route: string; plan_route: string }[] };
  hours: { legacy_router: number | null; plan: number | null };
  freight: LegacyFreight;
  unknown_stores: string[];
  loads: DenverLoad[];
  questions: Record<string, string>;
  readout: LegacyReadoutLine[];
}

export type LegacyComparison = LegacyCompareResponse | DenverCompareResponse;

/**
 * POST /api/legacy-compare/{id}: sets the legacy router's routing against the session's plan. SLC sends its Routed Order
 * Summary (.xlsx); Denver sends one file for each batch it planned (the routed CSV or the Routed Order Detail). Read-only:
 * the server reads the upload in memory and keeps nothing, and the plan and session do not change. A file that is not
 * what the DC's comparison reads is refused with a plain reason, which the thrown message carries.
 */
export async function compareWithLegacy(sessionId: string, files: File | File[]): Promise<LegacyComparison> {
  const form = new FormData();
  for (const file of Array.isArray(files) ? files : [files]) form.append('summary', file);
  const url = `${BASE}/api/legacy-compare/${encodeURIComponent(sessionId)}`;
  const r = await postWithRetry(url, { method: 'POST', body: form }, 60_000);
  if (!r.ok) throw await describeFailure('Legacy Router comparison', url, r);
  return r.json();
}

/** The figures of one Daily Routing Summary row; cases and pallets are null where the plan or the file has none. */
export interface DayFigures {
  trips: number;
  stops: number;
  miles: number;
  hours: number;
  weight: number;
  cube: number;
  cases: number | null;
  pallets: number | null;
}

/** The pilot's and the legacy router's row side by side, and the difference (pilot minus Legacy Router) where both have the row. */
export interface DaySide {
  pilot: DayFigures | null;
  legacy_router: DayFigures | null;
  delta: { [K in keyof DayFigures]: number | null } | null;
}

export interface DayTrailerRow extends DaySide {
  /** The lead trailer's length in feet. */
  trailer: number;
}

/** One route group (a commodity) of the delivery day, in total and by lead-trailer length. */
export interface DayGroupRow extends DaySide {
  group: string;
  name: string;
  session_id: string | null;
  pilot_cost_usd: number | null;
  by_trailer: DayTrailerRow[];
}

/** The delivery day's sessions against the legacy router's Daily Routing Summary (POST /api/runs/day-compare). */
export interface DayCompareResponse {
  file_name: string | null;
  question_id: string;
  dc: string | null;
  site: string | null;
  file: { title: string | null; site: string | null; start_date: string | null; end_date: string | null };
  sessions: {
    session_id: string; groups: string[]; commodity: string; delivery_dates: string[]; routes: number;
    miles: number; hours: number; cost_usd: number; release_ready: boolean; status: string;
  }[];
  groups: DayGroupRow[];
  /** The pilot's whole day against the file's GRAND TOTAL. */
  total: DaySide;
  /** The groups both sides have, when the two sides do not have the same groups. */
  same_groups: (DaySide & { groups: string[] }) | null;
  /** The pilot's day total cost; the legacy router's summary carries none. */
  pilot_cost_usd: number;
  release_ready: boolean;
  notes: string[];
}

/**
 * POST /api/runs/day-compare: a delivery day's sessions (one for each route group) against the legacy router's Daily Routing
 * Summary (.xlsx), each commodity on its own. Read-only like `compareWithLegacy`: the server reads the upload in
 * memory and keeps nothing. A file that is not a Daily Routing Summary is refused with a plain reason, which the thrown
 * message carries.
 */
export async function compareDay(sessionIds: string[], file: File): Promise<DayCompareResponse> {
  const form = new FormData();
  form.append('sessions', sessionIds.join(','));
  form.append('summary', file);
  const url = `${BASE}/api/runs/day-compare`;
  const r = await postWithRetry(url, { method: 'POST', body: form }, 60_000);
  if (!r.ok) throw await describeFailure('Day comparison', url, r);
  return r.json();
}

export interface RelayBody {
  route_ids?: string[];
  force?: boolean;
  solo_cap_hours?: number;
}

/** POST /api/relay/{sid} — decompose lane-eligible routes into driver relays. */
export async function planRelays(sessionId: string, body: RelayBody = {}) {
  const url = `${BASE}/api/relay/${sessionId}`;
  const r = await postWithRetry(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('relay', url, r);
  return r.json();
}
export interface MarkPairedBody {
  route_ids?: string[];
  all_candidates?: boolean;
  mode?: 'replace' | 'add' | 'remove';
}

export async function markPaired(sessionId: string, body: MarkPairedBody) {
  const url = `${BASE}/api/mark-paired/${sessionId}`;
  const r = await fetchWithTimeout(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('mark-paired', url, r);
  return r.json();
}

export interface AcknowledgeBody {
  route_id?: string | null;
  code: string;
  reason?: string;
  clear?: boolean;
}

export async function acknowledgeFinding(sessionId: string, body: AcknowledgeBody) {
  const url = `${BASE}/api/acknowledge/${sessionId}`;
  const r = await fetchWithTimeout(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('acknowledge', url, r);
  return r.json();
}

export async function approveOversize(
  sessionId: string,
  body: { location_code: string; reason: string },
) {
  const url = `${BASE}/api/approve-oversize/${sessionId}`;
  const r = await fetchWithTimeout(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('approve-oversize', url, r);
  return r.json();
}
export async function explain(sessionId: string, routeId: string) {
  const url = `${BASE}/api/explain/${sessionId}/${routeId}`;
  const r = await apiFetch(url);
  if (!r.ok) throw await describeFailure('explain', url, r);
  return r.json();
}

export async function validate(sessionId: string) {
  const url = `${BASE}/api/validate/${sessionId}`;
  const r = await apiFetch(url, { method: 'POST' });
  if (!r.ok) throw await describeFailure('validate', url, r);
  return r.json();
}

export async function delayImpact(sessionId: string, routeId: string, delayMinutes: number) {
  const url = `${BASE}/api/delay-impact/${sessionId}`;
  const r = await apiFetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ route_id: routeId, delay_minutes: delayMinutes }),
  });
  if (!r.ok) throw await describeFailure('delay-impact', url, r);
  return r.json();
}

export async function sensitivityLcv(sessionId: string, extraUnits: number, lcvConfig = 'SINGLE_53') {
  const r = await apiFetch(`${BASE}/api/sensitivity/lcv-availability/${sessionId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ extra_lcv_units: extraUnits, lcv_trailer_config: lcvConfig }),
  });
  if (!r.ok) throw new Error(`sensitivity-lcv failed: ${await r.text()}`);
  return r.json();
}

export type BaselineMode =
  | 'one_truck_per_store'
  | 'one_truck_per_stop'
  | 'k_stops_per_truck';

export interface BaselineOptions {
  mode?: BaselineMode;
  stops_per_truck?: number;
  include_fixed_cost?: boolean;
  per_mile?: number;
  per_stop?: number;
  fixed_per_route?: number;
}

export interface BaselineResponse {
  session_id: string;
  baseline: import('../types').NaiveBaseline;
  optimized_cost_usd: number | null;
  savings_usd: number | null;
  savings_percent: number | null;
}

export async function recomputeBaseline(sessionId: string, opts: BaselineOptions): Promise<BaselineResponse> {
  const r = await apiFetch(`${BASE}/api/baseline/${sessionId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts),
  });
  if (!r.ok) throw new Error(`baseline failed: ${await r.text()}`);
  return r.json();
}

/** Download URLs for the post-run dispatcher artifacts. */
export const exportUrls = (sessionId: string) => ({
  manifestXlsx:    `${BASE}/api/runs/${sessionId}/manifest.xlsx`,
  routedTripsXlsx: `${BASE}/api/runs/${sessionId}/routed-trips.xlsx`,
  manifestJson:    `${BASE}/api/runs/${sessionId}/manifest.json`,
  exceptionsXlsx:  `${BASE}/api/runs/${sessionId}/exceptions.xlsx`,
  allSheetsZip:    `${BASE}/api/runs/${sessionId}/driver-sheets.zip`,
  driverSheetPdf: (routeId: string) =>
    `${BASE}/api/runs/${sessionId}/driver-sheet/${encodeURIComponent(routeId)}.pdf`,
  /** Per-route XLSX in the customer's 'Driver Schedule.xlsx' template style. */
  driverScheduleXlsx: (routeId: string) =>
    `${BASE}/api/runs/${sessionId}/driver-schedule/${encodeURIComponent(routeId)}.xlsx`,
  /** All routes' driver schedule XLSX files bundled into one zip. */
  allDriverSchedulesZip: `${BASE}/api/runs/${sessionId}/driver-schedules.zip`,
});

/**
 * One workbook for a delivery day: the day's sessions together (one for each route group), each commodity on its own
 * sheets and in its own block of the Daily Routing Summary.
 */
export const dayReportUrl = (sessionIds: string[]) =>
  `${BASE}/api/runs/day-report.xlsx?sessions=${sessionIds.map(encodeURIComponent).join(',')}`;

/**
 * Append one or more additional Routable Order Board files to a live
 * session and re-run optimization. Original session_id is preserved so
 * the UI doesn't lose its selected route / drawer state.
 */
export interface AppendFilesResponse extends OptimizeResponse {
  added_orders?: number;
  added_files?: string[];
  addons?: {
    store_restrictions?: number;
    daily_profiles?: number;
    combo_eligible_stores?: number;
  };
}

export async function appendOrders(
  sessionId: string,
  files: File[],
  onProgress?: (p: OptimizeProgress) => void,
): Promise<AppendFilesResponse> {
  if (!files.length) throw new Error('appendOrders: provide at least one file');
  const fd = new FormData();
  for (const f of files) fd.append('files', f);
  const url = `${BASE}/api/append-orders/${sessionId}`;
  return resolveAsJob<AppendFilesResponse>(
    'append-orders',
    `${url}/async`,
    () => postWithRetry(`${url}/async`, { method: 'POST', body: fd }, 60_000),
    async () => {
      const r = await postWithRetry(url, { method: 'POST', body: fd });
      if (!r.ok) throw await describeFailure('append-orders', url, r);
      return r.json();
    },
    onProgress,
  );
}

export interface MoveStopBody {
  stop_location_code?: string;
  stop_location_codes?: string[];
  move_all_stops?: boolean;
  from_route_id: string;
  to_route_id: string;
  target_index?: number;
  order_ids?: string[];
  split_cube?: number;
  split_pallets?: number;
  split_weight_lbs?: number;
  split_fraction?: number;
  new_trailer_config?: string;
  acknowledge_over_cube_reason?: string;
}

export interface MoveStopResponse extends OptimizeResponse {
  moved_stop?: string;
  moved_stops?: string[];
  from_route_id?: string;
  to_route_id?: string;
  reordered?: boolean;
  partial?: boolean;
  merged?: boolean;
  created_route?: boolean;
  target_index?: number;
}

/** Deterministic manual edit: move/split/merge stops or spin off a new route without re-solving. */
export async function moveStop(sessionId: string, body: MoveStopBody): Promise<MoveStopResponse> {
  const url = `${BASE}/api/move-stops/${sessionId}`;
  const r = await fetchWithTimeout(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('move-stops', url, r);
  return r.json();
}

export interface ChangeTrailerResponse extends OptimizeResponse {
  route_id: string;
  previous_trailer_config: string;
  trailer_config: string;
}

export async function changeRouteTrailer(
  sessionId: string,
  body: { route_id: string; trailer_config: string },
): Promise<ChangeTrailerResponse> {
  const url = `${BASE}/api/plan-edits/${sessionId}/trailer`;
  const r = await fetchWithTimeout(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await describeFailure('change-trailer', url, r);
  return r.json();
}

export async function undoPlanEdit(sessionId: string): Promise<OptimizeResponse & { undone_label?: string; undo_count?: number }> {
  const url = `${BASE}/api/plan-edits/${sessionId}/undo`;
  const r = await fetchWithTimeout(url, { method: 'POST' });
  if (!r.ok) throw await describeFailure('undo-edit', url, r);
  return r.json();
}

export async function resetPlanEdits(sessionId: string): Promise<OptimizeResponse> {
  const url = `${BASE}/api/plan-edits/${sessionId}/reset`;
  const r = await fetchWithTimeout(url, { method: 'POST' });
  if (!r.ok) throw await describeFailure('reset-edits', url, r);
  return r.json();
}

// ── Staffing (Driver Schedule) ────────────────────────────────────────

export interface DailyProfile {
  day_of_week: string;
  max_doubles_fresh: number;
  max_singles_fresh: number;
  max_doubles_frozen: number;
  max_singles_frozen: number;
  max_doubles_grocery: number;
  max_singles_grocery: number;
  combo_eligible_stores: string[];
  slot_count?: number;
}

export interface StaffingResponse extends DirectDoublesStaffing {
  session_id: string;
  profiles: DailyProfile[];
  available_trailer_sizes_ft: number[];
  allowed_lcv_combos: string[];
  store_restrictions: {
    store_code: string; state: string;
    max_single_trailer_ft: number;
    max_lcv_relay_ft: number | null;
    max_lcv_dsd_ft: number | null;
  }[];
  combo_eligible_count: number;
  plan_day_of_week?: string | null;
  /** Confirmed delivery bases and their exchange points. */
  relay_lanes?: { lane: string; yard: string; exchange?: string; break_sets_for_delivery?: boolean }[];
  relay_policy_notice?: string | null;
  /** HOS-qualified relay turns available this session, keyed by lane label.
   *  Wire name is retained for backward compatibility. */
  relay_drivers?: Record<string, number>;
  /** True until the dispatcher enters actual relay-turn limits. */
  relay_capacity_assumed?: boolean;
  /** HOS-relay coverage: how many recommended routes are covered by turns. */
  relay_coverage?: RelayCoverage;
  yard_equipment?: Record<string, Record<string, number>> | null;
  yard_equipment_explicit?: boolean;
}

export interface RelayCoverage {
  recommended: number;
  applied: number;
  uncovered: number;
  execution_ready?: number;
  artifact_blocked?: number;
  by_lane: Record<string, {
    recommended: number;
    applied: number;
    execution_ready?: number;
    artifact_blocked?: number;
    yard?: string | null;
  }>;
}

export async function getStaffing(sessionId: string): Promise<StaffingResponse> {
  const url = `${BASE}/api/staffing/${sessionId}`;
  const r = await apiFetch(url);
  if (!r.ok) throw await describeFailure('staffing-get', url, r);
  return r.json();
}

/** What a staffing save returns; `result` is the re-planned plan when the save re-planned. */
export type StaffingPutResponse = DirectDoublesStaffing & {
  session_id: string;
  profiles: DailyProfile[];
  combo_eligible_count: number;
  relay_drivers?: Record<string, number>;
  relay_capacity_assumed?: boolean;
  relay_coverage?: RelayCoverage;
  yard_equipment?: Record<string, Record<string, number>> | null;
  yard_equipment_explicit?: boolean;
  revalidated: boolean;
  reoptimized?: boolean;
  result: OptimizeResponse['result'] | null;
};

export async function putStaffing(
  sessionId: string,
  profiles: Partial<DailyProfile>[],
  opts: {
    revalidate?: boolean;
    planDayOfWeek?: string;
    relayDrivers?: Record<string, number>;
    yardEquipment?: Record<string, Record<string, number>>;
    directDoublesEnabled?: boolean;
    directDoublesDrivers?: Record<string, number>;
    directDoublesOcDrivers?: Record<string, number>;
    /** One pool of areas that may share a set; [] turns sharing off and leaving it out keeps it as it is. */
    directDoublesSharedAreas?: string[];
  } = {},
  onProgress?: (p: OptimizeProgress) => void,
): Promise<StaffingPutResponse> {
  const url = `${BASE}/api/staffing/${sessionId}`;
  const init: RequestInit = {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      profiles,
      revalidate: opts.revalidate ?? true,
      plan_day_of_week: opts.planDayOfWeek,
      relay_drivers: opts.relayDrivers,
      yard_equipment: opts.yardEquipment,
      direct_doubles_enabled: opts.directDoublesEnabled,
      direct_doubles_drivers: opts.directDoublesDrivers,
      direct_doubles_oc_drivers: opts.directDoublesOcDrivers,
      direct_doubles_shared_areas: opts.directDoublesSharedAreas,
    }),
  };
  // A save that re-plans is a job, like the other re-solves; one that does not finishes on the first poll.
  return resolveAsJob<StaffingPutResponse>(
    'staffing-put',
    `${url}/async`,
    () => apiFetch(`${url}/async`, init),
    async () => {
      const r = await apiFetch(url, init);
      if (!r.ok) throw await describeFailure('staffing-put', url, r);
      return r.json();
    },
    onProgress,
  );
}

// ── Routable Order Board passthrough ──────────────────────────────────

/** Fetches the raw parsed orders the solver consumed, plus a small
 *  summary block (counts, distinct order_groups / districts / states).
 *  Drives the Order Board side-pane. */
export async function getOrders(sessionId: string): Promise<OrdersResponse> {
  const url = `${BASE}/api/orders/${sessionId}`;
  const r = await apiFetch(url);
  if (!r.ok) throw await describeFailure('orders-get', url, r);
  return r.json();
}
