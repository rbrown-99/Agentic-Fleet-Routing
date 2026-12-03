"""POST /api/sweep/{session_id}/async - which one change would remove a route? (read-only).

A finished plan is the best the engine found under today's rules. The sweep solves a copy of the plan's saved scenario
once as it is (the control) and once for each rule relaxed in turn, then ranks the changes by what they save against the
control. The checks are:

  * one more direct-doubles driver in an area whose drivers are all used (staffing, the router's call; Acme's
    extra board covers extra loads);
  * one more relay turn on a lane whose recommended turns are not all covered (staffing);
  * a driver of any area taking any set (the most the area rule could give back), and then, for the pairs of areas the
    plan mixes once the rule is set aside, those two areas sharing a set with and without an extra driver (the area
    rule, which only Acme can change: Question Q07). One change alone often does nothing, the pair together
    removes a route (the October replays), so the pair is always tried with its driver. Areas a router has already let
    share a set in Daily Staffing are not offered again;
  * store delivery windows 60 minutes wider.

Every solve is the standard one-start search on a deep copy, so a sweep never changes the plan, its distance matrix, its
exports or the session. It is a list of questions to ask, not a set of changes. The results stream to the shared job
poll as each check finishes. Relaxing weight and cube is not a check: the plan is judged against the real limits, so a
looser solve only reports loads over them.
"""
from __future__ import annotations

import copy
import time
from collections import Counter, deque
from dataclasses import dataclass
from itertools import combinations
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import jobs
from ..config import settings
from ..solver.constraint_encoder import trailer_lengths_ft
from ..solver.direct_doubles import AREA_QUESTION, allocate_routes, merge_shared_areas, policy_active, policy_groups
from ..solver.relay_solver import build_and_materialize_explicit_relays
from ..solver.vrp_solver import _pick_run_day
from ..state import store
from .optimize import run_routing_scenario

router = APIRouter(prefix="/api", tags=["sweep"])

WINDOW_STEP_MINUTES = 60
MAX_DRIVER_AREAS = 3
MAX_AREA_PAIRS = 2
# Stop starting checks after this long; the rest are reported as not run. A check is one standard-search solve.
SWEEP_BUDGET_SECONDS = 600
POOLED_ID = "share:all"

# What a check's outcome means, best first. The rank of a check is its place here, then routes, then cost.
VERDICTS = ("saves_route", "trade_off", "saves_money", "clears_findings", "no_change", "no_gain")
BEST_VERDICTS = ("saves_route", "saves_money")


@dataclass
class Scenario:
    """The inputs a plan was solved from, copied so that a check can change them freely."""

    orders: list
    locations: list
    bundle: Any
    rejected_orders: list
    context: dict | None
    options: dict
    relay_drivers: dict | None
    yard_equipment: dict | None


def scenario_from_session(sess: dict) -> Scenario:
    snapshot = sess.get("result_scenario") or {}
    return Scenario(
        orders=list(snapshot.get("orders", sess["orders"])),
        locations=list(snapshot.get("locations", sess["locations"])),
        bundle=snapshot.get("bundle", sess["bundle"]),
        rejected_orders=list(snapshot.get("rejected_orders", sess.get("rejected_orders") or [])),
        context=snapshot.get("context", sess.get("input_context")),
        options=dict(snapshot.get("options") or {}),
        relay_drivers=copy.deepcopy(sess.get("relay_drivers")),
        yard_equipment=copy.deepcopy(sess.get("yard_equipment")),
    )


@dataclass(frozen=True)
class Lever:
    id: str
    kind: str  # "staffing" | "area_rule" | "windows"
    label: str
    detail: str
    edit: Callable[[Scenario], None]
    question_id: str | None = None


@dataclass
class AreaFacts:
    counts: dict[str, int]  # direct-doubles drivers each area has in this plan
    used: Counter  # sets each area's drivers run in the plan
    stores: dict[str, list[str]]  # the board's stores in each area, as the Store Groups policy lists them
    shared: frozenset[str] = frozenset()  # areas the router already lets share a set (Daily Staffing)

    @property
    def binding(self) -> set[str]:
        """Areas with stores on the board whose drivers are all used (or that have none)."""
        return {area for area, codes in self.stores.items() if codes and self.used[area] >= self.counts.get(area, 0)}

    @property
    def with_stores(self) -> list[str]:
        return sorted(area for area, codes in self.stores.items() if codes)


def _compose(*edits: Callable[[Scenario], None]) -> Callable[[Scenario], None]:
    def edit(scenario: Scenario) -> None:
        for step in edits:
            step(scenario)

    return edit


