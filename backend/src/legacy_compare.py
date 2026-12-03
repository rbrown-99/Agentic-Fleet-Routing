r"""the legacy router's Routed Order Summary set against a plan: the check the SLC routers do by hand each day.

A router compares the legacy router's loads with the pilot's plan to see how many routes and miles each needs and why they
differ. This module does that comparison from the two files the router already has, so the answer is the same every
time and stays in the tool (Acme: variance is measured here). Nothing here writes the plan, its matrix
or the session, and nothing keeps the uploaded summary.

The audit helpers (``audit_load`` and the pair, corridor and split readers) are also what
``scripts/audit_legacy_router_limits.py`` runs, so a finding in the tool is the finding in the written audit.

A Routed Order Summary carries loads, stores, weight and cube but no route times or miles. Miles are therefore put on
one basis: each load is priced as a shortest round trip from the plan's depot through its stores on the plan's own road
matrix, for the legacy router's loads and the plan's routes alike. That is a yardstick for comparing the two, not a bill: relay
legs and drive-home miles are left out of both sides.

the legacy router's own reports carry no cost either, so the cost is put on the plan's basis the same way. Each
of the legacy router's loads is one trip, the shortest round trip by driving minutes on the plan's road matrix, priced on the
plan's own per-minute rate card (``tour_pricing.TourPricer``): driving minutes, the minutes at each stop and the fixed
charge for the route number. It is set beside the plan's total cost as the app shows it. the legacy router's summary lists a
relay load once, so a relay is priced as one trip, where the plan pays for each leg's route number; ``cost_section`` says
so in its ``cost_basis`` and how much of the plan's total that is. Plans priced per mile (the legacy model) have no
per-minute card, so their cost is not compared.
"""
from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Iterable

from .dc_profiles import profile_for_bundle
from .parser.routed_summary_xlsx import RoutedRoute, RoutedSummary
from .solver import butte_corridors, store_pairs
from .solver.constraint_encoder import (
    effective_weight_capacity,
    state_combo_legal,
    three_axle_blocked_states,
    trailer_allowed_for_stop,
)
from .solver.cost_model import effective_rates
from .solver.pup_drop import pup_drop_codes, pup_drop_route_ok
from .tour_pricing import TourPricer

# The Questions-tab question that decides each kind of difference, so the page can link to it.
QUESTION_FOR_CODE = {
    "WEIGHT_OVER_CAPACITY": "SLC-R47",
    "THREE_AXLE_STATE": "SLC-R47",
    "NO_TRAILER_RATING": "SLC-R47",
    "MAX_STOPS_EXCEEDED": "SLC-R47",
    "STATE_COMBO_LENGTH": "SLC-R47",
    "CUBE_OVER_CAPACITY": "SLC-R49",
    "STORE_TRAILER_LENGTH": "SLC-R35",
    "PUP_DROP_SET": "SLC-R35",
    "NEEDS_THREE_AXLE": "SLC-R47",
}
AREA_QUESTION = "SLC-R07"
SPLIT_QUESTION = "SLC-R53"
COMPARISON_QUESTION = "SLC-R23"

# Cube and weight totals agree when within this share (or the small absolute allowance) of each other.
FREIGHT_TOLERANCE = 0.002
EXACT_TOUR_STOPS = 10


# --------------------------------------------------------------------------- #
# The audit of the legacy router's loads against the limits the pilot enforces
# --------------------------------------------------------------------------- #

def pilot_config(route: RoutedRoute) -> str:
    """The reference workbook's name for the legacy router's trailer: ``48+28`` or ``53'``."""
    lengths = route.trailer_lengths_ft
    if not lengths:
        return ""
    return "+".join(str(n) for n in lengths) if len(lengths) > 1 else f"{lengths[0]}'"


