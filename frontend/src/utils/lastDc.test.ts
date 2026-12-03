import { afterEach, describe, expect, it, vi } from 'vitest';
import { readLastDc, rememberLastDc } from './lastDc';

afterEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

describe('lastDc', () => {
  it('is nothing until a distribution center is picked, then what was picked', () => {
    expect(readLastDc()).toBeNull();
    rememberLastDc('denver');
    expect(readLastDc()).toBe('denver');
    expect(window.localStorage.getItem('acme.lastDc')).toBe('denver');
  });

  it('carries on when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(readLastDc()).toBeNull();
    expect(() => rememberLastDc('slc')).not.toThrow();
  });
});
