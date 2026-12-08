import type { ExpertDetail, ExpertPage, ExpertQuery, ExpertBotAccepted, ExpertBotCreationStatus } from '@/domain/expertMarket';
import {
  EXPERT_ENDPOINT,
  requestExpertCategories,
  requestExpertDetail,
  requestExpertPage,
  requestExpertBotCreation,
  requestExpertBotCreationStatus,
  requestExpertManifestExport,
} from './backendApi/expertController';
import { BackendRequestError } from './backendApi/httpClient';
import { type BackendApiEnvelope, isEnvelopeSuccess } from './backendApi/types';

function catalogData<T>(response: BackendApiEnvelope<T>, path: string): T {
  if (!isEnvelopeSuccess(response) || response.data === undefined || response.data === null) {
    throw new BackendRequestError(response.message || '专家目录响应无效', { apiPath: path, data: response });
  }
  return response.data;
}

/** 发现页与模板选择器共用服务端语义；可见范围始终由认证上下文决定。 */
export async function listExperts(query: ExpertQuery, signal?: AbortSignal): Promise<ExpertPage> {
  const page = catalogData(
    await requestExpertPage({ ...query, keyword: query.keyword.trim() }, signal),
    EXPERT_ENDPOINT,
  );
  if (typeof page.total !== 'number' || !Array.isArray(page.items)) {
    throw new BackendRequestError('专家目录分页响应无效', { apiPath: EXPERT_ENDPOINT, data: page });
  }
  return page;
}

export async function listExpertCategories(signal?: AbortSignal): Promise<string[]> {
  return catalogData(await requestExpertCategories(signal), `${EXPERT_ENDPOINT}/categories`);
}

export async function getExpert(expertId: string, signal?: AbortSignal): Promise<ExpertDetail> {
  return catalogData(await requestExpertDetail(expertId, signal), `${EXPERT_ENDPOINT}/${encodeURIComponent(expertId)}`);
}

/**
 * Export an expert's configuration for preview.
 *
 * Read-only and side-effect free. The roster shows the result so the operator
 * sees what will be snapshotted before running, and the submit performs the same
 * export again — the preview and the submit read one implementation, so they
 * cannot disagree.
 *
 * Lives here rather than in the hook because the layering rule is
 * Component -> Hook -> Service -> API Controller; a hook importing the
 * controller directly is a guardrail failure (TC-G002).
 */
export async function exportExpertManifest(
  expertId: string,
  signal?: AbortSignal,
): Promise<{ document: string; warnings: string[] }> {
  const path = `${EXPERT_ENDPOINT}/${encodeURIComponent(expertId)}/config-manifest/export`;
  const data = catalogData(await requestExpertManifestExport(expertId, signal), path);
  return { document: data.document, warnings: data.warnings ?? [] };
}

export type { ExpertBotAccepted, ExpertBotCreationStatus } from '@/domain/expertMarket';

export async function createExpertBot(
  expertId: string,
  body: import('@/domain/botWorkshop').AvernetBotCreateRequest,
): Promise<ExpertBotAccepted> {
  const path = `${EXPERT_ENDPOINT}/${encodeURIComponent(expertId)}/bots`;
  return catalogData(
    await requestExpertBotCreation(expertId, body),
    path,
  );
}
export async function getExpertBotCreationStatus(botId: string): Promise<ExpertBotCreationStatus> {
  const path = `/openapi/v1/bots/${encodeURIComponent(botId)}/with-manifest/status`;
  return catalogData(await requestExpertBotCreationStatus(botId), path);
}


/** Service owns transport error interpretation; presentation consumes only the outcome category. */
export function classifyExpertSubmissionFailure(failure: unknown): 'rejected' | 'unknown' {
  return failure instanceof BackendRequestError && failure.status !== undefined && failure.status >= 400 && failure.status < 500
    ? 'rejected' : 'unknown';
}
