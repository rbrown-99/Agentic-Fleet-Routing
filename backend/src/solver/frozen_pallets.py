"""Frozen pallets on a trailer that also carries Grocery or Fresh.

Acme Denver: "A bulkhead can only be placed if there are 22 frozen pallets or fewer
on a trailer. If there are 23 or more frozen pallets on a trailer the roll-up door of the
trailer will strike the bulkhead, preventing the bulkhead from being placed or preventing
the door from opening fully." and "If a load has 23 or more frozen pallets it must run as a
frozen only trailer." Frozen only rides in the nose behind the bulkhead, so the limit
applies to a route that carries other freight with it; a Frozen-only route has no bulkhead.

A line carries the board's own pallet count when it has one. Without it the pallets are
estimated from the cube: the Frozen boards Denver sent for 10/23 and 10/29 run 66 to 67
cube a pallet, and 28 pallets fill a Frozen-only 53' by cube.
"""
from __future__ import annotations

from ..models import Route

FROZEN = "FREEZER_0F"
FROZEN_CUBE_PER_PALLET = 67.0


def frozen_pallets(route: Route) -> float:
    """Frozen pallets on the route: the boards' count where a line has one, else the cube over 67."""
    total = 0.0
    for stop in route.stops:
        for line in stop.orders:
            if line.temperature_group != FROZEN:
                continue
            total += line.pallets if line.pallets is not None else line.cube / FROZEN_CUBE_PER_PALLET
    return total


def shares_trailer_with_other_freight(route: Route) -> bool:
    """Whether Frozen rides with Grocery or Fresh on this route, so it needs the bulkhead."""
    temperatures = {line.temperature_group for stop in route.stops for line in stop.orders}
    return FROZEN in temperatures and bool(temperatures - {FROZEN})


def over_bulkhead_limit(route: Route, limit: int) -> bool:
    """A route that carries Frozen with other freight and more Frozen than a bulkhead allows."""
    return shares_trailer_with_other_freight(route) and frozen_pallets(route) > limit + 1e-6
