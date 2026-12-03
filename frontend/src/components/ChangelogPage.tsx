import { Fragment, useEffect, useMemo, useState } from 'react';
import { ChevronDown, Search, Sparkle, Tag } from 'lucide-react';
import changelogText from '../../../CHANGELOG.md?raw';
import { compareVersions, formatDateRange, parseChangelog, type ChangelogVersion } from '../changelog/parse';
import { markVersionSeen } from '../changelog/seen';

interface Props {
  /** Defaults to the packaged CHANGELOG.md; tests pass their own. */
  markdown?: string;
  /** The version this browser had seen before opening the tab. */
  lastSeen?: string | null;
  onSeen?: (version: string) => void;
  onOpenQuestion?: (questionId: string) => void;
}

const HASH_PREFIX = '#changelog';
/** Shown only on request, per the changelog rules. */
const COLLAPSED_SECTIONS = new Set(['Under the hood', 'Deployed']);

type CatTone =
  | 'routing'
  | 'slc'
  | 'denver'
  | 'manual'
  | 'ui'
  | 'copilot'
  | 'questions'
  | 'exports'
  | 'cloud'
  | 'fixed'
  | 'result';

const CATEGORY_MAP: Record<string, { label: string; tone: CatTone }> = {
  routing: { label: 'Routing', tone: 'routing' },
  solver: { label: 'Routing', tone: 'routing' },
  'salt lake city': { label: 'Salt Lake City', tone: 'slc' },
  slc: { label: 'Salt Lake City', tone: 'slc' },
  denver: { label: 'Denver', tone: 'denver' },
  'manual edits': { label: 'Manual Edits', tone: 'manual' },
  editing: { label: 'Manual Edits', tone: 'manual' },
  workspace: { label: 'Workspace', tone: 'ui' },
  ui: { label: 'Workspace', tone: 'ui' },
  copilot: { label: 'Copilot', tone: 'copilot' },
  ai: { label: 'Copilot', tone: 'copilot' },
  questions: { label: 'Questions', tone: 'questions' },
  feedback: { label: 'Questions', tone: 'questions' },
  exports: { label: 'Reports & Exports', tone: 'exports' },
  reports: { label: 'Reports & Exports', tone: 'exports' },
  legacy_router: { label: 'Legacy Router Compare', tone: 'exports' },
  cloud: { label: 'Cloud & Security', tone: 'cloud' },
  security: { label: 'Cloud & Security', tone: 'cloud' },
  infra: { label: 'Cloud & Security', tone: 'cloud' },
  fixed: { label: 'Fixed', tone: 'fixed' },
  fix: { label: 'Fixed', tone: 'fixed' },
  result: { label: 'Result', tone: 'result' },
  results: { label: 'Result', tone: 'result' },
};

interface QuickFilter {
  id: string;
  label: string;
  color: string;
  tones: CatTone[];
  terms: string[];
}

const QUICK_FILTERS: QuickFilter[] = [
  { id: 'all', label: 'All updates', color: '#0052A5', tones: [], terms: [] },
  { id: 'slc', label: 'Salt Lake City', color: '#1E40AF', tones: ['slc'], terms: ['salt lake city', 'slc'] },
  { id: 'denver', label: 'Denver', color: '#B45309', tones: ['denver'], terms: ['denver'] },
  { id: 'routing', label: 'Routing Rules', color: '#15803D', tones: ['routing', 'result'], terms: ['routing', 'solver', 'cube', 'trailer', 'relay', 'doubles'] },
  { id: 'manual', label: 'Manual Edits & UI', color: '#4338CA', tones: ['manual', 'ui', 'fixed'], terms: ['manual', 'ui', 'workspace', 'demo', 'changelog'] },
  { id: 'copilot', label: 'Copilot & AI', color: '#6D28D9', tones: ['copilot', 'cloud'], terms: ['copilot', 'agent', 'mcp', 'cloud', 'security'] },
  { id: 'questions', label: 'Questions', color: '#0F766E', tones: ['questions', 'exports'], terms: ['questions', 'legacy_router', 'slc-q', 'den-d', 'all-a'] },
];

