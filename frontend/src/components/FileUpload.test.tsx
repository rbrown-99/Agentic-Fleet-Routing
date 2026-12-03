import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import FileUpload from './FileUpload';
import { createDemoBridge, DemoBridgeContext } from '../demo/bridge';
import { FALLBACK_DC_PROFILES, optimizeAsync, parseFiles } from '../services/apiClient';
import type { DcProfile } from '../types';

vi.mock('../services/apiClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/apiClient')>()),
  parseFiles: vi.fn(),
  optimizeAsync: vi.fn(),
}));
const mockParse = parseFiles as unknown as ReturnType<typeof vi.fn>;
const mockOptimize = optimizeAsync as unknown as ReturnType<typeof vi.fn>;

const denverProfile: DcProfile = {
  id: 'denver',
  label: 'Denver',
  short_label: 'Denver',
  dc_code: '05-DC',
  site: 'Denver, CO',
  brand_tag: 'Denver Distribution Center · DC 05',
  program: 'POC',
  cost_center: 'denver',
  rate_card: { label: 'Total Denver (customer 2026-09-23)', drive_per_minute: 2.99, non_drive_per_minute: 2.27, fixed_per_trip: 199.29 },
  default_reference: { label: 'Denver store list + delivery windows', detail: '119 stores, Legacy Router delivery windows by session and weekday, DC 05 dispatch sequence (2026-09-23)' },
  equipment_summary: "53' singles",
  features: { combo_list: false, driver_schedule_upload: false, store_groups: false, relays: false, doubles: false, routing_sessions: true },
  sessions: [{ id: 'fresh', label: 'Fresh', boards: 'Mix + Milk', dispatch: 'Night wave · departs 16:30, delivers by 08:00' }],
  assumptions: [],
};

