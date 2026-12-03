"""POST /api/optimize — run full pipeline."""
from __future__ import annotations

import asyncio
import copy
import logging
import threading
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..commodity_groups import SESSION_KEY as COMMODITY_GROUPS_KEY, named_note as commodity_groups_note, record as record_commodity_groups
from ..dc_profiles import build_dc_context, profile_for_bundle, service_minutes_for
from ..models import DcContext, Exception_, SearchReport
from ..parser import (
    parse_constraints,
    parse_customer_orders,
    parse_customer_reference,
    parse_locations,
    parse_orders,
)
from .. import persistence, plan_events, run_origin
from ..solver import CostMatrixError, apply_hos_relays, build_cost_matrix, solve_vrp, validate_routes
from ..solver.constraint_encoder import trailer_lengths_ft
from ..solver.cost_matrix import certify_route_edges, estimate_routing_transactions, matrix_requires_refresh
from ..solver.cost_model import effective_rates
from ..solver.direct_doubles import shared_areas_note
from ..solver.repeat_delivery import apply_repeat_deliveries
from ..solver.routing_contract import (
    RoutingScenario,
    save_result_scenario,
    validate_scenario_result,
)
from ..solver.relay_solver import (
    RELAY_SUPERSEDED_CODES,
    build_and_materialize_explicit_relays,
    build_relay_fixed_matrix,
    reconcile_relay_artifacts,
    relay_transfer_location_codes,
)
from ..solver.vrp_solver import _pick_run_day, select_primary_depot
from ..solver.search_variants import SearchVariant
from ..solver.trailer_loading import apply_trailer_load_plans
from ..state import store
from ..truck_limits import confirmed_cube_note
from .. import jobs
from ..location_aliases import apply_confirmed_aliases
from ..run_setup import assign_route_numbers, default_run_setup_context
from ..uploads import apply_addons, classify_uploads
from .commodity_gate import name_orders_or_refuse, name_session_or_refuse
from .frozen_last_repair import frozen_last_note, repair_frozen_last
from .relay_only_repair import relay_only_note, repair_relay_only_stores

router = APIRouter(prefix="/api", tags=["optimize"])

log = logging.getLogger(__name__)


_RELAY_NOTE_PREFIX = "Relays:"
# Sessions saved before 2026-09-28 carry the older prefix.
_LEGACY_RELAY_NOTE_PREFIX = "HOS relays:"

# Certification re-solve passes. Deliberately a fixed count, not a wall-clock
# budget: a time budget would make the plan depend on machine speed and load.
# Since the matrix moved to the sync endpoint effectively every cell is a real
# truck distance, so there is normally nothing pending and this exits on the
# first pass. The bound only matters for a board with genuinely unroutable legs.
CERTIFY_MAX_PASSES = 3
_AZURE_MAPS_ROUTING_USD_PER_1000 = 4.50


def _matrix_usage_receipt(matrix, relay_fixed_matrix) -> dict:
    entries = []
    for name, selected in (
        ("route_matrix", matrix),
        ("relay_fixed_matrix", relay_fixed_matrix),
    ):
        if selected is None:
            continue
        locations = len(selected.location_codes)
        cells = locations * locations
        cold_transactions = estimate_routing_transactions(locations)
        attempted_transactions = (
            cold_transactions
            if selected.used_azure_maps and not selected.cached
            else 0
        )
        directions_transactions = selected.directions_transactions
        entries.append({
            "name": name,
            "locations": locations,
            "cells": cells,
            "cold_cache_transactions": cold_transactions,
            "attempted_transactions": attempted_transactions,
            "directions_transactions": directions_transactions,
            "cache_hit": selected.cached,
            "used_azure_maps": selected.used_azure_maps,
            # Seconds the matrix took to build or load (None for one saved before the build was timed).
            "build_seconds": vars(selected).get("build_seconds"),
        })
    cold_total = sum(item["cold_cache_transactions"] for item in entries)
    attempted_total = sum(
        item["attempted_transactions"] + item["directions_transactions"]
        for item in entries
    )
    return {
        "matrices": entries,
        "cold_cache_transactions": cold_total,
        "attempted_transactions": attempted_total,
        "estimated_list_cost_if_cold_usd": round(
            cold_total * _AZURE_MAPS_ROUTING_USD_PER_1000 / 1000,
            4,
        ),
        "estimated_list_cost_this_request_usd": round(
            attempted_total * _AZURE_MAPS_ROUTING_USD_PER_1000 / 1000,
            4,
        ),
    }


def _relay_applied_message(
    route, availability_assumed: bool, relay_only_stores: list[str],
) -> tuple[str, str]:
    """Finding code and text for a route that holds a relay turn."""
    turn = (
        f"{route.relay_lane} relay turn "
        f"{'provisionally assumed' if availability_assumed else 'allocated'} "
        f"through {route.relay_yard}"
    )
    check = (
        "Confirm actual relay-turn capacity in Daily Staffing before dispatch."
        if availability_assumed
        else "Verify the leg decomposition before dispatch."
    )
    if route.relay_reason == "relay_only":
        return "RELAY_TURN_APPLIED", (
            f"{route.route_id} has a {turn} because "
            f"{', '.join(relay_only_stores) or 'a stop'} may only ride relay loads "
            f". {check}"
        )
    if route.relay_reason == "doubles_staffing":
        return "RELAY_TURN_APPLIED", (
            f"{route.route_id} has a spare {turn}: no area-qualified doubles driver "
            "can take this set, and the relay keeps it together instead of splitting "
            "it into single trailers (the legacy router's 9/26 Fresh plan relays every Boise "
            f"set this way). {check}"
        )
    return "HOS_RELAY_APPLIED", (
        f"{route.route_id} has an HOS-qualified {turn}; the original "
        f"solo-driver HOS/layover findings are resolved by the relay. {check}"
    )


