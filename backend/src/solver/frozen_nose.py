"""Frozen rides in the nose of the trailer.

Denver: "Frozen pallets can only be loaded in the nose of the trailer. When
grocery or mix shares the load with frozen product for multiple stops, the
frozen deliveries will require extra stops and cannot be loaded in-line with
their grocery or mix product." Their example is a route with 1681 and 2810, both
with mix and frozen: 1681's mix, then 2810's mix, then 2810's frozen from behind
the bulkhead, "then a 3rd stop is added to return to 1681 to deliver their
frozen product because the frozen product is loaded in reverse sequence of the
mix product."

The pilot's solve still delivers a store's Frozen with its Grocery or Mix, so a
plan shows fewer stops than the driver makes. This module reads a finished route
the way the driver has to run it and says what that costs: which Frozen
deliveries wait for a return stop, and the miles, minutes and cost of those
stops. It is a planning estimate. It never changes a route or its cost.

How a route runs once Frozen is only in the nose:

* The Grocery and Mix are delivered in the planned order, so the nose stays
  closed until the last stop that has any of it (L).
* The Frozen for L, and for every stop planned after L (they carry only Frozen),
  comes out in the regular visits.
* The Frozen for a stop planned before L is delivered after L, in reverse of the
  planned order. A stop that also took Grocery or Mix is visited a second time
  (an extra stop); a stop that took only Frozen is visited once, after L.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..models import Route
from .cost_matrix import AVG_TRUCK_SPEED_MPH, ROAD_FACTOR, _haversine_miles
from .cost_model import route_cost

FROZEN = "FREEZER_0F"
_LABELS = {"AMBIENT": "Grocery", "COOLER_34_38F": "Fresh"}
# A return that arrives later than this after its window closes is reported.
LATE_TOLERANCE_MINUTES = 0.5


@dataclass(frozen=True)
class FrozenNoseRoute:
    route_id: str
    plan_stops: tuple[str, ...]
    visits: tuple[str, ...]  # the order the driver runs them
    returns: tuple[str, ...]  # Frozen deliveries made after the last Grocery or Mix stop
    return_stops: tuple[str, ...]  # stops visited a second time (also took Grocery or Mix)
    frozen_only_moved: tuple[str, ...]  # Frozen-only stops planned before the last Grocery or Mix stop
    last_non_frozen_stop: str  # L: the Frozen for this stop comes out with its Grocery or Mix
    non_frozen_kinds: tuple[str, ...]
    extra_stops: int
    extra_miles: float
    extra_minutes: float
    extra_cost: float | None
    late_returns: tuple[tuple[str, float], ...] = field(default_factory=tuple)  # (store, minutes past close)
    estimated_legs: int = 0  # legs the plan's matrix did not cover (great-circle estimate)
    run_drive_minutes: float = 0.0
    run_duty_minutes: float = 0.0

    @property
    def sequence_only(self) -> bool:
        """Only the order changes: no return stop and no store reached after its window."""
        return not self.return_stops and not self.late_returns

    def forces_layover(self, solo_drive_hours: float = 11.0, solo_duty_hours: float = 14.0) -> bool:
        """True when delivering Frozen from the nose pushes the full tour past solo driving or duty hours."""
        return (
            self.run_drive_minutes / 60.0 > solo_drive_hours + 1e-6
            or self.run_duty_minutes / 60.0 > solo_duty_hours + 1e-6
        )


def _freight(stop) -> tuple[bool, bool, set[str]]:
    """(delivers Frozen, delivers anything else, the temperature groups of the rest)."""
    groups = {line.temperature_group for line in stop.orders}
    others = groups - {FROZEN}
    return FROZEN in groups, bool(others), others


def frozen_nose_order(stops) -> tuple[list[int], int] | None:
    """The planned indexes whose Frozen waits for a return, in the order the
    driver delivers it, and the index of the last stop with Grocery or Mix.

    None when Frozen does not share the trailer with anything else, or when every
    Frozen delivery falls at or after the last Grocery or Mix stop.
    """
    flags = [_freight(stop) for stop in stops]
    non_frozen = [index for index, (_, other, _) in enumerate(flags) if other]
    if not non_frozen or not any(frozen for frozen, _, _ in flags):
        return None
    last = non_frozen[-1]
    waiting = [index for index in range(last - 1, -1, -1) if flags[index][0]]
    return (waiting, last) if waiting else None


class _Legs:
    """Road miles and minutes from the plan's matrix, great-circle where it has none."""

    def __init__(self, matrix) -> None:
        self.matrix = matrix
        codes = getattr(matrix, "location_codes", None) or []
        self.index = {code: position for position, code in enumerate(codes)}
        self.estimated = 0

    def __call__(self, a, b) -> tuple[float, float]:
        first = self.index.get(getattr(a, "location_code", None))
        second = self.index.get(getattr(b, "location_code", None))
        if first is not None and second is not None:
            return (
                float(self.matrix.distances_miles[first][second]),
                float(self.matrix.times_minutes[first][second]),
            )
        self.estimated += 1
        miles = _haversine_miles(a, b) * ROAD_FACTOR
        return miles, miles / AVG_TRUCK_SPEED_MPH * 60.0


