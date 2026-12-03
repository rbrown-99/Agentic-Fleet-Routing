"""Normalized input and final-plan invariants for every routing scenario."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Literal, Sequence

from ..models import ConstraintBundle, Exception_, OptimizationResult, Order


OrderSelection = Literal["all_lines", "routed_only"]

NON_ACKNOWLEDGEABLE_CODES = frozenset({
    "RELAY_POLICY_REPLAN_REQUIRED",
    "DISTANCE_EVIDENCE_REPLAN_REQUIRED",
    "DIRECT_DOUBLES_DRIVER_UNAVAILABLE",
    "DIRECT_DOUBLES_SIMULATED",
    "DIRECT_DOUBLES_REPLAN_REQUIRED",
    "STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED",
    "RELAY_ONLY_STORE_NOT_RELAYED",
    "DIST_MAIL_WITH_FROZEN",
    "MIXED_DELIVERY_DATES",
    "PLAN_FREIGHT_RECONCILIATION_FAILED",
    "PLAN_REFERENCE_INTEGRITY_FAILED",
    "UNROUTABLE_INPUT_DESTINATION",
    "UNROUTED_FREIGHT",
})

# Plan-level notes derived from the final routes; rebuilt, never accepted.
PLAN_NOTE_CODES = frozenset({"STORE_SPLIT_ACROSS_ROUTES"})

_CAPACITY_SPLIT_REASONS = {
    "weight_over_one_trailer": "more weight than one trailer is rated for",
    "cube_over_one_trailer": "more cube than one trailer holds",
    "over_store_trailer_limit": "more than the largest trailer the store can receive",
}


def _route_label(route_id: str) -> str:
    head = route_id.split("-", 1)[0]
    return head if head[:1] == "R" and head[1:].isdigit() else route_id


def _joined(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def store_split_findings(result: OptimizationResult) -> list[Exception_]:
    """Name each store whose freight is over one trailer and rides on several.

    Denver 2026-10-01: three stores on the complete 9/22 Mix board each carry
    more than one 53' is rated for. The split itself is in ``result.splits``;
    this puts it in front of the dispatcher, from the routes as they now stand.
    """
    findings: list[Exception_] = []
    for split in result.splits:
        why = _CAPACITY_SPLIT_REASONS.get(split.reason)
        if split.reason in ("fewer_loads", "one_corridor"):
            findings.extend(_fewer_loads_finding(result, split))
            continue
        if split.reason == "fills_routes":
            findings.extend(_fills_routes_finding(result, split))
            continue
        if split.reason == "manual_split":
            findings.extend(_manual_split_finding(result, split))
            continue
        if why is None:
            continue
        carrying = [
            (route, stop)
            for route in result.routes
            if route.temperature_group == split.temperature_group
            for stop in route.stops
            if stop.location_code == split.location_code
        ]
        route_ids = sorted({route.route_id for route, _ in carrying})
        if len(route_ids) < 2:
            continue
        weight = sum(stop.weight_delivered_lbs for _, stop in carrying)
        cube = sum(stop.cube_delivered for _, stop in carrying)
        name = (
            f" ({split.location_name})"
            if split.location_name and split.location_name != split.location_code else ""
        )
        findings.append(Exception_(
            severity="INFO",
            code="STORE_SPLIT_ACROSS_ROUTES",
            location_code=split.location_code,
            message=(
                f"Store {split.location_code}{name} rides on {len(route_ids)} routes, "
                f"{_joined([_route_label(rid) for rid in route_ids])}: its "
                f"{weight:,.0f} lb and {cube:,.0f} cube is {why}. Each route carries "
                "an even share of every order line; assign the pallets to each "
                "truck when loading."
            ),
        ))
    return findings


def _fewer_loads_finding(result: OptimizationResult, split) -> list[Exception_]:
    """Operating policy: a store split between routes to drop a load."""
    detail = _split_detail(result, split)
    if detail is None:
        return []
    name, pieces, how, routes_word = detail
    return [Exception_(
        severity="INFO",
        code="STORE_SPLIT_ACROSS_ROUTES",
        location_code=split.location_code,
        message=(
            f"Store {split.location_code}{name} rides on {routes_word} routes so the plan runs one "
            f"load fewer: {pieces}. {how} Acme splits a store between routes when "
            "that cuts a load."
        ),
    )]


def _fills_routes_finding(result: OptimizationResult, split) -> list[Exception_]:
    """Operating policy: a store split between routes to fill them."""
    detail = _split_detail(result, split)
    if detail is None:
        return []
    name, pieces, how, routes_word = detail
    return [Exception_(
        severity="INFO",
        code="STORE_SPLIT_ACROSS_ROUTES",
        location_code=split.location_code,
        message=(
            f"Store {split.location_code}{name} rides on {routes_word} routes so the trucks in its "
            f"area leave fuller: {pieces}. {how} Acme Denver said any store near a "
            "far route may be split to fill it, with each piece more than 70 cube "
            "(2026-11-06). Assign the pallets to each truck when loading."
        ),
    )]


def _manual_split_finding(result: OptimizationResult, split) -> list[Exception_]:
    """A store split across routes by a router's manual edit."""
    detail = _split_detail(result, split)
    if detail is None:
        return []
    name, pieces, how, routes_word = detail
    return [Exception_(
        severity="INFO",
        code="STORE_SPLIT_ACROSS_ROUTES",
        location_code=split.location_code,
        message=(
            f"Store {split.location_code}{name} rides on {routes_word} routes after a manual "
            f"router split: {pieces}. {how} Confirm pallet assignment with the warehouse "
            "before dispatch."
        ),
    )]


