import { createContext, useContext, useEffect, useRef } from 'react';

type Handler = (args: unknown) => unknown;
type Listener = (payload: unknown) => void;

export class DemoWaitError extends Error {
  constructor(message: string, readonly kind: 'timeout' | 'failed' | 'aborted') {
    super(message);
  }
}

/**
 * How the guided demo drives the app: components register named actions and
 * emit events, and the demo runner calls the actions and waits for the
 * events. Events are remembered with a sequence number, so a step can accept
 * an event that fired before it started waiting.
 */
export interface DemoBridge {
  register(name: string, handler: Handler): () => void;
  has(name: string): boolean;
  call(name: string, args?: unknown): Promise<unknown>;
  emit(event: string, payload?: unknown): void;
  on(event: string, listener: Listener): () => void;
  seq(): number;
  waitFor(event: string, options: {
    timeoutMs: number;
    failEvent?: string;
    since?: number;
    signal?: AbortSignal;
  }): Promise<unknown>;
}

export function createDemoBridge(): DemoBridge {
  const handlers = new Map<string, Handler>();
  const listeners = new Map<string, Set<Listener>>();
  const last = new Map<string, { seq: number; payload: unknown }>();
  let counter = 0;

  const on = (event: string, listener: Listener) => {
    const set = listeners.get(event) ?? new Set<Listener>();
    set.add(listener);
    listeners.set(event, set);
    return () => { set.delete(listener); };
  };

  return {
    register(name, handler) {
      handlers.set(name, handler);
      return () => {
        if (handlers.get(name) === handler) handlers.delete(name);
      };
    },
    has: (name) => handlers.has(name),
    async call(name, args) {
      const handler = handlers.get(name);
      if (!handler) throw new Error(`The demo cannot find "${name}" in the app.`);
      return handler(args);
    },
    emit(event, payload) {
      counter += 1;
      last.set(event, { seq: counter, payload });
      for (const listener of [...(listeners.get(event) ?? [])]) listener(payload);
    },
    on,
    seq: () => counter,
    waitFor(event, { timeoutMs, failEvent, since, signal }) {
      if (since != null) {
        const seen = last.get(event);
        if (seen && seen.seq > since) return Promise.resolve(seen.payload);
        const failed = failEvent ? last.get(failEvent) : undefined;
        if (failed && failed.seq > since) {
          return Promise.reject(new DemoWaitError(String(failed.payload ?? failEvent), 'failed'));
        }
      }
      return new Promise((resolvePromise, rejectPromise) => {
        const cleanups: (() => void)[] = [];
        const done = (settle: () => void) => {
          cleanups.forEach((cleanup) => cleanup());
          settle();
        };
        const timer = window.setTimeout(
          () => done(() => rejectPromise(new DemoWaitError(`Timed out waiting for ${event}.`, 'timeout'))),
          timeoutMs,
        );
        cleanups.push(() => window.clearTimeout(timer));
        cleanups.push(on(event, (payload) => done(() => resolvePromise(payload))));
        if (failEvent) {
          cleanups.push(on(failEvent, (payload) => done(() => rejectPromise(
            new DemoWaitError(String(payload ?? failEvent), 'failed'),
          ))));
        }
        if (signal) {
          const abort = () => done(() => rejectPromise(new DemoWaitError('Stopped.', 'aborted')));
          if (signal.aborted) abort();
          else {
            signal.addEventListener('abort', abort, { once: true });
            cleanups.push(() => signal.removeEventListener('abort', abort));
          }
        }
      });
    },
  };
}

export const DemoBridgeContext = createContext<DemoBridge | null>(null);

export function useDemoBridge(): DemoBridge | null {
  return useContext(DemoBridgeContext);
}

/** Register a demo action for the component's lifetime; the latest closure always runs. */
export function useDemoAction(name: string, handler: Handler): void {
  const bridge = useDemoBridge();
  const latest = useRef(handler);
  latest.current = handler;
  useEffect(() => bridge?.register(name, (args) => latest.current(args)), [bridge, name]);
}
