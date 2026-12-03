"""Ways to start the base search, so best-of-K can try several and keep the best plan.

The base solve stops on a fixed number of improving solutions, so one start gives
one plan, and a small change in travel times moves the plan by a route or two
(the same board planned 31 to 34 routes in five runs with up to 0.5% noise on the
travel times). A variant changes only how the search begins and how it escapes a
local optimum: the first-solution strategy, the guided-local-search weight, and
a small seeded noise on the arc costs the search minimises. Time, distance,
capacity and window constraints, the passes that follow the base solve, and
every figure on the finished plan use the real matrix, so each plan a variant
returns is as valid as the standard one.
"""
from __future__ import annotations

import random
import zlib
from dataclasses import dataclass

from ortools.constraint_solver import routing_enums_pb2


@dataclass(frozen=True)
class SearchVariant:
    name: str = "standard"
    first_solution: str = "PARALLEL_CHEAPEST_INSERTION"
    metaheuristic: str = "GUIDED_LOCAL_SEARCH"
    gls_lambda: float | None = None
    cost_noise_pct: float = 0.0
    seed: int = 0

    def apply(self, params) -> None:
        """Set this variant's strategy on OR-Tools search parameters."""
        params.first_solution_strategy = getattr(
            routing_enums_pb2.FirstSolutionStrategy, self.first_solution,
        )
        params.local_search_metaheuristic = getattr(
            routing_enums_pb2.LocalSearchMetaheuristic, self.metaheuristic,
        )
        if self.gls_lambda is not None:
            params.guided_local_search_lambda_coefficient = self.gls_lambda

    def cost_factors(self, temp_group: str, n_nodes: int) -> list[list[float]] | None:
        """One multiplicative factor per arc, or None when this variant adds no noise."""
        if self.cost_noise_pct <= 0:
            return None
        rng = random.Random(self.seed * 1_000_003 + zlib.crc32(temp_group.encode("utf-8")))
        spread = self.cost_noise_pct / 100.0
        return [[1.0 + rng.uniform(-spread, spread) for _ in range(n_nodes)] for _ in range(n_nodes)]


STANDARD = SearchVariant()

# The most extra starts a Thorough search ever asks for: one per spare core of a 16-CPU machine.
MAX_EXTRA_STARTS = 15


def extra_starts(count: int) -> tuple[SearchVariant, ...]:
    """The extra starts of a Thorough search: variations 1 to ``count``.

    The standard start runs as it always has; each variation changes only the noise (1% of the arc cost, its own
    fixed seed), so a Thorough plan is never worse than the Standard one on the measure that picks it. The first
    three are the starts production has always run, so asking for more only adds starts, and the plan kept for a
    larger ``count`` can never be worse than the one a smaller count would have kept.
    """
    return tuple(
        SearchVariant(name=f"variation {seed}", cost_noise_pct=1.0, seed=seed)
        for seed in range(1, min(max(count, 0), MAX_EXTRA_STARTS) + 1)
    )


# The extra starts a four-start search runs (the first three of ``extra_starts``).
THOROUGH_EXTRA_STARTS: tuple[SearchVariant, ...] = extra_starts(3)