def _more_drivers(counts: dict[str, int], area: str) -> Callable[[Scenario], None]:
    def edit(scenario: Scenario) -> None:
        drivers = {name: int(count) for name, count in counts.items()}
        drivers[area] = drivers.get(area, 0) + 1
        scenario.bundle.direct_doubles_drivers = drivers
        scenario.bundle.direct_doubles_capacity_assumed = False

    return edit


def _more_relay_turns(lane: str) -> Callable[[Scenario], None]:
    def edit(scenario: Scenario) -> None:
        turns = dict(scenario.relay_drivers or {})
        turns[lane] = int(turns.get(lane, 0)) + 1
        scenario.relay_drivers = turns

    return edit


def _share_areas(areas: tuple[str, ...]) -> Callable[[Scenario], None]:
    """Make the named areas one: each area's drivers may take a set of stores from any of them."""

    def edit(scenario: Scenario) -> None:
        scenario.bundle.direct_doubles_groups = merge_shared_areas(scenario.bundle.direct_doubles_groups, areas)

    return edit


def _wider_windows(scenario: Scenario) -> None:
    current = int(scenario.options.get("window_slack_minutes", 0) or 0)
    scenario.options["window_slack_minutes"] = min(480, current + WINDOW_STEP_MINUTES)


def area_facts(scenario: Scenario, plan) -> tuple[AreaFacts | None, str | None]:
    """How the plan uses its direct-doubles drivers, or why the driver and area checks do not apply to it."""
    bundle = scenario.bundle
    groups = getattr(bundle, "direct_doubles_groups", None) or {}
    if not groups or not policy_active(bundle):
        return None, "This plan has no direct-doubles areas, so the driver and area checks do not apply."
    if not getattr(bundle, "direct_doubles_enabled", False):
        return None, "Direct doubles are switched off in Daily Staffing, so the driver and area checks do not apply."
    by_code = {loc.location_code: loc for loc in scenario.locations}
    assignments, counts, source = allocate_routes(plan.routes, by_code, bundle, _pick_run_day(scenario.orders))
    if source == "simulated_nonbinding":
        return None, "Driver counts are assumed rather than limits in this plan, so more drivers would change nothing."
    on_board = {order.location_code for order in scenario.orders}
    return AreaFacts(
        counts={area: int(counts.get(area, 0)) for area in groups},
        used=Counter(assignments.values()),
        stores={area: sorted(set(codes) & on_board) for area, codes in policy_groups(bundle).items()},
        shared=frozenset(getattr(bundle, "direct_doubles_shared_areas", None) or ()),
    ), None


def uncovered_relay_lanes(plan, scenario: Scenario) -> dict[str, int]:
    """Relay lanes whose recommended turns the entered relay drivers do not cover, with how many are short.

    A plan with no relay drivers entered assumes ample turns, so nothing is short.
    """
    if scenario.relay_drivers is None:
        return {}
    from .staffing import _relay_coverage

    lanes = _relay_coverage(plan)["by_lane"]
    return {
        lane: stats["recommended"] - stats["applied"]
        for lane, stats in lanes.items()
        if stats["recommended"] > stats["applied"] and lane in scenario.relay_drivers
    }


def mixed_area_pairs(routes, groups: dict[str, list[str]]) -> Counter:
    """How often each pair of areas shares a set of doubles in a plan, counting only sets no single area covers."""
    areas_of: dict[str, set[str]] = {}
    for area, codes in groups.items():
        for code in codes:
            areas_of.setdefault(code, set()).add(area)
    pairs: Counter = Counter()
    for route in routes:
        if not trailer_lengths_ft(route.trailer_config)[1] or route.relay_applied:
            continue
        per_stop = [areas_of.get(stop.location_code, set()) for stop in route.stops]
        if not per_stop or any(not areas for areas in per_stop) or set.intersection(*per_stop):
            continue
        pairs.update(combinations(sorted(set().union(*per_stop)), 2))
    return pairs


def _drivers_phrase(count: int) -> str:
    return "none" if count == 0 else f"{count} today"


