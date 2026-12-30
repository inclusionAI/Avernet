import { getCapabilities } from '@/capabilities';
import type { ConversationBotView, ConversationSessionScope } from '@/domain/conversation';
import { isManagedConversationSection } from '@/domain/conversation/types';
import { botSessionService } from '@/services/workspace/botSessionService';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { isIndependentCaller, type CallerConversationRuntime } from './useCallerConversationRuntime';
import { writeSessionState } from './conversationSessionCache';

export interface ConversationSessionCreationModel {
  createSession(botId: string): Promise<void>;
  /** 行尾 + 与空态创建按钮共享的 Bot 级在途标记。 */
  isCreatingSession(botId: string): boolean;
}

/** 从列表 Hook 提取既有创建链路：仍调用同一服务、缓存及选中合同。 */
export function useConversationSessionCreation(
  userId: string | null,
  botByBotId: Map<string, ConversationBotView>,
  runtime?: CallerConversationRuntime,
): ConversationSessionCreationModel {
  const generation = useRef(0);
  const pendingBotIdsRef = useRef<Set<string>>(new Set());
  const pendingControllersRef = useRef<Map<string, AbortController>>(new Map());
  const [, refreshPending] = useState(0);

  useEffect(() => {
    generation.current += 1;
    pendingBotIdsRef.current.clear();
    return () => {
      generation.current += 1;
      pendingControllersRef.current.forEach((controller) => controller.abort());
      pendingControllersRef.current.clear();
      pendingBotIdsRef.current.clear();
    };
  }, [userId]);

  const userIdRef = useRef(userId);
  userIdRef.current = userId;

  const effectiveScopeOf = (botId: string): ConversationSessionScope =>
    useConversationStore.getState().effectiveScopeByManagedBotId[botId] ?? 'all';

  const createSession = useCallback(
    async (botId: string): Promise<void> => {
      const view = botByBotId.get(botId);
      const userIdNow = userIdRef.current;
      if (!userIdNow || !view?.bot.chatable) return;
      if (pendingBotIdsRef.current.has(botId)) return;

      const storeBeforeCreate = useConversationStore.getState();
      if (
        isManagedConversationSection(view.section) &&
        (storeBeforeCreate.originByManagedBotId[botId] ?? 'mine') !== 'mine'
      ) {
        return; // others 无交互会话能力。
      }

      if (runtime && !runtime.beginCreate(view)) return;

      // managed/team Coding Bot 先激活目标 controller，好友 Coding Bot 保留独立链路。
      const isManagedCodingBot = isManagedConversationSection(view.section) && view.bot.isAgentCodingBot;
      const shouldActivateTargetRuntime =
        isManagedCodingBot &&
        (storeBeforeCreate.selectedBotId !== botId || storeBeforeCreate.selectedSection !== view.section);
      if (shouldActivateTargetRuntime) {
        storeBeforeCreate.setExpandedBot(botId, true);
        storeBeforeCreate.selectConversation({
          botId,
          section: view.section,
          origin: 'mine',
          scope: effectiveScopeOf(botId),
          friendUserId: null,
          sessionId: null,
        });
      }

      pendingBotIdsRef.current.add(botId);
      refreshPending((value) => value + 1);
      // 新建会话统一打点（侧栏与空态共享）。
      const perf = getCapabilities().perfTelemetry;
      const perfOp = perf.actionStart('create_session', {
        dims: { entry: 'chat', bot_id: botId },
        ...(view.bot.engine ? { engine: view.bot.engine } : {}),
        botKind: view.bot.botType === 'service' ? 'service' : 'non-service',
      });
      const started = generation.current;
      let selectionAtStart = useConversationStore.getState();
      const codingHost = view.bot.isAgentCodingBot ? getCapabilities().getCodingBotConversationHost().value : null;
      const abortController = view.bot.isAgentCodingBot ? null : new AbortController();
      if (abortController) pendingControllersRef.current.set(botId, abortController);
      let result;
      let completedSessionId: string | undefined;
      try {
        if (view.bot.isAgentCodingBot) {
          if (!codingHost?.createSession) {
            toast.error('当前部署未提供 Coding Bot 会话创建能力。');
            if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
            return;
          }
          result = await codingHost.createSession({
            botId: view.bot.realBotId,
            userId: userIdNow,
            ownerId: view.bot.ownerId,
            title: '新对话',
          });
          if (!result.ok) {
            if (
              result.code !== 'RUNTIME_CANCELLED' &&
              userIdRef.current === userIdNow &&
              generation.current === started
            ) {
              toast.error(result.message);
            }
            if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
            return;
          }
          const summary = result.session;
          if (!summary?.sessionId) {
            if (userIdRef.current === userIdNow && generation.current === started) {
              toast.error('创建会话失败：未返回会话 ID');
            }
            if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
            return;
          }
          const now = new Date().toISOString();
          result = {
            ok: true,
            data: {
              sessionId: summary?.sessionId ?? '',
              botId: view.bot.botId,
              title: summary?.title || '新对话',
              messageCount: summary?.messageCount ?? 0,
              gmtModified: summary?.gmtModified || now,
              gmtCreate: summary?.gmtCreate || now,
              model: summary?.model,
              favorite: false,
            },
          };
        } else {
          result = await botSessionService.createSession(view.bot, userIdNow, undefined, {
            friendlyErrors: true,
            waitForCallerRuntime: true,
            ...(runtime && isIndependentCaller(view.bot) ? {
              onCallerRuntimePreparing: () => {
                if (generation.current !== started || userIdRef.current !== userIdNow) return;
                runtime.preparing(botId);
                const current = useConversationStore.getState();
                if ((current.selectedBotId !== botId || current.selectedSessionId !== null)
                    && current.selectedBotId === selectionAtStart.selectedBotId && current.selectedSessionId === selectionAtStart.selectedSessionId
                    && current.selectedOrigin === selectionAtStart.selectedOrigin && current.selectedSection === selectionAtStart.selectedSection
                    && current.selectedScope === selectionAtStart.selectedScope) {
                  runtime.open(view);
                  selectionAtStart = useConversationStore.getState();
                }
              },
            } : {}),
            signal: abortController?.signal,
          });
        }

        if (userIdRef.current !== userIdNow || generation.current !== started) {
          if (perfOp) perf.actionEnd(perfOp, 'cancelled');
          return;
        }
        if (!result.ok) {
          const createError = result as { error?: { friendlyMessage?: string; alreadyHandled?: boolean }; message?: string };
          if (!createError.error?.alreadyHandled) {
            toast.error(createError.error?.friendlyMessage || createError.message || '创建会话失败');
          }
          if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
          return;
        }

        const store = useConversationStore.getState();
        const selectionUnchanged =
          store.selectedBotId === selectionAtStart.selectedBotId &&
          store.selectedSection === selectionAtStart.selectedSection &&
          store.selectedOrigin === selectionAtStart.selectedOrigin &&
          store.selectedScope === selectionAtStart.selectedScope &&
          store.selectedSessionId === selectionAtStart.selectedSessionId;
        const created = result.data;
        const scope = isManagedConversationSection(view.section)
          ? effectiveScopeOf(botId)
          : store.scopeByFriendBotId[botId] ?? 'all';
        const sessionKey = store.sessionKeyByBotId[botId] ?? '';
        const managedCache = isManagedConversationSection(view.section) ? store.sessionsByBotId[botId] : undefined;
        const cachedList =
          managedCache?.sessions ?? (view.section === 'friend' ? store.friendBotSessionsByBotId[botId] : undefined);
        // 仅在当前未过滤的全部会话缓存中前置新会话。
        const canPrepend =
          Boolean(cachedList) &&
          !sessionKey &&
          scope === 'all' &&
          (view.section === 'friend' ||
            ((store.originByManagedBotId[botId] ?? 'mine') === 'mine' &&
              managedCache?.origin === 'mine' &&
              managedCache?.scope === 'all'));
        if (canPrepend && cachedList) {
          writeSessionState(botId, view.section, scope, {
            ...cachedList,
            total: cachedList.total + (cachedList.items.some((item) => item.sessionId === created.sessionId) ? 0 : 1),
            items: [
              { ...created, favorite: false },
              ...cachedList.items.filter((item) => item.sessionId !== created.sessionId),
            ],
          });
        }
        if (selectionUnchanged) {
          if (!store.expandedBotIds[botId]) store.setExpandedBot(botId, true);
            const selectionScope = isManagedConversationSection(view.section) ? scope : 'all';
          store.setSelectedSessionSnapshot({
            section: view.section,
            botId,
            origin: 'mine',
            scope: selectionScope,
            friendUserId: null,
            session: created,
            friend: null,
          });
          store.selectConversation({
            botId,
            section: view.section,
            origin: 'mine',
            scope: selectionScope,
            friendUserId: null,
            sessionId: created.sessionId,
          });
        }
        if (perfOp) perf.markFirstFeedback(perfOp);
        completedSessionId = created.sessionId;
        toast.success('会话已创建');
        if (perfOp) perf.actionEnd(perfOp, 'success');
      } finally {
        runtime?.finishCreate(view, completedSessionId !== undefined, completedSessionId);
        if (generation.current === started) {
          pendingControllersRef.current.delete(botId);
          pendingBotIdsRef.current.delete(botId);
          refreshPending((value) => value + 1);
        }
      }
    },
    [botByBotId, runtime],
  );

  const isCreatingSession = useCallback((botId: string): boolean => pendingBotIdsRef.current.has(botId), []);

  return { createSession, isCreatingSession };
}
