from __future__ import annotations

from datetime import time
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


LocationType = Literal["DC", "STORE", "BACKHAUL", "VENDOR"]


def _parse_hhmm(value) -> time:
    if isinstance(value, time):
        return value
    s = str(value).strip()
    if ":" not in s:
        # excel may give something like 6.0 -> 06:00
        try:
            h = int(float(s))
            return time(hour=h, minute=0)
        except ValueError:
            raise ValueError(f"invalid time {value!r}")
    h, m = s.split(":", 1)
    return time(hour=int(h), minute=int(m))


class Location(BaseModel):
    location_code: str
    location_name: str
    location_type: LocationType
    address: str
    city: str
    state: str
    zip: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    delivery_window_open: time
    delivery_window_close: time
    delivery_days: list[str]
    dock_doors: int = Field(ge=0)
    max_trailer_length_ft: int = Field(gt=0)

    # ── Per-store trailer-length compliance (Aaron's 2026-06-05 workbook).
    # `max_trailer_length_ft` above is the legacy single value; these split
    # it into the three real-world caps Acme publishes per store.
    # `store_trailer_restriction_known` distinguishes a store absent from the
    # workbook (no explicit LCV rule) from an explicit row whose LCV values are
    # N/A (LCVs forbidden).
    store_trailer_restriction_known: bool = False
    max_single_trailer_ft: int | None = Field(default=None, gt=0)
    # LCV (long combination vehicle) caps. On a known restriction row, `None`
    # means "no LCVs allowed at this store" (e.g. N/A — singles only).
    max_lcv_relay_ft: int | None = Field(default=None, gt=0)
    max_lcv_dsd_ft:   int | None = Field(default=None, gt=0)

    # Optional metadata sourced from customer reference workbooks
    # (Acme "Restrictions & Locations" file). Safe to leave None.
    curfew_start: Optional[time] = None
    curfew_end: Optional[time] = None
    district_handle: Optional[str] = None
    zone_handle: Optional[str] = None
    description: Optional[str] = None

    # Cross-temperature combo eligibility (Aaron's 2026-06-05 "Driver
    # Schedule" workbook). True when this store appears under
    # "Grocery/Frozen Combo Stores" on at least one day-of-week sheet.
    combo_eligible: bool = False

    relay_lane_assignment: Literal["Boise Valley", "Montana", "Direct SLC"] | None = None
    direct_doubles_groups: list[str] = Field(default_factory=list)
    # Corridor out of the Butte yard for a Montana relay store (provisional,
    # SLC-R40; solver.butte_corridors). A set of doubles goes back through
    # Butte between stores in different corridors.
    butte_corridor: str | None = None
    # Billings store that may share a Wyoming load (provisional).
    wyoming_billings: bool = False
    # Montana store whose 76-foot cap lifts for a set of 40s when the pup is
    # dropped and empty before the restricted road.
    pup_drop_store: bool = False

    # Delivery window in minutes after midnight of the dispatch day. Set by DC
    # profiles whose windows run past midnight (Denver Fresh 16:30 -> 08:00 is
    # 990 -> 1920). When unset the solver uses the time-of-day fields above.
    window_open_min: int | None = Field(default=None, ge=0)
    window_close_min: int | None = Field(default=None, ge=0)

    def window_open_minutes(self) -> int:
        """Window open on the dispatch-day clock (profile value when set)."""
        explicit = getattr(self, "window_open_min", None)
        if explicit is not None:
            return int(explicit)
        return self.delivery_window_open.hour * 60 + self.delivery_window_open.minute

    def window_close_minutes(self) -> int:
        """Window close on the dispatch-day clock; may exceed 1439 overnight."""
        explicit = getattr(self, "window_close_min", None)
        if explicit is not None:
            return int(explicit)
        return self.delivery_window_close.hour * 60 + self.delivery_window_close.minute

    def has_store_trailer_restriction(self) -> bool:
        """Whether this location carries an explicit add-on restriction row.

        ``getattr`` keeps sessions pickled by builds before
        ``store_trailer_restriction_known`` was introduced readable for their
        remaining TTL. Old explicit rows still have at least one split cap.
        """
        return bool(
            getattr(self, "store_trailer_restriction_known", False)
            or self.max_single_trailer_ft is not None
            or self.max_lcv_relay_ft is not None
            or self.max_lcv_dsd_ft is not None
        )

    @field_validator("delivery_window_open", "delivery_window_close", mode="before")
    @classmethod
    def _coerce_time(cls, v):
        return _parse_hhmm(v)

    @field_validator("curfew_start", "curfew_end", mode="before")
    @classmethod
    def _coerce_curfew(cls, v):
        if v is None or v == "" or (isinstance(v, str) and not v.strip()):
            return None
        return _parse_hhmm(v)

    @field_validator("delivery_days", mode="before")
    @classmethod
    def _split_days(cls, v):
        if isinstance(v, list):
            return [d.strip().upper() for d in v]
        return [d.strip().upper() for d in str(v).split(",") if d.strip()]

    @field_validator("zip", mode="before")
    @classmethod
    def _zip_str(cls, v):
        return str(v).strip()
