import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Bot, RotateCcw, SendHorizontal, Sparkles, Square, X } from 'lucide-react';
import MessageBody from './MessageBody';
import {
  askArchitectureAgent,
  getArchitectureAgentStatus,
  type ArchitectureAgentStatus,
  type ArchitectureTurn,
} from '../services/architectureAgentClient';

export interface ArchitectureAgentRequest {
  id: number;
  question: string;
  focus?: string;
}

interface Turn extends ArchitectureTurn {
  id: string;
  focus?: string;
  streaming?: boolean;
  error?: boolean;
}

const DEFAULT_LIMITS = { max_turns: 16, max_chars: 4000 };
let nextId = 0;
const turnId = () => `t${++nextId}`;

export function sourceSummary(status?: ArchitectureAgentStatus): string {
  if (!status || status.sources.length === 0) return '';
  return status.sources.map(source => source.title).join(', ');
}

export default function ArchitectureAgent({ request }: { request?: ArchitectureAgentRequest | null }) {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ArchitectureAgentStatus>();
  const [statusError, setStatusError] = useState<string>();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController>();
  const bodyRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const turnsRef = useRef<Turn[]>([]);
  turnsRef.current = turns;
  const busyRef = useRef(false);

  const limits = status?.limits ?? DEFAULT_LIMITS;
  const unavailableReason = statusError ?? (status && !status.available ? status.reason ?? 'The architecture agent is unavailable.' : undefined);

  useEffect(() => {
    if (!open || status || statusError) return;
    getArchitectureAgentStatus().then(setStatus).catch(reason => setStatusError(
      reason instanceof Error ? reason.message : 'The architecture agent is unavailable.',
    ));
  }, [open, status, statusError]);

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  useEffect(() => {
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [turns]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const send = async (question: string, focus?: string) => {
    const text = question.trim().slice(0, limits.max_chars);
    if (!text || busyRef.current) return;
    busyRef.current = true;
    const userTurn: ArchitectureTurn = { role: 'user', content: text };
    const history: ArchitectureTurn[] = [
      ...turnsRef.current
        .filter(turn => !turn.error && turn.content)
        .map((turn): ArchitectureTurn => ({ role: turn.role, content: turn.content.slice(0, limits.max_chars) })),
      userTurn,
    ].slice(-limits.max_turns);
    const replyId = turnId();
    setTurns(current => [
      ...current,
      { id: turnId(), role: 'user', content: text, focus },
      { id: replyId, role: 'assistant', content: '', streaming: true },
    ]);
    setInput('');
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const answer = await askArchitectureAgent(history, focus, {
        signal: controller.signal,
        onDelta: chunk => setTurns(current => current.map(turn => (
          turn.id === replyId ? { ...turn, content: turn.content + chunk } : turn
        ))),
      });
      setTurns(current => current.map(turn => (
        turn.id === replyId ? { ...turn, content: answer || turn.content, streaming: false } : turn
      )));
    } catch (reason) {
      const stopped = controller.signal.aborted;
      const message = reason instanceof Error ? reason.message : 'The architecture agent could not answer. Please retry.';
      setTurns(current => current.map(turn => {
        if (turn.id !== replyId) return turn;
        if (stopped) return { ...turn, streaming: false, content: turn.content || 'Stopped.', error: !turn.content };
        return { ...turn, streaming: false, error: true, content: message };
      }));
    } finally {
      busyRef.current = false;
      setBusy(false);
      abortRef.current = undefined;
    }
  };

  useEffect(() => {
    if (!request) return;
    setOpen(true);
    void send(request.question, request.focus);
    // Each request id is sent exactly once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request?.id]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void send(input);
  };

  const reset = () => {
    abortRef.current?.abort();
    setTurns([]);
    setInput('');
    inputRef.current?.focus();
  };

  const sources = sourceSummary(status);

  return (
    <>
      <button
        type="button"
        className={`arch-agent-launcher ${open ? 'is-open' : ''}`}
        aria-expanded={open}
        aria-controls="arch-agent-panel"
        onClick={() => setOpen(current => !current)}
      >
        <Sparkles size={16} aria-hidden />
        <span>Ask the architecture agent</span>
      </button>

      {open && (
        <section id="arch-agent-panel" className="arch-agent" role="dialog" aria-modal="false" aria-labelledby="arch-agent-title">
          <div className="arch-agent-head">
            <div className="arch-agent-title">
              <span className="arch-agent-icon"><Bot size={18} aria-hidden /></span>
              <div>
                <h2 id="arch-agent-title">Architecture agent</h2>
                <p>Grounded in the engineering handbook, the production plan and the live system</p>
              </div>
            </div>
            <div className="arch-agent-actions">
              {turns.length > 0 && (
                <button type="button" onClick={reset} aria-label="New conversation" title="New conversation">
                  <RotateCcw size={16} aria-hidden />
                </button>
              )}
              <button type="button" onClick={() => setOpen(false)} aria-label="Close architecture agent" title="Close">
                <X size={16} aria-hidden />
              </button>
            </div>
          </div>

          <div className="arch-agent-body" ref={bodyRef} aria-live="polite">
            {turns.length === 0 ? (
              <div className="arch-agent-intro">
                <p>
                  Ask how the routing pilot is built today, how it would run in production, or what is planned.
                  Answers separate <strong>Today</strong>, <strong>Production plan</strong> and <strong>Open</strong> decisions
                  and cite where they come from.
                </p>
                {(status?.suggestions ?? []).length > 0 && (
                  <div className="arch-agent-chips" role="group" aria-label="Suggested questions">
                    {status!.suggestions.map(suggestion => (
                      <button type="button" key={suggestion} className="arch-agent-chip" disabled={Boolean(unavailableReason)}
                        onClick={() => void send(suggestion)}>
                        {suggestion}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              turns.map(turn => (
                <div key={turn.id} className={`arch-msg arch-msg--${turn.role}${turn.error ? ' arch-msg--error' : ''}`}>
                  {turn.role === 'user' ? (
                    <>
                      <p className="arch-msg-text">{turn.content}</p>
                      {turn.focus && <span className="arch-msg-focus">About: {turn.focus}</span>}
                    </>
                  ) : turn.content ? (
                    <div className="arch-msg-text"><MessageBody content={turn.content} /></div>
                  ) : (
                    <span className="arch-typing" role="status">Reading the architecture record…</span>
                  )}
                </div>
              ))
            )}
          </div>

          {unavailableReason && <p className="arch-agent-unavailable" role="alert">{unavailableReason}</p>}

          <form className="arch-agent-compose" onSubmit={submit}>
            <textarea
              ref={inputRef}
              value={input}
              onChange={event => setInput(event.target.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  void send(input);
                }
              }}
              rows={2}
              maxLength={limits.max_chars}
              placeholder="Ask about the architecture, production or future plans…"
              aria-label="Ask the architecture agent"
              disabled={Boolean(unavailableReason)}
            />
            {busy ? (
              <button type="button" className="arch-agent-send" onClick={() => abortRef.current?.abort()} aria-label="Stop the answer">
                <Square size={15} aria-hidden />
              </button>
            ) : (
              <button type="submit" className="arch-agent-send" disabled={!input.trim() || Boolean(unavailableReason)} aria-label="Send question">
                <SendHorizontal size={16} aria-hidden />
              </button>
            )}
          </form>
          <p className="arch-agent-foot">
            {status ? `Model ${status.model}` : 'Connecting…'}
            {sources ? ` · Sources: ${sources}` : ''}
            {' · Answers can be incomplete; decisions live in the handbook and the Questions tab.'}
          </p>
        </section>
      )}
    </>
  );
}
