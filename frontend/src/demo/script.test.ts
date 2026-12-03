import { describe, expect, it } from 'vitest';
import recorded from '../../../sample_data/demo/slc-demo-board.recorded.json';
import type { OptimizeResponse } from '../types';
import { fleetDemo, chooseWhatIf, DEMO_ACTIONS, DEMO_TARGETS, pickFocusRoute } from './script';
import { resolve, type DemoContext } from './types';

const sources = import.meta.glob(['../**/*.tsx', '../**/*.ts', '!../**/*.test.*'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;
const source = Object.values(sources).join('\n');
const plan = (recorded as unknown as { response: OptimizeResponse }).response;

function baseId(target: string): string {
  return target.split(':')[0];
}

function liveContext(): DemoContext {
  return { mode: 'live', response: plan, solved: plan };
}

describe('demo script contract', () => {
  it('anchors every target in the app', () => {
    for (const id of DEMO_TARGETS) {
      const anchored = source.includes(`data-demo="${id}"`) || source.includes(`'${id}' : undefined`);
      expect(anchored, `data-demo="${id}" is missing from the source`).toBe(true);
    }
  });

  it('registers every action the script calls', () => {
    for (const name of DEMO_ACTIONS) {
      const registered = source.includes(`register('${name}'`) || source.includes(`useDemoAction('${name}'`);
      expect(registered, `${name} is not registered`).toBe(true);
    }
  });

  it('only uses declared targets and actions, including the dynamic ones', () => {
    const ctx = liveContext();
    for (const step of fleetDemo.steps) {
      step.prepare?.(ctx);
      const target = resolve(step.target, ctx);
      if (target) expect(DEMO_TARGETS, step.id).toContain(baseId(target));
      for (const name of [step.action?.name, step.action?.recorded].filter(Boolean)) {
        expect(DEMO_ACTIONS, step.id).toContain(name);
      }
      expect(fleetDemo.chapters.map((chapter) => chapter.id), step.id).toContain(step.chapter);
    }
  });

  it('narrates every step of the recorded plan in plain sentences', () => {
    const ctx = liveContext();
    for (const step of fleetDemo.steps) {
      step.prepare?.(ctx);
      if (step.when && !step.when(ctx)) continue;
      const title = resolve(step.title, ctx) ?? '';
      const body = resolve(step.body, ctx) ?? '';
      expect(title.length, step.id).toBeGreaterThan(3);
      expect(body.length, step.id).toBeGreaterThan(20);
      expect(body, step.id).not.toMatch(/undefined|NaN|\[object/);
      expect(body.split(/\s+/).length, `${step.id} is too long to read in a callout`).toBeLessThanOrEqual(70);
    }
  });

  it('opens a route that needs action, else a relay route, and picks a what-if with room for the store', () => {
    // The recorded plan has been release ready since its Boise relays could
    // carry a store on both trailers, so it exercises the relay
    // fallback; a copy with an action route exercises the first choice.
    const actions = plan.result.readiness?.action_route_ids ?? [];
    const focus = pickFocusRoute(plan);
    if (actions.length > 0) expect(actions).toContain(focus?.route_id);
    else expect(focus?.relay_applied).toBe(true);
    const needsAction = plan.result.routes[plan.result.routes.length - 1];
    const flagged = {
      ...plan,
      result: { ...plan.result, readiness: { ...plan.result.readiness!, action_route_ids: [needsAction.route_id] } },
    } as OptimizeResponse;
    expect(pickFocusRoute(flagged)?.route_id).toBe(needsAction.route_id);
    const move = chooseWhatIf(plan);
    expect(move).not.toBeNull();
    const from = plan.result.routes.find((route) => route.route_id === move!.from)!;
    const to = plan.result.routes.find((route) => route.route_id === move!.to)!;
    const stop = from.stops[move!.fromIndex];
    expect(stop.location_code).toBe(move!.stop);
    expect(from.relay_applied || to.relay_applied).toBeFalsy();
    expect(from.stops.length).toBeGreaterThan(1);
    expect(stop.cube_delivered).toBeLessThanOrEqual(to.cube_capacity - to.total_cube);
    expect(stop.weight_delivered_lbs).toBeLessThanOrEqual(to.weight_capacity_lbs - to.total_weight_lbs);
  });

  it('skips the live-only steps on recorded results', () => {
    const ctx: DemoContext = { mode: 'recorded', response: plan, solved: plan };
    const shown = fleetDemo.steps.filter((step) => {
      step.prepare?.(ctx);
      return !step.when || step.when(ctx);
    }).map((step) => step.id);
    expect(shown).not.toContain('solving');
    expect(shown).not.toContain('move');
    // Plan tools belong to a live session, so the history and the savings check are live-only too
    expect(shown).not.toContain('history');
    expect(shown).not.toContain('save-a-route');
    expect(shown).toContain('change-recorded');
    expect(shown[shown.length - 1]).toBe('wrap');
  });

  it('shows the plan history and the savings check on a live run, and says what the history holds', () => {
    const ctx = liveContext();
    ctx.afterMove = plan;
    ctx.afterUndo = plan;
    const byId = (id: string) => fleetDemo.steps.find((step) => step.id === id)!;
    const shown = fleetDemo.steps.filter((step) => {
      step.prepare?.(ctx);
      return !step.when || step.when(ctx);
    }).map((step) => step.id);
    expect(shown.indexOf('undo-impact') < shown.indexOf('review')).toBe(true);
    // the history comes after "Findings and sign-off", which closes the route drawer that would cover Plan tools
    expect(shown.indexOf('review') < shown.indexOf('history')).toBe(true);
    expect(shown.indexOf('history') < shown.indexOf('downloads')).toBe(true);
    expect(shown.indexOf('downloads') < shown.indexOf('save-a-route')).toBe(true);
    expect(shown.indexOf('save-a-route') < shown.indexOf('copilot')).toBe(true);
    expect(byId('history').chapter).toBe('release');
    expect(byId('review').action?.name).toBe('plan.closeRoute');

    expect(byId('history').action?.name).toBe('plan.openHistory');
    expect(byId('history').target).toBe('plan-history');
    expect(resolve(byId('history').body, ctx)).toMatch(/The store move and moving it back are both there/);
    expect(resolve(byId('history').body, { mode: 'live', response: plan, solved: plan })).not.toMatch(/store move/);
    expect(byId('save-a-route').target).toBe('what-would-save');
    expect(resolve(byId('save-a-route').body, ctx)).toMatch(/so the demo does not run it/);
    expect(resolve(byId('kpis').body, ctx)).toMatch(/simple no-planning baseline/);
  });
});
