"""Acme operating-cost model (Fleet Operations, 2026-06-16 figures).

This replaces the placeholder ``$4/mi + $30/stop + $150/dispatch`` proxy with
the real SLC economics Fleet Operations sent on 2026-06-16:

  * **Fully-loaded outbound cost-per-mile (CPM)**, by trailer kind::

        doubles  $3.73 / mi        singles  $3.63 / mi

    A doubles driver earns **+$0.10/mi over a single**, so a SET costs *more*
    per mile, not less. Consolidation still wins because one set makes **one**
    round trip and earns **one** yard pay where two singles make two.

  * **Backhaul (variable) CPM** — used ONLY to evaluate backhaul (BH)
    opportunity profitability ("is this BH worth taking?"), NOT to price a
    return leg. Per Fleet Operations (2026-06-17) an empty or relay return bills the
    fully-loaded CPM above; the variable rate is a BH-profitability tool, wired
    here for that future analysis::

        doubles  $2.33 / mi        singles  $2.23 / mi

  * **Short / local routes are paid hourly, not by the mile.** A route that
    stays within 120 mi one-way (≈240 mi round trip) bills **$31.50 /
    driver-hour** instead of CPM.

  * **Stop charge** — $23.50 every time a trailer is backed into a dock *away
    from* the originating DC. The initial hook at the originating DC is free,
    so a route is charged one stop charge per delivery (every stop in
    ``route.stops``).

  * **Yard pay** — a one-time $40 per route at the originating point (DC or
    satellite yard, e.g. Butte or Sundries). This is the per-dispatch fixed
    cost.

Two of the rates step up on **2027-01-31** (the last scheduled CBA bump)::

    hourly       $31.50 -> $32.25
    stop charge  $23.50 -> $24.00

:func:`effective_rates` selects the right set from the plan's dispatch date so
the bump applies automatically to any plan dated on/after the cutover. A new
CBA is negotiated for 2028 — add another tier to ``RATE_CUTOVER`` / the
``*_2027`` proxies when those land.

Every rate is overridable from the constraint workbook's ``cost_proxies`` rows
(so the customer can retune without a code change); the defaults below are
Fleet Operations' 2026-06-16 numbers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite

from ..models import ConstraintBundle, Route

# Last scheduled rate step-up under the current CBA. Plans dated on/after this
# use the stepped-up hourly + stop-charge rates.
RATE_CUTOVER = date(2027, 1, 31)

# Hourly-pricing thresholds. A route that stays within EITHER bound is paid by
# the driver-hour rather than by the mile (Fleet Operations: "routes that don't exceed
# 120 miles one-way or 240 miles round trip").
HOURLY_ONE_WAY_MILES = 120.0
HOURLY_ROUND_TRIP_MILES = 240.0

# --- Default rates (Fleet Operations, 2026-06-16). All overridable via cost_proxies.
DEFAULT_CPM_DOUBLES = 3.73
DEFAULT_CPM_SINGLES = 3.63
DEFAULT_CPM_VAR_DOUBLES = 2.33   # BH-opportunity profitability only (NOT return legs)
DEFAULT_CPM_VAR_SINGLES = 2.23
DEFAULT_HOURLY = 31.50
DEFAULT_HOURLY_2027 = 32.25
DEFAULT_STOP_CHARGE = 23.50
DEFAULT_STOP_CHARGE_2027 = 24.00
DEFAULT_YARD_PAY = 40.0
# Ancillary charge to break a set of doubles at the break yard and reconnect for
# delivery. Fleet Operations 2026-07-02: SLC charges $19 per hook/unhook AFTER the
# initial connection at the origin (the initial hook is covered by yard pay). A
# break-to-singles is modeled as two events: one unhook to split the set and one
# hook to re-power the pup for delivery, so 2 x $19 = $38 per consolidated set.
# Overridable via cost_proxies key "doubles_break_reconnect".
DEFAULT_DOUBLES_BREAK_RECONNECT = 38.0
# Per hook/unhook charge at SLC after the initial connection (Fleet Operations 2026-07-02).
# Kept alongside the total above so the per-route cost breakdown can show the
# "N hooks/unhooks x $19" math. Overridable via cost_proxies "hook_unhook_charge".
DEFAULT_HOOK_UNHOOK = 19.0

# Meal allowance (Fleet Operations 2026-07-02): "Each driver away from the terminal
# continuously for more than 14 working hours will be paid a meal allowance of
# $12 for each period of 8 consecutive hours away from the terminal." The
# wording is ambiguous about partial periods; we pay only COMPLETE 8-hour
# periods, so a 15h route earns one and a 17h route earns two. Overridable via
# cost_proxies "meal_allowance" / "meal_eligibility_hours" / "meal_period_hours".
DEFAULT_MEAL_ALLOWANCE = 12.0
DEFAULT_MEAL_ELIGIBILITY_HOURS = 14.0
DEFAULT_MEAL_PERIOD_HOURS = 8.0

# Extra fueling after the initial fuel covered by yard pay (Fleet Operations 2026-07-02,
# $10.50). Fleet Operations did not state what triggers a second fueling, so this is OFF
# by default rather than invented: set cost_proxies "extra_fuel_miles" to the
# miles a tank covers and the charge applies once per additional tank.
DEFAULT_EXTRA_FUEL = 10.50

# Layover estimate. A layover carries no driver pay,
# every layover earns the meal allowance, and a day cab also needs a hotel at
# about $200 a night. The rate buckets already cover layover expense in the plan
# total, so this estimate is never added to route or plan cost; route building
# uses it so a plan that forces a layover is not treated as equal to a same-day
# plan. Tractor type is not on the board, so every layover is assumed to be a
# day cab, except a Highline layover: Acme 2026-10-15 said those
# drivers run sleeper trucks, with no hotel and the meal allowance still paid.
# Overridable via cost_proxies "layover_hotel" / "layover_rest_hours";
# meals use "meal_allowance" / "meal_period_hours".
DEFAULT_LAYOVER_HOTEL = 200.0
# The DOT 10-hour off-duty rest before the drive home, counted as time away for
# the meal allowance.
DEFAULT_LAYOVER_REST_HOURS = 10.0


@dataclass(frozen=True)
class MinuteRateCard:
    name: str
    non_drive_per_minute: float
    drive_per_minute: float
    fixed_per_trip: float

    def __post_init__(self):
        if any(not isfinite(value) or value < 0 for value in (
            self.non_drive_per_minute, self.drive_per_minute, self.fixed_per_trip,
        )):
            raise ValueError("Cost rates must be finite non-negative numbers")


DC_MINUTE_RATE_CARDS = {
    # Acme 2026-09-24 (Q08): SLC uses its own rate card rather than the
    # Total Intermountain row.
    "slc": MinuteRateCard("SLC rate card", 1.84, 3.20, 477),
    "tolleson_americold": MinuteRateCard("Tolleson w/Americold", 1.89, 2.84, 179),
    "las_vegas_liquor": MinuteRateCard("Total Las Vegas Liquor", 1.54, 1.97, 111),
    "brea": MinuteRateCard("Total Brea", 2.12, 2.90, 200),
    "irvine": MinuteRateCard("Total Irvine", 2.03, 2.89, 272),
    "southern": MinuteRateCard("Total Southern", 2.08, 3.16, 260),
    "intermountain": MinuteRateCard("Total Intermountain", 2.88, 3.88, 477),
    "gresham": MinuteRateCard("Total Gresham", 2.48, 3.47, 238),
    # Fleet Operations 2026-09-23 Denver POC answer; supersedes the 2026-09-17 table
    # row ($2.12 / $2.89 / $199). The fixed charge is his per-truck-start cost.
    "denver": MinuteRateCard("Total Denver (customer 2026-09-23)", 2.27, 2.99, 199.29),
    "norcal": MinuteRateCard("Total Norcal", 1.61, 2.81, 240),
    "spokane": MinuteRateCard("Total Spokane", 3.55, 4.73, 230),
    "anchorage": MinuteRateCard("Total Anchorage", 1.65, 3.23, 199),
    "auburn": MinuteRateCard("Total Auburn", 4.01, 5.01, 156),
    "melrose": MinuteRateCard("Total Melrose", 1.98, 2.76, 258),
    "northeast_cwp": MinuteRateCard("Total Acme Market CWP", 1.81, 2.74, 319),
    "acme": MinuteRateCard("Total Acme", 2.34, 3.40, 460),
    "united_retail_15": MinuteRateCard("United Retail Division #15", 1.52, 2.70, 203),
}


@dataclass(frozen=True)
class LayoverCharge:
    """Planning estimate for the layover nights of one route. Never part of route cost."""

    hotel: float
    meals: float
    meal_periods: int
    meal_allowance: float
    hours_away: float
    rest_hours: float
    # Legacy pricing already pays meals on routes over 14 working hours.
    meals_in_route_cost: float = 0.0
    # Layover nights the hotel and rest cover (the Highline pattern has two).
    layovers: int = 1
    # A sleeper truck: the driver sleeps in the cab, so there is no hotel night
    #; the meal allowance still applies.
    sleeper: bool = False

    @property
    def total(self) -> float:
        return round(self.hotel + self.meals, 2)

    def describe(self) -> str:
        parts = []
        if self.hotel:
            parts.append(
                f"${self.hotel:,.0f} hotel" if self.layovers == 1
                else f"{self.layovers} x ${self.hotel / self.layovers:,.0f} hotel"
            )
        if self.meals:
            meal_text = f"{self.meal_periods} x ${self.meal_allowance:,.0f} meals"
            if self.meals_in_route_cost:
                meal_text += f" less ${self.meals_in_route_cost:,.0f} already in the route cost"
            parts.append(meal_text)
        if not parts and not self.sleeper:
            return "$0 (no hotel or meal charge configured)"
        charges = " + ".join(parts)
        if self.sleeper:
            charges = f"{charges}; no hotel, a sleeper truck" if charges else "no hotel, a sleeper truck"
        rest = (
            f"the {self.rest_hours:g} h rest" if self.layovers == 1
            else f"the {self.layovers} x {self.rest_hours:g} h rests"
        )
        return (
            f"${self.total:,.0f} ({charges}; about {self.hours_away:.0f} h "
            f"away including {rest})"
        )


@dataclass(frozen=True)
class Rates:
    """The resolved rate card for one plan date."""

    cpm_doubles: float
    cpm_singles: float
    cpm_var_doubles: float
    cpm_var_singles: float
    hourly: float
    stop_charge: float
    yard_pay: float
    # Ancillary $ to break a doubles set at the yard and reconnect for delivery.
    doubles_break_reconnect: float = DEFAULT_DOUBLES_BREAK_RECONNECT
    # Per hook/unhook $ after the initial connection (for the cost-breakdown math).
    hook_unhook_charge: float = DEFAULT_HOOK_UNHOOK
    # Meal allowance per complete period away, once the route clears eligibility.
    meal_allowance: float = DEFAULT_MEAL_ALLOWANCE
    meal_eligibility_hours: float = DEFAULT_MEAL_ELIGIBILITY_HOURS
    meal_period_hours: float = DEFAULT_MEAL_PERIOD_HOURS
    # Extra fueling; inert until extra_fuel_miles is configured.
    extra_fuel_charge: float = DEFAULT_EXTRA_FUEL
    extra_fuel_miles: float | None = None
    minute_card: MinuteRateCard | None = None
    # Layover estimate inputs. The allowance is kept
    # separately because per-minute pricing zeroes ``meal_allowance`` above.
    layover_hotel: float = DEFAULT_LAYOVER_HOTEL
    layover_rest_hours: float = DEFAULT_LAYOVER_REST_HOURS
    layover_meal_allowance: float = DEFAULT_MEAL_ALLOWANCE

    def meal_periods(self, total_minutes: float) -> int:
        """Complete 8-hour periods a driver is owed a meal allowance for."""
        hours = total_minutes / 60.0
        if hours <= self.meal_eligibility_hours or self.meal_period_hours <= 0:
            return 0
        return int(hours // self.meal_period_hours)

    def layover_charge(
        self, total_minutes: float, layovers: int = 1, *, sleeper: bool = False,
    ) -> LayoverCharge:
        """Hotel plus meals for ``layovers`` layover nights (one by default).

        Every layover earns the meal allowance, so the 14-hour eligibility
        threshold does not apply; time away is the route's working time plus
        the rest of each layover. A ``sleeper`` truck needs no hotel night.
        """
        nights = max(1, layovers)
        rest_hours = max(0.0, self.layover_rest_hours)
        hours_away = max(0.0, total_minutes) / 60.0 + rest_hours * nights
        periods = (
            int(hours_away // self.meal_period_hours)
            if self.meal_period_hours > 0 else 0
        )
        in_route_cost = self.meal_periods(total_minutes) * self.meal_allowance
        meals = max(0.0, periods * self.layover_meal_allowance - in_route_cost)
        return LayoverCharge(
            hotel=0.0 if sleeper else max(0.0, self.layover_hotel) * nights,
            meals=round(meals, 2),
            meal_periods=periods,
            meal_allowance=self.layover_meal_allowance,
            hours_away=hours_away,
            rest_hours=rest_hours,
            meals_in_route_cost=round(in_route_cost, 2),
            layovers=nights,
            sleeper=sleeper,
        )

    def extra_fuelings(self, total_miles: float) -> int:
        """Fuel stops beyond the initial one covered by yard pay."""
        if not self.extra_fuel_miles or self.extra_fuel_miles <= 0:
            return 0
        return max(0, int(total_miles // self.extra_fuel_miles))

    def cpm(self, is_combo: bool, *, backhaul: bool = False) -> float:
        """Cost-per-mile for the given trailer kind.

        ``backhaul=True`` returns the out-of-route variable rate (relay /
        return legs); otherwise the fully-loaded outbound rate.
        """
        if backhaul:
            return self.cpm_var_doubles if is_combo else self.cpm_var_singles
        return self.cpm_doubles if is_combo else self.cpm_singles


def effective_rates(bundle: ConstraintBundle, plan_date: date | None = None) -> Rates:
    """Resolve the rate set effective on ``plan_date`` (defaults to today).

    Each rate is read from the workbook ``cost_proxies`` (falling back to
    Fleet Operations' 2026-06-16 defaults); the two time-phased rates step up on
    :data:`RATE_CUTOVER`.
    """
    pd = plan_date or date.today()
    stepped = pd >= RATE_CUTOVER
    hourly = (
        bundle.cost("hourly_rate_2027", DEFAULT_HOURLY_2027) if stepped
        else bundle.cost("hourly_rate", DEFAULT_HOURLY)
    )
    stop_charge = (
        bundle.cost("stop_charge_2027", DEFAULT_STOP_CHARGE_2027) if stepped
        else bundle.cost("stop_charge", DEFAULT_STOP_CHARGE)
    )
    minute_card = None
    if getattr(bundle, "cost_model", "legacy") == "per_minute":
        center = getattr(bundle, "cost_center", "slc")
        if center not in DC_MINUTE_RATE_CARDS:
            raise ValueError(f"Unknown per-minute cost center: {center}")
        source = DC_MINUTE_RATE_CARDS[center]
        minute_card = MinuteRateCard(
            source.name,
            bundle.cost("non_drive_per_minute", source.non_drive_per_minute),
            bundle.cost("drive_per_minute", source.drive_per_minute),
            bundle.cost("fixed_per_trip", source.fixed_per_trip),
        )
    return Rates(
        cpm_doubles=bundle.cost("cpm_doubles", DEFAULT_CPM_DOUBLES),
        cpm_singles=bundle.cost("cpm_singles", DEFAULT_CPM_SINGLES),
        cpm_var_doubles=bundle.cost("cpm_var_doubles", DEFAULT_CPM_VAR_DOUBLES),
        cpm_var_singles=bundle.cost("cpm_var_singles", DEFAULT_CPM_VAR_SINGLES),
        hourly=hourly,
        stop_charge=0.0 if minute_card else stop_charge,
        yard_pay=minute_card.fixed_per_trip if minute_card else bundle.cost("yard_pay", DEFAULT_YARD_PAY),
        doubles_break_reconnect=0.0 if minute_card else bundle.cost(
            "doubles_break_reconnect", DEFAULT_DOUBLES_BREAK_RECONNECT
        ),
        hook_unhook_charge=bundle.cost("hook_unhook_charge", DEFAULT_HOOK_UNHOOK),
        meal_allowance=0.0 if minute_card else bundle.cost("meal_allowance", DEFAULT_MEAL_ALLOWANCE),
        meal_eligibility_hours=bundle.cost(
            "meal_eligibility_hours", DEFAULT_MEAL_ELIGIBILITY_HOURS
        ),
        meal_period_hours=bundle.cost("meal_period_hours", DEFAULT_MEAL_PERIOD_HOURS),
        extra_fuel_charge=0.0 if minute_card else bundle.cost("extra_fuel_charge", DEFAULT_EXTRA_FUEL),
        extra_fuel_miles=bundle.cost("extra_fuel_miles", 0.0) or None,
        minute_card=minute_card,
        layover_hotel=bundle.cost("layover_hotel", DEFAULT_LAYOVER_HOTEL),
        layover_rest_hours=bundle.cost("layover_rest_hours", DEFAULT_LAYOVER_REST_HOURS),
        layover_meal_allowance=bundle.cost("meal_allowance", DEFAULT_MEAL_ALLOWANCE),
    )


def route_drive_minutes(route: Route) -> float:
    known = getattr(route, "drive_minutes", None)
    if known is not None:
        return known
    service = sum(
        max(0.0, stop.departure_minutes_from_start - stop.arrival_minutes_from_start)
        for stop in route.stops
    )
    return max(0.0, route.total_minutes - service)


def is_short_haul(total_miles: float, farthest_one_way: float | None = None) -> bool:
    """True when a route is paid hourly rather than by the mile.

    The round-trip total is the primary measure (it is what a depot
    out-and-back naturally produces); the one-way bound is also honored when
    the farthest-stop distance is supplied.
    """
    if total_miles <= HOURLY_ROUND_TRIP_MILES:
        return True
    if farthest_one_way is not None and farthest_one_way <= HOURLY_ONE_WAY_MILES:
        return True
    return False


def route_cost(
    *,
    total_miles: float,
    total_minutes: float,
    n_stops: int,
    is_combo: bool,
    rates: Rates,
    farthest_one_way: float | None = None,
    drive_minutes: float | None = None,
) -> float:
    """Operating cost for one route under Fleet Operations' 2026-06-16 model::

        line-haul = hourly × driver-hours        (short / local routes)
                  = CPM(kind) × loaded miles      (long-haul routes)
        + stop charge × deliveries away from the DC   (initial DC hook is free)
        + one-time yard pay at the originating point

    ``total_miles`` is treated as loaded outbound miles for now; the variable
    backhaul CPM is reserved for the relay / return legs added in the relay
    phase.
    """
    if rates.minute_card is not None:
        _, total = _minute_cost_breakdown(total_minutes, drive_minutes, rates.minute_card)
        return total
    if is_short_haul(total_miles, farthest_one_way):
        line_haul = rates.hourly * (total_minutes / 60.0)
    else:
        line_haul = rates.cpm(is_combo) * total_miles
    meals = rates.meal_periods(total_minutes) * rates.meal_allowance
    fuel = rates.extra_fuelings(total_miles) * rates.extra_fuel_charge
    return (
        line_haul
        + rates.stop_charge * max(0, n_stops)
        + rates.yard_pay
        + meals
        + fuel
    )


def route_cost_breakdown(
    *,
    total_miles: float,
    total_minutes: float,
    n_stops: int,
    is_combo: bool,
    rates: Rates,
    farthest_one_way: float | None = None,
    drive_minutes: float | None = None,
) -> tuple[list[dict], float]:
    """Itemized version of :func:`route_cost` for the per-route "cost math" view.

    Returns ``(lines, total)`` where each line is
    ``{"label", "detail", "amount"}`` and the amounts + total match
    ``route_cost`` for the same inputs. Does NOT include the doubles
    break/reconnect charge; the consolidation pass appends that line itself."""
    if rates.minute_card is not None:
        return _minute_cost_breakdown(total_minutes, drive_minutes, rates.minute_card)
    lines: list[dict] = []
    if is_short_haul(total_miles, farthest_one_way):
        hours = total_minutes / 60.0
        line_haul = rates.hourly * hours
        lines.append({
            "label": "Driver hours",
            "detail": f"{hours:.1f} h x ${rates.hourly:.2f}/h (short-haul, paid hourly)",
            "amount": round(line_haul, 2),
        })
    else:
        cpm = rates.cpm(is_combo)
        line_haul = cpm * total_miles
        lines.append({
            "label": "Line-haul",
            "detail": f"{total_miles:.0f} mi x ${cpm:.2f}/mi ({'doubles' if is_combo else 'single'})",
            "amount": round(line_haul, 2),
        })
    stop_total = rates.stop_charge * max(0, n_stops)
    lines.append({
        "label": "Deliveries",
        "detail": f"{n_stops} x ${rates.stop_charge:.2f} (hook at the DC is free)",
        "amount": round(stop_total, 2),
    })
    lines.append({
        "label": "Yard pay",
        "detail": "one-time at the originating DC",
        "amount": round(rates.yard_pay, 2),
    })
    total = line_haul + stop_total + rates.yard_pay
    meal_periods = rates.meal_periods(total_minutes)
    if meal_periods:
        meals = meal_periods * rates.meal_allowance
        lines.append({
            "label": "Meal allowance",
            "detail": (
                f"{meal_periods} x ${rates.meal_allowance:.2f} "
                f"({total_minutes / 60.0:.1f} h away, over the "
                f"{rates.meal_eligibility_hours:.0f} h threshold)"
            ),
            "amount": round(meals, 2),
        })
        total += meals
    fuelings = rates.extra_fuelings(total_miles)
    if fuelings:
        fuel = fuelings * rates.extra_fuel_charge
        lines.append({
            "label": "Extra fueling",
            "detail": (
                f"{fuelings} x ${rates.extra_fuel_charge:.2f} "
                "(initial fueling is covered by yard pay)"
            ),
            "amount": round(fuel, 2),
        })
        total += fuel
    return lines, round(total, 2)


def _minute_cost_breakdown(
    total_minutes: float, drive_minutes: float | None, card: MinuteRateCard,
) -> tuple[list[dict], float]:
    if drive_minutes is None:
        raise ValueError("Per-minute pricing requires measured or explicitly modeled drive minutes")
    if not isfinite(drive_minutes) or not isfinite(total_minutes):
        raise ValueError("Drive and working minutes must be finite")
    if drive_minutes < 0 or total_minutes < 0 or drive_minutes > total_minutes + 0.1:
        raise ValueError("Drive minutes must be between zero and total working minutes")
    non_drive_minutes = max(0.0, total_minutes - drive_minutes)
    lines = [
        {"label": "Driving", "detail": f"{drive_minutes:.4f} min x ${card.drive_per_minute:g}/min (time shown rounded)", "amount": round(drive_minutes * card.drive_per_minute, 2)},
        {"label": "Non-driving", "detail": f"{non_drive_minutes:.2f} min x ${card.non_drive_per_minute:g}/min", "amount": round(non_drive_minutes * card.non_drive_per_minute, 2)},
        {"label": "Overhead + fixed", "detail": f"1 trip x ${card.fixed_per_trip:.2f}", "amount": round(card.fixed_per_trip, 2)},
    ]
    return lines, round(sum(line["amount"] for line in lines), 2)


def describe(rates: Rates) -> str:
    """One-line summary of the active cost model for the considerations strip."""
    if rates.minute_card is not None:
        card = rates.minute_card
        return (
            f"Cost objective: customer per-minute card {card.name}: "
            f"driving ${card.drive_per_minute:.2f}/min + non-driving "
            f"${card.non_drive_per_minute:.2f}/min + ${card.fixed_per_trip:.2f}/trip. "
            "Rates apply to disjoint minute categories, not cumulatively, and the "
            "fixed charge applies once per route; a relay carries one fixed charge "
            "for its whole round trip. "
            "Legacy mileage, stop, yard-pay, meal, fueling, and hook charges are "
            "not added. Loading/detention minutes are not inferred from a rate card."
        )
    return (
        f"Cost objective: lowest total operating $$ — long hauls bill CPM "
        f"(${rates.cpm_doubles:.2f}/mi doubles, ${rates.cpm_singles:.2f}/mi "
        f"singles; doubles are +$0.10/mi but one set replaces two singles), "
        f"short/local routes bill ${rates.hourly:.2f}/driver-hour, plus "
        f"${rates.stop_charge:.2f}/delivery (free hook at the originating DC) "
        f"and a one-time ${rates.yard_pay:.0f} yard pay per route. Consolidating "
        f"two long-haul singles onto a set adds a "
        f"${rates.doubles_break_reconnect:.0f} break/reconnect charge at the yard. "
        f"A driver away more than {rates.meal_eligibility_hours:.0f} h earns "
        f"${rates.meal_allowance:.0f} per complete {rates.meal_period_hours:.0f} h "
        "period. Delay pay is not modeled because detention is not predictable "
        "from the order board."
    )
