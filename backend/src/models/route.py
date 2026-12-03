from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, computed_field


Severity = Literal["INFO", "WARNING", "VIOLATION"]
RELAY_OPERATING_POLICY_VERSION = "slc-relays-2026-09-22"
PlanStatus = Literal[
    "action_required", "confirmation_required", "relay_artifacts_required", "release_ready",
]


class Exception_(BaseModel):
    """Validation finding (violation, warning, or info)."""
    severity: Severity
    code: str
    message: str
    route_id: str | None = None
    location_code: str | None = None
    # A router may accept a violation they judge runnable (Fleet Operations 2026-08-14).
    # An accepted finding still shows, it just stops holding the plan back.
    acknowledged: bool = False
    acknowledged_reason: str | None = None
    acknowledged_at: str | None = None

    def ack_key(self) -> tuple[str, str]:
        return (self.route_id or "", self.code)


class StopOrderLine(BaseModel):
    """Per-order detail attached to a RouteStop so the dispatcher drill-down
    can show what's actually inside each store delivery without an extra
    round-trip to the backend.
    """
    order_id: str
    commodity_group: str
    temperature_group: str
    weight_lbs: float
    cube: float
    cases: int
    # ROB passthrough — populated when the order came from a Routable Order
    # Board workbook so the route-board drill-down can show the raw commodity
    # label and cross-dock relationship the dispatcher recognises.
    commodity_raw: str | None = None
    is_crossdock: bool = False
    cross_dock_for: str | None = None
    # Run setup's reading of the board the line came from: fresh, frozen or
    # grocery (run_setup.order_commodity). Plans saved before 2026-10-01 lack
    # it; the Distributor/mail-with-Frozen check needs it to see Frozen.
    board_commodity: str | None = None
    # The board's Pal column for this line (a split line carries its share); None when the
    # board gives none. Frozen pallets on a shared trailer are checked against it.
    pallets: float | None = None


class RouteDepot(BaseModel):
    location_code: str
    location_name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class TrailerLoadLine(BaseModel):
    """One order line, or the part of it, on one trailer of a set."""
    order_id: str
    commodity_group: str
    commodity_raw: str | None = None
    board_commodity: str | None = None
    weight_lbs: float
    cube: float
    cases: int
    # Part of the routed order line on this trailer: 1.0 is the whole line.
    share: float = 1.0


class TrailerLoadStop(BaseModel):
    location_code: str
    location_name: str
    weight_lbs: float
    cube: float
    cases: int
    lines: list[TrailerLoadLine] = Field(default_factory=list)
    # True when the store's freight also rides on the set's other trailer.
    split: bool = False
    # True when a Boise relay delivers the store on the way, once with both
    # trailers, not on a trailer's own tour.
    en_route: bool = False


class TrailerLoad(BaseModel):
    """What one trailer of a set carries, under its own route number.

    Operating policy: WMS needs each trailer's stores and
    orders, so the lead takes the route's number and the pup the next one.
    """
    position: Literal["lead", "pup"]
    trailer_config: str
    route_number: str | None = None
    stops: list[TrailerLoadStop] = Field(default_factory=list)
    weight_lbs: float
    cube: float
    cases: int
    cube_capacity: float
    # The most this trailer carries in the set: the lead's confirmed
    # limit, or for the pup what the lead leaves of the set's limit and never
    # more than the lead; on a set not yet confirmed, the lower of the
    # trailer's rating and its share of the set's limit by length.
    weight_limit_lbs: float
    # "planned" for a set delivered intact; "relay_tour" when a Sundries relay
    # delivers this trailer on its own tour.
    source: Literal["planned", "relay_tour"] = "planned"


class RouteStop(BaseModel):
    sequence: int
    location_code: str
    location_name: str
    latitude: float
    longitude: float
    arrival_minutes_from_start: float
    departure_minutes_from_start: float
    window_close_minutes: float | None = None
    window_margin_minutes: float | None = None
    weight_delivered_lbs: float
    cube_delivered: float
    order_ids: list[str]
    on_time: bool
    orders: list[StopOrderLine] = Field(default_factory=list)
    # True when any order line at this stop is a cross-dock load.
    # The route-board UI uses this to render a leading `*` on the stop
    # code (matches Acme's existing dispatcher convention).
    is_crossdock: bool = False
    # Distinct staging destinations for cross-dock loads at this stop
    # (usually 0 or 1 entries, occasionally multiple when a stop pools
    # XDOCK lines for different downstream stores).
    cross_dock_for: list[str] = Field(default_factory=list)
    # Minutes this delivery takes when they differ from the DC's standard per delivery: a second delivery to a store
    # that another route of the plan also serves (Acme Denver). None is the DC's standard.
    service_minutes: float | None = None


