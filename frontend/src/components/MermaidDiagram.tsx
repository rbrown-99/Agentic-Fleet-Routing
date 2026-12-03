import { useEffect, useRef, useState } from 'react';
import mermaid from 'mermaid';

// Register a no-op global so the per-node `click X archTooltip "..."` lines in
// the architecture flowchart succeed under securityLevel:'loose'. We don't want
// a click action — the value of these directives is the native SVG <title>
// element Mermaid emits alongside the click binding, which produces a browser
// hover tooltip. CSS sets cursor:help on .node.clickable to make hover-for-info
// discoverable without suggesting a click target.
declare global {
  interface Window {
    archTooltip?: (...args: unknown[]) => void;
  }
}
if (typeof window !== 'undefined' && !window.archTooltip) {
  window.archTooltip = () => {};
}

mermaid.initialize({
  startOnLoad: false,
  theme: 'neutral',
  themeVariables: {
    primaryColor: '#fdf2f1',
    primaryTextColor: '#1f2330',
    primaryBorderColor: '#d52b1e',
    lineColor: '#7a7a7a',
    secondaryColor: '#fbf8f1',
    tertiaryColor: '#ffffff',
    fontFamily: "'Segoe UI', sans-serif",
    fontSize: '17px',
  },
  // Mermaid v11 moved htmlLabels to the root config; the per-diagram
  // flowchart.htmlLabels flag is deprecated. Setting it to false here
  // renders node labels as native SVG <text> instead of HTML inside
  // <foreignObject>, so they stay crisp at any zoom level. <br/> in
  // labels still works — Mermaid emits it as <tspan> linebreaks.
  htmlLabels: false,
  flowchart: { curve: 'basis', padding: 20, nodeSpacing: 60, rankSpacing: 70 },
  sequence: { actorFontSize: 16, noteFontSize: 14, messageFontSize: 14, boxMargin: 12, mirrorActors: true },
  securityLevel: 'loose',
});

interface Props {
  chart: string;
  id: string;
  /** Extra class names appended to the wrapper (e.g. "mermaid-host-animated"). */
  wrapperClass?: string;
  /** Initial and reset zoom for diagrams whose natural layout is unusually tall or wide. */
  initialZoom?: number;
}

const MIN_ZOOM = 0.4;
const MAX_ZOOM = 4;
const ZOOM_STEP = 1.2;

/**
 * Wraps a Mermaid diagram in a pan-and-zoom viewport.
 *
 *   • Mouse drag to pan.
 *   • Wheel to zoom, anchored on the cursor position so the spot under
 *     the pointer stays put.
 *   • Floating +/-/⤧ controls in the top-right; ⤧ = fit-to-view.
 *   • Esc (while hovering the diagram) or double-click background = reset.
 *   • Native Mermaid hover tooltips (the `click X archTooltip "…"` lines)
 *     keep working — we pan via CSS transform on a wrapper, not by
 *     intercepting the SVG's own DOM events.
 */
