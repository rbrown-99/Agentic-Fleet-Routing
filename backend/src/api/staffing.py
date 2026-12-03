"""GET/PUT /api/staffing/{session_id}

Exposes the parsed Driver Schedule to the frontend so a dispatcher can:

  * Read the per-day driver / trailer counts and the combo-eligible
    store list the solver is using.
  * Tweak those values without re-uploading a workbook (Aaron's question
    on 2026-06-05: "Would it be better to upload a schedule like this or
    have a UI component to tell the agent our staffing and trailer
    availability?" — the answer is BOTH, this is the UI side).

Edits are session-scoped and live for the lifetime of the session. They
disappear when the session is rebuilt by a fresh /api/optimize. To
persist across sessions the dispatcher re-uploads the workbook.

Body for PUT mirrors DailyResourceProfile but only the
``max_doubles_*`` / ``max_singles_*`` / ``combo_eligible_stores`` fields
are writeable (slots are reference data from the workbook).
"""
from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass
from typing import Annotated, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .. import jobs, plan_events
from ..config import settings
from ..dc_profiles import profile_for_bundle
from ..models import ConstraintBundle, DailyResourceProfile
from ..solver import CostMatrixError, validate_routes
from ..solver.relay_solver import (
    LANES,
    apply_hos_relays,
    build_and_materialize_explicit_relays,
    clear_relay_artifacts,
)
from ..solver.routing_contract import finalize_scenario_result, save_result_scenario
from ..solver.vrp_solver import _pick_run_day
from ..solver.direct_doubles import (
    AREA_QUESTION,
    allocate_routes,
    apply_shared_areas,
    areas_phrase,
    available_drivers,
    policy_active,
    policy_groups,
)
from ..state import store

router = APIRouter(prefix="/api", tags=["staffing"])


def _relay_lane_meta() -> list[dict]:
    """The relay lanes the dispatcher staffs, with the break/hand-off yard.
    Drives the Daily Staffing "relay turns available" inputs."""
    return [
        {
            "lane": l.name.split(" relay")[0].strip(),
            "yard": l.yard_short,
            "exchange": l.meet_name,
            "break_sets_for_delivery": l.break_sets_for_delivery,
        }
        for l in LANES
    ]


def _relay_coverage(result) -> dict:
    """Count HOS-relay recommendations vs. how many are covered by the relay
    drivers currently entered, from the route flags on the stored result."""
    by_lane: dict[str, dict] = {}
    rec = app = execution_ready = artifact_blocked = 0
    for r in (result.routes if result is not None else []):
        if not getattr(r, "relay_recommended", False):
            continue
        rec += 1
        lane = r.relay_lane or "?"
        b = by_lane.setdefault(lane, {
            "recommended": 0,
            "applied": 0,
            "execution_ready": 0,
            "artifact_blocked": 0,
            "yard": r.relay_yard,
        })
        b["recommended"] += 1
        if getattr(r, "relay_applied", False):
            app += 1
            b["applied"] += 1
            if getattr(r, "relay_artifacts_ready", False):
                execution_ready += 1
                b["execution_ready"] += 1
            elif not getattr(r, "relay_capacity_assumed", False):
                artifact_blocked += 1
                b["artifact_blocked"] += 1
    return {
        "recommended": rec,
        "applied": app,
        "uncovered": rec - app,
        "execution_ready": execution_ready,
        "artifact_blocked": artifact_blocked,
        "by_lane": by_lane,
    }


def _effective_relay_turns(result, explicit_turns: dict | None) -> dict:
    """Return the values shown in Daily Staffing.

    Until the dispatcher enters an explicit limit, each lane shows the number
    of turns required by the current plan. That mirrors the base-plan ample
    coverage assumption instead of presenting a misleading zero capacity.
    """
    if explicit_turns is not None:
        return {
            lane["lane"]: explicit_turns.get(
                lane["lane"], explicit_turns.get(lane["yard"], 0),
            )
            for lane in _relay_lane_meta()
        }
    coverage = _relay_coverage(result)
    return {
        lane["lane"]: int(
            coverage["by_lane"].get(lane["lane"], {}).get("recommended", 0)
        )
        for lane in _relay_lane_meta()
    }


