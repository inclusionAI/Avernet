/**
 * useResourceLazyTree — Bot 资源懒加载文件树核心（无勾选语义）
 *
 * 从 useExcludeFileTree 抽出的通用核心：root 拉取 + 子目录按需懒加载 + 合并去重 +
 * pendingDirs spin 集合，off-canvas 复用 botEditorService.listResources（detail 页
 * 同一 GET /openapi/v1/bots/{id}/resources 通道）。勾选/排除草稿语义由消费方叠加
 * （复制排除 useExcludeFileTree / 发布排除 usePublishExcludeTree），核心只管树。
 *
 * 竞态防护：active 卸载判废（不 abort —— 子目录请求小而轻）。
 */
import type { BotEditorResource } from '@/domain/botEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { buildVisibleResourceTree } from '@/services/botWorkshop/resourceTree';
import { useCallback, useEffect, useMemo, useState } from 'react';

export interface UseResourceLazyTreeResult {
  resources: BotEditorResource[];
  /** 展示树（目录优先 + 懒展开），depth 从根起算 */
  visibleTree: Array<{ item: BotEditorResource; depth: number }>;
  /** 已展开目录集合 */
  expanded: string[];
  /** 正在拉取子目录的目录 path 集合；UI 用来给 chevron 显示 spin */
  pendingDirs: Set<string>;
  loading: boolean;
  error?: string;
  /** 展开目录；若子目录尚未拉取，先 listResources 该目录再合并（去重） */
  expand: (path: string) => Promise<void>;
  /** 折叠目录（不卸载已加载条目，仅收起展示） */
  collapse: (path: string) => void;
}

export function useResourceLazyTree(
  sourceBotId: string | undefined,
  sourceOwnerId?: string,
): UseResourceLazyTreeResult {
  const [resources, setResources] = useState<BotEditorResource[]>([]);
  const [expanded, setExpanded] = useState<string[]>([]);
  const [pendingDirs, setPendingDirs] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    let active = true;
    setResources([]);
    setExpanded([]);
    setError(undefined);
    if (!sourceBotId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    void (async () => {
      try {
        const items = await botEditorService.listResources(sourceBotId, '', sourceOwnerId);
        if (!active) return;
        setResources(items);
      } catch (loadError) {
        if (!active) return;
        setError(loadError instanceof Error ? loadError.message : 'Bot 资源加载失败');
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [sourceBotId, sourceOwnerId]);

  const expand = useCallback(
    async (path: string) => {
      if (!sourceBotId) return;
      setExpanded((current) => (current.includes(path) ? current : [...current, path]));
      // 判断该目录是否已加载：存在任意以该 path 为 parentPath 的条目。root 用 '' 标识。
      const loaded = resources.some((item) => item.parentPath === path);
      if (loaded) return;
      setPendingDirs((current) => {
        const next = new Set(current);
        next.add(path);
        return next;
      });
      try {
        const children = await botEditorService.listResources(sourceBotId, path, sourceOwnerId);
        setResources((current) => {
          const seen = new Set(current.map((item) => item.path));
          const merged = [...current];
          children.forEach((child) => {
            if (!seen.has(child.path)) merged.push(child);
          });
          return merged;
        });
      } catch (loadError) {
        setError(loadError instanceof Error ? loadError.message : '子目录加载失败');
      } finally {
        setPendingDirs((current) => {
          const next = new Set(current);
          next.delete(path);
          return next;
        });
      }
    },
    [sourceBotId, sourceOwnerId, resources],
  );

  const collapse = useCallback((path: string) => {
    setExpanded((current) => current.filter((item) => item !== path));
  }, []);

  const visibleTree = useMemo(
    () => buildVisibleResourceTree(resources, expanded),
    [resources, expanded],
  );

  return {
    resources,
    visibleTree,
    expanded,
    pendingDirs,
    loading,
    error,
    expand,
    collapse,
  };
}
