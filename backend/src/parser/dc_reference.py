"""Versioned reference packages for DC profiles planned by routing session.

Denver's reference data arrives as three customer workbooks: a store list, the
Legacy Router Retail Delivery Schedule and the DC's Daily Routing Sequence. The
adapters below normalize them into one JSON package that ships with the backend
(``sample_data/dc_profiles/``); ``scripts/build_dc_reference.py`` regenerates
it. Uploading any of the three workbooks replaces that component for one run,
so a newer customer schedule never needs a code change.

Street addresses are not retained: routing needs coordinates, and the store
description comes from each order board's Dest Desc.
"""
from __future__ import annotations

import hashlib
import io
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path
from typing import Literal

import openpyxl
from pydantic import BaseModel, Field, model_serializer, model_validator

from ..models import (
    ConstraintBundle,
    CubeDegradation,
    DcRoutingSession,
    Location,
    TrailerConfig,
)
from .dc_boards import DcBoardAnalysis

SCHEMA_VERSION = "acme.dc-reference/v1"
WEEKDAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
Component = Literal["store_list", "delivery_schedule", "dispatch_sequence"]
COMPONENT_LABELS: dict[str, str] = {
    "store_list": "store list",
    "delivery_schedule": "Legacy Router Retail Delivery Schedule",
    "dispatch_sequence": "Daily Routing Sequence",
}
_DAY_MINUTES = 24 * 60


class DcDepot(BaseModel):
    location_code: str
    name: str
    city: str
    state: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    time_zone: str
    coordinate_source: str


class DcEquipment(BaseModel):
    trailer_config: str
    description: str
    max_weight_lbs: float = Field(gt=0)
    max_cube: float = Field(gt=0)
    max_stops: int = Field(gt=0)
    frozen_only_max_stops: int | None = Field(default=None, gt=0)
    source: str


class DcStore(BaseModel):
    code: str
    city: str
    state: str
    zip: str = ""
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    # Stores absent from the store list keep the delivery schedule's point.
    source: Literal["store_list", "delivery_schedule"] = "store_list"


class DeliveryWindow(BaseModel):
    """One Legacy Router window row. Serialized as ``"09:00 09:00-23:59"``
    (route-cycle dispatch, then open-close; ``"+1"`` marks a later open day)."""
    dispatch: str
    open: str
    close: str
    open_day_offset: int = Field(default=0, ge=0, le=6)

    @model_validator(mode="before")
    @classmethod
    def _from_text(cls, value):
        if not isinstance(value, str):
            return value
        parts = value.split()
        offset = 0
        if len(parts) == 3 and parts[1].startswith("+"):
            offset = int(parts[1][1:])
            parts = [parts[0], parts[2]]
        if len(parts) != 2 or "-" not in parts[1]:
            raise ValueError(f"invalid delivery window {value!r}")
        opens, closes = parts[1].split("-", 1)
        return {"dispatch": parts[0], "open": opens, "close": closes, "open_day_offset": offset}

    @model_serializer
    def _to_text(self) -> str:
        offset = f" +{self.open_day_offset}" if self.open_day_offset else ""
        return f"{self.dispatch}{offset} {self.open}-{self.close}"

    def minutes(self) -> tuple[int, int, int]:
        """(dispatch, open, close) in minutes after dispatch-day midnight."""
        dispatch = _hhmm_minutes(self.dispatch)
        opens = self.open_day_offset * _DAY_MINUTES + _hhmm_minutes(self.open)
        closes = self.open_day_offset * _DAY_MINUTES + _hhmm_minutes(self.close)
        if closes <= opens:
            closes += _DAY_MINUTES
        return dispatch, opens, closes


class ReferenceSource(BaseModel):
    component: Component
    name: str
    sha256: str
    bytes: int


