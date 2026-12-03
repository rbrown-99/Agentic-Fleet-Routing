/**
 * Client for the backend MCP proxy (`/api/mcp/*`).
 *
 * Drives the per-server chat toggle in the header (R-MCP vs N-MCP). The
 * backend keeps the streamable-HTTP MCP session pool; this module just
 * marshals request/response JSON.
 */
import type { OptimizeResponse } from '../types';
import { apiFetch, BASE, resolveAsJob, type OptimizeProgress } from './apiClient';

export type McpServerId = 'R' | 'N';

export interface McpServerInfo {
  id: McpServerId;
  label: string;
  short_label: string;
  url: string;
  description: string;
}

export interface McpToolInvocation {
  server: McpServerId;
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  elapsed_ms: number;
  error?: string | null;
}

/** Selection snapshot the user has in the UI when they fire a prompt.
 *  All fields optional; the backend uses whichever are present to build
 *  the system-prompt "UI focus" block. */
export interface UiContext {
  /** route_id currently open in the right-side detail drawer. */
  selectedRouteId?: string;
  /** location_code the user clicked inside that drawer, if any. */
  selectedStopCode?: string;
  /** Most recent /api/move-stops edit, surfaced so questions like
   *  "what did I just change?" can answer without a tool call. */
  lastMove?: {
    stop: string;
    from: string;
    to: string;
    /** ISO8601 timestamp of when the move landed. */
    atIso: string;
  };
}

export interface McpChatRequest {
  server: McpServerId;
  prompt: string;
  sessionId?: string;
  result?: OptimizeResponse;
  uiContext?: UiContext;
}

export interface McpChatResponse {
  text: string;
  server: McpServerId;
  server_label: string;
  tool_calls: McpToolInvocation[];
  new_result?: OptimizeResponse;
  new_session_id?: string;
}

export interface McpToolDescriptor {
  name: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
}

