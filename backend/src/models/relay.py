"""Relay / multi-leg routing models (SLC Boise Valley + Montana lanes).

These describe the output of the **relay decomposition** (see
``solver/relay_solver.py``): a single-driver out-and-back route is broken into
a line-haul leg to a meet point, a trailer exchange, and one or more
HOS-bounded delivery legs run by a satellite-yard driver (plus an optional
third driver). The business rules come from
``agent/grounding/relays_and_satellite_yards.md`` (Fleet Operations, 2026-06-16/17).

This is an **additive** model: the core ``Route`` / ``OptimizationResult`` is
untouched. The relay plan is produced on demand from an already-solved result
so nothing in the main solve path changes.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .route import CostBreakdown, RouteStop


NodeRole = Literal["DC", "MEET", "YARD", "STORE", "HANDOFF"]
LegRole = Literal["LINEHAUL", "DELIVERY", "RELAY_DELIVERY"]


class RelayNode(BaseModel):
    """A point on a relay leg: the DC, a meet point, a satellite yard, a store,
    or a driver-handoff point (a store where one driver takes over from
    another)."""
    code: str
    name: str
    role: NodeRole
    latitude: float
    longitude: float


class RelayDeliveryTour(BaseModel):
    trailer_index: int = Field(ge=1)
    trailer_config: str
    stops: list[RouteStop] = Field(default_factory=list)
    start_minutes_from_start: float = Field(ge=0)
    end_minutes_from_start: float = Field(ge=0)
    miles: float = Field(ge=0)
    drive_minutes: float = Field(ge=0)
    # Stops of this trailer delivered on the way, once with both trailers
    #, not on this tour: they stay in ``stops``
    # for the trailer's load but add no driving to the tour.
    en_route_codes: list[str] = Field(default_factory=list)


class RelayLeg(BaseModel):
    """One driver's portion of a relay.

    * ``LINEHAUL`` — the SLC-originating driver runs DC -> meet point and
      returns to the DC with a backhaul / dunnage (billed loaded CPM).
    * ``DELIVERY`` — the satellite-yard driver deadheads yard -> meet point,
      exchanges trailers, and delivers the stores, returning to the yard.
    * ``RELAY_DELIVERY`` — an onward driver (3rd+) who takes the trailer from a
      handoff store and delivers the remaining stores.
    """
    index: int
    role: LegRole
    driver_label: str
    trailer_config: str
    origin: RelayNode
    destination: RelayNode
    via: list[RelayNode] = Field(default_factory=list)
    path: list[RelayNode] = Field(default_factory=list)
    delivery_tours: list[RelayDeliveryTour] = Field(default_factory=list)
    start_minutes_from_start: float = Field(default=0, ge=0)
    waiting_minutes: float = Field(default=0, ge=0)
    # Standard trailer exchange at Bliss or Idaho Falls, non-driving duty
    #. Zero for a leg that never meets.
    exchange_minutes: float = Field(default=0, ge=0)
    # Legacy Router route number for this driver's leg: the SLC leg keeps the base number, the Boise relay-and-deliver
    # driver and the Butte exchange shuttle add "R", the Butte delivery driver
    # adds "R1". None when the run has no route numbers.
    route_number: str | None = None
    # The ordered store deliveries on this leg (re-sequenced, leg-relative
    # arrival minutes). Empty for a pure line-haul leg.
    stops: list[RouteStop] = Field(default_factory=list)
    miles: float
    minutes: float
    drive_hours: float
    # True when this single driver's leg fits inside the solo HOS cap (the
    # whole point of a relay: each leg is individually drivable where the
    # one-driver route was not).
    within_hos: bool
    equipment_legal: bool = True
    est_cost_usd: float
    drive_minutes: float | None = Field(default=None, ge=0)
    cost_breakdown: CostBreakdown | None = None
    notes: str | None = None


class RelayPlan(BaseModel):
    """A full relay for one source route: line-haul + 1..N delivery legs."""
    source_route_id: str
    topology_version: str | None = None
    lane_name: str
    temperature_group: str
    trailer_config: str
    meet_point: RelayNode
    satellite_yard: RelayNode
    legs: list[RelayLeg]
    n_drivers: int

    # Relay totals vs the original single-driver route, so the dispatcher can
    # see the trade (more drivers / yard pay, but each leg is HOS-legal and the
    # load reaches retail inside the window).
    total_miles: float
    total_cost_usd: float
    original_miles: float
    original_cost_usd: float
    original_drive_hours: float
    # Worst single-leg HOS in the relay (should be <= the solo cap when the
    # relay is viable).
    max_leg_drive_hours: float
    fits_hos: bool
    fits_equipment: bool = True
    fits_windows: bool = True
    on_duty_cap_hours: float = 14.0
    notes: list[str] = Field(default_factory=list)


class RelayResult(BaseModel):
    """Envelope returned by the relay endpoint / MCP tool."""
    plans: list[RelayPlan] = Field(default_factory=list)
    # Routes we looked at and which ones became relays.
    considered_route_ids: list[str] = Field(default_factory=list)
    eligible_route_ids: list[str] = Field(default_factory=list)
    solo_cap_hours: float
    distance_source: str = "haversine"
    # Modeling assumptions we made with the info we have today (so they're
    # visible in every response, not buried in code).
    assumptions: list[str] = Field(default_factory=list)
    # What we still need from the customer to make this production-faithful.
    open_questions: list[str] = Field(default_factory=list)
