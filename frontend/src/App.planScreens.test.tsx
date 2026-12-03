import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import type { OptimizationResult, OptimizeResponse } from './types';

// What the mocked Plan setup hands back, and which distribution center it says is selected.
const scenario = vi.hoisted(() => ({
  warnings: [] as string[],
  miles: 20317,
  cost: 93256,
  sessionId: 'session-1',
}));

vi.mock('./components/ChatInterface', () => ({ default: () => <div>Chat</div> }));
vi.mock('./components/FileUpload', () => ({
  default: ({ onResult, selectedProfileId, onSelectedProfileIdChange }: any) => {
    const respond = (): OptimizeResponse => ({
      session_id: scenario.sessionId,
      result: {
        routes: [], exceptions: [], considerations: [], relaxed_constraints: [],
        total_routes: 0, total_miles: scenario.miles, total_cost_usd: scenario.cost,
        average_weight_utilization: 0.5, average_cube_utilization: 0.5,
        naive_baseline: { total_routes: 0, total_miles: 0, total_cost_usd: 0 },
        savings_usd: 0, savings_percent: 0, solver_status: 'ok', solve_seconds: 1,
        commodity_mixing_policy: 'open',
        warnings: scenario.warnings,
        readiness: { status: 'release_ready', release_ready: true, action_route_ids: [], violation_checks: 0, provisional_relay_route_ids: [], relay_artifact_route_ids: [] },
      } as unknown as OptimizationResult,
    });
    return (
      <>
        <button onClick={() => onResult(respond())}>Run plan</button>
        <button onClick={() => onSelectedProfileIdChange('denver')}>Pick Denver</button>
        <button onClick={() => onSelectedProfileIdChange('slc')}>Pick SLC</button>
        <output data-testid="selected-dc">{selectedProfileId}</output>
        <input aria-label="A note" />
      </>
    );
  },
}));
vi.mock('./components/RouteSummaryTable', () => ({ default: () => <div>Routes table</div> }));
vi.mock('./components/RouteDetailDrawer', () => ({ default: () => null }));
vi.mock('./components/OrderBoardDrawer', () => ({ default: () => null }));
vi.mock('./components/AppendOrdersPanel', () => ({ default: () => <div>Append orders</div> }));
vi.mock('./components/StaffingPanel', () => ({ default: () => <div>Staffing panel</div> }));
vi.mock('./components/CostComparison', () => ({ default: () => <div>Cost comparison</div> }));
vi.mock('./components/DownloadsPanel', () => ({ default: () => <div>Downloads</div> }));
vi.mock('./components/KpiCards', () => ({
  default: ({ compareTo }: any) => (
    <div data-testid="kpis">{compareTo ? `before ${compareTo.miles} mi, $${compareTo.cost}` : 'no comparison'}</div>
  ),
}));
vi.mock('./components/PlanReviewPanel', () => ({ default: () => null }));
vi.mock('./components/OversizeApprovalPanel', () => ({ default: () => null }));
vi.mock('./components/WelcomeCard', () => ({ default: () => <div>Welcome</div> }));
vi.mock('./components/RunningOverlay', () => ({ default: () => <div>Running</div> }));
vi.mock('./components/WhatWouldSavePanel', () => ({ default: () => <div>Sweep panel</div> }));
vi.mock('./components/PlanHistoryPanel', () => ({ default: () => <div>History panel</div> }));
vi.mock('./components/LegacyComparePanel', () => ({ default: () => <div>Legacy Router panel</div> }));

function res(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    clone() { return this; },
  } as unknown as Response;
}

const profile = (id: string, label: string, short: string, code: string) => ({
  id, label, short_label: short, dc_code: code, site: label, brand_tag: `${short} Distribution Center`,
  program: 'Pilot', cost_center: id,
  rate_card: { label: short, drive_per_minute: 3, non_drive_per_minute: 2, fixed_per_trip: 400 },
  default_reference: { label: `${short} reference`, detail: 'detail' },
  equipment_summary: '',
  features: { combo_list: false, driver_schedule_upload: false, store_groups: false, relays: false, doubles: false, routing_sessions: false },
  sessions: [], assumptions: [],
});

function stubServer() {
  vi.stubGlobal('__BUILD_TIME__', 'test-time');
  vi.stubGlobal('__BUILD_SHA__', 'test-sha');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(200, {
    default_profile: 'slc',
    profiles: [profile('slc', 'Salt Lake City', 'SLC', '52-DC'), profile('denver', 'Denver', 'Denver', '05-DC')],
  })));
}

async function openAndRun() {
  stubServer();
  render(<App />);
  await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent(/slc|denver/));
  fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
  expect(await screen.findByText('Routes table')).toBeVisible();
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
  scenario.warnings = [];
  scenario.miles = 20317;
  scenario.cost = 93256;
  scenario.sessionId = 'session-1';
});

describe('App plan screens: warnings', () => {
  const applied = [
    'Customer Store Groups reference applied; eligibility is not staffed relay coverage.',
    'Relay-only stores 22901, 22909, 22940 ride relay loads only.',
  ];
  const attention = 'Unrecognized commodity code(s) defaulted to refrigerated 34-38F: ADS (1 line). Confirm the required temperature.';

  it('keeps what needs a look in the open and folds what the pilot applied away', async () => {
    scenario.warnings = [attention, ...applied];
    await openAndRun();

    expect(screen.getByText('Needs your attention (1):')).toBeVisible();
    expect(screen.getByText(attention)).toBeVisible();
    const folded = screen.getByText("Applied from your files and operating rules (2)").closest('details') as HTMLDetailsElement;
    expect(folded).not.toHaveAttribute('open');
    expect(folded).toHaveTextContent('Customer Store Groups reference applied');
  });

  it('shows only the folded notes when nothing needs a look', async () => {
    scenario.warnings = applied;
    await openAndRun();

    expect(screen.queryByText(/Needs your attention/)).not.toBeInTheDocument();
    expect(screen.getByText("Applied from your files and operating rules (2)")).toBeVisible();
  });

  it('shows no warnings box at all when there are none', async () => {
    await openAndRun();
    expect(screen.queryByText(/Needs your attention/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Applied from your files/)).not.toBeInTheDocument();
  });
});

