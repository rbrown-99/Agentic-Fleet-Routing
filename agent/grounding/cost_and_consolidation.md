# Cost-driven routing & consolidation

This is the canonical answer to the 2026-06-16 customer feedback: *"make
the most cost-efficient method of routing the driver — stop sending long
hauls out on short trailers, and consolidate a geographic area's volume
onto the fewest, largest trailers/sets when the constraints allow."*

## The cost objective the optimizer minimizes

Total operating cost for the whole plan. Each route costs:

```
line-haul = CPM(kind) × loaded miles      (long-haul routes)
          = hourly    × driver-hours      (short / local routes)
+ stop charge × deliveries away from the DC   (initial DC hook is free)
+ one-time yard pay at the originating point
```

The rates are Fleet Operations 2026-06-16 SLC figures (all overridable from the
`cost_proxies` rows in the constraint workbook):

| Rate | Value | Notes |
|---|---|---|
| Loaded CPM — doubles | **$3.73 / mi** | a doubles driver earns +$0.10/mi over a single |
| Loaded CPM — singles | **$3.63 / mi** | |
| Backhaul (variable) CPM — doubles | **$2.33 / mi** | BH-opportunity profitability only — NOT return legs (those bill loaded) |
| Backhaul (variable) CPM — singles | **$2.23 / mi** | |
| Hourly (short/local routes) | **$31.50 / hr** | routes ≤120 mi one-way (≈240 mi round trip) bill hourly, not CPM |
| Stop charge | **$23.50 / delivery** | every dock away from the originating DC; the initial hook at the DC is free |
| Yard pay | **$40 / route** | one-time, at the originating point (DC or satellite yard) |

Two rates step up on **2027-01-31** (last scheduled CBA bump): hourly
$31.50 → **$32.25**, stop charge $23.50 → **$24.00**. The cost model applies
the stepped rates automatically to any plan dated on/after that date.

The optimizer chooses the route plan with the **lowest total cost** — it
is not driven by cube or weight fill goals. (Historically the customer
used cube/weight targets to force the largest trailer; that is no longer
how this works. Fill simply falls out of choosing the cheapest plan.)

### Why this consolidates

Charging the real **per-mile** cost is what makes the optimizer consolidate.
Sending a second truck down a 340-mile lane is not free — it is another
~680-mile round trip at ~$3.6–3.7/mile, plus another yard pay. With the real
economics in the objective, the cheapest plan packs an area's volume onto the
fewest, largest trailers/sets instead of scattering it across several short
trailers.

### The set / LCV advantage (it is NOT a per-mile discount)

A **set of doubles (LCV)** is one tractor and one driver pulling roughly
**twice the cube** of a single. Note the per-mile rate makes a set cost
**more** per mile, not less: a doubles driver earns **+$0.10/mi** over a
single ($3.73 vs $3.63). The set still wins on a long lane, because:

1. One set replaces two singles, so it makes **one** round trip and earns
   **one** yard pay where two singles make two — roughly **half the
   line-haul miles** for the same delivered volume.
2. That mileage saving (~$2k on a 340-mile lane) dwarfs the ~3% per-mile
   premium and the $40 yard pay.

The result: on a long lane the optimizer prefers **one set** (or at least
a 53') over two short trailers, exactly as a dispatcher would — driven by the
real per-mile economics, not a synthetic discount.

## Worked example — Boise Valley stores 126 & 176

Stores 126 and 176 sit ~340 miles out in the Boise Valley.

* Fresh (COOLER) demand: **126 ≈ 1,033 cube**, **176 ≈ 1,073 cube** →
  combined ≈ **2,106 cube**.
* No **single** trailer can carry both: a 53' single tops out at ~1,970
  cube at 2 stops (see the SLC Cube Degradation chart). Only a **set**
  has the room (45+45 ≈ 3,200 cube at 2 stops).

So the cost-efficient answer is **one set covering both stores**, not two
short singles on two separate ~680-mile round trips. Under the cost
objective above the optimizer now routes 126 + 176 onto a single 45+45
running ~98% cube / ~99% weight, instead of a 30' and a 34' single. Two
short singles would have meant a second driver and a second long round
trip — strictly more expensive.

If you ever see two short trailers on the same lane, ask the agent
*"why didn't these consolidate?"* — the usual reasons are a **hard
constraint** (cold-chain separation, a per-store trailer-length cap, a
state combo restriction, or a delivery-window conflict), not the cost
math.

## Trailer & set availability — is the fleet unlimited?

**Yes, today the optimizer assumes unlimited trailers and sets of every
configuration.** It builds a generous fleet per trailer config and only
charges the per-route yard pay; it never runs out of a given trailer or
set. So the plan it returns is the *cost-optimal* plan **assuming you can
crew and equip every truck it dispatches**.

There are two ways to constrain that:

1. **Soft (today):** load a **Driver Schedule** workbook. The validator
   then counts the plan's (day, temp, single/double) trucks against that
   day's scheduled doubles/singles and raises `DAILY_CAPACITY_EXCEEDED`
   warnings for any shortfall (e.g. *"plan needs 6 Frozen doubles on TUE
   but the schedule has 2 — short 4"*). This does **not** change the plan;
   it tells the dispatcher where they are over-allocated. See
   `daily_staffing.md`.
2. **Hard (future):** to have the optimizer *route within* a fixed count
   of each trailer / set, it needs those counts as an input. The customer
   can provide per-day counts per trailer config and per set, and the
   long-term plan is to feed live availability from **PINC** (the yard
   management system / YMS). Until then, treat the plan as "lowest cost
   given unlimited equipment" and use the Driver Schedule caps as the
   reality check.

## Post-solve trailer right-sizing (haul-aware)

After the solve, a right-sizing pass swaps each route to the smallest
trailer that still fits its actual load — but it is **haul-aware**:

* **Short-haul / metro routes** right-size down freely (this is Transportation Lead 2026-06-03 ask: stop tying up a 45+45 on a near-empty local
  load).
* **Long-haul routes** (round trip > 300 mi) keep the larger trailer or
  set — the optimizer would rather hold the bigger trailer on a long lane
  (room to consolidate the area's volume) than drop a 30' onto a 680-mile
  round trip.

So a long haul will not be down-sized onto a short trailer; a short local
route still will.
