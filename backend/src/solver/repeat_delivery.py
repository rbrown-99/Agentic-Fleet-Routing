"""A second delivery to a store another route of the plan also serves takes less time (Acme Denver).

Acme Denver answered in fleet operating policy that a second delivery takes less than a first one, "Four pallets would
typically take 20 minutes to unload", and that stores are split to fill trucks, not because a store needs it. The pilot
prices the smaller piece of a store split between routes at ``DcProfile.repeat_delivery_minutes`` instead of the DC's
standard minutes per delivery.

The solve plans every piece at the standard time, because which piece is the second one is only known once the routes
are made, so this runs on the finished plan: it shortens the repeat stops, moves the stops after each one earlier,
shortens the route and prices it again. Running it twice changes nothing, and a stop that stopped being a repeat (a
manual move put both pieces on one route) goes back to the standard time. The smaller piece is the repeat; between two
equal pieces the one on the later route is.
"""
from __future__ import annotations

from typing import Sequence

from ..models import CostBreakdown, Route
from ..models.route import CostLine
from .constraint_encoder import trailer_lengths_ft
from .cost_model import Rates, route_cost_breakdown, route_drive_minutes


def _visits(routes: Sequence[Route]) -> dict[str, list[tuple[Route, object]]]:
    by_store: dict[str, list[tuple[Route, object]]] = {}
    for route in routes:
        for stop in route.stops:
            by_store.setdefault(stop.location_code, []).append((route, stop))
    return by_store


def mark_repeat_deliveries(routes: Sequence[Route], minutes: float | None) -> int:
    """Set ``service_minutes`` on each store's second and later deliveries and clear it everywhere else.

    A repeat is a stop of a store on a route other than the one that carries its biggest piece: two pieces of a store
    on one route are one delivery. Returns how many stops are repeats.
    """
    for route in routes:
        for stop in route.stops:
            stop.service_minutes = None
    if minutes is None:
        return 0
    repeats = 0
    for visits in _visits(routes).values():
        if len({id(route) for route, _stop in visits}) < 2:
            continue
        # The main delivery is the biggest piece; on a tie the earlier route keeps it.
        main = max(range(len(visits)), key=lambda i: (visits[i][1].cube_delivered, -i))
        main_route = visits[main][0]
        for route, stop in visits:
            if route is not main_route:
                stop.service_minutes = float(minutes)
                repeats += 1
    return repeats


def _retime(route: Route, standard: float, rates: Rates) -> float:
    """Re-time one route to its stops' own service minutes; returns the minutes the route gained (negative: lost).

    A route the solver stamped counts each stop's own service before its arrival stamp (``stamp_lead_minutes``), so a
    shorter delivery also moves that stop's own arrival stamp; on a route stamped on the real clock only the stops
    after it move.
    """
    lead = bool(getattr(route, "stop_times_include_service", False))
    saved = 0.0
    for stop in route.stops:
        current = stop.departure_minutes_from_start - stop.arrival_minutes_from_start
        target = float(stop.service_minutes) if stop.service_minutes is not None else standard
        gain = current - target
        stop.arrival_minutes_from_start = round(stop.arrival_minutes_from_start - saved - (gain if lead else 0.0), 1)
        stop.departure_minutes_from_start = round(stop.arrival_minutes_from_start + target, 1)
        if stop.window_close_minutes is not None:
            stop.window_margin_minutes = round(stop.window_close_minutes - stop.arrival_minutes_from_start, 1)
            stop.on_time = stop.arrival_minutes_from_start <= stop.window_close_minutes
        saved += gain
    if abs(saved) < 1e-9:
        return 0.0
    minutes = max(0.0, route.total_minutes - saved)
    route.total_minutes = minutes if rates.minute_card is not None else round(minutes, 1)
    lines, total = route_cost_breakdown(
        total_miles=route.total_miles, total_minutes=route.total_minutes, drive_minutes=route_drive_minutes(route),
        n_stops=len(route.stops), is_combo=trailer_lengths_ft(route.trailer_config)[1], rates=rates,
    )
    route.estimated_cost_usd = round(total, 2)
    route.cost_breakdown = CostBreakdown(lines=[CostLine(**line) for line in lines], total=total)
    route.on_time = all(stop.on_time for stop in route.stops)
    return saved


def apply_repeat_deliveries(routes: Sequence[Route], profile, standard_minutes: float, rates: Rates) -> str | None:
    """Price each store's repeat deliveries at the DC's repeat minutes. Returns a plan note, or None when nothing changed."""
    minutes = getattr(profile, "repeat_delivery_minutes", None)
    if minutes is None or float(minutes) >= standard_minutes:
        return None
    repeats = mark_repeat_deliveries(routes, float(minutes))
    cost_before = sum(route.estimated_cost_usd for route in routes)
    saved = 0.0
    changed = 0
    for route in routes:
        gained = _retime(route, float(standard_minutes), rates)
        if gained:
            changed += 1
            saved += gained
    if not changed:
        return None
    cost_after = sum(route.estimated_cost_usd for route in routes)
    if not repeats:
        return None
    return (
        f"A second delivery to a store another route also serves is priced at {float(minutes):.0f} minutes, not "
        f"{standard_minutes:.0f} (Acme Denver): {repeats} repeat "
        f"{'delivery' if repeats == 1 else 'deliveries'} on {changed} {'route' if changed == 1 else 'routes'}, "
        f"{saved / 60.0:.1f} hours and ${cost_before - cost_after:,.0f} off the plan. The solve plans each piece at "
        f"{standard_minutes:.0f} minutes."
    )
