"""Adapter for the customer-supplied Excel format.

Two workbooks make one routing run:

  1) Routable Order Board - <date> - w definitions.xlsx
       Sheet "Orders": one row per (store, commodity) order line.
       Columns (header on row 1):
         Site, Commodity, Source, Destination, Order Code, Alias,
         Cross-Dock For, Order Group, Earliest Delivery, Latest Delivery,
         Weight, Cubes, Pal, Cases, Comments, Reference ID, Routed,
         Dest Desc, Packet Code, District, District, State

  2) SLC Restrictions & Locations - Updated <date> - w definitions.xlsx
       Sheet "Max weight and Cube"  (header on row 7):
         Trailer Type Description, Trailer Type, Dolly, Lead Weight,
         Pup Weight, Total Weight, Cube Stop 1..Cube Stop 9
       Sheet "Locations":
         Location, Location Code, Description, Location Type,
         BH Loc Code, OBC Loc Code, Curfew Start, Curfew End,
         Address, City, State, Postal, Phone, Location Group,
         District Handle, District Description, District Manager,
         Zone Handle, Zone Desc, Latitude, Longitude, Is Enabled for Site
       Sheet "By State Combo and Weight":
         State, Within 2 miles of interstate, Trailer Restrictions,
         Weight restrictions

The adapter translates both into the canonical models (Order, Location,
ConstraintBundle) the rest of the solver already understands. Cost
defaults follow the customer's "initial prompt" instructions:
    $4 per mile, $30 per stop, $150 fixed per route.
"""
from __future__ import annotations

import io
import math
import re
from datetime import date, time
from pathlib import Path
from typing import Iterable

import pandas as pd

from ..models import (
    ConstraintBundle,
    CostProxy,
    CubeDegradation,
    Location,
    Order,
    RoadRestriction,
    TrailerConfig,
)
from .locations_parser import apply_dc_coordinate_corrections


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

_ORDER_SHEET_HINTS = {"Orders"}
_REF_SHEET_HINTS = {"Locations", "Max weight and Cube", "By State Combo and Weight"}


def _to_buffer(source) -> io.BytesIO:
    if isinstance(source, (bytes, bytearray)):
        return io.BytesIO(bytes(source))
    if isinstance(source, (str, Path)):
        return io.BytesIO(Path(source).read_bytes())
    if isinstance(source, io.IOBase):
        source.seek(0)
        return io.BytesIO(source.read())
    raise TypeError(f"unsupported source type {type(source)}")


def _sheet_names(source) -> list[str]:
    try:
        xl = pd.ExcelFile(_to_buffer(source))
        return list(xl.sheet_names)
    except Exception:
        return []


# Columns that uniquely identify the orders sheet inside a Routable Order
# Board workbook. The customer has shipped two sheet-name variants so far
# ("Orders" on the older Feb/Mar 2026 files; "Sheet1" on the 2026-06-04
# export). Identifying by column shape is more durable than by sheet name.
_ORDER_REQUIRED_COLS = {"Destination", "Cubes", "Commodity"}


def _find_orders_sheet(source) -> str | None:
    """Return the first sheet whose header is a superset of the required
    order columns, or None if no sheet matches."""
    try:
        xl = pd.ExcelFile(_to_buffer(source))
    except Exception:
        return None
    for name in xl.sheet_names:
        try:
            df = xl.parse(name, nrows=1)
        except Exception:
            continue
        cols = {str(c).strip() for c in df.columns}
        if _ORDER_REQUIRED_COLS.issubset(cols):
            return name
    return None


def is_customer_orders_workbook(source) -> bool:
    """True if any sheet in the workbook has the Routable Order Board column
    shape (Destination + Cubes + Commodity). Sheet name doesn't matter —
    the 2026-06-04 export uses 'Sheet1' instead of 'Orders'."""
    return _find_orders_sheet(source) is not None