export default function MermaidDiagram({ chart, id, wrapperClass, initialZoom = 1 }: Props) {
  const hostRef = useRef<HTMLDivElement>(null);     // the framed viewport
  const innerRef = useRef<HTMLDivElement>(null);    // the transform layer
  const dragRef = useRef<{
    x: number; y: number; startTx: number; startTy: number; moved: boolean;
  } | null>(null);

  const [tx, setTx] = useState(0);
  const [ty, setTy] = useState(0);
  const [zoom, setZoom] = useState(initialZoom);

  // Render the Mermaid SVG once per (id, chart). On every render we also
  // bind Mermaid's click/tooltip handlers, since we wipe innerHTML.
  useEffect(() => {
    let cancelled = false;
    if (!innerRef.current) return;
    mermaid
      .render(id, chart)
      .then(({ svg, bindFunctions }) => {
        if (cancelled || !innerRef.current) return;
        innerRef.current.innerHTML = svg;
        // Mermaid sometimes emits style="max-width: …" on the root <svg>,
        // which prevents zoom-in from actually revealing more detail. We
        // want zoom to scale up the pixel size, so let the SVG fill the
        // transform layer's natural width.
        const svgEl = innerRef.current.querySelector('svg');
        if (svgEl) {
          svgEl.style.maxWidth = 'none';
          svgEl.style.width = '100%';
          svgEl.style.height = 'auto';
        }
        bindFunctions?.(innerRef.current);
      })
      .catch((e) => {
        if (!cancelled && innerRef.current)
          innerRef.current.innerHTML =
            `<pre class="mermaid-err">Diagram error: ${e.message}</pre>`;
      });
    return () => { cancelled = true; };
  }, [chart, id]);

  // Reset pan when the chart string changes (e.g. tab switch).
  useEffect(() => {
    setTx(0); setTy(0); setZoom(initialZoom);
  }, [chart, id, initialZoom]);

  // ── Pan: mouse drag ───────────────────────────────────────────────
  function onMouseDown(e: React.MouseEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    dragRef.current = { x: e.clientX, y: e.clientY, startTx: tx, startTy: ty, moved: false };
  }
  function onMouseMove(e: React.MouseEvent<HTMLDivElement>) {
    if (!dragRef.current) return;
    const dx = e.clientX - dragRef.current.x;
    const dy = e.clientY - dragRef.current.y;
    if (!dragRef.current.moved && Math.hypot(dx, dy) > 3) dragRef.current.moved = true;
    if (dragRef.current.moved) {
      setTx(dragRef.current.startTx + dx);
      setTy(dragRef.current.startTy + dy);
    }
  }
  function endDrag() { dragRef.current = null; }

  // ── Zoom: wheel anchored on cursor so the spot under the pointer
  //    stays put. new translate = cursor − (cursor − old translate)*ratio.
  //    Bound manually via useEffect with passive:false because React 17+
  //    registers synthetic wheel as passive, which blocks preventDefault()
  //    and lets the host page scroll past the diagram instead of zooming.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const handler = (e: WheelEvent) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP;
      const newZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom * factor));
      if (newZoom === zoom) return;
      const rect = host.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      const ratio = newZoom / zoom;
      setTx(cx - (cx - tx) * ratio);
      setTy(cy - (cy - ty) * ratio);
      setZoom(newZoom);
    };
    host.addEventListener('wheel', handler, { passive: false });
    return () => host.removeEventListener('wheel', handler);
  }, [tx, ty, zoom]);

  function zoomBy(factor: number) {
    if (!hostRef.current) return;
    const newZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom * factor));
    if (newZoom === zoom) return;
    const rect = hostRef.current.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const ratio = newZoom / zoom;
    setTx(cx - (cx - tx) * ratio);
    setTy(cy - (cy - ty) * ratio);
    setZoom(newZoom);
  }

  function reset() { setTx(0); setTy(0); setZoom(initialZoom); }

  // Esc-to-reset while hovering this diagram
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key !== 'Escape') return;
      if (hostRef.current && hostRef.current.matches(':hover')) reset();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const cls = wrapperClass ? `mermaid-host ${wrapperClass}` : 'mermaid-host';
  const atDefault = zoom === initialZoom && tx === 0 && ty === 0;
  return (
    <div className={`${cls} mermaid-zoom-host`}>
      <div className="mermaid-zoom-controls" aria-label="Diagram zoom controls">
        <button
          type="button"
          className="mermaid-zoom-btn"
          title="Zoom in"
          aria-label="Zoom in"
          onClick={() => zoomBy(ZOOM_STEP)}
          disabled={zoom >= MAX_ZOOM - 1e-3}
        >+</button>
        <button
          type="button"
          className="mermaid-zoom-btn"
          title="Zoom out"
          aria-label="Zoom out"
          onClick={() => zoomBy(1 / ZOOM_STEP)}
          disabled={zoom <= MIN_ZOOM + 1e-3}
        >−</button>
        <button
          type="button"
          className="mermaid-zoom-btn mermaid-zoom-reset"
          title="Reset (Esc, or double-click background)"
          aria-label="Reset zoom and pan"
          onClick={reset}
          disabled={atDefault}
        >⤧</button>
        <span className="mermaid-zoom-readout" aria-live="polite">
          {Math.round(zoom * 100)}%
        </span>
      </div>
      <div
        className="mermaid-zoom-viewport"
        ref={hostRef}
        onMouseDown={onMouseDown}
        onMouseMove={onMouseMove}
        onMouseUp={endDrag}
        onMouseLeave={endDrag}
        onDoubleClick={(e) => {
          if ((e.target as HTMLElement).tagName === 'DIV') reset();
        }}
      >
        <div
          ref={innerRef}
          className="mermaid-zoom-layer"
          style={{
            transform: `translate(${tx}px, ${ty}px) scale(${zoom})`,
          }}
        />
      </div>
      <div className="mermaid-zoom-hint" aria-hidden>
        Drag to pan · scroll to zoom · double-click background to reset
      </div>
    </div>
  );
}
