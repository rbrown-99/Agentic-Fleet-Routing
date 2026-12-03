"""Approve running a split store's whole load on one set, slightly over rating.

Fleet Operations 2026-08-14 on store 183 (Jackson, WY): "R14 and R18 would fit on a 48/28
with an approval for the slight over cube. How can we prompt a review and once
accepted the engine will automatically move to the set of double? I would like
to minimize having to make these kind of moves manually."

The engine proposes (`result.oversize_set_opportunities`) and stops, because
running over a trailer's rating is the router's call, not ours. Approving here
collapses the split onto the one set and records who approved it and why.
Approvals live on the session and are re-applied after any later solve, so a
re-optimize does not quietly undo the decision. Weight is never proposed over:
that is a legal axle limit, not a planning figure.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException

from .. import plan_events
from ..solver import validate_routes
from ..solver.cost_model import effective_rates
from ..solver.routing_contract import finalize_scenario_result
from ..state import store
from .move_stops import _recompute_route

router = APIRouter(prefix="/api", tags=["approve-oversize"])

_SESSION_KEY = "oversize_approvals"


def _rejoined(lines):
    """One line per order again: each split leg carried an even share of it."""
    whole: dict[tuple, object] = {}
    for line in lines:
        key = tuple(line.model_dump(exclude={"weight_lbs", "cube", "cases"}).items())
        kept = whole.get(key)
        if kept is None:
            whole[key] = line.model_copy()
        else:
            kept.weight_lbs += line.weight_lbs
            kept.cube += line.cube
            kept.cases += line.cases
    return list(whole.values())


def _merge_onto_one_set(result, sess, opportunity, approval) -> bool:
    """Collapse a split store back onto the single set it was approved for."""
    by_id = {r.route_id: r for r in result.routes}
    legs = [by_id.get(rid) for rid in opportunity.route_ids]
    if not legs or any(r is None for r in legs):
        return False
    # A materialized relay holds its stops from the DC in pre_relay_stops;
    # restore them first so a later clear cannot bring back the pre-merge stop.
    from ..solver.relay_solver import clear_relay_artifacts
    clear_relay_artifacts(result, route_ids=set(opportunity.route_ids))

    keep, rest = legs[0], legs[1:]
    previous_config = keep.trailer_config
    stop = keep.stops[0]
    for other in rest:
        merged = other.stops[0]
        stop.weight_delivered_lbs += merged.weight_delivered_lbs
        stop.cube_delivered += merged.cube_delivered
        stop.order_ids = list(dict.fromkeys([*stop.order_ids, *merged.order_ids]))
        stop.orders = _rejoined([*stop.orders, *merged.orders])

    keep.trailer_config = opportunity.trailer_config
    keep.consolidated_set = False  # delivered whole, not broken at a yard
    keep.total_weight_lbs = opportunity.total_weight_lbs
    keep.total_cube = opportunity.total_cube

    dropped = {r.route_id for r in rest}
    # The id carries the trailer, so leaving it would label a 48+28 as a 53'.
    old_id = keep.route_id
    if previous_config and previous_config in keep.route_id:
        keep.route_id = keep.route_id.replace(
            previous_config, opportunity.trailer_config, 1
        )
    stale = dropped | ({old_id} if keep.route_id != old_id else set())
    paired = set(sess.get("paired_route_ids") or set())
    if paired & stale:
        sess["paired_route_ids"] = (paired - stale) | {keep.route_id}
    sess["acknowledgements"] = [
        a for a in (sess.get("acknowledgements") or [])
        if str(a.get("route_id") or "") not in stale
    ]
    result.routes = [r for r in result.routes if r.route_id not in dropped]

    bundle = sess["bundle"]
    locations_by_code = {loc.location_code: loc for loc in sess["locations"]}
    depot = next((loc for loc in sess["locations"] if loc.location_type == "DC"), None)
    _recompute_route(keep, depot, locations_by_code, bundle, effective_rates(bundle))
    # _recompute_route sizes utilisation off the trailer rating; this load is
    # deliberately over it, so restore the approved figures.
    keep.cube_capacity = opportunity.cube_capacity
    keep.weight_capacity_lbs = opportunity.weight_capacity_lbs
    keep.cube_utilization = round(
        opportunity.total_cube / opportunity.cube_capacity, 4
    )
    keep.weight_utilization = round(
        opportunity.total_weight_lbs / opportunity.weight_capacity_lbs, 4
    )

    result.total_routes = len(result.routes)
    result.total_miles = round(sum(r.total_miles for r in result.routes), 2)
    result.total_cost_usd = round(sum(r.estimated_cost_usd for r in result.routes), 2)
    if result.naive_baseline and result.naive_baseline.total_cost_usd > 0:
        savings = result.naive_baseline.total_cost_usd - result.total_cost_usd
        result.savings_usd = round(savings, 2)
        result.savings_percent = round(
            savings / result.naive_baseline.total_cost_usd * 100, 2
        )

    code = opportunity.location_code
    result.splits = [s for s in result.splits if s.location_code != code]
    result.oversize_set_opportunities = [
        o for o in result.oversize_set_opportunities if o.location_code != code
    ]
    findings = validate_routes(
        result.routes, sess["locations"], bundle,
        paired_route_ids=sess.get("paired_route_ids") or set(),
        matrix=sess.get("cost_matrix"),
        yard_equipment=sess.get("yard_equipment"),
    )
    finalize_scenario_result(result, sess, route_findings=findings)
    from .acknowledge import apply_acknowledgements
    apply_acknowledgements(result, sess.get("acknowledgements"))

    note = (
        f"Over-rating approval: store {code} runs whole on one "
        f"{opportunity.trailer_config}, {opportunity.cube_over:.0f} cube "
        f"({opportunity.cube_over_pct:.1f}%) over rating, approved by the router "
        f"({approval.get('reason')}). Saved {opportunity.routes_saved} route(s)."
    )
    result.considerations = [
        c for c in result.considerations
        if not c.startswith(f"Over-rating approval: store {code} ")
    ] + [note]
    return True


def apply_stored_approvals(result, sess) -> int:
    """Re-apply approvals after a fresh solve so a re-optimize does not undo them."""
    applied = 0
    for approval in list(sess.get(_SESSION_KEY) or []):
        opportunity = next(
            (
                o for o in result.oversize_set_opportunities
                if o.location_code == approval.get("location_code")
            ),
            None,
        )
        # An approval whose store no longer splits, or no longer fits the set,
        # is inert rather than an error: the board changed under it.
        if opportunity is None:
            continue
        if _merge_onto_one_set(result, sess, opportunity, approval):
            applied += 1
    if applied:
        # A fresh solve nobody has seen yet, so close the gaps the merge left.
        from .optimize import apply_run_setup_to_result
        apply_run_setup_to_result(
            result, (sess.get("input_context") or {}).get("run_setup"), sess.get("orders") or [],
        )
    return applied


@router.post("/approve-oversize/{session_id}")
async def approve_oversize(session_id: str, body: dict = Body(...)):
    """Body: `{"location_code": "183", "reason": "confirmed with dispatch"}`."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "Unknown session")
    result = sess.get("result")
    if result is None:
        raise HTTPException(409, "Session has no plan yet; optimize first")

    code = str(body.get("location_code") or "")
    reason = str(body.get("reason") or "").strip()
    if not code:
        raise HTTPException(422, "location_code is required")
    if not reason:
        raise HTTPException(422, "reason is required when approving over rating")

    opportunity = next(
        (o for o in result.oversize_set_opportunities if o.location_code == code), None
    )
    if opportunity is None:
        raise HTTPException(
            404, f"No oversize-set proposal for location {code} on this plan"
        )

    approval = {
        "location_code": code,
        "trailer_config": opportunity.trailer_config,
        "cube_over": opportunity.cube_over,
        "cube_over_pct": opportunity.cube_over_pct,
        "reason": reason,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    from .plan_editor import push_edit_snapshot, stamp_edit_history_meta
    push_edit_snapshot(sess, f"Approved oversize set {opportunity.trailer_config} for store {code}")
    routes_saved = opportunity.routes_saved
    if not _merge_onto_one_set(result, sess, opportunity, approval):
        sess.get("edit_history", []).pop()
        raise HTTPException(409, "The proposed routes have changed; re-optimize first")

    from ..solver.trailer_loading import apply_trailer_load_plans
    apply_trailer_load_plans(result, sess["bundle"], sess.get("relay_result"))

    sess[_SESSION_KEY] = [
        a for a in (sess.get(_SESSION_KEY) or [])
        if a.get("location_code") != code
    ] + [approval]
    stamp_edit_history_meta(result, sess)
    sess["result"] = result
    plan_events.record(
        session_id, plan_events.APPROVAL,
        f"Approved running store {code} whole on one {approval['trailer_config']} "
        f"({approval['cube_over_pct']:.1f}% over its cube rating, {routes_saved} route(s) saved)",
        data={
            "location_code": code, "trailer_config": approval["trailer_config"],
            "cube_over_pct": approval["cube_over_pct"], "routes_saved": routes_saved,
        },
        sess=sess,
    )
    store.save(session_id, sess)
    return {
        "session_id": session_id,
        "approved": approval,
        "routes_saved": routes_saved,
        "result": result.model_dump(),
    }


@router.get("/approve-oversize/{session_id}")
async def list_approvals(session_id: str):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "Unknown session")
    return {
        "session_id": session_id,
        "approvals": list(sess.get(_SESSION_KEY) or []),
    }
