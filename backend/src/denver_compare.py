r"""the legacy router's Denver routing set against a plan: how the two differ and what the difference is worth.

Acme Denver sent the legacy router's routed files for whole days (2026-11-06) and asked, in effect, why the legacy router's
routes use fewer trucks. This module answers that from the two things the router already has, the legacy router's routed file
for each batch and the session's plan, so the answer is the same every time and stays in the tool. Nothing here
writes the plan, its matrix or the session, and nothing keeps the uploaded files.

What it reports, for the freight both sides carry:

* **Loading**: how full each side's trucks are against the trailer's cube rating, in bands, and how many of
  the legacy router's routes carry more than the rating (the pilot treats it as a limit; the legacy router's routes reach 1,959 cube).
* **Cost on one basis**: every route, the legacy router's and the plan's, is the shortest round trip (by driving minutes) from
  the DC through its stores on the plan's own matrix, priced at the DC's rate card: a truck start, driving minutes and
  a flat service time at each store (``tour_pricing``). The split into starts, driving and stops shows where one side
  pays more. A second figure prices each route in the order its file lists the stops (the plan's own order for the
  plan), the way Acme Denver said the legacy router's trips may be costed. Layover nights, waiting and delivery
  windows are left out of both sides: a yardstick, not a bill.
* **Limits** the pilot enforces, read against the legacy router's routes: cube, weight (by where a route starts and ends), stops, Frozen pallets on a shared trailer, and trailers the reference does not rate.
* **Splits**: the stores each side delivers from more than one route.
* **Freight**: whether both sides carry the same stores and totals, so the comparison can be trusted.

Every stop of a plan route counts. At SLC a stop flagged cross-dock can be a hand-off; at Denver the flag only means a
GR50 line rides on a real store stop.
"""
from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Iterable, Sequence

from .dc_profiles import profile_for_bundle
from .parser.routed_summary_xlsx import RoutedRoute, RoutedSummary
from .solver.constraint_encoder import effective_weight_capacity
from .solver.cost_model import DC_MINUTE_RATE_CARDS
from .solver.route_weight_rule import route_weight_limit
from .tour_pricing import RoutePrice, TourPricer

# The Questions-tab question that decides each kind of difference, so the page can link to it.
QUESTION_FOR_CODE = {
    "CUBE_OVER_CAPACITY": "DEN-R10",
    "WEIGHT_OVER_CAPACITY": "DEN-R10",
    "MAX_STOPS_EXCEEDED": "DEN-R10",
    "FROZEN_BULKHEAD_PALLETS": "DEN-R5",
    "NO_TRAILER_RATING": "DEN-R9",
}
BASIS_QUESTION = "DEN-R12"
SPLIT_QUESTION = "DEN-R18"
LAYOVER_QUESTION = "DEN-R21"
CROSSDOCK_QUESTION = "DEN-R25"

# A route of this many miles or more, out and back, is the high-mileage route DEN-R18 asks about.
LONG_ROUTE_MILES = 400.0
# Cube and weight totals agree when within this share of each other.
FREIGHT_TOLERANCE = 0.01
# A driver may drive 11 hours and be on duty 14 (a layover after the last delivery is allowed).
DRIVE_HOURS = 11.0
DUTY_HOURS = 14.0
# Fill bands, as a share of the trailer's cube rating: (low, high, label).
FILL_BANDS = (
    (0.0, 0.70, "under 70%"),
    (0.70, 0.85, "70 to 85%"),
    (0.85, 0.95, "85 to 95%"),
    (0.95, 1.0005, "95 to 100%"),
    (1.0005, 99.0, "over 100%"),
)
# Trip bands by the route's round-trip miles: (low, high, label). Legacy Router fills its far trucks; this shows where.
TRIP_BANDS = (
    (0.0, 150.0, "under 150 miles"),
    (150.0, LONG_ROUTE_MILES, "150 to 399 miles"),
    (LONG_ROUTE_MILES, 1e9, "400 miles or more"),
)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _listed(codes: Sequence[str], limit: int = 6) -> str:
    """The first few store codes, and 'and more' when there are others."""
    return ", ".join(codes[:limit]) + (" and more" if len(codes) > limit else "")


def _share(part: float, whole: float) -> float:
    return part / whole if whole else 0.0


def _is_frozen_only(route: RoutedRoute) -> bool:
    if route.batch == "frozen":
        return True
    return route.frozen_fraction is not None and route.frozen_fraction >= 0.995


def _frozen_pallets_shared(route: RoutedRoute) -> float | None:
    """Frozen pallets on a route that also carries other freight, or None when it is Frozen-only or has none."""
    fraction, pallets = route.frozen_fraction, route.total_pallets
    if fraction is None or pallets is None or fraction <= 0.005 or fraction >= 0.995:
        return None
    return float(pallets) * float(fraction)


