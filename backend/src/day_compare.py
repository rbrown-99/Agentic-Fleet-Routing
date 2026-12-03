"""A delivery day's plans set against the legacy router's Daily Routing Summary: the daily look Acme asked for in SLC-R23.

Acme answered SLC-R23 in fleet operating policy: build the daily look now, adding up the delivery day's Fresh, Frozen and
Grocery sessions and comparing them with the legacy router's Daily Routing Summary, each commodity listed on its own rather than
as one aggregate. This sets each route group's trips, stops, miles, hours, weight and cube (and cases and pallets where
both sides have them) beside the legacy router's, in total and by the length of the lead trailer, with the difference, and gives
the plan's day total cost. The pilot's rows are the ones its own DailyRoutingSummary sheet prints (``export.routed_trips``),
so the figures a router reads in the workbook are the ones compared here.

the legacy router's summary carries no cost, so the cost stands alone: Compare with Legacy Router prices the legacy router's loads on the plan's
rate card, one session at a time. Nothing here writes a plan or a session, and nothing keeps the uploaded summary.
"""
from __future__ import annotations

from typing import Sequence

from .export.routed_trips import DailyFigures, DaySession, add_figures, group_name, group_order
from .parser.daily_routing_summary_xlsx import (
    DailyGroupRows, DailyRow, DailySummary, add_rows, group_total, normalize_group,
)

COMPARISON_QUESTION = "SLC-R23"
METRICS = ("trips", "stops", "miles", "hours", "weight", "cube", "cases", "pallets")
COST_NOTE = (
    "the legacy router's Daily Routing Summary carries no cost, so the day's cost is the Copilot's own. Compare with "
    "Legacy Router, on each session, prices the legacy router's loads on the same rate card."
)


def _clean(value: float | None) -> float | int | None:
    if value is None:
        return None
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def _figures(source: DailyFigures | DailyRow | None) -> dict | None:
    if source is None:
        return None
    return {metric: _clean(getattr(source, metric)) for metric in METRICS}


def _side(pilot: DailyFigures | None, legacy_router: DailyRow | None) -> dict:
    """The two sides' figures and the difference (pilot minus Legacy Router), None where a side has none."""
    mine, theirs = _figures(pilot), _figures(legacy_router)
    delta = None
    if mine is not None and theirs is not None:
        delta = {
            metric: None if mine[metric] is None or theirs[metric] is None else _clean(mine[metric] - theirs[metric])
            for metric in METRICS
        }
    return {"pilot": mine, "legacy_router": theirs, "delta": delta}


def _day_text(day) -> str:
    return f"{day:%b} {day.day}, {day.year}"


def _names(groups: Sequence[str]) -> str:
    return ", ".join(f"{group} ({group_name(group)})" for group in groups)


def compare_day(summary: DailySummary, days: Sequence[DaySession]) -> dict:
    """Set the legacy router's Daily Routing Summary against a delivery day's sessions (one per route group)."""
    mine = {block.group: block for day in days for block in day.summary}
    owner = {block.group: day.session_id for day in days for block in day.summary}
    theirs: dict[str, DailyGroupRows] = {}
    for group in summary.groups:
        theirs.setdefault(normalize_group(group.group), group)
    ordered = [*sorted(mine, key=group_order), *(name for name in theirs if name not in mine)]

    groups = []
    for name in ordered:
        block, other = mine.get(name), theirs.get(name)
        lengths = sorted({*(block.by_trailer if block else ()), *(other.rows if other else ())})
        groups.append({
            "group": name,
            "name": group_name(name),
            "session_id": owner.get(name),
            **_side(block.total if block else None, group_total(other) if other else None),
            "pilot_cost_usd": _clean(block.total.cost) if block else None,
            "by_trailer": [
                {
                    "trailer": length,
                    **_side(block.by_trailer.get(length) if block else None, other.rows.get(length) if other else None),
                }
                for length in lengths
            ],
        })

    pilot_total = add_figures([block.total for block in mine.values()]) if mine else None
    legacy_router_total = summary.grand_total
    if legacy_router_total is None and theirs:
        legacy_router_total = add_rows([group_total(group) for group in theirs.values()])
    shared = [name for name in ordered if name in mine and name in theirs]
    # When one side has a group the other lacks, the grand totals are not like for like: the shared groups are.
    same_groups = None
    if shared and (len(shared) != len(mine) or len(shared) != len(theirs)):
        same_groups = {
            "groups": shared,
            **_side(
                add_figures([mine[name].total for name in shared]),
                add_rows([group_total(theirs[name]) for name in shared]),
            ),
        }

    notes = []
    routing_days = sorted({day.context.dispatch_date for day in days if day.context.dispatch_date})
    if summary.start_date and routing_days and summary.start_date not in routing_days:
        notes.append(
            f"the legacy router's summary starts on {_day_text(summary.start_date)}; these sessions' routing day is "
            f"{', '.join(_day_text(day) for day in routing_days)}."
        )
    site = days[0].context.site if days else None
    if summary.site and site and summary.site.strip().lower() != site.strip().lower():
        notes.append(f"the legacy router's summary is for {summary.site}; these sessions are for {site}.")
    only_mine = [name for name in mine if name not in theirs]
    if only_mine:
        notes.append(f"the legacy router's summary has no rows for {_names(only_mine)}: those groups are the Copilot's only.")
    only_theirs = [name for name in theirs if name not in mine]
    if only_theirs:
        notes.append(
            f"No session was added to the day for {_names(only_theirs)}, which the legacy router's summary has."
        )
    notes.append(COST_NOTE)

    return {
        "question_id": COMPARISON_QUESTION,
        "dc": days[0].context.dc if days else None,
        "site": site,
        "file": {
            "title": summary.title,
            "site": summary.site,
            "start_date": summary.start_date.isoformat() if summary.start_date else None,
            "end_date": summary.end_date.isoformat() if summary.end_date else None,
        },
        "sessions": [
            {
                "session_id": day.session_id,
                "groups": list(day.groups),
                "commodity": day.commodity,
                "delivery_dates": [value.isoformat() for value in day.context.delivery_dates],
                "routes": day.plan.result.total_routes,
                "miles": _clean(day.plan.result.total_miles),
                "hours": _clean(day.hours),
                "cost_usd": _clean(day.plan.result.total_cost_usd),
                "release_ready": day.release_ready,
                "status": day.plan.result.readiness.status,
            }
            for day in days
        ],
        "groups": groups,
        "total": _side(pilot_total, legacy_router_total),
        "same_groups": same_groups,
        "pilot_cost_usd": _clean(sum(day.plan.result.total_cost_usd for day in days)),
        "release_ready": all(day.release_ready for day in days),
        "notes": notes,
    }
