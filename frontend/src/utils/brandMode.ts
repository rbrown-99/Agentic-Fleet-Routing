/**
 * Brand presentation helpers for Agentic Fleet Routing (Acme Markets & Logistics).
 */

export type BrandFlavor = 'acme';

type LocationLike = Pick<Location, 'pathname' | 'search'>;

export function getBrandFlavor(_loc?: LocationLike): BrandFlavor {
  return 'acme';
}

export function isAcmeMode(_loc?: LocationLike): boolean {
  return true;
}

export function syncDocumentBrand(doc: Document = document, _loc?: LocationLike): void {
  doc.title = 'Agentic Fleet Routing — Acme Markets & Logistics';
  doc.documentElement.dataset.brand = 'acme';
}

export function scrubBrandText(text: string, _acme: boolean = true): string {
  return text ?? '';
}

export function scrubLocationName(
  locationCode?: string | null,
  locationName?: string | null,
  isDepot: boolean = false,
  _acme: boolean = true,
): string {
  const raw = (locationName ?? '').trim();
  const code = (locationCode ?? '').trim();
  if (isDepot || /-DC$/i.test(code)) {
    if (!raw) return code ? `Acme ${code}` : 'Acme Distribution Center';
    const cleaned = raw.replace(/_/g, ' ');
    return /^acme\b/i.test(cleaned) ? cleaned : `Acme ${cleaned}`;
  }
  const lower = `${code} ${raw}`.toLowerCase();
  if (lower.includes('express') || /^90\d\d$/.test(code) || /^228\d\d$/.test(code)) {
    return 'Acme Express';
  }
  if (!raw || /^\d+[a-z]?$/i.test(raw) || /^store\s+\d+/i.test(raw)) {
    return 'Acme Market';
  }
  return /^acme\b/i.test(raw) ? raw : `Acme Market · ${raw}`;
}

export function sanitizeForBrand<T>(payload: T, _acme: boolean = true): T {
  return payload;
}

export function scrubContainerDom(_root: HTMLElement | null, _acme: boolean = true): void {
  // All repository text is natively Acme-branded.
}
