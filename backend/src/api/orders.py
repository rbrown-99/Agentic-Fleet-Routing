"""GET /api/orders/{session_id} — raw parsed orders for the side-pane.

Returns the same Order objects the solver consumed (post-validation,
pre-aggregation) so the dispatcher UI can render Acme's Routable
Order Board panel beside the route table without re-uploading the file.

Output shape: a flat list of order dicts (each `Order.model_dump()`)
plus a small summary block (`n_orders`, `unique_destinations`,
`crossdock_count`, `routed_count`, `order_groups`, `districts`,
`states`) for the panel's filter chips, and `held_orders`: lines the SLC
run setup kept off this run, each with `held_reason`.
"""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, HTTPException

from ..run_setup import HELD_REASON_LABELS
from ..state import store

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.get("/{session_id}")
def get_orders(session_id: str):
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    orders = sess.get("orders") or []
    held = sess.get("held_orders") or []
    reasons = sess.get("held_reasons") or {}

    dests = Counter()
    groups = Counter()
    districts = Counter()
    states = Counter()
    crossdock_count = 0
    routed_count = 0
    for o in orders:
        dests[o.location_code] += 1
        if o.is_crossdock:
            crossdock_count += 1
        if getattr(o, "routed", False):
            routed_count += 1
        og = getattr(o, "order_group", None)
        if og:
            groups[og] += 1
        d = getattr(o, "district", None)
        if d:
            districts[d] += 1
        s = getattr(o, "state", None)
        if s:
            states[s] += 1

    return {
        "session_id": session_id,
        "summary": {
            "n_orders": len(orders),
            "held_count": len(held),
            "unique_destinations": len(dests),
            "crossdock_count": crossdock_count,
            "routed_count": routed_count,
            "order_groups": [
                {"key": k, "count": v} for k, v in groups.most_common()
            ],
            "districts": [
                {"key": k, "count": v} for k, v in districts.most_common()
            ],
            "states": [
                {"key": k, "count": v} for k, v in states.most_common()
            ],
            "top_destinations": [
                {"location_code": k, "count": v}
                for k, v in dests.most_common(20)
            ],
        },
        "orders": [o.model_dump(mode="json") for o in orders],
        # Lines this run's setup kept off the plan, with the reason, so the
        # order board still accounts for everything that was uploaded.
        "held_orders": [
            {
                **o.model_dump(mode="json"),
                "held_reason": reasons.get(o.order_id),
                "held_reason_label": HELD_REASON_LABELS.get(reasons.get(o.order_id) or "", None),
            }
            for o in held
        ],
    }
