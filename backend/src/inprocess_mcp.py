"""In-process execution of the 16 R-MCP tools for the Routing Copilot.

Loads ``mcp-server/src/server.py`` once as an isolated module so its ``@mcp.tool()``
registrations remain the single source of truth (verified by
``scripts/check_customer_handoff.py``), while executing every tool call directly
against the FastAPI ASGI app in-memory with zero network hop and zero per-turn
MCP ``tools/list`` roundtrip.

Set ``R_MCP_INPROCESS=false`` to route over Streamable HTTP to ``R_MCP_URL``
instead (for example when testing an external MCP gateway).
"""
from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import inspect
from pathlib import Path
import sys
from typing import Any, Callable

import httpx

from .config import settings
from .site_access import INPROCESS_TRUSTED

_PKG_NAME = "_fleetrouting_inprocess_mcp_src"
_CACHED_SERVER_MODULE: Any = None
_CACHED_TOOL_NAMES: tuple[str, ...] = ()


def _resolve_mcp_dir() -> Path:
    raw = Path(settings.mcp_server_dir)
    if raw.is_absolute() and raw.is_dir():
        return raw
    backend_root = Path(__file__).resolve().parents[1]
    candidates = [
        (backend_root / raw).resolve(),
        (backend_root.parent / "mcp-server" / "src").resolve(),
        Path("/mcp-server/src"),
    ]
    for candidate in candidates:
        if (candidate / "server.py").is_file():
            return candidate
    raise FileNotFoundError(
        f"Could not locate mcp-server/src/server.py (checked: {[str(c) for c in candidates]})"
    )


def _discover_tool_names(server_py: Path) -> tuple[str, ...]:
    names: list[str] = []
    tree = ast.parse(server_py.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if (
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name)
                and dec.func.value.id == "mcp"
                and dec.func.attr == "tool"
            ):
                override = next((kw.value for kw in dec.keywords if kw.arg == "name"), None)
                names.append(ast.literal_eval(override) if override is not None else node.name)
    return tuple(names)


def load_mcp_server_module() -> tuple[Any, tuple[str, ...]]:
    """Import ``mcp-server/src/server.py`` under a private package namespace."""
    global _CACHED_SERVER_MODULE, _CACHED_TOOL_NAMES
    if _CACHED_SERVER_MODULE is not None:
        return _CACHED_SERVER_MODULE, _CACHED_TOOL_NAMES

    mcp_dir = _resolve_mcp_dir()
    tool_names = _discover_tool_names(mcp_dir / "server.py")

    if _PKG_NAME not in sys.modules:
        init_file = mcp_dir / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            _PKG_NAME,
            init_file,
            submodule_search_locations=[str(mcp_dir)],
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to create module spec for {init_file}")
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[_PKG_NAME] = pkg
        spec.loader.exec_module(pkg)

    mod = importlib.import_module(f"{_PKG_NAME}.server")
    _CACHED_SERVER_MODULE = mod
    _CACHED_TOOL_NAMES = tool_names
    return mod, tool_names


class InProcessMcpToolset:
    """Async context manager yielding ``FunctionTool`` wrappers for all 16 R-MCP tools."""

    def __init__(self, format_dict_result: Callable[[Any], str]) -> None:
        self._format_dict = format_dict_result
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> list[Any]:
        from agent_framework import FunctionTool
        from .main import app

        server_mod, tool_names = load_mcp_server_module()
        transport = httpx.ASGITransport(app=app)
        self._client = httpx.AsyncClient(
            transport=transport,
            base_url="http://inprocess",
            timeout=120.0,
        )
        client = self._client
        format_cb = self._format_dict
        tools: list[Any] = []

        for tool_name in tool_names:
            raw_fn = getattr(server_mod, tool_name)
            description = inspect.getdoc(raw_fn) or f"Execute {tool_name}"

            def _make_wrapper(fn: Callable[..., Any]) -> Callable[..., Any]:
                @functools.wraps(fn)
                async def _wrapped(*args: Any, **kwargs: Any) -> str:
                    tok_http = server_mod._HTTP_OVERRIDE.set((client, "http://inprocess"))
                    tok_trust = INPROCESS_TRUSTED.set(True)
                    try:
                        res = await fn(*args, **kwargs)
                    finally:
                        INPROCESS_TRUSTED.reset(tok_trust)
                        server_mod._HTTP_OVERRIDE.reset(tok_http)
                    return format_cb(res)

                return _wrapped

            wrapped_fn = _make_wrapper(raw_fn)
            tools.append(FunctionTool(
                name=tool_name,
                description=description,
                func=wrapped_fn,
            ))
        return tools

    async def __aexit__(self, *exc: Any) -> bool:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        return False
