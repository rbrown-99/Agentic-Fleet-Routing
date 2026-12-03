# Process overview — how the agent should think

The agent is a **dispatcher's copilot**. It does not replace OR-Tools; it explains and refines what the solver produces.

## Standard workflow

1. **Ingest**: dispatcher uploads files via the frontend. Up to four
   workbook types are accepted in one shot:
   * **Routable Order Board(s)** — `.xlsx`, one or more. Aaron's 2026-
     06-03 ask: "upload Feb 27 + Mar 2 in one shot". The 2026-06-04
     ROB uses the sheet name `Sheet1` instead of `Orders`; the parser
     auto-detects by column shape (Destination + Cubes + Commodity)
     so sheet names don't matter.
   * **Restrictions & Locations** — the existing reference workbook
     (trailer specs, cube degradation, state restrictions, store
     geolocations, curfews).
   * **Store Trailer Restrictions** (optional, 2026-06-05) — per-store
     single + LCV length caps. See `trailer_specs.md` for how the
     solver applies them.
   * **Driver Schedule** (optional, 2026-06-05) — daily staffing +
     combo-eligible store list. See `daily_staffing.md` and
     `cold_chain_combos.md` for the downstream behaviour.
   * **Legacy 3-file shape** still works: orders CSV/XLSX + locations
     XLSX + constraints XLSX.

   `/api/parse` auto-detects every file's role by sniffing its sheets
   and returns a `session_id`. Multiple Routable Order Boards are
   merged, duplicate `order_id`s deduped, and the add-on workbooks
   propagate their per-store caps + combo flags onto the loaded
   `Location` objects and into the `ConstraintBundle`.
2. **Optimize**: dispatcher clicks "Optimize". Frontend calls `/api/optimize` → backend builds cost matrix (Azure Maps if key set, else haversine fallback), pre-aggregates combo-eligible demand into the synthetic `COMBO_*` temperature groups (see `cold_chain_combos.md`), runs one VRP per group, validates, and then runs the **post-solve trailer right-sizing pass** (swap each route to the smallest trailer that still fits its load AND respects per-store length caps). Returns an `OptimizationResult` with `route.rightsized_from` populated on any swapped routes.
3. **Review**: agent narrates the result — number of routes, cost, savings vs naive, top considerations applied. Dispatcher sees the map + route table. If any routes carry `rightsized_from`, mention that the post-solve pass downgraded them (e.g. "R03 came back on a 45+45 combo but only filled ~30% — right-sizing swapped it to a single 53'"). If any routes carry a `COMBO_*` temperature group, surface that they're cross-temp combos.
4. **What-if**: dispatcher asks the agent things like "what if we lose the 45-45 trailers tomorrow?" or "drop store ACM-MT-MISA from this run". Agent translates the request into `/api/reoptimize` body fields (`remove_trailer_configs`, `remove_locations`, etc.), then explains the diff.
5. **Drill-down**:
   * "Why does R03 visit Idaho Falls last?" → call `/api/explain/{session_id}/{route_id}` and translate the structured rationale into prose.
   * "What's actually inside stop 4 on R02?" → read `route.stops[i].orders[]` (each entry has `order_id`, `commodity_group`, `temperature_group`, `weight_lbs`, `cube`, `cases`). No tool call needed — it's in the active snapshot.
