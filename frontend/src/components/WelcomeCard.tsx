import type { DcProfile } from '../types';

interface WelcomeStep {
  title: string;
  body: string;
  /** What is particular to this DC, shown as small tags so the sentences stay the same everywhere. */
  notes: string[];
}

/** One set of steps for every DC. Only the tags change with the profile. */
export function welcomeSteps(profile?: DcProfile): WelcomeStep[] {
  const sessions = profile?.features.routing_sessions ? profile.sessions : [];
  const provisionalOnly = profile?.features.driver_schedule_upload === false;
  return [
    {
      title: 'Orders',
      body: 'Load the Routable Order Boards for the delivery day.',
      notes: sessions.length > 0
        ? ['One session at a time', ...sessions.map((session) => session.label)]
        : ['Any number of boards', 'Merged automatically'],
    },
    {
      title: 'Confirm assumptions',
      body: 'Check the staffing, rates and rules the plan starts from.',
      notes: provisionalOnly
        ? ['Provisional rates', 'Awaiting confirmation']
        : ['Best-case staffing', 'Or your Driver Schedule'],
    },
    {
      title: 'Optimize',
      body: 'Run the plan. The engine plans it several times, each a little differently, and keeps the best.',
      notes: [],
    },
    {
      title: 'Review',
      body: 'Resolve findings, adjust routes, then export the dispatch package.',
      notes: [],
    },
  ];
}

/** Empty state shown until the dispatcher loads the current operating files. */
export default function WelcomeCard({ profile }: { profile?: DcProfile }) {
  const label = profile?.label ?? 'Salt Lake City';
  const steps = welcomeSteps(profile);
  return (
    <div className="welcome welcome--unified">
      <span className="welcome-eyebrow">No plan loaded · {label}{profile ? ` · ${profile.dc_code}` : ''}</span>
      <h2>Build today's dispatch plan</h2>
      <p className="welcome-lead">
        Choose the distribution center and load its Routable Order Boards in <strong>Plan setup</strong>.
        The optimizer plans from the approved {label} reference.
      </p>
      <ol className="welcome-steps welcome-steps--unified">
        {steps.map((step, index) => (
          <li key={step.title}>
            <div className="welcome-step-head">
              <span className="step-num">{index + 1}</span>
              <strong>{step.title}</strong>
            </div>
            <p>{step.body}</p>
            {step.notes.length > 0 && (
              <div className="welcome-step-notes" role="list" aria-label={`${step.title} at ${label}`}>
                {step.notes.map((note) => <span key={note} role="listitem">{note}</span>)}
              </div>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
