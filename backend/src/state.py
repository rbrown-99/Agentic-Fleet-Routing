"""Shared store for optimization sessions.

Two backends behind one interface:

* :class:`InMemoryStore` — single-process dict. Fine for local dev / tests and
  for a single Container Apps replica. ``get()`` returns the LIVE dict, so the
  existing handlers that mutate ``sess[...]`` in place keep working unchanged.
* :class:`RedisStore` — used when ``REDIS_URL`` (or ``settings.redis_url``) is
  set. Survives restarts and is shared across replicas, so a follow-up request
  (relay / reoptimize / chat) that the ingress routes to a *different* replica
  still finds the session. ``get()`` returns a DESERIALIZED COPY, so handlers
  that mutate the session MUST call :meth:`SessionStore.save` afterwards (the
  in-memory backend treats ``save`` as a cheap no-op, so the same call site is
  correct for both).

The backend is chosen once at import time by :func:`_make_store`.

NOTE on serialization: the Redis backend pickles the session dict (it holds
Pydantic models, sets and lists). The data is the app's own trusted objects in
a private, authenticated cache — not attacker-controlled — so pickle is an
acceptable, low-friction choice here.
"""
from __future__ import annotations

import logging
import os
import pickle
import uuid
from abc import ABC, abstractmethod
from threading import Lock
from typing import Any

from .config import settings
from .models import ConstraintBundle, Location, OptimizationResult, Order

log = logging.getLogger(__name__)

# Sessions expire after this long with no write (Redis only). Keeps the cache
# from growing without bound; a stale session just forces a re-run.
SESSION_TTL_SECONDS = 24 * 60 * 60


def _new_session(
    orders: list[Order],
    locations: list[Location],
    bundle: ConstraintBundle,
    result: OptimizationResult | None,
) -> tuple[str, dict[str, Any]]:
    """Build a fresh session dict (id + payload), dropping phantom orders.

    Real customer feeds (e.g. SLC Mar-2 2026) carry a few destinations not in
    the location table that would otherwise crash the cost matrix.
    """
    loc_codes = {l.location_code for l in locations}
    kept: list[Order] = []
    rejected: list[Order] = []
    dropped_codes: set[str] = set()
    for o in orders:
        if o.location_code in loc_codes:
            kept.append(o)
        else:
            rejected.append(o)
            dropped_codes.add(o.location_code)

    sid = uuid.uuid4().hex[:12]
    sess = {
        "orders": kept,
        "locations": locations,
        "bundle": bundle,
        "result": result,
        "rejected_orders": rejected,
        "dropped_destinations": sorted(dropped_codes),
        # Per-route paired-driver / team / sleeper-cab markings. When a
        # route_id is in this set, route_validator uses paired_cap_hours
        # (20h default) instead of the solo 11h cap for HOS / LAYOVER findings.
        # Cleared whenever the plan is re-solved, since route IDs aren't stable.
        "paired_route_ids": set(),
    }
    return sid, sess


