import type { Block, ChatMessage, TextBlock, ToolExecutionBlock } from '@tc-chat/core';

/**
 * Pure reconciliation helpers between HTTP history snapshots and WebSocket
 * chat.resume replay/streaming messages.
 *
 * Follows the OpenClaw session-resume contract:
 * 1. Prefer explicit native WS runId identity when history exposes it; never
 *    treat history_meta.conversationRoundId as a WS runId (different ID
 *    namespaces).
 * 2. For terminal tool-call turns, also recognize matching toolCallIds paired
 *    with complete persisted answer text.
 * 3. Without native runId, deduplicate a finished replay only when there is
 *    a unique persisted user turn with finite timestamps and a matching final
 *    answer inside the server run interval [startedAt, finalTs].
 * 4. Missing timestamps, multiple turns, conflicting native runIds or
 *    incomplete history never drop messages.
 */

export const RESUME_MESSAGE_ID_PREFIX = 'resume:';

/** Tolerance for async history flush after the WS final event (ms). */
const POST_FINAL_FLUSH_SLACK_MS = 2_000;

export interface ResumedRunIdentity {
  runId: string;
  messageId: string;
  startedAt?: number;
  finalTs?: number;
  terminal?: boolean;
}

export function buildResumeMessageId(runId: string): string {
  return `${RESUME_MESSAGE_ID_PREFIX}${runId}`;
}

export function isResumedMessage(message: ChatMessage): boolean {
  const extra = message.extra as Record<string, unknown> | undefined;
  return extra?.resumedRun === true || message.id.startsWith(RESUME_MESSAGE_ID_PREFIX);
}

/**
 * Extracts only a WS-namespace runId from a message.
 *
 * History mappers copy history_meta.conversationRoundId into extra.runId for
 * legacy UI consumers, even though conversationRoundId belongs to a separate
 * history-plugin UUID namespace. Ignore that mirrored value unless backed by
 * an explicit nativeRunId (from DTO run_id) or produced by a resumed WS run.
 */
export function extractMessageRunId(message: ChatMessage): string | null {
  const extra = message.extra as Record<string, unknown> | undefined;
  if (!extra) return null;
  if (typeof extra.nativeRunId === 'string' && extra.nativeRunId.trim()) {
    return extra.nativeRunId.trim();
  }
  if (typeof extra.runId === 'string' && extra.runId.trim()) {
    const runId = extra.runId.trim();
    const roundId =
      typeof extra.conversationRoundId === 'string' ? extra.conversationRoundId.trim() : '';
    if (extra.resumedRun !== true && roundId && roundId === runId) {
      return null;
    }
    return runId;
  }
  return null;
}

function hasVisiblePayload(message: ChatMessage): boolean {
  if (typeof message.content === 'string' && message.content.trim().length > 0) return true;
  return Array.isArray(message.blocks) && message.blocks.length > 0;
}

function extractNumberMeta(message: ChatMessage, key: string): number | undefined {
  const extra = message.extra as Record<string, unknown> | undefined;
  const value = extra?.[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function extractToolCallIds(messages: ChatMessage[]): Set<string> {
  const ids = new Set<string>();
  for (const message of messages) {
    if (!Array.isArray(message.blocks)) continue;
    for (const block of message.blocks as Block[]) {
      if (block.type !== 'tool_execution') continue;
      const steps = (block as ToolExecutionBlock).steps;
      if (!Array.isArray(steps)) continue;
      for (const step of steps) {
        if (typeof step?.id === 'string' && step.id.trim() && !step.id.startsWith('tool-')) {
          ids.add(step.id.trim());
        }
      }
    }
  }
  return ids;
}

/**
 * Extracts text from the trailing contiguous text block(s) after the last
 * tool_execution block, falling back to message.content when no blocks exist.
 */
function extractTrailingTextFromBlocks(blocks: Block[] | undefined, fallbackContent: string): string {
  if (!Array.isArray(blocks) || blocks.length === 0) return fallbackContent.trim();
  const tailParts: string[] = [];
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i];
    if (block.type === 'text') {
      const text = (block as TextBlock).content;
      if (typeof text === 'string') tailParts.push(text);
    } else if (block.type === 'tool_execution') {
      break;
    }
  }
  if (tailParts.length === 0) return '';
  return tailParts.reverse().join('').trim();
}

