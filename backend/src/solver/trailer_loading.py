"""Lead and pup loads for every set of doubles.

A set of doubles runs as one route with one driver and one fixed charge, but
WMS needs each trailer's stores and orders under its own route number: the
lead trailer takes the route's number and the pup the next one (7514 and
7515). A store's freight may ride on both trailers when that fits the trailers
or balances the set. Routers move a whole commodity order first and split an
order line only when needed, and they balance weight between the trailers: a
set of 40s carries about 66,000 lb, so 36,000 and 30,000 is a problem even
though the total fits.

Acme 2026-10-07 set the most a set's lead trailer carries:
34,000 lb on a 40/40, 40,000 on a 45/45 and 41,000 on a 48/40, 48/28 or 53/28,
with the rest of the set's weight on the pup. in fleet operating policy it gave the
other sets: 40,000 on a 45' lead (45/40, 45/34, 45/30, 45/28), 41,000 on a 48'
lead (48/34, 48/30) and 42,000 on a 53' lead (53/34, 53/30), and a 40/28 set,
34,000 on the 40' lead and 27,000 on the 28' pup. Sets of 40s and 45s are balanced
as evenly as possible; on the others the lead is loaded toward its limit.
Sets Acme has not confirmed keep the provisional rule, each trailer at
most its share of the set's weight limit in proportion to its length. The lead always carries at least as much as the pup. A split piece
keeps the customer's 70-cube floor.

On a set delivered intact the lead must stay the heavier trailer through every
delivery, unloading in route order, so whole stores may sit on either trailer
only while that holds; a store split between the trailers sits where the
pup's stores end. A Sundries relay breaks the set at the yard and delivers
each trailer on its own tour, so its loads are the relay plan's two tours.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Iterable, Sequence

from ..models import Exception_, Route, RouteStop
from ..models.route import StopOrderLine, TrailerLoad, TrailerLoadLine, TrailerLoadStop
from ..dc_profiles import profile_for_bundle
from .commodity_rules import (
    FINDING_CODE as DIST_MAIL_FINDING_CODE,
    FROZEN as RULE_FROZEN,
    DIST_MAIL,
    line_kind,
    mixes_dist_mail_and_frozen,
    no_frozen_codes,
)
from .constraint_encoder import effective_weight_capacity, is_pup_drop_set, trailer_lengths_ft
from .frozen_last import FINDING_CODES as FROZEN_FINDING_CODES
from .frozen_last import frozen_last_findings, frozen_stop_indexes, has_other_freight, plan_misses
from .pup_drop import pup_drop_codes

if TYPE_CHECKING:
    from ..models import ConstraintBundle, OptimizationResult
    from ..models.relay import RelayDeliveryTour, RelayResult

# Customer policy (2026-05): a split chunk must be more than 70 cube.
MIN_SPLIT_CUBE = 70.0
WEIGHT_TOLERANCE = 1.0
CUBE_TOLERANCE = 0.5
# Whole-line subsets are tried exactly up to this many lines on a store.
MAX_SUBSET_LINES = 10
# Whole-store lead/pup assignments are tried exactly up to this many stops.
MAX_SUBSET_STORES = 12
TRAILER_FINDING_CODES = frozenset({
    "TRAILER_STORE_SPLIT", "TRAILER_WEIGHT_BALANCE", "TRAILER_LOAD_UNPLANNED",
})
# Operating policy: the most the lead of
# these sets carries, by (lead, pup) length in feet; the pup takes the rest of the
# set's weight.
LEAD_WEIGHT_LIMITS: dict[tuple[int, int], float] = {
    (40, 40): 34000.0,
    (40, 28): 34000.0,
    (45, 45): 40000.0,
    (45, 40): 40000.0,
    (45, 34): 40000.0,
    (45, 30): 40000.0,
    (45, 28): 40000.0,
    (48, 40): 41000.0,
    (48, 34): 41000.0,
    (48, 30): 41000.0,
    (48, 28): 41000.0,
    (53, 34): 42000.0,
    (53, 30): 42000.0,
    (53, 28): 41000.0,
}
# Operating policy: a 40/28's pup carries at most 27,000 lb (the 61,000 lb set less the 34,000 lb lead).
PUP_WEIGHT_LIMITS: dict[tuple[int, int], float] = {
    (40, 28): 27000.0,
}

Pieces = list[tuple[StopOrderLine, float]]


def is_double_set(trailer_config: str) -> bool:
    """True for a set of two trailers, which carries two route numbers."""
    _, combo, lengths = trailer_lengths_ft(trailer_config)
    return combo and len(lengths) == 2


def component_configs(config: str, bundle: ConstraintBundle) -> list[list[str]]:
    """Single-trailer configurations for each trailer of ``config``, lead first."""
    _, combo, lengths = trailer_lengths_ft(config)
    if not combo:
        return [[config]]
    if len(lengths) != 2:
        return []
    choices = []
    for length in lengths:
        canonical = {str(length), f"{length}'", f"SINGLE_{length}", f"{length} FT"}
        choices.append(sorted({
            trailer.trailer_config for trailer in bundle.trailer_types
            if trailer.trailer_config.strip().upper() in canonical
        }))
    return choices


@dataclass(frozen=True)
class TrailerSlot:
    """One trailer of a set with its weight limits."""
    position: str  # "lead" or "pup"
    config: str
    weight_rating: float  # the trailer alone, after state limits
    # The most this trailer carries within the set: the lead's confirmed limit,
    # or the set's limit for the pup, which takes the rest; on a set
    # not yet confirmed, its share of the set's limit by length.
    weight_cap: float
    set_weight_limit: float
    confirmed: bool = False
    even: bool = False  # trailers of one length: balance the weight evenly

    @property
    def weight_limit(self) -> float:
        return min(self.weight_rating, self.weight_cap)


def lead_target(lead: TrailerSlot, pup: TrailerSlot, total: float) -> float:
    """The lead's weight the split aims for: half the set on sets of 40s and
    45s, as much as the lead may carry on the other confirmed sets (the pup
    takes the rest), and its share by length on the rest."""
    if lead.confirmed:
        return total / 2 if lead.even else min(total, lead.weight_limit)
    caps = lead.weight_cap + pup.weight_cap
    return total * lead.weight_cap / caps if caps > 0 else total / 2


def trailer_slots(route: Route, bundle: ConstraintBundle) -> list[TrailerSlot] | None:
    """Lead and pup of ``route``'s set, or None for a single trailer."""
    total, combo, lengths = trailer_lengths_ft(route.trailer_config)
    if not combo or len(lengths) != 2 or total <= 0:
        return None
    configs = component_configs(route.trailer_config, bundle)
    if len(configs) != 2 or not all(configs):
        return None
    states = list(route.states_traversed or [])
    set_trailer = bundle.trailer(route.trailer_config)
    set_limit = (
        effective_weight_capacity(bundle, set_trailer, states)
        if set_trailer is not None else float(route.weight_capacity_lbs or 0.0)
    )
    lead_limit = LEAD_WEIGHT_LIMITS.get((lengths[0], lengths[1]))
    pup_limit = PUP_WEIGHT_LIMITS.get((lengths[0], lengths[1]))
    slots = []
    for position, length, choices in zip(("lead", "pup"), lengths, configs):
        trailer = bundle.trailer(choices[0])
        if trailer is None:
            return None
        rating = effective_weight_capacity(bundle, trailer, states)
        if lead_limit is None:
            cap = set_limit * length / total if set_limit > 0 else rating
        elif position == "lead":
            cap = lead_limit
        elif pup_limit is not None:
            cap = min(pup_limit, set_limit) if set_limit > 0 else pup_limit
        else:
            cap = set_limit if set_limit > 0 else rating
        slots.append(TrailerSlot(
            position, choices[0], rating, cap, set_limit,
            confirmed=lead_limit is not None, even=lengths[0] == lengths[1],
        ))
    return slots


