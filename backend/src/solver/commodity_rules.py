"""Store mail and Grocery Distributor never share a trailer with Frozen.

Operating policy: "Grocery Distributor and Mail load with Fresh but can
also be loaded with Grocery. Either is acceptable. Frozen would be the only
commodity they cannot go with."

Operating policy: on a set of doubles, store mail or Grocery Distributor
may ride in one trailer while Frozen rides in the other; a single trailer never
carries both.

Store mail and Grocery Distributor are recognised by the board's commodity code (the
DC profile's ``no_frozen_codes``). A line is Frozen when Run setup would plan it
as Frozen (``run_setup.order_commodity``): the order group names the Frozen
board (FRO, FRZ or OVF FRO), and a line without a recognised group falls back
to its freezer temperature. Acme SLC confirmed this reading in fleet operating policy, noting that Frozen orders should only appear on Fresh boards for
store 130, which is a three-commodity super combo (Fro, Gro, Fre on one route).
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from ..models import Exception_

DIST_MAIL = "dist_mail"
FROZEN = "frozen"
FINDING_CODE = "DIST_MAIL_WITH_FROZEN"
RULE_SOURCE = "Fleet operating policy"

_SEPARATORS = re.compile(r"[^A-Z0-9]+")


def normalize_code(value: Any) -> str:
    """'DIST - GRO', 'dist_gro' and 'DIST GRO ' all read as 'DIST GRO'."""
    return _SEPARATORS.sub(" ", str(value or "").upper()).strip()


def no_frozen_codes(bundle) -> frozenset[str]:
    """Codes that never ride with Frozen for the bundle's DC (empty when none)."""
    from ..dc_profiles import profile_for_bundle

    return profile_for_bundle(bundle).no_frozen_codes


def _field(line, name: str):
    return line.get(name) if isinstance(line, dict) else getattr(line, name, None)


def line_kind(line, codes: frozenset[str]) -> str | None:
    """DIST_MAIL, FROZEN or None for a planned order line (dict or StopOrderLine).

    Lines from plans saved before ``board_commodity`` existed are never Frozen
    here, so an old plan is not flagged until it is re-optimized.
    """
    if not codes:
        return None
    if normalize_code(_field(line, "commodity_raw")) in codes:
        return DIST_MAIL
    if _field(line, "board_commodity") == FROZEN:
        return FROZEN
    return None


def order_kind(order, codes: frozenset[str]) -> str | None:
    """DIST_MAIL, FROZEN or None for a board Order."""
    if not codes:
        return None
    if normalize_code(getattr(order, "commodity_raw", None)) in codes:
        return DIST_MAIL
    from ..run_setup import order_commodity

    return FROZEN if order_commodity(order) == FROZEN else None


def non_super_combo_fresh_freezer_notes(orders: Iterable, profile) -> list[str]:
    """Note when a Fresh board carries freezer-temperature lines for any store other than super-combo 130."""
    super_stores = getattr(profile, "super_combo_stores", frozenset()) or frozenset()
    if not super_stores:
        return []
    from ..run_setup import order_commodity

    flagged = sorted({
        str(getattr(o, "location_code", ""))
        for o in orders
        if order_commodity(o) == "fresh"
        and getattr(o, "temperature_group", None) == "FREEZER_0F"
        and str(getattr(o, "location_code", "")) not in super_stores
    })
    if not flagged:
        return []
    sample = ", ".join(flagged[:8]) + (f" (+{len(flagged) - 8} more)" if len(flagged) > 8 else "")
    return [(
        f"Fresh-board freezer lines: {len(flagged)} store(s) ({sample}) "
        "carry freezer-temperature items on the Fresh board; Acme noted Frozen orders belong on Fresh boards "
        f"only for super-combo store {', '.join(sorted(super_stores))} (Fro, Gro, Fre on one route)."
    )]


def kinds_of(lines: Iterable, codes: frozenset[str]) -> set[str]:
    return {kind for line in lines if (kind := line_kind(line, codes)) is not None}


def mixes_dist_mail_and_frozen(lines: Iterable, codes: frozenset[str]) -> bool:
    return kinds_of(lines, codes) == {DIST_MAIL, FROZEN}


