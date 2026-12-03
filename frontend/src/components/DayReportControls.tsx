import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { FileSpreadsheet } from 'lucide-react';
import { compareDay, dayReportUrl } from '../services/apiClient';
import { isAcmeMode, scrubContainerDom } from '../utils/brandMode';
import type { DayCompareResponse, DaySide } from '../services/apiClient';
import type { OptimizationResult } from '../types';

interface Props {
  sessionId: string;
  result: OptimizationResult;
}

/** One session in today's report, as this browser remembers it. */
export interface DayEntry {
  sessionId: string;
  /** the legacy router's route group (RTE GP): FSH, FRZ, GRO or MIX; a session that plans two groups reads like FRZ+MIX. */
  group: string;
  /** The commodity the group names, for display: Fresh, Frozen, Grocery or Mix. */
  label: string;
}

// Fresh, Frozen and Grocery in the order the day is read, then Denver's Mix.
const GROUPS = ['FSH', 'FRZ', 'GRO', 'MIX'];
const GROUP_NAMES: Record<string, string> = { FSH: 'Fresh', FRZ: 'Frozen', GRO: 'Grocery', MIX: 'Mix' };
const COMMODITY_GROUP = { fresh: 'FSH', frozen: 'FRZ', grocery: 'GRO' } as const;

const rank = (group: string) => {
  const index = GROUPS.indexOf(group);
  return index < 0 ? GROUPS.length : index;
};
const byGroup = (a: string, b: string) => rank(a) - rank(b) || a.localeCompare(b);
const shortId = (sessionId: string) => sessionId.slice(0, 8);
const sessionsText = (n: number) => `${n} session${n === 1 ? '' : 's'}`;

export const dayReportKey = (dc: string, deliveryDate: string) => `acme.dayReport.v1:${dc}:${deliveryDate}`;

/** Where a plan sits in a delivery day's report: its DC, its delivery date and its route group. */
export function reportSlot(result: OptimizationResult): { dc: string; deliveryDate: string; group: string; label: string } {
  const dc = result.dc_context?.dc_code ?? result.depot?.location_code ?? 'unknown-dc';
  const deliveryDate = result.run_setup?.delivery_dates?.[0]
    ?? result.dc_context?.routing_session?.delivery_date
    ?? 'unknown-date';
  const commodity = result.run_setup?.route_commodity;
  const groups = commodity ? [COMMODITY_GROUP[commodity]] : result.dc_context?.routing_session?.route_groups ?? [];
  const named = (groups.length ? [...groups] : ['FSH']).sort(byGroup);
  return { dc, deliveryDate, group: named.join('+'), label: named.map((group) => GROUP_NAMES[group] ?? group).join(' + ') };
}

function readEntries(key: string): DayEntry[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(key) ?? '[]');
    return Array.isArray(parsed)
      ? parsed.filter((entry): entry is DayEntry => (
        typeof entry?.sessionId === 'string' && typeof entry?.group === 'string' && typeof entry?.label === 'string'
      ))
      : [];
  } catch {
    return [];
  }
}

const count = (n: number) => Math.round(n).toLocaleString('en-US');
const oneDecimal = (n: number) => n.toLocaleString('en-US', { maximumFractionDigits: 1 });
const signed = (n: number, format: (n: number) => string) => (n > 0 ? `+${format(n)}` : n < 0 ? `−${format(-n)}` : '0');

type Metric = 'trips' | 'stops' | 'miles' | 'hours' | 'weight' | 'cube';
const METRICS: { key: Metric; head: string; format: (n: number) => string }[] = [
  { key: 'trips', head: 'Trips', format: count },
  { key: 'stops', head: 'Stops', format: count },
  { key: 'miles', head: 'Miles', format: count },
  { key: 'hours', head: 'Hours', format: oneDecimal },
  { key: 'weight', head: 'Weight', format: count },
  { key: 'cube', head: 'Cube', format: count },
];

/** More trips, stops, miles or hours than Legacy Router is the warning and fewer is good; any other freight differs either way. */
function tone(metric: Metric, delta: number): 'good' | 'warn' {
  return delta < 0 && metric !== 'weight' && metric !== 'cube' ? 'good' : 'warn';
}

