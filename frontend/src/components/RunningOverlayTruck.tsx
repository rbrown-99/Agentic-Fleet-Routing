import { memo, type Ref } from 'react';
import { isAcmeMode } from '../utils/brandMode';

// Truck art for the RunningOverlay scene. Units: 10 = 1 ft, ground at y=140,
// the rig faces +x. The scene draws it at TRUCK_SCALE px per unit.
export const TRUCK_VIEWBOX = '-20 -10 720 160';
export const TRUCK_SCALE = 0.7;
export const TRUCK_ORIGIN = { x: -20, y: -10, w: 720, h: 160 };
export const WHEEL_R = 17.5;
export const AXLE_Y = 122.5;
export const STACK_TIP = { x: 569.3, y: 5 };
export type WheelKind = 'trailer' | 'drive' | 'steer';
export const WHEELS: ReadonlyArray<{ x: number; kind: WheelKind }> = [
  { x: 56, kind: 'trailer' },
  { x: 97, kind: 'trailer' },
  { x: 466, kind: 'drive' },
  { x: 510, kind: 'drive' },
  { x: 648, kind: 'steer' },
];

const LOGO = '/acme-logo.png';
const ACME_LOGO = '/acme-logo.svg';
const MARK_VIEWBOX = '74 14 2321 1355';
const WORDMARK_VIEWBOX = '8 1452 2476 377';
const CAB_PATH =
  'M578 106 V13 Q578 9 582 9 C601 9.5 614 21 623 37.5 Q625 39.5 626.5 42 L646 69.5 C659 71 677 74.5 688.5 78.5 Q695.5 81 696.5 88.5 L697 104 H668.8 L667.75 114 A21.5 21.5 0 0 0 628.25 114 H626 V106 Z';
const SEAMS = Array.from({ length: 10 }, (_, i) => 48 + i * 48);
const TEN = Array.from({ length: 10 }, (_, i) => i * 36);

function Stop({ o, c, a }: { o: number; c: string; a?: number }) {
  return <stop offset={o} stopColor={c} stopOpacity={a ?? 1} />;
}

