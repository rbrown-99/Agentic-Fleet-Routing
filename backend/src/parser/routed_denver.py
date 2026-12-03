"""Parser for the files Legacy Router produces for Acme Denver's routed batches.

Acme Denver sent two layouts in fleet operating policy and they describe the same routes:

* the routed **CSV** (``10.23 grocery.csv``): one row per delivery with ``Route``, ``Dispatch_Date_Time``,
  ``Location1`` (the store), ``Cube``, ``Weight``, ``Pallets`` and, on the route's first row, the load's
  ``Total_Cube``, ``Total_Weight``, ``Total_Pallets``, ``Notes`` ("combo"), the ``Dry2``/``Freezer2``/``Perishable3``
  shares and the ``TrailerTypeCode`` (``R53``, or ``R26`` for the Acme Express truck);
* the **Routed Order Detail** workbook (sheet ``RoutedOrderDetail``): the same loads as a block per route, with each
  store's cube broken out by commodity (``GRO``, ``VAR``, ``PON``, ``CIG`` ...) on the rows under it.

Both give the Routed Order Summary shape the SLC comparison already reads (a route, its stores in delivery order, the
load's cube, weight and pallets), so a Denver file becomes a :class:`RoutedSummary` and the same readers work on it.
A batch is one file: Legacy Router routes Grocery, Mix (the Fresh board with Milk) and Frozen as separate batches.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime

import openpyxl

from .routed_summary_xlsx import RoutedRoute, RoutedStop, RoutedSummary, _norm, _num

_CSV_REQUIRED = {"route", "location1", "cube", "weight"}
_DETAIL_SHEET = "RoutedOrderDetail"
_DISPATCH_FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
_TRAILER_CODE = re.compile(r"R?(\d+)", re.IGNORECASE)

# A file name or schedule label says which batch it is: "10.23 grocery.csv", "GRO Thursday 10:00".
_BATCH_WORDS = (
    ("frozen", {"frozen", "frz"}),
    ("grocery", {"grocery", "gro"}),
    ("mix", {"mix", "milk", "fresh"}),
)


def batch_of(*texts: str | None) -> str | None:
    """``grocery``, ``mix`` or ``frozen`` from a file name or a schedule label, or None."""
    for text in texts:
        words = set(re.findall(r"[a-z]+", (text or "").lower()))
        for batch, names in _BATCH_WORDS:
            if words & names:
                return batch
    return None


def _dispatch(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    for fmt in _DISPATCH_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _share(value) -> float | None:
    number = _num(value)
    return None if number is None else number


def _trailer(code) -> tuple[str | None, list[int]]:
    """The trailer code as written and, when it reads as ``R53`` or ``53``, its length in feet."""
    label = " ".join(str(code or "").split()) or None
    match = _TRAILER_CODE.fullmatch(label) if label else None
    return label, [int(match.group(1))] if match else []


def _finish(route: RoutedRoute) -> RoutedRoute:
    """A route whose file gave no totals carries the sum of its stops; a Acme Express route with no trailer is an R26."""
    if route.total_cube is None:
        route.total_cube = round(sum(stop.cube or 0.0 for stop in route.stops), 1)
    if route.total_weight is None:
        route.total_weight = round(sum(stop.weight or 0.0 for stop in route.stops), 1)
    if route.total_pallets is None:
        route.total_pallets = round(sum(stop.pallets or 0.0 for stop in route.stops), 1)
    # The Routed Order Detail has no trailer column. Legacy Router marks the Acme Express truck DMART in Notes in both layouts and
    # gives it R26 in the CSV (3530 on 10/20, 5532 on 10/29), so a route marked DMART with no trailer is read as the R26 it
    # is, and the two layouts of one batch are audited the same way.
    if route.trailer_label is None and "DMART" in (route.notes or "").upper():
        route.trailer_label, route.trailer_lengths_ft = _trailer("R26")
    return route


def parse_denver_csv(data: bytes, filename: str | None = None) -> RoutedSummary:
    """Parse one of the legacy router's Denver routed CSVs."""
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace"), newline=""))
    fields = {_norm(name): name for name in (reader.fieldnames or []) if name}
    if not _CSV_REQUIRED <= set(fields):
        raise ValueError("the legacy router's Denver routed CSV needs the columns Route, Location1, Cube and Weight")

    def cell(row: dict, key: str):
        name = fields.get(key)
        return row.get(name) if name else None

    batch = batch_of(filename)
    routes: dict[str, RoutedRoute] = {}
    for row in reader:
        route_id = str(cell(row, "route") or "").strip()
        code = str(cell(row, "location1") or "").strip()
        if not route_id or not code:
            continue
        route = routes.get(route_id)
        if route is None:
            route = routes[route_id] = RoutedRoute(
                route_id=route_id, dispatch=_dispatch(cell(row, "dispatch_date_time")), batch=batch,
            )
        route.stops.append(RoutedStop(
            location=code, location_code=code, cube=_num(cell(row, "cube")), weight=_num(cell(row, "weight")),
            pallets=_num(cell(row, "pallets")),
        ))
        if route.total_cube is None and _num(cell(row, "total_cube")) is not None:
            route.total_cube = _num(cell(row, "total_cube"))
            route.total_weight = _num(cell(row, "total_weight"))
            route.total_pallets = _num(cell(row, "total_pallets"))
            route.dry_fraction = _share(cell(row, "dry2"))
            route.frozen_fraction = _share(cell(row, "freezer2"))
            route.perishable_fraction = _share(cell(row, "perishable3"))
        if route.notes is None and str(cell(row, "notes") or "").strip():
            route.notes = str(cell(row, "notes")).strip()
        if route.trailer_label is None and str(cell(row, "trailertypecode") or "").strip():
            route.trailer_label, route.trailer_lengths_ft = _trailer(cell(row, "trailertypecode"))
    return RoutedSummary(
        title=filename, schedule_label=batch, routes=[_finish(route) for route in routes.values()],
    )


