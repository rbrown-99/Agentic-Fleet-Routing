"""Cost matrix builder.

Uses Azure Maps Route Matrix API when explicitly enabled; otherwise falls back
to a haversine-distance approximation (great-circle distance x 1.3 road factor,
travel time at 55 mph average).

Live-traffic mode (added 2026-05-22):
    Pass ``traffic="live"`` (or "auto") plus an optional ``departure_time`` to
    ``build_cost_matrix`` to request congestion-aware travel times. The Azure
    Maps sync Route Matrix endpoint is capped at 100 cells per request.
    Origin/destination blocks are stitched into the global matrix for up to
    700 locations. ``CostMatrix.traffic_mode`` reports the actual source.
"""
from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
import logging
import math
import os
import random
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal, Sequence

import httpx

from ..models import Location

log = logging.getLogger(__name__)


EARTH_RADIUS_MI = 3958.7613
ROAD_FACTOR = 1.3
AVG_TRUCK_SPEED_MPH = 55.0

# Azure Maps Route Matrix v1 limits (from official docs):
#   * sync  (POST /route/matrix/sync/json) — max 100 cells TOTAL
#     (origins × destinations ≤ 100). e.g. 10×10.
#   * async (POST /route/matrix/json)      — max 700 cells TOTAL per call,
#     returns 202 + Operation-Location header we poll until completed.
# v2 (api-version=2.0, 490k cells) is preview/limited-availability — not enabled
# on every account, so we don't rely on it. For matrices > 700 cells we chunk
# by origin block and stitch the rows together.
AZURE_MAPS_SYNC_MAX_CELLS = 100
AZURE_MAPS_ASYNC_MAX_CELLS_PER_CALL = 700
AZURE_MAPS_MAX_LOCATIONS = 700  # hard ceiling on N for chunking destinations
AZURE_MAPS_CHUNK_CONCURRENCY = 16  # in-flight sync POSTs; 24 trips account 429s
AZURE_MAPS_CHUNK_RETRIES = 3      # attempts per chunk before giving up
AZURE_MAPS_CHUNK_BACKOFF_BASE = 1.5  # seconds; jittered exponential

# Matrix cache: keyed on (location coords, depart bucket, traffic flag). Hits
# skip Azure Maps entirely. Local disk is the fast path; when REDIS_URL is set,
# the same payload is also cached in Redis so new Container App revisions reuse
# matrices instead of starting another billable cold-cache cycle.
MATRIX_ASSEMBLY_VERSION = 3
MATRIX_CACHE_BUCKET_MINUTES = 15
MATRIX_SHARED_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
MATRIX_SHARED_CACHE_PREFIX = "fleetrouting:matrix:v1:"
EDGE_SHARED_CACHE_PREFIX = "fleetrouting:edge:v1:"
MAPS_BUDGET_PREFIX = "fleetrouting:maps-budget:"
MAPS_BUDGET_TTL_SECONDS = 45 * 24 * 60 * 60

# Edge certification retries. Concurrent Directions bursts shed a few requests
# to timeouts/throttling; an uncertified edge falls back to its haversine seed.
EDGE_CERTIFY_ATTEMPTS = 3
EDGE_CERTIFY_RETRY_SECONDS = 1.5
# Directions calls dominate wall time on a large board and the front door gives
# us ~45s for the whole request.
EDGE_CERTIFY_CONCURRENCY = 12


