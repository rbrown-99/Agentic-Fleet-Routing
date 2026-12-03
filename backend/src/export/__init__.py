"""Export helpers — turn an OptimizationResult into dispatcher-friendly artifacts.

Four artifacts today:

* ``build_manifest_xlsx``        — single workbook, one sheet per route plus a
                                   "Summary" sheet and an "Exceptions" sheet.
                                   Excel is the dispatcher's home turf.

* ``build_driver_sheet_pdf``     — one PDF per route, formatted the way a
                                   transportation desk hands the plan to a
                                   driver: cover info, stop sequence with
                                   arrival/depart times, weight/cube, notes.
                                   The relay driver sheets
                                   (``build_relay_plan_pdf``,
                                   ``build_relay_leg_pdf``) are the same
                                   family; all wear the Acme brand
                                   (see ``brand_pdf``).

* ``build_driver_schedule_xlsx`` — per-route XLSX that mirrors the customer's
                                   "Driver Schedule.xlsx" template (Fresh /
                                   Frozen / Grocery three-block layout) so a
                                   dispatcher can email the driver a familiar
                                   sheet for their route.

* ``build_exceptions_xlsx``      — focused single-sheet variant of just the
                                   validator findings, useful for floor walks.

Source of truth is :class:`OptimizationResult`. Both sample and uploaded runs
produce identical structures, so the same exporter works for either.

The workbooks wear the Acme look through ``brand_xlsx`` (logo masthead,
brand bar, blue headers, print setup, built on ``branding``). The builders here
write the values and the layout; the styling moves and changes no cell value.
"""
from __future__ import annotations

import io
import logging
from collections.abc import Sequence
from datetime import datetime, time, timezone
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XlsxImage
from openpyxl.utils import get_column_letter
from reportlab.platypus import PageBreak, Paragraph, Spacer

from ..models import OptimizationResult, RelayLeg, RelayPlan, RelayResult, Route
from . import brand_pdf as bp
from .route_map import fetch_route_static_map_png
from . import brand_xlsx as xl

log = logging.getLogger("export")


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def _hhmm(minutes_from_midnight: float | None) -> str:
    if minutes_from_midnight is None:
        return ""
    m = int(round(minutes_from_midnight))
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"


def _tour_path_codes(tour) -> list[str]:
    """Stores a relay tour drives to: those delivered on the way are
    left out, though the trailer still carries their freight."""
    on_the_way = set(getattr(tour, "en_route_codes", None) or ())
    return [stop.location_code for stop in tour.stops if stop.location_code not in on_the_way]


def _route_severity_summary(result: OptimizationResult, route_id: str) -> dict[str, int]:
    counts = {"VIOLATION": 0, "WARNING": 0, "INFO": 0}
    for e in result.exceptions:
        if e.route_id == route_id and e.severity in counts:
            counts[e.severity] += 1
    return counts


def _embed_route_map(
    ws,
    route: Route,
    *,
    anchor_cell: str,
    width: int = 720,
    height: int = 360,
) -> bool:
    """Drop an Azure Maps Static Image PNG into the worksheet at ``anchor_cell``.

    Returns ``True`` if the image was embedded, ``False`` otherwise
    (no key, no coords, fetch failed, Pillow missing). All failures are
    swallowed — the workbook still builds.
    """
    png = fetch_route_static_map_png(route, width=width, height=height)
    if not png:
        return False
    try:
        img = XlsxImage(io.BytesIO(png))
        # openpyxl draws bitmaps at the source DPI; force the on-sheet
        # display dimensions so the cell anchor + workbook page-fit stay
        # predictable across exports.
        img.width = width
        img.height = height
        ws.add_image(img, anchor_cell)
        return True
    except Exception as exc:
        # Pillow ImportError, malformed PNG, etc. — log + skip silently.
        log.warning(
            "embed_route_map failed route=%s anchor=%s err=%s",
            route.route_id, anchor_cell, exc,
        )
        return False


# --------------------------------------------------------------------------- #
# Manifest workbook
# --------------------------------------------------------------------------- #

