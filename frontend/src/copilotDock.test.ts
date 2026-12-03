import { describe, expect, it } from 'vitest';

// Read the stylesheet from disk: Vitest replaces CSS imports, `?raw` included, with an empty string, and the front end's
// TypeScript config has no Node types (a variable specifier keeps `tsc` from resolving the module). Tests run from the
// frontend folder.
declare const process: { cwd(): string };
const nodeFs = 'node:fs';
const nodePath = 'node:path';
const { readFileSync } = (await import(/* @vite-ignore */ nodeFs)) as { readFileSync(path: string, encoding: string): string };
const { resolve } = (await import(/* @vite-ignore */ nodePath)) as { resolve(...parts: string[]): string };
const cssEntryPath = resolve(process.cwd(), 'src/app.css');
const css: string = readFileSync(cssEntryPath, 'utf8').replace(
  /^@import\s+['"]([^'"]+)['"];/gm,
  (_match, rel: string) => readFileSync(resolve(process.cwd(), 'src', rel), 'utf8'),
);

/** Every rule in the stylesheet as [selector list, declarations], skipping at-rules' wrappers. */
function rules(): { selectors: string[]; body: string }[] {
  const found: { selectors: string[]; body: string }[] = [];
  for (const match of css.matchAll(/([^{}@]+)\{([^{}]*)\}/g)) {
    found.push({ selectors: match[1].split(',').map((selector) => selector.trim()), body: match[2] });
  }
  return found;
}

describe('the Copilot on the home page', () => {
  it('keeps the expanded panel out of the dock rules that give the Copilot a fixed height', () => {
    // Clicking Expand focuses the chat, which used to match the dock's :focus-within rule and pin the panel at 276px.
    const dock = rules().filter(({ selectors, body }) => /\b276px\b/.test(body) && selectors.some((s) => s.includes('left--setup')));
    expect(dock.length).toBeGreaterThan(0);
    for (const { selectors } of dock) {
      for (const selector of selectors) expect(selector, selector).toContain(':not(.chat-expanded)');
    }
    const slim = rules().filter(({ selectors }) => selectors.some((s) => s.includes('left--setup .chat') && !s.includes('.msg') && s.includes('look-glass')));
    for (const { selectors } of slim) {
      for (const selector of selectors.filter((s) => /\.chat(:not\(|\s|$)/.test(s) && !s.includes('.messages') && !s.includes('.chat-suggestions'))) {
        expect(selector, selector).toContain(':not(.chat-expanded)');
      }
    }
  });

  it('gives the expanded panel the whole window height whatever the rail it opened from', () => {
    const expanded = rules().filter(({ selectors }) => selectors.some((s) => s.includes('.look-glass') && s.endsWith('.chat.chat-expanded')));
    expect(expanded.length).toBeGreaterThan(0);
    const body = expanded.map((rule) => rule.body).join(' ');
    expect(body).toMatch(/height:\s*calc\(100vh - 32px\)/);
    expect(body).toMatch(/min-height:\s*0/);
    expect(body).toMatch(/max-height:\s*min\(1100px, calc\(100vh - 32px\)\)/);
  });
});
