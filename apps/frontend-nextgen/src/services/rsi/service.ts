/** Bot RSI API through the shared authenticated Backend request client. */
import { backendRequest, type BackendRequestOptions } from '@/services/backendApi/httpClient';
import type { BackendApiEnvelope } from '@/services/backendApi/types';
import { useIdentityStore } from '@/stores/identityStore';
import type { RsiScope } from '@/types/rsi';

/** Browser entry visibility only; Backend authorizes each operation. */
export function isRsiEnabled(): boolean {
  const runtime = typeof window === 'undefined' ? undefined
    : (window as { AVERNET_RUNTIME_CONFIG?: { RSI_ENABLED?: unknown } }).AVERNET_RUNTIME_CONFIG;
  return runtime?.RSI_ENABLED === true;
}

export interface RsiBinding {
  id: string;
  strategy: string;
  evaluator?: string;
  trigger: Record<string, unknown>;
  parent: string;
  allowed_genes: string[];
  verification_profile: string;
  budget: { max_usd: number; max_wall_clock_s: number };
  params?: Record<string, unknown>;
  auto_promote_ceiling?: null;
}
export interface BindingDocument {
  state?: 'draft';
  bindings: RsiBinding[];
  etag: string;
}
export interface RsiReview {
  decision: 'approve' | 'reject'; reason: string; user_id: string; at: string;
  revision: string; expected_parent: string; authorization_id?: string;
}
export interface RsiRun {
  review?: RsiReview | null;
  evaluator?: string;
  scores?: { parent?: number; candidate?: number };
  id: string;
  binding_id: string;
  strategy: string;
  status: string;
  attempt: number;
  parent_revision: string;
  candidate_count: number;
  created_at: string;
  end_reason: string | null;
  summary: unknown;
  budget_used: Record<string, unknown>;
}
export interface RsiEvidence {
  jobs: { job_id: string; attempt: number; worker_id: string | null; lease_expires_at: string | null; open: number }[];
  events: { id: number; at: string; kind: string; authority: string; sandbox_id: string | null; details: unknown }[];
  next_cursor: number;
}
export interface RsiStrategy {
  id: string;
  version: string;
  enabled: boolean;
  conformance: string;
  needs: unknown;
  params_schema: unknown;
}
export const isRsiTerminal = (status: string) =>
  ['completed', 'failed', 'cancelled', 'budget_exhausted'].includes(status);

export const RSI_IDENTITY_MISSING = '当前会话未解析出用户身份（user_id），请刷新页面或重新登录后再试。';

async function request<T>(scope: RsiScope, path: string, options: BackendRequestOptions = {}): Promise<T> {
  // `user_id` 是后端这些路由的必填参数：缺失时服务端回 422 "Invalid request"，
  // 看起来像协议错误，实际是身份没带上来。这里优先用会话已解析出的 actorId。
  const actorId = scope.actorId || useIdentityStore.getState().currentIdentityId;
  if (!actorId) throw new Error(RSI_IDENTITY_MISSING);
  const params: Record<string, unknown> = { ...options.params, entity_id: scope.ownerId, user_id: actorId };
  const result = await backendRequest<BackendApiEnvelope<T>>(path, {
    ...options,
    injectUserId: false,
    retryOnTransient: false,
    params,
  });
  const code = Number(result.code);
  if (code < 200000 || code >= 300000 || !Number.isFinite(code) || result.data === undefined) {
    throw new Error(`RSI请求未确认（${result.request_id ?? '无追踪ID'}）`);
  }
  return result.data;
}
const base = (scope: RsiScope) => `/openapi/v1/bots/${encodeURIComponent(scope.botId)}/evolution`;
export const getRsiBindings = (scope: RsiScope) => request<BindingDocument>(scope, `${base(scope)}/bindings`);
export const putRsiBindings = (scope: RsiScope, document: BindingDocument) =>
  request<BindingDocument>(scope, `${base(scope)}/bindings`, {
    method: 'PUT',
    headers: { 'If-Match': JSON.stringify(document.etag) },
    data: { bindings: document.bindings },
  });
export const listRsiStrategies = (scope: RsiScope) =>
  request<{ strategies: RsiStrategy[] }>(scope, `${base(scope)}/strategies`);
export const listRsiEvaluators = (scope: RsiScope) =>
  request<{ evaluators: { id: string; version: string; gene: string }[] }>(scope, `${base(scope)}/evaluators`);
export const listRsiRuns = (scope: RsiScope) =>
  request<{ runs: RsiRun[]; total: number }>(scope, `${base(scope)}/runs`);
export const submitRsiRun = (
  scope: RsiScope,
  bindingId: string,
  key: string,
  params?: Record<string, unknown>,
) =>
  request<{ run: string }>(scope, `${base(scope)}/runs`, {
    method: 'POST',
    headers: { 'Idempotency-Key': key },
    data: params && Object.keys(params).length > 0 ? { binding_id: bindingId, params } : { binding_id: bindingId },
  });
export const cancelRsiRun = (scope: RsiScope, runId: string) =>
  request<{ run: RsiRun }>(scope, `${base(scope)}/runs/${encodeURIComponent(runId)}:cancel`, {
    method: 'POST',
    data: { reason: 'user requested cancellation' },
  });
