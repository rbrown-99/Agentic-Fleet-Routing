import type { NaiveBaseline, OptimizationResult } from '../types';
import { isAcmeMode } from '../utils/brandMode';

interface Props {
  result: OptimizationResult;
  id?: string;
  onClose?: () => void;
}

const money = (n: number) => n.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
const whole = (n: number) => Math.round(n).toLocaleString('en-US');
const plural = (n: number, word: string) => `${whole(n)} ${word}${Math.round(n) === 1 ? '' : 's'}`;

/** The default policy the solver prices (`one_truck_per_store`); anything else is described by the server's own text. */
export const isOneTruckPerStore = (mode?: string) => !mode || mode === 'one_truck_per_store' || mode === 'one_truck_per_temp_group';

const EMPTY_BASELINE: NaiveBaseline = { total_routes: 0, total_miles: 0, total_cost_usd: 0 };

/**
 * What the Savings card is measured against, in plain words, with this plan's own numbers.
 * The wording follows `_naive_baseline` in the solver: a round-trip truck per store (more when the freight cannot ride
 * together or does not fit the largest trailer), priced with the plan's rate card, ignoring windows and driver hours.
 */
export default function BaselineExplainer({ result, id, onClose }: Props) {
  const baseline = result.naive_baseline ?? EMPTY_BASELINE;
  const hasNumbers = baseline.total_cost_usd > 0;
  return (
    <section id={id} className="baseline-explainer" aria-label="What is the naive baseline?">
      <div className="baseline-explainer-head">
        <h4>What is the naive baseline?</h4>
        {onClose && (
          <button type="button" className="baseline-explainer-close" onClick={onClose}>Hide</button>
        )}
      </div>
      <p className="baseline-explainer-lead">
        The Savings card compares this plan with a <strong>simple &ldquo;no planning&rdquo; version of the same day</strong>,
        built by this tool from the same order board. It is not what {isAcmeMode() ? 'Acme or the legacy router' : 'Acme or Legacy Router'} actually ran, and it is not
        the previous plan.
      </p>
      <ul>
        {isOneTruckPerStore(baseline.mode) ? (
          <li>
            <strong>One truck per store.</strong> Each store gets its own round trip from the DC. A store gets more than one
            truck when its freight can&rsquo;t ride together under this run&rsquo;s mixing rule, or won&rsquo;t fit the largest
            trailer. Nothing is shared between stores, and there are no relays.
          </li>
        ) : (
          <li>
            <strong>The baseline used here.</strong> {baseline.description || 'A simple version of the day with no planning.'}
          </li>
        )}
        <li>
          <strong>The same rates as the plan.</strong> Driving minutes, non-driving minutes and the fixed charge per trip use the
          same rate card, so the gap comes from how the trucks are used, not from the prices.
        </li>
        <li>
          <strong>Not a plan anyone could dispatch.</strong> It ignores delivery windows, driver hours and who is available. It
          is only a yardstick.
        </li>
      </ul>
      {hasNumbers && (
        <p className="baseline-explainer-numbers">
          For this plan the baseline is <strong>{plural(baseline.total_routes, 'truck')}, {whole(baseline.total_miles)} miles and {money(baseline.total_cost_usd)}</strong>.
          This plan is <strong>{plural(result.total_routes, 'route')}, {whole(result.total_miles)} miles and {money(result.total_cost_usd)}</strong>.
          The savings are the difference in cost: <strong>{money(result.savings_usd)} ({result.savings_percent.toFixed(1)}%)</strong>.
        </p>
      )}
      <p className="baseline-explainer-caution">
        Read it as what planning is worth against doing none. A real dispatch plan would cost much less than this yardstick,
        so the percentage is not a saving against what {isAcmeMode() ? 'Acme' : 'Acme'} ran. Cost comparison, further down, shows how the baseline is
        built line by line and lets you try other baselines.
      </p>
    </section>
  );
}
