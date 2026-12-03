import { memo, type Ref } from 'react';
import { f1, px } from './RunningOverlayScenery';
import { isAcmeMode } from '../utils/brandMode';

// Non-repeating world pieces (scroll 1:1 with the road). Coordinates are
// scene pixels with the camera at 0; the truck parks against DOCK_FACE.
export const DOCK_FACE = 226;
export const YARD_END = 880;
const BACK = { x: -60, y: 60, w: 960, h: 252 };
const FRONT = { x: 220, y: 180, w: 110, h: 120 };
export const WORLD_BACK_END = BACK.x + BACK.w;
export const WORLD_FRONT_END = FRONT.x + FRONT.w;

const LOGO = '/acme-logo.png';
const ACME_LOGO = '/acme-logo.svg';
const JOINTS = [-12, 36, 84, 132, 180];
const FENCE_POSTS = Array.from({ length: 18 }, (_, i) => 238 + i * 36);
const SHRUBS: ReadonlyArray<readonly [number, number, number, string]> = [
  [-6, 11, 8, '#5f7c45'],
  [12, 9, 7, '#6f8d51'],
  [44, 12, 8.5, '#5f7c45'],
  [66, 9, 6.5, '#6f8d51'],
  [158, 12, 8, '#5f7c45'],
  [182, 10, 7.5, '#6f8d51'],
];
// [dx * rx, dy * ry, r * ry]; the first three lobes form the sunlit crown.
const SHRUB_LOBES = [
  [-0.25, -0.45, 0.58],
  [0.2, -0.5, 0.6],
  [-0.62, -0.1, 0.5],
  [0.6, -0.12, 0.5],
  [0, -0.05, 0.62],
] as const;

export function DockDefs() {
  return (
    <>
      <linearGradient id="ro-wall" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#f1ede6" />
        <stop offset="1" stopColor="#dbd5ca" />
      </linearGradient>
      <linearGradient id="ro-window" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#8a9bb1" />
        <stop offset="1" stopColor="#4d5e74" />
      </linearGradient>
      <linearGradient id="ro-asphalt" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#5b6470" />
        <stop offset="1" stopColor="#4a525e" />
      </linearGradient>
      <linearGradient id="ro-yard-fade" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0" stopColor="#535c68" />
        <stop offset="1" stopColor="#535c68" stopOpacity="0" />
      </linearGradient>
      <pattern id="ro-mesh" width="4" height="4" patternUnits="userSpaceOnUse">
        <path d="M0 4 L4 0 M0 0 L4 4" stroke="#6b7480" strokeWidth=".35" />
      </pattern>
      <radialGradient id="ro-glow-red">
        <stop offset="0" stopColor="#ff5a4f" stopOpacity=".85" />
        <stop offset=".35" stopColor="#ff5a4f" stopOpacity=".35" />
        <stop offset="1" stopColor="#ff5a4f" stopOpacity="0" />
      </radialGradient>
      <radialGradient id="ro-glow-green">
        <stop offset="0" stopColor="#4dff9a" stopOpacity=".8" />
        <stop offset=".35" stopColor="#4dff9a" stopOpacity=".32" />
        <stop offset="1" stopColor="#4dff9a" stopOpacity="0" />
      </radialGradient>
    </>
  );
}