def cube_capacity(bundle: ConstraintBundle, config: str, n_stops: int) -> float:
    """Cube a trailer holds when it makes ``n_stops`` deliveries."""
    trailer = bundle.trailer(config)
    if trailer is None:
        return 0.0
    degradation = bundle.degradation_for(config)
    if degradation is not None and n_stops > 0:
        return float(degradation.cube_for_stops(n_stops))
    return float(trailer.max_cube_1stop)


def stop_lines(stop: RouteStop) -> list[StopOrderLine]:
    """The stop's order lines; a stop saved without them is one piece."""
    if stop.orders:
        return list(stop.orders)
    return [StopOrderLine(
        order_id=",".join(stop.order_ids) or stop.location_code,
        commodity_group="", temperature_group="",
        weight_lbs=float(stop.weight_delivered_lbs), cube=float(stop.cube_delivered), cases=0,
    )]


def line_piece(line: StopOrderLine, share: float) -> StopOrderLine:
    if share >= 1.0 - 1e-9:
        return line.model_copy()
    return line.model_copy(update={
        "weight_lbs": line.weight_lbs * share,
        "cube": line.cube * share,
        "cases": int(round(line.cases * share)),
    })


def stop_piece(stop: RouteStop, pieces: Pieces) -> RouteStop:
    """A copy of ``stop`` that carries only ``pieces`` of its order lines."""
    lines = [line_piece(line, share) for line, share in pieces if share > 1e-9]
    return stop.model_copy(deep=True, update={
        "orders": lines,
        "order_ids": list(dict.fromkeys(line.order_id for line in lines)),
        "weight_delivered_lbs": sum(line.weight_lbs for line in lines),
        "cube_delivered": sum(line.cube for line in lines),
    })


class StoreScan:
    """One store's freight as a run of cases, largest order line first, so a
    whole commodity order moves before any order line is split. ``weight[k]``
    and ``cube[k]`` are what the first ``k`` cases weigh and fill."""

    def __init__(self, stop: RouteStop):
        self.stop = stop
        self.lines = sorted(stop_lines(stop), key=lambda line: (-line.cube, line.order_id))
        self.units = [max(int(line.cases), 1) for line in self.lines]
        self.weight = [0.0]
        self.cube = [0.0]
        self.boundaries = [0]
        for line, units in zip(self.lines, self.units):
            for _ in range(units):
                self.weight.append(self.weight[-1] + line.weight_lbs / units)
                self.cube.append(self.cube[-1] + line.cube / units)
            self.boundaries.append(len(self.weight) - 1)
        self.total_units = len(self.weight) - 1
        self.total_weight = self.weight[-1]
        self.total_cube = self.cube[-1]

    def pieces(self, k: int) -> tuple[Pieces, Pieces]:
        """Order lines in the first ``k`` cases, and the rest."""
        first: Pieces = []
        rest: Pieces = []
        remaining = k
        for line, units in zip(self.lines, self.units):
            take = min(units, max(remaining, 0))
            remaining -= take
            if take == units:
                first.append((line, 1.0))
            elif take == 0:
                rest.append((line, 1.0))
            else:
                first.append((line, take / units))
                rest.append((line, 1.0 - take / units))
        return first, rest


