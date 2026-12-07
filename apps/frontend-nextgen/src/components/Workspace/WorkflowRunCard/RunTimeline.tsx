import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { overviewDuration } from '@/domain/taskEscortParity/overview';
import type { WorkflowRunCardNode } from '@/domain/workflowRunCard';
import { runStatus } from './runStatus';

export function RunTimeline({ nodes }: { nodes: WorkflowRunCardNode[] }) {
  if (!nodes.length) return <p className="mt-3 text-xs text-muted-foreground">接口未提供节点执行记录</p>;
  return (
    <TooltipProvider delayDuration={200}>
      <ol
        aria-label="节点最新尝试状态"
        className="mt-3 grid min-w-0 list-none auto-cols-[minmax(4.5rem,1fr)] grid-flow-col overflow-x-auto rounded-sm px-0 py-1 text-center"
      >
        {nodes.map((node, index) => {
          const { label, Icon, tint } = runStatus(node.status);
          const caption = `${node.title}：${label}`;
          const hasDuration = typeof node.durationMs === 'number';
          return (
            <li key={node.nodeId} className="relative flex min-w-0 flex-col items-center px-1 text-xs">
              {/* Snapshot order is not a dependency chain (parallel and execution-only nodes can be adjacent). */}
              {nodes[index + 1]?.dependsOn?.includes(node.nodeId) && (
                <span aria-hidden data-timeline-connector className="absolute left-1/2 top-2.5 h-px w-full bg-border" />
              )}
              <Tooltip>
                <TooltipTrigger asChild>
                  <span
                    role="img"
                    aria-label={caption}
                    tabIndex={0}
                    className="relative rounded-full bg-card focus-visible:outline-2 focus-visible:outline-primary"
                  >
                    <span className={`flex size-5 items-center justify-center rounded-full border ${tint}`}>
                      <Icon aria-hidden className="size-3" />
                    </span>
                  </span>
                </TooltipTrigger>
                <TooltipContent>{caption}</TooltipContent>
              </Tooltip>
              <span className="mt-1.5 break-all font-medium leading-4">{node.title}</span>
              <span className="sr-only">{hasDuration ? '耗时：' : '耗时未上报'}</span>
              <span
                aria-hidden={!hasDuration}
                className="mt-0.5 whitespace-nowrap font-mono text-[11px] leading-4 tabular-nums text-muted-foreground"
              >
                {overviewDuration(node.durationMs)}
              </span>
              {node.attempt !== null && node.attempt > 1 && (
                <small className="text-[10px] text-muted-foreground">尝试 {node.attempt}</small>
              )}
            </li>
          );
        })}
      </ol>
    </TooltipProvider>
  );
}
