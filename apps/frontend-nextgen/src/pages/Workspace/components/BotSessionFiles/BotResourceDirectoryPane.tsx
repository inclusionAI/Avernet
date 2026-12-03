import type { BotEditorResourcePreview } from '@/domain/botEditor';
import { Button, Empty } from '@/components/ui';
import { ResourcePanelRow } from '@/components/BotWorkshop/Editor/ResourcePanelRow';
import { ResourcePreviewDrawer } from '@/components/BotWorkshop/Editor/ResourcePreviewDrawer';
import type { UseBotSessionBotResourcesResult } from '@/pages/Workspace/hooks/useBotSessionBotResources';
import { buildVisibleResourceTree } from '@/services/botWorkshop/resourceTree';
import { useMemo, useState } from 'react';

/**
 * 「Bot 资源目录」只读树（资源抽屉第二 Tab，openspec add-chat-drawer-bot-resource-tab）。
 * 展开逻辑与 Bot 详情资源面板同构（已加载目录跳过重复懒加载、失败可重试），差异在三处：
 *   - 行为只读载体（readOnly 行不渲染 加文件/新建/删除 入口，editable 恒 false）；
 *   - 操作集锁定 预览/下载/复制资源路径（复制路径即引用——粘贴进输入框 Bot 按相对路径自读）；
 *   - 数据/寻址整包来自 useBotSessionBotResources（stage/device_uuid 对齐当前会话），本面板不感知。
 * 首拉 404（masked）的 Tab 收起由数据源与上层壳裁决，本面板只呈现可达数据与重试态。
 */
export function BotResourceDirectoryPane({ source }: { source: UseBotSessionBotResourcesResult }) {
  const { resources, loadingPaths, loadedPaths, errors, rootReady, retry, loadDirectory, preview, download, copyPath } =
    source;
  const [expanded, setExpanded] = useState<string[]>([]);
  const [previewState, setPreviewState] = useState<{ path: string; result: BotEditorResourcePreview }>();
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
              selected={previewState?.path === item.path}
              editable={false}
              readOnly
              desktop={false}
              onToggleDirectory={toggleDirectory}
              onPreviewFile={(target) =>
                // 失败提示已由全局错误通道负责，吞掉传播避免 dev 遮罩报 Unhandled Rejection
                void preview(target)
                  .then((result) => setPreviewState({ path: target, result }))
                  .catch(() => undefined)
              }
              onCopyPath={copyPath}
              onDownload={download}
            />
          ))}
        </div>
      ) : rootReady && !errors[''] && !loadingPaths.includes('') ? (
        <Empty compact title="工作区为空" description="该 Bot 的工作区没有文件或文件夹。" />
      ) : null}
      <ResourcePreviewDrawer preview={previewState} onClose={() => setPreviewState(undefined)} />
    </div>
  );
}

export default BotResourceDirectoryPane;