def audit_load(route: RoutedRoute, bundle, by_code: dict) -> dict:
    config = pilot_config(route)
    codes = list(dict.fromkeys(route.store_codes))
    stops = len(codes) or 1
    known = [by_code[code] for code in codes if code in by_code]
    states = sorted({location.state for location in known})
    weight = float(route.total_weight or sum(stop.weight or 0 for stop in route.stops))
    cube = float(route.total_cube or sum(stop.cube or 0 for stop in route.stops))
    row = {
        "route": route.route_id, "config": config, "stores": codes, "stops": stops,
        "states": states, "weight_lbs": round(weight), "cube": round(cube), "findings": [], "notes": [],
    }
    if route.trailer_label:
        row["trailer_label"] = route.trailer_label
    trailer = bundle.trailer(config) if config else None
    if trailer is None:
        named = config or route.trailer_label or "no trailer"
        row["findings"].append({"code": "NO_TRAILER_RATING", "detail": f"{named} is not in the reference"})
        return row

    weight_cap = effective_weight_capacity(bundle, trailer, states)
    degradation = bundle.degradation_for(config)
    cube_cap = degradation.cube_for_stops(stops) if degradation else trailer.max_cube_1stop
    row.update(weight_cap=round(weight_cap), cube_cap=round(cube_cap), max_stops=trailer.max_stops)

    # Same tolerances as route_validator.validate_routes.
    if weight > weight_cap + 1:
        # A Routed Order Summary says "53" or "48" without the axles. The three-axle 53' is
        # struck, so a 53' over its rating is a break. A 48' over the two-axle
        # rating can be the reference's "48' X 3" (46,500 lb), which the pilot keeps: a break
        # only where it may not go (Colorado) or when it is over that rating too.
        heavy = bundle.trailer(f"{config} X 3") if len(route.trailer_lengths_ft) == 1 else None
        heavy_cap = effective_weight_capacity(bundle, heavy, states) if heavy is not None else 0.0
        blocked = three_axle_blocked_states(heavy.trailer_config, states) if heavy is not None else []
        if heavy is not None and weight <= heavy_cap + 1 and not blocked:
            row["notes"].append({
                "code": "NEEDS_THREE_AXLE",
                "detail": f"{weight:,.0f} lb is over the {weight_cap:,.0f} lb a two-axle {config} carries "
                          f"and within the {heavy_cap:,.0f} lb of a {heavy.trailer_config}",
            })
            row.update(config_used=heavy.trailer_config, weight_cap=round(heavy_cap))
        else:
            if blocked:
                row["findings"].append({
                    "code": "THREE_AXLE_STATE",
                    "detail": f"{weight:,.0f} lb is over the {weight_cap:,.0f} lb a two-axle {config} carries, so it "
                              f"needs a three-axle trailer, which {', '.join(blocked)} does not take",
                })
            else:
                limit = heavy_cap or weight_cap
                row["findings"].append({
                    "code": "WEIGHT_OVER_CAPACITY", "over": round(weight - limit),
                    "detail": f"{weight:,.0f} lb against {limit:,.0f} lb",
                })
    if cube > cube_cap + 0.5:
        row["findings"].append({
            "code": "CUBE_OVER_CAPACITY", "over": round(cube - cube_cap),
            "detail": f"cube {cube:,.0f} against {cube_cap:,.0f} at {stops} stops",
        })
    if stops > trailer.max_stops:
        row["findings"].append({
            "code": "MAX_STOPS_EXCEEDED", "over": stops - trailer.max_stops,
            "detail": f"{stops} stops, most for {config} is {trailer.max_stops}",
        })
    if bundle.store_restrictions:
        # A set of 40s clears a pup-drop store's cap when every other stop comes first
        #: noted, not a break.
        restricted = pup_drop_codes(bundle)
        pup_drop_ok = pup_drop_route_ok(config, codes, restricted)
        for location in known:
            allowed, why = trailer_allowed_for_stop(
                config, location, route_is_dsd=stops <= 1, pup_drop_ok=pup_drop_ok,
            )
            if allowed and pup_drop_ok and location.location_code in restricted:
                capped, _ = trailer_allowed_for_stop(config, location, route_is_dsd=stops <= 1)
                if not capped:
                    row["notes"].append({
                        "code": "PUP_DROP_SET", "store": location.location_code,
                        "detail": f"a set of 40s delivers {location.location_code} last, so the pup can be "
                                  "emptied and left before the restricted road",
                    })
            if not allowed:
                row["findings"].append({
                    "code": "STORE_TRAILER_LENGTH", "store": location.location_code, "detail": why,
                })
    if not state_combo_legal(config, states):
        row["findings"].append({
            "code": "STATE_COMBO_LENGTH",
            "detail": f"{config} is not legal in {', '.join(states)}",
        })
    return row


