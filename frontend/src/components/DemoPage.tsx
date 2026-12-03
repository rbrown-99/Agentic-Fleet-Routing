import { useState } from 'react';
import { CirclePlay, Clock3, Database, Link2, ShieldCheck } from 'lucide-react';
import type { DemoMode, DemoScript, DemoSpeed } from '../demo/types';

interface Props {
  script: DemoScript;
  onStart: (options: { speed: DemoSpeed; mode: DemoMode }) => void;
}

const SPEEDS: DemoSpeed[] = [0.75, 1, 1.5];

export default function DemoPage({ script, onStart }: Props) {
  const [speed, setSpeed] = useState<DemoSpeed>(1);
  const [recorded, setRecorded] = useState(false);

  return (
    <div className="page demo-page">
      <section className="page-hero demo-hero" aria-labelledby="demo-title">
        <p className="demo-eyebrow">Guided demo</p>
        <h1 id="demo-title">{script.title}</h1>
        <p>{script.summary}</p>
        <div className="demo-start">
          <button
            type="button"
            className="demo-start-btn"
            data-demo="start-demo"
            onClick={() => onStart({ speed, mode: recorded ? 'recorded' : 'live' })}
          >
            <CirclePlay size={20} aria-hidden /> Start demo
          </button>
          <div className="demo-options">
            <div className="demo-speed" role="radiogroup" aria-label="Demo speed">
              {SPEEDS.map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={speed === value}
                  className={speed === value ? 'active' : ''}
                  onClick={() => setSpeed(value)}
                >
                  {value}×
                </button>
              ))}
            </div>
            <label className="demo-recorded-toggle">
              <input type="checkbox" checked={recorded} onChange={(event) => setRecorded(event.target.checked)} />
              <span>Use recorded results (no solver run, no Azure Maps)</span>
            </label>
          </div>
          <p className="demo-duration"><Clock3 size={14} aria-hidden /> {script.duration}</p>
        </div>
      </section>

      <section className="demo-chapters" aria-labelledby="demo-chapters-title">
        <h2 id="demo-chapters-title">What you&apos;ll see</h2>
        <ol>
          {script.chapters.map((chapter) => (
            <li key={chapter.id}>
              <strong>{chapter.title}</strong>
              <span>{chapter.summary}</span>
            </li>
          ))}
        </ol>
      </section>

      <section className="demo-notes" aria-label="About the demo">
        <div>
          <Database size={18} aria-hidden />
          <p>
            <strong>Real app, sample data.</strong> {script.sampleNote} The demo runs in its own plan; the plan you
            had open comes back when you exit.
          </p>
        </div>
        <div>
          <ShieldCheck size={18} aria-hidden />
          <p>
            <strong>Safe to run.</strong> It never posts to the Questions tab, never asks the copilot a question and
            never accepts a finding. A first run in a week reserves a few hundred Azure Maps transactions (roughly $1
            at list price); repeats reuse the cached distances. If the live run cannot finish, it continues on a
            recorded plan and says so.
          </p>
        </div>
        <div>
          <Link2 size={18} aria-hidden />
          <p>
            <strong>Presenting?</strong> Share <code>#demo/autostart</code> after the site address to start the demo
            as soon as the page opens. Space pauses, the arrow keys step, and Esc exits.
          </p>
        </div>
      </section>
    </div>
  );
}
