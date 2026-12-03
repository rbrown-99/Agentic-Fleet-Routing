"""Topping off far routes: a truck is dropped by filling the room the trucks near it have left.

Acme Denver (2026-11-06) said Legacy Router "fills far routes with parts of nearby stores": any store near a
far route may be split to fill it, a piece is more than 70 cube, whole commodity orders move before an order line is
split, and a split is made to save a truck. the legacy router's far trucks leave Denver about 97% full where the pilot's leave
about 70%, and most of the pilot's extra cost is those trucks' miles.

The base solve cannot find these splits: offering every store in pieces gives its search more to place and a worse
plan, and ``_split_stores_to_drop_loads`` re-solves a whole group at a time and reaches few of them. This pass reads
the finished routes instead. Each route in turn is a donor: its stores go, whole or in pieces, onto the room the
nearest other routes have left, each where it adds the least. Freight of a store that already rides on another route
joins that route's stop for nothing. The real solver then plans every route that gained freight, and the change is
kept only when all of these hold:

* every route plans cleanly, one route for each,
* every order line is still carried once, in full,
* the plan costs less,
* no stop misses a window it met before,
* no more routes lay over,
* no route carries more Frozen with other freight than a bulkhead holds that did not already,
* no more Frozen-with-Fresh routes than the DC has multi-temp trailers for, and no more than a plan already over them had,
* no violation is new and no store pair rule is newly broken.

``propose`` is pure (it knows routes only as stores in an order, freight and room) so it can be tested on its own;
``top_off_far_routes`` is the pass ``solve_vrp`` calls. The pass stops on fixed counts of proposals and solver
iterations, never on the clock, so a board gives the same plan every run.

It looks twice. The first look is the pass as it has always run. The second, wider look (``WIDE_LOOK``) runs on a copy of
the plan as it was before the first and lets a dropped route's freight go to more routes, so it finds drops the first
cannot reach; it is run in ``WIDE_TRIES`` seeded orders of the proposals and the cheapest plan of all of them replaces the
first look's only when it costs less, so the second look never makes a plan dearer.
"""
from __future__ import annotations

import logging
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from .constraint_encoder import is_frozen_only
from .split_candidates import PALLET_CUBE, sized_pieces

log = logging.getLogger(__name__)

# False leaves the plan as the passes before it made it.
ENABLED = True
# A store rides on at most this many routes after the pass; None is no limit, which is what Acme Denver
# answered in fleet operating policy. A DC's fill-split rule
# may set one. Even then a donor's freight goes to at most MAX_TOUCHED routes.
MAX_PIECES: int | None = None
_RULE = object()  # "use the module's own" for a limit a caller leaves out; None itself means no limit
# A donor's freight is offered to this many of the nearest routes with room (and to every route that already
# carries one of its stores), and goes to at most MAX_TOUCHED of them.
MAX_RECEIVERS = 40
MAX_TOUCHED = 3
# A proposal is worth the solver only when it should save at least this much (dollars on the route cost).
MIN_ESTIMATED_SAVING = 50.0
# The solver then has to confirm a saving of more than this much.
MIN_SAVING = 1.0
# Bounds on what one plan can spend: proposals confirmed with the solver, and routes dropped.
PROPOSALS_PER_ROUND = 10
MAX_ATTEMPTS = 40
MAX_DROPS = 30
# Each receiving route is re-planned alone: a fixed number of improving solutions, the time only a safety bound.
SOLVE_MS = 2000
SOLUTION_LIMIT = 60

# A second, wider look. The first look above reaches a few
# routes; the wider one lets a dropped route's freight go to more of them and tries proposals whose expected saving is
# small, because the solver's answer is what counts. It runs on a copy of the plan as it was before the first look and its
# result replaces the first look's only when it costs less, so the plan is never dearer for it. On the nine Denver sessions
# of October 23 and 29 (Standard search) it takes three more routes off (October 23 Fresh 39 to 38, Fresh + Frozen 44 to 43,
# October 29 Fresh + Frozen 36 to 35) and about $1,800 off the cost with the tries below; no limit wider than this changed
# any plan.
WIDE_LOOK = True
WIDE_MAX_RECEIVERS = 80
WIDE_MAX_TOUCHED = 8
WIDE_MIN_ESTIMATED_SAVING = 0.0
WIDE_PROPOSALS_PER_ROUND = 40
WIDE_MAX_ATTEMPTS = 200
# The wide look is tried in several orders. The expected saving that ranks the proposals is a rough guide, and which drop
# to make first changes where the pass ends: on the October 23 Fresh board the plans from twelve orders cost between
# $55,480 and $56,441 against $56,396 for the order of expected saving. Try 0 takes that order; each later try scales
# every expected saving by a seeded factor within a fraction of 1 first, the fractions cycling through
# WIDE_ORDER_NOISE (a small one finds what a large one skips on some boards and the reverse on others). Tries are fixed
# in number and seeded, so a board still gives the same plan every run, and the cheapest plan of all the tries is the
# one kept.
WIDE_TRIES = 7
WIDE_ORDER_NOISE = (0.1, 0.3, 0.6)