class _Limits:
    """What the pilot's reference says one trailer carries, read off the plan's bundle."""

    def __init__(self, bundle, locations_by_code: dict):
        self.bundle = bundle
        self.by_code = locations_by_code
        self.trailer = bundle.trailer_types[0] if getattr(bundle, "trailer_types", None) else None
        self.profile = profile_for_bundle(bundle)

    def cube_cap(self, stops: int) -> float | None:
        if self.trailer is None:
            return None
        degradation = self.bundle.degradation_for(self.trailer.trailer_config)
        return float(degradation.cube_for_stops(stops) if degradation else self.trailer.max_cube_1stop)

    def stop_cap(self, frozen_only: bool) -> int | None:
        if self.trailer is None:
            return None
        if frozen_only and getattr(self.trailer, "frozen_only_max_stops", None):
            return int(self.trailer.frozen_only_max_stops)
        return int(self.trailer.max_stops)

    def weight_cap(self, codes: Sequence[str]) -> tuple[float | None, str | None]:
        """The most a route may carry given its first and last stops, and what lowers it."""
        if self.trailer is None or not codes:
            return None, None
        states = [self.by_code[code].state for code in codes if code in self.by_code]
        base = effective_weight_capacity(self.bundle, self.trailer, states)
        stops = [SimpleNamespace(location_code=code) for code in codes]
        return route_weight_limit(self.bundle, base, stops, self.by_code)


def _band(fill: float) -> str:
    for low, high, label in FILL_BANDS:
        if low <= fill < high:
            return label
    return FILL_BANDS[-1][2]


def _hours(price: RoutePrice) -> tuple[float, float]:
    drive = price.drive_minutes / 60.0
    return drive, drive + price.service_minutes / 60.0


def _repeat_stores(visits: Iterable[tuple[int, str, float]]) -> dict[int, set[str]]:
    """The stores each route delivers a second time: of a store's pieces (route, store, cube) all but the biggest are
    repeats, and on a tie the earlier route keeps the main delivery. Both sides are read the same way."""
    pieces: dict[str, dict[int, float]] = {}
    for route, code, cube in visits:
        if code:
            per_route = pieces.setdefault(code, {})
            per_route[route] = per_route.get(route, 0.0) + float(cube or 0.0)
    repeats: dict[int, set[str]] = {}
    for code, per_route in pieces.items():
        if len(per_route) < 2:
            continue
        main = max(per_route, key=lambda route: (per_route[route], -route))
        for route in per_route:
            if route != main:
                repeats.setdefault(route, set()).add(code)
    return repeats


# --------------------------------------------------------------------------- #
# One side of the comparison: a list of routes, each a dict of the same facts
# --------------------------------------------------------------------------- #

def _legacy_router_rows(routes: Iterable[RoutedRoute], limits: _Limits, pricer: TourPricer, layover: frozenset[str]) -> list[dict]:
    rows = []
    routes = list(routes)
    repeats = _repeat_stores(
        (index, stop.location_code, stop.cube) for index, route in enumerate(routes) for stop in route.stops
    )
    for index, route in enumerate(routes):
        codes = list(dict.fromkeys(route.store_codes))
        repeated = repeats.get(index, set())
        stops = len(codes) or 1
        cube = float(route.total_cube if route.total_cube is not None else sum(s.cube or 0 for s in route.stops))
        weight = float(route.total_weight if route.total_weight is not None else sum(s.weight or 0 for s in route.stops))
        pallets = route.total_pallets
        price = pricer.price(codes, repeated)
        listed = pricer.price_in_order(codes, repeated)
        rated = (route.trailer_label or "").upper() in {"", "53", "R53"} or route.trailer_lengths_ft == [53]
        frozen_only = _is_frozen_only(route)
        cube_cap = limits.cube_cap(stops) if rated else None
        weight_cap, weight_reason = limits.weight_cap(codes) if rated else (None, None)
        stop_cap = limits.stop_cap(frozen_only) if rated else None
        findings: list[dict] = []
        if not rated:
            findings.append({
                "code": "NO_TRAILER_RATING",
                "detail": f"{route.trailer_label or 'no trailer'} is not in the reference (Acme Express trucks are not planned yet)",
            })
        if cube_cap is not None and cube > cube_cap + 0.5:
            findings.append({
                "code": "CUBE_OVER_CAPACITY", "over": round(cube - cube_cap),
                "detail": f"cube {cube:,.0f} against {cube_cap:,.0f}",
            })
        if weight_cap is not None and weight > weight_cap + 1:
            cause = f", {weight_reason}" if weight_reason else ""
            findings.append({
                "code": "WEIGHT_OVER_CAPACITY", "over": round(weight - weight_cap),
                "detail": f"{weight:,.0f} lb against {weight_cap:,.0f} lb{cause}",
            })
        if stop_cap is not None and stops > stop_cap:
            findings.append({
                "code": "MAX_STOPS_EXCEEDED", "over": stops - stop_cap,
                "detail": f"{stops} stops, most is {stop_cap}",
            })
        shared_frozen = _frozen_pallets_shared(route)
        bulkhead = limits.profile.frozen_bulkhead_pallets
        if shared_frozen is not None and bulkhead and shared_frozen > bulkhead + 1e-6:
            findings.append({
                "code": "FROZEN_BULKHEAD_PALLETS",
                "detail": f"{shared_frozen:,.1f} Frozen pallets with other freight, most is {bulkhead}",
            })
        drive_h, duty_h = _hours(price) if price else (None, None)
        rows.append({
            "route": route.route_id, "batch": route.batch, "dispatch": route.dispatch.strftime("%H:%M") if route.dispatch else None,
            "trailer": route.trailer_label, "stores": codes, "stops": stops, "cube": round(cube), "weight_lbs": round(weight),
            "pallets": None if pallets is None else round(float(pallets), 1), "notes": route.notes,
            "fill": None if cube_cap in (None, 0) else round(cube / cube_cap, 4),
            "frozen_share": route.frozen_fraction, "frozen_only": frozen_only,
            "findings": findings, "flagged": bool(findings),
            "miles": None if price is None else round(price.miles, 1),
            "drive_hours": None if drive_h is None else round(drive_h, 1),
            "total_usd": None if price is None else round(price.total_usd),
            "layover": bool(layover & set(codes)) or bool(drive_h is not None and (drive_h > DRIVE_HOURS or duty_h > DUTY_HOURS)),
            "_price": price, "_listed": listed, "_cap": cube_cap, "_repeats": repeated,
        })
    return rows


