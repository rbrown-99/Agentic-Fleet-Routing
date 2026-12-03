import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Hand,
  LoaderCircle,
  MousePointer2,
  Pause,
  Play,
  RotateCcw,
  X,
} from 'lucide-react';
import type { OptimizeResponse } from '../types';
import { isAcmeMode } from '../utils/brandMode';
import { DemoWaitError, useDemoBridge } from './bridge';
import {
  readingMs,
  resolve,
  type DemoContext,
  type DemoExitReason,
  type DemoMode,
  type DemoScript,
  type DemoSpeed,
} from './types';

interface Props {
  script: DemoScript;
  speed: DemoSpeed;
  mode: DemoMode;
  onExit: (reason: DemoExitReason) => void;
  onRestart: () => void;
  /** Scales every pause; tests run the script at a fraction of real time. */
  timeScale?: number;
}

interface Box { top: number; left: number; width: number; height: number }
type Status = 'moving' | 'acting' | 'waiting' | 'reading' | 'error';

class Cancelled extends Error {}

const PAD = 8;
const CARD_WIDTH = 360;
const CARD_HEIGHT = 250;
/** Room kept clear at the bottom for the demo banner. */
const BANNER = 60;

export function demoSelector(target: string): string {
  const split = target.indexOf(':');
  const quote = (value: string) => `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
  if (split < 0) return `[data-demo=${quote(target)}]`;
  return `[data-demo=${quote(target.slice(0, split))}][data-demo-key=${quote(target.slice(split + 1))}]`;
}

function findTarget(target: string): HTMLElement | null {
  const all = Array.from(document.querySelectorAll<HTMLElement>(demoSelector(target)));
  return all.find((element) => {
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0;
  }) ?? all[0] ?? null;
}

function clamp(value: number, low: number, high: number): number {
  return Math.min(Math.max(value, low), Math.max(low, high));
}

function cardPosition(box: Box | null): CSSProperties {
  const viewportWidth = window.innerWidth || 1280;
  const viewportHeight = window.innerHeight || 800;
  const width = Math.min(CARD_WIDTH, viewportWidth - 24);
  if (!box) {
    return { width, left: (viewportWidth - width) / 2, top: clamp(viewportHeight * 0.26, 12, viewportHeight - CARD_HEIGHT - BANNER) };
  }
  const gap = 16;
  let left: number;
  let top: number;
  if (box.left + box.width + gap + width <= viewportWidth - 12) {
    left = box.left + box.width + gap;
    top = box.top;
  } else if (box.left - gap - width >= 12) {
    left = box.left - gap - width;
    top = box.top;
  } else if (box.top + box.height + gap + CARD_HEIGHT <= viewportHeight - BANNER) {
    left = box.left;
    top = box.top + box.height + gap;
  } else {
    left = box.left;
    top = box.top - gap - CARD_HEIGHT;
  }
  return {
    width,
    left: clamp(left, 12, viewportWidth - width - 12),
    top: clamp(top, 12, viewportHeight - CARD_HEIGHT - BANNER),
  };
}

const wait = (ms: number) => new Promise((done) => window.setTimeout(done, ms));
const shorten = (text: string) => (text.length > 160 ? `${text.slice(0, 157)}…` : text);

export default function DemoRunner({ script, speed, mode, onExit, onRestart, timeScale = 1 }: Props) {
  const bridge = useDemoBridge();
  const ctx = useRef<DemoContext>({ mode });
  const [, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion((value) => value + 1), []);
  const [index, setIndex] = useState(0);
  const [status, setStatus] = useState<Status>('moving');
  const [paused, setPaused] = useState(false);
  const [box, setBox] = useState<Box | null>(null);
  const [cursor, setCursor] = useState<{ x: number; y: number; click: boolean } | null>(null);
  const cursorRef = useRef<{ x: number; y: number; click: boolean } | null>(null);
  const [notice, setNotice] = useState<string>();
  const [error, setError] = useState<string>();
  const token = useRef(0);
  const pausedRef = useRef(false);
  const pauseStarted = useRef(0);
  const pausedTotal = useRef(0);
  const executed = useRef(new Set<string>());
  const actionSeq = useRef(new Map<string, number>());
  const target = useRef<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  /** Next was pressed: finish this step's action, then skip its reading pause. */
  const skip = useRef(false);
  const reducedMotion = useMemo(
    () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false,
    [],
  );

  const activeNow = () => Date.now() - pausedTotal.current
    - (pausedRef.current ? Date.now() - pauseStarted.current : 0);

  const sleep = useCallback(async (ms: number, mine: number, skippable = false) => {
    // Count elapsed wall-clock time, not timer ticks: background tabs throttle
    // timers to about once a second, which would otherwise stretch every pause.
    let left = Math.max(0, ms * timeScale);
    let last = Date.now();
    while (left > 0 && !(skippable && skip.current)) {
      if (mine !== token.current) throw new Cancelled();
      await wait(Math.min(50, left));
      const now = Date.now();
      if (!pausedRef.current) left -= Math.max(1, now - last);
      last = now;
    }
    if (mine !== token.current) throw new Cancelled();
  }, [timeScale]);

  const locate = useCallback(async (name: string, mine: number) => {
    for (let waited = 0; waited <= 6000; waited += 100) {
      if (mine !== token.current) throw new Cancelled();
      const element = findTarget(name);
      if (element) return element;
      await wait(Math.max(1, 100 * Math.min(1, timeScale * 10)));
    }
    return null;
  }, [timeScale]);

  useEffect(() => bridge?.on('result:updated', (payload) => {
    ctx.current.response = payload as OptimizeResponse;
    refresh();
  }), [bridge, refresh]);

  const measure = useCallback(() => {
    const element = target.current ? findTarget(target.current) : null;
    const rect = element?.getBoundingClientRect();
    setBox((previous) => {
      if (!rect || (rect.width === 0 && rect.height === 0)) return previous ? null : previous;
      const next = { top: rect.top, left: rect.left, width: rect.width, height: rect.height };
      const same = previous
        && Math.abs(previous.top - next.top) < 0.5 && Math.abs(previous.left - next.left) < 0.5
        && Math.abs(previous.width - next.width) < 0.5 && Math.abs(previous.height - next.height) < 0.5;
      return same ? previous : next;
    });
  }, []);

  // Keep the spotlight on the target while the page scrolls or re-renders.
  useEffect(() => {
    let stopped = false;
    const schedule = window.requestAnimationFrame?.bind(window) ?? ((callback: FrameRequestCallback) => window.setTimeout(() => callback(Date.now()), 100));
    const tick = () => {
      if (stopped) return;
      measure();
      schedule(tick);
    };
    schedule(tick);
    return () => { stopped = true; };
  }, [measure]);

  const applyRecorded = useCallback((payload: unknown) => {
    const response = payload as OptimizeResponse;
    ctx.current.mode = 'recorded';
    ctx.current.response = response;
    ctx.current.solved = response;
    refresh();
  }, [refresh]);

  const fallBack = useCallback(async (policy: 'recorded' | 'skip' | 'stop', problem: unknown, mine: number) => {
    const message = problem instanceof Error ? problem.message : String(problem);
    if (policy === 'recorded' && ctx.current.mode === 'live' && bridge) {
      ctx.current.fallbackReason = message;
      setNotice(`The live run did not finish (${shorten(message)}). The demo continues on a recorded plan.`);
      setStatus('acting');
      const payload = await bridge.call('demo.loadRecorded');
      if (mine !== token.current) throw new Cancelled();
      applyRecorded(payload);
      return;
    }
    if (policy === 'skip') {
      setNotice(`This step could not run (${shorten(message)}), so the demo skips ahead.`);
      return;
    }
    throw problem instanceof Error ? problem : new Error(message);
  }, [applyRecorded, bridge]);

  const clickAt = useCallback(async (element: HTMLElement, mine: number) => {
    const rect = element.getBoundingClientRect();
    const x = rect.left + Math.min(rect.width / 2, 140);
    const y = rect.top + Math.min(rect.height / 2, 36);
    const place = (next: { x: number; y: number; click: boolean }) => {
      cursorRef.current = next;
      setCursor(next);
    };
    if (!cursorRef.current) {
      place({ x: (window.innerWidth || 1280) / 2, y: (window.innerHeight || 800) / 2, click: false });
      await wait(40);
    }
    place({ x, y, click: false });
    await sleep(700 / speed, mine);
    place({ x, y, click: true });
    await sleep(280, mine);
    place({ x, y, click: false });
  }, [sleep, speed]);

  const runFrom = useCallback(async (start: number, direction: 1 | -1 = 1) => {
    const mine = ++token.current;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setError(undefined);
    setNotice(undefined);
    if (!bridge) return;
    let position = start;
    while (position >= 0 && position < script.steps.length) {
      const candidate = script.steps[position];
      candidate.prepare?.(ctx.current);
      if (!candidate.when || candidate.when(ctx.current)) break;
      position += direction;
    }
    if (position < 0) return runFrom(0, 1);
    if (position >= script.steps.length) return;
    const step = script.steps[position];
    setIndex(position);
    skip.current = false;
    try {
      setStatus('moving');
      target.current = null;
      setBox(null);
      const name = resolve(step.target, ctx.current) ?? null;
      let element: HTMLElement | null = null;
      if (name) {
        element = await locate(name, mine);
        if (element) {
          element.scrollIntoView?.({ block: 'center', inline: 'nearest', behavior: reducedMotion ? 'auto' : 'smooth' });
          await sleep(reducedMotion ? 60 : 450, mine);
        }
      }
      target.current = element ? name : null;
      measure();
      const live = ctx.current.mode === 'live';
      const runAction = Boolean(step.action && !executed.current.has(step.id) && (live || !step.action.live));
      setStatus(runAction ? 'acting' : 'reading');
      refresh();
      const shownAt = activeNow();

      if (runAction && step.action) {
        const actionName = !live && step.action.recorded ? step.action.recorded : step.action.name;
        executed.current.add(step.id);
        if (element && !reducedMotion && !skip.current) await clickAt(element, mine);
        actionSeq.current.set(step.id, bridge.seq());
        try {
          const payload = await bridge.call(actionName, step.action.args?.(ctx.current));
          if (actionName === 'demo.loadRecorded') applyRecorded(payload);
          else step.action.onResult?.(ctx.current, payload);
        } catch (problem) {
          if (problem instanceof Cancelled) throw problem;
          await fallBack(step.action.onError ?? 'stop', problem, mine);
        }
        if (mine !== token.current) throw new Cancelled();
      }

      if (step.waitFor && ctx.current.mode === 'live') {
        setStatus('waiting');
        const since = actionSeq.current.get(step.waitFor.sinceStep ?? step.id);
        try {
          const payload = await bridge.waitFor(step.waitFor.event, {
            timeoutMs: step.waitFor.timeoutMs,
            failEvent: step.waitFor.failEvent,
            since,
            signal: controller.signal,
          });
          step.waitFor.onEvent?.(ctx.current, payload);
        } catch (problem) {
          const skipped = problem instanceof DemoWaitError && problem.kind === 'aborted' && skip.current;
          if (!skipped) {
            if (problem instanceof DemoWaitError && problem.kind === 'aborted') throw new Cancelled();
            await fallBack(step.waitFor.onTimeout, problem, mine);
          }
        }
        if (mine !== token.current) throw new Cancelled();
      }

      setStatus('reading');
      refresh();
      if (step.final) return;
      const body = resolve(step.body, ctx.current) ?? '';
      const dwell = Math.max(step.minDwellMs ?? 0, readingMs(body, speed));
      const shown = activeNow() - shownAt;
      await sleep(Math.max(1200 / speed, dwell - shown / Math.max(timeScale, 0.0001)), mine, true);
      void runFrom(position + 1, 1);
    } catch (problem) {
      if (problem instanceof Cancelled || mine !== token.current) return;
      setError(problem instanceof Error ? problem.message : String(problem));
      setStatus('error');
    }
    // runFrom recurses through itself; the dependencies below cover everything it reads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [applyRecorded, bridge, clickAt, fallBack, locate, measure, reducedMotion, refresh, script, sleep, speed, timeScale]);

  useEffect(() => {
    void runFrom(0, 1);
    return () => {
      token.current += 1;
      abort.current?.abort();
    };
    // Start once; restarting remounts the runner.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const step = script.steps[index];
  const blocked = status === 'waiting' && Boolean(step.blocking);

  const togglePause = useCallback(() => {
    if (pausedRef.current) pausedTotal.current += Date.now() - pauseStarted.current;
    else pauseStarted.current = Date.now();
    pausedRef.current = !pausedRef.current;
    setPaused(pausedRef.current);
  }, []);

  const resumeIfPaused = () => {
    if (pausedRef.current) togglePause();
  };
  const next = () => {
    if (blocked || step.final) return;
    resumeIfPaused();
    if (status === 'error') {
      void runFrom(index + 1, 1);
      return;
    }
    // Let this step's action finish; skip only its reading pause or a wait
    // that does not block the script.
    skip.current = true;
    if (status === 'waiting') abort.current?.abort();
  };
  const back = () => {
    if (index === 0) return;
    resumeIfPaused();
    void runFrom(index - 1, -1);
  };
  const exit = useCallback((reason: DemoExitReason) => {
    token.current += 1;
    abort.current?.abort();
    onExit(reason);
  }, [onExit]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const element = event.target as HTMLElement | null;
      if (element && (element.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(element.tagName))) return;
      if (event.key === ' ') {
        event.preventDefault();
        togglePause();
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        next();
      } else if (event.key === 'ArrowLeft') {
        event.preventDefault();
        back();
      } else if (event.key === 'Escape') {
        exit('exit');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const title = resolve(step.title, ctx.current) ?? '';
  const body = resolve(step.body, ctx.current) ?? '';
  const chapterIndex = Math.max(0, script.chapters.findIndex((chapter) => chapter.id === step.chapter));
  const chapter = script.chapters[chapterIndex];
  const progress = script.steps.length > 1 ? (index / (script.steps.length - 1)) * 100 : 100;
  const recorded = ctx.current.mode === 'recorded';
  const spot = box ? {
    top: box.top - PAD,
    left: box.left - PAD,
    width: box.width + PAD * 2,
    height: box.height + PAD * 2,
  } : null;

  return (
    <div className={`demo-runner${reducedMotion ? ' demo-runner--still' : ''}`} data-status={status}>
      <div className="demo-banner" role="status">
        <span className="demo-banner-dot" aria-hidden />
        <strong>Demo mode</strong>
        <span>Sample data, {recorded ? 'recorded plan' : 'live pilot'}</span>
        {recorded && <span className="demo-chip">Recorded results</span>}
        {paused && <span className="demo-chip demo-chip--paused">Paused</span>}
        <button type="button" className="demo-banner-exit" onClick={() => exit('exit')}>
          <X size={14} aria-hidden /> Exit demo
        </button>
      </div>

      {spot
        ? <div className="demo-spotlight" style={spot} aria-hidden />
        : <div className="demo-dim" aria-hidden />}

      {cursor && (
        <div
          className={`demo-cursor${cursor.click ? ' demo-cursor--click' : ''}`}
          style={{ transform: `translate(${cursor.x}px, ${cursor.y}px)`, transitionDuration: `${Math.round(650 / speed)}ms` }}
          aria-hidden
        >
          <MousePointer2 size={26} strokeWidth={1.8} />
          <span className="demo-ripple" />
        </div>
      )}

      <section
        className={`demo-callout${spot ? '' : ' demo-callout--center'}${step.final ? ' demo-callout--final' : ''}`}
        style={cardPosition(box)}
        role="dialog"
        aria-modal="false"
        aria-labelledby="demo-callout-title"
      >
        <p className="demo-callout-meta">
          Chapter {chapterIndex + 1} of {script.chapters.length} · {chapter?.title}
        </p>
        <h2 id="demo-callout-title">{title}</h2>
        <p className="demo-callout-body" aria-live="polite">{body}</p>
        {(status === 'waiting' || status === 'acting') && (
          <p className="demo-callout-wait">
            <LoaderCircle size={14} className="demo-spin" aria-hidden />
            {status === 'waiting' ? 'Waiting for the pilot…' : 'Working…'}
          </p>
        )}
        {notice && <p className="demo-callout-notice">{notice}</p>}
        {error && <p className="demo-callout-error" role="alert">{error}</p>}
        <div className="demo-progress" aria-hidden><span style={{ width: `${progress}%` }} /></div>
        {step.final ? (
          <div className="demo-end-actions">
            <button type="button" className="demo-btn demo-btn--primary" onClick={() => exit('takeover')}>
              <Hand size={15} aria-hidden /> Explore this plan
            </button>
            <button type="button" className="demo-btn" onClick={() => exit('architecture')}>How it&apos;s built</button>
            {!isAcmeMode() && <button type="button" className="demo-btn" onClick={() => exit('feedback')}>Give feedback</button>}
            <button type="button" className="demo-btn" onClick={onRestart}>
              <RotateCcw size={14} aria-hidden /> Restart
            </button>
            <button type="button" className="demo-btn demo-btn--quiet" onClick={() => exit('exit')}>Exit</button>
          </div>
        ) : (
          <div className="demo-controls">
            <button type="button" className="demo-icon-btn" onClick={back} disabled={index === 0} aria-label="Back (Left arrow)">
              <ChevronLeft size={17} aria-hidden />
            </button>
            <button type="button" className="demo-icon-btn" onClick={togglePause} aria-label={paused ? 'Resume (Space)' : 'Pause (Space)'}>
              {paused ? <Play size={16} aria-hidden /> : <Pause size={16} aria-hidden />}
            </button>
            <button type="button" className="demo-icon-btn" onClick={next} disabled={blocked} aria-label="Next (Right arrow)">
              <ChevronRight size={17} aria-hidden />
            </button>
            <span className="demo-controls-spacer" />
            {status === 'error' && (
              <button type="button" className="demo-btn" onClick={() => void runFrom(index, 1)}>Retry</button>
            )}
            <button type="button" className="demo-btn" onClick={() => exit('takeover')}>
              <Hand size={14} aria-hidden /> Take over
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