describe('FileUpload', () => {
  it('shows baseline adjustments and the default driver schedule', () => {
    const { container } = render(
      <FileUpload onResult={vi.fn()} onSession={vi.fn()} />,
    );

    expect(screen.getByRole('heading', { name: 'Cost & driver settings' })).toBeInTheDocument();
    expect(screen.getByLabelText('Cost model')).toHaveValue('per_minute');
    expect(screen.getByLabelText(/Driving cost/)).toBeVisible();
    expect(screen.getByLabelText(/Non-driving cost/)).toBeVisible();
    expect(screen.getByLabelText(/Overhead \+ fixed/)).toBeVisible();
    fireEvent.change(screen.getByLabelText('Cost model'), {target: {value: 'legacy'}});
    expect(screen.getByLabelText(/Cost per mile/)).toBeVisible();
    expect(screen.getByLabelText(/Max driver hours/)).toBeVisible();
    expect(screen.queryByText('Optional operating workbooks')).not.toBeInTheDocument();
    expect(screen.getAllByText(/SLC reference \+ trailer restrictions/)).toHaveLength(2);
    expect(screen.getByText('Driver Schedule (XLSX)')).toBeVisible();
    expect(screen.getByText('Acme best-case driver resources')).toBeVisible();
    expect(screen.getByText('Acme best-case driver counts · by delivery day')).toBeVisible();
    expect(screen.getByRole('checkbox', { name: /Use best-case staffing/ })).toBeChecked();
    expect(screen.queryByText(/Trailer specs, cube-by-stop degradation/)).not.toBeInTheDocument();
    expect(container.querySelector('.baseline-adjustments')).toBeInTheDocument();
    const policySwitch = screen.getByRole('switch', { name: 'Apply combo-eligible list' });
    expect(policySwitch).not.toBeChecked();
    expect(screen.getByText('Open co-mingling')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Routing day' })).toBeVisible();
    expect(screen.getByLabelText('Commodity')).toHaveValue('auto');
    expect(screen.getByText('Route numbers: day digit (Sun 1 to Sat 7), commodity digit (Fresh 5, Frozen 2, Grocery 3), then route order from the first route number, e.g. 4516. A set of doubles takes two numbers, lead then pup (4516/4517). Relay legs add R, then R1 for Butte (4516R, 4516R1).')).toBeVisible();
    expect(screen.getByLabelText(/First route number/)).toHaveValue(null);
    fireEvent.click(policySwitch);
    expect(policySwitch).toBeChecked();
    expect(screen.getByText('Store-specific combo list')).toBeVisible();
    fireEvent.click(policySwitch);
    expect(policySwitch).not.toBeChecked();
    expect(screen.getByText('Open co-mingling')).toBeVisible();
    const mixingInfo = screen.getByRole('button', { name: 'How commodity mixing works' });
    expect(mixingInfo).toHaveAccessibleDescription(/Off · Open co-mingling.*On · Store-specific combo list/);
    expect(screen.getByRole('tooltip', { hidden: true })).not.toBeVisible();
    fireEvent.focus(mixingInfo);
    expect(screen.getByRole('tooltip')).toBeVisible();
  });

  it('switches to Denver reference, staffing, combo, and rate defaults', () => {
    function Harness() {
      const [selected, setSelected] = useState('slc');
      return (
        <FileUpload
          onResult={vi.fn()}
          onSession={vi.fn()}
          profiles={[FALLBACK_DC_PROFILES.profiles[0], denverProfile]}
          selectedProfileId={selected}
          onSelectedProfileIdChange={setSelected}
        />
      );
    }
    render(
      <Harness />,
    );

    fireEvent.click(screen.getByRole('radio', { name: /Denver · 05-DC · POC/ }));

    expect(screen.getAllByText('Denver store list + delivery windows').length).toBeGreaterThan(0);
    expect(screen.getByText(/dispatch sequence sets the planned departure slots/)).toBeVisible();
    expect(screen.queryByText('Driver Schedule (XLSX)')).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'Apply combo-eligible list' })).not.toBeInTheDocument();
    expect(screen.getByText(/Denver uses open co-mingling/)).toBeVisible();
    expect(screen.queryByRole('heading', { name: 'Routing day' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'How commodity mixing works' }))
      .toHaveAccessibleDescription(/one routing session.*Fresh: Mix \+ Milk boards/);
    expect(screen.getByText('Upload one session at a time')).toBeVisible();
    expect(screen.getByText('Fresh')).toBeVisible();
    expect(screen.getByText('Mix + Milk')).toBeVisible();
    expect(screen.getByRole('radio', { name: /Denver · 05-DC · POC/ })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByLabelText(/Driving cost/)).toHaveAttribute('placeholder', '2.99');
    expect(screen.getByText('Denver / Total Denver (customer 2026-09-23)')).toBeVisible();
    expect(screen.getByRole('button', { name: /Parse \+ Optimize/ })).toBeDisabled();
  });

  it('groups Plan setup into the same steps for every DC', () => {
    function Harness() {
      const [selected, setSelected] = useState('slc');
      return (
        <FileUpload
          onResult={vi.fn()}
          onSession={vi.fn()}
          profiles={[FALLBACK_DC_PROFILES.profiles[0], denverProfile]}
          selectedProfileId={selected}
          onSelectedProfileIdChange={setSelected}
        />
      );
    }
    const { container } = render(<Harness />);
    const phases = () => [...container.querySelectorAll('.upload-phase strong')].map((node) => node.textContent);
    expect(phases()).toEqual(['Orders', 'Confirm assumptions']);

    fireEvent.click(screen.getByRole('radio', { name: /Denver · 05-DC · POC/ }));
    expect(phases()).toEqual(['Orders', 'Confirm assumptions']);

    // Denver's list of sessions belongs to Orders, so it comes before the assumptions.
    const sessions = screen.getByText('Upload one session at a time');
    const assumptions = [...container.querySelectorAll('.upload-phase')].find((node) => node.textContent?.includes('Confirm assumptions'));
    expect(sessions.compareDocumentPosition(assumptions as Element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // The run button carries its step number but is still named by what it does.
    expect(screen.getByRole('button', { name: /^Parse \+ Optimize/ })).toBeInTheDocument();
    expect(container.querySelector('.upload-cta-step')).toHaveTextContent('3');
  });
});

