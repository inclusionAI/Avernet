import { Button, Empty } from '@/components/ui';
import { ResourcePanelRow } from '@/components/BotWorkshop/Editor/ResourcePanelRow';
import type { UseBotSessionBotResourcesResult } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { getResourceDirectoryPreviewDisabledReason } from '@/pages/Workspace/hooks/useBotResourceDirectoryPreview';
import { buildVisibleResourceTree } from '@/services/botWorkshop/resourceTree';
import { useMemo, useState } from 'react';

/**
 * 「Bot 资源目录」只读树（资源抽屉第二 Tab，openspec add-chat-drawer-bot-resource-tab）。
 * 展开逻辑与 Bot 详情资源面板同构（已加载目录跳过重复懒加载、失败可重试），差异在三处：
 *   - 行为只读载体（readOnly 行不渲染 加文件/新建/删除 入口，editable 恒 false）；
 *   - 操作集锁定 预览/引用/下载/复制资源路径（引用=路径文本直插输入框，与「复制路径即引用」
 *     同口径——Bot 按相对路径自读；注入 onReferenceFile 才渲染引用按钮，复制路径保留为兜底）；
 *   - 数据/寻址整包来自 useBotSessionBotResources（stage/device_uuid 对齐当前会话），本面板不感知。
 * 预览走下钻（2026-12-04 验收）：点击可预览文件回调 onOpenPreview，由上层切到与「会话资源」
 * 同款 PreviewPane（数据源 useBotResourceDirectoryPreview）；不可预览类型（目录 API 只有
 * 图片/文本内容链路）行本体与预览钮禁用并提示原因——此前无门禁，二进制文件也会误发预览请求。
 * 首拉 404（masked）的 Tab 收起由数据源与上层壳裁决，本面板只呈现可达数据与重试态。
 */
export function BotResourceDirectoryPane({
  source,
  onReferenceFile,
  onOpenPreview,
}: {
  source: UseBotSessionBotResourcesResult;
  /** 文件行「引用到输入框」：路径文本直插输入框（无会话 resource_id，不转 chip）；缺省不渲染该按钮。 */
  onReferenceFile?: (path: string) => void;
  /** 文件预览下钻：点击可预览文件（行本体/预览钮）回调工作区相对路径，由上层切预览视图。 */
  onOpenPreview?: (path: string) => void;
}) {
  const { resources, loadingPaths, loadedPaths, errors, rootReady, retry, loadDirectory, download, copyPath } =
    source;
  const [expanded, setExpanded] = useState<string[]>([]);
  const visibleResources = useMemo(() => buildVisibleResourceTree(resources, expanded), [expanded, resources]);

  const toggleDirectory = (target: string) => {
    const open = expanded.includes(target);
    setExpanded((current) =>
      open ? current.filter((path) => path !== target) : [...current, target],
    );
    if (!open && !loadedPaths.includes(target)) {
      void loadDirectory(target).catch(() => undefined);
    }
  };

  return (
    <div className="app-scrollbar flex min-h-0 flex-1 flex-col overflow-y-auto px-2 pb-4 pt-2">
      {(loadingPaths.includes('') || (!rootReady && !errors[''])) && (
        <div role="status" className="mb-2 pl-3 text-xs text-muted-foreground">正在加载资源目录…</div>
      )}
      {Object.entries(errors).map(([failedPath, message]) => (
        <div
          key={failedPath}
          role="alert"
          className="mb-2 flex items-center justify-between gap-2 rounded-md border border-border p-2 pl-3 text-xs"
        >
          <span>{failedPath ? `${failedPath}：` : ''}{message}</span>
          <Button
            variant="outline"
            size="sm"
            disabled={loadingPaths.includes(failedPath)}
            onClick={() => void retry(failedPath).catch(() => undefined)}
          >
            重试
          </Button>
        </div>
      ))}
      {visibleResources.length ? (
        <div>
          {visibleResources.map(({ item, depth }) => (
            <ResourcePanelRow
              key={item.path}
              item={item}
              depth={depth}
              isOpen={expanded.includes(item.path)}
              dirLoading={loadingPaths.includes(item.path)}
              selected={false}
              editable={false}
              readOnly
              desktop={false}
              onToggleDirectory={toggleDirectory}
              onPreviewFile={(target) => onOpenPreview?.(target)}
              getFilePreviewDisabledReason={(row) => getResourceDirectoryPreviewDisabledReason(row.name, row.path)}
              onReferenceFile={onReferenceFile}
              onCopyPath={copyPath}
              onDownload={download}
            />
          ))}
        </div>
      ) : rootReady && !errors[''] && !loadingPaths.includes('') ? (
        <Empty compact title="工作区为空" description="该 Bot 的工作区没有文件或文件夹。" />
      ) : null}
    </div>
  );
}

export default BotResourceDirectoryPane;
