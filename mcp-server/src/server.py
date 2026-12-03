"""MCP server for the Acme truck-routing backend.

Exposes the routing API as MCP tools that a Foundry agent (or any MCP client)
can call. Uses the Streamable HTTP transport on port 8080 at /mcp.

Tools:
  - optimize                    run VRP on an existing session_id (a backend job, polled)
  - reoptimize                  re-run with constraint overrides (a backend job, polled)
  - delay_impact                project a delay through a single route (no re-solve)
  - sensitivity_lcv             "what if we had +N more 53ft singles?" analysis
  - validate                    re-run rule checks on a session
  - mark_paired_routes          mark routes as paired-driver / team / sleeper-cab
  - plan_relays                 decompose lane-eligible routes into multi-leg driver relays (Boise/Montana)
  - move_stops                  reassign one stop between routes (deterministic edit)
  - get_manifest_json           schema-versioned WMS/TMS ingest envelope
  - explain                     get rationale for a single route
  - compare                     compare reoptimize vs baseline
  - list_purchase_orders        list POs from Cosmos (optionally by store_code)
  - get_optimization_run        fetch the latest run from Cosmos by session_id
  - get_staffing                Driver Schedule + per-store length data for a session (2026-06-05)
  - update_staffing             patch a day's driver/trailer caps without re-uploading the workbook (a backend job, polled; 2026-06-05)
  - get_combo_eligible_stores   stores eligible for Fresh+Grocery / Frozen+Grocery combos (2026-06-05)
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import logging
import os
import time
from typing import Any

from .telemetry import configure_telemetry

configure_telemetry("agentic-fleet-routing-mcp")

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fleetrouting-mcp")

BACKEND_URL = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
INTERNAL_API_KEY = os.environ.get("INTERNAL_API_KEY", "").strip()
COSMOS_ENDPOINT = os.environ.get("COSMOS_ENDPOINT") or None
COSMOS_DATABASE = os.environ.get("COSMOS_DATABASE", "routing")

# A re-solve runs as a background job on the backend, as the page's own re-solves do: the tool starts it and asks how
# it is doing every couple of seconds, so no single call is long and the job repeats the plan's own search (Thorough on
# the pilot). The tool stops waiting a little before the agent's 120 s limit on one tool call.
RESOLVE_WAIT_SECONDS = float(os.environ.get("RESOLVE_WAIT_SECONDS", "105"))
JOB_FIRST_POLL_SECONDS = 0.5
JOB_POLL_SECONDS = 2.0
JOB_POLL_MISSES = 5

# ---------- backend HTTP client ----------
_http = httpx.AsyncClient(
    timeout=120.0,
    headers=(
        {"X-Internal-Api-Key": INTERNAL_API_KEY}
        if INTERNAL_API_KEY else {}
    ),
)
# Per-coroutine override used when the backend runs these tools in-process via
# ASGITransport without a network hop.
_HTTP_OVERRIDE: ContextVar[tuple[httpx.AsyncClient, str] | None] = ContextVar(
    "fleetrouting_mcp_http_override", default=None,
)


def _client_and_url() -> tuple[httpx.AsyncClient, str]:
    override = _HTTP_OVERRIDE.get()
    if override is not None:
        return override
    return _http, BACKEND_URL


async def _post(path: str, **kw) -> dict:
    client, base = _client_and_url()
    r = await client.post(f"{base}{path}", **kw)
    _raise_for_refusal(r)
    return r.json()


async def _get(path: str, **kw) -> dict:
    client, base = _client_and_url()
    r = await client.get(f"{base}{path}", **kw)
    _raise_for_refusal(r)
    return r.json()


def _refusal_reason(response: httpx.Response) -> str:
    """The reason a backend refusal gives in words: its ``detail`` text, or the ``message`` of a structured detail."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    if isinstance(detail, dict):
        detail = detail.get("message")
    return detail if isinstance(detail, str) else ""


def _raise_for_refusal(response: httpx.Response) -> None:
    """``raise_for_status`` with the backend's reason in the message, so a tool error says what to change.

    A plan that waits for a router to name a commodity code comes back as a 422 whose message lists the codes, which
    the Copilot can tell the user and cannot name itself.
    """
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        reason = _refusal_reason(response)
        if not reason:
            raise
        raise httpx.HTTPStatusError(
            f"HTTP {response.status_code}: {reason}", request=error.request, response=response,
        ) from error


