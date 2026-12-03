/**
 * The cube and weight typed for one Denver run, read the way the server reads them and held to the range the DC
 * allows. Blank, or the figure the site already plans to, sends nothing and the run takes the standing figure.
 */
/** Which of the two figures a message is about. */
export type TruckFigure = 'cube' | 'weight';

const LABELS: Record<TruckFigure, { name: string; unit: string }> = {
  cube: { name: 'Truck cube', unit: 'cube' },
  weight: { name: 'Truck weight', unit: 'lb' },
};

export const formatFigure = (value: number): string => value.toLocaleString('en-US', { maximumFractionDigits: 0 });

/** A typed figure as a number: commas and spaces are dropped, blank is null and anything else that is not a number is NaN. */
export function readFigure(text: string): number | null {
  const cleaned = text.replace(/[\s,]/g, '');
  if (!cleaned) return null;
  return /^\d+(\.\d+)?$/.test(cleaned) ? Number(cleaned) : Number.NaN;
}

/** What is wrong with a typed figure, or null when it is blank or in range. */
export function figureProblem(text: string, which: TruckFigure, range: readonly [number, number]): string | null {
  const value = readFigure(text);
  if (value === null) return null;
  if (Number.isFinite(value) && value >= range[0] && value <= range[1]) return null;
  const { name, unit } = LABELS[which];
  return `${name} is a number from ${formatFigure(range[0])} to ${formatFigure(range[1])} ${unit}.`;
}

/**
 * What a run sends for one figure: undefined to take the standing figure (nothing typed, or what was typed is that figure),
 * otherwise the number. Throws for one outside the range, so the router hears it before a round trip.
 */
export function figureToSend(
  text: string, which: TruckFigure, standing: number, range: readonly [number, number],
): number | undefined {
  const problem = figureProblem(text, which, range);
  if (problem) throw new Error(problem);
  const value = readFigure(text);
  return value === null || value === standing ? undefined : value;
}
