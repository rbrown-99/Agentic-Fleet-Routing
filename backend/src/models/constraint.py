from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from .jurisdiction import JurisdictionRuleCatalog


RestrictionType = Literal[
    "INTERSTATE_ONLY",
    "HIGHWAY_RESTRICTION",
    "WEIGHT_LIMIT",
    "UNRESTRICTED",
]


class TrailerConfig(BaseModel):
    trailer_config: str
    description: str
    max_weight_lbs: float = Field(gt=0)
    max_cube_1stop: float = Field(gt=0)
    max_stops: int = Field(gt=0)
    # Higher stop cap for a route whose every stop takes only Frozen freight
    # (Denver DEN-R13). None applies max_stops to every route.
    frozen_only_max_stops: int | None = Field(default=None, gt=0)


class CubeDegradation(BaseModel):
    """Cube capacity by stop count. Index 1..N -> capacity (cubic feet)."""
    trailer_config: str
    cube_by_stops: dict[int, float]

    def cube_for_stops(self, n_stops: int) -> float:
        if n_stops <= 0:
            n_stops = 1
        keys = sorted(self.cube_by_stops)
        if n_stops in self.cube_by_stops:
            return self.cube_by_stops[n_stops]
        # Use largest entry <= n_stops, else smallest available.
        applicable = [k for k in keys if k <= n_stops]
        if applicable:
            return self.cube_by_stops[max(applicable)]
        return self.cube_by_stops[keys[0]]

    @property
    def max_stops(self) -> int:
        return max(self.cube_by_stops) if self.cube_by_stops else 0


class RoadRestriction(BaseModel):
    state: str
    trailer_config: str  # may be "ALL"
    restriction_type: RestrictionType
    restriction_detail: str
    # A row may carry both a network-access rule and a weight cap. Keeping the
    # values structured prevents an INTERSTATE_ONLY row from losing its weight
    # limit during enforcement.
    max_weight_lbs: float | None = Field(default=None, gt=0)
    max_off_interstate_miles: float | None = Field(default=None, ge=0)

    def applies_to(self, trailer_config: str) -> bool:
        return self.trailer_config == "ALL" or self.trailer_config == trailer_config


class CostProxy(BaseModel):
    cost_type: str
    value: float
    unit: str


class TempCompatGroup(BaseModel):
    """Which temperature groups a given trailer config is allowed to carry together.

    Parsed and stored from the customer "Trailer Compat" sheet. Single-temp
    one-box combinations are Fresh+Grocery or Frozen+Grocery behind one
    removable bulkhead; Fresh+Frozen may only share a tractor when they remain
    in separate trailers of a set. SLC does not use dual-temp trailers.
    """
    trailer_config: str
    allowed_temp_groups: list[str]  # e.g. ["COOLER_34_38F", "FREEZER_0F"]
    notes: str | None = None


class StoreTrailerRestriction(BaseModel):
    """Per-store trailer-length compliance from Aaron's 2026-06-05
    "Store Trailer Restrictions" workbook (item #9 of the 2026-06-03
    customer feedback).

    Three independent length caps in feet:
      * max_single_trailer_ft: longest single trailer the store can accept
        (typically 53 fleet-wide; will trim a store to 48 / 45 / 40 when
        the dock geometry forces it).
      * max_lcv_relay_ft: longest LCV/combo allowed on a relay (DC → store
        → DC). `None` means "no LCVs allowed at this store" (e.g. store
        3360 has N/A — singles only).
      * max_lcv_dsd_ft: longest LCV/combo allowed on a DSD direct-store-
        delivery trip. May differ from the relay value (Montana sites
        commonly allow 80' relay but cap DSD at 76').

    The solver enforces these as hard filters when picking a trailer for
    a stop. Use the `is_single_allowed` helper to ask the model a single yes/no
    question.
    """
    store_code: str
    state: str
    max_single_trailer_ft: int = Field(gt=0)
    max_lcv_relay_ft: int | None = None
    max_lcv_dsd_ft: int | None = None
    notes: str | None = None

    def is_single_allowed(self, trailer_length_ft: int) -> bool:
        return trailer_length_ft <= self.max_single_trailer_ft


class DailyResourceSlot(BaseModel):
    """One row from a day-of-week sheet in Aaron's "Driver Schedule" workbook
    (item #10). Captures how many drivers + trailers of each kind are
    scheduled for a given lane/destination at a given departure time.
    """
    load_type: str | None = None     # "Relay" / "Relay 1" / "DSD" / etc.
    destination: str | None = None   # free-form: store number, "Western Montana", ...
    doubles: int = 0                 # number of double-trailer (LCV) units
    singles: int = 0                 # number of single-trailer units
    departure_time: str | None = None  # "21:00", "09:00", or None when blank
    temp_group: str                    # "FRESH" | "FROZEN" | "GROCERY"
    shape_unspecified: bool = False

    @property
    def generic_units(self) -> int:
        """Timed, non-optional rows with no shape count represent one slot."""
        if not self.shape_unspecified or not self.departure_time:
            return 0
        text = f"{self.load_type or ''} {self.destination or ''}".lower()
        return 0 if "additional" in text else 1

    @property
    def scheduled_units(self) -> int:
        return max(0, self.doubles) + max(0, self.singles) + self.generic_units