class DailyProfilePatch(BaseModel):
    """Subset of DailyResourceProfile that the dispatcher can edit live."""
    day_of_week: str
    max_doubles_fresh:   Optional[int] = Field(default=None, ge=0)
    max_singles_fresh:   Optional[int] = Field(default=None, ge=0)
    max_doubles_frozen:  Optional[int] = Field(default=None, ge=0)
    max_singles_frozen:  Optional[int] = Field(default=None, ge=0)
    max_doubles_grocery: Optional[int] = Field(default=None, ge=0)
    max_singles_grocery: Optional[int] = Field(default=None, ge=0)
    combo_eligible_stores: Optional[list[str]] = None


class StaffingPatch(BaseModel):
    """PUT body: list of DailyProfilePatch by day code."""
    profiles: list[DailyProfilePatch] = Field(default_factory=list)
    revalidate: bool = True
    plan_day_of_week: Optional[str] = None
    # Relay turns available this session, keyed by lane label ("Boise Valley"
    # / "Montana") or yard short name ("Sundries" / "Butte"). The field name
    # stays backward-compatible, but values are HOS-qualified runs rather than
    # driver headcount: one driver may contribute multiple turns. When present,
    # the HOS-relay assignment is re-applied so covered routes flip from a
    # layover to a relay.
    relay_drivers: Optional[dict[str, int]] = None
    # Available doubles sets by break yard and exact configuration. Once
    # supplied, this snapshot is a hard release constraint for the session.
    yard_equipment: Optional[dict[str, dict[str, int]]] = None
    direct_doubles_enabled: bool | None = None
    # The blocking route re-plans with the standard search unless this says "thorough"; /async repeats the plan's own.
    search_effort: Optional[str] = None
    direct_doubles_drivers: dict[str, Annotated[int, Field(ge=0, strict=True)]] | None = None
    # Outside Carrier (OC) sleeper-cab doubles drivers by area (capped at 48/28 / 76' into Montana; SLC-R35).
    direct_doubles_oc_drivers: dict[str, Annotated[int, Field(ge=0, strict=True)]] | None = None
    # One pool of areas that may share a set of direct doubles; [] turns sharing off, and absent leaves it as it is.
    # Off by default: Acme has not said which areas may share, so this is the router's choice.
    direct_doubles_shared_areas: list[str] | None = None

    @field_validator("relay_drivers")
    @classmethod
    def supported_relay_bases(cls, values: dict[str, int] | None) -> dict[str, int] | None:
        if values is None:
            return values
        supported = {
            key for lane in _relay_lane_meta() for key in (lane["lane"], lane["yard"])
        }
        if set(values) - supported:
            raise ValueError(
                "Relay capacity is supported only for Boise Valley/Sundries and "
                "Montana/Butte. Bliss and Idaho Falls are exchange points, not delivery bases."
            )
        return values


def _profile_to_dict(p: DailyResourceProfile) -> dict:
    return {
        "day_of_week":           p.day_of_week,
        "max_doubles_fresh":     p.max_doubles_fresh,
        "max_singles_fresh":     p.max_singles_fresh,
        "max_doubles_frozen":    p.max_doubles_frozen,
        "max_singles_frozen":    p.max_singles_frozen,
        "max_doubles_grocery":   p.max_doubles_grocery,
        "max_singles_grocery":   p.max_singles_grocery,
        "combo_eligible_stores": list(p.combo_eligible_stores),
        "slot_count":            len(p.slots),
    }


