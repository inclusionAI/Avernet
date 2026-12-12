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
  for (const token of tokens) {
    if (!token.map) continue;
    const start = offsets[token.map[0]],
      end = offsets[token.map[1]] ?? source.length;
    if (token.type === 'inline') inlineRanges.push([start, end]);
    if (token.type !== 'tr_open') continue;
    // Table cell tokens have no source map. Read the original row boundaries rather than
    // reconstructing Markdown from normalized cell text. markdown-it treats a pipe directly
    // after a backslash as cell content, even after multiple consecutive backslashes.
    let cellStart = start;
    for (let i = start; i < end; i++) {
      if (source[i] !== '|' || (i > start && source[i - 1] === '\\')) continue;
      if (i > cellStart) inlineRanges.push([cellStart, i]);
      cellStart = i + 1;
    }
    if (cellStart < end) inlineRanges.push([cellStart, end]);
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
