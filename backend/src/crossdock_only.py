"""Stores whose only Grocery freight is GR50 cross-dock.

the legacy router's routed Denver Grocery files for Friday 10/23 and Thursday 10/29 give a stop to every store that has
regular Grocery freight on the board, with that store's GR50 cross-dock lines on the same stop, and to none of the
seven stores each day whose only Grocery lines are GR50 cross-dock. The smallest Grocery stop in the four Grocery files
(10/22, 10/23, 10/29 and 10/30) is 81 cube. The board file is named "GR50 Xdock rides with Gro". Planned as stops of
their own, those stores are what made the pilot's Grocery plans cost more than the legacy router's (a truck to Rapid City for
7 cube).

Acme Denver confirmed in fleet operating policy that those lines wait for the store's next Grocery delivery, whatever
the store or the size of the order, so a run holds them out of the plan, the plan's notes name the stores and the freight
left off, and the Order board lists the lines as Cross-dock freight only. Plan setup can plan them instead; the held lines
are never dropped from the run.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from .dc_profiles import DcProfile
from .models import Order
from .run_setup import HELD_CROSSDOCK_ONLY

HOLD = "hold"
PLAN = "plan"
MODES = (HOLD, PLAN)
# Where a session keeps what a run did, so a re-plan or an append says the same thing again.
CONTEXT_KEY = "crossdock_only"
_LIST_LIMIT = 12


def parse_mode(value: str | None) -> str:
    """The Plan setup choice: hold the lines out (the default) or plan them. Raises ValueError."""
    text = str(value if value is not None else HOLD).strip().casefold() or HOLD
    if text not in MODES:
        raise ValueError("crossdock_only_stores must be hold or plan")
    return text


def _store_key(code: str) -> tuple[bool, int, str]:
    digits = "".join(ch for ch in code if ch.isdigit())
    return (not digits, int(digits) if digits else 0, code)


def crossdock_only_lines(profile: DcProfile, orders: Sequence[Order]) -> list[Order]:
    """The cross-dock lines at stores that have no regular line in the same route group."""
    rule = profile.crossdock_only_rule
    if rule is None:
        return []
    regular = {(order.location_code, order.route_group) for order in orders if not order.is_crossdock}
    return [
        order for order in orders
        if order.is_crossdock
        and order.route_group in rule.route_groups
        and (order.location_code, order.route_group) not in regular
    ]


def split_crossdock_only(
    profile: DcProfile, orders: Sequence[Order], mode: str,
) -> tuple[list[Order], list[Order], list[Order]]:
    """The lines to plan, the lines held out, and every cross-dock-only line (held or not)."""
    only = crossdock_only_lines(profile, orders)
    if mode != HOLD or not only:
        return list(orders), [], only
    held_ids = {order.order_id for order in only}
    return [order for order in orders if order.order_id not in held_ids], only, only


def summarize(profile: DcProfile, only: Sequence[Order], mode: str) -> dict | None:
    """What a run did with the cross-dock-only lines, kept with the session; None where the DC has no such rule."""
    rule = profile.crossdock_only_rule
    if rule is None:
        return None
    return {
        "mode": mode,
        "stores": sorted({order.location_code for order in only}, key=_store_key),
        "lines": len(only),
        "cube": round(sum(float(order.cube) for order in only), 1),
        "weight_lbs": round(sum(float(order.weight_lbs) for order in only), 1),
        "source": rule.cite,
    }


def _codes_text(codes: Sequence[str]) -> str:
    text = ", ".join(codes[:_LIST_LIMIT])
    return text + (f" (+{len(codes) - _LIST_LIMIT} more)" if len(codes) > _LIST_LIMIT else "")


def crossdock_only_note(summary: dict | None) -> str | None:
    """The plan's note on the cross-dock-only lines, or None when the run had none."""
    if not summary or not summary.get("lines"):
        return None
    stores = list(summary["stores"])
    lines, count = int(summary["lines"]), len(stores)
    line_word, store_word = ("line" if lines == 1 else "lines"), ("store" if count == 1 else "stores")
    cube, weight = float(summary["cube"]), float(summary["weight_lbs"])
    if summary.get("mode") == HOLD:
        return (
            f"Held out {lines} GR50 cross-dock {line_word} at {count} {store_word} with no other Grocery freight on "
            f"this run ({summary['source']}): {_codes_text(stores)}. The {weight:,.0f} lb and {cube:,.0f} cube they "
            "carry is not on this plan. the legacy router's routed Grocery files give such a store no stop. Plan setup can "
            "plan them instead."
        )
    return (
        f"{lines} GR50 cross-dock {line_word} at {count} {store_word} ({_codes_text(stores)}) {'is' if lines == 1 else 'are'} "
        f"the only Grocery freight {'that store has' if count == 1 else 'those stores have'}; the legacy router's routed Grocery "
        f"files give such a store no stop ({summary['source']}). This plan gives each its own stop, {cube:,.0f} cube in "
        "all. Plan setup can hold them out instead."
    )


def hold_crossdock_orders(sess: dict, held: Sequence[Order]) -> None:
    """Record the lines held out as cross-dock only, replacing any held that way before (a re-plan decides again)."""
    reasons = dict(sess.get("held_reasons") or {})
    others = [order for order in sess.get("held_orders") or [] if reasons.get(order.order_id) != HELD_CROSSDOCK_ONLY]
    reasons = {order_id: why for order_id, why in reasons.items() if why != HELD_CROSSDOCK_ONLY}
    sess["held_orders"] = [*others, *held]
    sess["held_reasons"] = {**reasons, **{order.order_id: HELD_CROSSDOCK_ONLY for order in held}}


def held_crossdock_orders(sess: dict) -> list[Order]:
    """The lines the session holds out as cross-dock only."""
    reasons = sess.get("held_reasons") or {}
    return [order for order in sess.get("held_orders") or [] if reasons.get(order.order_id) == HELD_CROSSDOCK_ONLY]


def record_crossdock_only(sess: dict, summary: dict | None) -> None:
    """Keep what the run did beside the session's other inputs."""
    context = sess.setdefault("input_context", {})
    if summary is None:
        context.pop(CONTEXT_KEY, None)
    else:
        context[CONTEXT_KEY] = summary


def session_mode(sess: dict) -> str:
    """How the session was started: hold unless Plan setup chose to plan the lines."""
    stored = (sess.get("input_context") or {}).get(CONTEXT_KEY) or {}
    return stored.get("mode") if stored.get("mode") in MODES else HOLD


def session_crossdock_notes(sess: dict) -> list[str]:
    """The same note for a plan that is re-solved or appended to, from what the session recorded."""
    note = crossdock_only_note((sess.get("input_context") or {}).get(CONTEXT_KEY))
    return [note] if note else []


_NOTE_START = re.compile(r"^(Held out )?[\d,]+ GR50 cross-dock lines? ")


def refresh_crossdock_warning(sess: dict) -> None:
    """Keep the session's stored input warnings in step with what the run did with the cross-dock-only lines.

    A plain re-solve replays the warnings stored at parse, so after an append decides again the parse-time
    note would be stale, or missing when the board had none.
    """
    others = [text for text in sess.get("input_warnings") or [] if not _NOTE_START.match(text)]
    sess["input_warnings"] = [*session_crossdock_notes(sess), *others]
