import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import {
  computeTaskTimeSegments,
  formatTaskDuration,
  getRolloutDurationMs,
  parseTaskTime,
  type TaskTimeSegment,
} from '@/domain/collaborationSquare/taskTime';
import type { PublicTask, PublicTaskRollout } from '@/domain/collaborationSquare/types';
import { cn } from '@/utils/cn';

const SEGMENT_CLASS: Record<TaskTimeSegment['key'], string> = {
  waiting: 'bg-muted-foreground/35',
  execution: 'bg-brand',
  acceptance: 'bg-warning',
  completed: 'bg-success',
};

const SEGMENT_TEXT_CLASS: Record<TaskTimeSegment['key'], string> = {
  waiting: '等待',
  execution: '执行',
  acceptance: '验收',
  completed: '已完成',
};

const ROLLOUT_STATUS_CLASS: Record<PublicTaskRollout['status'], string> = {
  running: 'bg-brand',
  completed: 'bg-success',
  failed: 'bg-destructive',
  pending: 'bg-muted-foreground/35',
  unknown: 'bg-muted-foreground/35',
};

function segmentWidth(segment: TaskTimeSegment, totalMs: number): string {
  if (totalMs <= 0) return '0%';
  return `${Math.max(1, (segment.ms / totalMs) * 100)}%`;
}

export interface TaskTimeBarProps {
  task: PublicTask;
  now?: number;
  className?: string;
}

/**
 * 任务卡片时间条（AC-07 ~ AC-11）：等待（灰）/ 执行（蓝，运行中脉冲）/ 验收（橙）/ 已完成（绿）。
 * 悬浮显示各阶段精确耗时；无任何时间数据时保持空轨道，不抛错。
 */
export function TaskTimeBar({ task, now = Date.now(), className }: TaskTimeBarProps) {
  const segments = computeTaskTimeSegments(task, now);
  const totalMs = segments.reduce((sum, segment) => sum + segment.ms, 0);
  const label = segments.length > 0
    ? segments.map((segment) => `${SEGMENT_TEXT_CLASS[segment.key]} ${formatTaskDuration(segment.ms)}`).join(' / ')
    : '暂无时间数据';

  return (
    <TooltipProvider delayDuration={150}>
      <Tooltip>
        <TooltipTrigger asChild>
          <div
            role="img"
            aria-label={`任务时间条：${label}`}
            className={cn('flex h-2 w-full overflow-hidden rounded-full bg-muted', className)}
          >
            {totalMs > 0 &&
              segments.map((segment) => (
                <span
                  key={segment.key}
                  data-segment={segment.key}
                  className={cn(
                    'h-full transition-all',
                    SEGMENT_CLASS[segment.key],
                    segment.running && 'animate-pulse',
                  )}
                  style={{ width: segmentWidth(segment, totalMs) }}
                />
              ))}
          </div>
        </TooltipTrigger>
        <TooltipContent className="max-w-xs">
          <div className="space-y-1 text-xs">
            {segments.length > 0 ? (
              segments.map((segment) => (
                <div key={segment.key} className="flex items-center justify-between gap-4">
                  <span>{SEGMENT_TEXT_CLASS[segment.key]}</span>
                  <span className="font-mono">{formatTaskDuration(segment.ms)}</span>
                </div>
              ))
            ) : (
              <span>暂无时间数据</span>
            )}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

export interface TaskMiniTimeBarsProps {
  task: PublicTask;
  now?: number;
  max?: number;
  className?: string;
}

/**
 * 多版本堆叠式迷你时间条（AC-12）：最多展示 max 条，超出显示「+N 更多」。
 * 单版本不渲染该组件（由调用方保证），避免与主时间条重复。
 */
export function TaskMiniTimeBars({ task, now = Date.now(), max = 3, className }: TaskMiniTimeBarsProps) {
  const rollouts = task.rollouts ?? [];
  if (rollouts.length <= 1) return null;
  const visible = rollouts.slice(0, max);
  const overflow = rollouts.length - visible.length;

  return (
    <div className={cn('space-y-1', className)} aria-label={`多版本时间条，共 ${rollouts.length} 个版本`}>
      {visible.map((rollout) => {
        const begin = parseTaskTime(rollout.beginAt);
        const end = parseTaskTime(rollout.endAt) ?? (rollout.status === 'running' ? now : null);
        const duration = getRolloutDurationMs(rollout, now);
        const ratio = begin !== null && end !== null && end > begin ? 1 : 0;
        return (
          <div key={rollout.id} className="flex items-center gap-2 text-[11px] text-muted-foreground">
            <span className="w-14 shrink-0 truncate" title={rollout.name}>
              {rollout.name}
            </span>
            <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
              <span
                className={cn('block h-full transition-all', ROLLOUT_STATUS_CLASS[rollout.status])}
                style={{ width: `${ratio * 100}%` }}
              />
            </span>
            <span className="w-16 shrink-0 text-right font-mono">
              {duration === undefined ? '—' : formatTaskDuration(duration)}
            </span>
          </div>
        );
      })}
      {overflow > 0 && <p className="m-0 text-[11px] text-muted-foreground">+{overflow} 更多</p>}
    </div>
  );
}