@dataclass(frozen=True)
class Budget:
    """How far one look at the plan reaches: the routes it offers a donor's freight to, the routes a donor's freight may
    go to, the saving a proposal must promise to be tried, and what a run may spend."""

    max_receivers: int
    max_touched: int
    min_estimated_saving: float
    proposals_per_round: int
    max_attempts: int
    max_drops: int


def first_look() -> Budget:
    """The pass as it has always run (read when called, so a test may change the module's limits)."""
    return Budget(MAX_RECEIVERS, MAX_TOUCHED, MIN_ESTIMATED_SAVING, PROPOSALS_PER_ROUND, MAX_ATTEMPTS, MAX_DROPS)


def wide_look() -> Budget:
    return Budget(
        WIDE_MAX_RECEIVERS, WIDE_MAX_TOUCHED, WIDE_MIN_ESTIMATED_SAVING, WIDE_PROPOSALS_PER_ROUND, WIDE_MAX_ATTEMPTS,
        MAX_DROPS,
    )


@dataclass
class Load:
    """One route as the planner reads it."""

    key: int
    order: list[str]                 # its stores in the order it visits them
    demands: dict[str, dict]         # store -> its freight (cube, weight_lbs, order_lines, ...)
    cube_cap: float
    weight_base: float               # the trailer's rating, before a rule lowers it by the route's two ends
    stop_caps: tuple[int, int]       # most stops, and most stops of a route that carries only Frozen
    temperature: str
    cost: float
    miles: float = 0.0

    @property
    def cube(self) -> float:
        return sum(float(d["cube"]) for d in self.demands.values())

    @property
    def weight(self) -> float:
        return sum(float(d["weight_lbs"]) for d in self.demands.values())


@dataclass(frozen=True)
class Limits:
    """What the planner needs to know about the DC to cost a placement and test that it fits."""

    depot: str
    minutes: Callable[[str, str], float]                       # driving minutes between two stops
    drive_per_minute: float
    stop_usd: float                                             # one delivery: its service minutes at the rate
    weight_cap: Callable[[Sequence[str], float], float]         # (stores in order, rating) -> payload allowed
    min_cube: float                                             # a split piece is more than this
    # A line is cut in multiples of this many cube (a pallet), or 1 for any size.
    cut_unit: float = PALLET_CUBE


@dataclass(frozen=True)
class Placement:
    """Freight of one store that a proposal puts on a receiving route."""

    receiver: int
    piece: dict


@dataclass(frozen=True)
class Proposal:
    """A donor route emptied onto others, with the saving the planner expects."""

    donor: int
    placements: tuple[Placement, ...]
    saving: float
    splits: tuple[str, ...]          # the donor's stores that ride on two or more routes afterwards

    @property
    def receivers(self) -> tuple[int, ...]:
        return tuple(dict.fromkeys(placement.receiver for placement in self.placements))


@dataclass
class _Room:
    """A route that may take freight: its order, load and freight as the proposal builds on it."""

    load: Load
    order: list[str]
    cube: float
    weight: float
    demands: list[dict] = field(default_factory=list)

    @property
    def key(self) -> int:
        return self.load.key


def _stop_cap(load: Load, demands: Iterable[dict]) -> int:
    only_frozen = all(
        is_frozen_only((line.get("temperature_group") for line in demand.get("order_lines") or []), load.temperature)
        for demand in demands
    )
    return load.stop_caps[1] if only_frozen else load.stop_caps[0]


