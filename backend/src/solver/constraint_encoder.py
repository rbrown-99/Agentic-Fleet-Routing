"""Encode constraints into solver-friendly forms.

Currently provides:
  * effective_weight_capacity(trailer, state) -> applies state-level weight limits
  * is_trailer_allowed_in_state(...) -> for filtering combos out of restricted states
  * forbidden_state_pairs(...) -> not used (we restrict by destination state instead)

Plus the 2026-06-05 additions:
  * trailer_lengths_ft(config) -> total / per-pup lengths parsed from the
    trailer-config string ("45+45" -> (90, True, [45,45])).
  * trailer_allowed_for_stop(trailer, stop_loc) -> True if the trailer's
    length passes the store's single + LCV caps.
  * combine_compatible_demands(orders, locations, bundle) -> pre-solve
    pass that reassigns orders at combo-eligible stores onto synthetic
    combo temperature groups (COMBO_COOLER_AMBIENT,
    COMBO_FREEZER_AMBIENT) so the VRP routes them on one trailer.
"""
from __future__ import annotations

import re
from typing import Iterable

from ..models import (
    ConstraintBundle,
    Location,
    Order,
    TrailerConfig,
)
from .commodity_rules import FROZEN, DIST_MAIL, no_frozen_codes, order_kind


# ── Length parsing ─────────────────────────────────────────────────────

_LENGTH_TOKEN_RE = re.compile(r"(\d+)")

# Synthetic temperature-group labels for cold-chain combos that ride one
# trailer. Kept distinct from the canonical singles so the solver, the UI,
# and the validator can all tell at a glance that the demand on this route
# came from a combo merge.
COMBO_COOLER_AMBIENT = "COMBO_COOLER_AMBIENT"
COMBO_FREEZER_AMBIENT = "COMBO_FREEZER_AMBIENT"
MIXED_COMMODITIES = "MIXED_COMMODITIES"

# Allowed cross-temperature combinations (Aaron 2026-06-05). Fresh+Frozen
# (COOLER + FREEZER) is NOT in the list — too large a thermal gap, the
# customer didn't list it.
ALLOWED_TEMP_COMBOS: dict[frozenset[str], str] = {
    frozenset({"COOLER_34_38F", "AMBIENT"}): COMBO_COOLER_AMBIENT,
    frozenset({"FREEZER_0F",    "AMBIENT"}): COMBO_FREEZER_AMBIENT,
}


def mixed_temperature_label(groups: Iterable[str]) -> str:
    temperatures = frozenset(groups)
    if len(temperatures) == 1:
        return next(iter(temperatures))
    return ALLOWED_TEMP_COMBOS.get(
        temperatures,
        "COMBO_" + "_".join(temperature.split("_")[0] for temperature in sorted(temperatures)),
    ) if temperatures else MIXED_COMMODITIES


FROZEN_TEMPERATURE = "FREEZER_0F"


def is_frozen_only(
    line_temperatures: Iterable[str | None], fallback: str | None = None,
) -> bool:
    """True when every order line is Frozen; a stop without lines uses ``fallback``."""
    temperatures = list(line_temperatures)
    if temperatures:
        return all(temperature == FROZEN_TEMPERATURE for temperature in temperatures)
    return fallback == FROZEN_TEMPERATURE


def route_stop_cap(trailer: TrailerConfig, stops, route_temperature: str | None = None) -> int:
    """Most stops this trailer may make on a route with ``stops``.

    Operating policy: a route whose every stop takes only Frozen
    may run the trailer's higher Frozen-only cap; any other route keeps
    ``max_stops``.
    """
    frozen_cap = trailer.frozen_only_max_stops
    if frozen_cap and frozen_cap > trailer.max_stops and stops and all(
        is_frozen_only(
            (line.temperature_group for line in getattr(stop, "orders", None) or []),
            route_temperature,
        )
        for stop in stops
    ):
        return frozen_cap
    return trailer.max_stops


