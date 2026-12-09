/** useBotSessionFilesFeature — 装配单聊会话文件的上传/管理/引用 + /clear /skill 命令,
 *  返回 ChatPanel 所需的 fileChip / command / fileToolbar / senderRef / 副屏面板节点。 */
import type { BotRuntimeStage } from '@/domain/botWorkshop';
import { supportsBotSessionFiles } from '@/domain/botSessionFileCapability';
import type { ComposerCapabilitySetsState } from '@/components/Workspace/CapabilitySetViewer/types';
import { BotSessionFileOverlays } from '@/pages/Workspace/components/BotSessionFiles/BotSessionFileOverlays';
import { useBotResourceJump } from '@/pages/Workspace/hooks/useBotResourceJump';
import { useBotSessionBotResources, type UseBotSessionBotResourcesResult } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { useBotSessionCommands } from '@/pages/Workspace/hooks/useBotSessionCommands';
import { useBotCapabilitySets } from '@/pages/Workspace/hooks/useBotCapabilitySets';
import { useBotSessionFileUpload } from '@/pages/Workspace/hooks/useBotSessionFileUpload';
import { useBotSessionRange } from '@/pages/Workspace/hooks/useBotSessionRange';
import { useBotSessionFiles } from '@/pages/Workspace/hooks/useBotSessionFiles';
import { useBotSkills } from '@/pages/Workspace/hooks/useBotSkills';
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { resolveChatRuntimeStage, type BotChatSessionView, type ChatBotView } from '@/services/workspace/botSessionService';
import type { CommandConfig, FileChipConfig, PendingFileChip, SenderRef } from '@tc-chat/ui/es/Sender';
import { FileIcon } from 'lucide-react';
import { useCallback, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

export interface UseBotSessionFilesFeatureResult {
  filesSupported: boolean;
  senderRef: React.RefObject<SenderRef | null>;
  fileChip: FileChipConfig;
  command: CommandConfig;
  fileToolbar: React.ReactNode;
  featureNode: React.ReactNode;
  /** 打开文件管理副屏（验收微调：入口迁至顶栏，供 ChatPanel onManageFiles 调用）。 */
  openFileDrawer: () => void;
  /** 关闭文件管理副屏（供 ChatPanel 顶栏入口的选中态切换）。 */
  closeFileDrawer: () => void;
  /** 文件管理副屏当前是否打开（供顶栏入口选中态反馈）。 */
  fileDrawerOpen: boolean;
  /** 打开文件上传 Modal（供 ComposerCapabilitiesMenu onUpload 调用）。 */
  openUpload: () => void;
  /** Cancel pending uploads when the owning debug input scope unmounts. */
  cancelUploads: () => void;
  /** 「通用协作能力」能力集只读查看装配（我的/团队空间 Bot 非空；好友 Bot 为 null，
   *  「通用协作能力」文案区随之不渲染，规格见 add-composer-capability-set-viewer）。 */
  capabilitySets: ComposerCapabilitySetsState | null;
  /** 「Bot 资源目录」只读 Tab 的数据源（openspec add-chat-drawer-bot-resource-tab）。 */
  botResources: UseBotSessionBotResourcesResult;
  /** Tab 露出裁决：好友 Bot 不露出，首拉 404（masked）后收起。 */
  botResourceTabEnabled: boolean;
}

interface BotSessionFilesFeatureOptions {
  /** 对话会话传 true；编辑调试传 false，保持运维请求不携带 f_user_id。 */
  subjectScoped?: boolean;
}

export function useBotSessionFilesFeature(
  bot: ChatBotView | null,
  session: BotChatSessionView | null,
  userId: string | null,
  onClear: () => Promise<void>,
  stageOverride?: BotRuntimeStage,
  options: BotSessionFilesFeatureOptions = {},
): UseBotSessionFilesFeatureResult {
  const filesSupported = supportsBotSessionFiles(bot);
  const botId = filesSupported ? bot?.realBotId ?? null : null;
  const sessionId = session?.sessionId ?? null;
  const ownerId = bot?.ownerId;
  // Debug input supplies its exact stage; ordinary callers retain their existing request shape.
  const stage = stageOverride ?? (
    bot?.botType === 'service' && (bot.isTeamBot || bot.isFriendBot || bot.runtimeStage === 'online')
      ? resolveChatRuntimeStage(bot)
      : undefined);

  // 多实例选中实例范围(openspec add-session-files-device-uuid):与会话列表/IAM token 同一
  // range 取值源(useBotSessionRange → instanceSelectionByBotId)。supportsConversationInstanceScope
  // 已排除 Caller、好友 Bot 与 teclaw——这些对话按会话主体寻址，不携带 device_uuid。
  const instanceRange = useBotSessionRange(bot);
  const deviceUuid = instanceRange?.deviceUuid;

  // 对话栏目本人会话全链携带 f_user_id；Bot 编辑调试显式关闭 subject scope，
  // 继续保持原运维请求形状。好友链路保留既有 subject 参数。
  const friendUserId = options.subjectScoped !== false || bot?.isFriendBot
    ? userId ?? undefined
    : undefined;

  const files = useBotSessionFiles(
    botId,
    sessionId,
    userId,
    ownerId,
    friendUserId,
    stage,
    deviceUuid,
  );
  const upload = useBotSessionFileUpload(
    botId,
    sessionId,
    userId,
    ownerId,
    friendUserId,
    stage,
    deviceUuid,
  );
  const skillsState = useBotSkills(bot, userId, false);
  // 「通用协作能力」能力集装配：好友 Bot / 不可会话 Bot 为 null（文案区随之隐藏）。
  const capabilitySets = useBotCapabilitySets(bot, userId);
  const senderRef = useRef<SenderRef | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);

  const insertChips = useCallback((file: BotSessionFileView) => {
    const chips: PendingFileChip[] = [{ resource_id: file.resourceId, display_name: file.displayName }];
    senderRef.current?.insertFileChips?.(chips);
    senderRef.current?.focus?.();
    setDrawerOpen(false);
    toast.success(`已引用「${file.displayName}」`);
  }, []);

  const handleReference = useCallback(
    (file: BotSessionFileView) => {
      if (file.status !== 'ready') {
        toast.warning('文件未就绪,暂不可引用');
        return;
      }
      insertChips(file);
    },
    [insertChips],
  );

  // 资源目录文件引用（遗留问题：复制路径→关面板→粘贴 动线过长）：无会话 resource_id、不转
  // chip，引用形态=路径文本直插输入框收件位（与「复制路径即引用」同口径，Bot 按相对路径自读），
  // 点击即完成 复制+粘贴+收抽屉 三步。
  const handleReferenceResourcePath = useCallback((path: string) => {
    senderRef.current?.insert(path, 'end');
    senderRef.current?.focus?.();
    setDrawerOpen(false);
    toast.success(`已引用「${path}」`);
  }, []);

  const addReadyUploadsToSession = useCallback(() => {
    const readyTasks = upload.tasks.filter((task) => task.phase === 'ready' && task.resourceId);
    if (readyTasks.length === 0) {
      toast.warning('暂无已完成上传的文件可添加');
      return;
    }
    senderRef.current?.insertFileChips?.(
      readyTasks.map((task) => ({ resource_id: task.resourceId as string, display_name: task.name })),
    );
    senderRef.current?.focus?.();
    readyTasks.forEach((task) => upload.removeTask(task.localId));
    setUploadOpen(false);
    toast.success(`已添加 ${readyTasks.length} 个文件至会话`);
  }, [upload.removeTask, upload.tasks]);

  const handleSelectSkill = useCallback((skillName: string) => {
    // 选中后的文本插入由命令面板默认替换完成（subConfig.format 定制 `/${name}`，触发
    // token 被整段替换为 `/task-loop `）。此处不再 insert('end')：它基于受控回流前的
    // 旧 DOM 追加，会覆盖面板的替换结果，造成 '/s/task-loop' 残留（2026-11-04 实测
    // 反馈修复）；签名保留供 buildBotSessionCommandItems 的 subConfig.onSelect 调用。
    void skillName;
    senderRef.current?.focus?.();
  }, []);

  const enabled = !!botId && !!sessionId && !!userId;
  // 桌面 Bot 只禁用文件能力；Skill 使用真实 Bot 地址与会话资格独立判断。
  const canUseSkills = !!bot?.realBotId && !!sessionId && !!userId && !!bot.chatable && !bot.isFriendBot;

  const fileChip = useMemo<FileChipConfig>(
    () => ({
      label: '文件',
      icon: <FileIcon className="h-4 w-4" />,
      onPick: () => {
        if (!enabled) return;
        setDrawerOpen(true);
      },
      onRemove: () => {},
    }),
    [enabled],
  );

  const command = useBotSessionCommands({
    enabled, canUseFiles: filesSupported, canUseSkills, files, skillsState, handleReference, handleSelectSkill, onClear,
  });

  // 上传文件仍在 ComposerCapabilitiesMenu（onUpload）；文件管理入口已迁至单聊顶栏
  // （ChatPanel onManageFiles → openFileDrawer），fileToolbar 不渲染独立按钮。
  const fileToolbar = useMemo(() => null, []);

  const openFileDrawer = useCallback(() => { if (enabled) setDrawerOpen(true); }, [enabled]);
  const closeFileDrawer = useCallback(() => setDrawerOpen(false), []);
  const openUpload = useCallback(() => { if (enabled) setUploadOpen(true); }, [enabled]);

  // 资源管理面板 → Bot 完整资源目录：露出/置灰/跨空间切换由独立 Hook 承担。
  const resourceJump = useBotResourceJump(bot, stage);

  // 「Bot 资源目录」只读 Tab（openspec add-chat-drawer-bot-resource-tab）：可见性与跳转图标
  // 同口径（好友 Bot 不露出）；寻址对齐当前会话（stage/deviceUuid 同源）；首拉 404 的
  // masked 回答由数据源给出 hidden 信号，整 Tab 收起（真实防线在后端，隐藏只是不诱导）。
  const botResourceTabVisible = filesSupported && !bot?.isFriendBot;
  const botResources = useBotSessionBotResources({
    botId,
    ownerId,
    stage,
    deviceUuid,
    enabled: botResourceTabVisible && drawerOpen,
  });
  const botResourceTabEnabled = botResourceTabVisible && !botResources.hidden;

  const featureNode = filesSupported ? (
    <BotSessionFileOverlays
      botId={botId}
      sessionId={sessionId}
      userId={userId}
      ownerId={ownerId}
      stage={stage}
      deviceUuid={deviceUuid}
      friendUserId={friendUserId}
      files={files}
      upload={upload}
      drawerOpen={drawerOpen}
      uploadOpen={uploadOpen}
      onCloseDrawer={closeFileDrawer}
      onCloseUpload={() => setUploadOpen(false)}
      onOpenUpload={openUpload}
      onAddToSession={addReadyUploadsToSession}
      onReference={handleReference}
      onReferenceResource={handleReferenceResourcePath}
      resourceJump={resourceJump}
      botResources={botResources}
      botResourceTabEnabled={botResourceTabEnabled}
    />
  ) : null;

  return {
    filesSupported,
    senderRef,
    fileChip,
    command,
    fileToolbar,
    featureNode,
    openFileDrawer,
    closeFileDrawer,
    fileDrawerOpen: drawerOpen,
    openUpload,
    cancelUploads: upload.cancelAll,
    capabilitySets,
    botResources,
    botResourceTabEnabled,
  };
}