function extractTrailingTextFromMessages(messages: ChatMessage[]): string {
  const tailParts: string[] = [];
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i];
    const blocks = message.blocks as Block[] | undefined;
    if (Array.isArray(blocks) && blocks.length > 0) {
      let hitTool = false;
      for (let j = blocks.length - 1; j >= 0; j -= 1) {
        const block = blocks[j];
        if (block.type === 'text') {
          const text = (block as TextBlock).content;
          if (typeof text === 'string') tailParts.push(text);
        } else if (block.type === 'tool_execution') {
          hitTool = true;
          break;
        }
      }
      if (hitTool) break;
    } else if (typeof message.content === 'string' && message.content) {
      tailParts.push(message.content);
    }
  }
  return tailParts.reverse().join('').trim();
}

function hasAnySharedId(left: Set<string>, right: Set<string>): boolean {
  for (const id of left) {
    if (right.has(id)) return true;
  }
  return false;
}

function findIdentityMatchIndex(
  messages: ChatMessage[],
  runId: string,
  excludeMessageId?: string,
): number {
  if (!runId) return -1;
  return messages.findIndex((message) => {
    if (message.role !== 'assistant') return false;
    if (excludeMessageId && message.id === excludeMessageId) return false;
    return message.id === runId || extractMessageRunId(message) === runId;
  });
}

interface PersistedTurn {
  user: ChatMessage;
  assistants: ChatMessage[];
}

function collectPersistedTurns(messages: ChatMessage[]): PersistedTurn[] {
  const turns: PersistedTurn[] = [];
  let current: PersistedTurn | null = null;
  for (const message of messages) {
    if (isResumedMessage(message)) continue;
    if (message.role === 'user') {
      current = { user: message, assistants: [] };
      turns.push(current);
    } else if (message.role === 'assistant' && current) {
      current.assistants.push(message);
    }
  }
  return turns;
}

function hasFiniteTimestamp(message: ChatMessage): message is ChatMessage & { createdAt: number } {
  return typeof message.createdAt === 'number' && Number.isFinite(message.createdAt);
}

function hasConflictingNativeRunId(assistants: ChatMessage[], runId: string): boolean {
  if (!runId) return false;
  return assistants.some((assistant) => {
    const nativeId = extractMessageRunId(assistant);
    return nativeId !== null && nativeId !== runId;
  });
}

function matchesPersistedTurnAnswer(
  persistedAssistants: ChatMessage[],
  resumedMessage: ChatMessage,
  resumedToolIds: Set<string>,
): boolean {
  const persistedToolIds = extractToolCallIds(persistedAssistants);
  const sharedToolCall = resumedToolIds.size > 0 && hasAnySharedId(resumedToolIds, persistedToolIds);
  const resumedFullText = (resumedMessage.content ?? '').trim();
  const persistedFullText = persistedAssistants.map((message) => message.content ?? '').join('').trim();
  const resumedTrailingText = extractTrailingTextFromBlocks(
    resumedMessage.blocks as Block[] | undefined,
    resumedMessage.content ?? '',
  );
  const persistedTrailingText = extractTrailingTextFromMessages(persistedAssistants);

  if (resumedToolIds.size === 0 && persistedToolIds.size === 0) {
    return resumedFullText !== '' && persistedFullText === resumedFullText;
  }

  if (resumedFullText === '') {
    return sharedToolCall;
  }
  if (persistedFullText === resumedFullText) {
    return true;
  }
  if (resumedTrailingText !== '' && persistedTrailingText === resumedTrailingText) {
    return true;
  }
  return false;
}

/**
 * Matches a completed tool-call replay against persisted history using unique
 * LLM toolCallIds paired with complete persisted answer text.
 */
