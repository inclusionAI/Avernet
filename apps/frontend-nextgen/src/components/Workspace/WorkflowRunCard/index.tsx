import { Button, Spin } from '@/components/ui';
import { overviewDuration } from '@/domain/taskEscortParity/overview';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { useWorkflowRunCard } from '@/hooks/useWorkflowRunCard';
import { Activity, ArrowRight, Bot, Workflow } from 'lucide-react';
import { RunProgress } from './RunProgress';
import { runStatus } from './runStatus';

export function WorkflowRunCard({
  reference,
  ready = true,
  authenticatedUserId,
  conversationKey,
  onOpenWorkflowRun,
}: {
  reference: WorkflowRunReference;
  ready?: boolean;
  authenticatedUserId?: string | null;
  conversationKey: string;
  onOpenWorkflowRun?: (reference: WorkflowRunReference) => void;
}) {
  const state = useWorkflowRunCard({ reference, ready, authenticatedUserId, conversationKey });
  const run = state.data?.run;
  const status = run && runStatus(run.status);
  return (
    <section
      hidden={!ready}
      aria-label="工作流运行卡片"
      className="my-2 w-[38rem] min-w-0 max-w-full rounded-xl border border-border bg-card p-4 text-card-foreground shadow-sm"
    >
      <header className="flex flex-wrap items-start gap-2.5">
        <span
          aria-hidden
          className="grid size-8 shrink-0 place-items-center rounded-lg border border-primary/15 bg-primary/10 text-primary"
        >
          <Workflow className="size-4" />
        </span>
        <div className="min-w-0 flex-1 basis-36">
          <p className="font-mono text-[10px] font-semibold tracking-widest text-muted-foreground">WORKFLOW RUN</p>
          <h3 className="mt-0.5 break-all text-base font-semibold leading-tight">
            工作流 · <span>{run?.workflowTitle || reference.workflowId}</span>
          </h3>
          {run && (
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
              <span className="inline-flex min-w-0 items-center gap-1 break-all">
                <Bot aria-hidden className="size-3.5 shrink-0" />
                触发 Bot：{run.botId || '未上报'}
              </span>
              <span className="rounded border border-border bg-muted/50 px-1.5 py-0.5">
                工作流版本：
                <span>
                  {run.version === -1
                    ? '未绑定发布版本'
                    : typeof run.version === 'number'
                    ? `V${run.version}`
                    : '接口未提供'}
                </span>
              </span>
            </div>
          )}
        </div>
        {status && (
          <span
            className={`inline-flex max-w-full items-center gap-1 break-all rounded-md border px-2 py-0.5 text-xs font-medium ${status.tint}`}
          >
            <status.Icon aria-hidden className="size-3 shrink-0" />
            {status.label}
          </span>
        )}
      </header>
      {state.loading && !run && (
        <div role="status">
          <Spin className="py-3" tip="正在读取运行进度" />
        </div>
      )}
      {state.error && (
        <div
          role="alert"
          className="mt-3 space-y-2 rounded-md border border-destructive/25 bg-destructive/5 p-2 text-xs text-destructive"
        >
          <p className="break-words">{state.error}</p>
          {run && <p>显示上次读取结果，进度可能已过期；未确认运行完成。</p>}
          {state.canRead && (
            <Button size="sm" variant="outline" disabled={state.loading} onClick={state.retry}>
              重试读取
            </Button>
          )}
        </div>
      )}
      {state.projection && run && <RunProgress projection={state.projection} status={run.status} />}
      <footer className="mt-3 border-t border-border pt-2">
        {run && (
          <div className="flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span>
              运行耗时：
              <span className="font-mono">
                {typeof run.durationMs === 'number' ? overviewDuration(run.durationMs) : '接口未提供'}
              </span>
            </span>
            {typeof run.totalTokens === 'number' && (
              <span className="inline-flex items-center gap-1">
                <Activity aria-hidden className="size-3.5" />
                Token 用量：
                <strong className="font-mono font-semibold">{run.totalTokens.toLocaleString('zh-CN')}</strong>
              </span>
            )}
          </div>
        )}
        <Button
          size="sm"
          variant="ghost"
          className="mt-1 gap-1 px-0 text-primary hover:bg-transparent hover:text-primary hover:underline"
          data-workflow-run-trigger
          aria-haspopup="dialog"
          disabled={!state.canRead || !onOpenWorkflowRun}
          onClick={() => onOpenWorkflowRun?.(reference)}
        >
          查看详情
          <ArrowRight aria-hidden className="size-3.5" />
        </Button>
      </footer>
    </section>
  );
}
