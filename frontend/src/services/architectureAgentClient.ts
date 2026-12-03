import { apiFetch, BASE } from './apiClient';
import { isAcmeMode, scrubBrandText } from '../utils/brandMode';

export interface ArchitectureAgentSource {
  id: string;
  title: string;
  sections: string[];
  chars: number;
}

export interface ArchitectureAgentStatus {
  available: boolean;
  reason: string | null;
  model: string;
  sources: ArchitectureAgentSource[];
  suggestions: string[];
  limits: { max_turns: number; max_chars: number };
}

export interface ArchitectureTurn {
  role: 'user' | 'assistant';
  content: string;
}

export async function getArchitectureAgentStatus(): Promise<ArchitectureAgentStatus> {
  const r = await apiFetch(`${BASE}/api/architecture-agent`, { cache: 'no-store', signal: AbortSignal.timeout(20_000) });
  if (!r.ok) throw new Error(`The architecture agent is unavailable (HTTP ${r.status}).`);
  return r.json();
}

async function failureMessage(r: Response): Promise<string> {
  const body = await r.json().catch(() => null);
  if (typeof body?.detail === 'string') return body.detail;
  if (r.status === 422) return 'That question could not be sent. Try a shorter question or start a new conversation.';
  return `The architecture agent could not answer (HTTP ${r.status}). Please retry.`;
}

/**
 * Ask the architecture agent and stream the answer. Resolves with the final
 * text; `onDelta` receives chunks as they arrive. Throws on HTTP or stream errors.
 */
export async function askArchitectureAgent(
  messages: ArchitectureTurn[],
  focus: string | undefined,
  handlers: { onDelta?: (text: string) => void; signal?: AbortSignal } = {},
): Promise<string> {
  const r = await apiFetch(`${BASE}/api/architecture-agent/chat/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ messages, focus }),
    signal: handlers.signal,
  });
  if (!r.ok) throw new Error(await failureMessage(r));
  if (!r.body) throw new Error('The architecture agent returned no answer. Please retry.');

  const reader = r.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary: number;
      while ((boundary = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let event = 'message';
        let data = '';
        for (const line of frame.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim();
          else if (line.startsWith('data:')) data += line.slice(5).trim();
        }
        if (!data) continue;
        let payload: { text?: unknown };
        try { payload = JSON.parse(data); } catch { continue; }
        const rawText = typeof payload.text === 'string' ? payload.text : '';
        const text = isAcmeMode() ? scrubBrandText(rawText, true) : rawText;
        if (event === 'delta' && text) handlers.onDelta?.(text);
        else if (event === 'done') return text;
        else if (event === 'error') throw new Error(text || 'The architecture agent could not finish the answer.');
      }
    }
  } finally {
    try { reader.releaseLock(); } catch { /* already released */ }
  }
  throw new Error('The answer was cut off. Please retry.');
}
