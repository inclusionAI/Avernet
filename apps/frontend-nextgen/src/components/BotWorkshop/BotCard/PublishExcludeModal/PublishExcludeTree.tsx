/**
 * PublishExcludeTree — 发布排除弹窗的文件树行渲染
 *
 * 与复制排除 ExcludeFileTree 共用纯逻辑（excludeCheckState/protectedPaths/懒加载核心），
 * 本文件只做 build-ignore 语境的行渲染，行为对齐老版 PublishExcludeModal.renderRow：
 *  - chevron 懒展开（pending 时 spin）+ Checkbox（半选=folder 子树部分排除）；
 *  - 行尾 pills 顺序：系统目录/系统文件（禁选 + tooltip）→ 已排除（服务端已落库行）→
 *    size → 目录行「统计文件数」标记（受保护目录不展示）；
 *  - 草稿行 amber 高亮；深缩进 12 + depth*14（与老版一致）。
 * 目录计数 tag 语义见 DirectoryCountTag（行内组件）：raw 口径、主动触发、失败可点重试。
 * TC-G006：交互一律走项目 Button，悬浮提示一律走 Tooltip（title 属性禁用）。
 */
import type { BotEditorResource } from '@/domain/botEditor';
import type { DirectoryCountState } from '@/hooks/useDirectoryFileCounts';
import type { ExcludeCheckState } from '@/services/botWorkshop/excludeTree';
import { cn } from '@/utils/cn';
import { ChevronRight, File, Folder, FolderOpen, Loader2 } from 'lucide-react';
import type React from 'react';
import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/Tooltip';

interface PublishExcludeTreeProps {
  visibleTree: Array<{ item: BotEditorResource; depth: number }>;
  /** 已展开目录（规则键空间） */
  expandedRuleKeys: string[];
  /** 正在拉取子目录的目录集合（规则键空间） */
  pendingRuleDirs: Set<string>;
  error?: string;
  /** 保存链 in-flight 时锁全部树写交互 */
  interactionDisabled: boolean;
  draftPaths: ReadonlySet<string>;
  savedPaths: ReadonlySet<string>;
  checkState: (ruleKey: string, type: 'file' | 'folder') => ExcludeCheckState;
  isProtected: (ruleKey: string) => boolean;
  isDefaultExcluded: (ruleKey: string, type: 'file' | 'folder') => boolean;
  counts: Record<string, DirectoryCountState>;
  onExpand: (ruleKey: string) => void;
  onCollapse: (ruleKey: string) => void;
  onToggle: (ruleKey: string, type: 'file' | 'folder') => void;
  /** 「统计文件数」/「未知」点击（首次统计与失败重试同入口） */
  onCount: (ruleKey: string) => void;
}

/** 受保护（系统必需）路径的 hover 提示文案。 */
const PROTECTED_HINT = '系统必需目录 / 文件，不支持配置为发布排除';

/** 悬浮提示包裹：用 Tooltip 取代 title 属性（TC-G006）。 */
export const HintTooltip: React.FC<{ label: string; children: React.ReactElement }> = ({ label, children }) => (
  <TooltipProvider delayDuration={200}>
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent side="top" className="whitespace-pre-line break-words text-left leading-5">
        {label}
      </TooltipContent>
    </Tooltip>
  </TooltipProvider>
);

