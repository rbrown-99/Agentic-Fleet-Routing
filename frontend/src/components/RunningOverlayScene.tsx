import { memo, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import {
  DEPART_DELAY,
  SCENE_W,
  cameraFor,
  clamp,
  cruiseVelocity,
  fmt,
  positiveMod,
  smoothstep,
} from './runningOverlayMotion';
import { CloudLayer, LAYERS, MountainLayers, SceneryDefs, px, type LayerName, type LayerSpec } from './RunningOverlayScenery';
import { ForegroundLayer, MarkingsLayer, MidgroundLayer, VergeLayer } from './RunningOverlayRoadside';
import { DockDefs, WORLD_BACK_END, WORLD_FRONT_END, WorldBack, WorldFront } from './RunningOverlayDock';
import {
  AXLE_Y,
  STACK_TIP,
  TRUCK_ORIGIN,
  TRUCK_SCALE,
  TruckBack,
  TruckDefs,
  TruckFront,
  TruckShadow,
  TruckWheel,
  WHEELS,
  WHEEL_R,
} from './RunningOverlayTruck';

const PARK_X = 231; // trailer rear when parked against the dock (scene px)
const TRUCK_TOP = 191;
const TRUCK_LEFT = PARK_X + TRUCK_ORIGIN.x * TRUCK_SCALE;
const WHEEL_BOX = 36 * TRUCK_SCALE;
const REDUCED_X = 110;
const PUFF_COUNT = 18;
const PUFF_SIZE = 40;
const TILED: LayerName[] = ['clouds', 'far', 'near', 'hills', 'mid', 'verge', 'marks', 'fore'];
const EXHAUST_X = PARK_X + STACK_TIP.x * TRUCK_SCALE;
const EXHAUST_Y = TRUCK_TOP + (STACK_TIP.y - TRUCK_ORIGIN.y) * TRUCK_SCALE;

interface Puff {
  alive: boolean;
  x: number;
  y: number;
  vx: number;
  vy: number;
  age: number;
  life: number;
  r0: number;
  r1: number;
  alpha: number;
}

interface EngineState {
  x: number;
  v: number;
  accel: number;
  cam: number;
  clock: number;
  t0: number | null;
  pitch: number;
  pitchVel: number;
  bob: number;
  nextPuff: number;
  puffs: Puff[];
}

const newPuff = (): Puff => ({ alive: false, x: 0, y: 0, vx: 0, vy: 0, age: 0, life: 1, r0: 1, r1: 1, alpha: 0 });

type StyleProp = 'transform' | 'opacity' | 'visibility';

export interface RunningOverlaySceneProps {
  moving: boolean;
}

export const RunningOverlayScene = memo(function RunningOverlayScene({ moving }: RunningOverlaySceneProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const movingRef = useRef(moving);
  movingRef.current = moving;
  const scaleRef = useRef(1);
  const drawRef = useRef<(() => void) | null>(null);
  const els = useRef({
    layers: {} as Partial<Record<LayerName, HTMLDivElement | null>>,
    worldBack: null as HTMLDivElement | null,
    worldFront: null as HTMLDivElement | null,
    truck: null as HTMLDivElement | null,
    body: null as HTMLDivElement | null,
    cab: null as HTMLDivElement | null,
    spin: [] as Array<SVGSVGElement | null>,
    blur: [] as Array<SVGSVGElement | null>,
    puffs: [] as Array<HTMLDivElement | null>,
  });

  const refs = useMemo(() => {
    const e = els.current;
    const layer = (k: LayerName) => (el: HTMLDivElement | null) => {
      e.layers[k] = el;
    };
    return {
      layer: Object.fromEntries(TILED.map((k) => [k, layer(k)])) as Record<LayerName, (el: HTMLDivElement | null) => void>,
      worldBack: (el: HTMLDivElement | null) => void (e.worldBack = el),
      worldFront: (el: HTMLDivElement | null) => void (e.worldFront = el),
      truck: (el: HTMLDivElement | null) => void (e.truck = el),
      body: (el: HTMLDivElement | null) => void (e.body = el),
      cab: (el: HTMLDivElement | null) => void (e.cab = el),
      spin: WHEELS.map((_, i) => (el: SVGSVGElement | null) => void (e.spin[i] = el)),
      blur: WHEELS.map((_, i) => (el: SVGSVGElement | null) => void (e.blur[i] = el)),
      puffs: Array.from({ length: PUFF_COUNT }, (_, i) => (el: HTMLDivElement | null) => void (e.puffs[i] = el)),
    };
  }, []);

  useLayoutEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    const apply = () => {
      const s = clamp((root.clientWidth || SCENE_W) / SCENE_W, 0.36, 1);
      scaleRef.current = s;
      root.style.setProperty('--s', s.toFixed(4));
      drawRef.current?.();
    };
    apply();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(apply);
    observer.observe(root);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const e = els.current;
    const st: EngineState = {
      x: 0,
      v: 0,
      accel: 0,
      cam: 0,
      clock: 0,
      t0: null,
      pitch: 0,
      pitchVel: 0,
      bob: 0,
      nextPuff: 0.4,
      puffs: Array.from({ length: PUFF_COUNT }, newPuff),
    };
    const cache = new WeakMap<Element, Partial<Record<StyleProp, string>>>();
    const put = (el: HTMLElement | SVGElement | null | undefined, prop: StyleProp, value: string) => {
      if (!el) return;
      let seen = cache.get(el);
      if (!seen) cache.set(el, (seen = {}));
      if (seen[prop] === value) return;
      seen[prop] = value;
      el.style[prop] = value;
    };

    const spawn = (dark: boolean, alpha: number, r0: number, r1: number, life: number) => {
      let idx = st.puffs.findIndex((p) => !p.alive);
      if (idx < 0) {
        idx = st.puffs.reduce((best, p, i, all) => (p.age / p.life > all[best].age / all[best].life ? i : best), 0);
      }
      Object.assign(st.puffs[idx], {
        alive: true,
        x: EXHAUST_X + st.x + (Math.random() - 0.5) * 1.5,
        y: EXHAUST_Y + st.bob,
        vx: st.v * 0.7 - 4,
        vy: -16 - Math.random() * 8,
        age: 0,
        life,
        r0,
        r1,
        alpha,
      });
      const el = e.puffs[idx];
      if (el) el.dataset.tone = dark ? 'dark' : 'light';
    };

    const update = (dt: number) => {
      st.clock += dt;
      const isMoving = movingRef.current;
      if (isMoving) {
        if (st.t0 === null) st.t0 = st.clock;
        const v = cruiseVelocity(st.clock - st.t0);
        st.x += 0.5 * (st.v + v) * dt;
        st.accel = dt > 0 ? (v - st.v) / dt : 0;
        st.v = v;
      } else if (st.t0 !== null) {
        Object.assign(st, { x: 0, v: 0, accel: 0, t0: null });
      }
      st.cam = cameraFor(st.x, st.v);

      const target = -0.0075 * st.accel;
      st.pitchVel += (81 * (target - st.pitch) - 9.9 * st.pitchVel) * dt;
      st.pitch += st.pitchVel * dt;

      st.nextPuff -= dt;
      if (st.nextPuff <= 0) {
        const since = st.t0 === null ? -1 : st.clock - st.t0;
        if (!isMoving) {
          spawn(false, 0.3, 3, 13, 1.9);
          st.nextPuff = 0.8 + Math.random() * 0.35;
        } else if (since < DEPART_DELAY + 0.25) {
          spawn(true, 0.5, 4, 17, 1.6);
          st.nextPuff = 0.14;
        } else if (st.accel > 12) {
          const k = clamp(st.accel / 80, 0, 1);
          spawn(true, 0.22 + 0.28 * k, 4, 20, 1.5);
          st.nextPuff = 0.07 + 0.08 * (1 - k);
        } else {
          spawn(false, 0.15, 3, 15, 1.2);
          st.nextPuff = 0.26;
        }
      }
      const drag = 1 - Math.exp(-3 * dt);
      const lift = Math.exp(-0.7 * dt);
      for (const p of st.puffs) {
        if (!p.alive) continue;
        p.age += dt;
        if (p.age >= p.life) {
          p.alive = false;
          continue;
        }
        p.vx += (-9 - p.vx) * drag;
        p.vy *= lift;
        p.x += p.vx * dt;
        p.y += p.vy * dt;
      }
    };

    const draw = () => {
      const s = scaleRef.current;
      const { x, v, cam, clock } = st;
      for (const name of TILED) {
        const spec: LayerSpec = LAYERS[name];
        const offset = positiveMod(cam * spec.factor + clock * (spec.drift ?? 0), spec.tile);
        put(e.layers[name], 'transform', `translate3d(${fmt(-offset * s)}px,0,0)`);
      }
      const backGone = cam > WORLD_BACK_END;
      put(e.worldBack, 'visibility', backGone ? 'hidden' : 'visible');
      if (!backGone) put(e.worldBack, 'transform', `translate3d(${fmt(-cam * s)}px,0,0)`);
      const frontGone = cam > WORLD_FRONT_END;
      put(e.worldFront, 'visibility', frontGone ? 'hidden' : 'visible');
      if (!frontGone) put(e.worldFront, 'transform', `translate3d(${fmt(-cam * s)}px,0,0)`);
      put(e.truck, 'transform', `translate3d(${fmt((TRUCK_LEFT + x - cam) * s)}px,0,0)`);

      const road = smoothstep(0, 60, v);
      st.bob = road * 0.55 * (0.6 * Math.sin(clock * 10.7) + 0.4 * Math.sin(clock * 18.2 + 1));
      const cabBob = road * 0.5 * Math.sin(clock * 14.5 + 0.6) + (1 - road) * 0.16 * Math.sin(clock * 31);
      put(e.body, 'transform', `translate3d(0,${fmt(st.bob * s)}px,0)`);
      put(e.cab, 'transform', `translate3d(0,${fmt((st.bob * 0.4 + cabBob) * s)}px,0) rotate(${st.pitch.toFixed(3)}deg)`);

      const angle = positiveMod((x / (WHEEL_R * TRUCK_SCALE)) * (180 / Math.PI), 360);
      const blur = smoothstep(35, 105, v);
      e.spin.forEach((el) => {
        put(el, 'transform', `rotate(${angle.toFixed(1)}deg)`);
        put(el, 'opacity', (1 - blur).toFixed(3));
      });
      e.blur.forEach((el) => put(el, 'opacity', blur.toFixed(3)));

      st.puffs.forEach((p, i) => {
        const el = e.puffs[i];
        if (!p.alive) {
          put(el, 'opacity', '0');
          return;
        }
        const k = p.age / p.life;
        const r = p.r0 + (p.r1 - p.r0) * (1 - (1 - k) * (1 - k));
        const alpha = p.alpha * Math.min(1, p.age / 0.12) * (1 - k) * (1 - k);
        const half = PUFF_SIZE / 2;
        put(
          el,
          'transform',
          `translate3d(${fmt((p.x - cam - half) * s)}px,${fmt((p.y - half) * s)}px,0) scale(${(r / half).toFixed(3)})`,
        );
        put(el, 'opacity', alpha.toFixed(3));
      });
    };

    const reduce =
      typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduce || typeof window.requestAnimationFrame !== 'function') {
      drawRef.current = () => {
        st.x = movingRef.current ? REDUCED_X : 0;
        draw();
      };
      drawRef.current();
      return () => {
        drawRef.current = null;
      };
    }

    let raf = 0;
    let last: number | null = null;
    const frame = (now: number) => {
      const dt = last === null ? 1 / 60 : clamp((now - last) / 1000, 0, 0.05);
      last = now;
      update(dt);
      draw();
      raf = window.requestAnimationFrame(frame);
    };
    drawRef.current = draw;
    draw();
    raf = window.requestAnimationFrame(frame);
    return () => {
      window.cancelAnimationFrame(raf);
      drawRef.current = null;
    };
  }, []);

  useEffect(() => {
    drawRef.current?.();
  }, [moving]);

  return (
    <div ref={rootRef} className="run-overlay-scene" data-state={moving ? 'departing' : 'parked'} aria-hidden="true">
      <svg className="run-overlay-defs" width="0" height="0" aria-hidden="true" focusable="false">
        <defs>
          <TruckDefs />
          <SceneryDefs />
          <DockDefs />
        </defs>
      </svg>
      <div className="run-overlay-sky" />
      <CloudLayer layerRef={refs.layer.clouds} />
      <MountainLayers farRef={refs.layer.far} nearRef={refs.layer.near} hillsRef={refs.layer.hills} />
      <MidgroundLayer layerRef={refs.layer.mid} />
      <VergeLayer layerRef={refs.layer.verge} />
      <div className="run-overlay-road" />
      <div className="run-overlay-ground" />
      <MarkingsLayer layerRef={refs.layer.marks} />
      <WorldBack layerRef={refs.worldBack} />
      <div
        ref={refs.truck}
        className="run-overlay-truck"
        style={{ top: px(TRUCK_TOP), width: px(504), height: px(112) }}
      >
        <TruckShadow />
        <div ref={refs.body} className="run-overlay-truck-body">
          <TruckBack />
        </div>
        {WHEELS.map((w, i) => (
          <div
            key={w.x}
            className="run-overlay-wheel"
            data-kind={w.kind}
            style={{
              left: px((w.x - TRUCK_ORIGIN.x - 18) * TRUCK_SCALE),
              top: px((AXLE_Y - TRUCK_ORIGIN.y - 18) * TRUCK_SCALE),
              width: px(WHEEL_BOX),
              height: px(WHEEL_BOX),
            }}
          >
            <TruckWheel kind={w.kind} spinRef={refs.spin[i]} blurRef={refs.blur[i]} />
          </div>
        ))}
        <div ref={refs.cab} className="run-overlay-truck-body run-overlay-truck-cab">
          <TruckFront />
        </div>
      </div>
      <div className="run-overlay-exhaust">
        {refs.puffs.map((ref, i) => (
          <div key={i} ref={ref} className="run-overlay-puff" data-tone="light" />
        ))}
      </div>
      <WorldFront layerRef={refs.worldFront} />
      <ForegroundLayer layerRef={refs.layer.fore} />
    </div>
  );
});
