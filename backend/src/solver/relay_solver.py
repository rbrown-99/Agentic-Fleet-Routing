"""Relay / multi-leg routing — v1 decomposition solver (SLC lanes).

This is the first working cut of the relay routing the customer asked for
("are driver relays enabled?"). The core optimizer is still a single-cycle
DC -> stops -> DC VRP; this module takes an **already-solved** route and, when
it serves one of the two known SLC relay lanes, rewrites it into a true
multi-leg relay:

    Leg A (LINE-HAUL)  SLC driver:   DC ──► meet point ──► DC (backhaul/dunnage)
                       trailer exchange at the meet point
    Boise Driver B:   Sundries -> Bliss -> Sundries -> trailer 1 -> Sundries
                      -> trailer 2 -> Sundries (one cumulative driver clock)
    Butte Drivers B/C: exchange shuttle then one intact yard delivery load

Both lanes (Boise Valley via Bliss, ID; Montana via Flying J, Idaho Falls) and
the cost treatment (every loaded leg bills the fully-loaded CPM; $40 yard pay
at each originating yard/DC) come straight from
``agent/grounding/relays_and_satellite_yards.md`` (Fleet Operations, 2026-06-16/17).

What this v1 does NOT yet model (tracked as ``open_questions`` on every result
so it is never silently overclaimed):
  * Named-driver synchronization, break placement and weekly clocks. Modeled
    driving and drive-plus-service duty are checked against the shared limits.
  * The winter / seasonal travel-time factor (legs are priced at the matrix's
    travel time, no snow derate).
  * Driver-shift / meet-point synchronization timing (we assume a yard driver
    is available to meet; we do not schedule the two departures).
  * Actual per-day driver availability, source-list omissions and overlapping
    direct-doubles groups need explicit input rather than geographic guesses.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, time
from typing import Callable

from ..models import (
    CostBreakdown,
    CostLine,
    ConstraintBundle,
    Exception_,
    Location,
    OptimizationResult,
    RelayLeg,
    RelayNode,
    RelayPlan,
    RelayResult,
    Route,
)
from .constraint_encoder import (
    trailer_allowed_for_stop,
    trailer_lengths_ft,
)
from .cost_matrix import CostMatrix, build_cost_matrix, certify_route_edges
from .cost_model import Rates, effective_rates, route_cost_breakdown
from .hos import route_exceeds_solo_hos, route_hos_excess_minutes, solo_hos_limits
from .pup_drop import pup_drop_codes, pup_drop_route_ok


SERVICE_TIME_MIN = 30  # minutes per store delivery (matches vrp_solver)
DEFAULT_SOLO_CAP_HOURS = 11.0
RELAY_CERTIFY_MAX_PASSES = 3


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle miles — matrix-free, used only for lane classification."""
    R = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


# ── Lane definitions ────────────────────────────────────────────────────────
# Coordinates are the grounding-doc values (Fleet Operations 2026-06-16, flagged
# "approximate — confirm on the call"). Each lane has a meet point (trailer
# exchange) and a satellite yard (where the relay driver originates). Fleet Operations
# clarified 2026-09-21 that Butte loads stay intact with one delivery driver.
# Bliss and Idaho Falls are exchange points, never independent delivery bases.
@dataclass(frozen=True)
class RelayLane:
    name: str
    meet_code: str
    meet_name: str
    meet_lat: float
    meet_lon: float
    yard_code: str
    yard_name: str
    yard_lat: float
    yard_lon: float
    yard_short: str
    # Region predicate: a store belongs to this lane when its state is in
    # ``states`` AND (``max_lon`` is None OR the store is west of it). The
    # longitude gate separates the Boise Valley (~-116.2, west of Bliss) from
    # eastern-Idaho stores that are not Boise relays.
    states: tuple[str, ...]
    max_lon: float | None
    # Substrings used to resolve the real meet/yard row from the customer
    # reference workbook (which, as of 2026-06-23, already contains "Bliss
    # Relay", "Sundries", "ID Falls Relay Point" and "Butte Relay Point").
    meet_keywords: tuple[str, ...]
    yard_keywords: tuple[str, ...]
    break_sets_for_delivery: bool = False
    return_to_yard_before_delivery: bool = False


BOISE_VALLEY = RelayLane(
    name="Boise Valley relay (via Bliss, ID)",
    meet_code="MEET_BLISS",
    meet_name="Bliss, ID (meet point)",
    meet_lat=42.93,
    meet_lon=-114.95,
    yard_code="YARD_SUNDRIES",
    yard_name="Sundries yard, Meridian, ID",
    yard_lat=43.61,
    yard_lon=-116.39,
    yard_short="Sundries",
    states=("ID",),
    max_lon=-115.0,
    meet_keywords=("bliss",),
    yard_keywords=("sundries",),
    break_sets_for_delivery=True,
    return_to_yard_before_delivery=True,
)

MONTANA = RelayLane(
    name="Montana relay (via Flying J, Idaho Falls, ID)",
    meet_code="MEET_IDAHO_FALLS",
    meet_name="Flying J, Idaho Falls, ID (meet point)",
    meet_lat=43.49,
    meet_lon=-112.03,
    yard_code="YARD_BUTTE",
    yard_name="Butte, MT satellite yard",
    yard_lat=46.00,
    yard_lon=-112.53,
    yard_short="Butte",
    states=("MT",),
    max_lon=None,
    meet_keywords=("idaho falls", "id falls"),
    yard_keywords=("butte",),
)

LANES: tuple[RelayLane, ...] = (BOISE_VALLEY, MONTANA)


@dataclass(frozen=True)
class _ResolvedLane:
    """A lane whose meet/yard coordinates have been resolved against the
    customer reference workbook where a matching relay-point row exists, else
    falling back to the grounding-doc defaults baked into :class:`RelayLane`."""
    lane: RelayLane
    meet_lat: float
    meet_lon: float
    meet_display: str
    meet_source: str  # "reference" | "default"
    meet_matrix_code: str
    yard_lat: float
    yard_lon: float
    yard_display: str
    yard_source: str
    yard_matrix_code: str


def _find_relay_row(locations: list[Location], keywords: tuple[str, ...]) -> Location | None:
    """Best reference row for a meet point / yard matching any keyword.

    Excludes delivery stores (a store that merely sits in Idaho Falls is not the
    meet point) and prefers rows that read as dedicated relay/swap/yard
    infrastructure over a plain DC row. Returns None when nothing qualifies, so
    the caller falls back to the grounding-doc coordinates."""
    def hay(l: Location) -> str:
        return f"{l.location_code} {l.location_name}".lower()

    cands = [
        l for l in locations
        if l.location_type != "STORE" and any(k in hay(l) for k in keywords)
    ]
    if not cands:
        return None
    infra = [l for l in cands if any(w in hay(l) for w in ("relay", "swap", "yard", "meet"))]
    return (infra or cands)[0]


