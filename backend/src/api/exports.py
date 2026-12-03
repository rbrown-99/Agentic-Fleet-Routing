"""GET endpoints to download dispatcher artifacts for a completed session.

  * /api/runs/{sid}/manifest.json                       full result JSON for WMS ingest
  * /api/runs/{sid}/manifest.xlsx                       multi-sheet dispatch workbook
  * /api/runs/{sid}/routed-trips.xlsx                   Legacy Router-layout Routed Trips, Routed Order Summary and Daily Routing Summary, branded, with a plan overview
  * /api/runs/{sid}/exceptions.xlsx                     validator findings only
  * /api/runs/{sid}/driver-sheet/{route_id}.pdf         single-route driver PDF
  * /api/runs/{sid}/driver-sheets.zip                   ALL route PDFs in one zip
  * /api/runs/{sid}/driver-schedule/{route_id}.xlsx     per-route driver schedule XLSX
  * /api/runs/{sid}/driver-schedules.zip                ALL route driver schedules in one zip
  * /api/runs/day-report.xlsx?sessions=a,b,c            one workbook for a delivery day: each commodity session's Routed Trips
                                                        and Routed Order Summary, and a Daily Routing Summary with one block each
  * POST /api/runs/day-compare                          the day's sessions against the legacy router's Daily Routing Summary (read-only)

Each download that carries the whole plan out (everything above except the single-route files and the comparison) is
noted in the plan's event log once it has been served (plan_events.py); the day report is noted in the log of every
session it holds.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from typing import Awaitable, Callable

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from .. import plan_events
from ..day_compare import compare_day
from ..export import (
    build_driver_schedule_xlsx,
    build_driver_sheet_pdf,
    build_exceptions_xlsx,
    build_manifest_xlsx,
    build_relay_leg_pdf,
    build_relay_leg_schedule_xlsx,
    build_relay_plan_pdf,
    build_relay_plan_schedule_xlsx,
)
from ..export.routed_trips import (
    MAX_DAY_SESSIONS, DayPlan, DayReportError, DaySession, build_day_report_xlsx, build_routed_trips_xlsx,
    check_day, day_session,
)
from ..parser.daily_routing_summary_xlsx import is_daily_routing_summary_workbook, parse_daily_routing_summary
from ..parser.routed_summary_xlsx import is_routed_summary_workbook
from ..parser.routed_trips_xlsx import is_routed_trips_workbook
from ..state import store
from .staffing import planning_input_lines

# The downloads logged as an export. A single route's sheet is left out: a router fetching them one by one would
# fill the plan's event log.
_LOGGED_DOWNLOADS = frozenset({
    "manifest.json", "manifest.xlsx", "routed-trips.xlsx", "exceptions.xlsx",
    "driver-sheets.zip", "driver-schedules.zip",
})


class _LoggedDownloads(APIRoute):
    """Note a plan download in the plan's event log once it has been served; a refused download is never noted."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        serve = super().get_route_handler()
        artifact = self.path.rsplit("/", 1)[-1]

        async def handler(request: Request) -> Response:
            response = await serve(request)
            if artifact in _LOGGED_DOWNLOADS and response.status_code < 400:
                await run_in_threadpool(
                    plan_events.record, request.path_params["sid"], plan_events.EXPORT,
                    f"Exported {artifact}", data={"artifact": artifact},
                )
            return response

        return handler


router = APIRouter(prefix="/api/runs", tags=["exports"], route_class=_LoggedDownloads)


_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

# Bump when the manifest envelope shape changes. Downstream WMS / TMS
# consumers should read this and refuse to ingest an unexpected major.
# 1.1 (2026-10-05): each route adds pup_route_number and
# trailer_loads, the lead and pup of a set with their stores and order lines.
MANIFEST_SCHEMA_VERSION = "1.1"


def _safe(name: str) -> str:
    return _SAFE_NAME.sub("_", name)[:80] or "route"


def _find_route(result, route_id: str):
    """Look up a route by id, tolerant of `+` <-> space mangling.

    Route IDs include the trailer config (e.g. `R02-45+45-AMBIENT`). Some
    reverse proxies in the SWA -> Container Apps chain normalize `+` in
    the URL path to a literal space when forwarding, so the path-param we
    receive can be `R02-45 45-AMBIENT` instead of `R02-45+45-AMBIENT`.
    We try an exact match first, then a space-vs-`+` swap, then a
    case-/whitespace-collapsed fallback so the download still works.
    """
    candidates = {
        route_id,
        route_id.replace(" ", "+"),
        route_id.replace("+", " "),
    }
    for r in result.routes:
        if r.route_id in candidates:
            return r
    # Last-ditch case-insensitive collapsed match
    norm = lambda s: "".join(s.split()).lower().replace("+", "")  # noqa: E731
    target = norm(route_id)
    for r in result.routes:
        if norm(r.route_id) == target:
            return r
    return None