describe('FileUpload stores that always lay over (Denver)', () => {
  const STANDING = ['60', '62', '64', '67', '581', '583', '801', '824', '1438', '1554', '1892', '2004'];
  const layoverDenver: DcProfile = {
    ...denverProfile,
    layover_stores: STANDING,
    layover_stores_source: 'Fleet operating policy',
  };

  beforeEach(() => {
    mockParse.mockReset();
    mockOptimize.mockReset();
    mockParse.mockResolvedValue({ session_id: 'sess-1' });
    mockOptimize.mockResolvedValue({ session_id: 'sess-1', result: { routes: [] } });
  });

  const renderDenver = () => render(
    <FileUpload
      onResult={vi.fn()}
      onSession={vi.fn()}
      profiles={[FALLBACK_DC_PROFILES.profiles[0], layoverDenver]}
      selectedProfileId="denver"
    />,
  );
  const field = () => screen.getByLabelText('Store numbers') as HTMLTextAreaElement;
  const status = () => screen.getByTestId('layover-stores-status');
  const run = async () => {
    fireEvent.change(screen.getByLabelText('Choose Routable Order Board files'), {
      target: { files: [new File(['board'], 'board.xlsx')] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Parse \+ Optimize/ }));
  };

  it('shows the standing list and where it came from, for Denver only', () => {
    const { unmount } = renderDenver();

    expect(screen.getByRole('heading', { name: 'Stores that always lay over' })).toBeVisible();
    expect(field()).toHaveValue(STANDING.join(', '));
    expect(status()).toHaveTextContent('The standing list: 12 stores');
    expect(status()).toHaveTextContent('lays over after its last delivery, whether or not the hours need it');
    expect(screen.queryByRole('button', { name: 'Use the standing list' })).not.toBeInTheDocument();
    unmount();

    render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    expect(screen.queryByRole('heading', { name: 'Stores that always lay over' })).not.toBeInTheDocument();
  });

  it('sends nothing for the standing list, however it is retyped', async () => {
    renderDenver();
    fireEvent.change(field(), { target: { value: '2004;1892 1554\n0060, 62 64 67 581 583 801 824 1438' } });
    expect(status()).toHaveTextContent('The standing list');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].layoverStores).toBeUndefined();
  });

  it('sends the typed list for this run, in store numbers, and can go back to the standing list', async () => {
    renderDenver();
    fireEvent.change(field(), { target: { value: '60, 0062 581, 60' } });
    expect(status()).toHaveTextContent('This run only: 3 stores instead of the standing 12.');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].layoverStores).toBe('60, 62, 581');

    fireEvent.click(screen.getByRole('button', { name: 'Use the standing list' }));
    expect(field()).toHaveValue(STANDING.join(', '));
    expect(screen.queryByRole('button', { name: 'Use the standing list' })).not.toBeInTheDocument();
  });

  it('sends the word none when the box is cleared, meaning no store lays over in that run', async () => {
    renderDenver();
    fireEvent.change(field(), { target: { value: '' } });
    expect(status()).toHaveTextContent('No store lays over in this run; the standing list is not used.');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].layoverStores).toBe('none');
  });

  it('reads the word none typed in the box the same way', async () => {
    renderDenver();
    fireEvent.change(field(), { target: { value: 'none' } });
    expect(status()).toHaveTextContent('No store lays over in this run; the standing list is not used.');
    expect(status()).not.toHaveClass('is-warning');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].layoverStores).toBe('none');
  });

  it('says which word is not a store number and does not start a run with it', async () => {
    renderDenver();
    fireEvent.change(field(), { target: { value: '60, Casper' } });
    expect(status()).toHaveTextContent('Not a store number: Casper. Type store numbers such as 60, 62, 581.');
    expect(status()).toHaveClass('is-warning');

    await run();

    expect(await screen.findByRole('alert')).toHaveTextContent('"Casper" is not a store number');
    expect(mockParse).not.toHaveBeenCalled();
  });

  it('locks the box while a run is going', async () => {
    mockOptimize.mockReturnValue(new Promise(() => {}));
    renderDenver();
    await run();

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(field()).toBeDisabled();
  });
});

