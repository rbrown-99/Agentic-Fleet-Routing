"""Area-qualified direct doubles resources shared by planning and validation."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from ..models import ConstraintBundle, Location, Route
from .constraint_encoder import trailer_allowed_for_stop, trailer_lengths_ft
from .pup_drop import pup_drop_codes, pup_drop_route_ok

# The open question that asks Acme which areas may share a set.
AREA_QUESTION = "SLC-R07"
# Operating policy: Outside Carrier sleeper cabs are capped at 48/28 (76') into Montana.
OC_MONTANA_MAX_SET_FT = 76


def policy_active(bundle: ConstraintBundle) -> bool:
    return bool(
        getattr(bundle, "store_groups_source", None)
        or getattr(bundle, "direct_doubles_groups", {})
        or getattr(bundle, "direct_doubles_drivers", None) is not None
        or getattr(bundle, "direct_doubles_oc_drivers", None) is not None
    )


def policy_groups(bundle: ConstraintBundle) -> dict[str, list[str]]:
    """Each area's stores as the Store Groups policy lists them, whether or not the router has areas sharing a set."""
    return getattr(bundle, "direct_doubles_policy_groups", None) or getattr(bundle, "direct_doubles_groups", None) or {}


def merge_shared_areas(groups: dict[str, list[str]], areas: Iterable[str]) -> dict[str, list[str]]:
    """A copy of ``groups`` in which the named areas are one pool: each lists every store any of them lists.

    A set may then carry stores of any pooled area, and takes one driver of any of them. Names the groups do not
    have are left out, and fewer than two areas leave the groups as they were. The router's opt-in
    (``apply_shared_areas``) and the sweep's "may share a set" checks both merge through here.
    """
    pool = [area for area in dict.fromkeys(areas) if area in groups]
    merged = {area: list(codes) for area, codes in groups.items()}
    if len(pool) > 1:
        union = sorted({code for area in pool for code in groups[area]})
        for area in pool:
            merged[area] = list(union)
    return merged


def apply_shared_areas(bundle: ConstraintBundle, areas: Iterable[str] | None) -> None:
    """Plan with ``areas`` sharing a set; with none, plan with the Store Groups policy's own lists, exactly as before.

    Off is the default: Acme has not said which areas may share a set, so a router opts in. The
    policy's lists are kept while a pool is on, so clearing it loses nothing.
    """
    names = sorted(set(areas or ()))
    if not names and not getattr(bundle, "direct_doubles_shared_areas", None):
        return
    policy = policy_groups(bundle)
    bundle.direct_doubles_policy_groups = {area: list(codes) for area, codes in policy.items()} if names else {}
    bundle.direct_doubles_groups = merge_shared_areas(policy, names)
    bundle.direct_doubles_shared_areas = names


def areas_phrase(names: list[str]) -> str:
    """Area names as a phrase: "Highline and Montana", "Boise, Highline and Montana"."""
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else (names[0] if names else "")


def shared_areas_note(bundle: ConstraintBundle) -> str | None:
    """The plan note that says which areas the router let share a set, or None when none do or direct doubles are off.

    With direct doubles off no set takes an area's driver, so a pool of areas changes nothing and the note would mislead.
    """
    names = list(getattr(bundle, "direct_doubles_shared_areas", None) or ())
    if not names or not getattr(bundle, "direct_doubles_enabled", False):
        return None
    return (
        f"Areas sharing a set: {areas_phrase(names)} (the router's choice; {AREA_QUESTION} asks Acme "
        "which areas may share a set)"
    )


def available_drivers(
    bundle: ConstraintBundle, day: str | None, *, simulated_limit: int = 0,
) -> tuple[dict[str, int], str]:
    areas = getattr(bundle, "direct_doubles_groups", {})
    if not getattr(bundle, "direct_doubles_enabled", False):
        return {area: 0 for area in areas}, "disabled"
    manual = getattr(bundle, "direct_doubles_drivers", None)
    if manual is not None:
        return {area: manual.get(area, 0) for area in areas}, "manual"
    if getattr(bundle, "direct_doubles_capacity_assumed", False):
        return {area: simulated_limit for area in areas}, "simulated_nonbinding"
    profile = bundle.profile_for(day) if day else None
    counts: Counter[str] = Counter()
    if profile is not None:
        by_label = {area.casefold(): area for area in areas}
        for slot in profile.slots:
            if (slot.load_type or "").strip().casefold() != "dsd":
                continue
            label = (slot.destination or "").strip().casefold()
            if label.startswith("doubles "):
                label = label[len("doubles "):]
            area = by_label.get(label)
            if area is not None:
                counts[area] += max(0, slot.doubles)
    return {area: counts[area] for area in areas}, "area_schedule" if counts else "unavailable"


