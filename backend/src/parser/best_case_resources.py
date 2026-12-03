"""Acme's best-case SLC driver resources.

The packaged JSON is derived from "Driver Resources-Best Case (2).xlsx" by
``scripts/build_best_case_resources.py``: relay turns and area-qualified
direct-doubles drivers by delivery day and commodity if all drivers were
available. Each workbook tab is a routing day and holds the next day's
deliveries. It holds counts only; the workbook is not committed. A count
Acme explained after sending the workbook is listed as an adjustment, and
the block carries the adjusted count.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

RELAY_LANES = ("Boise Valley", "Montana")
DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


class BestCaseBlock(BaseModel):
    """One commodity on one delivery-day sheet."""

    model_config = ConfigDict(extra="ignore")

    block_title: str = Field(min_length=1)
    relay_turns: dict[str, NonNegativeInt] = Field(default_factory=dict)
    direct_doubles_drivers: dict[str, NonNegativeInt] = Field(default_factory=dict)
    unmapped_drivers: dict[str, NonNegativeInt] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def known_relay_lanes(self):
        unknown = set(self.relay_turns) - set(RELAY_LANES)
        if unknown:
            raise ValueError("Unknown best-case relay lanes: " + ", ".join(sorted(unknown)))
        return self


class BestCaseDay(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # Workbook tab; since 2026-09-30 a routing-day tab such as "Sunday Routing".
    sheet: str
    routing_day: Literal["sun", "mon", "tue", "wed", "thu", "fri", "sat"] | None = None
    fresh: BestCaseBlock | None = None
    frozen: BestCaseBlock | None = None
    grocery: BestCaseBlock | None = None


class BestCaseAdjustment(BaseModel):
    """A count the pilot starts from that differs from the workbook because Acme explained a row."""

    model_config = ConfigDict(extra="ignore")

    day: Literal["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
    commodity: Literal["fresh", "frozen", "grocery"]
    area: str = Field(min_length=1)
    count: NonNegativeInt
    question: str = Field(pattern=r"^SLC-[QR]\d{2}$")
    received_on: date
    reason: str = Field(min_length=1)


class BestCaseResources(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: Literal[1]
    resource_version: str = Field(pattern=r"^slc-best-case-\d{4}-\d{2}-\d{2}$")
    source_file: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    received_on: date
    adjustments: list[BestCaseAdjustment] = Field(default_factory=list)
    days: dict[str, BestCaseDay]

    @model_validator(mode="after")
    def known_days(self):
        unknown = set(self.days) - set(DAYS)
        if unknown:
            raise ValueError("Unknown best-case days: " + ", ".join(sorted(unknown)))
        return self

    def block(self, day: str | None, commodity: str | None) -> BestCaseBlock | None:
        """The counts for a delivery day (sun..sat) and commodity, if the workbook has them."""
        entry = self.days.get(str(day or ""))
        if entry is None or commodity not in ("fresh", "frozen", "grocery"):
            return None
        return getattr(entry, commodity)

    def adjustments_for(self, day: str | None, commodity: str | None) -> list[BestCaseAdjustment]:
        """The explained changes to one block's counts."""
        return [item for item in self.adjustments if item.day == day and item.commodity == commodity]


def parse_best_case_resources(blob: bytes) -> BestCaseResources:
    """Validate the packaged best-case JSON. Raises ValueError."""
    return BestCaseResources.model_validate_json(blob)
