"""Confirmed SLC relay driver cycles and sequential trailer delivery."""
from __future__ import annotations

from itertools import permutations, product
from typing import TYPE_CHECKING, Callable

from ..models import CostBreakdown, Location, RelayLeg, RelayNode, RelayPlan, Route, RouteStop
from ..models.relay import LegRole, NodeRole, RelayDeliveryTour
from ..models.route import RELAY_OPERATING_POLICY_VERSION, relay_leg_route_numbers
from .butte_corridors import (
    crosses_corridors, describe_crossings, keeps_to_interstate, staging_extra, staging_minutes,
    staging_total, via_yard,
)
from .boise_en_route import (
    SLC_DRIVER, SUNDRIES_DRIVER, en_route_cite, en_route_questions, en_route_stores,
)
from .commodity_rules import FROZEN as RULE_FROZEN, DIST_MAIL, line_kind, mixes_dist_mail_and_frozen, no_frozen_codes
from .constraint_encoder import (
    effective_weight_capacity, is_pup_drop_set, state_combo_legal, trailer_allowed_for_stop,
    trailer_lengths_ft,
)
from .cost_model import Rates, is_short_haul, route_cost_breakdown
from .hos import solo_hos_limits
from .pup_drop import pup_drop_codes, pup_drop_route_ok
from .trailer_loading import (
    MIN_SPLIT_CUBE, SideBase, StoreScan, balance_gap, balance_level, choose_split, stop_piece,
    trailer_slots,
)

if TYPE_CHECKING:
    from ..models import ConstraintBundle
    from .relay_solver import _ResolvedLane


SERVICE_MINUTES = 30.0
# Operating policy: a standard 30-minute trailer exchange at
# Bliss and Idaho Falls, charged as non-driving time, for every driver who
# meets there. It follows any wait for the other driver to arrive.
EXCHANGE_MINUTES = 30.0
MAX_EXACT_PARTITION_STOPS = 12
# Butte turn sequencing is exact through this many stops, then nearest
# neighbour from the yard with 2-opt.
BUTTE_EXACT_ORDER_MAX_STOPS = 7
# Split allocations priced as full delivery legs, best first.
MAX_SPLIT_LEGS = 24


def _node(location: Location, role: NodeRole) -> RelayNode:
    return RelayNode(
        code=location.location_code, name=location.location_name, role=role,
        latitude=location.latitude, longitude=location.longitude,
    )


def _fits(config: str, stops: list[RouteStop], locations: dict[str, Location],
          bundle: ConstraintBundle) -> bool:
    if not stops:
        return True
    trailer = bundle.trailer(config)
    if trailer is None or len(stops) > trailer.max_stops:
        return False
    states = sorted({locations[stop.location_code].state for stop in stops})
    if not state_combo_legal(config, states):
        return False
    # A set of 40s clears a pup-drop store's cap when that store comes last.
    pup_drop_ok = pup_drop_route_ok(
        config, [stop.location_code for stop in stops], pup_drop_codes(bundle),
    )
    if any(not trailer_allowed_for_stop(
        config, locations[stop.location_code], route_is_dsd=len(stops) == 1,
        pup_drop_ok=pup_drop_ok,
    )[0] for stop in stops):
        return False
    rule_codes = no_frozen_codes(bundle)
    if rule_codes and mixes_dist_mail_and_frozen(
        (line for stop in stops for line in stop.orders), rule_codes,
    ):
        return False
    degradation = bundle.degradation_for(config)
    cube_cap = degradation.cube_for_stops(len(stops)) if degradation else trailer.max_cube_1stop
    return (
        sum(stop.cube_delivered for stop in stops) <= cube_cap + 0.5
        and sum(stop.weight_delivered_lbs for stop in stops)
        <= effective_weight_capacity(bundle, trailer, states) + 1.0
    )


def _component_configs(config: str, bundle: ConstraintBundle) -> list[list[str]]:
    _, combo, lengths = trailer_lengths_ft(config)
    if not combo:
        return [[config]]
    if len(lengths) != 2:
        return []
    choices = []
    for length in lengths:
        canonical = {str(length), f"{length}'", f"SINGLE_{length}", f"{length} FT"}
        choices.append(sorted({
            trailer.trailer_config for trailer in bundle.trailer_types
            if trailer.trailer_config.strip().upper() in canonical
        }))
    return choices


def _partitions(stops: list[RouteStop]) -> list[tuple[list[RouteStop], list[RouteStop]]]:
    if len(stops) <= MAX_EXACT_PARTITION_STOPS:
        return [
            ([stop for i, stop in enumerate(stops) if mask & (1 << i)],
             [stop for i, stop in enumerate(stops) if not mask & (1 << i)])
            for mask in range(1, 1 << len(stops))
        ]
    return [(stops[:cut], stops[cut:]) for cut in range(1, len(stops) + 1)]