def _plan_rows(plan, limits: _Limits, pricer: TourPricer, layover: frozenset[str]) -> list[dict]:
    rows = []
    repeats = _repeat_stores(
        (index, stop.location_code, stop.cube_delivered) for index, route in enumerate(plan.routes) for stop in route.stops
    )
    for index, route in enumerate(plan.routes):
        codes = list(dict.fromkeys(stop.location_code for stop in route.stops))
        repeated = repeats.get(index, set())
        stops = len(codes) or 1
        cube = float(route.total_cube)
        cube_cap = limits.cube_cap(stops)
        price = pricer.price(codes, repeated)
        listed = pricer.price_in_order(codes, repeated)
        drive_h, duty_h = _hours(price) if price else (None, None)
        rows.append({
            "route": route.route_id, "stores": codes, "stops": stops, "cube": round(cube),
            "weight_lbs": round(float(route.total_weight_lbs)), "trailer": route.trailer_config,
            "fill": None if not cube_cap else round(cube / cube_cap, 4),
            "miles": None if price is None else round(price.miles, 1),
            "drive_hours": None if drive_h is None else round(drive_h, 1),
            "total_usd": None if price is None else round(price.total_usd),
            "layover": bool(layover & set(codes)) or bool(drive_h is not None and (drive_h > DRIVE_HOURS or duty_h > DUTY_HOURS)),
            "_price": price, "_listed": listed, "_cap": cube_cap, "_repeats": repeated,
        })
    return rows


def _side(rows: list[dict], rating: float | None) -> dict:
    count = len(rows)
    cube = sum(row["cube"] for row in rows)
    weight = sum(row["weight_lbs"] for row in rows)
    codes = {code for row in rows for code in row["stores"]}
    stops = sum(row["stops"] for row in rows)
    prices = [row["_price"] for row in rows if row["_price"] is not None]
    priced = len(prices) == count and count > 0
    rated = [row for row in rows if row["_cap"]]
    return {
        "routes": count, "stops": stops, "stores": len(codes), "cube": cube, "weight_lbs": weight,
        # The average load and the largest load are read over the routes the reference rates, the same routes the fill is
        # averaged over; a Acme Express truck has no rating and is not a 53'.
        "avg_cube": round(sum(row["cube"] for row in rated) / len(rated)) if rated else 0,
        "avg_weight_lbs": round(weight / count) if count else 0,
        "rated_routes": len(rated),
        "avg_fill": round(sum(row["fill"] for row in rated) / len(rated), 4) if rated else None,
        "max_cube": max((row["cube"] for row in rated), default=0),
        "over_rating": sum(1 for row in rated if row["cube"] > row["_cap"] + 0.5),
        "extra_stops": stops - len(codes),
        "single_stop_routes": sum(1 for row in rows if row["stops"] <= 1),
        "long_routes": sum(1 for price in prices if price.miles >= LONG_ROUTE_MILES) if priced else None,
        "miles": round(sum(price.miles for price in prices)) if priced else None,
        "drive_hours": round(sum(price.drive_minutes for price in prices) / 60.0) if priced else None,
        "layover_routes": sum(1 for row in rows if row["layover"]) if priced else None,
        "rating_cube": None if rating is None else round(rating),
    }


def _cost(rows: list[dict], key: str = "_price") -> dict | None:
    prices = [row[key] for row in rows]
    if not prices or any(price is None for price in prices):
        return None
    start = sum(price.start_usd for price in prices)
    drive = sum(price.drive_usd for price in prices)
    stop = sum(price.stop_usd for price in prices)
    return {
        "starts_usd": round(start), "driving_usd": round(drive), "stops_usd": round(stop),
        "total_usd": round(start + drive + stop),
        "miles": round(sum(price.miles for price in prices)),
        "driving_hours": round(sum(price.drive_minutes for price in prices) / 60.0),
    }


