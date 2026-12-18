/**
 * Presentation helpers for the chat tool-steps view.
 * Pure functions so the grouping, labels and summary can be unit tested without rendering.
 */

export type ToolStepStatus = 'running' | 'pending' | 'success' | 'error';

export interface ToolStepView {
  id: string;
  tool: string;
  title: string;
  status: ToolStepStatus;
  input?: string;
  output?: string;
  /** Seconds. Both SDK sources write milliseconds; `normalizeToolSteps` converts them. */
  duration?: number;
}

export type ToolIconKey = 'terminal' | 'file' | 'edit' | 'cog' | 'globe' | 'tool';

export interface ToolKind {
  /** Group heading once every step of this kind has finished, e.g. "已运行 2 条命令". */
  summary: (count: number) => string;
  /** Group heading while a step of this kind is still running. */
  inProgress: string;
  /** One-line verb for a single step, e.g. "已运行命令". */
  verb: string;
  icon: ToolIconKey;
}

// Wording mirrors the zh-CN copy table of the CodeFuse desktop client so both products read alike.
const KINDS: Record<string, ToolKind> = {
  exec: { summary: (n) => `已运行 ${n} 条命令`, inProgress: '正在运行命令', verb: '已运行命令', icon: 'terminal' },
  bash: { summary: (n) => `已运行 ${n} 条命令`, inProgress: '正在运行命令', verb: '已运行命令', icon: 'terminal' },
  read: { summary: (n) => `已读取 ${n} 个文件`, inProgress: '正在读取文件', verb: '已读取文件', icon: 'file' },
  write: { summary: (n) => `已编辑 ${n} 个文件`, inProgress: '正在编辑文件', verb: '已编辑文件', icon: 'edit' },
  edit: { summary: (n) => `已编辑 ${n} 个文件`, inProgress: '正在编辑文件', verb: '已编辑文件', icon: 'edit' },
  web_search: { summary: (n) => `已进行网页搜索 ${n} 次`, inProgress: '正在搜索网页', verb: '已进行网页搜索', icon: 'globe' },
  web_fetch: { summary: (n) => `已进行网页搜索 ${n} 次`, inProgress: '正在搜索网页', verb: '已进行网页搜索', icon: 'globe' },
  // Background processes are a TeamClaw-specific kind; the client copy table has no direct match.
  process: { summary: (n) => `已处理 ${n} 个后台进程`, inProgress: '正在处理后台进程', verb: '已处理后台进程', icon: 'cog' },
};

const FALLBACK_KIND: ToolKind = {
  summary: (n) => `已使用 ${n} 次工具`,
  inProgress: '正在使用工具',
  verb: '已使用工具',
  icon: 'tool',
};

export interface ToolStepGroup {
  key: string;
  icon: ToolIconKey;
  /** Heading for the group's current state: the in-progress text or the finished summary. */
  heading: string;
  running: boolean;
  steps: ToolStepView[];
}

export interface ToolStepsSummary {
  tone: 'running' | 'success' | 'error';
  text: string;
}

const ERROR_WORDS = ['error', 'failed', 'exception', '失败', '错误', '异常'];

export const kindOf = (tool: string): ToolKind => KINDS[tool.trim().toLowerCase()] ?? FALLBACK_KIND;

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;

const asText = (value: unknown): string | undefined => {
  if (value === undefined || value === null) return undefined;
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return undefined;
  }
};

/** Legacy cards carry error words in the output instead of an explicit error status. */
const inferStatus = (status: unknown, output: string | undefined): ToolStepStatus => {
  if (status === 'running' || status === 'pending' || status === 'error' || status === 'success') return status;
  const text = (output ?? '').toLowerCase();
  return ERROR_WORDS.some((word) => text.includes(word)) ? 'error' : 'success';
};

const normalizeStep = (raw: Record<string, unknown>, index: number): ToolStepView => {
  const tool = typeof raw.tool === 'string' && raw.tool ? raw.tool : 'tool';
  const output = asText(raw.output);
  // Both sources write milliseconds: the live connector (endTime - startTime) and the history parser (time * 1000).
  const durationMs = typeof raw.duration === 'number' ? raw.duration : Number(raw.duration);
  const durationSeconds = Number.isFinite(durationMs) ? Math.round(durationMs / 10) / 100 : undefined;
  return {
    id: typeof raw.id === 'string' && raw.id ? raw.id : `step-${index}`,
    tool,
    title: typeof raw.title === 'string' ? raw.title : tool,
    status: inferStatus(raw.status, output),
    input: asText(raw.input),
    output,
    duration: durationSeconds,
  };
};

/** Normalize raw steps coming from the SDK parser (block path) or from `data-steps` (tag path). */
export function normalizeToolSteps(raw: unknown[]): ToolStepView[] {
  return raw.filter(isRecord).map(normalizeStep);
}

/**
 * Steps arrive either URL-encoded in `data-steps`, as JSON text in the tag body, or not at all
 * (legacy cards only carry name/running/success/time attributes and are rendered by the SDK).
 */
