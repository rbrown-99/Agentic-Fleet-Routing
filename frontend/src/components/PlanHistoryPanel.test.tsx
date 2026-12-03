import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchPlanEvents } from '../services/apiClient';
import type { PlanEvent, PlanEventsResponse } from '../services/apiClient';
import PlanHistoryPanel, { changeFrom, formatWhen, kindLabel, rowsFor } from './PlanHistoryPanel';

vi.mock('../services/apiClient', () => ({ fetchPlanEvents: vi.fn() }));

const plan = (routes: number, cost_usd: number, violations: number, status = 'action_required') =>
  ({ routes, miles: 19976.4, cost_usd, violations, status });

const first: PlanEvent = {
  id: 's1:evt:1', seq: 1, ts: '2026-10-28T15:41:03.120+00:00', kind: 'first_solve',
  summary: 'First solve of the plan from uploaded files (thorough search)', plan: plan(21, 78311.2, 1),
};
const whatIf: PlanEvent = {
  id: 's1:evt:2', seq: 2, ts: '2026-10-28T15:44:10.000+00:00', kind: 'resolve',
  summary: 'What-if re-solve: capacity +5%', plan: plan(20, 75521.4, 0, 'release_ready'),
};
const download: PlanEvent = {
  id: 's1:evt:3', seq: 3, ts: '2026-10-28T15:50:00.000+00:00', kind: 'export',
  summary: 'Downloaded the manifest workbook', plan: plan(20, 75521.4, 0, 'release_ready'),
};

const body = (events: PlanEvent[]): PlanEventsResponse => ({ session_id: 's1', count: events.length, events, source: 'log' });

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

