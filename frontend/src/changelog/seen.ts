export const SEEN_VERSION_KEY = 'acme.lastSeenVersion';

export function readSeenVersion(): string | null {
  try {
    return window.localStorage.getItem(SEEN_VERSION_KEY);
  } catch {
    return null;
  }
}

export function markVersionSeen(version: string): void {
  try {
    window.localStorage.setItem(SEEN_VERSION_KEY, version);
  } catch {
    // Storage can be unavailable (private mode); the "new" dot just stays.
  }
}
