import type { ParticipantView } from '@/domain/collaboration';
import type { ChatMessage, ToolExecutionBlock } from '@tc-chat/core';
import type { GroupTask } from './projection';
import { completeIntentId, completeTaskId } from './handles';

function object(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
}

/** Read complete JSON objects interleaved with command diagnostics. */
function stdoutObjects(text: string): unknown[] {
  const objects: unknown[] = [];
  const objectStart = /\{\s*(?=")/g;
  let start = -1;
  let depth = 0;
  let quoted = false;
  let escaped = false;
  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    if (!depth) {
      objectStart.lastIndex = index;
      const next = objectStart.exec(text);
      if (!next) break;
      start = next.index;
      index = objectStart.lastIndex - 1;
      depth = 1;
    } else if (quoted) {
      if (escaped) escaped = false;
      else if (char === '\\') escaped = true;
      else if (char === '"') quoted = false;
    } else if (char === '"') quoted = true;
    else if (char === '{') depth++;
    else if (char === '}' && --depth === 0 && index - start < 65536) {
      try {
        objects.push(JSON.parse(text.slice(start, index + 1)));
      } catch {
        // Continue scanning after a brace-delimited diagnostic.
      }
    }
  }
  return objects;
}

/** Only inspect real tool outputs, including MCP text and shell stdout wrappers. */
function receipts(value: unknown, depth = 0): Record<string, unknown>[] {
  if (depth > 5) return [];
  if (typeof value === 'string') {
    const text = value.trim().replace(/^```(?:json)?\s*\n([\s\S]*?)\n```$/, '$1');
    try {
      return receipts(JSON.parse(text), depth + 1);
    } catch {
      return stdoutObjects(text).flatMap((item) => receipts(item, depth + 1));
    }
  }
  if (Array.isArray(value)) return value.flatMap((item) => receipts(item, depth + 1));
  const record = object(value);
  if (!record) return [];
  if (record.__bcs_coordination__ === true && record.v === 2 && record.tool === 'bcs_assign_task') return [record];
  if (completeTaskId(record.task_id) && typeof record.task_ref === 'string' &&
      (record.status === 'queued' || record.status === 'dispatched') && record.__bcs_coordination__ === undefined) return [record];
  return ['stdout', 'output', 'result', 'content', 'text'].flatMap((key) => receipts(record[key], depth + 1));
}

function assignmentInput(raw: string | undefined): { assignment: boolean; mcporter?: boolean; target?: string; summary?: string } {
  if (!raw) return { assignment: false };
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    value = raw;
  }
  const input = object(value);
  if (input && typeof input.target_bot === 'string')
    return {
      assignment: true,
      target: input.target_bot,
      summary: typeof input.message === 'string' ? input.message : undefined,
    };
  const command =
    typeof value === 'string'
      ? value
      : typeof input?.command === 'string'
      ? input.command
      : typeof input?.cmd === 'string'
      ? input.cmd
      : undefined;
  if (!command || !/^\s*(?:[\w./-]+\/)?mcporter[ \t]+call[ \t]+(?:[\w.-]+\.)?bcs_assign_task(?=\s|$)/.test(command)) return { assignment: false };
  const jsonArgs = command.match(/(?:^|\s)--args\s+('([^']*)'|"((?:\\.|[^"\\])*)")/);
  if (jsonArgs) {
    try {
      const decoded = jsonArgs[2] !== undefined ? jsonArgs[2] : JSON.parse(jsonArgs[1]);
      const args = object(JSON.parse(decoded));
      if (args)
        return {
          assignment: true, mcporter: true,
          target: typeof args.target_bot === 'string' ? args.target_bot : undefined,
          summary: typeof args.message === 'string' ? args.message : undefined,
        };
    } catch {
      /* Keep the authenticated receipt even when shell arguments cannot be decoded. */
    }
  }
  const args: Record<string, string> = {};
  const fields = /(?:^|\s)(target_bot|message)=("(?:\\.|[^"\\])*"|'[^']*'|[^\s]+)/g;
  for (const match of command.matchAll(fields)) {
    const field = match[2];
    if (field.startsWith('"')) {
      try {
        args[match[1]] = JSON.parse(field);
      } catch {
        args[match[1]] = field.slice(1, -1).replace(/\\(.)/g, '$1');
      }
    } else args[match[1]] = field.startsWith("'") ? field.slice(1, -1) : field;
  }
  return { assignment: true, mcporter: true, target: args.target_bot, summary: args.message };
}

/** Legacy stored acknowledgements establish identity, never delivery or completion. */
export function projectTaskReceipts(messages: ChatMessage[], participants: ParticipantView[]): GroupTask[] {
  const tasks = new Map<string, GroupTask>();
  for (const message of messages) {
    if (message.role !== 'assistant') continue;
    for (const block of message.blocks ?? []) {
      if (block.type !== 'tool_execution') continue;
      for (const step of (block as ToolExecutionBlock).steps) {
        if (step.status === 'error') continue;
        const input = assignmentInput(step.input);
        const assignTool = /(?:^|[./_])bcs_assign_task$/.test(step.tool);
        if (!input.assignment && !assignTool) continue;
        const shellAssign = input.mcporter && /(?:^|[./_])(bash|exec|shell|terminal)$/i.test(step.tool);
        for (const receipt of receipts(step.output)) {
          const direct = receipt.__bcs_coordination__ === undefined;
          if (direct && !shellAssign && !assignTool) continue;
          const taskId = direct ? completeTaskId(receipt.task_id) : undefined;
          const intentId = direct ? undefined : completeIntentId(receipt.intent_id);
          const ref = taskId ? `T-${taskId.slice(0, 8)}` : intentId
            ? `T-${intentId.slice('bcs_intent_'.length, 'bcs_intent_'.length + 8)}`
            : typeof receipt.task_ref === 'string' && /^T-[a-f0-9]{8}$/i.test(receipt.task_ref)
            ? receipt.task_ref.toLowerCase().replace(/^t-/, 'T-')
            : undefined;
          const identity = intentId ?? taskId ?? `receipt:${message.id}:${ref}`;
          if (!ref || tasks.has(identity)) continue;
          const worker = participants.find(
            (p) => p.kind === 'bot' && (p.actorId === input.target || p.name === input.target),
          );
          tasks.set(identity, {
            taskRef: ref,
            intentId,
            taskId,
            source: 'receipt',
            summary: input.summary || '已提交的协作任务',
            workerId: worker?.actorId,
            workerName: worker?.name || input.target || '待确认',
            status: taskId && receipt.status === 'queued' ? 'queued' : 'unknown',
            queuedAt: message.createdAt,
            lastActivityAt: message.createdAt ?? 0,
            sourceMessageId: message.id,
            version: 0,
            statusNote: '已收到派发回执，等待服务端确认任务状态。',
          });
        }
      }
    }
  }
  return [...tasks.values()];
}
