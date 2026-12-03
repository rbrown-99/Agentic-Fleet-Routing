/**
 * Reads CHANGELOG.md: one `## vMAJOR.MINOR (YYYY-MM-DD[ to YYYY-MM-DD])` entry
 * per release day or feature push, a `**Theme:**` line, and `###` sections of
 * single-line bullets.
 */

export interface ChangelogSection {
  title: string;
  items: string[];
}

export interface ChangelogVersion {
  version: string;
  major: number;
  minor: number;
  start: string;
  end: string;
  theme: string;
  sections: ChangelogSection[];
}

export interface Changelog {
  intro: string;
  versions: ChangelogVersion[];
}

const HEADING = /^## (v(\d+)\.(\d+)) \((\d{4}-\d{2}-\d{2})(?: to (\d{4}-\d{2}-\d{2}))?\)\s*$/;
const DAY_MS = 24 * 60 * 60 * 1000;

export function parseChangelog(markdown: string): Changelog {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const intro: string[] = [];
  const versions: ChangelogVersion[] = [];
  let current: ChangelogVersion | undefined;
  let section: ChangelogSection | undefined;
  let inComment = false;

  for (const raw of lines) {
    const line = raw.trimEnd();
    if (inComment) {
      if (line.includes('-->')) inComment = false;
      continue;
    }
    if (line.trimStart().startsWith('<!--')) {
      // HTML comments hold notes for maintainers, not for the tab.
      inComment = !line.includes('-->');
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      current = {
        version: heading[1],
        major: Number(heading[2]),
        minor: Number(heading[3]),
        start: heading[4],
        end: heading[5] ?? heading[4],
        theme: '',
        sections: [],
      };
      versions.push(current);
      section = undefined;
      continue;
    }
    if (line.startsWith('## ')) {
      // A level-two heading that is not a version ends the current entry.
      current = undefined;
      section = undefined;
      continue;
    }
    if (!current) {
      // Only text above the first version is the intro.
      if (versions.length === 0 && !line.startsWith('# ') && line.trim()) intro.push(line.trim());
      continue;
    }
    const theme = /^\*\*Theme:\*\*\s*(.*)$/.exec(line);
    if (theme) {
      current.theme = theme[1].trim();
      continue;
    }
    if (line.startsWith('### ')) {
      section = { title: line.slice(4).trim(), items: [] };
      current.sections.push(section);
      continue;
    }
    if (section && /^[-*] /.test(line)) {
      section.items.push(line.slice(2).trim());
      continue;
    }
    if (section && section.items.length && /^\s+\S/.test(raw)) {
      section.items[section.items.length - 1] += ` ${line.trim()}`;
      continue;
    }
    // A plain line, such as "Not deployed.", counts as an item too.
    if (section && line.trim()) section.items.push(line.trim());
  }
  return { intro: intro.join(' '), versions };
}

export function compareVersions(a: string, b: string): number {
  const [aMajor, aMinor] = a.replace(/^v/, '').split('.').map(Number);
  const [bMajor, bMinor] = b.replace(/^v/, '').split('.').map(Number);
  return aMajor - bMajor || aMinor - bMinor;
}

function days(start: string, end: string): number {
  return Math.round((Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / DAY_MS) + 1;
}

/** The changelog rules from the POC starter template, as a list of problems. */
export function validateChangelog(changelog: Changelog): string[] {
  const problems: string[] = [];
  const { versions } = changelog;
  if (versions.length === 0) problems.push('No versions found.');
  versions.forEach((entry, index) => {
    const label = entry.version;
    if (!entry.theme) problems.push(`${label} has no **Theme:** line.`);
    if (Number.isNaN(Date.parse(entry.start)) || Number.isNaN(Date.parse(entry.end))) {
      problems.push(`${label} has an invalid date.`);
    }
    const span = days(entry.start, entry.end);
    if (span < 1) problems.push(`${label} ends before it starts.`);
    if (span > 3) problems.push(`${label} spans ${span} days; a version covers at most three.`);
    const titles = entry.sections.map((section) => section.title);
    for (const required of ['Highlights', 'Deployed']) {
      if (!titles.includes(required)) problems.push(`${label} has no ${required} section.`);
    }
    const highlights = entry.sections.find((section) => section.title === 'Highlights');
    if (highlights && highlights.items.length === 0) problems.push(`${label} has no highlights.`);
    const next = versions[index + 1];
    if (!next) return;
    if (entry.major === next.major && entry.minor !== next.minor + 1) {
      problems.push(`${label} comes after ${next.version}; expected v${next.major}.${next.minor + 1}.`);
    }
    if (entry.major > next.major && (entry.major !== next.major + 1 || entry.minor !== 0)) {
      problems.push(`${label} comes after ${next.version}; a new major version starts at v${next.major + 1}.0.`);
    }
    if (entry.major < next.major) problems.push(`${label} is listed above the higher ${next.version}.`);
    if (entry.start <= next.end) problems.push(`${label} overlaps or shares a date with ${next.version}.`);
  });
  return problems;
}

export function formatDateRange(start: string, end: string): string {
  const format = (value: string, options: Intl.DateTimeFormatOptions) =>
    new Date(`${value}T12:00:00`).toLocaleDateString('en-US', options);
  const full: Intl.DateTimeFormatOptions = { month: 'long', day: 'numeric', year: 'numeric' };
  if (start === end) return format(start, full);
  if (start.slice(0, 4) !== end.slice(0, 4)) return `${format(start, full)} to ${format(end, full)}`;
  if (start.slice(0, 7) !== end.slice(0, 7)) return `${format(start, { month: 'long', day: 'numeric' })} to ${format(end, full)}`;
  return `${format(start, { month: 'long', day: 'numeric' })} to ${format(end, { day: 'numeric' })}, ${end.slice(0, 4)}`;
}
