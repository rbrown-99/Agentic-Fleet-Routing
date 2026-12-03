import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { apiFetch, appendOrders, compareDay, compareWithLegacy, dayReportUrl, exportUrls, fetchActivity, fetchDcProfiles, optimize, optimizeAsync, parseFiles, postOpenQuestionAnswer, putStaffing, reoptimize, unlockSite, SITE_ACCESS_EXPIRED_EVENT } from './apiClient';
import { setRunOrigin } from './runOrigin';

/** Minimal Response stand-in for the handful of fields the client reads. */
function res(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    clone() { return this; },
  } as unknown as Response;
}

describe('site access requests', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it('includes cookies and signals when a protected request loses access', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(401, { detail: 'Sign in to continue.' }));
    vi.stubGlobal('fetch', fetchMock);
    const dispatch = vi.spyOn(window, 'dispatchEvent');
    await apiFetch('/api/orders/session');
    expect(fetchMock).toHaveBeenCalledWith('/api/orders/session', expect.objectContaining({ credentials: 'include' }));
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({ type: SITE_ACCESS_EXPIRED_EVENT }));
  });

  describe('dc profiles and parse fields', () => {
    afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

    it('fetches server-driven DC profiles and falls back to SLC on failure', async () => {
      const response = {
        default_profile: 'denver',
        profiles: [{
          id: 'denver',
          label: 'Denver',
          short_label: 'Denver',
          dc_code: '05-DC',
          site: 'Denver, CO',
          brand_tag: 'Denver Distribution Center · DC 05',
          program: 'POC',
          cost_center: 'denver',
          rate_card: { label: 'Denver', drive_per_minute: 2.99, non_drive_per_minute: 2.27, fixed_per_trip: 199.29 },
          default_reference: { label: 'Denver store list + delivery windows', detail: 'detail' },
          equipment_summary: '53 singles',
          features: { combo_list: false, driver_schedule_upload: false, store_groups: false, relays: false, doubles: false, routing_sessions: true },
          sessions: [],
          assumptions: [],
        }],
      };
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(res(200, response)).mockRejectedValueOnce(new Error('offline')));

      await expect(fetchDcProfiles()).resolves.toEqual({ ...response, working_assumptions_available: false });
      await expect(fetchDcProfiles()).resolves.toMatchObject({ default_profile: 'slc', profiles: [{ id: 'slc' }] });
    });

    it('carries the flag that says whether Plan setup should offer the Working assumptions switch', async () => {
      const profiles = { default_profile: 'slc', profiles: [{ id: 'slc' }] };
      vi.stubGlobal('fetch', vi.fn()
        .mockResolvedValueOnce(res(200, { ...profiles, working_assumptions_available: true }))
        .mockResolvedValueOnce(res(200, { ...profiles, working_assumptions_available: 'yes' }))
        .mockResolvedValueOnce(res(500, {})));

      await expect(fetchDcProfiles()).resolves.toMatchObject({ working_assumptions_available: true });
      await expect(fetchDcProfiles()).resolves.toMatchObject({ working_assumptions_available: false });
      await expect(fetchDcProfiles()).resolves.not.toHaveProperty('working_assumptions_available', true);
    });

    it('adds dc_profile, cost_center, and generic reference files to parse multipart', async () => {
      let body: FormData | undefined;
      vi.stubGlobal('fetch', vi.fn().mockImplementation((_url, init) => {
        body = init.body as FormData;
        return Promise.resolve(res(200, { session_id: 'parsed' }));
      }));
      const order = new File(['orders'], 'orders.xlsx');
      const reference = new File(['stores'], 'stores.xlsx');

      await parseFiles({
        orderBoard: [order],
        files: [reference],
        useDefaultReference: true,
        dcProfile: 'denver',
        costCenter: 'denver',
        commodityMixingPolicy: 'open',
      });

      expect(body?.get('dc_profile')).toBe('denver');
      expect(body?.get('cost_center')).toBe('denver');
      expect(body?.getAll('files')).toEqual([reference]);
      expect(body?.getAll('order_board')).toEqual([order]);
    });

    it('adds SLC run-setup fields to parse multipart', async () => {
      let body: FormData | undefined;
      vi.stubGlobal('fetch', vi.fn().mockImplementation((_url, init) => {
        body = init.body as FormData;
        return Promise.resolve(res(200, { session_id: 'parsed' }));
      }));
      const order = new File(['orders'], 'orders.xlsx');
      const schedule = new File(['schedule'], 'Store Delivery Days.xlsx');

      await parseFiles({
        orderBoard: order,
        deliverySchedule: schedule,
        runCommodity: 'fresh',
        deliveryDay: 'tue',
        scheduleMode: 'leave_out',
        includeStores: '4023, 42',
        firstRouteNumber: 12,
      });

      expect(body?.get('cost_center')).toBe('slc');
      expect(body?.get('delivery_schedule')).toEqual(schedule);
      expect(body?.get('run_commodity')).toBe('fresh');
      expect(body?.get('delivery_day')).toBe('tue');
      expect(body?.get('schedule_mode')).toBe('leave_out');
      expect(body?.get('include_stores')).toBe('4023, 42');
      expect(body?.get('first_route_number')).toBe('12');
      expect(body?.has('layover_stores')).toBe(false);
    });

    it('sends the stores that always lay over only when a run has its own list, the word none meaning no stores', async () => {
      const bodies: FormData[] = [];
      vi.stubGlobal('fetch', vi.fn().mockImplementation((_url, init) => {
        bodies.push(init.body as FormData);
        return Promise.resolve(res(200, { session_id: 'parsed' }));
      }));
      const order = new File(['orders'], 'orders.xlsx');

      await parseFiles({ orderBoard: order, dcProfile: 'denver' });
      await parseFiles({ orderBoard: order, dcProfile: 'denver', layoverStores: '60, 62' });
      await parseFiles({ orderBoard: order, dcProfile: 'denver', layoverStores: 'none' });

      expect(bodies.map((body) => body.get('layover_stores'))).toEqual([null, '60, 62', 'none']);
    });

    it('sends the cross-dock-only choice only when a run makes one', async () => {
      const bodies: FormData[] = [];
      vi.stubGlobal('fetch', vi.fn().mockImplementation((_url, init) => {
        bodies.push(init.body as FormData);
        return Promise.resolve(res(200, { session_id: 'parsed' }));
      }));
      const order = new File(['orders'], 'orders.xlsx');

      await parseFiles({ orderBoard: order, dcProfile: 'denver' });
      await parseFiles({ orderBoard: order, dcProfile: 'denver', crossdockOnlyStores: 'plan' });

      expect(bodies.map((body) => body.get('crossdock_only_stores'))).toEqual([null, 'plan']);
    });

    it('sends the truck cube and weight only when a run sets its own', async () => {
      const bodies: FormData[] = [];
      vi.stubGlobal('fetch', vi.fn().mockImplementation((_url, init) => {
        bodies.push(init.body as FormData);
        return Promise.resolve(res(200, { session_id: 'parsed' }));
      }));
      const order = new File(['orders'], 'orders.xlsx');

      await parseFiles({ orderBoard: order, dcProfile: 'denver' });
      await parseFiles({ orderBoard: order, dcProfile: 'denver', truckCube: 1850, truckWeightLbs: 42000 });

      expect(bodies.map((body) => [body.get('truck_cube'), body.get('truck_weight_lbs')])).toEqual([[null, null], ['1850', '42000']]);
    });
  });

  it('does not treat an incorrect login password as an expired session', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(401, { detail: 'Incorrect password.' })));
    const dispatch = vi.spyOn(window, 'dispatchEvent');
    await expect(unlockSite('wrong')).rejects.toThrow('Incorrect password.');
    expect(dispatch).not.toHaveBeenCalled();
  });
});

