# State road restrictions affecting routing

The versioned research catalog lives at
`backend/src/rules/jurisdiction_rules.json`. It records official source URLs,
access dates, federal baselines, state permit conditions, and live-check URLs.
See `docs/jurisdiction-rules.md` for enforcement boundaries and refresh steps.

These rules are loaded from `sample_constraints.xlsx → state_road_restrictions` and applied at solve time. The most operationally significant restrictions:

## Wyoming (WY)
* The current customer matrix explicitly lists **48+28 at 59,000 lbs** and
	singles at 42,000 lbs.
* **40+40 is not present in the current WY matrix.** Treat its legality and
	permit/network requirements as unconfirmed, not unrestricted.

## Montana (MT)
* **40+40 is capped at 66,000 lbs and only allowed within 2 miles of an
	Interstate** in the customer matrix.
* **48+28 is capped at 66,000 lbs.**
* Configurations are written **lead+pup**. The 40-foot Montana cap applies to
	the trailing pup, so 48+28 and 53+34 pass the length screen while 45+45 is
	blocked. Weight, permit, network, and store caps still apply independently.

## Idaho (ID)
* **48-28 combos** ("rocky-mountain doubles") permitted on most Interstates and US-20/US-26.
* **45-45 combos** prohibited on US-95 north of Coeur d'Alene and on most secondary highways.
* All combos require pre-clearance on US-30 between Burley and Pocatello during winter weather advisories.

## Utah (UT)
* No special combo restrictions on Interstates within Utah.
* Single-trailer (53') vehicles only into central business districts (Salt Lake City, Ogden downtown).

## Universal ("ALL")
* Driver hours-of-service: maximum 11 driving hours / 14 on-duty hours per shift.
* No fresh/refrigerated loads sitting at dock > 90 minutes without active reefer.

## How the optimizer uses these
The encoder lowers the per-vehicle weight cap for every explicit state/trailer
row. A row can impose both a weight cap and an Interstate-access condition;
both are retained. The validator surfaces network restrictions for dispatcher
review. It also emits `JURISDICTION_PERMIT_REQUIRED` when a permit condition is
directly inferable from the destination state and trailer shape. Today
`states_traversed` contains delivery-stop states, not every state crossed
between stops, so through-state legality still requires routed path geometry
before it can be considered a hard production gate.
