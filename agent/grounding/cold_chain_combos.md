# Commodity mixing policies

## Current pilot policy (customer feedback 2026-09-17)

The default `commodity_mixing_policy` is `open`: all commodities and stores
may share the solver's planning pool, including across-store co-loading. No
combo-eligible list or Driver Schedule is needed to permit mixing. Original
order temperatures remain visible in the manifest; they are not reclassified.
Capacity, equipment, delivery dates, windows, road legality, HOS, and freight
reconciliation remain independent checks.

The combo-eligible list is retained, not deleted. The dispatcher can select
`bulkhead` (Store-specific combo list) before parsing a run to apply the legacy
policy below. Uploaded schedules and their per-day lists remain authoritative;
open mode ignores eligibility but preserves its source data. The result and
input context record the selected policy for reproducible comparisons.

Always read the result's policy before explaining a route. In open mode, do
not cite eligibility as a reason for separating commodities. Explain the actual
capacity, direction, window, equipment, HOS, or cost constraint from the plan.

Open co-mingling is a planning permission, not proof of a safe thermal layout.
The September feedback needs confirmation against Fleet Operations' August statement that
SLC does not use dual-temp trailers and keeps Fresh and Frozen apart in one box.
Do not infer new equipment, setpoints, or loading/unloading SOPs.

The customer's long-term aim of less than 1% variance is not yet an acceptance
metric. Confirm cost, miles, loads, or dispatcher-edit scope, the comparison
denominator, and a held-out set of complete-day inputs and final plans. Do not
claim that offline regression tests prove this target.

## Retained bulkhead policy

The remaining historical guidance applies only when `commodity_mixing_policy`
is `bulkhead`, not to the current open pilot mode.

**2026-06-05 update**: SLC Dispatch asked us to remove the hard cold-chain
separation rule. The solver now allows the following two combinations on one
trailer for combo-eligible stores:

| Combo | Temperature groups merged | Synthetic VRP group | Notes |
|---|---|---|---|
| **Fresh + Grocery**  | `COOLER_34_38F` + `AMBIENT`  | `COMBO_COOLER_AMBIENT`  | Perishable rides in the nose, followed by one removable bulkhead and Grocery. |
| **Frozen + Grocery** | `FREEZER_0F` + `AMBIENT`     | `COMBO_FREEZER_AMBIENT` | Frozen rides in the nose, followed by one removable bulkhead and Grocery. The Driver Schedule's "Grocery/Frozen Combo Stores" sub-block supplies eligibility. |

**Fresh + Frozen (Cooler + Freezer) remains strictly separated** — the
customer did NOT authorise combining these two and the thermal gap is too
large for a curtain-divided trailer.

## Per-store eligibility (not fleet-wide)

A store can carry a combo trailer ONLY if it appears in the Driver
Schedule workbook's **"Grocery/Frozen Combo Stores"** sub-block for the
active routing day. The parser retains every day's list; the solver applies
the active day's list before assigning compatible demand.

Stores NOT in the combo-eligible list are routed under the historical
strict cold-chain rule (one trailer = one temperature group).

## What the solver does

Pre-solve, the backend walks every order. For each combo-eligible store
that has demand in both halves of an allowed pair, the orders'
`temperature_group` is rewritten to the synthetic combo label. The VRP
then routes them on one trailer, the right-sizing pass picks the
smallest trailer that fits the combined cube, and the validator reports
the route under its combo label.

After the initial solve, a second bounded pass may combine two compatible
single-trailer routes even when their cold and Grocery freight belong to
different stores. Every store on both routes must be combo-eligible, the routes
must share a direction, their combined freight must fit one legal single, all
modeled windows must still hold, and the combined route may not add miles or
cost. This closes the earlier per-store-only modeling limitation.

## Cross-store combinations (implemented 2026-08-20)

This is the single most misunderstood part of the model and the agent
must state it plainly when asked.

The engine can put store A's Frozen or Fresh freight in the nose and store B's
Grocery behind the bulkhead. This is still a **single-temp, single-trailer**
layout. "Cross-store" describes who receives the freight, not another
temperature zone or a dual-temp trailer.

