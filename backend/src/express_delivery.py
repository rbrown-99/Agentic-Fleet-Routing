"""Denver Acme Express routing: dedicated 08:00 morning R26 truck and Monday-to-Friday MIX delivery.

Acme Denver answered in fleet operating policy:
- Acme Express accounts (22804, 22805, 22806, 22807, 22809, 22815, 22819) run on their own separate morning route on a
  smaller refrigerated truck (R26 / 26', 700 cube) departing around 08:00 on the delivery morning.
- Friday Mix2 Acme Express orders deliver Monday (the December 1, 2026 Acme Express Delivery Schedule lists MIX dispatch days
  Sunday through Thursday for Monday through Friday morning delivery, with no Friday or Saturday MIX dispatch).

On a Friday or Saturday MIX session (Saturday or Sunday delivery), Acme Express MIX lines are held out for Monday's
Acme Express run with a clear note on the plan and in ``/api/orders/{session_id}``. On Sunday-through-Thursday MIX
sessions (Monday-through-Friday delivery), Acme Express orders are routed on dedicated ``26'`` (700-cube) morning route(s)
departing at ``08:00`` on the delivery morning.

Also surfaces an informational session note for ``DEN-R6`` when a board carries Ponca (``PON``) lines naming the next
day's Julian day or repeated cigarette (``CIG``) lines across Mix2, reminding the router of the confirmed day-prior WMS
release / next-day Grocery combine workflow without auto-dropping freight.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from datetime import date

from .dc_profiles import DcProfile
from .models import Order
from .run_setup import HELD_EXPRESS_MONDAY

CONTEXT_KEY = "express_hold"
_LIST_LIMIT = 12


def _store_key(code: str) -> tuple[bool, int, str]:
    digits = "".join(ch for ch in code if ch.isdigit())
    return (not digits, int(digits) if digits else 0, code)


def _codes_text(codes: Sequence[str]) -> str:
    text = ", ".join(codes[:_LIST_LIMIT])
    return text + (f" (+{len(codes) - _LIST_LIMIT} more)" if len(codes) > _LIST_LIMIT else "")


def split_weekend_express(
    profile: DcProfile,
    orders: Sequence[Order],
    delivery_date: date | None = None,
) -> tuple[list[Order], list[Order]]:
    """Split ``orders`` into ``(kept_to_plan, held_for_monday)`` for weekend MIX Acme Express lines."""
    rule = profile.express_rule
    if rule is None or not orders:
        return list(orders), []
    kept: list[Order] = []
    held: list[Order] = []
    for order in orders:
        eff_date = order.required_delivery_date or delivery_date
        if (
            order.location_code in rule.accounts
            and (order.route_group or "").upper() == "MIX"
            and eff_date is not None
            and eff_date.weekday() not in rule.mix_delivery_weekdays
        ):
            held.append(order)
        else:
            kept.append(order)
    return kept, held


def summarize_express(profile: DcProfile, held: Sequence[Order]) -> dict | None:
    """Session summary of Acme Express lines held out for Monday delivery."""
    rule = profile.express_rule
    if rule is None:
        return None
    return {
        "stores": sorted({order.location_code for order in held}, key=_store_key),
        "lines": len(held),
        "cube": round(sum(float(order.cube) for order in held), 1),
        "weight_lbs": round(sum(float(order.weight_lbs) for order in held), 1),
        "source": rule.cite,
    }


def express_note(summary: dict | None) -> str | None:
    """Plan note when Friday/Saturday Mix2 Acme Express orders are held for Monday delivery."""
    if not summary or not summary.get("lines"):
        return None
    stores = list(summary["stores"])
    lines, count = int(summary["lines"]), len(stores)
    line_word = "line" if lines == 1 else "lines"
    acct_word = "account" if count == 1 else "accounts"
    cube, weight = float(summary["cube"]), float(summary["weight_lbs"])
    return (
        f"Held out {lines} Acme Express Mix {line_word} at {count} {acct_word} ({_codes_text(stores)}) "
        f"for Monday delivery ({summary['source']}): {weight:,.0f} lb and {cube:,.0f} cube. "
        "Acme Express MIX orders deliver Monday through Friday on the 08:00 R26 truck."
    )


def hold_express_orders(sess: dict, held: Sequence[Order]) -> None:
    """Record Acme Express lines held for Monday in ``sess['held_orders']``."""
    reasons = dict(sess.get("held_reasons") or {})
    others = [order for order in sess.get("held_orders") or [] if reasons.get(order.order_id) != HELD_EXPRESS_MONDAY]
    reasons = {order_id: why for order_id, why in reasons.items() if why != HELD_EXPRESS_MONDAY}
    sess["held_orders"] = [*others, *held]
    sess["held_reasons"] = {**reasons, **{order.order_id: HELD_EXPRESS_MONDAY for order in held}}


def held_express_orders(sess: dict) -> list[Order]:
    reasons = sess.get("held_reasons") or {}
    return [order for order in sess.get("held_orders") or [] if reasons.get(order.order_id) == HELD_EXPRESS_MONDAY]


def record_express(sess: dict, summary: dict | None) -> None:
    context = sess.setdefault("input_context", {})
    if summary is None:
        context.pop(CONTEXT_KEY, None)
    else:
        context[CONTEXT_KEY] = summary


def session_express_notes(sess: dict) -> list[str]:
    note = express_note((sess.get("input_context") or {}).get(CONTEXT_KEY))
    return [note] if note else []


_NOTE_START = re.compile(r"^Held out [\d,]+ Acme Express Mix lines? ")


def refresh_express_warning(sess: dict) -> None:
    warnings = list(sess.get("input_warnings") or [])
    note = express_note((sess.get("input_context") or {}).get(CONTEXT_KEY))
    at = next((i for i, item in enumerate(warnings) if _NOTE_START.match(item)), None)
    kept = [item for item in warnings if not _NOTE_START.match(item)]
    if note is not None:
        kept.insert(len(kept) if at is None else min(at, len(kept)), note)
    sess["input_warnings"] = kept


_PON_DAY_RX = re.compile(r"\bPON\s*(\d{3})\b", re.IGNORECASE)


def cross_session_repeat_notes(profile: DcProfile, orders: Sequence[Order], dispatch_date: date | None) -> list[str]:
    """Non-blocking visibility note for DEN-R6 day-prior WMS release / Mix2 CIG repeats."""
    if profile.id != "denver" or not orders:
        return []
    notes: list[str] = []
    if dispatch_date is not None:
        next_doy = ((dispatch_date.timetuple().tm_yday) % 366) + 1
        next_pon = [
            o for o in orders
            if (o.commodity_raw or "").strip().upper() == "PON"
            and any(int(m) == next_doy for m in _PON_DAY_RX.findall(o.comments or ""))
        ]
        if next_pon:
            stores = sorted({o.location_code for o in next_pon}, key=_store_key)
            notes.append(
                f"Ponca timing note: "
                f"{len(next_pon)} PON line(s) at {_codes_text(stores)} reference next-day PON{next_doy:03d}. "
                "Kept on this plan as uploaded to release WMS work; re-route to combine once next-day Grocery bills."
            )
    cig_counts = Counter(
        (o.location_code, round(float(o.weight_lbs), 1), round(float(o.cube), 1))
        for o in orders
        if (o.commodity_raw or "").strip().upper() == "CIG"
    )
    dup_cig_stores = sorted({code for (code, _w, _c), n in cig_counts.items() if n > 1}, key=_store_key)
    if dup_cig_stores:
        notes.append(
            f"Duplicate cigarette lines: store(s) "
            f"{_codes_text(dup_cig_stores)} have identical CIG lines on the uploaded boards; "
            "Acme confirmed Mix2 CIG repeats are a source-board error."
        )
    return notes
