"""Relay-only stores always ride a relay.

22901, 22909 and 22940 may ride only relay loads. A plan can still
leave one on a route without a relay turn: every turn in its lane is in use,
or its route mixes lanes and cannot relay. Acme, October 1: "These should
always go on the relay. If needed other stores can be removed from the relay to
a DSD route."

This pass moves such a store onto a relay load in its lane, or onto a lane
route that a spare turn can relay. When that load has no room, the load's other
stores move onto the store's old route, which runs direct from SLC (a DSD
route). A move stands only when the store ends up relayed, the plan gains no
violation and no store pair rule is newly broken; otherwise
RELAY_ONLY_STORE_NOT_RELAYED keeps blocking release.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Callable

from ..models import RouteStop
from ..solver import validate_routes
from ..solver.constraint_encoder import mixed_temperature_label, route_stop_cap
from ..solver.cost_model import effective_rates
from ..solver.relay_solver import (
    RELAY_SUPERSEDED_CODES,
    _lane_for_store,
    _lane_short,
    apply_hos_relays,
    route_relay_lane,
)
from ..solver.routing_contract import store_group_override_findings
from ..solver.store_pairs import break_keys, rules_of
from ..solver.vrp_solver import refresh_trailer_body, select_primary_depot
from .move_stops import _LegLookup, _recompute_route, refresh_plan_totals

RELAY_ONLY_NOTE_PREFIX = "Relay-only stores:"
_HELD_CODE = "RELAY_ONLY_STORE_NOT_RELAYED"
_CAPACITY_TOLERANCE = 0.05


@dataclass
class RelayOnlyMove:
    store: str
    lane: str
    from_route_id: str
    to_route_id: str
    displaced: list[str] = field(default_factory=list)
    from_route_dropped: bool = False


def _merge_stop(into: RouteStop, extra: RouteStop) -> None:
    into.weight_delivered_lbs += extra.weight_delivered_lbs
    into.cube_delivered += extra.cube_delivered
    into.order_ids = [*into.order_ids, *(o for o in extra.order_ids if o not in into.order_ids)]
    into.orders = [*into.orders, *extra.orders]
    into.is_crossdock = into.is_crossdock or extra.is_crossdock
    into.cross_dock_for = sorted({*into.cross_dock_for, *extra.cross_dock_for})


class _Repair:
    def __init__(
        self, locations, bundle, *, matrix, relay_drivers, paired_route_ids,
        plan_day, yard_equipment, depot, certify,
    ) -> None:
        self.locations = locations
        self.locs = {loc.location_code: loc for loc in locations}
        self.bundle = bundle
        self.matrix = matrix
        self.relay_drivers = relay_drivers
        self.paired = set(paired_route_ids or ())
        self.plan_day = plan_day
        self.yard_equipment = yard_equipment
        self.depot = depot
        self.certify = certify
        self.relay_only = set(getattr(bundle, "store_groups_relay_only_codes", None) or ())
        self.pair_rules = rules_of(bundle)
        self.rates = effective_rates(bundle)
        self.leg = _LegLookup(matrix)
        self.open_mixing = getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open"

    def relays(self, routes) -> dict:
        return apply_hos_relays(
            routes, self.locations, self.bundle,
            relay_drivers=self.relay_drivers, paired_route_ids=self.paired,
            plan_day=self.plan_day,
        )

    def editable(self, route) -> bool:
        return not (
            route.route_id in self.paired or route.consolidated_set
            or route.linehaul_partner_route_id
        )

    def held(self, routes) -> list[tuple[int, str]]:
        """(route index, store) for each relay-only store on a route without a relay."""
        return [
            (index, code)
            for index, route in enumerate(routes) if not route.relay_applied
            for code in sorted({stop.location_code for stop in route.stops} & self.relay_only)
        ]

    def blocking(self, routes) -> Counter:
        findings = validate_routes(
            routes, self.locations, self.bundle,
            paired_route_ids=self.paired, plan_day_of_week=self.plan_day,
            matrix=self.matrix, yard_equipment=self.yard_equipment,
        )
        findings += store_group_override_findings(SimpleNamespace(routes=routes), self.bundle)
        relayed = {route.route_id for route in routes if route.relay_applied}
        return Counter(
            finding.code for finding in findings
            if finding.severity == "VIOLATION" and finding.code != _HELD_CODE
            and not (finding.route_id in relayed and finding.code in RELAY_SUPERSEDED_CODES)
        )

    def pair_breaks(self, routes) -> set:
        """Store pair rules the routes break."""
        return break_keys(routes, self.pair_rules) if self.pair_rules else set()

    def fits(self, route) -> bool:
        trailer = self.bundle.trailer(route.trailer_config)
        if trailer is not None and len(route.stops) > route_stop_cap(
            trailer, route.stops, route.temperature_group,
        ):
            return False
        return (
            route.total_weight_lbs <= route.weight_capacity_lbs + _CAPACITY_TOLERANCE
            and route.total_cube <= route.cube_capacity + _CAPACITY_TOLERANCE
        )

    def insertion(self, route, loc) -> tuple[int, float] | None:
        """Cheapest position (by added miles) for ``loc`` on ``route``."""
        path = [self.depot, *(self.locs.get(stop.location_code) for stop in route.stops), self.depot]
        if any(point is None for point in path):
            return None
        best: tuple[int, float] | None = None
        for index in range(len(path) - 1):
            before, after = path[index], path[index + 1]
            added = self.leg(before, loc)[0] + self.leg(loc, after)[0] - self.leg(before, after)[0]
            if best is None or added < best[1] - 1e-9:
                best = (index, added)
        return best

    def insert(self, route, stop: RouteStop) -> bool:
        same = next((s for s in route.stops if s.location_code == stop.location_code), None)
        if same is not None:
            _merge_stop(same, stop)
            return True
        loc = self.locs.get(stop.location_code)
        spot = self.insertion(route, loc) if loc is not None else None
        if spot is None:
            return False
        route.stops.insert(spot[0], RouteStop(**stop.model_dump()))
        return True

    def recompute(self, route) -> None:
        _recompute_route(route, self.depot, self.locs, self.bundle, self.rates, self.leg)
        temperatures = [line.temperature_group for stop in route.stops for line in stop.orders]
        if self.open_mixing and temperatures:
            route.temperature_group = mixed_temperature_label(temperatures)
        refresh_trailer_body(route)
        route.relay_artifacts_ready = False
        # The layover check and the nearest-first order judged the old route.
        route.layover_decision = None
        route.nearest_first_applied = False

    def make_room(self, route) -> list[RouteStop] | None:
        """Take other stores off ``route`` until it fits: the smallest store
        that makes room on its own, otherwise the largest, then look again."""
        displaced: list[RouteStop] = []
        while not self.fits(route):
            movable = [
                index for index, stop in enumerate(route.stops)
                if stop.location_code not in self.relay_only
            ]
            if not movable:
                return None

            def size(index: int) -> tuple[float, float, str]:
                stop = route.stops[index]
                return stop.cube_delivered, stop.weight_delivered_lbs, stop.location_code

            choice = None
            for index in sorted(movable, key=size):
                probe = route.model_copy(deep=True)
                del probe.stops[index]
                self.recompute(probe)
                if self.fits(probe):
                    choice = index
                    break
            if choice is None:
                choice = max(movable, key=size)
            displaced.append(route.stops.pop(choice))
            self.recompute(route)
        return displaced

    def attempt(self, routes, src: int, dst: int, code: str, before: Counter, held: int):
        # Only the two edited routes need their own stops; the relay pass and
        # the validator set top-level route fields only.
        trial = [
            route.model_copy(deep=index in (src, dst)) for index, route in enumerate(routes)
        ]
        source, target = trial[src], trial[dst]
        moving = [stop for stop in source.stops if stop.location_code == code]
        source.stops = [stop for stop in source.stops if stop.location_code != code]
        if not all(self.insert(target, stop) for stop in moving):
            return None
        self.recompute(target)
        displaced = self.make_room(target)
        if displaced is None or not all(self.insert(source, stop) for stop in displaced):
            return None
        if source.stops:
            self.recompute(source)
            if not self.fits(source):
                return None
        edited = [route for route in (target, source) if route.stops]
        if self.certify is not None:
            # Exact truck miles and motorway evidence for the new edges.
            self.certify(edited)
            for route in edited:
                self.recompute(route)
        trial = [route for route in trial if route.stops]
        self.relays(trial)
        if not target.relay_applied or len(self.held(trial)) >= held:
            return None
        # A move that makes a store ride beside one Acme keeps apart, or
        # leaves a pair that rides together on two routes, does not stand.
        if self.pair_breaks(trial) - self.pair_breaks(routes):
            return None
        if self.blocking(trial) - before:
            return None
        return trial, RelayOnlyMove(
            store=code,
            lane=target.relay_lane or "",
            from_route_id=source.route_id,
            to_route_id=target.route_id,
            displaced=[stop.location_code for stop in displaced],
            from_route_dropped=not source.stops,
        )

    def spare_turns(self, summary: dict, lane: str) -> float:
        if summary.get("availability_assumed"):
            return math.inf
        available = summary.get("available_turns_by_lane", {}).get(lane, 0)
        return available - summary.get("applied_by_lane", {}).get(lane, 0)

    def try_store(self, routes, src: int, code: str, before: Counter, held: int, summary: dict):
        source = routes[src]
        loc = self.locs.get(code)
        lane = _lane_for_store(loc) if loc is not None else None
        if lane is None:
            return None
        label = _lane_short(lane)
        spare = self.spare_turns(summary, label)
        candidates = []
        for index, target in enumerate(routes):
            if index == src or not target.stops or not self.editable(target):
                continue
            if not self.open_mixing and target.temperature_group != source.temperature_group:
                continue
            if target.relay_applied:
                if target.relay_lane != label:
                    continue
            else:
                target_lane = route_relay_lane(target, self.locs, self.depot)
                if spare < 1 or target_lane is None or _lane_short(target_lane) != label:
                    continue
            spot = self.insertion(target, loc)
            if spot is not None:
                candidates.append((not target.relay_applied, round(spot[1], 3), target.route_id, index))
        for *_, index in sorted(candidates):
            outcome = self.attempt(routes, src, index, code, before, held)
            if outcome is not None:
                return outcome
        return None


def repair_relay_only_stores(
    result,
    locations,
    bundle,
    *,
    matrix=None,
    relay_drivers: dict | None = None,
    paired_route_ids=None,
    plan_day: str | None = None,
    yard_equipment: dict | None = None,
    depot=None,
    certify: Callable[[list], None] | None = None,
) -> list[RelayOnlyMove]:
    """Put every relay-only store on a relay load where the plan allows it.

    Mutates ``result`` (routes, relay flags and totals) and returns the moves
    made. ``certify`` receives each trial's edited routes so new edges carry
    exact truck evidence before the trial is validated.
    """
    relay_only = set(getattr(bundle, "store_groups_relay_only_codes", None) or ())
    if not relay_only or not result.routes:
        return []
    depot = depot or select_primary_depot(locations)
    if depot is None:
        return []
    repair = _Repair(
        locations, bundle, matrix=matrix, relay_drivers=relay_drivers,
        paired_route_ids=paired_route_ids, plan_day=plan_day,
        yard_equipment=yard_equipment, depot=depot, certify=certify,
    )
    routes = list(result.routes)
    summary = repair.relays(routes)
    held = repair.held(routes)
    moves: list[RelayOnlyMove] = []
    while held:
        before = repair.blocking(routes)
        for src, code in held:
            if not repair.editable(routes[src]):
                continue
            outcome = repair.try_store(routes, src, code, before, len(held), summary)
            if outcome is not None:
                routes, move = outcome
                moves.append(move)
                break
        else:
            break
        summary = repair.relays(routes)
        held = repair.held(routes)
    if moves:
        result.routes = routes
        refresh_plan_totals(result)
    return moves


def relay_only_note(moves: list[RelayOnlyMove], routes) -> str | None:
    """Plan consideration for the moves, labelled with route numbers if set."""
    if not moves:
        return None
    numbers = {route.route_id: route.route_number for route in routes if route.route_number}

    def label(route_id: str) -> str:
        number = numbers.get(route_id)
        return f"{number} ({route_id})" if number else route_id

    sentences = []
    for move in moves:
        text = (
            f"{move.store} moved from {label(move.from_route_id)} to "
            f"{label(move.to_route_id)}, a {move.lane} relay load"
        )
        if move.displaced:
            text += (
                f"; {', '.join(move.displaced)} moved from {label(move.to_route_id)} "
                f"to {label(move.from_route_id)}, which runs direct from SLC"
            )
        elif move.from_route_dropped:
            text += f"; {label(move.from_route_id)} had no other stops and was dropped"
        sentences.append(text + ".")
    return (
        f"{RELAY_ONLY_NOTE_PREFIX} " + " ".join(sentences)
        + " Acme (2026-10-01): relay-only stores always ride the relay,"
        " and other stores may come off a relay load onto a DSD route."
    )
