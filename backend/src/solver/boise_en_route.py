"""Boise relay stores delivered on the way, with both trailers at once.

Acme: store 130 "is delivered direct to the store from the Relay Point.
Sundries Driver trip: Sundries->Bliss Relay Point->130->Sundries. Both trailers
delivered at the same time. 165 and 4139 also get delivered on the way to
Boise. 4139 by the SLC driver before they get to Bliss, and 165 by the Sundries
driver before they return to Sundries to do the rest of their deliveries."

So these stores are not delivered on the Sundries driver's trailer-by-trailer
tours. The SLC driver delivers 4139 (Twin Falls) on the way to Bliss, and the
Sundries driver delivers 130 (the Wood River Valley) and 165 (Mountain Home)
between the exchange at Bliss and the yard, each store once with the set
intact. in fleet operating policy Acme added 22940 (Kimberly, about 3 miles
past Twin Falls): "Yes if it is before the Bliss relay point the SLC driver will
deliver." The packaged list names the stores, which driver delivers each, and the
answer each one rests on.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable

from .butte_corridors import _asset_path

BOISE_EN_ROUTE_ASSET = "store_groups/slc-boise-en-route-2026-10-14.json"
SLC_DRIVER = "SLC"
SUNDRIES_DRIVER = "Sundries"
DEFAULT_CITE = "2026-10-09"


@dataclass(frozen=True)
class BoiseEnRoutePolicy:
    policy_version: str
    # Store code -> the driver who delivers it on the way: "SLC" before the
    # exchange at Bliss, "Sundries" after it and before the yard.
    stores: dict[str, str]
    # Store code -> the date and question of the answer that put it on the list.
    cites: dict[str, str] = field(default_factory=dict)


def parse_boise_en_route_policy(raw: dict) -> BoiseEnRoutePolicy:
    stores: dict[str, str] = {}
    cites: dict[str, str] = {}
    for code, entry in (raw.get("stores") or {}).items():
        driver = str((entry or {}).get("driver") or "").strip()
        if driver not in (SLC_DRIVER, SUNDRIES_DRIVER):
            raise ValueError(f"Boise en-route store {code} needs the SLC or the Sundries driver")
        stores[str(code).strip()] = driver
        cites[str(code).strip()] = str((entry or {}).get("cite") or DEFAULT_CITE)
    if not stores:
        raise ValueError("Boise en-route policy lists no stores")
    return BoiseEnRoutePolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"), stores=stores, cites=cites,
    )


@lru_cache(maxsize=1)
def boise_en_route_policy() -> BoiseEnRoutePolicy | None:
    path = _asset_path(BOISE_EN_ROUTE_ASSET)
    if path is None:
        return None
    return parse_boise_en_route_policy(json.loads(path.read_text(encoding="utf-8")))


def apply_boise_en_route(bundle) -> int:
    """Record the stores a Boise relay delivers on the way on the session's
    constraints. Idempotent. Returns how many stores the policy lists."""
    policy = boise_en_route_policy()
    if policy is None:
        return 0
    bundle.boise_en_route_stores = dict(policy.stores)
    bundle.boise_en_route_cites = dict(policy.cites)
    bundle.boise_en_route_version = policy.policy_version
    return len(policy.stores)


def en_route_stores(bundle, stops: Iterable, driver: str) -> list:
    """The stops of a route that ``driver`` delivers on the way, in route order."""
    listed = getattr(bundle, "boise_en_route_stores", None) or {}
    return [stop for stop in stops if listed.get(stop.location_code) == driver]


def en_route_cite(bundle, stops: Iterable) -> str:
    """The answers the stores in ``stops`` rest on, for a plan note, oldest first."""
    cites = getattr(bundle, "boise_en_route_cites", None) or {}
    return "; ".join(sorted({cites.get(stop.location_code, DEFAULT_CITE) for stop in stops}))


def en_route_questions(bundle, stops: Iterable) -> str:
    """The question ids those answers are to, such as ``SLC-R39 and SLC-R45``."""
    cites = getattr(bundle, "boise_en_route_cites", None) or {}
    ids = sorted({cites.get(stop.location_code, DEFAULT_CITE).split(", ")[-1] for stop in stops})
    return " and ".join(ids)
