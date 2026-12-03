import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { reoptimize } from '../services/apiClient';
import type { OptimizeResponse } from '../types';
import TakeStoreOutPanel, { parseStoreNumbers, storesOnPlan } from './TakeStoreOutPanel';

vi.mock('../services/apiClient', () => ({ reoptimize: vi.fn() }));

const stop = (location_code: string, weight: number, cube: number) => ({
  location_code, weight_delivered_lbs: weight, cube_delivered: cube,
});

const plan = {
  result: {
    routes: [
      { route_id: 'R01', stops: [stop('130', 22370, 938), stop('126', 20000, 800)] },
      { route_id: 'R02', stops: [stop('130', 22371, 938)] },
      { route_id: 'R03', stops: [stop('101', 18000, 700)] },
    ],
  },
} as unknown as OptimizeResponse;

const onePlan = {
  result: { routes: [{ route_id: 'R01', stops: [stop('130', 1000, 50)] }] },
} as unknown as OptimizeResponse;

function type(text: string) {
  fireEvent.change(screen.getByPlaceholderText(/For example 130/), { target: { value: text } });
}

describe('parseStoreNumbers', () => {
  it('splits on commas, semicolons and spaces and drops repeats', () => {
    expect(parseStoreNumbers(' 130, 126;101  130 ')).toEqual(['130', '126', '101']);
    expect(parseStoreNumbers('')).toEqual([]);
  });
});

describe('storesOnPlan', () => {
  it('adds up a store that rides on more than one route', () => {
    const stores = storesOnPlan(plan);
    expect([...stores.keys()]).toEqual(['130', '126', '101']);
    expect(stores.get('130')).toEqual({ code: '130', weight: 44741, cube: 1876, routes: 2 });
  });
});

describe('TakeStoreOutPanel', () => {
  beforeEach(() => { vi.mocked(reoptimize).mockReset(); });

  it('says what would come off the plan before anything is sent', () => {
    render(<TakeStoreOutPanel sessionId="s1" resp={plan} onResult={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Re-plan without these stores' })).toBeDisabled();

    type('130');

    expect(screen.getByText(/1 store on 2 routes: 44,741 lb and 1,876 cube would come off the plan\./)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Re-plan without these stores' })).toBeEnabled();
  });

  it('refuses a store the plan does not deliver', () => {
    render(<TakeStoreOutPanel sessionId="s1" resp={plan} onResult={vi.fn()} />);
    type('130, 999');

    expect(screen.getByText('Store 999 is not on this plan.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Re-plan without these stores' })).toBeDisabled();
    type('777, 999');
    expect(screen.getByText('Stores 777, 999 are not on this plan.')).toBeInTheDocument();
  });

  it('refuses to take out every store', () => {
    render(<TakeStoreOutPanel sessionId="s1" resp={onePlan} onResult={vi.fn()} />);
    type('130');

    expect(screen.getByText('That is every store on the plan. Leave at least one in.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Re-plan without these stores' })).toBeDisabled();
  });

  it('re-plans the session without the stores and says what was left off', async () => {
    const updated = { session_id: 's1', result: { routes: [] } } as unknown as OptimizeResponse;
    vi.mocked(reoptimize).mockResolvedValue(updated);
    const onResult = vi.fn();
    render(<TakeStoreOutPanel sessionId="s1" resp={plan} onResult={onResult} />);

    type('130, 126');
    fireEvent.click(screen.getByRole('button', { name: 'Re-plan without these stores' }));

    await waitFor(() => expect(onResult).toHaveBeenCalledWith(updated));
    expect(reoptimize).toHaveBeenCalledWith('s1', {
      remove_locations: ['130', '126'],
      extra_consideration: "Planned without stores 130, 126 at the router's request",
    });
    expect(await screen.findByText(/Re-planned without stores 130, 126\. Their 64,741 lb and 2,676 cube are not on this plan\. Optimize again to put them back\./)).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/For example 130/)).toHaveValue('');
  });

  it('shows the failure and leaves the box alone', async () => {
    vi.mocked(reoptimize).mockRejectedValue(new Error('reoptimize failed — 503: Routing distance service unavailable'));
    const onResult = vi.fn();
    render(<TakeStoreOutPanel sessionId="s1" resp={plan} onResult={onResult} />);

    type('101');
    fireEvent.click(screen.getByRole('button', { name: 'Re-plan without these stores' }));

    expect(await screen.findByText(/Routing distance service unavailable/)).toBeInTheDocument();
    expect(onResult).not.toHaveBeenCalled();
    expect(screen.getByPlaceholderText(/For example 130/)).toHaveValue('101');
  });
});
