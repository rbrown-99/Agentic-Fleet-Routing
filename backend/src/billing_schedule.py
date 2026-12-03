"""The Billing Master Schedule check: a Denver board set against the stores the schedule expects that day.

Acme Denver answered in fleet operating policy that the planner should use the Retail Billing Master Schedule to check each
board ("Yes, use it to check each board") and in fleet operating policy what the check should do with a store the schedule expects
that has no line: "List every scheduled store that has no line, in the plan's notes". The check changes no route and no
cost. It reads each Grocery and Frozen board against that tab of the schedule and the plan's notes name the scheduled
stores that have no line.

Acme Denver confirmed in fleet operating policy: PR is process day, DL is delivery day, OS is offset (how long
between order and delivery) and RO is the route order flag/number (with Cutoff_Time as order cutoff and RT as route
release time). The pilot reads the DL column of each poll-day block as the delivery weekday (Sunday 1 to Saturday 7),
which reproduces the counts the question quotes (Friday 10/23: 60 scheduled, 55 with a line). A store has two rows, Week 1 and Week 2, and the pilot reads both: the Week 2 rows of
the September 23 file hold only Sunday and Monday deliveries (the days that follow a Friday or Saturday order day), so
they change no Tuesday to Saturday count and add the Sunday and Monday ones. The Mix board has no single tab (Produce,
Floral, Meat.Deli.Perishable, Milk and the others share it), so it is not checked. The schedule ships with the backend as
``sample_data/dc_profiles/denver-05/billing-schedule-2026-09-23.json``; ``scripts/build_dc_billing_schedule.py`` rebuilds it
from the workbook.
"""
from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from .dc_profiles import DcProfile, RoutingSessionSpec
from .models import Order
from .solver.butte_corridors import _asset_path

SCHEMA_VERSION = "acme.dc-billing-schedule/v1"
# Where a session keeps what the check found, so a re-plan or an append says the same thing again.
CONTEXT_KEY = "billing_schedule"
# Every note this check writes starts with this, so a stale one can be told from the plan's other notes.
NOTE_START = "Billing Master Schedule, "
# The delivery-weekday column of each poll-day block, in workbook order (Sunday is 1, Saturday is 7).
DAY_PREFIXES = ("Sun", "Mon", "Tue", "Wed", "Thur", "Fri", "Sat")


@dataclass(frozen=True)
class Schedule:
    """For each tab, the delivery weekdays (Sunday 1 to Saturday 7) each store is scheduled for."""

    source: str
    tabs: Mapping[str, Mapping[str, frozenset[int]]]


def weekday_number(day: date) -> int:
    """Sunday is 1 and Saturday is 7, as the schedule's DL column counts."""
    return (day.weekday() + 1) % 7 + 1


def _store_key(code: str) -> tuple[bool, int, str]:
    digits = "".join(ch for ch in code if ch.isdigit())
    return (not digits, int(digits) if digits else 0, code)


def parse_schedule(raw: dict) -> Schedule:
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"billing schedule: expected schema {SCHEMA_VERSION}")
    tabs: dict[str, dict[str, frozenset[int]]] = {}
    for tab, stores in (raw.get("tabs") or {}).items():
        tabs[str(tab)] = {
            str(code): frozenset(int(day) for day in days)
            for code, days in stores.items()
        }
        if any(not 1 <= day <= 7 for days in tabs[str(tab)].values() for day in days):
            raise ValueError(f"billing schedule: a weekday outside 1 to 7 on the {tab} tab")
    if not tabs:
        raise ValueError("billing schedule lists no tab")
    return Schedule(source=str((raw.get("source") or {}).get("name") or "Billing Master Schedule"), tabs=tabs)


@lru_cache(maxsize=4)
def load_schedule(asset: str) -> Schedule | None:
    """The packaged schedule, or None when the file is missing on this server."""
    path = _asset_path(asset)
    if path is None:
        return None
    return parse_schedule(json.loads(path.read_text(encoding="utf-8")))