def _split_detail(result: OptimizationResult, split) -> tuple[str, str, str, str] | None:
    """The store's name, where its pieces ride, how they were cut and how many routes carry it, or None when it is on one route."""
    carrying = [
        (route, stop)
        for route in result.routes
        if route.temperature_group == split.temperature_group
        for stop in route.stops
        if stop.location_code == split.location_code
    ]
    routes_carrying = len({route.route_id for route, _ in carrying})
    if routes_carrying < 2:
        return None
    pieces = _joined([
        f"{stop.cube_delivered:,.0f} cube on {route.route_number or _route_label(route.route_id)}"
        for route, stop in carrying
    ])
    partial = sorted({
        line.order_id
        for _, stop in carrying for line in stop.orders
        if sum(other.order_id == line.order_id for _, s in carrying for other in s.orders) > 1
    })
    how = (
        f"Order line {_joined(partial)} is split by cases."
        if partial else "Whole commodity orders ride on each route."
    )
    name = (
        f" ({split.location_name})"
        if split.location_name and split.location_name != split.location_code else ""
    )
    return name, pieces, how, {2: "two", 3: "three", 4: "four", 5: "five"}.get(routes_carrying, str(routes_carrying))


def distance_evidence_findings(session: dict) -> list[Exception_]:
    from .cost_matrix import CostMatrix, matrix_requires_refresh

    matrix = session.get("cost_matrix")
    result = session.get("result")
    if not isinstance(matrix, CostMatrix) or result is None or not matrix_requires_refresh(matrix):
        return []
    return [
        Exception_(
            severity="VIOLATION", code="DISTANCE_EVIDENCE_REPLAN_REQUIRED",
            route_id=route.route_id,
            message=(
                f"{route.route_id} was calculated with superseded chunked distance "
                "evidence. Re-upload and optimize a new session to refresh mileage, "
                "travel times and costs before release; historical reports are not repaired."
            ),
        )
        for route in result.routes
    ]


@dataclass(frozen=True)
class RoutingScenario:
    """The explicit planning interpretation applied to normalized orders."""

    orders: tuple[Order, ...]
    rejected_orders: tuple[Order, ...] = ()
    order_selection: OrderSelection = "all_lines"
    driver_schedule_source: str = "none"
    enforce_freight_reconciliation: bool = True
    # Lines the run setup kept off this run (other commodity, other delivery
    # day, or not due on the store schedule). Counted, never routed.
    held_orders: tuple[Order, ...] = ()

    @classmethod
    def from_inputs(
        cls,
        orders: Sequence[Order],
        rejected_orders: Sequence[Order] | None = None,
        *,
        order_selection: OrderSelection = "all_lines",
        driver_schedule_source: str = "none",
        enforce_freight_reconciliation: bool = True,
        held_orders: Sequence[Order] | None = None,
    ) -> "RoutingScenario":
        return cls(
            orders=tuple(orders),
            rejected_orders=tuple(rejected_orders or ()),
            order_selection=order_selection,
            driver_schedule_source=driver_schedule_source,
            enforce_freight_reconciliation=enforce_freight_reconciliation,
            held_orders=tuple(held_orders or ()),
        )

    @property
    def selected_orders(self) -> tuple[Order, ...]:
        if self.order_selection == "routed_only":
            return tuple(order for order in self.orders if order.routed)
        return self.orders

    @property
    def selected_rejected_orders(self) -> tuple[Order, ...]:
        if self.order_selection == "routed_only":
            return tuple(order for order in self.rejected_orders if order.routed)
        return self.rejected_orders

    @property
    def delivery_dates(self) -> tuple[str, ...]:
        return tuple(sorted({str(order.required_delivery_date) for order in self.selected_orders}))

    def context(self) -> dict[str, object]:
        return {
            "order_selection": self.order_selection,
            "planning_scope": (
                "single_delivery_day" if len(self.delivery_dates) <= 1
                else "mixed_delivery_days"
            ),
            "delivery_dates": list(self.delivery_dates),
            "input_order_lines": (
                len(self.orders) + len(self.rejected_orders) + len(self.held_orders)
            ),
            "selected_order_lines": len(self.selected_orders),
            "routed_true_lines": sum(order.routed for order in self.orders),
            "routed_false_lines": sum(not order.routed for order in self.orders),
            "rejected_order_lines": len(self.rejected_orders),
            "held_order_lines": len(self.held_orders),
            "driver_schedule_source": self.driver_schedule_source,
        }


