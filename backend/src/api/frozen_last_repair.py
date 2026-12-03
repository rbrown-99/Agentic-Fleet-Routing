"""The Frozen store is the last stop of its trailer.

Frozen rides in the nose of a trailer behind a bulkhead, so on a trailer that also carries Grocery or Fresh its store is
the last stop (solver.frozen_last). The solve does not plan that. This pass runs after it: a route whose only Frozen
store is not last is re-ordered to put it last, in the cheapest order that keeps every delivery window, the driver hours
and every other check the route met. The route is re-timed and re-costed as a manual stop move is, with the plan's own
road miles and minutes. A set of doubles is judged by the loads it would carry (solver.trailer_loading), so a Frozen
store the pup can take as its last stop is left where it is. A route a router ordered by hand, a yard-paired or
consolidated load and a team route are left alone, and a route with no such order keeps its stops and its warning.
"""
from __future__ import annotations

import heapq
import math
from collections import Counter
from dataclasses import dataclass
from itertools import permutations
from typing import Callable

from ..dc_profiles import profile_for_bundle
from ..models import Route
from ..solver import validate_routes
from ..solver.constraint_encoder import is_pup_drop_set, trailer_lengths_ft
from ..solver.cost_model import effective_rates, route_cost
from ..solver.frozen_last import (
    FINDING_CODES, NOT_LAST, SECOND_STORE, Trailer, frozen_stop_indexes, has_other_freight, plan_trailers,
    route_trailer,
)
from ..solver.pup_drop import pup_drop_codes
from ..solver.trailer_loading import plan_intact_loads, stores_split_across_routes, trailer_slots
from ..solver.vrp_solver import select_primary_depot
from .move_stops import _LegLookup, _recompute_route, refresh_plan_totals

FROZEN_LAST_NOTE_PREFIX = "Frozen last stop"
_CITE = "Fleet operating policy"
# The other stops of a nine-stop set, 8!, are tried in every order; a longer route keeps its order and moves the store only.
MAX_ORDERS = math.factorial(8)
# The cheapest orders re-timed and validated in full before the route is left as it is.
MAX_TRIES = 40
# A finding a re-ordered route may gain: how close a delivery runs to its window is a hint, and the Frozen findings are
# what the pass is fixing.
_ALLOWED = frozenset({"WINDOW_AT_RISK"}) | FINDING_CODES
_WOULD = {
    "DELIVERY_LATE": "make a delivery late",
    "DRIVER_HOURS_EXCEEDED": "put the route over the driving limit",
    "ON_DUTY_WINDOW_EXCEEDED": "put the route over the on-duty window",
    "LAYOVER_REQUIRED": "put the route over its driver hours",
    "HOS_RECLUSTER_REQUIRED": "put the route over its driver hours",
    "LAYOVER_AFTER_DELIVERY": "add a layover after the last delivery",
    "STORE_TRAILER_LENGTH": "break a store's trailer-length rule",
    "HIGHLINE_MIXED_ORDER": "put a non-Highline store after a Highline store",
    "LCB_OFF_INTERSTATE": "send a set off the interstate",
    "GLACIER_TRUCK_ROUTE": "cross the Glacier corridor",
}


@dataclass
class FrozenLastMove:
    """What the pass did for one route whose Frozen store was not last."""

    route_id: str
    store: str
    was: int  # the Frozen store's stop number in the solver's order
    stops: int
    moved: bool
    miles: float = 0.0  # change in the route's miles
    cost: float = 0.0  # change in the route's cost


class _Walker:
    """Miles, minutes, lateness and cost of a stop order, by the same arithmetic ``_recompute_route`` uses."""

    def __init__(self, route: Route, depot, locations: list, leg, service: float, rates) -> None:
        points = [depot, *locations]
        self.legs = [[leg(a, b) if a is not b else (0.0, 0.0) for b in points] for a in points]
        self.close = [location.window_close_minutes() for location in locations]
        self.start = getattr(route, "departure_minutes", None) or 0.0
        # A delivery may carry its own minutes (a repeat delivery at Denver); the DC's standard otherwise.
        self.service = [
            float(stop.service_minutes) if getattr(stop, "service_minutes", None) is not None else float(service)
            for stop in route.stops
        ]
        self.stops = len(locations)
        self.combo = trailer_lengths_ft(route.trailer_config)[1]
        self.rates = rates

    def walk(self, order) -> tuple[float, float, tuple[int, ...]]:
        miles = minutes = 0.0
        clock = self.start
        late: list[int] = []
        previous = 0
        for position in order:
            leg_miles, leg_minutes = self.legs[previous][position + 1]
            miles += leg_miles
            minutes += leg_minutes + self.service[position]
            clock += leg_minutes
            if clock > self.close[position]:
                late.append(position)
            clock += self.service[position]
            previous = position + 1
        leg_miles, leg_minutes = self.legs[previous][0]
        return miles + leg_miles, minutes + leg_minutes, tuple(late)

    def cost(self, miles: float, minutes: float) -> float:
        return route_cost(
            total_miles=miles, total_minutes=minutes, n_stops=self.stops, is_combo=self.combo, rates=self.rates,
            drive_minutes=max(0.0, minutes - sum(self.service)),
        )


