"""Parser for the legacy router's **Daily Routing Summary** workbook (the "Acme Fresh Daily Routing Summary").

It rolls a day's routes up by route group and by the length of each load's lead trailer (sheet
``DailyRoutingSummary``, as in the 2026-10-15 file)::

    Daily Routing Summary
    Salt Lake City, Utah - Start Date: October 15, 2026  End Date: October 15, 2026
    Rte Grp  Trailer  Hidden Trips  Shown Trips  Stops  Miles    Hours   Weight  Cases  Pal.  Cube   ...
             40                     4            14     4420.42  94.03   248937  14966  161   11102
             45                     1            4      700.11   16.05   69141   3821   43    3047
             48                     7            27     7249.05  150.25  407687  26384  273   18244
             53                     9            21     6210.61  134.87  414952  25594  269   18458
    FSH      TOTAL:                 21           66     18580.19 395.2   1140717 70765  746   50851
    GRAND TOTAL:                    21           66     18580.19 395.2   1140717 70765  746   50851

A load is filed under its lead trailer's length (a 48/28 set is a 48) and a store counts as a stop once for each
trailer it is delivered from: the trailer rows of that file recompute exactly from its Routed Order Summary. The
route group is named on its TOTAL row, after its trailer rows, so a row belongs to the group whose TOTAL follows it;
Copilot's own DailyRoutingSummary sheet names the group on every row, and both read the same. The columns after
Cube (the per-trip averages, Trailer Capacity, Cube Pct) are derived and ignored.

The reader is tolerant: columns are found by their header text wherever they sit, a trailer may be text or a number,
numbers may be text with commas, a total may be one cell (``FSH TOTAL:``) or two, and any other row is skipped. A
workbook with no such header is not a Daily Routing Summary and raises ``ValueError``.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from pydantic import BaseModel, Field

from .routed_summary_xlsx import _norm, _num, _to_workbook

# The header text of each column, as ``_norm`` writes it.
_COLUMNS = {
    "group": ("rte grp", "rte gp", "rte group", "route group"),
    "trailer": ("trailer", "trailer length"),
    "hidden_trips": ("hidden trips",),
    "trips": ("shown trips", "trips"),
    "stops": ("stops",),
    "miles": ("miles",),
    "hours": ("hours",),
    "weight": ("weight",),
    "cases": ("cases",),
    "pallets": ("pal.", "pal", "pallets"),
    "cube": ("cube", "cubes"),
}
_FIGURES = tuple(key for key in _COLUMNS if key not in ("group", "trailer"))
# A Daily Routing Summary is a few dozen rows. In read-only mode every row is padded to the width its sheet declares, so a tiny file
# that declares a huge sheet could ask for gigabytes: the read stops at these limits.
_MAX_ROWS = 2000
_MAX_COLUMNS = 60
_MAX_SHEETS = 12
_GRAND_TOTAL = re.compile(r"grand\s+total", re.IGNORECASE)
_TOTAL = re.compile(r"^(?:(?P<group>.*?)\s+)?total:?$", re.IGNORECASE)
_START = re.compile(
    r"(?:(?P<site>.*?)\s*-\s*)?Start Date:\s*(?P<start>[A-Za-z]+\.?\s+\d{1,2},\s*\d{4})"
    r"(?:\s*End Date:\s*(?P<end>[A-Za-z]+\.?\s+\d{1,2},\s*\d{4}))?",
    re.IGNORECASE,
)
# Other names for the route groups Acme uses: the board codes (FRE, FRO) and the spelled-out commodities.
_ALIASES = {
    "FRE": "FSH", "FRESH": "FSH", "FRO": "FRZ", "FROZEN": "FRZ", "FRZN": "FRZ", "GRC": "GRO", "GROCERY": "GRO",
}


def normalize_group(code: str) -> str:
    """A route group as the report names it: upper case, with the board's and the long names mapped to
    FSH (Fresh), FRZ (Frozen) and GRO (Grocery)."""
    key = " ".join(str(code).split()).upper()
    return _ALIASES.get(key, key)


class DailyRow(BaseModel):
    """One row of the summary. Every figure is None where the cell is empty or not a number."""
    trips: float | None = None          # Shown Trips: a load is one trip, a relayed load too
    hidden_trips: float | None = None
    stops: float | None = None
    miles: float | None = None
    hours: float | None = None
    weight: float | None = None
    cases: float | None = None
    pallets: float | None = None
    cube: float | None = None


class DailyGroupRows(BaseModel):
    group: str
    # Trailer length in feet -> that length's row.
    rows: dict[int, DailyRow] = Field(default_factory=dict)
    # The group's TOTAL row; None when the file has none.
    total: DailyRow | None = None


class DailySummary(BaseModel):
    title: str | None = None
    site: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    groups: list[DailyGroupRows] = Field(default_factory=list)
    grand_total: DailyRow | None = None


def add_rows(rows: list[DailyRow]) -> DailyRow:
    """Rows added up; a figure is None when no row has it."""
    total = DailyRow()
    for key in _FIGURES:
        values = [getattr(row, key) for row in rows if getattr(row, key) is not None]
        if values:
            setattr(total, key, sum(values))
    return total


def group_total(group: DailyGroupRows) -> DailyRow:
    """The group's TOTAL row, or its trailer rows added up when the file has no TOTAL row."""
    return group.total if group.total is not None else add_rows(list(group.rows.values()))


