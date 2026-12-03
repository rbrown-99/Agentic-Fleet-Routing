import { describe, expect, it } from 'vitest';
import { DEFAULT_MODEL, modelLabel } from './modelLabel';

describe('modelLabel', () => {
  it('turns a deployment alias into the name people know', () => {
    expect(modelLabel('gpt-6.1-terra')).toBe('GPT-6.1 Terra');
    expect(modelLabel('GPT-6-Luna')).toBe('GPT-6 Luna');
    expect(modelLabel(' gpt-5.6-terra ')).toBe('GPT-5.6 Terra');
  });

  it('shows an alias it does not know as it is', () => {
    expect(modelLabel('custom-model')).toBe('custom-model');
  });

  it('falls back to the shipped model before the server has said', () => {
    expect(DEFAULT_MODEL).toBe('gpt-6.1-terra');
    expect(modelLabel(null)).toBe('GPT-6.1 Terra');
    expect(modelLabel(undefined)).toBe('GPT-6.1 Terra');
    expect(modelLabel('  ')).toBe('GPT-6.1 Terra');
  });
});