def _insert(order: Sequence[str], code: str, limits: Limits) -> tuple[list[str], float]:
    """The order with ``code`` added where it adds the fewest driving minutes, and those minutes."""
    path = [limits.depot, *order, limits.depot]
    best_at, best_extra = 0, None
    for at in range(len(path) - 1):
        here, there = path[at], path[at + 1]
        extra = limits.minutes(here, code) + limits.minutes(code, there) - limits.minutes(here, there)
        if best_extra is None or extra < best_extra - 1e-9:
            best_at, best_extra = at, extra
    return [*order[:best_at], code, *order[best_at:]], float(best_extra or 0.0)


def _fit(room: _Room, piece: dict, limits: Limits) -> tuple[list[str], float] | None:
    """The room's order and the dollars it adds when it takes ``piece``, or None when the piece does not fit.

    Freight of a store the route already calls at joins that stop: no new stop, no detour.
    """
    code = piece["location_code"]
    if room.cube + float(piece["cube"]) > room.load.cube_cap + 1e-6:
        return None
    if code in room.order:
        order, cost = room.order, 0.0
    else:
        order, extra = _insert(room.order, code, limits)
        if len(order) > _stop_cap(room.load, [*room.demands, piece]):
            return None
        cost = extra * limits.drive_per_minute + limits.stop_usd
    if room.weight + float(piece["weight_lbs"]) > limits.weight_cap(order, room.load.weight_base) + 1e-6:
        return None
    return order, cost


class _Allowance:
    """Which routes may take a piece of one store: a store rides on at most ``max_pieces`` routes in the end.

    ``carrying`` are the other routes that already carry the store; they keep it, and may take more of it for free.
    A route that does not carry it yet may take a piece only while the store is on fewer routes than that, unless
    ``max_pieces`` is None (no limit; the donor's ``max_touched`` routes still bound it).
    """

    def __init__(self, carrying: set[int], touched: set[int], max_pieces: int | None, max_touched: int):
        self.carrying, self.touched = carrying, touched
        self.max_pieces, self.max_touched = max_pieces, max_touched

    @property
    def steps(self) -> int:
        """Most routes one store's freight can be spread over in one placement."""
        return self.max_touched if self.max_pieces is None else self.max_pieces

    def allows(self, key: int, used: set[int]) -> bool:
        if key in used:
            return False
        if key not in self.touched and len(self.touched | used) >= self.max_touched:
            return False
        return key in self.carrying or self.max_pieces is None or len(self.carrying | used) < self.max_pieces


def _cheapest(
    rooms: Iterable[_Room], demand: dict, limits: Limits, allowance: _Allowance, used: set[int],
) -> tuple[_Room, dict, list[str], float] | None:
    """Where all of ``demand`` fits for the least."""
    best = None
    for room in rooms:
        if not allowance.allows(room.key, used):
            continue
        fit = _fit(room, demand, limits)
        if fit is None:
            continue
        order, delta = fit
        if best is None or (delta, room.key) < (best[3], best[0].key):
            best = (room, demand, order, delta)
    return best


def _cut(room: _Room, remaining: dict, limits: Limits) -> tuple[dict, dict, list[str], float] | None:
    """The piece of ``remaining`` that fills this room, what is left, and where the piece goes.

    Whole commodity orders first, then the largest order left in multiples of ``limits.cut_unit`` (a pallet, or 1 cube
    for any size), each piece more than the floor.
    A piece too heavy for the room is cut again, smaller.
    """
    target = room.load.cube_cap - room.cube
    for _ in range(2):
        pair = sized_pieces(remaining, target, min_cube=limits.min_cube, pallet_cube=limits.cut_unit)
        if pair is None:
            return None
        first, rest = pair
        fit = _fit(room, first, limits)
        if fit is not None:
            return first, rest, fit[0], fit[1]
        order, _extra = (
            (room.order, 0.0) if first["location_code"] in room.order
            else _insert(room.order, first["location_code"], limits)
        )
        room_weight = limits.weight_cap(order, room.load.weight_base) - room.weight
        if room_weight <= 0 or float(first["weight_lbs"]) <= room_weight:
            return None
        target = float(first["cube"]) * room_weight / float(first["weight_lbs"])
    return None


