"""POST /api/baseline/{session_id} — recompute the naive baseline with custom options.

The default naive baseline shipped on every `OptimizationResult` is a worst-case
"one truck per (store, temperature group)" comparison. Real dispatchers want to
ask "but what if my naive comparison assumed 2-stop pre-grouped trucks?" or
"what if we exclude the $150 fixed cost?"  This endpoint recomputes the naive
baseline on the session's stored orders/locations/bundle with those overrides
applied, and reports both the new baseline and the resulting savings vs the
already-cached optimized result.

It does **not** re-run the solver.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import settings
from ..solver import CostMatrixError, build_cost_matrix, compute_naive_baseline
from ..state import store

router = APIRouter(prefix="/api", tags=["baseline"])


class BaselineOptions(BaseModel):
    mode: Literal[
        "one_truck_per_store",
        "one_truck_per_stop",
        "k_stops_per_truck",
        # Back-compat: accept the legacy name; the solver normalizes it.
        "one_truck_per_temp_group",
    ] = Field(
        default="one_truck_per_store",
        description=(
            "one_truck_per_store = one truck per store, temperature segregation "
            "at the dock (default — matches dispatch-desk practice). "
            "one_truck_per_stop = worst case, one truck per (store, temp group). "
            "k_stops_per_truck = hand-grouped K nearest-neighbour stops per truck."
        ),
    )
    stops_per_truck: int = Field(default=1, ge=1, le=20)
    include_fixed_cost: bool = True
    per_mile: Optional[float] = Field(default=None, ge=0)
    per_stop: Optional[float] = Field(default=None, ge=0)
    fixed_per_route: Optional[float] = Field(default=None, ge=0)


@router.post("/baseline/{session_id}")
def recompute_baseline(session_id: str, opts: BaselineOptions = BaselineOptions()):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")

    orders = sess["orders"]
    locations = sess["locations"]
    bundle = sess["bundle"]
    result = sess.get("result")
    if getattr(bundle, "cost_model", "legacy") == "per_minute" and (
        opts.per_mile is not None or opts.per_stop is not None
    ):
        raise HTTPException(422, "Per-mile and per-stop overrides do not apply to per-minute pricing")

    try:
        matrix = sess.get("cost_matrix")
        if matrix is None:
            from ..solver.vrp_solver import select_primary_depot

            depot = select_primary_depot(locations, orders)
            needed = {order.location_code for order in orders}
            if depot is not None:
                needed.add(depot.location_code)
            matrix = build_cost_matrix(
                [location for location in locations if location.location_code in needed],
                strict=settings.require_azure_maps,
            )
    except CostMatrixError as e:
        raise HTTPException(503, f"Routing distance service unavailable: {e}")
    baseline = compute_naive_baseline(
        orders, locations, matrix, bundle,
        mode=opts.mode,
        stops_per_truck=opts.stops_per_truck,
        include_fixed_cost=opts.include_fixed_cost,
        per_mile_override=opts.per_mile,
        per_stop_override=opts.per_stop,
        fixed_per_route_override=opts.fixed_per_route,
    )

    # If we have an optimized result on this session, recompute savings.
    optimized_cost = float(result.total_cost_usd) if result else None
    savings_usd = round(baseline.total_cost_usd - optimized_cost, 2) if optimized_cost is not None else None
    savings_pct = (
        round((savings_usd or 0.0) / baseline.total_cost_usd * 100, 2)
        if baseline.total_cost_usd > 0 and optimized_cost is not None
        else None
    )

    return {
        "session_id": session_id,
        "baseline": baseline.model_dump(),
        "optimized_cost_usd": optimized_cost,
        "savings_usd": savings_usd,
        "savings_percent": savings_pct,
    }
