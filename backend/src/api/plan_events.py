"""GET /api/sessions/{session_id}/events - how the plan came to be, oldest first (see plan_events.py).

The events come from the plan-event log, which is kept apart from the session (in Redis, or in this process's memory).
A session that is still there but has no events yet answers with an empty list. Once the session is gone and the log
holds nothing, the events are read back from Cosmos, where each was mirrored; with neither it is a 404.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from .. import persistence, plan_events
from ..state import store

router = APIRouter(prefix="/api", tags=["plan-events"])


@router.get("/sessions/{session_id}/events")
def list_plan_events(
    session_id: str,
    kind: str | None = Query(None, description="Only events of this kind."),
    limit: int | None = Query(None, ge=1, le=plan_events.MAX_EVENTS, description="At most this many, the newest."),
):
    if kind is not None and kind not in plan_events.KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(plan_events.KINDS)}")
    events = plan_events.events_for(session_id)
    source = "log"
    if not events:
        try:
            store.get(session_id)  # a live session with nothing recorded yet is an empty log, not a 404
        except KeyError:
            events = plan_events.oldest_first(persistence.list_plan_events(session_id))
            source = "cosmos"
            if not events:
                raise HTTPException(404, f"unknown session_id {session_id}")
    if kind is not None:
        events = [event for event in events if event.get("kind") == kind]
    if limit is not None:
        events = events[-limit:]
    return {"session_id": session_id, "count": len(events), "events": events, "source": source}
