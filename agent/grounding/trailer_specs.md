# Trailer specifications

The Salt Lake City DC operates four trailer configurations. The truck routing optimizer
uses these to assign loads to vehicles.

**Naming.** A plan names each configuration as the order board does: `40+40`, `45+45`,
`48+28`, `53'`. The sample-data names used as headings below (`40-40_COMBO`,
`45-45_COMBO`, `48-28_COMBO`, `SINGLE_53`) are read by `reoptimize` as the same
configurations, but use the plan's own name when you ask for one to be dropped or
restricted. A name that is in no plan configuration is refused with the valid ones.

## 40-40 combo (`40-40_COMBO`)

* **Layout**: two 40-foot trailers pulled together (front + rear).
* **Legal gross weight**: 102,000 lbs in some operating jurisdictions; Wyoming
  uses an 80,000 lb gross ceiling. Gross is not the solver's cargo payload cap.
  The current customer matrix does not list 40+40 for Wyoming, so treat that
  configuration as unconfirmed there rather than inferring authorization from
  the gross ceiling.
* **Cube capacity (1 stop)**: 4,000 cube units.
* **Max stops per route**: 8.
* **Best for**: long-haul backhauls between SLC and outlying RDCs (Boise,
  Helena), or another high-cube/low-stop run whose complete state path has an
  explicit 40+40 rule.

## 45-45 combo (`45-45_COMBO`)

* **Layout**: two 45-foot trailers.
* **Max gross weight**: 110,000 lbs.
* **Cube capacity (1 stop)**: 4,500 cube units.
* **Max stops per route**: 8.
* **Restrictions**: forbidden on certain Idaho secondary highways and most of Montana east of Helena. Best to keep on Interstate corridors.

## 48-28 combo (`48-28_COMBO`)

* **Layout**: 48-ft front, 28-ft rear (a "rocky-mountain double").
* **Max gross weight**: 105,500 lbs.
* **Cube capacity (1 stop)**: 4,200 cube units.
* **Max stops per route**: 6.
* **Best for**: mixed-density runs through Idaho where 45-45 is restricted but cube > single is required.

## Single 53 (`SINGLE_53`)

* **Layout**: one 53-foot trailer.
* **Max gross weight**: 80,000 lbs.
* **Cube capacity (1 stop)**: 3,800 cube units.
* **Max stops per route**: 12.
* **Best for**: dense multi-stop urban routes, smaller stores, and anywhere combos cannot legally travel.

## Cube degradation by stop count

Effective cube capacity drops as stops increase, because each delivery requires walk-around space and pallet rotation. The optimizer reads the **actual** per-trailer degradation chart from the customer reference workbook (the "Max weight and Cube" sheet, a.k.a. the *SLC Cube Degradation* chart) and tightens caps post-solve.

> **Source of truth (confirmed by Fleet Operations, 2026-06-16):** the **"Max weight
> and Cube" tab** of the current Restrictions & Locations workbook is the single
> source for SLC cube + weight degradation. The older standalone cube-only sheet
> (missing a column on the single-trailer rows) is **not** used. This is SLC-only
> for now; each DC will get its own cube + weight chart in a later phase.

> **Use the workbook numbers, not the round figures above.** The per-config
> sections earlier in this doc are illustrative. The real SLC chart caps are
> noticeably smaller — e.g. **45+45 ≈ 3,240 cube** at 1 stop (3,200 at 2),
> **53' single ≈ 2,010** (1,970 at 2 stops), **34' ≈ 1,160**, **30'/28' ≈
> 1,020**. That is why two Boise Valley stores (~1,000+ cube each) cannot
> share **any single** trailer and need a **set**. Always read the loaded
> workbook for exact caps.

## Post-solve trailer right-sizing (haul-aware)