def _cache_dir() -> Path:
    override = os.getenv("MATRIX_CACHE_DIR", "").strip()
    if override:
        p = Path(override)
    else:
        p = Path(tempfile.gettempdir()) / "acme-matrix-cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _run_coro_sync(coro):
    """Run an async coroutine to completion from sync code, even if a loop
    is already running on the calling thread.

    ``build_cost_matrix`` is sync but is invoked from FastAPI async endpoints
    (the handler is ``async def``, so the sync pipeline runs *on* the event
    loop). In that context ``asyncio.run`` raises
    ``RuntimeError: asyncio.run() cannot be called from a running event loop``.
    Fix: if a loop is running, off-load the coroutine to a fresh thread that
    spins up its own loop. Otherwise just use ``asyncio.run`` directly.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(lambda: asyncio.run(coro)).result()


TrafficMode = Literal["off", "auto", "live"]

FallbackReason = Literal["no_key", "billing_disabled", "too_large", "api_error"]


def _env_true(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _sync_chunk_shape(location_count: int) -> tuple[int, int]:
    """Origin/destination block sizes that keep a call inside the sync cell cap.

    Minimize request count, including destination splits below 100 locations:
    a 57-point matrix uses 5x20 blocks (36 calls), not 1x57 (57 calls).
    """
    n = max(1, location_count)
    best = (1, min(n, AZURE_MAPS_SYNC_MAX_CELLS))
    best_calls: int | None = None
    for origins in range(1, AZURE_MAPS_SYNC_MAX_CELLS + 1):
        dests = min(n, AZURE_MAPS_SYNC_MAX_CELLS // origins)
        if dests < 1:
            break
        origins = min(origins, n)
        calls = -(-n // origins) * -(-n // dests)
        if best_calls is None or calls < best_calls:
            best_calls, best = calls, (origins, dests)
    return best


def estimate_routing_transactions(location_count: int) -> int:
    if location_count <= 0:
        return 0
    origin_block, dest_block = _sync_chunk_shape(location_count)
    total = 0
    for o in range(0, location_count, origin_block):
        origins = min(o + origin_block, location_count) - o
        for d in range(0, location_count, dest_block):
            dests = min(d + dest_block, location_count) - d
            total += (origins * dests + 3) // 4
    return total


class CostMatrixError(RuntimeError):
    """Raised in strict mode when real truck-routed distances are unavailable.

    Strict mode (``build_cost_matrix(strict=True)`` or the API setting
    ``require_azure_maps``) refuses to silently substitute the haversine
    approximation, so a missing key / oversized matrix / Azure Maps error
    surfaces as a hard failure instead of quietly wrong mileage + cost.
    """


def _is_retryable_maps_error(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status in (408, 429) or status >= 500
    return True


def _maps_error_detail(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        body = " ".join(error.response.text.split())[:500]
        return f"HTTP {error.response.status_code}: {body or '<empty response>'}"
    return type(error).__name__


@dataclass
class EdgeCertification:
    distance_miles: float
    time_minutes: float
    off_motorway_end_miles: float


@dataclass
class CostMatrix:
    location_codes: list[str]                     # in matrix order
    distances_miles: list[list[float]]            # NxN
    times_minutes: list[list[float]]              # NxN
    used_azure_maps: bool
    traffic_mode: str = "static"                  # "static" | "live" | "live-fallback-haversine" | "static-haversine"
    departure_time_iso: str | None = None         # ISO8601 of the depart-at if used
    fallback_reason: str | None = None            # None | "no_key" | "too_large" | "api_error"
    cached: bool = False                          # served from on-disk matrix cache
    # Ordered code pairs the Matrix API could not process (commonly long-haul
    # cells beyond its processing envelope). Haversine remains a draft seed;
    # final used pairs must be certified with Route Directions before release.
    uncertified_pairs: set[tuple[str, str]] = field(default_factory=set)
    edge_certifications: dict[tuple[str, str], EdgeCertification] = field(default_factory=dict)
    directions_transactions: int = 0
    assembly_version: int = MATRIX_ASSEMBLY_VERSION
    # Seconds the build took (the Maps calls, or the cache read, or the offline estimate); the optimize response reports it.
    # A matrix saved before it existed lacks the instance attribute, and getattr would expose this default: read it with
    # vars(matrix).get("build_seconds"), which is None for such a matrix.
    build_seconds: float = 0.0

    def index_of(self, code: str) -> int:
        return self.location_codes.index(code)


def matrix_requires_refresh(matrix: CostMatrix) -> bool:
    """Reject obsolete Azure assembly only when destinations were chunked.

    Old pickles lack the instance field; getattr would expose the class default.
    """
    n = len(matrix.location_codes)
    return (
        matrix.used_azure_maps
        and vars(matrix).get("assembly_version") != MATRIX_ASSEMBLY_VERSION
        and _sync_chunk_shape(n)[1] < n
    )


def _haversine_miles(a: Location, b: Location) -> float:
    lat1, lon1 = math.radians(a.latitude), math.radians(a.longitude)
    lat2, lon2 = math.radians(b.latitude), math.radians(b.longitude)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MI * math.asin(math.sqrt(h))


def _haversine_matrix(locations: Sequence[Location]) -> tuple[list[list[float]], list[list[float]]]:
    n = len(locations)
    dist = [[0.0] * n for _ in range(n)]
    time = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            miles = _haversine_miles(locations[i], locations[j]) * ROAD_FACTOR
            dist[i][j] = miles
            time[i][j] = (miles / AVG_TRUCK_SPEED_MPH) * 60.0
    return dist, time


def _normalize_departure(dt: datetime | str | None) -> datetime | None:
    """Coerce a caller-supplied datetime to an aware datetime, else None."""
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def _azure_maps_matrix(
    locations: Sequence[Location],
    api_key: str,
    *,
    departure_time: datetime | None = None,
    use_traffic: bool = False,
) -> tuple[list[list[float]], list[list[float]], set[tuple[int, int]]]:  # noqa: C901 — chunking glue
    """Call Azure Maps Route Matrix v1 (truck profile) via the sync endpoint.

    Every call goes to the sync endpoint, chunked to stay inside its 100-cell
    cap. The async endpoint accepts far larger calls but returns
    ``OUT_OF_REGION`` for most cells on this account, including a depot to
    itself, for the same coordinates the sync endpoint routes correctly. Using
    sync takes more HTTP calls for identical billing (transactions are per
    cell) and returns real truck distances for effectively every pair, which
    removes the haversine seeding the rest of the pipeline had to work around.
    """
    n = len(locations)
    if n > AZURE_MAPS_MAX_LOCATIONS:
        raise RuntimeError(
            f"Azure Maps matrix: {n} locations exceeds chunking ceiling "
            f"({AZURE_MAPS_MAX_LOCATIONS}); pre-filter destinations."
        )
    coords = [[loc.longitude, loc.latitude] for loc in locations]
    base_params: dict[str, str] = {
        "api-version": "1.0",
        "routeType": "fastest",
        "travelMode": "truck",
        "subscription-key": api_key,
    }
    if use_traffic:
        base_params["traffic"] = "true"
        if departure_time:
            base_params["departAt"] = departure_time.isoformat()

    # Partition into blocks that stay inside the sync endpoint's cell cap.
    origin_block, dest_block = _sync_chunk_shape(n)
    chunks: list[tuple[int, int, int, int]] = [
        (o, min(o + origin_block, n), d, min(d + dest_block, n))
        for o in range(0, n, origin_block)
        for d in range(0, n, dest_block)
    ]

    dist = [[0.0] * n for _ in range(n)]
    tmin = [[0.0] * n for _ in range(n)]

    sem = asyncio.Semaphore(AZURE_MAPS_CHUNK_CONCURRENCY)

    sync_url = "https://atlas.microsoft.com/route/matrix/sync/json"

    failed_chunks: list[tuple[int, int]] = []
    unroutable_cells: set[tuple[int, int]] = set()

    async with httpx.AsyncClient(timeout=300.0) as client:
        async def _one_attempt(
            o_start: int, o_end: int, d_start: int, d_end: int
        ) -> dict:
            body = {
                "origins": {
                    "type": "MultiPoint",
                    "coordinates": coords[o_start:o_end],
                },
                "destinations": {
                    "type": "MultiPoint",
                    "coordinates": coords[d_start:d_end],
                },
            }
            r = await client.post(sync_url, params=base_params, json=body)
            r.raise_for_status()
            return r.json()

        async def run_chunk(
            o_start: int, o_end: int, d_start: int, d_end: int
        ) -> None:
            last_exc: Exception | None = None
            async with sem:
                for attempt in range(1, AZURE_MAPS_CHUNK_RETRIES + 1):
                    try:
                        data = await _one_attempt(o_start, o_end, d_start, d_end)
                        last_exc = None
                        break
                    except Exception as exc:  # noqa: BLE001 — retryable boundary
                        last_exc = exc
                        retryable = _is_retryable_maps_error(exc)
                        if not retryable or attempt >= AZURE_MAPS_CHUNK_RETRIES:
                            break
                        delay = (AZURE_MAPS_CHUNK_BACKOFF_BASE ** attempt) + random.uniform(0, 0.5)
                        log.warning(
                            "Azure Maps chunk [%d..%d)x[%d..%d) attempt %d/%d failed (%s); "
                            "retrying in %.1fs",
                            o_start, o_end, d_start, d_end, attempt,
                            AZURE_MAPS_CHUNK_RETRIES, _maps_error_detail(exc), delay,
                        )
                        await asyncio.sleep(delay)
            if last_exc is not None:
                log.warning(
                    "Azure Maps chunk [%d..%d)x[%d..%d) failed after %d attempt(s) (%s); "
                    "per-cell haversine will fill it in",
                    o_start, o_end, d_start, d_end, attempt, _maps_error_detail(last_exc),
                )
                failed_chunks.append((o_start, o_end))
                unroutable_cells.update(
                    (i, j)
                    for i in range(o_start, o_end)
                    for j in range(d_start, d_end)
                    if i != j
                )
                return
            status_counts: Counter[str] = Counter()
            for i, row in enumerate(data.get("matrix", [])):
                gi = o_start + i
                for j, cell in enumerate(row):
                    gj = d_start + j
                    if gi == gj or not cell:
                        continue
                    # Per-cell status: only 200 cells carry a routeSummary dict.
                    # Non-200 cells (e.g. OUT_OF_REGION) put a string in
                    # `response` — skip them so the haversine fill-in below
                    # provides a fallback distance for that pair.
                    if cell.get("statusCode") != 200:
                        status_counts[str(cell.get("statusCode") or "missing")] += 1
                        unroutable_cells.add((gi, gj))
                        continue
                    resp = cell.get("response")
                    if not isinstance(resp, dict):
                        continue
                    summary = resp.get("routeSummary") or {}
                    dist[gi][gj] = (summary.get("lengthInMeters", 0) or 0) / 1609.344
                    tmin[gi][gj] = (summary.get("travelTimeInSeconds", 0) or 0) / 60.0
                    if dist[gi][gj] <= 0 or tmin[gi][gj] <= 0:
                        unroutable_cells.add((gi, gj))
            if status_counts:
                log.warning(
                    "Azure Maps chunk [%d..%d) destinations=%d cells=%d returned "
                    "non-200 cell statuses: %s",
                    o_start, o_end, n, (o_end - o_start) * n,
                    dict(sorted(status_counts.items())),
                )

        await asyncio.gather(*(run_chunk(*chunk) for chunk in chunks))

    # If every chunk failed, raise so the outer fallback marks the matrix as
    # api_error rather than silently returning all-zero rows that the haversine
    # filler below would paper over (masking total Azure Maps unavailability).
    if failed_chunks and len(failed_chunks) == len(chunks):
        raise RuntimeError(
            f"Azure Maps: all {len(chunks)} chunk(s) failed after retries"
        )

    # Fill any cells the API couldn't route (OUT_OF_REGION, dropped pairs, etc.)
    # with a haversine estimate so the solver never sees a free 0-cost edge
    # between distinct locations.
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            if dist[i][j] <= 0:
                unroutable_cells.add((i, j))
                miles = _haversine_miles(locations[i], locations[j]) * ROAD_FACTOR
                dist[i][j] = miles
                tmin[i][j] = (miles / AVG_TRUCK_SPEED_MPH) * 60.0

    return dist, tmin, unroutable_cells


def build_cost_matrix(
    locations: Sequence[Location],
    *,
    departure_time: datetime | str | None = None,
    traffic: TrafficMode = "off",
    strict: bool = False,
) -> CostMatrix:
    """Build distance + travel-time matrices.

    Parameters
    ----------
    locations:
        Ordered list of Locations; matrix indices match this order.
        Callers should pre-filter to only the locations actually needed for
        the solve (typically depot + every order destination) to keep the
        matrix small.
    departure_time:
        Optional ISO8601 string or aware ``datetime``. When set together with
        ``traffic != "off"``, congestion-aware travel times are requested.
    traffic:
        ``"off"`` (default) for the existing static behavior.
        ``"live"`` for congestion-aware times.
        ``"auto"`` enables traffic only when ``departure_time`` is given.
    strict:
        When ``True``, raise :class:`CostMatrixError` instead of falling back
        to the haversine approximation. Use this when the caller would rather
        fail than report distances that aren't truck-routed (the API path sets
        this from the ``require_azure_maps`` setting).
    """
    codes = [loc.location_code for loc in locations]
    api_key = os.getenv("AZURE_MAPS_KEY", "").strip()
    depart = _normalize_departure(departure_time)
    n = len(locations)

    want_traffic = (
        traffic == "live"
        or (traffic == "auto" and depart is not None)
    )
    if want_traffic and depart is None:
        depart = datetime.now(timezone.utc) + timedelta(minutes=30)

    # Decide why we'd skip Azure Maps before trying.
    fallback_reason: str | None = None
    if not api_key:
        fallback_reason = "no_key"
    elif not _env_true("ALLOW_BILLABLE_AZURE_MAPS"):
        fallback_reason = "billing_disabled"
    elif n > AZURE_MAPS_MAX_LOCATIONS:
        fallback_reason = "too_large"

    if fallback_reason is None and n > 0:
        depart_bucket = _depart_bucket_iso(depart) if want_traffic else None
        ck = _cache_key(locations, depart_bucket, want_traffic)
        cached = _cache_load(ck)
        if cached is not None:
            dist, tmin, uncertified_cells = cached
            return CostMatrix(
                codes, dist, tmin,
                used_azure_maps=True,
                traffic_mode="live" if want_traffic else "static",
                departure_time_iso=depart.isoformat() if (want_traffic and depart) else None,
                cached=True,
                uncertified_pairs=_code_pairs(codes, uncertified_cells),
                assembly_version=MATRIX_ASSEMBLY_VERSION,
            )
        try:
            _reserve_maps_transactions(estimate_routing_transactions(n))
            dist, tmin, uncertified_cells = _run_coro_sync(_azure_maps_matrix(
                locations, api_key,
                departure_time=depart if want_traffic else None,
                use_traffic=want_traffic,
            ))
            _cache_save(ck, dist, tmin, uncertified_cells)
            return CostMatrix(
                codes, dist, tmin,
                used_azure_maps=True,
                traffic_mode="live" if want_traffic else "static",
                departure_time_iso=depart.isoformat() if (want_traffic and depart) else None,
                uncertified_pairs=_code_pairs(codes, uncertified_cells),
                assembly_version=MATRIX_ASSEMBLY_VERSION,
            )
        except CostMatrixError:
            raise
        except Exception as _e:
            log.warning(
                "Azure Maps matrix failed (%s): %s; falling back to haversine",
                type(_e).__name__, _e,
            )
            fallback_reason = "api_error"

    # Strict mode: refuse the haversine approximation — fail loudly so callers
    # never report non-truck-routed mileage/cost as if it were real.
    if strict and fallback_reason is not None:
        if fallback_reason == "no_key":
            raise CostMatrixError(
                "AZURE_MAPS_KEY is not set, so real truck-routed distances are "
                "unavailable. Strict mode (require_azure_maps) refuses the "
                "haversine approximation. Set AZURE_MAPS_KEY to use Azure Maps."
            )
        if fallback_reason == "billing_disabled":
            raise CostMatrixError(
                "Billable Azure Maps calls are disabled. Set "
                "ALLOW_BILLABLE_AZURE_MAPS=true only in the production runtime "
                "or for an explicitly approved billable validation."
            )
        if fallback_reason == "too_large":
            raise CostMatrixError(
                f"{n} locations exceed the Azure Maps ceiling of "
                f"{AZURE_MAPS_MAX_LOCATIONS}; strict mode refuses the haversine "
                "approximation. Reduce the routed location set."
            )
        raise CostMatrixError(
            "Azure Maps Route Matrix failed and strict mode refuses the "
            "haversine approximation — see the warning log for the underlying "
            "error. Retry, or unset require_azure_maps to allow the fallback."
        )

    dist, tmin = _haversine_matrix(locations)
    mode = "live-fallback-haversine" if want_traffic else "static-haversine"
    return CostMatrix(
        codes, dist, tmin,
        used_azure_maps=False,
        traffic_mode=mode,
        departure_time_iso=depart.isoformat() if (want_traffic and depart) else None,
        fallback_reason=fallback_reason,
        assembly_version=MATRIX_ASSEMBLY_VERSION,
    )


# --- matrix cache helpers --------------------------------------------------

def _depart_bucket_iso(depart: datetime | None) -> str | None:
    if depart is None:
        return None
    minute = (depart.minute // MATRIX_CACHE_BUCKET_MINUTES) * MATRIX_CACHE_BUCKET_MINUTES
    bucketed = depart.replace(minute=minute, second=0, microsecond=0)
    return bucketed.isoformat()


def _cache_key(locations: Sequence[Location], depart_bucket: str | None,
               want_traffic: bool) -> str:
    payload = {
        "locs": [(l.location_code, round(l.latitude, 6), round(l.longitude, 6))
                 for l in locations],
        "depart": depart_bucket,
        "traffic": want_traffic,
        # v2 could contain destination chunks written into the wrong columns.
        "v": MATRIX_ASSEMBLY_VERSION,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


@lru_cache(maxsize=2)
def _shared_cache_client(url: str):
    import redis

    return redis.from_url(
        url,
        decode_responses=False,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def _shared_cache_read(key: str) -> str | bytes | None:
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return None
    try:
        return _shared_cache_client(url).get(f"{MATRIX_SHARED_CACHE_PREFIX}{key}")
    except Exception as exc:  # noqa: BLE001 — shared cache is best-effort
        log.warning("shared matrix cache read failed (%s)", type(exc).__name__)
        return None


def _shared_cache_write(key: str, payload: str) -> None:
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return
    try:
        _shared_cache_client(url).set(
            f"{MATRIX_SHARED_CACHE_PREFIX}{key}",
            payload,
            ex=MATRIX_SHARED_CACHE_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 — shared cache is best-effort
        log.warning("shared matrix cache write failed (%s)", type(exc).__name__)


def _reserve_maps_transactions(transactions: int) -> int | None:
    raw_limit = os.getenv("AZURE_MAPS_MONTHLY_TRANSACTION_LIMIT", "").strip()
    if not raw_limit:
        return None
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise CostMatrixError(
            "AZURE_MAPS_MONTHLY_TRANSACTION_LIMIT must be an integer"
        ) from exc
    if limit <= 0:
        raise CostMatrixError("The Azure Maps monthly transaction limit is zero")
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        raise CostMatrixError(
            "The Azure Maps transaction limit requires REDIS_URL so reservations "
            "are shared across replicas"
        )
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    key = f"{MAPS_BUDGET_PREFIX}{month}"
    script = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local proposed = current + tonumber(ARGV[1])
if proposed > tonumber(ARGV[2]) then
  return -1
end
redis.call('SET', KEYS[1], proposed, 'EX', ARGV[3])
return proposed
"""
    try:
        reserved = int(_shared_cache_client(url).eval(
            script,
            1,
            key,
            transactions,
            limit,
            MAPS_BUDGET_TTL_SECONDS,
        ))
    except Exception as exc:  # noqa: BLE001 — cost control must fail closed
        raise CostMatrixError(
            "Unable to reserve Azure Maps transactions in the shared budget counter"
        ) from exc
    if reserved < 0:
        raise CostMatrixError(
            f"Azure Maps monthly transaction limit would be exceeded: "
            f"request={transactions}, limit={limit}"
        )
    log.info(
        "Azure Maps budget reservation: request=%d month_total=%d limit=%d",
        transactions, reserved, limit,
    )
    return reserved


