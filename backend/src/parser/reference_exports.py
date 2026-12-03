"""Build operational reference copies without rewriting customer archives."""
from __future__ import annotations

import io
import math
import posixpath
import re
from copy import copy
from pathlib import Path
from xml.etree import ElementTree
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .customer_xlsx import (
    _classify_location_type,
    _num,
    _str,
    parse_customer_reference,
)


REFERENCE_EXPORT_FILENAME = "Restrictions_and_Locations_operational_SLC_DC_2026-09-21.xlsx"
REFERENCE_EXPORT_PROVENANCE = (
    "Operational copy; SLC DC correction confirmed by customer in fleet operating policy; "
    "original workbook preserved"
)

_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_SLC_CODES = {"52-DC", "SLC-DC"}


def _coordinate_updates(source: bytes) -> dict[str, float]:
    # The parser validates the full reference and applies the shared, post-validation correction.
    locations, _ = parse_customer_reference(source)
    coordinates = {
        location.location_code: (location.latitude, location.longitude)
        for location in locations
        if location.location_type == "DC" and location.location_code in _SLC_CODES
    }
    workbook = load_workbook(io.BytesIO(source), read_only=True, data_only=True)
    try:
        rows = workbook["Locations"].iter_rows(values_only=True)
        names = [_str(value) for value in next(rows, ())]
        required = {"Location Type", "Latitude", "Longitude", "Is Enabled for Site"}
        if not required.issubset(names) or not {"Location Code", "Location"}.intersection(names):
            raise ValueError("customer reference workbook: required Locations columns missing")
        for name in required | {"Location Code", "Location"}:
            if names.count(name) > 1:
                raise ValueError(f"customer reference workbook: ambiguous Locations column {name!r}")
        columns = {name: index for index, name in enumerate(names)}
        updates: dict[str, float] = {}
        target_count = 0
        for row_number, values in enumerate(rows, start=2):
            row = dict(zip(names, values))
            code = _str(row.get("Location Code")) or _str(row.get("Location"))
            if code not in _SLC_CODES or _classify_location_type(_str(row.get("Location Type"))) != "DC":
                continue
            enabled = row.get("Is Enabled for Site")
            # Export only explicitly enabled rows, not the upload parser's permissive unknown flags.
            if enabled != 1 and _str(enabled).upper() not in {"TRUE", "1", "YES"}:
                continue
            latitude = _num(row.get("Latitude"), default=math.nan)
            longitude = _num(row.get("Longitude"), default=math.nan)
            if (
                not (-90 <= latitude <= 90 and -180 <= longitude <= 180)
                or (latitude, longitude) == (0, 0)
                or code not in coordinates
            ):
                raise ValueError(
                    f"customer reference workbook: invalid SLC DC coordinates at Locations row {row_number}"
                )
            target_count += 1
            for name, original, corrected in zip(
                ("Latitude", "Longitude"), (latitude, longitude), coordinates[code],
            ):
                if original != corrected:
                    address = f"{get_column_letter(columns[name] + 1)}{row_number}"
                    updates[address] = corrected
        if not target_count:
            raise ValueError("customer reference workbook: no validated, explicitly enabled SLC DC row")
        return updates
    finally:
        workbook.close()


def _locations_part(archive: ZipFile) -> str:
    workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
    sheets = workbook.findall(f"{{{_MAIN_NS}}}sheets/{{{_MAIN_NS}}}sheet")
    matches = [sheet for sheet in sheets if sheet.get("name") == "Locations"]
    if len(matches) != 1:
        raise ValueError("customer reference workbook: expected one Locations worksheet")
    relationship_id = matches[0].get(f"{{{_REL_NS}}}id")
    relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    matches = [
        relationship
        for relationship in relationships.findall(f"{{{_PACKAGE_REL_NS}}}Relationship")
        if relationship.get("Id") == relationship_id
    ]
    if (
        len(matches) != 1
        or matches[0].get("Type") != f"{_REL_NS}/worksheet"
        or matches[0].get("TargetMode") == "External"
        or not matches[0].get("Target")
    ):
        raise ValueError("customer reference workbook: invalid Locations worksheet relationship")
    target = matches[0].attrib["Target"]
    part = posixpath.normpath(target.lstrip("/") if target.startswith("/") else f"xl/{target}")
    if not part.startswith("xl/") or part not in archive.namelist():
        raise ValueError("customer reference workbook: Locations worksheet part missing")
    return part


