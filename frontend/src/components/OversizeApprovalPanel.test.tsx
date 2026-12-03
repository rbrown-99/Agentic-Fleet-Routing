import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import OversizeApprovalPanel from './OversizeApprovalPanel';
import type { OversizeSetOpportunity } from '../types';

vi.mock('../services/apiClient', () => ({
  approveOversize: vi.fn(),
}));
import { approveOversize } from '../services/apiClient';

const opportunity: OversizeSetOpportunity = {
  location_code: '183',
  location_name: 'Jackson',
  route_ids: ["R14-53'-COMBO", "R18-53'-COMBO"],
  temperature_group: 'COMBO_COOLER_AMBIENT',
  trailer_config: '48+28',
  total_weight_lbs: 58396,
  total_cube: 2786,
  cube_capacity: 2750,
  weight_capacity_lbs: 59000,
  cube_over: 36,
  cube_over_pct: 1.31,
  routes_saved: 1,
};

describe('OversizeApprovalPanel', () => {
  beforeEach(() => vi.mocked(approveOversize).mockReset());

  it('renders nothing when there is nothing to approve', () => {
    const { container } = render(
      <OversizeApprovalPanel sessionId="s1" opportunities={[]} onResult={vi.fn()} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it('explains the store cap, the shortfall and that weight is fine', () => {
    render(
      <OversizeApprovalPanel sessionId="s1" opportunities={[opportunity]} onResult={vi.fn()} />,
    );
    expect(screen.getByText(/36 cube \(1.31%\) short/)).toBeTruthy();
    expect(screen.getByText(/saves 1 load/)).toBeTruthy();
    const panel = document.querySelector('.oversize-panel') as HTMLElement;
    // The ask must be unambiguous about which limit is being waived.
    expect(panel.textContent).toContain('largest set this store accepts');
    expect(panel.textContent).toContain('weight is not the constraint');
  });

  it('requires a reason before approving', () => {
    render(
      <OversizeApprovalPanel sessionId="s1" opportunities={[opportunity]} onResult={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: /approve and combine/i })).toBeDisabled();
    expect(approveOversize).not.toHaveBeenCalled();
  });

  it('sends the approval and hands back the new plan', async () => {
    const onResult = vi.fn();
    vi.mocked(approveOversize).mockResolvedValue({ result: { total_routes: 36 } });
    render(
      <OversizeApprovalPanel sessionId="s1" opportunities={[opportunity]} onResult={onResult} />,
    );
    fireEvent.change(screen.getByPlaceholderText(/who approved this/i), {
      target: { value: 'confirmed with dispatch' },
    });
    fireEvent.click(screen.getByRole('button', { name: /approve and combine/i }));
    await waitFor(() => expect(onResult).toHaveBeenCalledWith({ total_routes: 36 }));
    expect(approveOversize).toHaveBeenCalledWith('s1', {
      location_code: '183',
      reason: 'confirmed with dispatch',
    });
  });
});
