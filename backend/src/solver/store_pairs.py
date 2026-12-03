"""Pairs of stores Acme routes apart, or always together, and
stores it routes alone.

Acme 2026-10-12, General feedback on the October 12 Fresh plan: "We do not
send store 103 with stores 126 or 182. The stores are too far apart." and "Store
199 needs to ride with store 3360 on fresh always." Both are stated as rules, not
preferences, so the pilot holds them as firm: two stores kept apart never share a
route, and a pair that rides together shares one whenever both have freight on
the board and the two fit one trailer (for a rule scoped to a commodity, whenever
both have lines of that commodity). Acme 2026-10-13, on the October 13
plan: "We do not usually send any other stores with store 130 because of the
difference in their delivery windows." A store that rides alone is kept apart
from every other store, so its route carries no other store.

The rules are packaged reference data. Uploading a board copies them onto the
session's constraints, so a session keeps the rules it was made with until its
board is uploaded again. Stores kept apart (and a store that rides alone, which
is kept apart from every other store) are a hard constraint in every solve.
The base solve leaves the pairs that ride together to a repair step that
regroups the routes a pair is split across (``vrp_solver._repair_store_pairs``);
every re-solve after that keeps them together, and the route validator reports a
plan or a manual move that still breaks a rule. The passes that run after the
last repair keep the rules too: the staffing replan of unstaffed doubles settles
a pair it splits, and the relay-only repair makes no move that breaks one
(``break_keys`` names what a plan breaks, so a pass can compare before and
after). A pair that no trailer legal at both stores can carry is left to the
validator and never searched for.
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Iterable, Sequence

from .butte_corridors import _asset_path

STORE_PAIRS_ASSET = "store_groups/slc-store-pairs-2026-10-14.json"
APART = "apart"
TOGETHER = "together"
ALONE = "alone"
KINDS = (APART, TOGETHER, ALONE)
RULE_SOURCE = "Fleet operating policy"


def parse_store_pair_rules(raw: dict) -> tuple[str, list[dict]]:
    """Validate the packaged rules and return ``(policy_version, rules)``.

    Rules come back as plain dicts so they can sit on the session's constraints
    and be saved with it.
    """
    rules: list[dict] = []
    seen: set[str] = set()
    for entry in raw.get("rules") or []:
        kind = str(entry.get("kind") or "").strip()
        if kind not in KINDS:
            raise ValueError(f"store pair rule kind must be one of {KINDS}: {kind!r}")
        stores = [str(code).strip() for code in entry.get("stores") or [] if str(code).strip()]
        others = [str(code).strip() for code in entry.get("not_with") or [] if str(code).strip()]
        if kind == APART:
            if not stores or not others or set(stores) & set(others):
                raise ValueError("an apart rule needs stores and different stores they are not with")
        elif kind == ALONE:
            if not stores or others:
                raise ValueError("an alone rule needs stores and no not_with list")
        elif len(set(stores)) < 2 or others:
            raise ValueError("a together rule needs two or more stores and no not_with list")
        rule_id = str(entry.get("id") or "").strip() or f"{kind}-{'-'.join(stores)}"
        if rule_id in seen:
            raise ValueError(f"store pair rule {rule_id} is listed twice")
        seen.add(rule_id)
        if kind == TOGETHER:
            names = " and ".join(stores)
        elif kind == ALONE:
            names = ", ".join(stores)
        else:
            names = " and ".join([", ".join(stores), ", ".join(others)])
        rule = {
            "id": rule_id,
            "kind": kind,
            "stores": list(dict.fromkeys(stores)),
            "label": str(entry.get("label") or f"Stores {names}"),
            "source": str(entry.get("source") or raw.get("source") or ""),
            "cite": str(entry.get("cite") or RULE_SOURCE),
        }
        if kind == APART:
            rule["not_with"] = list(dict.fromkeys(others))
        commodity = str(entry.get("commodity") or "").strip().lower()
        if commodity:
            rule["commodity"] = commodity
        rules.append(rule)
    if not rules:
        raise ValueError("store pair policy lists no rules")
    return str(raw.get("policy_version") or "unversioned"), rules


@lru_cache(maxsize=1)
def store_pair_policy() -> tuple[str, tuple[dict, ...]] | None:
    path = _asset_path(STORE_PAIRS_ASSET)
    if path is None:
        return None
    version, rules = parse_store_pair_rules(json.loads(path.read_text(encoding="utf-8")))
    return version, tuple(rules)


def apply_store_pairs(bundle) -> int:
    """Record the packaged rules on the session's constraints. Idempotent.
    Returns how many rules the session holds."""
    policy = store_pair_policy()
    if policy is None:
        return 0
    version, rules = policy
    bundle.store_pair_rules = [dict(rule) for rule in rules]
    bundle.store_pairs_version = version
    return len(rules)


def rules_of(bundle) -> list[dict]:
    """The session's rules; empty for a session made before they existed."""
    return list(getattr(bundle, "store_pair_rules", None) or [])


