import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { RecoveryBatch, RecoveryCapabilities, RecoveryExecutableScope, RecoveryItem, RecoveryPreview, RecoveryReadOnlyPreview, RecoveryScope, SingleRunRecoveryCapabilities, SingleRunRecoveryDecision, SingleRunRecoveryReason, SingleRunRetryDecision } from '../types/run-recovery'

export type RetryNodeRequest = { nodeId: string; expectedEpoch: number }

const path = (workflowId: string) => `/api/workflows/${encodeURIComponent(workflowId)}/run-recoveries`
const batchPath = (workflowId: string, batchId: string) => `${path(workflowId)}/batches/${encodeURIComponent(batchId)}`
export const recoveryPreviewIdPattern = /^[a-f0-9-]{36}$/

function get<T>(url: string, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(15_000)
  return fetchJson<T>(url, {
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout, credentials: 'include', redirect: 'error',
  })
}

const capabilityReasons: Record<SingleRunRecoveryReason, true> = {
  forbidden: true, unavailable: true, launch_unverified: true, invalid_source: true,
  not_eligible: true, target_unavailable: true, retry_protocol_unavailable: true,
}

function parseDecision(value: unknown): SingleRunRecoveryDecision {
  if (value && typeof value === 'object' && 'allowed' in value) {
    if (value.allowed === true && !('reason' in value)) return { allowed: true }
    if (value.allowed === false && 'reason' in value && typeof value.reason === 'string' &&
      Object.hasOwn(capabilityReasons, value.reason)) {
      return { allowed: false, reason: value.reason as SingleRunRecoveryReason }
    }
  }
  throw new Error('Invalid single-run recovery decision')
}

function parseRetryDecision(value: unknown): SingleRunRetryDecision {
  const decision = parseDecision(value)
  if (decision.allowed === false) return decision
  if (typeof value === 'object' && value && 'failedNodeIds' in value && Array.isArray(value.failedNodeIds) &&
    value.failedNodeIds.length > 0 && value.failedNodeIds.every(id => typeof id === 'string' && id.trim()) &&
    new Set(value.failedNodeIds).size === value.failedNodeIds.length && 'expectedEpoch' in value &&
    typeof value.expectedEpoch === 'number' && Number.isSafeInteger(value.expectedEpoch) &&
    value.expectedEpoch >= 0 && value.expectedEpoch < Number.MAX_SAFE_INTEGER) {
    return { allowed: true, failedNodeIds: value.failedNodeIds, expectedEpoch: value.expectedEpoch }
  }
  throw new Error('Invalid single-run retry confirmation scope')
}

async function singleRunCapabilities(flowId: string, signal?: AbortSignal): Promise<SingleRunRecoveryCapabilities> {
  const timeout = AbortSignal.timeout(15_000)
  const response = await fetch(`/api/runs/${encodeURIComponent(flowId)}/recovery-capabilities`, {
    method: 'GET', credentials: 'include', cache: 'no-store', redirect: 'error',
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  })
  if (response.status !== 200) throw Object.assign(new Error('Single-run recovery capabilities unavailable'), { status: response.status })
  const value: unknown = await response.json()
  if (!value || typeof value !== 'object' || !('flowId' in value) || value.flowId !== flowId ||
    !('rerun' in value) || !('retry' in value)) {
    throw new Error('Invalid single-run recovery capabilities')
  }
  return { flowId, rerun: parseDecision(value.rerun), retry: parseRetryDecision(value.retry) }
}

function post<T>(url: string, data: object) {
  return fetchJson<T>(url, {
    method: 'POST', body: JSON.stringify(data), headers: { 'x-run-recovery-csrf': '1' },
    credentials: 'include', signal: AbortSignal.timeout(30_000),
  })
}

async function batchCapabilities(workflowId: string, signal?: AbortSignal): Promise<RecoveryCapabilities> {
  const value = await get<Partial<RecoveryCapabilities> | null>(`${path(workflowId)}/capabilities`, signal)
  if (typeof value?.allowed !== 'boolean' ||
    (['previewOnly', 'singleRoundOnly', 'entireRange'] as const).some(key => key in value && value[key] !== true)) {
    throw new Error('Invalid batch recovery capabilities')
  }
  return { ...value, allowed: value.allowed }
}

function displayablePreviewItem(value: unknown) {
  if (!value || typeof value !== 'object') return false
  const item = value as Partial<RecoveryItem>
  return typeof item.flowId === 'string' && item.flowId.trim() !== '' &&
    typeof item.completedAt === 'number' && Number.isFinite(item.completedAt) &&
    (item.nodeId === null || typeof item.nodeId === 'string') && (item.detail === null || typeof item.detail === 'string')
}

