/** Space-scoped discovery; the ClawWeb host resolves the verified principal and authorized Bots. */
import { backendRequest } from '../httpClient';

export interface SpaceWorkflowItemDto {
  workflowId: string;
  title: string;
  packId: string | null;
  updatedAt: number;
  ownerId: string | null;
}

export interface SpaceWorkflowPageDto {
  items: SpaceWorkflowItemDto[];
  total: number;
  page: number;
  pageSize: number;
  revision: string;
}

export interface SpaceWorkflowListParams {
  spaceId: string;
  page?: number;
  pageSize?: number;
  search?: string;
  revision?: string;
}

export function listSpaceAccessibleWorkflows(
  { spaceId, page = 1, pageSize = 100, search, revision }: SpaceWorkflowListParams,
  signal?: AbortSignal,
): Promise<SpaceWorkflowPageDto> {
  return backendRequest('/api/workflows/space-accessible', {
    method: 'GET',
    params: {
      spaceId,
      page,
      pageSize,
      ...(search !== undefined ? { search } : {}),
      ...(revision !== undefined ? { revision } : {}),
    },
    injectUserId: false,
    signal,
  });
}
