import { isWorkflowRunActive, type WorkflowRunCardProjection } from '@/domain/workflowRunCard';
import { RunTimeline } from './RunTimeline';

export function RunProgress({ projection, status }: { projection: WorkflowRunCardProjection; status: string }) {
  const { nodes, total, succeeded, failed, completed, progressPercent: percent } = projection;
  const counts = `${succeeded ?? '未知'} 成功 / ${failed ?? '未知'} 失败 / ${total ?? '未知'} 总计`;
  const progress =
    completed === null
      ? total === null
        ? '节点完成数未知'
        : `共 ${total} 个节点，完成数未知`
      : total === null
      ? `已完成 ${completed} 个节点，总数未知`
      : `${completed} / ${total} 个节点已完成`;
  const active = isWorkflowRunActive(status);
  const executing = nodes.filter((node) => node.status === 'running' || node.status === 'postActionsRunning');
  const current = executing.length
    ? executing
    : nodes.filter((node) => node.status === 'waiting' || node.status === 'blocked');
  const first = current[0];
  return (
    <div className="mt-4">
      <div aria-live="polite" aria-atomic="true" className="flex items-baseline justify-between gap-2 text-xs">
        <p className="min-w-0 break-all">
          {progress}
          {active && (
            <span className="text-muted-foreground">
              {' · '}
              {first ? `${executing.length ? '正在执行' : '等待处理'}：${first.title}` : '当前节点未上报'}
              {current.length > 1 && ` 等 ${current.length} 个节点`}
            </span>
          )}
        </p>
        <span className="shrink-0 font-mono text-muted-foreground">
          {percent === null ? '进度未知' : `${percent}%`}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label="节点进度"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent ?? undefined}
        aria-valuetext={percent === null ? `进度未知；${counts}` : `${percent}%，${progress}`}
        className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-muted"
      >
        {percent !== null && (
          <div
            className="h-full rounded-full bg-primary motion-safe:transition-[width]"
            style={{ width: `${percent}%` }}
          />
        )}
      </div>
      <RunTimeline nodes={nodes} />
      <p className="mt-3 rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-muted-foreground">
        {counts}
      </p>
    </div>
  );
}