describe('optimizeAsync', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  /** Drive the polling loop without waiting on real timers.
   *  The catch is attached before any timer runs, otherwise a rejection during
   *  advanceTimersByTimeAsync surfaces as an unhandled rejection. */
  async function runWithTimers<T>(p: Promise<T>): Promise<T> {
    const marker = Symbol('err');
    const guarded = p.then(
      (v) => ({ ok: true as const, v }),
      (e) => ({ ok: false as const, e, marker }),
    );
    for (let i = 0; i < 60; i++) {
      await vi.advanceTimersByTimeAsync(2_000);
    }
    const settled = await guarded;
    if (!settled.ok) throw settled.e;
    return settled.v;
  }

  it('submits a job, polls until done, and returns the plan', async () => {
    const plan = { session_id: 's1', result: { total_routes: 21 } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(202, { job_id: 'j1', status: 'queued' }))
      .mockResolvedValueOnce(res(200, { status: 'running', stage: 'solving', elapsed_seconds: 2 }))
      .mockResolvedValueOnce(res(200, { status: 'running', stage: 'solving', elapsed_seconds: 4 }))
      .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 6, response: plan }));
    vi.stubGlobal('fetch', fetchMock);

    const seen: number[] = [];
    const out = await runWithTimers(
      optimizeAsync({ sessionId: 's1', traffic: 'live' }, (p) => seen.push(p.elapsedSeconds)),
    );

    expect(out).toEqual(plan);
    // First call submits to the job endpoint, not the blocking one.
    expect(String(fetchMock.mock.calls[0][0])).toContain('/api/optimize/async');
    expect(String(fetchMock.mock.calls[1][0])).toContain('/api/optimize/jobs/j1');
    expect(seen).toEqual([0, 2, 4, 6]);
  });

  it('surfaces a backend job failure as an error', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(202, { job_id: 'j2', status: 'queued' }))
      .mockResolvedValue(res(200, { status: 'failed', elapsed_seconds: 3, error: 'the worker stopped reporting progress' }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(
      runWithTimers(optimizeAsync({ sessionId: 's1' })),
    ).rejects.toThrow(/the worker stopped reporting progress/);
  });

  it('keeps polling through a dropped poll instead of failing the run', async () => {
    const plan = { session_id: 's1', result: { total_routes: 3 } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(202, { job_id: 'j3', status: 'queued' }))
      .mockRejectedValueOnce(new Error('network blip'))
      .mockResolvedValueOnce(res(502, {}))
      .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 9, response: plan }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(optimizeAsync({ sessionId: 's1' }))).resolves.toEqual(plan);
  });

  it('falls back to the blocking endpoint when the job route is missing', async () => {
    const plan = { session_id: 's1', result: { total_routes: 7 } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(404, {}))
      .mockResolvedValueOnce(res(200, plan));
    vi.stubGlobal('fetch', fetchMock);

    const out = await runWithTimers(optimizeAsync({ sessionId: 's1' }));
    expect(out).toEqual(plan);
    const second = String(fetchMock.mock.calls[1][0]);
    expect(second).toContain('/api/optimize');
    expect(second).not.toContain('/async');
  });

  it('rides out a few not-found polls before giving up', async () => {
    // A poll can be load-balanced to a replica that cannot see the job when
    // Redis has degraded to the per-replica fallback.
    const plan = { session_id: 's1', result: { total_routes: 5 } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(202, { job_id: 'j4', status: 'queued' }))
      .mockResolvedValueOnce(res(404, {}))
      .mockResolvedValueOnce(res(404, {}))
      .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 8, response: plan }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(optimizeAsync({ sessionId: 's1' }))).resolves.toEqual(plan);
  });

  it('gives up with a clear message when the job stays not-found', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(202, { job_id: 'j5', status: 'queued' }))
      .mockResolvedValue(res(404, {}));
    vi.stubGlobal('fetch', fetchMock);

    await expect(
      runWithTimers(optimizeAsync({ sessionId: 's1' })),
    ).rejects.toThrow(/could not be found/);
  });

  describe('run choices', () => {
    const bodyOf = (fetchMock: ReturnType<typeof vi.fn>, call: number) => fetchMock.mock.calls[call][1].body as FormData;

    it('sends working assumptions when the job is submitted, and no search effort', async () => {
      const plan = { session_id: 's1', result: { total_routes: 2 } };
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(res(202, { job_id: 'j6', status: 'queued' }))
        .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 2, response: plan }));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(optimizeAsync({ sessionId: 's1', traffic: 'live', workingAssumptions: 'on' }));

      const form = bodyOf(fetchMock, 0);
      expect(String(fetchMock.mock.calls[0][0])).toContain('/api/optimize/async');
      expect(form.get('session_id')).toBe('s1');
      expect(form.get('traffic')).toBe('live');
      expect(form.get('working_assumptions')).toBe('on');
      expect(form.has('search_effort')).toBe(false);
    });

    it('sends confirmed rules only when that is chosen', async () => {
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(res(202, { job_id: 'j7', status: 'queued' }))
        .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 2, response: {} }));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(optimizeAsync({ sessionId: 's1', workingAssumptions: 'off' }));

      expect(bodyOf(fetchMock, 0).get('working_assumptions')).toBe('off');
    });

    it('keeps the choice when it falls back to the blocking endpoint', async () => {
      const plan = { session_id: 's1', result: { total_routes: 7 } };
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(res(404, {}))
        .mockResolvedValueOnce(res(200, plan));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(optimizeAsync({ sessionId: 's1', workingAssumptions: 'off' }));

      const form = bodyOf(fetchMock, 1);
      expect(String(fetchMock.mock.calls[1][0])).not.toContain('/async');
      expect(form.get('session_id')).toBe('s1');
      expect(form.get('working_assumptions')).toBe('off');
    });

    it('sends the choice on the blocking endpoint too, and nothing when none is made', async () => {
      const plan = { session_id: 's1', result: { total_routes: 4 } };
      const fetchMock = vi.fn().mockResolvedValue(res(200, plan));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(optimize({ sessionId: 's1', workingAssumptions: 'on' }));
      await runWithTimers(optimize({ sessionId: 's1' }));

      expect(bodyOf(fetchMock, 0).get('working_assumptions')).toBe('on');
      expect(bodyOf(fetchMock, 1).has('working_assumptions')).toBe(false);
      expect(bodyOf(fetchMock, 1).has('search_effort')).toBe(false);
    });

    it('sends the groups a router named for unknown commodity codes as one JSON object, and nothing when none are', async () => {
      const plan = { session_id: 's1', result: { total_routes: 4 } };
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(res(202, { job_id: 'j8', status: 'queued' }))
        .mockResolvedValue(res(200, { status: 'done', elapsed_seconds: 2, response: plan }));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(optimizeAsync({ sessionId: 's1', commodityGroups: { ZZZ: 'fresh', YYY: 'grocery' } }));
      await runWithTimers(optimize({ sessionId: 's1', commodityGroups: { ZZZ: 'frozen' } }));
      await runWithTimers(optimize({ sessionId: 's1', commodityGroups: {} }));

      expect(JSON.parse(String(bodyOf(fetchMock, 0).get('commodity_groups')))).toEqual({ ZZZ: 'fresh', YYY: 'grocery' });
      const blocking = fetchMock.mock.calls.findIndex(([url]) => String(url).endsWith('/api/optimize'));
      expect(JSON.parse(String(bodyOf(fetchMock, blocking).get('commodity_groups')))).toEqual({ ZZZ: 'frozen' });
      expect(bodyOf(fetchMock, blocking + 1).has('commodity_groups')).toBe(false);
    });

    it('keeps the whole of a refusal that names the commodity codes to name, from its structured detail', async () => {
      const message = 'Commodity code(s) with no group: ZZZ (2 lines, 4,000 lb / 210 cube). The run does not start until a router names each as fresh, frozen or grocery (Plan setup asks after Parse; the API takes commodity_groups), as Acme SLC answered in fleet operating policy.';
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(422, {
        detail: { code: 'UNRESOLVED_COMMODITY_CODES', message, codes: [{ code: 'ZZZ', lines: 2, weight_lbs: 4000, cube: 210 }] },
      })));

      await expect(optimizeAsync({ sessionId: 's1' })).rejects.toThrow(
        `optimize failed (HTTP 422 on /api/optimize/async) — ${message}`,
      );
    });
  });
});