@dataclass(frozen=True)
class SideBase:
    """Freight already on a trailer, and its stops, before the split store."""
    weight: float
    cube: float
    stops: int


@dataclass(frozen=True)
class SplitChoice:
    units: int  # cases of the store, in scan order, on the receiving trailer
    level: int  # 0 balanced, 1 over a trailer's weight limit, 2 pup heavier
    tier: int  # 1 whole commodity orders, 2 part of an order line
    receiving_weight: float
    other_weight: float


def _last_le(values: Sequence[float], limit: float) -> int:
    return bisect_right(values, limit) - 1


def _first_ge(values: Sequence[float], limit: float) -> int:
    return bisect_left(values, limit)


def _pick_units(scan: StoreScan, low: int, high: int, target_weight: float) -> tuple[int, int]:
    """Cases nearest the balance target, at a line boundary when one fits."""
    def nearest(options: Iterable[int]) -> int:
        return min(options, key=lambda k: (abs(scan.weight[k] - target_weight), k))

    boundaries = [k for k in scan.boundaries if low <= k <= high]
    if boundaries:
        return nearest(boundaries), 1
    pivot = min(max(_first_ge(scan.weight, target_weight), low), high)
    return nearest({pivot, max(low, pivot - 1), min(high, pivot + 1)}), 2


def choose_split(
    scan: StoreScan, receiving: SideBase, other: SideBase,
    slot_receiving: TrailerSlot, slot_other: TrailerSlot,
    bundle: ConstraintBundle, *, receiving_is_lead: bool,
) -> SplitChoice | None:
    """Best split of ``scan``'s store between two trailers, or None.

    The receiving trailer takes the store's first cases. Both trailers must
    hold their freight, both pieces keep the 70-cube floor, the lead must not
    be lighter than the pup, and each trailer should stay within its weight
    limit in the set; the last two relax in that order when nothing
    fits.
    """
    if scan.total_units < 2:
        return None
    weights, cubes = scan.weight, scan.cube
    cap_receiving = cube_capacity(bundle, slot_receiving.config, receiving.stops + 1)
    cap_other = cube_capacity(bundle, slot_other.config, other.stops + 1)
    low = max(
        1,
        _first_ge(cubes, scan.total_cube + other.cube - cap_other - CUBE_TOLERANCE),
        _first_ge(weights, scan.total_weight + other.weight - slot_other.weight_rating - WEIGHT_TOLERANCE),
        bisect_right(cubes, MIN_SPLIT_CUBE),
    )
    high = min(
        scan.total_units - 1,
        _last_le(cubes, cap_receiving - receiving.cube + CUBE_TOLERANCE),
        _last_le(weights, slot_receiving.weight_rating - receiving.weight + WEIGHT_TOLERANCE),
        bisect_left(cubes, scan.total_cube - MIN_SPLIT_CUBE) - 1,
    )
    if low > high:
        return None
    total_weight = receiving.weight + other.weight + scan.total_weight
    half = total_weight / 2 - receiving.weight
    if receiving_is_lead:
        ordered = (max(low, _first_ge(weights, half - WEIGHT_TOLERANCE)), high)
    else:
        ordered = (low, min(high, _last_le(weights, half + WEIGHT_TOLERANCE)))
    balanced = (
        max(ordered[0], _first_ge(
            weights, scan.total_weight + other.weight - slot_other.weight_cap - WEIGHT_TOLERANCE,
        )),
        min(ordered[1], _last_le(
            weights, slot_receiving.weight_cap - receiving.weight + WEIGHT_TOLERANCE,
        )),
    )
    lead_slot, pup_slot = (
        (slot_receiving, slot_other) if receiving_is_lead else (slot_other, slot_receiving)
    )
    lead_weight = lead_target(lead_slot, pup_slot, total_weight)
    target = (lead_weight if receiving_is_lead else total_weight - lead_weight) - receiving.weight
    for level, (first, last) in enumerate((balanced, ordered, (low, high))):
        if first <= last:
            units, tier = _pick_units(scan, first, last, target)
            moved = scan.weight[units]
            return SplitChoice(
                units, level, tier, receiving.weight + moved,
                other.weight + scan.total_weight - moved,
            )
    return None


def balance_level(lead: TrailerSlot, pup: TrailerSlot, lead_weight: float, pup_weight: float) -> int:
    """0 within the set's weight split, 1 over a trailer's limit in the set, 2 when the pup outweighs the lead."""
    if lead_weight + WEIGHT_TOLERANCE < pup_weight:
        return 2
    if (pup_weight > pup.weight_cap + WEIGHT_TOLERANCE
            or lead_weight > lead.weight_cap + WEIGHT_TOLERANCE):
        return 1
    return 0


def _lead_stays_heavier(weights: Sequence[float], on_pup: Sequence[bool]) -> bool:
    """True when the lead weighs at least as much as the pup before and after
    every delivery, unloading in route order."""
    lead = sum(weight for weight, pup in zip(weights, on_pup) if not pup)
    pup = sum(weight for weight, pup in zip(weights, on_pup) if pup)
    if lead + WEIGHT_TOLERANCE < pup:
        return False
    for weight, is_pup in zip(weights, on_pup):
        if is_pup:
            pup -= weight
        else:
            lead -= weight
        if lead + WEIGHT_TOLERANCE < pup:
            return False
    return True


