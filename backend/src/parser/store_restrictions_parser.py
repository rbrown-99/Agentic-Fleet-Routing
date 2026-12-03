"""Parser for the per-store trailer-length restriction workbook
(Aaron's 2026-06-05 attachment, item #9 of the 2026-06-03 customer feedback).

Layout (single sheet, irregular header — row 1 is the column header row):

  row 0:  (None, ..., 'LCV=Long combination vehicle', ...)
  row 1:  Store | State | Max Single Trailer Length |
          Max LCV Trailer Length Relay | Max LCV Trailer Length DSD |
          <blank> | Available Trailer Sizes | <blank> |
          LCV Combinations by Lead Trailer | <several blank>
  row 2..N: one row per store. The first ~6 rows (Colorado) also carry
            global fleet reference data in the trailing columns — those
            are NOT per-store, they're a global allow-list of singles and
            valid LCV combos that the customer prints alongside the
            per-store table.

Length values come in as strings like `"53'"`, `"76'"`, `"90'"`, or the
literal string `"N/A"`. We strip the foot tick and return ints; N/A becomes
None (interpreted by the solver as "no LCVs allowed at this store").
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Iterable

import openpyxl

from ..models import StoreTrailerRestriction


_LENGTH_RE = re.compile(r"^\s*(\d+)\s*['′]?\s*$")
_COMBO_RE = re.compile(r"^\s*\d+\s*[\+x]\s*\d+\s*$", re.IGNORECASE)


def _to_buffer(source) -> io.BytesIO:
    if isinstance(source, (bytes, bytearray)):
        return io.BytesIO(bytes(source))
    if isinstance(source, (str, Path)):
        return io.BytesIO(Path(source).read_bytes())
    if isinstance(source, io.IOBase):
        source.seek(0)
        return io.BytesIO(source.read())
    raise TypeError(f"unsupported source type {type(source)}")


def _parse_length(v) -> int | None:
    """`"53'"` -> 53, `"N/A"` -> None, blanks -> None."""
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.upper() in ("N/A", "NA", "-", "--"):
        return None
    m = _LENGTH_RE.match(s)
    if m:
        return int(m.group(1))
    # If openpyxl already coerced to int/float
    try:
        f = float(s)
        if f > 0:
            return int(f)
    except ValueError:
        return None
    return None


def is_store_restrictions_workbook(source) -> bool:
    """Sheet-sniff for the Store Trailer Restrictions workbook.

    True when the first sheet has a row containing the four header tokens
    we depend on. Resistant to extra columns / minor wording changes.
    """
    try:
        wb = openpyxl.load_workbook(_to_buffer(source), read_only=True, data_only=True)
    except Exception:
        return False
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows(min_row=1, max_row=5, values_only=True):
                cells = {str(c).strip().lower() for c in row if c is not None}
                if {"store", "state"}.issubset(cells) and any(
                    "max single trailer length" in c for c in cells
                ) and any("max lcv trailer length relay" in c for c in cells):
                    return True
        return False
    finally:
        wb.close()


def parse_store_restrictions(
    source,
) -> tuple[list[StoreTrailerRestriction], list[int], list[str]]:
    """Parse the workbook. Returns:

      * per-store restriction list (StoreTrailerRestriction)
      * fleet-wide available single-trailer sizes (ft, e.g. [53, 48, 45, ...])
      * fleet-wide allowed LCV combos (e.g. ["53+34", "48+40", ...])

    The "available sizes" and "allowed combos" come from the trailing
    columns in the first handful of data rows (the customer file uses
    those columns as global reference data, not per-store fields).
    """
    wb = openpyxl.load_workbook(_to_buffer(source), read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    if not rows:
        return [], [], []

    # Find header row by scanning for the "Store" + "State" combination.
    header_idx = None
    for i, row in enumerate(rows[:10]):
        cells = [str(c).strip().lower() if c is not None else "" for c in row]
        if "store" in cells and "state" in cells:
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("store restrictions workbook: header row not found")

    header = [str(c).strip() if c is not None else "" for c in rows[header_idx]]
    col_idx: dict[str, int] = {}
    for j, name in enumerate(header):
        key = name.lower()
        if not key:
            continue
        col_idx[key] = j

    def find_col(*candidates: str) -> int | None:
        for c in candidates:
            if c.lower() in col_idx:
                return col_idx[c.lower()]
        return None

    store_col = find_col("store")
    state_col = find_col("state")
    single_col = find_col("max single trailer length")
    relay_col = find_col("max lcv trailer length relay")
    dsd_col = find_col("max lcv trailer length dsd")
    sizes_col = find_col("available trailer sizes")
    combos_col = find_col("lcv combinations by lead trailer")
    if store_col is None or state_col is None or single_col is None:
        raise ValueError(
            "store restrictions workbook: missing required columns "
            "(Store, State, Max Single Trailer Length)"
        )

    out: list[StoreTrailerRestriction] = []
    available_sizes: list[int] = []
    allowed_combos: list[str] = []

    # Walk every data row.
    for row in rows[header_idx + 1 :]:
        if row is None:
            continue
        store_v = row[store_col] if store_col < len(row) else None
        if store_v is None or str(store_v).strip() == "":
            # blank row — skip but DON'T break, the file has trailing
            # blanks before later sections in some variants.
            continue
        store_code = str(store_v).strip()
        # Normalize "1234.0" -> "1234"
        try:
            store_code = str(int(float(store_code)))
        except ValueError:
            pass

        state_v = row[state_col] if state_col < len(row) else None
        state = (str(state_v).strip().upper() if state_v else "")

        single_v = row[single_col] if single_col < len(row) else None
        single_ft = _parse_length(single_v)
        if single_ft is None:
            # Required field — skip this row.
            continue

        relay_ft = _parse_length(row[relay_col]) if relay_col is not None and relay_col < len(row) else None
        dsd_ft = _parse_length(row[dsd_col]) if dsd_col is not None and dsd_col < len(row) else None

        out.append(StoreTrailerRestriction(
            store_code=store_code,
            state=state[:32],
            max_single_trailer_ft=single_ft,
            max_lcv_relay_ft=relay_ft,
            max_lcv_dsd_ft=dsd_ft,
        ))

        # Harvest the fleet-wide reference columns from the trailing
        # cells of this same row (they're sparsely filled, only the
        # first few rows carry any data).
        if sizes_col is not None and sizes_col < len(row):
            v = _parse_length(row[sizes_col])
            if v is not None and v not in available_sizes:
                available_sizes.append(v)
        # LCV combos are spread across columns starting at combos_col
        # for several columns to the right.
        if combos_col is not None:
            for j in range(combos_col, len(row)):
                cell = row[j]
                if cell is None:
                    continue
                s = str(cell).strip()
                if not s or s.upper() in ("N/A", "NA"):
                    continue
                # Skip the single-trailer values that show up in this
                # range on the first row (where the file lays out the
                # "Available Trailer Sizes" list horizontally across the
                # combo columns of row 0). Those are caught above.
                if _LENGTH_RE.match(s):
                    v = _parse_length(s)
                    if v is not None and v not in available_sizes:
                        available_sizes.append(v)
                    continue
                if _COMBO_RE.match(s) and s not in allowed_combos:
                    allowed_combos.append(s)

    # Deterministic order: singles desc (53,48,45,40,34,30,28),
    # combos as encountered (already in fleet-priority order).
    available_sizes.sort(reverse=True)
    return out, available_sizes, allowed_combos
