"""Inputs for the Demo tab's guided demo.

GET /api/demo/board     the demo Routable Order Board: 25 SLC stores copied from the
                        March 2, 2026 Fresh board (scripts/build_demo_board.py)
GET /api/demo/recorded  a plan recorded from that board (scripts/record_demo_snapshot.py),
                        used when a live demo run cannot finish or the presenter
                        chooses recorded results

Behind the site-access gate like the rest of /api. Request logs show a demo run
as GET /api/demo/board followed by the usual parse and optimize calls.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .samples import _resolve_dir

router = APIRouter(prefix="/api/demo", tags=["demo"])

BOARD = "slc-demo-board.xlsx"
RECORDED = "slc-demo-board.recorded.json"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _demo_file(name: str):
    path = _resolve_dir() / "demo" / name
    if not path.is_file():
        raise HTTPException(404, "The demo files are not available on this server.")
    return path


@router.get("/board")
def demo_board() -> FileResponse:
    return FileResponse(_demo_file(BOARD), media_type=XLSX, filename=BOARD)


@router.get("/recorded")
def demo_recorded() -> FileResponse:
    return FileResponse(_demo_file(RECORDED), media_type="application/json")
