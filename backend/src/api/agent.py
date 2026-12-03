"""LLM-backed agent path for ``/api/mcp/chat`` — built on the
**Microsoft Agent Framework** (``agent-framework-core`` +
``agent-framework-openai`` + ``mcp``).

Both chat endpoints route through :func:`handle_agent`; production chat runs
on an approved deployment (``AZURE_OPENAI_APPROVED_DEPLOYMENTS``, GPT-6.1 Terra
by default with GPT-6 Luna and GPT-5.6 Terra as rollbacks) or fails explicitly.

End-to-end flow (per request):

1. Resolve the active MCP server from ``req.server``. Only R-MCP ships,
   so this always resolves to R-MCP (see ``mcp_registry.REGISTRY``).
2. Open an :class:`agent_framework.MCPStreamableHTTPTool` against that
   server. The framework discovers tools via the MCP ``tools/list``
   handshake and exposes them as ``FunctionTool`` instances.
3. Build an :class:`agent_framework.Agent` around an
   :class:`agent_framework.openai.OpenAIChatClient` (Azure-routed via
   ``azure_endpoint`` + ``api_version``; API key or managed identity).
4. Run the agent with one ``FunctionMiddleware`` attached that:
     - injects ``session_id`` into tool calls whose schema asks for it,
     - times every call and appends a ``ToolInvocation``-shaped dict
       to the caller's ``log_calls`` list (for UI rendering),
     - re-raises errors so the framework returns them to the model.
5. A ``parse_tool_results`` callback on the MCP tool intercepts each
   raw MCP ``CallToolResult``, captures the optimization payload + any
   ``session_id`` for the UI, and truncates oversized JSON to keep the
   second LLM turn inside the context window.
6. Return ``(text, new_result, new_session_id)``.

When Azure OpenAI is not configured (no endpoint set, no credential),
this module raises :class:`AgentConfigError` and ``mcp_chat`` falls back
to the deterministic regex matcher — the demo keeps working with no LLM
env vars in place.

Production notes
----------------
* The MCP tool is opened with ``async with`` per request. This costs one
  extra ``tools/list`` roundtrip per chat (~150-300 ms against the
  Container Apps-hosted MCP servers). It eliminates an entire class of
  stale-connection bugs and makes the lifecycle obvious to anyone
  reading the handler. If you ever need to drop that overhead, cache a
  single ``MCPStreamableHTTPTool`` per ``server_id`` and call
  ``connect()`` once at FastAPI startup — but you must then move the
  ``parse_tool_results`` capture dict and the middleware closure into a
  ``contextvars.ContextVar`` because the MCP tool is shared.
* The :class:`OpenAIChatClient` is cached for the process lifetime. It
  is just config + an ``httpx.AsyncClient`` under the hood.
* All four behaviors the regex path used to depend on
  (``session_id`` injection, ``log_calls`` capture, 12 kB result
  truncation, ``new_result`` / ``new_session_id`` extraction) are
  preserved here so the frontend contract in
  ``frontend/src/services/mcpClient.ts`` is unchanged.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, TYPE_CHECKING

import httpx

from ..config import settings
from ..mcp_registry import resolve
from ..privacy import neutralize_names

# Runtime import: ``function_middleware`` is required as a decorator on
# the per-request middleware closure below. Without the decorator, the
# framework tries to infer the middleware type from the parameter
# annotation, which fails under ``from __future__ import annotations``
# because the annotation is a string at runtime.
from agent_framework import AgentSession, function_middleware

if TYPE_CHECKING:  # pragma: no cover - typing-only imports
    from agent_framework import FunctionInvocationContext
    from agent_framework.openai import OpenAIChatClient
    from mcp import types as mcp_types

log = logging.getLogger("api.agent")


class AgentConfigError(RuntimeError):
    """Raised when Azure OpenAI isn't configured for the agent path."""


# ─── Chat memory: AgentSession store keyed by VRP session_id ───────────
#
# The Agent Framework's default ``InMemoryHistoryProvider`` accumulates
# user/assistant messages into ``AgentSession.state["messages"]``. Reusing
# the same session across requests is the cheapest possible way to give
# the dispatcher chat continuity (\"about that route I asked earlier…\")
# without standing up Foundry-managed memory or a Redis history provider.
#
# Per-process, TTL'd, capped. Lost on container restart — fine for the
# demo. If multi-turn memory ever needs to survive restarts or fan out
# across worker processes, swap this for a RedisHistoryProvider.

_AGENT_SESSION_TTL_SECONDS = 60 * 60  # 1 hour idle
_AGENT_SESSION_MAX_ENTRIES = 256

_AGENT_SESSIONS: dict[str, tuple[AgentSession, float]] = {}


def _evict_expired_sessions(now: float) -> None:
    """Drop sessions idle past the TTL and enforce the entry cap by
    evicting the oldest. Called on every session access."""
    expired = [
        sid
        for sid, (_, last) in _AGENT_SESSIONS.items()
        if now - last > _AGENT_SESSION_TTL_SECONDS
    ]
    for sid in expired:
        _AGENT_SESSIONS.pop(sid, None)
    overflow = len(_AGENT_SESSIONS) - _AGENT_SESSION_MAX_ENTRIES
    if overflow > 0:
        oldest = sorted(_AGENT_SESSIONS.items(), key=lambda kv: kv[1][1])[
            :overflow
        ]
        for sid, _ in oldest:
            _AGENT_SESSIONS.pop(sid, None)


def _get_or_create_agent_session(session_id: str | None) -> AgentSession | None:
    """Return a sticky ``AgentSession`` for the given VRP ``session_id``.

    Returns ``None`` when ``session_id`` is falsy — the caller passes
    that straight through to ``agent.run(session=...)``, which is the
    framework's default (transient per-turn session, stateless across
    requests). Pre-optimize chat lands here today; multi-turn memory
    kicks in once an optimization run has produced a ``session_id``.

    Concurrency: this assumes one in-flight chat request per
    ``session_id`` at a time, which is true for a single dispatcher UI.
    Two overlapping requests for the same session would race on
    ``session.state`` — the worst case is jumbled history, not a crash.
    """
    if not session_id:
        return None
    now = time.monotonic()
    _evict_expired_sessions(now)
    existing = _AGENT_SESSIONS.get(session_id)
    if existing is not None:
        session, _ = existing
        _AGENT_SESSIONS[session_id] = (session, now)
        return session
    session = AgentSession(session_id=session_id)
    _AGENT_SESSIONS[session_id] = (session, now)
    return session


def _copy_agent_state(state: dict[str, Any]) -> dict[str, Any]:
    """Copy a session's state far enough to roll it back: providers replace
    their message lists rather than editing them in place."""
    return {
        key: (
            {name: (list(item) if isinstance(item, list) else item) for name, item in value.items()}
            if isinstance(value, dict) else value
        )
        for key, value in state.items()
    }


def _checkpoint_agent_session(
    session: AgentSession | None,
) -> tuple[str | None, dict[str, Any]] | None:
    """What a chat turn that fails or is cut off rolls the session back to.

    While a turn streams, the framework records the Responses API id on the
    session. A turn cut off with a tool still running (the Static Web Apps
    front door drops a request at about 45 seconds) leaves that id on a
    response whose tool call never got its output, and every later turn fails
    with "No tool output found for function call" until the app restarts.
    """
    if session is None:
        return None
    return session.service_session_id, _copy_agent_state(session.state)


