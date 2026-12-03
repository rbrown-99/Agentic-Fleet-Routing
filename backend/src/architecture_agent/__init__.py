"""Grounded Q&A agent for the Architecture page (no tools)."""
from .grounding import GroundingPack, GroundingUnavailable, build_grounding

__all__ = ["GroundingPack", "GroundingUnavailable", "build_grounding"]
