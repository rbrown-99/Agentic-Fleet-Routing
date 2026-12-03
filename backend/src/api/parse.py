"""POST /api/parse — accept uploaded files, return parsed payload.

Supports two upload shapes:

  A) Legacy 3-file canonical schema:
        orders=<csv|xlsx>  locations=<xlsx>  constraints=<xlsx>

  B) Customer (Acme) 2-to-5 file schema:
        order_board=<xlsx>  reference=<xlsx>
        [+ store_trailer_restrictions=<xlsx>]
        [+ driver_schedule=<xlsx>]
        [+ store_groups=<xlsx>]
     where order_board is "Routable Order Board.xlsx" and reference is
     "SLC Restrictions & Locations.xlsx". The original add-ons provide
     per-store length caps and daily staffing. Store Groups adds explicit
     relay eligibility and DSD delivery areas. All five are auto-detected
     from sheet content through the generic 'files[]' field.
"""
from __future__ import annotations

import math
import os
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile

from .. import run_origin
from ..models import ConstraintBundle
from ..models.constraint import CostProxy, DailyResourceProfile, DailyResourceSlot
from ..dc_profiles import DEFAULT_PROFILE_ID, DcProfile, build_dc_context, get_profile
from ..commodity_groups import (
    describe as describe_codes,
    stops as stops_on_unknown_code,
    unrecognized_codes,
    unresolved_commodities,
)
from ..location_aliases import apply_confirmed_aliases
from ..parser import (
    parse_constraints,
    parse_customer_orders,
    parse_customer_reference,
    parse_locations,
    parse_orders,
    parse_store_delivery_schedule,
)
from ..parser.best_case_resources import RELAY_LANES, parse_best_case_resources
from ..parser.customer_xlsx import is_overflow_code
from ..parser.dc_boards import foreign_board_message
from ..parser.dc_reference import COMPONENT_LABELS, new_session_bundle
from ..parser.store_groups_parser import parse_store_groups, parse_store_groups_reference
from ..run_setup import (
    COMMODITY_LABELS,
    DAY_LABELS,
    RunSetupRequest,
    apply_run_setup,
    parse_run_setup_fields,
)
from ..solver.cost_matrix import AZURE_MAPS_MAX_LOCATIONS
from ..solver.cost_model import DC_MINUTE_RATE_CARDS, effective_rates
from ..solver.routing_contract import RoutingScenario
from ..solver.store_layovers import apply_layover_stores, layover_notes, parse_layover_stores
from ..solver.store_pairs import apply_profile_store_pairs
from ..billing_schedule import record_billing_schedule, session_billing_schedule_notes
from ..closed_stores import hold_closed_orders, session_closed_store_notes
from ..crossdock_only import (
    HOLD as CROSSDOCK_HOLD,
    hold_crossdock_orders,
    parse_mode as parse_crossdock_mode,
    record_crossdock_only,
    session_crossdock_notes,
)
from ..express_delivery import hold_express_orders, record_express, session_express_notes
from ..state import store
from ..truck_limits import (
    CONTEXT_KEY as TRUCK_LIMITS_KEY,
    TruckLimits,
    apply_truck_limits,
    limits_context,
    parse_truck_limits,
    session_truck_limits_notes,
)
from ..uploads import ClassifiedUploads, apply_addons, classify_uploads

router = APIRouter(prefix="/api", tags=["parse"])


def _location_identity_warnings(sess: dict) -> list[str]:
    active = {str(order.location_code) for order in sess.get("orders") or []}
    by_identity: dict[tuple[str, str], list] = {}
    for location in sess.get("locations") or []:
        name_key = " ".join((location.location_name or "").casefold().split())
        address_key = " ".join((location.address or "").casefold().split())
        if name_key and address_key:
            by_identity.setdefault((name_key, address_key), []).append(location)
    warnings: list[str] = []
    for matches in by_identity.values():
        if len(matches) < 2:
            continue
        for location in matches:
            if location.location_code not in active:
                continue
            nearby = []
            for other in matches:
                if other.location_code == location.location_code:
                    continue
                # About 2 miles at SLC/Idaho latitudes. This catches duplicate
                # facility codes without flagging same-brand stores statewide.
                lat_miles = (location.latitude - other.latitude) * 69.0
                lon_miles = (
                    (location.longitude - other.longitude)
                    * 69.0
                    * math.cos(math.radians(location.latitude))
                )
                if math.hypot(lat_miles, lon_miles) <= 2.0:
                    nearby.append(other.location_code)
            if nearby:
                warnings.append(
                    f"Destination identity review: active code {location.location_code} "
                    f"shares name and coordinates with {', '.join(sorted(nearby))} "
                    f"({location.location_name}). Confirm both destination codes and "
                    "service type before customer acceptance."
                )
    return warnings


def _unrecognized_commodity_warnings(sess: dict, known_codes=frozenset(), *, stops: bool = False) -> list[str]:
    """Name commodity codes that matched no rule: planned as refrigerated by default, or held for a router to name."""
    found = unrecognized_codes(sess.get("orders") or [], known_codes)
    overflow = [item for item in found if is_overflow_code(item["code"])]
    other = [item for item in found if not is_overflow_code(item["code"])]
    warnings: list[str] = []
    if overflow and stops:
        warnings.append(
            "Overflow without a commodity: "
            + describe_codes(overflow)
            + ". OVF is product cubed onto another route after missing its own, and "
            "can be any commodity. The run will not start until a router "
            "names its group, or the board codes it OVF FSH, OVF FRO or OVF GRO."
        )
    elif overflow:
        warnings.append(
            "Overflow without a commodity defaulted to refrigerated 34-38F: "
            + describe_codes(overflow)
            + ". OVF is product cubed onto another route after missing its own, and "
            "can be any commodity. Code it OVF FSH, "
            "OVF FRO or OVF GRO so the optimizer knows its temperature."
        )
    if other and stops:
        warnings.append(
            "Unrecognized commodity code(s): "
            + describe_codes(other)
            + ". The run will not start until a router names the group of each (Fresh, Frozen or Grocery), "
            "as Acme SLC answered in fleet operating policy."
        )
    elif other:
        warnings.append(
            "Unrecognized commodity code(s) defaulted to refrigerated 34-38F: "
            + describe_codes(other)
            + ". A code that matches no rule takes the safety-first cold-chain default "
            "and retains that order-level temperature under the selected mixing policy. Confirm the required "
            "temperature and service type before customer acceptance."
        )
    return warnings


