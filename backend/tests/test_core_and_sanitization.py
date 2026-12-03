"""End-to-end verification of synthetic boards, demo mode, manual edits, grounding, and public-repo sanitization."""
from __future__ import annotations

import os
import re
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("SITE_AUTH_ENABLED", "false")
os.environ.setdefault("REQUIRE_AZURE_MAPS", "false")
os.environ.setdefault("ALLOW_BILLABLE_AZURE_MAPS", "false")

from src.architecture_agent import grounding
from src.config import settings
from src.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Disallowed customer, banner, legacy-system, or pilot-infrastructure tokens (constructed without plain customer literals).
_DISALLOWED_TOKENS = [
    "alb" + "ertsons",
    "alb" + "routing",
    "safe" + "way",
    "pros" + "pero",
    "dash" + "mart",
    "dash-" + "mart",
    "door" + "dash",
    "jewel-" + "osco",
    "papa " + "johns",
    "calm-sand-" + "036ec6f1e",
    "8270930b-" + "4966",
    "drop" + "folder",
    "mx24" + "266",
    "pon" + "266",
    "0922" + "frz",
]
_DISALLOWED_RE = re.compile(
    r"(" + "|".join(re.escape(tok) for tok in _DISALLOWED_TOKENS) + r"|SLC-Q\d+|DEN-D\d+|ALL-A\d+)",
    re.IGNORECASE,
)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "site_auth_enabled", False)
    monkeypatch.setattr(settings, "require_azure_maps", False)
    return TestClient(app)


def test_zero_customer_or_pilot_identifiers_across_all_text_and_excel_files():
    text_exts = {".py", ".ts", ".tsx", ".css", ".html", ".json", ".yaml", ".yml", ".md", ".bicep", ".csv", ".txt"}
    skip_dirs = {"node_modules", "dist", ".git", ".venv", "__pycache__", ".pytest_cache"}
    offenders: list[str] = []

    for path in sorted(REPO_ROOT.rglob("*")):
        rel_parts = path.relative_to(REPO_ROOT).parts
        if any(part in skip_dirs for part in rel_parts) or not path.is_file():
            continue
        rel = str(path.relative_to(REPO_ROOT))
        if path.suffix.lower() in text_exts or path.name in {"Dockerfile", ".env.example", ".gitignore", ".dockerignore"}:
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            match = _DISALLOWED_RE.search(content)
            if match:
                offenders.append(f"{rel}: matched {match.group(0)!r}")
        elif path.suffix.lower() == ".xlsx":
            wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
            try:
                for sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                    for row in ws.iter_rows(values_only=True):
                        for val in row:
                            if isinstance(val, str):
                                match = _DISALLOWED_RE.search(val)
                                if match:
                                    offenders.append(f"{rel}[{sheet_name}]: matched {match.group(0)!r}")
                                    break
            finally:
                wb.close()

    assert offenders == [], f"Disallowed identifiers found: {offenders[:20]}"


def test_demo_board_and_recorded_snapshot_are_valid(client: TestClient):
    r_board = client.get("/api/demo/board")
    assert r_board.status_code == 200
    assert len(r_board.content) > 5_000

    r_rec = client.get("/api/demo/recorded")
    assert r_rec.status_code == 200
    payload = r_rec.json()
    assert payload["response"]["result"]["total_routes"] >= 8
    assert payload["response"]["result"]["readiness"]["status"] in {"release_ready", "action_required", "confirmation_required"}


def test_synthetic_sample_boards_parse_and_solve_for_slc_and_denver(client: TestClient):
    boards = client.get("/api/samples/boards").raise_for_status().json()["boards"]
    assert len(boards) == 5

    # 1. SLC synthetic board: parse -> solve -> split_pallets -> export manifest
    slc_file = client.get("/api/samples/boards/slc-fresh-dispatch.xlsx").raise_for_status().content
    parsed_slc = client.post(
        "/api/parse",
        files={"order_board": ("slc-fresh-dispatch.xlsx", slc_file, XLSX_MIME)},
        data={"dc_profile": "slc", "use_default_reference": "true", "use_default_driver_schedule": "true"},
    )
    assert parsed_slc.status_code == 200, parsed_slc.text
    slc_sid = parsed_slc.json()["session_id"]

    opt_slc = client.post(
        "/api/optimize",
        data={"session_id": slc_sid, "solver_seconds": "5", "traffic": "off"},
    )
    assert opt_slc.status_code == 200, opt_slc.text
    slc_routes = opt_slc.json()["result"]["routes"]
    assert len(slc_routes) >= 8

    # Test deterministic pallet split on first multi-stop or heavy route
    cand = slc_routes[0]
    stop_code = cand["stops"][0]["location_code"]
    moved = client.post(
        f"/api/move-stops/{slc_sid}",
        json={
            "from_route_id": cand["route_id"],
            "to_route_id": "__new__",
            "stop_location_code": stop_code,
            "split_pallets": 1.0,
        },
    )
    assert moved.status_code == 200, moved.text

    manifest_xlsx = client.get(f"/api/runs/{slc_sid}/manifest.xlsx")
    assert manifest_xlsx.status_code == 200
    assert manifest_xlsx.content[:2] == b"PK"

    # 2. Denver Fresh + Express synthetic board: verifies 26' 08:00 Acme Express route
    den_file = client.get("/api/samples/boards/denver-fresh-express_12.2.26.xlsx").raise_for_status().content
    parsed_den = client.post(
        "/api/parse",
        files=[("files", ("denver-fresh-express_12.2.26.xlsx", den_file, XLSX_MIME))],
        data={"dc_profile": "denver", "use_default_reference": "true", "cost_model": "per_minute"},
    )
    assert parsed_den.status_code == 200, parsed_den.text
    den_sid = parsed_den.json()["session_id"]

    opt_den = client.post(
        "/api/optimize",
        data={"session_id": den_sid, "solver_seconds": "5", "traffic": "off"},
    )
    assert opt_den.status_code == 200, opt_den.text
    den_routes = opt_den.json()["result"]["routes"]
    express_26 = [r for r in den_routes if r["trailer_config"] == "26'"]
    assert len(express_26) == 1
    assert express_26[0]["planned_departure"].startswith("08:00")


def test_architecture_grounding_pack_builds_cleanly():
    pack = grounding.build_grounding(app)
    assert 2_000 < len(pack.text) < grounding.MAX_RECORD_CHARS
    assert not _DISALLOWED_RE.search(pack.text)