def _summary_sheet(wb: Workbook, result: OptimizationResult, *,
                   scenario: str | None, session_id: str | None,
                   planning_inputs: Sequence[tuple[str, str]] | None = None) -> None:
    ws = wb.active
    ws.title = "Summary"

    ws["A1"] = "Agentic Fleet Routing — Dispatch Manifest"
    ws["A2"] = f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    if scenario:
        ws["A3"] = f"Scenario: {scenario}"
    if session_id:
        ws["A4"] = f"Session: {session_id}"
    policy = getattr(result, "commodity_mixing_policy", "bulkhead")
    ws["A5"] = "Commodity mixing: " + (
        "Open co-mingling (combo list retained, not applied)"
        if policy == "open" else "Store-specific combo list"
    )

    # KPI block
    kpi_row = 6
    ws.cell(row=kpi_row, column=1, value="KPI")
    ws.cell(row=kpi_row, column=2, value="Value")
    rows = [
        ("Total routes",            result.total_routes),
        ("Total miles",             f"{result.total_miles:,.0f}"),
        ("Total cost (USD)",        f"${result.total_cost_usd:,.0f}"),
        ("Cost model",              getattr(result, "cost_model", "legacy")),
        ("Cost center",             getattr(result, "cost_center", None) or "Legacy SLC"),
        ("Avg weight utilization",  f"{result.average_weight_utilization*100:.0f}%"),
        ("Avg cube utilization",    f"{result.average_cube_utilization*100:.0f}%"),
        ("Naive baseline cost (one truck per store)", f"${result.naive_baseline.total_cost_usd:,.0f}"),
        ("Savings vs naive baseline", f"${result.savings_usd:,.0f}  ({result.savings_percent:.1f}%)"),
        ("True splits",             len(result.splits)),
        ("Multi-temp deliveries",   len(result.multi_temp_deliveries)),
        ("Exceptions (V/W/I)",
            f"{sum(1 for e in result.exceptions if e.severity=='VIOLATION')} / "
            f"{sum(1 for e in result.exceptions if e.severity=='WARNING')} / "
            f"{sum(1 for e in result.exceptions if e.severity=='INFO')}"),
    ]
    depot = getattr(result, "depot", None)
    rows.extend([
        ("Origin DC", f"{depot.location_code} - {depot.location_name}" if depot else "Not recorded in this saved result"),
        ("DC latitude, longitude", f"{depot.latitude:.6f}, {depot.longitude:.6f}" if depot else "Re-upload and optimize a new session"),
    ])
    # What the plan was staffed with (relay turns, doubles drivers), so two plans can be compared like for like.
    rows.extend(planning_inputs or [])
    dc = getattr(result, "dc_context", None)
    if dc is not None:
        rows.append(("Distribution center", f"{dc.label} ({dc.dc_code}) · {dc.program}"))
        session = dc.routing_session
        if session is not None:
            rows.append((
                "Routing session",
                f"{session.label} · dispatch {session.dispatch_date} ({session.weekday}) · "
                f"departures {session.dispatch_window[0]}-{session.dispatch_window[1]}",
            ))
        if dc.dry_trailer_limit is not None:
            rows.append(("Dry 53' trailers", f"{dc.dry_trailers_used or 0} of {dc.dry_trailer_limit}"))
        if dc.multi_temp_trailer_limit is not None:
            rows.append((
                "Multi-temp trailers",
                f"{dc.multi_temp_trailers_used or 0} of {dc.multi_temp_trailer_limit}",
            ))
    for i, (k, v) in enumerate(rows, start=kpi_row + 1):
        ws.cell(row=i, column=1, value=k)
        ws.cell(row=i, column=2, value=v)

    # Routes table
    rt_row = kpi_row + len(rows) + 3
    ws.cell(row=rt_row, column=1, value="ROUTE")
    numbered = any(getattr(r, "route_number", None) for r in result.routes)
    offset = 1 if numbered else 0
    headers = (["Route #"] if numbered else []) + [
               "Route ID", "Trailer", "Temp Group", "Stops", "Miles", "Hours",
               "Weight lb", "Cube", "Wt %", "Cube %", "Cost USD",
               "On-time", "States", "Violations"]
    for i, h in enumerate(headers, start=1):
        ws.cell(row=rt_row + 1, column=i, value=h)

    for i, r in enumerate(result.routes, start=rt_row + 2):
        viol = _route_severity_summary(result, r.route_id)["VIOLATION"]
        if numbered:
            ws.cell(row=i, column=1, value=_route_number_cell(r))
        ws.cell(row=i, column=offset + 1, value=r.route_id)
        body = (getattr(r, "trailer_body", None) or "").replace("_", "-")
        ws.cell(row=i, column=offset + 2, value=f"{r.trailer_config} {body}" if body else r.trailer_config)
        ws.cell(row=i, column=offset + 3, value=r.temperature_group)
        ws.cell(row=i, column=offset + 4, value=len(r.stops))
        ws.cell(row=i, column=offset + 5, value=round(r.total_miles, 1))
        ws.cell(row=i, column=offset + 6, value=round(r.total_minutes / 60.0, 1))
        ws.cell(row=i, column=offset + 7, value=round(r.total_weight_lbs, 0))
        ws.cell(row=i, column=offset + 8, value=round(r.total_cube, 1))
        ws.cell(row=i, column=offset + 9, value=f"{r.weight_utilization*100:.0f}%")
        ws.cell(row=i, column=offset + 10, value=f"{r.cube_utilization*100:.0f}%")
        ws.cell(row=i, column=offset + 11, value=round(r.estimated_cost_usd, 0))
        ws.cell(row=i, column=offset + 12, value="✓" if r.on_time else "✗")
        ws.cell(row=i, column=offset + 13, value=",".join(r.states_traversed))
        ws.cell(row=i, column=offset + 14, value=viol)

    xl.style_summary(
        ws, last_col=len(headers), kpi_row=kpi_row, kpi_rows=len(rows), label_row=rt_row,
        header_row=rt_row + 1, routes=len(result.routes),
    )


def _route_numbers(route: Route) -> str:
    """"7514", or "7514/7515" for a set: lead then pup."""
    number = getattr(route, "route_number", None) or ""
    pup = getattr(route, "pup_route_number", None)
    return f"{number}/{pup}" if number and pup else number


def _route_number_cell(route: Route) -> str:
    """Summary cell: the trailers' numbers, then each relay leg's number."""
    legs = getattr(route, "relay_route_numbers", None) or []
    if len(legs) > 1:
        joined = " / ".join(legs)
        pup = getattr(route, "pup_route_number", None)
        return f"{route.route_number}/{pup} (legs {joined})" if pup and route.route_number else joined
    return _route_numbers(route)


def _route_label(route: Route) -> str:
    """Route number first when the plan has one, with the internal id after."""
    number = _route_numbers(route)
    return f"{number} ({route.route_id})" if number else route.route_id


