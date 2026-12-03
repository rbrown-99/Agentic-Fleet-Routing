"""Trailer right-sizing, out-of-valley upsizing, state combo legality, and oversize set opportunities."""
from __future__ import annotations

from datetime import date
import math

from ..models import (
    ConstraintBundle,
    CostBreakdown,
    CostLine,
    Location,
    OversizeSetOpportunity,
    Route,
    TrailerConfig,
)
from .commodity_rules import mixes_dist_mail_and_frozen, no_frozen_codes
from .constraint_encoder import (
    effective_weight_capacity,
    largest_legal_combo,
    route_stop_cap,
    state_combo_legal,
    three_axle_blocked_states,
    trailer_allowed_for_stop,
    trailer_lengths_ft,
)
from .cost_model import (
    effective_rates,
    route_cost,
    route_cost_breakdown,
    route_drive_minutes,
)
from .trailer_loading import is_double_set, plan_intact_loads, trailer_slots

LONG_HAUL_MILES = 300
DOUBLES_ONE_WAY_MILES = 120.0
OVERSIZE_SET_TOLERANCE_PCT = 0.05


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle miles between two lat/lon points."""
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(h))


def _attach_cost_breakdowns(
    routes: list[Route],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> None:
    """Attach the itemized cost math to every route for the drawer's Cost math section."""
    rates = effective_rates(bundle, plan_date)
    for r in routes:
        if r.cost_breakdown is not None:
            continue
        is_combo = trailer_lengths_ft(r.trailer_config)[1]
        lines, total = route_cost_breakdown(
            total_miles=r.total_miles,
            total_minutes=r.total_minutes,
            drive_minutes=route_drive_minutes(r),
            n_stops=len(r.stops),
            is_combo=is_combo,
            rates=rates,
        )
        r.cost_breakdown = CostBreakdown(
            lines=[CostLine(**ln) for ln in lines],
            total=total,
        )
        if rates.minute_card is not None:
            r.estimated_cost_usd = total


