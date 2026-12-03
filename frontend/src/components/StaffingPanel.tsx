import { useEffect, useState } from 'react';
import { getStaffing, putStaffing } from '../services/apiClient';
import type { DailyProfile, StaffingResponse } from '../services/apiClient';
import type { OptimizeResponse } from '../types';
import { scrubBrandText } from '../utils/brandMode';

/**
 * StaffingPanel — read + tweak the daily Driver Schedule the solver uses
 * (Aaron's 2026-06-05 ask: "upload OR a UI component to tell the agent
 * our staffing"). The dispatcher can adjust per-temp doubles / singles
 * caps for any day; clicking "Apply" re-runs validation in place so
 * DAILY_CAPACITY_EXCEEDED warnings refresh without a full re-solve.
 *
 * Reads + writes go through /api/staffing/{sid}. Edits are session-scoped
 * and disappear when the session is rebuilt by a fresh optimize.
 */
interface Props {
  sessionId?: string;
  onResult?: (r: OptimizeResponse) => void;
  /** Incremented whenever another surface mutates the current plan. */
  resultRevision?: number;
}

const DAY_ORDER = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
const DAY_LABEL: Record<string, string> = {
  SUN: 'Sun', MON: 'Mon', TUE: 'Tue', WED: 'Wed',
  THU: 'Thu', FRI: 'Fri', SAT: 'Sat',
};

const NUM_FIELDS: { key: keyof DailyProfile; label: string; shape: string }[] = [
  { key: 'max_doubles_fresh',   label: 'Fresh Dbl',   shape: 'double' },
  { key: 'max_singles_fresh',   label: 'Fresh Sgl',   shape: 'single' },
  { key: 'max_doubles_frozen',  label: 'Frozen Dbl',  shape: 'double' },
  { key: 'max_singles_frozen',  label: 'Frozen Sgl',  shape: 'single' },
  { key: 'max_doubles_grocery', label: 'Grocery Dbl', shape: 'double' },
  { key: 'max_singles_grocery', label: 'Grocery Sgl', shape: 'single' },
];

