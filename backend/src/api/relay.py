"""POST /api/relay/{session_id} — decompose lane-eligible routes into relays.

Takes an already-solved session and rewrites the routes that serve an SLC
relay lane (Boise Valley via Bliss, ID; Montana via Flying J, Idaho Falls)
into true multi-leg relays: a line-haul leg to the meet point, a trailer
exchange, and one or more HOS-bounded delivery legs run by a satellite-yard
driver (plus an optional onward driver).

This is a NON-destructive analysis: it does not change the stored solve. The
relay plan is returned to the caller (and stashed on the session under
``relay_result`` for the agent / exports to read).

Body (all optional):
  * route_ids:       [str]   restrict to these routes (exact or "R04" prefix).
                             Listed routes relay even if they fit one driver.
  * force:           bool    relay every lane-eligible route regardless of HOS.
  * solo_cap_hours:  float   single-driver cap used to trigger + bound legs
                             (default: workbook max_driver_hours, 11h).
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from starlette.concurrency import run_in_threadpool

from .. import plan_events
from ..config import settings
from ..solver import CostMatrixError, build_relay_plans
from ..solver.relay_solver import clear_relay_artifacts, materialize_relay_plans
from ..state import store

router = APIRouter(prefix="/api", tags=["relay"])


@router.post("/relay/{session_id}")
async def relay_endpoint(
    session_id: str,
    body: dict = Body(default_factory=dict),
):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result yet — run /api/optimize first")

    route_ids = body.get("route_ids")
    if route_ids is not None and not isinstance(route_ids, list):
        raise HTTPException(400, "route_ids must be a list of route_id strings")
    force = bool(body.get("force", False))

    solo_cap_hours = None
    if body.get("solo_cap_hours") is not None:
        try:
            solo_cap_hours = float(body["solo_cap_hours"])
        except (TypeError, ValueError):
            raise HTTPException(400, "solo_cap_hours must be a number (hours)")
        if solo_cap_hours <= 0 or solo_cap_hours > 24:
            raise HTTPException(400, "solo_cap_hours must be between 0 and 24 hours")

    try:
        base_result = result.model_copy(deep=True)
        clear_relay_artifacts(base_result)
        relay = await run_in_threadpool(
            build_relay_plans,
            base_result,
            sess["locations"],
            sess["bundle"],
            only_route_ids=route_ids,
            force=force,
            solo_cap_hours=solo_cap_hours,
            strict=settings.require_azure_maps,
            base_matrix=sess.get("cost_matrix"),
            relay_fixed_matrix=sess.get("relay_fixed_matrix"),
        )
    except CostMatrixError as e:
        raise HTTPException(503, f"Routing distance service unavailable: {e}")
    except ValueError as e:
        raise HTTPException(400, str(e))

    materialize_relay_plans(result, relay)
    sess["relay_result"] = relay
    sess["result"] = result
    if relay.plans:
        plan_events.record(
            session_id, plan_events.ROUTER_EDIT, f"Rewrote {len(relay.plans)} route(s) as relays",
            data={"action": "relay_plans", "routes": len(relay.plans), "forced": force}, sess=sess,
        )
    store.save(session_id, sess)

    n_relays = len(relay.plans)
    if n_relays == 0:
        summary = (
            "No relay-eligible routes in this plan — none of the routes serve "
            "the Boise Valley or Montana relay lanes (or, without --force, none "
            "exceed a single driver's hours)."
        )
    else:
        drivers = sum(p.n_drivers for p in relay.plans)
        summary = (
            f"{n_relays} route(s) rewritten as relays using {drivers} drivers "
            f"across the {', '.join(sorted({p.lane_name.split(' relay')[0] for p in relay.plans}))} "
            f"lane(s). Distances: {relay.distance_source}."
        )

    return {
        "session_id": session_id,
        "summary": summary,
        "relay": relay.model_dump(),
        "result": result.model_dump(),
    }