export function TruckDefs() {
  return (
    <>
      <linearGradient id="ro-trailer-skin" x1="0" y1="0" x2="0" y2="1">
        <Stop o={0} c="#ffffff" /><Stop o={0.62} c="#f3f5f8" /><Stop o={1} c="#dde3ea" />
      </linearGradient>
      <linearGradient id="ro-trailer-sheen" x1="0" y1="0" x2="1" y2="0">
        <Stop o={0} c="#0f172a" a={0.07} /><Stop o={0.3} c="#ffffff" a={0} />
        <Stop o={0.72} c="#0f172a" a={0.02} /><Stop o={1} c="#0f172a" a={0.08} />
      </linearGradient>
      <linearGradient id="ro-rail" x1="0" y1="0" x2="0" y2="1">
        <Stop o={0} c="#e6eaf0" /><Stop o={0.45} c="#b6bfcb" /><Stop o={1} c="#88939f" />
      </linearGradient>
      <linearGradient id="ro-skirt" x1="0" y1="0" x2="0" y2="1">
        <Stop o={0} c="#d9dfe6" /><Stop o={1} c="#a3adb9" />
      </linearGradient>
      <linearGradient id="ro-reefer" x1="0" y1="0" x2="1" y2="0">
        <Stop o={0} c="#d4dae3" /><Stop o={0.45} c="#f4f6f9" /><Stop o={1} c="#b3bcc8" />
      </linearGradient>
      <linearGradient id="ro-swoosh" x1="0" y1="0" x2="1" y2="0">
        <Stop o={0} c="#002A75" /><Stop o={0.55} c="#003DA5" /><Stop o={1} c="#0072CE" />
      </linearGradient>
      <linearGradient id="ro-cab-paint" gradientUnits="userSpaceOnUse" x1="0" y1="9" x2="0" y2="106">
        <Stop o={0} c="#5b8fe0" /><Stop o={0.14} c="#1f5cc4" /><Stop o={0.42} c="#0a45ad" />
        <Stop o={0.62} c="#003DA5" /><Stop o={0.655} c="#2f69c9" /><Stop o={0.7} c="#00378f" />
        <Stop o={1} c="#001f5c" />
      </linearGradient>
      <linearGradient id="ro-cab-shade" gradientUnits="userSpaceOnUse" x1="578" y1="0" x2="698" y2="0">
        <Stop o={0} c="#00123a" a={0.35} /><Stop o={0.08} c="#00123a" a={0} />
        <Stop o={0.88} c="#00123a" a={0} /><Stop o={1} c="#00123a" a={0.32} />
      </linearGradient>
      <linearGradient id="ro-glass" x1="0" y1="0" x2="1" y2="1">
        <Stop o={0} c="#45546b" /><Stop o={0.5} c="#1b2536" /><Stop o={1} c="#0c121e" />
      </linearGradient>
      <linearGradient id="ro-chrome" x1="0" y1="0" x2="0" y2="1">
        <Stop o={0} c="#f8fafc" /><Stop o={0.35} c="#ced7e2" /><Stop o={0.52} c="#6b7686" />
        <Stop o={0.72} c="#e6ebf1" /><Stop o={1} c="#8995a5" />
      </linearGradient>
      <linearGradient id="ro-chrome-h" x1="0" y1="0" x2="1" y2="0">
        <Stop o={0} c="#76808f" /><Stop o={0.32} c="#f8fafc" /><Stop o={0.6} c="#b5bfcc" /><Stop o={1} c="#58626f" />
      </linearGradient>
      <linearGradient id="ro-alu" x1="0" y1="0" x2="0" y2="1">
        <Stop o={0} c="#dce3ea" /><Stop o={0.22} c="#ffffff" /><Stop o={0.58} c="#b0bac7" /><Stop o={1} c="#77828f" />
      </linearGradient>
      <radialGradient id="ro-tire" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="17.5">
        <Stop o={0.52} c="#1a1d22" /><Stop o={0.64} c="#2b3037" /><Stop o={0.9} c="#191c21" />
        <Stop o={0.97} c="#31363e" /><Stop o={1} c="#0f1115" />
      </radialGradient>
      <radialGradient id="ro-rim" gradientUnits="userSpaceOnUse" cx="-2.6" cy="-3.2" r="13.5">
        <Stop o={0} c="#ffffff" /><Stop o={0.42} c="#dde4ec" /><Stop o={0.78} c="#9ba6b4" /><Stop o={1} c="#6a7584" />
      </radialGradient>
      <radialGradient id="ro-rim-steel" gradientUnits="userSpaceOnUse" cx="-2.6" cy="-3.2" r="13.5">
        <Stop o={0} c="#f3f5f8" /><Stop o={0.5} c="#c9d0d9" /><Stop o={1} c="#7e8896" />
      </radialGradient>
      <filter id="ro-soft" x="-20%" y="-400%" width="140%" height="900%">
        <feGaussianBlur stdDeviation="2.4" />
      </filter>
      <filter id="ro-soft-sm" x="-50%" y="-300%" width="200%" height="700%">
        <feGaussianBlur stdDeviation="1.3" />
      </filter>
      <filter id="ro-logo-white" colorInterpolationFilters="sRGB">
        <feColorMatrix type="matrix" values="0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 -1 -1 -1 0 3" result="knock" />
        <feComposite in="knock" in2="SourceAlpha" operator="in" />
      </filter>
    </>
  );
}

const svgProps = { viewBox: TRUCK_VIEWBOX, 'aria-hidden': true, focusable: false } as const;

export const TruckShadow = memo(function TruckShadow() {
  return (
    <svg className="run-overlay-truck-art" {...svgProps}>
      <rect x="-8" y="136.5" width="698" height="6" rx="3" fill="#0f172a" opacity=".24" filter="url(#ro-soft)" />
      <rect x="124" y="129" width="286" height="9" fill="#0f172a" opacity=".1" filter="url(#ro-soft)" />
      {WHEELS.map((w) => (
        <ellipse key={w.x} cx={w.x} cy="140" rx="19" ry="2.6" fill="#0b0f16" opacity=".55" filter="url(#ro-soft-sm)" />
      ))}
    </svg>
  );
});