def pair_findings(summary, rules: list[dict]) -> list[dict]:
    shims = [
        SimpleNamespace(
            route_id=route.route_id,
            stops=[SimpleNamespace(location_code=code, orders=[]) for code in dict.fromkeys(route.store_codes)],
        )
        for route in summary.routes
    ]
    found = store_pairs.route_findings(
        shims, rules,
        lambda severity, code, route_id, message: {
            "severity": severity, "code": code, "route": route_id, "detail": message,
        },
    )
    return [item for item in found if item["severity"] == "WARNING"]


def corridor_crossings(summary, by_code: dict) -> list[dict]:
    crossings = []
    for route in summary.routes:
        codes = list(dict.fromkeys(route.store_codes))
        if butte_corridors.has_crossing(codes, by_code):
            crossings.append({
                "route": route.route_id, "stores": codes,
                "detail": butte_corridors.describe_crossings(codes, by_code),
            })
    return crossings


def split_stores(summary) -> dict[str, list[str]]:
    homes: dict[str, list[str]] = {}
    for route in summary.routes:
        for code in dict.fromkeys(route.store_codes):
            homes.setdefault(code, []).append(route.route_id)
    return {code: routes for code, routes in homes.items() if len(routes) > 1}


# --------------------------------------------------------------------------- #
# Miles on one basis
# --------------------------------------------------------------------------- #

def round_trip_miles(depot: int, stops: list[int], distances: list[list[float]]) -> float:
    """The shortest round trip from ``depot`` through ``stops`` (matrix indexes): exact up to ten stops, then a
    nearest-neighbour tour improved by 2-opt."""
    count = len(stops)
    if count == 0:
        return 0.0
    if count <= EXACT_TOUR_STOPS:
        unreachable = float("inf")
        best = [[unreachable] * count for _ in range(1 << count)]
        for i in range(count):
            best[1 << i][i] = distances[depot][stops[i]]
        for mask in range(1, 1 << count):
            for last in range(count):
                here = best[mask][last]
                if here == unreachable:
                    continue
                for nxt in range(count):
                    if mask >> nxt & 1:
                        continue
                    grown = mask | 1 << nxt
                    cost = here + distances[stops[last]][stops[nxt]]
                    if cost < best[grown][nxt]:
                        best[grown][nxt] = cost
        full = (1 << count) - 1
        return min(best[full][i] + distances[stops[i]][depot] for i in range(count))

    remaining, tour, here = list(stops), [], depot
    while remaining:
        nearest = min(remaining, key=lambda stop: distances[here][stop])
        remaining.remove(nearest)
        tour.append(nearest)
        here = nearest
    path = [depot, *tour, depot]
    improved = True
    while improved:
        improved = False
        for i in range(1, len(path) - 2):
            for j in range(i + 1, len(path) - 1):
                before = distances[path[i - 1]][path[i]] + distances[path[j]][path[j + 1]]
                after = distances[path[i - 1]][path[j]] + distances[path[i]][path[j + 1]]
                if after < before - 1e-9:
                    path[i:j + 1] = reversed(path[i:j + 1])
                    improved = True
    return sum(distances[path[k]][path[k + 1]] for k in range(len(path) - 1))


class _Pricer:
    """Prices a list of store codes as a round trip on the plan's matrix, in miles; ``None`` when a store is not in it.
    Only the distance: the cost of a load is priced in ``cost_section``."""

    def __init__(self, matrix, depot_code: str | None):
        self.distances = getattr(matrix, "distances_miles", None)
        codes = list(getattr(matrix, "location_codes", None) or [])
        self.index = {code: i for i, code in enumerate(codes)}
        self.depot = self.index.get(depot_code) if depot_code else None

    @property
    def ready(self) -> bool:
        return self.distances is not None and self.depot is not None

    def miles(self, codes: Iterable[str]) -> float | None:
        if not self.ready:
            return None
        stops = []
        for code in dict.fromkeys(codes):
            if code not in self.index:
                return None
            stops.append(self.index[code])
        return round_trip_miles(self.depot, stops, self.distances)


# --------------------------------------------------------------------------- #
# Cost on the plan's rate card
# --------------------------------------------------------------------------- #

