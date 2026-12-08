/** ASCII runner path characters. Dot is intentionally also a character, not just a separator. */
function pathCharacter(code: number): boolean {
  return (code >= 65 && code <= 90) || (code >= 97 && code <= 122)
    || (code >= 48 && code <= 57) || code === 95 || code === 46 || code === 64 || code === 45;
}
function digit(code: number): boolean { return code >= 48 && code <= 57; }

/** ECMAScript WhiteSpace + LineTerminator, matching the original authoring grammar. */
function whitespace(code: number): boolean {
  return (code >= 9 && code <= 13) || code === 32 || code === 160 || code === 0x1680
    || (code >= 0x2000 && code <= 0x200a) || code === 0x2028 || code === 0x2029
    || code === 0x202f || code === 0x205f || code === 0x3000 || code === 0xfeff;
}
function skipWhitespace(value: string, at: number, end: number): number {
  while (at < end && whitespace(value.charCodeAt(at))) at++;
  return at;
}

/** Consume C+ followed by numeric brackets or a dot and C+ (C includes dot).
 * Maximal C runs are unambiguous: only '[' can end one and continue a path.
 * After a bracket the separator dot needs another C, so a[0]. is not a path,
 * but a[0].. is. Every cursor moves forward; no partition search/backtracking.
 */
function pathEnd(value: string, at: number, end: number): number {
  const start = at;
  while (at < end && pathCharacter(value.charCodeAt(at))) at++;
  if (at === start) return -1;
  while (at < end) {
    if (value[at] === '[') {
      const startDigits = ++at;
      while (at < end && digit(value.charCodeAt(at))) at++;
      if (at === startDigits || value[at] !== ']') return -1;
      at++;
    } else if (value[at] === '.') {
      const startRun = ++at;
      while (at < end && pathCharacter(value.charCodeAt(at))) at++;
      if (at === startRun) return -1;
    } else break;
  }
  return at;
}

/** One whole structured-value template, not interpolation or an expression.
 * Preserves the runner's exact v1 grammar, including permissive dots, lone
 * quotes and Number-convertible defaults. No rendering or rewriting occurs.
 * A constant number of forward scans covers the input; space is O(n) only for
 * the trimmed fallback passed to the native Number conversion. No length cap.
 */
export function isNotificationRecipientTemplate(value: string): boolean {
  let start = skipWhitespace(value, 0, value.length);
  let end = value.length;
  while (end > start && whitespace(value.charCodeAt(end - 1))) end--;
  if (!value.startsWith('{{', start) || end - start < 5 || value.slice(end - 2, end) !== '}}') return false;
  end -= 2;
  start = pathEnd(value, start + 2, end);
  if (start < 0) return false;
  if (start === end) return true;
  start = skipWhitespace(value, start, end);
  if (value[start] !== '|') return false;
  start = skipWhitespace(value, start + 1, end);
  if (!value.startsWith('default:', start)) return false;
  start = skipWhitespace(value, start + 8, end);
  if (start >= end) return false;
  // The old default capture excluded every right brace, even inside quotes.
  for (let at = start; at < end; at++) if (value[at] === '}') return false;
  const fallback = value.slice(start, end).trim();
  if (!fallback) return false;
  return (fallback.startsWith('"') && fallback.endsWith('"'))
    || (fallback.startsWith("'") && fallback.endsWith("'"))
    || fallback === 'true' || fallback === 'false'
    || !Number.isNaN(Number(fallback)) || pathEnd(fallback, 0, fallback.length) === fallback.length;
}