class DcReferencePackage(BaseModel):
    schema_version: str = SCHEMA_VERSION
    profile_id: str
    version: str
    dc: DcDepot
    equipment: DcEquipment
    sources: list[ReferenceSource]
    stores: list[DcStore]
    # store code -> route group (FRZ/GRO/MIX) -> dispatch weekday -> window
    delivery_windows: dict[str, dict[str, dict[str, DeliveryWindow]]]
    # dispatch weekday -> wave ("day"/"night") -> planned-ready times
    dispatch_sequence: dict[str, dict[str, list[str]]] = Field(default_factory=dict)

    def window(self, code: str, group: str, weekday: str) -> DeliveryWindow | None:
        return self.delivery_windows.get(code, {}).get(group, {}).get(weekday)

    def typical_window(self, group: str, weekday: str) -> DeliveryWindow | None:
        counts = Counter(
            (w.dispatch, w.open, w.close, w.open_day_offset)
            for by_group in self.delivery_windows.values()
            if (w := by_group.get(group, {}).get(weekday)) is not None
        )
        if not counts:
            return None
        dispatch, opens, closes, offset = counts.most_common(1)[0][0]
        return DeliveryWindow(dispatch=dispatch, open=opens, close=closes, open_day_offset=offset)


# --------------------------------------------------------------------------- #
# Cell helpers
# --------------------------------------------------------------------------- #

def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _hhmm(value) -> str | None:
    """Normalize 11:00, 1030, 1030.0, time(10, 30) or datetime to HH:MM."""
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, time):
        return f"{value.hour:02d}:{value.minute:02d}"
    text = _text(value)
    if not text:
        return None
    if ":" in text:
        hours, minutes = text.split(":", 1)
        minutes = minutes[:2]
    elif text.isdigit() and 3 <= len(text) <= 4:
        hours, minutes = text[:-2], text[-2:]
    else:
        return None
    try:
        h, m = int(hours), int(minutes)
    except ValueError:
        return None
    if not (0 <= h < 24 and 0 <= m < 60):
        return None
    return f"{h:02d}:{m:02d}"


def _hhmm_minutes(text: str) -> int:
    hours, minutes = text.split(":", 1)
    return int(hours) * 60 + int(minutes)


def _clock(minutes: int) -> str:
    days, remainder = divmod(int(minutes), _DAY_MINUTES)
    text = f"{remainder // 60:02d}:{remainder % 60:02d}"
    return f"{text} (+{days})" if days else text


def _weekday(value) -> str | None:
    key = _text(value).upper()[:3]
    return key if key in WEEKDAYS else None


def _workbook(blob: bytes):
    return openpyxl.load_workbook(io.BytesIO(blob), data_only=True)


def _source(component: str, blob: bytes, name: str | None) -> ReferenceSource:
    return ReferenceSource(
        component=component,  # type: ignore[arg-type]
        name=name or COMPONENT_LABELS[component],
        sha256=hashlib.sha256(blob).hexdigest(),
        bytes=len(blob),
    )


# --------------------------------------------------------------------------- #
# Workbook adapters
# --------------------------------------------------------------------------- #

def sniff_component(blob: bytes) -> str | None:
    """Classify a DC reference workbook by its header cells.

    Returns a Component, ``"order_calendar"`` for the informational Retail
    Billing Master Schedule, or None.
    """
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    except Exception:
        return None
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(min_row=1, max_row=12, values_only=True):
                cells = {_text(cell).upper() for cell in row if cell is not None}
                if {"STORE NUMBER", "LATITUDE", "LONGITUDE"} <= cells:
                    return "store_list"
                if {"ROUTE GROUP", "DISPATCH DAY"} <= cells:
                    return "delivery_schedule"
                if "PLANNED READY" in cells:
                    return "dispatch_sequence"
                if {"CUSTOMER", "CUTOFF_TIME"} <= cells:
                    return "order_calendar"
        return None
    finally:
        workbook.close()


