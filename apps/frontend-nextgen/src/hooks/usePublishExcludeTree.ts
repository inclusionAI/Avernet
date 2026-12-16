/**
 * usePublishExcludeTree — 发布排除（build-ignore）草稿树 Hook
 *
 * 在 useResourceLazyTree 懒加载核心之上叠加 build-ignore 草稿语义（与复制排除
 * useExcludeFileTree 的关键差异）：
 *  - 键空间统一到规则形态：资源树返回裸路径（`config/x`），build-ignore 规则为发布根
 *    相对（`workspace/config/x`）——本 Hook 把树路径、展开集合、勾选/复选状态全部
 *    经 toRuleKey 折到规则键空间，服务端 GET/POST 也用同一空间，无双向换算损耗;
 *  - 草稿种子 = 服务端已落库规则（GET 首包 paths），不是空集；
 *  - draft / saved 双集合分别维护：勾选只动草稿，保存前不发请求；
 *    「已排除」pill 以 saved 为准（含祖先继承），草稿高亮以 draft 为准;
 *  - 受保护路径（引擎必需目录 / 系统 md）命中即禁止勾选，判定口径与
 *    protectedPaths（老版 PublishExcludeModal 名单）一致。
 */
import { isDefaultBuildExcluded } from '@/services/botWorkshop/defaultBuildExcludes';
import type { BotEditorResource } from '@/domain/botEditor';
import { useResourceLazyTree } from '@/hooks/useResourceLazyTree';
import {
  normalizeServerIgnorePath,
  toRuleKey,
} from '@/services/botWorkshop/buildIgnorePaths';
import {
  excludeCheckState,
  toggleExclude,
  type ExcludeCheckState,
} from '@/services/botWorkshop/excludeTree';
import { buildProtectedNames, isProtectedPath } from '@/services/botWorkshop/protectedPaths';
import { buildVisibleResourceTree } from '@/services/botWorkshop/resourceTree';
import { useCallback, useMemo, useState } from 'react';

export interface UsePublishExcludeTreeResult {
  /** 展示树（规则键空间；item.path 已归一为 workspace/ 前缀形态） */
  visibleTree: Array<{ item: BotEditorResource; depth: number }>;
  loading: boolean;
  error?: string;
  /** 已展开目录（规则键空间） */
  expandedRuleKeys: string[];
  /** 正在拉取子目录的目录集合（规则键空间） */
  pendingRuleDirs: Set<string>;
  /** 本地草稿：目标排除集合（规则键空间；保存前不发请求） */
  draftPaths: ReadonlySet<string>;
  /** 服务端已落库规则（规则键空间；「已排除」pill 判定源） */
  savedPaths: ReadonlySet<string>;
  /** 服务端快照同步（GET 首包 / 保存成功后调用）：saved ← paths，draft 同步为最新快照（老版同语义） */
  applySnapshot: (paths: string[]) => void;
  /** 仅从草稿移除（extra 区 X；saved 项草稿移除 → 「将取消排除」） */
  removeFromDraft: (ruleKey: string) => void;
  /** 撤销草稿移除，把路径放回草稿（extra 区 Undo） */
  restoreToDraft: (ruleKey: string) => void;
  /** 展开目录（规则键）；懒加载子目录经 rawPathMap 反查 */
  expand: (ruleKey: string) => Promise<void>;
  collapse: (ruleKey: string) => void;
  /** 勾选切换（仅动草稿；受保护路径忽略） */
  toggle: (ruleKey: string, type: 'file' | 'folder') => void;
  checkState: (ruleKey: string, type: 'file' | 'folder') => ExcludeCheckState;
  /** 受保护（系统必需）路径判定；命中祖先目录同样视为受保护 */
  isProtected: (ruleKey: string) => boolean;
  isDefaultExcluded: (ruleKey: string, type: 'file' | 'folder') => boolean;
}

/** 服务端 paths → 规则键集合（归一 + toRuleKey 双向收敛，兜平无前缀形态）。 */
function toRuleKeySet(paths: readonly string[]): Set<string> {
  const next = new Set<string>();
  paths.forEach((path) => {
    const ruleKey = toRuleKey(normalizeServerIgnorePath(path));
    if (ruleKey !== '') next.add(ruleKey);
  });
  return next;
}

const NO_DEFAULT_EXCLUDES: readonly string[] = [];

