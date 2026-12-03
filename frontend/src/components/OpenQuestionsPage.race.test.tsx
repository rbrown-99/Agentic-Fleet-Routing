/**
 * The answer form once cleared itself in an effect that ran when it mounted. React runs such an effect from its
 * scheduler, so when the scheduler ran late (a loaded CI machine) the effect fired after a reader had started typing,
 * erased what they typed, and the save asked for an answer again. The form is now keyed by its question and keeps no
 * effect to clear it. This file makes the scheduler late on purpose, which reproduced the failure every time.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import OpenQuestionsPage from './OpenQuestionsPage';
import type { OpenQuestion, OpenQuestionsResponse } from '../types';

// React's scheduler uses setImmediate under Node; running it after a 1 ms timer is what a slow machine does.
vi.hoisted(() => {
  (globalThis as unknown as { setImmediate: (fn: (...args: unknown[]) => void, ...args: unknown[]) => unknown }).setImmediate =
    (fn, ...args) => setTimeout(() => fn(...args), 40);
});

vi.mock('../services/apiClient', () => ({
  fetchOpenQuestions: vi.fn(),
  postOpenQuestionAnswer: vi.fn(),
  openQuestionMediaUrl: (name: string) => `/api/open-questions/media/${name}`,
  openQuestionAttachmentUrl: (id: string) => `/api/open-questions/attachments/${id}`,
  openQuestionExportUrl: (format: string) => `/api/open-questions/export.${format}`,
}));
import { fetchOpenQuestions, postOpenQuestionAnswer } from '../services/apiClient';

const mockFetch = fetchOpenQuestions as unknown as ReturnType<typeof vi.fn>;
const mockPost = postOpenQuestionAnswer as unknown as ReturnType<typeof vi.fn>;

function question(overrides: Partial<OpenQuestion>): OpenQuestion {
  return {
    id: 'SLC-R09',
    short_id: 'Q09',
    dc: 'slc',
    topic: 'Relay operations',
    title: 'Should stores 22901 and 22909 relay?',
    priority: 'important',
    status: 'open',
    question: 'May both stores be added to the Boise relay list?',
    context: [],
    current_assumption: 'They are planned as direct stores.',
    impact: 'Decides which routes need a relay turn.',
    examples: [],
    quick_answers: [],
    related: [],
    source: 'Fleet operating policy',
    responses: [],
    ...overrides,
  };
}

const catalog: OpenQuestionsResponse = {
  schema_version: 'acme.open-questions/v1',
  updated: '2026-10-26',
  intro: 'Questions the pilot still needs answered.',
  glossary: [],
  response_count: 0,
  attachment_policy: { enabled: false, max_files: 0, max_file_mb: 0, max_total_mb: 0, accept: [], types: [] },
  feedback: null,
  questions: [
    question({}),
    question({ id: 'DEN-R4', short_id: 'D4', dc: 'denver', title: 'Is LUS refrigerated?', question: 'Is LUS a cooler product?' }),
  ],
};

describe('the answer form on a slow machine', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockPost.mockReset();
    mockFetch.mockResolvedValue(structuredClone(catalog));
    mockPost.mockResolvedValue({
      id: 'r1', question_id: 'SLC-R09', author_name: 'Fleet Operations', author_org: null, answer: 'Yes.',
      created_at: '2026-10-26T20:00:00Z', catalog_version: '2026-10-26',
    });
    localStorage.clear();
    window.history.replaceState(null, '', '#questions/SLC-R09');
  });
  afterEach(() => window.history.replaceState(null, '', '/'));

  it('keeps what a reader types the moment the question appears', async () => {
    render(<OpenQuestionsPage />);
    await screen.findByRole('heading', { level: 2, name: 'Should stores 22901 and 22909 relay?' });
    const form = screen.getByRole('form', { name: 'Answer Q09' });

    fireEvent.change(within(form).getByRole('textbox', { name: 'Your answer' }), { target: { value: 'Yes, both go on the Boise list.' } });
    fireEvent.change(within(form).getByRole('textbox', { name: 'Name' }), { target: { value: 'Fleet Operations' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Save answer' }));

    await waitFor(() => expect(mockPost).toHaveBeenCalledWith('SLC-R09', expect.objectContaining({
      answer: 'Yes, both go on the Boise list.', author_name: 'Fleet Operations',
    })));
  });

  it('still starts each question with an empty form', async () => {
    render(<OpenQuestionsPage />);
    await screen.findByRole('heading', { level: 2, name: 'Should stores 22901 and 22909 relay?' });
    fireEvent.change(within(screen.getByRole('form', { name: 'Answer Q09' })).getByRole('textbox', { name: 'Your answer' }), {
      target: { value: 'Half-typed thought' },
    });

    fireEvent.click(within(screen.getByRole('navigation', { name: 'Questions' })).getByText('Is LUS refrigerated?'));

    const next = await screen.findByRole('form', { name: 'Answer D4' });
    expect(within(next).getByRole('textbox', { name: 'Your answer' })).toHaveValue('');
  });
});