def _trailer_loads_sheet(wb: Workbook, result: OptimizationResult) -> None:
    """Each trailer of a set under its own route number, for WMS."""
    routes = [route for route in result.routes if getattr(route, "trailer_loads", None)]
    if not routes:
        return
    ws = wb.create_sheet(title="Trailer Loads")
    headers = [
        "Trailer route #", "Lead / pup", "Route ID", "Trailer", "Store", "Store name",
        "Order ID", "Commodity", "Cases", "Weight lb", "Cube", "Share of line",
        "Store on both trailers",
    ]
    for index, header in enumerate(headers, start=1):
        ws.cell(row=1, column=index, value=header)
    row = 2
    for route in routes:
        for load in route.trailer_loads:
            for stop in load.stops:
                for line in stop.lines:
                    values = [
                        load.route_number or "", load.position.title(), route.route_id,
                        load.trailer_config, stop.location_code, stop.location_name,
                        line.order_id, line.commodity_raw or line.commodity_group,
                        line.cases, round(line.weight_lbs), round(line.cube, 1),
                        f"{line.share * 100:.0f}%", "Yes" if stop.split else "",
                    ]
                    for column, value in enumerate(values, start=1):
                        ws.cell(row=row, column=column, value=value)
                    row += 1
    xl.style_trailer_loads(ws)


def _route_sheet(wb: Workbook, route: Route, result: OptimizationResult) -> None:
    title = route.route_id
    ws = wb.create_sheet(title=title[:31])  # Excel sheet name limit

    ws["A1"] = f"Route {_route_label(route)}"
    ws["A2"] = (
        f"Trailer {route.trailer_config} · Temp {route.temperature_group} · "
        f"States {','.join(route.states_traversed) or '—'}"
    )

    ws["A4"] = "Stops";        ws["B4"] = len(route.stops)
    ws["A5"] = "Miles";        ws["B5"] = round(route.total_miles, 1)
    ws["A6"] = "Hours";        ws["B6"] = round(route.total_minutes / 60.0, 1)
    ws["A7"] = "Weight lb";    ws["B7"] = round(route.total_weight_lbs)
    ws["A8"] = "Cube";         ws["B8"] = round(route.total_cube, 1)
    ws["A9"] = "Wt util";      ws["B9"] = f"{route.weight_utilization*100:.0f}%"
    ws["A10"] = "Cube util";   ws["B10"] = f"{route.cube_utilization*100:.0f}%"
    ws["A11"] = "Cost USD";    ws["B11"] = round(route.estimated_cost_usd)

    # Stop table
    hdr = 13
    headers = ["Seq", "Store", "Location", "Arrive", "Depart", "Weight lb",
               "Cube", "Cases", "On-time", "Order IDs"]
    for i, h in enumerate(headers, start=1):
        ws.cell(row=hdr, column=i, value=h)

    for i, s in enumerate(route.stops, start=hdr + 1):
        ws.cell(row=i, column=1, value=s.sequence)
        ws.cell(row=i, column=2, value=s.location_code)
        ws.cell(row=i, column=3, value=s.location_name)
        ws.cell(row=i, column=4, value=_hhmm(s.arrival_minutes_from_start))
        ws.cell(row=i, column=5, value=_hhmm(s.departure_minutes_from_start))
        ws.cell(row=i, column=6, value=round(s.weight_delivered_lbs))
        ws.cell(row=i, column=7, value=round(s.cube_delivered, 1))
        ws.cell(row=i, column=8, value=", ".join(str(o) for o in (s.order_ids or [])[:6]))

    # Exceptions for this route
    route_excs = [e for e in result.exceptions if e.route_id == route.route_id]
    start = None
    if route_excs:
        start = hdr + len(route.stops) + 3
        ws.cell(row=start, column=1, value="EXCEPTIONS")
        for j, e in enumerate(route_excs, start=start + 1):
            ws.cell(row=j, column=1, value=e.severity)
            ws.cell(row=j, column=2, value=e.code)
            ws.cell(row=j, column=3, value=e.message)

    # Route preview map — beside the key figures, so it stays clear of the stop
    # table. Best-effort: skipped silently if Azure Maps isn't configured or the
    # call fails.
    _embed_route_map(ws, route, anchor_cell="C4", width=520, height=320)
    severities = {e.severity for e in route_excs}
    xl.style_route_sheet(
        ws, stops=len(route.stops), exceptions_row=start,
        worst="VIOLATION" if "VIOLATION" in severities else "WARNING" if "WARNING" in severities else "",
    )


def _window_misses_sheet(wb: Workbook, result: OptimizationResult) -> None:
    """Every stop that misses its delivery window, worst first.

    Fleet Operations 2026-08-14: "would be cool if we could get a summary report listing
    routes and the amount of time they will miss the window by for on-time.
    This could inform the DC to work with retail to adjust delivery windows."
    Tight-but-made stops are included below the misses so the same sheet shows
    where a small window change would buy room before it becomes a miss.
    """
    ws = wb.create_sheet(title="Window Misses")
    headers = [
        "Route", "Trailer", "Stop", "Store", "Location",
        "Window closes", "Minutes late", "Hours late", "Status",
    ]
    for i, h in enumerate(headers, start=1):
        ws.cell(row=i and 1, column=i, value=h)

    rows: list[tuple] = []
    for route in result.routes:
        for stop in route.stops:
            margin = stop.window_margin_minutes
            if margin is None:
                continue
            if margin < 0:
                status = "MISSES WINDOW"
            elif margin <= 30:
                status = "Tight (under 30 min)"
            else:
                continue
            rows.append((
                route.route_id,
                route.trailer_config,
                stop.sequence,
                stop.location_code,
                stop.location_name or "",
                stop.window_close.strftime("%H:%M") if getattr(stop, "window_close", None) else "",
                round(-margin, 1) if margin < 0 else 0.0,
                round(-margin / 60.0, 2) if margin < 0 else 0.0,
                status,
            ))
    # Worst miss first so the retail conversation starts with the biggest ask.
    rows.sort(key=lambda r: -r[6])

    if not rows:
        ws.cell(row=2, column=1, value="Every stop makes its delivery window.")
    for i, values in enumerate(rows, start=2):
        for j, value in enumerate(values, start=1):
            ws.cell(row=i, column=j, value=value)
    xl.style_window_misses(ws, empty=not rows)