def is_customer_reference_workbook(source) -> bool:
    """True if the file looks like 'SLC Restrictions & Locations *.xlsx'."""
    names = set(_sheet_names(source))
    return len(_REF_SHEET_HINTS & names) >= 2


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _num(v, default: float = 0.0) -> float:
    if v is None:
        return default
    if isinstance(v, (int, float)):
        if isinstance(v, float) and math.isnan(v):
            return default
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _int(v, default: int = 0) -> int:
    return int(round(_num(v, default)))


def _str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and math.isnan(v):
        return ""
    return str(v).strip()


def _clean_trailer_key(s) -> str:
    """Normalize trailer descriptions: '45+45 ' -> '45+45',  "53'" -> "53'" ."""
    return _str(s).strip().rstrip()  # rstrip handles trailing space variants


# Commodity -> (commodity_group, temperature_group) using literal vocabulary
# the existing models accept.  Aaron's 2026-06-04 ROB introduced several new
# commodity codes (DIST DRY/CHILL/FRO, GM/HBC, GRO, CIG, Ice, FRZ Meat, FRZ
# Groc, SEA CHILL) that the original Feb/Mar dataset did not have. Anything
# not in the explicit map falls through to `_classify_commodity` which uses
# a substring heuristic so the parser keeps working when the customer adds
# yet more codes.
_COMMODITY_MAP: dict[str, tuple[str, str]] = {
    "MEA":       ("REFRIGERATED", "COOLER_34_38F"),
    "PER":       ("REFRIGERATED", "COOLER_34_38F"),
    "EGGS":      ("REFRIGERATED", "COOLER_34_38F"),
    "PAPA":      ("REFRIGERATED", "COOLER_34_38F"),
    "FLO":       ("PRODUCE",      "COOLER_34_38F"),
    "PRO":       ("PRODUCE",      "COOLER_34_38F"),
    "FR FISH":   ("FROZEN",       "FREEZER_0F"),
    "MAIL":      ("DRY",          "AMBIENT"),
    # New (2026-06-04 ROB)
    "DIST DRY":  ("DRY",          "AMBIENT"),
    "DIST CHILL":("REFRIGERATED", "COOLER_34_38F"),
    "DIST FRO":  ("FROZEN",       "FREEZER_0F"),
    "GM/HBC":    ("DRY",          "AMBIENT"),
    "GRO":       ("DRY",          "AMBIENT"),
    "CIG":       ("DRY",          "AMBIENT"),
    "ICE":       ("FROZEN",       "FREEZER_0F"),
    "FRZ MEAT":  ("FROZEN",       "FREEZER_0F"),
    "FRZ GROC":  ("FROZEN",       "FREEZER_0F"),
    "SEA CHILL": ("REFRIGERATED", "COOLER_34_38F"),
    # Cross-dock / DSD vendor codes (David Lark, 2026-08-13). These arrive on
    # crossdock pulls rather than store-order boards, which is why the original
    # map missed them. COAST is fresh despite reading like a dry vendor name.
    "BRD":       ("DRY",          "AMBIENT"),
    "MDLZ":      ("DRY",          "AMBIENT"),
    "CANDY":     ("DRY",          "AMBIENT"),
    "COAST":     ("REFRIGERATED", "COOLER_34_38F"),
    # Fresh commodities SLC named in fleet operating policy (General feedback). Both already
    # planned as cooler freight through the cold-chain default, but each board
    # that carried them raised the unrecognized-commodity warning.
    "AB FOODS":  ("REFRIGERATED", "COOLER_34_38F"),
    "STMPD":     ("REFRIGERATED", "COOLER_34_38F"),
    # Operating policy: MEL (stores 199, 3065, 3194, "MELISSAS") is Fresh, cooler 34-38F; TRKY
    # (store 130, "FROZEN TURKEY") is Frozen.
    "MEL":       ("REFRIGERATED", "COOLER_34_38F"),
    "TRKY":      ("FROZEN",       "FREEZER_0F"),
    # Overflow cubed onto another route, tagged with its commodity
    #. Plain OVF can be any commodity and
    # stays unrecognized so the refrigerated default is disclosed.
    "OVF FSH":   ("REFRIGERATED", "COOLER_34_38F"),
    "OVF FRE":   ("REFRIGERATED", "COOLER_34_38F"),
    "OVF FRO":   ("FROZEN",       "FREEZER_0F"),
    "OVF FRZ":   ("FROZEN",       "FREEZER_0F"),
    "OVF GRO":   ("DRY",          "AMBIENT"),
}