def parse_store_list(blob: bytes) -> list[DcStore]:
    workbook = _workbook(blob)
    for sheet in workbook.worksheets:
        rows = list(sheet.iter_rows(values_only=True))
        for index, row in enumerate(rows):
            header = [_text(cell).upper() for cell in row]
            if "STORE NUMBER" not in header:
                continue
            col = {name: position for position, name in enumerate(header) if name}
            stores: dict[str, DcStore] = {}
            for data in rows[index + 1:]:
                code = _text(data[col["STORE NUMBER"]]) if len(data) > col["STORE NUMBER"] else ""
                if not code:
                    continue
                try:
                    latitude = float(data[col["LATITUDE"]])
                    longitude = float(data[col["LONGITUDE"]])
                except (TypeError, ValueError, KeyError):
                    continue
                zip_code = _text(data[col["ZIPCODE"]]) if "ZIPCODE" in col else ""
                stores[code] = DcStore(
                    code=code,
                    city=_text(data[col["CITY"]]) if "CITY" in col else "",
                    state=(_text(data[col["STATE"]]) if "STATE" in col else "")[:2].upper(),
                    zip=zip_code.zfill(5) if zip_code.isdigit() else zip_code,
                    latitude=latitude,
                    longitude=longitude,
                )
            if not stores:
                raise ValueError("store list has no rows with a store number and coordinates")
            return list(stores.values())
    raise ValueError("store list: header row with 'Store Number' not found")


def parse_delivery_schedule(
    blob: bytes,
) -> tuple[dict[str, dict[str, dict[str, DeliveryWindow]]], list[DcStore]]:
    """Windows by store/route group/dispatch weekday, plus schedule store points."""
    workbook = _workbook(blob)
    for sheet in workbook.worksheets:
        rows = list(sheet.iter_rows(values_only=True))
        for index, row in enumerate(rows):
            header = [_text(cell).upper() for cell in row]
            if not {"ROUTE GROUP", "DISPATCH DAY"} <= set(header):
                continue
            col: dict[str, int] = {}
            for position, name in enumerate(header):
                if name == "START TIME":
                    col["WINDOW OPEN" if "DISPATCH START" in col else "DISPATCH START"] = position
                elif name and name not in col:
                    col[name] = position
            required = {"CODE", "ROUTE GROUP", "DISPATCH DAY", "DISPATCH START", "DAY", "WINDOW OPEN", "END TIME"}
            missing = required - set(col)
            if missing:
                raise ValueError(f"delivery schedule: missing columns {sorted(missing)}")
            windows: dict[str, dict[str, dict[str, DeliveryWindow]]] = {}
            points: dict[str, DcStore] = {}
            for data in rows[index + 1:]:
                def cell(name: str):
                    position = col.get(name)
                    return data[position] if position is not None and position < len(data) else None

                code = _text(cell("CODE"))
                group = _text(cell("ROUTE GROUP")).upper()
                dispatch_day = _weekday(cell("DISPATCH DAY"))
                delivery_day = _weekday(cell("DAY"))
                dispatch = _hhmm(cell("DISPATCH START"))
                opens = _hhmm(cell("WINDOW OPEN"))
                closes = _hhmm(cell("END TIME"))
                if not (code and group and dispatch_day and delivery_day and dispatch and opens and closes):
                    continue
                offset = (WEEKDAYS.index(delivery_day) - WEEKDAYS.index(dispatch_day)) % 7
                windows.setdefault(code, {}).setdefault(group, {})[dispatch_day] = DeliveryWindow(
                    dispatch=dispatch, open=opens, close=closes, open_day_offset=offset,
                )
                if code not in points:
                    try:
                        points[code] = DcStore(
                            code=code,
                            city=_text(cell("CITY")),
                            state=_text(cell("STATE"))[:2].upper(),
                            latitude=float(cell("LATITUDE")),
                            longitude=float(cell("LONGITUDE")),
                            source="delivery_schedule",
                        )
                    except (TypeError, ValueError):
                        pass
            if not windows:
                raise ValueError("delivery schedule has no complete window rows")
            return windows, list(points.values())
    raise ValueError("delivery schedule: header row with 'Route Group' and 'Dispatch Day' not found")


