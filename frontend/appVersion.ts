import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

/**
 * The app's version is the top entry of ../CHANGELOG.md and lives nowhere
 * else. Read by vite.config.ts (builds) and vitest.config.ts (tests).
 */
export function readAppVersion(): string {
  const changelog = readFileSync(fileURLToPath(new URL('../CHANGELOG.md', import.meta.url)), 'utf8');
  const top = /^## (v\d+\.\d+) \(/m.exec(changelog);
  if (!top) throw new Error('CHANGELOG.md has no "## vMAJOR.MINOR (YYYY-MM-DD)" entry.');
  return top[1];
}
