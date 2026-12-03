"""Stores a DC always plans as a layover.

Acme Denver: "We have some stores that are always planned as a layover. Can
you change the system, so these stores are a layover if they are on any route?",
naming 60, 62, 64, 67, 581, 583, 801, 824, 1438, 1554, 1892 and 2004. A route that
serves one lays over after its last delivery, as every layover does (all product
is delivered first, Acme 2026-09-23), even when the whole tour would fit the
11-hour driving and 14-hour duty limits. A delivery that falls outside the hours is
still a blocker, never a layover.

The list is the DC's standing list (``DcProfile.store_layover_rule``), copied onto
each session's constraints so a saved session keeps the list it was planned with.
A run may replace it in Plan setup. Sessions made before the answer have no list and
plan as they did.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence

from ..dc_profiles import DcProfile
from ..models import ConstraintBundle

MAX_LAYOVER_STORES = 200
# What a run sends to say it has no layover stores. An empty form field is not a dependable way to say so:
# a client, a proxy or another FastAPI version may drop it, and the run would silently take the standing list.
NO_LAYOVER_STORES = "none"
TYPED_SOURCE = "typed in Plan setup for this run"
CLEARED_SOURCE = "cleared in Plan setup"


def sorted_codes(codes: Iterable[str]) -> list[str]:
    """Store numbers in numeric order."""
    return sorted(codes, key=lambda code: (not code.isdigit(), int(code) if code.isdigit() else 0, code))


def store_phrase(codes: Sequence[str]) -> str:
    """"store 60", "stores 60 and 62" or "stores 60, 62 and 64"; empty for none."""
    if not codes:
        return ""
    if len(codes) == 1:
        return f"store {codes[0]}"
    return f"stores {', '.join(codes[:-1])} and {codes[-1]}"


def layover_codes(bundle: ConstraintBundle) -> frozenset[str]:
    """The session's layover stores; empty for a session made before the answer."""
    return frozenset(getattr(bundle, "layover_stores", None) or ())


def layover_source(bundle: ConstraintBundle) -> str:
    return getattr(bundle, "layover_stores_source", None) or "the list for this plan"


def layover_stores_on_route(route, bundle: ConstraintBundle) -> list[str]:
    """The route's layover stores, in stop order."""
    codes = layover_codes(bundle)
    if not codes:
        return []
    found: list[str] = []
    for stop in route.stops:
        if stop.location_code in codes and stop.location_code not in found:
            found.append(stop.location_code)
    return found


def parse_layover_stores(text: str | None) -> tuple[str, ...] | None:
    """Store numbers typed for a run, in numeric order. Raises ValueError.

    ``None`` means nothing was sent, so the DC's standing list applies. The word ``none`` means
    the run has no layover stores (an empty value reads the same when it arrives).
    """
    if text is None:
        return None
    if text.strip().casefold() == NO_LAYOVER_STORES:
        return ()
    from ..parser.delivery_schedule_parser import normalize_store_code

    codes: list[str] = []
    for token in re.split(r"[\s,;]+", text.strip()):
        if not token:
            continue
        code = normalize_store_code(token)
        if code is None or not code.isdigit():
            raise ValueError(
                f"Layover stores are store numbers separated by commas, for example 60, 62, 581; "
                f"{token[:20]!r} is not a store number."
            )
        if code not in codes:
            codes.append(code)
    if len(codes) > MAX_LAYOVER_STORES:
        raise ValueError(f"List at most {MAX_LAYOVER_STORES} layover stores")
    return tuple(sorted_codes(codes))


def apply_layover_stores(
    bundle: ConstraintBundle, profile: DcProfile, requested: tuple[str, ...] | None,
) -> None:
    """Set the session's layover stores: the DC's standing list, or the run's own."""
    rule = profile.store_layover_rule
    standing = sorted_codes(rule.stores) if rule else []
    if requested is not None and requested != tuple(standing):
        bundle.layover_stores = list(requested)
        bundle.layover_stores_source = TYPED_SOURCE if requested else CLEARED_SOURCE
        return
    bundle.layover_stores = standing
    bundle.layover_stores_source = rule.cite if rule else None


def layover_notes(
    bundle: ConstraintBundle, profile: DcProfile, known_codes: Collection[str],
) -> tuple[list[str], list[str]]:
    """The plan's notes on the layover stores: what was applied, and what needs a look.

    A session saved before this release has neither field, so they are read with ``getattr``.
    """
    origin = getattr(bundle, "layover_stores_source", None)
    codes = sorted_codes(layover_codes(bundle))
    source = layover_source(bundle)
    if not codes:
        if origin != CLEARED_SOURCE:
            return [], []
        return [
            f"Stores that always lay over: none for this run ({source}); "
            f"{profile.label}'s standing list does not apply."
        ], []
    applied = [(
        f"Stores that always lay over ({source}): {', '.join(codes)}. "
        "A route that serves any of them lays over after its last delivery."
    )]
    unknown = [code for code in codes if code not in known_codes]
    where = (
        "Check the numbers typed in Plan setup."
        if origin == TYPED_SOURCE
        else "The standing list names them, but the store list this run uses does not have them."
    )
    attention = [(
        f"Layover stores not in the {profile.label} store list, so no route can serve "
        f"them: {', '.join(unknown)}. {where}"
    )] if unknown else []
    return applied, attention


def session_layover_notes(sess: dict, bundle: ConstraintBundle) -> list[str]:
    """The same notes for a plan that is re-solved or appended to, from the session's own list.

    The store list the run read is the session's reference package, so a store the DC does not
    serve is flagged the same way as when the run started.
    """
    if not layover_codes(bundle) and getattr(bundle, "layover_stores_source", None) != CLEARED_SOURCE:
        return []
    from ..dc_profiles import profile_for_bundle

    profile = profile_for_bundle(bundle)
    package = sess.get("dc_reference_package")
    if package is None:
        from .. import dc_sessions

        package = dc_sessions.default_package(profile)
    applied, attention = layover_notes(bundle, profile, {item.code for item in package.stores})
    return [*applied, *attention]
