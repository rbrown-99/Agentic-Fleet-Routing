"""A finished Copilot plan in ACI the legacy router's routing report layouts.

One workbook, four sheets, in the Acme brand (see ``branding``):

* ``RoutedTrips``         the legacy router's "ROUTED TRIPS SUMMARY", one row per trip leg.
* ``RoutedOrderSummary``  the legacy router's "Routed Order Summary", one block per route.
* ``DailyRoutingSummary`` the legacy router's "Daily Routing Summary": the loads of each route group by the
                          length of their lead trailer, a total for the group and a GRAND TOTAL.
* ``Plan overview``       the plan's numbers, how to read the file and a route table.

A delivery day's sessions (Fresh, Frozen and Grocery) make one day report
(``build_day_report_xlsx``): the DailyRoutingSummary with one block for each route group, a Day
overview, and each session's own RoutedTrips and RoutedOrderSummary sheets named by route group.
Each commodity stays on its own sheets and in its own block, never merged into another's.

The Legacy Router sheets keep the cells, labels and conventions of the customer's
own files, and ``parse_routed_trips`` and ``parse_routed_summary`` read the first
two back, so the same tools compare the two routings. Per-row conventions kept from Legacy Router:

* A relayed load is several rows (``6522``, ``6522R``, ``6522R1``), each
  repeating the whole load's weight, cube and miles. ``GRAND TOTAL:`` is the sum
  of every row, as Legacy Router prints it, so it counts a relayed load once per leg;
  ``TOTAL, EACH LOAD ONCE:`` below it counts each load once.
* A set of doubles is one route under the lead trailer's number; the pup's
  number is the next one. In the order summary a store on both trailers takes
  two rows, the second with an empty Location, and ``TRLR Type`` is ``48/28``
  (lead/pup lengths) on the block's first row.
* ``% DRY``/``% PER``/``% FRZ`` are shares of the load's cube by temperature,
  and the ``GRAND TOTAL:`` shares are weighted by each row's cube.
* The Daily Routing Summary files a load under its lead trailer's length (a 48/28
  set is a 48), counts a store once for each trailer it is delivered from (the
  rows of the order summary) and counts a relayed load as one trip. the legacy router's
  figures for 2026-10-15 reproduce from its Routed Order Summary this way.

What Copilot adds is labelled as such: ``TRAILER`` and ``COPILOT CHECKS`` to the
right of MILES, ``COST USD`` to the right of the Daily Routing Summary (bright blue
headers), the masthead and status chip, and the overview sheet. It is a Copilot plan, never a Legacy Router routing: trip ids read
``CP-<session>-NN`` and a plan that is not release ready says so on every sheet.
A planned departure is shown only where the plan has one (a Denver dock slot or
an SLC Driver Schedule wave); otherwise the dispatch cells stay empty.
"""
from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Iterable, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.formatting.rule import DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from ..dc_profiles import SLC, DcProfile, get_profile
from ..models import Exception_, OptimizationResult, Order, RelayPlan, RelayResult, Route
from ..models.route import relay_leg_route_numbers
from ..solver.constraint_encoder import trailer_lengths_ft
from . import branding as brand

SHEET_TRIPS = "RoutedTrips"
SHEET_SUMMARY = "RoutedOrderSummary"
SHEET_OVERVIEW = "Plan overview"
SHEET_DAILY = "DailyRoutingSummary"
SHEET_DAY_OVERVIEW = "Day overview"
MAX_DAY_SESSIONS = 6
DRAFT_LABEL = "DRAFT - not released"
READY_LABEL = "RELEASE READY"
SUBTITLE = "Agentic Fleet Routing - Copilot plan"
GRAND_TOTAL_LABEL = "GRAND TOTAL:"
EACH_LOAD_ONCE_LABEL = "TOTAL, EACH LOAD ONCE:"
FOOTNOTE = (
    "Legacy Router repeats a relayed load's weight, cube and miles on every leg, so its GRAND TOTAL "
    "counts relayed loads more than once; the row above counts each load once."
)
DISCLAIMER = (
    "This is a Copilot plan, not a dispatched Legacy Router routing. A draft must be reviewed and "
    "released in the app before dispatch."
)

_WEEKDAYS = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
)
_NOON = 12 * 60


@dataclass(frozen=True)
class _Lane:
    note: str   # what the router writes in the order summary's Notes
    meet: str   # the legacy router's name for the trailer exchange
    yard: str   # the legacy router's name for the relay driver's base


# Node names as Legacy Router prints them in the SLC relay legs.
_LANES = {
    "Sundries": _Lane("Boise Relay", "Bliss Relay", "66-DC"),
    "Butte": _Lane("Butte Relay", "Flying J - ID Falls", "Butte Relay Yard"),
}

_COMMODITY_GROUPS = {"fresh": "FSH", "frozen": "FRZ", "grocery": "GRO"}
# Route groups in the order a day's report lists them, with the commodity each one names.
_GROUP_NAMES = {"FSH": "Fresh", "FRZ": "Frozen", "GRO": "Grocery", "MIX": "Mix"}
# (dry, perishable, frozen) positions in a share tuple.
_TEMPERATURE_SLOT = {"AMBIENT": 0, "COOLER_34_38F": 1, "FREEZER_0F": 2}
_CLOCK = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*(?:\(\+(\d+)\))?\s*$")

Shares = tuple[float, float, float]

# Short names for the validator's codes, in the app's wording (exceptionPresentation.ts).
_CHECK_LABELS = {
    "DRIVER_HOURS_EXCEEDED": "Driver hours exceeded",
    "ON_DUTY_WINDOW_EXCEEDED": "On-duty window exceeded",
    "MAX_STOPS_EXCEEDED": "Stops over trailer maximum",
    "CUBE_OVER_CAPACITY": "Cube over capacity",
    "CUBE_NEAR_CAPACITY": "Cube near capacity",
    "WEIGHT_OVER_CAPACITY": "Weight over capacity",
    "WEIGHT_NEAR_CAPACITY": "Weight near capacity",
    "DELIVERY_LATE": "Delivery late",
    "WINDOW_AT_RISK": "Delivery-window risk",
    "OUTSIDE_RECEIVING_HOURS": "Outside receiving hours",
    "DELIVERY_CURFEW": "Delivery curfew",
    "LAYOVER_AFTER_DELIVERY": "Layover after last delivery",
    "LAYOVER_SUGGESTED": "Driver-hours margin",
    "DIST_MAIL_WITH_FROZEN": "Mail or Distributor with Frozen",
    "NIGHT_FROZEN_ONLY_ROUTE": "Frozen-only route at night",
    "FROZEN_NOSE_RETURN_STOPS": "Frozen return stops (nose rule)",
    "FROZEN_NOSE_STOP_LIMIT": "Frozen return stops over the stop limit",
    "FROZEN_BULKHEAD_PALLETS": "Too many Frozen pallets for a bulkhead",
    "FROZEN_NOT_LAST": "Frozen store not the last stop",
    "FROZEN_SECOND_STORE": "Second Frozen store on a trailer",
    "DEPARTURE_AFTER_LATEST": "Leaves after the latest departure",
    "HIGHLINE_MIXED_ORDER": "Non-Highline store after a Highline store",
    "OPPOSING_DIRECTION_CLUSTER": "Opposing-direction stops",
    "GLACIER_TRUCK_ROUTE": "Glacier truck-route review",
    "LCB_OFF_INTERSTATE": "LCV retail access unverified",
    "STORE_TRAILER_LENGTH": "Trailer too long for a store",
    "STATE_COMBO_LENGTH": "Equipment not legal in a state",
    "JURISDICTION_PERMIT_REQUIRED": "State permit check",
    "MULTI_TEMP_TRAILERS_EXCEEDED": "Multi-temp trailer shortfall",
    "YARD_EQUIPMENT_INSUFFICIENT": "Yard equipment shortfall",
    "DAILY_CAPACITY_EXCEEDED": "Daily capacity exceeded",
    "UNCERTIFIED_TRUCK_EDGE": "Truck edge not certified",
    "RELAY_LEGS_HOS_EXCEEDED": "Relay leg hours exceeded",
    "RELAY_DELIVERY_EQUIPMENT_UNAVAILABLE": "Relay equipment unavailable",
    "RELAY_POLICY_REPLAN_REQUIRED": "Relay policy replan needed",
    "RELAY_ONLY_STORE_NOT_RELAYED": "Relay-only store not relayed",
    "DIRECT_DOUBLES_DRIVER_UNAVAILABLE": "Doubles driver unavailable",
    "DIRECT_DOUBLES_SIMULATED": "Doubles driver simulated",
    "DIRECT_DOUBLES_REPLAN_REQUIRED": "Doubles load needs replanning",
    "STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED": "Relay eligibility to confirm",
    "STORE_SPLIT_ACROSS_ROUTES": "Store split across routes",
    "TRAILER_WEIGHT_BALANCE": "Lead and pup not balanced",
    "TRAILER_LOAD_UNPLANNED": "Lead and pup need allocating",
    "DISTANCE_EVIDENCE_REPLAN_REQUIRED": "Distances need replanning",
    "UNROUTED_FREIGHT": "Freight left off the plan",
    "MIXED_DELIVERY_DATES": "More than one delivery day",
    "PLAN_FREIGHT_RECONCILIATION_FAILED": "Plan does not match the board",
    "PLAN_REFERENCE_INTEGRITY_FAILED": "Broken line-haul pairing",
    "UNROUTABLE_INPUT_DESTINATION": "Destination not in location table",
    "NO_SOLUTION": "No feasible solution",
}
_CHECK_CAP = 80
_STATUS_TEXT = {
    "release_ready": "Release ready",
    "action_required": "Action required",
    "confirmation_required": "Confirmation required",
    "relay_artifacts_required": "Relay legs required",
}


@dataclass(frozen=True)
class _Context:
    session_id: str | None
    dc: str
    site: str
    dispatch_date: date | None
    delivery_dates: tuple[date, ...]
    orders: Mapping[str, Order]
    session_groups: tuple[str, ...]
    run_commodity: str | None


@dataclass(frozen=True)
class _Leg:
    number: str
    dispatch: datetime | None
    sequence: tuple[str, ...]


@dataclass(frozen=True)
class _Row:
    """One line of a route block in the order summary."""
    location: str | None
    cube: int
    weight: int
    pallets: float | None
    note: str = ""


@dataclass(frozen=True)
class _Check:
    """The plan's findings for one route, as one short label."""
    level: str    # "ok", "note", "warning" or "violation"
    text: str


@dataclass
class _Load:
    """One routed load: a route, which Legacy Router reports once per driver leg."""
    route: Route
    number: str
    pup_number: str | None
    group: str
    dispatch: datetime | None
    legs: list[_Leg]
    weight: int
    cube: int
    miles: float
    shares: Shares | None
    pallets: float | None
    trailers: str          # TRLR Type: 53 or 48/28
    trailer_label: str     # TRAILER: 53' or 48+28
    check: _Check
    rows: list[_Row] = field(default_factory=list)


@dataclass(frozen=True)
class _Totals:
    weight: int
    cube: int
    miles: float
    shares: Shares | None


@dataclass(frozen=True)
class _Meta:
    """What every sheet says about the file itself."""
    draft: bool
    generated: str    # "2026-10-14 17:30 UTC"
    provenance: str   # the line under the subtitle

    @property
    def chip(self) -> str:
        return DRAFT_LABEL if self.draft else READY_LABEL

    @property
    def status(self) -> str:
        return "DRAFT" if self.draft else "RELEASE READY"


