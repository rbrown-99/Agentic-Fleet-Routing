import { memo, type ReactNode, type Ref } from 'react';
import { mulberry32 } from './runningOverlayMotion';

// Parallax scenery for the RunningOverlay scene. Every strip is generated once
// from integer harmonics so each tile repeats seamlessly.
export const VIEW_MAX = 1000;
export const px = (n: number) => `calc(var(--s) * ${n}px)`;

export interface LayerSpec {
  tile: number;
  top: number;
  height: number;
  factor: number;
  drift?: number;
}

export const LAYERS = {
  clouds: { tile: 1720, top: 10, height: 104, factor: 0.025, drift: 5 },
  far: { tile: 1720, top: 96, height: 156, factor: 0.03 },
  near: { tile: 1290, top: 140, height: 114, factor: 0.06 },
  hills: { tile: 1204, top: 188, height: 72, factor: 0.13 },
  mid: { tile: 1320, top: 168, height: 92, factor: 0.34 },
  verge: { tile: 1408, top: 190, height: 70, factor: 0.78 },
  marks: { tile: 560, top: 256, height: 50, factor: 1 },
  fore: { tile: 900, top: 298, height: 32, factor: 1.25 },
} satisfies Record<string, LayerSpec>;

export type LayerName = keyof typeof LAYERS;

export function TiledLayer({
  name,
  layerRef,
  passes,
}: {
  name: LayerName;
  layerRef: Ref<HTMLDivElement>;
  passes: ReactNode[];
}) {
  const spec: LayerSpec = LAYERS[name];
  const count = Math.ceil(VIEW_MAX / spec.tile) + 1;
  const width = count * spec.tile;
  const copies = Array.from({ length: count + 1 }, (_, i) => i - 1);
  return (
    <div
      ref={layerRef}
      className={`run-overlay-layer run-overlay-layer-${name}`}
      style={{ top: px(spec.top), width: px(width), height: px(spec.height) }}
    >
      <svg viewBox={`0 0 ${width} ${spec.height}`} aria-hidden="true" focusable="false">
        {passes.map((pass, p) => (
          <g key={p}>
            {copies.map((k) => (
              <g key={k} transform={`translate(${k * spec.tile} 0)`}>
                {pass}
              </g>
            ))}
          </g>
        ))}
      </svg>
    </div>
  );
}

type Wave = readonly [sharp: boolean, k: number, amp: number, phase: number];
type Pt = readonly [number, number];

export const f1 = (n: number) => n.toFixed(1);
const join = (pts: readonly Pt[]) => pts.map(([x, y]) => `${f1(x)} ${f1(y)}`).join(' L');

export function ridge(tile: number, base: number, waves: readonly Wave[], step = 6): Pt[] {
  const from = -tile * 0.25;
  const n = Math.ceil((tile * 1.5) / step);
  const pts: Pt[] = [];
  for (let i = 0; i <= n; i += 1) {
    const x = from + (i * tile * 1.5) / n;
    let h = 0;
    for (const [sharp, k, amp, ph] of waves) {
      const th = (Math.PI * k * x) / tile + ph;
      h += sharp ? amp * (1 - Math.abs(Math.sin(th))) : amp * Math.sin(2 * th);
    }
    pts.push([x, base - h]);
  }
  return pts;
}

const within = (pts: readonly Pt[], tile: number) => pts.filter(([x]) => x >= -8 && x <= tile + 8);

export function bodyPath(all: readonly Pt[], tile: number, bottom: number) {
  const pts = within(all, tile);
  return `M${f1(pts[0][0])} ${bottom} L${join(pts)} L${f1(pts[pts.length - 1][0])} ${bottom} Z`;
}

function capPath(all: readonly Pt[], tile: number, line: (x: number) => number) {
  const pts = within(all, tile);
  const lower = pts.map(([x, y]) => [x, Math.max(y, line(x))] as const).reverse();
  return `M${join(pts)} L${join(lower)} Z`;
}

