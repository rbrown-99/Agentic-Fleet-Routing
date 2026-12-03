"""Shared deterministic plan editing, finalization, and undo/reset history.

Every post-solve manual mutation (whole-stop moves, partial order-line or cube
splits, multi-stop / whole-route merges, spinning off a new route, swapping a
route's trailer equipment, oversize set approvals, and acknowledgements) flows
through :func:`recompute_and_finalize_plan` so sequence, arrivals, repeat
deliveries, trailer load plans, HOS relays, validation findings, split records,
and engine-solve variance stay consistent.
"""
from __future__ import annotations

import copy
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable

from fastapi import APIRouter, Body, HTTPException
from starlette.concurrency import run_in_threadpool

from .. import plan_events
from ..config import settings
from ..dc_profiles import profile_for_bundle, service_minutes_for
from ..models import CostBreakdown, MultiTempDelivery, Route, RouteStop, SplitFinding, StopOrderLine
from ..solver import CostMatrixError, validate_routes
from ..solver.constraint_encoder import (
    effective_weight_capacity,
    mixed_temperature_label,
    trailer_lengths_ft,
)
from ..solver.cost_matrix import _haversine_miles  # type: ignore[attr-defined]
from ..solver.cost_model import Rates, effective_rates, route_cost_breakdown
from ..solver.relay_solver import (
    apply_hos_relays,
    build_and_materialize_explicit_relays,
    clear_relay_artifacts,
)
from ..solver.repeat_delivery import apply_repeat_deliveries
from ..solver.route_weight_rule import route_weight_limit
from ..solver.routing_contract import finalize_scenario_result
from ..solver.trailer_loading import apply_trailer_load_plans, is_double_set
from ..solver.vrp_solver import _pick_run_day, refresh_trailer_body, select_primary_depot
from ..state import store

router = APIRouter(prefix="/api/plan-edits", tags=["plan-edits"])

ROAD_FACTOR = 1.3
AVG_TRUCK_SPEED_MPH = 55.0
ENGINE_MILES_NOTE_PREFIX = "Miles vs engine solve:"
MANUAL_EDIT_NOTE_PREFIX = "Manual edit:"
ENGINE_VARIANCE_TARGET_PCT = 1.0
MAX_EDIT_HISTORY = 20
NEW_ROUTE_SENTINEL = "__new__"

_HISTORY_KEY = "edit_history"
_ENGINE_SNAPSHOT_KEY = "engine_solve_snapshot"


def leg_miles_minutes(a, b) -> tuple[float, float]:
    """Great-circle distance + drive time fallback for uncached legs."""
    miles = _haversine_miles(a, b) * ROAD_FACTOR
    minutes = (miles / AVG_TRUCK_SPEED_MPH) * 60.0
    return miles, minutes


class LegLookup:
    """Road miles and minutes from the plan's matrix, with haversine fallback."""

    def __init__(self, matrix) -> None:
        self.matrix = matrix
        codes = getattr(matrix, "location_codes", None) or []
        self.index = {code: i for i, code in enumerate(codes)}
        self.estimated_legs = 0

    def __call__(self, a, b) -> tuple[float, float]:
        ia = self.index.get(getattr(a, "location_code", None))
        ib = self.index.get(getattr(b, "location_code", None))
        if ia is not None and ib is not None:
            return float(self.matrix.distances_miles[ia][ib]), float(self.matrix.times_minutes[ia][ib])
        self.estimated_legs += 1
        return leg_miles_minutes(a, b)


