import { useEffect, useMemo, useRef, useState } from 'react';
import { ask, getSuggestions, summarize } from '../services/agentClient';
import { askMcpJob, getMcpSuggestions, type McpServerId, type McpToolInvocation, type UiContext } from '../services/mcpClient';
import type { ChatMessage, OptimizeResponse } from '../types';
import { getPlanReadiness } from '../utils/planReadiness';
import { routeDisplayId } from '../utils/routeLabels';
import BrandLogo from './BrandLogo';
import MessageBody from './MessageBody';

interface Props {
  sessionId?: string;
  result?: OptimizeResponse;
  onResult: (r: OptimizeResponse) => void;
  /**
   * Which MCP server should answer chat. When set, the chat routes through
   * the backend MCP proxy (`/api/mcp/chat`) instead of the local rules-based
   * agent. The toggle in the header drives this.
   */
  activeMcp?: McpServerId;
  /**
   * Live snapshot of what the user has open / clicked in the UI. The MCP
   * agent receives a flattened version of this and uses it to interpret
   * "this route" / "this stop" references and surface the latest manual
   * edit without an extra tool call.
   */
  uiContext?: UiContext;
  /** Called when the user clicks the × inside the focus pill so the
   *  next prompt is plan-wide instead of route-scoped. */
  onClearFocus?: () => void;
  /** Compact route-workbench presentation used inside the drill-down drawer. */
  variant?: 'rail' | 'route';
  /** Route chat stays focused and does not echo every external plan refresh. */
  announceResults?: boolean;
}

const AUTO_PLAN_HEADINGS = [
  '**Plan release-ready.**',
  '**Draft plan requires action.**',
  '**Draft plan requires staffing confirmation.**',
  '**Draft plan requires relay driver artifacts.**',
];

/** Optional metadata attached to agent replies so we can render badges + tool-call traces. */
interface AgentMeta {
  server?: McpServerId;
  serverLabel?: string;
  toolCalls?: McpToolInvocation[];
}

/** What the Copilot is doing right now, as the job reports it (`thinking`, `tool:<name>` or `answering`). */
interface Progress {
  stage?: string;
  seconds: number;
}

const TOOL_LABEL: Record<string, string> = {
  reoptimize: 'Re-solving the plan with your changes',
  optimize: 'Re-running the optimizer',
  update_staffing: 'Applying the staffing change',
  move_stops: 'Moving the stop',
  validate: 'Checking the plan against the rules',
  plan_relays: 'Planning relays',
  mark_paired_routes: 'Pairing drivers',
  delay_impact: 'Projecting the delay',
  sensitivity_lcv: 'Running the trailer what-if',
  compare: 'Comparing the plans',
  explain: 'Reading the route',
  get_optimization_run: 'Reading the plan',
  get_staffing: 'Reading the staffing',
  get_manifest_json: 'Reading the manifest',
  list_purchase_orders: 'Looking up the orders',
  get_combo_eligible_stores: 'Looking up the combo-eligible stores',
};
// A re-solve repeats the plan's own search, which takes up to a minute on a full board.
const SLOW_TOOLS = new Set(['reoptimize', 'optimize', 'update_staffing']);

/** The typing row's text: what is happening, and for how long once it is more than a moment. */
function describeProgress(progress?: Progress): string {
  const tool = progress?.stage?.startsWith('tool:') ? progress.stage.slice(5) : undefined;
  const what = tool
    ? `${TOOL_LABEL[tool] ?? `Running ${tool}`}${SLOW_TOOLS.has(tool) ? ' (up to a minute on a full board)' : ''}`
    : progress?.stage === 'answering' ? 'Writing the answer' : 'Thinking';
  const seconds = Math.round(progress?.seconds ?? 0);
  return seconds >= 5 ? `${what}… ${seconds} s` : `${what}…`;
}