def _patch_coordinates(xml: bytes, updates: dict[str, float]) -> bytes:
    """Splice XML byte ranges; reserialization would discard Excel extension metadata."""
    if b"\x00" in xml:
        raise ValueError("customer reference workbook: Locations XML must use UTF-8")
    parser = expat.ParserCreate(namespace_separator="}")
    cell_path = [f"{_MAIN_NS}}}{name}" for name in ("worksheet", "sheetData", "row", "c")]
    stack: list[str] = []
    edits: list[tuple[int, int, bytes]] = []
    seen: set[str] = set()
    current: str | None = None
    prefix = b""
    payload_start: int | None = None
    payload_count = 0

    def check_encoding(version: str, encoding: str | None, standalone: int) -> None:
        if encoding and encoding.lower().replace("-", "") not in {"utf8", "ascii", "usascii"}:
            raise ValueError("customer reference workbook: Locations XML must use UTF-8")

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal current, prefix, payload_start, payload_count
        stack.append(name)
        if stack == cell_path and attributes.get("r") in updates:
            current = attributes["r"]
            if current in seen:
                raise ValueError(f"customer reference workbook: duplicate coordinate cell {current}")
            seen.add(current)
            payload_count = 0
            begin = parser.CurrentByteIndex
            end = xml.index(b">", begin) + 1
            opening = xml[begin:end]
            tag = opening[1:].split(None, 1)[0].rstrip(b"/>")
            prefix = tag.rsplit(b":", 1)[0] + b":" if b":" in tag else b""
            numeric_opening = re.sub(
                rb"(\s+t\s*=\s*)([\"']).*?\2", rb"\g<1>\g<2>n\g<2>", opening,
            )
            if numeric_opening != opening:
                edits.append((begin, end, numeric_opening))
        elif current and len(stack) == 5:
            if name == f"{_MAIN_NS}}}f":
                raise ValueError(f"customer reference workbook: formula coordinate cell {current}")
            if name in {f"{_MAIN_NS}}}v", f"{_MAIN_NS}}}is"}:
                payload_start = parser.CurrentByteIndex

    def end(name: str) -> None:
        nonlocal current, payload_start, payload_count
        if current and len(stack) == 5 and name in {f"{_MAIN_NS}}}v", f"{_MAIN_NS}}}is"}:
            if payload_start is None:
                raise ValueError(f"customer reference workbook: missing coordinate payload at {current}")
            finish = parser.CurrentByteIndex
            if xml[finish:finish + 2] == b"</":
                finish = xml.index(b">", finish) + 1
            value = repr(updates[current]).encode("ascii")
            replacement = b"<" + prefix + b"v>" + value + b"</" + prefix + b"v>"
            edits.append((payload_start, finish, replacement))
            payload_start = None
            payload_count += 1
        elif current and stack == cell_path:
            if payload_count != 1:
                raise ValueError(f"customer reference workbook: ambiguous coordinate payload at {current}")
            current = None
        stack.pop()

    parser.XmlDeclHandler = check_encoding
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(xml, True)
    if seen != set(updates):
        raise ValueError("customer reference workbook: coordinate cells missing from Locations XML")
    for begin, end_index, replacement in sorted(edits, reverse=True):
        xml = xml[:begin] + replacement + xml[end_index:]
    return xml


def build_operational_reference_xlsx(source: str | Path | bytes) -> bytes:
    """Return a validated SLC operational XLSX; never write to the input path.

    Only explicitly enabled SLC DC coordinate cells can change. All other ZIP
    members and worksheet XML remain intact, including styles and formulas.
    The filename/provenance constants label this derived copy without editing
    workbook metadata. Invalid or unsafe-to-patch references raise ValueError;
    input filesystem errors propagate. Already-correct copies are byte-identical.
    """
    if isinstance(source, (str, Path)):
        original = Path(source).read_bytes()
    elif isinstance(source, bytes):
        original = source
    else:
        raise TypeError(f"unsupported source type {type(source)}")
    try:
        with ZipFile(io.BytesIO(original)) as archive:
            if len(archive.namelist()) != len(set(archive.namelist())):
                raise ValueError("customer reference workbook: duplicate XLSX parts")
            part = _locations_part(archive)
            updates = _coordinate_updates(original)
            if not updates:
                return original
            corrected = _patch_coordinates(archive.read(part), updates)
            output = io.BytesIO()
            with ZipFile(output, "w") as result:
                result.comment = archive.comment
                for member in archive.infolist():
                    content = corrected if member.filename == part else archive.read(member)
                    output_member = copy(member)
                    result.writestr(output_member, content)
                    # zipfile supplies default filesystem permissions when the source has none.
                    output_member.external_attr = member.external_attr
            return output.getvalue()
    except (BadZipFile, KeyError, SyntaxError, expat.ExpatError) as exc:
        raise ValueError(f"invalid customer reference workbook: {exc}") from exc