function hasPersistedToolTurnMatch(
  messages: ChatMessage[],
  resumedMessage: ChatMessage,
  run: ResumedRunIdentity,
): boolean {
  const isTerminalStatus =
    resumedMessage.status === 'done' ||
    (run.terminal === true && (resumedMessage.status === 'aborted' || resumedMessage.status === 'error'));
  if (!isTerminalStatus) return false;

  const resumedToolIds = extractToolCallIds([resumedMessage]);
  if (resumedToolIds.size === 0) return false;

  const turns = collectPersistedTurns(messages);
  const matchingTurns = turns.filter((turn) => {
    if (turn.assistants.length === 0) return false;
    if (hasConflictingNativeRunId(turn.assistants, run.runId)) return false;
    const persistedToolIds = extractToolCallIds(turn.assistants);
    return hasAnySharedId(resumedToolIds, persistedToolIds);
  });
  if (matchingTurns.length !== 1) return false;
  return matchesPersistedTurnAnswer(matchingTurns[0].assistants, resumedMessage, resumedToolIds);
}

/**
 * Conservative fallback deduplication when persisted history omits native run_id.
 * Requires a unique persisted user turn with finite timestamps and a matching
 * final answer within the server run interval (accounting for second-level
 * history timestamp granularity and minor post-final persistence lag).
 */
function hasExactPersistedAnswerInRunInterval(
  messages: ChatMessage[],
  resumedMessage: ChatMessage,
  run: ResumedRunIdentity,
): boolean {
  const isTerminalStatus =
    resumedMessage.status === 'done' ||
    (run.terminal === true && (resumedMessage.status === 'aborted' || resumedMessage.status === 'error'));
  if (!isTerminalStatus) return false;

  const resumedToolIds = extractToolCallIds([resumedMessage]);
  const targetText = (resumedMessage.content ?? '').trim();
  if (!targetText && resumedToolIds.size === 0) return false;
  if (
    typeof run.startedAt !== 'number' ||
    !Number.isFinite(run.startedAt) ||
    typeof run.finalTs !== 'number' ||
    !Number.isFinite(run.finalTs) ||
    run.finalTs < run.startedAt
  ) {
    return false;
  }

  const lowerBound = Math.floor(run.startedAt / 1000) * 1000;
  const upperBound = Math.ceil(run.finalTs / 1000) * 1000 + POST_FINAL_FLUSH_SLACK_MS;
  const turns = collectPersistedTurns(messages);
  if (turns.length === 0) return false;

  const overlappingTurns: PersistedTurn[] = [];
  for (const turn of turns) {
    if (!hasFiniteTimestamp(turn.user)) return false;
    for (const assistant of turn.assistants) {
      if (!hasFiniteTimestamp(assistant)) return false;
    }
    const userInWindow = turn.user.createdAt >= lowerBound && turn.user.createdAt <= upperBound;
    const assistantInWindow = turn.assistants.some(
      (assistant) =>
        hasFiniteTimestamp(assistant) &&
        assistant.createdAt >= lowerBound &&
        assistant.createdAt <= upperBound,
    );
    if (userInWindow || assistantInWindow) {
      overlappingTurns.push(turn);
    }
  }

  if (overlappingTurns.length !== 1) return false;
  const [matchedTurn] = overlappingTurns;
  if (matchedTurn.assistants.length === 0) return false;
  if (hasConflictingNativeRunId(matchedTurn.assistants, run.runId)) return false;

  const allAssistantsInWindow = matchedTurn.assistants.every(
    (assistant) =>
      hasFiniteTimestamp(assistant) &&
      assistant.createdAt >= lowerBound &&
      assistant.createdAt <= upperBound,
  );
  if (!allAssistantsInWindow) return false;

  return matchesPersistedTurnAnswer(matchedTurn.assistants, resumedMessage, resumedToolIds);
}

/**
 * Prepares the current message list before an active (non-terminal) resumed
 * run begins streaming: removes any partial persisted history assistant entry
 * with the same native runId so live deltas update one canonical message.
 */