_OVERFLOW_PREFIX = re.compile(r"^OVF[\s_\-/.]*")


def commodity_key(name) -> str:
    """Upper-case code; OVF-FSH, OVF_FSH and OVFFSH all read as OVF FSH."""
    key = _str(name).upper().strip()
    if key.startswith("OVF") and key != "OVF":
        key = "OVF " + _OVERFLOW_PREFIX.sub("", key)
    return key


def is_overflow_code(name) -> bool:
    """Plain OVF: overflow of unknown commodity."""
    return commodity_key(name) == "OVF"


def _classify_commodity(name: str) -> tuple[str, str]:
    group, temp, _ = _classify_commodity_detail(name)
    return (group, temp)


def _classify_commodity_detail(name: str) -> tuple[str, str, bool]:
    """Classify a commodity code; the third value is False on the blind default."""
    key = commodity_key(name)
    hit = _COMMODITY_MAP.get(key)
    if hit:
        return (hit[0], hit[1], True)
    if key == "OVF":
        return ("REFRIGERATED", "COOLER_34_38F", False)
    # Substring fallbacks so new commodity codes don't silently land in
    # the wrong temperature bucket. Frozen wins first because "FRZ" /
    # "FRO" can co-occur with other tokens; Ambient (Dry/Grocery/HBC)
    # next; Cooler last as the conservative default for refrigerated
    # commodities that don't match anything.
    if any(t in key for t in ("FRZ", "FRO", "FREEZ", "ICE")):
        return ("FROZEN", "FREEZER_0F", True)
    if any(t in key for t in ("DRY", "GRO", "HBC", "GM", "CIG", "AMBI", "MAIL")):
        return ("DRY", "AMBIENT", True)
    if any(t in key for t in ("CHILL", "REFR", "COOL", "FRESH", "PER", "MEA", "EGG", "DAIRY", "FISH")):
        return ("REFRIGERATED", "COOLER_34_38F", True)
    # Conservative final fallback — refrigerated. Better to over-cool than
    # under-cool (safety-first cold chain assumption).
    return ("REFRIGERATED", "COOLER_34_38F", False)


def is_commodity_recognized(name: str) -> bool:
    """False when a code matches no rule and takes the refrigerated default."""
    return _classify_commodity_detail(name)[2]


_LOCATION_TYPE_MAP = {
    "MILEAGE STORE":      "STORE",
    "STORE":              "STORE",
    "DISTRIBUTION CENTER": "DC",
    "DC":                 "DC",
    "PICKUP LOCATION":    "VENDOR",
    "VENDOR":             "VENDOR",
    "ROAD EXIT":          "BACKHAUL",
    "BACKHAUL":           "BACKHAUL",
}


def _classify_location_type(raw: str) -> str:
    key = _str(raw).upper()
    return _LOCATION_TYPE_MAP.get(key, "STORE")


# Parse "FRE0224" -> 2/24 of the file year (used for required_delivery_date).
_ORDER_GROUP_RE = re.compile(r"^([A-Z]+)(\d{4})$")


def _date_from_order_group(group: str, default_year: int) -> date | None:
    m = _ORDER_GROUP_RE.match(_str(group).upper())
    if not m:
        return None
    digits = m.group(2)
    try:
        mm = int(digits[:2])
        dd = int(digits[2:])
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return date(default_year, mm, dd)
    except ValueError:
        pass
    return None


def _filename_date(filename: str | None) -> date | None:
    if not filename:
        return None
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", filename)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #

def _normalize_destination(value: str) -> str:
    """Use a leading store code when the ROB appends a display name."""
    match = re.match(r"^\s*(\d{1,5})(?=\s|\-|$)", value)
    return match.group(1) if match else value.strip()


