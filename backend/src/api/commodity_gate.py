"""The commodity-group gate on the routes that plan a session: name what a router chose, or refuse with a 422.

``POST /api/optimize``, ``/api/optimize/async`` and ``/api/append-orders`` take ``commodity_groups``, a JSON object that names
each unknown commodity code as ``fresh``, ``frozen`` or ``grocery``. A session whose lines still carry a code nobody has
named is refused before anything is solved or sent to Azure Maps:

    {"detail": {"code": "UNRESOLVED_COMMODITY_CODES", "message": "...", "codes": [{"code", "lines", "weight_lbs", "cube"}]}}
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import HTTPException

from .. import commodity_groups
from ..dc_profiles import DcProfile, profile_for_bundle
from ..models import Order


def supplied_groups(raw: str | None) -> dict[str, str]:
    """The groups a request names; a malformed value is a 422."""
    try:
        return commodity_groups.parse_commodity_groups(raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def refusal(error: commodity_groups.UnresolvedCommodityCodes) -> HTTPException:
    return HTTPException(
        422, detail={"code": commodity_groups.ERROR_CODE, "message": str(error), "codes": error.codes},
    )


def name_session_or_refuse(sess: dict, raw: str | None) -> bool:
    """Plan the session's unknown codes in the groups its router named, and keep them on it; else refuse with a 422.

    Returns whether the session changed, for the caller to save: it keeps the choices where its own store holds the plan.
    """
    supplied = supplied_groups(raw)
    try:
        return commodity_groups.name_session(sess, profile_for_bundle(sess.get("bundle")), supplied)
    except commodity_groups.UnresolvedCommodityCodes as error:
        raise refusal(error) from error


def name_orders_or_refuse(
    orders: Sequence[Order], profile: DcProfile, raw: str | None, stored: Mapping[str, str] | None = None,
    *, planned: Sequence[Order] | None = None,
) -> tuple[list[Order], dict[str, str]]:
    """Orders not yet in a session, each unknown code planned in the group named, and the choices to keep; else a 422.

    ``planned`` are the lines that will be planned when they are not all of ``orders``: a line left off the plan needs no group.
    """
    supplied = supplied_groups(raw)
    try:
        _, groups = commodity_groups.resolve(orders if planned is None else planned, profile, stored, supplied)
    except commodity_groups.UnresolvedCommodityCodes as error:
        raise refusal(error) from error
    return commodity_groups.reclassify(orders, groups, profile.commodity_overrides), groups
