import { memo, type Ref } from 'react';
import { mulberry32 } from './runningOverlayMotion';
import { LAYERS, TiledLayer, bodyPath, f1, ridge } from './RunningOverlayScenery';

// Mid-distance and road-level parallax strips for the RunningOverlay scene.
const MID = LAYERS.mid.tile;
const VERGE = LAYERS.verge.tile;
const MARKS = LAYERS.marks.tile;
const FORE = LAYERS.fore.tile;
const GROUND = 66; // local y of the midground field edge

const WAREHOUSES = [
  { x: 170, w: 150, h: 26, wall: '#e3ded4', roof: '#8f99a4' },
  { x: 830, w: 112, h: 20, wall: '#d6dce3', roof: '#7f8a97' },
];

type Lobe = readonly [x: number, y: number, r: number];

// Irregular broadleaf canopy: a core lobe ringed by jittered lobes, flattened underneath.
function canopy(x: number, base: number, h: number, rand: () => number) {
  const cy = base - h * 0.62;
  const rx = h * (0.27 + rand() * 0.1);
  const ry = h * 0.34;
  const unit = Math.min(rx, ry);
  const lobes: Lobe[] = [[x, cy, unit * 0.8]];
  const n = 7;
  for (let k = 0; k < n; k++) {
    const a = ((k + rand() * 0.6) / n) * Math.PI * 2;
    const d = 0.55 + rand() * 0.25;
    const sy = Math.sin(a) > 0 ? 0.55 : 1;
    lobes.push([x + Math.cos(a) * rx * d, cy + Math.sin(a) * ry * d * sy, unit * (0.42 + rand() * 0.18)]);
  }
  return { lobes, lit: lobes.filter(([lx, ly]) => lx <= x + 0.5 && ly <= cy + 0.5) };
}

const TREES = (() => {
  const rand = mulberry32(21);
  const out: Array<{ x: number; base: number; h: number; conifer: boolean; tone: number }> = [];
  while (out.length < 30) {
    const x = rand() * MID;
    if (WAREHOUSES.some((w) => x > w.x - 8 && x < w.x + w.w + 8) && rand() < 0.85) continue;
    out.push({ x, base: GROUND + 1 + rand() * 4, h: 14 + rand() * 20, conifer: rand() < 0.35, tone: rand() });
  }
  return out
    .sort((a, b) => a.base - b.base)
    .map((t, i) => ({ ...t, ...canopy(t.x, t.base, t.h, mulberry32(300 + i)) }));
})();

// [shadow, body, sunlit] per tree; slightly desaturated for distance.
const TREE_PALETTES = [
  ['#3d5a36', '#557548', '#86a36a'],
  ['#41603b', '#5d7d4d', '#8fab71'],
  ['#4b6639', '#678453', '#9ab377'],
  ['#3a5739', '#50704c', '#7f9e6d'],
] as const;
const POLES = Array.from({ length: 6 }, (_, i) => 60 + i * 220);
const HEDGE = bodyPath(ridge(MID, GROUND, [[false, 31, 1.6, 0], [false, 57, 1.1, 1]], 4), MID, LAYERS.mid.height);
const GRASS = bodyPath(ridge(VERGE, 52, [[false, 44, 0.8, 0], [false, 97, 0.5, 1]], 4), VERGE, LAYERS.verge.height);

