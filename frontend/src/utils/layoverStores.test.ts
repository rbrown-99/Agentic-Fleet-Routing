import { describe, expect, it } from 'vitest';
import { layoverStoresToSend, NO_LAYOVER_STORES, readStoreNumbers, sameStores } from './layoverStores';

const STANDING = ['60', '62', '64', '67', '581', '583', '801', '824', '1438', '1554', '1892', '2004'];

describe('readStoreNumbers', () => {
  it('reads store numbers separated by commas, semicolons, spaces and line breaks', () => {
    expect(readStoreNumbers('60, 62;64 67\n581,\t583').codes).toEqual(['60', '62', '64', '67', '581', '583']);
  });

  it('reads 0062 as 62 and keeps a store once', () => {
    expect(readStoreNumbers('0062 62, 062').codes).toEqual(['62']);
  });

  it('names what is not a store number, once each', () => {
    expect(readStoreNumbers('60, Casper, R62, Casper')).toEqual({ codes: ['60'], invalid: ['Casper', 'R62'] });
  });

  it('reads nothing from an empty box', () => {
    expect(readStoreNumbers('  \n ')).toEqual({ codes: [], invalid: [] });
  });

  it('reads the word none on its own as no stores, as the server does', () => {
    expect(readStoreNumbers('none')).toEqual({ codes: [], invalid: [] });
    expect(readStoreNumbers('  None \n')).toEqual({ codes: [], invalid: [] });
    expect(readStoreNumbers('60, none')).toEqual({ codes: ['60'], invalid: ['none'] });
  });
});

describe('sameStores', () => {
  it('is true for the same stores in any order and false otherwise', () => {
    expect(sameStores([...STANDING].reverse(), STANDING)).toBe(true);
    expect(sameStores(STANDING.slice(1), STANDING)).toBe(false);
    expect(sameStores([...STANDING.slice(1), '999'], STANDING)).toBe(false);
  });
});

describe('layoverStoresToSend', () => {
  it('sends nothing until a list is typed, and nothing for a DC without a standing list', () => {
    expect(layoverStoresToSend(null, STANDING)).toBeUndefined();
    expect(layoverStoresToSend('60, 62', [])).toBeUndefined();
  });

  it('sends nothing when the typed list is the standing one', () => {
    expect(layoverStoresToSend(STANDING.join(' '), STANDING)).toBeUndefined();
  });

  it('sends the typed stores as store numbers, or the word none for no stores', () => {
    expect(layoverStoresToSend('0060, 62 60', STANDING)).toBe('60, 62');
    expect(layoverStoresToSend('', STANDING)).toBe(NO_LAYOVER_STORES);
    expect(layoverStoresToSend('  ', STANDING)).toBe('none');
    expect(layoverStoresToSend('None', STANDING)).toBe('none');
  });

  it('refuses a word that is not a store number', () => {
    expect(() => layoverStoresToSend('60, Casper', STANDING)).toThrow('"Casper" is not a store number');
  });
});