def assess_frozen_nose(
    route: Route,
    depot,
    locations_by_code: dict,
    *,
    matrix=None,
    rates=None,
    service_minutes: float = 30.0,
) -> FrozenNoseRoute | None:
    """What the nose rule adds to ``route``, or None when it adds nothing."""
    order = frozen_nose_order(route.stops)
    if order is None or depot is None:
        return None
    waiting, last = order
    stops = list(route.stops)
    flags = [_freight(stop) for stop in stops]
    locations = [locations_by_code.get(stop.location_code) for stop in stops]
    if any(location is None for location in locations):
        return None

    first_pass = [index for index in range(last) if flags[index][1]] + list(range(last, len(stops)))
    visits = first_pass + waiting
    legs = _Legs(matrix)

    def tour(sequence: list[int]) -> tuple[float, float, list[float]]:
        miles = minutes = 0.0
        arrivals: list[float] = []
        previous = depot
        for index in sequence:
            leg_miles, leg_minutes = legs(previous, locations[index])
            miles += leg_miles
            minutes += leg_minutes
            arrivals.append(minutes)
            minutes += service_minutes
            previous = locations[index]
        leg_miles, leg_minutes = legs(previous, depot)
        return miles + leg_miles, minutes + leg_minutes, arrivals

    plan_miles, plan_minutes, _ = tour(list(range(len(stops))))
    run_miles, run_minutes, run_arrivals = tour(visits)

    cost = None
    if rates is not None:
        def priced(miles: float, minutes: float, count: int) -> float:
            return route_cost(
                total_miles=miles, total_minutes=minutes, n_stops=count, is_combo=False,
                rates=rates, drive_minutes=max(0.0, minutes - service_minutes * count),
            )
        cost = priced(run_miles, run_minutes, len(visits)) - priced(plan_miles, plan_minutes, len(stops))

    start = getattr(route, "departure_minutes", None) or 0.0
    late: list[tuple[str, float]] = []
    for position in range(len(first_pass), len(visits)):
        stop = stops[visits[position]]
        close = stop.window_close_minutes
        if close is None:
            continue
        over = start + run_arrivals[position] - close
        if over > LATE_TOLERANCE_MINUTES:
            late.append((stop.location_code, round(over, 1)))

    kinds = sorted({_LABELS.get(group, group) for _, _, groups in flags for group in groups})
    return FrozenNoseRoute(
        route_id=route.route_id,
        plan_stops=tuple(stop.location_code for stop in stops),
        visits=tuple(stops[index].location_code for index in visits),
        returns=tuple(stops[index].location_code for index in waiting),
        return_stops=tuple(stops[index].location_code for index in waiting if flags[index][1]),
        frozen_only_moved=tuple(stops[index].location_code for index in waiting if not flags[index][1]),
        last_non_frozen_stop=stops[last].location_code,
        non_frozen_kinds=tuple(kinds),
        extra_stops=len(visits) - len(stops),
        extra_miles=round(run_miles - plan_miles, 1),
        extra_minutes=round(run_minutes - plan_minutes, 1),
        extra_cost=None if cost is None else round(cost, 2),
        late_returns=tuple(late),
        estimated_legs=legs.estimated,
        run_drive_minutes=round(max(0.0, run_minutes - service_minutes * len(visits)), 1),
        run_duty_minutes=round(run_minutes, 1),
    )


