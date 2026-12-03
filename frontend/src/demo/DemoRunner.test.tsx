import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { OptimizeResponse } from '../types';
import { createDemoBridge, DemoBridgeContext } from './bridge';
import DemoRunner from './DemoRunner';
import type { DemoScript } from './types';

const recordedPlan = { session_id: '', result: { routes: [], exceptions: [] } } as unknown as OptimizeResponse;

function renderRunner(script: DemoScript, options: { timeScale?: number } = {}) {
  const bridge = createDemoBridge();
  const onExit = vi.fn();
  const act1 = vi.fn();
  const loadRecorded = vi.fn(async () => recordedPlan);
  bridge.register('act', act1);
  bridge.register('demo.loadRecorded', loadRecorded);
  render(
    <DemoBridgeContext.Provider value={bridge}>
      <div data-demo="thing">Thing</div>
      <DemoRunner script={script} speed={1} mode="live" onExit={onExit} onRestart={vi.fn()} timeScale={options.timeScale ?? 0.001} />
    </DemoBridgeContext.Provider>,
  );
  return { bridge, onExit, act1, loadRecorded };
}

const base = { id: 'test', title: 'Test', summary: '', duration: '', sampleNote: '' };

describe('DemoRunner', () => {
  afterEach(() => vi.restoreAllMocks());

  it('runs actions, falls back to the recorded plan and ends on the final card', async () => {
    const script: DemoScript = {
      ...base,
      chapters: [{ id: 'a', title: 'Chapter A', summary: '' }],
      steps: [
        { id: 'one', chapter: 'a', title: 'First', body: 'The demo clicks the thing.', target: 'thing', action: { name: 'act', args: () => 'slc' } },
        { id: 'two', chapter: 'a', title: 'Second', body: 'The demo waits for the backend.', waitFor: { event: 'done', timeoutMs: 30, onTimeout: 'recorded' } },
        { id: 'three', chapter: 'a', title: 'Third', body: (ctx) => `The demo now runs in ${ctx.mode} mode.`, when: (ctx) => ctx.mode === 'recorded' },
        { id: 'end', chapter: 'a', title: 'End', body: 'That is the end of the demo.', target: null, final: true },
      ],
    };
    const { onExit, act1, loadRecorded } = renderRunner(script);

    expect(await screen.findByRole('heading', { name: 'End' }, { timeout: 4000 })).toBeVisible();
    expect(act1).toHaveBeenCalledWith('slc');
    expect(loadRecorded).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Recorded results')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: /Explore this plan/ }));
    expect(onExit).toHaveBeenCalledWith('takeover');
  });

  it('pauses, steps forward on request and exits on Escape', async () => {
    const script: DemoScript = {
      ...base,
      chapters: [{ id: 'a', title: 'Chapter A', summary: '' }],
      steps: [
        { id: 'one', chapter: 'a', title: 'First', body: 'A long explanation that takes a while to read through.', target: null },
        { id: 'end', chapter: 'a', title: 'End', body: 'That is the end of the demo.', target: null, final: true },
      ],
    };
    const { onExit } = renderRunner(script, { timeScale: 1 });

    expect(await screen.findByRole('heading', { name: 'First' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: /Pause/ }));
    expect(screen.getByText('Paused')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: /Next/ }));
    expect(await screen.findByRole('heading', { name: 'End' })).toBeVisible();
    expect(screen.queryByText('Paused')).not.toBeInTheDocument();

    act(() => { fireEvent.keyDown(window, { key: 'Escape' }); });
    expect(onExit).toHaveBeenCalledWith('exit');
  });

  it('still runs a step\'s action when Next is pressed before it finishes', async () => {
    const script: DemoScript = {
      ...base,
      chapters: [{ id: 'a', title: 'Chapter A', summary: '' }],
      steps: [
        { id: 'one', chapter: 'a', title: 'Load it', body: 'The demo loads the board for you to see.', target: 'thing', action: { name: 'act' } },
        { id: 'end', chapter: 'a', title: 'End', body: 'That is the end of the demo.', target: null, final: true },
      ],
    };
    const { act1 } = renderRunner(script, { timeScale: 1 });

    expect(await screen.findByRole('heading', { name: 'Load it' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: /Next/ }));

    expect(await screen.findByRole('heading', { name: 'End' }, { timeout: 4000 })).toBeVisible();
    expect(act1).toHaveBeenCalledTimes(1);
  });

  it('skips a failed step when the script allows it and says so', async () => {
    const script: DemoScript = {
      ...base,
      chapters: [{ id: 'a', title: 'Chapter A', summary: '' }],
      steps: [
        { id: 'one', chapter: 'a', title: 'Move it', body: 'The demo tries a move that fails.', target: null, action: { name: 'missing', onError: 'skip' } },
        { id: 'end', chapter: 'a', title: 'End', body: 'That is the end of the demo.', target: null, final: true },
      ],
    };
    renderRunner(script, { timeScale: 1 });

    expect(await screen.findByText(/could not run/)).toBeVisible();
    expect(await screen.findByRole('heading', { name: 'End' }, { timeout: 8000 })).toBeVisible();
  });
});
