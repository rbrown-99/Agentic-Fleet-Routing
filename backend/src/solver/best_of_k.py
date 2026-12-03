"""Thorough search: plan the board several times, each search a little different, run each through the whole pipeline and keep the best plan.

The base solve is one deterministic search, so one start gives one plan, and a small change
in the travel times moves a plan by a route or two (the same board planned 31 to 34 routes in
five runs). A Thorough run keeps the standard start exactly as it is, adds a few starts that
differ only in a small seeded noise on the arc costs the search minimises, runs each through
the same pipeline (passes, certification, validation) on the real matrix, and keeps the plan
with the lowest cost, counting each violation as about one more route. The standard plan is
always one of the candidates, so the result is never worse than a Standard run on that measure.

Each plan is rated as the caller will leave it: when relay turns are priced after the pipeline,
that is done on a copy for the rating, so the rating matches the finished plan's cost. The
extra starts run in worker processes: the solver is CPU-bound, and threads in one process slow
every solve past its wall-clock limit and change the plans. One Thorough run is allowed at a
time. A machine with too few CPUs, a second request while one is running, or a failed worker
runs as Standard and says so in the plan.
"""
from __future__ import annotations

import logging
import math
import multiprocessing
import os
import pickle
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..models import OptimizationResult, SearchCandidate, SearchReport
from .search_variants import MAX_EXTRA_STARTS, SearchVariant, extra_starts

log = logging.getLogger(__name__)

STANDARD_NAME = "standard"
# How long to wait for the extra starts once the standard one has finished: twice
# as long as the standard start took plus some slack, and never less than the floor.
WORKER_WAIT_FLOOR_SECONDS = 90.0
WORKER_WAIT_FACTOR = 2.0
WORKER_WAIT_SLACK_SECONDS = 30.0
# Waves of starts: the first runs beside the standard start (one core each, the standard start has the last core),
# the next once the standard start has finished and its core is free. Two waves are the most a request waits for:
# eight starts on four cores, about twice the wall time of four.
MAX_WAVES = 2
CGROUP_ROOT = Path("/sys/fs/cgroup")


def _cgroup_cpu_limit(root: Path) -> float | None:
    """CPUs a container may use (cgroup v2, then v1), or None when it has no quota."""
    try:
        quota, period = (root / "cpu.max").read_text().split()[:2]
        return None if quota == "max" else int(quota) / int(period)
    except (OSError, ValueError):
        pass
    try:
        quota = int((root / "cpu" / "cpu.cfs_quota_us").read_text())
        period = int((root / "cpu" / "cpu.cfs_period_us").read_text())
        return quota / period if quota > 0 and period > 0 else None
    except (OSError, ValueError):
        return None


def available_cpus(cgroup_root: Path = CGROUP_ROOT) -> int:
    """CPUs this process can really use. A container reports the host's cores, not its quota."""
    try:
        cpus = len(os.sched_getaffinity(0))
    except AttributeError:
        cpus = os.cpu_count() or 1
    limit = _cgroup_cpu_limit(cgroup_root)
    if limit is not None:
        cpus = min(cpus, max(1, math.floor(limit + 1e-9)))
    return max(1, cpus)


@dataclass(frozen=True)
class PlanMetrics:
    """What the choice reads about one candidate plan (small enough to send back from a worker)."""

    routes: int
    cost: float
    miles: float
    violations: int
    weight_lbs: float
    cube: float


def metrics_of(result: OptimizationResult) -> PlanMetrics:
    """A plan's metrics from its routes: ``total_cost_usd`` is set once when the solve
    returns and is not refreshed by the passes that re-price routes afterwards."""
    return PlanMetrics(
        routes=result.total_routes,
        cost=sum(route.estimated_cost_usd for route in result.routes),
        miles=result.total_miles,
        violations=sum(1 for finding in result.exceptions if finding.severity == "VIOLATION"),
        weight_lbs=sum(route.total_weight_lbs for route in result.routes),
        cube=sum(route.total_cube for route in result.routes),
    )


