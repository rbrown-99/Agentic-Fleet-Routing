"""Pilot activity: how much routing each DC's team does in this tool, week by week.

A reader at Acme could only tell whether a team was routing by reading the Questions tab's answers, which show
when a team wrote to us and not when it routed. This reads the plan-event log instead (plan_events.py): every solve,
re-solve and download already appends one small record, to Redis and to Cosmos, and each record says which DC the plan
is for, which delivery day its board is for and where the run came from (run_origin.py).

What is counted, and what is not:

* A **run** is a session's first plan: its ``first_solve`` event, dated in Mountain Time (both DCs sit in it). A
  session whose first solve is not among the events read counts from its earliest event.
* A **re-solve** is each ``resolve`` event. A plan is **exported** in a week when it had a download that takes the whole
  plan out (the manifest, Routed Trips, exceptions, driver sheets or schedules) in that week, once per plan.
  **Boards** are the distinct delivery days among that week's runs.
* Only runs whose origin is ``team`` are counted, and only runs that began on or after TRACKING_SINCE, the first
  Mountain-Time day after runs began to be stamped. Engineering checks, Demo-tab runs and runs with no mark are counted
  apart, and ``include_hidden`` adds them back. A run that began before TRACKING_SINCE is left out whole, with its
  re-solves and downloads, even when it carried on after it.
* Weeks run Monday to Sunday in Mountain Time. A week before tracking began has no run counts, not zeros, and the week
  it began in is ``partial``.
* The answers on the Questions tab predate tracking and are counted for every week shown. They are counts only: no
  name, text or file leaves the Questions tab.

A history that cannot be read is an error and never a quiet week: persistence.PlanEventsUnreadable is raised when Cosmos
is configured and fails (the route answers 503), and ``events_complete`` is False when Cosmos returned as many events as
it was asked for, because some may have been left out.

Nothing here writes anything, reads an order line or costs a transaction.
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from . import persistence, plan_events, run_origin

log = logging.getLogger(__name__)

TIMEZONE = "America/Denver"
MOUNTAIN = ZoneInfo(TIMEZONE)
# The first Mountain-Time day after runs began to be stamped with an origin. The stamp went live part way through
# November 2, so that day cannot be told from our own testing and is not counted.
TRACKING_SINCE = date(2026, 11, 3)
# Events are read from this long before TRACKING_SINCE, so that a session that began just before it is dated by its
# first solve and left out, and not counted from a later event.
LOOKBACK = timedelta(days=2)
# (profile id, name, short label) in the order the page shows them.
DCS: tuple[tuple[str, str, str], ...] = (("slc", "Salt Lake City", "SLC"), ("denver", "Denver", "Denver"))
GENERAL = "all"  # the dc the Questions tab gives general feedback
DEFAULT_WEEKS = 8
MAX_WEEKS = 26
MAX_RECENT = 25  # runs listed per DC
MAX_EVENTS = 20000  # most plan events read from Cosmos in one request


def week_start(day: date) -> date:
    """The Monday of the week ``day`` falls in."""
    return day - timedelta(days=day.weekday())


def mountain_day(at: datetime) -> date:
    return at.astimezone(MOUNTAIN).date()


def tracking_start() -> datetime:
    """The instant, in UTC, that TRACKING_SINCE begins in Mountain Time."""
    return datetime.combine(TRACKING_SINCE, time.min, tzinfo=MOUNTAIN).astimezone(timezone.utc)


def _utc_iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_ts(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def _seq(event: dict) -> int:
    try:
        return int(event.get("seq"))
    except (TypeError, ValueError):
        return 0


@dataclass
class _Session:
    session_id: str
    dc: str | None
    origin: str | None
    started_at: datetime
    last_event_at: datetime
    board_dates: tuple[str, ...]
    plan: dict | None  # the plan's numbers as they stood after the newest event that carried them
    resolves: list[datetime] = field(default_factory=list)
    exports: list[datetime] = field(default_factory=list)


def _sessions(events: Iterable[dict]) -> list[_Session]:
    """One record per session from its events, which may arrive in any order."""
    grouped: dict[str, list[tuple[datetime, int, dict]]] = defaultdict(list)
    for event in events:
        at = _parse_ts(event.get("ts"))
        session_id = event.get("session_id")
        if at is not None and session_id:
            grouped[str(session_id)].append((at, _seq(event), event))
    sessions: list[_Session] = []
    for session_id, items in grouped.items():
        items.sort(key=lambda item: (item[0], item[1]))
        started = next((at for at, _, event in items if event.get("kind") == plan_events.FIRST_SOLVE), items[0][0])
        days: set[str] = set()
        plan: dict | None = None
        for _, _, event in items:
            days.update(str(day) for day in event.get("board_dates") or [])
            if isinstance(event.get("plan"), dict):
                plan = event["plan"]
        sessions.append(_Session(
            session_id=session_id,
            dc=next((str(event["dc"]) for _, _, event in items if event.get("dc")), None),
            origin=next((str(event["origin"]) for _, _, event in items if event.get("origin")), None),
            started_at=started,
            last_event_at=items[-1][0],
            board_dates=tuple(sorted(days)),
            plan=plan,
            resolves=[at for at, _, event in items if event.get("kind") == plan_events.RESOLVE],
            exports=[at for at, _, event in items if event.get("kind") == plan_events.EXPORT],
        ))
    return sessions


def _run_row(session: _Session) -> dict[str, Any]:
    plan = session.plan or {}
    return {
        # Six characters tell two runs apart. The whole id opens the plan's downloads, so it is not sent.
        "run_id": session.session_id[:6],
        "started_at": _utc_iso(session.started_at),
        "last_event_at": _utc_iso(session.last_event_at),
        "origin": session.origin,
        "board_dates": list(session.board_dates),
        "routes": plan.get("routes"),
        "miles": plan.get("miles"),
        "cost_usd": plan.get("cost_usd"),
        "violations": plan.get("violations"),
        "status": plan.get("status"),
        "resolves": len(session.resolves),
        "exports": len(session.exports),
    }


def summarize(
    events: Iterable[dict],
    answers: Iterable[tuple[datetime, str]] | None,
    *,
    now: datetime,
    weeks: int = DEFAULT_WEEKS,
    include_hidden: bool = False,
    events_complete: bool = True,
) -> dict[str, Any]:
    """The Activity page's numbers from plan events and the Questions tab's answers.

    ``answers`` is (when it was posted, the DC of its question or GENERAL) for each answer, or None when the answers
    could not be read, which leaves the answer counts empty rather than zero. ``events_complete`` is passed on to the
    page: False says some events may be missing, so the counts may be too low.
    """
    today = mountain_day(now)
    starts = [week_start(today) - timedelta(days=7 * back) for back in range(weeks)]
    sessions = [session for session in _sessions(events) if mountain_day(session.started_at) >= TRACKING_SINCE]

    answered: Counter[tuple[str, date]] = Counter()
    for posted, dc in answers or ():
        answered[(dc, week_start(mountain_day(posted)))] += 1

    dcs: list[dict[str, Any]] = []
    for dc_id, name, label in DCS:
        mine = [s for s in sessions if s.dc == dc_id and (include_hidden or s.origin == run_origin.TEAM)]
        runs: Counter[date] = Counter()
        resolves: Counter[date] = Counter()
        boards: dict[date, set[str]] = defaultdict(set)
        exported: dict[date, set[str]] = defaultdict(set)
        for session in mine:
            began = week_start(mountain_day(session.started_at))
            runs[began] += 1
            boards[began].update(session.board_dates)
            for at in session.resolves:
                resolves[week_start(mountain_day(at))] += 1
            for at in session.exports:
                exported[week_start(mountain_day(at))].add(session.session_id)
        rows = []
        for start in starts:
            tracked = start + timedelta(days=6) >= TRACKING_SINCE
            rows.append({
                "week_start": start.isoformat(),
                "tracked": tracked,
                "partial": tracked and start < TRACKING_SINCE,
                "runs": runs[start] if tracked else None,
                "resolves": resolves[start] if tracked else None,
                "exports": len(exported[start]) if tracked else None,
                "boards": len(boards[start]) if tracked else None,
                "answers": answered[(dc_id, start)] if answers is not None else None,
            })
        last = max((s.started_at for s in mine), default=None)
        dcs.append({
            "id": dc_id,
            "name": name,
            "label": label,
            "last_run_at": _utc_iso(last) if last else None,
            "days_since_last_run": (today - mountain_day(last)).days if last else None,
            "weeks": rows,
            "recent_runs": [_run_row(s) for s in sorted(mine, key=lambda s: s.started_at, reverse=True)[:MAX_RECENT]],
        })

    apart = Counter(s.origin or "untagged" for s in sessions if s.origin != run_origin.TEAM)
    known = {dc_id for dc_id, _, _ in DCS}
    return {
        "generated_at": _utc_iso(now),
        "timezone": TIMEZONE,
        "tracking_since": TRACKING_SINCE.isoformat(),
        "weeks": weeks,
        "include_hidden": include_hidden,
        "dcs": dcs,
        "general_feedback": [
            {"week_start": start.isoformat(), "answers": answered[(GENERAL, start)] if answers is not None else None}
            for start in starts
        ],
        "answers_available": answers is not None,
        "events_complete": events_complete,
        "non_team_runs": {
            run_origin.ENGINEERING: apart[run_origin.ENGINEERING],
            run_origin.DEMO: apart[run_origin.DEMO],
            "untagged": apart["untagged"],
        },
        "unattributed_runs": sum(1 for s in sessions if s.origin == run_origin.TEAM and s.dc not in known),
    }


@dataclass
class EventRead:
    """The plan events read, and whether they are probably all of them."""

    events: list[dict]
    complete: bool = True


def load_events(since: datetime | None = None) -> EventRead:
    """Plan events from ``since`` (default: LOOKBACK before tracking began) on, from Cosmos and from the live log, once each.

    Cosmos holds every event the log mirrored; Redis and this process's memory cover the last moments. Cosmos being
    unconfigured leaves the live log alone. Cosmos being configured and unreadable raises
    persistence.PlanEventsUnreadable, because the live log keeps about a day and would show a busy week as a quiet one.
    ``complete`` is False when Cosmos answered with as many events as it was asked for, so some may be left out.
    """
    start = (since or (tracking_start() - LOOKBACK)).astimezone(timezone.utc).isoformat(timespec="milliseconds")
    found: dict[str, dict] = {}
    stored = persistence.list_plan_events_since(start, MAX_EVENTS)
    for event in stored:
        if event.get("id"):
            found[str(event["id"])] = event
    for event in plan_events.recent_events(start):
        found.setdefault(str(event.get("id")), event)
    return EventRead(list(found.values()), complete=len(stored) < MAX_EVENTS)


def load_answers() -> list[tuple[datetime, str]] | None:
    """When each answer on the Questions tab was posted and which DC's question it answered (GENERAL for general
    feedback); None when the answers cannot be read."""
    from .open_questions import ResponseStoreUnavailable, get_response_store, load_catalog

    try:
        responses = get_response_store().list()
    except ResponseStoreUnavailable:
        return None
    except Exception as e:  # noqa: BLE001 - the answer counts are a bonus; the run counts do not depend on them
        log.warning("activity: answers not read: %s: %s", type(e).__name__, e)
        return None
    catalog = load_catalog()
    answers: list[tuple[datetime, str]] = []
    for response in responses:
        question = catalog.resolve(response.question_id)
        if question is not None:
            dc = question.dc
        elif catalog.is_feedback(response.question_id):
            dc = GENERAL
        else:
            continue
        posted = response.created_at
        answers.append((posted.replace(tzinfo=timezone.utc) if posted.tzinfo is None else posted, dc))
    return answers
