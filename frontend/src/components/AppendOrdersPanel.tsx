import { useState } from 'react';
import { FilePlus2 } from 'lucide-react';
import { appendOrders } from '../services/apiClient';
import type { DcContext, OptimizeResponse } from '../types';

interface Props {
  sessionId: string;
  onResult: (r: OptimizeResponse) => void;
  dcContext?: DcContext;
}

/**
 * Post-run file refresh panel. Accepts additional Routable Order Boards or
 * updated Store Trailer Restrictions / Driver Schedule workbooks and re-runs
 * the optimizer while preserving the session id.
 *
 * Customer ask 2026-06-03 (Aaron): "instead of having to like try and
 * combine those two files together and run it again, maybe the option to
 * either add an additional file…and then re-optimize."
 */
export default function AppendOrdersPanel({ sessionId, onResult, dcContext }: Props) {
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const session = dcContext?.routing_session;

  async function go() {
    if (!files.length || busy) return;
    setBusy(true);
    setErr(null);
    setSuccess(null);
    try {
      const r = await appendOrders(sessionId, files);
      onResult(r);
      const added = r.added_orders ?? 0;
      const addons = r.addons ?? {};
      const changes: string[] = [];
      if (added > 0) changes.push(`${added} new order line${added === 1 ? '' : 's'}`);
      if ((addons.store_restrictions ?? 0) > 0) {
        changes.push(`${addons.store_restrictions} store restriction${addons.store_restrictions === 1 ? '' : 's'}`);
      }
      if ((addons.daily_profiles ?? 0) > 0) {
        changes.push(`${addons.daily_profiles} daily staffing profile${addons.daily_profiles === 1 ? '' : 's'}`);
      }
      if ((addons.combo_eligible_stores ?? 0) > 0) {
        changes.push(`${addons.combo_eligible_stores} combo-eligible stores`);
      }
      setSuccess(`${changes.length ? `Updated ${changes.join(', ')}.` : 'Inputs refreshed.'} Plan re-optimized.`);
      setFiles([]);
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="append-panel">
      <h3>Update plan inputs</h3>
      <p className="append-help">
        {session
          ? `Add more ${dcContext?.label} boards for this ${session.label} session (dispatch ${session.dispatch_date}). Boards from another wave, date or DC are rejected.`
          : 'Add Routable Order Boards or refresh Store Trailer Restrictions and Driver Schedule workbooks without losing this session.'}
      </p>
      <label className={`append-file${files.length ? ' append-file--ready' : ''}`}>
        <input
          className="append-file-input"
          type="file"
          accept=".xlsx"
          multiple
          disabled={busy}
          onChange={(e) => setFiles(Array.from(e.target.files || []))}
        />
        <span className="append-file-icon" aria-hidden><FilePlus2 size={17} strokeWidth={1.9} /></span>
        <span className="append-file-hint">
          {files.length === 0
            ? (session ? 'Choose or drop more order boards…' : 'Choose or drop order boards or operating workbooks…')
            : `${files.length} file${files.length === 1 ? '' : 's'} ready: ${files.map((f) => f.name).join(', ')}`}
        </span>
      </label>
      <button
        type="button"
        className="append-cta"
        disabled={busy || files.length === 0}
        onClick={go}
      >
        {busy ? 'Updating & re-optimizing…' : `Apply ${files.length || ''} file${files.length === 1 ? '' : 's'} and re-optimize`}
      </button>
      {err && <div className="err">{err}</div>}
      {success && <div className="append-success">{success}</div>}
    </div>
  );
}
