import type { BotRuntimeStage, ResourceRuntimeScope } from '@/domain/botWorkshop';
import type {
  BotCapabilitySet,
  BotEditorEngineStatus,
  BotEditorMcp,
  BotEditorResource,
  BotEditorRoutine,
  BotEditorRoutineInput,
  BotEditorSkill,
  BotRenderScreen,
  BotRenderScreenInput,
} from '@/domain/botEditor';
import { useBotEditorCandidates } from '@/hooks/useBotEditorCandidates';
import { useBotEngineConfig } from '@/hooks/useBotEngineConfig';
import { useBotLocalSkillUpload } from '@/hooks/useBotLocalSkillUpload';
import { useResourcePathClipboard } from '@/hooks/useResourcePathClipboard';
import { useRoutineActivation } from '@/hooks/useRoutineActivation';
import { useResourceListState } from '@/hooks/useResourceListState';
import { useSkillSetActivation } from '@/hooks/useSkillSetActivation';
import { bumpBotCapabilityVersion } from '@/stores/botCapabilityVersionStore';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import {
  createEditorGate,
  editorServiceClassifications,
} from '@/services/botWorkshop/editorReadonlyGate';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

export function useBotEditor(
  botId: string | null,
  serviceBot = false,
  spaceId?: string,
  enabled = true,
  ownerId?: string,
  isOwner = false,
  deployment = 'cloud',
  engine = '',
  // 只读不变式(bot-detail-readonly-invariant):false 时经 gate 拒绝一切配置写方法,
  // act()/绕行直调/子 hook 的写路径统一收口;读方法不受影响。
  editable = true,
  resourceStage?: BotRuntimeStage,
  resourcesActive = true,
) {
  const editableRef = useRef(editable);
  editableRef.current = editable;
  // gated 实例只建一次:isEditable 走 ref 读取最新值,避免代理身份抖动引发下游
  // useCallback/useEffect 依赖失稳(renderLoopTripwire 防的就是这类循环)。
  const editorService = useMemo(
    () => createEditorGate(botEditorService, editorServiceClassifications.botEditor, () => editableRef.current),
    [],
  );
  const resourceScope = useMemo<ResourceRuntimeScope | undefined>(
    () => serviceBot && resourceStage ? { stage: resourceStage } : undefined,
    [serviceBot, resourceStage],
  );
  // Preserve the existing personal/legacy request shape when no scope is supplied.
  const resourceScopeArgs = useMemo<[] | [ResourceRuntimeScope]>(
    () => resourceScope ? [resourceScope] : [],
    [resourceScope],
  );
  const copyResourcePath = useResourcePathClipboard();
  const [skills, setSkills] = useState<BotEditorSkill[]>([]);
  const uploadSkillFolder = useBotLocalSkillUpload(botId, setSkills, ownerId, editorService);
  const [skillSets, setSkillSets] = useState<BotCapabilitySet[]>([]);
  const skillSetActivation = useSkillSetActivation(botId, setSkillSets, ownerId, editorService);
  const [mcps, setMcps] = useState<BotEditorMcp[]>([]);
  const [capabilityLoadError, setCapabilityLoadError] = useState<string>();
  const candidates = useBotEditorCandidates(botId, spaceId, ownerId, editorService);
  const { resources, resourceLoadingPaths, resourceErrors, resourceLoadedPaths, startResourceRequest, finishResourceRequest } = useResourceListState(botId, ownerId, `${resourceScope?.stage ?? ''}:${resourcesActive}`);
  const [screens, setScreens] = useState<BotRenderScreen[]>([]);
  const [routines, setRoutines] = useState<BotEditorRoutine[]>([]);
  const routineActivation = useRoutineActivation(botId, ownerId, setRoutines, editorService);
  const engineConfig = useBotEngineConfig(botId, ownerId, isOwner, editorService);
  const [engineStatus, setEngineStatus] = useState<BotEditorEngineStatus>();
  const [mcpCallTypes, setMcpCallTypes] = useState<Record<string, 'caller' | 'owner'>>({});
  const [callerContextEditable, setCallerContextEditable] = useState(false);
  const [updatingCallType, setUpdatingCallType] = useState<string>();
  const [loading, setLoading] = useState(Boolean(botId));
  const refreshResources = useCallback(async () => {
    if (!botId || !enabled || !resourcesActive) return;
    const resourceTicket = startResourceRequest('');
    try {
      const items = await editorService.listResources(botId, '', ownerId, true, ...resourceScopeArgs);
      finishResourceRequest(resourceTicket, items);
    } catch (error) {
      finishResourceRequest(resourceTicket, undefined, error);
    }
  }, [botId, enabled, ownerId, resourceScopeArgs, resourcesActive]);
  // Load on entry, re-entry and runtime changes; capability loading stays independent.
  useEffect(() => { void refreshResources(); }, [refreshResources]);
  // silent 模式跳过 setLoading(true/false)：后台数据照刷，但编辑区不闪 Spin、不卸载弹窗（用于删除等就地操作）。
  const load = useCallback(async (options?: { silent?: boolean }) => {
    if (!botId || !enabled) return;
    if (!options?.silent) setLoading(true);
    try {
      const data = await editorService.load(botId, ownerId, deployment, engine, true);
      setSkills(data.skills);
      setSkillSets(data.skillSets);
      setMcps(data.mcps);
      setCapabilityLoadError(data.capabilityLoadError);
      setScreens(data.screens);
      setRoutines(data.routines);
      setEngineStatus(data.engineStatus);
      if (serviceBot) {
        const callerContext = await editorService.getCallerContext(botId, ownerId).catch(() => undefined);
        setMcpCallTypes(callerContext?.mcpCallTypes ?? {});
        setCallerContextEditable(callerContext?.editable ?? false);
      } else {
        setMcpCallTypes({});
        setCallerContextEditable(false);
      }
      if (data.errors) toast.warning(`${data.errors} 个配置模块暂时无法加载`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : '编辑配置加载失败');
    } finally {
      if (!options?.silent) setLoading(false);
    }
  }, [botId, enabled, serviceBot, spaceId, ownerId, deployment, engine]);
  useEffect(() => {
    void load();
  }, [botId, load]);
  const act = useCallback(
    async (work: () => Promise<unknown>, message: string, options?: { silent?: boolean }) => {
      try {
        await work();
        toast.success(message);
        await load(options);
        await refreshResources();
      } catch (error) {
        // 协议层已默认提示(alreadyHandled)的错误经 safeReportError 跳过,避免双重 toast;
        // 纯前端错误仍在此提示一次。失败仍须 throw:调用方(如 RenderScreenPanel.save)
        // 靠 rejection 跳过 close() 保留表单内容,吞错会清空用户输入。
        safeReportError(error);
        throw error;
      }
    },
    [load, refreshResources],
  );
  return {
    skills,
    skillSets,
    pendingSkillSetToggle: skillSetActivation.pendingSkillSetToggle,
    mcps,
    capabilityLoadError,
    ...candidates,
    resources,
    resourceErrors,
    resourceLoadedPaths,
    screens,
    routines,
    engineConfig: engineConfig.config,
    savedEngineConfig: engineConfig.savedConfig,
    engineStatus,
    setEngineConfig: engineConfig.setConfig,
    engineConfigLoading: engineConfig.loading,
    loadEngineConfig: engineConfig.load,
    loading,
    reload: async (options?: { silent?: boolean }) => {
      await Promise.all([load(options), refreshResources()]);
    },
    toggleSkill: (skill: BotEditorSkill) =>
      act(async () => {
        await editorService.toggleSkill(botId!, skill, ownerId);
        // 本地 Skill 启用态可能改变 /skill 菜单可见性(成员基础上叠加 Installation),bump 让命令菜单即时失效。
        bumpBotCapabilityVersion(botId!);
      }, skill.active ? 'Skill 已停用' : 'Skill 已启用'),
    deleteSkill: (id: string) =>
      act(
        async () => {
          await editorService.deleteSkill(botId!, id, ownerId);
          // 乐观移除卡片，避免静默全量重载期间卡片滞留(~1s)
          setSkills((current) => current.filter((skill) => skill.id !== id));
        },
        'Skill 已删除',
        { silent: true },
      ),
    uploadSkill: async (file: File) => {
      const uploaded = await editorService.uploadSkill(botId!, file, ownerId);
      if (uploaded) {
        setSkills((current) => [uploaded, ...current.filter((item) => item.id !== uploaded.id)]);
      } else {
        await load({ silent: true });
      }
      toast.success('Skill 已上传');
      return uploaded;
    },
    setMcpActive: (mcp: BotEditorMcp, active: boolean) =>
      act(() => editorService.setMcpActive(botId!, mcp, active, ownerId), active ? 'MCP 已添加' : 'MCP 已移除'),
    createDirectory: (path: string) => act(() => editorService.createDirectory(botId!, path, ownerId), '目录已创建'),
    browseResources: async (directory = '') => {
      const ticket = startResourceRequest(directory);
      try {
        const items = await editorService.listResources(botId!, directory, ownerId, true, ...resourceScopeArgs);
        finishResourceRequest(ticket, items);
      } catch (error) {
        finishResourceRequest(ticket, undefined, error);
      }
    },
    // 重拉已加载的资源目录（根目录始终在内）。teclaw 等引擎以运行容器为文件源，
    // 调试对话产出的新文件只在重新 list 时可见；资源树没有推送通道，由调用方
    // （如编辑页在调试对话一轮结束时）按需触发。finishResourceRequest 在刷新
    // 父目录时会作废全部已加载子孙目录的票根，故必须「根在前、深度浅的在前」
    // 串行重拉——先发子目录票再刷父目录会把子目录的刷新整批作废。
    // resourceScopeArgs 与 browseResources/loadResourceDirectory 保持一致：service bot
    // 须按运行容器作用域 list 才能命中调试对话中产出的新文件，缺省会落到云端存储。
    refreshResources: async () => {
      if (!botId || !enabled) return;
      const directories = ['', ...resourceLoadedPaths.filter((item) => item !== '')].sort(
        (a, b) => a.split('/').length - b.split('/').length || a.localeCompare(b),
      );
      for (const directory of directories) {
        const ticket = startResourceRequest(directory);
        try {
          const items = await editorService.listResources(botId, directory, ownerId, true, ...resourceScopeArgs);
          finishResourceRequest(ticket, items);
        } catch (error) {
          finishResourceRequest(ticket, undefined, error);
        }
      }
    },
    searchResources: (keyword: string) => editorService.searchResources(botId!, keyword, ownerId, ...resourceScopeArgs),
    deleteResource: (path: string) => act(() => editorService.deleteResource(botId!, path, ownerId), '资源已删除'),
    uploadResource: (path: string, file: File, overwrite = false) =>
      act(() => editorService.uploadResource(botId!, path, file, overwrite, ownerId), '资源已上传'),
    previewResource: (path: string) => editorService.previewResource(botId!, path, ownerId, ...resourceScopeArgs),
    copyResourcePath,
    downloadResource: async (path: string, type: BotEditorResource['type']) => {
      try {
        const blob =
          type === 'folder'
            ? await editorService.downloadResourceDirectory(botId!, path, ownerId, ...resourceScopeArgs)
            : await editorService.downloadResource(botId!, path, ownerId, ...resourceScopeArgs);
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
    saveScreen: (input: BotRenderScreenInput, id?: number) =>
      act(
        () =>
          id
            ? editorService.updateScreen(botId!, id, input, ownerId)
            : editorService.createScreen(botId!, input, ownerId),
        id ? '副屏配置已更新' : '副屏配置已创建',
      ),
    createSkillSet: (name: string) => act(() => editorService.createSkillSet(botId!, name, ownerId), '能力集已创建'),
    updateSkillSet: (id: string, name: string) =>
      act(() => editorService.updateSkillSet(botId!, id, name, ownerId), '能力集已更新'),
    deleteSkillSet: (id: string) => act(() => editorService.deleteSkillSet(botId!, id, ownerId), '能力集已删除'),
    setSkillSetActive: skillSetActivation.setSkillSetActive,
    setSkillSetSkill: (setId: string, skillId: string, active: boolean) =>
      act(async () => {
        await editorService.setSkillSetSkill(botId!, setId, skillId, active, ownerId);
        // 集内成员增删改变 /skill 菜单可见性,bump 让命令菜单即时失效(openspec link-capability-disable-to-chat-composer)。
        bumpBotCapabilityVersion(botId!);
      }, active ? 'Skill 已加入能力集' : 'Skill 已移出能力集'),
    addSkillCenterReferences: (setId: string, skillCodes: string[]) =>
      act(async () => {
        await editorService.addSkillCenterReferences(botId!, setId, skillCodes, ownerId);
        bumpBotCapabilityVersion(botId!);
      }, 'SkillCenter Skill 已加入能力集'),
    uploadSkillFolder,
    setSkillSetMcp: (setId: string, serverCode: string, active: boolean) =>
      act(async () => {
        try {
          await editorService.setSkillSetMcp(botId!, setId, serverCode, active, ownerId, isOwner);
        } catch (error) {
          const failure = error as { data?: { code?: number | string }; toastKey?: string };
          if (!active || String(failure?.data?.code) !== '403202') throw error;
          if (failure.toastKey) useErrorNotifyStore.getState().cancel(failure.toastKey);
          throw new Error(
            isOwner
              ? '无法添加，请去 MCP 详情页申请权限后重试'
              : 'Bot 所有者尚无此 MCP 的使用权限，请联系所有者申请权限后重试。',
          );
        }
        bumpBotCapabilityVersion(botId!);
      }, active ? 'MCP 已加入能力集' : 'MCP 已移出能力集'),
    mcpCallTypes,
    callerContextEditable,
    updatingCallType,
    updateMcpCallType: async (serverCode: string, callType: 'caller' | 'owner') => {
      setUpdatingCallType(serverCode);
      try {
        const applied = await editorService.updateMcpCallType(botId!, serverCode, callType, ownerId);
        setMcpCallTypes((current) => ({ ...current, [serverCode]: applied }));
        toast.success('调用身份已更新');
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '调用身份更新失败');
        throw error;
      } finally {
        setUpdatingCallType(undefined);
      }
    },
    loadResourceDirectory: async (directory: string) => {
      const ticket = startResourceRequest(directory);
      try {
        const children = await editorService.listResources(botId!, directory, ownerId, true, ...resourceScopeArgs);
        if (!finishResourceRequest(ticket, children)) throw new Error('stale resource request');
      } catch (error) {
        finishResourceRequest(ticket, undefined, error);
        throw error;
      }
    },
    resourceLoadingPaths,
    deleteScreen: (id: number) => act(() => editorService.deleteScreen(botId!, id, ownerId), '副屏配置已删除'),
    saveRoutine: (input: BotEditorRoutineInput, id?: string) =>
      act(
        () =>
          id
            ? editorService.updateRoutine(botId!, id, input, ownerId)
            : editorService.createRoutine(botId!, input, ownerId),
        id ? '定时任务已更新' : '定时任务已创建',
      ),
    loadRoutineModels: () => editorService.listRoutineModels(botId!, ownerId),
    toggleRoutine: routineActivation.toggleRoutine,
    pendingRoutineToggle: routineActivation.pendingRoutineToggle,
    deleteRoutine: (id: string) => act(() => editorService.deleteRoutine(botId!, id, ownerId), '定时任务已删除'),
    saveEngineConfig: engineConfig.save,
    restoreDefaultEngineConfig: engineConfig.restoreDefaults,
    restoringDefaultEngineConfig: engineConfig.restoring,
  };
}
