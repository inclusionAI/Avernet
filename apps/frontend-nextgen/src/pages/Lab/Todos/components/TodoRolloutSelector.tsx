import { Badge } from '@/components/ui';
import type { TodoProgressStageStatus, TodoRolloutSummary } from '@/domain/todos/models';
import { cn } from '@/utils/cn';
import { CheckCircle2, Layers } from 'lucide-react';

const STATUS_LABEL: Record<TodoProgressStageStatus, string> = {
  not_started: '未开始',
  in_progress: '进行中',
  pending_action: '等待处理',
  reviewing: '完成待审核',
  interrupted: '已中断',
  completed: '已完成',
  cancelled: '已取消',
  unknown: '状态未知',
};

const STATUS_CLASS: Record<TodoProgressStageStatus, string> = {
  not_started: 'bg-muted text-muted-foreground',
  in_progress: 'bg-primary/10 text-primary',
  pending_action: 'bg-warning/10 text-warning',
  reviewing: 'bg-warning/10 text-warning',
  interrupted: 'bg-destructive/10 text-destructive',
  completed: 'bg-success/10 text-success',
  cancelled: 'bg-muted text-muted-foreground',
  unknown: 'bg-muted text-muted-foreground',
};

/** Plan/rollout switcher for one Todo's MultiRollout execution. */
export function TodoRolloutSelector({
  rollouts,
  onSelectRollout,
}: {
  rollouts: TodoRolloutSummary[];
  onSelectRollout: (rolloutId: number) => void;
}) {
  if (rollouts.length <= 1) return null;

  return (
    <section aria-label="方案列表" className="space-y-2">
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
        <Layers className="size-3.5" aria-hidden />
        <span>共 {rollouts.length} 个方案</span>
      </div>
      <div role="list" className="grid gap-2 sm:grid-cols-2">
        {rollouts.map((rollout) => (
          <button
            key={rollout.rolloutId}
            type="button"
            role="listitem"
            aria-pressed={rollout.selected}
            onClick={() => onSelectRollout(rollout.rolloutId)}
            className={cn(
              'min-w-0 rounded-lg border px-3 py-2 text-left transition-colors',
              rollout.selected
                ? 'border-primary/50 bg-primary/5'
                : 'border-border bg-background hover:bg-muted/30',
            )}
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs text-muted-foreground">方案 {rollout.ordinal}</span>
              <Badge className={cn('border-0 px-1.5 py-0.5 text-[10px]', STATUS_CLASS[rollout.status])}>
                {STATUS_LABEL[rollout.status]}
              </Badge>
              {rollout.isWinner ? (
                <span className="inline-flex items-center gap-0.5 text-[10px] text-success">
                  <CheckCircle2 className="size-3" aria-hidden />
                  已采纳
                </span>
              ) : null}
              {rollout.isFocus && !rollout.isWinner ? (
                <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">当前焦点</span>
              ) : null}
            </div>
            <p className="mt-1 m-0 truncate text-sm text-foreground" title={rollout.title}>
              {rollout.title}
            </p>
            {rollout.outputs.length > 0 ? (
              <p className="mt-0.5 m-0 text-[11px] text-muted-foreground">
                {rollout.outputs.length} 个产物：{rollout.outputs.map((output) => output.name).join('、')}
              </p>
            ) : null}
          </button>
        ))}
      </div>
    </section>
  );
}