def _mixed_delivery_date_warnings(sess: dict) -> list[str]:
    """Flag a session holding freight for more than one delivery day.

    The order group encodes the delivery date (GRO0814, FRE0815), but the
    solver never reads it, so a session spanning two days will co-load them
    onto one trailer with nothing to say so.
    """
    totals: dict[str, dict[str, float]] = {}
    for order in sess.get("orders") or []:
        due = getattr(order, "required_delivery_date", None)
        if due is None:
            continue
        entry = totals.setdefault(str(due), {"lines": 0.0, "cube": 0.0})
        entry["lines"] += 1
        entry["cube"] += float(order.cube)
    if len(totals) < 2:
        return []
    parts = [
        f"{day} ({int(v['lines'])} line{'s' if v['lines'] != 1 else ''}, "
        f"{v['cube']:,.0f} cube)"
        for day, v in sorted(totals.items())
    ]
    return [
        "This session holds freight for more than one delivery day: "
        + "; ".join(parts)
        + ". Delivery date is not a routing constraint, so a route may carry "
        "both days at once and would not be dispatchable. Route one delivery "
        "day at a time unless you intend a multi-day plan."
    ]


# These mirror the three CostProxy rows the customer reference workbook ships
# with by default ($4/mi · $30/stop · $150/route). Plus the post-solve
# driver-hours cap which validate_routes reads via bundle.cost("max_driver_hours").
_BASELINE_COST_KEYS: dict[str, str] = {
    "per_mile": "USD/mile",
    "per_stop": "USD/stop",
    "fixed":    "USD/route",
    "max_driver_hours": "hours",
    "drive_per_minute": "USD/minute",
    "non_drive_per_minute": "USD/minute",
    "fixed_per_trip": "USD/trip",
}


def _apply_cost_overrides(
    bundle: ConstraintBundle,
    overrides: dict[str, float],
) -> list[str]:
    """Splice baseline overrides into `bundle.cost_proxies` in place.

    Replaces any existing CostProxy whose `cost_type` matches; appends new
    rows for keys the bundle doesn't already carry. Returns a list of
    human-readable strings describing which keys were overridden (for
    surfacing in the parse-response warnings).
    """
    if not overrides:
        return []
    notes: list[str] = []
    new_proxies = [c for c in bundle.cost_proxies if c.cost_type not in overrides]
    for key, val in overrides.items():
        unit = _BASELINE_COST_KEYS.get(key, "")
        new_proxies.append(CostProxy(cost_type=key, value=float(val), unit=unit))
        if key == "per_mile":
            notes.append(f"cost/mile=${val:g}")
        elif key == "per_stop":
            notes.append(f"cost/stop=${val:g}")
        elif key == "fixed":
            notes.append(f"fixed/route=${val:g}")
        elif key == "max_driver_hours":
            notes.append(f"max driver hours={val:g}h")
        else:
            notes.append(f"{key}={val:g}")
    bundle.cost_proxies = new_proxies
    return notes

# Built-in SLC operating defaults. The customer workbooks ship unchanged under
# `sample_data/slc_2026_03_02/`. Sending `use_default_reference=true` applies
# both the reference and Store Trailer Restrictions unless the caller uploads
# an explicit replacement restrictions workbook.
DEFAULT_REFERENCE_RELPATH = "slc_2026_03_02/reference.xlsx"
DEFAULT_REFERENCE_LABEL = "SLC Restrictions & Locations (2026-03-02)"
DEFAULT_STORE_RESTRICTIONS_RELPATH = (
    "slc_2026_03_02/store_trailer_restrictions.xlsx"
)
DEFAULT_STORE_RESTRICTIONS_LABEL = "SLC Store Trailer Restrictions (2026-06-05)"
DEFAULT_DRIVER_SCHEDULE_RELPATH = "driver_schedules/normal.xlsx"
DEFAULT_DRIVER_SCHEDULE_LABEL = "Best-case SLC Planning Schedule"
DEFAULT_BEST_CASE_RESOURCES_RELPATH = "driver_resources/slc-best-case-2026-09-30.json"
_BEST_CASE_DAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")


def _resolve_default_asset_path(relative_path: str) -> Path | None:
    """Best-effort lookup for a shipped default workbook.
    Mirrors the resolution done by api/samples.py (`SAMPLE_DATA_DIR` env →
    repo-relative sample_data → /sample_data container fallback)."""
    from ..config import settings  # local import to avoid cycle at startup
    candidates: list[Path] = []
    cand = Path(settings.sample_data_dir)
    if cand.is_absolute():
        candidates.append(cand / relative_path)
    else:
        candidates.append(
            (Path(__file__).resolve().parents[2] / settings.sample_data_dir
             / relative_path).resolve()
        )
    candidates.append(Path("/sample_data") / relative_path)
    for p in candidates:
        if p.exists():
            return p
    return None


def _resolve_default_reference_path() -> Path | None:
    return _resolve_default_asset_path(DEFAULT_REFERENCE_RELPATH)


def _resolve_default_store_restrictions_path() -> Path | None:
    return _resolve_default_asset_path(DEFAULT_STORE_RESTRICTIONS_RELPATH)


def _resolve_default_driver_schedule_path() -> Path | None:
    return _resolve_default_asset_path(DEFAULT_DRIVER_SCHEDULE_RELPATH)


def _resolve_default_store_groups_path() -> Path | None:
    configured = os.environ.get("STORE_GROUPS_PATH")
    if configured:
        path = Path(configured)
        if not path.is_file():
            raise HTTPException(500, "Configured STORE_GROUPS_PATH is not a readable file")
        return path
    return _resolve_default_asset_path("store_groups/slc-store-groups-2026-09-25.json")