def trailer_lengths_ft(trailer_config: str) -> tuple[int, bool, list[int]]:
    """Parse a trailer-config string into (total_ft, is_combo, per_pup_lengths).

    Recognised shapes (case- and separator-insensitive):
      * "53'", "48", "45 ft", "SINGLE_53" -> (53, False, [53])
      * "45+45", "45-45", "48x40"         -> (90 / 88, True, [45,45] / [48,40])

    Returns ``(0, False, [])`` when no numeric token is found.
    """
    if not trailer_config:
        return 0, False, []
    parts = _LENGTH_TOKEN_RE.findall(trailer_config)
    nums: list[int] = []
    for p in parts:
        try:
            v = int(p)
            if 10 <= v <= 100:  # filter out "1stop" etc.
                nums.append(v)
        except ValueError:
            continue
    if not nums:
        return 0, False, []
    is_combo = len(nums) >= 2 or any(sep in trailer_config for sep in ("+", "-", "x", "X"))
    is_combo = is_combo and len(nums) >= 2
    total = sum(nums)
    return total, is_combo, nums


# Operating policy: the one set a pup-drop store takes when the
# pup is dropped before the restricted road (solver.pup_drop).
PUP_DROP_SET_FT = (40, 40)


def is_pup_drop_set(trailer_config: str) -> bool:
    """Whether ``trailer_config`` is the set of 40s the pup-drop rule lets in."""
    _total, is_combo, lengths = trailer_lengths_ft(trailer_config)
    return is_combo and tuple(lengths) == PUP_DROP_SET_FT


# ── State combo-length legality (Fleet Operations 2026-07-08, refined 2026-08-20) ──
# Two independent limits apply to a set of doubles.
#
# 1. A trailing-pup cap. Montana allows a maximum 40-foot pup with the current
#    tractor config, and a 45/45 is not a legal set in Colorado.
# 2. An overall combination length measured tip to tail. Fleet Operations 2026-08-20:
#    "48/40 can't run in MT due to length. 40/40 is the largest allowable set.
#    100' max includes tractor, trailers and dolly; tip to tail." Allowing for
#    the tractor and converter dolly leaves the trailer lengths themselves
#    capped at 80 ft, which makes 40/40 exactly the largest legal set and
#    correctly rejects 48/40, 53/34 and 45/45.
#
# Configs are ordered lead+pup (for example 48+28), so only the trailers after
# the lead are compared with the pup cap. States absent from these maps have no
# combo-length cap here (other rules still apply).
# NOTE: confirm the full state matrix with the customer/Aaron.
STATE_MAX_PUP_FT: dict[str, int] = {
    "MT": 40,  # trailing pup maximum in Montana
    "CO": 40,  # no 45/45 in Colorado
}

# Tractor + converter dolly consumed by the tip-to-tail measurement.
COMBINATION_LENGTH_OVERHEAD_FT = 20
STATE_MAX_COMBINATION_LENGTH_FT: dict[str, int] = {
    "MT": 100,
    "CO": 100,
}


def state_max_trailer_sum_ft(state: str) -> int | None:
    """Trailer feet available in a state once the tractor and dolly are counted."""
    overall = STATE_MAX_COMBINATION_LENGTH_FT.get(state)
    if overall is None:
        return None
    return overall - COMBINATION_LENGTH_OVERHEAD_FT


# Acme 2026-10-14 (SLC General feedback): "We cannot send 3 axle
# trailers to Colorado." The reference workbook's three-axle singles are the
# "X 3" types (53' X 3, 48' X 3); its By State table lists none for any state,
# so this is the first state limit on them.
THREE_AXLE_BLOCKED_STATES: frozenset[str] = frozenset({"CO"})
_THREE_AXLE = re.compile(r"\bX\s*3\b", re.IGNORECASE)


def is_three_axle(trailer_config: str) -> bool:
    """Whether the config is a three-axle single ("53' X 3", "48' X 3")."""
    return bool(_THREE_AXLE.search(trailer_config or ""))


def three_axle_blocked_states(trailer_config: str, states: list[str]) -> list[str]:
    """The states among ``states`` that do not take this trailer for its axles."""
    if not is_three_axle(trailer_config):
        return []
    return sorted(THREE_AXLE_BLOCKED_STATES.intersection(states or []))