def _split_stores(rows: list[dict]) -> dict[str, list[str]]:
    homes: dict[str, list[str]] = {}
    for row in rows:
        for code in row["stores"]:
            homes.setdefault(code, []).append(row["route"])
    return {code: routes for code, routes in homes.items() if len(routes) > 1}


def _store_freight(rows_by_side: Iterable[tuple[str, float, float]]) -> dict[str, list[float]]:
    totals: dict[str, list[float]] = {}
    for code, cube, weight in rows_by_side:
        entry = totals.setdefault(code, [0.0, 0.0])
        entry[0] += cube
        entry[1] += weight
    return totals


def _trimmed(rows: list[dict], drop: set[str], pricer: TourPricer) -> list[dict]:
    """The rows priced again without some stores; a route left with no store is gone."""
    out = []
    for row in rows:
        codes = [code for code in row["stores"] if code not in drop]
        if codes:
            repeated = set(row.get("_repeats", ())) & set(codes)
            out.append({"_price": pricer.price(codes, repeated), "_listed": pricer.price_in_order(codes, repeated)})
    return out


def _crossdock_only_stores(plan, codes: Iterable[str]) -> list[str]:
    """Of these stores, those the plan serves with nothing but GR50 cross-dock lines."""
    wanted = set(codes)
    stops_by_store: dict[str, list] = {}
    for route in plan.routes:
        for stop in route.stops:
            if stop.location_code in wanted:
                stops_by_store.setdefault(stop.location_code, []).append(stop)
    return sorted(
        code for code, stops in stops_by_store.items()
        if all(
            (lines := getattr(stop, "orders", None) or []) and all(line.is_crossdock for line in lines)
            for stop in stops
        )
    )


# --------------------------------------------------------------------------- #
# The comparison
# --------------------------------------------------------------------------- #

def _more_less(value: float, unit: str = "", money: bool = False) -> str:
    """A signed difference as words: ``$996 more``, ``953 fewer miles``-style callers pass the unit."""
    amount = abs(value)
    shown = f"${amount:,.0f}" if money else f"{amount:,.0f}"
    suffix = f" {unit}" if unit else ""
    return f"{shown}{suffix} {'more' if value > 0 else 'less'}" if value else f"the same{suffix}"


def _trips(rows: list[dict]) -> list[dict]:
    """Routes, fill, miles and stops per trip band, for rows that could be priced."""
    out = []
    for low, high, label in TRIP_BANDS:
        in_band = [row for row in rows if row["_price"] is not None and low <= row["_price"].miles < high]
        filled = [row for row in in_band if row["fill"] is not None]
        out.append({
            "band": label, "routes": len(in_band),
            "avg_fill": round(sum(row["fill"] for row in filled) / len(filled), 4) if filled else None,
            "miles": round(sum(row["_price"].miles for row in in_band)),
            "avg_stops": round(sum(row["stops"] for row in in_band) / len(in_band), 1) if in_band else None,
            "cube": sum(row["cube"] for row in in_band),
        })
    return out