def _demand_from_lines(demand: dict, lines: list[dict]) -> dict:
    cross_dock_for: list[str] = []
    for line in lines:
        target = line.get("cross_dock_for")
        if target and target not in cross_dock_for:
            cross_dock_for.append(target)
    return {
        **demand,
        "weight_lbs": sum(float(line["weight_lbs"]) for line in lines),
        "cube": sum(float(line["cube"]) for line in lines),
        "cases": sum(int(line.get("cases") or 0) for line in lines),
        "order_ids": [line["order_id"] for line in lines],
        "order_lines": list(lines),
        "is_crossdock": any(bool(line.get("is_crossdock")) for line in lines),
        "cross_dock_for": cross_dock_for,
    }


def split_frozen_from_dist_mail(
    demands: list[dict], codes: frozenset[str],
) -> tuple[list[dict], int]:
    """Give a store's Frozen lines their own delivery node when the store also
    has Distributor or mail, so single trailers keep them apart while a set of doubles
    can carry both on separate trailers. Returns the demands
    and how many were split."""
    if not codes:
        return demands, 0
    out: list[dict] = []
    split = 0
    for demand in demands:
        lines = list(demand.get("order_lines") or [])
        kinds = [line_kind(line, codes) for line in lines]
        if DIST_MAIL not in kinds or FROZEN not in kinds:
            out.append(demand)
            continue
        code = demand["location_code"]
        non_frozen = _demand_from_lines(
            demand, [line for line, kind in zip(lines, kinds) if kind != FROZEN],
        )
        frozen_part = _demand_from_lines(
            demand, [line for line, kind in zip(lines, kinds) if kind == FROZEN],
        )
        non_frozen["dist_frozen_split_of"] = code
        frozen_part["dist_frozen_split_of"] = code
        out.append(non_frozen)
        out.append(frozen_part)
        split += 1
    return out, split


def dist_mail_frozen_findings(
    route, bundle, codes: frozenset[str] | None = None,
) -> list[Exception_]:
    """Check that store mail / Grocery Distributor never share a trailer with Frozen.

    Single trailers never carry both. On a set of doubles, mail or
    Distributor may ride in one trailer while Frozen rides in the other: ``route.trailer_loads`` is checked trailer by trailer
    when present, and ``plan_intact_loads`` is tried otherwise.
    """
    rule_codes = no_frozen_codes(bundle) if codes is None else codes
    if not rule_codes:
        return []
    all_lines = [line for stop in route.stops for line in stop.orders]
    if not mixes_dist_mail_and_frozen(all_lines, rule_codes):
        return []

    from .trailer_loading import is_double_set, plan_intact_loads, trailer_slots

    if not is_double_set(route.trailer_config):
        return [Exception_(
            severity="VIOLATION",
            code=FINDING_CODE,
            route_id=route.route_id,
            message=(
                f"{route.route_id} carries store mail or Grocery Distributor on the same "
                "single trailer as Frozen. Acme (2026-09-30, 2026-11-19): "
                "they ride with Fresh or Grocery, never in the same trailer as "
                "Frozen. Move them to another route, use a set of doubles, or "
                "re-optimize."
            ),
        )]

    if len(route.trailer_loads) == 2:
        by_stop_order = {
            (stop.location_code, line.order_id): line
            for stop in route.stops for line in stop.orders
        }
        offending: list[str] = []
        for load in route.trailer_loads:
            resolved = [
                line if line.board_commodity is not None
                else by_stop_order.get((stop.location_code, line.order_id), line)
                for stop in load.stops
                for line in stop.lines
                if line.share > 1e-9
            ]
            if mixes_dist_mail_and_frozen(resolved, rule_codes):
                offending.append(f"the {load.position}")
        if not offending:
            return []
        where = " and ".join(offending)
        return [Exception_(
            severity="VIOLATION",
            code=FINDING_CODE,
            route_id=route.route_id,
            message=(
                f"{route.route_id} mixes store mail or Grocery Distributor with Frozen in "
                f"{where}. On a set of doubles they may share the set only when "
                "mail/Distributor rides in one trailer and Frozen in the other "
                ". Move lines to another route "
                "or re-optimize."
            ),
        )]

    slots = trailer_slots(route, bundle)
    if slots and plan_intact_loads(route, slots, bundle) is not None:
        return []
    return [Exception_(
        severity="VIOLATION",
        code=FINDING_CODE,
        route_id=route.route_id,
        message=(
            f"{route.route_id} ({route.trailer_config}) carries both store mail / "
            "Grocery Distributor and Frozen, and no two-trailer load keeps them in "
            "separate trailers within each trailer's capacity (Acme "
            "2026-11-19). Move part of the freight to another route or "
            "re-optimize."
        ),
    )]

