"""Frozen is the last stop of its trailer.

Acme SLC, 2026-11-11, on a trailer that carries Frozen with Grocery or Fresh: "Frozen must be the last stop
followed by a bulk head and then the store with the frozen's grocery. All other grocery would be loaded after those
two. All groc is delivered. At final stop, groc is pulled off, bulkhead removed and frozen pulled off." So the nose
holds the Frozen of one store, the store the trailer visits last, and nothing can be unloaded after it.

in fleet operating policy, asked what the pilot should do when a plan puts another stop after the Frozen store, or two stores on
one trailer both have Frozen: "Reorder so the Frozen store is last; load a second Frozen store's freight on another
trailer or route. Or if it is a set of double, the second frozen store could be the nose of the pup."

This module reads a route that way. Each trailer is judged by itself: a single trailer by the route's stop order, and
a set by the stops on its lead and on its pup (solver.trailer_loading), each with its own last stop. A set whose loads
are not planned yet is read in the route's order, as one trailer. A trailer whose freight is all Frozen has no bulkhead
and is not judged. api.frozen_last_repair reorders a route to meet the rule; the validator reports what is left.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from ..models import Exception_, Route
from .constraint_encoder import trailer_lengths_ft

FROZEN = "FREEZER_0F"
NOT_LAST = "FROZEN_NOT_LAST"
SECOND_STORE = "FROZEN_SECOND_STORE"
FINDING_CODES = frozenset({NOT_LAST, SECOND_STORE})
_NAMES = {"AMBIENT": "Grocery", "COOLER_34_38F": "Fresh"}
_SINGLE = "the trailer"
_PIECE = 1e-9


@dataclass(frozen=True)
class Trailer:
    """One trailer's deliveries, in the order it unloads them."""

    name: str  # "the trailer", "the set" (loads not planned), "the lead" or "the pup"
    stops: tuple[str, ...]  # the stores that take freight from it
    frozen: tuple[str, ...]  # the stores that take Frozen from it
    others: tuple[str, ...]  # what rides with the Frozen, as Grocery or Fresh

    @property
    def shares(self) -> bool:
        """Frozen rides with other freight, so it sits behind a bulkhead."""
        return bool(self.frozen and self.others)

    @property
    def problem(self) -> str | None:
        """NOT_LAST, SECOND_STORE, or None when the trailer meets the rule or has no bulkhead."""
        if not self.shares:
            return None
        if len(self.frozen) > 1:
            return SECOND_STORE
        return None if self.frozen[0] == self.stops[-1] else NOT_LAST


def _trailer(name: str, visits: Iterable[tuple[str, Iterable[str]]]) -> Trailer:
    """A trailer from (store, temperature groups it takes there) in unloading order."""
    stops: list[str] = []
    frozen: list[str] = []
    others: set[str] = set()
    for code, groups in visits:
        groups = set(groups)
        if not groups:
            continue
        stops.append(code)
        if FROZEN in groups:
            frozen.append(code)
        others |= groups - {FROZEN}
    return Trailer(name, tuple(stops), tuple(frozen), tuple(sorted(_NAMES.get(group, group) for group in others)))


def is_set(route: Route) -> bool:
    _, combo, lengths = trailer_lengths_ft(route.trailer_config)
    return combo and len(lengths) == 2


def frozen_stop_indexes(stops: Sequence) -> list[int]:
    """Positions of the stops that take Frozen."""
    return [index for index, stop in enumerate(stops) if any(line.temperature_group == FROZEN for line in stop.orders)]


def has_other_freight(stops: Sequence) -> bool:
    return any(line.temperature_group != FROZEN for stop in stops for line in stop.orders)


def route_trailer(route: Route) -> Trailer:
    """The whole route as one trailer, in the route's stop order."""
    return _trailer(
        "the set" if is_set(route) else _SINGLE,
        ((stop.location_code, {line.temperature_group for line in stop.orders}) for stop in route.stops),
    )