export default function ChatInterface({
  sessionId,
  result,
  onResult,
  activeMcp,
  uiContext,
  onClearFocus,
  variant = 'rail',
  announceResults = variant === 'rail',
}: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      role: 'agent',
      content: variant === 'route'
        ? 'Ask about this route\'s freight, sequence, HOS, windows, cost, relay legs, or supported fixes.'
        : 'Choose the DC and load today\'s boards in Plan setup. Once the plan is ready, I can validate it, explain routes, and model changes.',
    },
  ]);
  // Per-message metadata, indexed by message position. Sparse on purpose —
  // we only attach an entry to MCP-routed replies.
  const [meta, setMeta] = useState<Record<number, AgentMeta>>({});
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  // What the Copilot is doing while a turn runs, for the typing row.
  const [progress, setProgress] = useState<Progress>();
  const [expanded, setExpanded] = useState(false);
  const messagesRef = useRef<HTMLDivElement>(null);
  // Tracks the last result we've already announced (either via a chat reply or
  // via the auto-summary effect below) so we don't double-post.
  const lastAnnouncedResultRef = useRef<OptimizeResponse | undefined>(undefined);
  // Tracks the last manual /api/move-stops edit we've auto-summarized so a
  // re-render with the same move object doesn't trigger duplicate messages.
  const lastAnnouncedMoveKeyRef = useRef<string | undefined>(undefined);
  const focusedRoute = result?.result.routes.find(
    (route) => route.route_id === uiContext?.selectedRouteId,
  );
  const focusedRouteLabel = focusedRoute
    ? routeDisplayId(focusedRoute.route_id, focusedRoute.temperature_group)
    : uiContext?.selectedRouteId;

  // Only Salt Lake City has relay turns; a Denver plan gets a chip set without the relay question.
  const planHasRelays = (result?.result.dc_context?.profile_id ?? 'slc') === 'slc';
  const suggestions = useMemo(
    () => (activeMcp
      ? getMcpSuggestions(activeMcp, !!result, {
          routeId: uiContext?.selectedRouteId,
          routeLabel: focusedRouteLabel,
          stopCode: uiContext?.selectedStopCode,
        }, planHasRelays)
      : getSuggestions({ hasResult: !!result })),
    [activeMcp, result, uiContext?.selectedRouteId, uiContext?.selectedStopCode, focusedRouteLabel, planHasRelays],
  );

  // Auto-scroll to the most recent message whenever a new one arrives or we
  // start/stop the typing indicator.
  useEffect(() => {
    const el = messagesRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    } else {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages, busy]);

  // Esc collapses the expanded view.
  useEffect(() => {
    if (!expanded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpanded(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [expanded]);

  // When a new optimization result arrives from outside the chat, post the
  // same summary the agent would give if asked. Chat-initiated changes pre-stamp
  // the ref inside `send()` so they don't double-post.
  useEffect(() => {
    if (!announceResults) return;
    if (!result) return;
    if (result === lastAnnouncedResultRef.current) return;
    lastAnnouncedResultRef.current = result;
    const readiness = getPlanReadiness(result.result);
    const heading = readiness.release_ready
      ? '**Plan release-ready.**'
      : readiness.status === 'action_required'
        ? '**Draft plan requires action.**'
        : readiness.status === 'confirmation_required'
          ? '**Draft plan requires staffing confirmation.**'
          : '**Draft plan requires relay driver artifacts.**';
    setMessages((prev) => [
      ...prev.filter((message) => !(
        message.role === 'agent'
        && AUTO_PLAN_HEADINGS.some((prefix) => message.content.startsWith(prefix))
      )),
      { role: 'agent', content: `${heading}\n\n${summarize(result)}` },
    ]);
  }, [announceResults, result]);

  // Auto-summarize each manual drag-and-drop /api/move-stops edit into the
  // chat thread so the dispatcher has a running log of what they changed
  // (and the destination route's fresh utilization + plan cost). Dedupes
  // on the move's `atIso` timestamp so the same edit can't post twice
  // even if React re-renders with a stable object reference.
  useEffect(() => {
    if (variant === 'route') return;
    const move = uiContext?.lastMove;
    if (!move || !result) return;
    const key = `${move.stop}|${move.from}|${move.to}|${move.atIso}`;
    if (lastAnnouncedMoveKeyRef.current === key) return;
    lastAnnouncedMoveKeyRef.current = key;

    const plan = result.result;
    const dst = plan.routes.find((r) => r.route_id === move.to);
    const src = plan.routes.find((r) => r.route_id === move.from);
    const fmt$ = (n: number) => `$${n.toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
    const fmtPct = (n: number) => `${(n * 100).toFixed(0)}%`;

    const lines: string[] = [
      `**Manual edit** — moved \`${move.stop}\` from \`${move.from}\` → \`${move.to}\`.`,
    ];
    if (dst) {
      lines.push(
        `\`${move.to}\` now: ${dst.stops.length} stops · ${fmtPct(dst.weight_utilization)} weight · ${fmtPct(dst.cube_utilization)} cube · ${fmt$(dst.estimated_cost_usd)}.`,
      );
    }
    if (!src) {
      lines.push(`\`${move.from}\` is now empty and dropped from the plan.`);
    }
    lines.push(`Plan total: ${plan.total_routes} routes · ${plan.total_miles.toFixed(0)} mi · ${fmt$(plan.total_cost_usd)}.`);

    setMessages((prev) => [
      ...prev,
      { role: 'agent', content: lines.join('\n\n') },
    ]);
  }, [variant, uiContext?.lastMove, result]);

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed) return;
    const next: ChatMessage[] = [...messages, { role: 'user', content: trimmed }];
    setMessages(next);
    setInput('');
    setBusy(true);
    try {
      if (activeMcp) {
        // Reserve the slot for the reply so its badge and tool trace stay attached to it by index,
        // whatever the page appends to the thread while the Copilot works.
        const replyIdx = next.length;
        setMessages([...next, { role: 'agent', content: '' }]);
        setProgress({ stage: 'thinking', seconds: 0 });
        // The turn runs as a job on the server, so a re-solve inside it can take as long as it needs. It is
        // asked once: if it fails the reader sees why, and nothing is run a second time behind their back.
        const reply = await askMcpJob(
          { server: activeMcp, prompt: trimmed, sessionId, result, uiContext },
          (p) => setProgress({ stage: p.stage, seconds: p.elapsedSeconds }),
        );
        setMessages((prev) => {
          if (prev.length <= replyIdx) return prev;
          const copy = prev.slice();
          copy[replyIdx] = { role: 'agent', content: reply.text };
          return copy;
        });
        setMeta((prev) => ({
          ...prev,
          [replyIdx]: {
            server: reply.server,
            serverLabel: reply.server_label,
            toolCalls: reply.tool_calls,
          },
        }));
        if (reply.new_result) {
          lastAnnouncedResultRef.current = reply.new_result;
          onResult(reply.new_result);
        }
      } else {
        const reply = await ask(trimmed, { sessionId, result });
        setMessages([...next, { role: 'agent', content: reply.text }]);
        if (reply.newResult) {
          // The reply already contains the summary, so flag this result as
          // announced before bubbling it up to the parent — prevents the effect
          // above from posting a duplicate when `result` flows back as a prop.
          lastAnnouncedResultRef.current = reply.newResult;
          onResult(reply.newResult);
        }
      }
    } catch (e: any) {
      setMessages([...next, { role: 'agent', content: `Error: ${e.message || e}` }]);
    } finally {
      setBusy(false);
      setProgress(undefined);
    }
  }

  return (
    <>
      {variant === 'rail' && expanded && (
        <div className="chat-backdrop" onClick={() => setExpanded(false)} aria-hidden />
      )}
      <div className={`chat chat-${variant}${expanded ? ' chat-expanded' : ''}`} data-demo={variant === 'rail' ? 'copilot' : undefined}>
        <div className="chat-header">
          <span className="chat-title">
            <span className="chat-avatar" aria-hidden>◆</span>
            {variant === 'route' ? 'Route copilot' : 'Routing copilot'}
            {uiContext?.selectedRouteId && (
              <span className="chat-focus-pill" title={`Chat is focused on ${focusedRouteLabel}${uiContext.selectedStopCode ? ` · stop ${uiContext.selectedStopCode}` : ''}. Click × to clear.`}>
                <span className="chat-focus-dot" aria-hidden />
                {focusedRouteLabel}
                {uiContext.selectedStopCode ? ` · ${uiContext.selectedStopCode}` : ''}
                {variant === 'rail' && onClearFocus && (
                  <button
                    type="button"
                    className="chat-focus-clear"
                    onClick={onClearFocus}
                    aria-label="Clear chat focus"
                    title="Clear focus — next prompt will be plan-wide"
                  >×</button>
                )}
              </span>
            )}
          </span>
          {variant === 'rail' && (
            <button
              type="button"
              className="chat-expand-btn"
              onClick={() => setExpanded((v) => !v)}
              title={expanded ? 'Collapse (Esc)' : 'Expand for more room'}
              aria-label={expanded ? 'Collapse chat' : 'Expand chat'}
            >
              {expanded ? '⤡ Collapse' : '⤢ Expand'}
            </button>
          )}
        </div>
        <div className="messages" ref={messagesRef} role="log" aria-label="Copilot conversation" tabIndex={0}>
          {messages.map((m, i) => {
            const mm = meta[i];
            // While the Copilot works, the agent slot is an empty placeholder reserved for its reply. Skip
            // rendering it so we don't show an empty bubble stacked above the typing indicator (the "double
            // indicator" bug); the reply fills it, or an error replaces it, when the turn ends.
            if (m.role === 'agent' && !m.content && busy) {
              return null;
            }
            return (
              <div key={i} className={`msg ${m.role}`}>
                {m.role === 'agent' && mm?.server && (
                  <div className={`mcp-badge mcp-badge-${mm.server.toLowerCase()}`}>
                    <span className={`mcp-dot mcp-dot-${mm.server.toLowerCase()}`} aria-hidden />
                    {mm.serverLabel || `${mm.server}-MCP`}
                  </div>
                )}
                <MessageBody content={m.content} />
                {m.role === 'agent' && mm?.toolCalls && mm.toolCalls.length > 0 && (
                  <ToolCallTrace calls={mm.toolCalls} />
                )}
              </div>
            );
          })}
          {busy && (
            <div className="msg agent typing-msg" aria-label="Assistant is thinking">
              <span className="typing-logo" aria-hidden>
                <BrandLogo height={28} variant="mark" />
              </span>
              <span className="typing-label">{describeProgress(progress)}</span>
            </div>
          )}
        </div>
        {suggestions.length > 0 && (
          <div className="chat-suggestions" role="group" aria-label="Suggested prompts">
            {suggestions.map((s) => (
              <button
                key={s.label}
                type="button"
                className="chip-suggest"
                onClick={() => send(s.prompt)}
                disabled={busy}
                title={s.prompt}
              >
                {s.label}
              </button>
            ))}
          </div>
        )}
        <div className="input-row">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
            rows={2}
            placeholder={activeMcp
              ? variant === 'route'
                ? 'Ask about this route'
                : 'Ask the copilot — e.g. "explain my busiest route"'
              : 'Ask anything — e.g. "what if we lose 45-45 trailers?"'}
            disabled={busy}
            aria-label="Ask the routing copilot"
          />
          <button onClick={() => send(input)} disabled={busy || !input.trim()}>Send</button>
        </div>
      </div>
    </>
  );
}

