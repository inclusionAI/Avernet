export type RecoveryMode = 'rerun' | 'retry'

export interface RecoveryScope {
  mode: RecoveryMode
  from: string
  to: string
  maxRounds: number
  intervalSeconds: number
}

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
}

export interface RecoveryBatch extends RecoveryScope {
  batchId: string
  currentRound: number
  status: 'running' | 'completed' | 'stopped'
  stopRequested: boolean
  nextRoundAt: number | null // epoch milliseconds
  items: RecoveryItem[]
}