def parse_customer_orders(
    source, *, filename: str | None = None, run_date: date | None = None
) -> list[Order]:
    buf = _to_buffer(source)
    sheet_name = _find_orders_sheet(buf)
    if sheet_name is None:
        raise ValueError(
            "customer orders workbook: no sheet has the required "
            f"columns {sorted(_ORDER_REQUIRED_COLS)}"
        )
    buf.seek(0)
    df = pd.read_excel(buf, sheet_name=sheet_name)

    # Normalize column names
    df.columns = [str(c).strip() for c in df.columns]

    if "Destination" not in df.columns:
        raise ValueError("customer orders workbook: missing 'Destination' column")

    file_date = _filename_date(filename) or run_date or date.today()

    orders: list[Order] = []
    errors: list[str] = []
    for i, row in df.iterrows():
        dest_raw = _str(row.get("Destination"))
        dest = _normalize_destination(dest_raw) if dest_raw else ""
        if not dest:
            continue
        weight = _num(row.get("Weight"))
        cube = _num(row.get("Cubes"))
        cases = _int(row.get("Cases"), default=1)
        if weight <= 0 or cube <= 0:
            # zero-quantity placeholder line, skip silently
            continue
        if cases <= 0:
            cases = 1
        commodity_raw = _str(row.get("Commodity"))
        commodity_group, temperature_group = _classify_commodity(commodity_raw)

        # Stable per-row id. We always include the row index because the
        # customer's Reference ID column has two failure modes that drop
        # line items if we trust it for uniqueness:
        #   (a) empty for Distributor pass-through lines, and
        #   (b) reused across many rows in the same file — every "Distributor -
        #       GRO" / "DIST - CHILLED" line on the 2026-06-04 ROB carries
        #       Reference ID = '223', so the previous logic collapsed 149
        #       rows into one order_id and the upstream dedup dropped 148
        #       real line items.
        # Format: `<ref>-r<row>` when ref is meaningful (preserves customer
        # traceability), `<dest>-<commodity>-r<row>` otherwise.
        ref = _str(row.get("Reference ID")) or _str(row.get("Order Code"))
        order_id = (
            f"{ref}-r{int(i):04d}" if ref
            else f"{dest}-{commodity_raw or 'X'}-r{int(i):04d}"
        )

        cross_dock_for_raw = _str(row.get("Cross-Dock For"))
        is_crossdock = bool(cross_dock_for_raw)
        cross_dock_for = cross_dock_for_raw or None

        # Required delivery date: Order Group "FRE0224" -> 2026-02-24, else file date.
        order_group_raw = _str(row.get("Order Group")) or None
        req = _date_from_order_group(order_group_raw or "", default_year=file_date.year) or file_date

        routed_raw = row.get("Routed")
        district_raw = _str(row.get("District")) or None
        state_raw = _str(row.get("State")) or None
        comments_raw = _str(row.get("Comments")) or None
        pal_raw = row.get("Pal")
        pallets_val: float | None
        if pal_raw is None or _str(pal_raw) == "":
            pallets_val = None
        else:
            try:
                pallets_val = float(_num(pal_raw))
            except Exception:
                pallets_val = None

        try:
            orders.append(Order(
                order_id=order_id,
                location_code=dest,
                commodity_group=commodity_group,
                temperature_group=temperature_group,
                weight_lbs=weight,
                cube=cube,
                cases=cases,
                is_crossdock=is_crossdock,
                order_source="VENDOR_CSV",
                order_date=file_date,
                required_delivery_date=req,
                commodity_raw=commodity_raw or None,
                cross_dock_for=cross_dock_for,
                order_group=order_group_raw,
                routed=routed_raw,
                district=district_raw,
                state=(state_raw[:2].upper() if state_raw else None),
                pallets=pallets_val,
                comments=comments_raw,
                source_code=_str(row.get("Source")) or None,
                site=_str(row.get("Site")) or None,
                destination_name=_str(row.get("Dest Desc")) or None,
            ))
        except Exception as e:
            errors.append(f"row {i}: {e}")
    if not orders:
        raise ValueError("customer orders workbook produced 0 valid orders" + (
            f"; first errors: {errors[:3]}" if errors else ""
        ))
    return orders


