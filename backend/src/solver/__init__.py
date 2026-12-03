"""Solver components: cost matrix, VRP, validator, constraint encoder."""
from .cost_matrix import CostMatrixError, build_cost_matrix
from .vrp_solver import solve_vrp, compute_naive_baseline
from .route_validator import validate_routes
from .constraint_encoder import encode_constraints
from .relay_solver import build_relay_plans, apply_hos_relays

__all__ = [
    "build_cost_matrix", "CostMatrixError", "solve_vrp", "compute_naive_baseline",
    "validate_routes", "encode_constraints", "build_relay_plans", "apply_hos_relays",
]
