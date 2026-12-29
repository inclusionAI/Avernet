import { CANCEL_UI_TEXT, SEND_BAN_UI_TEXT } from '@/adapters/a2a/bootstrap';
import { clearBotCdnConfig, queryAndRegisterBotLibraryCdn } from '@/services/bcs/libraryCdnInjector';
import { listTaskPreflightMessages, mergeTaskPreflightMessages } from '@/services/tasks/taskPreflightMessageStore';
import { createBotChatProvider, isAicodingConnectionEngine, type BotChatState } from '@/services/workspace/botChatProvider';
import {
  mergeHistoryWithResumedMessages,
  prepareMessagesForResumedRun,
  reconcileTerminalResumedMessage,
  type ResumedRunIdentity,
} from '@/services/workspace/botChatResumeReconcile';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { getCapabilities } from '@/capabilities';
import { markRequestReady } from '@/tracking/perf';
import { useChat, type ProviderConnectionStatus } from '@tc-chat/adapters';
import type { ChatMessage, PanelHandle, PromptFileRef, ResourceReference } from '@tc-chat/core';
import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { toast } from 'sonner';
import { enrichFileRefContent } from './botChatMessagePrefill';
import { prependUniqueMessages } from './groupChatHistoryUtils';
import { useBotConnectionRuntime } from './useBotConnectionRuntime';
import { useBotSessionRange } from './useBotSessionRange';
import { useSessionDisplayStatus, type SessionEnterOutcome } from './useSessionDisplayStatus';

export interface SendFileRefs {
  resourceReferences?: ResourceReference[];
  promptFileRefs?: PromptFileRef[];
  fileRefDisplay?: Array<{ insert_id: string; name: string }>;
}