export function prepareMessagesForResumedRun(
  current: ChatMessage[],
  run: ResumedRunIdentity,
): ChatMessage[] {
  if (!run.runId) return current;
  let removed = false;
  const next = current.filter((message) => {
    if (message.role !== 'assistant' || message.id === run.messageId) return true;
    const sameRun = message.id === run.runId || extractMessageRunId(message) === run.runId;
    if (sameRun) {
      removed = true;
      return false;
    }
    return true;
  });
  return removed ? next : current;
}

/**
 * Reconciles a completed (terminal) resumed run message against the current
 * message list without duplicating already-persisted history.
 */
export function reconcileTerminalResumedMessage(
  current: ChatMessage[],
  resumedMessage: ChatMessage,
  run: ResumedRunIdentity,
): ChatMessage[] {
  if (!hasVisiblePayload(resumedMessage)) return current;

  const sameIdIndex = current.findIndex((message) => message.id === resumedMessage.id);
  if (sameIdIndex >= 0) {
    return current.map((message, index) => (index === sameIdIndex ? { ...message, ...resumedMessage } : message));
  }

  const identityMatchIndex = findIdentityMatchIndex(current, run.runId, resumedMessage.id);
  if (identityMatchIndex >= 0) {
    const existing = current[identityMatchIndex];
    if (hasVisiblePayload(existing)) return current;
    return current.map((message, index) => (index === identityMatchIndex ? resumedMessage : message));
  }

  if (hasPersistedToolTurnMatch(current, resumedMessage, run)) {
    return current;
  }

  if (hasExactPersistedAnswerInRunInterval(current, resumedMessage, run)) {
    return current;
  }

  return [...current, resumedMessage];
}

/**
 * Merges a newly fetched HTTP history snapshot with any in-flight or recently
 * settled resumed messages already present in Chat state.
 */
export function mergeHistoryWithResumedMessages(
  history: ChatMessage[],
  current: ChatMessage[],
  activeRun: ResumedRunIdentity | null,
  settledRuns?: ReadonlyMap<string, ResumedRunIdentity>,
): ChatMessage[] {
  const resumedMessages = current.filter(isResumedMessage);
  let result = activeRun ? prepareMessagesForResumedRun(history, activeRun) : [...history];

  if (resumedMessages.length === 0) return result;

  for (const resumedMsg of resumedMessages) {
    const runId =
      extractMessageRunId(resumedMsg) ??
      (activeRun?.messageId === resumedMsg.id ? activeRun.runId : '') ??
      (resumedMsg.id.startsWith(RESUME_MESSAGE_ID_PREFIX)
        ? resumedMsg.id.slice(RESUME_MESSAGE_ID_PREFIX.length)
        : '');
    const isStillActive =
      activeRun !== null &&
      (activeRun.messageId === resumedMsg.id || (runId !== '' && activeRun.runId === runId));
    const settledMeta = settledRuns?.get(resumedMsg.id) ?? (runId ? settledRuns?.get(runId) : undefined);

    const runIdentity: ResumedRunIdentity = {
      runId,
      messageId: resumedMsg.id,
      startedAt:
        extractNumberMeta(resumedMsg, 'resumeStartedAt') ??
        activeRun?.startedAt ??
        settledMeta?.startedAt,
      finalTs:
        extractNumberMeta(resumedMsg, 'resumeFinalTs') ??
        activeRun?.finalTs ??
        settledMeta?.finalTs,
      terminal: !isStillActive,
    };

    if (isStillActive) {
      result = prepareMessagesForResumedRun(result, runIdentity);
      const existingIdx = result.findIndex((message) => message.id === resumedMsg.id);
      if (existingIdx >= 0) {
        result = result.map((message, index) => (index === existingIdx ? resumedMsg : message));
      } else {
        result = [...result, resumedMsg];
      }
    } else {
      result = reconcileTerminalResumedMessage(result, resumedMsg, runIdentity);
    }
  }

  return result;
}