# --------------------------------------------------------------------------- #
# Locations
# --------------------------------------------------------------------------- #

# Curfew is the window during which deliveries are NOT allowed (e.g. 22:00 -> 06:00).
# The solver thinks in "delivery window open/close". We convert curfew -> its
# complement window when present, otherwise default to a wide window.
_DEFAULT_OPEN  = time(hour=0,  minute=0)
_DEFAULT_CLOSE = time(hour=23, minute=59)


def _curfew_to_window(start: time | None, end: time | None) -> tuple[time, time]:
    if start is None or end is None:
        return _DEFAULT_OPEN, _DEFAULT_CLOSE
    # delivery allowed = complement of curfew = (curfew_end -> curfew_start next day)
    return end, start


def _parse_locations_sheet(buf: io.BytesIO) -> list[Location]:
    df = pd.read_excel(buf, sheet_name="Locations")
    df.columns = [str(c).strip() for c in df.columns]
    out: list[Location] = []
    for _, row in df.iterrows():
        if not _str(row.get("Is Enabled for Site")).upper() in ("TRUE", "1", "YES"):
            # only include enabled rows. Excel reads booleans as True/False so also accept those.
            v = row.get("Is Enabled for Site")
            if v is False or _str(v).upper() == "FALSE":
                continue
            # if it's True (bool), str(True).upper() == "TRUE" already passes; if blank, skip
            if v is None or _str(v) == "":
                continue
        code = _str(row.get("Location Code")) or _str(row.get("Location"))
        if not code:
            continue
        lat = _num(row.get("Latitude"))
        lon = _num(row.get("Longitude"))
        if lat == 0.0 and lon == 0.0:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue

        curfew_start_raw = row.get("Curfew Start")
        curfew_end_raw = row.get("Curfew End")
        curfew_start = curfew_end = None
        try:
            if _str(curfew_start_raw):
                from .. models.location import _parse_hhmm  # type: ignore
                curfew_start = _parse_hhmm(curfew_start_raw)
            if _str(curfew_end_raw):
                from .. models.location import _parse_hhmm  # type: ignore
                curfew_end = _parse_hhmm(curfew_end_raw)
        except Exception:
            curfew_start = curfew_end = None

        win_open, win_close = _curfew_to_window(curfew_start, curfew_end)

        try:
            out.append(Location(
                location_code=code,
                location_name=_str(row.get("Description")) or code,
                location_type=_classify_location_type(_str(row.get("Location Type"))),
                address=_str(row.get("Address")) or "n/a",
                city=_str(row.get("City")) or "n/a",
                state=(_str(row.get("State")) or "ZZ")[:2].upper(),
                zip=_str(row.get("Postal")) or "00000",
                latitude=lat,
                longitude=lon,
                delivery_window_open=win_open,
                delivery_window_close=win_close,
                delivery_days=["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"],
                dock_doors=2,
                max_trailer_length_ft=53,
                curfew_start=curfew_start,
                curfew_end=curfew_end,
                district_handle=_str(row.get("District Handle")) or None,
                zone_handle=_str(row.get("Zone Handle")) or None,
                description=_str(row.get("Description")) or None,
            ))
        except Exception:
            # skip un-coercible rows rather than failing the whole upload
            continue
    if not out:
        raise ValueError("customer reference workbook: 0 enabled locations parsed")
    return apply_dc_coordinate_corrections(out)


# --------------------------------------------------------------------------- #
# Trailer + cube degradation
# --------------------------------------------------------------------------- #

