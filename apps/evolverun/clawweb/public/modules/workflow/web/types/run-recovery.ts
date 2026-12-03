export interface RecoveryCapabilities {
  allowed: boolean
  previewOnly?: true
  previewOnlyReason?: string
  singleRoundOnly?: true
  entireRange?: true
}

export type RecoveryMode = 'rerun' | 'retry'

export type SingleRunRecoveryReason = 'forbidden' | 'unavailable' | 'launch_unverified' |
  'invalid_source' | 'not_eligible' | 'target_unavailable' | 'retry_protocol_unavailable'

export type SingleRunRecoveryDecision = { allowed: true } | { allowed: false; reason: SingleRunRecoveryReason }

export type SingleRunRetryDecision = Extract<SingleRunRecoveryDecision, { allowed: false }> |
  { allowed: true; failedNodeIds: string[]; expectedEpoch: number }

export interface SingleRunRecoveryCapabilities {
  flowId: string
  rerun: SingleRunRecoveryDecision
  retry: SingleRunRetryDecision
}

export interface RecoveryScope {
  mode: RecoveryMode
  from: string
  to: string
  maxRounds: number
  intervalSeconds: number
}

export type RecoveryExecutableScope = RecoveryScope & { executionScope?: 'range' }

export type RecoveryItemStatus = 'ready' | 'skipped' | 'queued' | 'dispatching' | 'awaiting' |
  'succeeded' | 'failed' | 'unknown' | 'stopped'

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
    previous: { scanned: number; succeeded: number; failed: number; skipped: number; unknown: number }
  }
}