export function usePublishExcludeTree(
  sourceBotId: string | undefined,
  sourceOwnerId?: string,
  engineType?: string,
  defaultExcludes: readonly string[] = NO_DEFAULT_EXCLUDES,
): UsePublishExcludeTreeResult {
  const {
    resources,
    expanded,
    pendingDirs,
    loading,
    error,
    expand: expandRaw,
    collapse: collapseRaw,
  } = useResourceLazyTree(sourceBotId, sourceOwnerId);

  // 资源裸路径 → 规则键空间（path/parentPath 双折；parentPath '' 保留为根标记）
  const ruleResources = useMemo(
    () =>
      resources.map((item) => ({
        ...item,
        path: toRuleKey(item.path),
        parentPath: toRuleKey(item.parentPath),
      })),
    [resources],
  );
  /** 规则键 → 资源裸路径（展开子目录时反查 core 的 directory 入参） */
  const rawPathMap = useMemo(() => {
    const map = new Map<string, string>();
    resources.forEach((item) => map.set(toRuleKey(item.path), item.path));
    return map;
  }, [resources]);

  const expandedRuleKeys = useMemo(() => expanded.map((raw) => toRuleKey(raw)), [expanded]);
  const pendingRuleDirs = useMemo(
    () => new Set([...pendingDirs].map((raw) => toRuleKey(raw))),
    [pendingDirs],
  );

  const visibleTree = useMemo(
    () => buildVisibleResourceTree(ruleResources, expandedRuleKeys),
    [ruleResources, expandedRuleKeys],
  );

  const [draftPaths, setDraftPaths] = useState<Set<string>>(() => new Set());
  const [savedPaths, setSavedPaths] = useState<Set<string>>(() => new Set());

  // 服务端快照 → saved/draft 双同步（老版语义：ignorePaths 一变草稿即跟随）
  const applySnapshot = useCallback((paths: string[]) => {
    const ruleKeys = toRuleKeySet(paths);
    setSavedPaths(ruleKeys);
    setDraftPaths(new Set(ruleKeys));
  }, []);

  const removeFromDraft = useCallback((ruleKey: string) => {
    setDraftPaths((current) => {
      if (!current.has(ruleKey)) return current;
      const next = new Set(current);
      next.delete(ruleKey);
      return next;
    });
  }, []);

  const restoreToDraft = useCallback((ruleKey: string) => {
    setDraftPaths((current) => {
      if (current.has(ruleKey)) return current;
      const next = new Set(current);
      next.add(ruleKey);
      return next;
    });
  }, []);

  /** 受保护名集合：共享系统目录 + 当前引擎系统 md（build-ignore 响应引擎优先，调用方传入） */
  const protectedNames = useMemo(() => buildProtectedNames(engineType), [engineType]);

  const isProtected = useCallback(
    (ruleKey: string) => isProtectedPath(ruleKey, protectedNames),
    [protectedNames],
  );

  const isDefaultExcluded = useCallback(
    (ruleKey: string, type: 'file' | 'folder') =>
      isDefaultBuildExcluded(ruleKey, type === 'folder', defaultExcludes),
    [defaultExcludes],
  );

  const toggle = useCallback(
    (ruleKey: string, type: 'file' | 'folder') => {
      // 受保护路径（系统必需目录 / 引擎系统 md）禁止勾选为排除
      if (isProtectedPath(ruleKey, protectedNames) || isDefaultExcluded(ruleKey, type)) return;
      setDraftPaths((current) => toggleExclude(ruleResources, current, ruleKey, type));
    },
    [ruleResources, protectedNames, isDefaultExcluded],
  );

  const checkState = useCallback(
    (ruleKey: string, type: 'file' | 'folder') =>
      isDefaultExcluded(ruleKey, type) ? 'checked' : excludeCheckState(ruleResources, draftPaths, ruleKey, type),
    [ruleResources, draftPaths, isDefaultExcluded],
  );

  const expand = useCallback(
    (ruleKey: string) => {
      const raw = rawPathMap.get(ruleKey) ?? ruleKey;
      return expandRaw(raw);
    },
    [rawPathMap, expandRaw],
  );

  const collapse = useCallback(
    (ruleKey: string) => {
      const raw = rawPathMap.get(ruleKey) ?? ruleKey;
      collapseRaw(raw);
    },
    [rawPathMap, collapseRaw],
  );

  return {
    visibleTree,
    loading,
    error,
    expandedRuleKeys,
    pendingRuleDirs,
    draftPaths,
    savedPaths,
    applySnapshot,
    removeFromDraft,
    restoreToDraft,
    expand,
    collapse,
    toggle,
    checkState,
    isProtected,
    isDefaultExcluded,
  };
}
