import { describe, expect, it } from 'vitest';
import { canMoveBetweenRoutes, friendlyTemperatureLabel, routeDisplayId, temperatureBlockLabel } from './routeLabels';
import type { Route } from '../types';

describe('route labels', () => {
  it('allows cross-commodity moves only in open mode and excludes yard pairs', () => {
    const source = { route_id: 'R1', temperature_group: 'AMBIENT' } as Route;
    const target = { route_id: 'R2', temperature_group: 'COOLER_34_38F' } as Route;
    expect(canMoveBetweenRoutes(source, target, 'open')).toBe(true);
    expect(canMoveBetweenRoutes(source, target, 'bulkhead')).toBe(false);
    expect(canMoveBetweenRoutes(source, source, 'open')).toBe(false);
    expect(canMoveBetweenRoutes(source, { ...target, linehaul_partner_route_id: 'R3' }, 'open')).toBe(false);
  });
  it('uses one Grocery label across route-board surfaces', () => {
    expect(temperatureBlockLabel('AMBIENT')).toBe('GROCERY');
    expect(friendlyTemperatureLabel('AMBIENT')).toBe('Grocery');
    expect(routeDisplayId("R03-40'-AMBIENT", 'AMBIENT')).toBe("R03-40'-GROCERY");
  });

  it('keeps the canonical route id unchanged when no raw temperature token is present', () => {
    expect(routeDisplayId('R03-custom', 'AMBIENT')).toBe('R03-custom');
  });

  it('labels combined temperature groups for dispatchers', () => {
    expect(routeDisplayId(
      'R06-40+40-COMBO_FREEZER_AMBIENT',
      'COMBO_FREEZER_AMBIENT',
    )).toBe('R06-40+40-FROZEN+GRO');
  });
});