def _apply_relays_and_note(
    result, locations, bundle, *, relay_drivers: dict | None = None, paired_route_ids=None,
    plan_day: str | None = None,
) -> dict:
    """Assign relay turns on ``result.routes`` and refresh the relay
    consideration line. Shared by the optimize pipeline, the staffing PUT
    (after the dispatcher changes relay-turn capacity) and mark-paired.
    Idempotent, so callers that already applied relays before validation get
    the same flags back."""
    summary = apply_hos_relays(
        result.routes, locations, bundle,
        relay_drivers=relay_drivers, paired_route_ids=paired_route_ids,
        plan_day=plan_day,
    )
    reconcile_relay_artifacts(result)
    # Once a relay turn is allocated, the original route's solo HOS and
    # layover findings are no longer actionable. Preserve every other
    # validation finding and replace those with one auditable INFO event.
    applied_routes = {r.route_id: r for r in result.routes if r.relay_applied}
    availability_assumed = bool(summary.get("availability_assumed"))
    relay_only = set(getattr(bundle, "store_groups_relay_only_codes", None) or ())
    result.exceptions = [
        finding for finding in result.exceptions
        if finding.code not in {"HOS_RELAY_APPLIED", "RELAY_TURN_APPLIED"}
    ]
    if applied_routes:
        result.exceptions = [
            finding for finding in result.exceptions
            if finding.route_id not in applied_routes
            or finding.code not in RELAY_SUPERSEDED_CODES
        ]
        for route in applied_routes.values():
            if route.relay_reason == "relay_only":
                stores = sorted({
                    stop.location_code for stop in route.stops
                    if stop.location_code in relay_only
                })
            else:
                stores = []
            code, message = _relay_applied_message(route, availability_assumed, stores)
            result.exceptions.append(Exception_(
                severity="INFO", code=code, route_id=route.route_id, message=message,
            ))
    # Lead and pup loads follow the routes as they now stand. An
    # explicit relay's Sundries tours replace them when relays are materialized.
    apply_trailer_load_plans(result, bundle)
    # Refresh our two owned lines (idempotent on staffing re-apply) and drop the
    # solver's broader "Driver HOS:" note — the relay note below supersedes it
    # with the availability-aware count, so the plan shows one consistent figure.
    result.considerations = [
        c for c in result.considerations
        if not c.startswith((_RELAY_NOTE_PREFIX, _LEGACY_RELAY_NOTE_PREFIX))
        and not c.startswith("Trailer legality:")
        and not c.startswith("Driver HOS:")
    ]
    # Trailer legality is always enforced — surface it on its own line.
    result.considerations.append(
        "Trailer legality: state combo-length limits are enforced (MT trailing "
        "pup maximum 40 ft; 45+45 is blocked in MT and CO). Illegal sets are "
        "swapped to the largest legal set that "
        "fits, or flagged when none does."
    )
    over = summary["over_hos_total"]
    relayed = summary["applied_total"]
    relay_only_total = sum(summary.get("relay_only_by_lane", {}).values())
    staffing_total = sum(summary.get("doubles_staffing_by_lane", {}).values())
    uncovered = sum(summary.get("uncovered_by_lane", {}).values())
    if not (over or relayed or relay_only_total or summary["over_hos_no_lane"]):
        return summary
    parts: list[str] = []
    if over:
        lanes_hit = [lbl for lbl, n in summary["over_hos_by_lane"].items() if n > 0]
        yards = sorted({summary["lane_yards"][lbl] for lbl in lanes_hit})
        parts.append(
            f"{over} route(s) exceed a single driver's {summary['cap_hours']:.0f}h "
            f"limit on the {', '.join(lanes_hit)} lane(s) and should relay at "
            f"{', '.join(yards)}."
        )
    if relay_only_total:
        parts.append(
            f"{relay_only_total} route(s) carry a store that may only ride relay "
            "loads, so they take a turn first."
        )
    if staffing_total:
        parts.append(
            f"{staffing_total} set(s) that no area-qualified doubles driver can take "
            "use a spare relay turn instead of splitting into single trailers."
        )
    if relay_drivers is not None:
        parts.append(
            f"{relayed} of the relay turns entered in Daily Staffing are used"
            + (
                f"; {uncovered} route(s) still need a turn. Where the driver can "
                "finish every delivery, those run direct and lay over after the "
                "last stop (provisional)."
                if uncovered else "."
            )
        )
    elif relayed:
        parts.append(
            f"All {relayed} relay(s) are provisional under the default ample-turn "
            "assumption. Enter the actual Sundries and Butte turns in Daily Staffing."
        )
    if summary["over_hos_no_lane"] > 0:
        parts.append(
            f"{summary['over_hos_no_lane']} more over-HOS route(s) are not on a "
            "configured Boise/Montana relay lane. Do not default to a team: "
            "re-cluster North Dakota with the Montana Hi-Line or Glendive and use "
            "a fresh Butte relay driver when needed; re-cluster Wyoming; re-cluster "
            "or split other lanes to preserve the delivery window."
        )
    result.considerations.append(f"{_RELAY_NOTE_PREFIX} " + " ".join(parts))
    return summary


def _plan_dc_context(profile, bundle, result, scenario_context: dict | None) -> DcContext:
    """Stamp the plan with its DC; parse stores the session details upfront."""
    stored = (scenario_context or {}).get("dc_context")
    context = DcContext.model_validate(stored) if stored else build_dc_context(profile)
    if getattr(bundle, "dry_trailer_limit", None) is not None:
        context.dry_trailer_limit = bundle.dry_trailer_limit
        context.dry_trailers_used = sum(route.trailer_body == "dry" for route in result.routes)
    if getattr(bundle, "multi_temp_trailer_limit", None) is not None:
        context.multi_temp_trailer_limit = bundle.multi_temp_trailer_limit
        context.multi_temp_trailers_used = sum(
            route.trailer_body == "multi_temp" for route in result.routes
        )
    return context


@dataclass
class _ScenarioInputs:
    """What the pipeline plans and the locations its distance matrix must cover."""

    scenario: RoutingScenario
    orders: list
    rejected: list
    dropped: list[str]
    needed_codes: set[str]
    depot: object | None
    profile: object
    matrix_locations: list


def _scenario_inputs(orders, locations, bundle, rejected_orders, scenario_context: dict | None) -> _ScenarioInputs:
    # Drop any orders whose destination is not in the location table.
    # Real customer feeds occasionally contain phantom destinations that would
    # otherwise crash the cost matrix.
    loc_codes = {l.location_code for l in locations}
    kept = [o for o in orders if o.location_code in loc_codes]
    rejected_by_id = {
        order.order_id: order
        for order in [*(rejected_orders or []), *orders]
        if order.location_code not in loc_codes
    }
    rejected = list(rejected_by_id.values())
    dropped = sorted({o.location_code for o in rejected})
    scenario = RoutingScenario.from_inputs(
        kept,
        rejected,
        order_selection=(scenario_context or {}).get("order_selection", "all_lines"),
        driver_schedule_source=str(
            (scenario_context or {}).get("driver_schedule_source", "none")
        ),
    )
    orders = list(scenario.selected_orders)

    # Shrink the location set passed to the matrix builder to *only* the
    # real depot + locations actually referenced by an order + the four relay
    # transfer nodes needed by Daily Staffing. The customer SLC
    # reference workbook lists 583 stores; on any given dispatch day only
    # ~50-60 are routed. That collapses the cost matrix from 583² (~340k
    # cells, far over the Azure Maps sync limit) to ~60² (~3,600 cells —
    # well inside) so we get truck-routed mileage on every run instead of
    # falling back to haversine.
    needed_codes = {o.location_code for o in orders}
    depot = select_primary_depot(locations, orders)
    if depot is not None:
        needed_codes.add(depot.location_code)
    profile = profile_for_bundle(bundle)
    if profile.features.relays:
        needed_codes.update(relay_transfer_location_codes(locations))
    matrix_locations = [l for l in locations if l.location_code in needed_codes]
    return _ScenarioInputs(scenario, orders, rejected, dropped, needed_codes, depot, profile, matrix_locations)


