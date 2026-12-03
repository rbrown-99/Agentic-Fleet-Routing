import { CircleCheck, Loader2, WifiOff } from 'lucide-react';

export type Connection = 'checking' | 'online' | 'offline';

interface Props {
  connection: Connection;
  /** A plan is being built. */
  busy: boolean;
  /** Routes in the plan on screen, when there is one. */
  routes?: number;
}

/** The header's status pill: what the app can do right now, not a fixed word. */
export default function HeaderStatus({ connection, busy, routes }: Props) {
  if (busy) {
    return (
      <span className="header-status header-status--working" role="status" title="Building the plan. This usually takes under a minute.">
        <Loader2 className="header-status-spin" size={14} strokeWidth={2.4} aria-hidden />
        <span className="header-status-value">Optimizing</span>
      </span>
    );
  }
  if (routes !== undefined) {
    return (
      <span className="header-status header-status--loaded" role="status" title="A plan is on screen.">
        <span className="dot dot-ok" />
        <span className="header-status-value">{routes} routes</span>{' '}
        <span className="header-status-detail">loaded</span>
      </span>
    );
  }
  if (connection === 'offline') {
    return (
      <span className="header-status header-status--offline" role="status" title="The server is not answering. The page keeps retrying.">
        <WifiOff size={14} strokeWidth={2.4} aria-hidden />
        <span className="header-status-value">Offline</span>{' '}
        <span className="header-status-detail">retrying</span>
      </span>
    );
  }
  if (connection === 'checking') {
    return (
      <span className="header-status header-status--checking" role="status" title="Checking that the server is up.">
        <Loader2 className="header-status-spin" size={14} strokeWidth={2.4} aria-hidden />
        <span className="header-status-value">Connecting</span>
      </span>
    );
  }
  return (
    <span className="header-status header-status--ready" role="status" title="The server is up. Choose the DC and load order boards to plan.">
      <CircleCheck size={14} strokeWidth={2.4} aria-hidden />
      <span className="header-status-value">Ready</span>{' '}
      <span className="header-status-detail">to plan</span>
    </span>
  );
}