def _apply_best_case_driver_schedule(sess: dict, addon_summary: dict) -> None:
    """Replace the bundled workbook's limits with transparent best-case inputs.

    This runs only when the built-in schedule was selected. An uploaded Driver
    Schedule remains authoritative and never passes through this overlay.
    """
    locations_by_code = {
        location.location_code: location for location in sess["locations"]
    }
    eligible_codes = sorted({
        location.location_code
        for location in sess["locations"]
        if location.location_type == "STORE"
    } | {
        order.location_code
        for order in sess["orders"]
        if (
            (location := locations_by_code.get(order.location_code)) is not None
            and location.location_type != "DC"
        )
    })
    eligible_set = set(eligible_codes)
    for location in sess["locations"]:
        location.combo_eligible = location.location_code in eligible_set

    route_cap = max(1, len(sess["orders"]))
    profile_values = {
        "max_doubles_fresh": route_cap,
        "max_singles_fresh": route_cap,
        "max_doubles_frozen": route_cap,
        "max_singles_frozen": route_cap,
        "max_doubles_grocery": route_cap,
        "max_singles_grocery": route_cap,
    }
    sess["bundle"].daily_profiles = [
        DailyResourceProfile(
            day_of_week=day,
            slots=[
                DailyResourceSlot(
                    load_type="Best-case capacity",
                    doubles=route_cap,
                    singles=route_cap,
                    temp_group=temp_group,
                )
                for temp_group in ("FRESH", "FROZEN", "GROCERY")
            ],
            combo_eligible_stores=eligible_codes,
            **profile_values,
        )
        for day in _BEST_CASE_DAYS
    ]
    addon_summary["daily_profiles_added"] = len(_BEST_CASE_DAYS)
    addon_summary["combo_eligible_stores"] = len(eligible_codes)


def _apply_best_case_driver_counts(sess: dict) -> dict:
    """Start relay turns and direct-doubles drivers from Acme's best case.

    Acme 2026-09-25 sent driver resources by delivery day and
    commodity if all drivers were available, revised in fleet operating policy with one tab
    per routing day (Sunday Routing holds Monday's deliveries). Once the run's
    delivery day and commodity are known, those counts replace the simulated
    availability; the dispatcher can still change them in Daily staffing. A count
    Acme explained after the workbook arrived (the Elko driver on Thursday
    Grocery, 2026-11-10) is already in the packaged file and is named in
    the run's context and warning.
    """
    run_setup = sess.get("run_setup_context") or {}
    day = run_setup.get("delivery_day")
    commodity = run_setup.get("route_commodity")
    path = _resolve_default_asset_path(DEFAULT_BEST_CASE_RESOURCES_RELPATH)
    if path is None:
        raise HTTPException(500, "The best-case driver resources are missing on the server.")
    try:
        resources = parse_best_case_resources(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "The best-case driver resources are unreadable or invalid") from exc
    context: dict = {
        "applied": False,
        "resource_version": resources.resource_version,
        "source_file": resources.source_file,
        "source_sha256": resources.source_sha256,
        "received_on": resources.received_on.isoformat(),
        "delivery_day": day,
        "commodity": commodity,
    }
    block = resources.block(day, commodity)
    if block is None:
        context["reason"] = (
            "Pick the delivery day and commodity in Plan setup to start from Acme's "
            "best-case driver counts."
            if not day or not commodity else
            f"Acme's best-case workbook has no {DAY_LABELS[day]} "
            f"{COMMODITY_LABELS[commodity]} counts."
        )
        return context
    bundle = sess["bundle"]
    areas = list(getattr(bundle, "direct_doubles_groups", None) or {})
    relay_turns = {lane: int(block.relay_turns.get(lane, 0)) for lane in RELAY_LANES}
    direct = {area: int(block.direct_doubles_drivers.get(area, 0)) for area in areas}
    sess["relay_drivers"] = relay_turns
    if areas:
        bundle.direct_doubles_drivers = direct
        bundle.direct_doubles_capacity_assumed = False
    context.update({
        "applied": True,
        "label": f"{DAY_LABELS[day]} {COMMODITY_LABELS[commodity]}",
        "sheet": resources.days[day].sheet,
        "block_title": block.block_title,
        "relay_turns": relay_turns,
        "direct_doubles_drivers": direct,
        "unmapped_drivers": dict(block.unmapped_drivers),
        "areas_not_in_store_groups": sorted(set(block.direct_doubles_drivers) - set(areas)),
        "notes": list(block.notes),
        "adjustments": [item.reason for item in resources.adjustments_for(day, commodity)],
    })
    return context


def _best_case_counts_warning(context: dict) -> str:
    """Say which best-case counts the run starts from, or why none apply."""
    if not context.get("applied"):
        return (
            f"Using built-in default driver schedule ({DEFAULT_DRIVER_SCHEDULE_LABEL}); "
            "all known stores are combo-eligible and relay turns and direct-doubles "
            "drivers are simulated and non-binding. " + context["reason"]
            + " Or upload a current Driver Schedule."
        )

    def listed(counts: dict[str, int]) -> str:
        return ", ".join(f"{name} {count}" for name, count in counts.items() if count) or "none"

    source = f"from the {context['sheet']} tab, " if context.get("sheet") else ""
    text = (
        f"Best-case staffing uses Acme's driver resources for {context['label']} "
        f"({source}all drivers available, received {context['received_on']}): relay turns "
        f"{listed(context['relay_turns'])}; direct-doubles drivers "
        f"{listed(context['direct_doubles_drivers'])}."
    )
    unmapped = context.get("unmapped_drivers") or {}
    if unmapped:
        text += f" {listed(unmapped)} driver(s) have no doubles area and are not modeled"
        text += (
            ": Local drivers deliver the local stores close to the DC, and those stores plan without a driver limit."
            if "Local" in unmapped else "."
        )
    adjustments = context.get("adjustments") or []
    if adjustments:
        text += " " + " ".join(adjustments)
    text += (
        " All known stores stay combo-eligible and wave capacity is not limited. "
        "Enter the day's actual drivers in Daily staffing when they differ."
    )
    return text


async def _read_upload(u: UploadFile | None) -> tuple[bytes, str | None]:
    if u is None:
        return b"", None
    data = await u.read()
    return data, u.filename


