/**
 * The stores typed for a run's layover list (Denver), read the way the
 * server reads them: any mix of commas, semicolons, spaces and line breaks, and
 * 0060 is 60. The word "none" on its own means no stores, as it does on the server.
 */
export interface TypedStores {
  codes: string[];
  /** Words that are not store numbers; the server refuses a list that has one. */
  invalid: string[];
}

/** What a run sends to say it has no layover stores. An empty form field can be dropped on the way, and the run would take the standing list. */
export const NO_LAYOVER_STORES = 'none';

export function readStoreNumbers(text: string): TypedStores {
  const codes: string[] = [];
  const invalid: string[] = [];
  if (text.trim().toLowerCase() === NO_LAYOVER_STORES) return { codes, invalid };
  for (const token of text.split(/[\s,;]+/)) {
    if (!token) continue;
    if (!/^\d+$/.test(token)) {
      if (!invalid.includes(token)) invalid.push(token);
      continue;
    }
    const code = String(Number.parseInt(token, 10));
    if (!codes.includes(code)) codes.push(code);
  }
  return { codes, invalid };
}

/** True when the typed stores are the standing list, in any order. */
export function sameStores(typed: readonly string[], standing: readonly string[]): boolean {
  return typed.length === standing.length && standing.every((code) => typed.includes(code));
}

/**
 * What a run sends as its own layover list: undefined to take the DC's standing list (nothing was
 * typed, or what was typed is that list), "none" for no layover stores, or the typed list.
 * Throws for a word that is not a store number, so the router hears it before a round trip.
 */
export function layoverStoresToSend(text: string | null, standing: readonly string[]): string | undefined {
  if (text === null || standing.length === 0) return undefined;
  const typed = readStoreNumbers(text);
  if (typed.invalid.length > 0) {
    throw new Error(
      `Layover stores are store numbers separated by commas, for example 60, 62, 581; "${typed.invalid[0]}" is not a store number.`,
    );
  }
  if (sameStores(typed.codes, standing)) return undefined;
  return typed.codes.length === 0 ? NO_LAYOVER_STORES : typed.codes.join(', ');
}
