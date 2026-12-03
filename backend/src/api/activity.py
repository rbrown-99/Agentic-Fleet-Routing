"""GET /api/activity - how much routing each DC's team does in this tool, week by week (see activity.py).

Read-only: it reads the plan-event log and the count of answers on the Questions tab, writes nothing and spends no
Azure Maps transaction. It sits behind the site-access gate like the rest of /api.

When the run history cannot be read it answers 503 and shows no counts: a quiet week that was really a failed read
would tell a reader that a team had stopped routing.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Response

from .. import activity, persistence

router = APIRouter(prefix="/api", tags=["activity"])

UNREADABLE = "The run history could not be read just now, so no counts are shown rather than counts that are too low. Try again in a minute."


@router.get("/activity")
def get_activity(
    response: Response,
    weeks: int = Query(activity.DEFAULT_WEEKS, ge=1, le=activity.MAX_WEEKS, description="How many weeks, newest first."),
    include_hidden: bool = Query(
        False, description="Also count engineering, Demo-tab and untagged runs, which are left out by default.",
    ),
):
    now = datetime.now(timezone.utc)
    try:
        read = activity.load_events()
    except persistence.PlanEventsUnreadable:
        raise HTTPException(status_code=503, detail=UNREADABLE, headers={"Cache-Control": "no-store"}) from None
    answers = activity.load_answers()
    response.headers["Cache-Control"] = "no-store"
    return activity.summarize(
        read.events, answers, now=now, weeks=weeks, include_hidden=include_hidden, events_complete=read.complete,
    )
