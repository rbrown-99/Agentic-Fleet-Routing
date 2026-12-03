"""Routing Copilot chat proxy backed by the R-MCP server.

The frontend chat flows:

    user types prompt
        → POST /api/mcp/chat  {server: 'R', prompt, session_id?, result?}
        → the approved model (GPT-6.1 Terra by default) selects and calls
          tools exposed by R-MCP
        → returns {text, server, tool_calls, new_result?}
        → frontend renders the reply

The deterministic `_handle_r()` helper remains for isolated document-routing
tests, but neither public chat endpoint calls it. Production chat runs on an
approved deployment or fails explicitly.
"""
from __future__ import annotations

import json
import logging
import re
import time as _time
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from .. import jobs
from ..mcp_client import McpError, get_client
from ..mcp_registry import REGISTRY, resolve

log = logging.getLogger("api.mcp_chat")

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


def model_label() -> str:
    """Display name of the configured chat model (imports the agent lazily)."""
    try:
        from .agent import model_label as label
        return label()
    except Exception:  # noqa: BLE001 - labels must never break the failure path
        from ..config import settings
        return settings.azure_openai_deployment


def _is_content_filter_error(err: BaseException) -> bool:
    try:
        from .agent import is_content_filter_error
        return is_content_filter_error(err)
    except Exception:  # noqa: BLE001 - classification must never break the failure path
        return "content_filter" in str(err).lower()


# ─── Auth-failure friendly message ────────────────────────────────────────


def _looks_like_unauthorized(err: BaseException | str) -> bool:
    """True when an exception or string indicates the upstream MCP server
    refused us at the HTTP layer (401/403). Used to swap the raw exception
    for a clearer, actionable chat message."""
    s = err if isinstance(err, str) else str(err)
    s_low = s.lower()
    return (
        "401" in s
        or "403" in s
        or "unauthorized" in s_low
        or "forbidden" in s_low
    )


def _looks_like_pna_block(err: BaseException | str) -> bool:
    """True when an exception suggests Azure data-plane public network
    access is disabled (the classic MCAPS overnight governance policy).
    Examples of the strings we see:
      * 'Public network access is disabled and request is not from a
         trusted service nor via an approved private link.'
      * 'ForbiddenByConnection'
      * 'PublicNetworkAccessDisabled'
    """
    s = err if isinstance(err, str) else str(err)
    s_low = s.lower()
    return (
        "forbiddenbyconnection" in s_low
        or "publicnetworkaccess" in s_low
        or "public network access is disabled" in s_low
        or "not from a trusted service" in s_low
    )


def _model_failure_text(err: BaseException) -> str:
    model = model_label()
    if _is_content_filter_error(err):
        return (
            "That request was blocked by the model's content safety filter, so "
            "no tools were run. Ask about routes, plans, rules or costs instead."
        )
    if _looks_like_pna_block(err):
        return (
            f"{model} is unavailable because its Azure endpoint is blocked "
            "by network policy. No fallback model or rules responder was used. "
            "Verify the Foundry private endpoint and private DNS connection."
        )
    if _looks_like_unauthorized(err):
        return (
            f"{model} authentication failed. No fallback model or rules "
            "responder was used. Verify the backend managed identity and the "
            "Cognitive Services OpenAI User role."
        )
    return (
        f"{model} is unavailable: {err}. "
        "No fallback model or rules responder was used."
    )


# ─── Request / response models ────────────────────────────────────────────


class UiContext(BaseModel):
    """Snapshot of what the user has selected / just changed in the UI.

    Pass-through from the chat frontend. Carries:
      * `selected_route_id` — the route currently open in the side drawer.
      * `selected_stop_code` — the stop (location_code) the user clicked
        inside that drawer, if any.
      * `last_move` — the most recent `/api/move-stops` edit the user made,
        if any (so questions like "what did I just change?" have an answer
        without re-reading the considerations strip).
    """
    selected_route_id: str | None = None
    selected_stop_code: str | None = None
    last_move: dict | None = None  # {stop, from, to, at_iso}