def _parse_trailer_sheet(buf: io.BytesIO) -> tuple[list[TrailerConfig], list[CubeDegradation]]:
    # Header lives several rows down. Find it.
    raw = pd.read_excel(buf, sheet_name="Max weight and Cube", header=None)
    header_idx = None
    for i, row in raw.iterrows():
        if any(_str(c).startswith("Trailer Type Description") for c in row.values):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("customer reference workbook: trailer sheet header row not found")
    df = pd.read_excel(buf, sheet_name="Max weight and Cube", header=header_idx)
    df.columns = [str(c).strip() for c in df.columns]

    trailers: list[TrailerConfig] = []
    degradations: list[CubeDegradation] = []
    for _, row in df.iterrows():
        name = _clean_trailer_key(row.get("Trailer Type Description"))
        if not name:
            continue
        total_wt = _num(row.get("Total Weight"))
        if total_wt <= 0:
            continue

        cube_by_stops: dict[int, float] = {}
        for n in range(1, 10):
            v = row.get(f"Cube Stop {n}")
            if v is None or (isinstance(v, float) and math.isnan(v)):
                continue
            cube = _num(v)
            if cube > 0:
                cube_by_stops[n] = cube
        if not cube_by_stops:
            continue

        max_stops = max(cube_by_stops)
        max_cube_1stop = cube_by_stops.get(1, max(cube_by_stops.values()))
        description = _str(row.get("Trailer Type")) or "Trailer"

        trailers.append(TrailerConfig(
            trailer_config=name,
            description=description,
            max_weight_lbs=total_wt,
            max_cube_1stop=max_cube_1stop,
            max_stops=max_stops,
        ))
        degradations.append(CubeDegradation(
            trailer_config=name,
            cube_by_stops=cube_by_stops,
        ))
    if not trailers:
        raise ValueError("customer reference workbook: 0 trailer configs parsed")
    return trailers, degradations


# --------------------------------------------------------------------------- #
# State restrictions
# --------------------------------------------------------------------------- #

def _parse_state_restrictions(buf: io.BytesIO) -> list[RoadRestriction]:
    df = pd.read_excel(buf, sheet_name="By State Combo and Weight")
    df.columns = [str(c).strip() for c in df.columns]
    out: list[RoadRestriction] = []
    for _, row in df.iterrows():
        state = _str(row.get("State"))
        trailer = _clean_trailer_key(row.get("Trailer Restrictions"))
        weight = _num(row.get("Weight restrictions"))
        within2 = _str(row.get("Within 2 miles of interstate")).upper() == "Y"
        if not state or not trailer:
            continue
        if within2:
            restriction_type = "INTERSTATE_ONLY"
            detail = (
                f"{trailer} allowed in {state} only within 2 mi of interstate; "
                f"max weight {int(weight):,} lbs"
            )
        else:
            restriction_type = "WEIGHT_LIMIT"
            detail = f"{trailer} in {state}: max weight {int(weight):,} lbs"
        out.append(RoadRestriction(
            state=state.upper(),
            trailer_config=trailer,
            restriction_type=restriction_type,
            restriction_detail=detail,
            max_weight_lbs=weight,
            max_off_interstate_miles=2.0 if within2 else None,
        ))
    return out


# --------------------------------------------------------------------------- #
# Temperature segregation (Phase 1 — read-only)
# --------------------------------------------------------------------------- #

# Map free-form labels in the customer template to our canonical literals so
# users can write "Cooler" / "Frozen" / "Dry" / "Ambient" / "Reefer" without
# having to remember the COOLER_34_38F shape.
_TEMP_LABEL_MAP = {
    "AMBIENT":         "AMBIENT",
    "DRY":             "AMBIENT",
    "ROOM":            "AMBIENT",
    "ROOM TEMP":       "AMBIENT",
    "COOLER":          "COOLER_34_38F",
    "COOLER_34_38F":   "COOLER_34_38F",
    "COOL":            "COOLER_34_38F",
    "REFRIGERATED":    "COOLER_34_38F",
    "REEFER":          "COOLER_34_38F",
    "CHILLED":         "COOLER_34_38F",
    "FRESH":           "COOLER_34_38F",
    "FROZEN":          "FREEZER_0F",
    "FREEZER":         "FREEZER_0F",
    "FREEZER_0F":      "FREEZER_0F",
}


