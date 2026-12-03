# Daily staffing & resource caps (Driver Schedule workbook)

**2026-06-05 addition**: Aaron sent a "Driver Schedule" workbook listing,
per day-of-week, how many doubles and singles are scheduled to run each
temperature class (Fresh / Frozen / Grocery) along with their departure
times and destination lanes. The backend now loads it, exposes it on a
new `/api/staffing/{session_id}` endpoint, and the validator emits a
WARNING when the produced plan needs more of any (day, temp, shape)
bucket than the schedule provides.

## What the parser captures

For each day-of-week sheet (Sun..Fri in the current file — no Saturday
in this customer's workbook):

* **Slot list** — one `DailyResourceSlot` per row inside the three temp
  blocks: load type ("Relay" / "Relay 1" / "DSD"), destination, doubles
  count, singles count, departure time.
* **Aggregated caps** — sum of doubles / singles per temp:
  `max_doubles_fresh`, `max_singles_fresh`, `max_doubles_frozen`,
  `max_singles_frozen`, `max_doubles_grocery`, `max_singles_grocery`.
* **Combo-eligible stores** — the bare store numbers from the embedded
  "Grocery/Frozen Combo Stores" sub-block (Frozen column area). The
  union across all days is what marks `Location.combo_eligible = True`.

## What the validator checks

After the solve, every route is bucketed by (temp_group, shape) where
shape is `double` if the trailer config has two pup lengths (45+45,
48+40, …) or `single` otherwise. Counts are compared against the
selected `plan_day_of_week`'s caps; any overage produces:

```
WARNING DAILY_CAPACITY_EXCEEDED   Plan needs N {Temp} {shape}(s) on
{DAY}, but the driver schedule has only K scheduled — short (N-K).
```

This is a WARNING, not a VIOLATION — the solver still produces a plan
so the dispatcher can see the over-allocation and decide what to do
(call in extra drivers, defer some shipments, reshape with `reoptimize`).

## Dispatcher edits (UI override)

Aaron asked whether the workbook upload should be supplemented with a
UI editor. The answer is **both**:

* The Driver Schedule workbook upload is the source of truth — re-upload
  to make changes permanent across sessions.
* The "Daily staffing" panel in the UI (left rail, below "Append Orders")
  exposes per-day per-bucket inputs. Edits are session-scoped and
  re-validate the active plan in place when Apply is pressed.
* The `PUT /api/staffing/{session_id}` endpoint accepts a partial-patch
  payload, mutates the bundle, recomputes `Location.combo_eligible` from
  the (possibly modified) combo-store union, and re-runs the validator.

## What the agent should say

* When the user asks "do we have enough drivers?", check the active
  result's exceptions for `DAILY_CAPACITY_EXCEEDED` codes. If present,
  quote the message verbatim (it already names the shortfall amount).
* When the user asks "what's our combo eligibility?", read the
  `combo_eligible_stores` count from the snapshot — say something like
  "34 stores across Sun-Fri are eligible for Frozen+Grocery or
  Fresh+Grocery combos; the current plan merged 24 of them onto 4 combo
  trailers (see `result.considerations` for the breakdown)".
* When the user asks "can I add a driver?" or "can I drop a double?" —
  point them at the **Daily staffing panel** in the UI. Do NOT call any
  tool to mutate staffing from chat; the panel handles it and re-runs
  validation in one click.
