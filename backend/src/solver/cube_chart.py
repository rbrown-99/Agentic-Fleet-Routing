"""SLC cube chart of October 2026, one cell corrected and the stop limits lifted in November (Acme).

in fleet operating policy Acme sent a new cube chart ("Use this cube chart. Updated."):
pallets per trailer times 72 cube a pallet, rounded down to the next 10, and 40
less for each extra stop, listed for one to four stops (one to two for a 30' or 28'
single). It replaces the cube by stops of the reference workbook for the same
trailer configurations. Weights and the state rules are the same in both. The
chart's 45+45 cell for four stops was typed 3,040 where its own step gives 3,190;
Acme answered in fleet operating policy, "Let's try 3190", and the pilot uses 3,190.

The chart lists at most four stops, where the reference workbook listed up to
nine for a set and seven for a single. Acme wrote in fleet operating policy "Use cube as
the limit. Stops can be added if financially beneficial and it will not create a
layover", and in fleet operating policy "Cube is the main limiter. May add stops as long as
the driver has adequate time to complete the route without a layover, or the
layover is approved". So the reference workbook's stop limits are gone for every
trailer the chart lists for three stops or more: each stop past the last one the
chart lists takes 40 off the cube, the chart's own step, and the driver's hours,
the delivery windows and the layover review bound a route. The solver still needs
a number of stops to build its tables, so ``model_stop_bound`` (12) stands in for
"no limit"; it is not a limit Acme set. A 30' or 28' single keeps the two
stops its chart row lists.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache

from .butte_corridors import _asset_path

CUBE_CHART_ASSET = "store_groups/slc-cube-chart-2026-11-17.json"
# The chart rows of a 30' and a 28' single list two stops; every other row lists four.
MIN_STOPS_WITHOUT_LIMIT = 3


@dataclass(frozen=True)
class CubeChartPolicy:
    policy_version: str
    source: str
    cube_per_extra_stop: float
    chart_by_stops: dict[str, tuple[float, ...]]
    stop_bound: int = 12


def parse_cube_chart(raw: dict) -> CubeChartPolicy:
    step = float(raw.get("cube_per_extra_stop") or 0)
    if not 0 < step <= 200:
        raise ValueError("cube chart needs a cube step per extra stop between 0 and 200")
    stop_bound = int(raw.get("model_stop_bound") or 12)
    if not 5 <= stop_bound <= 30:
        raise ValueError("cube chart needs a model stop bound between 5 and 30")
    chart: dict[str, tuple[float, ...]] = {}
    for config, values in (raw.get("chart_by_stops") or {}).items():
        cubes = tuple(float(value) for value in values)
        if not 2 <= len(cubes) <= 9:
            raise ValueError(f"cube chart for {config} lists {len(cubes)} stops; expected 2 to 9")
        if cubes[0] <= 0 or any(later >= earlier for earlier, later in zip(cubes, cubes[1:])):
            raise ValueError(f"cube chart for {config} must fall with each added stop")
        chart[str(config).strip()] = cubes
    if not chart:
        raise ValueError("cube chart lists no trailer configurations")
    return CubeChartPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        source=str(raw.get("source") or ""),
        cube_per_extra_stop=step,
        chart_by_stops=chart,
        stop_bound=stop_bound,
    )


@lru_cache(maxsize=1)
def cube_chart_policy() -> CubeChartPolicy | None:
    path = _asset_path(CUBE_CHART_ASSET)
    if path is None:
        return None
    return parse_cube_chart(json.loads(path.read_text(encoding="utf-8")))


def cube_by_stops(listed: tuple[float, ...], step: float, last_stop: int) -> dict[int, float]:
    """The chart's cubes for stop 1.., then 40 less per stop up to ``last_stop``."""
    cube = {stop: value for stop, value in enumerate(listed, start=1)}
    for stop in range(len(listed) + 1, last_stop + 1):
        cube[stop] = cube[stop - 1] - step
    return cube


def apply_cube_chart(bundle) -> dict:
    """Replace the cube by stops of each configuration the chart lists.

    Idempotent: the weight stays as the reference workbook gave it and the stop
    limit becomes the model bound, so applying the chart again gives the same plan.
    """
    policy = cube_chart_policy()
    summary: dict = {"configs_applied": 0, "configs_not_in_chart": []}
    if policy is None:
        return summary
    degradations = {d.trailer_config: d for d in bundle.cube_degradation}
    for trailer in bundle.trailer_types:
        listed = policy.chart_by_stops.get(trailer.trailer_config)
        degradation = degradations.get(trailer.trailer_config)
        if listed is None or degradation is None:
            summary["configs_not_in_chart"].append(trailer.trailer_config)
            continue
        if len(listed) >= MIN_STOPS_WITHOUT_LIMIT:
            trailer.max_stops = max(policy.stop_bound, len(listed))
        last_stop = max(trailer.max_stops, len(listed))
        degradation.cube_by_stops = cube_by_stops(listed, policy.cube_per_extra_stop, last_stop)
        trailer.max_cube_1stop = listed[0]
        summary["configs_applied"] += 1
    bundle.cube_chart_version = policy.policy_version
    bundle.cube_chart_source = policy.source
    summary["version"] = policy.policy_version
    return summary