function Cell({ side, metric, format }: { side: DaySide; metric: Metric; format: (n: number) => string }) {
  const mine = side.pilot?.[metric] ?? null;
  const theirs = side.legacy_router?.[metric] ?? null;
  const delta = side.delta?.[metric] ?? null;
  return (
    <td className="legacy_router-num">
      <span>{mine === null ? '–' : format(mine)} / {theirs === null ? '–' : format(theirs)}</span>
      {delta !== null && delta !== 0 && (
        <small className={`day-delta day-delta--${tone(metric, delta)}`}>{signed(delta, format)}</small>
      )}
    </td>
  );
}

function Row({ label, side, total }: { label: string; side: DaySide; total?: boolean }) {
  return (
    <tr className={total ? 'day-compare-total' : undefined}>
      <th scope="row">{label}</th>
      {METRICS.map(({ key, format }) => <Cell key={key} side={side} metric={key} format={format} />)}
    </tr>
  );
}

function DayResult({ response }: { response: DayCompareResponse }) {
  const same = response.same_groups;
  return (
    <div className="day-compare-result">
      <table className="legacy_router-table day-compare-table" aria-label="The day against the legacy router's Daily Routing Summary">
        <thead>
          <tr>
            <th scope="col">Route group</th>
            {METRICS.map(({ key, head }) => <th key={key} scope="col" className="legacy_router-num">{head}</th>)}
          </tr>
        </thead>
        <tbody>
          {response.groups.map((group) => <Row key={group.group} label={`${group.name} (${group.group})`} side={group} />)}
          <Row label="Day total" side={response.total} total />
          {same && <Row label={`Same groups only (${same.groups.join(', ')})`} side={same} />}
        </tbody>
      </table>
      <p className="legacy_router-basis">
        <span>Each cell reads Copilot / Legacy Router, with the difference under it. Each commodity is its own row.</span>
      </p>
      <p className="day-compare-cost">
        Day cost, Copilot&rsquo;s own: <strong>${count(response.pilot_cost_usd)}</strong>
        {!response.release_ready && ' (a draft: some sessions are not release ready)'}
      </p>
      {response.notes.map((note) => <p key={note} className="legacy_router-basis"><span>{note}</span></p>)}
    </div>
  );
}