class CostLine(BaseModel):
    """One line of a route's cost math (e.g. Line-haul, Deliveries, Yard pay)."""
    label: str
    detail: str
    amount: float


class CostBreakdown(BaseModel):
    """Itemized cost math for a route, shown in the drawer's Cost math section.

    ``vs_singles_usd`` / ``saved_vs_singles_usd`` are populated only for a
    consolidated doubles set: what the two separate singles would have cost, and
    the saving that justified the merge."""
    lines: list[CostLine]
    total: float
    vs_singles_usd: float | None = None
    saved_vs_singles_usd: float | None = None


class Route(BaseModel):
    route_id: str
    trailer_config: str
    temperature_group: str
    stops: list[RouteStop]
    total_miles: float
    total_minutes: float
    drive_minutes: float | None = Field(default=None, ge=0)
    total_weight_lbs: float
    total_cube: float
    weight_capacity_lbs: float
    cube_capacity: float
    weight_utilization: float = Field(ge=0)
    cube_utilization: float = Field(ge=0)
    estimated_cost_usd: float
    on_time: bool
    states_traversed: list[str]
    # Set by the post-solve trailer right-sizing pass when the route was
    # swapped down from a bigger combo to a smaller fit-for-purpose trailer.
    # Frontend renders a `↓` pill on the trailer column for these routes.
    rightsized_from: str | None = None
    # Set when an unstaffed set was re-equipped so an area-qualified doubles
    # driver can take it (Montana stores cap area-driver sets at 76 ft, so a
    # 40+40 becomes a 48+28). Holds the configuration it replaced.
    area_driver_reequip_from: str | None = None
    # Wave-slot assignment from the Driver Schedule (Aaron 2026-06-05 wkbk).
    # `planned_departure` is "HH:MM" of the dispatch slot the route was
    # mapped to; `wave_label` repeats it for UI sort/display; `wave_slot`
    # is the 0-based ordinal within the wave (Acme's dispatcher UI
    # numbers these 21:00 / 21:01 / 21:02 / 21:03 — the suffix is the slot).
    # All None when no Driver Schedule was uploaded.
    planned_departure: str | None = None
    wave_label: str | None = None
    wave_slot: int | None = None
    # Departure in minutes after midnight of the dispatch day, for DC profiles
    # with a dispatch window. Stop arrivals share that clock (1440+ = next day).
    departure_minutes: float | None = Field(default=None, ge=0)
    # Trailer body for profiles that distinguish dry vans, reefers and
    # multi-temp trailers (Denver; Frozen with Fresh rides multi-temp).
    trailer_body: Literal["dry", "reefer", "multi_temp"] | None = None
    # True when the entire route was generated to service a cross-dock
    # consolidation (every stop is XDOCK). Convenience flag for the UI;
    # the per-stop is_crossdock is the source of truth.
    has_crossdock: bool = False
    # True when this set of doubles was formed by the post-solve doubles
    # consolidation (Fleet Operations 2026-07-01): two long-haul singles combined
    # onto one set that runs the line-haul to the Sundries break yard
    # and splits to singles for delivery. The stores are served by the delivery
    # singles, so per-store combo-length caps do not apply to this line-haul
    # set (the validator skips STORE_TRAILER_LENGTH for it).
    consolidated_set: bool = False
    # A merged set that stays on one delivery tour; no split-to-singles credit.
    intact_set: bool = False
    # When consolidated_set, the short name of the break yard where the set
    # splits to singles ("Sundries" under the confirmed policy). None otherwise.
    break_yard: str | None = None
    # Paired line-haul at Sundries only. Butte split-delivery examples from
    # August were superseded by Aaron's September 21 clarification.
    # Unlike ``consolidated_set``, the two loads are NOT merged: each
    # keeps its own stops and delivers separately after the break, so their
    # downstream directions may diverge. These fields say that this route rides
    # to ``linehaul_yard`` as one half of a set shared with
    # ``linehaul_partner_route_id``.
    linehaul_partner_route_id: str | None = None
    linehaul_yard: str | None = None
    linehaul_set_config: str | None = None
    # Trailer this load occupies within that set, e.g. "40'" of a "40+40".
    linehaul_component_config: str | None = None
    # "lead" or "pup". The heavier load always leads (Fleet Operations 2026-07-01: "the
    # lead must weigh more than the pup at all times during the route").
    linehaul_role: str | None = None
    # HOS-driven relay flags (Fleet Operations 2026-07-08: "19 of 25 routes exceed
    # driver HOS; a layover is not acceptable — if going to Boise Valley or MT
    # north of Butte, a relay should be used to eliminate the layover"). Set by
    # the post-solve ``apply_hos_relays`` pass:
    #   * ``relay_recommended`` — this route busts a single driver's HOS AND
    #     serves a relay lane, so a relay (not a layover) is the right answer.
    #   * ``relay_applied`` — the route is planned as a relay. This is
    #     provisional while ``relay_capacity_assumed`` is True; after Daily
    #     Staffing is edited it means an explicit turn is available.
    #   * ``relay_lane`` / ``relay_yard`` — the lane ("Boise Valley" / "Montana")
    #     and break/hand-off yard ("Sundries" / "Butte") for the relay.
    relay_recommended: bool = False
    relay_applied: bool = False
    relay_capacity_assumed: bool = False
    relay_lane: str | None = None
    relay_yard: str | None = None
    # Why the route needs a relay turn: "hos" (a single driver cannot finish
    # it), "relay_only" (it carries a store Acme allows only on relay
    # loads) or "doubles_staffing" (a lane set no area-qualified
    # direct-doubles driver can take, so a spare relay turn carries it, as in
    # the legacy router's 9/26 Fresh plan). None when no relay is recommended.
    relay_reason: Literal["hos", "relay_only", "doubles_staffing"] | None = None
    # First-class relay execution state. The detailed RelayPlan stays once in
    # the session-level RelayResult; these scalar fields keep readiness and
    # plan totals self-contained without creating a Route <-> RelayPlan model
    # import cycle.
    relay_artifacts_ready: bool = False
    relay_driver_count: int | None = None
    relay_max_leg_drive_hours: float | None = None
    relay_distance_source: str | None = None
    relay_block_code: str | None = None
    relay_block_message: str | None = None
    pre_relay_miles: float | None = None
    pre_relay_cost_usd: float | None = None
    pre_relay_cost_breakdown: CostBreakdown | None = None
    # Outcome of the post-solve layover check: why a
    # route still lays over after its last delivery, or that it was re-planned
    # to return the same day. Plain text for the validator and the drawer.
    layover_decision: str | None = None
    # Butte shift check outcome: why an intact
    # Montana load was regrouped so its Butte delivery turn fits one shift, or
    # why it was kept. Plain text for the drawer.
    butte_shift_decision: str | None = None
    # Legacy Router-style route number: delivery-day digit
    # (Sun=1 ... Sat=7), commodity digit (Fresh 5, Frozen 2, Grocery 3), then a
    # two-digit sequence, e.g. "6501". route_id stays the internal key.
    route_number: str | None = None
    # Operating policy: a set of doubles carries two route
    # numbers, the lead trailer's (route_number) and the pup's, the next one
    # (7514 and 7515), because WMS takes each trailer's stores and orders. It
    # is still one route with one driver and one fixed charge.
    pup_route_number: str | None = None
    # Lead and pup loads of a set, in that order (solver.trailer_loading).
    # Empty for a single trailer.
    trailer_loads: list[TrailerLoad] = Field(default_factory=list)
    # True when the solver's stop order was run the other way so the store
    # nearest the DC is delivered first.
    nearest_first_applied: bool = False
    # True when the stop times came from the solver's time dimension, which
    # adds a stop's own service period before its "arrival": each arrival is
    # the true arrival plus one service period, and the gap between one
    # departure and the next arrival is the drive. A hand edit or a
    # priority-first reorder stamps the true arrival, so this stays False.
    stop_times_include_service: bool = False
    # The router set this stop order by hand. A relay delivery driver runs it as set instead of re-ordering
    # the stops from the yard.
    stop_order_by_router: bool = False
    # While a Butte relay's stops show its delivery driver's order and times,
    # the order and times from the DC are kept here; clear_relay_artifacts
    # puts them back.
    pre_relay_stops: list[RouteStop] | None = None
    # Montana corridor check: why a set
    # was regrouped to stay in one corridor out of Butte, or why it still
    # crosses corridors. Plain text for the drawer.
    corridor_decision: str | None = None
    # Frozen last-stop check: why a route's Frozen store was moved to the last
    # stop, or why it could not be. Plain text for the drawer.
    frozen_last_decision: str | None = None
    # Itemized cost math (Line-haul/Deliveries/Yard pay [+ Break & reconnect]).
    # Populated post-solve; drives the drawer's always-visible Cost math section.
    cost_breakdown: CostBreakdown | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def relay_route_numbers(self) -> list[str]:
        """Route number of each driver's leg when this route runs as a relay."""
        if not self.relay_applied:
            return []
        return relay_leg_route_numbers(self.route_number, self.relay_yard)


