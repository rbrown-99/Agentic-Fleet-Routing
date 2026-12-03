"""Highline stores run in three days.

Acme: "The highline stores are the exception to delivering all stores
prior to layover. The first day of the driver's shift is spent driving as far as
they can within the allowable hours. They will have to layover before their first
delivery on the highline. When they finish their layover, they will proceed to
all of their deliveries on the second day, and drive back as far as they can
towards SLC. They will layover a second time after all of their deliveries are
complete. Then on the third day they return to SLC." The Highline stores are 15,
28, 39, 832, 2013, 3433 and 4023.

Acme 2026-10-15 answered what was left: on a load that mixes a
Highline store with a non-Highline store the driver delivers the non-Highline
store before the first layover ("layover is allowed only after the final
delivery"); drivers on Highline loads use sleeper trucks, so there is no hotel
cost, and the meal allowance still applies; and the first layover is as far as
11 hours of driving take them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache

from ..models import ConstraintBundle, Route
from .butte_corridors import _asset_path
from .hos import HOS_SLACK_MINUTES, solo_hos_limits

HIGHLINE_ASSET = "store_groups/slc-highline-2026-10-14.json"
# Used only when the packaged policy cannot be read.
DEFAULT_REST_HOURS = 10.0
DEFAULT_MAX_LAYOVERS = 2


@dataclass(frozen=True)
class HighlinePolicy:
    policy_version: str
    stores: frozenset[str]
    rest_hours: float
    max_layovers: int
    # Highline drivers run sleeper trucks: a layover has no hotel.
    sleeper_trucks: bool = False


def parse_highline_policy(raw: dict) -> HighlinePolicy:
    codes = [str(code).strip() for code in raw.get("stores") or []]
    if not codes or len(codes) != len(set(codes)):
        raise ValueError("Highline policy needs a list of distinct store codes")
    rest = float(raw.get("rest_hours") or 0)
    layovers = raw.get("max_layovers")
    if not 0 < rest <= 24 or not isinstance(layovers, int) or isinstance(layovers, bool) or not 1 <= layovers <= 3:
        raise ValueError("Highline policy needs a rest of up to 24 hours and one to three layovers")
    sleeper = raw.get("sleeper_trucks", False)
    if not isinstance(sleeper, bool):
        raise ValueError("Highline policy sleeper_trucks must be true or false")
    return HighlinePolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        stores=frozenset(codes),
        rest_hours=rest,
        max_layovers=layovers,
        sleeper_trucks=sleeper,
    )


@lru_cache(maxsize=1)
def highline_policy() -> HighlinePolicy | None:
    path = _asset_path(HIGHLINE_ASSET)
    if path is None:
        return None
    return parse_highline_policy(json.loads(path.read_text(encoding="utf-8")))


def apply_highline(bundle) -> dict:
    """Record the Highline stores on the session's constraints. Idempotent."""
    policy = highline_policy()
    summary = {"stores": 0}
    if policy is None:
        return summary
    bundle.highline_stores = sorted(policy.stores)
    bundle.highline_version = policy.policy_version
    bundle.highline_sleeper_trucks = policy.sleeper_trucks
    summary["stores"] = len(policy.stores)
    return summary


def highline_codes(bundle) -> frozenset[str]:
    """The session's Highline stores; empty for a session made before the answer."""
    return frozenset(getattr(bundle, "highline_stores", None) or ())


@dataclass(frozen=True)
class HighlineLayover:
    number: int
    delivered: int  # deliveries finished before it
    after_stop: str | None  # the last of them; None before the first delivery
    before_stop: str | None  # the next stop to deliver; None after the last delivery
    work_minutes: float  # minutes into the trip on the stop-time clock, which leaves layovers out
    # True when the first Highline store was within reach on day one and the driver
    # stops short of it, so every Highline delivery falls on day two.
    stopped_short: bool = False


@dataclass(frozen=True)
class HighlineDay:
    number: int
    deliveries: tuple[str, ...]
    drive_minutes: float
    duty_minutes: float
    home_minutes: float  # driving after the last delivery


@dataclass(frozen=True)
class HighlinePattern:
    route_id: str
    highline_stops: tuple[str, ...]
    other_stops: tuple[str, ...]
    layovers: tuple[HighlineLayover, ...]
    days: tuple[HighlineDay, ...]
    rest_hours: float
    # Non-Highline stops planned after the first Highline store. Acme
    # delivers them before the first layover.
    others_after_first: tuple[str, ...] = ()


@dataclass(frozen=True)
class HighlineCheck:
    pattern: HighlinePattern | None
    reason: str | None = None  # why a route that needs the pattern does not fit it


