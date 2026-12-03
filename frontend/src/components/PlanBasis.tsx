import { Flag, Telescope } from 'lucide-react';
import type { AssumptionApplied, OptimizationResult, SearchCandidate, SearchReport } from '../types';
import { isAcmeMode } from '../utils/brandMode';

interface Props {
  result: OptimizationResult;
  /** Opens the Questions tab on one question. */
  onOpenQuestion: (questionId: string) => void;
}

const MAX_ROUTES_LISTED = 8;

function money(value: number): string {
  return value.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
}

function count(n: number, one: string): string {
  return `${n} ${n === 1 ? one : `${one}s`}`;
}

function outcome(candidate: SearchCandidate): string {
  return `${count(candidate.routes, 'route')}, ${money(candidate.cost_usd)}`;
}

function startName(name: string): string {
  return name ? name.charAt(0).toUpperCase() + name.slice(1) : name;
}

/** "SLC-R09" is shown as "Q09", the way the Questions tab labels it. */
export function shortQuestionId(questionId: string): string {
  return questionId.replace(/^[A-Za-z]+-/, '');
}

/** One line on how a Thorough search compares with the standard search. */
export function describeThoroughSearch(report: SearchReport): string {
  const candidates = report.candidates ?? [];
  const starts = report.starts > 0 ? report.starts : candidates.length;
  const tried = starts > 0 ? `planned ${count(starts, 'time')}, each a little differently` : 'planned several times, each a little differently';
  const kept = candidates.find((candidate) => candidate.chosen);
  const standard = candidates.find((candidate) => candidate.name.toLowerCase() === 'standard');
  if (!kept) return `Thorough search: ${tried}, and kept the best`;
  if (!standard) return `Thorough search: ${tried}, and kept the best (${outcome(kept)})`;
  if (kept === standard) {
    return `Thorough search: ${tried}; the standard search was already the best (${outcome(kept)})`;
  }
  return `Thorough search: ${tried}, and kept the best (${outcome(kept)}; the standard search gave ${outcome(standard)})`;
}

function assumptionHint(item: AssumptionApplied): string {
  const routes = item.route_ids ?? [];
  if (routes.length === 0) return item.summary;
  const shown = routes.slice(0, MAX_ROUTES_LISTED).join(', ');
  const more = routes.length - MAX_ROUTES_LISTED;
  return `${item.summary} Flagged on ${count(routes.length, 'route')}: ${shown}${more > 0 ? ` and ${more} more` : ''}.`;
}

/**
 * How the plan was built: how hard the search worked and which working
 * assumptions it planned on, each linking to its question. Results from before
 * these fields existed carry neither, and nothing is shown.
 */
export default function PlanBasis({ result, onOpenQuestion }: Props) {
  const report = result.search_report ?? null;
  const note = report?.note?.trim() ?? '';
  const candidates = report?.candidates ?? [];
  const thorough = report?.effort === 'thorough';
  // A note says why the search ran differently, and takes the place of the comparison line.
  const headline = note || (report && thorough ? describeThoroughSearch(report) : '');
  const assumptions = result.assumptions_applied ?? [];
  if (!headline && assumptions.length === 0) return null;

  return (
    <section className="plan-basis" aria-label="How this plan was built" data-demo="plan-basis">
      {headline && (thorough && candidates.length > 1 ? (
        <details className="plan-basis-search">
          <summary>
            <Telescope size={14} aria-hidden />
            <span className={note ? 'plan-basis-note' : undefined}>{headline}</span>
            <span className="plan-basis-more">Every search</span>
          </summary>
          <table className="plan-basis-table" aria-label="Every search tried">
            <thead>
              <tr>
                <th scope="col">Search</th>
                <th scope="col">Routes</th>
                <th scope="col">Cost</th>
                <th scope="col">Violations</th>
              </tr>
            </thead>
            <tbody>
              {candidates.map((candidate, index) => (
                <tr key={`${candidate.name}-${index}`} className={candidate.chosen ? 'is-kept' : undefined}>
                  <th scope="row">
                    {startName(candidate.name)}
                    {candidate.chosen && <span className="plan-basis-kept">Kept</span>}
                  </th>
                  <td>{candidate.routes}</td>
                  <td>{money(candidate.cost_usd)}</td>
                  <td>{candidate.violations}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      ) : note ? (
        <p className="plan-basis-note">{note}</p>
      ) : (
        <p className="plan-basis-search">
          <Telescope size={14} aria-hidden />
          <span>{headline}</span>
        </p>
      ))}
      {assumptions.length > 0 && (
        <div className="plan-basis-assumes">
          <span className="plan-basis-label"><Flag size={13} aria-hidden /> Plan assumes</span>
          <ul aria-label="Plan assumes">
            {assumptions.map((item) => (
              <li key={item.id}>
                {isAcmeMode() ? (
                  <span className="plan-basis-chip" title={assumptionHint(item)}>
                    {item.title}
                  </span>
                ) : (
                  <button type="button" className="plan-basis-chip" title={assumptionHint(item)}
                    onClick={() => onOpenQuestion(item.question_id)}>
                    {item.title} · {shortQuestionId(item.question_id)}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