def _split_allocations(
    route: Route, bundle: ConstraintBundle, unsplittable: frozenset[str],
) -> list[tuple[int, int, list[RouteStop], list[RouteStop], str]]:
    """Trailer groups with one store on both trailers, best balanced first: (level, tier, lead group, pup group, store).

    The lead takes the store's largest order lines first, so whole commodity
    orders move before an order line is split, and both pieces keep the
    70-cube floor. Groups stay in route order.
    """
    slots = trailer_slots(route, bundle)
    if not slots:
        return []
    lead_slot, pup_slot = slots
    stops = list(route.stops)
    found: list[tuple[tuple, list[RouteStop], list[RouteStop], str]] = []
    for index, store in enumerate(stops):
        if store.location_code in unsplittable:
            continue
        scan = StoreScan(store)
        if scan.total_units < 2 or scan.total_cube <= 2 * MIN_SPLIT_CUBE:
            continue
        others = [stop for i, stop in enumerate(stops) if i != index]
        if len(others) < MAX_EXACT_PARTITION_STOPS:
            masks = range(1 << len(others))
        else:
            masks = [(1 << cut) - 1 for cut in range(len(others) + 1)]
        for mask in masks:
            on_lead = {id(stop) for i, stop in enumerate(others) if mask & (1 << i)}
            lead_others = [stop for stop in others if id(stop) in on_lead]
            pup_others = [stop for stop in others if id(stop) not in on_lead]
            choice = choose_split(
                scan,
                SideBase(sum(s.weight_delivered_lbs for s in lead_others),
                         sum(s.cube_delivered for s in lead_others), len(lead_others)),
                SideBase(sum(s.weight_delivered_lbs for s in pup_others),
                         sum(s.cube_delivered for s in pup_others), len(pup_others)),
                lead_slot, pup_slot, bundle, receiving_is_lead=True,
            )
            if choice is None:
                continue
            lead_pieces, pup_pieces = scan.pieces(choice.units)
            lead_part, pup_part = stop_piece(store, lead_pieces), stop_piece(store, pup_pieces)
            lead_group = [lead_part if stop is store else stop
                          for stop in stops if stop is store or id(stop) in on_lead]
            pup_group = [pup_part if stop is store else stop
                         for stop in stops if stop is store or id(stop) not in on_lead]
            imbalance = balance_gap(lead_slot, pup_slot, choice.receiving_weight, choice.other_weight)
            found.append((
                (choice.level, choice.tier, imbalance, index, mask),
                lead_group, pup_group, store.location_code,
            ))
    rule_codes = no_frozen_codes(bundle)
    if rule_codes and mixes_dist_mail_and_frozen(
        (line for stop in stops for line in stop.orders), rule_codes,
    ):
        for frozen_on_pup in (True, False):
            lead_group: list[RouteStop] = []
            pup_group: list[RouteStop] = []
            split_codes: list[str] = []
            valid = True
            for stop in stops:
                lines = list(stop.orders or [])
                kinds = [line_kind(line, rule_codes) for line in lines]
                has_f = RULE_FROZEN in kinds
                has_k = DIST_MAIL in kinds
                if not has_f and not has_k:
                    lead_group.append(stop)
                    continue
                if has_f and has_k:
                    if stop.location_code in unsplittable:
                        valid = False
                        break
                    f_pieces = [(ln, 1.0) for ln, kd in zip(lines, kinds) if kd == RULE_FROZEN]
                    rest_pieces = [(ln, 1.0) for ln, kd in zip(lines, kinds) if kd != RULE_FROZEN]
                    if frozen_on_pup:
                        lead_group.append(stop_piece(stop, rest_pieces))
                        pup_group.append(stop_piece(stop, f_pieces))
                    else:
                        lead_group.append(stop_piece(stop, f_pieces))
                        pup_group.append(stop_piece(stop, rest_pieces))
                    split_codes.append(stop.location_code)
                elif has_f:
                    (pup_group if frozen_on_pup else lead_group).append(stop)
                else:
                    (lead_group if frozen_on_pup else pup_group).append(stop)
            if not valid or not lead_group or not pup_group:
                continue
            l_w = sum(s.weight_delivered_lbs for s in lead_group)
            p_w = sum(s.weight_delivered_lbs for s in pup_group)
            lvl = balance_level(lead_slot, pup_slot, l_w, p_w)
            imbalance = balance_gap(lead_slot, pup_slot, l_w, p_w)
            found.append((
                (lvl, 1 if split_codes else 0, imbalance, 1000 + int(not frozen_on_pup), 0),
                lead_group, pup_group, split_codes[0] if split_codes else stops[0].location_code,
            ))
    found.sort(key=lambda item: item[0])
    return [
        (key[0], key[1], lead_group, pup_group, code)
        for key, lead_group, pup_group, code in found[:MAX_SPLIT_LEGS]
    ]