def _place(
    demand: dict, rooms: dict[int, _Room], limits: Limits, allowance: _Allowance,
) -> list[tuple[_Room, dict, list[str], float]] | None:
    """Where one store's freight goes: whole on one route when any has room, else in pieces.

    Returns (room, piece, room's new order, dollars added) for each piece, or None when it cannot be placed.
    """
    whole = _cheapest(rooms.values(), demand, limits, allowance, set())
    if whole is not None:
        return [whole]
    chosen: list[tuple[_Room, dict, list[str], float]] = []
    used: set[int] = set()
    remaining = demand
    for step in range(allowance.steps):
        free = [room for room in rooms.values() if room.key not in used]
        finish = _cheapest(free, remaining, limits, allowance, used)
        if finish is not None:
            chosen.append(finish)
            return chosen
        if step == allowance.steps - 1:
            return None
        best = None
        for room in free:
            if not allowance.allows(room.key, used):
                continue
            cut = _cut(room, remaining, limits)
            if cut is None:
                continue
            first, rest, order, delta = cut
            score = (delta, -float(first["cube"]), room.key)
            if best is None or score < best[0]:
                best = (score, room, first, rest, order, delta)
        if best is None:
            return None
        _score, room, first, rest, order, delta = best
        chosen.append((room, first, order, delta))
        used.add(room.key)
        remaining = rest
    return None


def _rooms_near(
    donor: Load, loads: Sequence[Load], limits: Limits, count: int, carriers: dict[str, set[int]],
) -> dict[int, _Room]:
    """The routes with room nearest the donor's stores, and every route that carries one of them."""
    forced = {key for code in donor.demands for key in carriers[code]} - {donor.key}
    floor = min([limits.min_cube, *(float(d["cube"]) for d in donor.demands.values())])
    ranked = []
    for load in loads:
        spare = load.cube_cap - load.cube
        if load.key == donor.key or not load.order or spare <= 1e-6:
            continue
        if load.key not in forced and spare < floor:
            continue
        gap = min(min(limits.minutes(a, b), limits.minutes(b, a)) for a in donor.order for b in load.order)
        ranked.append((gap, load.key, load))
    ranked.sort(key=lambda item: item[:2])
    near = [load for _gap, key, load in ranked if key not in forced][:count]
    picked = [load for _gap, key, load in ranked if key in forced] + near
    return {
        load.key: _Room(load, list(load.order), load.cube, load.weight, list(load.demands.values()))
        for load in picked
    }


def _empty(
    donor: Load, rooms: dict[int, _Room], limits: Limits, max_pieces: int | None, max_touched: int,
    carriers: dict[str, set[int]],
) -> Proposal | None:
    touched: set[int] = set()
    placements: list[Placement] = []
    splits: list[str] = []
    added = 0.0
    for code in sorted(donor.demands, key=lambda c: (-float(donor.demands[c]["cube"]), c)):
        carrying = carriers[code] - {donor.key}
        allowance = _Allowance(carrying, touched, max_pieces, max_touched)
        chosen = _place(donor.demands[code], rooms, limits, allowance)
        if chosen is None:
            return None
        landed: set[int] = set()
        for room, piece, order, delta in chosen:
            room.order = order
            room.cube += float(piece["cube"])
            room.weight += float(piece["weight_lbs"])
            room.demands.append(piece)
            touched.add(room.key)
            landed.add(room.key)
            placements.append(Placement(room.key, piece))
            added += delta
        if len(carrying | landed) > 1:
            splits.append(code)
    return Proposal(donor.key, tuple(placements), donor.cost - added, tuple(sorted(splits)))


def propose(
    loads: Sequence[Load],
    limits: Limits,
    *,
    max_pieces: int | None | object = _RULE,
    max_receivers: int | None = None,
    max_touched: int | None = None,
    min_saving: float | None = None,
    immovable: frozenset[str] = frozenset(),
) -> list[Proposal]:
    """Every route that could be dropped by placing its stores on others, the biggest expected saving first.

    ``immovable`` are stores that keep their route (a pair rule names them): a route that carries one cannot be a
    donor. A limit left out is the module's own; ``max_pieces=None`` is no limit on the routes a store rides on.
    """
    max_pieces = MAX_PIECES if max_pieces is _RULE else max_pieces
    max_receivers = MAX_RECEIVERS if max_receivers is None else max_receivers
    max_touched = MAX_TOUCHED if max_touched is None else max_touched
    min_saving = MIN_ESTIMATED_SAVING if min_saving is None else min_saving
    carriers: dict[str, set[int]] = defaultdict(set)
    for load in loads:
        for code in load.demands:
            carriers[code].add(load.key)
    proposals: list[Proposal] = []
    for donor in loads:
        if not donor.demands or immovable & donor.demands.keys():
            continue
        rooms = _rooms_near(donor, loads, limits, max_receivers, carriers)
        if not rooms:
            continue
        found = _empty(donor, rooms, limits, max_pieces, max_touched, carriers)
        if found is not None and found.saving >= min_saving:
            proposals.append(found)
    proposals.sort(key=lambda proposal: (-proposal.saving, proposal.donor))
    return proposals