describe('re-solves as background jobs', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  async function runWithTimers<T>(p: Promise<T>): Promise<T> {
    const guarded = p.then(
      (v) => ({ ok: true as const, v }),
      (e) => ({ ok: false as const, e }),
    );
    for (let i = 0; i < 60; i++) {
      await vi.advanceTimersByTimeAsync(2_000);
    }
    const settled = await guarded;
    if (!settled.ok) throw settled.e;
    return settled.v;
  }

  const plan = { session_id: 's1', result: { total_routes: 25 } };
  const accepted = (id = 'j1') => res(202, { job_id: id, status: 'queued' });
  const finished = (response: unknown) => res(200, { status: 'done', elapsed_seconds: 30, response });
  const urlOf = (fetchMock: ReturnType<typeof vi.fn>, call: number) => String(fetchMock.mock.calls[call][0]);
  const initOf = (fetchMock: ReturnType<typeof vi.fn>, call: number) => fetchMock.mock.calls[call][1];

  describe('re-optimize', () => {
    it('submits the what-if as a job, polls it and returns the plan', async () => {
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(accepted())
        .mockResolvedValueOnce(res(200, { status: 'running', stage: 'solving', elapsed_seconds: 2 }))
        .mockResolvedValue(finished(plan));
      vi.stubGlobal('fetch', fetchMock);
      const progress: string[] = [];

      const out = await runWithTimers(reoptimize('s1', { remove_orders: ['O1'] }, (p) => progress.push(p.status)));

      expect(out).toEqual(plan);
      expect(urlOf(fetchMock, 0)).toContain('/api/reoptimize/s1/async');
      expect(initOf(fetchMock, 0).method).toBe('POST');
      expect(JSON.parse(initOf(fetchMock, 0).body)).toEqual({ remove_orders: ['O1'] });
      expect(urlOf(fetchMock, 1)).toContain('/api/optimize/jobs/j1');
      expect(progress).toEqual(['queued', 'running', 'done']);
    });

    it('asks for no particular search, so the plan keeps its own', async () => {
      const fetchMock = vi.fn().mockResolvedValueOnce(accepted()).mockResolvedValue(finished(plan));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(reoptimize('s1', { priority_first: ['101'] }));

      expect(JSON.parse(initOf(fetchMock, 0).body)).not.toHaveProperty('search_effort');
    });

    it('first polls within a second, so a quick re-solve is not kept waiting', async () => {
      const fetchMock = vi.fn().mockResolvedValueOnce(accepted()).mockResolvedValue(finished(plan));
      vi.stubGlobal('fetch', fetchMock);

      const pending = reoptimize('s1', {});
      await vi.advanceTimersByTimeAsync(0);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(600);

      expect(fetchMock).toHaveBeenCalledTimes(2);
      await expect(pending).resolves.toEqual(plan);
    });

    it('falls back to the blocking route, with the same body, when the job route is missing', async () => {
      const fetchMock = vi.fn().mockResolvedValueOnce(res(404, {})).mockResolvedValueOnce(res(200, plan));
      vi.stubGlobal('fetch', fetchMock);

      const out = await runWithTimers(reoptimize('s1', { capacity_relaxation_pct: 0.05 }));

      expect(out).toEqual(plan);
      expect(urlOf(fetchMock, 1)).toMatch(/\/api\/reoptimize\/s1$/);
      expect(JSON.parse(initOf(fetchMock, 1).body)).toEqual({ capacity_relaxation_pct: 0.05 });
    });

    it('reports a failed job with its status and message', async () => {
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(accepted('j2'))
        .mockResolvedValue(res(200, { status: 'failed', elapsed_seconds: 3, error: '503: Routing distance service unavailable: down' }));
      vi.stubGlobal('fetch', fetchMock);

      await expect(runWithTimers(reoptimize('s1', {}))).rejects.toThrow(/reoptimize failed — 503: Routing distance service unavailable/);
    });

    it('reports a refused submit without polling', async () => {
      const fetchMock = vi.fn().mockResolvedValue(res(422, { detail: 'search_effort must be one of: standard, thorough' }));
      vi.stubGlobal('fetch', fetchMock);

      await expect(runWithTimers(reoptimize('s1', { search_effort: 'turbo' })))
        .rejects.toThrow(/reoptimize failed \(HTTP 422 on \/api\/reoptimize\/s1\/async\) — search_effort must be one of/);
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
  });

  describe('appended orders', () => {
    const board = () => new File(['rows'], 'board.xlsx');

    it('uploads the files to the job route, polls it and returns the plan', async () => {
      const fetchMock = vi.fn().mockResolvedValueOnce(accepted('j3')).mockResolvedValue(finished({ ...plan, added_orders: 12 }));
      vi.stubGlobal('fetch', fetchMock);

      const out = await runWithTimers(appendOrders('s1', [board()]));

      expect(out).toEqual({ ...plan, added_orders: 12 });
      expect(urlOf(fetchMock, 0)).toContain('/api/append-orders/s1/async');
      const form = initOf(fetchMock, 0).body as FormData;
      expect((form.getAll('files') as File[]).map((f) => f.name)).toEqual(['board.xlsx']);
      expect(form.has('search_effort')).toBe(false);
      expect(urlOf(fetchMock, 1)).toContain('/api/optimize/jobs/j3');
    });

    it('falls back to the blocking route with the same files', async () => {
      const fetchMock = vi.fn().mockResolvedValueOnce(res(405, {})).mockResolvedValueOnce(res(200, plan));
      vi.stubGlobal('fetch', fetchMock);

      const out = await runWithTimers(appendOrders('s1', [board()]));

      expect(out).toEqual(plan);
      expect(urlOf(fetchMock, 1)).toMatch(/\/api\/append-orders\/s1$/);
      expect(((initOf(fetchMock, 1).body as FormData).getAll('files') as File[]).length).toBe(1);
    });

    it('still refuses an empty file list', async () => {
      await expect(appendOrders('s1', [])).rejects.toThrow(/provide at least one file/);
    });
  });

  describe('staffing saves', () => {
    it('puts the patch to the job route, polls it and returns the response', async () => {
      const saved = { session_id: 's1', revalidated: true, reoptimized: true, result: plan.result };
      const fetchMock = vi.fn().mockResolvedValueOnce(accepted('j4')).mockResolvedValue(finished(saved));
      vi.stubGlobal('fetch', fetchMock);

      const out = await runWithTimers(putStaffing('s1', [], { revalidate: true, directDoublesDrivers: { Montrose: 0 } }));

      expect(out).toEqual(saved);
      expect(urlOf(fetchMock, 0)).toContain('/api/staffing/s1/async');
      expect(initOf(fetchMock, 0).method).toBe('PUT');
      expect(JSON.parse(initOf(fetchMock, 0).body)).toEqual({ profiles: [], revalidate: true, direct_doubles_drivers: { Montrose: 0 } });
      expect(urlOf(fetchMock, 1)).toContain('/api/optimize/jobs/j4');
    });

    it.each([
      ['sends the areas that may share a set', { directDoublesSharedAreas: ['Highline', 'Montana'] }, { direct_doubles_shared_areas: ['Highline', 'Montana'] }],
      ['sends an empty list to turn sharing off', { directDoublesSharedAreas: [] }, { direct_doubles_shared_areas: [] }],
      ['leaves the field out when it is not given, so the session keeps its pool', {}, {}],
    ])('%s', async (_name, opts, sent) => {
      const saved = { session_id: 's1', revalidated: true, result: null };
      const fetchMock = vi.fn().mockResolvedValueOnce(accepted('j6')).mockResolvedValue(finished(saved));
      vi.stubGlobal('fetch', fetchMock);

      await runWithTimers(putStaffing('s1', [], { revalidate: true, ...opts }));

      expect(JSON.parse(initOf(fetchMock, 0).body)).toEqual({ profiles: [], revalidate: true, ...sent });
    });

    it('falls back to the blocking PUT, with the same patch, when the job route is missing', async () => {
      const saved = { session_id: 's1', revalidated: true, result: null };
      const fetchMock = vi.fn().mockResolvedValueOnce(res(404, {})).mockResolvedValueOnce(res(200, saved));
      vi.stubGlobal('fetch', fetchMock);

      const out = await runWithTimers(putStaffing('s1', [], { relayDrivers: { Boise: 1 } }));

      expect(out).toEqual(saved);
      expect(urlOf(fetchMock, 1)).toMatch(/\/api\/staffing\/s1$/);
      expect(initOf(fetchMock, 1).method).toBe('PUT');
      expect(JSON.parse(initOf(fetchMock, 1).body).relay_drivers).toEqual({ Boise: 1 });
    });

    it('reports a refused save as an error', async () => {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(422, { detail: 'Daily staffing does not apply to Denver' })));

      await expect(runWithTimers(putStaffing('s1', [])))
        .rejects.toThrow(/staffing-put failed \(HTTP 422 on \/api\/staffing\/s1\/async\) — Daily staffing does not apply/);
    });

    it('reports a failed re-plan with its status and message', async () => {
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(accepted('j5'))
        .mockResolvedValue(res(200, { status: 'failed', elapsed_seconds: 4, error: '409: run optimize first' }));
      vi.stubGlobal('fetch', fetchMock);

      await expect(runWithTimers(putStaffing('s1', []))).rejects.toThrow(/staffing-put failed — 409: run optimize first/);
    });
  });
});