export function parseToolSteps(props: Record<string, unknown>): ToolStepView[] | null {
  const candidates: unknown[] = [props['data-steps'], props.children];
  for (const candidate of candidates) {
    if (typeof candidate !== 'string' || !candidate.trim()) continue;
    let parsed: unknown = candidate;
    try {
      parsed = JSON.parse(candidate.includes('%') ? decodeURIComponent(candidate) : candidate);
    } catch {
      continue;
    }
    const list = Array.isArray(parsed) ? parsed : isRecord(parsed) && Array.isArray(parsed.steps) ? parsed.steps : null;
    if (!list) continue;
    const steps = normalizeToolSteps(list);
    if (steps.length > 0) return steps;
  }
  return null;
}

/** Group steps by tool kind, keeping the order in which each kind first appears. */
export function groupToolSteps(steps: ToolStepView[]): ToolStepGroup[] {
  const byKind = new Map<string, ToolStepView[]>();
  steps.forEach((step) => {
    const key = step.tool.trim().toLowerCase();
    const existing = byKind.get(key);
    if (existing) existing.push(step);
    else byKind.set(key, [step]);
  });
  return Array.from(byKind.entries()).map(([key, groupSteps]) => {
    const kind = kindOf(key);
    const running = groupSteps.some((step) => step.status === 'running' || step.status === 'pending');
    return {
      key,
      icon: kind.icon,
      running,
      heading: running ? kind.inProgress : kind.summary(groupSteps.length),
      steps: groupSteps,
    };
  });
}

const lastPathSegment = (text: string | undefined): string | undefined => {
  if (!text) return undefined;
  const base = text.split('/').pop() ?? text;
  return base.length > 48 ? `${base.slice(0, 45)}…` : base;
};

/**
 * Tool arguments arrive as a JSON string (the connector serialises `args`). Prefer the known
 * field for the kind, then the first string value; fall back to the raw text when it is not JSON.
 */
const argumentText = (input: string | undefined, keys: string[], allowAnyString = true): string | undefined => {
  if (!input) return undefined;
  let parsed: unknown = input;
  try {
    parsed = JSON.parse(input);
  } catch {
    return input;
  }
  if (!isRecord(parsed)) return input;
  for (const key of keys) {
    const value = parsed[key];
    if (typeof value === 'string' && value.trim()) return value;
  }
  if (!allowAnyString) return undefined;
  const firstString = Object.values(parsed).find((value): value is string => typeof value === 'string' && value.trim().length > 0);
  return firstString ?? input;
};

const shorten = (text: string | undefined) => (text && text.length > 40 ? `${text.slice(0, 37)}…` : text);

/**
 * One human-readable line per step. `title` is only the tool name, so it is never shown as the
 * target: steps without arguments (history records) simply show the verb.
 */
export function describeStep(step: ToolStepView): { text: string; target?: string } {
  const kind = kindOf(step.tool);
  const lower = step.tool.toLowerCase();
  if (lower === 'exec' || lower === 'bash') {
    const command = argumentText(step.input, ['command', 'cmd', 'script'])?.replace(/\s+/g, ' ').trim();
    return { text: kind.verb, target: command ? shorten(command) : undefined };
  }
  if (lower === 'read' || lower === 'write' || lower === 'edit') {
    // Only a real path field counts; other argument strings must never surface as a file name.
    const path = argumentText(step.input, ['path', 'file_path', 'file', 'target'], false);
    return { text: kind.verb, target: lastPathSegment(path) };
  }
  return { text: kind.verb };
}

const formatSeconds = (seconds: number | undefined) => (seconds === undefined ? '' : ` · ${seconds} 秒`);

export function summarizeToolSteps(groups: ToolStepGroup[], totalSeconds?: number): ToolStepsSummary {
  const steps = groups.flatMap((group) => group.steps);
  const done = steps.filter((step) => step.status === 'success').length;
  const errors = steps.filter((step) => step.status === 'error').length;
  const running = steps.some((step) => step.status === 'running' || step.status === 'pending');
  if (running) return { tone: 'running', text: `执行中 · 已完成 ${done}/${steps.length} 步` };
  if (errors > 0) return { tone: 'error', text: `执行异常 · ${errors} 步失败` };
  return { tone: 'success', text: `已执行 ${steps.length} 步${formatSeconds(totalSeconds)}` };
}

export const parseTotalSeconds = (value: unknown): number | undefined => {
  if (typeof value !== 'string' || !value.trim()) return undefined;
  const parsed = Number.parseFloat(value);
  return Number.isFinite(parsed) ? Math.round(parsed * 10) / 10 : undefined;
};

/** Total run time when every step reports a duration; otherwise unknown. */
export const totalDuration = (steps: ToolStepView[]): number | undefined => {
  if (steps.length === 0 || steps.some((step) => step.duration === undefined)) return undefined;
  const sum = steps.reduce((acc, step) => acc + (step.duration ?? 0), 0);
  return Math.round(sum * 10) / 10;
};