def _code_pairs(codes: list[str], cells: set[tuple[int, int]]) -> set[tuple[str, str]]:
    return {
        (codes[i], codes[j])
        for i, j in cells
        if 0 <= i < len(codes) and 0 <= j < len(codes)
    }


def _cache_load(
    key: str,
) -> tuple[list[list[float]], list[list[float]], set[tuple[int, int]]] | None:
    path = _cache_dir() / f"{key}.json"
    if path.exists():
        try:
            data = json.loads(path.read_text())
            cells = {
                tuple(pair)
                for pair in data.get("uncertified", data.get("unroutable", []))
            }
            return data["dist"], data["tmin"], cells
        except Exception as exc:  # noqa: BLE001 — cache is best-effort
            log.warning("matrix cache read failed (%s): %s", path.name, exc)
    shared = _shared_cache_read(key)
    if shared is None:
        return None
    try:
        data = json.loads(shared)
        path.write_text(json.dumps(data))
        cells = {
            tuple(pair)
            for pair in data.get("uncertified", data.get("unroutable", []))
        }
        return data["dist"], data["tmin"], cells
    except Exception as exc:  # noqa: BLE001 — cache is best-effort
        log.warning("shared matrix cache payload invalid (%s)", type(exc).__name__)
        return None


def _cache_save(
    key: str,
    dist: list[list[float]],
    tmin: list[list[float]],
    uncertified_cells: set[tuple[int, int]],
) -> None:
    path = _cache_dir() / f"{key}.json"
    payload = json.dumps({
        "dist": dist,
        "tmin": tmin,
        "uncertified": sorted([list(pair) for pair in uncertified_cells]),
    })
    try:
        path.write_text(payload)
    except Exception as exc:  # noqa: BLE001 — cache is best-effort
        log.warning("matrix cache write failed (%s): %s", path.name, exc)
    _shared_cache_write(key, payload)


