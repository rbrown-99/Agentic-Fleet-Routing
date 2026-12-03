"""POST /api/append-orders/{session_id}

Accept one or more additional Routable Order Board files (or legacy orders
files), merge them with the session's existing orders, re-run optimization,
and return the new envelope. Original session_id is preserved so the UI
doesn't lose its selected route / drawer state.

Aaron called this out on 2026-06-03: "we could get a call saying, hey, we
have some, you know, last minute rush orders that need to be processed as
well. So, you know, instead of having to like try and combine those two
files together and run it again, maybe the option to either add an
additional file, you know, and just and then re-optimize would also
probably be a good thing too."

Add-on workbooks (Store Trailer Restrictions / Driver Schedule) uploaded
through the same multipart payload are merged into the session's
ConstraintBundle in place — useful when the dispatcher gets a revised
staffing sheet partway through a shift.
"""
from __future__ import annotations

from io import BytesIO
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..config import settings
from .. import jobs, persistence, plan_events
from ..commodity_groups import SESSION_KEY as COMMODITY_GROUPS_KEY, record as record_commodity_groups, stops as stops_on_unknown_code
from ..dc_profiles import profile_for_bundle
from ..parser import (
    parse_customer_orders,
    parse_orders,
)
from ..solver import CostMatrixError
from ..solver.relay_solver import build_and_materialize_explicit_relays
from ..solver.routing_contract import RoutingScenario, save_result_scenario
from ..location_aliases import remap_orders
from ..run_setup import RunSetupRequest, apply_run_setup, default_run_setup_context
from ..state import store
from ..uploads import apply_addons, classify_uploads
from .commodity_gate import name_orders_or_refuse, supplied_groups

router = APIRouter(prefix="/api", tags=["append-orders"])


