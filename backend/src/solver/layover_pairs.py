"""Denver layover-store pair consolidation.

Acme Denver listed the always-lay-over store pairs its routers keep on one route to save a layover night:
- 64 with 60 or 62; 67 with 60 or 62
- 583 with 1554 or 581
- 1892 with 801
- 2004, 1438 and 824 with each other and 801 (never 1892)

in fleet operating policy Acme confirmed:
"Put a pair on one route whenever both stores fit one truck, unless a split sends fewer trucks to these stores" and
"Keep on a single route unless the order will not fit. If you can split between two routes that have available space
without adding a route that is acceptable."

``consolidate_layover_pairs`` checks each listed pair whose two stores sit on separate routes and re-solves that
two-route subproblem with a ``together`` constraint on the pair. It keeps the replacement whenever every order line is
conserved, no stops newly miss their delivery window, no hard constraint (1,850 cube, 40k/43k/44k route weight caps,
HOS through last delivery, curfews, 1892 apart from 2004/1438/824) is broken, more listed pairs ride together, and
total route count does not increase.
"""
from __future__ import annotations

from datetime import date
from typing import Callable

from ..dc_profiles import profile_for_bundle
from ..models import ConstraintBundle, Location, Route
from .cost_matrix import CostMatrix


def _rejoin_lines(lines: list) -> list:
    by_order: dict = {}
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


def _together_count(routes: list[Route], pairs: tuple[tuple[str, str], ...]) -> int:
    route_sets = [{s.location_code for s in r.stops} for r in routes]
    return sum(1 for a, b in pairs if any(a in rset and b in rset for rset in route_sets))


def _coalesce_demands_for_pair(routes: list[Route], pair: tuple[str, str]) -> list[dict]:
    """Build per-stop demands from ``routes``, rejoining split pieces of ``pair`` stores so they test fitting on 1 truck."""
    target = set(pair)
    merged_by_key: dict[tuple[str, str], list] = {}
    passthrough: list[dict] = []
    for route in routes:
        for stop in route.stops:
            lines = list(stop.orders or [])
            if stop.location_code in target and lines:
                tkey = (stop.location_code, route.temperature_group)
                merged_by_key.setdefault(tkey, []).extend(lines)
            else:
                passthrough.append({
                    "location_code": stop.location_code,
                    "temperature_group": route.temperature_group,
                    "weight_lbs": float(stop.weight_delivered_lbs),
                    "cube": float(stop.cube_delivered),
                    "cases": sum(int(ln.cases or 0) for ln in lines),
                    "order_ids": list(stop.order_ids),
                    "order_lines": [ln.model_dump() for ln in lines],
                    "is_crossdock": bool(stop.is_crossdock),
                    "cross_dock_for": list(stop.cross_dock_for or []),
                })
    for (code, temp_group), raw_lines in merged_by_key.items():
        rejoined = _rejoin_lines(raw_lines)
        cross_for: list[str] = []
        for ln in rejoined:
            for target_code in getattr(ln, "cross_dock_for", None) or []:
                if target_code not in cross_for:
                    cross_for.append(target_code)
        passthrough.append({
            "location_code": code,
            "temperature_group": temp_group,
            "weight_lbs": round(sum(float(ln.weight_lbs) for ln in rejoined), 4),
            "cube": round(sum(float(ln.cube) for ln in rejoined), 4),
            "cases": sum(int(ln.cases or 0) for ln in rejoined),
            "order_ids": [ln.order_id for ln in rejoined],
            "order_lines": [ln.model_dump() for ln in rejoined],
            "is_crossdock": any(bool(ln.is_crossdock) for ln in rejoined),
            "cross_dock_for": cross_for,
        })
    return passthrough