export default function StaffingPanel({ sessionId, onResult, resultRevision = 0 }: Props) {
  const [data, setData] = useState<StaffingResponse | null>(null);
  const [edits, setEdits] = useState<Record<string, Partial<DailyProfile>>>({});
  const [planDay, setPlanDay] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [relayEdits, setRelayEdits] = useState<Record<string, number>>({});
  const [yardEquipmentEdits, setYardEquipmentEdits] = useState<Record<string, number>>({});
  const [directEdits, setDirectEdits] = useState<Record<string, number>>({});
  const [directOcEdits, setDirectOcEdits] = useState<Record<string, number>>({});
  const [directEnabled, setDirectEnabled] = useState<boolean | null>(null);
  // The areas ticked in "Areas that may share a set"; null until the router touches it, so an apply that never
  // touched it leaves the session's pool as it is.
  const [sharedEdits, setSharedEdits] = useState<string[] | null>(null);

  useEffect(() => {
    if (!sessionId) return;
    let cancelled = false;
    setBusy(true);
    setErr(null);
    getStaffing(sessionId)
      .then((d) => {
        if (cancelled) return;
        setData(d);
        setDirectEdits({});
        setDirectOcEdits({});
        setDirectEnabled(null);
        setSharedEdits(null);
        if (d.profiles.length > 0 && !planDay) {
          setPlanDay(d.plan_day_of_week || d.profiles[0].day_of_week);
        }
      })
      .catch((e) => !cancelled && setErr(String(e.message || e)))
      .finally(() => !cancelled && setBusy(false));
    return () => {
      cancelled = true;
    };
  }, [sessionId, resultRevision]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!sessionId) return null;
  if (busy && !data) return <div className="staffing-panel"><h3>Daily staffing</h3><p>Loading…</p></div>;
  if (!data) {
    return (
      <div className="staffing-panel">
        <h3>Daily staffing</h3>
        {err && <div className="err">{err}</div>}
      </div>
    );
  }

  // ── Relay turns available ───────────────────────────────────────────────
  // Renders regardless of whether a Driver Schedule was uploaded — relay
  // availability is a per-session input, not part of the weekly schedule.
  const relayLanes = data.relay_lanes ?? [];
  const relayDrivers = data.relay_drivers ?? {};
  const relayCoverage = data.relay_coverage;
  const relayValue = (lane: string): number => relayEdits[lane] ?? relayDrivers[lane] ?? 0;
  const relayDirty = Object.keys(relayEdits).some(
    (k) => (relayEdits[k] ?? 0) !== (relayDrivers[k] ?? 0),
  );

  async function applyRelays() {
    if (!sessionId) return;
    setBusy(true);
    setErr(null);
    try {
      const merged: Record<string, number> = { ...relayDrivers, ...relayEdits };
      const out = await putStaffing(sessionId, [], { revalidate: true, relayDrivers: merged });
      setData((d) =>
        d ? {
          ...d,
          relay_drivers: out.relay_drivers ?? merged,
          relay_capacity_assumed: out.relay_capacity_assumed ?? false,
          relay_turns_source: out.relay_turns_source ?? 'manual',
          relay_coverage: out.relay_coverage ?? d.relay_coverage,
        } : d,
      );
      setRelayEdits({});
      if (out.result && onResult) {
        onResult({ session_id: sessionId, result: out.result } as OptimizeResponse);
      }
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  const bestCase = data.staffing_defaults ?? null;
  const bestCaseNote = bestCase ? (
    <p className="relay-staffing-blurb best-case-note">
      {bestCase.applied
        ? scrubBrandText(`Starting counts: Acme best-case driver resources for ${bestCase.label} (${bestCase.sheet ? `${bestCase.sheet} tab, ` : ''}all drivers available, received ${bestCase.received_on}). Enter the day's actual counts when they differ.`)
        : `Best-case staffing is on, but ${bestCase.reason ?? 'no best-case counts apply to this run.'}`}
    </p>
  ) : null;

  const relaySection = relayLanes.length > 0 ? (
    <div className="relay-staffing">
      <div className="relay-staffing-head">
        <h4>Relay coverage</h4>
        {relayCoverage && relayCoverage.recommended > 0 && (
          <span className={`relay-cov-badge ${data.relay_capacity_assumed ? 'assumed' : relayCoverage.uncovered > 0 ? 'warn' : 'ok'}`}>
            {relayCoverage.applied}/{relayCoverage.recommended}{' '}
            {data.relay_capacity_assumed ? 'provisionally modeled' : 'turns staffed'}
          </span>
        )}
      </div>
      {bestCaseNote}
      <p className="relay-staffing-blurb">
        {data.relay_capacity_assumed
          ? 'Relay availability has not been entered. The counts below are provisional turns required by this plan, not confirmed staffing or authorization to dispatch. Best-case staffing fills these in once the run has a delivery day and commodity. Enter actual limits; uncovered eligible loads require a legal direct plan from SLC, with equipment and HOS checks.'
          : `${data.relay_turns_source === 'best_case' ? 'Best-case relay-turn limits are active.' : 'Actual relay-turn limits are active.'} ${relayCoverage?.execution_ready ?? 0} route${(relayCoverage?.execution_ready ?? 0) === 1 ? ' has' : 's have'} validated per-driver legs; ${relayCoverage?.artifact_blocked ?? 0} staffed route${(relayCoverage?.artifact_blocked ?? 0) === 1 ? ' still fails' : 's still fail'} execution checks; ${relayCoverage?.uncovered ?? 0} route${(relayCoverage?.uncovered ?? 0) === 1 ? ' remains' : 's remain'} unstaffed.`}
      </p>
      {data.relay_policy_notice && <div className="note" role="alert">{data.relay_policy_notice}</div>}
      <div className="relay-driver-rows">
        {relayLanes.map((lane) => {
          const cov = relayCoverage?.by_lane?.[lane.lane];
          return (
            <div key={lane.lane} className="relay-driver-row">
              <div className="relay-driver-lane">
                <strong>{lane.lane}</strong>
                <span className="relay-driver-yard">
                  delivery base: {lane.yard}
                  {lane.exchange && <> · exchange: {lane.exchange}</>}
                  {lane.break_sets_for_delivery === false && <> · one driver delivers the intact load</>}
                </span>
              </div>
              <input
                type="number"
                min={0}
                value={relayValue(lane.lane)}
                onChange={(e) =>
                  setRelayEdits((p) => ({ ...p, [lane.lane]: Math.max(0, Number(e.target.value) || 0) }))
                }
                disabled={busy}
                aria-label={`${lane.lane} relay turns`}
              />
              <span className="relay-driver-cov">
                {cov
                  ? `${cov.applied} of ${cov.recommended} ${data.relay_capacity_assumed ? 'provisionally modeled' : 'covered'}`
                  : 'no HOS routes'}
              </span>
            </div>
          );
        })}
      </div>
      <div className="relay-staffing-actions">
        <button
          type="button"
          onClick={applyRelays}
          disabled={busy || (!relayDirty && !data.relay_capacity_assumed)}
        >
          {busy ? 'Applying…' : 'Apply actual relay capacity'}
        </button>
      </div>
    </div>
  ) : null;

  const directAreas = data.direct_doubles_areas ?? [];
  const directCounts = data.direct_doubles_drivers ?? {};
  const directOcCounts = data.direct_doubles_oc_drivers ?? {};
  const directIsEnabled = directEnabled ?? data.direct_doubles_enabled ?? false;
  const sharedServer = data.direct_doubles_shared_areas ?? [];
  const sharedNow = sharedEdits ?? sharedServer;
  const sharedChanged = sharedEdits !== null
    && (sharedEdits.length !== sharedServer.length || sharedEdits.some((area) => !sharedServer.includes(area)));
  const ocChanged = Object.keys(directOcEdits).length > 0;
  // A pool is two or more areas; one ticked area is a step on the way to two, not a setting the server takes.
  const sharedIncomplete = sharedNow.length === 1;
  async function applyDirectDoubles() {
    if (!sessionId) return;
    setBusy(true);
    setErr(null);
    try {
      const out = await putStaffing(sessionId, [], {
        revalidate: true,
        directDoublesEnabled: directIsEnabled,
        directDoublesDrivers: Object.fromEntries(directAreas.map(({ area }) => [
          area, directEdits[area] ?? (data?.direct_doubles_capacity_assumed ? 0 : directCounts[area] ?? 0),
        ])),
        ...(ocChanged
          ? {
              directDoublesOcDrivers: Object.fromEntries(directAreas.map(({ area }) => [
                area, directOcEdits[area] ?? directOcCounts[area] ?? 0,
              ])),
            }
          : {}),
        ...(sharedChanged ? { directDoublesSharedAreas: sharedNow } : {}),
      });
      setData(await getStaffing(sessionId));
      setDirectEdits({});
      setDirectOcEdits({});
      setDirectEnabled(null);
      setSharedEdits(null);
      if (out.result && onResult) onResult({ session_id: sessionId, result: out.result });
    } catch (error: unknown) {
      setErr(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }
  const directSection = (
    <div className="relay-staffing">
      <h4>DSD direct doubles</h4>
      <p>
        One driver takes an intact set directly from SLC, subject to store access and HOS.
        Counts are per delivery area, not extra relay turns. A route uses one area only,
        even when groups overlap. Aggregate schedule doubles cannot be copied into each area.
      </p>
      {data.store_groups_source && <p>Groups: {data.store_groups_source}</p>}
      {data.direct_doubles_source === 'area_schedule' && (
        <p>Counts below come only from DSD schedule rows explicitly naming this delivery area.</p>
      )}
      {data.direct_doubles_source === 'best_case' && bestCase?.applied && (
        <p>
          {scrubBrandText(`Counts below start from Acme's best-case driver resources for ${bestCase.label}.`)}
          {Object.keys(bestCase.unmapped_drivers ?? {}).length > 0 && (
            <> {Object.entries(bestCase.unmapped_drivers ?? {}).map(([name, count]) => `${name} ${count}`).join(', ')} driver(s) have no doubles area and are not modeled{'Local' in (bestCase.unmapped_drivers ?? {}) ? ': Local drivers deliver the local stores close to the DC, and those stores plan without a driver limit.' : '.'}</>
          )}
          {(bestCase.adjustments ?? []).map((text) => (
            <span key={text}> {text}</span>
          ))}
        </p>
      )}
      {data.direct_doubles_capacity_assumed ? (
        <div className="note" role="alert">
          Best-case availability is simulated and nonbinding, not dispatch staffing.
          Enter actual counts below; unentered areas become zero when applied.
        </div>
      ) : data.direct_doubles_source === 'best_case' || data.direct_doubles_source === 'manual' ? null : (
        <p>No manual counts or explicit area schedule means no direct-doubles assignments.</p>
      )}
      {directAreas.length === 0 ? (
        <p>Upload the customer Store Groups workbook to configure area-qualified drivers.</p>
      ) : (
        <>
          <label>
            <input type="checkbox" checked={directIsEnabled} disabled={busy}
              onChange={(event) => setDirectEnabled(event.target.checked)} />
            Enable direct doubles with area-qualified drivers
          </label>
          <div className="relay-driver-rows">
            {directAreas.map(({ area, assigned, store_count }) => (
              <div className="relay-driver-row" key={area}>
                <label htmlFor={`direct-doubles-${area}`}>{area} ({store_count} stores)</label>
                <input id={`direct-doubles-${area}`} type="number" min={0} step={1}
                  aria-label={`${area} direct doubles drivers`}
                  value={directEdits[area] ?? (data.direct_doubles_capacity_assumed ? '' : directCounts[area] ?? 0)}
                  placeholder="Actual count" disabled={busy}
                  onChange={(event) => setDirectEdits((previous) => ({
                    ...previous, [area]: Math.max(0, Math.floor(Number(event.target.value) || 0)),
                  }))} />
                {area === 'Montana' && (
                  <label className="oc-doubles-inline" htmlFor={`direct-oc-doubles-${area}`}
                    title="Outside Carrier sleeper-cab doubles (capped at 48/28 into Montana; day-cab drivers can take 40/40)">
                    <span>OC 48/28:</span>
                    <input id={`direct-oc-doubles-${area}`} type="number" min={0} step={1}
                      aria-label={`${area} OC direct doubles drivers`}
                      value={directOcEdits[area] ?? directOcCounts[area] ?? 0}
                      disabled={busy}
                      onChange={(event) => setDirectOcEdits((previous) => ({
                        ...previous, [area]: Math.max(0, Math.floor(Number(event.target.value) || 0)),
                      }))} />
                  </label>
                )}
                <span>{assigned} assigned</span>
              </div>
            ))}
          </div>
          <fieldset className="shared-areas" disabled={busy}>
            <legend>Areas that may share a set</legend>
            <p>
              {scrubBrandText('Off by default. Acme has not said which areas may share. Try a pair to see its effect.')}
            </p>
            <div className="shared-areas-list">
              {directAreas.map(({ area }) => (
                <label key={area}>
                  <input type="checkbox" checked={sharedNow.includes(area)}
                    onChange={(event) => setSharedEdits(directAreas
                      .map((item) => item.area)
                      .filter((name) => (name === area ? event.target.checked : sharedNow.includes(name))))} />
                  {area}
                </label>
              ))}
            </div>
            {sharedIncomplete && (
              <p className="shared-areas-hint" role="status">
                Choose at least two areas, or none to turn sharing off.
              </p>
            )}
          </fieldset>
          <p>Applying availability re-optimizes the uploaded board, replacing route edits and clearing prior acknowledgements and paired-driver edits.</p>
          <div className="relay-staffing-actions">
            <button type="button" onClick={applyDirectDoubles} disabled={busy || sharedIncomplete}>
              {busy ? 'Applying...' : 'Apply direct-doubles availability'}
            </button>
          </div>
        </>
      )}
    </div>
  );

  const yardSetRows = [
    { yard: 'Butte', config: '40+40', label: 'Montana linehaul' },
    { yard: 'Sundries', config: '45+45', label: 'Boise Valley linehaul' },
  ];
  const yardEquipment = data.yard_equipment ?? {};
  const yardValue = (yard: string, config: string): number | '' => {
    const key = `${yard}|${config}`;
    if (key in yardEquipmentEdits) return yardEquipmentEdits[key];
    const current = yardEquipment[yard]?.[config];
    return current == null ? '' : current;
  };
  const yardDirty = Object.keys(yardEquipmentEdits).length > 0;

  async function applyYardEquipment() {
    if (!sessionId || !yardDirty) return;
    setBusy(true);
    setErr(null);
    try {
      const merged: Record<string, Record<string, number>> = JSON.parse(JSON.stringify(yardEquipment));
      for (const [key, value] of Object.entries(yardEquipmentEdits)) {
        const [yard, config] = key.split('|');
        merged[yard] = { ...(merged[yard] ?? {}), [config]: Math.max(0, value) };
      }
      const out = await putStaffing(sessionId, [], {
        revalidate: true,
        yardEquipment: merged,
      });
      setData((current) => current ? {
        ...current,
        yard_equipment: out.yard_equipment ?? merged,
        yard_equipment_explicit: out.yard_equipment_explicit ?? true,
      } : current);
      setYardEquipmentEdits({});
      if (out.result && onResult) {
        onResult({ session_id: sessionId, result: out.result } as OptimizeResponse);
      }
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  const yardEquipmentSection = (
    <div className="relay-staffing">
      <div className="relay-staffing-head">
        <h4>Yard set inventory</h4>
        <span className={`relay-cov-badge ${data.yard_equipment_explicit ? 'ok' : 'assumed'}`}>
          {data.yard_equipment_explicit ? 'hard limits active' : 'not supplied'}
        </span>
      </div>
      <p className="relay-staffing-blurb">
        Enter the sets physically available for this routing session. Once applied,
        these counts become release-blocking limits; blank values remain unconstrained.
      </p>
      <div className="relay-driver-rows">
        {yardSetRows.map((row) => (
          <div key={`${row.yard}-${row.config}`} className="relay-driver-row">
            <div className="relay-driver-lane">
              <strong>{row.yard}</strong>
              <span className="relay-driver-yard">{row.label} · {row.config}</span>
            </div>
            <input
              type="number"
              min={0}
              placeholder="Not supplied"
              value={yardValue(row.yard, row.config)}
              onChange={(event) => {
                const key = `${row.yard}|${row.config}`;
                setYardEquipmentEdits((current) => ({
                  ...current,
                  [key]: Math.max(0, Number(event.target.value) || 0),
                }));
              }}
              disabled={busy}
              aria-label={`${row.yard} ${row.config} sets available`}
            />
            <span className="relay-driver-cov">sets available</span>
          </div>
        ))}
      </div>
      <div className="relay-staffing-actions">
        <button type="button" onClick={applyYardEquipment} disabled={busy || !yardDirty}>
          {busy ? 'Applying…' : 'Apply yard inventory'}
        </button>
      </div>
    </div>
  );

  if (data.profiles.length === 0) {
    return (
      <div className="staffing-panel">
        <h3>Daily staffing</h3>
        <p className="staffing-empty">
          No driver schedule loaded. Daily fleet slots have no schedule-based caps.{' '}
          {data.relay_capacity_assumed
            ? 'Relay turns remain provisional until actual availability is entered; best-case OFF does not confirm relay staffing.'
            : 'Explicit relay-turn limits are active.'}{' '}
          Direct-doubles availability is controlled separately below.
        </p>
        {relaySection}
        {directSection}
        {yardEquipmentSection}
        {err && <div className="err">{err}</div>}
      </div>
    );
  }

  // Index profiles by day for quick lookup and apply local edits on top.
  const profByDay: Record<string, DailyProfile> = {};
  for (const p of data.profiles) profByDay[p.day_of_week] = p;
  function effective<K extends keyof DailyProfile>(day: string, key: K): DailyProfile[K] {
    const e = edits[day]?.[key];
    return (e ?? profByDay[day]?.[key]) as DailyProfile[K];
  }

  function setField(day: string, key: keyof DailyProfile, value: number) {
    setEdits((prev) => ({
      ...prev,
      [day]: { ...(prev[day] || { day_of_week: day }), day_of_week: day, [key]: value },
    }));
  }

  const dirty = Object.keys(edits).length > 0;

  async function apply() {
    if (!sessionId || !dirty) return;
    setBusy(true);
    setErr(null);
    try {
      const profiles = Object.entries(edits).map(([day, patch]) => ({
        ...patch,
        day_of_week: day,
      }));
      const out = await putStaffing(sessionId, profiles, {
        revalidate: true,
        planDayOfWeek: planDay,
      });
      // Merge fresh profiles back in
      setData((d) => (d ? {
        ...d,
        profiles: out.profiles,
        combo_eligible_count: out.combo_eligible_count,
        relay_drivers: out.relay_drivers ?? d.relay_drivers,
        relay_capacity_assumed: out.relay_capacity_assumed ?? d.relay_capacity_assumed,
        relay_coverage: out.relay_coverage ?? d.relay_coverage,
      } : d));
      setEdits({});
      if (out.result && onResult) {
        onResult({ session_id: sessionId, result: out.result } as OptimizeResponse);
      }
    } catch (e: any) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  function resetEdits() {
    setEdits({});
  }

  // Sort profiles into a stable Sun..Sat order, ignoring missing days.
  const orderedDays = DAY_ORDER.filter((d) => d in profByDay);

  return (
    <div className="staffing-panel">
      <div className="staffing-head">
        <h3>Daily staffing</h3>
        <span className="staffing-meta">
          {data.combo_eligible_count} combo-eligible store{data.combo_eligible_count === 1 ? '' : 's'}
          {' · '}
          {data.store_restrictions.length} length-restricted store{data.store_restrictions.length === 1 ? '' : 's'}
        </span>
      </div>
      <p className="staffing-blurb">
        Doubles / singles capacity per (day, temperature). The validator emits a
        DAILY_CAPACITY_EXCEEDED warning when the plan needs more of any
        bucket than the schedule has. Edits are session-scoped — re-upload
        the workbook to make them permanent.
      </p>
      <div className="staffing-table-wrap">
        <table className="staffing-table">
          <thead>
            <tr>
              <th className="staffing-day-col">Day</th>
              {NUM_FIELDS.map((f) => (
                <th key={String(f.key)} className={`staffing-cell-${f.shape}`}>{f.label}</th>
              ))}
              <th className="staffing-combo-col">Combo stores</th>
            </tr>
          </thead>
          <tbody>
            {orderedDays.map((day) => (
              <tr key={day} className={edits[day] ? 'staffing-row-dirty' : undefined}>
                <td className="staffing-day-col">
                  <label className="staffing-day-pick">
                    <input
                      type="radio"
                      name="staffing-plan-day"
                      checked={planDay === day}
                      onChange={() => setPlanDay(day)}
                    />
                    <span>{DAY_LABEL[day] || day}</span>
                  </label>
                </td>
                {NUM_FIELDS.map((f) => (
                  <td key={String(f.key)} className={`staffing-cell-${f.shape}`}>
                    <input
                      type="number"
                      min={0}
                      value={Number(effective(day, f.key) ?? 0)}
                      aria-label={`${DAY_LABEL[day] || day} ${f.label} capacity`}
                      onChange={(e) =>
                        setField(day, f.key, Math.max(0, Number(e.target.value) || 0))
                      }
                      disabled={busy}
                    />
                  </td>
                ))}
                <td className="staffing-combo-col">
                  <span title={profByDay[day].combo_eligible_stores.join(', ')}>
                    {profByDay[day].combo_eligible_stores.length}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="staffing-actions">
        <span className="staffing-plan-day">
          Plan applies to: <strong>{DAY_LABEL[planDay] || planDay || '—'}</strong>
          <span className="staffing-plan-day-hint">
            (controls which day's caps the validator compares against)
          </span>
        </span>
        <div className="staffing-buttons">
          <button type="button" onClick={resetEdits} disabled={!dirty || busy}>Reset</button>
          <button type="button" onClick={apply} disabled={!dirty || busy}>
            {busy ? 'Applying…' : `Apply${dirty ? ` (${Object.keys(edits).length})` : ''}`}
          </button>
        </div>
      </div>
      {relaySection}
      {directSection}
      {yardEquipmentSection}
      {err && <div className="err">{err}</div>}
    </div>
  );
}