# --------------------------------------------------------------------------- #
# Plan -> loads
# --------------------------------------------------------------------------- #

def _profile(result: OptimizationResult) -> DcProfile:
    try:
        return get_profile(result.dc_context.profile_id if result.dc_context else None)
    except KeyError:
        return SLC


def _site_text(profile: DcProfile) -> str:
    """The site as Legacy Router titles it: ``Salt Lake City, Utah``."""
    sites = sorted(profile.board_sites)
    return sites[0].title() if sites else profile.site


def _delivery_dates(result: OptimizationResult) -> tuple[date, ...]:
    days: set[date] = set()
    for text in (result.run_setup or {}).get("delivery_dates") or []:
        try:
            days.add(date.fromisoformat(str(text)))
        except ValueError:
            continue
    session = result.dc_context.routing_session if result.dc_context else None
    if not days and session is not None:
        try:
            days.add(date.fromisoformat(session.delivery_date))
        except ValueError:
            pass
    return tuple(sorted(days))


def _dispatch_date(
    result: OptimizationResult, orders: Sequence[Order], delivery: Sequence[date],
) -> date | None:
    """The routing (dispatch) day: the legacy router's Start Date and Dispatch date."""
    session = result.dc_context.routing_session if result.dc_context else None
    if session is not None:
        try:
            return date.fromisoformat(session.dispatch_date)
        except ValueError:
            pass
    days = Counter(order.order_date for order in orders if order.order_date)
    if days:
        return days.most_common(1)[0][0]
    # An SLC routing day holds the next day's deliveries.
    return min(delivery) - timedelta(days=1) if delivery else None


def _context(
    result: OptimizationResult, session_id: str | None, orders: Sequence[Order],
) -> _Context:
    profile = _profile(result)
    dc_context = result.dc_context
    depot = result.depot
    session = dc_context.routing_session if dc_context else None
    delivery = _delivery_dates(result)
    return _Context(
        session_id=session_id,
        dc=dc_context.dc_code if dc_context else (depot.location_code if depot else profile.dc_code),
        site=_site_text(profile),
        dispatch_date=_dispatch_date(result, orders, delivery),
        delivery_dates=delivery,
        orders={order.order_id: order for order in orders},
        session_groups=tuple(session.route_groups) if session else (),
        run_commodity=(result.run_setup or {}).get("route_commodity"),
    )


def _fresh_wave(route: Route) -> bool:
    """Whether the Driver Schedule's Fresh block (18:00 to 06:00) timed the route."""
    group = (route.temperature_group or "").upper()
    return "COOLER" in group and "FREEZER" not in group


def _departure(route: Route, ctx: _Context) -> datetime | None:
    """The route's planned departure from the DC, when the plan has one.

    A DC with a dispatch window (Denver) counts minutes from midnight of the
    dispatch day. The SLC Driver Schedule gives a wave time of day; a Fresh wave
    that runs past midnight (01:00 to 06:00) leaves the day after the routing day.
    """
    if ctx.dispatch_date is None:
        return None
    midnight = datetime.combine(ctx.dispatch_date, time.min)
    if route.departure_minutes is not None:
        return midnight + timedelta(minutes=route.departure_minutes)
    match = _CLOCK.match(route.planned_departure or "")
    if match is None:
        return None
    minutes = int(match[1]) * 60 + int(match[2]) + 24 * 60 * int(match[3] or 0)
    if match[3] is None and minutes < _NOON and _fresh_wave(route):
        minutes += 24 * 60
    return midnight + timedelta(minutes=minutes)


def _shares(route: Route) -> Shares | None:
    cube = [0.0, 0.0, 0.0]
    for stop in route.stops:
        for line in stop.orders:
            slot = _TEMPERATURE_SLOT.get(line.temperature_group)
            if slot is not None:
                cube[slot] += line.cube
    total = sum(cube)
    if total <= 0:
        return None
    return cube[0] / total, cube[1] / total, cube[2] / total


def _route_group(route: Route, ctx: _Context) -> str:
    """the legacy router's RTE GP: the board's route group, else FSH, GRO or FRZ."""
    by_group: Counter[str] = Counter()
    by_commodity: Counter[str] = Counter()
    frozen_only = True
    lines = 0
    for stop in route.stops:
        for line in stop.orders:
            lines += 1
            frozen_only = frozen_only and line.temperature_group == "FREEZER_0F"
            order = ctx.orders.get(line.order_id)
            group = (order.route_group or "").strip().upper() if order else ""
            if group:
                by_group[group] += line.cube
            if line.board_commodity:
                by_commodity[line.board_commodity] += line.cube
    if by_group:
        return max(by_group, key=lambda group: (by_group[group], group))
    groups = ctx.session_groups
    if len(groups) == 1:
        return groups[0]
    if groups:
        if lines and frozen_only and "FRZ" in groups:
            return "FRZ"
        return next((group for group in groups if group != "FRZ"), groups[0])
    commodity = ctx.run_commodity or (
        max(by_commodity, key=lambda name: (by_commodity[name], name)) if by_commodity else None
    )
    return _COMMODITY_GROUPS.get(commodity or "", "FSH")


def _base_number(route: Route) -> str:
    return route.route_number or route.route_id.split("-")[0]


def _leg_numbers(route: Route, base: str) -> list[str]:
    if route.relay_applied:
        numbers = relay_leg_route_numbers(base, route.relay_yard)
        if len(numbers) > 1 and route.relay_yard in _LANES:
            return numbers
    return [base]


def _leg_sequence(role: str, lane: _Lane, dc: str, stops: Sequence[str]) -> tuple[str, ...]:
    if role == "LINEHAUL":
        return (dc, *stops, lane.meet, dc)
    if role == "DELIVERY":
        return (lane.yard, lane.meet, *stops, lane.yard)
    return (lane.yard, *stops, lane.yard)


def _legs(
    route: Route, ctx: _Context, plan: RelayPlan | None, numbers: list[str],
    departure: datetime | None,
) -> list[_Leg]:
    codes = [stop.location_code for stop in route.stops]
    if len(numbers) == 1:
        return [_Leg(numbers[0], departure, (ctx.dc, *codes, ctx.dc))]
    lane = _LANES[route.relay_yard or ""]
    if plan is not None and len(plan.legs) == len(numbers):
        first_start = plan.legs[0].start_minutes_from_start
        return [
            _Leg(
                number,
                departure + timedelta(minutes=leg.start_minutes_from_start - first_start)
                if departure is not None else None,
                _leg_sequence(leg.role, lane, ctx.dc, [stop.location_code for stop in leg.stops]),
            )
            for number, leg in zip(numbers, plan.legs)
        ]
    # A provisional relay has no driver legs yet: the Boise relay driver takes
    # the stops, and in Montana the third driver does.
    roles = ["LINEHAUL", "DELIVERY"] if len(numbers) == 2 else ["LINEHAUL", "DELIVERY", "RELAY_DELIVERY"]
    return [
        _Leg(
            number, departure if index == 0 else None,
            _leg_sequence(
                role, lane, ctx.dc,
                codes if role == "RELAY_DELIVERY" or (role == "DELIVERY" and len(numbers) == 2) else [],
            ),
        )
        for index, (number, role) in enumerate(zip(numbers, roles))
    ]


def _trailer_type(config: str) -> str:
    """``53`` for a single, ``48/28`` (lead/pup lengths) for a set of doubles."""
    _, combo, lengths = trailer_lengths_ft(config)
    if not lengths:
        return config or ""
    return "/".join(str(length) for length in lengths) if combo else str(lengths[0])


def _trailer_label(route: Route) -> str:
    """The pilot's equipment: ``53'`` for a single, ``48+28`` for a set, then the body."""
    _, combo, lengths = trailer_lengths_ft(route.trailer_config)
    if not lengths:
        label = route.trailer_config or ""
    elif combo:
        label = "+".join(str(length) for length in lengths)
    else:
        label = f"{lengths[0]}'"
    body = (route.trailer_body or "").replace("_", "-")
    return f"{label} {body}" if label and body else label


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _humanize(code: str) -> str:
    return _CHECK_LABELS.get(code) or code.replace("_", " ").capitalize()


def _distinct(findings: Sequence[Exception_]) -> list[str]:
    return list(dict.fromkeys(_humanize(finding.code) for finding in findings))


def _summary_text(head: str, labels: Sequence[str], tail: str = "") -> str:
    """``head: label, label``, kept inside the cap by naming fewer labels."""
    shown = list(labels)
    while True:
        more = len(labels) - len(shown)
        text = f"{head}: {', '.join(shown)}" + (f", +{more} more" if more else "")
        if len(text) <= _CHECK_CAP or len(shown) == 1:
            break
        shown.pop()
    if len(text) + len(tail) <= _CHECK_CAP:
        return text + tail
    return text if len(text) <= _CHECK_CAP else text[: _CHECK_CAP - 1].rstrip() + "…"


LAYOVER_NOTE = "Layover"


def _store_rule_layover(findings: Sequence[Exception_]) -> bool:
    """A route that lays over only because it serves a store always planned as a layover: the
    validator reports that as information, where a layover the hours need is a warning."""
    return any(f.code == "LAYOVER_AFTER_DELIVERY" and f.severity == "INFO" for f in findings)


def _check_for(findings: Sequence[Exception_]) -> _Check:
    """OK, or a short label of the route's open violations, else its warnings.
    An accepted violation (a router judged it runnable) stays visible as amber.
    A route that lays over only because of the DC's list of layover stores reads Layover, a plain
    note that is not a warning; beside real findings it
    follows them."""
    open_violations = [f for f in findings if f.severity == "VIOLATION" and not f.acknowledged]
    accepted = [f for f in findings if f.severity == "VIOLATION" and f.acknowledged]
    warnings = [f for f in findings if f.severity == "WARNING"]
    layover = f" · {LAYOVER_NOTE}" if _store_rule_layover(findings) else ""
    if open_violations:
        tail = "".join((
            f" (+{_plural(len(warnings), 'warning')})" if warnings else "",
            f" (+{len(accepted)} accepted)" if accepted else "",
            layover,
        ))
        head = _plural(len(open_violations), "violation")
        return _Check("violation", _summary_text(head, _distinct(open_violations), tail))
    if warnings:
        tail = f" (+{len(accepted)} accepted)" if accepted else ""
        head = _plural(len(warnings), "warning")
        return _Check("warning", _summary_text(head, _distinct(warnings), tail + layover))
    if accepted:
        head = _plural(len(accepted), "accepted violation")
        return _Check("warning", _summary_text(head, _distinct(accepted), layover))
    if layover:
        return _Check("note", LAYOVER_NOTE)
    return _Check("ok", "OK")


def _pallets(pieces: Iterable[tuple[str, float]], orders: Mapping[str, Order]) -> float | None:
    """Pallets of order-line pieces (order id, cube), from the board's Pal column.
    Unknown when any line has none; a piece takes its share of the line's pallets."""
    total = 0.0
    seen = False
    for order_id, cube in pieces:
        order = orders.get(order_id)
        if order is None or order.pallets is None:
            return None
        total += order.pallets * min(1.0, cube / order.cube)
        seen = True
    return round(total, 1) if seen else None


def _piece_row(
    location: str | None, cube: float, weight: float, lines: Iterable[tuple[str, float]],
    ctx: _Context, note: str = "",
) -> _Row:
    return _Row(location, round(cube), round(weight), _pallets(lines, ctx.orders), note)


