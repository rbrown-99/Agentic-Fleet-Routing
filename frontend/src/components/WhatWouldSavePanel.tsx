import { useEffect, useRef, useState } from 'react';
import { Lightbulb } from 'lucide-react';
import { runSweep } from '../services/apiClient';
import type { OptimizeProgress, SweepCheck, SweepResponse, SweepTotals, SweepVerdict } from '../services/apiClient';

interface Props {
  sessionId: string;
  /** Changes whenever the plan does; a check made on an earlier plan is marked out of date. */
  resultRevision: number;
  onOpenQuestion?: (questionId: string) => void;
}

type Phase = 'idle' | 'running' | 'done' | 'failed';

const TONE: Record<SweepVerdict, 'good' | 'warn' | 'flat'> = {
  saves_route: 'good',
  saves_money: 'good',
  clears_findings: 'good',
  trade_off: 'warn',
  no_change: 'flat',
  no_gain: 'flat',
};

/** A check that changed the plan for the better, or traded one thing for another: worth a card of its own. */
const isHelpful = (check: SweepCheck) =>
  check.status === 'checked' && !!check.verdict && check.verdict !== 'no_change' && check.verdict !== 'no_gain';

const money = (n: number) => `$${Math.round(Math.abs(n)).toLocaleString('en-US')}`;
const signed = (n: number) => (n < 0 ? '−' : '+');
const routesText = (n: number) => `${n} route${n === 1 ? '' : 's'}`;
const totalsText = (t: { routes: number; cost_usd: number }) => `${routesText(t.routes)}, ${money(t.cost_usd)}`;
// Below this a cost difference is noise (the same bar the server uses for "worth a conversation").
const noise = (cost: number) => Math.max(100, 0.005 * Math.abs(cost));

/**
 * The plan came out better than the plan the checks start from. That is usual when it used the thorough search, which
 * the checks (one start each, to stay fast) do not, so a card's change is measured against a weaker starting point
 * than the plan itself.
 */
export function planBeatsControl(plan: SweepTotals, control: SweepTotals): boolean {
  return plan.routes < control.routes
    || (plan.routes === control.routes && plan.cost_usd <= control.cost_usd - noise(control.cost_usd));
}

function ownTotals(check: SweepCheck): { routes: number; cost_usd: number } | null {
  return check.status === 'checked' && check.routes !== undefined && check.cost_usd !== undefined
    ? { routes: check.routes, cost_usd: check.cost_usd }
    : null;
}

/** Whether a check's own plan is better than the router's plan, on routes and then on cost. */
export function beatsPlan(check: SweepCheck, plan: SweepTotals): boolean {
  const own = ownTotals(check);
  return !!own && (own.routes < plan.routes
    || (own.routes === plan.routes && own.cost_usd <= plan.cost_usd - noise(plan.cost_usd)));
}

function VersusPlan({ check, plan, className }: { check: SweepCheck; plan: SweepTotals; className: string }) {
  const own = ownTotals(check);
  if (!own) return null;
  const better = beatsPlan(check, plan);
  return (
    <span className={`${className}${better ? ` ${className}--better` : ''}`}>
      {better ? 'It beats your plan' : 'It does not beat your plan yet'}: <strong>{totalsText(own)}</strong> against {totalsText(plan)}.
    </span>
  );
}

export function elapsedLabel(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  return whole < 60 ? `${whole}s` : `${Math.floor(whole / 60)}m ${String(whole % 60).padStart(2, '0')}s`;
}

function shortId(id: string): string {
  return id.replace(/^(SLC|DEN)-/, '');
}