describe('App plan screens: what changed on the totals', () => {
  it('compares a re-solve with the plan before it, and starts afresh for another session', async () => {
    await openAndRun();
    expect(screen.getByTestId('kpis')).toHaveTextContent('no comparison');

    scenario.miles = 19486;
    scenario.cost = 89987;
    // the mocked setup builds its answer when it renders, so give it a render to pick the new numbers up
    fireEvent.click(screen.getByRole('button', { name: 'Pick SLC' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
    expect(screen.getByTestId('kpis')).toHaveTextContent('before 20317 mi, $93256');

    // the same plan again moves nothing, so the last change is still the one shown
    fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
    expect(screen.getByTestId('kpis')).toHaveTextContent('before 20317 mi, $93256');

    scenario.sessionId = 'session-2';
    fireEvent.click(screen.getByRole('button', { name: 'Pick SLC' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
    expect(screen.getByTestId('kpis')).toHaveTextContent('no comparison');
  });
});

describe('App plan screens: the setup panel shortcut', () => {
  const toggle = () => screen.getByRole('button', { name: /(Hide|Show) setup panel/ });

  it('shows or hides the setup panel with [ and remembers it, like the header button', async () => {
    await openAndRun();
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(toggle()).toHaveAttribute('title', 'Hide setup panel (press [)');

    fireEvent.keyDown(document.body, { key: '[' });
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(window.localStorage.getItem('acme.setupRailCollapsed')).toBe('true');

    fireEvent.keyDown(document.body, { key: '[' });
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(window.localStorage.getItem('acme.setupRailCollapsed')).toBe('false');
  });

  it('leaves the key alone while typing and when a modifier is held', async () => {
    await openAndRun();
    fireEvent.keyDown(screen.getByLabelText('A note'), { key: '[' });
    fireEvent.keyDown(document.body, { key: '[', ctrlKey: true });
    fireEvent.keyDown(document.body, { key: '[', metaKey: true });
    fireEvent.keyDown(document.body, { key: ']' });
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
  });

  it('does nothing before there is a plan', async () => {
    stubServer();
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent('slc'));
    fireEvent.keyDown(document.body, { key: '[' });
    expect(window.localStorage.getItem('acme.setupRailCollapsed')).toBeNull();
  });
});

describe('App plan screens: plan tools', () => {
  it('puts the plan history and the savings check under Plan tools once there is a plan, and not before', async () => {
    stubServer();
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent(/slc|denver/));
    expect(screen.queryByText('History panel')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
    expect(await screen.findByText('Routes table')).toBeVisible();
    const tools = screen.getByText('Plan tools').closest('section') as HTMLElement;
    expect(tools).toHaveTextContent('Sweep panel');
    expect(tools).toHaveTextContent('History panel');
    expect(tools.textContent!.indexOf('Sweep panel') < tools.textContent!.indexOf('History panel')).toBe(true);
  });
});

describe('App plan screens: getting around by keyboard', () => {
  it('offers a skip link to the results only once there is a plan, and it moves focus there', async () => {
    stubServer();
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent(/slc|denver/));
    expect(screen.queryByRole('link', { name: 'Skip to plan results' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Run plan' }));
    expect(await screen.findByText('Routes table')).toBeVisible();
    const skip = screen.getByRole('link', { name: 'Skip to plan results' });
    expect(skip).toHaveAttribute('href', '#plan-results');
    fireEvent.click(skip);
    expect(document.getElementById('plan-results')).toHaveFocus();
  });

  it('names the open tab to assistive technology and gives the optimizer one top heading', async () => {
    stubServer();
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent(/slc|denver/));
    const tabs = within(screen.getByRole('navigation')).getAllByRole('button');
    expect(tabs.filter((tab) => tab.getAttribute('aria-current') === 'page').map((tab) => tab.textContent)).toEqual(['Optimizer']);
    expect(screen.getAllByRole('heading', { level: 1 }).map((heading) => heading.textContent)).toEqual(['Route optimizer']);

    fireEvent.click(screen.getByRole('button', { name: 'Guide' }));
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Guide' })).toHaveAttribute('aria-current', 'page');
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Optimizer' })).not.toHaveAttribute('aria-current');
  });
});

describe('App plan screens: the distribution center comes back', () => {
  it('starts on the center the router last picked', async () => {
    stubServer();
    window.localStorage.setItem('acme.lastDc', 'denver');
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent('denver'));
  });

  it('remembers a pick, and keeps the server default for a center it no longer offers', async () => {
    stubServer();
    window.localStorage.setItem('acme.lastDc', 'boise');
    render(<App />);
    await waitFor(() => expect(screen.getByTestId('selected-dc')).toHaveTextContent('slc'));
    act(() => { fireEvent.click(screen.getByRole('button', { name: 'Pick Denver' })); });
    expect(screen.getByTestId('selected-dc')).toHaveTextContent('denver');
    expect(window.localStorage.getItem('acme.lastDc')).toBe('denver');
  });
});
