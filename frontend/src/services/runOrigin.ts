/**
 * Marks this browser's runs as ours, so the Activity tab counts the pilot teams' routing and not our own checks.
 *
 * The pilot has one shared password and no per-user identity, so the site cannot tell a router from an engineer
 * running a release check. Opening the site with ?origin=engineering turns the mark on for this browser (it is kept in
 * local storage) and ?origin=team turns it off. While it is on, every request carries X-Run-Origin: engineering, which
 * the backend stamps on the sessions it starts (backend/src/run_origin.py). It is a courtesy, not a control.
 */
export const RUN_ORIGIN_HEADER = 'X-Run-Origin';
export const RUN_ORIGIN_KEY = 'fleetrouting.runOrigin';
/** Fired when the mark changes in this window, so the header can show it. */
export const RUN_ORIGIN_EVENT = 'run-origin-changed';
export type RunOrigin = 'engineering';

export function getRunOrigin(): RunOrigin | null {
  try {
    return window.localStorage.getItem(RUN_ORIGIN_KEY) === 'engineering' ? 'engineering' : null;
  } catch {
    return null; // storage is blocked: nothing is marked
  }
}

export function setRunOrigin(origin: RunOrigin | null): void {
  try {
    if (origin) window.localStorage.setItem(RUN_ORIGIN_KEY, origin);
    else window.localStorage.removeItem(RUN_ORIGIN_KEY);
  } catch {
    // storage is blocked: the mark cannot be kept
  }
  window.dispatchEvent(new Event(RUN_ORIGIN_EVENT));
}

/** Reads ?origin= from the address once at start-up, applies it and takes it out of the address. */
export function initRunOrigin(location: Location = window.location, history: History = window.history): void {
  const params = new URLSearchParams(location.search);
  const asked = params.get('origin');
  if (asked === null) return;
  if (asked === 'engineering') setRunOrigin('engineering');
  else if (asked === 'team') setRunOrigin(null);
  params.delete('origin');
  const search = params.toString();
  history.replaceState(null, '', `${location.pathname}${search ? `?${search}` : ''}${location.hash}`);
}