export const TruckBack = memo(function TruckBack() {
  const acme = isAcmeMode();
  return (
    <svg className="run-overlay-truck-art" {...svgProps}>
      <rect x="2" y="96" width="524" height="4.5" fill="#262b33" />
      <rect x="36" y="97" width="82" height="7" fill="#3a414c" />
      <rect x="29.5" y="102" width="4.6" height="32" rx="1" fill="#1b1f25" />
      <rect x="7" y="97" width="3.6" height="21" fill="#4b5563" />
      <rect x="0" y="115.5" width="12.5" height="7" rx="1" fill="#394150" />
      <rect x="0.8" y="117.6" width="11" height="2.4" fill="#e11d48" opacity=".85" />
      <rect x="409.5" y="99" width="5.5" height="26" fill="#6b7482" />
      <rect x="405.5" y="124.5" width="13.5" height="3.8" rx="1" fill="#4b5461" />
      <path d="M415 106 h6 v5" fill="none" stroke="#4b5461" strokeWidth="1.4" strokeLinecap="round" />
      <path d="M128 97.5 H404 V125.5 Q404 128 401.5 128 H130.5 Q128 128 128 125.5 Z" fill="url(#ro-skirt)" />
      <path d="M197 100 V125.4 M266 100 V125.4 M335 100 V125.4" stroke="#7d8795" strokeOpacity=".45" strokeWidth=".6" />
      <rect x="128" y="125.4" width="276" height="2.6" fill="#a7b0bc" />
      <path d="M129 99.2 H403" stroke="#ffffff" strokeWidth="1" opacity=".75" />

      <rect x="0" y="5" width="530" height="83" fill="url(#ro-trailer-skin)" />
      <rect x="0" y="5" width="530" height="83" fill="url(#ro-trailer-sheen)" />
      <g stroke="#0f172a" strokeWidth=".7" opacity=".07">
        {SEAMS.map((x) => (
          <line key={x} x1={x} y1="8.5" x2={x} y2="87.5" />
        ))}
      </g>
      <path d="M5 87.6 V82.6 C160 84 340 77 526 50.5 V87.6 Z" fill="url(#ro-swoosh)" />
      <path d="M5 78.4 C160 79.8 340 72.8 526 45.2" fill="none" stroke="#0072CE" strokeWidth="2.2" />
      {acme ? (
        <image href={ACME_LOGO} x="135" y="16" width="220" height="53" />
      ) : (
        <>
          <svg x="118" y="15" width="98" height="57.2" viewBox={MARK_VIEWBOX}>
            <image href={LOGO} width="2500" height="1853" style={{ mixBlendMode: 'multiply' }} />
          </svg>
          <svg x="228" y="21" width="226" height="34.4" viewBox={WORDMARK_VIEWBOX}>
            <image href={LOGO} width="2500" height="1853" style={{ mixBlendMode: 'multiply' }} />
          </svg>
        </>
      )}
      <rect x="0" y="5" width="530" height="3.4" fill="#d3d9e1" />
      <rect x="0" y="87.5" width="530" height="9.5" fill="url(#ro-rail)" />
      <line x1="7" y1="92" x2="523" y2="92" stroke="#ffffff" strokeWidth="3" />
      <line x1="7" y1="92" x2="523" y2="92" stroke="#d61f3c" strokeWidth="3" strokeDasharray="6 6" />
      <rect x="0" y="5" width="5.5" height="92" fill="#c5ccd6" />
      <rect x="5.5" y="5" width=".9" height="92" fill="#8e98a6" opacity=".55" />
      <rect x="525.5" y="5" width="4.5" height="92" fill="#d0d6de" />
      <rect x="1.2" y="80.5" width="3.2" height="5" rx=".8" fill="#ef4444" />
      <rect x="519.8" y="80.5" width="3.2" height="5" rx=".8" fill="#f59e0b" />

      <rect x="529" y="11" width="24" height="62" rx="3.5" fill="url(#ro-reefer)" />
      <rect x="532" y="16" width="18" height="25" rx="1.5" fill="#465062" />
      <g stroke="#8d97a5" strokeWidth=".8">
        {[20, 24, 28, 32, 36].map((y) => (
          <line key={y} x1="533.5" x2="548.5" y1={y} y2={y} />
        ))}
      </g>
      <rect x="532" y="46" width="18" height="21" rx="1.5" fill="#e7ebf0" stroke="#a9b2be" strokeWidth=".6" />
      <rect x="535" y="50" width="8" height="2.2" fill="#003DA5" />

      <rect x="440" y="101.5" width="182" height="7.5" fill="#1d222a" />
      <rect x="476" y="95.8" width="40" height="5.7" rx="1.2" fill="#111418" />
      <rect x="441" y="104" width="7" height="2.5" fill="#6b7482" />
      <rect x="442.2" y="105" width="4.6" height="30" rx="1" fill="#16191e" />
      <rect x="567" y="6" width="4.6" height="96" rx="1.2" fill="url(#ro-chrome-h)" />
      <rect x="566" y="50" width="6.6" height="32" rx="1.2" fill="url(#ro-chrome-h)" />
      <g fill="#5d6776" opacity=".55">
        {[54, 58, 62, 66, 70, 74, 78].map((y) => (
          <circle key={y} cx="569.3" cy={y} r=".7" />
        ))}
      </g>
      <path d="M567 6 L571.6 4.6 L571.6 8 L567 8.6 Z" fill="#39414d" />
      <path d="M578 58 C566 76 548 82 531 76" fill="none" stroke="#d62828" strokeWidth="1.3" />
      <path d="M578 62 C566 80 548 86 531 80" fill="none" stroke="#1d4ed8" strokeWidth="1.3" />
      <path d="M578 66 C567 83 548 90 531 84" fill="none" stroke="#f2c230" strokeWidth="1.2" strokeDasharray="1.6 1" />
      <rect x="536" y="99" width="50" height="24" rx="11" fill="url(#ro-alu)" />
      <rect x="547" y="98.5" width="3" height="25" fill="#4b5563" opacity=".75" />
      <rect x="572" y="98.5" width="3" height="25" fill="#4b5563" opacity=".75" />
      <path d="M628.25 114 A21.5 21.5 0 0 1 667.75 114 Z" fill="#0b0f16" />
    </svg>
  );
});