def relay_leg_route_numbers(route_number: str | None, relay_yard: str | None) -> list[str]:
    """Legacy Router numbers every relay leg.

    Butte: SLC driver 7512, Butte exchange shuttle 7512R, Butte delivery driver
    7512R1. Boise: SLC driver 7535, Sundries relay-and-deliver driver 7535R.
    """
    if not route_number:
        return []
    if relay_yard == "Butte":
        return [route_number, f"{route_number}R", f"{route_number}R1"]
    if relay_yard == "Sundries":
        return [route_number, f"{route_number}R"]
    return [route_number]


class NaiveBaseline(BaseModel):
    """A "do-nothing" comparison baseline used to quantify optimizer savings.

    The default mode (`one_truck_per_stop`) sends one dedicated truck per
    (store, temperature_group) on a round-trip from the depot — what a
    dispatch desk would do with no consolidation at all. Callers can swap in
    other naive policies via `NaiveBaselineOptions`.

    `cost_breakdown` and `rate_card` make the calculation auditable so a
    user can see exactly which dollars come from miles vs stops vs the fixed
    per-route cost.
    """
    total_routes: int
    total_miles: float
    total_cost_usd: float

    # Calculation transparency / customization
    mode: str = "one_truck_per_stop"
    description: str = "One dedicated truck per (store, temperature group), round-trip from depot"
    cost_breakdown: dict[str, float] = Field(default_factory=dict)
    rate_card: dict[str, float] = Field(default_factory=dict)
    options: dict[str, float | int | bool | str] = Field(default_factory=dict)


