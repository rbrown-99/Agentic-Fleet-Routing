"""Hours-of-service calculations shared by validation and relay planning."""
from __future__ import annotations

from ..models import ConstraintBundle, Route, RouteStop
from .store_layovers import layover_stores_on_route


DEFAULT_DRIVING_LIMIT_HOURS = 11.0
DEFAULT_ON_DUTY_WINDOW_HOURS = 14.0
# A limit counts as exceeded one minute past it, so rounding never flags a route.
HOS_SLACK_MINUTES = 1.0


def route_service_minutes(route: Route) -> float:
    return sum(
        max(0.0, stop.departure_minutes_from_start - stop.arrival_minutes_from_start)
        for stop in route.stops
    )


def route_drive_minutes(route: Route) -> float:
    """Driving proxy: route travel+service elapsed less recorded service."""
    return max(0.0, route.total_minutes - route_service_minutes(route))


def stamp_lead_minutes(route: Route, stop: RouteStop) -> float:
    """Minutes the solver's stamps for ``stop`` run ahead of the real clock.

    The solver counts a stop's own service before its "arrival", so on its routes
    the arrival stamp is when the delivery is done and the departure stamp counts
    that service a second time. A route that has been re-stamped on the real
    clock (a priority store moved up, a planner's edit) carries no such lead.
    """
    if not getattr(route, "stop_times_include_service", False):
        return 0.0
    return max(0.0, stop.departure_minutes_from_start - stop.arrival_minutes_from_start)


def solo_hos_limits(
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> tuple[float, float]:
    rules = bundle.jurisdiction_rules.federal_hos if bundle.jurisdiction_rules else None
    default_drive = (
        rules.property_driver_driving_limit_hours
        if rules is not None
        else DEFAULT_DRIVING_LIMIT_HOURS
    )
    drive = (
        driving_limit_hours
        if driving_limit_hours is not None
        else bundle.cost("max_driver_hours", default_drive)
    )
    duty = (
        rules.property_driver_on_duty_window_hours
        if rules is not None
        else DEFAULT_ON_DUTY_WINDOW_HOURS
    )
    return float(drive), float(duty)


def route_hos_status(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> dict[str, float | bool]:
    drive_limit, duty_limit = solo_hos_limits(bundle, driving_limit_hours)
    drive_minutes = route_drive_minutes(route)
    service_minutes = route_service_minutes(route)
    duty_minutes = route.total_minutes
    return {
        "drive_minutes": drive_minutes,
        "service_minutes": service_minutes,
        "duty_minutes": duty_minutes,
        "drive_limit_hours": drive_limit,
        "duty_limit_hours": duty_limit,
        "drive_exceeded": drive_minutes > drive_limit * 60.0 + HOS_SLACK_MINUTES,
        "duty_exceeded": duty_minutes > duty_limit * 60.0 + HOS_SLACK_MINUTES,
    }


def _runs_highline_pattern(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None,
) -> bool:
    """True for a Highline route Acme runs over three days."""
    if not getattr(bundle, "highline_stores", None):
        return False
    from .highline import highline_pattern  # highline builds on this module

    return highline_pattern(route, bundle, driving_limit_hours) is not None


def route_exceeds_solo_hos(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> bool:
    """One driver cannot run the whole tour on one shift.

    A route that runs the Highline three-day pattern is the exception: its
    layovers are planned, so it does not exceed solo hours.
    """
    status = route_hos_status(route, bundle, driving_limit_hours)
    if not (status["drive_exceeded"] or status["duty_exceeded"]):
        return False
    return not _runs_highline_pattern(route, bundle, driving_limit_hours)


def route_hos_excess_minutes(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> float:
    status = route_hos_status(route, bundle, driving_limit_hours)
    excess = max(
        float(status["drive_minutes"]) - float(status["drive_limit_hours"]) * 60.0,
        float(status["duty_minutes"]) - float(status["duty_limit_hours"]) * 60.0,
        0.0,
    )
    if excess > 0.0 and _runs_highline_pattern(route, bundle, driving_limit_hours):
        return 0.0
    return excess


def route_hos_at_last_delivery(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> dict[str, float | bool]:
    """HOS consumed at the moment the final delivery is complete.

    ``route_hos_status`` measures the whole tour, return leg included. A driver
    can be legal through every delivery and bust the clock only on the run home,
    which is a materially different operating problem.
    """
    drive_limit, duty_limit = solo_hos_limits(bundle, driving_limit_hours)
    # DC-profile stops are on the dispatch-day clock; measure from departure.
    start = getattr(route, "departure_minutes", None) or 0.0
    duty_minutes = 0.0
    if route.stops:
        last = route.stops[-1]
        duty_minutes = last.departure_minutes_from_start - stamp_lead_minutes(route, last) - start
    service_minutes = route_service_minutes(route)
    drive_minutes = max(0.0, duty_minutes - service_minutes)
    return {
        "drive_minutes": drive_minutes,
        "service_minutes": service_minutes,
        "duty_minutes": duty_minutes,
        "drive_limit_hours": drive_limit,
        "duty_limit_hours": duty_limit,
        "drive_exceeded": drive_minutes > drive_limit * 60.0 + HOS_SLACK_MINUTES,
        "duty_exceeded": duty_minutes > duty_limit * 60.0 + HOS_SLACK_MINUTES,
    }


def route_layover_is_after_last_delivery(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> bool:
    """True when every delivery is inside HOS and only the run home is not.

    Fleet Operations 2026-08-14 on Grand Junction: fewer routes are worth it "even if
    it creates a layover after the last stop is complete"; 2026-08-20 on R18:
    "would still be the right call even if it drove a layover after delivery".
    A layover that makes a delivery late is still a blocker — that is the case
    this deliberately does not cover.
    """
    if not route.stops:
        return False
    if not route_exceeds_solo_hos(route, bundle, driving_limit_hours):
        return False
    at_last = route_hos_at_last_delivery(route, bundle, driving_limit_hours)
    return not (at_last["drive_exceeded"] or at_last["duty_exceeded"])


def route_layover_is_by_store_rule(
    route: Route,
    bundle: ConstraintBundle,
    driving_limit_hours: float | None = None,
) -> bool:
    """True when the route serves a store that always lays over and delivers inside the hours.

    Operating policy: such a route lays over after its last
    delivery even when the whole tour would fit the hours. A delivery that falls
    outside them is still a blocker, as for any route.
    """
    if not route.stops or not layover_stores_on_route(route, bundle):
        return False
    at_last = route_hos_at_last_delivery(route, bundle, driving_limit_hours)
    return not (at_last["drive_exceeded"] or at_last["duty_exceeded"])