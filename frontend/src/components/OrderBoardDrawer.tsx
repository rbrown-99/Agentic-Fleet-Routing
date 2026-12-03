import { useEffect, useMemo, useRef, useState } from 'react';
import type { OrdersResponse, RawOrder } from '../types';
import { getOrders } from '../services/apiClient';

interface Props {
  sessionId?: string;
  open: boolean;
  onClose: () => void;
  /** When the user clicks a destination chip we surface that as a hint
   *  to the parent so it can scroll the route table / map focus to that
   *  store. Optional. */
  onPickDestination?: (locationCode: string, temperatureGroup: string) => void;
}

/** A pinned right-side drawer that renders the Routable Order Board the
 *  solver consumed (post-parse, pre-aggregation). Mirrors Acme's
 *  dispatcher panel — one row per order line, filterable by district /
 *  state / cross-dock flag / commodity. Lets the dispatcher trace a stop
 *  back to the orders that produced it without leaving the browser.
 *
 *  Lazy-fetches on first open; refetches when sessionId changes. */
export default function OrderBoardDrawer({ sessionId, open, onClose, onPickDestination }: Props) {
  const [data, setData] = useState<OrdersResponse | undefined>();
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | undefined>();
  const [filterDistrict, setFilterDistrict] = useState<string | undefined>();
  const [filterState, setFilterState] = useState<string | undefined>();
  const [filterTempBlock, setFilterTempBlock] = useState<'ALL' | 'FRESH' | 'FROZEN' | 'GROCERY'>('ALL');
  const [filterCross, setFilterCross] = useState<'ALL' | 'CROSSDOCK' | 'STANDARD'>('ALL');
  const [filterRouted, setFilterRouted] = useState<'ALL' | 'ROUTED' | 'UNROUTED'>('ALL');
  const [filterDest, setFilterDest] = useState<string>('');

  useEffect(() => {
    setData(undefined);
    setErr(undefined);
    setLoading(false);
    setFilterDistrict(undefined);
    setFilterState(undefined);
    setFilterTempBlock('ALL');
    setFilterCross('ALL');
    setFilterRouted('ALL');
    setFilterDest('');
  }, [sessionId]);

  useEffect(() => {
    if (!open) setLoading(false);
  }, [open]);

  // Opening moves focus into the drawer, so Esc closes it, and closing hands focus back to what opened it.
  const drawerRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    drawerRef.current?.focus({ preventScroll: true });
    return () => {
      if (opener && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, [open]);

  useEffect(() => {
    if (!open || !sessionId || data || loading) return;
    let cancelled = false;
    setLoading(true);
    setErr(undefined);
    getOrders(sessionId)
      .then((r) => { if (!cancelled) setData(r); })
      .catch((e: any) => { if (!cancelled) setErr(e?.message || String(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  // Do not depend on `loading`: setting it true would run this effect's cleanup
  // and cancel the request that just started before it can populate `data`.
  }, [open, sessionId, data]); // eslint-disable-line react-hooks/exhaustive-deps

  const orders = data?.orders ?? [];
  const heldReasonCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const order of data?.held_orders ?? []) {
      const label = order.held_reason_label || order.held_reason || 'Held';
      counts.set(label, (counts.get(label) ?? 0) + 1);
    }
    return [...counts.entries()];
  }, [data?.held_orders]);
  const filtered = useMemo<RawOrder[]>(() => {
    let out = orders;
    if (filterDistrict) out = out.filter((o) => o.district === filterDistrict);
    if (filterState) out = out.filter((o) => o.state === filterState);
    if (filterTempBlock !== 'ALL') {
      out = out.filter((o) => {
        const block = tempBlock(o.temperature_group);
        // map our two combo block labels to their underlying primary
        // for filter purposes (a FRESH+GRO order matches FRESH).
        if (filterTempBlock === 'FRESH'   && (block === 'FRESH'   || block === 'FRESH+GRO')) return true;
        if (filterTempBlock === 'FROZEN'  && (block === 'FROZEN'  || block === 'FROZEN+GRO')) return true;
        if (filterTempBlock === 'GROCERY' && block === 'GROCERY') return true;
        return block === filterTempBlock;
      });
    }
    if (filterCross === 'CROSSDOCK') out = out.filter((o) => o.is_crossdock);
    else if (filterCross === 'STANDARD') out = out.filter((o) => !o.is_crossdock);
    if (filterRouted === 'ROUTED') out = out.filter((o) => o.routed);
    else if (filterRouted === 'UNROUTED') out = out.filter((o) => !o.routed);
    if (filterDest.trim()) {
      const q = filterDest.trim().toLowerCase();
      out = out.filter((o) => o.location_code.toLowerCase().includes(q));
    }
    return out;
  }, [orders, filterDistrict, filterState, filterTempBlock, filterCross, filterRouted, filterDest]);

  // Totals strip — re-runs on filter changes.
  const totals = useMemo(() => {
    const weight = filtered.reduce((s, o) => s + o.weight_lbs, 0);
    const cube = filtered.reduce((s, o) => s + o.cube, 0);
    const cases = filtered.reduce((s, o) => s + o.cases, 0);
    const xd = filtered.filter((o) => o.is_crossdock).length;
    return { weight, cube, cases, xd };
  }, [filtered]);

  if (!open) return null;

  return (
    <aside
      ref={drawerRef}
      className="orderboard-drawer"
      role="complementary"
      aria-label="Order Board"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onClose();
      }}
    >
      <header className="orderboard-head">
        <div>
          <strong>Routable Order Board</strong>
          {data && (
            <span className="orderboard-sub">
              {data.summary.n_orders} lines · {data.summary.unique_destinations} stores
              {data.summary.crossdock_count > 0 ? ` · ${data.summary.crossdock_count} XDOCK` : ''}
            </span>
          )}
        </div>
        <button type="button" className="orderboard-close" onClick={onClose} aria-label="close">×</button>
      </header>

      {loading && <div className="orderboard-state">Loading orders…</div>}
      {err && <div className="orderboard-error">Couldn't load orders: {err}</div>}

      {data && (
        <>
          <div className="orderboard-filters">
            <input
              type="search"
              className="orderboard-search"
              placeholder="Destination contains…"
              value={filterDest}
              onChange={(e) => setFilterDest(e.target.value)}
            />
            <div className="orderboard-chip-row">
              {(['ALL', 'FRESH', 'FROZEN', 'GROCERY'] as const).map((tg) => (
                <button
                  key={tg}
                  type="button"
                  className={`orderboard-chip${filterTempBlock === tg ? ' active' : ''}`}
                  onClick={() => setFilterTempBlock(tg)}
                >
                  {tg === 'ALL' ? 'All temps' : tg}
                </button>
              ))}
            </div>
            <div className="orderboard-chip-row">
              {(['ALL', 'CROSSDOCK', 'STANDARD'] as const).map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`orderboard-chip${filterCross === c ? ' active' : ''}`}
                  onClick={() => setFilterCross(c)}
                >
                  {c === 'ALL' ? 'All loads' : c === 'CROSSDOCK' ? '* XDOCK only' : 'Standard only'}
                </button>
              ))}
            </div>
            <div className="orderboard-chip-row">
              {(['ALL', 'ROUTED', 'UNROUTED'] as const).map((r) => (
                <button
                  key={r}
                  type="button"
                  className={`orderboard-chip${filterRouted === r ? ' active' : ''}`}
                  onClick={() => setFilterRouted(r)}
                >
                  {r === 'ALL' ? 'All status' : r === 'ROUTED' ? 'Routed' : 'Unrouted'}
                </button>
              ))}
            </div>
            {data.summary.districts.length > 0 && (
              <select
                className="orderboard-select"
                value={filterDistrict ?? ''}
                onChange={(e) => setFilterDistrict(e.target.value || undefined)}
              >
                <option value="">All districts ({data.summary.districts.length})</option>
                {data.summary.districts.map((d) => (
                  <option key={d.key} value={d.key}>{d.key} ({d.count})</option>
                ))}
              </select>
            )}
            {data.summary.states.length > 0 && (
              <select
                className="orderboard-select"
                value={filterState ?? ''}
                onChange={(e) => setFilterState(e.target.value || undefined)}
              >
                <option value="">All states ({data.summary.states.length})</option>
                {data.summary.states.map((s) => (
                  <option key={s.key} value={s.key}>{s.key} ({s.count})</option>
                ))}
              </select>
            )}
          </div>

          <div className="orderboard-totals">
            <div><strong>{filtered.length.toLocaleString()}</strong> lines</div>
            <div><strong>{totals.weight.toLocaleString(undefined, { maximumFractionDigits: 0 })}</strong> lb</div>
            <div><strong>{totals.cube.toLocaleString(undefined, { maximumFractionDigits: 0 })}</strong> ft³</div>
            <div><strong>{totals.cases.toLocaleString()}</strong> cases</div>
            {totals.xd > 0 && <div className="orderboard-totals-xd"><strong>{totals.xd}</strong> XDOCK</div>}
          </div>
          {(data.summary.held_count ?? 0) > 0 && (
            <div className="orderboard-held-note" role="status">
              {data.summary.held_count} lines held out of this run
              {heldReasonCounts.length > 0 && (
                <span>
                  {' '}· {heldReasonCounts.map(([label, count]) => `${label}: ${count}`).join(' · ')}
                </span>
              )}
            </div>
          )}

          <div className="orderboard-tablewrap">
            <table className="orderboard-table">
              <thead>
                <tr>
                  <th>Dest</th>
                  <th>Commodity</th>
                  <th>Group</th>
                  <th className="right">Weight</th>
                  <th className="right">Cube</th>
                  <th className="right">Cases</th>
                  <th className="right">Pal</th>
                  <th>State</th>
                  <th>R</th>
                </tr>
              </thead>
              <tbody>
                {filtered.slice(0, 500).map((o) => (
                  <tr key={o.order_id} className={o.is_crossdock ? 'orderboard-row-xdock' : undefined}>
                    <td>
                      <button
                        type="button"
                        className="orderboard-dest-link"
                        onClick={() => onPickDestination?.(o.location_code, o.temperature_group)}
                        title={onPickDestination ? `Focus ${o.location_code} on the route table` : o.location_code}
                      >
                        {o.is_crossdock ? <span className="orderboard-xdock-mark">*</span> : null}
                        {o.location_code}
                      </button>
                    </td>
                    <td>{o.commodity_raw || o.commodity_group}</td>
                    <td>{o.order_group || '—'}</td>
                    <td className="right">{o.weight_lbs.toLocaleString(undefined, { maximumFractionDigits: 0 })}</td>
                    <td className="right">{o.cube.toLocaleString(undefined, { maximumFractionDigits: 0 })}</td>
                    <td className="right">{o.cases.toLocaleString()}</td>
                    <td className="right">{o.pallets != null ? o.pallets.toFixed(1) : '—'}</td>
                    <td>{o.state || '—'}</td>
                    <td title={o.routed ? 'Already on a route in the source ROB' : 'Not on a source-ROB route'}>
                      {o.routed ? '✓' : ''}
                    </td>
                  </tr>
                ))}
                {filtered.length > 500 && (
                  <tr>
                    <td colSpan={9} className="orderboard-more">
                      …showing first 500 of {filtered.length.toLocaleString()} lines. Narrow filters to see more.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </aside>
  );
}

// Mirror of RouteSummaryTable's helper so we don't import it (avoids a
// circular import path between drawer + table).
function tempBlock(temp: string): string {
  if (temp === 'AMBIENT') return 'GROCERY';
  if (temp === 'COOLER_34_38F') return 'FRESH';
  if (temp === 'FREEZER_0F') return 'FROZEN';
  if (temp === 'COMBO_COOLER_AMBIENT') return 'FRESH+GRO';
  if (temp === 'COMBO_FREEZER_AMBIENT') return 'FROZEN+GRO';
  return temp;
}