def _edge_cache_key(origin: Location, destination: Location) -> str:
    payload = (
        round(origin.latitude, 6), round(origin.longitude, 6),
        round(destination.latitude, 6), round(destination.longitude, 6),
        "truck-directions-v1",
    )
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def _edge_cache_load(key: str) -> EdgeCertification | None:
    path = _cache_dir() / "edge-certificates" / f"{key}.json"
    raw: str | bytes | None = None
    if path.exists():
        try:
            age_seconds = datetime.now(timezone.utc).timestamp() - path.stat().st_mtime
            if age_seconds <= MATRIX_SHARED_CACHE_TTL_SECONDS:
                raw = path.read_text()
            else:
                path.unlink(missing_ok=True)
        except Exception:
            raw = None
    if raw is None:
        url = os.getenv("REDIS_URL", "").strip()
        if url:
            try:
                raw = _shared_cache_client(url).get(f"{EDGE_SHARED_CACHE_PREFIX}{key}")
            except Exception as exc:  # noqa: BLE001
                log.warning("edge certification cache read failed (%s)", type(exc).__name__)
    if raw is None:
        return None
    try:
        return EdgeCertification(**json.loads(raw))
    except Exception as exc:  # noqa: BLE001
        log.warning("edge certification cache payload invalid (%s)", type(exc).__name__)
        return None