def _readout(facts: dict) -> list[dict]:
    """Plain sentences for the page, each with the questions that decide it when there are any."""
    lines: list[dict] = []
    pro, plan, loading, cost = facts["legacy_router"], facts["plan"], facts["loading"], facts["cost"]
    gap = plan["routes"] - pro["routes"]
    lines.append({"text": (
        f"Legacy Router planned {_plural(pro['routes'], 'route')} for {pro['cube']:,} cube and the plan has "
        f"{_plural(plan['routes'], 'route')} for {plan['cube']:,}"
        + (f": {abs(gap)} {'more' if gap > 0 else 'fewer'} {'route' if abs(gap) == 1 else 'routes'} in the plan." if gap else ": the same number.")
    )})

    if pro["avg_fill"] is not None and plan["avg_fill"] is not None:
        lighter = plan["avg_fill"] < pro["avg_fill"]
        unrated = pro["routes"] - pro["rated_routes"]
        left_out = (
            f" {_plural(unrated, 'route')} on a trailer the reference does not rate {'is' if unrated == 1 else 'are'} left out "
            "of these averages."
            if unrated else ""
        )
        lines.append({"text": (
            f"the legacy router's trucks carry {pro['avg_cube']:,} cube on average ({pro['avg_fill']:.0%} of the {loading['rating_cube']:,} "
            f"rating) and the plan's {plan['avg_cube']:,} ({plan['avg_fill']:.0%}): the plan loads its trucks "
            f"{abs(pro['avg_fill'] - plan['avg_fill']) / max(pro['avg_fill'], 1e-9):.0%} {'lighter' if lighter else 'heavier'}. "
            f"At the legacy router's average load the plan's freight would need about {loading['routes_at_legacy_router_fill']:.0f} routes."
            + left_out
        )})
    if pro["over_rating"]:
        lines.append({"text": (
            f"{pro['over_rating']} of the legacy router's {pro['routes']} routes carry more than the {loading['rating_cube']:,} cube the plan "
            f"treats as a limit (the most {pro['max_cube']:,}); the plan has {plan['over_rating']}."
        ), "question_ids": ["DEN-R10"]})

    trips = facts["trips"]
    if cost["available"]:
        extra = cost["difference"]["miles"]
        worst = max(trips, key=lambda band: band["plan"]["miles"] - band["legacy_router"]["miles"])
        band_gap = worst["plan"]["miles"] - worst["legacy_router"]["miles"]
        if extra > 0 and band_gap > 0 and worst["plan"]["avg_fill"] is not None and worst["legacy_router"]["avg_fill"] is not None:
            share = band_gap / extra
            if share >= 1:
                # The plan drives less on other trips, so this band alone is all of the net extra and more.
                lead = "All of the extra driving is on trips of"
                ending = f"{band_gap:,} miles more there" + (f", against {extra:,} more in all" if band_gap > extra else "") + "."
            else:
                lead = "Most of the extra driving is on trips of" if share >= 0.5 else "The largest share of the extra driving is on trips of"
                ending = f"{share:.0%} of the extra miles."
            fuller = worst["legacy_router"]["avg_fill"] > worst["plan"]["avg_fill"]
            far = (
                " Legacy Router fills its far trucks with parts of nearby stores."
                if worst["band"] == TRIP_BANDS[-1][2] and fuller and facts["splits"]["legacy_router"] else ""
            )
            lines.append({"text": (
                f"{lead} {worst['band']}: Legacy Router runs {_plural(worst['legacy_router']['routes'], 'route')} there "
                f"{worst['legacy_router']['avg_fill']:.0%} full ({worst['legacy_router']['miles']:,} miles) and the plan "
                f"{_plural(worst['plan']['routes'], 'route')} {worst['plan']['avg_fill']:.0%} full ({worst['plan']['miles']:,} miles), "
                f"{ending}{far}"
            ), "question_ids": [SPLIT_QUESTION]})

    limits = facts["limits"]
    if limits["loads_flagged"]:
        words = {
            "CUBE_OVER_CAPACITY": "past the cube rating", "WEIGHT_OVER_CAPACITY": "past a weight limit",
            "MAX_STOPS_EXCEEDED": "over the stop limit", "FROZEN_BULKHEAD_PALLETS": "with too many Frozen pallets on a shared trailer",
            "NO_TRAILER_RATING": "on a trailer the reference does not rate",
        }
        found = ", ".join(f"{count} {words.get(code, code.lower())}" for code, count in limits["finding_counts"].items())
        questions = list(dict.fromkeys(QUESTION_FOR_CODE[code] for code in limits["finding_counts"] if code in QUESTION_FOR_CODE))
        lines.append({"text": (
            f"{limits['loads_flagged']} of the legacy router's {pro['routes']} routes break a limit the plan enforces, so the plan "
            f"cannot repeat them. Findings: {found}."
        ), "question_ids": questions})
    else:
        lines.append({"text": f"None of the legacy router's {pro['routes']} routes breaks a limit the plan enforces."})

    splits = facts["splits"]
    if splits["legacy_router"] or splits["plan"]:
        lines.append({"text": (
            f"Legacy Router delivers {_plural(len(splits['legacy_router']), 'store')} from more than one route "
            f"({_plural(pro['extra_stops'], 'extra stop')}); the plan splits {len(splits['plan'])} "
            f"({_plural(plan['extra_stops'], 'extra stop')})."
        ), "question_ids": [SPLIT_QUESTION]})

    unknown = facts["unknown_stores"]
    if unknown:
        shown = _listed(unknown)
        lines.append({"text": (
            f"{_plural(len(unknown), 'store')} in the files {'is' if len(unknown) == 1 else 'are'} not in the plan's matrix "
            f"({shown}), so miles and cost are not compared. Upload the batches this session plans."
        ), "question_ids": [BASIS_QUESTION]})

    if cost["available"]:
        diff, rates = cost["difference"], cost["rates"]
        repeat_text = (
            f", and {rates['repeat_service_minutes']:.0f} for a second delivery to a store another of a side's routes also serves"
            if rates.get("repeat_service_minutes") is not None else ""
        )
        lines.append({"text": (
            f"On one basis, each route a shortest round trip from the DC on the plan's matrix at Denver's rate card "
            f"(${rates['start']:,.2f} a start, ${rates['drive_per_minute']:.2f} a driving minute, "
            f"${rates['stop_per_minute']:.2f} a stop minute for {rates['service_minutes']:.0f} minutes a stop{repeat_text}), "
            f"the legacy router's routes cost ${cost['legacy_router']['total_usd']:,} and the plan's ${cost['plan']['total_usd']:,}: "
            f"{_more_less(diff['total_usd'], money=True)} in the plan ({abs(diff['total_pct']):.1%}). Truck starts are "
            f"{_more_less(diff['starts_usd'], money=True)}, driving {_more_less(diff['driving_usd'], money=True)} and stops "
            f"{_more_less(diff['stops_usd'], money=True)}."
        ), "question_ids": [BASIS_QUESTION]})
        listed = cost.get("listed")
        if listed:
            lines.append({"text": (
                "In the order each file lists its stops, the way Acme Denver said the legacy router's trips may be costed "
                f", the legacy router's routes cost ${listed['legacy_router']['total_usd']:,} and the plan's "
                f"${listed['plan']['total_usd']:,}: {_more_less(listed['difference']['total_usd'], money=True)} in the plan "
                f"({abs(listed['difference']['total_pct']):.1%})."
            ), "question_ids": [BASIS_QUESTION]})
        lines.append({"text": (
            f"The plan drives {_more_less(diff['miles'], 'miles')} ({cost['plan']['miles']:,} against the legacy router's "
            f"{cost['legacy_router']['miles']:,}) and sends {_plural(plan['long_routes'], 'route')} of {LONG_ROUTE_MILES:.0f} miles or more against "
            f"the legacy router's {pro['long_routes']}."
        ), "question_ids": [SPLIT_QUESTION]})
        like = cost.get("like_for_like")
        if like:
            parts = []
            if like["only_in_plan"]:
                only_cross = like["crossdock_only"]
                extra_count, cross_count = len(like["only_in_plan"]), len(only_cross)
                if not only_cross:
                    why = ""
                elif cross_count == extra_count:
                    why = "; it has only GR50 cross-dock freight" if extra_count == 1 else "; all have only GR50 cross-dock freight"
                else:
                    why = f"; {cross_count} of them {'has' if cross_count == 1 else 'have'} only GR50 cross-dock freight"
                parts.append(
                    f"the plan serves {_plural(extra_count, 'store')} the files do not "
                    f"({like['only_in_plan_cube']:,} cube{why})"
                )
            if like["only_in_legacy_router"]:
                parts.append(
                    f"the files serve {_plural(len(like['only_in_legacy_router']), 'store')} the plan does not "
                    f"({like['only_in_legacy_router_cube']:,} cube)"
                )
            lines.append({"text": (
                f"On the stores both sides carry ({'; '.join(parts)}), the legacy router's routes cost "
                f"${like['legacy_router']['total_usd']:,} and the plan's ${like['plan']['total_usd']:,}: "
                f"{_more_less(like['difference']['total_usd'], money=True)} in the plan ({abs(like['difference']['total_pct']):.1%}). "
                "Each route is priced again without the stores only one side serves and no route is re-planned, so this is a "
                "yardstick for the shared stores, not a plan made without the others."
            ), "question_ids": [CROSSDOCK_QUESTION] if like["crossdock_only"] else [BASIS_QUESTION]})
    hours = facts["hours"]
    if hours["legacy_router"] is not None and hours["plan"] is not None:
        lines.append({"text": (
            f"Routes that need a layover (past {DRIVE_HOURS:.0f} hours driving or {DUTY_HOURS:.0f} on duty, or serving an "
            f"always-lay-over store): Legacy Router {hours['legacy_router']}, the plan {hours['plan']}. Layover nights are not in "
            "either cost."
        ), "question_ids": [LAYOVER_QUESTION]})

    freight = facts["freight"]
    if not freight["same"]:
        extras = []
        if freight["only_in_plan"]:
            extras.append(
                f"the plan has {_plural(len(freight['only_in_plan']), 'store')} the files do not "
                f"({freight['only_in_plan_cube']:,} cube)"
            )
        if freight["only_in_legacy_router"]:
            extras.append(
                f"the files have {_plural(len(freight['only_in_legacy_router']), 'store')} the plan does not "
                f"({freight['only_in_legacy_router_cube']:,} cube)"
            )
        differing = freight["stores_that_differ"]
        if differing:
            extras.append(
                f"{_plural(len(differing), 'store')} {'carries' if len(differing) == 1 else 'carry'} a different cube in the two "
                f"({_listed(differing)}; {freight['differing_cube']:,} cube apart)"
            )
        lines.append({"text": (
            "The files and the plan do not carry the same freight "
            f"({freight['legacy_router_cube']:,} cube and {freight['legacy_router_weight_lbs']:,} lb against {freight['plan_cube']:,} cube and "
            f"{freight['plan_weight_lbs']:,} lb"
            + (f"; {'; '.join(extras)}" if extras else "")
            + "), so read the comparison with care. A Grocery or Mix batch may carry Frozen that the plan's session holds "
              "on its own board."
        ), "question_ids": [BASIS_QUESTION]})
    return lines