describe('FileUpload cross-dock freight only (Denver)', () => {
  const crossdockDenver: DcProfile = {
    ...denverProfile,
    crossdock_only: { route_groups: ['GRO'], default: 'hold', source: "the legacy router's routed Denver Grocery files, 2026-10-23 and 2026-10-29" },
  };

  beforeEach(() => {
    mockParse.mockReset();
    mockOptimize.mockReset();
    mockParse.mockResolvedValue({ session_id: 'sess-1' });
    mockOptimize.mockResolvedValue({ session_id: 'sess-1', result: { routes: [] } });
  });

  const renderDenver = () => render(
    <FileUpload
      onResult={vi.fn()}
      onSession={vi.fn()}
      profiles={[FALLBACK_DC_PROFILES.profiles[0], crossdockDenver]}
      selectedProfileId="denver"
    />,
  );
  const toggle = () => screen.getByRole('switch', { name: /Plan stores whose only Grocery freight is GR50 cross-dock/ });
  const run = async () => {
    fireEvent.change(screen.getByLabelText('Choose Routable Order Board files'), {
      target: { files: [new File(['board'], 'board.xlsx')] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Parse \+ Optimize/ }));
  };

  it('is there for Denver only, and says the lines are held out by default and why', () => {
    const { unmount } = renderDenver();

    expect(screen.getByRole('heading', { name: 'Cross-dock freight only' })).toBeVisible();
    expect(toggle()).not.toBeChecked();
    expect(screen.getByTestId('crossdock-only-status')).toHaveTextContent('Held out by default');
    expect(screen.getByTestId('crossdock-only-status')).toHaveTextContent("the legacy router's routed Grocery files");
    expect(screen.getByTestId('crossdock-only-status')).toHaveTextContent('Cross-dock freight only');
    unmount();

    render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    expect(screen.queryByRole('heading', { name: 'Cross-dock freight only' })).not.toBeInTheDocument();
  });

  it('sends nothing by default, so the server holds the lines out', async () => {
    renderDenver();
    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].crossdockOnlyStores).toBeUndefined();
  });

  it('sends plan when the run plans them, and says what that does', async () => {
    renderDenver();
    fireEvent.click(toggle());
    expect(screen.getByTestId('crossdock-only-status')).toHaveTextContent('each such store gets a stop of its own');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].crossdockOnlyStores).toBe('plan');
  });

  it('locks the switch while a run is going', async () => {
    mockOptimize.mockReturnValue(new Promise(() => {}));
    renderDenver();
    await run();

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(toggle()).toBeDisabled();
  });
});

