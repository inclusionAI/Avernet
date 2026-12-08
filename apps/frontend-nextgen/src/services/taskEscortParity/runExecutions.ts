import { executionRowId, mapOverviewNode } from './overviewMapper';
import { list, record } from './overviewValidation';

/** GET /runs/:id selects the current rows. The later /nodes?full=true supplies at most 500 history rows. */
export function mapRunExecutions(runId: string, history: unknown, latest: unknown) {
  function execution(raw: unknown) {
    const node = mapOverviewNode(raw);
    if (node.runId !== runId) throw new Error('节点执行记录不属于当前运行');
    return node;
  }
  const nodes = list(history).map(execution);
  if (latest === undefined || latest === null) return nodes;

  const historyIndex = new Map(nodes.map((node, index) => [node.id, index]));
  const selected = new Set<string>();
  for (const raw of list(latest)) {
    const node = execution(raw);
    if (selected.has(node.nodeId)) throw new Error('运行详情包含重复的当前节点');
    selected.add(node.nodeId);
    const rowId = executionRowId(record(raw).id);
    const index = rowId === null ? undefined : historyIndex.get(rowId);
    if (index !== undefined) {
      // Only the same persisted row can refresh its fields; attempt numbers may recur after recovery.
      if (nodes[index].nodeId !== node.nodeId) throw new Error('执行记录 ID 与当前节点不一致');
      nodes[index] = { ...nodes[index], serverLatest: true };
    } else {
      // Includes current rows outside the history cap. An ID-less selection cannot borrow another row's fields.
      nodes.push({ ...node, id: rowId ?? `current/${encodeURIComponent(node.nodeId)}`, serverLatest: true });
    }
  }
  return nodes;
}