def _balance_level(route: Route, bundle: ConstraintBundle, lead: list[RouteStop],
                   pup: list[RouteStop]) -> int:
    """0 when each trailer is within its weight limit in the set,
    1 when over it, 2 when the pup outweighs the lead."""
    slots = trailer_slots(route, bundle)
    lead_weight = sum(stop.weight_delivered_lbs for stop in lead)
    pup_weight = sum(stop.weight_delivered_lbs for stop in pup)
    if slots:
        return balance_level(slots[0], slots[1], lead_weight, pup_weight)
    return 2 if lead_weight + 1.0 < pup_weight else 0


def _turn_measure(
    order: list[RouteStop], start: float, yard_code: str,
    times: Callable[[str, str], float], locations: dict[str, Location],
    extra_for: Callable[[str | None, str], float] | None = None,
) -> tuple[float, float, bool]:
    """Driving, duty and lateness of one yard -> stores -> yard delivery turn,
    on the same clock the delivery leg uses (window waits count as duty).
    ``extra_for(previous store, store)`` is the staging-break time a delivery
    adds."""
    clock, driving, late, previous = start, 0.0, False, yard_code
    previous_store: str | None = None
    for stop in order:
        arc = times(previous, stop.location_code)
        driving += arc
        clock += arc
        location = locations[stop.location_code]
        opening = location.delivery_window_open.hour * 60 + location.delivery_window_open.minute
        closing = location.delivery_window_close.hour * 60 + location.delivery_window_close.minute
        clock += max(0.0, opening - clock)
        late = late or clock > closing + 0.5
        clock += SERVICE_MINUTES + (extra_for(previous_store, stop.location_code) if extra_for else 0.0)
        previous = previous_store = stop.location_code
    arc = times(previous, yard_code)
    return driving + arc, clock + arc - start, late


def _butte_turn_order(
    stops: list[RouteStop], start: float, yard_code: str,
    times: Callable[[str, str], float], locations: dict[str, Location],
    cap_minutes: float, duty_minutes: float, *, keep_order: bool = False,
    extra_for: Callable[[str | None, str], float] | None = None,
    last_codes: frozenset[str] = frozenset(),
) -> list[RouteStop]:
    """Stop order for the intact Butte delivery turn.

    Operating policy: with proper sequencing every relay-eligible
    Montana store can be delivered from Butte and back in one shift. The turn
    is ordered from the yard, not from the DC: the quickest order that fits the shift and
    the windows, and among orders within the nearest-first tolerance the one
    that delivers the store nearest Butte first and works outward. An order the router set by hand is kept as it is. ``last_codes``
    are stores that must come after every other stop: the pup-drop stores of a
    set of 40s.
    """
    from .vrp_solver import NEAREST_FIRST_DRIVE_TOLERANCE_MINUTES, NEAREST_FIRST_DRIVE_TOLERANCE_PCT

    if keep_order or len(stops) < 2:
        return list(stops)

    def measure(order) -> tuple[tuple[bool, bool], float, float]:
        driving, duty, late = _turn_measure(
            list(order), start, yard_code, times, locations, extra_for,
        )
        return (driving > cap_minutes or duty > duty_minutes, late), driving, duty

    def tail_ok(order) -> bool:
        flags = [stop.location_code in last_codes for stop in order]
        return not any(flags) or all(flags[flags.index(True):])

    if len(stops) <= BUTTE_EXACT_ORDER_MAX_STOPS:
        candidates = [list(order) for order in permutations(stops)]
    else:
        remaining = list(stops)
        best: list[RouteStop] = []
        previous = yard_code
        while remaining:
            closest = min(remaining, key=lambda stop: (times(previous, stop.location_code), stop.location_code))
            best.append(closest)
            remaining.remove(closest)
            previous = closest.location_code
        improved = True
        while improved:
            improved = False
            for i in range(len(best) - 1):
                for j in range(i + 1, len(best)):
                    candidate = [*best[:i], *reversed(best[i:j + 1]), *best[j + 1:]]
                    if measure(candidate)[:2] < measure(best)[:2]:
                        best, improved = candidate, True
        candidates = [best, list(stops)]

    if last_codes:
        kept = [order for order in candidates if tail_ok(order)]
        candidates = kept or [
            [stop for stop in stops if stop.location_code not in last_codes]
            + [stop for stop in stops if stop.location_code in last_codes]
        ]
    scored = [(*measure(order), order) for order in candidates]
    status = min(item[0] for item in scored)
    pool = [item for item in scored if item[0] == status]
    fastest = min(item[1] for item in pool)
    allowance = max(NEAREST_FIRST_DRIVE_TOLERANCE_MINUTES, fastest * NEAREST_FIRST_DRIVE_TOLERANCE_PCT)

    def outward(order: list[RouteStop]) -> tuple[float, ...]:
        return tuple(times(yard_code, stop.location_code) for stop in order)

    chosen = min(
        (item for item in pool if item[1] <= fastest + allowance),
        key=lambda item: (
            outward(item[3]), item[1], item[2], tuple(stop.location_code for stop in item[3]),
        ),
    )
    return list(chosen[3])


