import type { OverviewRunDetail } from './overviewTypes';

/** Full run-detail evidence only: latest attempt per node, first wins ties; missing metrics stay unknown. */
export function summarizeWorkflowRun({ run, nodes }: OverviewRunDetail) {
  const byId = new Map<string, (typeof nodes)[number]>();
  for (const node of nodes)
    if (!byId.has(node.nodeId) || (node.attempt ?? 0) > (byId.get(node.nodeId)?.attempt ?? 0))
      byId.set(node.nodeId, node);
  const latest = [...byId.values()];
  const hasNodes = latest.length > 0;
  return {
    nodes: latest,
    total: run.nodeCount === null || run.nodeCount === undefined ? null : Math.max(run.nodeCount, latest.length),
    succeeded: hasNodes ? latest.filter((node) => node.status === 'succeeded').length : run.succeededCount ?? null,
    failed: hasNodes ? latest.filter((node) => node.status === 'failed').length : run.failedCount ?? null,
  };
}
