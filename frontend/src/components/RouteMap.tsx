import { useEffect, useMemo, useState } from 'react';
import { MapContainer, TileLayer, CircleMarker, Marker, Polyline, Tooltip, useMap } from 'react-leaflet';
import { RefreshCw } from 'lucide-react';
import L from 'leaflet';
import type { Route, RouteDepot, RelayPlan } from '../types';
import { getStoreBrand, BRAND_LOGO_URL, BRAND_LABEL, type StoreBrand } from '../utils/storeBrand';
import { isAcmeMode, scrubLocationName } from '../utils/brandMode';

const COLORS = ['#e6194B', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#42d4f4', '#f032e6', '#9A6324', '#800000', '#808000', '#000075', '#469990'];

// Per-driver leg colors for the relay overlay (line-haul first, then drivers).
const RELAY_LEG_COLORS = ['#1d4ed8', '#0d9488', '#b45309', '#9333ea', '#dc2626', '#0891b2'];
const MEET_COLOR = '#0d9488';
const YARD_COLOR = '#7c3aed';
const TILE_URL = import.meta.env.VITE_MAP_TILE_URL || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const TILE_ATTRIBUTION = import.meta.env.VITE_MAP_TILE_ATTRIBUTION
  || '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>';

/** Build a Leaflet divIcon that renders a circular store-brand badge with
 *  a colored ring matching the route. Cached by (brand · color · size ·
 *  dimmed) so panning + zooming doesn't churn through new DOM nodes. */
const ICON_CACHE = new Map<string, L.DivIcon>();
function brandIcon(brand: StoreBrand, color: string, size: number, dimmed: boolean): L.DivIcon {
  const key = `${brand}|${color}|${size}|${dimmed ? 1 : 0}`;
  const cached = ICON_CACHE.get(key);
  if (cached) return cached;
  const url = BRAND_LOGO_URL[brand];
  const label = BRAND_LABEL[brand];
  const opacity = dimmed ? 0.25 : 1;
  const html = `
    <div class="brand-marker brand-marker-${brand}" style="--ring:${color};--size:${size}px;--op:${opacity};" title="${label}">
      <img src="${url}" alt="${label}" />
    </div>`;
  const icon = L.divIcon({
    html,
    className: '',  // suppress the default leaflet-div-icon white box
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
    tooltipAnchor: [0, -size / 2],
  });
  ICON_CACHE.set(key, icon);
  return icon;
}

interface Props {
  routes: Route[];
  depot?: RouteDepot | null;
  selectedRouteId?: string;
  onSelectRoute?: (routeId: string | undefined) => void;
  /** Hide every polyline / stop marker except the selected one. When no route
   *  is selected and this is true, the map renders just the DC marker. */
  isolateSelected?: boolean;
  /** Pixels of the map covered on the right side by an overlaid drawer.
   *  When >0, fitBounds reserves that much padding on the right so the
   *  selected route lands in the un-covered (left) portion of the map. */
  drawerWidth?: number;
  /** When set, the map shows this relay's legs (line-haul + delivery legs)
   *  with the meet point + satellite yard, instead of the normal routes. */
  relayPlan?: RelayPlan;
  height?: string | number;
}

/**
 * Listens for changes to the selected route and re-fits the map bounds
 * so the route stays visible inside the un-covered portion of the map.
 *
 * Lives inside <MapContainer> so it can use the `useMap()` hook to grab
 * the live Leaflet map instance. Calls `invalidateSize()` first in case
 * any sibling layout change resized the map's container.
 */
function FitToSelected({
  selectedRoute,
  drawerWidth,
  center,
}: {
  selectedRoute?: Route;
  drawerWidth: number;
  center: [number, number];
}) {
  const map = useMap();
  useEffect(() => {
    if (!selectedRoute || selectedRoute.stops.length === 0) return;
    const points: [number, number][] = [
      center,
      ...selectedRoute.stops.map((s) => [s.latitude, s.longitude] as [number, number]),
    ];
    map.invalidateSize();
    map.fitBounds(points, {
      paddingTopLeft: [40, 40],
      paddingBottomRight: [Math.max(40, drawerWidth + 20), 40],
      maxZoom: 9,
      animate: true,
    });
    // Re-deps on route_id so swapping selection re-fits; drawerWidth so
    // toggling the drawer open/closed re-frames; center is stable.
  }, [selectedRoute?.route_id, drawerWidth, map, center]);
  return null;
}

/** Fit the map to a relay plan (DC + meet + yard + every delivered stop). */
function FitToRelay({
  relayPlan,
  center,
}: {
  relayPlan?: RelayPlan;
  center: [number, number];
}) {
  const map = useMap();
  const key = relayPlan?.source_route_id;
  useEffect(() => {
    if (!relayPlan) return;
    const pts: [number, number][] = [
      center,
      [relayPlan.meet_point.latitude, relayPlan.meet_point.longitude],
      [relayPlan.satellite_yard.latitude, relayPlan.satellite_yard.longitude],
    ];
    relayPlan.legs.forEach((leg) =>
      leg.stops.forEach((s) => pts.push([s.latitude, s.longitude])),
    );
    map.invalidateSize();
    map.fitBounds(pts, { padding: [50, 50], maxZoom: 9, animate: true });
  }, [key, map, center]);  // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}

export default function RouteMap({
  routes,
  depot,
  selectedRouteId,
  onSelectRoute,
  isolateSelected = false,
  drawerWidth = 0,
  relayPlan,
  height = '400px',
}: Props) {
  const [tileError, setTileError] = useState(false);
  const [tileAttempt, setTileAttempt] = useState(0);
  const acme = isAcmeMode();
  const center = useMemo<[number, number] | null>(
    () => depot ? [depot.latitude, depot.longitude] : null,
    [depot?.latitude, depot?.longitude],
  );
  if (!depot || !center) {
    return (
      <div className="note" role="alert">
        Depot location is unavailable for this saved plan. Re-upload the input files
        and optimize a new session to display the route map.
      </div>
    );
  }
  const selectedRoute = routes.find((r) => r.route_id === selectedRouteId);

  // Flatten layers so react-leaflet sees a single children list of LayerComponents.
  const layers: JSX.Element[] = [];

  // ── Relay overlay mode ────────────────────────────────────────────────
  // When a relay plan is focused, show its legs (line-haul + delivery legs)
  // and the meet point + satellite yard instead of the normal routes.
  if (relayPlan) {
    const meet = relayPlan.meet_point;
    const yard = relayPlan.satellite_yard;
    relayPlan.legs.forEach((leg, i) => {
      const color = RELAY_LEG_COLORS[i % RELAY_LEG_COLORS.length];
      const isLineHaul = leg.role === 'LINEHAUL';
      const via = leg.via ?? (isLineHaul || leg.role === 'DELIVERY' ? [meet] : []);
      const pts: [number, number][] = leg.path?.length ? leg.path.map(
        (node): [number, number] => [node.latitude, node.longitude],
      ) : [
        [leg.origin.latitude, leg.origin.longitude],
        ...via.map((node): [number, number] => [node.latitude, node.longitude]),
        ...leg.stops.map((stop): [number, number] => [stop.latitude, stop.longitude]),
        [leg.destination.latitude, leg.destination.longitude],
      ];
      layers.push(
        <Polyline
          key={`relay-leg-${leg.index}`}
          positions={pts}
          pathOptions={{
            color,
            weight: isLineHaul ? 3 : 4,
            opacity: leg.within_hos ? 0.9 : 0.95,
            dashArray: isLineHaul ? '10 8' : (leg.within_hos ? undefined : '4 6'),
          }}
        >
          <Tooltip sticky>
            <strong>{leg.driver_label}</strong><br />
            {Math.round(leg.miles)} mi · {leg.drive_hours.toFixed(1)}h{leg.within_hos ? '' : ' (over HOS)'}
          </Tooltip>
        </Polyline>,
      );
      leg.stops.forEach((s) => {
        layers.push(
          <CircleMarker
            key={`relay-stop-${leg.index}-${s.location_code}`}
            center={[s.latitude, s.longitude]}
            radius={6}
            pathOptions={{ color, fillColor: color, fillOpacity: 0.85, weight: 1.5 }}
          >
            <Tooltip>
              <strong>{acme ? `${scrubLocationName(s.location_code, s.location_name, false, true)} #${s.location_code}` : s.location_code}</strong><br />
              {leg.driver_label}
            </Tooltip>
          </CircleMarker>,
        );
      });
    });
    // Meet point + yard markers (drawn last so they sit on top).
    layers.push(
      <CircleMarker
        key="relay-meet"
        center={[meet.latitude, meet.longitude]}
        radius={9}
        pathOptions={{ color: '#fff', weight: 3, fillColor: MEET_COLOR, fillOpacity: 1 }}
      >
        <Tooltip permanent direction="top">Meet: {meet.name}</Tooltip>
      </CircleMarker>,
    );
    layers.push(
      <CircleMarker
        key="relay-yard"
        center={[yard.latitude, yard.longitude]}
        radius={9}
        pathOptions={{ color: '#fff', weight: 3, fillColor: YARD_COLOR, fillOpacity: 1 }}
      >
        <Tooltip permanent direction="top">Yard: {yard.name}</Tooltip>
      </CircleMarker>,
    );
  } else {
  routes.forEach((r, idx) => {
    const isSelected = !!selectedRouteId && r.route_id === selectedRouteId;
    const dimmed = !!selectedRouteId && !isSelected;
    if (isolateSelected && !isSelected) return;  // skip drawing entirely
    const color = COLORS[idx % COLORS.length];
    const positions: [number, number][] = [
      center,
      ...r.stops.map((s) => [s.latitude, s.longitude] as [number, number]),
      center,
    ];
    layers.push(
      <Polyline
        key={`${r.route_id}-line`}
        positions={positions}
        pathOptions={{
          color,
          weight: isSelected ? 5 : 3,
          opacity: dimmed ? 0.15 : (isSelected ? 0.95 : 0.7),
        }}
        eventHandlers={onSelectRoute ? { click: () => onSelectRoute(r.route_id) } : undefined}
      />
    );
    r.stops.forEach((s) => {
      const brand = getStoreBrand({ location_code: s.location_code, location_name: s.location_name }, acme);
      const acmeLabel = acme ? scrubLocationName(s.location_code, s.location_name, false, true) : '';
      const tooltip = (
        <Tooltip>
          {acme ? (
            <strong>{acmeLabel} #{s.location_code}</strong>
          ) : (
            <>
              <strong>{s.location_code}</strong>
              {brand && <> · {BRAND_LABEL[brand]}</>}
            </>
          )}<br />
          {r.route_id} · stop {s.sequence}<br />
          {s.weight_delivered_lbs.toFixed(0)} lbs · {s.cube_delivered.toFixed(0)} cube
        </Tooltip>
      );
      if (brand) {
        // Branded stop — circular logo badge with the route color as a ring.
        const size = isSelected ? 32 : 26;
        layers.push(
          <Marker
            key={`${r.route_id}-${s.location_code}`}
            position={[s.latitude, s.longitude]}
            icon={brandIcon(brand, color, size, dimmed)}
            eventHandlers={onSelectRoute ? { click: () => onSelectRoute(r.route_id) } : undefined}
          >
            {tooltip}
          </Marker>
        );
      } else {
        // Fallback: plain colored circle for stops with no recognizable brand.
        layers.push(
          <CircleMarker
            key={`${r.route_id}-${s.location_code}`}
            center={[s.latitude, s.longitude]}
            radius={isSelected ? 8 : 6}
            pathOptions={{
              color,
              fillColor: color,
              fillOpacity: dimmed ? 0.2 : 0.8,
              opacity: dimmed ? 0.25 : 1,
              weight: isSelected ? 2.5 : 1,
            }}
            eventHandlers={onSelectRoute ? { click: () => onSelectRoute(r.route_id) } : undefined}
          >
            {tooltip}
          </CircleMarker>
        );
      }
    });
  });
  }

  return (
    <div className="route-map-surface" style={{ height, position: 'relative' }}>
    <MapContainer
      key={`${depot.location_code}:${depot.latitude}:${depot.longitude}`}
      center={center}
      zoom={6}
      fadeAnimation={false}
      style={{ height: '100%', width: '100%' }}
    >
      <TileLayer
        key={tileAttempt}
        attribution={TILE_ATTRIBUTION}
        url={TILE_URL}
        referrerPolicy="origin"
        errorTileUrl={L.Util.emptyImageUrl}
        eventHandlers={{ tileerror: () => setTileError(true) }}
      />
      {layers}
      <CircleMarker center={center} radius={9} pathOptions={{ color: '#222', fillColor: '#fff', fillOpacity: 1, weight: 3 }}>
        <Tooltip permanent>{acme ? `Acme ${depot.location_code}` : depot.location_code}</Tooltip>
      </CircleMarker>
      <FitToSelected
        selectedRoute={relayPlan ? undefined : selectedRoute}
        drawerWidth={drawerWidth}
        center={center}
      />
      <FitToRelay relayPlan={relayPlan} center={center} />
    </MapContainer>
    {tileError && (
      <div className="route-map-error" role="status">
        <span>Basemap unavailable. Route overlays are still visible.</span>
        <button
          type="button"
          aria-label="Retry basemap"
          title="Retry basemap"
          onClick={() => { setTileError(false); setTileAttempt(attempt => attempt + 1); }}
        >
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </div>
    )}
    </div>
  );
}
