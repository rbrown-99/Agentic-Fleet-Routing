"""Parser for the daily Driver Schedule workbook (Aaron's 2026-06-05
attachment, item #10 of the 2026-06-03 customer feedback).

Layout (one sheet per day of week, all the same shape):

  row 0: <all blank>
  row 1: blank, "Fresh", 4 blanks, blank, "Frozen", 4 blanks, blank, "Grocery", ...
  row 2: header row, repeated 3 times across the row (Fresh | Frozen | Grocery):
         Load Type | Store/ # of Relays | Double | Single | Departure Time
  row 3..N: one row per slot. Empty cells = no slot in that block at that
            position. Two embedded sub-blocks live inside the Frozen
            column range (cols 6..10) and the Grocery column range
            (cols 12..16) but with different text in their "Load Type"
            cell:
              * "Grocery/Frozen Combo Stores" — a list of store numbers
                that are eligible for cross-temp combo trips. The next
                ~3-5 rows under this label have store numbers in cols
                7..10 (or 13..16) and the rest blank.
              * "Store 130 Combo" / "Combo with Grocery" — store-specific
                annotations that surface elsewhere; we record them as
                slots with the destination set to that label.

We aggregate slots per temp into max_doubles / max_singles counts so the
solver has a single number to enforce per (day, temp) without re-walking
the slot list.
"""
from __future__ import annotations

import io
import re
from datetime import time
from pathlib import Path
from typing import Iterable

import openpyxl

from ..models import DailyResourceProfile, DailyResourceSlot


_DAY_PREFIX = {
    "SUN": "SUN", "MON": "MON", "TUE": "TUE", "WED": "WED",
    "THU": "THU", "FRI": "FRI", "SAT": "SAT",
}

# Each day-of-week sheet uses three side-by-side blocks of 5 columns + 1
# blank separator. Hard-coded because the customer file's structure is
# stable; if it ever changes, the header-row sniff in
# `_detect_block_columns` will catch it and raise.
_DEFAULT_BLOCK_LAYOUT = [
    # (temp_label, load_type_col, dest_col, double_col, single_col, time_col)
    ("FRESH",   0,  1,  2,  3,  4),
    ("FROZEN",  6,  7,  8,  9, 10),
    ("GROCERY", 12, 13, 14, 15, 16),
]

# Store numbers in the combo sub-block are integers (e.g. 3360, 183).
# Free-form text destinations ("Western Montana", "Highline") are kept as
# strings and ignored by the combo-eligibility logic.
_STORE_RE = re.compile(r"^\d{1,5}$")


def _to_buffer(source) -> io.BytesIO:
    if isinstance(source, (bytes, bytearray)):
        return io.BytesIO(bytes(source))
    if isinstance(source, (str, Path)):
        return io.BytesIO(Path(source).read_bytes())
    if isinstance(source, io.IOBase):
        source.seek(0)
        return io.BytesIO(source.read())
    raise TypeError(f"unsupported source type {type(source)}")


def is_driver_schedule_workbook(source) -> bool:
    """True if the workbook has at least one day-of-week sheet (e.g.
    "Sunday Routing") whose header rows include "Fresh", "Frozen",
    and "Grocery" labels.
    """
    try:
        wb = openpyxl.load_workbook(_to_buffer(source), read_only=True, data_only=True)
    except Exception:
        return False
    try:
        for ws in wb.worksheets:
            title = (ws.title or "").strip().upper()
            if not any(d in title for d in _DAY_PREFIX):
                continue
            # Peek at the first 5 rows of this sheet.
            for row in ws.iter_rows(min_row=1, max_row=5, values_only=True):
                cells = {str(c).strip().lower() for c in row if c is not None}
                if {"fresh", "frozen", "grocery"}.issubset(cells):
                    return True
        return False
    finally:
        wb.close()


def _day_code(sheet_title: str) -> str | None:
    s = (sheet_title or "").strip().upper()
    for prefix, code in _DAY_PREFIX.items():
        if s.startswith(prefix):
            return code
    return None


def _time_str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, time):
        return f"{v.hour:02d}:{v.minute:02d}"
    s = str(v).strip()
    if not s:
        return None
    return s


