import { useEffect, useState } from 'react';
import type { OptimizationResult, NaiveBaseline } from '../types';
import { recomputeBaseline, type BaselineMode } from '../services/apiClient';
import { isAcmeMode } from '../utils/brandMode';

interface Props {
  result: OptimizationResult;
  sessionId?: string;
}

const MODE_LABELS: Record<BaselineMode, string> = {
  one_truck_per_store:     '1 truck per store (dock segregation)',
  one_truck_per_stop:      '1 truck per (store, temp group) — worst case',
  k_stops_per_truck:       'K-stops-per-truck (hand-grouped)',
};

const fmt$ = (n: number | undefined) =>
  n === undefined || n === null ? '—' : `$${Math.round(n).toLocaleString()}`;
const fmtRate = (n: number | undefined) =>
  n === undefined || n === null
    ? '—'
    : n.toLocaleString('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 2 });

export default function CostComparison({ result, sessionId }: Props) {
  const [baseline, setBaseline] = useState<NaiveBaseline>(result.naive_baseline);
  const [optimizedCost, setOptimizedCost] = useState(result.total_cost_usd);
  const [savingsUsd, setSavingsUsd] = useState(result.savings_usd);
  const [savingsPct, setSavingsPct] = useState(result.savings_percent);
  const [mode, setMode] = useState<BaselineMode>(
    (baseline.mode as BaselineMode) || 'one_truck_per_store',
  );
  const [stopsPerTruck, setStopsPerTruck] = useState(4);
  const [includeFixed, setIncludeFixed] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setBaseline(result.naive_baseline);
    setOptimizedCost(result.total_cost_usd);
    setSavingsUsd(result.savings_usd);
    setSavingsPct(result.savings_percent);
  }, [result]);

  const { total_miles, total_routes } = result;

  async function applyOpts() {
    if (!sessionId) return;
    setBusy(true);
    setErr(null);
    try {
      const resp = await recomputeBaseline(sessionId, {
        mode,
        stops_per_truck: stopsPerTruck,
        include_fixed_cost: includeFixed,
      });
      setBaseline(resp.baseline);
      if (resp.optimized_cost_usd !== null) setOptimizedCost(resp.optimized_cost_usd);
      if (resp.savings_usd !== null) setSavingsUsd(resp.savings_usd);
      if (resp.savings_percent !== null) setSavingsPct(resp.savings_percent);
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  const cb = baseline.cost_breakdown || {};
  const rc = baseline.rate_card || {};
  const perMinute = result.cost_model === 'per_minute';
  const fixedRate = perMinute ? rc.fixed_per_trip : rc.fixed_per_route;
  const driveLabel = perMinute ? 'Driving' : 'Miles';
  const nonDriveLabel = perMinute ? 'Non-driving' : 'Stops';
  const mileCost = cb.miles_cost ?? 0;
  const stopCost = cb.stop_cost ?? 0;
  const fixedCost = cb.fixed_cost ?? 0;
  const breakdownTotal = mileCost + stopCost + fixedCost || baseline.total_cost_usd;

  return (
    <div className="cost-compare">
      <div className="cost-compare-head">
        <h4 aria-level={2}>Cost comparison</h4>
        <span className="cc-benchmark-label">Naive baseline: no planning</span>
      </div>
      <p className="cc-intro">
        The Savings card compares the plan with this simple &ldquo;no planning&rdquo; version of the same day: one truck
        per store, priced at the same rates. It is not {isAcmeMode() ? 'the legacy router\u2019s' : 'Legacy Router\u2019s'} plan or the previous plan.
      </p>

      <table>
        <thead>
          <tr><th><span className="sr-only">Measure</span></th><th>Optimized</th><th>Naive baseline</th><th>Δ</th></tr>
        </thead>
        <tbody>
          <tr>
            <td>Routes</td>
            <td>{total_routes}</td>
            <td>{baseline.total_routes}</td>
            <td>{total_routes - baseline.total_routes}</td>
          </tr>
          <tr>
            <td>Miles</td>
            <td>{total_miles.toFixed(0)}</td>
            <td>{baseline.total_miles.toFixed(0)}</td>
            <td>{(total_miles - baseline.total_miles).toFixed(0)}</td>
          </tr>
          <tr>
            <td>Cost</td>
            <td>{fmt$(optimizedCost)}</td>
            <td>{fmt$(baseline.total_cost_usd)}</td>
            <td className={savingsUsd >= 0 ? 'savings' : 'loss'}>
              {fmt$(-savingsUsd)} ({savingsPct.toFixed(1)}%)
            </td>
          </tr>
        </tbody>
      </table>

      <div className="cc-baseline-note">
        <strong>Baseline policy:</strong>{' '}
        {baseline.description || MODE_LABELS[mode]}
      </div>

      {/* Breakdown of how the baseline cost was built */}
      <div className="cc-breakdown">
        <div className="cc-breakdown-title">How the baseline is calculated</div>
        {breakdownTotal > 0 && (
          <div className="cc-bar" aria-label="Baseline cost composition">
            <div
              className="cc-bar-seg cc-bar-miles"
              style={{ width: `${(mileCost / breakdownTotal) * 100}%` }}
              title={`${driveLabel}: ${fmt$(mileCost)}`}
            >
              {(mileCost / breakdownTotal) > 0.1 && <span>{driveLabel} {fmt$(mileCost)}</span>}
            </div>
            <div
              className="cc-bar-seg cc-bar-stops"
              style={{ width: `${(stopCost / breakdownTotal) * 100}%` }}
              title={`${nonDriveLabel}: ${fmt$(stopCost)}`}
            >
              {(stopCost / breakdownTotal) > 0.08 && <span>{nonDriveLabel} {fmt$(stopCost)}</span>}
            </div>
            <div
              className="cc-bar-seg cc-bar-fixed"
              style={{ width: `${(fixedCost / breakdownTotal) * 100}%` }}
              title={`Fixed: ${fmt$(fixedCost)}`}
            >
              {(fixedCost / breakdownTotal) > 0.08 && <span>Fixed {fmt$(fixedCost)}</span>}
            </div>
          </div>
        )}
        <table className="cc-breakdown-table">
          <thead>
            <tr><th>Component</th><th>Quantity</th><th>Rate</th><th>Cost</th></tr>
          </thead>
          <tbody>
            <tr>
              <td>{driveLabel}</td>
              <td>{perMinute ? `${Number(baseline.options?.drive_minutes ?? 0).toFixed(1)} min` : `${baseline.total_miles.toFixed(0)} mi`}</td>
              <td>{perMinute ? `${fmtRate(rc.drive_per_minute)}/min` : `${fmtRate(rc.per_mile)}/mi`}</td>
              <td>{fmt$(mileCost)}</td>
            </tr>
            <tr>
              <td>{perMinute ? 'Non-driving' : 'Stop visits'}</td>
              <td>{perMinute ? `${Number(baseline.options?.non_drive_minutes ?? 0).toFixed(1)} min` : Number(baseline.options?.total_stop_visits ?? baseline.total_routes)}</td>
              <td>{perMinute ? `${fmtRate(rc.non_drive_per_minute)}/min` : `${fmtRate(rc.per_stop)}/stop`}</td>
              <td>{fmt$(stopCost)}</td>
            </tr>
            <tr>
              <td>{perMinute ? 'Overhead + fixed (per trip)' : 'Fixed (per route)'}</td>
              <td>{baseline.total_routes} {perMinute ? 'trips' : 'routes'}</td>
              <td>{fmtRate(fixedRate)}/{perMinute ? 'trip' : 'route'}</td>
              <td>{fmt$(fixedCost)}</td>
            </tr>
            <tr className="cc-breakdown-total">
              <td colSpan={3}>Total naive cost</td>
              <td>{fmt$(breakdownTotal)}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div className="cc-customize">
          <div className="cc-row">
            <label>
              Baseline mode
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as BaselineMode)}
                disabled={busy}
              >
                <option value="one_truck_per_store">{MODE_LABELS.one_truck_per_store}</option>
                <option value="one_truck_per_stop">{MODE_LABELS.one_truck_per_stop}</option>
                <option value="k_stops_per_truck">{MODE_LABELS.k_stops_per_truck}</option>
              </select>
            </label>
            {mode === 'k_stops_per_truck' && (
              <label>
                Stops per truck
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={stopsPerTruck}
                  onChange={(e) => setStopsPerTruck(Math.max(1, Number(e.target.value) || 1))}
                  disabled={busy}
                />
              </label>
            )}
          </div>
          <label className="cc-checkbox">
            <input
              type="checkbox"
              checked={includeFixed}
              onChange={(e) => setIncludeFixed(e.target.checked)}
              disabled={busy}
            />
            Include fixed {perMinute ? 'per-trip' : 'per-route'} cost ({fmt$(fixedRate ?? 0)}/{perMinute ? 'trip' : 'route'})
          </label>
          <button
            type="button"
            className="cc-apply"
            onClick={applyOpts}
            disabled={busy || !sessionId}
          >
            {busy ? 'Recomputing…' : 'Apply'}
          </button>
          {err && <div className="err">{err}</div>}
          {!sessionId && <div className="cc-hint">No session — run an optimization first.</div>}
      </div>
    </div>
  );
}
