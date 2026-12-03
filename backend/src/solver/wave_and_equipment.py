"""Wave-slot assignment, dock dispatch slotting, trailer body assignment, and origin depot selection."""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from ..models import ConstraintBundle, Location, Order, Route

MULTI_TEMP_GROUPS = frozenset({"FREEZER_0F", "COOLER_34_38F"})
OVERFLOW_DISPATCH_GAP_MIN = 15

_TEMP_TO_SCHEDULE_BLOCK = {
    "AMBIENT": "GROCERY",
    "COOLER_34_38F": "FRESH",
    "FREEZER_0F": "FROZEN",
    "COMBO_COOLER_AMBIENT": "FRESH",
    "COMBO_FREEZER_AMBIENT": "FROZEN",
    "COMBO_COOLER_FREEZER": "FROZEN",
    "COMBO_AMBIENT_COOLER_FREEZER": "FROZEN",
}

_DAY_NAME_TO_CODE = {
    0: "MON",
    1: "TUE",
    2: "WED",
    3: "THU",
    4: "FRI",
    5: "SAT",
    6: "SUN",
}


def _clock(minutes: float) -> str:
    """HH:MM for minutes after dispatch-day midnight; next day gets a +1."""
    total = int(round(minutes))
    days, remainder = divmod(total, 24 * 60)
    text = f"{remainder // 60:02d}:{remainder % 60:02d}"
    return f"{text} (+{days})" if days else text


def _trailer_kind(trailer_config: str) -> str:
    """Doubles/combo when the config name contains '+', else singles."""
    return "doubles" if "+" in (trailer_config or "") else "singles"


def _pick_run_day(orders: list[Order]) -> str | None:
    """Choose the day-of-week code (MON/TUE/...) most representative of the routing run."""
    if not orders:
        return None
    counts: Counter[str] = Counter()
    dates = [o.order_date for o in orders if o.order_date is not None]
    if not dates:
        dates = [
            o.required_delivery_date
            for o in orders
            if o.required_delivery_date is not None
        ]
    for day in dates:
        counts[_DAY_NAME_TO_CODE[day.weekday()]] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def _assign_wave_slots(
    routes: list[Route],
    bundle: ConstraintBundle,
    orders: list[Order],
) -> int:
    """Stamp each route with planned_departure + wave_label + wave_slot from DailyResourceProfile."""
    if not routes or not bundle.daily_profiles:
        return 0

    day_code = _pick_run_day(orders)
    if not day_code:
        return 0
    profile = bundle.profile_for(day_code)
    if profile is None or not profile.slots:
        return 0

    queues: dict[tuple[str, str], list[str]] = {}
    generic_queues: dict[str, list[str]] = {}
    for s in profile.slots:
        t = (s.departure_time or "").strip()
        if not t or ":" not in t:
            continue
        block = (s.temp_group or "").upper()
        if block not in {"FRESH", "FROZEN", "GROCERY"}:
            continue
        for _ in range(max(0, int(s.doubles or 0))):
            queues.setdefault((block, "doubles"), []).append(t)
        for _ in range(max(0, int(s.singles or 0))):
            queues.setdefault((block, "singles"), []).append(t)
        for _ in range(s.generic_units):
            generic_queues.setdefault(block, []).append(t)

    for k in queues:
        queues[k].sort()
    for block in generic_queues:
        generic_queues[block].sort()

    ordered = sorted(
        routes,
        key=lambda r: (
            _TEMP_TO_SCHEDULE_BLOCK.get(r.temperature_group, "ZZZ"),
            _trailer_kind(r.trailer_config),
            r.route_id,
        ),
    )

    slot_ordinal: dict[tuple[str, str, str], int] = {}
    assigned = 0

    for r in ordered:
        block = _TEMP_TO_SCHEDULE_BLOCK.get(r.temperature_group)
        if block is None:
            continue
        kind = _trailer_kind(r.trailer_config)
        q = queues.get((block, kind))
        if not q:
            q = generic_queues.get(block)
            if not q:
                continue
        time_str = q.pop(0)
        ord_key = (block, kind, time_str)
        n = slot_ordinal.get(ord_key, 0)
        slot_ordinal[ord_key] = n + 1
        r.planned_departure = time_str
        r.wave_label = time_str
        r.wave_slot = n
        assigned += 1
    return assigned


def is_low_mile_metro_route(route: Route, policy, home_state: str = "CO") -> bool:
    """True when ``route`` stays in ``home_state`` within ``policy.metro_max_miles`` round-trip."""
    miles = float(getattr(route, "total_miles", 0.0) or 0.0)
    if miles > getattr(policy, "metro_max_miles", 150.0) + 1e-6:
        return False
    states = list(getattr(route, "states_traversed", None) or [])
    return all(st == home_state for st in states)