def read_workbook(blob: bytes, tabs: Sequence[str], *, name: str) -> dict:
    """The schedule package for the given tabs of a Billing Master Schedule workbook (both rows of a store, DL columns).

    Raises ValueError when a tab, its header row or one of its columns is missing.
    """
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(blob), data_only=True, read_only=True)
    try:
        found: dict[str, dict[str, list[int]]] = {}
        week_2_rows_with_days = 0
        for tab in tabs:
            if tab not in workbook.sheetnames:
                raise ValueError(f"billing schedule: no {tab} tab in {name}")
            rows = list(workbook[tab].iter_rows(values_only=True))
            head = next((i for i, row in enumerate(rows) if row and str(row[0]).strip() == "Customer"), None)
            if head is None:
                raise ValueError(f"billing schedule: no header row with Customer on the {tab} tab")
            col = {str(cell).strip(): i for i, cell in enumerate(rows[head]) if cell not in (None, "")}
            needed = [*(f"{day}_DL" for day in DAY_PREFIXES), "Calendar_Week"]
            missing = [column for column in needed if column not in col]
            if missing:
                raise ValueError(f"billing schedule: the {tab} tab lacks columns {', '.join(missing)}")

            def cell(row, column):
                index = col[column]
                return row[index] if index < len(row) else None

            stores: dict[str, set[int]] = {}
            current = None
            for row in rows[head + 1:]:
                # A store's second row (Week 2) leaves the Customer cell empty and belongs to the store above it.
                if row and row[0] not in (None, ""):
                    current = str(row[0]).strip()
                week = str(cell(row, "Calendar_Week") or "").strip()
                if current is None or week not in ("Week 1", "Week 2"):
                    continue
                days = {
                    int(cell(row, f"{day}_DL")) for day in DAY_PREFIXES
                    if cell(row, f"{day}_DL") not in (None, "")
                }
                if week == "Week 2":
                    week_2_rows_with_days += bool(days)
                stores.setdefault(current, set()).update(days)
            found[tab] = {code: sorted(days) for code, days in stores.items()}
    finally:
        workbook.close()
    return {
        "schema_version": SCHEMA_VERSION,
        "source": {"name": name, "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)},
        "reading": (
            "DL (the delivery weekday, Sunday 1 to Saturday 7, confirmed by Acme Denver 2026-11-30 alongside PR "
            "process, OS offset and RO route order) of every poll-day block on both rows of a store, Week 1 "
            "and Week 2 (the Week 2 rows of this file hold only Sunday and Monday deliveries)."
        ),
        "week_2_rows_with_days": week_2_rows_with_days,
        "tabs": {
            tab: {code: days for code, days in sorted(stores.items(), key=lambda item: _store_key(item[0])) if days}
            for tab, stores in found.items()
        },
    }


def check_boards(
    profile: DcProfile, orders: Sequence[Order], dispatch_date: date, session: RoutingSessionSpec,
    *, schedule: Schedule | None = None,
) -> dict | None:
    """What the schedule expects of each checked board on its own day, or None where the DC has no check or no board maps to a tab.

    A board's day is the dispatch date plus the days its board date sits after dispatch: the delivery day for the day wave,
    and the dispatch day for a Frozen board that rides the night Fresh wave (it keeps the dispatch day's date), so the same
    Frozen board is read against the same day whichever session it rides in. A board is every store with a line in its route
    group, held lines and cross-dock lines included, so a store whose lines the run holds out still counts as having a line.
    """
    rule = profile.billing_schedule_rule
    if rule is None:
        return None
    schedule = schedule or load_schedule(rule.asset)
    if schedule is None:
        return None
    stores_by_group: dict[str, set[str]] = {}
    for order in orders:
        stores_by_group.setdefault(order.route_group, set()).add(order.location_code)
    boards = []
    for group, tab in rule.tabs.items():
        if group not in stores_by_group or tab not in schedule.tabs:
            continue
        day = dispatch_date + timedelta(days=session.board_date_offsets.get(group, session.delivery_day_offset))
        number = weekday_number(day)
        scheduled = {code for code, days in schedule.tabs[tab].items() if number in days}
        boards.append({
            "tab": tab,
            "date": day.isoformat(),
            "weekday": day.strftime("%a"),
            "scheduled": len(scheduled),
            "on_board": len(stores_by_group[group]),
            "missing": sorted(scheduled - stores_by_group[group], key=_store_key),
        })
    if not boards:
        return None
    return {"source": schedule.source, "boards": boards, "cite": rule.cite}


def billing_schedule_notes(summary: dict | None) -> list[str]:
    """One note a checked board for the plan's notes: the scheduled stores that have no line."""
    if not summary:
        return []
    notes = []
    for board in summary["boards"]:
        day = date.fromisoformat(board["date"])
        head = (
            f"{NOTE_START}{board['tab']} tab, {board['weekday']} {day.month}/{day.day} (DL read as the delivery weekday, "
            f"DEN-R14): {board['scheduled']} stores are scheduled"
        )
        missing = board["missing"]
        if missing:
            word = "store has" if len(missing) == 1 else "stores have"
            notes.append(f"{head} and {len(missing)} {word} no line on this board: {', '.join(missing)}.")
        else:
            notes.append(f"{head} and every one has a line on this board.")
    return notes


def record_billing_schedule(sess: dict, summary: dict | None) -> None:
    """Keep what the check found beside the session's other inputs."""
    context = sess.setdefault("input_context", {})
    if summary is None:
        context.pop(CONTEXT_KEY, None)
    else:
        context[CONTEXT_KEY] = summary


def session_billing_schedule_notes(sess: dict) -> list[str]:
    """The same notes for a plan that is re-solved or appended to, from what the session recorded."""
    return billing_schedule_notes((sess.get("input_context") or {}).get(CONTEXT_KEY))


def refresh_billing_schedule_warning(sess: dict) -> None:
    """Keep the session's stored input warnings in step with the check after an append decides again."""
    others = [text for text in sess.get("input_warnings") or [] if not text.startswith(NOTE_START)]
    sess["input_warnings"] = [*session_billing_schedule_notes(sess), *others]