def _en_route_order(
    stops: list[RouteStop], origin: str, destination: str,
    times: Callable[[str, str], float],
) -> list[RouteStop]:
    """The order a driver delivers the stores on the way that takes
    the least driving between ``origin`` and ``destination``; ties by store."""
    if len(stops) < 2:
        return list(stops)

    def drive(order: tuple[RouteStop, ...]) -> float:
        codes = [origin, *(stop.location_code for stop in order), destination]
        return sum(times(a, b) for a, b in zip(codes, codes[1:]))

    return list(min(
        permutations(stops),
        key=lambda order: (drive(order), tuple(stop.location_code for stop in order)),
    ))


def build_driver_cycle_plan(
    route: Route, rlane: _ResolvedLane, dc: Location,
    locations: dict[str, Location], miles: Callable[[str, str], float],
    times: Callable[[str, str], float], bundle: ConstraintBundle,
    rates: Rates, cap_hours: float, unsplittable: frozenset[str] = frozenset(),
) -> RelayPlan:
    lane = rlane.lane
    _, duty_hours = solo_hos_limits(bundle, cap_hours)
    dc_node = _node(dc, "DC")
    meet = RelayNode(code=lane.meet_code, name=rlane.meet_display, role="MEET",
                     latitude=rlane.meet_lat, longitude=rlane.meet_lon)
    yard = RelayNode(code=lane.yard_code, name=rlane.yard_display, role="YARD",
                     latitude=rlane.yard_lat, longitude=rlane.yard_lon)
    dispatch = 0.0
    if route.planned_departure:
        hour, minute = map(int, route.planned_departure.split(":"))
        dispatch = hour * 60.0 + minute
    elif route.stops:
        dispatch = max(0.0, route.stops[0].arrival_minutes_from_start
                       - times(dc.location_code, route.stops[0].location_code))
    # Operating policy: Boise stores delivered on the way, once
    # with both trailers. The SLC driver delivers one before the exchange at
    # Bliss; the Sundries driver delivers the others between Bliss and the yard.
    en_route_whole = {stop.location_code: stop for stop in route.stops}
    # What the SLC driver delivers on the way, once its leg is built: the Sundries
    # driver's tours leave those stores out, though their trailers carry the freight.
    delivered_by_slc: dict[str, RouteStop] = {}
    en_route_a: list[RouteStop] = []
    en_route_b: list[RouteStop] = []
    if lane.yard_short == "Sundries":
        en_route_a = _en_route_order(
            en_route_stores(bundle, route.stops, SLC_DRIVER), dc_node.code, meet.code, times,
        )
        en_route_b = _en_route_order(
            en_route_stores(bundle, route.stops, SUNDRIES_DRIVER), meet.code, yard.code, times,
        )

    def en_route_nodes(stops: list[RouteStop]) -> list[RelayNode]:
        return [_node(locations[stop.location_code], "STORE") for stop in stops]

    def walk(start: float, nodes: list[RelayNode], initial_wait: float = 0.0,
             exchange: float = 0.0) -> tuple[float, float, float, list[RouteStop]]:
        """Clock, driving, window pauses and the stores delivered on the way along
        ``nodes``, where a stop of ``nodes`` that is a store is delivered once with
        both trailers; the exchange and any wait for the other driver come at the
        meet point."""
        clock, driving, pauses, served = start, 0.0, 0.0, []
        for previous, node in zip(nodes, nodes[1:]):
            arc = times(previous.code, node.code)
            driving += arc
            clock += arc
            if node.role == "MEET":
                clock += initial_wait + exchange
            elif node.role == "STORE":
                location = locations[node.code]
                opening = location.delivery_window_open.hour * 60 + location.delivery_window_open.minute
                closing = location.delivery_window_close.hour * 60 + location.delivery_window_close.minute
                pause = max(0.0, opening - clock)
                clock += pause
                pauses += pause
                served.append(en_route_whole[node.code].model_copy(deep=True, update={
                    "sequence": len(served) + 1,
                    "arrival_minutes_from_start": clock,
                    "departure_minutes_from_start": clock + SERVICE_MINUTES,
                    "window_close_minutes": closing,
                    "window_margin_minutes": closing - clock,
                    "on_time": clock <= closing + 0.5,
                }))
                clock += SERVICE_MINUTES
        return clock, driving, pauses, served

    a_to_meet = times(dc_node.code, meet.code)
    if en_route_a:
        a_to_meet = walk(dispatch, [dc_node, *en_route_nodes(en_route_a), meet])[0] - dispatch
    b_to_meet = times(yard.code, meet.code)
    a_wait = max(0.0, b_to_meet - a_to_meet)
    b_wait = max(0.0, a_to_meet - b_to_meet)
    leg_numbers = relay_leg_route_numbers(route.route_number, lane.yard_short)
    # Store-to-store arcs of a delivery tour. The Butte branch swaps these for
    # a set of doubles, which goes back through the yard between corridors.
    arc_miles, arc_times = miles, times
    through_yard: Callable[[str, str], bool] | None = None

    def leg(index: int, label: str, role: LegRole, start: float,
            initial: list[RelayNode], initial_wait: float,
            tours: list[tuple[str, list[RouteStop]]], equipment_ok: bool = True,
            extra_for: Callable[[str | None, str], float] | None = None) -> RelayLeg:
        # extra_for(previous store, store): on-duty minutes a delivery adds
        # beyond the 30-minute stop (the staging breaks of a set of 40s in
        # Montana).
        path = list(initial)
        distance = sum(miles(a.code, b.code) for a, b in zip(path, path[1:]))
        exchange = EXCHANGE_MINUTES if any(node.role == "MEET" for node in initial) else 0.0
        if any(node.role == "STORE" for node in initial):
            # Stores delivered on the way, with both trailers.
            clock, driving, pauses, served = walk(start, initial, initial_wait, exchange)
            wait = initial_wait + pauses
        else:
            driving = sum(times(a.code, b.code) for a, b in zip(path, path[1:]))
            clock = start + driving + initial_wait + exchange
            wait = initial_wait
            served = []
        served_by_code = {stop.location_code: stop for stop in served}
        # Stores delivered on the way, by this driver or by the SLC driver.
        on_the_way_by_code = {**delivered_by_slc, **served_by_code}
        stops: list[RouteStop] = list(served)
        delivery_tours: list[RelayDeliveryTour] = []
        distance_by_combo = {False: 0.0, True: 0.0}
        distance_by_combo[trailer_lengths_ft(route.trailer_config)[1]] = distance
        for trailer_index, (config, group) in enumerate(tours, 1):
            tour_start = clock
            tour_distance = tour_drive = tour_wait = 0.0
            tour_stops = []
            driven = 0
            previous = yard
            for stop in group:
                on_the_way = on_the_way_by_code.get(stop.location_code)
                if on_the_way is not None:
                    # Delivered on the way, not on this tour: the trailer still
                    # carries its freight, so the stop stays in the tour.
                    tour_stops.append(stop.model_copy(deep=True, update={
                        "sequence": on_the_way.sequence,
                        "arrival_minutes_from_start": on_the_way.arrival_minutes_from_start,
                        "departure_minutes_from_start": on_the_way.departure_minutes_from_start,
                        "window_close_minutes": on_the_way.window_close_minutes,
                        "window_margin_minutes": on_the_way.window_margin_minutes,
                        "on_time": on_the_way.on_time,
                    }))
                    continue
                location = locations[stop.location_code]
                node = _node(location, "STORE")
                arc_time = arc_times(previous.code, node.code)
                arc_distance = arc_miles(previous.code, node.code)
                if through_yard is not None and through_yard(previous.code, node.code):
                    path.append(yard)
                extra = extra_for(None if previous is yard else previous.code, node.code) if extra_for else 0.0
                tour_drive += arc_time
                tour_distance += arc_distance
                clock += arc_time
                opening = location.delivery_window_open.hour * 60 + location.delivery_window_open.minute
                closing = location.delivery_window_close.hour * 60 + location.delivery_window_close.minute
                pause = max(0.0, opening - clock)
                clock += pause
                tour_wait += pause
                delivery = stop.model_copy(deep=True, update={
                    "sequence": len(stops) + driven + 1,
                    "arrival_minutes_from_start": clock,
                    "departure_minutes_from_start": clock + SERVICE_MINUTES + extra,
                    "window_close_minutes": closing,
                    "window_margin_minutes": closing - clock,
                    "on_time": clock <= closing + 0.5,
                })
                tour_stops.append(delivery)
                driven += 1
                clock += SERVICE_MINUTES + extra
                path.append(node)
                previous = node
            if driven:
                tour_drive += times(previous.code, yard.code)
                tour_distance += miles(previous.code, yard.code)
                clock += times(previous.code, yard.code)
                path.append(yard)
            driving += tour_drive
            distance += tour_distance
            wait += tour_wait
            combo = trailer_lengths_ft(config)[1]
            distance_by_combo[combo] += tour_distance
            equipment_ok = equipment_ok and _fits(config, group, locations, bundle)
            delivery_tours.append(RelayDeliveryTour(
                trailer_index=trailer_index, trailer_config=config,
                stops=tour_stops, start_minutes_from_start=tour_start,
                end_minutes_from_start=clock, miles=tour_distance,
                drive_minutes=tour_drive,
                en_route_codes=[
                    stop.location_code for stop in tour_stops if stop.location_code in on_the_way_by_code
                ],
            ))
            stops.extend(stop for stop in tour_stops if stop.location_code not in on_the_way_by_code)
        duty = clock - start
        lines, cost = route_cost_breakdown(
            total_miles=distance, total_minutes=duty, drive_minutes=driving,
            n_stops=len(stops), is_combo=trailer_lengths_ft(route.trailer_config)[1],
            rates=rates,
        )
        number = leg_numbers[index - 1] if index <= len(leg_numbers) else None
        if rates.minute_card is not None and number:
            # Operating policy: every relay leg runs under its
            # own route number, and a route number pays its own fixed charge.
            for line in lines:
                if line["label"] == "Overhead + fixed":
                    line["detail"] = f"{line['detail']} (route {number})"
        if (rates.minute_card is None and not is_short_haul(distance)
                and distance_by_combo[False] and distance_by_combo[True]):
            # Preserve one driver-leg overhead; only replace the mixed-equipment mileage component.
            single_miles = distance_by_combo[False]
            adjustment = single_miles * (rates.cpm_singles - rates.cpm_doubles)
            lines.append({
                "label": "Single-trailer delivery mileage adjustment",
                "detail": f"{single_miles:.2f} delivery miles use the single rate; one driver cycle",
                "amount": round(adjustment, 2),
            })
        cost = round(sum(line["amount"] for line in lines), 2)
        return RelayLeg(
            index=index, role=role, driver_label=label,
            trailer_config=route.trailer_config, origin=initial[0], destination=initial[-1],
            via=initial[1:-1] if not tours else initial[1:],
            path=path, delivery_tours=delivery_tours, start_minutes_from_start=start,
            waiting_minutes=wait, exchange_minutes=exchange, route_number=number,
            stops=stops, miles=distance, minutes=duty,
            drive_minutes=driving, drive_hours=driving / 60,
            within_hos=driving <= cap_hours * 60 and duty <= duty_hours * 60,
            equipment_legal=equipment_ok,
            est_cost_usd=cost, cost_breakdown=CostBreakdown(lines=lines, total=cost),
            notes=(
                "One driver cycle; all listed trailer tours are sequential and share "
                "this leg's cumulative drive/duty clock. Arrival times use the modeled "
                "day-start anchor, not a reset at each trailer pickup."
                + (
                    f" Store {', '.join(sorted(served_by_code))} is delivered on the way, once "
                    f"with both trailers, before the tours ({en_route_questions(bundle, served_by_code.values())})."
                    if served_by_code else ""
                )
                if tours else
                f"Line-haul cycle; store {', '.join(sorted(served_by_code))} is delivered on "
                f"the way, once with both trailers ({en_route_questions(bundle, served_by_code.values())})."
                if served_by_code else "Exchange/line-haul cycle only; no store deliveries."
            ),
        )

    first = leg(1, "Driver A - SLC line-haul", "LINEHAUL", dispatch,
                [dc_node, *en_route_nodes(en_route_a), meet, dc_node], a_wait, [])
    delivered_by_slc.update({stop.location_code: stop for stop in first.stops})
    notes = [
        "SLC and collection drivers share the modeled departure anchor; exchange waiting "
        f"is included, plus a standard {EXCHANGE_MINUTES:.0f}-minute trailer exchange at "
        f"{meet.name} for each driver, charged as non-driving time (Acme "
        "2026-09-25). Actual dispatch synchronization still needs operating inputs.",
        (
            "Each leg runs under its own route number ("
            + ", ".join(leg_numbers) + ") and pays its own fixed trip charge "
            "."
        ) if rates.minute_card is not None and leg_numbers else
        "Each leg pays its own fixed trip charge because every relay leg gets its own "
        "route number; this run has no route numbers yet."
        if rates.minute_card is not None else
        "A fixed charge is applied once per driver cycle, not per trailer delivery tour.",
    ]
    if lane.yard_short == "Butte":
        second = leg(2, "Driver B - Butte exchange shuttle", "DELIVERY", dispatch,
                     [yard, meet, yard], b_wait, [])
        turn_start = dispatch + second.minutes
        if keeps_to_interstate(route.trailer_config, bundle):
            # Acme 2026-10-05 (route 3507) and 2026-10-09: a set
            # stays on I-15 and I-90 in Montana, so between stores in different
            # corridors out of Butte it drives back through the yard.
            def set_through_yard(a: str, b: str) -> bool:
                return crosses_corridors(locations.get(a), locations.get(b))

            def set_miles(a: str, b: str) -> float:
                direct = miles(a, b)
                if not set_through_yard(a, b):
                    return direct
                return via_yard(direct, miles(a, yard.code), miles(yard.code, b))

            def set_times(a: str, b: str) -> float:
                direct = times(a, b)
                if not set_through_yard(a, b):
                    return direct
                return via_yard(direct, times(a, yard.code), times(yard.code, b))

            arc_miles, arc_times, through_yard = set_miles, set_times, set_through_yard
        router_order = bool(getattr(route, "stop_order_by_router", False))
        # A set of 40s delivers its pup-drop stores after every other stop
        #.
        last_codes = (
            pup_drop_codes(bundle) if is_pup_drop_set(route.trailer_config) else frozenset()
        )
        # Operating policy: a set of 40s breaks at a staging
        # point in each town it delivers, which adds on-duty time.
        staging = staging_minutes(route.trailer_config, bundle)
        extra_for = (
            (lambda previous, code: staging_extra(previous, code, route.trailer_config, bundle))
            if staging else None
        )
        turn = _butte_turn_order(
            list(route.stops), turn_start, yard.code, arc_times, locations,
            cap_hours * 60, duty_hours * 60, keep_order=router_order,
            extra_for=extra_for, last_codes=last_codes,
        )
        third = leg(3, "Driver C - Butte intact delivery", "RELAY_DELIVERY",
                    turn_start, [yard], 0.0,
                    [(route.trailer_config, turn)], extra_for=extra_for)
        legs = [first, second, third]
        notes.append("Confirmed three-driver Butte cycle; Driver C delivers both trailers together.")
        if staging and turn:
            total = staging_total([stop.location_code for stop in turn], route.trailer_config, bundle)
            notes.append(
                f"Driver C's {route.trailer_config} breaks at a staging point in each town it "
                f"delivers: {staging:.0f} minutes of duty a town for the breaks, "
                f"{total:.0f} minutes on this turn."
            )
        if router_order:
            notes.append(
                "Driver C runs the stops in the order the router set by hand "
                "."
            )
        elif [stop.location_code for stop in turn] != [stop.location_code for stop in route.stops]:
            notes.append(
                "Driver C's stops are sequenced from Butte, nearest store first, not in "
                "the order from the DC."
            )
        if through_yard is not None:
            codes = [stop.location_code for stop in turn]
            crossings = [pair for pair in zip(codes, codes[1:]) if through_yard(*pair)]
            if crossings:
                extra = sum(arc_miles(*pair) - miles(*pair) for pair in crossings)
                names = describe_crossings(codes, locations)
                notes.append(
                    f"Driver C's {route.trailer_config} stays on the interstates (I-15 and I-90) "
                    f"in Montana, so it drives back through Butte between the {names} stores, "
                    f"{extra:,.0f} more miles than the shortest road."
                )
    elif lane.yard_short == "Sundries":
        configs = _component_configs(route.trailer_config, bundle)
        # Driver B drives Sundries -> Bliss and, after the exchange, delivers the
        # stores it takes on the way before going on to Sundries.
        b_initial = [yard, meet, *en_route_nodes(en_route_b), yard]
        # (balance level, split tier, store split across the trailers, leg)
        candidates: list[tuple[int, int, str | None, RelayLeg]] = []
        if len(configs) == 1:
            groups = [([*route.stops],)]
        else:
            groups = _partitions(route.stops)
        for choice in product(*configs) if configs and all(configs) else []:
            for partition in groups:
                if len(choice) != len(partition):
                    continue
                if not all(_fits(config, group, locations, bundle)
                           for config, group in zip(choice, partition)):
                    continue
                if len(partition) == 2 and (
                    sum(s.weight_delivered_lbs for s in partition[0])
                    < sum(s.weight_delivered_lbs for s in partition[1])
                ):
                    continue
                level = _balance_level(route, bundle, *partition) if len(partition) == 2 else 0
                candidates.append((level, 0, None, leg(
                    2, "Driver B - Sundries sequential delivery", "DELIVERY", dispatch,
                    b_initial, b_wait, list(zip(choice, partition)),
                )))

        def runs_clean(item: tuple[int, int, str | None, RelayLeg]) -> bool:
            level, _, _, delivery = item
            return level == 0 and delivery.within_hos and all(stop.on_time for stop in delivery.stops)

        # Operating policy: a store may ride on both trailers when
        # no whole-store allocation fits or balances them. The Sundries driver
        # then delivers it from each trailer on that trailer's own tour, or once
        # with both trailers when it is a store delivered on the way.
        if len(configs) == 2 and all(configs) and not any(runs_clean(item) for item in candidates):
            for level, tier, lead_group, pup_group, code in _split_allocations(route, bundle, unsplittable):
                for choice in product(*configs):
                    if not all(_fits(config, group, locations, bundle)
                               for config, group in zip(choice, (lead_group, pup_group))):
                        continue
                    candidates.append((level, tier, code, leg(
                        2, "Driver B - Sundries sequential delivery", "DELIVERY", dispatch,
                        b_initial, b_wait, list(zip(choice, (lead_group, pup_group))),
                    )))
        if candidates:
            level, _, split_code, second = min(candidates, key=lambda item: (
                not item[3].within_hos, not all(stop.on_time for stop in item[3].stops),
                item[0], item[1], item[3].est_cost_usd, item[3].minutes,
                tuple(stop.location_code for stop in item[3].stops),
            ))
            if split_code is not None:
                tours = second.delivery_tours
                cubes = [
                    sum(stop.cube_delivered for stop in tour.stops if stop.location_code == split_code)
                    for tour in tours
                ]
                once = split_code in {stop.location_code for stop in [*en_route_a, *en_route_b]}
                notes.append(
                    f"Store {split_code} rides on both trailers ({cubes[0]:,.0f} cube on trailer 1 "
                    f"and {cubes[1]:,.0f} on trailer 2); "
                    + (
                        "it is delivered once, with both trailers, on the way "
                        "."
                        if once else
                        "Driver B delivers it on both tours."
                    )
                )
            if level:
                notes.append(
                    "The trailers are not within Acme's weight split for this set: the "
                    "lead is over its limit or lighter than the pup."
                )
        else:
            second = leg(
                2, "Driver B - Sundries allocation requires review", "DELIVERY", dispatch,
                b_initial, b_wait,
                [(route.trailer_config, list(route.stops))], equipment_ok=False,
            )
            notes.append(
                "No allocation fits the actual component trailers, even with one store's "
                "freight on both trailers. Provide a confirmed trailer-level load "
                "allocation or replan; no freight was dropped and no extra delivery driver "
                "was invented."
            )
        legs = [first, second]
        if en_route_a:
            notes.append(
                f"Driver A delivers store {', '.join(stop.location_code for stop in en_route_a)} "
                f"on the way to {meet.name}, before the exchange, once with both trailers "
                f"(Acme {en_route_cite(bundle, en_route_a)})."
            )
        if en_route_b:
            names = ", ".join(stop.location_code for stop in en_route_b)
            notes.append(
                f"Driver B delivers store {names} with both trailers at once on the way back "
                f"from {meet.name}: {yard.name} -> {meet.name} -> {names} -> {yard.name}, "
                "before the trailer tours."
            )
        notes.append(
            "Confirmed two-driver Boise cycle: Driver B collects the set, "
            + ("delivers the stores above on the way back, then " if en_route_b else "")
            + "returns through Sundries, delivers trailer 1, returns for trailer 2, and finishes at "
            "Sundries. Both tours share one cumulative driver clock."
        )
    else:
        raise ValueError(f"Unconfirmed relay delivery base: {lane.yard_short}")
    return RelayPlan(
        source_route_id=route.route_id, lane_name=lane.name,
        temperature_group=route.temperature_group, trailer_config=route.trailer_config,
        meet_point=meet, satellite_yard=yard, legs=legs, n_drivers=len(legs),
        topology_version=RELAY_OPERATING_POLICY_VERSION,
        total_miles=round(sum(item.miles for item in legs), 2),
        total_cost_usd=round(sum(item.est_cost_usd for item in legs), 2),
        original_miles=route.total_miles, original_cost_usd=route.estimated_cost_usd,
        original_drive_hours=max(0.0, route.total_minutes - len(route.stops) * SERVICE_MINUTES) / 60,
        max_leg_drive_hours=max(item.drive_hours for item in legs),
        fits_hos=all(item.within_hos for item in legs),
        fits_equipment=all(item.equipment_legal for item in legs),
        fits_windows=all(stop.on_time for item in legs for stop in item.stops),
        on_duty_cap_hours=duty_hours, notes=notes,
    )