def _direct_doubles_state(sess: dict) -> dict:
    from ..solver.direct_doubles import available_oc_drivers

    bundle = sess["bundle"]
    # Each area's own stores, whether or not the router has areas sharing a set.
    groups = policy_groups(bundle)
    manual = getattr(bundle, "direct_doubles_drivers", None)
    manual_oc = getattr(bundle, "direct_doubles_oc_drivers", None)
    enabled = getattr(bundle, "direct_doubles_enabled", False)
    run_day = _pick_run_day(sess.get("orders") or [])
    result = sess.get("result")
    routes = result.routes if result is not None else []
    assignments, available, source = allocate_routes(
        routes, {loc.location_code: loc for loc in sess["locations"]}, bundle, run_day,
    )
    day_cab_available, _ = available_drivers(
        bundle.model_copy(update={"direct_doubles_enabled": True}) if not enabled else bundle,
        run_day, simulated_limit=len(routes),
    )
    oc_available = available_oc_drivers(
        bundle.model_copy(update={"direct_doubles_enabled": True}) if not enabled else bundle,
        run_day,
    )
    used = Counter(assignments.values())
    defaults = sess.get("staffing_defaults") or {}
    best_case = bool(defaults.get("applied"))
    if source == "manual" and best_case and manual == defaults.get("direct_doubles_drivers") and not manual_oc:
        source = "best_case"
    relay_turns = sess.get("relay_drivers")
    return {
        "direct_doubles_enabled": enabled,
        "direct_doubles_drivers": (
            {area: manual.get(area, 0) for area in day_cab_available}
            if manual is not None else day_cab_available
        ),
        "direct_doubles_oc_drivers": (
            {area: manual_oc.get(area, 0) for area in groups}
            if manual_oc is not None else oc_available
        ),
        "direct_doubles_source": source,
        "direct_doubles_capacity_assumed": source == "simulated_nonbinding",
        "relay_turns_source": (
            "simulated" if relay_turns is None
            else "best_case" if best_case and relay_turns == defaults.get("relay_turns")
            else "manual"
        ),
        "staffing_defaults": defaults or None,
        "direct_doubles_assignments": {
            routes[index].route_id: area for index, area in assignments.items()
        },
        "direct_doubles_areas": [
            {"area": area, "store_count": len(codes), "assigned": used[area]}
            for area, codes in groups.items()
        ],
        "direct_doubles_shared_areas": list(getattr(bundle, "direct_doubles_shared_areas", None) or []),
        "store_groups_source": getattr(bundle, "store_groups_source", None),
        "store_groups_sha256": getattr(bundle, "store_groups_sha256", None),
        "store_groups_policy_version": getattr(bundle, "store_groups_policy_version", None),
        "store_groups_source_date": getattr(bundle, "store_groups_source_date", None),
    }


_STAFFING_SOURCE_TEXT = {
    "manual": "entered in Daily Staffing",
    "best_case": "best case from the Driver Schedule",
    "area_schedule": "from the Driver Schedule's area slots",
    "unavailable": "none available",
    "disabled": "direct doubles off",
}


def _planning_inputs(sess: dict) -> list[dict]:
    """Each staffing input a plan was made with: its label, its text, and whether it is still Acme's best case.

    The Routed Order Summary Legacy Router produces says nothing about drivers, and neither did the manifest, so a
    reader comparing two plans could not tell whether they were planned with the same relay turns and doubles
    drivers (the SLC board of Nov 6 planned 28 routes in one run and 31 in another, and the manifests could
    not say why). Only DCs that stage drivers by schedule have these inputs; for the others this is empty.
    Doubles are the best case only while direct doubles are on: with them off the plan used no doubles drivers.
    Areas the router lets share a set are a third input, listed only while a pool is on.
    """
    bundle = sess.get("bundle")
    if bundle is None or not profile_for_bundle(bundle).features.driver_schedule_upload:
        return []
    state = _direct_doubles_state(sess)
    turns = _effective_relay_turns(sess.get("result"), sess.get("relay_drivers"))
    turn_text = ", ".join(f"{lane} {count}" for lane, count in turns.items())
    relay_source = state["relay_turns_source"]
    if relay_source == "simulated":
        relay = f"{turn_text} (not limited: relay availability is simulated, so these are the turns the plan used)"
    else:
        relay = f"{turn_text} ({_STAFFING_SOURCE_TEXT.get(relay_source, relay_source)})"
    source = state["direct_doubles_source"]
    if not state["direct_doubles_enabled"]:
        doubles = "none planned (direct doubles are off)"
    elif state["direct_doubles_capacity_assumed"]:
        doubles = "not limited: availability is simulated"
    else:
        counts = ", ".join(f"{area} {count}" for area, count in state["direct_doubles_drivers"].items())
        doubles = f"{counts or 'no areas'} ({_STAFFING_SOURCE_TEXT.get(source, source)})"
    inputs = [
        {"label": "Relay turns", "text": relay, "best_case": relay_source == "best_case"},
        {
            "label": "Direct-doubles drivers", "text": doubles,
            "best_case": bool(state["direct_doubles_enabled"]) and source == "best_case",
        },
    ]
    if state["direct_doubles_shared_areas"] and state["direct_doubles_enabled"]:
        inputs.append({
            "label": "Areas sharing a set",
            "text": f"{areas_phrase(state['direct_doubles_shared_areas'])} (the router's choice; {AREA_QUESTION} is open)",
            "best_case": False,
        })
    return inputs