def recompute_route(route: Route, depot, locations_by_code: dict, bundle, rates: Rates, leg=None) -> None:
    """Mutate ``route`` so miles, minutes, capacities, cost, and stop arrivals match its stops."""
    leg = leg or leg_miles_minutes
    if not route.stops:
        route.total_miles = 0.0
        route.total_minutes = 0.0
        route.drive_minutes = 0.0
        route.total_weight_lbs = 0.0
        route.total_cube = 0.0
        route.weight_utilization = 0.0
        route.cube_utilization = 0.0
        route.estimated_cost_usd = 0.0
        route.on_time = True
        route.states_traversed = []
        return

    miles = 0.0
    minutes = 0.0
    weight = 0.0
    cube = 0.0
    states: set[str] = set()
    on_time = True

    prev = depot
    start = getattr(route, "departure_minutes", None) or 0.0
    clock = start
    service_min = service_minutes_for(bundle)
    service_total = 0.0
    for i, stop in enumerate(route.stops, start=1):
        loc = locations_by_code.get(stop.location_code)
        if not loc:
            continue
        stop_service = (
            float(stop.service_minutes)
            if getattr(stop, "service_minutes", None) is not None else service_min
        )
        service_total += stop_service
        leg_mi, leg_min = leg(prev, loc)
        miles += leg_mi
        minutes += leg_min + stop_service
        clock += leg_min
        stop.sequence = i
        stop.arrival_minutes_from_start = round(clock, 1)
        stop.departure_minutes_from_start = round(clock + stop_service, 1)
        stop.latitude = loc.latitude
        stop.longitude = loc.longitude
        stop.location_name = loc.location_name
        wc_min = loc.window_close_minutes()
        stop_on_time = clock <= wc_min
        stop.window_close_minutes = float(wc_min)
        stop.window_margin_minutes = round(float(wc_min - clock), 1)
        stop.on_time = stop_on_time
        on_time = on_time and stop_on_time
        clock += stop_service
        weight += stop.weight_delivered_lbs
        cube += stop.cube_delivered
        states.add(loc.state)
        prev = loc

    back_mi, back_min = leg(prev, depot)
    miles += back_mi
    minutes += back_min

    # Operating policy: on a 40+40 pup-drop route, the tractor returns
    # from the restricted tail to the stop where the pup emptied out before heading back to the DC.
    from ..solver.pup_drop import pup_drop_codes, pup_drop_staging_detour

    restricted_pup = pup_drop_codes(bundle)
    if restricted_pup and route.stops:
        def _code_leg(a_code: str, b_code: str) -> tuple[float, float]:
            loc_a = depot if a_code == depot.location_code else locations_by_code.get(a_code)
            loc_b = depot if b_code == depot.location_code else locations_by_code.get(b_code)
            if loc_a is None or loc_b is None:
                return 0.0, 0.0
            return leg(loc_a, loc_b)

        _staging, extra_pup_mi, extra_pup_min = pup_drop_staging_detour(
            route.trailer_config,
            [s.location_code for s in route.stops],
            restricted_pup,
            depot.location_code,
            _code_leg,
        )
        miles += extra_pup_mi
        minutes += extra_pup_min

    trailer = bundle.trailer(route.trailer_config)
    if trailer is None:
        from ..dc_profiles import profile_for_bundle
        dm_r = profile_for_bundle(bundle).express_rule
        if dm_r is not None and route.trailer_config == dm_r.trailer_config:
            from ..models import TrailerConfig
            trailer = TrailerConfig(
                trailer_config=dm_r.trailer_config,
                description=dm_r.trailer_description,
                max_weight_lbs=dm_r.max_weight_lbs,
                max_cube_1stop=dm_r.max_cube,
                max_stops=dm_r.max_stops,
            )
    degr = bundle.degradation_for(route.trailer_config)
    if trailer:
        eff_w = effective_weight_capacity(bundle, trailer, sorted(states))
        eff_w, _ = route_weight_limit(bundle, eff_w, route.stops, locations_by_code)
        eff_c = degr.cube_for_stops(len(route.stops)) if degr else trailer.max_cube_1stop
    else:
        eff_w = route.weight_capacity_lbs or 1.0
        eff_c = route.cube_capacity or 1.0

    route.total_miles = round(miles, 2)
    route.total_minutes = minutes if rates.minute_card is not None else round(minutes, 1)
    route.stop_times_include_service = False
    route.drive_minutes = max(0.0, minutes - service_total)
    route.total_weight_lbs = round(weight, 1)
    route.total_cube = round(cube, 1)
    route.weight_capacity_lbs = round(eff_w, 1)
    route.cube_capacity = round(eff_c, 1)
    route.weight_utilization = round((weight / eff_w) if eff_w > 0 else 0.0, 4)
    route.cube_utilization = round((cube / eff_c) if eff_c > 0 else 0.0, 4)
    cost_lines, total_cost = route_cost_breakdown(
        total_miles=miles,
        total_minutes=minutes,
        drive_minutes=route.drive_minutes,
        n_stops=len(route.stops),
        is_combo=trailer_lengths_ft(route.trailer_config)[1],
        rates=rates,
    )
    route.estimated_cost_usd = total_cost
    route.cost_breakdown = CostBreakdown(lines=cost_lines, total=total_cost)
    route.on_time = on_time
    route.states_traversed = sorted(states)


def refresh_plan_totals(result) -> None:
    """Recompute fleet-wide totals and savings after routes were edited."""
    result.total_routes = len(result.routes)
    result.total_miles = round(sum(r.total_miles for r in result.routes), 2)
    result.total_cost_usd = round(sum(r.estimated_cost_usd for r in result.routes), 2)
    if result.routes:
        result.average_weight_utilization = round(
            sum(r.weight_utilization for r in result.routes) / len(result.routes), 4,
        )
        result.average_cube_utilization = round(
            sum(r.cube_utilization for r in result.routes) / len(result.routes), 4,
        )
    if result.naive_baseline and result.naive_baseline.total_cost_usd > 0:
        savings = result.naive_baseline.total_cost_usd - result.total_cost_usd
        result.savings_usd = round(savings, 2)
        result.savings_percent = round(savings / result.naive_baseline.total_cost_usd * 100, 2)


def rejoin_order_lines(lines: Iterable[StopOrderLine]) -> list[StopOrderLine]:
    """Merge split shares of the same ``order_id`` when coalescing stops on one truck."""
    by_order: dict[str, StopOrderLine] = {}
    for line in lines:
        existing = by_order.get(line.order_id)
        if existing is None:
            by_order[line.order_id] = line.model_copy(deep=True)
        else:
            pallets = None
            if existing.pallets is not None or line.pallets is not None:
                pallets = round(float(existing.pallets or 0.0) + float(line.pallets or 0.0), 4)
            by_order[line.order_id] = existing.model_copy(update={
                "weight_lbs": round(existing.weight_lbs + line.weight_lbs, 4),
                "cube": round(existing.cube + line.cube, 4),
                "cases": existing.cases + line.cases,
                "pallets": pallets,
            })
    return list(by_order.values())