def _pack(
    route: Route,
    drive_limit: float,
    window_limit: float,
    max_layovers: int,
    stop_short_before: int | None = None,
) -> tuple[list[HighlineLayover], list[HighlineDay], bool]:
    """Walk the route on its own clock and rest wherever a limit runs out.

    The driver drives as far as the limits allow, so a drive leg is split at the
    point they are spent. The last value is False once the route needs more than
    ``max_layovers`` of them. ``stop_short_before`` is the index of the first
    Highline store: when no layover has fallen yet, the driver stops short of it
    and rests there even though the hours would let the store be delivered.
    """
    stops = route.stops
    start = getattr(route, "departure_minutes", None) or 0.0
    # The solver counts a stop's own service before its "arrival", so on its
    # routes the first drive reads one service period long and the run home one
    # short (the gaps between stops are the drive either way).
    shift = 0.0
    if stops and getattr(route, "stop_times_include_service", False):
        shift = max(0.0, stops[0].departure_minutes_from_start - stops[0].arrival_minutes_from_start)
    home = len(stops)
    # (is a drive, minutes, index of the stop it leads to or serves; ``home`` is the run back)
    legs: list[tuple[bool, float, int]] = []
    clock = start
    for index, stop in enumerate(stops):
        leg_drive = stop.arrival_minutes_from_start - clock - (shift if index == 0 else 0.0)
        legs.append((True, max(0.0, leg_drive), index))
        service = stop.departure_minutes_from_start - stop.arrival_minutes_from_start
        legs.append((False, max(0.0, service), index))
        clock = max(clock, stop.departure_minutes_from_start)
    legs.append((True, max(0.0, route.total_minutes - (clock - start) + shift), home))

    layovers: list[HighlineLayover] = []
    days: list[HighlineDay] = []
    delivered: list[str] = []
    today: list[str] = []
    drive = duty = back = work = 0.0

    def rest(stopped_short: bool = False) -> bool:
        nonlocal drive, duty, back, today
        layovers.append(HighlineLayover(
            number=len(layovers) + 1,
            delivered=len(delivered),
            after_stop=delivered[-1] if delivered else None,
            before_stop=stops[len(delivered)].location_code if len(delivered) < home else None,
            work_minutes=work,
            stopped_short=stopped_short,
        ))
        days.append(HighlineDay(len(days) + 1, tuple(today), drive, duty, back))
        drive = duty = back = 0.0
        today = []
        return len(layovers) <= max_layovers

    for is_drive, minutes, index in legs:
        if not is_drive:
            if stop_short_before == index and not layovers and not rest(stopped_short=True):
                return layovers, days, False
            if duty and duty + minutes > window_limit + HOS_SLACK_MINUTES and not rest():
                return layovers, days, False
            duty += minutes
            work += minutes
            delivered.append(stops[index].location_code)
            today.append(stops[index].location_code)
            continue
        while minutes > min(drive_limit - drive, window_limit - duty) + HOS_SLACK_MINUTES:
            ride = max(0.0, min(drive_limit - drive, window_limit - duty))
            drive += ride
            duty += ride
            work += ride
            minutes -= ride
            if index == home:
                back += ride
            if not rest():
                return layovers, days, False
        drive += minutes
        duty += minutes
        work += minutes
        if index == home:
            back += minutes
    days.append(HighlineDay(len(days) + 1, tuple(today), drive, duty, back))
    return layovers, days, True