describe('postOpenQuestionAnswer', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  function stubPost() {
    const fetchMock = vi.fn().mockResolvedValue(res(201, { id: 'r1', stance: 'confirm' }));
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  it('sends the stance with a confirmation that has no text', async () => {
    const fetchMock = stubPost();

    await postOpenQuestionAnswer('SLC-R09', {
      author_name: 'Fleet Operations', author_org: 'Acme', answer: '', stance: 'confirm',
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/open-questions\/SLC-R09\/responses$/);
    expect(init.method).toBe('POST');
    const form = init.body as FormData;
    expect(form.get('author_name')).toBe('Fleet Operations');
    expect(form.get('author_org')).toBe('Acme');
    expect(form.get('answer')).toBe('');
    expect(form.get('stance')).toBe('confirm');
  });

  it('sends the stance with the text and files of a rejection', async () => {
    const fetchMock = stubPost();
    const shot = new File(['png'], 'door.png', { type: 'image/png' });

    await postOpenQuestionAnswer('DEN-R1', {
      author_name: 'Transportation Lead', answer: 'Never on Fridays.', stance: 'reject', files: [shot],
    });

    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect(form.get('stance')).toBe('reject');
    expect(form.get('answer')).toBe('Never on Fridays.');
    expect(form.getAll('files')).toHaveLength(1);
    expect(form.has('author_org')).toBe(false);
  });

  it('leaves the stance out of an ordinary answer', async () => {
    const fetchMock = stubPost();

    await postOpenQuestionAnswer('GENERAL', { author_name: 'Transportation Lead', answer: 'A note.', topic: 'Costs' });

    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect(form.get('topic')).toBe('Costs');
    expect(form.has('stance')).toBe(false);
  });

  it('reports the server reason when a reply is refused', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(422, { detail: 'Tell us what is different, so the pilot can change it.' })));

    await expect(postOpenQuestionAnswer('DEN-R1', { author_name: 'Mark', answer: '', stance: 'reject' }))
      .rejects.toThrow(/Saving your answer failed \(HTTP 422.*Tell us what is different/);
  });
});