def coalesce_stop_into_route(
    dst: Route,
    incoming: RouteStop,
    *,
    target_index: int | None = None,
) -> tuple[RouteStop, bool, int]:
    """Insert ``incoming`` onto ``dst``, merging if ``dst`` already visits that store.

    Returns ``(resulting_stop, merged_into_existing, final_index)``.
    """
    existing = next((s for s in dst.stops if s.location_code == incoming.location_code), None)
    if existing is not None:
        merged_orders = rejoin_order_lines([*existing.orders, *incoming.orders])
        existing.orders = merged_orders
        existing.order_ids = list(dict.fromkeys([*existing.order_ids, *incoming.order_ids]))
        if merged_orders:
            existing.weight_delivered_lbs = round(sum(o.weight_lbs for o in merged_orders), 4)
            existing.cube_delivered = round(sum(o.cube for o in merged_orders), 4)
        else:
            existing.weight_delivered_lbs = round(existing.weight_delivered_lbs + incoming.weight_delivered_lbs, 4)
            existing.cube_delivered = round(existing.cube_delivered + incoming.cube_delivered, 4)
        existing.is_crossdock = existing.is_crossdock or incoming.is_crossdock
        existing.cross_dock_for = list(dict.fromkeys([*existing.cross_dock_for, *incoming.cross_dock_for]))
        current_idx = dst.stops.index(existing)
        if isinstance(target_index, int) and not isinstance(target_index, bool):
            clamped = max(0, min(target_index, len(dst.stops) - 1))
            if clamped != current_idx:
                dst.stops.pop(current_idx)
                dst.stops.insert(clamped, existing)
                current_idx = clamped
        return existing, True, current_idx

    new_stop = RouteStop(**incoming.model_dump())
    insert_at = len(dst.stops)
    if isinstance(target_index, int) and not isinstance(target_index, bool):
        insert_at = max(0, min(target_index, len(dst.stops)))
    dst.stops.insert(insert_at, new_stop)
    return new_stop, False, insert_at


