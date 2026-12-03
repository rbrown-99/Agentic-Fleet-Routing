"""Post-solve route validator.

Re-checks every constraint against the produced routes and returns a list of
Exception_ findings with severity. Designed to be called both by the solver and
on-demand via /api/validate.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date

from ..models import (
    ConstraintBundle,
    Exception_,
    Location,
    Route,
)
from .constraint_encoder import (
    effective_weight_capacity,
    is_combo_temp,
    is_pup_drop_set,
    only_set_blocked_states,
    only_sets_text,
    relevant_restrictions,
    route_stop_cap,
    state_combo_legal,
    three_axle_blocked_states,
    trailer_allowed_for_stop,
    trailer_lengths_ft,
)
from ..rules.jurisdiction import applicable_jurisdiction_rules, permit_rule_is_triggered
from ..dc_profiles import profile_for_bundle
from .commodity_rules import dist_mail_frozen_findings, no_frozen_codes
from .store_pairs import route_findings as route_pair_findings, rules_of
from .pup_drop import pup_drop_codes, pup_drop_order_ok
from .hos import (
    route_hos_at_last_delivery,
    route_hos_status,
    route_layover_is_after_last_delivery,
    route_layover_is_by_store_rule,
    solo_hos_limits,
    stamp_lead_minutes,
)
from .highline import describe_highline_pattern, highline_pattern
from .store_layovers import layover_source, layover_stores_on_route, store_phrase
from .frozen_nose import assess_frozen_nose, describe_frozen_nose
from .frozen_last import frozen_last_findings
from .frozen_pallets import frozen_pallets, over_bulkhead_limit
from .route_weight_rule import route_weight_limit
from .cost_matrix import CostMatrix


# Tunables for the richer exception set (Phase 1 — answers Q4, Q9, Q16, Q17).
WINDOW_AT_RISK_MINUTES = 60        # arrived on time but within X min of close → WARN
LOW_UTIL_THRESHOLD = 0.55          # both weight AND cube below → INFO
LONG_HOP_RATIO = 1.75              # leg ≥ ratio × median leg → INFO
LONG_HOP_MIN_MILES = 75            # AND leg must be ≥ this many miles
LAYOVER_FRACTION = 0.85            # within fraction of HOS cap → INFO suggest
# Effective HOS cap (hours) for a route flagged as paired-driver / team /
# sleeper-cab. Industry planning number for a two-driver sleeper team:
# DOT allows 11h driving per driver, ~22h theoretical, 20h is the realistic
# number once you account for breaks and handoffs. Hardcoded constant for now;
# expose as a knob once dispatchers ask.
#
# KNOWN SIMPLIFICATION (Fleet Operations, 2026-06-24): SLC rarely runs teams, and a
# flat 20h cap is NOT how a sleeper team actually works. The real model is
# alternating shifts: while driver A drives, driver B takes a 10h sleeper-berth
# rest; when A's hours are spent, B comes out with a FRESH ~10-11h of drive
# time; this ping-pongs until the team's weekly (60/70h) clock or a 34h reset
# is hit — so a team's single-trip ceiling is bounded by the WEEKLY clock, not
# a fixed 20h. Modeling that properly (per-driver alternating HOS, weekly
# accrual, 34h reset) is a future enhancement; the 20h cap is a placeholder.
PAIRED_DRIVER_HOURS_CAP = 20.0

# A layover taken AFTER the last delivery does not block release. Fleet Operations
# 2026-08-14 on Grand Junction ("even if it creates a layover after the last
# stop is complete... we did them frequently when I was still actively engaged
# in SLC") and 2026-08-20 on R18 ("would still be the right call even if it
# drove a layover after delivery"). His own Legacy Router pass for 8/20 ran 18 of
# them. He confirmed the rule in fleet operating policy for the Wyoming work ("this would
# be a layover after delivery"): a same-day round trip is any route, relay or
# direct, whose driver can return to the DC inside 11/14, and any route not
# covered by a relay runs direct from SLC with one driver. A layover that makes
# a DELIVERY late is still a blocker; that case is unaffected. Set False to
# return to treating every over-hours route as a violation.
LAYOVER_AFTER_DELIVERY_ALLOWED = True
# A Boise Valley or Montana route that needs a relay but finds every turn in
# use runs direct from SLC and lays over after its last delivery, as the
# Legacy Router 9/26 Fresh plan does for Double Montana 7518, 7520 and 7522. The
# July 8 guidance still prefers the relay, so turns are used first. Provisional
# until Acme answers SLC-R27; set False to block these routes again.
RELAY_LANE_LAYOVER_FALLBACK = True

_MULTI_TEMP_GROUPS = frozenset({"FREEZER_0F", "COOLER_34_38F"})
_DAY_MINUTES = 24 * 60
# What a route's other freight is called beside Frozen.
_FROZEN_NEIGHBOUR = {"AMBIENT": "Grocery", "COOLER_34_38F": "Fresh"}


def _clock_minutes(text: str) -> int:
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _clock_text(minutes: float) -> str:
    total = int(round(minutes)) % _DAY_MINUTES
    return f"{total // 60:02d}:{total % 60:02d}"


def _session_wave(dc_profile, bundle: ConstraintBundle) -> str | None:
    try:
        return dc_profile.session(getattr(bundle, "routing_session", None) or "").wave
    except KeyError:
        return None


def planned_layover_after_delivery(
    route: Route,
    bundle: ConstraintBundle,
    relay_lane,
    *,
    is_paired: bool = False,
) -> bool:
    """True when ``route`` is released as a layover after its last delivery.

    Either the driver cannot get home inside the hours after delivering everything,
    or the route serves a store that always lays over and delivers inside them.
    """
    is_yard_break_set = bool(route.consolidated_set and route.break_yard == "Sundries")
    lane_without_turn = bool(
        RELAY_LANE_LAYOVER_FALLBACK
        and relay_lane is not None
        and route.relay_recommended
        and not route.relay_applied
    )
    return (
        LAYOVER_AFTER_DELIVERY_ALLOWED
        and (relay_lane is None or lane_without_turn)
        and not is_paired
        and not is_yard_break_set
        and (
            route_layover_is_after_last_delivery(route, bundle)
            or route_layover_is_by_store_rule(route, bundle)
        )
    )


def _relay_lane_for(route: Route, bundle: ConstraintBundle, locations_by_code, depot: Location | None):
    """The relay lane the route would use; None where the DC has no relay lanes.

    The Boise Valley and Montana lanes are SLC's. Denver has none ("Denver has no relay lanes" in
    its own plan notes), so a Denver route that ends in Montana is not waiting on a Butte relay turn:
    like any other route it lays over after its last delivery when the hours run out.
    """
    if not profile_for_bundle(bundle).features.corridor_lanes:
        return None
    try:
        from .relay_solver import route_relay_lane
        return route_relay_lane(route, locations_by_code, depot)
    except Exception:
        return None


def route_lays_over_after_delivery(
    route: Route,
    bundle: ConstraintBundle,
    locations_by_code: dict[str, Location],
    depot: Location | None,
    *,
    is_paired: bool = False,
) -> bool:
    """Same decision the validator makes, for callers without a relay lane."""
    relay_lane = _relay_lane_for(route, bundle, locations_by_code, depot)
    return planned_layover_after_delivery(route, bundle, relay_lane, is_paired=is_paired)


def _lane_name(lane) -> str:
    return lane.name.split(" relay")[0].strip()


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance, miles. Used as a fast proxy for inter-stop hop sizing."""
    R = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def validate_routes(
    routes: list[Route],
    locations: list[Location],
    bundle: ConstraintBundle,
    *,
    paired_route_ids: set[str] | None = None,
    paired_cap_hours: float = PAIRED_DRIVER_HOURS_CAP,
    plan_day_of_week: str | None = None,
    matrix: CostMatrix | None = None,
    yard_equipment: dict[str, dict[str, int]] | None = None,
) -> list[Exception_]:
    findings: list[Exception_] = []
    # A Butte relay lists its stops in the Butte driver's order and times
    #; the route's own checks walk it from the DC in
    # the order the plan built, as the optimize pass validated it.
    routes = [
        route.model_copy(update={"stops": route.pre_relay_stops})
        if getattr(route, "pre_relay_stops", None) else route
        for route in routes
    ]
    code_to_loc = {loc.location_code: loc for loc in locations}
    from .direct_doubles import allocate_routes, policy_active
    if policy_active(bundle):
        allocations, _, source = allocate_routes(routes, code_to_loc, bundle, plan_day_of_week)
        for index, route in enumerate(routes):
            if not trailer_lengths_ft(route.trailer_config)[1] or route.relay_applied:
                continue
            if index not in allocations:
                findings.append(Exception_(
                    severity="VIOLATION", code="DIRECT_DOUBLES_DRIVER_UNAVAILABLE",
                    route_id=route.route_id,
                    message="Direct doubles require one available driver in a common eligible delivery area. Re-optimize with per-area availability or single trailers; aggregate schedule counts are not area staffing.",
                ))
            elif source == "simulated_nonbinding":
                findings.append(Exception_(
                    severity="VIOLATION", code="DIRECT_DOUBLES_SIMULATED",
                    route_id=route.route_id,
                    message="Direct-doubles availability is simulated and nonbinding. Enter actual area-qualified drivers and re-optimize before dispatch.",
                ))
            if index in allocations and route.area_driver_reequip_from:
                findings.append(Exception_(
                    severity="INFO", code="DIRECT_DOUBLES_REEQUIPPED",
                    route_id=route.route_id,
                    message=(
                        f"{route.route_id} runs as {route.trailer_config} instead of "
                        f"{route.area_driver_reequip_from} so a {allocations[index]} "
                        "doubles driver can take it: every stop accepts this set from "
                        "an area driver, and the freight, stops and sequence are "
                        "unchanged."
                    ),
                ))
    try:
        from .vrp_solver import select_primary_depot
        depot = select_primary_depot(locations)
    except Exception:
        depot = next((loc for loc in locations if loc.location_type == "DC"), None)
    paired_set: set[str] = set(paired_route_ids or set())
    solo_cap, duty_cap = solo_hos_limits(bundle)
    try:
        from .cost_model import effective_rates
        layover_rates = effective_rates(bundle)
    except Exception:
        layover_rates = None
    rule_codes = no_frozen_codes(bundle)
    dc_profile = profile_for_bundle(bundle)
    receiving_hours = {
        code: (_clock_minutes(opens), _clock_minutes(closes), f"{opens}-{closes}")
        for code, (opens, closes) in dc_profile.receiving_hours.items()
    }
    curfews = {
        code: (_clock_minutes(starts), _clock_minutes(ends), f"{starts}-{ends}")
        for code, (starts, ends) in dc_profile.delivery_curfews.items()
    }
    night_wave = _session_wave(dc_profile, bundle) == "night"

    for r in routes:
        is_yard_break_set = bool(r.consolidated_set and r.break_yard == "Sundries")
        if r.consolidated_set and not is_yard_break_set:
            findings.append(Exception_(
                severity="VIOLATION", code="RELAY_POLICY_REPLAN_REQUIRED",
                route_id=r.route_id,
                message=(
                    f"{r.route_id} assumes a trailer split at {r.break_yard or 'an unknown yard'}. "
                    "Butte sets stay intact, and exchange points are not delivery bases. Re-optimize."
                ),
            ))
        trailer = bundle.trailer(r.trailer_config)
        if trailer is None and dc_profile.express_rule is not None and r.trailer_config == dc_profile.express_rule.trailer_config:
            from ..models import TrailerConfig
            dm_r = dc_profile.express_rule
            trailer = TrailerConfig(
                trailer_config=dm_r.trailer_config,
                description=dm_r.trailer_description,
                max_weight_lbs=dm_r.max_weight_lbs,
                max_cube_1stop=dm_r.max_cube,
                max_stops=dm_r.max_stops,
            )
        degradation = bundle.degradation_for(r.trailer_config)

        # The Matrix API can reject long-haul cells it cannot process. Those
        # edges remain estimates until Route Directions certifies the final
        # used route. Never present an uncertified estimate as dispatch-ready.
        if matrix is not None and matrix.uncertified_pairs and depot is not None:
            route_codes = [
                depot.location_code,
                *(stop.location_code for stop in r.stops),
                depot.location_code,
            ]
            blocked = [
                (origin, destination)
                for origin, destination in zip(route_codes, route_codes[1:])
                if (origin, destination) in matrix.uncertified_pairs
            ]
            if blocked:
                sample = ", ".join(f"{a}->{b}" for a, b in blocked[:4])
                more = f" (+{len(blocked) - 4} more)" if len(blocked) > 4 else ""
                findings.append(Exception_(
                    severity="VIOLATION",
                    code="UNCERTIFIED_TRUCK_EDGE",
                    route_id=r.route_id,
                    location_code=blocked[0][1],
                    message=(
                        f"{r.route_id} uses {len(blocked)} long-haul edge(s) the Matrix "
                        f"API could not process and Route Directions has not certified: "
                        f"{sample}{more}. Re-run certification before release."
                    ),
                ))

        # 1. Stop count vs trailer max (higher cap on Frozen-only routes)
        stop_cap = route_stop_cap(trailer, r.stops, r.temperature_group) if trailer else None
        if stop_cap is not None and len(r.stops) > stop_cap:
            findings.append(Exception_(
                severity="VIOLATION", code="MAX_STOPS_EXCEEDED", route_id=r.route_id,
                message=f"{r.route_id} has {len(r.stops)} stops, max for "
                        f"{r.trailer_config} is {stop_cap}"))

        # 2. Cube vs degradation chart
        if degradation:
            cap = degradation.cube_for_stops(len(r.stops))
            if r.total_cube > cap + 0.5:
                findings.append(Exception_(
                    severity="VIOLATION", code="CUBE_OVER_CAPACITY", route_id=r.route_id,
                    message=f"{r.route_id} cube {r.total_cube:.0f} exceeds "
                            f"degraded cap {cap:.0f} at {len(r.stops)} stops"))
            elif r.total_cube > cap * 0.95:
                findings.append(Exception_(
                    severity="WARNING", code="CUBE_NEAR_CAPACITY", route_id=r.route_id,
                    message=f"{r.route_id} cube at {r.total_cube/cap*100:.1f}% of degraded cap"))

        # 3. Weight vs state-aware effective cap, lowered at Denver by where the
        # route starts and ends
        if trailer:
            eff_cap = effective_weight_capacity(bundle, trailer, r.states_traversed)
            eff_cap, lowered_by = route_weight_limit(bundle, eff_cap, r.stops, code_to_loc)
            why = f"; capped because {lowered_by}" if lowered_by else ""
            if r.total_weight_lbs > eff_cap + 1:
                findings.append(Exception_(
                    severity="VIOLATION", code="WEIGHT_OVER_CAPACITY", route_id=r.route_id,
                    message=f"{r.route_id} weight {r.total_weight_lbs:.0f} exceeds "
                            f"effective cap {eff_cap:.0f} (states: {','.join(r.states_traversed)}{why})"))
            elif r.total_weight_lbs > eff_cap * 0.95:
                findings.append(Exception_(
                    severity="WARNING", code="WEIGHT_NEAR_CAPACITY", route_id=r.route_id,
                    message=f"{r.route_id} weight at {r.total_weight_lbs/eff_cap*100:.1f}% of cap"))

        # 4. Time windows
        for stop in r.stops:
            if not stop.on_time:
                findings.append(Exception_(
                    severity="VIOLATION", code="DELIVERY_LATE", route_id=r.route_id,
                    location_code=stop.location_code,
                    message=f"{r.route_id} arrives late at {stop.location_code}"))

        temperatures = {
            order_line.temperature_group
            for stop in r.stops for order_line in stop.orders
        }
        if getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open" and len(temperatures) > 1:
            findings.append(Exception_(
                severity="INFO", code="COMMODITY_MIXING_OPEN", route_id=r.route_id,
                message=(
                    f"{r.route_id} co-loads {', '.join(sorted(temperatures))} under "
                    "the open commodity-mixing policy. Loading arrangement and "
                    "temperature setpoints require dispatcher review."
                ),
            ))
        findings.extend(dist_mail_frozen_findings(r, bundle, rule_codes))
        # Operating policy: Frozen takes the Mix window only when
        # it rides with Mix freight; on its own it keeps its Frozen window,
        # which a night plan does not check.
        if night_wave and temperatures == {"FREEZER_0F"}:
            findings.append(Exception_(
                severity="WARNING", code="NIGHT_FROZEN_ONLY_ROUTE", route_id=r.route_id,
                message=(
                    f"{r.route_id} carries only Frozen on the night wave, so it does "
                    "not ride with Mix freight. Acme (2026-10-07): Frozen off a "
                    "Mix route keeps its Frozen window, which this night plan does "
                    "not check. Confirm the stores' Frozen windows or plan this "
                    "Frozen in the day."
                ),
            ))
        # Operating policy: Frozen rides only in the nose, so a load
        # shared with Grocery or Mix needs Frozen return stops the solve does not
        # plan. Reported with its cost; the route and its cost are not changed.
        if dc_profile.frozen_nose_return_stops:
            nose = assess_frozen_nose(
                r, depot, code_to_loc, matrix=matrix, rates=layover_rates,
                service_minutes=dc_profile.service_minutes,
            )
            if nose is not None:
                findings.append(Exception_(
                    severity="INFO" if nose.sequence_only else "WARNING",
                    code="FROZEN_NOSE_RETURN_STOPS", route_id=r.route_id,
                    location_code=(nose.return_stops or nose.frozen_only_moved)[0],
                    message=describe_frozen_nose(nose),
                ))
                # Operating policy: return stops are flagged for router
                # review above the 5-stop guide, and may run as many stops as deliver without forcing a layover;
                # if return stops force an unintended layover, move the store(s) to another route or add a route.
                layover_codes = set(getattr(bundle, "layover_stores", None) or ())
                planned_layover = any(s.location_code in layover_codes for s in r.stops) or (r.route_id in paired_set)
                forced_layover = bool(nose.extra_stops) and not planned_layover and nose.forces_layover(
                    solo_cap, duty_cap,
                )
                if forced_layover:
                    findings.append(Exception_(
                        severity="VIOLATION", code="FROZEN_NOSE_STOP_LIMIT", route_id=r.route_id,
                        location_code=(nose.return_stops or nose.frozen_only_moved)[0],
                        message=(
                            f"{r.route_id} makes {len(nose.visits)} stops once its Frozen is delivered from "
                            f"the nose ({len(r.stops)} planned and {nose.extra_stops} return "
                            f"{'stop' if nose.extra_stops == 1 else 'stops'}), pushing the tour to "
                            f"{nose.run_drive_minutes / 60.0:.1f}h driving / {nose.run_duty_minutes / 60.0:.1f}h duty "
                            "and forcing a layover. "
                            "Move the store(s) to another route or add a route."
                        ),
                    ))
                elif stop_cap is not None and nose.extra_stops and len(r.stops) + nose.extra_stops > stop_cap:
                    findings.append(Exception_(
                        severity="WARNING", code="FROZEN_NOSE_STOP_LIMIT", route_id=r.route_id,
                        location_code=(nose.return_stops or nose.frozen_only_moved)[0],
                        message=(
                            f"{r.route_id} makes {len(nose.visits)} stops once its Frozen is delivered from "
                            f"the nose: {len(r.stops)} planned and {nose.extra_stops} return "
                            f"{'stop' if nose.extra_stops == 1 else 'stops'}. A return stop counts toward the "
                            f"{stop_cap}-stop limit, though stops that "
                            "deliver without forcing a layover are permitted (2026-12-01); review or move a store "
                            "if needed."
                        ),
                    ))
        # Operating policy: a bulkhead fits only with 22 Frozen pallets or fewer; a load
        # with 23 or more runs as a Frozen-only trailer.
        bulkhead_limit = dc_profile.frozen_bulkhead_pallets
        if bulkhead_limit is not None and over_bulkhead_limit(r, bulkhead_limit):
            pallets = frozen_pallets(r)
            others = sorted({
                _FROZEN_NEIGHBOUR.get(line.temperature_group, line.temperature_group)
                for stop in r.stops for line in stop.orders if line.temperature_group != "FREEZER_0F"
            })
            findings.append(Exception_(
                severity="VIOLATION", code="FROZEN_BULKHEAD_PALLETS", route_id=r.route_id,
                message=(
                    f"{r.route_id} carries {pallets:,.1f} Frozen pallets with {' and '.join(others)}. "
                    f"Fleet operating policy"
                    f"{bulkhead_limit} Frozen pallets or fewer, because the roll-up door strikes it, so a "
                    f"load with {bulkhead_limit + 1} or more runs as a Frozen-only trailer. Move its Frozen "
                    "to a Frozen-only route."
                ),
            ))
        # Operating policy: on a trailer that carries Frozen with other freight, the
        # Frozen store is the trailer's last stop and no second store takes Frozen from it.
        if dc_profile.frozen_last_rule:
            findings.extend(frozen_last_findings(r))
        # Operating policy: keep long routes by 01:00 and allow 05:00
        # only for low-mile metro routes; Acme Express dedicated 08:00 R26 route is exempt.
        policy = dc_profile.departure_policy
        departure = getattr(r, "departure_minutes", None)
        dm_config = dc_profile.express_rule.trailer_config if dc_profile.express_rule is not None else None
        home_state = dc_profile.route_weight_rule.home_state if dc_profile.route_weight_rule is not None else "CO"
        if (
            policy is not None
            and departure is not None
            and (dm_config is None or r.trailer_config != dm_config)
        ):
            from .wave_and_equipment import is_low_mile_metro_route

            metro_ok = is_low_mile_metro_route(r, policy, home_state)
            if departure > policy.outer_latest_minutes + 0.5:
                findings.append(Exception_(
                    severity="WARNING", code="DEPARTURE_AFTER_LATEST", route_id=r.route_id,
                    message=(
                        f"{r.route_id} leaves at {_clock_text(departure)}, after {_clock_text(policy.outer_latest_minutes)}, "
                        f"the latest any Denver trailer leaves ({policy.cite}). The latest planned departure is "
                        f"{_clock_text(policy.usual_latest_minutes)}, and only some low-mile metro routes go as late as "
                        f"{_clock_text(policy.outer_latest_minutes)}. Move work to an earlier trailer or split the load."
                    ),
                ))
            elif not metro_ok and departure > policy.usual_latest_minutes + 0.5:
                findings.append(Exception_(
                    severity="WARNING", code="DEPARTURE_AFTER_LATEST", route_id=r.route_id,
                    message=(
                        f"{r.route_id} ({r.total_miles:,.0f} mi) leaves at {_clock_text(departure)}, after "
                        f"{_clock_text(policy.usual_latest_minutes)}, the latest planned departure for long routes "
                        f"({policy.cite}; 2026-11-30: allow {_clock_text(policy.outer_latest_minutes)} only for low-mile "
                        "metro routes). Move this route to a pre-01:00 slot."
                    ),
                ))
        # Operating policy: Acme Express receiving hours (widened when the schedule gives 08:00-18:00).
        for stop in r.stops if receiving_hours else ():
            hours = receiving_hours.get(stop.location_code)
            if hours is None:
                continue
            arrival = stop.arrival_minutes_from_start % _DAY_MINUTES
            eff_close = hours[1]
            if stop.window_close_minutes is not None:
                sched_close = int(round(stop.window_close_minutes)) % _DAY_MINUTES
                if hours[0] < sched_close <= 18 * 60:
                    eff_close = max(eff_close, sched_close)
            if hours[0] <= arrival <= eff_close:
                continue
            findings.append(Exception_(
                severity="WARNING", code="OUTSIDE_RECEIVING_HOURS",
                route_id=r.route_id, location_code=stop.location_code,
                message=(
                    f"{r.route_id} reaches {stop.location_code} at "
                    f"{_clock_text(stop.arrival_minutes_from_start)}, outside its "
                    f"{hours[2]} receiving hours. The plan "
                    "uses the session's window for this account"
                    + (
                        "; a night route would need a morning delivery, which the "
                        "pilot does not plan yet. Acme Denver runs Acme Express on a "
                        "truck that leaves around 08:00 with an order selected the day "
                        "before (2026-11-06)."
                        if night_wave else "."
                    )
                ),
            ))
        # Operating policy: stores printed with an R in Legacy Router
        # take no deliveries in their curfew, which the schedule's windows omit.
        for stop in r.stops if curfews else ():
            curfew = curfews.get(stop.location_code)
            if curfew is None:
                continue
            starts, ends, label = curfew
            arrival = stop.arrival_minutes_from_start
            leaves = max(stop.departure_minutes_from_start, arrival)
            length = (ends - starts) % _DAY_MINUTES
            first = (int(arrival) // _DAY_MINUTES - 1) * _DAY_MINUTES + starts
            if not any(
                arrival < begin + length and leaves > begin
                for begin in range(first, int(leaves) + 1, _DAY_MINUTES)
            ):
                continue
            findings.append(Exception_(
                severity="WARNING", code="DELIVERY_CURFEW",
                route_id=r.route_id, location_code=stop.location_code,
                message=(
                    f"{r.route_id} delivers {stop.location_code} from "
                    f"{_clock_text(arrival)} to {_clock_text(leaves)}, inside its "
                    f"{label} delivery curfew. The delivery schedule's window "
                    "for this store does not carry the curfew, so the plan uses it; "
                    "move the store to another route or time, or accept with a reason."
                ),
            ))

        # 6. Trailer road restrictions traversed
        if trailer:
            applied = relevant_restrictions(bundle, trailer, r.states_traversed)
            for note in applied:
                findings.append(Exception_(
                    severity="INFO", code="ROAD_RESTRICTION_NOTE", route_id=r.route_id,
                    message=note))

        # 7. Driver hours (max_driver_hours from cost_proxies, with per-route
        # paired-driver override). Routes marked as paired use the team cap
        # (e.g. 20h sleeper-team) instead of the 11h solo DOT cap.
        is_paired = r.route_id in paired_set
        # Consolidated sets already encode a line-haul to the break yard and
        # separate delivery singles after the handoff. Their aggregate route
        # duration is not one driver's shift, so solo-HOS validation would
        # double-count a problem the operating model has already resolved.
        max_hours = paired_cap_hours if is_paired else solo_cap
        hos = route_hos_status(r, bundle, max_hours if is_paired else None)
        relay_lane = _relay_lane_for(r, bundle, code_to_loc, depot)
        # A route the driver can legally finish delivering, and only busts the
        # clock getting home, is a layover after the last stop rather than an
        # undeliverable plan. Fleet Operations 2026-07-08 is explicit that Boise Valley and
        # Montana north of Butte should take a relay instead, so on those lanes
        # the layover is only the fallback once every relay turn is in use
        # (RELAY_LANE_LAYOVER_FALLBACK, pending SLC Q27).
        post_delivery_layover = planned_layover_after_delivery(
            r, bundle, relay_lane, is_paired=is_paired,
        )
        # Operating policy: a route to the Highline stores lays
        # over before its first Highline delivery and again after the last,
        # which is planned rather than an hours violation.
        highline = None if is_paired or is_yard_break_set else highline_pattern(r, bundle)
        hos_blocking = (
            not is_yard_break_set and not is_paired and not post_delivery_layover
            and highline is None
        )
        if hos_blocking and hos["drive_exceeded"]:
            findings.append(Exception_(
                severity="VIOLATION", code="DRIVER_HOURS_EXCEEDED", route_id=r.route_id,
                message=(
                    f"{r.route_id} estimated driving {float(hos['drive_minutes'])/60:.1f}h "
                    f"exceeds the {solo_cap:.0f}h driving limit; route duty is "
                    f"{r.total_minutes/60:.1f}h including "
                    f"{float(hos['service_minutes'])/60:.1f}h service."
                )))
        if hos_blocking and hos["duty_exceeded"]:
            findings.append(Exception_(
                severity="VIOLATION", code="ON_DUTY_WINDOW_EXCEEDED", route_id=r.route_id,
                message=(
                    f"{r.route_id} route duty {r.total_minutes/60:.1f}h exceeds the "
                    f"{duty_cap:.0f}h on-duty window; estimated driving is "
                    f"{float(hos['drive_minutes'])/60:.1f}h and service is "
                    f"{float(hos['service_minutes'])/60:.1f}h."
                )))

        # 8. WINDOW_AT_RISK — arrived on time but with little slack (Q9)
        for stop in r.stops:
            if not stop.on_time:
                continue  # already DELIVERY_LATE above
            loc = code_to_loc.get(stop.location_code)
            if not loc:
                continue
            wc_min = loc.window_close_minutes()
            margin = wc_min - stop.arrival_minutes_from_start
            if 0 < margin <= WINDOW_AT_RISK_MINUTES:
                findings.append(Exception_(
                    severity="WARNING", code="WINDOW_AT_RISK", route_id=r.route_id,
                    location_code=stop.location_code,
                    message=f"{r.route_id} arrives at {stop.location_code} only "
                            f"{int(margin)} min before window close"))

        # 9. LOW_UTILIZATION — both weight and cube under threshold (Q4)
        if (r.weight_utilization < LOW_UTIL_THRESHOLD
                and r.cube_utilization < LOW_UTIL_THRESHOLD):
            findings.append(Exception_(
                severity="INFO", code="LOW_UTILIZATION", route_id=r.route_id,
                message=f"{r.route_id} weight {int(r.weight_utilization*100)}% / "
                        f"cube {int(r.cube_utilization*100)}% — candidate for consolidation"))

        # 10. LONG_INTER_STOP_HOP — outlier leg vs route median (Q4)
        if depot and len(r.stops) >= 2:
            legs: list[tuple[str, float]] = []
            prev_lat, prev_lon = depot.latitude, depot.longitude
            for s in r.stops:
                legs.append((s.location_code, _haversine_miles(
                    prev_lat, prev_lon, s.latitude, s.longitude)))
                prev_lat, prev_lon = s.latitude, s.longitude
            legs.append(("RETURN_DC", _haversine_miles(
                prev_lat, prev_lon, depot.latitude, depot.longitude)))
            sorted_legs = sorted(d for _, d in legs)
            median_leg = sorted_legs[len(sorted_legs) // 2] if sorted_legs else 0.0
            for code, d in legs:
                if (d >= LONG_HOP_MIN_MILES
                        and d >= LONG_HOP_RATIO * max(1.0, median_leg)):
                    findings.append(Exception_(
                        severity="INFO", code="LONG_INTER_STOP_HOP", route_id=r.route_id,
                        location_code=code if code != "RETURN_DC" else None,
                        message=f"{r.route_id} has a {d:.0f}-mi leg to "
                                f"{code} (median leg {median_leg:.0f} mi)"))

        # 10b. OPPOSING_DIRECTION_CLUSTER — the customer specifically rejected
        # routes that run south/west to Elko or Grand Junction and then turn
        # north into Montana. Keep MT+ND together (the confirmed Hi-Line /
        # Glendive policy), but flag MT/ND mixed with NV/CO for re-clustering.
        destination_states = {
            loc.state
            for s in r.stops
            if (loc := code_to_loc.get(s.location_code)) is not None
        }
        northern = destination_states & {"MT", "ND"}
        opposing = destination_states & {"NV", "CO"}
        if northern and opposing:
            findings.append(Exception_(
                severity="VIOLATION", code="OPPOSING_DIRECTION_CLUSTER",
                route_id=r.route_id,
                message=(
                    f"{r.route_id} mixes northern freight ({', '.join(sorted(northern))}) "
                    f"with an opposing NV/CO leg ({', '.join(sorted(opposing))}). "
                    "Re-cluster or split the route rather than backtracking across corridors."
                ),
            ))

        # 10c. GLACIER_TRUCK_ROUTE — Leaflet draws schematic straight segments,
        # so an east/west northern-Montana sequence can look like it uses
        # Glacier Park. The route is viable only via a truck-legal road such as
        # US-2; Going-to-the-Sun Road is never an allowed truck path.
        route_locations = [
            code_to_loc[s.location_code]
            for s in r.stops
            if s.location_code in code_to_loc
        ]

        def _glacier_east(loc: Location) -> bool:
            return loc.state == "MT" and loc.latitude >= 47.5 and loc.longitude >= -113.5

        def _glacier_west(loc: Location) -> bool:
            return loc.state == "MT" and loc.latitude >= 47.5 and loc.longitude <= -114.0

        glacier_pair = next((
            (a, b) for a, b in zip(route_locations, route_locations[1:])
            if (_glacier_east(a) and _glacier_west(b))
            or (_glacier_west(a) and _glacier_east(b))
        ), None)
        if glacier_pair is not None:
            a, b = glacier_pair
            findings.append(Exception_(
                severity="WARNING", code="GLACIER_TRUCK_ROUTE",
                route_id=r.route_id, location_code=b.location_code,
                message=(
                    f"{r.route_id} runs between {a.location_code} and {b.location_code} "
                    "across the Glacier east/west corridor. Dispatch on a truck-legal "
                    "route such as US-2, never Going-to-the-Sun Road. The map line is "
                    "schematic and is not road geometry."
                ),
            ))

        # 11. LCB_OFF_INTERSTATE — use final-edge Route Directions geometry.
        # Distance after the last motorway section is the retail access leg.
        if trailer and not is_yard_break_set:
            restricted_states = {
                rr.state for rr in bundle.road_restrictions
                if rr.applies_to(r.trailer_config)
                and rr.restriction_type == "INTERSTATE_ONLY"
            }
            if restricted_states:
                previous = depot.location_code if depot is not None else None
                for stop in r.stops:
                    location = code_to_loc.get(stop.location_code)
                    if location is None or location.state not in restricted_states:
                        previous = stop.location_code
                        continue
                    pair = (previous, stop.location_code) if previous else None
                    certification = (
                        matrix.edge_certifications.get(pair)
                        if matrix is not None and pair is not None else None
                    )
                    restriction_caps = [
                        rule.max_off_interstate_miles
                        for rule in bundle.road_restrictions
                        if rule.state == location.state
                        and rule.applies_to(r.trailer_config)
                        and rule.restriction_type == "INTERSTATE_ONLY"
                        and rule.max_off_interstate_miles is not None
                    ]
                    cap = min(restriction_caps, default=2.0)
                    if certification is None:
                        findings.append(Exception_(
                            severity="VIOLATION", code="LCB_OFF_INTERSTATE", route_id=r.route_id,
                            location_code=stop.location_code,
                            message=(
                                f"{r.route_id} {r.trailer_config} retail access to "
                                f"{stop.location_code} in {location.state} is not certified. "
                                "Do not release the set; certify Route Directions or "
                                "replan with legal equipment. Butte loads cannot use "
                                "a trailer split to bypass this restriction."
                            ),
                        ))
                    elif certification.off_motorway_end_miles > cap + 0.05:
                        findings.append(Exception_(
                            severity="VIOLATION", code="LCB_OFF_INTERSTATE", route_id=r.route_id,
                            location_code=stop.location_code,
                            message=(
                                f"{r.route_id} {r.trailer_config} reaches "
                                f"{stop.location_code} after approximately "
                                f"{certification.off_motorway_end_miles:.1f} mi beyond the "
                                f"last motorway section, exceeding the {cap:.1f}-mi cap. "
                                "Replan with legal equipment or approved access. "
                                "Do not assume a Butte trailer split."
                            ),
                        ))
                    previous = stop.location_code

        # 12. LAYOVER detection — required if HOS already exceeded; suggested
        # at LAYOVER_FRACTION of cap (Q17). For required, propose a split-point
        # by walking stops and finding the last one inside the HOS envelope.
        # Skipped entirely on paired-driver routes: the whole point of pairing
        # is to absorb the long duration without a layover.
        if not is_paired and not is_yard_break_set and solo_cap > 0 and r.stops:
            if highline is not None:
                nights = len(highline.layovers)
                sleeper = bool(getattr(bundle, "highline_sleeper_trucks", False))
                estimate = (
                    "Layover estimate for "
                    f"{'the two layovers' if nights == 2 else 'the layover'} "
                    f"{layover_rates.layover_charge(r.total_minutes, nights, sleeper=sleeper).describe()}, "
                    "a planning estimate that is not added to the route cost. "
                    if layover_rates is not None else ""
                )
                mixed = (
                    f"It also delivers {', '.join(highline.other_stops)}, not a Highline "
                    "store; Acme confirmed in fleet operating policy that the driver delivers a "
                    "non-Highline store before the first layover. "
                    if highline.other_stops and not highline.others_after_first else ""
                )
                short = (
                    f"The first Highline store ({highline.highline_stops[0]}) is within reach of "
                    "day one, so the driver stops short of it and delivers it on day two, as the "
                    "pattern has it; Acme has not said whether a driver may deliver it that "
                    "evening instead. "
                    if any(item.stopped_short for item in highline.layovers) else ""
                )
                findings.append(Exception_(
                    severity="INFO", code="HIGHLINE_THREE_DAY_PATTERN", route_id=r.route_id,
                    location_code=highline.highline_stops[0],
                    message=(
                        f"{r.route_id} runs the Highline pattern Acme described "
                        f". {describe_highline_pattern(highline)} "
                        f"Every day stays inside the {solo_cap:.0f}h driving and "
                        f"{duty_cap:.0f}h duty limits. {estimate}"
                        f"Stop times in the table leave out the layovers. {short}{mixed}"
                    ).strip()))
                if highline.others_after_first:
                    findings.append(Exception_(
                        severity="WARNING", code="HIGHLINE_MIXED_ORDER", route_id=r.route_id,
                        location_code=highline.others_after_first[0],
                        message=(
                            f"{r.route_id} plans {', '.join(highline.others_after_first)}, "
                            f"not a Highline store, after the first Highline store "
                            f"({highline.highline_stops[0]}). Acme: on a "
                            "load that mixes Highline and non-Highline stores the driver delivers "
                            "the non-Highline store before the first layover, so it belongs "
                            "ahead of the Highline stores. A new plan re-sequences such a route "
                            "when the new order keeps it inside the hours and every delivery "
                            "window, so this one comes from a manual move or would not fit: "
                            "re-sequence the stops and check the hours, or split the stores "
                            "between routes."
                        )))
            elif post_delivery_layover:
                at_last = route_hos_at_last_delivery(r, bundle)
                estimate = (
                    f"Layover estimate {layover_rates.layover_charge(r.total_minutes).describe()}, "
                    "used when building routes and not added to the route cost. "
                    if layover_rates is not None else ""
                )
                decision = f"{r.layover_decision} " if r.layover_decision else ""
                last_code = r.stops[-1].location_code
                layover_stores = layover_stores_on_route(r, bundle)
                if not route_layover_is_after_last_delivery(r, bundle):
                    # Only the store rule makes this a layover: the whole tour fits the hours
                    #.
                    not_last = (
                        f"The layover store is not the last stop, so the layover falls after "
                        f"{last_code}, as Acme Denver confirmed (2026-11-02). "
                        if last_code not in layover_stores else ""
                    )
                    findings.append(Exception_(
                        severity="INFO", code="LAYOVER_AFTER_DELIVERY", route_id=r.route_id,
                        location_code=last_code,
                        message=(
                            f"{r.route_id} serves {store_phrase(layover_stores)}, on the list of "
                            f"stores always planned as a layover ({layover_source(bundle)}), so the "
                            f"driver delivers every stop, lays over after {last_code} and returns on "
                            f"fresh hours. The whole tour is {float(hos['drive_minutes'])/60:.1f}h "
                            f"driving / {r.total_minutes/60:.1f}h duty, inside the {solo_cap:.0f}h / "
                            f"{duty_cap:.0f}h limits, so the hours alone would not need a layover. "
                            f"{not_last}{estimate}{profile_for_bundle(bundle).layover_note}"
                        )))
                else:
                    why = (
                        f"Every {_lane_name(relay_lane)} relay turn is in use, so the "
                        f"driver runs direct from SLC, lays over after "
                        f"{r.stops[-1].location_code} and returns on fresh hours, as "
                        "the legacy router's 9/26 Fresh Double Montana routes do. This fallback "
                        "is provisional until Acme confirms it; add a "
                        "relay turn in Daily Staffing to relay it instead. "
                        if relay_lane is not None else
                        f"No relay lane serves {', '.join(r.states_traversed) or 'this route'}, "
                        f"so the driver lays over after {r.stops[-1].location_code} and "
                        "returns on fresh hours. "
                    )
                    on_list = ""
                    if layover_stores:
                        stores_text = store_phrase(layover_stores)
                        on_list = (
                            f"{stores_text[0].upper()}{stores_text[1:]} "
                            f"{'is' if len(layover_stores) == 1 else 'are'} also on the list of stores "
                            f"always planned as a layover ({layover_source(bundle)}). "
                        )
                    findings.append(Exception_(
                        severity="WARNING", code="LAYOVER_AFTER_DELIVERY", route_id=r.route_id,
                        location_code=r.stops[-1].location_code,
                        message=(
                            f"{r.route_id} completes every delivery inside hours "
                            f"({float(at_last['drive_minutes'])/60:.1f}h driving / "
                            f"{float(at_last['duty_minutes'])/60:.1f}h duty at the last stop, "
                            f"versus {solo_cap:.0f}h / {duty_cap:.0f}h limits) and then "
                            f"exceeds them returning to the DC "
                            f"({float(hos['drive_minutes'])/60:.1f}h / "
                            f"{r.total_minutes/60:.1f}h for the full tour). "
                            f"{why}{on_list}{estimate}{decision}"
                            f"{profile_for_bundle(bundle).layover_note}"
                        )))
            elif hos["drive_exceeded"] or hos["duty_exceeded"]:
                split_at: str | None = None
                service_so_far = 0.0
                # DC-profile stops are on the dispatch-day clock.
                start = getattr(r, "departure_minutes", None) or 0.0
                for s in r.stops:
                    lead = stamp_lead_minutes(r, s)
                    drive_to_stop = max(0.0, s.arrival_minutes_from_start - lead - start - service_so_far)
                    duty_at_departure = s.departure_minutes_from_start - lead - start
                    if (
                        drive_to_stop <= solo_cap * 60.0 + 1.0
                        and duty_at_departure <= duty_cap * 60.0 + 1.0
                    ):
                        split_at = s.location_code
                    else:
                        break
                    service_so_far += max(
                        0.0,
                        s.departure_minutes_from_start - s.arrival_minutes_from_start,
                    )
                lane = relay_lane
                if lane is not None:
                    code = "LAYOVER_REQUIRED"
                    remedy = (
                        f"Use an available {_lane_name(lane)} relay turn through "
                        f"{lane.yard_short}, or re-cluster or split the route."
                    )
                else:
                    code = "HOS_RECLUSTER_REQUIRED"
                    states = ", ".join(r.states_traversed) or "this route"
                    remedy = (
                        f"No supported relay lane covers {states}; this route is not "
                        "releasable under the current operating policy. A layover is "
                        "allowed only after the final delivery, "
                        "so re-cluster or split the route until every delivery finishes "
                        "inside the solo envelope. A destination beyond the envelope on "
                        "its own needs a relay, multi-day or sleeper-team pattern that "
                        "Acme has not approved."
                    )
                envelope = (
                    f"The solo envelope ends after {split_at}."
                    if split_at
                    else "The first delivery is already beyond the solo envelope."
                )
                findings.append(Exception_(
                    severity="VIOLATION", code=code, route_id=r.route_id,
                    location_code=split_at,
                    message=(
                        f"{r.route_id} requires HOS action: "
                        f"{float(hos['drive_minutes'])/60:.1f}h driving / "
                        f"{r.total_minutes/60:.1f}h duty versus "
                        f"{solo_cap:.0f}h / {duty_cap:.0f}h limits. "
                        f"{envelope} {remedy}"
                    )))
            elif (
                float(hos["drive_minutes"]) > LAYOVER_FRACTION * solo_cap * 60.0
                or float(hos["duty_minutes"]) > LAYOVER_FRACTION * duty_cap * 60.0
            ):
                drive_pct = int(float(hos["drive_minutes"]) / (solo_cap * 60.0) * 100)
                duty_pct = int(float(hos["duty_minutes"]) / (duty_cap * 60.0) * 100)
                findings.append(Exception_(
                    severity="INFO", code="LAYOVER_SUGGESTED", route_id=r.route_id,
                    message=(
                        f"{r.route_id} is near HOS limits: "
                        f"{float(hos['drive_minutes'])/60:.1f}h driving "
                        f"({drive_pct}% of {solo_cap:.0f}h) and "
                        f"{r.total_minutes/60:.1f}h duty "
                        f"({duty_pct}% of {duty_cap:.0f}h)."
                    )))
        elif is_paired:
            # Surface an INFO note so dispatcher sees the route is operating
            # under the team cap (transparency for audit / cost downstream).
            findings.append(Exception_(
                severity="INFO", code="PAIRED_DRIVER_ROUTE", route_id=r.route_id,
                message=f"{r.route_id} runs as a paired-driver / sleeper-team "
                        f"route ({r.total_minutes/60:.1f}h, {paired_cap_hours:.0f}h cap)"))

        # 13. STORE_TRAILER_LENGTH — per-store trailer-length compliance
        # (Aaron's 2026-06-05 workbook). Multi-stop routes use the LCV
        # relay cap; single-stop routes use the DSD cap. A trailer that
        # FAILS at any stop is a VIOLATION (cost recovery is on the
        # dispatcher: they must reassign that stop to a compatible
        # trailer, or rebuild the route with a smaller single).
        #
        # A consolidated doubles set (Fleet Operations 2026-07-01) is exempt: it only runs
        # the line-haul to the break yard and splits to singles for delivery, so
        # the store's combo-length cap applies to the delivery single (already
        # length-legal as a former single route), not to this line-haul set.
        if bundle.store_restrictions and trailer and not is_yard_break_set:
            is_dsd = len(r.stops) <= 1
            # Operating policy: a set of 40s may serve a pup-drop
            # store when every other stop comes first and the pup is empty.
            restricted = pup_drop_codes(bundle)
            stop_codes = [s.location_code for s in r.stops]
            pup_drop_ok = is_pup_drop_set(r.trailer_config) and pup_drop_order_ok(stop_codes, restricted)
            pup_drop_used: list[str] = []
            for s in r.stops:
                loc = code_to_loc.get(s.location_code)
                if loc is None:
                    continue
                ok, why = trailer_allowed_for_stop(
                    r.trailer_config, loc, route_is_dsd=is_dsd, pup_drop_ok=pup_drop_ok,
                )
                if ok and pup_drop_ok and s.location_code in restricted:
                    capped, _ = trailer_allowed_for_stop(
                        r.trailer_config, loc, route_is_dsd=is_dsd,
                    )
                    if not capped:
                        pup_drop_used.append(s.location_code)
                if not ok:
                    if (
                        s.location_code in restricted and not is_dsd
                        and is_pup_drop_set(r.trailer_config)
                    ):
                        why = (
                            f"store {s.location_code} takes a set of 40s only when the pup is "
                            "emptied and left at a staging point first, so it has to be delivered "
                            "after every other stop on the route"
                        )
                    findings.append(Exception_(
                        severity="VIOLATION", code="STORE_TRAILER_LENGTH",
                        route_id=r.route_id,
                        location_code=s.location_code,
                        message=f"{r.route_id} on {r.trailer_config}: {why}",
                    ))
            if pup_drop_used:
                from .pup_drop import pup_drop_staging_stop

                staging_stop = pup_drop_staging_stop(r.trailer_config, stop_codes, restricted)
                where_text = f"at stop {staging_stop} where the pup empties out" if staging_stop else "where the pup empties out"
                findings.append(Exception_(
                    severity="INFO", code="PUP_DROP_SET", route_id=r.route_id,
                    location_code=pup_drop_used[0],
                    message=(
                        f"{r.route_id} runs a set of 40s to {', '.join(pup_drop_used)}, which take "
                        f"48/28 sets only otherwise: the pup is left {where_text} before the restricted "
                        "road, the lead carries "
                        f"{'these stores' if len(pup_drop_used) > 1 else 'this store'}'s freight "
                        "alone to the store, and the tractor returns to re-hook the empty pup "
                        "."
                    ),
                ))

        # 13b. STATE_COMBO_LENGTH — a trailer that is not legal in a state the
        # route traverses: a set whose pup is over the state limit (Fleet Operations
        # 2026-07-08: MT trailing pup max 40 ft; a 45/45 is not legal in CO), a
        # set other than the 48/28 in Colorado, or a
        # three-axle single in Colorado. Applies to
        # every combo, including a consolidated set, whose line-haul runs
        # through the state to the yard.
        if not state_combo_legal(r.trailer_config, r.states_traversed or []):
            axle_states = three_axle_blocked_states(r.trailer_config, r.states_traversed or [])
            set_states = only_set_blocked_states(r.trailer_config, r.states_traversed or [])
            if axle_states:
                reason = (
                    f"Acme does not send three-axle trailers to {', '.join(axle_states)} "
                    "; use a two-axle single or a legal set"
                )
            elif set_states:
                reason = (
                    f"{', '.join(set_states)} takes no set but the {only_sets_text(set_states[0])} "
                    "; use that set or singles"
                )
            else:
                reason = (
                    f"this set is not legal in {', '.join(r.states_traversed or []) or 'a traversed state'} "
                    "(pup length over the state limit; MT trailing pup maximum "
                    "40 ft; 45+45 is blocked in MT and CO)"
                )
            findings.append(Exception_(
                severity="VIOLATION", code="STATE_COMBO_LENGTH",
                route_id=r.route_id,
                message=f"{r.route_id} on {r.trailer_config}: {reason}",
            ))

        # 13c. Sourced jurisdiction permit screens that can be evaluated from
        # the current route shape. Route.states_traversed currently contains
        # delivery-stop states, not every transit state; include the known depot
        # state but do not pretend this is full path certification.
        if bundle.jurisdiction_rules is not None:
            seen_rule_ids: set[str] = set()
            known_route_states = set(r.states_traversed or [])
            if depot is not None:
                known_route_states.add(depot.state)
            for state in sorted(known_route_states):
                for rule in applicable_jurisdiction_rules(
                    bundle.jurisdiction_rules, state, r.trailer_config
                ):
                    if rule.rule_id in seen_rule_ids or not permit_rule_is_triggered(
                        rule, r.trailer_config
                    ):
                        continue
                    seen_rule_ids.add(rule.rule_id)
                    source = bundle.jurisdiction_rules.sources[rule.source_ids[0]]
                    state_context = (
                        f"Origin-state screen: this route starts at the SLC DC in {state}."
                        if depot is not None
                        and state == depot.state
                        and state not in set(r.states_traversed or [])
                        else f"Known-route-state screen: {state}."
                    )
                    findings.append(Exception_(
                        severity="WARNING",
                        code="JURISDICTION_PERMIT_REQUIRED",
                        route_id=r.route_id,
                        message=(
                            f"{r.route_id} {state_context} [{rule.rule_id}] "
                            f"{rule.description} Verify the full transit path and "
                            f"permit before dispatch. Source: {source.authority} - "
                            f"{source.url}"
                        ),
                    ))

    # ── Aggregate findings across all routes ───────────────────────────

    # Operating policy: Denver has 25 multi-temp trailers a
    # night, and a route carrying Frozen with Fresh needs one.
    multi_temp_limit = getattr(bundle, "multi_temp_trailer_limit", None)
    if multi_temp_limit is not None:
        multi_temp_routes = sum(
            _MULTI_TEMP_GROUPS <= {line.temperature_group for stop in r.stops for line in stop.orders}
            for r in routes
        )
        if multi_temp_routes > multi_temp_limit:
            findings.append(Exception_(
                severity="VIOLATION",
                code="MULTI_TEMP_TRAILERS_EXCEEDED",
                location_code=dc_profile.dc_code,
                message=(
                    f"{multi_temp_routes} routes carry Frozen with Fresh and need a "
                    f"multi-temp trailer, but {dc_profile.label} has {multi_temp_limit} "
                    "a night. Plan the Frozen board in the day "
                    "(Frozen or Grocery + Frozen) and Fresh on its own, or accept this "
                    "only if more multi-temp trailers are arranged."
                ),
            ))

    # Explicit yard/config counts are authoritative. Omitted entries remain
    # unconstrained so a dispatcher can enter Butte without inventing Sundries
    # inventory (or vice versa).
    if yard_equipment is not None:
        required: Counter[tuple[str, str]] = Counter(
            (route.break_yard, route.trailer_config)
            for route in routes
            if route.consolidated_set and route.break_yard
        )
        for (yard, trailer_config), used in sorted(required.items()):
            if yard not in yard_equipment or trailer_config not in yard_equipment[yard]:
                continue
            available = max(0, int(yard_equipment[yard][trailer_config]))
            if used > available:
                findings.append(Exception_(
                    severity="VIOLATION",
                    code="YARD_EQUIPMENT_INSUFFICIENT",
                    location_code=yard,
                    message=(
                        f"{yard} requires {used} {trailer_config} set(s), but the "
                        f"session equipment snapshot provides {available}. Add "
                        "equipment, choose another legal set, or leave overflow as singles."
                    ),
                ))

    # 14. DAILY_CAPACITY — per-day driver/trailer cap check (Aaron 2026-
    # 06-05 Driver Schedule). Emitted as WARNING (NOT VIOLATION) so the
    # solver still produces a plan; dispatcher sees "you need 6 Frozen
    # doubles but Tuesday's schedule only has 2" and decides what to do
    # (call in more drivers, defer some shipments, etc.).
    if bundle.daily_profiles and routes:
        day_code = (plan_day_of_week or "").strip().upper()[:3] or None
        if day_code is None:
            # Auto-detect from the route IDs / order dates upstream if
            # available. Without an explicit signal we just pick the
            # first profile (most common case for the demo: dispatcher
            # uploads a one-day-at-a-time schedule).
            day_code = bundle.daily_profiles[0].day_of_week
        profile = bundle.profile_for(day_code)
        if profile is not None:
            # The real schedule's sparse Single column does not reconcile to
            # the customer's routed answer, while several legitimate timed
            # rows intentionally omit shape. Validate total departures per
            # block and leave exact shape to wave assignment when specified.
            buckets: Counter[str] = Counter()
            for r in routes:
                temp = r.temperature_group
                if temp == "AMBIENT":
                    block = "GROCERY"
                elif temp == "FREEZER_0F" or "FREEZER" in temp:
                    block = "FROZEN"
                else:
                    block = "FRESH"
                buckets[block] += 1
            for block in ("FRESH", "FROZEN", "GROCERY"):
                used = buckets.get(block, 0)
                cap = sum(
                    slot.scheduled_units
                    for slot in profile.slots
                    if slot.temp_group == block
                )
                if used > cap:
                    findings.append(Exception_(
                        severity="WARNING", code="DAILY_CAPACITY_EXCEEDED",
                        location_code=f"DAY:{day_code}/TEMP:{block}",
                        message=(
                            f"Plan needs {used} {block.title()} departure(s) on "
                            f"{day_code}, but the driver schedule has only "
                            f"{cap} scheduled — short {used - cap}."
                        ),
                    ))

    # 15. Store pairs Acme routes apart or together (2026-10-12).
    findings.extend(route_pair_findings(
        routes, rules_of(bundle),
        lambda severity, code, route_id, message: Exception_(
            severity=severity, code=code, route_id=route_id, message=message,
        ),
    ))

    return findings
