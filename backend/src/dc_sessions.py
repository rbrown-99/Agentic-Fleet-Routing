"""Sessions for DC profiles planned one routing session at a time (Denver).

/api/parse and /api/append-orders both use this module so they apply the same
board normalization, session detection, reference windows and provenance.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .billing_schedule import check_boards
from .closed_stores import closed_store_note, split_closed_orders
from .crossdock_only import HOLD, split_crossdock_only, summarize
from .express_delivery import cross_session_repeat_notes, express_note, split_weekend_express, summarize_express
from .dc_profiles import DcProfile, build_dc_context
from .models import ConstraintBundle, DcContext, Order
from .parser.customer_xlsx import is_customer_orders_workbook, parse_customer_orders
from .parser.dc_boards import (
    DcBoardAnalysis,
    DcBoardError,
    foreign_board_message,
    normalize_board_orders,
    plan_session,
)
from .parser.dc_reference import (
    COMPONENT_LABELS,
    DcReferencePackage,
    SessionInputs,
    build_session_inputs,
    load_reference_package,
    reference_sources,
    replace_components,
    sniff_component,
)


class DcSessionError(ValueError):
    """Inputs that cannot form a session for the selected DC (HTTP 422)."""


@dataclass
class DcUploads:
    components: dict[str, tuple[bytes, str | None]] = field(default_factory=dict)
    boards: list[tuple[bytes, str | None]] = field(default_factory=list)
    informational: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)


@dataclass
class DcSessionPlan:
    analysis: DcBoardAnalysis
    inputs: SessionInputs
    package: DcReferencePackage
    # Lines for stores the DC does not deliver, left out of the plan.
    closed_orders: list[Order] = field(default_factory=list)
    # GR50 cross-dock lines at stores with no other Grocery freight, held out of the plan unless the run plans them
    #, and what the run did with them, kept with the session.
    crossdock_orders: list[Order] = field(default_factory=list)
    crossdock_only: dict | None = None
    # Friday/Saturday Mix2 Acme Express lines held out for Monday delivery.
    express_orders: list[Order] = field(default_factory=list)
    express_hold: dict | None = None
    # Informational DEN-R6 notes when boards carry next-day PON comments or duplicate CIG lines.
    repeat_notes: list[str] = field(default_factory=list)
    # What the Billing Master Schedule expects of each Grocery and Frozen board that day, and the scheduled stores with
    # no line, kept with the session so the plan's notes can say it again.
    billing_schedule: dict | None = None


def split_uploads(uploads: list[tuple[bytes, str | None]]) -> DcUploads:
    out = DcUploads()
    for blob, name in uploads:
        if not blob:
            continue
        kind = sniff_component(blob)
        if kind in COMPONENT_LABELS:
            if kind in out.components:
                raise DcSessionError(f"Upload only one {COMPONENT_LABELS[kind]} workbook per run.")
            out.components[kind] = (blob, name)
        elif kind == "order_calendar":
            out.informational.append(name or "order calendar")
        elif is_customer_orders_workbook(blob):
            out.boards.append((blob, name))
        else:
            out.ignored.append(name or "unnamed workbook")
    return out


def default_package(profile: DcProfile) -> DcReferencePackage:
    from .api.parse import _resolve_default_asset_path

    if not profile.reference_package:
        raise DcSessionError(f"{profile.label} has no packaged reference data.")
    path = _resolve_default_asset_path(profile.reference_package)
    if path is None:
        raise RuntimeError(f"The {profile.label} reference package is missing on the server.")
    return load_reference_package(path)


def resolve_package(
    profile: DcProfile,
    components: dict[str, tuple[bytes, str | None]],
    *,
    use_default: bool,
) -> DcReferencePackage:
    """The shipped package with any uploaded components swapped in.

    The depot and equipment always come from the profile package. Without
    defaults the store list and delivery schedule must be uploaded, and the
    dispatch sequence is used only when uploaded.
    """
    if not use_default:
        missing = [name for name in ("store_list", "delivery_schedule") if name not in components]
        if missing:
            raise DcSessionError(
                "Without the default reference, upload the "
                + " and ".join(COMPONENT_LABELS[name] for name in missing)
                + f" for {profile.label}."
            )
    package = default_package(profile)
    if not use_default and "dispatch_sequence" not in components:
        package = package.model_copy(update={
            "dispatch_sequence": {},
            "sources": [s for s in package.sources if s.component != "dispatch_sequence"],
        })
    try:
        return replace_components(package, components)
    except ValueError as exc:
        raise DcSessionError(f"Could not read the uploaded reference workbook: {exc}") from exc


def parse_boards(profile: DcProfile, boards: list[tuple[bytes, str | None]]) -> list[Order]:
    orders: list[Order] = []
    for blob, name in boards:
        parsed = parse_customer_orders(blob, filename=name)
        foreign = foreign_board_message(parsed, profile)
        if foreign:
            raise DcSessionError(foreign)
        try:
            orders.extend(normalize_board_orders(profile, parsed, name))
        except DcBoardError as exc:
            raise DcSessionError(str(exc)) from exc
    return orders


def unique_orders(orders: list[Order], existing_ids: set[str] | None = None) -> list[Order]:
    """Drop exact re-uploads; board-scoped IDs keep different boards distinct."""
    seen = set(existing_ids or ())
    kept: list[Order] = []
    for order in orders:
        if order.order_id in seen:
            continue
        seen.add(order.order_id)
        kept.append(order)
    return kept


def plan(
    profile: DcProfile, orders: list[Order], package: DcReferencePackage, *, crossdock_only: str = HOLD,
    held_orders: list[Order] | None = None,
) -> DcSessionPlan:
    """Detect the session and build its inputs. ``held_orders`` are lines an earlier step of the same session already
    set aside (stores the DC does not deliver), which still count as a store's line for the schedule check."""
    try:
        analysis = plan_session(profile, orders)
    except DcBoardError as exc:
        raise DcSessionError(str(exc)) from exc
    # What the Billing Master Schedule expects of each board that day, read before any line is set aside.
    schedule_check = check_boards(
        profile, [*analysis.orders, *(held_orders or [])], analysis.dispatch_date, analysis.session,
    )
    # Lines for stores the DC does not deliver are skipped once the delivery date is known, because a store
    # may close on a date. The rest of the session is built from the lines that are left.
    kept, closed = split_closed_orders(profile, analysis.orders)
    if closed:
        if not kept:
            raise DcSessionError(
                f"Every order line on these boards is for a store {profile.label} does not deliver "
                f"({closed_store_note(profile, closed)})"
            )
        analysis.orders = kept
    # Cross-dock lines at a store with no other Grocery freight are held out unless the run plans them.
    kept, held, only = split_crossdock_only(profile, analysis.orders, crossdock_only)
    if held:
        if not kept:
            raise DcSessionError(
                "Every order line on these boards is GR50 cross-dock freight for a store with no other Grocery "
                "freight, which a run holds out of the plan. Choose to plan them in Plan setup to route them."
            )
        analysis.orders = kept
    # Friday/Saturday Mix2 Acme Express orders deliver Monday.
    kept, dm_held = split_weekend_express(profile, analysis.orders, analysis.delivery_date)
    dm_summary = summarize_express(profile, dm_held)
    if dm_held:
        if not kept:
            raise DcSessionError(
                f"Every order line on these boards is a weekend Mix Acme Express order held for Monday delivery "
                f"({express_note(dm_summary)})"
            )
        analysis.orders = kept
    repeat_notes = cross_session_repeat_notes(profile, analysis.orders, analysis.dispatch_date)
    inputs = build_session_inputs(package, analysis)
    if repeat_notes:
        inputs.notes.extend(repeat_notes)
    return DcSessionPlan(
        analysis=analysis, inputs=inputs, package=package, closed_orders=closed,
        crossdock_orders=held, crossdock_only=summarize(profile, only, crossdock_only),
        express_orders=dm_held, express_hold=dm_summary, repeat_notes=repeat_notes,
        billing_schedule=schedule_check,
    )


def context_for(profile: DcProfile, session_plan: DcSessionPlan, bundle: ConstraintBundle) -> DcContext:
    return build_dc_context(
        profile,
        routing_session=session_plan.inputs.session,
        reference_sources=reference_sources(session_plan.package),
        dry_trailer_limit=getattr(bundle, "dry_trailer_limit", None),
        multi_temp_trailer_limit=getattr(bundle, "multi_temp_trailer_limit", None),
    )


def input_context(
    profile: DcProfile,
    session_plan: DcSessionPlan,
    bundle: ConstraintBundle,
    *,
    reference_label: str,
) -> dict:
    context = context_for(profile, session_plan, bundle)
    return {
        "dc_profile": profile.id,
        "dc_context": context.model_dump(mode="json"),
        "routing_session": session_plan.inputs.session.model_dump(mode="json"),
        "reference_label": reference_label,
        "commodity_mixing_policy": "open",
        "store_groups_source": None,
        "combo_eligible_list_applied": False,
        "cost_model": bundle.cost_model,
        "cost_center": bundle.cost_center,
        "driver_schedule_source": "dc_dispatch_sequence",
        "driver_schedule_label": f"{profile.dc_code} dispatch sequence (reference only)",
        "customer_acceptance_ready": False,
    }