def slice_stop_freight(
    stop: RouteStop,
    *,
    order_ids: list[str] | None = None,
    split_cube: float | None = None,
    split_pallets: float | None = None,
    split_weight_lbs: float | None = None,
    split_fraction: float | None = None,
) -> tuple[RouteStop, RouteStop | None]:
    """Split ``stop`` into ``(moved_stop, kept_stop_or_None)``.

    Conserves total weight, cube, cases, and order_ids to exact subtraction so
    ``PLAN_FREIGHT_RECONCILIATION_FAILED`` never fires across repeated edits.
    When the request selects the entire stop, ``kept_stop_or_None`` is ``None``.
    """
    lines = list(stop.orders or [])
    if order_ids is not None:
        wanted = {str(oid).strip() for oid in order_ids if str(oid).strip()}
        if not wanted:
            raise HTTPException(400, "order_ids must list at least one order on the stop")
        if not lines:
            raise HTTPException(400, f"stop {stop.location_code} has no itemised order lines to filter")
        available = {line.order_id for line in lines}
        missing = sorted(wanted - available)
        if missing:
            raise HTTPException(
                404,
                f"order_ids {missing} not found on stop {stop.location_code} (available: {sorted(available)})",
            )
        if wanted == available:
            return stop.model_copy(deep=True), None
        moved_lines = [ln.model_copy(deep=True) for ln in lines if ln.order_id in wanted]
        kept_lines = [ln.model_copy(deep=True) for ln in lines if ln.order_id not in wanted]
        return _stop_from_lines(stop, moved_lines), _stop_from_lines(stop, kept_lines)

    ratio: float | None = None
    if split_pallets is not None:
        val = float(split_pallets)
        if val <= 0:
            raise HTTPException(400, "split_pallets must be positive")
        explicit_pallets = sum(float(ln.pallets or 0.0) for ln in lines if ln.pallets is not None)
        total_pallets = explicit_pallets if explicit_pallets > 0 else (stop.cube_delivered / 70.0)
        if total_pallets <= 0:
            raise HTTPException(400, f"stop {stop.location_code} has zero pallets to split")
        if val >= total_pallets - 0.05:
            return stop.model_copy(deep=True), None
        ratio = val / total_pallets
    elif split_cube is not None:
        val = float(split_cube)
        if val <= 0:
            raise HTTPException(400, "split_cube must be positive")
        if stop.cube_delivered <= 0:
            raise HTTPException(400, f"stop {stop.location_code} has zero cube to split")
        if val >= stop.cube_delivered - 0.05:
            return stop.model_copy(deep=True), None
        ratio = val / stop.cube_delivered
    elif split_weight_lbs is not None:
        val = float(split_weight_lbs)
        if val <= 0:
            raise HTTPException(400, "split_weight_lbs must be positive")
        if stop.weight_delivered_lbs <= 0:
            raise HTTPException(400, f"stop {stop.location_code} has zero weight to split")
        if val >= stop.weight_delivered_lbs - 0.5:
            return stop.model_copy(deep=True), None
        ratio = val / stop.weight_delivered_lbs
    elif split_fraction is not None:
        val = float(split_fraction)
        if not (0.0 < val <= 1.0):
            raise HTTPException(400, "split_fraction must be between 0 and 1")
        if val >= 0.999:
            return stop.model_copy(deep=True), None
        ratio = val

    if ratio is None:
        return stop.model_copy(deep=True), None

    if not lines:
        moved_c = round(stop.cube_delivered * ratio, 1)
        kept_c = round(stop.cube_delivered - moved_c, 4)
        moved_w = round(stop.weight_delivered_lbs * ratio, 1)
        kept_w = round(stop.weight_delivered_lbs - moved_w, 4)
        if moved_c <= 0 or kept_c <= 0:
            raise HTTPException(400, "Requested split slice is too small to divide this stop.")
        moved = stop.model_copy(deep=True, update={
            "cube_delivered": moved_c, "weight_delivered_lbs": moved_w,
        })
        kept = stop.model_copy(deep=True, update={
            "cube_delivered": kept_c, "weight_delivered_lbs": kept_w,
        })
        return moved, kept

    # Prefer a whole-order-line cut if one matches the requested cube closely.
    target_cube = stop.cube_delivered * ratio
    if 2 <= len(lines) <= 12:
        best_subset: list[int] | None = None
        best_diff = float("inf")
        for mask in range(1, (1 << len(lines)) - 1):
            chosen = [idx for idx in range(len(lines)) if mask & (1 << idx)]
            sub_cube = sum(lines[idx].cube for idx in chosen)
            diff = abs(sub_cube - target_cube)
            if diff <= max(1.0, target_cube * 0.02) and diff < best_diff:
                best_diff = diff
                best_subset = chosen
        if best_subset is not None:
            picked = set(best_subset)
            moved_lines = [lines[idx].model_copy(deep=True) for idx in range(len(lines)) if idx in picked]
            kept_lines = [lines[idx].model_copy(deep=True) for idx in range(len(lines)) if idx not in picked]
            return _stop_from_lines(stop, moved_lines), _stop_from_lines(stop, kept_lines)

    moved_lines = []
    kept_lines = []
    for ln in lines:
        mw = round(ln.weight_lbs * ratio, 1)
        kw = round(ln.weight_lbs - mw, 4)
        mc = round(ln.cube * ratio, 1)
        kc = round(ln.cube - mc, 4)
        m_cases = int(round(ln.cases * ratio))
        if ln.cases >= 2:
            m_cases = max(1, min(ln.cases - 1, m_cases))
        k_cases = ln.cases - m_cases
        m_pal = k_pal = None
        if ln.pallets is not None:
            m_pal = round(float(ln.pallets) * ratio, 2)
            k_pal = round(float(ln.pallets) - m_pal, 4)
        if mc > 0 or mw > 0:
            moved_lines.append(ln.model_copy(update={
                "weight_lbs": mw, "cube": mc, "cases": m_cases, "pallets": m_pal,
            }))
        if kc > 0 or kw > 0:
            kept_lines.append(ln.model_copy(update={
                "weight_lbs": kw, "cube": kc, "cases": k_cases, "pallets": k_pal,
            }))
    if not moved_lines or not kept_lines:
        raise HTTPException(400, "Requested split slice leaves one side empty; move the whole stop instead.")
    return _stop_from_lines(stop, moved_lines), _stop_from_lines(stop, kept_lines)


def _stop_from_lines(template: RouteStop, lines: list[StopOrderLine]) -> RouteStop:
    cross_dock_for: list[str] = []
    for ln in lines:
        if ln.cross_dock_for and ln.cross_dock_for not in cross_dock_for:
            cross_dock_for.append(ln.cross_dock_for)
    return template.model_copy(deep=True, update={
        "orders": lines,
        "order_ids": list(dict.fromkeys(ln.order_id for ln in lines)),
        "weight_delivered_lbs": round(sum(ln.weight_lbs for ln in lines), 4),
        "cube_delivered": round(sum(ln.cube for ln in lines), 4),
        "is_crossdock": any(ln.is_crossdock for ln in lines),
        "cross_dock_for": cross_dock_for,
    })


def resolve_route(routes: Iterable[Route], identifier: str) -> Route | None:
    """Resolve an exact ``route_id``, Legacy Router ``route_number``, or ``R##`` prefix."""
    ident = (identifier or "").strip()
    if not ident:
        return None
    route_list = list(routes)
    for r in route_list:
        if r.route_id == ident:
            return r
    for r in route_list:
        if r.route_number and r.route_number.upper() == ident.upper():
            return r
        if r.pup_route_number and r.pup_route_number.upper() == ident.upper():
            return r
    m = re.match(r"^R\d+$", ident, re.IGNORECASE)
    if m:
        prefix = m.group(0).upper() + "-"
        matches = [r for r in route_list if r.route_id.upper().startswith(prefix)]
        if len(matches) == 1:
            return matches[0]
    return None