def cost_pricer(bundle, matrix, depot_code: str | None) -> tuple[TourPricer | None, str | None]:
    """Prices a load's stores on the plan's own per-minute rate card, and why it cannot when it cannot: the plan was
    priced per mile (the legacy model), its rate card is unknown, or its road matrix cannot answer."""
    if getattr(bundle, "cost_model", "legacy") != "per_minute":
        return None, (
            "This plan was priced per mile (the legacy model), not on a per-minute rate card, so the legacy router's loads cannot "
            "be priced the same way. Plan again with the per-minute rate card to compare the cost."
        )
    try:
        card = effective_rates(bundle).minute_card
    except ValueError as error:
        return None, f"The plan's rate card could not be read ({error}), so the legacy router's loads cannot be priced."
    pricer = None if card is None else TourPricer(
        matrix, depot_code, drive_per_minute=card.drive_per_minute, non_drive_per_minute=card.non_drive_per_minute,
        fixed_per_trip=card.fixed_per_trip, service_minutes=profile_for_bundle(bundle).service_minutes,
    )
    if pricer is None or not pricer.ready:
        return None, "The plan's road matrix is not available, so the legacy router's loads cannot be priced."
    return pricer, None


def cost_section(
    pricer: TourPricer | None, prices: list, plan, plan_stores: dict[str, list[str]], why: str | None = None,
) -> dict:
    """The total cost of the legacy router's loads on the plan's rate card beside the plan's own total.

    ``prices`` holds each Legacy Router load's one-trip price (``None`` for a load with a store the matrix lacks) and
    ``why`` says why there is no ``pricer``. The plan side is its total cost as the app shows it;
    ``plan_same_basis_usd`` prices the plan's routes the way the legacy router's loads are (one trip each), so the part of the
    gap that is only how a plan is costed (relay legs, the order the stops run in) can be told from the part that is
    the plan. ``cost_basis`` says plainly how the loads were priced.
    """
    plan_usd = round(float(plan.total_cost_usd))
    if pricer is None:
        return {"available": False, "plan_usd": plan_usd, "legacy_router_usd": None, "cost_basis": why or "No rate card."}
    if any(price is None for price in prices):
        return {
            "available": False, "plan_usd": plan_usd, "legacy_router_usd": None,
            "cost_basis": "A store in the legacy router's file is not in the plan's road matrix, so its loads cannot be priced. "
                          "Upload the summary for the board this session planned.",
        }
    starts = sum(price.start_usd for price in prices)
    driving = sum(price.drive_usd for price in prices)
    stops = sum(price.stop_usd for price in prices)
    legacy_router_usd = round(starts + driving + stops)

    one_trip = {route.route_id: pricer.price(plan_stores[route.route_id]) for route in plan.routes}
    plan_priced = all(price is not None for price in one_trip.values())
    relays = [route for route in plan.routes if getattr(route, "relay_applied", False)]
    relay_extra = (
        round(sum(float(getattr(route, "estimated_cost_usd", 0.0)) - one_trip[route.route_id].total_usd for route in relays))
        if plan_priced else None
    )
    basis = (
        f"Each of the legacy router's {_plural(len(prices), 'load')} is priced as one trip, the shortest round trip from the DC by "
        f"driving time on the plan's road matrix, on the plan's rate card: ${pricer.drive_per_minute:.2f} a driving minute, "
        f"${pricer.stop_per_minute:.2f} a minute for {pricer.service_minutes:.0f} minutes at each stop and "
        f"${pricer.fixed_per_trip:,.0f} for the route number. the legacy router's summary lists a relay load once, so a relay is "
        "priced as one trip, where the plan pays for every relay leg's route number"
    )
    if relays and relay_extra is not None:
        basis += (
            f": {_plural(len(relays), 'route')} of the plan run as relays, ${abs(relay_extra):,} "
            f"{'more' if relay_extra >= 0 else 'less'} than one trip each."
        )
    else:
        basis += "."
    difference = plan_usd - legacy_router_usd
    return {
        "available": True,
        "cost_basis": basis,
        "rates": {
            "start": pricer.fixed_per_trip, "drive_per_minute": pricer.drive_per_minute,
            "stop_per_minute": pricer.stop_per_minute, "service_minutes": pricer.service_minutes,
        },
        "legacy_router_usd": legacy_router_usd,
        "plan_usd": plan_usd,
        "difference_usd": difference,
        "difference_pct": difference / legacy_router_usd if legacy_router_usd else 0.0,
        "legacy_router": {
            "loads": len(prices), "starts_usd": round(starts), "driving_usd": round(driving), "stops_usd": round(stops),
        },
        "plan_same_basis_usd": round(sum(price.total_usd for price in one_trip.values())) if plan_priced else None,
        "plan_relay_routes": len(relays),
        "plan_relay_extra_usd": relay_extra,
    }


# --------------------------------------------------------------------------- #
# The comparison
# --------------------------------------------------------------------------- #

