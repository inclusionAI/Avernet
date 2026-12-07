import { normalizeHumanUserId } from '@/domain/userIdentity';
import type { WorkflowRunSnapshotNode } from '@/domain/workflowRunCard/projection';
import type { OverviewController } from '@/services/backendApi/harnessFlow/overviewController';
import { list, payload, record, requiredText } from './overviewValidation';

/** GET /runs/:flowId/workflow-snapshot authorizes the session for the whole workflow,
 * verifies the registration-time digest, and returns static topology only. No query parameters. */
export async function readWorkflowRunSnapshot(
  api: OverviewController,
  runId: string,
  userId: string,
  signal: AbortSignal,
) {
  if (!normalizeHumanUserId(userId) || !runId.trim()) throw new Error('缺少读取运行快照所需的身份或运行 ID');
  if (signal.aborted) throw new Error('运行快照读取已取消');
  const body = record(payload(await api.runSnapshot(runId, signal)));
  const ids = new Set<string>();
  const nodes: WorkflowRunSnapshotNode[] = list(body.nodes).map((entry) => {
    const item = record(entry);
    const id = requiredText(item.id, '快照节点 ID');
    if (ids.has(id) || typeof item.title !== 'string') throw new Error('运行快照节点无效');
    ids.add(id);
    requiredText(record(item.executor).type, '快照执行器');
    return { id, title: item.title, dependsOn: list(item.dependsOn).map((dep) => requiredText(dep, '快照依赖')) };
  });
  return nodes;
}
