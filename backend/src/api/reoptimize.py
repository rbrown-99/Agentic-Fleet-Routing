"""POST /api/reoptimize — re-run after a what-if delta.

Supported deltas (all optional, in JSON body):
  * remove_orders: [order_id, ...]                       — pretend these orders don't exist
  * remove_locations: [location_code, ...]               — drop a store entirely
  * remove_trailer_configs: [config, ...]                — pretend that fleet is unavailable. Name it as the plan's
                                                            routes do ("45+45", "53'"); "45-45_COMBO" and "SINGLE_53"
                                                            are read as the same. A name that is in no plan configuration
                                                            is refused (400) with the valid ones, never ignored.
  * extra_consideration: str                              — free-form note added to result.considerations
  * capacity_relaxation_pct: float                        — Q5  loosen weight + cube by N% on all trailers
  * window_slack_minutes: int                             — Q6  widen every store delivery window by N min on each side
  * priority_first: [location_code, ...]                  — Q11 force these stores to be the first stop on their assigned route
  * weather_overrides: {state_code: [trailer_config,...]} — Q21 in this state, only these trailer configs may operate
                                                            (named and checked as remove_trailer_configs is)
  * driver_hours_override: float                          — lift the post-solve driver-hour cap (e.g. 20.0h to model
                                                            paired-driver / team / sleeper-cab operations). The
                                                            solver still respects window times; only the HOS-derived
                                                            DRIVER_HOURS_EXCEEDED / LAYOVER_REQUIRED checks change.
  * search_effort: "standard" | "thorough"                — the blocking route defaults to standard (it answers inside
                                                            the front door's ~45 s); POST /api/reoptimize/{id}/async
                                                            runs as a background job and defaults to the plan's own effort

A session whose commodity codes no rule and no router has named is refused with a 422, as POST /api/optimize refuses it.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import jobs, plan_events
from ..config import settings
from ..models import ConstraintBundle
from ..models.constraint import CostProxy
from ..solver.relay_solver import build_and_materialize_explicit_relays
from ..billing_schedule import session_billing_schedule_notes
from ..closed_stores import session_closed_store_notes
from ..crossdock_only import session_crossdock_notes
from ..express_delivery import session_express_notes
from ..dc_profiles import profile_for_bundle
from ..solver.store_layovers import session_layover_notes
from ..state import store
from ..truck_limits import session_truck_limits_notes
from .commodity_gate import name_session_or_refuse
from .optimize import (
    normalize_search_effort,
    note_standard_resolve,
    relay_matrix_for_rating,
    resolve_effort,
    run_routing_scenario,
    run_scenario_with_effort,
    session_effort,
)
from ..solver.routing_contract import RoutingScenario, save_result_scenario

router = APIRouter(prefix="/api", tags=["reoptimize"])


def _scenario(*args, search_effort=None, finish_relay_matrix=None, **kwargs):
    """The re-solve's search: the pipeline's one-start Standard search, or Thorough when the request asks for it."""
    if normalize_search_effort(search_effort) == "standard":
        return run_routing_scenario(*args, **kwargs)
    return run_scenario_with_effort(
        *args, search_effort=search_effort, finish_relay_matrix=finish_relay_matrix, **kwargs,
    )


_TRAILER_WORD_RX = re.compile(r"combo|single|feet|foot|ft", re.IGNORECASE)


def _trailer_key(name: object) -> str:
    """A spelling-proof key: ``45+45``, ``45-45``, ``45-45_COMBO`` and ``45 x 45`` agree, as do ``53'`` and ``SINGLE_53``."""
    return "+".join(re.findall(r"\d+", _TRAILER_WORD_RX.sub(" ", str(name))))


