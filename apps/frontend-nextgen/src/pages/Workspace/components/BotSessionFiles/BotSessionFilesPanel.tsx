import type { BotRuntimeStage } from '@/domain/botWorkshop';
import { Empty, IconButton, Skeleton } from '@/components/ui';
import { Segmented } from '@/components/ui/Segmented';
import { TooltipProvider } from '@/components/ui/Tooltip';
import type { UseBotSessionBotResourcesResult } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { useBotResourceDirectoryPreview } from '@/pages/Workspace/hooks/useBotResourceDirectoryPreview';
import { useBotSessionFilePreview } from '@/pages/Workspace/hooks/useBotSessionFilePreview';
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { cn } from '@/utils/cn';
import { FileText, FolderOpen, Upload, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { PreviewPane } from '../GroupChatPane/SessionFilesPreviewPane';
import { BotResourceDirectoryPane } from './BotResourceDirectoryPane';
import { BotSessionFilesRow } from './BotSessionFilesRow';
import { ResourceSourceTabs } from './ResourceSourceTabs';
import {
  getSessionFileCategory,
  SESSION_FILE_CATEGORY_LABELS,
  type SessionFileCategory,
} from '../SessionFileTypeIcon';

export interface BotSessionFilesPanelProps {
  readyFiles: BotSessionFileView[];
  isLoadingList: boolean;
  botId?: string;
  sessionId?: string;
  userId?: string;
  ownerId?: string;
  stage?: BotRuntimeStage;
  /** 多实例选中实例(openspec add-session-files-device-uuid 扩展段),预览内容链定向;缺省不携带 */
  deviceUuid?: string;
  /** 好友会话身份(2026-11-19 需求追加:预览内容链携带 f_user_id),缺省不携带 */
  friendUserId?: string;
  onClose: () => void;
  onUploadClick: () => void;
  onOpen: () => void;
  onDelete: (file: BotSessionFileView) => void;
  onDownload: (file: BotSessionFileView) => void;
  onReference: (file: BotSessionFileView) => void;
  /** 「Bot 资源目录」Tab 文件行「引用到输入框」：路径文本直插输入框；缺省不渲染该按钮。 */
  onReferenceResource?: (path: string) => void;
  /** 跳转 Bot 完整资源目录入口；不传则不渲染（好友 Bot 等场景）。 */
  resourceJump?: BotResourceJump;
  /** 「Bot 资源目录」只读 Tab 数据源（add-chat-drawer-bot-resource-tab）；缺省/false 时无 Tab 栏、单视图原样。 */
  botResources?: UseBotSessionBotResourcesResult;
  botResourceTabEnabled?: boolean;
}

/** 资源面板 → Bot 完整资源目录的跳转入口状态：露出、置灰原因与执行均由上层 Hook 决定。 */
export interface BotResourceJump {
  available: boolean;
  /** 不可用时的原因提示，同时作为无障碍名称与悬停提示。 */
  disabledReason?: string;
  onJump: () => void;
}

/**
 * 单聊「资源管理」右侧副屏（dmore artboard-008 对齐）：
 * 48px 标题行 + 32px 筛选条（Segmented 分段控件 + 上传图标钮）+ 61px 紧排文件行。
 * 容器由父级提供（ResizableWorkspaceSidebar 语义）；内部为下钻式两视图：
 * 列表视图为主，点击文件行本体或行内「预览」按钮切到预览视图（带「返回文件列表」）；
 * 预览视图头部支持「引用到输入框」与「下载」。
 * 行/预览内核自 BotSessionFilesModal 迁移，数据 Hook 与行为不变
 * （含单聊特有的「引用到输入框」行操作）。
 */
export function BotSessionFilesPanel({
  readyFiles,
  isLoadingList,
  botId,
  sessionId,
  userId,
  ownerId,
  stage,
  deviceUuid,
  friendUserId,
  onClose,
  onUploadClick,
  onOpen,
  onDelete,
  onDownload,
  onReference,
  onReferenceResource,
  resourceJump,
  botResources,
  botResourceTabEnabled,
}: BotSessionFilesPanelProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [category, setCategory] = useState<SessionFileCategory | 'all'>('all');
  const [resourceTab, setResourceTab] = useState<'session' | 'directory'>('session');
  // 「Bot 资源目录」Tab 下钻预览目标（工作区相对路径；2026-12-04 验收：与「会话资源」预览统一为
  // 同一下钻 PreviewPane，替代原悬浮抽屉）。null = 停留在目录树。
  const [directoryPreviewPath, setDirectoryPreviewPath] = useState<string | null>(null);
  const showResourceTabs = Boolean(botResources && botResourceTabEnabled);
  const activeResourceTab = showResourceTabs && resourceTab === 'directory' ? 'directory' : 'session';
  // 面板挂载即触发一次列表刷新（对齐旧 Modal 的 open 转变 effect 语义；
  // 副屏面板由父级条件渲染，挂载 == 打开）。
  // sessionId 入依赖：副屏保持打开时切换会话（组件不卸载），列表已被 resetForSession
  // 清空，若刷新仅挂载时触发一次，新会话文件列表将永远不加载——会话切换需再触发一次。
  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;
  useEffect(() => {
    onOpenRef.current();
  }, [sessionId]);

  // 类型筛选 Tab（对齐设计稿「全部/文档/代码」形态）：不做设计稿外的计数装饰，
  // 按实际存在的大类动态生成；单聊无 mimeType，按文件名判定（与其预览 Hook 口径一致）。
  const categoryOptions = useMemo(() => {
    const order = ['media', 'document', 'code', 'sheet', 'other'] as const;
    const present = new Set<SessionFileCategory>();
    for (const file of readyFiles) present.add(getSessionFileCategory(file.displayName));
    return [
      { value: 'all' as const, label: '全部' },
      ...order.filter((c) => present.has(c)).map((c) => ({ value: c, label: SESSION_FILE_CATEGORY_LABELS[c] })),
    ];
  }, [readyFiles]);

  // 过滤失效兜底：选中大类下最后一个文件被删后渲染回「全部」（同帧派生，不闪空态）。
  const effectiveCategory = categoryOptions.some((o) => o.value === category) ? category : 'all';
  const visibleFiles = useMemo(
    () =>
      effectiveCategory === 'all'
        ? readyFiles
        : readyFiles.filter((f) => getSessionFileCategory(f.displayName) === effectiveCategory),
    [readyFiles, effectiveCategory],
  );

  const selectedFile = useMemo(
    () => readyFiles.find((f) => f.resourceId === selectedId) ?? null,
    [readyFiles, selectedId],
  );

  const preview = useBotSessionFilePreview(selectedFile, {
    botId: botId ?? null,
    sessionId: sessionId ?? null,
    userId: userId ?? null,
    ownerId,
    stage,
    // 多实例选中实例(openspec add-session-files-device-uuid 扩展段),缺省不携带
    deviceUuid,
    // 好友会话身份(2026-11-19 需求追加:预览内容链携带 f_user_id),缺省不携带
    friendUserId,
  });

  const previewFile: { name: string; size: number } | null = selectedFile
    ? { name: selectedFile.displayName, size: selectedFile.sizeBytes ?? 0 }
    : null;

  // 目录下钻目标行：按工作区相对路径从数据源解析；换 Bot/换实例后数据源整体复位、
  // 找不到同路径行时自动退回目录树（无需显式清理）。
  const directoryPreviewItem = useMemo(
    () =>
      directoryPreviewPath
        ? botResources?.resources.find((r) => r.path === directoryPreviewPath && r.type === 'file') ?? null
        : null,
    [directoryPreviewPath, botResources],
  );
  const directoryPreview = useBotResourceDirectoryPreview(
    directoryPreviewItem?.path ?? null,
    directoryPreviewItem?.name ?? '',
    botResources?.preview ?? null,
  );

  return (
    <aside className="flex h-full flex-col bg-background">
      {/* 标题行（设计稿：48px，标题 14px 左起 20px，16px 关闭 X 右起 20px）。 */}
      <div className="flex h-12 shrink-0 items-center justify-between gap-3 pl-5 pr-5">
        <div className="flex min-w-0 items-center gap-1">
          <h3 className="m-0 text-sm font-normal leading-5 tracking-[-0.15px] text-foreground">资源管理</h3>
          {/* 跳转 Bot 完整资源目录：面板内只看得到当前会话文件，完整目录在 Bot 详情「资源」tab。
              入口紧贴标题、远离关闭按钮——图标与上传同属「方框/箭头」形态，原先靠近关闭易误触。
              置灰原因（无空间归属）由上层 Hook 给出，此处只负责呈现与触发。 */}
          {resourceJump ? (
            <IconButton
              label={resourceJump.available ? '查看该 Bot 全部资源' : resourceJump.disabledReason ?? '查看该 Bot 全部资源'}
              icon={<FolderOpen className="h-4 w-4" aria-hidden />}
              size="sm"
              variant="ghost"
              // 置灰用 aria-disabled 而非原生 disabled：原生 disabled 不派发 pointer 事件，
              // Tooltip 失效会让用户看不到「为什么不能点」（同 GroupSidebar 无权限菜单项约定）。
              aria-disabled={resourceJump.available ? undefined : true}
              onClick={resourceJump.available ? resourceJump.onJump : undefined}
              className={cn(
                'h-6 w-6 text-muted-foreground/80 hover:bg-muted hover:text-foreground',
                !resourceJump.available && 'cursor-not-allowed opacity-40',
              )}
            />
          ) : null}
        </div>
        <IconButton
          label="关闭资源管理面板"
          icon={<X className="h-4 w-4" aria-hidden />}
          size="sm"
          variant="ghost"
          onClick={onClose}
          className="h-6 w-6 text-muted-foreground/80 hover:bg-transparent hover:text-foreground"
        />
      </div>

      {/* 来源 Tab（openspec add-chat-drawer-bot-resource-tab）：非好友 Bot 露出，形态在 ResourceSourceTabs。
          下钻预览视图（selectedFile 非空，或目录 Tab 的 directoryPreviewItem 非空）不渲染——预览头部已有
          「返回文件列表」导航，Tab 留在列表层露出即可（2026-12-04 验收拍板）。 */}
      {showResourceTabs && !selectedFile && !directoryPreviewItem ? (
        <ResourceSourceTabs value={activeResourceTab} onChange={setResourceTab} />
      ) : null}

      {activeResourceTab === 'directory' && botResources ? (
        directoryPreviewItem ? (
          /* 目录文件下钻预览（2026-12-04 验收）：与「会话资源」预览统一为同款 PreviewPane——
             头部 返回目录树 + 引用 + 下载，正文富渲染（md 渲染/json 美化）由共享 PreviewBody
             承担；数据源 useBotResourceDirectoryPreview（门禁：目录 API 仅图片/文本内容链路）。 */
          <div data-testid="directory-files-preview" className="flex min-h-0 flex-1 flex-col">
            <PreviewPane
              file={{ name: directoryPreviewItem.name, size: directoryPreviewItem.size ?? 0 }}
              filesStateEmpty={false}
              preview={directoryPreview}
              onBack={() => setDirectoryPreviewPath(null)}
              onDownload={() => void botResources.download(directoryPreviewItem.path, 'file')}
              onReference={onReferenceResource ? () => onReferenceResource(directoryPreviewItem.path) : undefined}
            />
          </div>
        ) : (
          <BotResourceDirectoryPane
            source={botResources}
            onReferenceFile={onReferenceResource}
            onOpenPreview={setDirectoryPreviewPath}
          />
        )
      ) : selectedFile ? (
        /* 预览视图（下钻）：返回导航合并进 PreviewPane 头部，预览独享全部可用高度（无独立导航层）。 */
        <div data-testid="session-files-preview" className="flex min-h-0 flex-1 flex-col">
          <PreviewPane
            file={previewFile}
            filesStateEmpty={false}
            preview={preview}
            onBack={() => setSelectedId(null)}
            onDownload={() => {
              if (selectedFile) onDownload(selectedFile);
            }}
            onReference={() => {
              if (selectedFile) onReference(selectedFile);
            }}
          />
        </div>
      ) : (
        <>
          {/* 筛选条（右端 24px 边框上传钮）。类型筛选改用 Segmented 分段控件
              （2026-12-04 验收）：与来源 Tab 同为下划线形态时双层层级混淆，下层换分段控件
              （bg-muted 容器 + 选中白底）与上层视觉区分；分段控件自带容器边界，原发丝线下边
              同日验收去除——分割线职责留给上方来源 Tab 一条即可。
              条高 40px（同日验收二轮）：28px 控件上下各留 6px 对称呼吸空间，
              文件列表顶距由本条下缘 6px 统一承担（原 33px 条 + 列表 8px 顶距上下失衡）。 */}
          <div className="flex h-10 shrink-0 items-center justify-between pl-5 pr-5">
            {readyFiles.length > 0 ? (
              <Segmented
                aria-label="资源类型筛选"
                value={effectiveCategory}
                options={categoryOptions.map((option) => ({ value: option.value, label: option.label }))}
                onChange={setCategory}
                /* 尺寸收敛（2026-12-04 验收修复）：Segmented 默认按钮 h-8 + 容器内边距整体 36px，
                   塞进 33px 筛选条垂直溢出、贴边错位；经组件扩展点压到 h-6（整体 28px）居中收进。 */
                activeOptionClassName="h-6 px-2.5"
                inactiveOptionClassName="h-6 px-2.5"
              />
            ) : (
              <span />
            )}
            <IconButton
              label="上传文件"
              icon={<Upload className="h-3.5 w-3.5" aria-hidden />}
              variant="outline"
              onClick={onUploadClick}
              className="h-6 w-6 shrink-0 rounded-lg border-border bg-background p-0 text-muted-foreground hover:bg-background hover:text-foreground"
            />
          </div>

          <div className="app-scrollbar flex min-h-0 flex-1 flex-col overflow-y-auto">
            {/* 文件列表（设计稿：61px 紧排行，图标 20px + 文件名 13px + 元数据 11px）。
                首行顶距不再单设（原 pt-2 8px）：上下留白对称由筛选条 40px 高的 6px 统一承担
                （2026-12-04 验收二轮，原 2.5px/10.5px 上下失衡）。 */}
            <div className="min-h-0 flex-1">
              {isLoadingList && readyFiles.length === 0 ? (
                /* 加载骨架与真实文件行同构：61px 行高 + 20px 图标位 + 文件名/元数据
                    双条描线，宽度按行错落模拟不同文件名；避免整版灰色实心块，
                    且加载完成瞬间行位零跳动。 */
                <ul className="m-0 list-none p-0">
                  {['w-2/5', 'w-3/5', 'w-1/2', 'w-2/3', 'w-3/5'].map((nameWidth, index) => (
                    <li key={index} aria-hidden className="flex h-[61px] items-center px-5">
                      <Skeleton.Block className="h-5 w-5 shrink-0 rounded-md" />
                      <div className="ml-1 flex min-w-0 flex-1 flex-col">
                        <Skeleton.Block className={cn('h-[13px] rounded-full', nameWidth)} />
                        <Skeleton.Block className="mt-1 h-[9px] w-10 rounded-full" />
                      </div>
                    </li>
                  ))}
                </ul>
              ) : readyFiles.length === 0 ? (
                <Empty
                  compact
                  icon={<FileText className="h-5 w-5" aria-hidden />}
                  title="暂无资源"
                  description="点击右上「上传文件」，或引用本会话已有文件。"
                />
              ) : (
                <TooltipProvider>
                  <ul className="m-0 list-none p-0">
                    {visibleFiles.map((file) => (
                      <BotSessionFilesRow
                        key={file.resourceId}
                        file={file}
                        onOpenPreview={() => setSelectedId(file.resourceId)}
                        onReference={onReference}
                        onDownload={onDownload}
                        onDelete={onDelete}
                      />
                    ))}
                  </ul>
                </TooltipProvider>
              )}
            </div>
          </div>
        </>
      )}
    </aside>
  );
}

export default BotSessionFilesPanel;