def pair_levers(facts: AreaFacts, pairs: Counter) -> list[Lever]:
    """For the pairs of areas a plan mixes most, the two areas sharing a set, and that with one more driver.

    A pair whose areas the router already lets share a set is not offered: that check is on in the plan.
    """
    levers: list[Lever] = []
    binding = facts.binding
    offered = [(pair, count) for pair, count in pairs.items() if not set(pair) <= facts.shared]
    for pair, _ in sorted(offered, key=lambda item: (-item[1], item[0]))[:MAX_AREA_PAIRS]:
        names = " and ".join(pair)
        driver_area = max(pair, key=lambda a: (a in binding, facts.used[a], len(facts.stores[a]), a))
        levers.append(Lever(
            f"driver+share:{'+'.join(pair)}", "area_rule", f"One more {driver_area} driver, and {names} may share a set",
            f"Both changes at once: a {driver_area} driver is added and {names} stores may share a set of doubles. "
            "One change alone often does nothing.",
            _compose(_more_drivers(facts.counts, driver_area), _share_areas(pair)), AREA_QUESTION,
        ))
        levers.append(Lever(
            f"share:{'+'.join(pair)}", "area_rule", f"{names} may share a set",
            f"Lets one driver deliver stores from {names} on the same set of doubles, with today's drivers. Today a set "
            "stays inside one area.",
            _share_areas(pair), AREA_QUESTION,
        ))
    return levers


def build_levers(facts: AreaFacts | None, short_lanes: dict[str, int]) -> list[Lever]:
    """The checks that make sense for this plan, in the order they run.

    When more than two areas have stores the pairs to test are not known yet: the first check sets the area rule aside
    and the plan it makes shows which areas share a set, so the sweep adds the pair checks after it.
    """
    levers: list[Lever] = []
    if facts is not None:
        with_stores = facts.with_stores
        if len(with_stores) > 2:
            if not set(with_stores) <= facts.shared:  # else every area on the board already shares a set
                levers.append(Lever(
                    POOLED_ID, "area_rule", "Any area's driver may take any set",
                    "Removes the area rule: the most the rule could give back if Acme set it aside.",
                    _share_areas(tuple(with_stores)), AREA_QUESTION,
                ))
        elif len(with_stores) == 2:
            levers.extend(pair_levers(facts, Counter({tuple(with_stores): 1})))
        binding = facts.binding
        for area in sorted(binding, key=lambda a: (-len(facts.stores[a]), -facts.used[a], a))[:MAX_DRIVER_AREAS]:
            levers.append(Lever(
                f"driver:{area}", "staffing", f"One more {area} driver",
                f"Adds a direct-doubles driver for {area} ({_drivers_phrase(facts.counts.get(area, 0))}; "
                f"{facts.used[area]} set{'s' if facts.used[area] != 1 else ''} planned). Acme's extra board can "
                "cover an extra load, so one more driver is a real option.",
                _more_drivers(facts.counts, area),
            ))
    for lane, short in sorted(short_lanes.items()):
        levers.append(Lever(
            f"relay:{lane}", "staffing", f"One more {lane} relay turn",
            f"Adds a relay turn on the {lane} lane; {short} recommended turn{'s are' if short != 1 else ' is'} "
            "not covered today.",
            _more_relay_turns(lane),
        ))
    levers.append(Lever(
        "windows", "windows", f"Store windows {WINDOW_STEP_MINUTES} minutes wider",
        f"Opens every store's delivery window {WINDOW_STEP_MINUTES} minutes earlier and later, to see how much the "
        "windows hold the plan back.",
        _wider_windows,
    ))
    return levers


def plan_metrics(result) -> dict:
    return {
        "routes": int(result.total_routes),
        "cost_usd": round(float(result.total_cost_usd), 2),
        "miles": round(float(result.total_miles), 1),
        "violations": int(result.readiness.violation_checks),
    }


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def classify(control: dict, metrics: dict) -> dict:
    """What a check's plan means next to the control's: the change in each total, a verdict and a headline."""
    routes = metrics["routes"] - control["routes"]
    cost = round(metrics["cost_usd"] - control["cost_usd"], 2)
    miles = round(metrics["miles"] - control["miles"], 1)
    violations = metrics["violations"] - control["violations"]
    scale = abs(control["cost_usd"])
    flat = max(25.0, 0.001 * scale)  # below this a cost difference is noise
    worth = max(100.0, 0.005 * scale)  # a saving smaller than this is not worth a conversation
    if violations <= 0:
        if routes < 0:
            verdict = "saves_route"
        elif routes == 0 and cost <= -worth:
            verdict = "saves_money"
        elif routes <= 0 and violations < 0:
            verdict = "clears_findings"
        elif routes == 0 and violations == 0 and abs(cost) < worth:
            verdict = "no_change"
        else:
            verdict = "no_gain"
    elif routes < 0 or cost <= -worth:
        verdict = "trade_off"
    else:
        verdict = "no_gain"
    money = f"about ${abs(cost):,.0f}"
    if cost <= -flat:
        cost_tail = f" and saves {money}"
    elif cost >= flat:
        cost_tail = f"; costs {money} more"
    else:
        cost_tail = "; cost about the same"
    if verdict == "saves_route":
        headline = f"Removes {_plural(-routes, 'route')}{cost_tail}."
    elif verdict == "saves_money":
        headline = f"Same routes; saves {money}."
    elif verdict == "clears_findings":
        headline = f"Clears {_plural(-violations, 'finding')}{cost_tail}."
    elif verdict == "trade_off":
        gain = f"Removes {_plural(-routes, 'route')}" if routes < 0 else f"Saves {money}"
        headline = f"{gain} but leaves {_plural(violations, 'more finding')} to fix."
    elif verdict == "no_change":
        headline = "Makes no meaningful difference to this plan."
    else:
        worse = [
            text for text in (
                f"{routes:+d} route{'s' if abs(routes) != 1 else ''}" if routes else "",
                f"{'+' if cost > 0 else '-'}${abs(cost):,.0f}" if abs(cost) >= flat else "",
                f"{violations:+d} finding{'s' if abs(violations) != 1 else ''}" if violations else "",
            ) if text
        ]
        headline = "No gain: the plan came out worse with this change" + (f" ({', '.join(worse)})." if worse else ".")
    return {
        "delta": {"routes": routes, "cost_usd": cost, "miles": miles, "violations": violations},
        "verdict": verdict,
        "headline": headline,
    }


