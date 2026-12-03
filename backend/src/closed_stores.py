"""Stores a DC does not deliver: closed, or another DC's.

Acme Denver: "If a Denver order board names a store that is closed or belongs to another DC,
what should the pilot do?" "Skip its order lines and say so in the plan's notes." Their answer named the
stores: 683 and 2563 (closed), 4025 and 4041 (SLC's), "All listed Colorado stores are closed", and store
1998 "is planned to close in fleet operating policy 2026".

A board line for such a store is held out of the run, not routed and not rejected: the order board still
lists it with the reason, and the plan's notes name each store, how many lines and how much freight is
left off. A store with a closing date is skipped from that delivery date on. The standing list is
``DcProfile.closed_stores_rule`` (including Cheyenne store 2469, confirmed closed in fleet operating policy, while
4613P, 4614P and 4615P still deliver).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .dc_profiles import ClosedStore, DcProfile
from .models import Order
from .run_setup import HELD_STORE_CLOSED


def _out_on(entry: ClosedStore, delivery: date | None) -> bool:
    """Whether a store with this entry takes no delivery on that date."""
    if entry.from_date is None or delivery is None:
        return True
    return delivery >= date.fromisoformat(entry.from_date)


def split_closed_orders(profile: DcProfile, orders: Sequence[Order]) -> tuple[list[Order], list[Order]]:
    """The lines to plan and the lines for stores the DC does not deliver."""
    rule = profile.closed_stores_rule
    if rule is None:
        return list(orders), []
    kept: list[Order] = []
    skipped: list[Order] = []
    for order in orders:
        entry = rule.stores.get(order.location_code)
        if entry is not None and _out_on(entry, order.required_delivery_date):
            skipped.append(order)
        else:
            kept.append(order)
    return kept, skipped


def _store_key(code: str) -> tuple[bool, int, str]:
    digits = "".join(ch for ch in code if ch.isdigit())
    return (not digits, int(digits) if digits else 0, code)


def _does_not_deliver(profile: DcProfile) -> str:
    return f"that {profile.label} does not deliver"


def closed_store_note(profile: DcProfile, skipped: Sequence[Order]) -> str | None:
    """The plan's note on the lines left off, or None when nothing was."""
    rule = profile.closed_stores_rule
    if rule is None or not skipped:
        return None
    codes = sorted({order.location_code for order in skipped}, key=_store_key)
    reasons = []
    for code in codes:
        entry = rule.stores[code]
        reasons.append(f"{code} ({entry.why}{f' from {entry.from_date}' if entry.from_date else ''})")
    lines = len(skipped)
    weight = sum(float(order.weight_lbs) for order in skipped)
    cube = sum(float(order.cube) for order in skipped)
    return (
        f"Skipped {lines} order line{'s' if lines != 1 else ''} at {len(codes)} "
        f"store{'s' if len(codes) != 1 else ''} {_does_not_deliver(profile)} ({rule.cite}): "
        f"{', '.join(reasons)}. The {weight:,.0f} lb and {cube:,.0f} cube they carry is not on this plan."
    )


def hold_closed_orders(sess: dict, skipped: Sequence[Order]) -> None:
    """Record the skipped lines on the session as held out, with the reason, beside any already held."""
    if not skipped:
        return
    held = list(sess.get("held_orders") or [])
    known = {order.order_id for order in held}
    sess["held_orders"] = [*held, *(order for order in skipped if order.order_id not in known)]
    sess["held_reasons"] = {
        **(sess.get("held_reasons") or {}),
        **{order.order_id: HELD_STORE_CLOSED for order in skipped},
    }


def session_closed_store_notes(sess: dict, profile: DcProfile) -> list[str]:
    """The same note for a plan that is re-solved or appended to, from the lines the session holds."""
    reasons = sess.get("held_reasons") or {}
    skipped = [order for order in sess.get("held_orders") or [] if reasons.get(order.order_id) == HELD_STORE_CLOSED]
    note = closed_store_note(profile, skipped)
    return [note] if note else []


def refresh_closed_store_warning(sess: dict, profile: DcProfile) -> None:
    """Keep the session's stored input warnings in step with the lines held out.

    A plain re-solve replays the warnings stored at parse, so after an append holds more lines the parse-time
    note would be stale, or missing when the board had no closed store.
    """
    stale = f" {_does_not_deliver(profile)} ("
    others = [text for text in sess.get("input_warnings") or [] if not (text.startswith("Skipped ") and stale in text)]
    sess["input_warnings"] = [*session_closed_store_notes(sess, profile), *others]