def _change(miles: float, cost: float) -> str:
    """A change in miles and cost in words: none when both round to zero."""
    miles, cost = round(miles), round(cost)
    if not miles and not cost:
        return "no change in miles or cost"
    return f"{miles:+,.0f} mi and {'+' if cost >= 0 else '-'}${abs(cost):,.0f}"


def _findings_count(findings) -> Counter:
    return Counter(
        (finding.severity, finding.code) for finding in findings
        if finding.severity in ("VIOLATION", "WARNING") and finding.code not in _ALLOWED
    )


def _would(new: list[tuple[str, str]]) -> str:
    return "moving it last would " + " and ".join(
        sorted({_WOULD.get(code, f"raise {code}") for _, code in new}),
    )


class _Repair:
    def __init__(
        self, result, locations, bundle, *, matrix, depot, certify, paired_route_ids, plan_day, yard_equipment,
        plan_date,
    ) -> None:
        self.result = result
        self.locations = locations
        self.locs = {loc.location_code: loc for loc in locations}
        self.bundle = bundle
        self.matrix = matrix
        self.depot = depot
        self.certify = certify
        self.paired = set(paired_route_ids or ())
        self.plan_day = plan_day
        self.yard_equipment = yard_equipment
        self.rates = effective_rates(bundle, plan_date)
        self.leg = _LegLookup(matrix)
        self.service = profile_for_bundle(bundle).service_minutes
        self.pup_drop = pup_drop_codes(bundle)

    def editable(self, route: Route) -> bool:
        return not (
            route.route_id in self.paired or route.consolidated_set or route.linehaul_partner_route_id
            or route.stop_order_by_router or route.relay_applied
        )

    def loaded(self, route: Route, split_elsewhere) -> list[Trailer]:
        """The trailers the route would carry: lead and pup of a set as the loading plan would split it."""
        slots = trailer_slots(route, self.bundle)
        if slots is not None:
            lead_only = (
                {stop.location_code for stop in route.stops if stop.location_code in self.pup_drop}
                if self.pup_drop and is_pup_drop_set(route.trailer_config) else set()
            )
            plan = plan_intact_loads(
                route, slots, self.bundle,
                unsplittable={code for code, temperature in split_elsewhere if temperature == route.temperature_group},
                lead_only=lead_only,
            )
            if plan is not None:
                return plan_trailers(plan)
        return [route_trailer(route)]

    def retimed(self, route: Route, order=None) -> Route:
        """A copy of ``route`` with its stops in ``order``, timed and costed on the plan's road miles and minutes."""
        probe = route.model_copy(deep=True)
        if order is not None:
            stops = probe.stops
            probe.stops = [stops[index] for index in order]
        _recompute_route(probe, self.depot, self.locs, self.bundle, self.rates, self.leg)
        return probe

    def validated(self, route: Route) -> Counter:
        return _findings_count(validate_routes(
            [route], self.locations, self.bundle, paired_route_ids=self.paired, plan_day_of_week=self.plan_day,
            matrix=self.matrix, yard_equipment=self.yard_equipment,
        ))

    def best_order(self, route: Route, frozen: int) -> tuple[Route | None, str]:
        """The cheapest feasible re-ordering of ``route`` with its stop ``frozen`` last, or why there is none."""
        locations = [self.locs.get(stop.location_code) for stop in route.stops]
        if any(location is None for location in locations):
            return None, "a store is not in the plan's location table"
        count = len(route.stops)
        walker = _Walker(route, self.depot, locations, self.leg, self.service, self.rates)
        already_late = set(walker.walk(range(count))[2])
        others = [index for index in range(count) if index != frozen]
        orders = permutations(others) if math.factorial(len(others)) <= MAX_ORDERS else iter([tuple(others)])

        def options():
            for rest in orders:
                order = (*rest, frozen)
                miles, minutes, late = walker.walk(order)
                if set(late) <= already_late:
                    yield (
                        round(walker.cost(miles, minutes), 2),
                        sum(abs(new - old) for old, new in enumerate(order)), order,
                    )

        ranked = heapq.nsmallest(MAX_TRIES, options())
        if not ranked:
            return None, "no order with it last reaches every store before its window closes"
        before = self.validated(self.retimed(route))
        why = ""
        for _, _, order in ranked:
            probe = self.retimed(route, order)
            if self.certify is not None:
                # Exact truck miles and motorway evidence for the edges the new order uses.
                self.certify([probe])
                probe = self.retimed(probe)
            after = self.validated(probe)
            new = [key for key, number in after.items() if number > before.get(key, 0)]
            if not new:
                return probe, ""
            why = why or _would(new)
        return None, why

    def try_route(self, route: Route, split_elsewhere) -> tuple[Route, FrozenLastMove] | None:
        frozen = frozen_stop_indexes(route.stops)
        if len(frozen) != 1 or not has_other_freight(route.stops):
            return None
        if all(trailer.problem is None for trailer in self.loaded(route, split_elsewhere)):
            return None
        store = route.stops[frozen[0]].location_code
        count = len(route.stops)
        move = FrozenLastMove(route.route_id, store, frozen[0] + 1, count, moved=False)
        found, why = self.best_order(route, frozen[0])
        if found is None:
            route.frozen_last_decision = (
                f"Frozen store {store} is stop {move.was} of {count}, not the last ({_CITE}). "
                f"The pilot tried to put it last and kept the solver's order: {why}."
            )
            return route, move
        move.moved = True
        move.miles = round(found.total_miles - route.total_miles, 1)
        move.cost = round(found.estimated_cost_usd - route.estimated_cost_usd, 2)
        if route.cost_breakdown is not None and route.cost_breakdown.vs_singles_usd is not None:
            singles = route.cost_breakdown.vs_singles_usd
            found.cost_breakdown = found.cost_breakdown.model_copy(update={
                "vs_singles_usd": singles, "saved_vs_singles_usd": round(singles - found.cost_breakdown.total, 2),
            })
        found.nearest_first_applied = False
        # The layover check judged the solver's order.
        found.layover_decision = None
        found.frozen_last_decision = (
            f"Frozen store {store} was stop {move.was} of {count} and is now the last stop ({_CITE}): Frozen rides in "
            "the nose of the trailer behind a bulkhead, so its store is delivered last. This is the cheapest order "
            "with it last that keeps every delivery window, the driver hours and the route's other checks: "
            f"{_change(move.miles, move.cost)} against the solver's order."
        )
        return found, move