def _plain_rows(route: Route, ctx: _Context) -> list[_Row]:
    return [
        _piece_row(
            stop.location_code, stop.cube_delivered, stop.weight_delivered_lbs,
            [(line.order_id, line.cube) for line in stop.orders], ctx,
        )
        for stop in route.stops
    ]


def _set_rows(route: Route, ctx: _Context) -> list[_Row] | None:
    """Rows of a set of doubles: each store's piece on each trailer, in stop
    order. A store on both trailers takes two rows, the trailer unloaded first
    on top: the pup on a set delivered intact, trailer 1 (the lead) on a tour.
    Each row says which trailer it rides on, under that trailer's route number."""
    loads = {load.position: load for load in route.trailer_loads}
    if set(loads) != {"lead", "pup"}:
        return None
    waiting: dict[str, dict[str, list]] = {position: {} for position in loads}
    for position, load in loads.items():
        for piece in load.stops:
            waiting[position].setdefault(piece.location_code, []).append(piece)
    tags = {
        position: f"{position.title()} {loads[position].route_number or ''}".strip()
        for position in loads
    }
    unloaded = ("lead", "pup") if loads["lead"].source == "relay_tour" else ("pup", "lead")

    def rows_of(code: str, queue: list[tuple[str, object]]) -> list[_Row]:
        return [
            _piece_row(
                code if index == 0 else None, piece.cube, piece.weight_lbs,
                [(line.order_id, line.cube) for line in piece.lines], ctx, tags[position],
            )
            for index, (position, piece) in enumerate(queue)
        ]

    rows: list[_Row] = []
    for stop in route.stops:
        queue = [
            (position, waiting[position][stop.location_code].pop(0))
            for position in unloaded
            if waiting[position].get(stop.location_code)
        ]
        if queue:
            rows.extend(rows_of(stop.location_code, queue))
        else:
            rows.extend(_plain_rows(route.model_copy(update={"stops": [stop]}), ctx))
    # A trailer's store that the route's stops do not list still rides in its load.
    for position in unloaded:
        for code, pieces in waiting[position].items():
            for piece in pieces:
                rows.extend(rows_of(code, [(position, piece)]))
    return rows


def _load(
    route: Route, ctx: _Context, plan: RelayPlan | None, findings: Sequence[Exception_],
) -> _Load:
    number = _base_number(route)
    numbers = _leg_numbers(route, number)
    departure = _departure(route, ctx)
    legs = _legs(route, ctx, plan if route.relay_applied else None, numbers, departure)
    lane = _LANES[route.relay_yard or ""] if len(numbers) > 1 else None
    rows = (_set_rows(route, ctx) if route.trailer_loads else None) or _plain_rows(route, ctx)
    if rows:
        # The router's note sits on the block's first row.
        note = " · ".join(part for part in (lane.note if lane else "", rows[0].note) if part)
        rows[0] = replace(rows[0], note=note)
    lines = [(line.order_id, line.cube) for stop in route.stops for line in stop.orders]
    return _Load(
        route=route,
        number=number,
        pup_number=route.pup_route_number,
        group=_route_group(route, ctx),
        dispatch=legs[0].dispatch,
        legs=legs,
        weight=round(route.total_weight_lbs),
        cube=round(route.total_cube),
        miles=round(route.total_miles, 2),
        shares=_shares(route),
        pallets=_pallets(lines, ctx.orders),
        trailers=_trailer_type(route.trailer_config),
        trailer_label=_trailer_label(route),
        check=_check_for(findings),
        rows=rows,
    )


def _sort_key(load: _Load) -> tuple:
    if load.number.isdigit():
        return 0, int(load.number), load.route.route_id
    return 1, load.number, load.route.route_id


def _loads(
    result: OptimizationResult, ctx: _Context, relay_result: RelayResult | None,
) -> list[_Load]:
    plans = {plan.source_route_id: plan for plan in relay_result.plans} if relay_result else {}
    findings: dict[str, list[Exception_]] = {}
    for finding in result.exceptions:
        if finding.route_id:
            findings.setdefault(finding.route_id, []).append(finding)
    loads = [
        _load(route, ctx, plans.get(route.route_id), findings.get(route.route_id, ()))
        for route in result.routes
    ]
    return sorted(loads, key=_sort_key)


def _totals(entries: Iterable[_Load]) -> _Totals:
    """Sums over the given loads, each counted once per entry; shares are
    weighted by cube, as the legacy router's GRAND TOTAL row does."""
    weight = cube = 0
    miles = 0.0
    weighted = [0.0, 0.0, 0.0]
    share_cube = 0
    for load in entries:
        weight += load.weight
        cube += load.cube
        miles += load.miles
        if load.shares is not None:
            share_cube += load.cube
            for slot in range(3):
                weighted[slot] += load.shares[slot] * load.cube
    shares = (
        (weighted[0] / share_cube, weighted[1] / share_cube, weighted[2] / share_cube)
        if share_cube else None
    )
    return _Totals(weight, cube, round(miles, 2), shares)


def _schedule_label(ctx: _Context, loads: Sequence[_Load]) -> str:
    """``FSH Tuesday 17:00``: group, weekday and time of the earliest dispatch."""
    cube: Counter[str] = Counter()
    for load in loads:
        cube[load.group] += load.cube
    group = max(cube, key=lambda name: (cube[name], name)) if cube else "FSH"
    stamps = [load.dispatch for load in loads if load.dispatch is not None]
    if stamps:
        first = min(stamps)
        return f"{group} {_WEEKDAYS[first.weekday()]} {first:%H:%M}"
    if ctx.dispatch_date is not None:
        return f"{group} {_WEEKDAYS[ctx.dispatch_date.weekday()]}"
    return group


# --------------------------------------------------------------------------- #
# The Daily Routing Summary figures: a day's loads by route group and lead trailer
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class DailyFigures:
    """One row of the legacy router's Daily Routing Summary: the loads of a route group, or of one lead-trailer
    length within it. ``cases`` and ``pallets`` are None where the plan does not know them."""
    trips: int
    stops: int
    miles: float
    hours: float
    weight: int
    cases: int | None
    pallets: float | None
    cube: int
    cost: float


@dataclass(frozen=True)
class DailyGroup:
    """A route group's block: a row for each lead-trailer length in feet (shortest first, 0 for a route
    whose equipment names no length), then the group's total."""
    group: str
    by_trailer: Mapping[int, DailyFigures]
    total: DailyFigures


def group_name(group: str) -> str:
    return _GROUP_NAMES.get(group, group)


def group_order(group: str) -> tuple[int, str]:
    """Fresh, Frozen, Grocery and Mix first, the way a day's report lists them, then any other group by name."""
    known = list(_GROUP_NAMES)
    return (known.index(group) if group in known else len(known), group)


def _lead_length(load: _Load) -> int:
    """The length Legacy Router files a load under: its lead trailer's, so a 48/28 set is a 48."""
    lengths = trailer_lengths_ft(load.route.trailer_config)[2]
    return lengths[0] if lengths else 0


def _figures(loads: Sequence[_Load]) -> DailyFigures:
    lines = [line for load in loads for stop in load.route.stops for line in stop.orders]
    pallets = [load.pallets for load in loads]
    return DailyFigures(
        trips=len(loads),
        # A store is a stop once for each trailer it is delivered from: the rows of the order summary.
        stops=sum(len(load.rows) for load in loads),
        miles=round(sum(load.miles for load in loads), 2),
        hours=round(sum(load.route.total_minutes for load in loads) / 60.0, 2),
        weight=sum(load.weight for load in loads),
        cases=sum(line.cases for line in lines) if lines else None,
        pallets=round(sum(pallets), 1) if pallets and None not in pallets else None,
        cube=sum(load.cube for load in loads),
        cost=round(sum(load.route.estimated_cost_usd for load in loads), 2),
    )


def add_figures(parts: Sequence[DailyFigures]) -> DailyFigures:
    """Rows added up; the cases and pallets of the sum are unknown when any row's are."""
    cases = [part.cases for part in parts]
    pallets = [part.pallets for part in parts]
    return DailyFigures(
        trips=sum(part.trips for part in parts),
        stops=sum(part.stops for part in parts),
        miles=round(sum(part.miles for part in parts), 2),
        hours=round(sum(part.hours for part in parts), 2),
        weight=sum(part.weight for part in parts),
        cases=sum(cases) if cases and None not in cases else None,
        pallets=round(sum(pallets), 1) if pallets and None not in pallets else None,
        cube=sum(part.cube for part in parts),
        cost=round(sum(part.cost for part in parts), 2),
    )


def daily_summary(loads: Sequence[_Load]) -> list[DailyGroup]:
    """The loads as the legacy router's Daily Routing Summary rolls them up, one block for each route group.
    A relayed load is one trip: only its legs' miles and cost are the plan's own."""
    by_group: dict[str, list[_Load]] = {}
    for load in loads:
        by_group.setdefault(load.group, []).append(load)
    blocks = []
    for group in sorted(by_group, key=group_order):
        by_length: dict[int, list[_Load]] = {}
        for load in by_group[group]:
            by_length.setdefault(_lead_length(load), []).append(load)
        blocks.append(DailyGroup(
            group,
            {length: _figures(rows) for length, rows in sorted(by_length.items())},
            _figures(by_group[group]),
        ))
    return blocks


# --------------------------------------------------------------------------- #
# Styling shared by the sheets
# --------------------------------------------------------------------------- #

_FMT_DATE = r"[$-10409]mmm\ dd\,\ yyyy"
_FMT_USD = "$#,##0"

_TITLE = brand.font(20, bold=True, color=brand.BLUE)
_SUBTITLE = brand.font(11, color=brand.MUTED)
_LINE = brand.font(9, color=brand.MUTED)
_LABEL = brand.font(9, bold=True, color=brand.MUTED)
_VALUE = brand.font(10, bold=True)
_BODY = brand.font(10)
_BOLD = brand.font(10, bold=True)
_NOTE = brand.font(9, italic=True, color=brand.MUTED)


@lru_cache(maxsize=None)
def _align(horizontal: str = "left", *, wrap: bool = False, indent: int = 0) -> Alignment:
    return Alignment(horizontal=horizontal, vertical="center", wrap_text=wrap, indent=indent)


def _put(
    ws: Worksheet, reference: str, value=None, *, font: Font, align: Alignment,
    fmt: str | None = None, fill: PatternFill | None = None, border: Border | None = None,
) -> None:
    """Write and style one cell, or a range that is then merged. Every cell of a
    range is styled, as the edges of a merge keep their own borders and fills."""
    cells = brand.span(ws, reference)
    for cell in cells:
        cell.font = font
        cell.alignment = align
        if fmt:
            cell.number_format = fmt
        if fill is not None:
            cell.fill = fill
        if border is not None:
            cell.border = border
    cells[0].value = value
    if isinstance(value, str) and value.startswith("="):
        # Board text such as a route group is never a formula.
        cells[0].data_type = "s"
    if ":" in reference:
        ws.merge_cells(reference)


def _ref(columns: Mapping[str, tuple[str, str]], row: int, key: str) -> str:
    first, last = columns[key]
    return f"{first}{row}" if first == last else f"{first}{row}:{last}{row}"


def _header(
    ws: Worksheet, columns: Mapping[str, tuple[str, str]], row: int,
    headers: Sequence[tuple[str, str]], added: Sequence[str] = (),
) -> None:
    """The table header: blue, with Copilot's additions in bright blue."""
    ws.row_dimensions[row].height = 30
    for key, text in headers:
        reference = _ref(columns, row, key)
        cells = brand.span(ws, reference)
        for cell in cells:
            if key in added:
                brand.style_header(cell, color=brand.BRIGHT_BLUE, bottom=brand.BLUE)
            else:
                brand.style_header(cell)
        cells[0].value = text
        if ":" in reference:
            ws.merge_cells(reference)


