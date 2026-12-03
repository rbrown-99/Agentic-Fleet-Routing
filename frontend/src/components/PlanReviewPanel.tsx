import { useMemo, useState } from 'react';
import {
  ChevronDown,
  Clock3,
  Gauge,
  SlidersHorizontal,
  TriangleAlert,
} from 'lucide-react';
import type { ExceptionItem, Route } from '../types';
import DelayImpactPanel from './DelayImpactPanel';
import ExceptionsPanel from './ExceptionsPanel';
import { acknowledgeFinding } from '../services/apiClient';
import SensitivityPanel from './SensitivityPanel';

interface Props {
  sessionId?: string;
  routes: Route[];
  exceptions: ExceptionItem[];
  onResult?: (result: unknown) => void;
}

type ReviewView = 'exceptions' | 'delay' | 'capacity';

export default function PlanReviewPanel({ sessionId, routes, exceptions, onResult }: Props) {
  const [view, setView] = useState<ReviewView>('exceptions');
  const counts = useMemo(() => {
    const next = { violations: 0, warnings: 0 };
    for (const item of exceptions) {
      if (item.severity === 'VIOLATION') next.violations += 1;
      if (item.severity === 'WARNING') next.warnings += 1;
    }
    return next;
  }, [exceptions]);

  return (
    <details className="plan-review" data-demo="plan-review">
      <summary>
        <span className="plan-review-title">
          <SlidersHorizontal size={17} strokeWidth={2} aria-hidden />
          <span>
            Analysis &amp; exceptions
            <small>
              {counts.violations} violations · {counts.warnings} warnings
            </small>
          </span>
        </span>
        <ChevronDown className="plan-review-caret" size={17} strokeWidth={2} aria-hidden />
      </summary>

      <div className="plan-review-body">
        <div className="plan-review-tabs" role="tablist" aria-label="Analysis and exception views">
          <ReviewTab
            active={view === 'exceptions'}
            label={`Exceptions ${exceptions.length}`}
            icon={TriangleAlert}
            onClick={() => setView('exceptions')}
          />
          <ReviewTab
            active={view === 'delay'}
            label="Delay impact"
            icon={Clock3}
            onClick={() => setView('delay')}
          />
          <ReviewTab
            active={view === 'capacity'}
            label="Capacity sensitivity"
            icon={Gauge}
            onClick={() => setView('capacity')}
          />
        </div>

        <div className="plan-review-content" role="tabpanel">
          {view === 'exceptions' && (
            <ExceptionsPanel
              items={exceptions}
              collapsible={false}
              onAccept={sessionId && onResult ? async (item, reason) => {
                const body = await acknowledgeFinding(sessionId, {
                  route_id: item.route_id ?? null,
                  code: item.code,
                  reason,
                });
                onResult(body.result);
              } : undefined}
              onClearAccept={sessionId && onResult ? async (item) => {
                const body = await acknowledgeFinding(sessionId, {
                  route_id: item.route_id ?? null,
                  code: item.code,
                  clear: true,
                });
                onResult(body.result);
              } : undefined}
            />
          )}
          {view === 'delay' && <DelayImpactPanel sessionId={sessionId} routes={routes} />}
          {view === 'capacity' && <SensitivityPanel sessionId={sessionId} routes={routes} />}
        </div>
      </div>
    </details>
  );
}

interface ReviewTabProps {
  active: boolean;
  label: string;
  icon: typeof TriangleAlert;
  onClick: () => void;
}

function ReviewTab({ active, label, icon: Icon, onClick }: ReviewTabProps) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      className={active ? 'active' : undefined}
      onClick={onClick}
    >
      <Icon size={15} strokeWidth={2} aria-hidden />
      {label}
    </button>
  );
}