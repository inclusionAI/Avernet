export interface RecoveryCapabilities {
  allowed: boolean
  previewOnly?: true
  previewOnlyReason?: string
  singleRoundOnly?: true
  directSend?: true
  retryInNewSession?: true
  entireRange?: true
  deliveryMode?: 'openclaw-message'
}

export type RecoveryMode = 'rerun' | 'retry'

export interface RecoveryScope {
  mode: RecoveryMode
  from: string
  to: string
  maxRounds: number
  intervalSeconds: number
}

export type RecoveryExecutableScope = RecoveryScope & { executionScope?: 'range' }

export type RecoveryItemStatus = 'ready' | 'skipped' | 'queued' | 'dispatching' | 'awaiting' |
  'sent' | 'succeeded' | 'failed' | 'unknown' | 'stopped'

export interface RecoveryItem {
  flowId: string
  completedAt: number // epoch seconds
  nodeId: string | null
  status: RecoveryItemStatus
  detail: string | null
  round: number
  newFlowId: string | null
}

export interface RecoveryPreview {
  previewId: string
  expiresAt: number // epoch milliseconds
  items: RecoveryItem[]
  range?: { hasMore: boolean }
}

export interface RecoveryReadOnlyPreview {
  previewOnly: true
  items: RecoveryItem[]
  range?: RecoveryPreview['range']
}

export interface RecoveryDirectPreview {
  items: RecoveryItem[]
  snapshot: Record<string, string> // one opaque ticket per ready flow ID
  hasMore: boolean
  continuation: string | null // opaque, scoped cursor to the next page
  expiresAt: number // epoch milliseconds
}

export interface RecoveryBatch extends RecoveryScope {
  batchId: string
  currentRound: number
  status: 'running' | 'completed' | 'stopped'
  stopRequested: boolean
  nextRoundAt: number | null // epoch milliseconds
  items: RecoveryItem[]
  range?: {
    page: number
    hasMore: boolean
    previous: { scanned: number; sent?: number; succeeded: number; failed: number; skipped: number; unknown: number }
  }
}