def balance_gap(lead: TrailerSlot, pup: TrailerSlot, lead_weight: float, pup_weight: float) -> float:
    """How far the lead is from the weight the set's split aims for."""
    return abs(lead_weight - lead_target(lead, pup, lead_weight + pup_weight))


def _side_fits(slot: TrailerSlot, weight: float, cube: float, stops: int,
               bundle: ConstraintBundle) -> bool:
    if stops == 0:
        return weight <= WEIGHT_TOLERANCE and cube <= CUBE_TOLERANCE
    return (
        cube <= cube_capacity(bundle, slot.config, stops) + CUBE_TOLERANCE
        and weight <= slot.weight_rating + WEIGHT_TOLERANCE
    )


@dataclass
class TrailerPlan:
    """Freight on each trailer as (stop, pieces of its order lines)."""
    lead: list[tuple[RouteStop, Pieces]] = field(default_factory=list)
    pup: list[tuple[RouteStop, Pieces]] = field(default_factory=list)
    level: int = 0
    tier: int = 0  # 0 whole stores, 1 whole commodity orders, 2 part of a line
    split_codes: tuple[str, ...] = ()
    source: str = "planned"
    # Stores a Boise relay delivers on the way, once with both trailers.
    en_route_codes: tuple[str, ...] = ()