def _restore_agent_session(
    session: AgentSession | None,
    checkpoint: tuple[str | None, dict[str, Any]] | None,
) -> None:
    if session is None or checkpoint is None:
        return
    service_session_id, state = checkpoint
    session.service_session_id = service_session_id
    session.state.clear()
    session.state.update(state)


def _forget_agent_session(session_id: str | None) -> None:
    if session_id:
        _AGENT_SESSIONS.pop(session_id, None)


def _is_orphaned_tool_call(error: BaseException | None) -> bool:
    """True when the model service refused a turn because the session's
    previous response ended on a tool call that has no output."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if "no tool output found for function call" in str(error).lower():
            return True
        error = error.__cause__ or error.__context__
    return False


# ─── System prompt assembly (unchanged from prior implementation) ──────

_SYSTEM_PROMPT_CACHE: str | None = None


def _load_system_prompt() -> str:
    """Concatenate the persona prompt + grounding docs into one system
    message. Read once at first call, then cached for process lifetime."""
    base = Path(__file__).resolve().parents[2]  # backend/
    prompt_path = (base / settings.agent_system_prompt_path).resolve()
    grounding_dir = (base / settings.agent_grounding_dir).resolve()

    parts: list[str] = []

    if prompt_path.is_file():
        parts.append(prompt_path.read_text(encoding="utf-8").strip())
    else:
        log.warning("agent system prompt not found at %s", prompt_path)
        parts.append(
            "You are the Agentic Fleet Routing Agent, a dispatcher's "
            "copilot. Use the available tools to answer concisely."
        )

    if grounding_dir.is_dir():
        for md in sorted(grounding_dir.glob("*.md")):
            try:
                body = md.read_text(encoding="utf-8").strip()
            except OSError as e:
                log.warning("could not read grounding doc %s: %s", md, e)
                continue
            parts.append(f"\n\n---\n# Grounding — {md.stem}\n\n{body}")
    else:
        log.warning("grounding dir not found at %s", grounding_dir)

    parts.append(
        "\n\n---\n# Output rules (system-enforced)\n\n"
        "* **Prefer the Active context snapshot.** The system message "
        "below includes a compact KPI + top-routes + exceptions snapshot "
        "of the current optimization. If that snapshot already answers "
        "the dispatcher's question (e.g., \"Explain my busiest route\", "
        "\"How many splits?\", \"What's my total cost?\", \"Why is R03 "
        "on a single instead of a combo?\", \"What's inside stop 4 on "
        "R02?\"), answer directly from it — do not waste a tool call.\n"
        "* **Use the tools when the snapshot isn't enough.** Call "
        "`validate` for rule checks, `reoptimize` for what-if changes, "
        "`explain` for per-route rationale, `optimize` to re-run from "
        "scratch, etc. Never invent route IDs, costs, stop counts, "
        "splits, or savings numbers. If the data isn't in the snapshot "
        "or a tool result, say so.\n"
        "* **Name organizations, not people.** Attribute customer answers "
        "and decisions to Acme and pilot decisions to Microsoft; do "
        "not name individual people.\n"
        "* **Ask once when ambiguous.** If a prompt could mean two "
        "different tool calls, ask one short clarifying question instead "
        "of guessing.\n"
        "* **Be brief.** Default to <200 words. Use markdown bullets for "
        "route lists, exception tables, and trade-offs.\n"
        "* **Tools come from R-MCP.** All routing and optimization tools "
        "run against R-MCP. If the user asks for something outside those "
        "tools, say so plainly rather than inventing a result.\n"
        "* **Lead with the bottom line.** When summarizing an "
        "optimization run: route count, total cost, savings vs naive, "
        "then exceptions.\n"
        "* **HOS remedies and paired-driver requests.** SLC does not "
        "normally staff teams, and a layover that misses a retail window "
        "is not runnable. For a generic HOS question, recommend an "
        "available relay turn on configured Boise/Montana lanes and "
        "re-cluster or split off-lane routes. Call `mark_paired_routes` "
        "only when the dispatcher explicitly asks to model a future/manual "
        "paired-driver, team, or sleeper-cab scenario. Use "
        "`all_candidates: true` only for an explicit broad pairing request "
        "such as \"pair all\"; use `route_ids: [...]` for named routes. "
        "Explain that the 20h cap is a placeholder, not the true alternating "
        "sleeper-berth/weekly-HOS model, and that pairing does not repair "
        "window-risk or late arrivals.\n"
        "* **Relay-only stores (SLC).** 22901, 22909 and 22940 ride only relay "
        "loads. When no relay turn is left for "
        "one, the optimizer moves it onto a relay load in its lane and, if that "
        "load is full, moves other stores off it onto the store's old route, "
        "which runs direct from SLC. The "
        "`Relay-only stores:` consideration names each move. "
        "`RELAY_ONLY_STORE_NOT_RELAYED` cannot be accepted; when it remains, "
        "point the dispatcher to a relay turn in Daily staffing and a "
        "re-optimize. A manual `move_stops` clears the relay on both edited "
        "routes, so it does not fix this finding.\n"
        "* **Move a stop between routes.** When the dispatcher says "
        "\"move ACM-UT-A123 from R04 to R09\", \"put that store on the "
        "other truck\", or otherwise asserts a manual reassignment, call "
        "`move_stops` — NOT `reoptimize`. It's deterministic, sub-second, "
        "and re-validates both edited routes. Read the selected mixing policy: "
        "open mode permits cross-temperature moves; bulkhead mode requires "
        "the same temperature_group. Yard-paired and consolidated routes require "
        "a replan rather than a manual stop move. After the call, mention that mileage on "
        "edited routes is haversine (the `result.considerations` field "
        "says so).\n"
        "* **WMS / TMS handoff.** When the dispatcher asks \"can our "
        "WMS consume this?\", \"give me the JSON for ingest\", or "
        "\"what's the stable output contract?\", call `get_manifest_json` "
        "and report the `schema_version` field plus a one-line shape "
        "summary. The same payload is downloadable at "
        "`/api/runs/{session_id}/manifest.json` if they want a URL.\n"
        "* **Drill into a stop's order lines.** Each `route.stops[i]` "
        "in the snapshot carries an `orders[]` array (order_id, "
        "commodity_group, temperature_group, weight_lbs, cube, cases). "
        "Answer \"what's actually inside stop 4 on R02?\" directly — no "
        "tool call needed.\n"
        "* **Trailer right-sizing pill.** Any route with `rightsized_from` "
        "populated was swapped post-solve to a smaller trailer that still "
        "fit its load (e.g. near-empty 45+45 combo collapsed to a single "
        "53'). Mention it on first reference when the user asks about "
        "trailer choice, and quote the \"Trailer right-sizing: N "
        "route(s)...\" line in `result.considerations`.\n"
        "* **File uploads are UI-only.** Do not try to call tools to "
        "upload files. For new orders, point the user at the upload box "
        "(which accepts multiple Routable Order Boards in one shot). For "
        "adding orders mid-session, point them at the **Append Orders "
        "panel** under the upload box — backend re-runs the optimizer and "
        "preserves the session_id.\n"
        "* **Commodity mixing (customer feedback 2026-09-17).** Read "
        "`result.commodity_mixing_policy` before explaining a combination. "
        "`open` is the current pilot default: all commodities and stores may "
        "co-load, including across stores, without a combo list or Driver "
        "Schedule prerequisite. The list remains stored but is NOT applied. "
        "Do not blame combo eligibility for an unmerged route in open mode. "
        "Inspect capacity, windows, corridors, equipment, HOS, and cost. "
        "Original per-order temperature labels remain in stop manifests. "
        "Open planning does not certify physical loading, temperature "
        "setpoints, or dual-temp equipment. Ask dispatch to confirm whether "
        "the new policy supersedes the August Fresh+Frozen one-box restriction.\n"
        "* **Store-specific combo-list mode is retained.** `bulkhead` applies "
        "the active routing day's eligibility list and the legacy Fresh+Grocery "
        "or Frozen+Grocery one-box layouts. Fresh+Frozen remains separate in "
        "this mode; cold freight is in the nose behind a removable bulkhead. "
        "Cross-store pairs are supported when every store is eligible and "
        "capacity, direction, windows, miles, and cost permit. At SLC a "
        "trailer's Frozen store is kept as its last stop (Acme SLC "
        "SLC-R15); no other commodity-specific unloading order is enforced. Do not switch policy on behalf of "
        "the dispatcher or claim a sub-1% benchmark without matched inputs, "
        "a defined metric, and final customer-plan evidence.\n"
        "* **Store mail and Grocery Distributor never share a trailer with Frozen (SLC, "
        "Fleet operating policy"
        "with Fresh or Grocery, never in the same trailer as Frozen. On a set of "
        "doubles, mail or Distributor may ride in one trailer while Frozen rides in the "
        "other. Frozen means lines from the Frozen board; freezer lines "
        "on the Fresh or Grocery board (FR Fish, Ice, DIST FRO) are not Frozen "
        "here, pending confirmation. With the combo list on, a store whose Grocery "
        "rides with Frozen sends mail/Distributor with its Fresh. On single trailers a "
        "store with both gets a separate Frozen delivery (split reason "
        "`dist_mail_not_with_frozen`), and a manual move that puts both in one "
        "trailer raises `DIST_MAIL_WITH_FROZEN`, which cannot be accepted with a "
        "reason. Plans saved before 2026-10-01 lack the board field and are not "
        "checked until re-optimized.\n"
        "* **Stores split for capacity.** A store whose freight is over one "
        "trailer by weight or cube, or over the largest trailer it can "
        "receive, rides on two or more routes (`result.splits` reasons "
        "`weight_over_one_trailer`, `cube_over_one_trailer`, "
        "`over_store_trailer_limit`). Each of those routes carries an even "
        "share of every order line for the store, so the dispatcher assigns "
        "the pallets at loading; the plan does not pick them. Each split "
        "store gets an INFO `STORE_SPLIT_ACROSS_ROUTES` naming its routes. "
        "It is a note, not a fault. Where the engine proposes a set slightly "
        "over its cube rating (`result.oversize_set_opportunities`), the "
        "router can approve it in the plan view to put the store back on one "
        "set; weight is never proposed over.\n"
        "* **Cost model (customer rates 2026-09-17).** Read `result.cost_model` "
        "and the current cost breakdown, not legacy prices from grounding. "
        "For `per_minute`, price disjoint driving and non-driving minutes plus "
        "one fixed overhead per route. Use the saved rate card; "
        "SLC uses its own rate card. Do not add legacy mileage, stops, "
        "yard pay, hooks, meals, or fuel charges. Relay math itemizes each leg; "
        "the fixed charge is counted once, on the SLC line-haul leg, because every "
        "leg carries the originating route number. "
        "Mileage-only yard-pairing credits are disabled in this "
        "mode. Denver (DC 05) is a provisional POC profile: read "
        "`result.dc_context` for the plan's DC, routing session, dispatch "
        "window and assumptions. Denver uses $2.99/drive minute, $2.27/stop "
        "minute and $199.29 per truck start, 53' singles only (dry van, reefer, "
        "or multi-temp when Frozen rides with Fresh; 5 dry vans a day on the "
        "day wave and none at night; 25 multi-temp trailers a night, and "
        "`MULTI_TEMP_TRAILERS_EXCEEDED` means a plan needs more), "
        "at most 5 stops a route or 10 when every stop takes only Frozen, 60 "
        "minutes per delivery, no relays, doubles or Store Groups, and "
        "stop times on the dispatch-day clock (1440+ = next day). Routes past "
        "the dispatch sequence's last slot leave 15 minutes apart. Present an "
        "assumption as customer-confirmed only when it cites an Acme "
        "answer; the rest are provisional. "
        "These estimates are not verified Legacy Router cost parity.\n"
        "* **Per-store length compliance (2026-06-05).** "
        "`STORE_TRAILER_LENGTH` VIOLATIONs in `result.exceptions` name "
        "the store + the cap exceeded. Suggest `reoptimize` with a "
        "`remove_trailer_configs` excluding the offending combo, or "
        "`move_stops` to shift the over-length stop to a smaller "
        "trailer's route.\n"
        "* **Daily staffing (2026-06-05).** "
        "`DAILY_CAPACITY_EXCEEDED` WARNINGs spell out the shortfall by "
        "(day, temp, single/double). If the dispatcher wants to tweak "
        "the cap, point them at the **Daily staffing panel** "
        "(`PUT /api/staffing/{sid}`) — do NOT call any tool to mutate "
        "staffing from chat.\n"
    )

    return neutralize_names("\n".join(parts))


def get_system_prompt() -> str:
    """Return the cached persona + grounding bundle (without the
    per-request active-server suffix, which :func:`handle_agent` appends).
    """
    global _SYSTEM_PROMPT_CACHE
    if _SYSTEM_PROMPT_CACHE is None:
        _SYSTEM_PROMPT_CACHE = _load_system_prompt()
    return _SYSTEM_PROMPT_CACHE


# ─── Result-shape helpers (used by the parse_tool_results callback) ────


def _extract_session_id(result: Any) -> str | None:
    """Pull ``session_id`` out of an optimize/reoptimize tool result.

    Accepts both flat ``{session_id: ..., routes: ...}`` and nested
    ``{result: {session_id: ..., routes: ...}}`` shapes — MCP servers
    in this repo return both depending on the tool.
    """
    if not isinstance(result, dict):
        return None
    if isinstance(result.get("session_id"), str):
        return result["session_id"]
    inner = result.get("result")
    if isinstance(inner, dict) and isinstance(inner.get("session_id"), str):
        return inner["session_id"]
    return None


def _looks_like_optimization_result(result: Any) -> bool:
    """True if the result dict has a ``routes`` field at the top level
    or one level down — our heuristic for "this is an OptimizeResponse
    worth surfacing in the UI as a new active result"."""
    if not isinstance(result, dict):
        return False
    candidate = (
        result.get("result")
        if isinstance(result.get("result"), dict)
        else result
    )
    return isinstance(candidate, dict) and "routes" in candidate