def _enforce_state_combo_legality(
    routes: list[Route],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> int:
    """Swap any combo illegal in a state it traverses down to the largest legal combo that still fits."""
    rates = effective_rates(bundle, plan_date)
    swapped = 0
    for r in routes:
        if not r.stops:
            continue
        states = r.states_traversed or []
        if state_combo_legal(r.trailer_config, states):
            continue
        if not trailer_lengths_ft(r.trailer_config)[1]:
            continue
        n_stops = len(r.stops)
        legal = largest_legal_combo(
            bundle,
            states,
            total_cube=r.total_cube,
            total_weight_lbs=r.total_weight_lbs,
            n_stops=n_stops,
        )
        if legal is None:
            continue
        prev = r.trailer_config
        weight_cap = effective_weight_capacity(bundle, legal, states)
        degr = bundle.degradation_for(legal.trailer_config)
        cube_cap = degr.cube_for_stops(n_stops) if degr else legal.max_cube_1stop
        if r.rightsized_from is None:
            r.rightsized_from = prev
        r.trailer_config = legal.trailer_config
        r.weight_capacity_lbs = round(weight_cap, 1)
        r.cube_capacity = round(cube_cap, 1)
        r.weight_utilization = round(
            r.total_weight_lbs / weight_cap if weight_cap else 0.0, 4
        )
        r.cube_utilization = round(
            r.total_cube / cube_cap if cube_cap else 0.0, 4
        )
        r.estimated_cost_usd = round(
            route_cost(
                total_miles=r.total_miles,
                total_minutes=r.total_minutes,
                drive_minutes=route_drive_minutes(r),
                n_stops=n_stops,
                is_combo=True,
                rates=rates,
            ),
            2,
        )
        r.cost_breakdown = None
        swapped += 1
    return swapped


def _rightsize_trailers(
    routes: list[Route],
    bundle: ConstraintBundle,
    locations_by_code: dict[str, Location],
    *,
    plan_date: date | None = None,
    preserve_long_haul_sets: bool = True,
) -> None:
    """Swap each route's trailer to the smallest legal config in the fleet that fits its load."""
    rates = effective_rates(bundle, plan_date)
    fleet = sorted(
        bundle.trailer_types,
        key=lambda t: (t.max_cube_1stop, t.max_weight_lbs, t.max_stops),
    )

    def _trailer_allowed_for_route(trailer_config: str, route: Route) -> bool:
        is_dsd = len(route.stops) <= 1
        for s in route.stops:
            loc = locations_by_code.get(s.location_code)
            if loc is None:
                continue
            ok, _why = trailer_allowed_for_stop(
                trailer_config, loc, route_is_dsd=is_dsd
            )
            if not ok:
                return False
        return True

    rule_codes = no_frozen_codes(bundle)

    for r in routes:
        if not r.stops:
            continue
        if not preserve_long_haul_sets and r.consolidated_set:
            continue
        n_stops = len(r.stops)
        states = r.states_traversed or []
        current_trailer = bundle.trailer(r.trailer_config)
        if not current_trailer:
            continue
        route_mixes_dist_frozen = bool(rule_codes) and mixes_dist_mail_and_frozen(
            (line for s in r.stops for line in s.orders),
            rule_codes,
        )
        chosen = None
        for cand in fleet:
            if cand.trailer_config == current_trailer.trailer_config:
                if _trailer_allowed_for_route(cand.trailer_config, r):
                    break
                continue
            if route_mixes_dist_frozen and not is_double_set(cand.trailer_config):
                continue
            degr = bundle.degradation_for(cand.trailer_config)
            cube_cap = degr.cube_for_stops(n_stops) if degr else cand.max_cube_1stop
            weight_cap = effective_weight_capacity(bundle, cand, states)
            if r.total_cube > cube_cap + 0.5:
                continue
            if r.total_weight_lbs > weight_cap + 1.0:
                continue
            if n_stops > route_stop_cap(cand, r.stops, r.temperature_group):
                continue
            if three_axle_blocked_states(cand.trailer_config, states):
                continue
            if not _trailer_allowed_for_route(cand.trailer_config, r):
                continue
            if route_mixes_dist_frozen:
                cand_route = r.model_copy(update={"trailer_config": cand.trailer_config})
                slots = trailer_slots(cand_route, bundle)
                if not slots or plan_intact_loads(cand_route, slots, bundle) is None:
                    continue
            chosen = cand
            break

        if chosen is None or chosen.trailer_config == current_trailer.trailer_config:
            continue

        current_is_combo = trailer_lengths_ft(current_trailer.trailer_config)[1]
        chosen_is_combo = trailer_lengths_ft(chosen.trailer_config)[1]
        if (
            preserve_long_haul_sets
            and r.total_miles > LONG_HAUL_MILES
            and current_is_combo
            and not chosen_is_combo
            and _trailer_allowed_for_route(current_trailer.trailer_config, r)
        ):
            continue

        new_degr = bundle.degradation_for(chosen.trailer_config)
        new_cube_cap = (
            new_degr.cube_for_stops(n_stops) if new_degr else chosen.max_cube_1stop
        )
        new_weight_cap = effective_weight_capacity(bundle, chosen, states)
        r.rightsized_from = current_trailer.trailer_config
        r.trailer_config = chosen.trailer_config
        r.weight_capacity_lbs = round(new_weight_cap, 1)
        r.cube_capacity = round(new_cube_cap, 1)
        r.weight_utilization = round(
            (r.total_weight_lbs / new_weight_cap) if new_weight_cap > 0 else 0.0, 4
        )
        r.cube_utilization = round(
            (r.total_cube / new_cube_cap) if new_cube_cap > 0 else 0.0, 4
        )
        r.estimated_cost_usd = round(
            route_cost(
                total_miles=r.total_miles,
                total_minutes=r.total_minutes,
                drive_minutes=route_drive_minutes(r),
                n_stops=n_stops,
                is_combo=trailer_lengths_ft(chosen.trailer_config)[1],
                rates=rates,
            ),
            2,
        )


def _upsize_out_of_valley_singles(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> int:
    """Put out-of-valley single-trailer routes on the largest legal single (Acme SLC)."""
    rates = effective_rates(bundle, plan_date)
    singles = sorted(
        (t for t in bundle.trailer_types if not trailer_lengths_ft(t.trailer_config)[1]),
        key=lambda t: (-t.max_cube_1stop, t.max_weight_lbs, -t.max_stops),
    )
    if not singles:
        return 0
    depot = locations_by_code.get(depot_location.location_code, depot_location)

    def _allowed(trailer_config: str, route: Route) -> bool:
        is_dsd = len(route.stops) <= 1
        for s in route.stops:
            loc = locations_by_code.get(s.location_code)
            if loc is None:
                continue
            ok, _why = trailer_allowed_for_stop(
                trailer_config, loc, route_is_dsd=is_dsd
            )
            if not ok:
                return False
        return True

    changed = 0
    for r in routes:
        if not r.stops or trailer_lengths_ft(r.trailer_config)[1]:
            continue
        one_way = max(
            (
                _haversine_miles(
                    depot.latitude, depot.longitude, s.latitude, s.longitude
                )
                for s in r.stops
            ),
            default=0.0,
        )
        if one_way < DOUBLES_ONE_WAY_MILES:
            continue
        current = bundle.trailer(r.trailer_config)
        if current is None:
            continue
        n_stops = len(r.stops)
        states = r.states_traversed or []
        for cand in singles:
            if cand.trailer_config == current.trailer_config:
                break
            if cand.max_cube_1stop < current.max_cube_1stop:
                break
            if n_stops > cand.max_stops:
                continue
            if three_axle_blocked_states(cand.trailer_config, states):
                continue
            degr = bundle.degradation_for(cand.trailer_config)
            cube_cap = degr.cube_for_stops(n_stops) if degr else cand.max_cube_1stop
            weight_cap = effective_weight_capacity(bundle, cand, states)
            if r.total_cube > cube_cap + 0.5 or r.total_weight_lbs > weight_cap + 1.0:
                continue
            if not _allowed(cand.trailer_config, r):
                continue
            if r.rightsized_from is None:
                r.rightsized_from = current.trailer_config
            r.trailer_config = cand.trailer_config
            r.weight_capacity_lbs = round(weight_cap, 1)
            r.cube_capacity = round(cube_cap, 1)
            r.weight_utilization = round(
                (r.total_weight_lbs / weight_cap) if weight_cap > 0 else 0.0, 4
            )
            r.cube_utilization = round(
                (r.total_cube / cube_cap) if cube_cap > 0 else 0.0, 4
            )
            r.estimated_cost_usd = round(
                route_cost(
                    total_miles=r.total_miles,
                    total_minutes=r.total_minutes,
                    drive_minutes=route_drive_minutes(r),
                    n_stops=n_stops,
                    is_combo=False,
                    rates=rates,
                ),
                2,
            )
            changed += 1
            break
    return changed


def _upsize_out_of_valley_sets(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> int:
    """Put out-of-valley sets of doubles on the largest legal combination (Acme SLC)."""
    rates = effective_rates(bundle, plan_date)
    combos = sorted(
        (t for t in bundle.trailer_types if trailer_lengths_ft(t.trailer_config)[1]),
        key=lambda t: (-t.max_cube_1stop, t.max_weight_lbs, -t.max_stops),
    )
    if not combos:
        return 0
    depot = locations_by_code.get(depot_location.location_code, depot_location)

    def _allowed(trailer_config: str, route: Route) -> bool:
        if route.consolidated_set:
            return True
        for s in route.stops:
            loc = locations_by_code.get(s.location_code)
            if loc is None:
                continue
            ok, _why = trailer_allowed_for_stop(
                trailer_config, loc, route_is_dsd=False
            )
            if not ok:
                return False
        return True

    changed = 0
    for r in routes:
        if not r.stops or not trailer_lengths_ft(r.trailer_config)[1]:
            continue
        one_way = max(
            (
                _haversine_miles(
                    depot.latitude, depot.longitude, s.latitude, s.longitude
                )
                for s in r.stops
            ),
            default=0.0,
        )
        if one_way < DOUBLES_ONE_WAY_MILES:
            continue
        current = bundle.trailer(r.trailer_config)
        if current is None:
            continue
        n_stops = len(r.stops)
        states = r.states_traversed or []
        for cand in combos:
            if cand.trailer_config == current.trailer_config:
                break
            if cand.max_cube_1stop < current.max_cube_1stop:
                break
            if n_stops > cand.max_stops:
                continue
            if not state_combo_legal(cand.trailer_config, states):
                continue
            degr = bundle.degradation_for(cand.trailer_config)
            cube_cap = degr.cube_for_stops(n_stops) if degr else cand.max_cube_1stop
            weight_cap = effective_weight_capacity(bundle, cand, states)
            if r.total_cube > cube_cap + 0.5 or r.total_weight_lbs > weight_cap + 1.0:
                continue
            if not _allowed(cand.trailer_config, r):
                continue
            if r.rightsized_from is None:
                r.rightsized_from = current.trailer_config
            r.trailer_config = cand.trailer_config
            r.weight_capacity_lbs = round(weight_cap, 1)
            r.cube_capacity = round(cube_cap, 1)
            r.weight_utilization = round(
                (r.total_weight_lbs / weight_cap) if weight_cap > 0 else 0.0, 4
            )
            r.cube_utilization = round(
                (r.total_cube / cube_cap) if cube_cap > 0 else 0.0, 4
            )
            r.estimated_cost_usd = round(
                route_cost(
                    total_miles=r.total_miles,
                    total_minutes=r.total_minutes,
                    drive_minutes=route_drive_minutes(r),
                    n_stops=n_stops,
                    is_combo=True,
                    rates=rates,
                ),
                2,
            )
            r.cost_breakdown = None
            changed += 1
            break
    return changed


def _oversize_set_opportunities(
    routes: list[Route],
    splits: list,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    tolerance_pct: float = OVERSIZE_SET_TOLERANCE_PCT,
) -> list[OversizeSetOpportunity]:
    """Split stores whose whole load would ride one legal set, just over rating."""
    by_id = {r.route_id: r for r in routes}
    out: list[OversizeSetOpportunity] = []
    for split in splits:
        legs = [by_id.get(rid) for rid in split.route_ids]
        if any(r is None for r in legs):
            continue
        if not all(
            len(r.stops) == 1 and r.stops[0].location_code == split.location_code
            for r in legs
        ):
            continue
        loc = locations_by_code.get(split.location_code)
        if loc is None:
            continue
        best: tuple[TrailerConfig, float, float] | None = None
        for cand in sorted(
            (t for t in bundle.trailer_types if trailer_lengths_ft(t.trailer_config)[1]),
            key=lambda t: -t.max_cube_1stop,
        ):
            allowed, _why = trailer_allowed_for_stop(
                cand.trailer_config, loc, route_is_dsd=True
            )
            if not allowed:
                continue
            if not state_combo_legal(cand.trailer_config, [loc.state] if loc.state else []):
                continue
            degr = bundle.degradation_for(cand.trailer_config)
            cube_cap = degr.cube_for_stops(1) if degr else cand.max_cube_1stop
            weight_cap = effective_weight_capacity(
                bundle, cand, [loc.state] if loc.state else []
            )
            best = (cand, cube_cap, weight_cap)
            break
        if best is None:
            continue
        cand, cube_cap, weight_cap = best
        if split.total_weight_lbs > weight_cap:
            continue
        over = split.total_cube - cube_cap
        if over <= 0 or cube_cap <= 0:
            continue
        if over / cube_cap > tolerance_pct:
            continue
        out.append(
            OversizeSetOpportunity(
                location_code=split.location_code,
                location_name=split.location_name,
                route_ids=list(split.route_ids),
                temperature_group=split.temperature_group,
                trailer_config=cand.trailer_config,
                total_weight_lbs=round(split.total_weight_lbs, 1),
                total_cube=round(split.total_cube, 1),
                cube_capacity=round(cube_cap, 1),
                weight_capacity_lbs=round(weight_cap, 1),
                cube_over=round(over, 1),
                cube_over_pct=round(over / cube_cap * 100.0, 2),
                routes_saved=len(split.route_ids) - 1,
            )
        )
    return out
