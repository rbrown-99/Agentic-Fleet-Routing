import type { OptimizeResponse, Route, RouteStop } from '../types';
import { canMoveBetweenRoutes, routeDisplayId } from '../utils/routeLabels';
import type { DemoContext, DemoScript, WhatIfMove } from './types';

/** The packaged demo board (sample_data/demo/slc-demo-board.xlsx); a backend test keeps these in step. */
export const DEMO_BOARD = {
  stores: 25,
  lines: 172,
  states: 'Idaho, Oregon, Utah, Wyoming and Nevada',
};

/** Every `data-demo` anchor the script uses; a test checks each exists in the source. */
export const DEMO_TARGETS = [
  'dc-picker', 'order-board', 'run-optimize', 'running-overlay', 'plan-context',
  'readiness-banner', 'kpi-cards', 'route-table', 'route-row', 'route-drawer-map',
  'route-findings', 'route-cost', 'route-stop', 'move-select', 'plan-history', 'plan-review',
  'downloads', 'what-would-save', 'copilot',
] as const;

/** Every bridge action the script calls; a test checks each is registered. */
export const DEMO_ACTIONS = [
  'upload.selectDc', 'upload.loadBoard', 'upload.run', 'demo.loadRecorded',
  'plan.openRoute', 'plan.closeRoute', 'plan.moveStop', 'plan.openHistory',
] as const;

const money = (value: number) => value.toLocaleString('en-US', {
  style: 'currency', currency: 'USD', maximumFractionDigits: 0,
});

export function routeLabel(route?: Route): string {
  if (!route) return 'the route';
  return route.route_number
    ? `route ${route.route_number}`
    : routeDisplayId(route.route_id, route.temperature_group);
}

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

function findRoute(response: OptimizeResponse | undefined, routeId?: string | null): Route | undefined {
  return routeId ? response?.result.routes.find((route) => route.route_id === routeId) : undefined;
}

/** The route the demo opens: the first one needing action, else a relay, else the longest. */
export function pickFocusRoute(response?: OptimizeResponse): Route | undefined {
  const routes = response?.result.routes ?? [];
  const actions = response?.result.readiness?.action_route_ids ?? [];
  return routes.find((route) => actions.includes(route.route_id))
    ?? routes.find((route) => route.relay_applied)
    ?? [...routes].sort((a, b) => b.stops.length - a.stops.length)[0];
}