class SessionStore(ABC):
    """Common interface + shared convenience methods.

    Subclasses implement the raw ``_read`` / ``_write`` / ``list`` primitives;
    everything else (create + the result/paired helpers) is defined here so the
    two backends can't drift.
    """

    @abstractmethod
    def _read(self, sid: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def _write(self, sid: str, sess: dict[str, Any]) -> None: ...

    @abstractmethod
    def list(self) -> list[str]: ...

    def create(
        self,
        orders: list[Order],
        locations: list[Location],
        bundle: ConstraintBundle,
        result: OptimizationResult | None = None,
    ) -> str:
        sid, sess = _new_session(orders, locations, bundle, result)
        self._write(sid, sess)
        return sid

    def get(self, sid: str) -> dict[str, Any]:
        sess = self._read(sid)
        if sess is None:
            raise KeyError(sid)
        result = sess.get("result")
        if isinstance(result, OptimizationResult):
            from .solver.routing_contract import distance_evidence_findings, store_group_override_findings

            existing = {(finding.code, finding.route_id) for finding in result.exceptions}
            result.exceptions.extend(
                finding for finding in [
                    *result.relay_policy_findings(), *distance_evidence_findings(sess),
                    *store_group_override_findings(result, sess.get("bundle")),
                ]
                if (finding.code, finding.route_id) not in existing
            )
        return sess

    def save(self, sid: str, sess: dict[str, Any]) -> None:
        """Persist a session after a handler mutated it in place.

        In-memory: cheap no-op (the dict is already the stored object).
        Redis: serializes + writes (with a refreshed TTL).
        """
        self._write(sid, sess)

    def get_paired(self, sid: str) -> set[str]:
        return set(self.get(sid).get("paired_route_ids") or set())

    def set_paired(self, sid: str, route_ids: set[str]) -> None:
        sess = self.get(sid)
        sess["paired_route_ids"] = set(route_ids)
        self._write(sid, sess)


class InMemoryStore(SessionStore):
    """Single-process dict. ``_read`` returns the live object so in-place
    handler mutations persist without an explicit ``save`` (POC behavior)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _read(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            return self._sessions.get(sid)

    def _write(self, sid: str, sess: dict[str, Any]) -> None:
        with self._lock:
            self._sessions[sid] = sess

    def list(self) -> list[str]:
        with self._lock:
            return list(self._sessions.keys())


class RedisStore(SessionStore):
    """Redis-backed store (shared across replicas, survives restarts).

    ``_read`` returns a deserialized COPY, so handlers must ``save`` after
    mutating — which the in-memory backend also accepts, keeping call sites
    backend-agnostic."""

    _PREFIX = "fleetrouting:session:"

    def __init__(self, url: str, client: Any | None = None) -> None:
        if client is not None:
            # Injected client (tests). Skips the redis import + ping.
            self._r = client
            return
        import redis  # imported lazily so the dep is optional for in-memory dev

        # decode_responses=False: we store pickled bytes, not text.
        self._r = redis.from_url(url, decode_responses=False)
        # Fail fast if the URL is bad so we don't silently swallow a misconfig.
        self._r.ping()

    def _key(self, sid: str) -> str:
        return f"{self._PREFIX}{sid}"

    def _read(self, sid: str) -> dict[str, Any] | None:
        raw = self._r.get(self._key(sid))
        if raw is None:
            return None
        return pickle.loads(raw)

    def _write(self, sid: str, sess: dict[str, Any]) -> None:
        self._r.set(self._key(sid), pickle.dumps(sess), ex=SESSION_TTL_SECONDS)

    def list(self) -> list[str]:
        n = len(self._PREFIX)
        out: list[str] = []
        for k in self._r.scan_iter(match=f"{self._PREFIX}*"):
            ks = k.decode() if isinstance(k, (bytes, bytearray)) else k
            out.append(ks[n:])
        return out


class ResilientStore(SessionStore):
    """Wraps a primary store (Redis) with an in-memory fallback.

    If the primary raises at runtime - e.g. the MCAPS midnight PNA policy
    disabling a *public* Redis endpoint, or any transient network blip - calls
    transparently degrade to a per-replica in-memory store instead of erroring,
    so the API keeps returning 200s with degraded state until Redis recovers
    (redis-py reconnects automatically on the next successful call). Sessions
    written while degraded live in the fallback and stay reachable.

    The private-network deployment avoids the outage entirely (Redis over a
    Private Endpoint is unaffected by the public-access toggle); this wrapper is
    the safety net for the public demo.
    """

    def __init__(self, primary: SessionStore) -> None:
        self._primary = primary
        self._fallback = InMemoryStore()
        self._degraded = False

    def _read(self, sid: str) -> dict[str, Any] | None:
        try:
            v = self._primary._read(sid)
            self._mark_ok()
        except Exception as e:  # noqa: BLE001 - any primary failure degrades
            self._mark_degraded(e)
            return self._fallback._read(sid)
        # On a primary miss, check the fallback for sessions written while degraded.
        return v if v is not None else self._fallback._read(sid)

    def _write(self, sid: str, sess: dict[str, Any]) -> None:
        try:
            self._primary._write(sid, sess)
            self._mark_ok()
        except Exception as e:  # noqa: BLE001
            self._mark_degraded(e)
            self._fallback._write(sid, sess)

    def list(self) -> list[str]:
        try:
            primary = self._primary.list()
            self._mark_ok()
        except Exception as e:  # noqa: BLE001
            self._mark_degraded(e)
            primary = []
        return sorted(set(primary) | set(self._fallback.list()))

    def _mark_degraded(self, e: Exception) -> None:
        if not self._degraded:
            log.warning(
                "session store: Redis unavailable (%s: %s); serving from the "
                "in-memory fallback until it recovers", type(e).__name__, e,
            )
            self._degraded = True

    def _mark_ok(self) -> None:
        if self._degraded:
            log.info("session store: Redis recovered; resuming shared store")
            self._degraded = False


def _make_store() -> SessionStore:
    url = (os.getenv("REDIS_URL") or getattr(settings, "redis_url", None) or "").strip()
    if url:
        try:
            s = ResilientStore(RedisStore(url))
            log.info("session store: Redis (shared across replicas, in-memory fallback)")
            return s
        except Exception as e:  # noqa: BLE001 — fall back rather than crash boot
            log.warning(
                "REDIS_URL set but Redis is unreachable (%s: %s); falling back "
                "to in-memory session store (single-replica only)",
                type(e).__name__, e,
            )
    log.info("session store: in-memory (single process)")
    return InMemoryStore()


store: SessionStore = _make_store()
