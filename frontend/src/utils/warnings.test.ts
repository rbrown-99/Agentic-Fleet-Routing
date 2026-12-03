import { describe, expect, it } from 'vitest';
import { splitWarnings } from './warnings';

// Lines the backend writes on a real plan (October 27 SLC board, a Denver run and the parse notes).
const OCT27 = [
  'Unrecognized commodity code(s) defaulted to refrigerated 34-38F: ADS (1 line, 11 lb / 1 cube); TRKY (1 line). Confirm the required temperature.',
  'Customer Store Groups reference applied; eligibility is not staffed relay coverage. Direct doubles require area-qualified availability. Source SHA-256: b29d3770',
  "Customer-confirmed Store Groups relay addition for 22901: 2026-09-22: Pilot team applied the September 21 Acme clarification ('any load going to Boise') to 22901.",
  'Customer-confirmed Store Groups relay addition for 22909: 2026-09-23: Customer addition to the Boise relay eligible list.',
  'Customer-confirmed Store Groups relay addition for 22940: 2026-09-24: Customer answer to SLC-R20.',
  'Relay-only stores 22901, 22909, 22940 ride relay loads only; a load carrying one takes a relay turn first.',
];

describe('splitWarnings', () => {
  it('keeps what asks for a look in the open pile and files what the pilot applied away', () => {
    const { attention, applied } = splitWarnings(OCT27);
    expect(attention).toEqual([OCT27[0]]);
    expect(applied).toEqual(OCT27.slice(1));
  });

  it('files the parse notes about what was read and applied', () => {
    const notes = [
      'Best-case staffing uses Acme\' driver resources for Tuesday (all drivers available, received 2026-09-30): relay turns Montana 4.',
      'Applied per-store trailer-length restrictions to 12 store(s).',
      'Loaded driver schedule for 7 day(s); retained 40 combo-eligible store(s).',
      'Merged 2 Routable Order Board files into one session.',
      'Baseline overrides applied: cost per mile.',
      'Using built-in default reference workbook (SLC reference).',
      'Using built-in default store trailer restrictions (SLC restrictions).',
      'Denver DC 05 Fresh session: 2 board file(s) (Mix, Milk), dispatch 2026-09-22 (TUE), delivery 2026-09-23. Departures 16:30-23:30.',
      'Denver DC 05 uses open co-mingling; the SLC combo-eligible list does not apply.',
    ];
    expect(splitWarnings(notes)).toEqual({ attention: [], applied: notes });
  });

  it('never hides a warning it does not recognise, or the default driver schedule that leaves staffing unlimited', () => {
    const open = [
      'Using built-in default driver schedule (SLC best case); all known stores are combo-eligible and relay turns are simulated and non-binding.',
      '3 order line(s) across 2 destination(s) skipped: destination not in the Denver store list: 5001, 5002',
      'Ignored workbook(s) that are not Denver boards or reference data: notes.xlsx.',
      'Mixed delivery dates on the board: 2026-10-27 and 2026-10-28.',
      'Layover stores not in the Denver store list, so no route can serve them: 999. Check the numbers typed in Plan setup.',
    ];
    expect(splitWarnings(open)).toEqual({ attention: open, applied: [] });
  });

  it('files the list of stores that always lay over, whoever supplied it', () => {
    const notes = [
      'Stores that always lay over: 60, 62, 64. A route that serves any of them lays over after its last delivery.',
      'Stores that always lay over (typed in Plan setup for this run): 60. A route that serves any of them lays over after its last delivery.',
      "Stores that always lay over: none for this run (cleared in Plan setup); Denver's standing list does not apply.",
    ];
    expect(splitWarnings(notes)).toEqual({ attention: [], applied: notes });
  });

  it('handles no warnings', () => {
    expect(splitWarnings(undefined)).toEqual({ attention: [], applied: [] });
    expect(splitWarnings([])).toEqual({ attention: [], applied: [] });
  });

  it('files the groups a router named, and keeps an unnamed code in the open pile', () => {
    const named = 'Commodity code(s) named by the router: ZZZ as Fresh (cooler 34-38F).';
    const waiting = 'Unrecognized commodity code(s): ZZZ (2 lines, 4,000 lb / 210 cube). The run will not start until a router names the group of each (Fresh, Frozen or Grocery), as Acme SLC answered in fleet operating policy.';
    expect(splitWarnings([named, waiting])).toEqual({ attention: [waiting], applied: [named] });
  });
});