function Tree({ x, base, h, conifer, tone, lobes, lit }: (typeof TREES)[number]) {
  const [dark, body, light] = TREE_PALETTES[Math.floor(tone * TREE_PALETTES.length)];
  const shadow = <ellipse cx={f1(x + h * 0.12)} cy={f1(base - 0.2)} rx={f1(h * 0.3)} ry="1.1" fill="#2f4428" opacity=".24" />;
  if (conifer) {
    const top = base - h;
    const span = h * 0.9;
    const w = h * 0.46;
    return (
      <g>
        {shadow}
        <rect x={f1(x - 0.8)} y={f1(base - h * 0.14)} width="1.6" height={f1(h * 0.14)} fill="#4f3f31" />
        {[0, 1, 2, 3].map((i) => {
          const apex = top + span * 0.2 * i;
          const foot = apex + span * 0.4;
          const half = (w / 2) * (0.42 + 0.58 * (i / 3));
          const tip = `M${f1(x)} ${f1(apex)} L${f1(x + half)} ${f1(foot)}`;
          return (
            <g key={i}>
              <path d={`${tip} Q${f1(x)} ${f1(foot - 1.6)} ${f1(x - half)} ${f1(foot)} Z`} fill={body} />
              <path d={`${tip} Q${f1(x + half * 0.5)} ${f1(foot - 1.3)} ${f1(x)} ${f1(foot - 1.6)} Z`} fill={dark} opacity=".7" />
              <path d={`M${f1(x)} ${f1(apex + 0.8)} L${f1(x - half * 0.7)} ${f1(foot - 0.9)}`} stroke={light} strokeWidth=".7" opacity=".6" />
            </g>
          );
        })}
      </g>
    );
  }
  return (
    <g>
      {shadow}
      <path
        d={`M${f1(x - 1.1)} ${f1(base)} L${f1(x - 0.55)} ${f1(base - h * 0.55)} L${f1(x + 0.55)} ${f1(base - h * 0.55)} L${f1(x + 1.1)} ${f1(base)} Z`}
        fill="#5b4a3a"
      />
      <g fill={dark}>
        {lobes.map(([lx, ly, r], j) => (
          <circle key={j} cx={f1(lx + r * 0.12)} cy={f1(ly + r * 0.16)} r={f1(r)} />
        ))}
      </g>
      <g fill={body}>
        {lobes.map(([lx, ly, r], j) => (
          <circle key={j} cx={f1(lx - r * 0.12)} cy={f1(ly - r * 0.14)} r={f1(r * 0.86)} />
        ))}
      </g>
      <g fill={light} opacity=".55">
        {lit.map(([lx, ly, r], j) => (
          <circle key={j} cx={f1(lx - r * 0.3)} cy={f1(ly - r * 0.32)} r={f1(r * 0.5)} />
        ))}
      </g>
    </g>
  );
}

export const MidgroundLayer = memo(function MidgroundLayer({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <TiledLayer
      name="mid"
      layerRef={layerRef}
      passes={[
        <g>
          <path d={HEDGE} fill="#809a63" />
          <rect x="-8" y={GROUND + 3} width={MID + 16} height={LAYERS.mid.height - GROUND} fill="#9fb47c" />
          <rect x="-8" y={GROUND + 12} width={MID + 16} height="14" fill="#93aa70" />
        </g>,
        <g>
          {WAREHOUSES.map((w) => (
            <g key={w.x}>
              <rect x={w.x} y={GROUND - w.h} width={w.w} height={w.h + 2} fill={w.wall} />
              <rect x={w.x - 2} y={GROUND - w.h - 2.5} width={w.w + 4} height="3" fill={w.roof} />
              <rect x={w.x} y={GROUND - w.h + 3} width={w.w} height="1.6" fill="#003DA5" opacity=".35" />
              {Array.from({ length: Math.floor(w.w / 18) }, (_, i) => (
                <rect key={i} x={w.x + 6 + i * 18} y={GROUND - 9} width="7" height="9" fill="#6b7684" />
              ))}
            </g>
          ))}
        </g>,
        <g>
          {TREES.map((t, i) => (
            <Tree key={i} {...t} />
          ))}
        </g>,
        <g>
          {POLES.map((x) => (
            <g key={x}>
              <rect x={x - 1} y="8" width="2" height={GROUND - 6} fill="#6f5d4b" />
              <rect x={x - 7} y="12" width="14" height="1.6" fill="#5f4f40" />
              <path
                d={`M${x - 6} 12.6 Q${x + 104} 27 ${x + 214} 12.6 M${x + 6} 12.6 Q${x + 116} 27 ${x + 226} 12.6`}
                fill="none"
                stroke="#3f4854"
                strokeOpacity=".55"
                strokeWidth=".6"
              />
            </g>
          ))}
        </g>,
      ]}
    />
  );
});

const SHRUBS = (() => {
  const rand = mulberry32(33);
  return Array.from({ length: 16 }, () => ({ x: rand() * VERGE, w: 10 + rand() * 14, h: 5 + rand() * 7, dark: rand() < 0.5 }));
})();

export const VergeLayer = memo(function VergeLayer({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <TiledLayer
      name="verge"
      layerRef={layerRef}
      passes={[
        <g>
          <path d={GRASS} fill="#89a363" />
          <rect x="-8" y="62" width={VERGE + 16} height="8" fill="#7a9459" />
          {SHRUBS.map((s, i) => (
            <ellipse key={i} cx={f1(s.x)} cy="53" rx={f1(s.w / 2)} ry={f1(s.h)} fill={s.dark ? '#5f7c45' : '#6f8d51'} />
          ))}
        </g>,
        <g>
          <rect x="299" y="0" width="2" height="62" fill="#9aa3ad" />
          <path d="M300 2.5 Q306 0 316 1.6" fill="none" stroke="#9aa3ad" strokeWidth="1.4" />
          <rect x="312.5" y="0.6" width="8" height="2.4" rx="1" fill="#5f6875" />
          <rect x="919.2" y="24" width="1.6" height="38" fill="#8b95a1" />
          <rect x="913" y="20" width="14" height="17" rx="1" fill="#ffffff" stroke="#1f2937" strokeWidth=".6" />
          <rect x="915.5" y="22.6" width="9" height=".9" fill="#1f2937" opacity=".7" />
          <rect x="915.5" y="24.6" width="9" height=".9" fill="#1f2937" opacity=".7" />
          <text x="920" y="34.2" textAnchor="middle" fontSize="8.4" fontWeight="700" fill="#111827" fontFamily="Arial, Helvetica, sans-serif">
            55
          </text>
          {Array.from({ length: Math.round(VERGE / 44) }, (_, i) => (
            <rect key={i} x={21 + i * 44} y="50" width="2.2" height="12" fill="#7d8794" />
          ))}
          <rect x="-8" y="48.4" width={VERGE + 16} height="4.2" fill="#cdd4db" />
          <rect x="-8" y="49" width={VERGE + 16} height=".8" fill="#f3f5f8" />
          <rect x="-8" y="52" width={VERGE + 16} height=".7" fill="#949eaa" />
        </g>,
      ]}
    />
  );
});

