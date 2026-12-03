"""GET /api/dc-profiles — distribution centers the planner can run."""
from __future__ import annotations

from fastapi import APIRouter

from ..dc_profiles import DEFAULT_PROFILE_ID, list_profiles, profile_summary
from ..open_questions import load_catalog

router = APIRouter(prefix="/api", tags=["dc-profiles"])


def _working_assumptions_available() -> bool:
    return any(
        question.assumption is not None and question.assumption.kind == "working"
        for question in load_catalog().questions
    )


@router.get("/dc-profiles")
async def dc_profiles_endpoint() -> dict:
    return {
        "default_profile": DEFAULT_PROFILE_ID,
        "profiles": [profile_summary(profile) for profile in list_profiles()],
        # Plan setup offers its Working assumptions switch only while some question is one.
        "working_assumptions_available": _working_assumptions_available(),
    }