def consolidate_layover_pairs(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    solve_one_temp_group: Callable[..., tuple],
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
) -> dict:
    """Pack listed Denver layover pairs onto single routes when both fit without adding a route."""
    profile = profile_for_bundle(bundle)
    pairs = profile.layover_pair_candidates
    summary = {"pairs_joined": 0, "routes_saved": 0}
    if not pairs or len(routes) < 2:
        return summary

    max_cube = max((t.max_cube_1stop for t in bundle.trailer_types if t.trailer_config == "53'"), default=1850.0) * (
        1.0 + max(0.0, capacity_relaxation_pct)
    )
    tried: set[tuple[str, str, frozenset[str]]] = set()

    changed = True
    while changed:
        changed = False
        route_sets = [{s.location_code for s in r.stops} for r in routes]
        for a, b in pairs:
            if any(a in rset and b in rset for rset in route_sets):
                continue
            r_a_list = [r for r, rset in zip(routes, route_sets) if a in rset]
            r_b_list = [r for r, rset in zip(routes, route_sets) if b in rset]
            if not r_a_list or not r_b_list:
                continue
            matched = False
            for r_a in r_a_list:
                for r_b in r_b_list:
                    if r_a is r_b or r_a.temperature_group != r_b.temperature_group:
                        continue
                    if any(r.consolidated_set or r.linehaul_partner_route_id or r.relay_applied for r in (r_a, r_b)):
                        continue
                    order_sig = frozenset(
                        oid for r in (r_a, r_b) for s in r.stops for oid in s.order_ids
                    )
                    key = (a, b, order_sig)
                    if key in tried:
                        continue
                    tried.add(key)

                    demands = _coalesce_demands_for_pair([r_a, r_b], (a, b))
                    cube_ab = sum(d["cube"] for d in demands if d["location_code"] in {a, b})
                    if cube_ab > max_cube + 0.5:
                        continue

                    temp_bundle = bundle.model_copy(deep=True)
                    temp_bundle.store_pair_rules = [
                        *(temp_bundle.store_pair_rules or []),
                        {
                            "id": f"den-layover-{a}-{b}",
                            "kind": "together",
                            "stores": [a, b],
                            "label": f"Layover pair {a} and {b}",
                            "source": "Fleet operating policy",
                            "cite": "Fleet operating policy",
                        },
                    ]
                    rebuilt, findings, status = solve_one_temp_group(
                        r_a.temperature_group,
                        depot_location,
                        locations_by_code,
                        demands,
                        matrix,
                        temp_bundle,
                        1,
                        capacity_relaxation_pct=capacity_relaxation_pct,
                        window_slack_minutes=window_slack_minutes,
                        weather_overrides=weather_overrides,
                        priority_first=priority_first,
                        time_limit_ms=600,
                        plan_date=plan_date,
                    )
                    if status != "OK" or findings or not rebuilt or len(rebuilt) > 2:
                        continue
                    before_orders = sorted(
                        (ln.order_id, round(ln.cube, 3))
                        for r in (r_a, r_b) for s in r.stops for ln in s.orders
                    )
                    after_orders = sorted(
                        (ln.order_id, round(ln.cube, 3))
                        for r in rebuilt for s in r.stops for ln in s.orders
                    )
                    if before_orders != after_orders:
                        continue
                    was_late = sum(1 for r in (r_a, r_b) for s in r.stops if not s.on_time)
                    now_late = sum(1 for r in rebuilt for s in r.stops if not s.on_time)
                    if now_late > was_late:
                        continue
                    if not any({a, b} <= {s.location_code for s in r.stops} for r in rebuilt):
                        continue
                    if _together_count(rebuilt, pairs) <= _together_count([r_a, r_b], pairs):
                        continue
                    # When route count does not drop (2 -> 2), do not inflate session cost or miles.
                    if len(rebuilt) == 2:
                        before_cost = sum(float(r.estimated_cost_usd) for r in (r_a, r_b))
                        after_cost = sum(float(r.estimated_cost_usd) for r in rebuilt)
                        before_miles = sum(float(r.total_miles) for r in (r_a, r_b))
                        after_miles = sum(float(r.total_miles) for r in rebuilt)
                        if after_cost > before_cost + 25.0 or after_miles > before_miles + 10.0:
                            continue

                    idx_a = routes.index(r_a)
                    routes.remove(r_b)
                    idx_a = routes.index(r_a)
                    routes[idx_a:idx_a + 1] = rebuilt
                    summary["pairs_joined"] += 1
                    summary["routes_saved"] += 2 - len(rebuilt)
                    changed = True
                    matched = True
                    break
                if matched:
                    break
            if changed:
                break
    return summary
