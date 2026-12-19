/**
 * ExtraExcludePaths —「额外排除路径」底部区（树未渲染到的深层路径）
 *
 * 老版语义：来自 saved / draft、但当前树没有渲染行（父目录未展开）的路径在此
 * 单列展示，用户不必逐层展开寻找；树一旦展开到该项，该行即从本列表消失（防双显）。
 * 行为：
 *  - 普通勾选草稿（amber 行）：X 取消勾选（保存后生效）；
 *  - 已落库但用户点了 X（saved 且不在草稿）：灰删除线 + 红「将取消排除」pill +
 *    Undo2 撤销按钮——让用户即时感知"点了 X = 去掉了勾选"，保存才真正从服务端移除。
 * TC-G006：交互一律走项目 Button，悬浮提示一律走 Tooltip（title 属性禁用）。
 */
import { HintTooltip } from './PublishExcludeTree';
import { cn } from '@/utils/cn';
import { Folder, Undo2, X } from 'lucide-react';
import type React from 'react';
import { Button } from '@/components/ui/Button';

interface ExtraExcludePathsProps {
  /** 树中未渲染的规则键（saved ∪ draft 差集，index 侧已排好序） */
  paths: string[];
  savedPaths: ReadonlySet<string>;
  draftPaths: ReadonlySet<string>;
  /** 保存链 in-flight 时禁用移除/撤销 */
  disabled: boolean;
  /** 仅从草稿移除（对 saved 项即"将取消排除"） */
  onRemove: (ruleKey: string) => void;
  /** 撤销本次移除，恢复到草稿 */
  onRestore: (ruleKey: string) => void;
}

export const ExtraExcludePaths: React.FC<ExtraExcludePathsProps> = ({
  paths,
  savedPaths,
  draftPaths,
  disabled,
  onRemove,
  onRestore,
}) => {
  if (paths.length === 0) return null;
  return (
    <ul className="divide-y divide-border/60 border-t border-input">
      {paths.map((ruleKey) => {
        const saved = savedPaths.has(ruleKey);
        // 已落库但用户点了 X（草稿中移除）：明确显示「将取消排除」并可撤销
        const pendingRemove = saved && !draftPaths.has(ruleKey);
        return (
          <li
            key={ruleKey}
            className={cn(
              'flex items-center gap-2 px-3 py-1.5 text-sm',
              pendingRemove ? 'bg-destructive/10 dark:bg-red-950/20' : 'bg-warning/10 dark:bg-amber-950/30',
            )}
          >
            <Folder className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <HintTooltip label={ruleKey}>
              <span
                className={cn(
                  'min-w-0 flex-1 truncate font-mono text-xs',
                  pendingRemove
                    ? 'text-muted-foreground line-through'
                    : 'text-muted-foreground dark:text-foreground/80',
                )}
              >
                {ruleKey}
              </span>
            </HintTooltip>
            {pendingRemove ? (
              <>
                <span className="shrink-0 whitespace-nowrap rounded-full border border-destructive/30 bg-destructive/15 px-1.5 py-0.5 text-[10px] font-medium text-destructive dark:border-red-900 dark:bg-red-950 dark:text-red-300">
                  将取消排除
                </span>
                <HintTooltip label="撤销本次取消，恢复该排除路径的勾选">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label="恢复勾选"
                    onClick={() => onRestore(ruleKey)}
                    disabled={disabled}
                    className="size-6 shrink-0 text-muted-foreground hover:text-success"
                  >
                    <Undo2 className="size-3.5" aria-hidden />
                  </Button>
                </HintTooltip>
              </>
            ) : (
              <>
                {saved ? (
                  <HintTooltip label="该路径已落库为排除规则">
                    <span className="shrink-0 whitespace-nowrap rounded-full border border-warning/40 bg-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-warning dark:border-amber-900 dark:bg-amber-950 dark:text-amber-300">
                      已排除
                    </span>
                  </HintTooltip>
                ) : null}
                <HintTooltip label="点击取消勾选该排除路径（保存后生效）">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label="取消排除"
                    onClick={() => onRemove(ruleKey)}
                    disabled={disabled}
                    className="size-6 shrink-0 text-muted-foreground hover:text-destructive"
                  >
                    <X className="size-3.5" aria-hidden />
                  </Button>
                </HintTooltip>
              </>
            )}
          </li>
        );
      })}
    </ul>
  );
};