def _edge_cache_save(key: str, certification: EdgeCertification) -> None:
    payload = json.dumps(certification.__dict__)
    directory = _cache_dir() / "edge-certificates"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{key}.json").write_text(payload)
    except Exception as exc:  # noqa: BLE001
        log.warning("edge certification local cache write failed (%s)", type(exc).__name__)
    url = os.getenv("REDIS_URL", "").strip()
    if url:
        try:
            _shared_cache_client(url).set(
                f"{EDGE_SHARED_CACHE_PREFIX}{key}",
                payload,
                ex=MATRIX_SHARED_CACHE_TTL_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("edge certification shared cache write failed (%s)", type(exc).__name__)


def _polyline_miles(points: list[dict], start_index: int = 0) -> float:
    miles = 0.0
    for first, second in zip(points[start_index:], points[start_index + 1:]):
        lat1 = math.radians(first["latitude"])
        lat2 = math.radians(second["latitude"])
        dlat = lat2 - lat1
        dlon = math.radians(second["longitude"] - first["longitude"])
        value = (
            math.sin(dlat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        )
        miles += 2 * EARTH_RADIUS_MI * math.asin(math.sqrt(value))
    return miles


async def _fetch_edge_certifications(
    pairs: list[tuple[str, str]],
    locations: dict[str, Location],
    api_key: str,
) -> tuple[dict[tuple[str, str], EdgeCertification], int]:
    """Certify edges, retrying transient failures. Returns (results, calls made).

    A burst of concurrent Directions calls sheds a few requests to timeouts and
    throttling. Leaving those uncertified would strand the edge on its haversine
    seed, which on a mountain crossing understates real truck miles by ~50%.
    """
    semaphore = asyncio.Semaphore(EDGE_CERTIFY_CONCURRENCY)
    out: dict[tuple[str, str], EdgeCertification] = {}
    attempts = 0

    async with httpx.AsyncClient(timeout=180.0) as client:
        async def fetch(pair: tuple[str, str]) -> None:
            origin, destination = (locations[pair[0]], locations[pair[1]])
            async with semaphore:
                response = await client.get(
                    "https://atlas.microsoft.com/route/directions/json",
                    params={
                        "api-version": "1.0",
                        "query": (
                            f"{origin.latitude},{origin.longitude}:"
                            f"{destination.latitude},{destination.longitude}"
                        ),
                        "routeType": "fastest",
                        "travelMode": "truck",
                        "traffic": "false",
                        "sectionType": "motorway",
                        "subscription-key": api_key,
                    },
                )
                response.raise_for_status()
                route = response.json()["routes"][0]
                summary = route["summary"]
                points = route["legs"][0].get("points") or []
                motorway_ends = [
                    section["endPointIndex"]
                    for section in route.get("sections") or []
                    if section.get("sectionType") == "MOTORWAY"
                ]
                off_start = max(motorway_ends) if motorway_ends else 0
                out[pair] = EdgeCertification(
                    distance_miles=summary["lengthInMeters"] / 1609.344,
                    time_minutes=summary["travelTimeInSeconds"] / 60.0,
                    off_motorway_end_miles=_polyline_miles(points, off_start),
                )

        pending = list(pairs)
        for attempt in range(EDGE_CERTIFY_ATTEMPTS):
            if not pending:
                break
            if attempt:
                await asyncio.sleep(EDGE_CERTIFY_RETRY_SECONDS * attempt)
            attempts += len(pending)
            results = await asyncio.gather(
                *(fetch(pair) for pair in pending),
                return_exceptions=True,
            )
            failed: list[tuple[tuple[str, str], Exception]] = [
                (pair, result)
                for pair, result in zip(pending, results)
                if isinstance(result, Exception)
            ]
            pending = [pair for pair, _ in failed]
            if pending and attempt == EDGE_CERTIFY_ATTEMPTS - 1:
                for pair, error in failed:
                    log.warning(
                        "Route Directions certification failed for %s->%s after "
                        "%d attempt(s) (%s)",
                        pair[0], pair[1], EDGE_CERTIFY_ATTEMPTS,
                        _maps_error_detail(error),
                    )
    return out, attempts


def certify_route_edges(
    matrix: CostMatrix,
    locations: dict[str, Location],
    pairs: set[tuple[str, str]],
) -> int:
    """Certify final used truck edges with Route Directions and cache them."""
    wanted = sorted({
        pair for pair in pairs
        if pair[0] != pair[1]
        and pair[0] in locations
        and pair[1] in locations
        and pair[0] in matrix.location_codes
        and pair[1] in matrix.location_codes
    })
    already_present = set(matrix.edge_certifications)
    missing: list[tuple[str, str]] = []
    for pair in wanted:
        certification = _edge_cache_load(
            _edge_cache_key(locations[pair[0]], locations[pair[1]])
        )
        if certification is None:
            missing.append(pair)
        else:
            matrix.edge_certifications[pair] = certification
    if missing:
        api_key = os.getenv("AZURE_MAPS_KEY", "").strip()
        if not api_key or not _env_true("ALLOW_BILLABLE_AZURE_MAPS"):
            return 0
        _reserve_maps_transactions(len(missing))
        fetched, attempts = _run_coro_sync(
            _fetch_edge_certifications(missing, locations, api_key)
        )
        # Retries are billable too; reserve the overage after the fact so the
        # counter reflects real usage rather than the first-attempt estimate.
        if attempts > len(missing):
            _reserve_maps_transactions(attempts - len(missing))
        matrix.directions_transactions += attempts
        for pair, certification in fetched.items():
            matrix.edge_certifications[pair] = certification
            _edge_cache_save(
                _edge_cache_key(locations[pair[0]], locations[pair[1]]),
                certification,
            )
    for pair, certification in matrix.edge_certifications.items():
        if pair not in wanted:
            continue
        origin_index = matrix.index_of(pair[0])
        destination_index = matrix.index_of(pair[1])
        matrix.distances_miles[origin_index][destination_index] = certification.distance_miles
        matrix.times_minutes[origin_index][destination_index] = certification.time_minutes
        matrix.uncertified_pairs.discard(pair)
    return sum(
        1 for pair in wanted
        if pair in matrix.edge_certifications and pair not in already_present
    )
