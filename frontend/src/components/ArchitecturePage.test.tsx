import { render } from '@testing-library/react';
import mermaid from 'mermaid';
import { describe, expect, it, vi } from 'vitest';
import ArchitecturePage from './ArchitecturePage';

// The page hands each diagram to MermaidDiagram as a source string; keep the string so the tests can read it.
vi.mock('./MermaidDiagram', () => ({
  default: ({ id, chart }: { id: string; chart: string }) => <pre data-testid={`chart-${id}`}>{chart}</pre>,
}));
vi.mock('../services/architectureAgentClient', () => ({
  getArchitectureAgentStatus: vi.fn(() => new Promise(() => {})),
  askArchitectureAgent: vi.fn(),
}));

const raw = (files: Record<string, string>) => Object.values(files).join('\n');
const CONFIG = raw(import.meta.glob('../../../backend/src/config.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const ROUTER_FILES = import.meta.glob('../../../backend/src/api/*.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const MAIN = raw(import.meta.glob('../../../backend/src/main.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const ACTIVITY = raw(import.meta.glob('../../../backend/src/activity.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const RUN_ORIGIN = raw(import.meta.glob('../../../backend/src/run_origin.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const GROUNDING = raw(import.meta.glob('../../../backend/src/architecture_agent/grounding.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const MCP = raw(import.meta.glob('../../../mcp-server/src/server.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const BICEP = raw(import.meta.glob('../../../infra/private-cutover.bicep', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const DC_PROFILES = raw(import.meta.glob('../../../backend/src/dc_profiles.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const FAR_ROUTE_TOPOFF = raw(import.meta.glob('../../../backend/src/solver/far_route_topoff.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const REPLAY_CORPUS = raw(import.meta.glob('../../../scripts/replay_corpus.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const REPLAY_DENVER = raw(import.meta.glob('../../../scripts/replay_denver.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>);
const APP_SOURCES = import.meta.glob(['../**/*.tsx', '!../**/*.test.*', '!./ArchitecturePage.tsx'], { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

const CHARTS = [
  'current-system-diagram',
  'dc-profile-flow',
  'order-board-flow',
  'mcp-tool-flow',
  'questions-agent-flow',
  'current-cicd-diagram',
] as const;

function renderPage() {
  const { container } = render(<ArchitecturePage />);
  const chart = (id: (typeof CHARTS)[number]) => container.querySelector(`[data-testid="chart-${id}"]`)?.textContent ?? '';
  return { container, chart, text: container.textContent ?? '' };
}

const nodeIds = (chart: string) => new Set([...chart.matchAll(/^\s*([A-Za-z0-9_]+)(?:\[|\(\[|\{)/gm)].map((match) => match[1]));
const tooltips = (chart: string) => [...chart.matchAll(/^\s*click\s+(\w+)\s+archTooltip\s+"([^"]+)"/gm)].map((match) => ({ id: match[1], text: match[2] }));
const braces = (path: string) => path.replace(/\{[^}]*\}/g, '{}').replace(/\/+$/, '');

/** Every route the backend declares, as the page would quote it: router prefix + path, with any {name} as {}. */
function backendRoutes(): Set<string> {
  const routes = new Set<string>();
  for (const source of Object.values(ROUTER_FILES)) {
    const prefix = /APIRouter\(\s*prefix="([^"]*)"/.exec(source)?.[1] ?? '';
    for (const match of source.matchAll(/@router\.(?:get|post|put|delete|patch)\("([^"]*)"/g)) routes.add(braces(prefix + match[1]));
  }
  for (const match of MAIN.matchAll(/@app\.(?:get|post)\("([^"]*)"/g)) routes.add(braces(match[1]));
  return routes;
}

describe('ArchitecturePage diagrams', () => {
  it.each(CHARTS)('%s is valid Mermaid', async (id) => {
    const { chart } = renderPage();
    expect(chart(id).length).toBeGreaterThan(200);
    await expect(mermaid.parse(chart(id))).resolves.toBeTruthy();
  });

  it('gives every tooltip a node that exists and says something', () => {
    const { chart } = renderPage();
    for (const id of CHARTS) {
      const nodes = nodeIds(chart(id));
      const clicks = tooltips(chart(id));
      expect(clicks.length, id).toBeGreaterThan(3);
      for (const click of clicks) {
        expect(nodes.has(click.id), `${id}: click ${click.id} names no node`).toBe(true);
        expect(click.text.length, `${id}: the tooltip of ${click.id} is too short`).toBeGreaterThan(40);
      }
    }
  });

  it('keeps the section titles the architecture agent\'s page map lists, in order', () => {
    const { container } = renderPage();
    const mapped = [...(GROUNDING.split('PAGE_SECTIONS')[1] ?? '').split('\n)\n')[0].matchAll(/^\s*\("([^"]+)",/gm)].map((match) => match[1]);
    expect(mapped.length).toBeGreaterThan(8);
    expect([...container.querySelectorAll('h2')].map((heading) => heading.textContent)).toEqual(mapped);
  });
});

describe('ArchitecturePage facts that the code decides', () => {
  it('names the default model and its approved rollbacks in the order the backend approves them', () => {
    const { chart, text } = renderPage();
    const model = /azure_openai_deployment: str = "([^"]+)"/.exec(CONFIG)?.[1];
    const approved = (/azure_openai_approved_deployments: str = "([^"]+)"/.exec(CONFIG)?.[1] ?? '').split(',');
    expect(approved[0]).toBe(model);
    expect(chart('current-system-diagram')).toContain(`${approved[0]} (rollbacks ${approved.slice(1).join(', ')})`);
    expect(BICEP).toContain(`'${approved.join(',')}'`);
    for (const deployment of approved) expect(text).toContain(deployment);
    expect(text).toContain('GPT-6.1 Terra');
  });

  it('lists every tool the R-MCP server registers, and counts them', () => {
    const { chart, text } = renderPage();
    const tools = [...MCP.matchAll(/@mcp\.tool\(\)\s+async def (\w+)/g)].map((match) => match[1]);
    expect(tools.length).toBeGreaterThan(10);
    for (const name of tools) expect(chart('mcp-tool-flow'), name).toContain(name);
    expect(text).toContain(`${tools.length} tools`);
    expect(chart('current-system-diagram')).toContain(`${tools.length} tools`);
  });

  it('states the backend size, the replica counts and the search effort the template deploys', () => {
    const { chart, text } = renderPage();
    const scale = [...BICEP.matchAll(/scale: \{ minReplicas: (\d+), maxReplicas: (\d+) \}/g)].map((match) => match.slice(1));
    const size = /resources: \{ cpu: (\d+), memory: '(\d+)Gi' \}/.exec(BICEP);
    expect(scale.length).toBe(2);
    expect(chart('current-system-diagram')).toContain(`${scale[0][0]}-${scale[0][1]} replicas, ${size?.[1]} vCPU + ${size?.[2]} GiB each`);
    expect(scale[1][0], 'R-MCP keeps one replica warm').toBe('1');
    expect(chart('current-system-diagram')).toContain(`1 warm replica, max ${scale[1][1]}`);
    expect(BICEP).toMatch(/SEARCH_EFFORT', value: 'thorough'/);
    expect(text).toContain('SEARCH_EFFORT=thorough');
  });

  it('states how many searches a Thorough search runs: the template\'s SEARCH_STARTS and the Denver profile\'s cap', () => {
    const { chart, text } = renderPage();
    const words: Record<string, string> = { '2': 'two', '4': 'four', '6': 'six', '8': 'eight' };
    const starts = /name: 'SEARCH_STARTS', value: '(\d+)'/.exec(BICEP)?.[1] ?? '';
    const denverCap = /search_starts_max=(\d+)/.exec(DC_PROFILES)?.[1] ?? '';
    expect(words[starts], `the page has no word for SEARCH_STARTS=${starts}`).toBeDefined();
    expect(words[denverCap], `the page has no word for the Denver cap ${denverCap}`).toBeDefined();
    expect(text).toContain(`${words[starts]} at Salt Lake City`);
    expect(text).toContain(`${words[denverCap]} at Denver`);
    expect(chart('current-system-diagram')).toContain(`${starts} searches at SLC (${denverCap} at Denver)`);
  });


  it('describes the second look of the Denver top-off by the limits the code sets', () => {
    const { text } = renderPage();
    const limit = (name: string) => Number(new RegExp(`^${name} = (\\d+)`, 'm').exec(FAR_ROUTE_TOPOFF)?.[1]);
    const words: Record<number, string> = { 7: 'seven', 8: 'eight' };
    expect(FAR_ROUTE_TOPOFF).toMatch(/^WIDE_LOOK = True/m);
    expect(text).toContain(`up to ${limit('WIDE_MAX_RECEIVERS')} nearby routes`);
    expect(words[limit('WIDE_MAX_TOUCHED')], 'the page has no word for WIDE_MAX_TOUCHED').toBeDefined();
    expect(text).toContain(`letting it go to up to ${words[limit('WIDE_MAX_TOUCHED')]}`);
    expect(words[limit('WIDE_TRIES')], 'the page has no word for WIDE_TRIES').toBeDefined();
    expect(text).toContain(`tried in ${words[limit('WIDE_TRIES')]} seeded orders`);
    expect(FAR_ROUTE_TOPOFF).toMatch(/^MIN_SAVING = 1\.0/m);
    expect(text).toContain('only when it costs more than a dollar less');
  });


  it('quotes only routes the backend serves', () => {
    const { text } = renderPage();
    const served = backendRoutes();
    const quoted = [...new Set([...text.matchAll(/\/api\/[A-Za-z0-9_\-/{}]+/g)].map((match) => braces(match[0].replace(/[.,;:]+$/, ''))))];
    expect(quoted.length).toBeGreaterThan(8);
    expect(quoted.filter((path) => !served.has(path)), 'routes the page quotes but the backend does not serve').toEqual([]);
    for (const path of ['/api/sweep/{}/async', '/api/sessions/{}/events', '/api/mcp/chat/async', '/api/optimize/jobs/{}', '/api/legacy-compare/{}', '/api/activity']) {
      expect(quoted, path).toContain(path);
    }
  });

  it('describes the Activity tab by its label, the header the backend reads and the date counting starts', () => {
    const { text } = renderPage();
    expect(text).toContain('Activity tab and run origin');
    expect(raw(APP_SOURCES)).toContain("label: 'Activity'");
    expect(RUN_ORIGIN).toContain('HEADER = "X-Run-Origin"');
    expect(text).toContain('X-Run-Origin');
    expect(ACTIVITY).toContain('TRACKING_SINCE = date(2026, 11, 3)');
    expect(text).toContain('Counting starts November 3');
    expect(ACTIVITY).toContain('MAX_EVENTS = 20000');
    expect(text).toContain('up to 20,000 events');
    expect(ACTIVITY).toContain('"events_complete"');
    expect(text).toContain('events_complete: false');
    expect(ROUTER_FILES['../../../backend/src/api/activity.py']).toContain('status_code=503');
    expect(text).toContain('answers 503');
  });

  it('describes the new plan screens by the labels the app shows', () => {
    const { text } = renderPage();
    const app = raw(APP_SOURCES);
    for (const label of ['What would save a route?', 'Plan history', 'What is the naive baseline?', 'Compare with Legacy Router']) {
      expect(text, label).toContain(label);
      expect(app, `${label} is not on any screen`).toContain(label);
    }
    expect(text).not.toMatch(/no screen shows/i);
  });
});
