import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { askMcpJob, getMcpSuggestions, type McpChatRequest } from './mcpClient';

/** Minimal Response stand-in for the handful of fields the client reads. */
function res(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    clone() { return this; },
  } as unknown as Response;
}

const reply = {
  text: 'Routes go from 21 to 22.',
  server: 'R',
  server_label: 'R-MCP',
  tool_calls: [{ server: 'R', tool: 'reoptimize', args: {}, ok: true, elapsed_ms: 41_000, error: null }],
  new_result: { session_id: 's1', result: { total_routes: 22 } },
  new_session_id: 's1',
};

const ask: McpChatRequest = {
  server: 'R',
  prompt: 'What if we loosened capacity by 5%?',
  sessionId: 's1',
  uiContext: { selectedRouteId: 'R03', lastMove: { stop: '26', from: 'R01', to: 'R02', atIso: '2026-10-27T01:00:00Z' } },
};

const accepted = (id = 'chat1') => res(202, { job_id: id, session_id: 's1', status: 'queued' });
const working = (stage: string, seconds: number) => res(200, { status: 'running', stage, elapsed_seconds: seconds });
const finished = (response: unknown = reply) => res(200, { status: 'done', stage: 'done', elapsed_seconds: 63, response });
const urlOf = (mock: ReturnType<typeof vi.fn>, call: number) => String(mock.mock.calls[call][0]);
const initOf = (mock: ReturnType<typeof vi.fn>, call: number) => mock.mock.calls[call][1] as RequestInit;

