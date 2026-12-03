"""MCP streamable-HTTP client.

Implements the bare minimum of the MCP streamable-HTTP transport spec
(2024-11-05) needed to call `initialize`, `tools/list`, and `tools/call` on
remote MCP servers. Handles both `application/json` and `text/event-stream`
response bodies (FastMCP defaults to SSE for some methods).

Usage:
    async with McpClient("https://.../mcp") as client:
        await client.initialize()
        tools = await client.tools_list()
        result = await client.call_tool("get_restrictions", {"req": {...}})
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

import httpx

log = logging.getLogger("mcp.client")

_PROTOCOL_VERSION = "2024-11-05"
_DEFAULT_TIMEOUT = 120.0


class McpError(Exception):
    """Raised when the MCP server returns a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"MCP error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class McpClient:
    """Minimal async streamable-HTTP MCP client.

    One instance == one MCP session. Re-create the client to reset the
    session. The server's `Mcp-Session-Id` is cached after `initialize()`
    and replayed on every subsequent request.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        auth_header_name: str = "Authorization",
        auth_header: str | None = None,
    ) -> None:
        self.url = url
        self._timeout = timeout
        self._auth_header_name = auth_header_name.strip() or "Authorization"
        self._auth_header = auth_header
        self._http = httpx.AsyncClient(timeout=timeout, follow_redirects=True)
        self._session_id: str | None = None
        self._initialized = False

    async def __aenter__(self) -> "McpClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ─── HTTP plumbing ────────────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": _PROTOCOL_VERSION,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._auth_header:
            headers[self._auth_header_name] = self._auth_header
        return headers

    @staticmethod
    def _parse_sse(text: str) -> dict | None:
        """Extract the first JSON-RPC payload from a `text/event-stream` body."""
        for chunk in text.split("\n\n"):
            data_lines = [
                ln[len("data:"):].strip()
                for ln in chunk.splitlines()
                if ln.startswith("data:")
            ]
            if not data_lines:
                continue
            payload = "\n".join(data_lines).strip()
            if payload.startswith("{"):
                try:
                    return json.loads(payload)
                except json.JSONDecodeError:
                    continue
        return None

    async def _rpc(self, method: str, params: dict | None = None) -> Any:
        """Send a JSON-RPC request; return the `result` field. Raises McpError
        when the server returns an error envelope."""
        req_id = str(uuid.uuid4())
        body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        r = await self._http.post(self.url, json=body, headers=self._headers())
        # Capture session-id from the very first response (initialize handshake).
        sid = r.headers.get("mcp-session-id")
        if sid and not self._session_id:
            self._session_id = sid

        if r.status_code >= 400:
            raise McpError(r.status_code, f"HTTP {r.status_code}: {r.text[:500]}")

        ctype = r.headers.get("content-type", "")
        parsed: dict | None
        if ctype.startswith("application/json"):
            parsed = r.json()
        elif "text/event-stream" in ctype:
            parsed = self._parse_sse(r.text)
        else:
            try:
                parsed = r.json()
            except Exception:
                parsed = None

        if parsed is None:
            raise McpError(-32700, f"unparseable response (ctype={ctype!r}): {r.text[:200]!r}")
        if "error" in parsed:
            err = parsed["error"] or {}
            raise McpError(err.get("code", -1), err.get("message", "unknown"), err.get("data"))
        return parsed.get("result")

    async def _notify(self, method: str, params: dict | None = None) -> None:
        """Send a JSON-RPC notification (no id, no response expected)."""
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        try:
            await self._http.post(self.url, json=body, headers=self._headers())
        except Exception as e:  # noqa: BLE001 — notifications are fire-and-forget
            log.debug("notification %s failed: %s", method, e)

    # ─── Public API ───────────────────────────────────────────────────────

    async def initialize(self) -> dict:
        """Perform the MCP `initialize` handshake. Idempotent within a client."""
        if self._initialized:
            return {"already_initialized": True}
        result = await self._rpc(
            "initialize",
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "acme-routing-proxy", "version": "0.1"},
            },
        )
        await self._notify("notifications/initialized", {})
        self._initialized = True
        return result or {}

    async def tools_list(self) -> list[dict]:
        if not self._initialized:
            await self.initialize()
        result = await self._rpc("tools/list", {})
        return list((result or {}).get("tools") or [])

    async def call_tool(self, name: str, args: dict | None = None) -> dict:
        """Call a tool and return the unwrapped result.

        FastMCP wraps every tool result in `{content: [{type:'text', text:'...'}], isError, structuredContent}`.
        We try (in order): `structuredContent` (preferred — already an object),
        then JSON-parse the first text content, then fall back to the raw envelope.
        """
        if not self._initialized:
            await self.initialize()
        envelope = await self._rpc("tools/call", {"name": name, "arguments": args or {}})
        if envelope is None:
            return {}
        if envelope.get("isError"):
            err_text = ""
            for c in envelope.get("content") or []:
                if c.get("type") == "text":
                    err_text += c.get("text") or ""
            raise McpError(-1, f"tool {name} returned isError: {err_text[:500]}")

        # Preferred: structuredContent is already a JSON object.
        if isinstance(envelope.get("structuredContent"), dict):
            return envelope["structuredContent"]

        # Fallback: the first text content is usually a JSON-serialized payload.
        for c in envelope.get("content") or []:
            if c.get("type") != "text":
                continue
            text = c.get("text") or ""
            text = text.strip()
            if text.startswith("{") or text.startswith("["):
                try:
                    parsed = json.loads(text)
                    return parsed if isinstance(parsed, dict) else {"value": parsed}
                except json.JSONDecodeError:
                    return {"text": text}
            return {"text": text}

        return envelope


# ─── Session pool ─────────────────────────────────────────────────────────
#
# We reuse one MCP client per (server_id) so we don't pay the initialize
# handshake on every chat turn. Sessions are recycled after `_MAX_SESSION_AGE`
# seconds to avoid stale state on the remote.

_MAX_SESSION_AGE = 30 * 60  # 30 minutes
_pool: dict[str, tuple[McpClient, float, str, str, str | None]] = {}
_pool_lock = asyncio.Lock()


async def get_client(
    server_id: str,
    url: str,
    *,
    auth_header_name: str = "Authorization",
    auth_header: str | None = None,
) -> McpClient:
    """Return a cached (or freshly initialized) MCP client for `server_id`."""
    async with _pool_lock:
        now = time.time()
        normalized_auth_header_name = auth_header_name.strip() or "Authorization"
        cached = _pool.get(server_id)
        if cached is not None:
            client, created_at, cached_url, cached_header_name, cached_auth_header = cached
            if (
                (now - created_at) < _MAX_SESSION_AGE
                and cached_url == url
                and cached_header_name == normalized_auth_header_name
                and cached_auth_header == auth_header
            ):
                return client
            try:
                await client.aclose()
            except Exception:
                pass
            _pool.pop(server_id, None)

        client = McpClient(url, auth_header_name=normalized_auth_header_name, auth_header=auth_header)
        try:
            await client.initialize()
        except Exception:
            await client.aclose()
            raise
        _pool[server_id] = (client, now, url, normalized_auth_header_name, auth_header)
        return client