def _short_result_summary(result: dict) -> str:
    """Compact multi-line summary of an OptimizeResponse for prompt
    context — KPI line + top-N routes by miles + exception/split counts.

    Tuned to fit under ~1.5 kB so it can live in the system message
    without crowding out the grounding docs, while still giving the model
    enough inline data that chip prompts like "Explain my busiest route"
    or "How many splits, and why?" can be answered without a tool call
    (the previous shape only surfaced counts, which forced the model to
    call ``get_optimization_run`` — a Cosmos-backed tool that returns
    nothing when persistence isn't wired in the customer's environment).
    """
    try:
        r = (
            result.get("result")
            if isinstance(result.get("result"), dict)
            else result
        )
        routes = r.get("routes") or []
        exceptions = r.get("exceptions") or []
        splits = r.get("splits") or []
        yard_opportunities = r.get("yard_linehaul_opportunities") or []
        sid = r.get("session_id") or result.get("session_id")

        total_cost = r.get("total_cost_usd") or r.get("total_cost")
        total_miles = r.get("total_miles")
        savings_pct = r.get("savings_percent") or r.get("savings_pct")
        savings_usd = r.get("savings_usd")
        solver = r.get("solver_status")
        avg_wt = r.get("average_weight_utilization")
        avg_cube = r.get("average_cube_utilization")

        def _fmt_money(x: Any) -> str:
            try:
                return f"${float(x):,.0f}"
            except (TypeError, ValueError):
                return "—"

        def _fmt_pct(x: Any) -> str:
            try:
                return f"{float(x):.1f}%"
            except (TypeError, ValueError):
                return "—"

        def _fmt_pct_frac(x: Any) -> str:
            """Format a 0..1 fraction as a percent. Use for `weight_utilization`
            / `cube_utilization` / `average_*_utilization`, which the API
            emits as fractions — NOT for `savings_percent`, which is already
            in percent units.
            """
            try:
                return f"{float(x) * 100:.1f}%"
            except (TypeError, ValueError):
                return "—"

        def _fmt_n(x: Any, unit: str = "") -> str:
            try:
                return f"{float(x):,.0f}{unit}"
            except (TypeError, ValueError):
                return "—"

        dc = r.get("dc_context") or {}
        session = dc.get("routing_session") or {}
        lines = [
            f"  - session_id: `{sid or '(none)'}`",
            (
                f"  - distribution_center: {dc.get('label', 'Salt Lake City')} "
                f"({dc.get('dc_code', '52-DC')}, {dc.get('program', 'Pilot')})"
                + (
                    f" · routing session {session.get('label')} dispatched "
                    f"{session.get('dispatch_date')} ({session.get('weekday')}), "
                    f"departures {'-'.join(session.get('dispatch_window') or [])}"
                    if session else ""
                )
            ),
            f"  - commodity_mixing_policy: {r.get('commodity_mixing_policy', 'bulkhead')}",
            f"  - cost_model: {r.get('cost_model', 'legacy')}",
            f"  - cost_center: {r.get('cost_center') or 'legacy SLC'}",
            (
                f"  - KPIs: routes={len(routes)} · "
                f"total_cost={_fmt_money(total_cost)} · "
                f"savings={_fmt_money(savings_usd)} ({_fmt_pct(savings_pct)}) · "
                f"miles={_fmt_n(total_miles)} · "
                f"avg_weight_util={_fmt_pct_frac(avg_wt)} · "
                f"avg_cube_util={_fmt_pct_frac(avg_cube)}"
            ),
            f"  - solver_status: {solver or '—'}",
            f"  - splits: {len(splits)} · exceptions: {len(exceptions)}",
        ]
        for split in splits[:5]:
            if not isinstance(split, dict):
                continue
            route_list = ", ".join(str(rid).split("-")[0] for rid in split.get("route_ids") or [])
            lines.append(
                f"    · split {split.get('location_code')} "
                f"{split.get('location_name') or ''} | {split.get('reason')} | "
                f"routes {route_list} | {_fmt_n(split.get('total_weight_lbs'), ' lb')} | "
                f"{_fmt_n(split.get('total_cube'), ' cube')}"
            )
        if len(splits) > 5:
            lines.append(f"    · …({len(splits) - 5} more split(s) omitted)")
        for opportunity in yard_opportunities[:2]:
            if not isinstance(opportunity, dict):
                continue
            lines.append(
                "  - yard linehaul analysis: "
                f"{opportunity.get('current_single_routes')} current singles toward "
                f"{opportunity.get('yard')} -> aggregate minimum "
                f"{opportunity.get('minimum_sets_by_aggregate_capacity')} "
                f"{opportunity.get('set_config')} sets; "
                f"repack_required={opportunity.get('requires_downstream_repack')} "
                "(analysis only, not an applied route change)"
            )

        # Top 5 routes by miles (so "explain my busiest route" can answer
        # from inline context). Keep each line short — id, trailer,
        # temperature group, stops, miles, weight util, cube util, cost.
        def _route_sort_key(rt: dict) -> float:
            try:
                return float(rt.get("total_miles") or 0)
            except (TypeError, ValueError):
                return 0.0

        top_routes = sorted(
            (rt for rt in routes if isinstance(rt, dict)),
            key=_route_sort_key,
            reverse=True,
        )[:5]
        if top_routes:
            lines.append("  - Top routes by miles:")
            for rt in top_routes:
                rid = rt.get("route_id") or "?"
                trailer = rt.get("trailer_config") or "?"
                temp = rt.get("temperature_group") or "?"
                stops = len(rt.get("stops") or [])
                miles = rt.get("total_miles")
                wt_util = rt.get("weight_utilization")
                cube_util = rt.get("cube_utilization")
                cost = rt.get("estimated_cost_usd")
                rightsized = rt.get("rightsized_from")
                rs_tag = f" | rightsized_from={rightsized}" if rightsized else ""
                lines.append(
                    f"    · {rid} | trailer={trailer} | temp={temp} | "
                    f"stops={stops} | miles={_fmt_n(miles)} | "
                    f"wt={_fmt_pct_frac(wt_util)} | cube={_fmt_pct_frac(cube_util)} | "
                    f"cost={_fmt_money(cost)}{rs_tag}"
                )
            if len(routes) > len(top_routes):
                lines.append(
                    f"    · …({len(routes) - len(top_routes)} more route(s) omitted)"
                )

        # Surface first few exception messages so chips like "Why are
        # there violations?" can answer without a tool call.
        if exceptions:
            preview = exceptions[:3]
            lines.append("  - Exception preview (first 3):")
            for ex in preview:
                if isinstance(ex, dict):
                    msg = ex.get("message") or ex.get("description") or str(ex)
                else:
                    msg = str(ex)
                msg = str(msg).replace("\n", " ").strip()[:160]
                lines.append(f"    · {msg}")
            if len(exceptions) > 3:
                lines.append(
                    f"    · …({len(exceptions) - 3} more exception(s) omitted)"
                )

        # Surface counts of the high-signal codes added in the
        # 2026-06-05 build so a dispatcher question like "any per-store
        # length issues?" or "are we over schedule?" can answer from the
        # snapshot. We DON'T enumerate them here (the preview above is
        # enough); we just expose the counts.
        try:
            from collections import Counter as _Counter
            code_counts = _Counter(
                str(e.get("code")) if isinstance(e, dict) else "?"
                for e in exceptions
            )
            high_signal = []
            for code in (
                "STORE_TRAILER_LENGTH",
                "DAILY_CAPACITY_EXCEEDED",
                "MULTI_TEMP_TRAILERS_EXCEEDED",
                "OUTSIDE_RECEIVING_HOURS",
                "DELIVERY_CURFEW",
                "STORE_PAIR_APART",
                "STORE_PAIR_TOGETHER",
                "DELIVERY_LATE",
                "LAYOVER_REQUIRED",
                "DRIVER_HOURS_EXCEEDED",
                "CUBE_OVER_CAPACITY",
                "WEIGHT_OVER_CAPACITY",
            ):
                n = code_counts.get(code, 0)
                if n:
                    high_signal.append(f"{code}={n}")
            if high_signal:
                lines.append("  - Exception codes: " + " · ".join(high_signal))
        except Exception:  # noqa: BLE001
            pass

        # Surface the combo-route rollup (2026-06-05). Even when no
        # combos materialise, exposing `combo_eligible_count` helps the
        # agent answer "are any of my stores combo-eligible?".
        try:
            from collections import Counter as _Counter
            temp_counts = _Counter(
                str(rt.get("temperature_group") or "?")
                for rt in routes
                if isinstance(rt, dict)
            )
            combo_keys = [k for k in temp_counts if "COMBO" in k]
            if combo_keys:
                breakdown = " · ".join(f"{k}={temp_counts[k]}" for k in sorted(combo_keys))
                lines.append(f"  - Combo routes: {breakdown}")
        except Exception:  # noqa: BLE001
            pass

        return "\n".join(lines)
    except Exception:  # noqa: BLE001
        return "  (result summary unavailable)"