# Acme 2026-11-11, asked which sets go to Colorado: "48/28 limited to 54,000. Also can run any
# combination of single trailer if doubles are not needed." The reference workbook's By State Combo and Weight sheet
# lists one set for Colorado, the 48/28 at 54,000 lb, and in 11 days of the legacy router's Routed Order Summaries its 7 sets
# to Colorado were all 48/28 (13 other loads were 53' singles and 2 were 48' singles). So Colorado takes that set and
# singles, and no other set. A state absent here takes every set its length limits allow.
STATE_ONLY_SETS: dict[str, tuple[tuple[int, ...], ...]] = {
    "CO": ((48, 28),),
}


def only_set_blocked_states(trailer_config: str, states: list[str]) -> list[str]:
    """The states among ``states`` that take only certain sets and not this one (Colorado takes only the 48/28)."""
    _total, is_combo, lengths = trailer_lengths_ft(trailer_config)
    if not is_combo:
        return []
    return sorted(
        state for state in set(states or [])
        if state in STATE_ONLY_SETS and tuple(lengths) not in STATE_ONLY_SETS[state]
    )


def only_sets_text(state: str) -> str:
    """The sets a state takes, as the dispatchers write them ("48/28")."""
    return " and ".join("/".join(str(length) for length in lengths) for lengths in STATE_ONLY_SETS.get(state, ()))


def state_combo_legal(trailer_config: str, states: list[str]) -> bool:
    """False when this trailer is not legal in a state it traverses: a set that
    breaks a state's pup cap or overall length limit, a set other than the one a
    state takes (Colorado takes only the 48/28), or a three-axle single in a
    state that takes none (Colorado).

    Other singles are always legal (no combo-length cap applies). Returns True
    when the config is not a combo or no traversed state restricts it."""
    if three_axle_blocked_states(trailer_config, states) or only_set_blocked_states(trailer_config, states):
        return False
    total, is_combo, trailer_lengths = trailer_lengths_ft(trailer_config)
    if not is_combo:
        return True
    pups = trailer_lengths[1:]
    longest_pup = max(pups) if pups else total
    for st in states or []:
        cap = STATE_MAX_PUP_FT.get(st)
        if cap is not None and longest_pup > cap:
            return False
        trailer_cap = state_max_trailer_sum_ft(st)
        if trailer_cap is not None and total > trailer_cap:
            return False
    return True


def largest_legal_combo(
    bundle: ConstraintBundle,
    states: list[str],
    *,
    total_cube: float,
    total_weight_lbs: float,
    n_stops: int,
) -> TrailerConfig | None:
    """The largest combo config that is legal in ``states`` AND fits the load.

    Used to keep an illegal set a set (e.g. swap a 45/45 into MT down to a
    legal 40/40) rather than dropping it to singles. Returns None when no legal
    combo fits."""
    combos = sorted(
        (t for t in bundle.trailer_types if trailer_lengths_ft(t.trailer_config)[1]),
        key=lambda t: t.max_cube_1stop,
        reverse=True,
    )
    for cand in combos:
        if not state_combo_legal(cand.trailer_config, states):
            continue
        degr = bundle.degradation_for(cand.trailer_config)
        cube_cap = degr.cube_for_stops(n_stops) if degr else cand.max_cube_1stop
        weight_cap = effective_weight_capacity(bundle, cand, states)
        # Keep candidate selection aligned with route_validator's rounding
        # tolerances. A legal substitution must not manufacture a capacity
        # violation that the original trailer did not have.
        if total_cube > cube_cap + 0.5 or total_weight_lbs > weight_cap + 1.0:
            continue
        if n_stops > cand.max_stops:
            continue
        return cand
    return None