/** 字节数 → 简明人类可读（B/KB/MB/GB；老版 size_human 的本地等价实现）。 */
function formatSize(bytes?: number): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unitIndex = -1;
  do {
    value /= 1024;
    unitIndex += 1;
  } while (value >= 1024 && unitIndex < units.length - 1);
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unitIndex]}`;
}

/**
 * DirectoryCountTag — 目录行级文件数标记（raw 口径：含已排除文件，帮用户找大目录）
 *  - 未统计：行内「统计文件数」按钮，点击才发起一次统计（打开弹窗/展开目录零请求）；
 *  - 统计中：小 spinner；
 *  - counts：全部成功实例计数逐个展示（副本不累加；一致显示单值；扫描预算耗尽的
 *    部分结果显示 N+）；存在失败实例时显示「未知」（点击重试，不轮询）；
 *  - failed：前置失败恒显示「未知」/「文件数过多」（仅 HTTP 504，目录过大扫尽时限），
 *    点击重试；禁止 || 0 兜底。
 */
const DirectoryCountTag: React.FC<{
  state: DirectoryCountState | undefined;
  ruleKey: string;
  onCount: (ruleKey: string) => void;
}> = ({ state, ruleKey, onCount }) => {
  if (!state) {
    return (
      <HintTooltip label={`统计该目录（含子目录）的文件数量：${ruleKey}`}>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="h-6 shrink-0 whitespace-nowrap px-1.5 text-xs"
          onClick={() => onCount(ruleKey)}
        >
          统计文件数
        </Button>
      </HintTooltip>
    );
  }
  if (state.status === 'loading') {
    return (
      <Loader2
        className="size-3 shrink-0 animate-spin text-muted-foreground"
        aria-label="正在统计文件数量"
      />
    );
  }
  if (state.status === 'counts') {
    const readable = state.instances.filter((instance) => instance.count !== null);
    // 存在失败实例：行内显示「未知」可重试，成功实例计数保留在 tooltip 明细
    if (readable.length < state.instances.length) {
      const detail = state.instances
        .map((instance) =>
          instance.count !== null
            ? `已统计 ${instance.count} 个${instance.partial ? '（部分结果）' : ''}`
            : `统计失败${instance.errorCode ? `（${instance.errorCode}）` : ''}`,
        )
        .join('\n');
      return (
        <HintTooltip label={`${ruleKey}\n部分实例统计失败，点击重试\n${detail || '无实例返回结果'}`}>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 shrink-0 whitespace-nowrap px-1 text-xs text-amber-600 hover:text-amber-700 dark:text-amber-400"
            onClick={() => onCount(ruleKey)}
          >
            未知
          </Button>
        </HintTooltip>
      );
    }
    const counts = readable.map((instance) => instance.count!);
    const anyPartial = readable.some((instance) => instance.partial);
    const uniform = counts.every((count) => count === counts[0]);
    const summary = uniform
      ? anyPartial
        ? `${ruleKey}\n扫描超时，为部分结果，实际数量可能更多`
        : ruleKey
      : `${ruleKey}\n各实例数量：${counts.join(' / ')} 个文件（副本不累加）`;
    return (
      <HintTooltip label={summary}>
        <span className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">
          {anyPartial ? `已统计 ${counts[0]}+ 个文件` : uniform ? `${counts[0]} 个文件` : `${counts.join(' / ')} 个文件`}
        </span>
      </HintTooltip>
    );
  }
  // failed：仅 HTTP 504（网关超时，通常为目录过大扫描耗尽时限）显示「文件数过多」
  const oversized = state.httpStatus === 504;
  return (
    <HintTooltip label={`${ruleKey}\n${oversized ? '文件数过多或统计超时（HTTP 504）' : state.errorText}，点击可重试`}>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="h-6 shrink-0 whitespace-nowrap px-1 text-xs text-amber-600 hover:text-amber-700 dark:text-amber-400"
        onClick={() => onCount(ruleKey)}
      >
        {oversized ? '文件数过多' : '未知'}
      </Button>
    </HintTooltip>
  );
};

export const PublishExcludeTree: React.FC<PublishExcludeTreeProps> = ({
  visibleTree,
  expandedRuleKeys,
  pendingRuleDirs,
  error,
  interactionDisabled,
  draftPaths,
  savedPaths,
  checkState,
  isProtected,
  isDefaultExcluded,
  counts,
  onExpand,
  onCollapse,
  onToggle,
  onCount,
}) => {
  if (error) {
    return (
      <p role="alert" className="px-3 py-3 text-xs text-destructive">
        {error}
      </p>
    );
  }
  if (visibleTree.length === 0) {
    return (
      <p className="px-4 py-6 text-center text-sm text-muted-foreground">资源目录为空</p>
    );
  }
  return (
    <ul role="tree" aria-label="发布文件排除树" className="divide-y divide-border/60">
      {visibleTree.map(({ item, depth }) => {
        const isFolder = item.type === 'folder';
        const isOpen = expandedRuleKeys.includes(item.path);
        const pending = pendingRuleDirs.has(item.path);
        const state = checkState(item.path, item.type);
        const defaultExcluded = isDefaultExcluded(item.path, item.type);
        const checked = defaultExcluded || state === 'checked';
        const indeterminate = !defaultExcluded && state === 'indeterminate';
        const protectedPath = isProtected(item.path);
        const locked = protectedPath || defaultExcluded;
        const drafted = draftPaths.has(item.path);
        const saved = savedPaths.has(item.path);
        const sizeText = formatSize(item.size);
        return (
          <li
            key={item.path}
            role="treeitem"
            aria-checked={checked ? 'true' : indeterminate ? 'mixed' : 'false'}
            aria-expanded={isFolder ? isOpen : undefined}
            aria-disabled={locked || undefined}
          >
            <div
              className={cn(
                'flex items-center gap-1.5 py-1.5 pr-3 text-sm',
                drafted && 'bg-amber-50 dark:bg-amber-950/30',
              )}
              style={{ paddingLeft: 12 + depth * 14 }}
            >
              {isFolder ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label={isOpen ? `折叠 ${item.name}` : `展开 ${item.name}`}
                  onClick={() => (isOpen ? onCollapse(item.path) : onExpand(item.path))}
                  className="size-4 shrink-0 text-muted-foreground hover:text-foreground"
                >
                  {pending ? (
                    <Loader2 className="size-3 animate-spin" aria-hidden />
                  ) : (
                    <ChevronRight className={cn('size-3.5 transition-transform', isOpen && 'rotate-90')} aria-hidden />
                  )}
                </Button>
              ) : (
                <span className="size-4 shrink-0" aria-hidden />
              )}
              <Checkbox
                checked={checked}
                indeterminate={indeterminate}
                disabled={interactionDisabled || locked}
                onChange={
                  locked || interactionDisabled
                    ? undefined
                    : () => onToggle(item.path, item.type)
                }
                aria-label={
                  defaultExcluded
                    ? `默认排除 ${item.name}`
                    : locked
                    ? `系统必需，不可排除 ${item.name}`
                    : `${checked ? '取消排除' : '排除'} ${item.name}`
                }
              />
              {isFolder ? (
                isOpen ? (
                  <FolderOpen className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                ) : (
                  <Folder className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                )
              ) : (
                <File className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
              )}
              {locked ? (
                <HintTooltip label={defaultExcluded ? '构建默认不发布，不写入用户排除规则' : PROTECTED_HINT}>
                  <span className="min-w-0 truncate text-muted-foreground">{item.name}</span>
                </HintTooltip>
              ) : (
                <HintTooltip label={item.name}>
                  <span className="min-w-0 flex-1 truncate text-foreground">{item.name}</span>
                </HintTooltip>
              )}
              {locked ? (
                <HintTooltip label={defaultExcluded ? '构建默认不发布，不写入用户排除规则' : PROTECTED_HINT}>
                  <span className="shrink-0 whitespace-nowrap rounded-full border border-border bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                    {defaultExcluded ? '默认排除' : isFolder ? '系统目录' : '系统文件'}
                  </span>
                </HintTooltip>
              ) : null}
              {saved && !defaultExcluded ? (
                <HintTooltip label="该路径已落库为排除规则">
                  <span className="shrink-0 whitespace-nowrap rounded-full border border-amber-200 bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-300">
                    已排除
                  </span>
                </HintTooltip>
              ) : null}
              {sizeText ? (
                <span className="shrink-0 text-xs text-muted-foreground">{sizeText}</span>
              ) : null}
              {/* 目录行尾统计标记：受保护目录不展示（系统必需,统计无意义） */}
              {isFolder && !locked ? (
                <DirectoryCountTag state={counts[item.path]} ruleKey={item.path} onCount={onCount} />
              ) : null}
            </div>
          </li>
        );
      })}
    </ul>
  );
};
