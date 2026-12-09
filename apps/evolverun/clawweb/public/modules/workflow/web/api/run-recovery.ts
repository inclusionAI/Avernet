import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { RecoveryBatch, RecoveryCapabilities, RecoveryExecutableScope, RecoveryItem, RecoveryPreview, RecoveryReadOnlyPreview, RecoveryScope } from '../types/run-recovery'
import { parseDirectPreview, parseDirectResult } from './run-recovery-direct-protocol'

export type RetryNodeRequest = { nodeId: string; expectedEpoch: number; requestId?: string; retryDelivery?: 'new-session-message' }
export type RetryRequestStatus = 'queued' | 'admitted' | 'not_admitted' | 'expired'

const path = (workflowId: string) => `/api/workflows/${encodeURIComponent(workflowId)}/run-recoveries`
const batchPath = (workflowId: string, batchId: string) => `${path(workflowId)}/batches/${encodeURIComponent(batchId)}`

function get<T>(url: string, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(15_000)
  return fetchJson<T>(url, { signal: signal ? AbortSignal.any([signal, timeout]) : timeout, credentials: 'include' })
}

function post<T>(url: string, data: object, { signal, redirect }: Pick<RequestInit, 'signal' | 'redirect'> = {}) {
  const timeout = AbortSignal.timeout(30_000)
  return fetchJson<T>(url, {
    method: 'POST', body: JSON.stringify(data), headers: { 'x-run-recovery-csrf': '1' },
    credentials: 'include', signal: signal ? AbortSignal.any([signal, timeout]) : timeout, ...(redirect && { redirect }),
  })
}

export const directPagingUnavailable = '该服务版本暂不支持分批发送。请刷新页面后重试，或先缩小失败完成时间范围。'

