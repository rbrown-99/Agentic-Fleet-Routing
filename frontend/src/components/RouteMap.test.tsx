import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import type { RelayPlan, Route, RouteDepot } from '../types';
import RouteMap from './RouteMap';

type Coordinates = [number, number];
const map = vi.hoisted(() => ({ invalidateSize: vi.fn(), fitBounds: vi.fn() }));
const depot: RouteDepot = {
  location_code: '52-DC', location_name: 'Salt Lake City Distribution Center',
  latitude: 40.853, longitude: -111.924,
};

vi.mock('react-leaflet', () => {
  const Layer = ({ children }: { children?: ReactNode }) => <div>{children}</div>;
  return {
    MapContainer: ({ center, children }: { center: Coordinates; children?: ReactNode }) => (
      <div data-testid="route-map" data-center={JSON.stringify(center)}>{children}</div>
    ),
    CircleMarker: ({ center, children }: { center: Coordinates; children?: ReactNode }) => (
      <div data-center={JSON.stringify(center)}>{children}</div>
    ),
    Polyline: ({ positions, children }: { positions: Coordinates[]; children?: ReactNode }) => (
      <div data-testid="route-line" data-positions={JSON.stringify(positions)}>{children}</div>
    ),
    Marker: Layer, Tooltip: Layer,
    useMap: () => map,
    TileLayer: ({ url, attribution, referrerPolicy, eventHandlers }: {
      url: string; attribution: string; referrerPolicy: ReferrerPolicy;
      eventHandlers: { tileerror: () => void };
    }) => (
      <img alt="Basemap tile" src={url} data-attribution={attribution}
        referrerPolicy={referrerPolicy} onError={eventHandlers.tileerror} />
    ),
  };
});

beforeEach(() => vi.clearAllMocks());

function makeRoute(routeId: string): Route {
  return {
    route_id: routeId, trailer_config: "53'", temperature_group: 'AMBIENT',
    stops: [{
      sequence: 1, location_code: 'TEST-STORE', location_name: 'Test store',
      latitude: 41.223, longitude: -111.9738,
      arrival_minutes_from_start: 60, departure_minutes_from_start: 90,
      weight_delivered_lbs: 1000, cube_delivered: 100,
      order_ids: ['order-1'], on_time: true,
    }],
    total_miles: 100, total_minutes: 150, total_weight_lbs: 1000, total_cube: 100,
    weight_capacity_lbs: 40_000, cube_capacity: 2000,
    weight_utilization: 0.025, cube_utilization: 0.05,
    estimated_cost_usd: 500, on_time: true, states_traversed: ['UT'],
  };
}

