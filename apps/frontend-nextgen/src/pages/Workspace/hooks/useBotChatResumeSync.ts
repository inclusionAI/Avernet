import { listTaskPreflightMessages, mergeTaskPreflightMessages } from '@/services/tasks/taskPreflightMessageStore';
import type { createBotChatProvider } from '@/services/workspace/botChatProvider';
import {
  isResumedMessage,
  mergeHistoryWithResumedMessages,
  prepareMessagesForResumedRun,
  reconcileTerminalResumedMessage,
  type ResumedRunIdentity,
} from '@/services/workspace/botChatResumeReconcile';
import type { ChatMessage } from '@tc-chat/core';
import { useEffect, useRef, useState, type MutableRefObject } from 'react';

type BotProviderInstance = ReturnType<typeof createBotChatProvider>;

interface UseBotChatResumeSyncOptions {
  provider: BotProviderInstance | null;
  sessionId: string | null;
  currentProviderRef: MutableRefObject<BotProviderInstance | null>;
  isLocalRequesting: boolean;
  setMessages: (action: ChatMessage[] | ((current: ChatMessage[]) => ChatMessage[])) => void;
  onHistorySynced: (provider: BotProviderInstance, hasMore: boolean, isEmpty: boolean) => void;
}

/**
 * Coordinates OpenClaw session-resume state with HTTP history loading:
 * - Tracks resumed requesting state and settled run bounds (startedAt/finalTs).
 * - Deduplicates terminal replays against persisted history.
 * - Triggers bounded silent authoritative history re-sync after resume settles
 *   (or when a first-turn session initially returned empty history while running),
 *   restoring any user prompt that had not flushed to disk at switch-back time.
 */
