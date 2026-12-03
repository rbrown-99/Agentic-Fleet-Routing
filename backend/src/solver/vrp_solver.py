"""OR-Tools VRP solver for Acme routing.

Approach
--------
Open commodity mixing uses one shared VRP. The optional legacy bulkhead policy
builds independent VRPs for compatible temperature groups:

  * Nodes        : the DC (depot) + every store with demand in this temp group.
                   Each store appears once with aggregated demand
                   (weight + cube summed across all orders to that store of
                    matching temp group).
  * Vehicles     : a generous fleet built from the constraints workbook. We provide
                   several vehicles per trailer config so the solver can pick the
                   cheapest mix. Unused vehicles cost nothing.
    * Capacities   : nominal trailer limits plus conditional hard constraints for
                                     state payload caps and the exact cube degradation at the
                                     vehicle's final stop count. Time windows enforced.
  * Cost         : config-aware CPM per mile (doubles cost +$0.10/mi over
                   singles) on the loaded miles, plus a per-dispatch yard pay,
                   so the cheapest plan consolidates an area onto the fewest,
                   largest trailers/sets. Short/local routes are re-priced
                   hourly post-solve. See cost_model.py for the full rate card.

OR-Tools is then called with PARALLEL_CHEAPEST_INSERTION + GUIDED_LOCAL_SEARCH.
The result is converted into Pydantic Route objects.
"""
from __future__ import annotations

import logging
import math
import time as _time
from collections import Counter, defaultdict
from datetime import date
from itertools import permutations
from types import SimpleNamespace
from typing import Iterable

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from ..models import (
    ConstraintBundle,
    CostBreakdown,
    CostLine,
    Exception_,
    Location,
    MultiTempDelivery,
    NaiveBaseline,
    OptimizationResult,
    Order,
    OversizeSetOpportunity,
    Route,
    RouteDepot,
    RouteStop,
    SplitFinding,
    StopOrderLine,
    TrailerConfig,
    YardLinehaulOpportunity,
)
from ..parser.orders_parser import aggregate_demand
from ..models.route import RELAY_OPERATING_POLICY_VERSION
from .constraint_encoder import (
    ALLOWED_TEMP_COMBOS,
    COMBO_FREEZER_AMBIENT,
    combine_compatible_demands,
    effective_weight_capacity,
    is_combo_temp,
    is_frozen_only,
    is_pup_drop_set,
    largest_legal_combo,
    mixed_temperature_label,
    relevant_restrictions,
    route_stop_cap,
    state_combo_legal,
    three_axle_blocked_states,
    trailer_allowed_for_stop,
    trailer_lengths_ft,
)
from .cost_matrix import CostMatrix
from .commodity_rules import (
    FROZEN,
    DIST_MAIL,
    RULE_SOURCE as DIST_MAIL_RULE_SOURCE,
    kinds_of,
    line_kind,
    mixes_dist_mail_and_frozen,
    no_frozen_codes,
    order_kind,
    split_frozen_from_dist_mail,
)
from .cost_model import Rates, describe as describe_cost, effective_rates, is_short_haul, route_cost, route_cost_breakdown, route_drive_minutes
from .butte_corridors import (
    corridors_on, crosses_corridors, describe_crossings, has_crossing, keeps_to_interstate,
    split_groups, staging_extra, staging_minutes, staging_total,
)
from .hos import route_exceeds_solo_hos, route_layover_is_after_last_delivery, solo_hos_limits
from .highline import highline_codes, highline_pattern
from .store_layovers import layover_source, layover_stores_on_route, sorted_codes, store_phrase
from .frozen_pallets import FROZEN as FROZEN_TEMPERATURE, over_bulkhead_limit
from .route_weight_rule import apply_route_weight_rule, route_weight_limit, route_weight_rule
from .store_pairs import break_keys, broken_groups, node_rules, paired_codes, rules_of, separates_together
from .search_variants import SearchVariant
from .split_candidates import attempt_demands, closest_candidates
from . import far_route_topoff
from .far_route_topoff import top_off_far_routes
from .layover_pairs import consolidate_layover_pairs
from .naive_baseline import (
    _naive_baseline,
    _restore_line_commodities,
    compute_naive_baseline,
)
from .trailer_sizing import (
    _attach_cost_breakdowns,
    _enforce_state_combo_legality,
    _oversize_set_opportunities,
    _rightsize_trailers,
    _upsize_out_of_valley_sets,
    _upsize_out_of_valley_singles,
)
from .wave_and_equipment import (
    _assign_dispatch_slots,
    _assign_trailer_bodies,
    _assign_wave_slots,
    _dry_van_rank,
    _pick_run_day,
    _route_temperatures,
    _trailer_kind,
    refresh_trailer_body,
    select_primary_depot,
)
from ..dc_profiles import curfew_last_arrival_min, profile_for_bundle, service_minutes_for
from ..run_setup import order_commodity

log = logging.getLogger(__name__)


# Scaling factors: OR-Tools uses ints. Multiply floats then round.
DIST_SCALE = 100      # 0.01 mi resolution
TIME_SCALE = 1        # 1 minute
WEIGHT_SCALE = 1      # 1 lb
CUBE_SCALE = 1        # 1 cube
COST_SCALE = 100      # integer cents — the solver minimizes true operating $$
SERVICE_TIME_MIN = 30 # SLC minutes per stop; other DCs read service_minutes_for(bundle)
DEPOT_OPEN_MIN = 0    # 00:00
DEPOT_CLOSE_MIN = 24 * 60 - 1
# Operating policy: Frozen with perishable needs a multi-temp trailer.
MULTI_TEMP_GROUPS = frozenset({"FREEZER_0F", "COOLER_34_38F"})
# Operating policy: 4 loads per hour once the listed dock slots run out.
OVERFLOW_DISPATCH_GAP_MIN = 15

# Cost-as-the-driver consolidation knobs.
#   The real per-mile economics now live in cost_model.Rates (Fleet Operations
#   2026-06-16): doubles cost MORE per mile than singles (+$0.10/mi), so there
#   is no synthetic "set discount" anymore. A set still wins on a long lane
#   because one tractor + one driver makes ONE round trip and earns ONE yard
#   pay where two singles make two — that falls straight out of the per-vehicle
#   CPM arc cost + the per-dispatch yard pay below.
#   SOLVER_MIN_SECONDS_PER_GROUP — floor on per-temperature-group search time
#     so a many-group solve (e.g. when cross-temp combos add 4-5 groups) can't
#     starve a group down to ~1s. The dominant consolidation win comes from the
#     PARALLEL_CHEAPEST_INSERTION first solution, so the default 3-group solve
#     still lands at ~5s/group (≈15s total) — unchanged latency.
SOLVER_MIN_SECONDS_PER_GROUP = 4
# Round-trip miles above which a route is treated as a "long haul". On a long
# lane the right-sizing pass will not down-size a SET/LCV onto a short single
# just because the load technically fits — the customer wants the larger
# trailer kept on long hauls (consolidation headroom), not a 30' on a 680-mi
# round trip. Short-haul / metro routes still right-size freely (Transportation Lead
# 2026-06-03 "stop near-empty 45+45s").
LONG_HAUL_MILES = 300
# Vehicles can run multi-day for far Montana/Wyoming hauls (HOS / 11-hr driver
# cap is enforced as a soft warning by route_validator, not as a hard solver
# constraint — otherwise no SLC→Kalispell round trip would be feasible).
ROUTE_MAX_MINUTES = 60 * 60   # 60h ceiling per route
# Delivery-window lateness penalty, in cents-per-minute-late, applied as a SOFT
# upper bound on each reachable stop's arrival time. This makes On-Time the #2
# constraint (after Cold Chain, which is hard via one-VRP-per-temp-group) and
# ahead of Layover (#3) and Length of haul (#4), per Fleet Operations' 2026-06-16
# priority order. At $50/min it dominates any per-mile / yard-pay saving a bad
# merge could earn, so the cost objective treats a meetable window as rigid —
# without the INVALID-model risk of a hard OR-Tools time window on multi-day
# hauls.
WINDOW_LATE_PENALTY_PER_MIN = 5000
# Penalty, in cents, for stores that ride together being put on different
# vehicles. $10 million: no saving a plan can
# earn outweighs it, so the pair stays together whenever any plan allows it.
PAIR_TOGETHER_PENALTY = 1_000_000_000
# One-way distance (miles from the DC to the farthest stop) at or beyond which
# the customer prefers running a set of doubles to a break yard and splitting to
# singles for delivery, rather than dispatching separate single routes (Fleet Operations
# Operations rule: "anything in excess of 120 miles one-way ... basically
# anywhere but the Utah stores"). Used only to surface the doubles-consolidation
# opportunity in the plan considerations and point at the Driver relays panel,
# which prices the exact doubles-vs-singles trade. It does not re-route the base
# plan.
DOUBLES_ONE_WAY_MILES = 120.0
# Great-circle -> road distance factor for the DC<->yard line-haul estimate used
# to split a consolidated set's cost into a doubles line-haul + singles delivery.
YARD_ROAD_FACTOR = 1.3
# Per-pair time budget (milliseconds) for the doubles-consolidation mini-solves.
# Each attempt re-optimises just the two routes' stops onto a set — a tiny
# problem whose PARALLEL_CHEAPEST_INSERTION first solution is already optimal —
# so a short budget keeps the pass from adding request latency (the whole solve
# must return well inside the front-door proxy timeout).
DOUBLES_MERGE_SOLVE_MS = 350
# Determinism (Fleet Operations 2026-07-02: plan should be reproducible run-to-run). The
# mini-solves stop after a FIXED number of improving solutions instead of on the
# wall clock, so a merge decision does not depend on how loaded the CPU was that
# second. Combined with the tiny problem size this keeps them fast and stable.
DOUBLES_MERGE_SOLUTION_LIMIT = 12
# Hard cap on how many mini-solves the consolidation pass runs per request, so a
# pathological fan-out of candidate pairs can never blow the request budget.
DOUBLES_MERGE_MAX_ATTEMPTS = 12
# HOS corridor repair can split several mixed routes independently, leaving
# same-temperature fragments that the base solve never sees together. After
# the doubles/yard passes, repack a small number of unsupported corridor groups.
CORRIDOR_REPACK_SOLVE_MS = 1500
CORRIDOR_REPACK_MAX_GROUPS = 4
# Operating policy: one store split across two routes when that
# drops a load. Each attempt is one corridor-repack-sized mini-solve.
# Operating policy: there is no limit on splits, relay and DSD
# loads may be split too, and the closest store is the one to split. The pass now
# also covers sets, packs a group whole before it splits a store, and tries the
# stores closest to the DC first (the Boise Valley lane joins when
# SPLIT_DROP_RELAY_LANES is turned on). Its mini-solves
# stop on a fixed number of improving solutions, never the clock (the time limit
# is only a safety bound), so a board gives the same plan every run; the counts
# below bound the time the pass can add to a request.
SPLIT_DROP_MAX_ATTEMPTS = 16
SPLIT_DROP_ATTEMPTS_PER_GROUP = 6
SPLIT_DROP_CANDIDATES_PER_GROUP = 3
SPLIT_DROP_SOLUTION_LIMIT = 60
SPLIT_DROP_SOLVE_MS = 10000
SPLIT_DROP_REPACK_FIRST = True
# Relay-lane loads (the Boise Valley lane and the Montana corridors) get the old
# pass only. Packing them whole can merge loads into a set that no relay turn or
# area driver covers, which the plan then splits into singles that bust the
# hours (the February 27 board, bulkhead policy, gained such a violation).
SPLIT_DROP_RELAY_LANES = False
# False runs the pass as it was before 2026-10-14: plain single-trailer groups
# and Montana loads only, the two largest stores split in halves, no whole
# re-pack, and four mini-solves of twelve solutions each.
SPLIT_DROP_CUSTOMER_RULE = True
# The corridor regroup splits a store the same way, this many stores to a group.
SPLIT_DROP_STORES_PER_GROUP = 2
# The direct-doubles staffing pass runs after every other pass and re-plans a set
# with no staffed driver as single trailers, one set at a time, so the singles it
# makes were never offered to the split pass: on the October 23 board a Colorado set
# became two singles, one route more than the plan had, where the legacy router's plan splits
# store 2625 across its three Colorado loads. When the staffing pass re-planned
# anything, the split pass runs again on the groups it touched, on single trailers
# only, and keeps a result that is cheaper counting layover estimates. False leaves the plan as the staffing pass made it.
SPLIT_DROP_AFTER_STAFFING = True
# A store is worth splitting when it fills at least this share of the group's
# largest trailer; smaller stores already pack well whole.
SPLIT_LUMP_SHARE = 0.25
# Customer policy: a split piece must be more than 70 cube.
SPLIT_MIN_CUBE = 70.0
# Whole order lines that leave one piece with more than this share of the
# store's cube split the largest line's cases instead.
SPLIT_DOMINANT_SHARE = 0.75
# Routes freed by the local-work split are offered to this many of the nearest
# local routes, with a hard cap on merge mini-solves per request (the 9/22
# Denver sessions free at most five routes, so five routes x three hosts).
LOCAL_ABSORB_MAX_HOSTS = 3
LOCAL_ABSORB_MAX_ATTEMPTS = 15
# Layover check. The base solve does not see driver
# hours, so a route that lays over after its last delivery costs the same as a
# same-day route. After the other passes, each layover route is re-solved alone
# and with its nearest same-temperature routes under a same-day 11/14 limit,
# and the same-day plan is kept only when it is cheaper than the current routes
# plus their layover estimate (cost_model.Rates.layover_charge). Set
# LAYOVER_CHECK_ENABLED = False to return to ignoring layover cost.
LAYOVER_CHECK_ENABLED = True
LAYOVER_CHECK_SOLVE_MS = 1000
LAYOVER_CHECK_MAX_ROUTES = 12
LAYOVER_CHECK_NEIGHBOURS = 3
LAYOVER_CHECK_MIN_SAVING_USD = 1.0
# Butte shift check: every relay-eligible
# Montana store can be delivered from the Butte yard and back in one shift with
# proper sequencing, so an intact Butte load whose delivery turn cannot is a
# grouping to fix, not a plan to release. Such a load is re-solved alone and
# with its nearest Montana routes of the same temperature, with the 11/14 limit
# measured on the yard -> stores -> yard turn. The cheapest regrouping that
# carries the same freight on time is kept even when it costs more, because the
# current grouping cannot run. Set BUTTE_SHIFT_CHECK_ENABLED = False to return
# to flagging the turn in the relay plan only.
BUTTE_SHIFT_CHECK_ENABLED = True
BUTTE_SHIFT_CHECK_SOLVE_MS = 1500
BUTTE_SHIFT_CHECK_MAX_ROUTES = 8
BUTTE_SHIFT_CHECK_NEIGHBOURS = 2
BUTTE_SHIFT_EXACT_ORDER_MAX_STOPS = 7
# Montana corridors: a
# set of doubles stays on the interstates, I-15 and I-90, in Montana (a 40/40
# and, in production configuration, a 48/28; a single trailer takes the shortest road), so
# between Montana stores in different corridors out of Butte it drives back
# through the yard (solver.butte_corridors). The relay plan and the Butte shift
# check price that.
# After the other passes, a Butte relay set whose
# Butte turn is CORRIDOR_DETOUR_MIN_MILES or more longer for it is re-solved
# alone, with nearby Montana routes and with every route in its corridors: as
# one group, by corridor, and by corridor with one store split across two routes
#. A regrouping is kept when it needs no more routes of each kind (set
# or single, relay or direct), carries the same freight on time, adds no
# blocker, keeps every Butte turn inside one shift and costs no more counting
# the detour and the staging breaks of a set of 40s. Charging the
# detour on set arcs in the base solve was tried and cost the October 5 board
# one or two routes.
# in fleet operating policy Acme said it does not route stores such as 33 with
# Missoula or Polson, 614 with 2106 or 18, or 4008 with 3269 and 1646. When no
# regrouping costs no more, CORRIDOR_REGROUP_FORCE splits the set by corridor
# anyway, even with another route; the plan says what that cost. Set it to
# False to keep a crossing set whenever splitting it costs more.
# Set CORRIDOR_REGROUP_ENABLED = False to keep the pricing only.
CORRIDOR_REGROUP_ENABLED = True
CORRIDOR_REGROUP_FORCE = True
CORRIDOR_REGROUP_SOLVE_MS = 1500
CORRIDOR_REGROUP_MAX_ROUTES = 6
CORRIDOR_REGROUP_NEIGHBOURS = 4
CORRIDOR_REGROUP_CLUSTER_MAX = 8
CORRIDOR_REGROUP_TOLERANCE_USD = 0.5
# A set whose Butte turn is less than this much longer for going back through
# the yard is not treated as crossing corridors (where the truck road passes
# Butte anyway or nearly so, as Legacy Router paired in fleet operating policy). The October 5
# case Acme raised, Deer Lodge with Great Falls, is 49 miles. Dillon, which
# this threshold once kept with Billings (about 1 mile), now rides any corridor
# like Butte's own stores.
CORRIDOR_DETOUR_MIN_MILES = 20.0
# Provisional: a Wyoming load may also deliver Billings stores, as
# the legacy router's October 5 plan did, when every delivery finishes inside hours.
# Off until Acme confirms it: on the replays the solve never built that
# load on the October 5 board, and allowing it cost the June 4 board a route.
WYOMING_BILLINGS_PAIRING = False
# Minutes are held in tenths so the same-day limit agrees with the validator's
# one-minute tolerance after per-leg rounding.
HOS_SCALE = 10
# Margin under a solo limit for the delivery-hours dimensions: the plan's clock rounds each leg to a minute.
HOS_MARGIN_MINUTES = 5
# How far over a trailer's cube rating we are willing to PROPOSE (never apply
# on our own) collapsing a split store onto one set. Store 183 sits 1.3% over a
# 48/28, which Fleet Operations called "slight" and worth an approval prompt.
OVERSIZE_SET_TOLERANCE_PCT = 0.05
# Base solve determinism (Fleet Operations 2026-07-02): stop the main GLS after a fixed
# number of improving solutions rather than on the wall clock, so the same batch
# yields the same plan run-to-run. The 8-second per-group ceiling gives slower
# cloud CPU enough time to reach the fixed stop; it remains a safety bound for
# pathologically large inputs. Corpus benchmarking found 160 preserves the
# nine-double 2/27 plan, while 150 drops a set and 200 can hit the old 4-second
# ceiling before reaching its fixed stop.
BASE_SOLVE_SOLUTION_LIMIT = 160
# The wall clock must never be what stops the base solve, or the plan depends on
# how loaded the machine was. A big temperature group needs roughly 17s to reach
# the 160-solution bound, and the old 8s floor cut it mid-search: the 6/04 board
# returned 44, 45 or 46 routes depending on load. Solves still end on the
# solution bound well inside this, so it costs no time on a normal board.
BASE_SOLVE_MIN_TIME_LIMIT_SECONDS = 30
# A Thorough search runs several solves at once, so each gets more room before
# the wall clock could stop it (it still ends on the solution bound first).
BASE_SOLVE_VARIANT_TIME_LIMIT_SECONDS = 60
# Nearest store first: SLC drivers deliver the closest
# store first and work outward, so the last delivery happens as early as
# possible in the duty day. Drive time is direction-neutral, so the solver
# returns either direction; a route that starts with its farthest store is run
# the other way when that keeps every window it met and adds no more than the
# tolerance below in drive time. DC-profile routes with dispatch windows
# (Denver) keep the solver's order.
NEAREST_FIRST_ENABLED = True
NEAREST_FIRST_MIN_GAIN_MINUTES = 5.0
NEAREST_FIRST_DRIVE_TOLERANCE_PCT = 0.01
NEAREST_FIRST_DRIVE_TOLERANCE_MINUTES = 5.0

# Operating policy: on a load that mixes Highline and other
# stores the driver delivers the others before the first layover, so a route is
# re-sequenced to deliver them first. Past this many orders to try (a route of
# eight or nine stops can reach it) the stops keep their relative order.
HIGHLINE_ORDER_MAX_CANDIDATES = 5040
# Orders tried against the hours check, cheapest first, before the route is left as it is.
HIGHLINE_ORDER_MAX_LEGAL_CHECKS = 200


def _highline_first_order(
    order: list[int],
    highline: set[int],
    walk,
    close_of,
    by_drive: bool,
    legal=None,
):
    """The cheapest order that delivers every non-Highline stop before the first
    Highline one, as (order, miles, minutes, drive minutes, arrivals).

    None when ``order`` already does, when the route is not a mix, or when no
    such order keeps every window the current one meets and passes ``legal``.
    ``walk`` maps a stop order to its (miles, minutes, drive minutes, arrivals);
    ``close_of`` gives a stop's window close; ``by_drive`` prices on drive minutes
    instead of miles; ``legal(order, walked)`` says whether the route may run in
    an order (the hours check), and is asked cheapest order first.
    """
    others = [node for node in order if node not in highline]
    stores = [node for node in order if node in highline]
    if not others or not stores:
        return None
    first = next(index for index, node in enumerate(order) if node in highline)
    if all(node in highline for node in order[first:]):
        return None
    arrivals = walk(order)[3]
    met = {node for node, arrival in zip(order, arrivals) if arrival <= close_of(node)}
    if math.factorial(len(others)) * math.factorial(len(stores)) <= HIGHLINE_ORDER_MAX_CANDIDATES:
        candidates: Iterable[tuple[int, ...]] = (
            ahead + behind for ahead in permutations(others) for behind in permutations(stores)
        )
    else:
        candidates = [tuple(others) + tuple(stores)]
    priced = []
    for number, candidate in enumerate(candidates):
        walked = walk(list(candidate))
        if any(
            arrival > close_of(node)
            for node, arrival in zip(candidate, walked[3]) if node in met
        ):
            continue
        priced.append((walked[2] if by_drive else walked[0], number, list(candidate), walked))
    priced.sort(key=lambda item: (item[0], item[1]))
    for _price, _number, candidate, walked in priced[:HIGHLINE_ORDER_MAX_LEGAL_CHECKS]:
        if legal is None or legal(candidate, walked):
            return candidate, *walked
    return None


def _minutes_from_midnight(t) -> int:
    return int(t.hour) * 60 + int(t.minute)


def _clock(minutes: float) -> str:
    """HH:MM for minutes after dispatch-day midnight; next day gets a +1."""
    total = int(round(minutes))
    days, remainder = divmod(total, 24 * 60)
    text = f"{remainder // 60:02d}:{remainder % 60:02d}"
    return f"{text} (+{days})" if days else text


def _build_vehicle_fleet(
    bundle: ConstraintBundle,
    n_locations_with_demand: int,
    *,
    total_cube: float = 0.0,
    total_weight_lbs: float = 0.0,
    excluded_configs: set[str] | None = None,
    frozen_only_load: tuple[int, float, float] | None = None,
    express_load: tuple[int, float, float] | None = None,
) -> list[dict]:
    """Return a flat list of vehicle dicts (capacity-rich for the solver).

    excluded_configs : trailer configs to drop entirely (e.g. weather override).
    frozen_only_load : (stops, cube, weight) of the Frozen-only deliveries. A
        trailer with a higher Frozen-only stop cap gets extra
        vehicles at that cap, which the solve restricts to Frozen-only stops.
        When every delivery is Frozen-only, the whole fleet takes that cap
        instead: a second, lower-cap pool only steers the search away from
        fuller routes (9/22 Frozen: 9 routes with two pools, 8 with one).
    """
    excluded = excluded_configs or set()
    fleet: list[dict] = []
    dm_rule = profile_for_bundle(bundle).express_rule
    dm_config = dm_rule.trailer_config if dm_rule is not None else None
    non_dm_count = sum(1 for t in bundle.trailer_types if t.trailer_config != dm_config)
    all_frozen_only = bool(frozen_only_load) and frozen_only_load[0] >= n_locations_with_demand
    # Enough vehicles per config that this config ALONE could carry the group.
    # Stops are not the only binding resource: a single-temperature grocery day
    # can be a handful of very large drops, so a stop-count bound alone leaves
    # the group short of capacity and the solve comes back INFEASIBLE, which
    # used to make the freight vanish from the plan (2026-08-14).
    for trailer in bundle.trailer_types:
        if trailer.trailer_config in excluded:
            continue
        if dm_config and trailer.trailer_config == dm_config:
            continue
        frozen_cap = trailer.frozen_only_max_stops or 0
        route_cap = frozen_cap if all_frozen_only and frozen_cap > trailer.max_stops else trailer.max_stops
        per_truck_stops = max(1, route_cap)
        n = max(2, math.ceil(n_locations_with_demand / per_truck_stops) + 2)
        if total_cube > 0 and trailer.max_cube_1stop > 0:
            n = max(n, math.ceil(total_cube / trailer.max_cube_1stop) + 1)
        if total_weight_lbs > 0 and trailer.max_weight_lbs > 0:
            n = max(n, math.ceil(total_weight_lbs / trailer.max_weight_lbs) + 1)
        if non_dm_count == 1:
            # A single-config fleet has no other trailer type to absorb
            # bin-packing loss (15,000 lb store drops against a 42,000 lb cap),
            # so allow one truck per demand node. Unused vehicles cost nothing.
            n = max(n, n_locations_with_demand + 1)
        for k in range(n):
            # The base dimension uses the single-stop cap; conditional
            # constraints in _solve_one_temp_group tighten it to the exact
            # degradation cap once the vehicle's final stop count is known.
            fleet.append({
                "vehicle_id": f"{trailer.trailer_config}-{k+1:02d}",
                "trailer_config": trailer.trailer_config,
                "max_weight_lbs": trailer.max_weight_lbs,
                "max_cube_worst_case": trailer.max_cube_1stop,
                "max_stops": route_cap,
            })
        if (
            not all_frozen_only
            and frozen_only_load
            and frozen_cap > trailer.max_stops
            and frozen_only_load[0] > trailer.max_stops
        ):
            frozen_stops, frozen_cube, frozen_weight = frozen_only_load
            n = max(2, math.ceil(frozen_stops / frozen_cap) + 2)
            if frozen_cube > 0:
                n = max(n, math.ceil(frozen_cube / trailer.max_cube_1stop) + 1)
            if frozen_weight > 0:
                n = max(n, math.ceil(frozen_weight / trailer.max_weight_lbs) + 1)
            for k in range(n):
                fleet.append({
                    "vehicle_id": f"{trailer.trailer_config}-FZ{k+1:02d}",
                    "trailer_config": trailer.trailer_config,
                    "max_weight_lbs": trailer.max_weight_lbs,
                    "max_cube_worst_case": trailer.max_cube_1stop,
                    "max_stops": frozen_cap,
                    "frozen_only": True,
                })
    if dm_rule is not None and dm_config not in excluded and express_load and express_load[0] > 0:
        dm_stops, dm_cube, dm_weight = express_load
        n_dm = max(
            2,
            dm_stops + 1,
            math.ceil(dm_cube / max(1.0, dm_rule.max_cube)) + 1,
            math.ceil(dm_weight / max(1.0, dm_rule.max_weight_lbs)) + 1,
        )
        for k in range(n_dm):
            fleet.append({
                "vehicle_id": f"{dm_rule.trailer_config}-{k+1:02d}",
                "trailer_config": dm_rule.trailer_config,
                "max_weight_lbs": dm_rule.max_weight_lbs,
                "max_cube_worst_case": dm_rule.max_cube,
                "max_stops": dm_rule.max_stops,
                "express_only": True,
            })
    return fleet


def _largest_trailer_for_store(location: Location, bundle: ConstraintBundle) -> tuple[float, float]:
    """Biggest (cube, weight) a single trailer can bring to this store.

    Honours the store's own length cap, so a store that can only receive a 34'
    is split into 34'-sized deliveries rather than sets it cannot take.
    """
    dm_rule = profile_for_bundle(bundle).express_rule
    if dm_rule is not None and location.location_code in dm_rule.accounts and getattr(bundle, "routing_session", None):
        return float(dm_rule.max_cube), float(dm_rule.max_weight_lbs)
    best_cube = best_weight = 0.0
    for trailer in bundle.trailer_types:
        if dm_rule is not None and trailer.trailer_config == dm_rule.trailer_config:
            continue
        ok, _why = trailer_allowed_for_stop(
            trailer.trailer_config, location, route_is_dsd=True
        )
        if not ok or not state_combo_legal(trailer.trailer_config, [location.state]):
            continue
        degr = bundle.degradation_for(trailer.trailer_config)
        cube = degr.cube_for_stops(1) if degr else trailer.max_cube_1stop
        if cube > best_cube:
            best_cube, best_weight = float(cube), effective_weight_capacity(
                bundle, trailer, [location.state],
            )
    return best_cube, best_weight


def _split_oversized_demands(
    demands: list[dict],
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
) -> tuple[list[dict], list[str]]:
    """Split a store whose demand exceeds any legal trailer into several drops.

    Without this a single uncarryable store makes its whole temperature group
    INFEASIBLE, which used to take every other store in that group off the plan
    (2026-08-14: store 183 at 3,278 cube versus a 3,240 largest set). Chunks are
    even rather than fill-then-remainder so no chunk lands under the customer's
    70-cube floor.
    """
    out: list[dict] = []
    notes: list[str] = []
    for d in demands:
        location = locations_by_code.get(d["location_code"])
        if location is None:
            out.append(d)
            continue
        cap_cube, cap_weight = _largest_trailer_for_store(location, bundle)
        if cap_cube <= 0:
            out.append(d)
            continue
        n_cube = math.ceil(d["cube"] / cap_cube) if d["cube"] > cap_cube + 0.5 else 1
        n_weight = (
            math.ceil(d["weight_lbs"] / cap_weight)
            if cap_weight > 0 and d["weight_lbs"] > cap_weight + 1.0 else 1
        )
        n = max(n_cube, n_weight)
        if n <= 1:
            out.append(d)
            continue
        for i in range(n):
            chunk = dict(d)
            chunk["weight_lbs"] = d["weight_lbs"] / n
            chunk["cube"] = d["cube"] / n
            chunk["cases"] = int(d["cases"]) // n + (i < int(d["cases"]) % n)
            chunk["order_lines"] = [
                {**ln,
                 "weight_lbs": float(ln["weight_lbs"]) / n,
                 "cube": float(ln["cube"]) / n,
                 "cases": int(ln["cases"]) // n + (i < int(ln["cases"]) % n),
                 "pallets": None if ln.get("pallets") is None else float(ln["pallets"]) / n}
                for ln in d["order_lines"]
            ]
            chunk["split_index"] = i + 1
            chunk["split_of"] = n
            out.append(chunk)
        over = " and ".join(
            text for need, text in (
                (n_weight, f"{d['weight_lbs']:,.0f} lb against {cap_weight:,.0f}"),
                (n_cube, f"{d['cube']:,.0f} cube against {cap_cube:,.0f}"),
            ) if need > 1
        )
        notes.append(
            f"{d['location_code']} ({d['temperature_group']}) {over} on the largest "
            f"trailer it can receive; split across {n} deliveries"
        )
    return out, notes


def _split_lumpy_demands(
    demands: list[dict], bundle: ConstraintBundle,
) -> tuple[list[dict], set[str]]:
    """Offer the base solve a large store's freight in two pieces, so far trucks can be filled.

    Operating policy: Legacy Router fills far routes with parts of
    nearby stores, any store near a far route may be split to fill it, and a piece is
    more than 70 cube. A store that holds about half a trailer or more packs badly
    whole (two such stores never share a truck), so the solve is given its order lines
    in two pieces, whole lines first as ``_halve_demand`` deals them. Pieces that end up
    on one truck are one delivery again when the route is read back, so nothing is
    split unless it pays. A store a pair rule names is never split. Returns the demands
    and the stores that were offered in pieces.
    """
    profile = profile_for_bundle(bundle)
    rule = profile.fill_split_rule
    if rule is None:
        return demands, set()
    dm_accounts = profile.express_rule.accounts if profile.express_rule is not None else frozenset()
    largest = max(
        (
            trailer.max_cube_1stop for trailer in bundle.trailer_types
            if not (profile.express_rule and trailer.trailer_config == profile.express_rule.trailer_config)
        ),
        default=0.0,
    )
    if largest <= 0:
        return demands, set()
    floor = rule.lump_share * largest
    named = paired_codes(rules_of(bundle)) | dm_accounts
    out: list[dict] = []
    offered: set[str] = set()
    for demand in demands:
        if demand.get("split_of") or demand["cube"] < floor or demand["location_code"] in named:
            out.append(demand)
            continue
        pieces = _halve_demand(demand)
        if pieces is None:
            out.append(demand)
            continue
        out.extend(pieces)
        offered.add(demand["location_code"])
    return out, offered


def _plan_key(routes: list[Route]) -> tuple[int, float]:
    """How two plans for the same freight compare: stops that miss a window first, then cost."""
    late = sum(1 for route in routes for stop in route.stops if not stop.on_time)
    return late, round(sum(route.estimated_cost_usd for route in routes), 2)


def _demands_of_lines(stops: Iterable[RouteStop], *, frozen: bool) -> list[dict]:
    """Demands, one per store, of only the Frozen lines on these stops, or of only the rest."""
    demands: list[dict] = []
    for stop in stops:
        lines = [
            line for line in stop.orders if (line.temperature_group == FROZEN_TEMPERATURE) == frozen
        ]
        if not lines:
            continue
        demands.append({
            "location_code": stop.location_code,
            "weight_lbs": sum(float(line.weight_lbs) for line in lines),
            "cube": sum(float(line.cube) for line in lines),
            "order_ids": list(dict.fromkeys(line.order_id for line in lines)),
            "order_lines": [line.model_dump() for line in lines],
            "is_crossdock": any(line.is_crossdock for line in lines),
            "cross_dock_for": list(dict.fromkeys(
                line.cross_dock_for for line in lines if line.cross_dock_for
            )),
        })
    return demands


def _split_frozen_overload(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    plan_date: date | None = None,
) -> dict:
    """Run the Frozen on its own trailers where a route carries more of it than a bulkhead allows.

    Operating policy: a bulkhead can only be placed with 22 Frozen pallets or
    fewer on a trailer; a load with 23 or more runs as a Frozen-only trailer. A route that carries
    Frozen with Grocery or Fresh past that is re-planned as its Frozen lines alone (Frozen-only
    trailers, which take the higher stop cap) and its other lines alone. The change is kept only
    when both plan cleanly with every stop on time and every line carried once, so a route that
    cannot be split this way is left for the validator to flag. Mutates ``routes`` in place.
    """
    limit = profile_for_bundle(bundle).frozen_bulkhead_pallets
    summary = {"routes_split": 0, "routes_added": 0}
    if limit is None:
        return summary
    for route in [route for route in routes if over_bulkhead_limit(route, limit)]:
        frozen_demands = _demands_of_lines(route.stops, frozen=True)
        other_demands = _demands_of_lines(route.stops, frozen=False)
        rebuilt: list[Route] = []
        for demands in (frozen_demands, other_demands):
            built, findings, status = _solve_one_temp_group(
                route.temperature_group, depot_location, locations_by_code, demands, matrix, bundle, 1,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                time_limit_ms=CORRIDOR_REPACK_SOLVE_MS,
                plan_date=plan_date,
            )
            if status != "OK" or findings or not built or any(
                not stop.on_time for rebuilt_route in built for stop in rebuilt_route.stops
            ):
                rebuilt = []
                break
            rebuilt.extend(built)
        carried = sorted(
            (line.order_id, round(line.cube, 3))
            for rebuilt_route in rebuilt for stop in rebuilt_route.stops for line in stop.orders
        )
        before = sorted(
            (line.order_id, round(line.cube, 3)) for stop in route.stops for line in stop.orders
        )
        if not rebuilt or carried != before or any(
            over_bulkhead_limit(rebuilt_route, limit) for rebuilt_route in rebuilt
        ):
            continue
        position = routes.index(route)
        routes[position:position + 1] = rebuilt
        summary["routes_split"] += 1
        summary["routes_added"] += len(rebuilt) - 1
    return summary


