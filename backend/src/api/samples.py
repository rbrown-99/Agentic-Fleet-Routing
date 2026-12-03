"""Serve the bundled sample data files so business users can download them.

Supports both the legacy flat layout (sample_orders.csv etc) and the per-scenario
folders (sample_data/<scenario>/{orders.csv,locations.xlsx,constraints.xlsx}).
"""
from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from ..config import settings
from ..parser.reference_exports import (
    REFERENCE_EXPORT_FILENAME,
    REFERENCE_EXPORT_PROVENANCE,
    build_operational_reference_xlsx,
)

router = APIRouter(prefix="/api/samples", tags=["samples"])
log = logging.getLogger(__name__)


# logical name → (legacy flat filename, scenario-folder filename, mime, friendly download name)
_SAMPLES: dict[str, tuple[str, str, str, str]] = {
    "orders": (
        "sample_orders.csv", "orders.csv",
        "text/csv",
        "sample_orders.csv",
    ),
    "locations": (
        "sample_locations.xlsx", "locations.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "sample_locations.xlsx",
    ),
    "constraints": (
        "sample_constraints.xlsx", "constraints.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "sample_constraints.xlsx",
    ),
    # Customer-supplied two-file format. Only present for scenarios that ship
    # those workbooks (currently slc_2026_03_02).
    "order_board": (
        "", "order_board.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "Routable_Order_Board.xlsx",
    ),
    "reference": (
        "", "reference.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        REFERENCE_EXPORT_FILENAME,
    ),
}

# Public scenario catalog. Mirrors scripts/generate_sample_data.py SCENARIOS.
SCENARIOS = {
    "standard_week": {
        "label": "Standard Week",
        "blurb": "Balanced ordinary Monday dispatch — most routes on time, low exception count.",
        "highlights": ["Default baseline", "Few exceptions", "Healthy savings vs naive"],
        "format": "legacy_3file",
        "files": ["orders", "locations", "constraints"],
    },
    "heavy_volume": {
        "label": "Heavy Volume",
        "blurb": "Roughly 2× per-order weight + cube. Triggers cube/weight near-cap warnings and forces splits.",
        "highlights": ["CUBE_NEAR_CAPACITY", "WEIGHT_NEAR_CAPACITY", "Splits on hot stores"],
        "format": "legacy_3file",
        "files": ["orders", "locations", "constraints"],
    },
    "tight_windows": {
        "label": "Tight Windows",
        "blurb": "Every store's delivery window compressed to 4 hours. Triggers WINDOW_AT_RISK and DELIVERY_LATE.",
        "highlights": ["WINDOW_AT_RISK", "DELIVERY_LATE", "Sequencing pressure"],
        "format": "legacy_3file",
        "files": ["orders", "locations", "constraints"],
    },
    "long_haul_mix": {
        "label": "Long-haul Mix",
        "blurb": "Demand skewed to MT/WY long-haul stores + tighter 10-hour HOS cap. Triggers LAYOVER and LCB_OFF_INTERSTATE.",
        "highlights": ["LAYOVER_REQUIRED", "LCB_OFF_INTERSTATE", "Long inter-stop hops"],
        "format": "legacy_3file",
        "files": ["orders", "locations", "constraints"],
    },
    "slc_2026_03_02": {
        "label": "SLC Fresh — Mar 2, 2026 (Customer)",
        "blurb": "Real Acme Salt Lake City fresh dispatch: 417 order lines across MT/ID/UT/WY/NV/CO/OR with the customer trailer/cube/state restriction tables and $4/mi · $30/stop · $150/route cost model.",
        "highlights": [
            "417 order lines · 6+ states",
            "Cube-by-stop degradation chart",
            "MT 40+40 within-2-mi-of-interstate rule",
            "Real lat/lng + curfew windows",
        ],
        "format": "customer_xlsx",
        "files": ["order_board", "reference"],
    },
}


def _resolve_dir() -> Path:
    cand = Path(settings.sample_data_dir)
    if not cand.is_absolute():
        # resolve relative to repo root (backend/.. = repo root)
        cand = (Path(__file__).resolve().parents[2] / settings.sample_data_dir).resolve()
    if cand.exists():
        return cand
    # container fallback baked in by the Dockerfile
    fallback = Path("/sample_data")
    if fallback.exists():
        return fallback
    raise HTTPException(status_code=500, detail=f"sample_data directory not found at {cand} or /sample_data")