class ChatRequest(BaseModel):
    server: str  # 'R' or 'N'
    prompt: str
    session_id: str | None = None
    # Last OptimizeResponse the frontend rendered. We pass it through so
    # intent handlers can use it for context (e.g. "explain my busiest route").
    result: dict | None = None
    # Snapshot of in-page selection state — see UiContext. Optional.
    ui_context: UiContext | None = None


class ToolInvocation(BaseModel):
    server: str
    tool: str
    args: dict[str, Any] = {}
    ok: bool = True
    elapsed_ms: int = 0
    error: str | None = None


class ChatResponse(BaseModel):
    text: str
    server: str
    server_label: str
    tool_calls: list[ToolInvocation] = []
    new_result: dict | None = None
    new_session_id: str | None = None


class ServerInfo(BaseModel):
    id: str
    label: str
    url: str
    description: str


class ToolsResponse(BaseModel):
    server: ServerInfo
    tools: list[dict[str, Any]]


# ─── Public endpoints ─────────────────────────────────────────────────────


@router.get("/servers")
async def list_servers() -> dict[str, list[ServerInfo]]:
    """List the configured MCP servers the toggle can switch between."""
    return {
        "servers": [
            ServerInfo(id=s.id, label=s.label, url=s.url, description=s.description)
            for s in REGISTRY.values()
        ]
    }