def planning_input_lines(sess: dict) -> list[tuple[str, str]]:
    """The staffing a plan was made with, as label and text for an export's summary."""
    return [(item["label"], item["text"]) for item in _planning_inputs(sess)]


def staffing_basis(sess: dict) -> dict | None:
    """The staffing a plan was made with, and which of it is still Acme's best case.

    ``lines`` are ``planning_input_lines`` with a ``best_case`` flag on each, and ``best_case`` is true when either is.
    A comparison with Legacy Router reads this to say which drivers the plan assumed, because Acme asked for a past
    day to be judged against the drivers it actually had. None for a DC that does not stage
    drivers.
    """
    inputs = _planning_inputs(sess)
    if not inputs:
        return None
    return {"lines": inputs, "best_case": any(item["best_case"] for item in inputs)}


@router.get("/staffing/{session_id}")
async def get_staffing(session_id: str):
    """Return the session's daily profiles + the fleet-wide reference
    data from `Store Trailer Restrictions` (singles allow-list, combos).
    """
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    bundle = sess["bundle"]
    plan_day = _pick_run_day(sess.get("orders") or [])
    return {
        **_direct_doubles_state(sess),
        "session_id": session_id,
        "profiles": [_profile_to_dict(p) for p in bundle.daily_profiles],
        "available_trailer_sizes_ft": list(bundle.available_trailer_sizes_ft),
        "allowed_lcv_combos":         list(bundle.allowed_lcv_combos),
        "store_restrictions": [
            {
                "store_code":             r.store_code,
                "state":                  r.state,
                "max_single_trailer_ft":  r.max_single_trailer_ft,
                "max_lcv_relay_ft":       r.max_lcv_relay_ft,
                "max_lcv_dsd_ft":         r.max_lcv_dsd_ft,
            }
            for r in bundle.store_restrictions
        ],
        "combo_eligible_count": sum(1 for l in sess["locations"] if l.combo_eligible),
        "plan_day_of_week": plan_day,
        "relay_lanes": _relay_lane_meta(),
        "relay_drivers": _effective_relay_turns(
            sess.get("result"), sess.get("relay_drivers"),
        ),
        "relay_capacity_assumed": sess.get("relay_drivers") is None,
        "relay_policy_notice": (
            "This saved plan uses an earlier relay policy. Re-optimize before release; "
            "Butte loads stay intact, and Bliss/Idaho Falls are exchange points only."
            if (
                sess.get("result") is not None
                and sess["result"].relay_policy_findings()
            ) else None
        ),
        "relay_coverage": _relay_coverage(sess.get("result")),
        "yard_equipment": sess.get("yard_equipment"),
        "yard_equipment_explicit": sess.get("yard_equipment") is not None,
    }


@router.put("/staffing/{session_id}")
async def put_staffing(session_id: str, body: StaffingPatch):
    """Apply a patch to the session's daily profiles, then optionally
    re-run validation so the dispatcher sees fresh DAILY_CAPACITY_EXCEEDED
    findings without a full re-solve.

    A re-plan inside this request runs the standard search unless the body
    says ``search_effort`` (the caller waits on it, inside the front door's ~45 s).
    """
    return await _put_staffing(session_id, body, "standard")


