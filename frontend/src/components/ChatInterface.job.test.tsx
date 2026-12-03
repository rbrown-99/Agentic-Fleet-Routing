import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { OptimizeProgress } from '../services/apiClient';
import type { McpChatResponse } from '../services/mcpClient';
import ChatInterface from './ChatInterface';

vi.mock('../services/mcpClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/mcpClient')>();
  return { ...actual, askMcpJob: vi.fn() };
});
import { askMcpJob } from '../services/mcpClient';

const mockAsk = askMcpJob as unknown as ReturnType<typeof vi.fn>;

const reply: McpChatResponse = {
  text: 'Routes go from 21 to 22 and the cost rises by $1,200.',
  server: 'R',
  server_label: 'R-MCP',
  tool_calls: [{ server: 'R', tool: 'reoptimize', args: { capacity_relaxation_pct: 0.05 }, ok: true, elapsed_ms: 41_000 }],
  new_result: { session_id: 's1', result: { total_routes: 22 } } as unknown as McpChatResponse['new_result'],
};

/** A turn the test finishes by hand, so what the panel shows in between can be read. */
function pendingTurn() {
  const turn = {
    onProgress: (() => undefined) as (p: OptimizeProgress) => void,
    resolve: (() => undefined) as (r: McpChatResponse) => void,
    reject: (() => undefined) as (e: Error) => void,
  };
  mockAsk.mockImplementationOnce((_request, onProgress) => {
    turn.onProgress = onProgress;
    return new Promise<McpChatResponse>((resolve, reject) => {
      turn.resolve = resolve;
      turn.reject = reject;
    });
  });
  return {
    progress: (stage: string, elapsedSeconds: number) => act(() => turn.onProgress({ status: 'running', stage, elapsedSeconds })),
    finish: (r: McpChatResponse = reply) => act(async () => { turn.resolve(r); }),
    fail: (message: string) => act(async () => { turn.reject(new Error(message)); }),
  };
}

function setup(props: Partial<React.ComponentProps<typeof ChatInterface>> = {}) {
  const onResult = vi.fn();
  render(<ChatInterface sessionId="s1" onResult={onResult} activeMcp="R" announceResults={false} {...props} />);
  return { onResult };
}

function ask(text: string) {
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask the routing copilot' }), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
}

const typing = () => document.querySelector('.typing-msg');

describe('the Copilot answers as a job', () => {
  beforeEach(() => {
    mockAsk.mockReset();
  });

  it('asks the turn once, with the plan and what the reader has open, and shows the answer with its tool trace', async () => {
    const turn = pendingTurn();
    const { onResult } = setup({ uiContext: { selectedRouteId: 'R03' } });
    ask('What if we loosened capacity by 5%?');

    expect(mockAsk).toHaveBeenCalledTimes(1);
    expect(mockAsk.mock.calls[0][0]).toMatchObject({
      server: 'R', prompt: 'What if we loosened capacity by 5%?', sessionId: 's1', uiContext: { selectedRouteId: 'R03' },
    });
    await turn.finish();

    expect(await screen.findByText(/Routes go from 21 to 22/)).toBeVisible();
    expect(screen.getByText('R-MCP')).toBeVisible();
    expect(screen.getByText('1 tool call')).toBeVisible();
    expect(onResult).toHaveBeenCalledWith(reply.new_result);
    expect(typing()).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Ask the routing copilot' })).toBeEnabled();
  });

  it('says what the Copilot is doing and for how long while the turn runs', async () => {
    const turn = pendingTurn();
    setup();
    ask('Re-optimize without store 26.');

    expect(typing()).toHaveTextContent('Thinking…');
    await turn.progress('thinking', 2);
    expect(typing()).toHaveTextContent('Thinking…');
    await turn.progress('tool:reoptimize', 12);
    expect(typing()).toHaveTextContent('Re-solving the plan with your changes (up to a minute on a full board)… 12 s');
    await turn.progress('thinking', 58);
    expect(typing()).toHaveTextContent('Thinking… 58 s');
    await turn.progress('answering', 61);
    expect(typing()).toHaveTextContent('Writing the answer… 61 s');

    // Nothing but the one indicator while it works: no empty bubble stacked above it.
    expect(document.querySelectorAll('.msg.agent')).toHaveLength(2);
    await turn.finish();
    expect(await screen.findByText(/Routes go from 21 to 22/)).toBeVisible();
  });

  it.each([
    ['tool:optimize', 'Re-running the optimizer (up to a minute on a full board)…'],
    ['tool:update_staffing', 'Applying the staffing change (up to a minute on a full board)…'],
    ['tool:validate', 'Checking the plan against the rules…'],
    ['tool:move_stops', 'Moving the stop…'],
    ['tool:get_optimization_run', 'Reading the plan…'],
    ['tool:get_staffing', 'Reading the staffing…'],
    ['tool:get_manifest_json', 'Reading the manifest…'],
    ['tool:list_purchase_orders', 'Looking up the orders…'],
    ['tool:get_combo_eligible_stores', 'Looking up the combo-eligible stores…'],
    ['tool:something_new', 'Running something_new…'],
  ])('names the tool %s for the reader', async (stage, label) => {
    const turn = pendingTurn();
    setup();
    ask('Go.');
    await turn.progress(stage, 1);
    expect(typing()).toHaveTextContent(label);
    await turn.finish();
    await screen.findByText(/Routes go from 21 to 22/);
  });

  it('keeps the input and Send disabled until the turn ends', async () => {
    const turn = pendingTurn();
    setup();
    ask('Go.');
    expect(screen.getByRole('textbox', { name: 'Ask the routing copilot' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    await turn.finish();
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Ask the routing copilot' })).toBeEnabled());
  });

  it('reports a failed turn once, with its reason, and never asks it again', async () => {
    const turn = pendingTurn();
    const { onResult } = setup();
    ask('Re-optimize.');
    await turn.fail('Copilot failed — RuntimeError: the agent stopped');

    expect(await screen.findByText('Error: Copilot failed — RuntimeError: the agent stopped')).toBeVisible();
    expect(mockAsk).toHaveBeenCalledTimes(1);
    expect(onResult).not.toHaveBeenCalled();
    expect(typing()).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Ask the routing copilot' })).toBeEnabled();
  });

  it('shows the refusal when the Copilot is still on the previous question', async () => {
    mockAsk.mockRejectedValueOnce(new Error('The Copilot is still working on your previous question about this plan. Wait for its answer, then ask again.'));
    setup();
    ask('And again?');
    expect(await screen.findByText(/Error: The Copilot is still working on your previous question/)).toBeVisible();
    expect(mockAsk).toHaveBeenCalledTimes(1);
  });

  it('keeps each answer with its own tool trace across turns', async () => {
    const first = pendingTurn();
    setup();
    ask('First question.');
    await first.finish();
    await screen.findByText(/Routes go from 21 to 22/);

    const second = pendingTurn();
    ask('Second question.');
    await second.finish({ ...reply, text: 'A second answer.', tool_calls: [] });
    expect(await screen.findByText('A second answer.')).toBeVisible();

    const messages = document.querySelector('.messages') as HTMLElement;
    const agent = Array.from(messages.querySelectorAll('.msg.agent')).filter((node) => !node.classList.contains('typing-msg'));
    // The welcome note, the first answer (with its trace) and the second (with none).
    expect(agent).toHaveLength(3);
    expect(within(agent[1] as HTMLElement).getByText('1 tool call')).toBeVisible();
    expect(within(agent[2] as HTMLElement).queryByText(/tool call/)).not.toBeInTheDocument();
  });
});
