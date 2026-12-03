"""Read customer Store Groups by bounded heading blocks, never whole columns."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field, model_validator


RelayAssignment = Literal["Boise Valley", "Montana", "Direct SLC"]
_TOP_HEADINGS: dict[str, RelayAssignment] = {
    "relay eligible- boise": "Boise Valley",
    "relay eligible- montana": "Montana",
    "dsd-slc": "Direct SLC",
}
_MARKER = "dsd doubles groups"


@dataclass(frozen=True)
class StoreGroupsPolicy:
    relay_assignments: dict[str, RelayAssignment]
    direct_doubles_groups: dict[str, list[str]]
    source_sha256: str
    policy_version: str | None = None
    source_date: str | None = None
    relay_override_sources: dict[str, str] = field(default_factory=dict)
    confirmed_relay_codes: frozenset[str] = frozenset()
    # Stores that may only ride relay loads, with the customer's words.
    relay_only_sources: dict[str, str] = field(default_factory=dict)

    @property
    def provisional_relay_codes(self) -> list[str]:
        """Relay additions still awaiting customer confirmation; relays that use them stay blocked."""
        return sorted(set(self.relay_override_sources) - self.confirmed_relay_codes)

    @property
    def relay_only_codes(self) -> list[str]:
        return sorted(self.relay_only_sources)


StoreCode = Annotated[str, Field(pattern=r"^[1-9][0-9]*$")]


class _RelayOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_code: StoreCode
    relay_assignment: RelayAssignment
    approved_on: date
    source: str = Field(min_length=1)
    confirmed_on: date | None = None
    confirmed_by: str | None = Field(default=None, min_length=1)
    confirmation: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_confirmation(self):
        supplied = [self.confirmed_on, self.confirmed_by, self.confirmation]
        if any(value is not None for value in supplied) and any(value is None for value in supplied):
            raise ValueError("A customer confirmation needs confirmed_on, confirmed_by and confirmation together")
        if self.confirmed_on is not None and self.confirmed_on < self.approved_on:
            raise ValueError("A relay override cannot be confirmed before it was added")
        return self

    @property
    def confirmed(self) -> bool:
        return self.confirmed_on is not None

    def provenance(self) -> str:
        text = f"{self.approved_on.isoformat()}: {self.source}"
        if self.confirmed:
            text += (
                f" Confirmed by {self.confirmed_by} on {self.confirmed_on.isoformat()}: "
                f"{self.confirmation}"
            )
        return text


class _RelayOnlyStore(BaseModel):
    """A relay-eligible store the customer says may only ride relay loads."""

    model_config = ConfigDict(extra="forbid")

    store_code: StoreCode
    confirmed_on: date
    confirmed_by: str = Field(min_length=1)
    confirmation: str = Field(min_length=1)

    def provenance(self) -> str:
        return (
            f"Confirmed by {self.confirmed_by} on {self.confirmed_on.isoformat()}: "
            f"{self.confirmation}"
        )


class _PackagedStoreGroups(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    policy_version: str = Field(pattern=r"^slc-store-groups-\d{4}-\d{2}-\d{2}$")
    source_file: Literal["Store Groups.xlsx"]
    source_date: date
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    relay_categories: dict[RelayAssignment, list[StoreCode]]
    direct_doubles_groups: dict[str, list[StoreCode]]
    relay_overrides: list[_RelayOverride] = Field(default_factory=list)
    relay_only_stores: list[_RelayOnlyStore] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_categories(self):
        if set(self.relay_categories) != set(_TOP_HEADINGS.values()):
            raise ValueError("Packaged Store Groups must contain all three top categories")
        seen: set[str] = set()
        for codes in self.relay_categories.values():
            if not codes or len(codes) != len(set(codes)) or seen.intersection(codes):
                raise ValueError("Packaged Store Groups top categories must be nonempty and disjoint")
            seen.update(codes)
        for override in self.relay_overrides:
            if override.store_code in seen:
                raise ValueError("Relay overrides must identify distinct stores absent from the workbook categories")
            seen.add(override.store_code)
        if not self.direct_doubles_groups or any(
            not area.strip() or area != area.strip() or not codes
            or len(codes) != len(set(codes))
            for area, codes in self.direct_doubles_groups.items()
        ):
            raise ValueError("Packaged Store Groups must contain named, nonempty doubles areas")
        relay_codes = {
            code for lane, codes in self.relay_categories.items()
            if lane != "Direct SLC" for code in codes
        } | {
            override.store_code for override in self.relay_overrides
            if override.relay_assignment != "Direct SLC"
        }
        doubles_codes = {code for codes in self.direct_doubles_groups.values() for code in codes}
        only = [store.store_code for store in self.relay_only_stores]
        if len(only) != len(set(only)):
            raise ValueError("Relay-only stores must be distinct")
        if not set(only) <= relay_codes:
            raise ValueError("A relay-only store must be on the Boise Valley or Montana relay list")
        if set(only) & doubles_codes:
            raise ValueError("A relay-only store cannot also be in a direct-doubles area")
        return self


def parse_store_groups_reference(blob: bytes) -> StoreGroupsPolicy:
    """Validate the approved minimal JSON policy; provenance names the raw XLSX."""
    reference = _PackagedStoreGroups.model_validate_json(blob)
    assignments = {
        code: lane for lane, codes in reference.relay_categories.items()
        for code in codes
    }
    assignments.update({
        override.store_code: override.relay_assignment
        for override in reference.relay_overrides
    })
    return StoreGroupsPolicy(
        relay_assignments=assignments,
        direct_doubles_groups=reference.direct_doubles_groups,
        source_sha256=reference.source_sha256,
        policy_version=reference.policy_version,
        source_date=reference.source_date.isoformat(),
        relay_override_sources={
            override.store_code: override.provenance()
            for override in reference.relay_overrides
        },
        confirmed_relay_codes=frozenset(
            override.store_code for override in reference.relay_overrides if override.confirmed
        ),
        relay_only_sources={
            store.store_code: store.provenance() for store in reference.relay_only_stores
        },
    )


def _heading(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _store_code(value: object) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if isinstance(value, bool):
        raise ValueError("Store Groups contains a boolean rather than a store code")
    if isinstance(value, (int, float)):
        if value <= 0 or int(value) != value:
            raise ValueError(f"Invalid Store Groups store code: {value!r}")
        return str(int(value))
    if text.isdecimal():
        return str(int(text))
    raise ValueError(f"Invalid Store Groups store code: {value!r}")


def is_store_groups_workbook(blob: bytes) -> bool:
    try:
        workbook = load_workbook(BytesIO(blob), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError):
        return False
    try:
        for sheet in workbook:
            headings = {
                _heading(value)
                for row in sheet.iter_rows(max_row=100, values_only=True)
                for value in row
                if isinstance(value, str)
            }
            if _MARKER in headings or _TOP_HEADINGS.keys() <= headings:
                return True
        return False
    finally:
        workbook.close()


def parse_store_groups(blob: bytes) -> StoreGroupsPolicy:
    workbook = load_workbook(BytesIO(blob), read_only=True, data_only=True)
    try:
        candidates = []
        for sheet in workbook:
            rows = list(sheet.iter_rows(values_only=True))
            headings = {_heading(value) for row in rows for value in row if isinstance(value, str)}
            if _MARKER in headings and _TOP_HEADINGS.keys() <= headings:
                candidates.append(rows)
        if len(candidates) != 1:
            raise ValueError("Store Groups must contain exactly one sheet with all three top categories and DSD Doubles Groups")
        rows = candidates[0]
        marker_rows = [r for r, row in enumerate(rows) if any(_heading(v) == _MARKER for v in row)]
        if len(marker_rows) != 1:
            raise ValueError("Store Groups must contain one DSD Doubles Groups separator")
        separator = marker_rows[0]
        assignments: dict[str, RelayAssignment] = {}
        groups: dict[str, list[str]] = {}
        seen_top: set[str] = set()
        for row_index, row in enumerate(rows):
            headers = [
                (column, _heading(value), str(value).strip())
                for column, value in enumerate(row)
                if (
                    _heading(value) in _TOP_HEADINGS
                    or (row_index > separator and _heading(value).startswith("doubles "))
                )
            ]
            if not headers:
                continue
            # Each new heading band terminates the previous vertical block.
            end_row = next((
                r for r in range(row_index + 1, len(rows))
                if any(
                    _heading(value) in _TOP_HEADINGS
                    or _heading(value) == _MARKER
                    or _heading(value).startswith("doubles ")
                    for value in rows[r] if isinstance(value, str)
                )
            ), len(rows))
            for index, (column, normalized, display) in enumerate(headers):
                end_column = headers[index + 1][0] if index + 1 < len(headers) else len(row)
                codes: list[str] = []
                for data_row in rows[row_index + 1:end_row]:
                    for value in data_row[column:end_column]:
                        code = _store_code(value)
                        if code is not None and code not in codes:
                            codes.append(code)
                if normalized in _TOP_HEADINGS:
                    if row_index >= separator or normalized in seen_top:
                        raise ValueError(f"Duplicate or misplaced Store Groups category: {display}")
                    seen_top.add(normalized)
                    assignment = _TOP_HEADINGS[normalized]
                    for code in codes:
                        if code in assignments and assignments[code] != assignment:
                            raise ValueError(f"Store {code} occurs in conflicting top-level Store Groups categories")
                        assignments[code] = assignment
                else:
                    area = display[len("Doubles "):].strip()
                    if not area or area in groups:
                        raise ValueError(f"Duplicate or empty DSD doubles area: {display}")
                    groups[area] = codes
        if seen_top != set(_TOP_HEADINGS) or not groups:
            raise ValueError("Store Groups is missing required category blocks or DSD doubles areas")
        return StoreGroupsPolicy(assignments, groups, sha256(blob).hexdigest())
    finally:
        workbook.close()