def _exceptions_sheet(wb: Workbook, result: OptimizationResult) -> None:
    ws = wb.create_sheet(title="Exceptions")
    headers = [
        "Severity", "Code", "Route", "Location", "Message",
        "Accepted by router", "Reason", "Accepted at",
    ]
    for i, h in enumerate(headers, start=1):
        ws.cell(row=1, column=i, value=h)

    severity_order = {"VIOLATION": 0, "WARNING": 1, "INFO": 2}
    sorted_excs = sorted(result.exceptions,
                         key=lambda e: (severity_order.get(e.severity, 9), e.code))
    for i, e in enumerate(sorted_excs, start=2):
        ws.cell(row=i, column=1, value=e.severity)
        ws.cell(row=i, column=2, value=e.code)
        ws.cell(row=i, column=3, value=e.route_id or "")
        ws.cell(row=i, column=4, value=e.location_code or "")
        ws.cell(row=i, column=5, value=e.message)
        # Operating policy: warehouse over-cube approval notes stay in the app's plan review history only,
        # not on exported spreadsheets.
        over_cube_app_only = e.code == "CUBE_OVER_CAPACITY" and e.acknowledged
        ws.cell(row=i, column=6, value="Yes" if e.acknowledged else "")
        ws.cell(row=i, column=7, value="" if over_cube_app_only else (e.acknowledged_reason or ""))
        ws.cell(row=i, column=8, value=e.acknowledged_at or "")
    xl.style_exceptions(ws)


def _relay_legs_sheet(wb: Workbook, relay: RelayResult) -> None:
    ws = wb.create_sheet(title="Relay Legs")
    # Each leg runs under its own route number.
    headers = [
        "Route", "Route #", "Lane", "Driver", "Role", "Origin", "Destination",
        "Stops", "Miles", "Drive hours", "Within HOS", "Cost USD",
        "Duty hours", "Start minute", "Same-driver delivery tours", "Full driver path",
    ]
    for index, header in enumerate(headers, start=1):
        ws.cell(row=1, column=index, value=header)
    row = 2
    for plan in relay.plans:
        for leg in plan.legs:
            values = [
                plan.source_route_id,
                getattr(leg, "route_number", None) or "",
                plan.lane_name,
                leg.driver_label,
                leg.role,
                leg.origin.name,
                leg.destination.name,
                len(leg.stops),
                leg.miles,
                leg.drive_hours,
                "Yes" if leg.within_hos else "No",
                leg.est_cost_usd,
                leg.minutes / 60.0,
                getattr(leg, "start_minutes_from_start", 0.0),
                len(getattr(leg, "delivery_tours", [])),
                " -> ".join(node.code for node in getattr(leg, "path", [])),
            ]
            for column, value in enumerate(values, start=1):
                ws.cell(row=row, column=column, value=value)
            row += 1
    xl.style_relay_legs(ws)


def build_manifest_xlsx(result: OptimizationResult, *,
                        scenario: str | None = None,
                        session_id: str | None = None,
                        relay_result: RelayResult | None = None,
                        planning_inputs: Sequence[tuple[str, str]] | None = None) -> bytes:
    """Build the multi-sheet dispatch manifest workbook."""
    wb = Workbook()
    _summary_sheet(wb, result, scenario=scenario, session_id=session_id, planning_inputs=planning_inputs)
    for r in result.routes:
        _route_sheet(wb, r, result)
    xl.link_routes(wb["Summary"], wb.worksheets[1:1 + len(result.routes)])
    _trailer_loads_sheet(wb, result)
    if relay_result is not None and relay_result.plans:
        _relay_legs_sheet(wb, relay_result)
    _exceptions_sheet(wb, result)
    xl.document_properties(wb, "Dispatch manifest", "Agentic Fleet Routing - routes, loads and findings")
    xl.footers(
        wb, status=xl.plan_status(result), generated=xl.stamp_of(wb["Summary"]),
        ident=f"Session {session_id}" if session_id else "",
    )
    return xl.save(wb)


