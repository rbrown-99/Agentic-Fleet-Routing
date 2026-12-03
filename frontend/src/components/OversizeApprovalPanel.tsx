import { useState } from 'react';
import type { OversizeSetOpportunity } from '../types';
import { approveOversize } from '../services/apiClient';

interface Props {
  sessionId?: string;
  opportunities: OversizeSetOpportunity[];
  onResult: (result: unknown) => void;
}

/**
 * Fleet Operations 2026-08-14: "How can we prompt a review and once accepted the engine
 * will automatically move to the set of double?" Running over a trailer's
 * rating is the router's call, so the engine proposes and waits here.
 */
export default function OversizeApprovalPanel({ sessionId, opportunities, onResult }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  if (!sessionId || !opportunities.length) return null;

  async function approve(o: OversizeSetOpportunity) {
    const reason = (reasons[o.location_code] || '').trim();
    if (!reason) return;
    setBusy(o.location_code);
    setError(null);
    try {
      const body = await approveOversize(sessionId!, {
        location_code: o.location_code,
        reason,
      });
      onResult(body.result);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Approval failed.');
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="oversize-panel">
      <h4>Split loads that would fit one trailer</h4>
      <p className="oversize-intro">
        These stores are on more than one truck because nothing they are allowed
        to receive quite holds the day's volume. The largest set each store
        accepts comes up a little short on cube. Weight is within the legal limit
        in every case below, so this is a cube call only.
      </p>
      {error && <div className="oversize-error" role="alert">{error}</div>}
      <ul>
        {opportunities.map((o) => (
          <li key={o.location_code}>
            <div className="oversize-head">
              <strong>{o.location_name || 'Store'} ({o.location_code})</strong>
              <span className="oversize-saving">
                saves {o.routes_saved} {o.routes_saved === 1 ? 'load' : 'loads'}
              </span>
            </div>
            <div className="oversize-detail">
              <div>
                Needs <strong>{o.total_cube.toLocaleString()} cube</strong>. The largest
                set this store accepts is a <strong>{o.trailer_config}</strong> rated{' '}
                {o.cube_capacity.toLocaleString()}, so it is{' '}
                <strong>{o.cube_over.toLocaleString()} cube ({o.cube_over_pct}%) short</strong>{' '}
                and the load was split.
              </div>
              <div className="oversize-weight">
                Weight {o.total_weight_lbs.toLocaleString()} lb of{' '}
                {o.weight_capacity_lbs.toLocaleString()} lb allowed, so weight is not
                the constraint and is never run over.
              </div>
              <div className="oversize-ask">
                Approving accepts {o.cube_over.toLocaleString()} cube over the
                trailer's cube rating and puts the store back on one truck.
              </div>
            </div>
            <div className="oversize-actions">
              <input
                value={reasons[o.location_code] || ''}
                placeholder="Who approved this, and why?"
                onChange={(e) =>
                  setReasons((r) => ({ ...r, [o.location_code]: e.target.value }))
                }
              />
              <button
                type="button"
                disabled={busy === o.location_code || !(reasons[o.location_code] || '').trim()}
                onClick={() => approve(o)}
              >
                {busy === o.location_code ? 'Applying…' : 'Approve and combine'}
              </button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