/** 消息总内容签名长度（首字观测基线——tc-chat 流式回复是"就地更新占位消息"，length 不变，须看内容增长）。 */
function messagesContentLength(messages: ChatMessage[]): number {
  return messages.reduce((acc, m) => {
    const content = (m as { content?: unknown }).content;
    if (typeof content === 'string') return acc + content.length;
    const blocks = (m as { blocks?: unknown[] }).blocks;
    return acc + (Array.isArray(blocks) ? blocks.length * 64 : 0);
  }, 0);
}
export type BotLibraryCdnLoader = (botId: string) => Promise<number>;
/** useBotChat —— bot 单聊对话 Hook(镜像 useGroupChat)。 */
export function useBotChat(
  bot: ChatBotView | null,
  session: BotChatSessionView | null,
  panelRef?: RefObject<PanelHandle | null>,
  loadBotLibraryCdn: BotLibraryCdnLoader = queryAndRegisterBotLibraryCdn,
  authenticatedUserId?: string | null,
  options: { subjectScoped?: boolean; perfAction?: string } = {},
) {
  const workspaceIdentityId = useWorkspaceStore((s) => s.activeIdentityId);
  const identityId = authenticatedUserId === undefined ? workspaceIdentityId : authenticatedUserId;
  const historyRefreshNonce = useWorkspaceStore((s) => s.historyRefreshNonce);
  const sessionId = session?.sessionId ?? null;
  const sessionRange = useBotSessionRange(bot);
  const [supportState, setSupportState] = useState<BotChatState>({ phase: 'idle', error: null });
  const [connectionStatus, setConnectionStatus] = useState<ProviderConnectionStatus>('disconnected');
  // 连接状态仍等待双完成，但 HTTP 历史独立就绪，先供阅读，不等待 IAM/握手。
  const [connectDone, setConnectDone] = useState(false);
  const [historyProvider, setHistoryProvider] = useState<ReturnType<typeof createBotChatProvider> | null>(null);
  const [enterFailed, setEnterFailed] = useState(false);
  const [historyEmpty, setHistoryEmpty] = useState(false);
  const [hasMoreHistory, setHasMoreHistory] = useState(false);
  const [isLoadingMoreHistory, setIsLoadingMoreHistory] = useState(false);
  const [resumedRequesting, setResumedRequesting] = useState(false);
  const activeResumeRunRef = useRef<ResumedRunIdentity | null>(null);
  const hasResumedActivityRef = useRef(false);
  const provider = useMemo(() => {
    if (!bot || !sessionId || !identityId) return null;
    return createBotChatProvider({ bot, userId: identityId, sessionId, range: sessionRange, subjectScoped: options.subjectScoped });
  }, [bot, sessionId, identityId, options.subjectScoped, sessionRange]);
  const connectionRuntime = useBotConnectionRuntime(provider);
  const historyDone = provider !== null && historyProvider === provider;
  const currentProvider = useRef(provider);
  currentProvider.current = provider;
  // 副屏 CDN 映射后台加载；切 Bot/卸载清旧 scope，失败不阻塞历史和连接。
  useEffect(() => {
    const botId = bot?.botId ?? null;
    const runtimeAllowsCdn = !bot?.isFriendBot
      || (connectionRuntime.resolved && !isAicodingConnectionEngine(connectionRuntime.engine));
    if (!botId || !runtimeAllowsCdn) return;
    void loadBotLibraryCdn(botId).catch(() => {
      /* 静默降级：方式②副屏不可用不阻断会话主流程 */
    });
    return () => {
      clearBotCdnConfig(botId);
    };
  }, [bot?.botId, bot?.isFriendBot, connectionRuntime, loadBotLibraryCdn]);

  // panelRef 透传 SDK，发送时自动 flushContext() 注入副屏交互。
  const chat = useChat({
    provider: (provider ?? null) as never,
    conversationKey: sessionId ?? undefined,
    placeholderMessage: '',
    panelRef,
  });

  // 性能打点（opt-in：options.perfAction，对话面传 'send_msg'；调试聊天不传即零开销）。
  // 此处只报事实：动作发起 / 首反馈（消息数出现增长）/ 终态（isRequesting 翻回且无新
  // 消息 → failed）；采样、预算、超时、session 归因全部由 capability 实现方自持。
  // send(text, options?: SendFileRefs) 有同名参数遮蔽 hook 级 options——先顶层固定住。
  const perfAction = options.perfAction;
  const perf = getCapabilities().perfTelemetry;
  const perfOpRef = useRef<string | null>(null);
  const perfCountAtSend = useRef(0);
  const perfPrevRequesting = useRef(false);
  const perfFeedbackMarked = useRef(false);
  // 首字基线：dispatch 时刻总内容长度（echo+空占位已就位）；流增量就地更新不涨 length，
  // 首字靠"内容签名超基线"判定（perfChunkMarked 守卫只记首次）。
  const perfChunkBaseRef = useRef(0);
  const perfChunkMarked = useRef(false);
  const enterOutcome: SessionEnterOutcome = enterFailed
    ? 'failed'
    : connectDone && historyDone && (historyEmpty || chat.messages.length > 0)
    ? 'ready'
    : 'pending';
  const displayStatus = useSessionDisplayStatus({
    sessionKey: sessionId,
    rawStatus: connectionStatus,
    enterOutcome,
  });

  const effectiveIsRequesting = chat.isRequesting || resumedRequesting;
  const exposedChat = useMemo(
    () => (resumedRequesting && !chat.isRequesting ? { ...chat, isRequesting: true } : chat),
    [chat, resumedRequesting],
  );

  // 订阅切回会话后的 OpenClaw 恢复状态：在 connect() 之前注册，确保流式续推与历史合并双向时序不丢不重。
  useEffect(() => {
    setResumedRequesting(false);
    activeResumeRunRef.current = null;
    hasResumedActivityRef.current = false;
    if (!provider) return;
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
        chat.setMessages((current) => prepareMessagesForResumedRun(current, identity));
      } else {
        activeResumeRunRef.current = null;
      }
    });
    const offTerminal = provider.subscribeToResumedTerminalMessage?.((message, run) => {
      hasResumedActivityRef.current = true;
      chat.setMessages((current) => reconcileTerminalResumedMessage(current, message, run));
    });
    return () => {
      offResume?.();
      offTerminal?.();
    };
  }, [provider, chat.setMessages]);

  const prevRef = useRef<string | null>(null);
  useEffect(() => {
    if (!provider || !sessionId) return;
    if (prevRef.current === sessionId) return;
    let cancelled = false;
    prevRef.current = sessionId;
    setConnectDone(false);
    setEnterFailed(false);
    panelRef?.current?.closePanelForce();
    provider
      .connect()
      .then(() => {
        if (!cancelled) {
          setConnectDone(true);
          markRequestReady('chat/connection');
        }
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setEnterFailed(true);
        markRequestReady('chat/connection'); // 失败也回执：page_ready 判 failed 而非永远 pending
        toast.error(error instanceof Error ? error.message : 'Bot 连接失败');
      });
    return () => {
      cancelled = true;
      prevRef.current = null;
      void provider.disconnect();
    };
  }, [provider, sessionId]);

  useEffect(() => {
    if (!provider) return;
    const offState = provider.subscribeToSupportState(setSupportState);
    const offStatus = provider.subscribeToConnectionStatus((event: { status: ProviderConnectionStatus }) =>
      setConnectionStatus(event.status),
    );
    return () => {
      offState();
      offStatus();
    };
  }, [provider]);

  // A2A M2 bootstrap seam：B12 取消四态播报（单行 toast；文案单源 CANCEL_UI_TEXT，
  // 与 v3 路径互不干扰——A2A 未启用时 provider 永不触发该订阅源）。
  useEffect(() => {
    if (!provider) return;
    return provider.subscribeToCancelOutcome?.((outcome) => {
      toast(CANCEL_UI_TEXT[outcome.kind]);
    });
  }, [provider]);

  useEffect(() => {
    if (!provider || !sessionId) return;
    let cancelled = false;
    setHasMoreHistory(false);
    setIsLoadingMoreHistory(false);
    setHistoryProvider(null);
    setHistoryEmpty(false);
    setEnterFailed(false);
    provider
      .loadHistory()
      .then((history: ChatMessage[]) => {
        if (!cancelled) {
          const merged = mergeTaskPreflightMessages(history, listTaskPreflightMessages(sessionId));
          if (hasResumedActivityRef.current || activeResumeRunRef.current) {
            chat.setMessages((current) =>
              mergeHistoryWithResumedMessages(merged, current, activeResumeRunRef.current),
            );
          } else {
            chat.setMessages(merged);
          }
          setHasMoreHistory(provider.hasMoreHistory);
          setHistoryEmpty(merged.length === 0);
          setHistoryProvider(provider);
          markRequestReady('chat/history');
        }
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setEnterFailed(true);
        markRequestReady('chat/history'); // 失败也回执（空态页同样要确认过请求终态）
        toast.error(error instanceof Error ? error.message : '加载历史消息失败');
      });
    return () => {
      cancelled = true;
    };
    // historyRefreshNonce: 点击会话 tab 时递增,即使是同一会话也强制重新拉取历史。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [provider, sessionId, historyRefreshNonce]);

  const send = (text: string, options?: SendFileRefs) => {
    if (!sessionId || !text.trim() || effectiveIsRequesting) return;
    // A2A M2 bootstrap seam：§3.1 context 级发送禁令门——CancelTask 落地"停止未确认"
    // 期间禁发同 context 新消息（文案单源 SEND_BAN_UI_TEXT）；非 A2A 面恒放行。
    if (provider?.isSendBanned?.()) {
      toast.error(SEND_BAN_UI_TEXT);
      return;
    }
    const trimmed = text.trim();
    const displayContent = enrichFileRefContent(trimmed, options?.fileRefDisplay);
    // 打点在 onRequest 之前起闩：流式请求 fetch 观测随实现方绑定（null 句柄即跳过）。
    // engine/botKind：发起即知（台账"区分不同引擎/服务非服务"切分维度）；缺 engine 不注入。
    const perfOp = perfAction
      ? perf.actionStart(perfAction, {
          sessionKey: sessionId,
          ...(bot?.engine ? { engine: bot.engine } : {}),
          ...(bot ? { botKind: bot.botType === 'service' ? ('service' as const) : ('non-service' as const) } : {}),
        })
      : null;
    if (perfOp) {
      perfOpRef.current = perfOp;
      perfCountAtSend.current = chat.messages.length;
      perfFeedbackMarked.current = false;
      perf.markStreamExpected(perfOp);
    }
    chat.onRequest({
      content: trimmed,
      sessionId,
      userMessage: {
        content: displayContent,
        extra: { displayTime: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) },
      },
      ...(options?.resourceReferences ? { resourceReferences: options.resourceReferences } : {}),
      ...(options?.promptFileRefs ? { promptFileRefs: options.promptFileRefs } : {}),
      ...(options?.fileRefDisplay ? { fileRefDisplay: options.fileRefDisplay } : {}),
    });
    // UI 流相位桥第一步：dispatch（WS 传输 fetch 盲区的流时延兜底口径；fetch-SSE 由实现方仲裁）。
    // 基线 = dispatch 前总长 + 自己 echo 的内容长（addMessage 走 setState 异步——基线若在
    // onRequest 后同步取，echo 尚未入列，effect 首跑会被 echo 误判为首字 25ms 假增长）。
    if (perfOp) {
      perfChunkBaseRef.current = messagesContentLength(chat.messages) + displayContent.length;
      perfChunkMarked.current = false;
      perf.markStreamPhase(perfOp, 'dispatched');
    }
  };
  const stop = () => {
    if (!effectiveIsRequesting) return;
    const perfOp = perfOpRef.current;
    if (perfOp) {
      perfOpRef.current = null;
      perf.actionEnd(perfOp, 'cancelled');
    }
    chat.abort();
  };

  // 首反馈观测：请求期间消息列表首次出现增长即首个可见反馈
  //（用户消息上屏/回复开始均算——登记 UI 可感知的最快变化，语义裁决在实现方）。
  useEffect(() => {
    const perfOp = perfOpRef.current;
    if (!perfOp || perfFeedbackMarked.current) return;
    if (chat.messages.length > perfCountAtSend.current) {
      perfFeedbackMarked.current = true;
      perf.markFirstFeedback(perfOp);
    }
  }, [chat.messages.length, perf]);

  // UI 流相位 first-chunk：内容签名超基线（流对占位消息就地更新、length 不变，
  // 依赖数组用 messages 引用——流每块更新都产生新数组，effect 逐块跟跑）。
  useEffect(() => {
    const perfOp = perfOpRef.current;
    if (!perfOp || perfChunkMarked.current) return;
    if (messagesContentLength(chat.messages) > perfChunkBaseRef.current) {
      perfChunkMarked.current = true;
      perf.markStreamPhase(perfOp, 'first-chunk');
    }
  }, [chat.messages, perf]);

  // 终态观测：isRequesting 真转假本轮结束；全程无新消息判 failed（failStage 'request'）。
  // 用户中止走 stop() 的 cancelled 分支（句柄已提前置空，此处不重复终结；
  // 迟到/终结后调用由实现方幂等吞掉）。
  useEffect(() => {
    const was = perfPrevRequesting.current;
    perfPrevRequesting.current = chat.isRequesting;
    if (!was || chat.isRequesting) return;
    const perfOp = perfOpRef.current;
    if (!perfOp) return;
    perfOpRef.current = null;
    const grew = chat.messages.length > perfCountAtSend.current;
    if (grew) {
      perf.markStreamPhase(perfOp, 'completed'); // 流终了相位先于 actionEnd 喂给实现方
      // 最终正文渲染完成（Q0"完整回复"严格口径）：effect 在 DOM commit 后跑，此刻
      // 末条消息已上屏——先于 actionEnd 喂（终结后传由实现方幂等吞掉）。
      perf.markBodyRenderComplete(perfOp);
    }
    perf.actionEnd(perfOp, grew ? 'success' : 'failed', grew ? undefined : 'request');
  }, [chat.isRequesting, perf]);
  const reconnect = async () => {
    if (!provider) return;
    try {
      await provider.reconnect();
      // 手动重连成功回写进入信号：失败态恢复后不卡「连接中」；历史信号由 reloadHistory 回写。
      setEnterFailed(false);
      setConnectDone(true);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '重连失败');
    }
  };
  const loadMoreHistory = async () => {
    if (!provider || !sessionId || isLoadingMoreHistory || !hasMoreHistory) return;
    setIsLoadingMoreHistory(true);
    try {
      const older = await provider.loadMoreHistory();
      if (currentProvider.current !== provider) return;
      if (older.length > 0) {
        chat.setMessages((current) => prependUniqueMessages(current, older));
      }
      setHasMoreHistory(provider.hasMoreHistory);
    } catch (error) {
      if (currentProvider.current !== provider) return;
      toast.error(error instanceof Error ? error.message : '加载更多历史消息失败');
    } finally {
      if (currentProvider.current === provider) setIsLoadingMoreHistory(false);
    }
  };

  const reloadHistory = async () => {
    if (!provider || !sessionId) return;
    try {
      const h = await provider.loadHistory();
      if (currentProvider.current !== provider) return;
      if (hasResumedActivityRef.current || activeResumeRunRef.current) {
        chat.setMessages((current) =>
          mergeHistoryWithResumedMessages(h, current, activeResumeRunRef.current),
        );
      } else {
        chat.setMessages(h);
      }
      setHasMoreHistory(provider.hasMoreHistory);
      setEnterFailed(false);
      setHistoryEmpty(h.length === 0);
      setHistoryProvider(provider);
    } catch (e) {
      if (currentProvider.current !== provider) return;
      setEnterFailed(true);
      toast.error(e instanceof Error ? e.message : '加载历史消息失败');
    }
  };

  return {
    chat: exposedChat,
    supportState,
    connectionStatus: displayStatus.status,
    historyReady: historyDone,
    connectionRuntime,
    send,
    stop,
    reconnect,
    reloadHistory,
    hasMoreHistory,
    isLoadingMoreHistory,
    loadMoreHistory,
  };
}