// Shade the sun-away (right) face of every prominent peak whose summit is in [0, tile).
function facetPath(pts: readonly Pt[], tile: number, bottom: number, minProm: number, spread: number) {
  const out: string[] = [];
  const walk = (i: number, dir: 1 | -1) => {
    let j = i;
    let low = i;
    while (j + dir > 0 && j + dir < pts.length - 1) {
      j += dir;
      if (pts[j][1] > pts[low][1]) low = j;
      else if (pts[j][1] < pts[low][1] - 4) break;
    }
    return low;
  };
  for (let i = 1; i < pts.length - 1; i += 1) {
    const [x, y] = pts[i];
    if (x < 0 || x >= tile || !(y < pts[i - 1][1] && y <= pts[i + 1][1])) continue;
    const right = walk(i, 1);
    const left = walk(i, -1);
    if (Math.min(pts[right][1], pts[left][1]) - y < minProm) continue;
    const vx = pts[right][0];
    out.push(`M${join(pts.slice(i, right + 1))} L${f1(vx)} ${bottom} L${f1(x + (vx - x) * spread)} ${bottom} Z`);
  }
  return out.join(' ');
}

const periodic = (tile: number, terms: ReadonlyArray<readonly [number, number, number]>) => (x: number) =>
  terms.reduce((sum, [k, amp, ph]) => sum + amp * Math.sin((2 * Math.PI * k * x) / tile + ph), 0);

const FAR = (() => {
  const { tile, height } = LAYERS.far;
  const pts = ridge(tile, 118, [[true, 5, 52, 0.4], [true, 9, 22, 1.3], [true, 17, 8, 2.1], [false, 2, 12, 0.7]]);
  const snow = periodic(tile, [[23, 4, 0.3], [41, 2.5, 1.1]]);
  return {
    body: bodyPath(pts, tile, height),
    snow: capPath(pts, tile, (x) => 60 + snow(x)),
    shade: facetPath(pts, tile, height, 14, 0.28),
  };
})();

const NEAR = (() => {
  const { tile, height } = LAYERS.near;
  const pts = ridge(tile, 84, [[true, 3, 30, 0.9], [true, 7, 14, 2.2], [true, 13, 5, 0.5], [false, 1, 10, 1.7]]);
  const snow = periodic(tile, [[19, 3, 0.8], [37, 2, 2.4]]);
  return {
    body: bodyPath(pts, tile, height),
    snow: capPath(pts, tile, (x) => 30 + snow(x)),
    shade: facetPath(pts, tile, height, 10, 0.34),
  };
})();

const HILLS = (() => {
  const { tile, height } = LAYERS.hills;
  const back = ridge(tile, 36, [[false, 2, 8, 0.2], [false, 5, 6, 1.4], [false, 11, 3, 2.6], [true, 4, 6, 0.8]]);
  const front = ridge(tile, 54, [[false, 3, 6, 2.1], [false, 7, 4, 0.4], [true, 9, 4, 1.9]]);
  return { back: bodyPath(back, tile, height), front: bodyPath(front, tile, height) };
})();

type Puff = readonly [cx: number, cy: number, rx: number, ry: number];

// Flat-bottomed fair-weather cumulus: a base slab with 3-5 domes on top.
const CLOUDS = (() => {
  const rand = mulberry32(11);
  const { tile } = LAYERS.clouds;
  const n = 7;
  return Array.from({ length: n }, (_, i) => {
    const w = 44 + rand() * 76;
    const cx = (i + 0.2 + rand() * 0.6) * (tile / n);
    const base = 62 + rand() * 24;
    const domes = 3 + Math.floor(rand() * 3);
    const puffs: Puff[] = [[cx, base - 3, w / 2, 4.5]];
    for (let j = 0; j < domes; j++) {
      const t = (j + 0.5) / domes;
      const rx = w * (0.12 + 0.09 * Math.sin(Math.PI * t)) * (0.85 + rand() * 0.3);
      const ry = rx * (0.8 + rand() * 0.25);
      puffs.push([cx - w / 2 + w * t + (rand() - 0.5) * 6, base - ry, rx, ry]);
    }
    return puffs;
  });
})();