async def _resolve(method: str, path: str, **kw) -> dict:
    """Start a re-solve on one of the backend's job routes and wait for it; returns the blocking route's response.

    A refused start (unknown session, a bad option, commodity codes nobody has named) raises as the blocking route would,
    with the backend's reason. A poll that fails to answer, or answers 404 or 5xx, is tried again a few times, since a
    backend that is rolling or restarting comes back; a job that failed raises with its reason, and one still running when
    the wait ends raises with its id, because it keeps going.
    """
    client, base = _client_and_url()
    started = await client.request(method, f"{base}{path}", **kw)
    _raise_for_refusal(started)
    job_id = started.json()["job_id"]
    deadline = time.monotonic() + RESOLVE_WAIT_SECONDS
    pause, misses = JOB_FIRST_POLL_SECONDS, 0
    while True:
        await asyncio.sleep(pause)
        pause = JOB_POLL_SECONDS
        try:
            polled = await client.get(f"{base}/api/optimize/jobs/{job_id}")
        except httpx.HTTPError as error:
            polled, failure = None, f"{type(error).__name__}: {error}"
        else:
            failure = f"HTTP {polled.status_code}"
        if polled is None or polled.status_code == 404 or polled.status_code >= 500:
            misses += 1
            if misses > JOB_POLL_MISSES:
                raise RuntimeError(f"Lost track of re-solve job {job_id} ({failure}); the backend may have restarted.")
        else:
            polled.raise_for_status()
            misses = 0
            job = polled.json()
            if job["status"] == "done":
                return job["response"]
            if job["status"] == "failed":
                raise RuntimeError(f"The re-solve failed: {job.get('error')}")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"The re-solve is still running on the server (job {job_id}) after {RESOLVE_WAIT_SECONDS:.0f} seconds. "
                "It keeps going and replaces the plan when it finishes. Tell the user to wait a minute and ask again, "
                "and do not start another re-solve in the meantime."
            )


# ---------- optional Cosmos read-only helpers ----------
_cosmos_clients: dict[str, Any] = {}


def _cosmos_container(name: str):
    if not COSMOS_ENDPOINT:
        return None
    if name in _cosmos_clients:
        return _cosmos_clients[name]
    try:
        from azure.cosmos import CosmosClient  # type: ignore
        from azure.identity import DefaultAzureCredential  # type: ignore

        cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        client = CosmosClient(COSMOS_ENDPOINT, credential=cred)
        db = client.get_database_client(COSMOS_DATABASE)
        c = db.get_container_client(name)
        _cosmos_clients[name] = c
        return c
    except Exception as e:
        log.warning("cosmos init failed: %s", e)
        return None


# ---------- MCP server ----------
from mcp.server.fastmcp import FastMCP  # type: ignore

mcp = FastMCP("acme-routing", host="0.0.0.0", port=8080)


@mcp.tool()
async def optimize(session_id: str) -> dict:
    """Re-run the optimizer on an existing session_id (no constraint changes).

    Runs the server's own search (Thorough on the pilot: eight plans at Salt Lake City and four at Denver, the best
    kept), so a full board takes about a minute or two.
    """
    return await _resolve("POST", "/api/optimize/async", data={"session_id": session_id})