After the solver returns, the backend runs a **right-sizing pass** that swaps each route to the smallest trailer config in the fleet that still fits its actual load (cube under the stop-count-degraded cap, weight under the state-aware cap, stop count within the trailer's max, plus per-store length compliance). Picks by `(cube_at_stop_count ASC, max_weight ASC, max_stops ASC)`. A 2% headroom tolerates rounding error.

**Haul-aware (2026-06-16):** the pass only down-sizes **short-haul** routes. On a **long haul** (round trip > 300 mi) it keeps the larger trailer or set rather than dropping a short single onto a long lane — the customer wants the bigger trailer held on long hauls so the area's volume can be consolidated. A compliance-driven swap (current trailer fails a per-store length cap) is still always allowed.

Why it exists: even under the cost model (config-aware CPM + per-route yard pay), trailer SIZE barely moves a fixed route's dollar cost, so the solver can still leave a near-empty load on a big combo when a smaller trailer would carry it. The pass trims that on short-haul routes WITHOUT re-routing. See `cost_and_consolidation.md`.

When a route is swapped:

* `route.rightsized_from` is set to the original (larger) config — the frontend renders a `↓` pill on the trailer column.
* `weight_capacity_lbs`, `cube_capacity`, `weight_utilization`, `cube_utilization`, and `estimated_cost_usd` are recomputed against the new trailer.
* `result.considerations` gets a `"Trailer right-sizing: N route(s) swapped..."` summary so the agent can explain it on demand.

This is the answer to Transportation Lead 2026-06-03 ask: "stop putting near-empty loads on 45+45 combos".

## Per-store trailer length restrictions (2026-06-05)

Aaron's 2026-06-05 "Store Trailer Restrictions" workbook gives every
store three independent length caps in feet:

* **`max_single_trailer_ft`** — longest single trailer the store can accept
  (fleet-wide this is `53'`; some stores trim to 48 / 45 / 40 when the
  dock geometry forces it).
* **`max_lcv_relay_ft`** — longest LCV / combo on a multi-stop **Relay**
  (DC → store₁ → store₂ → DC). `None` means **no LCVs allowed at this
  store** (e.g. store 3360 has N/A — singles only).
* **`max_lcv_dsd_ft`** — longest LCV / combo on a single-stop **DSD**
  (direct store delivery, DC → store → DC). Often equal to the relay
  cap; some Montana sites cap DSD at 76' even though relay is allowed
  to 80'.

Only stores with a matched row in the restrictions workbook have an explicit
per-store LCV rule. A store absent from the workbook is **unknown/unrestricted
by this data source**; an explicit row with `N/A` LCV values means **no LCVs
allowed**. The model records that distinction so an absent row cannot create a
false `STORE_TRAILER_LENGTH` blocker.

The solver, right-sizing pass, relay decomposition, and validator all use these
caps:

* OR-Tools restricts legal vehicles at every store before search. A trailer
  that is DSD-only must remain single-stop; a trailer that is relay-only must
  serve at least two stops. The solver chooses a legal shorter set or singles
  rather than knowingly emitting an illegal route.
* Right-sizing and relay decomposition re-check the same caps after the solve.
* The validator independently re-checks every (route, stop) and emits
  `STORE_TRAILER_LENGTH` violations like: `R02-45+45-COOLER_34_38F on
  45+45: 3197 caps LCV combos at 53' (this trailer is 45+45, 90')`.

These caps are **layered on top of** the existing state-level weight and
trailer-config restrictions in `road_restrictions.md`. A trailer can
pass the state rule and still fail the per-store length rule.

## Fleet reference data from the same workbook

The trailing columns of the per-store table double as fleet-wide
reference data on the first ~6 rows. The parser also extracts:

* **`bundle.available_trailer_sizes_ft`** — the allow-list of single
  sizes the fleet actually owns: `[53, 48, 45, 40, 34, 30, 28]`.
* **`bundle.allowed_lcv_combos`** — the allow-list of LCV pup
  combinations: `["53+34", "48+40", "45+45", "40+40", "53+30",
  "48+34", "45+40", "40+34", "53+28", "48+30", "45+34", "40+30",
  "48+28", "45+30", "40+28", "45+28"]`.

The agent can quote either when the dispatcher asks "what sizes do we
own?" or "is a 45+45 a legal combo?".