@router.get("/tools", response_model=ToolsResponse)
async def list_tools(server: str) -> ToolsResponse:
    """Live tools/list against the chosen MCP server (used to render chip lists)."""
    try:
        cfg = resolve(server)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        client = await get_client(
            cfg.id,
            cfg.url,
            auth_header_name=cfg.auth_header_name,
            auth_header=cfg.auth_header,
        )
        tools = await client.tools_list()
    except McpError as e:
        raise HTTPException(status_code=502, detail=f"{cfg.label} error: {e}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"{cfg.label} unreachable: {e}")
    return ToolsResponse(
        server=ServerInfo(id=cfg.id, label=cfg.label, url=cfg.url, description=cfg.description),
        tools=tools,
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    cfg = resolve(req.server)
    try:
        from .agent import handle_agent

        agent_calls: list[dict[str, Any]] = []
        text, new_result, new_sid = await handle_agent(req, agent_calls)
        return ChatResponse(
            text=text,
            server=cfg.id,
            server_label=cfg.label,
            tool_calls=[ToolInvocation(**call) for call in agent_calls],
            new_result=new_result,
            new_session_id=new_sid,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("%s chat failed", model_label())
        return ChatResponse(
            text=_model_failure_text(e),
            server=cfg.id,
            server_label=cfg.label,
        )


# ─── Streaming chat (SSE) ────────────────────────────────────────────────


def _sse_event(event: str, data: dict[str, Any]) -> bytes:
    """Format one Server-Sent Events frame.

    EventSource splits frames on a blank line; each frame has optional
    ``event:`` + a single-line ``data:`` JSON payload. We include the
    event name on every frame (even the default ``message``) for
    readability on the wire.
    """
    payload = json.dumps(data, separators=(",", ":"), default=str)
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    cfg = resolve(req.server)

    async def event_gen():
        try:
            from .agent import handle_agent_stream

            agent_calls: list[dict[str, Any]] = []
            final_text = ""
            new_result: dict | None = None
            new_sid: str | None = None
            async for event in handle_agent_stream(req, agent_calls):
                if event[0] == "delta":
                    yield _sse_event("delta", {"text": event[1]})
                elif event[0] == "done":
                    final_text = event[1] or ""
                    new_result = event[2]
                    new_sid = event[3]
            yield _sse_event(
                "done",
                {
                    "text": final_text,
                    "server": cfg.id,
                    "server_label": cfg.label,
                    "tool_calls": [
                        ToolInvocation(**call).model_dump() for call in agent_calls
                    ],
                    "new_result": new_result,
                    "new_session_id": new_sid,
                },
            )
        except Exception as e:  # noqa: BLE001
            log.exception("%s streaming chat failed", model_label())
            yield _sse_event(
                "done",
                {
                    "text": _model_failure_text(e),
                    "server": cfg.id,
                    "server_label": cfg.label,
                    "tool_calls": [],
                    "new_result": None,
                    "new_session_id": None,
                },
            )

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ─── Chat as a background job ─────────────────────────────────────────────

# Turns that are running, by plan session. A second question about a plan whose Copilot is still working would run
# its tools again (another re-solve) and race the first on the chat session, so it is refused until the first ends.
_ACTIVE_TURNS: dict[str, str] = {}


async def _run_turn(job_id: str, req: ChatRequest, cfg: Any) -> dict[str, Any]:
    """One chat turn for a job: the reply ``POST /api/mcp/chat`` gives, with the job told what the turn is doing.

    A model or tool failure is a reply too (its text names the model and the cause), as it is on the other chat
    routes; only something this function cannot catch fails the job.
    """
    def progress(stage: str) -> None:
        jobs.touch(job_id, stage=stage)

    agent_calls: list[dict[str, Any]] = []
    try:
        from .agent import handle_agent_stream

        text, new_result, new_sid = "", None, None
        async for event in handle_agent_stream(req, agent_calls, progress):
            if event[0] == "done":
                text, new_result, new_sid = event[1] or "", event[2], event[3]
        reply = ChatResponse(
            text=text,
            server=cfg.id,
            server_label=cfg.label,
            tool_calls=[ToolInvocation(**call) for call in agent_calls],
            new_result=new_result,
            new_session_id=new_sid,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("%s chat failed", model_label())
        reply = ChatResponse(text=_model_failure_text(e), server=cfg.id, server_label=cfg.label)
    return reply.model_dump()


@router.post("/chat/async")
async def chat_async(req: ChatRequest):
    """Start a chat turn as a background job and return its id; poll ``GET /api/optimize/jobs/{id}``.

    The Static Web Apps front door buffers a response and drops any request at about 45 seconds, so a turn that
    waits on the model and on a re-solve cannot be one request: in fleet operating policy a what-if on the October 13 board was
    cut at 45.05 s with HTTP 500 and nothing streamed. The page submits the turn and polls, as it does for an
    optimize. The job's response is what ``POST /api/mcp/chat`` returns, and its ``stage`` says what the turn is
    doing: ``thinking``, ``tool:<name>`` or ``answering``.
    """
    cfg = resolve(req.server)
    session_id = req.session_id or ""
    if session_id in _ACTIVE_TURNS:
        raise HTTPException(
            409,
            "The Copilot is still working on your previous question about this plan. "
            "Wait for its answer, then ask again.",
        )

    async def _turn(job_id: str) -> dict[str, Any]:
        try:
            return await _run_turn(job_id, req, cfg)
        finally:
            if session_id and _ACTIVE_TURNS.get(session_id) == job_id:
                del _ACTIVE_TURNS[session_id]

    job_id = jobs.start_on_loop(session_id, _turn, name="chat")
    if session_id:
        _ACTIVE_TURNS[session_id] = job_id
    return JSONResponse(jobs.accepted(job_id, session_id), status_code=202)


# ─── Tool-call helper ─────────────────────────────────────────────────────


async def _call(server_id: str, url: str, tool: str, args: dict, log_to: list[ToolInvocation]) -> dict:
    import time

    t0 = time.monotonic()
    # Look up the per-server auth header from the registry (sent on every call).
    cfg = REGISTRY.get(server_id)
    try:
        client = await get_client(
            server_id,
            url,
            auth_header_name=cfg.auth_header_name if cfg else "Authorization",
            auth_header=cfg.auth_header if cfg else None,
        )
        result = await client.call_tool(tool, args)
        log_to.append(
            ToolInvocation(
                server=server_id,
                tool=tool,
                args=args,
                ok=True,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        )
        return result
    except Exception as e:  # noqa: BLE001
        log_to.append(
            ToolInvocation(
                server=server_id,
                tool=tool,
                args=args,
                ok=False,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                error=str(e),
            )
        )
        raise


# ─── R-MCP handler ────────────────────────────────────────────────────────


_TRAILER_RX = re.compile(r"(40-40|45-45|48-28|single[\s_]?53|single|double)", re.IGNORECASE)
_STATE_RX = re.compile(r"\b([A-Z]{2})\b")
_ROUTE_RX = re.compile(r"\b(R\d{2}-[A-Za-z0-9_-]+)\b")
_VALID_STATES = {
    "MT","WY","ID","UT","NV","CO","NM","AZ","OR","WA","CA","ND","SD","NE","KS","MN",
    "IA","MO","WI","IL","IN","OH","PA","NY","NJ","VA","NC","SC","GA","FL","AL","MS",
    "LA","TX","OK","AR","TN","KY","WV","MD","DE","CT","RI","MA","NH","VT","ME","MI","AK","HI",
}


def _normalize_trailer(token: str) -> str:
    up = token.upper().replace(" ", "_").rstrip("S")
    if "SINGLE" in up or up.startswith("53"):
        return "SINGLE_53"
    if up == "DOUBLE":
        return "40-40_COMBO"
    return f"{up}_COMBO"


def _summarize(result: dict | None) -> str:
    if not result:
        return ""
    r = result.get("result") or {}
    routes = r.get("total_routes", "?")
    miles = r.get("total_miles") or 0
    cost = r.get("total_cost_usd") or 0
    savings = r.get("savings_percent") or 0
    savings_usd = r.get("savings_usd") or 0
    cube = (r.get("average_cube_utilization") or 0) * 100
    weight = (r.get("average_weight_utilization") or 0) * 100
    secs = r.get("solve_seconds") or 0
    status = r.get("solver_status", "?")
    exceptions = r.get("exceptions") or []
    violations = [e for e in exceptions if e.get("severity") == "VIOLATION"]
    parts = [
        f"**{routes} routes**, {miles:.0f} miles, ${cost:.0f} cost.",
        f"Savings **{savings:.1f}%** (${savings_usd:.0f}) against the naive baseline: one truck per store, no planning, same rates. Not the legacy router's plan.",
        f"Avg cube util {cube:.0f}%, weight util {weight:.0f}%.",
        f"Solved in {secs}s ({status}).",
    ]
    if violations:
        action_keys = {
            e.get("route_id")
            or f"PLAN:{e.get('code')}:{e.get('location_code') or ''}"
            for e in violations
        }
        n_actions = len(action_keys)
        parts.append(
            f"⚠️ **{n_actions} route{'s need' if n_actions != 1 else ' needs'} action** "
            f"({len(violations)} violation check{'s' if len(violations) != 1 else ''}) "
            "— review Analysis & exceptions."
        )
    return "\n".join(parts)


def _busiest_route(result: dict | None) -> dict | None:
    routes = (((result or {}).get("result")) or {}).get("routes") or []
    if not routes:
        return None
    return sorted(routes, key=lambda r: (r.get("cube_utilization") or 0), reverse=True)[0]


async def _handle_r(req: ChatRequest) -> tuple[str, list[ToolInvocation], dict | None, str | None]:
    cfg = resolve("R")
    prompt = req.prompt.strip()
    p = prompt.lower()
    calls: list[ToolInvocation] = []

    # Help
    if re.match(r"^(what can you do|help|capabilities|commands)\b", p):
        return _r_help_text(), calls, None, None

    # Driver relays (v1 multi-leg decomposition). Checked BEFORE the run /
    # optimize intents: "plan relays" starts with "plan" and would otherwise be
    # swallowed by the optimize catch-all below. Matches "plan relays", "driver
    # swap", "trailer exchange", "satellite yard", "meet point". Calls the
    # backend relay endpoint in-process (R-MCP exposes it as `plan_relays`).
    if re.search(r"\b(relay|relays|driver\s*swap|trailer\s*exchange|satellite\s*yard|meet\s*point)\b", p):
        relay_sid = req.session_id
        if not relay_sid:
            return (
                "I need a loaded optimization first — load the current operating "
                "documents in **Data & run**, then ask me to plan relays.",
                calls, None, None,
            )
        force = bool(re.search(r"\b(all|every|force)\b", p))
        try:
            from .relay import relay_endpoint as _relay
            t0 = _time.perf_counter()
            payload = await _relay(relay_sid, {"force": force})
            elapsed = int((_time.perf_counter() - t0) * 1000)
            calls.append(ToolInvocation(
                server="R", tool="plan_relays (local)",
                args={"session_id": relay_sid, "force": force},
                elapsed_ms=elapsed, ok=True,
            ))
            return _format_relays(payload), calls, None, None
        except HTTPException as e:
            return f"Couldn't plan relays: {e.detail}", calls, None, None

    if re.match(r"^(run|start|optimize|plan|go|kick off)", p) or "sample" in p:
        return (
            "Plans now run only from current operating documents. Load one or "
            "more Routable Order Boards in **Data & run**, add the applicable "
            "Store Trailer Restrictions and Driver Schedule, then choose "
            "**Parse + Optimize**.",
            calls, None, None,
        )

    # Need a session for the rest
    sid = req.session_id
    if not sid:
        return (
            "I need a loaded optimization first. Load the current Routable Order "
            "Board and operating workbooks in **Data & run**.",
            calls, None, None,
        )

    # Splits
    if "split" in p:
        result = req.result or await _call(cfg.id, cfg.url, "get_optimization_run", {"session_id": sid}, calls)
        splits = (((result or {}).get("result")) or {}).get("splits") or []
        if not splits:
            return "No stores were split across routes in this plan. ✅", calls, None, None
        lines = [f"**{len(splits)} stores** were split:"]
        for s in splits:
            name = f" ({s['location_name']})" if s.get("location_name") else ""
            lines.append(f"• **{s['location_code']}**{name} on {len(s.get('route_ids', []))} routes — *{s.get('reason')}*")
        return "\n".join(lines), calls, None, None

    # Validate
    if re.search(r"\b(validate|check.*plan|verify|violation)\b", p):
        result = await _call(cfg.id, cfg.url, "validate", {"session_id": sid}, calls)
        v = result.get("violations") or []
        w = result.get("warnings") or []
        i = result.get("info") or []
        head = f"Validation: **{len(v)} violations**, {len(w)} warnings, {len(i)} info notes."
        lines = [head]
        for f in v[:5]:
            lines.append(f"  • {f.get('code')}: {f.get('message')}")
        return "\n".join(lines), calls, None, None

    # Explain busiest / specific
    if re.search(r"explain.*(busiest|highest|biggest|top|fullest|most loaded|first)", p):
        route = _busiest_route(req.result)
        if not route:
            return "I don't have route data in this turn — re-run optimization first.", calls, None, None
        result = await _call(cfg.id, cfg.url, "explain", {"session_id": sid, "route_id": route["route_id"]}, calls)
        return _format_explain(result), calls, None, None
    rmatch = _ROUTE_RX.search(prompt)
    if rmatch and "explain" in p:
        result = await _call(cfg.id, cfg.url, "explain", {"session_id": sid, "route_id": rmatch.group(1)}, calls)
        return _format_explain(result), calls, None, None

    # Reoptimize: drop a trailer config
    tmatch = re.search(r"(?:drop|remove|without|lose|no|down\s+a)\s+(?:a\s+|one\s+|the\s+)?(40-40|45-45|48-28|single[\s_]?53|single|double)", p)
    if tmatch:
        cfg_trailer = _normalize_trailer(tmatch.group(1))
        result = await _call(cfg.id, cfg.url, "reoptimize", {"session_id": sid, "remove_trailer_configs": [cfg_trailer]}, calls)
        sid_new = result.get("session_id", sid)
        return f"Re-ran with **{cfg_trailer} unavailable**.\n\n" + _summarize(result), calls, result, sid_new

    # Reoptimize: drop a location
    loc = re.search(r"\b([A-Z]{3,4}-[A-Z]{2}-[A-Z0-9]{3,5})\b", prompt)
    if loc and re.search(r"(drop|skip|remove|exclude|close)", p):
        result = await _call(cfg.id, cfg.url, "reoptimize", {"session_id": sid, "remove_locations": [loc.group(1)]}, calls)
        return f"Re-ran with **{loc.group(1)} dropped**.\n\n" + _summarize(result), calls, result, result.get("session_id", sid)

    # Cost efficiency / consolidation (2026-06-16 feedback): "are we using the
    # most cost-efficient trailers", "why are long hauls on short trailers",
    # "why sets vs singles", "consolidate the area". Answer from the snapshot.
    if re.search(
        r"(cost.?efficien|most cost|consolidat|combine|why.*(set|short|small|larg|big).*trailer|"
        r"short trailer|larg(?:e|est) trailer|biggest trailer|unlimited|how many trailers|trailer counts)",
        p,
    ):
        result = req.result or await _call(cfg.id, cfg.url, "get_optimization_run", {"session_id": sid}, calls)
        inner = ((result or {}).get("result")) or {}
        return _format_consolidation(inner), calls, None, None

    # Compare current plan against its naive baseline.
    # We synthesize this locally from the optimization envelope (no MCP roundtrip)
    # because the result already carries a `naive_baseline` (one truck per
    # (store, temp_group)) plus `savings_usd` / `savings_percent`. The backend's
    # `/api/compare` endpoint diffs two *arbitrary* session ids and there is no
    # "baseline session" stored, so it can't answer this chip.
    if re.search(r"\b(compare|baseline|vs\b)\b", p):
        result = req.result or await _call(cfg.id, cfg.url, "get_optimization_run", {"session_id": sid}, calls)
        inner = ((result or {}).get("result")) or {}
        naive = inner.get("naive_baseline") or {}
        if not naive:
            return "I don't have baseline data in this turn — re-run optimization first.", calls, None, None
        return _format_compare_local(inner, naive), calls, None, None

    # Default
    return (
        f"I didn't match that to a {cfg.label} tool. Try one of the chips below, or ask: "
        "*\"validate this plan\"*, *\"explain my busiest route\"*, *\"drop 45-45\"*, *\"compare to baseline\"*.",
        calls, None, None,
    )


def _format_consolidation(inner: dict) -> str:
    """Explain the cost-as-the-driver objective + how consolidated this plan is.

    Answers the 2026-06-16 customer feedback ("most cost-efficient routing",
    "why short trailers on long hauls", "do you assume unlimited trailers")
    straight from the optimization snapshot — no MCP roundtrip needed.
    """
    routes = inner.get("routes") or []
    if not routes:
        return "I don't have route data in this turn — re-run optimization first."
    sets = [r for r in routes if "+" in (r.get("trailer_config") or "")]
    singles = [r for r in routes if "+" not in (r.get("trailer_config") or "")]
    savings = inner.get("savings_percent")
    cubes = [r.get("cube_utilization") or 0 for r in routes]
    avg_cube = (sum(cubes) / len(cubes)) if cubes else 0.0
    save_txt = (
        f" — **{savings:.1f}%** under the one-truck-per-store baseline"
        if isinstance(savings, (int, float)) else ""
    )
    return "\n\n".join([
        "**Cost is the driver here, not cube/weight fill.** The optimizer "
        "minimizes total operating cost: long hauls bill CPM (**$3.73/mi** "
        "doubles, **$3.63/mi** singles), short/local routes bill **$31.50/"
        "driver-hour**, plus **$23.50** per delivery (the hook at the DC is "
        "free) and a one-time **$40** yard pay per route. It is not trying to "
        "max out the biggest trailer; fill just falls out of the cheapest plan.",
        f"This plan runs **{len(routes)} trucks** "
        f"({len(sets)} sets/LCVs, {len(singles)} singles), avg cube util "
        f"**{avg_cube * 100:.0f}%**{save_txt}.",
        "A set costs **+$0.10/mi more** than a single, but one set replaces two "
        "singles — one round trip and one yard pay instead of two — so on a long "
        "haul the set is far cheaper. That per-mile math is what consolidates a "
        "geographic area onto the fewest, largest trailers/sets.",
        "Fleet is treated as **unlimited** today (it never runs out of a trailer "
        "or set). Load a **Driver Schedule** to get `DAILY_CAPACITY_EXCEEDED` "
        "warnings where the plan out-runs the day's scheduled doubles/singles; "
        "hard per-set counts (and a future PINC/YMS feed) are how we'd route "
        "within a fixed fleet.",
        "If two short trailers ride the same lane, it's a **hard constraint** "
        "(cold chain, a per-store trailer-length cap, a state combo rule, or a "
        "delivery window) — ask *\"why didn't store X and Y consolidate?\"*",
    ])


def _r_help_text() -> str:
    return (
        "**R-MCP** wraps the routing backend. I can:\n"
        "• **Review an uploaded plan** — load current documents in **Data & run**\n"
        "• **Validate** the current plan — `validate`\n"
        "• **Explain** a route — `explain`\n"
        "• **Reoptimize** with knobs — `reoptimize` (drop trailers / stores)\n"
        "• **Plan driver relays** — `plan_relays` (far ID/MT lanes: line-haul + trailer exchange + yard driver)\n"
        "• **Compare** to baseline — `compare`\n"
        "• **List splits** from the persisted run — `get_optimization_run`"
    )


def _format_relays(payload: dict) -> str:
    """Summarize a /api/relay response for the chat surface."""
    relay = (payload or {}).get("relay") or {}
    plans = relay.get("plans") or []
    if not plans:
        return (
            "No relay-eligible routes in this plan — none serve the Boise Valley "
            "or Montana relay lanes (or none exceed a single driver's hours). "
            "Say *\"relay all lane routes\"* to force a relay anyway."
        )
    lines = [payload.get("summary") or f"{len(plans)} relay(s)."]
    for pl in plans[:6]:
        fit = "fits HOS" if pl.get("fits_hos") else "needs another driver"
        lines.append(
            f"\n**{pl.get('source_route_id')}** — {pl.get('lane_name')}\n"
            f"  {pl.get('n_drivers')} drivers, worst leg {pl.get('max_leg_drive_hours')}h "
            f"(solo day was {pl.get('original_drive_hours')}h) — {fit}; "
            f"relay ${pl.get('total_cost_usd'):,.0f} vs single ${pl.get('original_cost_usd'):,.0f}"
        )
    oq = relay.get("open_questions") or []
    if oq:
        lines.append("\n_Still to confirm with the customer:_ " + "; ".join(oq[:3]))
    return "\n".join(lines)


def _format_explain(ex: dict) -> str:
    lines = [
        f"**{ex.get('route_id')}** — {ex.get('trailer_config')}, {ex.get('temperature_group')}, {ex.get('stop_count')} stops.",
        f"{ex.get('total_miles')} miles • ${ex.get('estimated_cost_usd')} • states: {', '.join(ex.get('states_traversed') or [])}.",
        f"Weight {ex.get('weight_lbs')} / {ex.get('weight_capacity_lbs_effective')} lbs ({ex.get('weight_utilization_pct')}%). "
        f"Cube {ex.get('cube')} / {ex.get('cube_capacity_effective')} ({ex.get('cube_utilization_pct')}%).",
    ]
    for r in (ex.get("rationale") or []):
        if r:
            lines.append(f"• {r}")
    return "\n".join(lines)


def _format_compare_local(cur: dict, base: dict) -> str:
    """Format the current optimized plan vs its naive 'one truck per (store, temp_group)' baseline.

    Uses fields straight from `OptimizationResult` (no MCP roundtrip).
    """
    routes_cur = int(cur.get("total_routes", 0) or 0)
    routes_base = int(base.get("total_routes", 0) or 0)
    miles_cur = float(cur.get("total_miles", 0) or 0)
    miles_base = float(base.get("total_miles", 0) or 0)
    cost_cur = float(cur.get("total_cost_usd", 0) or 0)
    cost_base = float(base.get("total_cost_usd", 0) or 0)
    sav_usd = float(cur.get("savings_usd", 0) or 0)
    sav_pct = float(cur.get("savings_percent", 0) or 0)
    cube_util = float(cur.get("average_cube_utilization", 0) or 0)
    lines = [
        "**Optimized plan vs naive baseline** _(a simple no-planning version of the day: one round-trip truck per store, "
        "more when the freight can't ride together or won't fit the largest trailer, at the same rates; "
        "not the legacy router's plan or the previous plan)_",
        f"• Routes: **{routes_cur}** vs {routes_base}  (Δ {routes_cur - routes_base:+d})",
        f"• Miles:  **{miles_cur:,.0f}** vs {miles_base:,.0f}  (Δ {miles_cur - miles_base:+,.0f})",
        f"• Cost:   **${cost_cur:,.0f}** vs ${cost_base:,.0f}  (Δ ${cost_cur - cost_base:+,.0f})",
        f"• **Savings: {sav_pct:.1f}% (${sav_usd:,.0f})** — avg cube util {cube_util*100:.0f}%",
    ]
    return "\n".join(lines)