def _parse_into_session(
    uploads: ClassifiedUploads,
    profile: DcProfile | None = None,
    run_setup_request: RunSetupRequest | None = None,
) -> tuple[str, dict]:
    """Build the session and return (session_id, addon_summary)."""
    if uploads.has_customer_pair:
        all_orders = []
        seen_ids: set[str] = set()
        for index, blob in enumerate(uploads.customer_orders):
            filename = uploads.customer_order_names[index]
            for o in parse_customer_orders(blob, filename=filename):
                if o.order_id in seen_ids:
                    continue
                seen_ids.add(o.order_id)
                all_orders.append(o)
        foreign = foreign_board_message(all_orders, profile) if profile is not None else None
        if foreign:
            raise ValueError(foreign)
        locations, bundle = parse_customer_reference(uploads.customer_reference)  # type: ignore[arg-type]
        addon_summary = apply_addons(
            locations, bundle,
            store_restrictions_blob=uploads.store_restrictions,
            driver_schedule_blob=uploads.driver_schedule,
            store_groups_blob=uploads.store_groups,
            store_groups_policy=uploads.store_groups_policy,
        )
        # Canonical codes first, so the schedule and the session see one code.
        all_orders, locations, aliases, alias_notes = apply_confirmed_aliases(
            all_orders, locations, profile.id if profile is not None else DEFAULT_PROFILE_ID,
        )
        outcome = apply_run_setup(all_orders, run_setup_request) if run_setup_request else None
        sid = store.create(outcome.kept if outcome else all_orders, locations, bundle)
        sess = store.get(sid)
        sess["location_aliases"] = aliases
        sess["alias_notes"] = alias_notes
        if outcome is not None:
            sess["held_orders"] = [order for order, _reason in outcome.held]
            sess["held_reasons"] = {order.order_id: reason for order, reason in outcome.held}
            sess["run_setup_request"] = run_setup_request.to_session()
            sess["run_setup_context"] = outcome.context
        store.save(sid, sess)
        return sid, addon_summary

    # Legacy 3-file path. The two add-on workbooks aren't supported here —
    # they live entirely in the customer XLSX world.
    legacy = {n: d for d, n in uploads.legacy_blobs if n}
    # Fallback: positional (orders / locations / constraints)
    pool = [d for d, _ in uploads.legacy_blobs]
    have_orders = next((d for d, n in uploads.legacy_blobs if n and "order" in n.lower()), None)
    have_locations = next((d for d, n in uploads.legacy_blobs if n and "location" in n.lower()), None)
    have_constraints = next((d for d, n in uploads.legacy_blobs if n and "constraint" in n.lower()), None)
    if not (have_orders and have_locations and have_constraints):
        # Positional fallback
        if len(pool) >= 3:
            have_orders, have_locations, have_constraints = pool[0], pool[1], pool[2]
    if have_orders and have_locations and have_constraints:
        orders = parse_orders(have_orders)
        locations = parse_locations(BytesIO(have_locations))
        bundle = parse_constraints(BytesIO(have_constraints))
        return store.create(orders, locations, bundle), {}

    detected = [k for k, v in uploads.summary().items() if v]
    raise HTTPException(
        400,
        "Provide either (orders + locations + constraints) in the legacy schema, "
        "or the customer pair (Routable Order Board + Restrictions & Locations) "
        "with optional Store Trailer Restrictions and Driver Schedule add-ons. "
        f"Detected: {detected or 'no usable files'}",
    )


def _parse_dc_profile_session(
    profile: DcProfile,
    uploads_raw: list[tuple[bytes, str | None]],
    *,
    use_default_reference: bool,
    commodity_mixing_policy: str,
    cost_model: str,
    cost_center: str,
    cost_overrides: dict[str, float | None],
    origin: str = run_origin.TEAM,
    layover_stores: tuple[str, ...] | None = None,
    crossdock_only: str = CROSSDOCK_HOLD,
    truck_limits: TruckLimits | None = None,
) -> dict:
    """Parse one routing session for a profile such as Denver (DC 05)."""
    from .. import dc_sessions

    try:
        uploads = dc_sessions.split_uploads(uploads_raw)
        if not uploads.boards:
            raise dc_sessions.DcSessionError(
                f"Upload at least one {profile.label} Routable Order Board."
            )
        package = dc_sessions.resolve_package(
            profile, uploads.components, use_default=use_default_reference,
        )
        standing_equipment = package.equipment
        package = apply_truck_limits(package, truck_limits)
        orders = dc_sessions.unique_orders(dc_sessions.parse_boards(profile, uploads.boards))
        session_plan = dc_sessions.plan(profile, orders, package, crossdock_only=crossdock_only)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc

    bundle = new_session_bundle(
        package,
        session_plan.inputs,
        profile_id=profile.id,
        cost_center=cost_center,
        cost_model=cost_model,
    )
    apply_layover_stores(bundle, profile, layover_stores)
    apply_profile_store_pairs(bundle, profile)
    sid = store.create(session_plan.analysis.orders, session_plan.inputs.locations, bundle)
    sess = store.get(sid)
    sess["origin"] = origin
    sess["dc_reference_package"] = package
    # Board lines for stores the DC does not deliver are held out, with the reason.
    hold_closed_orders(sess, session_plan.closed_orders)
    # So are GR50 cross-dock lines at a store with no other Grocery freight, unless the run plans them.
    hold_crossdock_orders(sess, session_plan.crossdock_orders)
    # And Friday/Saturday Mix2 Acme Express lines held for Monday delivery.
    hold_express_orders(sess, session_plan.express_orders)

    uploaded = sorted(uploads.components)
    uploaded_labels = ", ".join(COMPONENT_LABELS[name] for name in uploaded)
    if not uploaded:
        reference_label = f"{profile.default_reference_label} ({package.version})"
    elif use_default_reference:
        reference_label = f"{profile.default_reference_label} with uploaded {uploaded_labels}"
    else:
        reference_label = f"Uploaded {uploaded_labels}"
    sess["input_context"] = dc_sessions.input_context(
        profile, session_plan, bundle, reference_label=reference_label,
    )
    # What the run did with the cross-dock-only lines, kept so a re-plan or an append says it again.
    record_crossdock_only(sess, session_plan.crossdock_only)
    record_express(sess, session_plan.express_hold)
    # And what the Billing Master Schedule expects of each Grocery and Frozen board that day.
    record_billing_schedule(sess, session_plan.billing_schedule)
    scenario = RoutingScenario.from_inputs(
        sess["orders"],
        sess.get("rejected_orders"),
        driver_schedule_source=str(sess["input_context"]["driver_schedule_source"]),
        held_orders=sess.get("held_orders"),
    )
    sess["input_context"].update(scenario.context())
    # What the plan was planned with, kept beside the other inputs.
    sess["input_context"]["layover_stores"] = {
        "stores": list(bundle.layover_stores),
        "source": bundle.layover_stores_source,
    }
    # The trailer's cube and weight this run planned to, kept for a re-plan or an append.
    limits_record = limits_context(profile, standing_equipment, truck_limits)
    if limits_record is not None:
        sess["input_context"][TRUCK_LIMITS_KEY] = limits_record

    overrides = {k: float(v) for k, v in cost_overrides.items() if v is not None and v >= 0}
    override_notes = _apply_cost_overrides(bundle, overrides) if overrides else []
    try:
        card = effective_rates(bundle).minute_card
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if card is not None:
        sess["input_context"]["cost_rate_card"] = {
            "name": card.name,
            "drive_per_minute": card.drive_per_minute,
            "non_drive_per_minute": card.non_drive_per_minute,
            "fixed_per_trip": card.fixed_per_trip,
            "source": profile.rate_card_source,
        }

    session = session_plan.inputs.session
    warnings: list[str] = [
        f"{profile.label} {session.label} session: {len(uploads.boards)} board file(s) "
        f"({', '.join(session.boards)}), dispatch {session.dispatch_date} ({session.weekday}), "
        f"delivery {session.delivery_date}. Departures {session.dispatch_window[0]}"
        f"-{session.dispatch_window[1]}.",
        f"Using {reference_label}.",
        *session_plan.inputs.notes,
    ]
    if commodity_mixing_policy != "open":
        warnings.append(
            f"{profile.label} uses open co-mingling; the SLC combo-eligible list does not apply."
        )
    if uploads.informational:
        warnings.append(
            f"Not used for routing (order calendar, informational): {', '.join(uploads.informational)}. "
            "The board check reads the Billing Master Schedule of September 23 that ships with the Copilot."
        )
    if uploads.ignored:
        warnings.append(
            f"Ignored workbook(s) that are not {profile.label} boards or reference data: "
            f"{', '.join(uploads.ignored)}."
        )
    layover_applied, layover_attention = layover_notes(
        bundle, profile, {item.code for item in package.stores},
    )
    input_warnings = [
        *session_truck_limits_notes(sess),
        *session_closed_store_notes(sess, profile),
        *session_crossdock_notes(sess),
        *session_express_notes(sess),
        *session_billing_schedule_notes(sess),
        *_location_identity_warnings(sess),
        *_unrecognized_commodity_warnings(
            sess, frozenset(profile.commodity_overrides), stops=stops_on_unknown_code(profile),
        ),
        *_mixed_delivery_date_warnings(sess),
        *layover_applied,
        *layover_attention,
    ]
    warnings.extend(input_warnings)
    sess["input_warnings"] = input_warnings
    if override_notes:
        warnings.append("Baseline overrides applied: " + ", ".join(override_notes) + ".")
    dropped = sess.get("dropped_destinations") or []
    if dropped:
        warnings.append(
            f"{len(sess.get('rejected_orders') or [])} order line(s) across {len(dropped)} "
            "destination(s) skipped: destination not in the "
            f"{profile.label} store list or delivery schedule: {', '.join(dropped[:5])}"
            + (f" (+{len(dropped) - 5} more)" if len(dropped) > 5 else "")
        )
    store.save(sid, sess)

    needed_codes = {order.location_code for order in sess["orders"]} | {package.dc.location_code}
    return {
        "session_id": sid,
        "orders_count": len(sess["orders"]),
        "locations_count": len(sess["locations"]),
        "trailer_types": [t.trailer_config for t in bundle.trailer_types],
        "temperature_groups": sorted({o.temperature_group for o in sess["orders"]}),
        "commodity_groups": sorted({o.commodity_group for o in sess["orders"]}),
        "unresolved_commodities": unresolved_commodities(sess["orders"], profile),
        "format": "customer_xlsx",
        "warnings": warnings,
        "dropped_destinations": dropped,
        "temp_segregation": {"mode": "open", "compat_count": 0, "groups": []},
        "addons": {
            "store_restrictions": 0,
            "store_restriction_misses": [],
            "daily_profiles": 0,
            "combo_eligible_stores": 0,
            "available_trailer_sizes_ft": [53],
            "allowed_lcv_combos": [],
            "store_groups": 0,
            "store_groups_unlisted": [],
            "direct_doubles_areas": [],
        },
        "matrix_preflight": {
            "matrix_locations": len(needed_codes),
            "azure_maps_cap": AZURE_MAPS_MAX_LOCATIONS,
            "exceeds_cap": len(needed_codes) > AZURE_MAPS_MAX_LOCATIONS,
            "matrix_cells": len(needed_codes) ** 2,
        },
        "used_default_reference": use_default_reference,
        "used_default_store_groups": False,
        "default_reference_label": reference_label,
        "used_default_store_restrictions": False,
        "default_store_restrictions_label": None,
        "used_default_driver_schedule": False,
        "default_driver_schedule_label": None,
        "input_context": sess["input_context"],
        "dc_context": sess["input_context"]["dc_context"],
    }