def _assign_dispatch_slots(routes: list[Route], bundle: ConstraintBundle) -> dict[str, int]:
    """Give routes the DC's planned-ready dock slots, long routes first by 01:00 and metro routes by 05:00."""
    from ..dc_profiles import profile_for_bundle

    counts = {
        "available": 0,
        "assigned": 0,
        "paced": 0,
        "kept_earliest": 0,
        "unslotted": 0,
    }
    if getattr(bundle, "dispatch_window_min", None) is None:
        return counts
    profile = profile_for_bundle(bundle)
    policy = profile.departure_policy
    dm_config = profile.express_rule.trailer_config if profile.express_rule is not None else None
    home_state = profile.route_weight_rule.home_state if profile.route_weight_rule is not None else "CO"
    slots = sorted(bundle.dispatch_slots_min or [])
    counts["available"] = len(slots)
    next_paced = float(slots[-1] + OVERFLOW_DISPATCH_GAP_MIN) if slots else None
    ordered = sorted(
        (
            route for route in routes
            if getattr(route, "departure_minutes", None) is not None
            and (dm_config is None or getattr(route, "trailer_config", None) != dm_config)
        ),
        key=lambda route: (
            1 if (policy is not None and is_low_mile_metro_route(route, policy, home_state)) else 0,
            -route.total_minutes,
            route.route_id,
        ),
    )
    for route in ordered:
        paced = not slots
        if paced and next_paced is None:
            counts["unslotted"] += 1
            continue
        slot = next_paced if paced else float(slots.pop(0))
        if policy is not None:
            cap = (
                float(policy.outer_latest_minutes)
                if is_low_mile_metro_route(route, policy, home_state)
                else float(policy.usual_latest_minutes)
            )
            if slot > cap:
                slot = cap
        shift = slot - float(route.departure_minutes)
        late = any(
            stop.window_close_minutes is not None
            and stop.arrival_minutes_from_start + shift > stop.window_close_minutes
            for stop in route.stops
        )
        if shift < 0 or late:
            counts["kept_earliest"] += 1
            continue
        for stop in route.stops:
            stop.arrival_minutes_from_start += shift
            stop.departure_minutes_from_start += shift
            if stop.window_close_minutes is not None:
                stop.window_margin_minutes = (
                    stop.window_close_minutes - stop.arrival_minutes_from_start
                )
        route.departure_minutes = slot
        route.planned_departure = _clock(slot)
        if paced:
            counts["paced"] += 1
            next_paced += OVERFLOW_DISPATCH_GAP_MIN
        else:
            counts["assigned"] += 1
    return counts


def _route_temperatures(route: Route) -> set[str]:
    return {line.temperature_group for stop in route.stops for line in stop.orders}


def _dry_van_rank(route: Route) -> tuple[float, str]:
    """Heavier, longer routes first: weight times miles, then the route id."""
    return (-(route.total_weight_lbs * route.total_miles), route.route_id)


def _assign_trailer_bodies(routes: list[Route], bundle: ConstraintBundle) -> int:
    """Put the DC's limited dry vans on Grocery-only routes; the rest run reefers."""
    limit = getattr(bundle, "dry_trailer_limit", None)
    if limit is None:
        return 0
    ambient_only = sorted(
        (
            route
            for route in routes
            if route.stops
            and all(
                line.temperature_group == "AMBIENT"
                for stop in route.stops
                for line in stop.orders
            )
        ),
        key=_dry_van_rank,
    )
    dry_routes = {id(route) for route in ambient_only[:limit]}
    for route in routes:
        if MULTI_TEMP_GROUPS <= _route_temperatures(route):
            route.trailer_body = "multi_temp"
        else:
            route.trailer_body = "dry" if id(route) in dry_routes else "reefer"
    return len(dry_routes)


def refresh_trailer_body(route: Route) -> None:
    """Keep an edited route's body legal for the freight it now carries."""
    if route.trailer_body is None:
        return
    temperatures = _route_temperatures(route)
    if MULTI_TEMP_GROUPS <= temperatures:
        route.trailer_body = "multi_temp"
    elif route.trailer_body == "multi_temp" or (
        route.trailer_body == "dry" and temperatures - {"AMBIENT"}
    ):
        route.trailer_body = "reefer"


def select_primary_depot(
    locations: list[Location],
    orders: Iterable[Order] | None = None,
) -> Location | None:
    """Choose the origin DC for a run, excluding relay/swap/yard/fuel rows typed as DC."""
    dcs = [l for l in locations if l.location_type == "DC"]
    if not dcs:
        return None
    if len(dcs) == 1:
        return dcs[0]

    bad = {
        "relay",
        "swap",
        "yard",
        "travel center",
        "town pump",
        "flying j",
        "loves",
        "pilot",
        "fuel",
        "truck stop",
        "scale",
        "surplus",
        "pump",
        "rest area",
        "exit",
    }
    try:
        from .relay_solver import LANES

        for ln in LANES:
            bad.update(ln.meet_keywords)
            bad.update(ln.yard_keywords)
    except Exception:  # pragma: no cover - defensive only
        pass

    def _is_transfer(l: Location) -> bool:
        hay = f"{l.location_code} {l.location_name}".lower()
        return any(w in hay for w in bad)

    non_transfer = [l for l in dcs if not _is_transfer(l)]
    by_name = [l for l in non_transfer if "distribution" in l.location_name.lower()]
    by_code = [l for l in non_transfer if "-dc" in l.location_code.lower()]
    pool = by_name or by_code or non_transfer or dcs
    if len(pool) == 1:
        return pool[0]

    codes = {o.location_code for o in orders} if orders else None
    pts = [
        (l.latitude, l.longitude)
        for l in locations
        if l.location_type == "STORE" and (codes is None or l.location_code in codes)
    ]
    if not pts:
        pts = [(l.latitude, l.longitude) for l in locations if l.location_type == "STORE"]
    if pts:
        clat = sum(p[0] for p in pts) / len(pts)
        clon = sum(p[1] for p in pts) / len(pts)
        return min(
            pool,
            key=lambda d: (d.latitude - clat) ** 2 + (d.longitude - clon) ** 2,
        )
    return pool[0]
