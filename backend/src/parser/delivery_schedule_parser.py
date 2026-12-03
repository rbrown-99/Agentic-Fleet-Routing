"""Parser for the SLC Store Delivery Days workbook.

Layout, one sheet per commodity (Fresh, Frozen, Grocery):

  row 1: "<Commodity> Delivery Day", <blank>, Sun, Mon, Tue, Wed, Thu, Fri, Sat
  row 2+: city, store number, then a 1 under each day the store takes that
          commodity. Blank or a lone space means no delivery that day.

The Transportation Manager or Superintendent maintains the schedule, so the
parser reads whatever days the file carries and never edits the source.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl

DAY_KEYS: tuple[str, ...] = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")

_DAY_TOKENS = {
    "sun": "sun", "sunday": "sun",
    "mon": "mon", "monday": "mon",
    "tue": "tue", "tues": "tue", "tuesday": "tue",
    "wed": "wed", "weds": "wed", "wednesday": "wed",
    "thu": "thu", "thur": "thu", "thurs": "thu", "thursday": "thu",
    "fri": "fri", "friday": "fri",
    "sat": "sat", "saturday": "sat",
}
_TRUE_TOKENS = {"1", "x", "y", "yes", "true"}
_HEADER_SCAN_ROWS = 6


def _to_buffer(source) -> io.BytesIO:
    if isinstance(source, (bytes, bytearray)):
        return io.BytesIO(bytes(source))
    if isinstance(source, (str, Path)):
        return io.BytesIO(Path(source).read_bytes())
    if isinstance(source, io.IOBase):
        source.seek(0)
        return io.BytesIO(source.read())
    raise TypeError(f"unsupported source type {type(source)}")


def normalize_store_code(value) -> str | None:
    """Return a comparable store code: '0259', 259 and 259.0 all become '259'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return str(int(text))
    return text


def _commodity_of(text) -> str | None:
    words = str(text or "").casefold()
    if "fresh" in words:
        return "fresh"
    if "frozen" in words:
        return "frozen"
    if "grocery" in words or re.search(r"\bdry\b", words):
        return "grocery"
    return None


def _day_columns(row) -> dict[int, str]:
    columns: dict[int, str] = {}
    for index, cell in enumerate(row):
        token = _DAY_TOKENS.get(str(cell or "").strip().casefold().rstrip("."))
        if token and token not in columns.values():
            columns[index] = token
    return columns


def _scheduled(value) -> bool:
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, (int, float)):
        return value > 0
    return str(value).strip().casefold() in _TRUE_TOKENS