def plan_intact_loads(
    route: Route, slots: list[TrailerSlot], bundle: ConstraintBundle,
    unsplittable: Iterable[str] = (), lead_only: Iterable[str] = (),
) -> TrailerPlan | None:
    """Lead and pup for a set delivered intact.

    Whole stores first: the pup takes the first stores, or any stores that
    keep the lead heavier through every delivery. Then one store on both
    trailers, where the pup's stores end, by whole commodity orders; then
    part of one order line. Within each, the plan keeps the lead at least as
    heavy as the pup and each trailer within its weight limit in the set, relaxing those only when nothing else fits. Of equal balance, a
    load on which each trailer's Frozen store is its last stop is preferred.

    ``lead_only`` names pup-drop stores: their freight stays on the
    lead and the pup carries only stops before the first of them, so the pup
    is empty before the restricted road.
    """
    lead, pup = slots
    stops = list(route.stops)
    n = len(stops)
    if not n:
        return None
    lead_only_codes = set(lead_only)
    first_lead_only = min(
        (i for i, stop in enumerate(stops) if stop.location_code in lead_only_codes), default=n,
    )
    lines = [stop_lines(stop) for stop in stops]
    weights = [sum(line.weight_lbs for line in group) for group in lines]
    cubes = [sum(line.cube for line in group) for group in lines]
    prefix_weight, prefix_cube = [0.0], [0.0]
    for weight, cube in zip(weights, cubes):
        prefix_weight.append(prefix_weight[-1] + weight)
        prefix_cube.append(prefix_cube[-1] + cube)
    total_weight, total_cube = prefix_weight[-1], prefix_cube[-1]
    blocked = set(unsplittable)
    best: tuple[tuple, TrailerPlan] | None = None
    rule_codes = no_frozen_codes(bundle)
    # Operating policy: where Frozen rides with other freight, of two loads equally balanced prefer
    # the one on which each trailer's Frozen store is its last stop, so the pup's nose can take a second Frozen store.
    frozen_rule = (
        profile_for_bundle(bundle).frozen_last_rule and has_other_freight(stops) and bool(frozen_stop_indexes(stops))
    )

    def _side_mixes_dist_frozen(side: list[tuple[RouteStop, Pieces]]) -> bool:
        if not rule_codes:
            return False
        return mixes_dist_mail_and_frozen(
            (line for _stop, pieces in side for line, share in pieces if share > 1e-9),
            rule_codes,
        )

    def consider(key: tuple, plan: TrailerPlan) -> None:
        nonlocal best
        if _side_mixes_dist_frozen(plan.lead) or _side_mixes_dist_frozen(plan.pup):
            return
        if frozen_rule:
            key = (key[0], plan_misses(plan), *key[1:])
        if best is None or key < best[0]:
            best = (key, plan)

    def whole(index: int) -> tuple[RouteStop, Pieces]:
        return stops[index], [(line, 1.0) for line in lines[index]]

    for cut in range(n + 1):
        if cut > first_lead_only:
            continue
        pup_weight, pup_cube = prefix_weight[cut], prefix_cube[cut]
        lead_weight, lead_cube = total_weight - pup_weight, total_cube - pup_cube
        if not (_side_fits(pup, pup_weight, pup_cube, cut, bundle)
                and _side_fits(lead, lead_weight, lead_cube, n - cut, bundle)):
            continue
        level = balance_level(lead, pup, lead_weight, pup_weight)
        consider(
            (level, 0, balance_gap(lead, pup, lead_weight, pup_weight), cut),
            TrailerPlan(
                lead=[whole(i) for i in range(cut, n)], pup=[whole(i) for i in range(cut)],
                level=level, tier=0,
            ),
        )

    # Routers swap whole stores between the trailers before they split one
    #, so any assignment that keeps the lead heavier through every
    # delivery is a whole-store option too.
    if n <= MAX_SUBSET_STORES:
        for mask in range(1 << n):
            on_pup = [bool(mask & (1 << i)) for i in range(n)]
            if not any(on_pup[i] and not on_pup[i - 1] for i in range(1, n)):
                continue  # a cut, already tried
            if any(on_pup[first_lead_only:]):
                continue  # the pup must be empty before a pup-drop store
            pup_weight = sum(w for w, flag in zip(weights, on_pup) if flag)
            pup_cube = sum(c for c, flag in zip(cubes, on_pup) if flag)
            pup_stops = sum(on_pup)
            lead_weight, lead_cube = total_weight - pup_weight, total_cube - pup_cube
            if not (_side_fits(pup, pup_weight, pup_cube, pup_stops, bundle)
                    and _side_fits(lead, lead_weight, lead_cube, n - pup_stops, bundle)):
                continue
            level = (
                balance_level(lead, pup, lead_weight, pup_weight)
                if _lead_stays_heavier(weights, on_pup) else 2
            )
            consider(
                (level, 0, balance_gap(lead, pup, lead_weight, pup_weight), n + mask),
                TrailerPlan(
                    lead=[whole(i) for i in range(n) if not on_pup[i]],
                    pup=[whole(i) for i in range(n) if on_pup[i]],
                    level=level, tier=0,
                ),
            )

    for index, stop in enumerate(stops):
        if stop.location_code in blocked or index >= first_lead_only:
            continue
        pup_base = SideBase(prefix_weight[index], prefix_cube[index], index)
        lead_base = SideBase(
            total_weight - prefix_weight[index + 1], total_cube - prefix_cube[index + 1],
            n - index - 1,
        )
        scan = StoreScan(stop)
        choice = choose_split(scan, pup_base, lead_base, pup, lead, bundle, receiving_is_lead=False)
        if choice is not None:
            on_pup, on_lead = scan.pieces(choice.units)
            consider(
                (choice.level, choice.tier,
                 balance_gap(lead, pup, choice.other_weight, choice.receiving_weight), index),
                TrailerPlan(
                    lead=[(stop, on_lead), *(whole(i) for i in range(index + 1, n))],
                    pup=[*(whole(i) for i in range(index)), (stop, on_pup)],
                    level=choice.level, tier=choice.tier, split_codes=(stop.location_code,),
                ),
            )
        group = lines[index]
        if 2 <= len(group) <= MAX_SUBSET_LINES:
            for size in range(1, len(group)):
                for chosen in combinations(range(len(group)), size):
                    picked = set(chosen)
                    moved_weight = sum(group[i].weight_lbs for i in picked)
                    moved_cube = sum(group[i].cube for i in picked)
                    if moved_cube <= MIN_SPLIT_CUBE or cubes[index] - moved_cube <= MIN_SPLIT_CUBE:
                        continue
                    pup_weight = pup_base.weight + moved_weight
                    pup_cube = pup_base.cube + moved_cube
                    lead_weight = total_weight - pup_weight
                    lead_cube = total_cube - pup_cube
                    if not (_side_fits(pup, pup_weight, pup_cube, index + 1, bundle)
                            and _side_fits(lead, lead_weight, lead_cube, n - index, bundle)):
                        continue
                    level = balance_level(lead, pup, lead_weight, pup_weight)
                    consider(
                        (level, 1, balance_gap(lead, pup, lead_weight, pup_weight), index),
                        TrailerPlan(
                            lead=[
                                (stop, [(group[i], 1.0) for i in range(len(group)) if i not in picked]),
                                *(whole(i) for i in range(index + 1, n)),
                            ],
                            pup=[
                                *(whole(i) for i in range(index)),
                                (stop, [(group[i], 1.0) for i in sorted(picked)]),
                            ],
                            level=level, tier=1, split_codes=(stop.location_code,),
                        ),
                    )

    # Operating policy: on a set of doubles, store mail or
    # Grocery Distributor may ride in one trailer while Frozen rides in the other, even
    # when one or more stops carry both kinds or when a mandatory commodity slice
    # is smaller than MIN_SPLIT_CUBE.
    if rule_codes and mixes_dist_mail_and_frozen(
        (line for group in lines for line in group), rule_codes,
    ):
        for frozen_on_pup in (True, False):
            # Build mandatory per-stop allocations first, leaving purely neutral
            # stops free to balance between lead and pup.
            fixed_lead: dict[int, list[StopOrderLine]] = {}
            fixed_pup: dict[int, list[StopOrderLine]] = {}
            neutral_indices: list[int] = []
            feasible_polarity = True
            for idx, group in enumerate(lines):
                kinds = [line_kind(line, rule_codes) for line in group]
                has_f = RULE_FROZEN in kinds
                has_k = DIST_MAIL in kinds
                if not has_f and not has_k:
                    if idx >= first_lead_only:
                        fixed_lead[idx] = list(group)
                    else:
                        neutral_indices.append(idx)
                    continue
                lead_part: list[StopOrderLine] = []
                pup_part: list[StopOrderLine] = []
                for line, kind in zip(group, kinds):
                    if kind == RULE_FROZEN:
                        (pup_part if frozen_on_pup else lead_part).append(line)
                    elif kind == DIST_MAIL:
                        (lead_part if frozen_on_pup else pup_part).append(line)
                    else:
                        # Keep neutral lines at a single-kind stop together with
                        # that stop's trailer; at a dual-kind stop put them with
                        # mail/Distributor (Fresh/Grocery) first.
                        if has_f and not has_k:
                            (pup_part if frozen_on_pup else lead_part).append(line)
                        else:
                            (lead_part if frozen_on_pup else pup_part).append(line)
                if idx >= first_lead_only and pup_part:
                    feasible_polarity = False
                    break
                if lead_part and pup_part and stops[idx].location_code in blocked:
                    feasible_polarity = False
                    break
                if lead_part:
                    fixed_lead[idx] = lead_part
                if pup_part:
                    fixed_pup[idx] = pup_part
            if not feasible_polarity:
                continue

            if len(neutral_indices) <= MAX_SUBSET_STORES:
                neutral_masks: Iterable[int] = range(1 << len(neutral_indices))
            else:
                neutral_masks = [(1 << cut) - 1 for cut in range(len(neutral_indices) + 1)]

            for mask in neutral_masks:
                pup_neutral = {
                    neutral_indices[pos]
                    for pos in range(len(neutral_indices))
                    if mask & (1 << pos)
                }
                lead_side: list[tuple[RouteStop, Pieces]] = []
                pup_side: list[tuple[RouteStop, Pieces]] = []
                split_list: list[str] = []
                stop_pup_flags: list[bool] = []
                stop_weights_for_order: list[float] = []
                for idx, stop in enumerate(stops):
                    if idx in neutral_indices:
                        if idx in pup_neutral:
                            pup_side.append(whole(idx))
                            stop_pup_flags.append(True)
                            stop_weights_for_order.append(weights[idx])
                        else:
                            lead_side.append(whole(idx))
                            stop_pup_flags.append(False)
                            stop_weights_for_order.append(weights[idx])
                        continue
                    l_lines = fixed_lead.get(idx)
                    p_lines = fixed_pup.get(idx)
                    if l_lines:
                        lead_side.append((stop, [(line, 1.0) for line in l_lines]))
                    if p_lines:
                        pup_side.append((stop, [(line, 1.0) for line in p_lines]))
                    if l_lines and p_lines:
                        split_list.append(stop.location_code)
                    # Check unloading weight order conservatively: pup unloads its share, lead its share.
                    if p_lines:
                        stop_pup_flags.append(True)
                        stop_weights_for_order.append(sum(line.weight_lbs for line in p_lines))
                    if l_lines:
                        stop_pup_flags.append(False)
                        stop_weights_for_order.append(sum(line.weight_lbs for line in l_lines))
                lead_weight = sum(line.weight_lbs for _s, pcs in lead_side for line, _sh in pcs)
                lead_cube = sum(line.cube for _s, pcs in lead_side for line, _sh in pcs)
                pup_weight = sum(line.weight_lbs for _s, pcs in pup_side for line, _sh in pcs)
                pup_cube = sum(line.cube for _s, pcs in pup_side for line, _sh in pcs)
                if not (_side_fits(pup, pup_weight, pup_cube, len(pup_side), bundle)
                        and _side_fits(lead, lead_weight, lead_cube, len(lead_side), bundle)):
                    continue
                level = (
                    balance_level(lead, pup, lead_weight, pup_weight)
                    if _lead_stays_heavier(stop_weights_for_order, stop_pup_flags) else 2
                )
                tier = 1 if split_list else 0
                consider(
                    (level, tier, balance_gap(lead, pup, lead_weight, pup_weight),
                     2000 + (0 if frozen_on_pup else 1000) + mask),
                    TrailerPlan(
                        lead=lead_side, pup=pup_side, level=level, tier=tier,
                        split_codes=tuple(split_list),
                    ),
                )

    return best[1] if best is not None else None