def make_new_route(
    result,
    bundle,
    src: Route,
    *,
    trailer_config: str | None = None,
) -> Route:
    """Construct an empty ``Route`` ready to receive stops spun off from ``src``."""
    chosen_cfg = (trailer_config or "").strip()
    if chosen_cfg:
        if bundle.trailer(chosen_cfg) is None:
            valid = [t.trailer_config for t in bundle.trailer_types]
            raise HTTPException(
                400, f"Unknown trailer_config '{chosen_cfg}'. Valid configs: {valid}",
            )
    else:
        singles = [
            t for t in bundle.trailer_types
            if not trailer_lengths_ft(t.trailer_config)[1]
        ]
        five_three = next((t.trailer_config for t in singles if t.trailer_config.startswith("53")), None)
        if five_three:
            chosen_cfg = five_three
        elif singles:
            chosen_cfg = max(singles, key=lambda t: t.max_cube_1stop).trailer_config
        else:
            chosen_cfg = src.trailer_config

    existing_nums = [
        int(m.group(1))
        for r in result.routes
        if (m := re.match(r"^R(\d+)\b", r.route_id))
    ]
    next_idx = (max(existing_nums) if existing_nums else len(result.routes)) + 1
    route_id = f"R{next_idx:02d}-{chosen_cfg}-{src.temperature_group}"
    while any(r.route_id == route_id for r in result.routes):
        next_idx += 1
        route_id = f"R{next_idx:02d}-{chosen_cfg}-{src.temperature_group}"

    # Assign next Legacy Router route number when existing routes carry them.
    numbered = [
        int(r.pup_route_number or r.route_number)
        for r in result.routes
        if (r.pup_route_number or r.route_number or "").isdigit()
    ]
    route_number: str | None = None
    pup_number: str | None = None
    if numbered:
        nxt = max(numbered) + 1
        route_number = str(nxt)
        if is_double_set(chosen_cfg):
            pup_number = str(nxt + 1)

    tr = bundle.trailer(chosen_cfg)
    return Route(
        route_id=route_id,
        trailer_config=chosen_cfg,
        temperature_group=src.temperature_group,
        stops=[],
        total_miles=0.0,
        total_minutes=0.0,
        drive_minutes=0.0,
        departure_minutes=src.departure_minutes,
        planned_departure=src.planned_departure,
        wave_label=src.wave_label,
        wave_slot=src.wave_slot,
        total_weight_lbs=0.0,
        total_cube=0.0,
        weight_capacity_lbs=tr.max_weight_lbs if tr else src.weight_capacity_lbs,
        cube_capacity=tr.max_cube_1stop if tr else src.cube_capacity,
        weight_utilization=0.0,
        cube_utilization=0.0,
        estimated_cost_usd=0.0,
        on_time=True,
        states_traversed=[],
        route_number=route_number,
        pup_route_number=pup_number,
    )


def refresh_splits_and_multi_temp(result, locations_by_code: dict) -> None:
    """Synchronize ``result.splits`` and ``result.multi_temp_deliveries`` with ``result.routes``."""
    prior_reasons = {
        (s.location_code, s.temperature_group): s.reason
        for s in (result.splits or [])
    }
    prior_by_code = {s.location_code: s.reason for s in (result.splits or [])}

    per_store_temp: dict[tuple[str, str], list[tuple[Route, RouteStop]]] = defaultdict(list)
    per_store_temps: dict[str, set[str]] = defaultdict(set)
    per_store_routes: dict[str, list[str]] = defaultdict(list)

    for r in result.routes:
        for s in r.stops:
            per_store_temp[(s.location_code, r.temperature_group)].append((r, s))
            per_store_temps[s.location_code].add(r.temperature_group)
            if r.route_id not in per_store_routes[s.location_code]:
                per_store_routes[s.location_code].append(r.route_id)

    new_splits: list[SplitFinding] = []
    for (code, temp), hits in per_store_temp.items():
        rids = list(dict.fromkeys(r.route_id for r, _ in hits))
        if len(rids) < 2:
            continue
        loc = locations_by_code.get(code)
        total_w = round(sum(s.weight_delivered_lbs for _, s in hits), 1)
        total_c = round(sum(s.cube_delivered for _, s in hits), 1)
        total_cases = sum(ln.cases for _, s in hits for ln in s.orders) or None
        chunks = [s.cube_delivered for _, s in hits]
        reason = prior_reasons.get((code, temp)) or prior_by_code.get(code) or "manual_split"
        new_splits.append(SplitFinding(
            location_code=code,
            location_name=loc.location_name if loc else hits[0][1].location_name,
            route_ids=rids,
            temperature_group=temp,
            total_weight_lbs=total_w,
            total_cube=total_c,
            total_cases=total_cases,
            reason=reason,
            smallest_chunk_cube=round(min(chunks), 1) if chunks else None,
        ))
    result.splits = new_splits

    multi_temp: list[MultiTempDelivery] = []
    for code, temps in per_store_temps.items():
        if len(temps) >= 2:
            loc = locations_by_code.get(code)
            multi_temp.append(MultiTempDelivery(
                location_code=code,
                location_name=loc.location_name if loc else None,
                temperature_groups=sorted(temps),
                route_ids=per_store_routes[code],
            ))
    result.multi_temp_deliveries = multi_temp


