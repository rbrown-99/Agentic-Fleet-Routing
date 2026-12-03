from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator


CommodityGroup = Literal["DRY", "FROZEN", "REFRIGERATED", "PRODUCE"]
TemperatureGroup = Literal["AMBIENT", "COOLER_34_38F", "FREEZER_0F"]
OrderSource = Literal["COSMOS", "VENDOR_CSV"]


class Order(BaseModel):
    order_id: str
    location_code: str
    commodity_group: CommodityGroup
    temperature_group: TemperatureGroup
    weight_lbs: float = Field(gt=0)
    cube: float = Field(gt=0)
    cases: int = Field(gt=0)
    is_crossdock: bool
    order_source: OrderSource
    order_date: date
    required_delivery_date: date

    # ── Routable Order Board passthrough (Aaron 2026-06-04 export, item #11).
    # Populated when an order is parsed from the customer ROB workbook.
    # Safe to leave None for synthetic / legacy CSV inputs.
    commodity_raw: str | None = None    # e.g. "DIST DRY", "FR Fish", "FLO"
    cross_dock_for: str | None = None   # destination this XDOCK order is staged for; "" → None
    order_group: str | None = None      # e.g. "FRE0605" — dispatch wave key
    routed: bool = False                # ROB "Routed" flag — true when already on a route
    district: str | None = None         # e.g. "SLWyoming", "SLEastID"
    state: str | None = None            # 2-letter (WY/ID/MT/...)
    pallets: float | None = None        # ROB "Pal" column — float (0.1, 4.0, ...)
    comments: str | None = None         # free-form ROB "Comments" cell
    # Board provenance used to match boards to a DC profile ("05-DC",
    # "Denver, Colorado") and the board's destination description.
    source_code: str | None = None      # ROB "Source"
    site: str | None = None             # ROB "Site"
    destination_name: str | None = None  # ROB "Dest Desc"
    # Session route group for DCs planned one wave at a time (FRZ/GRO/MIX).
    route_group: str | None = None

    @field_validator("is_crossdock", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        if isinstance(v, str):
            return v.strip().upper() in ("TRUE", "T", "YES", "1")
        return bool(v)

    @field_validator("routed", mode="before")
    @classmethod
    def _coerce_routed(cls, v):
        if v is None:
            return False
        if isinstance(v, str):
            return v.strip().upper() in ("TRUE", "T", "YES", "1")
        return bool(v)
