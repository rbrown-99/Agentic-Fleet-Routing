"""Parser for the customer's **Routed Order Summary** workbook.

This is the *output* side of a paired drop: the matching Routable Order
Board is the input the customer's ACI router consumed, and this summary is
the answer key it produced. Parsing it lets us benchmark our optimizer's
solution against the customer's real routing — load count, doubles share,
store groupings, trailer sets, and utilization (see
``scripts/benchmark_vs_actual.py``).

Workbook shape (sheet ``RoutedOrderSummary``)::

    Routed Order Summary
    FSH Tuesday 17:00                         Salt Lake City, Utah Batch ID : 113422
    Route  Dispatch  Location  Cube  Weight  Pallets  Total Cube  Total Weight  Total Pallets  Notes  Dry  Frz  Per  TRLR Type
    4503   18:30     2761       202   6181    2.9      2467        53159         36.6                  .14   0   .86  48
                     2061      1485  30806   20.9                                                                    28
                     3435       780  16172   12.8

Each route is a block:

* the block's **first row** carries the Route id, Dispatch datetime, the
  load Total Cube/Weight/Pallets, the Dry/Frz/Per temperature mix, the first
  store, and the first trailer length;
* **subsequent rows** carry additional stores and, for a *set of doubles*,
  the second trailer length in the ``TRLR Type`` column;
* an empty row separates blocks.

The files from October 2026 write a set of doubles as one text cell on the
block's first row (``48/28``, ``40/40``, ``45/45``, ``48/40``, ``53/28``) and a
single as ``53``; both layouts give the same trailer lengths.

A route is a **set of doubles** when two trailer lengths appear in its
block, and a **single** when only one does. This matches how the customer
counts ("11 doubles out of 18 loads").
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from pathlib import Path

import openpyxl
from pydantic import BaseModel, Field

_SUMMARY_SHEET_HINTS = {"RoutedOrderSummary", "Routed Order Summary"}
# Legacy Router writes R53 in TRLR Type for a refrigerated 53'; the load is rated as a 53'.
_REEFER_53 = re.compile(r"R53", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #

class RoutedStop(BaseModel):
    """One delivery line inside a route. ``location`` may be ``None`` for the
    second-trailer total row the customer leaves unlabelled."""
    location: str | None = None
    location_code: str | None = None  # leading token, e.g. "22940" of "22940 Everybody House"
    cube: float | None = None
    weight: float | None = None
    pallets: float | None = None
    # Cube by commodity code where the file breaks a stop down (Denver's Routed Order Detail workbook).
    commodities: dict[str, float] = Field(default_factory=dict)


class RoutedRoute(BaseModel):
    route_id: str
    dispatch: datetime | None = None
    stops: list[RoutedStop] = Field(default_factory=list)
    # 1 length for a single (e.g. [53]); 2 for a set of doubles (e.g. [48, 28]).
    trailer_lengths_ft: list[int] = Field(default_factory=list)
    # The TRLR Type cell as written when it is not plain lengths (the legacy router's "R53", a refrigerated 53'), so the load is
    # shown by its own name beside the length it is rated at.
    trailer_label: str | None = None
    total_cube: float | None = None
    total_weight: float | None = None
    total_pallets: float | None = None
    # Temperature mix of the load as reported by the customer (fractions 0..1).
    dry_fraction: float | None = None
    frozen_fraction: float | None = None
    perishable_fraction: float | None = None
    # Denver's routed files: the Notes cell ("combo") and which batch file the route came from.
    notes: str | None = None
    batch: str | None = None

    @property
    def is_double(self) -> bool:
        return len(self.trailer_lengths_ft) >= 2

    @property
    def trailer_config(self) -> str:
        """Solver-style config string, e.g. "48+28" or "53"."""
        return "+".join(str(n) for n in self.trailer_lengths_ft)

    @property
    def store_codes(self) -> list[str]:
        """Normalised codes for the *labelled* stores on this route."""
        return [s.location_code for s in self.stops if s.location_code]


class RoutedSummary(BaseModel):
    title: str | None = None
    schedule_label: str | None = None  # e.g. "FSH Tuesday 17:00"
    batch_id: str | None = None
    routes: list[RoutedRoute] = Field(default_factory=list)

    @property
    def total_routes(self) -> int:
        return len(self.routes)

    @property
    def doubles(self) -> list[RoutedRoute]:
        return [r for r in self.routes if r.is_double]

    @property
    def singles(self) -> list[RoutedRoute]:
        return [r for r in self.routes if not r.is_double]

    @property
    def store_codes(self) -> set[str]:
        return {c for r in self.routes for c in r.store_codes}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _to_workbook(source):
    if isinstance(source, (str, Path)):
        return openpyxl.load_workbook(Path(source), read_only=True, data_only=True)
    if isinstance(source, (bytes, bytearray)):
        return openpyxl.load_workbook(io.BytesIO(bytes(source)), read_only=True, data_only=True)
    if isinstance(source, io.IOBase):
        source.seek(0)
        return openpyxl.load_workbook(io.BytesIO(source.read()), read_only=True, data_only=True)
    raise TypeError(f"unsupported source type {type(source)}")


def _norm(label) -> str:
    """Collapse whitespace (incl. embedded newlines) and lowercase a header."""
    return " ".join(str(label).split()).lower()


def _num(v) -> float | None:
    """Parse a numeric cell that may be a comma-grouped string or a percent."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").rstrip("%")
    try:
        return float(s)
    except ValueError:
        return None


def _int_len(v) -> int | None:
    f = _num(v)
    return int(round(f)) if f is not None else None


