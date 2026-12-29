import type { ChatMessage } from '@tc-chat/core';

/**
 * Pure reconciliation helpers between HTTP history snapshots and WebSocket
 * chat.resume replay/streaming messages.
 *
 * Follows the OpenClaw session-resume contract:
 * 1. Prefer explicit run/round/message identity when history exposes it.
 * 2. Without native identity, deduplicate a finished replay only when there is
 *    a unique persisted user turn with finite timestamps and an exact final
 *    answer inside the server run interval [startedAt, finalTs].
 * 3. Missing timestamps, multiple turns, conflicting IDs or incomplete history
 *    never drop messages.
 */

export const RESUME_MESSAGE_ID_PREFIX = 'resume:';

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

export function extractMessageRunId(message: ChatMessage): string | null {
  const extra = message.extra as Record<string, unknown> | undefined;
  const candidates = [extra?.runId, extra?.conversationRoundId];
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate.trim();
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

/**
 * Conservative fallback deduplication when persisted history omits run_id.
 * Requires a unique persisted user turn with finite timestamps and an exact
 * final answer within the server run interval (accounting for second-level
 * history timestamp granularity).
 */
function hasExactPersistedAnswerInRunInterval(
  messages: ChatMessage[],
  resumedMessage: ChatMessage,
  run: ResumedRunIdentity,
): boolean {
  if (resumedMessage.status !== 'done') return false;
  const targetText = (resumedMessage.content ?? '').trim();
  if (!targetText) return false;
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
  const upperBound = Math.ceil(run.finalTs / 1000) * 1000;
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
  if (matchedTurn.assistants.length !== 1) return false;

  const [assistant] = matchedTurn.assistants;
  const assistantRunId = extractMessageRunId(assistant);
  if (assistantRunId && run.runId && assistantRunId !== run.runId) return false;
  if (!hasFiniteTimestamp(assistant)) return false;
  if (assistant.createdAt < lowerBound || assistant.createdAt > upperBound) return false;
  return (assistant.content ?? '').trim() === targetText;
}

/**
 * Prepares the current message list before an active (non-terminal) resumed
 * run begins streaming: removes any partial persisted history assistant entry
 * with the same runId so live deltas update one canonical message.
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

    const runIdentity: ResumedRunIdentity = {
      runId,
      messageId: resumedMsg.id,
      startedAt: extractNumberMeta(resumedMsg, 'resumeStartedAt') ?? activeRun?.startedAt,
      finalTs: extractNumberMeta(resumedMsg, 'resumeFinalTs') ?? activeRun?.finalTs,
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