def finished_metrics(result: OptimizationResult, matrix: Any, finish: dict | None) -> PlanMetrics:
    """Metrics of the plan as the caller will leave it, with relay turns priced on a copy.

    ``finish`` carries what pricing them needs (locations, bundle, strictness and the relay
    yards' matrix); None when the caller does not price relays after the pipeline. If pricing
    fails the plan is rated as it stands, as the choice must never fail a plan.
    """
    if not finish:
        return metrics_of(result)
    from .relay_solver import build_and_materialize_explicit_relays

    view = result.model_copy(deep=True)
    try:
        build_and_materialize_explicit_relays(
            view, finish["locations"], finish["bundle"], strict=finish["strict"],
            base_matrix=matrix, relay_fixed_matrix=finish["relay_fixed_matrix"],
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("could not price relays on a candidate plan: %s", exc)
        return metrics_of(result)
    return metrics_of(view)


def pick_best(candidates: dict[str, PlanMetrics], order: list[str]) -> str:
    """The candidate to keep: lowest cost with each violation counted as one more route.

    A candidate that serves less freight than another (a start that found no plan) is out,
    whatever it costs. Ties keep ``order``, which lists the standard start first. Cost alone
    decides: Acme Denver (2026-11-10) said the cheaper plan always wins, with
    no allowance for fewer high-mileage routes, and that the cost of the whole routing session
    decides, not any one route's.
    """
    usable = {name: found for name, found in candidates.items() if found.routes > 0}
    if not usable:
        return STANDARD_NAME if STANDARD_NAME in candidates else order[0]
    most_weight = max(found.weight_lbs for found in usable.values())
    most_cube = max(found.cube for found in usable.values())
    whole = {
        name: found for name, found in usable.items()
        if found.weight_lbs >= most_weight - 0.5 and found.cube >= most_cube - 0.5
    }
    anchor = whole.get(STANDARD_NAME) or next(iter(whole.values()))
    one_route = anchor.cost / max(1, anchor.routes)

    def score(name: str) -> tuple:
        found = whole[name]
        return (found.cost + one_route * found.violations, found.routes, found.miles, order.index(name))

    return min(whole, key=score)


_POOL: ProcessPoolExecutor | None = None
_POOL_SIZE = 0
_POOL_LOCK = threading.Lock()
_RUNNING = threading.Lock()


def _warm_worker() -> None:
    from ..api import optimize  # noqa: F401  (load the pipeline once per worker, not once per plan)


def _get_pool(workers: int) -> ProcessPoolExecutor:
    global _POOL, _POOL_SIZE
    with _POOL_LOCK:
        if _POOL is None or _POOL_SIZE != workers:
            if _POOL is not None:
                _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_warm_worker,
            )
            _POOL_SIZE = workers
        return _POOL


def discard_pool() -> None:
    """Drop the worker pool, stopping any worker still running (a hung start must not linger)."""
    global _POOL, _POOL_SIZE
    with _POOL_LOCK:
        pool, _POOL, _POOL_SIZE = _POOL, None, 0
    if pool is None:
        return
    for process in list((getattr(pool, "_processes", None) or {}).values()):
        try:
            process.terminate()
        except Exception:  # noqa: BLE001 - best effort on the way out
            pass
    pool.shutdown(wait=False, cancel_futures=True)


def run_candidate(blob: bytes, variant: SearchVariant) -> dict:
    """In a worker: run the pipeline for one search and answer with something picklable."""
    from ..api.optimize import run_routing_scenario

    started = time.perf_counter()
    try:
        payload = pickle.loads(blob)
        result, matrix = run_routing_scenario(**payload["kwargs"], search_variant=variant)
        metrics = finished_metrics(result, matrix, payload["finish"])
    except BaseException as exc:  # noqa: BLE001 - a worker must always answer
        return {"error": f"{type(exc).__name__}: {exc}"}
    return {"result": result, "matrix": matrix, "metrics": metrics, "seconds": time.perf_counter() - started}


def _standard_only(
    run_standard: Callable[[], tuple[OptimizationResult, Any]], note: str,
) -> tuple[OptimizationResult, Any]:
    result, matrix = run_standard()
    result.search_report = SearchReport(effort="standard", starts=1, note=note)
    return result, matrix


def plan_waves(extra_wanted: int, cpus: int, max_waves: int = MAX_WAVES) -> tuple[int, int]:
    """How many extra starts run beside the standard start, and how many more run once it has finished.

    The standard start holds one core while it runs, so ``cpus - 1`` extras run beside it (the first wave). When it
    is done the next wave runs ``cpus`` at a time. No more than ``max_waves`` waves are run in all, so asking for
    more starts than that fits on this machine runs as many as two waves hold: four cores run at most seven extras,
    eight starts in all.
    """
    if cpus < 2:
        return 0, 0
    extra_wanted = min(extra_wanted, MAX_EXTRA_STARTS)
    first = max(0, min(extra_wanted, cpus - 1))
    later = max(0, min(extra_wanted - first, cpus * (max_waves - 1)))
    return first, later