def _snapshot_from_session(sess: dict, label: str | None = None) -> dict:
    res = sess.get("result")
    relay = sess.get("relay_result")
    return {
        "label": label or "Manual edit",
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result": res.model_copy(deep=True) if res is not None else None,
        "relay_result": relay.model_copy(deep=True) if relay is not None and hasattr(relay, "model_copy") else copy.deepcopy(relay),
        "paired_route_ids": set(sess.get("paired_route_ids") or set()),
        "acknowledgements": copy.deepcopy(sess.get("acknowledgements") or []),
        "oversize_approvals": copy.deepcopy(sess.get("oversize_approvals") or []),
    }


def record_engine_solve_snapshot(sess: dict) -> None:
    """Capture a clean engine-solve snapshot after optimize / reoptimize / staffing."""
    sess[_HISTORY_KEY] = []
    if sess.get("result") is not None:
        snap = _snapshot_from_session(sess, label="Engine solve")
        sess[_ENGINE_SNAPSHOT_KEY] = snap
        stamp_edit_history_meta(sess["result"], sess)


def push_edit_snapshot(sess: dict, label: str) -> None:
    """Save current plan state onto the session undo stack before a manual edit."""
    res = sess.get("result")
    if res is None:
        return
    history: list[dict] = list(sess.get(_HISTORY_KEY) or [])
    if _ENGINE_SNAPSHOT_KEY not in sess and not history:
        engine_edits = int((res.engine_solve or {}).get("manual_edits") or 0)
        if engine_edits == 0:
            sess[_ENGINE_SNAPSHOT_KEY] = _snapshot_from_session(sess, label="Engine solve")
    history.append(_snapshot_from_session(sess, label=label))
    if len(history) > MAX_EDIT_HISTORY:
        history = history[-MAX_EDIT_HISTORY:]
    sess[_HISTORY_KEY] = history


def stamp_edit_history_meta(result, sess: dict) -> None:
    """Expose undo/reset availability inside ``result.engine_solve`` for the UI."""
    if result is None:
        return
    history: list[dict] = list(sess.get(_HISTORY_KEY) or [])
    engine = dict(result.engine_solve or {
        "total_miles": round(float(result.total_miles), 2),
        "total_routes": int(result.total_routes),
        "total_cost_usd": round(float(result.total_cost_usd), 2),
        "manual_edits": 0,
    })
    engine["undo_count"] = len(history)
    engine["last_edit_label"] = history[-1]["label"] if history else None
    has_engine_snap = sess.get(_ENGINE_SNAPSHOT_KEY) is not None
    engine["can_reset"] = bool(
        has_engine_snap and (len(history) > 0 or int(engine.get("manual_edits") or 0) > 0)
    )
    result.engine_solve = engine


def route_display_label(route: Route) -> str:
    if route.route_number and route.pup_route_number:
        return f"{route.route_number}/{route.pup_route_number} ({route.route_id})"
    if route.route_number:
        return f"{route.route_number} ({route.route_id})"
    return route.route_id