def _fit(ws: Worksheet, first: str, last: str, texts: Iterable[str], *, bold: bool = False,
         pad: float = 16.0) -> None:
    """Widen ``first``..``last`` until the longest of ``texts`` fits on one line."""
    need = max((brand.text_px(text, 10, bold) for text in texts), default=0.0) + pad
    have = brand.range_px(ws, column_index_from_string(first), column_index_from_string(last))
    if need > have:
        dimension = ws.column_dimensions[first]
        dimension.width = (dimension.width or 8.43) + (need - have) / 7


def _check_style(check: _Check) -> tuple[Font, PatternFill | None]:
    if check.level == "violation":
        return brand.font(10, color=brand.RED_TEXT), brand.fill(brand.RED_TINT)
    if check.level == "warning":
        return brand.font(10, color=brand.AMBER), brand.fill(brand.AMBER_TINT)
    if check.level == "note":
        return brand.font(10, color=brand.DARK_BLUE), None
    return brand.font(10, bold=True, color=brand.GREEN), None


def _stamp(day: date | None) -> datetime | None:
    return datetime.combine(day, time.min) if day is not None else None


def _day_text(day: date) -> str:
    return f"{day:%b} {day.day}, {day.year}"


def _named(base: str, suffix: str) -> str:
    return f"{base} {suffix}" if suffix else base


def _sheet_title(base: str, suffix: str) -> str:
    """A worksheet name: Excel allows 31 characters and none of ``[]:*?/\\``."""
    return re.sub(r"[\[\]:*?/\\]", "", _named(base, suffix))[:31]


# --------------------------------------------------------------------------- #
# Sheet 1: ROUTED TRIPS SUMMARY
# --------------------------------------------------------------------------- #

_TRIP_WIDTHS = {
    "A": 14.5, "B": 3.0, "C": 10.0, "D": 9.0, "E": 15.5, "F": 9.0, "G": 1.5, "H": 10.5,
    "I": 1.0, "J": 12.0, "K": 0.02, "L": 22.0, "M": 11.5, "N": 6.5, "O": 3.5, "P": 7.5,
    "Q": 5.0, "R": 2.5, "S": 7.5, "T": 9.0, "U": 2.0, "V": 13.0, "W": 36.0,
}
_TRIP_COLUMNS = {
    "id": ("A", "B"), "number": ("C", "C"), "group": ("D", "D"), "dispatch": ("E", "E"),
    "sequence": ("F", "L"), "weight": ("M", "M"), "cube": ("N", "O"), "dry": ("P", "P"),
    "per": ("Q", "R"), "frozen": ("S", "S"), "miles": ("T", "U"), "trailer": ("V", "V"),
    "checks": ("W", "W"),
}
_TRIP_HEADERS = (
    ("id", "TRIP ID"), ("number", "RTE NUM"), ("group", "RTE GP"), ("dispatch", "PLAN DISP"),
    ("sequence", "DELIVERY SEQUENCE"), ("weight", "WEIGHT"), ("cube", "CUBES"),
    ("dry", "% DRY"), ("per", "% PER"), ("frozen", "% FRZ"), ("miles", "MILES"),
    ("trailer", "TRAILER"), ("checks", "COPILOT CHECKS"),
)
_TRIP_ADDED = ("trailer", "checks")
_TRIP_LAST_COLUMN = 23


def _trip_entries(
    loads: Sequence[_Load], session_id: str | None,
) -> list[tuple[str, _Load, _Leg, int, bool]]:
    """(trip id, load, leg, load index, primary leg) for every row, in order."""
    prefix = f"CP-{(session_id or 'unsaved')[:8]}"
    entries: list[tuple[str, _Load, _Leg, int, bool]] = []
    for index, load in enumerate(loads):
        for position, leg in enumerate(load.legs):
            entries.append((f"{prefix}-{len(entries) + 1:02d}", load, leg, index, position == 0))
    return entries


def _trip_row(
    ws: Worksheet, row: int, entry: tuple[str, _Load, _Leg, int, bool], sequence_px: float,
    checks_px: float,
) -> None:
    trip_id, load, leg, index, primary = entry
    sequence = " | ".join(leg.sequence)
    ws.row_dimensions[row].height = brand.row_height(max(
        brand.text_lines(sequence, sequence_px), brand.text_lines(load.check.text, checks_px),
    ))
    shade = brand.zebra(index)
    border = brand.body_border()
    check_font, check_fill = _check_style(load.check)
    number_font = (
        brand.font(10, bold=True, color=brand.BLUE) if primary
        else brand.font(10, italic=True, color=brand.MUTED)
    )

    def put(key, value, *, font=_BODY, align=_align(), fmt=None, fill=shade) -> None:
        _put(ws, _ref(_TRIP_COLUMNS, row, key), value, font=font, align=align, fmt=fmt,
             fill=fill, border=border)

    figure = _align("right", indent=1)
    put("id", trip_id)
    put("number", leg.number, font=number_font)
    put("group", load.group, align=_align("center"))
    put("dispatch", leg.dispatch, align=_align("center"), fmt=brand.STAMP_FORMAT)
    put("sequence", sequence, align=_align(wrap=True, indent=1))
    put("weight", load.weight, align=figure, fmt=brand.NUMBER_FORMAT)
    put("cube", load.cube, align=figure, fmt=brand.NUMBER_FORMAT)
    for key, slot in (("dry", 0), ("per", 1), ("frozen", 2)):
        put(key, load.shares[slot] if load.shares else None, align=figure, fmt=brand.PERCENT_FORMAT)
    put("miles", load.miles, align=figure, fmt=brand.DECIMAL_FORMAT)
    put("trailer", load.trailer_label, align=_align("center"))
    put("checks", load.check.text, font=check_font, align=_align(wrap=True, indent=1),
        fill=check_fill or shade)


def _trip_total_row(ws: Worksheet, row: int, label: str, totals: _Totals) -> None:
    ws.row_dimensions[row].height = 22
    border = Border(top=Side(style="medium", color=brand.BLUE), bottom=brand.HAIRLINE)
    tint = brand.fill(brand.TINT)
    figure = _align("right", indent=1)

    def put(key, value, *, align=_align(), fmt=None) -> None:
        _put(ws, _ref(_TRIP_COLUMNS, row, key), value, font=_BOLD, align=align, fmt=fmt,
             fill=tint, border=border)

    for key in ("id", "number", "group", "dispatch", "trailer", "checks"):
        put(key, None)
    put("sequence", label, align=_align("right", indent=1))
    put("weight", totals.weight, align=figure, fmt=brand.NUMBER_FORMAT)
    put("cube", totals.cube, align=figure, fmt=brand.NUMBER_FORMAT)
    for key, slot in (("dry", 0), ("per", 1), ("frozen", 2)):
        put(key, totals.shares[slot] if totals.shares else None, align=figure,
            fmt=brand.PERCENT_FORMAT)
    put("miles", totals.miles, align=figure, fmt=brand.DECIMAL_FORMAT)


def _masthead(ws: Worksheet, meta: _Meta, *, title_range: str, title: str, last_col: int,
              subtitle_range: str, line_range: str, chip_range: str,
              line_align: str = "left") -> None:
    """Rows 1 to 6: logo, title, subtitle, the line saying where the file came
    from, the status chip and the brand bar. Set the column widths first."""
    brand.add_logo(ws, "A1", 66)
    _put(ws, title_range, title, font=_TITLE, align=_align(indent=1))
    _put(ws, subtitle_range, SUBTITLE, font=_SUBTITLE, align=_align(indent=1))
    _put(ws, line_range, meta.provenance, font=_LINE, align=_align(line_align, indent=1))
    brand.status_chip(ws, chip_range, not meta.draft, meta.chip)
    brand.brand_bar(ws, 6, 1, last_col)


def _trips_sheet(
    ws: Worksheet, ctx: _Context, loads: Sequence[_Load], meta: _Meta, suffix: str = "",
) -> int:
    """Writes the sheet and returns the last row of trip legs. A ``suffix`` (the route group, in a
    day report) names the sheet and its printed title apart from the same plan's other sheets."""
    ws.title = _sheet_title(SHEET_TRIPS, suffix)
    brand.set_widths(ws, _TRIP_WIDTHS, hidden=("K",))
    entries = _trip_entries(loads, ctx.session_id)
    grand = _totals([load for load in loads for _ in load.legs])
    once = _totals(loads)

    _fit(ws, "A", "B", [entry[0] for entry in entries] + ["TRIP ID"])
    _fit(ws, "C", "C", [leg.number for load in loads for leg in load.legs], bold=True)
    _fit(ws, "E", "E", ["00/00/0000 00:00"], pad=10)
    shown = [grand, once, *(_totals([load]) for load in loads)]
    _fit(ws, "M", "M", [f"{t.weight:,}" for t in shown] + ["WEIGHT"], bold=True)
    _fit(ws, "N", "O", [f"{t.cube:,}" for t in shown] + ["CUBES"], bold=True)
    _fit(ws, "T", "U", [f"{t.miles:,.1f}" for t in shown] + ["MILES"], bold=True)
    _fit(ws, "V", "V", [load.trailer_label for load in loads] + ["TRAILER"], bold=True, pad=12)

    for row, height in {1: 17, 2: 20, 3: 17, 4: 18, 5: 14}.items():
        ws.row_dimensions[row].height = height
    _masthead(
        ws, meta, title_range="B1:G3", title="ROUTED TRIPS SUMMARY", last_col=_TRIP_LAST_COLUMN,
        subtitle_range="B4:G4", line_range="B5:L5", chip_range="W2",
    )
    day = _stamp(ctx.dispatch_date)
    _put(ws, "H1", "Start Date:", font=_LABEL, align=_align())
    _put(ws, "J1", day, font=_VALUE, align=_align(), fmt=_FMT_DATE)
    _put(ws, "L1:N1", f"Site: {ctx.site}", font=_VALUE, align=_align())
    _put(ws, "H3", "End Date:", font=_LABEL, align=_align())
    _put(ws, "J3", day, font=_VALUE, align=_align(), fmt=_FMT_DATE)

    _header(ws, _TRIP_COLUMNS, 7, _TRIP_HEADERS, _TRIP_ADDED)
    sequence_px = brand.range_px(ws, 6, 12)
    checks_px = brand.range_px(ws, 23, 23)
    row = 7
    groups: list[tuple[int, int]] = []
    previous = None
    for entry in entries:
        row += 1
        _trip_row(ws, row, entry, sequence_px, checks_px)
        # A load's legs stay on one printed page.
        groups[-1:] = [(groups[-1][0], row)] if entry[3] == previous else [*groups[-1:], (row, row)]
        previous = entry[3]
    totals_row = row + 1
    for label, totals in ((GRAND_TOTAL_LABEL, grand), (EACH_LOAD_ONCE_LABEL, once)):
        row += 1
        _trip_total_row(ws, row, label, totals)
    row += 1
    ws.row_dimensions[row].height = 20
    _put(ws, f"A{row}:W{row}", FOOTNOTE, font=_NOTE, align=_align(wrap=True, indent=1))
    groups.append((totals_row, row))

    brand.prepare_sheet(ws, brand.BLUE, freeze="A8")
    brand.page_setup(ws, title=_named("Routed Trips Summary", suffix), status=meta.status,
                     generated=meta.generated, last_col=_TRIP_LAST_COLUMN, last_row=row, header_row=7)
    brand.page_breaks(
        ws, groups, last_col=_TRIP_LAST_COLUMN,
        start_used=sum(brand.row_points(ws, number) for number in range(1, 8)),
        repeat_height=brand.row_points(ws, 7),
    )
    return totals_row - 1


