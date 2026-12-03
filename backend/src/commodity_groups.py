"""A board commodity code no rule gives a group: SLC stops the run until a router names it.

Operating policy: "When a board has a commodity code the pilot does not know, what should it do?" "Stop the run
until a router names the group". Until then the pilot planned such a code as refrigerated 34-38F and said so in a
warning, which Denver still does (``DcProfile.unknown_commodity_policy``; Denver has not been asked).

A profile that stops lists those codes after Parse (``unresolved_commodities``) and refuses to plan the session (HTTP 422,
``UNRESOLVED_COMMODITY_CODES``) until a run names Fresh, Frozen or Grocery for each. What a router named stays on the
session, is applied to every line of that code and is repeated on each re-plan and append, so a code is named once.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence

from .dc_profiles import UNKNOWN_COMMODITY_STOP, DcProfile
from .models import Order
from .parser.customer_xlsx import commodity_key, is_commodity_recognized

# What each group a router may name plans as: the pairs the commodity vocabulary uses.
GROUPS: dict[str, tuple[str, str]] = {
    "fresh": ("REFRIGERATED", "COOLER_34_38F"),
    "frozen": ("FROZEN", "FREEZER_0F"),
    "grocery": ("DRY", "AMBIENT"),
}
LABELS = {"fresh": "Fresh (cooler 34-38F)", "frozen": "Frozen (0F)", "grocery": "Grocery (dry)"}
ERROR_CODE = "UNRESOLVED_COMMODITY_CODES"
# Where a session keeps what a router named, and where its input context says so on every plan.
SESSION_KEY = "commodity_groups"
CONTEXT_KEY = "commodity_groups_named"
# How the warnings about an unknown code begin, so the ones a router has answered can be dropped.
WARNING_PREFIXES = ("Unrecognized commodity code(s)", "Overflow without a commodity")
CITE = "Fleet operating policy"
USAGE = (
    "commodity_groups must be a JSON object that names each commodity code as fresh, frozen or grocery, "
    'for example {"ZZZ": "fresh"}'
)


class UnresolvedCommodityCodes(ValueError):
    """A run was asked to plan commodity codes that no rule and no router has given a group."""

    def __init__(self, items: Sequence[dict]):
        self.codes = [_listed(item) for item in items]
        super().__init__(
            f"Commodity code(s) with no group: {describe(items)}. The run does not start until a router names each as "
            "fresh, frozen or grocery (Plan setup asks after Parse; the API takes commodity_groups), "
            "as Acme SLC answered in fleet operating policy."
        )


def stops(profile: DcProfile) -> bool:
    """Whether a run of this DC stops for an unknown commodity code."""
    return profile.unknown_commodity_policy == UNKNOWN_COMMODITY_STOP


def describe(items: Iterable[dict]) -> str:
    """The codes with what each carries, as a plan's warning and a refusal read them."""
    return "; ".join(
        f"{item['code']} ({int(item['lines'])} line{'s' if item['lines'] != 1 else ''}, "
        f"{item['weight_lbs']:,.0f} lb / {item['cube']:,.0f} cube)"
        for item in items
    )


def _listed(item: dict) -> dict:
    return {
        "code": item["code"],
        "lines": int(item["lines"]),
        "weight_lbs": round(item["weight_lbs"], 1),
        "cube": round(item["cube"], 1),
    }


def unrecognized_codes(orders: Iterable[Order], known_codes: Iterable[str] = ()) -> list[dict]:
    """Each commodity code no rule gives a group, with the lines, weight and cube it carries, in code order.

    ``known_codes`` are a profile's own overrides, which have their group. Spellings that differ only in case, or in how
    overflow is separated, are one code, shown as first written.
    """
    known = {code.upper() for code in known_codes}
    found: dict[str, dict] = {}
    for order in orders:
        code = (getattr(order, "commodity_raw", None) or "").strip()
        if not code or code.upper() in known or is_commodity_recognized(code):
            continue
        entry = found.setdefault(commodity_key(code), {"code": code, "lines": 0, "weight_lbs": 0.0, "cube": 0.0})
        entry["lines"] += 1
        entry["weight_lbs"] += float(order.weight_lbs)
        entry["cube"] += float(order.cube)
    return [found[key] for key in sorted(found)]


def _open_codes(orders: Iterable[Order], profile: DcProfile, named: Iterable[str]) -> list[dict]:
    if not stops(profile):
        return []
    done = set(named)
    return [item for item in unrecognized_codes(orders, profile.commodity_overrides) if commodity_key(item["code"]) not in done]