@router.put("/staffing/{session_id}/async")
async def put_staffing_async(session_id: str, body: StaffingPatch):
    """The same patch as a background job, so a re-plan has no ~45 s limit; poll ``/api/optimize/jobs/{id}``.

    A re-plan repeats the plan's own search (Thorough on the pilot) unless the body says ``search_effort``.
    """
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    _require_staffing_applies(sess)
    from .optimize import resolve_effort, session_effort
    default_effort = session_effort(sess)
    resolve_effort(body.search_effort, default_effort)
    # A pool the session cannot take is refused here, so the caller is told at once and no job is started for it.
    _checked_shared_areas(sess["bundle"], body.direct_doubles_shared_areas)
    job_id = jobs.start_background(session_id, lambda: _put_staffing(session_id, body, default_effort), name="staffing")
    return JSONResponse(jobs.accepted(job_id, session_id), status_code=202)


def _require_staffing_applies(sess: dict) -> None:
    profile = profile_for_bundle(sess["bundle"])
    if not profile.features.driver_schedule_upload:
        raise HTTPException(
            422,
            f"Daily staffing (Driver Schedule, relay turns and direct doubles) does not "
            f"apply to {profile.label}; its dispatch sequence is reference only.",
        )


def _checked_shared_areas(bundle: ConstraintBundle, areas: list[str] | None) -> list[str] | None:
    """The pool of areas to let share a set, or a 422 that says what is wrong with it.

    None (absent) leaves sharing as it is and an empty list turns it off; a pool is two or more known areas, each named
    once.
    """
    if areas is None:
        return None
    unknown = sorted(set(areas) - set(getattr(bundle, "direct_doubles_groups", {})))
    if unknown:
        raise HTTPException(422, "Unknown direct-doubles areas: " + ", ".join(unknown))
    repeated = sorted(area for area, count in Counter(areas).items() if count > 1)
    if repeated:
        raise HTTPException(422, "Each area may be named only once; repeated: " + ", ".join(repeated))
    if len(areas) == 1:
        raise HTTPException(422, "Name at least two areas that may share a set, or none to turn sharing off")
    return sorted(areas)


# The bundle fields a staffing edit writes. No edit writes them into the saved scenario, so its copy is as old as the
# plan's last solve and a re-plan takes them from the session. (The areas sharing a set are written through
# ``apply_shared_areas``, which merges them into the scenario's own policy lists.)
_STAFFING_FIELDS = (
    "daily_profiles", "direct_doubles_enabled", "direct_doubles_drivers",
    "direct_doubles_oc_drivers", "direct_doubles_capacity_assumed", "relay_drivers",
)
# reoptimize.py starts every note it adds to a what-if plan with this.
_WHAT_IF_NOTE = "What-if:"


@dataclass
class _PlanInputs:
    orders: list
    locations: list
    bundle: ConstraintBundle
    rejected_orders: list | None
    context: dict | None
    options: dict

    def solver_options(self) -> dict:
        return {
            "capacity_relaxation_pct": float(self.options.get("capacity_relaxation_pct", 0.0) or 0.0),
            "window_slack_minutes": int(self.options.get("window_slack_minutes", 0) or 0),
            "weather_overrides": self.options.get("weather_overrides") or {},
            "priority_first": self.options.get("priority_first") or [],
        }