function Chips({ delta }: { delta: SweepTotals }) {
  const chips: { text: string; good: boolean; title: string }[] = [];
  if (delta.routes) {
    chips.push({
      text: `${signed(delta.routes)}${Math.abs(delta.routes)} route${Math.abs(delta.routes) === 1 ? '' : 's'}`,
      good: delta.routes < 0, title: 'Routes against the plan solved with no change',
    });
  }
  if (Math.abs(delta.cost_usd) >= 1) {
    chips.push({ text: `${signed(delta.cost_usd)}${money(delta.cost_usd)}`, good: delta.cost_usd < 0, title: 'Cost against the plan solved with no change' });
  }
  if (delta.violations) {
    chips.push({
      text: `${signed(delta.violations)}${Math.abs(delta.violations)} finding${Math.abs(delta.violations) === 1 ? '' : 's'}`,
      good: delta.violations < 0, title: 'Findings that need action, against the plan solved with no change',
    });
  }
  if (!chips.length) return <span className="sweep-chip sweep-chip--flat">no change</span>;
  return (
    <>
      {chips.map((chip) => (
        <span key={chip.text} className={`sweep-chip sweep-chip--${chip.good ? 'good' : 'bad'}`} title={chip.title}>{chip.text}</span>
      ))}
    </>
  );
}

function CheckRow({ check, plan, onOpenQuestion }: { check: SweepCheck; plan?: SweepTotals; onOpenQuestion?: (id: string) => void }) {
  const tone = check.status === 'checked' && check.verdict ? TONE[check.verdict] : 'flat';
  return (
    <li className={`sweep-row sweep-row--${tone}`}>
      <div className="sweep-row-top">
        <span className="sweep-row-label">{check.label}</span>
        {check.status === 'checked' && check.delta && <span className="sweep-chips"><Chips delta={check.delta} /></span>}
      </div>
      <p className="sweep-row-headline">
        {check.status === 'checked' ? check.headline : check.reason ?? 'Not checked.'}
      </p>
      <p className="sweep-row-detail">{check.detail}</p>
      {plan && ownTotals(check) && (
        <p className="sweep-row-vs"><VersusPlan check={check} plan={plan} className="sweep-vs" /></p>
      )}
      {check.question_id && onOpenQuestion && (
        <button type="button" className="sweep-question" onClick={() => onOpenQuestion(check.question_id as string)}>
          Acme decides this: Question {shortId(check.question_id)}
        </button>
      )}
    </li>
  );
}

/**
 * "What would save a route?": re-solves copies of the finished plan with one rule relaxed at a time and ranks what
 * helps. Read-only; the plan, its exports and the session do not change. The finished checks appear as they come in.
 */