export const reviewRsiCandidate = (scope: RsiScope, runId: string,
  data: Pick<RsiReview, 'decision' | 'reason' | 'revision' | 'expected_parent'>) =>
  request<{ review: RsiReview; promotion: Pick<GenomePromotion, 'id' | 'status' | 'apply_id'> | null }>(
    scope, `${base(scope)}/runs/${encodeURIComponent(runId)}/review`, { method: 'POST', data });
export const getRsiEvidence = (scope: RsiScope, runId: string) =>
  request<RsiEvidence>(scope, `${base(scope)}/runs/${encodeURIComponent(runId)}/evidence`);
export const getRsiCandidates = (scope: RsiScope, runId: string) =>
  request<{ candidates: RsiCandidate[] }>(scope, `${base(scope)}/runs/${encodeURIComponent(runId)}/candidates`);

export interface RsiRepoPatch {
  repo: string;
  base_sha: string;
  files_changed: string[];
  diff_sha256: string;
  unified_diff?: string;
  bundle_sha256?: string | null;
}
export interface RsiGateSummary {
  verdict: string;
  reasons: string[];
  used_stage2?: boolean;
}
export interface RsiStrategyOutput {
  summary?: { summary?: string; metrics?: Record<string, unknown> } | null;
  report_markdown?: string | null;
  repo_patches?: RsiRepoPatch[];
  gate?: RsiGateSummary | null;
}
export const getRsiStrategyOutput = async (
  scope: RsiScope,
  runId: string,
): Promise<RsiStrategyOutput | null> => {
  try {
    return await request<RsiStrategyOutput>(
      scope,
      `${base(scope)}/runs/${encodeURIComponent(runId)}/strategy-output`,
    );
  } catch {
    return null;
  }
};

export interface RsiCandidate {
  candidate_id: string;
  revision: string;
  verdict: string;
}
export interface GenomeBaseline {
  revision: string;
  created: boolean;
}
/** 基因组侧的显式冷启动建基线：只记录当前配置，不 apply；需要 ADMIN。 */
export const initializeGenomeBaseline = (scope: RsiScope) =>
  request<GenomeBaseline>(scope, `/openapi/v1/bots/${encodeURIComponent(scope.botId)}/genome/baseline:initialize`, {
    method: 'POST',
  });

/** Genome operations keep the same authenticated Bot scope as RSI; promotion is not RSI approval. */
export interface GenomeRef {
  name: string;
  revision: string;
  labels: string[];
}
export interface GenomeDrift {
  active: string;
  observed: string;
}
export interface GenomeDiff {
  revision: string;
  against: string;
  changes: { gene: string; kind: 'added' | 'removed' | 'modified'; diff: string | null }[];
  risk_tier: string;
  rewrite_flags: string[];
}
export interface GenomeCapture {
  id: string;
  status: 'draft' | 'candidate' | 'accepted' | 'rejected' | 'promoted' | 'archived';
  created: boolean;
}
export interface GenomePromotion {
  id: string;
  revision: string;
  from_revision: string | null;
  status: 'pending' | 'applying' | 'applied' | 'applied_partial' | 'apply_failed';
  apply_id: string | null;
  apply_detail: string;
  reason: string;
  created_at: string;
}
export const isGenomePromotionTerminal = (status: GenomePromotion['status']) =>
  ['applied', 'applied_partial', 'apply_failed'].includes(status);
const genomeBase = (scope: RsiScope) => `/openapi/v1/bots/${encodeURIComponent(scope.botId)}/genome`;
export const getGenomeRefs = (scope: RsiScope) => request<{ refs: GenomeRef[] }>(scope, `${genomeBase(scope)}/refs`);
export const getGenomeDrift = (scope: RsiScope) =>
  request<{ drift: GenomeDrift | null }>(scope, `${genomeBase(scope)}/drift`);
/** Capture records content only. It does not move active or make a candidate promotable. */
export const captureGenomeRevision = (scope: RsiScope) =>
  request<GenomeCapture>(scope, `${genomeBase(scope)}/revisions:capture`, { method: 'POST' });
export const getGenomeDiff = (scope: RsiScope, revision: string, against: string) =>
  request<GenomeDiff>(scope, `${genomeBase(scope)}/revisions/${encodeURIComponent(revision)}/diff`, {
    params: { against },
  });
export const promoteGenomeRevision = (
  scope: RsiScope,
  revision: string,
  expectedRevision: string,
  reason: string,
) =>
  request<GenomePromotion>(scope, `${genomeBase(scope)}/promotions`, {
    method: 'POST',
    data: { revision, expected_revision: expectedRevision, reason },
  });
export const getGenomePromotion = (scope: RsiScope, id: string) =>
  request<GenomePromotion>(scope, `${genomeBase(scope)}/promotions/${encodeURIComponent(id)}`);
export const listGenomePromotions = (scope: RsiScope) =>
  request<{ items: GenomePromotion[]; total: number }>(scope, `${genomeBase(scope)}/promotions`, {
    params: { page_no: 1, page_size: 20 },
  });