def build_exceptions_xlsx(result: OptimizationResult, *,
                          scenario: str | None = None,
                          session_id: str | None = None) -> bytes:
    """Just the validator findings, one row each, sorted by severity."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "Exception report"
    if scenario:
        ws["A2"] = f"Scenario: {scenario}"
    if session_id:
        ws["A3"] = f"Session: {session_id}"
    ws["A4"] = f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    xl.style_cover(ws)
    _exceptions_sheet(wb, result)
    _window_misses_sheet(wb, result)
    xl.document_properties(wb, "Exception report", "Agentic Fleet Routing - validator findings")
    xl.footers(
        wb, status=xl.plan_status(result), generated=xl.stamp_of(ws, "A4"),
        ident=f"Session {session_id}" if session_id else "",
    )
    return xl.save(wb)


# --------------------------------------------------------------------------- #
# Driver-sheet PDFs (brand_pdf supplies the look)
# --------------------------------------------------------------------------- #

def _pdf_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _pdf_is_draft(result: OptimizationResult) -> bool:
    """A plan that is not release-ready says so on page one, as the Routed trips workbook does."""
    readiness = getattr(result, "readiness", None)
    return readiness is not None and not readiness.release_ready


def _pdf_provenance(result: OptimizationResult, stamp: str, *lead: str) -> list[str]:
    """The parts of the line under a masthead: what it covers, when it was made, for which DC."""
    parts = [*lead, f"generated {stamp}"]
    context = getattr(result, "dc_context", None)
    if context is not None and context.label:
        parts.append(context.label)
    return parts


def build_driver_sheet_pdf(route: Route, result: OptimizationResult, *,
                           scenario: str | None = None) -> bytes:
    """A single-route, driver-friendly PDF in the Acme brand: the masthead,
    trailer and temperature facts, key numbers, the stop sequence, the trailers
    of a set, and the route's notes and warnings. It runs past one page only
    when the route needs it. Nothing here calls out to a service."""
    stamp = _pdf_stamp()
    st = bp.styles()
    label = _route_label(route)
    numbers = _route_numbers(route)
    story: list = [
        bp.Masthead(
            kicker="Driver sheet",
            title=f"Route {numbers}" if numbers else f"Route {route.route_id}",
            title_detail=f"({route.route_id})" if numbers else None,
            provenance=_pdf_provenance(result, stamp),
            chip=bp.DRAFT_LABEL if _pdf_is_draft(result) else None,
        ),
        Spacer(1, 8),
    ]

    facts = [
        ("Trailer", escape(str(route.trailer_config))),
        ("Temp", escape(str(route.temperature_group))),
        ("States", escape(", ".join(route.states_traversed) or "\u2014")),
    ]
    if scenario:
        facts.append(("Scenario", escape(scenario)))
    fixed = {"Trailer": 90.0, "States": 100.0, "Scenario": 120.0}
    flex = bp.CONTENT_W - sum(fixed.get(name, 0.0) for name, _ in facts)
    story += [bp.facts_strip(facts, [fixed.get(name, flex) for name, _ in facts]), Spacer(1, 6)]

    numbers_grid = [
        ("Stops", str(len(route.stops))),
        ("Miles", f"{route.total_miles:,.1f}"),
        ("Hours", f"{route.total_minutes/60.0:,.1f}"),
        ("Cost", f"${route.estimated_cost_usd:,.0f}"),
        ("Weight", f"{route.total_weight_lbs:,.0f} lb"),
        ("Cube", f"{route.total_cube:,.1f}"),
        ("Wt util", f"{route.weight_utilization*100:.0f}%"),
        ("Cube util", f"{route.cube_utilization*100:.0f}%"),
    ]
    story.append(bp.kpi_cards(numbers_grid, columns=4))
    story.append(Spacer(1, 10))

    rows = [["#", "Store", "Location", "Arrive", "Depart", "Weight (lb)", "Cube", "Status"]]
    marks: list[tuple] = []
    for i, s in enumerate(route.stops, start=1):
        rows.append([
            str(s.sequence), Paragraph(f"<b>{escape(s.location_code)}</b>", st["cell"]),
            Paragraph(escape(s.location_name or ""), st["cell"]),
            _hhmm(s.arrival_minutes_from_start), _hhmm(s.departure_minutes_from_start),
            f"{s.weight_delivered_lbs:,.0f}", f"{s.cube_delivered:,.1f}",
            "On time" if s.on_time else "LATE",
        ])
        if s.on_time:
            marks.append(("TEXTCOLOR", (7, i), (7, i), bp.GREEN))
        else:
            marks += [
                ("BACKGROUND", (7, i), (7, i), bp.RED_TINT), ("TEXTCOLOR", (7, i), (7, i), bp.RED_TEXT),
                ("FONTNAME", (7, i), (7, i), bp.BOLD),
            ]
    widths = [26, 54, 0, 50, 50, 68, 50, 58]
    widths[2] = bp.CONTENT_W - sum(widths)
    story += [
        bp.Headed("Stop sequence", bp.data_table(rows, widths, right=(0, 5, 6), center=(7,), extra=marks)),
        Spacer(1, 10),
    ]

    # Lead and pup under their own route numbers.
    loads = getattr(route, "trailer_loads", None) or []
    if len(loads) == 2:
        trailer_rows = [["Trailer", "Route #", "Stores", "Weight (lb)", "Cube"]]
        for load in loads:
            stores = ", ".join(
                f"{stop.location_code}{' (part)' if stop.split else ''}" for stop in load.stops
            ) or "\u2014"
            trailer_rows.append([
                f"{load.position.title()} {load.trailer_config}", load.route_number or "\u2014",
                Paragraph(escape(stores), st["cell"]), f"{load.weight_lbs:,.0f}", f"{load.cube:,.1f}",
            ])
        widths = [110, 72, 0, 76, 60]
        widths[2] = bp.CONTENT_W - sum(widths)
        story += [
            bp.Headed("Trailers", bp.data_table(
                trailer_rows, widths, right=(3, 4), extra=[("FONTNAME", (0, 1), (0, -1), bp.BOLD)],
            )),
            Spacer(1, 10),
        ]

    # Per-route exceptions
    route_excs = [e for e in result.exceptions if e.route_id == route.route_id]
    if route_excs:
        story.append(bp.Headed("Notes & warnings", bp.findings_table(route_excs)))

    return bp.build_pdf(story, bp.PdfSpec(
        title=f"Driver sheet - {route.route_id}",
        subject="Driver sheet",
        running_title=f"Driver sheet - Route {label}",
        footer_id=f"Route {label}",
        generated=stamp,
    ))


def _tour_markup(plan: RelayPlan, tour) -> str:
    """Same driver, same clock: the stores one trailer's tour drives to from the yard."""
    driven = _tour_path_codes(tour)
    text = f"<b>Same driver, trailer {tour.trailer_index} ({escape(tour.trailer_config)}):</b> "
    if driven:
        yard = plan.satellite_yard.name
        text += (
            f"{bp.arrow_chain([yard, *driven, yard])}. "
            f"{_hhmm(tour.start_minutes_from_start)} to {_hhmm(tour.end_minutes_from_start)}."
        )
    else:
        text += "no tour of its own."
    if tour.en_route_codes:
        text += (
            " Delivered on the way with both trailers: "
            + ", ".join(escape(code) for code in tour.en_route_codes) + "."
        )
    return text


