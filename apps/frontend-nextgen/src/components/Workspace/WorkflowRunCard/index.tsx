import { Button, Spin } from '@/components/ui';
import { overviewDuration, overviewStatusLabels } from '@/domain/taskEscortParity/overview';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { summarizeWorkflowRun } from '@/domain/workflowRunCard';
import { useWorkflowRunCard } from '@/hooks/useWorkflowRunCard';
import { Circle, CircleCheck, CirclePause, CircleX, Eye, LoaderCircle, Workflow } from 'lucide-react';

function statusStyle(status: string) {
  if (status === 'succeeded') return { icon: CircleCheck, tone: 'text-success', badge: 'bg-success/10' };
  if (['failed', 'aborted'].includes(status))
    return { icon: CircleX, tone: 'text-destructive', badge: 'bg-destructive/10' };
  if (['running', 'postActionsRunning'].includes(status))
    return { icon: LoaderCircle, tone: 'text-primary motion-safe:animate-spin', badge: 'bg-primary/10' };
  if (['waiting', 'blocked'].includes(status))
    return { icon: CirclePause, tone: 'text-muted-foreground', badge: 'bg-muted' };
  return { icon: Circle, tone: 'text-muted-foreground', badge: 'bg-muted' };
}
const statusLabel = (status: string) => overviewStatusLabels[status] ?? `未知状态：${status}`;

export function WorkflowRunCard({
  reference,
  authenticatedUserId,
  conversationKey,
  onOpenWorkflowRun,
}: {
  reference: WorkflowRunReference;
  authenticatedUserId?: string | null;
  conversationKey: string;
  onOpenWorkflowRun?: (reference: WorkflowRunReference) => void;
}) {
  const state = useWorkflowRunCard({ reference, authenticatedUserId, conversationKey });
  const run = state.data?.run;
  const summary = state.data ? summarizeWorkflowRun(state.data) : null;
  const {
    icon: RunIcon,
    tone,
    badge,
  } = run ? statusStyle(run.status) : { icon: Workflow, tone: 'text-muted-foreground', badge: 'bg-muted' };
  return (
    <section
      aria-label="工作流运行卡片"
      className="my-2 w-full min-w-0 max-w-md rounded-xl border border-border bg-card p-4 text-card-foreground"
    >
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <RunIcon aria-hidden className={`size-4 shrink-0 ${tone}`} />
        <h3 className="min-w-0 break-all text-sm font-semibold">
          <span className="font-medium">工作流 · </span>
          <span>{run?.workflowTitle || reference.workflowId}</span>
        </h3>
        {run && <span className={`rounded px-2 py-0.5 text-xs ${badge}`}>{statusLabel(run.status)}</span>}
      </header>
      {state.loading && !run && <Spin className="py-3" tip="正在读取运行进度" />}
      {state.error && (
        <div role="alert" className="mt-3 space-y-2 text-xs text-destructive">
          <p>{state.error}</p>
          {run && <p>显示上次读取结果，进度可能已过期；未确认运行完成。</p>}
          {state.canRead && (
            <Button size="sm" variant="outline" disabled={state.loading} onClick={state.retry}>
              重试读取
            </Button>
          )}
        </div>
      )}
      {run && summary && (
        <>
          <p className="mt-2 break-all text-xs text-muted-foreground">
            {run.botId && <>触发 Bot：{run.botId} · </>}
            工作流版本：<span>{run.version === -1 ? '未绑定发布版本' : run.version ?? '接口未提供'}</span>
          </p>
          <p className="mt-3 text-xs" aria-label="节点进度">
            {`${summary.succeeded ?? '未知'} 成功 / ${summary.failed ?? '未知'} 失败 / ${summary.total ?? '未知'} 总计`}
          </p>
          {summary.nodes.length > 0 ? (
            <ul
              aria-label="节点最新尝试状态"
              className="mt-2 max-h-64 space-y-1.5 overflow-y-auto rounded-lg bg-muted/50 px-3 py-2"
            >
              {summary.nodes.map((node) => {
                const { icon: NodeIcon, tone: nodeTone } = statusStyle(node.status);
                return (
                  <li key={node.nodeId} className="flex items-start gap-2 text-xs">
                    <NodeIcon aria-hidden className={`mt-0.5 size-3.5 shrink-0 ${nodeTone}`} />
                    <span className="min-w-0 flex-1 break-all">
                      {node.title || node.nodeId}
                      {node.attempt !== null && node.attempt > 1 && (
                        <small className="ml-1 text-muted-foreground">· 尝试 {node.attempt}</small>
                      )}
                    </span>
                    <span className="shrink-0 text-muted-foreground">
                      {statusLabel(node.status)}
                      {node.durationMs !== null && ` · ${overviewDuration(node.durationMs)}`}
                    </span>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="mt-2 text-xs text-muted-foreground">接口未提供节点执行记录</p>
          )}
          <p className="mt-2 text-xs text-muted-foreground">
            本次执行{summary.total !== null && `共 ${summary.total} 个节点`}，耗时{' '}
            <span>{run.durationMs === null ? '接口未提供' : overviewDuration(run.durationMs)}</span>。
          </p>
        </>
      )}
      <Button
        size="sm"
        variant="ghost"
        className="mt-2"
        data-workflow-run-trigger
        aria-haspopup="dialog"
        disabled={!state.canRead || !onOpenWorkflowRun}
        onClick={() => onOpenWorkflowRun?.(reference)}
      >
        <Eye aria-hidden className="size-4" />
        查看详情
      </Button>
    </section>
  );
}