export function useBotChatResumeSync({
  provider,
  sessionId,
  currentProviderRef,
  isLocalRequesting,
  setMessages,
  onHistorySynced,
}: UseBotChatResumeSyncOptions) {
  const [resumedRequesting, setResumedRequesting] = useState(false);
  const activeResumeRunRef = useRef<ResumedRunIdentity | null>(null);
  const settledResumeRunsRef = useRef<Map<string, ResumedRunIdentity>>(new Map());
  const hasResumedActivityRef = useRef(false);
  const historyLoadedProviderRef = useRef<BotProviderInstance | null>(null);
  const localRequestingRef = useRef(isLocalRequesting);
  localRequestingRef.current = isLocalRequesting;
  const onHistorySyncedRef = useRef(onHistorySynced);
  onHistorySyncedRef.current = onHistorySynced;
  const syncGenRef = useRef(0);
  const syncTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const clearSyncTimer = () => {
    if (syncTimerRef.current !== undefined) {
      clearTimeout(syncTimerRef.current);
      syncTimerRef.current = undefined;
    }
  };

  const cancelHistorySync = () => {
    syncGenRef.current += 1;
    clearSyncTimer();
  };

  const syncAuthoritativeHistory = (
    targetProvider: BotProviderInstance,
    targetSessionId: string,
    expectedMessageId: string | undefined,
    remainingRetries: number,
  ) => {
    const syncGen = syncGenRef.current;
    clearSyncTimer();
    void targetProvider
      .loadHistory({ silent: true })
      .then((history: ChatMessage[]) => {
        if (
          currentProviderRef.current !== targetProvider ||
          syncGenRef.current !== syncGen ||
          localRequestingRef.current
        ) {
          return;
        }
        const merged = mergeTaskPreflightMessages(history, listTaskPreflightMessages(targetSessionId));
        let stillHasSynthetic = false;
        let nextCount = merged.length;
        setMessages((current) => {
          const next = mergeHistoryWithResumedMessages(
            merged,
            current,
            activeResumeRunRef.current,
            settledResumeRunsRef.current,
          );
          stillHasSynthetic = expectedMessageId
            ? next.some((message) => message.id === expectedMessageId)
            : next.some(isResumedMessage);
          nextCount = next.length;
          return next;
        });
        historyLoadedProviderRef.current = targetProvider;
        onHistorySyncedRef.current(targetProvider, targetProvider.hasMoreHistory, nextCount === 0);
        if (stillHasSynthetic && remainingRetries > 0 && !activeResumeRunRef.current) {
          const delayMs = remainingRetries >= 2 ? 600 : 1400;
          syncTimerRef.current = setTimeout(() => {
            syncTimerRef.current = undefined;
            if (
              currentProviderRef.current !== targetProvider ||
              syncGenRef.current !== syncGen ||
              localRequestingRef.current
            ) {
              return;
            }
            syncAuthoritativeHistory(
              targetProvider,
              targetSessionId,
              expectedMessageId,
              remainingRetries - 1,
            );
          }, delayMs);
        }
      })
      .catch(() => {
        /* Keep already rendered resumed output if background history sync fails. */
      });
  };

  useEffect(() => {
    setResumedRequesting(false);
    activeResumeRunRef.current = null;
    settledResumeRunsRef.current.clear();
    hasResumedActivityRef.current = false;
    syncGenRef.current += 1;
    clearSyncTimer();
    if (!provider || !sessionId) return;

    const offResume = provider.subscribeToResumeState?.((state) => {
      setResumedRequesting(state.active);
      if (state.active && state.runId && state.messageId) {
        hasResumedActivityRef.current = true;
        const identity: ResumedRunIdentity = {
          runId: state.runId,
          messageId: state.messageId,
          startedAt: state.startedAt,
        };
        activeResumeRunRef.current = identity;
        setMessages((current) => prepareMessagesForResumedRun(current, identity));
      } else {
        activeResumeRunRef.current = null;
        if (state.settled) {
          if (state.runId && state.messageId) {
            const settledIdentity: ResumedRunIdentity = {
              runId: state.runId,
              messageId: state.messageId,
              startedAt: state.startedAt,
              finalTs: state.finalTs,
              terminal: true,
            };
            settledResumeRunsRef.current.set(settledIdentity.messageId, settledIdentity);
            settledResumeRunsRef.current.set(settledIdentity.runId, settledIdentity);
          }
          if (historyLoadedProviderRef.current === provider) {
            syncAuthoritativeHistory(provider, sessionId, state.messageId, 2);
          }
        }
      }
    });

    const offTerminal = provider.subscribeToResumedTerminalMessage?.((message, run) => {
      hasResumedActivityRef.current = true;
      settledResumeRunsRef.current.set(run.messageId, run);
      if (run.runId) settledResumeRunsRef.current.set(run.runId, run);
      let appendedSynthetic = false;
      setMessages((current) => {
        const next = reconcileTerminalResumedMessage(current, message, run);
        appendedSynthetic = next.some((item) => item.id === message.id);
        return next;
      });
      if (appendedSynthetic && historyLoadedProviderRef.current === provider) {
        syncAuthoritativeHistory(provider, sessionId, message.id, 2);
      }
    });

    return () => {
      syncGenRef.current += 1;
      clearSyncTimer();
      offResume?.();
      offTerminal?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [provider, sessionId, setMessages]);

  const applyLoadedHistory = (
    targetProvider: BotProviderInstance,
    targetSessionId: string,
    merged: ChatMessage[],
  ) => {
    let nextHasSyntheticAfterSettle = false;
    if (hasResumedActivityRef.current || activeResumeRunRef.current) {
      setMessages((current) => {
        const next = mergeHistoryWithResumedMessages(
          merged,
          current,
          activeResumeRunRef.current,
          settledResumeRunsRef.current,
        );
        nextHasSyntheticAfterSettle = !activeResumeRunRef.current && next.some(isResumedMessage);
        return next;
      });
    } else {
      setMessages(merged);
    }
    historyLoadedProviderRef.current = targetProvider;
    if (merged.length === 0 && activeResumeRunRef.current && syncTimerRef.current === undefined) {
      const syncGen = syncGenRef.current;
      syncTimerRef.current = setTimeout(() => {
        syncTimerRef.current = undefined;
        if (
          currentProviderRef.current !== targetProvider ||
          syncGenRef.current !== syncGen ||
          localRequestingRef.current ||
          !activeResumeRunRef.current
        ) {
          return;
        }
        syncAuthoritativeHistory(targetProvider, targetSessionId, undefined, 0);
      }, 1000);
    } else if (nextHasSyntheticAfterSettle && syncTimerRef.current === undefined) {
      syncAuthoritativeHistory(targetProvider, targetSessionId, undefined, 2);
    }
  };

  const markInitialHistoryFailed = (targetProvider: BotProviderInstance) => {
    historyLoadedProviderRef.current = targetProvider;
  };

  const applyReloadedHistory = (history: ChatMessage[]) => {
    if (hasResumedActivityRef.current || activeResumeRunRef.current) {
      setMessages((current) =>
        mergeHistoryWithResumedMessages(
          history,
          current,
          activeResumeRunRef.current,
          settledResumeRunsRef.current,
        ),
      );
    } else {
      setMessages(history);
    }
  };

  return {
    resumedRequesting,
    applyLoadedHistory,
    applyReloadedHistory,
    markInitialHistoryFailed,
    cancelHistorySync,
  };
}
