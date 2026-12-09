import type { RecoveryDirectPreview, RecoveryItem } from '../types/run-recovery'

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function isText(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

function isDirectItem(value: unknown): value is RecoveryItem {
  return isRecord(value) && isText(value.flowId) && Number.isFinite(value.completedAt)
    && (value.nodeId === null || isText(value.nodeId))
    && typeof value.status === 'string' && (value.detail === null || typeof value.detail === 'string')
    && (value.round === 0 || value.round === 1) && value.newFlowId === null
}

export function parseDirectPreview(value: unknown, allowLegacy = false): RecoveryDirectPreview {
  const invalid = () => new Error('Unexpected direct recovery preview')
  if (!isRecord(value)) throw invalid()
  const { items, snapshot, hasMore, continuation, expiresAt } = value
  const cursor = isText(continuation) ? continuation : null
  if (!Array.isArray(items) || items.length > 200 || !items.every(isDirectItem)
    || typeof hasMore !== 'boolean' || (hasMore ? !cursor || cursor.length > 4096 || items.length === 0
      : continuation !== null && !(allowLegacy && continuation === undefined))
    || typeof expiresAt !== 'number' || !Number.isSafeInteger(expiresAt)
    || items.some(item => item.status !== 'ready' && item.status !== 'skipped')
    || new Set(items.map(item => item.flowId)).size !== items.length) throw invalid()

  const ready = items.filter(item => item.status === 'ready')
  if (!isRecord(snapshot) || Object.keys(snapshot).length !== ready.length) throw invalid()
  const tickets: Record<string, string> = Object.create(null)
  for (const { flowId } of ready) {
    if (!Object.hasOwn(snapshot, flowId)) throw invalid()
    const ticket = snapshot[flowId]
    if (!isText(ticket) || ticket.length > 4096) throw invalid()
    tickets[flowId] = ticket
  }
  return { items, snapshot: tickets, hasMore, continuation: cursor, expiresAt }
}

export function parseDirectResult(value: unknown, item: RecoveryItem): RecoveryItem {
  if (!isDirectItem(value) || value.flowId !== item.flowId || value.nodeId !== item.nodeId || value.completedAt !== item.completedAt
    || (value.status !== 'sent' && value.status !== 'skipped' && value.status !== 'failed' && value.status !== 'unknown')) {
    throw new Error('Unconfirmed direct recovery receipt')
  }
  return value
}