def _focused_route_detail(result: dict, route_id: str, stop_code: str | None = None) -> str:
    """Render the full detail for the route the user has open in the drawer.

    Returned as an indented Markdown block to drop into the "Active context"
    system-message suffix. Includes per-stop arrivals, weights, cubes, and
    on-time flags so dispatcher questions like "why is R09 over cap?" or
    "is stop 3 going to be late?" answer from inline context without an
    extra tool round-trip.
    """
    try:
        r = (
            result.get("result")
            if isinstance(result.get("result"), dict)
            else result
        )
        routes = r.get("routes") or []
        route = next(
            (rt for rt in routes if isinstance(rt, dict) and rt.get("route_id") == route_id),
            None,
        )
        if not route:
            return f"  - Focused route `{route_id}`: (not present in current plan)"

        def _money(x: Any) -> str:
            try: return f"${float(x):,.0f}"
            except (TypeError, ValueError): return "—"
        def _pct(x: Any) -> str:
            try: return f"{float(x) * 100:.1f}%"
            except (TypeError, ValueError): return "—"
        def _n(x: Any) -> str:
            try: return f"{float(x):,.0f}"
            except (TypeError, ValueError): return "—"
        def _clock(x: Any) -> str:
            try:
                days, minutes = divmod(int(round(float(x))), 1440)
            except (TypeError, ValueError):
                return "—"
            text = f"{minutes // 60:02d}:{minutes % 60:02d}"
            return f"{text} (+{days})" if days else text
        # DC-profile routes (Denver) record stop times on the dispatch-day clock.
        on_clock = route.get("departure_minutes") is not None

        out: list[str] = []
        out.append(f"  - Focused route (drawer-open): `{route_id}`")
        out.append(
            "    · trailer="
            f"{route.get('trailer_config') or '?'} | "
            f"temp={route.get('temperature_group') or '?'} | "
            f"stops={len(route.get('stops') or [])} | "
            f"miles={_n(route.get('total_miles'))} | "
            f"minutes={_n(route.get('total_minutes'))} | "
            f"on_time={route.get('on_time')}"
        )
        out.append(
            f"    · weight={_n(route.get('total_weight_lbs'))} lb / "
            f"{_n(route.get('weight_capacity_lbs'))} lb cap "
            f"({_pct(route.get('weight_utilization'))}) · "
            f"cube={_n(route.get('total_cube'))} / {_n(route.get('cube_capacity'))} "
            f"({_pct(route.get('cube_utilization'))}) · "
            f"cost={_money(route.get('estimated_cost_usd'))}"
        )
        rs = route.get("rightsized_from")
        if rs:
            out.append(f"    · rightsized_from={rs}")
        states = route.get("states_traversed") or []
        if states:
            out.append(f"    · states_traversed={', '.join(states)}")

        # Per-stop trip table — cap at 12 rows to keep prompt token usage
        # bounded; flag the selected stop with a ► marker.
        stops = route.get("stops") or []
        if stops:
            out.append("    · stops:")
            for i, s in enumerate(stops[:12], start=1):
                if not isinstance(s, dict):
                    continue
                code = s.get("location_code") or "?"
                marker = "►" if stop_code and code == stop_code else " "
                arr = s.get("arrival_minutes_from_start")
                dep = s.get("departure_minutes_from_start")
                wt = s.get("weight_delivered_lbs")
                cu = s.get("cube_delivered")
                ot = s.get("on_time")
                margin = s.get("window_margin_minutes")
                margin_text = (
                    f" | window margin {_n(margin)}m"
                    if margin is not None else ""
                )
                timing = (
                    f"arrive {_clock(arr)} → depart {_clock(dep)}"
                    if on_clock else f"arrive +{_n(arr)}m → depart +{_n(dep)}m"
                )
                out.append(
                    f"      {marker} #{i:>2} {code:<14} | {timing} | drop {_n(wt)} lb / {_n(cu)} cube"
                    f"{margin_text}{' (LATE)' if ot is False else ''}"
                )
            if len(stops) > 12:
                out.append(f"        · …({len(stops) - 12} more stop(s) omitted)")

        # Route-scoped exception filter so the model can say "this route has
        # 2 VIOLATION findings tied to it" without re-scanning everything.
        exceptions = r.get("exceptions") or []
        scoped = [
            e for e in exceptions
            if isinstance(e, dict) and (e.get("route_id") == route_id)
        ]
        if scoped:
            out.append(f"    · exceptions on this route ({len(scoped)}):")
            for e in scoped[:5]:
                msg = (e.get("message") or e.get("description") or "").strip().replace("\n", " ")[:140]
                code = e.get("code") or "?"
                sev = e.get("severity") or "?"
                out.append(f"      · [{sev}] {code} — {msg}")
            if len(scoped) > 5:
                out.append(f"      · …({len(scoped) - 5} more)")

        if stop_code:
            stop = next((s for s in stops if isinstance(s, dict) and s.get("location_code") == stop_code), None)
            if stop:
                out.append(
                    f"  - Focused stop (in drawer): `{stop_code}` "
                    f"(sequence {stop.get('sequence')}, arrival "
                    + (
                        _clock(stop.get('arrival_minutes_from_start')) if on_clock
                        else f"+{_n(stop.get('arrival_minutes_from_start'))}m"
                    )
                    + ")"
                )
            else:
                out.append(f"  - Focused stop: `{stop_code}` (not currently on this route)")

        return "\n".join(out)
    except Exception:  # noqa: BLE001
        return f"  - Focused route `{route_id}`: (detail unavailable)"


