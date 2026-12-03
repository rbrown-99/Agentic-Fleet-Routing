"""A set of 40s at seven Montana stores when the pup is dropped first.

in fleet operating policy Acme listed fourteen Montana stores that take
48/28 sets only. in fleet operating policy it said seven of them, 2106, 18, 1646, 4040, 3269,
19 and 33, can be routed on a set of 40s "as long as the pup trailer is dropped
off prior to getting off the interstate": put the restricted store in the nose of
the lead, deliver the stores on the way from the lead's tail and the pup, leave
the empty pup at a staging point, and take the lead alone on the restricted
road. the legacy router's October 13 and 14 plans do this on six 40/40 loads, each with the
restricted store last.

The pilot reads the rule as two conditions on a 40/40 route that has one of the
seven stores: the store is delivered after every stop that is not one of the
seven, and all of its freight rides on the lead, so the pup is empty before the
restricted road. The route needs a stop besides the seven, as a set with one
stop is a DSD route and keeps the 76-foot cap. The other seven stores of the
October 6 list (28, 15, 4012, 2013, 832, 39, 4023) are not in the answer and
keep the 48/28 limit. The set breaks at a staging point for each town as
SLC-R42 says, so the staging minutes of a set of 40s apply here too.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Collection, Iterable, Sequence

from .butte_corridors import _asset_path
from .constraint_encoder import is_pup_drop_set

PUP_DROP_ASSET = "store_groups/slc-pup-drop-2026-10-14.json"


@dataclass(frozen=True)
class PupDropPolicy:
    policy_version: str
    state: str
    stores: frozenset[str]


def parse_pup_drop_policy(raw: dict) -> PupDropPolicy:
    codes = [str(code).strip() for code in raw.get("stores") or []]
    if not codes or len(codes) != len(set(codes)):
        raise ValueError("pup-drop policy needs a list of distinct store codes")
    return PupDropPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        state=str(raw.get("state") or "MT").upper(),
        stores=frozenset(codes),
    )


@lru_cache(maxsize=1)
def pup_drop_policy() -> PupDropPolicy | None:
    path = _asset_path(PUP_DROP_ASSET)
    if path is None:
        return None
    return parse_pup_drop_policy(json.loads(path.read_text(encoding="utf-8")))


def apply_pup_drop(locations: Iterable, bundle) -> dict:
    """Mark the seven stores on the session's locations and constraints.

    Idempotent. The stores keep their 76-foot caps: a set of 40s is let in by
    ``trailer_allowed_for_stop`` only for a route that meets the rule.
    """
    policy = pup_drop_policy()
    summary = {"stores_marked": 0}
    if policy is None:
        return summary
    marked: list[str] = []
    for location in locations:
        location.pup_drop_store = (
            location.location_code in policy.stores and location.state == policy.state
        )
        if location.pup_drop_store:
            marked.append(location.location_code)
    bundle.pup_drop_stores = sorted(marked)
    bundle.pup_drop_version = policy.policy_version
    summary["stores_marked"] = len(marked)
    return summary


def pup_drop_codes(bundle) -> frozenset[str]:
    """The session's pup-drop stores; empty for a session made before the answer."""
    return frozenset(getattr(bundle, "pup_drop_stores", None) or ())


def pup_drop_order_ok(stop_codes: Sequence[str], restricted: Collection[str]) -> bool:
    """True when every restricted store is delivered after every other stop, and
    at least one other stop gives the pup something to empty before it."""
    flags = [code in restricted for code in stop_codes]
    if not any(flags):
        return True
    if all(flags):
        return False
    first_restricted = flags.index(True)
    return all(flags[first_restricted:])


def pup_drop_route_ok(trailer_config: str, stop_codes: Sequence[str], restricted: Collection[str]) -> bool:
    """Whether a set of 40s on ``stop_codes`` meets the rule at its restricted stores."""
    return is_pup_drop_set(trailer_config) and pup_drop_order_ok(stop_codes, restricted)


def pup_drop_staging_stop(
    trailer_config: str, stop_codes: Sequence[str], restricted: Collection[str],
) -> str | None:
    """Stop code where the pup empties out before the restricted tail."""
    if not restricted or not pup_drop_route_ok(trailer_config, stop_codes, restricted):
        return None
    flags = [code in restricted for code in stop_codes]
    if not any(flags):
        return None
    first_restricted = flags.index(True)
    return stop_codes[first_restricted - 1] if first_restricted >= 1 else None


def pup_drop_staging_detour(
    trailer_config: str,
    stop_codes: Sequence[str],
    restricted: Collection[str],
    depot_code: str,
    leg_fn,
) -> tuple[str | None, float, float]:
    """Return ``(staging_stop_code, extra_miles, extra_minutes)`` to re-hook the empty pup where it emptied out.

    Acme SLC confirmed in fleet operating policy that miles traveled back to the staging point count as additional miles,
    and in fleet operating policy that the pup is left "Wherever the pup empties out" (the last non-restricted stop
    before the restricted store(s)). Instead of driving ``last_stop -> depot`` directly, the tractor returns
    ``last_stop -> staging_stop -> depot``.
    """
    staging = pup_drop_staging_stop(trailer_config, stop_codes, restricted)
    if staging is None or not stop_codes:
        return None, 0.0, 0.0
    last_stop = stop_codes[-1]
    if last_stop == staging:
        return staging, 0.0, 0.0
    to_pup_mi, to_pup_min = leg_fn(last_stop, staging)
    pup_home_mi, pup_home_min = leg_fn(staging, depot_code)
    direct_mi, direct_min = leg_fn(last_stop, depot_code)
    extra_mi = max(0.0, float(to_pup_mi) + float(pup_home_mi) - float(direct_mi))
    extra_min = max(0.0, float(to_pup_min) + float(pup_home_min) - float(direct_min))
    return staging, extra_mi, extra_min

