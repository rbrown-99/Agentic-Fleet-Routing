from __future__ import annotations

import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from ..models import JurisdictionRule, JurisdictionRuleCatalog


CATALOG_PATH = Path(__file__).with_name("jurisdiction_rules.json")


@lru_cache(maxsize=1)
def load_default_jurisdiction_catalog() -> JurisdictionRuleCatalog:
    return JurisdictionRuleCatalog.model_validate_json(
        CATALOG_PATH.read_text(encoding="utf-8")
    )


def trailer_shape_and_length(trailer_config: str) -> tuple[str, int]:
    lengths = [
        int(value)
        for value in re.findall(r"\d+", trailer_config or "")
        if 10 <= int(value) <= 100
    ]
    if len(lengths) >= 2:
        return "DOUBLE", sum(lengths)
    return "SINGLE", lengths[0] if lengths else 0


def _season_is_active(rule: JurisdictionRule, active_on: date) -> bool:
    if not rule.seasonal_start or not rule.seasonal_end:
        return True
    start = tuple(int(value) for value in rule.seasonal_start.split("-"))
    end = tuple(int(value) for value in rule.seasonal_end.split("-"))
    current = (active_on.month, active_on.day)
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def applicable_jurisdiction_rules(
    catalog: JurisdictionRuleCatalog,
    jurisdiction: str,
    trailer_config: str,
    *,
    plan_date: date | None = None,
) -> list[JurisdictionRule]:
    profile = catalog.jurisdictions.get(jurisdiction.upper())
    if profile is None:
        return []
    shape, _ = trailer_shape_and_length(trailer_config)
    active_on = plan_date or date.today()
    out: list[JurisdictionRule] = []
    for rule in profile.rules:
        if rule.trailer_configs and trailer_config not in rule.trailer_configs:
            continue
        if "ALL" not in rule.vehicle_shapes and shape not in rule.vehicle_shapes:
            continue
        if rule.effective_on and active_on < rule.effective_on:
            continue
        if rule.expires_on and active_on > rule.expires_on:
            continue
        if not _season_is_active(rule, active_on):
            continue
        out.append(rule)
    return out


def permit_rule_is_triggered(rule: JurisdictionRule, trailer_config: str) -> bool:
    shape, total_length = trailer_shape_and_length(trailer_config)
    if rule.enforcement != "PERMIT_REQUIRED":
        return False
    if rule.trigger == "DOUBLE_COMBINATION":
        return shape == "DOUBLE"
    if rule.trigger == "COMBINED_TRAILER_LENGTH_EXCEEDS":
        return (
            shape == "DOUBLE"
            and rule.max_combined_trailer_length_ft is not None
            and total_length > rule.max_combined_trailer_length_ft
        )
    return False