export const TruckFront = memo(function TruckFront() {
  const acme = isAcmeMode();
  return (
    <svg className="run-overlay-truck-art" {...svgProps}>
      <g fill="none" stroke="#14171c" strokeWidth="3.4" strokeLinecap="round">
        <path d="M448.5 110.9 A21 21 0 0 1 483.5 110.9" />
        <path d="M492.5 110.9 A21 21 0 0 1 527.5 110.9" />
      </g>
      <path d="M586 104 H623.5 L621.5 121.5 Q621.2 123.5 619 123.5 H588 Q586 123.5 586 121.5 Z" fill="#0a2c69" />
      <rect x="590" y="108.5" width="27" height="3.2" rx=".8" fill="#1b2230" />
      <rect x="590" y="116" width="26" height="3.2" rx=".8" fill="#1b2230" />
      <path d={CAB_PATH} fill="url(#ro-cab-paint)" />
      <path d={CAB_PATH} fill="url(#ro-cab-shade)" />
      <path d="M582 10.6 C601 11.1 612.6 22.2 621.6 38.3" fill="none" stroke="#ffffff" strokeOpacity=".3" strokeWidth="2.4" strokeLinecap="round" />
      <path d="M579.4 14 V104" stroke="#ffffff" strokeOpacity=".14" strokeWidth="1" />
      <path d="M579 38.5 H621.5" stroke="#001a4d" strokeOpacity=".35" strokeWidth=".7" />
      <circle cx="606" cy="13.2" r="1.1" fill="#f59e0b" />
      <circle cx="613.6" cy="19.6" r="1.1" fill="#f59e0b" />
      <path d="M625.4 40.6 L646 69.6" stroke="#172033" strokeWidth="2.6" strokeLinecap="round" />
      <path d="M593.5 45 H622.8 L638.2 66.8 H593.5 Z" fill="url(#ro-glass)" stroke="#07183d" strokeWidth="1" />
      <circle cx="612" cy="53.2" r="3.6" fill="#070b14" opacity=".6" />
      <path d="M603.5 66.8 C604.4 60.4 607.6 58 611.6 58 C615.6 58 618.6 60.6 620.2 66.8 Z" fill="#070b14" opacity=".6" />
      <path d="M596 45 H603.5 L596.8 66.8 H594 V48 Z" fill="#ffffff" opacity=".16" />
      <path d="M607 45 H609.2 L602 66.8 H599.8 Z" fill="#ffffff" opacity=".09" />
      <path d="M589.5 41.5 H624 L643.5 69 V92 Q643.5 97 639.5 99.5 L633.5 104 H589.5 Z" fill="none" stroke="#001a4d" strokeOpacity=".55" strokeWidth=".8" />
      <rect x="595" y="71" width="8" height="2.2" rx="1.1" fill="url(#ro-chrome)" />
      <rect x="582.5" y="46" width="1.8" height="44" rx=".9" fill="url(#ro-chrome-h)" />
      {acme ? (
        <svg x="605" y="76" width="16" height="16" viewBox="0 0 64 64">
          <path d="M32 10L51 50H42L38.2 41.5H25.8L22 50H13L32 10ZM28.6 34.5H35.4L32 26.5L28.6 34.5Z" fill="#ffffff" opacity=".92" />
          <path d="M14 45.5C23.5 42.5 34.5 38 50 27" stroke="#7dd3fc" strokeWidth="4" strokeLinecap="round" />
        </svg>
      ) : (
        <svg x="603" y="77.5" width="24" height="14" viewBox={MARK_VIEWBOX}>
          <image href={LOGO} width="2500" height="1853" filter="url(#ro-logo-white)" />
        </svg>
      )}
      <path d="M646.8 70.3 C648.6 80 649.8 90 651.5 100.8" fill="none" stroke="#001a4d" strokeOpacity=".45" strokeWidth=".8" />
      <path d="M648 70.6 C661 72.2 677 75.6 688 79.4" fill="none" stroke="#ffffff" strokeOpacity=".38" strokeWidth="1" />
      <path d="M653 86.5 C663 87 673 88.4 684 91.2" fill="none" stroke="#ffffff" strokeOpacity=".12" strokeWidth="1.2" />
      <rect x="694.2" y="88" width="3.4" height="13" fill="url(#ro-chrome)" />
      <path d="M671 81.8 C680 82.2 689 83.8 694.8 86.2 L695.4 92.4 C686 92 677.5 91.2 671.6 90 Z" fill="#e8eef5" stroke="#8e98a6" strokeWidth=".6" />
      <ellipse cx="688" cy="88.2" rx="3.4" ry="2.2" fill="#fffbe8" />
      <ellipse cx="680.5" cy="87.2" rx="2.4" ry="1.7" fill="#ffffff" />
      <path d="M673 84.2 C681 84.4 688 85.4 693.6 87.2" fill="none" stroke="#ffffff" strokeWidth=".8" opacity=".9" />
      <rect x="674" y="92.8" width="7" height="2.2" rx="1" fill="#f59e0b" />
      <path d="M668 99.6 H694.5 Q699.6 99.6 699.6 104.5 V112.5 Q699.6 117.2 694.8 117.2 H670.4 Q668 117.2 668 115 Z" fill="url(#ro-chrome)" />
      <rect x="672" y="117" width="24" height="3" fill="#1f2430" />
      <ellipse cx="692.6" cy="108.6" rx="2.4" ry="1.6" fill="#fff7d6" />
      <path d="M667.75 114 A21.5 21.5 0 0 0 628.25 114" fill="none" stroke="#04163f" strokeWidth="1.4" opacity=".7" />
      <path d="M638.5 51 L647 50 M639.5 61.5 L647 62 M684.5 77.8 L686 72.8" stroke="#1d232b" strokeWidth="1.2" />
      <rect x="646.5" y="43" width="6" height="21.5" rx="1.6" fill="#15191f" />
      <rect x="647.6" y="44.5" width="3.8" height="18.5" rx="1" fill="url(#ro-glass)" />
      <ellipse cx="686.4" cy="71.4" rx="2.2" ry="1.6" fill="#15191f" />
    </svg>
  );
});