def resolve_trailer_configs(requested: object, bundle: ConstraintBundle, field: str) -> list[str]:
    """The plan's own spelling of each trailer configuration asked for, in the order asked.

    A plan names its configurations as the order board does (``45+45``, ``53'``), while callers, the agent prompt
    and the tool help have used the sample-data spellings (``45-45_COMBO``, ``SINGLE_53``). A name that matches no
    configuration is refused with the valid ones: dropping it silently would answer a what-if that was never asked.
    """
    if not isinstance(requested, (list, tuple, set)) or not all(isinstance(name, str) for name in requested):
        raise HTTPException(400, f"{field} must be a list of trailer configuration names")
    available = sorted({trailer.trailer_config for trailer in bundle.trailer_types})
    resolved: dict[str, None] = {}
    unknown: list[str] = []
    for name in requested:
        key = _trailer_key(name)
        matches = [config for config in available if config.casefold() == name.strip().casefold()]
        if not matches and key:
            matches = [config for config in available if _trailer_key(config) == key]
        if not matches:
            unknown.append(name)
        resolved.update(dict.fromkeys(matches))
    if unknown:
        raise HTTPException(
            400,
            f"{field}: no trailer configuration in this plan is named {', '.join(repr(name) for name in unknown)}. "
            f"This plan's configurations are {', '.join(repr(config) for config in available) or 'none'}. "
            "Nothing was re-optimized.",
        )
    return list(resolved)


def _bundle_for_reoptimize(
    bundle: ConstraintBundle,
    *,
    remove_trailer_configs: set[str],
    driver_hours_override: float | None,
) -> ConstraintBundle:
    """Copy every operating overlay, changing only requested what-if fields."""
    updated = bundle.model_copy(deep=True)
    updated.trailer_types = [
        trailer
        for trailer in updated.trailer_types
        if trailer.trailer_config not in remove_trailer_configs
    ]
    if driver_hours_override is not None:
        updated.cost_proxies = [
            proxy
            for proxy in updated.cost_proxies
            if proxy.cost_type != "max_driver_hours"
        ]
        updated.cost_proxies.append(CostProxy(
            cost_type="max_driver_hours",
            value=driver_hours_override,
            unit="hours",
        ))
    return updated


def _what_if_text(change: dict) -> str:
    """The what-if in plain words for the plan's event log; ``change`` holds the re-solve's non-default options."""
    parts = [
        f"{change['removed_orders']} order(s) removed" if "removed_orders" in change else "",
        f"{len(change['removed_locations'])} store(s) removed" if "removed_locations" in change else "",
        (
            f"{len(change['unavailable_trailer_configs'])} trailer configuration(s) unavailable"
            if "unavailable_trailer_configs" in change else ""
        ),
        f"capacity +{change['capacity_relaxation_pct'] * 100:g}%" if "capacity_relaxation_pct" in change else "",
        f"store windows widened {change['window_slack_minutes']} min" if "window_slack_minutes" in change else "",
        f"{len(change['priority_first'])} store(s) first on their route" if "priority_first" in change else "",
        f"weather limits in {len(change['weather_overrides'])} state(s)" if "weather_overrides" in change else "",
        f"driver-hour cap {change['driver_hours_override']:g} h" if "driver_hours_override" in change else "",
    ]
    return ("What-if re-solve: " + ", ".join(part for part in parts if part)) if any(parts) else "Re-solved the plan"


@router.post("/reoptimize/{session_id}")
async def reoptimize_endpoint(
    session_id: str,
    body: dict = Body(default_factory=dict),
):
    # The caller waits on this one request, so it re-solves with the standard search unless asked for more.
    return await _reoptimize(session_id, body, "standard")


@router.post("/reoptimize/{session_id}/async")
async def reoptimize_async_endpoint(
    session_id: str,
    body: dict = Body(default_factory=dict),
):
    """The same re-solve as a background job, so the front door's ~45 s is no limit; poll ``/api/optimize/jobs/{id}``.

    It repeats the plan's own search (Thorough on the pilot) unless the body says ``search_effort``.
    """
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    default_effort = session_effort(sess)
    resolve_effort(body.get("search_effort"), default_effort)
    # A code nobody has named is refused at submit, before a job exists.
    name_session_or_refuse(sess, None)
    job_id = jobs.start_background(session_id, lambda: _reoptimize(session_id, body, default_effort), name="reoptimize")
    return JSONResponse(jobs.accepted(job_id, session_id), status_code=202)