def _load_trailers(route: Route) -> list[Trailer] | None:
    """The lead and the pup as the route's planned loads carry them; None when the loads are missing or stale."""
    loads = {load.position: load for load in route.trailer_loads}
    if len(route.trailer_loads) != 2 or set(loads) != {"lead", "pup"}:
        return None
    index = {stop.location_code: position for position, stop in enumerate(route.stops)}
    groups = {(stop.location_code, line.order_id): line.temperature_group for stop in route.stops for line in stop.orders}
    if {stop.location_code for load in loads.values() for stop in load.stops} != set(index):
        return None
    trailers = []
    for position in ("lead", "pup"):
        load = loads[position]
        visits = []
        for stop in load.stops:
            try:
                visits.append((stop.location_code, {groups[(stop.location_code, line.order_id)] for line in stop.lines}))
            except KeyError:
                return None
        if load.source == "planned":
            # A set delivered intact unloads each trailer in the route's order.
            visits.sort(key=lambda visit: index[visit[0]])
        trailers.append(_trailer(f"the {position}", visits))
    return trailers


def trailers_of(route: Route) -> list[Trailer]:
    """The trailers ``route`` carries as the rule reads them: lead and pup when the loads are planned, else the route."""
    return _load_trailers(route) or [route_trailer(route)]


def plan_trailers(plan) -> list[Trailer]:
    """The lead and the pup of a loading plan (``solver.trailer_loading.TrailerPlan``)."""
    return [
        _trailer(name, (
            (stop.location_code, {line.temperature_group for line, share in pieces if share > _PIECE})
            for stop, pieces in side
        ))
        for name, side in (("the lead", plan.lead), ("the pup", plan.pup))
    ]


def plan_misses(plan) -> int:
    """How many trailers of a loading plan break the rule; the loading plan prefers one that breaks none."""
    return sum(trailer.problem is not None for trailer in plan_trailers(plan))


def _list_text(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _on(trailer: Trailer) -> str:
    return "" if trailer.name == _SINGLE else f" on {trailer.name}"


_SET_HINT = (
    " On a set of doubles each trailer has its own last stop, so the Frozen can ride on the other trailer "
    "when no stop comes after its store there."
)


def _not_last_text(route: Route, trailers: list[Trailer]) -> str:
    kinds = _list_text(sorted({kind for trailer in trailers for kind in trailer.others}))
    where = [
        f"{trailer.frozen[0]} is stop {trailer.stops.index(trailer.frozen[0]) + 1} of {len(trailer.stops)}{_on(trailer)}"
        for trailer in trailers
    ]
    text = (
        f"{route.route_id} carries Frozen with {kinds}, and its Frozen store {_list_text(where)}, not the last stop. "
        "Fleet operating policy"
        "its store's Grocery and then every other store's freight, so everything else is delivered first and the "
        "Frozen store is the last stop. "
        f"Reorder the stops so {_list_text([trailer.frozen[0] for trailer in trailers])} "
        f"{'is' if len(trailers) == 1 else 'are'} last, or load the Frozen on another trailer or route."
    )
    if any(trailer.name != _SINGLE for trailer in trailers):
        text += _SET_HINT
    if route.frozen_last_decision:
        text += f" {route.frozen_last_decision}"
    return text


def _second_store_text(route: Route, trailers: list[Trailer]) -> str:
    kinds = _list_text(sorted({kind for trailer in trailers for kind in trailer.others}))
    where = [f"{_list_text(list(trailer.frozen))}{_on(trailer)}" for trailer in trailers]
    text = (
        f"{route.route_id} has Frozen for more than one store on a trailer that also carries {kinds}: "
        f"{'; '.join(where)}. Acme SLC (2026-11-16): only the store that is a trailer's last stop can "
        "take the Frozen that rides in its nose, so load a second Frozen store's freight on another trailer or route."
    )
    if is_set(route):
        text += " On a set of doubles the second Frozen store can be the nose of the pup."
    return text


def frozen_last_findings(route: Route) -> list[Exception_]:
    """The warnings for ``route``: FROZEN_NOT_LAST and FROZEN_SECOND_STORE, one of each at most."""
    trailers = trailers_of(route)
    findings: list[Exception_] = []
    for code, text in ((NOT_LAST, _not_last_text), (SECOND_STORE, _second_store_text)):
        bad = [trailer for trailer in trailers if trailer.problem == code]
        if bad:
            findings.append(Exception_(
                severity="WARNING", code=code, route_id=route.route_id,
                location_code=bad[0].frozen[0], message=text(route, bad),
            ))
    return findings
