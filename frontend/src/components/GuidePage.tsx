import { useLayoutEffect, useRef } from 'react';
import { isAcmeMode, scrubContainerDom } from '../utils/brandMode';

export default function GuidePage() {
  const pageRef = useRef<HTMLDivElement>(null);
  const acme = isAcmeMode();
  useLayoutEffect(() => {
    scrubContainerDom(pageRef.current, acme);
  });

  return (
    <div ref={pageRef} className="page">
      <header className="page-hero">
        <h1>User guide</h1>
        <p>
          How to plan a routing day for Salt Lake City or Denver: what to
          upload, how a run works, what the results mean, and where to answer
          the pilot's open questions.
        </p>
      </header>

      {/* Purpose ─────────────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>What this tool is for</h2>
        <p>
          The Acme Routing Copilot turns a routing day's order boards into
          a costed, validated truck plan for one distribution center at a time.
          Pick the DC first; its reference data, equipment, rules and rates come
          with it.
        </p>
        <ul className="bullet-list">
          <li>
            <strong>Salt Lake City (52-DC · Pilot).</strong> Stores across UT,
            ID, WY, MT, CO, NV, ND and OR (Acme and Acme Fresh banners).
            Singles and doubles, Boise Valley and Montana relays, Store Groups
            and per-store trailer restrictions.
          </li>
          <li>
            <strong>Denver (05-DC · POC).</strong> 119 stores from the Denver
            store list. 53' singles only (dry van, reefer, or multi-temp when
            Frozen rides with Fresh), planned one routing session at a time.
          </li>
        </ul>
        <p>Every plan weighs the constraints a dispatcher would:</p>
        <ul className="bullet-list">
          <li><strong>Capacity.</strong> Weight, cube and stop limits for each trailer. At SLC, usable cube drops as stops increase; Denver's 53' carries 1,850 cube with no stop degradation (the cube Acme confirmed and its routers plan to; a run can plan another in Plan setup), up to 44,000 lb (43,000 lb when the first stop is outside Colorado, 40,000 lb when the last stop is 583, 67, 60, 62, 801, 2004, 824 or 1438), and makes at most 5 stops, or 10 when every stop takes only Frozen.</li>
          <li><strong>Commodity mixing.</strong> Open co-mingling is the pilot default: commodities in one plan may share a trailer. At SLC you can apply the store-specific combo list instead; in either SLC mode store mail and Grocery Distributor never share a single trailer with Frozen, while on a set of doubles they may ride in one trailer with Frozen in the other. At SLC a trailer&apos;s Frozen store is its last stop: the plan reorders a route to meet that where the windows and hours allow, puts a second Frozen store on the other trailer of a set, and warns where it cannot. Open planning does not certify a thermal layout; dispatch still owns loading and temperature setpoints.</li>
          <li><strong>Hours of service.</strong> 11 hours driving and 14 hours on duty, including 30 minutes per stop at SLC and 60 minutes per delivery at Denver (20 minutes for a second delivery to a store another route of the plan also serves: Acme Denver, November 13, D12). A driver may lay over only after the final delivery, with all product delivered first.</li>
          <li><strong>Delivery windows.</strong> Each store's receiving hours and curfews. Denver windows come from the Legacy Router Retail Delivery Schedule for the session and dispatch weekday.</li>
          <li><strong>State and road rules.</strong> Legal gross limits and configuration-specific payload caps are tracked separately, and an unlisted state and trailer combination is not assumed legal. Federal HOS, Interstate/National Network rules and official state sources are versioned in the backend.</li>
          <li><strong>Truck distances.</strong> Azure Maps truck routing with live traffic (the <em>Azure Live Traffic</em> pill in the header). Strict mode fails rather than fall back to straight-line distances.</li>
        </ul>
        <p className="callout">
          The output is a set of routes, a cost figure, and a ranked list of
          exceptions for any rule the plan had to bend. A plan stays a draft
          until its release checks pass, and a person still owns the final
          dispatch decision.
        </p>
      </section>

      {/* DC comparison ──────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>Choose a distribution center</h2>
        <p>
          The <strong>Distribution center</strong> picker at the top of
          Plan setup sets the DC for the run. The rail then shows only the
          inputs and settings that DC uses.
        </p>
        <table className="schema-table">
          <thead><tr><th><span className="sr-only">Topic</span></th><th>Salt Lake City · 52-DC</th><th>Denver · 05-DC</th></tr></thead>
          <tbody>
            <tr><td><strong>Program</strong></td><td>Pilot</td><td>POC</td></tr>
            <tr><td><strong>Default reference data</strong></td><td>SLC reference + trailer restrictions: Restrictions &amp; Locations (2026-03-02), Store Trailer Restrictions (2026-06-05) and Store Groups (2026-09-24)</td><td>Denver store list + delivery windows: 119 stores, Legacy Router delivery windows by session and weekday, and the DC 05 dispatch sequence (2026-09-23)</td></tr>
            <tr><td><strong>One run plans</strong></td><td>The routing day's boards</td><td>One routing session (see Input documents)</td></tr>
            <tr><td><strong>Equipment</strong></td><td>Singles and doubles from the SLC cube chart</td><td>53' singles: dry van, reefer, or multi-temp when Frozen rides with Fresh; 5 dry vans a day on the day wave; 25 multi-temp a night; 5 stops, or 10 on a Frozen-only route</td></tr>
            <tr><td><strong>Staffing</strong></td><td>Driver Schedule upload or best-case staffing; Daily staffing panel</td><td>The DC 05 dispatch sequence sets departure slots and does not cap routes; routes past its last slot leave 15 minutes apart</td></tr>
            <tr><td><strong>Commodity mixing</strong></td><td>Open co-mingling, or the store-specific combo list</td><td>Open co-mingling within the session</td></tr>
            <tr><td><strong>Relays and doubles</strong></td><td>Boise Valley and Montana relays; direct doubles for Store Groups areas</td><td>None</td></tr>
            <tr><td><strong>Layover</strong></td><td colSpan={2}>After the final delivery, at both DCs. Layover hours are not charged; route building weighs an estimated $200 hotel plus meals so it doesn't lay a route over when a same-day plan is cheaper. The estimate is not in the plan total. At Denver, a route that serves one of the twelve stores Acme Denver says always lay over is a layover route even when the whole trip fits the hours (see Denver reference data).</td></tr>
            <tr><td><strong>Rate card</strong></td><td>$3.20 per driving minute, $1.84 per non-driving minute, $477 per trip (SLC rate card, Acme 2026-09-24)</td><td>$2.99 per driving minute, $2.27 per stop minute, $199.29 per truck start</td></tr>
          </tbody>
        </table>
      </section>

      {/* Inputs ──────────────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>Input documents</h2>
        <p>
          The tool reads XLSX workbooks in the Acme format. Sheet and
          column sniffing routes each file to the right parser whatever its
          name. Use the current operating documents supplied by the dispatch
          team for every run.
        </p>

        <h3>1 · Routable Order Board (XLSX) · both DCs</h3>
        <p>
          Required. Upload one or several boards; they are merged and
          deduplicated by reference id. The orders sheet is found by column
          shape, so its name doesn't matter. At Denver, upload the boards of
          one routing session at a time; boards that don't form one session are
          rejected, not mixed. Key columns:
        </p>
        <p>
          At SLC, the <strong>Routing day</strong> tile can force Fresh, Frozen
          or Grocery, select the store delivery day, upload Store Delivery Days
          (2026-09-24), leave out stores not due, or keep named stores for rush
          deliveries. SLC route numbers use the delivery-day digit, commodity
          digit and route order; a set of doubles takes two numbers, the lead
          trailer's and the pup's, so WMS gets each trailer's stores.
        </p>
        <table className="schema-table">
          <thead><tr><th>Column</th><th>Type</th><th>Description</th></tr></thead>
          <tbody>
            <tr><td><code>Destination</code></td><td>string</td><td>Store number. It must match a store in the DC's reference data.</td></tr>
            <tr><td><code>Commodity</code></td><td>string</td><td>SLC codes such as MEA · PER · EGGS · FLO · PRO · GM/HBC · GRO · FRZ Meat · MAIL, with MEL as Fresh and TRKY as Frozen. A code the pilot does not know stops an SLC run after Parse until a router names its group: Fresh (cooler 34 to 38 F), Frozen or Grocery (dry). Denver adds VAR (GMHBC), PON (Ponca), SAL and LUS as dry, MLK and EGG as fresh, and KEH and UTZ as refrigerated cross dock items on fresh loads. Any other unknown code is planned at Denver as Fresh (cooler 34 to 38 F), with a warning.</td></tr>
            <tr><td><code>Weight</code></td><td>number</td><td>Pounds. Comma-formatted values like <code>3,178</code> are handled.</td></tr>
            <tr><td><code>Cubes</code></td><td>number</td><td>Cubic feet.</td></tr>
            <tr><td><code>Cases</code></td><td>integer</td><td>Case count (informational).</td></tr>
            <tr><td><code>Reference ID</code></td><td>string</td><td>Order key. The parser suffixes the row index so rows that share a Reference ID don't collide.</td></tr>
            <tr><td><code>Order Group</code></td><td>code</td><td>Encodes the delivery date the plan uses, for example <code>FRE0224</code>.</td></tr>
            <tr><td>(others)</td><td>—</td><td>Source, Order Code, Cross-Dock For, Earliest/Latest Delivery, Pal, Comments, Dest Desc, Packet Code, District, State. Kept for traceability.</td></tr>
          </tbody>
        </table>

        <h3>2 · SLC reference data (XLSX)</h3>
        <p>
          The default <strong>SLC reference + trailer restrictions</strong>{' '}
          package is used unless you turn it off and upload revised workbooks.
          <strong> Restrictions &amp; Locations</strong> is a multi-sheet workbook:
        </p>
        <table className="schema-table">
          <thead><tr><th>Sheet</th><th>Purpose</th></tr></thead>
          <tbody>
            <tr><td><code>Locations</code></td><td>Every store, DC and backhaul stop with code, name, type, address, city, state, lat / lon, curfew window, district, zone and the "is enabled for site" flag.</td></tr>
            <tr><td><code>Max weight and Cube</code></td><td>Trailer-type table: total weight, lead weight, pup weight and the cube-by-stops curve for every configuration in the fleet.</td></tr>
            <tr><td><code>By State Combo and Weight</code></td><td>Configuration-specific cargo payload and network-access rules. A row may carry both a weight cap and a "within 2 miles of interstate" condition; both are enforced or surfaced.</td></tr>
            <tr><td><code>Trailer Compat</code> (optional)</td><td>Bulkhead trailer to temperature-zone mapping. Read, but combo behavior comes from the Driver Schedule's combo-store list.</td></tr>
          </tbody>
        </table>
        <p>
          <strong>Store Trailer Restrictions</strong> sets per-store length caps.
          The plan never keeps or right-sizes to a trailer longer than any
          stop's cap, and a trailer that doesn't fit raises a{' '}
          <code>STORE_TRAILER_LENGTH</code> violation.
        </p>
        <table className="schema-table">
          <thead><tr><th>Column</th><th>Description</th></tr></thead>
          <tbody>
            <tr><td><code>Store</code></td><td>Store number (matches the board's Destination).</td></tr>
            <tr><td><code>State</code></td><td>Used to cross-reference road-restriction rules.</td></tr>
            <tr><td><code>Max Single Trailer Length</code></td><td>Longest single trailer the store can accept (typically <code>53'</code>).</td></tr>
            <tr><td><code>Max LCV Trailer Length Relay</code></td><td>Longest LCV / combo allowed on a multi-stop relay. <code>N/A</code> means no LCVs at this store.</td></tr>
            <tr><td><code>Max LCV Trailer Length DSD</code></td><td>Longest LCV on a single-stop direct-store delivery. Often equal to the relay value; some MT sites cap DSD at 76' even though relay is 80'.</td></tr>
          </tbody>
        </table>
        <p>
          <strong>Store Groups</strong> says which stores are eligible for the
          Boise Valley and Montana relays, which stay direct from SLC, and which
          areas can take direct doubles. The packaged policy (2026-09-24) adds
          stores 22901 and 22909 to the Boise relay list. Eligibility doesn't
          supply relay turns or drivers, and a store missing from the list stays
          direct from SLC and is flagged for confirmation.
        </p>
        <p>
          Stores 22901, 22909 and 22940 ride only on relay loads and take a
          Boise turn first. When no turn is left for one, the plan moves it
          onto a Boise relay load and, if that load is full, moves another
          store off the relay onto the store&apos;s old route, which runs
          direct from SLC (Acme 10/1). If no relay load can take it, the
          plan can&apos;t be released until a turn is added in Daily staffing.
        </p>
        <p>
          <strong>Driver Schedule</strong> has one sheet per weekday with side-by-side
          Fresh, Frozen and Grocery blocks (Load Type, Store / # of Relays,
          Double, Single, Departure Time). It supplies:
        </p>
        <ul className="bullet-list">
          <li><strong>Departure capacity</strong> per block for the routing day. The validator raises <code>DAILY_CAPACITY_EXCEEDED</code> when the plan needs more departures than the schedule provides.</li>
          <li><strong>Grocery/Frozen Combo Stores</strong>, the stores eligible for mixed trailers when the store-specific combo list is applied.</li>
        </ul>
        <p>
          Without an upload, <strong>Use best-case staffing</strong> starts from
          Acme&apos; best-case driver resources (received 9/25, revised
          9/30): relay turns and area doubles drivers for the run&apos;s delivery
          day and commodity, if all drivers are available. Each workbook tab is
          a routing day, so a Monday delivery uses the Sunday Routing tab. Every
          known store stays combo-eligible
          and departure waves are not capped. Without a delivery day and
          commodity, the counts stay simulated. Local drivers, who deliver the
          stores close to the DC, are named and not counted as a limit, and
          Thursday Grocery starts with the 1 Elko driver the revised workbook
          left out during temporary leave; the
          upload message names it. Edit Daily staffing when the
          day&apos;s drivers differ.
        </p>

        <h3>3 · Denver reference data and routing sessions</h3>
        <p>
          The default <strong>Denver store list + delivery windows</strong>{' '}
          package holds the 119-store list with coordinates, the Legacy Router Retail
          Delivery Schedule windows by session and weekday, and the DC 05
          dispatch sequence of planned departure slots. Upload a revised
          reference workbook to override a part. Each run plans one session:
        </p>
        <table className="schema-table">
          <thead><tr><th>Session</th><th>Boards</th><th>Dispatch</th></tr></thead>
          <tbody>
            <tr><td><strong>Grocery</strong></td><td>GRO + GR50 cross-dock</td><td>Day wave · departs from 10:00</td></tr>
            <tr><td><strong>Grocery + Frozen</strong></td><td>GRO + GR50 + Frozen</td><td>Day wave · departs from 10:00</td></tr>
            <tr><td><strong>Frozen</strong></td><td>Frozen</td><td>Day wave · departs from 09:00</td></tr>
            <tr><td><strong>Fresh</strong></td><td>Mix + Milk</td><td>Night wave · departs 16:30, delivers by 08:00 the next day</td></tr>
            <tr><td><strong>Fresh + Frozen</strong></td><td>Mix + Milk + Frozen</td><td>Night wave · departs 16:30, delivers by 08:00 the next day</td></tr>
          </tbody>
        </table>
        <ul className="bullet-list">
          <li>Fresh plans every Mix board in the run with Milk. On the complete Mix board, group MIX carries produce, perishables, meat and floral; group Mix2 (grocery, GMHBC, frozen and Ponca for stores that also have MIX freight) is part of the super loads, which ride with Fresh as supplied (Acme 10/7).</li>
          <li>Frozen may ride with Grocery or with Fresh, and Grocery never rides with Fresh (Acme 10/1). On a Fresh + Frozen run the Frozen board keeps its dispatch-day date, so FRZ-BATCH rides with MIX-NIGHT, and every store uses its Fresh window: Frozen riding with Fresh takes the Mix window, while Frozen on its own keeps its Frozen window, so a night route that carries only Frozen is flagged (Acme 10/7).</li>
          <li>Undated boards (Milk and the complete Mix board) ride with the Fresh dispatch; a filename date without a year, such as 9.22, is read as the nearest such date to the upload.</li>
          <li>Reefers are unlimited and may carry Grocery. Denver has 5 dry 53' vans a day: they go to the day wave's Grocery-only routes, the heaviest and longest first (weight times miles, Acme 10/22), and night routes take none. A route carrying Frozen with Fresh or Milk runs a multi-temp trailer; Denver has 25 a night at the same capacity, and a plan that needs more is flagged (Acme 10/7).</li>
          <li>Planned departures use the dispatch sequence&apos;s dock slots, keeping long/non-metro routes at or before 01:00 and allowing up to 05:00 only for low-mile Colorado metro routes up to 150 round-trip miles: the plan counts its routes after 01:00 and warns if a long route passes 01:00 or any route passes 05:00. There is no limit on how many trailers a night can have, and RTX stores are planned like any other store.</li>
          <li>Acme Express accounts 22804, 22805, 22806, 22807, 22809, 22815 and 22819 run on dedicated morning 26&apos; (700-cube) refrigerated truck(s) departing around 08:00 Monday through Friday inside the December 1, 2026 delivery schedule windows, while Friday/Saturday Mix2 Acme Express orders hold for Monday delivery.</li>
          <li>Stores 803, 804, 812, 1614, 1998, 2714, 2722, 2919 and 3836 (an R before the number in Legacy Router) take no deliveries from 22:00 to 06:00 (Acme 10/8 and 11/19). The engine solve plans those nine stores to arrive by 21:00 so unloading finishes before 22:00, while manual router edits after the solve remain allowed and show a Delivery curfew warning if inside the curfew.</li>
          <li>Colorado's 85,000 lb gross limit off interstates is not applied on its own: Acme gave the freight weights to plan to in fleet operating policy (44,000 lb, 43,000 lb from outside Colorado, 40,000 lb to eight stores), and axle and bridge weights are not checked.</li>
          <li>Stores within 120 miles of the DC are not added to long-haul routes.</li>
          <li>
            <strong>Stores Denver does not deliver</strong>: a board line for a closed store or
            another DC&apos;s store is left off the plan, held out on the Order board with its reason, and the plan&apos;s notes name
            each store, how many lines and how much freight is not on the plan. The stores are the 21 Colorado stores in Legacy Router&apos;s
            delivery schedule that are not on the store list (&quot;all listed Colorado stores are closed&quot;), 683, Cheyenne 2469 and 2563 (closed) and the two
            Billings stores 4025 and 4041 (SLC&apos;s); store 1998 is skipped from its closing in fleet operating policy, while 4613P, 4614P and 4615P continue to deliver.
          </li>
          <li>
            <strong>Filling trucks</strong>: Legacy Router fills far routes with parts of nearby stores,
            and any store near a far route may be split to fill it, with each piece more than 70 cube. The plan is built twice,
            with large stores whole and with each offered in two pieces of whole order lines, and the plan with fewer stops that miss a window
            is kept, then the cheaper one, so a store is split only when it pays. A store split between routes is named in the plan&apos;s notes. The Thorough search
            keeps the cheapest plan: Acme said the lowest cost routing solution wins as long as the other rules hold, with no allowance
            for fewer routes of 400 miles or more, and that the cost of the whole routing session decides, not any one route&apos;s. Once the routes are made, a top-off step
            tries each one as a route to drop: its stores go, whole or in pieces, onto the room other routes have left (whole commodity orders first,
            then a line cut at any size, each piece more than 70 cube, a store on two routes at most: Acme Denver, November 13, D12), and the change is kept only when the solver re-plans every
            route that gained freight and the plan costs less with no more late stops, no more routes that lay over and no new violation. The plan&apos;s
            notes say how many routes it dropped; <code>FAR_ROUTE_TOP_OFF=false</code> turns it off. The pilot adds no layover route to save a truck; D18 asks
            how Denver wants layovers chosen by area.
          </li>
          <li>
            <strong>Frozen on a shared trailer</strong>: a bulkhead can be placed only
            with 22 Frozen pallets or fewer, so a route with 23 or more runs its Frozen on its own Frozen-only trailer. Frozen-nose return
            stops that deliver without forcing a layover are permitted (flagged as a warning above 5 visits for router review), while return
            stops that would force an unintended layover split Frozen onto another route or raise a violation.
          </li>
          <li>
            <strong>Store 1892 and layover pairs</strong>: store 1892 is
            never planned on a route with 2004, 1438 or 824, and listed layover pairs (64 and 67 with 60 or 62, 583 with 1554 or 581,
            1892 with 801, and 2004, 1438 and 824 with each other and 801) are consolidated onto one route whenever both orders fit one
            53&apos; trailer without adding a route.
          </li>
          <li>
            <strong>Stores that always lay over</strong>: 60, 62, 64, 67, 581, 583, 801, 824, 1438, 1554, 1892 and 2004.
            A route that serves any of them is planned as a layover after its last delivery, with all product delivered first, even when the whole trip fits 11 hours of driving and 14 on duty.
            The route&apos;s note names the store and gives the layover estimate, and the pilot does not try to re-plan the route to return the same day. A delivery that falls outside those hours is still not allowed.
            In the Routed Trips workbook the Copilot Checks column reads <em>Layover</em> for such a route, as a plain note and not a warning (D23).
            Acme Denver confirmed that a route with two listed stores takes one layover, that the layover falls after the last delivery (a listed store is not moved last) and that the list is the same every day.
            To change the list for one run, type store numbers in <em>Stores that always lay over</em> in Plan setup before <em>Parse + Optimize</em>: separate them with commas, spaces or line breaks, and leave the box empty for none.
            <em>Use the standing list</em> brings Acme&apos; list back. The standing list itself is kept by us, so to change it for every run, say so on the Questions tab (D21).
          </li>
          <li>
            <strong>Stores with only GR50 cross-dock freight</strong>: Legacy Router&apos;s routed Grocery files give a stop to every store that has regular Grocery freight,
            with its GR50 cross-dock lines on the same stop, and none to the stores whose only Grocery lines are GR50 cross-dock (seven a day on 10/23 and 10/29, 167 and 557 cube).
            A run holds those lines out of the plan, names each store and the freight left off in the plan&apos;s notes, and lists the lines on the Order board as <em>Cross-dock freight only</em>.
            In Plan setup, switching on <em>Plan stores whose only Grocery freight is GR50 cross-dock</em> plans them instead, each with a stop of its own, which on 10/23 and 10/29 added 8 to 10 stops and about 9% to the Grocery plan&apos;s cost.
            Compare with Legacy Router prices both sides on the stores they share, so a run that plans them still compares fairly. Acme Denver confirmed that these lines wait for the store&apos;s next Grocery delivery, whatever the store or the size of the order.
          </li>
        </ul>
      </section>

      {/* Workflow ────────────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>Operating workflow</h2>

        <h3>Build a plan</h3>
        <p>
          Plan setup groups the steps the way the home page shows them: <strong>Orders</strong> (steps 1 and 2),
          {' '}<strong>Confirm assumptions</strong> (steps 3 to 6) and <strong>Optimize</strong> (step 7). <strong>Review</strong> follows
          on the plan screens. The steps and their wording are the same for both DCs; only the details change. The distribution
          center you last picked is remembered on this browser. The pill at the right of
          the header says what the app can do: <strong>Ready to plan</strong> once the server answers, <strong>Optimizing</strong> while a plan
          is built, then the number of routes loaded. <strong>Offline</strong> means the server is not answering, and the page keeps retrying.
        </p>
        <ol className="numbered-list">
          <li>In <strong>Plan setup</strong>, choose the distribution center: <strong>52-DC · Pilot</strong> for Salt Lake City or <strong>05-DC · POC</strong> for Denver.</li>
          <li>Drop the <strong>Routable Order Board(s)</strong>. For Denver, the <em>Upload one session at a time</em> note lists which boards form each session.</li>
          <li>Keep the DC's default reference data, or upload a revised workbook.</li>
          <li>SLC: keep <strong>Use best-case staffing</strong> or upload the Driver Schedule for the routing day. Denver shows <strong>Run settings</strong> instead, because the dispatch sequence sets departure slots, and <strong>Stores that always lay over</strong>, which holds the stores Acme Denver named (change it only when a run needs a different list), and <strong>Cross-dock freight only</strong>, which holds out GR50 lines at stores with no other Grocery freight (switch it on to plan them).</li>
          <li>SLC: leave <strong>Apply combo-eligible list</strong> off for open co-mingling (the pilot default), or turn it on so only listed stores get mixed trailers (Grocery with Frozen, or Grocery with Fresh; Fresh and Frozen never share). Either way, store mail and Grocery Distributor ride with Fresh or Grocery, never with Frozen. Denver co-mingles within the session. The mode is recorded with the run.</li>
          <li>Review <strong>Cost &amp; driver settings</strong>. The rates default to the DC's card; override them for a what-if run.</li>
          <li>Click <strong>Parse + Optimize</strong>. The progress view follows parsing and the background job with elapsed time; larger boards take longer. Every plan is searched several times, each a little differently, and the best is kept (eight times at Salt Lake City, four at Denver); the band under the summary cards shows each search's routes, cost and violations, and which one was kept. Moving or removing orders, adding orders and a staffing save that re-plans run in the background with the same search, so a re-plan can take as long as Parse + Optimize and keeps the best plan.</li>
          <li>SLC: if a board carries a commodity code the pilot does not know, the run stops after parsing and shows <strong>Name the commodity group</strong>. Each code appears with its line count, weight and cube; choose Fresh (cooler 34 to 38 F), Frozen or Grocery (dry) for every one, then press the button again to plan the parsed boards with your choices. Nothing is planned until each code is named, and a choice is kept with the run for later re-plans and added orders. Denver does not stop: it plans an unknown code as Fresh and warns.</li>
        </ol>

        <h3>Ask the Routing Copilot</h3>
        <p>
          After a run, the chat panel explains or changes the plan without
          re-uploading. The copilot runs on GPT-6.1 Terra (GPT-6 Luna and then
          GPT-5.6 Terra are the approved rollbacks) and answers from the plan's snapshot when it can.
          Otherwise it uses 16 routing tools: optimize, reoptimize, validate,
          explain, compare, delay impact, capacity sensitivity, paired routes,
          relays, stop moves, staffing, combo-eligible stores, the manifest
          JSON, purchase orders and saved runs. A what-if re-solve repeats the
          plan's own search (the same starts), so it takes a minute or two on a full
          board; the panel says what the copilot is doing and for how long, and
          the answer arrives when it is done. Open a route to ask about just
          that route from its detail panel. Examples:
        </p>
        <ul className="bullet-list">
          <li>"Explain my busiest route"</li>
          <li>"Which routes need action before release, and why?"</li>
          <li>"Which routes use a dry 53'?"</li>
          <li>"Drop a 45-45 — what changes?"</li>
          <li>"Take store 130 out and re-plan the rest"</li>
          <li>"Plan relays for the Montana lane"</li>
          <li>"Why is R02 flagged STORE_TRAILER_LENGTH?"</li>
          <li>"Do we have enough drivers for Sunday?"</li>
        </ul>

        <h3>Change a plan without re-uploading</h3>
        <ul className="bullet-list">
          <li>
            <strong>What would save a route?</strong> (Plan tools, both DCs) solves a copy of the finished plan again, with one
            rule relaxed at a time, and ranks what helps. Nothing in your plan changes: it is a list of questions to ask,
            not a set of changes. Every check is one standard-search solve, so it takes a few minutes and the finished
            checks appear as it goes. At SLC it tries one more direct-doubles driver in an area whose drivers are all used,
            one more relay turn on a lane whose recommended turns are not covered, a driver of any area taking any set,
            and the pairs of areas the plan would mix once that rule is set aside (with and without an extra driver; a pair
            you already let share a set in Daily staffing is left out); at
            both DCs it tries store windows 60 minutes wider. A check that removes a route, saves money or clears a
            finding gets its own card with the change in routes, cost and findings; the rest are folded under
            <em> Made no difference</em>. A check that depends on an answer from Acme (the area rule, Q07) links to
            that question. Each check is one standard search, so when your plan came from the thorough search and is already
            better than that starting point, the panel says so, and each card says whether the check <em>beats your plan</em> or
            <em> does not beat your plan yet</em>, with the check&apos;s own routes and cost beside your plan&apos;s. Confirm a saving
            with a re-optimize before acting on it, and note that the checks start from the plan&apos;s inputs, so manual route
            edits are not carried into them.
          </li>
          <li>
            <strong>Plan history</strong> (Plan tools, both DCs) lists each step that shaped the plan, newest first: the first
            solve, every re-solve and what-if, each stop move or reorder, paired-driver marking, relay planning, staffing save,
            appended order board, over-rating approval, accepted finding and download. Each shows a plain sentence, the time,
            the plan&apos;s routes, miles and cost after it, and what that step changed (green when lower, red when higher). It
            is read-only, lasts as long as the session, and holds ids and numbers, not order lines or anything you typed. It
            reads again whenever the plan changes; press <em>Refresh</em> after a download, which does not change the plan.
          </li>
          <li>
            <strong>Compare with Legacy Router</strong> (Plan tools, both DCs) sets the routing Legacy Router produced for this board
            against your plan. At Salt Lake City choose the Routed Order Summary (.xlsx) and press <em>Compare</em>. You get
            the routes and trailers by area, the loads that break a limit the plan enforces (each with the question that
            decides it), the stores each side splits, the loads that match a plan route store for store, a check that both
            carry the same freight, and both plans&apos; miles measured the same way: each load as a shortest round trip from
            the DC on the plan&apos;s own road matrix. At Salt Lake City the panel leads with the total cost, as Acme SLC asked
            (Q23): Legacy Router&apos;s loads priced the way the plan is, on its own rate card (drive minutes on the road matrix, the
            minutes at each stop and the charge for each route number), beside the plan&apos;s total cost. The panel says how each
            load was priced, including a relay, and says so when the plan was not made with the per-minute rate card and the
            loads cannot be priced. At Salt Lake City the readout also names the drivers the plan was
            made with and, for any count that is still the best case, says to enter that day&apos;s drivers in Daily staffing
            and re-plan, because Acme asked for a past day to be judged against the drivers it actually had. At Denver
            choose Legacy Router&apos;s routed file for each batch of the
            session (the Grocery, Mix and Frozen CSVs or Routed Order Detail workbooks: one file for each batch, not both
            layouts of the same batch) and press
            <em> Compare</em>; you also get how full each side&apos;s trucks are (routes by how full they are, and how many of
            Legacy Router&apos;s carry more than the plan&apos;s cube limit), both plans&apos; cost on one basis at Denver&apos;s rates split into
            truck starts, driving and stops, and the routes by round-trip length, which shows where the difference is.
            Nothing in your plan changes and the file is not kept. Neither layout has miles or a cost of its own, so Legacy Router&apos;s
            reported figures cannot be checked here and its loads are priced as the plan is (Acme SLC chose the total cost
            in Q23; D12 asks Denver which yardstick it wants); the Routed Trips summary that has miles is not read.
          </li>
          <li>
            <strong>Take a store out</strong> (Plan tools, both DCs) leaves one or more stores off the plan and re-plans the rest. Type the store numbers
            (the box suggests the stores on the plan, and refuses one the plan does not deliver or every store); the panel says
            how many routes and how much freight would come off before you press the button. The new plan does not deliver
            those stores&apos; freight, and its notes say which stores were left out. It is a what-if on the plan&apos;s own board:
            <em> Optimize</em> again to put the stores back. You can also ask the Copilot (&quot;take store 130 out and re-plan&quot;).
          </li>
          <li>
            <strong>Update plan inputs</strong> adds rush orders or late drops
            as extra boards and re-optimizes in place, keeping the session. At
            SLC it also takes a revised Store Trailer Restrictions or Driver
            Schedule workbook. At Denver it takes more boards for the same
            session; boards from another wave, date or DC are rejected.
          </li>
          <li>
            <strong>Daily staffing</strong> (SLC) edits per-day driver and
            trailer caps, relay coverage at Sundries and Butte, DSD direct
            doubles and yard set inventory. <em>Apply</em> re-validates the
            plan in place without re-solving, so{' '}
            <code>DAILY_CAPACITY_EXCEEDED</code> warnings update at once.
            Under DSD direct doubles, <em>Areas that may share a set</em> lets
            you try two or more areas on one set of doubles. It is off by
            default because Acme has not said which areas may share
            (Q07); applying it re-plans like a change to the area drivers, and
            the plan&apos;s notes say when it is on.
            Denver plans use the DC 05 dispatch sequence instead.
          </li>
          <li>
            <strong>Route detail, partial splits, and manual edits.</strong> Click a route to
            open its map, cost math and what needs attention. Drag a stop onto
            another route&apos;s row (or onto the <em>+ New route</em> dropzone), use <em>Move to</em>,
            click <em>Split / partial</em> to move selected order lines or a target cube slice, change a
            route&apos;s trailer configuration, or merge an entire route into another. When two pieces of a split
            store land on the same truck they combine automatically into one stop. If a manual move takes a
            truck above its cube rating after warehouse coordination (product mix or stackability), you can
            enter a warehouse note right on the move to approve the over-cube load without overriding axle weight
            limits. Use <em>Undo</em> or <em>Reset to engine solve</em> above the route table at any time. Both
            routes are recomputed from the plan&apos;s own road miles and re-validated, and relay routes the move
            doesn&apos;t touch keep their relays. Yard-paired and consolidated loads need a replan before a stop can move.
          </li>
        </ul>
      </section>

      {/* Reading results ────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>Reading the results</h2>

        <h3>Warnings above the plan</h3>
        <p>
          Two lists can sit above the plan's summary. <strong>Needs your attention</strong> is the amber box: a warning that
          asks for a look, such as a commodity code the plan did not recognize (Denver plans it as Fresh and says so; SLC stops
          and asks first) or order lines left out. <strong>Applied from your
          files and Acme&apos; answers</strong> is folded away by default: notes on what the pilot did from the
          reference files, the staffing counts and Acme&apos; answers (for example the Store Groups relay additions or the
          commodity group a router named), so they
          do not push the totals down the page. A warning the page does not recognize always stays in the amber box.
        </p>

        <h3>Release status</h3>
        <ul className="bullet-list">
          <li><strong>Draft plan: N routes require action.</strong> Violation checks remain. Jump links go to the routes.</li>
          <li><strong>Staffing confirmation required.</strong> SLC relay routes are planned on the default ample-turn assumption; confirm the turns in Daily staffing.</li>
          <li><strong>Relay driver artifacts required.</strong> Generate and validate the per-driver legs for staffed relay routes.</li>
          <li><strong>Release ready.</strong> No hard blockers remain. Review any warnings in Analysis &amp; exceptions before dispatch.</li>
        </ul>

        <h3>KPI cards</h3>
        <table className="schema-table">
          <thead><tr><th>Card</th><th>What it means</th></tr></thead>
          <tbody>
            <tr><td><strong>Routes</strong></td><td>Routes in the plan, counted the way dispatchers do: relay routes by yard, then direct routes and how many lay over after the last delivery, for example "2 Boise relay · 9 Butte relay · 15 direct (2 lay over)". Denver shows "N direct from the DC".</td></tr>
            <tr><td><strong>On-time</strong></td><td>Share of deliveries inside their windows.</td></tr>
            <tr><td><strong>Total miles</strong></td><td>Sum across all routes. A draft estimate until release.</td></tr>
            <tr><td><strong>Total cost</strong></td><td>The DC's per-minute card: driving minutes, non-driving minutes and a fixed amount per trip (SLC) or per truck start (Denver). A draft estimate until release.</td></tr>
            <tr><td><strong>Savings</strong></td><td>Against the <strong>naive baseline</strong>: a simple &ldquo;no planning&rdquo; version of the same day, with one round-trip truck per store (more when the freight can&apos;t ride together or won&apos;t fit the largest trailer), priced at the same rates. It is not Legacy Router&apos;s plan or the previous plan, and it ignores delivery windows and driver hours, so read it as what planning is worth, not as a saving against real dispatch. <em>What is the naive baseline?</em> on the card shows this plan&apos;s own numbers.</td></tr>
            <tr><td><strong>Doubles</strong>, <strong>Yard linehaul</strong></td><td>SLC, when the plan uses them. Yard linehaul is shown for review.</td></tr>
            <tr><td><strong>Cube fill</strong></td><td>Average share of usable cube used.</td></tr>
            <tr><td><strong>Actions</strong></td><td>Violation checks and warnings to review, or release ready.</td></tr>
            <tr><td><strong>Engine solve vs this plan</strong></td><td>SLC, after a manual move or reorder: miles as the engine solved them against miles in this plan, the percent difference measured against this plan, and the number of manual changes. Acme measures the engine solve against the final plan the router approves and counts it successful within 1%, so the line says whether it is within or over that target. A new optimize resets it.</td></tr>
          </tbody>
        </table>
        <p>
          After a re-solve, a staffing change or a stop move, the <strong>Routes</strong>, <strong>Total miles</strong> and{' '}
          <strong>Total cost</strong> cards show what changed against the plan before it, in green when the figure is lower
          and red when it is higher (for example &quot;−1 route&quot; or &quot;+$420&quot;). A new upload starts without a comparison.
        </p>

        <h3>Route table</h3>
        <p>
          <em>Release blockers first</em> sorts routes that need action to the
          top. Filter to All, Needs action or On time, or search for a route or
          store. The Plan column shows the planned departure and wave slot, and
          cross-dock stops are marked * in the sequence. Select{' '}
          <em>Order board</em> to see the raw board the plan consumed. When
          route numbers exist, search also matches them; a set of doubles
          shows two, the lead trailer's and the pup's (7514/7515), and its
          drawer's <em>Trailers</em> section lists what each trailer carries,
          marking a store on both. Each set keeps Acme&apos; weight split:
          at most 34,000 lb on the lead of a 40/40, 40,000 on a 45/45 and
          41,000 on a 48/40, 48/28 or 53/28, with the rest on the pup and
          never more than the lead. The setup panel can be
          collapsed from the button at the left of the header, or by pressing [ (when you are not typing in a box), to give the route board more width, and the route detail
          drawer has Move up / Move down controls for supported same-route stop
          reordering. A relay route can be reordered too: its delivery driver
          then runs the stops in that order. SLC routes deliver the nearest store first when running the
          stops that way adds no more than 1% of driving or 5 minutes,
          whichever is larger, and keeps every delivery window. The Butte
          delivery driver runs an unedited relay from the yard, nearest store
          first. A set of doubles, a 48/28 as well as a 40/40, stays on I-15
          and I-90 in Montana, so Acme does not route stores of two
          corridors out of Butte on one set: the plan keeps each set
          in one corridor, with another route when that takes one, and the
          drawer&apos;s <em>Montana corridor check</em> says what it did and
          what it cost. A set of 40s broken at a staging point adds three
          20-minute breaks, once for the stores of a town it delivers in a row. On a Boise relay, stores 4139 and 22940 are delivered on the way by the
          SLC driver before Bliss, and stores 130 and 165 by the Sundries driver
          out of and back from Bliss. Seven of the Montana stores that take 48/28 sets only
          (2106, 18, 1646, 4040, 3269, 19 and 33) also take a set of 40s when the pup is emptied and
          left at a staging point before the restricted road, so the plan delivers them after every
          other stop of that set, with their freight on the lead. A route to the Highline
          stores runs in up to three days: a layover before the first Highline delivery,
          the Highline deliveries together in one duty period and a second layover after the last
          delivery when the drive home needs one.
        </p>
        <p>
          <em>From the keyboard:</em> on a plan, the first Tab stop is a <em>Skip to plan results</em> link that
          jumps past the setup panel. A route row opens its drawer with Enter or Space, and Esc closes the route
          drawer, the Order board or the expanded Copilot.
        </p>
        <ul className="bullet-list">
          <li><strong>Dry van / Reefer / Multi-temp</strong>: the trailer body. Multi-temp (Denver) carries Frozen with Fresh.</li>
          <li><strong>↓</strong>: right-sized after solving to a smaller trailer that still fits (hover for the original).</li>
          <li><strong>⇄ yard</strong>, <strong>Intact set</strong>, <strong>⇉ yard</strong> (SLC): a doubles set broken at a yard, a set that stays together for one delivery driver, and a paired SLC-to-yard line-haul.</li>
          <li><strong>On time / Late</strong> and <strong>Window risk</strong>: a stop arrives close to its window closing.</li>
          <li><strong>Deliveries past HOS</strong>: a delivery falls outside the solo HOS limits and no relay covers it. Re-cluster or split before release.</li>
          <li><strong>HOS action</strong> and <strong>HOS margin</strong>: driving or duty time is over, or near, the limits.</li>
          <li><strong>Relay · yard</strong> and <strong>Relay planned · yard</strong> (SLC): a relay through that yard; "planned" means the turn capacity is assumed until confirmed in Daily staffing. <strong>Relay needed · yard</strong> means no turn is entered yet.</li>
          <li><strong>Paired driver</strong>: an explicitly requested team or sleeper scenario with a placeholder 20 h cap. SLC does not normally staff teams.</li>
          <li><strong>Off-IS</strong>, <strong>Near-empty</strong>, <strong>Low util</strong>: a combo off the interstate network in an interstate-only state, and low weight and cube use.</li>
        </ul>

        <h3>Analysis &amp; exceptions</h3>
        <p>
          The collapsible panel below the route table has three tabs:{' '}
          <strong>Exceptions</strong>, <strong>Delay impact</strong> and{' '}
          <strong>Capacity sensitivity</strong>. Each finding carries a route id
          (and a stop, day or temperature when relevant), so you can jump to it
          on the map or ask the copilot about it.
        </p>
        <ul className="severity-list">
          <li><span className="sev-dot violation" /> <span><strong>Violation</strong>: a hard rule is broken (cube or weight over cap, late delivery, HOS, a store's length cap). Resolve it, or <strong>Accept</strong> it with a reason; the finding then reads "Accepted by router" with that reason. Relay-policy, distance-evidence, direct-doubles, Store Groups and relay-only checks can't be accepted, nor can store mail or Grocery Distributor on a load with Frozen, or a plan that leaves freight off, doesn't match the order board, mixes delivery days or names an unknown destination.</span></li>
          <li><span className="sev-dot warning" /> <span><strong>Warning</strong>: review required (near cap, window at risk, HOS margin, a layover after the last delivery, daily capacity exceeded, truck-route checks).</span></li>
          <li><span className="sev-dot info" /> <span><strong>Info</strong>: notes the planner should know (low utilization, long hops, road-restriction notes). <strong>Store split across routes</strong> names a store whose freight is over one trailer and the routes it rides on; each carries an even share of every order line, so assign the pallets when loading.</span></li>
        </ul>
        <p>
          <strong>Split loads that would fit one trailer</strong> lists a store
          whose split load would ride one legal trailer slightly over its
          rating. Only the router can approve running over rating, so the plan
          proposes the change and waits for approval. <strong>Cost comparison</strong>{' '}
          sets the plan against the naive baseline, shows how the baseline
          was built line by line, and lets you try other baselines.
        </p>

        <h3>Take it with you</h3>
        <p>Exports are built on demand from the plan. Driver artifacts unlock once the release checks pass; hover a locked card to see which routes block it:</p>
        <ul className="bullet-list">
          <li><strong>Full dispatch packet (.zip)</strong>: the manifest workbook and every driver PDF.</li>
          <li><strong>All driver schedules (.zip)</strong>: one XLSX per route in the customer template format.</li>
          <li><strong>Manifest workbook (.xlsx)</strong>: summary, per-route sheets and exceptions. Marked draft before release. At SLC the summary also says the relay turns and doubles drivers the plan was staffed with and where those numbers came from (the best case, Daily staffing, or simulated) and any areas you let share a set, so two plans of one board can be compared like for like; the Routed Trips overview carries the same lines.</li>
          <li><strong>Exception report (.xlsx)</strong>: findings sorted by severity.</li>
          <li><strong>Routed trips summary (.xlsx)</strong>: the plan in Legacy Router&apos;s Routed Trips, Routed Order Summary and Daily Routing Summary layouts (a row for each trailer length, with group and grand totals), plus a plan overview, so it reads beside the routing Legacy Router produced. Marked draft before release.</li>
          <li><strong>Today&apos;s report</strong> (<em>Add to today&apos;s report</em>, then <em>Download day report</em>): add each commodity session as you finalize it. The one workbook then lists the day&apos;s Fresh, Frozen and Grocery sessions together, each on its own: a Daily Routing Summary with a block for each commodity and a grand total, a Day overview with each session&apos;s routes, miles, hours and total cost, and each session&apos;s own Routed Trips and Routed Order Summary sheets. A day holds one session for each route group, and the whole workbook is marked draft if any session is not release ready. <em>Compare the day with Legacy Router</em> sets the same sessions against Legacy Router&apos;s Daily Routing Summary, group by group and in total. Your plans are not changed and the file is not kept.</li>
          <li><strong>Plan JSON (.json)</strong>: the schema-versioned WMS / TMS envelope (<code>schema_version: "1.1"</code>), with each set's lead and pup loads. Marked draft before release.</li>
          <li><strong>Busiest route driver sheet (.pdf)</strong>: opens in the browser once released.</li>
        </ul>
      </section>

      {/* Questions and architecture ─────────────────────────────────── */}
      <section className="guide-card">
        <h2>Guided demo</h2>
        <p>
          The <strong>Demo</strong> tab shows the pilot to someone new without
          anyone driving. <em>Start demo</em> loads a 25-store sample board
          from the March 2 SLC Fresh run and builds the plan. It then walks
          through the results, opens a route, moves a store and moves it back,
          then reviews findings, shows the plan&apos;s history and points out
          what would save a route, with a callout at every step. Space pauses, the arrow keys step, Esc
          exits, and <em>Take over</em> leaves the demo plan for you to explore.
          The plan you had open comes back when you exit. If the live run
          cannot finish, the demo continues on a recorded plan and says so.
        </p>
      </section>

      <section className="guide-card">
        <h2>What&apos;s new</h2>
        <p>
          The <strong>Changelog</strong> tab lists every version of the pilot,
          newest first: what changed, which questions it answered and what is
          still open. The version in the header opens it, with a dot when a
          version has come out since you last looked. Search finds a feature
          or a question ID, and each version has its own link to share.
        </p>
      </section>

      <section className="guide-card">
        <h2>Questions and feedback</h2>
        <p>
          The <strong>Questions</strong> tab collects the answers the pilot
          needs from Acme. The bar at the top says how many questions are
          open and how many are blocking, and three pickers narrow the list:
          the distribution center (Denver or SLC), the severity and the
          answers (the questions that need an answer, the answered ones, or
          all). The list starts with the most important question: blocking
          questions come first and, within a severity, the ones whose answers
          change the plans most. Each question opens with its background, what the pilot does today, what the answer changes and, where
          useful, numbered examples (tables or screenshots, labelled Example 1, Example 2 and so on), and what to answer comes last. Every question has a severity: <em>Blocking</em> questions
          hold up acceptance or dispatch, <em>Important</em> ones change plans
          or costs, and <em>Helpful</em> ones improve accuracy.
        </p>
        <ul className="bullet-list">
          <li><strong>Where a question stands.</strong> One line on each row and on the question says it: <em>Not answered yet</em>, <em>Partly answered</em>, <em>Please confirm our default</em> or <em>Conflicting answers</em> (we were told different things; the orange box says what we heard), with how many parts are left, or <em>Answered</em>. A question that replaces earlier ones says <em>Also covers</em> and lists their numbers; links and answers to the earlier numbers land on it.</li>
          <li><strong>The box of parts.</strong> After the background and examples, a teal box lists what is still to answer, each part as its own yes or no, choice or text answer. A part carries what you need to answer it (what was said, in which plan or file, which stores) and names the numbered example that shows it. What we were told so far sits near the top, above the background. Answer what you can and leave the rest; anything you add under <em>Anything else to add</em> is saved with it.</li>
          <li><strong>Add an answer.</strong> Anyone can answer, and one person can add several answers to the same question. Your name and organization are remembered on this browser.</li>
          <li><strong>Attach screenshots or documents.</strong> Paste a screenshot (Win+Shift+S, then Ctrl+V) or drop files: up to 5 files, 10 MB each and 25 MB in total. Images, PDF, Word, Excel, PowerPoint, CSV and text are accepted. Files are checked for their real type, and location data is removed from JPEG photos.</li>
          <li><strong>Answered questions</strong> stay available under the <em>Answered</em> picker with the recorded answer and what the pilot now does. You can still add an answer: use <em>Correct or add to this answer</em> if it is wrong, incomplete or changes.</li>
          <li><strong>Default to confirm.</strong> A question marked <em>Please confirm our default</em> is one where the pilot plans with a rule nobody has confirmed, so plans could look better than they should if the real rule is stricter. Its card says what the pilot does, what that changes and what happens if it is wrong. Press <em>That's right</em> to confirm it in one click, or <em>Not right</em> and say what is different.</li>
          <li><strong>Give general feedback</strong> for anything not tied to a question, such as a confusing screen or a missing feature. The first row of the list opens it.</li>
          <li><strong>Download all answers (CSV)</strong>, at the bottom of the page, exports every response.</li>
        </ul>
      </section>

      <section className="guide-card">
        <h2>Activity</h2>
        <p>
          The <strong>Activity</strong> tab shows how much routing each distribution center is doing in the pilot, so
          nobody has to read the Questions answers to find out. Salt Lake City and Denver sit side by side: when each
          last ran a plan, a <em>Quiet for N days</em> note once three days pass with no run, this week against last
          week, a table by week (Monday to Sunday, Mountain Time) and the latest runs. Questions answered on the
          Questions tab are counted by week too.
        </p>
        <ul className="bullet-list">
          <li><strong>What counts as a run.</strong> A run is a plan&apos;s first solve for a board. <em>Exported</em> counts plans someone downloaded, <em>Boards</em> counts the different delivery days, and <em>Re-solves</em> are changes made to a plan after that first solve, not new runs.</li>
          <li><strong>Only the teams&apos; own runs count.</strong> Checks the project team makes and the Demo tab are marked when they start and left out. Tick <em>Include runs that are not the teams&apos; own</em> to see them, labelled Engineering, Demo or Untagged.</li>
          <li><strong>Counting starts November 3.</strong> Runs were first marked in fleet operating policy, part way through the day, so that day and everything before it cannot be told apart from the project team&apos;s own checks. Earlier weeks show a dash for runs, the week of November 2 is partial, and answers are shown for every week.</li>
          <li><strong>What it does not show.</strong> Names, stores and order lines, or who ran a plan (the site has one shared password). Routing done outside this tool does not appear. If the run history cannot be read, the tab says so and shows no counts, never zeros.</li>
        </ul>
      </section>

      <section className="guide-card">
        <h2>Architecture and the architecture agent</h2>
        <p>
          The <strong>Architecture</strong> tab shows how the pilot runs in
          Azure today, the recommended production design, and the decisions
          still open. The <strong>Architecture agent</strong> (GPT-6.1 Terra)
          answers questions about it from the engineering handbook, the
          production plan and the live backend's own facts. It labels what is
          built today, what is planned and what is still open. It can't see
          route plans or change anything; ask the Routing Copilot about a plan.
        </p>
      </section>

      {/* FAQ ────────────────────────────────────────────────────────── */}
      <section className="guide-card">
        <h2>FAQ</h2>

        <details>
          <summary>What are the savings measured against?</summary>
          <p>
            Against the <strong>naive baseline</strong>: a simple &ldquo;no planning&rdquo; version of the same day that the
            tool builds from the same order board. Each store gets its own round-trip truck from the DC (more than one when
            its freight can&apos;t ride together under the run&apos;s mixing rule, or won&apos;t fit the largest trailer),
            nothing is shared between stores and there are no relays. It is priced with the same rate card as the plan, so the
            gap comes from how the trucks are used. It ignores delivery windows, driver hours and who is available, so it is a
            yardstick, not a plan anyone could dispatch.
          </p>
          <p>
            It is <strong>not</strong> what Acme or Legacy Router ran and not the previous plan. A real dispatch plan would
            cost much less than the baseline, so read the percentage as what planning is worth against doing none. Press{' '}
            <em>What is the naive baseline?</em> on the Savings card for this plan&apos;s own numbers (the baseline&apos;s
            trucks, miles and cost beside the plan&apos;s), or open <em>Cost comparison</em> to see the baseline built line by
            line.
          </p>
        </details>

        <details>
          <summary>Why are some routes longer than 11 hours?</summary>
          <p>
            At SLC, routes to eligible Boise Valley and Montana stores run as
            relays by default: a line-haul to the yard, a trailer exchange, then
            a yard driver delivers. If a yard has fewer turns, lower them in
            Daily staffing and the uncovered routes return to action status. At
            both DCs a route may lay over after its final delivery once all
            product is delivered. Layover hours aren't charged; when a same-day
            plan for the same freight costs less than the estimated hotel and
            meals, the route is re-planned to return the same day. At Denver a
            route that serves one of the stores Acme says always lay over
            is planned as a layover whether or not the hours need it, and is
            not re-planned. A route with
            a delivery past HOS shows{' '}
            <em>Deliveries past HOS</em> and must be re-clustered or split. Team
            modeling is kept only for an explicitly requested future scenario.
          </p>
        </details>

        <details>
          <summary>Why does my run show a haversine fallback notice?</summary>
          <p>
            It marks an explicitly enabled offline development run using
            approximate distances. Production strict mode fails when truck
            distances are unavailable. The OpenStreetMap basemap is separate
            from Azure Maps routing, so a basemap outage doesn't change the
            route's distances.
          </p>
        </details>

        <details>
          <summary>Why is store X not on a mixed trailer?</summary>
          <p>
            Check the run's mixing mode first. Open co-mingling doesn't use
            combo eligibility, but capacity, direction, delivery windows,
            equipment, HOS and cost still decide what rides together. At SLC the
            store-specific combo list also requires every receiving store to be
            eligible on the routing day and keeps Fresh and Frozen apart. In
            either SLC mode, store mail and Grocery Distributor never ride with
            Frozen-board freight, so a store with both gets a separate Frozen
            load. At Denver, the session you upload decides which commodities
            ride together.
          </p>
        </details>

        <details>
          <summary>Why is route R02 flagged STORE_TRAILER_LENGTH?</summary>
          <p>
            At SLC, the trailer's total length exceeds at least one stop's cap
            (single, LCV relay or LCV DSD), and the finding names the store and
            cap. Either ask the copilot to <code>reoptimize</code> without that
            combo (for example <code>remove_trailer_configs: ["45+45"]</code>),
            or drag the stop to a route with a compliant trailer.
          </p>
        </details>

        <details>
          <summary>How do I add a driver mid-shift?</summary>
          <p>
            At SLC, open <em>Daily staffing</em>, raise the right doubles or
            singles cap and select <strong>Apply</strong>. The plan re-validates
            in place, and new or cleared <code>DAILY_CAPACITY_EXCEEDED</code>{' '}
            warnings appear at once. Edits last for the session; upload the
            current Driver Schedule with the first run to make it the source.
            Denver has no staffing panel: the DC 05 dispatch sequence sets
            departure slots and doesn't cap routes.
          </p>
        </details>

        <details>
          <summary>Can I add my own constraints?</summary>
          <p>
            Yes, through the reference data. At SLC, Restrictions &amp;
            Locations is the source for the trailer mix, weight ceilings, cube
            degradation, curfews and state restrictions; after the first run,
            <em> Update plan inputs</em> applies revised Store Trailer
            Restrictions or Driver Schedule workbooks. At Denver, upload a
            revised reference workbook with the boards.
          </p>
        </details>

        <details>
          <summary>Is the data saved anywhere?</summary>
          <p>
            Planning sessions live in Azure Managed Redis for 24 hours after
            last use and are shared across backend replicas, so a follow-up
            call reaches the plan on any replica. Each parse, optimize and
            reoptimize run is also saved to Cosmos DB for later lookup. Answers
            from the Questions tab are stored in Cosmos DB, and their
            attachments in private Azure Blob storage.
          </p>
        </details>

        <details>
          <summary>How accurate are the cost numbers?</summary>
          <p>
            SLC uses the confirmed Acme 2026-09-24 card: $3.20 per
            driving minute, $1.84 per non-driving minute, and $477 per trip.
            Driving and non-driving minutes are disjoint. Each relay leg runs
            under its own route number and pays its own fixed charge, and a
            set's pup number adds no charge: one driver delivers both
            trailers. Denver still uses its
            truck-start card. The service allowance is 30 minutes per stop at
            SLC and 60 minutes per delivery at Denver (20 for a second delivery
            to a store another route also serves);
            loading, detention and unobserved handoff time are not invented,
            and legacy mileage, stop, yard, meal, fuel and hook charges are not
            added.
          </p>
        </details>

        <details>
          <summary>Can my WMS / TMS consume the output?</summary>
          <p>
            Yes. Every session exposes a schema-versioned envelope at{' '}
            <code>/api/runs/&#123;session_id&#125;/manifest.json</code>{' '}
            (<code>schema_version: "1.1"</code>), and the copilot's{' '}
            <code>get_manifest_json</code> tool returns the same payload. A
            set of doubles carries <code>pup_route_number</code> and{' '}
            <code>trailer_loads</code>: each trailer's route number, stores and
            order lines, including a store split between the trailers.
            Downstream systems should read <code>schema_version</code> and
            refuse an unexpected major version.
          </p>
        </details>
      </section>
    </div>
  );
}
