import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import ExceptionsPanel from './ExceptionsPanel';
import type { ExceptionItem } from '../types';

const violation: ExceptionItem = {
  severity: 'VIOLATION',
  code: 'DRIVER_HOURS_EXCEEDED',
  message: 'R06 runs 13.9h against an 11h solo cap.',
  route_id: 'R06-53-AMBIENT',
};

describe('ExceptionsPanel accept control', () => {
  it.each([
    ['RELAY_POLICY_REPLAN_REQUIRED', 'Updated relay policy requires replanning'],
    ['DISTANCE_EVIDENCE_REPLAN_REQUIRED', 'Updated distance evidence requires replanning'],
    ['DIRECT_DOUBLES_DRIVER_UNAVAILABLE', 'Direct-doubles driver availability required'],
    ['DIRECT_DOUBLES_SIMULATED', 'Direct-doubles availability is simulated'],
    ['DIRECT_DOUBLES_REPLAN_REQUIRED', 'Direct-doubles load requires replanning'],
    ['STORE_GROUPS_OVERRIDE_CONFIRMATION_REQUIRED', 'Customer relay eligibility confirmation required'],
    ['RELAY_ONLY_STORE_NOT_RELAYED', 'Relay-only store not on a relay'],
    ['DIST_MAIL_WITH_FROZEN', 'Store mail or Distributor with Frozen'],
    ['MIXED_DELIVERY_DATES', 'More than one delivery day'],
    ['PLAN_FREIGHT_RECONCILIATION_FAILED', 'Plan does not match the order board'],
    ['PLAN_REFERENCE_INTEGRITY_FAILED', 'Broken line-haul pairing'],
    ['UNROUTABLE_INPUT_DESTINATION', 'Destination not in location table'],
    ['UNROUTED_FREIGHT', 'Freight left off the plan'],
  ])('does not offer acceptance where the backend refuses it (%s)', (code, label) => {
    render(<ExceptionsPanel
      items={[{ ...violation, code }]}
      collapsible={false}
      onAccept={vi.fn()}
    />);
    expect(screen.getByText(label)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Accept' })).not.toBeInTheDocument();
  });

  it('offers Accept only on violations', () => {
    render(<ExceptionsPanel
      items={[violation, { ...violation, severity: 'WARNING', code: 'X' }]}
      collapsible={false}
      onAccept={vi.fn()}
    />);
    expect(screen.getAllByRole('button', { name: 'Accept' })).toHaveLength(1);
  });

  it('does not offer Accept when no handler is supplied', () => {
    render(<ExceptionsPanel items={[violation]} collapsible={false} />);
    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull();
  });

  it('lists a store split across routes as a note on the store', () => {
    render(<ExceptionsPanel
      items={[{
        severity: 'INFO',
        code: 'STORE_SPLIT_ACROSS_ROUTES',
        location_code: '2466',
        message: 'Store 2466 (3rd & Clark St) rides on 2 routes, R28 and R33.',
      }]}
      collapsible={false}
      onAccept={vi.fn()}
    />);
    expect(screen.getByText('Store split across routes')).toBeVisible();
    expect(screen.getByText('2466')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull();
  });

  it('requires a reason before saving', () => {
    const onAccept = vi.fn();
    render(<ExceptionsPanel items={[violation]} collapsible={false} onAccept={onAccept} />);
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(onAccept).not.toHaveBeenCalled();
  });

  it('passes the reason back when saved', () => {
    const onAccept = vi.fn();
    render(<ExceptionsPanel items={[violation]} collapsible={false} onAccept={onAccept} />);
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    fireEvent.change(screen.getByPlaceholderText(/why is this route acceptable/i), {
      target: { value: 'relay driver assigned by hand' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(onAccept).toHaveBeenCalledWith(violation, 'relay driver assigned by hand');
  });

  it('shows an accepted finding with its reason and an Undo', () => {
    render(<ExceptionsPanel
      items={[{
        ...violation,
        acknowledged: true,
        acknowledged_reason: 'relay driver assigned by hand',
      }]}
      collapsible={false}
      onAccept={vi.fn()}
      onClearAccept={vi.fn()}
    />);
    expect(screen.getByText('Accepted')).toBeTruthy();
    expect(screen.getByText(/relay driver assigned by hand/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Undo' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull();
  });
});
