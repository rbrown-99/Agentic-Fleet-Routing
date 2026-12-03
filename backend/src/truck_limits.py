"""The cube and weight a run plans the standard trailer to, and the plan's note on the cube Acme confirmed.

Acme Denver confirmed 1,850 cube for a 53' in fleet operating policy, no reduction for stops, and said again in fleet operating policy that
its routers can only plan to that. The Denver reference plans to 1,850, so the standing cube is the confirmed one. Plan
setup may plan one run to another cube or weight (``truck_cube`` and ``truck_weight_lbs`` on ``/api/parse``) to see what
the figure changes; the weight is the trailer's top rating, and the October 22 caps for a first stop outside Colorado and
for seven last stops still lower it where they apply.

A plan loaded above the confirmed cube says how many of its routes pass it, so no run plans above it silently.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .dc_profiles import DcProfile

CONTEXT_KEY = "truck_limits"
_TOLERANCE = 1e-6


@dataclass(frozen=True)
class TruckLimits:
    """What a run asks for; None keeps the reference's figure."""

    cube: float | None = None
    weight_lbs: float | None = None

    def __bool__(self) -> bool:
        return self.cube is not None or self.weight_lbs is not None


def _finite(name: str, value: float | None) -> float | None:
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a number")
    return float(value)


def parse_truck_limits(profile: DcProfile, cube: float | None, weight_lbs: float | None) -> TruckLimits | None:
    """The limits a request asks for, None when it asks for none. Raises ValueError, in the words a person can act on."""
    cube, weight_lbs = _finite("Truck cube", cube), _finite("Truck weight", weight_lbs)
    if cube is None and weight_lbs is None:
        return None
    rule = profile.truck_limit_rule
    if rule is None:
        raise ValueError(f"{profile.label} plans its trucks to the limits in its reference workbook, so a cube or weight cannot be set for it.")
    for label, value, (low, high), unit in (
        ("Truck cube", cube, rule.cube_range, "cube"), ("Truck weight", weight_lbs, rule.weight_range, "lb"),
    ):
        if value is not None and not low <= value <= high:
            raise ValueError(f"{label} must be between {low:,.0f} and {high:,.0f} {unit}; {value:,.0f} is outside that.")
    return TruckLimits(cube=cube, weight_lbs=weight_lbs)


def apply_truck_limits(package, limits: TruckLimits | None):
    """The reference package with its trailer planned to ``limits``; the package itself is left as it was."""
    if not limits:
        return package
    update = {
        field: value for field, value in (("max_cube", limits.cube), ("max_weight_lbs", limits.weight_lbs)) if value is not None
    }
    return package.model_copy(update={"equipment": package.equipment.model_copy(update=update)})


def limits_context(profile: DcProfile, standing, limits: TruckLimits | None) -> dict | None:
    """What a run did about the trailer's cube and weight, kept with the session so a re-plan says it again.

    ``standing`` is the reference package's equipment before the run's own figures were applied.
    """
    rule = profile.truck_limit_rule
    if rule is None:
        return None
    return {
        "max_cube": limits.cube if limits and limits.cube is not None else standing.max_cube,
        "max_weight_lbs": limits.weight_lbs if limits and limits.weight_lbs is not None else standing.max_weight_lbs,
        "standing_cube": standing.max_cube,
        "standing_weight_lbs": standing.max_weight_lbs,
        "confirmed_cube": rule.confirmed_cube,
        "set_for_this_run": bool(limits),
        "source": rule.cite,
    }


def limits_note(context: dict | None) -> str | None:
    """The line for a run that set its own cube or weight, None when it planned to the reference's."""
    if not context or not context.get("set_for_this_run"):
        return None
    parts = []
    if context["max_cube"] != context["standing_cube"]:
        parts.append(f"{context['max_cube']:,.0f} cube instead of the standing {context['standing_cube']:,.0f}")
    if context["max_weight_lbs"] != context["standing_weight_lbs"]:
        parts.append(f"{context['max_weight_lbs']:,.0f} lb instead of the standing {context['standing_weight_lbs']:,.0f}")
    if not parts:
        return None
    return (
        f"This run plans a 53' to {' and '.join(parts)}. Other runs plan to the standing figures; Acme confirmed "
        f"{context['confirmed_cube']:,.0f} cube ({context['source']})."
    )


def session_truck_limits_notes(sess: dict) -> list[str]:
    """The note on a run's own cube or weight, read from what the session kept, for a re-plan, an append or a what-if."""
    note = limits_note((sess.get("input_context") or {}).get(CONTEXT_KEY))
    return [note] if note else []


def confirmed_cube_note(routes: Sequence, bundle, profile: DcProfile) -> str | None:
    """How many routes carry more than the confirmed cube, said when the plan loads trucks above it; None otherwise.

    It only counts: nothing about the routes changes.
    """
    rule = profile.truck_limit_rule
    trailers = getattr(bundle, "trailer_types", None) or []
    if rule is None or not routes or not trailers:
        return None
    planned = max(float(trailer.max_cube_1stop) for trailer in trailers)
    if planned <= rule.confirmed_cube + _TOLERANCE:
        return None
    over = sum(1 for route in routes if float(route.total_cube) > rule.confirmed_cube + _TOLERANCE)
    total = f"{len(routes)} route" + ("" if len(routes) == 1 else "s")
    carry = "No route carries" if over == 0 else f"{over} of {total} {'carries' if over == 1 else 'carry'}"
    return (
        f"{carry} more than {rule.confirmed_cube:,.0f} cube, what Acme confirmed a 53' holds ({rule.cite}); this plan "
        f"loads trucks to {planned:,.0f}. Plan setup can plan a run to {rule.confirmed_cube:,.0f}."
    )
