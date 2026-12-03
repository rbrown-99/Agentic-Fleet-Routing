from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


RuleEnforcement = Literal[
    "HARD",
    "PERMIT_REQUIRED",
    "LIVE_CHECK_REQUIRED",
    "WARNING",
    "INFO",
    "UNCONFIRMED",
]
RuleTrigger = Literal[
    "ALWAYS",
    "DOUBLE_COMBINATION",
    "COMBINED_TRAILER_LENGTH_EXCEEDS",
    "GROSS_WEIGHT_EXCEEDS",
    "ROAD_SEGMENT",
]
VehicleShape = Literal["ALL", "SINGLE", "DOUBLE", "LCV"]


class JurisdictionRuleSource(BaseModel):
    source_id: str
    authority: str
    title: str
    url: str
    accessed_on: date
    published_on: date | None = None
    notes: str | None = None


class FederalHosRules(BaseModel):
    property_driver_off_duty_hours: float
    property_driver_driving_limit_hours: float
    property_driver_on_duty_window_hours: float
    break_after_driving_hours: float
    break_duration_minutes: int
    cycle_7_day_hours: float
    cycle_8_day_hours: float
    restart_hours: float
    sleeper_split_minimum_hours: list[float]
    sleeper_split_total_hours: float
    adverse_condition_extension_hours: float
    short_haul_radius_air_miles: float
    source_ids: list[str]


class FederalSizeWeightRules(BaseModel):
    interstate_max_gross_weight_lbs: int
    interstate_max_single_axle_lbs: int
    interstate_max_tandem_axle_lbs: int
    national_network_width_ft: float
    national_network_min_single_semitrailer_ft: float
    national_network_min_twin_trailer_ft: float
    bridge_formula_required: bool = True
    federal_height_limit_ft: float | None = None
    source_ids: list[str]


class JurisdictionRule(BaseModel):
    rule_id: str
    category: Literal["WEIGHT", "DIMENSION", "NETWORK", "PERMIT", "SEASONAL"]
    enforcement: RuleEnforcement
    trigger: RuleTrigger = "ALWAYS"
    vehicle_shapes: list[VehicleShape] = Field(default_factory=lambda: ["ALL"])
    trailer_configs: list[str] = Field(default_factory=list)
    network_scope: str | None = None
    max_gross_weight_lbs: int | None = Field(default=None, gt=0)
    max_single_axle_lbs: int | None = Field(default=None, gt=0)
    max_tandem_axle_lbs: int | None = Field(default=None, gt=0)
    max_height_ft: float | None = Field(default=None, gt=0)
    max_width_ft: float | None = Field(default=None, gt=0)
    max_trailer_length_ft: float | None = Field(default=None, gt=0)
    max_combined_trailer_length_ft: float | None = Field(default=None, gt=0)
    max_off_interstate_miles: float | None = Field(default=None, ge=0)
    road_ids: list[str] = Field(default_factory=list)
    seasonal_start: str | None = None
    seasonal_end: str | None = None
    effective_on: date | None = None
    expires_on: date | None = None
    requires_permit: bool = False
    description: str
    source_ids: list[str]


class JurisdictionLiveCheck(BaseModel):
    check_id: str
    description: str
    url: str
    source_ids: list[str]


class JurisdictionProfile(BaseModel):
    jurisdiction: str = Field(min_length=2, max_length=2)
    rules: list[JurisdictionRule] = Field(default_factory=list)
    live_checks: list[JurisdictionLiveCheck] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class JurisdictionRuleCatalog(BaseModel):
    schema_version: str
    catalog_version: str
    verified_on: date
    disclaimer: str
    sources: dict[str, JurisdictionRuleSource]
    federal_hos: FederalHosRules
    federal_size_weight: FederalSizeWeightRules
    jurisdictions: dict[str, JurisdictionProfile]