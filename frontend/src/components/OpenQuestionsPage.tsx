import { forwardRef, useCallback, useEffect, useId, useImperativeHandle, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type FormEvent } from 'react';
import {
  ArrowRight,
  BookMarked,
  Check,
  ChevronDown,
  ChevronRight,
  CircleCheckBig,
  CircleDashed,
  CircleHelp,
  Download,
  File as FileIcon,
  FileSpreadsheet,
  FileText,
  Flag,
  ListChecks,
  MessageSquarePlus,
  MessageSquareText,
  MessagesSquare,
  Paperclip,
  Presentation,
  TriangleAlert,
  X,
} from 'lucide-react';
import {
  fetchOpenQuestions,
  openQuestionAttachmentUrl,
  openQuestionExportUrl,
  openQuestionMediaUrl,
  postOpenQuestionAnswer,
} from '../services/apiClient';
import type {
  OpenQuestion,
  OpenQuestionAssumption,
  OpenQuestionAssumptionKind,
  OpenQuestionAttachment,
  OpenQuestionAttachmentPolicy,
  OpenQuestionExample,
  OpenQuestionFeedback,
  OpenQuestionPart,
  OpenQuestionPriority,
  OpenQuestionRecordedAnswer,
  OpenQuestionResponse,
  OpenQuestionsResponse,
  OpenQuestionStance,
} from '../types';

type DcFilter = 'all' | 'denver' | 'slc' | 'shared';
/** Which questions the Answers picker shows: the ones still waiting on an answer, the answered ones, or both. */
type AnswerFilter = 'need' | 'answered' | 'all';

/** What we need from the reader on a question, most pressing first. Each question sits in exactly one. */
export type Bucket = 'conflict' | 'assumption' | 'partial' | 'open' | 'completed';

interface Author {
  name: string;
  org: string;
}

const HASH_PREFIX = '#questions';
const AUTHOR_KEY = 'acme.questions.author';
const NO_ATTACHMENTS: OpenQuestionAttachmentPolicy = {
  enabled: false, max_files: 0, max_file_mb: 0, max_total_mb: 0, accept: [], types: [],
};
const IMAGE_EXTENSION: Record<string, string> = {
  'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp',
};

const DC_LABEL: Record<OpenQuestion['dc'], string> = {
  denver: 'Denver · DC 05',
  slc: 'Salt Lake City',
  all: 'All DCs',
};
const DC_SHORT: Record<OpenQuestion['dc'], string> = { denver: 'Denver', slc: 'SLC', all: 'All DCs' };
const PRIORITY_LABEL: Record<OpenQuestionPriority, string> = {
  blocking: 'Blocking',
  important: 'Important',
  helpful: 'Helpful',
};
const PRIORITY_HINT: Record<OpenQuestionPriority, string> = {
  blocking: 'Stops acceptance or dispatch until it is answered.',
  important: 'Changes plans or costs; the pilot uses an assumption until it is answered.',
  helpful: 'Improves accuracy; the current assumption is low risk.',
};
const PRIORITY_RANK: Record<OpenQuestionPriority, number> = { blocking: 0, important: 1, helpful: 2 };
const PRIORITIES: readonly OpenQuestionPriority[] = ['blocking', 'important', 'helpful'];

const STATUS_LABEL: Record<Bucket, string> = {
  conflict: 'Conflicting answers',
  assumption: 'Please confirm our default',
  partial: 'Partly answered',
  open: 'Not answered yet',
  completed: 'Answered',
};
const STATUS_HINT: Record<Bucket, string> = {
  conflict: 'We were told different things. Tell us which one holds.',
  assumption: 'The pilot plans with a rule you have not confirmed. Confirm it in one click, or tell us what is different.',
  partial: 'Part of this is answered. The box lists only what is still open.',
  open: 'Nothing answered yet. The pilot plans with the assumption shown.',
  completed: 'Answered and applied. You can still add an answer if something is wrong or changes.',
};
const STATUS_ICON: Record<Bucket, typeof Flag> = {
  conflict: TriangleAlert,
  assumption: CircleHelp,
  partial: ListChecks,
  open: CircleDashed,
  completed: CircleCheckBig,
};
const OTHER_CHOICE = 'Something else';
const MAX_ANSWER = 8000;
const PART_TEXT_LIMIT = 2000;
const PART_DETAIL_LIMIT = 1000;
const RECAP_LINE = 200;
const RECAP_LINES = 4;
const RECAP_DOES = 240;
const NO_PARTS: OpenQuestionPart[] = [];
const CONFIRM_LABEL = "That's right";
const REJECT_LABEL = 'Not right';
const ASSUMPTION_CARD_TITLE: Record<OpenQuestionAssumptionKind, string> = {
  working: 'We are assuming this until you tell us otherwise',
  unconfirmed_default: 'Our default, not yet confirmed',
};
const STANCE_TAG: Record<OpenQuestionStance, string> = { confirm: 'Confirmed', reject: 'Disagrees' };

