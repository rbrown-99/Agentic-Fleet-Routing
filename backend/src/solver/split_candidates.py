"""Which store a load-cutting split moves, and in what pieces.

Acme's routers split a store's freight between loads to cut a load. There
is no limit on how many splits a day, and relay and DSD loads may be split too.
Whole commodity orders move first; when that is not enough they split by cube
and prefer full pallets (70 cube), and a split piece is always more than 70
cube. A split adds a delivery, so it is made only when it cuts a load, and the
store to split is the closest one to the DC: Acme's own example is 2,479
total miles splitting the closest store against 2,690 doubling up on the
farthest.

This module chooses what to try and in what order. ``vrp_solver`` re-solves each
proposal and keeps it only when it cuts a load and every check still passes.
"""
from __future__ import annotations

from itertools import combinations
from typing import Callable, Iterable, Iterator, NamedTuple, Sequence

from ..models import RouteStop

# A pallet is 70 cube. Whole order lines are searched exactly up to this many.
PALLET_CUBE = 70.0
EXACT_SUBSET_MAX_LINES = 12
_EPS = 1e-6


class Attempt(NamedTuple):
    """One re-solve to try: the group's freight, with one store in pieces for a split."""

    kind: str  # "repack" (freight as it is) or "split"
    code: str | None  # the store split; None for a repack
    shape: str  # "whole", "halves" or "sized"
    demands: list[dict]


def closest_candidates(
    stops: Iterable[RouteStop],
    *,
    miles_from_dc: Callable[[str], float],
    cube_floor: float,
    skip: Callable[[str], bool],
    limit: int,
    largest_first: bool = False,
) -> list[RouteStop]:
    """The stores worth splitting, closest to the DC first.

    A store counts when its freight is more than ``cube_floor`` (smaller stores
    already pack whole) and ``skip`` does not rule it out (pair rules, stores
    already on two routes). The closest goes first and the farthest last, so
    the farthest is tried only when fewer than ``limit`` stores qualify; a
    bigger store breaks a tie. ``largest_first`` restores the order before
    2026-10-14: the ``limit`` biggest stores, tried in store-code order.
    """
    eligible = [
        stop for stop in stops
        if stop.cube_delivered > cube_floor and not skip(stop.location_code)
    ]
    if largest_first:
        eligible.sort(key=lambda stop: (-float(stop.cube_delivered), stop.location_code))
        return sorted(eligible[:limit], key=lambda stop: stop.location_code)
    eligible.sort(key=lambda stop: (
        round(miles_from_dc(stop.location_code), 1), -float(stop.cube_delivered), stop.location_code,
    ))
    return eligible[:limit]


def _best_whole_subset(lines: Sequence[dict], limit: float) -> tuple[int, ...]:
    """Indexes of the order lines that fill the most cube without passing ``limit``.

    Exact for a few lines, largest-first for many. A tie keeps the fewer lines.
    """
    cubes = [float(line["cube"]) for line in lines]
    if len(lines) > EXACT_SUBSET_MAX_LINES:
        picked: list[int] = []
        room = limit
        for index in range(len(lines)):  # the caller sorts lines largest first
            if cubes[index] <= room + _EPS:
                picked.append(index)
                room -= cubes[index]
        return tuple(picked)
    best_cube, best = 0.0, ()
    for size in range(1, len(lines) + 1):
        for combo in combinations(range(len(lines)), size):
            cube = sum(cubes[index] for index in combo)
            if cube <= limit + _EPS and cube > best_cube + _EPS:
                best_cube, best = cube, combo
    return best


def _piece(demand: dict, part: list[dict], index: int) -> dict:
    built = {
        **demand,
        "weight_lbs": sum(float(line["weight_lbs"]) for line in part),
        "cube": sum(float(line["cube"]) for line in part),
        "order_lines": part,
        "order_ids": list(dict.fromkeys(str(line["order_id"]) for line in part)),
        "split_index": index,
        "split_of": 2,
    }
    if "cases" in demand:
        built["cases"] = sum(int(line.get("cases") or 0) for line in part)
    return built