def run_thorough(
    run_standard: Callable[[], tuple[OptimizationResult, Any]],
    kwargs: dict[str, Any],
    *,
    starts: int,
    finish: dict | None = None,
    cpus: int | None = None,
    pool_for: Callable[[int], Any] | None = None,
) -> tuple[OptimizationResult, Any]:
    """Run ``run_standard`` and the extra starts together; return the best (result, matrix).

    ``kwargs`` are the arguments of ``run_routing_scenario`` (with the matrix already built);
    they are pickled before anything runs, so the extra starts see the inputs as they were.
    The extra starts run in waves (see ``plan_waves``): the first beside the standard start, the rest
    once it has finished, so no more starts run at once than the machine has cores. The pool always has
    a worker for every core and starts them only as starts need them.
    """
    cpus = available_cpus() if cpus is None else cpus
    first, later = plan_waves(max(0, starts - 1), cpus)
    extra = extra_starts(first + later)
    if not extra:
        return _standard_only(run_standard, "Thorough search needs at least two CPUs; the standard search was used.")
    if not _RUNNING.acquire(blocking=False):
        return _standard_only(run_standard, "Another Thorough search was running; the standard search was used.")
    search_started = time.perf_counter()
    try:
        try:
            blob = pickle.dumps({"kwargs": kwargs, "finish": finish})
            pool = (pool_for or _get_pool)(cpus)
            futures = {variant.name: pool.submit(run_candidate, blob, variant) for variant in extra[:first]}
        except Exception as exc:  # noqa: BLE001 - never fail a plan because the extra starts could not begin
            log.warning("thorough search could not start: %s", exc)
            discard_pool()
            return _standard_only(run_standard, "Thorough search could not start; the standard search was used.")

        started = time.perf_counter()
        standard_result, standard_matrix = run_standard()
        standard_metrics = finished_metrics(standard_result, standard_matrix, finish)
        standard_seconds = time.perf_counter() - started
        wait = max(
            WORKER_WAIT_FLOOR_SECONDS,
            WORKER_WAIT_FACTOR * standard_seconds + WORKER_WAIT_SLACK_SECONDS,
        )
        deadline = time.monotonic() + wait

        plans: dict[str, tuple[OptimizationResult, Any]] = {STANDARD_NAME: (standard_result, standard_matrix)}
        metrics: dict[str, PlanMetrics] = {STANDARD_NAME: standard_metrics}
        seconds: dict[str, float] = {STANDARD_NAME: standard_seconds}
        failed: list[str] = []
        stuck = False
        # The standard start has its core back: the second wave begins. A pool that cannot take them costs those
        # starts and no more (the first wave's plans are kept).
        for position, variant in enumerate(extra[first:]):
            try:
                futures[variant.name] = pool.submit(run_candidate, blob, variant)
            except Exception as exc:  # noqa: BLE001 - a broken pool
                log.warning("thorough search: the second wave could not start: %s", type(exc).__name__)
                failed.extend(rest.name for rest in extra[first + position:])
                stuck = True
                break
        for name, future in futures.items():
            try:
                done = future.result(timeout=max(0.1, deadline - time.monotonic()))
            except Exception as exc:  # noqa: BLE001 - a timeout or a broken pool
                log.warning("thorough search: %s did not finish: %s", name, type(exc).__name__)
                failed.append(name)
                stuck = True
                continue
            if "error" in done:
                log.warning("thorough search: %s failed: %s", name, done["error"][:200])
                failed.append(name)
                continue
            plans[name] = (done["result"], done["matrix"])
            metrics[name] = done["metrics"]
            if done.get("seconds") is not None:
                seconds[name] = done["seconds"]
        if stuck:
            discard_pool()

        order = [STANDARD_NAME, *futures]
        best = pick_best(metrics, order)
        result, matrix = plans[best]
        result.search_report = SearchReport(
            effort="thorough",
            starts=len(plans),
            candidates=[
                SearchCandidate(
                    name=name, routes=found.routes, cost_usd=round(found.cost, 2),
                    violations=found.violations, chosen=name == best,
                    seconds=round(seconds[name], 1) if name in seconds else None,
                )
                for name, found in metrics.items()
            ],
            note=(
                f"{len(failed)} of {len(extra)} extra searches did not finish ({', '.join(failed)}); "
                "the best of the others was kept."
            ) if failed else None,
            wall_seconds=round(time.perf_counter() - search_started, 1),
        )
        chosen, standard = metrics[best], metrics[STANDARD_NAME]
        kept = "the standard search was the best" if best == STANDARD_NAME else (
            f"kept {best} ({chosen.routes} routes, ${chosen.cost:,.0f}); "
            f"the standard search gave {standard.routes} routes, ${standard.cost:,.0f}"
        )
        times = f"{len(plans)} time{'' if len(plans) == 1 else 's'}"
        result.considerations.append(f"Thorough search: planned {times}, each a little differently; {kept}.")
        return result, matrix
    finally:
        _RUNNING.release()
