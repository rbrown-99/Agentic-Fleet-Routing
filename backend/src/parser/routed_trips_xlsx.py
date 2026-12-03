"""Parser for the customer's **ACI Legacy Router "RoutedTrips"** export.

This is the second answer-key format the customer has sent. It differs from
``routed_summary_xlsx`` in one way that matters enormously for benchmarking:
**one physical load appears as several rows when it is flown as a relay.**

Workbook shape (sheet ``RoutedTrips``)::

    ROUTED TRIPS SUMMARY          Start Date: 2026-08-20   Site: Salt Lake City
                                  End Date:   2026-08-20
    TRIP ID   RTE NUM  RTE GP  PLAN DISP  DELIVERY SEQUENCE ...  WEIGHT  CUBES  ...  MILES
    2901555   6522     FSH     ...        52-DC | Bliss Relay     56743   2382       693.87
    2901561   6522R    FSH     ...        66-DC | Bliss Relay     56743   2382       693.87
    ...
                               GRAND TOTAL:                     2121172  94421     34842.22

``6522`` and ``6522R`` are the two driver legs of a single load. The customer
repeats the *whole trip's* weight, cube and mileage on every leg, so the
sheet's ``GRAND TOTAL`` row double- and triple-counts relayed loads. On the
2026-08-20 perishable batch the grand total reads 34,842.22 miles while the
true figure is 18,285.31 - a 90% overstatement.

Collapsing the ``R``/``R1`` suffix off ``RTE NUM`` recovers the real load
count and mileage. Verified against the matching "Routed Batch Statistics and
Costing" PDF, whose *Post Total Miles* equals the collapsed figure exactly.

Denver's exports have no relay legs but leave blank
rows between trips, mark the last delivery ``-CU``, prefix some stores ``R``
and sometimes list nodes after the ``-CU`` stop; ``stops`` reads the plain
store codes up to that stop. Acme said in fleet operating policy that ``R`` marks a
store with a delivery curfew (no deliveries from 10 PM to 6 AM) and ``-CU``
the cleanup stop (dunnage and salvage), always the nose store;
``curfew_stores`` and ``cleanup_store`` keep both. Whether the nodes after the
``-CU`` stop are pickups is still open, so they stay out of ``stops``.
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from pathlib import Path

import openpyxl
from pydantic import BaseModel, Field

_TRIPS_SHEET_HINTS = {"RoutedTrips", "Routed Trips"}

# "6522R" and "6505R1" are relay legs of loads "6522" and "6505".
_RELAY_SUFFIX = re.compile(r"R\d*$", re.IGNORECASE)

# Denver exports mark the last delivery "2910-CU" and prefix some stores with
# "R" ("R803"); both decorate an ordinary store code. Operating policy:
# R is a 10 PM-6 AM delivery curfew; -CU is the cleanup (dunnage and salvage)
# stop, always the nose store.
_LAST_DELIVERY_MARK = re.compile(r"-CU$", re.IGNORECASE)
_STORE_PREFIX = re.compile(r"^R(?=\d+$)", re.IGNORECASE)

# Handoff nodes are named, not numbered like stores.
_YARD_HINTS = (
    "relay", "swap", "yard", "flying j", "travel center", "travel plaza",
    "truck stop", "pilot", "break sets",
)


class RoutedLeg(BaseModel):
    """One driver stint. Several legs make up one relayed load."""
    trip_id: str
    route_number: str
    route_group: str | None = None
    dispatch: datetime | None = None
    sequence: list[str] = Field(default_factory=list)
    weight: float | None = None
    cube: float | None = None
    miles: float | None = None
    # Shares of the trip's cube by commodity (% DRY, % PER, % FRZ), when present.
    dry_share: float | None = None
    perishable_share: float | None = None
    frozen_share: float | None = None

    @property
    def origin(self) -> str | None:
        return self.sequence[0] if self.sequence else None


class RoutedLoad(BaseModel):
    """One physical load, with its relay legs collapsed together."""
    load_id: str
    legs: list[RoutedLeg] = Field(default_factory=list)

    @property
    def leg_count(self) -> int:
        return len(self.legs)

    @property
    def is_relay(self) -> bool:
        return len(self.legs) > 1

    @property
    def driver_count(self) -> int:
        return len(self.legs)

    def _first(self, attr: str) -> float | None:
        for leg in self.legs:
            value = getattr(leg, attr)
            if value is not None:
                return value
        return None

    @property
    def weight(self) -> float | None:
        """Trip weight. Repeated on every leg, so take it once."""
        return self._first("weight")

    @property
    def cube(self) -> float | None:
        return self._first("cube")

    @property
    def miles(self) -> float | None:
        return self._first("miles")

    @property
    def route_group(self) -> str | None:
        return self.legs[0].route_group if self.legs else None

    @property
    def dry_share(self) -> float | None:
        return self._first("dry_share")

    @property
    def perishable_share(self) -> float | None:
        return self._first("perishable_share")

    @property
    def frozen_share(self) -> float | None:
        return self._first("frozen_share")

    @property
    def curfew_stores(self) -> list[str]:
        """Delivery stores printed with an ``R`` prefix, as plain store codes."""
        found: list[str] = []
        for leg in self.legs:
            for node in _deliveries(leg.sequence):
                if _STORE_PREFIX.match(_LAST_DELIVERY_MARK.sub("", str(node).strip())):
                    code = store_code(node)
                    if code not in found:
                        found.append(code)
        return found

    @property
    def cleanup_store(self) -> str | None:
        """The store marked ``-CU``, as a plain store code."""
        for leg in self.legs:
            for node in leg.sequence:
                if _LAST_DELIVERY_MARK.search(str(node).strip()):
                    return store_code(node)
        return None

    @property
    def delivery_sequence(self) -> list[str]:
        """Delivery stops in driving order up to the ``-CU`` stop, as plain
        store codes; a store visited twice appears twice."""
        sequence: list[str] = []
        for leg in self.legs:
            for node in _deliveries(leg.sequence):
                code = store_code(node)
                if not sequence or sequence[-1] != code:
                    sequence.append(code)
        return sequence

    @property
    def stops(self) -> list[str]:
        """Delivery nodes across all legs, excluding depots, handoff yards and
        anything listed after a stop marked ``-CU``, as plain store codes."""
        seen: list[str] = []
        for leg in self.legs:
            for node in _deliveries(leg.sequence):
                code = store_code(node)
                if code not in seen:
                    seen.append(code)
        return seen

    @property
    def nodes_after_last_delivery(self) -> list[str]:
        """Nodes a Denver export lists after the stop marked ``-CU``: vendor
        codes, 'Hungenberg' (a backhaul, Acme 2026-10-08) and sometimes
        store codes. Whether they are pickups is unconfirmed."""
        nodes: list[str] = []
        for leg in self.legs:
            marked = False
            for node in leg.sequence:
                text = str(node).strip()
                if marked and text and not text.upper().endswith("-DC") and text not in nodes:
                    nodes.append(text)
                marked = marked or bool(_LAST_DELIVERY_MARK.search(text))
        return nodes

    @property
    def handoff_nodes(self) -> list[str]:
        nodes: list[str] = []
        for leg in self.legs:
            for node in leg.sequence:
                low = str(node).strip().lower()
                if any(hint in low for hint in _YARD_HINTS) and node not in nodes:
                    nodes.append(str(node).strip())
        return nodes


class RoutedTrips(BaseModel):
    site: str | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    loads: list[RoutedLoad] = Field(default_factory=list)
    # As printed on the sheet. Double-counts relay legs; kept only so callers
    # can show the discrepancy rather than silently disagree with the customer.
    reported_total_miles: float | None = None
    reported_total_weight: float | None = None
    reported_total_cube: float | None = None

    @property
    def total_loads(self) -> int:
        return len(self.loads)

    @property
    def total_legs(self) -> int:
        return sum(load.leg_count for load in self.loads)

    @property
    def relayed_loads(self) -> list[RoutedLoad]:
        return [load for load in self.loads if load.is_relay]

    @property
    def total_miles(self) -> float:
        return round(sum(load.miles or 0.0 for load in self.loads), 2)

    @property
    def total_weight(self) -> float:
        return round(sum(load.weight or 0.0 for load in self.loads), 2)

    @property
    def total_cube(self) -> float:
        return round(sum(load.cube or 0.0 for load in self.loads), 2)

    @property
    def store_codes(self) -> set[str]:
        return {stop for load in self.loads for stop in load.stops}


def _to_workbook(source):
    if isinstance(source, (str, Path)):
        return openpyxl.load_workbook(Path(source), read_only=True, data_only=True)
    if isinstance(source, (bytes, bytearray)):
        return openpyxl.load_workbook(io.BytesIO(bytes(source)), read_only=True, data_only=True)
    if isinstance(source, io.IOBase):
        source.seek(0)
        return openpyxl.load_workbook(source, read_only=True, data_only=True)
    raise TypeError(f"unsupported source type: {type(source)!r}")


def _num(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("$", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def store_code(node: str) -> str:
    """'2910-CU' -> '2910' and 'R803' -> '803'; other nodes unchanged."""
    return _STORE_PREFIX.sub("", _LAST_DELIVERY_MARK.sub("", str(node).strip()))


def _deliveries(sequence: list[str]) -> list[str]:
    """Delivery stops in one leg: no depots, handoff yards, or nodes after '-CU'."""
    stops: list[str] = []
    for node in sequence:
        text = str(node).strip()
        low = text.lower()
        if text and not text.upper().endswith("-DC") and not any(h in low for h in _YARD_HINTS):
            stops.append(text)
        if _LAST_DELIVERY_MARK.search(text):
            break
    return stops


def is_routed_trips_workbook(source) -> bool:
    try:
        wb = _to_workbook(source)
    except Exception:
        return False
    try:
        if any(name in _TRIPS_SHEET_HINTS for name in wb.sheetnames):
            return True
        for ws in wb.worksheets:
            for row in ws.iter_rows(max_row=12, values_only=True):
                joined = " ".join(_text(c).upper() for c in row)
                if "TRIP ID" in joined and "RTE NUM" in joined:
                    return True
        return False
    finally:
        wb.close()


def _pick_sheet(wb):
    for name in wb.sheetnames:
        if name in _TRIPS_SHEET_HINTS:
            return wb[name]
    return wb.worksheets[0]


def _find_header(rows) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(rows):
        upper = [_text(c).upper() for c in row]
        if "TRIP ID" in upper and "RTE NUM" in upper:
            columns = {name: i for i, name in enumerate(upper) if name}
            return index, columns
    raise ValueError("RoutedTrips sheet has no 'TRIP ID' / 'RTE NUM' header row")


def parse_routed_trips(source) -> RoutedTrips:
    """Parse a Legacy Router RoutedTrips export, collapsing relay legs into loads."""
    wb = _to_workbook(source)
    try:
        ws = _pick_sheet(wb)
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    header_row, columns = _find_header(rows)

    trips = RoutedTrips()
    for row in rows[:header_row]:
        for i, cell in enumerate(row):
            label = _text(cell).rstrip(":").upper()
            following = _text(row[i + 2]) if i + 2 < len(row) else ""
            raw = row[i + 2] if i + 2 < len(row) else None
            if label == "START DATE" and isinstance(raw, datetime):
                trips.start_date = raw
            elif label == "END DATE" and isinstance(raw, datetime):
                trips.end_date = raw
            elif _text(cell).upper().startswith("SITE:"):
                trips.site = _text(cell)[5:].strip() or following

    def at(row, name: str):
        i = columns.get(name)
        return row[i] if i is not None and i < len(row) else None

    order: list[str] = []
    by_load: dict[str, RoutedLoad] = {}
    for row in rows[header_row + 1:]:
        # Denver exports leave blank rows between trips.
        if not row or not any(_text(cell) for cell in row):
            continue
        trip_id = _text(at(row, "TRIP ID"))
        route_number = _text(at(row, "RTE NUM"))
        if _text(row[0]).upper().startswith("GRAND") or any(
            _text(c).upper().startswith("GRAND TOTAL") for c in row
        ):
            trips.reported_total_weight = _num(at(row, "WEIGHT"))
            trips.reported_total_cube = _num(at(row, "CUBES"))
            trips.reported_total_miles = _num(at(row, "MILES"))
            continue
        if not trip_id or not route_number:
            continue

        # The whole route path lives in one pipe-delimited cell.
        sequence = [part.strip() for part in _text(at(row, "DELIVERY SEQUENCE")).split("|")
                    if part.strip()]

        dispatch = at(row, "PLAN DISP")
        leg = RoutedLeg(
            trip_id=trip_id,
            route_number=route_number,
            route_group=_text(at(row, "RTE GP")) or None,
            dispatch=dispatch if isinstance(dispatch, datetime) else None,
            sequence=sequence,
            weight=_num(at(row, "WEIGHT")),
            cube=_num(at(row, "CUBES")),
            miles=_num(at(row, "MILES")),
            dry_share=_num(at(row, "% DRY")),
            perishable_share=_num(at(row, "% PER")),
            frozen_share=_num(at(row, "% FRZ")),
        )

        load_id = _RELAY_SUFFIX.sub("", route_number) or route_number
        if load_id not in by_load:
            by_load[load_id] = RoutedLoad(load_id=load_id)
            order.append(load_id)
        by_load[load_id].legs.append(leg)

    trips.loads = [by_load[load_id] for load_id in order]
    return trips