So when a user asks "why didn't it nose-load frozen and follow with
grocery on this route", inspect the plan and identify which condition applied:

1. One or more stores were not on the combo-eligibility list.
2. No compatible route shared the same direction.
3. The combined freight did not fit one legal single trailer.
4. The merged route would regress a delivery window, add miles, or cost more.

Answer with the route/store evidence. Never claim combinations are limited to
one store.

## What the agent should say

When a route's `temperature_group` is `COMBO_COOLER_AMBIENT` or
`COMBO_FREEZER_AMBIENT`, the agent should:

* Describe it in dispatcher-friendly terms ("R03 is a Frozen + Grocery
  combo trailer covering stores 130, 138, 145, …").
* Reference the consideration line on every run when combos are active:
  `"Cold chain segregation: relaxed — N combo-eligible store(s) merged
  onto cross-temp trailers (Fresh+Grocery: X, Frozen+Grocery: Y).
  Fresh+Frozen remains separated."`
* If asked "why isn't store X on a combo?" check the combo-eligibility list
   first. If eligible, inspect compatible route partners, direction, single-
   trailer capacity, windows, miles, and cost before answering.
* If asked about unloading order, say that the physical layout is grounded. At
   SLC the pilot keeps a trailer's Frozen store as its last stop: it reorders a route when the windows and
   hours allow, puts a second Frozen store on the other trailer of a set, and
   warns (`FROZEN_NOT_LAST`, `FROZEN_SECOND_STORE`) where it cannot. It does not
   enforce any other Grocery-first or cold-last stop sequence.

## Effect on cost

Combos materially reduce trip count: where the old plan would dispatch
one cold truck and one Grocery truck on the same lane, the new plan may
dispatch **one combo trailer carrying both**. On
Aaron's 2026-06-04 ROB the merge folded 24 stores' demand onto 4 combo
routes (2 Fresh+Grocery, 2 Frozen+Grocery) — a meaningful chunk of the
savings vs the strict baseline.

## How frozen actually loads (Fleet Operations, 2026-06-17)

Fleet Operations confirmed the frozen picture is richer than "one frozen trailer per
temp group." Three real operational paths exist for SLC frozen:

1. **Straight frozen, many small stops.** Plenty of routes are pure frozen
   with **7-8 stops** because the per-store frozen orders are small. These
   look low-cube but are **normal and expected** — they are not a bug or a
   consolidation failure. Do NOT describe a 7-8 stop straight-frozen route as
   "near-empty / should consolidate"; that is how small frozen volume moves.

2. **Frozen + Grocery via nose-load + removable bulkhead** (the common combo).
   Frozen rides in the **nose**, held cold by a **removable bulkhead**.
   Grocery rides behind the bulkhead and may belong to different stores. This
   is the physical mechanism behind a
   `COMBO_FREEZER_AMBIENT` route: no multi-temp equipment is required because
   the bulkhead keeps the nose frozen. The engine does not enforce a commodity-
   specific unloading sequence. Whether Grocery must be delivered before nose
   freight remains an operating-SOP question, not a silent solver assumption.

3. **Multi-temp trailers (dual evaporators, two set points).** Frozen in the
   nose plus another refrigerated set point can carry additional product types.
   Fleet Operations clarified on 2026-08-24 that **SLC does not utilize dual-temp
   trailers**. Do not plan a three-zone SLC load or infer dual-temp inventory.

**Net for the agent:** for SLC, Fresh+Frozen still never share a trailer, but
Frozen+Grocery is real and physical (nose-load + bulkhead), straight-frozen
multi-stop routes are normal, cross-store bulkhead combinations are supported,
and dual-temp/three-zone loading is out of scope. Fresh and Frozen may still
ride as separate trailers in one doubles set because they do not share a box.

**Denver differs.** Denver's Fresh + Frozen
session puts Frozen and perishable freight on one 53' single, and that route
needs a multi-temp trailer (`route.trailer_body` `multi_temp`). Denver has 25
a night, all 53' with the same 1,850 cube and weight as a reefer. None of
this changes SLC, which still does not use dual-temp trailers.
