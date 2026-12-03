import type { ReactNode } from 'react';

// Lightweight markdown-ish renderer for agent replies: paragraphs (blank-line
// separated), `#` headings, bullet lists (`- ` / `* ` / `• `), numbered lists
// (`1.`) including lists that directly follow a label line, and inline
// **bold**, *italic* and `code`. Text is rendered as React nodes, never as HTML.
export default function MessageBody({ content }: { content: string }) {
  const blocks: string[][] = [];
  for (const block of content.replace(/\r\n/g, '\n').split(/\n\s*\n/)) {
    const lines = block.split('\n').filter((line) => line.trim().length > 0);
    let current: string[] = [];
    for (const line of lines) {
      if (isHeading(line)) {
        if (current.length) blocks.push(current);
        blocks.push([line]);
        current = [];
      } else {
        current.push(line);
      }
    }
    if (current.length) blocks.push(current);
  }
  return <>{blocks.map((lines, index) => renderBlock(lines, index))}</>;
}

const isBullet = (line: string) => /^\s*[-*•]\s+/.test(line);
const isNumbered = (line: string) => /^\s*\d+[.)]\s+/.test(line);
const isHeading = (line: string) => /^\s*#{1,6}\s+/.test(line);

function renderBlock(lines: string[], key: number) {
  if (lines.length === 1 && isHeading(lines[0])) {
    return (
      <p key={key} className="msg-para msg-heading">
        <strong>{renderInline(lines[0].replace(/^\s*#{1,6}\s+/, ''))}</strong>
      </p>
    );
  }
  const runs: { kind: 'bullet' | 'numbered' | 'text'; lines: string[] }[] = [];
  for (const line of lines) {
    const kind = isBullet(line) ? 'bullet' : isNumbered(line) ? 'numbered' : 'text';
    const last = runs[runs.length - 1];
    if (last && last.kind === kind) last.lines.push(line);
    else runs.push({ kind, lines: [line] });
  }
  if (runs.length > 1) {
    return <div key={key} className="msg-group">{runs.map((run, index) => renderRun(run.kind, run.lines, index))}</div>;
  }
  return renderRun(runs[0].kind, runs[0].lines, key);
}

function renderRun(kind: 'bullet' | 'numbered' | 'text', lines: string[], key: number) {
  if (kind === 'bullet') {
    return (
      <ul key={key} className="msg-list">
        {lines.map((line, index) => (
          <li key={index}>{renderInline(line.replace(/^\s*[-*•]\s+/, ''))}</li>
        ))}
      </ul>
    );
  }
  if (kind === 'numbered') {
    return (
      <ol key={key} className="msg-list">
        {lines.map((line, index) => (
          <li key={index}>{renderInline(line.replace(/^\s*\d+[.)]\s+/, ''))}</li>
        ))}
      </ol>
    );
  }
  return (
    <p key={key} className="msg-para">
      {lines.map((line, index) => (
        <span key={index}>
          {renderInline(line)}
          {index < lines.length - 1 && <br />}
        </span>
      ))}
    </p>
  );
}

export function renderInline(text: string): ReactNode {
  const parts: ReactNode[] = [];
  // Order matters: try `code`, then **bold**, then *italic*.
  const pattern = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\n]+\*)/g;
  let lastIndex = 0;
  let key = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text))) {
    if (match.index > lastIndex) parts.push(text.slice(lastIndex, match.index));
    if (match[1]) parts.push(<code key={key++} className="msg-code">{match[1].slice(1, -1)}</code>);
    else if (match[2]) parts.push(<strong key={key++}>{match[2].slice(2, -2)}</strong>);
    else if (match[3]) parts.push(<em key={key++}>{match[3].slice(1, -1)}</em>);
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < text.length) parts.push(text.slice(lastIndex));
  return parts;
}