function DayCompare({ ids }: { ids: string[] }) {
  const [file, setFile] = useState<File | null>(null);
  const [running, setRunning] = useState(false);
  const [response, setResponse] = useState<DayCompareResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = useRef(0);
  const sessions = ids.join(',');

  useEffect(() => {
    // Another set of sessions is another day's look: an answer for the old set, or one still on its way, is dropped.
    run.current += 1;
    setRunning(false);
    setResponse(null);
    setError(null);
    return () => { run.current += 1; };
  }, [sessions]);

  async function compare() {
    if (!file || !ids.length || running) return;
    const mine = ++run.current;
    setRunning(true);
    setError(null);
    setResponse(null);
    try {
      const body = await compareDay(ids, file);
      if (run.current !== mine) return;
      setResponse(body);
    } catch (e: unknown) {
      if (run.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (run.current === mine) setRunning(false);
    }
  }

  const compareRef = useRef<HTMLDivElement>(null);
  const acme = isAcmeMode();
  useLayoutEffect(() => {
    scrubContainerDom(compareRef.current, acme);
  });

  const label = 'Choose or drop the Daily Routing Summary (.xlsx)';
  return (
    <div ref={compareRef} className="day-compare">
      <h5 aria-level={3}>Compare the day with {acme ? 'Legacy Router' : 'Legacy Router'}</h5>
      <p className="day-report-help">
        Upload Legacy Router&rsquo;s Daily Routing Summary for the day. Each commodity is set beside its rows in it. Your
        plans are not changed and the file is not kept.
      </p>
      <label className={`legacy_router-file${file ? ' legacy_router-file--ready' : ''}`}>
        <input
          className="legacy_router-file-input"
          type="file"
          accept=".xlsx"
          aria-label={label}
          disabled={running}
          onChange={(event) => {
            setFile(event.target.files?.[0] ?? null);
            setError(null);
          }}
        />
        <span className="legacy_router-file-icon" aria-hidden><FileSpreadsheet size={17} strokeWidth={1.9} /></span>
        <span className="legacy_router-file-hint">{file ? file.name : `${label}…`}</span>
      </label>
      <button
        type="button"
        className="legacy_router-cta"
        disabled={!file || !ids.length || running}
        aria-busy={running}
        onClick={compare}
      >
        {running ? 'Comparing…' : 'Compare the day'}
      </button>
      {!ids.length && <p className="day-report-help">Add a session to today&rsquo;s report first.</p>}
      {error && <div className="err" role="alert">{error}</div>}
      {response && <DayResult response={response} />}
    </div>
  );
}

/**
 * Today's report: Acme asked for one report for the whole delivery day, each commodity session added
 * as it is finalized and listed on its own. The sessions chosen are remembered in this browser for the delivery date
 * and DC, so the Fresh session finalized in the afternoon is still there when the Grocery session is finalized in the
 * evening. A day holds one session for each route group, so adding a session replaces the one before it for the same
 * group; the server checks the same and says why when it refuses a choice.
 */
export default function DayReportControls({ sessionId, result }: Props) {
  const slot = reportSlot(result);
  const key = dayReportKey(slot.dc, slot.deliveryDate);
  const [entries, setEntries] = useState<DayEntry[]>(() => readEntries(key));
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    // Another plan may belong to another delivery day or DC, which keeps its own list.
    setEntries(readEntries(key));
    setNotice(null);
  }, [key]);

  const listed = [...entries].sort((a, b) => byGroup(a.group, b.group));
  const inReport = entries.some((entry) => entry.sessionId === sessionId);
  const ids = listed.map((entry) => entry.sessionId);

  function save(next: DayEntry[]) {
    setEntries(next);
    try {
      window.localStorage.setItem(key, JSON.stringify(next));
    } catch {
      // Storage is unavailable: the list lasts until the page is reloaded.
    }
  }

  function toggle() {
    if (inReport) {
      save(entries.filter((entry) => entry.sessionId !== sessionId));
      setNotice(null);
      return;
    }
    const replaced = entries.find((entry) => entry.group === slot.group);
    save([...entries.filter((entry) => entry.group !== slot.group), { sessionId, group: slot.group, label: slot.label }]);
    setNotice(replaced
      ? `This replaces the ${replaced.label} session ${shortId(replaced.sessionId)}: a day's report lists each commodity once.`
      : null);
  }

  function remove(entry: DayEntry) {
    save(entries.filter((other) => other.sessionId !== entry.sessionId));
    setNotice(null);
  }

  return (
    <div className="day-report" data-demo="day-report">
      <h5 aria-level={3}>Today&rsquo;s report</h5>
      <p className="day-report-help">
        Add each routing session as you finish it. One workbook then lists Fresh, Frozen and Grocery together, each
        commodity on its own sheets and in its own block of the Daily Routing Summary.
      </p>
      <label className="day-report-toggle">
        <input type="checkbox" checked={inReport} onChange={toggle} />
        <span>{"Add to today's report"}</span>
      </label>
      {listed.length > 0 && (
        <ul className="day-report-entries" aria-label="Sessions in today's report">
          {listed.map((entry) => (
            <li key={entry.sessionId}>
              <span>
                <span className="day-report-group">{entry.group}</span> {entry.label} · session {shortId(entry.sessionId)}
                {entry.sessionId === sessionId ? ' (this plan)' : ''}
              </span>
              <button
                type="button"
                aria-label={`Remove the ${entry.label} session ${shortId(entry.sessionId)} from today's report`}
                onClick={() => remove(entry)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      {notice && <p className="day-report-notice" role="status">{notice}</p>}

      {ids.length > 0 ? (
        <a className="dl-card" href={dayReportUrl(ids)} download>
          <span className="dl-icon" aria-hidden>📋</span>
          <span className="dl-text">
            <span className="dl-title">{`Download day report (${sessionsText(ids.length)})`}</span>
            <span className="dl-sub">{listed.map((entry) => entry.label).join(' · ')} · one workbook, each commodity on its own</span>
          </span>
          <span className="dl-arrow" aria-hidden>↓</span>
        </a>
      ) : (
        <button type="button" className="dl-card dl-card-disabled" disabled>
          <span className="dl-icon" aria-hidden>📋</span>
          <span className="dl-text">
            <span className="dl-title">{`Download day report (${sessionsText(0)})`}</span>
            <span className="dl-sub">Add a session to start today&rsquo;s report</span>
          </span>
        </button>
      )}

      <DayCompare ids={ids} />
    </div>
  );
}
