# Routing rules

Current relay policy (September 22, 2026): Butte sets remain one intact delivery
load with one delivery driver. Bliss and Idaho Falls are exchange points, not
delivery bases. Boise loads return through Sundries before stores. Only the
confirmed Sundries and Butte bases may supply relay turns; unsupported regions
must not be assigned an invented yard. Store access, capacity and HOS checks
still apply to an intact Butte set. Butte uses three drivers (SLC exchange,
Butte collection shuttle, Butte store delivery). Boise uses two drivers; its
receiving driver delivers the two trailers sequentially with a Sundries return
between tours and one cumulative HOS clock. Supplied store groups govern
relay/direct/doubles eligibility. Missing direct-doubles area counts with
best-case staffing off do not authorize doubles assignments.

## Cold-chain separation
Each route carries exactly one temperature group, **except** when every store
participating in a bulkhead combination is on the per-store combo-eligibility
list (see `cold_chain_combos.md`). Compatible freight may be combined within
one store before the solve or across eligible stores after the solve. The
canonical groups are:

* `AMBIENT` — dry grocery, GM, HBC, cigarettes.
* `COOLER_34_38F` — refrigerated produce, dairy, deli (34-38°F).
* `FREEZER_0F` — frozen meals, ice cream, ice (-10 to 0°F).

Two synthetic combo groups exist when the cold-chain rule is relaxed
for an eligible store:

* `COMBO_COOLER_AMBIENT` — Fresh + Grocery on one trailer.
* `COMBO_FREEZER_AMBIENT` — Frozen + Grocery on one trailer.

For an SLC single-temp reefer, Fresh or Frozen rides in the nose, followed by
one removable bulkhead and Grocery. Fresh+Frozen and three-zone loads in one
trailer are **not** allowed, and SLC does not use dual-temp equipment. Fresh
and Frozen may ride in separate trailers of one doubles set. The optimizer
builds one independent VRP per (combo or canonical) temperature group from the
same depot, followed by a bounded cross-store bulkhead pass.

## Capacity stacking
A route is feasible only if **all four** caps hold:
1. Total weight ≤ effective state-aware weight cap.
2. Total cube ≤ effective cube cap (after stop-count degradation).
3. Stop count ≤ trailer's max stops.
4. Trailer length ≤ every stop's per-store cap (single cap for
   non-LCV trailers; LCV-relay or LCV-DSD cap for combos depending on
   whether the route has multiple stops).

If any cap is exceeded, the optimizer creates an additional route or
the right-sizing pass swaps to a smaller trailer. If neither resolves
the conflict, the validator surfaces a VIOLATION the dispatcher can
act on.

## Stop sequencing
Within a route, stops are sequenced to minimize total drive time while respecting each store's delivery window. The solver uses OR-Tools VRP with PATH_CHEAPEST_ARC + GUIDED_LOCAL_SEARCH.

The solver does not enforce a Grocery-first or cold-last sequence for a
bulkheaded trailer. Fleet Operations confirmed commodity placement on 2026-08-24, but the
unloading-order SOP remains an explicit customer decision.

The interactive map connects the depot and stops with schematic straight lines;
those lines are **not road geometry**. Mileage and time use the Azure Maps truck
profile in production. In northern Montana, a Cut Bank/Glacier east-side to
Whitefish/Kalispell west-side sequence must use a truck-legal route such as
US-2 and must never be described as traveling through Glacier Park on
Going-to-the-Sun Road. The validator surfaces `GLACIER_TRUCK_ROUTE` on such a
sequence so dispatch verifies the road path.

Routes that mix Montana/North Dakota freight with Nevada or Colorado are
flagged `OPPOSING_DIRECTION_CLUSTER`; re-cluster or split them rather than
running an Elko/Grand Junction leg and then turning north to Montana. Montana
and North Dakota remain compatible because ND is commonly clustered with the
Montana Hi-Line or Glendive.

## Hours-of-service remedies

A layover is not considered a runnable answer when it would make a retail
delivery late. For an over-HOS Boise Valley or Montana route, use an available
relay turn from Sundries or Butte. Daily Staffing counts HOS-qualified turns,
not people; one driver may contribute multiple turns when the runs fit their
remaining HOS. For off-lane routes, re-cluster North Dakota with the Montana
Hi-Line or Glendive where practical, generally re-cluster Wyoming, and
re-cluster or split other lanes. SLC does not currently staff teams, so paired
drivers are an explicit future/manual scenario rather than the default remedy.

## Layover estimate (both DCs)
A direct route that finishes every delivery inside 11h driving / 14h duty and
runs over only on the drive home lays over after its last delivery
(`LAYOVER_AFTER_DELIVERY` warning). Operating policy: a layover carries
no driver pay; every layover earns the meal allowance, and a day-cab layover
also needs a hotel, about $200 a night. The rate buckets already cover layover
expense, so layover hours add nothing to route or plan cost. Never add the
estimate below to a route or plan total.

