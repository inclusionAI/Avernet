import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import {
  formatTaskDuration,
  getRolloutDurationExtremes,
  getRolloutDurationMs,
} from '@/domain/collaborationSquare/taskTime';
import type { PublicTaskRollout, PublicTaskRolloutStatus } from '@/domain/collaborationSquare/types';
import { cn } from '@/utils/cn';
import { Check, GitCompareArrows } from 'lucide-react';
import { useMemo, useState } from 'react';

const ROLLOUT_STATUS_LABEL: Record<PublicTaskRolloutStatus, string> = {
  pending: '待开始',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  unknown: '未知',
};

const ROLLOUT_STATUS_TONE: Record<
  PublicTaskRolloutStatus,
  'neutral' | 'primary' | 'success' | 'warning' | 'error'
> = {
  pending: 'neutral',
  running: 'primary',
  completed: 'success',
  failed: 'error',
  unknown: 'neutral',
};

export function RolloutStatusBadge({ status }: { status: PublicTaskRolloutStatus }) {
  return <Badge tone={ROLLOUT_STATUS_TONE[status]}>{ROLLOUT_STATUS_LABEL[status]}</Badge>;
}

export interface TaskVersionsPanelProps {
  rollouts: PublicTaskRollout[];
  activeId?: string;
  now?: number;
  onSelect?: (rollout: PublicTaskRollout) => void;
  className?: string;
  /** 卡片内展示时使用紧凑版式；详情页使用完整版式。 */
  compact?: boolean;
}

/**
 * 版本列表面板（AC-13 ~ AC-17）：展示版本名/状态/耗时/结果概要，支持单选切换与多选对比；
 * 对比视图（AC-18 ~ AC-21）共用统一时间轴、纵向排布，并高亮最快/最慢版本。
 */
export function TaskVersionsPanel({
  rollouts,
  activeId,
  now = Date.now(),
  onSelect,
  className,
  compact = false,
}: TaskVersionsPanelProps) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const [statusFilter, setStatusFilter] = useState<'all' | PublicTaskRolloutStatus>('all');

  const toggleSelected = (id: string) => {
    setSelectedIds((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));
  };

  const comparedRollouts = useMemo(
    () => rollouts.filter((rollout) => selectedIds.includes(rollout.id)),
    [rollouts, selectedIds],
  );
  const filteredRollouts = useMemo(
    () =>
      statusFilter === 'all'
        ? comparedRollouts
        : comparedRollouts.filter((rollout) => rollout.status === statusFilter),
    [comparedRollouts, statusFilter],
  );
  const extremes = useMemo(() => getRolloutDurationExtremes(filteredRollouts, now), [filteredRollouts, now]);
  const maxDuration = useMemo(
    () =>
      filteredRollouts.reduce((max, rollout) => Math.max(max, getRolloutDurationMs(rollout, now) ?? 0), 0),
    [filteredRollouts, now],
  );

  return (
    <div className={cn('rounded-lg border border-divider bg-background', className)}>
      <div className="flex items-center justify-between gap-2 border-b border-divider px-3 py-2">
        <p className="m-0 text-xs font-medium text-foreground">版本列表（{rollouts.length}）</p>
        <Button
          size="sm"
          variant={comparing ? 'secondary' : 'outline'}
          disabled={selectedIds.length < 2}
          onClick={() => setComparing((value) => !value)}
          leftIcon={<GitCompareArrows aria-hidden className="h-3.5 w-3.5" />}
        >
          {comparing ? '退出对比' : `对比选中版本（${selectedIds.length}）`}
        </Button>
      </div>

      {!comparing && (
        <ul className="m-0 list-none divide-y divide-divider p-0">
          {rollouts.map((rollout) => {
            const duration = getRolloutDurationMs(rollout, now);
            const active = rollout.id === activeId;
            return (
              <li key={rollout.id}>
                <div
                  className={cn(
                    'flex items-start gap-2 px-3 py-2 transition-colors',
                    active ? 'bg-primary/5' : 'hover:bg-muted/40',
                  )}
                >
                  <label className="mt-0.5 inline-flex cursor-pointer items-center">
                    <Checkbox
                      aria-label={`选择${rollout.name}参与对比`}
                      checked={selectedIds.includes(rollout.id)}
                      onCheckedChange={() => toggleSelected(rollout.id)}
                      className="h-3.5 w-3.5"
                    />
                  </label>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => onSelect?.(rollout)}
                    className="h-auto min-w-0 flex-1 flex-col items-start justify-start whitespace-normal px-0 py-0 text-left focus-visible:ring-2 focus-visible:ring-ring"
                    aria-current={active ? 'true' : undefined}
                  >
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="min-w-0 truncate text-sm font-medium text-foreground">{rollout.name}</span>
                      <RolloutStatusBadge status={rollout.status} />
                      {active && <Check aria-label="当前查看版本" className="h-3.5 w-3.5 text-primary" />}
                    </span>
                    <span className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                      <span>耗时 {duration === undefined ? '—' : formatTaskDuration(duration)}</span>
                      {rollout.assigneeName && <span>执行者 {rollout.assigneeName}</span>}
                    </span>
                    {!compact && rollout.resultSummary && (
                      <span className="mt-1 block truncate text-xs text-muted-foreground">
                        {rollout.resultSummary}
                      </span>
                    )}
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {comparing && (
        <div className="space-y-3 p-3">
          <div className="flex flex-wrap items-center gap-1.5" aria-label="版本状态过滤">
            {(['all', 'running', 'completed', 'failed'] as const).map((status) => (
              <Button
                key={status}
                size="sm"
                variant={statusFilter === status ? 'secondary' : 'ghost'}
                onClick={() => setStatusFilter(status)}
              >
                {status === 'all' ? '全部' : ROLLOUT_STATUS_LABEL[status]}
              </Button>
            ))}
          </div>

          {filteredRollouts.length === 0 ? (
            <p className="m-0 text-xs text-muted-foreground">当前筛选下暂无版本。</p>
          ) : (
            <div className="space-y-2" aria-label="版本耗时对比图">
              {filteredRollouts.map((rollout) => {
                const duration = getRolloutDurationMs(rollout, now);
                const ratio = maxDuration > 0 && duration !== undefined ? Math.max(2, (duration / maxDuration) * 100) : 0;
                const fastest = extremes.fastestId === rollout.id;
                const slowest = extremes.slowestId === rollout.id;
                return (
                  <div key={rollout.id} className="space-y-1">
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <span className="min-w-0 truncate font-medium text-foreground">{rollout.name}</span>
                      <span className="flex shrink-0 items-center gap-2">
                        {fastest && (
                          <Badge tone="success" aria-label="耗时最短版本">
                            最快
                          </Badge>
                        )}
                        {slowest && (
                          <Badge tone="error" aria-label="耗时最长版本">
                            最慢
                          </Badge>
                        )}
                        <span className="font-mono text-muted-foreground">
                          {duration === undefined ? '—' : formatTaskDuration(duration)}
                        </span>
                      </span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-muted" title={`${rollout.name} 耗时条`}>
                      <span
                        className={cn(
                          'block h-full',
                          fastest ? 'bg-success' : slowest ? 'bg-destructive' : 'bg-brand',
                        )}
                        style={{ width: `${ratio}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