export function versionFromHash(hash: string): string | undefined {
  if (!hash.startsWith(HASH_PREFIX)) return undefined;
  const version = decodeURIComponent(hash.slice(HASH_PREFIX.length).replace(/^\//, ''));
  return version || undefined;
}

const cardId = (version: string) => `changelog-${version.replace(/\./g, '-')}`;

function parseLeadingCategory(text: string): { cat?: { label: string; tone: CatTone }; rest: string } {
  const m = /^\[([^\]]+)\]\s*(.*)$/.exec(text);
  if (!m) return { rest: text };
  const found = CATEGORY_MAP[m[1].trim().toLowerCase()];
  if (!found) return { rest: text };
  return { cat: found, rest: m[2] };
}

function detectEntryTopics(entry: ChangelogVersion): { label: string; tone: CatTone }[] {
  const seen = new Set<string>();
  const out: { label: string; tone: CatTone }[] = [];
  for (const sec of entry.sections) {
    if (COLLAPSED_SECTIONS.has(sec.title)) continue;
    for (const item of sec.items) {
      const { cat } = parseLeadingCategory(item);
      if (cat && !seen.has(cat.label)) {
        seen.add(cat.label);
        out.push(cat);
        if (out.length >= 4) return out;
      }
    }
  }
  return out;
}

function sectionToneClass(title: string): string {
  const low = title.toLowerCase();
  if (low.includes('fix')) return ' cl-section--fixed';
  if (low.includes('result') || low.includes('number')) return ' cl-section--results';
  if (low.includes('change') || low.includes('what')) return ' cl-section--changes';
  return '';
}

/** Renders **bold**, `code`, and question IDs safely; raw HTML stays text. */
function Inline({ text, onOpenQuestion }: { text: string; onOpenQuestion?: (questionId: string) => void }) {
  const { cat, rest } = parseLeadingCategory(text);
  const parts = rest.split(/(\*\*[^*]+\*\*|`[^`]+`|\b(?:SLC-Q\d+|DEN-D\d+|ALL-A\d+)\b)/g).filter(Boolean);
  return (
    <>
      {cat && <span className={`cl-cat cl-cat--${cat.tone}`}>{cat.label}</span>}
      {parts.map((part, index) => {
        if (part.startsWith('**') && part.endsWith('**')) return <strong key={index}>{part.slice(2, -2)}</strong>;
        if (part.startsWith('`') && part.endsWith('`')) return <code key={index}>{part.slice(1, -1)}</code>;
        if (/^(?:SLC-Q\d+|DEN-D\d+|ALL-A\d+)$/.test(part)) {
          return (
            <a
              key={index}
              href={`#questions/${part}`}
              className="cl-qid-chip"
              onClick={(event) => {
                if (onOpenQuestion) {
                  event.preventDefault();
                  onOpenQuestion(part);
                }
              }}
            >
              {part}
            </a>
          );
        }
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </>
  );
}

function Items({ items, onOpenQuestion }: { items: string[]; onOpenQuestion?: (questionId: string) => void }) {
  return <ul>{items.map((item, index) => <li key={index}><Inline text={item} onOpenQuestion={onOpenQuestion} /></li>)}</ul>;
}

function monthLabel(isoDay: string): string {
  return new Date(`${isoDay}T12:00:00`).toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
}

function entryHaystack(entry: ChangelogVersion): string {
  return [entry.version, entry.theme, entry.start, entry.end, ...entry.sections.flatMap((section) => [section.title, ...section.items])]
    .join(' ')
    .toLowerCase();
}

function itemMatchesFilter(item: string, entryTheme: string, filter: QuickFilter): boolean {
  if (filter.id === 'all') return true;
  const { cat } = parseLeadingCategory(item);
  if (cat) return filter.tones.includes(cat.tone);
  const low = `${entryTheme} ${item}`.toLowerCase();
  return filter.terms.some((term) => low.includes(term));
}

function projectEntryForFilter(entry: ChangelogVersion, filter: QuickFilter): { entry: ChangelogVersion; matchedItems: number } | null {
  if (filter.id === 'all') {
    const total = entry.sections
      .filter((s) => !COLLAPSED_SECTIONS.has(s.title))
      .reduce((acc, s) => acc + s.items.length, 0);
    return { entry, matchedItems: total };
  }
  let matchedItems = 0;
  const sections = entry.sections
    .map((sec) => {
      if (COLLAPSED_SECTIONS.has(sec.title)) return sec;
      const filtered = sec.items.filter((it) => itemMatchesFilter(it, entry.theme, filter));
      matchedItems += filtered.length;
      return { ...sec, items: filtered };
    })
    .filter((sec) => sec.items.length > 0);
  if (matchedItems === 0) return null;
  return { entry: { ...entry, sections }, matchedItems };
}

function matchesSearch(entry: ChangelogVersion, terms: string[]): boolean {
  if (terms.length === 0) return true;
  const haystack = entryHaystack(entry);
  return terms.every((term) => haystack.includes(term));
}

