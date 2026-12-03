import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { FileSpreadsheet, GitCompareArrows } from 'lucide-react';
import { compareWithLegacy } from '../services/apiClient';
import { isAcmeMode, scrubContainerDom } from '../utils/brandMode';
import type {
  DenverCompareResponse, DenverCost, DenverLoad, DenverSide, DenverTripBand, LegacyCompareResponse, LegacyComparison,
  LegacyCost, LegacyCountRow, LegacyFreight, LegacyLoad, LegacyMiles,
} from '../services/apiClient';

interface Props {
  sessionId: string;
  /** Changes whenever the plan does; a comparison made on an earlier plan is marked out of date. */
  resultRevision: number;
  /** The DC's file layout: SLC reads its Routed Order Summary, Denver one routed file for each batch it planned. */
  layout?: 'slc' | 'denver';
  onOpenQuestion?: (questionId: string) => void;
}

type Phase = 'idle' | 'running' | 'done' | 'failed';
type Tone = 'good' | 'warn' | 'flat';

const count = (n: number) => Math.round(n).toLocaleString('en-US');
const plural = (n: number, word: string) => `${count(n)} ${word}${n === 1 ? '' : 's'}`;
const signed = (n: number) => (n > 0 ? `+${count(n)}` : n < 0 ? `−${count(-n)}` : '0');
const storesText = (codes: string[]) => `${codes.length === 1 ? 'Store' : 'Stores'} ${codes.join(', ')}`;
const byStore = ([a]: [string, unknown], [b]: [string, unknown]) => a.localeCompare(b, 'en', { numeric: true });
// The slack the server allows before it calls a load over a limit.
const over = (value: number, cap: number | undefined, slack: number) => cap !== undefined && value > cap + slack;

/** The plan needing more routes than Legacy Router is the warning; needing fewer is good. */
export function differenceTone(difference: number): Tone {
  return difference > 0 ? 'warn' : difference < 0 ? 'good' : 'flat';
}

/** "SLC-R47" is labelled "Question Q47", the way the sweep panel and the Questions tab label it. */
export function questionLabel(questionId: string): string {
  return `Question ${questionId.replace(/^(SLC|DEN)-/, '')}`;
}

function Chip({ difference, children }: { difference: number; children: ReactNode }) {
  return <span className={`legacy_router-chip legacy_router-chip--${differenceTone(difference)}`}>{children}</span>;
}

function QuestionLinks({ ids, onOpenQuestion }: { ids?: string[]; onOpenQuestion?: (questionId: string) => void }) {
  if (isAcmeMode() || !ids?.length || !onOpenQuestion) return null;
  return (
    <>
      {' '}
      {ids.map((id) => (
        <button key={id} type="button" className="legacy_router-question" onClick={() => onOpenQuestion(id)}>
          {questionLabel(id)}
        </button>
      ))}
    </>
  );
}

