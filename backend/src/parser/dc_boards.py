"""Normalize order boards for DC profiles planned one routing session at a time.

Denver (DC 05) exports one board per route group: Frozen, Grocery, the GR50
cross-dock file that rides with Grocery, Mix and Milk. The complete Mix board
carries undated MIX and Mix2 groups beside the dated MIX-NIGHT Mix board. The
shared Routable Order Board parser reads every line; this module adds what
differs by DC: board-scoped order IDs, profile commodity codes, route groups,
board dates and the single routing session the boards form.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable

from ..dc_profiles import DcProfile, RoutingSessionSpec, profile_owning_board
from ..models import Order


class DcBoardError(ValueError):
    """Boards that cannot be planned as one session for the selected DC."""


_MMDD_GROUP = re.compile(r"^(?P<mmdd>\d{4})(?P<code>[A-Z]+)$")
_JULIAN_GROUP = re.compile(r"^(?P<code>[A-Z]+)(?P<lane>\d{2})(?P<julian>\d{3})$")
# Undated groups such as Mix2 on the complete 9/22 Mix board (2026-10-01).
_NUMBERED_GROUP = re.compile(r"^(?P<code>[A-Z]+)\d{1,2}$")
_FILENAME_DATE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})(?!\d)")
_FILENAME_MONTH_DAY = re.compile(r"(?<![A-Za-z\d.])(\d{1,2})\.(\d{1,2})(?!\d)(?!\.\d)")
_COMMENT_DATE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)")

# FROZEN and GROCERY are the undated groups on the boards the team saves as
# "FRZ ROB 10.23.xlsx" and "GRO ROB 10.23.xlsx".
_GROUP_CODES = {
    "FRZ": "FRZ", "FRO": "FRZ", "FZ": "FRZ", "FROZEN": "FRZ",
    "GRO": "GRO", "GR": "GRO", "GROCERY": "GRO",
    "MIX": "MIX", "MX": "MIX", "MILK": "MIX", "MLK": "MIX",
}
_BOARD_LABELS = {"FRZ": "Frozen", "GRO": "Grocery", "MIX": "Mix"}


@dataclass
class DcBoardAnalysis:
    orders: list[Order]
    session: RoutingSessionSpec
    dispatch_date: date
    delivery_date: date
    boards: list[str]
    notes: list[str] = field(default_factory=list)


def filename_date(filename: str | None, reference: date | None = None) -> date | None:
    """Denver filenames carry the pull date as M.D.YY (``..._9.22.26.xlsx``).

    A year-less M.D (``9.22 MIX.xlsx``) resolves to the occurrence nearest the
    reference date, which defaults to today.
    """
    match = _FILENAME_DATE.search(filename or "")
    if match:
        month, day, year = (int(part) for part in match.groups())
        if year < 100:
            year += 2000
        try:
            return date(year, month, day)
        except ValueError:
            return None
    match = _FILENAME_MONTH_DAY.search(filename or "")
    if not match:
        return None
    reference = reference or date.today()
    try:
        return _near(date(reference.year, int(match.group(1)), int(match.group(2))), reference)
    except ValueError:
        return None


def _near(candidate: date, reference: date) -> date:
    """Resolve a year-less date to the occurrence nearest the reference."""
    if candidate < reference - timedelta(days=183):
        return candidate.replace(year=candidate.year + 1)
    if candidate > reference + timedelta(days=183):
        return candidate.replace(year=candidate.year - 1)
    return candidate


def _group_date(order_group: str, reference: date) -> date | None:
    """Delivery date encoded in a Denver order group, if any."""
    key = (order_group or "").strip().upper()
    match = _MMDD_GROUP.match(key)
    if match:
        mmdd = match.group("mmdd")
        try:
            return _near(date(reference.year, int(mmdd[:2]), int(mmdd[2:])), reference)
        except ValueError:
            return None
    match = _JULIAN_GROUP.match(key)
    if match:
        day_of_year = int(match.group("julian"))
        if 1 <= day_of_year <= 366:
            candidate = date(reference.year, 1, 1) + timedelta(days=day_of_year - 1)
            if candidate.year == reference.year:
                return _near(candidate, reference)
    return None


def _comment_date(comment: str | None, reference: date) -> date | None:
    match = _COMMENT_DATE.search(comment or "")
    if not match:
        return None
    try:
        return _near(date(reference.year, int(match.group(1)), int(match.group(2))), reference)
    except ValueError:
        return None


def route_group_for(order: Order, filename: str | None = None) -> str | None:
    key = (order.order_group or "").strip().upper()
    if key in _GROUP_CODES:
        return _GROUP_CODES[key]
    for pattern in (_MMDD_GROUP, _JULIAN_GROUP, _NUMBERED_GROUP):
        match = pattern.match(key)
        if match and match.group("code") in _GROUP_CODES:
            return _GROUP_CODES[match.group("code")]
    name = (filename or "").upper()
    for token, group in (
        ("GR50", "GRO"), ("FROZEN", "FRZ"), ("FRZ", "FRZ"), ("MILK", "MIX"), ("MIX", "MIX"), ("GRO", "GRO"),
    ):
        if token in name:
            return group
    return None


def board_label(order: Order) -> str:
    key = (order.order_group or "").strip().upper()
    if key.startswith("GR50"):
        return "GR50 cross-dock"
    if key == "MILK":
        return "Milk"
    return _BOARD_LABELS.get(order.route_group or "", "Board")


def foreign_board_message(orders: Iterable[Order], profile: DcProfile) -> str | None:
    """Explain boards positively identified as another DC's export."""
    for order in orders:
        owner = profile_owning_board(order.source_code, order.site)
        if owner is not None and owner.id != profile.id:
            return (
                f"These order boards are from {owner.label} ({owner.dc_code}). "
                f"Choose {owner.short_label} in the Distribution center picker and run again."
            )
    return None


