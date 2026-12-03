"""SLC trailer ratings (Acme: October 15 and November 16, 2026).

Acme answered the question about three-axle trailers in fleet operating policy: "We should
strike the 53 tri axle from the record. We don't have that many of them around
anymore in SLC. Let's have our final answer be all 53's are two axle and can go up to
42,000." The reference workbook rates a 53' at 41,000 lb and lists a 53' X 3 at
46,500 lb; the legacy router's Routed Order Summary says "53" for both. This policy takes
the 53' X 3 out of the session's equipment and rates every 53' single at 42,000
lb, which the workbook's own State Combo table already allows in Colorado,
Montana, Wyoming, Utah, Idaho and Nevada.

in fleet operating policy Acme added that a 48', 45' and 40' single may each carry
42,000 lb, and that a 40/28 set (a tandem axle dolly) carries 34,000 lb on the 40'
lead and 27,000 on the 28' pup, 61,000 lb in all. The reference workbook lists no
40/28, so the policy adds that set to the session's equipment, modelled on the
48/28 and at the weight Acme gave; its cube comes from the cube chart.

The 48' X 3 stays (still closed to Colorado) and every other trailer and
set keeps its weight, until Acme says otherwise.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache

from ..models.constraint import CubeDegradation
from .butte_corridors import _asset_path

TRAILER_RATINGS_ASSET = "store_groups/slc-trailer-ratings-2026-11-17.json"


@dataclass(frozen=True)
class AddedSet:
    """A set the reference workbook lacks, copied from one it lists and given its own weight."""

    trailer_config: str
    like: str
    description: str
    max_weight_lbs: float


@dataclass(frozen=True)
class TrailerRatingsPolicy:
    policy_version: str
    source: str
    remove: tuple[str, ...]
    weights: dict[str, float]
    add_sets: tuple[AddedSet, ...] = ()


def parse_trailer_ratings(raw: dict) -> TrailerRatingsPolicy:
    remove = tuple(str(config).strip() for config in raw.get("remove") or [])
    weights = {
        str(config).strip(): float(weight)
        for config, weight in (raw.get("weights") or {}).items()
    }
    add_sets = tuple(
        AddedSet(
            trailer_config=str(item["trailer_config"]).strip(),
            like=str(item["like"]).strip(),
            description=str(item.get("description") or "").strip(),
            max_weight_lbs=float(item["max_weight_lbs"]),
        )
        for item in raw.get("add_sets") or []
    )
    if not remove and not weights and not add_sets:
        raise ValueError("trailer ratings policy removes no trailer, sets no weight and adds no set")
    if len(set(remove)) != len(remove) or set(remove) & set(weights):
        raise ValueError("trailer ratings policy names a trailer twice")
    if any(not 1_000 <= weight <= 100_000 for weight in weights.values()):
        raise ValueError("trailer ratings policy weights must be between 1,000 and 100,000 lb")
    added = [item.trailer_config for item in add_sets]
    if len(set(added)) != len(added) or set(added) & (set(remove) | set(weights)):
        raise ValueError("trailer ratings policy names an added set twice")
    if any(not 1_000 <= item.max_weight_lbs <= 100_000 or not item.like for item in add_sets):
        raise ValueError("an added set needs a trailer to copy and a weight between 1,000 and 100,000 lb")
    return TrailerRatingsPolicy(
        policy_version=str(raw.get("policy_version") or "unversioned"),
        source=str(raw.get("source") or ""),
        remove=remove,
        weights=weights,
        add_sets=add_sets,
    )


@lru_cache(maxsize=1)
def trailer_ratings_policy() -> TrailerRatingsPolicy | None:
    path = _asset_path(TRAILER_RATINGS_ASSET)
    if path is None:
        return None
    return parse_trailer_ratings(json.loads(path.read_text(encoding="utf-8")))


def apply_trailer_ratings(bundle) -> dict:
    """Strike the removed trailers, set the new weights and add the sets the workbook lacks. Idempotent.

    Every table keyed by a struck trailer goes with it, so no later step can
    price or choose it. A session made before the answer keeps the reference
    workbook's ratings until its board is parsed again.
    """
    policy = trailer_ratings_policy()
    summary: dict = {"removed": [], "weights_set": {}, "sets_added": []}
    if policy is None:
        return summary
    struck = set(policy.remove)
    summary["removed"] = [t.trailer_config for t in bundle.trailer_types if t.trailer_config in struck]
    bundle.trailer_types = [t for t in bundle.trailer_types if t.trailer_config not in struck]
    bundle.cube_degradation = [d for d in bundle.cube_degradation if d.trailer_config not in struck]
    bundle.temp_compat_groups = [g for g in bundle.temp_compat_groups if g.trailer_config not in struck]
    bundle.road_restrictions = [r for r in bundle.road_restrictions if r.trailer_config not in struck]
    for config, weight in policy.weights.items():
        trailer = bundle.trailer(config)
        if trailer is not None:
            trailer.max_weight_lbs = weight
            summary["weights_set"][config] = weight
    for added in policy.add_sets:
        model = bundle.trailer(added.like)
        if bundle.trailer(added.trailer_config) is not None or model is None:
            continue
        bundle.trailer_types.append(model.model_copy(update={
            "trailer_config": added.trailer_config,
            "description": added.description or added.trailer_config,
            "max_weight_lbs": added.max_weight_lbs,
        }))
        degradation = bundle.degradation_for(added.like)
        if degradation is not None:
            bundle.cube_degradation.append(CubeDegradation(
                trailer_config=added.trailer_config, cube_by_stops=dict(degradation.cube_by_stops),
            ))
        summary["sets_added"].append(added.trailer_config)
    bundle.trailer_ratings_version = policy.policy_version
    bundle.trailer_ratings_source = policy.source
    summary["version"] = policy.policy_version
    return summary
