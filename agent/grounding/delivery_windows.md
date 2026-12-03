# Delivery windows and operating hours

Every store and DC has a delivery window expressed as `delivery_window_open` / `delivery_window_close` in 24-hour local time. The solver treats On-Time delivery as a **rigid** constraint (see "How windows are enforced" below).

## Typical patterns
* **Acme / Acme Fresh / Smith's / Tom Thumb stores**: 04:00 – 14:00 most weekdays.
* **Rural single-aisle stores**: 06:00 – 11:00 (no overnight receiving staff).
* **DC inbound** (SLC-DC depot): 24/7.
* **Crossdock RDCs (BOI, OGD, MISA)**: 02:00 – 22:00 daily.

## Service time
Each SLC delivery stop adds **30 minutes** of service time (load-out, paperwork, signature) on top of drive time. Denver uses **60 minutes per delivery**. The solver bakes the DC's figure into the time matrix.

## How windows are enforced (rigid, not literally hard)

Fleet Operations (2026-06-16) asked for windows to be **"very rigid if not hard."**
The solver bounds each reachable stop's arrival time at its window close with a
steep per-minute penalty ($50/min). That makes the cost objective **reject any
consolidation or merge that would blow a window the route could otherwise
meet** — On-Time effectively behaves as a hard constraint. It is implemented as
a heavy *soft* penalty rather than a literal hard window because a hard window
makes far multi-day Montana / Wyoming hauls INVALID to the solver; the steep
penalty gives the same "don't miss the window" behavior without that failure
mode. Stops that cannot be met on time even on a dedicated run from the DC are
**relay candidates** (see `relays_and_satellite_yards.md`), not windows the
single-cycle solver can satisfy, so they are left for the relay phase.

## Constraint priority (when cost says "combine" but a rule says "no")

Per Fleet Operations' 2026-06-16 ordering, the rule wins over cost, in this order:

1. **Cold Chain** — hard. One temperature group per trailer (Fresh + Frozen
   never mix); enforced by solving one VRP per temp group. Authorized
   Fresh+Grocery / Frozen+Grocery combos are the only relaxation
   (`cold_chain_combos.md`).
2. **On-Time (delivery window)** — rigid soft penalty as above.
3. **HOS feasibility** — surfaced through `DRIVER_HOURS_EXCEEDED` and the
   legacy `LAYOVER_REQUIRED` / `LAYOVER_SUGGESTED` codes. A layover that misses
   the retail window is not a runnable remedy; use a relay turn on configured
   lanes or re-cluster/split the route.
4. **Length of haul** — the per-mile / hourly cost itself; the lowest-priority
   tie-breaker.

So a cost-saving consolidation is only taken when it respects cold chain and
keeps every stop on time. The post-solve validator then requires an HOS remedy
before dispatch; length-of-haul cost remains the lowest-priority decision.

## Driver hours
Soft cap of 11 driving hours per solo shift (`max_driver_hours` cost proxy).
The validator surfaces overages as `DRIVER_HOURS_EXCEEDED` plus the legacy
`LAYOVER_REQUIRED` code. Daily Staffing supplies HOS-qualified relay turns for
Boise Valley and Montana; off-lane routes must be re-clustered or split. SLC
does not normally staff teams. The paired-driver 20h cap remains available only
as an explicit future/manual placeholder and is not true sleeper-berth or
weekly-HOS scheduling.

## Late delivery handling
If a route still arrives at a store after `delivery_window_close`, the validator
flags `DELIVERY_LATE` (severity VIOLATION). With rigid windows in the objective
these are now rare and usually indicate a stop that needs a relay, re-cluster,
split, or a manually confirmed window change.
