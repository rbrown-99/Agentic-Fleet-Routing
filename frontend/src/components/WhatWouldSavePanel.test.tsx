import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { runSweep } from '../services/apiClient';
import type { SweepCheck, SweepResponse } from '../services/apiClient';
import WhatWouldSavePanel, { beatsPlan, elapsedLabel, planBeatsControl } from './WhatWouldSavePanel';

vi.mock('../services/apiClient', () => ({ runSweep: vi.fn() }));

const share: SweepCheck = {
  id: 'driver+share:Highline+Montana', kind: 'area_rule', status: 'checked',
  label: 'One more Highline driver, and Highline and Montana may share a set',
  detail: 'Both changes at once.', question_id: 'SLC-R07',
  routes: 19, cost_usd: 89987, miles: 8000, violations: 0,
  delta: { routes: -1, cost_usd: -3269, miles: -120, violations: 0 },
  verdict: 'saves_route', headline: 'Removes 1 route and saves about $3,269.',
};
const windows: SweepCheck = {
  id: 'windows', kind: 'windows', status: 'checked', label: 'Store windows 60 minutes wider',
  detail: 'Opens every window.', question_id: null,
  routes: 20, cost_usd: 93256, miles: 8120, violations: 0,
  delta: { routes: 0, cost_usd: 0, miles: 0, violations: 0 },
  verdict: 'no_change', headline: 'Makes no meaningful difference to this plan.',
};
const response: SweepResponse = {
  session_id: 'session-1', search: 'standard',
  plan: { routes: 19, cost_usd: 91000, miles: 8000, violations: 0 },
  control: { routes: 20, cost_usd: 93256, miles: 8120, violations: 1 },
  checks: [share, windows], best: share,
  left_out: [{ id: 'areas', label: 'Driver and area checks', reason: 'Driver counts are assumed.' }],
  solves: 3, elapsed_seconds: 192, read_only: true,
  note: 'Nothing in your plan changed.',
};