export const WorldBack = memo(function WorldBack({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  const acme = isAcmeMode();
  return (
    <div
      ref={layerRef}
      className="run-overlay-layer run-overlay-world-back"
      style={{ left: px(BACK.x), top: px(BACK.y), width: px(BACK.w), height: px(BACK.h) }}
    >
      <svg viewBox={`${BACK.x} ${BACK.y} ${BACK.w} ${BACK.h}`} aria-hidden="true" focusable="false">
        <rect x={DOCK_FACE} y="232" width={YARD_END - DOCK_FACE} height="26" fill="#89a363" />
        <rect x={DOCK_FACE} y="250" width={YARD_END - DOCK_FACE} height="8" fill="#7a9459" />
        <rect x={DOCK_FACE} y="227" width={YARD_END - DOCK_FACE - 20} height="24" fill="url(#ro-mesh)" opacity=".55" />
        <rect x={DOCK_FACE} y="226.4" width={YARD_END - DOCK_FACE - 20} height="1.3" fill="#9aa3ac" />
        {FENCE_POSTS.map((x) => (
          <rect key={x} x={x} y="226" width="1.4" height="26" fill="#8b939c" />
        ))}

        <rect x={DOCK_FACE} y="257" width={YARD_END - 24 - DOCK_FACE} height="49" fill="url(#ro-asphalt)" />
        <rect x={YARD_END - 24} y="257" width="24" height="49" fill="url(#ro-yard-fade)" />
        <rect x={DOCK_FACE} y="257" width="190" height="49" fill="#a3a9b0" />
        <g stroke="#8a9098" strokeWidth=".8">
          <line x1="274" y1="257" x2="274" y2="306" />
          <line x1="322" y1="257" x2="322" y2="306" />
          <line x1="370" y1="257" x2="370" y2="306" />
          <line x1={DOCK_FACE} y1="281" x2="416" y2="281" />
        </g>
        <rect x="416" y="257" width="2" height="49" fill="#7f868f" />
        <g fill="#363c45" opacity=".3">
          <ellipse cx="512" cy="292.5" rx="15" ry="2" />
          <ellipse cx="664" cy="288.5" rx="10" ry="1.6" />
          <ellipse cx="792" cy="295" rx="12" ry="1.8" />
        </g>
        <path d="M418 276.5 H856 M418 291 H856" stroke="#3d434c" strokeWidth=".7" opacity=".35" />

        <rect x="8" y="71" width="36" height="12" fill="#c9ced6" />
        <rect x="12" y="67.5" width="28" height="4" fill="#b3bac4" />
        <rect x="126" y="74" width="24" height="9" fill="#c9ced6" />
        <rect x={BACK.x} y="82" width={DOCK_FACE - BACK.x} height="224" fill="url(#ro-wall)" />
        <rect x={BACK.x} y="82" width={DOCK_FACE - BACK.x} height="5" fill="#b8b1a5" />
        <g stroke="#cdc6b9" strokeWidth=".8">
          {JOINTS.map((x) => (
            <line key={x} x1={x} y1="87" x2={x} y2="300" />
          ))}
        </g>
        <rect x={BACK.x} y="94" width={DOCK_FACE - BACK.x} height="12" fill="#003DA5" />
        <rect x={BACK.x} y="106" width={DOCK_FACE - BACK.x} height="2" fill="#E4002B" />
        {[0, 1, 2, 3].map((i) => (
          <rect key={i} x={-52 + i * 36} y="124" width="28" height="12" fill="url(#ro-window)" stroke="#9aa3ad" strokeWidth=".8" />
        ))}
        {acme ? (
          <image href={ACME_LOGO} x="92" y="132" width="114" height="27.6" />
        ) : (
          <image href={LOGO} x="120" y="116" width="80" height="59.3" style={{ mixBlendMode: 'multiply' }} />
        )}

        <rect x="20" y="202" width="130" height="24" fill="#003DA5" />
        <rect x="23" y="205" width="124" height="18" fill="none" stroke="#ffffff" strokeOpacity=".35" strokeWidth=".8" />
        <text className="run-overlay-dock-sign" x="85" y="217.4" textAnchor="middle">
          DISTRIBUTION CENTER
        </text>

        <rect x="-40" y="258" width="28" height="3" fill="#8b949f" />
        <rect x="-36" y="262" width="20" height="40" fill="#b9c0c9" stroke="#8b949f" strokeWidth=".8" />
        <rect x="-31" y="268" width="10" height="9" fill="#5b6b80" />
        <circle cx="-19.5" cy="284" r="1" fill="#6b7280" />
        <rect x="213.5" y="87" width="3.4" height="216" fill="#c2bcb0" />
        <rect x="219" y="82" width="7" height="224" fill="#0f172a" opacity=".05" />
        <rect x={BACK.x} y="300" width={DOCK_FACE - BACK.x} height="6" fill="#cfd3d6" />
        {SHRUBS.map(([x, rx, ry, fill]) => (
          <g key={x}>
            <g fill="#48633a">
              {SHRUB_LOBES.map(([dx, dy, r], j) => (
                <circle key={j} cx={f1(x + dx * rx + 0.6)} cy={f1(300 + dy * ry + 0.8)} r={f1(r * ry)} />
              ))}
            </g>
            <g fill={fill}>
              {SHRUB_LOBES.map(([dx, dy, r], j) => (
                <circle key={j} cx={f1(x + dx * rx - 0.3)} cy={f1(300 + dy * ry - 0.4)} r={f1(r * ry * 0.86)} />
              ))}
            </g>
            <g fill="#9bb77a" opacity=".5">
              {SHRUB_LOBES.slice(0, 3).map(([dx, dy, r], j) => (
                <circle key={j} cx={f1(x + dx * rx - r * ry * 0.3)} cy={f1(300 + dy * ry - r * ry * 0.35)} r={f1(r * ry * 0.42)} />
              ))}
            </g>
          </g>
        ))}

        <g className="run-overlay-dock-light">
          <rect x="203.5" y="194.5" width="9" height="24" rx="2" fill="#1f2937" />
          <circle className="run-overlay-dock-lamp-glow run-overlay-dock-lamp-red-glow" cx="208" cy="201" r="10" fill="url(#ro-glow-red)" />
          <circle className="run-overlay-dock-lamp run-overlay-dock-lamp-red" cx="208" cy="201" r="2.8" />
          <circle className="run-overlay-dock-lamp-glow run-overlay-dock-lamp-green-glow" cx="208" cy="212" r="10" fill="url(#ro-glow-green)" />
          <circle className="run-overlay-dock-lamp run-overlay-dock-lamp-green" cx="208" cy="212" r="2.8" />
        </g>

        <rect x={DOCK_FACE} y="266" width="6.5" height="10" rx="1" fill="#16191e" />
        <path d={`M${DOCK_FACE} 141.5 L292 145.5 L292 149 L${DOCK_FACE} 149 Z`} fill="#6b7280" />
        <path d={`M${DOCK_FACE} 141.5 L292 145.5`} stroke="#aab3bd" strokeWidth=".9" />
        <path d={`M${DOCK_FACE} 170 L268 149`} stroke="#6b7280" strokeWidth="1.6" />
        <path d="M233 149 V151 M259 149 V151" stroke="#4b5563" strokeWidth=".8" />
        <rect x="226.5" y="151" width="41" height="15" rx="1.5" fill="#ffffff" stroke="#003DA5" strokeWidth="1.2" />
        <text className="run-overlay-dock-number" x="247" y="161.4" textAnchor="middle">
          DOCK 08
        </text>
      </svg>
    </div>
  );
});

export const WorldFront = memo(function WorldFront({ layerRef }: { layerRef: Ref<HTMLDivElement> }) {
  return (
    <div
      ref={layerRef}
      className="run-overlay-layer run-overlay-world-front"
      style={{ left: px(FRONT.x), top: px(FRONT.y), width: px(FRONT.w), height: px(FRONT.h) }}
    >
      <svg viewBox={`${FRONT.x} ${FRONT.y} ${FRONT.w} ${FRONT.h}`} aria-hidden="true" focusable="false">
        <g className="run-overlay-dock-shelter">
          <path d="M226 185 H245 Q247.5 185 247.5 187.5 V264 Q247.5 266.5 245 266.5 H226 Z" fill="#1d2533" />
          <rect x="226" y="185" width="21.5" height="9" fill="#28313f" />
          <g stroke="#0f1520" strokeOpacity=".7" strokeWidth=".7">
            <line x1="231" y1="195" x2="231" y2="264" />
            <line x1="235.5" y1="195" x2="235.5" y2="264" />
          </g>
          <rect x="240.5" y="195" width="2.6" height="69" fill="#f2c230" />
          <rect x="226" y="185" width="1.6" height="81.5" fill="#0f141d" />
        </g>
        <rect x="226" y="290.5" width="24" height="5.5" rx="1" fill="#f2c230" />
        <path d="M231 290.5 l-3 5.5 M237 290.5 l-3 5.5 M243 290.5 l-3 5.5 M249 290.5 l-3 5.5" stroke="#1f2937" strokeWidth="1.6" />
        <g className="run-overlay-chock">
          <path d="M311.2 296 V287.4 Q311.2 286.6 312.1 286.8 L321 296 Z" fill="#f2c230" stroke="#9a7414" strokeWidth=".5" />
          <path d="M312.6 289.4 L318 294.8" stroke="#9a7414" strokeWidth=".5" opacity=".6" />
        </g>
      </svg>
    </div>
  );
});