def _list_text(codes) -> str:
    codes = list(codes)
    return codes[0] if len(codes) == 1 else ", ".join(codes[:-1]) + " and " + codes[-1]


def describe_frozen_nose(result: FrozenNoseRoute) -> str:
    """The finding's text for one route."""
    kinds = " and ".join(result.non_frozen_kinds) or "Grocery or Mix"
    returns = _list_text(result.return_stops) if result.return_stops else ""
    parts = [
        f"{result.route_id} carries Frozen with {kinds}, and Frozen rides only in the nose of the "
        "trailer."
    ]
    if result.return_stops:
        parts.append(
            f"The driver delivers the {kinds} first and the Frozen after the last {kinds} stop "
            f"({result.last_non_frozen_stop}) in reverse order, so {returns} "
            f"{'needs a return stop' if len(result.return_stops) == 1 else 'need return stops'}: "
            f"the plan shows {len(result.plan_stops)} stops and the driver makes {len(result.visits)}."
        )
    if result.frozen_only_moved:
        moved = _list_text(result.frozen_only_moved)
        parts.append(
            f"{moved} take{'s' if len(result.frozen_only_moved) == 1 else ''} only Frozen, so "
            f"{'it is' if len(result.frozen_only_moved) == 1 else 'they are'} delivered after "
            f"{result.last_non_frozen_stop}, not in the planned order."
        )
    if result.sequence_only:
        parts.append(
            "No extra stop is needed and no store is reached after its window closes, so only the "
            "order changes; the solver does not plan that order yet."
        )
        return " ".join(parts)
    extra = [f"{result.extra_miles:+,.0f} mi", f"{result.extra_minutes / 60.0:+.1f} h"]
    if result.extra_cost is not None:
        extra.append(f"{'+' if result.extra_cost >= 0 else '-'}${abs(result.extra_cost):,.0f}")
    parts.append(f"That is about {', '.join(extra)} over the plan.")
    if result.late_returns:
        late = "; ".join(f"{code} {minutes:,.0f} min" for code, minutes in result.late_returns)
        parts.append(f"The delivery after the last {kinds} stop would arrive after the store's window closes: {late}.")
    parts.append(
        "This is a planning estimate and is not in the route cost: the solver does not plan the "
        "return stops yet. A return stop counts toward the five-stop limit."
    )
    return " ".join(parts)


def summarize_frozen_nose(results: list[FrozenNoseRoute]) -> dict:
    """Totals over the routes that need return stops or reach a store late; the
    routes where only the order changes are counted apart."""
    needing = [item for item in results if not item.sequence_only]
    return {
        "routes": len(needing),
        "sequence_only_routes": len(results) - len(needing),
        "extra_stops": sum(item.extra_stops for item in needing),
        "extra_miles": round(sum(item.extra_miles for item in needing), 1),
        "extra_minutes": round(sum(item.extra_minutes for item in needing), 1),
        "extra_cost": round(sum(item.extra_cost or 0.0 for item in needing), 2),
        "late_routes": sum(1 for item in needing if item.late_returns),
    }


def describe_frozen_nose_plan(summary: dict) -> str:
    """The plan-level note, or an empty string when the nose rule changes nothing."""
    routes, sequence_only = summary["routes"], summary.get("sequence_only_routes", 0)
    if not routes and not sequence_only:
        return ""
    lead = "Frozen in the nose: Frozen rides only in the nose of a trailer"
    if not routes:
        return (
            f"{lead}, so {sequence_only} route(s) deliver a Frozen-only store after the Grocery or Mix. "
            "That changes the order and adds no distance or late delivery; the solver does not plan "
            "the order yet."
        )
    text = (
        f"{lead}, so {routes} route(s) that carry it with Grocery or Mix for more than one "
        f"store need {summary['extra_stops']} return stop(s) the plan does not show, about "
        f"{summary['extra_miles']:+,.0f} mi, {summary['extra_minutes'] / 60.0:+.1f} h and "
        f"${summary['extra_cost']:,.0f} (a planning estimate, not in the plan total)"
        + (f", and {summary['late_routes']} of them would reach a store after its window closes" if summary["late_routes"] else "")
        + ". "
    )
    if sequence_only:
        text += (
            f"{sequence_only} more route(s) deliver a Frozen-only store after the Grocery or Mix, "
            "which changes the order and nothing else. "
        )
    return text + "The solver does not plan the return stops yet."