def _relay_pdf(
    plan: RelayPlan,
    result: OptimizationResult,
    *,
    legs: list[RelayLeg],
) -> bytes:
    """One page per driver leg, in the Acme brand: a numbered leg heading, what
    the leg is, the trailer tours the same driver runs, the leg's numbers, its stops
    (or a line-haul note) and the plan's totals. Page one carries the masthead."""
    stamp = _pdf_stamp()
    st = bp.styles()
    many = len(legs) != 1
    story: list = [
        bp.Masthead(
            kicker="Relay plan" if many else "Relay leg",
            title="Relay driver sheets" if many else "Relay driver sheet",
            provenance=_pdf_provenance(
                result, stamp, f"Route {plan.source_route_id}", plan.lane_name, f"{plan.n_drivers} drivers",
            ),
            chip=bp.DRAFT_LABEL if _pdf_is_draft(result) else None,
        ),
        Spacer(1, 14),
    ]
    for leg_index, leg in enumerate(legs):
        if leg_index:
            story.append(PageBreak())
        story += [
            bp.leg_heading(str(leg.index), f"{plan.source_route_id} \u00b7 {leg.driver_label}"),
            Spacer(1, 7),
            Paragraph(
                f"<b>{escape(leg.role.replace('_', ' ').title())}</b> \u00b7 "
                f"{escape(leg.origin.name)} to {escape(leg.destination.name)} \u00b7 "
                f"Leg {leg.index} of {len(plan.legs)}",
                st["body"],
            ),
        ]
        if getattr(leg, "via", None):
            story += [
                Spacer(1, 3),
                Paragraph(
                    "<b>Before store delivery:</b> "
                    + bp.arrow_chain([node.name for node in [leg.origin, *leg.via]]),
                    st["body"],
                ),
            ]
        for tour in getattr(leg, "delivery_tours", []):
            story += [Spacer(1, 7), bp.callout(Paragraph(_tour_markup(plan, tour), st["body"]))]
        story.append(Spacer(1, 12))

        hos = (
            f'<font color="{bp.css(bp.GREEN)}">Within limit</font>' if leg.within_hos
            else f'<font color="{bp.css(bp.RED)}">ACTION REQUIRED</font>'
        )
        fixed = {"Trailer": 82.0, "HOS": 120.0, "Plan drivers": 92.0}
        facts = [
            ("Trailer", escape(str(leg.trailer_config))), ("Lane", escape(plan.lane_name)),
            ("HOS", hos), ("Plan drivers", str(plan.n_drivers)),
        ]
        widths = [fixed.get(name, bp.CONTENT_W - sum(fixed.values())) for name, _ in facts]
        story += [
            bp.facts_strip(facts, widths), Spacer(1, 10),
            bp.kpi_cards([
                ("Miles", f"{leg.miles:,.1f}"), ("Drive", f"{leg.drive_hours:.1f}h"),
                ("Stops", str(len(leg.stops))), ("Leg cost", f"${leg.est_cost_usd:,.0f}"),
            ], columns=4),
            Spacer(1, 14),
        ]

        if leg.stops:
            rows = [["#", "Store", "Location", "Arrive", "Depart", "Weight", "Cube"]]
            for stop in leg.stops:
                rows.append([
                    str(stop.sequence), Paragraph(f"<b>{escape(stop.location_code)}</b>", st["cell"]),
                    Paragraph(escape(stop.location_name or ""), st["cell"]),
                    _hhmm(stop.arrival_minutes_from_start), _hhmm(stop.departure_minutes_from_start),
                    f"{stop.weight_delivered_lbs:,.0f}", f"{stop.cube_delivered:,.1f}",
                ])
            widths = [26, 56, 0, 52, 52, 66, 52]
            widths[2] = bp.CONTENT_W - sum(widths)
            story.append(bp.data_table(rows, widths, right=(0, 5, 6)))
        else:
            story.append(bp.callout(Paragraph(
                "Line-haul only. Exchange the loaded trailer at the meet point; "
                "no retail deliveries are assigned to this driver.",
                st["body"],
            )))
        if leg.notes:
            story += [Spacer(1, 10), bp.callout(Paragraph(escape(leg.notes), st["body"]))]
        story += [
            Spacer(1, 16),
            Paragraph(
                f"Relay plan max leg {plan.max_leg_drive_hours:.1f}h \u00b7 "
                f"Plan total ${plan.total_cost_usd:,.0f}",
                st["muted"],
            ),
        ]

    if len(legs) == 1:
        title = f"Relay driver sheet - {plan.source_route_id} - {legs[0].driver_label}"
        footer_id = f"{plan.source_route_id} \u00b7 Leg {legs[0].index} of {len(plan.legs)}"
    else:
        title = f"Relay driver sheets - {plan.source_route_id}"
        footer_id = plan.source_route_id
    return bp.build_pdf(story, bp.PdfSpec(
        title=title,
        subject="Relay driver sheet" if len(legs) == 1 else "Relay driver sheets",
        running_title=f"Relay driver sheets - {plan.source_route_id}",
        footer_id=footer_id,
        generated=stamp,
    ))


def build_relay_plan_pdf(plan: RelayPlan, result: OptimizationResult) -> bytes:
    return _relay_pdf(plan, result, legs=list(plan.legs))


def build_relay_leg_pdf(
    plan: RelayPlan,
    leg: RelayLeg,
    result: OptimizationResult,
) -> bytes:
    return _relay_pdf(plan, result, legs=[leg])


