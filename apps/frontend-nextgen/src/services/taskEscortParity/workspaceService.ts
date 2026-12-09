import type { TaskEscortWorkflowSummary } from '@/domain/taskEscortParity/types';
import { listSpaceAccessibleWorkflows } from '@/services/backendApi/workflows/spaceWorkflowController';

const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() ? value.trim() : null);
const PAGE_SIZE = 100;

/** Publish only a complete collection with one live authorization revision, never mixed pages. */
export async function readTaskEscortWorkflows(
  spaceId: string,
  signal?: AbortSignal,
): Promise<TaskEscortWorkflowSummary[]> {
  if (!spaceId.trim()) throw new Error('未获取到当前空间');
  const workflows: TaskEscortWorkflowSummary[] = [];
  const seen = new Set<string>();
  let total: number | undefined;
  let revision: string | undefined;
  for (let page = 1; ; page += 1) {
    signal?.throwIfAborted();
    const response: unknown = await listSpaceAccessibleWorkflows(
      { spaceId, page, pageSize: PAGE_SIZE, ...(revision !== undefined ? { revision } : {}) },
      signal,
    );
    signal?.throwIfAborted();
    if (!response || typeof response !== 'object' || !('items' in response) || !Array.isArray(response.items))
      throw new Error('工作流列表响应格式无效');
    const fields = response as Record<string, unknown>;
    if (
      typeof fields.revision !== 'string' ||
      !/^[0-9a-f]{64}$/.test(fields.revision) ||
      (revision !== undefined && fields.revision !== revision)
    )
      throw new Error('工作流列表版本无效或已变化，请刷新重试');
    revision = fields.revision;
    if (
      typeof fields.total !== 'number' ||
      !Number.isSafeInteger(fields.total) ||
      fields.total < 0 ||
      fields.page !== page ||
      fields.pageSize !== PAGE_SIZE ||
      (total !== undefined && fields.total !== total)
    )
      throw new Error('工作流列表分页信息无效，请刷新重试');
    total = fields.total;
    if (response.items.length !== Math.min(PAGE_SIZE, total - workflows.length))
      throw new Error('工作流列表不完整，请刷新重试');
    for (const row of response.items as unknown[]) {
      if (!row || typeof row !== 'object' || !('workflowId' in row)) throw new Error('工作流列表缺少有效 ID');
      // IDs are exact protocol keys, never normalized into another workflow's identity.
      const id = typeof row.workflowId === 'string' && row.workflowId.trim() ? row.workflowId : null;
      if (!id || seen.has(id)) throw new Error('工作流列表包含无效或重复 ID');
      seen.add(id);
      const metadata = row as Record<string, unknown>;
      workflows.push({
        id,
        title: text(metadata.title) ?? id,
        runCount: null,
        lastStatus: null,
        ownerId: text(metadata.ownerId),
      });
    }
    if (workflows.length === total) return workflows;
  }
}