def _resolve_lane(lane: RelayLane, locations: list[Location]) -> tuple[_ResolvedLane, list[str]]:
    """Resolve a lane's meet/yard coordinates from the reference workbook.

    Returns the resolved lane plus the list of matched location codes (so the
    caller can report which workbook rows we used / which relay rows are left
    unexplained)."""
    matched: list[str] = []
    meet_row = _find_relay_row(locations, lane.meet_keywords)
    yard_row = _find_relay_row(locations, lane.yard_keywords)
    if meet_row is not None:
        matched.append(meet_row.location_code)
        meet = (meet_row.latitude, meet_row.longitude,
                f"{meet_row.location_name} ({meet_row.location_code})", "reference",
                meet_row.location_code)
    else:
        meet = (
            lane.meet_lat, lane.meet_lon, lane.meet_name, "default",
            lane.meet_code,
        )
    if yard_row is not None:
        matched.append(yard_row.location_code)
        yard = (yard_row.latitude, yard_row.longitude,
                f"{yard_row.location_name} ({yard_row.location_code})", "reference",
                yard_row.location_code)
    else:
        yard = (
            lane.yard_lat, lane.yard_lon, lane.yard_name, "default",
            lane.yard_code,
        )
    return _ResolvedLane(
        lane=lane,
        meet_lat=meet[0],
        meet_lon=meet[1],
        meet_display=meet[2],
        meet_source=meet[3],
        meet_matrix_code=meet[4],
        yard_lat=yard[0],
        yard_lon=yard[1],
        yard_display=yard[2],
        yard_source=yard[3],
        yard_matrix_code=yard[4],
    ), matched


def build_relay_fixed_matrix(
    locations: list[Location],
    *,
    strict: bool = False,
    depot_code: str | None = None,
) -> CostMatrix:
    """Build the exact synchronous matrix for DC and both lane handoffs."""
    locs_by_code = {location.location_code: location for location in locations}
    dcs = [location for location in locations if location.location_type == "DC"]
    if not dcs:
        raise ValueError("no DC location found")
    if depot_code is not None:
        dc = locs_by_code.get(depot_code)
        if dc is None:
            raise ValueError(f"depot_code {depot_code!r} not in locations")
    else:
        from .vrp_solver import select_primary_depot

        dc = select_primary_depot(locations) or dcs[0]

    resolved = {
        lane.name: _resolve_lane(lane, locations)[0]
        for lane in LANES
    }
    pseudo = [
        _pseudo_location(
            lane.meet_code,
            resolved[lane.name].meet_display,
            resolved[lane.name].meet_lat,
            resolved[lane.name].meet_lon,
            lane.states[0],
        )
        for lane in LANES
    ] + [
        _pseudo_location(
            lane.yard_code,
            resolved[lane.name].yard_display,
            resolved[lane.name].yard_lat,
            resolved[lane.name].yard_lon,
            lane.states[-1],
        )
        for lane in LANES
    ]
    return build_cost_matrix([dc, *pseudo], strict=strict)


def relay_transfer_location_codes(locations: list[Location]) -> set[str]:
    """Reference-workbook codes needed later for exact relay store legs."""
    codes: set[str] = set()
    for lane in LANES:
        resolved, _ = _resolve_lane(lane, locations)
        codes.add(resolved.meet_matrix_code)
        codes.add(resolved.yard_matrix_code)
    return codes


def _extra_relay_rows(locations: list[Location], matched: set[str]) -> list[str]:
    """Reference rows that look like relay / swap infrastructure but were not
    matched to one of the two known lanes (e.g. "Billings Relay Point",
    "ARMY SURPLUS SWAP") — surfaced as questions for the customer."""
    out: list[str] = []
    for l in locations:
        if l.location_code in matched:
            continue
        hay = f"{l.location_code} {l.location_name}".lower()
        if "relay" in hay or "swap" in hay:
            out.append(f"{l.location_name} ({l.location_code}, {l.state})")
    return sorted(set(out))


_ASSUMPTIONS = [
    "Meet-point and satellite-yard locations are resolved from the reference "
    "workbook where a matching relay-point row exists (Bliss Relay, Sundries, "
    "ID Falls Relay Point, Butte Relay Point); otherwise the grounding-doc "
    "coordinates are used.",
    "Doubles are preferred beyond ~120 mi one-way. On a set the lead trailer must weigh more than the "
    "pup, and a set is only worth running when it is filled and cuts total "
    "miles versus separate singles; the lowest total cost wins.",
    "Every modeled leg uses the session's selected cost card. Minute mode "
    "uses disjoint drive/non-drive minutes and one fixed amount per leg; "
    "legacy mode uses loaded CPM and its legacy charges. No additional fixed "
    "charge per trailer or Butte split/reconnect charge is assumed.",
    "Modeled driving and drive-plus-service duty are checked separately against "
    "the configured limits. Each driver who meets at Bliss or Idaho Falls also "
    "spends a standard 30-minute trailer exchange there, charged as non-driving "
    "time. Actual driver clocks and dispatch "
    "synchronization still need confirmation. Butte loads remain one delivery "
    "group, even if that group fails HOS and needs a replan.",
    "Bliss and Idaho Falls are exchanges only. Boise uses two drivers, with "
    "both trailer delivery tours performed sequentially by its Sundries driver. "
    "Butte uses three drivers: SLC line-haul, Butte exchange shuttle and one "
    "intact Butte delivery load.",
    "Active customer Store Groups assignments take precedence over geography. "
    "Only explicitly eligible stores may use a listed relay; unsupported and "
    "uncovered loads must satisfy direct-SLC operating checks.",
]

_OPEN_QUESTIONS = [
    "Confirm any omissions or exceptions in Store Groups, including unlisted "
    "destinations and how overlapping direct-doubles groups should be prioritized.",
    "Provide trailer-level allocation when a Boise delivery stop cannot fit one "
    "component trailer; no freight redistribution is inferred from an aggregate load.",
    "Provide the HOS rules to honor per leg (drive vs on-duty, 14h, breaks, "
    "the 70-hour clock) so the handoff point is exact, not a drive-time proxy.",
    "Provide the winter / seasonal travel-time factor by region (how much "
    "closer the handoff moves in poor conditions).",
    "Confirm satellite-yard driver availability and the departure offsets that "
    "synchronize the meet; the 30-minute exchange itself is confirmed.",
]


