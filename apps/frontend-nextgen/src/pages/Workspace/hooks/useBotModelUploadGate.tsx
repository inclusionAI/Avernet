import { getCapabilities } from '@/capabilities';
import type { BotModelBadge } from '@/capabilities';
import { ModelRecommendPanel } from '@/components/Workspace/ChatPanel/ModelRecommendPanel';
import { getModelBadgeLabels, isMultimodalBadge } from '@/domain/modelCapability';
import { useBotModels, withModelBadges } from '@/pages/Workspace/hooks/useBotModels';
import { botModelContextKey, loadCachedBotModels } from '@/services/workspace/botModelCache';
import type { BotChatSessionView, BotModelView, ChatBotView } from '@/services/workspace/botSessionService';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export interface UseBotModelUploadGateResult {
  /** 上传入口点击的统一入口：多模态或未知模型直接上传，已知不支持多模态时弹出模型推荐面板。 */
  requestUpload: (openUpload: () => void) => void;
  /** 模型推荐面板节点；由页面在文件能力区渲染。 */
  panelNode: React.ReactNode;
}

/**
 * 解析当前模型的徽标：优先使用模型列表项上 capability 注入的 badge；
 * 列表尚未加载（如好友 Bot 不拉列表）时按 session.model 直接查 capability，保证已知模型可判定。
 */
function resolveActiveBadge(
  modelId: string | null | undefined,
  listed: BotModelView | null,
): BotModelBadge | null {
  if (listed?.badge) return listed.badge;
  if (!modelId) return null;
  const result = getCapabilities().getModelBadge({ modelId, provider: listed?.provider ?? '' });
  return result.status === 'available' ? result.value : null;
}

/**
 * 上传入口的模型能力门控（需求「添加图片/文件按钮体验优化」方案 B）：
 * - 上传入口始终由 filesSupported 控制渲染，不因当前模型能力隐藏；
 * - 已知当前模型不支持多模态时，弹出模型推荐面板，用户确认切换后再继续上传；
 * - 未知/无徽标模型保留原有上传行为，避免把未配置能力的模型一律拦截；
 * - 模型列表按需加载（仅在上传点击且需要推荐时），不改变进入会话时的请求行为。
 */
export function useBotModelUploadGate(
  bot: ChatBotView | null,
  session: BotChatSessionView | null,
  activeIdentityId: string | null,
  onSessionModelChange: (botId: string, sessionId: string, model: string) => void,
): UseBotModelUploadGateResult {
  // autoLoad=false：列表只在用户点击上传且需要推荐时才拉取，选择动作复用既有实现。
  const { selectModel } = useBotModels(bot, session, activeIdentityId, onSessionModelChange, false);
  const contextKey = botModelContextKey(bot, activeIdentityId);
  const loadedKeyRef = useRef<string | null>(null);
  const [models, setModels] = useState<BotModelView[]>([]);
  const [recommendModels, setRecommendModels] = useState<BotModelView[]>([]);
  const [panelOpen, setPanelOpen] = useState(false);
  const [selectingModelId, setSelectingModelId] = useState<string | null>(null);
  const pendingOpenUploadRef = useRef<(() => void) | null>(null);

  // 切换 Bot/身份时清空按需加载的列表与挂起上传，避免跨上下文误判模型能力。
  useEffect(() => {
    loadedKeyRef.current = null;
    setModels([]);
    setRecommendModels([]);
    setPanelOpen(false);
    pendingOpenUploadRef.current = null;
  }, [contextKey]);

  const ensureModels = useCallback(async (): Promise<BotModelView[]> => {
    if (!bot || !activeIdentityId || bot.isFriendBot) return [];
    if (loadedKeyRef.current === contextKey) return models;
    const res = await loadCachedBotModels(bot, activeIdentityId);
    const next = res.ok ? withModelBadges(res.data) : [];
    loadedKeyRef.current = contextKey;
    setModels(next);
    return next;
  }, [bot, activeIdentityId, contextKey, models]);

  const requestUpload = useCallback((openUpload: () => void) => {
    void (async () => {
      const listed = models.find((model) => model.modelId === session?.model) ?? null;
      const activeBadge = resolveActiveBadge(session?.model, listed);
      const labels = getModelBadgeLabels(activeBadge);
      // 未知/未配置徽标的模型：无法判定能力，保留原有上传行为。
      if (labels.length === 0 || isMultimodalBadge(activeBadge)) {
        openUpload();
        return;
      }
      const list = models.length > 0 ? models : await ensureModels();
      const multimodalModels = list.filter((model) => isMultimodalBadge(model.badge));
      if (multimodalModels.length === 0) {
        toast.error('当前暂无可用的多模态模型，请联系管理员或切换 Bot');
        return;
      }
      pendingOpenUploadRef.current = openUpload;
      setRecommendModels(multimodalModels);
      setPanelOpen(true);
    })();
  }, [ensureModels, models, session?.model]);

  const handleSelectModel = useCallback(async (modelId: string) => {
    setSelectingModelId(modelId);
    try {
      const switched = await selectModel(modelId);
      if (!switched) return;
      setPanelOpen(false);
      const openUpload = pendingOpenUploadRef.current;
      pendingOpenUploadRef.current = null;
      openUpload?.();
    } finally {
      setSelectingModelId(null);
    }
  }, [selectModel]);

  const handlePanelOpenChange = useCallback((next: boolean) => {
    if (!next) pendingOpenUploadRef.current = null;
    setPanelOpen(next);
  }, []);

  const panelNode = (
    <ModelRecommendPanel
      open={panelOpen}
      models={recommendModels}
      selectingModelId={selectingModelId}
      onOpenChange={handlePanelOpenChange}
      onSelect={(modelId) => void handleSelectModel(modelId)}
    />
  );

  return { requestUpload, panelNode };
}
