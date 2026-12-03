# Distribution-center profiles

Every plan carries `result.dc_context`: the DC profile, its routing session
(if any), equipment summary, reference sources and provisional assumptions.
Results without `dc_context` predate profiles and are Salt Lake City.

## Salt Lake City (SLC, 52-DC) — pilot

The established pilot: SLC reference workbook, Store Trailer Restrictions,
Store Groups, singles and doubles, Boise/Montana relays, the combo-eligible
list switch and the Driver Schedule. Everything in the other grounding docs
describes SLC unless it says otherwise.

## Denver (05-DC) — provisional POC

Data came from Fleet Operations in fleet operating policy. A rule below is confirmed only where
it cites an Acme answer; treat the rest as provisional assumptions and
never present them as confirmed operating policy.

- One routing session per run, detected from the boards: Grocery (GRO + GR50
  cross-dock, which rides with Grocery), Grocery + Frozen, Frozen, Fresh
  (Mix + Milk) or Fresh + Frozen. Frozen can route with Grocery or with
  perishable, and Grocery never rides with Fresh, so a Grocery board and a Fresh board cannot be planned together.
- Fresh plans every Mix board in the run with Milk. The complete Mix board
  (2026-10-01) has two order groups: MIX (produce, perishables, meat, floral)
  and Mix2 (grocery, GMHBC, frozen and Ponca lines for stores that also have
  MIX freight). The Mix2 items are part of the super loads, which ride with
  Fresh as supplied; Acme sent its
  weekly super-load list, which the planner does not use yet. The earlier
  MIX-NIGHT Mix board (the MIX-EARLY file) rides with the complete board and Milk; DEN-R15 still asks about Deli, the repeated EGG lines and LOD. Five
  Mix2 lines repeat lines on the day boards: three PON-XD Ponca lines repeat
  GR50 lines, and Grocery lines for stores 876 and 920 repeat 9/22 Grocery
  board lines. Acme confirmed they are the same freight; both copies are
  planned, one with Grocery and one with Fresh, until it says which dispatch
  carries them. Undated boards ride with the Fresh dispatch.
- Fresh + Frozen runs on the night wave. The Frozen board keeps its dispatch
  date (FRZ-BATCH rides with MIX-NIGHT), every store uses its Fresh (MIX)
  delivery window, and each store's Fresh and Frozen ride as one delivery.
  Operating policy: Frozen uses the Frozen or Grocery window
  unless it rides on a Mix combo, and it may go on straight Frozen, Grocery or
  Mix routes. A night route that carries only Frozen is flagged
  (`NIGHT_FROZEN_ONLY_ROUTE`) because its Frozen window is not checked.
- Day wave departs from 10:00 (Frozen alone from 09:00); Fresh and Fresh +
  Frozen depart from 16:30 and deliver by about 08:00 the next morning. Stop
  times are on the dispatch-day clock: 1440 minutes or more is the next day.
  Grocery and Frozen are routed the day before dispatch, perishable the same
  day.
- Planned departures follow the DC 05 dispatch sequence's dock slots, longest
  routes first. Routes beyond the listed slots leave 15 minutes apart after
  the last slot, four an hour. The sequence
  does not cap drivers.