class OversizeSetOpportunity(BaseModel):
    """A split store whose whole load would ride one legal set, slightly over.

    Fleet Operations 2026-08-14 on store 183 (Jackson, WY): "R14 and R18 would fit on a
    48/28 with an approval for the slight over cube. How can we prompt a review
    and once accepted the engine will automatically move to the set of double?"
    The store caps LCV combos at 76 ft, so a 48/28 is the largest set it can
    receive, and the day's volume sits just over that trailer's rating. Only the
    router can approve running over rating, so the engine proposes and waits.
    """
    location_code: str
    location_name: str | None = None
    route_ids: list[str]
    temperature_group: str | None = None
    trailer_config: str
    total_weight_lbs: float
    total_cube: float
    cube_capacity: float
    weight_capacity_lbs: float
    cube_over: float
    cube_over_pct: float
    routes_saved: int


class SplitFinding(BaseModel):
    """A single store whose volume forced delivery on >1 route on the same day.

    A *true* split keeps the same `temperature_group` across routes — the
    store's same-temp demand exceeded one trailer's capacity. Multi-temp
    deliveries (one truck per temp group) are tracked separately as
    `MultiTempDelivery`; they aren't splits in the dispatcher sense, they're
    cold-chain segregation.
    """
    location_code: str
    location_name: str | None = None
    route_ids: list[str]
    temperature_group: str | None = None
    total_weight_lbs: float
    total_cube: float
    total_cases: int | None = None
    reason: str  # "weight_over_one_trailer" | "cube_over_one_trailer" | "over_store_trailer_limit" | "dist_mail_not_with_frozen" | "fewer_loads" | "one_corridor" | "fills_routes" | "stop_count_cap" | "below_cube_floor" | "other"
    smallest_chunk_cube: float | None = None  # smallest per-route chunk; surfaces violations of the 70-cube floor


