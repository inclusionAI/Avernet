import type { OverviewNodeExecution, OverviewRunDetail } from './overviewTypes';

/** One current row per node. Without a server selection, retain the legacy highest-attempt / first-tie rule. */
export function latestRunNodes(nodes: readonly OverviewNodeExecution[]): OverviewNodeExecution[] {
  const current = new Map<string, OverviewNodeExecution>();
  for (const node of nodes) {
    const previous = current.get(node.nodeId);
    if (!previous || (!previous.serverLatest && (node.serverLatest || (node.attempt ?? 0) > (previous.attempt ?? 0))))
      current.set(node.nodeId, node);
  }
  return [...current.values()];
}

export function summarizeWorkflowRun({ run, nodes }: OverviewRunDetail) {
  const latest = latestRunNodes(nodes);
  const hasNodes = latest.length > 0;
  return {
    nodes: latest,
    total: run.nodeCount === null || run.nodeCount === undefined ? null : Math.max(run.nodeCount, latest.length),
    succeeded: hasNodes ? latest.filter((node) => node.status === 'succeeded').length : run.succeededCount ?? null,
    failed: hasNodes ? latest.filter((node) => node.status === 'failed').length : run.failedCount ?? null,
  };
}