class DailyResourceProfile(BaseModel):
    """Aggregated driver + trailer capacity for one day-of-week, with the
    per-temp daily caps the solver enforces and the list of combo-eligible
    stores that are allowed to ride on cross-temperature LCV trips.

    `day_of_week` is normalized to uppercase 3-letter codes: SUN / MON /
    TUE / WED / THU / FRI / SAT (matches Location.delivery_days).
    """
    day_of_week: str
    slots: list[DailyResourceSlot] = Field(default_factory=list)
    # Per-temperature daily caps. The solver uses these as a hard upper
    # bound on the number of routes per (day, temp_group) before raising a
    # DAILY_CAPACITY_EXCEEDED warning. Derived from the slot rollup at
    # parse time so editing one slot recomputes the cap.
    max_doubles_fresh:   int = 0
    max_singles_fresh:   int = 0
    max_doubles_frozen:  int = 0
    max_singles_frozen:  int = 0
    max_doubles_grocery: int = 0
    max_singles_grocery: int = 0
    # Stores explicitly listed under the "Grocery/Frozen Combo Stores"
    # sub-block on this day's sheet. Only these stores are eligible for
    # cross-temperature combos (e.g. Frozen + Grocery on the same trailer).
    combo_eligible_stores: list[str] = Field(default_factory=list)