export const runRecoveryApi = {
  capabilities: (workflowId: string, signal?: AbortSignal) => get<RecoveryCapabilities>(`${path(workflowId)}/capabilities`, signal),
  preview: (workflowId: string, scope: RecoveryExecutableScope) => post<RecoveryPreview>(`${path(workflowId)}/preview`, scope),
  previewDirect: async (workflowId: string, { mode, from, to }: RecoveryScope, signal: AbortSignal, retryInNewSession = false) => {
    const freshRetry = mode === 'retry' && retryInNewSession
    const scope = { mode, from, to, maxRounds: 1, intervalSeconds: 60,
      ...(freshRetry && { retryDelivery: 'new-session-message' }),
    }
    try {
      return parseDirectPreview(await post<unknown>(`${path(workflowId)}/preview`, { ...scope, paging: true }, { signal }))
    } catch (error) {
      // Old hosts reject the new field before doing anything. Retry only this read-only preview.
      if (freshRetry || signal.aborted || recoveryErrorStatus(error) !== 400 || recoveryErrorCode(error) !== 'INVALID_RECOVERY_SCOPE') throw error
      const result = await post<unknown>(`${path(workflowId)}/preview`, scope, { signal })
      if (result && typeof result === 'object' && 'hasMore' in result && result.hasMore === true
        && 'snapshot' in result && result.snapshot === null) throw new Error(directPagingUnavailable)
      return parseDirectPreview(result, true)
    }
  },
  nextDirectPage: async (workflowId: string, continuation: string, signal: AbortSignal) =>
    parseDirectPreview(await post<unknown>(`${path(workflowId)}/preview`, { continuation }, { signal })),
  // A 307/308 must not cause Fetch to replay a message delivery outside the dialog's send loop.
  sendDirect: async (workflowId: string, snapshot: string, item: RecoveryItem, signal: AbortSignal) =>
    parseDirectResult(await post<unknown>(`${path(workflowId)}/send`, { snapshot, flowId: item.flowId }, { signal, redirect: 'error' }), item),
  previewReadOnly: async (workflowId: string, { mode, from, to, maxRounds, intervalSeconds }: RecoveryScope) => {
    const query = new URLSearchParams({ mode, from, to, maxRounds: String(maxRounds), intervalSeconds: String(intervalSeconds) })
    const result = await get<RecoveryReadOnlyPreview>(`${path(workflowId)}/preview?${query}`)
    if (result?.previewOnly !== true || !Array.isArray(result.items)) throw new Error('Unexpected read-only recovery preview')
    return result
  },
  create: (workflowId: string, previewId: string) => post<RecoveryBatch>(`${path(workflowId)}/batches`, { previewId }),
  latest: (workflowId: string, signal?: AbortSignal) => get<RecoveryBatch | null>(`${path(workflowId)}/batches/latest`, signal),
  batch: (workflowId: string, batchId: string, signal?: AbortSignal) => get<RecoveryBatch>(batchPath(workflowId, batchId), signal),
  stop: (workflowId: string, batchId: string) => post<RecoveryBatch>(`${batchPath(workflowId, batchId)}/stop`, {}),
  rerun: (flowId: string) => postRecoveryAction(flowId, 'rerun'),
  retryNode: (flowId: string, body: RetryNodeRequest) => postRecoveryAction(flowId, 'retry', body),
  retryStatus: async (flowId: string, requestId: string, signal?: AbortSignal): Promise<RetryRequestStatus> => {
    const result = await get<{ flowId?: unknown; requestId?: unknown; status?: unknown } | null>(
      `/api/runs/${encodeURIComponent(flowId)}/retry/${encodeURIComponent(requestId)}`, signal)
    if (result?.flowId !== flowId || result.requestId !== requestId || (result.status !== 'queued' && result.status !== 'admitted'
      && result.status !== 'not_admitted' && result.status !== 'expired')) throw new Error('Unconfirmed run retry status')
    return result.status
  },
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
    ok?: unknown; outcome?: unknown; flowId?: unknown; nodeId?: unknown; messageId?: unknown; newFlowId?: unknown; requestId?: unknown;
  } | null>(`/api/runs/${encodeURIComponent(flowId)}/${action}`, body ?? {}, { redirect: 'error' })
  const outcome = receipt?.outcome
  if (body?.requestId !== undefined) {
    if (receipt?.ok !== true || outcome !== 'queued' || receipt.flowId !== flowId
      || receipt.nodeId !== body.nodeId || receipt.requestId !== body.requestId) throw new Error('Unconfirmed run retry receipt')
    return { ok: true as const, outcome, requestId: body.requestId, newFlowId: null }
  }
  // Only older rerun endpoints put the message receipt in newFlowId. Neither field proves a Run exists.
  const messageId = receipt?.messageId ?? (action === 'rerun' && outcome !== 'sent' ? receipt?.newFlowId : undefined)
  if (receipt?.ok !== true || typeof messageId !== 'string' || !messageId.trim() ||
    (body?.retryDelivery === 'new-session-message' && (outcome !== 'sent' || receipt.flowId !== flowId || receipt.nodeId !== body.nodeId)) ||
    (outcome !== undefined && outcome !== 'accepted' && outcome !== 'sent') ||
    (receipt.flowId !== undefined && receipt.flowId !== flowId) ||
    (body && receipt.nodeId !== undefined && receipt.nodeId !== body.nodeId)) {
    throw new Error('Unconfirmed run recovery receipt')
  }
  return { ok: true as const, outcome: outcome === 'sent' ? 'sent' as const : 'accepted' as const, messageId, newFlowId: null }
}

// Require a known, structured rejection before telling the operator the command was not accepted.
// A generic HTTP error (even a 4xx), unreadable receipt, or transport failure is inconclusive.
const singleActionRejectionStatuses = {
  RECOVERY_CSRF_REJECTED: 403, RECOVERY_ORIGIN_REJECTED: 403,
  unauthorized: 401, forbidden: 403, bad_request: 400, not_found: 404,
  not_eligible: 409, bot_run_unverified: 409, original_session_unavailable: 409, invalid_source: 422, unavailable: 503, target_unavailable: 503,
  retry_protocol_unavailable: 503, dispatch_rejected: 502,
} as const

type SingleActionRejection = keyof typeof singleActionRejectionStatuses

export function singleActionRejection(error: unknown): SingleActionRejection | undefined {
  const code = recoveryErrorCode(error)
  if (typeof code !== 'string' || !Object.hasOwn(singleActionRejectionStatuses, code)) return undefined
  const rejection = code as SingleActionRejection
  return recoveryErrorStatus(error) === singleActionRejectionStatuses[rejection] ? rejection : undefined
}