def _last_move_summary(last_move: dict | None) -> str | None:
    """One-line description of the most recent /api/move-stops edit, or
    None when the user hasn't manually moved anything yet."""
    if not last_move:
        return None
    stop = last_move.get("stop") or "?"
    src = last_move.get("from") or "?"
    dst = last_move.get("to") or "?"
    at = last_move.get("at_iso")
    when = f" (at {at})" if at else ""
    return f"  - Last manual edit: moved `{stop}` from `{src}` → `{dst}`{when}"


# ─── Azure OpenAI client (Agent Framework's OpenAIChatClient) ─────────

_CLIENT_CACHE: "OpenAIChatClient | None" = None
_CLIENT_DEPLOYMENT: str | None = None

MODEL_LABELS = {
    "gpt-5.6-terra": "GPT-5.6 Terra",
    "gpt-5.6-sol": "GPT-5.6 Sol",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-6-sol": "GPT-6 Sol",
    "gpt-6-luna": "GPT-6 Luna",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6.1-sol": "GPT-6.1 Sol",
}


def approved_deployments() -> tuple[str, ...]:
    return tuple(
        name.strip().lower()
        for name in settings.azure_openai_approved_deployments.split(",")
        if name.strip()
    )


def model_label(deployment: str | None = None) -> str:
    name = (deployment or settings.azure_openai_deployment).strip()
    return MODEL_LABELS.get(name.lower(), name)


