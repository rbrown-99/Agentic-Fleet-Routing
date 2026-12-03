import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Info } from 'lucide-react';

interface InfoTipProps {
  /** Accessible name for the trigger, e.g. "How commodity mixing works". */
  label: string;
  title?: string;
  children: ReactNode;
  className?: string;
}

interface Placement {
  top: number;
  left: number;
  side: 'top' | 'bottom';
}

const EDGE = 8;
const GAP = 8;

/**
 * "i" button with a short explanation. Hover or keyboard focus shows it, a
 * click keeps it open, and Escape, an outside click or a second click closes
 * it. The panel is portaled to <body> with fixed positioning so scrolling
 * rails and overflow-clipped cards cannot cut it off; it flips above the
 * trigger when there is more room there. It stays in the DOM while hidden so
 * the trigger's description remains available to screen readers.
 */
export default function InfoTip({ label, title, children, className }: InfoTipProps) {
  const panelId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [placement, setPlacement] = useState<Placement | null>(null);
  const open = hovered || focused || pinned;

  const clearTimer = () => {
    if (closeTimer.current !== undefined) window.clearTimeout(closeTimer.current);
    closeTimer.current = undefined;
  };
  const closeAll = useCallback(() => {
    clearTimer();
    setHovered(false);
    setFocused(false);
    setPinned(false);
  }, []);

  const place = useCallback(() => {
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;
    const anchor = trigger.getBoundingClientRect();
    const width = panel.offsetWidth;
    const height = panel.offsetHeight;
    const left = Math.max(EDGE, Math.min(anchor.right + 6 - width, window.innerWidth - EDGE - width));
    const below = window.innerHeight - anchor.bottom - GAP - EDGE;
    const above = anchor.top - GAP - EDGE;
    const side = height <= below || below >= above ? 'bottom' : 'top';
    const top = side === 'bottom' ? anchor.bottom + GAP : Math.max(EDGE, anchor.top - GAP - height);
    setPlacement({ top: Math.round(top), left: Math.round(left), side });
  }, []);

  useLayoutEffect(() => {
    if (!open) return undefined;
    place();
    let frame = 0;
    const schedule = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(place);
    };
    window.addEventListener('resize', schedule);
    window.addEventListener('scroll', schedule, true);
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener('resize', schedule);
      window.removeEventListener('scroll', schedule, true);
    };
  }, [open, place]);

  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!rootRef.current?.contains(target) && !panelRef.current?.contains(target)) closeAll();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeAll();
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open, closeAll]);

  useEffect(() => clearTimer, []);

  // Until the first measurement lands (same frame, before paint) keep the
  // open panel invisible; a closed panel is already hidden by `hidden`.
  let panelStyle: CSSProperties | undefined;
  if (placement) panelStyle = { top: placement.top, left: placement.left };
  else if (open) panelStyle = { top: 0, left: 0, visibility: 'hidden' };

  return (
    // React bubbles enter/leave through the portal, so hovering the panel
    // counts as hovering the tip.
    <div
      ref={rootRef}
      className={`info-tip${className ? ` ${className}` : ''}`}
      data-open={open}
      onMouseEnter={() => { clearTimer(); setHovered(true); }}
      onMouseLeave={() => {
        clearTimer();
        closeTimer.current = window.setTimeout(() => setHovered(false), 140);
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="info-tip-trigger"
        aria-label={label}
        aria-describedby={panelId}
        onClick={() => (pinned ? closeAll() : setPinned(true))}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
      >
        <Info size={15} strokeWidth={2.2} aria-hidden />
      </button>
      {createPortal(
        <div
          ref={panelRef}
          id={panelId}
          role="tooltip"
          className="info-tip-panel"
          data-side={placement?.side ?? 'bottom'}
          style={panelStyle}
          hidden={!open}
        >
          {title && <strong className="info-tip-title">{title}</strong>}
          {children}
        </div>,
        document.body,
      )}
    </div>
  );
}