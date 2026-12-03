from __future__ import annotations

import io
import logging
from pathlib import Path

import pandas as pd
from pydantic import ValidationError

from ..models import Location


log = logging.getLogger(__name__)
SLC_DC_COORDINATES = (40.853, -111.924)

REQUIRED_COLS = {
    "location_code", "location_name", "location_type", "address", "city",
    "state", "zip", "latitude", "longitude",
    "delivery_window_open", "delivery_window_close", "delivery_days",
    "dock_doors", "max_trailer_length_ft",
}


def apply_dc_coordinate_corrections(locations: list[Location]) -> list[Location]:
    """Apply the customer's 2026-09-21 SLC origin correction after input validation."""
    for location in locations:
        if location.location_type != "DC" or location.location_code not in {"52-DC", "SLC-DC"}:
            continue
        if (location.latitude, location.longitude) == SLC_DC_COORDINATES:
            continue
        log.info(
            "Applying customer-confirmed SLC DC coordinates for %s: (%s, %s) -> (%s, %s)",
            location.location_code, location.latitude, location.longitude, *SLC_DC_COORDINATES,
        )
        location.latitude, location.longitude = SLC_DC_COORDINATES
    return locations


def _read(source: str | Path | bytes | io.IOBase) -> pd.DataFrame:
    if isinstance(source, (str, Path)):
        return pd.read_excel(source, sheet_name="locations")
    if isinstance(source, bytes):
        return pd.read_excel(io.BytesIO(source), sheet_name="locations")
    if isinstance(source, io.IOBase):
        return pd.read_excel(source, sheet_name="locations")
    raise TypeError(f"unsupported source type {type(source)}")


def parse_locations(source: str | Path | bytes | io.IOBase) -> list[Location]:
    df = _read(source)
    missing = REQUIRED_COLS - set(df.columns)
    if missing:
        raise ValueError(f"locations file missing columns: {sorted(missing)}")

    out: list[Location] = []
    errors: list[str] = []
    for i, row in df.iterrows():
        d = row.to_dict()
        # excel sometimes converts HH:MM into datetime.time already; pydantic handles via field_validator.
        try:
            out.append(Location(**d))
        except ValidationError as e:
            errors.append(f"row {i}: {e.errors()[0]['msg']}")
    if errors:
        raise ValueError("invalid locations: " + "; ".join(errors[:5]))
    return apply_dc_coordinate_corrections(out)
