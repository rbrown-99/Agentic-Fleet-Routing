"""POST /api/mark-paired/{session_id} — mark routes as paired-driver / team /
sleeper-cab and re-validate (no re-solve).

Body (all optional):
  * route_ids:     list[str]            explicit set of route IDs to mark
  * all_candidates: bool                shortcut — mark every route that currently
                                        has DRIVER_HOURS_EXCEEDED or LAYOVER_REQUIRED
  * mode:          "replace" | "add" | "remove"   (default "replace")
                   replace → set of paired routes becomes exactly `route_ids`
                   add     → union with existing paired set
                   remove  → drop the given route_ids from the paired set

Returns the same envelope as /api/reoptimize so the frontend can swap state
in place (no re-solve happened — only `exceptions` change).
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from starlette.concurrency import run_in_threadpool

from .. import plan_events
from ..config import settings
from ..solver import CostMatrixError, validate_routes
from ..solver.relay_solver import (
    apply_hos_relays,
    build_and_materialize_explicit_relays,
    clear_relay_artifacts,
)
from ..solver.routing_contract import finalize_scenario_result
from ..solver.route_validator import PAIRED_DRIVER_HOURS_CAP
from ..solver.vrp_solver import _pick_run_day
from ..state import store

router = APIRouter(prefix="/api", tags=["mark-paired"])


def _candidate_route_ids(result) -> set[str]:
    """Return the set of route_ids that solo-fail HOS (DRIVER_HOURS_EXCEEDED,
    LAYOVER_REQUIRED, or a layover after the last delivery). Window risk / late
    arrivals are NOT candidates — adding a second driver doesn't fix arriving
    after the store closed. A layover only a store rule asks for (an INFO note:
    the whole tour fits the hours) is not a failure, so it is not a candidate."""
    return {
        e.route_id for e in result.exceptions
        if e.route_id and (
            e.code in ("DRIVER_HOURS_EXCEEDED", "LAYOVER_REQUIRED")
            or (e.code == "LAYOVER_AFTER_DELIVERY" and e.severity != "INFO")
        )
    }


@router.post("/mark-paired/{session_id}")
async def mark_paired_endpoint(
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

    mode = (body.get("mode") or "replace").lower()
    if mode not in ("replace", "add", "remove"):
        raise HTTPException(400, "mode must be one of 'replace', 'add', 'remove'")

    req_ids: set[str] = set()
    if body.get("all_candidates"):
        req_ids |= _candidate_route_ids(result)
    raw_ids = body.get("route_ids") or []
    if not isinstance(raw_ids, list):
        raise HTTPException(400, "route_ids must be a list of route_id strings")
    for rid in raw_ids:
        if not isinstance(rid, str):
            raise HTTPException(400, "route_ids entries must be strings")
        req_ids.add(rid)

    # Resolve user-friendly shorthand to actual route_ids. Dispatchers
    # (and LLM agents reading "pair R04, R06, R08" from natural language)
    # typically use just the "R<NN>" prefix instead of the full
    # "R04-45+45-COOLER_34_38F". Match each requested ID first by exact
    # equality, then by prefix "<head>-..." where head is the leading
    # "R\d+" portion. This mirrors the frontend rules-based agent's
    # prefix resolution so both client and server-side flows behave the
    # same way.
    import re as _re

    known_ids = {r.route_id for r in result.routes}
    resolved: set[str] = set()
    unknown: list[str] = []
    for rid in req_ids:
        if rid in known_ids:
            resolved.add(rid)
            continue
        m = _re.match(r"^R\d+", rid, _re.IGNORECASE)
        if m:
            prefix = m.group(0).upper() + "-"
            matches = [k for k in known_ids if k.upper().startswith(prefix)]
            if matches:
                # If multiple routes share a prefix (rare — would need
                # duplicate route numbers across temp groups), accept all.
                resolved.update(matches)
                continue
        unknown.append(rid)

    if unknown:
        sample = ", ".join(sorted(known_ids)[:5])
        raise HTTPException(
            400,
            f"unknown route_ids (not in current plan): {sorted(unknown)}. "
            f"Try the leading prefix (e.g. 'R04') or one of the actual IDs "
            f"like {sample}…. Pairings reset on every reoptimize.",
        )

    req_ids = resolved

    current = store.get_paired(session_id)
    if mode == "replace":
        new_paired = set(req_ids)
    elif mode == "add":
        new_paired = current | req_ids
    else:  # remove
        new_paired = current - req_ids

    if new_paired != current:
        from .plan_editor import push_edit_snapshot
        push_edit_snapshot(sess, f"Updated paired-driver routes ({mode})")

    # Update the paired set on the working session; persisted by store.save
    # below (one write covers both backends).
    sess["paired_route_ids"] = set(new_paired)

    # Re-validate with the new paired set and replace the result's exceptions.
    # Relay flags go first: they decide which sets need an area doubles driver
    # and which relay-lane routes may lay over.
    plan_day = _pick_run_day(sess.get("orders") or [])
    apply_hos_relays(
        result.routes, sess["locations"], sess["bundle"],
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=new_paired, plan_day=plan_day,
    )
    findings = validate_routes(
        result.routes, sess["locations"], sess["bundle"],
        paired_route_ids=new_paired,
        paired_cap_hours=PAIRED_DRIVER_HOURS_CAP,
        plan_day_of_week=plan_day,
        matrix=sess.get("cost_matrix"),
        yard_equipment=sess.get("yard_equipment"),
    )
    finalize_scenario_result(result, sess, route_findings=findings)
    from .optimize import _apply_relays_and_note
    _apply_relays_and_note(
        result,
        sess["locations"],
        sess["bundle"],
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=new_paired,
        plan_day=plan_day,
    )
    if sess.get("relay_drivers") is None:
        clear_relay_artifacts(result)
        sess.pop("relay_result", None)
    else:
        try:
            relay_result = await run_in_threadpool(
                build_and_materialize_explicit_relays,
                result,
                sess["locations"],
                sess["bundle"],
                strict=settings.require_azure_maps,
                base_matrix=sess.get("cost_matrix"),
                relay_fixed_matrix=sess.get("relay_fixed_matrix"),
            )
        except CostMatrixError as error:
            raise HTTPException(
                503, f"Routing distance service unavailable: {error}"
            ) from error
        if relay_result is None:
            sess.pop("relay_result", None)
        else:
            sess["relay_result"] = relay_result
    finalize_scenario_result(result, sess)
    from .acknowledge import apply_acknowledgements
    apply_acknowledgements(result, sess.get("acknowledgements"))

    # Note in considerations the new paired state (replace any prior note).
    result.considerations = [
        c for c in result.considerations if not c.startswith("Paired-driver:")
    ]
    if new_paired:
        result.considerations.append(
            f"Paired-driver: {len(new_paired)} route(s) running under the "
            f"{PAIRED_DRIVER_HOURS_CAP:.0f}h team / sleeper-cab cap "
            f"(default solo cap 11h). HOS findings on those routes are suppressed."
        )

    from .plan_editor import stamp_edit_history_meta
    stamp_edit_history_meta(result, sess)
    sess["result"] = result
    if new_paired != current:
        plan_events.record(
            session_id, plan_events.ROUTER_EDIT,
            f"Marked paired-driver routes ({mode}); {len(new_paired)} now paired",
            data={"action": "mark_paired", "mode": mode, "paired_routes": sorted(new_paired)},
            sess=sess,
        )
    store.save(session_id, sess)

    return {
        "session_id": session_id,
        "paired_route_ids": sorted(new_paired),
        "paired_cap_hours": PAIRED_DRIVER_HOURS_CAP,
        "candidate_route_ids": sorted(_candidate_route_ids(result)),
        "result": result.model_dump(),
    }