def apply_profile_store_pairs(bundle, profile) -> int:
    """Record the rules a DC profile holds on the session's constraints (Denver).

    Returns how many rules the session holds; a profile with none leaves the bundle as it is.
    """
    raw = getattr(profile, "store_pair_rules", ())
    if not raw:
        return 0
    version, rules = parse_store_pair_rules({
        "policy_version": profile.store_pairs_version,
        "rules": [dict(rule) for rule in raw],
    })
    bundle.store_pair_rules = rules
    bundle.store_pairs_version = version
    return len(rules)


def _rule_id(rule: dict) -> str:
    return str(rule.get("id") or rule.get("label") or "store pair rule")


def paired_codes(rules: Iterable[dict]) -> frozenset[str]:
    """Every store a rule names."""
    return frozenset(
        str(code)
        for rule in rules
        for code in (*rule.get("stores", ()), *rule.get("not_with", ()))
    )


def _field(line: Any, name: str):
    return line.get(name) if isinstance(line, dict) else getattr(line, name, None)


def covers(rule: dict, lines: Iterable[Any]) -> bool:
    """Whether freight with these order lines is subject to the rule.

    A rule with no commodity covers everything. One scoped to a commodity covers
    freight with at least one line of it; a line with no board commodity (a plan
    saved before the field existed) is taken to match.
    """
    commodity = rule.get("commodity")
    if not commodity:
        return True
    lines = list(lines)
    if not lines:
        return True
    return any(
        (_field(line, "board_commodity") or commodity) == commodity for line in lines
    )


def _cite(rule: dict) -> str:
    return str(rule.get("cite") or RULE_SOURCE)


def _alone_clashes(rule: dict, lines: dict[str, list[Any]]) -> list[tuple[str, list[str]]]:
    """The stores of a rule that rides alone which a route carries with other
    stores, as ``(store, the other stores)``."""
    clashes = []
    for code in rule["stores"]:
        if code in lines and covers(rule, lines[code]):
            others = sorted(
                other for other, other_lines in lines.items()
                if other != code and covers(rule, other_lines)
            )
            if others:
                clashes.append((code, others))
    return clashes


def node_rules(
    node_codes: Sequence[str], node_lines: Sequence[Sequence[Any]], rules: Iterable[dict],
) -> tuple[list[tuple[int, int, str]], list[tuple[list[int], str, str]]]:
    """What a solve must do for the rules: node pairs to put on different
    vehicles, and the nodes of each rule that rides together as
    ``(nodes, label, rule id)``.

    ``node_codes[i]`` is the store of node ``i`` (node 0 is the depot) and
    ``node_lines[i]`` its order lines. A store split across several nodes
    constrains every one of them. A rule needs both sides present, so a board
    without one of the stores adds nothing. A store that rides alone is kept
    apart from every node of every other store.
    """
    apart: list[tuple[int, int, str]] = []
    together: list[tuple[list[int], str, str]] = []
    by_code: dict[str, list[int]] = {}
    for node, code in enumerate(node_codes):
        if node:
            by_code.setdefault(str(code), []).append(node)
    for rule in rules:
        label = str(rule.get("label") or rule.get("id") or "store pair rule")
        covered = {
            code: [node for node in by_code.get(code, []) if covers(rule, node_lines[node])]
            for code in (*rule.get("stores", ()), *rule.get("not_with", ()))
        }
        if rule["kind"] == APART:
            for code in rule["stores"]:
                for other in rule["not_with"]:
                    apart.extend(
                        (a, b, label) for a in covered.get(code, []) for b in covered.get(other, [])
                    )
        elif rule["kind"] == ALONE:
            lone = {node for code in rule["stores"] for node in covered.get(code, [])}
            for first in sorted(lone):
                for second, code in enumerate(node_codes):
                    if not second or str(code) == str(node_codes[first]):
                        continue
                    if second in lone and second < first:
                        continue
                    if covers(rule, node_lines[second]):
                        apart.append((first, second, label))
        else:
            nodes = sorted(node for code in rule["stores"] for node in covered.get(code, []))
            if len(nodes) > 1:
                together.append((nodes, label, _rule_id(rule)))
    return apart, together


