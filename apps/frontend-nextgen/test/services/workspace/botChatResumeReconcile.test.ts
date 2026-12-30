import {
  buildResumeMessageId,
  extractMessageRunId,
  mergeHistoryWithResumedMessages,
  prepareMessagesForResumedRun,
  reconcileTerminalResumedMessage,
  type ResumedRunIdentity,
} from '@/services/workspace/botChatResumeReconcile';
import { mapBotSessionMessages } from '@/services/workspace/botSessionMessageMapper';
import type { BotMessageDto } from '@/services/backendApi/bots/privateBotSessionController';
import type { ChatMessage, TextBlock, ToolExecutionBlock } from '@tc-chat/core';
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

  it('ignores history_meta.conversationRoundId namespace when deduplicating plain-text terminal replay', () => {
    const dtos: BotMessageDto[] = [
      {
        message_id: 'u1',
        session_id: 's1',
        role: 'user',
        content: 'hello',
        gmt_create: '2026-12-29T08:00:00.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-id' },
      },
      {
        message_id: 'a1',
        session_id: 's1',
        role: 'assistant',
        content: 'final text answer',
        gmt_create: '2026-12-29T08:00:02.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-id' },
      },
    ];
    const history = mapBotSessionMessages(dtos);
    // Mapper retains extra.runId for legacy consumers, but extractMessageRunId must ignore conversationRoundId.
    expect(history[1].extra?.conversationRoundId).toBe('8e04a82f-round-id');
    expect(extractMessageRunId(history[1])).toBeNull();

    const startedAt = Date.parse('2026-12-29T08:00:00.200Z');
    const finalTs = Date.parse('2026-12-29T08:00:02.300Z');
    const replayed = assistant(
      buildResumeMessageId('a178f3dc-ws-run'),
      'final text answer',
      { runId: 'a178f3dc-ws-run', resumedRun: true, resumeStartedAt: startedAt, resumeFinalTs: finalTs },
      undefined,
      'done',
    );

    const result = reconcileTerminalResumedMessage(history, replayed, {
      runId: 'a178f3dc-ws-run',
      messageId: replayed.id,
      startedAt,
      finalTs,
      terminal: true,
    });
    expect(result).toHaveLength(2);
    expect(result.map((m) => m.id)).toEqual(['u1', 'a1']);
  });

  it('deduplicates tool-call terminal replay against aggregated and unaggregated persisted history', () => {
    const dtos: BotMessageDto[] = [
      {
        message_id: 'u1',
        session_id: 's1',
        role: 'user',
        content: 'run exec',
        gmt_create: '2026-12-29T08:01:00.000Z',
        history_meta: { conversationRoundId: 'round-tool-1' },
      },
      {
        message_id: 'a-pre',
        session_id: 's1',
        role: 'assistant',
        content: 'Running command...',
        gmt_create: '2026-12-29T08:01:01.000Z',
        history_meta: { conversationRoundId: 'round-tool-1' },
      },
      {
        message_id: 't-use',
        session_id: 's1',
        role: 'tool_use',
        content: '',
        gmt_create: '2026-12-29T08:01:01.500Z',
        history_meta: { conversationRoundId: 'round-tool-1' },
        metadata: { tool_call_id: 'call_exec_1', tool_name: 'exec', arguments: { command: 'echo ok' } },
      },
      {
        message_id: 't-res',
        session_id: 's1',
        role: 'tool_result',
        content: 'ok',
        gmt_create: '2026-12-29T08:01:02.000Z',
        history_meta: { conversationRoundId: 'round-tool-1' },
        metadata: { tool_call_id: 'call_exec_1', tool_name: 'exec', result: 'ok' },
      },
      {
        message_id: 'a-final',
        session_id: 's1',
        role: 'assistant',
        content: 'Command output is ok.',
        gmt_create: '2026-12-29T08:01:03.000Z',
        history_meta: { conversationRoundId: 'round-tool-1' },
      },
    ];
    const aggregatedHistory = mapBotSessionMessages(dtos);
    const replayedToolMsg: ChatMessage = {
      id: buildResumeMessageId('ws-run-tool-1'),
      role: 'assistant',
      content: 'Command output is ok.',
      status: 'done',
      blocks: [
        {
          type: 'tool_execution',
          steps: [{ id: 'call_exec_1', tool: 'exec', title: 'exec', status: 'success', output: 'ok' }],
        } as ToolExecutionBlock,
        { type: 'text', content: 'Command output is ok.' } as TextBlock,
      ],
      extra: {
        runId: 'ws-run-tool-1',
        resumedRun: true,
        resumeStartedAt: Date.parse('2026-12-29T08:01:00.200Z'),
        resumeFinalTs: Date.parse('2026-12-29T08:01:03.200Z'),
      },
    };

    const dedupedAgg = reconcileTerminalResumedMessage(aggregatedHistory, replayedToolMsg, {
      runId: 'ws-run-tool-1',
      messageId: replayedToolMsg.id,
      startedAt: Date.parse('2026-12-29T08:01:00.200Z'),
      finalTs: Date.parse('2026-12-29T08:01:03.200Z'),
      terminal: true,
    });
    expect(dedupedAgg).toHaveLength(2);
    expect(dedupedAgg.some((m) => m.id.startsWith('resume:'))).toBe(false);

    // Unaggregated history (no conversationRoundId: separate tool_execution + text assistant bubbles).
    const unaggregatedHistory = mapBotSessionMessages(
      dtos.map((item) => ({ ...item, history_meta: undefined })),
    );
    expect(unaggregatedHistory.filter((m) => m.role === 'assistant').length).toBeGreaterThan(1);
    const dedupedUnagg = reconcileTerminalResumedMessage(unaggregatedHistory, replayedToolMsg, {
      runId: 'ws-run-tool-1',
      messageId: replayedToolMsg.id,
      startedAt: Date.parse('2026-12-29T08:01:00.200Z'),
      finalTs: Date.parse('2026-12-29T08:01:03.200Z'),
      terminal: true,
    });
    expect(dedupedUnagg.some((m) => m.id.startsWith('resume:'))).toBe(false);

    // Incomplete persisted history (only tool step saved, final text missing) must NOT drop replayed answer.
    const incompleteHistory = mapBotSessionMessages(dtos.slice(0, 4));
    const keptIncomplete = reconcileTerminalResumedMessage(incompleteHistory, replayedToolMsg, {
      runId: 'ws-run-tool-1',
      messageId: replayedToolMsg.id,
      startedAt: Date.parse('2026-12-29T08:01:00.200Z'),
      finalTs: Date.parse('2026-12-29T08:01:03.200Z'),
      terminal: true,
    });
    expect(keptIncomplete.at(-1)?.id).toBe(replayedToolMsg.id);
  });

  it('retains native run_id conflict protection while keeping active running stream intact', () => {
    const historyWithNativeRun = mapBotSessionMessages([
      {
        message_id: 'u1',
        session_id: 's1',
        role: 'user',
        content: 'q',
        gmt_create: '2026-12-29T08:02:00.000Z',
      },
      {
        message_id: 'a1',
        session_id: 's1',
        role: 'assistant',
        content: 'same text',
        gmt_create: '2026-12-29T08:02:01.000Z',
        run_id: 'native-run-1',
      },
    ]);
    expect(extractMessageRunId(historyWithNativeRun[1])).toBe('native-run-1');

    const otherReplayed = assistant(
      buildResumeMessageId('native-run-2'),
      'same text',
      { runId: 'native-run-2', resumedRun: true },
      undefined,
      'done',
    );
    const preserved = reconcileTerminalResumedMessage(historyWithNativeRun, otherReplayed, {
      runId: 'native-run-2',
      messageId: otherReplayed.id,
      startedAt: Date.parse('2026-12-29T08:02:00.000Z'),
      finalTs: Date.parse('2026-12-29T08:02:02.000Z'),
      terminal: true,
    });
    expect(preserved.at(-1)?.id).toBe(otherReplayed.id);

    // A new active running turn must never be dropped even if prior turn exists.
    const activeRun: ResumedRunIdentity = {
      runId: 'ws-run-live',
      messageId: buildResumeMessageId('ws-run-live'),
      startedAt: Date.parse('2026-12-29T08:02:05.000Z'),
    };
    const liveMsg = assistant(activeRun.messageId, 'streaming...', { runId: 'ws-run-live', resumedRun: true }, undefined, 'streaming');
    const merged = mergeHistoryWithResumedMessages(historyWithNativeRun, [liveMsg], activeRun);
    expect(merged.map((m) => m.id)).toEqual(['u1', 'a1', 'resume:ws-run-live']);
  });
});
