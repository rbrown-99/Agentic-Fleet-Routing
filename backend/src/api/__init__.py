"""API routers."""
from .parse import router as parse_router
from .optimize import router as optimize_router
from .validate import router as validate_router
from .reoptimize import router as reoptimize_router
from .compare import router as compare_router
from .explain import router as explain_router
from .samples import router as samples_router
from .delay_impact import router as delay_impact_router
from .sensitivity import router as sensitivity_router
from .sweep import router as sweep_router
from .mcp_chat import router as mcp_chat_router
from .baseline import router as baseline_router
from .exports import router as exports_router
from .mark_paired import router as mark_paired_router
from .acknowledge import router as acknowledge_router
from .approve_oversize import router as approve_oversize_router
from .append_orders import router as append_orders_router
from .move_stops import router as move_stops_router
from .plan_editor import router as plan_edits_router
from .staffing import router as staffing_router
from .orders import router as orders_router
from .relay import router as relay_router
from .dc_profiles import router as dc_profiles_router
from .open_questions import router as open_questions_router
from .architecture_agent import router as architecture_agent_router
from .demo import router as demo_router
from .plan_events import router as plan_events_router
from .legacy_compare import router as legacy_compare_router
from .activity import router as activity_router

__all__ = [
    "parse_router",
    "optimize_router",
    "validate_router",
    "reoptimize_router",
    "compare_router",
    "explain_router",
    "samples_router",
    "delay_impact_router",
    "sensitivity_router",
    "sweep_router",
    "mcp_chat_router",
    "baseline_router",
    "exports_router",
    "mark_paired_router",
    "acknowledge_router",
    "approve_oversize_router",
    "append_orders_router",
    "move_stops_router",
    "plan_edits_router",
    "staffing_router",
    "orders_router",
    "relay_router",
    "dc_profiles_router",
    "open_questions_router",
    "architecture_agent_router",
    "demo_router",
    "plan_events_router",
    "legacy_compare_router",
    "activity_router",
]