def plan_from_tours(route: Route, tours: Sequence[RelayDeliveryTour]) -> TrailerPlan | None:
    """Loads of a Sundries relay: trailer 1 is the lead, trailer 2 the pup."""
    by_index = {tour.trailer_index: tour for tour in tours}
    if set(by_index) != {1, 2}:
        return None

    def side(tour: RelayDeliveryTour) -> list[tuple[RouteStop, Pieces]]:
        return [(stop, [(line, 1.0) for line in stop_lines(stop)]) for stop in tour.stops]

    lead, pup = side(by_index[1]), side(by_index[2])
    split = tuple(sorted(
        {stop.location_code for stop, _ in lead} & {stop.location_code for stop, _ in pup}
    ))
    en_route = tuple(sorted({code for tour in tours for code in tour.en_route_codes}))
    return TrailerPlan(lead=lead, pup=pup, split_codes=split, source="relay_tour",
                       tier=2 if split else 0, en_route_codes=en_route)


def _original_lines(route: Route) -> dict[tuple[str, str], StopOrderLine]:
    return {
        (stop.location_code, line.order_id): line
        for stop in route.stops for line in stop_lines(stop)
    }


def _build_load(
    slot: TrailerSlot, number: str | None, side: list[tuple[RouteStop, Pieces]],
    split_codes: Iterable[str], originals: dict[tuple[str, str], StopOrderLine],
    bundle: ConstraintBundle, source: str, en_route_codes: Iterable[str] = (),
) -> TrailerLoad:
    split = set(split_codes)
    on_the_way = set(en_route_codes)
    load_stops: list[TrailerLoadStop] = []
    for stop, pieces in side:
        load_lines = []
        for line, share in pieces:
            piece = line_piece(line, share)
            original = originals.get((stop.location_code, line.order_id))
            if original is not None and original.weight_lbs > 0:
                part = piece.weight_lbs / original.weight_lbs
            elif original is not None and original.cases > 0:
                part = piece.cases / original.cases
            else:
                part = share
            load_lines.append(TrailerLoadLine(
                order_id=piece.order_id, commodity_group=piece.commodity_group,
                commodity_raw=piece.commodity_raw, board_commodity=piece.board_commodity,
                weight_lbs=round(piece.weight_lbs, 1),
                cube=round(piece.cube, 1), cases=piece.cases, share=round(min(part, 1.0), 4),
            ))
        if not load_lines:
            continue
        load_stops.append(TrailerLoadStop(
            location_code=stop.location_code, location_name=stop.location_name,
            weight_lbs=round(sum(line.weight_lbs for line in load_lines), 1),
            cube=round(sum(line.cube for line in load_lines), 1),
            cases=sum(line.cases for line in load_lines), lines=load_lines,
            split=stop.location_code in split,
            en_route=stop.location_code in on_the_way,
        ))
    return TrailerLoad(
        position=slot.position, trailer_config=slot.config, route_number=number,
        stops=load_stops,
        weight_lbs=round(sum(stop.weight_lbs for stop in load_stops), 1),
        cube=round(sum(stop.cube for stop in load_stops), 1),
        cases=sum(stop.cases for stop in load_stops),
        cube_capacity=round(cube_capacity(bundle, slot.config, len(load_stops)), 1),
        weight_limit_lbs=round(slot.weight_limit, 1), source=source,
    )


