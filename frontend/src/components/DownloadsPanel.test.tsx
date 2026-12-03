import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { OptimizationResult } from '../types';
import { compareDay } from '../services/apiClient';
import type { DayCompareResponse, DayFigures } from '../services/apiClient';
import DownloadsPanel from './DownloadsPanel';
import { dayReportKey } from './DayReportControls';

vi.mock('../services/apiClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/apiClient')>()),
  compareDay: vi.fn(),
}));

function plan(status: 'action_required' | 'release_ready'): OptimizationResult {
  const released = status === 'release_ready';
  return {
    routes: [],
    exceptions: [],
    readiness: {
      status,
      release_ready: released,
      action_route_ids: released ? [] : ['R03'],
      violation_checks: released ? 0 : 2,
      provisional_relay_route_ids: [],
      relay_artifact_route_ids: [],
    },
  } as unknown as OptimizationResult;
}

describe('DownloadsPanel routed trips summary', () => {
  it('offers the Legacy Router-layout workbook right after the manifest workbook', () => {
    render(<DownloadsPanel result={plan('release_ready')} sessionId="session-1" />);

    const card = screen.getByText('Routed trips summary (.xlsx)').closest('a');
    expect(card).toHaveAttribute('href', '/api/runs/session-1/routed-trips.xlsx');
    expect(card).toHaveAttribute('download');
    expect(card).toHaveTextContent('🚚');
    expect(card).toHaveTextContent('Standard dispatch layout · trips, routed order summary and daily routing summary');
    expect(screen.getByText('Manifest workbook (.xlsx)').closest('a')?.nextElementSibling).toBe(card);
  });

  it('stays downloadable while the plan is a draft, and says so', () => {
    const { container } = render(<DownloadsPanel result={plan('action_required')} sessionId="session-1" />);

    const card = screen.getByText('Draft routed trips summary (.xlsx)').closest('a');
    expect(card).toHaveAttribute('href', '/api/runs/session-1/routed-trips.xlsx');
    expect(screen.queryByText('Routed trips summary (.xlsx)')).not.toBeInTheDocument();
    // Only the driver artifacts are locked; review exports like this one stay open.
    expect(container.querySelectorAll('[aria-disabled="true"]')).toHaveLength(2);
  });

  it('names the blocking routes when a locked card is hovered', () => {
    const { container } = render(<DownloadsPanel result={plan('action_required')} sessionId="session-1" />);

    const locked = container.querySelectorAll('[aria-disabled="true"]');
    expect(locked).toHaveLength(2);
    locked.forEach((card) => {
      expect(card).toHaveAttribute('title', 'Resolve 2 violation checks on route R03 before generating driver artifacts.');
    });
  });

  it('renders nothing without a session', () => {
    const { container } = render(<DownloadsPanel result={plan('release_ready')} />);

    expect(container).toBeEmptyDOMElement();
  });
});

const FRESH = 'f1f1f1f1-1111';
const FROZEN = 'a2a2a2a2-2222';
const GROCERY = 'c3c3c3c3-3333';
const DAY_KEY = dayReportKey('slc', '2026-11-18');

/** A plan for one commodity session of the delivery day Nov 18 at SLC. */
function dayPlan(commodity: 'fresh' | 'frozen' | 'grocery', status: 'action_required' | 'release_ready' = 'release_ready') {
  return {
    ...plan(status),
    dc_context: { dc_code: 'slc' },
    run_setup: { delivery_dates: ['2026-11-18'], route_commodity: commodity },
  } as unknown as OptimizationResult;
}

const stored = () => JSON.parse(window.localStorage.getItem(DAY_KEY) ?? 'null');
const addToReport = () => screen.getByRole('checkbox', { name: "Add to today's report" });
const reportLink = (name: RegExp) => screen.getByRole('link', { name });

