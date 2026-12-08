import type { OverviewNodeExecution, OverviewRunDetail } from '@/domain/taskEscortParity/overviewTypes';
import { summarizeWorkflowRun } from '@/domain/taskEscortParity/runProgress';

/** Only the topology authorized for this particular run; never a workflow editor/list model. */
export interface WorkflowRunSnapshotNode {
  id: string;
  title: string;
  dependsOn: string[];
}
export interface WorkflowRunCardNode {
  nodeId: string;
  title: string;
  /** No execution evidence is distinct from a reported pending, waiting or skipped status. */
  status: string | null;
  attempt: number | null;
  durationMs: number | null;
  progress: string | null;
  error: string | null;
  dependsOn: string[] | null;
}

function cardNode(nodeId: string, actual?: OverviewNodeExecution, spec?: WorkflowRunSnapshotNode): WorkflowRunCardNode {
  return {
    nodeId,
    title: actual?.title || spec?.title || nodeId,
    status: actual?.status ?? null,
    attempt: actual?.attempt ?? null,
    durationMs: actual?.durationMs ?? null,
    progress: actual?.progress ?? null,
    error: actual?.error ?? null,
    dependsOn: spec?.dependsOn ?? null,
  };
}

export function projectWorkflowRunCard(detail: OverviewRunDetail, snapshot: WorkflowRunSnapshotNode[] | null) {
  const summary = summarizeWorkflowRun(detail);
  const executions = new Map(summary.nodes.map((node) => [node.nodeId, node]));
  // Keep definition order and actual execution-only nodes (e.g. dynamically injected nodes).
  const nodes = (snapshot ?? []).map((spec) => {
    const node = cardNode(spec.id, executions.get(spec.id), spec);
    executions.delete(spec.id);
    return node;
  });
  for (const actual of executions.values()) nodes.push(cardNode(actual.nodeId, actual));
  const total = snapshot === null ? summary.total : Math.max(summary.total ?? 0, nodes.length);
  const { succeeded, failed } = summary;
  const completed = succeeded === null || failed === null ? null : succeeded + failed;
  const progressPercent =
    total === null || total === 0 || completed === null || completed > total
      ? null
      : completed === total
      ? 100
      : Math.min(99, Math.round((completed / total) * 100));
  return { nodes, progressPercent, succeeded, failed, completed, total, hasSnapshot: snapshot !== null };
}
export type WorkflowRunCardProjection = ReturnType<typeof projectWorkflowRunCard>;
