export interface Seat { seat: number; word: string }
export interface Task {
  kind: 'speech' | 'vote' | 'ready' | 'eulogy';
  instruction: string;
  input: unknown;
  upstream: string;
  seat: number;
  word: string;
  maxChars: number;
  allowed: number[];
  allowAbstain: boolean;
}

function jsonBoundary(text: string): number {
  let depth = 0, quoted = false, escaped = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') quoted = false;
    } else if (ch === '"') quoted = true;
    else if (ch === '{' || ch === '[') depth++;
    else if (ch === '}' || ch === ']') { if (--depth === 0) return i + 1; }
  }
  throw new Error('Invalid state machine input');
}

export function parseTask(message: unknown, previous?: Seat): Task {
  const body = message as { content: string | Array<{ type: string; text: string }> };
  let text = typeof body.content === 'string' ? body.content : body.content.filter(x => x.type === 'text').map(x => x.text).join('\n');
  if (text.startsWith('[BCS Group Context]\n')) {
    const pos = text.indexOf('\n\n[消息内容]\n');
    if (pos < 0) throw new Error('Missing message content');
    text = text.slice(pos + '\n\n[消息内容]\n'.length);
  }
  text = text.replace(/^\[from:[^\]\r\n]*\][ \t]?/, '');
  let node = '', instruction = text, input: unknown = {}, upstream = '';
  if (text.startsWith('[State Machine Task]\n')) {
    const split = text.indexOf('\n\n[Input]\n');
    if (split < 0) throw new Error('Missing input');
    node = text.slice(0, split).match(/^node_id: (\S+)$/m)?.[1] ?? '';
    const rest = text.slice(split + '\n\n[Input]\n'.length).trimStart();
    const end = jsonBoundary(rest);
    input = JSON.parse(rest.slice(0, end));
    const tail = rest.slice(end).trimStart();
    if (!tail.startsWith('[Upstream Outputs]')) throw new Error('Missing upstream');
    const delimiter = '\n\n[Instruction]\n';
    const boundary = tail.lastIndexOf(delimiter);
    if (boundary < 0) throw new Error('Missing instruction');
    upstream = tail.slice('[Upstream Outputs]'.length, boundary).trim();
    instruction = tail.slice(boundary + delimiter.length);
  }
  const ready = node === 'vote_start';
  const kind = ready ? 'ready' : /^speak_\d+$/.test(node) ? 'speech' : /^vote_\d+$/.test(node) ? 'vote' : !node && /^你在第/.test(instruction) && instruction.includes('被投出局了') ? 'eulogy' : undefined;
  if (!kind) throw new Error('Unsupported task');
  const seatMatch = instruction.match(/你是\s*(\d+)\s*号/);
  const wordMatch = instruction.match(/(?:你的词是|词是)【([^】\r\n]+)】/);
  const own = kind === 'eulogy' ? previous : seatMatch && wordMatch ? { seat: Number(seatMatch[1]), word: wordMatch[1]! } : undefined;
  if (!own && !ready) throw new Error('Missing private context');
  const candidates = instruction.match(/^可以投[：:]([^；;\r\n]*)/m)?.[1];
  let allowed = Array.from(candidates?.matchAll(/(\d+)号/g) ?? [], m => Number(m[1])).filter(n => n !== own?.seat);
  const alive = (input as { alive?: string[] }).alive;
  if (Array.isArray(alive)) { const seats = new Set(alive.map(v => Number(String(v).match(/^(\d+)号/)?.[1]))); allowed = allowed.filter(n => seats.has(n)); }
  if (kind === 'vote' && candidates === undefined) throw new Error('Missing vote candidates');
  return { kind, instruction, input, upstream, seat: own?.seat ?? 0, word: own?.word ?? '', maxChars: Number(instruction.match(/不超过\s*(\d+)\s*(?:个)?字/)?.[1] ?? (kind === 'vote' ? 10 : 25)), allowed, allowAbstain: !/禁止弃权|不能弃权/.test(instruction) };
}

export function validAnswer(answer: string, task: Task): boolean {
  if (task.kind === 'vote') {
    const match = /^我投(\d+)号$/.exec(answer);
    return match ? task.allowed.includes(Number(match[1])) : answer === '我弃权' && task.allowAbstain;
  }
  const chars = [...task.word];
  const leaks = task.word && (answer.includes(task.word) || chars.some((_, i) => i + 1 < chars.length && answer.includes(chars.slice(i, i + 2).join(''))) || chars.every(ch => answer.includes(ch)));
  return !!answer && !/[\r\n]/.test(answer) && [...answer].length <= task.maxChars && !leaks;
}
