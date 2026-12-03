"""POST /api/explain — natural language explanation of why a route looks the way it does.

Returns a structured payload (the agent layer turns it into prose).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..solver.constraint_encoder import (
    effective_weight_capacity,
    relevant_restrictions,
    route_stop_cap,
    trailer_lengths_ft,
)
from ..solver.highline import highline_pattern
from ..solver.route_weight_rule import route_weight_rule
from ..solver.store_layovers import layover_source, layover_stores_on_route, store_phrase
from ..state import store

router = APIRouter(prefix="/api", tags=["explain"])


def _equipment_class(trailer_config: str) -> str:
    """Plain-English bucket for the trailer config (used by the agent).

    Delegates separator/length parsing to ``trailer_lengths_ft`` so it
    understands every shape the solver actually emits (``+`` separated) and
    the customer's mixed-length sets. The customer's real Routed Order
    Summaries pair unequal lengths — 48+40, 53+34, 53+28 — not just the
    symmetric 40+40 / 45+45 / 48+28 we first modelled. The old test pattern
    looked for hyphens (``"40-40"``) the solver never produces and used a bare
    ``"53" in cfg`` check that wrongly tagged 53+34 / 53+28 *sets* as single
    53-footers.
    """
    cfg = (trailer_config or "").upper()
    _total_ft, is_combo, lengths = trailer_lengths_ft(trailer_config)
    if is_combo:
        # Any set that pairs a 28' pup is a pup combo (48+28, 53+28); every
        # other two-trailer set (40+40, 45+45, 48+40, 53+34) is doubles/LCV.
        if 28 in lengths or "PUP" in cfg:
            return "PUP_COMBO"
        return "DOUBLES"
    if 53 in lengths or "53" in cfg:
        return "SINGLE_53FT"
    if _total_ft:
        return f"SINGLE_{_total_ft}FT"
    return trailer_config


def _refrigeration(temp_group: str) -> str:
    if temp_group == "FREEZER_0F":
        return "REEFER_FREEZER"
    if temp_group == "COOLER_34_38F":
        return "REEFER_COOLER"
    return "DRY"


@router.get("/explain/{session_id}/{route_id}")
async def explain(session_id: str, route_id: str):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result")
    route = next((r for r in result.routes if r.route_id == route_id), None)
    if not route:
        raise HTTPException(404, f"route {route_id} not found")

    bundle = sess["bundle"]
    trailer = bundle.trailer(route.trailer_config)
    degradation = bundle.degradation_for(route.trailer_config)
    eff_weight = effective_weight_capacity(bundle, trailer, route.states_traversed) if trailer else None
    if eff_weight is not None and route_weight_rule(bundle) is not None:
        # The route's own capacity already carries the cap its first and last stop set.
        eff_weight = min(eff_weight, route.weight_capacity_lbs)
    eff_cube = degradation.cube_for_stops(len(route.stops)) if degradation else None
    restrictions = relevant_restrictions(bundle, trailer, route.states_traversed) if trailer else []
    max_hours = bundle.cost("max_driver_hours", 11.0)
    duration_h = round(route.total_minutes / 60.0, 2)
    # A Highline route lays over before its first Highline delivery by design.
    pattern = highline_pattern(route, bundle)
    highline = pattern is not None
    # A Denver route that serves a store Acme says always lays over is a layover route whatever the hours.
    rule_stores = layover_stores_on_route(route, bundle)

    # Risk flags scoped to this route — let the agent narrate them in context.
    risk_flags = [
        e.model_dump() for e in result.exceptions
        if e.route_id == route.route_id
    ]

    return {
        "route_id": route.route_id,
        "route_number": route.route_number,
        "trailer_config": route.trailer_config,
        "temperature_group": route.temperature_group,
        "stop_count": len(route.stops),
        "stops": [s.location_code for s in route.stops],
        "states_traversed": route.states_traversed,
        "total_miles": route.total_miles,
        "estimated_cost_usd": route.estimated_cost_usd,
        "weight_lbs": route.total_weight_lbs,
        "weight_capacity_lbs_effective": eff_weight,
        "weight_utilization_pct": round(route.weight_utilization * 100, 1),
        "cube": route.total_cube,
        "cube_capacity_effective": eff_cube,
        "cube_utilization_pct": round(route.cube_utilization * 100, 1),
        "on_time": route.on_time,
        "applied_restrictions": restrictions,
        # Phase 1 — Q1: equipment + driver constraints, surfaced explicitly.
        "equipment_summary": {
            "trailer_config": route.trailer_config,
            "equipment_class": _equipment_class(route.trailer_config),
            "temperature_group": route.temperature_group,
            "trailer_body": route.trailer_body,
            "refrigeration_mode": (
                "MULTI_TEMP" if route.trailer_body == "multi_temp"
                else _refrigeration(route.temperature_group)
            ),
            "max_stops": (
                route_stop_cap(trailer, route.stops, route.temperature_group)
                if trailer else None
            ),
            "max_weight_lbs_nameplate": trailer.max_weight_lbs if trailer else None,
            "max_cube_1stop_nameplate": trailer.max_cube_1stop if trailer else None,
        },
        "driver_constraints": {
            "max_hours": max_hours,
            "computed_hours": duration_h,
            "headroom_hours": round(max_hours - duration_h, 2),
            "layover_required": route.total_minutes > max_hours * 60 + 1,
            "highline_three_day_pattern": highline,
            # The route's stores on the DC's list of stores that always lay over; the hours alone may not need a layover.
            "layover_stores": rule_stores,
        },
        "risk_flags": risk_flags,
        "rationale": [
            f"Routes are split by temperature group; this is {route.temperature_group}.",
            f"Cube cap reduced to {eff_cube} given {len(route.stops)} stops via cube-degradation chart." if eff_cube else "",
            f"Weight cap effective {eff_weight} lbs across states {route.states_traversed}." if eff_weight else "",
            f"Driver hours: {duration_h}h of {max_hours}h cap ({'OVER' if duration_h > max_hours else 'within'} HOS)."
            + (
                f" This route runs the Highline pattern: {len(pattern.days)} days with "
                f"{len(pattern.layovers)} planned layover{'' if len(pattern.layovers) == 1 else 's'}."
                if pattern is not None else ""
            ),
            (
                f"Layover: {store_phrase(rule_stores)} {'is' if len(rule_stores) == 1 else 'are'} on the list of stores "
                f"always planned as a layover ({layover_source(bundle)}), so the driver delivers every stop and lays "
                "over after the last one, whether or not the hours alone would need it."
                if rule_stores else ""
            ),
            *([f"Trailer note: {r}" for r in restrictions]),
        ],
    }