describe('FileUpload truck cube and weight (Denver)', () => {
  const denverWith = (maxCube: number): DcProfile => ({
    ...denverProfile,
    truck_limits: {
      max_cube: maxCube, max_weight_lbs: 44000, confirmed_cube: 1850, source: 'Fleet operating policy',
      cube_range: [1000, 2400], weight_range: [20000, 50000],
    },
  });

  beforeEach(() => {
    mockParse.mockReset();
    mockOptimize.mockReset();
    mockParse.mockResolvedValue({ session_id: 'sess-1' });
    mockOptimize.mockResolvedValue({ session_id: 'sess-1', result: { routes: [] } });
  });

  const renderDenver = (profile: DcProfile = denverWith(1850)) => render(
    <FileUpload
      onResult={vi.fn()}
      onSession={vi.fn()}
      profiles={[FALLBACK_DC_PROFILES.profiles[0], profile]}
      selectedProfileId="denver"
    />,
  );
  const cube = () => screen.getByLabelText(/^Cube/) as HTMLInputElement;
  const weight = () => screen.getByLabelText(/^Weight/) as HTMLInputElement;
  const status = () => screen.getByTestId('truck-limits-status');
  const run = async () => {
    fireEvent.change(screen.getByLabelText('Choose Routable Order Board files'), {
      target: { files: [new File(['board'], 'board.xlsx')] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Parse \+ Optimize/ }));
  };

  it('is there for Denver only, and says what the site plans to and what Acme confirmed', () => {
    const { unmount } = renderDenver();

    expect(screen.getByRole('heading', { name: 'Truck cube and weight' })).toBeVisible();
    expect(cube()).toHaveValue(null);
    expect(status()).toHaveTextContent("The site plans a 53' to 1,850 cube and 44,000 lb.");
    expect(status()).toHaveTextContent('Acme confirmed 1,850 cube');
    expect(screen.queryByRole('button', { name: 'Use the standing figures' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Plan to 1,850 cube' })).not.toBeInTheDocument();
    unmount();

    render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    expect(screen.queryByRole('heading', { name: 'Truck cube and weight' })).not.toBeInTheDocument();
  });

  it('sends nothing when nothing is typed or when the standing figures are', async () => {
    renderDenver();
    await run();
    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].truckCube).toBeUndefined();
    expect(mockParse.mock.calls[0][0].truckWeightLbs).toBeUndefined();
  });

  it('takes the standing cube and weight typed out as the standing figures', async () => {
    renderDenver();
    fireEvent.change(cube(), { target: { value: '1850' } });
    fireEvent.change(weight(), { target: { value: '44000' } });
    expect(status()).toHaveTextContent("The site plans a 53' to 1,850 cube and 44,000 lb.");

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].truckCube).toBeUndefined();
    expect(mockParse.mock.calls[0][0].truckWeightLbs).toBeUndefined();
  });

  it('plans a run to another cube and sends it, and goes back to the standing figures', async () => {
    renderDenver();
    fireEvent.change(cube(), { target: { value: '1950' } });
    expect(status()).toHaveTextContent('This run only: 1,950 cube instead of 1,850.');
    expect(status()).toHaveTextContent('Acme confirmed 1,850 cube');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].truckCube).toBe(1950);
    expect(mockParse.mock.calls[0][0].truckWeightLbs).toBeUndefined();

    fireEvent.click(screen.getByRole('button', { name: 'Use the standing figures' }));
    expect(cube()).toHaveValue(null);
    expect(status()).toHaveTextContent("The site plans a 53' to 1,850 cube and 44,000 lb.");
  });

  it('offers a click to the confirmed cube only where the standing cube is another figure', () => {
    renderDenver(denverWith(1900));
    fireEvent.click(screen.getByRole('button', { name: 'Plan to 1,850 cube' }));
    expect(cube()).toHaveValue(1850);
    expect(status()).toHaveTextContent('This run only: 1,850 cube instead of 1,900.');
    expect(screen.queryByRole('button', { name: 'Plan to 1,850 cube' })).not.toBeInTheDocument();
  });

  it('sends a typed weight with the cube and says both', async () => {
    renderDenver();
    fireEvent.change(cube(), { target: { value: '1900' } });
    fireEvent.change(weight(), { target: { value: '42000' } });
    expect(status()).toHaveTextContent('This run only: 1,900 cube instead of 1,850 and 42,000 lb instead of 44,000.');

    await run();

    await waitFor(() => expect(mockParse).toHaveBeenCalledTimes(1));
    expect(mockParse.mock.calls[0][0].truckCube).toBe(1900);
    expect(mockParse.mock.calls[0][0].truckWeightLbs).toBe(42000);
  });

  it('says what is out of range and does not start a run with it', async () => {
    renderDenver();
    fireEvent.change(cube(), { target: { value: '500' } });
    expect(status()).toHaveTextContent('Truck cube is a number from 1,000 to 2,400 cube.');
    expect(status()).toHaveClass('is-warning');

    await run();

    expect(await screen.findByRole('alert')).toHaveTextContent('Truck cube is a number from 1,000 to 2,400 cube.');
    expect(mockParse).not.toHaveBeenCalled();
  });

  it('locks the figures while a run is going', async () => {
    mockOptimize.mockReturnValue(new Promise(() => {}));
    renderDenver();
    await run();

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(cube()).toBeDisabled();
    expect(weight()).toBeDisabled();
  });
});

