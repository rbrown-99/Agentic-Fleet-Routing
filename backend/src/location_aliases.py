"""Destination codes the customer confirmed as duplicates of another code.

Operating policy: "22933 is a duplicate and can be omitted
from the data. 22940 is a donation that is treated as a normal store stop."
The reference workbook still lists both codes with the same name and
coordinates, so a board line for 22933 is routed as 22940 and 22933 is
removed from the session's location table. The source files are unchanged.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Sequence

from .models import Location, Order

CONFIRMED_DUPLICATE_CODES: dict[str, dict[str, dict[str, str]]] = {
    "slc": {
        "22933": {
            "keep": "22940",
            "confirmed_by": "Acme",
            "confirmed_on": "2026-09-24",
            "question_id": "SLC-R20",
        },
    },
}
_SAME_PLACE_MILES = 2.0


def _name_key(location: Location) -> str:
    return " ".join((location.location_name or "").casefold().split())


def _miles_apart(a: Location, b: Location) -> float:
    lat_miles = (a.latitude - b.latitude) * 69.0
    lon_miles = (a.longitude - b.longitude) * 69.0 * math.cos(math.radians(a.latitude))
    return math.hypot(lat_miles, lon_miles)


def remap_orders(orders: Sequence[Order], aliases: dict[str, str]) -> tuple[list[Order], Counter]:
    """Point order lines at the kept code; returns the orders and moves per code."""
    moved: Counter = Counter()
    if not aliases:
        return list(orders), moved
    remapped: list[Order] = []
    for order in orders:
        update: dict[str, str] = {}
        if order.location_code in aliases:
            update["location_code"] = aliases[order.location_code]
            moved[order.location_code] += 1
        if order.cross_dock_for and order.cross_dock_for in aliases:
            update["cross_dock_for"] = aliases[order.cross_dock_for]
        remapped.append(order.model_copy(update=update) if update else order)
    return remapped, moved


def apply_confirmed_aliases(
    orders: Sequence[Order],
    locations: Sequence[Location],
    profile_id: str = "slc",
) -> tuple[list[Order], list[Location], dict[str, str], list[str]]:
    """Fold confirmed duplicate codes into the code the customer kept.

    Applies only when both codes are in the location table with the same
    name within two miles, so a reused or corrected code is never merged.
    Returns (orders, locations, applied aliases, notes).
    """
    by_code = {location.location_code: location for location in locations}
    applied: dict[str, str] = {}
    notes: list[str] = []
    for duplicate, rule in (CONFIRMED_DUPLICATE_CODES.get(profile_id) or {}).items():
        keep = rule["keep"]
        dup_location = by_code.get(duplicate)
        keep_location = by_code.get(keep)
        if dup_location is None or keep_location is None:
            continue
        if (
            _name_key(dup_location) != _name_key(keep_location)
            or _miles_apart(dup_location, keep_location) > _SAME_PLACE_MILES
        ):
            notes.append(
                f"Destination {duplicate} was confirmed as a duplicate of {keep} "
                f"({rule['confirmed_by']}, {rule['confirmed_on']}), but the reference now "
                "shows a different name or location, so both codes were kept. Review "
                "the reference before release."
            )
            continue
        applied[duplicate] = keep
    if not applied:
        return list(orders), list(locations), applied, notes
    remapped, moved = remap_orders(orders, applied)
    kept_locations = [location for location in locations if location.location_code not in applied]
    for duplicate, keep in applied.items():
        if moved[duplicate]:
            rule = CONFIRMED_DUPLICATE_CODES[profile_id][duplicate]
            notes.append(
                f"Destination {duplicate} is a duplicate of {keep} ({rule['confirmed_by']}, "
                f"{rule['confirmed_on']}, {rule['question_id']}): routed "
                f"{moved[duplicate]} line{'s' if moved[duplicate] != 1 else ''} as {keep}."
            )
    return remapped, kept_locations, applied, notes