describe('DownloadsPanel day report', () => {
  beforeEach(() => { window.localStorage.clear(); });
  afterEach(() => { window.localStorage.clear(); });

  it('starts empty, and adding a session remembers it under the delivery date and DC with its route group', () => {
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);

    expect(addToReport()).not.toBeChecked();
    const none = screen.getByRole('button', { name: /Download day report \(0 sessions\)/ });
    expect(none).toBeDisabled();

    fireEvent.click(addToReport());
    expect(addToReport()).toBeChecked();
    expect(reportLink(/Download day report \(1 session\)/)).toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${FRESH}`);
    expect(reportLink(/Download day report/)).toHaveAttribute('download');
    expect(stored()).toEqual([{ sessionId: FRESH, group: 'FSH', label: 'Fresh' }]);
    expect(window.localStorage.getItem(dayReportKey('slc', '2026-11-19'))).toBeNull();

    fireEvent.click(addToReport());
    expect(addToReport()).not.toBeChecked();
    expect(screen.getByRole('button', { name: /Download day report \(0 sessions\)/ })).toBeDisabled();
    expect(stored()).toEqual([]);
  });

  it("lists the day's sessions as they are finalized, each commodity on its own, in Fresh, Frozen, Grocery order", () => {
    window.localStorage.setItem(DAY_KEY, JSON.stringify([{ sessionId: FROZEN, group: 'FRZ', label: 'Frozen' }]));
    const first = render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);
    expect(reportLink(/Download day report \(1 session\)/)).toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${FROZEN}`);
    fireEvent.click(addToReport());
    first.unmount();

    // The Grocery session is finalized last, in the same browser: the earlier two are still there.
    render(<DownloadsPanel result={dayPlan('grocery')} sessionId={GROCERY} />);
    expect(addToReport()).not.toBeChecked();
    fireEvent.click(addToReport());
    expect(reportLink(/Download day report \(3 sessions\)/))
      .toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${FRESH},${FROZEN},${GROCERY}`);
    const entries = within(screen.getByRole('list', { name: "Sessions in today's report" })).getAllByRole('listitem');
    expect(entries.map((entry) => entry.textContent)).toEqual([
      'FSH Fresh · session f1f1f1f1Remove',
      'FRZ Frozen · session a2a2a2a2Remove',
      'GRO Grocery · session c3c3c3c3 (this plan)Remove',
    ]);
    expect(reportLink(/Download day report/)).toHaveTextContent('Fresh · Frozen · Grocery');
  });

  it('keeps one session for each commodity: a second Fresh session replaces the first and says so', () => {
    window.localStorage.setItem(DAY_KEY, JSON.stringify([
      { sessionId: FRESH, group: 'FSH', label: 'Fresh' },
      { sessionId: FROZEN, group: 'FRZ', label: 'Frozen' },
    ]));
    const rerun = 'd4d4d4d4-4444';
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={rerun} />);

    fireEvent.click(addToReport());
    expect(screen.getByRole('status')).toHaveTextContent('This replaces the Fresh session f1f1f1f1');
    expect(stored()).toEqual([
      { sessionId: FROZEN, group: 'FRZ', label: 'Frozen' },
      { sessionId: rerun, group: 'FSH', label: 'Fresh' },
    ]);
    expect(reportLink(/Download day report \(2 sessions\)/))
      .toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${rerun},${FROZEN}`);
  });

  it('removes a session from the list with its Remove button', () => {
    window.localStorage.setItem(DAY_KEY, JSON.stringify([
      { sessionId: FRESH, group: 'FSH', label: 'Fresh' },
      { sessionId: FROZEN, group: 'FRZ', label: 'Frozen' },
    ]));
    render(<DownloadsPanel result={dayPlan('grocery')} sessionId={GROCERY} />);

    fireEvent.click(screen.getByRole('button', { name: "Remove the Fresh session f1f1f1f1 from today's report" }));
    expect(stored()).toEqual([{ sessionId: FROZEN, group: 'FRZ', label: 'Frozen' }]);
    expect(reportLink(/Download day report \(1 session\)/)).toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${FROZEN}`);
  });

  it("does not mix delivery days or DCs: another day's list is left alone", () => {
    window.localStorage.setItem(dayReportKey('slc', '2026-11-17'), JSON.stringify([{ sessionId: FROZEN, group: 'FRZ', label: 'Frozen' }]));
    window.localStorage.setItem(DAY_KEY, 'not json');
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);

    expect(screen.queryByRole('list', { name: "Sessions in today's report" })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Download day report \(0 sessions\)/ })).toBeDisabled();
    fireEvent.click(addToReport());
    expect(stored()).toEqual([{ sessionId: FRESH, group: 'FSH', label: 'Fresh' }]);
    expect(JSON.parse(window.localStorage.getItem(dayReportKey('slc', '2026-11-17')) ?? 'null'))
      .toEqual([{ sessionId: FROZEN, group: 'FRZ', label: 'Frozen' }]);
  });

  it('keeps the day report open for a draft plan: the server marks the workbook a draft', () => {
    render(<DownloadsPanel result={dayPlan('frozen', 'action_required')} sessionId={FROZEN} />);

    fireEvent.click(addToReport());
    expect(reportLink(/Download day report \(1 session\)/)).toHaveAttribute('href', `/api/runs/day-report.xlsx?sessions=${FROZEN}`);
  });
});

const figures = (over: Partial<DayFigures> = {}): DayFigures => ({
  trips: 20, stops: 66, miles: 3200, hours: 81.5, weight: 1140717, cube: 50851, cases: null, pallets: null, ...over,
});
const compared = (pilot: DayFigures, legacy_router: DayFigures) => ({
  pilot,
  legacy_router,
  delta: {
    trips: pilot.trips - legacy_router.trips, stops: pilot.stops - legacy_router.stops, miles: pilot.miles - legacy_router.miles,
    hours: pilot.hours - legacy_router.hours, weight: pilot.weight - legacy_router.weight, cube: pilot.cube - legacy_router.cube,
    cases: null, pallets: null,
  },
});
const freshSide = compared(figures(), figures({ trips: 21, miles: 3000, hours: 80 }));
const dayResponse: DayCompareResponse = {
  file_name: 'Acme Fresh Daily Routing Summary.xlsx',
  question_id: 'SLC-R23',
  dc: 'slc',
  site: 'Acme SLC',
  file: { title: 'Daily Routing Summary', site: 'SLC', start_date: 'Nov 18, 2026', end_date: 'Nov 18, 2026' },
  sessions: [{
    session_id: FRESH, groups: ['FSH'], commodity: 'Fresh', delivery_dates: ['2026-11-18'], routes: 20, miles: 3200, hours: 81.5,
    cost_usd: 61234, release_ready: true, status: 'release_ready',
  }],
  groups: [{ group: 'FSH', name: 'Fresh', session_id: FRESH, pilot_cost_usd: 61234, by_trailer: [], ...freshSide }],
  total: freshSide,
  same_groups: null,
  pilot_cost_usd: 61234,
  release_ready: true,
  notes: ['Legacy Router lists no Frozen or Grocery rows in this file.'],
};

describe('DownloadsPanel day comparison', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.mocked(compareDay).mockReset();
    window.localStorage.setItem(DAY_KEY, JSON.stringify([{ sessionId: FRESH, group: 'FSH', label: 'Fresh' }]));
  });
  afterEach(() => { window.localStorage.clear(); });

  const fileInput = () => screen.getByLabelText('Choose or drop the Daily Routing Summary (.xlsx)');
  const compareButton = () => screen.getByRole('button', { name: 'Compare the day' });
  const choose = () => {
    const file = new File(['xlsx'], 'Acme Fresh Daily Routing Summary.xlsx');
    fireEvent.change(fileInput(), { target: { files: [file] } });
    return file;
  };

  it("uploads the legacy router's Daily Routing Summary for the listed sessions and shows each group beside its rows", async () => {
    vi.mocked(compareDay).mockResolvedValue(dayResponse);
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);

    expect(screen.getByRole('heading', { name: 'Compare the day with Legacy Router' })).toBeVisible();
    expect(fileInput()).toHaveAttribute('accept', '.xlsx');
    expect(compareButton()).toBeDisabled();
    const file = choose();
    expect(compareButton()).toBeEnabled();
    fireEvent.click(compareButton());

    const table = await screen.findByRole('table', { name: "The day against the legacy router's Daily Routing Summary" });
    expect(compareDay).toHaveBeenCalledWith([FRESH], file);
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent))
      .toEqual(['Route group', 'Trips', 'Stops', 'Miles', 'Hours', 'Weight', 'Cube']);
    const fresh = within(table).getByRole('row', { name: /^Fresh \(FSH\)/ });
    expect(within(fresh).getByText('20 / 21')).toBeVisible();
    expect(within(fresh).getByText('−1')).toHaveClass('day-delta--good');
    expect(within(fresh).getByText('3,200 / 3,000')).toBeVisible();
    expect(within(fresh).getByText('+200')).toHaveClass('day-delta--warn');
    expect(within(fresh).getByText('81.5 / 80')).toBeVisible();
    expect(within(fresh).getByText('1,140,717 / 1,140,717')).toBeVisible();
    const total = within(table).getByRole('row', { name: /^Day total/ });
    expect(total).toHaveClass('day-compare-total');
    expect(screen.getByText('$61,234')).toBeVisible();
    expect(screen.getByText('Legacy Router lists no Frozen or Grocery rows in this file.')).toBeVisible();
    expect(screen.queryByText(/a draft: some sessions are not release ready/)).not.toBeInTheDocument();
  });

  it('says plainly when the day is a draft', async () => {
    vi.mocked(compareDay).mockResolvedValue({ ...dayResponse, release_ready: false });
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);
    choose();
    fireEvent.click(compareButton());

    expect(await screen.findByText(/a draft: some sessions are not release ready/)).toBeVisible();
  });

  it('shows why the server refused a file that is not a Daily Routing Summary', async () => {
    const why = 'That is a Routed Order Summary, not a Daily Routing Summary. Upload the Acme Fresh Daily Routing Summary.';
    vi.mocked(compareDay).mockRejectedValue(new Error(why));
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);
    choose();
    fireEvent.click(compareButton());

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(why));
    expect(screen.queryByRole('table', { name: "The day against the legacy router's Daily Routing Summary" })).not.toBeInTheDocument();
    expect(compareButton()).toBeEnabled();
  });

  it('has nothing to compare until a session is in the report, and forgets an answer when the sessions change', async () => {
    window.localStorage.clear();
    vi.mocked(compareDay).mockResolvedValue(dayResponse);
    render(<DownloadsPanel result={dayPlan('fresh')} sessionId={FRESH} />);
    choose();
    expect(compareButton()).toBeDisabled();
    expect(screen.getByText(/Add a session to today.s report first\./)).toBeVisible();

    fireEvent.click(addToReport());
    expect(compareButton()).toBeEnabled();
    fireEvent.click(compareButton());
    await screen.findByRole('table', { name: "The day against the legacy router's Daily Routing Summary" });

    fireEvent.click(addToReport());
    expect(screen.queryByRole('table', { name: "The day against the legacy router's Daily Routing Summary" })).not.toBeInTheDocument();
  });
});