def parse_denver_detail(data: bytes, filename: str | None = None) -> RoutedSummary:
    """Parse the legacy router's Routed Order Detail workbook for a Denver batch."""
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = workbook[_DETAIL_SHEET] if _DETAIL_SHEET in workbook.sheetnames else workbook.worksheets[0]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()

    header_at, columns = None, {}
    for index, row in enumerate(rows):
        labels = {_norm(value): at for at, value in enumerate(row) if value not in (None, "")}
        if {"route", "location", "commodity"} <= set(labels):
            header_at, columns = index, labels
            break
    if header_at is None:
        raise ValueError("the legacy router's Routed Order Detail needs a header row with Route, Location and Commodity")

    label = title = None
    for row in rows[:header_at]:
        for value in row:
            text = str(value or "").strip()
            if not text:
                continue
            if text.lower().startswith("routed order detail"):
                title = text
            elif label is None and not text.lower().endswith("batch"):
                label = text
    batch = batch_of(filename, label)

    def at(row: list, name: str):
        column = columns.get(name)
        return row[column] if column is not None and column < len(row) else None

    routes: list[RoutedRoute] = []
    route: RoutedRoute | None = None
    stop: RoutedStop | None = None
    for row in rows[header_at + 1:]:
        code = str(at(row, "location") or "").strip()
        commodity = str(at(row, "commodity") or "").strip()
        route_id = str(at(row, "route") or "").strip()
        if code:
            if route_id:
                route = RoutedRoute(route_id=route_id, dispatch=_dispatch(at(row, "dispatch")), batch=batch)
                routes.append(route)
            if route is None:
                continue
            stop = RoutedStop(
                location=code, location_code=code, cube=_num(at(row, "cube")), weight=_num(at(row, "weight")),
                pallets=_num(at(row, "pallets")),
            )
            route.stops.append(stop)
            if route.total_cube is None and _num(at(row, "total cube")) is not None:
                route.total_cube = _num(at(row, "total cube"))
                route.total_weight = _num(at(row, "total weight"))
                route.total_pallets = _num(at(row, "total pallets"))
                route.dry_fraction = _share(at(row, "dry"))
                route.frozen_fraction = _share(at(row, "frz"))
                route.perishable_fraction = _share(at(row, "per"))
            if route.notes is None and str(at(row, "notes") or "").strip():
                route.notes = str(at(row, "notes")).strip()
        elif commodity and stop is not None:
            stop.commodities[commodity] = round(stop.commodities.get(commodity, 0.0) + (_num(at(row, "cube")) or 0.0), 1)
    return RoutedSummary(title=title or filename, schedule_label=label or batch, routes=[_finish(r) for r in routes])


def parse_denver_routed(data: bytes, filename: str | None = None) -> RoutedSummary:
    """Parse either Denver layout; an Excel workbook (a zip) is the Routed Order Detail, anything else the CSV."""
    if data.startswith(b"PK"):
        return parse_denver_detail(data, filename)
    return parse_denver_csv(data, filename)