async def recompute_and_finalize_plan(
    result,
    sess: dict,
    *,
    edited_routes: Iterable[Route] = (),
    reordered_routes: Iterable[Route] = (),
    preserved_capacities: dict[str, tuple[float, float]] | None = None,
    action_description: str | None = None,
    count_as_manual_edit: bool = True,
) -> tuple[object, LegLookup]:
    """Canonical post-edit pipeline shared by every deterministic mutation."""
    bundle = sess["bundle"]
    open_mixing = getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open"
    locations = sess["locations"]
    locations_by_code = {loc.location_code: loc for loc in locations}
    depot = select_primary_depot(locations, sess.get("orders"))
    if depot is None:
        raise HTTPException(500, "session locations contain no DC")

    rates = effective_rates(bundle)
    leg = LegLookup(sess.get("cost_matrix"))
    edited_list = [r for r in edited_routes if r.stops]
    reordered_ids = {r.route_id for r in reordered_routes}

    for route in edited_list:
        recompute_route(route, depot, locations_by_code, bundle, rates, leg)
        if preserved_capacities and route.route_id in preserved_capacities:
            c_cap, w_cap = preserved_capacities[route.route_id]
            route.cube_capacity = c_cap
            route.weight_capacity_lbs = w_cap
            route.cube_utilization = round(route.total_cube / c_cap, 4) if c_cap > 0 else 0.0
            route.weight_utilization = round(route.total_weight_lbs / w_cap, 4) if w_cap > 0 else 0.0
        if open_mixing:
            route.temperature_group = mixed_temperature_label(
                line.temperature_group for rs in route.stops for line in rs.orders
            )
        route.relay_applied = False
        route.relay_recommended = False
        route.relay_artifacts_ready = False
        route.pre_relay_miles = None
        route.pre_relay_cost_usd = None
        route.pre_relay_cost_breakdown = None
        route.pre_relay_stops = None
        route.layover_decision = None
        route.frozen_last_decision = None
        route.nearest_first_applied = False
        if route.route_id in reordered_ids:
            route.stop_order_by_router = True
        refresh_trailer_body(route)

    kept_ids = {r.route_id for r in result.routes if r.stops}
    dropped_ids = {r.route_id for r in result.routes if not r.stops}
    result.routes = [r for r in result.routes if r.stops]
    if dropped_ids:
        paired_now = set(sess.get("paired_route_ids") or set())
        if paired_now & dropped_ids:
            sess["paired_route_ids"] = paired_now - dropped_ids
        sess["acknowledgements"] = [
            a for a in (sess.get("acknowledgements") or [])
            if str(a.get("route_id") or "") not in dropped_ids or not a.get("route_id")
        ]

    refresh_splits_and_multi_temp(result, locations_by_code)
    apply_repeat_deliveries(result.routes, profile_for_bundle(bundle), service_minutes_for(bundle), rates)
    refresh_plan_totals(result)

    paired = sess.get("paired_route_ids") or set()
    plan_day = _pick_run_day(sess.get("orders") or [])
    apply_hos_relays(
        result.routes, locations, bundle,
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=paired, plan_day=plan_day,
    )
    findings = validate_routes(
        result.routes, locations, bundle,
        paired_route_ids=paired,
        plan_day_of_week=plan_day,
        matrix=sess.get("cost_matrix"),
        yard_equipment=sess.get("yard_equipment"),
    )
    finalize_scenario_result(result, sess, route_findings=findings)

    from .optimize import _apply_relays_and_note

    _apply_relays_and_note(
        result, locations, bundle,
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=paired, plan_day=plan_day,
    )
    relay_result = None
    if sess.get("relay_drivers") is None or not profile_for_bundle(bundle).features.relays:
        clear_relay_artifacts(result)
    else:
        try:
            relay_result = await run_in_threadpool(
                build_and_materialize_explicit_relays,
                result,
                locations,
                bundle,
                strict=settings.require_azure_maps,
                base_matrix=sess.get("cost_matrix"),
                relay_fixed_matrix=sess.get("relay_fixed_matrix"),
            )
        except CostMatrixError as error:
            raise HTTPException(
                503, f"Routing distance service unavailable: {error}"
            ) from error

    apply_trailer_load_plans(result, bundle, relay_result)
    finalize_scenario_result(result, sess)
    from .acknowledge import apply_acknowledgements

    apply_acknowledgements(result, sess.get("acknowledgements"))

    if action_description:
        basis = (
            f"{leg.estimated_legs} leg(s) the plan's matrix does not cover use a great-circle estimate"
            if leg.estimated_legs else "edited routes use this plan's road miles and minutes"
        )
        note = f"{MANUAL_EDIT_NOTE_PREFIX} {action_description} ({basis})."
        result.considerations = [
            c for c in result.considerations
            if not c.startswith(MANUAL_EDIT_NOTE_PREFIX) and not c.startswith(ENGINE_MILES_NOTE_PREFIX)
        ]
        result.considerations.append(note)

    if count_as_manual_edit and result.engine_solve is not None:
        engine = dict(result.engine_solve)
        engine["manual_edits"] = int(engine.get("manual_edits") or 0) + 1
        result.engine_solve = engine
        engine_miles = float(engine.get("total_miles") or 0.0)
        if engine_miles > 0 and result.total_miles > 0:
            variance = (engine_miles - result.total_miles) / result.total_miles * 100
            verdict = "within" if abs(variance) <= ENGINE_VARIANCE_TARGET_PCT else "over"
            result.considerations = [
                c for c in result.considerations if not c.startswith(ENGINE_MILES_NOTE_PREFIX)
            ]
            result.considerations.append(
                f"{ENGINE_MILES_NOTE_PREFIX} the engine solved {engine_miles:,.0f} mi and "
                f"this plan is {result.total_miles:,.0f} mi after "
                f"{engine['manual_edits']} manual change(s), so the engine solve is "
                f"{variance:+.2f}% against this plan, {verdict} the "
                f"{ENGINE_VARIANCE_TARGET_PCT:g}% target (Acme measures against "
                "the final plan the router approves)."
            )

    stamp_edit_history_meta(result, sess)
    return relay_result, leg


