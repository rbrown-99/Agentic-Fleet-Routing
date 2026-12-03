import type { ExceptionItem, Route } from '../types';

/**
 * Route counts in the dispatcher's own terms (Fleet Operations, 2026-09-23): routes
 * covered by a relay are counted per relay, and every other route runs direct
 * from the DC with one driver ("23 routes - 5 Boise relay - 6 Butte relay = 12
 * DSD routes"). A direct route that cannot get back inside 11h driving / 14h
 * duty lays over after its final delivery.
 */
const RELAY_DISPLAY_NAME: Record<string, string> = { Sundries: 'Boise' };

const RELAY_HINT = 'Relay routes hand the trailer to a second driver at the Boise (Sundries) or Butte yard. ';
const DIRECT_HINT = 'Direct routes run from the DC with one driver (DSD). A direct route that cannot return '
  + 'inside 11h driving / 14h duty lays over after its final delivery, with all product delivered first.';

/** Tooltip for the route-type line. Relay yards are named only when the plan
 *  uses them, so a DC without relay lanes (Denver) is not told about SLC's. */
export function routeTypeHint(summary: RouteTypeSummary): string {
  return summary.relays.length > 0 ? RELAY_HINT + DIRECT_HINT : DIRECT_HINT;
}

export interface RouteTypeSummary {
  relays: { name: string; count: number }[];
  direct: number;
  directLayovers: number;
}

/** Relay name for a route covered by a relay or a Sundries/Butte set, otherwise null. */
export function relayNameOf(route: Route): string | null {
  const yard = route.relay_applied
    ? route.relay_yard ?? route.relay_lane ?? 'Relay'
    : route.consolidated_set ? route.break_yard ?? 'Yard' : null;
  return yard === null ? null : RELAY_DISPLAY_NAME[yard] ?? yard;
}

export function summarizeRouteTypes(routes: Route[], exceptions: ExceptionItem[]): RouteTypeSummary {
  const layoverRoutes = new Set(
    exceptions.filter(item => item.code === 'LAYOVER_AFTER_DELIVERY').map(item => item.route_id),
  );
  const relayCounts = new Map<string, number>();
  let direct = 0;
  let directLayovers = 0;
  for (const route of routes) {
    const relay = relayNameOf(route);
    if (relay) {
      relayCounts.set(relay, (relayCounts.get(relay) ?? 0) + 1);
    } else {
      direct += 1;
      if (layoverRoutes.has(route.route_id)) directLayovers += 1;
    }
  }
  const relays = [...relayCounts].map(([name, count]) => ({ name, count }));
  return { relays, direct, directLayovers };
}

/** Non-breaking spaces inside each part, so the line only wraps between parts. */
const keepTogether = (part: string) => part.replace(/ /g, '\u00a0');

export function describeRouteTypes(summary: RouteTypeSummary): string {
  const layovers = summary.directLayovers === 0
    ? ''
    : ` (${summary.directLayovers} ${summary.directLayovers === 1 ? 'lays' : 'lay'} over)`;
  if (summary.relays.length === 0) return keepTogether(`${summary.direct} direct from the DC${layovers}`);
  return [
    ...summary.relays.map(relay => `${relay.count} ${relay.name} relay`),
    `${summary.direct} direct${layovers}`,
  ].map(keepTogether).join(' · ');
}
