"""Let the router accept a flagged route they judge runnable.

Fleet Operations 2026-08-14: "is there a simple way for the router (in this case me) to
review and over-ride flagged routes. I looked around a little bit, but didn't
see anything." There was not. Any unresolved VIOLATION held the plan short of
release ready with no way to say "I have looked at this and I accept it".

An acknowledgement is scoped to (route_id, code) and carries a reason, so the
export can show what was waived and why. It survives a re-optimize: the stored
set is re-applied to the fresh findings, and any acknowledgement whose finding
no longer exists is simply inert.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException

from .. import plan_events
from ..solver.routing_contract import NON_ACKNOWLEDGEABLE_CODES
from ..state import store

router = APIRouter(prefix="/api", tags=["acknowledge"])

_SESSION_KEY = "acknowledgements"


def apply_acknowledgements(result, acknowledgements: list[dict] | None) -> int:
    """Mark findings the router has accepted. Returns how many matched."""
    if not acknowledgements or result is None:
        return 0
    by_key = {
        (str(a.get("route_id") or ""), str(a.get("code") or "")): a
        for a in acknowledgements
    }
    matched = 0
    for finding in result.exceptions:
        record = by_key.get(finding.ack_key())
        if (
            record is None
            or finding.severity != "VIOLATION"
            or finding.code in NON_ACKNOWLEDGEABLE_CODES
        ):
            continue
        finding.acknowledged = True
        finding.acknowledged_reason = record.get("reason") or None
        finding.acknowledged_at = record.get("at")
        matched += 1
    return matched


@router.post("/acknowledge/{session_id}")
async def acknowledge_endpoint(
    session_id: str,
    body: dict = Body(...),
):
    """Accept or clear a flagged finding.

    Body: `{"route_id": "R06-...", "code": "DRIVER_HOURS_EXCEEDED",
            "reason": "relay driver assigned manually"}`
    Send `{"clear": true}` with the same route_id/code to undo.
    """
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "Unknown session")
    result = sess.get("result")
    if result is None:
        raise HTTPException(409, "Session has no plan yet; optimize first")

    route_id = str(body.get("route_id") or "")
    code = str(body.get("code") or "")
    if not code:
        raise HTTPException(422, "code is required")

    existing: list[dict] = list(sess.get(_SESSION_KEY) or [])
    existing = [
        a for a in existing
        if (str(a.get("route_id") or ""), str(a.get("code") or "")) != (route_id, code)
    ]

    if not body.get("clear"):
        if code in NON_ACKNOWLEDGEABLE_CODES:
            raise HTTPException(
                422,
                f"{code} is a non-waivable plan integrity finding; correct the "
                "input or plan and re-run instead",
            )
        reason = str(body.get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "reason is required when accepting a finding")
        existing.append({
            "route_id": route_id,
            "code": code,
            "reason": reason,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

    cleared = bool(body.get("clear"))
    from .plan_editor import push_edit_snapshot, stamp_edit_history_meta
    push_edit_snapshot(
        sess,
        f"{'Cleared acceptance of' if cleared else 'Accepted'} {code}"
        + (f" on {route_id}" if route_id else ""),
    )

    # Re-apply from scratch so a cleared acknowledgement actually un-marks.
    for finding in result.exceptions:
        finding.acknowledged = False
        finding.acknowledged_reason = None
        finding.acknowledged_at = None
    matched = apply_acknowledgements(result, existing)

    sess[_SESSION_KEY] = existing
    stamp_edit_history_meta(result, sess)
    sess["result"] = result
    plan_events.record(
        session_id, plan_events.ACKNOWLEDGEMENT,
        f"{'Cleared the acceptance of' if cleared else 'Accepted'} {code}" + (f" on {route_id}" if route_id else ""),
        data={"route_id": route_id, "code": code, "cleared": cleared, "accepted_findings": matched},
        sess=sess,
    )
    store.save(session_id, sess)

    readiness = result.readiness
    return {
        "session_id": session_id,
        "acknowledged": matched,
        "acknowledgements": existing,
        "readiness": readiness.model_dump(),
        "result": result.model_dump(),
    }


@router.get("/acknowledge/{session_id}")
async def list_acknowledgements(session_id: str):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "Unknown session")
    return {
        "session_id": session_id,
        "acknowledgements": list(sess.get(_SESSION_KEY) or []),
    }