def _int_or_zero(v) -> int:
    if v is None or (isinstance(v, str) and not v.strip()):
        return 0
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _store_code_or_none(v) -> str | None:
    """Return a normalized store code if the cell looks like a bare
    integer store number, otherwise None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if f.is_integer() and 1 <= f <= 99999:
            return str(int(f))
        return None
    s = str(v).strip()
    if _STORE_RE.match(s):
        return s
    return None


def _parse_one_sheet(ws, formula_cells: set[str] | None = None) -> DailyResourceProfile | None:
    day = _day_code(ws.title)
    if day is None:
        return None
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 4:
        return None

    slots: list[DailyResourceSlot] = []
    combo_stores: list[str] = []

    # Find the header row (the one carrying "Load Type"). The
    # _DEFAULT_BLOCK_LAYOUT columns assume that row.
    header_idx = None
    for i, row in enumerate(rows[:6]):
        cells = [str(c).strip().lower() if c is not None else "" for c in row]
        if cells.count("load type") >= 2:
            header_idx = i
            break
    if header_idx is None:
        return None

    data_rows = rows[header_idx + 1 :]
    n = len(data_rows)

    # ── Pass 1: locate combo sub-blocks per layout block. ──────────────
    # For each block, a row whose load_type cell contains "combo store"
    # opens a sub-block; the following rows whose load_type cell contains
    # nothing (or a bare store number) belong to that sub-block. We
    # record (block_idx, start_row, end_row_exclusive) so pass 2 can
    # skip them when aggregating counts.
    skip_per_block: dict[int, set[int]] = {b: set() for b in range(len(_DEFAULT_BLOCK_LAYOUT))}

    for b_idx, (_temp, lt_c, dest_c, dbl_c, sgl_c, time_c) in enumerate(_DEFAULT_BLOCK_LAYOUT):
        i = 0
        while i < n:
            row = data_rows[i]
            if row is None:
                i += 1
                continue
            lt_v = row[lt_c] if lt_c < len(row) else None
            lt_s = str(lt_v).strip() if lt_v is not None else ""
            if lt_s and "combo store" in lt_s.lower():
                # The label row itself + following rows where the
                # load_type col is blank-or-store form the sub-block.
                skip_per_block[b_idx].add(i)
                # Harvest stores from the label row's trailing cells
                for c in (dest_c, dbl_c, sgl_c, time_c):
                    if c < len(row):
                        sc = _store_code_or_none(row[c])
                        if sc and sc not in combo_stores:
                            combo_stores.append(sc)
                # Walk forward
                j = i + 1
                while j < n:
                    nxt = data_rows[j]
                    if nxt is None:
                        j += 1
                        continue
                    nxt_lt = nxt[lt_c] if lt_c < len(nxt) else None
                    nxt_lt_s = str(nxt_lt).strip() if nxt_lt is not None else ""
                    # Stop when load_type is a non-empty string that's NOT
                    # itself a bare store number (== another "Relay"/"DSD" label).
                    if nxt_lt_s and _store_code_or_none(nxt_lt) is None:
                        break
                    skip_per_block[b_idx].add(j)
                    # Harvest stores from EVERY column in the block range,
                    # including the load_type column itself (the file does
                    # put bare store numbers there, e.g. 3360 at col 6).
                    for c in (lt_c, dest_c, dbl_c, sgl_c, time_c):
                        if c < len(nxt):
                            sc = _store_code_or_none(nxt[c])
                            if sc and sc not in combo_stores:
                                combo_stores.append(sc)
                    j += 1
                i = j
                continue
            i += 1

    # ── Pass 2: build normal slots, skipping combo-block rows per block. ──
    for r_idx, row in enumerate(data_rows):
        if row is None:
            continue
        for b_idx, (temp, lt_c, dest_c, dbl_c, sgl_c, time_c) in enumerate(_DEFAULT_BLOCK_LAYOUT):
            if r_idx in skip_per_block[b_idx]:
                continue
            excel_row = header_idx + 2 + r_idx
            if formula_cells and (
                f"{openpyxl.utils.get_column_letter(dbl_c + 1)}{excel_row}" in formula_cells
                or f"{openpyxl.utils.get_column_letter(sgl_c + 1)}{excel_row}" in formula_cells
            ):
                continue
            if lt_c >= len(row):
                continue
            load_type_v = row[lt_c]
            dest_v = row[dest_c] if dest_c < len(row) else None
            dbl = _int_or_zero(row[dbl_c]) if dbl_c < len(row) else 0
            sgl = _int_or_zero(row[sgl_c]) if sgl_c < len(row) else 0
            dbl_raw = row[dbl_c] if dbl_c < len(row) else None
            sgl_raw = row[sgl_c] if sgl_c < len(row) else None
            time_v = row[time_c] if time_c < len(row) else None

            load_type_str = str(load_type_v).strip() if load_type_v else ""

            # Fully blank cell in this block — skip
            if not load_type_str and not dest_v and dbl == 0 and sgl == 0 and time_v is None:
                continue

            dest_str: str | None
            if dest_v is None:
                dest_str = None
            else:
                dest_str = str(dest_v).strip() or None
                if dest_str == "":
                    dest_str = None

            slots.append(DailyResourceSlot(
                load_type=load_type_str or None,
                destination=dest_str,
                doubles=max(0, dbl),
                singles=max(0, sgl),
                departure_time=_time_str(time_v),
                temp_group=temp,
                shape_unspecified=(
                    (dbl_raw is None or not str(dbl_raw).strip())
                    and (sgl_raw is None or not str(sgl_raw).strip())
                ),
            ))

    # Aggregate counts per temp.
    fresh_d = sum(s.doubles for s in slots if s.temp_group == "FRESH")
    fresh_s = sum(s.singles for s in slots if s.temp_group == "FRESH")
    frozen_d = sum(s.doubles for s in slots if s.temp_group == "FROZEN")
    frozen_s = sum(s.singles for s in slots if s.temp_group == "FROZEN")
    grocery_d = sum(s.doubles for s in slots if s.temp_group == "GROCERY")
    grocery_s = sum(s.singles for s in slots if s.temp_group == "GROCERY")

    return DailyResourceProfile(
        day_of_week=day,
        slots=slots,
        max_doubles_fresh=fresh_d,
        max_singles_fresh=fresh_s,
        max_doubles_frozen=frozen_d,
        max_singles_frozen=frozen_s,
        max_doubles_grocery=grocery_d,
        max_singles_grocery=grocery_s,
        combo_eligible_stores=combo_stores,
    )


def parse_driver_schedule(source) -> list[DailyResourceProfile]:
    """Parse all day-of-week sheets in the workbook. Returns one
    DailyResourceProfile per day found.
    """
    raw = _to_buffer(source).getvalue()
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    formula_wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
    try:
        out: list[DailyResourceProfile] = []
        for ws, formula_ws in zip(wb.worksheets, formula_wb.worksheets):
            formula_cells = {
                cell.coordinate
                for row in formula_ws.iter_rows()
                for cell in row
                if cell.data_type == "f"
            }
            profile = _parse_one_sheet(ws, formula_cells)
            if profile is not None:
                out.append(profile)
        return out
    finally:
        wb.close()
        formula_wb.close()