@mcp.tool()
async def reoptimize(
    session_id: str,
    remove_trailer_configs: list[str] | None = None,
    remove_locations: list[str] | None = None,
    remove_orders: list[str] | None = None,
    capacity_relaxation_pct: float | None = None,
    window_slack_minutes: int | None = None,
    priority_first: list[str] | None = None,
    weather_overrides: dict[str, list[str]] | None = None,
    driver_hours_override: float | None = None,
    notes: str | None = None,
) -> dict:
    """Re-run the optimizer with what-if overrides.

    The re-solve repeats the plan's own search (Thorough on the pilot), so its routes and cost compare
    fairly with the plan it started from. A full board takes about a minute or two.

    Knobs:
      remove_trailer_configs     drop a trailer fleet, named as the plan's routes name it (e.g. ["45+45"], ["53'"]);
                                 "45-45_COMBO"-style names are read too, and a name that is not in the plan is
                                 refused with the valid ones
      remove_locations           drop store(s)
      remove_orders              drop specific order ids
      capacity_relaxation_pct    loosen weight + cube cap by this fraction (e.g. 0.05 for 5%)
      window_slack_minutes       widen every store delivery window by N minutes per side
      priority_first             force these store codes to be the first stop on their route
      weather_overrides          {state_code: [allowed_trailer_configs,...]} — restrict fleet for that state
      driver_hours_override      lift the driver-hour cap (default 11h DOT solo). Use 20.0 to model
                                 paired-driver / team / sleeper-cab. Does NOT model true relay routing.
                                 **PREFER `mark_paired_routes` for paired-driver scenarios** — it lets you
                                 mark specific routes (or all HOS-flagged ones) without re-solving the
                                 whole plan, and tracks the pairings in session state.
      notes                      free-form note added to result.considerations
    """
    body: dict[str, Any] = {}
    if remove_trailer_configs: body["remove_trailer_configs"] = remove_trailer_configs
    if remove_locations:       body["remove_locations"] = remove_locations
    if remove_orders:          body["remove_orders"] = remove_orders
    if capacity_relaxation_pct is not None: body["capacity_relaxation_pct"] = capacity_relaxation_pct
    if window_slack_minutes:   body["window_slack_minutes"] = window_slack_minutes
    if priority_first:         body["priority_first"] = priority_first
    if weather_overrides:      body["weather_overrides"] = weather_overrides
    if driver_hours_override is not None: body["driver_hours_override"] = driver_hours_override
    if notes:                  body["extra_consideration"] = notes
    return await _resolve("POST", f"/api/reoptimize/{session_id}/async", json=body)


@mcp.tool()
async def delay_impact(session_id: str, route_id: str, delay_minutes: int) -> dict:
    """Project a delay through one route. Returns which stops would miss their window
    if the route were held by the given number of minutes (no re-solve)."""
    return await _post(
        f"/api/delay-impact/{session_id}",
        json={"route_id": route_id, "delay_minutes": delay_minutes},
    )


@mcp.tool()
async def sensitivity_lcv(
    session_id: str, extra_lcv_units: int, lcv_trailer_config: str = "SINGLE_53"
) -> dict:
    """Sensitivity analysis: what if we had +N more units of a given trailer config?"""
    return await _post(
        f"/api/sensitivity/lcv-availability/{session_id}",
        json={"extra_lcv_units": extra_lcv_units, "lcv_trailer_config": lcv_trailer_config},
    )


@mcp.tool()
async def validate(session_id: str) -> dict:
    """Re-run all rule checks (cube/weight/HOS/windows/road) on the current plan."""
    return await _post(f"/api/validate/{session_id}")


@mcp.tool()
async def mark_paired_routes(
    session_id: str,
    route_ids: list[str] | None = None,
    all_candidates: bool = False,
    mode: str = "replace",
) -> dict:
    """Mark routes as paired-driver / team / sleeper-cab and re-validate.

    Use this (NOT `reoptimize` with `driver_hours_override`) whenever the user
    wants to resolve DRIVER_HOURS_EXCEEDED or LAYOVER_REQUIRED findings by
    pairing drivers. This does NOT re-solve — it only lifts the 11h solo HOS
    cap to the team cap (20h) for the listed routes, then re-runs validation.
    Pairings reset automatically on the next `reoptimize`.

    Args:
      route_ids:      explicit list of route IDs (e.g. ["R03-ABC","R07-XYZ"]).
      all_candidates: shortcut — pair every route currently flagged with
                      DRIVER_HOURS_EXCEEDED or LAYOVER_REQUIRED. Use this when
                      the user says "convert all", "all flagged", "all HOS
                      violations", or asks broadly without naming routes.
      mode:           "replace" (default) sets the paired set to exactly the
                      given IDs. "add" unions. "remove" un-pairs the IDs.

    Returns the updated plan envelope plus `paired_route_ids` and
    `candidate_route_ids` (routes still failing HOS solo).
    """
    body: dict[str, Any] = {"mode": mode}
    if route_ids:        body["route_ids"] = route_ids
    if all_candidates:   body["all_candidates"] = True
    return await _post(f"/api/mark-paired/{session_id}", json=body)