def _plan_codes(route) -> list[str]:
    """A plan route's store codes in delivery order, cross-dock stops left out."""
    return list(dict.fromkeys(
        stop.location_code for stop in route.stops if not getattr(stop, "is_crossdock", False)
    ))


def _area(codes: Iterable[str], by_code: dict) -> str:
    states = sorted({by_code[code].state for code in codes if code in by_code and by_code[code].state})
    return " + ".join(states) or "unknown"


def _table(legacy_router: Counter, plan: Counter) -> list[dict]:
    rows = [
        {"name": name, "legacy_router": legacy_router[name], "plan": plan[name], "difference": plan[name] - legacy_router[name]}
        for name in set(legacy_router) | set(plan)
    ]
    rows.sort(key=lambda row: (-abs(row["difference"]), -(row["legacy_router"] + row["plan"]), row["name"]))
    return rows


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


FINDING_PHRASE = {
    "CUBE_OVER_CAPACITY": "past the cube chart",
    "WEIGHT_OVER_CAPACITY": "past a weight rating",
    "NO_TRAILER_RATING": "on a trailer the reference does not rate",
    "THREE_AXLE_STATE": "needing a three-axle trailer where none may go",
    "MAX_STOPS_EXCEEDED": "over a trailer's stop limit",
    "STORE_TRAILER_LENGTH": "on a trailer too long for a store",
    "STATE_COMBO_LENGTH": "a set not legal in its state",
}


def _readout(facts: dict) -> list[dict]:
    """Plain sentences for the page, each with the questions that decide it when there are any."""
    lines: list[dict] = []
    legacy_router, plan = facts["legacy_router"], facts["plan"]
    cost = facts.get("cost")
    if cost and cost["available"]:
        spread = cost["difference_usd"]
        lines.append({"text": (
            f"Total cost on the plan's rate card: the legacy router's {_plural(legacy_router['loads'], 'load')} come to "
            f"${cost['legacy_router_usd']:,} and the plan's total is ${cost['plan_usd']:,}"
            + (
                f", ${abs(spread):,} {'more' if spread > 0 else 'less'} in the plan ({abs(cost['difference_pct']):.1%})."
                if spread else ", the same."
            )
        ), "question_ids": [COMPARISON_QUESTION]})
    gap = plan["routes"] - legacy_router["loads"]
    if gap:
        lines.append({"text": (
            f"Legacy Router planned {_plural(legacy_router['loads'], 'load')} ({legacy_router['doubles']} sets of doubles). "
            f"The plan has {_plural(plan['routes'], 'route')} ({plan['doubles']} sets): "
            f"{abs(gap)} {'more' if gap > 0 else 'fewer'} {'route' if abs(gap) == 1 else 'routes'}."
        )})
    else:
        lines.append({"text": (
            f"Legacy Router planned {_plural(legacy_router['loads'], 'load')} and the plan has {_plural(plan['routes'], 'route')}: "
            "the same number."
        )})
    differing = [row for row in facts["areas"] if row["difference"]]
    if differing:
        parts = ", ".join(f"{row['name']} {row['plan']} against {row['legacy_router']}" for row in differing[:6])
        rest = "; every other area has the same number of routes" if len(differing) < len(facts["areas"]) else ""
        lines.append({"text": f"The difference is in {parts}{rest}.", "question_ids": [AREA_QUESTION]})
    elif facts["areas"]:
        lines.append({"text": "Every area has the same number of routes."})

    staffing = facts.get("staffing")
    if staffing:
        drivers = "; ".join(f"{line['label'].lower()} {line['text']}" for line in staffing["lines"])
        text = f"The plan was made with these drivers: {drivers}."
        best_case = [line["label"].lower() for line in staffing["lines"] if line.get("best_case")]
        if best_case:
            text += (
                f" The {' and the '.join(best_case)} are the best case, not the day's own. Acme asked for a past "
                "day to be judged against the drivers it actually had, and its extra board covers extra loads, so "
                "Legacy Router may have staffed more sets or relays than the best case lists. Enter that day's drivers in "
                "Daily Staffing and re-plan to compare like for like."
            )
        lines.append({"text": text, "question_ids": [AREA_QUESTION]})

    limits = facts["limits"]
    if limits["loads_flagged"]:
        found = ", ".join(
            f"{count} {FINDING_PHRASE.get(code, code.replace('_', ' ').lower())}"
            for code, count in limits["finding_counts"].items()
        )
        questions = list(dict.fromkeys(QUESTION_FOR_CODE[code] for code in limits["finding_counts"] if code in QUESTION_FOR_CODE))
        line = {"text": (
            f"{limits['loads_flagged']} of the legacy router's {legacy_router['loads']} loads break a limit the plan enforces, "
            f"so the plan cannot repeat them. Findings: {found}."
        )}
        if questions:
            line["question_ids"] = questions
        lines.append(line)
    else:
        lines.append({"text": f"None of the legacy router's {legacy_router['loads']} loads breaks a limit the plan enforces."})

    splits = facts["splits"]
    if splits["legacy_router"] or splits["plan"]:
        named = ", ".join(sorted(splits["legacy_router"])[:6])
        lines.append({"text": (
            f"Legacy Router splits {_plural(len(splits['legacy_router']), 'store')} across loads"
            f"{f' ({named})' if named else ''}; the plan splits {len(splits['plan'])}."
        ), "question_ids": [SPLIT_QUESTION]})

    exact = facts["exact"]
    lines.append({"text": (
        f"{exact['count']} of the legacy router's loads match a plan route store for store."
    )})

    miles = facts["miles"]
    if miles["legacy_router"] is not None and miles["plan"] is not None:
        diff = miles["plan"] - miles["legacy_router"]
        lines.append({"text": (
            f"On the plan's own road matrix, with each load priced as a shortest round trip from the DC, the legacy router's loads "
            f"come to {miles['legacy_router']:,} miles and the plan's routes to {miles['plan']:,}"
            f"{f' ({diff:+,})' if diff else ''}. Reported totals differ because the two programs measure distance "
            "differently."
        ), "question_ids": [COMPARISON_QUESTION]})

    freight = facts["freight"]
    if not freight["same"]:
        lines.append({"text": (
            "The summary and the plan do not carry the same freight "
            f"({freight['legacy_router_weight_lbs']:,} lb against {freight['plan_weight_lbs']:,} lb), so read the "
            "comparison with care."
        )})
    return lines


