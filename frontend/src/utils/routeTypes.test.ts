import { describe, expect, it } from 'vitest';
import type { ExceptionItem, Route } from '../types';
import { describeRouteTypes, relayNameOf, routeTypeHint, summarizeRouteTypes } from './routeTypes';

function route(route_id: string, extra: Partial<Route> = {}): Route {
  return { route_id, ...extra } as Route;
}

const spaced = (text: string) => text.replace(/\u00a0/g, ' ');

const layover = (route_id: string): ExceptionItem => ({
  severity: 'WARNING', code: 'LAYOVER_AFTER_DELIVERY', message: 'lays over', route_id,
});

describe('route types', () => {
  it('names relays by yard and treats everything else as direct', () => {
    expect(relayNameOf(route('R1', { relay_applied: true, relay_yard: 'Sundries' }))).toBe('Boise');
    expect(relayNameOf(route('R2', { relay_applied: true, relay_yard: 'Butte' }))).toBe('Butte');
    expect(relayNameOf(route('R3', { consolidated_set: true, break_yard: 'Sundries' }))).toBe('Boise');
    expect(relayNameOf(route('R4', { relay_recommended: true }))).toBeNull();
    expect(relayNameOf(route('R5'))).toBeNull();
  });

  it('counts relays per yard and direct layovers the way the DC does', () => {
    const routes = [
      route('R1', { relay_applied: true, relay_yard: 'Sundries' }),
      route('R2', { relay_applied: true, relay_yard: 'Butte' }),
      route('R3', { relay_applied: true, relay_yard: 'Butte' }),
      route('R4'), route('R5'), route('R6'),
    ];
    const exceptions: ExceptionItem[] = [
      layover('R5'), layover('R6'),
      { severity: 'INFO', code: 'LAYOVER_SUGGESTED', message: 'near limits', route_id: 'R4' },
    ];
    const summary = summarizeRouteTypes(routes, exceptions);
    expect(summary).toEqual({
      relays: [{ name: 'Boise', count: 1 }, { name: 'Butte', count: 2 }],
      direct: 3,
      directLayovers: 2,
    });
    const text = describeRouteTypes(summary);
    expect(spaced(text)).toBe('1 Boise relay · 2 Butte relay · 3 direct (2 lay over)');
    // Wraps only between parts, never inside "3 direct (2 lay over)".
    expect(text.split(' · ')).toEqual(['1\u00a0Boise\u00a0relay', '2\u00a0Butte\u00a0relay', '3\u00a0direct\u00a0(2\u00a0lay\u00a0over)']);
  });

  it('describes a DC without relays as direct from the DC', () => {
    expect(spaced(describeRouteTypes(summarizeRouteTypes([route('R1'), route('R2')], [layover('R2')]))))
      .toBe('2 direct from the DC (1 lays over)');
    expect(spaced(describeRouteTypes(summarizeRouteTypes([route('R1')], [])))).toBe('1 direct from the DC');
  });

  it('names the relay yards in the tooltip only when the plan uses them', () => {
    const relayHint = routeTypeHint(summarizeRouteTypes([route('R1', { relay_applied: true, relay_yard: 'Butte' }), route('R2')], []));
    expect(relayHint).toContain('Boise (Sundries) or Butte yard');
    expect(relayHint).toContain('Direct routes run from the DC');
    const directHint = routeTypeHint(summarizeRouteTypes([route('R1'), route('R2')], [layover('R2')]));
    expect(directHint).not.toMatch(/relay|Boise|Butte/i);
    expect(directHint).toContain('lays over after its final delivery');
  });
});