def _normalize_temp_label(s: str) -> str | None:
    if not s:
        return None
    return _TEMP_LABEL_MAP.get(s.strip().upper())


def _parse_temp_compat(buf: io.BytesIO):
    """Optional "Trailer Compat" sheet. Returns [] if missing.

    Expected columns (case-insensitive, only the first three required):
      Trailer Config | Allowed Temp Groups | Notes (optional)

    "Allowed Temp Groups" cell is a comma-separated list — e.g.
    "Cooler, Frozen" — which maps to ["COOLER_34_38F","FREEZER_0F"].
    """
    try:
        xl = pd.ExcelFile(buf)
        sheet_name = next((s for s in xl.sheet_names if s.strip().lower() == "trailer compat"), None)
        if not sheet_name:
            return []
        df = xl.parse(sheet_name)
    except Exception:
        return []

    df.columns = [str(c).strip().lower() for c in df.columns]
    if "trailer config" not in df.columns or "allowed temp groups" not in df.columns:
        return []

    from ..models import TempCompatGroup
    out = []
    for _, row in df.iterrows():
        cfg = _clean_trailer_key(row.get("trailer config"))
        raw = _str(row.get("allowed temp groups"))
        if not cfg or not raw:
            continue
        groups: list[str] = []
        for tok in raw.replace(";", ",").split(","):
            mapped = _normalize_temp_label(tok)
            if mapped and mapped not in groups:
                groups.append(mapped)
        if not groups:
            continue
        notes = _str(row.get("notes")) or None
        out.append(TempCompatGroup(
            trailer_config=cfg,
            allowed_temp_groups=groups,
            notes=notes,
        ))
    return out


# --------------------------------------------------------------------------- #
# Public entrypoint for the reference workbook
# --------------------------------------------------------------------------- #

# Customer cost model (Fleet Operations, 2026-06-16). Config-aware CPM on long
# hauls, hourly on short/local routes, a stop charge per delivery away from the
# DC, and a one-time yard pay per route. Two rates step up on 2027-01-31. See
# backend/src/solver/cost_model.py for how these are applied.
_CUSTOMER_COST_PROXIES = [
    CostProxy(cost_type="cpm_doubles",       value=3.73,  unit="USD/mile"),
    CostProxy(cost_type="cpm_singles",       value=3.63,  unit="USD/mile"),
    CostProxy(cost_type="cpm_var_doubles",   value=2.33,  unit="USD/mile"),
    CostProxy(cost_type="cpm_var_singles",   value=2.23,  unit="USD/mile"),
    CostProxy(cost_type="hourly_rate",       value=31.50, unit="USD/hour"),
    CostProxy(cost_type="hourly_rate_2027",  value=32.25, unit="USD/hour"),
    CostProxy(cost_type="stop_charge",       value=23.50, unit="USD/stop"),
    CostProxy(cost_type="stop_charge_2027",  value=24.00, unit="USD/stop"),
    CostProxy(cost_type="yard_pay",          value=40.0,  unit="USD/route"),
]


def parse_customer_reference(source) -> tuple[list[Location], ConstraintBundle]:
    from ..rules import load_default_jurisdiction_catalog

    buf = _to_buffer(source)
    locations = _parse_locations_sheet(buf)
    buf.seek(0)
    trailers, degradations = _parse_trailer_sheet(buf)
    buf.seek(0)
    restrictions = _parse_state_restrictions(buf)
    buf.seek(0)
    temp_compat = _parse_temp_compat(buf)
    bundle = ConstraintBundle(
        trailer_types=trailers,
        cube_degradation=degradations,
        road_restrictions=restrictions,
        cost_proxies=list(_CUSTOMER_COST_PROXIES),
        temp_compat_groups=temp_compat,
        jurisdiction_rules=load_default_jurisdiction_catalog().model_copy(deep=True),
    )
    return locations, bundle
