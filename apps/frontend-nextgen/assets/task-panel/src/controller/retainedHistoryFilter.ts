import type { ConversationRef, HistoryMessage, HistoryReader } from '../contracts';
import type { TaskListRecord } from '../data/taskClient';
import { parseTaskPanelDeclarations } from '../history/parseTaskPanelDeclarations';

const TERMINAL_TASK_STATUSES = new Set([
  'DONE',
  'SUCCESS',
  'FAILED',
  'HUNG',
  'REVIEWING',
  'CANCELLED',
]);
const CLOCK_SKEW_TOLERANCE_MS = 60_000;
const MAX_HISTORY_BOUNDARY_PAGES = 20;

export function normalizeMessageTimestampMs(value: number | undefined): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return Number.NaN;
  return value < 1e11 ? value * 1000 : value;
}

export function parseTaskTimestampMs(value: string | undefined): number {
  if (!value?.trim()) return Number.NaN;
  const normalized = value.includes('T') ? value : value.replace(' ', 'T');
  return Date.parse(normalized);
}

export function isTerminalTaskRecord(record: TaskListRecord | undefined): boolean {
  if (!record?.status) return false;
  return TERMINAL_TASK_STATUSES.has(record.status.trim().toUpperCase());
}

export function isTaskWithinRetainedWindow(
  record: TaskListRecord | undefined,
  boundary: { hasMessages: boolean; oldestTimestampMs: number; declaredTaskIds: ReadonlySet<string> },
): boolean {
  if (!record || !isTerminalTaskRecord(record)) return true;
  if (boundary.declaredTaskIds.has(record.task_id)) return true;
  const createdMs = parseTaskTimestampMs(record.gmt_create);
  if (!Number.isFinite(createdMs)) return true;
  if (!boundary.hasMessages) return false;
  if (!Number.isFinite(boundary.oldestTimestampMs)) return true;
  return createdMs >= boundary.oldestTimestampMs - CLOCK_SKEW_TOLERANCE_MS;
}

export function collectHistoryWindowStats(
  messages: readonly HistoryMessage[],
  prev: { hasMessages: boolean; oldestTimestampMs: number; declaredTaskIds: Set<string> },
): void {
  if (messages.length > 0) prev.hasMessages = true;
  for (const message of messages) {
    const ts = normalizeMessageTimestampMs(message.timestamp);
    if (Number.isFinite(ts) && (!Number.isFinite(prev.oldestTimestampMs) || ts < prev.oldestTimestampMs)) {
      prev.oldestTimestampMs = ts;
    }
    for (const tab of parseTaskPanelDeclarations(message.content)) {
      prev.declaredTaskIds.add(tab.params.taskId);
    }
  }
}

/**
 * Filter by_session task IDs against retained conversation messages.
 * Only terminal tasks with a known gmt_create are pruned when they predate all
 * retained messages (and have no <AixUI> declaration in retained messages).
 */
export async function filterTaskIdsByRetainedHistory(
  history: HistoryReader,
  conversation: ConversationRef,
  orderedIds: readonly string[],
  records: readonly TaskListRecord[],
  signal: AbortSignal,
): Promise<string[]> {
  const byId = new Map(records.map((r) => [r.task_id, r]));
  const terminalCreatedTimes = orderedIds
    .map((id) => byId.get(id))
    .filter((r): r is TaskListRecord => isTerminalTaskRecord(r))
    .map((r) => parseTaskTimestampMs(r.gmt_create))
    .filter((ms) => Number.isFinite(ms));

  if (terminalCreatedTimes.length === 0) return [...orderedIds];

  const earliestCandidateMs = Math.min(...terminalCreatedTimes);
  const stats = {
    hasMessages: false,
    oldestTimestampMs: Number.NaN,
    declaredTaskIds: new Set<string>(),
  };
  let cursor: string | null = null;
  const seenCursors = new Set<string>();
  let reachedEnd = false;

  try {
    for (let pageIndex = 0; pageIndex < MAX_HISTORY_BOUNDARY_PAGES; pageIndex++) {
      const page = await history.readPage(conversation, cursor, signal);
      if (signal.aborted) return [];
      collectHistoryWindowStats(page.messages, stats);
      if (page.nextCursor === null) {
        reachedEnd = true;
        break;
      }
      if (
        Number.isFinite(stats.oldestTimestampMs)
        && stats.oldestTimestampMs - CLOCK_SKEW_TOLERANCE_MS <= earliestCandidateMs
      ) {
        break;
      }
      if (page.nextCursor === cursor || seenCursors.has(page.nextCursor)) break;
      seenCursors.add(page.nextCursor);
      cursor = page.nextCursor;
    }
  } catch {
    // History read failure must not break authoritative by_session recovery.
    return [...orderedIds];
  }

  // If we hit the page cap without reaching the start of history, only filter
  // tasks that are proven to be within or outside the observed boundary; when
  // history wasn't exhausted, keep tasks older than the unreached tail safe.
  if (!reachedEnd && (!Number.isFinite(stats.oldestTimestampMs) || stats.oldestTimestampMs - CLOCK_SKEW_TOLERANCE_MS > earliestCandidateMs)) {
    return [...orderedIds];
  }

  return orderedIds.filter((id) => isTaskWithinRetainedWindow(byId.get(id), stats));
}
