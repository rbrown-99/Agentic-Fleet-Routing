# Jurisdiction rules baseline

Verified: 2026-07-11

This repository contains a sourced planning baseline for federal commercial
vehicle rules and the SLC operating footprint: UT, ID, MT, WY, CO, NV, ND, and
OR. It is not legal advice and does not replace carrier compliance review,
permits, bridge analysis, posted signs, or a pre-trip agency check.

## Source of truth

The machine-readable catalog is
`backend/src/rules/jurisdiction_rules.json`. Its Pydantic contract is
`backend/src/models/jurisdiction.py`; `backend/src/rules/jurisdiction.py` loads
and filters it. Every rule references one or more entries in the catalog's
`sources` object with authority, URL, and access date.

The uploaded Acme workbooks remain separate operational overlays:

* `Max weight and Cube` supplies usable cargo payload and cube by trailer and
  stop count.
* `By State Combo and Weight` supplies Acme's state/config payload and
  access matrix.
* `Store Trailer Restrictions` supplies each site's single, LCV-relay, and
  LCV-DSD acceptance limits.
* `Driver Schedule` supplies daily equipment/driver capacity and combo-store
  eligibility.

Legal gross weight, axle/bridge legality, usable cargo payload, site acceptance,
and daily fleet capacity are different constraints and must not be collapsed
into one number.

## Federal baseline

Current eCFR sources were accessed on 2026-07-11:

* 49 CFR 395.3: property drivers require 10 consecutive hours off before a
  shift; may drive 11 hours in a 14-hour window; need a 30-minute interruption
  after 8 cumulative driving hours; use 60/7 or 70/8 cycle limits; and may reset
  after 34 consecutive hours off. Sleeper splits and adverse-condition/short-
  haul provisions are represented in the catalog but not fully scheduled by
  the current optimizer.
* 23 CFR 658.17: Interstate baseline is 80,000 lb gross, 20,000 lb single axle,
  34,000 lb tandem, and the Federal Bridge Formula. Bridge formula or posted
  limits may be lower; grandfather rights and special permits can differ.
* 23 CFR 658.13: on the National Network, states must allow at least 48-foot
  semitrailers and 28-foot trailers in twin combinations, subject to network
  scope, reasonable access, and grandfather provisions. This is not blanket
  authorization for long-pup LCV combinations.

## State source register

| State | Official sources encoded | Automated today |
| --- | --- | --- |
| UT | UDOT legal dimensions, weight/axle page, highway restrictions | Warns when combined double-trailer length exceeds the 61-foot no-permit limit. Height/width, bridge, lane, construction, weather, curfew, and secondary-highway checks need vehicle/path data. |
| ID | ITD Commercial Vehicle Services and 129,000-pound route guidance | Source/live-check catalog only. Designated route and permit class must be verified. |
| MT | MDT permits and live load/speed restrictions | Acme workbook payload/access rules are enforced. MDT construction, bridge, seasonal, and live load restrictions require pre-trip lookup. |
| WY | WHP trucking and mountain-road pages | WY 22's 60,000-lb limit and Nov 15-Apr 1 trailer prohibition are encoded but cannot fire until route road IDs are available. |
| CO | CDOT Freight permitting | Warns on destination-state doubles/LCVs: LVC permit, designated route, qualifying terminal within 10 miles, and separate overweight permit above 80,000 lb. |
| NV | NDOT current statutes/regulations page | Source/live-check catalog only; current NRS/NAC rule and permit class must be verified. |
| ND | NDDOT current load restrictions and movement maps | Source/live-check catalog only; spring orders, axle groups, route maps, and permits are dynamic. |
| OR | ODOT legal dimensions and permittable weight tables | Static legal/permit values are cataloged. Gross/axle enforcement awaits tractor tare, axle count/spacing, tire ratings, route maps, and permit inventory. |

## Enforcement levels

* `HARD`: authoritative rule that may block only when all required inputs are
  present. A road-specific hard rule does nothing if the route lacks road IDs.
* `PERMIT_REQUIRED`: validator warning when the current data can prove the
  permit condition, such as a Colorado LVC or Utah double over 61 feet.
* `LIVE_CHECK_REQUIRED`: agency page or map must be checked near dispatch time.
* `WARNING` / `INFO`: operational review without a hard block.
* `UNCONFIRMED`: never interpreted as legal or illegal until confirmed.

## Current safety boundary

`Route.states_traversed` currently contains states with delivery stops, not all
states crossed by the road path. The validator can screen the known depot and
delivery states, but production-grade through-state enforcement requires:

1. Road geometry or route sections that identify every transit state and road
   segment.
2. Tractor tare, registered gross weight, axle count/spacing, axle/tire ratings,
   and bridge-formula calculations.
3. Permit inventory and permit conditions tied to tractor/trailer/route/date.
4. Live construction, seasonal/load, weather, chain, bridge-posting, curfew,
   and holiday checks.
5. Named-driver HOS clocks for drive, on-duty, breaks, sleeper splits, 60/70-
   hour cycles, and resets.

Until those inputs exist, the optimizer must not claim that a complete route is
legally certified.

## Refresh procedure

1. Review each source URL in the JSON catalog and record the new access date.
2. Compare eCFR point-in-time text and state agency pages against the prior
   catalog version.
3. Increment `catalog_version` whenever a rule, source, or applicability scope
   changes.
4. Add or update a focused regression test for every numeric or enforcement
   change.
5. Run `pytest tests/test_jurisdiction_catalog.py tests/test_state_restrictions.py`.
6. Run a paired customer benchmark before promoting a new catalog.