def _close(actual: float, expected: float) -> bool:
    return abs(actual - expected) <= max(0.05, abs(expected) * 1e-5)


def validate_scenario_result(
    scenario: RoutingScenario,
    result: OptimizationResult,
    *,
    bundle: ConstraintBundle | None = None,
) -> list[Exception_]:
    """Return plan-level findings for invariants shared by every entry point."""
    findings: list[Exception_] = [
        *result.relay_policy_findings(), *store_group_override_findings(result, bundle),
        *store_split_findings(result),
    ]
    existing_codes = {finding.code for finding in result.exceptions}

    selected_rejected = scenario.selected_rejected_orders
    if selected_rejected and "UNROUTABLE_INPUT_DESTINATION" not in existing_codes:
        destinations = sorted({order.location_code for order in selected_rejected})
        weight = sum(float(order.weight_lbs) for order in selected_rejected)
        cube = sum(float(order.cube) for order in selected_rejected)
        findings.append(Exception_(
            severity="VIOLATION",
            code="UNROUTABLE_INPUT_DESTINATION",
            location_code=destinations[0],
            message=(
                f"{len(selected_rejected)} input order line(s) across "
                f"{len(destinations)} destination(s) were excluded because the "
                f"destination is not in the active location table: "
                f"{', '.join(destinations[:5])}"
                + (f" (+{len(destinations) - 5} more)" if len(destinations) > 5 else "")
                + f". Rejected freight totals {weight:,.0f} lb / {cube:,.0f} cube. "
                "Add or correct the destination before release; the routed plan "
                "does not cover the complete input."
            ),
        ))

    if len(scenario.delivery_dates) > 1 and "MIXED_DELIVERY_DATES" not in existing_codes:
        findings.append(Exception_(
            severity="VIOLATION",
            code="MIXED_DELIVERY_DATES",
            message=(
                "The selected routing scenario contains more than one delivery "
                f"day ({', '.join(scenario.delivery_dates)}). Route one delivery "
                "day at a time; delivery date is not a search dimension in this POC."
            ),
        ))

    if scenario.enforce_freight_reconciliation:
        expected_orders = scenario.selected_orders
        expected_ids = {order.order_id for order in expected_orders}
        actual_ids = {
            order.order_id
            for route in result.routes
            for stop in route.stops
            for order in stop.orders
        }
        expected_weight = sum(float(order.weight_lbs) for order in expected_orders)
        expected_cube = sum(float(order.cube) for order in expected_orders)
        actual_weight = sum(float(route.total_weight_lbs) for route in result.routes)
        actual_cube = sum(float(route.total_cube) for route in result.routes)
        if (
            expected_ids != actual_ids
            or not _close(actual_weight, expected_weight)
            or not _close(actual_cube, expected_cube)
        ) and "UNROUTED_FREIGHT" not in existing_codes:
            missing = sorted(expected_ids - actual_ids)[:5]
            extra = sorted(actual_ids - expected_ids)[:5]
            findings.append(Exception_(
                severity="VIOLATION",
                code="PLAN_FREIGHT_RECONCILIATION_FAILED",
                message=(
                    "Final plan does not reconcile to the selected routing scenario: "
                    f"missing order IDs={missing}, extra order IDs={extra}, "
                    f"weight {actual_weight:,.1f}/{expected_weight:,.1f} lb, "
                    f"cube {actual_cube:,.1f}/{expected_cube:,.1f}. Do not release."
                ),
            ))

    routes_by_id = {route.route_id: route for route in result.routes}
    broken_partners: list[str] = []
    for route in result.routes:
        partner_id = route.linehaul_partner_route_id
        if not partner_id:
            continue
        partner = routes_by_id.get(partner_id)
        if partner is None or partner.linehaul_partner_route_id != route.route_id:
            broken_partners.append(route.route_id)
    if broken_partners:
        findings.append(Exception_(
            severity="VIOLATION",
            code="PLAN_REFERENCE_INTEGRITY_FAILED",
            route_id=broken_partners[0],
            message=(
                "Final plan contains missing or non-reciprocal yard-linehaul "
                f"partner references on: {', '.join(broken_partners[:5])}. "
                "Re-run the scenario before release."
            ),
        ))

    return findings