def rank_checks(checks: list[dict]) -> list[dict]:
    """Checks that ran, best first: by verdict, then routes saved, then dollars saved."""
    ran = [check for check in checks if check["status"] == "checked"]
    ran.sort(key=lambda c: (VERDICTS.index(c["verdict"]), c["delta"]["routes"], c["delta"]["cost_usd"], c["id"]))
    rest = [check for check in checks if check["status"] != "checked"]
    return ran + rest


def _shadow_session(sess: dict, work: Scenario) -> dict:
    """The session as one check's solve sees it, so applying the router's approvals cannot touch the real one.

    ``apply_stored_approvals`` rewrites the session's acknowledgements and paired routes when it merges a split store
    (and the in-memory store hands out the live session itself), and it validates against the session's bundle,
    locations and orders, which for a check are the copy's with the change applied.
    """
    return {
        **sess,
        "bundle": work.bundle,
        "locations": work.locations,
        "orders": work.orders,
        "acknowledgements": copy.deepcopy(sess.get("acknowledgements")),
        "paired_route_ids": set(sess.get("paired_route_ids") or ()),
    }


def _solve(sess: dict, scenario: Scenario, base_matrix, lever: Lever | None, pair_groups: dict | None = None):
    """One standard-search solve of a copy of the scenario with the lever's change, if there is one.

    Returns the plan's totals and, when ``pair_groups`` (the area groups as they stood) is given, which pairs of areas
    the plan has sharing a set.
    """
    from .acknowledge import apply_acknowledgements
    from .approve_oversize import apply_stored_approvals

    work = copy.deepcopy(scenario)
    if lever is not None:
        lever.edit(work)
    options = work.options
    result, scenario_matrix = run_routing_scenario(
        work.orders, work.locations, work.bundle, settings.solver_seconds,
        matrix=copy.deepcopy(base_matrix),
        capacity_relaxation_pct=float(options.get("capacity_relaxation_pct", 0.0) or 0.0),
        window_slack_minutes=int(options.get("window_slack_minutes", 0) or 0),
        weather_overrides=options.get("weather_overrides") or {},
        priority_first=options.get("priority_first") or [],
        plan_date=options.get("plan_date"),
        relay_drivers=work.relay_drivers,
        paired_route_ids=set(),
        rejected_orders=work.rejected_orders,
        scenario_context=work.context,
        yard_equipment=work.yard_equipment,
    )
    if work.relay_drivers is not None:
        build_and_materialize_explicit_relays(
            result, work.locations, work.bundle,
            strict=settings.require_azure_maps,
            base_matrix=scenario_matrix,
            relay_fixed_matrix=sess.get("relay_fixed_matrix"),
        )
    shadow = _shadow_session(sess, work)
    apply_acknowledgements(result, shadow["acknowledgements"])
    apply_stored_approvals(result, shadow)
    pairs = mixed_area_pairs(result.routes, pair_groups) if pair_groups is not None else None
    return plan_metrics(result), pairs


def _check_entry(lever: Lever, status: str, **extra) -> dict:
    return {
        "id": lever.id, "kind": lever.kind, "label": lever.label, "detail": lever.detail,
        "question_id": lever.question_id, "status": status, **extra,
    }