def parse_dispatch_sequence(blob: bytes) -> dict[str, dict[str, list[str]]]:
    """Planned-ready times per weekday: the left block is the day wave."""
    workbook = _workbook(blob)
    sequence: dict[str, dict[str, list[str]]] = {}
    for sheet in workbook.worksheets:
        weekday = _weekday(sheet.title)
        if weekday is None:
            continue
        rows = list(sheet.iter_rows(values_only=True))
        for index, row in enumerate(rows):
            ready_columns = [
                position for position, cell in enumerate(row)
                if _text(cell).upper() == "PLANNED READY"
            ]
            if not ready_columns:
                continue
            blocks: dict[str, list[str]] = {}
            for wave, position in zip(("day", "night"), sorted(ready_columns)):
                times = [
                    ready for data in rows[index + 1:]
                    if position < len(data) and (ready := _hhmm(data[position]))
                ]
                blocks[wave] = sorted(times)
            sequence[weekday] = blocks
            break
    if not sequence:
        raise ValueError("daily routing sequence: no weekday sheet with 'Planned Ready' found")
    return sequence


# --------------------------------------------------------------------------- #
# Package build / load
# --------------------------------------------------------------------------- #

def build_reference_package(
    *,
    profile_id: str,
    version: str,
    dc: DcDepot,
    equipment: DcEquipment,
    store_list: tuple[bytes, str | None],
    delivery_schedule: tuple[bytes, str | None],
    dispatch_sequence: tuple[bytes, str | None] | None = None,
) -> DcReferencePackage:
    stores = parse_store_list(store_list[0])
    windows, schedule_points = parse_delivery_schedule(delivery_schedule[0])
    listed = {store.code for store in stores}
    sources = [
        _source("store_list", *store_list),
        _source("delivery_schedule", *delivery_schedule),
    ]
    sequence: dict[str, dict[str, list[str]]] = {}
    if dispatch_sequence is not None:
        sequence = parse_dispatch_sequence(dispatch_sequence[0])
        sources.append(_source("dispatch_sequence", *dispatch_sequence))
    return DcReferencePackage(
        profile_id=profile_id,
        version=version,
        dc=dc,
        equipment=equipment,
        sources=sources,
        stores=[*stores, *(point for point in schedule_points if point.code not in listed)],
        delivery_windows=windows,
        dispatch_sequence=sequence,
    )


def replace_components(
    package: DcReferencePackage,
    uploads: dict[str, tuple[bytes, str | None]],
) -> DcReferencePackage:
    """Swap uploaded components into a package; the rest stay as shipped."""
    if not uploads:
        return package
    listed = (
        parse_store_list(uploads["store_list"][0]) if "store_list" in uploads
        else [store for store in package.stores if store.source == "store_list"]
    )
    if "delivery_schedule" in uploads:
        windows, schedule_points = parse_delivery_schedule(uploads["delivery_schedule"][0])
    else:
        windows = package.delivery_windows
        schedule_points = [store for store in package.stores if store.source == "delivery_schedule"]
    sequence = (
        parse_dispatch_sequence(uploads["dispatch_sequence"][0])
        if "dispatch_sequence" in uploads else package.dispatch_sequence
    )
    codes = {store.code for store in listed}
    sources = [source for source in package.sources if source.component not in uploads]
    sources.extend(_source(component, *upload) for component, upload in uploads.items())
    return package.model_copy(update={
        "version": f"{package.version}+uploaded:{','.join(sorted(uploads))}",
        "sources": sorted(sources, key=lambda source: source.component),
        "stores": [*listed, *(point for point in schedule_points if point.code not in codes)],
        "delivery_windows": windows,
        "dispatch_sequence": sequence,
    })


def load_reference_package(path: Path) -> DcReferencePackage:
    package = DcReferencePackage.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if package.schema_version != SCHEMA_VERSION:
        raise ValueError(f"unsupported DC reference schema {package.schema_version}")
    return package


def dump_reference_package(package: DcReferencePackage) -> str:
    return json.dumps(package.model_dump(mode="json"), indent=1, sort_keys=False) + "\n"


# --------------------------------------------------------------------------- #
# Session inputs
# --------------------------------------------------------------------------- #

@dataclass
class SessionInputs:
    locations: list[Location]
    dispatch_window: tuple[int, int]
    slots: list[int]
    session: DcRoutingSession
    notes: list[str] = field(default_factory=list)