# --------------------------------------------------------------------------- #
# Sheet 2: Routed Order Summary
# --------------------------------------------------------------------------- #

_SUMMARY_WIDTHS = {
    "A": 16.0, "B": 1.0, "C": 9.0, "D": 16.0, "E": 11.0, "F": 8.0, "G": 9.0, "H": 8.5,
    "I": 9.0, "J": 9.0, "K": 2.0, "L": 1.0, "M": 8.5, "N": 26.0, "O": 1.0, "P": 6.5,
    "Q": 7.0, "R": 7.0, "S": 11.0,
}
_SUMMARY_COLUMNS = {
    "route": ("C", "C"), "dispatch": ("D", "D"), "location": ("E", "E"), "cube": ("F", "F"),
    "weight": ("G", "G"), "pallets": ("H", "H"), "total_cube": ("I", "I"),
    "total_weight": ("J", "K"), "total_pallets": ("L", "M"), "notes": ("N", "N"),
    "dry": ("O", "P"), "frozen": ("Q", "Q"), "per": ("R", "R"), "trailer": ("S", "S"),
}
_SUMMARY_HEADERS = (
    ("route", "Route"), ("dispatch", "Dispatch"), ("location", "Location"), ("cube", "Cube"),
    ("weight", "Weight"), ("pallets", "Pallets"), ("total_cube", "Total\nCube"),
    ("total_weight", "Total\nWeight"), ("total_pallets", "Total\nPallets"), ("notes", "Notes"),
    ("dry", "Dry"), ("frozen", "Frz"), ("per", "Per"), ("trailer", "TRLR Type"),
)
_SUMMARY_LAST_COLUMN = 19


def _summary_row(
    ws: Worksheet, row: int, entry: _Row, load: _Load, first: bool, shade: PatternFill | None,
    notes_px: float,
) -> None:
    """One line of a block: the store, then on the first line the route's totals."""
    ws.row_dimensions[row].height = brand.row_height(brand.text_lines(entry.note, notes_px))
    border = brand.body_border()

    def put(key, value, *, font=_BODY, align=_align("right", indent=1), fmt=None) -> None:
        _put(ws, _ref(_SUMMARY_COLUMNS, row, key), value, font=font, align=align, fmt=fmt,
             fill=shade, border=border)

    centre = _align("center")
    put("route", load.number if first else None,
        font=brand.font(10, bold=True, color=brand.BLUE), align=centre)
    put("dispatch", load.dispatch if first else None, align=centre, fmt=brand.STAMP_FORMAT)
    put("location", entry.location, align=_align("left", indent=1))
    put("cube", entry.cube, fmt=brand.NUMBER_FORMAT)
    put("weight", entry.weight, fmt=brand.NUMBER_FORMAT)
    put("pallets", entry.pallets, fmt=brand.DECIMAL_FORMAT)
    put("total_cube", load.cube if first else None, font=_BOLD, fmt=brand.NUMBER_FORMAT)
    put("total_weight", load.weight if first else None, font=_BOLD, fmt=brand.NUMBER_FORMAT)
    put("total_pallets", load.pallets if first else None, font=_BOLD, fmt=brand.DECIMAL_FORMAT)
    put("notes", entry.note or None, align=_align(wrap=True, indent=1))
    dry, per, frozen = load.shares if first and load.shares else (None, None, None)
    put("dry", dry, fmt=brand.PERCENT_FORMAT)
    put("frozen", frozen, fmt=brand.PERCENT_FORMAT)
    put("per", per, fmt=brand.PERCENT_FORMAT)
    put("trailer", load.trailers if first else None, align=centre)


def _summary_sheet(
    ws: Worksheet, ctx: _Context, loads: Sequence[_Load], meta: _Meta, suffix: str = "",
) -> int:
    """Writes the sheet and returns its last row."""
    ws.title = _sheet_title(SHEET_SUMMARY, suffix)
    brand.set_widths(ws, _SUMMARY_WIDTHS)
    _fit(ws, "C", "C", [load.number for load in loads] + ["Route"], bold=True, pad=12)
    _fit(ws, "D", "D", ["00/00/0000 00:00"], pad=10)
    _fit(ws, "E", "E", [row.location or "" for load in loads for row in load.rows] + ["Location"])
    _fit(ws, "F", "F", [f"{row.cube:,}" for load in loads for row in load.rows] + ["Cube"])
    _fit(ws, "G", "G", [f"{row.weight:,}" for load in loads for row in load.rows] + ["Weight"])
    _fit(ws, "I", "I", [f"{load.cube:,}" for load in loads] + ["Cube"], bold=True)
    _fit(ws, "J", "K", [f"{load.weight:,}" for load in loads] + ["Weight"], bold=True)
    _fit(ws, "S", "S", [load.trailers for load in loads] + ["TRLR Type"], pad=12)

    for row, height in {1: 8, 2: 30, 3: 14, 4: 22, 5: 16}.items():
        ws.row_dimensions[row].height = height
    _masthead(
        ws, meta, title_range="B2:K2", title="Routed Order Summary", last_col=_SUMMARY_LAST_COLUMN,
        subtitle_range="B5:F5", line_range="G5:S5", chip_range="Q4:S4", line_align="right",
    )
    # The schedule label sits in row 4, ahead of every other text but the title:
    # parse_routed_summary takes the first text it meets as the label.
    _put(ws, "B4:J4", _schedule_label(ctx, loads), font=brand.font(11, bold=True),
         align=_align(indent=1))
    _put(ws, "M4:P4", f"{ctx.site} Batch ID : {ctx.session_id or 'unsaved'}", font=_VALUE,
         align=_align("right", indent=1))

    _header(ws, _SUMMARY_COLUMNS, 7, _SUMMARY_HEADERS)
    notes_px = brand.range_px(ws, 14, 14)
    row = 7
    groups: list[tuple[int, int]] = []
    for index, load in enumerate(loads):
        group_first = row + 1
        if index:
            row += 1
            ws.row_dimensions[row].height = 8
        shade = brand.zebra(index)
        first_row = row + 1
        for position, entry in enumerate(load.rows):
            row += 1
            _summary_row(ws, row, entry, load, position == 0, shade, notes_px)
            if entry.location is None and position:
                ws.merge_cells(f"E{row - 1}:E{row}")
        if row > first_row:
            ws.merge_cells(f"C{first_row}:C{row}")
            ws.merge_cells(f"D{first_row}:D{row}")
        groups.append((group_first, row))

    brand.prepare_sheet(ws, brand.BRIGHT_BLUE, freeze="A8")
    brand.page_setup(ws, title=_named("Routed Order Summary", suffix), status=meta.status,
                     generated=meta.generated, last_col=_SUMMARY_LAST_COLUMN, last_row=max(row, 7),
                     header_row=7)
    brand.page_breaks(
        ws, groups, last_col=_SUMMARY_LAST_COLUMN,
        start_used=sum(brand.row_points(ws, number) for number in range(1, 8)),
        repeat_height=brand.row_points(ws, 7),
    )
    return row


# --------------------------------------------------------------------------- #
# Sheet 3: Daily Routing Summary
# --------------------------------------------------------------------------- #

# the legacy router's columns and header texts, then Copilot's COST USD (a bright blue header).
_DAILY_HEADERS = (
    ("group", "Rte Grp"), ("trailer", "Trailer"), ("hidden", "Hidden Trips"), ("trips", "Shown Trips"),
    ("stops", "Stops"), ("miles", "Miles"), ("hours", "Hours"), ("weight", "Weight"),
    ("cases", "Cases"), ("pallets", "Pal."), ("cube", "Cube"), ("stops_trip", "Stops/ Trip"),
    ("miles_trip", "Miles/ Trip"), ("hours_trip", "Hours/ Trip"), ("weight_trip", "Weight/ Trip"),
    ("cases_trip", "Cases/ Trip"), ("cube_trip", "Cube/ Trip"), ("weight_mile", "Weight/ Mile"),
    ("cost", "COST USD"),
)
_DAILY_COLUMNS = {
    key: (letter, letter) for (key, _), letter in zip(_DAILY_HEADERS, "BCDEFGHIJKLMNOPQRST")
}
_DAILY_WIDTHS = {
    "A": 14.0, "B": 9.0, "C": 9.0, "D": 9.5, "E": 9.5, "F": 8.5, "G": 11.5, "H": 9.5, "I": 12.5,
    "J": 10.0, "K": 8.5, "L": 10.5, "M": 9.0, "N": 10.0, "O": 9.0, "P": 11.5, "Q": 10.0, "R": 10.0,
    "S": 10.0, "T": 12.0,
}
_DAILY_ADDED = ("cost",)
_DAILY_LAST_COLUMN = 20
_DAILY_HEADER_ROW = 9
_DAILY_NOTE = (
    "Each load is filed under its lead trailer's length, so a 48/28 set is a 48, and a store counts as a stop "
    "once for each trailer it is delivered from, as in the legacy router's Daily Routing Summary. A relayed load is one "
    "trip; its miles and cost are the plan's, with every driver's leg. Hours are the routes' hours as the "
    "manifest shows them. COST USD is Copilot's own: the legacy router's summary carries no cost."
)


def _daily_values(figures: DailyFigures) -> dict[str, tuple[float | None, str]]:
    """The cells of one row by column, each with its number format: the sums, then the legacy router's averages."""
    trips = figures.trips

    def per(value: float | None) -> float | None:
        return value / trips if trips and value is not None else None

    return {
        "trips": (figures.trips, brand.NUMBER_FORMAT),
        "stops": (figures.stops, brand.NUMBER_FORMAT),
        "miles": (figures.miles, brand.DECIMAL_FORMAT),
        "hours": (figures.hours, brand.DECIMAL_FORMAT),
        "weight": (figures.weight, brand.NUMBER_FORMAT),
        "cases": (figures.cases, brand.NUMBER_FORMAT),
        "pallets": (figures.pallets, brand.NUMBER_FORMAT),
        "cube": (figures.cube, brand.NUMBER_FORMAT),
        "stops_trip": (per(figures.stops), brand.DECIMAL_FORMAT),
        "miles_trip": (per(figures.miles), brand.DECIMAL_FORMAT),
        "hours_trip": (per(figures.hours), brand.DECIMAL_FORMAT),
        "weight_trip": (per(figures.weight), brand.NUMBER_FORMAT),
        "cases_trip": (per(figures.cases), brand.NUMBER_FORMAT),
        "cube_trip": (per(figures.cube), brand.NUMBER_FORMAT),
        "weight_mile": (figures.weight / figures.miles if figures.miles else None, brand.DECIMAL_FORMAT),
        "cost": (figures.cost, _FMT_USD),
    }


def _shown(value: float | None, fmt: str) -> str:
    """A cell's number as Excel shows it, to size the column."""
    if value is None:
        return ""
    if fmt == brand.DECIMAL_FORMAT:
        return f"{value:,.1f}"
    return f"${value:,.0f}" if fmt == _FMT_USD else f"{value:,.0f}"