@router.post("/{session_id}/trailer")
async def change_route_trailer(session_id: str, body: dict = Body(...)):
    """Swap ``route_id`` onto a different ``trailer_config`` without re-solving."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result yet — run /api/optimize first")

    raw_route_id = str((body or {}).get("route_id") or "").strip()
    new_config = str((body or {}).get("trailer_config") or "").strip()
    if not raw_route_id or not new_config:
        raise HTTPException(400, "route_id and trailer_config are required")

    bundle = sess["bundle"]
    if bundle.trailer(new_config) is None:
        valid = [t.trailer_config for t in bundle.trailer_types]
        raise HTTPException(400, f"Unknown trailer_config '{new_config}'. Valid configs: {valid}")

    result_copy = result.model_copy(deep=True)
    target = resolve_route(result_copy.routes, raw_route_id)
    if target is None:
        raise HTTPException(404, f"route_id '{raw_route_id}' not found in current plan")
    if target.consolidated_set or target.linehaul_partner_route_id:
        raise HTTPException(409, "Replan yard-paired or consolidated loads before changing their trailer.")

    old_config = target.trailer_config
    if old_config == new_config:
        stamp_edit_history_meta(result, sess)
        return {
            "session_id": session_id,
            "route_id": target.route_id,
            "previous_trailer_config": old_config,
            "trailer_config": new_config,
            "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
            "result": result.model_dump(),
        }

    push_edit_snapshot(sess, f"Changed {route_display_label(target)} trailer {old_config} -> {new_config}")
    clear_relay_artifacts(result_copy, route_ids={target.route_id})

    old_id = target.route_id
    target.trailer_config = new_config
    if old_config and f"-{old_config}-" in target.route_id:
        candidate_id = target.route_id.replace(f"-{old_config}-", f"-{new_config}-", 1)
        if not any(r is not target and r.route_id == candidate_id for r in result_copy.routes):
            target.route_id = candidate_id
    if is_double_set(new_config) and not target.pup_route_number and (target.route_number or "").isdigit():
        # Allocate a pup number if free, otherwise leave single-numbered.
        cand_pup = str(int(target.route_number) + 1)
        used_nums = {
            num for r in result_copy.routes if r is not target
            for num in (r.route_number, r.pup_route_number) if num
        }
        if cand_pup not in used_nums:
            target.pup_route_number = cand_pup
    elif not is_double_set(new_config):
        target.pup_route_number = None

    if target.route_id != old_id:
        paired = set(sess.get("paired_route_ids") or set())
        if old_id in paired:
            sess["paired_route_ids"] = (paired - {old_id}) | {target.route_id}
        for ack in sess.get("acknowledgements") or []:
            if ack.get("route_id") == old_id:
                ack["route_id"] = target.route_id

    action_desc = f"changed {route_display_label(target)} equipment from {old_config} to {new_config}"
    relay_result, _ = await recompute_and_finalize_plan(
        result_copy, sess,
        edited_routes=[target],
        action_description=action_desc,
        count_as_manual_edit=True,
    )
    sess["result"] = result_copy
    if relay_result is None:
        sess.pop("relay_result", None)
    else:
        sess["relay_result"] = relay_result
    plan_events.record(
        session_id, plan_events.ROUTER_EDIT, f"Manual edit: {action_desc}.",
        data={
            "action": "change_trailer",
            "route": target.route_id,
            "previous_trailer_config": old_config,
            "trailer_config": new_config,
        },
        sess=sess,
    )
    store.save(session_id, sess)
    return {
        "session_id": session_id,
        "route_id": target.route_id,
        "previous_trailer_config": old_config,
        "trailer_config": new_config,
        "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
        "result": result_copy.model_dump(),
    }


@router.post("/{session_id}/undo")
async def undo_plan_edit(session_id: str):
    """Restore the plan snapshot immediately prior to the most recent manual edit."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    history: list[dict] = list(sess.get(_HISTORY_KEY) or [])
    if not history:
        raise HTTPException(409, "No manual edits to undo in this session.")
    snap = history.pop()
    sess[_HISTORY_KEY] = history
    restored = snap["result"].model_copy(deep=True)
    sess["paired_route_ids"] = set(snap.get("paired_route_ids") or set())
    sess["acknowledgements"] = copy.deepcopy(snap.get("acknowledgements") or [])
    sess["oversize_approvals"] = copy.deepcopy(snap.get("oversize_approvals") or [])
    if snap.get("relay_result") is None:
        sess.pop("relay_result", None)
    else:
        sess["relay_result"] = copy.deepcopy(snap["relay_result"])
    stamp_edit_history_meta(restored, sess)
    sess["result"] = restored
    undone_label = snap.get("label") or "manual edit"
    plan_events.record(
        session_id, plan_events.ROUTER_EDIT, f"Undid {undone_label}.",
        data={"action": "undo", "undone": undone_label, "remaining_undo": len(history)},
        sess=sess,
    )
    store.save(session_id, sess)
    return {
        "session_id": session_id,
        "undone_label": undone_label,
        "undo_count": len(history),
        "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
        "result": restored.model_dump(),
    }


@router.post("/{session_id}/reset")
async def reset_plan_edits(session_id: str):
    """Restore the clean engine-solve plan for this session."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    snap = sess.get(_ENGINE_SNAPSHOT_KEY)
    history: list[dict] = list(sess.get(_HISTORY_KEY) or [])
    if snap is None and history:
        snap = history[0]
    if snap is None or snap.get("result") is None:
        raise HTTPException(409, "No baseline engine solve snapshot is stored to reset to.")

    sess[_HISTORY_KEY] = []
    restored = snap["result"].model_copy(deep=True)
    sess["paired_route_ids"] = set(snap.get("paired_route_ids") or set())
    sess["acknowledgements"] = copy.deepcopy(snap.get("acknowledgements") or [])
    sess["oversize_approvals"] = copy.deepcopy(snap.get("oversize_approvals") or [])
    if snap.get("relay_result") is None:
        sess.pop("relay_result", None)
    else:
        sess["relay_result"] = copy.deepcopy(snap["relay_result"])
    stamp_edit_history_meta(restored, sess)
    sess["result"] = restored
    plan_events.record(
        session_id, plan_events.ROUTER_EDIT, "Reset manual edits to the initial engine solve.",
        data={"action": "reset_to_engine_solve"},
        sess=sess,
    )
    store.save(session_id, sess)
    return {
        "session_id": session_id,
        "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
        "result": restored.model_dump(),
    }