def _plan_inputs(sess: dict, bundle: ConstraintBundle) -> _PlanInputs:
    """What the plan on screen was solved from, with the staffing in ``bundle`` (this request's edits) on top.

    A what-if re-optimize replaces the plan, its cost matrix and its saved scenario with the reduced ones, but leaves the
    session's own orders and locations as the whole board; a re-plan from those asks the reduced matrix about the stores
    the what-if removed. The saved scenario is also what the freight reconciliation holds the plan to. A session with no
    saved scenario was solved from its own lists.
    """
    saved = sess.get("result_scenario")
    orders = sess.get("orders") or []
    if not saved:
        return _PlanInputs(
            orders, sess["locations"], bundle, sess.get("rejected_orders"), sess.get("input_context"), {},
        )
    plan_bundle = bundle
    if saved.get("bundle") is not None:
        plan_bundle = saved["bundle"].model_copy(deep=True)
        for field in _STAFFING_FIELDS:
            setattr(plan_bundle, field, copy.deepcopy(getattr(bundle, field)))
        apply_shared_areas(plan_bundle, getattr(bundle, "direct_doubles_shared_areas", None))
    # The session's own location objects, which carry this request's combo flags, narrowed to the saved scenario's stores.
    locations = sess["locations"]
    if saved.get("locations") is not None:
        kept = {location.location_code for location in saved["locations"]}
        locations = [location for location in locations if location.location_code in kept]
    return _PlanInputs(
        list(saved.get("orders", orders)),
        locations,
        plan_bundle,
        list(saved.get("rejected_orders", sess.get("rejected_orders") or [])),
        saved.get("context") or sess.get("input_context"),
        dict(saved.get("options") or {}),
    )


