/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_BACKEND_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

// Injected at build time by vite.config.ts (see `define`). Always present.
declare const __BUILD_SHA__: string;
declare const __BUILD_TIME__: string;
/** The top version in CHANGELOG.md, for example "v0.23". */
declare const __APP_VERSION__: string;
