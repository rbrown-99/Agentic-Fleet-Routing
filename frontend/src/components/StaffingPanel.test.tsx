import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getStaffing, putStaffing } from '../services/apiClient';
import StaffingPanel from './StaffingPanel';

vi.mock('../services/apiClient', () => ({
  getStaffing: vi.fn(),
  putStaffing: vi.fn(),
}));

describe('StaffingPanel', () => {
  beforeEach(() => {
    vi.mocked(getStaffing).mockReset();
    vi.mocked(putStaffing).mockReset();
    vi.mocked(getStaffing).mockResolvedValue({
      session_id: 'session-1',
      profiles: [],
      available_trailer_sizes_ft: [],
      allowed_lcv_combos: [],
      store_restrictions: [],
      combo_eligible_count: 0,
      relay_lanes: [
        { lane: 'Boise Valley', yard: 'Sundries', exchange: 'Bliss', break_sets_for_delivery: true },
        { lane: 'Montana', yard: 'Butte', exchange: 'Idaho Falls', break_sets_for_delivery: false },
      ],
      relay_drivers: { 'Boise Valley': 5, Montana: 13 },
      relay_capacity_assumed: true,
      relay_coverage: {
        recommended: 18,
        applied: 18,
        uncovered: 0,
        by_lane: {
          'Boise Valley': { recommended: 5, applied: 5, yard: 'Sundries' },
          Montana: { recommended: 13, applied: 13, yard: 'Butte' },
        },
      },
    });
  });

  it('shows two delivery bases and labels the exchanges without inventing break yards', async () => {
    render(<StaffingPanel sessionId="session-1" />);
    expect(await screen.findByLabelText('Montana relay turns')).toBeVisible();
    expect(screen.getByText(/delivery base: Butte/)).toHaveTextContent('one driver delivers the intact load');
    expect(screen.getByText(/delivery base: Sundries/)).toHaveTextContent('exchange: Bliss');
    expect(screen.queryByText(/break at Butte/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Wood River relay turns')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Eastern Idaho relay turns')).not.toBeInTheDocument();
  });

  it('exposes direct doubles without a schedule and sends one manual snapshot per area', async () => {
    const baseline = await vi.mocked(getStaffing)('session-1');
    vi.mocked(getStaffing).mockResolvedValue({
      ...baseline,
      direct_doubles_enabled: false,
      direct_doubles_drivers: { Montrose: 0, 'Grand Junction': 0 },
      direct_doubles_areas: [
        { area: 'Montrose', store_count: 5, assigned: 0 },
        { area: 'Grand Junction', store_count: 3, assigned: 0 },
      ],
    });
    vi.mocked(putStaffing).mockResolvedValue({
      session_id: 'session-1', profiles: [], combo_eligible_count: 0,
      revalidated: true, result: null,
    });
    render(<StaffingPanel sessionId="session-1" />);
    const input = await screen.findByLabelText('Montrose direct doubles drivers');
    expect(input).toHaveValue(0);
    expect(screen.getByText(/No manual counts or explicit area schedule/)).toBeVisible();
    fireEvent.click(screen.getByLabelText('Enable direct doubles with area-qualified drivers'));
    fireEvent.change(input, { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply direct-doubles availability' }));
    await waitFor(() => expect(putStaffing).toHaveBeenCalledWith('session-1', [], {
      revalidate: true, directDoublesEnabled: true,
      directDoublesDrivers: { Montrose: 2, 'Grand Junction': 0 },
    }));
  });

  describe('areas that may share a set', () => {
    const areas = [
      { area: 'Montrose', store_count: 5, assigned: 0 },
      { area: 'Grand Junction', store_count: 3, assigned: 0 },
      { area: 'Elko', store_count: 1, assigned: 0 },
    ];

    async function showAreas(shared?: string[]) {
      const baseline = await vi.mocked(getStaffing)('session-1');
      vi.mocked(getStaffing).mockResolvedValue({
        ...baseline,
        direct_doubles_enabled: true,
        direct_doubles_source: 'manual',
        direct_doubles_drivers: { Montrose: 1, 'Grand Junction': 0, Elko: 0 },
        direct_doubles_areas: areas,
        ...(shared ? { direct_doubles_shared_areas: shared } : {}),
      });
      vi.mocked(putStaffing).mockResolvedValue({
        session_id: 'session-1', profiles: [], combo_eligible_count: 0, revalidated: true, result: null,
      });
      render(<StaffingPanel sessionId="session-1" />);
      const group = await screen.findByRole('group', { name: 'Areas that may share a set' });
      return {
        group,
        box: (area: string) => within(group).getByRole('checkbox', { name: area }),
        apply: () => screen.getByRole('button', { name: 'Apply direct-doubles availability' }),
      };
    }

    it('offers one checkbox per area, off by default, and leaves the pool alone until it is touched', async () => {
      const { group, box, apply } = await showAreas();

      expect(group).toHaveTextContent(
        'Off by default. Acme has not said which areas may share. Try a pair to see its effect.',
      );
      expect(within(group).getAllByRole('checkbox')).toHaveLength(3);
      for (const item of within(group).getAllByRole('checkbox')) expect(item).not.toBeChecked();
      // ticked and un-ticked again is not a change
      fireEvent.click(box('Elko'));
      fireEvent.click(box('Elko'));
      fireEvent.click(apply());

      await waitFor(() => expect(putStaffing).toHaveBeenCalledTimes(1));
      expect(vi.mocked(putStaffing).mock.calls[0][2]).not.toHaveProperty('directDoublesSharedAreas');
    });

    it('sends the ticked areas through the same apply as the driver counts', async () => {
      const { box, apply } = await showAreas();

      fireEvent.click(box('Grand Junction'));
      fireEvent.click(box('Montrose'));
      fireEvent.change(screen.getByLabelText('Montrose direct doubles drivers'), { target: { value: '2' } });
      vi.mocked(getStaffing).mockResolvedValue({
        ...(await vi.mocked(getStaffing)('session-1')),
        direct_doubles_shared_areas: ['Montrose', 'Grand Junction'],
      });
      fireEvent.click(apply());

      await waitFor(() => expect(putStaffing).toHaveBeenCalledWith('session-1', [], {
        revalidate: true, directDoublesEnabled: true,
        directDoublesDrivers: { Montrose: 2, 'Grand Junction': 0, Elko: 0 },
        directDoublesSharedAreas: ['Montrose', 'Grand Junction'],
      }));
      // the panel then shows what the session holds
      await waitFor(() => expect(box('Grand Junction')).toBeChecked());
      expect(box('Montrose')).toBeChecked();
      expect(box('Elko')).not.toBeChecked();
    });

    it('shows the pool the session holds, wants two areas or none, and turns sharing off with an empty list', async () => {
      const { box, apply } = await showAreas(['Montrose', 'Grand Junction']);
      expect(box('Montrose')).toBeChecked();
      expect(box('Grand Junction')).toBeChecked();
      expect(box('Elko')).not.toBeChecked();
      expect(screen.queryByRole('status')).not.toBeInTheDocument();

      fireEvent.click(box('Grand Junction'));
      expect(screen.getByRole('status')).toHaveTextContent('Choose at least two areas, or none to turn sharing off.');
      expect(apply()).toBeDisabled();

      fireEvent.click(box('Montrose'));
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
      expect(apply()).toBeEnabled();
      fireEvent.click(apply());

      await waitFor(() => expect(putStaffing).toHaveBeenCalledWith('session-1', [], expect.objectContaining({
        directDoublesSharedAreas: [],
      })));
    });
  });

  it('does not silently turn simulated availability into actual staffing', async () => {
    const baseline = await vi.mocked(getStaffing)('session-1');
    vi.mocked(getStaffing).mockResolvedValue({
      ...baseline, direct_doubles_enabled: true, direct_doubles_capacity_assumed: true,
      direct_doubles_drivers: { Montrose: 200 },
      direct_doubles_areas: [{ area: 'Montrose', store_count: 5, assigned: 2 }],
    });
    vi.mocked(putStaffing).mockResolvedValue({
      session_id: 'session-1', profiles: [], combo_eligible_count: 0,
      revalidated: true, result: null,
    });
    render(<StaffingPanel sessionId="session-1" />);
    expect(await screen.findByLabelText('Montrose direct doubles drivers')).toHaveValue(null);
    expect(screen.getByRole('alert')).toHaveTextContent('simulated and nonbinding');
    fireEvent.click(screen.getByRole('button', { name: 'Apply direct-doubles availability' }));
    await waitFor(() => expect(putStaffing).toHaveBeenCalledWith('session-1', [], {
      revalidate: true, directDoublesEnabled: true, directDoublesDrivers: { Montrose: 0 },
    }));
  });

  it('submits Montana OC 48/28 sleeper doubles drivers separately when edited', async () => {
    const baseline = await vi.mocked(getStaffing)('session-1');
    vi.mocked(getStaffing).mockResolvedValue({
      ...baseline,
      direct_doubles_enabled: true,
      direct_doubles_capacity_assumed: false,
      direct_doubles_drivers: { Montana: 1 },
      direct_doubles_oc_drivers: { Montana: 0 },
      direct_doubles_areas: [{ area: 'Montana', store_count: 30, assigned: 1 }],
    });
    vi.mocked(putStaffing).mockResolvedValue({
      session_id: 'session-1', profiles: [], combo_eligible_count: 0,
      revalidated: true, result: null,
    });
    render(<StaffingPanel sessionId="session-1" />);
    const ocInput = await screen.findByLabelText('Montana OC direct doubles drivers');
    fireEvent.change(ocInput, { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply direct-doubles availability' }));
    await waitFor(() => expect(putStaffing).toHaveBeenCalledWith('session-1', [], {
      revalidate: true,
      directDoublesEnabled: true,
      directDoublesDrivers: { Montana: 1 },
      directDoublesOcDrivers: { Montana: 2 },
    }));
  });

  it('refreshes after another plan surface changes relay coverage', async () => {
    vi.mocked(getStaffing)
      .mockResolvedValueOnce({
        session_id: 'sid',
        profiles: [],
        available_trailer_sizes_ft: [],
        allowed_lcv_combos: [],
        store_restrictions: [],
        combo_eligible_count: 0,
        relay_lanes: [{ lane: 'Montana', yard: 'Butte' }],
        relay_drivers: { Montana: 0 },
        relay_capacity_assumed: false,
        relay_coverage: {
          recommended: 12,
          applied: 0,
          uncovered: 12,
          execution_ready: 0,
          artifact_blocked: 0,
          by_lane: { Montana: { recommended: 12, applied: 0, yard: 'Butte' } },
        },
      })
      .mockResolvedValueOnce({
        session_id: 'sid',
        profiles: [],
        available_trailer_sizes_ft: [],
        allowed_lcv_combos: [],
        store_restrictions: [],
        combo_eligible_count: 0,
        relay_lanes: [{ lane: 'Montana', yard: 'Butte' }],
        relay_drivers: { Montana: 12 },
        relay_capacity_assumed: false,
        relay_coverage: {
          recommended: 12,
          applied: 12,
          uncovered: 0,
          execution_ready: 11,
          artifact_blocked: 1,
          by_lane: { Montana: { recommended: 12, applied: 12, yard: 'Butte' } },
        },
      });

    const { rerender } = render(
      <StaffingPanel sessionId="sid" resultRevision={1} />,
    );
    expect(await screen.findByDisplayValue('0')).toBeVisible();
    expect(screen.getByText('0/12 turns staffed')).toBeVisible();
    expect(screen.getByText(/Explicit relay-turn limits are active/)).toBeVisible();
    expect(screen.queryByText(/best-case OFF does not confirm relay staffing/)).not.toBeInTheDocument();

    rerender(<StaffingPanel sessionId="sid" resultRevision={2} />);

    expect(await screen.findByDisplayValue('12')).toBeVisible();
    expect(screen.getByText('12/12 turns staffed')).toBeVisible();
    expect(screen.getByText(/11 routes have validated per-driver legs/)).toBeVisible();
    expect(screen.getByText(/1 staffed route still fails execution checks/)).toBeVisible();
    expect(getStaffing).toHaveBeenCalledTimes(2);
  });

  it('says when relay turns and area drivers start from the best case', async () => {
    const baseline = await vi.mocked(getStaffing)('session-1');
    vi.mocked(getStaffing).mockResolvedValue({
      ...baseline,
      relay_drivers: { 'Boise Valley': 9, Montana: 7 },
      relay_capacity_assumed: false,
      relay_turns_source: 'best_case',
      relay_coverage: {
        recommended: 3, applied: 3, uncovered: 0, execution_ready: 3, artifact_blocked: 0, by_lane: {},
      },
      direct_doubles_enabled: true,
      direct_doubles_source: 'best_case',
      direct_doubles_drivers: { Montana: 2 },
      direct_doubles_areas: [{ area: 'Montana', store_count: 20, assigned: 1 }],
      staffing_defaults: {
        applied: true,
        resource_version: 'slc-best-case-2026-09-30',
        source_file: 'Driver Resources-Best Case (2).xlsx',
        source_sha256: '0'.repeat(64),
        received_on: '2026-09-30',
        label: 'Saturday Fresh',
        sheet: 'Fridy Routing',
        relay_turns: { 'Boise Valley': 9, Montana: 7 },
        direct_doubles_drivers: { Montana: 2 },
        unmapped_drivers: { Local: 1 },
        adjustments: ['1 Elko driver is restored on Thursday Grocery: the driver was out on injury for 2 weeks.'],
      },
    });
    render(<StaffingPanel sessionId="session-1" />);

    expect(await screen.findByText(/Starting counts: Acme best-case driver resources for Saturday Fresh \(Fridy Routing tab, all drivers available, received 2026-09-30\)/)).toBeVisible();
    expect(screen.getByText(/Best-case relay-turn limits are active/)).toBeVisible();
    expect(screen.getByLabelText('Boise Valley relay turns')).toHaveValue(9);
    expect(screen.getByLabelText('Montana direct doubles drivers')).toHaveValue(2);
    expect(screen.getByText(/Local 1 driver\(s\) have no doubles area/)).toBeVisible();
    expect(screen.getByText(/Local drivers deliver the local stores close to the DC, and those stores plan without a driver limit/)).toBeVisible();
    expect(screen.getByText(/1 Elko driver is restored on Thursday Grocery/)).toBeVisible();
    expect(screen.queryByText(/No manual counts or explicit area schedule/)).not.toBeInTheDocument();
    expect(screen.queryByText(/simulated and nonbinding/)).not.toBeInTheDocument();
  });

  it('says why best-case counts do not apply to a run', async () => {
    const baseline = await vi.mocked(getStaffing)('session-1');
    vi.mocked(getStaffing).mockResolvedValue({
      ...baseline,
      staffing_defaults: {
        applied: false,
        resource_version: 'slc-best-case-2026-09-30',
        source_file: 'Driver Resources-Best Case (2).xlsx',
        source_sha256: '0'.repeat(64),
        received_on: '2026-09-30',
        reason: "Acme's best-case workbook has no Sunday Fresh counts.",
      },
    });
    render(<StaffingPanel sessionId="session-1" />);

    expect(await screen.findByText(/Best-case staffing is on, but Acme's best-case workbook has no Sunday Fresh counts/)).toBeVisible();
    expect(screen.getByText('18/18 provisionally modeled')).toBeVisible();
  });

  it('distinguishes provisional relay requirements from best-case and actual staffing', async () => {
    vi.mocked(putStaffing).mockResolvedValue({
      session_id: 'session-1',
      profiles: [],
      combo_eligible_count: 0,
      relay_drivers: { 'Boise Valley': 5, Montana: 13 },
      relay_capacity_assumed: false,
      relay_coverage: {
        recommended: 18,
        applied: 18,
        uncovered: 0,
        execution_ready: 16,
        artifact_blocked: 2,
        by_lane: {},
      },
      revalidated: true,
      result: null,
    });
    render(<StaffingPanel sessionId="session-1" />);

    expect(await screen.findByText('18/18 provisionally modeled')).toBeVisible();
    expect(screen.getByLabelText('Boise Valley relay turns')).toHaveValue(5);
    expect(screen.getByLabelText('Montana relay turns')).toHaveValue(13);
    expect(screen.getByText(/not confirmed staffing or authorization to dispatch/)).toBeVisible();
    expect(screen.getByText(/best-case OFF does not confirm relay staffing/)).toBeVisible();
    expect(screen.queryByText(/assumed ample/)).not.toBeInTheDocument();
    const apply = screen.getByRole('button', { name: 'Apply actual relay capacity' });
    expect(apply).toBeEnabled();

    fireEvent.click(apply);

    await waitFor(() => expect(putStaffing).toHaveBeenCalledWith(
      'session-1',
      [],
      {
        revalidate: true,
        relayDrivers: { 'Boise Valley': 5, Montana: 13 },
      },
    ));
  });
});