"""The form fields the site's page sends to ``POST /api/parse`` for each DC, in one place.

A replay or audit that posts a board with fewer fields plans with the server's defaults and not what the page plans: the
November 10 replays did (the then-default ``cost_model=legacy``, and the two not-due stores kept), and their findings were
withdrawn. Import :func:`form_data` instead of writing the dict by hand. ``backend/tests/test_page_settings.py`` fails
when these fields disagree with the server's defaults, the DC profiles or the page's own defaults.

What the page sends is ``parseFiles`` in ``frontend/src/components/FileUpload.tsx`` with every control left alone. It
also sends ``X-Run-Origin: engineering`` from our own tools so a check never counts as a team run on the Activity tab.
:func:`post_optimize` posts the optimize that follows.
"""
from __future__ import annotations

import json
from typing import Any

RUN_ORIGIN_HEADER = {"X-Run-Origin": "engineering"}

PAGE_FIELDS: dict[str, dict[str, str]] = {
    "slc": {
        "use_default_reference": "true",
        "use_default_driver_schedule": "true",
        "commodity_mixing_policy": "open",
        "cost_model": "per_minute",
        "dc_profile": "slc",
        "cost_center": "slc",
        "schedule_mode": "flag",
    },
    # Denver has no driver-schedule upload and no combo list, so the page sends no schedule field and always "open".
    "denver": {
        "use_default_reference": "true",
        "commodity_mixing_policy": "open",
        "cost_model": "per_minute",
        "dc_profile": "denver",
        "cost_center": "denver",
    },
}


def form_data(dc: str = "slc", **overrides: str) -> dict[str, str]:
    """The form a run on ``dc`` posts to ``/api/parse``, with any field the run changes (for example
    ``crossdock_only_stores="plan"``, ``delivery_day="fri"``) added or replaced."""
    try:
        fields = dict(PAGE_FIELDS[dc])
    except KeyError:
        raise ValueError(f"no page settings for DC {dc!r}; known: {', '.join(sorted(PAGE_FIELDS))}") from None
    fields.update(overrides)
    return fields


def post_optimize(client: Any, data: dict[str, str], **kwargs: Any) -> Any:
    """``POST /api/optimize``. SLC refuses a board with a commodity code the pilot does not know until a router names its
    group; a replay names each Fresh, as every plan did before the stop, so its figures stay comparable."""
    response = client.post("/api/optimize", data=data, **kwargs)
    try:
        detail = response.json().get("detail") if response.status_code == 422 else None
    except ValueError:
        detail = None
    if isinstance(detail, dict) and detail.get("code") == "UNRESOLVED_COMMODITY_CODES":
        named = {item["code"]: "fresh" for item in detail["codes"]}
        response = client.post("/api/optimize", data={**data, "commodity_groups": json.dumps(named)}, **kwargs)
    return response
