import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ExceptionItem, Route, RouteDepot } from '../types';
import PlanReviewPanel from './PlanReviewPanel';
import RouteDetailDrawer from './RouteDetailDrawer';
import RouteSummaryTable from './RouteSummaryTable';

vi.mock('./RouteMap', () => ({
  default: ({ selectedRouteId, depot }: { selectedRouteId?: string; depot?: RouteDepot | null }) => (
    <div data-testid="route-detail-map" data-depot={JSON.stringify(depot)}>Map for {selectedRouteId}</div>
  ),
}));

function makeRoute(routeId: string, overrides: Partial<Route> = {}): Route {
  return {
    route_id: routeId,
    trailer_config: "48'",
    temperature_group: 'AMBIENT',
    stops: [],
    total_miles: 100,
    total_minutes: 480,
    total_weight_lbs: 20_000,
    total_cube: 900,
    weight_capacity_lbs: 40_000,
    cube_capacity: 1_800,
    weight_utilization: 0.5,
    cube_utilization: 0.5,
    estimated_cost_usd: 500,
    on_time: true,
    states_traversed: ['UT'],
    ...overrides,
  };
}

describe('dispatcher workspace', () => {
  it('describes an intact set without claiming a Butte trailer split', () => {
    const route = makeRoute('R01-40+40', { intact_set: true, trailer_config: '40+40' });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);
    expect(screen.getByText('Intact set.')).toBeVisible();
    expect(screen.getByText(/handled by one delivery driver/)).toBeVisible();
    expect(screen.queryByText(/then splits to singles/)).not.toBeInTheDocument();
  });

  it('surfaces an old Butte split as a replan requirement, not an operating instruction', () => {
    const route = makeRoute('R01-40+40', { consolidated_set: true, break_yard: 'Butte' });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);
    expect(screen.getByRole('alert')).toHaveTextContent('outdated yard split');
    expect(screen.queryByText('Doubles set.')).not.toBeInTheDocument();
  });

  it('uses the result depot in the trip labels, route sequence, and map', () => {
    const depot: RouteDepot = {
      location_code: 'ACTUAL-DC', location_name: 'Selected distribution center',
      latitude: 41.5, longitude: -112.1,
    };
    const route = makeRoute('R01');
    const { container } = render(
      <>
        <RouteSummaryTable routes={[route]} depotCode={depot.location_code} />
        <RouteDetailDrawer route={route} allRoutes={[route]} depot={depot} onClose={vi.fn()} />
      </>,
    );
    expect(screen.getByTestId('route-detail-map')).toHaveAttribute('data-depot', JSON.stringify(depot));
    expect(container.querySelectorAll('.drawer-stop-dc strong')).toHaveLength(2);
    container.querySelectorAll('.drawer-stop-dc strong').forEach(node => {
      expect(node).toHaveTextContent('ACTUAL-DC');
    });
    expect(screen.getByText(/Selected distribution center/)).toBeVisible();
    expect(container.querySelector('.route-table-scroll tbody > tr')).toHaveTextContent('ACTUAL-DC');
    expect(screen.queryByText('SLC-DC')).not.toBeInTheDocument();
  });

  it('shows next-day stop times in the route drawer', () => {
    const route = makeRoute('R10-53-COOLER_34_38F', {
      stops: [{
        sequence: 1,
        location_code: 'D101',
        location_name: 'Denver overnight store',
        latitude: 39.7,
        longitude: -104.9,
        arrival_minutes_from_start: 1575,
        departure_minutes_from_start: 1605,
        window_close_minutes: 1680,
        weight_delivered_lbs: 1200,
        cube_delivered: 90,
        order_ids: ['O1'],
        on_time: true,
      }],
    });

    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);

    expect(screen.getByText(/Arr 02:15 \(\+1\) →/)).toBeVisible();
    expect(screen.getByText(/Dep 02:45 \(\+1\)/)).toBeVisible();
    expect(screen.getByText(/Window closes 04:00 \(\+1\)/)).toBeVisible();
  });

  it('filters and searches routes and shows trailer body badges', () => {
    const clean = makeRoute('R01-53-AMBIENT', {
      trailer_config: "53'",
      trailer_body: 'dry',
      stops: [{ sequence: 1, location_code: '1001', location_name: 'Aurora', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    const problem = makeRoute('R02-53-FREEZER_0F', {
      trailer_config: "53'",
      temperature_group: 'FREEZER_0F',
      trailer_body: 'reefer',
      on_time: false,
      stops: [{ sequence: 1, location_code: '2002', location_name: 'Boulder', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: false }],
    });
    render(<RouteSummaryTable routes={[clean, problem]} />);

    expect(screen.getByText('Dry van')).toBeVisible();
    expect(screen.getByText('Reefer')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Needs action' }));
    expect(screen.queryByText('R01-53-GROCERY')).not.toBeInTheDocument();
    expect(screen.getByText('R02-53-FROZEN')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'All' }));
    fireEvent.change(screen.getByPlaceholderText('Search route/store'), { target: { value: 'Aurora' } });
    expect(screen.getByText('R01-53-GROCERY')).toBeVisible();
    expect(screen.queryByText('R02-53-FROZEN')).not.toBeInTheDocument();
  });

  it('labels a Frozen + Fresh route as a multi-temp reefer', () => {
    const mixed = makeRoute('R01-53-MIXED', {
      trailer_config: "53'",
      temperature_group: 'MIXED_COMMODITIES',
      trailer_body: 'multi_temp',
      stops: [{ sequence: 1, location_code: '3003', location_name: 'Denver', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 120, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    render(<RouteSummaryTable routes={[mixed]} />);

    const pill = screen.getByText('Multi-temp');
    expect(pill).toBeVisible();
    expect(pill).toHaveClass('equipment-multi_temp');
    expect(pill.closest('td')).toHaveTextContent("R53'");
  });

  it('shows and searches SLC route numbers', () => {
    const numbered = makeRoute('R16-53-AMBIENT', {
      route_number: '4516',
      stops: [{ sequence: 1, location_code: '1001', location_name: 'Ogden', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    const other = makeRoute('R17-53-AMBIENT', {
      route_number: '4517',
      stops: [{ sequence: 1, location_code: '2002', location_name: 'Provo', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    render(<RouteSummaryTable routes={[numbered, other]} />);

    expect(screen.getByText('Route 4516')).toBeVisible();
    expect(screen.getByText('R16-53-GROCERY')).toBeVisible();
    fireEvent.change(screen.getByPlaceholderText('Search route/store'), { target: { value: '4516' } });
    expect(screen.getByText('Route 4516')).toBeVisible();
    expect(screen.queryByText('Route 4517')).not.toBeInTheDocument();
  });

  it('lists the route number of each relay leg', () => {
    const relayed = makeRoute('R12-40+40-AMBIENT', {
      route_number: '7512',
      relay_route_numbers: ['7512', '7512R', '7512R1'],
      stops: [{ sequence: 1, location_code: '1001', location_name: 'Helena', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    render(<RouteSummaryTable routes={[relayed]} />);

    expect(screen.getByText('Route 7512')).toBeVisible();
    expect(screen.getByText(/legs 7512 \/ 7512R \/ 7512R1/)).toBeVisible();
  });

  it('shows a set by its lead and pup numbers and finds it by either', () => {
    // Operating policy: lead 7514, pup 7515.
    const set = makeRoute('R14-40+40-AMBIENT', {
      trailer_config: '40+40', route_number: '7514', pup_route_number: '7515',
      stops: [{ sequence: 1, location_code: '1001', location_name: 'Helena', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    const single = makeRoute('R16-53-AMBIENT', {
      route_number: '7516',
      stops: [{ sequence: 1, location_code: '2002', location_name: 'Provo', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true }],
    });
    render(<RouteSummaryTable routes={[set, single]} />);

    expect(screen.getByText('Route 7514/7515')).toHaveAttribute('title', 'Lead trailer 7514, pup 7515');
    expect(screen.getByText('Route 7516')).toBeVisible();
    fireEvent.change(screen.getByPlaceholderText('Search route/store'), { target: { value: '7515' } });
    expect(screen.getByText('Route 7514/7515')).toBeVisible();
    expect(screen.queryByText('Route 7516')).not.toBeInTheDocument();
  });

  it('shows each trailer of a set with its route number and a store on both', () => {
    const load = (position: 'lead' | 'pup', number: string, cube: number, limit: number) => ({
      position, trailer_config: "40'", route_number: number, weight_lbs: 23000, cube,
      cases: 250, cube_capacity: 1530, weight_limit_lbs: limit, source: 'planned' as const,
      stops: [{
        location_code: '130', location_name: 'Boise', weight_lbs: 23000, cube, cases: 250, split: true,
        lines: [{ order_id: '130-PRO', commodity_group: 'PRODUCE', commodity_raw: 'PRO', weight_lbs: 23000, cube, cases: 250, share: 0.5 }],
      }],
    });
    const route = makeRoute('R14-40+40-AMBIENT', {
      trailer_config: '40+40', route_number: '7514', pup_route_number: '7515',
      trailer_loads: [load('lead', '7514', 1000, 34000), load('pup', '7515', 900, 23000)],
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);

    expect(screen.getByText('Route 7514/7515', { selector: '.drawer-route-id' })).toBeVisible();
    const lead = screen.getByRole('region', { name: 'Lead trailer 7514' });
    const pup = screen.getByRole('region', { name: 'Pup trailer 7515' });
    expect(lead).toHaveTextContent("Lead 40'");
    expect(lead).toHaveTextContent('23,000 of 34,000 lb · 1,000 of 1,530 ft³');
    expect(pup).toHaveTextContent('23,000 of 23,000 lb · 900 of 1,530 ft³');
    expect(screen.getAllByText('Both trailers')).toHaveLength(2);
    expect(screen.getAllByText('250 cases of PRO')).toHaveLength(2);
    expect(screen.getByText(/the lead stays the heavier trailer/)).toBeVisible();
    expect(screen.getByText(/at most 34,000 lb on a 40\/40/)).toBeVisible();
  });

  it('marks a store a Sundries relay delivers on the way, once with both trailers', () => {
    // Operating policy: store 130 is delivered from Bliss with
    // both trailers at once; store 101 rides its trailer's own tour.
    const load = (position: 'lead' | 'pup', number: string) => ({
      position, trailer_config: "40'", route_number: number, weight_lbs: 12000, cube: 1100,
      cases: 250, cube_capacity: 1530, weight_limit_lbs: 34000, source: 'relay_tour' as const,
      stops: [
        {
          location_code: '130', location_name: 'Hailey', weight_lbs: 8000, cube: 700, cases: 150,
          split: true, en_route: true, lines: [],
        },
        {
          location_code: '101', location_name: 'Boise', weight_lbs: 4000, cube: 400, cases: 100,
          split: false, lines: [],
        },
      ],
    });
    const route = makeRoute('R01-40+40-AMBIENT', {
      trailer_config: '40+40', route_number: '7501', pup_route_number: '7502',
      relay_applied: true, relay_yard: 'Sundries',
      trailer_loads: [load('lead', '7501'), load('pup', '7502')],
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);

    expect(screen.getAllByText('On the way')).toHaveLength(2);
    expect(screen.getByText(/except store 130, delivered once with both trailers on the way/)).toBeVisible();
    expect(screen.getByText(/Stores 4139, 22940, 130 and 165 are delivered on the way/)).toBeVisible();
  });

  it('says a Sundries relay without such a store delivers each trailer on its own tour', () => {
    const load = (position: 'lead' | 'pup', number: string) => ({
      position, trailer_config: "40'", route_number: number, weight_lbs: 12000, cube: 1100,
      cases: 250, cube_capacity: 1530, weight_limit_lbs: 34000, source: 'relay_tour' as const,
      stops: [{
        location_code: '101', location_name: 'Boise', weight_lbs: 4000, cube: 400, cases: 100,
        split: false, lines: [],
      }],
    });
    const route = makeRoute('R02-40+40-AMBIENT', {
      trailer_config: '40+40', route_number: '7503', pup_route_number: '7504',
      trailer_loads: [load('lead', '7503'), load('pup', '7504')],
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);

    expect(screen.queryByText('On the way')).not.toBeInTheDocument();
    expect(screen.getByText(/so a store on both trailers gets two deliveries\. Acme/)).toBeVisible();
  });

  it('calls same-route move with the requested target index', () => {
    const onMoveStop = vi.fn();
    const route = makeRoute('R01', {
      stops: [
        { sequence: 1, location_code: '1001', location_name: 'First', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
        { sequence: 2, location_code: '2002', location_name: 'Second', latitude: 1, longitude: 1, arrival_minutes_from_start: 100, departure_minutes_from_start: 130, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
      ],
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} onMoveStop={onMoveStop} />);

    fireEvent.click(screen.getAllByRole('button', { name: 'Move up' })[1]);
    expect(onMoveStop).toHaveBeenCalledWith({
      stopLocationCode: '2002',
      toRouteId: 'R01',
      targetIndex: 0,
    });
  });

  it('lets the router reorder a relay route and says the delivery driver keeps the order', () => {
    const route = makeRoute('R01', {
      relay_applied: true,
      stops: [
        { sequence: 1, location_code: '1001', location_name: 'First', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
        { sequence: 2, location_code: '2002', location_name: 'Second', latitude: 1, longitude: 1, arrival_minutes_from_start: 100, departure_minutes_from_start: 130, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
      ],
    });
    const onMoveStop = vi.fn();
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} onMoveStop={onMoveStop} />);

    const moveUp = screen.getAllByRole('button', { name: 'Move up' })[1];
    expect(moveUp).toBeEnabled();
    expect(moveUp).toHaveAttribute('title', 'Move stop up. The relay delivery driver runs the stops in this order.');
    fireEvent.click(moveUp);
    expect(onMoveStop).toHaveBeenCalledWith({ stopLocationCode: '2002', toRouteId: 'R01', targetIndex: 0 });
  });

  it('keeps same-route reorder disabled on consolidated sets', () => {
    const route = makeRoute('R01', {
      consolidated_set: true,
      stops: [
        { sequence: 1, location_code: '1001', location_name: 'First', latitude: 1, longitude: 1, arrival_minutes_from_start: 60, departure_minutes_from_start: 90, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
        { sequence: 2, location_code: '2002', location_name: 'Second', latitude: 1, longitude: 1, arrival_minutes_from_start: 100, departure_minutes_from_start: 130, weight_delivered_lbs: 1, cube_delivered: 1, order_ids: [], on_time: true },
      ],
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} onMoveStop={vi.fn()} />);

    expect(screen.getAllByRole('button', { name: 'Move down' })[0]).toBeDisabled();
    expect(screen.getAllByRole('button', { name: 'Move up' })[1]).toBeDisabled();
  });

  it('keeps route cost math visible without a disclosure control', () => {
    const route = makeRoute('R01-48-AMBIENT', {
      relay_recommended: true,
      relay_lane: 'Boise Valley',
      relay_yard: 'Sundries',
      cost_breakdown: {
        lines: [{ label: 'Line-haul', detail: '100 mi x $3.63/mi', amount: 363 }],
        total: 363,
      },
    });
    const exceptions: ExceptionItem[] = [
      {
        severity: 'VIOLATION',
        code: 'CUBE_OVER_CAPACITY',
        message: `${route.route_id} cube 1,900 exceeds degraded cap 1,800`,
        route_id: route.route_id,
      },
      {
        severity: 'WARNING',
        code: 'WEIGHT_NEAR_CAPACITY',
        message: `${route.route_id} weight is at 96% of capacity`,
        route_id: route.route_id,
      },
    ];
    const { container } = render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={exceptions}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByRole('heading', { name: 'Cost math' })).toBeVisible();
    expect(screen.getByTestId('route-detail-map')).toHaveTextContent(route.route_id);
    expect(screen.getByText('100 mi x $3.63/mi')).toBeVisible();
    expect(screen.getByText('Relay turn required.')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'What needs attention' })).toBeVisible();
    expect(screen.getByText('Cube over capacity')).toBeVisible();
    expect(screen.getByText('CUBE_OVER_CAPACITY')).toBeVisible();
    expect(screen.getByText('cube 1,900 exceeds degraded cap 1,800')).toBeVisible();
    expect(screen.getByText('1 action')).toBeVisible();
    expect(screen.getByText('1 warning')).toBeVisible();
    expect(container.querySelector('details.drawer-cost')).not.toBeInTheDocument();
    expect(container.querySelector('section.drawer-cost')).toBeInTheDocument();
  });

  it('explains a layover-check re-plan next to the cost math', () => {
    const decision = 'Re-planned to return the same day: the layover plan for this freight cost $1,000 plus a $224 layover estimate; this plan costs $1,100.';
    const route = makeRoute('R03-53-AMBIENT', {
      layover_decision: decision,
      cost_breakdown: { lines: [{ label: 'Drive', detail: '200 min x $3.88', amount: 776 }], total: 776 },
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);
    expect(screen.getByTestId('layover-decision')).toHaveTextContent(`Layover check. ${decision}`);
  });

  it('shows no layover note when the check left the route alone', () => {
    const route = makeRoute('R04-53-AMBIENT', {
      cost_breakdown: { lines: [{ label: 'Drive', detail: '200 min x $3.88', amount: 776 }], total: 776 },
    });
    render(<RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />);
    expect(screen.queryByTestId('layover-decision')).not.toBeInTheDocument();
  });

  it('says where the Frozen store went next to the cost math, and nothing when it stayed', () => {
    const decision = 'Frozen store 4023 was stop 1 of 2 and is now the last stop (Acme SLC).';
    const moved = makeRoute('R05-48+28-AMBIENT', {
      frozen_last_decision: decision,
      cost_breakdown: { lines: [{ label: 'Drive', detail: '200 min x $3.88', amount: 776 }], total: 776 },
    });
    const { unmount } = render(<RouteDetailDrawer route={moved} allRoutes={[moved]} onClose={vi.fn()} />);
    expect(screen.getByTestId('frozen-last-decision')).toHaveTextContent(`Frozen last-stop check. ${decision}`);
    unmount();

    const alone = makeRoute('R06-48+28-AMBIENT', {
      cost_breakdown: { lines: [{ label: 'Drive', detail: '200 min x $3.88', amount: 776 }], total: 776 },
    });
    render(<RouteDetailDrawer route={alone} allRoutes={[alone]} onClose={vi.fn()} />);
    expect(screen.queryByTestId('frozen-last-decision')).not.toBeInTheDocument();
  });

  it('sorts unresolved route problems ahead of healthy routes', () => {
    const healthy = makeRoute('R01-48-AMBIENT');
    const problem = makeRoute('R02-48-AMBIENT');
    const exceptions: ExceptionItem[] = [{
      severity: 'VIOLATION',
      code: 'WEIGHT_OVER_CAPACITY',
      message: 'Route is over weight capacity',
      route_id: problem.route_id,
    }];
    const { container } = render(
      <RouteSummaryTable routes={[healthy, problem]} exceptions={exceptions} />,
    );

    const rows = container.querySelectorAll('.route-table-scroll tbody > tr');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('R02-48-GROCERY');
    expect(rows[0]).toHaveClass('route-row-critical');
    expect(rows[1]).toHaveTextContent('R01-48-GROCERY');
    expect(screen.getByText('Release blockers first')).toBeVisible();
  });

  it('keeps a near-empty lane in review instead of treating it as a release action', () => {
    const nearEmpty = makeRoute('R03-40+40-FREEZER_0F', {
      weight_utilization: 0.01,
      cube_utilization: 0.02,
    });
    const { container } = render(
      <RouteSummaryTable routes={[nearEmpty]} exceptions={[]} />,
    );

    expect(screen.getByText('1 review')).toBeVisible();
    expect(screen.queryByText('1 action')).not.toBeInTheDocument();
    expect(screen.getByText('Near-empty')).toBeVisible();
    expect(screen.getByText(/Low-volume freight may be expected/)).toBeVisible();
    expect(container.querySelector('tbody > tr')).toHaveClass('route-row-warning');
  });

  it('labels default relay coverage as a planning assumption', () => {
    const route = makeRoute('R03-48-AMBIENT', {
      relay_recommended: true,
      relay_applied: true,
      relay_capacity_assumed: true,
      relay_lane: 'Montana',
      relay_yard: 'Butte',
    });

    render(
      <RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />,
    );

    expect(screen.getByText('Relay planned.')).toBeVisible();
    expect(screen.getByText(/assumes an available turn on the Montana lane/)).toBeVisible();
    expect(screen.getByText('Drive / duty')).toBeVisible();
    expect(screen.getByText(/Provisional Butte relay/)).toBeVisible();
    expect(screen.queryByText('Relay covered.')).not.toBeInTheDocument();
  });

  it('shows materialized relay driver legs and adjusted execution status', () => {
    const route = makeRoute('R03-48-AMBIENT', {
      relay_recommended: true,
      relay_applied: true,
      relay_capacity_assumed: false,
      relay_artifacts_ready: true,
      relay_driver_count: 3,
      relay_max_leg_drive_hours: 9.7,
      relay_lane: 'Montana',
      relay_yard: 'Butte',
    });

    render(
      <RouteDetailDrawer route={route} allRoutes={[route]} onClose={vi.fn()} />,
    );

    expect(screen.getByText('Relay execution ready.')).toBeVisible();
    expect(screen.getByText(/3 driver legs are materialized through Butte/)).toBeVisible();
    expect(screen.getByText(/longest leg is 9.7h/)).toBeVisible();
    expect(screen.getByText('Aggregate drive / duty')).toBeVisible();
    expect(screen.getByText(/3 validated driver legs/)).toBeVisible();
  });

  it('blocks a staffed relay whose generated driver legs still exceed HOS', () => {
    const route = makeRoute('R17-48-COOLER_34_38F', {
      relay_recommended: true,
      relay_applied: true,
      relay_capacity_assumed: false,
      relay_artifacts_ready: false,
      relay_driver_count: 4,
      relay_max_leg_drive_hours: 11.7,
      relay_block_code: 'RELAY_LEGS_HOS_EXCEEDED',
      relay_block_message: 'R17 cannot be released through Butte: Driver C is 11.7h, 42 min over the 11.0h limit while serving 3433. Configure an approved Highline/Glendive handoff; another Butte turn alone does not shorten this leg.',
      relay_lane: 'Montana',
      relay_yard: 'Butte',
    });

    render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        onClose={vi.fn()}
        sessionId="session-1"
        releaseReady={false}
      />,
    );

    expect(screen.getByText('Relay execution blocked.')).toBeVisible();
    expect(screen.getByText(/Driver C is 11.7h, 42 min over/)).toBeVisible();
    expect(screen.getByText(/another Butte turn alone does not shorten this leg/)).toBeVisible();
    expect(screen.getByText(/Longest generated leg 11.7h; release blocked/)).toBeVisible();
    expect(screen.getByText(/Driver schedule locked until all plan release checks pass/)).toBeVisible();
    expect(screen.queryByRole('link', { name: /Driver schedule/ })).not.toBeInTheDocument();
  });

  it('presents paired solo-hours findings as one dispatcher action', () => {
    const route = makeRoute('R04-48-AMBIENT');
    const exceptions: ExceptionItem[] = [
      {
        severity: 'VIOLATION',
        code: 'DRIVER_HOURS_EXCEEDED',
        message: `${route.route_id} duration 14.0h exceeds 11.0h driver max`,
        route_id: route.route_id,
      },
      {
        severity: 'VIOLATION',
        code: 'LAYOVER_REQUIRED',
        message: `${route.route_id} duration 14.0h exceeds the solo HOS cap; re-cluster or split`,
        route_id: route.route_id,
      },
    ];
    const { container } = render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={exceptions}
        onClose={vi.fn()}
      />,
    );

    expect(container.querySelectorAll('.drawer-finding-v')).toHaveLength(1);
    expect(screen.getByText('Relay or re-cluster required')).toBeVisible();
    expect(screen.getByText('2 HOS checks')).toHaveAttribute(
      'title',
      'LAYOVER_REQUIRED · DRIVER_HOURS_EXCEEDED',
    );
    expect(screen.getByText('1 action')).toBeVisible();
  });

  it('explains an off-lane route with drive, duty, service, and split guidance', () => {
    const stops = ['CO01', 'CO02', 'UT01', 'UT02'].map((code, index) => ({
      sequence: index + 1,
      location_code: code,
      location_name: code,
      latitude: 39 + index * 0.1,
      longitude: -109 + index * 0.1,
      arrival_minutes_from_start: 150 * (index + 1),
      departure_minutes_from_start: 150 * (index + 1) + 30,
      weight_delivered_lbs: 1_000,
      cube_delivered: 100,
      order_ids: [`O-${code}`],
      on_time: true,
    }));
    const route = makeRoute('R04-34-AMBIENT', {
      stops,
      total_minutes: 852,
      states_traversed: ['CO', 'UT'],
    });
    const exceptions: ExceptionItem[] = [
      {
        severity: 'VIOLATION',
        code: 'DRIVER_HOURS_EXCEEDED',
        message: `${route.route_id} estimated driving 12.2h exceeds the 11h driving limit; route duty is 14.2h including 2.0h service.`,
        route_id: route.route_id,
      },
      {
        severity: 'VIOLATION',
        code: 'ON_DUTY_WINDOW_EXCEEDED',
        message: `${route.route_id} route duty 14.2h exceeds the 14h on-duty window.`,
        route_id: route.route_id,
      },
      {
        severity: 'VIOLATION',
        code: 'HOS_RECLUSTER_REQUIRED',
        message: `${route.route_id} requires HOS action: 12.2h driving / 14.2h duty versus 11h / 14h limits. No supported relay lane covers CO, UT; this route is not releasable under the current operating policy.`,
        route_id: route.route_id,
      },
    ];

    render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={exceptions}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText('12.2 / 14.2h')).toBeVisible();
    expect(screen.getByText('11h drive / 14h duty limits')).toBeVisible();
    expect(screen.getByText('Deliveries past HOS')).toBeVisible();
    expect(screen.getByText('3 HOS checks')).toHaveAttribute(
      'title',
      'HOS_RECLUSTER_REQUIRED · DRIVER_HOURS_EXCEEDED · ON_DUTY_WINDOW_EXCEEDED',
    );
    expect(screen.getByText(/No supported relay lane covers CO, UT/)).toBeVisible();
    expect(screen.getByText(/not releasable under the current operating policy/)).toBeVisible();
    expect(screen.getByText('1 action')).toBeVisible();
  });

  it('offers supported fixes on hard blockers but not warnings', async () => {
    const route = makeRoute('R08-45+45-FREEZER_0F', {
      trailer_config: '45+45',
      temperature_group: 'FREEZER_0F',
      relay_recommended: true,
      relay_lane: 'Montana',
      relay_yard: 'Butte',
    });
    const exceptions: ExceptionItem[] = [
      {
        severity: 'VIOLATION',
        code: 'LAYOVER_REQUIRED',
        message: `${route.route_id} requires a Montana relay`,
        route_id: route.route_id,
      },
      {
        severity: 'VIOLATION',
        code: 'STATE_COMBO_LENGTH',
        message: `${route.route_id} is not legal in MT`,
        route_id: route.route_id,
      },
      {
        severity: 'VIOLATION',
        code: 'DELIVERY_LATE',
        message: `${route.route_id} arrives late at 100`,
        route_id: route.route_id,
        location_code: '100',
      },
      {
        severity: 'WARNING',
        code: 'WINDOW_AT_RISK',
        message: `${route.route_id} arrives close to the window`,
        route_id: route.route_id,
      },
    ];
    const onApplyFix = vi.fn().mockResolvedValue('Applied');

    render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={exceptions}
        onClose={vi.fn()}
        onApplyFix={onApplyFix}
      />,
    );

    const relayButton = screen.getByRole('button', { name: 'Cover Montana with relay turns' });
    expect(screen.getByRole('button', { name: 'Replan without 45+45' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Replan with 100 first' })).toBeVisible();
    expect(screen.getByText('Delivery-window risk').closest('.drawer-finding')).not.toContainElement(
      screen.queryByRole('button', { name: /window/i }),
    );

    fireEvent.click(relayButton);
    expect(onApplyFix).toHaveBeenCalledWith({
      kind: 'add_relay_capacity',
      routeId: route.route_id,
      relayLane: 'Montana',
      relayYard: 'Butte',
    });
    expect(await screen.findByText('Applied')).toBeVisible();
  });

  it('explains an HOS-margin review as a planning note without a fix', () => {
    const route = makeRoute('R15-53-AMBIENT', { total_minutes: 690 });
    const exceptions: ExceptionItem[] = [{
      severity: 'INFO',
      code: 'LAYOVER_SUGGESTED',
      message: `${route.route_id} is near HOS limits: 10.5h driving (95% of 11h) and 11.5h duty (82% of 14h).`,
      route_id: route.route_id,
    }];

    render(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={exceptions}
        onClose={vi.fn()}
        onApplyFix={vi.fn()}
      />,
    );

    expect(screen.getByText('Driver-hours margin')).toBeVisible();
    expect(screen.getByText('1 planning note')).toBeVisible();
    expect(screen.getByText(/10.5h driving/)).toBeVisible();
    expect(screen.queryByRole('button', { name: /replan|relay/i })).not.toBeInTheDocument();
  });

  it('explains a layover only a store rule asks for as a planning note, and a forced one as a warning', () => {
    const route = makeRoute('R03-53-AMBIENT', { total_minutes: 600 });
    const note: ExceptionItem = {
      severity: 'INFO',
      code: 'LAYOVER_AFTER_DELIVERY',
      message: `${route.route_id} serves store 60, on the list of stores always planned as a layover, so the driver lays over after 60.`,
      route_id: route.route_id,
    };
    const { rerender } = render(
      <RouteDetailDrawer route={route} allRoutes={[route]} exceptions={[note]} onClose={vi.fn()} onApplyFix={vi.fn()} />,
    );

    expect(screen.getByText('Layover after last delivery')).toBeVisible();
    expect(screen.getByText('1 planning note')).toBeVisible();
    expect(screen.getByText(/serves store 60, on the list of stores always planned as a layover/)).toBeVisible();

    rerender(
      <RouteDetailDrawer
        route={route}
        allRoutes={[route]}
        exceptions={[{ ...note, severity: 'WARNING' }]}
        onClose={vi.fn()}
        onApplyFix={vi.fn()}
      />,
    );
    expect(screen.queryByText('1 planning note')).not.toBeInTheDocument();
    expect(screen.getByText('1 warning')).toBeVisible();
  });

  it('keeps infrequent review tools in one closed tabbed disclosure', () => {
    const route = makeRoute('R01-48-AMBIENT');
    const exceptions: ExceptionItem[] = [{
      severity: 'WARNING',
      code: 'WINDOW_AT_RISK',
      message: 'Window is tight',
      route_id: route.route_id,
    }];
    const { container } = render(
      <PlanReviewPanel routes={[route]} exceptions={exceptions} sessionId="session-1" />,
    );

    const disclosure = container.querySelector('details.plan-review');
    expect(disclosure).not.toHaveAttribute('open');
    expect(screen.getByRole('tab', { name: 'Exceptions 1' })).toHaveAttribute('aria-selected', 'true');

    fireEvent.click(screen.getByRole('tab', { name: 'Delay impact' }));

    expect(screen.getByRole('heading', { name: 'Delay impact' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Exceptions (1)' })).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Delay impact' })).toHaveAttribute('aria-selected', 'true');
  });

  it('supports splitting a stop by cube, inline warehouse over-cube approval, and undo/reset controls', () => {
    const src = makeRoute('R01-53-AMBIENT', {
      trailer_config: "53'",
      total_cube: 1100,
      cube_capacity: 1850,
      stops: [
        {
          sequence: 1,
          location_code: 'S101',
          location_name: 'Store 101',
          latitude: 39.8,
          longitude: -105.0,
          arrival_minutes_from_start: 40,
          departure_minutes_from_start: 100,
          weight_delivered_lbs: 16500,
          cube_delivered: 1100,
          order_ids: ['PO-A', 'PO-B'],
          on_time: true,
          orders: [
            { order_id: 'PO-A', commodity_group: 'DRY', temperature_group: 'AMBIENT', weight_lbs: 10500, cube: 700, cases: 300 },
            { order_id: 'PO-B', commodity_group: 'DRY', temperature_group: 'AMBIENT', weight_lbs: 6000, cube: 400, cases: 180 },
          ],
        },
      ],
    });
    const dst = makeRoute('R02-53-AMBIENT', {
      trailer_config: "53'",
      total_cube: 1600,
      cube_capacity: 1850,
      cube_utilization: 1600 / 1850,
    });
    const onMoveStop = vi.fn();
    const onAcceptFinding = vi.fn().mockResolvedValue(undefined);

    render(
      <RouteDetailDrawer
        route={src}
        dcProfileId="denver"
        commodityMixingPolicy="open"
        allRoutes={[src, dst]}
        exceptions={[{
          severity: 'VIOLATION',
          code: 'CUBE_OVER_CAPACITY',
          message: 'R01 cube 1900 exceeds cap 1850',
          route_id: src.route_id,
        }]}
        onClose={vi.fn()}
        onMoveStop={onMoveStop}
        onAcceptFinding={onAcceptFinding}
      />,
    );

    // Inline warehouse over-cube accept inside the drawer
    fireEvent.click(screen.getByRole('button', { name: /Accept \(warehouse approved\)/i }));
    fireEvent.click(screen.getByRole('button', { name: /Confirm accept/i }));
    expect(onAcceptFinding).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'CUBE_OVER_CAPACITY' }),
      expect.stringMatching(/Warehouse approved/i),
    );

    // Split a portion of stop S101 by cube (550 cube -> 1600 + 550 = 2150 > 1850) and by pallets
    fireEvent.click(screen.getByRole('button', { name: /Split \/ move part/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Move portion' }));
    expect(onMoveStop).toHaveBeenCalledWith(expect.objectContaining({
      stopLocationCode: 'S101',
      toRouteId: dst.route_id,
      splitCube: 550,
      acknowledgeOverCubeReason: expect.stringMatching(/Warehouse approved/i),
    }));

    fireEvent.click(screen.getByRole('button', { name: /Split \/ move part/i }));
    fireEvent.click(screen.getByRole('button', { name: /Split by pallets/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Move portion' }));
    expect(onMoveStop).toHaveBeenLastCalledWith(expect.objectContaining({
      stopLocationCode: 'S101',
      toRouteId: dst.route_id,
      splitPallets: expect.any(Number),
    }));

    // Undo and Reset bar on RouteSummaryTable
    const onUndo = vi.fn();
    const onReset = vi.fn();
    render(
      <RouteSummaryTable
        routes={[src, dst]}
        engineSolve={{
          total_miles: 120,
          total_routes: 2,
          total_cost_usd: 2200,
          manual_edits: 2,
          undo_count: 2,
          last_edit_label: 'Split S101 from R01 to R02',
          can_reset: true,
        }}
        onUndoEdit={onUndo}
        onResetEdits={onReset}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: /Undo \(2\)/i }));
    expect(onUndo).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Reset to engine solve/i }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });
});