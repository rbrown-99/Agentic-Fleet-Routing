"""Architecture page agent: grounded questions about the system, today and in production.

GET  /api/architecture-agent              availability, grounding sources and suggested questions
POST /api/architecture-agent/chat         one answer as JSON
POST /api/architecture-agent/chat/stream  the same answer as server-sent events (delta, done, error)

Behind the site-access gate like the rest of /api. The agent has no tools; it reads
only its grounding record (see ``architecture_agent.grounding``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..architecture_agent import GroundingUnavailable, build_grounding
from ..architecture_agent import service
from ..config import settings
from ..site_access import COOKIE_NAME
from .agent import AgentConfigError, is_content_filter_error

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/architecture-agent", tags=["architecture-agent"])

RATE_WINDOW_SECONDS = 600
RATE_MAX_REQUESTS = 30
FILTERED_ANSWER = (
    "I can't help with that request. I answer questions about how the routing pilot is "
    "built today, how it would run in production and what is planned."
)
_hits: dict[str, deque[float]] = {}
_hits_lock = threading.Lock()


def _visitor(request: Request) -> str:
    token = request.cookies.get(COOKIE_NAME, "")
    if token:
        return "c:" + hashlib.sha256(token.encode()).hexdigest()[:24]
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return "ip:" + (forwarded or (request.client.host if request.client else "unknown"))


def _throttle(request: Request) -> None:
    now = time.monotonic()
    key = _visitor(request)
    with _hits_lock:
        hits = _hits.setdefault(key, deque())
        while hits and now - hits[0] > RATE_WINDOW_SECONDS:
            hits.popleft()
        if len(hits) >= RATE_MAX_REQUESTS:
            retry = int(RATE_WINDOW_SECONDS - (now - hits[0])) + 1
            raise HTTPException(429, "Too many questions in a short time. Please wait a few minutes.",
                                headers={"Retry-After": str(retry)})
        hits.append(now)


def _prepare(request: Request):
    try:
        return service.make_agent(build_grounding(request.app))
    except GroundingUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except AgentConfigError as exc:
        log.warning("architecture agent: model not configured: %s", exc)
        raise HTTPException(503, "The architecture agent's model is not configured on this server.") from exc


@router.get("")
def architecture_agent_status(request: Request) -> dict:
    try:
        pack = build_grounding(request.app)
        reason = None if settings.azure_openai_endpoint else "The model endpoint is not configured on this server."
    except GroundingUnavailable as exc:
        pack, reason = None, str(exc)
    return {
        "available": reason is None,
        "reason": reason,
        "model": settings.azure_openai_deployment,
        "sources": [asdict(source) for source in pack.sources] if pack else [],
        "suggestions": list(service.SUGGESTIONS),
        "limits": {"max_turns": service.MAX_TURNS, "max_chars": service.MAX_TURN_CHARS},
    }


@router.post("/chat")
async def architecture_chat(body: service.ArchitectureChatRequest, request: Request) -> dict:
    _throttle(request)
    agent = _prepare(request)
    try:
        text = await service.answer(agent, body)
    except Exception as exc:
        if is_content_filter_error(exc):
            log.info("architecture agent: request blocked by the content filter")
            return {"text": FILTERED_ANSWER, "model": settings.azure_openai_deployment, "filtered": True}
        log.exception("architecture agent: answer failed")
        raise HTTPException(502, "The architecture agent could not answer. Please retry.") from exc
    return {"text": text, "model": settings.azure_openai_deployment}


def _event(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n"


@router.post("/chat/stream")
async def architecture_chat_stream(body: service.ArchitectureChatRequest, request: Request) -> StreamingResponse:
    _throttle(request)
    agent = _prepare(request)

    async def events():
        parts: list[str] = []
        try:
            async for chunk in service.stream(agent, body):
                parts.append(chunk)
                yield _event("delta", {"text": chunk})
            yield _event("done", {"text": "".join(parts).strip(), "model": settings.azure_openai_deployment})
        except Exception as exc:
            if is_content_filter_error(exc) and not parts:
                log.info("architecture agent: request blocked by the content filter")
                yield _event("done", {"text": FILTERED_ANSWER, "model": settings.azure_openai_deployment,
                                      "filtered": True})
                return
            log.exception("architecture agent: stream failed")
            yield _event("error", {"text": "The architecture agent could not finish the answer. Please retry."})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
