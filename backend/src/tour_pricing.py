"""Prices a set of stores as a round trip on a plan's own matrix: the one yardstick two plans are compared on.

A plan and the legacy router's routes are measured the same way, so the difference between them is the plan and not the map or
the rate card: each route is the shortest round trip (by driving minutes) from the depot through its stores, priced at
the DC's per-minute rate card with a flat service time at each store and one truck start per route. ``price_in_order``
prices the same stores in a given order instead (the order a file lists them, or a plan visits them), which is how
Acme Denver said the legacy router's trips may be costed. Waiting, layover nights, relay legs and the delivery
windows are left out of both sides; this is a yardstick, not a bill.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

# Held-Karp is exact up to this many stops; beyond it a nearest-neighbour tour is improved by 2-opt.
EXACT_TOUR_STOPS = 10


@dataclass(frozen=True)
class RoutePrice:
    """One route on the shared basis."""

    stores: tuple[str, ...]          # in the order the route was priced
    stops: int
    miles: float
    drive_minutes: float
    start_usd: float
    drive_usd: float
    stop_usd: float
    # Minutes on site over all the route's stops; a repeat delivery takes less than a first one.
    service_minutes: float = 0.0

    @property
    def total_usd(self) -> float:
        return self.start_usd + self.drive_usd + self.stop_usd


def _exact_order(depot: int, stops: Sequence[int], cost: Sequence[Sequence[float]]) -> list[int]:
    count = len(stops)
    unreachable = float("inf")
    best = [[unreachable] * count for _ in range(1 << count)]
    came = [[-1] * count for _ in range(1 << count)]
    for i in range(count):
        best[1 << i][i] = cost[depot][stops[i]]
    for mask in range(1, 1 << count):
        for last in range(count):
            here = best[mask][last]
            if here == unreachable:
                continue
            for nxt in range(count):
                if mask >> nxt & 1:
                    continue
                grown = mask | 1 << nxt
                total = here + cost[stops[last]][stops[nxt]]
                if total < best[grown][nxt]:
                    best[grown][nxt] = total
                    came[grown][nxt] = last
    full = (1 << count) - 1
    last = min(range(count), key=lambda i: best[full][i] + cost[stops[i]][depot])
    order, mask = [], full
    while last != -1:
        order.append(stops[last])
        previous = came[mask][last]
        mask ^= 1 << last
        last = previous
    order.reverse()
    return order


def _heuristic_order(depot: int, stops: Sequence[int], cost: Sequence[Sequence[float]]) -> list[int]:
    remaining, tour, here = list(stops), [], depot
    while remaining:
        nearest = min(remaining, key=lambda stop: cost[here][stop])
        remaining.remove(nearest)
        tour.append(nearest)
        here = nearest
    path = [depot, *tour, depot]
    improved = True
    while improved:
        improved = False
        for i in range(1, len(path) - 2):
            for j in range(i + 1, len(path) - 1):
                before = cost[path[i - 1]][path[i]] + cost[path[j]][path[j + 1]]
                after = cost[path[i - 1]][path[j]] + cost[path[i]][path[j + 1]]
                if after < before - 1e-9:
                    path[i:j + 1] = reversed(path[i:j + 1])
                    improved = True
    return path[1:-1]


def shortest_order(depot: int, stops: Sequence[int], cost: Sequence[Sequence[float]]) -> list[int]:
    """Matrix indexes of ``stops`` in the order of the shortest round trip from ``depot`` by ``cost``."""
    if len(stops) <= 1:
        return list(stops)
    if len(stops) <= EXACT_TOUR_STOPS:
        return _exact_order(depot, stops, cost)
    return _heuristic_order(depot, stops, cost)


def _along(depot: int, order: Iterable[int], table: Sequence[Sequence[float]]) -> float:
    total, here = 0.0, depot
    for stop in order:
        total += table[here][stop]
        here = stop
    return total + table[here][depot]


class TourPricer:
    """Prices store lists on one matrix at one rate card. ``ready`` is False when the matrix cannot answer.

    ``repeat_service_minutes`` is what a repeat delivery takes (a second delivery to a store another route of the same
    side also serves); a caller names the repeat stores of each route, and None prices every stop the same.
    """

    def __init__(self, matrix, depot_code: str | None, *, drive_per_minute: float, non_drive_per_minute: float,
                 fixed_per_trip: float, service_minutes: float, repeat_service_minutes: float | None = None):
        self.distances = getattr(matrix, "distances_miles", None)
        self.minutes = getattr(matrix, "times_minutes", None)
        codes = list(getattr(matrix, "location_codes", None) or [])
        self.index = {code: i for i, code in enumerate(codes)}
        self.depot = self.index.get(depot_code) if depot_code else None
        self.drive_per_minute = float(drive_per_minute)
        self.stop_per_minute = float(non_drive_per_minute)
        self.fixed_per_trip = float(fixed_per_trip)
        self.service_minutes = float(service_minutes)
        self.repeat_service_minutes = None if repeat_service_minutes is None else float(repeat_service_minutes)

    @property
    def ready(self) -> bool:
        return self.distances is not None and self.minutes is not None and self.depot is not None

    def knows(self, code: str) -> bool:
        return code in self.index

    def _priced(self, ordered: Sequence[str], order: Sequence[int], repeats: Iterable[str] = ()) -> RoutePrice:
        drive = _along(self.depot, order, self.minutes)
        miles = _along(self.depot, order, self.distances)
        stops = len(order)
        repeated = 0 if self.repeat_service_minutes is None else len(set(repeats) & set(ordered))
        on_site = (stops - repeated) * self.service_minutes + repeated * (self.repeat_service_minutes or 0.0)
        return RoutePrice(
            stores=tuple(ordered), stops=stops, miles=miles, drive_minutes=drive,
            start_usd=self.fixed_per_trip, drive_usd=drive * self.drive_per_minute,
            stop_usd=on_site * self.stop_per_minute, service_minutes=on_site,
        )

    def price(self, codes: Iterable[str], repeats: Iterable[str] = ()) -> RoutePrice | None:
        """The route's price as its shortest round trip, or None when a store is not in the matrix."""
        if not self.ready:
            return None
        distinct = list(dict.fromkeys(codes))
        if any(code not in self.index for code in distinct):
            return None
        indexes = [self.index[code] for code in distinct]
        order = shortest_order(self.depot, indexes, self.minutes)
        by_index = {self.index[code]: code for code in distinct}
        return self._priced([by_index[i] for i in order], order, repeats)

    def price_in_order(self, codes: Iterable[str], repeats: Iterable[str] = ()) -> RoutePrice | None:
        """The route's price with its stores visited in the order given (a file's listed order, a plan's own order)."""
        if not self.ready:
            return None
        distinct = list(dict.fromkeys(codes))
        if any(code not in self.index for code in distinct):
            return None
        return self._priced(distinct, [self.index[code] for code in distinct], repeats)
