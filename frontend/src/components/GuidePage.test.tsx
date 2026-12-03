import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import GuidePage from './GuidePage';

describe('GuidePage', () => {
  it('covers both distribution centers and the Questions and Architecture tabs', () => {
    render(<GuidePage />);
    expect(screen.getByRole('heading', { name: 'Choose a distribution center' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Salt Lake City · 52-DC' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Denver · 05-DC' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '3 · Denver reference data and routing sessions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Questions and feedback' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Architecture and the architecture agent' })).toBeInTheDocument();
    expect(screen.getAllByText('Deliveries past HOS').length).toBeGreaterThan(0);
  });

  it('explains what the savings are measured against, in the KPI table and the FAQ', () => {
    render(<GuidePage />);
    expect(screen.getByText('Savings').closest('tr')).toHaveTextContent(
      /naive baseline.*no planning.*one round-trip truck per store.*same rates.*not Legacy Router.s plan or the previous plan.*What is the naive baseline\?/,
    );
    expect(screen.getByText('What are the savings measured against?')).toBeInTheDocument();
    expect(screen.getByText(/It is priced with the same rate card as the plan/)).toBeInTheDocument();
    expect(screen.getByText(/A real dispatch plan would\s+cost much less than the baseline/)).toBeInTheDocument();
  });

  it('describes the plan history, the sweep\'s comparison with your plan and what the demo now shows', () => {
    render(<GuidePage />);
    expect(screen.getByText('Plan history').closest('li')).toHaveTextContent(
      /newest first.*first\s+solve.*re-solve and what-if.*stop move.*staffing save.*accepted finding and download.*routes, miles and cost after it.*read-only.*not order lines.*Refresh/,
    );
    expect(screen.getByText('What would save a route?').closest('li')).toHaveTextContent(
      /thorough search and is already\s+better than that starting point.*beats your plan.*does not beat your plan yet/,
    );
    expect(screen.getByText(/shows the plan.s history and points out\s+what would save a route/)).toBeInTheDocument();
  });

  it('says what best-case staffing starts from, including the Local drivers and the Elko driver', () => {
    render(<GuidePage />);
    expect(screen.getByText(/Without an upload,/).closest('p')).toHaveTextContent(
      /Each workbook tab is\s+a routing day.*Local drivers, who deliver the\s+stores close to the DC, are named and not counted as a limit.*Thursday Grocery starts with the 1 Elko driver.*temporary leave.*the\s+upload message names it.*Edit Daily staffing/,
    );
  });

  it('names organizations, not people', () => {
    const { container } = render(<GuidePage />);
    expect(container.textContent).not.toMatch(/@acme-internal\.invalid/);
  });

  it('lists the stores that always lay over at Denver and says how to change them for one run', () => {
    render(<GuidePage />);
    const item = screen.getByText(/60, 62, 64, 67, 581/).closest('li');
    expect(item).toHaveTextContent(/60, 62, 64, 67, 581, 583, 801, 824, 1438, 1554, 1892 and 2004/);
    expect(item).toHaveTextContent(/planned as a layover after its last delivery.*even when the whole trip fits 11 hours of driving and 14 on duty/);
    expect(item).toHaveTextContent(/A delivery that falls outside those hours is still not allowed/);
    expect(item).toHaveTextContent(/confirmed that a route with two listed stores takes one layover.*the layover falls after the last delivery.*the list is the same every day/);
    expect(item).toHaveTextContent(/type store numbers in Stores that always lay over in Plan setup before Parse \+ Optimize/);
    expect(item).toHaveTextContent(/commas, spaces or line breaks, and leave the box empty for none/);
    expect(item).toHaveTextContent(/Use the standing list.*say so on the Questions tab \(D21\)/);
  });

  it('says an unknown commodity code stops an SLC run until a router names the group, and Denver plans it as Fresh', () => {
    render(<GuidePage />);
    const row = screen.getByText('Commodity').closest('tr');
    expect(row).toHaveTextContent(/MEL as Fresh and TRKY as Frozen/);
    expect(row).toHaveTextContent(/stops an SLC run after Parse until a router names its group: Fresh \(cooler 34 to 38 F\), Frozen or Grocery \(dry\)/);
    expect(row).toHaveTextContent(/KEH and UTZ as refrigerated cross dock items on fresh loads/);
    expect(row).toHaveTextContent(/Any other unknown code is planned at Denver as Fresh \(cooler 34 to 38 F\), with a warning/);
    expect(screen.getByText(/the run stops after parsing and shows/).closest('li')).toHaveTextContent(
      /Name the commodity group.*line count, weight and cube.*Nothing is planned until each code is named.*Denver does not stop/,
    );
  });

  it('explains how a plan is searched and the default-to-confirm card with its two buttons', () => {
    render(<GuidePage />);
    expect(screen.getByText(/Every plan is searched several times, each a little differently, and the best is kept \(eight times at Salt Lake City, four at Denver\)/)).toBeInTheDocument();
    expect(screen.getByText(/run in the background with the same search, so a re-plan can take as long as Parse \+ Optimize/)).toBeInTheDocument();
    expect(screen.queryByText(/Search effort/)).not.toBeInTheDocument();
    expect(screen.getByText(/Default to confirm\./)).toBeInTheDocument();
    expect(screen.getByText("That's right")).toBeInTheDocument();
    expect(screen.getByText('Not right')).toBeInTheDocument();
  });

  it('says that a copilot what-if repeats the plan\'s own search and shows what it is doing', () => {
    render(<GuidePage />);
    expect(screen.getByText(/A what-if re-solve repeats the plan's own search \(the same starts\), so it takes a minute or two on a full board/)).toBeInTheDocument();
    expect(screen.getByText(/the panel says what the copilot is doing and for how long/)).toBeInTheDocument();
  });

  it('explains the bar, the three pickers, where a question stands and the box of parts', () => {
    render(<GuidePage />);
    expect(screen.getByText('Where a question stands.')).toBeInTheDocument();
    expect(screen.getByText(/One line on each row and on the question says it/).closest('li')).toHaveTextContent(
      /Not answered yet.*Partly answered.*Please confirm our default.*Conflicting answers.*Answered/,
    );
    expect(screen.getByText('The box of parts.')).toBeInTheDocument();
    expect(screen.getByText(/lists what is still to answer, each part as its own yes or no, choice or text answer/)).toBeInTheDocument();
    expect(screen.getByText(/three pickers narrow the list/).closest('p')).toHaveTextContent(/distribution center.*severity.*answers/);
    expect(screen.getByText(/Every question has a severity/).closest('p')).toHaveTextContent(/Blocking.*Important.*Helpful/);
    expect(screen.queryByText(/Use the Show|Use Show|Assumptions filter|colored buttons|search for a store/)).not.toBeInTheDocument();
  });

  it('says the list starts with the most important question, blocking first and then what changes the plans most', () => {
    render(<GuidePage />);
    expect(screen.getByText(/The list starts with the most important question/).closest('p')).toHaveTextContent(
      /blocking\s+questions come first and, within a severity, the ones whose answers\s+change the plans most/,
    );
  });

  it('describes Compare with Legacy Router and the order of a question: context first, what to answer last', () => {
    render(<GuidePage />);
    expect(screen.getByText('Compare with Legacy Router').closest('li')).toHaveTextContent(
      /Routed Order Summary.*Compare.*routes and trailers by\s+area.*break a limit.*stores each\s+side splits.*same freight.*measured the same way.*file is not kept/,
    );
    expect(screen.getByText('Compare with Legacy Router').closest('li')).toHaveTextContent(
      /At Salt Lake City the readout also names the drivers the plan was made with.*still the best case.*enter that day.s drivers in Daily staffing and re-plan.*drivers it actually had.*At Denver/,
    );
    expect(screen.getByText(/Each question opens with its background/).closest('p')).toHaveTextContent(/what to answer comes last/);
    expect(screen.getByText('The box of parts.').closest('li')).toHaveTextContent(/After the background and examples, a teal box/);
    expect(screen.getByText('The box of parts.').closest('li')).toHaveTextContent(
      /A part carries what you need to answer it.*names the numbered example that shows it/,
    );
    expect(screen.getByText(/Each question opens with its background/).closest('p')).toHaveTextContent(/labelled Example 1, Example 2/);
  });

  it('explains the Activity tab: what a run is, that only the teams\' own runs count and that counting starts November 3', () => {
    render(<GuidePage />);
    expect(screen.getByRole('heading', { name: 'Activity' })).toBeInTheDocument();
    expect(screen.getByText(/Quiet for N days/).closest('p')).toHaveTextContent(/Monday to Sunday, Mountain Time/);
    expect(screen.getByText('What counts as a run.').closest('li')).toHaveTextContent(
      /first solve.*Exported.*Boards.*Re-solves.*not new runs/,
    );
    expect(screen.getByText(/Only the teams. own runs count/).closest('li')).toHaveTextContent(
      /Include runs that are not the teams. own.*Engineering, Demo or Untagged/,
    );
    expect(screen.getByText('Counting starts November 3.').closest('li')).toHaveTextContent(
      /first marked in fleet operating policy.*cannot be told apart.*a dash for runs.*week of November 2 is partial/,
    );
    expect(screen.getByText('What it does not show.').closest('li')).toHaveTextContent(
      /cannot be read, the tab says so and shows no counts, never zeros/,
    );
  });

      it('describes the plan-screen helpers: what would save a route, the two warning piles, the changes on the cards, the shortcut', () => {
        render(<GuidePage />);
        expect(screen.getByText('What would save a route?').closest('li')).toHaveTextContent(
          /Nothing in your plan changes.*one more direct-doubles driver.*pairs of areas.*store windows 60 minutes wider.*Made no difference.*Q07/,
        );
        expect(screen.getByText('Warnings above the plan')).toBeInTheDocument();
        expect(screen.getByText(/Needs your attention/).closest('p')).toHaveTextContent(/Applied from your\s+files and Acme.\s+answers/);
        expect(screen.getByText(/show what changed against the plan before it/)).toHaveTextContent(/−1 route.*\+\$420/);
        expect(screen.getByText(/pressing \[/)).toBeInTheDocument();
        expect(screen.getByText(/hover a locked card to see which routes block it/)).toBeInTheDocument();
        expect(screen.getByText(/last picked is remembered on this browser/)).toBeInTheDocument();
      });
    });