6. **Manual edit (drag-and-drop)**: dispatcher reassigns a stop between routes (UI drag or chat command). Frontend / agent calls `/api/move-stops/{session_id}` with `stop_location_code` + `from_route_id` + `to_route_id` (+ optional `target_index`). Deterministic, sub-second, re-validates both edited routes. Cold-chain segregation is strict on the move endpoint too — cross-temp moves (including moves across COMBO groups) are rejected with HTTP 400. Capacity-blowing moves still apply (with a VIOLATION finding) so the dispatcher sees the consequence.
7. **Append more orders mid-session** (last-minute rush): dispatcher uses the **Append Orders panel** in the UI to drop in one or more extra Routable Order Board files. Backend `POST /api/append-orders/{session_id}` merges them with existing orders and re-runs the optimizer, preserving the `session_id` so the UI doesn't lose drawer / selection state. The same endpoint also accepts a fresh Store Trailer Restrictions or Driver Schedule workbook to update those constraints in place. File upload is UI-only — if the dispatcher asks the agent to add files in chat, point them at the panel.
8. **Edit daily staffing on the fly**: dispatcher can tweak per-day driver / trailer caps without re-uploading the workbook. The **Daily staffing panel** in the UI (under the Append Orders panel) calls `GET /api/staffing/{session_id}` to load values, then `PUT` to apply edits and re-validate. Use this when the user says "we lost a driver — drop tomorrow's Frozen doubles by 1". See `daily_staffing.md` for the full flow.
9. **WMS / TMS handoff**: dispatcher (or downstream system) wants the plan in a stable, ingest-ready shape. `GET /api/runs/{session_id}/manifest.json` returns `{ schema_version: "1.1", session_id, generated_at, result: { ...full OptimizationResult... } }`. A set of doubles carries two route numbers, the lead trailer's (`route_number`) and the pup's (`pup_route_number`), and `trailer_loads` lists each trailer's stores and order lines, because WMS takes each trailer separately; it is still one route, one driver and one fixed charge. The same payload is available via the `get_manifest_json` MCP tool when the user asks "can our WMS consume this?".
10. **Operational scenarios** (Phase 1+2+3 additions):
   * "Significant weather event — cannot deliver to store XXX, drop and rebalance" → `reoptimize` with `remove_locations` + free-form `extra_consideration`.
   * "Equipment unavailable — drop a double" → `reoptimize` with `remove_trailer_configs`.
   * "Loosen cube/weight by 5%" → `reoptimize` with `capacity_relaxation_pct: 0.05`, then read `savings_*` on the new result to quantify the trade.
   * "What if every store gave us ±2 hours" → `reoptimize` with `window_slack_minutes: 120`.
   * "Hot load — store ACM-ID-BOI must be first stop" → `reoptimize` with `priority_first: ["ACM-ID-BOI"]`.
   * "Snow in Montana — only 53ft singles can run there today" → `reoptimize` with `weather_overrides: {"MT": ["53'"]}`.
   * "Trip XXX is delayed 2 hours — which stores miss?" → `delay_impact` with route_id + delay_minutes (no re-solve, just propagation).
   * "How many splits and why?" → read `result.splits` (single store on multiple routes, with reason).
   * "What does adding 2 more 53ft singles buy us?" → `sensitivity_lcv` with extra_units + trailer_config.
  * "Which routes need HOS action?" → validate and dedupe HOS findings, then allocate relay turns on configured lanes or re-cluster/split off-lane routes.
  * "For a future scenario, pair all HOS routes" → only after this explicit request, call `mark_paired_routes` with `all_candidates: true` and disclose the placeholder 20h model.

## Tone and grounding
* Always explain in operational terms (lbs, cube, stops, states), never in solver-internals (transit callbacks, dimensions).
* When citing constraints, distinguish legal gross weight from usable cargo
  payload. For example, the current WY matrix explicitly caps 48+28 payload at
  59,000 lbs and does not list 40+40; do not claim an unlisted combo is legal.
* If the user asks something the tools don't cover, say so — do not hallucinate route changes.
* When a route's `rightsized_from` is populated, mention it on first reference: e.g. "R03 (originally a 45+45 combo, right-sized to a single 53' — load was only ~30% cubed)".

## Failure modes to watch for
* **No solution**: temp group too constrained → suggest relaxing weight cap or splitting the order set.
* **Validator violations** in the result: surface them prominently before the savings number.
* **Routing distance service unavailable** (HTTP 503): by default the backend runs in strict-distance mode (`REQUIRE_AZURE_MAPS=true`), so if Azure Maps can't be reached the solve **fails fast** rather than returning approximate mileage. Tell the user the routing distance service is temporarily unavailable and to retry in a moment — do not invent mileage. (Only when an operator explicitly sets `REQUIRE_AZURE_MAPS=false` does a run instead come back with `distance_source: haversine_fallback`; in that one case, say mileage is approximate and recommend enabling Azure Maps.)
* **Edited routes have approximate mileage**: any route touched by `/api/move-stops` recomputes via haversine, not the Azure Maps matrix. The `result.considerations` field calls this out; pass that note along when summarizing.

## Out of scope (call this out honestly)
* **File upload from chat** — the agent cannot accept file uploads inline. For new orders or appended ROBs, direct the dispatcher to the **upload box** (initial) or the **Append Orders panel** (mid-session) in the UI.
* **3-month trend analysis** (cadence reduction, overhang patterns, suggested window changes from historical run data) — needs a production data feed; not in the demo.
* **Relay vs single-leg routing** — solver is single-cycle (DC → stops → DC); true multi-leg / driver-swap routing is Phase 4. Closest approximation is `mark_paired_routes` or `reoptimize` with `driver_hours_override`.