def compare_denver(summaries: Sequence[RoutedSummary], *, plan, bundle, locations, matrix) -> dict:
    """Set the legacy router's Denver routes (one summary per batch file) against a finished plan."""
    by_code = {location.location_code: location for location in locations}
    profile = profile_for_bundle(bundle)
    card = DC_MINUTE_RATE_CARDS[profile.cost_center]
    depot_code = getattr(getattr(plan, "depot", None), "location_code", None)
    pricer = TourPricer(
        matrix, depot_code, drive_per_minute=card.drive_per_minute, non_drive_per_minute=card.non_drive_per_minute,
        fixed_per_trip=card.fixed_per_trip, service_minutes=profile.service_minutes,
        repeat_service_minutes=profile.repeat_delivery_minutes,
    )
    layover = frozenset(profile.store_layover_rule.stores) if profile.store_layover_rule else frozenset()
    limits = _Limits(bundle, by_code)

    routes = [route for summary in summaries for route in summary.routes]
    pro_rows = _legacy_router_rows(routes, limits, pricer, layover)
    plan_rows = _plan_rows(plan, limits, pricer, layover)
    rating = limits.cube_cap(1)
    pro, mine = _side(pro_rows, rating), _side(plan_rows, rating)

    pro_cost, plan_cost = _cost(pro_rows), _cost(plan_rows)
    cost: dict = {
        "basis": "Each route, the legacy router's and the plan's, is the shortest round trip (by driving minutes) from the DC through "
                 "its stores on the plan's matrix at Denver's rate card. Layover nights, waiting, delivery windows and relay "
                 "legs are left out of both sides. 'listed' prices each route with its stores in the order the file (or the "
                 "plan) visits them instead, the basis Acme Denver approved for costing the legacy router's trips."
                 + (
                     f" On both sides a second delivery to a store another route of that side also serves (the smaller "
                     f"piece) takes {profile.repeat_delivery_minutes:.0f} minutes, not {profile.service_minutes:.0f}."
                     if profile.repeat_delivery_minutes is not None else ""
                 ),
        "available": pro_cost is not None and plan_cost is not None,
        "rates": {
            "start": card.fixed_per_trip, "drive_per_minute": card.drive_per_minute,
            "stop_per_minute": card.non_drive_per_minute, "service_minutes": float(profile.service_minutes),
            "repeat_service_minutes": profile.repeat_delivery_minutes,
        },
        "legacy_router": pro_cost, "plan": plan_cost, "plan_reported_usd": round(float(plan.total_cost_usd)),
        "plan_reported_miles": round(float(plan.total_miles)),
    }
    if cost["available"]:
        diff = {key: plan_cost[key] - pro_cost[key] for key in ("starts_usd", "driving_usd", "stops_usd", "total_usd", "miles", "driving_hours")}
        diff["total_pct"] = _share(diff["total_usd"], pro_cost["total_usd"])
        cost["difference"] = diff
        cost["per_100_cube"] = {
            "legacy_router": round(100 * _share(pro_cost["total_usd"], pro["cube"]), 2),
            "plan": round(100 * _share(plan_cost["total_usd"], mine["cube"]), 2),
        }
        pro_listed, plan_listed = _cost(pro_rows, "_listed"), _cost(plan_rows, "_listed")
        if pro_listed is not None and plan_listed is not None:
            listed_total = plan_listed["total_usd"] - pro_listed["total_usd"]
            cost["listed"] = {
                "legacy_router": pro_listed, "plan": plan_listed,
                "difference": {
                    "total_usd": listed_total, "miles": plan_listed["miles"] - pro_listed["miles"],
                    "total_pct": _share(listed_total, pro_listed["total_usd"]),
                },
            }

    bands = [
        {"band": label,
         "legacy_router": sum(1 for row in pro_rows if row["fill"] is not None and low <= row["fill"] < high),
         "plan": sum(1 for row in plan_rows if row["fill"] is not None and low <= row["fill"] < high)}
        for low, high, label in FILL_BANDS
    ]
    pro_avg = pro["avg_cube"]
    loading = {
        "rating_cube": pro["rating_cube"], "bands": bands,
        "routes_at_legacy_router_fill": (mine["cube"] / pro_avg) if pro_avg else 0.0,
        "cube_above_rating": round(sum(max(0.0, row["cube"] - row["_cap"]) for row in pro_rows if row["_cap"])),
    }

    flagged = [row for row in pro_rows if row["findings"]]
    finding_counts = Counter(finding["code"] for row in pro_rows for finding in row["findings"])

    plan_sets = {tuple(sorted(row["stores"])): row["route"] for row in plan_rows}
    exact = [{"route": row["route"], "plan_route": plan_sets[tuple(sorted(row["stores"]))]}
             for row in pro_rows if tuple(sorted(row["stores"])) in plan_sets]

    pro_codes, plan_codes = {c for row in pro_rows for c in row["stores"]}, {c for row in plan_rows for c in row["stores"]}
    pro_freight = _store_freight(
        (stop.location_code, float(stop.cube or 0), float(stop.weight or 0))
        for route in routes for stop in route.stops if stop.location_code
    )
    plan_freight = _store_freight(
        (stop.location_code, float(stop.cube_delivered), float(stop.weight_delivered_lbs))
        for route in plan.routes for stop in route.stops
    )
    pro_cube, pro_weight = round(sum(v[0] for v in pro_freight.values())), round(sum(v[1] for v in pro_freight.values()))
    plan_cube, plan_weight = round(sum(v[0] for v in plan_freight.values())), round(sum(v[1] for v in plan_freight.values()))
    only_legacy_router, only_plan = sorted(pro_codes - plan_codes), sorted(plan_codes - pro_codes)
    only_legacy_router_cube = round(sum(pro_freight[code][0] for code in only_legacy_router))
    only_plan_cube = round(sum(plan_freight[code][0] for code in only_plan))
    differing = sorted(
        code for code in pro_codes & plan_codes
        if abs(pro_freight[code][0] - plan_freight[code][0]) > max(5.0, FREIGHT_TOLERANCE * max(pro_freight[code][0], plan_freight[code][0]))
    )
    differing_cube = round(sum(abs(pro_freight[code][0] - plan_freight[code][0]) for code in differing))
    cube_tolerance = max(5, FREIGHT_TOLERANCE * max(pro_cube, plan_cube))
    # A store only one side has, or one that carries a different cube, matters by the freight involved: a few small
    # stores are not a different board, but two boards with equal totals and different stores are.
    same_freight = (
        only_legacy_router_cube + only_plan_cube <= cube_tolerance
        and differing_cube <= cube_tolerance
        and abs(pro_cube - plan_cube) <= cube_tolerance
        and abs(pro_weight - plan_weight) <= max(50, FREIGHT_TOLERANCE * max(pro_weight, plan_weight))
    )

    pro_trips, plan_trips = _trips(pro_rows), _trips(plan_rows)
    trips = [{"band": p["band"], "legacy_router": p, "plan": q} for p, q in zip(pro_trips, plan_trips)]

    # When one side serves stores the other does not, the headline difference is partly those stores. Both sides are
    # priced again on the stores they share, each route's remaining stores in their shortest round trip. No route is
    # re-planned, so this is a yardstick for the shared stores and not a plan made without the others.
    if cost["available"] and (only_plan or only_legacy_router):
        pro_like = _cost(_trimmed(pro_rows, set(only_legacy_router), pricer))
        plan_like = _cost(_trimmed(plan_rows, set(only_plan), pricer))
        if pro_like is not None and plan_like is not None:
            like_total = plan_like["total_usd"] - pro_like["total_usd"]
            cost["like_for_like"] = {
                "only_in_plan": only_plan, "only_in_plan_cube": only_plan_cube,
                "only_in_legacy_router": only_legacy_router, "only_in_legacy_router_cube": only_legacy_router_cube,
                "crossdock_only": _crossdock_only_stores(plan, only_plan),
                "legacy_router": pro_like, "plan": plan_like,
                "difference": {
                    "total_usd": like_total, "miles": plan_like["miles"] - pro_like["miles"],
                    "total_pct": _share(like_total, pro_like["total_usd"]),
                },
            }

    facts = {
        "dc": "denver",
        "files": [
            {"name": summary.title, "batch": summary.routes[0].batch if summary.routes else None, "routes": len(summary.routes),
             "stores": len(summary.store_codes), "cube": round(sum(r.total_cube or 0 for r in summary.routes))}
            for summary in summaries
        ],
        "legacy_router": pro, "plan": mine, "loading": loading, "trips": trips, "cost": cost,
        "limits": {
            "loads_flagged": len(flagged), "finding_counts": dict(finding_counts),
            "combo_routes": sum(1 for route in routes if "combo" in (route.notes or "").lower()),
        },
        "splits": {"legacy_router": _split_stores(pro_rows), "plan": _split_stores(plan_rows)},
        "exact": {"count": len(exact), "loads": exact},
        "hours": {"legacy_router": pro["layover_routes"], "plan": mine["layover_routes"]},
        "freight": {
            "legacy_router_cube": pro_cube, "plan_cube": plan_cube, "legacy_router_weight_lbs": pro_weight, "plan_weight_lbs": plan_weight,
            "only_in_legacy_router": only_legacy_router, "only_in_plan": only_plan, "stores_that_differ": differing, "same": same_freight,
            "only_in_legacy_router_cube": only_legacy_router_cube, "only_in_plan_cube": only_plan_cube, "differing_cube": differing_cube,
        },
        "unknown_stores": sorted({code for row in pro_rows for code in row["stores"] if not pricer.knows(code)}),
        "loads": [{k: v for k, v in row.items() if not k.startswith("_")} for row in pro_rows],
        "plan_routes": [{k: v for k, v in row.items() if not k.startswith("_")} for row in plan_rows],
        "questions": {code: question for code, question in QUESTION_FOR_CODE.items() if code in finding_counts},
    }
    facts["readout"] = _readout(facts)
    return facts
