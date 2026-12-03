"""A best-effort record of how a plan came to be.

Acme's answer to Q25 (2026-10-27): the approved plan is the standard the pilot's solve is measured against, and the
variance is to be measured in this tool. So each step that shapes a plan appends one small event to the session's log: the
first solve, every re-solve or what-if, a router's edit, a staffing change, appended orders, an over-rating approval, an
accepted finding and a plan export. An event carries the plan's headline numbers as they stood afterwards, so the
engine's first solve and the plan that was approved can be compared from the log alone.

The log is kept apart from the session, never in it. With Redis (the session store's own connection) it is a list per
session that every replica shares, appended with INCR + RPUSH and expiring when the session does; without Redis, or for
any one call where a Redis command fails, it is held in this process's memory. Appending never reads or writes the
session, so a handler's whole-session save, even of a stale copy, can neither lose nor duplicate an event. Each event is
also mirrored to Cosmos (``optimization_runs``, partition key /session_id) when it is configured, so the log can still
be read once Redis has dropped it. The pilot has no per-user identity, so every actor is "site-user". An event holds
ids, codes, counts and numbers: never an order line, text a person typed or a credential.

Each event also says which DC the plan is for (``dc``), which day or days its board delivers (``board_dates``) and
where the run came from (``origin``, run_origin.py), so the Activity tab (activity.py) can count the teams' routing from
the events alone. Each is left out when it is not known.

Recording is best effort. :func:`record` never raises into the caller and never changes what an endpoint returns.
Events recorded while Redis is unreachable stay in that replica's memory; they are not copied back when it returns.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import logging
import math
import re
import threading
from collections import OrderedDict
from typing import Any

from . import persistence, run_origin
from .state import SESSION_TTL_SECONDS, store

log = logging.getLogger(__name__)

FIRST_SOLVE = "first_solve"          # the first plan a session gets
RESOLVE = "resolve"                  # a re-solve, with or without what-if changes
ROUTER_EDIT = "router_edit"          # a manual change to the routes (move or reorder a stop, mark paired drivers)
STAFFING_CHANGE = "staffing_change"  # Daily Staffing: day profiles, relay turns, yard equipment, direct doubles
ORDERS_APPENDED = "orders_appended"  # more order boards (or an add-on workbook) merged and re-solved
APPROVAL = "approval"                # an over-rating approval
ACKNOWLEDGEMENT = "acknowledgement"  # a flagged finding accepted (or the acceptance cleared)
EXPORT = "export"                    # a plan or branded export downloaded
KINDS = (
    FIRST_SOLVE, RESOLVE, ROUTER_EDIT, STAFFING_CHANGE, ORDERS_APPENDED, APPROVAL, ACKNOWLEDGEMENT, EXPORT,
)

MAX_EVENTS = 500           # kept per session, the newest
MAX_MEMORY_SESSIONS = 500  # sessions whose events the in-process fallback holds, the most recently written
MAX_SUMMARY_CHARS = 200
ACTOR = "site-user"

# Redis keys: a session's events (JSON strings, oldest first) and its seq counter. Both expire with the sessions.
_LOG_PREFIX = "fleetrouting:plan-events:"
_SEQ_PREFIX = "fleetrouting:plan-events-seq:"

_MAX_TEXT = 120
_MAX_ITEMS = 50
_MAX_DEPTH = 4
_DROP = object()
# Never keep a value filed under a name that suggests a credential.
_CREDENTIAL_KEY = re.compile(
    r"password|passwd|secret|token|api[_-]?key|credential|authorization|connection[_-]?string|sas[_-]?url",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def _one_line(text: Any) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= MAX_SUMMARY_CHARS else line[: MAX_SUMMARY_CHARS - 3] + "..."


def _clean(value: Any, depth: int = 0) -> Any:
    """``value`` as small plain JSON, or ``_DROP`` for anything that is not safe to keep."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value if len(value) <= _MAX_TEXT else value[: _MAX_TEXT - 3] + "..."
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    if depth >= _MAX_DEPTH:
        return _DROP
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in list(value.items())[:_MAX_ITEMS]:
            if _CREDENTIAL_KEY.search(str(key)):
                continue
            kept = _clean(item, depth + 1)
            if kept is not _DROP:
                cleaned[str(key)[:_MAX_TEXT]] = kept
        return cleaned
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else list(value)
        kept_items = (_clean(item, depth + 1) for item in items[:_MAX_ITEMS])
        return [item for item in kept_items if item is not _DROP]
    return _DROP


