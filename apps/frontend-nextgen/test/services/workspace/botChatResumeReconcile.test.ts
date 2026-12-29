import {
  buildResumeMessageId,
  mergeHistoryWithResumedMessages,
  prepareMessagesForResumedRun,
  reconcileTerminalResumedMessage,
  type ResumedRunIdentity,
} from '@/services/workspace/botChatResumeReconcile';
import type { ChatMessage } from '@tc-chat/core';
import { describe, expect, it } from '@jest/globals';

function assistant(
  id: string,
  content: string,
  extra?: Record<string, unknown>,
  createdAt?: number,
  status: ChatMessage['status'] = 'history',
): ChatMessage {
  return {
    id,
    role: 'assistant',
    content,
    status,
    ...(createdAt !== undefined ? { createdAt } : {}),
    ...(extra ? { extra } : {}),
  };
}

function user(id: string, content: string, createdAt?: number): ChatMessage {
  return {
    id,
    role: 'user',
    content,
    status: 'history',
    ...(createdAt !== undefined ? { createdAt } : {}),
  };
}

describe('botChatResumeReconcile', () => {
  it('strips partial persisted history message with matching runId before active resume streams', () => {
    const current = [
      user('u1', 'run report', 1_000),
      assistant('hist-partial', 'step 1', { runId: 'r1' }, 1_100),
    ];
    const run: ResumedRunIdentity = { runId: 'r1', messageId: buildResumeMessageId('r1') };
    const next = prepareMessagesForResumedRun(current, run);
    expect(next.map((m) => m.id)).toEqual(['u1']);
  });

  it('deduplicates terminal replay by native runId without appending a second copy', () => {
    const history = [
      user('u1', 'question', 1_000),
      assistant('hist-1', 'final answer', { runId: 'r1' }, 2_000),
    ];
    const replayed = assistant(buildResumeMessageId('r1'), 'final answer', {
      runId: 'r1',
      resumedRun: true,
    }, undefined, 'done');

    const result = reconcileTerminalResumedMessage(history, replayed, {
      runId: 'r1',
      messageId: replayed.id,
      terminal: true,
    });
    expect(result).toHaveLength(2);
    expect(result[1].id).toBe('hist-1');
  });

  it('deduplicates terminal replay without runId only on unique user turn with exact answer inside [startedAt, finalTs]', () => {
    // History timestamps have second-level precision; startedAt/finalTs are Unix ms.
    const history = [
      user('u0', 'earlier', 1_700_000_000_000),
      assistant('a0', 'earlier reply', undefined, 1_700_000_001_000),
      user('u1', 'latest', 1_700_000_010_000),
      assistant('a1', 'exact final answer', undefined, 1_700_000_012_000),
    ];
    const replayed = assistant(buildResumeMessageId('r2'), 'exact final answer', {
      runId: 'r2',
      resumedRun: true,
      resumeStartedAt: 1_700_000_010_250,
      resumeFinalTs: 1_700_000_012_400,
    }, undefined, 'done');

    const result = reconcileTerminalResumedMessage(history, replayed, {
      runId: 'r2',
      messageId: replayed.id,
      startedAt: 1_700_000_010_250,
      finalTs: 1_700_000_012_400,
      terminal: true,
    });
    expect(result.map((m) => m.id)).toEqual(['u0', 'a0', 'u1', 'a1']);
  });

  it('preserves terminal replay conservatively when timestamps are missing, multiple turns overlap, or IDs conflict', () => {
    const replayed = assistant(buildResumeMessageId('r2'), 'exact final answer', {
      runId: 'r2',
      resumedRun: true,
      resumeStartedAt: 10_000,
      resumeFinalTs: 15_000,
    }, undefined, 'done');
    const run: ResumedRunIdentity = {
      runId: 'r2',
      messageId: replayed.id,
      startedAt: 10_000,
      finalTs: 15_000,
      terminal: true,
    };

    // Missing timestamps -> do not drop
    const missingTs = reconcileTerminalResumedMessage(
      [user('u1', 'q'), assistant('a1', 'exact final answer')],
      replayed,
      run,
    );
    expect(missingTs.map((m) => m.id)).toEqual(['u1', 'a1', 'resume:r2']);

    // Multiple turns inside window -> do not drop
    const multiTurns = reconcileTerminalResumedMessage(
      [
        user('u1', 'q1', 10_500),
        assistant('a1', 'exact final answer', undefined, 11_000),
        user('u2', 'q2', 12_000),
        assistant('a2', 'other', undefined, 13_000),
      ],
      replayed,
      run,
    );
    expect(multiTurns.at(-1)?.id).toBe('resume:r2');

    // Conflicting runId -> do not drop
    const conflict = reconcileTerminalResumedMessage(
      [
        user('u1', 'q1', 10_500),
        assistant('a1', 'exact final answer', { runId: 'different-run' }, 12_000),
      ],
      replayed,
      run,
    );
    expect(conflict.at(-1)?.id).toBe('resume:r2');

    // Missing server interval bounds (older adapter) -> identity-only, do not drop
    const noBounds = reconcileTerminalResumedMessage(
      [user('u1', 'q1', 10_500), assistant('a1', 'exact final answer', undefined, 12_000)],
      replayed,
      { runId: 'r2', messageId: replayed.id, terminal: true },
    );
    expect(noBounds.at(-1)?.id).toBe('resume:r2');
  });

  it('merges late loadHistory without overwriting an active streaming resumed message', () => {
    const activeRun: ResumedRunIdentity = {
      runId: 'r1',
      messageId: buildResumeMessageId('r1'),
      startedAt: 10_000,
    };
    const streaming = assistant(
      activeRun.messageId,
      'step 1 + step 2 live',
      { runId: 'r1', resumedRun: true, resumeStartedAt: 10_000 },
      undefined,
      'streaming',
    );
    const history = [
      user('u1', 'do task', 9_900),
      assistant('hist-partial', 'step 1', { runId: 'r1' }, 10_100),
    ];

    const merged = mergeHistoryWithResumedMessages(history, [streaming], activeRun);
    expect(merged).toHaveLength(2);
    expect(merged[0].id).toBe('u1');
    expect(merged[1].id).toBe('resume:r1');
    expect(merged[1].content).toBe('step 1 + step 2 live');
  });

  it('merges late loadHistory with an already-finished resumed message: keeps when unpersisted, deduplicates when persisted', () => {
    const settled = assistant(
      buildResumeMessageId('r1'),
      'done answer',
      { runId: 'r1', resumedRun: true, resumeStartedAt: 10_000, resumeFinalTs: 12_000 },
      undefined,
      'done',
    );

    const unpersistedHistory = [user('u1', 'do task', 9_900)];
    const kept = mergeHistoryWithResumedMessages(unpersistedHistory, [settled], null);
    expect(kept.map((m) => m.id)).toEqual(['u1', 'resume:r1']);

    const persistedHistory = [
      user('u1', 'do task', 9_900),
      assistant('hist-final', 'done answer', { runId: 'r1' }, 12_000),
    ];
    const deduped = mergeHistoryWithResumedMessages(persistedHistory, [settled], null);
    expect(deduped.map((m) => m.id)).toEqual(['u1', 'hist-final']);
  });
});