def compare_with_plan(summary: RoutedSummary, *, plan, bundle, locations, matrix, staffing: dict | None = None) -> dict:
    """Set the legacy router's loads against a finished plan. ``plan`` is the session's OptimizationResult, ``bundle`` its
    constraint bundle, ``locations`` its stores and ``matrix`` its CostMatrix. ``staffing`` is what the plan's drivers
    were (``api.staffing.staffing_basis``); the readout names them so a router judges the plan against the drivers the
    day actually had."""
    by_code = {location.location_code: location for location in locations}
    audits = [audit_load(route, bundle, by_code) for route in summary.routes]
    flagged = [audit for audit in audits if audit["findings"]]
    finding_counts = Counter(finding["code"] for audit in audits for finding in audit["findings"])
    unknown = sorted({code for route in summary.routes for code in route.store_codes if code not in by_code})

    depot_code = getattr(getattr(plan, "depot", None), "location_code", None)
    pricer = _Pricer(matrix, depot_code)
    tour, unpriced = cost_pricer(bundle, matrix, depot_code)

    plan_stores = {route.route_id: _plan_codes(route) for route in plan.routes}
    plan_by_set = {tuple(sorted(codes)): route_id for route_id, codes in plan_stores.items()}
    plan_visits = Counter(code for codes in plan_stores.values() for code in codes)

    legacy_router_areas = Counter(_area(audit["stores"], by_code) for audit in audits)
    plan_areas = Counter(_area(codes, by_code) for codes in plan_stores.values())
    legacy_router_trailers = Counter(audit["config"] or audit.get("trailer_label") or "unknown" for audit in audits)
    plan_trailers = Counter(route.trailer_config for route in plan.routes)

    loads = []
    prices = []
    legacy_miles = 0.0
    priced_loads = 0
    exact_loads: list[dict] = []
    for audit in audits:
        miles = pricer.miles(audit["stores"])
        if miles is not None:
            legacy_miles += miles
            priced_loads += 1
        price = tour.price(audit["stores"]) if tour is not None else None
        prices.append(price)
        same = plan_by_set.get(tuple(sorted(audit["stores"])))
        if same:
            exact_loads.append({"route": audit["route"], "plan_route": same})
        loads.append({
            **audit, "flagged": bool(audit["findings"]),
            "miles": None if miles is None else round(miles, 1), "plan_route": same,
            "cost_usd": None if price is None else round(price.total_usd),
        })

    plan_miles = 0.0
    priced_routes = 0
    for codes in plan_stores.values():
        miles = pricer.miles(codes)
        if miles is not None:
            plan_miles += miles
            priced_routes += 1
    miles_comparable = pricer.ready and priced_loads == len(audits) and priced_routes == len(plan_stores)

    legacy_router_weight = round(sum(float(route.total_weight or 0) for route in summary.routes))
    legacy_router_cube = round(sum(float(route.total_cube or 0) for route in summary.routes))
    plan_weight = round(sum(float(route.total_weight_lbs) for route in plan.routes))
    plan_cube = round(sum(float(route.total_cube) for route in plan.routes))
    legacy_router_codes, plan_codes = set(summary.store_codes), set(plan_visits)
    only_legacy_router, only_plan = sorted(legacy_router_codes - plan_codes), sorted(plan_codes - legacy_router_codes)
    same_freight = (
        not only_legacy_router and not only_plan
        and abs(legacy_router_weight - plan_weight) <= max(50, FREIGHT_TOLERANCE * max(legacy_router_weight, plan_weight))
        and abs(legacy_router_cube - plan_cube) <= max(5, FREIGHT_TOLERANCE * max(legacy_router_cube, plan_cube))
    )

    try:
        findings_to_fix = int(plan.readiness.violation_checks)
    except AttributeError:
        findings_to_fix = None

    facts = {
        "legacy_router": {
            "title": summary.title, "schedule_label": summary.schedule_label, "batch_id": summary.batch_id,
            "loads": len(summary.routes), "doubles": len(summary.doubles), "singles": len(summary.singles),
            "one_stop_loads": sum(1 for audit in audits if audit["stops"] <= 1), "stores": len(legacy_router_codes),
        },
        "plan": {
            "routes": len(plan.routes),
            "doubles": sum(1 for route in plan.routes if "+" in route.trailer_config),
            "singles": sum(1 for route in plan.routes if "+" not in route.trailer_config),
            "one_stop_routes": sum(1 for codes in plan_stores.values() if len(codes) <= 1),
            "stores": len(plan_codes), "cost_usd": round(float(plan.total_cost_usd)),
            "reported_miles": round(float(plan.total_miles)), "findings_to_fix": findings_to_fix,
        },
        "areas": _table(legacy_router_areas, plan_areas),
        "trailers": _table(legacy_router_trailers, plan_trailers),
        "staffing": staffing,
        "limits": {
            "loads_flagged": len(flagged), "finding_counts": dict(finding_counts),
            "loads_needing_three_axle": [a["route"] for a in audits if any(n["code"] == "NEEDS_THREE_AXLE" for n in a["notes"])],
            "loads_with_pup_drop_set": [a["route"] for a in audits if any(n["code"] == "PUP_DROP_SET" for n in a["notes"])],
            "pair_warnings": pair_findings(summary, store_pairs.rules_of(bundle)),
            "corridor_crossings": corridor_crossings(summary, by_code),
        },
        "splits": {
            "legacy_router": split_stores(summary),
            "plan": {code: [rid for rid, codes in plan_stores.items() if code in codes]
                     for code, count in plan_visits.items() if count > 1},
        },
        "exact": {"count": len(exact_loads), "loads": exact_loads},
        "miles": {
            "basis": "Each load or route priced as a shortest round trip from the DC through its stores on the plan's "
                     "road matrix; relay legs and drive-home miles are not included on either side.",
            "legacy_router": round(legacy_miles) if miles_comparable else None,
            "plan": round(plan_miles) if miles_comparable else None,
            "plan_reported": round(float(plan.total_miles)),
            "available": miles_comparable,
        },
        "cost": cost_section(tour, prices, plan, plan_stores, unpriced),
        "freight": {
            "legacy_router_weight_lbs": legacy_router_weight, "plan_weight_lbs": plan_weight,
            "legacy_router_cube": legacy_router_cube, "plan_cube": plan_cube,
            "only_in_legacy_router": only_legacy_router, "only_in_plan": only_plan, "same": same_freight,
        },
        "unknown_stores": unknown,
        "loads": loads,
        "questions": {code: question for code, question in QUESTION_FOR_CODE.items() if code in finding_counts
                      or any(n["code"] == code for a in audits for n in a["notes"])},
    }
    facts["readout"] = _readout(facts)
    return facts