export default function ChangelogPage({ markdown = changelogText, lastSeen = null, onSeen, onOpenQuestion }: Props) {
  const changelog = useMemo(() => parseChangelog(markdown), [markdown]);
  const versions = changelog.versions;
  const current = versions[0];
  // What was seen before this visit, so New markers survive marking the current version seen.
  const [seenBefore] = useState(lastSeen);
  const [query, setQuery] = useState('');
  const [topicFilter, setTopicFilter] = useState('all');
  const [focus, setFocus] = useState<{ version: string; request: number } | undefined>(() => {
    const version = versionFromHash(window.location.hash);
    return version ? { version, request: 0 } : undefined;
  });
  const [open, setOpen] = useState<Set<string>>(() => new Set(
    [current?.version, versionFromHash(window.location.hash)].filter((value): value is string => Boolean(value)),
  ));

  useEffect(() => {
    if (!current) return;
    markVersionSeen(current.version);
    onSeen?.(current.version);
    // Once per visit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.version]);

  useEffect(() => {
    const onHash = () => {
      const version = versionFromHash(window.location.hash);
      if (!version) return;
      setQuery('');
      setTopicFilter('all');
      setOpen((previous) => new Set(previous).add(version));
      setFocus((previous) => ({ version, request: (previous?.request ?? 0) + 1 }));
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    if (!focus) return;
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    document.getElementById(cardId(focus.version))?.scrollIntoView?.({ block: 'start', behavior: reduceMotion ? 'auto' : 'smooth' });
  }, [focus]);

  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const activeFilter = QUICK_FILTERS.find((f) => f.id === topicFilter) ?? QUICK_FILTERS[0];
  const searched = useMemo(() => versions.filter((entry) => matchesSearch(entry, terms)), [versions, terms]);
  const filterCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const f of QUICK_FILTERS) {
      counts[f.id] = f.id === 'all'
        ? searched.length
        : searched.filter((entry) => projectEntryForFilter(entry, f) !== null).length;
    }
    return counts;
  }, [searched]);

  const projected = useMemo(
    () => searched
      .map((entry) => projectEntryForFilter(entry, activeFilter))
      .filter((item): item is { entry: ChangelogVersion; matchedItems: number } => item !== null),
    [searched, activeFilter],
  );
  const visible = projected.map((p) => p.entry);
  const totalMatchedItems = projected.reduce((acc, p) => acc + p.matchedItems, 0);
  const groups: { label: string; items: ChangelogVersion[] }[] = [];
  for (const entry of visible) {
    const label = monthLabel(entry.end);
    const group = groups[groups.length - 1];
    if (group && group.label === label) group.items.push(entry);
    else groups.push({ label, items: [entry] });
  }

  const toggle = (version: string) => setOpen((previous) => {
    const next = new Set(previous);
    if (next.has(version)) next.delete(version);
    else next.add(version);
    return next;
  });

  const expandAll = () => setOpen(new Set(visible.map((v) => v.version)));
  const collapseAll = () => setOpen(new Set());

  return (
    <div className="page cl-page">
      <section className="page-hero cl-hero" aria-labelledby="changelog-title">
        <p className="cl-eyebrow">Changelog</p>
        <h1 id="changelog-title">What&apos;s new in the pilot</h1>
        {changelog.intro && <p>{changelog.intro}</p>}
        {current && (
          <div className="cl-hero-meta">
            <span className="cl-current"><Tag size={14} aria-hidden /> Current version <strong>{current.version}</strong></span>
            <span>{formatDateRange(current.start, current.end)}</span>
            <span>{versions.length} versions since {formatDateRange(versions[versions.length - 1].start, versions[versions.length - 1].start)}</span>
          </div>
        )}
      </section>

      <div className="cl-toolbar" role="search">
        <label className="cl-search">
          <Search size={15} aria-hidden />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search features, fixes or question IDs"
            aria-label="Search the changelog"
          />
        </label>
        <div className="cl-toolbar-right">
          <span className="cl-count" aria-live="polite">{visible.length} of {versions.length} versions</span>
          {visible.length > 1 && (
            <div className="cl-expand-controls">
              <button type="button" className="cl-expand-btn" onClick={expandAll}>Expand all</button>
              <button type="button" className="cl-expand-btn" onClick={collapseAll}>Collapse all</button>
            </div>
          )}
        </div>
      </div>

      <div className="cl-filter-bar" role="group" aria-label="Filter updates by topic">
        {QUICK_FILTERS.map((filter) => (
          <button
            key={filter.id}
            type="button"
            aria-label={filter.label}
            className={`cl-filter-pill${topicFilter === filter.id ? ' cl-filter-pill--active' : ''}`}
            aria-pressed={topicFilter === filter.id}
            onClick={() => setTopicFilter((prev) => (prev === filter.id && filter.id !== 'all' ? 'all' : filter.id))}
          >
            {filter.id !== 'all' && <span className="cl-filter-dot" style={{ background: filter.color }} aria-hidden />}
            <span>{filter.label}</span>
            <span className="cl-pill-count" aria-hidden>{filterCounts[filter.id] ?? 0}</span>
          </button>
        ))}
      </div>

      {topicFilter !== 'all' && visible.length > 0 && (
        <div className="cl-active-filter-banner" role="status">
          <span>
            Filtered to <strong>{activeFilter.label}</strong>: showing <strong>{totalMatchedItems}</strong> matching bullet{totalMatchedItems === 1 ? '' : 's'} across <strong>{visible.length}</strong> version{visible.length === 1 ? '' : 's'}.
          </span>
          <button type="button" className="cl-clear-filter-btn" onClick={() => setTopicFilter('all')}>
            Show all updates
          </button>
        </div>
      )}

      {visible.length === 0 && <p className="cl-empty">No versions match this search.</p>}

      {groups.map((group) => (
        <section key={group.label} className="cl-month" aria-label={group.label}>
          <h2 className="cl-month-title">{group.label}</h2>
          {group.items.map((entry) => {
            const id = cardId(entry.version);
            const isCurrent = entry.version === current?.version;
            const isNew = seenBefore !== null && compareVersions(entry.version, seenBefore) > 0;
            const highlights = entry.sections.find((section) => section.title === 'Highlights');
            const details = entry.sections.filter((section) => section.title !== 'Highlights' && section.items.length > 0);
            const expanded = topicFilter !== 'all' || open.has(entry.version);
            const topics = detectEntryTopics(entry);
            return (
              <article
                key={entry.version}
                id={id}
                className={`cl-card${isCurrent ? ' cl-card--current' : ''}${focus?.version === entry.version ? ' cl-card--linked' : ''}`}
                aria-labelledby={`${id}-theme`}
              >
                <div className="cl-card-head">
                  <span className="cl-version"><Tag size={13} aria-hidden /> {entry.version}</span>
                  {isCurrent && <span className="cl-badge cl-badge--current">Current</span>}
                  {isNew && <span className="cl-badge cl-badge--new"><Sparkle size={11} aria-hidden /> New</span>}
                  <span className="cl-date">{formatDateRange(entry.start, entry.end)}</span>
                  {topics.length > 0 && (
                    <span className="cl-topic-chips" aria-label="Topics">
                      {topics.map((t) => (
                        <span key={t.label} className={`cl-cat cl-cat--${t.tone}`}>{t.label}</span>
                      ))}
                    </span>
                  )}
                  <a className="cl-anchor" href={`${HASH_PREFIX}/${entry.version}`} aria-label={`Link to ${entry.version}`}>#</a>
                </div>
                <h3 id={`${id}-theme`} className="cl-theme"><Inline text={entry.theme} onOpenQuestion={onOpenQuestion} /></h3>
                {highlights && highlights.items.length > 0 && (
                  <div className="cl-highlights"><Items items={highlights.items} onOpenQuestion={onOpenQuestion} /></div>
                )}
                {details.length > 0 && (
                  <>
                    <button
                      type="button"
                      className="cl-toggle"
                      aria-expanded={expanded}
                      aria-controls={`${id}-details`}
                      onClick={() => toggle(entry.version)}
                    >
                      {expanded ? 'Hide details' : 'Show details'}
                      <ChevronDown size={15} aria-hidden className={expanded ? 'cl-toggle-open' : undefined} />
                    </button>
                    {expanded && (
                      <div id={`${id}-details`} className="cl-details">
                        {details.map((section) => (COLLAPSED_SECTIONS.has(section.title) ? (
                          <details key={section.title} className="cl-section cl-section--more">
                            <summary>{section.title}</summary>
                            <Items items={section.items} onOpenQuestion={onOpenQuestion} />
                          </details>
                        ) : (
                          <section key={section.title} className={`cl-section${sectionToneClass(section.title)}`}>
                            <h4>{section.title}</h4>
                            <Items items={section.items} onOpenQuestion={onOpenQuestion} />
                          </section>
                        )))}
                      </div>
                    )}
                  </>
                )}
              </article>
            );
          })}
        </section>
      ))}
    </div>
  );
}