async function executablePreview(workflowId: string, scope: RecoveryExecutableScope): Promise<RecoveryPreview> {
  const value = await post<Partial<RecoveryPreview> | null>(`${path(workflowId)}/preview`, scope)
  if (!value || typeof value !== 'object' || 'previewOnly' in value || typeof value.previewId !== 'string' || !recoveryPreviewIdPattern.test(value.previewId) ||
    typeof value.expiresAt !== 'number' || !Number.isFinite(value.expiresAt) || !Array.isArray(value.items) ||
    !value.items.every(item => displayablePreviewItem(item) && (item.status === 'ready' || item.status === 'skipped')) ||
    (scope.executionScope === 'range' ? typeof value.range?.hasMore !== 'boolean' : 'range' in value)) {
    throw new Error('Invalid executable recovery preview')
  }
  return { ...value, previewId: value.previewId, expiresAt: value.expiresAt, items: value.items }
}

export const runRecoveryApi = {
  singleRunCapabilities,
  capabilities: batchCapabilities,
  preview: executablePreview,
  previewReadOnly: async (workflowId: string, { mode, from, to, maxRounds, intervalSeconds }: RecoveryScope) => {
    const query = new URLSearchParams({ mode, from, to, maxRounds: String(maxRounds), intervalSeconds: String(intervalSeconds) })
    const result = await get<RecoveryReadOnlyPreview>(`${path(workflowId)}/preview?${query}`)
    if (result?.previewOnly !== true || !Array.isArray(result.items) || !result.items.every(displayablePreviewItem)) {
      throw new Error('Unexpected read-only recovery preview')
    }
    return result
  },
  create: (workflowId: string, previewId: string) => post<RecoveryBatch>(`${path(workflowId)}/batches`, { previewId }),
  latest: (workflowId: string, signal?: AbortSignal) => get<RecoveryBatch | null>(`${path(workflowId)}/batches/latest`, signal),
  batch: (workflowId: string, batchId: string, signal?: AbortSignal) => get<RecoveryBatch>(batchPath(workflowId, batchId), signal),
  stop: (workflowId: string, batchId: string) => post<RecoveryBatch>(`${batchPath(workflowId, batchId)}/stop`, {}),
  rerun: (flowId: string) => postRecoveryAction(flowId, 'rerun'),
  retryNode: (flowId: string, body: RetryNodeRequest) => postRecoveryAction(flowId, 'retry', body),
}

export function recoveryErrorStatus(error: unknown) {
  return error && typeof error === 'object' && 'status' in error ? error.status : undefined
}

export function recoveryErrorCode(error: unknown): unknown {
  if (!error || typeof error !== 'object' || !('body' in error) || typeof error.body !== 'string') return undefined
  try {
    const data = JSON.parse(error.body)
    return data?.code ?? data?.error
  } catch { return undefined }
}

export function recoveryRequestBlocked(error: unknown) {
  const code = recoveryErrorCode(error)
  return code === 'RECOVERY_CSRF_REJECTED' || code === 'RECOVERY_ORIGIN_REJECTED'
}

export function recoveryAccessDenied(error: unknown) {
  const status = recoveryErrorStatus(error)
  return status === 401 || (status === 403 && !recoveryRequestBlocked(error))
}

async function postRecoveryAction(flowId: string, ...[action, body]: ['rerun'] | ['retry', RetryNodeRequest]) {
  const receipt = await post<{
    ok?: unknown; flowId?: unknown; nodeId?: unknown; messageId?: unknown; newFlowId?: unknown;
  } | null>(`/api/runs/${encodeURIComponent(flowId)}/${action}`, body ?? {})
  // Older rerun endpoints put the message receipt in newFlowId. Neither field proves a Run exists.
  const messageId = receipt?.messageId ?? (action === 'rerun' ? receipt?.newFlowId : undefined)
  if (receipt?.ok !== true || typeof messageId !== 'string' || !messageId.trim() ||
    (receipt.flowId !== undefined && receipt.flowId !== flowId) ||
    (body && receipt.nodeId !== undefined && receipt.nodeId !== body.nodeId)) {
    throw new Error('Unconfirmed run recovery receipt')
  }
  return { ok: true as const, messageId, newFlowId: null }
}

// Require a known, structured rejection before telling the operator the command was not accepted.
// A generic HTTP error (even a 4xx), unreadable receipt, or transport failure is inconclusive.
const singleActionRejectionStatuses = {
  RECOVERY_CSRF_REJECTED: 403, RECOVERY_ORIGIN_REJECTED: 403,
  unauthorized: 401, forbidden: 403, bad_request: 400, not_found: 404,
  not_eligible: 409, invalid_source: 422, unavailable: 503, target_unavailable: 503,
  retry_protocol_unavailable: 503, dispatch_rejected: 502,
} as const

type SingleActionRejection = keyof typeof singleActionRejectionStatuses

export function singleActionRejection(error: unknown): SingleActionRejection | undefined {
  const code = recoveryErrorCode(error)
  if (typeof code !== 'string' || !Object.hasOwn(singleActionRejectionStatuses, code)) return undefined
  const rejection = code as SingleActionRejection
  return recoveryErrorStatus(error) === singleActionRejectionStatuses[rejection] ? rejection : undefined
}