def _trailer_lengths(v) -> list[int]:
    """Trailer lengths in a ``TRLR Type`` cell: one length (``53``, or the
    older one-cell-per-trailer layout), a set written ``48/28``, or ``R53``,
    which Acme says is a refrigerated 53'. Any
    other cell that does not read as lengths gives none."""
    if v is None or v == "":
        return []
    if isinstance(v, str) and _REEFER_53.fullmatch(v.strip()):
        return [53]
    if isinstance(v, str) and re.search(r"[/+]", v):
        lengths = [_int_len(part) for part in re.split(r"[/+]", v)]
        return [] if any(n is None for n in lengths) else lengths
    length = _int_len(v)
    return [] if length is None else [length]


def _trailer_label(v) -> str | None:
    """A ``TRLR Type`` cell as written when it is not plain lengths (the legacy router's "R53"), or None."""
    if v is None or (_trailer_lengths(v) and not _REEFER_53.fullmatch(str(v).strip())):
        return None
    return " ".join(str(v).split()) or None


def _code(loc) -> str | None:
    """Leading token of a store label: "22940 Everybody House" -> "22940"."""
    if loc is None:
        return None
    s = str(loc).strip()
    if not s:
        return None
    return s.split()[0]


# --------------------------------------------------------------------------- #
# Detection + parse
# --------------------------------------------------------------------------- #

def _pick_sheet(wb):
    for ws in wb.worksheets:
        if ws.title in _SUMMARY_SHEET_HINTS:
            return ws
    return wb.worksheets[0]


def is_routed_summary_workbook(source) -> bool:
    """True if the workbook looks like a Routed Order Summary (a header row
    carrying both ``Route`` and ``TRLR Type``)."""
    try:
        wb = _to_workbook(source)
    except Exception:
        return False
    try:
        ws = _pick_sheet(wb)
        for row in ws.iter_rows(values_only=True):
            labels = {_norm(c) for c in row if c is not None}
            if "route" in labels and "trlr type" in labels:
                return True
        return False
    finally:
        wb.close()


def parse_routed_summary(source) -> RoutedSummary:
    """Parse a Routed Order Summary workbook into a :class:`RoutedSummary`."""
    wb = _to_workbook(source)
    try:
        ws = _pick_sheet(wb)
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()

    # Locate the header row and map column name -> index.
    header_idx = None
    colmap: dict[str, int] = {}
    for i, row in enumerate(rows):
        labels = {_norm(c): j for j, c in enumerate(row) if c is not None}
        if "route" in labels and "trlr type" in labels:
            header_idx = i
            colmap = labels
            break
    if header_idx is None:
        raise ValueError(
            "RoutedOrderSummary: header row (with 'Route' and 'TRLR Type') not found"
        )

    c_route = colmap.get("route")
    c_disp = colmap.get("dispatch")
    c_loc = colmap.get("location")
    c_cube = colmap.get("cube")
    c_wt = colmap.get("weight")
    c_pal = colmap.get("pallets")
    c_tcube = colmap.get("total cube")
    c_twt = colmap.get("total weight")
    c_tpal = colmap.get("total pallets")
    c_dry = colmap.get("dry")
    c_frz = colmap.get("frz")
    c_per = colmap.get("per")
    c_trlr = colmap.get("trlr type")

    # Title / schedule label / batch id from the rows above the header.
    title = schedule_label = batch_id = None
    for row in rows[:header_idx]:
        for c in row:
            if not isinstance(c, str):
                continue
            s = c.strip()
            if not s:
                continue
            if s.lower().startswith("routed order summary"):
                title = s
            elif "batch id" in s.lower():
                batch_id = s.split(":", 1)[-1].strip() if ":" in s else s
            elif schedule_label is None:
                schedule_label = s

    def cell(row, c):
        return row[c] if (c is not None and c < len(row)) else None

    routes: list[RoutedRoute] = []
    cur: RoutedRoute | None = None
    for row in rows[header_idx + 1:]:
        route_val = cell(row, c_route)
        loc_val = cell(row, c_loc)
        cube_val = _num(cell(row, c_cube))
        trlr_val = cell(row, c_trlr)
        trlr_lengths = _trailer_lengths(trlr_val)

        is_blank = (
            route_val in (None, "")
            and loc_val in (None, "")
            and cube_val is None
            and not trlr_lengths
        )
        if is_blank:
            cur = None
            continue

        if route_val not in (None, ""):
            disp = cell(row, c_disp)
            cur = RoutedRoute(
                route_id=str(route_val).strip(),
                dispatch=disp if isinstance(disp, datetime) else None,
                total_cube=_num(cell(row, c_tcube)),
                total_weight=_num(cell(row, c_twt)),
                total_pallets=_num(cell(row, c_tpal)),
                dry_fraction=_num(cell(row, c_dry)),
                frozen_fraction=_num(cell(row, c_frz)),
                perishable_fraction=_num(cell(row, c_per)),
            )
            routes.append(cur)

        if cur is None:
            continue

        if (loc_val not in (None, "")) or cube_val is not None:
            cur.stops.append(RoutedStop(
                location=str(loc_val).strip() if loc_val not in (None, "") else None,
                location_code=_code(loc_val),
                cube=cube_val,
                weight=_num(cell(row, c_wt)),
                pallets=_num(cell(row, c_pal)),
            ))
        cur.trailer_lengths_ft.extend(trlr_lengths)
        if cur.trailer_label is None:
            cur.trailer_label = _trailer_label(trlr_val)

    return RoutedSummary(
        title=title,
        schedule_label=schedule_label,
        batch_id=batch_id,
        routes=routes,
    )
