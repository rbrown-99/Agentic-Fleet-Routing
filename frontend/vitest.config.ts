import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { readAppVersion } from './appVersion';

// Separate from vite.config.ts so the production build config (proxy + define)
// is untouched. Vitest prefers this file when present.
export default defineConfig({
  plugins: [react()],
  // The same CHANGELOG.md version a build gets, so tests can check they agree.
  define: {
    __APP_VERSION__: JSON.stringify(readAppVersion()),
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
