"""SLC routing-day setup: commodity, delivery day, store schedule, route numbers.

Acme asked in fleet operating policy (Questions tab) for the Legacy Router way of working:
pick the commodity and the delivery day, route only the stores the Store
Delivery Days schedule has due that day (keeping a store anyway for a special
or rush order), and number routes day digit + commodity digit + sequence, so
4516 is a Wednesday Fresh route.

The source files are never edited. A line left out of a run stays in the
session with its reason, is counted in the input context and is repeated on
every result, so nothing is dropped silently.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Sequence

from .models import Order
from .parser.delivery_schedule_parser import DAY_KEYS, DeliverySchedule, normalize_store_code

COMMODITIES: tuple[str, ...] = ("fresh", "frozen", "grocery")
COMMODITY_LABELS = {"fresh": "Fresh", "frozen": "Frozen", "grocery": "Grocery"}
COMMODITY_DIGITS = {"fresh": "5", "frozen": "2", "grocery": "3"}
DAY_LABELS = {
    "sun": "Sunday", "mon": "Monday", "tue": "Tuesday", "wed": "Wednesday",
    "thu": "Thursday", "fri": "Friday", "sat": "Saturday",
}
DAY_DIGITS = {day: str(index + 1) for index, day in enumerate(DAY_KEYS)}
SCHEDULE_MODES: tuple[str, ...] = ("flag", "leave_out")

HELD_OTHER_COMMODITY = "other_commodity"
HELD_OTHER_DAY = "other_delivery_day"
HELD_NOT_DUE = "not_due"
# A Denver board line for a store the DC does not deliver.
HELD_STORE_CLOSED = "store_closed"
# A Denver GR50 cross-dock line at a store with no other Grocery freight on the run.
HELD_CROSSDOCK_ONLY = "crossdock_only"
# A Denver Friday/Saturday Mix2 Acme Express line held for Monday delivery.
HELD_EXPRESS_MONDAY = "express_monday"
HELD_REASON_LABELS = {
    HELD_OTHER_COMMODITY: "Other commodity",
    HELD_OTHER_DAY: "Other delivery day",
    HELD_NOT_DUE: "Not due this day",
    HELD_STORE_CLOSED: "Store closed or another DC's",
    HELD_CROSSDOCK_ONLY: "Cross-dock freight only",
    HELD_EXPRESS_MONDAY: "Acme Express held for Monday delivery",
}

_GROUP_PREFIXES = (
    ("FRE", "fresh"), ("FSH", "fresh"),
    ("FRO", "frozen"), ("FRZ", "frozen"),
    ("GRO", "grocery"), ("GRC", "grocery"),
)
_TEMPERATURE_COMMODITY = {
    "COOLER_34_38F": "fresh",
    "FREEZER_0F": "frozen",
    "AMBIENT": "grocery",
}
_DAY_ALIASES = {
    **{day: day for day in DAY_KEYS},
    **{label.casefold(): day for day, label in DAY_LABELS.items()},
}
_MAX_INCLUDE_STORES = 200
_LIST_LIMIT = 12
MAX_FIRST_ROUTE_NUMBER = 99


def day_key(value: date) -> str:
    return DAY_KEYS[(value.weekday() + 1) % 7]


def order_commodity(order) -> str | None:
    """Fresh, Frozen or Grocery for a board line.

    The order group names the board (FRE0605 is the Fresh board), and a Fresh
    board also carries ambient and freezer lines, so the prefix wins over the
    line temperature. Lines without a recognised group fall back to temperature.
    """
    group = str(getattr(order, "order_group", None) or "").strip().upper()
    if group.startswith("OVF"):
        # Overflow tagged with its commodity.
        group = re.sub(r"^OVF[\s_\-/.]*", "", group)
    for prefix, commodity in _GROUP_PREFIXES:
        if group.startswith(prefix):
            return commodity
    return _TEMPERATURE_COMMODITY.get(str(getattr(order, "temperature_group", "") or ""))


@dataclass(frozen=True)
class RunSetupRequest:
    """What the router chose for this run. None means take it from the board."""

    commodity: str | None = None
    delivery_day: str | None = None
    schedule_mode: str = "flag"
    include_stores: tuple[str, ...] = ()
    schedule: DeliverySchedule | None = None
    schedule_label: str | None = None
    # A second routing session for the same commodity and day continues where
    # the first left off; WMS cannot take one route number twice in a day.
    first_route_number: int = 1

    def to_session(self) -> dict:
        return {
            "commodity": self.commodity,
            "delivery_day": self.delivery_day,
            "schedule_mode": self.schedule_mode,
            "include_stores": list(self.include_stores),
            "schedule": self.schedule.to_dict() if self.schedule else None,
            "schedule_label": self.schedule_label,
            "first_route_number": self.first_route_number,
        }

    @classmethod
    def from_session(cls, data: dict | None) -> "RunSetupRequest":
        data = data or {}
        schedule = data.get("schedule")
        return cls(
            commodity=data.get("commodity"),
            delivery_day=data.get("delivery_day"),
            schedule_mode=data.get("schedule_mode") or "flag",
            include_stores=tuple(data.get("include_stores") or ()),
            schedule=DeliverySchedule.from_dict(schedule) if schedule else None,
            schedule_label=data.get("schedule_label"),
            first_route_number=int(data.get("first_route_number") or 1),
        )


def parse_run_setup_fields(
    *,
    commodity: str | None = None,
    delivery_day: str | None = None,
    schedule_mode: str | None = None,
    include_stores: str | None = None,
    first_route_number: str | int | None = None,
) -> RunSetupRequest:
    """Validate the optional /api/parse run-setup fields. Raises ValueError."""
    commodity_text = str(commodity or "").strip().casefold()
    if commodity_text in ("", "auto"):
        chosen_commodity = None
    elif commodity_text in COMMODITIES:
        chosen_commodity = commodity_text
    else:
        raise ValueError("run_commodity must be auto, fresh, frozen or grocery")
    day_text = str(delivery_day or "").strip().casefold()
    if day_text in ("", "auto"):
        chosen_day = None
    elif day_text in _DAY_ALIASES:
        chosen_day = _DAY_ALIASES[day_text]
    else:
        raise ValueError("delivery_day must be auto or a day of the week (sun to sat)")
    mode = str(schedule_mode or "flag").strip().casefold()
    if mode not in SCHEDULE_MODES:
        raise ValueError("schedule_mode must be flag or leave_out")
    codes: list[str] = []
    for token in re.split(r"[\s,;]+", str(include_stores or "")):
        code = normalize_store_code(token)
        if code and code not in codes:
            codes.append(code)
    if len(codes) > _MAX_INCLUDE_STORES:
        raise ValueError(f"List at most {_MAX_INCLUDE_STORES} stores to keep")
    first_text = str(first_route_number if first_route_number is not None else "").strip()
    if first_text == "":
        first = 1
    elif first_text.isdigit() and 1 <= int(first_text) <= MAX_FIRST_ROUTE_NUMBER:
        first = int(first_text)
    else:
        raise ValueError(
            f"first_route_number must be a whole number from 1 to {MAX_FIRST_ROUTE_NUMBER}"
        )
    return RunSetupRequest(
        commodity=chosen_commodity,
        delivery_day=chosen_day,
        schedule_mode=mode,
        include_stores=tuple(codes),
        first_route_number=first,
    )


@dataclass
class RunSetupOutcome:
    kept: list[Order]
    held: list[tuple[Order, str]]
    context: dict
    notes: list[str] = field(default_factory=list)


def _code_sort(code: str):
    text = str(code)
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


def _codes_text(codes: Iterable[str]) -> str:
    ordered = sorted(set(codes), key=_code_sort)
    text = ", ".join(ordered[:_LIST_LIMIT])
    return text + (f" (+{len(ordered) - _LIST_LIMIT} more)" if len(ordered) > _LIST_LIMIT else "")


def _lines(count: int) -> str:
    return f"{count:,} line{'s' if count != 1 else ''}"


def _stores(count: int) -> str:
    return f"{count:,} store{'s' if count != 1 else ''}"


def _day_list(days: Iterable[str]) -> str:
    listed = [day.title() for day in DAY_KEYS if day in set(days)]
    return ", ".join(listed) if listed else "no days"


def _totals(orders: Iterable[Order]) -> dict:
    lines = 0
    cube = 0.0
    weight = 0.0
    stores: set[str] = set()
    for order in orders:
        lines += 1
        cube += float(order.cube)
        weight += float(order.weight_lbs)
        stores.add(str(order.location_code))
    return {
        "lines": lines,
        "cube": round(cube, 1),
        "weight_lbs": round(weight, 1),
        "store_count": len(stores),
        "stores": sorted(stores, key=_code_sort),
    }


def held_summary(held: Sequence[tuple[Order, str]]) -> dict:
    by_reason: dict[str, list[Order]] = {}
    for order, reason in held:
        by_reason.setdefault(reason, []).append(order)
    total = _totals(order for order, _ in held)
    return {
        "lines": total["lines"],
        "cube": total["cube"],
        "weight_lbs": total["weight_lbs"],
        "store_count": total["store_count"],
        "by_reason": {
            reason: {"label": HELD_REASON_LABELS.get(reason, reason), **_totals(orders)}
            for reason, orders in by_reason.items()
        },
    }


def _commodity_mix_text(orders: Iterable[Order]) -> str:
    counts = Counter(order_commodity(order) or "unknown" for order in orders)
    return ", ".join(
        f"{COMMODITY_LABELS.get(commodity, 'Unknown')} {_lines(count)}"
        for commodity, count in sorted(counts.items(), key=lambda item: -item[1])
    )


def _dates_text(orders: Iterable[Order]) -> str:
    dates = sorted({order.required_delivery_date for order in orders})
    return ", ".join(f"{DAY_LABELS[day_key(value)][:3]} {value.isoformat()}" for value in dates)


def apply_run_setup(
    orders: Sequence[Order],
    request: RunSetupRequest,
    *,
    pinned_day: str | None = None,
    pinned_day_source: str | None = None,
    rush_order_ids: Iterable[str] = (),
    raise_when_empty: bool = True,
) -> RunSetupOutcome:
    """Split board lines into this run and lines held out, with the reasons.

    ``pinned_day`` keeps an appended board on the day the run already resolved.
    Lines in ``rush_order_ids`` were added after the run; the schedule flags
    them but never leaves them out.
    """
    rush = set(rush_order_ids)
    notes: list[str] = []
    held: list[tuple[Order, str]] = []
    kept = list(orders)

    if request.schedule_mode == "leave_out" and request.schedule is None:
        raise ValueError(
            "Leaving out stores that are not due needs the Store Delivery Days workbook."
        )
    if (
        request.schedule_mode == "leave_out"
        and request.schedule is not None
        and request.commodity
        and request.commodity not in request.schedule.days
    ):
        label = COMMODITY_LABELS[request.commodity]
        raise ValueError(
            f"The store delivery schedule has no {label} sheet, so it cannot leave out "
            f"{label} stores. Upload a schedule with a {label} sheet or keep the "
            "stores that are not due and flag them."
        )

    if request.commodity:
        label = COMMODITY_LABELS[request.commodity]
        matching = [o for o in kept if order_commodity(o) in (request.commodity, None)]
        other = [o for o in kept if order_commodity(o) not in (request.commodity, None)]
        if not matching and raise_when_empty:
            raise ValueError(
                f"This board has no {label} lines. It carries {_commodity_mix_text(kept)}. "
                "Choose one of those commodities or take the commodity from the board."
            )
        if other:
            held.extend((order, HELD_OTHER_COMMODITY) for order in other)
            totals = _totals(other)
            notes.append(
                f"Routing {label} only: held out {_lines(totals['lines'])} of other commodities "
                f"({totals['cube']:,.0f} cube) at {_stores(totals['store_count'])} "
                f"({_commodity_mix_text(other)})."
            )
        kept = matching

    day = request.delivery_day or pinned_day
    if request.delivery_day:
        day_source = "selected"
    elif pinned_day:
        day_source = pinned_day_source or "board"
    else:
        day_source = "none"
    if day:
        matching = [o for o in kept if day_key(o.required_delivery_date) == day]
        other = [o for o in kept if day_key(o.required_delivery_date) != day]
        if not matching and raise_when_empty:
            what = f"{COMMODITY_LABELS[request.commodity]} lines" if request.commodity else "lines"
            raise ValueError(
                f"No {what} on this board are for {DAY_LABELS[day]} delivery; they are for "
                f"{_dates_text(kept)}. Pick the delivery day, the day the stores receive "
                "the freight, not the dispatch day."
            )
        if other:
            held.extend((order, HELD_OTHER_DAY) for order in other)
            totals = _totals(other)
            notes.append(
                f"Routing {DAY_LABELS[day]} deliveries only: held out {_lines(totals['lines'])} "
                f"({totals['cube']:,.0f} cube) at {_stores(totals['store_count'])} dated "
                f"{_dates_text(other)}."
            )
        kept = matching
    else:
        dates = sorted({order.required_delivery_date for order in kept})
        if len(dates) == 1:
            day = day_key(dates[0])
            day_source = "board"
        elif len(dates) > 1:
            day_source = "mixed"
            notes.append(
                f"The board has lines for more than one delivery day ({_dates_text(kept)}). "
                "Pick the delivery day to route one day, check the store delivery "
                "schedule and number the routes."
            )

    kept_commodities = {order_commodity(order) for order in kept} - {None}
    route_commodity = request.commodity or (
        next(iter(kept_commodities)) if len(kept_commodities) == 1 else None
    )

    schedule_context = None
    if request.schedule is not None:
        schedule = request.schedule
        schedule_context = {
            "label": request.schedule_label or "Store Delivery Days",
            "mode": request.schedule_mode,
            "commodities": list(schedule.commodities),
            "store_count": schedule.store_count,
            "applied": False,
            "not_due_stores": [],
            "kept_by_request": [],
            "not_listed_stores": [],
            "missing_sheets": [],
        }
        if day is None:
            notes.append(
                "The store delivery schedule was not applied because the delivery day "
                "is not clear. Pick the delivery day."
            )
        else:
            schedule_context["applied"] = True
            include = set(request.include_stores)
            not_due: dict[str, dict] = {}
            kept_by_request: set[str] = set()
            added_after: set[str] = set()
            not_listed: set[str] = set()
            missing_sheets: set[str] = set()
            next_kept: list[Order] = []
            for order in kept:
                commodity = order_commodity(order)
                code = normalize_store_code(order.location_code) or str(order.location_code)
                if commodity is None:
                    next_kept.append(order)
                    continue
                if commodity not in schedule.days:
                    missing_sheets.add(commodity)
                    next_kept.append(order)
                    continue
                status = schedule.scheduled(commodity, code, day)
                if status is None:
                    not_listed.add(str(order.location_code))
                    next_kept.append(order)
                    continue
                if status:
                    next_kept.append(order)
                    continue
                entry = not_due.setdefault(str(order.location_code), {
                    "location_code": str(order.location_code),
                    "name": schedule.store_names.get(code) or getattr(order, "destination_name", None),
                    "lines": 0,
                    "cube": 0.0,
                    "weight_lbs": 0.0,
                    "due_days": {},
                    "disposition": "flagged",
                })
                entry["lines"] += 1
                entry["cube"] = round(entry["cube"] + float(order.cube), 1)
                entry["weight_lbs"] = round(entry["weight_lbs"] + float(order.weight_lbs), 1)
                entry["due_days"][commodity] = list(schedule.days_for(commodity, code))
                if code in include:
                    kept_by_request.add(str(order.location_code))
                    entry["disposition"] = "kept_by_request"
                    next_kept.append(order)
                elif order.order_id in rush:
                    added_after.add(str(order.location_code))
                    if entry["disposition"] == "flagged":
                        entry["disposition"] = "added_after_run"
                    next_kept.append(order)
                elif request.schedule_mode == "leave_out":
                    entry["disposition"] = "left_out"
                    held.append((order, HELD_NOT_DUE))
                else:
                    next_kept.append(order)
            kept = next_kept
            schedule_context["not_due_stores"] = [
                not_due[code] for code in sorted(not_due, key=_code_sort)
            ]
            schedule_context["kept_by_request"] = sorted(kept_by_request, key=_code_sort)
            schedule_context["not_listed_stores"] = sorted(not_listed, key=_code_sort)
            schedule_context["missing_sheets"] = sorted(missing_sheets)
            notes.extend(_schedule_notes(
                not_due, day, route_commodity, request, kept_by_request, added_after,
                not_listed, missing_sheets, {str(o.location_code) for o in orders},
            ))

    context = {
        "commodity": request.commodity,
        "commodity_source": "selected" if request.commodity else "board",
        "route_commodity": route_commodity,
        "route_commodity_label": COMMODITY_LABELS.get(route_commodity or "", None),
        "delivery_day": day,
        "delivery_day_label": DAY_LABELS.get(day or "", None),
        "delivery_day_source": day_source,
        "delivery_dates": sorted({str(order.required_delivery_date) for order in kept}),
        "route_number_prefix": (
            DAY_DIGITS[day] + COMMODITY_DIGITS[route_commodity]
            if day and route_commodity else (DAY_DIGITS[day] if day else None)
        ),
        "first_route_number": request.first_route_number,
        "schedule": schedule_context,
        "include_stores": list(request.include_stores),
        "input_lines": len(orders),
        "kept_lines": len(kept),
        "held": held_summary(held),
        "notes": list(notes),
    }
    return RunSetupOutcome(kept=kept, held=held, context=context, notes=notes)


def _schedule_notes(
    not_due: dict[str, dict],
    day: str,
    route_commodity: str | None,
    request: RunSetupRequest,
    kept_by_request: set[str],
    added_after: set[str],
    not_listed: set[str],
    missing_sheets: set[str],
    board_codes: set[str],
) -> list[str]:
    notes: list[str] = []
    day_label = DAY_LABELS[day]
    commodity_label = COMMODITY_LABELS.get(route_commodity or "", "")
    what = f"{commodity_label} " if commodity_label else ""

    def describe(code: str) -> str:
        entry = not_due[code]
        due = entry["due_days"]
        if len(due) == 1:
            return f"{code} ({_day_list(next(iter(due.values())))})"
        parts = "; ".join(
            f"{COMMODITY_LABELS[commodity]} {_day_list(days)}" for commodity, days in sorted(due.items())
        )
        return f"{code} ({parts})"

    left_out = [code for code, entry in not_due.items() if entry["disposition"] == "left_out"]
    flagged = [code for code, entry in not_due.items() if entry["disposition"] == "flagged"]
    next_day = DAY_KEYS[(DAY_KEYS.index(day) + 1) % 7]

    def next_day_text(codes: list[str]) -> str:
        # Far stores often sit on the board the day before their schedule day
        #; say how many so the router can judge before leaving out.
        due_next = [
            code for code in codes
            if all(next_day in days for days in not_due[code]["due_days"].values())
        ]
        if not due_next:
            return ""
        which = "it is" if len(codes) == 1 else f"{len(due_next)} of them are"
        return f" On the schedule, {which} due {DAY_LABELS[next_day]}, the next day."

    if left_out:
        totals_lines = sum(not_due[code]["lines"] for code in left_out)
        totals_cube = sum(not_due[code]["cube"] for code in left_out)
        ordered = sorted(left_out, key=_code_sort)
        listed = ", ".join(describe(code) for code in ordered[:_LIST_LIMIT])
        more = f" (+{len(ordered) - _LIST_LIMIT} more)" if len(ordered) > _LIST_LIMIT else ""
        notes.append(
            f"Store delivery schedule: left out {_stores(len(left_out))} not due {what}on "
            f"{day_label} ({_lines(totals_lines)}, {totals_cube:,.0f} cube): {listed}{more}."
            f"{next_day_text(ordered)} To route one anyway for a special or rush order, "
            "add it under Keep these stores anyway."
        )
    if flagged:
        totals_lines = sum(not_due[code]["lines"] for code in flagged)
        totals_cube = sum(not_due[code]["cube"] for code in flagged)
        ordered = sorted(flagged, key=_code_sort)
        listed = ", ".join(describe(code) for code in ordered[:_LIST_LIMIT])
        more = f" (+{len(ordered) - _LIST_LIMIT} more)" if len(ordered) > _LIST_LIMIT else ""
        notes.append(
            f"Store delivery schedule: {_stores(len(flagged))} on this board "
            f"{'is' if len(flagged) == 1 else 'are'} not due {what}on {day_label} and "
            f"{'is' if len(flagged) == 1 else 'are'} still routed ({_lines(totals_lines)}, "
            f"{totals_cube:,.0f} cube): {listed}{more}.{next_day_text(ordered)} Tick "
            "Leave out stores that are not due to take them off this run."
        )
    if kept_by_request:
        notes.append(
            f"Kept by request although not due on {day_label}: {_codes_text(kept_by_request)}."
        )
    if added_after:
        notes.append(
            f"Added after the run and not due on {day_label}, routed as rush orders: "
            f"{_codes_text(added_after)}."
        )
    missing_request = set(request.include_stores) - {
        normalize_store_code(code) or code for code in board_codes
    }
    if missing_request:
        notes.append(
            f"Keep these stores anyway lists {_codes_text(missing_request)}, "
            "which are not on this board."
        )
    if not_listed:
        notes.append(
            "Not on the store delivery schedule, routed as usual: "
            f"{_codes_text(not_listed)}."
        )
    for commodity in sorted(missing_sheets):
        label = COMMODITY_LABELS[commodity]
        notes.append(
            f"The store delivery schedule has no {label} sheet, so {label} lines were "
            "not checked against it."
        )
    return notes


def _session_commodity(routes, orders_by_id: dict[str, Order]) -> str | None:
    """The commodity with the most cube across the whole run."""
    cube: Counter = Counter()
    for route in routes:
        for stop in route.stops:
            for order_id in stop.order_ids:
                order = orders_by_id.get(order_id)
                commodity = order_commodity(order) if order is not None else None
                if commodity:
                    cube[commodity] += float(order.cube)
    if not cube:
        for route in routes:
            commodity = _TEMPERATURE_COMMODITY.get(str(route.temperature_group or ""))
            if commodity:
                cube[commodity] += float(route.total_cube)
    if not cube:
        return None
    best = max(cube.values())
    return next(c for c in COMMODITIES if cube.get(c) == best)


def assign_route_numbers(routes, run_setup: dict | None, orders: Iterable[Order] = ()) -> list[str]:
    """Number routes Legacy Router style and return a note explaining the numbers.

    Operating policy: the second digit is the commodity chosen
    in Run setup, and each routing session runs one sequence from 01, or from
    where an earlier session for the same commodity and day left off, because
    WMS cannot take the same route number twice in a day.
    """
    if not run_setup:
        return []
    day = run_setup.get("delivery_day")
    commodity = run_setup.get("route_commodity")
    inferred = commodity not in COMMODITY_DIGITS
    if inferred and day in DAY_DIGITS:
        commodity = _session_commodity(routes, {order.order_id: order for order in orders})
    if day not in DAY_DIGITS or commodity not in COMMODITY_DIGITS or not routes:
        for route in routes:
            route.route_number = None
            route.pup_route_number = None
            for load in getattr(route, "trailer_loads", None) or []:
                load.route_number = None
        return []
    # Imported here: the solver package imports this module.
    from .solver.trailer_loading import is_double_set

    first = int(run_setup.get("first_route_number") or 1)
    prefix = DAY_DIGITS[day] + COMMODITY_DIGITS[commodity]
    # Operating policy: a set of doubles takes two numbers, the
    # lead trailer's and the pup's, because WMS takes each trailer's stores and
    # orders; it is still one route with one fixed charge.
    sequence = first
    sets = 0
    for route in routes:
        route.route_number = f"{prefix}{sequence:02d}"
        sequence += 1
        if is_double_set(getattr(route, "trailer_config", "") or ""):
            route.pup_route_number = f"{prefix}{sequence:02d}"
            sequence += 1
            sets += 1
        else:
            route.pup_route_number = None
        for load in getattr(route, "trailer_loads", None) or []:
            load.route_number = route.pup_route_number if load.position == "pup" else route.route_number
    last = sequence - 1
    label = COMMODITY_LABELS[commodity]
    note = (
        f"Route numbers: first digit {DAY_DIGITS[day]} = {DAY_LABELS[day]} delivery, "
        f"second digit {COMMODITY_DIGITS[commodity]} = {label}, then "
        f"{first:02d} to {last:02d} in route order"
        + (", continuing an earlier routing session" if first > 1 else "")
        + ". A set of doubles takes two numbers, the lead trailer's and the pup's"
        + (f" ({sets} set{'s' if sets != 1 else ''} here)" if sets else "")
        + ". A relay adds R for the Butte exchange or Boise relay-delivery leg and "
        "R1 for the Butte delivery leg."
    )
    if inferred:
        note += (
            f" The board carries more than one commodity, so every route takes the "
            f"{label} digit, the commodity with the most cube. Choose the commodity "
            "in Run setup to set it."
        )
    if last > 99:
        note += f" Numbers past {prefix}99 run to three digits; check WMS accepts them."
    return [note]


def default_run_setup_context(orders: Sequence[Order]) -> dict:
    """Context for a board routed without choices: numbers only, nothing held."""
    return apply_run_setup(orders, RunSetupRequest(), raise_when_empty=False).context
