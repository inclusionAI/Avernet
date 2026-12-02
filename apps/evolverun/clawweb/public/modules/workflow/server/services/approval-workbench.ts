import { Buffer } from 'node:buffer'
import { createHash } from 'node:crypto'
import { sanitizeApprovalInputJson } from '@avernet/clawweb-shared/server/approval-input'
import type { ApprovalCardRow } from '../repositories/approval-card-repository.js'

export type ApprovalWorkbenchRole = 'approver' | 'notifier'
type DecisionStatus = 'pending' | 'approved' | 'rejected'
/** Optional only at the compatibility boundary with older stores. NULL means unknown, not empty. */
export type ApprovalWorkbenchInputs = {
  approver_names?: string | null; notification_ids?: string | null; notification_names?: string | null;
  params_json?: string | null; input_json?: string | null; input_snapshot_at?: number | null;
}
/** Person-centric approval-card search. The host supplies a verified principal. */
export type ApprovalWorkbenchCard = ApprovalWorkbenchInputs & {
  id: number; flow_id: string; node_id: string; workflow_id: string; workflow_title: string | null;
  message: string | null; approver_ids: string; approved_by: string | null; rejected_by: string | null;
  status: string; delivery_mode: string; created_at: number; run_status?: string | null; is_latest?: number;
}
export type ApprovalWorkbenchDetail = ApprovalCardRow & ApprovalWorkbenchInputs
export type ApprovalPrincipal = { userId: string; isAdmin: boolean }
export type ApprovalWorkbenchCandidate = {
  empId?: string; role?: ApprovalWorkbenchRole; inputKeyword?: string; workflowId?: string; flowId?: string;
  createdFrom?: number; createdTo?: number; status?: string;
}
export type ApprovalWorkbenchStore = {
  scan(before: { createdAt: number; id: number } | null, limit: number, candidate: ApprovalWorkbenchCandidate): Promise<ApprovalWorkbenchCard[]>
  findById?(id: number): Promise<ApprovalCardRow | null>
  /** Explicit stored-input projection; legacy repository reads intentionally do not include inputs. */
  findWorkbenchById?(id: number): Promise<ApprovalWorkbenchDetail | null>
  findRunStatus?(flowId: string): Promise<string | null>
  findLatestCardId?(flowId: string, nodeId: string): Promise<number | null>
  resolveActive?(id: number, actorId: string, action: 'approve' | 'reject', comment?: string): Promise<import('../repositories/approval-card-repository.js').ApprovalActionResult>
}
export type ApprovalWorkbenchFilters = {
  empId?: string; scope?: 'all'; role?: ApprovalWorkbenchRole; inputKeyword?: string; workflowId?: string; flowId?: string;
  personalStatus?: 'pending' | 'handled' | 'approved' | 'rejected';
  status?: DecisionStatus;
  createdFrom?: number; createdTo?: number; limit?: number; cursor?: string;
  /** 1-based filtered-result interval; its width is a maximum count, also subject to the byte cap. */
  start?: number; end?: number;
}
export type ApprovalWorkbenchItem = {
  cardId: number; flowId: string; nodeId: string; workflowId: string; workflowTitle: string | null; message: string | null;
  approverIds: string[]; approverNames: string[]; notificationIds: string[] | null; notificationNames: string[] | null;
  paramsJson: string | null; inputJson: string | null; inputSnapshotAt: number | null;
  status: string; taskStatus: DecisionStatus; personalStatus: DecisionStatus | null; canAct: boolean;
  matchedApprovers?: Array<{empId:string;personalStatus:DecisionStatus}>;
  actionability: 'available' | 'unknown' | 'none'; createdAt: number;
}
export class ApprovalWorkbenchError extends Error {
  constructor(public readonly code: 'FORBIDDEN' | 'INVALID_ARGUMENT', message: string) { super(message) }
}
export function activeApprovalRun(status: string | null | undefined): boolean { return status != null && ['running','pending','waiting','blocked'].includes(status) }
const terminalRun = (status: string | null | undefined) => status != null && ['cancelled','canceled','failed','succeeded','completed','aborted'].includes(status)
export const normalizeApprovalEmployee = (id: string) => id.trim().replace(/^0+/, '') || '0'
const list = (value: string | null | undefined) => (value ?? '').split(',').map(id => id.trim()).filter(Boolean)
// Names are positional metadata: retain empty slots instead of shifting later names.
const names = (value: string | null | undefined) => value?.trim() ? value.split(',').map(name => name.trim()) : []
function includes(ids: string[], id: string) { return ids.some(value => normalizeApprovalEmployee(value) === normalizeApprovalEmployee(id)) }
function decision(row: ApprovalWorkbenchCard, person: string): DecisionStatus | null {
  const approved = includes(list(row.approved_by), person), rejected = includes(list(row.rejected_by), person)
  if (approved && rejected) return null // inconsistent history is not actionable
  return approved ? 'approved' : rejected ? 'rejected' : row.status === 'pending' ? 'pending' : null
}
function matchesStatus(status: DecisionStatus, filter: ApprovalWorkbenchFilters['personalStatus']) {
  return !filter || (filter === 'handled' ? status !== 'pending' : status === filter)
}