describe('RouteMap SLC depot', () => {
  it('centers the map and the DC marker on the customer-confirmed location', () => {
    render(<RouteMap routes={[]} depot={depot} />);
    expect(screen.getByTestId('route-map')).toHaveAttribute('data-center', '[40.853,-111.924]');
    expect(screen.getByText('Acme 52-DC').closest('[data-center]'))
      .toHaveAttribute('data-center', '[40.853,-111.924]');
  });

  it.each([false, true])('uses the corrected route endpoints and selection bounds (isolate=%s)', (isolateSelected) => {
    const route = makeRoute('R01');
    render(
      <RouteMap routes={[route, makeRoute('R02')]} depot={depot} selectedRouteId={route.route_id}
        isolateSelected={isolateSelected} />,
    );
    const lines = screen.getAllByTestId('route-line');
    expect(lines).toHaveLength(isolateSelected ? 1 : 2);
    lines.forEach((line) => expect(line).toHaveAttribute(
      'data-positions', '[[40.853,-111.924],[41.223,-111.9738],[40.853,-111.924]]',
    ));
    expect(map.fitBounds).toHaveBeenCalledWith(
      [[40.853, -111.924], [41.223, -111.9738]], expect.any(Object),
    );
  });

  it('keeps only the corrected DC marker when isolation has no selection', () => {
    render(<RouteMap routes={[makeRoute('R01')]} depot={depot} isolateSelected />);
    expect(screen.queryByTestId('route-line')).not.toBeInTheDocument();
    expect(screen.getByText('Acme 52-DC').closest('[data-center]'))
      .toHaveAttribute('data-center', '[40.853,-111.924]');
  });

  it('uses the corrected DC for relay line-hauls without moving the meet point or yard', () => {
    const route = makeRoute('R01');
    const dc = { code: '52-DC', name: 'SLC DC', role: 'DC' as const, latitude: 40.853, longitude: -111.924 };
    const meet = { code: 'MEET', name: 'Meet point', role: 'MEET' as const, latitude: 42.92, longitude: -114.94 };
    const yard = { code: 'YARD', name: 'Satellite yard', role: 'YARD' as const, latitude: 43.61, longitude: -116.35 };
    const relayPlan: RelayPlan = {
      source_route_id: route.route_id, lane_name: 'Boise Valley',
      temperature_group: route.temperature_group, trailer_config: route.trailer_config,
      meet_point: meet, satellite_yard: yard,
      legs: [{
        index: 0, role: 'LINEHAUL', driver_label: 'Line-haul driver',
        trailer_config: route.trailer_config, origin: dc, destination: dc, stops: [],
        miles: 200, minutes: 240, drive_hours: 4, within_hos: true, est_cost_usd: 500,
      }, {
        index: 1, role: 'DELIVERY', driver_label: 'Delivery driver',
        trailer_config: route.trailer_config, origin: yard, destination: yard, stops: route.stops,
        miles: 100, minutes: 180, drive_hours: 2.5, within_hos: true, est_cost_usd: 250,
      }],
      n_drivers: 2, total_miles: 300, total_cost_usd: 750,
      original_miles: 300, original_cost_usd: 900, original_drive_hours: 6.5,
      max_leg_drive_hours: 4, fits_hos: true, notes: [],
    };
    const { rerender } = render(<RouteMap routes={[route]} depot={depot} relayPlan={relayPlan} />);
    const [linehaul, delivery] = screen.getAllByTestId('route-line');
    expect(linehaul).toHaveAttribute(
      'data-positions', '[[40.853,-111.924],[42.92,-114.94],[40.853,-111.924]]',
    );
    expect(delivery).toHaveAttribute(
      'data-positions', '[[43.61,-116.35],[42.92,-114.94],[41.223,-111.9738],[43.61,-116.35]]',
    );
    expect(map.fitBounds).toHaveBeenCalledWith(
      [[40.853, -111.924], [42.92, -114.94], [43.61, -116.35], [41.223, -111.9738]],
      expect.any(Object),
    );
    rerender(<RouteMap routes={[route]} depot={depot} relayPlan={{
      ...relayPlan,
      legs: [relayPlan.legs[0], { ...relayPlan.legs[1], via: [meet, yard] }],
    }} />);
    expect(screen.getAllByTestId('route-line')[1]).toHaveAttribute(
      'data-positions', '[[43.61,-116.35],[42.92,-114.94],[43.61,-116.35],[41.223,-111.9738],[43.61,-116.35]]',
    );
    rerender(<RouteMap routes={[route]} depot={depot} relayPlan={{
      ...relayPlan,
      legs: [{
        ...relayPlan.legs[1],
        path: [
          yard, meet, yard,
          { code: 'FIRST', name: 'Trailer 1 stop', role: 'STORE', latitude: 43.8, longitude: -116.1 },
          yard,
          { code: 'SECOND', name: 'Trailer 2 stop', role: 'STORE', latitude: 43.9, longitude: -116.2 },
          yard,
        ],
      }],
    }} />);
    expect(screen.getByTestId('route-line')).toHaveAttribute(
      'data-positions', '[[43.61,-116.35],[42.92,-114.94],[43.61,-116.35],[43.8,-116.1],[43.61,-116.35],[43.9,-116.2],[43.61,-116.35]]',
    );
    const revisedPlan: RelayPlan = {
      ...relayPlan,
      legs: [{
        ...relayPlan.legs[0],
        origin: { ...dc, latitude: 40.8528, longitude: -111.925 },
        destination: { ...dc, latitude: 40.8528, longitude: -111.925 },
      }],
    };
    rerender(<RouteMap routes={[route]} depot={depot} relayPlan={revisedPlan} />);
    expect(screen.getByTestId('route-line')).toHaveAttribute(
      'data-positions', '[[40.8528,-111.925],[42.92,-114.94],[40.8528,-111.925]]',
    );
  });

  it('uses backend-provided historical coordinates rather than substituting the current correction', () => {
    const historicalDepot = { ...depot, latitude: 40.8528, longitude: -111.925 };
    render(<RouteMap routes={[makeRoute('R01')]} depot={historicalDepot} />);
    expect(screen.getByText('Acme 52-DC').closest('[data-center]'))
      .toHaveAttribute('data-center', '[40.8528,-111.925]');
    expect(screen.getByTestId('route-line')).toHaveAttribute(
      'data-positions', '[[40.8528,-111.925],[41.223,-111.9738],[40.8528,-111.925]]',
    );
  });

  it('reframes the map when a different backend depot is supplied', () => {
    const route = makeRoute('R01');
    const { rerender } = render(<RouteMap routes={[route]} selectedRouteId="R01" depot={depot} />);
    const oldMap = screen.getByTestId('route-map');
    const otherDepot = { ...depot, location_code: 'OTHER-DC', latitude: 41.5, longitude: -112.1 };
    rerender(<RouteMap routes={[route]} selectedRouteId="R01" depot={otherDepot} />);
    expect(screen.getByTestId('route-map')).not.toBe(oldMap);
    expect(screen.getByText('Acme OTHER-DC').closest('[data-center]'))
      .toHaveAttribute('data-center', '[41.5,-112.1]');
    expect(screen.getByTestId('route-line')).toHaveAttribute(
      'data-positions', '[[41.5,-112.1],[41.223,-111.9738],[41.5,-112.1]]',
    );
    expect(map.fitBounds).toHaveBeenLastCalledWith(
      [[41.5, -112.1], [41.223, -111.9738]], expect.any(Object),
    );
  });

  it.each([undefined, null])('does not invent an origin when saved depot metadata is %s', (missing) => {
    const { rerender } = render(<RouteMap routes={[makeRoute('R01')]} depot={missing} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Depot location is unavailable');
    expect(screen.queryByTestId('route-map')).not.toBeInTheDocument();
    rerender(<RouteMap routes={[makeRoute('R01')]} depot={depot} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByTestId('route-map')).toBeInTheDocument();
  });
});

describe('RouteMap basemap', () => {
  it('uses the documented OSM endpoint, attribution, and an origin referrer', () => {
    render(<RouteMap routes={[]} depot={depot} />);
    const tile = screen.getByAltText('Basemap tile');
    expect(tile).toHaveAttribute('src', 'https://tile.openstreetmap.org/{z}/{x}/{y}.png');
    expect(tile).toHaveAttribute('referrerpolicy', 'origin');
    expect(tile.getAttribute('data-attribution')).toContain('https://www.openstreetmap.org/copyright');
  });

  it('keeps overlays visible and retries only on request after tile failure', () => {
    render(<RouteMap routes={[]} depot={depot} />);
    const failedTile = screen.getByAltText('Basemap tile');
    fireEvent.error(failedTile);
    expect(screen.getByRole('status')).toHaveTextContent('Basemap unavailable');
    expect(screen.getByText('Acme 52-DC')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry basemap' }));
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.getByAltText('Basemap tile')).not.toBe(failedTile);
  });
});