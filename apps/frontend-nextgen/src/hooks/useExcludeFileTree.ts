import type { BotEditorResource } from '@/domain/botEditor';
import { useResourceLazyTree } from '@/hooks/useResourceLazyTree';
import {
  excludeCheckState,
  toggleExclude,
  type ExcludeCheckState,
} from '@/services/botWorkshop/excludeTree';
import { buildProtectedNames, isProtectedPath } from '@/services/botWorkshop/protectedPaths';
import { useCallback, useMemo, useState } from 'react';

export interface UseExcludeFileTreeResult {
  resources: BotEditorResource[];
  visibleTree: Array<{ item: BotEditorResource; depth: number }>;
  expanded: string[];
  excluded: Set<string>;
  /** 正在拉取子目录的目录 path 集合;UI 用来给 chevron 显示 spin。 */
  pendingDirs: Set<string>;
  loading: boolean;
  error?: string;
  /** 展开目录;若子目录尚未拉取,先 GET /openapi/v1/bots/{src}/resources?path=<dir> 再合并。 */
  expand: (path: string) => Promise<void>;
  /** 折叠目录(不卸载已加载条目,仅收起展示)。 */
  collapse: (path: string) => void;
  toggle: (path: string, type: 'file' | 'folder') => void;
  checkState: (path: string, type: 'file' | 'folder') => ExcludeCheckState;
  /** 受保护(系统级、不可排除)路径判定;命中祖先目录同样视为受保护。 */
  isProtected: (path: string) => boolean;
}

/**
 * 复制 Bot 第一步「排除文件」的数据层：懒加载树核心抽至 useResourceLazyTree，
 * 本 Hook 只叠加复制排除语义——flat `BotEditorResource[]` + `excluded` Set。
 * excludes 语义与后端契约一致：含目录则整子树排除，空集 = 全量复制。
 *
 * 不复用 `useBotEditor` 是因为它的 fetch 曲线绑定当前 Bot 编辑上下文(ownerId/deployment)；
 * 复制场景下源 Bot 是「我可见但归属他人」的只读视图，身份走 `sourceOwnerId`，
 * 且不应触发 `useBotEditor` 的写入器与协作者策略。
 */
export function useExcludeFileTree(
  sourceBotId: string | undefined,
  sourceOwnerId?: string,
  engineType?: string,
): UseExcludeFileTreeResult {
  // 懒加载树核心（root + 子目录按需 + 合并去重 + pendingDirs spin）
  const { resources, expanded, pendingDirs, loading, error, expand, collapse, visibleTree } =
    useResourceLazyTree(sourceBotId, sourceOwnerId);

  const [excluded, setExcluded] = useState<Set<string>>(() => new Set());

  /** 受保护名集合:共享系统目录 + 当前引擎系统 md(名单对齐老前端「发布文件排除」)。 */
  const protectedNames = useMemo(() => buildProtectedNames(engineType), [engineType]);

  const isProtected = useCallback(
    (path: string) => isProtectedPath(path, protectedNames),
    [protectedNames],
  );

  const toggle = useCallback(
    (path: string, type: 'file' | 'folder') => {
      // 受保护路径(系统必需目录 / 文件)禁止勾选为排除。
      if (isProtectedPath(path, protectedNames)) return;
      setExcluded((current) => toggleExclude(resources, current, path, type));
    },
    [resources, protectedNames],
  );

  const checkState = useCallback(
    (path: string, type: 'file' | 'folder') => excludeCheckState(resources, excluded, path, type),
    [resources, excluded],
  );

  return {
    resources,
    visibleTree,
    expanded,
    excluded,
    pendingDirs,
    loading,
    error,
    expand,
    collapse,
    toggle,
    checkState,
    isProtected,
  };
}
