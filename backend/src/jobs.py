"""Job records for long-running optimize runs.

The SWA front door drops a request at ~45 s, but a full replenishment board can
solve for longer than that. ``POST /api/optimize/async`` therefore returns a job
id immediately and the browser polls ``GET /api/optimize/jobs/{id}``; each poll
is a sub-second request, so the front door never sees a long-lived connection.

Records live in the same Redis the session store uses, so a poll served by a
different replica than the one running the solve still sees the result. Redis
is required for that to hold: with the in-memory fallback (single replica, or
Redis degraded) a poll can land on a replica that has never heard of the job.
See :func:`job_store_is_shared`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from .config import settings
from .state import InMemoryStore, RedisStore, ResilientStore, SessionStore

log = logging.getLogger(__name__)

# Jobs are polled for minutes, not hours; an hour of retention is plenty to
# survive a slow client and keeps finished payloads from piling up in Redis.
JOB_TTL_SECONDS = 60 * 60

# A running job whose worker has not checked in for this long is treated as
# dead. Without this a replica restart mid-solve leaves the browser polling a
# job that will never finish.
JOB_STALE_SECONDS = 5 * 60

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"


class _JobRedisStore(RedisStore):
    _PREFIX = "fleetrouting:job:"

    def _write(self, sid: str, sess: dict[str, Any]) -> None:
        import pickle

        self._r.set(self._key(sid), pickle.dumps(sess), ex=JOB_TTL_SECONDS)


def _make_job_store() -> SessionStore:
    url = (os.getenv("REDIS_URL") or getattr(settings, "redis_url", None) or "").strip()
    if url:
        try:
            return ResilientStore(_JobRedisStore(url))
        except Exception as e:  # noqa: BLE001 - fall back rather than crash boot
            log.warning(
                "REDIS_URL set but Redis is unreachable (%s: %s); async optimize "
                "jobs fall back to in-memory (single-replica only)",
                type(e).__name__, e,
            )
    else:
        log.warning(
            "no REDIS_URL: async optimize jobs are per-replica, so a poll routed "
            "to a different replica will 404. Fine for single-replica dev; set "
            "REDIS_URL (and/or ingress sticky sessions) before scaling out."
        )
    return InMemoryStore()


job_store: SessionStore = _make_job_store()


def new_job(session_id: str) -> str:
    now = time.time()
    job_id = uuid.uuid4().hex[:12]
    job_store.save(job_id, {
        "job_id": job_id,
        "session_id": session_id,
        "status": QUEUED,
        "stage": "queued",
        "created_at": now,
        "updated_at": now,
        "response": None,
        "error": None,
    })
    return job_id


def touch(
    job_id: str, *, status: str | None = None, stage: str | None = None, progress: dict[str, Any] | None = None,
) -> None:
    """Heartbeat a job so it is not mistaken for one orphaned by a restart.

    ``progress`` is what a poller may show while the job runs (a long job such as the constraint sweep reports the
    results it already has); it replaces the previous value and is cleared when the job ends.
    """
    try:
        job = job_store.get(job_id)
    except KeyError:
        return
    if status is not None:
        job["status"] = status
    if stage is not None:
        job["stage"] = stage
    if progress is not None:
        job["progress"] = progress
    job["updated_at"] = time.time()
    job_store.save(job_id, job)


def finish(job_id: str, response: dict[str, Any]) -> None:
    try:
        job = job_store.get(job_id)
    except KeyError:
        return
    job.update(status=DONE, stage="done", response=response, updated_at=time.time())
    job_store.save(job_id, job)


def fail(job_id: str, error: str) -> None:
    try:
        job = job_store.get(job_id)
    except KeyError:
        return
    job.update(status=FAILED, stage="failed", error=error, updated_at=time.time())
    job_store.save(job_id, job)


def accepted(job_id: str, session_id: str) -> dict[str, Any]:
    """The 202 body that tells the caller which job to poll."""
    return {"job_id": job_id, "session_id": session_id, "status": QUEUED}


def start_background(
    session_id: str, work: Callable[..., Awaitable[dict[str, Any]]], *, name: str, with_job_id: bool = False,
) -> str:
    """Run ``work`` as a job the shared poll reports on, and return its id.

    A dedicated thread with its own loop, not ``asyncio.create_task``: the job has to outlive the request that
    started it, and a task on the request's loop does not reliably survive it (notably under TestClient). An
    HTTP error the work raises is reported as ``"<status>: <detail>"``, as the async optimize reports it.
    ``with_job_id`` calls ``work(job_id)`` instead of ``work()``, so the work can :func:`touch` its own job.
    """
    job_id = new_job(session_id)
    call = (lambda: work(job_id)) if with_job_id else work
    threading.Thread(
        target=lambda: asyncio.run(_report(job_id, name, "solving", call)),
        name=f"{name}-job-{job_id}",
        daemon=True,
    ).start()
    return job_id


# Tasks started by ``start_on_loop``: the loop keeps only a weak reference to a task, so hold them until they end.
_LOOP_TASKS: set[asyncio.Task] = set()


def start_on_loop(session_id: str, work: Callable[[str], Awaitable[dict[str, Any]]], *, name: str) -> str:
    """Run ``work(job_id)`` as a job on the caller's running event loop, and return its id.

    For work that holds clients bound to that loop, such as a chat turn's model and MCP connections, which the
    separate loop of :func:`start_background` cannot share. The task is kept until it ends, so it outlives the request
    that started it, and ``work`` may call :func:`touch` with the id to say what it is doing.
    """
    job_id = new_job(session_id)
    task = asyncio.get_running_loop().create_task(
        _report(job_id, name, "working", lambda: work(job_id)), name=f"{name}-job-{job_id}",
    )
    _LOOP_TASKS.add(task)
    task.add_done_callback(_LOOP_TASKS.discard)
    return job_id


async def _report(job_id: str, name: str, stage: str, work: Callable[[], Awaitable[dict[str, Any]]]) -> None:
    """Run ``work`` and record how it ended on the job: its response, or why it failed."""
    touch(job_id, status=RUNNING, stage=stage)
    try:
        response = await work()
    except HTTPException as e:
        fail(job_id, f"{e.status_code}: {e.detail}")
    except Exception as e:  # noqa: BLE001 - the poller is the only reporter
        log.exception("%s job %s failed", name, job_id)
        fail(job_id, f"{type(e).__name__}: {e}")
    else:
        finish(job_id, response)


def public_view(job: dict[str, Any]) -> dict[str, Any]:
    """The polled payload, with stale running jobs reported as failed.

    A worker that died mid-solve cannot report its own failure, so staleness is
    evaluated on read instead.
    """
    status = job.get("status")
    elapsed = time.time() - float(job.get("created_at") or time.time())
    if status == RUNNING and time.time() - float(job.get("updated_at") or 0) > JOB_STALE_SECONDS:
        status = FAILED
        job = {**job, "error": (
            "the worker running this job stopped reporting progress "
            "(the backend instance was likely restarted or recycled); "
            "run it again"
        )}
    out = {
        "job_id": job.get("job_id"),
        "session_id": job.get("session_id"),
        "status": status,
        "stage": job.get("stage"),
        "elapsed_seconds": round(elapsed, 1),
    }
    if status == DONE:
        out["response"] = job.get("response")
    elif job.get("progress") is not None:
        out["progress"] = job["progress"]
    if status == FAILED:
        out["error"] = job.get("error")
    return out
