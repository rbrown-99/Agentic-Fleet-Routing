import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ArchitectureAgent, { sourceSummary } from './ArchitectureAgent';
import ArchitecturePage from './ArchitecturePage';
import type { ArchitectureAgentStatus } from '../services/architectureAgentClient';

vi.mock('./MermaidDiagram', () => ({ default: ({ id }: { id: string }) => <div data-testid={`diagram-${id}`} /> }));
vi.mock('../services/architectureAgentClient', () => ({
  getArchitectureAgentStatus: vi.fn(),
  askArchitectureAgent: vi.fn(),
}));
import { askArchitectureAgent, getArchitectureAgentStatus } from '../services/architectureAgentClient';

const mockStatus = getArchitectureAgentStatus as unknown as ReturnType<typeof vi.fn>;
const mockAsk = askArchitectureAgent as unknown as ReturnType<typeof vi.fn>;

const status: ArchitectureAgentStatus = {
  available: true,
  reason: null,
  model: 'gpt-6-luna',
  sources: [
    { id: 'handbook', title: 'Architecture & Engineering Handbook', sections: ['§1 Start Here'], chars: 100 },
    { id: 'runtime', title: 'Live runtime facts', sections: ['settings'], chars: 10 },
  ],
  suggestions: ['What runs in Azure today?', 'What would production look like?'],
  limits: { max_turns: 16, max_chars: 4000 },
};

function openPanel() {
  fireEvent.click(screen.getByRole('button', { name: 'Ask the architecture agent' }));
  return screen.getByRole('dialog', { name: 'Architecture agent' });
}

describe('ArchitectureAgent', () => {
  beforeEach(() => {
    mockStatus.mockReset();
    mockAsk.mockReset();
    mockStatus.mockResolvedValue(structuredClone(status));
  });

  it('summarizes sources', () => {
    expect(sourceSummary(status)).toBe('Architecture & Engineering Handbook, Live runtime facts');
    expect(sourceSummary(undefined)).toBe('');
  });

  it('opens with suggestions and streams a grounded answer', async () => {
    mockAsk.mockImplementation(async (_messages, _focus, handlers) => {
      handlers.onDelta('**Today** the backend ');
      handlers.onDelta('runs on Container Apps (Handbook §4).');
      return '**Today** the backend runs on Container Apps (Handbook §4).';
    });
    render(<ArchitectureAgent />);
    const panel = openPanel();
    expect(screen.getByRole('textbox', { name: 'Ask the architecture agent' })).toHaveFocus();
    fireEvent.click(await within(panel).findByRole('button', { name: 'What runs in Azure today?' }));

    await waitFor(() => expect(within(panel).getByText(/runs on Container Apps/)).toBeInTheDocument());
    expect(within(panel).getByText('Today').tagName).toBe('STRONG');
    expect(mockAsk).toHaveBeenCalledWith(
      [{ role: 'user', content: 'What runs in Azure today?' }], undefined, expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(within(panel).getByText(/Model gpt-6-luna · Sources: Architecture & Engineering Handbook, Live runtime facts/)).toBeInTheDocument();
  });

  it('sends follow-ups with history on Enter and keeps failed answers out of history', async () => {
    mockAsk.mockRejectedValueOnce(new Error('The architecture agent could not answer (HTTP 502). Please retry.'));
    mockAsk.mockResolvedValueOnce('Production would use customer-owned subscriptions.');
    render(<ArchitectureAgent />);
    const panel = openPanel();
    const input = screen.getByRole('textbox', { name: 'Ask the architecture agent' });

    fireEvent.change(input, { target: { value: 'What runs today?' } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(mockAsk).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(await within(panel).findByText(/HTTP 502/)).toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'And in production?' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Send question' }));
    expect(await within(panel).findByText('Production would use customer-owned subscriptions.')).toBeInTheDocument();
    expect(mockAsk.mock.calls[1][0]).toEqual([
      { role: 'user', content: 'What runs today?' },
      { role: 'user', content: 'And in production?' },
    ]);
  });

  it('answers requests from the page with their section focus', async () => {
    mockAsk.mockResolvedValue('The topology shows Static Web Apps in front of FastAPI.');
    const { rerender } = render(<ArchitectureAgent request={null} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    rerender(<ArchitectureAgent request={{ id: 1, question: 'Explain the topology', focus: 'Current system topology' }} />);
    const panel = await screen.findByRole('dialog', { name: 'Architecture agent' });
    expect(within(panel).getByText('About: Current system topology')).toBeInTheDocument();
    expect(await within(panel).findByText(/Static Web Apps in front of FastAPI/)).toBeInTheDocument();
    expect(mockAsk).toHaveBeenCalledWith([{ role: 'user', content: 'Explain the topology' }], 'Current system topology', expect.anything());
  });

  it('stops an answer in progress', async () => {
    mockAsk.mockImplementation((_messages, _focus, handlers) => new Promise((_resolve, reject) => {
      handlers.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    }));
    render(<ArchitectureAgent />);
    const panel = openPanel();
    fireEvent.change(screen.getByRole('textbox', { name: 'Ask the architecture agent' }), { target: { value: 'Long question' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Send question' }));
    await act(async () => { fireEvent.click(within(panel).getByRole('button', { name: 'Stop the answer' })); });
    expect(await within(panel).findByText('Stopped.')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Send question' })).toBeInTheDocument();
  });

  it('explains when the agent is unavailable and closes on Escape', async () => {
    mockStatus.mockResolvedValue({ ...structuredClone(status), available: false, reason: 'The model endpoint is not configured on this server.' });
    render(<ArchitectureAgent />);
    openPanel();
    expect(await screen.findByRole('alert')).toHaveTextContent('not configured');
    expect(screen.getByRole('textbox', { name: 'Ask the architecture agent' })).toBeDisabled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('ArchitecturePage agent tie-in', () => {
  beforeEach(() => {
    mockStatus.mockReset();
    mockAsk.mockReset();
    mockStatus.mockResolvedValue(structuredClone(status));
    mockAsk.mockResolvedValue('It shows the DC picker and the Denver session planner.');
  });

  it('shows the new sections and asks the agent about a section', async () => {
    render(<ArchitecturePage />);
    expect(screen.getByRole('heading', { level: 2, name: 'DC profiles and routing sessions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Questions, feedback and the architecture agent' })).toBeInTheDocument();
    expect(screen.getByTestId('diagram-dc-profile-flow')).toBeInTheDocument();
    expect(screen.getByTestId('diagram-questions-agent-flow')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /^Ask the architecture agent about / })).toHaveLength(10);

    fireEvent.click(screen.getByRole('button', { name: 'Ask the architecture agent about DC profiles and routing sessions' }));
    const panel = await screen.findByRole('dialog', { name: 'Architecture agent' });
    expect(await within(panel).findByText(/Denver session planner/)).toBeInTheDocument();
    expect(mockAsk).toHaveBeenCalledWith(
      [{ role: 'user', content: 'Explain the "DC profiles and routing sessions" section: what it shows today, and what changes in production.' }],
      'DC profiles and routing sessions',
      expect.anything(),
    );
  });
});