const SEAMS = (() => {
  const rand = mulberry32(45);
  return Array.from({ length: 12 }, () => {
    const lane = rand() < 0.5 ? 5 + rand() * 15 : 28 + rand() * 17;
    return { x: rand() * MARKS, y: lane, len: 18 + rand() * 60, wig: (rand() - 0.5) * 3 };
  });
})();

const PATCHES = (() => {
  const rand = mulberry32(52);
  return Array.from({ length: 4 }, () => ({ x: rand() * MARKS, y: 6 + rand() * 38, w: 26 + rand() * 50, h: 3 + rand() * 5 }));
})();

export const MarkingsLayer = memo(function MarkingsLayer({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <TiledLayer
      name="marks"
      layerRef={layerRef}
      passes={[
        <g>
          {PATCHES.map((p, i) => (
            <rect key={i} x={f1(p.x)} y={f1(p.y)} width={f1(p.w)} height={f1(p.h)} rx="2" fill="#667080" opacity=".28" />
          ))}
          {SEAMS.map((s, i) => (
            <path
              key={i}
              d={`M${f1(s.x)} ${f1(s.y)} q${f1(s.len / 2)} ${f1(s.wig)} ${f1(s.len)} 0`}
              fill="none"
              stroke="#343b45"
              strokeOpacity=".45"
              strokeWidth=".8"
            />
          ))}
        </g>,
        <g fill="#f4f6f8" opacity=".92">
          <rect x="0" y="23" width="70" height="2" />
          <rect x="280" y="23" width="70" height="2" />
        </g>,
      ]}
    />
  );
});

const PEBBLES = (() => {
  const rand = mulberry32(64);
  const tones = ['#7d8185', '#a3a7ab', '#6e7276', '#b8b2a6'];
  return Array.from({ length: 46 }, () => ({
    x: rand() * FORE,
    y: 8.5 + rand() * 5.5,
    rx: 0.7 + rand() * 1.5,
    ry: 0.5 + rand() * 0.8,
    fill: tones[Math.floor(rand() * tones.length)],
  }));
})();

const TUFTS = (() => {
  const rand = mulberry32(77);
  const tones = ['#5f7f42', '#6d8c4c', '#7f9d59', '#557539'];
  return Array.from({ length: 30 }, () => {
    const x = rand() * FORE;
    const base = 18 + rand() * 13;
    const blades = Array.from({ length: 4 + Math.floor(rand() * 4) }, () => {
      const dx = (rand() - 0.5) * 9;
      const h = 4 + rand() * 7;
      return `M${f1(x)} ${f1(base)} q${f1(dx / 2)} ${f1(-h / 2)} ${f1(dx)} ${f1(-h)}`;
    });
    return { d: blades.join(' '), stroke: tones[Math.floor(rand() * tones.length)], flower: rand() < 0.2 ? { x, y: base - 9 } : null };
  });
})();

export const ForegroundLayer = memo(function ForegroundLayer({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <TiledLayer
      name="fore"
      layerRef={layerRef}
      passes={[
        <g>
          {PEBBLES.map((p, i) => (
            <ellipse key={i} cx={f1(p.x)} cy={f1(p.y)} rx={f1(p.rx)} ry={f1(p.ry)} fill={p.fill} />
          ))}
        </g>,
        <g fill="none" strokeWidth="1.1" strokeLinecap="round">
          {TUFTS.map((t, i) => (
            <g key={i}>
              <path d={t.d} stroke={t.stroke} />
              {t.flower && <circle cx={f1(t.flower.x)} cy={f1(t.flower.y)} r="1.1" fill="#f2d46b" stroke="none" />}
            </g>
          ))}
        </g>,
      ]}
    />
  );
});