def unresolved_commodities(orders: Iterable[Order], profile: DcProfile, named: Iterable[str] = ()) -> list[dict]:
    """The codes a run must have named before it is planned: none unless the profile stops, and none already named."""
    return [_listed(item) for item in _open_codes(orders, profile, named)]


def parse_commodity_groups(raw: str | None) -> dict[str, str]:
    """The groups a request names, as {code: group}; raises ValueError for anything but a JSON object of known groups."""
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ValueError(USAGE)
    named: dict[str, str] = {}
    for code, group in value.items():
        key = commodity_key(code)
        choice = group.strip().lower() if isinstance(group, str) else ""
        if not key or choice not in GROUPS:
            raise ValueError(f"commodity_groups: name {code!r} as fresh, frozen or grocery")
        if named.setdefault(key, choice) != choice:
            raise ValueError(f"commodity_groups names {key} as both {named[key]} and {choice}")
    return named


def reclassify(orders: Sequence[Order], named: Mapping[str, str], known_codes: Iterable[str] = ()) -> list[Order]:
    """The orders with each line of a code a router named planned in the group chosen; other lines are untouched."""
    known = {code.upper() for code in known_codes}
    planned: list[Order] = []
    for order in orders:
        code = (order.commodity_raw or "").strip()
        choice = None
        if code and code.upper() not in known and not is_commodity_recognized(code):
            choice = named.get(commodity_key(code))
        if choice is not None and (order.commodity_group, order.temperature_group) != GROUPS[choice]:
            commodity_group, temperature_group = GROUPS[choice]
            order = order.model_copy(update={"commodity_group": commodity_group, "temperature_group": temperature_group})
        planned.append(order)
    return planned


def resolve(
    orders: Sequence[Order], profile: DcProfile, stored: Mapping[str, str] | None = None,
    supplied: Mapping[str, str] | None = None,
) -> tuple[list[Order], dict[str, str]]:
    """The orders with every unknown code planned in its named group, and the choices to keep.

    A choice is what the session stored plus what this request names for a code the orders carry; a name for a code the
    orders do not carry, or that has a rule, is not kept. Raises ``UnresolvedCommodityCodes`` while a code is unnamed.
    A profile that does not stop leaves the orders alone.
    """
    if not stops(profile):
        return list(orders), dict(stored or {})
    present = {commodity_key(item["code"]) for item in unrecognized_codes(orders, profile.commodity_overrides)}
    keep = {**(stored or {}), **{code: group for code, group in (supplied or {}).items() if code in present}}
    unnamed = _open_codes(orders, profile, keep)
    if unnamed:
        raise UnresolvedCommodityCodes(unnamed)
    return reclassify(orders, keep, profile.commodity_overrides), keep


def name_session(sess: dict, profile: DcProfile, supplied: Mapping[str, str] | None = None) -> bool:
    """Plan the session's unknown codes in the groups named, or raise ``UnresolvedCommodityCodes``; whether it changed.

    The lines keep their new group and the choices stay on the session, so a re-plan or an append repeats them.
    """
    if not stops(profile):
        return False
    previous, stored = sess.get("orders") or [], sess.get(SESSION_KEY) or {}
    orders, groups = resolve(previous, profile, stored, supplied)
    if orders == previous and groups == stored:
        return False
    sess["orders"] = orders
    sess[SESSION_KEY] = groups
    record(sess)
    return True


def record(sess: dict, orders: Sequence[Order] | None = None) -> None:
    """Keep what the router named beside the session's other inputs, so every plan says it, and drop the warning it answers."""
    if orders is None:
        orders = sess.get("orders") or []
    groups = sess.get(SESSION_KEY) or {}
    named = []
    for item in unrecognized_codes(orders):
        group = groups.get(commodity_key(item["code"]))
        if group is not None:
            named.append({**_listed(item), "group": group, "label": LABELS[group]})
    if named:
        sess.setdefault("input_context", {})[CONTEXT_KEY] = named
        # The warnings that said the run waited for these codes are answered.
        sess["input_warnings"] = [text for text in sess.get("input_warnings") or [] if not text.startswith(WARNING_PREFIXES)]
    elif sess.get("input_context") is not None:
        sess["input_context"].pop(CONTEXT_KEY, None)


def named_note(context: Mapping | None) -> str | None:
    """The plan's note on the codes a router named, from the input context; None when none were."""
    named = (context or {}).get(CONTEXT_KEY) or []
    if not named:
        return None
    what = ", ".join(f"{item['code']} as {item['label']}" for item in named)
    return f"Commodity code(s) named by the router: {what} ({CITE})."
