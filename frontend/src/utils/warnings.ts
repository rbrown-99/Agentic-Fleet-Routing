/** The plan's warnings in two piles: lines that ask for a look, and notes on what the pilot applied. */
export interface SplitWarnings {
  attention: string[];
  applied: string[];
}

// What the pilot says it did from the files, defaults and Acme's answers. They are not problems: five of the
// seven lines on the October 27 plan were these and pushed the totals below the fold. Anything that matches none of
// them stays in the open pile, so a new kind of warning is never hidden.
const APPLIED_NOTES: readonly RegExp[] = [
  /^Customer Store Groups reference applied/i,
  /^Customer-confirmed /i,
  /^Relay-only stores /i,
  /\(Acme \d{4}-\d{2}-\d{2}/,
  /^Best-case staffing uses /i,
  /^Applied per-store trailer-length restrictions/i,
  /^Loaded driver schedule for /i,
  /^Merged \d+ Routable Order Board files/i,
  /^Baseline overrides applied/i,
  // "Using the Denver reference workbook ..." says which file was read; the default driver schedule is the one
  // that leaves staffing unlimited, which a router should see.
  /^Using (?!built-in default driver schedule)/i,
  / session: \d+ board file\(s\)/i,
  /uses open co-mingling; the SLC combo-eligible list does not apply/i,
  // Denver's stores that always lay over: the list a run was planned with. A list typed with a
  // store the DC does not serve is a different note and stays in the open pile.
  /^Stores that always lay over/i,
  // The groups a router named for commodity codes the pilot did not know; the plan is made as they chose.
  /^Commodity code\(s\) named by the router/i,
];

export function splitWarnings(warnings: readonly string[] | undefined): SplitWarnings {
  const split: SplitWarnings = { attention: [], applied: [] };
  for (const warning of warnings ?? []) {
    (APPLIED_NOTES.some((note) => note.test(warning)) ? split.applied : split.attention).push(warning);
  }
  return split;
}