async def _append_dc_session_orders(session_id: str, sess: dict, profile, raw_uploads, effort: str = "standard") -> dict:
    """Append boards to a routing-session profile (Denver) and re-plan."""
    from .. import dc_sessions
    from ..billing_schedule import (
        record_billing_schedule, refresh_billing_schedule_warning, session_billing_schedule_notes,
    )
    from ..closed_stores import hold_closed_orders, refresh_closed_store_warning, session_closed_store_notes
    from ..crossdock_only import (
        held_crossdock_orders, hold_crossdock_orders, record_crossdock_only, refresh_crossdock_warning,
        session_crossdock_notes, session_mode,
    )
    from ..express_delivery import (
        held_express_orders, hold_express_orders, record_express, refresh_express_warning,
        session_express_notes,
    )
    from ..parser.dc_reference import apply_session_fields
    from ..truck_limits import session_truck_limits_notes
    from .optimize import _run_pipeline_with_relay_matrix, note_standard_resolve

    bundle = sess["bundle"]
    existing = [*sess["orders"], *(sess.get("rejected_orders") or [])]
    # Cross-dock lines the run held out are decided again with the new lines: a store that now has other
    # Grocery freight carries them.
    held_crossdock = held_crossdock_orders(sess)
    held_express = held_express_orders(sess)
    try:
        package = sess.get("dc_reference_package") or dc_sessions.default_package(profile)
        uploads = dc_sessions.split_uploads(raw_uploads)
        if uploads.components:
            raise dc_sessions.DcSessionError(
                f"Reference workbooks cannot be appended; start a new {profile.label} run "
                "to change the store list, delivery schedule or routing sequence."
            )
        if not uploads.boards:
            raise dc_sessions.DcSessionError(
                f"Upload at least one {profile.label} Routable Order Board to append."
            )
        new_orders = dc_sessions.unique_orders(
            dc_sessions.parse_boards(profile, uploads.boards),
            {order.order_id for order in [*existing, *held_crossdock, *held_express]},
        )
        if not new_orders:
            raise HTTPException(400, "nothing to merge: every uploaded order line is already in this session")
        session_plan = dc_sessions.plan(
            profile, [*existing, *held_crossdock, *held_express, *new_orders], package, crossdock_only=session_mode(sess),
            held_orders=sess.get("held_orders"),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc

    apply_session_fields(bundle, session_plan.inputs)
    # Lines for stores the DC does not deliver join those already held out of the session.
    hold_closed_orders(sess, session_plan.closed_orders)
    refresh_closed_store_warning(sess, profile)
    hold_crossdock_orders(sess, session_plan.crossdock_orders)
    hold_express_orders(sess, session_plan.express_orders)
    locations = session_plan.inputs.locations
    codes = {location.location_code for location in locations}
    kept = [order for order in session_plan.analysis.orders if order.location_code in codes]
    rejected = [order for order in session_plan.analysis.orders if order.location_code not in codes]
    sess["locations"] = locations
    sess["orders"] = kept
    sess["rejected_orders"] = rejected
    sess["dropped_destinations"] = sorted({order.location_code for order in rejected})
    previous = sess.get("input_context") or {}
    sess["input_context"] = {
        **previous,
        **dc_sessions.input_context(
            profile, session_plan, bundle,
            reference_label=str(previous.get("reference_label") or profile.default_reference_label),
        ),
    }
    record_crossdock_only(sess, session_plan.crossdock_only)
    refresh_crossdock_warning(sess)
    record_express(sess, session_plan.express_hold)
    refresh_express_warning(sess)
    # The schedule check is made again on the lines the run now holds.
    record_billing_schedule(sess, session_plan.billing_schedule)
    refresh_billing_schedule_warning(sess)
    scenario = RoutingScenario.from_inputs(
        kept, rejected,
        driver_schedule_source=str(sess["input_context"].get("driver_schedule_source", "none")),
        held_orders=sess.get("held_orders"),
    )
    sess["input_context"].update(scenario.context())

    result, matrix, relay_fixed_matrix = await _run_pipeline_with_relay_matrix(
        kept,
        locations,
        bundle,
        settings.solver_seconds,
        traffic="off",
        paired_route_ids=set(),
        rejected_orders=rejected,
        scenario_context=sess["input_context"],
        search_effort=effort,
    )
    note_standard_resolve(result, sess, effort)
    save_result_scenario(
        sess, orders=kept, locations=locations, bundle=bundle,
        rejected_orders=rejected, context=sess["input_context"],
    )
    from .acknowledge import apply_acknowledgements
    from .approve_oversize import apply_stored_approvals
    apply_acknowledgements(result, sess.get("acknowledgements"))
    apply_stored_approvals(result, sess)
    added_files = [name or "Routable Order Board" for _blob, name in uploads.boards]
    session = session_plan.inputs.session
    result.considerations.append(
        f"Appended {len(new_orders)} new order line(s) from {len(added_files)} file(s): "
        f"{', '.join(added_files[:3])}" + (f" (+{len(added_files) - 3} more)" if len(added_files) > 3 else "")
        + f". {profile.label} {session.label} session re-planned for dispatch {session.dispatch_date}."
    )
    for note in session_plan.inputs.notes:
        if note not in result.warnings:
            result.warnings.append(note)
    # The session keeps the list of stores that always lay over it was started with; say so again.
    from ..solver.store_layovers import session_layover_notes
    for note in session_layover_notes(sess, bundle):
        if note not in result.warnings:
            result.warnings.append(note)
    for note in session_closed_store_notes(sess, profile):
        if note not in result.warnings:
            result.warnings.append(note)
    # The run keeps the cube and weight it was started with, and says so again.
    for note in session_truck_limits_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    for note in session_crossdock_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    for note in session_express_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    for note in session_billing_schedule_notes(sess):
        if note not in result.warnings:
            result.warnings.append(note)
    if uploads.ignored or uploads.informational:
        result.warnings.append(
            "Not used for this append: " + ", ".join([*uploads.informational, *uploads.ignored]) + "."
        )
    prev_paired = sess.get("paired_route_ids") or set()
    if prev_paired:
        sess["paired_route_ids"] = set()
        result.warnings.append(
            f"Append cleared {len(prev_paired)} paired-driver marking(s). "
            "Re-apply via 'Convert all candidates' if needed."
        )
    sess["result"] = result
    sess["cost_matrix"] = matrix
    sess["relay_fixed_matrix"] = relay_fixed_matrix
    from .plan_editor import record_engine_solve_snapshot
    record_engine_solve_snapshot(sess)
    plan_events.record(
        session_id, plan_events.ORDERS_APPENDED,
        f"Appended {len(new_orders)} order line(s) from {len(added_files)} file(s) and re-planned the session",
        data={"order_lines": len(new_orders), "files": len(added_files), "search_effort": effort},
        sess=sess,
    )
    store.save(session_id, sess)
    persistence.save_optimization_run(
        session_id, kind="append-orders", result=result,
        distance_source="azure_maps" if matrix.used_azure_maps else "haversine_fallback",
    )
    return {
        "session_id": session_id,
        "added_orders": len(new_orders),
        "added_files": added_files,
        "addons": {"store_restrictions": 0, "daily_profiles": 0, "combo_eligible_stores": 0},
        "result": result.model_dump(),
    }


def _session_or_404(session_id: str) -> dict:
    try:
        return store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")


async def _read_uploads(files: list[UploadFile]) -> list[tuple[bytes, str | None]]:
    """Read every upload up front, so a background job does not depend on the request that carried them."""
    if not files:
        raise HTTPException(400, "provide at least one orders file (multipart 'files')")
    raw_uploads: list[tuple[bytes, str | None]] = []
    for upload in files:
        data = await upload.read()
        if not data:
            continue
        raw_uploads.append((data, upload.filename))
    if not raw_uploads:
        raise HTTPException(400, "all uploaded files were empty")
    return raw_uploads


@router.post("/append-orders/{session_id}")
async def append_orders_endpoint(
    session_id: str,
    files: list[UploadFile] = File(...),
    # The caller waits on this one request, so it re-plans with the standard search unless this says "thorough".
    search_effort: Optional[str] = Form(None),
    # A JSON object naming each commodity code the pilot does not know, as {"ZZZ": "fresh"}.
    commodity_groups: Optional[str] = Form(None),
):
    from .optimize import resolve_effort
    effort = resolve_effort(search_effort)
    _session_or_404(session_id)
    raw_uploads = await _read_uploads(files)
    return await _append_orders(session_id, raw_uploads, effort, commodity_groups)


@router.post("/append-orders/{session_id}/async")
async def append_orders_async_endpoint(
    session_id: str,
    files: list[UploadFile] = File(...),
    search_effort: Optional[str] = Form(None),
    commodity_groups: Optional[str] = Form(None),
):
    """The same append as a background job, so the re-plan has no ~45 s limit; poll ``/api/optimize/jobs/{id}``.

    The re-plan repeats the plan's own search (Thorough on the pilot) unless the form says ``search_effort``.
    A board with a commodity code nobody has named is refused here with a 422, before a job exists.
    """
    from .optimize import resolve_effort, session_effort
    sess = _session_or_404(session_id)
    effort = resolve_effort(search_effort, session_effort(sess))
    raw_uploads = await _read_uploads(files)
    _refuse_unnamed_commodities(sess, raw_uploads, commodity_groups)
    job_id = jobs.start_background(
        session_id, lambda: _append_orders(session_id, raw_uploads, effort, commodity_groups), name="append-orders",
    )
    return JSONResponse(jobs.accepted(job_id, session_id), status_code=202)


def _refuse_unnamed_commodities(sess: dict, raw_uploads: list[tuple[bytes, str | None]], raw_groups: str | None) -> None:
    """Refuse an append whose boards carry a commodity code nobody has named, at submit time and with the session untouched."""
    profile = profile_for_bundle(sess.get("bundle"))
    supplied_groups(raw_groups)
    if not stops_on_unknown_code(profile) or profile.features.routing_sessions:
        return
    known = {
        order.order_id
        for order in [*(sess.get("orders") or []), *(sess.get("rejected_orders") or []), *(sess.get("held_orders") or [])]
    }
    new_orders = []
    try:
        classified = classify_uploads(raw_uploads)
    except ValueError:
        return  # the job reports a file it cannot read
    for index, blob in enumerate(classified.customer_orders):
        try:
            parsed = parse_customer_orders(blob, filename=classified.customer_order_names[index])
        except Exception:  # noqa: BLE001 - the job reports a board it cannot read
            continue
        new_orders.extend(order for order in parsed if order.order_id not in known)
    name_orders_or_refuse(
        [*(sess.get("orders") or []), *new_orders], profile, raw_groups, sess.get(COMMODITY_GROUPS_KEY),
    )


async def _append_orders(
    session_id: str, raw_uploads: list[tuple[bytes, str | None]], effort: str, commodity_groups: str | None = None,
) -> dict:
    sess = _session_or_404(session_id)

    existing_orders = list(sess["orders"])
    held_before = list(sess.get("held_orders") or [])
    # Held lines count as already uploaded, or re-sending the same board would
    # quietly route the lines this run set aside.
    existing_order_ids = {
        order.order_id
        for order in [*existing_orders, *(sess.get("rejected_orders") or []), *held_before]
    }
    locations = sess["locations"]
    bundle = sess["bundle"]

    # The uploads run through the unified classifier so the caller can pass
    # any combination of ROB / store restrictions / driver schedule blobs in
    # the same multipart payload.
    profile = profile_for_bundle(bundle)
    if profile.features.routing_sessions:
        return await _append_dc_session_orders(session_id, sess, profile, raw_uploads, effort)

    classified = classify_uploads(raw_uploads)

    # Merge any new ROBs into the session's order list.
    new_orders = []
    added_files: list[str] = []
    parse_errors: list[str] = []
    for index, blob in enumerate(classified.customer_orders):
        try:
            parsed = parse_customer_orders(
                blob,
                filename=classified.customer_order_names[index],
            )
        except Exception as e:  # noqa: BLE001
            parse_errors.append(f"customer ROB parse: {type(e).__name__}: {e}")
            continue
        for o in parsed:
            if o.order_id in existing_order_ids:
                continue
            new_orders.append(o)
            existing_order_ids.add(o.order_id)
        added_files.append("customer ROB")
    # Legacy-format orders files fall through here for back-compat.
    for blob, name in classified.legacy_blobs:
        try:
            parsed = parse_orders(blob)
        except Exception as e:  # noqa: BLE001
            parse_errors.append(
                f"failed to parse '{name or '<unnamed>'}': {type(e).__name__}: {e}"
            )
            continue
        for o in parsed:
            if o.order_id in existing_order_ids:
                continue
            new_orders.append(o)
            existing_order_ids.add(o.order_id)
        added_files.append(name or "<legacy orders>")

    # A commodity code nobody has named stops the append before anything changes; the choices already made
    # apply to the new lines, and a request may name more.
    planned, named_groups = name_orders_or_refuse(
        [*existing_orders, *new_orders], profile, commodity_groups, sess.get(COMMODITY_GROUPS_KEY),
    )
    existing_orders, new_orders = planned[:len(existing_orders)], planned[len(existing_orders):]
    if named_groups:
        sess[COMMODITY_GROUPS_KEY] = named_groups

    # Nothing to merge is refused before the add-ons touch the bundle: a refused append leaves the session as it was, and
    # that includes the areas a router let share a set (a Store Groups workbook ends that pool when it is applied).
    if not new_orders and not classified.store_restrictions and not classified.driver_schedule:
        raise HTTPException(
            400,
            "nothing to merge: no new orders found and no add-on workbook "
            "supplied. " + (" Parse errors: " + "; ".join(parse_errors) if parse_errors else ""),
        )

    # Merge any new add-on workbooks into the bundle in place.
    addon_summary = apply_addons(
        locations, bundle,
        store_restrictions_blob=classified.store_restrictions,
        driver_schedule_blob=classified.driver_schedule,
        store_groups_blob=classified.store_groups,
    )
    if classified.driver_schedule is not None:
        schedule_name = next((
            name for blob, name in raw_uploads
            if blob == classified.driver_schedule and name
        ), None)
        sess["input_context"] = {
            **(sess.get("input_context") or {}),
            "driver_schedule_source": "uploaded",
            "driver_schedule_label": schedule_name or "Uploaded Driver Schedule",
            "customer_acceptance_ready": True,
        }
        # A real schedule replaces the best-case counts the dispatcher left as-is.
        defaults = sess.pop("staffing_defaults", None) or {}
        sess["input_context"].pop("best_case_resources", None)
        if defaults.get("applied"):
            if sess.get("relay_drivers") == defaults.get("relay_turns"):
                sess["relay_drivers"] = None
            if bundle.direct_doubles_drivers == defaults.get("direct_doubles_drivers"):
                bundle.direct_doubles_drivers = None

    merged = existing_orders + new_orders
    aliases = dict(sess.get("location_aliases") or {})
    if aliases and new_orders:
        new_orders, _moved = remap_orders(new_orders, aliases)
        merged = existing_orders + new_orders
    run_setup_context = None
    previous_run_setup = (sess.get("input_context") or {}).get("run_setup")
    if sess.get("run_setup_request") is not None and new_orders:
        request = RunSetupRequest.from_session(sess["run_setup_request"])
        previous = previous_run_setup or {}
        rush_ids = set(sess.get("appended_order_ids") or ()) | {o.order_id for o in new_orders}
        # Appended lines stay on the day this run already resolved; the
        # schedule flags a rush order but never leaves it out.
        outcome = apply_run_setup(
            [*existing_orders, *held_before, *new_orders],
            request,
            pinned_day=None if request.delivery_day else previous.get("delivery_day"),
            pinned_day_source=previous.get("delivery_day_source"),
            rush_order_ids=rush_ids,
            raise_when_empty=False,
        )
        merged = outcome.kept
        sess["held_orders"] = [order for order, _reason in outcome.held]
        sess["held_reasons"] = {order.order_id: reason for order, reason in outcome.held}
        sess["appended_order_ids"] = sorted(rush_ids)
        run_setup_context = outcome.context
    elif previous_run_setup is not None and new_orders:
        run_setup_context = default_run_setup_context(merged)
    held_new_ids = {o.order_id for o in new_orders} & set(sess.get("held_reasons") or {})

    # Re-run the shared pipeline against the merged order set. It rebuilds the
    # pruned base matrix because new orders can introduce stores not present
    # before, and precomputes the exact fixed relay matrix concurrently.
    secs = settings.solver_seconds
    loc_codes = {l.location_code for l in locations}
    kept = [o for o in merged if o.location_code in loc_codes]
    newly_rejected = [o for o in merged if o.location_code not in loc_codes]
    rejected_by_id = {
        order.order_id: order
        for order in [*(sess.get("rejected_orders") or []), *newly_rejected]
    }
    rejected_orders = list(rejected_by_id.values())
    sess["orders"] = kept
    sess["rejected_orders"] = rejected_orders
    sess["dropped_destinations"] = sorted({
        order.location_code for order in rejected_orders
    })
    scenario = RoutingScenario.from_inputs(
        kept,
        rejected_orders,
        driver_schedule_source=str(
            (sess.get("input_context") or {}).get("driver_schedule_source", "none")
        ),
        held_orders=sess.get("held_orders"),
    )
    sess["input_context"] = {
        **(sess.get("input_context") or {}),
        **scenario.context(),
    }
    # What the router named, for the lines this plan now holds.
    record_commodity_groups(sess, kept)
    if run_setup_context is not None:
        sess["input_context"]["run_setup"] = run_setup_context
        sess["run_setup_context"] = run_setup_context
    from .optimize import _run_pipeline_with_relay_matrix, note_standard_resolve

    result, matrix, relay_fixed_matrix = await _run_pipeline_with_relay_matrix(
        kept,
        locations,
        bundle,
        secs,
        traffic="off",
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=set(),
        rejected_orders=rejected_orders,
        scenario_context=sess.get("input_context"),
        yard_equipment=sess.get("yard_equipment"),
        relay_fixed_matrix=sess.get("relay_fixed_matrix"),
        search_effort=effort,
    )
    note_standard_resolve(result, sess, effort)
    if sess.get("relay_drivers") is not None:
        try:
            relay_result = await run_in_threadpool(
                build_and_materialize_explicit_relays,
                result,
                locations,
                bundle,
                strict=settings.require_azure_maps,
                base_matrix=matrix,
                relay_fixed_matrix=relay_fixed_matrix,
            )
        except CostMatrixError as error:
            raise HTTPException(
                503,
                f"Routing distance service unavailable: {error}",
            ) from error
        if relay_result is None:
            sess.pop("relay_result", None)
        else:
            sess["relay_result"] = relay_result
    else:
        sess.pop("relay_result", None)
    save_result_scenario(
        sess,
        orders=kept,
        locations=locations,
        bundle=bundle,
        rejected_orders=rejected_orders,
        context=sess.get("input_context"),
    )
    from .acknowledge import apply_acknowledgements
    from .approve_oversize import apply_stored_approvals
    apply_acknowledgements(result, sess.get("acknowledgements"))
    apply_stored_approvals(result, sess)
    if new_orders:
        result.considerations.append(
            f"Appended {len(new_orders)} new order line(s) from {len(added_files)} "
            f"file(s): {', '.join(added_files[:3])}"
            + (f" (+{len(added_files) - 3} more)" if len(added_files) > 3 else "")
            + (
                f"; {len(held_new_ids)} of them held out of this run (see warnings)"
                if held_new_ids else ""
            )
        )
    if addon_summary.get("store_restrictions_applied"):
        result.considerations.append(
            f"Per-store trailer restrictions refreshed for "
            f"{addon_summary['store_restrictions_applied']} store(s)"
        )
    if addon_summary.get("daily_profiles_added"):
        n_combo = addon_summary.get("combo_eligible_stores", 0)
        result.considerations.append(
            f"Driver schedule refreshed: {addon_summary['daily_profiles_added']} "
            f"day(s) loaded; {n_combo} store(s) flagged combo-eligible"
        )
    if parse_errors:
        result.warnings.extend(parse_errors)
    # Paired-driver markings are tied to old route_ids; clear like reoptimize.
    prev_paired = sess.get("paired_route_ids") or set()
    if prev_paired:
        sess["paired_route_ids"] = set()
        result.warnings.append(
            f"Append cleared {len(prev_paired)} paired-driver marking(s). "
            f"Re-apply via 'Convert all candidates' if needed."
        )

    sess["result"] = result
    sess["cost_matrix"] = matrix
    sess["relay_fixed_matrix"] = relay_fixed_matrix
    from .plan_editor import record_engine_solve_snapshot
    record_engine_solve_snapshot(sess)
    plan_events.record(
        session_id, plan_events.ORDERS_APPENDED,
        (
            f"Appended {len(new_orders)} order line(s) from {len(added_files)} file(s) and re-solved"
            if new_orders else "Applied an add-on workbook (no new order lines) and re-solved"
        ),
        data={
            "order_lines": len(new_orders), "files": len(added_files), "held": len(held_new_ids),
            "store_restrictions": addon_summary.get("store_restrictions_applied", 0),
            "driver_schedule_days": addon_summary.get("daily_profiles_added", 0), "search_effort": effort,
        },
        sess=sess,
    )
    store.save(session_id, sess)
    persistence.save_optimization_run(
        session_id, kind="append-orders", result=result,
        distance_source="azure_maps" if matrix.used_azure_maps else "haversine_fallback",
    )

    return {
        "session_id": session_id,
        "added_orders": len(new_orders),
        "held_new_orders": len(held_new_ids),
        "added_files": added_files,
        "addons": {
            "store_restrictions": addon_summary.get("store_restrictions_applied", 0),
            "daily_profiles": addon_summary.get("daily_profiles_added", 0),
            "combo_eligible_stores": addon_summary.get("combo_eligible_stores", 0),
        },
        "result": result.model_dump(),
    }
