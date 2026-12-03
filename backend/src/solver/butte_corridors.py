"""Montana corridors out of the Butte yard (confirmed).

Acme 2026-10-05, General feedback on route 3507: a set of 40s that
delivers Deer Lodge (I-90 west) and Great Falls (I-15 north) has to go back to
Butte between them. in fleet operating policy Acme said the same of a
48/28: it could take a two-lane road, "We wouldn't route it that way. We would
stay on the main interstates I-15 and I-90. Only utilizing 48/28 sets to get to
the stores that are off the interstate." So every set of doubles stays on the
interstates, and between two stores in different corridors out of Butte it
drives back through the yard, even where a two-lane road is shorter. A single
trailer may take the shortest road.

The corridor list is packaged reference data drawn by the pilot team from the
map and confirmed by Acme with two call-outs: Dillon rides any corridor
like Butte's own stores, and Lewistown (19) stays apart from the Billings
stores. The same file records the provisional Wyoming with Billings pairing seen in the legacy router's October 5 plan.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from .constraint_encoder import trailer_lengths_ft

CORRIDORS_ASSET = "store_groups/slc-butte-corridors-2026-10-09.json"


@dataclass(frozen=True)
class ButteCorridorPolicy:
    policy_version: str
    status: str
    corridor_of: dict[str, str]
    billings_codes: frozenset[str] = field(default_factory=frozenset)
    # Stores in Butte itself sit at the yard, so they share a load with any
    # corridor without a detour.
    hub: str | None = None
    # Store pairs that do not share a load although they share a corridor, with
    # the name the plan notes use for the pair.
    apart: dict[frozenset[str], str] = field(default_factory=dict)
    # When a load carrying a store an ``apart`` rule names first (Lewistown) is
    # split by corridor, that store and the stores Acme says it may share
    # a load with go together: store -> the part's name.
    split_parts: dict[str, str] = field(default_factory=dict)
    apart_stores: frozenset[str] = field(default_factory=frozenset)

    def corridor_for(self, location_code: str) -> str | None:
        corridor = self.corridor_of.get(str(location_code))
        return None if corridor is not None and corridor == self.hub else corridor

    def keeps_apart(self, first: str, second: str) -> bool:
        return frozenset((str(first), str(second))) in self.apart


def _asset_path(relative: str = CORRIDORS_ASSET) -> Path | None:
    from ..config import settings

    base = Path(settings.sample_data_dir)
    if not base.is_absolute():
        base = (Path(__file__).resolve().parents[2] / base).resolve()
    for candidate in (base / relative, Path("/sample_data") / relative):
        if candidate.is_file():
            return candidate
    return None


def parse_corridor_policy(raw: dict) -> ButteCorridorPolicy:
    corridors = raw.get("corridors") or {}
    if not corridors:
        raise ValueError("Butte corridor policy lists no corridors")
    corridor_of: dict[str, str] = {}
    for name, codes in corridors.items():
        for code in codes:
            code = str(code).strip()
            if code in corridor_of:
                raise ValueError(f"store {code} is in two Butte corridors")
            corridor_of[code] = str(name)
    billings = frozenset(
        str(code).strip()
        for code in (raw.get("wyoming_billings") or {}).get("billings_stores", [])
    )
    unknown = sorted(billings - set(corridor_of))
    if unknown:
        raise ValueError(f"Billings stores outside the corridor list: {unknown}")
    hub = raw.get("hub")
    if hub is not None and hub not in corridors:
        raise ValueError(f"hub {hub} is not a corridor")
    apart: dict[frozenset[str], str] = {}
    split_parts: dict[str, str] = {}
    apart_stores: set[str] = set()
    for rule in raw.get("apart") or []:
        stores = [str(code).strip() for code in rule.get("stores") or []]
        others = [str(code).strip() for code in rule.get("not_with") or []]
        shared = [str(code).strip() for code in rule.get("may_share") or []]
        unknown = sorted({*stores, *others, *shared} - set(corridor_of))
        if not stores or not others or unknown:
            raise ValueError(f"Butte apart rule needs listed stores: {unknown or 'none given'}")
        label = str(rule.get("label") or f"stores {', '.join(stores)} and {', '.join(others)}")
        for a in stores:
            for b in others:
                if a != b:
                    apart.setdefault(frozenset((a, b)), label)
        part = ",".join(stores)
        for code in (*stores, *shared):
            if split_parts.setdefault(code, part) != part:
                raise ValueError(f"store {code} is in two Butte apart rules")
        apart_stores.update(stores)
    return ButteCorridorPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        status=str(raw.get("status") or "provisional"),
        corridor_of=corridor_of,
        billings_codes=billings,
        hub=hub,
        apart=apart,
        split_parts=split_parts,
        apart_stores=frozenset(apart_stores),
    )


@lru_cache(maxsize=1)
def butte_corridor_policy() -> ButteCorridorPolicy | None:
    path = _asset_path()
    if path is None:
        return None
    return parse_corridor_policy(json.loads(path.read_text(encoding="utf-8")))


def apply_butte_corridors(locations: Iterable, bundle=None) -> int:
    """Stamp each Montana relay store with its corridor out of Butte.

    Only stores on the Store Groups Montana relay list get a corridor; Butte's
    own stores and every other location are cleared. Returns how many stores
    got one.
    """
    policy = butte_corridor_policy()
    applied = 0
    for location in locations:
        corridor = None
        if policy is not None and getattr(location, "relay_lane_assignment", None) == "Montana":
            corridor = policy.corridor_for(location.location_code)
        location.butte_corridor = corridor
        location.wyoming_billings = bool(
            policy is not None and corridor is not None
            and location.location_code in policy.billings_codes
        )
        applied += corridor is not None
    if bundle is not None:
        bundle.butte_corridors_version = policy.policy_version if policy is not None and applied else None
    return applied


def corridor_of(location) -> str | None:
    """Corridor out of Butte; None for a location without one (older sessions too)."""
    return getattr(location, "butte_corridor", None) if location is not None else None


def split_groups(codes: Iterable[str], locations_by_code: dict) -> dict[str, str | None]:
    """The group each store falls in when the load carrying ``codes`` is split by
    corridor: its corridor, or None for a store at the yard. When the load has a
    store Acme keeps apart from others in its corridor (Lewistown,
    2026-10-09), that store and the ones it may share a load with form a group
    of their own, so the Billings stores go in the other."""
    codes = [str(code) for code in codes]
    policy = butte_corridor_policy()
    apart_here = policy is not None and bool(policy.apart_stores & set(codes))
    groups: dict[str, str | None] = {}
    for code in codes:
        corridor = corridor_of(locations_by_code.get(code))
        part = policy.split_parts.get(code) if apart_here and corridor is not None else None
        groups[code] = None if corridor is None else (f"{corridor} / {part}" if part else corridor)
    return groups


def keeps_to_interstate(trailer_config: str, bundle=None) -> bool:
    """A set of doubles stays on I-15 and I-90 in Montana, so between corridors
    it goes back through Butte.

    Acme 2026-10-05 said so of a set of 40s, which the reference workbook
    keeps within 2 miles of the interstate. in fleet operating policy it said the
    same of a 48/28, which leaves the interstate only for the stores that are
    off it (US-93 and US-191). A single trailer takes the shortest road.
    ``bundle`` is accepted for callers that pass the session's constraints.
    """
    return bool(trailer_lengths_ft(trailer_config)[1])


def breaks_at_staging(trailer_config: str, bundle) -> bool:
    """A set the Montana stores take only by breaking it at a staging point
    two miles off the freeway."""
    return trailer_config in (getattr(bundle, "montana_staging_configs", None) or ())


def staging_minutes(trailer_config: str, bundle) -> float:
    """On-duty minutes of one staging event for a set of ``trailer_config``.

    Operating policy: 20 minutes a break, and three breaks: the
    first to start delivering from one trailer, the second to swap the trailers
    when the driver returns for the other, the third to hook the set up again.
    Zero for a set that does not break and for a session made before the answer.
    """
    if not breaks_at_staging(trailer_config, bundle):
        return 0.0
    return float(getattr(bundle, "montana_staging_break_minutes", 0.0) or 0.0)


def staging_extra(previous_code: str | None, code: str, trailer_config: str, bundle) -> float:
    """On-duty minutes the delivery at ``code`` adds for the staging breaks.

    The three breaks fall once on the stores of one town that the set delivers
    in a row, so the first store of a town carries them and the next store in
    the same town none. ``previous_code`` is the store delivered just before,
    or None at the start of the turn. A store with no town carries its own.
    """
    minutes = staging_minutes(trailer_config, bundle)
    if not minutes:
        return 0.0
    towns = getattr(bundle, "montana_staging_towns", None) or {}
    town = towns.get(code)
    if town is not None and previous_code is not None and towns.get(previous_code) == town:
        return 0.0
    return minutes


def staging_total(codes: Iterable[str], trailer_config: str, bundle) -> float:
    """Staging minutes of a turn that delivers ``codes`` in this order."""
    total, previous = 0.0, None
    for code in codes:
        total += staging_extra(previous, code, trailer_config, bundle)
        previous = code
    return total


def crosses_corridors(a, b) -> bool:
    """Two Montana stores that do not share a set's turn without a drive back
    through Butte: in different corridors out of Butte, or kept apart within
    one."""
    first, second = corridor_of(a), corridor_of(b)
    if first is None or second is None:
        return False
    if first != second:
        return True
    policy = butte_corridor_policy()
    return policy is not None and policy.keeps_apart(a.location_code, b.location_code)


def has_crossing(codes: Iterable[str], locations_by_code: dict) -> bool:
    """Any two of the stops are stores a set only joins back through Butte."""
    stores = [locations_by_code.get(code) for code in codes]
    return any(
        crosses_corridors(first, second)
        for index, first in enumerate(stores) for second in stores[index + 1:]
    )


def via_yard(direct: float, to_yard: float, from_yard: float) -> float:
    """A set between corridors goes back through the yard; never shorter than direct."""
    return max(direct, to_yard + from_yard)


def corridors_on(codes: Iterable[str], locations_by_code: dict) -> list[str]:
    """Corridors the stops touch, in first-visit order."""
    seen: list[str] = []
    for code in codes:
        corridor = corridor_of(locations_by_code.get(code))
        if corridor is not None and corridor not in seen:
            seen.append(corridor)
    return seen


def describe_crossings(codes: Iterable[str], locations_by_code: dict) -> str:
    """What a turn goes back through Butte between, for plan notes: the corridors
    it touches or, within one corridor, the stores Acme keeps apart."""
    codes = list(codes)
    names = corridors_on(codes, locations_by_code)
    if len(names) > 1:
        return " and ".join(names)
    policy = butte_corridor_policy()
    stores = [locations_by_code.get(code) for code in codes]
    for index, first in enumerate(stores):
        for second in stores[index + 1:]:
            if policy is not None and crosses_corridors(first, second):
                label = policy.apart.get(frozenset((first.location_code, second.location_code)))
                if label:
                    return label
    return " and ".join(names)