class MultiTempDelivery(BaseModel):
    """A store that receives ≥1 truck per temperature group on the same day.

    Not a split — expected behavior when a store needs e.g. frozen + cooler +
    dry on the same date. Surfaced separately so dispatchers can see them
    without confusing them with capacity-driven splits.
    """
    location_code: str
    location_name: str | None = None
    temperature_groups: list[str]
    route_ids: list[str]


class YardLinehaulOpportunity(BaseModel):
    """Aggregate capacity/cost case for repacking freight into yard sets.

    This is analysis only, not an applied route mutation. It states when a
    downstream re-solve is required before the target set count is accepted.
    """
    yard: str
    set_config: str
    component_config: str
    current_single_routes: int
    current_route_ids: list[str]
    total_weight_lbs: float
    total_cube: float
    minimum_sets_by_aggregate_capacity: int
    downstream_trailers_available: int
    requires_downstream_repack: bool
    estimated_linehaul_miles_saved: float
    estimated_linehaul_cost_saved_usd: float


class PlanReadiness(BaseModel):
    status: PlanStatus
    release_ready: bool
    action_route_ids: list[str]
    violation_checks: int
    provisional_relay_route_ids: list[str]
    relay_artifact_route_ids: list[str]
    acknowledged_checks: int = 0


def assess_plan_readiness(
    routes: list[Route], exceptions: list[Exception_],
) -> PlanReadiness:
    all_violations = [f for f in exceptions if f.severity == "VIOLATION"]
    acknowledged = [f for f in all_violations if f.acknowledged]
    violations = [f for f in all_violations if not f.acknowledged]
    action_route_ids = sorted({
        finding.route_id or f"PLAN:{finding.code}:{finding.location_code or ''}"
        for finding in violations
    })
    provisional_relay_route_ids = sorted(
        route.route_id
        for route in routes
        if route.relay_applied and route.relay_capacity_assumed
    )
    relay_artifact_route_ids = sorted(
        route.route_id
        for route in routes
        if route.relay_applied
        and not route.relay_capacity_assumed
        and not route.relay_artifacts_ready
    )
    if violations:
        status: PlanStatus = "action_required"
    elif provisional_relay_route_ids:
        status = "confirmation_required"
    elif relay_artifact_route_ids:
        status = "relay_artifacts_required"
    else:
        status = "release_ready"
    return PlanReadiness(
        status=status,
        release_ready=status == "release_ready",
        action_route_ids=action_route_ids,
        violation_checks=len(violations),
        provisional_relay_route_ids=provisional_relay_route_ids,
        relay_artifact_route_ids=relay_artifact_route_ids,
        acknowledged_checks=len(acknowledged),
    )


class DcRoutingSession(BaseModel):
    """The single routing session (wave) a DC-profile run plans."""
    id: str
    label: str
    route_groups: list[str]
    boards: list[str] = Field(default_factory=list)
    dispatch_date: str
    delivery_date: str
    weekday: str
    dispatch_window: tuple[str, str]
    overnight: bool = False


class DcContext(BaseModel):
    """Which distribution-center profile and assumptions produced a plan."""
    profile_id: str
    label: str
    short_label: str
    dc_code: str
    brand_tag: str
    program: str
    routing_session: DcRoutingSession | None = None
    equipment_summary: str | None = None
    dry_trailer_limit: int | None = None
    dry_trailers_used: int | None = None
    multi_temp_trailer_limit: int | None = None
    multi_temp_trailers_used: int | None = None
    assumptions: list[str] = Field(default_factory=list)
    reference_sources: list[dict[str, str | None]] = Field(default_factory=list)


class SearchCandidate(BaseModel):
    """One search of a Thorough run (the standard one or a variation) and the plan it gave (before the choice)."""

    name: str
    routes: int
    cost_usd: float
    violations: int
    chosen: bool = False
    # Seconds the start took through the whole pipeline: the standard start in the request's own process, the others in
    # their worker processes (which run at the same time, so these do not add up to the wall time).
    seconds: float | None = None


