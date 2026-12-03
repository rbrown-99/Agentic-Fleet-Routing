import { describe, expect, it } from 'vitest';
import { figureProblem, figureToSend, formatFigure, readFigure } from './truckLimits';

const CUBE_RANGE: [number, number] = [1000, 2400];
const WEIGHT_RANGE: [number, number] = [20000, 50000];

describe('readFigure', () => {
  it('reads commas and spaces as part of a number and leaves blank as null', () => {
    expect(readFigure('1,850')).toBe(1850);
    expect(readFigure(' 1 850 ')).toBe(1850);
    expect(readFigure('42000')).toBe(42000);
    expect(readFigure('1850.5')).toBe(1850.5);
    expect(readFigure('')).toBeNull();
    expect(readFigure('   ')).toBeNull();
  });

  it('says NaN for anything that is not a plain number', () => {
    for (const text of ['abc', '18x50', '-1850', '1850,5.5.5', '1e3']) expect(readFigure(text)).toBeNaN();
  });
});

describe('figureProblem and figureToSend', () => {
  it('has no problem with a blank or an in-range figure, and names the range for any other', () => {
    expect(figureProblem('', 'cube', CUBE_RANGE)).toBeNull();
    expect(figureProblem('1,850', 'cube', CUBE_RANGE)).toBeNull();
    expect(figureProblem('999', 'cube', CUBE_RANGE)).toBe('Truck cube is a number from 1,000 to 2,400 cube.');
    expect(figureProblem('abc', 'weight', WEIGHT_RANGE)).toBe('Truck weight is a number from 20,000 to 50,000 lb.');
    expect(figureProblem('60000', 'weight', WEIGHT_RANGE)).toContain('20,000 to 50,000 lb');
  });

  it('sends nothing for a blank or the standing figure, and the number for another', () => {
    expect(figureToSend('', 'cube', 1850, CUBE_RANGE)).toBeUndefined();
    expect(figureToSend('1,850', 'cube', 1850, CUBE_RANGE)).toBeUndefined();
    expect(figureToSend('1,900', 'cube', 1850, CUBE_RANGE)).toBe(1900);
    expect(figureToSend('42000', 'weight', 44000, WEIGHT_RANGE)).toBe(42000);
  });

  it('throws for a figure outside its range', () => {
    expect(() => figureToSend('500', 'cube', 1850, CUBE_RANGE)).toThrow('Truck cube is a number from 1,000 to 2,400 cube.');
  });

  it('formats a figure with its thousands separator', () => {
    expect(formatFigure(1850)).toBe('1,850');
    expect(formatFigure(44000)).toBe('44,000');
  });
});