async def _put_staffing(session_id: str, body: StaffingPatch, default_effort: str) -> dict:
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    _require_staffing_applies(sess)
    from .optimize import note_standard_resolve, resolve_effort
    effort = resolve_effort(body.search_effort, default_effort)
    sess = {**sess, "bundle": sess["bundle"].model_copy(deep=True),
            "locations": [loc.model_copy(deep=True) for loc in sess["locations"]]}
    bundle = sess["bundle"]
    shared_areas = _checked_shared_areas(bundle, body.direct_doubles_shared_areas)
    direct_changed = (
        body.direct_doubles_enabled is not None
        or body.direct_doubles_drivers is not None
        or body.direct_doubles_oc_drivers is not None
        or shared_areas is not None
    )
    if body.direct_doubles_drivers is not None:
        unknown = set(body.direct_doubles_drivers) - set(getattr(bundle, "direct_doubles_groups", {}))
        if unknown:
            raise HTTPException(422, "Unknown direct-doubles areas: " + ", ".join(sorted(unknown)))
        bundle.direct_doubles_drivers = dict(body.direct_doubles_drivers)
        bundle.direct_doubles_capacity_assumed = False
    if body.direct_doubles_oc_drivers is not None:
        unknown_oc = set(body.direct_doubles_oc_drivers) - set(getattr(bundle, "direct_doubles_groups", {}))
        if unknown_oc:
            raise HTTPException(422, "Unknown OC direct-doubles areas: " + ", ".join(sorted(unknown_oc)))
        bundle.direct_doubles_oc_drivers = dict(body.direct_doubles_oc_drivers)
        bundle.direct_doubles_capacity_assumed = False
    if shared_areas is not None:
        apply_shared_areas(bundle, shared_areas)
    if body.direct_doubles_enabled is not None:
        if body.direct_doubles_enabled and not getattr(bundle, "direct_doubles_groups", {}):
            raise HTTPException(422, "Upload the customer Store Groups workbook before enabling direct doubles")
        bundle.direct_doubles_enabled = body.direct_doubles_enabled
    replan = direct_changed or (policy_active(bundle) and (
        body.relay_drivers is not None or bool(body.profiles)
    ))
    if not bundle.daily_profiles and body.profiles:
        # First-time staffing: append new profiles directly.
        from ..models import DailyResourceProfile as DRP
        bundle.daily_profiles = [
            DRP(
                day_of_week=patch.day_of_week.strip().upper()[:3],
                max_doubles_fresh=patch.max_doubles_fresh or 0,
                max_singles_fresh=patch.max_singles_fresh or 0,
                max_doubles_frozen=patch.max_doubles_frozen or 0,
                max_singles_frozen=patch.max_singles_frozen or 0,
                max_doubles_grocery=patch.max_doubles_grocery or 0,
                max_singles_grocery=patch.max_singles_grocery or 0,
                combo_eligible_stores=list(patch.combo_eligible_stores or []),
            )
            for patch in body.profiles
        ]
    else:
        for patch in body.profiles:
            key = patch.day_of_week.strip().upper()[:3]
            existing = bundle.profile_for(key)
            if existing is None:
                continue
            for fld in (
                "max_doubles_fresh", "max_singles_fresh",
                "max_doubles_frozen", "max_singles_frozen",
                "max_doubles_grocery", "max_singles_grocery",
            ):
                v = getattr(patch, fld)
                if v is not None:
                    setattr(existing, fld, int(v))
            if patch.combo_eligible_stores is not None:
                existing.combo_eligible_stores = [str(s) for s in patch.combo_eligible_stores]

    # Recompute combo_eligible flags on Locations from the union of all days.
    all_combo: set[str] = set()
    for p in bundle.daily_profiles:
        for s in p.combo_eligible_stores:
            all_combo.add(str(s))
    for loc in sess["locations"]:
        loc.combo_eligible = loc.location_code in all_combo

    # Relay-turn availability. Persist the counts and
    # re-apply the HOS-relay assignment so covered routes flip to a relay.
    dirty = direct_changed
    if body.relay_drivers is not None:
        clean: dict[str, int] = {}
        for k, v in body.relay_drivers.items():
            try:
                clean[str(k)] = max(0, int(v))
            except (TypeError, ValueError):
                continue
        sess["relay_drivers"] = clean
        dirty = True
    bundle.relay_drivers = sess.get("relay_drivers")

    if body.yard_equipment is not None:
        clean_equipment: dict[str, dict[str, int]] = {}
        for yard, configs in body.yard_equipment.items():
            clean_configs: dict[str, int] = {}
            for config, count in (configs or {}).items():
                try:
                    clean_configs[str(config)] = max(0, int(count))
                except (TypeError, ValueError):
                    continue
            clean_equipment[str(yard)] = clean_configs
        sess["yard_equipment"] = clean_equipment
        dirty = True

    plan = _plan_inputs(sess, bundle)
    stored_result = sess.get("result")
    result = stored_result.model_copy(deep=True) if stored_result is not None else None
    relay_reapplied = False
    if replan and result is not None:
        from .optimize import relay_matrix_for_rating, run_scenario_with_effort
        if sess.get("cost_matrix") is None:
            raise HTTPException(409, "Re-optimize this session before changing area staffing; its routing matrix is unavailable")
        what_if_notes = [note for note in result.considerations if note.startswith(_WHAT_IF_NOTE)]
        finish_matrix = await relay_matrix_for_rating(sess, plan.locations, plan.bundle, effort)
        try:
            result, matrix = await run_in_threadpool(
                run_scenario_with_effort,
                plan.orders, plan.locations, plan.bundle, settings.solver_seconds,
                search_effort=effort,
                finish_relay_matrix=finish_matrix,
                matrix=sess["cost_matrix"],
                relay_drivers=sess.get("relay_drivers"),
                rejected_orders=plan.rejected_orders,
                scenario_context=plan.context,
                yard_equipment=sess.get("yard_equipment"),
                **plan.solver_options(),
            )
        except CostMatrixError as exc:
            raise HTTPException(503, f"Routing distance service unavailable: {exc}") from exc
        note_standard_resolve(result, sess, effort)
        # The re-plan is still of the what-if, so the plan still says so.
        result.considerations.extend(what_if_notes)
        sess["cost_matrix"] = matrix
        sess["paired_route_ids"] = set()
        sess.pop("relay_result", None)
        sess.pop("acknowledgements", None)
        dirty = True

    relay_update = result is not None and (
        body.revalidate or body.relay_drivers is not None or replan
    )
    plan_day = body.plan_day_of_week or _pick_run_day(plan.orders)
    if relay_update:
        # Relay flags decide which sets need an area doubles driver and which
        # relay-lane routes may lay over, so they must be final before
        # validation (the pipeline does the same).
        apply_hos_relays(
            result.routes, plan.locations, plan.bundle,
            relay_drivers=sess.get("relay_drivers"),
            paired_route_ids=sess.get("paired_route_ids") or set(),
            plan_day=plan_day,
        )

    if (body.revalidate or replan) and result is not None:
        findings = validate_routes(
            result.routes, plan.locations, plan.bundle,
            paired_route_ids=sess.get("paired_route_ids") or set(),
            plan_day_of_week=plan_day,
            matrix=sess.get("cost_matrix"),
            yard_equipment=sess.get("yard_equipment"),
        )
        finalize_scenario_result(result, sess, route_findings=findings)
        dirty = True

    # Apply relays after every validation so covered routes can replace the
    # obsolete solo-HOS/layover findings with HOS_RELAY_APPLIED. This must also
    # run for profile-only edits; validation rebuilt the finding list even when
    # relay capacity did not change.
    if relay_update:
        from .optimize import _apply_relays_and_note
        _apply_relays_and_note(
            result, plan.locations, plan.bundle,
            relay_drivers=sess.get("relay_drivers"),
            paired_route_ids=sess.get("paired_route_ids") or set(),
            plan_day=plan_day,
        )
        relay_reapplied = True
        dirty = True

        if sess.get("relay_drivers") is None:
            clear_relay_artifacts(result)
            sess.pop("relay_result", None)
        else:
            try:
                relay_result = await run_in_threadpool(
                    build_and_materialize_explicit_relays,
                    result,
                    plan.locations,
                    plan.bundle,
                    strict=settings.require_azure_maps,
                    base_matrix=sess.get("cost_matrix"),
                    relay_fixed_matrix=sess.get("relay_fixed_matrix"),
                )
            except CostMatrixError as e:
                raise HTTPException(
                    503, f"Routing distance service unavailable: {e}"
                )
            if relay_result is None:
                sess.pop("relay_result", None)
            else:
                sess["relay_result"] = relay_result

        finalize_scenario_result(result, sess)
        from .acknowledge import apply_acknowledgements
        apply_acknowledgements(result, sess.get("acknowledgements"))

    if dirty:
        if result is not None:
            sess["result"] = result
            if sess.get("result_scenario"):
                # The sweep and the fleet sensitivity solve the saved scenario, so it follows the plan's staffing.
                save_result_scenario(
                    sess, orders=plan.orders, locations=plan.locations, bundle=plan.bundle,
                    rejected_orders=plan.rejected_orders, context=plan.context, options=plan.options,
                )
        changed = {
            "profile_days": [patch.day_of_week.strip().upper()[:3] for patch in body.profiles],
            "relay_turns": sess.get("relay_drivers") if body.relay_drivers is not None else None,
            "yard_equipment": sess.get("yard_equipment") if body.yard_equipment is not None else None,
            "direct_doubles_enabled": body.direct_doubles_enabled,
            "direct_doubles_drivers": body.direct_doubles_drivers,
            "direct_doubles_oc_drivers": body.direct_doubles_oc_drivers,
        }
        changed = {key: value for key, value in changed.items() if value is not None and value != []}
        if shared_areas is not None:
            changed["direct_doubles_shared_areas"] = shared_areas  # an empty list records that sharing was turned off
        if changed:
            plan_events.record(
                session_id, plan_events.STAFFING_CHANGE,
                "Changed daily staffing: " + ", ".join(key.replace("_", " ") for key in changed),
                data={**changed, "replanned": bool(replan and result is not None), "search_effort": effort},
                sess=sess,
            )
        store.save(session_id, sess)

    include_result = result is not None and (relay_reapplied or body.revalidate)
    return {
        **_direct_doubles_state(sess),
        "session_id": session_id,
        "profiles": [_profile_to_dict(p) for p in bundle.daily_profiles],
        "combo_eligible_count": sum(1 for l in sess["locations"] if l.combo_eligible),
        "relay_drivers": _effective_relay_turns(result, sess.get("relay_drivers")),
        "relay_capacity_assumed": sess.get("relay_drivers") is None,
        "relay_coverage": _relay_coverage(result),
        "yard_equipment": sess.get("yard_equipment"),
        "yard_equipment_explicit": sess.get("yard_equipment") is not None,
        "revalidated": (body.revalidate or replan) and result is not None,
        "reoptimized": replan and result is not None,
        "result": result.model_dump() if include_result else None,
    }
