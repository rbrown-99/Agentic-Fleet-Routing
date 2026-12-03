import type { Route } from '../types';

export function canMoveBetweenRoutes(source: Route, target: Route, policy: 'open' | 'bulkhead'): boolean {
  return source.route_id !== target.route_id
    && !source.consolidated_set && !target.consolidated_set
    && !source.linehaul_partner_route_id && !target.linehaul_partner_route_id
    && (policy === 'open' || source.temperature_group === target.temperature_group);
}

export function temperatureBlockLabel(temp: string): string {
  if (temp === 'AMBIENT') return 'GROCERY';
  if (temp === 'COOLER_34_38F') return 'FRESH';
  if (temp === 'FREEZER_0F') return 'FROZEN';
  if (temp === 'COMBO_COOLER_AMBIENT') return 'FRESH+GRO';
  if (temp === 'COMBO_FREEZER_AMBIENT') return 'FROZEN+GRO';
  if (temp.startsWith('COMBO_')) {
    const parts: string[] = [];
    if (temp.includes('AMBIENT')) parts.push('GRO');
    if (temp.includes('COOLER')) parts.push('FRESH');
    if (temp.includes('FREEZER')) parts.push('FRZ');
    if (parts.length) return parts.join('+');
  }
  return temp;
}

export function friendlyTemperatureLabel(temp: string): string {
  if (temp === 'AMBIENT') return 'Grocery';
  if (temp === 'COOLER_34_38F') return 'Fresh';
  if (temp === 'FREEZER_0F') return 'Frozen';
  const parts: string[] = [];
  if (temp.includes('AMBIENT')) parts.push('Grocery');
  if (temp.includes('COOLER')) parts.push('Fresh');
  if (temp.includes('FREEZER')) parts.push('Frozen');
  return parts.length ? parts.join(' + ') : temp;
}

export function routeDisplayId(routeId: string, temperatureGroup: string): string {
  return temperatureGroup
    ? routeId.replace(temperatureGroup, temperatureBlockLabel(temperatureGroup))
    : routeId;
}

/** "7514" for a single; "7514/7515" for a set, lead then pup. */
export function routeNumberLabel(route: Pick<Route, 'route_number' | 'pup_route_number'>): string {
  if (!route.route_number) return '';
  return route.pup_route_number ? `${route.route_number}/${route.pup_route_number}` : route.route_number;
}