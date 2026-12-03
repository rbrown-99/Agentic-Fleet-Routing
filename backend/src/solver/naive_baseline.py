"""Naive baseline calculation for apples-to-apples optimizer savings comparisons."""
from __future__ import annotations

from datetime import date
import math

from ..dc_profiles import service_minutes_for
from ..models import ConstraintBundle, Location, NaiveBaseline, Order
from ..parser.orders_parser import aggregate_demand
from ..run_setup import order_commodity
from .commodity_rules import no_frozen_codes, split_frozen_from_dist_mail
from .constraint_encoder import combine_compatible_demands, trailer_lengths_ft
from .cost_matrix import CostMatrix
from .cost_model import effective_rates, is_short_haul
from .wave_and_equipment import select_primary_depot


def _restore_line_commodities(
    aggregated: dict[tuple[str, str], dict],
    orders: list[Order],
) -> None:
    """Give each planned line its manifest temperature and its board commodity."""
    original_orders = {order.order_id: order for order in orders}
    for bucket in aggregated.values():
        for order_line in bucket["order_lines"]:
            original = original_orders[order_line["order_id"]]
            order_line["temperature_group"] = original.temperature_group
            order_line["board_commodity"] = order_commodity(original)


def _naive_baseline(
    locations_by_code: dict[str, Location],
    aggregated: dict[tuple[str, str], dict],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    depot_code: str,
    *,
    mode: str = "one_truck_per_store",
    stops_per_truck: int = 1,
    include_fixed_cost: bool = True,
    per_mile_override: float | None = None,
    per_stop_override: float | None = None,
    fixed_per_route_override: float | None = None,
    plan_date: date | None = None,
) -> NaiveBaseline:
    """Compute a naive baseline using the same cost model and cold-chain rules as the optimizer."""
    rates = effective_rates(bundle, plan_date)
    stop_charge = (
        per_stop_override if per_stop_override is not None else rates.stop_charge
    )
    yard_pay = (
        fixed_per_route_override
        if fixed_per_route_override is not None
        else rates.yard_pay
    )
    if not include_fixed_cost:
        yard_pay = 0.0
    cpm_override = per_mile_override

    depot_idx = matrix.index_of(depot_code)
    rule_codes = no_frozen_codes(bundle)
    store_buckets: list[tuple[str, dict]] = [
        (code, part)
        for (code, _temp), bucket in aggregated.items()
        for part in split_frozen_from_dist_mail([bucket], rule_codes)[0]
    ]

    naive_routes: list[list[int]] = []
    total_stop_visits = 0

    if mode == "one_truck_per_stop":
        for code, _ in store_buckets:
            if code == depot_code or code not in locations_by_code:
                continue
            try:
                naive_routes.append([matrix.index_of(code)])
            except ValueError:
                continue
        total_stop_visits = len(naive_routes)
        description = (
            "One dedicated truck per (store, temperature group), round-trip from depot"
        )

    elif mode in ("one_truck_per_store", "one_truck_per_temp_group"):
        ref_cube = max(
            (t.max_cube_1stop for t in bundle.trailer_types), default=4000.0
        )
        ref_weight = max(
            (t.max_weight_lbs for t in bundle.trailer_types), default=45000.0
        )
        for code, bucket in store_buckets:
            if code == depot_code or code not in locations_by_code:
                continue
            try:
                store_idx = matrix.index_of(code)
            except ValueError:
                continue
            cube_trucks = (
                math.ceil(max(0.0, bucket["cube"]) / ref_cube) if ref_cube > 0 else 1
            )
            weight_trucks = (
                math.ceil(max(0.0, bucket["weight_lbs"]) / ref_weight)
                if ref_weight > 0
                else 1
            )
            trucks_for_bucket = max(1, cube_trucks, weight_trucks)
            for _ in range(trucks_for_bucket):
                naive_routes.append([store_idx])
        total_stop_visits = len(naive_routes)
        description = (
            "One round-trip truck per (store, temp group), splitting when "
            f"demand exceeds the largest trailer (cube={ref_cube:.0f}, "
            f"weight={ref_weight:.0f}lbs)"
        )
        mode = "one_truck_per_store"

    elif mode == "k_stops_per_truck":
        k = max(1, int(stops_per_truck))
        candidates: list[tuple[float, int, str]] = []
        seen_codes_k: set[str] = set()
        for (code, _), _ in aggregated.items():
            if (
                code == depot_code
                or code in seen_codes_k
                or code not in locations_by_code
            ):
                continue
            try:
                idx = matrix.index_of(code)
            except ValueError:
                continue
            d = matrix.distances_miles[depot_idx][idx]
            candidates.append((d, idx, code))
            seen_codes_k.add(code)
        candidates.sort()
        ordered_idxs = [idx for _, idx, _ in candidates]
        for i in range(0, len(ordered_idxs), k):
            chunk = ordered_idxs[i : i + k]
            if chunk:
                naive_routes.append(chunk)
        total_stop_visits = sum(len(r) for r in naive_routes)
        description = (
            f"Hand-grouped {k}-stop trucks (distance-sorted from depot), round-trip"
        )

    else:
        raise ValueError(f"unknown naive baseline mode {mode!r}")

    ref_trailer = max(
        bundle.trailer_types, key=lambda t: t.max_cube_1stop, default=None
    )
    ref_is_combo = (
        trailer_lengths_ft(ref_trailer.trailer_config)[1] if ref_trailer else True
    )

    total_miles = 0.0
    line_haul_cost = 0.0
    non_drive_cost = 0.0
    total_drive_minutes = 0.0
    total_non_drive_minutes = 0.0
    service_min = service_minutes_for(bundle)
    for stops in naive_routes:
        prev = depot_idx
        r_miles = 0.0
        r_minutes = 0.0
        for idx in stops:
            r_miles += matrix.distances_miles[prev][idx]
            r_minutes += matrix.times_minutes[prev][idx] + service_min
            prev = idx
        r_miles += matrix.distances_miles[prev][depot_idx]
        r_minutes += matrix.times_minutes[prev][depot_idx]
        total_miles += r_miles
        if rates.minute_card is not None:
            non_drive_minutes = service_min * len(stops)
            total_drive_minutes += r_minutes - non_drive_minutes
            total_non_drive_minutes += non_drive_minutes
            line_haul_cost += (
                r_minutes - non_drive_minutes
            ) * rates.minute_card.drive_per_minute
            non_drive_cost += (
                non_drive_minutes * rates.minute_card.non_drive_per_minute
            )
        elif is_short_haul(r_miles):
            line_haul_cost += rates.hourly * (r_minutes / 60.0)
        else:
            cpm = (
                cpm_override
                if cpm_override is not None
                else rates.cpm(ref_is_combo)
            )
            line_haul_cost += cpm * r_miles

    total_routes = len(naive_routes)
    miles_cost = line_haul_cost
    stop_cost = (
        non_drive_cost
        if rates.minute_card is not None
        else total_stop_visits * stop_charge
    )
    fixed_cost = total_routes * yard_pay
    total_cost = miles_cost + stop_cost + fixed_cost

    repr_cpm = cpm_override if cpm_override is not None else rates.cpm(ref_is_combo)
    return NaiveBaseline(
        total_routes=total_routes,
        total_miles=round(total_miles, 2),
        total_cost_usd=round(total_cost, 2),
        mode=mode,
        description=description,
        cost_breakdown={
            "miles_cost": round(miles_cost, 2),
            "stop_cost": round(stop_cost, 2),
            "fixed_cost": round(fixed_cost, 2),
            "total": round(total_cost, 2),
        },
        rate_card={
            **(
                {
                    "drive_per_minute": rates.minute_card.drive_per_minute,
                    "non_drive_per_minute": rates.minute_card.non_drive_per_minute,
                    "fixed_per_trip": yard_pay,
                }
                if rates.minute_card is not None
                else {}
            ),
            "per_mile": round(repr_cpm, 2),
            "per_stop": round(stop_charge, 2),
            "fixed_per_route": round(yard_pay, 2),
            "cpm_doubles": rates.cpm_doubles,
            "cpm_singles": rates.cpm_singles,
            "hourly_rate": rates.hourly,
            "stop_charge": round(stop_charge, 2),
            "yard_pay": round(yard_pay, 2),
        },
        options={
            **(
                {
                    "drive_minutes": total_drive_minutes,
                    "non_drive_minutes": total_non_drive_minutes,
                }
                if rates.minute_card is not None
                else {}
            ),
            "mode": mode,
            "stops_per_truck": stops_per_truck,
            "include_fixed_cost": include_fixed_cost,
            "total_stop_visits": total_stop_visits,
        },
    )


def compute_naive_baseline(
    orders: list[Order],
    locations: list[Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    mode: str = "one_truck_per_store",
    stops_per_truck: int = 1,
    include_fixed_cost: bool = True,
    per_mile_override: float | None = None,
    per_stop_override: float | None = None,
    fixed_per_route_override: float | None = None,
    plan_date: date | None = None,
) -> NaiveBaseline:
    """Public entrypoint to recompute the naive baseline with custom options."""
    locations_by_code = {loc.location_code: loc for loc in locations}
    depot = select_primary_depot(locations, orders)
    if depot is None:
        raise ValueError("no DC location found for baseline computation")
    baseline_orders, _ = combine_compatible_demands(orders, locations, bundle)
    aggregated = aggregate_demand(baseline_orders)
    _restore_line_commodities(aggregated, orders)
    return _naive_baseline(
        locations_by_code,
        aggregated,
        matrix,
        bundle,
        depot.location_code,
        mode=mode,
        stops_per_truck=stops_per_truck,
        include_fixed_cost=include_fixed_cost,
        per_mile_override=per_mile_override,
        per_stop_override=per_stop_override,
        fixed_per_route_override=fixed_per_route_override,
        plan_date=plan_date,
    )