def _daily_line(
    ws: Worksheet, row: int, group: str | None, trailer: int | str, figures: DailyFigures, *,
    shade: PatternFill | None = None, total: bool = False,
) -> None:
    """One line of the table: a lead-trailer length's row or, for ``total``, a group's or the day's total."""
    ws.row_dimensions[row].height = 22 if total else 20
    font = _BOLD if total else _BODY
    fill = brand.fill(brand.TINT) if total else shade
    border = (
        Border(top=Side(style="medium", color=brand.BLUE), bottom=brand.HAIRLINE)
        if total else brand.body_border()
    )

    def put(key, value, *, align=_align("right", indent=1), fmt=None, font=font) -> None:
        _put(ws, _ref(_DAILY_COLUMNS, row, key), value, font=font, align=align, fmt=fmt, fill=fill,
             border=border)

    centre = _align("center")
    if trailer == GRAND_TOTAL_LABEL:
        _put(ws, f"B{row}:C{row}", trailer, font=font, align=_align(indent=1), fill=fill, border=border)
    else:
        put("group", group, align=centre, font=brand.font(10, bold=True, color=brand.BLUE))
        put("trailer", trailer, align=centre, fmt="0")
    put("hidden", None)
    for key, (value, fmt) in _daily_values(figures).items():
        put(key, value, fmt=fmt)


def _daily_sheet(
    ws: Worksheet, site: str, days: Sequence[date], blocks: Sequence[DailyGroup], meta: _Meta,
) -> int:
    """Writes the sheet and returns its last row. ``days`` are the routing days (the legacy router's Start and End
    Date); each route group is its own block of rows, so a day's commodities are never added into one."""
    ws.title = SHEET_DAILY
    brand.set_widths(ws, _DAILY_WIDTHS)
    grand = add_figures([block.total for block in blocks])
    shown = [*(f for block in blocks for f in block.by_trailer.values()), *(b.total for b in blocks), grand]
    for key, header in _DAILY_HEADERS[3:]:
        letter = _DAILY_COLUMNS[key][0]
        cells = [_shown(*_daily_values(figures)[key]) for figures in shown]
        _fit(ws, letter, letter, [*cells, max(header.split(), key=len)], bold=True)

    for row, height in {1: 17, 2: 20, 3: 17, 4: 18, 5: 14, 7: 22, 8: 6}.items():
        ws.row_dimensions[row].height = height
    _masthead(
        ws, meta, title_range="B1:G3", title="DAILY ROUTING SUMMARY", last_col=_DAILY_LAST_COLUMN,
        subtitle_range="B4:G4", line_range="B5:L5", chip_range="R2:T2",
    )
    # the legacy router's line under its title, which the daily parser reads the site and routing days from.
    span = f" - Start Date: {_day_text(min(days))}  End Date: {_day_text(max(days))}" if days else ""
    _put(ws, "B7:L7", f"{site}{span}", font=brand.font(11, bold=True), align=_align(indent=1))

    _header(ws, _DAILY_COLUMNS, _DAILY_HEADER_ROW, _DAILY_HEADERS, _DAILY_ADDED)
    row = _DAILY_HEADER_ROW
    pages: list[tuple[int, int]] = []
    for block in blocks:
        first = row + 1
        for index, (length, figures) in enumerate(block.by_trailer.items()):
            row += 1
            _daily_line(ws, row, block.group, length or "n/a", figures, shade=brand.zebra(index))
        row += 1
        _daily_line(ws, row, block.group, "TOTAL:", block.total, total=True)
        row += 1
        ws.row_dimensions[row].height = 8
        pages.append((first, row))
    row += 1
    _daily_line(ws, row, None, GRAND_TOTAL_LABEL, grand, total=True)
    totals_row = row
    row += 1
    ws.row_dimensions[row].height = brand.row_height(
        brand.text_lines(_DAILY_NOTE, brand.range_px(ws, 2, _DAILY_LAST_COLUMN), size=9), size=9,
    )
    _put(ws, f"B{row}:T{row}", _DAILY_NOTE, font=_NOTE, align=_align(wrap=True, indent=1))
    pages.append((totals_row, row))

    brand.prepare_sheet(ws, brand.DARK_BLUE, freeze=f"A{_DAILY_HEADER_ROW + 1}")
    brand.page_setup(ws, title="Daily Routing Summary", status=meta.status, generated=meta.generated,
                     last_col=_DAILY_LAST_COLUMN, last_row=row, header_row=_DAILY_HEADER_ROW)
    brand.page_breaks(
        ws, pages, last_col=_DAILY_LAST_COLUMN,
        start_used=sum(brand.row_points(ws, number) for number in range(1, _DAILY_HEADER_ROW + 1)),
        repeat_height=brand.row_points(ws, _DAILY_HEADER_ROW),
    )
    return row


# --------------------------------------------------------------------------- #
# Sheet 4: Plan overview
# --------------------------------------------------------------------------- #

_OVERVIEW_WIDTH = 12.5
_OVERVIEW_LOGO_WIDTH = 14.0
_OVERVIEW_CHECKS_WIDTH = 18.0
_OVERVIEW_COLUMNS = {
    "route": ("A", "A"), "equipment": ("B", "B"), "stops": ("C", "C"), "miles": ("D", "D"),
    "hours": ("E", "E"), "weight": ("F", "F"), "cube": ("G", "G"), "weight_use": ("H", "H"),
    "cube_use": ("I", "I"), "cost": ("J", "J"), "checks": ("K", "L"),
}
_OVERVIEW_HEADERS = (
    ("route", "Route"), ("equipment", "Equipment"), ("stops", "Stops"), ("miles", "Miles"),
    ("hours", "Hours"), ("weight", "Weight lb"), ("cube", "Cube"), ("weight_use", "Weight use"),
    ("cube_use", "Cube use"), ("cost", "Cost USD"), ("checks", "Checks"),
)
_OVERVIEW_LAST_COLUMN = 12
_ABOUT = (
    "RoutedTrips follows the legacy router's ROUTED TRIPS SUMMARY: one row per trip leg, with its route "
    "number, delivery sequence, weight, cube, temperature mix and miles, so it reads beside the "
    "routing SLC and Denver get from Legacy Router. RoutedOrderSummary follows the legacy router's Routed Order "
    "Summary: one block per route, with its stores, cube, weight, pallets, trailer and "
    "temperature mix. DailyRoutingSummary follows the legacy router's Daily Routing Summary: the loads of "
    "each route group by the length of their lead trailer, with trips, stops, miles, hours, "
    "weight, cases, pallets and cube, and a total for the group.",
    "Trip ids start CP- because they are Copilot's, not the legacy router's.",
    "Relay legs follow the legacy router's repeat convention: each leg of a relayed load (for example "
    "7512, 7512R and 7512R1) repeats the whole load's weight, cube and miles, so GRAND TOTAL: "
    "counts a relayed load once per leg. TOTAL, EACH LOAD ONCE: counts each load once. The "
    "DailyRoutingSummary counts a relayed load as one trip.",
    "TRAILER, COPILOT CHECKS and COST USD are Copilot additions to the right of the legacy router's columns. "
    "COPILOT CHECKS names the violations and warnings the plan holds for the route; the full "
    "detail stays in the manifest's Exceptions.",
    DISCLAIMER,
)


def _readiness_text(result: OptimizationResult) -> str:
    readiness = result.readiness
    status = _STATUS_TEXT.get(readiness.status, readiness.status)
    if readiness.release_ready:
        return f"{status} - no open violation checks"
    if readiness.status == "action_required":
        detail = (
            f"{_plural(readiness.violation_checks, 'violation check')} open on "
            f"{_plural(len(readiness.action_route_ids), 'route')}"
        )
    elif readiness.status == "confirmation_required":
        detail = f"{_plural(len(readiness.provisional_relay_route_ids), 'provisional relay route')} to confirm"
    else:
        detail = f"{_plural(len(readiness.relay_artifact_route_ids), 'relay route')} need driver legs"
    return f"Draft - {status}: {detail}"


def _cost_center_name(name: str) -> str:
    return name.upper() if len(name) <= 3 else name.title()