async def _reoptimize(session_id: str, body: dict, default_effort: str) -> dict:
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")

    # Lines a router named are already planned in their group; a session whose codes were never named is refused.
    name_session_or_refuse(sess, None)
    orders = sess["orders"]
    locations = sess["locations"]
    bundle: ConstraintBundle = sess["bundle"]
    persisted = sess.get("persisted_reoptimize") or {}
    persist_changes = bool(body.get("persist_changes", False))
    effort = resolve_effort(body.get("search_effort"), default_effort)

    remove_orders = set(body.get("remove_orders", []))
    remove_locations = set(body.get("remove_locations", []))
    remove_trailer_configs = (
        set(persisted.get("remove_trailer_configs", []))
        | set(resolve_trailer_configs(body.get("remove_trailer_configs") or [], bundle, "remove_trailer_configs"))
    )
    extra = body.get("extra_consideration")

    # Phase 2 knobs
    try:
        capacity_relaxation_pct = float(body.get("capacity_relaxation_pct") or 0.0)
    except (TypeError, ValueError):
        raise HTTPException(400, "capacity_relaxation_pct must be a number (e.g. 0.05 for 5%)")
    if capacity_relaxation_pct < 0 or capacity_relaxation_pct > 0.5:
        raise HTTPException(400, "capacity_relaxation_pct must be between 0 and 0.5")
    try:
        window_slack_minutes = int(body.get("window_slack_minutes") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "window_slack_minutes must be an integer")
    if window_slack_minutes < 0 or window_slack_minutes > 480:
        raise HTTPException(400, "window_slack_minutes must be between 0 and 480 (8 hours)")
    requested_priority = body.get("priority_first") or []
    if not isinstance(requested_priority, list):
        raise HTTPException(400, "priority_first must be a list of location codes")
    priority_first = list(dict.fromkeys([
        *persisted.get("priority_first", []),
        *requested_priority,
    ]))
    weather_overrides = body.get("weather_overrides") or {}
    if not isinstance(weather_overrides, dict):
        raise HTTPException(400, "weather_overrides must be a dict {state: [trailer_config,...]}")
    for k, v in weather_overrides.items():
        if not isinstance(v, list):
            raise HTTPException(400, f"weather_overrides[{k!r}] must be a list of trailer configs")
    weather_overrides = {
        state: resolve_trailer_configs(configs, bundle, f"weather_overrides[{state!r}]")
        for state, configs in weather_overrides.items()
    }

    # Driver-hours override (paired-driver / team / sleeper cab modeling).
    # When set, replaces bundle.cost("max_driver_hours", 11.0) so post-solve
    # HOS validation uses the lifted cap. Solo cap is 11h DOT; team driving
    # commonly modeled at 20-22h since the second driver sleeps in the cab.
    driver_hours_override_raw = body.get("driver_hours_override")
    driver_hours_override: float | None = None
    if driver_hours_override_raw is not None:
        try:
            driver_hours_override = float(driver_hours_override_raw)
        except (TypeError, ValueError):
            raise HTTPException(400, "driver_hours_override must be a number (hours)")
        if driver_hours_override <= 0 or driver_hours_override > 24:
            raise HTTPException(400, "driver_hours_override must be between 0 and 24 hours")

    new_orders = [o for o in orders if o.order_id not in remove_orders and o.location_code not in remove_locations]
    new_rejected_orders = [
        order
        for order in sess.get("rejected_orders") or []
        if order.order_id not in remove_orders and order.location_code not in remove_locations
    ]
    new_locations = [l for l in locations if l.location_code not in remove_locations]

    new_bundle = _bundle_for_reoptimize(
        bundle,
        remove_trailer_configs=remove_trailer_configs,
        driver_hours_override=driver_hours_override,
    )

    # Live-traffic knobs (optional)
    departure_time = body.get("departure_time")
    traffic_mode = (body.get("traffic") or "off").lower()
    if traffic_mode not in ("off", "auto", "live"):
        raise HTTPException(400, "traffic must be one of 'off', 'auto', 'live'")

    finish_matrix = await relay_matrix_for_rating(sess, new_locations, new_bundle, effort)
    result, matrix = await run_in_threadpool(
        _scenario,
        new_orders,
        new_locations,
        new_bundle,
        settings.solver_seconds,
        search_effort=effort,
        finish_relay_matrix=finish_matrix,
        departure_time=departure_time,
        traffic=traffic_mode,
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=set(),
        rejected_orders=new_rejected_orders,
        scenario_context=sess.get("input_context"),
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        yard_equipment=sess.get("yard_equipment"),
    )
    note_standard_resolve(result, sess, effort)
    if sess.get("relay_drivers") is not None:
        relay_result = await run_in_threadpool(
            build_and_materialize_explicit_relays,
            result,
            new_locations,
            new_bundle,
            strict=settings.require_azure_maps,
            base_matrix=matrix,
            relay_fixed_matrix=sess.get("relay_fixed_matrix"),
        )
        if relay_result is None:
            sess.pop("relay_result", None)
        else:
            sess["relay_result"] = relay_result
    else:
        sess.pop("relay_result", None)
    original_context = sess.get("input_context") or {}
    effective_context = {
        **original_context,
        **RoutingScenario.from_inputs(
            new_orders,
            new_rejected_orders,
            order_selection=original_context.get("order_selection", "all_lines"),
            driver_schedule_source=str(
                original_context.get("driver_schedule_source", "none")
            ),
        ).context(),
    }
    scenario_options = {
        "capacity_relaxation_pct": capacity_relaxation_pct,
        "window_slack_minutes": window_slack_minutes,
        "weather_overrides": weather_overrides,
        "priority_first": priority_first,
    }
    save_result_scenario(
        sess,
        orders=new_orders,
        locations=new_locations,
        bundle=new_bundle,
        rejected_orders=new_rejected_orders,
        context=effective_context,
        options=scenario_options,
    )
    from .acknowledge import apply_acknowledgements
    from .approve_oversize import apply_stored_approvals
    apply_acknowledgements(result, sess.get("acknowledgements"))
    apply_stored_approvals(result, sess)
    # A what-if re-solve keeps the notes on the stores that always lay over, as an optimize does.
    for note in session_layover_notes(sess, new_bundle):
        if note not in result.warnings:
            result.warnings.append(note)
    # And on the lines left off for stores the DC does not deliver.
    for note in session_closed_store_notes(sess, profile_for_bundle(new_bundle)):
        if note not in result.warnings:
            result.warnings.append(note)
    # And on the cube and weight the run was planned to.
    for note in session_truck_limits_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    # And on the cross-dock lines held out, or planned, for stores with no other Grocery freight.
    for note in session_crossdock_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    for note in session_express_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    # And on the scheduled stores with no line, from the Billing Master Schedule.
    for note in session_billing_schedule_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    if extra:
        result.considerations.append(f"What-if: {extra}")
    if remove_orders:
        result.considerations.append(f"What-if: dropped {len(remove_orders)} orders")
    if remove_locations:
        result.considerations.append(f"What-if: dropped locations {sorted(remove_locations)}")
    if remove_trailer_configs:
        result.considerations.append(f"What-if: trailer configs unavailable {sorted(remove_trailer_configs)}")
    if driver_hours_override is not None:
        result.considerations.append(
            f"What-if: paired-driver / team mode \u2014 driver-hour cap raised to "
            f"{driver_hours_override:.1f}h (default 11h). Models a sleeper-cab team "
            f"where one driver rests while the other drives."
        )
    # Persist updated state so /api/explain and /api/delay-impact still work
    sess["result"] = result
    sess["cost_matrix"] = matrix
    save_result_scenario(
        sess,
        orders=new_orders,
        locations=new_locations,
        bundle=new_bundle,
        rejected_orders=new_rejected_orders,
        context=effective_context,
        options=scenario_options,
    )
    if persist_changes:
        sess["persisted_reoptimize"] = {
            "remove_trailer_configs": sorted(remove_trailer_configs),
            "priority_first": priority_first,
        }

    # Paired-driver markings are tied to specific route_ids from the previous
    # solve; route IDs aren't stable across re-solves, so we clear them and
    # warn the user. They can re-apply via the "Convert all candidates" CTA
    # or the /api/mark-paired endpoint.
    prev_paired = sess.get("paired_route_ids") or set()
    if prev_paired:
        n = len(prev_paired)
        sess["paired_route_ids"] = set()
        result.warnings.append(
            f"Reoptimize cleared {n} paired-driver marking{'s' if n != 1 else ''}. "
            f"Run 'convert all candidates' or re-mark routes if needed."
        )
    what_if = {
        "removed_orders": len(remove_orders),
        "removed_locations": sorted(remove_locations),
        "unavailable_trailer_configs": sorted(remove_trailer_configs),
        **scenario_options,
        "driver_hours_override": driver_hours_override,
        "persist_changes": persist_changes,
    }
    what_if = {key: value for key, value in what_if.items() if value}
    plan_events.record(
        session_id, plan_events.RESOLVE, _what_if_text(what_if), data={**what_if, "search_effort": effort}, sess=sess,
    )
    store.save(session_id, sess)

    return {"session_id": session_id, "result": result.model_dump()}