function CountTable({ title, rows }: { title: string; rows: LegacyCountRow[] }) {
  if (!rows.length) return null;
  return (
    <table className="legacy_router-table" aria-label={title}>
      <thead>
        <tr>
          <th scope="col">{title}</th>
          <th scope="col" className="legacy_router-num">Legacy Router</th>
          <th scope="col" className="legacy_router-num">Plan</th>
          <th scope="col" className="legacy_router-num">Difference</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.name}>
            <th scope="row">{row.name}</th>
            <td className="legacy_router-num">{count(row.legacy_router)}</td>
            <td className="legacy_router-num">{count(row.plan)}</td>
            <td className="legacy_router-num"><Chip difference={row.difference}>{signed(row.difference)}</Chip></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PairText({ legacy_router, plan }: { legacy_router: string; plan: string }) {
  return (
    <span className="legacy_router-stat-pair">
      <span className="legacy_router-stat-side"><small>Legacy Router</small><strong>{legacy_router}</strong></span>
      <span className="legacy_router-stat-vs" aria-hidden>vs</span>
      <span className="legacy_router-stat-side"><small>Plan</small><strong>{plan}</strong></span>
    </span>
  );
}

function Pair({ legacy_router, plan }: { legacy_router: number; plan: number }) {
  return <PairText legacy_router={count(legacy_router)} plan={count(plan)} />;
}

/** the legacy router's loads priced on the plan's own rate card against the plan's total cost: the yardstick Acme asked for. */
function CostStat({ cost }: { cost: LegacyCost }) {
  const spread = cost.difference_usd ?? 0;
  return (
    <div className="legacy_router-stat legacy_router-stat--lead">
      <span className="legacy_router-stat-label">Total cost</span>
      {cost.available && cost.legacy_router_usd !== null ? (
        <>
          <PairText legacy_router={usd(cost.legacy_router_usd)} plan={usd(cost.plan_usd)} />
          <Chip difference={spread}>
            {spread === 0 ? 'same' : `${signedUsd(spread)} (${(Math.abs(cost.difference_pct ?? 0) * 100).toFixed(1)}%)`}
          </Chip>
        </>
      ) : (
        <span className="legacy_router-stat-na">not available</span>
      )}
    </div>
  );
}

function Numbers({ loads, routes, miles, cost }: { loads: number; routes: number; miles: LegacyMiles; cost?: LegacyCost }) {
  const routeGap = routes - loads;
  const priced = miles.available && miles.legacy_router !== null && miles.plan !== null
    ? { legacy_router: miles.legacy_router, plan: miles.plan }
    : null;
  const mileGap = priced ? priced.plan - priced.legacy_router : 0;
  return (
    <div className="legacy_router-numbers">
      {cost && <CostStat cost={cost} />}
      <div className="legacy_router-stat">
        <span className="legacy_router-stat-label">Loads and routes</span>
        <Pair legacy_router={loads} plan={routes} />
        <Chip difference={routeGap}>
          {routeGap === 0 ? 'same number' : `${signed(routeGap)} ${Math.abs(routeGap) === 1 ? 'route' : 'routes'}`}
        </Chip>
      </div>
      <div className="legacy_router-stat">
        <span className="legacy_router-stat-label">Miles, like for like</span>
        {priced ? (
          <>
            <Pair legacy_router={priced.legacy_router} plan={priced.plan} />
            <Chip difference={mileGap}>{mileGap === 0 ? 'same' : `${signed(mileGap)} mi`}</Chip>
          </>
        ) : (
          <span className="legacy_router-stat-na">not available</span>
        )}
      </div>
    </div>
  );
}

function FlaggedLoad({ load }: { load: LegacyLoad }) {
  return (
    <li className="legacy_router-flag">
      <div className="legacy_router-flag-top">
        <strong>Load {load.route}</strong>
        <span className="legacy_router-flag-config">{trailerName(load, 'no trailer')}</span>
      </div>
      <p className="legacy_router-flag-stores">{storesText(load.stores)}</p>
      <ul className="legacy_router-flag-findings">
        {load.findings.map((finding, index) => <li key={`${finding.code}:${index}`}>{finding.detail}</li>)}
      </ul>
    </li>
  );
}

const against = (value: number, cap?: number) => `${count(value)} / ${cap === undefined ? '–' : count(cap)}`;

/** The trailer as Legacy Router wrote it, with the length the plan rates it at when the two differ ("R53 (53')"). */
const trailerName = (load: LegacyLoad, none: string) => (
  load.trailer_label && load.config && load.trailer_label !== load.config
    ? `${load.trailer_label} (${load.config})`
    : load.config || load.trailer_label || none
);

function LoadsTable({ loads }: { loads: LegacyLoad[] }) {
  const priced = loads.some((load) => load.cost_usd != null);
  return (
    <div className="legacy_router-scroll">
      <table className="legacy_router-table legacy_router-table--loads" aria-label="Every Legacy Router load">
        <thead>
          <tr>
            <th scope="col">Load</th>
            <th scope="col">Trailer</th>
            <th scope="col" className="legacy_router-num">Stops</th>
            <th scope="col" className="legacy_router-num">Weight / limit</th>
            <th scope="col" className="legacy_router-num">Cube / limit</th>
            <th scope="col" className="legacy_router-num">Miles</th>
            {priced && <th scope="col" className="legacy_router-num">Cost</th>}
            <th scope="col">Plan has the same load</th>
          </tr>
        </thead>
        <tbody>
          {loads.map((load, index) => (
            <tr key={`${load.route}:${index}`} className={load.flagged ? 'legacy_router-row--flag' : undefined}>
              <th scope="row">
                {load.route}
                {load.flagged && <span className="sr-only"> (breaks a limit)</span>}
              </th>
              <td>{trailerName(load, '–')}</td>
              <td className="legacy_router-num">{count(load.stops)}</td>
              <td className={`legacy_router-num${over(load.weight_lbs, load.weight_cap, 1) ? ' legacy_router-over' : ''}`}>
                {against(load.weight_lbs, load.weight_cap)}
              </td>
              <td className={`legacy_router-num${over(load.cube, load.cube_cap, 0.5) ? ' legacy_router-over' : ''}`}>
                {against(load.cube, load.cube_cap)}
              </td>
              <td className="legacy_router-num">{load.miles === null ? '–' : count(load.miles)}</td>
              {priced && <td className="legacy_router-num">{load.cost_usd == null ? '–' : usd(load.cost_usd)}</td>}
              <td>{load.plan_route ? <span className="legacy_router-same">{load.plan_route}</span> : '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SplitList({ title, word, splits }: { title: string; word: string; splits: Record<string, string[]> }) {
  const entries = Object.entries(splits).sort(byStore);
  return (
    <div className="legacy_router-split">
      <strong>{title}: {entries.length ? plural(entries.length, 'store') : 'none'}</strong>
      {entries.length > 0 && (
        <ul>
          {entries.map(([store, ids]) => <li key={store}>Store {store}: {word} {ids.join(', ')}</li>)}
        </ul>
      )}
    </div>
  );
}

function Freight({ freight, unknownStores }: { freight: LegacyFreight; unknownStores: string[] }) {
  const differing = freight.stores_that_differ ?? [];
  const apart = freight.differing_cube !== undefined && freight.differing_cube > 0 ? ` (${count(freight.differing_cube)} cube apart)` : '';
  return (
    <div className="legacy_router-freight">
      {freight.same ? (
        <>
          <p className="legacy_router-freight-same">
            <strong>Same freight in both.</strong> {count(freight.legacy_router_weight_lbs)} lb and {count(freight.legacy_router_cube)} cube.
          </p>
          {differing.length > 0 && <p>A little different in each, within the allowance: {differing.join(', ')}{apart}.</p>}
        </>
      ) : (
        <div className="legacy_router-freight-differs">
          <p><strong>The two do not carry the same freight.</strong></p>
          <p>
            Weight: Legacy Router {count(freight.legacy_router_weight_lbs)} lb, plan {count(freight.plan_weight_lbs)} lb.
            Cube: Legacy Router {count(freight.legacy_router_cube)}, plan {count(freight.plan_cube)}.
          </p>
          {freight.only_in_legacy_router.length > 0 && (
            <p>
              Only in Legacy Router: {freight.only_in_legacy_router.join(', ')}
              {freight.only_in_legacy_router_cube !== undefined ? ` (${count(freight.only_in_legacy_router_cube)} cube)` : ''}.
            </p>
          )}
          {freight.only_in_plan.length > 0 && (
            <p>
              Only in the plan: {freight.only_in_plan.join(', ')}
              {freight.only_in_plan_cube !== undefined ? ` (${count(freight.only_in_plan_cube)} cube)` : ''}.
            </p>
          )}
          {differing.length > 0 && <p>A different cube in each: {differing.join(', ')}{apart}.</p>}
        </div>
      )}
      {unknownStores.length > 0 && (
        <p className="legacy_router-unknown">
          Not in this plan&rsquo;s store list: {unknownStores.join(', ')}. Those stores could not be checked against
          state or store trailer limits.
        </p>
      )}
    </div>
  );
}

const pct = (share: number | null) => (share === null ? '–' : `${Math.round(share * 100)}%`);
const usd = (n: number) => `$${count(n)}`;
const signedUsd = (n: number) => (n > 0 ? `+$${count(n)}` : n < 0 ? `−$${count(-n)}` : '$0');
const isDenver = (comparison: LegacyComparison): comparison is DenverCompareResponse =>
  (comparison as DenverCompareResponse).dc === 'denver';

function DenverNumbers({ response }: { response: DenverCompareResponse }) {
  const { legacy_router, plan, cost } = response;
  const routeGap = plan.routes - legacy_router.routes;
  // Positive when the plan loads its trucks lighter than Legacy Router does: the plan needing more trucks is the warning.
  const lighter = legacy_router.avg_fill !== null && plan.avg_fill !== null ? legacy_router.avg_fill - plan.avg_fill : 0;
  const diff = cost.difference;
  return (
    <div className="legacy_router-numbers">
      <div className="legacy_router-stat">
        <span className="legacy_router-stat-label">Routes</span>
        <Pair legacy_router={legacy_router.routes} plan={plan.routes} />
        <Chip difference={routeGap}>
          {routeGap === 0 ? 'same number' : `${signed(routeGap)} ${Math.abs(routeGap) === 1 ? 'route' : 'routes'}`}
        </Chip>
      </div>
      <div className="legacy_router-stat">
        <span className="legacy_router-stat-label">Average load, of the cube rating</span>
        <PairText legacy_router={pct(legacy_router.avg_fill)} plan={pct(plan.avg_fill)} />
        <Chip difference={lighter}>
          {Math.abs(lighter) < 0.005 ? 'same' : `plan ${lighter > 0 ? 'lighter' : 'heavier'} by ${Math.round(Math.abs(lighter) * 100)} points`}
        </Chip>
      </div>
      <div className="legacy_router-stat">
        <span className="legacy_router-stat-label">Cost, like for like</span>
        {cost.available && cost.legacy_router && cost.plan && diff ? (
          <>
            <PairText legacy_router={usd(cost.legacy_router.total_usd)} plan={usd(cost.plan.total_usd)} />
            <Chip difference={diff.total_usd}>
              {diff.total_usd === 0 ? 'same' : `${signedUsd(diff.total_usd)} (${(Math.abs(diff.total_pct) * 100).toFixed(1)}%)`}
            </Chip>
          </>
        ) : (
          <span className="legacy_router-stat-na">not available</span>
        )}
      </div>
    </div>
  );
}

function BandTable({ rows }: { rows: DenverCompareResponse['loading']['bands'] }) {
  return (
    <table className="legacy_router-table" aria-label="Routes by how full">
      <thead>
        <tr>
          <th scope="col">Cube, of the rating</th>
          <th scope="col" className="legacy_router-num">Legacy Router</th>
          <th scope="col" className="legacy_router-num">Plan</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.band}>
            <th scope="row">{row.band}</th>
            <td className="legacy_router-num">{count(row.legacy_router)}</td>
            <td className="legacy_router-num">{count(row.plan)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function TripTable({ trips }: { trips: DenverTripBand[] }) {
  const rows = trips.filter((band) => band.legacy_router.routes + band.plan.routes > 0);
  if (!rows.length) return null;
  const stops = (value: number | null) => (value === null ? '–' : value.toFixed(1));
  return (
    <div className="legacy_router-scroll">
      <table className="legacy_router-table" aria-label="Routes by round-trip length">
        <thead>
          <tr>
            <th scope="col">Round trip</th>
            <th scope="col" className="legacy_router-num">Routes</th>
            <th scope="col" className="legacy_router-num">How full</th>
            <th scope="col" className="legacy_router-num">Miles</th>
            <th scope="col" className="legacy_router-num">Stops a route</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((band) => (
            <tr key={band.band}>
              <th scope="row">{band.band}</th>
              <td className="legacy_router-num">{count(band.legacy_router.routes)} / {count(band.plan.routes)}</td>
              <td className="legacy_router-num">{pct(band.legacy_router.avg_fill)} / {pct(band.plan.avg_fill)}</td>
              <td className="legacy_router-num">{count(band.legacy_router.miles)} / {count(band.plan.miles)}</td>
              <td className="legacy_router-num">{stops(band.legacy_router.avg_stops)} / {stops(band.plan.avg_stops)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="legacy_router-basis"><span>Each cell reads Legacy Router / plan.</span></p>
    </div>
  );
}

function CostTable({ cost, legacy_router, plan }: { cost: DenverCost; legacy_router: DenverSide; plan: DenverSide }) {
  if (!cost.available || !cost.legacy_router || !cost.plan) return null;
  const rows = [
    { name: 'Truck starts', pro: cost.legacy_router.starts_usd, mine: cost.plan.starts_usd, money: true },
    { name: 'Driving', pro: cost.legacy_router.driving_usd, mine: cost.plan.driving_usd, money: true },
    { name: 'Stops', pro: cost.legacy_router.stops_usd, mine: cost.plan.stops_usd, money: true },
    { name: 'Total', pro: cost.legacy_router.total_usd, mine: cost.plan.total_usd, money: true },
    ...(cost.listed
      ? [{ name: 'Total, stops in listed order', pro: cost.listed.legacy_router.total_usd, mine: cost.listed.plan.total_usd, money: true }]
      : []),
    { name: 'Miles', pro: cost.legacy_router.miles, mine: cost.plan.miles, money: false },
    { name: 'Routes of 400 miles or more', pro: legacy_router.long_routes ?? 0, mine: plan.long_routes ?? 0, money: false },
  ];
  return (
    <div className="legacy_router-section">
      <h4>Cost on one basis</h4>
      <table className="legacy_router-table" aria-label="Cost on one basis">
        <thead>
          <tr>
            <th scope="col">Item</th>
            <th scope="col" className="legacy_router-num">Legacy Router</th>
            <th scope="col" className="legacy_router-num">Plan</th>
            <th scope="col" className="legacy_router-num">Difference</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.name}>
              <th scope="row">{row.name}</th>
              <td className="legacy_router-num">{row.money ? usd(row.pro) : count(row.pro)}</td>
              <td className="legacy_router-num">{row.money ? usd(row.mine) : count(row.mine)}</td>
              <td className="legacy_router-num">
                <Chip difference={row.mine - row.pro}>{row.money ? signedUsd(row.mine - row.pro) : signed(row.mine - row.pro)}</Chip>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="legacy_router-basis">
        <span>{cost.basis}</span>
        <span> The plan reports {usd(cost.plan_reported_usd)} and {count(cost.plan_reported_miles)} miles.</span>
      </p>
    </div>
  );
}

function DenverFlagged({ load }: { load: DenverLoad }) {
  return (
    <li className="legacy_router-flag">
      <div className="legacy_router-flag-top">
        <strong>Route {load.route}</strong>
        <span className="legacy_router-flag-config">{[load.batch, load.trailer].filter(Boolean).join(' · ') || 'no trailer'}</span>
      </div>
      <p className="legacy_router-flag-stores">{storesText(load.stores)}</p>
      <ul className="legacy_router-flag-findings">
        {load.findings.map((finding, index) => <li key={`${finding.code}:${index}`}>{finding.detail}</li>)}
      </ul>
    </li>
  );
}

function DenverLoadsTable({ loads, same }: { loads: DenverLoad[]; same: Record<string, string> }) {
  const has = (load: DenverLoad, code: string) => load.findings.some((finding) => finding.code === code);
  return (
    <div className="legacy_router-scroll">
      <table className="legacy_router-table legacy_router-table--loads" aria-label="Every Legacy Router route">
        <thead>
          <tr>
            <th scope="col">Route</th>
            <th scope="col">Batch</th>
            <th scope="col" className="legacy_router-num">Stops</th>
            <th scope="col" className="legacy_router-num">Cube (of the rating)</th>
            <th scope="col" className="legacy_router-num">Weight</th>
            <th scope="col" className="legacy_router-num">Miles</th>
            <th scope="col">Plan has the same route</th>
          </tr>
        </thead>
        <tbody>
          {loads.map((load, index) => (
            <tr key={`${load.route}:${index}`} className={load.flagged ? 'legacy_router-row--flag' : undefined}>
              <th scope="row">
                {load.route}
                {load.flagged && <span className="sr-only"> (breaks a limit)</span>}
              </th>
              <td>{load.batch ?? '–'}</td>
              <td className="legacy_router-num">{count(load.stops)}</td>
              <td className={`legacy_router-num${has(load, 'CUBE_OVER_CAPACITY') ? ' legacy_router-over' : ''}`}>
                {count(load.cube)}{load.fill !== null && <small> ({pct(load.fill)})</small>}
              </td>
              <td className={`legacy_router-num${has(load, 'WEIGHT_OVER_CAPACITY') ? ' legacy_router-over' : ''}`}>{count(load.weight_lbs)}</td>
              <td className="legacy_router-num">{load.miles === null ? '–' : count(load.miles)}</td>
              <td>{same[load.route] ? <span className="legacy_router-same">{same[load.route]}</span> : '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DenverResult({ response, stale, showAll, onToggleAll, onOpenQuestion }: Omit<ResultProps, 'response'> & { response: DenverCompareResponse }) {
  const { loading, trips, cost, loads, splits, plan, legacy_router } = response;
  const flagged = loads.filter((load) => load.flagged);
  const split = Object.keys(splits.legacy_router).length > 0 || Object.keys(splits.plan).length > 0;
  const same = Object.fromEntries(response.exact.loads.map((item) => [item.route, item.plan_route]));
  return (
    <div className={`legacy_router-result${stale ? ' legacy_router-result--stale' : ''}`}>
      {stale && (
        <div className="legacy_router-stale" role="status">
          Out of date: the plan has changed since this comparison. Compare again to match it.
        </div>
      )}
      <div className="legacy_router-body">
        <p className="legacy_router-source">{response.file_names.join(' · ')}</p>
        <ul className="legacy_router-readout" aria-label="What the comparison found">
          {response.readout.map((line, index) => (
            <li key={index}>
              {line.text}
              <QuestionLinks ids={line.question_ids} onOpenQuestion={onOpenQuestion} />
            </li>
          ))}
        </ul>

        <DenverNumbers response={response} />

        <div className="legacy_router-section">
          <h4>How full the trucks are</h4>
          <BandTable rows={loading.bands} />
        </div>
        {trips.length > 0 && (
          <div className="legacy_router-section">
            <h4>Where the miles are</h4>
            <TripTable trips={trips} />
          </div>
        )}
        <CostTable cost={cost} legacy_router={legacy_router} plan={plan} />

        <div className="legacy_router-section">
          <h4>
            Routes that break a limit the plan enforces
            <span className="legacy_router-count">{flagged.length}</span>
          </h4>
          <button type="button" className="legacy_router-toggle" aria-expanded={showAll} onClick={onToggleAll}>
            {showAll ? 'Show only the routes that break a limit' : `Show all ${plural(loads.length, 'route')}`}
          </button>
          {showAll ? (
            <DenverLoadsTable loads={loads} same={same} />
          ) : flagged.length > 0 ? (
            <ul className="legacy_router-flags">
              {flagged.map((load, index) => <DenverFlagged key={`${load.route}:${index}`} load={load} />)}
            </ul>
          ) : (
            <p className="legacy_router-none">No route breaks a limit the plan enforces.</p>
          )}
        </div>

        {split && (
          <div className="legacy_router-section">
            <h4>Stores split across routes</h4>
            <div className="legacy_router-splits">
              <SplitList title="Legacy Router" word="routes" splits={splits.legacy_router} />
              <SplitList title="Plan" word="routes" splits={splits.plan} />
            </div>
          </div>
        )}

        <Freight freight={response.freight} unknownStores={response.unknown_stores} />
      </div>
    </div>
  );
}

function sourceLine(response: LegacyCompareResponse): string {
  const { file_name, legacy_router } = response;
  return [file_name, legacy_router.schedule_label, legacy_router.batch_id ? `Batch ${legacy_router.batch_id}` : null]
    .filter(Boolean)
    .join(' · ');
}

interface ResultProps {
  response: LegacyCompareResponse;
  stale: boolean;
  showAll: boolean;
  onToggleAll: () => void;
  onOpenQuestion?: (questionId: string) => void;
}

function Result({ response, stale, showAll, onToggleAll, onOpenQuestion }: ResultProps) {
  const { legacy_router, plan, miles, splits, loads } = response;
  const flagged = loads.filter((load) => load.flagged);
  const split = Object.keys(splits.legacy_router).length > 0 || Object.keys(splits.plan).length > 0;
  const source = sourceLine(response);
  return (
    <div className={`legacy_router-result${stale ? ' legacy_router-result--stale' : ''}`}>
      {stale && (
        <div className="legacy_router-stale" role="status">
          Out of date: the plan has changed since this comparison. Compare again to match it.
        </div>
      )}
      <div className="legacy_router-body">
        {source && <p className="legacy_router-source">{source}</p>}
        <ul className="legacy_router-readout" aria-label="What the comparison found">
          {response.readout.map((line, index) => (
            <li key={index}>
              {line.text}
              <QuestionLinks ids={line.question_ids} onOpenQuestion={onOpenQuestion} />
            </li>
          ))}
        </ul>

        <Numbers loads={legacy_router.loads} routes={plan.routes} miles={miles} cost={response.cost} />
        {response.cost && <p className="legacy_router-basis"><span>{response.cost.cost_basis}</span></p>}
        <p className="legacy_router-basis">
          <span>{miles.basis}</span>
          {miles.available && <span> The plan&rsquo;s own total is {count(miles.plan_reported)} miles.</span>}
        </p>

        <CountTable title="By area" rows={response.areas} />
        <CountTable title="By trailer" rows={response.trailers} />

        <div className="legacy_router-section">
          <h4>
            Loads that break a limit the plan enforces
            <span className="legacy_router-count">{flagged.length}</span>
          </h4>
          <button type="button" className="legacy_router-toggle" aria-expanded={showAll} onClick={onToggleAll}>
            {showAll ? 'Show only the loads that break a limit' : `Show all ${plural(loads.length, 'load')}`}
          </button>
          {showAll ? (
            <LoadsTable loads={loads} />
          ) : flagged.length > 0 ? (
            <ul className="legacy_router-flags">
              {flagged.map((load, index) => <FlaggedLoad key={`${load.route}:${index}`} load={load} />)}
            </ul>
          ) : (
            <p className="legacy_router-none">No load breaks a limit the plan enforces.</p>
          )}
        </div>

        {split && (
          <div className="legacy_router-section">
            <h4>Stores split across loads</h4>
            <div className="legacy_router-splits">
              <SplitList title="Legacy Router" word="loads" splits={splits.legacy_router} />
              <SplitList title="Plan" word="routes" splits={splits.plan} />
            </div>
          </div>
        )}

        <Freight freight={response.freight} unknownStores={response.unknown_stores} />
      </div>
    </div>
  );
}

/**
 * "Compare with Legacy Router": sets the routing Legacy Router produced for this board against the plan. SLC uploads its Routed
 * Order Summary; Denver uploads one routed file for each batch it planned. Read-only; the plan and the session do not
 * change and the server keeps nothing of the upload.
 */
export default function LegacyComparePanel({ sessionId, resultRevision, layout = 'slc', onOpenQuestion }: Props) {
  const denver = layout === 'denver';
  const [files, setFiles] = useState<File[]>([]);
  const [fileKey, setFileKey] = useState(0);
  const [phase, setPhase] = useState<Phase>('idle');
  const [response, setResponse] = useState<LegacyComparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [comparedRevision, setComparedRevision] = useState<number | null>(null);
  const [showAll, setShowAll] = useState(false);
  const run = useRef(0);

  useEffect(() => {
    // A different plan session starts from a clean panel; a comparison still going for the old one is ignored.
    run.current += 1;
    setFiles([]);
    setFileKey((key) => key + 1);
    setPhase('idle');
    setResponse(null);
    setError(null);
    setComparedRevision(null);
    setShowAll(false);
    return () => { run.current += 1; };
  }, [sessionId]);

  async function compare() {
    if (!files.length || phase === 'running') return;
    const mine = ++run.current;
    const revision = resultRevision;
    setPhase('running');
    setError(null);
    setResponse(null);
    try {
      const body = await compareWithLegacy(sessionId, denver ? files : files[0]);
      if (run.current !== mine) return;
      setResponse(body);
      setComparedRevision(revision);
      setShowAll(false);
      setPhase('done');
    } catch (e: unknown) {
      if (run.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
      setPhase('failed');
    }
  }

  function choose(chosen: File[]) {
    setFiles(denver ? chosen : chosen.slice(0, 1));
    // The reason a file was refused is about that file, not the next one.
    if (phase === 'failed') {
      setPhase('idle');
      setError(null);
    }
  }

  const panelRef = useRef<HTMLDivElement>(null);
  const acme = isAcmeMode();
  useLayoutEffect(() => {
    scrubContainerDom(panelRef.current, acme);
  });

  const running = phase === 'running';
  const stale = phase === 'done' && comparedRevision !== resultRevision;
  const ready = files.length > 0;
  const inputLabel = denver
    ? `Choose or drop the ${acme ? 'legacy router' : 'Legacy Router'} routed files (.csv or .xlsx)`
    : 'Choose or drop the Routed Order Summary (.xlsx)';

  return (
    <div ref={panelRef} className="legacy_router-panel">
      <h3><GitCompareArrows size={13} strokeWidth={2} aria-hidden /> Compare with {acme ? 'Legacy Router' : 'Legacy Router'}</h3>
      <p className="legacy_router-help">
        {denver
          ? 'Upload the files Legacy Router produced for this board, one for each batch (the routed CSV or the Routed Order Detail, not both). Your plan is not changed and the files are not kept.'
          : 'Upload the Routed Order Summary Legacy Router produced for this board. Your plan is not changed and the file is not kept.'}
      </p>
      <label className={`legacy_router-file${ready ? ' legacy_router-file--ready' : ''}`}>
        <input
          key={fileKey}
          className="legacy_router-file-input"
          type="file"
          accept={denver ? '.csv,.xlsx' : '.xlsx'}
          multiple={denver}
          aria-label={inputLabel}
          disabled={running}
          onChange={(e) => choose(Array.from(e.target.files ?? []))}
        />
        <span className="legacy_router-file-icon" aria-hidden><FileSpreadsheet size={17} strokeWidth={1.9} /></span>
        <span className="legacy_router-file-hint">{ready ? files.map((chosen) => chosen.name).join(', ') : `${inputLabel}…`}</span>
      </label>
      <button type="button" className="legacy_router-cta" disabled={!ready || running} aria-busy={running} onClick={compare}>
        {running ? 'Comparing…' : 'Compare'}
      </button>

      {running && (
        <div className="legacy_router-progress" role="status">
          {denver ? 'Reading the files and comparing them with your plan…' : 'Reading the summary and comparing it with your plan…'}
        </div>
      )}
      {phase === 'failed' && <div className="err" role="alert">{error}</div>}
      {phase === 'done' && response && (isDenver(response) ? (
        <DenverResult
          response={response}
          stale={stale}
          showAll={showAll}
          onToggleAll={() => setShowAll((open) => !open)}
          onOpenQuestion={onOpenQuestion}
        />
      ) : (
        <Result
          response={response}
          stale={stale}
          showAll={showAll}
          onToggleAll={() => setShowAll((open) => !open)}
          onOpenQuestion={onOpenQuestion}
        />
      ))}
    </div>
  );
}
