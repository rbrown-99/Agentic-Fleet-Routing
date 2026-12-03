# Relays & satellite yards (SLC) — the relay model

## Current operating clarification - September 21, 2026

### September 22 answers superseding the provisional driver loops

Aaron confirmed the exact driver cycles:

* **Butte uses three drivers:** Driver A SLC -> Idaho Falls -> SLC; Driver B
  Butte -> Idaho Falls -> Butte; Driver C Butte -> stores -> Butte. Driver C
  handles the intact delivery load. The collection shuttle is required, not
  selected only when it makes a heuristic fit.
* **Boise uses two drivers:** Driver A SLC -> Bliss -> SLC; Driver B
  Sundries -> Bliss -> Sundries -> trailer 1 delivery -> Sundries -> trailer 2
  delivery -> Sundries. The two delivery tours are sequential work by Driver B,
  not extra drivers or two separately reset HOS clocks.
* **Use the supplied Store Groups lists** for relay eligibility and DSD doubles
  regions. An eligible store may go direct when relay capacity is exhausted.
  Other stores go direct from SLC subject to capacity, access and HOS; do not
  infer relay eligibility solely from geography when the reference is active.
* Direct doubles need available drivers by delivery area. With best-case
  staffing off, missing schedule/manual area counts are not unlimited capacity.
  A generic daily doubles count is not a separate pool in every delivery area.
* Aaron used only the September 21 board, default reference, open mixing,
  best-case staffing off, no Driver Schedule, and no manual edits. These are
  the reproduction settings for the reported Utah and Acme Express examples.

Earlier text below describes the September 21 correction history. The exact
September 22 cycles above take precedence. Real departure synchronization,
handling durations and fixed-cost trip accounting are still open questions;
do not re-ask the now-confirmed route loops.

Aaron's latest feedback supersedes earlier split-at-Butte and standalone
Bliss/Idaho Falls delivery-base assumptions:

* **Butte loads stay intact. One delivery driver handles both trailers.**
  Do not split the store deliveries across independent driver groups, claim a
  split-to-singles cost saving, or apply a Butte break/reconnect charge.
  A modeled exchange shuttle is separate from the one store-delivery turn.
* **Bliss and Idaho Falls are exchange points only.** They are not delivery
  bases or independent load origins/ends. Daily Staffing exposes only
  Sundries/Boise Valley and Butte/Montana.
* **Boise loads return through Sundries before stores.** The receiving
  driver's modeled path is Sundries -> Bliss -> Sundries -> stores -> Sundries.
  The yard-return travel is included; unconfirmed yard-service durations are not
  invented.
* The September 22 reply confirms the Idaho Falls/Butte driver loop and uses
  supplied lists for relay/direct eligibility. Do not invent substitute
  yards, additional Butte delivery drivers, or a team operation to make a
  blocked plan appear runnable.
* An intact set remains subject to store access, state limits, capacity and
  modeled driving/on-duty limits. If it cannot operate legally, replan or
  request approved operating details; do not use a fictitious yard split.
* `RELAY_POLICY_REPLAN_REQUIRED` means a saved plan must be rebuilt. It cannot
  be accepted away, and driver exports remain locked.

> **Status: v1 solver shipped 2026-06-23 (decomposition).** The core optimizer
> still plans a single out-and-back per route (DC → stops → DC), but a new
> post-solve **relay decomposition** (`solver/relay_solver.py`, exposed as
> `POST /api/relay/{sid}` and the `plan_relays` MCP tool) rewrites a
> lane-eligible solved route into a true multi-leg relay: line-haul SLC → meet
> point, trailer exchange, then HOS-bounded yard-driver delivery legs (+ an
> optional exchange shuttle and yard delivery driver). It is a
> **decomposition heuristic, not yet a synchronized multi-leg solver**.
> Modeled driving and drive-plus-service duty use the shared limits; actual
> break/weekly clocks, the winter factor, and
> meet-point driver-shift timing are still follow-ups (surfaced as
> `open_questions` on every relay result).
> The two SLC relay models below are the source of truth. Fleet Operations (the
> architect of both SLC relay models and the satellite yards) confirmed these
> on 2026-06-16 and offered a working call to nail down the details.
>
> **Reference-data note (2026-06-23):** the SLC reference workbook already
> contains 30+ relay/swap points typed as `DC` — `Bliss Relay`, `66-DC`
> (Sundries), `3174` (ID Falls Relay Point), `259` (Butte Relay Point) match
> the coordinates below almost exactly, plus many more (Fort Hall, Mountain
> Home, Belgrade, Shelby, Dubois, Roberts, Plymouth UT, Wildhorse OR…). The v1
> solver auto-resolves each lane's meet/yard from these rows when present.