def trailer_allowed_for_stop(
    trailer_config: str, stop_location: Location, *, route_is_dsd: bool | None = None,
    pup_drop_ok: bool = False,
) -> tuple[bool, str | None]:
    """Return (allowed, reason) for the trailer against the store's caps.

    `route_is_dsd` may be None (use the stricter of relay/dsd caps),
    True (use DSD cap), or False (use relay cap). Stricter cap is the
    safe default at solve-time when route shape is not yet known.

    `pup_drop_ok` is passed by a caller that has checked the route meets the
    pup-drop rule: a set of 40s then clears
    the 76-foot cap of a pup-drop store, on a route with more than one stop.
    """
    total_ft, is_combo, _ = trailer_lengths_ft(trailer_config)
    if total_ft == 0:
        # Unknown trailer length; let it pass — caller can post-validate.
        return True, None

    if not is_combo:
        # Single trailer
        cap = stop_location.max_single_trailer_ft
        if cap is None:
            cap = stop_location.max_trailer_length_ft
        if cap and total_ft > cap:
            return False, (
                f"{stop_location.location_code} caps singles at {cap}' "
                f"(this trailer is {total_ft}')"
            )
        return True, None

    # LCV / combo path
    relay = stop_location.max_lcv_relay_ft
    dsd = stop_location.max_lcv_dsd_ft
    restriction_known = stop_location.has_store_trailer_restriction()
    if not restriction_known:
        return True, None
    if route_is_dsd is True:
        cap = dsd
    elif route_is_dsd is False:
        cap = relay
    else:
        # Solve-time: use the stricter (min) of the two when both present.
        if relay is not None and dsd is not None:
            cap = min(relay, dsd)
        else:
            cap = relay if relay is not None else dsd
    if cap is None:
        # `None` on a known restriction row means no LCV is allowed.
        return False, (
            f"{stop_location.location_code} does not allow LCV combos "
            f"(this trailer is {trailer_config}, {total_ft}')"
        )
    if total_ft > cap:
        if (
            pup_drop_ok
            and route_is_dsd is False
            and getattr(stop_location, "pup_drop_store", False)
            and is_pup_drop_set(trailer_config)
        ):
            return True, None
        return False, (
            f"{stop_location.location_code} caps LCV combos at {cap}' "
            f"(this trailer is {trailer_config}, {total_ft}')"
        )
    return True, None


def effective_weight_capacity(
    bundle: ConstraintBundle, trailer: TrailerConfig, states: list[str]
) -> float:
    """Lowest weight cap considering state restrictions traversed."""
    cap = trailer.max_weight_lbs
    for state in states:
        for r in bundle.road_restrictions:
            if not r.applies_to(trailer.trailer_config):
                continue
            if r.state != state:
                continue
            if r.max_weight_lbs is not None:
                cap = min(cap, r.max_weight_lbs)
            elif r.restriction_type in ("WEIGHT_LIMIT", "INTERSTATE_ONLY"):
                # Backward compatibility for canonical constraint files that
                # predate the structured max_weight_lbs field.
                detail = r.restriction_detail.lower()
                match = re.search(
                    r"\bmax(?:imum)?(?:\s+weight)?\s*[:=]?\s*([\d,]+)\s*lbs?\b",
                    detail,
                )
                if match:
                    cap = min(cap, float(match.group(1).replace(",", "")))
    return cap


def relevant_restrictions(
    bundle: ConstraintBundle, trailer: TrailerConfig, states: list[str]
) -> list[str]:
    """Human-readable list of restrictions that apply to this trailer + states."""
    out: list[str] = []
    for state in states:
        for r in bundle.road_restrictions:
            if not r.applies_to(trailer.trailer_config):
                continue
            if r.state != state:
                continue
            if r.restriction_type == "UNRESTRICTED":
                continue
            out.append(f"{state}/{trailer.trailer_config}: {r.restriction_detail}")
    return out


# ── Combo aggregation ──────────────────────────────────────────────────