describe('PlanHistoryPanel', () => {
  beforeEach(() => { vi.mocked(fetchPlanEvents).mockReset(); });

  it('reads the history when the plan appears, keeps it folded and shows the count', async () => {
    vi.mocked(fetchPlanEvents).mockResolvedValue(body([first, whatIf, download]));
    const { container } = render(<PlanHistoryPanel sessionId="s1" resultRevision={1} />);
    expect(await screen.findByText('3')).toBeVisible();
    expect(fetchPlanEvents).toHaveBeenCalledWith('s1');
    expect(container.querySelector('details')).not.toHaveAttribute('open');
    expect(container.querySelector('details')).toHaveAttribute('data-demo', 'plan-history');
    expect(screen.getByText('Plan history')).toBeInTheDocument();
  });

  it('lists the newest step first with the plan after it and what the step changed', async () => {
    vi.mocked(fetchPlanEvents).mockResolvedValue(body([first, whatIf, download]));
    const { container } = render(<PlanHistoryPanel sessionId="s1" resultRevision={1} />);
    await screen.findByText('3');
    fireEvent.click(screen.getByText('Plan history'));

    const rows = within(container.querySelector('.history-list') as HTMLElement).getAllByRole('listitem');
    expect(rows.map((row) => within(row).getByText(/^(First solve|Re-solve|Export)$/).textContent)).toEqual(['Export', 'Re-solve', 'First solve']);
    expect(within(rows[2]).getByText('First solve of the plan from uploaded files (thorough search)')).toBeVisible();
    expect(within(rows[2]).getByText(/21 routes · 19,976 mi · \$78,311 · 1 violation check$/)).toBeVisible();
    expect(rows[2].querySelectorAll('.history-chip')).toHaveLength(0);

    expect(within(rows[1]).getByText('What-if re-solve: capacity +5%')).toBeVisible();
    expect(within(rows[1]).getByText(/20 routes · 19,976 mi · \$75,521$/)).toBeVisible();
    expect(within(rows[1]).getByText('−1 route')).toHaveClass('history-chip--good');
    expect(within(rows[1]).getByText('−$2,790')).toHaveClass('history-chip--good');
    expect(within(rows[1]).getByText('−1 violation check')).toHaveClass('history-chip--good');

    // a download does not move the plan, so it shows no change
    expect(rows[0].querySelectorAll('.history-chip')).toHaveLength(0);
    expect(rows[0].querySelector('time')).toHaveAttribute('datetime', '2026-10-28T15:50:00.000+00:00');
  });

  it('reads it again when the plan changes and when asked, and says it is reading', async () => {
    vi.mocked(fetchPlanEvents).mockResolvedValueOnce(body([first]));
    const { rerender } = render(<PlanHistoryPanel sessionId="s1" resultRevision={1} />);
    expect(await screen.findByText('1')).toBeVisible();

    vi.mocked(fetchPlanEvents).mockResolvedValueOnce(body([first, whatIf]));
    rerender(<PlanHistoryPanel sessionId="s1" resultRevision={2} />);
    expect(await screen.findByText('2')).toBeVisible();

    const pending = deferred<PlanEventsResponse>();
    vi.mocked(fetchPlanEvents).mockReturnValueOnce(pending.promise);
    fireEvent.click(screen.getByText('Plan history'));
    expect(await screen.findByRole('button', { name: 'Reading…' })).toBeDisabled();
    await act(async () => { pending.resolve(body([first, whatIf, download])); await pending.promise; });
    expect(await screen.findByText('3')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
    expect(fetchPlanEvents).toHaveBeenCalledTimes(3);
  });

  it('says so when nothing has been recorded and when the history cannot be read', async () => {
    vi.mocked(fetchPlanEvents).mockResolvedValueOnce(body([]));
    render(<PlanHistoryPanel sessionId="s1" resultRevision={1} />);
    expect(await screen.findByText('No steps recorded for this plan yet.')).toBeInTheDocument();

    vi.mocked(fetchPlanEvents).mockRejectedValueOnce(new Error('plan history failed (HTTP 503 on /api/sessions/s1/events)'));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The history could not be read. plan history failed (HTTP 503');
    expect(screen.queryByText('No steps recorded for this plan yet.')).not.toBeInTheDocument();

    vi.mocked(fetchPlanEvents).mockResolvedValueOnce(body([first]));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(await screen.findByText('1')).toBeVisible();
  });

  it('starts clean for another plan and ignores a reply that arrives late for the old one', async () => {
    const late = deferred<PlanEventsResponse>();
    vi.mocked(fetchPlanEvents).mockReturnValueOnce(late.promise);
    const { rerender } = render(<PlanHistoryPanel sessionId="s1" resultRevision={1} />);

    vi.mocked(fetchPlanEvents).mockResolvedValueOnce({ ...body([whatIf]), session_id: 's2' });
    rerender(<PlanHistoryPanel sessionId="s2" resultRevision={1} />);
    expect(await screen.findByText('1')).toBeVisible();

    await act(async () => { late.resolve(body([first, whatIf, download])); await late.promise; });
    expect(screen.getByText('1')).toBeVisible();
    expect(screen.queryByText('3')).not.toBeInTheDocument();
  });
});

describe('plan history helpers', () => {
  it('labels every kind of step and makes a label for one it does not know', () => {
    expect(kindLabel('first_solve')).toBe('First solve');
    expect(kindLabel('staffing_change')).toBe('Staffing');
    expect(kindLabel('acknowledgement')).toBe('Finding');
    expect(kindLabel('some_new_kind')).toBe('Some new kind');
  });

  it('shows a change only where a figure moved, and green only when it fell', () => {
    expect(changeFrom(plan(21, 78311, 1), plan(21, 78311.4, 1))).toEqual([]);
    expect(changeFrom(undefined, plan(21, 78311, 1))).toEqual([]);
    expect(changeFrom(plan(20, 75000, 0), plan(21, 75420, 2))).toEqual([
      { text: '+1 route', good: false },
      { text: '+$420', good: false },
      { text: '+2 violation checks', good: false },
    ]);
    expect(changeFrom(plan(21, 78000, 1), plan(19, 77999.6, 1))).toEqual([{ text: '−2 routes', good: true }]);
  });

  it('compares each step with the last earlier step that carried the plan, newest first', () => {
    const noPlan: PlanEvent = { id: 'x', seq: 2, ts: first.ts, kind: 'acknowledgement', summary: 'Accepted CUBE_EXCEEDED on R01' };
    const rows = rowsFor([first, noPlan, whatIf]);
    expect(rows.map((row) => row.event.id)).toEqual([whatIf.id, 'x', first.id]);
    expect(rows[0].changes.map((change) => change.text)).toEqual(['−1 route', '−$2,790', '−1 violation check']);
    expect(rows[1].changes).toEqual([]);
  });

  it('writes today\'s steps as a time and an earlier day with its date', () => {
    const now = new Date(2026, 9, 28, 18, 0, 0);
    const today = new Date(2026, 9, 28, 9, 5, 0).toISOString();
    const earlier = new Date(2026, 9, 27, 9, 5, 0).toISOString();
    expect(formatWhen(today, now)).not.toMatch(/Oct/);
    expect(formatWhen(earlier, now)).toMatch(/Oct 27/);
    expect(formatWhen('not a date', now)).toBe('');
  });
});
