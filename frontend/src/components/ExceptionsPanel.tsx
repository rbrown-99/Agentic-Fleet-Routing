import type { ExceptionItem } from '../types';
import { useMemo, useState } from 'react';
import { canAcceptFinding, exceptionLabel } from '../utils/exceptionPresentation';

const SEVERITY_ORDER = { VIOLATION: 0, WARNING: 1, INFO: 2 } as const;

interface Props {
  items: ExceptionItem[];
  collapsible?: boolean;
  onAccept?: (item: ExceptionItem, reason: string) => void;
  onClearAccept?: (item: ExceptionItem) => void;
}

export default function ExceptionsPanel({
  items,
  collapsible = true,
  onAccept,
  onClearAccept,
}: Props) {
  const [activeFilter, setActiveFilter] = useState<'ALL' | 'VIOLATION' | 'WARNING' | 'INFO'>('ALL');
  const [accepting, setAccepting] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  // Auto-collapse when there are a lot of findings so the page doesn't
  // explode. Tweak this threshold to match the longest "always visible"
  // count you're comfortable with.
  const [collapsed, setCollapsed] = useState(collapsible && items.length > 25);

  const counts = useMemo(() => {
    const c = { VIOLATION: 0, WARNING: 0, INFO: 0 };
    for (const e of items) c[e.severity]++;
    return c;
  }, [items]);

  if (!items.length) {
    return (
      <div className="exceptions exceptions-card empty">
        <h4>Exceptions</h4>
        <div className="exceptions-empty-msg">
          <span className="exceptions-empty-check">✓</span>
          <span>No findings — every route is within capacity, on time, and inside HOS.</span>
        </div>
      </div>
    );
  }

  const filtered = activeFilter === 'ALL'
    ? items
    : items.filter((e) => e.severity === activeFilter);
  const sorted = [...filtered].sort(
    (a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity],
  );

  return (
    <div className="exceptions exceptions-card">
      <div className="exceptions-header">
        <h4>Exceptions ({items.length})</h4>
        {collapsible && <div className="exceptions-header-actions">
          <button
            type="button"
            className="exceptions-collapse-btn"
            onClick={() => setCollapsed((v) => !v)}
            aria-expanded={!collapsed}
          >
            {collapsed ? `▸ Show ${items.length}` : '▾ Hide'}
          </button>
        </div>}
      </div>
      {!collapsed && (
        <div className="exceptions-filter" role="tablist">
          <FilterChip
            label={`All ${items.length}`}
            active={activeFilter === 'ALL'}
            onClick={() => setActiveFilter('ALL')}
            kind="all"
          />
          <FilterChip
            label={`Violations ${counts.VIOLATION}`}
            active={activeFilter === 'VIOLATION'}
            onClick={() => setActiveFilter('VIOLATION')}
            kind="violation"
            disabled={counts.VIOLATION === 0}
          />
          <FilterChip
            label={`Warnings ${counts.WARNING}`}
            active={activeFilter === 'WARNING'}
            onClick={() => setActiveFilter('WARNING')}
            kind="warning"
            disabled={counts.WARNING === 0}
          />
          <FilterChip
            label={`Info ${counts.INFO}`}
            active={activeFilter === 'INFO'}
            onClick={() => setActiveFilter('INFO')}
            kind="info"
            disabled={counts.INFO === 0}
          />
        </div>
      )}
      {!collapsed && (
        <ul className="exceptions-scroll">
          {sorted.map((e, i) => {
            const key = `${e.route_id ?? ''}|${e.code}`;
            const canAccept = !!onAccept && canAcceptFinding(e);
            return (
              <li key={i} className={`sev-${e.severity.toLowerCase()}${e.acknowledged ? ' sev-accepted' : ''}`}>
                <div className="exception-row-top">
                  <span className={`sev-tag sev-tag-${e.severity.toLowerCase()}`}>{e.severity}</span>
                  <span className="exception-label">{exceptionLabel(e.code)}</span>
                  {e.route_id && <span className="exception-route">{e.route_id}</span>}
                  {e.location_code && <span className="exception-loc">{e.location_code}</span>}
                  {e.acknowledged && <span className="exception-accepted-pill">Accepted</span>}
                  {canAccept && !e.acknowledged && accepting !== key && (
                    <button
                      type="button"
                      className="exception-accept-btn"
                      onClick={() => { setAccepting(key); setReason(''); }}
                    >
                      Accept
                    </button>
                  )}
                  {e.acknowledged && onClearAccept && (
                    <button
                      type="button"
                      className="exception-accept-btn"
                      onClick={() => onClearAccept(e)}
                    >
                      Undo
                    </button>
                  )}
                </div>
                <div className="exception-msg">{e.message}</div>
                {e.acknowledged && e.acknowledged_reason && (
                  <div className="exception-accepted-note">
                    Accepted by router: {e.acknowledged_reason}
                    {e.acknowledged_at ? ` (${e.acknowledged_at})` : ''}
                  </div>
                )}
                {accepting === key && (
                  <div className="exception-accept-form">
                    <input
                      autoFocus
                      value={reason}
                      placeholder="Why is this route acceptable?"
                      onChange={(ev) => setReason(ev.target.value)}
                      onKeyDown={(ev) => {
                        if (ev.key === 'Enter' && reason.trim()) {
                          onAccept?.(e, reason.trim());
                          setAccepting(null);
                        }
                        if (ev.key === 'Escape') setAccepting(null);
                      }}
                    />
                    <button
                      type="button"
                      disabled={!reason.trim()}
                      onClick={() => { onAccept?.(e, reason.trim()); setAccepting(null); }}
                    >
                      Save
                    </button>
                    <button type="button" onClick={() => setAccepting(null)}>Cancel</button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {collapsed && (
        <div className="exceptions-collapsed-summary">
          <span className="sev-tag sev-tag-violation">{counts.VIOLATION} V</span>
          <span className="sev-tag sev-tag-warning">{counts.WARNING} W</span>
          <span className="sev-tag sev-tag-info">{counts.INFO} I</span>
          <span className="exceptions-collapsed-hint">Click ▸ Show to expand</span>
        </div>
      )}
    </div>
  );
}

interface FilterChipProps {
  label: string;
  active: boolean;
  onClick: () => void;
  kind: 'all' | 'violation' | 'warning' | 'info';
  disabled?: boolean;
}

function FilterChip({ label, active, onClick, kind, disabled }: FilterChipProps) {
  return (
    <button
      type="button"
      className={`filter-chip filter-chip-${kind} ${active ? 'active' : ''}`}
      onClick={onClick}
      disabled={disabled}
    >
      {label}
    </button>
  );
}