def _build_scenario_matrix(inputs: _ScenarioInputs, *, departure_time: str | None, traffic: str):
    started = time.perf_counter()
    try:
        matrix = build_cost_matrix(
            inputs.matrix_locations,
            departure_time=departure_time,
            traffic=traffic if traffic in ("off", "auto", "live") else "off",
            strict=settings.require_azure_maps,
        )
    except CostMatrixError as e:
        # Strict mode (require_azure_maps) — surface a clear, retryable error
        # instead of returning silently-approximate mileage and cost.
        raise HTTPException(503, f"Routing distance service unavailable: {e}")
    matrix.build_seconds = round(time.perf_counter() - started, 2)
    return matrix


def normalize_working_assumptions(value: str | None) -> str | None:
    """'on' or 'off' as asked for, None when the request does not say (the plan keeps its setting)."""
    if value is None or not value.strip():
        return None
    flag = value.strip().lower()
    if flag not in ("on", "off"):
        raise HTTPException(422, "working_assumptions must be 'on' or 'off'")
    return flag


def _remember_run_choices(sess: dict, effort: str, working_assumptions: str | None) -> None:
    """Keep the search effort and the working-assumptions switch with the plan.

    Later re-solves of the same plan (move a stop, add orders, change staffing) use the same
    choices, so a plan does not quietly get a weaker search or other assumptions.
    """
    sess["search_effort"] = effort
    flag = normalize_working_assumptions(working_assumptions)
    if flag is not None:
        sess["bundle"].working_assumptions = flag == "on"


SEARCH_EFFORTS = ("standard", "thorough")


def normalize_search_effort(value: str | None) -> str:
    """The effort a request asks for, or the server default; anything else is a 422."""
    effort = (value or settings.search_effort or "standard").strip().lower()
    if effort not in SEARCH_EFFORTS:
        raise HTTPException(422, f"search_effort must be one of: {', '.join(SEARCH_EFFORTS)}")
    return effort


# A re-solve the page waits on in one request (re-optimize, a staffing re-plan, appended orders) has to answer
# inside the Static Web App front door's ~45 s, and a Thorough search of a full board takes 25 to 65 s: measured
# live in fleet operating policy, re-optimize on the October 19 and 23 boards was cut at 45.1 s while its solve ran on. The
# blocking routes therefore run the standard search unless the caller asks for more (an adapter or a tool on the
# internal path, which have no such limit, sends search_effort). The page uses the background-job routes
# (``/async``), which repeat the plan's own effort, as the first optimize does.
RESOLVE_NOTE = (
    "This re-solve used the standard search so it answers inside the page's 45-second limit. "
    "Run Parse + Optimize again for the plan the Thorough search keeps."
)


def resolve_effort(requested, default: str = "standard") -> str:
    """The search effort for a re-solve: ``default`` unless the caller says otherwise (422 if it is not an effort)."""
    text = "" if requested is None else str(requested).strip()
    return normalize_search_effort(text) if text else default


def session_effort(sess: dict) -> str:
    """The search effort the session's plan was made with, which a background re-solve repeats."""
    return normalize_search_effort(sess.get("search_effort"))


async def relay_matrix_for_rating(sess: dict, locations, bundle, effort: str):
    """The relay yards' matrix a Thorough re-solve needs, so each start is rated with its relay turns priced.

    The first optimize rates its starts that way (``_run_pipeline_with_relay_matrix``); a re-solve that skips it picks
    among plans before the relay legs are priced and can choose differently (measured live in fleet operating policy: the first solve
    kept the 30-route plan without a violation, a re-optimize of the same inputs the 29-route plan with one).
    None for a Standard search, for a plan with no relay drivers and for a profile without relay lanes.
    """
    if effort != "thorough" or sess.get("relay_drivers") is None or not profile_for_bundle(bundle).features.relays:
        return None
    matrix = sess.get("relay_fixed_matrix")
    if matrix is None:
        try:
            matrix = await run_in_threadpool(build_relay_fixed_matrix, locations, strict=settings.require_azure_maps)
        except CostMatrixError as error:
            raise HTTPException(503, f"Routing distance service unavailable: {error}") from error
        sess["relay_fixed_matrix"] = matrix
    return matrix


def note_standard_resolve(result, sess: dict, effort: str) -> None:
    """Say so on the plan when a re-solve of a Thorough plan ran the standard search, so the plan band does not suggest otherwise."""
    if effort == "standard" and sess.get("search_effort") == "thorough":
        result.search_report = SearchReport(effort="standard", starts=1, note=RESOLVE_NOTE)


def run_scenario_with_effort(
    orders, locations, bundle, solver_seconds: int, *,
    search_effort: str | None = None, finish_relay_matrix=None, **kwargs,
):
    """``run_routing_scenario`` as a Standard or a Thorough search; returns (result, matrix).

    Standard is the one-start search the pipeline has always run. Thorough also runs a few
    other starts in worker processes and keeps the best plan (see solver/best_of_k.py); it
    builds the distance matrix once so the extra starts add no Azure Maps transactions.
    ``finish_relay_matrix`` is the relay yards' matrix: when the caller prices relay turns
    after the pipeline (it passes relay drivers), each start is rated with them priced.
    """
    effort = normalize_search_effort(search_effort)
    if effort == "standard":
        result, matrix = run_routing_scenario(orders, locations, bundle, solver_seconds, **kwargs)
        result.search_report = SearchReport(effort="standard", starts=1)
        return result, matrix

    from ..solver import best_of_k

    matrix = kwargs.pop("matrix", None)
    if matrix is None:
        bundle.relay_drivers = kwargs.get("relay_drivers")
        inputs = _scenario_inputs(orders, locations, bundle, kwargs.get("rejected_orders"), kwargs.get("scenario_context"))
        matrix = _build_scenario_matrix(
            inputs, departure_time=kwargs.get("departure_time"), traffic=kwargs.get("traffic", "off"),
        )
    common = dict(orders=orders, locations=locations, bundle=bundle, solver_seconds=solver_seconds, matrix=matrix, **kwargs)
    finish = None
    if finish_relay_matrix is not None and kwargs.get("relay_drivers") is not None:
        finish = {
            "locations": locations, "bundle": bundle, "strict": settings.require_azure_maps,
            "relay_fixed_matrix": finish_relay_matrix,
        }
    return best_of_k.run_thorough(
        lambda: run_routing_scenario(**common), common, starts=search_starts_for(bundle), finish=finish,
    )


def search_starts_for(bundle) -> int:
    """Starts a Thorough search runs for this bundle's DC: ``SEARCH_STARTS``, held to the DC's own most (Denver's plans
    vary little from start to start, so more than its cap are CPU spent for nothing)."""
    starts = max(1, settings.search_starts)
    cap = profile_for_bundle(bundle).search_starts_max
    return starts if cap is None else min(starts, cap)


