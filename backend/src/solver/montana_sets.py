"""Sets of 40s in Montana.

Acme's answer: fourteen Montana stores take 48/28 sets only. Every other
Montana store can take a set of 40s, which is broken at a staging point two
miles off the freeway so each trailer goes into town on its own, so the
reference workbook's 2-mile rule for the Montana 40/40 is lifted for them.

At parse time the listed stores get a 76-foot cap for sets (no 40/40), and the
reference workbook's Montana INTERSTATE_ONLY rows for sets become plain weight
limits. The configurations lifted are kept on the bundle: such a set still
drives the freeway between stores, so it goes back through Butte between
corridors (solver.butte_corridors). Each staging point it breaks at adds
the time of three breaks: 20 minutes each,
charged once for the stores of one town it delivers in a row.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

from .butte_corridors import _asset_path
from .constraint_encoder import trailer_lengths_ft

MONTANA_SETS_ASSET = "store_groups/slc-montana-sets-2026-10-06.json"
MONTANA_STAGING_ASSET = "store_groups/slc-montana-staging-2026-10-09.json"
DIRECT_MONTANA_40_40_ENABLED = True


@dataclass(frozen=True)
class MontanaSetPolicy:
    policy_version: str
    state: str
    max_set_length_ft: int
    no_sets_of_40s: frozenset[str]


@dataclass(frozen=True)
class MontanaStagingPolicy:
    policy_version: str
    minutes_per_break: float
    breaks_per_staging: int
    # Store -> town: the stores of one town a set delivers in a row share one
    # staging point and one set of breaks (provisional).
    towns: dict[str, str]

    @property
    def minutes_per_staging(self) -> float:
        return self.minutes_per_break * self.breaks_per_staging


def parse_montana_staging_policy(raw: dict) -> MontanaStagingPolicy:
    minutes = float(raw.get("minutes_per_break") or 0)
    breaks = raw.get("breaks_per_staging")
    if not 0 < minutes <= 120 or not isinstance(breaks, int) or isinstance(breaks, bool) or not 1 <= breaks <= 6:
        raise ValueError(
            "Montana staging policy needs minutes per break up to 120 and 1 to 6 breaks a staging"
        )
    towns: dict[str, str] = {}
    for town, codes in (raw.get("towns") or {}).items():
        for code in codes:
            code = str(code).strip()
            if code in towns:
                raise ValueError(f"Montana staging policy puts store {code} in two towns")
            towns[code] = str(town)
    return MontanaStagingPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        minutes_per_break=minutes,
        breaks_per_staging=breaks,
        towns=towns,
    )


@lru_cache(maxsize=1)
def montana_staging_policy() -> MontanaStagingPolicy | None:
    path = _asset_path(MONTANA_STAGING_ASSET)
    if path is None:
        return None
    return parse_montana_staging_policy(json.loads(path.read_text(encoding="utf-8")))


def parse_montana_set_policy(raw: dict) -> MontanaSetPolicy:
    codes = [str(code).strip() for code in raw.get("no_sets_of_40s") or []]
    if not codes or len(codes) != len(set(codes)):
        raise ValueError("Montana set policy needs a list of distinct store codes")
    cap = int(raw.get("max_set_length_ft") or 0)
    if not 56 <= cap < 80:
        raise ValueError("Montana set policy cap must allow a 48/28 and bar a 40/40")
    return MontanaSetPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        state=str(raw.get("state") or "MT").upper(),
        max_set_length_ft=cap,
        no_sets_of_40s=frozenset(codes),
    )


@lru_cache(maxsize=1)
def montana_set_policy() -> MontanaSetPolicy | None:
    path = _asset_path(MONTANA_SETS_ASSET)
    if path is None:
        return None
    return parse_montana_set_policy(json.loads(path.read_text(encoding="utf-8")))


def apply_montana_set_policy(locations: Iterable, bundle) -> dict:
    """Apply the SLC-R35 answer to the session's stores and road rules.

    Idempotent: a store already capped keeps its cap, and a lifted rule stays
    lifted, so re-applying add-ons to a session changes nothing.
    """
    policy = montana_set_policy()
    summary = {"stores_capped": 0, "stores_dsd_40_40_enabled": 0, "rules_lifted": []}
    if policy is None:
        return summary
    for location in locations:
        if location.state != policy.state:
            continue
        if location.location_code not in policy.no_sets_of_40s:
            # Operating policy: Acme day-cab doubles drivers can take 40/40 (80') direct to
            # Montana stores that accommodate sets of 40s; only Outside Carrier sleeper cabs are capped at 48/28 (76').
            if (
                DIRECT_MONTANA_40_40_ENABLED
                and location.has_store_trailer_restriction()
                and location.max_lcv_relay_ft is not None
                and location.max_lcv_relay_ft >= 80
                and location.max_lcv_dsd_ft is not None
                and location.max_lcv_dsd_ft < 80
            ):
                location.max_lcv_dsd_ft = 80
                summary["stores_dsd_40_40_enabled"] += 1
            continue
        cap = policy.max_set_length_ft
        if location.has_store_trailer_restriction():
            # None on a known restriction means no set at all; keep it.
            location.max_lcv_relay_ft = (
                None if location.max_lcv_relay_ft is None else min(location.max_lcv_relay_ft, cap)
            )
            location.max_lcv_dsd_ft = (
                None if location.max_lcv_dsd_ft is None else min(location.max_lcv_dsd_ft, cap)
            )
        else:
            location.max_lcv_relay_ft = cap
            location.max_lcv_dsd_ft = cap
            location.store_trailer_restriction_known = True
        summary["stores_capped"] += 1
    staging = list(getattr(bundle, "montana_staging_configs", None) or [])
    for index, rule in enumerate(bundle.road_restrictions):
        if (
            rule.state == policy.state
            and rule.restriction_type == "INTERSTATE_ONLY"
            and trailer_lengths_ft(rule.trailer_config)[1]
        ):
            bundle.road_restrictions[index] = rule.model_copy(update={
                "restriction_type": "WEIGHT_LIMIT",
                "max_off_interstate_miles": None,
                "restriction_detail": (
                    f"{rule.trailer_config} in {rule.state}: breaks at staging points two "
                    "miles off the freeway, then each trailer goes into town (Acme "
                    "2026-10-06)"
                    + (f"; max weight {int(rule.max_weight_lbs):,} lbs" if rule.max_weight_lbs else "")
                ),
            })
            if rule.trailer_config not in staging:
                staging.append(rule.trailer_config)
            summary["rules_lifted"].append(rule.trailer_config)
    bundle.montana_staging_configs = staging
    bundle.montana_sets_version = policy.policy_version
    staging_policy = montana_staging_policy()
    if staging_policy is not None and staging:
        bundle.montana_staging_break_minutes = staging_policy.minutes_per_staging
        bundle.montana_staging_towns = dict(staging_policy.towns)
        bundle.montana_staging_version = staging_policy.policy_version
        summary["staging_minutes"] = staging_policy.minutes_per_staging
    return summary