@mcp.tool()
async def plan_relays(
    session_id: str,
    route_ids: list[str] | None = None,
    force: bool = False,
    solo_cap_hours: float | None = None,
) -> dict:
    """Decompose lane-eligible routes into true multi-leg driver relays (v1).

    Unlike `mark_paired_routes` (which just lifts the HOS cap on a single
    out-and-back), this rewrites a route into an actual relay: a line-haul leg
    SLC -> meet point, a trailer exchange, and one or more HOS-bounded delivery
    legs run by a satellite-yard driver (plus an optional onward driver). Use
    it when the user asks about driver relays, trailer exchanges, the satellite
    yards, or getting a far Idaho/Montana load to retail inside HOS.

    Two SLC lanes are modeled (the Acme relay design): Boise Valley via
    Bliss, ID (Sundries/Meridian yard) and Montana via Flying J, Idaho Falls
    (Butte, MT yard). Every loaded leg bills the fully-loaded CPM and each
    originating DC/yard earns the $40 yard pay.

    Args:
      route_ids:      restrict to these routes (exact or "R04" prefix). Listed
                      routes relay even if they would fit a single driver.
      force:          relay every lane-eligible route regardless of HOS.
      solo_cap_hours: single-driver cap used to trigger + bound each leg
                      (default: workbook max_driver_hours, 11h).

    Returns per-route relay plans (legs, drivers, miles, cost vs the original
    single-driver route) plus `assumptions` and `open_questions` — this is a v1
    that does NOT yet model precise HOS, the winter travel factor, or
    meet-point scheduling, so always surface the open questions to the user.
    """
    body: dict[str, Any] = {}
    if route_ids:                 body["route_ids"] = route_ids
    if force:                     body["force"] = True
    if solo_cap_hours is not None: body["solo_cap_hours"] = solo_cap_hours
    return await _post(f"/api/relay/{session_id}", json=body)


@mcp.tool()
async def explain(session_id: str, route_id: str) -> dict:
    """Get a human-readable rationale for a specific route."""
    return await _get(f"/api/explain/{session_id}/{route_id}")


@mcp.tool()
async def compare(session_a: str, session_b: str) -> dict:
    """Compare two optimization sessions side-by-side.

    Returns route/miles/cost/savings deltas plus per-session summaries.
    For "current vs naive baseline" insight, read `naive_baseline` + `savings_*`
    fields directly from the optimization result instead.
    """
    client, base = _client_and_url()
    r = await client.post(
        f"{base}/api/compare",
        params={"session_a": session_a, "session_b": session_b},
    )
    _raise_for_refusal(r)
    return r.json()


@mcp.tool()
async def list_purchase_orders(store_code: str | None = None, max_items: int = 50) -> dict:
    """List recent purchase orders from Cosmos. Optionally filter by store_code."""
    c = _cosmos_container("purchase_orders")
    if c is None:
        return {"items": [], "note": "cosmos not configured for this MCP server"}
    try:
        if store_code:
            items = list(c.query_items(
                query="SELECT TOP @n * FROM c WHERE c.store_code = @sc ORDER BY c.created_at DESC",
                parameters=[{"name": "@n", "value": int(max_items)}, {"name": "@sc", "value": store_code}],
                partition_key=store_code,
            ))
        else:
            items = list(c.query_items(
                query="SELECT TOP @n * FROM c ORDER BY c.created_at DESC",
                parameters=[{"name": "@n", "value": int(max_items)}],
                enable_cross_partition_query=True,
            ))
        return {"items": items, "count": len(items)}
    except Exception as e:
        return {"items": [], "error": str(e)}