@router.post("/parse")
async def parse_endpoint(
    orders: Optional[UploadFile] = File(None),
    locations: Optional[UploadFile] = File(None),
    constraints: Optional[UploadFile] = File(None),
    order_board: Optional[list[UploadFile]] = File(None),
    reference: Optional[UploadFile] = File(None),
    store_trailer_restrictions: Optional[UploadFile] = File(None),
    driver_schedule: Optional[UploadFile] = File(None),
    store_groups: Optional[UploadFile] = File(None),
    delivery_schedule: Optional[UploadFile] = File(None),
    files: Optional[list[UploadFile]] = File(None),
    use_default_reference: bool = Form(False),
    use_default_driver_schedule: bool = Form(False),
    commodity_mixing_policy: Literal["open", "bulkhead"] = Form("open"),
    cost_model: Literal["legacy", "per_minute"] = Form("per_minute"),
    cost_center: Optional[str] = Form(None),
    dc_profile: str = Form(DEFAULT_PROFILE_ID),
    # SLC routing-day setup. All optional; blank or
    # "auto" takes the commodity and delivery day from the board.
    run_commodity: Optional[str] = Form(None),
    delivery_day: Optional[str] = Form(None),
    schedule_mode: Optional[str] = Form(None),
    include_stores: Optional[str] = Form(None),
    # Operating policy: a second session for the same commodity
    # and day continues the route numbers where the first left off.
    first_route_number: Optional[str] = Form(None),
    # Operating policy: stores that always lay over. Absent
    # takes the DC's standing list, a list replaces it for this run, and an empty
    # value leaves the run without any.
    layover_stores: Optional[str] = Form(None),
    # Denver: GR50 cross-dock lines at a store with no other Grocery freight are held out of the plan
    # ("hold", the default) or planned as stops of their own ("plan").
    crossdock_only_stores: Optional[str] = Form(None),
    # Denver: plan a 53' to this cube or weight for this run instead of the reference's (1,850 cube, 44,000 lb).
    # Acme confirmed 1,850 cube, the figure the reference plans to; a plan above it says how many routes pass it.
    truck_cube: Optional[float] = Form(None),
    truck_weight_lbs: Optional[float] = Form(None),
    drive_per_minute: Optional[float] = Form(None, ge=0),
    non_drive_per_minute: Optional[float] = Form(None, ge=0),
    fixed_per_trip: Optional[float] = Form(None, ge=0),
    # Optional baseline overrides — each value, when present, replaces the
    # matching CostProxy in the parsed bundle before the session is stored,
    # so subsequent /api/optimize calls actually solve against the new rates.
    cost_per_mile: Optional[float] = Form(None),
    cost_per_stop: Optional[float] = Form(None),
    fixed_cost_per_route: Optional[float] = Form(None),
    max_driver_hours: Optional[float] = Form(None),
    x_run_origin: Annotated[Optional[str], Header(alias=run_origin.HEADER)] = None,
):
    try:
        profile = get_profile(dc_profile)
    except KeyError:
        raise HTTPException(422, f"Unknown distribution center profile: {dc_profile}") from None
    cost_center = cost_center or profile.cost_center
    if cost_center not in DC_MINUTE_RATE_CARDS:
        raise HTTPException(422, "Unknown cost center")
    if any(value is not None and not math.isfinite(value) for value in (
        drive_per_minute, non_drive_per_minute, fixed_per_trip,
    )):
        raise HTTPException(422, "Cost rates must be finite non-negative numbers")
    try:
        layover_request = parse_layover_stores(layover_stores)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if profile.store_layover_rule is None:
        if layover_request:
            raise HTTPException(
                422, f"{profile.label} has no stores that always lay over, so a list cannot be set for it."
            )
        layover_request = None
    try:
        crossdock_mode = parse_crossdock_mode(crossdock_only_stores)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if profile.crossdock_only_rule is None and (crossdock_only_stores or "").strip():
        raise HTTPException(
            422, f"{profile.label} has no cross-dock-only stores rule, so a choice cannot be set for it."
        )
    try:
        truck_limits = parse_truck_limits(profile, truck_cube, truck_weight_lbs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    order_board_files = order_board or []
    if isinstance(order_board_files, UploadFile):  # single-file fallback
        order_board_files = [order_board_files]
    extra_files = files or []
    if isinstance(extra_files, UploadFile):
        extra_files = [extra_files]
    uploads_raw = [
        await _read_upload(orders),
        await _read_upload(locations),
        await _read_upload(constraints),
        await _read_upload(reference),
        await _read_upload(store_trailer_restrictions),
        await _read_upload(driver_schedule),
        await _read_upload(store_groups),
        await _read_upload(delivery_schedule),
    ]
    for ob in order_board_files:
        uploads_raw.append(await _read_upload(ob))
    for f in extra_files:
        uploads_raw.append(await _read_upload(f))
    origin = run_origin.for_upload(x_run_origin, (blob for blob, _ in uploads_raw))

    if profile.features.routing_sessions:
        return _parse_dc_profile_session(
            profile,
            uploads_raw,
            use_default_reference=use_default_reference,
            commodity_mixing_policy=commodity_mixing_policy,
            cost_model=cost_model,
            cost_center=cost_center,
            origin=origin,
            layover_stores=layover_request,
            crossdock_only=crossdock_mode,
            truck_limits=truck_limits,
            cost_overrides={
                "max_driver_hours": max_driver_hours,
                "drive_per_minute": drive_per_minute,
                "non_drive_per_minute": non_drive_per_minute,
                "fixed_per_trip": fixed_per_trip,
                "per_mile": cost_per_mile,
                "per_stop": cost_per_stop,
                "fixed": fixed_cost_per_route,
            },
        )

    # Classify every user upload before considering defaults. Generic files[]
    # is a supported auto-detection path, so an explicit schedule/reference/
    # restrictions workbook there must be just as authoritative as one sent in
    # the dedicated multipart field.
    try:
        user_uploads = classify_uploads(uploads_raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if store_groups is not None and user_uploads.store_groups is None:
        raise HTTPException(422, "The Store Groups upload does not contain the required category headings")
    if delivery_schedule is not None and user_uploads.delivery_schedule is None:
        raise HTTPException(
            422,
            "The Store Delivery Days upload needs Fresh, Frozen or Grocery sheets with "
            "a store number column and Sun-Sat day columns",
        )
    try:
        run_setup_request = parse_run_setup_fields(
            commodity=run_commodity,
            delivery_day=delivery_day,
            schedule_mode=schedule_mode,
            include_stores=include_stores,
            first_route_number=first_route_number,
        )
        if user_uploads.delivery_schedule is not None:
            run_setup_request = replace(
                run_setup_request,
                schedule=parse_store_delivery_schedule(user_uploads.delivery_schedule),
                schedule_label=user_uploads.delivery_schedule_name or "Store Delivery Days",
            )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # Default-reference injection: pull the shipped SLC reference and store
    # trailer restrictions into the upload list when the caller asks for the
    # approved defaults. An explicit upload always wins.
    used_default_reference = False
    used_default_store_restrictions = False
    used_default_driver_schedule = False
    used_default_store_groups = False
    default_store_groups_policy = None
    grouping_warnings: list[str] = []
    if use_default_reference and user_uploads.store_groups is None:
        groups_path = _resolve_default_store_groups_path()
        if groups_path is None:
            raise HTTPException(
                500, "The approved default Store Groups resource is missing on the server.",
            )
        try:
            groups_blob = groups_path.read_bytes()
            if groups_path.suffix.lower() == ".json":
                default_store_groups_policy = parse_store_groups_reference(groups_blob)
            else:
                default_store_groups_policy = parse_store_groups(groups_blob)
        except (OSError, ValueError) as exc:
            raise HTTPException(500, "The default Store Groups resource is unreadable or invalid") from exc
        used_default_store_groups = True
    if use_default_reference and user_uploads.customer_reference is None:
        default_path = _resolve_default_reference_path()
        if default_path is None:
            raise HTTPException(
                500,
                "use_default_reference=true but the built-in reference workbook "
                "is not present on the server.",
            )
        uploads_raw.append((default_path.read_bytes(), DEFAULT_REFERENCE_LABEL))
        used_default_reference = True
        if user_uploads.store_restrictions is None:
            restrictions_path = _resolve_default_store_restrictions_path()
            if restrictions_path is None:
                raise HTTPException(
                    500,
                    "use_default_reference=true but the built-in Store Trailer "
                    "Restrictions workbook is not present on the server.",
                )
            uploads_raw.append((
                restrictions_path.read_bytes(),
                DEFAULT_STORE_RESTRICTIONS_LABEL,
            ))
            used_default_store_restrictions = True
    if use_default_driver_schedule and user_uploads.driver_schedule is None:
        default_path = _resolve_default_driver_schedule_path()
        if default_path is None:
            raise HTTPException(
                500,
                "use_default_driver_schedule=true but the built-in schedule "
                "workbook is not present on the server.",
            )
        uploads_raw.append((default_path.read_bytes(), DEFAULT_DRIVER_SCHEDULE_LABEL))
        used_default_driver_schedule = True
    try:
        classified = classify_uploads(uploads_raw)
        classified.store_groups_policy = default_store_groups_policy
        sid, addon_summary = _parse_into_session(classified, profile, run_setup_request)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sess = store.get(sid)
    sess["origin"] = origin
    sess["bundle"].commodity_mixing_policy = commodity_mixing_policy
    sess["bundle"].cost_model = cost_model
    sess["bundle"].cost_center = cost_center
    best_case_counts: dict | None = None
    if used_default_driver_schedule:
        _apply_best_case_driver_schedule(sess, addon_summary)
        sess["bundle"].direct_doubles_enabled = bool(sess["bundle"].direct_doubles_groups)
        sess["bundle"].direct_doubles_capacity_assumed = True
        best_case_counts = _apply_best_case_driver_counts(sess)
        sess["staffing_defaults"] = best_case_counts
    if used_default_store_groups:
        version_label = sess["bundle"].store_groups_policy_version or "configured workbook"
        sess["bundle"].store_groups_source = f"Customer reference Store Groups ({version_label})"
        grouping_warnings.append(
            "Customer Store Groups reference applied; eligibility is not staffed relay coverage. "
            "Direct doubles require area-qualified availability. Source SHA-256: "
            + str(sess["bundle"].store_groups_sha256)
        )
    elif classified.store_groups is not None:
        grouping_warnings.append(
            "Uploaded Store Groups policy applied without changing the source workbook. "
            "Eligibility does not supply relay turns or direct-doubles drivers. Source SHA-256: "
            + str(sess["bundle"].store_groups_sha256)
        )
    relay_override_sources = addon_summary.get("store_groups_relay_override_sources", {})
    provisional_relay_codes = addon_summary.get(
        "store_groups_provisional_relay_codes", sorted(relay_override_sources),
    )
    for code, source in relay_override_sources.items():
        if code in provisional_relay_codes:
            grouping_warnings.append(
                f"Provisional Store Groups relay override for {code}: {source} "
                "Customer confirmation is required before releasing a relay using this exception."
            )
        else:
            grouping_warnings.append(
                f"Customer-confirmed Store Groups relay addition for {code}: {source}"
            )
    relay_only_sources = addon_summary.get("store_groups_relay_only_sources", {})
    if relay_only_sources:
        grouping_warnings.append(
            "Relay-only stores " + ", ".join(sorted(relay_only_sources))
            + " ride relay loads only; a load "
            "carrying one takes a relay turn first."
        )
    unlisted = sorted(
        {order.location_code for order in sess["orders"]}
        & set(addon_summary.get("store_groups_unlisted", []))
    )
    if unlisted:
        grouping_warnings.append(
            "Store Groups confirmation required for unlisted destinations: "
            + ", ".join(unlisted)
            + ". They remain direct from SLC, not inferred into a relay or doubles area."
        )
    uploaded_schedule_name = next((
        name for blob, name in uploads_raw
        if classified.driver_schedule is not None
        and blob == classified.driver_schedule
        and name
    ), None)
    sess["input_context"] = {
        "dc_profile": profile.id,
        "commodity_mixing_policy": commodity_mixing_policy,
        "store_groups_source": sess["bundle"].store_groups_source,
        "store_groups_sha256": sess["bundle"].store_groups_sha256,
        "store_groups_policy_version": sess["bundle"].store_groups_policy_version,
        "store_groups_source_date": sess["bundle"].store_groups_source_date,
        "store_groups_relay_override_sources": relay_override_sources,
        "store_groups_provisional_relay_codes": list(provisional_relay_codes),
        "store_groups_relay_only_codes": sorted(relay_only_sources),
        "combo_eligible_list_applied": commodity_mixing_policy == "bulkhead",
        "cost_model": cost_model,
        "cost_center": cost_center,
        "driver_schedule_source": (
            "best_case_default" if used_default_driver_schedule
            else "uploaded" if classified.driver_schedule is not None
            else "none"
        ),
        "driver_schedule_label": (
            DEFAULT_DRIVER_SCHEDULE_LABEL if used_default_driver_schedule
            else uploaded_schedule_name or "No driver schedule"
        ),
        "customer_acceptance_ready": (
            classified.driver_schedule is not None
            and not used_default_driver_schedule
        ),
    }
    if best_case_counts is not None:
        sess["input_context"]["best_case_resources"] = best_case_counts
    if sess.get("run_setup_context") is not None:
        sess["input_context"]["run_setup"] = sess["run_setup_context"]
    scenario = RoutingScenario.from_inputs(
        sess["orders"],
        sess.get("rejected_orders"),
        driver_schedule_source=str(sess["input_context"]["driver_schedule_source"]),
        held_orders=sess.get("held_orders"),
    )
    sess["input_context"].update(scenario.context())
    sess["input_context"]["dc_context"] = build_dc_context(
        profile,
        reference_sources=[{
            "label": DEFAULT_REFERENCE_LABEL if used_default_reference else "Uploaded Restrictions & Locations",
            "sha256": None,
        }],
    ).model_dump(mode="json")

    # Apply the optional baseline overrides directly to the bundle now living
    # in the session, so /api/optimize?session_id=... downstream solves with
    # them instead of the parsed-from-workbook defaults.
    raw_overrides: dict[str, float | None] = {
        "per_mile": cost_per_mile,
        "per_stop": cost_per_stop,
        "fixed": fixed_cost_per_route,
        "max_driver_hours": max_driver_hours,
        "drive_per_minute": drive_per_minute,
        "non_drive_per_minute": non_drive_per_minute,
        "fixed_per_trip": fixed_per_trip,
    }
    cost_overrides: dict[str, float] = {
        k: float(v) for k, v in raw_overrides.items() if v is not None and v >= 0
    }
    override_notes = _apply_cost_overrides(sess["bundle"], cost_overrides) if cost_overrides else []
    try:
        card = effective_rates(sess["bundle"]).minute_card
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if card is not None:
        sess["input_context"]["cost_rate_card"] = {
            "name": card.name,
            "drive_per_minute": card.drive_per_minute,
            "non_drive_per_minute": card.non_drive_per_minute,
            "fixed_per_trip": card.fixed_per_trip,
            "source": profile.rate_card_source,
        }
    store.save(sid, sess)

    dropped = sess.get("dropped_destinations") or []
    warnings: list[str] = list(grouping_warnings)
    alias_notes = list(sess.get("alias_notes") or [])
    warnings.extend(alias_notes)
    run_setup_notes = list((sess["input_context"].get("run_setup") or {}).get("notes") or [])
    warnings.extend(run_setup_notes)
    identity_warnings = _location_identity_warnings(sess)
    warnings.extend(identity_warnings)
    commodity_warnings = _unrecognized_commodity_warnings(sess, stops=stops_on_unknown_code(profile))
    warnings.extend(commodity_warnings)
    from ..solver.commodity_rules import non_super_combo_fresh_freezer_notes
    fresh_freezer_warnings = non_super_combo_fresh_freezer_notes(sess["orders"], profile)
    warnings.extend(fresh_freezer_warnings)
    delivery_day_warnings = _mixed_delivery_date_warnings(sess)
    warnings.extend(delivery_day_warnings)
    # Run-setup notes are not stored here: every solve repeats them from the
    # input context's run_setup block.
    sess["input_warnings"] = (
        alias_notes + identity_warnings + commodity_warnings + fresh_freezer_warnings
        + delivery_day_warnings + grouping_warnings
    )
    store.save(sid, sess)
    if override_notes:
        warnings.append("Baseline overrides applied: " + ", ".join(override_notes) + ".")
    if dropped:
        line_count = len(sess.get("rejected_orders") or [])
        destination_count = len(dropped)
        sample = ", ".join(dropped[:5])
        more = (
            f" (+{destination_count - 5} more)"
            if destination_count > 5 else ""
        )
        warnings.append(
            f"{line_count} order line{'s' if line_count != 1 else ''} across "
            f"{destination_count} destination{'s' if destination_count != 1 else ''} "
            f"skipped: destination not in location table: {sample}{more}"
        )
    if len(classified.customer_orders) > 1:
        warnings.append(
            f"Merged {len(classified.customer_orders)} Routable Order Board files into one session."
        )
    if used_default_reference:
        warnings.append(
            f"Using built-in default reference workbook ({DEFAULT_REFERENCE_LABEL})."
        )
    if used_default_store_restrictions:
        warnings.append(
            "Using built-in default store trailer restrictions "
            f"({DEFAULT_STORE_RESTRICTIONS_LABEL})."
        )
    if used_default_driver_schedule and best_case_counts is not None:
        warnings.append(_best_case_counts_warning(best_case_counts))
    if addon_summary.get("store_restrictions_applied"):
        n_applied = addon_summary["store_restrictions_applied"]
        misses = addon_summary.get("store_restriction_misses") or []
        warnings.append(
            f"Applied per-store trailer-length restrictions to {n_applied} store(s)"
            + (f"; {len(misses)} restriction row(s) had no matching location: {', '.join(misses[:5])}"
               + (f" (+{len(misses)-5} more)" if len(misses) > 5 else "")
               if misses else "")
            + "."
        )
    if addon_summary.get("daily_profiles_added"):
        n_days = addon_summary["daily_profiles_added"]
        n_combo = addon_summary.get("combo_eligible_stores", 0)
        warnings.append(
            f"Loaded driver schedule for {n_days} day(s); retained "
            f"{n_combo} combo-eligible store(s). "
            + ("The list is not applied in open co-mingling mode."
               if commodity_mixing_policy == "open"
               else "The list governs Fresh+Grocery / Frozen+Grocery combinations.")
        )
    bundle = sess["bundle"]
    temp_compat = bundle.temp_compat_groups
    # Matrix preflight — does this run fit under the Azure Maps live-traffic
    # ceiling? Matrix size = (unique order destinations + 1 DC). We mirror
    # the same pruning that solver/cost_matrix uses so the count we report
    # is what Azure Maps will actually see.
    needed_codes = {o.location_code for o in sess["orders"]}
    needed_codes.update(
        l.location_code for l in sess["locations"] if l.location_type == "DC"
    )
    matrix_locations = len(needed_codes)
    azure_cap = AZURE_MAPS_MAX_LOCATIONS
    return {
        "session_id": sid,
        "orders_count": len(sess["orders"]),
        "locations_count": len(sess["locations"]),
        "trailer_types": [t.trailer_config for t in bundle.trailer_types],
        "temperature_groups": sorted({o.temperature_group for o in sess["orders"]}),
        "commodity_groups": sorted({o.commodity_group for o in sess["orders"]}),
        "unresolved_commodities": unresolved_commodities(sess["orders"], profile),
        "format": "customer_xlsx" if classified.has_customer_pair else "legacy_3file",
        "warnings": warnings,
        "dropped_destinations": dropped,
        "temp_segregation": {
            "mode": commodity_mixing_policy,
            "compat_count": len(temp_compat),
            "groups": [g.model_dump() for g in temp_compat],
        },
        "addons": {
            "store_restrictions": addon_summary.get("store_restrictions_applied", 0),
            "store_restriction_misses": addon_summary.get("store_restriction_misses", []),
            "daily_profiles": addon_summary.get("daily_profiles_added", 0),
            "combo_eligible_stores": addon_summary.get("combo_eligible_stores", 0),
            "available_trailer_sizes_ft": addon_summary.get("available_trailer_sizes_ft", []),
            "allowed_lcv_combos": addon_summary.get("allowed_lcv_combos", []),
            "store_groups": addon_summary.get("store_groups_applied", 0),
            "store_groups_unlisted": unlisted,
            "direct_doubles_areas": addon_summary.get("direct_doubles_areas", []),
        },
        "matrix_preflight": {
            "matrix_locations": matrix_locations,
            "azure_maps_cap": azure_cap,
            "exceeds_cap": matrix_locations > azure_cap,
            "matrix_cells": matrix_locations * matrix_locations,
        },
        "used_default_reference": used_default_reference,
        "used_default_store_groups": used_default_store_groups,
        "default_reference_label": DEFAULT_REFERENCE_LABEL,
        "used_default_store_restrictions": used_default_store_restrictions,
        "default_store_restrictions_label": DEFAULT_STORE_RESTRICTIONS_LABEL,
        "used_default_driver_schedule": used_default_driver_schedule,
        "default_driver_schedule_label": DEFAULT_DRIVER_SCHEDULE_LABEL,
        "run_setup": sess["input_context"].get("run_setup"),
        "held_orders_count": len(sess.get("held_orders") or []),
        "input_context": sess["input_context"],
        "dc_context": sess["input_context"]["dc_context"],
    }