def run_routing_scenario(
    orders, locations, bundle, solver_seconds: int,
    *,
    departure_time: str | None = None,
    traffic: str = "off",
    relay_drivers: dict | None = None,
    paired_route_ids=None,
    rejected_orders=None,
    scenario_context: dict | None = None,
    matrix=None,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date=None,
    yard_equipment: dict[str, dict[str, int]] | None = None,
    search_variant: SearchVariant | None = None,
):
    """Run the authoritative parse-normalized routing scenario pipeline.

    Every product entry point should use this wrapper so distance evidence,
    OR-Tools, operating passes, certification, validation, relays, and final
    scenario invariants are applied in the same order.
    """
    bundle.relay_drivers = relay_drivers
    inputs = _scenario_inputs(orders, locations, bundle, rejected_orders, scenario_context)
    scenario, orders, rejected, dropped = inputs.scenario, inputs.orders, inputs.rejected, inputs.dropped
    needed_codes, depot, profile = inputs.needed_codes, inputs.depot, inputs.profile
    matrix_locations = inputs.matrix_locations

    if matrix is None:
        matrix = _build_scenario_matrix(inputs, departure_time=departure_time, traffic=traffic)
    elif not {l.location_code for l in matrix_locations}.issubset(set(matrix.location_codes)):
        # The lane codes in needed_codes name relay meet points and yards even when a
        # dataset has no such locations; only the locations a matrix would be built for count.
        missing = sorted({l.location_code for l in matrix_locations} - set(matrix.location_codes))
        raise ValueError(
            "provided cost matrix does not cover routing scenario locations: "
            + ", ".join(missing[:10])
        )
    elif matrix_requires_refresh(matrix):
        raise HTTPException(
            409, "Saved distance evidence predates the chunk-index correction. "
            "Re-upload and optimize a new session before reusing this plan.",
        )
    locations_by_code = {location.location_code: location for location in matrix_locations}
    certified_total = 0
    if depot is not None:
        depot_pairs = {
            pair
            for code in needed_codes - {depot.location_code}
            for pair in (
                (depot.location_code, code),
                (code, depot.location_code),
            )
            if pair in matrix.uncertified_pairs
        }
        certified_total += certify_route_edges(matrix, locations_by_code, depot_pairs)
    result = solve_vrp(
        orders,
        locations,
        matrix,
        bundle,
        solver_seconds=solver_seconds,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
        search_variant=search_variant,
    )

    def route_pairs(routes) -> set[tuple[str, str]]:
        pairs: set[tuple[str, str]] = set()
        if depot is None:
            return pairs
        for route in routes:
            codes = [
                depot.location_code,
                *(stop.location_code for stop in route.stops),
                depot.location_code,
            ]
            actual = set(zip(codes, codes[1:]))
            pairs.update(actual & matrix.uncertified_pairs)
            if trailer_lengths_ft(route.trailer_config)[1]:
                restricted = any(
                    restriction.applies_to(route.trailer_config)
                    and restriction.restriction_type == "INTERSTATE_ONLY"
                    for restriction in bundle.road_restrictions
                )
                if restricted:
                    pairs.update(actual)
        return pairs

    # Each pass re-solves, so the count is capped. The final certification below
    # is what guarantees the returned plan is certified and always runs.
    for _ in range(CERTIFY_MAX_PASSES):
        pairs = route_pairs(result.routes)
        if not pairs:
            break
        pending = pairs & matrix.uncertified_pairs
        certified = certify_route_edges(matrix, locations_by_code, pairs)
        certified_total += certified
        if not pending:
            # Every edge this plan uses is certified; the rest were LCV
            # motorway-evidence edges, so there is nothing left to re-solve on.
            break
        if not pending - matrix.uncertified_pairs:
            # Directions resolved nothing pending; let the validator report the
            # edges rather than looping on a pair it cannot route.
            break
        # Exact Directions values can change sequence, timing, and cost, and the
        # new plan can use edges the previous one never touched.
        result = solve_vrp(
            orders,
            locations,
            matrix,
            bundle,
            solver_seconds=solver_seconds,
            capacity_relaxation_pct=capacity_relaxation_pct,
            window_slack_minutes=window_slack_minutes,
            weather_overrides=weather_overrides,
            priority_first=priority_first,
            plan_date=plan_date,
            search_variant=search_variant,
        )
    plan_day = _pick_run_day(orders)

    def certify_edited(routes) -> None:
        nonlocal certified_total
        certified_total += certify_route_edges(matrix, locations_by_code, route_pairs(routes))

    relay_only_moves = []
    if profile.features.relays:
        # Operating policy: relay-only stores always ride the
        # relay, and other stores may come off a relay load onto a DSD route.
        # Runs before the final certification so the edges the moves create
        # are certified too.
        relay_only_moves = repair_relay_only_stores(
            result, locations, bundle, matrix=matrix, relay_drivers=relay_drivers,
            paired_route_ids=paired_route_ids, plan_day=plan_day,
            yard_equipment=yard_equipment, depot=depot, certify=certify_edited,
        )
    frozen_last_moves = []
    if profile.frozen_last_rule:
        # Operating policy: a trailer's Frozen store is its last stop. After the relay-only moves,
        # which change the stores on a route, and before the certification below, which covers the new edges.
        frozen_last_moves = repair_frozen_last(
            result, locations, bundle, matrix=matrix, depot=depot, certify=certify_edited,
            paired_route_ids=paired_route_ids, plan_day=plan_day, yard_equipment=yard_equipment, plan_date=plan_date,
        )
    # The loop re-solves at the end of a pass, so the plan we are about to
    # return may use edges no pass has certified yet.
    final_pairs = route_pairs(result.routes)
    if final_pairs:
        certified_total += certify_route_edges(matrix, locations_by_code, final_pairs)
    if certified_total:
        result.considerations.append(
            f"Truck edge certification: {certified_total} final edge check(s) "
            "resolved through cached Azure Route Directions; exact distance, "
            "time, and motorway access evidence replaced matrix estimates."
        )
    # Operating policy: a second delivery to a store another route also serves takes less time.
    # Priced on the finished plan, before the hours and windows are checked.
    repeat_note = apply_repeat_deliveries(
        result.routes, profile, service_minutes_for(bundle), effective_rates(bundle, plan_date),
    )
    if repeat_note:
        from .move_stops import refresh_plan_totals

        refresh_plan_totals(result)
        result.considerations.append(repeat_note)
    if profile.features.relays:
        # Relay turns decide which sets still need an area doubles driver and
        # which relay-lane routes fall back to a layover, so the flags must be
        # final before validation. _apply_relays_and_note below re-derives the
        # same flags and writes the findings.
        apply_hos_relays(
            result.routes, locations, bundle, relay_drivers=relay_drivers,
            paired_route_ids=paired_route_ids, plan_day=plan_day,
        )
    findings = validate_routes(
        result.routes,
        locations,
        bundle,
        plan_day_of_week=plan_day,
        matrix=matrix,
        # Without this a route the dispatcher marked as a team/sleeper cab is
        # re-checked against the solo 11h cap on every re-optimize, so the
        # marking silently does nothing (/api/validate honoured it, the
        # pipeline did not).
        paired_route_ids=paired_route_ids,
        yard_equipment=yard_equipment,
    )
    # merge validator findings into result.exceptions (keep solver ones first)
    existing_codes = {(e.code, e.route_id, e.location_code) for e in result.exceptions}
    for f in findings:
        key = (f.code, f.route_id, f.location_code)
        if key not in existing_codes:
            result.exceptions.append(f)
    # Relay turns (Fleet Operations 2026-07-08; Acme 2026-09-25): relay-only
    # stores, then over-hours routes, then spare turns for sets no area
    # driver can take. The consideration keeps the coverage gap visible.
    if profile.features.relays:
        _apply_relays_and_note(result, locations, bundle,
                               relay_drivers=relay_drivers,
                               paired_route_ids=paired_route_ids,
                               plan_day=plan_day)
    result.exceptions.extend(validate_scenario_result(scenario, result, bundle=bundle))
    result.dc_context = _plan_dc_context(profile, bundle, result, scenario_context)
    apply_run_setup_to_result(result, (scenario_context or {}).get("run_setup"), orders)
    # Again after numbering, so the trailer findings name both route numbers.
    apply_trailer_load_plans(result, bundle)
    relay_only_text = relay_only_note(relay_only_moves, result.routes)
    if relay_only_text:
        result.considerations.append(relay_only_text)
    frozen_last_text = frozen_last_note(frozen_last_moves, result)
    if frozen_last_text:
        result.considerations.append(frozen_last_text)
    # Where the plan loads trucks above the cube Acme confirmed, say how many routes pass it; counts only.
    cube_text = confirmed_cube_note(result.routes, bundle, profile)
    if cube_text:
        result.considerations.append(cube_text)
    # The commodity codes a router named for this run; every solve path repeats them from the input context.
    named_text = commodity_groups_note(scenario_context)
    if named_text:
        result.considerations.append(named_text)
        if named_text not in result.warnings:
            result.warnings.append(named_text)
    # The areas a router let share a set, which no Acme rule has allowed yet; every solve path repeats them.
    shared_text = shared_areas_note(bundle)
    if shared_text:
        result.considerations.append(shared_text)
    if dropped:
        line_count = len(rejected)
        destination_count = len(dropped)
        sample = ", ".join(dropped[:5])
        more = (
            f" (+{destination_count - 5} more)"
            if destination_count > 5 else ""
        )
        result.warnings.append(
            f"{line_count} order line{'s' if line_count != 1 else ''} across "
            f"{destination_count} destination{'s' if destination_count != 1 else ''} "
            f"skipped: destination not in location table: {sample}{more}"
        )
    # Traffic-mode note for the considerations strip
    if matrix.traffic_mode == "live":
        depart_note = f" (depart {matrix.departure_time_iso})" if matrix.departure_time_iso else ""
        result.considerations.append(
            f"Travel times: Azure Maps truck profile + live traffic{depart_note}"
        )
    elif matrix.traffic_mode == "live-fallback-haversine":
        if matrix.fallback_reason == "no_key":
            result.warnings.append(
                "Requested live-traffic travel times but Azure Maps key is not "
                "configured on the server \u2014 used haversine estimate instead. "
                "Times don't reflect congestion."
            )
        elif matrix.fallback_reason == "too_large":
            result.warnings.append(
                "Requested live-traffic travel times but the routed location "
                "count exceeded the Azure Maps chunking ceiling \u2014 used "
                "haversine estimate instead. Times don't reflect congestion."
            )
        else:
            result.warnings.append(
                "Requested live-traffic travel times but the Azure Maps call "
                "failed after retries \u2014 used haversine estimate instead. "
                "Times don't reflect congestion."
            )
    result.engine_solve = engine_solve_baseline(result)
    return result, matrix