def repair_frozen_last(
    result,
    locations,
    bundle,
    *,
    matrix=None,
    depot=None,
    certify: Callable[[list], None] | None = None,
    paired_route_ids=None,
    plan_day: str | None = None,
    yard_equipment: dict | None = None,
    plan_date=None,
) -> list[FrozenLastMove]:
    """Put the Frozen store last on every route that carries it with other freight and can be re-ordered.

    Mutates ``result`` (the re-ordered routes and the plan totals) and returns what it did for each route whose Frozen
    store was not last. ``certify`` receives a re-ordered route so its new edges carry exact truck evidence before it
    is validated.
    """
    if not profile_for_bundle(bundle).frozen_last_rule or not result.routes:
        return []
    depot = depot or select_primary_depot(locations)
    if depot is None:
        return []
    repair = _Repair(
        result, locations, bundle, matrix=matrix, depot=depot, certify=certify, paired_route_ids=paired_route_ids,
        plan_day=plan_day, yard_equipment=yard_equipment, plan_date=plan_date,
    )
    split_elsewhere = stores_split_across_routes(result.routes)
    moves: list[FrozenLastMove] = []
    for index, route in enumerate(list(result.routes)):
        if not repair.editable(route):
            continue
        outcome = repair.try_route(route, split_elsewhere)
        if outcome is not None:
            result.routes[index], move = outcome
            moves.append(move)
    if any(move.moved for move in moves):
        refresh_plan_totals(result)
    return moves


def _labels(route_ids, numbers: dict[str, str]) -> str:
    items = [f"{numbers[route_id]} ({route_id})" if route_id in numbers else route_id for route_id in route_ids]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def frozen_last_note(moves: list[FrozenLastMove], result) -> str | None:
    """The plan's note on the Frozen last-stop rule, from what the pass did and the findings that remain; None when
    nothing was moved and nothing is flagged."""
    flagged = {
        code: sorted({finding.route_id for finding in result.exceptions if finding.code == code and finding.route_id})
        for code in (NOT_LAST, SECOND_STORE)
    }
    moved = [move for move in moves if move.moved]
    if not moved and not any(flagged.values()):
        return None
    numbers = {route.route_id: route.route_number for route in result.routes if route.route_number}
    parts = [
        f"{FROZEN_LAST_NOTE_PREFIX} ({_CITE}): Frozen rides in the nose of a trailer behind a bulkhead, so on a "
        "trailer that also carries Grocery or Fresh its store is the last stop and a second Frozen store goes on "
        "another trailer or route."
    ]
    if moved:
        parts.append(
            f"{len(moved)} route(s) were re-ordered to put the Frozen store last "
            f"({_labels([move.route_id for move in moved], numbers)}), the cheapest order for each that keeps its "
            f"delivery windows and driver hours: {_change(sum(move.miles for move in moved), sum(move.cost for move in moved))} "
            "in all."
        )
    if flagged[NOT_LAST]:
        parts.append(
            f"{len(flagged[NOT_LAST])} route(s) still have a Frozen store that is not the last stop of its trailer "
            f"({_labels(flagged[NOT_LAST], numbers)}, {NOT_LAST}): putting it last would break a delivery window, "
            "the driver hours or another rule, or the route is one the pilot does not re-order."
        )
    if flagged[SECOND_STORE]:
        parts.append(
            f"{len(flagged[SECOND_STORE])} route(s) have Frozen for more than one store on a trailer "
            f"({_labels(flagged[SECOND_STORE], numbers)}, {SECOND_STORE}): the pilot does not move a second Frozen "
            "store, so a router loads it on another trailer or route."
        )
    return " ".join(parts)
