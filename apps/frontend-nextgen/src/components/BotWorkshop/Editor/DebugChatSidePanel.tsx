/**
 * 调试对话副屏宿主与桥接装配（openspec change: wire-debug-chat-side-panel）。
 *
 * 宿主归属：调试对话不在 SDK ChatLayout 树内，`<AixUI type="panel">` 的
 * PanelComponentTrigger 拿不到 PanelContext（静默 no-op）。本装配把全局
 * PersistentChatLayoutPanelHost（挂在 AppLayout，含所有路由）的持久副屏实例
 * present 成调试专属 owner，并把其 stableHandle 经 PanelContext.Provider 注入
 * 调试消息树，使消息驱动开屏与 /workspace/chat 行为一致。
 *
 * ownerId 约定（design D2）：`debug-chat:{botId}:{ownerId}` 复合 key——render-screens
 * 与 CDN 分桶同为复合口径，防多 owner 同名 bot 串位。切换调试会话的 closePanelForce
 * 清理由 useBotChat 既有 effect 承担（本装配把 panelRef 喂给它即生效）；
 * 切 Bot/卸载由本 hook 的 present/dismiss 生命周期兜底。
 *
 * 桥接（design D3/D4）：useChatBridge 把全局 chatBridge 的 submit/abort/
 * getMessages 定向调试会话。buildRequestParams 镜像 buildSingleChatBridgeRequest
 * 口径（顶层 content + userMessage），extra 不透传——task_ready 卡片"确认"动作
 * 携带的 `__taskAction`/`task` 在此层天然剥除，作为普通消息发给 Bot。
 */
import { usePersistentChatLayoutPanelHost } from '@/components/Workspace/PersistentChatLayoutPanelHost';
import { chatBridge } from '@/services/workspace/chatBridge';
import { useChatBridge } from '@tc-chat/adapters';
import type { PanelHandle } from '@tc-chat/core';
import { useEffect, useRef, type RefObject } from 'react';

/** 调试副屏在持久宿主中的 owner 复合键（design D2，含 botId+ownerId 防串位）。 */
export function debugChatPanelOwnerId(botId: string, ownerId?: string): string {
  return `debug-chat:${botId}:${ownerId ?? ''}`;
}

/**
 * 调试桥路径 buildRequestParams：与 useBotChat.send 同构（顶层 content + sessionId +
 * userMessage），provider 从 params.content 取 query。extra（含 __taskAction/task 被
 * chatBridge.ts 拦截层透传下来的字段）不进入请求参数（design D3）——panelContext 由
 * useChat.onRequest 内部经 panelContext 再次注入（rescue），同 single-chat 口径。
 */
export function buildDebugChatBridgeRequest(sessionId: string, content: string) {
  const displayTime = new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  return {
    content,
    sessionId,
    userMessage: { content, extra: { displayTime } },
  };
}

/**
 * 调试副屏宿主 hook：present 持久宿主的 debug owner，返回注入消息树的
 * PanelContext 值（stableHandle）与喂给 useBotChat/useChatBridge 的 panelRef。
 * 无持久宿主（单测/脱离 AppLayout）时降级为 null——行为回到接线前的静默 no-op。
 */
export function useDebugChatSidePanelHost(botId: string, ownerId?: string) {
  const host = usePersistentChatLayoutPanelHost();
  const panelHandle = host?.handle ?? null;
  // useBotChat 里 effects 需要稳定 ref 读取 handle；每 render 同步派生（同 useBotChat
  // currentProvider 的既有写法，handle 本身是持久宿主的稳定代理，无渲染环风险）。
  const panelRef = useRef<PanelHandle | null>(panelHandle);
  panelRef.current = panelHandle;
  const present = host?.present;
  const dismiss = host?.dismiss;
  useEffect(() => {
    if (!present || !dismiss || !botId) return;
    // defaultOpen:false + host isOpen 状态——副屏挂载即隐藏（width 0），开 tab 才展开。
    const panelOwner = debugChatPanelOwnerId(botId, ownerId);
    present(panelOwner, { defaultOpen: false }, false);
    return () => dismiss(panelOwner, false);
  }, [present, dismiss, botId, ownerId]);
  return { panelHandle, panelRef };
}

/** 把全局 chatBridge 的 submit/abort/getMessages 定向当前调试会话（design D4）。 */
export function useDebugChatBridge(
  chat: Parameters<typeof useChatBridge>[0]['chat'],
  panelRef: RefObject<PanelHandle | null>,
  sessionId: string,
): void {
  useChatBridge({
    bridge: chatBridge,
    chat,
    panelRef,
    buildRequestParams: (content: string) => buildDebugChatBridgeRequest(sessionId, content),
  });
}