def scenario_from_session(session: dict) -> RoutingScenario:
    """Build the scenario that produced the session's current result."""
    snapshot = session.get("result_scenario") or {}
    context = snapshot.get("context") or session.get("input_context") or {}
    orders = snapshot.get("orders", session.get("orders") or [])
    result = session.get("result")
    legacy_prebuilt_plan = (
        not snapshot
        and not orders
        and result is not None
        and bool(result.routes)
    )
    return RoutingScenario.from_inputs(
        orders,
        snapshot.get("rejected_orders", session.get("rejected_orders") or []),
        order_selection=context.get("order_selection", "all_lines"),
        driver_schedule_source=str(context.get("driver_schedule_source", "none")),
        enforce_freight_reconciliation=not legacy_prebuilt_plan,
    )


def finalize_scenario_result(
    result: OptimizationResult,
    session: dict,
    *,
    route_findings: Sequence[Exception_] | None = None,
) -> OptimizationResult:
    """Rebuild final integrity findings after an in-place plan mutation."""
    if route_findings is not None:
        result.exceptions = list(route_findings)
    rebuilt = NON_ACKNOWLEDGEABLE_CODES | PLAN_NOTE_CODES
    result.exceptions = [
        finding
        for finding in result.exceptions
        if finding.code not in rebuilt
        # Route checks from validate_routes stay; plan-level ones are rebuilt.
        or finding.code.startswith("DIRECT_DOUBLES_")
        or finding.code == "DIST_MAIL_WITH_FROZEN"
    ]
    result.exceptions.extend(
        validate_scenario_result(scenario_from_session(session), result, bundle=session.get("bundle"))
    )
    result.exceptions.extend(distance_evidence_findings({**session, "result": result}))
    return result


def store_group_override_findings(
    result: OptimizationResult, bundle: ConstraintBundle | None,
) -> list[Exception_]:
    provisional = set(getattr(bundle, "store_groups_provisional_relay_codes", []))
    relay_only = set(getattr(bundle, "store_groups_relay_only_codes", None) or ())
    findings: list[Exception_] = []
    for route in result.routes:
        codes = provisional.intersection(stop.location_code for stop in route.stops)
        if codes and (route.relay_applied or route.relay_recommended):
            findings.append(Exception_(
                severity="VIOLATION",
                code="STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED",
                route_id=route.route_id,
                message=(
                    "Customer confirmation is required before releasing a relay for "
                    f"{', '.join(sorted(codes))}. These stores have provisional email-based "
                    "eligibility, not workbook-confirmed relay eligibility."
                ),
            ))
        held = relay_only.intersection(stop.location_code for stop in route.stops)
        if held and not route.relay_applied:
            lane = route.relay_lane or "Boise Valley or Montana"
            findings.append(Exception_(
                severity="VIOLATION",
                code="RELAY_ONLY_STORE_NOT_RELAYED",
                route_id=route.route_id,
                message=(
                    f"{', '.join(sorted(held))} may only ride relay loads (Acme "
                    f"2026-09-25), but {route.route_id} is not relayed. These "
                    "stores always ride the relay, and other stores may come off a relay "
                    "load onto a DSD route to make room; "
                    "re-optimizing makes that swap when a relay load can take the store. "
                    f"Add a {lane} relay turn in Daily Staffing and re-optimize when none "
                    "can."
                ),
            ))
    return findings


def save_result_scenario(
    session: dict,
    *,
    orders: Sequence[Order],
    locations: Sequence,
    bundle,
    rejected_orders: Sequence[Order] | None = None,
    context: dict | None = None,
    options: dict | None = None,
) -> None:
    """Persist a detached snapshot matching the session's current result."""
    session["result_scenario"] = copy.deepcopy({
        "orders": list(orders),
        "locations": list(locations),
        "bundle": bundle,
        "rejected_orders": list(rejected_orders or ()),
        # Held lines travel with the snapshot so the result's scenario still
        # accounts for every uploaded line.
        "held_orders": list(session.get("held_orders") or ()),
        "context": dict(context or {}),
        "options": dict(options or {}),
    })
    from ..api.plan_editor import record_engine_solve_snapshot

    record_engine_solve_snapshot(session)