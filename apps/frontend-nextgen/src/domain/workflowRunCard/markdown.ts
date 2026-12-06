import MarkdownIt from 'markdown-it';

const markdown = new MarkdownIt({ html: false });
const reservedOpeningTag = /^<AixUI\b[^<>]*\bcomponent\s*=\s*["']workflow\.WorkflowRunCard["'][^<>]*>/i;

function reservedTagLength(source: string): number {
  const opening = reservedOpeningTag.exec(source)?.[0];
  if (!opening || /\/\s*>$/.test(opening)) return opening?.length ?? 0;
  // Skip JSON strings (keys or values), not dangling quotes from a partial payload:
  // a dangling quote must not pair with the next component's opening attribute quote.
  const tokens = /"(?:[^"\\\r\n]|\\.)*"(?=\s*[:,}\]])|<\/AixUI>|<AixUI\b/gi;
  tokens.lastIndex = opening.length;
  let delimiterMatch: RegExpExecArray | null;
  while ((delimiterMatch = tokens.exec(source))) {
    if (delimiterMatch[0][0] === '"') continue;
    return delimiterMatch[0].startsWith('</') ? tokens.lastIndex : opening.length;
  }
  return opening.length;
}

/** Use the existing CommonMark block parser for nested/indented fences; scan code spans by exact delimiter length. */
export function workflowRunTagSpans(source: string): Array<{ start: number; end: number; raw: string }> {
  if (!source.includes('workflow.WorkflowRunCard')) return [];
  // markdown-it normalizes CR, LF and CRLF; its line maps must index the unmodified wire text.
  const offsets = [0];
  const newline = /\r\n?|\n/g;
  while (newline.exec(source)) offsets.push(newline.lastIndex);
  const tokens = markdown.parse(source, {});
  const inlineRanges: number[][] = [];
  let rowStart = 0,
    rowEnd = 0;
  for (const token of tokens) {
    if (token.type === 'tr_open' && token.map) {
      rowStart = offsets[token.map[0]];
      rowEnd = offsets[token.map[1]] ?? source.length;
    }
    if (token.type === 'tr_close') rowEnd = 0;
    if (token.type !== 'inline') continue;
    if (token.map) inlineRanges.push([offsets[token.map[0]], offsets[token.map[1]] ?? source.length]);
    else if (rowEnd) {
      // markdown-it table cells omit line maps. Locate each cell separately, not as a whole row.
      const raw = source.includes(token.content, rowStart) ? token.content : token.content.replace(/\|/g, '\\|');
      const start = source.indexOf(raw, rowStart);
      if (start >= rowStart && start + raw.length <= rowEnd) {
        inlineRanges.push([start, start + raw.length]);
        rowStart = start + raw.length;
      }
    }
  }
  const protectedRanges = tokens
    .filter((token) => (token.type === 'fence' || token.type === 'code_block') && token.map)
    .map((token) => [offsets[token.map![0]], offsets[token.map![1]] ?? source.length]);
  const masked = source.split('');
  for (const [start, end] of protectedRanges) for (let i = start; i < end; i += 1) masked[i] = ' ';
  const visible = masked.join('');
  const spans: Array<{ start: number; end: number; raw: string }> = [];
  for (let i = 0; i < visible.length; ) {
    if (visible[i] === '\\') {
      i += 2;
      continue;
    }
    if (visible[i] === '`') {
      const opening = /^`+/.exec(visible.slice(i))![0];
      // Code spans can cross soft line breaks, never Markdown block boundaries.
      const inlineEnd = inlineRanges.find(([start, end]) => i >= start && i < end)?.[1] ?? i + opening.length;
      const delimiters = /`+/g;
      delimiters.lastIndex = i + opening.length;
      let closing: RegExpExecArray | null;
      while (
        (closing = delimiters.exec(visible)) &&
        closing.index < inlineEnd &&
        closing[0].length !== opening.length
      ) {
        /* Different runs are literal. */
      }
      i = closing && closing.index < inlineEnd ? closing.index + closing[0].length : i + opening.length;
      continue;
    }
    if (visible[i] === '<') {
      const length = reservedTagLength(visible.slice(i));
      if (length) {
        spans.push({ start: i, end: i + length, raw: source.slice(i, i + length) });
        i += length;
        continue;
      }
    }
    i += 1;
  }
  return spans;
}