def route_label(route: Route) -> str:
    if route.route_number and route.pup_route_number:
        return f"{route.route_number}/{route.pup_route_number}"
    return route.route_number or route.route_id


def _commodity(line: TrailerLoadLine) -> str:
    return line.commodity_raw or line.commodity_group or line.order_id


def _findings(route: Route, plan: TrailerPlan, loads: list[TrailerLoad],
              slots: list[TrailerSlot],
              originals: dict[tuple[str, str], StopOrderLine]) -> list[Exception_]:
    label = route_label(route)
    lead, pup = loads
    findings: list[Exception_] = []
    for code in plan.split_codes:
        lead_stop = next((stop for stop in lead.stops if stop.location_code == code), None)
        pup_stop = next((stop for stop in pup.stops if stop.location_code == code), None)
        if lead_stop is None or pup_stop is None:
            continue
        partial = [line for line in pup_stop.lines if line.share < 0.9999]
        if plan.source == "relay_tour" and code in plan.en_route_codes:
            how = (
                "The Sundries relay delivers it once, with both trailers, on the way "
                "."
            )
        elif plan.source == "relay_tour":
            how = (
                "The Sundries driver delivers it from each trailer on that trailer's "
                "own tour."
            )
        elif partial:
            line = partial[0]
            original = originals.get((code, line.order_id))
            original_cases = original.cases if original is not None else line.cases
            how = (
                f"{line.cases:,} of the {original_cases:,} cases of order {line.order_id} "
                f"({_commodity(line)}) ride on the pup and the rest on the lead."
            )
        else:
            names = ", ".join(sorted({_commodity(line) for line in pup_stop.lines}))
            how = f"Whole commodity orders move to the pup: {names}."
        findings.append(Exception_(
            severity="INFO", code="TRAILER_STORE_SPLIT", route_id=route.route_id,
            location_code=code,
            message=(
                f"Store {code} rides on both trailers of {label}: {pup_stop.cube:,.0f} cube "
                f"on the pup ({pup.route_number or 'pup'}) and {lead_stop.cube:,.0f} cube on "
                f"the lead ({lead.route_number or 'lead'}). {how} Acme allows a store "
                "on both trailers of a set when that fits or balances it."
            ),
        ))
    lead_slot, pup_slot = slots
    level = balance_level(lead_slot, pup_slot, lead.weight_lbs, pup.weight_lbs)
    if level == 2:
        findings.append(Exception_(
            severity="WARNING", code="TRAILER_WEIGHT_BALANCE", route_id=route.route_id,
            message=(
                f"{label} ({route.trailer_config}) carries {pup.weight_lbs:,.0f} lb on the pup "
                f"and {lead.weight_lbs:,.0f} lb on the lead. Acme wants the lead "
                "heavier than the pup at all times; move weight to the lead before release."
            ),
        ))
    elif level == 1 and lead_slot.confirmed and lead.weight_lbs > lead_slot.weight_cap + WEIGHT_TOLERANCE:
        rule = (
            f"balances this set as evenly as possible, with at most {lead_slot.weight_cap:,.0f} lb "
            "on the lead"
            if lead_slot.even else
            f"puts at most {lead_slot.weight_cap:,.0f} lb on the lead of this set and the rest "
            "on the pup"
        )
        findings.append(Exception_(
            severity="WARNING", code="TRAILER_WEIGHT_BALANCE", route_id=route.route_id,
            message=(
                f"{label} ({route.trailer_config}) carries {lead.weight_lbs:,.0f} lb on the lead "
                f"and {pup.weight_lbs:,.0f} lb on the pup. Acme {rule}; move "
                "weight from the lead to the pup before release."
            ),
        ))
    elif level == 1 and lead_slot.confirmed:
        findings.append(Exception_(
            severity="WARNING", code="TRAILER_WEIGHT_BALANCE", route_id=route.route_id,
            message=(
                f"{label} ({route.trailer_config}) carries {lead.weight_lbs + pup.weight_lbs:,.0f} lb, "
                f"over the set's {lead_slot.set_weight_limit:,.0f} lb; move freight to another "
                "route before release."
            ),
        ))
    elif level == 1:
        heavy = lead if lead.weight_lbs - lead_slot.weight_cap > pup.weight_lbs - pup_slot.weight_cap else pup
        slot = lead_slot if heavy is lead else pup_slot
        findings.append(Exception_(
            severity="WARNING", code="TRAILER_WEIGHT_BALANCE", route_id=route.route_id,
            message=(
                f"{label} ({route.trailer_config}) carries {lead.weight_lbs:,.0f} lb on the lead "
                f"and {pup.weight_lbs:,.0f} lb on the pup. The {heavy.position} is over the "
                f"provisional {slot.weight_cap:,.0f} lb per trailer, its share of the set's "
                f"{slot.set_weight_limit:,.0f} lb. Acme gave lead limits for 40/40, 45/45, "
                "48/40, 48/28 and 53/28 sets and is asked about this one."
            ),
        ))
    return findings


