// Pure helpers for the RunningOverlay scene engine. All distances are in
// design pixels (scene is authored at 860 x 330 and scaled by --s).

export const SCENE_W = 860;
export const SCENE_H = 330;

export const CRUISE_SPEED = 200; // design px / s
export const ACCEL_TIME = 4.6; // s to reach cruise
export const DEPART_DELAY = 0.75; // s between green light and wheels turning
export const CAMERA_LEAD = 0.75; // s of look-ahead
export const CAMERA_SLACK = 26; // px the truck may roll before the camera reacts
export const CAMERA_SOFTNESS = 100; // px blend of the camera ramp

export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

export function smoothstep(edge0: number, edge1: number, x: number) {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

export function smootherstep(x: number) {
  const t = clamp(x, 0, 1);
  return t * t * t * (t * (t * 6 - 15) + 10);
}

// C1-continuous ramp: 0 for u <= 0, quadratic blend, then linear (u - k).
export function softRamp(u: number, k: number) {
  if (u <= 0) return 0;
  if (u < 2 * k) return (u * u) / (4 * k);
  return u - k;
}

export const positiveMod = (a: number, n: number) => ((a % n) + n) % n;

export function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function cruiseVelocity(sinceDeparture: number) {
  return CRUISE_SPEED * smootherstep((sinceDeparture - DEPART_DELAY) / ACCEL_TIME);
}

export function cameraFor(x: number, v: number) {
  return softRamp(x + CAMERA_LEAD * v - CAMERA_SLACK, CAMERA_SOFTNESS);
}

export const fmt = (n: number) => (Math.abs(n) < 0.001 ? '0' : n.toFixed(2));