async def run_sweep(session_id: str, job_id: str | None = None) -> dict:
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    plan = sess.get("result")
    base_matrix = sess.get("cost_matrix")
    if plan is None or base_matrix is None:
        raise HTTPException(409, "run Parse + Optimize first; there is no plan to check")
    started = time.monotonic()
    scenario = scenario_from_session(sess)
    facts, reason = area_facts(scenario, plan)
    queue = deque(build_levers(facts, uncovered_relay_lanes(plan, scenario)))
    left_out = [] if reason is None else [{"id": "areas", "label": "Driver and area checks", "reason": reason}]
    total = len(queue) + 1
    solved = 0
    shown: list[dict] = []

    def report(stage: str) -> None:
        if job_id:
            jobs.touch(job_id, stage=stage, progress={"done": solved, "total": total, "checks": list(shown)})

    report("solving the plan as it is")
    control, _ = await run_in_threadpool(_solve, sess, scenario, base_matrix, None)
    solved = 1
    checks: list[dict] = []
    position = 0
    while queue:
        lever = queue.popleft()
        position += 1
        if time.monotonic() - started > SWEEP_BUDGET_SECONDS:
            entry = _check_entry(lever, "not_run", reason="The sweep ran out of time before this check.")
            checks.append(entry)
            shown.append(entry)
            continue
        report(f"check {position} of {total - 1}: {lever.label}")
        pair_groups = policy_groups(scenario.bundle) if lever.id == POOLED_ID else None
        try:
            metrics, pairs = await run_in_threadpool(_solve, sess, scenario, base_matrix, lever, pair_groups)
        except HTTPException as error:
            entry = _check_entry(lever, "failed", reason=f"{error.status_code}: {error.detail}")
            pairs = None
        except Exception as error:  # noqa: BLE001 - one failed check should not lose the others
            entry = _check_entry(lever, "failed", reason=f"{type(error).__name__}: {error}")
            pairs = None
        else:
            entry = _check_entry(lever, "checked", **metrics, **classify(control, metrics))
        solved += 1
        checks.append(entry)
        shown.append(entry)
        if lever.id == POOLED_ID and facts is not None:
            extra = pair_levers(facts, pairs) if pairs else []
            if extra:
                queue.extendleft(reversed(extra))
                total += len(extra)
            else:
                left_out.append({
                    "id": "pairs", "label": "Neighbouring-area checks",
                    "reason": (
                        "The areas the plan mixes once the area rule is set aside already share a set in Daily Staffing, "
                        "so there was nothing more to test."
                        if pairs else
                        "With the area rule set aside the plan puts no two areas on one set, so there was "
                        "nothing to test."
                    ),
                })
        report(f"check {position} of {total - 1} done")
    ranked = rank_checks(checks)
    best = next((c for c in ranked if c["status"] == "checked" and c["verdict"] in BEST_VERDICTS), None)
    return {
        "session_id": session_id,
        "search": "standard",
        "plan": plan_metrics(plan),
        "control": control,
        "checks": ranked,
        "best": best,
        "left_out": left_out,
        "solves": 1 + sum(1 for c in checks if c["status"] != "not_run"),
        "elapsed_seconds": round(time.monotonic() - started, 1),
        "read_only": True,
        "note": (
            "Nothing in your plan changed. Each check is one standard-search solve of a copy of the plan's inputs, "
            "compared with the same search run with no change (the control), so it can differ from a plan that "
            "used the thorough search. Manual route edits are not carried into the checks. Re-optimize with the "
            "change to confirm a saving before acting on it."
        ),
    }


_RUNNING: dict[str, str] = {}


def _active_job(session_id: str) -> str | None:
    job_id = _RUNNING.get(session_id)
    if not job_id:
        return None
    try:
        job = jobs.job_store.get(job_id)
    except KeyError:
        _RUNNING.pop(session_id, None)
        return None
    if jobs.public_view(job)["status"] in (jobs.QUEUED, jobs.RUNNING):
        return job_id
    _RUNNING.pop(session_id, None)
    return None


@router.post("/sweep/{session_id}/async")
async def sweep_async(session_id: str):
    """Start the sweep as a background job and poll ``/api/optimize/jobs/{id}``; a sweep already running is reused."""
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    if sess.get("result") is None or sess.get("cost_matrix") is None:
        raise HTTPException(409, "run Parse + Optimize first; there is no plan to check")
    running = _active_job(session_id)
    if running:
        return JSONResponse(jobs.accepted(running, session_id), status_code=202)
    job_id = jobs.start_background(
        session_id, lambda jid: run_sweep(session_id, jid), name="sweep", with_job_id=True,
    )
    _RUNNING[session_id] = job_id
    return JSONResponse(jobs.accepted(job_id, session_id), status_code=202)