def sized_pieces(
    demand: dict, target_cube: float, *, min_cube: float = PALLET_CUBE, pallet_cube: float = PALLET_CUBE,
) -> tuple[dict, dict] | None:
    """Two pieces of a store's freight, the first about ``target_cube`` and no more.

    The first piece is whole commodity orders where they can fill the room. When
    whole orders leave a pallet or more empty, whole pallets of the largest
    order left top it up (cases do not matter, cube and weight do). Each piece
    is more than ``min_cube``.
    """
    lines = sorted(
        (dict(line) for line in demand.get("order_lines") or []),
        key=lambda line: (-float(line["cube"]), str(line["order_id"])),
    )
    total = float(demand["cube"])
    ceiling = min(target_cube, total - min_cube - _EPS)
    if not lines or ceiling <= min_cube:
        return None
    taken = _best_whole_subset(lines, ceiling)
    first = [lines[index] for index in taken]
    rest = [line for index, line in enumerate(lines) if index not in taken]
    gap = ceiling - sum(float(line["cube"]) for line in first)
    if rest and gap >= pallet_cube:
        big = rest[0]
        cube, cases = float(big["cube"]), int(big.get("cases") or 0)
        part = min(gap // pallet_cube * pallet_cube, (cube - _EPS) // pallet_cube * pallet_cube)
        if part >= pallet_cube and cases >= 2:
            share = part / cube
            moved = min(max(round(cases * share), 1), cases - 1)
            weight = float(big["weight_lbs"]) * share
            pallets = big.get("pallets")
            moved_pallets = None if pallets is None else float(pallets) * share
            first.append({**big, "cube": part, "weight_lbs": weight, "cases": moved, "pallets": moved_pallets})
            rest[0] = {
                **big, "cube": cube - part, "weight_lbs": float(big["weight_lbs"]) - weight,
                "cases": cases - moved,
                "pallets": None if pallets is None else float(pallets) - moved_pallets,
            }
    if not first or not rest:
        return None
    if min(sum(float(line["cube"]) for line in part) for part in (first, rest)) <= min_cube:
        return None
    return _piece(demand, first, 1), _piece(demand, rest, 2)


def attempt_demands(
    demands: list[dict],
    candidates: Sequence[RouteStop],
    *,
    halve: Callable[[dict], tuple[dict, dict] | None],
    room: Callable[[str], float],
    repack_first: bool = True,
    sized: bool = True,
    min_cube: float = PALLET_CUBE,
) -> Iterator[Attempt]:
    """The re-solves to try for one group, in the order to try them.

    The freight as it is comes first: packing the group whole cuts a load with
    no extra delivery, and Acme splits only to cut a load. Then each
    candidate store, closest first, in halves (the pass's own split, whole
    orders balanced) and, when the biggest room another load has left is under
    half the store, in pieces sized to that room (the receiving load takes what
    it can hold, the rest goes to a second load). ``room(code)`` is that room.
    """
    if repack_first:
        yield Attempt("repack", None, "whole", list(demands))
    for stop in candidates:
        code = stop.location_code
        target = next((demand for demand in demands if demand["location_code"] == code), None)
        if target is None:
            continue
        others = [demand for demand in demands if demand is not target]
        space = room(code)
        shapes = [("halves", halve(target))]
        if sized and 0.0 < space < float(target["cube"]) / 2:
            shapes.append(("sized", sized_pieces(target, space, min_cube=min_cube)))
        seen: set[tuple[float, ...]] = set()
        for shape, pieces in shapes:
            if pieces is None:
                continue
            sizes = tuple(sorted(round(float(piece["cube"]), 1) for piece in pieces))
            if sizes in seen:
                continue
            seen.add(sizes)
            yield Attempt("split", code, shape, [*others, *pieces])