def _require_result(sid: str):
    try:
        sess = store.get(sid)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {sid}")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result yet — run /api/optimize first")
    return result


def _require_session_result(sid: str):
    try:
        sess = store.get(sid)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {sid}")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result yet - run /api/optimize first")
    return sess, result


def _relay_plan(sess, route_id: str):
    relay = sess.get("relay_result")
    if relay is None:
        return None
    return next(
        (plan for plan in relay.plans if plan.source_route_id == route_id),
        None,
    )


def _require_driver_artifacts(result) -> None:
    readiness = result.readiness
    if readiness.release_ready:
        return
    if readiness.status == "action_required":
        reason = (
            f"resolve {readiness.violation_checks} violation check(s) on "
            f"{len(readiness.action_route_ids)} route(s)"
        )
    elif readiness.status == "confirmation_required":
        reason = (
            f"confirm {len(readiness.provisional_relay_route_ids)} provisional "
            "relay route(s) in Daily staffing"
        )
    else:
        reason = (
            f"generate per-driver relay legs for {len(readiness.relay_artifact_route_ids)} "
            "staffed relay route(s)"
        )
    raise HTTPException(
        409,
        f"driver artifacts are locked while the plan is a draft; {reason} before release",
    )


@router.get("/{sid}/manifest.json")
def manifest_json(sid: str):
    """Full optimization result, wire-format for downstream TMS/WMS ingest.

    Stable schema (versioned via `schema_version`). Jonathan called this out
    on 2026-06-03: "if you put that in some kind of JSON output or whatever,
    we could consume that". This is that contract.
    """
    sess, result = _require_session_result(sid)
    relay = sess.get("relay_result")
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "session_id": sid,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "result": result.model_dump(),
        "relay": relay.model_dump() if relay is not None else None,
    }
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": f'attachment; filename="manifest-{sid[:8]}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/{sid}/manifest.xlsx")
def manifest(sid: str):
    sess, result = _require_session_result(sid)
    blob = build_manifest_xlsx(
        result,
        session_id=sid,
        relay_result=sess.get("relay_result"),
        planning_inputs=_planning_inputs(sess),
    )
    return Response(
        content=blob,
        media_type=_XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="manifest-{sid[:8]}.xlsx"'},
    )


def _planning_inputs(sess) -> list[tuple[str, str]]:
    """The staffing the plan was made with, for the export's summary; an export never fails for lack of it."""
    try:
        return planning_input_lines(sess)
    except Exception:  # noqa: BLE001 - older or unusual sessions may lack the staffing state
        return []


def _distance_source(sess) -> str | None:
    """Where the plan's distances came from, when the session still holds the matrix."""
    matrix = sess.get("cost_matrix")
    used = getattr(matrix, "used_azure_maps", None)
    if used is None:
        return None
    return (
        "Azure Maps Route Matrix (truck profile)" if used
        else "Haversine fallback (great-circle x 1.3, 55 mph)"
    )


@router.get("/{sid}/routed-trips.xlsx")
def routed_trips(sid: str):
    """The plan as ACI the legacy router's Routed Trips Summary, Routed Order Summary and Daily Routing Summary.

    Three sheets in one workbook, in the layouts of the customer's own Legacy Router
    exports, so a router can read the SLC and Denver plans beside the routing
    Legacy Router produced, plus an overview sheet, all in the Acme brand. Like
    the manifest it is not locked by readiness: a draft is allowed, and says so
    on every sheet.
    """
    sess, result = _require_session_result(sid)
    blob = build_routed_trips_xlsx(
        result,
        session_id=sid,
        relay_result=sess.get("relay_result"),
        orders=sess.get("orders"),
        distance_source=_distance_source(sess),
        planning_inputs=_planning_inputs(sess),
    )
    return Response(
        content=blob,
        media_type=_XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="routed-trips-{sid[:8]}.xlsx"'},
    )


MAX_SUMMARY_BYTES = 5 * 1024 * 1024
_XLSX_MAGIC = b"PK"  # an .xlsx is a zip archive