def _pseudo_location(code: str, name: str, lat: float, lon: float, state: str) -> Location:
    """Synthesize a Location for a meet point / yard so it can ride in the
    cost matrix alongside the DC and stores. These are transfer nodes, not
    delivery stores; type BACKHAUL keeps them out of demand aggregation."""
    return Location(
        location_code=code,
        location_name=name,
        location_type="BACKHAUL",
        address=name,
        city=name,
        state=state,
        zip="00000",
        latitude=lat,
        longitude=lon,
        delivery_window_open=time(0, 0),
        delivery_window_close=time(23, 59),
        delivery_days=["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"],
        dock_doors=0,
        max_trailer_length_ft=110,
    )


def _node(loc_or_stop, role: str) -> RelayNode:
    return RelayNode(
        code=loc_or_stop.location_code,
        name=getattr(loc_or_stop, "location_name", loc_or_stop.location_code),
        role=role,  # type: ignore[arg-type]
        latitude=loc_or_stop.latitude,
        longitude=loc_or_stop.longitude,
    )


def _lane_for_store(loc: Location) -> RelayLane | None:
    assignment = getattr(loc, "relay_lane_assignment", None)
    if assignment is not None:
        return next((lane for lane in LANES if _lane_short(lane) == assignment), None)
    district = (loc.district_handle or "").strip().upper()
    if district in {"SLMONTANA", "SLHIGHLINE"}:
        return next(lane for lane in LANES if lane.yard_short == "Butte")
    if district == "SLBOISE":
        return next(lane for lane in LANES if lane.yard_short == "Sundries")
    for lane in LANES:
        if loc.state not in lane.states:
            continue
        if lane.max_lon is not None and loc.longitude > lane.max_lon:
            continue
        return lane
    return None


def _decompose_route(
    route,
    rlane: _ResolvedLane,
    dc: Location,
    locations: dict[str, Location],
    miles: Callable[[str, str], float],
    times: Callable[[str, str], float],
    bundle: ConstraintBundle,
    rates: Rates,
    cap_hours: float,
    unsplittable: frozenset[str] = frozenset(),
) -> RelayPlan:
    from .relay_driver_cycles import build_driver_cycle_plan

    return build_driver_cycle_plan(
        route, rlane, dc, locations, miles, times, bundle, rates, cap_hours,
        unsplittable=unsplittable,
    )


def _relay_retail_access_checks(
    plan: RelayPlan,
    bundle: ConstraintBundle,
    locations: dict[str, Location],
) -> list[tuple[RelayLeg, tuple[str, str], float]]:
    checks: list[tuple[RelayLeg, tuple[str, str], float]] = []
    for leg in plan.legs:
        tours = getattr(leg, "delivery_tours", [])
        if len(tours) == 1 and getattr(leg, "path", None):
            # One tour: the leg's path shows where a set of 40s goes back
            # through the yard between Montana corridors (Acme
            # 2026-10-05), so each store's approach is checked from where it
            # is driven, not from the store before it.
            deliveries = [(tours[0].trailer_config, tours[0].stops, [node.code for node in leg.path])]
        elif tours:
            deliveries = [
                (tour.trailer_config,
                 [stop for stop in tour.stops if stop.location_code not in tour.en_route_codes],
                 [plan.satellite_yard.code,
                  *(stop.location_code for stop in tour.stops
                    if stop.location_code not in tour.en_route_codes),
                  plan.satellite_yard.code])
                for tour in tours
            ]
        else:
            deliveries = [
                (leg.trailer_config, leg.stops, [
                    leg.origin.code, *(node.code for node in leg.via),
                    *(stop.location_code for stop in leg.stops), leg.destination.code,
                ])
            ]
        for config, stops, codes in deliveries:
            if not trailer_lengths_ft(config)[1]:
                continue
            stores = {stop.location_code for stop in stops}
            for origin, destination in zip(codes, codes[1:]):
                if origin == destination or destination not in stores:
                    continue
                location = locations[destination]
                rules = [
                    rule for rule in bundle.road_restrictions
                    if rule.state == location.state
                    and rule.applies_to(config)
                    and rule.restriction_type == "INTERSTATE_ONLY"
                ]
                if not rules:
                    continue
                cap = min(
                    (rule.max_off_interstate_miles for rule in rules
                     if rule.max_off_interstate_miles is not None),
                    default=2.0,
                )
                if not math.isfinite(cap) or cap < 0:
                    raise ValueError("Relay retail-access limit must be finite and nonnegative")
                checks.append((leg, (origin, destination), cap))
    return checks