export default function WhatWouldSavePanel({ sessionId, resultRevision, onOpenQuestion }: Props) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [progress, setProgress] = useState<OptimizeProgress | null>(null);
  const [response, setResponse] = useState<SweepResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checkedRevision, setCheckedRevision] = useState<number | null>(null);
  const run = useRef(0);

  useEffect(() => {
    // A different plan session starts from a clean panel; a run still going for the old one is ignored.
    run.current += 1;
    setPhase('idle');
    setProgress(null);
    setResponse(null);
    setError(null);
    setCheckedRevision(null);
    return () => { run.current += 1; };
  }, [sessionId]);

  async function check() {
    if (phase === 'running') return;
    const mine = ++run.current;
    const revision = resultRevision;
    setPhase('running');
    setError(null);
    setResponse(null);
    setProgress(null);
    try {
      const done = await runSweep(sessionId, (p) => { if (run.current === mine) setProgress(p); });
      if (run.current !== mine) return;
      setResponse(done);
      setCheckedRevision(revision);
      setPhase('done');
    } catch (e: unknown) {
      if (run.current !== mine) return;
      setError(e instanceof Error ? e.message : String(e));
      setPhase('failed');
    }
  }

  const stale = phase === 'done' && checkedRevision !== resultRevision;
  const running = phase === 'running';
  const partial = progress?.progress;
  const total = partial?.total ?? 0;
  const done = partial?.done ?? 0;
  const checks = response?.checks ?? [];
  const helpful = checks.filter(isHelpful);
  const flat = checks.filter((c) => c.status === 'checked' && !isHelpful(c));
  const notChecked = checks.filter((c) => c.status !== 'checked');
  // Only when the plan is ahead of the control do the cards need the plan's own totals beside them.
  const ahead = response ? planBeatsControl(response.plan, response.control) : false;
  const planForCards = ahead && response ? response.plan : undefined;

  return (
    <div className="sweep-panel" data-demo="what-would-save">
      <h3><Lightbulb size={13} strokeWidth={2} aria-hidden /> What would save a route?</h3>
      <p className="sweep-help">
        Solves a copy of this plan again with one rule relaxed at a time, and ranks what helps. Nothing in your plan
        changes. It takes a few minutes.
      </p>
      <button type="button" className="sweep-cta" disabled={running} onClick={check}>
        {running ? 'Checking…' : response ? 'Check again' : 'Check this plan'}
      </button>

      {running && (
        <div className="sweep-progress" role="status">
          <div className="sweep-progress-bar" aria-hidden>
            <span style={{ width: `${total ? Math.max(4, Math.round((done / total) * 100)) : 4}%` }} />
          </div>
          <span>
            {total ? `${done} of ${total} solved` : 'Starting'}
            {progress ? ` · ${elapsedLabel(progress.elapsedSeconds)}` : ''}
          </span>
          {progress?.stage && <span className="sweep-progress-stage">{progress.stage}</span>}
        </div>
      )}
      {running && !!partial?.checks.length && (
        <ul className="sweep-live" aria-label="Checks finished so far">
          {partial.checks.map((c) => (
            <li key={c.id}>
              <span>{c.label}</span>
              {c.status === 'checked' && c.delta ? <span className="sweep-chips"><Chips delta={c.delta} /></span> : <span className="sweep-chip">not checked</span>}
            </li>
          ))}
        </ul>
      )}

      {phase === 'failed' && <div className="err">{error}</div>}

      {phase === 'done' && response && (
        <div className={`sweep-result${stale ? ' sweep-result--stale' : ''}`}>
          {stale && (
            <div className="sweep-stale" role="status">The plan changed after this check. Check again to match it.</div>
          )}
          <p className="sweep-baseline">
            Plan solved with no change: <strong>{response.control.routes} routes, {money(response.control.cost_usd)}</strong>
            {(response.plan.routes !== response.control.routes || Math.abs(response.plan.cost_usd - response.control.cost_usd) >= 1) && (
              <> (your plan: {response.plan.routes} routes, {money(response.plan.cost_usd)})</>
            )}
          </p>
          {planForCards && (
            <p className="sweep-baseline-note">
              Your plan is better than that, usually because it used the thorough search. Each card shows what a rule is
              worth to this one-start search, not a saving on your plan. Re-optimize with the change to see what the
              thorough search does with it.
            </p>
          )}
          {response.best ? (
            <div
              className={`sweep-best${planForCards && !beatsPlan(response.best, planForCards) ? ' sweep-best--none' : ''}`}
              role="status"
            >
              <strong>Best: {response.best.label}.</strong> {response.best.headline}
              {planForCards && <VersusPlan check={response.best} plan={planForCards} className="sweep-best-vs" />}
            </div>
          ) : helpful.length ? (
            <div className="sweep-best sweep-best--none" role="status">
              <strong>No single check removed a route</strong>, but {helpful.length} helped in other ways.
            </div>
          ) : (
            <div className="sweep-best sweep-best--none" role="status">
              <strong>No single check changed this plan.</strong> It is not held back by the rules checked here.
            </div>
          )}
          {helpful.length > 0 && (
            <ul className="sweep-list">
              {helpful.map((c) => <CheckRow key={c.id} check={c} plan={planForCards} onOpenQuestion={onOpenQuestion} />)}
            </ul>
          )}
          {flat.length > 0 && (
            <details className="sweep-flat">
              <summary>Made no difference ({flat.length})</summary>
              <ul>
                {flat.map((c) => (
                  <li key={c.id}>
                    {c.label}
                    {c.verdict === 'no_gain' && <span className="sweep-flat-note"> {c.headline}</span>}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {notChecked.length > 0 && (
            <ul className="sweep-list">
              {notChecked.map((c) => <CheckRow key={c.id} check={c} onOpenQuestion={onOpenQuestion} />)}
            </ul>
          )}
          {response.left_out.map((item) => (
            <p key={item.id} className="sweep-left-out">{item.label}: {item.reason}</p>
          ))}
          <p className="sweep-foot">
            {response.solves} solves in {elapsedLabel(response.elapsed_seconds)}. {response.note}
          </p>
        </div>
      )}
    </div>
  );
}