def reordered(proposals: Sequence[Proposal], rng: random.Random, noise: float) -> list[Proposal]:
    """The proposals ranked by their expected saving after each is scaled by a factor within ``noise`` of 1."""
    return sorted(
        proposals, key=lambda proposal: (-proposal.saving * (1.0 + rng.uniform(-noise, noise)), proposal.donor),
    )


def top_off_far_routes(
    routes: list,
    depot_location,
    locations_by_code: dict,
    matrix,
    bundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date=None,
) -> dict:
    """Drop routes from the plan by topping off the routes near them. Mutates ``routes`` in place.

    Returns the routes removed, the (store, temperature group) pairs split, the dollars and miles saved, the
    proposals confirmed with the solver and why the others were turned down; ``error`` names the exception when
    the pass failed, which leaves the changes it had already kept (each is whole) and nothing of the one that
    failed. A DC with no fill-split rule, or no per-minute rate card, is left alone.
    """
    summary: dict = {
        "routes_removed": 0, "stores": [], "cost_saved": 0.0, "miles_saved": 0.0, "attempts": 0, "rejected": {},
    }
    if not ENABLED or len(routes) < 2:
        return summary
    from ..config import settings
    if not settings.far_route_top_off:
        return summary
    from ..dc_profiles import profile_for_bundle, service_minutes_for
    profile = profile_for_bundle(bundle)
    if profile.fill_split_rule is None:
        return summary
    from .cost_model import effective_rates
    card = effective_rates(bundle, plan_date).minute_card
    if card is None:
        return summary
    runner = None
    pass_settings = dict(
        capacity_relaxation_pct=capacity_relaxation_pct, window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides, priority_first=priority_first, plan_date=plan_date,
    )
    service_minutes = service_minutes_for(bundle)
    # The wide look starts from the plan as it was before the first look touched it.
    spare = [route.model_copy(deep=True) for route in routes] if WIDE_LOOK else None
    try:
        runner = _Pass(
            routes, depot_location, locations_by_code, matrix, bundle, profile, card, service_minutes,
            pass_settings, summary,
        )
        runner.run()
    except Exception as exc:  # an optional improvement must never stop a plan from being made
        # Each kept change swaps routes in one step, so what ``routes`` holds is a whole plan: the changes kept so
        # far, if any, and nothing of the one that failed.
        log.exception("top-off pass failed after keeping %d change(s)", summary["routes_removed"])
        summary["error"] = type(exc).__name__
        if runner is not None:
            runner.finish()
        return summary
    if spare is None:
        return summary
    return _wider_look(
        routes, spare, summary, depot_location, locations_by_code, matrix, bundle, profile, card, service_minutes,
        pass_settings,
    )


def _wider_look(
    routes: list, spare: list, summary: dict, depot_location, locations_by_code, matrix, bundle, profile, card,
    service_minutes, pass_settings: dict,
) -> dict:
    """Run the pass again with the wide budget, ``WIDE_TRIES`` times, each on a copy of ``spare`` (the plan before the first look).

    The cheapest try's plan replaces ``routes`` (the first look's plan) in place when it costs less. A try that fails is passed
    over; when none runs, the first look's plan and its summary are left as they were.
    """
    first_cost = sum(float(route.estimated_cost_usd) for route in routes)
    note: dict = {"first_routes": len(routes), "first_cost": round(first_cost, 2), "adopted": False}
    try_costs: list[float | None] = []
    best: tuple[float, int, list, dict] | None = None
    for seed in range(max(1, WIDE_TRIES)):
        plan = [route.model_copy(deep=True) for route in spare]
        tried: dict = {
            "routes_removed": 0, "stores": [], "cost_saved": 0.0, "miles_saved": 0.0, "attempts": 0, "rejected": {},
        }
        try:
            _Pass(
                plan, depot_location, locations_by_code, matrix, bundle, profile, card, service_minutes, pass_settings,
                tried, budget=wide_look(), seed=seed,
            ).run()
        except Exception as exc:
            log.exception("wide top-off look failed on try %d; passing it over", seed)
            note["error"] = type(exc).__name__
            try_costs.append(None)
            continue
        cost = sum(float(route.estimated_cost_usd) for route in plan)
        try_costs.append(round(cost, 2))
        if best is None or cost < best[0]:
            best = (cost, seed, plan, tried)
    note["try_costs"] = try_costs
    if best is None:
        summary["wide"] = note
        return summary
    wide_cost, seed, plan, tried = best
    note.update(wide_routes=len(plan), wide_cost=round(wide_cost, 2), best_try=seed)
    if wide_cost < first_cost - MIN_SAVING:
        note["adopted"] = True
        routes[:] = plan
        tried["wide"] = note
        return tried
    summary["wide"] = note
    return summary