def build_relay_plans(
    result: OptimizationResult,
    locations: list[Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
    only_route_ids: list[str] | None = None,
    force: bool = False,
    solo_cap_hours: float | None = None,
    strict: bool = False,
    depot_code: str | None = None,
    base_matrix: CostMatrix | None = None,
    relay_fixed_matrix: CostMatrix | None = None,
) -> RelayResult:
    """Build relay plans for every solved route that serves an SLC relay lane.

    Parameters
    ----------
    result, locations, bundle:
        An already-solved optimization result + its inputs (from the session).
    only_route_ids:
        Restrict to these route IDs (exact or ``R<NN>`` prefix). When given,
        these routes relay even if they would fit one driver (``force`` implied).
    force:
        Relay every lane-eligible route regardless of whether it busts HOS.
    solo_cap_hours:
        The single-driver cap used both to trigger a relay and to bound each
        leg. Defaults to ``max_driver_hours`` from the workbook (11h).
    strict:
        Forwarded to the cost-matrix builder (require Azure Maps truck miles).
    depot_code:
        Explicit origin DC code. Defaults to the first DC-typed location — but
        the SLC reference also types its relay points as DC, so a caller that
        knows the real origin should pass it (matches the solve's depot).
    """
    locs_by_code = {l.location_code: l for l in locations}
    dcs = [l for l in locations if l.location_type == "DC"]
    if not dcs:
        raise ValueError("no DC location found")
    if depot_code is not None:
        dc = locs_by_code.get(depot_code)
        if dc is None:
            raise ValueError(f"depot_code {depot_code!r} not in locations")
    else:
        # Robust pick (the SLC reference types relay points / yards as DC, so a
        # naive dcs[0] lands on Billings and the line-haul reads ~979 mi instead
        # of ~488). Matches the depot the solve used.
        from .vrp_solver import select_primary_depot
        dc = select_primary_depot(locations) or dcs[0]
    cap_hours = solo_cap_hours if solo_cap_hours is not None else bundle.cost("max_driver_hours", DEFAULT_SOLO_CAP_HOURS)
    rates = effective_rates(bundle, plan_date)
    from .trailer_loading import stores_split_across_routes
    split_elsewhere = stores_split_across_routes(result.routes)

    # Resolve each lane's meet/yard against the reference workbook (the SLC
    # reference already carries "Bliss Relay", "Sundries", "ID Falls Relay
    # Point", "Butte Relay Point"). Falls back to grounding-doc coords.
    resolved: dict[str, _ResolvedLane] = {}
    matched_codes: set[str] = set()
    for lane in LANES:
        rlane, matched = _resolve_lane(lane, locations)
        resolved[lane.name] = rlane
        matched_codes.update(matched)
    extra_relay_rows = _extra_relay_rows(locations, matched_codes)

    # Resolve only_route_ids (accept the "R04" prefix shorthand like mark_paired).
    import re as _re
    known = {r.route_id for r in result.routes}
    wanted: set[str] | None = None
    if only_route_ids:
        wanted = set()
        for rid in only_route_ids:
            if rid in known:
                wanted.add(rid)
                continue
            m = _re.match(r"^R\d+", rid, _re.IGNORECASE)
            if m:
                pref = m.group(0).upper() + "-"
                wanted.update(k for k in known if k.upper().startswith(pref))

    routes_to_consider = [
        r for r in result.routes if wanted is None or r.route_id in wanted
    ]
    pseudo = [
        _pseudo_location(l.meet_code, resolved[l.name].meet_display,
                         resolved[l.name].meet_lat, resolved[l.name].meet_lon, l.states[0])
        for l in LANES
    ] + [
        _pseudo_location(l.yard_code, resolved[l.name].yard_display,
                         resolved[l.name].yard_lat, resolved[l.name].yard_lon, l.states[-1])
        for l in LANES
    ]
    pseudo_by_code = {location.location_code: location for location in pseudo}
    resolved_codes = {
        resolved[lane.name].lane.meet_code: resolved[lane.name].meet_matrix_code
        for lane in LANES
    } | {
        resolved[lane.name].lane.yard_code: resolved[lane.name].yard_matrix_code
        for lane in LANES
    }

    # The DC<->meet line-haul and yard<->meet deadhead are the fixed per-lane
    # reference distances a dispatcher verifies against their TMS (Fleet Operations checked
    # "488 from the DC to Bliss"). Compute them from a tiny DC+meet+yard matrix
    # that stays under the Azure Maps sync cell cap, so they're exact truck
    # miles even when the big stores matrix is large enough to chunk (the
    # async/chunked path can disagree with sync on a handful of cells).
    fixed_locations = [dc] + pseudo
    base_codes = set(base_matrix.location_codes) if base_matrix is not None else set()
    fixed_matrix: CostMatrix = relay_fixed_matrix or build_cost_matrix(
        fixed_locations,
        strict=strict,
    )
    fixed_codes = (
        {dc.location_code}
        | {l.meet_code for l in LANES}
        | {l.yard_code for l in LANES}
    )

    considered: list[str] = []
    candidates: list[tuple[Route, RelayLane]] = []
    for r in routes_to_consider:
        considered.append(r.route_id)
        explicitly_requested = wanted is not None and r.route_id in wanted
        busts_hos = route_exceeds_solo_hos(r, bundle, cap_hours)
        if not (force or explicitly_requested or busts_hos):
            continue
        lane = next(
            (
                item for item in LANES
                if _lane_short(item) == getattr(r, "relay_lane", None)
            ),
            None,
        ) or route_relay_lane(r, locs_by_code, dc)
        if lane is not None:
            candidates.append((r, lane))

    def build_route_matrix(route: Route, lane: RelayLane) -> CostMatrix:
        store_locations: list[Location] = []
        seen: set[str] = set()
        for stop in route.stops:
            if stop.location_code in locs_by_code and stop.location_code not in seen:
                seen.add(stop.location_code)
                store_locations.append(locs_by_code[stop.location_code])
        fixed_nodes = [
            dc,
            pseudo_by_code[lane.meet_code],
            pseudo_by_code[lane.yard_code],
        ]
        resolved_lane = resolved[lane.name]
        required_base_codes = {
            dc.location_code,
            resolved_lane.meet_matrix_code,
            resolved_lane.yard_matrix_code,
            *(location.location_code for location in store_locations),
        }
        if base_matrix is not None and required_base_codes <= base_codes:
            return base_matrix
        all_locations = [*fixed_nodes, *store_locations]
        if len(all_locations) <= 10 or len(store_locations) > 9:
            return build_cost_matrix(all_locations, strict=strict)

        # Azure Maps' synchronous matrix limit is 100 cells. A route with
        # eight or nine stores would cross it only because DC, meet, and yard
        # are all included. Build three fixed-node stars instead, then merge
        # them; every request stays synchronous and store-to-store values come
        # from the DC star.
        stars = [
            build_cost_matrix([fixed, *store_locations], strict=strict)
            for fixed in fixed_nodes
        ]
        codes = [location.location_code for location in all_locations]
        size = len(codes)
        distances = [[0.0] * size for _ in range(size)]
        durations = [[0.0] * size for _ in range(size)]

        for origin_index, origin in enumerate(fixed_nodes):
            for destination_index, destination in enumerate(fixed_nodes):
                if origin_index == destination_index:
                    continue
                fixed_origin = fixed_matrix.index_of(
                    origin.location_code
                )
                fixed_destination = fixed_matrix.index_of(
                    destination.location_code
                )
                distances[origin_index][destination_index] = (
                    fixed_matrix.distances_miles[fixed_origin][fixed_destination]
                )
                durations[origin_index][destination_index] = (
                    fixed_matrix.times_minutes[fixed_origin][fixed_destination]
                )

        store_star = stars[0]
        for origin_index, origin in enumerate(store_locations):
            for destination_index, destination in enumerate(store_locations):
                if origin_index == destination_index:
                    continue
                merged_origin = 3 + origin_index
                merged_destination = 3 + destination_index
                star_origin = store_star.index_of(origin.location_code)
                star_destination = store_star.index_of(destination.location_code)
                distances[merged_origin][merged_destination] = (
                    store_star.distances_miles[star_origin][star_destination]
                )
                durations[merged_origin][merged_destination] = (
                    store_star.times_minutes[star_origin][star_destination]
                )

        for fixed_index, star in enumerate(stars):
            for store_index, store in enumerate(store_locations):
                merged_store = 3 + store_index
                star_fixed = star.index_of(fixed_nodes[fixed_index].location_code)
                star_store = star.index_of(store.location_code)
                distances[fixed_index][merged_store] = (
                    star.distances_miles[star_fixed][star_store]
                )
                durations[fixed_index][merged_store] = (
                    star.times_minutes[star_fixed][star_store]
                )
                distances[merged_store][fixed_index] = (
                    star.distances_miles[star_store][star_fixed]
                )
                durations[merged_store][fixed_index] = (
                    star.times_minutes[star_store][star_fixed]
                )

        return CostMatrix(
            location_codes=codes,
            distances_miles=distances,
            times_minutes=durations,
            used_azure_maps=all(star.used_azure_maps for star in stars),
            traffic_mode=stars[0].traffic_mode,
            fallback_reason=next(
                (star.fallback_reason for star in stars if star.fallback_reason),
                None,
            ),
            cached=all(star.cached for star in stars),
        )

    route_matrices: dict[str, CostMatrix] = {}
    if candidates:
        from concurrent.futures import ThreadPoolExecutor

        def build_one(candidate: tuple[Route, RelayLane]) -> tuple[str, CostMatrix]:
            route, lane = candidate
            return route.route_id, build_route_matrix(route, lane)

        with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as executor:
            route_matrices.update(executor.map(build_one, candidates))

    def route_matrix(route_id: str, a: str, b: str) -> CostMatrix:
        return fixed_matrix if (a in fixed_codes and b in fixed_codes) else route_matrices[route_id]

    def matrix_code(selected: CostMatrix, code: str) -> str:
        if base_matrix is not None and selected is base_matrix:
            return resolved_codes.get(code, code)
        return code

    def decompose(route: Route, lane: RelayLane) -> RelayPlan:
        def miles(a: str, b: str) -> float:
            if a == b:
                return 0.0
            selected = route_matrix(route.route_id, a, b)
            origin = matrix_code(selected, a)
            destination = matrix_code(selected, b)
            return selected.distances_miles[selected.index_of(origin)][selected.index_of(destination)]

        def times(a: str, b: str) -> float:
            if a == b:
                return 0.0
            selected = route_matrix(route.route_id, a, b)
            origin = matrix_code(selected, a)
            destination = matrix_code(selected, b)
            return selected.times_minutes[selected.index_of(origin)][selected.index_of(destination)]

        return _decompose_route(
            route, resolved[lane.name], dc, locs_by_code, miles, times,
            bundle, rates, cap_hours,
            # A store already split across routes is not split again (the
            # customer's split-once rule).
            unsplittable=frozenset(
                code for code, temperature in split_elsewhere
                if temperature == route.temperature_group
            ),
        )

    access_locations = {**locs_by_code, **pseudo_by_code}
    for _ in range(RELAY_CERTIFY_MAX_PASSES):
        plans = [decompose(route, lane) for route, lane in candidates]
        by_matrix: dict[int, tuple[CostMatrix, set[tuple[str, str]]]] = {}
        for plan in plans:
            for _, pair, _ in _relay_retail_access_checks(plan, bundle, locs_by_code):
                selected = route_matrix(plan.source_route_id, *pair)
                mapped = (matrix_code(selected, pair[0]), matrix_code(selected, pair[1]))
                if mapped in selected.edge_certifications:
                    continue
                entry = by_matrix.setdefault(id(selected), (selected, set()))
                entry[1].add(mapped)
        certified = sum(
            certify_route_edges(selected, access_locations, pairs)
            for selected, pairs in by_matrix.values()
        )
        if not certified:
            break

    # Certificates can change shared matrix values and therefore earlier plans.
    plans = [decompose(route, lane) for route, lane in candidates]
    for plan in plans:
        for leg, pair, cap in _relay_retail_access_checks(plan, bundle, locs_by_code):
            selected = route_matrix(plan.source_route_id, *pair)
            mapped = (matrix_code(selected, pair[0]), matrix_code(selected, pair[1]))
            evidence = selected.edge_certifications.get(mapped)
            access_miles = evidence.off_motorway_end_miles if evidence is not None else None
            if access_miles is None or access_miles > cap + 0.05:
                leg.equipment_legal = False
                detail = (
                    "uncertified" if access_miles is None
                    else f"{access_miles:.1f} miles off motorway exceeds {cap:.1f}"
                )
                note = f"{leg.driver_label} retail access {pair[0]} -> {pair[1]} is {detail}."
                if note not in plan.notes:
                    plan.notes.append(note)
        plan.fits_equipment = plan.fits_equipment and all(leg.equipment_legal for leg in plan.legs)

    eligible = [route.route_id for route, _ in candidates]
    matrices = [fixed_matrix, *route_matrices.values()]
    used_azure_maps = all(matrix.used_azure_maps for matrix in matrices)

    # Per-result open questions: start from the static list, then add a live
    # question about any relay/swap rows in the workbook we did not place on a
    # lane (e.g. "Billings Relay Point", "ARMY SURPLUS SWAP").
    open_questions = list(_OPEN_QUESTIONS)
    if extra_relay_rows:
        open_questions.append(
            "Your reference workbook also contains relay/swap points we did NOT "
            "map to a lane: " + "; ".join(extra_relay_rows) + ". Which lanes do "
            "they serve (a third lane, an alternate meet point, or a swap)?"
        )

    # Note which lanes got their coordinates from the workbook vs the defaults.
    resolution_note = "; ".join(
        f"{rl.lane.name.split(' relay')[0]}: meet={rl.meet_source}, yard={rl.yard_source}"
        for rl in resolved.values()
    )
    assumptions = list(_ASSUMPTIONS)
    assumptions.append(f"Coordinate source by lane - {resolution_note}.")

    return RelayResult(
        plans=plans,
        considered_route_ids=considered,
        eligible_route_ids=eligible,
        solo_cap_hours=cap_hours,
        distance_source=(
            "Azure Maps truck profile" if used_azure_maps else "Haversine fallback"
        ),
        assumptions=assumptions,
        open_questions=open_questions,
    )


_RELAY_EXECUTION_CODES = {
    "RELAY_LEGS_HOS_EXCEEDED",
    "RELAY_DELIVERY_EQUIPMENT_UNAVAILABLE",
    "RELAY_DELIVERY_WINDOW_EXCEEDED",
}


def _refresh_result_totals(result: OptimizationResult) -> None:
    result.total_miles = round(sum(route.total_miles for route in result.routes), 2)
    result.total_cost_usd = round(
        sum(route.estimated_cost_usd for route in result.routes), 2
    )
    result.savings_usd = round(
        result.naive_baseline.total_cost_usd - result.total_cost_usd, 2
    )
    result.savings_percent = round(
        (result.savings_usd / result.naive_baseline.total_cost_usd * 100.0)
        if result.naive_baseline.total_cost_usd > 0 else 0.0,
        2,
    )


def clear_relay_artifacts(
    result: OptimizationResult,
    *,
    route_ids: set[str] | None = None,
) -> None:
    """Restore pre-relay route metrics and clear generated execution state.

    Safe to call repeatedly. ``route_ids=None`` clears every materialized
    route; a set clears only those routes whose staffing coverage changed.
    """
    for route in result.routes:
        if route_ids is not None and route.route_id not in route_ids:
            continue
        if route.pre_relay_miles is not None:
            route.total_miles = route.pre_relay_miles
        if route.pre_relay_cost_usd is not None:
            route.estimated_cost_usd = route.pre_relay_cost_usd
        if route.pre_relay_cost_breakdown is not None:
            route.cost_breakdown = route.pre_relay_cost_breakdown
        pre_relay_stops = getattr(route, "pre_relay_stops", None)
        if pre_relay_stops is not None:
            route.stops = pre_relay_stops
            route.on_time = all(stop.on_time for stop in route.stops)
        route.pre_relay_stops = None
        route.relay_artifacts_ready = False
        route.relay_driver_count = None
        route.relay_max_leg_drive_hours = None
        route.relay_distance_source = None
        route.relay_block_code = None
        route.relay_block_message = None
        route.pre_relay_miles = None
        route.pre_relay_cost_usd = None
        route.pre_relay_cost_breakdown = None
    result.exceptions = [
        finding for finding in result.exceptions
        if finding.code not in _RELAY_EXECUTION_CODES
        or (route_ids is not None and finding.route_id not in route_ids)
    ]
    _refresh_result_totals(result)


def reconcile_relay_artifacts(result: OptimizationResult) -> None:
    """Drop artifacts only when a route is no longer explicitly relayed."""
    stale = {
        route.route_id
        for route in result.routes
        if (route.relay_artifacts_ready or getattr(route, "pre_relay_stops", None) is not None)
        and not (route.relay_applied and not route.relay_capacity_assumed)
    }
    if stale:
        clear_relay_artifacts(result, route_ids=stale)


def _show_butte_delivery_order(route: Route, plan: RelayPlan) -> None:
    """A Butte load stays intact, so its stops show the order and times Driver C
    delivers them from the yard. The order from the DC
    is kept in ``pre_relay_stops`` and restored when relays are cleared."""
    delivery = next((leg for leg in plan.legs if leg.role == "RELAY_DELIVERY"), None)
    if delivery is None or sorted(stop.location_code for stop in delivery.stops) != sorted(
        stop.location_code for stop in route.stops
    ):
        return
    route.pre_relay_stops = [stop.model_copy(deep=True) for stop in route.stops]
    route.stops = [stop.model_copy(deep=True) for stop in delivery.stops]
    route.on_time = all(stop.on_time for stop in route.stops)


def materialize_relay_plans(
    result: OptimizationResult,
    relay: RelayResult,
) -> None:
    """Attach honest relay totals to explicitly staffed routes.

    The detailed plans remain in the session-level ``RelayResult`` for export.
    This function is idempotent: it restores every prior relay adjustment
    before applying the fresh plans, preventing cost/mileage drift.
    """
    clear_relay_artifacts(result)
    plans_by_route = {plan.source_route_id: plan for plan in relay.plans}
    for route in result.routes:
        if not route.relay_applied or route.relay_capacity_assumed:
            continue
        plan = plans_by_route.get(route.route_id)
        if plan is None:
            continue
        route.relay_driver_count = plan.n_drivers
        route.relay_max_leg_drive_hours = plan.max_leg_drive_hours
        route.relay_distance_source = relay.distance_source
        if not plan.fits_hos:
            over_legs = [leg for leg in plan.legs if not leg.within_hos]
            def excess(leg: RelayLeg) -> float:
                driving = leg.drive_minutes if leg.drive_minutes is not None else leg.drive_hours * 60.0
                return max(
                    0.0, driving - relay.solo_cap_hours * 60.0,
                    leg.minutes - plan.on_duty_cap_hours * 60.0,
                )
            worst = max(over_legs, key=excess)
            over_minutes = excess(worst)
            stores = ", ".join(stop.location_code for stop in worst.stops) or "none"
            # Operating policy: a Butte turn that cannot get back
            # the same day means the load grouped stores that are not viable.
            butte_lane = any(
                lane.name == plan.lane_name and lane.yard_short == "Butte"
                for lane in LANES
            )
            remedy = (
                "Fleet operating policy"
                "store can be delivered from Butte and back in one shift with proper "
                "sequencing, so regroup these stores with other Montana loads before "
                "release"
                if butte_lane else
                "Move those stores to another route or configure an approved "
                "downstream Highline/Glendive handoff"
            )
            message = (
                f"{route.route_id} cannot be released through "
                f"{plan.satellite_yard.name}: {worst.driver_label} is "
                f"{worst.drive_hours:.1f}h driving / {worst.minutes / 60.0:.1f}h duty, "
                f"{over_minutes:.0f} min over the "
                f"{relay.solo_cap_hours:.1f}h driving / {plan.on_duty_cap_hours:.1f}h duty "
                f"limits while serving {stores}. "
                f"{remedy}; adding another turn at "
                f"{plan.satellite_yard.name} alone does not shorten this leg."
            )
            route.relay_block_code = "RELAY_LEGS_HOS_EXCEEDED"
            route.relay_block_message = message
            result.exceptions.append(Exception_(
                severity="VIOLATION",
                code="RELAY_LEGS_HOS_EXCEEDED",
                route_id=route.route_id,
                message=message,
            ))
            continue
        if not plan.fits_equipment:
            bad_legs = [leg for leg in plan.legs if not leg.equipment_legal]
            stores = sorted({
                stop.location_code for leg in bad_legs for stop in leg.stops
            })
            message = (
                f"{route.route_id} has no legal capacity-fitting delivery configuration "
                f"for {', '.join(stores) or 'the delivery turn'} at "
                f"{plan.satellite_yard.name}. Replan with legal equipment; "
                "do not assume a Butte trailer split to bypass restrictions."
            )
            access_notes = [note for note in plan.notes if "retail access" in note]
            if access_notes:
                message += " " + " ".join(access_notes[:3])
            route.relay_block_code = "RELAY_DELIVERY_EQUIPMENT_UNAVAILABLE"
            route.relay_block_message = message
            result.exceptions.append(Exception_(
                severity="VIOLATION",
                code="RELAY_DELIVERY_EQUIPMENT_UNAVAILABLE",
                route_id=route.route_id,
                message=message,
            ))
            # The Butte turn itself fits hours and windows, so the stops still
            # read in the Butte driver's order.
            if plan.fits_windows and any(
                lane.name == plan.lane_name and lane.yard_short == "Butte" for lane in LANES
            ):
                _show_butte_delivery_order(route, plan)
            continue
        if not plan.fits_windows:
            message = (
                f"{route.route_id} misses a delivery window on its modeled "
                "exchange/yard path. Replan or provide approved operating times "
                "before releasing driver artifacts."
            )
            route.relay_block_code = "RELAY_DELIVERY_WINDOW_EXCEEDED"
            route.relay_block_message = message
            result.exceptions.append(Exception_(
                severity="VIOLATION", code=route.relay_block_code,
                route_id=route.route_id, message=message,
            ))
            continue
        route.pre_relay_miles = route.total_miles
        route.pre_relay_cost_usd = route.estimated_cost_usd
        route.pre_relay_cost_breakdown = route.cost_breakdown.model_copy(deep=True) \
            if route.cost_breakdown is not None else None
        _show_butte_delivery_order(route, plan)
        route.total_miles = plan.total_miles
        route.estimated_cost_usd = plan.total_cost_usd
        cost_lines = []
        for leg in plan.legs:
            if getattr(leg, "cost_breakdown", None) is not None:
                cost_lines.extend(
                    CostLine(label=f"{leg.driver_label}: {line.label}",
                             detail=line.detail, amount=line.amount)
                    for line in leg.cost_breakdown.lines
                )
            else:
                cost_lines.append(CostLine(
                    label=f"{leg.driver_label} · {leg.role.replace('_', ' ').title()}",
                    detail=(
                        f"{leg.origin.name} to {leg.destination.name} · "
                        f"{leg.miles:.1f} mi · {leg.drive_hours:.1f}h drive"
                    ),
                    amount=leg.est_cost_usd,
                ))
        route.cost_breakdown = CostBreakdown(
            lines=cost_lines,
            total=plan.total_cost_usd,
            vs_singles_usd=plan.original_cost_usd,
            saved_vs_singles_usd=round(
                plan.original_cost_usd - plan.total_cost_usd, 2
            ),
        )
        route.relay_artifacts_ready = True
        result.exceptions = [
            finding for finding in result.exceptions
            if not (
                finding.route_id == route.route_id
                and finding.code == "STORE_TRAILER_LENGTH"
            )
        ]
    _refresh_result_totals(result)


def build_and_materialize_explicit_relays(
    result: OptimizationResult,
    locations: list[Location],
    bundle: ConstraintBundle,
    *,
    strict: bool = False,
    plan_date: date | None = None,
    base_matrix: CostMatrix | None = None,
    relay_fixed_matrix: CostMatrix | None = None,
) -> RelayResult | None:
    """Generate legs for every explicitly staffed relay and update totals."""
    explicit_ids = [
        route.route_id
        for route in result.routes
        if route.relay_applied and not route.relay_capacity_assumed
    ]
    from .trailer_loading import apply_trailer_load_plans
    if not explicit_ids:
        clear_relay_artifacts(result)
        apply_trailer_load_plans(result, bundle)
        return None

    # Decompose from the original single-driver metrics even when this is a
    # repeated materialization after a profile-only staffing edit.
    base_result = result.model_copy(deep=True)
    clear_relay_artifacts(base_result)
    relay = build_relay_plans(
        base_result,
        locations,
        bundle,
        plan_date=plan_date,
        only_route_ids=explicit_ids,
        strict=strict,
        base_matrix=base_matrix,
        relay_fixed_matrix=relay_fixed_matrix,
    )
    materialize_relay_plans(result, relay)
    # Operating policy: a Sundries relay's trailers carry what
    # its two delivery tours deliver.
    apply_trailer_load_plans(result, bundle, relay)
    return relay


# ── HOS-driven relay assignment (folded into the base plan) ─────────────────
# Fleet Operations 2026-07-08: on the 6/24 file 19 of 25 routes exceeded a single
# driver's HOS. "A layover is not a feasible outcome as it will almost
# certainly result in a late delivery to retail. If going to Boise Valley or MT
# equal to or North of Butte, a relay should be used to eliminate the layover
# and still meet on-time requirements." He also asked to enter the available
# relay turns available in Boise and Butte per session (Daily Staffing).
#
# This pass is LIGHT and matrix-free: it flags every HOS-busting lane route as
# ``relay_recommended`` and, until actual staffing is entered, assumes every
# eligible turn can be covered. An explicit relay-turn map becomes the hard
# capacity and covers the worst HOS routes first per lane. One driver may
# contribute multiple turns when each run fits that driver's remaining HOS.
# It does NOT rebuild route geometry — the leg-by-leg decomposition stays in
# ``build_relay_plans`` / the Driver relays panel. Consolidated doubles sets are
# skipped (they already run a line-haul to a break yard, not a solo route).

def _lane_short(lane: RelayLane) -> str:
    """Short lane label used as the relay-driver bucket key + UI text."""
    return lane.name.split(" relay")[0].strip()


def route_relay_lane(
    route,
    locs_by_code: dict[str, Location],
    depot: Location | None,
) -> RelayLane | None:
    """Relay lane for a route, by its farthest-from-depot stop (haversine, no
    cost matrix). Returns None when no stop sits in a relay region."""
    assigned = [
        locs_by_code[stop.location_code] for stop in route.stops
        if stop.location_code in locs_by_code
    ]
    if any(getattr(loc, "relay_lane_assignment", None) is not None for loc in assigned):
        if len(assigned) != len(route.stops):
            return None
        lanes = {_lane_for_store(loc) for loc in assigned}
        return lanes.pop() if len(lanes) == 1 and None not in lanes else None
    farthest_loc: Location | None = None
    farthest_d = -1.0
    for s in route.stops:
        loc = locs_by_code.get(s.location_code)
        if loc is None:
            continue
        if depot is not None:
            d = _haversine(depot.latitude, depot.longitude, loc.latitude, loc.longitude)
        else:
            d = abs(loc.longitude)
        if d > farthest_d:
            farthest_d = d
            farthest_loc = loc
    if farthest_loc is None:
        return None
    return _lane_for_store(farthest_loc)


def _relay_turn_limits(relay_drivers: dict, lane_labels: list[str]) -> dict[str, int]:
    """Explicit turns per lane; the legacy yard key ("Sundries") still counts."""
    limits: dict[str, int] = {}
    for lbl, lane in zip(lane_labels, LANES):
        value = relay_drivers.get(lbl)
        if value is None:
            value = relay_drivers.get(lane.yard_short)
        try:
            limits[lbl] = max(0, int(value or 0))
        except (TypeError, ValueError):
            limits[lbl] = 0
    return limits


def _lane_sets_without_area_driver(
    routes, route_lanes: dict[int, RelayLane], locs_by_code: dict[str, Location],
    bundle, plan_day: str | None,
) -> list:
    """Lane sets that no area-qualified direct-doubles driver can take.

    Without a relay turn these are split into singles by the direct-doubles
    staffing pass. Largest first, so a scarce turn keeps the most freight in
    one set. Butte keeps sets intact to the stores, so the set must also be
    legal at every stop under the relay cap; Sundries breaks sets into singles
    before delivery, so the store caps apply to those singles instead.
    """
    from .direct_doubles import allocate_routes, policy_active

    if not policy_active(bundle):
        return []
    allocations, _, _ = allocate_routes(routes, locs_by_code, bundle, plan_day)
    sets = []
    for index, route in enumerate(routes):
        lane = route_lanes.get(id(route))
        if (
            lane is None or route.relay_applied or index in allocations
            or not trailer_lengths_ft(route.trailer_config)[1]
        ):
            continue
        if not lane.break_sets_for_delivery:
            stops = [locs_by_code.get(stop.location_code) for stop in route.stops]
            # A set of 40s that delivers a pup-drop store last clears its cap.
            pup_drop_ok = pup_drop_route_ok(
                route.trailer_config, [stop.location_code for stop in route.stops],
                pup_drop_codes(bundle),
            )
            if None in stops or not all(
                trailer_allowed_for_stop(
                    route.trailer_config, loc, route_is_dsd=len(stops) == 1,
                    pup_drop_ok=pup_drop_ok,
                )[0]
                for loc in stops
            ):
                continue
        sets.append(route)
    sets.sort(key=lambda route: (-route.total_cube, route.route_id))
    return sets


# Solo-driver findings a relay turn resolves; dropped for relayed routes.
RELAY_SUPERSEDED_CODES = frozenset({
    "DRIVER_HOURS_EXCEEDED", "ON_DUTY_WINDOW_EXCEEDED",
    "LAYOVER_REQUIRED", "HOS_RECLUSTER_REQUIRED", "LAYOVER_SUGGESTED",
    "LAYOVER_AFTER_DELIVERY",
})


def apply_hos_relays(
    routes,
    locations,
    bundle,
    *,
    relay_drivers: dict | None = None,
    paired_route_ids=None,
    solo_cap_hours: float | None = None,
    plan_day: str | None = None,
) -> dict:
    """Assign relay turns on the Boise Valley and Montana lanes.

    Turns go, in order, to:

    1. routes carrying a relay-only store;
    2. routes one driver cannot finish within hours, worst first;
    3. lane sets no area-qualified direct-doubles driver can take, largest
       first. A spare turn keeps the set together instead of splitting it
       into singles; the legacy router's 9/26 Fresh plan ran all nine Boise sets as
       relays although several fit one driver's hours.

    Mutates ``relay_recommended`` / ``relay_applied`` / ``relay_lane`` /
    ``relay_yard`` / ``relay_reason`` in place and is idempotent, so it is
    safe to re-run after a Daily Staffing edit. ``relay_drivers`` maps a lane
    label ("Boise Valley" / "Montana") or the legacy yard name ("Sundries" /
    "Butte") to relay *turns*, not headcount. ``None`` means no staffing was
    entered, so every candidate is relayed provisionally; an explicit mapping,
    including an empty one or zero, is authoritative. ``plan_day`` selects the
    Driver Schedule day for direct-doubles availability. Returns a coverage
    summary.
    """
    cap_hours = (
        solo_cap_hours if solo_cap_hours is not None
        else bundle.cost("max_driver_hours", DEFAULT_SOLO_CAP_HOURS)
    )
    paired = set(paired_route_ids or ())
    locs_by_code = {l.location_code: l for l in locations}
    try:
        from .vrp_solver import select_primary_depot
        depot = select_primary_depot(locations)
    except Exception:
        depot = None
    relay_only = set(getattr(bundle, "store_groups_relay_only_codes", None) or ())

    lane_labels = [_lane_short(l) for l in LANES]
    over_hos = {lbl: 0 for lbl in lane_labels}
    relay_only_routes = {lbl: 0 for lbl in lane_labels}
    candidates: dict[str, list] = {lbl: [] for lbl in lane_labels}
    route_lanes: dict[int, RelayLane] = {}
    no_lane_over = 0
    no_lane_relay_only = 0

    for r in routes:
        # Reset prior flags so re-running (staffing edit) is deterministic.
        r.relay_recommended = False
        r.relay_applied = False
        r.relay_capacity_assumed = False
        r.relay_lane = None
        r.relay_yard = None
        r.relay_reason = None
        lane = route_relay_lane(r, locs_by_code, depot)
        r.intact_set = bool(
            not r.consolidated_set and lane is not None
            and not lane.break_sets_for_delivery
            and trailer_lengths_ft(r.trailer_config)[1]
        )
        if r.route_id in paired or getattr(r, "consolidated_set", False):
            continue
        over = route_exceeds_solo_hos(r, bundle, cap_hours)
        needs_relay = any(stop.location_code in relay_only for stop in r.stops)
        if lane is None:
            no_lane_over += int(over)
            no_lane_relay_only += int(needs_relay)
            continue
        route_lanes[id(r)] = lane
        if not (over or needs_relay):
            continue
        lbl = _lane_short(lane)
        r.relay_recommended = True
        r.relay_lane = lbl
        r.relay_yard = lane.yard_short
        r.relay_reason = "relay_only" if needs_relay else "hos"
        over_hos[lbl] += int(over)
        relay_only_routes[lbl] += int(needs_relay)
        candidates[lbl].append(r)

    availability_assumed = relay_drivers is None
    limits = None if availability_assumed else _relay_turn_limits(relay_drivers, lane_labels)
    applied = {lbl: 0 for lbl in lane_labels}

    def take_turn(route, lbl: str) -> bool:
        if limits is not None and applied[lbl] >= limits[lbl]:
            return False
        route.relay_applied = True
        route.relay_capacity_assumed = availability_assumed
        applied[lbl] += 1
        return True

    for lbl in lane_labels:
        for r in sorted(
            candidates[lbl],
            key=lambda r: (
                r.relay_reason != "relay_only",
                -route_hos_excess_minutes(r, bundle, cap_hours),
            ),
        ):
            take_turn(r, lbl)

    staffing_relays = {lbl: 0 for lbl in lane_labels}
    for r in _lane_sets_without_area_driver(routes, route_lanes, locs_by_code, bundle, plan_day):
        lane = route_lanes[id(r)]
        lbl = _lane_short(lane)
        if not take_turn(r, lbl):
            continue
        r.relay_recommended = True
        r.relay_lane = lbl
        r.relay_yard = lane.yard_short
        r.relay_reason = "doubles_staffing"
        staffing_relays[lbl] += 1

    return {
        "cap_hours": cap_hours,
        "availability_assumed": availability_assumed,
        "over_hos_by_lane": over_hos,
        "relay_only_by_lane": relay_only_routes,
        "doubles_staffing_by_lane": staffing_relays,
        # Assumed availability shows the turns the plan needs.
        "available_turns_by_lane": dict(applied) if limits is None else limits,
        "applied_by_lane": applied,
        "uncovered_by_lane": {
            lbl: sum(1 for r in candidates[lbl] if not r.relay_applied)
            for lbl in lane_labels
        },
        "over_hos_total": sum(over_hos.values()),
        "applied_total": sum(applied.values()),
        "over_hos_no_lane": no_lane_over,
        "relay_only_no_lane": no_lane_relay_only,
        "lane_yards": {lbl: lane.yard_short for lbl, lane in zip(lane_labels, LANES)},
    }