/** Reuse the existing verified approver/admin boundary; names never authorize. */
export function visibleApprovalInputs(row: ApprovalWorkbenchInputs & {approver_ids: string}, principal: ApprovalPrincipal) {
  const allowed = principal.isAdmin || includes(list(row.approver_ids), principal.userId);
  return {
    paramsJson: allowed ? sanitizeApprovalInputJson(row.params_json) : null,
    inputJson: allowed ? sanitizeApprovalInputJson(row.input_json) : null,
  };
}

// Two rows × two MEDIUMTEXT fields: at most ~64 MiB of raw UTF-8 input per
// production scan, before JS string/JSON overhead. Keep full fields, never truncate.
// This is only the scan bound; retained visible inputs have a separate page cap.
const SCAN_BATCH_SIZE = 2
const PAGE_INPUT_BYTE_BUDGET = 32 * 1024 * 1024

/** Filter BEFORE pagination, scanning ordered DB chunks instead of dropping matches past a page. */
export async function searchApprovalWorkbench(store: ApprovalWorkbenchStore, principal: ApprovalPrincipal, filters: ApprovalWorkbenchFilters) {
  const actor = principal.userId.trim(), all = filters.scope === 'all', role = filters.role ?? 'approver'
  const target = all ? undefined : (filters.empId ?? actor).trim()
  if (!actor || (!all && !target)) throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '审批人工号不能为空')
  if (role !== 'approver' && role !== 'notifier') throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '无效查询角色')
  if (filters.inputKeyword != null && (typeof filters.inputKeyword !== 'string' || filters.inputKeyword.length > 256)) throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '无效输入关键字')
  // Preserve whitespace and metacharacters: this is a literal substring, not a search expression.
  const inputKeyword = (filters.inputKeyword ?? '').toLowerCase()
  if (all && !principal.isAdmin) throw new ApprovalWorkbenchError('FORBIDDEN', '仅管理员可以查询所有人的审批')
  if (all && filters.empId != null) throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '所有人范围不能同时指定审批人工号')
  if (target && normalizeApprovalEmployee(actor) !== normalizeApprovalEmployee(target) && !principal.isAdmin) throw new ApprovalWorkbenchError('FORBIDDEN', '仅管理员可以查询其他人的审批')
  const hasRange = filters.start != null || filters.end != null
  if (hasRange && (filters.cursor || filters.limit != null || filters.start == null || filters.end == null ||
      !Number.isInteger(filters.start) || !Number.isInteger(filters.end) || filters.start < 1 || filters.end < filters.start || filters.end > 10000 || filters.end - filters.start + 1 > 100)) {
    throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '结果范围无效')
  }
  const limit = hasRange ? filters.end! - filters.start! + 1 : (filters.limit ?? 20)
  let skip = hasRange ? filters.start! - 1 : 0
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '每页数量必须在 1 至 100 之间')
  if (filters.createdFrom != null && filters.createdTo != null && filters.createdFrom >= filters.createdTo) throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '创建时间范围无效')
  const queryKey = createHash('sha256').update(JSON.stringify([
    normalizeApprovalEmployee(actor), all ? {scope:'all'} : normalizeApprovalEmployee(target!), role, inputKeyword,
    filters.workflowId ?? null, filters.flowId ?? null, filters.personalStatus ?? null, filters.status ?? null,
    filters.createdFrom ?? null, filters.createdTo ?? null,
  ])).digest('hex')
  let before: { createdAt: number; id: number } | null = null
  if (filters.cursor) {
    try {
      const decoded = JSON.parse(Buffer.from(filters.cursor, 'base64url').toString('utf8')) as {id:number;createdAt:number;key:string}
      if (!decoded || decoded.key !== queryKey || !Number.isSafeInteger(decoded.id) || decoded.id <= 0 || !Number.isFinite(decoded.createdAt)) throw new Error('invalid cursor')
      before = { id: decoded.id, createdAt: decoded.createdAt }
    } catch { throw new ApprovalWorkbenchError('INVALID_ARGUMENT', '分页参数无效') }
  }
  const items: ApprovalWorkbenchItem[] = []
  let pageInputBytes = 0
  let more = false, last: { createdAt: number; id: number } | null = null
  while (true) {
    const batch = await store.scan(before, SCAN_BATCH_SIZE, { empId: target ? normalizeApprovalEmployee(target) : undefined, role, inputKeyword,
      workflowId: filters.workflowId, flowId: filters.flowId, createdFrom: filters.createdFrom, createdTo: filters.createdTo, status: filters.status })
    if (!batch.length) break
    for (const row of batch) {
      before = { createdAt: Number(row.created_at), id: Number(row.id) }
      if (!['pending','approved','rejected'].includes(row.status)) continue
      if ((filters.status && row.status !== filters.status) || row.delivery_mode !== 'card-web' || (filters.workflowId && row.workflow_id !== filters.workflowId) || (filters.flowId && row.flow_id !== filters.flowId)) continue
      if (filters.createdFrom != null && Number(row.created_at) < filters.createdFrom) continue
      if (filters.createdTo != null && Number(row.created_at) >= filters.createdTo) continue
      const approverIds = list(row.approver_ids), notificationIds = row.notification_ids == null ? null : list(row.notification_ids)
      const roleIds = role === 'notifier' ? notificationIds ?? [] : approverIds
      // DB substring candidates are deliberately broad. Membership must be exact after normalization.
      if (all ? !roleIds.length : !target || !includes(roleIds, target)) continue
      // Role lookup never delegates the target's input permission to the actor.
      // Notification-only users may see card metadata, not launch inputs.
      const {paramsJson, inputJson} = visibleApprovalInputs(row, principal);
      if (inputKeyword && ![paramsJson, inputJson].some(value => value?.toLowerCase().includes(inputKeyword))) continue
      const matchedApprovers: NonNullable<ApprovalWorkbenchItem['matchedApprovers']> = []
      const seen = new Set<string>()
      const candidates = all || role === 'notifier' ? approverIds : [target!]
      for (const person of candidates) {
        const key = normalizeApprovalEmployee(person)
        if (seen.has(key)) continue
        seen.add(key)
        const personalStatus = decision(row, person)
        if (!personalStatus || (personalStatus === 'pending' && (terminalRun(row.run_status) || row.is_latest === 0))) continue
        if (role === 'approver' && !matchesStatus(personalStatus, filters.personalStatus)) continue
        matchedApprovers.push({empId: approverIds.find(id => normalizeApprovalEmployee(id) === key)!, personalStatus})
      }
      const taskStatus = row.status as DecisionStatus
      if (role === 'approver') {
        if (!matchedApprovers.length) continue
      } else {
        if (!matchesStatus(taskStatus, filters.personalStatus)) continue
        // Unlike historical approver results, notification pending is only a confirmed current task.
        if (taskStatus === 'pending' && (!activeApprovalRun(row.run_status) || row.is_latest !== 1)) continue
      }
      // A notification does not count as a personal vote, including on a terminal card.
      const personalStatus = all ? null : includes(approverIds, target!) ? decision(row, target!) : null
      const actorPending = includes(approverIds, actor) && decision(row, actor) === 'pending' && row.status === 'pending'
      const canAct = actorPending && activeApprovalRun(row.run_status) && row.is_latest === 1
      const hasPendingApprover = matchedApprovers.some(person => person.personalStatus === 'pending')
      // Keep the legacy target-state hint; only canAct represents the authenticated actor's authority.
      const pendingHint = role === 'approver' ? hasPendingApprover : actorPending
      if (skip > 0) { skip--; continue }
      if (items.length === limit) { more = true; break }
      // Charge only authorized, sanitized, matching inputs that will be returned.
      // Two legal MEDIUMTEXT fields fit below 32 MiB; never truncate a card or
      // return an empty byte-limited page. Keep last at the last RETURNED row,
      // not this overflow row, so the cursor neither drops nor repeats a match.
      const inputBytes = Buffer.byteLength(paramsJson ?? '', 'utf8') + Buffer.byteLength(inputJson ?? '', 'utf8')
      if (items.length > 0 && pageInputBytes + inputBytes > PAGE_INPUT_BYTE_BUDGET) { more = true; break }
      pageInputBytes += inputBytes
      items.push({ cardId: row.id, flowId: row.flow_id, nodeId: row.node_id, workflowId: row.workflow_id,
        workflowTitle: row.workflow_title, message: row.message, approverIds, approverNames:names(row.approver_names), notificationIds,
        notificationNames:row.notification_names == null ? null : names(row.notification_names),
        paramsJson, inputJson, inputSnapshotAt:row.input_snapshot_at == null ? null : Number(row.input_snapshot_at),
        status:row.status, taskStatus, personalStatus, canAct, ...(all ? {matchedApprovers} : {}),
        actionability:!pendingHint ? 'none' : activeApprovalRun(row.run_status) && row.is_latest === 1 ? 'available' : 'unknown', createdAt:Number(row.created_at) })
      last = before
    }
    if (more || batch.length < SCAN_BATCH_SIZE) break
  }
  return { role, items, nextCursor: more && last ? Buffer.from(JSON.stringify({ ...last, key: queryKey })).toString('base64url') : null }
}