def normalize_board_orders(
    profile: DcProfile, orders: list[Order], filename: str | None,
) -> list[Order]:
    """Apply profile rules to one freshly parsed board."""
    pulled = filename_date(filename, orders[0].order_date if orders else None)
    normalized: list[Order] = []
    for order in orders:
        group = route_group_for(order, filename)
        if group is None:
            raise DcBoardError(
                f"Cannot tell which {profile.label} routing session "
                f"'{filename or 'board'}' belongs to (order group "
                f"{order.order_group or 'blank'})."
            )
        update: dict = {
            "route_group": group,
            # Line IDs restart per board and Reference IDs repeat across boards
            # (Milk and Mix both use 223), so scope them to the board.
            "order_id": f"{(order.order_group or group).strip().upper()}:{order.order_id}",
        }
        if pulled is not None:
            update["order_date"] = pulled
        override = profile.commodity_overrides.get((order.commodity_raw or "").strip().upper())
        if override is not None:
            update["commodity_group"], update["temperature_group"] = override
        if (order.order_group or "").strip().upper().startswith("GR50"):
            update["is_crossdock"] = True
        normalized.append(order.model_copy(update=update))
    return normalized


def plan_session(profile: DcProfile, orders: list[Order]) -> DcBoardAnalysis:
    """Detect the routing session and its single dispatch date."""
    if not orders:
        raise DcBoardError("No order lines to plan.")
    groups = {order.route_group for order in orders}
    if None in groups:
        raise DcBoardError("Every order line needs a routing session; re-upload the boards.")
    spec = profile.session_for_groups(set(groups))
    if spec is None:
        if {"MIX", "GRO"} <= groups:
            raise DcBoardError(
                f"{profile.label} routes Grocery separately from Fresh (Mix/Milk). "
                "Frozen can ride with either: plan Grocery or Grocery + Frozen in one "
                "run and Fresh or Fresh + Frozen in another."
            )
        options = "; ".join(f"{s.label} ({s.boards})" for s in profile.sessions)
        raise DcBoardError(
            f"These boards do not form one {profile.label} routing session. Supported: {options}."
        )

    dispatch_by_board: dict[str, set[date]] = {}
    undated: list[Order] = []
    for order in orders:
        encoded = _group_date(order.order_group or "", order.order_date)
        if encoded is None:
            undated.append(order)
            continue
        offset = spec.board_date_offsets.get(order.route_group, spec.delivery_day_offset)
        dispatch = encoded - timedelta(days=offset)
        dispatch_by_board.setdefault(board_label(order), set()).add(dispatch)
    dispatch_dates = {day for days in dispatch_by_board.values() for day in days}
    notes: list[str] = []
    if len(dispatch_dates) > 1:
        detail = "; ".join(
            f"{board} {', '.join(str(day) for day in sorted(days))}"
            for board, days in sorted(dispatch_by_board.items())
        )
        raise DcBoardError(
            f"The boards are for different dispatch dates ({detail}). Plan one dispatch at a time."
        )
    if dispatch_dates:
        dispatch_date = next(iter(dispatch_dates))
    else:
        # Undated boards (Milk) use the comment date, else the pull date.
        candidates = {
            _comment_date(order.comments, order.order_date) or order.order_date
            for order in undated
        }
        if len(candidates) > 1:
            raise DcBoardError(
                "The undated boards point to different dispatch dates: "
                + ", ".join(str(day) for day in sorted(candidates))
                + ". Plan one dispatch at a time."
            )
        dispatch_date = next(iter(candidates))
        notes.append(
            f"No board carries a dated order group; dispatch date {dispatch_date} "
            "comes from the board comments or filename."
        )
    if undated and dispatch_dates:
        labels = sorted({board_label(order) for order in undated})
        notes.append(
            f"{', '.join(labels)} board(s) carry no dated order group and ride with the "
            f"{spec.label} dispatch on {dispatch_date}."
        )
    delivery_date = dispatch_date + timedelta(days=spec.delivery_day_offset)
    planned = [
        order.model_copy(update={"required_delivery_date": delivery_date})
        for order in orders
    ]
    boards = sorted({board_label(order) for order in planned})
    return DcBoardAnalysis(
        orders=planned,
        session=spec,
        dispatch_date=dispatch_date,
        delivery_date=delivery_date,
        boards=boards,
        notes=notes,
    )
