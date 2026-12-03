const STORAGE_KEY = 'acme.lastDc';

/** The distribution center the router last picked on this browser, or null. */
export function readLastDc(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY) || null;
  } catch {
    return null; // Storage can be blocked; the server's default still works.
  }
}

export function rememberLastDc(profileId: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, profileId);
  } catch {
    // Not remembered, still applied for this visit.
  }
}