def _join(into: dict, piece: dict) -> None:
    """Add a piece of freight to the delivery of the same store that a route already makes."""
    into["weight_lbs"] = float(into["weight_lbs"]) + float(piece["weight_lbs"])
    into["cube"] = float(into["cube"]) + float(piece["cube"])
    into["order_ids"] = list(dict.fromkeys([*into["order_ids"], *piece["order_ids"]]))
    into["order_lines"] = [*into["order_lines"], *piece["order_lines"]]
    into["is_crossdock"] = bool(into.get("is_crossdock")) or bool(piece.get("is_crossdock"))
    into["cross_dock_for"] = [*(into.get("cross_dock_for") or []), *(piece.get("cross_dock_for") or [])]
    if "cases" in into or "cases" in piece:
        into["cases"] = int(into.get("cases") or 0) + int(piece.get("cases") or 0)


class _Pass:
    """One plan's run of the pass: its routes, the DC's rules and what has been spent."""

    def __init__(self, routes, depot_location, locations_by_code, matrix, bundle, profile, card, service_minutes,
                 settings, summary, budget: Budget | None = None, seed: int = 0):
        from . import vrp_solver
        from .constraint_encoder import effective_weight_capacity
        from .route_weight_rule import route_weight_rule
        from .store_pairs import paired_codes, rules_of

        self.vs = vrp_solver
        self.effective_weight_capacity = effective_weight_capacity
        self.routes = routes
        self.depot = locations_by_code.get(depot_location.location_code, depot_location)
        self.locations = locations_by_code
        self.matrix = matrix
        self.bundle = bundle
        self.profile = profile
        self.settings = settings
        self.summary = summary
        self.budget = budget or first_look()
        # Seed 0 takes the proposals in the order of their expected saving; any other seed scrambles that order a little.
        self.rng = random.Random(seed) if seed else None
        self.noise = WIDE_ORDER_NOISE[(seed - 1) % len(WIDE_ORDER_NOISE)] if seed else 0.0
        self.cap_mult = 1.0 + max(0.0, settings["capacity_relaxation_pct"] or 0.0)
        self.rules = rules_of(bundle)
        self.paired = frozenset(paired_codes(self.rules))
        self.weight_rule = route_weight_rule(bundle)
        self.index = {code: i for i, code in enumerate(matrix.location_codes)}
        self.attempts = 0
        self.failed: set[tuple] = set()
        rule = profile.fill_split_rule
        self.max_pieces = rule.max_routes_per_store
        self.limits = Limits(
            depot=self.depot.location_code,
            minutes=self._minutes,
            drive_per_minute=card.drive_per_minute,
            stop_usd=service_minutes * card.non_drive_per_minute,
            weight_cap=self._weight_cap,
            min_cube=vrp_solver.SPLIT_MIN_CUBE,
            cut_unit=1.0 if rule.cut_any_size else PALLET_CUBE,
        )

    # -- what the planner is told ------------------------------------------------------------------

    def _minutes(self, a: str, b: str) -> float:
        return float(self.matrix.times_minutes[self.index[a]][self.index[b]])

    def _weight_cap(self, order: Sequence[str], base: float) -> float:
        """The most a route over these stops may carry, taking the better direction (the solve may turn it round)."""
        if self.weight_rule is None or not order:
            return base

        def state(code: str) -> str | None:
            return getattr(self.locations.get(code), "state", None) or None

        forward = self.weight_rule.cap(base, state(order[0]), order[-1])[0]
        backward = self.weight_rule.cap(base, state(order[-1]), order[0])[0]
        return max(forward, backward)

    def _load_of(self, position: int, route) -> Load | None:
        if route.consolidated_set or route.linehaul_partner_route_id or not route.stops:
            return None
        trailer = self.bundle.trailer(route.trailer_config)
        codes = [stop.location_code for stop in route.stops]
        if trailer is None or len(set(codes)) != len(codes) or any(code not in self.index for code in codes):
            return None
        demands = {demand["location_code"]: demand for demand in self.vs._routes_to_demands([route])}
        frozen_cap = trailer.frozen_only_max_stops
        return Load(
            key=position,
            order=codes,
            demands=demands,
            cube_cap=float(route.cube_capacity) * self.cap_mult,
            weight_base=self.effective_weight_capacity(self.bundle, trailer, list(route.states_traversed))
            * self.cap_mult,
            stop_caps=(
                trailer.max_stops,
                frozen_cap if frozen_cap and frozen_cap > trailer.max_stops else trailer.max_stops,
            ),
            temperature=route.temperature_group,
            cost=float(route.estimated_cost_usd),
            miles=float(route.total_miles),
        )

    # -- the run -------------------------------------------------------------------------------------

    def run(self) -> dict:
        budget = self.budget
        for group in sorted({route.temperature_group for route in self.routes}):
            while (
                self.summary["routes_removed"] < budget.max_drops and self.attempts < budget.max_attempts
                and self._round(group)
            ):
                pass
        self.finish()
        return self.summary

    def finish(self) -> None:
        """Write what the run spent and saved into the summary (also after a failure, for what it had done)."""
        self.summary["attempts"] = self.attempts
        self.summary["cost_saved"] = round(self.summary["cost_saved"], 2)
        self.summary["miles_saved"] = round(self.summary["miles_saved"], 2)

    def _round(self, group: str) -> bool:
        """One look at the group's routes: confirm the best proposal the solver accepts. True when one was kept."""
        loads = [
            load for position, route in enumerate(self.routes)
            if route.temperature_group == group and (load := self._load_of(position, route)) is not None
        ]
        if len(loads) < 2:
            return False
        budget = self.budget
        found = propose(
            loads, self.limits, max_pieces=self.max_pieces, immovable=self.paired,
            max_receivers=budget.max_receivers, max_touched=budget.max_touched,
            min_saving=budget.min_estimated_saving,
        )
        if self.rng is not None:
            found = reordered(found, self.rng, self.noise)
        for proposal in found[:budget.proposals_per_round]:
            signature = self._signature(proposal, loads)
            if signature in self.failed:
                continue
            if self.attempts >= budget.max_attempts:
                return False
            self.attempts += 1
            reason = self._confirm(proposal, group)
            if reason is None:
                return True
            self.failed.add(signature)
            rejected = self.summary["rejected"]
            rejected[reason] = rejected.get(reason, 0) + 1
        return False

    @staticmethod
    def _signature(proposal: Proposal, loads: Sequence[Load]) -> tuple:
        by_key = {load.key: load for load in loads}
        return (
            tuple(sorted(by_key[proposal.donor].order)),
            tuple(sorted(
                (tuple(by_key[p.receiver].order), p.piece["location_code"], round(float(p.piece["cube"]), 1))
                for p in proposal.placements
            )),
        )

    # -- confirming a proposal with the solver ---------------------------------------------------------

    def _plan_receiver(self, route, pieces: list[dict]):
        demands = {demand["location_code"]: demand for demand in self.vs._routes_to_demands([route])}
        extra: list[dict] = []
        for piece in pieces:
            held = demands.get(piece["location_code"])
            if held is not None:
                _join(held, piece)
            else:
                extra.append(dict(piece))
        built, findings, status = self.vs._solve_one_temp_group(
            route.temperature_group, self.depot, self.locations, [*demands.values(), *extra], self.matrix,
            self.bundle, 1, time_limit_ms=SOLVE_MS, solution_limit=SOLUTION_LIMIT, **self.settings,
        )
        if status != "OK" or findings or len(built) != 1:
            return None
        return built[0]

    def _violations(self, group: Sequence) -> Counter:
        from .route_validator import validate_routes

        return Counter(
            finding.code
            for finding in validate_routes(list(group), list(self.locations.values()), self.bundle, matrix=self.matrix)
            if finding.severity == "VIOLATION"
        )

    @staticmethod
    def _freight(group: Sequence) -> dict[str, tuple[float, float]]:
        totals: dict[str, list[float]] = {}
        for route in group:
            for stop in route.stops:
                for line in stop.orders:
                    entry = totals.setdefault(line.order_id, [0.0, 0.0])
                    entry[0] += line.weight_lbs
                    entry[1] += line.cube
        return {order_id: (values[0], values[1]) for order_id, values in totals.items()}

    def _lays_over(self, group: Sequence) -> int:
        from .route_validator import route_lays_over_after_delivery

        return sum(
            route_lays_over_after_delivery(route, self.bundle, self.locations, self.depot) for route in group
        )

    def _multi_temp(self, route) -> bool:
        """Whether the route carries Frozen with Fresh, which needs one of the DC's multi-temp trailers."""
        return self.vs.MULTI_TEMP_GROUPS <= self.vs._route_temperatures(route)

    def _more_multi_temp_than_allowed(self, before: Sequence, rebuilt: Sequence) -> bool:
        """Whether the change pushes the plan's multi-temp routes past the DC's trailers.

        The validator counts them across the whole plan, which the few routes a change rebuilds cannot show it, so
        the plan's count is worked out here. A change may raise the count up to the limit and no further, and a
        plan already over the limit does not get worse.
        """
        limit = getattr(self.bundle, "multi_temp_trailer_limit", None)
        if limit is None:
            return False
        now = sum(self._multi_temp(route) for route in self.routes)
        after = now - sum(self._multi_temp(route) for route in before) + sum(self._multi_temp(route) for route in rebuilt)
        return after > now and after > limit

    def _confirm(self, proposal: Proposal, group: str) -> str | None:
        """Plan the receiving routes with the solver and keep the change if every rule holds.

        Returns None when the change was kept, else the first rule it broke.
        """
        donor = self.routes[proposal.donor]
        receivers = [self.routes[key] for key in proposal.receivers]
        rebuilt = []
        for key, route in zip(proposal.receivers, receivers):
            built = self._plan_receiver(
                route, [p.piece for p in proposal.placements if p.receiver == key],
            )
            if built is None:
                return "solver"
            rebuilt.append(built)
        before = [donor, *receivers]
        if sum(route.estimated_cost_usd for route in rebuilt) >= sum(
            route.estimated_cost_usd for route in before
        ) - MIN_SAVING:
            return "cost"
        if sum(not stop.on_time for route in rebuilt for stop in route.stops) > sum(
            not stop.on_time for route in before for stop in route.stops
        ):
            return "late"
        was, now = self._freight(before), self._freight(rebuilt)
        if set(was) != set(now) or any(
            abs(was[order_id][0] - now[order_id][0]) > 1.0 or abs(was[order_id][1] - now[order_id][1]) > 0.5
            for order_id in was
        ):
            return "freight"
        if self._lays_over(rebuilt) > self._lays_over(before):
            return "layover"
        limit = self.profile.frozen_bulkhead_pallets
        if limit is not None:
            from .frozen_pallets import over_bulkhead_limit

            if sum(over_bulkhead_limit(route, limit) for route in rebuilt) > sum(
                over_bulkhead_limit(route, limit) for route in before
            ):
                return "bulkhead"
        if self._violations(rebuilt) - self._violations(before):
            return "violation"
        if self._more_multi_temp_than_allowed(before, rebuilt):
            return "multi_temp"
        if self.rules:
            from .store_pairs import break_keys

            members = {id(route) for route in before}
            rest = [route for route in self.routes if id(route) not in members]
            if break_keys([*rest, *rebuilt], self.rules) - break_keys(self.routes, self.rules):
                return "pair"
        self._apply(before, rebuilt, proposal, group)
        return None

    def _apply(self, before: list, rebuilt: list, proposal: Proposal, group: str) -> None:
        members = {id(route) for route in before}
        first = min(position for position, route in enumerate(self.routes) if id(route) in members)
        for number, route in enumerate(rebuilt, 1):
            route.route_id = f"TOPOFF-{self.summary['routes_removed'] + 1:02d}-{number}"
        self.routes[:] = [
            *self.routes[:first], *rebuilt, *(route for route in self.routes[first:] if id(route) not in members),
        ]
        saved = sum(route.estimated_cost_usd for route in before) - sum(route.estimated_cost_usd for route in rebuilt)
        self.summary["routes_removed"] += 1
        self.summary["cost_saved"] += saved
        self.summary["miles_saved"] += sum(route.total_miles for route in before) - sum(
            route.total_miles for route in rebuilt
        )
        self.summary["stores"].extend((code, group) for code in proposal.splits)
        log.info(
            "top-off: dropped a route, %d receiver(s) now carry its stores, %d store(s) split, $%.0f saved",
            len(rebuilt), len(proposal.splits), saved,
        )