describe('askMcpJob', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  /** Drive the polling loop without waiting on real timers; the catch is attached before any timer runs. */
  async function runWithTimers<T>(p: Promise<T>): Promise<T> {
    const guarded = p.then(
      (v) => ({ ok: true as const, v }),
      (e) => ({ ok: false as const, e }),
    );
    for (let i = 0; i < 60; i++) {
      await vi.advanceTimersByTimeAsync(2_000);
    }
    const settled = await guarded;
    if (!settled.ok) throw settled.e;
    return settled.v;
  }

  it('submits the turn as a job, polls the shared job route and returns the reply', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(accepted())
      .mockResolvedValueOnce(working('thinking', 1))
      .mockResolvedValueOnce(working('tool:reoptimize', 24))
      .mockResolvedValue(finished());
    vi.stubGlobal('fetch', fetchMock);

    const seen: Array<[string | undefined, number]> = [];
    const out = await runWithTimers(askMcpJob(ask, (p) => seen.push([p.stage, p.elapsedSeconds])));

    expect(out).toEqual(reply);
    expect(urlOf(fetchMock, 0)).toContain('/api/mcp/chat/async');
    expect(initOf(fetchMock, 0).method).toBe('POST');
    expect(urlOf(fetchMock, 1)).toContain('/api/optimize/jobs/chat1');
    // Each poll tells the page what the Copilot is doing and for how long.
    expect(seen).toEqual([['queued', 0], ['thinking', 1], ['tool:reoptimize', 24], ['done', 63]]);
  });

  it('sends the same body as the blocking chat route, with snake_case keys', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(accepted()).mockResolvedValue(finished());
    vi.stubGlobal('fetch', fetchMock);
    await runWithTimers(askMcpJob(ask));

    expect(JSON.parse(String(initOf(fetchMock, 0).body))).toEqual({
      server: 'R',
      prompt: 'What if we loosened capacity by 5%?',
      session_id: 's1',
      ui_context: {
        selected_route_id: 'R03',
        last_move: { stop: '26', from: 'R01', to: 'R02', at_iso: '2026-10-27T01:00:00Z' },
      },
    });
    expect(new Headers(initOf(fetchMock, 0).headers).get('Content-Type')).toBe('application/json');
  });

  it('first polls within a second, so a quick answer is not kept waiting', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(accepted()).mockResolvedValue(finished());
    vi.stubGlobal('fetch', fetchMock);
    const pending = askMcpJob(ask);
    pending.catch(() => undefined);

    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(600);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await expect(pending).resolves.toEqual(reply);
  });

  it('shows the reason when the Copilot is still working on the previous question, and does not poll', async () => {
    const detail = 'The Copilot is still working on your previous question about this plan. Wait for its answer, then ask again.';
    const fetchMock = vi.fn().mockResolvedValue(res(409, { detail }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).rejects.toThrow(detail);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('says so in its own words when a refusal has no reason', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res(409, {})));
    await expect(runWithTimers(askMcpJob(ask))).rejects.toThrow('The Copilot is still working on your previous question.');
  });

  it('submits a turn once: a server error is reported, not asked again', async () => {
    const fetchMock = vi.fn().mockResolvedValue(res(500, { detail: 'Backend call failure' }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).rejects.toThrow(/Copilot failed \(HTTP 500/);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('falls back to the blocking chat route, with the same body, when the job route is missing', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(res(404, { detail: 'Not Found' }))
      .mockResolvedValueOnce(res(200, reply));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).resolves.toEqual(reply);
    expect(urlOf(fetchMock, 1)).toContain('/api/mcp/chat');
    expect(urlOf(fetchMock, 1)).not.toContain('/async');
    expect(initOf(fetchMock, 1).body).toBe(initOf(fetchMock, 0).body);
  });

  it('reports a turn that failed on the server with its reason, and does not run it again', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(accepted('chat2'))
      .mockResolvedValue(res(200, { status: 'failed', stage: 'failed', elapsed_seconds: 8, error: 'RuntimeError: the agent stopped' }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).rejects.toThrow('Copilot failed — RuntimeError: the agent stopped');
    expect(fetchMock.mock.calls.filter((call) => String(call[0]).includes('/api/mcp/chat'))).toHaveLength(1);
  });

  it('keeps polling through a dropped poll instead of failing the turn', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(accepted())
      .mockRejectedValueOnce(new Error('network blip'))
      .mockResolvedValueOnce(res(502, {}))
      .mockResolvedValue(finished());
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).resolves.toEqual(reply);
  });

  it('waits out a turn that takes minutes: a poll is a short request however long the turn is', async () => {
    const polls = Array.from({ length: 30 }, (_, i) => working('tool:reoptimize', 2 * (i + 1)));
    const fetchMock = vi.fn().mockResolvedValueOnce(accepted());
    polls.forEach((poll) => fetchMock.mockResolvedValueOnce(poll));
    fetchMock.mockResolvedValue(finished());
    vi.stubGlobal('fetch', fetchMock);

    await expect(runWithTimers(askMcpJob(ask))).resolves.toEqual(reply);
    expect(fetchMock.mock.calls.length).toBe(32);
  });
});

describe('getMcpSuggestions', () => {
  const labels = (chips: { label: string }[]) => chips.map((chip) => chip.label);

  it('offers the relay question where the DC has relay turns', () => {
    expect(labels(getMcpSuggestions('R', true))).toContain('Relay coverage');
    expect(labels(getMcpSuggestions('R', true, undefined, true))).toContain('Relay coverage');
  });

  it('swaps it for a driver-hours question where it has none, keeping the other chips', () => {
    const withRelays = labels(getMcpSuggestions('R', true));
    const without = getMcpSuggestions('R', true, undefined, false);
    expect(labels(without)).not.toContain('Relay coverage');
    expect(labels(without)).toContain('Closest to hours limit');
    expect(without).toHaveLength(withRelays.length);
    expect(without.find((chip) => chip.label === 'Closest to hours limit')?.prompt).toMatch(/driver-hours limit/);
    expect(labels(without)).toContain('Compare vs baseline');
  });

  it('leaves the route-scoped and no-plan chips alone', () => {
    expect(labels(getMcpSuggestions('R', true, { routeId: 'R01' }, false))).toContain('Can it consolidate?');
    expect(labels(getMcpSuggestions('R', false, undefined, false))).toEqual(['What files should I load?', 'What can you do?']);
  });
});
