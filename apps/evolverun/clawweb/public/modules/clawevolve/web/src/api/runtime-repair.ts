import { fetchJson } from './client'

type Goal = { effect: 'recovered' | 'not_recovered' | 'unknown'; evidence_ids: string[] }

export type RepairPlan = {
  digest: string
  approvedAt: number | null
  summary: string
  basis: string
  scope: string
  verification: string
  actions: Array<{
    actionId: string
    summary: string
    risk: string
    rollback?: string | null
    verification: string
    command?: string
    operation?: unknown
    engineOperation?: unknown
  }>
  owner_cooperation: Array<{ request: string; basis: string }>
}

export type RuntimeRepairTask = {
  taskId: string
  canOperate: boolean
  sessionUrl?: string
  status: 'running' | 'waiting_owner' | 'waiting_effect' | 'completed' | 'failed' | 'canceled'
  phase: 'assess' | 'observe' | 'plan' | 'apply' | 'verify'
  request: {
    description: string
    event_id: string
    target: { entity_id: string; bot_id: string; env: string }
    session_key?: string
  }
  ownerRequest?: { requestId: string; status: 'pending' | 'confirmed' | 'expired'; summary: string; instructions: string }
  plan: RepairPlan | null
  final_summary?: string
  judgment: { summary: string; goals?: Partial<Record<'session' | 'runtime', Goal>> } | null
  evidence: Array<{ evidence_id: string; source: string; location: string; excerpt: string; tool_call_id: string }>
  timeline: Array<{
    event_id: string
    at_ms: number
    kind: string
    summary: string
    payload: {
      feedback?: string
      handoff?: { reason?: string; instructions: string }
      evidence_id?: string
      tool_name?: string
      status?: string
    }
  }>
}

const taskPath = (id: string) => `/api/insight/v1/repairs/${encodeURIComponent(id)}`
const post = (id: string, action: string, body: object) =>
  fetchJson(`${taskPath(id)}/${action}`, { method: 'POST', body: JSON.stringify(body) })

export const runtimeRepairApi = {
  detail: (id: string, signal: AbortSignal) => fetchJson<RuntimeRepairTask>(taskPath(id), { signal }),
  toolCall: (id: string, callId: string) =>
    fetchJson<unknown>(`${taskPath(id)}/tool-calls/${encodeURIComponent(callId)}`),
  decide: (id: string, digest: string, approved: boolean, cooperationDone: boolean, feedback: string) =>
    post(id, 'decision', { plan_digest: digest, approved, cooperation_done: cooperationDone, feedback }),
  confirmPermission: (id: string, requestId: string, feedback: string) =>
    post(id, `owner-requests/${encodeURIComponent(requestId)}/confirm`, { feedback }),
  annotate: (id: string, correct: boolean, reason: string) =>
    post(id, 'annotations', { layer: 'effect', correct, reason, evidence_ids: [] }),
  terminate: (id: string) => post(id, 'terminate', { reason: '用户手动停止任务' }),
}
