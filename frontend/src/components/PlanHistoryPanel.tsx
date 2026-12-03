import { useCallback, useEffect, useRef, useState } from 'react';
import { History } from 'lucide-react';
import { useDemoAction } from '../demo/bridge';
import { fetchPlanEvents } from '../services/apiClient';
import type { PlanEvent } from '../services/apiClient';

interface Props {
  sessionId: string;
  /** Changes whenever the plan does; the history is read again. */
  resultRevision: number;
}

const KIND_LABEL: Record<string, string> = {
  first_solve: 'First solve',
  resolve: 'Re-solve',
  router_edit: 'Route edit',
  staffing_change: 'Staffing',
  orders_appended: 'Orders added',
  approval: 'Approval',
  acknowledgement: 'Finding',
  export: 'Export',
};

export function kindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind.replace(/_/g, ' ').replace(/^./, (letter) => letter.toUpperCase());
}

/** A time of day for today's steps, and the date as well for an earlier day. */
export function formatWhen(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '';
  const time = at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (at.toDateString() === now.toDateString()) return time;
  return `${at.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${time}`;
}

const money = (n: number) => `$${Math.round(Math.abs(n)).toLocaleString('en-US')}`;
const count = (n: number, word: string) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;

export interface Change { text: string; good: boolean }

/** What one step did to the plan next to the step before it: fewer routes, less cost and fewer violation checks are good. */
export function changeFrom(before: PlanEvent['plan'], after: PlanEvent['plan']): Change[] {
  if (!before || !after) return [];
  const changes: Change[] = [];
  const routes = after.routes - before.routes;
  if (routes) changes.push({ text: `${routes < 0 ? '−' : '+'}${count(Math.abs(routes), 'route')}`, good: routes < 0 });
  const cost = after.cost_usd - before.cost_usd;
  if (Math.abs(cost) >= 1) changes.push({ text: `${cost < 0 ? '−' : '+'}${money(cost)}`, good: cost < 0 });
  const checks = after.violations - before.violations;
  if (checks) changes.push({ text: `${checks < 0 ? '−' : '+'}${count(Math.abs(checks), 'violation check')}`, good: checks < 0 });
  return changes;
}

interface Row { event: PlanEvent; changes: Change[] }

/** Newest first, each step compared with the last earlier step that carried the plan's numbers. */
export function rowsFor(events: PlanEvent[]): Row[] {
  const rows: Row[] = [];
  let before: PlanEvent['plan'];
  for (const event of events) {
    rows.push({ event, changes: changeFrom(before, event.plan) });
    if (event.plan) before = event.plan;
  }
  return rows.reverse();
}

/**
 * How the plan came to be: the first solve, every re-solve and what-if, each router edit, staffing save, approval,
 * accepted finding and download, with the plan's numbers after it. Read-only; it reads the plan-event log.
 */
export default function PlanHistoryPanel({ sessionId, resultRevision }: Props) {
  const [open, setOpen] = useState(false);
  const [events, setEvents] = useState<PlanEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const root = useRef<HTMLDetailsElement>(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setLoading(true);
    try {
      const body = await fetchPlanEvents(sessionId);
      if (latest.current !== mine) return;
      setEvents(body.events);
      setError(null);
    } catch (e: unknown) {
      if (latest.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (latest.current === mine) setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => () => { latest.current += 1; }, []);
  useEffect(() => { setEvents(null); setError(null); }, [sessionId]);
  // Every change to the plan is a step in its history, and the count in the title should stay right.
  useEffect(() => { void load(); }, [load, resultRevision]);

  useDemoAction('plan.openHistory', async () => {
    setOpen(true);
    await load();
    // The open panel is taller than the closed one the demo scrolled to, so bring it fully into view.
    window.requestAnimationFrame?.(() => root.current?.scrollIntoView?.({ block: 'center', behavior: 'smooth' }));
  });

  const rows = events ? rowsFor(events) : [];
  return (
    <details
      ref={root}
      className="history-panel"
      data-demo="plan-history"
      open={open}
      onToggle={(e) => {
        const next = e.currentTarget.open;
        setOpen(next);
        if (next && !open) void load();
      }}
    >
      <summary>
        <History size={13} strokeWidth={2} aria-hidden />
        <span>Plan history</span>
        {events && <span className="history-count" title={`${events.length} recorded step${events.length === 1 ? '' : 's'}`}>{events.length}</span>}
      </summary>
      <p className="history-help">
        Every step that shaped this plan, newest first, with the plan&rsquo;s numbers after it. Nothing here changes the plan.
      </p>
      {error && <div className="err" role="alert">The history could not be read. {error}</div>}
      {events && events.length === 0 && !error && <p className="history-empty">No steps recorded for this plan yet.</p>}
      {rows.length > 0 && (
        <ul className="history-list">
          {rows.map(({ event, changes }) => (
            <li key={event.id} className={`history-row history-row--${event.kind}`}>
              <div className="history-row-top">
                <span className="history-kind">{kindLabel(event.kind)}</span>
                <time dateTime={event.ts} title={new Date(event.ts).toLocaleString()}>{formatWhen(event.ts)}</time>
              </div>
              <p className="history-summary">{event.summary}</p>
              {event.plan && (
                <p className="history-plan">
                  <span>
                    {count(event.plan.routes, 'route')} · {Math.round(event.plan.miles).toLocaleString('en-US')} mi · ${Math.round(event.plan.cost_usd).toLocaleString('en-US')}
                    {event.plan.violations > 0 && ` · ${count(event.plan.violations, 'violation check')}`}
                  </span>
                  {changes.map((change) => (
                    <span key={change.text} className={`history-chip history-chip--${change.good ? 'good' : 'bad'}`}>{change.text}</span>
                  ))}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="history-foot">
        <button type="button" className="history-refresh" onClick={() => void load()} disabled={loading}>
          {loading ? 'Reading…' : 'Refresh'}
        </button>
        <span>Ids, counts and numbers only: no order lines and nothing you typed.</span>
      </div>
    </details>
  );
}