# --------------------------------------------------------------------------- #
# Driver-schedule XLSX (per-route, customer template look)
# --------------------------------------------------------------------------- #

# The Fresh / Frozen / Grocery band tints are brand palette colours, see
# brand_xlsx.SCHEDULE_BLOCKS: the customer's template keeps its layout and cells,
# and wears the Acme look.


def _temp_block_for(route: Route) -> str:
    """Map a route's temperature_group onto FRESH / FROZEN / GROCERY."""
    t = (route.temperature_group or "").upper()
    if "FROZEN" in t or t in {"FRZ", "FRZN"}:
        return "FROZEN"
    if "DRY" in t or "GROC" in t or t in {"AMB", "AMBIENT"}:
        return "GROCERY"
    # Fresh / cooler / produce / dairy / chilled → Fresh block
    return "FRESH"


def _depart_time(minutes_from_start: float | None) -> time | None:
    if minutes_from_start is None:
        return None
    m = int(round(minutes_from_start))
    return time((m // 60) % 24, m % 60)


def build_driver_schedule_xlsx(route: Route, *,
                               scenario: str | None = None) -> bytes:
    """Per-route driver schedule workbook in the customer's template style.

    Mirrors the visual layout of ``Driver Schedule.xlsx`` (three side-by-side
    Fresh / Frozen / Grocery blocks, five columns each) and populates only
    the block matching the route's temperature group. The other two blocks
    stay empty so the format still reads as the familiar planning grid the
    transportation desk hands to a driver.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = (route.route_id[:31] or "Route")

    # ── Cover rows ─────────────────────────────────────────────────────
    ws["A1"] = f"Driver Schedule — Route {_route_label(route)}"
    bits = [
        f"Trailer {route.trailer_config}",
        route.temperature_group,
        f"{len(route.stops)} stop{'' if len(route.stops) == 1 else 's'}",
        f"{route.total_miles:,.0f} mi",
        f"{route.total_minutes/60.0:.1f} h",
        f"{route.total_weight_lbs:,.0f} lb",
        f"{route.total_cube:,.0f} ft³",
    ]
    ws["A2"] = " · ".join(b for b in bits if b)
    if scenario:
        ws["A3"] = f"Scenario: {scenario}"

    # ── Three-block header (matches template: temp label spans cols 2-3
    #    within each 5-col block). ──────────────────────────────────────
    blocks = [
        ("Fresh",   1),    # cols A-E
        ("Frozen",  7),    # cols G-K
        ("Grocery", 13),   # cols M-Q
    ]
    HEADER_ROW = 5
    SUBHEAD_ROW = 6
    sub_headers = ["Load Type", "Store/ # of Relays", "Double", "Single", "Departure Time"]

    for label, start_col in blocks:
        # Temp label merged across cols (start_col+1, start_col+2) to match
        # the template's B2:C2 / H2:I2 / N2:O2 merges.
        ws.merge_cells(start_row=HEADER_ROW, start_column=start_col + 1,
                       end_row=HEADER_ROW, end_column=start_col + 2)
        ws.cell(row=HEADER_ROW, column=start_col + 1, value=label)
        # Sub-header row.
        for i, h in enumerate(sub_headers):
            ws.cell(row=SUBHEAD_ROW, column=start_col + i, value=h)

    # Column widths approximated from the template.
    widths = {
        1: 13, 2: 22, 3: 11, 4: 11, 5: 15, 6: 4,
        7: 14, 8: 17, 9: 11, 10: 13, 11: 15, 12: 4,
        13: 11, 14: 18, 15: 11, 16: 13, 17: 15,
    }
    for col_idx, w in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = w

    # ── Pick the block matching this route and fill it. ────────────────
    target = _temp_block_for(route)
    target_col = {"FRESH": 1, "FROZEN": 7, "GROCERY": 13}[target]

    # Heuristic: distinguish Relay (multi-stop, line-haul) from DSD
    # (single-stop direct-store delivery). Mirrors how the template labels
    # rows in "Load Type".
    multi_stop = len(route.stops) > 1
    trailer_upper = (route.trailer_config or "").upper()
    is_double = ("DOUBLE" in trailer_upper or "LCV" in trailer_upper
                 or "COMBO" in trailer_upper)

    row = SUBHEAD_ROW + 1
    for s in route.stops:
        load_type = "Relay" if multi_stop else "DSD"
        store_label = f"Store {s.location_code}"
        # Use location name if it's more readable and not just a code echo.
        if s.location_name and s.location_name.strip() and s.location_name.strip().lower() != s.location_code.lower():
            store_label = f"{s.location_code} — {s.location_name}"
        ws.cell(row=row, column=target_col,     value=load_type)
        ws.cell(row=row, column=target_col + 1, value=store_label)
        if is_double:
            ws.cell(row=row, column=target_col + 2, value=1)
        else:
            ws.cell(row=row, column=target_col + 3, value=1)
        t = _depart_time(s.departure_minutes_from_start)
        if t is not None:
            tcell = ws.cell(row=row, column=target_col + 4, value=t)
            tcell.number_format = "h:mm AM/PM"
        row += 1

    # ── Optional totals row at the bottom of the populated block. ──────
    total_row = None
    if route.stops:
        total_row = row + 1
        ws.cell(row=total_row, column=target_col, value="Totals")
        # Sum singles / doubles columns
        dbl_letter = get_column_letter(target_col + 2)
        sgl_letter = get_column_letter(target_col + 3)
        first = SUBHEAD_ROW + 1
        last = row - 1
        ws.cell(row=total_row, column=target_col + 2,
                value=f"=SUM({dbl_letter}{first}:{dbl_letter}{last})")
        ws.cell(row=total_row, column=target_col + 3,
                value=f"=SUM({sgl_letter}{first}:{sgl_letter}{last})")

    # ── Footer ─────────────────────────────────────────────────────────
    footer_row = (row + 3) if route.stops else (SUBHEAD_ROW + 3)
    ws.cell(row=footer_row, column=1,
            value=f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")

    # ── Route preview map ──────────────────────────────────────────────
    # Drop below the populated block + footer so the printable
    # template (Fresh/Frozen/Grocery grid) stays clean. Best-effort —
    # skipped silently when Azure Maps isn't configured. 600 px wide, so the
    # caption in column H stays clear of it.
    map_row = footer_row + 2
    map_anchor = f"A{map_row}"
    mapped = _embed_route_map(ws, route, anchor_cell=map_anchor, width=600, height=300)
    if mapped:
        caption_row = map_row
        ws.cell(
            row=caption_row, column=8,
            value="Route preview — pins numbered in stop sequence",
        )

    xl.style_driver_schedule(
        ws, target_col=target_col, stops=len(route.stops), total_row=total_row,
        footer_row=footer_row, map_row=map_row if mapped else None, map_height_px=300,
    )
    xl.document_properties(wb, "Driver schedule", f"Route {_route_label(route)}")
    xl.footers(wb, ident=f"Route {_route_label(route)}", generated=xl.stamp_of(ws, f"A{footer_row}"))
    return xl.save(wb)


def _relay_schedule_workbook(
    route: Route,
    plan: RelayPlan,
    legs: list[RelayLeg],
) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for leg in legs:
        ws = wb.create_sheet(title=f"Leg {leg.index} {leg.driver_label}"[:31])
        ws["A1"] = f"Relay Driver Schedule - {plan.source_route_id}"
        ws["A2"] = f"{leg.driver_label} · {leg.role.replace('_', ' ').title()}"
        ws["A3"] = f"{leg.origin.name} to {leg.destination.name}"
        if getattr(leg, "via", None):
            ws["A3"] = "Before stores: " + " -> ".join(
                node.name for node in [leg.origin, *leg.via]
            ) + f"; finish at {leg.destination.name}"
        ws["A4"] = (
            f"Trailer {leg.trailer_config} · {leg.miles:.1f} mi · "
            f"{leg.drive_hours:.1f}h drive · ${leg.est_cost_usd:,.0f}"
        )
        ws["A5"] = (
            "Within solo HOS" if leg.within_hos
            else "ACTION REQUIRED - leg exceeds solo HOS"
        )
        headers = [
            "Sequence", "Store", "Location", "Arrive", "Depart",
            "Weight lb", "Cube", "Status",
        ]
        for column, header in enumerate(headers, start=1):
            ws.cell(row=7, column=column, value=header)
        for row_index, stop in enumerate(leg.stops, start=8):
            values = [
                stop.sequence,
                stop.location_code,
                stop.location_name,
                _hhmm(stop.arrival_minutes_from_start),
                _hhmm(stop.departure_minutes_from_start),
                round(stop.weight_delivered_lbs),
                round(stop.cube_delivered, 1),
                "On time" if stop.on_time else "LATE",
            ]
            for column, value in enumerate(values, start=1):
                ws.cell(row=row_index, column=column, value=value)
        if not leg.stops:
            ws["A8"] = "Transfer / line-haul only - no retail stops assigned"
            ws.merge_cells("A8:H8")
        tours = getattr(leg, "delivery_tours", [])
        tour_row = note_row = None
        if tours:
            tour_row = max(11, 10 + len(leg.stops))
            ws.cell(row=tour_row, column=1, value="Sequential tours - same driver")
            for index, tour in enumerate(tours, start=tour_row + 1):
                driven = _tour_path_codes(tour)
                ws.cell(row=index, column=1, value=f"Trailer {tour.trailer_index}")
                ws.cell(row=index, column=2, value=tour.trailer_config)
                ws.cell(row=index, column=3, value=(
                    plan.satellite_yard.code + " -> "
                    + " -> ".join(driven)
                    + " -> " + plan.satellite_yard.code
                    if driven else "No tour of its own"
                ) + (
                    "; delivered on the way with both trailers: " + ", ".join(tour.en_route_codes)
                    if tour.en_route_codes else ""
                ))
                ws.cell(row=index, column=4, value=_hhmm(tour.start_minutes_from_start))
                ws.cell(row=index, column=5, value=_hhmm(tour.end_minutes_from_start))
        if leg.notes:
            note_row = max(10, 9 + len(leg.stops)) + (len(tours) + 4 if tours else 0)
            ws.cell(row=note_row, column=1, value="Notes")
            ws.cell(row=note_row + 1, column=1, value=leg.notes)
            ws.merge_cells(
                start_row=note_row + 1, start_column=1,
                end_row=note_row + 2, end_column=8,
            )
        ws.freeze_panes = "A8"
        xl.style_relay_leg(
            ws, stops=len(leg.stops), tours=len(tours), tour_row=tour_row, note_row=note_row,
            within_hos=bool(leg.within_hos),
        )
    xl.document_properties(
        wb, f"Relay driver schedule - {plan.source_route_id}", f"Route {_route_label(route)}",
    )
    xl.footers(
        wb, ident=f"Route {_route_label(route)}",
        generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    )
    return xl.save(wb)


def build_relay_plan_schedule_xlsx(route: Route, plan: RelayPlan) -> bytes:
    return _relay_schedule_workbook(route, plan, list(plan.legs))


def build_relay_leg_schedule_xlsx(
    route: Route,
    plan: RelayPlan,
    leg: RelayLeg,
) -> bytes:
    return _relay_schedule_workbook(route, plan, [leg])