- Delivery windows come from the Legacy Router Retail Delivery Schedule for the
  session and dispatch weekday. Acme Express accounts 22804, 22805, 22806, 22807,
  22809, 22815 and 22819 receive 08:00 to 16:00; Acme Denver runs Acme Express on a truck that leaves
  around 08:00 with an order selected the day before, which the pilot does not
  plan yet, so the plan uses the session window for them and warns
  (`OUTSIDE_RECEIVING_HOURS`) when a route arrives outside those hours. Stores 803, 804, 812, 1614, 1998, 2714, 2722,
  2919 and 3836 (an R before the number in the legacy router's Routed Trips) take no
  deliveries from 22:00 to 06:00; the
  schedule's windows omit the curfew, so routes keep them and the plan warns
  (`DELIVERY_CURFEW`) when a delivery falls inside it.
- Equipment: 53' tandem singles only. Cube is 1,850 with no stop degradation:
  Acme Denver confirmed it in fleet operating policy and said again in fleet operating policy that
  its routers can only plan to that, because routing higher leaves pallets that
  do not fit on the trailer. Plan setup can plan a run to another cube
  or weight, and a plan above 1,850 says how many routes pass it.
  Freight goes up to 44,000 lb: 43,000 lb when the
  route's first stop is outside Colorado and 40,000 lb when its last stop is 583,
  67, 60, 62, 801, 2004, 824 or 1438 (Acme Denver confirmed in fleet operating policy
  that 824 is held to 40,000 lb as the last stop; the lower cap holds when both apply). The solve plans to these caps
  and the checks report a route over its own (`WEIGHT_OVER_CAPACITY`). A route
  takes at most 5 stops, or 10 when every stop takes only
  Frozen. Reefers are unlimited. Denver has 5
  dry 53' vans a day: the day wave's
  Grocery-only routes get them, the heaviest and longest first (weight times
  miles; Operating policy: "best used on heavier, high mileage routes like
  Wyoming, South Dakota, Nebraska, Farmington, or Cortez"), and night routes
  take none. A route carrying Frozen with Fresh or Milk gets a multi-temp trailer; Denver has 25 a night at the same capacity, and `MULTI_TEMP_TRAILERS_EXCEEDED` blocks a plan that needs more
  until it is changed or accepted. `route.trailer_body` is `dry`, `reefer` or
  `multi_temp`.
- Frozen rides only in the nose of the trailer,
  so on a load shared with Grocery or Mix for several stores the Frozen needs
  return stops in reverse order. The solve does not plan them: it delivers a
  store's Frozen with its other freight. The checks report them as
  `FROZEN_NOSE_RETURN_STOPS` (a warning with return stops or a late return, information when
  only the order changes), with a planning estimate of the miles, hours and cost they add, which is
  not in the route cost or stop count. Operating policy: a
  return stop counts toward the five-stop limit, so a route whose stops plus
  return stops pass it is a violation (`FROZEN_NOSE_STOP_LIMIT`); and a bulkhead
  can be placed only with 22 Frozen pallets or fewer on a trailer, so a load
  with 23 or more must run as a Frozen-only trailer. The solve re-plans a route
  that carries more than 22 Frozen pallets with Grocery or Fresh as its Frozen
  lines on their own Frozen-only trailers and its other lines separately, and
  says so in the plan's notes; one it cannot split cleanly is a violation
  (`FROZEN_BULKHEAD_PALLETS`). Pallets come from the board's Pal column, or the
  cube over 67 where a line has none.
- Planned departures: the latest is 01:00 and some low-mile metro routes leave
  as late as 05:00, which Acme try to limit; there is no limit on trailers
  a night. The plan's notes count the
  routes after 01:00, and a route after 05:00 is a warning
  (`DEPARTURE_AFTER_LATEST`). RTX stores are planned like any other store.
- Every Denver delivery is planned inside 11 hours of driving and 14 on duty; a
  route may run past them only on the way home, laying over after its final
  delivery.
- Stores that always lay over: 60, 62,
  64, 67, 581, 583, 801, 824, 1438, 1554, 1892 and 2004. A route that serves any
  of them lays over once, after its last delivery, even when the whole tour fits
  the hours (a listed store is not moved last, and two listed stores on one
  route take one layover); it is reported as an information note
  `LAYOVER_AFTER_DELIVERY` (a warning only when the hours also force it) and is
  not re-planned for a same-day return. The list is the same every day. A run
  may replace the list in Plan setup (`layover_stores` on `/api/parse`; the word
  `none` for no stores); the plan's notes say which list applied. Denver has no
  relay lanes, so a Denver route that ends in Montana is read like any other: it
  lays over after its last delivery when the hours run out and never waits on a
  Butte relay turn.
- Stores Denver does not run: 683 (Farmington NM) and 2563 (Chadron NE) are closed, the
  two Billings MT stores, 4025 and 4041, belong to SLC, "all listed Colorado
  stores are closed" (the 21 Colorado stores in the legacy router's delivery schedule
  that the store list does not have: 17, 137, 139, 344, 835, 862, 881, 1038,
  1634, 1721, 1792, 2520, 2895, 2915, 3723, 4603P, 4604P, 4613, 4614, 4615C and
  9844), and store 1998 closes in fleet operating policy. A board line for one is
  skipped, held out on the Order board with the reason, and the plan's notes
  name each store, how many lines and how much freight is not on the plan; 1998
  is skipped from its closing date. Cheyenne store 2469 is also only in the
  delivery schedule, nobody has said it is closed, and it is still planned with
  the note "Not on the DC store list, located from the delivery schedule". A
  store in neither file has its order lines skipped with a different note.
- Stores with only GR50 cross-dock freight: the legacy router's routed Grocery files for 10/23 and 10/29 give a stop to every store
  that has regular Grocery freight, with its GR50 cross-dock lines on the same
  stop, and none to the seven stores a day whose only Grocery lines are GR50
  cross-dock (167 and 557 cube); the smallest Grocery stop in its four Grocery
  files is 81 cube. A run holds those lines out of the plan, the plan's notes
  name each store and the freight left off, and the Order board lists the lines
  as Cross-dock freight only. A cross-dock line at a store that has other Grocery
  freight rides on that store's stop. Acme Denver confirmed the lines wait for
  the store's next Grocery delivery, whatever the store or the size of the order, and
  that the notes and the Order board are enough for its team. Plan setup
  (`crossdock_only_stores=plan` on parse) plans the stores instead, each with a stop
  of its own, which on those two days added 8 to 10 stops and about 9% to the
  Grocery plan's cost. Compare with Legacy Router prices both sides again on the stores
  they share.
- Filling trucks:
  Legacy Router fills far routes with parts of nearby stores, and any store near a
  far route may be split to fill it, with each piece more than 70 cube. The
  solve plans each temperature group with large stores whole and again with
  each offered in two pieces of whole order lines, and keeps the plan with
  fewer stops that miss a window, then the cheaper; pieces that share a truck
  are one delivery. A store split this way is `STORE_SPLIT_ACROSS_ROUTES`
  (information) with reason `fills_routes`. The Thorough search keeps the
  cheapest plan: Acme Denver said the lowest cost routing solution wins
  as long as the other rules hold, with no allowance for fewer routes of 400
  miles or more, and that the cost of the whole routing session decides, not
  any one route's.
- Topping off trucks:
  once the solve has made its routes, each route in turn is tried as one to
  drop (`solver/far_route_topoff.py`). Its
  stores go, whole or in pieces, onto the room other routes have left, and
  freight of a store another route already carries joins that stop. A piece is
  cut by whole commodity orders first and then at any size, each more than 70
  cube, and a store may end on two routes at most. The
  solver then
  re-plans each route that gained freight, and the change is kept only when it
  costs less, no stop misses a window it met before, no more routes lay over, no
  route carries more Frozen with other freight than a bulkhead holds, no more
  routes carry Frozen with Fresh than the 25 multi-temp trailers a night allow (a
  plan already over them is not made worse), and no
  violation or store pair rule is new. A store a pair rule names keeps its
  route. The stores it splits are `STORE_SPLIT_ACROSS_ROUTES` with reason
  `fills_routes`, and the plan's notes say how many routes it dropped and what
  that saved. On the five like-for-like 10/23 and 10/29 sessions it takes the
  pilot's 152 routes to 139 (Legacy Router: 131) and closes 82% of the $21,255 gap
  (Thorough: 86%), offline. `FAR_ROUTE_TOP_OFF=false` turns it off. The pilot
  adds no layover route to save a truck; DEN-R18 asks how Denver wants
  layovers chosen by area.
- Store 1892 is never on a route with 2004, 1438 or 824, held as a store pair rule. Routers put 64 and 67 with 60
  or 62, 583 with 1554 or 581, 1892 with 801, and 2004, 1438 and 824 with each
  other and 801 to save a layover night; the pilot does not force those pairs or
  count the night when it chooses routes. In the Routed Trips workbook the Copilot
  Checks column reads Layover (a plain note, not a warning) for a route that lays
  over only because of the list.
- Open co-mingling within the session. No relays, doubles, satellite yards,
  Store Groups or store trailer restrictions. Colorado's 85,000 lb gross limit
  off interstates is not applied on its own: the
  freight weights above are the ones Acme gave in fleet operating policy, and axle and
  bridge weights are not checked.
- 60 minutes per delivery, and 20 minutes for a second
  delivery to a store another route of the plan also serves; 11 hours driving /
  14 hours on duty. A layover after the last delivery is allowed; a route that
  cannot finish its deliveries inside hours must be split or re-sequenced.
- Cost: $2.99 per driving minute, $2.27 per stop minute ($136.20 for a
  60-minute delivery, $45.40 for a 20-minute second delivery) and $199.29 per truck start (one per route, confirmed
  2026-09-24). Waiting and layover time are not charged; layover hours
  confirmed 2026-09-24. Route building weighs a layover estimate that is never
  part of route cost (see "Layover estimate" in `routing_rules.md`).
