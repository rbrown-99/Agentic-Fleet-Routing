import type { OptimizeResponse } from '../types';

export type DemoMode = 'live' | 'recorded';
export type DemoSpeed = 0.75 | 1 | 1.5;
export type DemoExitReason = 'exit' | 'takeover' | 'architecture' | 'feedback';

/** A store the demo moves to show a router's what-if, then moves back. */
export interface WhatIfMove {
  stop: string;
  stopName: string;
  from: string;
  to: string;
  fromIndex: number;
}

/** What the demo has learned so far; steps read it to pick targets and narrate. */
export interface DemoContext {
  mode: DemoMode;
  response?: OptimizeResponse;
  solved?: OptimizeResponse;
  boardName?: string;
  focusRouteId?: string;
  whatIf?: WhatIfMove | null;
  afterMove?: OptimizeResponse;
  afterUndo?: OptimizeResponse;
  fallbackReason?: string;
}

export type Resolver<T> = T | ((ctx: DemoContext) => T);

export interface DemoAction {
  /** Bridge action to call. */
  name: string;
  args?: (ctx: DemoContext) => unknown;
  /** Action to call instead when the demo runs on recorded results. */
  recorded?: string;
  /** Needs a live backend session; recorded runs show the step without running it. */
  live?: boolean;
  /** What to do if the action fails; defaults to stopping with the error. */
  onError?: 'recorded' | 'skip' | 'stop';
  onResult?: (ctx: DemoContext, payload: unknown) => void;
}

export interface DemoWait {
  event: string;
  failEvent?: string;
  timeoutMs: number;
  onTimeout: 'recorded' | 'skip' | 'stop';
  /** Accept an event emitted since this earlier step started (it may finish before this step). */
  sinceStep?: string;
  onEvent?: (ctx: DemoContext, payload: unknown) => void;
}

export interface DemoStep {
  id: string;
  chapter: string;
  title: Resolver<string>;
  body: Resolver<string>;
  /** `data-demo` value of the element to spotlight, optionally `id:key` for keyed elements; null centers the card. */
  target?: Resolver<string | null>;
  placement?: 'auto' | 'top' | 'right' | 'bottom' | 'left';
  /** Runs before `when`, so a step can choose what it shows. */
  prepare?: (ctx: DemoContext) => void;
  when?: (ctx: DemoContext) => boolean;
  action?: DemoAction;
  waitFor?: DemoWait;
  /** Next stays disabled while this step waits. */
  blocking?: boolean;
  minDwellMs?: number;
  final?: boolean;
}

export interface DemoChapter {
  id: string;
  title: string;
  summary: string;
}

export interface DemoScript {
  id: string;
  title: string;
  summary: string;
  duration: string;
  sampleNote: string;
  chapters: DemoChapter[];
  steps: DemoStep[];
}

export function resolve<T>(value: Resolver<T> | undefined, ctx: DemoContext): T | undefined {
  return typeof value === 'function' ? (value as (ctx: DemoContext) => T)(ctx) : value;
}

/** Reading time for a callout: 1.6 s plus 200 ms a word, divided by the speed. */
export function readingMs(text: string, speed: number): number {
  const words = text.trim().split(/\s+/).filter(Boolean).length;
  return Math.round((1600 + 200 * words) / speed);
}