export interface McpToolsResponse {
  server: McpServerId;
  tools: McpToolDescriptor[];
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const r = await apiFetch(`${BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const text = await r.text().catch(() => '');
    throw new Error(`POST ${path} failed (${r.status}): ${text.slice(0, 300) || r.statusText}`);
  }
  return r.json() as Promise<T>;
}

async function getJson<T>(path: string): Promise<T> {
  const r = await apiFetch(`${BASE}${path}`);
  if (!r.ok) {
    const text = await r.text().catch(() => '');
    throw new Error(`GET ${path} failed (${r.status}): ${text.slice(0, 300) || r.statusText}`);
  }
  return r.json() as Promise<T>;
}

/** The JSON body the chat routes take: the request with snake_case keys. */
function chatBody(req: McpChatRequest) {
  const ui = req.uiContext;
  return {
    server: req.server,
    prompt: req.prompt,
    session_id: req.sessionId,
    result: req.result,
    ui_context: ui
      ? {
          selected_route_id: ui.selectedRouteId,
          selected_stop_code: ui.selectedStopCode,
          last_move: ui.lastMove
            ? { stop: ui.lastMove.stop, from: ui.lastMove.from, to: ui.lastMove.to, at_iso: ui.lastMove.atIso }
            : undefined,
        }
      : undefined,
  };
}

export async function askMcp(req: McpChatRequest): Promise<McpChatResponse> {
  return postJson<McpChatResponse>('/api/mcp/chat', chatBody(req));
}

/** How long to wait for a chat turn to be accepted; the turn itself runs on, and is polled, after that. */
const CHAT_SUBMIT_TIMEOUT_MS = 60_000;

/**
 * Ask the Copilot as a background job: submit the turn, then poll until it ends.
 *
 * The Static Web App front door buffers a response and drops any request at ~45 s, and a turn that waits on the model
 * and a re-solve takes longer than that (a what-if on a full board was cut at 45.05 s with HTTP 500 and nothing
 * streamed), so the turn runs on the server and every request here is short. `onProgress` hears what it is doing:
 * `stage` is `thinking`, `tool:<name>` or `answering`.
 *
 * A turn is submitted once and never asked again after it fails: its tools may already have changed the plan. Falls
 * back to the blocking /api/mcp/chat when the job route is missing, so a front-end deploy that lands before the
 * backend still works.
 */
export async function askMcpJob(
  req: McpChatRequest,
  onProgress?: (p: OptimizeProgress) => void,
): Promise<McpChatResponse> {
  const url = `${BASE}/api/mcp/chat/async`;
  const submit = async () => {
    const r = await apiFetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(chatBody(req)),
      signal: AbortSignal.timeout(CHAT_SUBMIT_TIMEOUT_MS),
    });
    if (r.status === 409) {
      // The Copilot is still on the previous question about this plan; say so as it does.
      const body = await r.json().catch(() => ({}));
      throw new Error(typeof body?.detail === 'string' ? body.detail : 'The Copilot is still working on your previous question.');
    }
    return r;
  };
  return resolveAsJob<McpChatResponse>('Copilot', url, submit, () => askMcp(req), onProgress);
}

export async function listMcpServers(): Promise<McpServerInfo[]> {
  const data = await getJson<{ servers: McpServerInfo[] }>('/api/mcp/servers');
  return data.servers;
}

export async function listMcpTools(server: McpServerId): Promise<McpToolDescriptor[]> {
  const data = await getJson<McpToolsResponse>(`/api/mcp/tools?server=${server}`);
  return data.tools;
}

type ChipSet = { label: string; prompt: string }[];

const R_DEFAULT_WITH_RESULT: ChipSet = [
  { label: 'Top dispatch actions',       prompt: 'Validate this plan and give me the top three dispatch actions in plain language.' },
  { label: 'Relay coverage',             prompt: 'Which routes need relay turns, and how many are still uncovered?' },
  { label: 'At-risk deliveries',         prompt: 'Which deliveries have the least window margin?' },
  { label: 'Consolidation options',      prompt: 'Which low-utilization routes are the best consolidation candidates?' },
  { label: 'Compare vs baseline',        prompt: 'Compare this plan to the naive baseline, and say what the baseline is.' },
];

// Denver has no relay turns, so its chip set swaps the relay question for a driver-hours one.
const R_DEFAULT_WITH_RESULT_NO_RELAYS: ChipSet = R_DEFAULT_WITH_RESULT.map((chip) => (chip.label === 'Relay coverage'
  ? { label: 'Closest to hours limit', prompt: 'Which routes are closest to their driver-hours limit?' }
  : chip));

const R_DEFAULT_NO_RESULT: ChipSet = [
  { label: 'What files should I load?', prompt: 'What files should I load?' },
  { label: 'What can you do?',          prompt: 'What can you do?' },
];

const N_DEFAULT: ChipSet = [
  { label: 'Restrictions in UT',            prompt: 'restrictions in UT' },
  { label: 'Restrictions in CO',            prompt: 'restrictions in CO' },
  { label: 'Geocode Salt Lake City',        prompt: 'geocode Salt Lake City' },
  { label: 'Directions SLC → Boise',        prompt: 'directions from Salt Lake City to Boise' },
  { label: 'Isochrone from Denver, 90 min', prompt: 'isochrone from Denver within 90 min' },
  { label: 'What can you do?',              prompt: 'what can you do' },
];

export function getMcpSuggestions(
  server: McpServerId,
  hasResult: boolean,
  focus?: { routeId?: string; routeLabel?: string; stopCode?: string },
  relays = true,
): ChipSet {
  // When the dispatcher has a route open in the drawer, swap the generic
  // suggestion chips for route-scoped ones. This keeps the chat tied to
  // what the user is actually looking at.
  if (server === 'R' && focus?.routeId) {
    const rid = focus.routeLabel || focus.routeId;
    const stop = focus.stopCode;
    const out: ChipSet = [
      { label: `Explain ${rid}`,                   prompt: 'Explain this route in dispatcher language.' },
      { label: 'What needs action?',               prompt: 'What must I fix on this route before release?' },
      { label: 'Can it consolidate?',              prompt: 'Can this route be consolidated with another compatible route?' },
      { label: 'Delivery-window risk',             prompt: 'What is the delivery-window risk on this route?' },
    ];
    if (stop) {
      out.unshift({ label: `Why is ${stop} on ${rid}?`, prompt: `Why is this stop on this route?` });
    }
    return out;
  }
  if (server === 'R') {
    if (!hasResult) return R_DEFAULT_NO_RESULT;
    return relays ? R_DEFAULT_WITH_RESULT : R_DEFAULT_WITH_RESULT_NO_RELAYS;
  }
  const base = [...N_DEFAULT];
  if (hasResult) {
    base.push({ label: 'Recommend a trailer', prompt: 'recommend trailer for busiest route' });
  }
  return base;
}