Route building still weighs a layover estimate so a plan that needs a layover
is not treated as equal to a same-day plan: a $200 hotel (every layover is
assumed to be a day cab) plus $12 for each full 8 hours away, counting the
10-hour rest. After the other passes, each direct route that lays over is
re-solved alone and with up to three nearby long-haul routes of the same
temperature under a hard same-day 11/14 limit. The same-day plan replaces it
only when it carries the same freight, keeps every on-time stop on time, adds
no violation, and costs less than the current routes plus their layover
estimates. Sets, yard line-hauls and relay-lane stores are not re-checked.
Each remaining layover warning quotes the estimate and why the layover was
kept: a store too far for any same-day round trip, a same-day plan that costs
more than the estimate, or no same-day plan found. `route.layover_decision`
carries the same text (or the re-plan note), and the "Layover cost" line in
`result.considerations` summarizes the plan. Still open (SLC Q27): sleeper
tractors, next-day driver and equipment effects, and whether a relay-lane
store sent direct may lay over.

Denver also has stores that always lay over. A route that serves one is a layover
route even when its whole tour fits 11/14: the finding is information (the
hours alone would not need it) and says which store and the estimate, the
layover check keeps the route without a same-day re-plan, and
`route.layover_decision` says so. A delivery outside the hours is still a
blocker. Acme Denver confirmed the same day that a route takes one
layover however many listed stores it serves, that the layover falls after the
route's last delivery (a listed store is not moved last), that the list is the
same every day, and that no store is added to it.

## Backhauls and crossdock
Crossdock orders (`is_crossdock = true`) typically originate at supplier locations and are delivered to RDCs (e.g. Boise, Ogden). The current POC treats them as standard demand; future iteration would add pickup/delivery pairs.

## Cost objective
The optimizer minimizes **total operating cost**, not cube/weight fill. Each
route costs:

```
line-haul = CPM(kind) × loaded miles   (long haul)  OR  hourly × driver-hours (short/local)
          + stop charge × deliveries away from the DC   (free hook at the DC)
          + one-time yard pay at the originating point
```

The SLC rates (Fleet Operations, 2026-06-16; overridable via `cost_proxies`):
doubles **$3.73/mi**, singles **$3.63/mi** loaded (variable backhaul
$2.33 / $2.23); short/local routes (≤120 mi one-way ≈ 240 round trip)
bill **$31.50/driver-hour**; **$23.50** per delivery; **$40** yard pay per
route. Hourly and stop charge step up to $32.25 / $24.00 on 2027-01-31.

Charging the real **per-mile** cost is what makes the cheapest plan
**consolidate** a geographic area's volume onto the fewest, largest
trailers/sets the constraints allow — one set replaces two singles (one round
trip + one yard pay instead of two), which more than offsets the +$0.10/mi
doubles premium on a long haul. See `cost_and_consolidation.md` for the full
cost-as-the-driver explanation, the Boise 126/176 worked example, and the
trailer-availability answer.

## Naive baseline
The savings in an optimization result (`savings_usd`, `savings_percent`) are measured against `naive_baseline`: a deliberately simple "no planning" version of the same day, computed by the system from the same order board. It is **not** what Acme or Legacy Router ran, and it is **not** the previous plan.

* **What it is.** One round-trip truck per store from the DC. A store gets more than one truck when its freight cannot ride together under the run's mixing rule (store mail and Grocery Distributor never ride with Frozen), or when a load is bigger than the largest trailer. Nothing is shared between stores and there are no relays.
* **How it is priced.** With the same rate card as the plan (driving minutes, non-driving minutes, a fixed charge per trip), so the gap comes from how trucks are used, not from prices.
* **What it ignores.** Delivery windows, driver hours and driver availability. It is a yardstick, not a plan anyone could dispatch.
* **How to say it.** Name the baseline whenever you quote savings: "against the naive baseline (one truck per store, no planning, same rates), this plan saves 43.9%". A real dispatch plan would cost much less than the baseline, so never present the percentage as a saving against the legacy router's plan, the dispatchers' plan or the previous plan. If asked what the baseline is, explain it in these terms and quote `naive_baseline.total_routes`, `total_miles` and `total_cost_usd` next to the plan's own figures.

## Daily resource caps
When a Driver Schedule workbook is loaded, the validator also checks
the produced plan's (day, temp, single/double) bucket counts against
the day's max from the schedule and emits `DAILY_CAPACITY_EXCEEDED`
WARNINGs for any overage. See `daily_staffing.md` for the full flow.