class ConstraintBundle(BaseModel):
    trailer_types: list[TrailerConfig]
    cube_degradation: list[CubeDegradation]
    road_restrictions: list[RoadRestriction]
    cost_proxies: list[CostProxy]
    temp_compat_groups: list[TempCompatGroup] = Field(default_factory=list)
    commodity_mixing_policy: Literal["open", "bulkhead"] = "open"
    cost_model: Literal["legacy", "per_minute"] = "legacy"
    cost_center: str = "slc"
    # Plan setup switch for the working assumptions in the Questions tab: on plans
    # with the less cautious readings Acme has not yet confirmed (each flagged in
    # the plan); off plans with the confirmed rules only. See src/assumptions.py.
    working_assumptions: bool = True
    # Per-store trailer length restrictions from the 2026-06-05 customer
    # workbook. Empty when the customer hasn't uploaded that file.
    store_restrictions: list[StoreTrailerRestriction] = Field(default_factory=list)
    # Fleet-wide singles allow-list + LCV combo allow-list from the
    # top rows of the same workbook (these are global, not per-store):
    available_trailer_sizes_ft: list[int] = Field(default_factory=list)
    allowed_lcv_combos: list[str] = Field(default_factory=list)
    # Per-day staffing & resource profiles from the "Driver Schedule"
    # workbook. Empty when no schedule has been uploaded.
    daily_profiles: list[DailyResourceProfile] = Field(default_factory=list)
    # Versioned legal/regulatory planning baseline. Customer workbook payload,
    # equipment, and site restrictions remain separate operational overlays.
    jurisdiction_rules: JurisdictionRuleCatalog | None = None
    direct_doubles_enabled: bool = False
    direct_doubles_drivers: dict[str, Annotated[int, Field(ge=0, strict=True)]] | None = None
    # Outside Carrier (OC) sleeper-cab doubles drivers by area:
    # capped at 48/28 (76') into Montana, whereas Acme day-cab doubles drivers can take 40/40 (80').
    direct_doubles_oc_drivers: dict[str, Annotated[int, Field(ge=0, strict=True)]] | None = None
    direct_doubles_groups: dict[str, list[str]] = Field(default_factory=dict)
    # Opt-in (off by default): areas the router lets share a set, one pool. Then
    # direct_doubles_groups, which planning reads, lists the pool's stores under each pooled area, and
    # direct_doubles_policy_groups keeps the Store Groups policy's own lists so that clearing the pool restores them.
    direct_doubles_shared_areas: list[str] = Field(default_factory=list)
    direct_doubles_policy_groups: dict[str, list[str]] = Field(default_factory=dict)
    store_group_assignments: dict[str, Literal["Boise Valley", "Montana", "Direct SLC"]] = Field(default_factory=dict)
    store_groups_source: str | None = None
    store_groups_sha256: str | None = None
    store_groups_policy_version: str | None = None
    store_groups_source_date: str | None = None
    store_groups_provisional_relay_codes: list[str] = Field(default_factory=list)
    # Stores that may only ride relay loads.
    store_groups_relay_only_codes: list[str] = Field(default_factory=list)
    # Version of the provisional Butte corridor list applied to the Montana
    # relay stores; None when no store has a corridor.
    butte_corridors_version: str | None = None
    # Operating policy: Montana set configurations whose
    # 2-mile rule was lifted because the set breaks at staging points two
    # miles off the freeway. Such a set still drives the freeway between
    # stores (the Butte corridor rule), and the policy version applied.
    montana_staging_configs: list[str] = Field(default_factory=list)
    montana_sets_version: str | None = None
    # Operating policy: on-duty minutes a set of 40s adds each
    # time it breaks at a staging point (three breaks of 20 minutes), charged
    # once for the stores of one town delivered in a row, and the policy version
    # applied. 0 for a session made before the answer.
    montana_staging_break_minutes: float = Field(default=0.0, ge=0)
    montana_staging_towns: dict[str, str] = Field(default_factory=dict)
    montana_staging_version: str | None = None
    # Operating policy: Boise relay stores
    # delivered on the way with both trailers at once, by the driver named ("SLC"
    # before the exchange at Bliss, "Sundries" between Bliss and the yard), the
    # answer each store rests on, and the policy version.
    boise_en_route_stores: dict[str, str] = Field(default_factory=dict)
    boise_en_route_cites: dict[str, str] = Field(default_factory=dict)
    boise_en_route_version: str | None = None
    # Operating policy: store pairs routed apart or always
    # together (solver.store_pairs), and the policy version applied. Empty for a
    # session made before the answer.
    store_pair_rules: list[dict] = Field(default_factory=list)
    store_pairs_version: str | None = None
    # Operating policy: the SLC cube chart applied over the
    # reference workbook's (solver.cube_chart), and the version and source.
    cube_chart_version: str | None = None
    cube_chart_source: str | None = None
    # Operating policy: the three-axle 53' struck from the record
    # and the 53' rated 42,000 lb (solver.trailer_ratings), and the version and
    # source. None for a session made before the answer.
    trailer_ratings_version: str | None = None
    trailer_ratings_source: str | None = None
    # Operating policy: Montana stores that take a set of 40s when
    # the pup is dropped before the restricted road (solver.pup_drop), and the
    # policy version applied. Empty for a session made before the answer.
    pup_drop_stores: list[str] = Field(default_factory=list)
    pup_drop_version: str | None = None
    # Operating policy: the Highline stores, run in three days
    # with a layover before the first Highline delivery and one after the last
    # (solver.highline), and the policy version applied.
    highline_stores: list[str] = Field(default_factory=list)
    highline_version: str | None = None
    # Operating policy: Highline drivers run sleeper trucks, so a
    # Highline layover carries meals and no hotel.
    highline_sleeper_trucks: bool = False
    # Operating policy: stores that always lay over, so a route
    # that serves one is a layover route (solver.store_layovers), and where the list
    # came from (the DC's standing list or one typed for the run). Empty for a
    # session made before the answer.
    layover_stores: list[str] = Field(default_factory=list)
    layover_stores_source: str | None = None
    direct_doubles_capacity_assumed: bool = False
    relay_drivers: dict[str, Annotated[int, Field(ge=0, strict=True)]] | None = None
    # DC profile (see src/dc_profiles.py). Sessions saved before profiles
    # existed deserialize as SLC.
    dc_profile: str = "slc"
    routing_session: str | None = None
    # Earliest/latest route departure, minutes after midnight of the dispatch
    # day. None keeps the SLC behavior (departure any time of day).
    dispatch_window_min: tuple[int, int] | None = None
    # Planned-ready dock slots for the session's wave, ascending minutes.
    dispatch_slots_min: list[int] = Field(default_factory=list)
    # Most routes that may be assigned a dry trailer; the rest run reefers.
    dry_trailer_limit: int | None = Field(default=None, ge=0)
    # Multi-temp trailers available for routes carrying Frozen with Fresh.
    multi_temp_trailer_limit: int | None = Field(default=None, ge=0)

    def cost(self, key: str, default: float = 0.0) -> float:
        for c in self.cost_proxies:
            if c.cost_type == key:
                return c.value
        return default

    def degradation_for(self, trailer_config: str) -> CubeDegradation | None:
        for d in self.cube_degradation:
            if d.trailer_config == trailer_config:
                return d
        return None

    def trailer(self, trailer_config: str) -> TrailerConfig | None:
        for t in self.trailer_types:
            if t.trailer_config == trailer_config:
                return t
        return None

    def profile_for(self, day_of_week: str) -> DailyResourceProfile | None:
        key = (day_of_week or "").strip().upper()[:3]
        for p in self.daily_profiles:
            if p.day_of_week == key:
                return p
        return None