describe('compareWithLegacy', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('posts the summary to the session as the summary field and returns the comparison', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, { session_id: 'abc 123', readout: [{ text: 'Same number.' }] }));
    vi.stubGlobal('fetch', fetchMock);
    const summary = new File(['xlsx'], 'Routed Order Summary (8).xlsx');

    await expect(compareWithLegacy('abc 123', summary)).resolves.toMatchObject({ readout: [{ text: 'Same number.' }] });

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/legacy-compare\/abc%20123$/);
    expect(init.method).toBe('POST');
    expect(new Headers(init.headers).get('Content-Type')).toBeNull(); // the browser sets the multipart boundary
    const form = init.body as FormData;
    expect([...form.keys()]).toEqual(['summary']);
    expect((form.get('summary') as File).name).toBe('Routed Order Summary (8).xlsx');
  });

  it('reports the server reason when the file is refused, without trying again', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(422, { detail: "That file is not an Excel workbook. Upload the legacy router's Routed Order Summary (.xlsx)." }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(compareWithLegacy('s1', new File(['text'], 'notes.txt')))
      .rejects.toThrow(/Legacy Router comparison failed \(HTTP 422 on \/api\/legacy-compare\/s1\).*That file is not an Excel workbook\./);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('reports a plan that is not there yet with the server reason', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(409, { detail: 'run Parse + Optimize first; there is no plan to compare' })));

    await expect(compareWithLegacy('s1', new File(['xlsx'], 'summary.xlsx')))
      .rejects.toThrow(/HTTP 409.*run Parse \+ Optimize first/);
  });

  it('posts every Denver batch file as its own summary part', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, { dc: 'denver', readout: [] }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(compareWithLegacy('d1', [new File(['a'], '10.23 grocery.csv'), new File(['b'], '10.23 frozen.csv')]))
      .resolves.toMatchObject({ dc: 'denver' });

    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect([...form.keys()]).toEqual(['summary', 'summary']);
    expect(form.getAll('summary').map((part) => (part as File).name)).toEqual(['10.23 grocery.csv', '10.23 frozen.csv']);
  });
});