export function questionIdFromHash(hash: string): string | undefined {
  if (!hash.startsWith(HASH_PREFIX)) return undefined;
  const id = decodeURIComponent(hash.slice(HASH_PREFIX.length).replace(/^\//, ''));
  return id || undefined;
}

/** A background paragraph that starts with this names answers we hold that disagree. */
export const CONFLICT_PREFIX = 'Conflicting information:';

export function conflictsOf(question: Pick<OpenQuestion, 'context'>): string[] {
  return question.context
    .filter(paragraph => paragraph.startsWith(CONFLICT_PREFIX))
    .map(paragraph => paragraph.slice(CONFLICT_PREFIX.length).trim());
}

function backgroundOf(question: Pick<OpenQuestion, 'context'>): string[] {
  return question.context.filter(paragraph => !paragraph.startsWith(CONFLICT_PREFIX));
}

/** Completed wins, then conflicts, then assumptions, so the list leads with what needs the reader most. */
export function bucketOf(question: Pick<OpenQuestion, 'status' | 'context' | 'assumption' | 'user_answered'>): Bucket {
  if (question.status === 'answered' || question.user_answered) return 'completed';
  if (conflictsOf(question).length > 0) return 'conflict';
  if (question.assumption) return 'assumption';
  return question.status === 'partially_answered' ? 'partial' : 'open';
}

/** What is still open on a question: the parts a reader answers. A partly answered one always lists them, an open one may. */
export function openPartsOf(question: Pick<OpenQuestion, 'status' | 'remaining'>): OpenQuestionPart[] {
  return question.status === 'answered' ? NO_PARTS : question.remaining ?? NO_PARTS;
}

/** What the reader picked and wrote for one open part. */
export interface PartValue {
  choice: string;
  detail: string;
}
const EMPTY_PART: PartValue = { choice: '', detail: '' };

/** The text saved for a partly answered question: a block for each part answered, then anything else. */
export function composeAnswer(parts: OpenQuestionPart[], values: PartValue[], extra: string): string {
  const blocks: string[] = [];
  parts.forEach((part, index) => {
    const value = values[index] ?? EMPTY_PART;
    const said = [value.choice, value.detail.trim().replace(/\n/g, '\n   ')].filter(Boolean).join(' — ');
    if (said) blocks.push(`${index + 1}. ${part.ask}\n   Answer: ${said}`);
  });
  const rest = extra.trim();
  if (rest) blocks.push(blocks.length ? `Anything else: ${rest}` : rest);
  return blocks.join('\n\n');
}

function clip(text: string, limit: number): string {
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  const space = cut.lastIndexOf(' ');
  return `${(space > limit * 0.6 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

function readAuthor(): Author {
  try {
    const saved = JSON.parse(localStorage.getItem(AUTHOR_KEY) || '{}');
    return {
      name: typeof saved.name === 'string' ? saved.name : '',
      org: typeof saved.org === 'string' ? saved.org : '',
    };
  } catch {
    return { name: '', org: '' };
  }
}

function rememberAuthor(author: Author) {
  try {
    localStorage.setItem(AUTHOR_KEY, JSON.stringify({ name: author.name.trim(), org: author.org.trim() }));
  } catch { /* storage may be unavailable; the answer is already saved */ }
}

function formatWhen(iso: string): string {
  const when = new Date(iso);
  return Number.isNaN(when.getTime())
    ? iso
    : when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.round(size / 1024)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot >= 0 ? name.slice(dot).toLowerCase() : '';
}

/** Whether the question is answered (either baked into the catalog or answered in the app during this cycle). */
function isCompleted(question: OpenQuestion): boolean {
  return question.status === 'answered' || Boolean(question.user_answered);
}

function matchesDc(question: OpenQuestion, dc: DcFilter): boolean {
  if (dc === 'all') return true;
  if (dc === 'shared') return question.dc === 'all';
  return question.dc === dc;
}

function passesAnswers(question: OpenQuestion, filter: AnswerFilter): boolean {
  if (filter === 'need') return !isCompleted(question);
  if (filter === 'answered') return isCompleted(question);
  return true;
}

interface Filters {
  dc: DcFilter;
  priority: OpenQuestionPriority | 'all';
  answers: AnswerFilter;
}

/** What the three pickers leave in the list. */
function showsQuestion(question: OpenQuestion, filters: Filters): boolean {
  return matchesDc(question, filters.dc)
    && (filters.priority === 'all' || question.priority === filters.priority)
    && passesAnswers(question, filters.answers);
}

/** SLC-R47 reads Q47 and DEN-R10 reads D10. */
function shortOf(id: string): string {
  return id.split('-')[1] ?? id;
}

function formatDay(isoDay: string): string {
  const day = new Date(`${isoDay}T12:00:00`);
  return Number.isNaN(day.getTime()) ? isoDay : day.toLocaleDateString([], { dateStyle: 'medium' });
}

function DocumentIcon({ name }: { name: string }) {
  const extension = extensionOf(name);
  if (extension === '.xlsx' || extension === '.csv') return <FileSpreadsheet size={16} aria-hidden />;
  if (extension === '.pptx') return <Presentation size={16} aria-hidden />;
  if (extension === '.pdf' || extension === '.docx' || extension === '.txt') return <FileText size={16} aria-hidden />;
  return <FileIcon size={16} aria-hidden />;
}

function ExampleBlock({ example, number }: { example: OpenQuestionExample; number: number }) {
  // The number lets a part say "see Example 2"; the page does not otherwise name its examples.
  const label = <span className="oq-example-no">Example {number}</span>;
  if (example.image) {
    const src = openQuestionMediaUrl(example.image);
    return (
      <figure className="oq-example oq-example--image">
        <a href={src} target="_blank" rel="noreferrer" title="Open full size">
          <img src={src} alt={example.alt ?? ''} loading="lazy" />
        </a>
        <figcaption>{label} {example.caption}{example.note ? ` — ${example.note}` : ''}</figcaption>
      </figure>
    );
  }
  if (!example.table) return null;
  return (
    <figure className="oq-example">
      <figcaption>{label} {example.caption}</figcaption>
      <div className="oq-table-scroll">
        <table className="oq-table">
          <thead>
            <tr>{example.table.columns.map((column, index) => <th key={index} scope="col">{column || <span className="sr-only">Row</span>}</th>)}</tr>
          </thead>
          <tbody>
            {example.table.rows.map((row, index) => (
              <tr key={index}>{row.map((cell, cellIndex) => <td key={cellIndex}>{cell}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {example.note && <p className="oq-example-note">{example.note}</p>}
    </figure>
  );
}

function AttachmentList({ attachments }: { attachments: OpenQuestionAttachment[] }) {
  if (attachments.length === 0) return null;
  const images = attachments.filter(item => item.kind === 'image');
  const documents = attachments.filter(item => item.kind !== 'image');
  return (
    <div className="oq-attachments">
      {images.length > 0 && (
        <div className="oq-thumbs">
          {images.map(item => (
            <a key={item.id} href={openQuestionAttachmentUrl(item.id)} target="_blank" rel="noreferrer"
              className="oq-thumb" title={`${item.name} · ${formatBytes(item.size)}`}>
              <img src={openQuestionAttachmentUrl(item.id)} alt={item.name} loading="lazy" />
            </a>
          ))}
        </div>
      )}
      {documents.map(item => (
        <a key={item.id} className="oq-file" href={openQuestionAttachmentUrl(item.id)} download={item.name}>
          <DocumentIcon name={item.name} />
          <span className="oq-file-name">{item.name}</span>
          <span className="oq-file-size">{formatBytes(item.size)}</span>
        </a>
      ))}
    </div>
  );
}

function ResponseThread({ responses, heading, emptyText, questionId }: {
  responses: OpenQuestionResponse[];
  heading: string;
  emptyText: string;
  /** The question this thread belongs to; an answer given to an earlier, merged question says which. */
  questionId?: string;
}) {
  return (
    <section className="oq-thread" aria-label={heading}>
      <h3><MessagesSquare size={17} aria-hidden /> {heading} ({responses.length})</h3>
      {responses.length === 0
        ? <p className="oq-thread-empty">{emptyText}</p>
        : (
          <ol className="oq-responses">
            {responses.map(response => (
              <li key={response.id} className="oq-response">
                <div className="oq-response-meta">
                  <strong>{response.author_name}</strong>
                  {response.author_org && <span>{response.author_org}</span>}
                  {response.stance && (
                    <span className={`oq-stance oq-stance--${response.stance}`}>
                      {response.stance === 'confirm' ? <Check size={12} aria-hidden /> : <X size={12} aria-hidden />}
                      {' '}{STANCE_TAG[response.stance]}
                    </span>
                  )}
                  {response.topic && <span className="oq-topic-chip">{response.topic}</span>}
                  {questionId && response.question_id && response.question_id !== questionId && (
                    <span className="oq-topic-chip" title="Given to an earlier question that now sits here">
                      Earlier {shortOf(response.question_id)}
                    </span>
                  )}
                  <time dateTime={response.created_at}>{formatWhen(response.created_at)}</time>
                </div>
                {response.answer && <p className="oq-response-text">{response.answer}</p>}
                <AttachmentList attachments={response.attachments ?? []} />
              </li>
            ))}
          </ol>
        )}
    </section>
  );
}

/** One thing still open on a partly answered question, asked on its own as a yes or no, a choice or free text. */
function PartInput({ index, part, value, onChange }: {
  index: number;
  part: OpenQuestionPart;
  value: PartValue;
  onChange: (next: PartValue) => void;
}) {
  const group = useId();
  const number = index + 1;
  const asked = <><b>{number}.</b> {part.ask}</>;
  if (part.kind === 'text') {
    return (
      <li className="oq-part oq-part--text">
        <label>
          <span className="oq-part-ask">{asked}</span>
          {part.hint && <span className="oq-part-hint">{part.hint}</span>}
          <textarea className="oq-part-input" rows={3} maxLength={PART_TEXT_LIMIT} value={value.detail}
            placeholder="Your answer" onChange={event => onChange({ ...value, detail: event.target.value })} />
        </label>
      </li>
    );
  }
  const options = part.kind === 'yes_no' ? ['Yes', 'No'] : [...(part.options ?? []), OTHER_CHOICE];
  return (
    <li className={`oq-part oq-part--${part.kind}`}>
      <fieldset>
        <legend className="oq-part-ask">{asked}</legend>
        {part.hint && <span className="oq-part-hint">{part.hint}</span>}
        <div className="oq-part-options">
          {options.map(option => (
            <label key={option} className={value.choice === option ? 'active' : ''}>
              <input type="radio" name={group} checked={value.choice === option}
                onChange={() => onChange({ ...value, choice: option })} />
              <span>{option}</span>
            </label>
          ))}
        </div>
        <textarea className="oq-part-input" rows={2} maxLength={PART_DETAIL_LIMIT} value={value.detail}
          aria-label={`Detail for part ${number}`}
          placeholder={value.choice === OTHER_CHOICE ? 'Tell us what applies (required)' : 'Add detail (optional)'}
          onChange={event => onChange({ ...value, detail: event.target.value })} />
        {value.choice && (
          <button type="button" className="oq-more" onClick={() => onChange({ ...value, choice: '' })}>
            Clear my choice
          </button>
        )}
      </fieldset>
    </li>
  );
}

interface PendingFile {
  key: string;
  file: File;
  preview?: string;
}

/** Lets the assumption card hand the form a reply, so the form stays the one place that asks for a name and text. */
interface AnswerFormHandle {
  choose: (stance: OpenQuestionStance) => void;
}

interface AnswerFormProps {
  targetId: string;
  targetLabel: string;
  heading?: string;
  quickAnswers: string[];
  topics?: string[];
  placeholder: string;
  /** What is still open on a partly answered question; each part gets its own input. */
  parts?: OpenQuestionPart[];
  policy: OpenQuestionAttachmentPolicy;
  author: Author;
  onAuthorChange: (author: Author) => void;
  /** Offer "That's right" / "Not right" for the question's assumption. */
  offerStance?: boolean;
  onSaved: (response: OpenQuestionResponse) => void;
}

const AnswerForm = forwardRef<AnswerFormHandle, AnswerFormProps>(function AnswerForm({
  targetId, targetLabel, heading, quickAnswers, topics, placeholder, parts = NO_PARTS, policy, author, onAuthorChange, offerStance, onSaved,
}, handle) {
  const stanceGroup = useId();
  const guided = parts.length > 0;
  const [answer, setAnswer] = useState('');
  const [partValues, setPartValues] = useState<PartValue[]>(() => parts.map(() => EMPTY_PART));
  const [picked, setStance] = useState<OpenQuestionStance>();
  // A reply only carries a view where the form offers one.
  const stance = offerStance ? picked : undefined;
  const [topic, setTopic] = useState('');
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [dragging, setDragging] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const [saved, setSaved] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const answerBox = useRef<HTMLTextAreaElement>(null);
  const partsBox = useRef<HTMLOListElement>(null);
  const nameBox = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const previews = useRef<string[]>([]);

  const releasePreviews = () => {
    previews.current.forEach(url => URL.revokeObjectURL(url));
    previews.current = [];
  };

  useEffect(() => releasePreviews, []);

  useImperativeHandle(handle, () => ({
    choose(next) {
      setStance(next);
      setSaved(false);
      setError(undefined);
      form.current?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
      const answering = guided
        ? partsBox.current?.querySelector<HTMLElement>('input, textarea') ?? answerBox.current
        : answerBox.current;
      const field = next === 'reject' || author.name.trim() ? answering : nameBox.current;
      field?.focus({ preventScroll: true });
    },
  }), [author.name, guided]);

  const setPart = (index: number, next: PartValue) => {
    setSaved(false);
    setPartValues(current => current.map((value, at) => (at === index ? next : value)));
  };

  const addFiles = (incoming: File[]) => {
    if (!policy.enabled || incoming.length === 0) return;
    setSaved(false);
    const problems: string[] = [];
    const accepted: PendingFile[] = [];
    let total = files.reduce((sum, item) => sum + item.file.size, 0);
    for (const original of incoming) {
      let file = original;
      if (file.type.startsWith('image/') && (!file.name || file.name === 'image.png')) {
        const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15);
        file = new File([file], `screenshot-${stamp}${IMAGE_EXTENSION[file.type] ?? '.png'}`, { type: file.type });
      }
      if (!policy.accept.includes(extensionOf(file.name))) {
        problems.push(`${file.name}: this file type is not accepted.`);
      } else if (file.size > policy.max_file_mb * 1024 * 1024) {
        problems.push(`${file.name} is larger than ${policy.max_file_mb} MB.`);
      } else if (files.length + accepted.length >= policy.max_files) {
        problems.push(`You can attach up to ${policy.max_files} files.`);
        break;
      } else if (total + file.size > policy.max_total_mb * 1024 * 1024) {
        problems.push(`Attachments are limited to ${policy.max_total_mb} MB in total.`);
        break;
      } else {
        total += file.size;
        const preview = file.type.startsWith('image/') ? URL.createObjectURL(file) : undefined;
        if (preview) previews.current.push(preview);
        accepted.push({ key: `${file.name}-${file.size}-${Math.random().toString(36).slice(2)}`, file, preview });
      }
    }
    if (accepted.length) setFiles(current => [...current, ...accepted]);
    setError(problems.length ? problems.join(' ') : undefined);
  };

  const removeFile = (key: string) => {
    setFiles(current => {
      const removed = current.find(item => item.key === key);
      if (removed?.preview) {
        URL.revokeObjectURL(removed.preview);
        previews.current = previews.current.filter(url => url !== removed.preview);
      }
      return current.filter(item => item.key !== key);
    });
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = Array.from(event.clipboardData?.files ?? []).filter(file => file.type.startsWith('image/'));
    if (pasted.length === 0 || !policy.enabled) return;
    if (!event.clipboardData.getData('text/plain')) event.preventDefault();
    addFiles(pasted);
  };

  const onDrop = (event: DragEvent<HTMLFormElement>) => {
    if (!event.dataTransfer?.files?.length) return;
    event.preventDefault();
    setDragging(false);
    addFiles(Array.from(event.dataTransfer.files));
  };

  const addQuickAnswer = (text: string) => {
    setSaved(false);
    setAnswer(current => (current.trim() ? `${current.trimEnd()}\n${text}` : text));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const named = author.name.trim().length > 0;
    const text = guided ? composeAnswer(parts, partValues, answer) : answer.trim();
    const unexplained = parts.findIndex((part, index) => part.kind === 'choice'
      && partValues[index]?.choice === OTHER_CHOICE && !partValues[index].detail.trim());
    if (unexplained >= 0) {
      setError(`Tell us what applies for part ${unexplained + 1}, or pick one of the choices.`);
      return;
    }
    const needsText = stance === 'reject' || (stance !== 'confirm' && files.length === 0);
    if (!named || (needsText && !text)) {
      if (stance === 'reject') {
        setError(named
          ? 'Tell us what is different, so the pilot can change it.'
          : 'Add your name and tell us what is different before saving.');
      } else if (stance === 'confirm' || (guided && text)) {
        setError('Add your name before saving.');
      } else if (guided) {
        setError('Add your name and answer at least one part before saving.');
      } else {
        setError(policy.enabled
          ? 'Add your name and an answer or attachment before saving.'
          : 'Add your name and an answer before saving.');
      }
      return;
    }
    if (text.length > MAX_ANSWER) {
      setError('That is too long to save in one go. Shorten the answers, or save them in two steps.');
      return;
    }
    setSaving(true);
    setError(undefined);
    try {
      const response = await postOpenQuestionAnswer(targetId, {
        author_name: author.name.trim(),
        author_org: author.org.trim() || undefined,
        answer: text,
        topic: topic || undefined,
        files: files.map(item => item.file),
        ...(stance ? { stance } : {}),
      });
      rememberAuthor(author);
      onSaved(response);
      setAnswer('');
      setPartValues(parts.map(() => EMPTY_PART));
      setStance(undefined);
      setTopic('');
      setFiles([]);
      releasePreviews();
      setSaved(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Your answer could not be saved. Please retry.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      ref={form}
      className={`oq-form ${dragging ? 'oq-form--drop' : ''}`}
      onSubmit={submit}
      aria-label={`Answer ${targetLabel}`}
      onDragOver={event => {
        if (!policy.enabled || !event.dataTransfer?.types?.includes('Files')) return;
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={onDrop}
    >
      {heading && <h3><MessageSquarePlus size={17} aria-hidden /> {heading}</h3>}
      {offerStance && (
        <fieldset className="oq-stance-pick" aria-describedby={stance ? `${stanceGroup}-hint` : undefined}>
          <legend>Your view on the assumption <em>(optional)</em></legend>
          <div className="oq-stance-options">
            {([
              [undefined, 'Just adding detail'],
              ['confirm', CONFIRM_LABEL],
              ['reject', REJECT_LABEL],
            ] as const).map(([value, label]) => (
              <label key={value ?? 'none'} className={stance === value ? 'active' : ''}>
                <input type="radio" name={stanceGroup} checked={stance === value}
                  onChange={() => { setStance(value); setSaved(false); setError(undefined); }} />
                {label}
              </label>
            ))}
          </div>
          {stance && (
            <p className="oq-stance-hint" id={`${stanceGroup}-hint`}>
              {stance === 'reject'
                ? 'Tell us what is different, so the pilot can change it.'
                : 'No text needed. Add your name and save to confirm; add detail if it helps.'}
            </p>
          )}
        </fieldset>
      )}
      {guided && (
        <ol className="oq-parts" ref={partsBox} aria-label="What is still open">
          {parts.map((part, index) => (
            <PartInput key={index} index={index} part={part} value={partValues[index] ?? EMPTY_PART}
              onChange={next => setPart(index, next)} />
          ))}
        </ol>
      )}
      {!guided && quickAnswers.length > 0 && (
        <div className="oq-quick" role="group" aria-label="Quick answers">
          <span className="oq-quick-label">Start from:</span>
          {quickAnswers.map(text => (
            <button type="button" key={text} className="oq-chip" onClick={() => addQuickAnswer(text)}>
              {text}
            </button>
          ))}
        </div>
      )}
      {topics && topics.length > 0 && (
        <label className="oq-field oq-field--topic">
          <span>Topic <em>(optional)</em></span>
          <select value={topic} onChange={event => setTopic(event.target.value)}>
            <option value="">Choose a topic</option>
            {topics.map(item => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
      )}
      <label className="oq-field oq-field--answer">
        <span>
          {guided
            ? <>Anything else to add <em>(optional)</em></>
            : <>Your answer{stance === 'reject' && <em> (required)</em>}</>}
        </span>
        <textarea
          ref={answerBox}
          value={answer}
          onChange={event => { setAnswer(event.target.value); setSaved(false); }}
          onPaste={onPaste}
          rows={guided ? 3 : 5}
          maxLength={MAX_ANSWER}
          aria-required={(stance === 'reject' && !guided) || undefined}
          placeholder={stance === 'reject'
            ? 'What is different, and what should the pilot do instead?'
            : guided ? 'Anything the questions above do not cover.' : placeholder}
        />
      </label>

      {policy.enabled ? (
        <div className="oq-attach">
          <div className="oq-attach-row">
            <button type="button" className="oq-attach-btn" onClick={() => fileInput.current?.click()}>
              <Paperclip size={15} aria-hidden /> Attach screenshots or documents
            </button>
            <span className="oq-attach-hint">
              Paste a screenshot (Win+Shift+S, then Ctrl+V) or drop files here · up to {policy.max_files} files,
              {' '}{policy.max_file_mb} MB each · {policy.types.join(', ')}
            </span>
            <input
              ref={fileInput}
              type="file"
              multiple
              hidden
              accept={policy.accept.join(',')}
              aria-label="Attach files"
              onChange={event => {
                addFiles(Array.from(event.target.files ?? []));
                event.target.value = '';
              }}
            />
          </div>
          {files.length > 0 && (
            <ul className="oq-pending" aria-label="Files to attach">
              {files.map(item => (
                <li key={item.key} className={item.preview ? 'oq-pending-image' : 'oq-pending-doc'}>
                  {item.preview
                    ? <img src={item.preview} alt={item.file.name} />
                    : <DocumentIcon name={item.file.name} />}
                  <span className="oq-file-name">{item.file.name}</span>
                  <span className="oq-file-size">{formatBytes(item.file.size)}</span>
                  <button type="button" className="oq-pending-remove" onClick={() => removeFile(item.key)}
                    aria-label={`Remove ${item.file.name}`}>
                    <X size={14} aria-hidden />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <p className="oq-attach-hint">Attachments are not available on this site yet; describe the issue in words.</p>
      )}

      <div className="oq-form-row">
        <label className="oq-field">
          <span>Name</span>
          <input
            ref={nameBox}
            value={author.name}
            onChange={event => onAuthorChange({ ...author, name: event.target.value })}
            maxLength={80}
            autoComplete="name"
          />
        </label>
        <label className="oq-field">
          <span>Team or company <em>(optional)</em></span>
          <input
            value={author.org}
            onChange={event => onAuthorChange({ ...author, org: event.target.value })}
            maxLength={80}
            autoComplete="organization"
          />
        </label>
        <button type="submit" className="oq-submit" disabled={saving}>
          {saving ? 'Saving…' : 'Save answer'}
        </button>
      </div>
      {error && <p className="oq-form-error" role="alert"><TriangleAlert size={15} aria-hidden /> {error}</p>}
      {saved && (
        <p className="oq-form-saved" role="status">
          <CircleCheckBig size={15} aria-hidden /> Saved. Thank you — you can add another answer at any time.
        </p>
      )}
    </form>
  );
});

/** What the pilot assumes while a question is open, with a one-click way to confirm or dispute it. */
function AssumptionCard({ question, assumption, author, onSaved, onDisagree, onNeedName }: {
  question: OpenQuestion;
  assumption: OpenQuestionAssumption;
  author: Author;
  onSaved: (response: OpenQuestionResponse) => void;
  onDisagree: () => void;
  onNeedName: () => void;
}) {
  const headingId = useId();
  const [saving, setSaving] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState<string>();

  const confirm = async () => {
    setConfirmed(false);
    setError(undefined);
    if (!author.name.trim()) {
      onNeedName();
      return;
    }
    setSaving(true);
    try {
      const response = await postOpenQuestionAnswer(question.id, {
        author_name: author.name.trim(),
        author_org: author.org.trim() || undefined,
        answer: '',
        stance: 'confirm',
      });
      rememberAuthor(author);
      onSaved(response);
      setConfirmed(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Your answer could not be saved. Please retry.');
    } finally {
      setSaving(false);
    }
  };

  const disagree = () => {
    setConfirmed(false);
    setError(undefined);
    onDisagree();
  };

  const Icon = assumption.kind === 'working' ? Flag : CircleHelp;
  return (
    <section className={`oq-section oq-assumption oq-assumption--${assumption.kind}`} aria-labelledby={headingId}>
      <h3 id={headingId}><Icon size={15} aria-hidden /> {ASSUMPTION_CARD_TITLE[assumption.kind]}</h3>
      <dl className="oq-assumption-facts">
        <div>
          <dt>What it changes in the plans</dt>
          <dd>{assumption.effect}</dd>
        </div>
        <div>
          <dt>If it is wrong</dt>
          <dd>{assumption.if_wrong}</dd>
        </div>
      </dl>
      <p className="oq-assumption-since">Noted on {formatDay(assumption.since)}</p>
      {assumption.kind === 'working' && (
        <p className="oq-assumption-note">
          Plans flag every route this touches. Turn it off with Working assumptions in Plan setup.
        </p>
      )}
      <div className="oq-assumption-actions">
        <button type="button" className="oq-assume-btn oq-assume-btn--confirm" onClick={confirm} disabled={saving}>
          <Check size={15} aria-hidden /> {saving ? 'Saving…' : CONFIRM_LABEL}
        </button>
        <button type="button" className="oq-assume-btn oq-assume-btn--reject" onClick={disagree} disabled={saving}>
          <X size={15} aria-hidden /> {REJECT_LABEL}
        </button>
      </div>
      {error && <p className="oq-form-error" role="alert"><TriangleAlert size={15} aria-hidden /> {error}</p>}
      {confirmed && (
        <p className="oq-form-saved" role="status">
          <CircleCheckBig size={15} aria-hidden /> Thank you. Your confirmation is saved with the answers below.
        </p>
      )}
    </section>
  );
}

/** The dated lines of a recorded answer, each short enough to scan; a long one is clipped until the reader asks for all of it. */
function recapLines(text: string, expanded: boolean): { lines: string[]; clipped: boolean } {
  const all = text.split('\n').map(line => line.trim()).filter(Boolean);
  if (expanded) return { lines: all, clipped: false };
  const shown = all.slice(0, RECAP_LINES).map(line => clip(line, RECAP_LINE));
  return { lines: shown, clipped: all.length > RECAP_LINES || shown.some((line, index) => line !== all[index]) };
}

/** What we were told so far, short enough to scan before the parts still open; the rest is one click away. */
function RecordedRecap({ record }: { record: OpenQuestionRecordedAnswer }) {
  const [expanded, setExpanded] = useState(false);
  const told = recapLines(record.answer, expanded);
  const does = expanded ? record.applied : clip(record.applied, RECAP_DOES);
  const clipped = told.clipped || does !== record.applied;
  return (
    <div className="oq-remaining-told">
      <h4>What we were told · {record.answered_by}, {formatDay(record.answered_on)}</h4>
      <ul className="oq-told-lines">
        {told.lines.map((line, index) => <li key={index}>{line}</li>)}
      </ul>
      <p><strong>What the pilot does now:</strong> {does}</p>
      {(clipped || expanded) && (
        <button type="button" className="oq-more" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
          {expanded ? 'Show less' : 'Read it in full'}
        </button>
      )}
    </div>
  );
}

/** One word for where a question stands, with how many parts are left to answer. */
function StatusChip({ question }: { question: OpenQuestion }) {
  const bucket = bucketOf(question);
  const Icon = STATUS_ICON[bucket];
  const left = bucket === 'completed' ? 0 : openPartsOf(question).length;
  const label = left > 0 ? `${STATUS_LABEL[bucket]} · ${left} ${bucket === 'open' ? 'to answer' : 'left'}` : STATUS_LABEL[bucket];
  return (
    <span className={`oq-status oq-status--${bucket}`} title={STATUS_HINT[bucket]}>
      <Icon size={12} aria-hidden /> {label}
    </span>
  );
}

/** Q43 and Q55 read "Q43 and Q55"; a longer list reads "Q5, Q6 and Q7". */
function listOf(items: string[]): string {
  return items.length < 3 ? items.join(' and ') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

function QuestionDetail({ question, policy, author, onAuthorChange, onSaved, nextOpenId, onSelectQuestion }: {
  question: OpenQuestion;
  policy: OpenQuestionAttachmentPolicy;
  author: Author;
  onAuthorChange: (author: Author) => void;
  onSaved: (response: OpenQuestionResponse) => void;
  nextOpenId?: string;
  onSelectQuestion?: (id: string) => void;
}) {
  const answered = question.status === 'answered';
  const completedNow = isCompleted(question);
  const record = question.recorded_answer;
  const conflicts = conflictsOf(question);
  const background = backgroundOf(question);
  const assumption = question.assumption;
  const parts = openPartsOf(question);
  // A partly answered question that lists what is still open gets a box with those parts, in place of the plain form at the end.
  const guided = parts.length > 0;
  const form = useRef<AnswerFormHandle>(null);
  const answerForm = (
    <AnswerForm
      // Keyed by its question so each one starts empty; the AssumptionCard has its own key.
      key={`answer-${question.id}`}
      ref={form}
      targetId={question.id}
      targetLabel={question.short_id}
      heading={guided ? undefined : answered ? 'Correct or add to this answer' : 'Add an answer'}
      quickAnswers={question.quick_answers}
      parts={parts}
      placeholder={answered
        ? 'Tell us if the recorded answer or what the pilot now does is wrong, or add detail.'
        : 'Answer in your own words. Add numbers, store codes or examples where they help.'}
      policy={policy}
      author={author}
      onAuthorChange={onAuthorChange}
      offerStance={Boolean(assumption)}
      onSaved={onSaved}
    />
  );
  const assumptionCard = assumption && (
    <AssumptionCard
      key={question.id}
      question={question}
      assumption={assumption}
      author={author}
      onSaved={onSaved}
      onDisagree={() => form.current?.choose('reject')}
      onNeedName={() => form.current?.choose('confirm')}
    />
  );
  const backgroundSection = background.length > 0 && (
    <section className="oq-section">
      <h3>Background</h3>
      {background.map((paragraph, index) => <p key={index}>{paragraph}</p>)}
    </section>
  );
  return (
    <article className="oq-detail" aria-labelledby="oq-detail-title">
      <div className="oq-detail-head">
        <div className="oq-badges">
          <span className="oq-id">{question.short_id}</span>
          <span className={`oq-dc oq-dc--${question.dc}`}>{DC_LABEL[question.dc]}</span>
          {!completedNow && (
            <span className={`oq-priority oq-priority--${question.priority}`} title={PRIORITY_HINT[question.priority]}>
              {PRIORITY_LABEL[question.priority]}
            </span>
          )}
          <StatusChip question={question} />
        </div>
        <h2 id="oq-detail-title">{question.title}</h2>
        {question.merged && question.merged.length > 0 && (
          <p className="oq-also">Also covers earlier {question.merged.length === 1 ? 'question' : 'questions'} {listOf(question.merged.map(shortOf))}.</p>
        )}
      </div>

      {question.user_answered && !answered && (
        <div className="oq-just-completed">
          <span>
            <CircleCheckBig size={15} aria-hidden />
            <strong>Moved to Completed.</strong> Removed from the active list and your DC&apos;s outstanding count.
          </span>
          {nextOpenId && onSelectQuestion && (
            <button type="button" className="oq-next-open-btn" onClick={() => onSelectQuestion(nextOpenId)}>
              Next open question ({shortOf(nextOpenId)}) <ArrowRight size={14} aria-hidden />
            </button>
          )}
        </div>
      )}

      <p className="oq-ask">{question.question}</p>

      {conflicts.length > 0 && (
        <section className="oq-section oq-conflict" aria-label="Conflicting information">
          <h3><TriangleAlert size={15} aria-hidden /> Conflicting information</h3>
          {conflicts.map((paragraph, index) => <p key={index}>{paragraph}</p>)}
        </section>
      )}

      {/* Everything the reader needs comes first; what to answer comes last, from the assumption down. */}
      {record && guided && (
        <section className="oq-section oq-recap" aria-label="What we were told">
          <RecordedRecap key={question.id} record={record} />
        </section>
      )}

      {record && !guided && (
        <section className="oq-section oq-recorded" aria-label="Recorded answer">
          <h3>
            <CircleCheckBig size={15} aria-hidden />
            {answered ? 'Answered' : 'Answered in part'} by {record.answered_by}, {formatDay(record.answered_on)}
          </h3>
          <ul className="oq-told-lines">
            {record.answer.split('\n').map(line => line.trim()).filter(Boolean).map((line, index) => <li key={index}>{line}</li>)}
          </ul>
          <p><strong>What the pilot does now:</strong> {record.applied}</p>
          {answered && (
            <p className="oq-completed-note">
              This question is answered. You can still add an answer below if something is wrong or changes.
            </p>
          )}
        </section>
      )}

      {backgroundSection}

      <div className={`oq-pair${assumption ? ' oq-pair--single' : ''}`}>
        {!assumption && (
          <section className="oq-section oq-section--assume">
            <h3>What the pilot does today</h3>
            <p>{question.current_assumption}</p>
          </section>
        )}
        <section className="oq-section oq-section--impact">
          <h3>What your answer changes</h3>
          <p>{question.impact}</p>
        </section>
      </div>

      {question.examples.length > 0 && (
        <section className="oq-section">
          <h3>Examples</h3>
          {question.examples.map((example, index) => <ExampleBlock key={index} number={index + 1} example={example} />)}
        </section>
      )}

      <ResponseThread responses={question.responses} heading={answered ? 'Replies' : 'Answers'} questionId={question.id}
        emptyText={record ? 'No replies in the app yet.' : 'No answers yet. Yours will be the first.'} />

      {assumptionCard}

      {guided ? (
        <section className="oq-remaining" aria-labelledby="oq-remaining-title">
          <h3 id="oq-remaining-title">
            <ListChecks size={16} aria-hidden /> {question.status === 'open' ? 'Please answer' : 'Still to answer'} ({parts.length})
          </h3>
          {answerForm}
        </section>
      ) : answerForm}
    </article>
  );
}

function FeedbackDetail({ feedback, policy, author, onAuthorChange, onSaved }: {
  feedback: OpenQuestionFeedback;
  policy: OpenQuestionAttachmentPolicy;
  author: Author;
  onAuthorChange: (author: Author) => void;
  onSaved: (response: OpenQuestionResponse) => void;
}) {
  return (
    <article className="oq-detail oq-detail--feedback" aria-labelledby="oq-detail-title">
      <div className="oq-detail-head">
        <div className="oq-badges">
          <span className="oq-id oq-id--feedback"><MessageSquareText size={13} aria-hidden /> Feedback</span>
          <span className="oq-dc oq-dc--all">Any DC</span>
        </div>
        <h2 id="oq-detail-title">{feedback.title}</h2>
      </div>
      <p className="oq-ask">{feedback.prompt}</p>
      {feedback.suggestions.length > 0 && (
        <section className="oq-section">
          <h3>For example</h3>
          <ul className="oq-suggestions">
            {feedback.suggestions.map(item => <li key={item}>{item}</li>)}
          </ul>
        </section>
      )}
      <ResponseThread responses={feedback.responses} heading="Feedback"
        emptyText="No feedback yet. Anything you share here reaches the Microsoft team." />
      <AnswerForm
        key={feedback.id}
        targetId={feedback.id}
        targetLabel="general feedback"
        heading="Share feedback"
        quickAnswers={[]}
        topics={feedback.topics}
        placeholder="What did you notice? Where in the pilot, and what did you expect instead?"
        policy={policy}
        author={author}
        onAuthorChange={onAuthorChange}
        onSaved={onSaved}
      />
    </article>
  );
}

/** One row of the list: where it is and how urgent, the title, and one line on where the question stands. */
function QuestionRow({ question, active, onSelect }: {
  question: OpenQuestion;
  active: boolean;
  onSelect: (id: string) => void;
}) {
  const completed = isCompleted(question);
  return (
    <button type="button"
      className={`oq-list-item ${completed ? 'oq-list-item--answered' : ''} ${active ? 'active' : ''}`}
      aria-current={active ? 'true' : undefined}
      onClick={() => onSelect(question.id)}>
      <span className="oq-list-top">
        <span className="oq-id">{question.short_id}</span>
        <span className={`oq-dc oq-dc--${question.dc}`}>{DC_SHORT[question.dc]}</span>
        {!completed && (
          <span className={`oq-priority oq-priority--${question.priority}`} title={PRIORITY_HINT[question.priority]}>
            {PRIORITY_LABEL[question.priority]}
          </span>
        )}
        {question.responses.length > 0 && (
          <span className="oq-count" aria-label={`${question.responses.length} answers`}>
            <MessagesSquare size={12} aria-hidden /> {question.responses.length}
          </span>
        )}
      </span>
      <span className="oq-list-title">{question.title}</span>
      <StatusChip question={question} />
    </button>
  );
}

/** A row of choices that narrow the list, each with how many questions it would show. */
function Picker<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: readonly { value: T; label: string; count: number }[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="oq-pick">
      <span className="oq-pick-label">{label}</span>
      <div className="oq-segment" role="group" aria-label={label}>
        {options.map(option => (
          <button type="button" key={option.value} aria-pressed={value === option.value}
            className={value === option.value ? 'active' : ''} onClick={() => onChange(option.value)}>
            {option.label} <span className="oq-segment-count">{option.count}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export default function OpenQuestionsPage() {
  const [data, setData] = useState<OpenQuestionsResponse>();
  const [error, setError] = useState<string>();
  const [dc, setDc] = useState<DcFilter>('all');
  const [priority, setPriority] = useState<OpenQuestionPriority | 'all'>('all');
  const [answers, setAnswers] = useState<AnswerFilter>('need');
  const [showCompleted, setShowCompleted] = useState(false);
  const [author, setAuthor] = useState(readAuthor);
  const [selectedId, setSelectedId] = useState<string | undefined>(() => questionIdFromHash(window.location.hash));
  const revealed = useRef(false);
  const syncedTargetRef = useRef<string | undefined>(undefined);

  const load = useCallback(() => {
    setError(undefined);
    fetchOpenQuestions()
      .then(setData)
      .catch(reason => setError(reason instanceof Error ? reason.message : 'Questions could not be loaded.'));
  }, []);

  useEffect(load, [load]);

  useEffect(() => {
    const onHash = () => {
      const id = questionIdFromHash(window.location.hash);
      if (id) setSelectedId(id);
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const questions = data?.questions ?? [];
  const feedback = data?.feedback ?? null;
  const policy = data?.attachment_policy ?? NO_ATTACHMENTS;
  const byId = useMemo(() => new Map(questions.map(question => [question.id, question])), [questions]);
  // A link to an earlier question that was folded into another opens the one it became.
  const leadOf = useMemo(
    () => new Map(questions.flatMap(question => (question.merged ?? []).map(old => [old, question.id] as const))),
    [questions],
  );
  const resolve = useCallback((id: string) => leadOf.get(id) ?? id, [leadOf]);

  // A link opens its question even when the pickers would hide its row: widen them, and the row shows.
  // Only run once per navigated target id so saving an answer never un-hides completed questions.
  useEffect(() => {
    if (!data || !selectedId) return;
    const resolved = resolve(selectedId);
    if (syncedTargetRef.current === resolved) return;
    syncedTargetRef.current = resolved;
    const target = byId.get(resolved);
    if (target && !showsQuestion(target, { dc, priority, answers })) {
      setDc('all'); setPriority('all'); setAnswers('all');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, selectedId]);

  // Scroll the list to the open question once, so a link from a plan shows its row.
  useEffect(() => {
    if (!data || revealed.current) return;
    revealed.current = true;
    window.setTimeout(() => document.querySelector('.oq-list-item.active')?.scrollIntoView?.({ block: 'nearest' }), 0);
  }, [data]);

  // Most severe first, then in the catalog's importance order (a question it leaves out follows the ranked ones, in
  // catalog order); answered questions come last. Nothing here favors a distribution center.
  const visible = useMemo(() => {
    const place = new Map((data?.importance_order ?? []).map((id, index) => [id, index] as const));
    const importance = (question: OpenQuestion) => place.get(question.id) ?? place.size;
    return questions
      .filter(question => showsQuestion(question, { dc, priority, answers }))
      .sort((a, b) => (isCompleted(a) ? 3 : PRIORITY_RANK[a.priority]) - (isCompleted(b) ? 3 : PRIORITY_RANK[b.priority])
        || importance(a) - importance(b));
  }, [questions, data, dc, priority, answers]);

  const completedMatching = useMemo(() => {
    if (answers !== 'need') return [];
    const place = new Map((data?.importance_order ?? []).map((id, index) => [id, index] as const));
    const importance = (question: OpenQuestion) => place.get(question.id) ?? place.size;
    return questions
      .filter(question => isCompleted(question)
        && matchesDc(question, dc)
        && (priority === 'all' || question.priority === priority))
      .sort((a, b) => Number(Boolean(b.user_answered)) - Number(Boolean(a.user_answered)) || importance(a) - importance(b));
  }, [questions, data, dc, priority, answers]);

  const feedbackSelected = Boolean(feedback && selectedId === feedback.id);
  const selected = feedbackSelected
    ? undefined
    : (selectedId && byId.get(resolve(selectedId))) || visible[0] || completedMatching[0];

  const select = (id: string) => {
    const lead = resolve(id);
    syncedTargetRef.current = lead;
    setSelectedId(lead);
    if (byId.has(lead) && !visible.some(item => item.id === lead) && !(showCompleted && completedMatching.some(item => item.id === lead))) {
      setDc('all'); setPriority('all'); setAnswers('all');
    }
    window.history.replaceState(null, '', `${HASH_PREFIX}/${encodeURIComponent(lead)}`);
    document.querySelector('.oq-detail')?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
  };

  const selectFromCompletedDrawer = (id: string) => {
    const lead = resolve(id);
    syncedTargetRef.current = lead;
    setSelectedId(lead);
    window.history.replaceState(null, '', `${HASH_PREFIX}/${encodeURIComponent(lead)}`);
    document.querySelector('.oq-detail')?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
  };

  const addResponse = (response: OpenQuestionResponse) => {
    if (!(feedback && feedback.id === response.question_id)) {
      const lead = resolve(response.question_id);
      syncedTargetRef.current = lead;
      setSelectedId(lead);
    }
    setData(current => {
      if (!current) return current;
      const isFeedbackPost = Boolean(current.feedback && current.feedback.id === response.question_id);
      return {
        ...current,
        response_count: current.response_count + 1,
        feedback: isFeedbackPost && current.feedback
          ? { ...current.feedback, responses: [...current.feedback.responses, response] }
          : current.feedback,
        questions: current.questions.map(question => (question.id === response.question_id
          ? {
            ...question,
            user_answered: !isFeedbackPost ? true : question.user_answered,
            responses: [...question.responses, response],
          }
          : question)),
      };
    });
  };

  if (error) {
    return (
      <div className="page oq-page">
        <div className="oq-load-error" role="alert">
          <TriangleAlert size={18} aria-hidden />
          <div>
            <strong>Questions could not be loaded.</strong>
            <p>{error}</p>
            <button type="button" className="oq-submit" onClick={load}>Try again</button>
          </div>
        </div>
      </div>
    );
  }
  if (!data) return <p role="status" className="oq-loading">Loading questions…</p>;

  const stillOpen = questions.filter(question => !isCompleted(question));
  const numbers = {
    open: stillOpen.length,
    blocking: stillOpen.filter(question => question.priority === 'blocking').length,
    answered: questions.length - stillOpen.length,
  };
  // What a picker button would leave in the list, given the other two pickers.
  const count = (change: Partial<Filters>) => questions.filter(question => (
    showsQuestion(question, { dc, priority, answers, ...change })
  )).length;
  // DC counts always reflect outstanding (unanswered) questions so each DC can manage directly to zero.
  const openCountForDc = (targetDc: DcFilter) => stillOpen.filter(question => (
    matchesDc(question, targetDc) && (priority === 'all' || question.priority === priority)
  )).length;
  const hasSharedQuestions = questions.some(question => question.dc === 'all');
  const dcOptions: { value: DcFilter; label: string; count: number }[] = [
    { value: 'all', label: 'All', count: openCountForDc('all') },
    { value: 'denver', label: 'Denver', count: openCountForDc('denver') },
    { value: 'slc', label: 'SLC', count: openCountForDc('slc') },
    ...(hasSharedQuestions ? [{ value: 'shared' as const, label: 'All DCs', count: openCountForDc('shared') }] : []),
  ];
  const nextOpenQuestion = visible.find(item => item.id !== selected?.id);
  const severityOptions: { value: OpenQuestionPriority | 'all'; label: string; count: number }[] = [
    { value: 'all', label: 'All', count: count({ priority: 'all' }) },
    ...PRIORITIES.map(level => ({ value: level, label: PRIORITY_LABEL[level], count: count({ priority: level }) })),
  ];
  const answerOptions: { value: AnswerFilter; label: string; count: number }[] = [
    { value: 'need', label: 'Need an answer', count: count({ answers: 'need' }) },
    { value: 'answered', label: 'Answered', count: count({ answers: 'answered' }) },
    { value: 'all', label: 'All', count: count({ answers: 'all' }) },
  ];

  return (
    <div className="page oq-page">
      <section className="oq-bar" aria-labelledby="oq-title">
        <div className="oq-bar-main">
          <div className="oq-bar-text">
            <p className="oq-eyebrow">Open questions · updated {data.updated}</p>
            <h1 id="oq-title">Questions for Acme</h1>
            <p className="oq-bar-intro">{data.intro}</p>
          </div>
          <dl className="oq-bar-numbers">
            <div className="oq-bar-number">
              <dt>Open</dt><dd>{numbers.open}</dd><dd className="oq-bar-caption">need an answer</dd>
            </div>
            <div className="oq-bar-number oq-bar-number--blocking">
              <dt>Blocking</dt><dd>{numbers.blocking}</dd><dd className="oq-bar-caption">stop acceptance or dispatch</dd>
            </div>
            <div className="oq-bar-number oq-bar-number--done">
              <dt>Answered</dt><dd>{numbers.answered}</dd><dd className="oq-bar-caption">of {questions.length}</dd>
            </div>
          </dl>
        </div>
        <div className="oq-bar-picks" role="search" aria-label="Choose which questions to show">
          <Picker label="Distribution center" value={dc} options={dcOptions} onChange={setDc} />
          <Picker label="Severity" value={priority} options={severityOptions} onChange={setPriority} />
          <Picker label="Answers" value={answers} options={answerOptions} onChange={setAnswers} />
        </div>
      </section>

      <div className="oq-layout">
        <nav className="oq-list" aria-label="Questions">
          {feedback && (
            <button type="button" className={`oq-list-item oq-list-item--feedback ${feedbackSelected ? 'active' : ''}`}
              aria-current={feedbackSelected ? 'true' : undefined} onClick={() => select(feedback.id)}>
              <span className="oq-list-top">
                <span className="oq-id oq-id--feedback"><MessageSquareText size={12} aria-hidden /> Feedback</span>
                <span className="oq-dc oq-dc--all">Any DC</span>
                {feedback.responses.length > 0 && (
                  <span className="oq-count" aria-label={`${feedback.responses.length} feedback notes`}>
                    <MessagesSquare size={12} aria-hidden /> {feedback.responses.length}
                  </span>
                )}
              </span>
              <span className="oq-list-title">{feedback.title}</span>
            </button>
          )}
          {visible.length === 0 && (
            <p className="oq-list-empty">
              {answers === 'need' && completedMatching.length > 0 && priority === 'all'
                ? '0 outstanding questions left here — all caught up!'
                : 'No questions match these choices.'}
            </p>
          )}
          <ul>
            {visible.map(question => (
              <li key={question.id}>
                <QuestionRow question={question} active={selected?.id === question.id} onSelect={select} />
              </li>
            ))}
          </ul>
          {completedMatching.length > 0 && (
            <div className="oq-completed-drawer">
              <button
                type="button"
                className="oq-completed-toggle"
                aria-expanded={showCompleted}
                onClick={() => setShowCompleted(value => !value)}
              >
                {showCompleted ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
                <CircleCheckBig size={14} aria-hidden />
                <span>{showCompleted ? 'Hide' : 'Show'} completed ({completedMatching.length})</span>
              </button>
              {showCompleted && (
                <ul className="oq-completed-list" aria-label="Completed questions">
                  {completedMatching.map(question => (
                    <li key={question.id}>
                      <QuestionRow question={question} active={selected?.id === question.id} onSelect={selectFromCompletedDrawer} />
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </nav>

        {feedbackSelected && feedback
          ? <FeedbackDetail feedback={feedback} policy={policy} author={author} onAuthorChange={setAuthor} onSaved={addResponse} />
          : selected
            ? (
              <QuestionDetail question={selected} policy={policy} author={author}
                onAuthorChange={setAuthor} onSaved={addResponse}
                nextOpenId={nextOpenQuestion?.id} onSelectQuestion={select} />
            )
            : <div className="oq-detail oq-detail--empty"><p>Pick a question to read and answer it.</p></div>}
      </div>

      <p className="oq-foot">
        <a className="oq-export" href={openQuestionExportUrl('csv')} download>
          <Download size={14} aria-hidden /> Download all answers (CSV)
        </a>
      </p>

      {data.glossary.length > 0 && (
        <details className="oq-glossary">
          <summary><BookMarked size={16} aria-hidden /> Glossary of terms and codes ({data.glossary.length})</summary>
          <dl>
            {data.glossary.map(entry => (
              <div key={entry.term}>
                <dt>{entry.term}</dt>
                <dd>{entry.definition}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}