def stores_split_across_routes(routes: Iterable[Route]) -> set[tuple[str, str]]:
    """(store, temperature group) pairs that already ride on more than one route."""
    seen: dict[tuple[str, str], set[str]] = {}
    for route in routes:
        for stop in route.stops:
            seen.setdefault((stop.location_code, route.temperature_group), set()).add(route.route_id)
    return {key for key, route_ids in seen.items() if len(route_ids) > 1}


def relay_tours(relay: RelayResult | None) -> dict[str, list[RelayDeliveryTour]]:
    """Two-trailer delivery tours of each Sundries relay, by route."""
    tours: dict[str, list[RelayDeliveryTour]] = {}
    for plan in (relay.plans if relay is not None else []):
        if not plan.fits_equipment:
            continue
        for leg in plan.legs:
            if len(leg.delivery_tours) == 2:
                tours[plan.source_route_id] = list(leg.delivery_tours)
    return tours


def apply_trailer_load_plans(
    result: OptimizationResult, bundle: ConstraintBundle, relay: RelayResult | None = None,
) -> None:
    """Set the lead and pup loads of every set and refresh their findings.

    Idempotent: every call replaces the loads, the TRAILER_* findings and, where
    the DC has the Frozen last-stop rule, each set's Frozen findings, which are
    judged on the loads just planned.
    """
    tours = relay_tours(relay)
    split_elsewhere = stores_split_across_routes(result.routes)
    pup_drop = pup_drop_codes(bundle)
    frozen_rule = profile_for_bundle(bundle).frozen_last_rule
    sets: list[Route] = []
    findings: list[Exception_] = []
    for route in result.routes:
        route.trailer_loads = []
        slots = trailer_slots(route, bundle)
        if not slots or not route.stops:
            continue
        sets.append(route)
        lead_only = (
            {stop.location_code for stop in route.stops if stop.location_code in pup_drop}
            if pup_drop and is_pup_drop_set(route.trailer_config) else set()
        )
        plan = None
        if route.route_id in tours:
            plan = plan_from_tours(route, tours[route.route_id])
        if plan is None:
            plan = plan_intact_loads(
                route, slots, bundle,
                unsplittable={
                    code for code, temperature in split_elsewhere
                    if temperature == route.temperature_group
                },
                lead_only=lead_only,
            )
        if plan is None:
            findings.append(Exception_(
                severity="WARNING", code="TRAILER_LOAD_UNPLANNED", route_id=route.route_id,
                message=(
                    f"{route_label(route)} ({route.trailer_config}): no split of its "
                    f"{route.total_cube:,.0f} cube and {route.total_weight_lbs:,.0f} lb "
                    f"between the lead ({slots[0].config}) and the pup ({slots[1].config}) "
                    "fits both trailers"
                    + (
                        f" with the freight for {', '.join(sorted(lead_only))} on the lead "
                        "(the pup is dropped empty before those stores)"
                        if lead_only else ""
                    )
                    + ". Allocate the trailers by hand before sending the plan to WMS."
                ),
            ))
            continue
        originals = _original_lines(route)
        loads = [
            _build_load(slots[0], route.route_number, plan.lead, plan.split_codes, originals,
                        bundle, plan.source, plan.en_route_codes),
            _build_load(slots[1], route.pup_route_number, plan.pup, plan.split_codes, originals,
                        bundle, plan.source, plan.en_route_codes),
        ]
        if slots[1].confirmed and slots[1].set_weight_limit > 0:
            # The pup takes the rest of the set's weight and never
            # more than the lead.
            residual = min(
                slots[1].weight_rating, slots[1].set_weight_limit - loads[0].weight_lbs,
                loads[0].weight_lbs,
            )
            loads[1] = loads[1].model_copy(update={"weight_limit_lbs": round(max(residual, 0.0), 1)})
        route.trailer_loads = loads
        findings.extend(_findings(route, plan, loads, slots, originals))
    from .commodity_rules import dist_mail_frozen_findings

    set_ids = {route.route_id for route in sets}
    rule_codes = no_frozen_codes(bundle)
    if rule_codes:
        for route in sets:
            findings.extend(dist_mail_frozen_findings(route, bundle, rule_codes))
    refreshed: set[str] = set()
    if frozen_rule:
        refreshed = set_ids
        for route in sets:
            findings.extend(frozen_last_findings(route))
    result.exceptions = [
        finding for finding in result.exceptions
        if finding.code not in TRAILER_FINDING_CODES
        and not (finding.code == DIST_MAIL_FINDING_CODE and finding.route_id in set_ids)
        and not (finding.code in FROZEN_FINDING_CODES and finding.route_id in refreshed)
    ] + findings