// ──────────────────────────────────────────────────────────────────────────
// Collapsible tool-call trace for MCP replies. Lets demo audiences see
// exactly which tool fired with what args + how long it took.
// ──────────────────────────────────────────────────────────────────────────

function ToolCallTrace({ calls }: { calls: McpToolInvocation[] }) {
  const [open, setOpen] = useState(false);
  const summary = `${calls.length} tool call${calls.length === 1 ? '' : 's'}`;
  const anyError = calls.some((c) => !c.ok);
  return (
    <details
      className={`mcp-trace${anyError ? ' has-error' : ''}`}
      open={open}
      onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
    >
      <summary>
        <span className="mcp-trace-caret" aria-hidden>{open ? '▾' : '▸'}</span>
        <span className="mcp-trace-label">{summary}</span>
        {anyError && <span className="mcp-trace-warn"> · error</span>}
      </summary>
      <ol className="mcp-trace-list">
        {calls.map((c, i) => (
          <li key={i} className={`mcp-trace-item${c.ok ? '' : ' error'}`}>
            <div className="mcp-trace-row">
              <code className="mcp-trace-tool">{c.server}-MCP · {c.tool}</code>
              <span className="mcp-trace-time">{c.elapsed_ms} ms</span>
            </div>
            <pre className="mcp-trace-args">{JSON.stringify(c.args, null, 2)}</pre>
            {!c.ok && c.error && <div className="mcp-trace-err">{c.error}</div>}
          </li>
        ))}
      </ol>
    </details>
  );
}