def _day_sessions(text: str) -> tuple[list[DaySession], list[dict]]:
    """The sessions in a comma list, read for one delivery day, and the stored sessions they came from.

    404 for a session that is not there and 400 for one with no plan yet, as the other downloads answer; 400 too
    for a choice that cannot make one day: none, more than ``MAX_DAY_SESSIONS``, two DCs, no delivery day in common
    or one route group planned twice (the message names it).
    """
    ids = list(dict.fromkeys(part.strip() for part in text.split(",") if part.strip()))
    if not ids:
        raise HTTPException(400, "Choose at least one routing session for the day report.")
    if len(ids) > MAX_DAY_SESSIONS:
        raise HTTPException(
            400,
            f"A day report holds at most {MAX_DAY_SESSIONS} sessions, one for each route group; {len(ids)} were chosen.",
        )
    held = [_require_session_result(sid) for sid in ids]
    days = [
        day_session(DayPlan(sid, result, sess.get("relay_result"), sess.get("orders")))
        for sid, (sess, result) in zip(ids, held)
    ]
    try:
        check_day(days)
    except DayReportError as error:
        raise HTTPException(400, str(error)) from error
    return days, [sess for sess, _ in held]


@router.get("/day-report.xlsx")
def day_report(
    sessions: str = Query(
        ..., description="The delivery day's session ids, comma separated: one session for each route group",
    ),
):
    """One workbook for a delivery day: the Fresh, Frozen and Grocery sessions together, each commodity apart.

    It holds a DailyRoutingSummary with one block for each route group (rows by lead trailer, the group's total,
    then a GRAND TOTAL), a Day overview (each session's routes, miles, hours, cost and readiness, and the day's
    totals) and, for each session, its own RoutedTrips and RoutedOrderSummary sheets named by route group. Like
    the single-plan download it is not locked by readiness: one session that is not release ready makes the whole
    workbook a draft. Each session's event log notes the download once it has been built.
    """
    days, held = _day_sessions(sessions)
    blob = build_day_report_xlsx(days)
    groups = [group for day in days for group in day.groups]
    for day, sess in zip(days, held):
        plan_events.record(
            day.session_id, plan_events.EXPORT, f"Exported day-report.xlsx ({', '.join(groups)})",
            data={"artifact": "day-report.xlsx", "sessions": [item.session_id for item in days], "groups": groups},
            sess=sess,
        )
    delivery = sorted({value for day in days for value in day.context.delivery_dates})
    name = delivery[0].isoformat() if delivery else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return Response(
        content=blob,
        media_type=_XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="day-report-{name}.xlsx"'},
    )


def _not_a_daily_summary(data: bytes) -> str:
    """Why a workbook is not the Daily Routing Summary, naming what it is when it is another Legacy Router report."""
    if is_daily_routing_summary_workbook(data):
        return "No trailer or total rows were found in that Daily Routing Summary."
    if is_routed_summary_workbook(data):
        return (
            "That is a Routed Order Summary, not the Daily Routing Summary. Upload the legacy router's Daily Routing "
            "Summary (the Acme Fresh Daily Routing Summary .xlsx), which totals the day by trailer length."
        )
    if is_routed_trips_workbook(data):
        return (
            "That is a Routed Trips Summary, not the Daily Routing Summary. Upload the legacy router's Daily Routing "
            "Summary (the Acme Fresh Daily Routing Summary .xlsx), which totals the day by trailer length."
        )
    return (
        "That workbook is not a Daily Routing Summary: it needs a DailyRoutingSummary sheet with Rte Grp, "
        "Trailer, Shown Trips and Stops columns."
    )


@router.post("/day-compare")
async def day_compare(sessions: str = Form(...), summary: UploadFile = File(...)) -> dict:
    """The delivery day's sessions set against the legacy router's Daily Routing Summary, each route group on its own.

    ``sessions`` is the comma list of session ids (one for each route group) and ``summary`` the legacy router's Daily Routing
    Summary (.xlsx). The answer gives, for each route group, in total and by lead-trailer length, the plan's trips,
    stops, miles, hours, weight and cube beside the legacy router's with the difference, then the day's grand total and the plan's
    day total cost. Read-only: the upload is read in memory and not kept, no plan or session changes and no plan event
    is recorded. A file that is not a Daily Routing Summary is refused with a plain 422.
    """
    days, _ = await run_in_threadpool(_day_sessions, sessions)
    data = await summary.read(MAX_SUMMARY_BYTES + 1)
    if len(data) > MAX_SUMMARY_BYTES:
        raise HTTPException(413, f"The file is limited to {MAX_SUMMARY_BYTES // (1024 * 1024)} MB.")
    if not data.startswith(_XLSX_MAGIC):
        raise HTTPException(
            422, "That file is not an Excel workbook. Upload the legacy router's Daily Routing Summary (.xlsx).",
        )

    def parse_and_compare() -> dict:
        try:
            parsed = parse_daily_routing_summary(data)
        except ValueError as error:
            raise HTTPException(422, _not_a_daily_summary(data)) from error
        except Exception as error:  # noqa: BLE001 - an unreadable workbook is the router's file problem, not ours
            raise HTTPException(
                422, "That file could not be read as an Excel workbook. Upload the legacy router's Daily Routing Summary (.xlsx).",
            ) from error
        return compare_day(parsed, days)

    result = await run_in_threadpool(parse_and_compare)
    return {"file_name": summary.filename, **result}