describe('compareDay', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it("posts the day's sessions as one comma list with the legacy router's Daily Routing Summary as the summary field", async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, { question_id: 'SLC-R23', groups: [], pilot_cost_usd: 61234 }));
    vi.stubGlobal('fetch', fetchMock);
    const summary = new File(['xlsx'], 'Acme Fresh Daily Routing Summary.xlsx');

    await expect(compareDay(['fresh-1', 'frozen-1', 'grocery-1'], summary)).resolves.toMatchObject({ pilot_cost_usd: 61234 });

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/runs\/day-compare$/);
    expect(init.method).toBe('POST');
    expect(new Headers(init.headers).get('Content-Type')).toBeNull(); // the browser sets the multipart boundary
    const form = init.body as FormData;
    expect([...form.keys()]).toEqual(['sessions', 'summary']);
    expect(form.get('sessions')).toBe('fresh-1,frozen-1,grocery-1');
    expect((form.get('summary') as File).name).toBe('Acme Fresh Daily Routing Summary.xlsx');
  });

  it('reports the server reason when the file is not a Daily Routing Summary, without trying again', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(422, { detail: 'That is a Routed Order Summary, not a Daily Routing Summary.' }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(compareDay(['s1'], new File(['xlsx'], 'Routed Order Summary (8).xlsx')))
      .rejects.toThrow(/Day comparison failed \(HTTP 422 on \/api\/runs\/day-compare\).*not a Daily Routing Summary\./);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe('the run origin header', () => {
  afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear(); });

  it('tags Acme-mode requests as engineering and preserves caller headers', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, {}));
    vi.stubGlobal('fetch', fetchMock);

    await apiFetch('/api/x', { headers: { Accept: 'application/json' } });
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get('Accept')).toBe('application/json');
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get('X-Run-Origin')).toBe('engineering');

    setRunOrigin('engineering');
    await apiFetch('/api/x', { headers: { Accept: 'application/json' } });
    const marked = fetchMock.mock.calls[1][1].headers as Headers;
    expect(marked.get('X-Run-Origin')).toBe('engineering');
    expect(marked.get('Accept')).toBe('application/json');

    setRunOrigin(null);
    await apiFetch('/api/x');
    expect(new Headers(fetchMock.mock.calls[2][1].headers).get('X-Run-Origin')).toBe('engineering');
  });

  it('rides on an upload without a content type, so the browser still sets the multipart boundary', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, {}));
    vi.stubGlobal('fetch', fetchMock);
    setRunOrigin('engineering');

    await apiFetch('/api/parse', { method: 'POST', body: new FormData() });

    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.get('X-Run-Origin')).toBe('engineering');
    expect(headers.has('Content-Type')).toBe(false);
  });
});