ROUTE_NUMBER_NOTE_PREFIX = "Route numbers:"


def engine_solve_baseline(result) -> dict:
    """Totals as the engine returned them, the baseline for the miles KPI."""
    return {
        "total_miles": round(float(result.total_miles), 2),
        "total_routes": int(result.total_routes),
        "total_cost_usd": round(float(result.total_cost_usd), 2),
        "manual_edits": 0,
    }


def apply_run_setup_to_result(result, run_setup: dict | None, orders) -> None:
    """Carry the routing-day setup onto a plan: numbers, held lines, notes.

    Every solve path goes through run_routing_scenario, so a re-optimize,
    append or staffing re-plan repeats what was held out of the run.
    """
    if not run_setup:
        return
    result.run_setup = copy.deepcopy(run_setup)
    for note in run_setup.get("notes") or []:
        if note not in result.warnings:
            result.warnings.append(note)
    notes = assign_route_numbers(result.routes, run_setup, orders)
    result.considerations = [
        c for c in result.considerations if not c.startswith(ROUTE_NUMBER_NOTE_PREFIX)
    ] + notes


# Backward-compatible internal name for callers outside the product path. New
# API work should call run_routing_scenario so the authority boundary is clear.
_run_pipeline = run_routing_scenario


async def _run_pipeline_with_relay_matrix(
    orders,
    locations,
    bundle,
    solver_seconds: int,
    *,
    departure_time: str | None = None,
    traffic: str = "off",
    relay_drivers: dict | None = None,
    paired_route_ids=None,
    rejected_orders=None,
    scenario_context: dict | None = None,
    yard_equipment: dict[str, dict[str, int]] | None = None,
    relay_fixed_matrix=None,
    search_effort: str | None = None,
):
    effort = normalize_search_effort(search_effort)
    if (
        effort == "thorough" and relay_drivers is not None
        and profile_for_bundle(bundle).features.relays
    ):
        # A Thorough search rates each start with its relay turns priced (the caller does
        # that after the pipeline), which needs the relay yards' matrix before the starts run.
        if relay_fixed_matrix is None:
            try:
                relay_fixed_matrix = await run_in_threadpool(
                    build_relay_fixed_matrix, locations, strict=settings.require_azure_maps,
                )
            except CostMatrixError as error:
                raise HTTPException(503, f"Routing distance service unavailable: {error}") from error
        result, matrix = await run_in_threadpool(
            run_scenario_with_effort,
            orders, locations, bundle, solver_seconds,
            departure_time=departure_time,
            traffic=traffic,
            relay_drivers=relay_drivers,
            paired_route_ids=paired_route_ids,
            rejected_orders=rejected_orders,
            scenario_context=scenario_context,
            yard_equipment=yard_equipment,
            search_effort=effort,
            finish_relay_matrix=relay_fixed_matrix,
        )
        return result, matrix, relay_fixed_matrix

    pipeline_call = run_in_threadpool(
        run_scenario_with_effort,
        orders,
        locations,
        bundle,
        solver_seconds,
        departure_time=departure_time,
        traffic=traffic,
        relay_drivers=relay_drivers,
        paired_route_ids=paired_route_ids,
        rejected_orders=rejected_orders,
        scenario_context=scenario_context,
        yard_equipment=yard_equipment,
        search_effort=effort,
    )
    if relay_fixed_matrix is not None or not profile_for_bundle(bundle).features.relays:
        # Profiles without relay lanes never price the SLC relay yards.
        result, matrix = await pipeline_call
        return result, matrix, relay_fixed_matrix

    try:
        (result, matrix), fixed_matrix = await asyncio.gather(
            pipeline_call,
            run_in_threadpool(
                build_relay_fixed_matrix,
                locations,
                strict=settings.require_azure_maps,
            ),
        )
    except CostMatrixError as error:
        raise HTTPException(
            503,
            f"Routing distance service unavailable: {error}",
        ) from error
    return result, matrix, fixed_matrix