def combine_compatible_demands(
    orders: list[Order], locations: list[Location], bundle: ConstraintBundle
) -> tuple[list[Order], dict[str, int]]:
    """Build planning buckets without mutating the original commodity records.

    Open mixing puts every commodity in a shared search pool, including
    commodities destined for different stores. The legacy bulkhead policy
    retains its store-list and allowed-pair checks.
    """
    if getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open":
        temperatures_by_store: dict[str, set[str]] = {}
        for order in orders:
            temperatures_by_store.setdefault(order.location_code, set()).add(
                order.temperature_group
            )
        temperatures = {order.temperature_group for order in orders}
        combined = [
            order.model_copy(update={"temperature_group": MIXED_COMMODITIES})
            for order in orders
        ] if len(temperatures) > 1 else list(orders)
        return combined, {
            "merged_pairs": sum(len(temps) > 1 for temps in temperatures_by_store.values()),
            "cooler_ambient_stores": 0,
            "freezer_ambient_stores": 0,
        }

    locations_by_code: dict[str, Location] = {l.location_code: l for l in locations}
    eligible_codes: set[str] = {l.location_code for l in locations if l.combo_eligible}
    if not eligible_codes or not bundle.daily_profiles:
        # No combo-eligible stores OR no driver schedule — nothing to merge.
        return list(orders), {"merged_pairs": 0}

    # Group orders by store code first.
    by_store: dict[str, list[Order]] = {}
    for o in orders:
        by_store.setdefault(o.location_code, []).append(o)

    from ..dc_profiles import profile_for_bundle

    merged_counts: dict[str, int] = {"COOLER_AMBIENT": 0, "FREEZER_AMBIENT": 0, "SUPER_COMBO": 0}
    new_orders: list[Order] = []
    rule_codes = no_frozen_codes(bundle)
    super_combo_codes = profile_for_bundle(bundle).super_combo_stores

    for code, store_orders in by_store.items():
        if code not in eligible_codes and code not in super_combo_codes:
            new_orders.extend(store_orders)
            continue
        temps_present = {o.temperature_group for o in store_orders}
        # Store mail and Grocery Distributor never ride with Frozen, so a
        # store with Frozen-board freight keeps them out of the Frozen+Grocery
        # combo. They may still join a Fresh+Grocery combo.
        kinds = [order_kind(o, rule_codes) for o in store_orders]
        held = {
            id(o) for o, kind in zip(store_orders, kinds) if kind == DIST_MAIL
        } if FROZEN in kinds else set()
        freezer_temps = {
            o.temperature_group for o in store_orders if id(o) not in held
        }
        # Operating policy: store 130 is a super combo (all three
        # commodities Fro, Gro, Fre on one route); the Grocery/Frozen Combo Stores
        # list combines Frozen orders with their Grocery load.
        combo_label: str | None = None
        if code in super_combo_codes and len(freezer_temps) >= 2 and "FREEZER_0F" in freezer_temps and "COOLER_34_38F" in freezer_temps:
            combo_label = "COMBO_AMBIENT_COOLER_FREEZER"
            target_pair = {"AMBIENT", "COOLER_34_38F", "FREEZER_0F"}
            merged_counts["SUPER_COMBO"] += 1
        elif {"FREEZER_0F", "AMBIENT"}.issubset(freezer_temps):
            combo_label = COMBO_FREEZER_AMBIENT
            target_pair = {"FREEZER_0F", "AMBIENT"}
            merged_counts["FREEZER_AMBIENT"] += 1
        elif {"COOLER_34_38F", "AMBIENT"}.issubset(temps_present):
            combo_label = COMBO_COOLER_AMBIENT
            target_pair = {"COOLER_34_38F", "AMBIENT"}
            merged_counts["COOLER_AMBIENT"] += 1

        if combo_label is None:
            new_orders.extend(store_orders)
            continue

        # Acme loads mail and Distributor with Fresh, so when the store's
        # Grocery goes in the Frozen combo they ride with the store's Fresh;
        # a store without Fresh keeps them with Grocery (AMBIENT).
        held_label = (
            "COOLER_34_38F" if "COOLER_34_38F" in temps_present else None
        )
        for o in store_orders:
            if combo_label == COMBO_FREEZER_AMBIENT and id(o) in held:
                new_orders.append(
                    o.model_copy(update={"temperature_group": held_label})
                    if held_label else o
                )
            elif o.temperature_group in target_pair:
                # Use model_copy so we don't mutate the caller's instance.
                new_orders.append(o.model_copy(update={"temperature_group": combo_label}))
            else:
                new_orders.append(o)

    summary = {
        "merged_pairs": (
            merged_counts["COOLER_AMBIENT"]
            + merged_counts["FREEZER_AMBIENT"]
            + merged_counts["SUPER_COMBO"]
        ),
        "cooler_ambient_stores": merged_counts["COOLER_AMBIENT"],
        "freezer_ambient_stores": merged_counts["FREEZER_AMBIENT"],
        "super_combo_stores": merged_counts["SUPER_COMBO"],
    }
    return new_orders, summary


def is_combo_temp(temp_group: str) -> bool:
    """True when temp_group is one of the synthetic combo labels."""
    return temp_group in (COMBO_COOLER_AMBIENT, COMBO_FREEZER_AMBIENT)


def encode_constraints(bundle: ConstraintBundle) -> ConstraintBundle:
    """Currently a passthrough; future: build OR-Tools constraint objects."""
    return bundle