## Why relays exist

The far Idaho / Montana lanes are too long for one driver to deliver and return
within Hours-of-Service (HOS). Instead of one driver doing the whole out-and-
back, the load is **handed off between drivers at a meet point**, and a fresh
driver takes it the rest of the way to retail. The originating driver brings
something back (a backhaul or store-cleanout dunnage) so the tractor is not
deadheading empty.

## Model 1 — Boise Valley relay (via Bliss, ID)

Most loads going to the Boise Valley relay at **Bliss, ID** (~I-84, approx.
42.93, -114.95):

1. A driver leaves **SLC** with a loaded outbound (OB) route and heads to Bliss.
2. Timed to meet, another driver departs the **Sundries yard in Meridian, ID**
   (~43.61, -116.39) and heads to Bliss with either a backhaul (BH) or a load
   of dunnage from store cleanout.
3. The two drivers arrive in Bliss at roughly the same time and **exchange
   trailers**.
4. The **SLC-originating driver returns to SLC** with the BH / dunnage.
5. The **Sundries driver takes the loaded OB route back through Sundries**
   before retail delivery.
6. When the Sundries driver reaches the Boise Valley, they may **deliver the
   entire load**, or in some cases **relay one or both trailers to a third
   driver** to deliver. This depends on HOS and getting the load to retail as
   quickly as possible while staying inside the delivery window.

## Model 2 — Montana relay (via Idaho Falls, ID)

The same idea on the Eastern Idaho side heading into Montana. Meet point is the
**Flying J in Idaho Falls, ID** (~43.49, -112.03):

1. One driver leaves **SLC**; at the correct time another driver leaves the
   **satellite yard in Butte, MT** (~46.00, -112.53).
2. They meet in Idaho Falls and **exchange trailers**.
3. **A separate Driver C handles the whole delivery load, including both
   trailers**, starting and finishing at Butte after Driver B returns from
   Idaho Falls. It never partitions the Butte store list across extra drivers.
   Departure synchronization remains an operating input, not the driver loop.
4. **Seasonal:** in winter the relay driver has less delivery time when road
   conditions are poor; summer allows more. Travel conditions, not just
   distance, set how far the Butte driver can get.

## Meet points & satellite yards (approximate — confirm on the call)

| Node | Role | Approx. lat/lon |
|---|---|---|
| SLC DC | Origin (outbound loads start here) | (depot, from data) |
| Bliss, ID | Boise Valley meet point | 42.93, -114.95 |
| Sundries yard (Meridian, ID) | Boise Valley relay yard / BH + dunnage origin | 43.61, -116.39 |
| Boise Valley | Retail-delivery area beyond Bliss | ~43.6, -116.2 |
| Flying J (Idaho Falls, ID) | Montana meet point | 43.49, -112.03 |
| Butte, MT yard | Montana satellite yard / relay-driver origin | 46.00, -112.53 |

## Cost treatment

Use the session's selected cost model. In per-minute mode, each modeled driver
leg uses driving minutes, non-driving service minutes and one fixed amount;
there is no additional fixed charge per trailer and no Butte split/reconnect
charge. Fixed-cost trip accounting remains an open customer question.
The legacy rules below apply only when legacy costing is selected.

* **All loaded legs, including the relay return, bill the fully-loaded CPM**
  (doubles $3.73/mi, singles $3.63/mi). Per Fleet Operations (2026-06-17) the return leg
  is billed fully loaded; the variable CPM is NOT a return-leg rate.