def _day(text: str | None) -> date | None:
    if not text:
        return None
    cleaned = " ".join(text.replace(".", "").replace(",", ", ").split()).replace(" ,", ",")
    for pattern in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(cleaned, pattern).date()
        except ValueError:
            continue
    return None


def _length(value) -> int | None:
    """A trailer cell's length in feet: ``40``, ``"40"``, ``"40'"`` or ``"48 ft"``; None for anything else."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() and 10 <= value <= 100 else None
    found = re.fullmatch(r"\s*(\d{2,3})\s*(?:'|ft|feet)?\s*", str(value), re.IGNORECASE)
    return int(found[1]) if found else None


def _find_header(rows: list[list]) -> tuple[int, dict[str, int]] | None:
    for index, row in enumerate(rows):
        labels = {_norm(cell): column for column, cell in enumerate(row) if isinstance(cell, str) and cell.strip()}
        columns = {
            key: column
            for key, names in _COLUMNS.items()
            if (column := next((labels[name] for name in names if name in labels), None)) is not None
        }
        if {"trailer", "trips", "stops"} <= columns.keys():
            return index, columns
    return None


def _sheet_rows(ws) -> list[list]:
    return [list(row) for row in ws.iter_rows(max_row=_MAX_ROWS, max_col=_MAX_COLUMNS, values_only=True)]


def parse_daily_routing_summary(source) -> DailySummary:
    """Read a Daily Routing Summary workbook (bytes, a path or a file object)."""
    wb = _to_workbook(source)
    try:
        worksheets = wb.worksheets[:_MAX_SHEETS]
        sheets = [_sheet_rows(ws) for ws in worksheets]
        names = [ws.title for ws in worksheets]
    finally:
        wb.close()
    # The sheet Legacy Router names DailyRoutingSummary first, then any other sheet that has the columns.
    order = sorted(range(len(sheets)), key=lambda i: _norm(names[i]).replace(" ", "") != "dailyroutingsummary")
    found = next(((i, header) for i in order if (header := _find_header(sheets[i])) is not None), None)
    if found is None:
        raise ValueError(
            "Daily Routing Summary: header row (with Trailer, Shown Trips and Stops columns) not found"
        )
    rows = sheets[found[0]]
    header_index, columns = found[1]

    summary = DailySummary()
    for row in rows[:header_index]:
        for cell in row:
            if not isinstance(cell, str) or not cell.strip():
                continue
            text = " ".join(cell.split())
            if summary.title is None and text.lower().startswith("daily routing summary"):
                summary.title = text
            dates = _START.search(text)
            if dates and summary.start_date is None:
                summary.start_date = _day(dates["start"])
                summary.end_date = _day(dates["end"])
                summary.site = (dates["site"] or "").strip() or None

    def cell(row: list, key: str):
        column = columns.get(key)
        return row[column] if column is not None and column < len(row) else None

    def figures(row: list) -> DailyRow:
        return DailyRow(**{key: _num(cell(row, key)) for key in _FIGURES if key in columns})

    def label(row: list, key: str) -> str:
        value = cell(row, key)
        return " ".join(value.split()) if isinstance(value, str) else ""

    groups: dict[str, DailyGroupRows] = {}
    # Trailer rows read since the last TOTAL: (own group or "", length, row).
    waiting: list[tuple[str, int, DailyRow]] = []

    def file_waiting(default: str) -> None:
        for own, length, row in waiting:
            name = normalize_group(own or default)
            members = groups.setdefault(name, DailyGroupRows(group=name))
            # A length listed twice in a group adds up, so no load is lost.
            members.rows[length] = add_rows([members.rows[length], row]) if length in members.rows else row
        waiting.clear()

    for row in rows[header_index + 1:]:
        text = [" ".join(value.split()) for value in row if isinstance(value, str) and value.strip()]
        if any(_GRAND_TOTAL.search(item) for item in text):
            file_waiting("")
            summary.grand_total = figures(row)
            continue
        total = next((m for m in (_TOTAL.match(label(row, "trailer")), _TOTAL.match(label(row, "group"))) if m), None)
        if total is not None:
            named = total["group"] or label(row, "group") or label(row, "trailer").replace(":", "")
            own_names = [own for own, _, _ in waiting if own]
            name = normalize_group(named if named.upper() != "TOTAL" else (own_names[0] if own_names else "?"))
            file_waiting(name)
            groups.setdefault(name, DailyGroupRows(group=name)).total = figures(row)
            continue
        length = _length(cell(row, "trailer"))
        if length is not None:
            waiting.append((label(row, "group"), length, figures(row)))
    file_waiting("?")

    summary.groups = list(groups.values())
    if not summary.groups and summary.grand_total is None:
        raise ValueError("Daily Routing Summary: no trailer or total rows found")
    return summary


def is_daily_routing_summary_workbook(source) -> bool:
    """True if the workbook has a Daily Routing Summary's header row."""
    try:
        wb = _to_workbook(source)
    except Exception:  # noqa: BLE001 - anything unreadable is simply not one
        return False
    try:
        return any(_find_header(_sheet_rows(ws)) is not None for ws in wb.worksheets[:_MAX_SHEETS])
    finally:
        wb.close()