SYNTHETIC_BOARDS = [
    {
        "id": "slc-fresh-dispatch",
        "dc_profile": "slc",
        "label": "Mountain West Fresh",
        "detail": "25 stores · 5 states · 172 lines",
        "files": ["slc-fresh-dispatch.xlsx"],
    },
    {
        "id": "slc-regional-network",
        "dc_profile": "slc",
        "label": "Full Regional Network",
        "detail": "52 stores · 7 states · Relays & LCV doubles",
        "files": ["slc-regional-network.xlsx"],
    },
    {
        "id": "slc-holiday-surge",
        "dc_profile": "slc",
        "label": "Holiday Peak Surge",
        "detail": "38 stores · Heavy volume & splits",
        "files": ["slc-holiday-surge.xlsx"],
    },
    {
        "id": "denver-fresh-express",
        "dc_profile": "denver",
        "label": "Night Fresh + 08:00 Express",
        "detail": "34 stores + 4 Express morning stops",
        "files": ["denver-fresh-express_12.2.26.xlsx"],
    },
    {
        "id": "denver-grocery-frozen",
        "dc_profile": "denver",
        "label": "Grocery + Frozen Wave",
        "detail": "2 boards · Nose-load cold chain",
        "files": ["denver-grocery_12.2.26.xlsx", "denver-frozen_12.2.26.xlsx"],
    },
]
_KNOWN_BOARD_FILES = {fname for b in SYNTHETIC_BOARDS for fname in b["files"]}


@router.get("/")
def list_samples():
    """Return scenario catalog + synthetic order boards + legacy flat sample list."""
    return {
        "scenarios": [
            {"key": k, **v} for k, v in SCENARIOS.items()
        ],
        "synthetic_boards": SYNTHETIC_BOARDS,
        "samples": [
            {
                "name": key,
                "filename": meta[3],
                "mime": meta[2],
                "url": f"/api/samples/{key}",
            }
            for key, meta in _SAMPLES.items()
        ],
    }


@router.get("/boards")
def list_synthetic_boards():
    """List ready-to-run synthetic Excel Routable Order Boards by DC profile."""
    return {"boards": SYNTHETIC_BOARDS}


@router.get("/boards/{filename}")
def download_synthetic_board(filename: str):
    """Download one synthetic Routable Order Board (.xlsx)."""
    if filename not in _KNOWN_BOARD_FILES:
        raise HTTPException(status_code=404, detail=f"Unknown synthetic board {filename!r}")
    full = _resolve_dir() / "synthetic_boards" / filename
    if not full.is_file():
        raise HTTPException(status_code=404, detail=f"Synthetic board missing on server: {filename}")
    return FileResponse(
        path=str(full),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
    )


@router.get("/{name}")
def download_sample(name: str, scenario: str | None = None):
    if name not in _SAMPLES:
        raise HTTPException(status_code=404, detail=f"Unknown sample '{name}'. Try one of: {list(_SAMPLES)}")
    if name == "reference" and not scenario:
        raise HTTPException(status_code=400, detail="Customer reference downloads require a scenario.")
    legacy_rel, scenario_rel, mime, dl_name = _SAMPLES[name]
    base = _resolve_dir()
    if scenario:
        if scenario not in SCENARIOS:
            raise HTTPException(status_code=404, detail=f"Unknown scenario {scenario!r}. Try one of: {list(SCENARIOS)}")
        full = base / scenario / scenario_rel
        dl_name = f"{scenario}_{dl_name}"
    else:
        full = base / legacy_rel
    if not full.exists():
        raise HTTPException(status_code=404, detail=f"Sample file missing on server: {full}")
    if name == "reference":
        try:
            source = full.read_bytes()
            corrected = build_operational_reference_xlsx(source)
        except (OSError, ValueError) as exc:
            log.exception("Cannot build operational customer reference for scenario %s", scenario)
            raise HTTPException(
                status_code=500,
                detail=f"Customer reference operational export failed: {exc}",
            ) from exc
        return StreamingResponse(
            io.BytesIO(corrected),
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{dl_name}"',
                "Cache-Control": "no-store",
                "X-Reference-Provenance": REFERENCE_EXPORT_PROVENANCE,
                "X-Reference-Source": f"{scenario}/{scenario_rel}",
                "X-Reference-Source-SHA256": hashlib.sha256(source).hexdigest(),
            },
        )
    return FileResponse(path=str(full), media_type=mime, filename=dl_name)