// The October 13 board, live: the plan used the thorough search (21 routes); the one-start control gets 23.
const thoroughPlan = { routes: 21, cost_usd: 78311, miles: 19976, violations: 1 };
const oneStartControl = { routes: 23, cost_usd: 85611, miles: 21000, violations: 1 };
const boiseLevel: SweepCheck = {
  ...share, id: 'share:Boise+Eastern Idaho', label: 'Boise and Eastern Idaho may share a set',
  routes: 21, cost_usd: 80506, delta: { routes: -2, cost_usd: -5105, miles: -300, violations: 0 },
  headline: 'Removes 2 routes and saves about $5,105.',
};
const montanaAhead: SweepCheck = {
  ...share, id: 'driver:Montana', label: 'One more Montana driver', question_id: null,
  routes: 20, cost_usd: 76000, delta: { routes: -3, cost_usd: -9611, miles: -500, violations: 0 },
  headline: 'Removes 3 routes and saves about $9,611.',
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe('WhatWouldSavePanel', () => {
  beforeEach(() => { vi.mocked(runSweep).mockReset(); });

  it('says it is read-only and starts a check for the session', async () => {
    const pending = deferred<SweepResponse>();
    vi.mocked(runSweep).mockReturnValue(pending.promise);
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    expect(screen.getByText(/Nothing in your plan\s+changes/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(runSweep).toHaveBeenCalledWith('session-1', expect.any(Function));
    expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();
    await act(async () => { pending.resolve(response); await pending.promise; });
  });

  it('shows the checks finished so far while it runs', async () => {
    const pending = deferred<SweepResponse>();
    vi.mocked(runSweep).mockImplementation((_sid, onProgress) => {
      onProgress?.({
        status: 'running', stage: 'check 2 of 2: Store windows 60 minutes wider', elapsedSeconds: 75,
        progress: { done: 2, total: 3, checks: [windows] },
      });
      return pending.promise;
    });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/2 of 3 solved · 1m 15s/)).toBeVisible();
    expect(screen.getByText('Store windows 60 minutes wider')).toBeVisible();
    await act(async () => { pending.resolve(response); await pending.promise; });
  });

  it('ranks the result, names the best change and links the Question that decides it', async () => {
    vi.mocked(runSweep).mockResolvedValue(response);
    const onOpenQuestion = vi.fn();
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} onOpenQuestion={onOpenQuestion} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/Best: One more Highline driver/)).toBeVisible();
    expect(screen.getByText('20 routes, $93,256')).toBeVisible();
    expect(screen.getByText(/your plan: 19 routes, \$91,000/)).toBeVisible();
    expect(screen.getByText('−1 route')).toBeVisible();
    expect(screen.getByText('−$3,269')).toBeVisible();
    // what made no difference is folded away, not given a card
    expect(screen.getByText('Made no difference (1)')).toBeVisible();
    expect(screen.getByText('Store windows 60 minutes wider').closest('li')).not.toHaveClass('sweep-row');
    expect(screen.getByText(/Driver and area checks: Driver counts are assumed\./)).toBeVisible();
    expect(screen.getByText(/3 solves in 3m 12s/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Acme decides this: Question R07' }));
    expect(onOpenQuestion).toHaveBeenCalledWith('SLC-R07');
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled();
  });

  it('says plainly when no single change did anything', async () => {
    vi.mocked(runSweep).mockResolvedValue({ ...response, best: null, checks: [windows], left_out: [] });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText('No single check changed this plan.')).toBeVisible();
    expect(screen.getByText(/not held back by the rules checked here/)).toBeVisible();
  });

  it('says so when no route was removed but a check helped in another way', async () => {
    const clears: SweepCheck = {
      ...windows, id: 'relay:Montana', kind: 'staffing', label: 'One more Montana relay turn',
      delta: { routes: 0, cost_usd: 2058, miles: 249, violations: -1 }, verdict: 'clears_findings',
      headline: 'Clears 1 finding; costs about $2,058 more.',
    };
    vi.mocked(runSweep).mockResolvedValue({ ...response, best: null, checks: [clears, windows], left_out: [] });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/but 1 helped in other ways/)).toBeVisible();
    expect(screen.getByText('One more Montana relay turn')).toBeVisible();
    expect(screen.getByText('+$2,058')).toBeVisible();
    expect(screen.getByText('−1 finding')).toBeVisible();
  });

  it('lists checks that failed or did not run with the reason', async () => {
    const failed: SweepCheck = {
      ...windows, id: 'driver:Boise', label: 'One more Boise driver', status: 'failed',
      reason: 'RuntimeError: solver blew up', verdict: undefined, delta: undefined, headline: undefined,
    };
    vi.mocked(runSweep).mockResolvedValue({ ...response, best: null, checks: [windows, failed], left_out: [] });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText('RuntimeError: solver blew up')).toBeVisible();
    expect(screen.getByText('One more Boise driver')).toBeVisible();
  });

  it('marks the result out of date once the plan changes', async () => {
    vi.mocked(runSweep).mockResolvedValue(response);
    const { rerender } = render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    await screen.findByText(/Best:/);
    expect(screen.queryByText(/The plan changed after this check/)).not.toBeInTheDocument();
    rerender(<WhatWouldSavePanel sessionId="session-1" resultRevision={2} />);
    expect(screen.getByText(/The plan changed after this check/)).toBeVisible();
  });

  it('starts clean for another plan session and reports a failure', async () => {
    vi.mocked(runSweep).mockResolvedValueOnce(response);
    const { rerender } = render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    await screen.findByText(/Best:/);
    rerender(<WhatWouldSavePanel sessionId="session-2" resultRevision={1} />);
    expect(screen.queryByText(/Best:/)).not.toBeInTheDocument();
    vi.mocked(runSweep).mockRejectedValueOnce(new Error('sweep failed — 409: run Parse + Optimize first'));
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/409: run Parse \+ Optimize first/)).toBeVisible();
  });

  it('says when your plan is better than the checks start from, and whether each check beats it', async () => {
    vi.mocked(runSweep).mockResolvedValue({
      ...response, plan: thoroughPlan, control: oneStartControl,
      checks: [montanaAhead, boiseLevel, windows], best: montanaAhead, left_out: [],
    });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/Your plan is better than that, usually because it used the thorough search/)).toBeVisible();
    expect(screen.getByText(/not a saving on your plan/)).toBeVisible();
    // the Best box and the card of the check that beats the plan both say so, with the check's own totals
    expect(screen.getAllByText(/It beats your plan/)).toHaveLength(2);
    expect(screen.getAllByText('20 routes, $76,000')).toHaveLength(2);
    expect(screen.getByText(/Best: One more Montana driver/).closest('.sweep-best')).not.toHaveClass('sweep-best--none');
    // a check that only gets back to the plan's 21 routes at a higher cost does not
    expect(screen.getAllByText(/It does not beat your plan yet/)).toHaveLength(1);
    expect(screen.getByText('21 routes, $80,506')).toBeVisible();
  });

  it('keeps the Best box neutral when the best check does not beat the plan', async () => {
    vi.mocked(runSweep).mockResolvedValue({
      ...response, plan: thoroughPlan, control: oneStartControl, checks: [boiseLevel, windows], best: boiseLevel, left_out: [],
    });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    const best = await screen.findByText(/Best: Boise and Eastern Idaho may share a set/);
    expect(best.closest('.sweep-best')).toHaveClass('sweep-best--none');
    expect(screen.getAllByText(/It does not beat your plan yet/)).toHaveLength(2); // the Best box and the card
  });

  it('adds nothing about the plan when the plan is no better than the checks start from', async () => {
    vi.mocked(runSweep).mockResolvedValue({ ...response, plan: { ...response.control } });
    render(<WhatWouldSavePanel sessionId="session-1" resultRevision={1} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check this plan' }));
    expect(await screen.findByText(/Best: One more Highline driver/)).toBeVisible();
    expect(screen.queryByText(/Your plan is better than that/)).not.toBeInTheDocument();
    expect(screen.queryByText(/beat your plan/)).not.toBeInTheDocument();
  });

  it('judges the plan and a check by routes first, then by cost beyond the noise', () => {
    const plan = { routes: 21, cost_usd: 78311, miles: 0, violations: 0 };
    expect(planBeatsControl(plan, { ...plan, routes: 22 })).toBe(true);
    expect(planBeatsControl(plan, { ...plan, cost_usd: 85611 })).toBe(true);
    expect(planBeatsControl(plan, { ...plan, cost_usd: 78311 + 200 })).toBe(false); // inside the noise
    expect(planBeatsControl(plan, { ...plan, routes: 20, cost_usd: 99999 })).toBe(false); // the control has fewer routes
    expect(planBeatsControl(plan, { ...plan })).toBe(false);
    expect(beatsPlan({ ...share, routes: 20, cost_usd: 90000 }, plan)).toBe(true);
    expect(beatsPlan({ ...share, routes: 21, cost_usd: 78000 }, plan)).toBe(false); // $311 is not worth a conversation here
    expect(beatsPlan({ ...share, routes: 21, cost_usd: 77000 }, plan)).toBe(true);
    expect(beatsPlan({ ...share, routes: 22, cost_usd: 70000 }, plan)).toBe(false);
    expect(beatsPlan({ ...share, status: 'failed', routes: undefined, cost_usd: undefined }, plan)).toBe(false);
  });

  it('writes elapsed time in seconds, then minutes', () => {
    expect(elapsedLabel(9.4)).toBe('9s');
    expect(elapsedLabel(75)).toBe('1m 15s');
    expect(elapsedLabel(600)).toBe('10m 00s');
  });
});