describe('fetchActivity', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it('asks for the weeks and the hidden runs only when told to', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(200, { dcs: [] }));
    vi.stubGlobal('fetch', fetchMock);

    await fetchActivity();
    await fetchActivity({ weeks: 4, includeHidden: true });

    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/api\/activity$/);
    expect(String(fetchMock.mock.calls[1][0])).toMatch(/\/api\/activity\?weeks=4&include_hidden=true$/);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: 'no-store', credentials: 'include' });
  });

  it('reports why it could not load', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(503, { detail: 'Answers could not be loaded.' })));
    await expect(fetchActivity()).rejects.toThrow(/Loading activity failed \(HTTP 503 on \/api\/activity\).*Answers could not be loaded\./);
  });
});

describe('export urls', () => {
  it('points the routed trips summary at its own workbook, beside the manifest', () => {
    const urls = exportUrls('abc123');

    expect(urls.routedTripsXlsx).toMatch(/\/api\/runs\/abc123\/routed-trips\.xlsx$/);
    expect(urls.manifestXlsx).toMatch(/\/api\/runs\/abc123\/manifest\.xlsx$/);
  });

  it('points the day report at one workbook for the sessions listed, in the order given', () => {
    expect(dayReportUrl(['fresh-1', 'frozen-1', 'grocery-1']))
      .toMatch(/\/api\/runs\/day-report\.xlsx\?sessions=fresh-1,frozen-1,grocery-1$/);
    expect(dayReportUrl(['a b'])).toMatch(/\?sessions=a%20b$/);
  });
});
