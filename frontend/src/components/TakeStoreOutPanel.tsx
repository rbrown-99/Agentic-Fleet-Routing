import { useMemo, useState } from 'react';
import { reoptimize } from '../services/apiClient';
import type { OptimizeResponse } from '../types';

interface Props {
  sessionId: string;
  resp: OptimizeResponse;
  onResult: (r: OptimizeResponse) => void;
}

/** Store numbers typed in the box: split on commas, semicolons and spaces, no repeats. */
export function parseStoreNumbers(text: string): string[] {
  return Array.from(new Set(text.split(/[\s,;]+/).map((token) => token.trim()).filter(Boolean)));
}

interface PlanStore {
  code: string;
  weight: number;
  cube: number;
  routes: number;
}

/** The stores the plan delivers, with the freight each carries across all of its routes. */
export function storesOnPlan(resp: OptimizeResponse): Map<string, PlanStore> {
  const stores = new Map<string, PlanStore>();
  for (const route of resp.result.routes ?? []) {
    for (const stop of route.stops ?? []) {
      const found = stores.get(stop.location_code) ?? { code: stop.location_code, weight: 0, cube: 0, routes: 0 };
      found.weight += stop.weight_delivered_lbs;
      found.cube += stop.cube_delivered;
      found.routes += 1;
      stores.set(stop.location_code, found);
    }
  }
  return stores;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;

/**
 * Leave a store off the plan and re-plan the rest (SLC, 2026-11-06: "Is there a way to remove a store from the solve
 * and reoptimize?"). The re-plan is a what-if on the plan's own board, so Optimize puts the store back.
 */
export default function TakeStoreOutPanel({ sessionId, resp, onResult }: Props) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const stores = useMemo(() => storesOnPlan(resp), [resp]);
  const typed = parseStoreNumbers(text);
  const unknown = typed.filter((code) => !stores.has(code));
  const left = typed.filter((code) => stores.has(code));
  const everything = left.length > 0 && left.length === stores.size;
  const leftWeight = Math.round(left.reduce((sum, code) => sum + (stores.get(code)?.weight ?? 0), 0));
  const leftCube = Math.round(left.reduce((sum, code) => sum + (stores.get(code)?.cube ?? 0), 0));
  const leftRoutes = new Set(
    (resp.result.routes ?? [])
      .filter((route) => (route.stops ?? []).some((stop) => left.includes(stop.location_code)))
      .map((route) => route.route_id),
  ).size;
  const noun = left.length === 1 ? 'store' : 'stores';

  async function go() {
    if (busy || !typed.length || unknown.length || everything) return;
    setBusy(true);
    setErr(null);
    setDone(null);
    try {
      const updated = await reoptimize(sessionId, {
        remove_locations: left,
        extra_consideration: `Planned without ${noun} ${left.join(', ')} at the router's request`,
      });
      onResult(updated);
      setDone(
        `Re-planned without ${noun} ${left.join(', ')}. Their ${leftWeight.toLocaleString()} lb and ${leftCube.toLocaleString()} cube are not on this plan. Optimize again to put them back.`,
      );
      setText('');
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="append-panel takeout-panel">
      <h3>Take a store out</h3>
      <p className="append-help">
        Leave a store off this plan and re-plan the rest. Its freight is not delivered by the new plan, and Optimize
        puts it back.
      </p>
      <label className="takeout-field">
        <span className="takeout-label">Store numbers</span>
        <input
          className="takeout-input"
          type="text"
          list={`takeout-stores-${sessionId}`}
          value={text}
          disabled={busy}
          placeholder="For example 130 or 130, 126"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') void go(); }}
        />
        <datalist id={`takeout-stores-${sessionId}`}>
          {Array.from(stores.keys()).map((code) => <option key={code} value={code} />)}
        </datalist>
      </label>
      {left.length > 0 && !unknown.length && !everything && (
        <p className="append-help takeout-preview">
          {plural(left.length, 'store')} on {plural(leftRoutes, 'route')}: {leftWeight.toLocaleString()} lb and{' '}
          {leftCube.toLocaleString()} cube would come off the plan.
        </p>
      )}
      {unknown.length > 0 && (
        <div className="err">{unknown.length === 1 ? `Store ${unknown[0]} is` : `Stores ${unknown.join(', ')} are`} not on this plan.</div>
      )}
      {everything && <div className="err">That is every store on the plan. Leave at least one in.</div>}
      <button
        type="button"
        className="append-cta"
        disabled={busy || !typed.length || unknown.length > 0 || everything}
        onClick={() => void go()}
      >
        {busy ? 'Re-planning…' : 'Re-plan without these stores'}
      </button>
      {err && <div className="err">{err}</div>}
      {done && <div className="append-success">{done}</div>}
    </div>
  );
}
