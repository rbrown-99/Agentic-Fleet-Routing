import { describe, expect, it } from 'vitest';
import { getBrandFlavor, isAcmeMode, scrubLocationName, syncDocumentBrand } from './brandMode';

describe('brandMode', () => {
  it('uses Acme branding by default', () => {
    expect(getBrandFlavor()).toBe('acme');
    expect(isAcmeMode()).toBe(true);
  });

  it('formats store and depot display names cleanly', () => {
    expect(scrubLocationName('52-DC', 'Salt Lake City Distribution Center', true)).toBe('Acme Salt Lake City Distribution Center');
    expect(scrubLocationName('22804', 'Express Downtown', false)).toBe('Acme Express');
    expect(scrubLocationName('105', '105', false)).toBe('Acme Market');
    expect(scrubLocationName('105', 'Acme Fresh Boise', false)).toBe('Acme Fresh Boise');
  });

  it('syncs document title and data-brand attribute', () => {
    syncDocumentBrand(document);
    expect(document.title).toContain('Agentic Fleet Routing');
    expect(document.documentElement.dataset.brand).toBe('acme');
  });
});
