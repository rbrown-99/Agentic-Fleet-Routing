import { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { fetchActivity } from '../services/apiClient';
import type { ActivityDc, ActivityResponse, ActivityRun, ActivityWeek } from '../services/apiClient';

const RUNS_SHOWN = 10;
/** A DC with no run for this many days is flagged as quiet. */
const QUIET_DAYS = 3;
const TIME_ZONE = 'America/Denver';

const STATUS_LABEL: Record<string, string> = {
  release_ready: 'Release ready',
  action_required: 'Action required',
};

export function statusLabel(status: string | null): string {
  if (!status) return '–';
  return STATUS_LABEL[status] ?? status.replace(/_/g, ' ').replace(/^./, (letter) => letter.toUpperCase());
}

const ORIGIN_LABEL: Record<string, string> = { engineering: 'Engineering', demo: 'Demo' };

/** What a run made outside the teams' routing is called when such runs are shown: its origin, or untagged when it has none. */
export function originLabel(origin: string | null): string {
  return origin ? ORIGIN_LABEL[origin] ?? origin : 'Untagged';
}

export function daysAgo(days: number | null): string {
  if (days === null) return '';
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  return `${days} days ago`;
}

/** A date-only value such as 2026-11-02 as "Nov 2", with no time zone shift. */
export function formatDay(isoDay: string): string {
  const [year, month, day] = isoDay.split('-').map(Number);
  if (!year || !month || !day) return isoDay;
  return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

/** An instant on the Mountain clock: "Mon, Nov 2, 9:14 AM". */
export function formatWhen(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '';
  return at.toLocaleString('en-US', {
    weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: TIME_ZONE,
  });
}

const count = (value: number | null) => (value === null ? '–' : value.toLocaleString('en-US'));
const money = (value: number | null) => (value === null ? '–' : `$${Math.round(value).toLocaleString('en-US')}`);
const miles = (value: number | null) => (value === null ? '–' : Math.round(value).toLocaleString('en-US'));

function Stat({ label, value, title }: { label: string; value: number | null; title?: string }) {
  return (
    <div className="act-stat" title={title}>
      <dt>{label}</dt>
      <dd>{count(value)}</dd>
    </div>
  );
}

function WeekTiles({ title, week, trackingSince }: { title: string; week: ActivityWeek | undefined; trackingSince: string }) {
  if (!week) return null;
  const from = week.partial ? trackingSince : week.week_start;
  const counted = week.partial ? `, counted from ${formatDay(trackingSince)}` : '';
  return (
    <div className="act-tile-group" role="group" aria-label={`${title}, week of ${formatDay(week.week_start)}${counted}`}>
      <h4>{title} <span>(from {formatDay(from)})</span></h4>
      <dl className="act-tiles">
        <Stat label="Runs" value={week.runs} title={week.tracked ? undefined : 'Not tracked yet'} />
        <Stat label="Exported" value={week.exports} title="Plans downloaded this week" />
        <Stat label="Boards" value={week.boards} title="Distinct delivery days among the week's runs" />
        <Stat label="Answers" value={week.answers} title="Answers posted on the Questions tab" />
      </dl>
    </div>
  );
}

function Standing({ dc }: { dc: ActivityDc }) {
  if (dc.last_run_at === null) {
    return <span className="act-chip act-chip--quiet">No runs since tracking began</span>;
  }
  const days = dc.days_since_last_run ?? 0;
  return days >= QUIET_DAYS
    ? <span className="act-chip act-chip--quiet">Quiet for {days} days</span>
    : <span className="act-chip act-chip--active">Active</span>;
}

function RunRow({ run, showOrigin }: { run: ActivityRun; showOrigin: boolean }) {
  return (
    <tr>
      <td>
        <time dateTime={run.started_at}>{formatWhen(run.started_at)}</time>
        {showOrigin && run.origin !== 'team' && <span className="act-origin">{originLabel(run.origin)}</span>}
      </td>
      <td>{run.board_dates.length ? run.board_dates.map(formatDay).join(', ') : '–'}</td>
      <td className="act-num">{count(run.routes)}</td>
      <td className="act-num">{miles(run.miles)}</td>
      <td className="act-num">{money(run.cost_usd)}</td>
      <td>{statusLabel(run.status)}</td>
      <td className="act-num">{run.exports > 0 ? 'Yes' : 'No'}</td>
    </tr>
  );
}

function DcCard({ dc, includeHidden, trackingSince }: { dc: ActivityDc; includeHidden: boolean; trackingSince: string }) {
  const [all, setAll] = useState(false);
  const runs = all ? dc.recent_runs : dc.recent_runs.slice(0, RUNS_SHOWN);
  const headingId = `activity-${dc.id}`;
  return (
    <section className="act-card" aria-labelledby={headingId}>
      <div className="act-card-head">
        <h2 id={headingId}>{dc.name}</h2>
        <Standing dc={dc} />
      </div>

      <p className="act-last">
        {dc.last_run_at === null ? (
          'No team run has been recorded yet.'
        ) : (
          <>Last run <strong>{formatWhen(dc.last_run_at)}</strong> <span>({daysAgo(dc.days_since_last_run)})</span></>
        )}
      </p>

      <div className="act-tile-row">
        <WeekTiles title="This week" week={dc.weeks[0]} trackingSince={trackingSince} />
        <WeekTiles title="Last week" week={dc.weeks[1]} trackingSince={trackingSince} />
      </div>

      <h3>Week by week</h3>
      <div className="act-scroll">
        <table className="act-table">
          <thead>
            <tr>
              <th scope="col">Week of</th>
              <th scope="col" className="act-num">Runs</th>
              <th scope="col" className="act-num" title="A plan solved again after its first solve">Re-solves</th>
              <th scope="col" className="act-num" title="Plans downloaded in the week">Exported</th>
              <th scope="col" className="act-num" title="Distinct delivery days among the week's runs">Boards</th>
              <th scope="col" className="act-num" title="Answers posted on the Questions tab">Answers</th>
            </tr>
          </thead>
          <tbody>
            {dc.weeks.map((week) => (
              <tr key={week.week_start} className={week.tracked ? undefined : 'act-untracked'}>
                <th scope="row">
                  {formatDay(week.week_start)}
                  {week.partial && <span className="act-partial"> (from {formatDay(trackingSince)})</span>}
                </th>
                <td className="act-num">{count(week.runs)}</td>
                <td className="act-num">{count(week.resolves)}</td>
                <td className="act-num">{count(week.exports)}</td>
                <td className="act-num">{count(week.boards)}</td>
                <td className="act-num">{count(week.answers)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h3>Recent runs</h3>
      {runs.length === 0 ? (
        <p className="act-empty">No runs to list yet.</p>
      ) : (
        <>
          <div className="act-scroll">
            <table className="act-table act-runs">
              <thead>
                <tr>
                  <th scope="col">Started (Mountain)</th>
                  <th scope="col">Board day</th>
                  <th scope="col" className="act-num">Routes</th>
                  <th scope="col" className="act-num">Miles</th>
                  <th scope="col" className="act-num">Cost</th>
                  <th scope="col">Status</th>
                  <th scope="col" className="act-num">Exported</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => <RunRow key={run.run_id + run.started_at} run={run} showOrigin={includeHidden} />)}
              </tbody>
            </table>
          </div>
          {dc.recent_runs.length > RUNS_SHOWN && (
            <button type="button" className="act-more" onClick={() => setAll((current) => !current)}>
              {all ? `Show the latest ${RUNS_SHOWN}` : `Show all ${dc.recent_runs.length}`}
            </button>
          )}
        </>
      )}
    </section>
  );
}

/** What was left out of the counts, in one plain sentence; empty when nothing was. */
export function leftOut(data: ActivityResponse): string {
  const { engineering, demo, untagged } = data.non_team_runs;
  const parts: string[] = [];
  if (engineering) parts.push(`${engineering} engineering ${engineering === 1 ? 'run' : 'runs'}`);
  if (demo) parts.push(`${demo} Demo-tab or sample ${demo === 1 ? 'run' : 'runs'}`);
  if (untagged) parts.push(`${untagged} ${untagged === 1 ? 'run' : 'runs'} with no mark`);
  if (data.unattributed_runs) parts.push(`${data.unattributed_runs} with no DC`);
  return parts.join(', ');
}

/**
 * How much routing each DC's team does in the tool, week by week: the last run, this week against last, the weeks
 * before and the latest runs. Read-only; it reads GET /api/activity, which counts the team's runs and leaves out our
 * own checks and the Demo tab.
 */
export default function ActivityPage() {
  const [data, setData] = useState<ActivityResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [includeHidden, setIncludeHidden] = useState(false);
  const latest = useRef(0);

  const load = useCallback(async (hidden: boolean) => {
    const mine = ++latest.current;
    setLoading(true);
    try {
      const body = await fetchActivity({ includeHidden: hidden });
      if (latest.current !== mine) return;
      setData(body);
      setError(null);
    } catch (e: unknown) {
      if (latest.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (latest.current === mine) setLoading(false);
    }
  }, []);

  useEffect(() => () => { latest.current += 1; }, []);
  useEffect(() => { void load(includeHidden); }, [load, includeHidden]);

  const apart = data ? leftOut(data) : '';
  const general = data?.answers_available ? data.general_feedback : [];
  return (
    <div className="page act-page">
      <section className="page-hero act-hero" aria-labelledby="activity-title">
        <p className="act-eyebrow">Activity</p>
        <h1 id="activity-title">Pilot activity</h1>
        <p>
          How many routing runs each distribution center has started in this tool, week by week. Weeks run Monday to
          Sunday on Mountain Time. A run is a plan&apos;s first solve; a plan counts as exported when it was downloaded.
        </p>
        <div className="act-hero-meta">
          {data && <span>Updated {formatWhen(data.generated_at)}</span>}
          {data && <span>Counting since {formatDay(data.tracking_since)}</span>}
          <button type="button" className="act-refresh" onClick={() => void load(includeHidden)} aria-busy={loading}>
            <RefreshCw size={14} aria-hidden /> {loading && data ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </section>

      {error && (
        <div className="act-error" role="alert">
          <p>{error}</p>
          <button type="button" className="act-refresh" onClick={() => void load(includeHidden)}>Try again</button>
        </div>
      )}
      {loading && !data && !error && <p role="status">Loading activity…</p>}

      {data && (
        <>
          {data.events_complete === false && (
            <p className="act-warning" role="status">
              Some runs may be missing: the log held more events than could be read at once, so the counts below may be
              too low.
            </p>
          )}
          <div className="act-grid">
            {data.dcs.map((dc) => (
              <DcCard key={dc.id} dc={dc} includeHidden={data.include_hidden} trackingSince={data.tracking_since} />
            ))}
          </div>

          {general.length > 0 && (
            <p className="act-general">
              Feedback not tied to a DC, posted on the Questions tab: <strong>{count(general[0]?.answers ?? null)}</strong> this
              week, <strong>{count(general[1]?.answers ?? null)}</strong> last week.
            </p>
          )}

          <section className="act-notes" aria-label="What is counted">
            <p>
              Runs are counted from {formatDay(data.tracking_since)}, the first full day after runs began to be marked as
              the teams&apos; own. A week that starts before then is partial, and earlier weeks show – for runs. Answers
              on the Questions tab go back further.
            </p>
            <p>
              {data.include_hidden ? 'Showing every run, including ' : 'Not counted: '}
              {apart || 'none so far'}.
            </p>
            <label className="act-toggle">
              <input type="checkbox" checked={includeHidden} onChange={(event) => setIncludeHidden(event.target.checked)} />
              Include runs that are not the teams&apos; own
            </label>
          </section>
        </>
      )}
    </div>
  );
}
