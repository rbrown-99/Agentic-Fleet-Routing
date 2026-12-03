"""FastAPI app entry."""
from __future__ import annotations

import os
import secrets

from .telemetry import configure_telemetry

configure_telemetry("fleet-routing-backend")

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import Request

from .api import (
    acknowledge_router,
    activity_router,
    append_orders_router,
    approve_oversize_router,
    architecture_agent_router,
    baseline_router,
    compare_router,
    dc_profiles_router,
    delay_impact_router,
    demo_router,
    explain_router,
    exports_router,
    mark_paired_router,
    mcp_chat_router,
    move_stops_router,
    open_questions_router,
    optimize_router,
    orders_router,
    parse_router,
    plan_edits_router,
    plan_events_router,
    legacy_compare_router,
    reoptimize_router,
    relay_router,
    samples_router,
    sensitivity_router,
    staffing_router,
    sweep_router,
    validate_router,
)
from .config import settings
from .site_access import SiteAccessMiddleware, router as site_access_router

app = FastAPI(
    title="Agentic Fleet Routing API",
    description="Optimization backend for the cold-chain VRP demo.",
    version="0.1.0",
)


@app.middleware("http")
async def protect_internal_api(request: Request, call_next):
    """Authenticate private MCP callbacks that arrive through Dapr."""
    path = request.scope.get("path", "")
    prefix = "/internal"
    expected = os.getenv("INTERNAL_API_KEY", "").strip()
    if path == prefix or path.startswith(f"{prefix}/"):
        supplied = request.headers.get("X-Internal-Api-Key", "").strip()
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            return JSONResponse({"detail": "unauthorized internal API call"}, status_code=401)
        rewritten = path[len(prefix):] or "/"
        request.scope["path"] = rewritten
        request.scope["raw_path"] = rewritten.encode("ascii")
    return await call_next(request)

app.add_middleware(SiteAccessMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/healthz")
def healthz():
    """Liveness + per-dependency probe.

    Deliberately fast and non-throwing: this endpoint MUST stay reachable
    even when downstream Azure data-plane resources are blocked (e.g. the
    MCAPS overnight governance policy that flips `publicNetworkAccess` to
    Disabled at midnight on Cosmos / AOAI / KV / ACR). The `dependencies`
    block lets a dispatcher (or a deploy smoke) see exactly which
    integration is offline without crawling App Insights.

    NOTE: every check below is best-effort, sub-second, and swallows all
    exceptions. A `false` here does NOT mean the API is unhealthy \u2014 it
    means that integration would degrade if exercised right now.
    """
    import os

    deps: dict[str, bool | str] = {}

    deps["azure_maps_key_present"] = bool(os.getenv("AZURE_MAPS_KEY", "").strip())
    deps["azure_openai_configured"] = bool(
        (os.getenv("AZURE_OPENAI_ENDPOINT") or "").strip()
    )
    deps["chat_mode"] = (os.getenv("MCP_CHAT_MODE") or "agent").lower()

    # Cosmos: cheap probe \u2014 try to read the database (not a container) so
    # we avoid a full enumerate. Catches the classic MCAPS-PNA 403.
    cosmos_endpoint = (os.getenv("COSMOS_ENDPOINT") or "").strip()
    if cosmos_endpoint:
        try:
            from . import persistence
            ok = persistence._ensure_client()
            if ok and persistence._db is not None:
                # Trivial round-trip: read the DB resource itself.
                persistence._db.read()
                deps["cosmos_reachable"] = True
            else:
                deps["cosmos_reachable"] = False
        except Exception as e:  # noqa: BLE001
            deps["cosmos_reachable"] = False
            deps["cosmos_error"] = type(e).__name__
    else:
        deps["cosmos_reachable"] = "not_configured"

    return {
        "ok": True,
        "service": "acme-routing-api",
        "dependencies": deps,
    }


for router in (site_access_router, parse_router, optimize_router, validate_router,
               reoptimize_router, compare_router, explain_router,
               samples_router, delay_impact_router, sensitivity_router, sweep_router,
               mcp_chat_router, baseline_router, exports_router,
               mark_paired_router, append_orders_router, move_stops_router, plan_edits_router,
               staffing_router, orders_router, relay_router,
               acknowledge_router, approve_oversize_router, dc_profiles_router,
               open_questions_router, architecture_agent_router, demo_router,
               plan_events_router, legacy_compare_router, activity_router):
    app.include_router(router)
