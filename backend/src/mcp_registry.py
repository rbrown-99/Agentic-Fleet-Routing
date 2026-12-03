"""Registry of MCP servers the chat proxy can route to.

One server ships with the demo:

* ``R``  — `R-MCP`, this repo's MCP server (wraps the local FastAPI backend).

The URL can be overridden via env (e.g. for local-only dev or for swapping in
a new deployment) — the default is the production Container Apps endpoint
confirmed reachable on 2026-05-19.

An auth header can be supplied via ``R_MCP_AUTH_HEADER`` plus optional
``R_MCP_AUTH_HEADER_NAME``. When unset, calls go out without app-level auth.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import settings


_DEFAULT_R_MCP_URL = "https://fleetrouting-mcp.purplecliff-a99ba37e.westus2.azurecontainerapps.io/mcp"


def _first(*values: str | None) -> str | None:
    for value in values:
        if value and value.strip():
            return value.strip()
    return None


@dataclass(frozen=True)
class McpServerConfig:
    id: str
    label: str
    short_label: str
    url: str
    description: str
    auth_header_name: str = "Authorization"
    auth_header: str | None = None


R_MCP = McpServerConfig(
    id="R",
    label="R-MCP",
    short_label="R-MCP",
    url=_first(settings.r_mcp_url) or _DEFAULT_R_MCP_URL,
    description="Acme routing MCP that wraps the FastAPI backend (session-stateful).",
    auth_header_name=_first(settings.r_mcp_auth_header_name) or "Authorization",
    auth_header=_first(settings.r_mcp_auth_header),
)


REGISTRY: dict[str, McpServerConfig] = {R_MCP.id: R_MCP}


def resolve(server_id: str) -> McpServerConfig:
    """Resolve a server id to its config.

    Only R-MCP ships now, so any value (including the empty string or a legacy
    ``N`` from an older client) resolves to R-MCP rather than raising.
    """
    sid = (server_id or "").strip().upper()
    return REGISTRY.get(sid, R_MCP)
