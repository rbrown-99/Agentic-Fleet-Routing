import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import OrderBoardDrawer from './OrderBoardDrawer';

vi.mock('../services/apiClient', () => ({ getOrders: vi.fn() }));
import { getOrders } from '../services/apiClient';

const mockGetOrders = getOrders as unknown as ReturnType<typeof vi.fn>;

describe('OrderBoardDrawer', () => {
  beforeEach(() => mockGetOrders.mockReset());

  it('loads the session orders once and renders the board rows', async () => {
    const onPickDestination = vi.fn();
    mockGetOrders.mockResolvedValue({
      session_id: 'session-1',
      orders: [{
        order_id: 'O-1',
        location_code: '3367',
        commodity_group: 'DRY',
        temperature_group: 'AMBIENT',
        weight_lbs: 1200,
        cube: 80,
        cases: 42,
        is_crossdock: false,
        order_source: 'ROB',
        order_date: '2026-06-04',
        required_delivery_date: '2026-06-05',
        commodity_raw: 'GROCERY',
        routed: true,
        district: 'SLMontana',
        state: 'MT',
        pallets: 2,
      }],
      summary: {
        n_orders: 1,
        unique_destinations: 1,
        crossdock_count: 0,
        held_count: 2,
        districts: [{ key: 'SLMontana', count: 1 }],
        states: [{ key: 'MT', count: 1 }],
        order_groups: [],
        top_destinations: [],
      },
      held_orders: [
        { order_id: 'H1', location_code: '1', commodity_group: 'DRY', temperature_group: 'AMBIENT', weight_lbs: 1, cube: 1, cases: 1, is_crossdock: false, order_source: 'ROB', order_date: '2026-06-04', required_delivery_date: '2026-06-05', held_reason_label: 'Other commodity' },
        { order_id: 'H2', location_code: '2', commodity_group: 'DRY', temperature_group: 'AMBIENT', weight_lbs: 1, cube: 1, cases: 1, is_crossdock: false, order_source: 'ROB', order_date: '2026-06-04', required_delivery_date: '2026-06-05', held_reason_label: 'Not due this day' },
      ],
    });

    const view = render(
      <OrderBoardDrawer
        sessionId="session-1"
        open
        onClose={() => undefined}
        onPickDestination={onPickDestination}
      />,
    );

    expect(screen.getByText('Loading orders…')).toBeInTheDocument();
    const destination = await screen.findByRole('button', { name: '3367' });
    expect(screen.getByRole('cell', { name: 'GROCERY' })).toBeInTheDocument();
    expect(screen.getByText(/2 lines held out of this run/)).toBeVisible();
    expect(screen.getByText(/Other commodity: 1/)).toBeVisible();
    destination.click();
    expect(onPickDestination).toHaveBeenCalledWith('3367', 'AMBIENT');
    await waitFor(() => expect(mockGetOrders).toHaveBeenCalledTimes(1));

    view.rerender(
      <OrderBoardDrawer
        sessionId="session-1"
        open={false}
        onClose={() => undefined}
      />,
    );
    expect(screen.queryByLabelText('Order Board')).not.toBeInTheDocument();

    view.rerender(
      <OrderBoardDrawer
        sessionId="session-1"
        open
        onClose={() => undefined}
      />,
    );
    expect(screen.getByRole('button', { name: '3367' })).toBeInTheDocument();
    expect(mockGetOrders).toHaveBeenCalledTimes(1);
  });

  it('takes focus when it opens, closes on Escape and hands focus back to what opened it', async () => {
    mockGetOrders.mockResolvedValue({
      session_id: 'session-2',
      orders: [],
      summary: { n_orders: 0, unique_destinations: 0, crossdock_count: 0, held_count: 0, districts: [], states: [], order_groups: [], top_destinations: [] },
      held_orders: [],
    });
    const onClose = vi.fn();
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();

    const view = render(<OrderBoardDrawer sessionId="session-2" open onClose={onClose} />);
    const drawer = screen.getByRole('complementary', { name: 'Order Board' });
    expect(drawer).toHaveFocus();
    fireEvent.keyDown(drawer, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    view.rerender(<OrderBoardDrawer sessionId="session-2" open={false} onClose={onClose} />);
    expect(opener).toHaveFocus();
    opener.remove();
    await waitFor(() => expect(mockGetOrders).toHaveBeenCalledTimes(1));
  });
});