const wheelProps = { viewBox: '-18 -18 36 36', 'aria-hidden': true, focusable: false } as const;

export function TruckWheel({
  kind,
  spinRef,
  blurRef,
}: {
  kind: WheelKind;
  spinRef: Ref<SVGSVGElement>;
  blurRef: Ref<SVGSVGElement>;
}) {
  const hub = kind === 'steer' ? '#eef2f6' : kind === 'drive' ? '#3a4351' : '#a9b3c0';
  return (
    <>
      <svg className="run-overlay-wheel-part" {...wheelProps}>
        <circle r="17.5" fill="url(#ro-tire)" />
        <circle r="15.6" fill="none" stroke="#3b414a" strokeWidth=".6" opacity=".55" />
        <circle r="9.8" fill={kind === 'trailer' ? 'url(#ro-rim-steel)' : 'url(#ro-rim)'} />
        <circle r="9.8" fill="none" stroke="#4b5563" strokeWidth=".6" />
        <path d="M-13.2 -9.4 A16.2 16.2 0 0 1 3.4 -15.8" fill="none" stroke="#ffffff" strokeOpacity=".16" strokeWidth="1.3" strokeLinecap="round" />
      </svg>
      <svg ref={spinRef} className="run-overlay-wheel-part run-overlay-wheel-spin" {...wheelProps}>
        <g fill="none" stroke="#353b44" strokeWidth="1.1" strokeLinecap="round">
          <path d="M-4.6 -12.7 A13.5 13.5 0 0 1 4.6 -12.7" />
          <path d="M13.2 3 A13.5 13.5 0 0 1 8.7 10.3" />
          <path d="M-8.7 10.3 A13.5 13.5 0 0 1 -13.2 3" />
        </g>
        <g fill="#566172">
          {TEN.map((a) => (
            <ellipse key={a} cx="0" cy="-6.5" rx="1.75" ry="1.1" transform={`rotate(${a})`} />
          ))}
        </g>
        <circle r="4.5" fill="#d5dce5" stroke="#7b8595" strokeWidth=".5" />
        <g fill="#f1f4f8" stroke="#6b7686" strokeWidth=".3">
          {TEN.map((a) => (
            <circle key={a} cx="0" cy="-3.4" r=".62" transform={`rotate(${a + 18})`} />
          ))}
        </g>
        <circle r="2.1" fill={hub} stroke="#5d6776" strokeWidth=".4" />
        <rect x="-.45" y="-9.4" width=".9" height="2" fill="#2d3440" transform="rotate(20)" />
      </svg>
      <svg ref={blurRef} className="run-overlay-wheel-part run-overlay-wheel-blur" {...wheelProps}>
        <circle r="13.5" fill="none" stroke="#353b44" strokeOpacity=".35" strokeWidth="1.1" />
        <circle r="6.5" fill="none" stroke="#5d6878" strokeOpacity=".55" strokeWidth="2.2" />
        <circle r="4.5" fill="#cdd5df" />
        <circle r="3.4" fill="none" stroke="#f1f4f8" strokeOpacity=".7" strokeWidth="1.1" />
        <circle r="2.1" fill={hub} />
      </svg>
    </>
  );
}
