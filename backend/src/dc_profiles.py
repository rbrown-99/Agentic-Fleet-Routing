"""Distribution-center operating profiles.

A profile is the single place that decides which reference data, depot, rate
card, equipment rules and SLC-only operations apply to a run. SLC remains the
default, so existing clients, saved sessions and tests keep their behavior.

To onboard another DC, add a profile here plus its reference package under
``sample_data/dc_profiles/``. Do not branch on DC names elsewhere; read the
profile (``profile_for_bundle``) instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

DEFAULT_PROFILE_ID = "slc"

# What a run does with a board commodity code no rule gives a group (DcProfile.unknown_commodity_policy).
# "stop" holds the run until a router names the group; "default_cooler" plans the code as refrigerated 34-38F and warns.
UNKNOWN_COMMODITY_STOP = "stop"
UNKNOWN_COMMODITY_DEFAULT_COOLER = "default_cooler"

@dataclass(frozen=True)
class DcFeatures:
    # SLC Driver Schedule combo-eligible list (bulkhead mixing mode).
    combo_list: bool
    driver_schedule_upload: bool
    store_groups: bool
    relays: bool
    doubles: bool
    # Boards are planned one routing session (wave) at a time.
    routing_sessions: bool
    # Label over-HOS corridors with the SLC Boise/Montana relay lanes.
    corridor_lanes: bool
    # After the base solve, re-solve a group of loads with one store in pieces to drop a load. Denver
    # fills its far routes with pieces of nearby stores in the top-off instead, which this pass found little beyond:
    # across Denver's nine sessions switching it off cost 0.1% less and a third of the run (docs/plan-next-pass.md 3.4).
    split_drop: bool = True


@dataclass(frozen=True)
class RoutingSessionSpec:
    id: str
    label: str
    # Board route groups that make up the session (FRZ / GRO / MIX).
    route_groups: frozenset[str]
    boards: str
    dispatch: str
    # Dispatch-sequence block that supplies dock slots.
    wave: str
    # Days between dispatch and the delivery date carried on the boards.
    delivery_day_offset: int
    # Route groups whose board date sits a different number of days after
    # dispatch than delivery_day_offset (Frozen riding the night Fresh wave
    # keeps its FRZ-BATCH dispatch-day date).
    board_date_offsets: Mapping[str, int] = MappingProxyType({})
    # Route groups whose delivery windows apply to every store in the
    # session. Empty intersects the windows of each group a store orders.
    window_route_groups: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RouteWeightRule:
    """What a route may carry, by where it starts and ends.

    Operating policy: "Routing to 44,000 lbs is acceptable unless the
    first stop is outside of Colorado or if the final stop is 583, 67, 60, 62,
    801, 2004, 824, or 1438. If the first stop is outside Colorado limit to
    43,000 lbs. If the last stop is 583, 67, 60, 62, 801, 2004, or 1438 the
    weight must be capped at 40,000 lbs." The trailer's own rating is the 44,000
    lb base; the two caps lower it for the routes they name. The answer listed
    824 as an exception to the base load but left it off the 40,000 lb list;
    Acme Denver confirmed in fleet operating policy that 824 is held to 40,000 lb as
    the last stop, like the others.
    """

    home_state: str
    first_stop_outside_lbs: float
    last_stop_lbs: float
    # Stores that hold a route to ``last_stop_lbs`` when they are its last stop.
    last_stop_codes: frozenset[str]

    def cap(self, base_lbs: float, first_state: str | None, last_code: str | None) -> tuple[float, str | None]:
        """The most a route may carry, and what lowers it below ``base_lbs``."""
        cap, reason = base_lbs, None
        if first_state and first_state != self.home_state and self.first_stop_outside_lbs < cap:
            cap, reason = self.first_stop_outside_lbs, f"the first stop is outside {self.home_state}"
        if last_code in self.last_stop_codes and self.last_stop_lbs < cap:
            cap, reason = self.last_stop_lbs, f"the last stop is {last_code}"
        return cap, reason


@dataclass(frozen=True)
class StoreLayoverRule:
    """Stores a DC always plans as a layover.

    Operating policy: "We have some stores that are always planned
    as a layover. Can you change the system, so these stores are a layover if
    they are on any route?" A route that serves one of them lays over after its
    last delivery with all product delivered first, whether or not the hours
    alone would need it.
    """

    stores: frozenset[str]
    # Who said it and when; quoted on a route's finding and in the plan's notes.
    cite: str


@dataclass(frozen=True)
class FillSplitRule:
    """How a DC fills its trucks by splitting a store between routes.

    Operating policy: Legacy Router "fills far routes with parts of nearby
    stores", any store near a far route may be split to fill it, and a piece is no
    smaller than 70 cube (SLC's floor). in fleet operating policy it added that "the lowest cost
    routing solution should win as long as the other rules are not violated", that
    between two plans the cheaper one always wins (no allowance for fewer high mileage
    routes), and that the lowest cost of the whole routing session decides, not any
    one route's. So the plan is chosen on cost alone and a line may be cut at any size. in fleet operating policy it asked
    that a store be split "on only two routes", so a store ends on two routes at most.
    """

    # A store whose freight is at least this share of the largest trailer's cube
    # is offered to the solve in two pieces; smaller stores already pack whole.
    lump_share: float
    cite: str
    # Routes a store may end on after the top-off; None is no limit. Acme Denver answered "no limit" in fleet operating policy
    # and in fleet operating policy asked to "only split on two routes".
    max_routes_per_store: int | None = None
    # A line may be cut at any size, each piece more than 70 cube, and not only by whole 70-cube pallets.
    cut_any_size: bool = True


@dataclass(frozen=True)
class ClosedStore:
    """A store the DC does not deliver, and why."""

    why: str
    # First delivery date the store is out, as ISO text; None means it is out now.
    from_date: str | None = None


@dataclass(frozen=True)
class ClosedStoresRule:
    """Stores a DC skips: a board line for one is left off the plan, and the plan says so.

    Operating policy: "If a Denver order board names a store that is closed or belongs to
    another DC, what should the pilot do?" "Skip its order lines and say so in the plan's notes."
    "Besides 683, 2563, 4025 and 4041, which of the other 22 stores ... are closed, or served from another
    DC or by a carrier?" "All listed Colorado stores are closed." Store 1998 "is planned to close in fleet operating policy 2026".
    """

    stores: Mapping[str, ClosedStore]
    cite: str


@dataclass(frozen=True)
class CrossDockOnlyRule:
    """A store whose only freight in a route group is cross-dock gets no stop of its own.

    the legacy router's routed Denver Grocery files for 10/23 and 10/29 give a stop to every store that has regular
    Grocery freight, with its GR50 cross-dock lines on the same stop, and to none of the seven stores a day
    whose only Grocery lines are GR50 cross-dock (167 and 557 cube): the smallest Grocery stop in the four Grocery
    files (10/22, 10/23, 10/29 and 10/30) is 81 cube. The board file is named "GR50 Xdock rides with Gro". Acme Denver confirmed in fleet operating policy that those lines wait for the store's next Grocery delivery, so a run holds them out,
    says so, and Plan setup can plan them instead.
    """

    # Route groups (board families) the rule reads. The GR50 board's lines carry the Grocery group.
    route_groups: frozenset[str]
    cite: str


@dataclass(frozen=True)
class BillingScheduleRule:
    """A DC's Billing Master Schedule, which each checked board is set against.

    Operating policy: "Yes, use it to check each board". On a scheduled store that has no line, 2026-11-11:
    "List every scheduled store that has no line, in the plan's notes".
    """

    # The packaged schedule (a path under sample_data/) and the tab each route group is checked against.
    asset: str
    tabs: Mapping[str, str]
    cite: str


@dataclass(frozen=True)
class DeparturePolicy:
    """The latest a DC's trailers leave.

    Operating policy: "The latest planned departure is 01:00 with some low mile, metro-area routes
    leaving as late as 05:00 though we try to limit this to prevent late deliveries." 2026-11-30: "Keep long routes
    by 01:00 and allow 05:00 only for low-mile metro routes." There is no limit on how many trailers a night can have.
    """

    # Minutes after the dispatch day's midnight, so 01:00 the next morning is 1,500.
    usual_latest_minutes: int
    outer_latest_minutes: int
    cite: str
    # Round-trip miles up to which an in-state route counts as a low-mile metro route eligible to leave up to 05:00.
    metro_max_miles: float = 150.0


@dataclass(frozen=True)
class ExpressDeliveryRule:
    """Dedicated morning Acme Express route and Monday-to-Friday MIX delivery schedule.

    Operating policy: one separate Acme Express route a day on a smaller refrigerated truck
    (R26 / 26', 700 cube) leaving around 08:00 on the delivery morning, and Friday Mix2 Acme Express orders deliver Monday.
    """

    accounts: frozenset[str]
    trailer_config: str = "26'"
    trailer_description: str = "26' straight reefer · Acme Express (R26)"
    max_cube: float = 700.0
    max_weight_lbs: float = 26000.0
    max_stops: int = 10
    departure_minutes_from_midnight: int = 8 * 60
    mix_delivery_weekdays: frozenset[int] = frozenset({0, 1, 2, 3, 4})
    cite: str = "Fleet operating policy"


@dataclass(frozen=True)
class TruckLimitRule:
    """What a run may set about the standard trailer, and the cube Acme confirmed it holds.

    Acme Denver confirmed 1,850 cube for a 53', no reduction for stops, in fleet operating policy,
    when it said its routers can only plan to that. The packaged reference plans to 1,850, so the standing cube is the
    confirmed one. A run may plan to another cube or weight in Plan setup to see what the figure changes; a plan above
    the confirmed cube says how many routes pass it.
    """

    confirmed_cube: float
    cite: str
    # What Plan setup accepts, so a typo cannot plan trucks that hold nothing or everything.
    cube_range: tuple[float, float]
    weight_range: tuple[float, float]


@dataclass(frozen=True)
class DcProfile:
    id: str
    label: str
    short_label: str
    dc_code: str
    site: str
    brand_tag: str
    program: str
    cost_center: str
    rate_card_source: str
    board_source_codes: frozenset[str]
    board_sites: frozenset[str]
    default_reference_label: str
    default_reference_detail: str
    equipment_summary: str
    features: DcFeatures
    sessions: tuple[RoutingSessionSpec, ...] = ()
    reference_package: str | None = None
    # Dry vans a day; they go to day-wave routes only, so the day's plans
    # never use more than this between them.
    dry_trailers_per_day: int | None = None
    # Multi-temp trailers available a night for routes carrying Frozen with Fresh.
    multi_temp_trailers_per_night: int | None = None
    # Store code -> (opens, closes) receiving hours from customer answers, for
    # accounts the delivery schedule leaves out. Checked on the plan; the
    # solver keeps the session window.
    receiving_hours: Mapping[str, tuple[str, str]] = MappingProxyType({})
    # Store code -> (starts, ends) of a delivery curfew from customer answers;
    # it may wrap midnight. Checked on the plan; when enforce_delivery_curfews
    # is True, the solver also closes the
    # planned window before the curfew starts.
    delivery_curfews: Mapping[str, tuple[str, str]] = MappingProxyType({})
    enforce_delivery_curfews: bool = False
    commodity_overrides: Mapping[str, tuple[str, str]] = MappingProxyType({})
    # A board commodity code no rule or override gives a group: the run stops until a router names it (Acme SLC
    # 2026-11-12), or the code is planned as refrigerated 34-38F with a warning.
    unknown_commodity_policy: str = UNKNOWN_COMMODITY_DEFAULT_COOLER
    assumptions: tuple[str, ...] = ()
    # Board commodity codes that never share a load with Frozen, normalized
    # as solver/commodity_rules.normalize_code does.
    no_frozen_codes: frozenset[str] = frozenset()
    # Super-combo stores whose Frozen, Grocery and Fresh orders ship together on one route.
    super_combo_stores: frozenset[str] = frozenset()
    # Frozen rides only in the nose of a trailer, so on a load shared with
    # Grocery or Mix its delivery waits for return stops. Checked and costed on the plan (solver.frozen_nose); the solve
    # does not plan the return stops yet.
    frozen_nose_return_stops: bool = False
    # A trailer that carries Frozen with Grocery or Fresh takes it for one store, the trailer's last stop (Acme SLC
    # 2026-11-11 and 2026-11-16). A pass after the solve moves that store last where the route stays feasible and
    # the validator flags the rest (solver.frozen_last); Denver reads Frozen as DEN-R5's nose rule instead.
    frozen_last_rule: bool = False
    # Most Frozen pallets a trailer may carry with Grocery or Fresh: a bulkhead cannot be placed past
    # it, so a heavier Frozen load runs as a Frozen-only trailer.
    frozen_bulkhead_pallets: int | None = None
    # Payload lowered by the stores at the start and end of a route (Acme
    # 2026-10-22). Planned in the solve and checked on every route.
    route_weight_rule: RouteWeightRule | None = None
    # Plan every delivery inside the solo driving and duty hours, as the validator
    # requires: a route may run past them only on the way home, laying over after
    # its final delivery. Without it the solve has no hours
    # limit and can put a stop after the driver is out of hours.
    hos_through_last_delivery: bool = False
    # Stores that always lay over: a route that serves one is a layover route.
    # A run may replace the list in Plan setup; this is the standing list.
    store_layover_rule: StoreLayoverRule | None = None
    # Stores the solve may split between trucks to fill them. SLC splits a
    # store only where that drops a load, so it has no rule.
    fill_split_rule: FillSplitRule | None = None
    # Stores this DC routes apart, as ``solver.store_pairs`` rules; they are copied onto each session's
    # constraints. SLC keeps its own packaged policy, so it lists none here.
    store_pair_rules: tuple[Mapping, ...] = ()
    store_pairs_version: str | None = None
    # Preferred layover-store pairs consolidated onto one route whenever both fit one trailer without adding a route.
    layover_pair_candidates: tuple[tuple[str, str], ...] = ()
    # Dedicated morning Acme Express truck and Monday-to-Friday MIX delivery rule.
    express_rule: ExpressDeliveryRule | None = None
    # Stores the DC does not deliver: their board lines are skipped, with a note on the plan.
    closed_stores_rule: ClosedStoresRule | None = None
    # Stores whose only freight in a route group is cross-dock: held out of the plan unless a run plans them.
    crossdock_only_rule: CrossDockOnlyRule | None = None
    # The Billing Master Schedule each Grocery and Frozen board is checked against; the plan's notes list the scheduled
    # stores that have no line. SLC has no such schedule.
    billing_schedule_rule: BillingScheduleRule | None = None
    # The latest the DC's trailers leave: a plan notes the routes past the usual latest and warns on any past
    # the outer one.
    departure_policy: DeparturePolicy | None = None
    # The cube and weight a run may plan the standard trailer to instead of the reference's, and the cube Acme
    # confirmed. SLC's trailers come from its own reference workbook, so it has none.
    truck_limit_rule: TruckLimitRule | None = None
    # Minutes on site per delivery, used for route timing, hours and cost.
    service_minutes: int = 30
    # Minutes a second delivery takes to a store another route of the plan also serves (the smaller of its pieces), when
    # that is shorter than a first one; None prices every delivery at ``service_minutes``.
    repeat_delivery_minutes: float | None = None
    # The most starts a Thorough search runs for this DC (None: as many as SEARCH_STARTS says). More starts barely help a DC
    # whose plans vary little from start to start: Denver's nine sessions land 2% to 6.5% apart, and the standard start plus
    # three variations keep 0.73% of the 0.95% that sixteen starts would, eight adding 0.17% (artifacts/bestofk-20261111.json),
    # where Salt Lake City's plans vary 4% to 18% and eight starts cost 0.5% less than four on twelve boards.
    search_starts_max: int | None = None
    # Provenance quoted when a driver lays over after the last delivery.
    layover_note: str = (
        "Confirmed by Operating policy: a direct route that cannot return "
        "to the DC within 11h driving / 14h duty lays over after its final "
        "delivery, with all product delivered first. Operating policy: "
        "layover hours carry no driver pay and are not charged. Next-day "
        "effects and the relay-lane fallback are still open (Questions tab, "
        "SLC Q27)."
    )

    def session(self, session_id: str) -> RoutingSessionSpec:
        for spec in self.sessions:
            if spec.id == session_id:
                return spec
        raise KeyError(session_id)

    def session_for_groups(self, route_groups: set[str]) -> RoutingSessionSpec | None:
        wanted = frozenset(route_groups)
        return next((spec for spec in self.sessions if spec.route_groups == wanted), None)

    def dry_trailer_limit(self, session_id: str | None) -> int | None:
        """Dry vans a session may assign: the day's count on the day wave, none at night."""
        if self.dry_trailers_per_day is None:
            return None
        try:
            wave = self.session(session_id or "").wave
        except KeyError:
            return self.dry_trailers_per_day
        return self.dry_trailers_per_day if wave == "day" else 0

    def owns_board(self, source_code: str | None, site: str | None) -> bool:
        return (
            (source_code or "").strip().upper() in self.board_source_codes
            or (site or "").strip().upper() in self.board_sites
        )


SLC = DcProfile(
    id="slc",
    label="Salt Lake City",
    short_label="SLC",
    dc_code="52-DC",
    site="Salt Lake City, UT",
    brand_tag="SLC Distribution Center",
    program="Pilot",
    cost_center="slc",
    rate_card_source="customer_answer_2026-09-24",
    board_source_codes=frozenset({"52-DC"}),
    board_sites=frozenset({"SALT LAKE CITY, UTAH"}),
    default_reference_label="SLC reference + trailer restrictions",
    default_reference_detail=(
        "Restrictions & Locations (2026-03-02), Store Trailer Restrictions "
        "(2026-06-05) and Store Groups (2026-09-24)"
    ),
    equipment_summary="Singles and doubles from the SLC cube chart",
    features=DcFeatures(
        combo_list=True,
        driver_schedule_upload=True,
        store_groups=True,
        relays=True,
        doubles=True,
        routing_sessions=False,
        corridor_lanes=True,
    ),
    # Operating policy: store mail and Grocery Distributor ride with
    # Fresh or Grocery, never with Frozen. DIST CHILL and DIST FRO are not
    # Grocery Distributor.
    no_frozen_codes=frozenset({
        "MAIL", "STORE MAIL", "DIST DRY", "DIST GRO", "DIST GROC", "DIST GROCERY",
    }),
    super_combo_stores=frozenset({"130"}),
    # Acme SLC 2026-11-12, asked what to do with a board commodity code the pilot does not know: "Stop the
    # run until a router names the group". Plan setup asks after Parse; the API takes commodity_groups.
    unknown_commodity_policy=UNKNOWN_COMMODITY_STOP,
    # Operating policy: Frozen rides in the nose behind the bulkhead, so its store is the
    # last stop of the trailer and a second Frozen store goes on another trailer or route.
    frozen_last_rule=True,
)

_DRY = ("DRY", "AMBIENT")
_FRESH = ("REFRIGERATED", "COOLER_34_38F")

# Operating policy: the stores always planned as a layover.
_DENVER_LAYOVER_STORES = (
    "60", "62", "64", "67", "581", "583", "801", "824", "1438", "1554", "1892", "2004",
)
_DENVER_LAYOVER_TEXT = f"{', '.join(_DENVER_LAYOVER_STORES[:-1])} and {_DENVER_LAYOVER_STORES[-1]}"

# Operating policy: "All listed Colorado stores are closed" - the 21 Colorado stores that
# the legacy router's delivery schedule lists and the Denver store list does not (4613 and 4614 have no town in the schedule).
_DENVER_CLOSED_COLORADO = (
    "17", "137", "139", "344", "835", "862", "881", "1038", "1634", "1721", "1792", "2520", "2895", "2915",
    "3723", "4603P", "4604P", "4613", "4614", "4615C", "9844",
)

DENVER = DcProfile(
    id="denver",
    label="Denver",
    short_label="Denver",
    dc_code="05-DC",
    site="Denver, CO",
    brand_tag="Denver Distribution Center · DC 05",
    program="POC",
    cost_center="denver",
    rate_card_source="customer_email_2026-09-23",
    board_source_codes=frozenset({"05-DC"}),
    board_sites=frozenset({"DENVER, COLORADO"}),
    default_reference_label="Denver store list + delivery windows",
    default_reference_detail=(
        "119 stores, Legacy Router delivery windows by session and weekday, "
        "DC 05 dispatch sequence (2026-09-23)"
    ),
    equipment_summary=(
        "53' singles · dry, reefer + multi-temp · 1,850 cube / up to 44,000 lb "
        "(43,000 lb from outside Colorado, 40,000 lb to some stores) · "
        "5 dry a day on the day wave · 25 multi-temp a night · "
        "5 stops, 10 on Frozen-only routes"
    ),
    features=DcFeatures(
        combo_list=False,
        driver_schedule_upload=False,
        store_groups=False,
        relays=False,
        doubles=False,
        routing_sessions=True,
        corridor_lanes=False,
        split_drop=False,
    ),
    search_starts_max=4,
    sessions=(
        RoutingSessionSpec(
            id="grocery",
            label="Grocery",
            route_groups=frozenset({"GRO"}),
            boards="GRO + GR50 cross-dock",
            dispatch="Day wave · departs from 10:00",
            wave="day",
            delivery_day_offset=0,
        ),
        RoutingSessionSpec(
            id="grocery_frozen",
            label="Grocery + Frozen",
            route_groups=frozenset({"GRO", "FRZ"}),
            boards="GRO + GR50 + Frozen",
            dispatch="Day wave · departs from 10:00",
            wave="day",
            delivery_day_offset=0,
        ),
        RoutingSessionSpec(
            id="frozen",
            label="Frozen",
            route_groups=frozenset({"FRZ"}),
            boards="Frozen",
            dispatch="Day wave · departs from 09:00",
            wave="day",
            delivery_day_offset=0,
        ),
        RoutingSessionSpec(
            id="fresh",
            label="Fresh",
            route_groups=frozenset({"MIX"}),
            boards="Mix + Milk",
            dispatch="Night wave · departs 16:30, delivers by 08:00",
            wave="night",
            delivery_day_offset=1,
        ),
        # Operating policy: Frozen can route with Grocery or with
        # perishable; Frozen with perishable needs a multi-temp trailer.
        RoutingSessionSpec(
            id="fresh_frozen",
            label="Fresh + Frozen",
            route_groups=frozenset({"MIX", "FRZ"}),
            boards="Mix + Milk + Frozen",
            dispatch="Night wave · departs 16:30, delivers by 08:00",
            wave="night",
            delivery_day_offset=1,
            board_date_offsets=MappingProxyType({"FRZ": 0}),
            window_route_groups=frozenset({"MIX"}),
        ),
    ),
    reference_package="dc_profiles/denver-05/reference-2026-09-23.json",
    # Operating policy: 5 dry vans a day.
    dry_trailers_per_day=5,
    # Operating policy: Frozen rides only in the nose, so a load
    # shared with Grocery or Mix needs Frozen return stops.
    frozen_nose_return_stops=True,
    # Operating policy: a bulkhead fits only with 22 Frozen pallets or fewer
    # on a trailer; 23 or more must run as a Frozen-only trailer.
    frozen_bulkhead_pallets=22,
    # Operating policy: 44,000 lb, or 43,000 lb when the first
    # stop is outside Colorado, or 40,000 lb when the last stop is one of these.
    # 824 is on the answer's list of exceptions to the 44,000 lb load but not on
    # its 40,000 lb list; Acme Denver confirmed in fleet operating policy that
    # it is held to 40,000 lb as the last stop, like the others.
    route_weight_rule=RouteWeightRule(
        home_state="CO",
        first_stop_outside_lbs=43000.0,
        last_stop_lbs=40000.0,
        last_stop_codes=frozenset({"583", "67", "60", "62", "801", "2004", "824", "1438"}),
    ),
    # Operating policy: all product is delivered before a layover. D10 can make
    # the far store's natural place, last, a lighter load, so the solve now holds
    # every delivery inside the hours rather than turn the route around.
    hos_through_last_delivery=True,
    # Operating policy: "We have some stores that are always
    # planned as a layover." Casper, Sheridan and Gillette WY, Rapid City and
    # Spearfish SD, Durango and Cortez CO, and Farmington and Aztec NM, 223 to
    # 360 miles in a straight line from the DC.
    store_layover_rule=StoreLayoverRule(
        stores=frozenset(_DENVER_LAYOVER_STORES),
        cite="Fleet operating policy",
    ),
    # Operating policy: "Any store near a far route may be split
    # to fill it" and a piece is at least 70 cube. 2026-11-10: the lowest cost plan
    # wins and a line may be cut at any size. 2026-11-13: "change to only
    # split on two routes", so a store ends on two routes at most.
    fill_split_rule=FillSplitRule(
        lump_share=0.5,
        cite="Fleet operating policy",
        max_routes_per_store=2,
    ),
    # Acme Denver 2026-11-06, on which always-lay-over stores its routers put on one route
    # to save a night: "Store 64 pairs with 60 or 62. Store 67 pairs with 60 or 62. Store 583 pairs with 1554
    # or 581. Store 1892 pairs with 801. Stores 2004/1438/824 pair with each other and 801 but never 1892."
    # Only the "never" is a rule the pilot holds; the pairings are what routers do, not something the plan requires.
    store_pair_rules=(
        {
            "id": "den-1892-apart",
            "kind": "apart",
            "stores": ("1892",),
            "not_with": ("2004", "1438", "824"),
            "label": "Store 1892 and stores 2004, 1438 and 824",
            "source": "Fleet operating policy",
            "cite": "Fleet operating policy",
        },
    ),
    store_pairs_version="denver-2026-11-06",
    # Operating policy: keep listed layover pairs on one route
    # whenever both orders fit one trailer, unless splitting across existing routes with space avoids adding a route.
    layover_pair_candidates=(
        ("64", "60"), ("64", "62"), ("67", "60"), ("67", "62"),
        ("583", "1554"), ("583", "581"),
        ("1892", "801"),
        ("2004", "1438"), ("2004", "824"), ("1438", "824"), ("2004", "801"), ("1438", "801"), ("824", "801"),
    ),
    express_rule=ExpressDeliveryRule(
        accounts=frozenset({"22804", "22805", "22806", "22807", "22809", "22815", "22819"}),
    ),
    # Operating policy: 683, 2469 and 2563 are closed,
    # the two Billings stores belong to SLC, all the listed Colorado stores are closed, 4613P/4614P/4615P still deliver,
    # and 1998 closes in fleet operating policy.
    closed_stores_rule=ClosedStoresRule(
        stores=MappingProxyType({
            **{code: ClosedStore("closed") for code in _DENVER_CLOSED_COLORADO},
            "683": ClosedStore("closed"),
            "2469": ClosedStore("closed"),
            "2563": ClosedStore("closed"),
            "4025": ClosedStore("an SLC store"),
            "4041": ClosedStore("an SLC store"),
            "1998": ClosedStore("closed", from_date="2026-11-14"),
        }),
        cite="Fleet operating policy",
    ),
    # the legacy router's routed Grocery files (10/23 and 10/29) give no stop to a store whose only Grocery lines are GR50
    # cross-dock ("rides with Gro"): seven stores a day, 167 and 557 cube. The pilot holds those lines out and says so;
    # Plan setup plans them. Acme Denver confirmed in fleet operating policy that they wait for the store's next
    # Grocery delivery, whatever the store or the size of the order.
    crossdock_only_rule=CrossDockOnlyRule(
        route_groups=frozenset({"GRO"}),
        cite="the legacy router's routed Denver Grocery files, 2026-10-23 and 2026-10-29",
    ),
    # Operating policy: each board is checked against the Billing Master Schedule
    # and the plan's notes list every scheduled store that has no line. Grocery and Frozen have a tab of their own; the
    # Mix board spreads over several, so it is not checked.
    billing_schedule_rule=BillingScheduleRule(
        asset="dc_profiles/denver-05/billing-schedule-2026-09-23.json",
        tabs=MappingProxyType({"GRO": "Grocery", "FRZ": "Frozen"}),
        cite="Fleet operating policy",
    ),
    # Operating policy: the latest planned departure is 01:00, with some low-mile metro
    # routes as late as 05:00, which Acme try to limit.
    departure_policy=DeparturePolicy(
        usual_latest_minutes=25 * 60,
        outer_latest_minutes=29 * 60,
        cite="Fleet operating policy",
    ),
    # Acme Denver confirmed 1,850 cube for a 53' in fleet operating policy: its routers
    # can only plan to that, so the reference plans to it. Plan setup plans a run to another cube or weight, and a plan
    # above 1,850 says how many routes pass it.
    truck_limit_rule=TruckLimitRule(
        confirmed_cube=1850.0,
        cite="Fleet operating policy",
        cube_range=(1000.0, 2400.0),
        weight_range=(20000.0, 50000.0),
    ),
    # Operating policy: 25 multi-temp trailers, all 53' with the
    # same weight and cube.
    multi_temp_trailers_per_night=25,
    # Operating policy: the Acme Express accounts receive 8am-4pm. Operating policy: 22805
    # (Broomfield), 22806 (Aurora), 22815 (Pueblo) and 22819 (Boulder) are Acme Express accounts too, with the same hours.
    receiving_hours=MappingProxyType({
        "22804": ("08:00", "16:00"),
        "22805": ("08:00", "16:00"),
        "22806": ("08:00", "16:00"),
        "22807": ("08:00", "16:00"),
        "22809": ("08:00", "16:00"),
        "22815": ("08:00", "16:00"),
        "22819": ("08:00", "16:00"),
    }),
    # Operating policy: an R before a store number
    # in the legacy router's Routed Trips marks a curfew, no deliveries from 10 PM to 6 AM,
    # and the engine solve keeps the curfew itself while manual router edits remain allowed.
    delivery_curfews=MappingProxyType({
        code: ("22:00", "06:00")
        for code in ("803", "804", "812", "1614", "1998", "2714", "2722", "2919", "3836")
    }),
    enforce_delivery_curfews=True,
    # Operating policy: 60 minutes per delivery.
    service_minutes=60,
    # Operating policy: a second delivery to a store another truck also serves takes less than
    # a first: "Four pallets would typically take 20 minutes to unload". The smaller piece of a store split between
    # routes is priced at 20 minutes; the pilot reads it as 20 minutes a second delivery whatever its size.
    repeat_delivery_minutes=20.0,
    layover_note=(
        "Allowed by the Denver POC answer: all product "
        "is delivered before the layover. Layover hours are not charged "
        "; next-day effects are not modeled."
    ),
    commodity_overrides=MappingProxyType({
        "VAR": _DRY,      # GMHBC (general merchandise / health and beauty)
        "PON": _DRY,      # Ponca cross-dock freight: GR50 with Grocery, Mix2 with Fresh
        "SAL": _DRY,      # seasonal / store supplies (e.g. mule, walk pallet)
        "LUS": _DRY,      # store mail and supplies
        "MLK": _FRESH,
        "EGG": _FRESH,
        # Operating policy: KEH and UTZ "are refrigerated cross dock items that ship on our fresh
        # loads". 2026-11-30: LOC is Fresh (cooler, 34-38F), and unknown codes plan in the cooler with a warning.
        "KEH": _FRESH,
        "UTZ": _FRESH,
        "LOC": _FRESH,
    }),
    assumptions=(
        "One routing session per run: Grocery (GRO + GR50 cross-dock), "
        "Grocery + Frozen, Frozen, Fresh (Mix + Milk) or Fresh + Frozen; "
        "Operating policy: Frozen can route with Grocery or with "
        "perishable, and Grocery does not ride with Fresh. Fresh plans every "
        "Mix board in the run with Milk. On the complete Mix board, group MIX "
        "carries produce, perishables, meat and floral, and group Mix2 carries "
        "grocery, GMHBC, frozen and Ponca lines for stores that also have MIX "
        "freight. Operating policy: the Mix2 items are part of "
        "the super loads, which ride with Fresh as supplied; Mix2 lines that "
        "repeat Grocery or GR50 lines are the same freight and stay in both "
        "sessions until Acme says which dispatch carries them.",
        "Board dates: 0922GRO/FRZ-BATCH and GR50265 (day 265) deliver the same "
        "day; MIX-NIGHT (day 266) delivers the morning after a 16:30 dispatch; "
        "undated boards (Milk, and the complete Mix board's MIX and Mix2 "
        "groups) ride with the Fresh dispatch. On a Fresh + Frozen run the "
        "Frozen board's date is the dispatch day (FRZ-BATCH rides with MIX-NIGHT). "
        "Operating policy: Grocery and Frozen are routed the day "
        "before dispatch and perishable the same day. "
        "A filename date without a year (9.22 MIX.xlsx) is read as the nearest "
        "such date to the upload.",
        "Departures: Grocery from 10:00, Frozen from 09:00, and Fresh and "
        "Fresh + Frozen from 16:30, through the last planned-ready time in the "
        "DC 05 dispatch sequence. Planned departures use the sequence's dock "
        "slots, longest routes first; routes beyond the listed slots leave 15 "
        "minutes apart after the last slot (4 loads per hour after the first "
        "two hours of selection, Acme 2026-10-01 and 2026-10-07). "
        "The sequence does not cap the number of routes. Acme Denver "
        "(2026-11-06): the latest planned departure is 01:00, with "
        "some low-mile metro routes as late as 05:00, which Acme try to "
        "limit, and a night has no limit on trailers. The plan's notes count "
        "the routes after 01:00 and a route after 05:00 is a warning; nothing "
        "steers the solve away from them.",
        "Delivery windows come from the Legacy Router Retail Delivery Schedule for "
        "the session and dispatch weekday; a store without a window uses the "
        "session's typical window. On a Fresh + Frozen run every store uses "
        "its Fresh (MIX) window, which Acme confirmed in fleet operating policy for "
        "Frozen riding with Fresh on a multi-temp trailer. Frozen "
        "off a Mix combo keeps its Frozen window, as in the Frozen and Grocery "
        "+ Frozen sessions, so a night route that carries only Frozen is "
        "flagged. Acme Express "
        "accounts 22804, 22805, 22806, 22807, 22809, 22815 and 22819 receive 08:00-16:00 "
        ". Acme Denver runs them on a Acme Express "
        "truck that leaves around 08:00 with an order selected the day before, which the pilot "
        "does not plan yet, so routes use the session window and are flagged when they reach one "
        "outside those hours. Stores 803, 804, 812, 1614, 1998, 2714, 2722, 2919 and "
        "3836, printed with an R in Legacy Router, take no deliveries from 22:00 to "
        "06:00; the schedule's windows do not "
        "carry that curfew, so routes keep them and a delivery in the curfew is "
        "flagged.",
        "Equipment: 53' tandem singles only. Cube is 1,850 with no stop "
        "degradation: Acme Denver confirmed it in fleet operating policy and said "
        "again in fleet operating policy that its routers can only plan to that, because "
        "routing higher leaves pallets that do not fit on the trailer "
        ". Plan setup can plan a run to another cube or weight, and a "
        "plan above 1,850 says how many routes pass it. Freight goes up to "
        "44,000 lb (Acme "
        "2026-10-22): 43,000 lb when the first stop is outside Colorado, and "
        "40,000 lb when the last stop is 583, 67, 60, 62, 801, 2004, 824 or 1438 "
        "(824, which the answer lists only as an exception to the 44,000 lb "
        "load, is held to 40,000 lb as well: Acme Denver, 2026-11-13). At most 5 "
        "stops, or 10 when every stop on the route "
        "takes only Frozen. A Frozen return "
        "stop counts toward that limit, and a route carries at most 22 Frozen "
        "pallets with other freight, a load with more running as a Frozen-only "
        "trailer. Reefers are "
        "unlimited and may carry Grocery. Denver has 5 dry 53' vans a day "
        ": they go to the day wave's "
        "Grocery-only routes, the heaviest and longest first (weight times "
        "miles, Operating policy: \"best used on heavier, high mileage "
        "routes like Wyoming, South Dakota, Nebraska, Farmington, or "
        "Cortez\"), and night routes take none. "
        "A route that carries Frozen with Fresh or Milk runs a multi-temp "
        "trailer; Denver has 25 a night at the same cube and "
        "weight, and a plan that needs more is flagged.",
        "Commodity codes: VAR (GMHBC), PON (Ponca), SAL (seasonal/supplies) "
        "and LUS (store mail/supplies) are dry; MLK (Milk), EGG and the cross "
        "dock items KEH and UTZ are fresh. "
        "A code that matches no rule, such as LOC, is planned as refrigerated "
        "34-38F and the plan warns; Denver has not been asked to stop the run "
        "for one.",
        "Open co-mingling as at SLC: commodities in one session may share a "
        "trailer; loading arrangement and setpoints stay with the dispatcher.",
        "60 minutes per delivery; 11 hours "
        "driving / 14 hours on duty as at SLC; a layover after the last "
        "delivery is allowed and its hours are not charged. Route building "
        "weighs an estimated $200 hotel plus meal allowance per layover "
        ".",
        f"Stores that always lay over: "
        f"{_DENVER_LAYOVER_TEXT}. A route that serves any of them lays over once, "
        "after its last delivery (a listed store is not moved last), whether or not "
        "the hours alone would need it. The list is the same every day; a run may "
        "change it in Plan setup.",
        "Stores Denver does not run: 683 (Farmington NM) and 2563 "
        "(Chadron NE) are closed, the two Billings MT stores, 4025 and 4041, "
        "belong to SLC, all listed Colorado stores are closed (the 21 Colorado "
        "stores that only the legacy router's delivery schedule lists) and store 1998 "
        "closes in fleet operating policy. A board line for one is left off the "
        "plan, held out on the Order board with the reason, and the plan's "
        "notes name each store and the freight left off; 1998 is skipped from "
        "its closing date. the legacy router's delivery schedule still lists them, so "
        "they stay in this reference. Cheyenne store 2469 is also only in that "
        "schedule and nobody has said it is closed, so it is still planned, "
        "with a note that it is not on the DC store list.",
        "Cross-dock only: the legacy router's "
        "routed Grocery files for 10/23 and 10/29 give a stop to every store "
        "that has regular Grocery freight, with its GR50 cross-dock lines on the "
        "same stop, and none to the seven stores a day whose only Grocery lines "
        "are GR50 cross-dock (167 and 557 cube). A run holds those lines out of "
        "the plan, names the stores in the plan's notes and lists the lines on "
        "the Order board as Cross-dock freight only; they wait for the store's "
        "next Grocery delivery, and Plan setup can plan them instead.",
        "Filling trucks: "
        "any store near a far route may be split to fill it, with each piece "
        "more than 70 cube. The solve plans each temperature group with large "
        "stores whole and again with each offered in two pieces, and keeps the "
        "plan with fewer stops that miss a window, then the cheaper. Of the "
        "plans a Thorough search makes, the cheapest is kept: Acme Denver "
        "said the lowest cost routing solution wins as long as the other rules "
        "hold, with no allowance for fewer high mileage routes, and that the "
        "cost of the whole routing session decides, not any one route's. Store "
        "1892 is never on a route with 2004, 1438 or 824 (Acme Denver "
        "2026-11-06).",
        "Topping off trucks: "
        "once the solve has made its routes, each route in turn is tried as one "
        "to drop. Its stores go, whole or in pieces, onto the room other routes "
        "have left, and freight of a store another route already carries joins "
        "that stop. A piece is cut by whole commodity orders first and then at "
        "any size, each piece more than 70 cube, and a store may end on two "
        "routes at most. The solver then re-plans each "
        "route that gained freight, and the change is kept only when it costs "
        "less, no stop misses a window it met before, no more routes lay over, "
        "no route carries more Frozen with other freight than a bulkhead holds, "
        "no more routes carry Frozen with Fresh than the 25 multi-temp trailers "
        "a night allow (a plan already over them is not made worse), and no "
        "violation or store pair rule is new. A store a pair rule names keeps "
        "its route. The pilot does not add a layover route to save a truck; "
        "DEN-R18 asks how Denver wants layovers chosen by area.",
        "Cost: $2.99 per driving minute, $2.27 per stop minute ($136.20 for a "
        "60-minute delivery) and $199.29 per truck start (one per route); "
        "waiting and layover time are not charged. A second delivery to a "
        "store another route of the plan also serves takes 20 minutes, not 60 "
        ": the solve plans every delivery at 60 minutes, then "
        "the smaller piece of a split store is re-timed and the plan re-priced.",
        "Colorado's 85,000 lb gross limit off interstates (Acme "
        "2026-10-07) is not applied on its own: the freight weights "
        "in Equipment are the ones Acme gave in fleet operating policy, and axle and "
        "bridge weights are not checked. No relays, "
        "doubles, yards, Store Groups or store trailer restrictions.",
        "Stores within 120 miles of the DC are not added to long-haul routes "
        "(SLC local-work rule).",
    ),
)

_PROFILES: dict[str, DcProfile] = {profile.id: profile for profile in (SLC, DENVER)}


def list_profiles() -> tuple[DcProfile, ...]:
    return tuple(_PROFILES.values())


def get_profile(profile_id: str | None) -> DcProfile:
    """Return the named profile; raises KeyError for an unknown id."""
    return _PROFILES[(profile_id or DEFAULT_PROFILE_ID).strip().lower()]


def profile_for_bundle(bundle) -> DcProfile:
    """Profile that produced a bundle. Pre-profile sessions are SLC."""
    try:
        return get_profile(getattr(bundle, "dc_profile", None))
    except KeyError:
        return SLC


def service_minutes_for(bundle) -> int:
    """Minutes on site per delivery for the bundle's DC (SLC: 30)."""
    return profile_for_bundle(bundle).service_minutes


def curfew_last_arrival_min(
    profile: DcProfile, location_code: str, open_min: int, close_min: int
) -> int:
    """Latest planned arrival minute so unloading finishes before a store's curfew starts."""
    if not profile.enforce_delivery_curfews:
        return close_min
    curfew = profile.delivery_curfews.get(location_code)
    if curfew is None:
        return close_min
    starts_text, _ends_text = curfew
    hh, mm = (int(part) for part in starts_text.split(":", 1))
    last_arrival = hh * 60 + mm - profile.service_minutes
    if open_min <= last_arrival < close_min:
        return last_arrival
    return close_min


def profile_owning_board(source_code: str | None, site: str | None) -> DcProfile | None:
    return next(
        (profile for profile in _PROFILES.values() if profile.owns_board(source_code, site)),
        None,
    )


def build_dc_context(
    profile: DcProfile,
    *,
    routing_session=None,
    reference_sources: list[dict] | None = None,
    dry_trailer_limit: int | None = None,
    dry_trailers_used: int | None = None,
    multi_temp_trailer_limit: int | None = None,
    multi_temp_trailers_used: int | None = None,
):
    """The DcContext a plan carries so every surface names its DC and assumptions."""
    from .models import DcContext

    return DcContext(
        profile_id=profile.id,
        label=profile.label,
        short_label=profile.short_label,
        dc_code=profile.dc_code,
        brand_tag=profile.brand_tag,
        program=profile.program,
        routing_session=routing_session,
        equipment_summary=profile.equipment_summary,
        dry_trailer_limit=dry_trailer_limit,
        dry_trailers_used=dry_trailers_used,
        multi_temp_trailer_limit=multi_temp_trailer_limit,
        multi_temp_trailers_used=multi_temp_trailers_used,
        assumptions=list(profile.assumptions),
        reference_sources=list(reference_sources or []),
    )


def _truck_limits(profile: DcProfile) -> dict | None:
    """The trailer cube and weight the DC plans to, what Plan setup may set instead, and the cube Acme confirmed."""
    rule = profile.truck_limit_rule
    if rule is None:
        return None
    from .dc_sessions import default_package

    equipment = default_package(profile).equipment
    return {
        "max_cube": equipment.max_cube,
        "max_weight_lbs": equipment.max_weight_lbs,
        "confirmed_cube": rule.confirmed_cube,
        "source": rule.cite,
        "cube_range": list(rule.cube_range),
        "weight_range": list(rule.weight_range),
    }


def profile_summary(profile: DcProfile) -> dict:
    """API shape used by GET /api/dc-profiles."""
    from .solver.cost_model import DC_MINUTE_RATE_CARDS

    card = DC_MINUTE_RATE_CARDS[profile.cost_center]
    return {
        "id": profile.id,
        "label": profile.label,
        "short_label": profile.short_label,
        "dc_code": profile.dc_code,
        "site": profile.site,
        "brand_tag": profile.brand_tag,
        "program": profile.program,
        "cost_center": profile.cost_center,
        "rate_card": {
            "label": card.name,
            "drive_per_minute": card.drive_per_minute,
            "non_drive_per_minute": card.non_drive_per_minute,
            "fixed_per_trip": card.fixed_per_trip,
        },
        "default_reference": {
            "label": profile.default_reference_label,
            "detail": profile.default_reference_detail,
        },
        "equipment_summary": profile.equipment_summary,
        "features": {
            "combo_list": profile.features.combo_list,
            "driver_schedule_upload": profile.features.driver_schedule_upload,
            "store_groups": profile.features.store_groups,
            "relays": profile.features.relays,
            "doubles": profile.features.doubles,
            "routing_sessions": profile.features.routing_sessions,
        },
        "sessions": [
            {
                "id": spec.id,
                "label": spec.label,
                "boards": spec.boards,
                "dispatch": spec.dispatch,
            }
            for spec in profile.sessions
        ],
        "assumptions": list(profile.assumptions),
        # The standing list a run may replace in Plan setup; empty where there is none.
        "layover_stores": (
            sorted(profile.store_layover_rule.stores, key=lambda code: (len(code), code))
            if profile.store_layover_rule else []
        ),
        "layover_stores_source": profile.store_layover_rule.cite if profile.store_layover_rule else None,
        # Stores with only cross-dock freight: a run holds them out unless Plan setup plans them.
        "crossdock_only": (
            {"route_groups": sorted(profile.crossdock_only_rule.route_groups), "default": "hold",
             "source": profile.crossdock_only_rule.cite}
            if profile.crossdock_only_rule else None
        ),
        # The trailer's cube and weight, which Plan setup may set for one run; None where the DC has no such rule.
        "truck_limits": _truck_limits(profile),
        # What a run does with a commodity code no rule names: "stop" until a router names its group, or "default_cooler".
        "unknown_commodity_policy": profile.unknown_commodity_policy,
    }