def plan_snapshot(result: Any) -> dict | None:
    """The plan's headline numbers, or None when there is no plan (or one of an unexpected shape)."""
    if result is None:
        return None
    try:
        readiness = result.readiness
        return {
            "routes": int(result.total_routes),
            "miles": round(float(result.total_miles), 2),
            "cost_usd": round(float(result.total_cost_usd), 2),
            "violations": int(readiness.violation_checks),
            "status": str(readiness.status),
        }
    except Exception:  # noqa: BLE001 - an odd result must not stop the event being recorded
        return None


def _dc_id(sess: dict) -> str | None:
    """The id of the DC profile the plan is for ("slc", "denver"), from the solved plan or else the session's input."""
    profile_id = getattr(getattr(sess.get("result"), "dc_context", None), "profile_id", None)
    if not profile_id:
        context = sess.get("input_context")
        if isinstance(context, dict):
            stored = context.get("dc_context")
            profile_id = (stored.get("profile_id") if isinstance(stored, dict) else None) or context.get("dc_profile")
    return str(profile_id) if profile_id else None


def _board_dates(sess: dict) -> list[str]:
    """The delivery day or days of the plan's board as ISO dates, from the input, the plan's run setup or its DC session."""
    context = sess.get("input_context")
    days = context.get("delivery_dates") if isinstance(context, dict) else None
    if not days:
        result = sess.get("result")
        setup = getattr(result, "run_setup", None)
        days = setup.get("delivery_dates") if isinstance(setup, dict) else None
        if not days:
            routing = getattr(getattr(result, "dc_context", None), "routing_session", None)
            delivery = getattr(routing, "delivery_date", None)
            days = [delivery] if delivery else []
    return [str(day)[:10] for day in list(days)[:7] if day]


def _run_identity(sess: dict) -> dict[str, Any]:
    """Which DC, which board days and what origin the plan has, for the ones that are known. Never raises."""
    identity: dict[str, Any] = {}
    try:
        if sess.get("origin") in run_origin.ORIGINS:
            identity["origin"] = sess["origin"]
        dc = _dc_id(sess)
        if dc:
            identity["dc"] = dc
        days = _board_dates(sess)
        if days:
            identity["board_dates"] = days
    except Exception as e:  # noqa: BLE001 - an odd session must not stop the event being recorded
        log.warning("plan event identity not read: %s: %s", type(e).__name__, e)
    return identity


def _seq(event: dict) -> int:
    try:
        return int(event.get("seq"))
    except (TypeError, ValueError):
        return 0


def oldest_first(events: list[dict]) -> list[dict]:
    """``events`` in the order they were recorded: by seq."""
    return sorted(events, key=_seq)


def _numbered(session_id: str, event: dict, seq: int) -> dict:
    event["seq"] = seq
    event["id"] = f"{session_id}:evt:{event['ts']}:{seq}"
    return event