* **Variable CPM** (doubles $2.33/mi, singles $2.23/mi) is used ONLY to
  evaluate **backhaul (BH) opportunity profitability** ("is this BH worth
  taking?"), not to price the cost of running a leg. The rates are wired into
  the cost model (`cpm_var_doubles` / `cpm_var_singles`) for that future BH
  analysis. See `cost_and_consolidation.md`.
* **Yard pay** ($40, one-time per route at the originating point) applies at the
  satellite yard for relay-originated legs, exactly as it does at the DC.

## Daily relay-turn capacity

Daily Staffing records **available relay turns, not driver headcount**. One
driver may contribute multiple turns when dispatch knows each run fits that
driver's remaining HOS. For example, one Butte driver who can safely cover two
Montana runs contributes two available turns. Assignment uses those turns
worst-HOS-first. The current UI does not maintain named-driver clocks; dispatch
must count only turns already known to fit the drivers' remaining HOS.

## Relay-only stores

Stores 22901, 22909 and 22940 (Boise Valley) ride only relay loads. When no relay turn is left for one, the
optimizer moves the store onto a relay load in its lane. If that load is full,
other stores come off it onto the store's old route, which then runs direct
from SLC.
The `Relay-only stores:` consideration names each move. When no relay load in
the lane can take the store, `RELAY_ONLY_STORE_NOT_RELAYED` remains: add a
relay turn in Daily Staffing and re-optimize. A manual stop move does not
run this swap.

## Yard space versus daily equipment

Fleet Operations clarified on 2026-08-24 that **Butte and Sundries can each handle
approximately 30-40 tractor-trailer sets**, and that sending all trucks for the
respective Montana or Boise area through its yard should not be a space or
throughput problem. Treat physical capacity at these two yards as nonbinding
for the current SLC workload.

That figure is not a daily inventory snapshot. It does not establish how many
40+40 or 45+45 sets, component trailers, tractors, or HOS-qualified turns are
available at a particular time. Keep Daily Staffing equipment/configuration
counts and relay turns separate, and never populate them with 30 or 40 solely
from the yard-capacity statement. The clarification does not cover Bliss,
Idaho Falls, or Bozeman capacity.

## HOS routes outside the configured relay lanes

Do not default these routes to a team or a layover. Fleet Operations confirmed the
current SLC operating policy:

* **North Dakota:** re-cluster with the Montana Hi-Line or Glendive where
   practical. A fresh driver out of Butte may relay the resulting lane when HOS
   requires it.
* **Wyoming:** normally re-cluster; these runs generally do not need a relay or
   layover when clustered correctly.
* **Other non-Boise/non-Montana lanes:** re-cluster or split so the load remains
   inside its delivery window. SLC does not currently have team drivers.

This is dispatcher guidance today, not a hard-coded ND/WY clustering pass. The
solver must not claim it automatically rebuilt those routes until a paired
customer board validates the lane grouping.

## What the agent should say today

If a dispatcher asks about relays, driver swaps, or the satellite yards:

1. Explain the relay model accurately using the two models above — we understand
   it well and have it scoped.
2. We now have a **v1 relay decomposition** (`plan_relays` MCP tool /
   `POST /api/relay/{session_id}`). It takes an already-solved plan and rewrites
   a lane-eligible route into a line-haul leg to the meet point, a trailer
   exchange, and HOS-bounded yard-driver delivery legs (plus a 3rd driver when
   needed for collection). Keep every Butte delivery load intact with one
   store-delivery driver. Read the selected cost model rather than applying
   legacy CPM/yard charges to minute-priced results. Use the two confirmed
   delivery bases only.
3. Be honest about the v1 limits: it is a **decomposition**, not a synchronized
   multi-leg solver. It checks modeled driving and drive-plus-service duty
   against shared limits, but not named-driver break/weekly clocks. It does
   **not** apply the winter/seasonal travel
   factor, and does **not** schedule the two drivers' meet-point timing. Each
   relay result lists these in its `open_questions`.
4. SLC does not currently staff teams. `mark_paired_routes` and `reoptimize`
   with `driver_hours_override` remain available only for explicit future/manual
   team modeling; they do NOT exchange trailers or add a fresh driver. Prefer
   `plan_relays` on configured lanes and re-cluster/split off-lane routes.
5. Never invent meet-point timing the solver does not compute, and surface the
   `open_questions` so the customer can confirm the missing inputs.