const STREAKS = (() => {
  const rand = mulberry32(23);
  const { tile } = LAYERS.clouds;
  return Array.from({ length: 4 }, (_, i) => ({
    cx: (i + rand()) * (tile / 4),
    cy: 12 + rand() * 18,
    rx: 60 + rand() * 80,
    ry: 2 + rand() * 2.5,
  }));
})();

const cloudShapes = (dx: number, dy: number) =>
  CLOUDS.map((puffs, i) => (
    <g key={i} filter="url(#ro-cloud)">
      {puffs.map(([x, y, rx, ry], j) => (
        <ellipse key={j} cx={f1(x + dx)} cy={f1(y + dy)} rx={f1(rx)} ry={f1(ry)} />
      ))}
    </g>
  ));

export function SceneryDefs() {
  return (
    <>
      <linearGradient id="ro-far" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#8ea5c2" />
        <stop offset="1" stopColor="#b9c9da" />
      </linearGradient>
      <linearGradient id="ro-near" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#7189a8" />
        <stop offset="1" stopColor="#98abc1" />
      </linearGradient>
      <linearGradient id="ro-hills" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#a3b190" />
        <stop offset="1" stopColor="#8d9e7c" />
      </linearGradient>
      <filter id="ro-cloud" x="-15%" y="-35%" width="130%" height="170%">
        <feTurbulence type="fractalNoise" baseFrequency="0.04 0.07" numOctaves="3" seed="5" result="noise" />
        <feDisplacementMap in="SourceGraphic" in2="noise" scale="12" xChannelSelector="R" yChannelSelector="G" result="shape" />
        <feGaussianBlur in="shape" stdDeviation="1" />
      </filter>
      <linearGradient id="ro-cloud-fill" gradientUnits="userSpaceOnUse" x1="0" y1="24" x2="0" y2="90">
        <stop offset="0" stopColor="#ffffff" />
        <stop offset=".55" stopColor="#f5f8fc" />
        <stop offset="1" stopColor="#d3dfec" />
      </linearGradient>
      <filter id="ro-haze" x="-5%" y="-150%" width="110%" height="400%">
        <feGaussianBlur stdDeviation="3" />
      </filter>
    </>
  );
}

export const CloudLayer = memo(function CloudLayer({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <TiledLayer
      name="clouds"
      layerRef={layerRef}
      passes={[
        <g fill="#ffffff" opacity=".5" filter="url(#ro-haze)">
          {STREAKS.map((s, i) => (
            <ellipse key={i} cx={f1(s.cx)} cy={f1(s.cy)} rx={f1(s.rx)} ry={f1(s.ry)} />
          ))}
        </g>,
        <g fill="#a9bbd1" opacity=".5">{cloudShapes(1.5, 3)}</g>,
        <g fill="url(#ro-cloud-fill)" opacity=".97">{cloudShapes(0, 0)}</g>,
      ]}
    />
  );
});

export const MountainLayers = memo(function MountainLayers({
  farRef,
  nearRef,
  hillsRef,
}: {
  farRef: Ref<HTMLDivElement>;
  nearRef: Ref<HTMLDivElement>;
  hillsRef: Ref<HTMLDivElement>;
}) {
  return (
    <>
      <TiledLayer
        name="far"
        layerRef={farRef}
        passes={[
          <path d={FAR.body} fill="url(#ro-far)" />,
          <path d={FAR.snow} fill="#f6f9fc" />,
          <path d={FAR.shade} fill="#34507a" opacity=".2" />,
        ]}
      />
      <TiledLayer
        name="near"
        layerRef={nearRef}
        passes={[
          <path d={NEAR.body} fill="url(#ro-near)" />,
          <path d={NEAR.snow} fill="#eef3f8" opacity=".9" />,
          <path d={NEAR.shade} fill="#243c5e" opacity=".22" />,
        ]}
      />
      <TiledLayer
        name="hills"
        layerRef={hillsRef}
        passes={[
          <path d={HILLS.back} fill="url(#ro-hills)" />,
          <path d={HILLS.front} fill="#879a74" opacity=".75" />,
        ]}
      />
    </>
  );
});