def _split_frozen_nose_layover(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    plan_date: date | None = None,
) -> dict:
    """Split Frozen off a non-layover route when Frozen-nose return stops would force a layover."""
    profile = profile_for_bundle(bundle)
    summary = {"routes_split": 0, "routes_added": 0}
    if not profile.frozen_nose_return_stops:
        return summary
    from .frozen_nose import assess_frozen_nose

    layover_codes = set(getattr(bundle, "layover_stores", None) or ())
    for route in list(routes):
        if any(s.location_code in layover_codes for s in route.stops):
            continue
        nose = assess_frozen_nose(
            route, depot_location, locations_by_code, matrix=matrix, service_minutes=profile.service_minutes,
        )
        if nose is None or not nose.extra_stops or not nose.forces_layover():
            continue
        frozen_demands = _demands_of_lines(route.stops, frozen=True)
        other_demands = _demands_of_lines(route.stops, frozen=False)
        if not frozen_demands or not other_demands:
            continue
        rebuilt: list[Route] = []
        for demands in (frozen_demands, other_demands):
            built, findings, status = _solve_one_temp_group(
                route.temperature_group, depot_location, locations_by_code, demands, matrix, bundle, 1,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                time_limit_ms=CORRIDOR_REPACK_SOLVE_MS,
                plan_date=plan_date,
            )
            if status != "OK" or findings or not built or any(
                not stop.on_time for rebuilt_route in built for stop in rebuilt_route.stops
            ):
                rebuilt = []
                break
            rebuilt.extend(built)
        carried = sorted(
            (line.order_id, round(line.cube, 3))
            for rebuilt_route in rebuilt for stop in rebuilt_route.stops for line in stop.orders
        )
        before = sorted(
            (line.order_id, round(line.cube, 3)) for stop in route.stops for line in stop.orders
        )
        if not rebuilt or carried != before:
            continue
        position = routes.index(route)
        routes[position:position + 1] = rebuilt
        summary["routes_split"] += 1
        summary["routes_added"] += len(rebuilt) - 1
    return summary


def _index_nodes(manager) -> list[int]:
    """The node each solver index stands for. OR-Tools gives every vehicle its own start and end index; both are the depot."""
    return [manager.IndexToNode(index) for index in range(manager.GetNumberOfIndices())]


def _matrix_by_index(index_nodes: list[int], table: list[list[int]]) -> list[list[int]]:
    """A node-by-node table of ints as the index-by-index matrix ``RegisterTransitMatrix`` takes.

    OR-Tools asks for an arc's time or cost tens of millions of times in one solve. A matrix it holds itself answers
    without leaving C++; a Python callback gave the same numbers and took most of a solve's time (the plan is the same).
    """
    rows = [table[node] for node in index_nodes]
    return [[int(row[node]) for node in index_nodes] for row in rows]


def _group_fits_one_vehicle(
    nodes: list[int],
    node_allowed: dict[int, list[int]],
    node_weights: list[int],
    node_cubes: list[int],
    weight_caps: list[int],
    cube_caps: list[int],
    stop_caps: list[int],
) -> bool:
    """Whether some vehicle is legal at every node and has room for all of them.

    A necessary condition for the nodes to share a vehicle in this solve, read
    from the same equipment, weight, cube and stop limits the model enforces.
    """
    shared = set(node_allowed[nodes[0]]).intersection(*(node_allowed[node] for node in nodes[1:]))
    weight = sum(node_weights[node] for node in nodes)
    cube = sum(node_cubes[node] for node in nodes)
    return any(
        weight <= weight_caps[vehicle]
        and cube <= cube_caps[vehicle]
        and len(nodes) <= stop_caps[vehicle]
        for vehicle in shared
    )