class SearchReport(BaseModel):
    """How the plan was searched: one standard start, or several with the best kept."""

    effort: Literal["standard", "thorough"]
    starts: int
    candidates: list[SearchCandidate] = Field(default_factory=list)
    # Why a Thorough request ran as Standard (too few CPUs, a busy pool, a failed worker).
    note: str | None = None
    # Wall-clock seconds the whole search took: the standard start plus the wait for the extra starts.
    wall_seconds: float | None = None


class AssumptionApplied(BaseModel):
    """A working assumption the plan relies on, with the routes it touched."""

    id: str
    question_id: str
    title: str
    summary: str
    route_ids: list[str] = Field(default_factory=list)


class OptimizationResult(BaseModel):
    # Historical results may predate the recorded origin; never substitute today's DC.
    depot: RouteDepot | None = None
    # None on results saved before DC profiles existed; treat those as SLC.
    dc_context: DcContext | None = None
    # SLC routing-day setup this plan was built for (commodity, delivery day,
    # store delivery schedule, lines held out). None when no run setup applied.
    run_setup: dict | None = None
    # Totals as the engine returned them:
    # total_miles, total_routes, total_cost_usd and manual_edits. Manual stop
    # moves keep this baseline so the drawer can show miles vs engine solve.
    engine_solve: dict | None = None
    # How the plan was searched (Standard or Thorough) and which working
    # assumptions it relies on (see the Questions tab). None / empty on older plans.
    search_report: SearchReport | None = None
    assumptions_applied: list[AssumptionApplied] = Field(default_factory=list)
    relay_policy_version: str | None = None
    commodity_mixing_policy: Literal["open", "bulkhead"] = "bulkhead"
    cost_model: Literal["legacy", "per_minute"] = "legacy"
    cost_center: str | None = None
    routes: list[Route]
    exceptions: list[Exception_]
    considerations: list[str]  # "Applied: cube degradation by stop count", etc.
    relaxed_constraints: list[str]
    total_routes: int
    total_miles: float
    total_cost_usd: float
    average_weight_utilization: float
    average_cube_utilization: float
    naive_baseline: NaiveBaseline
    savings_usd: float
    savings_percent: float
    solver_status: str
    solve_seconds: float
    # Where the solve's time went, in seconds: the base solve (every temperature group, with its large-store variant) and
    # everything after it (the operating passes, the totals). Empty on plans saved before it was recorded.
    timings: dict[str, float] = Field(default_factory=dict)
    splits: list[SplitFinding] = Field(default_factory=list)
    oversize_set_opportunities: list[OversizeSetOpportunity] = Field(default_factory=list)
    multi_temp_deliveries: list[MultiTempDelivery] = Field(default_factory=list)
    yard_linehaul_opportunities: list[YardLinehaulOpportunity] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Doubles consolidation summary (Fleet Operations 2026-07-01). `doubles_sets` is how
    # many sets of doubles the post-solve pass formed by combining long-haul
    # singles; `doubles_savings_usd` is the modelled saving vs running those
    # singles separately. Both 0 when nothing consolidated.
    doubles_sets: int = 0
    doubles_savings_usd: float = 0.0

    def relay_policy_findings(self) -> list[Exception_]:
        stale = getattr(self, "relay_policy_version", None) != RELAY_OPERATING_POLICY_VERSION
        affected = [
            route for route in self.routes
            if (
                stale and (
                    route.relay_recommended or route.relay_applied
                    or route.consolidated_set or route.linehaul_partner_route_id
                )
            ) or (
                route.consolidated_set and route.break_yard != "Sundries"
            ) or (
                route.linehaul_partner_route_id is not None
            ) or (
                route.relay_yard is not None and route.relay_yard not in {"Butte", "Sundries"}
            )
        ]
        return [
            Exception_(
                severity="VIOLATION",
                code="RELAY_POLICY_REPLAN_REQUIRED",
                route_id=route.route_id,
                message=(
                    f"{route.route_id} needs review under the confirmed relay policy. "
                    "Re-optimize before release: Butte uses three confirmed driver "
                    "legs; Boise uses two drivers with sequential trailer deliveries "
                    "by the same receiving driver. Exchange points are not delivery bases."
                ),
            )
            for route in affected
        ]

    @computed_field
    @property
    def readiness(self) -> PlanReadiness:
        return assess_plan_readiness(self.routes, self.exceptions)