def _solve_event_data(sess: dict, matrix, effort: str) -> dict:
    """What the plan's event log keeps about a solve: the search, the board's size and where distances came from."""
    return {
        "search_effort": effort,
        "orders": len(sess["orders"]),
        "stores": len({order.location_code for order in sess["orders"]}),
        "distance_source": "azure_maps" if getattr(matrix, "used_azure_maps", False) else "haversine_fallback",
    }


async def _optimize_existing_session(
    session_id: str,
    secs: int,
    *,
    departure_time: Optional[str],
    traffic_mode: str,
    search_effort: Optional[str] = None,
    working_assumptions: Optional[str] = None,
    commodity_groups: Optional[str] = None,
) -> dict:
    """Re-solve a stored session. Shared by the sync and async endpoints."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    # A commodity code nobody has named stops the run here, before any solving or distance lookup.
    name_session_or_refuse(sess, commodity_groups)
    effort = normalize_search_effort(search_effort)
    _remember_run_choices(sess, effort, working_assumptions)
    had_plan = sess.get("result") is not None
    started = time.perf_counter()
    result, matrix, relay_fixed_matrix = await _run_pipeline_with_relay_matrix(
        sess["orders"], sess["locations"], sess["bundle"], secs,
        departure_time=departure_time, traffic=traffic_mode,
        relay_drivers=sess.get("relay_drivers"),
        paired_route_ids=sess.get("paired_route_ids"),
        rejected_orders=sess.get("rejected_orders"),
        scenario_context=sess.get("input_context"),
        yard_equipment=sess.get("yard_equipment"),
        relay_fixed_matrix=sess.get("relay_fixed_matrix"),
        search_effort=effort,
    )
    pipeline_seconds = time.perf_counter() - started
    for warning in sess.get("input_warnings") or []:
        if warning not in result.warnings:
            result.warnings.append(warning)
    relay_started = time.perf_counter()
    if sess.get("relay_drivers") is not None:
        relay_result = await run_in_threadpool(
            build_and_materialize_explicit_relays,
            result,
            sess["locations"],
            sess["bundle"],
            strict=settings.require_azure_maps,
            base_matrix=matrix,
            relay_fixed_matrix=relay_fixed_matrix,
        )
        if relay_result is None:
            sess.pop("relay_result", None)
        else:
            sess["relay_result"] = relay_result
    else:
        sess.pop("relay_result", None)
    relay_seconds = time.perf_counter() - relay_started
    # A finding the router already accepted stays accepted across a re-solve.
    from .acknowledge import apply_acknowledgements
    apply_acknowledgements(result, sess.get("acknowledgements"))
    # Same for an approved over-rating merge, or re-optimizing would silently
    # split the store again and undo the router's decision.
    from .approve_oversize import apply_stored_approvals
    apply_stored_approvals(result, sess)
    sess["result"] = result
    sess["cost_matrix"] = matrix
    sess["relay_fixed_matrix"] = relay_fixed_matrix
    save_result_scenario(
        sess,
        orders=sess["orders"],
        locations=sess["locations"],
        bundle=sess["bundle"],
        rejected_orders=sess.get("rejected_orders"),
        context=sess.get("input_context"),
    )
    plan_events.record(
        session_id, plan_events.RESOLVE if had_plan else plan_events.FIRST_SOLVE,
        f"{'Re-solved the plan' if had_plan else 'First solve of the plan'} ({effort} search)",
        data=_solve_event_data(sess, matrix, effort), sess=sess,
    )
    store.save(session_id, sess)
    persistence.save_optimization_run(
        session_id, kind="optimize", result=result,
        distance_source="azure_maps" if matrix.used_azure_maps else "haversine_fallback",
    )
    return {
        "session_id": session_id,
        "distance_source": "azure_maps" if matrix.used_azure_maps else "haversine_fallback",
        "matrix_usage": _matrix_usage_receipt(matrix, relay_fixed_matrix),
        # Where this request's time went. The pipeline holds the matrix, the base solve, the passes and, in a Thorough
        # search, the wait for the extra starts (result.timings and result.search_report split it further).
        "timings": {
            "pipeline_seconds": round(pipeline_seconds, 2),
            "relay_seconds": round(relay_seconds, 2),
            "total_seconds": round(time.perf_counter() - started, 2),
        },
        "input_context": sess.get("input_context"),
        "result": result.model_dump(),
    }


@router.post("/optimize/async")
async def optimize_async_endpoint(
    session_id: str = Form(...),
    solver_seconds: Optional[int] = Form(None),
    departure_time: Optional[str] = Form(None),
    traffic: Optional[str] = Form(None),
    search_effort: Optional[str] = Form(None),
    working_assumptions: Optional[str] = Form(None),
    commodity_groups: Optional[str] = Form(None),
):
    """Start an optimize in the background and return a job id immediately.

    The SWA front door drops a request at ~45 s. A full replenishment board can
    solve for longer, so the browser polls :func:`optimize_job_endpoint` instead
    of holding one long connection open.

    A board with a commodity code nobody has named is refused here with a 422, before a job exists;
    ``commodity_groups`` names the codes, as ``{"ZZZ": "fresh"}``.
    """
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")

    secs = solver_seconds or settings.solver_seconds
    traffic_mode = (traffic or "off").lower()
    effort = normalize_search_effort(search_effort)
    assumptions_switch = normalize_working_assumptions(working_assumptions)
    if name_session_or_refuse(sess, commodity_groups):
        store.save(session_id, sess)
    job_id = jobs.new_job(session_id)

    async def _run() -> None:
        jobs.touch(job_id, status=jobs.RUNNING, stage="solving")
        try:
            response = await _optimize_existing_session(
                session_id, secs,
                departure_time=departure_time, traffic_mode=traffic_mode,
                search_effort=effort, working_assumptions=assumptions_switch,
            )
        except HTTPException as e:
            jobs.fail(job_id, f"{e.status_code}: {e.detail}")
        except Exception as e:  # noqa: BLE001 - the poller is the only reporter
            log.exception("async optimize job %s failed", job_id)
            jobs.fail(job_id, f"{type(e).__name__}: {e}")
        else:
            jobs.finish(job_id, response)

    # A dedicated thread with its own loop, NOT asyncio.create_task: the job has
    # to outlive the request that started it, and a task on the request's loop
    # does not reliably survive it (notably under TestClient).
    threading.Thread(
        target=lambda: asyncio.run(_run()),
        name=f"optimize-job-{job_id}",
        daemon=True,
    ).start()
    return JSONResponse(
        {"job_id": job_id, "session_id": session_id, "status": jobs.QUEUED},
        status_code=202,
    )


@router.get("/optimize/jobs/{job_id}")
async def optimize_job_endpoint(job_id: str):
    try:
        job = jobs.job_store.get(job_id)
    except KeyError:
        raise HTTPException(404, f"unknown job_id {job_id}")
    return jobs.public_view(job)


@router.post("/optimize")
async def optimize_endpoint(
    orders: Optional[UploadFile] = File(None),
    locations: Optional[UploadFile] = File(None),
    constraints: Optional[UploadFile] = File(None),
    order_board: Optional[list[UploadFile]] = File(None),
    reference: Optional[UploadFile] = File(None),
    store_trailer_restrictions: Optional[UploadFile] = File(None),
    driver_schedule: Optional[UploadFile] = File(None),
    files: Optional[list[UploadFile]] = File(None),
    session_id: Optional[str] = Form(None),
    solver_seconds: Optional[int] = Form(None),
    departure_time: Optional[str] = Form(None),
    traffic: Optional[str] = Form(None),
    search_effort: Optional[str] = Form(None),
    working_assumptions: Optional[str] = Form(None),
    commodity_groups: Optional[str] = Form(None),
    x_run_origin: Annotated[Optional[str], Header(alias=run_origin.HEADER)] = None,
):
    order_board_files = order_board or []
    if isinstance(order_board_files, UploadFile):
        order_board_files = [order_board_files]
    extra_files = files or []
    if isinstance(extra_files, UploadFile):
        extra_files = [extra_files]
    secs = solver_seconds or settings.solver_seconds
    traffic_mode = (traffic or "off").lower()
    effort = normalize_search_effort(search_effort)
    assumptions_switch = normalize_working_assumptions(working_assumptions)

    if session_id:
        return await _optimize_existing_session(
            session_id, secs,
            departure_time=departure_time, traffic_mode=traffic_mode,
            search_effort=effort, working_assumptions=assumptions_switch,
            commodity_groups=commodity_groups,
        )

    # --- File-upload path: detect customer vs legacy schema -----------------
    async def _read(u: UploadFile | None) -> tuple[bytes, str | None]:
        if u is None:
            return b"", None
        return await u.read(), u.filename

    raw_uploads = [
        await _read(orders),
        await _read(locations),
        await _read(constraints),
        await _read(reference),
        await _read(store_trailer_restrictions),
        await _read(driver_schedule),
    ]
    for ob in order_board_files:
        raw_uploads.append(await _read(ob))
    for f in extra_files:
        raw_uploads.append(await _read(f))
    blobs = [(d, n) for d, n in raw_uploads if d]
    if not blobs:
        raise HTTPException(400, "provide either session_id or upload files")
    origin = run_origin.for_upload(x_run_origin, (blob for blob, _ in blobs))

    classified = classify_uploads(blobs)

    if classified.has_customer_pair:
        parsed_orders = []
        seen_ids: set[str] = set()
        for index, blob in enumerate(classified.customer_orders):
            filename = classified.customer_order_names[index]
            for o in parse_customer_orders(blob, filename=filename):
                if o.order_id in seen_ids:
                    continue
                seen_ids.add(o.order_id)
                parsed_orders.append(o)
        parsed_locations, parsed_bundle = parse_customer_reference(classified.customer_reference)  # type: ignore[arg-type]
        addon_summary = apply_addons(
            parsed_locations, parsed_bundle,
            store_restrictions_blob=classified.store_restrictions,
            driver_schedule_blob=classified.driver_schedule,
            store_groups_blob=classified.store_groups,
        )
        parsed_orders, parsed_locations, _aliases, alias_notes = apply_confirmed_aliases(
            parsed_orders, parsed_locations,
        )
        addons_used = []
        if classified.store_restrictions:
            addons_used.append("store_trailer_restrictions")
        if classified.driver_schedule:
            addons_used.append("driver_schedule")
        if classified.store_groups:
            addons_used.append("store_groups")
        n_robs = len(classified.customer_orders)
        source_tag = "upload:customer_xlsx" if n_robs == 1 else f"upload:customer_xlsx_merged_{n_robs}"
        if addons_used:
            source_tag = source_tag + "+" + "+".join(addons_used)
    else:
        legacy_pool = [d for d, _ in classified.legacy_blobs]
        if len(legacy_pool) < 3:
            raise HTTPException(
                400,
                "provide session_id, the customer pair (order_board + reference) "
                "with optional store_trailer_restrictions and driver_schedule, "
                "or all three legacy files (orders+locations+constraints)",
            )
        parsed_orders = parse_orders(legacy_pool[0])
        parsed_locations = parse_locations(BytesIO(legacy_pool[1]))
        parsed_bundle = parse_constraints(BytesIO(legacy_pool[2]))
        addon_summary = {}
        _aliases = {}
        alias_notes = []
        source_tag = "upload"

    # A commodity code nobody has named stops the run before a session exists.
    loc_codes = {location.location_code for location in parsed_locations}
    parsed_orders, named_groups = name_orders_or_refuse(
        parsed_orders, profile_for_bundle(parsed_bundle), commodity_groups,
        planned=[order for order in parsed_orders if order.location_code in loc_codes],
    )
    sid = store.create(parsed_orders, parsed_locations, parsed_bundle)
    sess = store.get(sid)
    sess["origin"] = origin
    _remember_run_choices(sess, effort, assumptions_switch)
    if assumptions_switch is not None:
        parsed_bundle.working_assumptions = assumptions_switch == "on"
    uploaded_schedule_name = next((
        name for blob, name in blobs
        if classified.driver_schedule is not None
        and blob == classified.driver_schedule
        and name
    ), None)
    sess["input_context"] = {
        "driver_schedule_source": (
            "uploaded" if classified.driver_schedule is not None else "none"
        ),
        "driver_schedule_label": uploaded_schedule_name or "No driver schedule",
        "customer_acceptance_ready": classified.driver_schedule is not None,
    }
    upload_scenario = RoutingScenario.from_inputs(
        sess["orders"],
        sess.get("rejected_orders"),
        driver_schedule_source=str(sess["input_context"]["driver_schedule_source"]),
    )
    sess["input_context"].update(upload_scenario.context())
    if classified.has_customer_pair:
        sess["input_context"]["run_setup"] = default_run_setup_context(sess["orders"])
        sess["location_aliases"] = dict(_aliases)
        sess["input_warnings"] = list(alias_notes)
    if named_groups:
        sess[COMMODITY_GROUPS_KEY] = named_groups
        record_commodity_groups(sess)
    store.save(sid, sess)
    persistence.save_session(
        sid, n_orders=len(parsed_orders), n_locations=len(parsed_locations),
        n_constraints=1, source=source_tag,
    )
    persistence.save_purchase_orders(sid, parsed_orders)
    result, matrix, relay_fixed_matrix = await _run_pipeline_with_relay_matrix(
        sess["orders"], parsed_locations, parsed_bundle, secs,
        departure_time=departure_time, traffic=traffic_mode,
        rejected_orders=sess.get("rejected_orders"),
        scenario_context=sess.get("input_context"),
        search_effort=effort,
    )
    if addon_summary.get("store_restrictions_applied"):
        result.considerations.append(
            f"Per-store trailer length restrictions applied to "
            f"{addon_summary['store_restrictions_applied']} store(s)"
        )
    for note in alias_notes:
        if note not in result.warnings:
            result.warnings.append(note)
    if addon_summary.get("daily_profiles_added"):
        n_combo = addon_summary.get("combo_eligible_stores", 0)
        result.considerations.append(
            f"Driver schedule loaded for {addon_summary['daily_profiles_added']} "
            f"day(s); {n_combo} store(s) flagged combo-eligible "
            f"(Fresh+Grocery / Frozen+Grocery)"
        )
    sess = store.get(sid)
    sess["result"] = result
    sess["cost_matrix"] = matrix
    sess["relay_fixed_matrix"] = relay_fixed_matrix
    save_result_scenario(
        sess,
        orders=sess["orders"],
        locations=sess["locations"],
        bundle=sess["bundle"],
        rejected_orders=sess.get("rejected_orders"),
        context=sess.get("input_context"),
    )
    plan_events.record(
        sid, plan_events.FIRST_SOLVE, f"First solve of the plan from uploaded files ({effort} search)",
        data=_solve_event_data(sess, matrix, effort), sess=sess,
    )
    store.save(sid, sess)
    persistence.save_optimization_run(
        sid, kind="optimize", result=result,
        distance_source="azure_maps" if matrix.used_azure_maps else "haversine_fallback",
    )
    return {
        "session_id": sid,
        "distance_source": "azure_maps" if matrix.used_azure_maps else "haversine_fallback",
        "matrix_usage": _matrix_usage_receipt(matrix, relay_fixed_matrix),
        "input_context": sess.get("input_context"),
        "result": result.model_dump(),
    }


@router.post("/optimize-from-samples")
async def optimize_from_samples(
    solver_seconds: Optional[int] = None,
    scenario: Optional[str] = None,
    departure_time: Optional[str] = None,
    traffic: Optional[str] = None,
    x_run_origin: Annotated[Optional[str], Header(alias=run_origin.HEADER)] = None,
):
    """Convenience endpoint that runs against the bundled sample dataset.

    Pass ?scenario=<key> (standard_week | heavy_volume | tight_windows | long_haul_mix | slc_2026_03_02)
    to load that scenario's data. Defaults to standard_week (legacy flat layout).

    Pass ?traffic=live (optionally with departure_time=2026-05-23T06:00:00-06:00)
    to request congestion-aware travel times when the dataset fits the Azure
    Maps sync matrix limit.
    """
    secs = solver_seconds or settings.solver_seconds
    traffic_mode = (traffic or "off").lower()
    base = Path(settings.sample_data_dir).resolve()
    if not base.exists():
        # try repo-relative fallback
        base = Path(__file__).resolve().parents[3] / "sample_data"

    chosen = scenario or "standard_week"
    scenario_dir = base / chosen
    if scenario and not scenario_dir.exists():
        raise HTTPException(404, f"unknown scenario {scenario!r}")

    if scenario_dir.exists():
        orders_path = scenario_dir / "orders.csv"
        locations_path = scenario_dir / "locations.xlsx"
        constraints_path = scenario_dir / "constraints.xlsx"
    else:
        # legacy flat layout fallback
        orders_path = base / "sample_orders.csv"
        locations_path = base / "sample_locations.xlsx"
        constraints_path = base / "sample_constraints.xlsx"

    # Customer 2-file scenario: look for order_board.xlsx + reference.xlsx
    cust_order_board = scenario_dir / "order_board.xlsx"
    cust_reference = scenario_dir / "reference.xlsx"
    if cust_order_board.exists() and cust_reference.exists():
        parsed_orders = parse_customer_orders(
            cust_order_board.read_bytes(), filename=cust_order_board.name,
        )
        parsed_locations, parsed_bundle = parse_customer_reference(
            cust_reference.read_bytes(),
        )
        parsed_orders, parsed_locations, sample_aliases, sample_alias_notes = (
            apply_confirmed_aliases(parsed_orders, parsed_locations)
        )
        customer_sample = True
    else:
        parsed_orders = parse_orders(orders_path)
        parsed_locations = parse_locations(locations_path)
        parsed_bundle = parse_constraints(constraints_path)
        sample_aliases, sample_alias_notes = {}, []
        customer_sample = False
    sid = store.create(parsed_orders, parsed_locations, parsed_bundle)
    sess = store.get(sid)
    sess["origin"] = run_origin.for_samples(x_run_origin)
    sess["input_context"] = {
        "driver_schedule_source": "sample_scenario",
        "driver_schedule_label": chosen,
        "customer_acceptance_ready": False,
    }
    sample_routing_scenario = RoutingScenario.from_inputs(
        sess["orders"],
        sess.get("rejected_orders"),
        driver_schedule_source="sample_scenario",
    )
    sess["input_context"].update(sample_routing_scenario.context())
    if customer_sample:
        sess["input_context"]["run_setup"] = default_run_setup_context(sess["orders"])
        sess["location_aliases"] = dict(sample_aliases)
        sess["input_warnings"] = list(sample_alias_notes)
    store.save(sid, sess)
    persistence.save_session(
        sid, n_orders=len(parsed_orders), n_locations=len(parsed_locations),
        n_constraints=1, source=f"samples:{chosen}",
    )
    persistence.save_purchase_orders(sid, parsed_orders)
    result, matrix, relay_fixed_matrix = await _run_pipeline_with_relay_matrix(
        sess["orders"], parsed_locations, parsed_bundle, secs,
        departure_time=departure_time, traffic=traffic_mode,
        rejected_orders=sess.get("rejected_orders"),
        scenario_context=sess.get("input_context"),
    )
    for note in sample_alias_notes:
        if note not in result.warnings:
            result.warnings.append(note)
    sess = store.get(sid)
    sess["result"] = result
    sess["cost_matrix"] = matrix
    sess["relay_fixed_matrix"] = relay_fixed_matrix
    save_result_scenario(
        sess,
        orders=sess["orders"],
        locations=sess["locations"],
        bundle=sess["bundle"],
        rejected_orders=sess.get("rejected_orders"),
        context=sess.get("input_context"),
    )
    store.save(sid, sess)
    persistence.save_optimization_run(
        sid, kind="optimize", result=result,
        distance_source="azure_maps" if matrix.used_azure_maps else "haversine_fallback",
    )
    return {
        "session_id": sid,
        "scenario": chosen,
        "distance_source": "azure_maps" if matrix.used_azure_maps else "haversine_fallback",
        "matrix_usage": _matrix_usage_receipt(matrix, relay_fixed_matrix),
        "input_context": sess.get("input_context"),
        "result": result.model_dump(),
    }
