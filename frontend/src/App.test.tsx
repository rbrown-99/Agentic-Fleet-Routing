import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi, afterEach } from 'vitest';
import App from './App';
import { FALLBACK_DC_PROFILES } from './services/apiClient';
import type { OptimizationResult, OptimizeResponse } from './types';

// Fields a test adds to the plan the mocked Plan setup hands back.
const plan = vi.hoisted(() => ({ extras: {} as Record<string, unknown> }));

vi.mock('./components/ChatInterface', () => ({ default: () => <div>Chat</div> }));
vi.mock('./components/FileUpload', () => ({
  default: ({
    onResult, profiles, selectedProfileId,
    workingAssumptionsAvailable, workingAssumptions, onWorkingAssumptionsChange,
  }: any) => {
    const profile = profiles.find((item: any) => item.id === selectedProfileId) ?? profiles[0];
    const response: OptimizeResponse = {
      session_id: 'denver-session',
      input_context: { dc_profile: 'denver' } as any,
      result: {
        dc_context: {
          profile_id: 'denver',
          label: 'Denver',
          short_label: 'Denver',
          dc_code: '05-DC',
          brand_tag: 'Denver Distribution Center · DC 05',
          program: 'POC',
          routing_session: {
            id: 'fresh',
            label: 'Fresh',
            route_groups: ['MIX'],
            boards: ['Mix', 'Milk'],
            dispatch: 'Night wave',
            dispatch_date: '2026-09-22',
            delivery_date: '2026-09-23',
            weekday: 'TUE',
            dispatch_window: ['16:30', '23:30'],
            overnight: true,
          },
          equipment_summary: "53' singles",
          dry_trailer_limit: 5,
          dry_trailers_used: 3,
          assumptions: ['Legacy Router windows are provisional.'],
          reference_sources: [],
        },
        routes: [],
        exceptions: [],
        considerations: [],
        relaxed_constraints: [],
        total_routes: 0,
        total_miles: 0,
        total_cost_usd: 0,
        average_weight_utilization: 0,
        average_cube_utilization: 0,
        naive_baseline: { total_routes: 0, total_miles: 0, total_cost_usd: 0 },
        savings_usd: 0,
        savings_percent: 0,
        solver_status: 'ok',
        solve_seconds: 0,
        commodity_mixing_policy: 'open',
        readiness: { status: 'release_ready', release_ready: true, action_route_ids: [], violation_checks: 0, provisional_relay_route_ids: [], relay_artifact_route_ids: [] },
        ...plan.extras,
      } as OptimizationResult,
    };
    return (
      <>
        <button onClick={() => onResult(response)}>Load {profile.short_label}</button>
        <output data-testid="run-choices">
          {workingAssumptionsAvailable ? `switch ${workingAssumptions ? 'on' : 'off'}` : 'no switch'}
        </output>
        <button onClick={() => onWorkingAssumptionsChange(false)}>Turn assumptions off</button>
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
vi.mock('./components/KpiCards', () => ({ default: () => <div>Kpis</div> }));
vi.mock('./components/PlanReviewPanel', () => ({ default: () => null }));
vi.mock('./components/OversizeApprovalPanel', () => ({ default: () => null }));
vi.mock('./components/WelcomeCard', () => ({ default: () => <div>Welcome</div> }));
vi.mock('./components/RunningOverlay', () => ({ default: () => <div>Running</div> }));
vi.mock('./components/OpenQuestionsPage', () => ({ default: () => <div>Questions page</div> }));
vi.mock('./components/PlanHistoryPanel', () => ({ default: () => null }));
vi.mock('./components/LegacyComparePanel', () => ({ default: () => null }));

function res(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    clone() { return this; },
  } as unknown as Response;
}

describe('App DC context', () => {
  afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear(); plan.extras = {}; });

  it('uses selected profile before a run and loaded dc_context after a plan', async () => {
    vi.stubGlobal('__BUILD_TIME__', 'test-time');
    vi.stubGlobal('__BUILD_SHA__', 'test-sha');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(200, {
      default_profile: 'slc',
      profiles: [
        {
          id: 'slc',
          label: 'Salt Lake City',
          short_label: 'SLC',
          dc_code: '52-DC',
          site: 'Salt Lake City, UT',
          brand_tag: 'SLC Distribution Center',
          program: 'Pilot',
          cost_center: 'intermountain',
          rate_card: { label: 'SLC', drive_per_minute: 3.88, non_drive_per_minute: 2.88, fixed_per_trip: 477 },
          default_reference: { label: 'SLC reference', detail: 'detail' },
          equipment_summary: '',
          features: { combo_list: true, driver_schedule_upload: true, store_groups: true, relays: true, doubles: true, routing_sessions: false },
          sessions: [],
          assumptions: [],
        },
        {
          id: 'denver',
          label: 'Denver',
          short_label: 'Denver',
          dc_code: '05-DC',
          site: 'Denver, CO',
          brand_tag: 'Denver Distribution Center · DC 05',
          program: 'POC',
          cost_center: 'denver',
          rate_card: { label: 'Denver', drive_per_minute: 2.99, non_drive_per_minute: 2.27, fixed_per_trip: 199.29 },
          default_reference: { label: 'Denver reference', detail: 'detail' },
          equipment_summary: '',
          features: { combo_list: false, driver_schedule_upload: false, store_groups: false, relays: false, doubles: false, routing_sessions: true },
          sessions: [],
          assumptions: [],
        },
      ],
    })));

    render(<App />);
    await waitFor(() => expect(screen.getByRole('button', { name: /Load SLC/ })).toBeVisible());
    expect(screen.getByText('SLC Distribution Center · Route Optimization')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: /Load SLC/ }));

    expect(await screen.findByText('Denver Distribution Center · DC 05 · Route Optimization')).toBeVisible();
    expect(screen.getByText('Denver / Open co-mingling')).toBeVisible();
    const assumptions = screen.getByText(/Denver provisional assumptions/).closest('details') as HTMLDetailsElement;
    expect(assumptions).not.toHaveAttribute('open');
    assumptions.open = true;
    expect(screen.getByText('Legacy Router windows are provisional.')).toBeVisible();
    expect(screen.queryByText('Staffing panel')).not.toBeInTheDocument();
  });


  it('opens the Demo tab from a deep link, starts the demo and returns on exit', async () => {
    vi.stubGlobal('__BUILD_TIME__', 'test-time');
    vi.stubGlobal('__BUILD_SHA__', 'test-sha');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));
    window.history.replaceState(null, '', '/#demo');

    render(<App />);
    expect(await screen.findByRole('heading', { name: 'See the pilot route a day' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Demo' })).toHaveClass('active');

    fireEvent.click(screen.getByRole('button', { name: /Start demo/ }));
    expect(await screen.findByText('Demo mode')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Optimizer' })).toHaveClass('active');
    expect(window.location.hash).toBe('');

    fireEvent.click(screen.getByRole('button', { name: /Exit demo/ }));
    expect(screen.queryByText('Demo mode')).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'See the pilot route a day' })).toBeVisible();
    expect(window.location.hash).toBe('#demo');
    window.history.replaceState(null, '', '/');
  });



  it('collapses the setup rail and persists the preference', async () => {
    vi.stubGlobal('__BUILD_TIME__', 'test-time');
    vi.stubGlobal('__BUILD_SHA__', 'test-sha');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));

    const { container, unmount } = render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: /Load SLC/ }));
    const toggle = await screen.findByRole('button', { name: 'Hide setup panel' });

    fireEvent.click(toggle);
    expect(container.querySelector('.grid')).toHaveClass('grid--rail-collapsed');
    expect(window.localStorage.getItem('acme.setupRailCollapsed')).toBe('true');
    unmount();

    const second = render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: /Load SLC/ }));
    expect(second.container.querySelector('.grid')).toHaveClass('grid--rail-collapsed');
  });

  it('keeps the setup-panel button in the header, where it cannot cover the page', async () => {
    vi.stubGlobal('__BUILD_TIME__', 'test-time');
    vi.stubGlobal('__BUILD_SHA__', 'test-sha');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));

    const { container } = render(<App />);
    expect(screen.queryByRole('button', { name: 'Hide setup panel' })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /Load SLC/ }));
    const toggle = await screen.findByRole('button', { name: 'Hide setup panel' });
    expect(toggle.closest('header')).not.toBeNull();
    expect(container.querySelector('.grid .rail-toggle')).toBeNull();
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: 'Show setup panel' })).toHaveAttribute('aria-expanded', 'false');
  });

  describe('header status', () => {
    it('says Connecting until the server answers', () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn(() => new Promise(() => undefined)));

      render(<App />);
      expect(screen.getByText('Connecting')).toBeVisible();
      expect(screen.queryByText('Ready')).not.toBeInTheDocument();
    });

    it('says Ready to plan once the server has answered', async () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(200, {
        default_profile: 'slc',
        profiles: FALLBACK_DC_PROFILES.profiles,
      })));

      render(<App />);
      expect(await screen.findByText('Ready')).toBeVisible();
      expect(screen.getByText('to plan')).toBeVisible();
    });

    it('says Offline when the server does not answer, and keeps the page usable', async () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));

      render(<App />);
      expect(await screen.findByText('Offline')).toBeVisible();
      expect(screen.getByText('retrying')).toBeVisible();
      expect(screen.getByText('Welcome')).toBeVisible();
    });
  });

  describe('model pill', () => {
    it('names the shipped model until the server says which one it is running', () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));

      render(<App />);
      expect(screen.getByText('GPT-6.1 Terra')).toBeVisible();
    });

    it('shows the deployment the server reports, so the pill cannot disagree with the model in use', async () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL) => (
        String(url).includes('/api/architecture-agent')
          ? res(200, { available: true, reason: null, model: 'gpt-6-luna', sources: [], suggestions: [], limits: { max_turns: 16, max_chars: 4000 } })
          : res(500, {})
      )));

      render(<App />);
      expect(await screen.findByText('GPT-6 Luna')).toBeVisible();
      expect(screen.queryByText('GPT-6.1 Terra')).not.toBeInTheDocument();
    });
  });

  describe('look', () => {
    it('is the glass look, with no switch back to an older one', () => {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));
      window.localStorage.setItem('acme.look', 'classic');
      window.history.replaceState(null, '', '/?look=classic');

      const { container } = render(<App />);
      expect(container.querySelector('.app')).toHaveClass('look-glass');
      expect(container.querySelector('.app')).not.toHaveClass('look-classic');
      expect(screen.queryByRole('switch', { name: /New look/ })).not.toBeInTheDocument();
      window.history.replaceState(null, '', '/');
    });
  });

  describe('Plan setup choices', () => {
    /** Serve the profiles with the working-assumptions flag (or fail them) and let every other call fall back. */
    function stubApi(flag?: boolean) {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      const fetchMock = vi.fn((url: string) => Promise.resolve(
        String(url).includes('/api/dc-profiles') && flag !== undefined
          ? res(200, { ...FALLBACK_DC_PROFILES, working_assumptions_available: flag })
          : res(500, {}),
      ));
      vi.stubGlobal('fetch', fetchMock);
      return fetchMock;
    }
    /** Let the profiles request and everything chained to it finish. */
    const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const choices = () => screen.getByTestId('run-choices');

    it('offers the Working assumptions switch when the backend says a question is a working assumption', async () => {
      stubApi(true);
      render(<App />);

      await waitFor(() => expect(choices()).toHaveTextContent('switch on'));
    });

    it('keeps the switch hidden when no question is a working assumption, and never loads the catalog for it', async () => {
      const fetchMock = stubApi(false);
      render(<App />);

      await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/dc-profiles'), expect.anything()));
      await settle();
      expect(choices()).toHaveTextContent('no switch');
      expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining('/api/open-questions'), expect.anything());
    });

    it('keeps the switch hidden when the profiles cannot be read', async () => {
      const fetchMock = stubApi();
      render(<App />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/dc-profiles'), expect.anything()));
      await settle();
      expect(choices()).toHaveTextContent('no switch');
    });

    it('keeps the Working assumptions choice while another tab is open', async () => {
      stubApi(true);
      render(<App />);
      await waitFor(() => expect(choices()).toHaveTextContent('switch on'));

      fireEvent.click(screen.getByRole('button', { name: 'Turn assumptions off' }));
      expect(choices()).toHaveTextContent('switch off');

      fireEvent.click(screen.getByRole('button', { name: 'Guide' }));
      await waitFor(() => expect(screen.queryByTestId('run-choices')).not.toBeInTheDocument());
      expect(screen.queryByTestId('run-choices')).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Optimizer' }));
      expect(choices()).toHaveTextContent('switch off');
      window.history.replaceState(null, '', '/');
    });
  });

  describe('How the plan was built', () => {
    const regionName = 'How this plan was built';
    const searchReport = {
      effort: 'thorough', starts: 4,
      candidates: [
        { name: 'standard', routes: 31, cost_usd: 110771, violations: 0, chosen: false },
        { name: 'variation 2', routes: 31, cost_usd: 109555, violations: 0, chosen: true },
      ],
    };
    const assumptionsApplied = [{
      id: 'WA-DOOR-SHARE', question_id: 'SLC-R09', title: 'Shared dock doors',
      summary: 'Two stores may share one dock door slot.', route_ids: ['4516'],
    }];

    function stubPlainApi() {
      vi.stubGlobal('__BUILD_TIME__', 'test-time');
      vi.stubGlobal('__BUILD_SHA__', 'test-sha');
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(500, {})));
    }

    it('shows the search note and the assumptions under the KPI strip', async () => {
      stubPlainApi();
      plan.extras = { search_report: searchReport, assumptions_applied: assumptionsApplied };
      render(<App />);
      fireEvent.click(await screen.findByRole('button', { name: /Load SLC/ }));

      const region = await screen.findByRole('region', { name: regionName });
      expect(within(region).getByText(
        'Thorough search: planned 4 times, each a little differently, and kept the best (31 routes, $109,555; the standard search gave 31 routes, $110,771)',
      )).toBeVisible();
            expect(screen.getByText('Kpis').compareDocumentPosition(region) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('shows nothing extra for a plan from before the search choice and the assumptions existed', async () => {
      stubPlainApi();
      render(<App />);
      fireEvent.click(await screen.findByRole('button', { name: /Load SLC/ }));

      expect(await screen.findByText('Kpis')).toBeVisible();
      expect(screen.getByText('Routes table')).toBeVisible();
      expect(screen.queryByRole('region', { name: regionName })).not.toBeInTheDocument();
    });

  });
});