def _solve_one_temp_group(
    temp_group: str,
    depot_location: Location,
    locations: dict[str, Location],
    demands: list[dict],          # list of aggregated demand dicts
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    solver_seconds: int,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    extra_excluded_configs: set[str] | None = None,
    time_limit_ms: int | None = None,
    plan_date: date | None = None,
    same_day_hos: tuple[float, float] | None = None,
    yard_leg_hos: tuple[str, float, float] | None = None,
    honor_store_pairs: bool = True,
    solution_limit: int | None = None,
    pair_probe: dict | None = None,
    search_variant: SearchVariant | None = None,
) -> tuple[list[Route], list[Exception_], str]:
    if not demands:
        return [], [], "EMPTY"

    weather_overrides = weather_overrides or {}
    priority_first = priority_first or []
    # Minutes on site per delivery: 30 at SLC, 60 at Denver.
    service_min = service_minutes_for(bundle)
    # Pieces of one store that share a truck are one delivery.
    merge_pieces = profile_for_bundle(bundle).fill_split_rule is not None
    # Store mail and Grocery Distributor never share a load with Frozen.
    # Every base solve and merge re-solve passes through here, so a store
    # carrying both gets its Frozen lines as a separate delivery and the two
    # kinds are made incompatible on one vehicle further down.
    rule_codes = no_frozen_codes(bundle)
    demands, _ = split_frozen_from_dist_mail(demands, rule_codes)

    # --- Determine excluded trailer configs from weather overrides --------
    # If this temp group has any demand in a state listed in weather_overrides,
    # any trailer config not on that state's allow-list is excluded for the whole
    # temp group (operationally safe: avoids the chance of being routed there).
    states_with_demand = {locations[d["location_code"]].state for d in demands}
    excluded_configs: set[str] = set()
    for state, allowed_configs in weather_overrides.items():
        if state not in states_with_demand:
            continue
        allowed_set = {c.strip() for c in allowed_configs}
        for trailer in bundle.trailer_types:
            if trailer.trailer_config not in allowed_set:
                excluded_configs.add(trailer.trailer_config)

    # Caller-supplied exclusions (used by the doubles-consolidation pass to
    # restrict a merge mini-solve to combo trailers only).
    if extra_excluded_configs:
        excluded_configs |= set(extra_excluded_configs)
    # --- Node construction ------------------------------------------------
    # node 0 = depot, nodes 1..N = demand locations
    node_codes: list[str] = [depot_location.location_code]
    node_locations: list[Location] = [depot_location]
    node_weights: list[int] = [0]
    node_cubes: list[int] = [0]
    node_window: list[tuple[int, int]] = [(DEPOT_OPEN_MIN, DEPOT_CLOSE_MIN)]
    node_orders: list[list[str]] = [[]]
    node_order_lines: list[list[dict]] = [[]]
    node_is_crossdock: list[bool] = [False]
    node_cross_dock_for: list[list[str]] = [[]]

    dc_prof = profile_for_bundle(bundle)
    for d in demands:
        loc = locations[d["location_code"]]
        node_codes.append(loc.location_code)
        node_locations.append(loc)
        node_weights.append(int(round(d["weight_lbs"] * WEIGHT_SCALE)))
        node_cubes.append(int(round(d["cube"] * CUBE_SCALE)))
        if getattr(loc, "window_close_min", None) is not None:
            # DC-profile windows are already on the dispatch-day clock and may
            # close after midnight (Denver Fresh 16:30 -> 08:00 = 990 -> 1920).
            # When enforce_delivery_curfews is on,
            # cap planned arrival so unloading finishes before the store's curfew.
            raw_open = loc.window_open_minutes()
            raw_close = curfew_last_arrival_min(
                dc_prof, loc.location_code, raw_open, loc.window_close_minutes()
            )
            open_m = max(0, raw_open - window_slack_minutes)
            close_m = raw_close + window_slack_minutes
            node_window.append((open_m, close_m))
            node_orders.append(list(d["order_ids"]))
            node_order_lines.append(list(d.get("order_lines") or []))
            node_is_crossdock.append(bool(d.get("is_crossdock", False)))
            node_cross_dock_for.append(list(d.get("cross_dock_for") or []))
            continue
        # Apply symmetric window slack (Q6 reoptimize knob).
        open_m = max(DEPOT_OPEN_MIN,
                     _minutes_from_midnight(loc.delivery_window_open) - window_slack_minutes)
        close_m = min(DEPOT_CLOSE_MIN,
                      _minutes_from_midnight(loc.delivery_window_close) + window_slack_minutes)
        # If the location has a curfew (delivery NOT allowed during the curfew
        # interval), intersect the solver window with the complement. Handles
        # only same-day curfews here; overnight curfews (e.g. 22:00-06:00) are
        # already converted to a complement delivery_window by the customer
        # parser, so we apply this defensively for the canonical-schema path.
        if loc.curfew_start is not None and loc.curfew_end is not None:
            cs = _minutes_from_midnight(loc.curfew_start)
            ce = _minutes_from_midnight(loc.curfew_end)
            if cs < ce:
                # Same-day curfew (e.g. 12:00-14:00 lunch). Window must end
                # before curfew starts OR begin after curfew ends — pick the
                # larger of the two intervals.
                left_span = max(0, cs - open_m)
                right_span = max(0, close_m - ce)
                if left_span >= right_span and left_span > 0:
                    close_m = min(close_m, cs)
                elif right_span > 0:
                    open_m = max(open_m, ce)
        node_window.append((open_m, close_m))
        node_orders.append(list(d["order_ids"]))
        node_order_lines.append(list(d.get("order_lines") or []))
        node_is_crossdock.append(bool(d.get("is_crossdock", False)))
        node_cross_dock_for.append(list(d.get("cross_dock_for") or []))

    n_nodes = len(node_codes)
    n_demand_nodes = n_nodes - 1

    # --- Distance + time matrices in solver index space -------------------
    code_to_global = {c: i for i, c in enumerate(matrix.location_codes)}
    dist_int = [[0] * n_nodes for _ in range(n_nodes)]
    time_int = [[0] * n_nodes for _ in range(n_nodes)]
    for i in range(n_nodes):
        gi = code_to_global[node_codes[i]]
        for j in range(n_nodes):
            if i == j:
                continue
            gj = code_to_global[node_codes[j]]
            dist_int[i][j] = int(round(matrix.distances_miles[gi][gj] * DIST_SCALE))
            travel = matrix.times_minutes[gi][gj]
            # add service time at the destination (except returning to depot)
            service = service_min if j != 0 else 0
            time_int[i][j] = int(round(travel + service))

    # --- Vehicle fleet ----------------------------------------------------
    # DEN-R13: a delivery is Frozen-only when every line on it is Frozen.
    node_frozen_only = [False] + [
        is_frozen_only(
            (line.get("temperature_group") for line in node_order_lines[node]), temp_group,
        )
        for node in range(1, n_nodes)
    ]
    frozen_demands = [d for node, d in enumerate(demands, 1) if node_frozen_only[node]]
    dm_rule = dc_prof.express_rule
    has_dm_trailer = bool(
        dm_rule
        and getattr(bundle, "dispatch_window_min", None) is not None
        and dm_rule.trailer_config not in excluded_configs
    )
    dm_demands = (
        [d for d in demands if d["location_code"] in dm_rule.accounts]
        if has_dm_trailer and dm_rule is not None else []
    )
    non_dm_demands = (
        [d for d in demands if d["location_code"] not in dm_rule.accounts]
        if dm_demands and dm_rule is not None else demands
    )
    fleet = _build_vehicle_fleet(
        bundle, len(non_dm_demands),
        total_cube=sum(d["cube"] for d in non_dm_demands),
        total_weight_lbs=sum(d["weight_lbs"] for d in non_dm_demands),
        excluded_configs=excluded_configs,
        frozen_only_load=(
            len(frozen_demands),
            sum(d["cube"] for d in frozen_demands),
            sum(d["weight_lbs"] for d in frozen_demands),
        ),
        express_load=(
            (len(dm_demands), sum(d["cube"] for d in dm_demands), sum(d["weight_lbs"] for d in dm_demands))
            if dm_demands else None
        ),
    )
    n_vehicles = len(fleet)
    if n_vehicles == 0:
        return [], [Exception_(severity="VIOLATION", code="NO_FLEET",
                               message=f"All trailer configs excluded for {temp_group} (weather override leaves no fleet)")], "INFEASIBLE"

    weight_caps: list[int] = []
    cube_caps: list[int] = []
    stop_caps: list[int] = []
    vehicle_is_combo: list[bool] = []
    fixed_costs: list[int] = []

    # Real operating-cost rates for this plan date (Fleet Operations 2026-06-16).
    # CPM is config-aware (doubles +$0.10/mi over singles); the per-dispatch
    # cost is the one-time yard pay at the originating point. See cost_model.py.
    rates = effective_rates(bundle, plan_date)
    yard_pay_cents = int(round(rates.yard_pay * COST_SCALE))

    # Capacity relaxation knob (Q5 — Phase 2). Apply equally to weight + cube.
    cap_mult = 1.0 + max(0.0, capacity_relaxation_pct)

    for v in fleet:
        weight_caps.append(int(round(v["max_weight_lbs"] * WEIGHT_SCALE * cap_mult)))
        cube_caps.append(int(round(v["max_cube_worst_case"] * CUBE_SCALE * cap_mult)))
        stop_caps.append(v["max_stops"])
        _tot, _is_combo, _ = trailer_lengths_ft(v["trailer_config"])
        vehicle_is_combo.append(_is_combo)
        # Per-dispatch yard pay in cents. Modest ($40) on its own, but combined
        # with the per-mile CPM (two singles drive ~2× the line-haul miles of
        # one set on the same lane) it makes GUIDED_LOCAL_SEARCH consolidate an
        # area onto the fewest, largest trailers/sets rather than scatter it
        # across near-empty singles.
        fixed_costs.append(yard_pay_cents)

    # --- OR-Tools model ---------------------------------------------------
    manager = pywrapcp.RoutingIndexManager(n_nodes, n_vehicles, 0)
    routing = pywrapcp.RoutingModel(manager)

    # A route cannot be repaired reliably after it is packed onto equipment
    # that is illegal at one of its stores. Restrict each store node before
    # search so OR-Tools chooses legal equipment or splits the load instead of
    # returning a known violation. DSD and relay caps can differ, so retain
    # vehicles legal for either shape here; route-stop-count implications below
    # enforce the correct cap once OR-Tools decides the final route shape.
    vehicle_store_legality: dict[tuple[int, int], tuple[bool, bool]] = {}
    node_allowed: dict[int, list[int]] = {}
    for node in range(1, n_nodes):
        location = node_locations[node]
        state = location.state
        is_dm_node = bool(has_dm_trailer and dm_rule and location.location_code in dm_rule.accounts)
        allowed: list[int] = []
        for vehicle_index, vehicle in enumerate(fleet):
            trailer_config = vehicle["trailer_config"]
            dsd_ok, _ = trailer_allowed_for_stop(
                trailer_config, location, route_is_dsd=True,
            )
            # A pup-drop store takes a set of 40s on a route with other stops;
            # the order constraint below puts it after every other stop.
            relay_ok, _ = trailer_allowed_for_stop(
                trailer_config, location, route_is_dsd=False, pup_drop_ok=True,
            )
            vehicle_store_legality[(node, vehicle_index)] = (dsd_ok, relay_ok)
            if has_dm_trailer:
                if is_dm_node and not vehicle.get("express_only"):
                    continue
                if not is_dm_node and vehicle.get("express_only"):
                    continue
            if vehicle.get("frozen_only") and not node_frozen_only[node]:
                continue
            if state_combo_legal(trailer_config, [state]) and (dsd_ok or relay_ok):
                allowed.append(vehicle_index)
        if not allowed:
            return [], [Exception_(
                severity="VIOLATION",
                code="NO_LEGAL_EQUIPMENT",
                location_code=location.location_code,
                message=(
                    f"No available trailer configuration is legal for "
                    f"{location.location_code} under its {state} state and "
                    "per-store DSD/relay limits."
                ),
            )], "INFEASIBLE"
        routing.SetAllowedVehiclesForIndex(allowed, manager.NodeToIndex(node))
        node_allowed[node] = allowed

    node_kinds = [None] + [
        next(iter(kinds_of(d.get("order_lines") or [], rule_codes)), None)
        for d in demands
    ]
    has_both_dist_and_frozen = {DIST_MAIL, FROZEN} <= set(node_kinds)

    index_nodes = _index_nodes(manager)
    if has_both_dist_and_frozen:
        from .trailer_loading import (
            LEAD_WEIGHT_LIMITS,
            PUP_WEIGHT_LIMITS,
            component_configs,
            cube_capacity as _slot_cube_capacity,
            is_double_set,
        )

        dist_w_by_node = [0]
        dist_c_by_node = [0]
        froz_w_by_node = [0]
        froz_c_by_node = [0]
        for d in demands:
            lines = d.get("order_lines") or []
            kw = sum(float(ln["weight_lbs"]) for ln in lines if line_kind(ln, rule_codes) == DIST_MAIL)
            kc = sum(float(ln["cube"]) for ln in lines if line_kind(ln, rule_codes) == DIST_MAIL)
            fw = sum(float(ln["weight_lbs"]) for ln in lines if line_kind(ln, rule_codes) == FROZEN)
            fc = sum(float(ln["cube"]) for ln in lines if line_kind(ln, rule_codes) == FROZEN)
            has_k = any(line_kind(ln, rule_codes) == DIST_MAIL for ln in lines)
            has_f = any(line_kind(ln, rule_codes) == FROZEN for ln in lines)
            dist_w_by_node.append(max(1, int(round(kw * WEIGHT_SCALE))) if has_k else 0)
            dist_c_by_node.append(max(1, int(round(kc * CUBE_SCALE))) if has_k else 0)
            froz_w_by_node.append(max(1, int(round(fw * WEIGHT_SCALE))) if has_f else 0)
            froz_c_by_node.append(max(1, int(round(fc * CUBE_SCALE))) if has_f else 0)

        max_w_bound = max(sum(dist_w_by_node) + sum(froz_w_by_node) + 1, max(weight_caps, default=1) + 1)
        max_c_bound = max(sum(dist_c_by_node) + sum(froz_c_by_node) + 1, max(cube_caps, default=1) + 1)
        kw_idx = routing.RegisterUnaryTransitVector([dist_w_by_node[node] for node in index_nodes])
        kc_idx = routing.RegisterUnaryTransitVector([dist_c_by_node[node] for node in index_nodes])
        fw_idx = routing.RegisterUnaryTransitVector([froz_w_by_node[node] for node in index_nodes])
        fc_idx = routing.RegisterUnaryTransitVector([froz_c_by_node[node] for node in index_nodes])
        routing.AddDimension(kw_idx, 0, max_w_bound, True, "DistWeight")
        routing.AddDimension(kc_idx, 0, max_c_bound, True, "DistCube")
        routing.AddDimension(fw_idx, 0, max_w_bound, True, "FrozenWeight")
        routing.AddDimension(fc_idx, 0, max_c_bound, True, "FrozenCube")
        kw_dim = routing.GetDimensionOrDie("DistWeight")
        kc_dim = routing.GetDimensionOrDie("DistCube")
        fw_dim = routing.GetDimensionOrDie("FrozenWeight")
        fc_dim = routing.GetDimensionOrDie("FrozenCube")
        cp = routing.solver()

        for v_idx, v_spec in enumerate(fleet):
            end_i = routing.End(v_idx)
            kw_end = kw_dim.CumulVar(end_i)
            kc_end = kc_dim.CumulVar(end_i)
            fw_end = fw_dim.CumulVar(end_i)
            fc_end = fc_dim.CumulVar(end_i)
            has_k = cp.IsGreaterCstVar(kc_end, 0)
            has_f = cp.IsGreaterCstVar(fc_end, 0)
            cfg = v_spec["trailer_config"]
            if not is_double_set(cfg):
                cp.Add(has_k + has_f <= 1)
                continue
            tot_ft, _combo, lengths = trailer_lengths_ft(cfg)
            comp = component_configs(cfg, bundle)
            if len(comp) == 2 and all(comp) and tot_ft > 0:
                lead_tr = bundle.trailer(comp[0][0])
                pup_tr = bundle.trailer(comp[1][0])
                pair = (lengths[0], lengths[1])
                lead_w_raw = min(
                    lead_tr.max_weight_lbs if lead_tr else v_spec["max_weight_lbs"],
                    LEAD_WEIGHT_LIMITS.get(pair, v_spec["max_weight_lbs"] * lengths[0] / tot_ft),
                )
                pup_w_raw = min(
                    pup_tr.max_weight_lbs if pup_tr else v_spec["max_weight_lbs"],
                    PUP_WEIGHT_LIMITS.get(pair, v_spec["max_weight_lbs"]),
                )
                lead_c_raw = _slot_cube_capacity(bundle, comp[0][0], 1) or (v_spec["max_cube_worst_case"] * lengths[0] / tot_ft)
                pup_c_raw = _slot_cube_capacity(bundle, comp[1][0], 1) or (v_spec["max_cube_worst_case"] * lengths[1] / tot_ft)
            else:
                lead_share = (lengths[0] / tot_ft) if (len(lengths) == 2 and tot_ft > 0) else 0.5
                lead_w_raw = v_spec["max_weight_lbs"] * lead_share
                pup_w_raw = v_spec["max_weight_lbs"] * (1.0 - lead_share)
                lead_c_raw = v_spec["max_cube_worst_case"] * lead_share
                pup_c_raw = v_spec["max_cube_worst_case"] * (1.0 - lead_share)
            lead_w_lim = int(round(lead_w_raw * WEIGHT_SCALE * cap_mult))
            pup_w_lim = int(round(pup_w_raw * WEIGHT_SCALE * cap_mult))
            lead_c_lim = int(round(lead_c_raw * CUBE_SCALE * cap_mult))
            pup_c_lim = int(round(pup_c_raw * CUBE_SCALE * cap_mult))
            both = cp.IsEqualCstVar(has_k + has_f, 2)
            kol = cp.BoolVar(f"dist_on_lead_{v_idx}")
            cp.Add(kw_end <= lead_w_lim + max_w_bound * (1 - both) + max_w_bound * (1 - kol))
            cp.Add(kc_end <= lead_c_lim + max_c_bound * (1 - both) + max_c_bound * (1 - kol))
            cp.Add(fw_end <= pup_w_lim + max_w_bound * (1 - both) + max_w_bound * (1 - kol))
            cp.Add(fc_end <= pup_c_lim + max_c_bound * (1 - both) + max_c_bound * (1 - kol))
            cp.Add(kw_end <= pup_w_lim + max_w_bound * (1 - both) + max_w_bound * kol)
            cp.Add(kc_end <= pup_c_lim + max_c_bound * (1 - both) + max_c_bound * kol)
            cp.Add(fw_end <= lead_w_lim + max_w_bound * (1 - both) + max_w_bound * kol)
            cp.Add(fc_end <= lead_c_lim + max_c_bound * (1 - both) + max_c_bound * kol)
    time_idx = routing.RegisterTransitMatrix(_matrix_by_index(index_nodes, time_int))
    weight_idx = routing.RegisterUnaryTransitVector([node_weights[node] for node in index_nodes])
    cube_idx = routing.RegisterUnaryTransitVector([node_cubes[node] for node in index_nodes])
    stop_idx = routing.RegisterUnaryTransitVector([0 if node == 0 else 1 for node in index_nodes])

    # Arc cost in cents = miles × CPM(config). dist_int is miles × DIST_SCALE
    # and COST_SCALE == DIST_SCALE, so cents collapse to dist_int × CPM. Singles
    # and doubles get separate evaluators: a doubles driver costs +$0.10/mi MORE
    # than a single (Fleet Operations 2026-06-16), so a set is a per-mile PREMIUM — it still
    # wins on a long lane because one set replaces two singles (one round trip +
    # one yard pay instead of two).
    # A search variant (best-of-K) may perturb the cost the search minimises; every
    # constraint and every figure on the finished route still uses the real matrix.
    cost_factor = (
        search_variant.cost_factors(temp_group, n_nodes) if search_variant is not None else None
    )

    def _arc_cost(i: int, j: int, cpm: float) -> int:
        if rates.minute_card is not None:
            drive = matrix.times_minutes[code_to_global[node_codes[i]]][code_to_global[node_codes[j]]]
            service = service_min if j != 0 and i != j else 0
            cost = COST_SCALE * (
                drive * rates.minute_card.drive_per_minute
                + service * rates.minute_card.non_drive_per_minute
            )
        else:
            cost = dist_int[i][j] * cpm
        if cost_factor is not None:
            cost *= cost_factor[i][j]
        return int(round(cost))

    def _register_cost(cpm: float) -> int:
        table = [[_arc_cost(i, j, cpm) for j in range(n_nodes)] for i in range(n_nodes)]
        return routing.RegisterTransitMatrix(_matrix_by_index(index_nodes, table))

    # Two evaluators even when the minute card makes them equal: vehicles that differ only in which one they use stay
    # separate vehicle classes, as they always were.
    single_cost_idx = _register_cost(rates.cpm_singles)
    combo_cost_idx = _register_cost(rates.cpm_doubles)

    # Per-vehicle arc cost (doubles vs singles CPM) + per-dispatch yard pay.
    for v_idx in range(n_vehicles):
        routing.SetArcCostEvaluatorOfVehicle(
            combo_cost_idx if vehicle_is_combo[v_idx] else single_cost_idx, v_idx
        )
        routing.SetFixedCostOfVehicle(fixed_costs[v_idx], v_idx)

    # capacity dimensions
    routing.AddDimensionWithVehicleCapacity(weight_idx, 0, weight_caps, True, "Weight")
    routing.AddDimensionWithVehicleCapacity(cube_idx, 0, cube_caps, True, "Cube")
    routing.AddDimensionWithVehicleCapacity(stop_idx, 0, stop_caps, True, "Stops")

    if same_day_hos is not None:
        # Layover-check mini-solves only: every route must get back to the DC
        # inside the solo driving and duty limits, measured as hos.py measures
        # them (driving, plus the DC's minutes per stop for duty; waiting excluded).
        drive_tenths = [[0] * n_nodes for _ in range(n_nodes)]
        for i in range(n_nodes):
            gi = code_to_global[node_codes[i]]
            for j in range(n_nodes):
                if i == j:
                    continue
                minutes = (
                    matrix.times_minutes[gi][code_to_global[node_codes[j]]]
                    if rates.minute_card is not None
                    else time_int[i][j] - (service_min if j != 0 else 0)
                )
                drive_tenths[i][j] = int(round(minutes * HOS_SCALE))

        duty_tenths = [
            [drive_tenths[i][j] + (service_min * HOS_SCALE if j != 0 else 0) for j in range(n_nodes)]
            for i in range(n_nodes)
        ]

        drive_limit_h, duty_limit_h = same_day_hos
        routing.AddDimension(
            routing.RegisterTransitMatrix(_matrix_by_index(index_nodes, drive_tenths)), 0,
            int(drive_limit_h * 60 * HOS_SCALE), True, "Drive",
        )
        routing.AddDimension(
            routing.RegisterTransitMatrix(_matrix_by_index(index_nodes, duty_tenths)), 0,
            int(duty_limit_h * 60 * HOS_SCALE), True, "Duty",
        )

    if (
        same_day_hos is None and yard_leg_hos is None
        and rates.minute_card is not None
        and profile_for_bundle(bundle).hos_through_last_delivery
    ):
        # Operating policy: a direct route that cannot get home inside the
        # hours lays over after its final delivery, with every delivery made
        # first. The validator holds routes to that, so plan to it: driving and
        # duty are counted up to the last delivery (the run home is not), and a
        # route past either limit there pays as steeply as a late delivery. A
        # soft bound never makes a far store unservable, but the solve splits a
        # load rather than put a stop after the driver is out of hours.
        solo_drive_h, solo_duty_h = solo_hos_limits(bundle)
        leg_tenths = [[0] * n_nodes for _ in range(n_nodes)]
        for i in range(n_nodes):
            gi = code_to_global[node_codes[i]]
            for j in range(1, n_nodes):
                if i != j:
                    leg_tenths[i][j] = int(round(
                        matrix.times_minutes[gi][code_to_global[node_codes[j]]] * HOS_SCALE
                    ))

        delivery_duty_tenths = [
            [leg_tenths[i][j] + (service_min * HOS_SCALE if j != 0 else 0) for j in range(n_nodes)]
            for i in range(n_nodes)
        ]

        for name, table, limit_h in (
            ("DeliveryDrive", leg_tenths, solo_drive_h),
            ("DeliveryDuty", delivery_duty_tenths, solo_duty_h),
        ):
            routing.AddDimension(
                routing.RegisterTransitMatrix(_matrix_by_index(index_nodes, table)), 0, ROUTE_MAX_MINUTES * HOS_SCALE, True, name,
            )
            hours_dim = routing.GetDimensionOrDie(name)
            # Minutes of margin absorb the per-arc rounding of the plan's clock.
            limit_tenths = int((limit_h * 60 - HOS_MARGIN_MINUTES) * HOS_SCALE)
            for v_idx in range(n_vehicles):
                hours_dim.SetCumulVarSoftUpperBound(
                    routing.End(v_idx), limit_tenths, WINDOW_LATE_PENALTY_PER_MIN // HOS_SCALE,
                )

    if yard_leg_hos is not None:
        # Butte shift check mini-solves only: the load stays intact
        # after the relay, so one yard driver runs yard -> stores -> yard. Hold
        # that turn inside the solo limits, measured as the relay plan measures
        # it (driving, plus 30 minutes per stop for duty). One minute of margin
        # absorbs per-arc rounding.
        yard_code, yard_drive_h, yard_duty_h = yard_leg_hos
        yard_global = code_to_global[yard_code]
        yard_tenths = [[0] * n_nodes for _ in range(n_nodes)]
        for i in range(n_nodes):
            gi = yard_global if i == 0 else code_to_global[node_codes[i]]
            for j in range(n_nodes):
                if i == j:
                    continue
                gj = yard_global if j == 0 else code_to_global[node_codes[j]]
                yard_tenths[i][j] = int(round(matrix.times_minutes[gi][gj] * HOS_SCALE))

        def yard_drive_cb(from_index, to_index):
            return yard_tenths[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

        # The staging breaks of a set of 40s fall once on the stores of a town
        # delivered in a row.
        staging_towns = getattr(bundle, "montana_staging_towns", None) or {}
        node_town = [None] + [staging_towns.get(node_codes[n]) for n in range(1, n_nodes)]

        def make_yard_duty_cb(extra_tenths: int):
            def yard_duty_cb(from_index, to_index):
                i, j = manager.IndexToNode(from_index), manager.IndexToNode(to_index)
                service = 0
                if j != 0:
                    service = SERVICE_TIME_MIN * HOS_SCALE
                    if extra_tenths and (i == 0 or node_town[j] is None or node_town[i] != node_town[j]):
                        service += extra_tenths
                return yard_tenths[i][j] + service
            return routing.RegisterTransitCallback(yard_duty_cb)

        routing.AddDimension(
            routing.RegisterTransitCallback(yard_drive_cb), 0,
            int(yard_drive_h * 60 * HOS_SCALE) - HOS_SCALE, True, "YardDrive",
        )
        # A set of 40s adds its staging breaks, so its vehicles measure duty with them.
        duty_callbacks: dict[int, int] = {}
        vehicle_duty_callbacks: list[int] = []
        for vehicle in fleet:
            extra_tenths = int(round(staging_minutes(vehicle["trailer_config"], bundle) * HOS_SCALE))
            if extra_tenths not in duty_callbacks:
                duty_callbacks[extra_tenths] = make_yard_duty_cb(extra_tenths)
            vehicle_duty_callbacks.append(duty_callbacks[extra_tenths])
        yard_duty_capacity = int(yard_duty_h * 60 * HOS_SCALE) - HOS_SCALE
        if set(duty_callbacks) == {0}:
            routing.AddDimension(vehicle_duty_callbacks[0], 0, yard_duty_capacity, True, "YardDuty")
        else:
            routing.AddDimensionWithVehicleTransits(
                vehicle_duty_callbacks, 0, yard_duty_capacity, True, "YardDuty",
            )

    # The effective capacities depend on the route OR-Tools constructs:
    # cube decreases with the assigned stop count, while weight can decrease
    # when the route serves a state with a configuration-specific payload cap.
    # Express both as implications so the optimizer cannot emit a route that
    # the validator immediately rejects.
    cp = routing.solver()
    cube_dim = routing.GetDimensionOrDie("Cube")
    weight_dim = routing.GetDimensionOrDie("Weight")
    stop_dim = routing.GetDimensionOrDie("Stops")
    weight_rule = route_weight_rule(bundle)

    for v_idx, vehicle in enumerate(fleet):
        trailer = bundle.trailer(vehicle["trailer_config"])
        if trailer is None:
            continue
        end_index = routing.End(v_idx)
        end_cube = cube_dim.CumulVar(end_index)
        end_weight = weight_dim.CumulVar(end_index)
        end_stops = stop_dim.CumulVar(end_index)

        for node in range(1, n_nodes):
            dsd_ok, relay_ok = vehicle_store_legality[(node, v_idx)]
            if dsd_ok == relay_ok:
                continue
            node_index = manager.NodeToIndex(node)
            serves_node = cp.IsEqualCstVar(routing.VehicleVar(node_index), v_idx)
            valid_shape = (
                cp.IsGreaterOrEqualCstVar(end_stops, 2)
                if relay_ok
                else cp.IsLessOrEqualCstVar(end_stops, 1)
            )
            cp.Add(serves_node <= valid_shape)

        degradation = bundle.degradation_for(trailer.trailer_config)
        if degradation is not None:
            for n_stops in range(1, vehicle["max_stops"] + 1):
                cube_cap = int(round(
                    degradation.cube_for_stops(n_stops) * CUBE_SCALE * cap_mult
                ))
                uses_stop_count = cp.IsEqualCstVar(end_stops, n_stops)
                within_cube = cp.IsLessOrEqualCstVar(end_cube, cube_cap)
                cp.Add(uses_stop_count <= within_cube)

        for node in range(1, n_nodes):
            state = node_locations[node].state
            state_cap = effective_weight_capacity(bundle, trailer, [state])
            if state_cap >= trailer.max_weight_lbs:
                continue
            weight_cap = int(round(state_cap * WEIGHT_SCALE * cap_mult))
            node_index = manager.NodeToIndex(node)
            serves_state_node = cp.IsEqualCstVar(
                routing.VehicleVar(node_index), v_idx
            )
            within_weight = cp.IsLessOrEqualCstVar(end_weight, weight_cap)
            cp.Add(serves_state_node <= within_weight)

        # Operating policy: the load a route may carry depends on
        # its first stop (outside Colorado) and its last (a few stores). Both are
        # implications on the vehicle's total weight, like the state caps above.
        if weight_rule is not None:
            first_stop = routing.NextVar(routing.Start(v_idx))
            first_cap = min(weight_rule.first_stop_outside_lbs, trailer.max_weight_lbs)
            last_cap = min(weight_rule.last_stop_lbs, trailer.max_weight_lbs)
            within_first_cap = cp.IsLessOrEqualCstVar(
                end_weight, int(round(first_cap * WEIGHT_SCALE * cap_mult)),
            )
            within_last_cap = cp.IsLessOrEqualCstVar(
                end_weight, int(round(last_cap * WEIGHT_SCALE * cap_mult)),
            )
            for node in range(1, n_nodes):
                node_index = manager.NodeToIndex(node)
                state = node_locations[node].state
                if first_cap < trailer.max_weight_lbs and state and state != weight_rule.home_state:
                    cp.Add(cp.IsEqualCstVar(first_stop, node_index) <= within_first_cap)
                if last_cap < trailer.max_weight_lbs and node_codes[node] in weight_rule.last_stop_codes:
                    cp.Add(
                        cp.IsEqualCstVar(routing.NextVar(node_index), routing.End(v_idx))
                        <= within_last_cap
                    )

    # Operating policy: stores kept apart never share a vehicle,
    # and stores that ride together always do. Apart is a hard constraint in
    # every solve. Together is a soft same-vehicle constraint with a penalty no
    # saving can outweigh (a hard one defeats the insertion heuristic's first
    # solution), carried by every re-solve but not by the base solve: a penalty
    # firm enough to hold the pair inflates the objective that guided local
    # search scales its own penalties by, and on the replays it made the
    # open-policy plans 2% dearer. The repair after the base solve puts the pair
    # on one route, and the re-solves that follow keep it there. A group of
    # nodes no vehicle can carry together is left unconstrained: every plan
    # would pay the penalty, so it would only inflate the objective.
    pair_apart, together_groups = (
        node_rules(node_codes, node_order_lines, rules_of(bundle))
        if honor_store_pairs else ([], [])
    )
    if time_limit_ms is None and same_day_hos is None and yard_leg_hos is None:
        together_groups = []
    pair_together: list[tuple[int, int, str]] = []
    unholdable: set[str] = set()
    for nodes, label, rule_id in together_groups:
        if _group_fits_one_vehicle(
            nodes, node_allowed, node_weights, node_cubes, weight_caps, cube_caps, stop_caps,
        ):
            pair_together.extend((first, second, label) for first, second in zip(nodes, nodes[1:]))
        else:
            unholdable.add(rule_id)
    if pair_probe is not None:
        # The repair asks which rules this group cannot hold before it searches.
        pair_probe["unholdable"] = sorted(unholdable)
        return [], [], "PROBE"
    for first, second, _label in pair_apart:
        cp.Add(
            routing.VehicleVar(manager.NodeToIndex(first))
            != routing.VehicleVar(manager.NodeToIndex(second))
        )
    for first, second, _label in pair_together:
        routing.AddSoftSameVehicleConstraint(
            [manager.NodeToIndex(first), manager.NodeToIndex(second)],
            PAIR_TOGETHER_PENALTY,
        )

    # time dimension with a 60-hour ceiling per route. Per-store delivery
    # windows are imposed below as SOFT upper bounds (see WINDOW_LATE_PENALTY_
    # PER_MIN) rather than hard windows: a hard window makes far multi-day
    # Montana/Wyoming hauls INVALID, while a steep soft penalty makes On-Time
    # behave as a rigid constraint for any window the route can actually meet.
    routing.AddDimension(time_idx, ROUTE_MAX_MINUTES, ROUTE_MAX_MINUTES, False, "Time")
    time_dim = routing.GetDimensionOrDie("Time")
    # Departure window: any time of day unless the DC profile sets one
    # (Denver Grocery 10:00 through the last planned-ready dock slot).
    dispatch_window = getattr(bundle, "dispatch_window_min", None)
    start_min, start_max = dispatch_window or (DEPOT_OPEN_MIN, DEPOT_CLOSE_MIN)
    dm_start = (
        ((24 * 60 if (dispatch_window and dispatch_window[0] >= 12 * 60) else 0) + dm_rule.departure_minutes_from_midnight)
        if has_dm_trailer and dm_rule is not None else start_min
    )
    for v_idx in range(n_vehicles):
        if fleet[v_idx].get("express_only"):
            time_dim.CumulVar(routing.Start(v_idx)).SetRange(int(dm_start), int(dm_start + 60))
        else:
            time_dim.CumulVar(routing.Start(v_idx)).SetRange(int(start_min), int(start_max))

    # Delivery windows: "rigid if not hard" (Fleet Operations 2026-06-16). On-Time is the
    # #2 constraint after Cold Chain (already hard — one VRP per temp group),
    # ahead of Layover (#3) and Length of haul (#4). We bound each stop's
    # arrival CumulVar at its window close with a steep per-minute penalty, so
    # the cost objective rejects any consolidation/merge that would blow a
    # window the route could otherwise meet. We only bound stops that are
    # physically reachable on time direct from the DC; a stop that can't be met
    # on time even on a dedicated run is a relay candidate (relay model, next
    # phase), not a window the solver can satisfy, so penalizing it would only
    # destabilize the search.
    depot_global = code_to_global[depot_location.location_code]
    for node in range(1, n_nodes):
        open_m, close_m = node_window[node]
        gi = code_to_global[node_codes[node]]
        node_is_dm = bool(has_dm_trailer and dm_rule and node_codes[node] in dm_rule.accounts)
        eff_start = dm_start if node_is_dm else start_min
        if node_is_dm and open_m > eff_start:
            # Acme Express morning windows (e.g. 10:00-14:00, 12:00-16:00) open later in the morning; hold arrival >= open_m.
            time_dim.CumulVar(manager.NodeToIndex(node)).SetMin(int(open_m))
        earliest_direct = eff_start + matrix.times_minutes[depot_global][gi] + service_min
        if earliest_direct <= close_m:
            time_dim.SetCumulVarSoftUpperBound(
                manager.NodeToIndex(node), int(close_m), WINDOW_LATE_PENALTY_PER_MIN
            )

    # Operating policy: a set of 40s delivers a pup-drop store
    # after every other stop on its route, so the pup is empty before the
    # restricted road. A route that carries one of those stores has a pup-drop
    # node only when the store's legality above let a set of 40s in.
    pup_drop_nodes = [
        node for node in range(1, n_nodes)
        if getattr(node_locations[node], "pup_drop_store", False)
    ]
    set_vehicle_flags = [1 if is_pup_drop_set(v["trailer_config"]) else 0 for v in fleet]
    if pup_drop_nodes and any(set_vehicle_flags):
        restricted_nodes = set(pup_drop_nodes)
        for restricted in pup_drop_nodes:
            restricted_index = manager.NodeToIndex(restricted)
            restricted_vehicle = routing.VehicleVar(restricted_index)
            on_pup_drop_set = cp.Element(set_vehicle_flags, restricted_vehicle)
            restricted_time = time_dim.CumulVar(restricted_index)
            for other in range(1, n_nodes):
                if other in restricted_nodes:
                    continue
                other_index = manager.NodeToIndex(other)
                same_vehicle = cp.IsEqualVar(routing.VehicleVar(other_index), restricted_vehicle)
                earlier = cp.IsLessOrEqualVar(time_dim.CumulVar(other_index), restricted_time)
                cp.Add(same_vehicle + on_pup_drop_set <= 1 + earlier)

        # Their freight rides on the lead alone, so it has to fit that one trailer:
        # its cube at that many stops, and the lead's weight limit in the set.
        from .trailer_loading import LEAD_WEIGHT_LIMITS, component_configs

        def restricted_only(values: list[int]) -> int:
            return routing.RegisterUnaryTransitVector(
                [values[node] if node in restricted_nodes else 0 for node in index_nodes]
            )

        for name, values in (
            ("PupDropStops", [1] * n_nodes), ("PupDropCube", node_cubes), ("PupDropWeight", node_weights),
        ):
            routing.AddDimension(restricted_only(values), 0, 10 ** 9, True, name)
        drop_stops = routing.GetDimensionOrDie("PupDropStops")
        drop_cube = routing.GetDimensionOrDie("PupDropCube")
        drop_weight = routing.GetDimensionOrDie("PupDropWeight")
        for v_idx, vehicle in enumerate(fleet):
            if not set_vehicle_flags[v_idx]:
                continue
            leads = component_configs(vehicle["trailer_config"], bundle)
            lead = bundle.trailer(leads[0][0]) if leads and leads[0] else None
            if lead is None:
                continue
            lead_degradation = bundle.degradation_for(lead.trailer_config)
            lead_limit = LEAD_WEIGHT_LIMITS.get(
                tuple(trailer_lengths_ft(vehicle["trailer_config"])[2]), lead.max_weight_lbs,
            )
            end = routing.End(v_idx)
            cp.Add(drop_weight.CumulVar(end) <= int(round(
                min(lead.max_weight_lbs, lead_limit) * WEIGHT_SCALE * cap_mult
            )))
            for stops_on_lead in range(1, len(pup_drop_nodes) + 1):
                lead_cube = (
                    lead_degradation.cube_for_stops(stops_on_lead)
                    if lead_degradation else lead.max_cube_1stop
                )
                cp.Add(
                    cp.IsEqualCstVar(drop_stops.CumulVar(end), stops_on_lead)
                    <= cp.IsLessOrEqualCstVar(
                        drop_cube.CumulVar(end), int(round(lead_cube * CUBE_SCALE * cap_mult)),
                    )
                )
    # search params
    params = pywrapcp.DefaultRoutingSearchParameters()
    # PARALLEL_CHEAPEST_INSERTION builds a far more consolidated starting plan
    # than PATH_CHEAPEST_ARC for this capacitated, depot-centric problem — it
    # inserts each stop into the cheapest existing route rather than greedily
    # chaining nearest arcs, which previously left distant clusters as their
    # own near-empty single-store round trips. GUIDED_LOCAL_SEARCH then polishes.
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    if search_variant is not None:
        search_variant.apply(params)
    if time_limit_ms is not None:
        # Mini-solve (doubles-consolidation) path: stop after a fixed number of
        # improving solutions so the merge decision is reproducible run-to-run,
        # not dependent on how loaded the CPU was. A wall-clock cap still bounds
        # the pathological case.
        params.solution_limit = solution_limit or DOUBLES_MERGE_SOLUTION_LIMIT
        params.time_limit.FromMilliseconds(int(time_limit_ms))
    else:
        # Base solve: GLS itself is deterministic; the only nondeterminism was
        # the wall-clock cutoff stopping the search at a different depth each run
        # (Fleet Operations 2026-07-02 saw the plan wobble). Cap on a fixed number of
        # improving solutions so the same batch yields the same plan; the time
        # limit stays as a safety bound for pathologically large inputs.
        params.solution_limit = BASE_SOLVE_SOLUTION_LIMIT
        params.time_limit.FromSeconds(max(
            solver_seconds,
            BASE_SOLVE_MIN_TIME_LIMIT_SECONDS if search_variant is None else BASE_SOLVE_VARIANT_TIME_LIMIT_SECONDS,
        ))

    solution = routing.SolveWithParameters(params)
    if solution is None:
        if pair_apart and time_limit_ms is None and same_day_hos is None and yard_leg_hos is None:
            # No plan keeps every pair of stores apart that the rules name (the
            # rest of the board can leave no room for it, say). Plan the group
            # without the rules rather than fail it; the route validator names
            # each rule the plan then breaks. A merge or split re-solve just
            # reports no solution.
            log.warning(
                "no feasible plan for %s with %d stores kept apart; planning without them",
                temp_group, len(pair_apart),
            )
            return _solve_one_temp_group(
                temp_group, depot_location, locations, demands, matrix, bundle,
                solver_seconds,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                priority_first=priority_first,
                extra_excluded_configs=extra_excluded_configs,
                time_limit_ms=time_limit_ms,
                plan_date=plan_date,
                same_day_hos=same_day_hos,
                yard_leg_hos=yard_leg_hos,
                honor_store_pairs=False,
                search_variant=search_variant,
            )
        return [], [Exception_(severity="VIOLATION", code="NO_SOLUTION",
                               message=f"No feasible routes for temperature group {temp_group}")], "INFEASIBLE"

    # --- Extract routes --------------------------------------------------
    routes: list[Route] = []
    exceptions: list[Exception_] = []
    route_seq = 1
    # The stores Acme named as Highline, as solve nodes.
    highline_store_codes = highline_codes(bundle)
    highline_nodes = {node for node in range(1, n_nodes) if node_codes[node] in highline_store_codes}

    def _walk(order: list[int], start: float) -> tuple[float, float, float, list[float]]:
        """Miles, working minutes, drive minutes and per-stop arrivals for a stop
        order, on the same clock the extraction reads from the time dimension."""
        miles = minutes = drive = 0.0
        clock = start
        arrivals: list[float] = []
        prev = 0
        for node in [*order, 0]:
            miles += dist_int[prev][node] / DIST_SCALE
            minutes += time_int[prev][node]
            drive += matrix.times_minutes[code_to_global[node_codes[prev]]][code_to_global[node_codes[node]]]
            if node != 0:
                clock += time_int[prev][node]
                arrivals.append(clock)
            prev = node
        return miles, minutes, drive, arrivals

    def _nearest_first(order: list[int], start: float) -> tuple[float, float, float, list[float]] | None:
        """The reversed walk when the route starts at its far end and running it
        the other way keeps every window it met and stays inside the tolerance."""
        first = matrix.times_minutes[depot_global][code_to_global[node_codes[order[0]]]]
        last = matrix.times_minutes[depot_global][code_to_global[node_codes[order[-1]]]]
        if first <= last + NEAREST_FIRST_MIN_GAIN_MINUTES:
            return None
        if weight_rule is not None:
            # Running it the other way swaps the first and last stop, which can
            # lower the weight the route may carry.
            reversed_limit, _ = weight_rule.cap(
                math.inf, node_locations[order[-1]].state or None, node_codes[order[0]],
            )
            if sum(demands[node - 1]["weight_lbs"] for node in order) > reversed_limit + 1:
                return None
        _miles, _minutes, drive, arrivals = _walk(order, start)
        flipped = _walk(order[::-1], start)
        allowance = max(NEAREST_FIRST_DRIVE_TOLERANCE_MINUTES, drive * NEAREST_FIRST_DRIVE_TOLERANCE_PCT)
        if flipped[2] > drive + allowance:
            return None
        met = {node for node, arrival in zip(order, arrivals) if arrival <= node_window[node][1]}
        if any(node in met and arrival > node_window[node][1]
               for node, arrival in zip(order[::-1], flipped[3])):
            return None
        if same_day_hos is not None:
            drive_limit_h, duty_limit_h = same_day_hos
            if (flipped[2] > drive_limit_h * 60
                    or flipped[2] + service_min * len(order) > duty_limit_h * 60):
                return None
        return flipped

    for v_idx in range(n_vehicles):
        index = routing.Start(v_idx)
        if routing.IsEnd(solution.Value(routing.NextVar(index))):
            continue  # unused vehicle

        v = fleet[v_idx]
        trailer = bundle.trailer(v["trailer_config"])
        degradation = bundle.degradation_for(v["trailer_config"])
        departure = (
            float(solution.Value(time_dim.CumulVar(index)))
            if dispatch_window is not None else None
        )
        start_cumul = float(solution.Value(time_dim.CumulVar(index)))
        stops: list[RouteStop] = []
        route_nodes: list[int] = []
        seq = 0
        prev_index = None
        total_miles = 0.0
        total_minutes = 0.0
        drive_minutes = 0.0
        total_weight = 0.0
        total_cube = 0.0
        states_traversed: set[str] = set()
        on_time_route = True

        # walk the route
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            if prev_index is not None and node != 0:
                pi = manager.IndexToNode(prev_index)
                total_miles += dist_int[pi][node] / DIST_SCALE
                total_minutes += time_int[pi][node]
                drive_minutes += matrix.times_minutes[code_to_global[node_codes[pi]]][code_to_global[node_codes[node]]]
            if node != 0:
                seq += 1
                route_nodes.append(node)
                loc = node_locations[node]
                states_traversed.add(loc.state)
                arrival = solution.Value(time_dim.CumulVar(index))
                window_close = node_window[node][1]
                on_time = arrival <= window_close
                on_time_route = on_time_route and on_time
                stops.append(RouteStop(
                    sequence=seq,
                    location_code=loc.location_code,
                    location_name=loc.location_name,
                    latitude=loc.latitude,
                    longitude=loc.longitude,
                    arrival_minutes_from_start=float(arrival),
                    departure_minutes_from_start=float(arrival + service_min),
                    window_close_minutes=float(window_close),
                    window_margin_minutes=float(window_close - arrival),
                    weight_delivered_lbs=float(demands[node - 1]["weight_lbs"]),
                    cube_delivered=float(demands[node - 1]["cube"]),
                    order_ids=node_orders[node],
                    on_time=on_time,
                    orders=[StopOrderLine(**ol) for ol in node_order_lines[node]],
                    is_crossdock=node_is_crossdock[node],
                    cross_dock_for=node_cross_dock_for[node],
                ))
                total_weight += demands[node - 1]["weight_lbs"]
                total_cube += demands[node - 1]["cube"]
            prev_index = index
            index = solution.Value(routing.NextVar(index))

        # closing leg back to depot
        end_node = manager.IndexToNode(index)
        if prev_index is not None:
            pi = manager.IndexToNode(prev_index)
            total_miles += dist_int[pi][end_node] / DIST_SCALE
            total_minutes += time_int[pi][end_node]
            drive_minutes += matrix.times_minutes[code_to_global[node_codes[pi]]][code_to_global[node_codes[end_node]]]

        if not stops:
            continue
        from .trailer_loading import is_double_set as _is_double_set

        vehicle_double = _is_double_set(v["trailer_config"])

        def _should_coalesce(node: int) -> bool:
            d = demands[node - 1]
            return bool(merge_pieces and d.get("split_of")) or bool(
                vehicle_double and d.get("dist_frozen_split_of")
            )

        # Pieces of one store that landed on this truck are one delivery: the freight
        # joins the first visit and the times are walked again without the second stop.
        if any(_should_coalesce(node) for node in route_nodes):
            first_visit: dict[str, int] = {}
            kept_nodes: list[int] = []
            joined: dict[int, list[int]] = {}
            for node in route_nodes:
                code = node_codes[node]
                if _should_coalesce(node) and code in first_visit:
                    joined.setdefault(first_visit[code], []).append(node)
                    continue
                if _should_coalesce(node):
                    first_visit[code] = node
                kept_nodes.append(node)
            if joined:
                by_node = dict(zip(route_nodes, stops))
                for head, extra_nodes in joined.items():
                    stop = by_node[head]
                    for node in extra_nodes:
                        stop.weight_delivered_lbs += float(demands[node - 1]["weight_lbs"])
                        stop.cube_delivered += float(demands[node - 1]["cube"])
                        stop.order_ids = list(dict.fromkeys([*stop.order_ids, *node_orders[node]]))
                        stop.orders = [*stop.orders, *(StopOrderLine(**line) for line in node_order_lines[node])]
                route_nodes = kept_nodes
                stops = [by_node[node] for node in kept_nodes]
                total_miles, total_minutes, drive_minutes, arrivals = _walk(route_nodes, start_cumul)
                on_time_route = True
                for number, (stop, arrival) in enumerate(zip(stops, arrivals), 1):
                    close = stop.window_close_minutes
                    stop.sequence = number
                    stop.arrival_minutes_from_start = float(arrival)
                    stop.departure_minutes_from_start = float(arrival + service_min)
                    stop.window_margin_minutes = float(close - arrival)
                    stop.on_time = arrival <= close
                    on_time_route = on_time_route and stop.on_time
        nearest_first = False
        # A set of 40s that serves a pup-drop store keeps that store last.
        keeps_pup_drop_order = is_pup_drop_set(v["trailer_config"]) and any(
            getattr(node_locations[node], "pup_drop_store", False) for node in route_nodes
        )
        # A load that mixes Highline and other stores delivers the others before the
        # first layover: re-sequence the route to do so, and never run it the
        # other way below.
        mixes_highline = (
            any(node in highline_nodes for node in route_nodes)
            and any(node not in highline_nodes for node in route_nodes)
        )
        if mixes_highline and not keeps_pup_drop_order:
            def as_route(order, minutes, arrivals):
                """The route as the hours checks read it, in an order."""
                return SimpleNamespace(
                    route_id="candidate", total_minutes=minutes, departure_minutes=departure,
                    stop_times_include_service=True,
                    stops=[
                        SimpleNamespace(
                            location_code=node_codes[node], arrival_minutes_from_start=float(arrival),
                            departure_minutes_from_start=float(arrival + service_min),
                        )
                        for node, arrival in zip(order, arrivals)
                    ],
                )

            def hours_ok(candidate) -> bool:
                return (
                    not route_exceeds_solo_hos(candidate, bundle)
                    or route_layover_is_after_last_delivery(candidate, bundle)
                )

            walked_now = _walk(route_nodes, start_cumul)
            was_ok = hours_ok(as_route(route_nodes, walked_now[1], walked_now[3]))
            repaired = _highline_first_order(
                route_nodes, highline_nodes, lambda order: _walk(order, start_cumul),
                lambda node: node_window[node][1], rates.minute_card is not None,
                # A route that was inside its hours stays inside them.
                legal=lambda order, walked: not was_ok or hours_ok(as_route(order, walked[1], walked[3])),
            )
            if repaired is not None:
                new_order, total_miles, total_minutes, drive_minutes, arrivals = repaired
                by_node = dict(zip(route_nodes, stops))
                route_nodes = list(new_order)
                stops = [by_node[node] for node in new_order]
                on_time_route = True
                for number, (stop, arrival) in enumerate(zip(stops, arrivals), 1):
                    close = stop.window_close_minutes
                    stop.sequence = number
                    stop.arrival_minutes_from_start = float(arrival)
                    stop.departure_minutes_from_start = float(arrival + service_min)
                    stop.window_margin_minutes = float(close - arrival)
                    stop.on_time = arrival <= close
                    on_time_route = on_time_route and stop.on_time
        if (
            NEAREST_FIRST_ENABLED and dispatch_window is None and len(route_nodes) >= 2
            and not keeps_pup_drop_order and not mixes_highline
        ):
            flipped = _nearest_first(route_nodes, start_cumul)
            if flipped is not None:
                total_miles, total_minutes, drive_minutes, arrivals = flipped
                stops.reverse()
                on_time_route = True
                for number, (stop, arrival) in enumerate(zip(stops, arrivals), 1):
                    close = stop.window_close_minutes
                    stop.sequence = number
                    stop.arrival_minutes_from_start = float(arrival)
                    stop.departure_minutes_from_start = float(arrival + service_min)
                    stop.window_margin_minutes = float(close - arrival)
                    stop.on_time = arrival <= close
                    on_time_route = on_time_route and stop.on_time
                nearest_first = True
        if keeps_pup_drop_order:
            from .pup_drop import pup_drop_codes, pup_drop_staging_detour

            def _code_leg(a_code: str, b_code: str) -> tuple[float, float]:
                ia = code_to_global[a_code]
                ib = code_to_global[b_code]
                return float(matrix.distances_miles[ia][ib]), float(matrix.times_minutes[ia][ib])

            _staging, extra_pup_mi, extra_pup_min = pup_drop_staging_detour(
                v["trailer_config"],
                [s.location_code for s in stops],
                pup_drop_codes(bundle),
                depot_location.location_code,
                _code_leg,
            )
            if extra_pup_mi > 0 or extra_pup_min > 0:
                total_miles += extra_pup_mi
                drive_minutes += extra_pup_min
                total_minutes += extra_pup_min
        if rates.minute_card is not None:
            total_minutes = drive_minutes + service_min * len(stops)

        # Effective cube cap given degradation by stop count
        if degradation:
            effective_cube_cap = degradation.cube_for_stops(len(stops))
        else:
            effective_cube_cap = trailer.max_cube_1stop if trailer else float(v["max_cube_worst_case"])

        # State-aware effective weight cap, lowered at Denver by the route's
        # first and last stop
        if trailer:
            eff_weight_cap = effective_weight_capacity(bundle, trailer, list(states_traversed))
            eff_weight_cap, _ = route_weight_limit(bundle, eff_weight_cap, stops, locations)
        else:
            eff_weight_cap = float(v["max_weight_lbs"])

        cube_util = (total_cube / effective_cube_cap) if effective_cube_cap > 0 else 0.0
        weight_util = (total_weight / eff_weight_cap) if eff_weight_cap > 0 else 0.0
        # Reported operating cost under Fleet Operations' 2026-06-16 model: CPM(config) ×
        # loaded miles on long hauls (or hourly × driver-hours on short/local
        # routes), plus a stop charge per delivery away from the DC, plus the
        # one-time yard pay. Keeps the route table's $$ apples-to-apples with
        # the naive baseline (which uses the same cost_model).
        cost = route_cost(
            total_miles=total_miles,
            total_minutes=total_minutes,
            drive_minutes=drive_minutes,
            n_stops=len(stops),
            is_combo=vehicle_is_combo[v_idx],
            rates=rates,
        )

        route_id = f"R{route_seq:02d}-{v['trailer_config']}-{temp_group}"
        routes.append(Route(
            route_id=route_id,
            trailer_config=v["trailer_config"],
            temperature_group=temp_group,
            stops=stops,
            total_miles=round(total_miles, 2),
            total_minutes=total_minutes if rates.minute_card is not None else round(total_minutes, 1),
            drive_minutes=drive_minutes if rates.minute_card is not None else None,
            total_weight_lbs=total_weight,
            total_cube=total_cube,
            weight_capacity_lbs=round(eff_weight_cap, 1),
            cube_capacity=round(effective_cube_cap, 1),
            weight_utilization=round(weight_util, 4),
            cube_utilization=round(cube_util, 4),
            estimated_cost_usd=round(cost, 2),
            on_time=on_time_route,
            states_traversed=sorted(states_traversed),
            has_crossdock=any(s.is_crossdock for s in stops),
            departure_minutes=departure,
            planned_departure=_clock(departure) if departure is not None else None,
            nearest_first_applied=nearest_first,
            stop_times_include_service=True,
        ))
        route_seq += 1

    # --- Post-solve priority_first reorder (Phase 2) ---------------------
    # For each priority code, find the route serving it and shift it to
    # position 1 (first non-DC stop). Recompute arrival times using the
    # cost matrix (does NOT change vehicle assignment, only sequence).
    if priority_first:
        priority_set = {c.strip() for c in priority_first if c and c.strip()}
        depot_idx = matrix.index_of(depot_location.location_code)
        for r in routes:
            for prio in priority_set:
                idx = next((i for i, s in enumerate(r.stops) if s.location_code == prio), -1)
                if idx <= 0:
                    continue
                # A pup-drop store rides last on a set of 40s; the
                # reorder leaves it there.
                if (
                    len(r.stops) > 1 and is_pup_drop_set(r.trailer_config)
                    and getattr(locations.get(prio), "pup_drop_store", False)
                ):
                    continue
                # A Highline store stays behind the other stores it is loaded
                # with; the reorder leaves it there.
                if prio in highline_store_codes and any(
                    s.location_code not in highline_store_codes for s in r.stops
                ):
                    continue
                # move to head
                stop = r.stops.pop(idx)
                r.stops.insert(0, stop)
                # recompute sequence + arrival
                start = r.departure_minutes or 0.0
                clock = start
                prev_idx = depot_idx
                new_total_miles = 0.0
                for j, s in enumerate(r.stops, 1):
                    here_idx = matrix.index_of(s.location_code)
                    leg_miles = matrix.distances_miles[prev_idx][here_idx]
                    leg_min = matrix.times_minutes[prev_idx][here_idx]
                    clock += leg_min
                    s.sequence = j
                    s.arrival_minutes_from_start = round(clock, 1)
                    s.departure_minutes_from_start = round(clock + service_min, 1)
                    clock += service_min
                    new_total_miles += leg_miles
                    prev_idx = here_idx
                # closing leg back to depot
                back_miles = matrix.distances_miles[prev_idx][depot_idx]
                back_min = matrix.times_minutes[prev_idx][depot_idx]
                new_total_miles += back_miles
                elapsed = clock + back_min - start
                r.total_miles = round(new_total_miles, 2)
                r.total_minutes = round(elapsed, 1)
                r.stop_times_include_service = False
                if rates.minute_card is not None:
                    r.total_minutes = elapsed
                    r.drive_minutes = elapsed - service_min * len(r.stops)
                r.estimated_cost_usd = round(route_cost(
                    total_miles=new_total_miles,
                    total_minutes=r.total_minutes,
                    drive_minutes=route_drive_minutes(r),
                    n_stops=len(r.stops),
                    is_combo=trailer_lengths_ft(r.trailer_config)[1],
                    rates=rates,
                ), 2)

    return routes, exceptions, "OK"


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle miles between two lat/lon points. Road factor is not
    applied; this is a corridor-depth proxy for the doubles-consolidation scan
    (how far into a lane a route reaches), not a billed distance."""
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    h = (math.sin(dphi / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(h))


def _long_haul_doubles_opportunities(
    routes: list[Route],
    locations_by_code: dict[str, Location],
    depot_code: str,
) -> dict[str, int]:
    """Do not advertise independent tours as a feasible same-driver cycle."""
    return {}


def _doubles_temp_combo_ok(t1: str, t2: str) -> bool:
    """Whether two loads of these temperature groups may ride as a set of
    doubles (two separate trailers, lead + pup).

    Fleet Operations 2026-07-01: same commodity is always fine; any two reefers can pair
    (most commonly grocery + frozen). Schedules generally keep perishable
    (fresh) OFF a grocery set for on-time, so grocery + fresh is excluded from
    the automatic pass and raised as a question; fresh + frozen (both reefers)
    is allowed."""
    if t1 == t2:
        return True
    pair = {t1, t2}
    # Grocery/ambient + fresh (perishable) is the one mix schedules avoid.
    if pair == {"AMBIENT", "COOLER_34_38F"}:
        return False
    return pair in (
        {"AMBIENT", "FREEZER_0F"},      # grocery + frozen (most common)
        {"COOLER_34_38F", "FREEZER_0F"},  # fresh + frozen (both reefers)
    )


def _merged_set_temp(t1: str, t2: str) -> str:
    """Temperature-group label for a doubles set carrying two commodities. Uses
    the existing bulkhead-combo constant for grocery+frozen; otherwise a
    token-safe ``COMBO_<a>_<b>`` label (the daily-capacity validator buckets by
    the AMBIENT / COOLER / FREEZER substrings, so both halves still count)."""
    if t1 == t2:
        return t1
    pair = {t1, t2}
    if pair == {"AMBIENT", "FREEZER_0F"}:
        return COMBO_FREEZER_AMBIENT
    return "COMBO_" + "_".join(sorted(pair))


def _stops_to_demands(stops: Iterable[RouteStop]) -> list[dict]:
    """Rebuild aggregated-demand dicts from solved stops."""
    by_code: dict[str, dict] = {}
    for s in stops:
        d = by_code.get(s.location_code)
        if d is None:
            by_code[s.location_code] = {
                "location_code": s.location_code,
                "weight_lbs": float(s.weight_delivered_lbs),
                "cube": float(s.cube_delivered),
                "order_ids": list(s.order_ids),
                "order_lines": [ol.model_dump() for ol in s.orders],
                "is_crossdock": bool(s.is_crossdock),
                "cross_dock_for": list(s.cross_dock_for),
            }
        else:
            d["weight_lbs"] += float(s.weight_delivered_lbs)
            d["cube"] += float(s.cube_delivered)
            d["order_ids"].extend(s.order_ids)
            d["order_lines"].extend(ol.model_dump() for ol in s.orders)
            d["is_crossdock"] = d["is_crossdock"] or bool(s.is_crossdock)
            d["cross_dock_for"].extend(s.cross_dock_for)
    return list(by_code.values())


def _routes_to_demands(routes: list[Route]) -> list[dict]:
    """Rebuild demands from routes for bounded post-solve mini-solves."""
    return _stops_to_demands(stop for route in routes for stop in route.stops)


def _bulkhead_combo_label(t1: str, t2: str) -> str | None:
    """Label for two commodities sharing ONE trailer behind a removable bulkhead.

    Stricter than :func:`_doubles_temp_combo_ok`, which governs a SET where each
    trailer stays single-temp. Here the two commodities are in the same box, so
    only the pairs Aaron listed on 2026-06-05 qualify — fresh + frozen is not
    one of them.
    """
    return ALLOWED_TEMP_COMBOS.get(frozenset({t1, t2}))


def _coload_bulkhead_pairs(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> dict:
    """Put two commodities on ONE trailer, split by a removable bulkhead.

    Fleet Operations 2026-07-01: "You can combine either perishable and grocery on a
    trailer, or frozen and grocery on a single temp, single trailer. We would
    use a removable bulkhead between the refrigerated/frozen and the grocery.
    Obviously the perishable or frozen would have to be in the nose."
    2026-08-20 on R06: "Could have been combined with R20 and R18 on a 48/28
    meeting all temp zones ... cutting to loads at $3,500 will more than pay for
    the labor of both the driver and retail."
    2026-08-24 clarification: R06 did not authorize three zones. SLC uses only
    Frozen+Grocery or Perishable+Grocery in a single-temp reefer, with cold in
    the nose behind one bulkhead; SLC does not utilize dual-temp trailers.

    ``combine_compatible_demands`` already does this WITHIN one store. It never
    does it ACROSS stores, which is what Fleet Operations asked about on R16 (2026-08-14)
    and again on R06: store A's frozen in the nose, store B's grocery behind the
    bulkhead. This pass closes that gap.

    Only combo-eligible stores participate, so Aaron's "Grocery/Frozen Combo
    Stores" list still governs who may receive a bulkheaded trailer. Mutates
    ``routes`` in place (drops the two, appends the merged one).
    """
    eligible = {
        code for code, loc in locations_by_code.items()
        if getattr(loc, "combo_eligible", False)
    }
    if not eligible:
        return {"merged": 0, "loads": 0, "saved_usd": 0.0}

    combo_configs = {
        t.trailer_config for t in bundle.trailer_types
        if trailer_lengths_ft(t.trailer_config)[1]
    }
    singles = [t for t in bundle.trailer_types if t.trailer_config not in combo_configs]
    if not singles:
        return {"merged": 0, "loads": 0, "saved_usd": 0.0}
    max_single_cube = max(t.max_cube_1stop for t in singles)
    max_single_weight = max(t.max_weight_lbs for t in singles)

    def _all_stores_eligible(route: Route) -> bool:
        return bool(route.stops) and all(s.location_code in eligible for s in route.stops)

    candidates = [
        r for r in routes
        if not r.consolidated_set
        and not r.linehaul_partner_route_id
        and not trailer_lengths_ft(r.trailer_config)[1]
        and not is_combo_temp(r.temperature_group)
        and _all_stores_eligible(r)
    ]

    merged_loads = 0
    saved_usd = 0.0
    consumed: set[int] = set()
    attempts = 0

    # Heaviest first: a full load has the most to gain from a partner that fits
    # in the space it is already paying to move.
    candidates.sort(key=lambda r: r.total_weight_lbs, reverse=True)
    for i, a in enumerate(candidates):
        if id(a) in consumed:
            continue
        for b in candidates[i + 1:]:
            if id(b) in consumed:
                continue
            label = _bulkhead_combo_label(a.temperature_group, b.temperature_group)
            if label is None:
                continue
            # Same direction, or the merge is only ever going to be rejected on
            # cost after an expensive mini-solve.
            if not (set(a.states_traversed or []) & set(b.states_traversed or [])):
                continue
            if a.total_cube + b.total_cube > max_single_cube * 1.02:
                continue
            if a.total_weight_lbs + b.total_weight_lbs > max_single_weight * 1.02:
                continue
            if attempts >= DOUBLES_MERGE_MAX_ATTEMPTS:
                break
            attempts += 1
            merged = _try_coload_pair(
                a, b, label, depot_location, locations_by_code, matrix, bundle,
                combo_configs, plan_date=plan_date,
            )
            if merged is None:
                continue
            consumed.add(id(a))
            consumed.add(id(b))
            routes.append(merged)
            merged_loads += 2
            saved_usd += (
                a.estimated_cost_usd + b.estimated_cost_usd - merged.estimated_cost_usd
            )
            break
        if attempts >= DOUBLES_MERGE_MAX_ATTEMPTS:
            break

    if consumed:
        routes[:] = [r for r in routes if id(r) not in consumed]

    return {
        "merged": merged_loads // 2,
        "loads": merged_loads,
        "saved_usd": round(saved_usd, 2),
    }


def _try_coload_pair(
    a: Route,
    b: Route,
    label: str,
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    combo_configs: set[str],
    *,
    plan_date: date | None = None,
) -> Route | None:
    """Re-solve the union of two routes onto ONE bulkheaded single trailer.

    Returns the merged route when the union lands on exactly one single that
    holds On-Time and costs less than the two it replaces; else None.
    """
    demands = _routes_to_demands([a, b])
    sub_routes, _exc, _status = _solve_one_temp_group(
        label, depot_location, locations_by_code, demands, matrix, bundle,
        1,  # solver_seconds unused — time_limit_ms takes over
        extra_excluded_configs=set(combo_configs),  # one trailer, not a set
        time_limit_ms=DOUBLES_MERGE_SOLVE_MS,
        plan_date=plan_date,
    )
    if len(sub_routes) != 1:
        return None  # the union needed more than one trailer, or the solve failed
    m = sub_routes[0]
    if trailer_lengths_ft(m.trailer_config)[1]:
        return None  # safety: this pass exists to produce a single
    # On-Time is a top-level constraint (Fleet Operations 2026-07-02). Never drag an
    # on-time load late to save a truck.
    if not m.on_time and (a.on_time or b.on_time):
        return None
    # Co-loading is meant to take a truck off the road, not to buy that truck
    # back with out-of-route miles. Mark 2026-06: right-size rather than run
    # equipment around.
    if m.total_miles > a.total_miles + b.total_miles + 0.5:
        return None
    singles_cost = a.estimated_cost_usd + b.estimated_cost_usd
    if m.estimated_cost_usd >= singles_cost:
        return None
    m.temperature_group = label
    m.rightsized_from = None
    rates = effective_rates(bundle, plan_date)
    lines, total = route_cost_breakdown(
        total_miles=m.total_miles, total_minutes=m.total_minutes,
        drive_minutes=route_drive_minutes(m),
        n_stops=len(m.stops), is_combo=False, rates=rates,
    )
    m.estimated_cost_usd = round(total, 2)
    m.cost_breakdown = CostBreakdown(
        lines=[CostLine(**ln) for ln in lines],
        total=round(total, 2),
        vs_singles_usd=round(singles_cost, 2),
        saved_vs_singles_usd=round(singles_cost - total, 2),
    )
    return m


def _split_valley_stops_off_long_haul(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> dict:
    """Pull SLC-area stops off a route that also runs a long haul.

    Fleet Operations 2026-08-20 on R27: "Local UT store should not ride with MT. Waste of
    the drivers time when a local can be run on a different route and driver."
    The corridor re-cluster deliberately let valley stops ride out with any
    lane, and only ran on routes already over hours. This applies his rule
    directly and regardless of HOS: a store inside the valley is local work.
    Freed stops then join an existing local route when that is cheaper than
    running them on their own (see ``_absorb_freed_local_routes``).
    """
    depot = locations_by_code.get(depot_location.location_code, depot_location)

    def _one_way(stop: RouteStop) -> float:
        return _haversine_miles(
            depot.latitude, depot.longitude, stop.latitude, stop.longitude
        )

    rebuilt: list[Route] = []
    split_routes = 0
    freed_stops = 0
    freed_routes: list[Route] = []
    for route in routes:
        if route.consolidated_set or len(route.stops) < 2:
            rebuilt.append(route)
            continue
        valley = [s for s in route.stops if _one_way(s) < DOUBLES_ONE_WAY_MILES]
        long_haul = [s for s in route.stops if _one_way(s) >= DOUBLES_ONE_WAY_MILES]
        if not valley or not long_haul:
            rebuilt.append(route)
            continue
        # A pair that rides together stays on one route.
        if separates_together(
            rules_of(bundle),
            ([s.location_code for s in valley], [s.location_code for s in long_haul]),
        ):
            rebuilt.append(route)
            continue

        replacements: list[Route] = []
        freed_here: list[Route] = []
        failed = False
        for group in (long_haul, valley):
            sub_routes, _findings, status = _solve_one_temp_group(
                route.temperature_group,
                depot_location,
                locations_by_code,
                _stops_to_demands(group),
                matrix,
                bundle,
                1,
                time_limit_ms=DOUBLES_MERGE_SOLVE_MS,
                plan_date=plan_date,
            )
            if status != "OK" or not sub_routes:
                failed = True
                break
            replacements.extend(sub_routes)
            if group is valley:
                freed_here = sub_routes
        if failed:
            rebuilt.append(route)
            continue

        rebuilt.extend(replacements)
        freed_routes.extend(freed_here)
        split_routes += 1
        freed_stops += len(valley)

    absorbed_stops = _absorb_freed_local_routes(
        rebuilt, freed_routes, depot_location, locations_by_code, matrix, bundle,
        plan_date=plan_date,
    )
    routes[:] = rebuilt
    return {
        "split_routes": split_routes,
        "freed_stops": freed_stops,
        "absorbed_stops": absorbed_stops,
    }


def _absorb_freed_local_routes(
    routes: list[Route],
    freed: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> int:
    """Fold each route the valley split freed into nearby local work.

    The freed stops are re-solved on their own, so a lone store-mail line
    pulled off a long haul became its own truck (Denver 9/22 Fresh: 2 lb on a
    $428 route while three local routes passed within 6 miles). Each freed
    route is offered to its nearest same-group local single routes, and the
    cheapest union that fits one trailer, keeps On-Time, adds no violation and
    carries the same order lines replaces the pair. Returns stops absorbed.
    """
    from .route_validator import validate_routes

    depot = locations_by_code.get(depot_location.location_code, depot_location)
    set_configs = {
        trailer.trailer_config
        for trailer in bundle.trailer_types
        if trailer_lengths_ft(trailer.trailer_config)[1]
    }
    singles = [
        trailer for trailer in bundle.trailer_types
        if trailer.trailer_config not in set_configs
    ]
    if not freed or not singles:
        return 0
    max_single_cube = max(trailer.max_cube_1stop for trailer in singles)
    max_single_weight = max(trailer.max_weight_lbs for trailer in singles)
    all_locations = list(locations_by_code.values())

    def _is_local(route: Route) -> bool:
        return bool(route.stops) and not (
            route.consolidated_set
            or route.linehaul_partner_route_id
            or trailer_lengths_ft(route.trailer_config)[1]
        ) and all(
            _haversine_miles(depot.latitude, depot.longitude, stop.latitude, stop.longitude)
            < DOUBLES_ONE_WAY_MILES
            for stop in route.stops
        )

    def _gap(a: Route, b: Route) -> float:
        return min(
            _haversine_miles(x.latitude, x.longitude, y.latitude, y.longitude)
            for x in a.stops for y in b.stops
        )

    def _violations(group: list[Route]) -> Counter:
        return Counter(
            finding.code
            for finding in validate_routes(group, all_locations, bundle, matrix=matrix)
            if finding.severity == "VIOLATION"
        )

    def _order_ids(group: list[Route]) -> list[str]:
        return sorted(oid for route in group for stop in route.stops for oid in stop.order_ids)

    absorbed = 0
    attempts = 0
    for fragment in sorted(freed, key=lambda route: (route.total_weight_lbs, route.route_id)):
        if attempts >= LOCAL_ABSORB_MAX_ATTEMPTS:
            break
        if not any(route is fragment for route in routes) or not _is_local(fragment):
            continue
        hosts = sorted(
            (
                route for route in routes
                if route is not fragment
                and route.temperature_group == fragment.temperature_group
                and _is_local(route)
                and route.total_weight_lbs + fragment.total_weight_lbs
                <= max_single_weight * 1.02
                and route.total_cube + fragment.total_cube <= max_single_cube * 1.02
            ),
            key=lambda route: (_gap(route, fragment), route.route_id),
        )[:LOCAL_ABSORB_MAX_HOSTS]
        best: tuple[float, Route, Route] | None = None
        for host in hosts:
            if attempts >= LOCAL_ABSORB_MAX_ATTEMPTS:
                break
            attempts += 1
            pair = [host, fragment]
            merged, findings, status = _solve_one_temp_group(
                host.temperature_group,
                depot_location,
                locations_by_code,
                _routes_to_demands(pair),
                matrix,
                bundle,
                1,
                extra_excluded_configs=set_configs,
                time_limit_ms=DOUBLES_MERGE_SOLVE_MS,
                plan_date=plan_date,
            )
            if status != "OK" or findings or len(merged) != 1:
                continue
            candidate = merged[0]
            saved = (
                host.estimated_cost_usd + fragment.estimated_cost_usd
                - candidate.estimated_cost_usd
            )
            if saved <= 0.01 or (best is not None and saved <= best[0]):
                continue
            if not candidate.on_time and (host.on_time or fragment.on_time):
                continue
            if _order_ids([candidate]) != _order_ids(pair):
                continue
            if _violations([candidate]) - _violations(pair):
                continue
            best = (saved, host, candidate)
        if best is None:
            continue
        _saved, host, candidate = best
        routes[:] = [
            candidate if route is host else route
            for route in routes if route is not fragment
        ]
        absorbed += len(fragment.stops)
    return absorbed


# Re-solve settings for repairing a store pair rule: a small group of routes,
# searched deeper than a merge test is.
PAIR_REPAIR_SOLVE_MS = 2000
PAIR_REPAIR_SOLUTION_LIMITS = (DOUBLES_MERGE_SOLUTION_LIMIT, 60, 240)
PAIR_REPAIR_MAX_ROUNDS = 8


def _broken_by_temperature(group: list[Route], rules: list[dict]) -> list[list[Route]]:
    """The routes of a group a rule is broken across, one temperature group at a
    time: the store-specific combo-list mode plans each temperature group in its
    own solve, so only routes of one group can be regrouped together."""
    by_temperature: dict[str, list[Route]] = defaultdict(list)
    for route in group:
        by_temperature[route.temperature_group].append(route)
    return [
        part for routes in by_temperature.values() for part in broken_groups(routes, rules)
    ]


def _repair_store_pairs(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
    failed: set[tuple] | None = None,
) -> dict:
    """Bring a plan back inside the store pair rules.

    The base solve holds the rules as constraints, but its search stops after a
    fixed number of improving solutions, and putting a pair together can need a
    compound move (a full route gives up a store so the pair fits). Each group of
    routes a rule is broken across is re-solved on its own, a small problem where
    the rule is easy to meet, and replaces the group when the result carries the
    same order lines, raises no solver finding and breaks no rule the group's
    equipment could have kept. The rule is firm, so the replacement is kept even
    when it costs more. A group the re-solve cannot settle stays as it is and the
    route validator reports it.

    A pair that no trailer legal at both stores can carry is not searched for, and
    does not hold back the repair of another rule in its group. ``failed`` holds
    the groups an earlier call searched and could not settle, so the passes that
    call this twice do not repeat the search on freight that has not changed.
    """
    rules = rules_of(bundle)
    summary = {"repaired": 0, "unrepaired": 0}
    if not rules:
        return summary
    tried: set[frozenset[int]] = set()
    for _ in range(PAIR_REPAIR_MAX_ROUNDS):
        pending = [
            part
            for group in broken_groups(routes, rules)
            for part in _broken_by_temperature(group, rules)
            if frozenset(id(route) for route in part) not in tried
        ]
        if not pending:
            break
        group = pending[0]
        tried.add(frozenset(id(route) for route in group))
        if (
            len({route.temperature_group for route in group}) != 1
            or any(
                route.consolidated_set or route.linehaul_partner_route_id or route.relay_applied
                for route in group
            )
        ):
            continue
        demands = _routes_to_demands(group)
        order_ids = sorted(oid for route in group for stop in route.stops for oid in stop.order_ids)
        signature = tuple(sorted(
            (d["location_code"], tuple(sorted(d["order_ids"])), round(d["weight_lbs"], 1), round(d["cube"], 1))
            for d in demands
        ))
        if failed is not None and signature in failed:
            continue

        def solve(
            part: list[dict], limit: int, excluded: set[str] | None = None,
            probe: dict | None = None,
        ) -> list[Route] | None:
            rebuilt, findings, status = _solve_one_temp_group(
                group[0].temperature_group, depot_location, locations_by_code, part,
                matrix, bundle, 1,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                priority_first=priority_first,
                extra_excluded_configs=excluded,
                time_limit_ms=PAIR_REPAIR_SOLVE_MS,
                solution_limit=limit,
                plan_date=plan_date,
                pair_probe=probe,
            )
            return rebuilt if status == "OK" and rebuilt and not findings else None

        facts: dict = {}
        solve(demands, PAIR_REPAIR_SOLUTION_LIMITS[0], probe=facts)
        unholdable = set(facts.get("unholdable", ()))
        if all(key[0] in unholdable for key in break_keys(group, rules)):
            continue

        def settles(candidate: list[Route] | None) -> bool:
            return (
                candidate is not None
                and sorted(oid for route in candidate for stop in route.stops for oid in stop.order_ids) == order_ids
                and all(key[0] in unholdable for key in break_keys(candidate, rules))
            )

        replacement: list[Route] | None = None
        for limit in PAIR_REPAIR_SOLUTION_LIMITS:
            candidate = solve(demands, limit)
            if settles(candidate):
                replacement = candidate
                break
        if replacement is None:
            if failed is not None:
                failed.add(signature)
            continue
        members = {id(route) for route in group}
        first = min(index for index, route in enumerate(routes) if id(route) in members)
        routes[:] = [
            *routes[:first], *replacement,
            *(route for route in routes[first:] if id(route) not in members),
        ]
        summary["repaired"] += 1
    summary["unrepaired"] = len(broken_groups(routes, rules))
    return summary


def _operating_corridor(location: Location, *, relay_lanes: bool = True) -> str:
    """Customer-grounded corridor key used only for over-HOS reclustering."""
    district = (location.district_handle or "").strip().upper()
    if district in {"SLMONTANA", "SLHIGHLINE"}:
        return "MONTANA_HIGHLINE"
    if district == "SLBOISE":
        return "BOISE_VALLEY"
    if district:
        return district
    if not relay_lanes:
        return f"STATE:{location.state}"
    from .relay_solver import LANES
    for lane in LANES:
        if location.state in lane.states and (
            lane.max_lon is None or location.longitude <= lane.max_lon
        ):
            return (
                "BOISE_VALLEY"
                if lane.yard_short == "Sundries"
                else "MONTANA_HIGHLINE"
            )
    return f"STATE:{location.state}"


def _wyoming_with_billings(
    partitions: dict[str, list[RouteStop]], locations_by_code: dict[str, Location],
) -> bool:
    """A Wyoming load that also delivers Billings stores (provisional).

    the legacy router's October 5 Fresh plan ran Lander and Cody with Billings store
    1227 on one 53' (route 3518), so that pairing is not split into two
    corridors when every delivery still finishes inside hours (the caller
    checks that). Only Billings-area stores on the Butte corridor list qualify.
    """
    if not WYOMING_BILLINGS_PAIRING or set(partitions) != {"SLWYOMING", "MONTANA_HIGHLINE"}:
        return False
    return all(
        getattr(locations_by_code.get(stop.location_code), "wyoming_billings", False)
        for stop in partitions["MONTANA_HIGHLINE"]
    )


def _recluster_mixed_hos_corridors(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> dict[str, int]:
    """Atomically split over-HOS routes that cross operating corridors."""
    relay_lanes = profile_for_bundle(bundle).features.corridor_lanes
    rebuilt_routes: list[Route] = []
    split_routes = 0
    created_routes = 0
    failed_routes = 0

    for route in routes:
        if route.consolidated_set or not route_exceeds_solo_hos(route, bundle):
            rebuilt_routes.append(route)
            continue

        partitions: dict[str, list[RouteStop]] = {}
        for stop in route.stops:
            location = locations_by_code.get(stop.location_code)
            if location is None:
                partitions = {}
                break
            partitions.setdefault(
                _operating_corridor(location, relay_lanes=relay_lanes), [],
            ).append(stop)
        # A route may not serve two different long-haul corridors. SLC to Boise
        # to Montana is fewer miles than two out-and-backs, so the cost model
        # likes it, but it is not a route anyone will run (Fleet Operations 2026-07-17 on
        # Elko-then-MT and GJ-then-MT, again 2026-08-14 on Boise-then-MT).
        # Valley stops are not a corridor of their own: they sit on the way out
        # and may ride with any lane.
        depot = locations_by_code.get(
            depot_location.location_code, depot_location
        )

        def _is_long_haul(stops: list[RouteStop]) -> bool:
            return any(
                _haversine_miles(
                    depot.latitude, depot.longitude, s.latitude, s.longitude
                ) >= DOUBLES_ONE_WAY_MILES
                for s in stops
            )

        long_haul_corridors = [k for k, v in partitions.items() if _is_long_haul(v)]
        if len(partitions) <= 1 or len(long_haul_corridors) < 2:
            rebuilt_routes.append(route)
            continue
        if _wyoming_with_billings(partitions, locations_by_code) and route_layover_is_after_last_delivery(route, bundle):
            rebuilt_routes.append(route)
            continue

        replacements: list[Route] = []
        replacement_failed = False
        for corridor, stops in partitions.items():
            excluded_configs: set[str] = set()
            if corridor not in {"MONTANA_HIGHLINE", "BOISE_VALLEY"}:
                for trailer in bundle.trailer_types:
                    if any(
                        not trailer_allowed_for_stop(
                            trailer.trailer_config,
                            locations_by_code[stop.location_code],
                            route_is_dsd=len(stops) == 1,
                        )[0]
                        for stop in stops
                    ):
                        excluded_configs.add(trailer.trailer_config)
            sub_routes, findings, status = _solve_one_temp_group(
                route.temperature_group,
                depot_location,
                locations_by_code,
                _stops_to_demands(stops),
                matrix,
                bundle,
                1,
                extra_excluded_configs=excluded_configs,
                time_limit_ms=DOUBLES_MERGE_SOLVE_MS,
                plan_date=plan_date,
            )
            if status != "OK" or findings or not sub_routes:
                replacement_failed = True
                break
            if route.on_time and not all(candidate.on_time for candidate in sub_routes):
                replacement_failed = True
                break
            replacements.extend(sub_routes)

        original_order_ids = sorted(
            order_id for stop in route.stops for order_id in stop.order_ids
        )
        replacement_order_ids = sorted(
            order_id
            for candidate in replacements
            for stop in candidate.stops
            for order_id in stop.order_ids
        )
        freight_matches = (
            abs(sum(candidate.total_weight_lbs for candidate in replacements)
                - route.total_weight_lbs) <= 1.0
            and abs(sum(candidate.total_cube for candidate in replacements)
                    - route.total_cube) <= 0.5
            and replacement_order_ids == original_order_ids
        )
        if replacement_failed or not freight_matches:
            rebuilt_routes.append(route)
            failed_routes += 1
            continue

        rebuilt_routes.extend(replacements)
        split_routes += 1
        created_routes += len(replacements)

    routes[:] = rebuilt_routes
    return {
        "split_routes": split_routes,
        "created_routes": created_routes,
        "failed_routes": failed_routes,
    }


def _repack_same_corridor_routes(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
) -> dict[str, float | int]:
    """Repack low-utilization single-route fragments within one corridor.

    The base solve sees a whole temperature group. HOS repair then splits each
    mixed long-haul route independently by customer operating corridor. Two
    different repaired routes can therefore leave fragments in the same
    corridor that were never optimized together. Re-solve only those plain
    single-trailer fragments, and accept a replacement only when it preserves
    freight and On-Time while reducing route count/cost/miles.

    Set trailers are excluded here: their yard, component, and retail-access
    semantics belong to the dedicated consolidation and line-haul passes.
    """
    depot = locations_by_code.get(depot_location.location_code, depot_location)
    set_configs = {
        trailer.trailer_config
        for trailer in bundle.trailer_types
        if trailer_lengths_ft(trailer.trailer_config)[1]
    }
    from .relay_solver import LANES
    from .route_validator import validate_routes
    relay_lanes = profile_for_bundle(bundle).features.corridor_lanes
    groups: dict[tuple[str, str], list[Route]] = defaultdict(list)

    for route in routes:
        if (
            route.consolidated_set
            or route.linehaul_partner_route_id
            or not route.stops
            or trailer_lengths_ft(route.trailer_config)[1]
        ):
            continue
        locations = [locations_by_code.get(stop.location_code) for stop in route.stops]
        if any(location is None for location in locations):
            continue
        if relay_lanes and any(
            location is not None
            and any(
                location.state in lane.states
                and (lane.max_lon is None or location.longitude <= lane.max_lon)
                for lane in LANES
            )
            for location in locations
        ):
            continue  # dedicated relay/doubles/yard passes own supported lanes
        corridors = {
            _operating_corridor(location, relay_lanes=relay_lanes)
            for location in locations if location
        }
        if len(corridors) != 1:
            continue
        if not any(
            _haversine_miles(
                depot.latitude, depot.longitude, stop.latitude, stop.longitude,
            ) >= DOUBLES_ONE_WAY_MILES
            for stop in route.stops
        ):
            continue
        groups[(route.temperature_group, next(iter(corridors)))].append(route)

    candidates = [
        (key, group)
        for key, group in groups.items()
        if len(group) >= 2
        and any(
            route.weight_utilization < 0.55 and route.cube_utilization < 0.55
            for route in group
        )
    ]
    candidates.sort(
        key=lambda item: sum(
            route.weight_utilization < 0.55 and route.cube_utilization < 0.55
            for route in item[1]
        ),
        reverse=True,
    )

    replaced: set[int] = set()
    additions: list[Route] = []
    groups_repacked = 0
    routes_removed = 0
    miles_saved = 0.0
    cost_saved = 0.0

    for (temperature_group, _corridor), current in candidates[:CORRIDOR_REPACK_MAX_GROUPS]:
        proposed, findings, status = _solve_one_temp_group(
            temperature_group,
            depot_location,
            locations_by_code,
            _routes_to_demands(current),
            matrix,
            bundle,
            1,
            capacity_relaxation_pct=capacity_relaxation_pct,
            window_slack_minutes=window_slack_minutes,
            weather_overrides=weather_overrides,
            priority_first=priority_first,
            extra_excluded_configs=set_configs,
            time_limit_ms=CORRIDOR_REPACK_SOLVE_MS,
            plan_date=plan_date,
        )
        if status != "OK" or findings or not proposed or len(proposed) > len(current):
            continue
        def _on_time_freight(group: list[Route]) -> dict[str, tuple[float, float]]:
            totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
            for candidate in group:
                for stop in candidate.stops:
                    if stop.on_time:
                        totals[stop.location_code][0] += stop.weight_delivered_lbs
                        totals[stop.location_code][1] += stop.cube_delivered
            return {
                code: (values[0], values[1]) for code, values in totals.items()
            }

        current_on_time = _on_time_freight(current)
        proposed_on_time = _on_time_freight(proposed)
        current_statuses: dict[str, set[bool]] = defaultdict(set)
        for candidate in current:
            for stop in candidate.stops:
                current_statuses[stop.location_code].add(stop.on_time)
        mixed_status_locations = {
            code for code, statuses in current_statuses.items()
            if len(statuses) > 1
        }
        if any(
            not stop.on_time and stop.location_code in mixed_status_locations
            for candidate in proposed
            for stop in candidate.stops
        ):
            continue
        if any(
            proposed_on_time.get(code, (0.0, 0.0))[0] < weight - 1.0
            or proposed_on_time.get(code, (0.0, 0.0))[1] < cube - 0.5
            for code, (weight, cube) in current_on_time.items()
        ):
            continue

        # The customer wants the largest legal single outside the valley. Apply
        # that rule only to these fresh routes before comparing economics; a
        # second global pass here would overwrite cost credits already attached
        # to unrelated yard-linehaul partners.
        _upsize_out_of_valley_singles(
            proposed,
            depot_location,
            locations_by_code,
            bundle,
            plan_date=plan_date,
        )

        current_blockers = Counter(
            finding.code for finding in validate_routes(
                current, list(locations_by_code.values()), bundle, matrix=matrix,
            ) if finding.severity == "VIOLATION"
        )
        proposed_blockers = Counter(
            finding.code for finding in validate_routes(
                proposed, list(locations_by_code.values()), bundle, matrix=matrix,
            ) if finding.severity == "VIOLATION"
        )
        if proposed_blockers - current_blockers:
            continue

        current_order_ids = sorted(
            order_id for route in current for stop in route.stops for order_id in stop.order_ids
        )
        proposed_order_ids = sorted(
            order_id for route in proposed for stop in route.stops for order_id in stop.order_ids
        )
        freight_matches = (
            current_order_ids == proposed_order_ids
            and abs(sum(route.total_weight_lbs for route in current)
                    - sum(route.total_weight_lbs for route in proposed)) <= 1.0
            and abs(sum(route.total_cube for route in current)
                    - sum(route.total_cube for route in proposed)) <= 0.5
        )
        if not freight_matches:
            continue

        current_miles = sum(route.total_miles for route in current)
        proposed_miles = sum(route.total_miles for route in proposed)
        current_cost = sum(route.estimated_cost_usd for route in current)
        proposed_cost = sum(route.estimated_cost_usd for route in proposed)
        fewer_routes = len(proposed) < len(current)
        cheaper_same_count = (
            len(proposed) == len(current)
            and proposed_miles < current_miles - 0.5
            and proposed_cost < current_cost - 1.0
        )
        if not (fewer_routes or cheaper_same_count):
            continue
        if proposed_miles > current_miles + 0.5 or proposed_cost >= current_cost - 0.01:
            continue

        replaced.update(id(route) for route in current)
        additions.extend(proposed)
        groups_repacked += 1
        routes_removed += len(current) - len(proposed)
        miles_saved += current_miles - proposed_miles
        cost_saved += current_cost - proposed_cost

    if replaced:
        routes[:] = [route for route in routes if id(route) not in replaced] + additions

    # Valley local stops (district_handle SLLocal: 339 Tooele, 1509, 3197, 1708)
    # cannot ride on long-haul sets during the initial solve because their max
    # LCV length is 53'. Once orphaned single-store sets (such as Elko 155 or
    # Jackson 183) collapse down to 53' singles in _rightsize_trailers, offer
    # remaining SLLOCAL single-trailer routes to one outbound non-relay corridor
    # at a time (e.g. Tooele 339 on the way out I-80 to Elko 155) when doing so
    # strictly drops a route and lowers miles and cost without mixing two
    # long-haul corridors.
    if relay_lanes:
        def _plain_non_lane_single(candidate: Route) -> set[str] | None:
            if (
                candidate.consolidated_set
                or candidate.linehaul_partner_route_id
                or not candidate.stops
                or trailer_lengths_ft(candidate.trailer_config)[1]
            ):
                return None
            locs = [locations_by_code.get(s.location_code) for s in candidate.stops]
            if any(loc is None for loc in locs):
                return None
            if any(
                loc is not None
                and any(
                    loc.state in lane.states
                    and (lane.max_lon is None or loc.longitude <= lane.max_lon)
                    for lane in LANES
                )
                for loc in locs
            ):
                return None
            return {
                _operating_corridor(loc, relay_lanes=relay_lanes)
                for loc in locs if loc is not None
            }

        temp_groups = sorted({r.temperature_group for r in routes})
        for temperature_group in temp_groups:
            local_routes = [
                r for r in routes
                if r.temperature_group == temperature_group
                and _plain_non_lane_single(r) == {"SLLOCAL"}
            ]
            if not local_routes:
                continue
            outbound_by_corridor: dict[str, list[Route]] = defaultdict(list)
            for r in routes:
                if r.temperature_group != temperature_group:
                    continue
                corrs = _plain_non_lane_single(r)
                if not corrs or corrs == {"SLLOCAL"} or len(corrs - {"SLLOCAL"}) != 1:
                    continue
                if not any(
                    _haversine_miles(
                        depot.latitude, depot.longitude, s.latitude, s.longitude,
                    ) >= DOUBLES_ONE_WAY_MILES
                    for s in r.stops
                ):
                    continue
                outbound_corr = next(iter(corrs - {"SLLOCAL"}))
                if outbound_corr in {"MONTANA_HIGHLINE", "BOISE_VALLEY"}:
                    continue
                outbound_by_corridor[outbound_corr].append(r)

            ordered_corridors = sorted(
                (
                    (corr, grp)
                    for corr, grp in outbound_by_corridor.items()
                    if any(r.cube_utilization < 0.90 and r.weight_utilization < 0.90 for r in grp)
                ),
                key=lambda item: min(r.cube_utilization for r in item[1]),
            )
            for _corr, corr_routes in ordered_corridors:
                local_routes = [
                    r for r in routes
                    if r.temperature_group == temperature_group
                    and _plain_non_lane_single(r) == {"SLLOCAL"}
                ]
                if not local_routes:
                    break
                current = local_routes + [r for r in corr_routes if r in routes]
                if len(current) < 2:
                    continue
                proposed, findings, status = _solve_one_temp_group(
                    temperature_group,
                    depot_location,
                    locations_by_code,
                    _routes_to_demands(current),
                    matrix,
                    bundle,
                    1,
                    capacity_relaxation_pct=capacity_relaxation_pct,
                    window_slack_minutes=window_slack_minutes,
                    weather_overrides=weather_overrides,
                    priority_first=priority_first,
                    extra_excluded_configs=set_configs,
                    time_limit_ms=CORRIDOR_REPACK_SOLVE_MS,
                    plan_date=plan_date,
                )
                if status != "OK" or findings or not proposed or len(proposed) >= len(current):
                    continue

                def _local_on_time_freight(group: list[Route]) -> dict[str, tuple[float, float]]:
                    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
                    for candidate in group:
                        for stop in candidate.stops:
                            if stop.on_time:
                                totals[stop.location_code][0] += stop.weight_delivered_lbs
                                totals[stop.location_code][1] += stop.cube_delivered
                    return {
                        code: (values[0], values[1]) for code, values in totals.items()
                    }

                cur_ot = _local_on_time_freight(current)
                prop_ot = _local_on_time_freight(proposed)
                cur_statuses: dict[str, set[bool]] = defaultdict(set)
                for candidate in current:
                    for stop in candidate.stops:
                        cur_statuses[stop.location_code].add(stop.on_time)
                mixed_locs = {code for code, st_set in cur_statuses.items() if len(st_set) > 1}
                if any(
                    not stop.on_time and stop.location_code in mixed_locs
                    for candidate in proposed
                    for stop in candidate.stops
                ):
                    continue
                if any(
                    prop_ot.get(code, (0.0, 0.0))[0] < weight - 1.0
                    or prop_ot.get(code, (0.0, 0.0))[1] < cube - 0.5
                    for code, (weight, cube) in cur_ot.items()
                ):
                    continue

                _rightsize_trailers(
                    proposed,
                    bundle,
                    locations_by_code,
                    plan_date=plan_date,
                    preserve_long_haul_sets=False,
                )
                _upsize_out_of_valley_singles(
                    proposed,
                    depot_location,
                    locations_by_code,
                    bundle,
                    plan_date=plan_date,
                )

                cur_blockers = Counter(
                    finding.code for finding in validate_routes(
                        current, list(locations_by_code.values()), bundle, matrix=matrix,
                    ) if finding.severity == "VIOLATION"
                )
                prop_blockers = Counter(
                    finding.code for finding in validate_routes(
                        proposed, list(locations_by_code.values()), bundle, matrix=matrix,
                    ) if finding.severity == "VIOLATION"
                )
                if prop_blockers - cur_blockers:
                    continue

                cur_oids = sorted(
                    oid for route in current for stop in route.stops for oid in stop.order_ids
                )
                prop_oids = sorted(
                    oid for route in proposed for stop in route.stops for oid in stop.order_ids
                )
                if (
                    cur_oids != prop_oids
                    or abs(sum(r.total_weight_lbs for r in current) - sum(r.total_weight_lbs for r in proposed)) > 1.0
                    or abs(sum(r.total_cube for r in current) - sum(r.total_cube for r in proposed)) > 0.5
                ):
                    continue

                cur_miles = sum(r.total_miles for r in current)
                prop_miles = sum(r.total_miles for r in proposed)
                cur_cost = sum(r.estimated_cost_usd for r in current)
                prop_cost = sum(r.estimated_cost_usd for r in proposed)
                if prop_miles > cur_miles + 0.5 or prop_cost >= cur_cost - 0.01:
                    continue

                cur_ids = {id(r) for r in current}
                routes[:] = [r for r in routes if id(r) not in cur_ids] + proposed
                groups_repacked += 1
                routes_removed += len(current) - len(proposed)
                miles_saved += cur_miles - prop_miles
                cost_saved += cur_cost - prop_cost

    return {
        "groups": groups_repacked,
        "routes_removed": routes_removed,
        "miles_saved": round(miles_saved, 2),
        "cost_saved": round(cost_saved, 2),
    }


def _halve_demand(demand: dict) -> tuple[dict, dict] | None:
    """Two pieces of one store's demand for a delivery split across routes.

    Operating policy: routers move a whole commodity order and
    split an order line only when they must. Whole order lines, largest first,
    go onto the lighter piece; when one line dominates, its cases split evenly
    instead. Both pieces keep the customer's 70-cube floor.
    """
    lines = sorted(
        (dict(line) for line in demand.get("order_lines") or []),
        key=lambda line: (-float(line["cube"]), str(line["order_id"])),
    )
    total = float(demand["cube"])
    if not lines or total <= 2 * SPLIT_MIN_CUBE:
        return None

    def deal(seed_a: list[dict], seed_b: list[dict], rest: list[dict]) -> tuple[list[dict], list[dict]]:
        a, b = list(seed_a), list(seed_b)
        for line in rest:
            lighter = a if sum(float(x["cube"]) for x in a) <= sum(float(x["cube"]) for x in b) else b
            lighter.append(line)
        return a, b

    a, b = deal([], [], lines)
    cubes = sorted(sum(float(x["cube"]) for x in part) for part in (a, b))
    if cubes[0] <= SPLIT_MIN_CUBE or cubes[1] > SPLIT_DOMINANT_SHARE * total:
        big, rest = lines[0], lines[1:]
        cases = int(big.get("cases") or 0)
        if cases < 2:
            return None
        share = (cases // 2) / cases
        pallets = big.get("pallets")
        first = {**big, "weight_lbs": float(big["weight_lbs"]) * share,
                 "cube": float(big["cube"]) * share, "cases": cases // 2,
                 "pallets": None if pallets is None else float(pallets) * share}
        second = {**big, "weight_lbs": float(big["weight_lbs"]) - first["weight_lbs"],
                  "cube": float(big["cube"]) - first["cube"], "cases": cases - cases // 2,
                  "pallets": None if pallets is None else float(pallets) - first["pallets"]}
        a, b = deal([first], [second], rest)
        if min(sum(float(x["cube"]) for x in part) for part in (a, b)) <= SPLIT_MIN_CUBE:
            return None

    def piece(part: list[dict], index: int) -> dict:
        built = {
            **demand,
            "weight_lbs": sum(float(line["weight_lbs"]) for line in part),
            "cube": sum(float(line["cube"]) for line in part),
            "order_lines": part,
            "order_ids": list(dict.fromkeys(str(line["order_id"]) for line in part)),
            "split_index": index,
            "split_of": 2,
        }
        if "cases" in demand:
            built["cases"] = sum(int(line.get("cases") or 0) for line in part)
        return built

    return piece(a, 1), piece(b, 2)


def _split_stores_to_drop_loads(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
    singles_only: bool = False,
    only_with: set[int] | None = None,
) -> dict:
    """Cut a load in one area by packing its loads again, splitting a store when that is what it takes.

    Operating policy: a store may be split between routes when
    that cuts a load; otherwise splitting only adds stops and cost. Whole-store
    packing can need an extra load for a few large stores even when the freight
    fits in one fewer. Operating policy: there is no limit on
    splits, relay and DSD loads may be split too, and the store to split is the
    closest one to the DC, not the farthest.

    Loads in one temperature group and corridor form a group: plain routes, sets
    included; the loads on the Boise Valley relay lane, only when
    ``SPLIT_DROP_RELAY_LANES`` is on; and Montana loads in one
    corridor out of Butte, whose re-solve keeps every Butte turn inside one
    shift. A group whose freight could fit one route
    fewer by cube and weight is re-solved, first with its stores whole (no extra
    delivery) and then with one store in pieces, the stores closest to the DC
    first. A re-solve is kept only when the group needs one route fewer, a split
    store really rides on two routes, freight and On-Time hold, no new violation
    appears, a relay-lane group needs no more routes of any kind (set or single,
    relay or direct) and the plan costs less. A store a pair rule names, a store
    already split, the yard line-hauls and the Montana sets that cross corridors
    keep their dedicated passes. The summary counts the split stores and the
    loads they drop; ``repacks``, present only when packing a group whole cut a
    load by itself, counts the rest.

    ``singles_only`` is the second run, after the direct-doubles staffing pass
    has re-planned unstaffed sets as single trailers: it leaves sets and Montana
    loads alone, re-solves on single trailers (a staffed set stays as it is),
    and weighs the layover estimate with the cost, since no later pass does.
    ``only_with`` limits a run to the groups that hold one of those routes (by
    ``id``), the ones the staffing pass just made.

    A DC whose profile turns ``features.split_drop`` off (Denver) skips the pass: it returns an
    empty summary and leaves the routes as they are.
    """
    if not profile_for_bundle(bundle).features.split_drop:
        return {"splits": [], "routes_removed": 0, "miles_saved": 0.0, "cost_saved": 0.0}
    from .relay_solver import LANES
    from .route_validator import route_lays_over_after_delivery, validate_routes
    from .trailer_loading import stores_split_across_routes

    set_configs = {
        trailer.trailer_config for trailer in bundle.trailer_types
        if trailer_lengths_ft(trailer.trailer_config)[1]
    }
    relay_lanes = profile_for_bundle(bundle).features.corridor_lanes
    split_elsewhere = stores_split_across_routes(routes)
    # A store a pair rule names is never split between routes: half of
    # it would ride with, or apart from, the wrong stores.
    pair_codes = paired_codes(rules_of(bundle))
    butte_yard = (
        _butte_yard_matrix_code(locations_by_code, matrix)
        if profile_for_bundle(bundle).features.relays else None
    )
    drive_limit_h, duty_limit_h = solo_hos_limits(bundle)
    through = _set_through_yard(locations_by_code)
    relay_hos_codes = {"DRIVER_HOURS_EXCEEDED", "ON_DUTY_WINDOW_EXCEEDED", "LAYOVER_REQUIRED"}
    boise_lane = next((lane for lane in LANES if lane.yard_short == "Sundries"), None)
    rule = SPLIT_DROP_CUSTOMER_RULE
    rates = effective_rates(bundle, plan_date) if singles_only else None
    depot = locations_by_code.get(depot_location.location_code, depot_location)

    def layover_estimate(group: list[Route]) -> float:
        """What the group's layovers would cost; no later pass weighs it, so a run
        after the staffing pass counts it with the route cost."""
        if not singles_only or not LAYOVER_CHECK_ENABLED:
            return 0.0
        return sum(
            rates.layover_charge(route.total_minutes).total
            for route in group if route_lays_over_after_delivery(route, bundle, locations_by_code, depot)
        )

    def in_lane(location: Location, lane) -> bool:
        return location.state in lane.states and (lane.max_lon is None or location.longitude <= lane.max_lon)

    def miles_from_dc(code: str) -> float:
        try:
            return matrix.distances_miles[matrix.index_of(depot_location.location_code)][matrix.index_of(code)]
        except ValueError:
            location = locations_by_code[code]
            return _haversine_miles(
                depot_location.latitude, depot_location.longitude, location.latitude, location.longitude,
            )

    # A group's kind says which relay rules its re-solve keeps: "montana" (one
    # corridor out of Butte), "boise" (the Boise Valley lane) or "plain".
    groups: dict[tuple[str, str, str], list[Route]] = defaultdict(list)
    for route in routes:
        if route.consolidated_set or route.linehaul_partner_route_id or not route.stops:
            continue
        locations = [locations_by_code.get(stop.location_code) for stop in route.stops]
        if any(location is None for location in locations):
            continue
        if singles_only and trailer_lengths_ft(route.trailer_config)[1]:
            continue
        if butte_yard is not None and all(
            getattr(location, "relay_lane_assignment", None) == "Montana" for location in locations
        ):
            if singles_only:
                continue
            montana_corridors = corridors_on(
                [stop.location_code for stop in route.stops], locations_by_code,
            )
            if len(montana_corridors) == 1 and not has_crossing(
                [stop.location_code for stop in route.stops], locations_by_code,
            ):
                groups[(route.temperature_group, montana_corridors[0], "montana")].append(route)
            continue
        if not rule and trailer_lengths_ft(route.trailer_config)[1]:
            continue
        on_boise_lane = rule and SPLIT_DROP_RELAY_LANES and bool(relay_lanes and boise_lane) and all(
            in_lane(location, boise_lane) for location in locations
        )
        if relay_lanes and not on_boise_lane and any(
            in_lane(location, lane) for location in locations for lane in LANES
        ):
            continue
        corridors = {_operating_corridor(location, relay_lanes=relay_lanes) for location in locations if location}
        if len(corridors) == 1:
            groups[(route.temperature_group, next(iter(corridors)), "boise" if on_boise_lane else "plain")].append(route)

    # Only a group whose freight could fit one route fewer is worth a re-solve;
    # the one with the most room goes first.
    work: list[tuple[float, tuple[str, str, str], list[Route]]] = []
    for key, group in groups.items():
        if len(group) < 2:
            continue
        if only_with is not None and not any(id(route) in only_with for route in group):
            continue
        cube_cap = max(route.cube_capacity for route in group)
        weight_cap = max(route.weight_capacity_lbs for route in group)
        cube = sum(route.total_cube for route in group)
        weight = sum(route.total_weight_lbs for route in group)
        spare = (len(group) - 1) * cube_cap - cube
        if spare < 0 or weight > (len(group) - 1) * weight_cap:
            continue
        work.append((spare, key, group))
    work.sort(key=lambda item: (-item[0], item[1]))

    def violations(group: list[Route], relayed: bool) -> Counter:
        # Relay-lane loads over solo hours relay after this solve, so judge them
        # the way they go out (as the Butte shift check does).
        marked = [
            route for route in group
            if relayed and not route.relay_applied and route_exceeds_solo_hos(route, bundle)
        ]
        for route in marked:
            route.relay_applied = True
        try:
            return Counter(
                finding.code
                for finding in validate_routes(group, list(locations_by_code.values()), bundle, matrix=matrix)
                if finding.severity == "VIOLATION"
                and not (relayed and finding.code in relay_hos_codes)
            )
        finally:
            for route in marked:
                route.relay_applied = False

    def butte_turn_over(route: Route) -> bool:
        if not route_exceeds_solo_hos(route, bundle):
            return False
        loop = _yard_loop_minutes(
            [stop.location_code for stop in route.stops], butte_yard, matrix,
            through_yard=through if keeps_to_interstate(route.trailer_config, bundle) else None,
            staging_for=_staging_for(route.trailer_config, bundle),
        )
        return loop is None or loop[0] > drive_limit_h * 60.0 or loop[1] > duty_limit_h * 60.0

    def staffing(group: list[Route]) -> Counter:
        return Counter(
            (bool(trailer_lengths_ft(route.trailer_config)[1]), route_exceeds_solo_hos(route, bundle))
            for route in group
        )

    def freight(group: list[Route]) -> dict[str, tuple[float, float]]:
        totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for route in group:
            for stop in route.stops:
                for line in stop.orders:
                    totals[line.order_id][0] += line.weight_lbs
                    totals[line.order_id][1] += line.cube
        return {order_id: (values[0], values[1]) for order_id, values in totals.items()}

    def room_left(code: str, group: list[Route]) -> float:
        """The most cube a load without this store can still take."""
        return max(
            (route.cube_capacity - route.total_cube for route in group
             if all(stop.location_code != code for stop in route.stops)),
            default=0.0,
        )

    def propose(
        current: list[Route],
        baseline: Counter,
        new_demands: list[dict],
        code: str | None,
        key: tuple[str, str, str],
    ) -> list[Route] | None:
        """The group after one re-solve, or None when that is no plan to keep."""
        temperature_group, _corridor, kind = key
        montana, relayed = kind == "montana", kind != "plain"
        has_set = any(trailer_lengths_ft(route.trailer_config)[1] for route in current)
        proposed, findings, status = _solve_one_temp_group(
            temperature_group, depot_location, locations_by_code, new_demands, matrix, bundle, 1,
            capacity_relaxation_pct=capacity_relaxation_pct,
            window_slack_minutes=window_slack_minutes,
            weather_overrides=weather_overrides,
            priority_first=priority_first,
            extra_excluded_configs=None if montana or has_set else set_configs,
            time_limit_ms=SPLIT_DROP_SOLVE_MS if rule else CORRIDOR_REPACK_SOLVE_MS,
            solution_limit=SPLIT_DROP_SOLUTION_LIMIT if rule else None,
            plan_date=plan_date,
            yard_leg_hos=(butte_yard, drive_limit_h, duty_limit_h) if montana else None,
        )
        if status != "OK" or findings or not proposed or len(proposed) >= len(current):
            return None
        if code is not None:
            carrying = [route for route in proposed if any(stop.location_code == code for stop in route.stops)]
            if len(carrying) != 2 or any(
                sum(stop.location_code == code for stop in route.stops) != 1 for route in carrying
            ):
                return None
        if any(not stop.on_time for route in proposed for stop in route.stops) and all(
            stop.on_time for route in current for stop in route.stops
        ):
            return None
        if montana and any(butte_turn_over(route) for route in proposed):
            return None
        # Relay turns and direct-doubles drivers are assigned later, so a
        # relay-lane change may not need more routes of any kind (set or single,
        # relay or direct) than the routes it replaces.
        if relayed and staffing(proposed) - staffing(current):
            return None
        before, after = freight(current), freight(proposed)
        if set(before) != set(after) or any(
            abs(before[order_id][0] - after[order_id][0]) > 1.0
            or abs(before[order_id][1] - after[order_id][1]) > 0.5
            for order_id in before
        ):
            return None
        _upsize_out_of_valley_singles(
            proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
        )
        if rule and not montana:
            _upsize_out_of_valley_sets(
                proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
            )
        if violations(proposed, relayed) - baseline:
            return None
        if sum(route.estimated_cost_usd for route in proposed) + layover_estimate(proposed) >= sum(
            route.estimated_cost_usd for route in current
        ) + layover_estimate(current) - 1.0:
            return None
        return proposed

    replaced: set[int] = set()
    additions: list[Route] = []
    splits: list[tuple[str, str]] = []
    repacks: list[tuple[str, str]] = []
    saved = {"split": [0, 0.0, 0.0], "repack": [0, 0.0, 0.0]}  # routes, miles, dollars
    attempts_left = SPLIT_DROP_MAX_ATTEMPTS if rule else 4
    for _spare, key, group in work:
        temperature_group, corridor, kind = key
        current = list(group)
        group_attempts = SPLIT_DROP_ATTEMPTS_PER_GROUP
        progressed, changed = True, False
        while progressed and len(current) >= 2:
            progressed = False
            if (len(current) - 1) * max(route.cube_capacity for route in current) < sum(
                route.total_cube for route in current
            ) or sum(route.total_weight_lbs for route in current) > (len(current) - 1) * max(
                route.weight_capacity_lbs for route in current
            ):
                break
            baseline = violations(current, kind != "plain")
            candidates = closest_candidates(
                (stop for route in current for stop in route.stops),
                miles_from_dc=miles_from_dc,
                cube_floor=max(2 * SPLIT_MIN_CUBE, SPLIT_LUMP_SHARE * max(route.cube_capacity for route in current)),
                skip=lambda code: (code, temperature_group) in split_elsewhere or code in pair_codes,
                limit=SPLIT_DROP_CANDIDATES_PER_GROUP if rule else SPLIT_DROP_STORES_PER_GROUP,
                largest_first=not rule,
            )
            lane_group = kind != "plain"
            for attempt in attempt_demands(
                _routes_to_demands(current), candidates,
                halve=_halve_demand,
                room=lambda code, now=current: room_left(code, now),
                repack_first=rule and SPLIT_DROP_REPACK_FIRST and (not lane_group or SPLIT_DROP_RELAY_LANES),
                sized=rule and (not lane_group or SPLIT_DROP_RELAY_LANES),
                min_cube=SPLIT_MIN_CUBE,
            ):
                if group_attempts <= 0 or attempts_left <= 0:
                    break
                group_attempts -= 1
                attempts_left -= 1
                proposed = propose(current, baseline, attempt.demands, attempt.code, key)
                if proposed is None:
                    continue
                tally = saved["repack" if attempt.code is None else "split"]
                tally[0] += len(current) - len(proposed)
                tally[1] += sum(route.total_miles for route in current) - sum(route.total_miles for route in proposed)
                tally[2] += (
                    sum(route.estimated_cost_usd for route in current)
                    - sum(route.estimated_cost_usd for route in proposed)
                )
                if attempt.code is None:
                    repacks.append((corridor, temperature_group))
                else:
                    splits.append((attempt.code, temperature_group))
                    split_elsewhere.add((attempt.code, temperature_group))
                current = proposed
                progressed, changed = rule, True
                break
        if changed:
            replaced.update(id(route) for route in group)
            additions.extend(current)

    if replaced:
        routes[:] = [route for route in routes if id(route) not in replaced] + additions
    summary: dict = {
        "splits": splits,
        "routes_removed": saved["split"][0],
        "miles_saved": round(saved["split"][1], 2),
        "cost_saved": round(saved["split"][2], 2),
    }
    if repacks:
        summary.update({
            "repacks": repacks,
            "repack_routes_removed": saved["repack"][0],
            "repack_miles_saved": round(saved["repack"][1], 2),
            "repack_cost_saved": round(saved["repack"][2], 2),
        })
    return summary


def _split_after_staffing(
    routes: list[Route],
    routes_before: list[Route],
    split_drop: dict,
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    **settings,
) -> set[tuple[str, str]]:
    """Offer the singles the direct-doubles staffing pass just made to the split pass.

    That pass re-plans an unstaffed set on its own, as single trailers, after every
    other pass has run, so nothing has yet tried to drop a load from those singles
    and their neighbours by splitting a store. This runs the split pass again on the groups that hold one
    of them, on single trailers only, folds its counts into ``split_drop`` and
    returns the stores it split. ``routes_before`` is the plan as it stood before the
    staffing pass; the caller keeps it alive so a route's ``id`` stays its own.
    """
    if not SPLIT_DROP_AFTER_STAFFING:
        return set()
    earlier = {id(route) for route in routes_before}
    fresh = {id(route) for route in routes if id(route) not in earlier}
    if not fresh:
        return set()
    late = _split_stores_to_drop_loads(
        routes, depot_location, locations_by_code, matrix, bundle,
        singles_only=True, only_with=fresh, **settings,
    )
    split_drop["splits"] = [*split_drop["splits"], *late["splits"]]
    for key in ("routes_removed", "miles_saved", "cost_saved"):
        split_drop[key] = split_drop[key] + late[key]
    return set(late["splits"])


def _final_split_keys(keys: set[tuple[str, str]], routes: list[Route]) -> set[tuple[str, str]]:
    """Re-key a pass's ``(store, temperature group)`` splits by the labels the routes end with.

    Open mixing plans a board that has several temperatures under one label
    (``MIXED_COMMODITIES``) and gives each route the temperatures it carries only
    afterwards, so a split recorded while planning never matches the routes that
    carry it and was reported as a plain stop-count split with no note.
    """
    labels: dict[str, set[str]] = defaultdict(set)
    for route in routes:
        for stop in route.stops:
            labels[stop.location_code].add(route.temperature_group)
    return {(code, label) for code, _planned in keys for label in labels[code]}


def _check_layover_routes(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
) -> dict[str, float | int | bool]:
    """Weigh the layover estimate for routes that lay over after delivery.

    Operating policy: a layover carries no driver pay and the rate buckets
    already cover it, so route cost is unchanged. Routing should still see that
    a plan needing a layover (a hotel for a day cab, plus meals) costs more than
    a same-day plan, and the base solve cannot: it has no hours limit. Each
    layover route is re-solved alone and with its nearest same-temperature
    routes under a same-day 11/14 limit. A same-day plan replaces the current
    routes only when it carries the same freight, keeps every on-time delivery
    on time, adds no blocker, and is cheaper than the current routes plus their
    layover estimates. Sets, yard line-hauls and relay-lane stores keep their
    dedicated passes, as in the corridor repack.
    """
    summary: dict[str, float | int | bool] = {
        "enabled": LAYOVER_CHECK_ENABLED,
        "checked": 0,
        "replanned_groups": 0,
        "layovers_avoided": 0,
        "saved_usd": 0.0,
        "beyond_same_day": 0,
        "costlier": 0,
        "no_same_day_plan": 0,
        "not_checked": 0,
        "by_store_rule": 0,
    }
    if not LAYOVER_CHECK_ENABLED or not routes:
        return summary
    from .relay_solver import LANES
    from .route_validator import route_lays_over_after_delivery, validate_routes

    rates = effective_rates(bundle, plan_date)
    drive_limit_h, duty_limit_h = solo_hos_limits(bundle)
    depot = locations_by_code.get(depot_location.location_code, depot_location)
    relay_lanes = profile_for_bundle(bundle).features.corridor_lanes
    set_configs = {
        trailer.trailer_config
        for trailer in bundle.trailer_types
        if trailer_lengths_ft(trailer.trailer_config)[1]
    }
    all_locations = list(locations_by_code.values())
    try:
        depot_index = matrix.index_of(depot.location_code)
    except ValueError:
        return summary

    def lays_over(route: Route) -> bool:
        return route_lays_over_after_delivery(route, bundle, locations_by_code, depot)

    def layover_estimate(group: list[Route]) -> float:
        return sum(
            rates.layover_charge(route.total_minutes).total
            for route in group if lays_over(route)
        )

    def one_way_miles(stop: RouteStop) -> float:
        return _haversine_miles(depot.latitude, depot.longitude, stop.latitude, stop.longitude)

    def eligible(route: Route) -> bool:
        if (
            route.consolidated_set
            or route.linehaul_partner_route_id
            or not route.stops
            or trailer_lengths_ft(route.trailer_config)[1]
        ):
            return False
        stop_locations = [locations_by_code.get(stop.location_code) for stop in route.stops]
        if any(location is None for location in stop_locations):
            return False
        return not (relay_lanes and any(
            location.state in lane.states
            and (lane.max_lon is None or location.longitude <= lane.max_lon)
            for location in stop_locations for lane in LANES
        ))

    def round_trip_beyond_same_day(stop: RouteStop) -> float | None:
        """Driving hours of a dedicated round trip that cannot finish in hours."""
        try:
            here = matrix.index_of(stop.location_code)
        except ValueError:
            return None
        drive = matrix.times_minutes[depot_index][here] + matrix.times_minutes[here][depot_index]
        if drive > drive_limit_h * 60 or drive + service_minutes_for(bundle) > duty_limit_h * 60:
            return drive / 60
        return None

    def gap_miles(a: Route, b: Route) -> float:
        return min(
            _haversine_miles(s.latitude, s.longitude, t.latitude, t.longitude)
            for s in a.stops for t in b.stops
        )

    def same_freight(current: list[Route], proposed: list[Route]) -> bool:
        return (
            sorted(o for r in current for s in r.stops for o in s.order_ids)
            == sorted(o for r in proposed for s in r.stops for o in s.order_ids)
            and abs(sum(r.total_weight_lbs for r in current)
                    - sum(r.total_weight_lbs for r in proposed)) <= 1.0
            and abs(sum(r.total_cube for r in current)
                    - sum(r.total_cube for r in proposed)) <= 0.5
        )

    def keeps_windows(current: list[Route], proposed: list[Route]) -> bool:
        on_time = {s.location_code for r in current for s in r.stops if s.on_time}
        return not any(
            not s.on_time and s.location_code in on_time
            for r in proposed for s in r.stops
        )

    def keeps_local_work_local(proposed: list[Route]) -> bool:
        # Fleet Operations 2026-08-20: a valley store does not ride with a long haul.
        for r in proposed:
            miles = [one_way_miles(s) for s in r.stops]
            if len(miles) > 1 and min(miles) < DOUBLES_ONE_WAY_MILES <= max(miles):
                return False
        return True

    def blockers(group: list[Route]) -> Counter:
        return Counter(
            finding.code
            for finding in validate_routes(group, all_locations, bundle, matrix=matrix)
            if finding.severity == "VIOLATION"
        )

    replaced: set[int] = set()
    group_of: dict[int, int] = {}
    replacement_groups: list[list[Route]] = []
    kept_as: dict[int, str] = {}

    def keep(route: Route, reason: str, note: str) -> None:
        summary[reason] += 1
        kept_as[id(route)] = reason
        route.layover_decision = note

    for route in [candidate for candidate in routes if lays_over(candidate)]:
        if id(route) in replaced:
            continue
        by_rule = layover_stores_on_route(route, bundle)
        if by_rule:
            # Operating policy: a same-day plan cannot take the
            # layover off a route that serves one of these stores.
            keep(route, "by_store_rule", (
                f"Kept as a layover: {store_phrase(by_rule)} "
                f"{'always lays' if len(by_rule) == 1 else 'always lay'} over "
                f"({layover_source(bundle)}), so no same-day plan was weighed."
            ))
            continue
        if not eligible(route):
            keep(route, "not_checked", (
                "Not re-checked for a same-day plan: sets, yard line-hauls and "
                "relay-lane stores keep their dedicated passes."
            ))
            continue
        if int(summary["checked"]) >= LAYOVER_CHECK_MAX_ROUTES:
            keep(route, "not_checked", (
                "Not re-checked for a same-day plan: the check stops after "
                f"{LAYOVER_CHECK_MAX_ROUTES} layover routes per plan."
            ))
            continue
        summary["checked"] += 1

        far = next(
            (
                (stop, hours) for stop in route.stops
                if (hours := round_trip_beyond_same_day(stop)) is not None
            ),
            None,
        )
        if far is not None:
            keep(route, "beyond_same_day", (
                f"Kept: {far[0].location_code} alone is a {far[1]:.1f} h driving "
                "round trip from the DC, so no same-day plan can serve it."
            ))
            continue

        neighbours = sorted(
            (
                other for other in routes
                if other is not route
                and id(other) not in replaced
                and other.temperature_group == route.temperature_group
                and eligible(other)
                and not layover_stores_on_route(other, bundle)
                and all(one_way_miles(stop) >= DOUBLES_ONE_WAY_MILES for stop in other.stops)
            ),
            key=lambda other: gap_miles(route, other),
        )[:LAYOVER_CHECK_NEIGHBOURS]

        best: tuple[float, list[Route], list[Route], float, float] | None = None
        for current in [[route], *([route, other] for other in neighbours)]:
            proposed, findings, status = _solve_one_temp_group(
                route.temperature_group,
                depot_location,
                locations_by_code,
                _routes_to_demands(current),
                matrix,
                bundle,
                1,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                priority_first=priority_first,
                extra_excluded_configs=set_configs,
                time_limit_ms=LAYOVER_CHECK_SOLVE_MS,
                plan_date=plan_date,
                same_day_hos=(drive_limit_h, duty_limit_h),
            )
            if status != "OK" or findings or not proposed:
                continue
            if any(route_exceeds_solo_hos(candidate, bundle) for candidate in proposed):
                continue
            if not (
                same_freight(current, proposed)
                and keeps_windows(current, proposed)
                and keeps_local_work_local(proposed)
            ):
                continue
            # Same final-plan rule the corridor repack applies to fresh routes.
            _upsize_out_of_valley_singles(
                proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
            )
            if blockers(proposed) - blockers(current):
                continue
            current_cost = sum(r.estimated_cost_usd for r in current)
            proposed_cost = sum(r.estimated_cost_usd for r in proposed)
            avoided = layover_estimate(current) - layover_estimate(proposed)
            saving = current_cost + avoided - proposed_cost
            if best is None or saving > best[0] + 1e-9:
                best = (saving, current, proposed, proposed_cost - current_cost, avoided)

        if best is None:
            keep(route, "no_same_day_plan", (
                "Kept: no same-day plan was found that keeps this freight on "
                "time and legal."
            ))
            continue
        saving, current, proposed, extra, avoided = best
        if saving <= LAYOVER_CHECK_MIN_SAVING_USD:
            keep(route, "costlier", (
                f"Kept: the cheapest same-day plan found costs ${extra:,.0f} more "
                f"to run, more than the ${avoided:,.0f} layover estimate it would avoid."
            ))
            continue

        current_cost = sum(r.estimated_cost_usd for r in current)
        note = (
            f"Re-planned to return the same day: the layover plan for this freight "
            f"cost ${current_cost:,.0f} plus a ${avoided:,.0f} layover estimate; "
            f"this plan costs ${current_cost + extra:,.0f}."
        )
        for index, new_route in enumerate(proposed, 1):
            new_route.route_id = f"LAYOVERCHECK-{len(replacement_groups) + 1:02d}-{index:02d}"
            new_route.layover_decision = note
        summary["replanned_groups"] += 1
        summary["layovers_avoided"] += sum(1 for r in current if lays_over(r))
        summary["saved_usd"] += saving
        for old in current:
            replaced.add(id(old))
            group_of[id(old)] = len(replacement_groups)
            # A neighbour kept earlier on its own can be re-planned with this route.
            if (reason := kept_as.pop(id(old), None)) is not None:
                summary[reason] -= 1
        replacement_groups.append(proposed)

    if replacement_groups:
        rebuilt: list[Route] = []
        inserted: set[int] = set()
        for route in routes:
            group = group_of.get(id(route))
            if group is None:
                rebuilt.append(route)
            elif group not in inserted:
                rebuilt.extend(replacement_groups[group])
                inserted.add(group)
        routes[:] = rebuilt
    summary["saved_usd"] = round(float(summary["saved_usd"]), 2)
    return summary


def _layover_consideration(
    summary: dict,
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> str | None:
    """Plan-level note on the layover estimate and what the layover check did."""
    from .route_validator import route_lays_over_after_delivery

    rates = effective_rates(bundle, plan_date)
    depot = locations_by_code.get(depot_location.location_code, depot_location)
    layovers = [
        route for route in routes
        if route_lays_over_after_delivery(route, bundle, locations_by_code, depot)
    ]
    avoided = int(summary.get("layovers_avoided", 0))
    if not layovers and not avoided:
        return None
    text = (
        "Layover cost: a layover after the last delivery "
        "carries no driver pay and is not added to route or plan cost. "
    )
    if summary.get("enabled"):
        text += (
            f"Route building weighs an estimated ${rates.layover_hotel:,.0f} hotel "
            f"(day cab assumed) plus ${rates.layover_meal_allowance:,.0f} in meals per "
            f"{rates.meal_period_hours:g} h away, counting the "
            f"{rates.layover_rest_hours:g} h rest, so a plan that needs a layover "
            "is not treated as equal to a same-day plan."
        )
    else:
        text += "The layover check is off, so route building ignores layover cost."
    if avoided:
        text += (
            f" Re-planned {avoided} layover route(s) to return the same day, about "
            f"${float(summary.get('saved_usd', 0.0)):,.0f} cheaper including the "
            "layover estimate."
        )
    if layovers:
        estimate = sum(rates.layover_charge(route.total_minutes).total for route in layovers)
        by_rule = [route for route in layovers if layover_stores_on_route(route, bundle)]
        rule_stores = sorted_codes({
            code for route in by_rule for code in layover_stores_on_route(route, bundle)
        })
        text += (
            f" {len(layovers)} route(s) still lay over after the last delivery "
            f"(estimate ${estimate:,.0f}, not in the plan total)"
        )
        parts = [
            f"{count} {reason}"
            for count, reason in (
                (len(by_rule),
                 f"serving a store that always lays over ({', '.join(rule_stores)}; "
                 f"{layover_source(bundle)})"),
                (int(summary.get("beyond_same_day", 0)),
                 "with a store beyond a same-day round trip on its own"),
                (int(summary.get("costlier", 0)),
                 "where the cheapest same-day plan found costs more than the layover"),
                (int(summary.get("no_same_day_plan", 0)),
                 "with no same-day plan that keeps the freight on time and legal"),
                (int(summary.get("not_checked", 0)),
                 "not re-checked (sets, yard line-hauls, relay-lane stores or the per-plan limit)"),
            )
            if count
        ]
        text += (": " + "; ".join(parts) + ".") if parts else "."
    return text + " Next-day driver, tractor and trailer effects are not modeled."


def _butte_yard_matrix_code(
    locations_by_code: dict[str, Location], matrix: CostMatrix,
) -> str | None:
    """Matrix code of the Butte yard, or None when the plan's matrix has no yard."""
    from .relay_solver import MONTANA, _resolve_lane

    code = _resolve_lane(MONTANA, list(locations_by_code.values()))[0].yard_matrix_code
    try:
        matrix.index_of(code)
    except ValueError:
        return None
    return code


def _set_through_yard(locations_by_code: dict[str, Location]):
    """A set of doubles goes back through Butte between Montana corridors
    (2026-10-05 and 2026-10-09)."""
    return lambda a, b: crosses_corridors(locations_by_code.get(a), locations_by_code.get(b))


def _partition_by_corridor(
    demands: list[dict], locations_by_code: dict[str, Location],
) -> tuple[dict[str, list[dict]], list[dict]]:
    """Demands by corridor out of Butte (Lewistown and the stores it may share a
    load with in a group of their own, 2026-10-09), and Butte's own stores and
    Dillon apart in a list of their own."""
    groups = split_groups((d["location_code"] for d in demands), locations_by_code)
    parts: dict[str, list[dict]] = {}
    hub: list[dict] = []
    for demand in demands:
        group = groups[str(demand["location_code"])]
        if group is None:
            hub.append(demand)
        else:
            parts.setdefault(group, []).append(demand)
    return parts, hub


def _corridor_detour_usd(
    route: Route, locations_by_code: dict[str, Location], matrix: CostMatrix,
    yard_code: str | None, rates: Rates, bundle: ConstraintBundle,
) -> tuple[float, float]:
    """Miles and dollars a set of doubles adds on its Butte delivery turn by going
    back through the yard between corridors: its best turn as the set drives it, less its best turn on the
    shortest roads. Zero for a single trailer or a set that crosses no corridor."""
    if yard_code is None or not keeps_to_interstate(route.trailer_config, bundle):
        return 0.0, 0.0
    codes = [stop.location_code for stop in route.stops]
    if not has_crossing(codes, locations_by_code):
        return 0.0, 0.0
    through = _set_through_yard(locations_by_code)

    def extra(table) -> float:
        as_set = _best_yard_loop(codes, yard_code, matrix, table, through)
        shortest = _best_yard_loop(codes, yard_code, matrix, table)
        if as_set is None or shortest is None:
            return 0.0
        return max(0.0, as_set[0] - shortest[0])

    miles = extra(matrix.distances_miles)
    if rates.minute_card is not None:
        return miles, extra(matrix.times_minutes) * rates.minute_card.drive_per_minute
    return miles, miles * rates.cpm_doubles


def _best_yard_loop(
    stop_codes: list[str],
    yard_code: str,
    matrix: CostMatrix,
    table: list[list[float]],
    through_yard=None,
) -> tuple[float, list[int]] | None:
    """Least ``table`` total of a yard -> stores -> yard loop and its order.

    Exact through BUTTE_SHIFT_EXACT_ORDER_MAX_STOPS stops, then nearest
    neighbour and 2-opt. ``through_yard(a, b)`` marks store pairs a set of
    doubles reaches only back through the yard (Montana corridors, Acme
    2026-10-05). None when a code is off the matrix.
    """
    try:
        yard = matrix.index_of(yard_code)
        nodes = [matrix.index_of(code) for code in stop_codes]
    except ValueError:
        return None

    def arc(previous: int | None, position: int) -> float:
        if previous is None:
            return table[yard][nodes[position]]
        direct = table[nodes[previous]][nodes[position]]
        if through_yard is not None and through_yard(stop_codes[previous], stop_codes[position]):
            return max(direct, table[nodes[previous]][yard] + table[yard][nodes[position]])
        return direct

    def total(order) -> float:
        value, previous = 0.0, None
        for position in order:
            value += arc(previous, position)
            previous = position
        return value + (table[nodes[previous]][yard] if previous is not None else 0.0)

    count = len(nodes)
    if count <= BUTTE_SHIFT_EXACT_ORDER_MAX_STOPS:
        best = list(min(permutations(range(count)), key=total))
    else:
        remaining = list(range(count))
        best = []
        previous = None
        while remaining:
            closest = min(remaining, key=lambda position: arc(previous, position))
            best.append(closest)
            remaining.remove(closest)
            previous = closest
        improved = True
        while improved:
            improved = False
            for i in range(count - 1):
                for j in range(i + 1, count):
                    candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                    if total(candidate) < total(best) - 1e-9:
                        best, improved = candidate, True
    return total(best), best


def _staging_for(trailer_config: str, bundle: ConstraintBundle):
    """The minutes a delivery adds for the staging breaks on a set's Butte turn, or None for a trailer that does not break."""
    if not staging_minutes(trailer_config, bundle):
        return None
    return lambda previous, code: staging_extra(previous, code, trailer_config, bundle)


def _yard_loop_minutes(
    stop_codes: list[str],
    yard_code: str,
    matrix: CostMatrix,
    through_yard=None,
    staging_for=None,
) -> tuple[float, float, list[str]] | None:
    """Driving and duty minutes of the best yard -> stores -> yard order.

    Measured as the relay plan measures a delivery turn: matrix drive time, plus
    30 minutes per stop for duty, plus the staging breaks of a set of 40s: ``staging_for(previous store, store)``
    returns the minutes a delivery adds. Exact through
    BUTTE_SHIFT_EXACT_ORDER_MAX_STOPS stops, then nearest neighbour and 2-opt.
    None when a code is off the matrix. ``through_yard(a, b)`` marks store pairs
    a set of doubles reaches only back through the yard (Montana corridors,
    Acme 2026-10-05 and 2026-10-09).
    """
    found = _best_yard_loop(stop_codes, yard_code, matrix, matrix.times_minutes, through_yard)
    if found is None:
        return None
    minutes, best = found
    ordered = [stop_codes[p] for p in best]
    extra, previous = 0.0, None
    for code in ordered:
        extra += staging_for(previous, code) if staging_for else 0.0
        previous = code
    return minutes, minutes + SERVICE_TIME_MIN * len(stop_codes) + extra, ordered


def _check_butte_shift_routes(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
) -> dict[str, float | int | bool | str]:
    """Regroup intact Butte loads whose delivery turn cannot finish in a shift.

    Operating policy: every relay-eligible Montana store can be
    delivered from the Butte yard and back in one shift with proper sequencing,
    and a route that cannot get back to Butte the same day has put together
    stores that are not viable. Montana loads stay intact after the relay, so
    one Butte driver runs yard -> stores -> yard, a leg the base solve cannot
    see. A load whose best-ordered turn is over the 11/14 limit is re-solved
    alone and with its nearest Montana routes of the same temperature, with the
    limit measured on the yard turn. The cheapest regrouping that carries the
    same freight, keeps every on-time delivery on time, adds no blocker and fits
    every turn replaces it, even when it costs more.
    """
    summary: dict[str, float | int | bool | str] = {
        "enabled": BUTTE_SHIFT_CHECK_ENABLED,
        "yards": "",
        "over_shift": 0,
        "regrouped_groups": 0,
        "loads_fixed": 0,
        "routes_added": 0,
        "extra_cost_usd": 0.0,
        "store_beyond_shift": 0,
        "no_regroup": 0,
        "not_checked": 0,
    }
    if not routes or not profile_for_bundle(bundle).features.relays:
        return summary
    from .relay_solver import LANES, _resolve_lane, route_relay_lane
    from .route_validator import validate_routes

    all_locations = list(locations_by_code.values())
    depot = locations_by_code.get(depot_location.location_code, depot_location)
    drive_limit_h, duty_limit_h = solo_hos_limits(bundle)
    # Intact-delivery lanes only. Boise Valley loads break at Sundries and can
    # use several delivery drivers, so their grouping is not the problem.
    yards: dict[str, tuple[str, str]] = {}
    for lane in LANES:
        if lane.break_sets_for_delivery:
            continue
        yard_code = _resolve_lane(lane, all_locations)[0].yard_matrix_code
        try:
            matrix.index_of(yard_code)
        except ValueError:
            continue
        yards[lane.name] = (yard_code, lane.yard_short)
    if not yards:
        return summary
    summary["yards"] = ", ".join(short for _code, short in yards.values())

    # Hours the relay itself covers. Every Montana load busts solo hours from
    # the DC, so splitting one into two repeats these on both halves.
    relay_hos_codes = {"DRIVER_HOURS_EXCEEDED", "ON_DUTY_WINDOW_EXCEEDED", "LAYOVER_REQUIRED"}

    def intact_lane(route: Route) -> str | None:
        if route.consolidated_set or route.linehaul_partner_route_id or not route.stops:
            return None
        lane = route_relay_lane(route, locations_by_code, depot)
        return lane.name if lane is not None and lane.name in yards else None

    def turn(route: Route, lane_name: str) -> tuple[float, float, list[str]] | None:
        return _yard_loop_minutes(
            [stop.location_code for stop in route.stops], yards[lane_name][0], matrix,
            through_yard=(
                _set_through_yard(locations_by_code)
                if keeps_to_interstate(route.trailer_config, bundle) else None
            ),
            staging_for=_staging_for(route.trailer_config, bundle),
        )

    def over(loop: tuple[float, float, list[str]]) -> bool:
        return loop[0] > drive_limit_h * 60.0 or loop[1] > duty_limit_h * 60.0

    def gap_miles(a: Route, b: Route) -> float:
        return min(
            _haversine_miles(s.latitude, s.longitude, t.latitude, t.longitude)
            for s in a.stops for t in b.stops
        )

    def same_freight(current: list[Route], proposed: list[Route]) -> bool:
        return (
            sorted(o for r in current for s in r.stops for o in s.order_ids)
            == sorted(o for r in proposed for s in r.stops for o in s.order_ids)
            and abs(sum(r.total_weight_lbs for r in current)
                    - sum(r.total_weight_lbs for r in proposed)) <= 1.0
            and abs(sum(r.total_cube for r in current)
                    - sum(r.total_cube for r in proposed)) <= 0.5
        )

    def keeps_windows(current: list[Route], proposed: list[Route]) -> bool:
        on_time = {s.location_code for r in current for s in r.stops if s.on_time}
        return not any(
            not s.on_time and s.location_code in on_time
            for r in proposed for s in r.stops
        )

    def blockers(group: list[Route]) -> Counter:
        # The relay pass marks every relay-lane load that busts solo hours as a
        # relay after this solve, which also takes it out of direct-doubles
        # staffing. Validate the group the way it will go out.
        marked = [
            route for route in group
            if not route.relay_applied and intact_lane(route) is not None
            and route_exceeds_solo_hos(route, bundle)
        ]
        for route in marked:
            route.relay_applied = True
        try:
            return Counter(
                finding.code
                for finding in validate_routes(group, all_locations, bundle, matrix=matrix)
                if finding.severity == "VIOLATION" and finding.code not in relay_hos_codes
            )
        finally:
            for route in marked:
                route.relay_applied = False

    candidates: list[tuple[Route, str, tuple[float, float, list[str]]]] = []
    for route in routes:
        lane_name = intact_lane(route)
        if lane_name is None or not route_exceeds_solo_hos(route, bundle):
            continue
        loop = turn(route, lane_name)
        if loop is not None and over(loop):
            candidates.append((route, lane_name, loop))
    summary["over_shift"] = len(candidates)
    if not BUTTE_SHIFT_CHECK_ENABLED:
        return summary
    over_ids = {id(route) for route, _lane, _loop in candidates}

    replaced: set[int] = set()
    group_of: dict[int, int] = {}
    replacement_groups: list[list[Route]] = []
    kept_as: dict[int, str] = {}
    checked = 0

    def keep(route: Route, reason: str, note: str) -> None:
        summary[reason] += 1
        kept_as[id(route)] = reason
        route.butte_shift_decision = note

    for route, lane_name, loop in candidates:
        if id(route) in replaced:
            continue
        yard_code, yard_short = yards[lane_name]
        need = (
            f"its {yard_short} delivery turn needs {loop[0] / 60:.1f} h driving / "
            f"{loop[1] / 60:.1f} h duty against the {drive_limit_h:g} h / "
            f"{duty_limit_h:g} h limits"
        )
        if checked >= BUTTE_SHIFT_CHECK_MAX_ROUTES:
            keep(route, "not_checked", (
                f"Not regrouped: {need}, and the check stops after "
                f"{BUTTE_SHIFT_CHECK_MAX_ROUTES} loads per plan."
            ))
            continue
        checked += 1

        far = next(
            (
                (stop.location_code, alone) for stop in route.stops
                if (alone := _yard_loop_minutes([stop.location_code], yard_code, matrix))
                is not None and over(alone)
            ),
            None,
        )
        if far is not None:
            keep(route, "store_beyond_shift", (
                f"Kept: {far[0]} alone is a {far[1][0] / 60:.1f} h driving round trip "
                f"from {yard_short}, so no grouping fits one {yard_short} shift. "
                "Acme expects every relay-eligible Montana store to fit, so "
                "check this store's relay group."
            ))
            continue

        neighbours = sorted(
            (
                other for other in routes
                if other is not route
                and id(other) not in replaced
                and other.temperature_group == route.temperature_group
                and intact_lane(other) == lane_name
            ),
            key=lambda other: gap_miles(route, other),
        )[:BUTTE_SHIFT_CHECK_NEIGHBOURS]

        groups = [[route], *([route, other] for other in neighbours)]

        def solve_demands(demands: list[dict]) -> list[Route] | None:
            proposed, findings, status = _solve_one_temp_group(
                route.temperature_group,
                depot_location,
                locations_by_code,
                demands,
                matrix,
                bundle,
                1,
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                priority_first=priority_first,
                time_limit_ms=BUTTE_SHIFT_CHECK_SOLVE_MS,
                plan_date=plan_date,
                yard_leg_hos=(yard_code, drive_limit_h, duty_limit_h),
            )
            return proposed if status == "OK" and not findings and proposed else None

        def accepted(current: list[Route], proposed: list[Route]) -> tuple[float, list[Route]] | None:
            """The proposal and what it costs more than the group it replaces, or
            None when it does not carry the freight on time and legal in a shift."""
            if not (same_freight(current, proposed) and keeps_windows(current, proposed)):
                return None
            if any(
                route_exceeds_solo_hos(candidate, bundle)
                and (
                    intact_lane(candidate) != lane_name
                    or (loop_after := turn(candidate, lane_name)) is None
                    or over(loop_after)
                )
                for candidate in proposed
            ):
                return None
            # Same final-plan trailer rules the other re-solve passes apply. A
            # set upsized onto uncertified Montana retail access (40+40) would
            # add a blocker, so fall back to the set the solve picked.
            as_solved = [candidate.model_copy(deep=True) for candidate in proposed]
            _upsize_out_of_valley_singles(
                proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
            )
            _upsize_out_of_valley_sets(
                proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
            )
            already = blockers(current)
            if blockers(proposed) - already:
                _upsize_out_of_valley_singles(
                    as_solved, depot_location, locations_by_code, bundle, plan_date=plan_date,
                )
                if blockers(as_solved) - already:
                    return None
                proposed = as_solved
            return (
                sum(r.estimated_cost_usd for r in proposed)
                - sum(r.estimated_cost_usd for r in current),
                proposed,
            )

        best: tuple[float, list[Route], list[Route]] | None = None
        for current in groups:
            proposed = solve_demands(_routes_to_demands(current))
            if proposed is None:
                continue
            found = accepted(current, proposed)
            if found is not None and (best is None or found[0] < best[0] - 1e-9):
                best = (found[0], current, found[1])

        if best is None:
            # The re-solve measures the yard turn on the shortest roads, so it can
            # keep returning a group a set only drives by going back through Butte
            # between corridors. Try each group
            # one corridor at a time, Butte's own stores and Dillon with the
            # first, even where that needs another route: this load is not viable.
            for current in groups:
                parts, hub = _partition_by_corridor(_routes_to_demands(current), locations_by_code)
                if len(parts) < 2:
                    continue
                pieces: list[Route] = []
                for index, key in enumerate(sorted(parts)):
                    piece = solve_demands(parts[key] + (hub if index == 0 else []))
                    if piece is None:
                        pieces = []
                        break
                    pieces.extend(piece)
                if not pieces:
                    continue
                found = accepted(current, pieces)
                if found is not None and (best is None or found[0] < best[0] - 1e-9):
                    best = (found[0], current, found[1])

        if best is None:
            keep(route, "no_regroup", (
                f"Kept: {need}, and no regrouping was found that fits one "
                f"{yard_short} shift and keeps this freight on time and legal."
            ))
            continue
        extra, current, proposed = best
        if extra > 0.5:
            price = f"This plan costs ${extra:,.0f} more to run."
        elif extra < -0.5:
            price = f"This plan costs ${-extra:,.0f} less to run."
        else:
            price = "Run cost is unchanged."
        note = (
            f"Regrouped so the {yard_short} driver delivers and gets back in one "
            f"shift: the earlier load was over, because {need}. "
            f"{price}"
        )
        for index, new_route in enumerate(proposed, 1):
            new_route.route_id = f"BUTTESHIFT-{len(replacement_groups) + 1:02d}-{index:02d}"
            new_route.butte_shift_decision = note
        summary["regrouped_groups"] += 1
        summary["loads_fixed"] += sum(1 for old in current if id(old) in over_ids)
        summary["routes_added"] += len(proposed) - len(current)
        summary["extra_cost_usd"] += extra
        for old in current:
            replaced.add(id(old))
            group_of[id(old)] = len(replacement_groups)
            if (reason := kept_as.pop(id(old), None)) is not None:
                summary[reason] -= 1
        replacement_groups.append(proposed)

    if replacement_groups:
        rebuilt: list[Route] = []
        inserted: set[int] = set()
        for route in routes:
            group = group_of.get(id(route))
            if group is None:
                rebuilt.append(route)
            elif group not in inserted:
                rebuilt.extend(replacement_groups[group])
                inserted.add(group)
        routes[:] = rebuilt
    summary["extra_cost_usd"] = round(float(summary["extra_cost_usd"]), 2)
    return summary


def _butte_shift_consideration(summary: dict) -> str | None:
    """Plan-level note on what the Butte shift check found and did."""
    found = int(summary.get("over_shift", 0))
    if not found:
        return None
    yards = str(summary.get("yards") or "Butte")
    text = (
        f"{yards} delivery shift: every relay-eligible "
        f"Montana store can be delivered from {yards} and back in one shift with "
        f"proper sequencing, so an intact load whose {yards} turn cannot is not "
        f"viable. {found} load(s) needed more than one shift from {yards}."
    )
    if not summary.get("enabled"):
        return text + " The check is off, so the relay plan flags them only."
    fixed = int(summary.get("loads_fixed", 0))
    if fixed:
        extra = float(summary.get("extra_cost_usd", 0.0))
        added = int(summary.get("routes_added", 0))
        routes_text = f"with {added} more route(s), " if added > 0 else ""
        if extra > 0.5:
            cost_text = f"about ${extra:,.0f} more to run."
        elif extra < -0.5:
            cost_text = f"about ${-extra:,.0f} less to run."
        else:
            cost_text = "at no change in run cost."
        text += f" Regrouped {fixed} of them so every {yards} turn fits, {routes_text}{cost_text}"
    parts = [
        f"{count} {reason}"
        for count, reason in (
            (int(summary.get("store_beyond_shift", 0)),
             "with a store beyond one shift on its own (check its relay group)"),
            (int(summary.get("no_regroup", 0)),
             "with no regrouping that keeps the freight on time and legal"),
            (int(summary.get("not_checked", 0)),
             "not re-checked (per-plan limit)"),
        )
        if count
    ]
    if parts:
        text += " Still over: " + "; ".join(parts) + "."
    return text


def _regroup_mixed_corridor_sets(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
) -> dict:
    """Keep each Montana relay set in one corridor out of Butte.

    Acme 2026-10-05 (General feedback, route 3507): a set of 40s that
    delivers Deer Lodge (I-90 west) and Great Falls (I-15 north) has to go back
    through Butte between them, so routers would not group those stores. in fleet operating policy Acme said a 48/28 stays on I-15 and I-90 too, and
    that it does not route stores such as 33 with Missoula or 614 with 2106.
    The base solve prices the shorter two-lane road. A Butte relay set whose
    Butte turn is CORRIDOR_DETOUR_MIN_MILES or more longer for going back
    through the yard is
    re-solved alone, with its nearest Montana routes of the same temperature
    and with every route in its corridors: as one group, by corridor, and by
    corridor with one store split across two routes. The cheapest
    regrouping that has fewer such sets, needs no more routes of each kind
    (set or single, relay or direct), carries the same freight, keeps every
    on-time delivery on time, adds no blocker and keeps every Butte turn inside
    one shift replaces the group when it costs no more counting the detour and
    the staging breaks of a set of 40s. When none does, the cheapest
    one that leaves no set crossing replaces the group anyway
    (CORRIDOR_REGROUP_FORCE), with another route if it takes one: Acme
    does not route those stores together.
    """
    summary: dict = {
        "enabled": CORRIDOR_REGROUP_ENABLED,
        "mixed": 0,
        "detour_miles": 0.0,
        "regrouped_groups": 0,
        "sets_fixed": 0,
        "routes_added": 0,
        "cost_change_usd": 0.0,
        "forced": 0,
        "kept": 0,
        "splits": [],
    }
    if not routes or not profile_for_bundle(bundle).features.relays:
        return summary
    yard_code = _butte_yard_matrix_code(locations_by_code, matrix)
    if yard_code is None:
        return summary
    from .route_validator import validate_routes
    from .trailer_loading import stores_split_across_routes

    rates = effective_rates(bundle, plan_date)
    all_locations = list(locations_by_code.values())
    drive_limit_h, duty_limit_h = solo_hos_limits(bundle)
    through = _set_through_yard(locations_by_code)
    relay_hos_codes = {"DRIVER_HOURS_EXCEEDED", "ON_DUTY_WINDOW_EXCEEDED", "LAYOVER_REQUIRED"}

    def codes(route: Route) -> list[str]:
        return [stop.location_code for stop in route.stops]

    def corridors(route: Route) -> list[str]:
        return corridors_on(codes(route), locations_by_code)

    def is_set(route: Route) -> bool:
        return bool(trailer_lengths_ft(route.trailer_config)[1])

    def on_interstate(route: Route) -> bool:
        return keeps_to_interstate(route.trailer_config, bundle)

    def montana(route: Route) -> bool:
        return bool(route.stops) and all(
            getattr(locations_by_code.get(code), "relay_lane_assignment", None) == "Montana"
            for code in codes(route)
        )

    def movable(route: Route) -> bool:
        return montana(route) and not route.consolidated_set and not route.linehaul_partner_route_id

    detours: dict[tuple[str, tuple[str, ...]], tuple[float, float]] = {}

    def detour(route: Route) -> tuple[float, float]:
        key = (route.trailer_config, tuple(codes(route)))
        if key not in detours:
            detours[key] = _corridor_detour_usd(route, locations_by_code, matrix, yard_code, rates, bundle)
        return detours[key]

    def mixed(route: Route) -> bool:
        # Butte relays only: a set within solo hours runs direct from SLC, so
        # it has no Butte turn (Acme's note was about relay 3507).
        return (
            movable(route) and on_interstate(route)
            and has_crossing(codes(route), locations_by_code)
            and route_exceeds_solo_hos(route, bundle)
            and detour(route)[0] >= CORRIDOR_DETOUR_MIN_MILES
        )

    def staging_usd(route: Route) -> float:
        """What the staging breaks of a set of 40s cost on its Butte turn: on-duty time a 48/28 does not need."""
        minutes = staging_total(codes(route), route.trailer_config, bundle)
        if not minutes or rates.minute_card is None or not route_exceeds_solo_hos(route, bundle):
            return 0.0
        return minutes * rates.minute_card.non_drive_per_minute

    def real_cost(group: list[Route]) -> float:
        return sum(
            route.estimated_cost_usd + detour(route)[1] + staging_usd(route) for route in group
        )

    def staffing(group: list[Route]) -> Counter:
        """Routes by trailer kind and by whether they need a relay turn."""
        return Counter((is_set(r), route_exceeds_solo_hos(r, bundle)) for r in group)

    def over_shift(route: Route) -> bool:
        if not montana(route) or not route_exceeds_solo_hos(route, bundle):
            return False
        loop = _yard_loop_minutes(
            codes(route), yard_code, matrix, through_yard=through if on_interstate(route) else None,
            staging_for=_staging_for(route.trailer_config, bundle),
        )
        return loop is None or loop[0] > drive_limit_h * 60.0 or loop[1] > duty_limit_h * 60.0

    def freight(group: list[Route]) -> dict[str, list[float]]:
        totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for route in group:
            for stop in route.stops:
                for order_id in stop.order_ids:
                    totals.setdefault(order_id, [0.0, 0.0])
                for line in stop.orders:
                    totals[line.order_id][0] += line.weight_lbs
                    totals[line.order_id][1] += line.cube
        return totals

    def same_freight(current: list[Route], proposed: list[Route]) -> bool:
        before, after = freight(current), freight(proposed)
        return (
            set(before) == set(after)
            and all(
                abs(before[key][0] - after[key][0]) <= 1.0
                and abs(before[key][1] - after[key][1]) <= 0.5
                for key in before
            )
            and abs(sum(r.total_weight_lbs for r in current)
                    - sum(r.total_weight_lbs for r in proposed)) <= 1.0
            and abs(sum(r.total_cube for r in current)
                    - sum(r.total_cube for r in proposed)) <= 0.5
        )

    def keeps_windows(current: list[Route], proposed: list[Route]) -> bool:
        on_time = {s.location_code for r in current for s in r.stops if s.on_time}
        return not any(
            not s.on_time and s.location_code in on_time
            for r in proposed for s in r.stops
        )

    def blockers(group: list[Route]) -> Counter:
        # Montana loads over solo hours relay after this solve, so judge them
        # the way they go out (as the Butte shift check does).
        marked = [
            route for route in group
            if not route.relay_applied and montana(route) and route_exceeds_solo_hos(route, bundle)
        ]
        for route in marked:
            route.relay_applied = True
        try:
            return Counter(
                finding.code
                for finding in validate_routes(group, all_locations, bundle, matrix=matrix)
                if finding.severity == "VIOLATION" and finding.code not in relay_hos_codes
            )
        finally:
            for route in marked:
                route.relay_applied = False

    def solve(temperature_group: str, demands: list[dict]) -> list[Route] | None:
        proposed, findings, status = _solve_one_temp_group(
            temperature_group,
            depot_location,
            locations_by_code,
            demands,
            matrix,
            bundle,
            1,
            capacity_relaxation_pct=capacity_relaxation_pct,
            window_slack_minutes=window_slack_minutes,
            weather_overrides=weather_overrides,
            priority_first=priority_first,
            time_limit_ms=CORRIDOR_REGROUP_SOLVE_MS,
            plan_date=plan_date,
            yard_leg_hos=(yard_code, drive_limit_h, duty_limit_h),
        )
        if status != "OK" or findings or not proposed:
            return None
        return proposed

    def partitions(demands: list[dict]) -> tuple[dict[str, list[dict]], list[dict]]:
        """Demands by corridor out of Butte, and Butte's own stores apart."""
        return _partition_by_corridor(demands, locations_by_code)

    def gap_miles(a: Route, b: Route) -> float:
        return min(
            _haversine_miles(s.latitude, s.longitude, t.latitude, t.longitude)
            for s in a.stops for t in b.stops
        )

    candidates = [route for route in routes if mixed(route)]
    for route in routes:
        if (
            movable(route) and on_interstate(route)
            and has_crossing(codes(route), locations_by_code)
            and route_exceeds_solo_hos(route, bundle)
        ):
            log.debug(
                "corridor regroup: set %s crosses %s, %.1f mi back through Butte%s",
                codes(route), corridors(route), detour(route)[0],
                "" if mixed(route) else " (under the threshold)",
            )
    summary["mixed"] = len(candidates)
    summary["detour_miles"] = round(sum(detour(route)[0] for route in candidates), 1)
    if not CORRIDOR_REGROUP_ENABLED or not candidates:
        return summary

    split_elsewhere = stores_split_across_routes(routes)
    replaced: set[int] = set()
    kept: set[int] = set()
    group_of: dict[int, int] = {}
    replacement_groups: list[list[Route]] = []

    for route in candidates[:CORRIDOR_REGROUP_MAX_ROUTES]:
        if id(route) in replaced:
            continue
        own = set(corridors(route))
        sharing = sorted(
            (
                other for other in routes
                if other is not route
                and id(other) not in replaced
                and other.temperature_group == route.temperature_group
                and movable(other)
                and own & set(corridors(other))
            ),
            key=lambda other: (gap_miles(route, other), other.route_id),
        )
        neighbours = sharing[:CORRIDOR_REGROUP_NEIGHBOURS]
        groups = [[route], *([route, other] for other in neighbours)]
        if len(neighbours) > 1:
            groups.append([route, *neighbours])
        # Every route in the corridors it touches, so a corridor's freight can
        # be repacked whole (the legacy router's I-15 north sets in fleet operating policy).
        if len(sharing) > len(neighbours):
            groups.append([route, *sharing[:CORRIDOR_REGROUP_CLUSTER_MAX - 1]])

        best: tuple[tuple[int, float], list[Route], list[Route], str | None] | None = None
        for current in groups:
            temperature_group = route.temperature_group
            label = "+".join(codes(r)[0] for r in current)
            demands = _routes_to_demands(current)
            cube_cap = max(r.cube_capacity for r in current)
            options: list[tuple[list[Route], str | None]] = []
            whole = solve(temperature_group, demands)
            if whole:
                options.append((whole, None))
            else:
                log.debug("corridor regroup %s: one-group re-solve found no plan", label)

            def split(part: list[dict], base: list[Route] | None) -> tuple[list[Route], str] | None:
                """The part on one route fewer with one store on two routes."""
                cube = sum(d["cube"] for d in part)
                if not base or len(base) < 2 or (len(base) - 1) * cube_cap < cube:
                    return None
                lumps = sorted(
                    (
                        d for d in part
                        if (d["location_code"], temperature_group) not in split_elsewhere
                        and not d.get("split_of")
                        and d["cube"] > max(2 * SPLIT_MIN_CUBE, SPLIT_LUMP_SHARE * cube_cap)
                    ),
                    key=lambda d: (-d["cube"], d["location_code"]),
                )[:SPLIT_DROP_STORES_PER_GROUP]
                for target in lumps:
                    halves = _halve_demand(target)
                    if halves is None:
                        continue
                    trial = solve(temperature_group, [d for d in part if d is not target] + list(halves))
                    if trial is None or len(trial) >= len(base):
                        continue
                    code = target["location_code"]
                    carrying = [r for r in trial if any(s.location_code == code for s in r.stops)]
                    if len(carrying) == 2 and all(
                        sum(s.location_code == code for s in r.stops) == 1 for r in carrying
                    ):
                        return trial, code
                return None

            parts, hub = partitions(demands)
            if len(parts) > 1:
                keys = sorted(parts)
                alone = {key: solve(temperature_group, parts[key]) for key in keys}
                with_hub = {key: solve(temperature_group, parts[key] + hub) for key in keys} if hub else {}
                hub_alone = solve(temperature_group, hub) if hub else []
                split_alone = {key: split(parts[key], alone[key]) for key in keys}
                split_hub = {key: split(parts[key] + hub, with_hub[key]) for key in keys} if hub else {}
                # Butte's own stores ride with any one corridor, or on their own.
                for target in ([*keys, None] if hub else [None]):
                    for split_key in [None, *keys]:
                        pieces: list[Route] = []
                        split_code: str | None = None
                        for key in keys:
                            if key == split_key:
                                version = split_hub[key] if key == target else split_alone[key]
                                if version is None:
                                    pieces = []
                                    break
                                pieces.extend(version[0])
                                split_code = version[1]
                            else:
                                version_routes = with_hub[key] if key == target else alone[key]
                                if not version_routes:
                                    pieces = []
                                    break
                                pieces.extend(version_routes)
                        if not pieces:
                            continue
                        if target is None and hub:
                            if not hub_alone:
                                continue
                            pieces.extend(hub_alone)
                        options.append((pieces, split_code))
                if not any(alone.values()):
                    log.debug("corridor regroup %s: by-corridor re-solve found no plan", label)

            current_mixed = sum(1 for r in current if mixed(r))
            current_cost = real_cost(current)
            current_needs = staffing(current)
            already = blockers(current)
            for proposed, split_code in options:
                shape = [codes(r) for r in proposed]
                if not (same_freight(current, proposed) and keeps_windows(current, proposed)):
                    log.debug("corridor regroup %s: %s rejected (freight or windows)", label, shape)
                    continue
                still_crossing = sum(1 for r in proposed if mixed(r))
                if still_crossing >= current_mixed:
                    log.debug("corridor regroup %s: %s rejected (still crosses)", label, shape)
                    continue
                if any(over_shift(r) for r in proposed):
                    log.debug("corridor regroup %s: %s rejected (Butte turn over a shift)", label, shape)
                    continue
                as_solved = [candidate.model_copy(deep=True) for candidate in proposed]
                _upsize_out_of_valley_singles(
                    proposed, depot_location, locations_by_code, bundle, plan_date=plan_date,
                )
                if blockers(proposed) - already:
                    if blockers(as_solved) - already:
                        log.debug(
                            "corridor regroup %s: %s rejected (new blockers %s)",
                            label, shape, dict(blockers(as_solved) - already),
                        )
                        continue
                    proposed = as_solved
                change = real_cost(proposed) - current_cost
                # Relay turns and direct-doubles drivers are assigned after this
                # pass, so a regrouping at no more cost may not need more sets,
                # singles, relays or direct runs of either kind than the routes
                # it replaces.
                free = (
                    not (staffing(proposed) - current_needs)
                    and change <= CORRIDOR_REGROUP_TOLERANCE_USD
                )
                # Acme does not route stores of two corridors on a set, so
                # a split that leaves no set crossing stands even when it costs.
                firm = CORRIDOR_REGROUP_FORCE and not free and still_crossing == 0
                if not (free or firm):
                    log.debug(
                        "corridor regroup %s: %s rejected (needs more equipment or costs %.0f more)",
                        label, shape, change,
                    )
                    continue
                log.debug(
                    "corridor regroup %s: %s accepted (%.0f%s)", label, shape, change,
                    "" if free else ", firm",
                )
                rank = (0 if free else 1, change)
                if best is None or rank[0] < best[0][0] or (
                    rank[0] == best[0][0] and rank[1] < best[0][1] - 1e-9
                ):
                    best = (rank, current, proposed, split_code)

        names = describe_crossings(codes(route), locations_by_code)
        if best is None:
            miles = detour(route)[0]
            route.corridor_decision = (
                f"Kept: this {route.trailer_config} delivers {names} stores and stays on the "
                "interstates (I-15 and I-90), so it drives back through Butte between them, "
                f"about {miles:,.0f} more miles than the shortest road (Acme "
                "2026-10-05 and 2026-10-09). No regrouping carried the same freight on time "
                f"and legal{'' if CORRIDOR_REGROUP_FORCE else ' at no more cost'}."
            )
            summary["kept"] += 1
            kept.add(id(route))
            continue
        (rank, change), current, proposed, split_code = best
        if change < -0.5:
            price = f"The plan costs ${-change:,.0f} less to run, counting the detour."
        elif change > 0.5:
            price = f"The plan costs ${change:,.0f} more to run, counting the detour."
        else:
            price = "The plan costs no more to run, counting the detour."
        if rank == 1:
            added = len(proposed) - len(current)
            price += (
                " Acme does not route these stores together, so the set is split "
                f"even though that {'adds ' + str(added) + ' route(s)' if added > 0 else 'costs more'}."
            )
            summary["forced"] += 1
        split_text = (
            f" Store {split_code} rides on two routes, which Acme does when it "
            "cuts a load."
            if split_code else ""
        )
        note = (
            f"Regrouped so each set stays in one corridor out of Butte (Acme "
            f"2026-10-05 and 2026-10-09): a {route.trailer_config} delivered {names} stores "
            f"and would have driven back through Butte between them. {price}{split_text}"
        )
        for index, new_route in enumerate(proposed, 1):
            new_route.route_id = f"CORRIDOR-{len(replacement_groups) + 1:02d}-{index:02d}"
            new_route.corridor_decision = note
        summary["regrouped_groups"] += 1
        summary["sets_fixed"] += sum(1 for old in current if mixed(old)) - sum(
            1 for new in proposed if mixed(new)
        )
        summary["routes_added"] += len(proposed) - len(current)
        summary["cost_change_usd"] += change
        if split_code:
            summary["splits"].append((split_code, route.temperature_group))
        for old in current:
            replaced.add(id(old))
            group_of[id(old)] = len(replacement_groups)
            if id(old) in kept:
                kept.discard(id(old))
                summary["kept"] -= 1
            old.corridor_decision = None
        replacement_groups.append(proposed)

    if replacement_groups:
        rebuilt: list[Route] = []
        inserted: set[int] = set()
        for route in routes:
            group = group_of.get(id(route))
            if group is None:
                rebuilt.append(route)
            elif group not in inserted:
                rebuilt.extend(replacement_groups[group])
                inserted.add(group)
        routes[:] = rebuilt
    summary["cost_change_usd"] = round(float(summary["cost_change_usd"]), 2)
    return summary


def _corridor_consideration(summary: dict) -> str | None:
    """Plan-level note on Montana sets that cross corridors out of Butte."""
    found = int(summary.get("mixed", 0))
    if not found:
        return None
    text = (
        "Montana corridors: a set of doubles stays on "
        "the interstates (I-15 and I-90) in Montana, so between stores in different corridors "
        "out of Butte it drives back through the yard, and the relay plan charges it that "
        f"drive. {found} set(s) drive back through Butte at least "
        f"{CORRIDOR_DETOUR_MIN_MILES:.0f} miles farther than the shortest road."
    )
    if not summary.get("enabled"):
        return text + " The regroup check is off, so they are only priced."
    fixed = int(summary.get("regrouped_groups", 0))
    if fixed:
        change = float(summary.get("cost_change_usd", 0.0))
        added = int(summary.get("routes_added", 0))
        routes_text = (
            f" with {added} more route(s)" if added > 0
            else f" with {-added} fewer route(s)" if added < 0 else ""
        )
        cost_text = (
            f"about ${-change:,.0f} less to run" if change < -0.5
            else f"about ${change:,.0f} more to run" if change > 0.5
            else "at no more cost"
        )
        splits = ", ".join(code for code, _ in summary.get("splits", []))
        split_text = f"; store(s) {splits} ride on two routes" if splits else ""
        text += (
            f" Regrouped {fixed} group(s) so each set stays in one corridor{routes_text}, "
            f"{cost_text}{split_text}."
        )
        forced = int(summary.get("forced", 0))
        if forced:
            text += (
                f" {forced} of them cost more or need another route: Acme does not "
                "route those stores together, so the plan splits them anyway."
            )
    kept = int(summary.get("kept", 0))
    if kept:
        text += (
            f" Kept {kept}: no regrouping carried the same freight on time and legal"
            f"{'' if CORRIDOR_REGROUP_FORCE else ' at no more cost'}; the route says how "
            "far it drives back through Butte."
        )
    return text


def _try_merge_pair(
    a: Route,
    b: Route,
    yard: str,
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    non_combo_configs: set[str],
    *,
    plan_date: date | None = None,
) -> Route | None:
    """Re-optimise the union of two single routes onto a set of doubles.

    Returns the merged combo Route when the union lands on exactly ONE set that
    is legal at every stop, keeps On-Time, and is cheaper than the two singles
    without any assumed yard credit; else None (leave the singles alone).

    The merge is priced and time-checked by a bounded call back into the real
    per-group solver restricted to combo trailers, so mileage, delivery windows
    and cost come from the same engine as the base plan."""
    from .relay_solver import LANES

    lane = next((item for item in LANES if item.yard_short == yard), None)
    if lane is None:
        return None
    demands = _routes_to_demands([a, b])
    if len(demands) < 2:
        return None  # collapsed to a single store — not a doubles case
    # Cross-temp sets carry a combined-commodity label; same-temp keeps it.
    merged_temp = _merged_set_temp(a.temperature_group, b.temperature_group)
    # Restrict the mini-solve to combos that are LEGAL in the states this pair
    # traverses (Fleet Operations 2026-07-08): e.g. a Butte/MT pair may only use 40/40,
    # never 45/45. Excluding them up front means the set comes back legal.
    pair_states = list(set(a.states_traversed or []) | set(b.states_traversed or []))
    excluded = set(non_combo_configs)
    for t in bundle.trailer_types:
        if (trailer_lengths_ft(t.trailer_config)[1]
                and not state_combo_legal(t.trailer_config, pair_states)):
            excluded.add(t.trailer_config)
    sub_routes, _exc, _status = _solve_one_temp_group(
        merged_temp, depot_location, locations_by_code, demands, matrix, bundle,
        1,  # solver_seconds unused — time_limit_ms takes over
        extra_excluded_configs=excluded,  # legal combo (set) trailers only
        time_limit_ms=DOUBLES_MERGE_SOLVE_MS,
        plan_date=plan_date,
    )
    if len(sub_routes) != 1:
        return None  # union did not fit one set (needs two) or solve failed
    m = sub_routes[0]
    if not trailer_lengths_ft(m.trailer_config)[1]:
        return None  # safety: a set must come back a combo
    if not state_combo_legal(m.trailer_config, m.states_traversed):
        return None  # the set would be illegal in a state the route traverses
                     # (e.g. 45/45 into MT where 40/40 is the max)
    # On-Time is a top-level constraint (Fleet Operations 2026-07-02: "a key focus of our
    # SLT"). A merge must never drag an on-time route late: reject any set that
    # comes back late while either single was on-time. Only a pair that was
    # ALREADY late as singles may consolidate late (no on-time regression).
    if not m.on_time and (a.on_time or b.on_time):
        return None
    if any(
        not trailer_allowed_for_stop(
            m.trailer_config, locations_by_code[stop.location_code],
            route_is_dsd=True,
        )[0]
        for stop in m.stops
    ):
        return None
    rates = effective_rates(bundle, plan_date)
    n_stops = len(m.stops)
    cost_lines, set_cost = route_cost_breakdown(
        total_miles=m.total_miles, total_minutes=m.total_minutes,
        drive_minutes=route_drive_minutes(m), n_stops=n_stops,
        is_combo=True, rates=rates,
    )
    singles_cost = a.estimated_cost_usd + b.estimated_cost_usd
    if set_cost >= singles_cost:
        return None
    m.estimated_cost_usd = round(set_cost, 2)
    m.temperature_group = merged_temp
    m.rightsized_from = None
    m.consolidated_set = False
    m.intact_set = True
    m.break_yard = None
    m.cost_breakdown = CostBreakdown(
        lines=[CostLine(**ln) for ln in cost_lines],
        total=round(set_cost, 2),
        vs_singles_usd=round(singles_cost, 2),
        saved_vs_singles_usd=round(singles_cost - set_cost, 2),
    )
    return m


def _consolidate_doubles(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> dict:
    """Merge eligible long-haul singles when one legal set is cheaper.

    Butte sets deliver intact; Sundries may use delivery singles after the yard
    break. On-Time and the applicable equipment checks must hold.

    Implements Fleet Operations 2026-07-01 rules: doubles beyond ~120 mi one-way
    (outside the Utah metro); same-temperature or grocery+frozen sets; the
    heavier load leads; "least cost wins" including the doubles CPM premium and
    a break/reconnect charge; never build a set when a single would do (only
    pairs of singles that each need their own trailer are combined). Mutates
    ``routes`` in place (removes the two singles, appends the set). Returns a
    summary dict for the considerations. Worst case is a no-op."""
    combo_configs = {
        t.trailer_config for t in bundle.trailer_types
        if trailer_lengths_ft(t.trailer_config)[1]
    }
    if not combo_configs:
        return {"merged": 0, "sets": 0, "saved_usd": 0.0, "per_yard": {}}
    non_combo_configs = {
        t.trailer_config for t in bundle.trailer_types
        if not trailer_lengths_ft(t.trailer_config)[1]
    }
    # Largest set capacity, for a fast pre-filter: two loads that together
    # exceed the biggest set can never share one, so skip the mini-solve.
    _set_trailers = [bundle.trailer(c) for c in combo_configs if bundle.trailer(c)]
    max_set_cube = max((t.max_cube_1stop for t in _set_trailers), default=0.0)
    max_set_weight = max((t.max_weight_lbs for t in _set_trailers), default=0.0)
    depot = locations_by_code.get(depot_location.location_code, depot_location)

    def _far_oneway(route: Route) -> float:
        return max(
            (_haversine_miles(depot.latitude, depot.longitude, s.latitude, s.longitude)
             for s in route.stops),
            default=0.0,
        )

    def _lane_yard(route: Route) -> str | None:
        from .relay_solver import LANES
        far = max(
            route.stops,
            key=lambda s: _haversine_miles(
                depot.latitude, depot.longitude, s.latitude, s.longitude),
            default=None,
        )
        if far is None:
            return None
        loc = locations_by_code.get(far.location_code)
        if loc is None:
            return None
        for lane in LANES:
            if loc.state in lane.states and (
                lane.max_lon is None or loc.longitude <= lane.max_lon
            ):
                return lane.yard_short
        return None

    # Long-haul singles grouped by their break yard.
    buckets: dict[str, list[Route]] = {}
    for r in routes:
        if not r.stops or trailer_lengths_ft(r.trailer_config)[1]:
            continue  # empty or already a set
        if _far_oneway(r) < DOUBLES_ONE_WAY_MILES:
            continue  # metro / Utah short-haul — right-size freely (Mark)
        yard = _lane_yard(r)
        if yard is not None:
            buckets.setdefault(yard, []).append(r)

    merged_singles = 0
    sets_created = 0
    saved_usd = 0.0
    per_yard: dict[str, int] = {}
    consumed: set[int] = set()
    attempts = 0

    for yard, cands in buckets.items():
        # Heaviest first so the natural lead (heavier) / pup (lighter) split
        # falls out, and so we pair the fuller loads before the light ones.
        cands = sorted(cands, key=lambda r: r.total_weight_lbs, reverse=True)
        for i, a in enumerate(cands):
            if id(a) in consumed:
                continue
            for b in cands[i + 1:]:
                if id(b) in consumed:
                    continue
                if not _doubles_temp_combo_ok(a.temperature_group, b.temperature_group):
                    continue
                # Fast capacity pre-filter: if the combined load can't fit the
                # biggest set, skip the (comparatively costly) mini-solve.
                if (max_set_cube and
                        a.total_cube + b.total_cube > max_set_cube * 1.02):
                    continue
                if (max_set_weight and
                        a.total_weight_lbs + b.total_weight_lbs > max_set_weight * 1.02):
                    continue
                if attempts >= DOUBLES_MERGE_MAX_ATTEMPTS:
                    break
                attempts += 1
                merged = _try_merge_pair(
                    a, b, yard, depot_location, locations_by_code, matrix, bundle,
                    non_combo_configs, plan_date=plan_date,
                )
                if merged is None:
                    continue
                consumed.add(id(a))
                consumed.add(id(b))
                routes.append(merged)
                merged_singles += 2
                sets_created += 1
                per_yard[yard] = per_yard.get(yard, 0) + 1
                saved_usd += (
                    a.estimated_cost_usd + b.estimated_cost_usd
                    - merged.estimated_cost_usd
                )
                break  # a is spent; move to the next candidate
            if attempts >= DOUBLES_MERGE_MAX_ATTEMPTS:
                break

    if consumed:
        routes[:] = [r for r in routes if id(r) not in consumed]

    return {
        "merged": merged_singles,
        "sets": sets_created,
        "saved_usd": round(saved_usd, 2),
        "per_yard": per_yard,
    }


def _pair_yard_linehauls(
    routes: list[Route],
    depot_location: Location,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> dict:
    """No independent-route credit without one explicit receiving-driver cycle."""
    return {"pairs": 0, "routes_paired": 0, "saved_usd": 0.0, "per_yard": {}}


def _analyze_yard_linehaul_opportunities(
    routes: list[Route],
    depot: Location,
    locations_by_code: dict[str, Location],
    bundle: ConstraintBundle,
    *,
    plan_date: date | None = None,
) -> list[YardLinehaulOpportunity]:
    """Aggregate repack counts do not establish a feasible same-driver cycle."""
    return []



def _reequip_unstaffed_sets(
    routes: list[Route],
    rejected: list[Route],
    by_code: dict[str, Location],
    bundle: ConstraintBundle,
    plan_day: str | None,
    plan_date: date | None,
) -> list[tuple[Route, str]]:
    """Swap an unstaffed set to equipment an area driver may take.

    Area (DSD) drivers are held to each store's DSD length cap, so Montana
    stores refuse a 40+40 from a Montana doubles driver but accept a 48+28
    carrying the same freight (Legacy Router 9/26 Fresh ran 7520 and 7522 that
    way). A swap is kept only when it lets one more set get a driver; the
    stops, sequence and times do not change. Returns (route, prior config).
    """
    from .direct_doubles import allocate_routes

    combos = sorted(
        (t for t in bundle.trailer_types if trailer_lengths_ft(t.trailer_config)[1]),
        key=lambda t: (-t.max_cube_1stop, t.trailer_config),
    )
    rates = effective_rates(bundle, plan_date)
    staffed = len(allocate_routes(routes, by_code, bundle, plan_day)[0])
    swapped: list[tuple[Route, str]] = []
    for route in sorted(rejected, key=lambda r: (-r.total_cube, r.route_id)):
        stops = [by_code.get(stop.location_code) for stop in route.stops]
        if not stops or None in stops:
            continue
        states = route.states_traversed or []
        original = route.trailer_config
        for cand in combos:
            if cand.trailer_config == original or len(stops) > cand.max_stops:
                continue
            if not state_combo_legal(cand.trailer_config, states):
                continue
            degradation = bundle.degradation_for(cand.trailer_config)
            cube_cap = degradation.cube_for_stops(len(stops)) if degradation else cand.max_cube_1stop
            weight_cap = effective_weight_capacity(bundle, cand, states)
            # Same rounding tolerance as the validator, so a swap never
            # manufactures a capacity violation.
            if route.total_cube > cube_cap + 0.5 or route.total_weight_lbs > weight_cap + 1.0:
                continue
            if not all(
                trailer_allowed_for_stop(cand.trailer_config, loc, route_is_dsd=True)[0]
                for loc in stops
            ):
                continue
            route.trailer_config = cand.trailer_config
            now_staffed = len(allocate_routes(routes, by_code, bundle, plan_day)[0])
            if now_staffed <= staffed:
                route.trailer_config = original
                continue
            staffed = now_staffed
            route.area_driver_reequip_from = original
            route.weight_capacity_lbs = round(weight_cap, 1)
            route.cube_capacity = round(cube_cap, 1)
            route.weight_utilization = round(route.total_weight_lbs / weight_cap if weight_cap else 0.0, 4)
            route.cube_utilization = round(route.total_cube / cube_cap if cube_cap else 0.0, 4)
            route.estimated_cost_usd = round(route_cost(
                total_miles=route.total_miles, total_minutes=route.total_minutes,
                drive_minutes=route_drive_minutes(route),
                n_stops=len(stops), is_combo=True, rates=rates,
            ), 2)
            route.cost_breakdown = None  # recomputed in _attach_cost_breakdowns
            swapped.append((route, original))
            break
    return swapped


# Rounds of the staffing pass: each plans the sets it finds without a turn or a driver as singles, so a pass that has
# not settled by now is not going to.
STAFFING_MAX_ROUNDS = 6


def _sets_left_without_a_turn(
    routes: list[Route], locations: list[Location], bundle: ConstraintBundle, plan_day: str | None,
) -> list[Route]:
    """Sets that hold neither a relay turn nor an area driver once the turns are handed out again from scratch.

    The staffing pass hands the turns out and then plans the sets it could not staff as singles. A single on a relay
    lane that runs past the hours is a turn candidate too, and every later hand-out (the relay-only repair, the
    validation) ranks it with the other over-hours routes, worst excess first, so it can take the turn of a set the
    pass had staffed. The hand-out runs on copies: the routes keep the flags the pass gave them.
    """
    from .direct_doubles import allocate_routes
    from .relay_solver import apply_hos_relays

    by_code = {loc.location_code: loc for loc in locations}
    fresh = [route.model_copy() for route in routes]
    apply_hos_relays(
        fresh, locations, bundle,
        relay_drivers=getattr(bundle, "relay_drivers", None), plan_day=plan_day,
    )
    allocations = allocate_routes(fresh, by_code, bundle, plan_day)[0]
    return [
        route for index, route in enumerate(fresh)
        if trailer_lengths_ft(route.trailer_config)[1] and not route.relay_applied and index not in allocations
    ]


def enforce_direct_doubles_staffing(
    routes: list[Route],
    locations: list[Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    plan_day: str | None = None,
    plan_date: date | None = None,
    weather_overrides: dict[str, list[str]] | None = None,
    _round: int = 1,
) -> list[Exception_]:
    """Keep staffed sets whole, then replan the rest as singles.

    Order: relay turns (including spare turns for lane sets without an area
    driver), then equipment an area driver may take, then single trailers.
    """
    from .direct_doubles import allocate_routes, policy_active
    from .relay_solver import apply_hos_relays

    if not policy_active(bundle):
        return []
    depot = select_primary_depot(locations)
    if depot is None:
        raise ValueError("No depot available for direct-doubles staffing replanning")
    by_code = {loc.location_code: loc for loc in locations}
    apply_hos_relays(
        routes, locations, bundle,
        relay_drivers=getattr(bundle, "relay_drivers", None), plan_day=plan_day,
    )

    def unstaffed() -> tuple[list[Route], dict[int, str], str]:
        allocations, _, source = allocate_routes(routes, by_code, bundle, plan_day)
        return [
            route for index, route in enumerate(routes)
            if trailer_lengths_ft(route.trailer_config)[1]
            and not route.relay_applied and index not in allocations
        ], allocations, source

    rejected, allocations, source = unstaffed()
    if rejected and _reequip_unstaffed_sets(routes, rejected, by_code, bundle, plan_day, plan_date):
        rejected, allocations, source = unstaffed()
    findings: list[Exception_] = []
    if source == "simulated_nonbinding" and allocations:
        findings.append(Exception_(
            severity="WARNING", code="DIRECT_DOUBLES_SIMULATED",
            message="Direct-doubles availability is simulated and nonbinding; enter actual per-area drivers before dispatch.",
        ))
    if not rejected:
        return findings
    singles_bundle = bundle.model_copy(deep=True)
    singles_bundle.trailer_types = [
        trailer for trailer in bundle.trailer_types
        if not trailer_lengths_ft(trailer.trailer_config)[1]
    ]
    rebuilt: list[Route] = []
    for route in rejected:
        route_demands = _stops_to_demands(route.stops)
        for demand in route_demands:
            demand["cases"] = sum(line["cases"] for line in demand["order_lines"])
            demand["temperature_group"] = route.temperature_group
        demands, _ = _split_oversized_demands(
            route_demands, by_code, singles_bundle,
        )
        replacements, errors, status = _solve_one_temp_group(
            route.temperature_group, depot, by_code, demands, matrix,
            singles_bundle, SOLVER_MIN_SECONDS_PER_GROUP,
            weather_overrides=weather_overrides,
            plan_date=plan_date,
        )
        if not replacements or status == "INFEASIBLE":
            findings.extend(errors)
            findings.append(Exception_(
                severity="VIOLATION", code="DIRECT_DOUBLES_REPLAN_REQUIRED",
                route_id=route.route_id,
                message="No staffed direct-doubles driver is available for this load. Single-trailer replanning failed; freight is retained for review, not assigned or dispatchable.",
            ))
            continue
        original_freight: Counter[tuple[str, str, str]] = Counter()
        replacement_freight: Counter[tuple[str, str, str]] = Counter()
        for target, checked_routes in (
            (original_freight, [route]), (replacement_freight, replacements),
        ):
            for checked in checked_routes:
                for stop in checked.stops:
                    for line in stop.orders:
                        for quantity in ("weight_lbs", "cube", "cases"):
                            target[(stop.location_code, line.order_id, quantity)] += getattr(line, quantity)
        if any(
            abs(original_freight[key] - replacement_freight[key]) > 0.01
            for key in original_freight.keys() | replacement_freight.keys()
        ):
            raise ValueError("Direct-doubles replanning did not conserve order freight")
        routes.remove(route)
        rebuilt.extend(replacements)
    routes.extend(rebuilt)
    if rebuilt:
        # The replan solves each set on its own, so it can split a pair that
        # rode together on the set. Settle it
        # on single trailers: a set the repair planned now would be unstaffed.
        _repair_store_pairs(
            routes, depot, by_code, matrix, singles_bundle,
            weather_overrides=weather_overrides, plan_date=plan_date,
        )
        findings.append(Exception_(
            severity="INFO", code="DIRECT_DOUBLES_REPLANNED",
            message=f"Unstaffed or ineligible direct doubles were re-optimized as {len(rebuilt)} single-trailer trips; all order freight was preserved.",
        ))
        # The turns were handed out before these sets became singles. When a new single took the turn of a set the
        # pass had staffed, that set is next: another round, until every set has a turn or a driver.
        if (
            _round < STAFFING_MAX_ROUNDS
            and profile_for_bundle(bundle).features.relays
            and _sets_left_without_a_turn(routes, locations, bundle, plan_day)
        ):
            known = {(f.severity, f.code, f.route_id, f.message) for f in findings}
            findings.extend(
                f for f in enforce_direct_doubles_staffing(
                    routes, locations, matrix, bundle, plan_day=plan_day, plan_date=plan_date,
                    weather_overrides=weather_overrides, _round=_round + 1,
                )
                if (f.severity, f.code, f.route_id, f.message) not in known
            )
    return findings


def _dist_mail_frozen_note(
    orders: list[Order], bundle: ConstraintBundle, depot_code: str,
) -> str | None:
    """Say how the SLC-R18 rule shaped a run that carries both kinds."""
    codes = no_frozen_codes(bundle)
    if not codes:
        return None
    kinds_by_store: dict[str, set[str]] = defaultdict(set)
    for order in orders:
        if order.location_code == depot_code:
            continue
        kind = order_kind(order, codes)
        if kind is not None:
            kinds_by_store[order.location_code].add(kind)
    if set().union(*kinds_by_store.values()) != {DIST_MAIL, FROZEN}:
        return None
    both = sum(len(kinds) == 2 for kinds in kinds_by_store.values())
    stores = (
        f" {both} store(s) have both, so their Frozen lines go in a separate trailer or route."
        if both else ""
    )
    return (
        "Store mail and Grocery Distributor never share a single trailer with Frozen "
        f"({DIST_MAIL_RULE_SOURCE}); they may ride with Fresh or Grocery, and on "
        "a set of doubles mail or Distributor may ride in one trailer while Frozen rides "
        f"in the other. Frozen means lines from the Frozen board.{stores}"
    )


def solve_vrp(
    orders: list[Order],
    locations: list[Location],
    matrix: CostMatrix,
    bundle: ConstraintBundle,
    *,
    solver_seconds: int = 30,
    capacity_relaxation_pct: float = 0.0,
    window_slack_minutes: int = 0,
    weather_overrides: dict[str, list[str]] | None = None,
    priority_first: list[str] | None = None,
    plan_date: date | None = None,
    search_variant: SearchVariant | None = None,
) -> OptimizationResult:
    """Solve the VRP using the bundle's commodity-mixing policy.

    ``search_variant`` changes how the base solve starts (best-of-K); the passes
    that follow it are the same for every variant.
    """
    started = _time.perf_counter()
    from .direct_doubles import policy_active
    grouped_staffing = policy_active(bundle)
    profile = profile_for_bundle(bundle)
    # Doubles, yard line-hauls and relays are SLC lane operations.
    lane_operations = profile.features.doubles or profile.features.relays
    locations_by_code = {loc.location_code: loc for loc in locations}
    open_mixing = getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open"
    depot = select_primary_depot(locations, orders)
    if depot is None:
        raise ValueError("no DC location found")

    # Apply the active routing day's combo list before demand aggregation.
    run_day = _pick_run_day(orders)
    run_profile = bundle.profile_for(run_day) if run_day else None
    if run_profile is not None and not open_mixing:
        eligible = {str(code) for code in run_profile.combo_eligible_stores}
        for location in locations:
            location.combo_eligible = location.location_code in eligible

    orders_for_solver, combo_summary = combine_compatible_demands(
        orders, locations, bundle,
    )

    aggregated = aggregate_demand(orders_for_solver)
    _restore_line_commodities(aggregated, orders)

    # Group aggregated demands by temp_group, drop demands at the depot itself.
    by_temp: dict[str, list[dict]] = defaultdict(list)
    for (code, temp), bucket in aggregated.items():
        if code == depot.location_code:
            continue
        if code not in locations_by_code:
            continue
        by_temp[temp].append(bucket)

    all_routes: list[Route] = []
    all_exceptions: list[Exception_] = []
    statuses: list[str] = []
    fill_split_keys: set[tuple[str, str]] = set()

    base_started = _time.perf_counter()
    for temp_group, demands in sorted(by_temp.items()):
        demands, _ = _split_oversized_demands(demands, locations_by_code, bundle)

        def solve_group(group_demands: list[dict], *, _temp_group: str = temp_group) -> tuple:
            return _solve_one_temp_group(
                temp_group=_temp_group,
                depot_location=depot,
                locations=locations_by_code,
                demands=group_demands,
                matrix=matrix,
                bundle=bundle,
                solver_seconds=max(SOLVER_MIN_SECONDS_PER_GROUP,
                                   solver_seconds // max(1, len(by_temp))),
                capacity_relaxation_pct=capacity_relaxation_pct,
                window_slack_minutes=window_slack_minutes,
                weather_overrides=weather_overrides,
                priority_first=priority_first,
                plan_date=plan_date,
                search_variant=search_variant,
            )

        routes, excs, status = solve_group(demands)
        # Operating policy: the same group planned with its large
        # stores offered in pieces; the plan with fewer stops that miss a window is kept,
        # and between equals the one that costs less, so a store is split only when it pays.
        split_demands, offered = _split_lumpy_demands(demands, bundle)
        if offered:
            split_routes, split_excs, split_status = solve_group(split_demands)
            if split_status == "OK" and (
                status != "OK" or _plan_key(split_routes) < _plan_key(routes)
            ):
                routes, excs, status = split_routes, split_excs, split_status
                fill_split_keys |= {(code, temp_group) for code in offered}
        all_routes.extend(routes)
        all_exceptions.extend(excs)
        statuses.append(f"{temp_group}:{status}")
    base_solve_seconds = _time.perf_counter() - base_started

    # Operating policy: the base solve holds the store pair rules
    # as constraints; settle any it could not reach before the passes begin.
    pair_failed: set[tuple] = set()
    pair_repair = _repair_store_pairs(
        all_routes, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
        failed=pair_failed,
    )

    # Trailer right-sizing post-solve. See _rightsize_trailers for the why.
    _rightsize_trailers(all_routes, bundle, locations_by_code, plan_date=plan_date)
    # Fleet Operations 2026-08-20: a valley store is local work and should not ride out on
    # a long haul. Runs before the corridor re-cluster so both see clean routes.
    valley_split = _split_valley_stops_off_long_haul(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        plan_date=plan_date,
    )
    # An over-HOS route must not borrow a supported relay lane merely because
    # its farthest stop is in that corridor. Split customer-authored operating
    # corridors (e.g. Montana/Highline vs Wyoming) and re-solve each exact
    # freight partition before relay assignment.
    corridor_recluster = _recluster_mixed_hos_corridors(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        plan_date=plan_date,
    )
    # Bulkhead co-loading across stores (Fleet Operations 2026-07-01, pressed again on
    # R16 2026-08-14 and R06 2026-08-20). Put two commodities in ONE trailer
    # behind a removable bulkhead. Runs before doubles consolidation so a
    # co-loaded trailer can still become half of a set to the break yard.
    bulkhead_coload = {"merged": 0, "loads": 0, "saved_usd": 0.0} if open_mixing else _coload_bulkhead_pairs(
        all_routes, depot, locations_by_code, matrix, bundle, plan_date=plan_date
    )
    # Doubles consolidation post-solve (Fleet Operations 2026-07-01). Merge eligible
    # long-haul singles into a set of doubles to a break yard (Butte / Sundries)
    # when a set is cheaper than two singles and On-Time holds. Runs AFTER
    # right-sizing so dispatch's near-empty-set rule still applies to short/metro
    # routes; only the long Butte/Sundries corridor consolidates upward.
    doubles_merge = {} if grouped_staffing or not profile.features.doubles else _consolidate_doubles(
        all_routes, depot, locations_by_code, matrix, bundle, plan_date=plan_date
    )

    # The first pass preserves long-haul sets so their regional freight can be
    # considered for consolidation. Once consolidation is complete, collapse
    # any remaining non-consolidated set that still fits a single. Without
    # this final pass, 1-2% orphaned sets survive only because of pipeline
    # ordering and are incorrectly counted as successful doubles.
    _rightsize_trailers(
        all_routes, bundle, locations_by_code,
        plan_date=plan_date, preserve_long_haul_sets=False,
    )
    rightsize_changes = sum(1 for r in all_routes if r.rightsized_from)

    # State combo-length legality (Fleet Operations 2026-07-08): swap any set illegal in a
    # state it traverses down to the largest legal set that fits (45/45 -> 40/40
    # in MT; no 45/45 in CO). Runs after consolidation so both base and
    # consolidated sets are corrected before costs are itemized.
    _enforce_state_combo_legality(all_routes, bundle, plan_date=plan_date)

    # Fleet Operations 2026-08-13: outside the SLC Valley a single should be the largest
    # legal trailer, not the smallest that fits. Runs after consolidation so it
    # only touches loads that stayed single.
    upsized_singles = _upsize_out_of_valley_singles(
        all_routes, depot, locations_by_code, bundle, plan_date=plan_date
    )

    # Fleet Operations 2026-08-14: same argument for sets. A 48+28 where a 48+40 is legal
    # gives up 490 cube at the same doubles CPM.
    upsized_sets = _upsize_out_of_valley_sets(
        all_routes, depot, locations_by_code, bundle, plan_date=plan_date
    )

    # Mini-solves start route numbering at R01, so routes rebuilt by different
    # passes can share an ID even within one temperature group. Partner links
    # must be recorded against unique keys or final renumbering can point two
    # routes at the same unrelated partner.
    for index, route in enumerate(all_routes, 1):
        route.route_id = f"PREPAIR-{index:04d}"

    # Whatever consolidation could not merge, try to at least send as a shared
    # set to the break yard (Fleet Operations 2026-08-20). Runs last of the trailer passes:
    # it moves a load onto one trailer of a legal set, and up-sizing afterwards
    # would put it back on a trailer that cannot be half of that set.
    linehaul_pairing = {"pairs": 0} if grouped_staffing or not lane_operations else _pair_yard_linehauls(
        all_routes, depot, locations_by_code, bundle, plan_date=plan_date,
    )

    # HOS corridor repair happens before bulkhead, doubles, and yard handling.
    # Once those stronger passes are finished, globally repack only unsupported
    # same-temperature corridor fragments. Running this earlier can consume a
    # route that a supported-lane set or yard pair would have removed.
    corridor_repack = _repack_same_corridor_routes(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    # Operating policy: after whole-store repacking, split one
    # store's freight across two routes where that drops a load.
    split_drop = _split_stores_to_drop_loads(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    fewer_load_splits = set(split_drop["splits"])
    profile = profile_for_bundle(bundle)
    dm_config = profile.express_rule.trailer_config if profile.express_rule is not None else None
    express_routes = [r for r in all_routes if dm_config and r.trailer_config == dm_config]
    if express_routes:
        all_routes = [r for r in all_routes if r.trailer_config != dm_config]

    # Operating policy: a truck is dropped by splitting stores between the routes
    # near it, as Legacy Router fills far routes with parts of nearby stores. Before the layover check, which
    # judges the routes the plan would otherwise dispatch.
    top_off = top_off_far_routes(
        all_routes, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    fill_split_keys |= set(top_off["stores"])
    # Operating policy: keep listed layover pairs on one route
    # whenever both orders fit one trailer without adding a route.
    layover_pairs_summary = consolidate_layover_pairs(
        all_routes, depot, locations_by_code, matrix, bundle, _solve_one_temp_group,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    # Operating policy: price a layover after the last delivery when
    # deciding routes, without adding it to route cost. Last of the re-solve
    # passes so it judges the routes the plan would otherwise dispatch.
    layover_check = _check_layover_routes(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    # Operating policy: an intact Butte load must be deliverable
    # from Butte and back in one shift. After the layover check, which leaves
    # relay-lane stores to this pass.
    butte_shift_check = _check_butte_shift_routes(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    # Acme 2026-10-05 (route 3507): a set that still crosses Montana
    # corridors out of Butte is regrouped where that costs no more. Last of the
    # re-solve passes, with every Butte turn held inside one shift.
    corridor_regroup = _regroup_mixed_corridor_sets(
        all_routes,
        depot,
        locations_by_code,
        matrix,
        bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    corridor_splits = set(corridor_regroup["splits"])
    # Safety net for the store pair rules: settle any a pass above broke.
    pair_repair_final = _repair_store_pairs(
        all_routes, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
        failed=pair_failed,
    )
    if pair_repair["repaired"] or pair_repair_final["repaired"] or pair_repair_final["unrepaired"]:
        log.info("store pair rules: repaired %d then %d, %d still broken",
                 pair_repair["repaired"], pair_repair_final["repaired"], pair_repair_final["unrepaired"])

    # Itemized cost math per route for the drawer's "Cost math" section. Last,
    # so each route's trailer + cost are final (post right-sizing + merge).
    routes_before_staffing = list(all_routes)  # held so a route's id stays its own while the pass swaps routes
    all_exceptions.extend(enforce_direct_doubles_staffing(
        all_routes, locations, matrix, bundle, plan_day=run_day,
        plan_date=plan_date, weather_overrides=weather_overrides,
    ))
    # Operating policy: the singles that pass
    # just made get the same chance to drop a load by splitting a store.
    fewer_load_splits |= _split_after_staffing(
        all_routes, routes_before_staffing, split_drop, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        priority_first=priority_first,
        plan_date=plan_date,
    )
    # Operating policy: a route that carries more Frozen with its Grocery or Fresh than
    # a bulkhead allows runs its Frozen on its own trailers instead.
    frozen_overload = _split_frozen_overload(
        all_routes, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        plan_date=plan_date,
    )
    if frozen_overload["routes_split"]:
        log.info("frozen bulkhead limit: split %d route(s) into %d more", frozen_overload["routes_split"],
                 frozen_overload["routes_added"])
    frozen_nose_layover = _split_frozen_nose_layover(
        all_routes, depot, locations_by_code, matrix, bundle,
        capacity_relaxation_pct=capacity_relaxation_pct,
        window_slack_minutes=window_slack_minutes,
        weather_overrides=weather_overrides,
        plan_date=plan_date,
    )
    if express_routes:
        all_routes.extend(express_routes)
    _attach_cost_breakdowns(all_routes, bundle, plan_date=plan_date)
    # Operating policy: the weight a route may carry follows its
    # first and last stop, so set it once the stops have stopped moving.
    apply_route_weight_rule(all_routes, bundle, locations_by_code)

    if open_mixing:
        for route in all_routes:
            route.temperature_group = mixed_temperature_label(
                order_line.temperature_group
                for stop in route.stops for order_line in stop.orders
            )
        fewer_load_splits = _final_split_keys(fewer_load_splits, all_routes)
        corridor_splits = _final_split_keys(corridor_splits, all_routes)
        fill_split_keys = _final_split_keys(fill_split_keys, all_routes)

    # Wave-slot assignment from the Driver Schedule. Idempotent: when
    # no schedule was uploaded the routes' wave fields stay None and the
    # frontend treats the column as "—".
    wave_assigned = _assign_wave_slots(all_routes, bundle, orders)
    # DC-profile dock slots and trailer bodies (Denver). No-ops for SLC.
    dock_slots = _assign_dispatch_slots(all_routes, bundle)
    dry_assigned = _assign_trailer_bodies(all_routes, bundle)

    # Renumber routes overall. Route IDs embed the trailer, so any route that
    # names another route has to be re-pointed here or it dangles.
    renumbered: dict[str, str] = {}
    for i, r in enumerate(all_routes, 1):
        new_id = f"R{i:02d}-{r.trailer_config}-{r.temperature_group}"
        renumbered[r.route_id] = new_id
        r.route_id = new_id
    for r in all_routes:
        if r.linehaul_partner_route_id:
            r.linehaul_partner_route_id = renumbered.get(
                r.linehaul_partner_route_id, r.linehaul_partner_route_id
            )

    yard_linehaul_opportunities = [] if not lane_operations else _analyze_yard_linehaul_opportunities(
        all_routes,
        depot,
        locations_by_code,
        bundle,
        plan_date=plan_date,
    )

    total_miles = sum(r.total_miles for r in all_routes)
    total_cost = sum(r.estimated_cost_usd for r in all_routes)
    avg_weight_util = (sum(r.weight_utilization for r in all_routes) / len(all_routes)) if all_routes else 0.0
    avg_cube_util = (sum(r.cube_utilization for r in all_routes) / len(all_routes)) if all_routes else 0.0

    naive = _naive_baseline(locations_by_code, aggregated, matrix, bundle, depot.location_code, plan_date=plan_date)
    savings = naive.total_cost_usd - total_cost
    savings_pct = (savings / naive.total_cost_usd * 100) if naive.total_cost_usd > 0 else 0.0

    # ── Considerations applied ─────────────────────────────────────────
    # Cold-chain segregation (2026-06-05 update). Aaron explicitly asked
    # us to allow Fresh+Grocery and Frozen+Grocery on the same trailer;
    # Fresh+Frozen is still blocked. The combo aggregation runs
    # pre-solve when a Driver Schedule is loaded and a store appears in
    # the combo-eligible list; otherwise we fall back to strict 1-temp
    # routing (no driver schedule = no per-store eligibility data).
    n_combo_pairs = combo_summary.get("merged_pairs", 0)
    has_eligible_stores = any(l.combo_eligible for l in locations)
    # Fleet Operations 2026-08-14 asked why frozen was not nose-loaded ahead of grocery and
    # could not get a usable answer. The reason is almost never eligibility, it
    # is that a combo is built per store, so say how many eligible stores had
    # only one half and therefore had nothing to pair with.
    _eligible_on_board = {
        l.location_code for l in locations if l.combo_eligible
    } & {o.location_code for o in orders}
    _halves: dict[str, set[str]] = defaultdict(set)
    for o in orders:
        if o.location_code in _eligible_on_board:
            _halves[o.location_code].add(o.temperature_group)
    # Orders that did combine already carry the synthetic combo label, so a
    # single remaining non-combo temperature means the store had nothing to pair.
    _one_half_only = sum(
        1 for code in _eligible_on_board
        if len(_halves[code]) == 1 and not is_combo_temp(next(iter(_halves[code])))
    )
    _per_store_note = (
        f" A combo is built per store, so the {_one_half_only} eligible "
        f"store(s) carrying only one temperature had nothing to pair within "
        f"that store. Cross-store bulkhead pairs are considered separately "
        f"against capacity, direction, windows, and cost."
        if _one_half_only else ""
    )
    if open_mixing:
        mixed_routes = sum(
            len({line.temperature_group for stop in route.stops for line in stop.orders}) > 1
            for route in all_routes
        )
        temp_note = (
            "Commodity mixing: open co-mingling for all stores and commodities "
            "(customer feedback 2026-09-17); no combo-eligible list or Driver "
            f"Schedule is required. {mixed_routes} route(s) carry multiple "
            "temperature groups. Original commodity labels are retained. "
            "Loading arrangement and temperature setpoints remain dispatcher "
            "responsibilities; open planning is not thermal validation. "
            "Delivery dates, windows, equipment, road legality, and HOS checks remain active."
        )
    elif n_combo_pairs:
        cooler = combo_summary.get("cooler_ambient_stores", 0)
        freezer = combo_summary.get("freezer_ambient_stores", 0)
        temp_note = (
            f"Cold chain segregation: relaxed — "
            f"{n_combo_pairs} of {len(_eligible_on_board)} combo-eligible "
            f"store(s) on this board merged onto cross-temp trailers "
            f"(Fresh+Grocery: {cooler}, Frozen+Grocery: {freezer}). "
            f"Fresh+Frozen remains separated.{_per_store_note}"
        )
    elif has_eligible_stores:
        temp_note = (
            f"Cold chain segregation: relaxed when stores qualify "
            f"(Fresh+Grocery / Frozen+Grocery). This run had eligible "
            f"stores but none had demand in both halves of a pair."
            f"{_per_store_note}"
        )
    else:
        temp_note = (
            "Cold chain segregation: strict — no Driver Schedule loaded "
            "so no per-store combo eligibility is known. Upload the "
            "schedule to enable Fresh+Grocery / Frozen+Grocery combos."
        )
    considerations = [
        temp_note,
        describe_cost(effective_rates(bundle, plan_date)),
        "Cube degradation by stop count: capacity tightened post-solve",
        (
            "Weight capacity per state (WY 40-40 combo limit applied where relevant)"
            if profile.features.doubles else
            f"Weight capacity: {max((t.max_weight_lbs for t in bundle.trailer_types), default=0):,.0f} lb "
            f"payload per {', '.join(t.trailer_config for t in bundle.trailer_types)} trailer "
            "everywhere; no state allowance above that cap is applied."
        ),
        "Delivery windows: hard for cost-driven consolidation (a merge that "
        "would miss a window is rejected) and validated post-solve "
        "(DELIVERY_LATE). Commodity mixing follows the selected policy; on-time "
        "delivery and HOS feasibility remain ahead of length of haul.",
        f"Distance source: {'Azure Maps Route Matrix (truck profile)' if matrix.used_azure_maps else 'Haversine fallback (great-circle x 1.3, 55 mph)'}",
    ]
    dist_mail_note = _dist_mail_frozen_note(orders, bundle, depot.location_code)
    if dist_mail_note:
        considerations.insert(1, dist_mail_note)
    if bundle.jurisdiction_rules is not None:
        catalog = bundle.jurisdiction_rules
        destination_states = sorted({
            state
            for route in all_routes
            for state in (route.states_traversed or [])
        })
        live_states = [
            state
            for state in destination_states
            if state in catalog.jurisdictions
            and catalog.jurisdictions[state].live_checks
        ]
        live_note = (
            f" Live agency checks remain required for {', '.join(live_states)}."
            if live_states else ""
        )
        considerations.append(
            f"Jurisdiction rules: catalog {catalog.catalog_version}, verified "
            f"{catalog.verified_on.isoformat()}. Federal HOS and Interstate/NN "
            "baselines are loaded; source-backed permit screens use delivery "
            "states only. Full transit-state roads, axle spacing, bridge postings, "
            f"permit possession, and temporary restrictions are not inferred.{live_note}"
        )
    if rightsize_changes:
        considerations.append(
            f"Trailer right-sizing: {rightsize_changes} short-haul route(s) "
            f"swapped to a smaller trailer that still fits the load "
            f"(near-empty combos collapsed to singles). Long-haul routes keep "
            f"the larger trailer/set so the lane's volume can be consolidated."
        )
    if upsized_singles:
        considerations.append(
            f"Out-of-valley singles: {upsized_singles} single-trailer route(s) "
            f"beyond {DOUBLES_ONE_WAY_MILES:.0f} mi one-way moved up to the "
            f"largest trailer every stop accepts. Singles bill the same CPM at any length, so "
            f"this is cost-neutral and leaves headroom to add freight; stores "
            f"with a shorter length cap keep the trailer they can receive."
        )
    if upsized_sets:
        considerations.append(
            f"Out-of-valley sets: {upsized_sets} set(s) beyond "
            f"{DOUBLES_ONE_WAY_MILES:.0f} mi one-way moved up to the largest "
            f"combination legal in the states they cross. A set bills one doubles CPM "
            f"whatever the two trailers measure, so this is cost-neutral and "
            f"leaves headroom to pull freight off another load. Montana is held "
            f"to 100 ft tip to tail including tractor and dolly, so 40/40 is the "
            f"largest set that can run there."
        )
    if valley_split["split_routes"]:
        if profile.id == "slc":
            local_area, example = "valley", "a valley store riding out with Montana"
        else:
            local_area = f"local (within {DOUBLES_ONE_WAY_MILES:.0f} mi)"
            example = "a local store riding out on a long haul"
        considerations.append(
            f"Local work separated: pulled {valley_split['freed_stops']} {local_area} "
            f"stop(s) off {valley_split['split_routes']} long-haul route(s) so a "
            f"local driver can run them. This can add a "
            f"short local route; that route bills driver-hours rather than "
            f"long-haul CPM."
            + (
                f" {valley_split['absorbed_stops']} of those stop(s) joined an "
                "existing local route instead, where one trailer carries both "
                "on time for less."
                if valley_split.get("absorbed_stops") else ""
            )
        )
    if corridor_recluster["split_routes"]:
        considerations.append(
            f"HOS corridor repair: split {corridor_recluster['split_routes']} "
            f"mixed-corridor route(s) into {corridor_recluster['created_routes']} "
            "customer-district route(s) so each driver stays within hours; freight and "
            "delivery-window totals reconciled exactly."
        )
    if bulkhead_coload["merged"]:
        considerations.append(
            f"Bulkhead co-loading: {bulkhead_coload['loads']} load(s) merged onto "
            f"{bulkhead_coload['merged']} trailer(s) behind a removable bulkhead, "
            f"about ${bulkhead_coload['saved_usd']:,.0f} cheaper than running them "
            "apart. Unlike the per-store combo, these pair freight "
            "from DIFFERENT stores on one trailer, so the driver bumps more than "
            "one dock. Only combo-eligible stores participate and Fresh+Frozen is "
            "still never co-loaded."
        )
    if linehaul_pairing["pairs"]:
        yards = ", ".join(
            f"{count} to {yard}"
            for yard, count in sorted(linehaul_pairing["per_yard"].items())
        )
        considerations.append(
            f"Yard line-haul pairing: {linehaul_pairing['routes_paired']} long-haul "
            f"load(s) now ride to a break yard as {linehaul_pairing['pairs']} shared "
            f"set(s) ({yards}), about "
            f"${linehaul_pairing['saved_usd']:,.0f} cheaper than running each the "
            f"whole way alone. Each load keeps its own stops and "
            f"splits at the yard, so the two halves may serve opposite directions. "
            f"The heavier load leads. Only loads that already fit one trailer of a "
            f"legal set pair here; freight needing redistribution across the two "
            f"trailers is still reported as an opportunity, not planned. Hours and "
            f"delivery windows are still checked against the full DC-to-store run, "
            f"so the pairing never relaxes a release check. Assumes the yard can "
            f"break and stage the set; hard trailer counts are still an open input."
        )
    if corridor_recluster["failed_routes"]:
        considerations.append(
            f"HOS corridor repair could not safely rebuild "
            f"{corridor_recluster['failed_routes']} mixed-corridor route(s); "
            "those routes remain blocked for dispatcher review."
        )
    if corridor_repack["groups"]:
        considerations.append(
            f"Corridor fragment repack: re-optimized "
            f"{int(corridor_repack['groups'])} same-temperature corridor group(s) "
            f"after HOS separation, removing {int(corridor_repack['routes_removed'])} "
            f"route(s), {corridor_repack['miles_saved']:,.0f} mi, and about "
            f"${corridor_repack['cost_saved']:,.0f} while preserving freight and "
            "delivery windows. Sets and yard line-hauls remain governed by their "
            "dedicated passes."
        )
    if split_drop["splits"]:
        stores = ", ".join(code for code, _ in split_drop["splits"])
        considerations.append(
            f"Split deliveries: store(s) {stores} ride on two routes each, which drops "
            f"{int(split_drop['routes_removed'])} load(s), {split_drop['miles_saved']:,.0f} mi "
            f"and about ${split_drop['cost_saved']:,.0f}. Acme splits a store between "
            "routes when that cuts a load; each piece is more than 70 cube and "
            "whole commodity orders move before an order line is split."
        )
    if top_off.get("error"):
        kept = top_off["routes_removed"]
        considerations.append(
            "Topping off trucks stopped early on an unexpected error (it is "
            "in the server log)"
            + (
                f"; the {kept} route(s) it had already dropped are kept, and the rest are as the earlier passes "
                "made them."
                if kept else ", so its routes are as the earlier passes made them."
            )
        )
    if top_off["routes_removed"]:
        considerations.append(
            f"Topping off trucks: {top_off['routes_removed']} "
            "route(s) dropped by placing their stores, whole or in pieces, on the room nearby routes had "
            f"left. {len({code for code, _ in top_off['stores']})} store(s) ride on more than one route as a result, "
            f"which saves {top_off['miles_saved']:,.0f} mi and about ${top_off['cost_saved']:,.0f}. Each "
            "piece is more than 70 cube, whole commodity orders move before an order line is split, and a "
            "change was kept only when it cost less with no more late stops and no more layover routes."
        )
        wide = top_off.get("wide") or {}
        if wide.get("adopted"):
            considerations.append(
                "A second, wider look let a dropped route's stores go to up to "
                f"{far_route_topoff.WIDE_MAX_TOUCHED} routes and tried the drops in {len(wide['try_costs'])} order(s); "
                f"its best plan costs ${wide['first_cost'] - wide['wide_cost']:,.0f} less than the first look's"
                + (
                    f", with {wide['first_routes'] - wide['wide_routes']} route(s) fewer."
                    if wide["wide_routes"] < wide["first_routes"] else "."
                )
            )
    layover_note = _layover_consideration(
        layover_check, all_routes, depot, locations_by_code, bundle, plan_date=plan_date,
    )
    if layover_note:
        considerations.append(layover_note)
    butte_shift_note = _butte_shift_consideration(butte_shift_check)
    if butte_shift_note:
        considerations.append(butte_shift_note)
    corridor_note = _corridor_consideration(corridor_regroup)
    if corridor_note:
        considerations.append(corridor_note)
    flipped_routes = [r for r in all_routes if r.nearest_first_applied]
    if flipped_routes:
        considerations.append(
            f"Nearest store first: {len(flipped_routes)} route(s) run in the "
            "other direction so the route starts at its end nearest the DC and "
            "works outward. Only routes "
            "where the reverse keeps every delivery window and adds no more than "
            f"{NEAREST_FIRST_DRIVE_TOLERANCE_PCT:.0%} of drive time or "
            f"{NEAREST_FIRST_DRIVE_TOLERANCE_MINUTES:.0f} minutes, whichever is larger, "
            "are turned around."
        )
    # Doubles-consolidation (Fleet Operations 2026-07-01). Report what was actually
    # merged into sets, then flag any long-haul singles that remain pair-able.
    if doubles_merge.get("sets"):
        n_sets = doubles_merge["sets"]
        n_singles = doubles_merge["merged"]
        where = ", ".join(
            f"{n} to {y}" for y, n in sorted(doubles_merge["per_yard"].items())
        )
        saved = doubles_merge.get("saved_usd", 0.0)
        considerations.append(
            f"Doubles consolidation applied: merged {n_singles} long-haul single "
            f"route(s) into {n_sets} set(s) of doubles ({where}), about "
            f"${saved:,.0f} cheaper than running them as singles. Each set runs "
            f"the line-haul to the break yard and splits to singles for delivery, "
            f"heavier trailer leading. Short and metro routes still right-size per "
            f"the near-empty-set rule. Open the Driver relays panel for the "
            f"leg-by-leg view."
        )
    doubles_ops = {} if not profile.features.doubles else _long_haul_doubles_opportunities(
        all_routes, locations_by_code, depot.location_code
    )
    if doubles_ops:
        total_singles = sum(doubles_ops.values())
        where = ", ".join(f"{n} toward {y}" for y, n in sorted(doubles_ops.items()))
        verb = "still could" if doubles_merge.get("sets") else "could"
        considerations.append(
            f"Doubles consolidation: {total_singles} long-haul single route(s) "
            f"({where}) {verb} pair onto a set but were kept as singles (a "
            f"fresh-mix set, a per-store length limit, a capacity fit, or the "
            f"single already being the cheaper option). Beyond ~120 mi one-way "
            f"the miles saved usually beat the $0.10/mi doubles premium plus the "
            f"break/reconnect charge, but the lowest total cost wins. Open the "
            f"Driver relays panel to run and cost each lane."
        )
    for opportunity in yard_linehaul_opportunities:
        repack = (
            "; downstream freight must be repacked before application"
            if opportunity.requires_downstream_repack else ""
        )
        considerations.append(
            f"Yard linehaul opportunity: {opportunity.current_single_routes} "
            f"single departure(s) toward {opportunity.yard} have aggregate "
            f"capacity for at least {opportunity.minimum_sets_by_aggregate_capacity} "
            f"{opportunity.set_config} set departure(s), with about "
            f"{opportunity.estimated_linehaul_miles_saved:,.0f} SLC-yard miles "
            f"avoided{repack}. This is analysis only until downstream routes, "
            "delivery windows, legality, and yard inventory are re-solved."
        )
    # Surface per-store length compliance once if any restrictions are loaded.
    if bundle.store_restrictions:
        considerations.append(
            f"Per-store trailer-length restrictions loaded for "
            f"{len(bundle.store_restrictions)} store(s); compliance "
            f"checked at right-sizing and validated post-solve."
        )
    # Driver HOS + relay guidance (Fleet Operations 2026-07-08): flag routes over the
    # driver-hour cap and point the Boise/MT lane ones at relay turns. Off-lane
    # routes must be re-clustered or split; a late layover is not runnable.
    max_hours = bundle.cost("max_driver_hours", 11.0)
    # A route that runs the Highline pattern lays over on purpose:
    # it is not an over-hours route, and its own note carries the schedule.
    highline_routes = [r for r in all_routes if highline_pattern(r, bundle) is not None]
    highline_ids = {r.route_id for r in highline_routes}
    over_hos = [
        r for r in all_routes
        if r.total_minutes > max_hours * 60 + 1 and r.route_id not in highline_ids
    ]
    if highline_routes:
        considerations.append(
            f"Highline: {len(highline_routes)} route(s) run the pattern Acme described "
            ": a layover before the first Highline delivery, the Highline deliveries "
            "together in one duty period, and a layover after the last delivery when the drive "
            "home needs one. Each route's note gives its day-by-day schedule and the estimate "
            "for its layovers, which is not in the plan cost; stop times in the table leave out "
            "the layovers."
        )
    if over_hos and not profile.features.relays:
        considerations.append(
            f"Driver HOS: {len(over_hos)} route(s) exceed the {max_hours:.0f}h "
            f"driver cap. {profile.label} has no relay lanes; a layover after the "
            "last delivery is allowed, but a route that cannot deliver on time "
            "must be split or re-sequenced before dispatch."
        )
    elif over_hos:
        lane_over = sum(
            1 for r in over_hos
            if any(s in ("MT", "ID") for s in (r.states_traversed or []))
        )
        considerations.append(
            f"Driver HOS: {len(over_hos)} route(s) exceed the {max_hours:.0f}h "
            f"driver cap. {lane_over} run the Boise Valley or Montana lanes, "
            f"where an HOS-qualified relay turn through Sundries or Butte can "
            f"preserve the delivery window. Enter available turns in Daily "
            f"Staffing; re-cluster or split off-lane routes. State combo-length "
            f"limits (MT 40/40, no 45/45 in CO) are enforced."
        )
    if wave_assigned:
        considerations.append(
            f"Driver Schedule wave-slot assignment: {wave_assigned} route(s) "
            f"mapped to a planned departure slot."
        )
    if dock_slots["available"] or dock_slots["unslotted"]:
        start, end = bundle.dispatch_window_min or (0, 0)
        considerations.append(
            (
                f"Dispatch: the DC dispatch sequence lists {dock_slots['available']} "
                f"planned-ready dock slot(s) from {_clock(start)} to {_clock(end)}; "
                f"{dock_slots['assigned']} route(s) take one, longest routes first."
                if dock_slots["available"]
                else f"Dispatch: departures between {_clock(start)} and {_clock(end)}."
            )
            + (
                f" {dock_slots['paced']} more route(s) leave "
                f"{OVERFLOW_DISPATCH_GAP_MIN} minutes apart after the last listed "
                "slot (4 loads per hour, Acme 2026-10-01); the sequence does "
                "not cap the number of routes."
                if dock_slots["paced"] else ""
            )
            + (
                f" {dock_slots['unslotted']} route(s) exceed the listed slots and keep "
                "their earliest departure."
                if dock_slots["unslotted"] else ""
            )
            + (
                f" {dock_slots['kept_earliest']} route(s) keep the earliest departure "
                "because a later slot would miss a delivery window."
                if dock_slots["kept_earliest"] else ""
            )
        )
    if getattr(bundle, "dry_trailer_limit", None) is not None:
        multi_temp = sum(1 for r in all_routes if r.trailer_body == "multi_temp")
        multi_temp_limit = getattr(bundle, "multi_temp_trailer_limit", None)
        body_trailer = bundle.trailer_types[0] if bundle.trailer_types else None
        capacity = (
            f"{body_trailer.max_cube_1stop:,.0f} cube and {body_trailer.max_weight_lbs:,.0f} lb"
            if body_trailer is not None else "the same capacity"
        )
        if bundle.dry_trailer_limit:
            dry_note = (
                f"Equipment: {dry_assigned} of {bundle.dry_trailer_limit} available dry "
                f"53' trailer(s) assigned to Grocery-only routes (heaviest and longest "
                "first, weight times miles; Acme 2026-10-22); "
            )
        else:
            per_day = profile.dry_trailers_per_day
            dry_note = (
                "Equipment: night routes take no dry vans"
                + (f" ({per_day} a day go to the day wave, Acme 2026-10-07); "
                   if per_day else "; ")
            )
        if not multi_temp:
            multi_temp_note = ""
        elif multi_temp_limit is None:
            multi_temp_note = (
                f" {multi_temp} route(s) carry Frozen with Fresh and need a multi-temp "
                f"trailer at the same {capacity}."
            )
        elif multi_temp <= multi_temp_limit:
            multi_temp_note = (
                f" {multi_temp} route(s) carry Frozen with Fresh and need a multi-temp "
                f"trailer: {multi_temp} of the {multi_temp_limit} available a night, "
                f"each at the same {capacity}."
            )
        else:
            multi_temp_note = (
                f" {multi_temp} route(s) carry Frozen with Fresh and need a multi-temp "
                f"trailer, {multi_temp - multi_temp_limit} more than the "
                f"{multi_temp_limit} {profile.label} has a night; "
                f"each carries the same {capacity}."
            )
        considerations.append(
            dry_note
            + f"{sum(1 for r in all_routes if r.trailer_body == 'reefer')} route(s) run "
            "reefers, which are unlimited and may carry Grocery."
            + multi_temp_note
        )
    # Operating policy: Frozen rides only in the nose, so a load
    # shared with Grocery or Mix needs return stops the solve does not plan.
    if profile.frozen_nose_return_stops:
        from .frozen_nose import assess_frozen_nose, describe_frozen_nose_plan, summarize_frozen_nose
        nose_rates = effective_rates(bundle, plan_date)
        nose_note = describe_frozen_nose_plan(summarize_frozen_nose([
            found for found in (
                assess_frozen_nose(
                    route, depot, locations_by_code, matrix=matrix, rates=nose_rates,
                    service_minutes=profile.service_minutes,
                )
                for route in all_routes
            ) if found is not None
        ]))
        if nose_note:
            considerations.append(nose_note)
    if frozen_overload["routes_split"]:
        considerations.append(
            f"Frozen bulkhead limit: {frozen_overload['routes_split']} "
            f"route(s) carried more than {profile.frozen_bulkhead_pallets} Frozen pallets with Grocery or Fresh, "
            "which a bulkhead cannot hold, so each runs its Frozen on its own Frozen-only trailer "
            f"({frozen_overload['routes_added']} more route(s))."
        )
    if frozen_nose_layover["routes_split"]:
        considerations.append(
            f"Frozen nose layover guard: {frozen_nose_layover['routes_split']} "
            "route(s) had Frozen moved to a separate trailer so nose return stops would not force a layover."
        )
    if layover_pairs_summary["pairs_joined"]:
        considerations.append(
            f"Layover store pairs: consolidated "
            f"{layover_pairs_summary['pairs_joined']} listed pair(s) onto single routes"
            + (
                f", saving {layover_pairs_summary['routes_saved']} route(s)."
                if layover_pairs_summary["routes_saved"] else "."
            )
        )
    departure_policy = profile.departure_policy
    if departure_policy is not None:
        late_departures = [
            route.departure_minutes for route in all_routes
            if (route.departure_minutes or 0) > departure_policy.usual_latest_minutes + 0.5
            and not (dm_config and route.trailer_config == dm_config)
        ]
        if late_departures:
            considerations.append(
                f"{len(late_departures)} route(s) leave after {_clock(departure_policy.usual_latest_minutes)}, the "
                f"latest planned departure Acme Denver gave; the latest leaves at {_clock(max(late_departures))}. "
                f"Some low-mile metro routes go as late as {_clock(departure_policy.outer_latest_minutes)}, and "
                f"Acme try to limit it to prevent late deliveries ({departure_policy.cite})."
            )
    relaxed: list[str] = []
    if capacity_relaxation_pct and capacity_relaxation_pct > 0:
        pct = round(capacity_relaxation_pct * 100, 1)
        considerations.append(f"What-if: capacity relaxed +{pct}% on all trailers (weight & cube)")
        relaxed.append(f"capacity_relaxation_pct={capacity_relaxation_pct}")
    if window_slack_minutes:
        considerations.append(f"What-if: delivery windows widened ±{window_slack_minutes} minutes")
        relaxed.append(f"window_slack_minutes={window_slack_minutes}")
    if priority_first:
        considerations.append(f"What-if: priority-first sequencing for {sorted(set(priority_first))}")
    if weather_overrides:
        for state, allowed in weather_overrides.items():
            considerations.append(f"What-if: {state} weather override → only {allowed} allowed")

    # --- Splits detection (Phase 3 / Q4) ---------------------------------
    # Two distinct concepts:
    #
    #   "split"  — same (store, temperature_group) appears on >1 route. The
    #              store's same-temp demand exceeded what one trailer could
    #              carry; the dispatcher had to break it up. dispatch's prompt
    #              ("Only allow orders to be split once and cube split minimum
    #              need to more than 70 cube") is about *these*. We flag any
    #              chunk below MIN_SPLIT_CUBE as a below_cube_floor warning.
    #              A store whose Frozen lines left its store mail or Grocery
    #              Distributor load reads dist_mail_not_with_frozen.
    #
    #   "multi-temp delivery" — same store, ≥1 truck per temperature group.
    #              Not a split — that's cold-chain segregation working as
    #              designed. Surfaced separately so users don't see 45 fake
    #              "splits" when really every store just has fresh + frozen
    #              going out on the same day.
    splits: list[SplitFinding] = []
    multi_temp_deliveries: list[MultiTempDelivery] = []
    MIN_SPLIT_CUBE = 70.0  # customer policy: split chunks must be > 70 cube

    if all_routes:
        max_weight = max((t.max_weight_lbs for t in bundle.trailer_types), default=0.0)
        max_cube = max((t.max_cube_1stop for t in bundle.trailer_types), default=0.0)
        split_rule_codes = no_frozen_codes(bundle)

        # Index every stop by (location, temp_group)
        per_store_temp: dict[tuple[str, str], list[tuple[Route, RouteStop]]] = defaultdict(list)
        per_store_temps_seen: dict[str, set[str]] = defaultdict(set)
        per_store_route_ids: dict[str, set[str]] = defaultdict(set)
        for r in all_routes:
            for s in r.stops:
                per_store_temp[(s.location_code, r.temperature_group)].append((r, s))
                per_store_temps_seen[s.location_code].add(r.temperature_group)
                per_store_route_ids[s.location_code].add(r.route_id)

        # True splits: same (store, temp) across multiple routes
        for (code, temp), hits in per_store_temp.items():
            route_ids = sorted({r.route_id for r, _ in hits})
            if len(route_ids) < 2:
                continue
            total_w = sum(s.weight_delivered_lbs for _, s in hits)
            total_c = sum(s.cube_delivered for _, s in hits)
            chunks = [s.cube_delivered for _, s in hits]
            smallest_chunk = min(chunks) if chunks else 0.0

            loc = locations_by_code.get(code)
            # The fleet-wide maximum is not the binding limit when a store caps
            # what it can physically receive: store 183 takes nothing longer
            # than a 76 ft set, so 2,786 cube splits there while fitting a
            # 45+45 anywhere else.
            store_cube_cap, store_weight_cap = (
                _largest_trailer_for_store(loc, bundle) if loc else (0.0, 0.0)
            )
            if max_weight and total_w > max_weight:
                reason = "weight_over_one_trailer"
            elif max_cube and total_c > max_cube:
                reason = "cube_over_one_trailer"
            elif store_weight_cap and total_w > store_weight_cap:
                reason = "over_store_trailer_limit"
            elif store_cube_cap and total_c > store_cube_cap:
                reason = "over_store_trailer_limit"
            elif kinds_of(
                (line for _, s in hits for line in s.orders), split_rule_codes,
            ) == {DIST_MAIL, FROZEN}:
                reason = "dist_mail_not_with_frozen"
            elif (code, temp) in fewer_load_splits:
                reason = "fewer_loads"
            elif (code, temp) in corridor_splits:
                reason = "one_corridor"
            elif (code, temp) in fill_split_keys:
                reason = "fills_routes"
            elif smallest_chunk < MIN_SPLIT_CUBE:
                reason = "below_cube_floor"
            else:
                reason = "stop_count_cap"  # solver split for routing efficiency

            splits.append(SplitFinding(
                location_code=code,
                location_name=loc.location_name if loc else None,
                route_ids=route_ids,
                temperature_group=temp,
                total_weight_lbs=round(total_w, 1),
                total_cube=round(total_c, 1),
                reason=reason,
                smallest_chunk_cube=round(smallest_chunk, 1),
            ))

        # Multi-temp deliveries: store with ≥2 temperature groups
        for code, temps in per_store_temps_seen.items():
            if len(temps) >= 2:
                loc = locations_by_code.get(code)
                multi_temp_deliveries.append(MultiTempDelivery(
                    location_code=code,
                    location_name=loc.location_name if loc else None,
                    temperature_groups=sorted(temps),
                    route_ids=sorted(per_store_route_ids[code]),
                ))

    # Freight conservation. A temperature group whose solve comes back
    # INFEASIBLE contributes no routes, so its orders silently vanish from an
    # otherwise plausible-looking plan (2026-08-14: one 3,278-cube store, larger
    # than any set, took 14 stores and 20,840 cube off the 8/13 grocery board).
    # Whatever the cause, never return a plan that quietly drops freight.
    _routed_codes = {s.location_code for r in all_routes for s in r.stops}
    _unrouted: dict[str, float] = defaultdict(float)
    for o in orders:
        if o.location_code not in _routed_codes:
            _unrouted[o.location_code] += float(o.cube)
    if _unrouted:
        _lost_cube = sum(_unrouted.values())
        _ordered_cube = sum(float(o.cube) for o in orders) or 1.0
        _worst = sorted(_unrouted.items(), key=lambda kv: -kv[1])[:5]
        all_exceptions.append(Exception_(
            severity="VIOLATION",
            code="UNROUTED_FREIGHT",
            message=(
                f"{len(_unrouted)} location(s) carrying {_lost_cube:,.0f} cube "
                f"({_lost_cube / _ordered_cube * 100:.0f}% of the board) are not on "
                f"any route. This plan does NOT cover the full order board and must "
                f"not be dispatched as-is. Largest: "
                + ", ".join(f"{c} ({v:,.0f} cube)" for c, v in _worst)
                + ". A store whose demand exceeds the largest legal trailer has to be "
                "split across trailers before it can be routed."
            ),
        ))

    # Delivery-day co-loading. The order group carries the delivery date
    # (GRO0814, FRE0815) but nothing in the search reads it, so uploading two
    # days at once yields routes yielding freight due a day apart. Cheaper on
    # paper, impossible to dispatch.
    _dates_by_code: dict[str, set[str]] = defaultdict(set)
    for o in orders:
        if o.required_delivery_date is not None:
            _dates_by_code[o.location_code].add(str(o.required_delivery_date))
    if len({d for days in _dates_by_code.values() for d in days}) > 1:
        _mixed: list[tuple[str, list[str]]] = []
        for r in all_routes:
            days = {d for s in r.stops for d in _dates_by_code.get(s.location_code, ())}
            if len(days) > 1:
                _mixed.append((r.route_id, sorted(days)))
        if _mixed:
            _sample = "; ".join(
                f"{rid} ({', '.join(days)})" for rid, days in _mixed[:4]
            )
            all_exceptions.append(Exception_(
                severity="VIOLATION",
                code="MIXED_DELIVERY_DATES",
                route_id=_mixed[0][0],
                message=(
                    f"{len(_mixed)} route(s) carry freight for more than one "
                    f"delivery day: {_sample}"
                    + (f" (+{len(_mixed) - 4} more)" if len(_mixed) > 4 else "")
                    + ". Delivery date is not a routing constraint, so the plan "
                    "combined separate delivery days onto one trailer. Route one "
                    "delivery day at a time."
                ),
            ))

    total_seconds = _time.perf_counter() - started
    return OptimizationResult(
        relay_policy_version=RELAY_OPERATING_POLICY_VERSION,
        depot=RouteDepot(
            location_code=depot.location_code,
            location_name=depot.location_name,
            latitude=depot.latitude,
            longitude=depot.longitude,
        ),
        commodity_mixing_policy="open" if open_mixing else "bulkhead",
        cost_model=getattr(bundle, "cost_model", "legacy"),
        cost_center=getattr(bundle, "cost_center", None),
        routes=all_routes,
        exceptions=all_exceptions,
        considerations=considerations,
        relaxed_constraints=relaxed,
        total_routes=len(all_routes),
        total_miles=round(total_miles, 2),
        total_cost_usd=round(total_cost, 2),
        average_weight_utilization=round(avg_weight_util, 4),
        average_cube_utilization=round(avg_cube_util, 4),
        naive_baseline=naive,
        savings_usd=round(savings, 2),
        savings_percent=round(savings_pct, 2),
        solver_status="; ".join(statuses),
        solve_seconds=round(total_seconds, 2),
        timings={
            "base_solve_seconds": round(base_solve_seconds, 2),
            "passes_seconds": round(max(0.0, total_seconds - base_solve_seconds), 2),
        },
        splits=splits,
        oversize_set_opportunities=_oversize_set_opportunities(
            all_routes, splits, locations_by_code, bundle
        ),
        multi_temp_deliveries=multi_temp_deliveries,
        yard_linehaul_opportunities=yard_linehaul_opportunities,
        doubles_sets=int(doubles_merge.get("sets", 0)),
        doubles_savings_usd=round(float(doubles_merge.get("saved_usd", 0.0)), 2),
    )
