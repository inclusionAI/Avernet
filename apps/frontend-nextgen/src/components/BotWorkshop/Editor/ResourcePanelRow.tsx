import { Button } from '@/components/ui/Button';
import { IconButton } from '@/components/ui/IconButton';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotEditorResource } from '@/domain/botEditor';
import { ChevronRight, Copy, Download, Eye, File, FilePlus, Folder, FolderOpen, FolderPlus, Loader2, Reply, Trash2 } from 'lucide-react';

/** 行首留白（px），dmore 052：chevron 距行左缘 8px */
const ROW_BASE_PADDING = 8;
/** 每层目录缩进步距（px） */
const INDENT_STEP = 20;
/** 文件行补的箭头槽：12px chevron + 8px 间距，使文件 icon 与同级目录 icon 对齐 */
const FILE_ICON_SLOT = 20;

/** 文件类型图标配色：目录 warning、json 紫、markdown 绿、其余中性灰。 */
const resourceIconClassName = (item: BotEditorResource) => {
  if (item.type === 'folder') return 'text-warning';
  if (/\.json$/i.test(item.name)) return 'text-violet-500';
  if (/\.(md|mdx)$/i.test(item.name)) return 'text-emerald-500';
  return 'text-muted-foreground/80';
};

interface ResourcePanelRowProps {
  item: BotEditorResource;
  depth: number;
  /** 目录是否处于展开态（决定旋转箭头与展开图标）。 */
  isOpen: boolean;
  /** 该目录是否正在懒加载（决定箭头位是否转圈）。 */
  dirLoading: boolean;
  /** 行选中态：当前目录或当前预览命中该行。 */
  selected: boolean;
  editable: boolean;
  desktop: boolean;
  /** 只读态（会话资源目录 Tab，openspec add-chat-drawer-bot-resource-tab）：
   *  加文件/新建子目录/删除入口不渲染（editable=false 仍渲染禁用态，留给 workshop 查看模式）。 */
  readOnly?: boolean;
  onToggleDirectory: (path: string) => void;
  /** 上传目标目录（复用面板隐藏 file input）；readOnly 态缺省。 */
  onAddFileTo?: (path: string) => void;
  /** 打开「新建子目录」弹窗并预填父路径；readOnly 态缺省。 */
  onCreateSubdirectory?: (path: string) => void;
  /** 打开预览抽屉（结果回写由面板持有）。 */
  onPreviewFile: (path: string) => void;
  /** 文件行「引用到输入框」：路径文本直插输入框（聊天资源抽屉只读 Tab 注入；缺省不渲染）。
   *  引用形态与「复制路径即引用」同口径——资源目录文件无会话 resource_id，Bot 按相对路径自读。 */
  onReferenceFile?: (path: string) => void;
  /** 只读态文件行预览门禁（会话抽屉「Bot 资源目录」Tab）：返回禁用原因或 undefined；
   *  命中时行本体与预览钮一并禁用并提示原因；workshop 缺省不门禁（维持行本体点击）。 */
  getFilePreviewDisabledReason?: (item: BotEditorResource) => string | undefined;
  onCopyPath: (path: string) => Promise<void>;
  onDownload: (path: string, type: BotEditorResource['type']) => Promise<void>;
  /** 递归删除入口；readOnly 态缺省。 */
  onDelete?: (path: string) => Promise<void>;
}