def check_highline_route(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> HighlineCheck | None:
    """Whether ``route`` runs the Highline pattern Acme described.

    The route's stops sit on one clock with no layover in it. Packed onto solo
    hours (driving limit, on-duty window, a rest between shifts), the driver
    drives as far as the limits allow and lays over where they run out. The
    route fits the pattern when it delivers a Highline store and

    * one layover falls before the first Highline delivery, the exception to
      delivering every store before the layover: before any delivery, or
      directly before the first Highline delivery once the stores ahead of it
      are delivered (a layover between two of those stores does not fit);
    * the only other layover falls after the last delivery of all, as on any
      route, so every delivery sits in one duty period between the two.

    A layover in the middle of the deliveries, a second one before the first
    Highline delivery, or more layovers than the policy allows does not fit. When
    the first Highline store is within reach of day one the driver stops short of
    it, so that every Highline delivery falls on day two as Acme described.

    Returns None when the pattern is not in play: no Highline store, or no
    layover is needed before the last delivery (the route fits one shift, or
    only the run home needs a layover, which the ordinary rule covers).
    """
    codes = highline_codes(bundle)
    stops = route.stops
    first = next((i for i, stop in enumerate(stops) if stop.location_code in codes), None)
    if first is None:
        return None
    policy = highline_policy()
    rest_hours = policy.rest_hours if policy is not None else DEFAULT_REST_HOURS
    allowed = policy.max_layovers if policy is not None else DEFAULT_MAX_LAYOVERS
    drive_limit, duty_limit = solo_hos_limits(bundle, driving_limit_hours)
    last = len(stops)

    def layout(items: list[HighlineLayover]):
        return (
            [item for item in items if item.delivered in (0, first)],
            [item for item in items if 0 < item.delivered < first],
            [item for item in items if first < item.delivered < last],
            [item for item in items if item.delivered == last],
        )

    layovers, days, complete = _pack(route, drive_limit * 60.0, duty_limit * 60.0, allowed)
    before, ahead, middle, after = layout(layovers)
    if (middle or ahead) and not before:
        # The first Highline store is within reach of day one, so the driver would
        # deliver it that evening and rest in the middle of the deliveries. The
        # pattern has every Highline delivery on day two: stop short of the store.
        short, short_days, short_complete = _pack(
            route, drive_limit * 60.0, duty_limit * 60.0, allowed, stop_short_before=first,
        )
        short_layout = layout(short)
        if short_complete and short_layout[0] and not short_layout[1] and not short_layout[2]:
            layovers, days, complete = short, short_days, short_complete
            before, ahead, middle, after = short_layout
    if not before and not ahead and not middle:
        return None
    if middle or ahead:
        split = min(ahead + middle, key=lambda item: item.number)
        where = f"between the deliveries at {split.after_stop} and {split.before_stop}"
        if split.delivered < first:
            return HighlineCheck(None, (
                f"a layover would fall {where}, ahead of the first Highline delivery; the "
                "pattern lays over before any delivery or directly before the first "
                "Highline delivery"
            ))
        return HighlineCheck(None, (
            f"a layover would fall {where}; the pattern needs every delivery from the "
            "first Highline store to the last inside one duty period"
        ))
    if not complete:
        return HighlineCheck(None, f"it needs more than {allowed} layovers")
    if len(before) > 1 or len(after) > 1:
        return HighlineCheck(None, (
            f"it needs {len(before)} layovers before the first Highline delivery and "
            f"{len(after)} after the last; the pattern has one of each"
        ))
    return HighlineCheck(HighlinePattern(
        route_id=route.route_id,
        highline_stops=tuple(stop.location_code for stop in stops if stop.location_code in codes),
        other_stops=tuple(stop.location_code for stop in stops if stop.location_code not in codes),
        layovers=tuple(layovers),
        days=tuple(days),
        rest_hours=rest_hours,
        others_after_first=tuple(
            stop.location_code for stop in stops[first + 1:] if stop.location_code not in codes
        ),
    ))


def highline_pattern(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> HighlinePattern | None:
    """The three-day schedule when ``route`` runs the Highline pattern, else None."""
    check = check_highline_route(route, bundle, driving_limit_hours)
    return check.pattern if check is not None else None


def _list_text(codes) -> str:
    codes = list(codes)
    return codes[0] if len(codes) == 1 else ", ".join(codes[:-1]) + " and " + codes[-1]


def _layover_place(layover: HighlineLayover, pattern: HighlinePattern) -> str:
    if layover.before_stop is None:
        return f"after the last delivery at {layover.after_stop}"
    first = pattern.highline_stops[0]
    if layover.before_stop == first:
        return f"before the first Highline delivery at {first}"
    return f"before {layover.before_stop}, ahead of the first Highline delivery at {first}"


def describe_highline_pattern(pattern: HighlinePattern, depot: str = "SLC") -> str:
    """The day-by-day schedule in plain sentences."""
    sentences = []
    for day in pattern.days:
        layover = pattern.layovers[day.number - 1] if day.number <= len(pattern.layovers) else None
        steps = [f"leave {depot}"] if day.number == 1 else []
        if day.deliveries:
            steps.append(f"deliver {_list_text(day.deliveries)}")
        if layover is None:
            steps.append(f"drive home to {depot}")
        else:
            if layover.before_stop is not None:
                steps.append(
                    "drive to the first Highline store and stop short of it"
                    if layover.stopped_short else "drive as far as the hours allow"
                )
            elif day.home_minutes > 0:
                steps.append(f"drive back toward {depot} as far as the hours allow")
            steps.append(f"then lay over {_layover_place(layover, pattern)}")
        sentences.append(
            f"Day {day.number}: {', '.join(steps)} "
            f"({day.drive_minutes / 60.0:.1f} h driving, {day.duty_minutes / 60.0:.1f} h on duty)."
        )
    return " ".join(sentences)