class _MemoryLog:
    """Events held in this process: the log when there is no Redis, and for any one call where Redis fails."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # session id -> its seq counter and newest events; the session written longest ago is dropped first.
        self._sessions: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def append(self, session_id: str, event: dict) -> dict:
        with self._lock:
            held = self._sessions.setdefault(session_id, {"seq": 0, "events": []})
            self._sessions.move_to_end(session_id)
            held["seq"] += 1
            _numbered(session_id, event, held["seq"])
            held["events"].append(event)
            del held["events"][:-MAX_EVENTS]
            while len(self._sessions) > MAX_MEMORY_SESSIONS:
                self._sessions.popitem(last=False)
        return event

    def read(self, session_id: str) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._sessions.get(session_id, {}).get("events", []))

    def all_events(self) -> list[dict]:
        """Every event of every session held here."""
        with self._lock:
            return copy.deepcopy([event for held in self._sessions.values() for event in held["events"]])


class _RedisLog:
    """Events in Redis, on the session store's own connection: a list and a seq counter per session.

    INCR gives every caller a seq of its own, RPUSH + LTRIM keep the newest MAX_EVENTS, and both keys expire after the
    time a session does. Nothing here reads or writes the session itself.
    """

    def __init__(self, client: Any) -> None:
        self._r = client

    def append(self, session_id: str, event: dict) -> dict:
        counter = _SEQ_PREFIX + session_id
        pipe = self._r.pipeline()
        pipe.incr(counter)
        pipe.expire(counter, SESSION_TTL_SECONDS)
        seq = int(pipe.execute()[0])
        _numbered(session_id, event, seq)
        key = _LOG_PREFIX + session_id
        pipe = self._r.pipeline()
        pipe.rpush(key, json.dumps(event, separators=(",", ":")))
        pipe.ltrim(key, -MAX_EVENTS, -1)
        pipe.expire(key, SESSION_TTL_SECONDS)
        pipe.execute()
        return event

    def read(self, session_id: str) -> list[dict]:
        return self._decode(self._r.lrange(_LOG_PREFIX + session_id, 0, -1))

    def all_events(self) -> list[dict]:
        """Every event of every session whose log Redis still holds (a session's log expires with it)."""
        events: list[dict] = []
        for key in self._r.scan_iter(match=_LOG_PREFIX + "*", count=200):
            events.extend(self._decode(self._r.lrange(key, 0, -1)))
        return events

    @staticmethod
    def _decode(raws: Any) -> list[dict]:
        events = []
        for raw in raws:
            try:
                event = json.loads(raw)
            except (TypeError, ValueError):
                continue  # an entry that is not JSON is skipped, not allowed to hide the rest
            if isinstance(event, dict):
                events.append(event)
        return events


class _EventLog:
    """Where the events are kept, chosen afresh on every call: the session store's Redis when it has one, else memory.

    A Redis command that raises is logged and that one call is served from memory instead, so recording and reading
    never raise. What was held in memory is not copied back once Redis answers again.
    """

    def __init__(self) -> None:
        self.memory = _MemoryLog()

    @staticmethod
    def _redis() -> _RedisLog | None:
        primary = getattr(store, "_primary", store)  # a ResilientStore wraps the RedisStore that owns the connection
        client = getattr(primary, "_r", None)
        return None if client is None else _RedisLog(client)

    def append(self, session_id: str, event: dict) -> dict:
        """Give ``event`` the session's next seq and its id, store it, and return it."""
        redis = self._redis()
        if redis is not None:
            try:
                return redis.append(session_id, event)
            except Exception as e:  # noqa: BLE001
                log.warning("plan events: Redis failed (%s: %s); this event is kept in memory", type(e).__name__, e)
        return self.memory.append(session_id, event)

    def read(self, session_id: str) -> list[dict]:
        redis = self._redis()
        if redis is not None:
            try:
                return oldest_first(redis.read(session_id))
            except Exception as e:  # noqa: BLE001
                log.warning("plan events: Redis failed (%s: %s); reading this process's memory", type(e).__name__, e)
        return oldest_first(self.memory.read(session_id))

    def recent(self, since: str) -> list[dict]:
        """Events at or after ``since`` from every session: Redis when it is the log, plus this process's memory.

        An event is in both when Redis failed for one call and came back, so they are merged on the event's id.
        """
        found: dict[str, dict] = {}
        redis = self._redis()
        if redis is not None:
            try:
                for event in redis.all_events():
                    found[str(event.get("id"))] = event
            except Exception as e:  # noqa: BLE001
                log.warning("plan events: Redis failed (%s: %s); reading this process's memory only", type(e).__name__, e)
        for event in self.memory.all_events():
            found.setdefault(str(event.get("id")), event)
        return [event for event in found.values() if str(event.get("ts", "")) >= since]


_log = _EventLog()


def events_for(session_id: str) -> list[dict]:
    """A session's events, oldest first; [] when there are none. Never raises."""
    try:
        return _log.read(session_id)
    except Exception as e:  # noqa: BLE001 - reading the log must never break the caller
        log.warning("plan events for %s not read: %s: %s", session_id, type(e).__name__, e)
        return []


def recent_events(since: str) -> list[dict]:
    """Every event the log holds right now, across sessions, at or after ``since`` (an ISO UTC timestamp). Never raises."""
    try:
        return _log.recent(since)
    except Exception as e:  # noqa: BLE001 - reading the log must never break the caller
        log.warning("recent plan events not read: %s: %s", type(e).__name__, e)
        return []


def _mirror(event: dict) -> None:
    """Hand the event to Cosmos on a daemon thread, so a slow or blocked Cosmos never delays the request."""
    if not persistence.enabled():
        return
    threading.Thread(target=_mirror_now, args=(event,), name="plan-event-mirror", daemon=True).start()


def _mirror_now(event: dict) -> None:
    try:
        persistence.save_plan_event(event)
    except Exception as e:  # noqa: BLE001 - the log is best effort
        log.warning("plan event %s not mirrored to Cosmos: %s: %s", event.get("id"), type(e).__name__, e)


def record(
    session_id: str,
    kind: str,
    summary: str,
    *,
    data: dict | None = None,
    sess: dict | None = None,
) -> dict | None:
    """Append one event to the session's plan log and mirror it to Cosmos. Never raises.

    ``summary`` is one plain-English sentence (cut to MAX_SUMMARY_CHARS); ``data`` holds ids, codes, counts and option
    values only. The plan numbers come from the session's current result, so call this after the action succeeded and
    the result was stored.

    ``sess`` is the session dict the handler already holds, and it is only read, for that result. Without it the
    session is read from the store, and a session that is gone records nothing. The log is kept apart from the session
    and the session is never written, so a handler's own ``store.save``, even of an older copy, can neither lose nor
    duplicate an event.

    Returns a copy of the event, or None when nothing was recorded (an unknown kind, a session that is gone, a failure).
    """
    try:
        if kind not in KINDS:
            log.warning("plan event not recorded for %s: unknown kind %r", session_id, kind)
            return None
        if sess is None:
            try:
                sess = store.get(session_id)
            except KeyError:
                return None  # the session is gone, so there is no plan to take numbers from
        event: dict[str, Any] = {
            "id": None,
            "session_id": session_id,
            "doc_type": persistence.DOC_PLAN_EVENT,
            "seq": None,
            "ts": _now_iso(),
            "kind": kind,
            "summary": _one_line(summary),
            "actor": ACTOR,
        }
        event.update(_run_identity(sess))
        plan = plan_snapshot(sess.get("result"))
        if plan is not None:
            event["plan"] = plan
        cleaned = _clean(data) if isinstance(data, dict) else {}
        event["data"] = cleaned if isinstance(cleaned, dict) else {}
        event = _log.append(session_id, event)
        _mirror(copy.deepcopy(event))
        return copy.deepcopy(event)
    except Exception as e:  # noqa: BLE001 - recording must never break the action it describes
        log.warning("plan event %s not recorded for %s: %s: %s", kind, session_id, type(e).__name__, e)
        return None
