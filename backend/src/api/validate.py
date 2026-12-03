"""POST /api/validate — re-validate a session's routes."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..solver import validate_routes
from ..state import store

router = APIRouter(prefix="/api", tags=["validate"])


@router.post("/validate/{session_id}")
async def validate_endpoint(session_id: str):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    if not sess.get("result"):
        raise HTTPException(400, "session has no result yet — run /api/optimize first")

    paired = sess.get("paired_route_ids") or set()
    findings = validate_routes(
        sess["result"].routes, sess["locations"], sess["bundle"],
        paired_route_ids=paired,
        matrix=sess.get("cost_matrix"),
        yard_equipment=sess.get("yard_equipment"),
    )
    return {
        "session_id": session_id,
        "paired_route_ids": sorted(paired),
        "violations": [f.model_dump() for f in findings if f.severity == "VIOLATION"],
        "warnings":   [f.model_dump() for f in findings if f.severity == "WARNING"],
        "info":       [f.model_dump() for f in findings if f.severity == "INFO"],
    }
