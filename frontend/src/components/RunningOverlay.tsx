import { useEffect, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import type { OptimizeProgress } from '../services/apiClient';
import type { DcProfile } from '../types';
import { RunningOverlayScene } from './RunningOverlayScene';

type OverlayDc = Pick<DcProfile, 'label' | 'dc_code'>;

type Phase = {
  key: string;
  label: string;
};

const PHASES: Phase[] = [
  {
    key: 'parsing',
    label: 'Parsing your workbooks',
  },
  {
    key: 'solving',
    label: 'Building your dispatch plan',
  },
  {
    key: 'done',
    label: 'Plan returned',
  },
];

export default function RunningOverlay({ progress, dc }: { progress?: OptimizeProgress; dc?: OverlayDc }) {
  const [elapsed, setElapsed] = useState(0);
  const start = useRef(performance.now());

  useEffect(() => {
    const id = window.setInterval(() => {
      setElapsed((performance.now() - start.current) / 1000);
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  const activeIdx = progress?.status === 'done' ? 2
    : progress && progress.stage !== 'parsing' ? 1 : 0;
  const active = PHASES[activeIdx];
  const label = progress?.status === 'queued' ? 'Waiting for optimizer' : active.label;
  const seconds = Math.floor(elapsed);
  const elapsedLabel = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

  return (
    <div className="run-overlay" data-demo="running-overlay" aria-busy="true">
      <div className="run-overlay-stage">
        <div className="run-overlay-headings" role="status" aria-live="polite">
          <span className="run-overlay-eyebrow">
            {dc ? `${dc.label} / ${dc.dc_code}` : 'Distribution center'}
          </span>
          <h2 className="run-overlay-title">{label}</h2>
        </div>

        <RunningOverlayScene moving={activeIdx >= 1} />

        <div
          className="run-overlay-progress"
          data-phase={active.key}
          role="progressbar"
          aria-label="Dispatch plan progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuetext={label}
        >
          <span className="run-overlay-progress-sweep" />
        </div>

        <div className="run-overlay-bar-meta">
          <span>{progress?.status === 'queued' ? 'Queued' : activeIdx === 2 ? 'Complete' : 'In progress'}</span>
          <span>{elapsedLabel} elapsed</span>
        </div>

        <ol className="run-overlay-steps">
          {PHASES.map((p, i) => {
            const state =
              i < activeIdx ? 'done'
              : i === activeIdx ? 'active'
              : 'pending';
            return (
              <li key={p.key} className={`run-overlay-step run-overlay-step-${state}`} aria-current={state === 'active' ? 'step' : undefined}>
                <span className="run-overlay-step-dot" aria-hidden>
                  {state === 'done' ? <Check size={13} /> : i + 1}
                </span>
                <span className="run-overlay-step-text">{p.label}</span>
              </li>
            );
          })}
        </ol>

        {elapsed >= 90 && (
          <div className="run-overlay-finishing">Still processing. No plan has been returned yet.</div>
        )}
      </div>
    </div>
  );
}
