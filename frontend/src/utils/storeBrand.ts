export type StoreBrand = 'acme_market' | 'acme_fresh';

interface BrandInput {
  location_code?: string | null;
  location_name?: string | null;
}

export function getStoreBrand(input: BrandInput, _acmeMode?: boolean): StoreBrand | null {
  const blob = `${input.location_code ?? ''} ${input.location_name ?? ''}`.toLowerCase();
  if (!blob.trim()) return 'acme_market';
  if (blob.includes('acme fresh') || /(^|[^a-z])frh[-_]/.test(blob)) {
    return 'acme_fresh';
  }
  return 'acme_market';
}

export const BRAND_LOGO_URL: Record<StoreBrand, string> = {
  acme_market: '/acme-mark.svg',
  acme_fresh: '/acme-fresh-mark.svg',
};

export const BRAND_LABEL: Record<StoreBrand, string> = {
  acme_market: 'Acme Market',
  acme_fresh: 'Acme Fresh',
};