@dataclass(frozen=True)
class DeliverySchedule:
    """Delivery days by commodity and store, as the customer maintains them."""

    days: dict[str, dict[str, frozenset[str]]]
    store_names: dict[str, str] = field(default_factory=dict)

    @property
    def commodities(self) -> tuple[str, ...]:
        return tuple(sorted(self.days))

    @property
    def store_count(self) -> int:
        return len({code for stores in self.days.values() for code in stores})

    def scheduled(self, commodity: str, store_code: str, day: str) -> bool | None:
        """True/False for a listed store; None when the sheet does not list it."""
        stores = self.days.get(commodity)
        if stores is None:
            return None
        code = normalize_store_code(store_code)
        if code is None or code not in stores:
            return None
        return day in stores[code]

    def days_for(self, commodity: str, store_code: str) -> tuple[str, ...]:
        code = normalize_store_code(store_code)
        listed = (self.days.get(commodity) or {}).get(code or "", frozenset())
        return tuple(day for day in DAY_KEYS if day in listed)

    def to_dict(self) -> dict:
        return {
            "days": {
                commodity: {code: [d for d in DAY_KEYS if d in listed] for code, listed in stores.items()}
                for commodity, stores in self.days.items()
            },
            "store_names": dict(self.store_names),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DeliverySchedule":
        return cls(
            days={
                str(commodity): {str(code): frozenset(listed) for code, listed in stores.items()}
                for commodity, stores in (data.get("days") or {}).items()
            },
            store_names={str(k): str(v) for k, v in (data.get("store_names") or {}).items()},
        )


def _header(rows: list[tuple]) -> tuple[int, dict[int, str]] | None:
    for index, row in enumerate(rows[:_HEADER_SCAN_ROWS]):
        columns = _day_columns(row)
        if len(columns) >= 5:
            return index, columns
    return None


def _store_column(header_row: tuple, data_rows: list[tuple], day_columns: dict[int, str]) -> int | None:
    first_day = min(day_columns)
    for index, cell in enumerate(header_row[:first_day]):
        if "store" in str(cell or "").casefold():
            return index
    best: tuple[int, int] | None = None
    for index in range(first_day):
        numeric = sum(
            1 for row in data_rows
            if index < len(row) and normalize_store_code(row[index]) is not None
            and str(normalize_store_code(row[index])).isdigit()
        )
        if numeric and (best is None or numeric > best[1]):
            best = (index, numeric)
    return best[0] if best else None


def _sheet_commodity(title: str, rows: list[tuple]) -> str | None:
    commodity = _commodity_of(title)
    if commodity:
        return commodity
    for row in rows[:_HEADER_SCAN_ROWS]:
        for cell in row[:2]:
            commodity = _commodity_of(cell)
            if commodity:
                return commodity
    return None


def _read_sheets(source) -> list[tuple[str, list[tuple]]]:
    workbook = openpyxl.load_workbook(_to_buffer(source), read_only=True, data_only=True)
    try:
        return [
            (worksheet.title or "", list(worksheet.iter_rows(values_only=True)))
            for worksheet in workbook.worksheets
        ]
    finally:
        workbook.close()


def is_store_delivery_schedule_workbook(source) -> bool:
    """True when a sheet names a commodity and carries a Sun..Sat header row.

    The Driver Schedule has day-named sheets with commodity column blocks, so
    it does not match; this workbook is the other way round.
    """
    try:
        sheets = _read_sheets(source)
    except Exception:
        return False
    for title, rows in sheets:
        if _DAY_TOKENS.get(title.strip().casefold()[:3]) and not _commodity_of(title):
            continue
        header = _header(rows)
        if header and _sheet_commodity(title, rows):
            index, columns = header
            if _store_column(rows[index], rows[index + 1:], columns) is not None:
                return True
    return False


def parse_store_delivery_schedule(source) -> DeliverySchedule:
    sheets = _read_sheets(source)
    days: dict[str, dict[str, frozenset[str]]] = {}
    names: dict[str, str] = {}
    for title, rows in sheets:
        commodity = _sheet_commodity(title, rows)
        header = _header(rows)
        if commodity is None or header is None:
            continue
        if commodity in days:
            raise ValueError(
                f"Store delivery schedule has more than one {commodity.title()} sheet"
            )
        index, columns = header
        missing_days = [day for day in DAY_KEYS if day not in columns.values()]
        if missing_days:
            raise ValueError(
                f"Store delivery schedule sheet {title!r} needs a column for every day "
                f"Sun-Sat; missing {', '.join(day.title() for day in missing_days)}"
            )
        data_rows = rows[index + 1:]
        store_column = _store_column(rows[index], data_rows, columns)
        if store_column is None:
            raise ValueError(f"Store delivery schedule sheet {title!r} has no store number column")
        name_column = next((c for c in range(min(columns)) if c != store_column), None)
        stores: dict[str, frozenset[str]] = {}
        for row in data_rows:
            if store_column >= len(row):
                continue
            code = normalize_store_code(row[store_column])
            if code is None or not code.isdigit():
                continue
            if code in stores:
                raise ValueError(
                    f"Store {code} is listed twice on the {commodity.title()} delivery schedule"
                )
            stores[code] = frozenset(
                day for column, day in columns.items()
                if column < len(row) and _scheduled(row[column])
            )
            if name_column is not None and name_column < len(row) and row[name_column]:
                names.setdefault(code, str(row[name_column]).strip())
        if stores:
            days[commodity] = stores
    if not days:
        raise ValueError(
            "Store delivery schedule needs Fresh, Frozen or Grocery sheets with a "
            "store number column and Sun-Sat day columns"
        )
    return DeliverySchedule(days=days, store_names=names)
