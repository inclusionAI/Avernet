/** useBotSessionBotResources — 单聊资源抽屉「Bot 资源目录」Tab 的数据源
 *  （openspec add-chat-drawer-bot-resource-tab）。
 *
 * 与 useBotEditor 资源段同构的逐目录懒加载树（复用 useResourceListState 的过期票据机制），
 * 但寻址对齐当前会话：
 *   - stage 取会话运行阶段（服务 Bot=online；个人 Bot 不传，后端缺省 draft，与既有调用形态一致）；
 *   - device_uuid 取当前选中实例（与会话文件同一 useBotSessionRange 来源，避免读错实例）；
 *   - owner_id 沿用会话身身份口径。
 * 首拉探测（根目录）按后端 masked 404 判定越权/不可解析 → 上层隐藏整个 Tab；
 * 其余错误进 errors 重试态（列表请求全部静默，错误条由面板呈现，与 workshop 语义一致）。
 * 只读操作集：预览 / 下载 / 复制资源路径（复制路径即引用 —— 粘贴进输入框 Bot 按相对路径自读工作区）。
 */
import type { BotEditorResource, BotEditorResourcePreview } from '@/domain/botEditor';
import type { BotRuntimeStage, ResourceRuntimeScope } from '@/domain/botWorkshop';
import { useResourceListState } from '@/hooks/useResourceListState';
import { useResourcePathClipboard } from '@/hooks/useResourcePathClipboard';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { toast } from 'sonner';

export interface UseBotSessionBotResourcesResult {
  /** 平铺资源行（parentPath 记录目录），树形展开由展示层 buildVisibleResourceTree 完成。 */
  resources: BotEditorResource[];
  loadingPaths: string[];
  /** 已拉取目录（''=根）：展示层据此跳过重复懒加载。 */
  loadedPaths: string[];
  /** key 为失败目录（''=根），呈现重试态；不含被 404 判隐藏的情形。 */
  errors: Record<string, string>;
  /** 根目录已成功拉取或已进入错误态（面板根加载/空态切换依据）。 */
  rootReady: boolean;
  /** 首拉 404（后端对越权与不可解析的 masked 回答）→ 上层隐藏「Bot 资源目录」Tab。 */
  hidden: boolean;
  loadDirectory: (path: string) => Promise<void>;
  retry: (path: string) => Promise<void>;
  preview: (path: string) => Promise<BotEditorResourcePreview>;
  download: (path: string, type: BotEditorResource['type']) => Promise<void>;
  copyPath: (path: string) => Promise<void>;
}

interface BotSessionBotResourcesOptions {
  botId: string | null;
  ownerId?: string;
  stage?: BotRuntimeStage;
  deviceUuid?: string;
  /** 抽屉打开且非好友 Bot 时才探测根目录；关闭态不发起请求。 */
  enabled: boolean;
}

/** strip: 请求错误统一携带 status 的两通道形态（RequestProtocolError / BackendRequestError）。 */
function isNotFoundRequestError(error: unknown): boolean {
  return Boolean(
    error &&
      typeof error === 'object' &&
      'status' in error &&
      (error as { status?: unknown }).status === 404,
  );
}

export function useBotSessionBotResources({
  botId,
  ownerId,
  stage,
  deviceUuid,
  enabled,
}: BotSessionBotResourcesOptions): UseBotSessionBotResourcesResult {
  const scope = useMemo<ResourceRuntimeScope | undefined>(
    () =>
      stage || deviceUuid
        ? { ...(stage ? { stage } : {}), ...(deviceUuid ? { deviceUuid } : {}) }
        : undefined,
    [stage, deviceUuid],
  );
  // stage/实例切换视作换树：拼进 identity 让 useResourceListState 整体复位并重新探测。
  const scopeIdentity = `${stage ?? ''}|${deviceUuid ?? ''}`;
  const { resources, resourceLoadingPaths, resourceErrors, resourceLoadedPaths, startResourceRequest, finishResourceRequest } =
    useResourceListState(botId, ownerId, scopeIdentity);

  // 404 隐藏按「哪个身份串探测出 404」记录：换 Bot/换实例自然复位换树；同身份重开抽屉保持隐藏，
  // 避免每次开抽屉都对注定无权限的目录再打一发请求。
  const probeIdentity = `${botId ?? ''}|${ownerId ?? ''}|${scopeIdentity}`;
  const [hiddenIdentity, setHiddenIdentity] = useState<string | null>(null);
  const hidden = enabled && hiddenIdentity === probeIdentity;

  const listWithScope = useCallback(
    (directory: string) => botEditorService.listResources(botId!, directory, ownerId, true, scope),
    [botId, ownerId, scope],
  );

  const loadDirectory = useCallback(
    async (directory: string) => {
      if (!botId) return;
      // 静默请求（suppressErrorNotification=true）：错误由面板 errors 条 + 重试呈现，
      // toast 走面板/全局通道，这里不吞不抛。
      const ticket = startResourceRequest(directory);
      try {
        const children = await listWithScope(directory);
        if (!finishResourceRequest(ticket, children)) throw new Error('stale resource request');
      } catch (error) {
        finishResourceRequest(ticket, undefined, error);
      }
    },
    [botId, listWithScope, startResourceRequest, finishResourceRequest],
  );

  // 首拉探测根目录：仅一次、成功或错误态后不再重复；404 → 隐藏信号，其余错误留给重试。
  const rootHandled =
    resourceLoadingPaths.includes('') || resourceLoadedPaths.includes('') || Boolean(resourceErrors['']) || hidden;
  useEffect(() => {
    if (!enabled || !botId || rootHandled) return;
    // 迟到结果由 start/finish 的版本票据裁决（identity 变更重开新版本），不做 effect 清理取消——
    // 清理标记会把「发请求触发的重渲染」误判为卸载，吞掉第一次探测的完成回调。
    void (async () => {
      const ticket = startResourceRequest('');
      try {
        const children = await listWithScope('');
        finishResourceRequest(ticket, children);
      } catch (error) {
        if (isNotFoundRequestError(error)) setHiddenIdentity(probeIdentity);
        else finishResourceRequest(ticket, undefined, error);
      }
    })();
    // eslint 并列依赖：probeIdentity 参与判定 hidden/rootHandled，变更即重判。
  }, [enabled, botId, rootHandled, probeIdentity, startResourceRequest, finishResourceRequest, listWithScope]);

  const preview = useCallback(
    (path: string) => botEditorService.previewResource(botId!, path, ownerId, scope),
    [botId, ownerId, scope],
  );

  const download = useCallback(
    async (path: string, type: BotEditorResource['type']) => {
      if (!botId) return;
      try {
        const blob =
          type === 'folder'
            ? await botEditorService.downloadResourceDirectory(botId, path, ownerId, scope)
            : await botEditorService.downloadResource(botId, path, ownerId, scope);
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        const name = path.split('/').pop() || 'resource';
        anchor.download = type === 'folder' ? `${name}.zip` : name;
        anchor.click();
        URL.revokeObjectURL(url);
      } catch (error) {
        toast.error(error instanceof Error ? error.message : type === 'folder' ? '文件夹下载失败' : '文件下载失败');
      }
    },
    [botId, ownerId, scope],
  );

  const copyPath = useResourcePathClipboard();

  return {
    resources,
    loadingPaths: resourceLoadingPaths,
    loadedPaths: resourceLoadedPaths,
    errors: resourceErrors,
    rootReady: resourceLoadedPaths.includes('') || Boolean(resourceErrors['']),
    hidden,
    loadDirectory,
    retry: loadDirectory,
    preview,
    download,
    copyPath,
  };
}