@mcp.tool()
async def move_stops(
    session_id: str,
    stop_location_code: str = "",
    from_route_id: str = "",
    to_route_id: str = "",
    target_index: int | None = None,
    stop_location_codes: list[str] | None = None,
    move_all_stops: bool = False,
    order_ids: list[str] | None = None,
    split_cube: float | None = None,
    split_pallets: float | None = None,
    split_weight_lbs: float | None = None,
    new_trailer_config: str | None = None,
    acknowledge_over_cube_reason: str | None = None,
    set_trailer_config: str | None = None,
    undo: bool = False,
    reset_to_engine_solve: bool = False,
) -> dict:
    """Deterministic manual route edits WITHOUT re-solving the VRP.

    Prefer this over ``reoptimize`` whenever the router wants to move all or
    portions of one route to another route, combine split-store pieces onto one
    truck, spin off a stop/slice onto a new truck, swap a route's trailer size,
    or undo/reset manual edits. Sub-second, preserves the rest of the plan,
    uses the plan's road matrix where cached (great-circle fallback only on
    uncached legs), and re-runs validation and trailer load planning.

    Supported operations:
      * Whole-stop move or same-route reorder: pass ``stop_location_code``,
        ``from_route_id``, ``to_route_id`` (same id + ``target_index`` to reorder).
        If ``to_route_id`` already visits that store, the stops coalesce cleanly.
      * Partial stop move: pass ``stop_location_code`` plus either ``order_ids``
        (specific PO/commodity lines) or ``split_cube`` / ``split_weight_lbs``
        to move only part of the stop's freight onto ``to_route_id``.
      * Multi-stop or whole-route merge: pass ``stop_location_codes`` or
        ``move_all_stops=True`` to move multiple/all stops from ``from_route_id``
        onto ``to_route_id``.
      * Spin off onto a new route: pass ``to_route_id="__new__"`` (optional
        ``new_trailer_config``, e.g. ``"53'"`` or ``"48+28"``).
      * Warehouse-approved over-cube: pass ``acknowledge_over_cube_reason`` when
        the router confirms warehouse agreement to exceed the cube cap.
      * Swap trailer equipment on ``from_route_id``: pass ``set_trailer_config``.
      * Undo / reset: pass ``undo=True`` or ``reset_to_engine_solve=True``.
    """
    body: dict[str, Any] = {}
    if undo:
        body["undo"] = True
    elif reset_to_engine_solve:
        body["reset_to_engine_solve"] = True
    elif set_trailer_config:
        body["from_route_id"] = from_route_id
        body["set_trailer_config"] = set_trailer_config
    else:
        body["from_route_id"] = from_route_id
        body["to_route_id"] = to_route_id
        if stop_location_code:
            body["stop_location_code"] = stop_location_code
        if stop_location_codes:
            body["stop_location_codes"] = stop_location_codes
        if move_all_stops:
            body["move_all_stops"] = True
        if target_index is not None:
            body["target_index"] = target_index
        if order_ids:
            body["order_ids"] = order_ids
        if split_cube is not None:
            body["split_cube"] = split_cube
        if split_pallets is not None:
            body["split_pallets"] = split_pallets
        if split_weight_lbs is not None:
            body["split_weight_lbs"] = split_weight_lbs
        if new_trailer_config:
            body["new_trailer_config"] = new_trailer_config
        if acknowledge_over_cube_reason:
            body["acknowledge_over_cube_reason"] = acknowledge_over_cube_reason
    return await _post(f"/api/move-stops/{session_id}", json=body)


@mcp.tool()
async def get_manifest_json(session_id: str) -> dict:
    """Return the schema-versioned WMS / TMS ingest envelope for the current plan.

    Use this when the dispatcher asks "can our WMS consume this?",
    "give me the JSON for ingest", or "what's the stable output
    contract?". The same payload is downloadable at
    `/api/runs/{session_id}/manifest.json`.

    Shape:
      {
        "schema_version": "1.1",
        "session_id": "<sid>",
        "generated_at": "<ISO-8601 UTC>",
        "result": { ... full OptimizationResult ... }
      }

    A set of doubles carries pup_route_number and trailer_loads: the lead
    and pup, each with its route number, stores and order lines (1.1).
    Downstream consumers should read `schema_version` and refuse to
    ingest an unexpected major version (e.g., a 2.x payload).
    """
    return await _get(f"/api/runs/{session_id}/manifest.json")