def available_oc_drivers(bundle: ConstraintBundle, day: str | None) -> dict[str, int]:
    """Outside Carrier (OC) sleeper-cab doubles drivers per area."""
    areas = getattr(bundle, "direct_doubles_groups", {})
    if not getattr(bundle, "direct_doubles_enabled", False):
        return {area: 0 for area in areas}
    manual_oc = getattr(bundle, "direct_doubles_oc_drivers", None)
    if manual_oc is not None:
        return {area: max(0, int(manual_oc.get(area, 0))) for area in areas}
    profile = bundle.profile_for(day) if day else None
    counts: Counter[str] = Counter()
    if profile is not None:
        by_label = {area.casefold(): area for area in areas}
        for slot in profile.slots:
            lt = (slot.load_type or "").strip().casefold()
            raw_dest = (slot.destination or "").strip().casefold()
            is_oc = False
            if lt in {"oc dsd", "oc doubles", "dsd oc"}:
                is_oc = True
            elif lt == "dsd" and (
                raw_dest.startswith(("oc doubles ", "oc ", "outside carrier "))
                or raw_dest.endswith((" oc", " oc doubles"))
            ):
                is_oc = True
            if not is_oc:
                continue
            cleaned = raw_dest
            for prefix in ("oc doubles ", "outside carrier doubles ", "outside carrier ", "doubles ", "oc "):
                if cleaned.startswith(prefix):
                    cleaned = cleaned[len(prefix):].strip()
            for suffix in (" oc doubles", " oc"):
                if cleaned.endswith(suffix):
                    cleaned = cleaned[:-len(suffix)].strip()
            area = by_label.get(cleaned)
            if area is not None:
                counts[area] += max(0, slot.doubles)
    return {area: counts[area] for area in areas}


def oc_route_legal(route: Route, locations: dict[str, Location]) -> bool:
    """True when an Outside Carrier sleeper-cab driver can pull ``route`` (<= 76' / 48/28 into Montana)."""
    total_ft, is_combo, _ = trailer_lengths_ft(route.trailer_config)
    if not is_combo:
        return True
    visits_mt = "MT" in (route.states_traversed or []) or any(
        (locations.get(s.location_code) and locations[s.location_code].state == "MT")
        for s in route.stops
    )
    if visits_mt and total_ft > OC_MONTANA_MAX_SET_FT:
        return False
    return True


def eligible_areas(route: Route, locations: dict[str, Location], bundle: ConstraintBundle) -> set[str]:
    from .hos import route_exceeds_solo_hos, route_layover_is_after_last_delivery

    if route_exceeds_solo_hos(route, bundle) and not route_layover_is_after_last_delivery(route, bundle):
        return set()
    groups = getattr(bundle, "direct_doubles_groups", {})
    common = set(groups)
    stop_codes = [s.location_code for s in route.stops]
    pup_ok = pup_drop_route_ok(route.trailer_config, stop_codes, pup_drop_codes(bundle))
    is_dsd = len(route.stops) <= 1
    for stop in route.stops:
        loc = locations.get(stop.location_code)
        if loc is None:
            return set()
        legal, _ = trailer_allowed_for_stop(
            route.trailer_config, loc, route_is_dsd=is_dsd, pup_drop_ok=pup_ok,
        )
        if not legal:
            return set()
        common &= {
            area for area, codes in groups.items()
            if stop.location_code in codes
        }
    return common if route.stops else set()


def allocate_routes(
    routes: list[Route], locations: dict[str, Location], bundle: ConstraintBundle,
    day: str | None,
) -> tuple[dict[int, str], dict[str, int], str]:
    """Maximum-cardinality matching: each route consumes one area's day-cab or OC sleeper-cab driver."""
    counts, source = available_drivers(bundle, day, simulated_limit=len(routes))
    oc_counts = available_oc_drivers(bundle, day)
    if source == "unavailable" and any(v > 0 for v in oc_counts.values()):
        source = "manual" if getattr(bundle, "direct_doubles_oc_drivers", None) is not None else "area_schedule"
    slot_caps: dict[str, int] = {}
    slot_area: dict[str, str] = {}
    for area, n in counts.items():
        if oc_counts.get(area, 0) > 0:
            oc_key = f"{area}::oc"
            slot_caps[oc_key] = oc_counts[area]
            slot_area[oc_key] = area
        slot_caps[area] = n
        slot_area[area] = area

    choices: dict[int, list[str]] = {}
    for index, route in enumerate(routes):
        if not trailer_lengths_ft(route.trailer_config)[1] or route.relay_applied:
            continue
        areas = sorted(eligible_areas(route, locations, bundle))
        oc_ok = oc_route_legal(route, locations)
        route_slots: list[str] = []
        # Prefer OC sleeper-cab slots on <=76' sets so Acme day-cab drivers stay available for 40+40 sets.
        if oc_ok:
            for area in areas:
                oc_key = f"{area}::oc"
                if slot_caps.get(oc_key, 0) > 0:
                    route_slots.append(oc_key)
        route_slots.extend(areas)
        choices[index] = route_slots

    slot_assignments: dict[int, str] = {}
    members: dict[str, list[int]] = {slot: [] for slot in slot_caps}

    def place(index: int, visited: set[str]) -> bool:
        for slot in choices[index]:
            if slot in visited or slot_caps.get(slot, 0) <= 0:
                continue
            visited.add(slot)
            if len(members[slot]) < slot_caps[slot]:
                members[slot].append(index)
                slot_assignments[index] = slot
                return True
            for previous in list(members[slot]):
                if place(previous, visited):
                    members[slot].remove(previous)
                    members[slot].append(index)
                    slot_assignments[index] = slot
                    return True
        return False

    for index in sorted(choices, key=lambda i: (len(choices[i]), -routes[i].total_cube, i)):
        place(index, set())
    assignments = {index: slot_area[slot] for index, slot in slot_assignments.items()}
    total_available = {area: counts.get(area, 0) + oc_counts.get(area, 0) for area in counts}
    return assignments, total_available, source