describe('FileUpload run choices', () => {
  beforeEach(() => {
    mockParse.mockReset();
    mockOptimize.mockReset();
    mockParse.mockResolvedValue({ session_id: 'sess-1' });
    mockOptimize.mockResolvedValue({ session_id: 'sess-1', result: { routes: [] } });
  });

  const loadBoard = () => fireEvent.change(screen.getByLabelText('Choose Routable Order Board files'), {
    target: { files: [new File(['board'], 'board.xlsx')] },
  });
  const run = () => fireEvent.click(screen.getByRole('button', { name: /Parse \+ Optimize/ }));
  const assumptionsSwitch = () => screen.queryByRole('switch', { name: 'Working assumptions' });

  it('offers no search choice: how hard a plan is searched is the backend setting', () => {
    const { rerender } = render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    expect(screen.queryByRole('radiogroup', { name: /search/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: /Thorough|Standard/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Search effort/)).not.toBeInTheDocument();

    rerender(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable />);
    expect(screen.queryByRole('radiogroup', { name: /search/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: /Thorough|Standard/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Search effort/)).not.toBeInTheDocument();
  });

  describe('when no question in the catalog is a working assumption', () => {
    it('leaves the Working assumptions switch out entirely', () => {
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);

      expect(screen.queryByRole('heading', { name: 'Working assumptions' })).not.toBeInTheDocument();
      expect(assumptionsSwitch()).not.toBeInTheDocument();
      expect(screen.queryByText(/Working assumptions/)).not.toBeInTheDocument();
      expect(screen.queryByText('Off plans with confirmed rules only')).not.toBeInTheDocument();
    });

    it('sends neither a search effort nor a working_assumptions choice', async () => {
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable={false} />);
      loadBoard();
      run();

      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
      expect(mockOptimize.mock.calls[0][0]).toEqual({ sessionId: 'sess-1', traffic: 'live' });
    });

    it('does not send an Off the parent kept from an earlier catalog', async () => {
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptions={false} />);
      expect(assumptionsSwitch()).not.toBeInTheDocument();
      loadBoard();
      run();

      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
      expect(mockOptimize.mock.calls[0][0]).not.toHaveProperty('workingAssumptions');
    });
  });

  describe('when the catalog has a working assumption', () => {
    it('offers the switch, On by default, with its helper text', () => {
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable />);

      expect(screen.getByRole('heading', { name: 'Working assumptions' })).toBeVisible();
      expect(screen.queryByRole('radiogroup', { name: /search/i })).not.toBeInTheDocument();
      const assumptions = screen.getByRole('switch', { name: 'Working assumptions' });
      expect(assumptions).toBeChecked();
      expect(assumptions).toHaveAccessibleDescription('Off plans with confirmed rules only');
      expect(screen.getByText('Off plans with confirmed rules only')).toBeVisible();

      fireEvent.click(assumptions);
      expect(assumptions).not.toBeChecked();
      fireEvent.click(assumptions);
      expect(assumptions).toBeChecked();
    });

    it('shows the switch once the catalog arrives, and hides it again if it goes', async () => {
      const { rerender } = render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
      expect(assumptionsSwitch()).not.toBeInTheDocument();

      rerender(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable />);
      expect(assumptionsSwitch()).toBeChecked();

      rerender(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable={false} />);
      expect(assumptionsSwitch()).not.toBeInTheDocument();
    });

    it('sends working assumptions On with a run that makes no other choice', async () => {
      const onResult = vi.fn();
      render(<FileUpload onResult={onResult} onSession={vi.fn()} workingAssumptionsAvailable />);
      loadBoard();
      run();

      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
      expect(mockOptimize.mock.calls[0][0]).toEqual({
        sessionId: 'sess-1', traffic: 'live', workingAssumptions: 'on',
      });
      await waitFor(() => expect(onResult).toHaveBeenCalledWith({ session_id: 'sess-1', result: { routes: [] } }));
    });

    it('sends what was chosen: confirmed rules only, then working assumptions again', async () => {
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable />);
      loadBoard();
      fireEvent.click(screen.getByRole('switch', { name: 'Working assumptions' }));
      run();

      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
      expect(mockOptimize.mock.calls[0][0]).toEqual({ sessionId: 'sess-1', traffic: 'live', workingAssumptions: 'off' });

      await waitFor(() => expect(screen.getByRole('button', { name: /Parse \+ Optimize/ })).toBeEnabled());
      fireEvent.click(screen.getByRole('switch', { name: 'Working assumptions' }));
      run();
      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(2));
      expect(mockOptimize.mock.calls[1][0]).toEqual({ sessionId: 'sess-1', traffic: 'live', workingAssumptions: 'on' });
    });

    it('locks the switch while a run is going', async () => {
      mockOptimize.mockReturnValue(new Promise(() => {}));
      render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} workingAssumptionsAvailable />);
      loadBoard();
      run();

      await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
      expect(screen.getByRole('switch', { name: 'Working assumptions' })).toBeDisabled();
    });
  });

  it('lets the parent keep the choice, so it survives leaving the Optimizer tab', async () => {
    function Harness() {
      const [away, setAway] = useState(false);
      const [assumptions, setAssumptions] = useState(true);
      return (
        <>
          <button onClick={() => setAway((current) => !current)}>{away ? 'Return' : 'Leave'}</button>
          {!away && (
            <FileUpload
              onResult={vi.fn()}
              onSession={vi.fn()}
              workingAssumptionsAvailable
              workingAssumptions={assumptions}
              onWorkingAssumptionsChange={setAssumptions}
            />
          )}
        </>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByRole('switch', { name: 'Working assumptions' }));

    fireEvent.click(screen.getByRole('button', { name: 'Leave' }));
    expect(screen.queryByRole('switch', { name: 'Working assumptions' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Return' }));

    expect(screen.getByRole('switch', { name: 'Working assumptions' })).not.toBeChecked();
    loadBoard();
    run();
    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(mockOptimize.mock.calls[0][0]).toMatchObject({ workingAssumptions: 'off' });
  });
});

describe('FileUpload commodity groups (SLC stops for an unknown code)', () => {
  const unknownCodes = [
    { code: 'ZZZ', lines: 2, weight_lbs: 4000, cube: 210 },
    { code: 'YYY', lines: 1, weight_lbs: 700, cube: 55 },
  ];

  beforeEach(() => {
    mockParse.mockReset();
    mockOptimize.mockReset();
    mockParse.mockResolvedValue({ session_id: 'sess-9', unresolved_commodities: unknownCodes });
    mockOptimize.mockResolvedValue({ session_id: 'sess-9', result: { routes: [] } });
  });

  const loadBoard = () => fireEvent.change(screen.getByLabelText('Choose Routable Order Board files'), {
    target: { files: [new File(['board'], 'board.xlsx')] },
  });
  const run = () => fireEvent.click(screen.getByRole('button', { name: /Parse \+ Optimize/ }));
  const groupOf = (code: string) => screen.getByLabelText(new RegExp(code)) as HTMLSelectElement;
  const status = () => screen.getByTestId('commodity-groups-status');

  it('stops after Parse and asks for each code, with what it carries and no group chosen', async () => {
    const onSession = vi.fn();
    render(<FileUpload onResult={vi.fn()} onSession={onSession} />);
    loadBoard();
    run();

    expect(await screen.findByRole('heading', { name: 'Name the commodity group' })).toBeVisible();
    expect(mockParse).toHaveBeenCalledTimes(1);
    expect(mockOptimize).not.toHaveBeenCalled();
    expect(onSession).not.toHaveBeenCalled();
    expect(screen.getByText('ZZZ')).toBeVisible();
    expect(screen.getByText('2 lines · 4,000 lb · 210 cube')).toBeVisible();
    expect(screen.getByText('YYY')).toBeVisible();
    expect(screen.getByText('1 line · 700 lb · 55 cube')).toBeVisible();
    for (const code of ['ZZZ', 'YYY']) {
      expect(groupOf(code)).toHaveValue('');
      expect(within(groupOf(code)).getAllByRole('option').map((option) => option.textContent)).toEqual([
        'Choose a group', 'Fresh (cooler 34 to 38 F)', 'Frozen', 'Grocery (dry)',
      ]);
    }
    expect(status()).toHaveTextContent('Name 2 more codes to plan this run.');
  });

  it('keeps Parse + Optimize disabled until every code is named, then plans the parsed session with the groups', async () => {
    const onSession = vi.fn();
    const onResult = vi.fn();
    render(<FileUpload onResult={onResult} onSession={onSession} />);
    loadBoard();
    run();
    await screen.findByRole('heading', { name: 'Name the commodity group' });
    const button = () => screen.getByRole('button', { name: /Parse \+ Optimize/ });
    expect(button()).toBeDisabled();

    fireEvent.change(groupOf('ZZZ'), { target: { value: 'frozen' } });
    expect(status()).toHaveTextContent('Name 1 more code to plan this run.');
    expect(button()).toBeDisabled();

    fireEvent.change(groupOf('YYY'), { target: { value: 'grocery' } });
    expect(status()).toHaveTextContent('Every code is named.');
    expect(button()).toBeEnabled();
    fireEvent.click(button());

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    // The same parsed session is planned: nothing is parsed again.
    expect(mockParse).toHaveBeenCalledTimes(1);
    expect(mockOptimize.mock.calls[0][0]).toEqual({
      sessionId: 'sess-9', traffic: 'live', commodityGroups: { ZZZ: 'frozen', YYY: 'grocery' },
    });
    expect(onSession).toHaveBeenCalledWith('sess-9');
    await waitFor(() => expect(onResult).toHaveBeenCalledWith({ session_id: 'sess-9', result: { routes: [] } }));
    expect(screen.queryByRole('heading', { name: 'Name the commodity group' })).not.toBeInTheDocument();
  });

  it('keeps the step when the server still refuses, and lets a router parse again or change the boards', async () => {
    mockOptimize.mockRejectedValueOnce(new Error('optimize failed (HTTP 422 on /api/optimize/async) — Commodity code(s) with no group: ZZZ'));
    render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    loadBoard();
    run();
    await screen.findByRole('heading', { name: 'Name the commodity group' });
    fireEvent.change(groupOf('ZZZ'), { target: { value: 'fresh' } });
    fireEvent.change(groupOf('YYY'), { target: { value: 'fresh' } });
    run();

    expect(await screen.findByRole('alert')).toHaveTextContent('Commodity code(s) with no group: ZZZ');
    expect(screen.getByRole('heading', { name: 'Name the commodity group' })).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Parse again' }));
    expect(screen.queryByRole('heading', { name: 'Name the commodity group' })).not.toBeInTheDocument();
    run();
    await screen.findByRole('heading', { name: 'Name the commodity group' });
    // Its choices started over, and another board makes the parse stale.
    expect(groupOf('ZZZ')).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: 'Remove board.xlsx' }));
    expect(screen.queryByRole('heading', { name: 'Name the commodity group' })).not.toBeInTheDocument();
    expect(mockParse).toHaveBeenCalledTimes(2);
  });

  it('runs in one click, as before, when no code is unresolved', async () => {
    mockParse.mockResolvedValue({ session_id: 'sess-1', unresolved_commodities: [] });
    render(<FileUpload onResult={vi.fn()} onSession={vi.fn()} />);
    loadBoard();
    run();

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(mockOptimize.mock.calls[0][0]).toEqual({ sessionId: 'sess-1', traffic: 'live' });
    expect(screen.queryByRole('heading', { name: 'Name the commodity group' })).not.toBeInTheDocument();
  });

  it('lets the guided demo, which has no router to ask, plan an unknown code as Fresh', async () => {
    const bridge = createDemoBridge();
    render(
      <DemoBridgeContext.Provider value={bridge}>
        <FileUpload onResult={vi.fn()} onSession={vi.fn()} />
      </DemoBridgeContext.Provider>,
    );
    loadBoard();
    await act(async () => { await bridge.call('upload.run'); });

    await waitFor(() => expect(mockOptimize).toHaveBeenCalledTimes(1));
    expect(mockOptimize.mock.calls[0][0]).toEqual({
      sessionId: 'sess-9', traffic: 'off', commodityGroups: { ZZZ: 'fresh', YYY: 'fresh' },
    });
    expect(screen.queryByRole('heading', { name: 'Name the commodity group' })).not.toBeInTheDocument();
  });
});