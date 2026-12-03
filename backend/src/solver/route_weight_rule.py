"""Payload by where a route starts and ends.

Denver: "Routing to 44,000 lbs is acceptable unless the first stop is outside of
Colorado or if the final stop is 583, 67, 60, 62, 801, 2004, 824, or 1438. If the
first stop is outside Colorado limit to 43,000 lbs. If the last stop is 583, 67,
60, 62, 801, 2004, or 1438 the weight must be capped at 40,000 lbs." Acme Denver
confirmed in fleet operating policy that 824 is held to 40,000 lb as the last stop, like the others.

The rule is the profile's (``dc_profiles.RouteWeightRule``). The trailer's rating
is the 44,000 lb base; this module lowers it for a finished route by the stores
at its two ends. The solve plans to the same rule (``vrp_solver`` ties each
vehicle's total weight to its first and last stop) and the validator checks every
route against it, so a route that breaks it is reported, not released.
"""
from __future__ import annotations

from ..dc_profiles import RouteWeightRule, profile_for_bundle
from .constraint_encoder import effective_weight_capacity


def route_weight_rule(bundle) -> RouteWeightRule | None:
    """The bundle's DC rule, or None where payload does not depend on the ends of a route."""
    return profile_for_bundle(bundle).route_weight_rule


def route_weight_limit(bundle, base_lbs: float, stops, locations_by_code) -> tuple[float, str | None]:
    """The most a route may carry, and what holds it below ``base_lbs``.

    ``stops`` are the route's stops in delivery order; the DC is not one.
    """
    rule = route_weight_rule(bundle)
    if rule is None or not stops:
        return base_lbs, None
    first = locations_by_code.get(stops[0].location_code)
    return rule.cap(base_lbs, getattr(first, "state", None) or None, stops[-1].location_code)


def apply_route_weight_rule(routes, bundle, locations_by_code) -> int:
    """Set each route's weight capacity from the rule; returns the routes it lowers.

    Safe to repeat: the capacity is worked out afresh from the trailer's rating
    each time, so a pass that moved a route's first or last stop is not left with
    the old cap.
    """
    if route_weight_rule(bundle) is None:
        return 0
    lowered = 0
    for route in routes:
        trailer = bundle.trailer(route.trailer_config)
        if trailer is None or not route.stops:
            continue
        base = effective_weight_capacity(bundle, trailer, route.states_traversed)
        cap, reason = route_weight_limit(bundle, base, route.stops, locations_by_code)
        route.weight_capacity_lbs = round(cap, 1)
        route.weight_utilization = round(route.total_weight_lbs / cap, 4) if cap > 0 else 0.0
        lowered += reason is not None
    return lowered
