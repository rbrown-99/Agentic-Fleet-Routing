"""Record the Demo tab's fallback plan from the demo board.

The guided demo shows this plan when a live run cannot finish, or when the
presenter picks "Use recorded results". It runs the backend in-process with
the demo's own settings (SLC profile, default reference and driver schedule,
per-minute costs, open mixing, traffic off) and solves offline on straight-line
distances, so recording costs no Azure Maps transactions. The app labels the
plan as recorded.

    python scripts/record_demo_snapshot.py

Re-record after a change to the result schema, the solver or the demo board;
backend/tests/test_demo_api.py checks the recording still fits the schema.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BOARD = PROJECT / "sample_data" / "demo" / "slc-demo-board.xlsx"
TARGET = PROJECT / "sample_data" / "demo" / "slc-demo-board.recorded.json"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def main() -> None:
    os.environ.update({
        "SITE_AUTH_ENABLED": "false",
        "REQUIRE_AZURE_MAPS": "false",
        "ALLOW_BILLABLE_AZURE_MAPS": "false",
        "AZURE_MAPS_KEY": "",
        "REDIS_URL": "",
        "COSMOS_ENDPOINT": "",
        # The deployed backend plans with the Thorough search (four starts, best kept;
        # infra/private-cutover.bicep) and the default 15-second solver limit: record the same.
        "SEARCH_EFFORT": "thorough",
        "SEARCH_STARTS": "4",
        "SOLVER_SECONDS": "15",
    })
    os.chdir(PROJECT / "backend")
    sys.path.insert(0, str(PROJECT / "backend"))
    import page_settings
    from fastapi.testclient import TestClient

    from src.main import app

    client = TestClient(app)
    parsed = client.post(
        "/api/parse",
        files={"order_board": (BOARD.name, BOARD.read_bytes(), XLSX)},
        data={
            "use_default_reference": "true",
            "use_default_driver_schedule": "true",
            "dc_profile": "slc",
            "cost_center": "slc",
            "cost_model": "per_minute",
            "commodity_mixing_policy": "open",
            "schedule_mode": "flag",
        },
    )
    parsed.raise_for_status()
    solved = page_settings.post_optimize(client, {"session_id": parsed.json()["session_id"], "traffic": "off"})
    solved.raise_for_status()
    response = solved.json()
    response["session_id"] = ""
    payload = {
        "recorded": {
            "board": BOARD.name,
            "recorded_on": date.today().isoformat(),
            "distances": response.get("distance_source", ""),
            "note": "Recorded offline from the demo board with straight-line distances; "
                    "live demo runs use Azure Maps truck routing.",
        },
        "response": response,
    }
    TARGET.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    result = response["result"]
    print(
        f"Wrote {TARGET.relative_to(PROJECT)}: {result['total_routes']} routes, "
        f"{result['total_miles']:,.0f} mi, ${result['total_cost_usd']:,.2f}, "
        f"readiness {result['readiness']['status']}"
    )


if __name__ == "__main__":
    main()