/** 资源目录单行：祖先导轨 + 行主体（悬停 Tooltip 补全路径）+ 悬停操作簇。 */
export function ResourcePanelRow({
  item,
  depth,
  isOpen,
  dirLoading,
  selected,
  editable,
  desktop,
  readOnly = false,
  onToggleDirectory,
  onAddFileTo,
  onCreateSubdirectory,
  onPreviewFile,
  onReferenceFile,
  getFilePreviewDisabledReason,
  onCopyPath,
  onDownload,
  onDelete,
}: ResourcePanelRowProps) {
  const isFolder = item.type === 'folder';
  // 只读态预览门禁：行本体与预览钮共用同一原因（禁用钮挂 Tooltip 说明，IconButton disabledReason 承担）。
  const previewDisabledReason = isFolder ? undefined : getFilePreviewDisabledReason?.(item);
  const previewDisabled = Boolean(previewDisabledReason);
  return (
    <div
      data-depth={depth}
      className={`group relative flex h-8 items-center rounded-md pr-1.5 transition-colors ${
        selected ? 'bg-border dark:bg-zinc-800' : 'hover:bg-border/80 dark:hover:bg-zinc-800/70'
      }`}
      style={{
        // 文件行补一个箭头槽，使文件 icon 与同级目录 icon 纵向对齐
        paddingLeft: `${ROW_BASE_PADDING + depth * INDENT_STEP + (isFolder ? 0 : FILE_ICON_SLOT)}px`,
      }}
    >
      {/* 祖先层级导轨：行行相接拼成连续竖线，压在该级 chevron 下方（dmore 052） */}
      {Array.from({ length: depth }, (_, index) => (
        <span
          key={index}
          aria-hidden
          data-rail
          className="absolute inset-y-0 w-px bg-border dark:bg-zinc-700"
          style={{ left: `${ROW_BASE_PADDING + index * INDENT_STEP + 4}px` }}
        />
      ))}
      {isFolder ? (
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                className="h-auto min-w-0 flex-1 justify-start rounded-md px-0 py-1 text-left font-normal hover:bg-transparent"
                aria-label={`${isOpen ? '收起' : '展开'}${item.name}`}
                aria-expanded={isOpen}
                onClick={() => onToggleDirectory(item.path)}
                leftIcon={
                  dirLoading ? (
                    <Loader2 className="size-3 shrink-0 animate-spin text-muted-foreground/80" />
                  ) : (
                    <ChevronRight
                      aria-hidden
                      className={`size-3 shrink-0 text-muted-foreground/80 transition-transform duration-150 ${
                        isOpen ? 'rotate-90' : ''
                      }`}
                    />
                  )
                }
              >
                {isOpen ? (
                  <FolderOpen aria-hidden className="size-4 shrink-0 text-warning" />
                ) : (
                  <Folder aria-hidden className="size-4 shrink-0 text-warning" />
                )}
                <span className="min-w-0 flex-1 truncate text-[13px] font-normal text-muted-foreground dark:text-muted-foreground/80">
                  {item.name}
                </span>
                <span className="sr-only">{item.path}</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent className="max-w-80 break-all">{item.path}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      ) : (
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                className={`h-auto min-w-0 flex-1 justify-start rounded-md px-0 py-1 text-left font-normal hover:bg-transparent${previewDisabled ? ' cursor-default' : ''}`}
                aria-label={`预览${item.name}`}
                aria-disabled={previewDisabled ? true : undefined}
                disabled={desktop && (item.size ?? 0) > 1048576}
                /* 预览门禁用 aria-disabled 而非原生 disabled（2026-12-04 验收）：原生禁用会把整行
                   文件名灰掉、且不派发 pointer 事件让路径 Tooltip 失效，用户易误解为整行不可用；
                   拦截点击即可，禁用语义与原因提示由操作簇预览钮承担。 */
                onClick={previewDisabled ? undefined : () => onPreviewFile(item.path)}
              >
                <File aria-hidden className={`size-4 shrink-0 ${resourceIconClassName(item)}`} />
                <span className="min-w-0 flex-1 truncate text-[13px] font-normal text-muted-foreground dark:text-muted-foreground/80">
                  {item.name}
                </span>
                <span className="sr-only">{item.path}</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent className="max-w-80 break-all">{item.path}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      )}
      <div
        className={`relative z-10 flex shrink-0 items-center gap-0.5 transition-opacity ${
          selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100'
        }`}
      >
        {/* 悬停操作簇（2026-12-04 验收统一）：IconButton 与「会话资源」行操作同组件——Tooltip 内建、
            ghost 纯底色悬停反馈（此前裸 Button 无任何悬停提示）；图标色统一 text-muted-foreground，
            删除按钮原有 hover:text-destructive 图标变色一并收敛为纯底色口径。
            Tooltip/读屏分工（同日验收三轮）：视觉 Tooltip 不带文件名（简洁），读屏 aria-label
            保留文件名以区分行（同「会话资源」行 PR#413 口径）。 */}
        {readOnly ? null : item.type === 'folder' ? (
          <>
            <IconButton
              label="添加文件"
              ariaLabel={`向${item.name}添加文件`}
              icon={<FilePlus className="size-4" />}
              size="sm"
              disabled={!editable}
              onClick={() => onAddFileTo?.(item.path)}
              className="text-muted-foreground"
            />
            <IconButton
              label="新建子目录"
              ariaLabel={`在${item.name}中新建子目录`}
              icon={<FolderPlus className="size-4" />}
              size="sm"
              disabled={!editable}
              onClick={() => onCreateSubdirectory?.(item.path)}
              className="text-muted-foreground"
            />
          </>
        ) : null}
        {/* 只读态（聊天抽屉「Bot 资源目录」Tab）显式预览入口（2026-12-04 验收）：与「会话资源」
            行操作对齐——此前仅行本体点击可预览、可发现性差；workshop 编辑态维持行本体点击不变。
            命名与行本体「预览X」区分（预览文件X），与「下载文件X」命名模式一致。 */}
        {readOnly && !isFolder ? (
          <IconButton
            label="预览文件"
            ariaLabel={`预览文件${item.name}`}
            icon={<Eye className="size-4" />}
            size="sm"
            disabled={previewDisabled}
            disabledReason={previewDisabledReason}
            onClick={previewDisabled ? undefined : () => onPreviewFile(item.path)}
            className="text-muted-foreground"
          />
        ) : null}
        {onReferenceFile && !isFolder ? (
          <IconButton
            label="引用到输入框"
            ariaLabel={`引用${item.name}`}
            icon={<Reply className="size-4" />}
            size="sm"
            onClick={() => onReferenceFile(item.path)}
            className="text-muted-foreground"
          />
        ) : null}
        <IconButton
          label="复制路径"
          ariaLabel={`复制路径${item.name}`}
          icon={<Copy className="size-4" />}
          size="sm"
          onClick={() => void onCopyPath(item.path)}
          className="text-muted-foreground"
        />
        <IconButton
          label={item.type === 'folder' ? '下载文件夹' : '下载文件'}
          ariaLabel={`下载${item.type === 'folder' ? '文件夹' : '文件'}${item.name}`}
          icon={<Download className="size-4" />}
          size="sm"
          disabled={desktop && item.type === 'folder'}
          onClick={() => void onDownload(item.path, item.type)}
          className="text-muted-foreground"
        />
        {readOnly ? null : (
        <ConfirmDialog
          title="删除资源"
          description={`确认递归删除「${item.path}」？`}
          confirmVariant="destructive"
          onConfirm={() => onDelete?.(item.path)}
          disabled={!editable}
        >
          <IconButton
            label="删除"
            ariaLabel={`删除${item.name}`}
            icon={<Trash2 className="size-4" />}
            size="sm"
            className="text-muted-foreground"
          />
        </ConfirmDialog>
        )}
      </div>
    </div>
  );
}