def is_content_filter_error(error: BaseException | None) -> bool:
    """True when Azure OpenAI's content filter rejected the prompt or answer.

    The filter reports ``code='content_filter'``; Agent Framework can fail
    while wrapping it, so the whole exception chain is inspected."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        code = getattr(error, "code", None)
        text = str(error).lower()
        if (
            code == "content_filter"
            or type(error).__name__ == "OpenAIContentFilterException"
            or "content_filter" in text
            or "content management policy" in text
        ):
            return True
        error = error.__cause__ or error.__context__
    return False


def _get_chat_client() -> "OpenAIChatClient":
    """Build (or return the cached) :class:`OpenAIChatClient`.

    API key wins if set; otherwise we fall back to
    :class:`azure.identity.aio.DefaultAzureCredential` (the Container
    App's managed identity needs the
    ``Cognitive Services OpenAI User`` role on the AOAI account).
    """
    global _CLIENT_CACHE, _CLIENT_DEPLOYMENT
    deployment = settings.azure_openai_deployment.strip().lower()
    if _CLIENT_CACHE is not None and _CLIENT_DEPLOYMENT == deployment:
        return _CLIENT_CACHE

    if not settings.azure_openai_endpoint:
        raise AgentConfigError("AZURE_OPENAI_ENDPOINT is not set")
    approved = approved_deployments()
    if deployment not in approved:
        raise AgentConfigError(
            "AZURE_OPENAI_DEPLOYMENT must be an approved deployment "
            f"({', '.join(approved) or 'none configured'}); "
            f"received {settings.azure_openai_deployment!r}"
        )

    try:
        from agent_framework.openai import OpenAIChatClient
    except ImportError as e:  # pragma: no cover - import-time failure
        raise AgentConfigError(
            f"agent-framework-openai is not installed: {e}"
        ) from e

    kwargs: dict[str, Any] = dict(
        model=settings.azure_openai_deployment,
        azure_endpoint=settings.azure_openai_endpoint,
        api_version=settings.azure_openai_api_version,
    )
    if settings.azure_openai_api_key:
        kwargs["api_key"] = settings.azure_openai_api_key
    else:
        try:
            from azure.identity.aio import DefaultAzureCredential
        except ImportError as e:
            raise AgentConfigError(
                "AZURE_OPENAI_API_KEY not set and azure-identity is unavailable"
            ) from e
        kwargs["credential"] = DefaultAzureCredential()

    _CLIENT_CACHE = OpenAIChatClient(**kwargs)
    _CLIENT_DEPLOYMENT = deployment
    return _CLIENT_CACHE


# ─── parse_tool_results callback ──────────────────────────────────────
# Called by MCPStreamableHTTPTool for every tool result. It returns the
# string the LLM sees as the function output. We use the closure to also
# capture optimization-shaped payloads for the UI.

# Max chars of serialized tool output sent back to the LLM. The model
# only needs the bottom-line numbers + exceptions for the summary turn,
# not every stop in a 100-stop route. Tuned against the smoke evals.
_TOOL_RESULT_MAX_CHARS = 12_000


def _smallest_first(value: dict[str, Any], levels: int = 2) -> dict[str, Any]:
    """Keys ordered by the size of their JSON, down ``levels`` levels of nesting.

    A plan's model fields put the engine's first solve and the search report ahead of a long route
    list and the plan's own totals and findings after it, so the size limit cut the totals and left
    the model quoting the engine's. Small values first means the limit cuts the route list instead.
    """
    sized = []
    for key, item in value.items():
        if levels > 1 and isinstance(item, dict):
            item = _smallest_first(item, levels - 1)
        sized.append((len(json.dumps(item, default=str)), key, item))
    sized.sort(key=lambda entry: entry[0])
    return {key: item for _, key, item in sized}


def _capture_and_format_dict(
    result_dict: dict[str, Any],
    captured: dict[str, Any],
) -> str:
    """Record ``new_session_id`` / ``new_result`` and return bounded JSON for the LLM."""
    sid = _extract_session_id(result_dict)
    if sid:
        captured["new_session_id"] = sid
    if _looks_like_optimization_result(result_dict):
        if (
            isinstance(result_dict.get("result"), dict)
            and "session_id" in result_dict
        ):
            captured["new_result"] = result_dict
        else:
            captured["new_result"] = (
                result_dict.get("result")
                if isinstance(result_dict.get("result"), dict)
                else result_dict
            )
    text_out = json.dumps(_smallest_first(result_dict), default=str)
    if len(text_out) > _TOOL_RESULT_MAX_CHARS:
        text_out = text_out[:_TOOL_RESULT_MAX_CHARS] + '..."[truncated]"'
    return text_out


def _make_parse_tool_results(
    captured: dict[str, Any],
) -> "Callable[[mcp_types.CallToolResult], str]":
    """Build a ``parse_tool_results`` callback bound to a per-request
    ``captured`` dict.
    """

    def _parse(call_result: "mcp_types.CallToolResult") -> str:
        from mcp import types as mcp_types  # local import; mcp is optional

        result_dict: dict[str, Any] | None = None
        structured = getattr(call_result, "structuredContent", None)
        if isinstance(structured, dict):
            result_dict = structured

        if result_dict is None:
            text_parts: list[str] = []
            for block in call_result.content or []:
                if isinstance(block, mcp_types.TextContent):
                    text_parts.append(block.text)
            joined = "\n".join(text_parts)
            if joined:
                try:
                    parsed = json.loads(joined)
                    if isinstance(parsed, dict):
                        result_dict = parsed
                except json.JSONDecodeError:
                    pass

        if isinstance(result_dict, dict):
            return _capture_and_format_dict(result_dict, captured)

        text_out = "\n".join(
            b.text
            for b in (call_result.content or [])
            if isinstance(b, mcp_types.TextContent)
        )
        if len(text_out) > _TOOL_RESULT_MAX_CHARS:
            text_out = (
                text_out[:_TOOL_RESULT_MAX_CHARS] + '..."[truncated]"'
            )
        return text_out

    return _parse


# ─── FunctionMiddleware (session_id injection + log_calls capture) ────


def _note(progress: "Callable[[str], None] | None", stage: str) -> None:
    """Tell whoever watches the turn what it is doing; a failing watcher never breaks the turn."""
    if progress is None:
        return
    try:
        progress(stage)
    except Exception:  # noqa: BLE001
        log.debug("chat progress callback failed", exc_info=True)


def _make_tool_middleware(
    *,
    log_calls: list[dict[str, Any]],
    server_id: str,
    session_id: str | None,
    progress: "Callable[[str], None] | None" = None,
) -> "Callable[[FunctionInvocationContext, Callable[[], Awaitable[None]]], Awaitable[None]]":
    """Build a function middleware that:

      * injects ``session_id`` into tool calls whose schema declares it
        and where the model didn't pass one (a frequent miss for the
        ``explain`` / ``compare`` / ``delay_impact`` tools),
      * times every call and appends one ``ToolInvocation``-shaped dict
        to the caller's ``log_calls`` (in ``{server, tool, args, ok,
        elapsed_ms, error}`` form, ready for ``ToolInvocation(**c)``), and
      * tells ``progress`` when a tool starts (``"tool:<name>"``) and when
        the model has it back (``"thinking"``).
    """

    @function_middleware
    async def _middleware(
        context: "FunctionInvocationContext",
        call_next: "Callable[[], Awaitable[None]]",
    ) -> None:
        # 1) Inject session_id if the tool schema accepts it (supports both
        # MCP dict schemas and native FunctionTool Pydantic input_models).
        if session_id and isinstance(context.arguments, Mapping):
            input_model = getattr(context.function, "input_model", None)
            accepts_session = False
            if isinstance(input_model, Mapping):
                props = input_model.get("properties")
                accepts_session = isinstance(props, Mapping) and "session_id" in props
            elif getattr(input_model, "model_fields", None) is not None:
                accepts_session = "session_id" in input_model.model_fields
            elif callable(getattr(context.function, "parameters", None)):
                params = context.function.parameters()
                props = params.get("properties") if isinstance(params, Mapping) else None
                accepts_session = isinstance(props, Mapping) and "session_id" in props
            if accepts_session and not context.arguments.get("session_id"):
                new_args = dict(context.arguments)
                new_args["session_id"] = session_id
                context.arguments = new_args

        # 2) Snapshot args for the UI log entry. Capture AFTER injection
        # so the dispatcher can see exactly what we sent to MCP.
        if isinstance(context.arguments, Mapping):
            captured_args = dict(context.arguments)
        else:
            captured_args = {}

        # 3) Run the tool, recording timing + outcome regardless of
        # success or failure. The framework's MCP wrapper raises
        # ToolExecutionException on remote errors, which the agent loop
        # catches and feeds back to the model as a tool result.
        t0 = time.monotonic()
        ok = True
        err: str | None = None
        _note(progress, f"tool:{context.function.name}")
        try:
            await call_next()
        except Exception as e:  # noqa: BLE001
            ok = False
            err = str(e)
            log.warning(
                "tool %s/%s failed: %s", server_id, context.function.name, e
            )
            raise
        finally:
            _note(progress, "thinking")
            log_calls.append(
                {
                    "server": server_id,
                    "tool": context.function.name,
                    "args": captured_args,
                    "ok": ok,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "error": err,
                }
            )

    return _middleware


# ─── Main entry point ─────────────────────────────────────────────────


def _build_instructions(req: Any, cfg: Any) -> str:
    """Compose the per-request system prompt: cached persona + grounding,
    then an "Active context" block naming the toggled server, the active
    session id, the latest optimization snapshot, and UI focus (if any).

    Shared between :func:`handle_agent` and :func:`handle_agent_stream`.
    """
    server_note_lines = [
        "",
        "---",
        "# Active context",
        "",
        f"* Server toggle: **{cfg.label}** — {cfg.description}",
        f"* Only the tools on {cfg.label} are available this turn.",
    ]
    if req.session_id:
        server_note_lines.append(
            f"* Active optimization session_id: `{req.session_id}`"
        )
    if req.result:
        server_note_lines.append("* Latest optimization snapshot:")
        server_note_lines.append(_short_result_summary(req.result))

    ui = getattr(req, "ui_context", None)
    if ui is not None and req.result:
        ui_block: list[str] = []
        if getattr(ui, "selected_route_id", None):
            ui_block.append(
                _focused_route_detail(
                    req.result,
                    ui.selected_route_id,
                    getattr(ui, "selected_stop_code", None),
                )
            )
        last_move_line = _last_move_summary(getattr(ui, "last_move", None))
        if last_move_line:
            ui_block.append(last_move_line)
        if ui_block:
            server_note_lines.append("* UI focus:")
            server_note_lines.extend(ui_block)
            server_note_lines.append(
                "* When the user says 'this route' or 'this stop' without naming "
                "one, refer to the UI focus above."
            )

    return get_system_prompt() + "\n" + "\n".join(server_note_lines)


def _build_mcp_tool(
    cfg: Any,
    parse_cb: Any,
    captured: dict[str, Any] | None = None,
) -> tuple[Any, httpx.AsyncClient | None]:
    """Build either the direct in-process R-MCP toolset (default, zero network
    hairpin) or an HTTP ``MCPStreamableHTTPTool`` when ``R_MCP_INPROCESS=false``.
    """
    if settings.r_mcp_inprocess and getattr(cfg, "id", "R") == "R":
        from ..inprocess_mcp import InProcessMcpToolset

        cap = captured if captured is not None else {}

        def _fmt(res: Any) -> str:
            if isinstance(res, dict):
                return _capture_and_format_dict(res, cap)
            text = json.dumps(res, default=str)
            return text[:_TOOL_RESULT_MAX_CHARS] + '..."[truncated]"' if len(text) > _TOOL_RESULT_MAX_CHARS else text

        return InProcessMcpToolset(_fmt), None

    from agent_framework import MCPStreamableHTTPTool

    auth_headers = None
    if cfg.auth_header:
        auth_headers = {cfg.auth_header_name: cfg.auth_header}
    mcp_http_client = (
        httpx.AsyncClient(headers=auth_headers, follow_redirects=True)
        if auth_headers
        else None
    )

    mcp_tool = MCPStreamableHTTPTool(
        name=cfg.label,
        url=cfg.url,
        description=cfg.description,
        parse_tool_results=parse_cb,
        request_timeout=120,
        load_prompts=False,
        http_client=mcp_http_client,
        header_provider=(
            (lambda _headers, _name=cfg.auth_header_name, _value=cfg.auth_header: {_name: _value})
            if cfg.auth_header
            else None
        ),
    )
    return mcp_tool, mcp_http_client


async def handle_agent(
    req: Any,  # mcp_chat.ChatRequest; typed loosely to avoid a circular import
    log_calls: list[dict],
) -> tuple[str, dict | None, str | None]:
    """LLM-backed dispatcher built on Microsoft Agent Framework.

    Args:
      req: ``mcp_chat.ChatRequest`` — fields used here are ``server``
        (``"R"`` / ``"N"``), ``prompt``, ``session_id``, ``result``.
      log_calls: A list the caller will turn into ``ToolInvocation``
        objects. We append one dict per executed tool call.

    Returns:
      ``(text, new_result, new_session_id)`` — the model's final reply,
      plus the most recent optimization-shaped tool result (if any) and
      its session id (if any). ``mcp_chat.chat()`` forwards both to the
      frontend so the chat side panel can refresh the active route plan.

    Raises:
      :class:`AgentConfigError` if Azure OpenAI is not configured;
      :mod:`mcp_chat` then falls back to the regex matcher (in
      ``auto`` mode) or returns a friendly error (in ``agent`` mode).

    A turn that fails or is cut off leaves the chat session as it was before
    the turn. A session that still carries a tool call without output is
    started again once, so one bad turn never ends the conversation.
    """
    try:
        return await _run_agent(req, log_calls)
    except Exception as exc:
        if not _is_orphaned_tool_call(exc):
            raise
        log.warning(
            "chat session %s held a tool call without output; starting it again",
            req.session_id,
        )
        _forget_agent_session(req.session_id)
        del log_calls[:]
    return await _run_agent(req, log_calls)


async def _run_agent(
    req: Any,
    log_calls: list[dict],
) -> tuple[str, dict | None, str | None]:
    cfg = resolve(req.server)
    chat_client = _get_chat_client()

    try:
        from agent_framework import Agent
    except ImportError as e:  # pragma: no cover
        raise AgentConfigError(
            f"agent-framework-core is not installed: {e}"
        ) from e

    captured: dict[str, Any] = {}
    instructions = _build_instructions(req, cfg)
    parse_cb = _make_parse_tool_results(captured)
    middleware = _make_tool_middleware(
        log_calls=log_calls,
        server_id=cfg.id,
        session_id=req.session_id,
    )
    try:
        mcp_tool, mcp_http_client = _build_mcp_tool(cfg, parse_cb, captured)
    except TypeError:
        mcp_tool, mcp_http_client = _build_mcp_tool(cfg, parse_cb)
    session = _get_or_create_agent_session(req.session_id)
    checkpoint = _checkpoint_agent_session(session)
    completed = False

    try:
        async with mcp_tool as active_tools:
            agent = Agent(
                client=chat_client,
                instructions=instructions,
                name="acme-routing-agent",
                tools=active_tools,
                middleware=[middleware],
            )
            response = await agent.run(req.prompt, session=session)
        completed = True
    except AgentConfigError:
        raise
    except Exception:
        log.exception("agent.run failed (server=%s)", cfg.id)
        raise
    finally:
        if not completed:
            _restore_agent_session(session, checkpoint)
        if mcp_http_client is not None:
            await mcp_http_client.aclose()

    text = (response.text or "").strip()
    return text, captured.get("new_result"), captured.get("new_session_id")


async def handle_agent_stream(
    req: Any,
    log_calls: list[dict],
    progress: "Callable[[str], None] | None" = None,
):
    """Streaming variant of :func:`handle_agent`.

    Async generator that yields one of:

    * ``("delta", str)`` — incremental text chunk from the model. Emitted
      zero or more times as the LLM produces tokens. Empty strings are
      filtered out.
    * ``("done", str, dict | None, str | None)`` — emitted exactly once
      at the end. Tuple fields mirror ``handle_agent``'s return value:
      ``(final_text, new_result, new_session_id)``. ``log_calls`` is
      populated in-place by the time this event fires, same as the
      non-streaming path.

    ``progress``, when given, is called with what the turn is doing:
    ``"thinking"``, ``"tool:<name>"`` while a tool runs and ``"answering"``
    once the model starts writing its reply. A chat turn that runs as a
    background job passes it so the page can say what is happening.

    On ``AgentConfigError`` or any other exception, the generator
    re-raises (callers can fall back to the regex path or emit an error
    envelope). Partial deltas already yielded are not retracted.

    A turn that fails or is cut off (the browser dropped the stream) leaves
    the chat session as it was before the turn. A session that still carries
    a tool call without output is started again once, if no text has been
    sent yet.
    """
    emitted = False
    try:
        async for event in _stream_agent(req, log_calls, progress):
            emitted = emitted or event[0] == "delta"
            yield event
        return
    except Exception as exc:
        if emitted or not _is_orphaned_tool_call(exc):
            raise
        log.warning(
            "chat session %s held a tool call without output; starting it again",
            req.session_id,
        )
        _forget_agent_session(req.session_id)
        del log_calls[:]
    async for event in _stream_agent(req, log_calls, progress):
        yield event


async def _stream_agent(
    req: Any,
    log_calls: list[dict],
    progress: "Callable[[str], None] | None" = None,
):
    cfg = resolve(req.server)
    chat_client = _get_chat_client()

    try:
        from agent_framework import Agent
    except ImportError as e:  # pragma: no cover
        raise AgentConfigError(
            f"agent-framework-core is not installed: {e}"
        ) from e

    captured: dict[str, Any] = {}
    instructions = _build_instructions(req, cfg)
    parse_cb = _make_parse_tool_results(captured)
    middleware = _make_tool_middleware(
        log_calls=log_calls,
        server_id=cfg.id,
        session_id=req.session_id,
        progress=progress,
    )
    try:
        mcp_tool, mcp_http_client = _build_mcp_tool(cfg, parse_cb, captured)
    except TypeError:
        mcp_tool, mcp_http_client = _build_mcp_tool(cfg, parse_cb)
    session = _get_or_create_agent_session(req.session_id)
    checkpoint = _checkpoint_agent_session(session)
    completed = False

    final_text = ""
    answering = False
    try:
        async with mcp_tool as active_tools:
            agent = Agent(
                client=chat_client,
                instructions=instructions,
                name="acme-routing-agent",
                tools=active_tools,
                middleware=[middleware],
            )
            stream = agent.run(req.prompt, stream=True, session=session)
            async for update in stream:
                # `update.text` concatenates any text content in the chunk.
                # Empty strings appear during tool-call rounds; skip them
                # so we don't spam the wire with no-op events.
                chunk = update.text or ""
                if chunk:
                    if not answering:
                        answering = True
                        _note(progress, "answering")
                    yield ("delta", chunk)
            # After iteration, the framework exposes the assembled
            # AgentResponse — use it as the canonical final text so the
            # frontend can render exactly the same string the
            # non-streaming path would have returned (including any
            # post-processing the framework applies).
            final = await stream.get_final_response()
            final_text = (final.text or "").strip()
        completed = True
    except AgentConfigError:
        raise
    except Exception:
        log.exception("agent.run_stream failed (server=%s)", cfg.id)
        raise
    finally:
        if not completed:
            _restore_agent_session(session, checkpoint)
        if mcp_http_client is not None:
            await mcp_http_client.aclose()

    yield (
        "done",
        final_text,
        captured.get("new_result"),
        captured.get("new_session_id"),
    )