function miles(a: RouteStop, b: RouteStop): number {
  const rad = Math.PI / 180;
  const dLat = (b.latitude - a.latitude) * rad;
  const dLon = (b.longitude - a.longitude) * rad;
  const h = Math.sin(dLat / 2) ** 2
    + Math.cos(a.latitude * rad) * Math.cos(b.latitude * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 3958.8 * Math.asin(Math.sqrt(h));
}

/**
 * A what-if a router might try: a store on a route that keeps other stops,
 * moved to the nearest other non-relay route with room for its cube and
 * weight. Relay, paired and consolidated loads are left alone.
 */
export function chooseWhatIf(response?: OptimizeResponse): WhatIfMove | null {
  if (!response) return null;
  const policy = response.result.commodity_mixing_policy ?? 'open';
  const editable = response.result.routes.filter((route) =>
    !route.relay_applied && !route.consolidated_set && !route.linehaul_partner_route_id && route.stops.length > 0);
  let best: (WhatIfMove & { distance: number }) | null = null;
  for (const from of editable) {
    if (from.stops.length < 2) continue;
    for (let index = 0; index < from.stops.length; index += 1) {
      const stop = from.stops[index];
      for (const to of editable) {
        if (!canMoveBetweenRoutes(from, to, policy)) continue;
        if (stop.cube_delivered > to.cube_capacity - to.total_cube) continue;
        if (stop.weight_delivered_lbs > to.weight_capacity_lbs - to.total_weight_lbs) continue;
        const distance = Math.min(...to.stops.map((other) => miles(stop, other)));
        if (!best || distance < best.distance) {
          best = {
            stop: stop.location_code,
            stopName: stop.location_name,
            from: from.route_id,
            to: to.route_id,
            fromIndex: index,
            distance,
          };
        }
      }
    }
  }
  if (!best) return null;
  return { stop: best.stop, stopName: best.stopName, from: best.from, to: best.to, fromIndex: best.fromIndex };
}

function mapsSentence(response: OptimizeResponse): string {
  if (response.distance_source === 'haversine_fallback') {
    return 'This recorded plan uses straight-line distances, so treat its miles and costs as estimates.';
  }
  const matrices = response.matrix_usage?.matrices ?? [];
  if (matrices.length && matrices.every((matrix) => matrix.cache_hit)) {
    return 'The truck distances came from the shared Azure Maps cache, so the run reserved no new Maps transactions.';
  }
  const reserved = response.matrix_usage?.attempted_transactions ?? 0;
  return reserved > 0
    ? `The run reserved ${reserved.toLocaleString('en-US')} Azure Maps transactions; repeat runs within a week reuse the cached distances.`
    : '';
}

function readinessSentence(response: OptimizeResponse): string {
  const readiness = response.result.readiness;
  const actions = readiness?.action_route_ids.length ?? 0;
  switch (readiness?.status) {
    case 'action_required':
      return `Backend checks, not the AI, decide readiness. This draft has ${actions} route${actions === 1 ? ' that needs' : 's that need'} action, so dispatch exports stay locked until a router fixes or accepts each finding.`;
    case 'confirmation_required':
      return 'Backend checks, not the AI, decide readiness. The relay turns are provisional, so a router confirms the day\'s staffing before release.';
    case 'relay_artifacts_required':
      return 'Backend checks, not the AI, decide readiness. The staffed relays still need their per-driver legs generated before release.';
    default:
      return 'Backend checks, not the AI, decide readiness. No blockers remain, so the plan is release ready; a router still signs off before dispatch.';
  }
}

function focusFinding(ctx: DemoContext): string {
  const route = findRoute(ctx.response, ctx.focusRouteId);
  const findings = (ctx.response?.result.exceptions ?? []).filter((item) => item.route_id === route?.route_id
    && (item.severity === 'VIOLATION' || item.severity === 'WARNING'));
  const first = findings.find((item) => item.severity === 'VIOLATION') ?? findings[0];
  if (!route || !first) return '';
  const prefix = `${route.route_id} `;
  const message = first.message.startsWith(prefix) ? first.message.slice(prefix.length) : first.message;
  const short = message.length > 190 ? `${message.slice(0, 187).trimEnd()}…` : message;
  return `${sentence(routeLabel(route))} has ${findings.length} finding${findings.length === 1 ? '' : 's'}. The first: ${short} A router fixes it in the plan, or accepts it with a reason.`;
}

function moveImpact(ctx: DemoContext): string {
  const before = ctx.solved?.result;
  const after = ctx.afterMove?.result;
  const move = ctx.whatIf;
  if (!before || !after || !move) return 'The backend re-checked the plan.';
  const delta = after.total_cost_usd - before.total_cost_usd;
  const target = after.routes.find((route) => route.route_id === move.to);
  const added = (after.readiness?.violation_checks ?? 0) - (before.readiness?.violation_checks ?? 0);
  const relays = before.routes.filter((route) => route.relay_applied);
  const relaysKept = relays.length > 0 && relays.every((route) =>
    after.routes.some((other) => other.route_id === route.route_id && other.relay_applied));
  const parts = [
    `The day now costs ${money(after.total_cost_usd)}, ${money(Math.abs(delta))} ${delta >= 0 ? 'more' : 'less'}.`,
    target ? `${sentence(routeLabel(target))} now runs ${(target.total_minutes / 60).toFixed(1)} hours.` : '',
    added > 0
      ? `The move adds ${added} violation check${added === 1 ? '' : 's'}, flagged on the route.`
      : 'It adds no violations.',
    relaysKept ? 'The relay routes keep their relays.' : '',
    delta > 0 ? 'The optimizer\'s plan was the cheaper one, but the router decides.' : '',
  ];
  return parts.filter(Boolean).join(' ');
}

function undoImpact(ctx: DemoContext): string {
  const back = ctx.afterUndo?.result.total_cost_usd;
  const base = ctx.solved?.result.total_cost_usd;
  if (back == null || base == null) return 'The store is back where the optimizer put it.';
  return Math.abs(back - base) < 1
    ? `The day costs ${money(back)} again, the same as the optimizer's plan. The plan notes record both manual edits.`
    : `The day costs ${money(back)}, ${money(Math.abs(back - base))} ${back > base ? 'above' : 'below'} the optimizer's plan. The plan notes record both manual edits.`;
}

const isLive = (ctx: DemoContext) => ctx.mode === 'live';

export const fleetDemo: DemoScript = {
  id: 'acme-slc',
  title: 'See the pilot route a day',
  summary:
    'One click runs the real routing pilot on a 25-store board from the March 2, 2026 Salt Lake City Fresh run: '
    + 'it loads the board, builds the plan on Azure Maps truck distances, opens a route, makes a what-if move and '
    + 'moves it back, then reads the plan\'s history, with a callout at every step.',
  duration: 'About 4 minutes, plus up to a minute for the solve',
  sampleNote:
    `Sample: ${DEMO_BOARD.lines} order lines for ${DEMO_BOARD.stores} stores in ${DEMO_BOARD.states}, copied from the `
    + 'March 2, 2026 SLC Fresh board that ships with the pilot.',
  chapters: [
    { id: 'setup', title: 'Set up the run', summary: 'Pick the DC and add the order board.' },
    { id: 'solve', title: 'Build the plan', summary: 'Parse, measure truck distances and solve.' },
    { id: 'read', title: 'Read the plan', summary: 'Totals, readiness, key numbers and the route board.' },
    { id: 'route', title: 'Open a route', summary: 'Map, trip, findings and cost math.' },
    { id: 'change', title: 'Change the plan', summary: 'Move a store, see the impact, move it back.' },
    { id: 'release', title: 'Review and release', summary: 'Findings, the plan\'s history, exports, the savings check and the Routing Copilot.' },
  ],
  steps: [
    {
      id: 'welcome',
      chapter: 'setup',
      target: null,
      title: 'Route a day with the pilot',
      body: 'This demo drives the real app on a sample board, the way a router would. Use Pause, Back and Next at any time, or Take over to explore from where it stops.',
    },
    {
      id: 'dc',
      chapter: 'setup',
      target: 'dc-picker',
      title: 'Choose the distribution center',
      body: 'Each DC brings its own reference data, operating rules and rates. The demo routes Salt Lake City, so relays, doubles and the SLC rate card apply.',
      action: { name: 'upload.selectDc', args: () => 'slc' },
    },
    {
      id: 'board',
      chapter: 'setup',
      target: 'order-board',
      title: 'Add the Routable Order Board',
      body: `The demo adds a board with ${DEMO_BOARD.lines} order lines for ${DEMO_BOARD.stores} stores in ${DEMO_BOARD.states}. Routers can drop in several boards at once, and the backend merges them.`,
      action: {
        name: 'upload.loadBoard',
        onResult: (ctx, payload) => { ctx.boardName = (payload as { name?: string } | undefined)?.name; },
      },
    },
    {
      id: 'run',
      chapter: 'solve',
      target: 'run-optimize',
      title: 'Parse + Optimize',
      body: 'One click starts the run. The backend checks every line against the DC\'s reference data, then queues the optimizer as a background job.',
      action: { name: 'upload.run', recorded: 'demo.loadRecorded', onError: 'recorded' },
      waitFor: { event: 'run:started', failEvent: 'run:failed', timeoutMs: 20_000, onTimeout: 'recorded' },
    },
    {
      id: 'solving',
      chapter: 'solve',
      when: isLive,
      target: 'running-overlay',
      title: 'While the plan builds',
      body: 'Azure Maps measures truck-legal drive times between every stop, OR-Tools builds the routes, and the backend applies trailer, hours-of-service, relay and cost rules. The AI does not build routes.',
      waitFor: {
        event: 'run:done',
        failEvent: 'run:failed',
        sinceStep: 'run',
        timeoutMs: 240_000,
        onTimeout: 'recorded',
        onEvent: (ctx, payload) => {
          ctx.response = payload as OptimizeResponse;
          ctx.solved = payload as OptimizeResponse;
        },
      },
      blocking: true,
    },
    {
      id: 'context',
      chapter: 'read',
      target: 'plan-context',
      title: 'The plan at a glance',
      body: (ctx) => {
        const result = ctx.response?.result;
        if (!result) return 'The plan strip sums up the day.';
        return `${result.total_routes} routes, ${Math.round(result.total_miles).toLocaleString('en-US')} miles and ${money(result.total_cost_usd)} for the day. ${mapsSentence(ctx.response!)}`;
      },
    },
    {
      id: 'readiness',
      chapter: 'read',
      target: 'readiness-banner',
      title: 'Is it ready to dispatch?',
      body: (ctx) => (ctx.response ? readinessSentence(ctx.response) : 'Backend checks decide readiness.'),
    },
    {
      id: 'kpis',
      chapter: 'read',
      target: 'kpi-cards',
      title: 'Key numbers',
      body: 'Total cost, and the savings against a simple no-planning baseline (the card explains it), trucks and miles, how full the trailers are, on-time deliveries and open actions. They update after every change.',
    },
    {
      id: 'table',
      chapter: 'read',
      target: 'route-table',
      title: 'Every route, blockers first',
      body: 'Each row is a truck: stop sequence, trailer set, temperatures, miles, drive and duty hours, weight, cube and cost. Routes that need action sort to the top.',
    },
    {
      id: 'open-route',
      chapter: 'route',
      prepare: (ctx) => { ctx.focusRouteId = pickFocusRoute(ctx.response)?.route_id; },
      when: (ctx) => Boolean(ctx.focusRouteId),
      target: (ctx) => `route-row:${ctx.focusRouteId}`,
      title: (ctx) => `Open ${routeLabel(findRoute(ctx.response, ctx.focusRouteId))}`,
      body: (ctx) => {
        const route = findRoute(ctx.response, ctx.focusRouteId);
        if (!route) return 'Click a route to open its workspace.';
        const relay = route.relay_applied && route.relay_yard ? `, relayed through ${route.relay_yard}` : '';
        return `Click any route to open its workspace. This one is a ${route.trailer_config} with ${route.stops.length} stop${route.stops.length === 1 ? '' : 's'}${relay}.`;
      },
      action: { name: 'plan.openRoute', args: (ctx) => ctx.focusRouteId },
    },
    {
      id: 'route-map',
      chapter: 'route',
      when: (ctx) => Boolean(ctx.focusRouteId),
      target: 'route-drawer-map',
      title: 'Map and trip',
      body: 'The truck\'s path from the DC through each store and back, with arrival times, delivery windows and the orders on board at every stop.',
    },
    {
      id: 'route-review',
      chapter: 'route',
      when: (ctx) => Boolean(focusFinding(ctx)),
      target: 'route-findings',
      title: 'What needs attention',
      body: focusFinding,
    },
    {
      id: 'route-cost',
      chapter: 'route',
      when: (ctx) => Boolean(ctx.focusRouteId),
      target: 'route-cost',
      title: 'Cost math',
      body: 'Drive minutes and non-drive minutes at the SLC rate card, plus one fixed charge per route number. Every figure traces back to the customer\'s rates.',
    },
    {
      id: 'what-if',
      chapter: 'change',
      prepare: (ctx) => { ctx.whatIf = isLive(ctx) ? chooseWhatIf(ctx.response) : null; },
      when: (ctx) => Boolean(ctx.whatIf),
      target: (ctx) => `route-stop:${ctx.whatIf?.stop}`,
      title: 'What if a router moves a store?',
      body: (ctx) => {
        const move = ctx.whatIf!;
        return `Say a router wants store ${move.stop} (${move.stopName}) on ${routeLabel(findRoute(ctx.response, move.to))} instead of ${routeLabel(findRoute(ctx.response, move.from))}. The demo makes that change with the same control a router uses.`;
      },
      action: { name: 'plan.openRoute', args: (ctx) => ctx.whatIf?.from, live: true },
    },
    {
      id: 'move',
      chapter: 'change',
      when: (ctx) => Boolean(ctx.whatIf),
      target: (ctx) => `move-select:${ctx.whatIf?.stop}`,
      title: 'Move it',
      body: 'Move to, or dragging the stop onto another route in the table, sends the edit to the backend. It re-sequences and re-costs both trucks, then re-checks every rule on the whole plan.',
      action: {
        name: 'plan.moveStop',
        live: true,
        onError: 'skip',
        args: (ctx) => ({ stop: ctx.whatIf?.stop, from: ctx.whatIf?.from, to: ctx.whatIf?.to }),
        onResult: (ctx, payload) => { ctx.afterMove = payload as OptimizeResponse; },
      },
    },
    {
      id: 'move-impact',
      chapter: 'change',
      when: (ctx) => Boolean(ctx.afterMove),
      target: 'plan-context',
      title: 'The backend shows the impact',
      body: moveImpact,
    },
    {
      id: 'undo',
      chapter: 'change',
      when: (ctx) => Boolean(ctx.afterMove),
      target: (ctx) => `route-stop:${ctx.whatIf?.stop}`,
      title: 'Move it back',
      body: 'Changed your mind? Moving the store back to its old place on the original route restores the optimizer\'s sequence.',
      action: {
        name: 'plan.moveStop',
        live: true,
        onError: 'skip',
        args: (ctx) => ({
          stop: ctx.whatIf?.stop,
          from: ctx.whatIf?.to,
          to: ctx.whatIf?.from,
          targetIndex: ctx.whatIf?.fromIndex,
        }),
        onResult: (ctx, payload) => { ctx.afterUndo = payload as OptimizeResponse; },
      },
    },
    {
      id: 'undo-impact',
      chapter: 'change',
      when: (ctx) => Boolean(ctx.afterUndo),
      target: 'plan-context',
      title: 'Back to the optimizer\'s plan',
      body: undoImpact,
    },
    {
      id: 'change-recorded',
      chapter: 'change',
      when: (ctx) => !isLive(ctx),
      target: 'route-table',
      title: 'Change the plan',
      body: 'In a live run the demo moves a store between routes here and back again. The backend re-costs both trucks and re-checks the plan after every edit. Recorded results show this step without running it.',
    },
    {
      id: 'review',
      chapter: 'release',
      target: 'plan-review',
      title: 'Findings and sign-off',
      body: 'Analysis & exceptions lists every finding by route. A router fixes each one in the plan, or accepts it with a reason that is saved with the time. Some findings cannot be accepted.',
      action: { name: 'plan.closeRoute' },
    },
    {
      id: 'history',
      chapter: 'release',
      when: isLive,
      target: 'plan-history',
      title: 'Every change is on the record',
      body: (ctx) => `Plan history lists each step that shaped the plan, newest first: the first solve and every re-solve, edit and download, with the plan's routes, miles and cost after it and what the step changed. ${ctx.afterMove ? 'The store move and moving it back are both there. ' : ''}It keeps ids and numbers, not order lines.`,
      action: { name: 'plan.openHistory', live: true, onError: 'skip' },
    },
    {
      id: 'downloads',
      chapter: 'release',
      when: isLive,
      target: 'downloads',
      title: 'Take it with you',
      body: (ctx) => (ctx.response?.result.readiness?.release_ready
        ? 'The plan is release ready, so the dispatch packet, driver sheets and schedules are unlocked here.'
        : 'Review exports are ready now. The dispatch packet, driver sheets and schedules unlock only when the plan is release ready.'),
    },
    {
      id: 'save-a-route',
      chapter: 'release',
      when: isLive,
      target: 'what-would-save',
      title: 'What would save a route?',
      body: 'Plan tools can ask what would remove a route. It solves a copy of the plan again with one rule relaxed at a time, such as one more driver or two areas sharing a set, and ranks what helps. Nothing in the plan changes. It takes a few minutes, so the demo does not run it.',
    },
    {
      id: 'copilot',
      chapter: 'release',
      target: 'copilot',
      title: 'Ask the Routing Copilot',
      body: (ctx) => `The copilot explains this plan and can make approved edits through its tools. Try "Why is ${routeLabel(pickFocusRoute(ctx.response))} built this way?" The demo does not send it a question.`,
    },
    {
      id: 'wrap',
      chapter: 'release',
      target: null,
      final: true,
      title: 'That\'s the pilot',
      body: 'Upload, solve on truck distances, review, edit and export, with routers in control of every release. Explore this plan, ask the architecture agent how it is built, or tell us what you think on the Questions tab.',
    },
  ],
};