@mcp.tool()
async def get_optimization_run(session_id: str) -> dict:
    """Fetch the latest persisted optimization run for a session_id from Cosmos."""
    c = _cosmos_container("optimization_runs")
    if c is None:
        return {"run": None, "note": "cosmos not configured for this MCP server"}
    try:
        items = list(c.query_items(
            query="SELECT TOP 1 * FROM c WHERE c.session_id = @sid ORDER BY c.created_at DESC",
            parameters=[{"name": "@sid", "value": session_id}],
            partition_key=session_id,
        ))
        return {"run": items[0] if items else None}
    except Exception as e:
        return {"run": None, "error": str(e)}


@mcp.tool()
async def get_staffing(session_id: str) -> dict:
    """Return the parsed Driver Schedule + per-store length restriction
    reference data for the current session.

    Use this when the dispatcher asks about daily driver / trailer
    capacity ("how many doubles do we have Tuesday?"), the combo-store
    list, or per-store trailer-length caps. The same payload backs the
    UI "Daily staffing" panel.

    Response shape:
      {
        session_id, combo_eligible_count,
        profiles: [
          { day_of_week, max_doubles_fresh, max_singles_fresh,
            max_doubles_frozen, max_singles_frozen,
            max_doubles_grocery, max_singles_grocery,
            combo_eligible_stores: [...] }
        ],
        available_trailer_sizes_ft: [int, ...],
        allowed_lcv_combos: ["53+34", ...],
        store_restrictions: [
          { store_code, state,
            max_single_trailer_ft, max_lcv_relay_ft, max_lcv_dsd_ft }
        ]
      }
    """
    return await _get(f"/api/staffing/{session_id}")


@mcp.tool()
async def update_staffing(
    session_id: str,
    profiles: list[dict],
    revalidate: bool = True,
    plan_day_of_week: str | None = None,
) -> dict:
    """Patch one or more daily profiles' driver / trailer caps and
    optionally re-run validation in place.

    Each entry in `profiles` is a dict with a required `day_of_week` (SUN /
    MON / ... / SAT) plus any subset of:
      max_doubles_fresh, max_singles_fresh,
      max_doubles_frozen, max_singles_frozen,
      max_doubles_grocery, max_singles_grocery,
      combo_eligible_stores: [str, ...]

    When `revalidate=true` (default), the server re-runs the validator
    against `plan_day_of_week` (or the first loaded profile when omitted)
    and the response carries the refreshed `result` envelope. Use this
    when the dispatcher says "drop tomorrow's Frozen doubles by 1" or
    similar — it's faster than re-uploading the workbook. When the plan's
    staffing policy is active the save re-plans the board with the plan's own
    search (up to about a minute); otherwise it answers in a second or two.
    """
    body: dict[str, Any] = {
        "profiles": profiles,
        "revalidate": revalidate,
    }
    if plan_day_of_week is not None:
        body["plan_day_of_week"] = plan_day_of_week
    return await _resolve("PUT", f"/api/staffing/{session_id}/async", json=body)


@mcp.tool()
async def get_combo_eligible_stores(session_id: str) -> dict:
    """Return the list of stores eligible for cross-temperature combo
    trailers (Fresh+Grocery or Frozen+Grocery).

    Sourced from the Driver Schedule workbook's "Grocery/Frozen Combo
    Stores" sub-blocks, unioned across every day-of-week sheet. A store
    only carries a combo trailer when (a) it's in this list, and (b) it
    has demand in both halves of an allowed pair on the day in question.
    Fresh+Frozen is NOT a permitted combination.

    Response shape:
      {
        session_id,
        count,
        stores: [str, ...]   # store_codes
      }
    """
    s = await _get(f"/api/staffing/{session_id}")
    # Union across all loaded day profiles.
    union: list[str] = []
    seen: set[str] = set()
    for p in s.get("profiles") or []:
        for code in p.get("combo_eligible_stores") or []:
            code = str(code)
            if code not in seen:
                seen.add(code)
                union.append(code)
    return {
        "session_id": session_id,
        "count": len(union),
        "stores": union,
    }


if __name__ == "__main__":
    log.info("starting MCP server backend=%s cosmos=%s", BACKEND_URL, bool(COSMOS_ENDPOINT))
    # Streamable HTTP transport (preferred for hosted MCP servers).
    # FastMCP exposes /mcp endpoint for the streamable-http transport.
    mcp.run(transport="streamable-http")