@router.get("/{sid}/exceptions.xlsx")
def exceptions(sid: str):
    result = _require_result(sid)
    blob = build_exceptions_xlsx(result, session_id=sid)
    return Response(
        content=blob,
        media_type=_XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="exceptions-{sid[:8]}.xlsx"'},
    )


@router.get("/{sid}/driver-sheet/{route_id}.pdf")
def driver_sheet(sid: str, route_id: str):
    sess, result = _require_session_result(sid)
    _require_driver_artifacts(result)
    route = _find_route(result, route_id)
    if not route:
        raise HTTPException(404, f"route {route_id} not found in session {sid}")
    plan = _relay_plan(sess, route.route_id)
    if route.relay_artifacts_ready and plan is None:
        raise HTTPException(409, "relay execution details are missing from the session")
    blob = build_relay_plan_pdf(plan, result) if plan else build_driver_sheet_pdf(route, result)
    return Response(
        content=blob,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{_safe(route_id)}.pdf"'},
    )


@router.get("/{sid}/driver-sheets.zip")
def all_driver_sheets(sid: str):
    sess, result = _require_session_result(sid)
    _require_driver_artifacts(result)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in result.routes:
            plan = _relay_plan(sess, r.route_id)
            if plan:
                for leg in plan.legs:
                    name = (
                        f"{_safe(r.route_id)}-leg-{leg.index}-"
                        f"{_safe(leg.driver_label)}.pdf"
                    )
                    zf.writestr(name, build_relay_leg_pdf(plan, leg, result))
            else:
                zf.writestr(f"{_safe(r.route_id)}.pdf", build_driver_sheet_pdf(r, result))
        zf.writestr(
            "manifest.xlsx",
            build_manifest_xlsx(
                result,
                session_id=sid,
                relay_result=sess.get("relay_result"),
                planning_inputs=_planning_inputs(sess),
            ),
        )
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="dispatch-{sid[:8]}.zip"'},
    )


@router.get("/{sid}/driver-schedule/{route_id}.xlsx")
def driver_schedule(sid: str, route_id: str):
    """Per-route driver-schedule XLSX in the customer template style.
    Format mirrors Acme's 'Driver Schedule.xlsx' planning grid so a
    dispatcher can email a familiar sheet to the driver for their route.
    """
    sess, result = _require_session_result(sid)
    _require_driver_artifacts(result)
    route = _find_route(result, route_id)
    if not route:
        raise HTTPException(404, f"route {route_id} not found in session {sid}")
    plan = _relay_plan(sess, route.route_id)
    if route.relay_artifacts_ready and plan is None:
        raise HTTPException(409, "relay execution details are missing from the session")
    blob = (
        build_relay_plan_schedule_xlsx(route, plan)
        if plan else build_driver_schedule_xlsx(route)
    )
    return Response(
        content=blob,
        media_type=_XLSX_MIME,
        headers={
            "Content-Disposition":
                f'attachment; filename="driver-schedule-{_safe(route.route_id)}.xlsx"',
        },
    )


@router.get("/{sid}/driver-schedules.zip")
def all_driver_schedules(sid: str):
    """One driver-schedule XLSX per route, bundled in a zip."""
    sess, result = _require_session_result(sid)
    _require_driver_artifacts(result)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in result.routes:
            plan = _relay_plan(sess, r.route_id)
            if plan:
                for leg in plan.legs:
                    name = (
                        f"driver-schedule-{_safe(r.route_id)}-leg-{leg.index}-"
                        f"{_safe(leg.driver_label)}.xlsx"
                    )
                    zf.writestr(
                        name,
                        build_relay_leg_schedule_xlsx(r, plan, leg),
                    )
            else:
                zf.writestr(
                    f"driver-schedule-{_safe(r.route_id)}.xlsx",
                    build_driver_schedule_xlsx(r),
                )
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition":
                f'attachment; filename="driver-schedules-{sid[:8]}.zip"',
        },
    )