def node_constraints(
    node_codes: Sequence[str], node_lines: Sequence[Sequence[Any]], rules: Iterable[dict],
) -> tuple[list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """Node pairs a solve must put on different vehicles and on the same vehicle.

    The nodes of a rule that rides together are chained in order, so keeping
    each neighbouring pair together keeps them all together.
    """
    apart, groups = node_rules(node_codes, node_lines, rules)
    together = [
        (first, second, label)
        for nodes, label, _rule_id in groups
        for first, second in zip(nodes, nodes[1:])
    ]
    return apart, together


def separates_together(rules: Iterable[dict], groups: Iterable[Iterable[str]]) -> bool:
    """Whether splitting the stops into ``groups`` would put a pair that rides
    together on different routes."""
    groups = [set(map(str, group)) for group in groups]
    for rule in rules:
        if rule["kind"] != TOGETHER:
            continue
        homes = {
            index for index, group in enumerate(groups)
            if group & set(rule["stores"])
        }
        if len(homes) > 1:
            return True
    return False


def _route_lines(route) -> dict[str, list[Any]]:
    lines: dict[str, list[Any]] = {}
    for stop in route.stops:
        lines.setdefault(str(stop.location_code), []).extend(getattr(stop, "orders", None) or [])
    return lines


def _together_state(rule: dict, homes: dict[str, list]) -> tuple[list[str], dict[int, Any], list[Any]]:
    """For a rule that rides together: the stores with freight, the routes that
    carry any of them, and the routes that carry some but not all.

    Stores ride together when no route carries one without the other. A store
    whose freight is on two routes (a Cooler route and a Freezer route) is with
    its partner when the partner is on both.
    """
    present = [code for code in rule["stores"] if code in homes]
    used = {id(route): route for code in present for route in homes[code]}
    if len(present) < 2:
        return present, used, []
    incomplete = [
        route for route in used.values()
        if any(not any(placed is route for placed in homes[code]) for code in present)
    ]
    return present, used, incomplete


def broken_groups(routes: Sequence[Any], rules: Iterable[dict]) -> list[list[Any]]:
    """Groups of routes a rule is broken across, each in the order of ``routes``.

    A pair that rides together contributes every route that carries one of its
    stores when some route carries one without the other; stores kept apart
    contribute the route that carries both. Groups that share a route are
    joined, so re-solving each group on its own settles every rule it names.
    """
    carried = [(route, _route_lines(route)) for route in routes]
    found: list[list[Any]] = []
    for rule in rules:
        listed = (*rule["stores"], *rule.get("not_with", ()))
        homes: dict[str, list] = {}
        for route, lines in carried:
            for code in listed:
                if code in lines and covers(rule, lines[code]):
                    homes.setdefault(code, []).append(route)
        if rule["kind"] == APART:
            for code in rule["stores"]:
                for other in rule["not_with"]:
                    sharing = {id(route) for route in homes.get(other, ())}
                    found.extend([route] for route in homes.get(code, ()) if id(route) in sharing)
        elif rule["kind"] == ALONE:
            found.extend([route] for route, lines in carried if _alone_clashes(rule, lines))
        else:
            _present, used, incomplete = _together_state(rule, homes)
            if incomplete:
                found.append(list(used.values()))
    groups: list[dict[int, Any]] = []
    for group in found:
        members = {id(route): route for route in group}
        overlapping = [existing for existing in groups if existing.keys() & members.keys()]
        for existing in overlapping:
            members.update(existing)
            groups.remove(existing)
        groups.append(members)
    position = {id(route): index for index, route in enumerate(routes)}
    return [sorted(group.values(), key=lambda route: position[id(route)]) for group in groups]


def break_keys(routes: Sequence[Any], rules: Iterable[dict]) -> set[tuple[str, ...]]:
    """Which rules the routes break, named without reference to the routes.

    ``(rule id, store, other store)`` for each pair kept apart that shares a
    route, and ``(rule id,)`` for a rule that rides together but is split. A
    pass that moves stops between routes can compare the keys before and after
    to see whether it breaks a rule that was kept. A rule is judged only when
    stores from each side are on the routes given, as ``broken_groups`` does.
    """
    carried = [(route, _route_lines(route)) for route in routes]
    keys: set[tuple[str, ...]] = set()
    for rule in rules:
        rule_id = _rule_id(rule)
        listed = (*rule["stores"], *rule.get("not_with", ()))
        homes: dict[str, list] = {}
        for route, lines in carried:
            for code in listed:
                if code in lines and covers(rule, lines[code]):
                    homes.setdefault(code, []).append(route)
        if rule["kind"] == APART:
            for code in rule["stores"]:
                for other in rule["not_with"]:
                    sharing = {id(route) for route in homes.get(other, ())}
                    if any(id(route) in sharing for route in homes.get(code, ())):
                        keys.add((rule_id, code, other))
        elif rule["kind"] == ALONE:
            for _route, lines in carried:
                for code, others in _alone_clashes(rule, lines):
                    keys.update((rule_id, code, other) for other in others)
        elif _together_state(rule, homes)[2]:
            keys.add((rule_id,))
    return keys


def _stores_text(codes: Sequence[str]) -> str:
    codes = list(codes)
    if len(codes) == 1:
        return f"store {codes[0]}"
    return f"stores {', '.join(codes[:-1])} and {codes[-1]}"


def route_findings(routes: Sequence[Any], rules: Iterable[dict], finding_factory) -> list:
    """Findings for the store pair rules over ``routes``.

    A WARNING when stores kept apart share a route, when a store that rides
    alone shares one, or when stores that ride together are on different
    routes; an INFO on each route holding a rule's stores where the rule is met,
    so a reviewer can see it was applied. ``finding_factory(severity, code,
    route_id, message)`` builds a finding. A rule is judged only when stores
    from each side are on the routes given, so a subset of a plan raises
    nothing for a store that is elsewhere.
    """
    findings: list = []
    carried = [(route, _route_lines(route)) for route in routes]
    for rule in rules:
        listed = (*rule["stores"], *rule.get("not_with", ()))
        homes: dict[str, list] = {}
        for route, lines in carried:
            for code in listed:
                if code in lines and covers(rule, lines[code]):
                    homes.setdefault(code, []).append(route)
        if rule["kind"] == APART:
            first = [code for code in rule["stores"] if code in homes]
            second = [code for code in rule["not_with"] if code in homes]
            if not first or not second:
                continue
            clashes: dict[str, list[tuple[str, str]]] = {}
            for code in first:
                for other in second:
                    sharing = {id(route) for route in homes[other]}
                    for route in homes[code]:
                        if id(route) in sharing:
                            clashes.setdefault(route.route_id, []).append((code, other))
            for route_id, pairs in sorted(clashes.items()):
                named = "; ".join(f"{code} with {other}" for code, other in pairs)
                findings.append(finding_factory(
                    "WARNING", "STORE_PAIR_APART", route_id,
                    f"{route_id} carries {named}, which Acme does not route together "
                    f"({_cite(rule)}: {rule['label']}). Move one of them to another route "
                    "or re-optimize.",
                ))
            if clashes:
                continue
            for route in sorted({id(r): r for placed in homes.values() for r in placed}.values(),
                                key=lambda item: item.route_id):
                here = [code for code in listed if any(r is route for r in homes.get(code, ()))]
                there = [code for code in listed if code in homes and code not in here]
                findings.append(finding_factory(
                    "INFO", "STORE_PAIR_RULE_APPLIED", route.route_id,
                    f"{route.route_id} carries {_stores_text(here)}, which Acme keeps "
                    f"apart from {_stores_text(there)} ({_cite(rule)}: {rule['label']}); "
                    "the plan puts them on other routes.",
                ))
        elif rule["kind"] == ALONE:
            crowded: dict[str, list[tuple[str, list[str]]]] = {}
            alone_on: list[tuple[Any, str]] = []
            for route, lines in carried:
                found = _alone_clashes(rule, lines)
                if found:
                    crowded[route.route_id] = found
                else:
                    alone_on.extend(
                        (route, code) for code in rule["stores"]
                        if code in lines and covers(rule, lines[code])
                    )
            for route_id, items in sorted(crowded.items()):
                named = "; ".join(f"store {code} with {_stores_text(others)}" for code, others in items)
                findings.append(finding_factory(
                    "WARNING", "STORE_PAIR_APART", route_id,
                    f"{route_id} carries {named}, but Acme does not usually route "
                    f"{'that store' if len(items) == 1 else 'those stores'} with any other store "
                    f"({_cite(rule)}: {rule['label']}). Move the other stores to another route "
                    "or re-optimize.",
                ))
            if not crowded:
                for route, code in sorted(alone_on, key=lambda item: item[0].route_id):
                    findings.append(finding_factory(
                        "INFO", "STORE_PAIR_RULE_APPLIED", route.route_id,
                        f"{route.route_id} carries store {code} alone, as Acme asks "
                        f"({_cite(rule)}: {rule['label']}).",
                    ))
        else:
            present, used, incomplete = _together_state(rule, homes)
            if len(present) < 2:
                continue
            if not incomplete:
                for route in sorted(used.values(), key=lambda item: item.route_id):
                    findings.append(finding_factory(
                        "INFO", "STORE_PAIR_RULE_APPLIED", route.route_id,
                        f"{route.route_id} carries {_stores_text(present)} together, as Acme "
                        f"asks ({_cite(rule)}: {rule['label']}).",
                    ))
                continue
            where = "; ".join(
                f"{code} on {', '.join(sorted(route.route_id for route in homes[code]))}"
                for code in sorted(present)
            )
            anchor = min(used.values(), key=lambda route: route.route_id)
            findings.append(finding_factory(
                "WARNING", "STORE_PAIR_TOGETHER", anchor.route_id,
                f"Acme routes {_stores_text(sorted(present))} together "
                f"({_cite(rule)}: {rule['label']}), but the plan has {where}. "
                "Put them on one route or re-optimize.",
            ))
    return findings
