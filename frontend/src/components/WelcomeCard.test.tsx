import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import WelcomeCard, { welcomeSteps } from './WelcomeCard';
import { SLC_DC_PROFILE } from '../services/apiClient';
import type { DcProfile } from '../types';

const denver: DcProfile = {
  id: 'denver',
  label: 'Denver',
  short_label: 'Denver',
  dc_code: '05-DC',
  site: 'Denver, CO',
  brand_tag: 'Denver Distribution Center · DC 05',
  program: 'POC',
  cost_center: 'denver',
  rate_card: { label: 'Total Denver (customer 2026-09-23)', drive_per_minute: 2.99, non_drive_per_minute: 2.27, fixed_per_trip: 199.29 },
  default_reference: { label: 'Denver store list + delivery windows', detail: 'Legacy Router delivery windows' },
  equipment_summary: "53' singles",
  features: { combo_list: false, driver_schedule_upload: false, store_groups: false, relays: false, doubles: false, routing_sessions: true },
  sessions: [
    { id: 'grocery', label: 'Grocery', boards: 'GRO + GR50 cross-dock', dispatch: 'Day wave' },
    { id: 'fresh', label: 'Fresh', boards: 'Mix + Milk', dispatch: 'Night wave' },
  ],
  assumptions: [],
};

describe('WelcomeCard', () => {
  it('gives every DC the same four steps with the same sentences', () => {
    const slc = welcomeSteps(SLC_DC_PROFILE);
    expect(slc.map((step) => step.title)).toEqual(['Orders', 'Confirm assumptions', 'Optimize', 'Review']);
    expect(welcomeSteps(denver).map((step) => [step.title, step.body])).toEqual(slc.map((step) => [step.title, step.body]));
    expect(welcomeSteps(undefined).map((step) => step.title)).toEqual(['Orders', 'Confirm assumptions', 'Optimize', 'Review']);
  });

  it('shows only what is particular to the DC, as short tags', () => {
    const [slcOrders, slcAssumptions] = welcomeSteps(SLC_DC_PROFILE);
    expect(slcOrders.notes).toEqual(['Any number of boards', 'Merged automatically']);
    expect(slcAssumptions.notes).toEqual(['Best-case staffing', 'Or your Driver Schedule']);
    const [denverOrders, denverAssumptions] = welcomeSteps(denver);
    expect(denverOrders.notes).toEqual(['One session at a time', 'Grocery', 'Fresh']);
    expect(denverAssumptions.notes).toEqual(['Provisional rates', 'Awaiting confirmation']);
    for (const step of welcomeSteps(denver).slice(2)) expect(step.notes).toEqual([]);
  });

  it('renders the numbered steps and names the DC', () => {
    render(<WelcomeCard profile={denver} />);
    expect(screen.getByText('No plan loaded · Denver · 05-DC')).toBeVisible();
    for (const title of ['Orders', 'Confirm assumptions', 'Optimize', 'Review']) expect(screen.getByText(title)).toBeVisible();
    expect(within(screen.getByRole('list', { name: 'Orders at Denver' })).getByText('Fresh')).toBeVisible();
    expect(screen.queryByText(/Load one session's boards/)).not.toBeInTheDocument();
  });
});