def _weekday_of(day) -> str:
    return WEEKDAYS[(day.weekday() + 1) % 7]


def build_session_inputs(
    package: DcReferencePackage, analysis: DcBoardAnalysis,
) -> SessionInputs:
    """Locations with session windows, the departure window and dock slots."""
    from ..dc_profiles import get_profile

    profile = get_profile(package.profile_id)
    spec = analysis.session
    weekday = _weekday_of(analysis.dispatch_date)
    groups_by_store: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for order in analysis.orders:
        groups_by_store.setdefault(order.location_code, set()).add(order.route_group or "")
        if order.destination_name and order.location_code not in names:
            names[order.location_code] = order.destination_name

    notes: list[str] = []
    fallback_codes: list[str] = []
    window_groups = spec.window_route_groups or spec.route_groups
    typical = {group: package.typical_window(group, weekday) for group in window_groups}
    dc = package.dc
    locations = [Location(
        location_code=dc.location_code,
        location_name=dc.name,
        location_type="DC",
        address=f"{dc.city}, {dc.state}",
        city=dc.city,
        state=dc.state,
        zip="00000",
        latitude=dc.latitude,
        longitude=dc.longitude,
        delivery_window_open=time(0, 0),
        delivery_window_close=time(23, 59),
        delivery_days=list(WEEKDAYS),
        dock_doors=40,
        max_trailer_length_ft=53,
        description=dc.name,
    )]
    earliest_by_group: dict[str, list[int]] = {}
    ordered_codes = set(groups_by_store)
    overnight = spec.delivery_day_offset > 0
    length_text = package.equipment.trailer_config.strip().rstrip("'")
    trailer_length = int(length_text) if length_text.isdigit() else 53
    for store in package.stores:
        if spec.window_route_groups:
            # Fresh + Frozen: Frozen rides the night wave on the Fresh windows.
            groups = set(window_groups)
        else:
            groups = (groups_by_store.get(store.code) or set(spec.route_groups)) & set(spec.route_groups)
        spans: list[tuple[int, int]] = []
        for group in sorted(groups or window_groups):
            window = package.window(store.code, group, weekday)
            if window is None and store.code in profile.receiving_hours:
                rh_open, rh_close = profile.receiving_hours[store.code]
                day_shift = _DAY_MINUTES if spec.delivery_day_offset > 0 else 0
                spans.append((day_shift + _hhmm_minutes(rh_open), day_shift + _hhmm_minutes(rh_close)))
                continue
            if window is None:
                window = typical[group]
                if window is None:
                    continue
                if store.code in ordered_codes:
                    fallback_codes.append(store.code)
            dispatch, opens, closes = window.minutes()
            spans.append((opens, closes))
            if store.code in ordered_codes:
                earliest_by_group.setdefault(group, []).append(dispatch)
        if not spans:
            continue
        opens = max(span[0] for span in spans)
        closes = min(span[1] for span in spans)
        if closes <= opens:
            opens, closes = spans[0]
            notes.append(
                f"{store.code}: delivery windows for {', '.join(sorted(groups))} do not "
                "overlap; the first session window was used."
            )
        if store.code in ordered_codes and closes > _DAY_MINUTES:
            overnight = True
        name = names.get(store.code) or f"Store {store.code} · {store.city}".strip(" ·")
        locations.append(Location(
            location_code=store.code,
            location_name=name,
            location_type="STORE",
            # Street addresses are not shipped; an empty address keeps the
            # name+address duplicate heuristic from matching whole cities.
            address="",
            city=store.city or "n/a",
            state=store.state or "ZZ",
            zip=store.zip or "00000",
            latitude=store.latitude,
            longitude=store.longitude,
            delivery_window_open=time((opens % _DAY_MINUTES) // 60, opens % 60),
            delivery_window_close=time((closes % _DAY_MINUTES) // 60, closes % 60),
            delivery_days=list(WEEKDAYS),
            dock_doors=2,
            max_trailer_length_ft=trailer_length,
            description=name,
            window_open_min=opens,
            window_close_min=closes,
        ))
    if fallback_codes:
        notes.append(
            "No delivery-schedule window for "
            + ", ".join(sorted(set(fallback_codes)))
            + f" on {weekday}; the session's typical window was used."
        )
    schedule_only = sorted(
        store.code for store in package.stores
        if store.source == "delivery_schedule" and store.code in ordered_codes
    )
    if schedule_only:
        notes.append(
            "Not on the DC store list, located from the delivery schedule: "
            + ", ".join(schedule_only) + "."
        )

    starts = [min(values) for values in earliest_by_group.values() if values]
    if not starts:
        starts = [
            window.minutes()[0] for window in typical.values() if window is not None
        ] or [0]
    earliest = max(starts)
    slots_text = package.dispatch_sequence.get(weekday, {}).get(spec.wave, [])
    slot_minutes = sorted(_hhmm_minutes(text) for text in slots_text)
    latest = max([earliest, *slot_minutes]) if slot_minutes else _DAY_MINUTES - 1
    slots = [max(slot, earliest) for slot in slot_minutes]
    if not slot_minutes:
        notes.append(
            f"The dispatch sequence has no {spec.wave}-wave slots for {weekday}; "
            "departures are open until 23:59."
        )
    session = DcRoutingSession(
        id=spec.id,
        label=spec.label,
        route_groups=sorted(spec.route_groups),
        boards=list(analysis.boards),
        dispatch_date=analysis.dispatch_date.isoformat(),
        delivery_date=analysis.delivery_date.isoformat(),
        weekday=weekday,
        dispatch_window=(_clock(earliest), _clock(latest)),
        overnight=overnight,
    )
    return SessionInputs(
        locations=locations,
        dispatch_window=(earliest, latest),
        slots=slots,
        session=session,
        notes=[*analysis.notes, *notes],
    )


def new_session_bundle(
    package: DcReferencePackage,
    inputs: SessionInputs,
    *,
    profile_id: str,
    cost_center: str,
    cost_model: str,
) -> ConstraintBundle:
    from ..dc_profiles import get_profile
    from ..rules import load_default_jurisdiction_catalog
    from .customer_xlsx import _CUSTOMER_COST_PROXIES

    profile = get_profile(profile_id)
    equipment = package.equipment
    top_stops = max(equipment.max_stops, equipment.frozen_only_max_stops or 0)
    bundle = ConstraintBundle(
        trailer_types=[TrailerConfig(
            trailer_config=equipment.trailer_config,
            description=equipment.description,
            max_weight_lbs=equipment.max_weight_lbs,
            max_cube_1stop=equipment.max_cube,
            max_stops=equipment.max_stops,
            frozen_only_max_stops=equipment.frozen_only_max_stops,
        )],
        cube_degradation=[CubeDegradation(
            trailer_config=equipment.trailer_config,
            cube_by_stops={stops: equipment.max_cube for stops in range(1, top_stops + 1)},
        )],
        road_restrictions=[],
        cost_proxies=list(_CUSTOMER_COST_PROXIES),
        commodity_mixing_policy="open",
        cost_model=cost_model,  # type: ignore[arg-type]
        cost_center=cost_center,
        available_trailer_sizes_ft=[53],
        jurisdiction_rules=load_default_jurisdiction_catalog().model_copy(deep=True),
        dc_profile=profile_id,
        multi_temp_trailer_limit=profile.multi_temp_trailers_per_night,
    )
    apply_session_fields(bundle, inputs)
    return bundle


def apply_session_fields(bundle: ConstraintBundle, inputs: SessionInputs) -> None:
    from ..dc_profiles import profile_for_bundle

    bundle.routing_session = inputs.session.id
    bundle.dispatch_window_min = inputs.dispatch_window
    bundle.dispatch_slots_min = list(inputs.slots)
    # An append can move a run between the day and night waves.
    bundle.dry_trailer_limit = profile_for_bundle(bundle).dry_trailer_limit(inputs.session.id)


def reference_sources(package: DcReferencePackage) -> list[dict[str, str | None]]:
    return [
        {"label": f"{COMPONENT_LABELS[source.component]}: {source.name}", "sha256": source.sha256}
        for source in package.sources
    ]