def _plan_details(
    result: OptimizationResult, ctx: _Context, loads: Sequence[_Load], meta: _Meta,
    distance_source: str | None, planning_inputs: Sequence[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    relayed = sum(1 for load in loads if len(load.legs) > 1)
    legs = sum(len(load.legs) for load in loads)
    center = result.cost_center or ("slc" if result.cost_model == "legacy" else None)
    cost = f"{'Per-minute' if result.cost_model == 'per_minute' else 'Legacy'} model" + (
        f", cost center {_cost_center_name(center)}" if center else ""
    )
    details = [
        ("DC and site", f"{ctx.dc} - {ctx.site}"),
        ("Routing day (Start Date)", _day_text(ctx.dispatch_date) if ctx.dispatch_date else "Not recorded"),
        ("Delivery date(s)", ", ".join(_day_text(day) for day in ctx.delivery_dates) or "Not recorded"),
        ("Session id", ctx.session_id or "Not saved"),
        ("Generated (UTC)", meta.generated),
        ("Readiness", _readiness_text(result)),
        ("Loads and trip legs", f"{_plural(len(loads), 'load')}, {_plural(legs, 'trip leg')} ({relayed} relayed)"),
        ("Commodity mixing", (
            "Open co-mingling (combo list retained, not applied)"
            if result.commodity_mixing_policy == "open" else "Store-specific combo list"
        )),
        ("Cost model", cost),
    ]
    if distance_source:
        details.append(("Distance source", distance_source))
    details.extend(planning_inputs or ())
    return details


def _kpi_text(value, fmt: str | None) -> str:
    """The card's number as Excel shows it, to size the type."""
    if fmt == brand.PERCENT_FORMAT:
        return f"{value:.0%}"
    if fmt == _FMT_USD:
        return f"${value:,.0f}"
    if fmt == brand.NUMBER_FORMAT:
        return f"{value:,.0f}"
    return str(value)


def _kpi_cards(
    ws: Worksheet, row: int, result: OptimizationResult,
) -> None:
    violations = result.readiness.violation_checks
    warnings = sum(1 for finding in result.exceptions if finding.severity == "WARNING")
    if violations:
        state = brand.RED
    elif warnings:
        state = brand.AMBER
    else:
        state = brand.GREEN
    cards = (
        ("Routes (loads)", result.total_routes, brand.NUMBER_FORMAT, brand.BLUE),
        ("Miles", result.total_miles, brand.NUMBER_FORMAT, brand.BLUE),
        ("Cost (USD)", result.total_cost_usd, _FMT_USD, brand.BLUE),
        ("Average weight use", result.average_weight_utilization, brand.PERCENT_FORMAT, brand.BLUE),
        ("Average cube use", result.average_cube_utilization, brand.PERCENT_FORMAT, brand.BLUE),
        ("Checks (violations / warnings)", f"{violations} / {warnings}", None, state),
    )
    _draw_cards(ws, row, cards)


def _draw_cards(
    ws: Worksheet, row: int, cards: Sequence[tuple[str, object, str | None, str]],
) -> None:
    """Up to six (label, value, number format, colour) cards across the overview's twelve columns."""
    ws.row_dimensions[row].height = 40
    ws.row_dimensions[row + 1].height = 20
    gutter = Side(style="thick", color=brand.WHITE)
    tint = brand.fill(brand.TINT)
    for index, (label, value, fmt, color) in enumerate(cards):
        first = get_column_letter(index * 2 + 1)
        last = get_column_letter(index * 2 + 2)
        # A number is never wrapped or spilled, so a long one gets smaller type.
        room = brand.range_px(ws, index * 2 + 1, index * 2 + 2) - 16
        text = _kpi_text(value, fmt)
        size = next((s for s in (22, 20, 18, 16, 14) if brand.text_px(text, s, True) <= room), 12)
        top = Border(top=Side(style="thick", color=color), left=gutter, right=gutter)
        _put(ws, f"{first}{row}:{last}{row}", value, font=brand.font(size, bold=True, color=color),
             align=_align("center"), fmt=fmt, fill=tint, border=top)
        _put(ws, f"{first}{row + 1}:{last}{row + 1}", label, font=brand.font(9, color=brand.MUTED),
             align=_align("center"), fill=tint, border=Border(left=gutter, right=gutter))


def _section(ws: Worksheet, row: int, text: str) -> None:
    ws.row_dimensions[row].height = 24
    _put(ws, f"A{row}:L{row}", text, font=brand.font(12, bold=True, color=brand.DARK_BLUE),
         align=_align(), border=Border(bottom=Side(style="thin", color=brand.BLUE)))


def _overview_widths() -> dict[str, float]:
    widths = {get_column_letter(i): _OVERVIEW_WIDTH for i in range(1, 11)}
    widths.update({"A": _OVERVIEW_LOGO_WIDTH, "K": _OVERVIEW_CHECKS_WIDTH, "L": _OVERVIEW_CHECKS_WIDTH})
    return widths


def _about(ws: Worksheet, row: int, paragraphs: Sequence[str], meta: _Meta) -> int:
    """The "About this file" section from ``row``; the last paragraph, the disclaimer, is bold and
    tinted amber on a draft. Returns the last row written."""
    _section(ws, row, "About this file")
    width = brand.range_px(ws, 1, 12)
    for index, paragraph in enumerate(paragraphs):
        row += 1
        closing = index == len(paragraphs) - 1
        ws.row_dimensions[row].height = brand.row_height(
            brand.text_lines(paragraph, width, bold=closing), minimum=22,
        )
        _put(
            ws, f"A{row}:L{row}", paragraph, font=_BOLD if closing else _BODY,
            align=_align(wrap=True, indent=1),
            fill=brand.fill(brand.AMBER_TINT if meta.draft else brand.TINT) if closing else None,
            border=Border(bottom=brand.HAIRLINE),
        )
    return row


def _overview_sheet(
    ws: Worksheet, ctx: _Context, loads: Sequence[_Load], result: OptimizationResult,
    meta: _Meta, distance_source: str | None, planning_inputs: Sequence[tuple[str, str]] | None = None,
) -> int:
    ws.title = SHEET_OVERVIEW
    brand.set_widths(ws, _overview_widths())
    for row, height in {1: 17, 2: 20, 3: 17, 4: 18, 5: 14}.items():
        ws.row_dimensions[row].height = height
    _masthead(
        ws, meta, title_range="B1:H3", title="Routed trips summary", last_col=_OVERVIEW_LAST_COLUMN,
        subtitle_range="B4:H4", line_range="B5:J5", chip_range="K2:L2",
    )
    ws.row_dimensions[7].height = 16
    _kpi_cards(ws, 8, result)
    ws.row_dimensions[10].height = 12

    row = 11
    _section(ws, row, "Plan details")
    for label, value in _plan_details(result, ctx, loads, meta, distance_source, planning_inputs):
        row += 1
        ws.row_dimensions[row].height = 20
        border = Border(bottom=brand.HAIRLINE)
        _put(ws, f"A{row}:B{row}", label, font=_LABEL, align=_align(indent=1), border=border)
        _put(ws, f"C{row}:L{row}", value, font=_BODY, align=_align(indent=1), border=border)
    row += 2
    ws.row_dimensions[row - 1].height = 12
    row = _about(ws, row, _ABOUT, meta)
    row += 2
    ws.row_dimensions[row - 1].height = 12
    _section(ws, row, "Routes")
    routes_row = row
    row += 1
    header_row = row
    _header(ws, _OVERVIEW_COLUMNS, row, _OVERVIEW_HEADERS)

    first_route = row + 1
    checks_px = brand.range_px(ws, 11, 12)
    figure = _align("right", indent=2)
    for index, load in enumerate(loads):
        row += 1
        route = load.route
        shade = brand.zebra(index)
        border = brand.body_border()
        check_font, check_fill = _check_style(load.check)
        ws.row_dimensions[row].height = brand.row_height(brand.text_lines(load.check.text, checks_px))

        def put(key, value, *, font=_BODY, align=figure, fmt=None, fill=shade) -> None:
            _put(ws, _ref(_OVERVIEW_COLUMNS, row, key), value, font=font, align=align, fmt=fmt,
                 fill=fill, border=border)

        name = f"{load.number}/{load.pup_number}" if load.pup_number else load.number
        put("route", name, font=brand.font(10, bold=True, color=brand.BLUE), align=_align(indent=1))
        put("equipment", load.trailer_label, align=_align(indent=1))
        put("stops", len(route.stops), fmt="0")
        put("miles", route.total_miles, fmt=brand.DECIMAL_FORMAT)
        put("hours", route.total_minutes / 60.0, fmt=brand.DECIMAL_FORMAT)
        put("weight", route.total_weight_lbs, fmt=brand.NUMBER_FORMAT)
        put("cube", route.total_cube, fmt=brand.NUMBER_FORMAT)
        put("weight_use", route.weight_utilization, fmt=brand.PERCENT_FORMAT)
        put("cube_use", route.cube_utilization, fmt=brand.PERCENT_FORMAT)
        put("cost", route.estimated_cost_usd, fmt=brand.NUMBER_FORMAT)
        put("checks", load.check.text, font=check_font, align=_align(wrap=True, indent=1),
            fill=check_fill or shade)
    if loads:
        for column in ("H", "I"):
            ws.conditional_formatting.add(
                f"{column}{first_route}:{column}{row}",
                DataBarRule(start_type="num", start_value=0, end_type="num", end_value=1,
                            color=brand.BRIGHT_BLUE, showValue=True),
            )

    brand.prepare_sheet(ws, brand.RED)
    brand.page_setup(ws, title="Plan overview", status=meta.status, generated=meta.generated,
                     last_col=_OVERVIEW_LAST_COLUMN, last_row=row, header_row=header_row)
    # The route table starts a page of its own unless its first rows fit on this one.
    brand.page_breaks(
        ws, [(routes_row, min(row, header_row + 4))], last_col=_OVERVIEW_LAST_COLUMN,
        start_used=sum(brand.row_points(ws, number) for number in range(1, routes_row)),
    )
    return row


# --------------------------------------------------------------------------- #
# Workbook
# --------------------------------------------------------------------------- #

def _quiet_text_numbers(blob: bytes, ranges: Mapping[str, str]) -> bytes:
    """Mark route numbers and store codes as text on purpose.

    Legacy Router writes them as text, and Excel flags that with a green corner on
    every cell. openpyxl cannot write ``ignoredErrors``, so it goes into the
    worksheet XML ahead of the drawing element, where the schema puts it. A
    workbook that cannot be rewritten is returned as it was: this is cosmetic.
    """
    try:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(
            out, "w", zipfile.ZIP_DEFLATED,
        ) as target:
            for item in source.infolist():
                data = source.read(item.filename)
                sqref = ranges.get(item.filename)
                if sqref and b"<drawing " in data:
                    tag = (
                        f'<ignoredErrors><ignoredError sqref="{sqref}" numberStoredAsText="1"/>'
                        "</ignoredErrors>"
                    ).encode()
                    data = data.replace(b"<drawing ", tag + b"<drawing ", 1)
                target.writestr(item, data)
        return out.getvalue()
    except (OSError, zipfile.BadZipFile, KeyError):
        return blob


def _utc(generated_at: datetime | None) -> datetime:
    """The time a workbook is stamped with, naive and in UTC."""
    when = generated_at or datetime.now(timezone.utc)
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when


def _text_cells(first: int, trips_last: int, summary_last: int) -> dict[str, str]:
    """The route numbers and store codes written as text, by sheet part, for a RoutedTrips sheet (the
    ``first``-th sheet of the workbook) and the RoutedOrderSummary sheet after it."""
    cells = {}
    if trips_last >= 8:
        cells[f"xl/worksheets/sheet{first}.xml"] = f"C8:C{trips_last}"
    if summary_last >= 8:
        cells[f"xl/worksheets/sheet{first + 1}.xml"] = (
            f"C8:C{summary_last} E8:E{summary_last} S8:S{summary_last}"
        )
    return cells


def _save(wb: Workbook, when: datetime, title: str, text_cells: Mapping[str, str]) -> bytes:
    properties = wb.properties
    properties.title = title
    properties.subject = "Agentic Fleet Routing"
    properties.creator = "Agentic Fleet Routing"
    properties.keywords = "routing, Legacy Router, Copilot"
    properties.created = properties.modified = when
    buf = io.BytesIO()
    wb.save(buf)
    return _quiet_text_numbers(buf.getvalue(), text_cells)


def build_routed_trips_xlsx(
    result: OptimizationResult, *,
    session_id: str | None = None,
    relay_result: RelayResult | None = None,
    orders: Sequence[Order] | None = None,
    generated_at: datetime | None = None,
    distance_source: str | None = None,
    planning_inputs: Sequence[tuple[str, str]] | None = None,
) -> bytes:
    """The plan as the legacy router's Routed Trips Summary, Routed Order Summary and Daily Routing Summary,
    with an overview sheet, in the Acme brand.

    ``orders`` are the session's board lines, which give each stop's pallets and
    the route group (RTE GP) a DC's boards carry; without them pallets are left
    empty and the group follows the plan's commodity. ``distance_source`` says
    where the plan's distances came from, when the session knows, and
    ``planning_inputs`` what it was staffed with (relay turns, doubles drivers).
    """
    when = _utc(generated_at)
    ctx = _context(result, session_id, orders or ())
    loads = _loads(result, ctx, relay_result)
    stamp = when.strftime("%Y-%m-%d %H:%M UTC")
    meta = _Meta(
        draft=not result.readiness.release_ready,
        generated=stamp,
        provenance=f"Session {session_id or 'unsaved'} | generated {stamp} | {ctx.site}",
    )

    wb = Workbook()
    trips_last = _trips_sheet(wb.active, ctx, loads, meta)
    summary_last = _summary_sheet(wb.create_sheet(), ctx, loads, meta)
    _daily_sheet(
        wb.create_sheet(), ctx.site, [ctx.dispatch_date] if ctx.dispatch_date else [],
        daily_summary(loads), meta,
    )
    _overview_sheet(wb.create_sheet(), ctx, loads, result, meta, distance_source, planning_inputs)
    return _save(wb, when, "Routed trips summary", _text_cells(1, trips_last, summary_last))


# --------------------------------------------------------------------------- #
# The day report: a delivery day's sessions in one workbook
# --------------------------------------------------------------------------- #

class DayReportError(ValueError):
    """The sessions chosen cannot make one day's report; the message says why."""


@dataclass(frozen=True)
class DayPlan:
    """A routing session as the session store holds it."""
    session_id: str
    result: OptimizationResult
    relay_result: RelayResult | None = None
    orders: Sequence[Order] | None = None


@dataclass(frozen=True)
class DaySession:
    """One routing session of a delivery day, read once for the checks, the report and the comparison."""
    plan: DayPlan
    context: _Context
    loads: tuple[_Load, ...]
    summary: tuple[DailyGroup, ...]
    groups: tuple[str, ...]

    @property
    def session_id(self) -> str:
        return self.plan.session_id

    @property
    def release_ready(self) -> bool:
        return self.plan.result.readiness.release_ready

    @property
    def commodity(self) -> str:
        return " + ".join(group_name(group) for group in self.groups)

    @property
    def hours(self) -> float:
        return sum(load.route.total_minutes for load in self.loads) / 60.0


def day_session(plan: DayPlan) -> DaySession:
    ctx = _context(plan.result, plan.session_id, plan.orders or ())
    loads = _loads(plan.result, ctx, plan.relay_result)
    summary = daily_summary(loads)
    # A plan with no routes still belongs to the route group its run was for.
    groups = tuple(block.group for block in summary) or (
        ctx.session_groups or (_COMMODITY_GROUPS.get(ctx.run_commodity or "", "FSH"),)
    )
    return DaySession(plan, ctx, tuple(loads), tuple(summary), groups)


def check_day(sessions: Sequence[DaySession]) -> None:
    """Raise :class:`DayReportError` unless the sessions can share one day's report: from one to
    ``MAX_DAY_SESSIONS`` of them, one DC, a delivery day in common, and no route group planned twice."""
    if not sessions:
        raise DayReportError("Choose at least one routing session for the day report.")
    if len(sessions) > MAX_DAY_SESSIONS:
        raise DayReportError(
            f"A day report holds at most {MAX_DAY_SESSIONS} sessions, one for each route group; "
            f"{len(sessions)} were chosen."
        )
    centres = sorted({session.context.dc for session in sessions})
    if len(centres) > 1:
        raise DayReportError(
            f"These sessions are for different distribution centers ({', '.join(centres)}); "
            "a day report covers one."
        )
    holder: dict[str, str] = {}
    for session in sessions:
        for group in session.groups:
            if group in holder:
                raise DayReportError(
                    f"Sessions {holder[group][:8]} and {session.session_id[:8]} both plan the {group} "
                    f"route group ({group_name(group)}). A day report lists each commodity once: "
                    "choose one of them."
                )
            holder[group] = session.session_id
    days = [set(session.context.delivery_dates) for session in sessions]
    if all(days) and not set.intersection(*days):
        named = "; ".join(
            f"{session.session_id[:8]} ({'+'.join(session.groups)}) delivers "
            f"{', '.join(_day_text(day) for day in sorted(day_set))}"
            for session, day_set in zip(sessions, days)
        )
        raise DayReportError(f"These sessions are for different delivery days: {named}.")


_DAY_COLUMNS = {
    "group": ("A", "A"), "commodity": ("B", "B"), "session": ("C", "C"), "delivery": ("D", "D"),
    "routing": ("E", "E"), "routes": ("F", "F"), "miles": ("G", "G"), "hours": ("H", "H"),
    "cost": ("I", "I"), "readiness": ("J", "L"),
}
_DAY_HEADERS = (
    ("group", "Route group"), ("commodity", "Commodity"), ("session", "Session"),
    ("delivery", "Delivery date"), ("routing", "Routing day"), ("routes", "Routes"),
    ("miles", "Miles"), ("hours", "Hours"), ("cost", "Cost USD"), ("readiness", "Readiness"),
)
_DAY_ABOUT = (
    "DailyRoutingSummary follows the legacy router's Daily Routing Summary with each route group (commodity) in "
    "its own block of rows by lead-trailer length, a total for the group and a GRAND TOTAL that adds the "
    "blocks up. Each session's RoutedTrips and RoutedOrderSummary sheets follow the legacy router's layouts and are "
    "named by route group: no commodity is merged into another's.",
    "Routes, miles, hours and cost are each session's own totals as the app shows them. COST USD is "
    "Copilot's; the legacy router's reports carry no cost. One session that is not release ready makes the whole "
    "workbook a draft.",
    DISCLAIMER,
)


def _day_overview_sheet(ws: Worksheet, sessions: Sequence[DaySession], meta: _Meta) -> int:
    """The Day overview: a card row, one line for each session and the day's totals."""
    ws.title = SHEET_DAY_OVERVIEW
    brand.set_widths(ws, _overview_widths())
    rows = [
        {
            "group": " + ".join(session.groups),
            "commodity": session.commodity,
            "session": session.session_id,
            "delivery": ", ".join(_day_text(day) for day in session.context.delivery_dates) or "Not recorded",
            "routing": (
                _day_text(session.context.dispatch_date) if session.context.dispatch_date else "Not recorded"
            ),
            "routes": session.plan.result.total_routes,
            "miles": session.plan.result.total_miles,
            "hours": session.hours,
            "cost": session.plan.result.total_cost_usd,
            "readiness": _readiness_text(session.plan.result),
        }
        for session in sessions
    ]
    totals = {key: sum(row[key] for row in rows) for key in ("routes", "miles", "hours", "cost")}
    ready = sum(1 for session in sessions if session.release_ready)
    _fit(ws, "C", "C", [row["session"] for row in rows] + ["Session"], bold=True)
    for key, letter in (("delivery", "D"), ("routing", "E")):
        _fit(ws, letter, letter, [row[key] for row in rows] + [dict(_DAY_HEADERS)[key]])

    for row, height in {1: 17, 2: 20, 3: 17, 4: 18, 5: 14}.items():
        ws.row_dimensions[row].height = height
    _masthead(
        ws, meta, title_range="B1:H3", title="Day report", last_col=_OVERVIEW_LAST_COLUMN,
        subtitle_range="B4:H4", line_range="B5:J5", chip_range="K2:L2",
    )
    ws.row_dimensions[7].height = 16
    _draw_cards(ws, 8, (
        ("Sessions", len(sessions), brand.NUMBER_FORMAT, brand.BLUE),
        ("Routes (loads)", totals["routes"], brand.NUMBER_FORMAT, brand.BLUE),
        ("Miles", totals["miles"], brand.NUMBER_FORMAT, brand.BLUE),
        ("Hours", totals["hours"], brand.NUMBER_FORMAT, brand.BLUE),
        ("Cost (USD)", totals["cost"], _FMT_USD, brand.BLUE),
        ("Release ready", f"{ready} of {len(sessions)}", None,
         brand.GREEN if ready == len(sessions) else brand.AMBER),
    ))
    ws.row_dimensions[10].height = 12

    row = 11
    _section(ws, row, "Sessions")
    row += 1
    header_row = row
    _header(ws, _DAY_COLUMNS, row, _DAY_HEADERS)
    readiness_px = brand.range_px(ws, 10, 12)
    figure = _align("right", indent=2)
    for index, line in enumerate(rows):
        row += 1
        shade = brand.zebra(index)
        border = brand.body_border()
        ws.row_dimensions[row].height = brand.row_height(brand.text_lines(line["readiness"], readiness_px))
        draft = not sessions[index].release_ready

        def put(key, value, *, font=_BODY, align=_align(indent=1), fmt=None, fill=shade) -> None:
            _put(ws, _ref(_DAY_COLUMNS, row, key), value, font=font, align=align, fmt=fmt, fill=fill,
                 border=border)

        put("group", line["group"], font=brand.font(10, bold=True, color=brand.BLUE))
        put("commodity", line["commodity"])
        put("session", line["session"], font=_BOLD)
        put("delivery", line["delivery"])
        put("routing", line["routing"])
        put("routes", line["routes"], align=figure, fmt="0")
        put("miles", line["miles"], align=figure, fmt=brand.DECIMAL_FORMAT)
        put("hours", line["hours"], align=figure, fmt=brand.DECIMAL_FORMAT)
        put("cost", line["cost"], align=figure, fmt=brand.NUMBER_FORMAT)
        put("readiness", line["readiness"], align=_align(wrap=True, indent=1),
            font=brand.font(10, color=brand.AMBER) if draft else brand.font(10, bold=True, color=brand.GREEN),
            fill=brand.fill(brand.AMBER_TINT) if draft else shade)
    row += 1
    ws.row_dimensions[row].height = 22
    band = brand.fill(brand.TINT)
    rule = Border(top=Side(style="medium", color=brand.BLUE), bottom=brand.HAIRLINE)
    _put(ws, f"A{row}:E{row}", "Day total", font=_BOLD, align=_align(indent=1), fill=band, border=rule)
    for key, fmt in (("routes", "0"), ("miles", brand.DECIMAL_FORMAT), ("hours", brand.DECIMAL_FORMAT),
                     ("cost", brand.NUMBER_FORMAT)):
        _put(ws, _ref(_DAY_COLUMNS, row, key), totals[key], font=_BOLD, align=figure, fmt=fmt, fill=band,
             border=rule)
    _put(ws, _ref(_DAY_COLUMNS, row, "readiness"),
         "All sessions release ready" if ready == len(sessions)
         else f"Draft - {len(sessions) - ready} of {len(sessions)} sessions not release ready",
         font=_BOLD, align=_align(indent=1), fill=band, border=rule)

    row += 2
    ws.row_dimensions[row - 1].height = 12
    row = _about(ws, row, _DAY_ABOUT, meta)
    brand.prepare_sheet(ws, brand.RED)
    brand.page_setup(ws, title="Day overview", status=meta.status, generated=meta.generated,
                     last_col=_OVERVIEW_LAST_COLUMN, last_row=row, header_row=header_row)
    return row


def build_day_report_xlsx(
    sessions: Sequence[DaySession], *, generated_at: datetime | None = None,
) -> bytes:
    """One workbook for a delivery day: the DailyRoutingSummary with a block for each route group, a Day
    overview, and each session's own RoutedTrips and RoutedOrderSummary sheets, named by route group.

    Each commodity stays on its own sheets and in its own block, never merged into another's, so the
    figures a router checks against the legacy router's report are the plan's. One session that is not release
    ready makes every sheet a draft. Raises :class:`DayReportError` for sessions that cannot share a day.
    """
    check_day(sessions)
    when = _utc(generated_at)
    stamp = when.strftime("%Y-%m-%d %H:%M UTC")
    ordered = sorted(sessions, key=lambda session: min(group_order(group) for group in session.groups))
    site = ordered[0].context.site
    delivery = sorted({day for session in ordered for day in session.context.delivery_dates})
    routing = sorted({s.context.dispatch_date for s in ordered if s.context.dispatch_date})
    draft = not all(session.release_ready for session in ordered)
    named = ", ".join(f"{'+'.join(session.groups)} {session.session_id[:8]}" for session in ordered)
    meta = _Meta(
        draft=draft,
        generated=stamp,
        provenance=(
            f"Delivery day {', '.join(_day_text(day) for day in delivery) or 'not recorded'} | "
            f"{_plural(len(ordered), 'session')}: {named} | generated {stamp} | {site}"
        ),
    )

    wb = Workbook()
    blocks = sorted((block for s in ordered for block in s.summary), key=lambda b: group_order(b.group))
    _daily_sheet(wb.active, site, routing, blocks, meta)
    _day_overview_sheet(wb.create_sheet(), ordered, meta)
    text_cells: dict[str, str] = {}
    for session in ordered:
        own = _Meta(
            draft=draft,
            generated=stamp,
            provenance=f"Session {session.session_id} | {session.commodity} | generated {stamp} | {site}",
        )
        suffix = "+".join(session.groups)
        number = len(wb.worksheets) + 1
        trips_last = _trips_sheet(wb.create_sheet(), session.context, session.loads, own, suffix)
        summary_last = _summary_sheet(wb.create_sheet(), session.context, session.loads, own, suffix)
        text_cells.update(_text_cells(number, trips_last, summary_last))
    return _save(wb, when, "Routed trips day report", text_cells)
