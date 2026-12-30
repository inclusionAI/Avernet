import { readCompressionSteps, type CompressionStepObservation } from '../../shared/compression-step-observation'
import { useQuery } from '@tanstack/react-query'

import { readCompressionArm, type CompressionArm } from '../../shared/compression-arm'
import { readCompressionFieldParity, type CompressionFieldParity } from '../../shared/compression-field-parity'

export * from '@avernet/clawweb-shared/web/api/hooks'
export { useCreateWorkflow } from './useCreateWorkflow'
export { useDeleteWorkflow } from './useDeleteWorkflow'
export { useAutoHealSave, useAutoHealDeploy } from './autoHealWrites'
export { useEditorWorkflowDocument } from './useEditorWorkflowDocument'

// TraceComp / context-compression observability compatibility layer.
// The read APIs are additive and may be absent on older ClawWeb deployments;
// callers receive an explicit unavailable result instead of fabricated metrics.
export type CompressionObservation = {
  schemaVersion?: string
  eventId?: string
  flowId?: string
  workflowId?: string
  nodeId?: string | null
  phase?: string | null
  arm?: CompressionArm
  mode?: string | null
  status?: string | null
  kind?: string | null
  hook?: string | null
  action?: string | null
  algorithmId?: string | null
  algorithmVersion?: string | null
  inputTokens?: number | null
  outputTokens?: number | null
  savedTokens?: number | null
  compressionRatio?: number | null
  durationMs?: number | null
  toolResultsCompressed?: number | null
  wasCompressed?: boolean | null
  sidecarWritten?: boolean | null
  effectiveInPrompt?: boolean | null
  stepsApplied?: string[]
  steps?: CompressionStepObservation[]
  evidenceFields?: CompressionFieldParity[]
  fallbackReason?: string | null
  skipReason?: string | null
  source?: string | null
  primary?: boolean | null
  timestamp?: string | number | null
  createdAt?: string | number | null
}

export type CompressionInstanceSummary = {
  flowId: string
  workflowId?: string
  eventCount: number | null
  observed?: boolean
  status?: string | null
  startedAt?: number | null
  algorithmIds: string[]
  inputTokens: number | null
  outputTokens: number | null
  savedTokens: number | null
  averageRatio: number | null
  averageDurationMs: number | null
  effectiveCount: number | null
  fallbackCount: number | null
  compressedCount: number | null
  lastTimestamp: number | null
}

export type CompressionAlgorithmSummary = {
  algorithmId: string
  count: number | null
  flowCount: number | null
  inputTokens: number | null
  outputTokens: number | null
  savedTokens: number | null
  averageRatio: number | null
  averageDurationMs: number | null
  compressedCount: number | null
  effectiveCount: number | null
  fallbackCount: number | null
}

export type CompressionReadResult = {
  available: boolean
  events: CompressionObservation[]
  reason?: string
}

export type CompressionDashboardSummary = {
  eventCount: number | null
  flowCount: number | null
  observedFlowCount?: number | null
  unobservedRunCount?: number | null
  totalRunCount?: number | null
  compressedCount: number | null
  compressedEventCount: number | null
  effectiveEventCount: number | null
  fallbackCount: number | null
  inputTokens: number | null
  outputTokens: number | null
  savedTokens: number | null
  averageRatio: number | null
  averageDurationMs: number | null
  p50DurationMs: number | null
  p95DurationMs: number | null
  algorithms: CompressionAlgorithmSummary[]
  instances: CompressionInstanceSummary[]
  summaryTruncated?: boolean
}

export type CompressionDashboardResult = {
  available: boolean
  summary: CompressionDashboardSummary
  reason?: string
}

export type CompressionDashboardParams = {
  workflowId?: string
  from: number
  to: number
}

function numeric(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value)
  return null
}

function stringValue(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed || trimmed.length > 128 || /[\u0000-\u001f\u007f]/u.test(trimmed)) return null
  return trimmed
}

function booleanValue(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function normalizeObservation(value: unknown): CompressionObservation | null {
  const raw = asRecord(value)
  if (!raw) return null
  const stepsApplied = raw.stepsApplied ?? raw.steps_applied
  const steps = readCompressionSteps(raw.steps)
  return {
    schemaVersion: stringValue(raw.schemaVersion ?? raw.schema_version) ?? undefined,
    eventId: stringValue(raw.eventId ?? raw.event_id) ?? undefined,
    flowId: stringValue(raw.flowId ?? raw.flow_id) ?? undefined,
    workflowId: stringValue(raw.workflowId ?? raw.workflow_id) ?? undefined,
    nodeId: stringValue(raw.nodeId ?? raw.node_id),
    phase: stringValue(raw.phase ?? raw.stage),
    arm: readCompressionArm(raw.arm),
    mode: stringValue(raw.mode),
    status: stringValue(raw.status),
    kind: stringValue(raw.kind),
    hook: stringValue(raw.hook),
    action: stringValue(raw.action),
    algorithmId: stringValue(raw.algorithmId ?? raw.algorithm_id ?? raw.algorithm),
    algorithmVersion: stringValue(raw.algorithmVersion ?? raw.algorithm_version),
    inputTokens: numeric(raw.inputTokens ?? raw.input_tokens ?? raw.inputTokenCount ?? raw.input_token_count),
    outputTokens: numeric(raw.outputTokens ?? raw.output_tokens ?? raw.outputTokenCount ?? raw.output_token_count),
    savedTokens: numeric(raw.savedTokens ?? raw.saved_tokens ?? raw.tokensSaved ?? raw.tokens_saved),
    compressionRatio: numeric(raw.compressionRatio ?? raw.compression_ratio ?? raw.ratio),
    durationMs: numeric(raw.durationMs ?? raw.duration_ms ?? raw.elapsedMs ?? raw.elapsed_ms),
    toolResultsCompressed: numeric(raw.toolResultsCompressed ?? raw.tool_results_compressed ?? raw.compressedToolResults ?? raw.compressed_tool_results),
    wasCompressed: booleanValue(raw.wasCompressed ?? raw.was_compressed ?? raw.compressed ?? raw.compressionApplied ?? raw.compression_applied),
    sidecarWritten: booleanValue(raw.sidecarWritten ?? raw.sidecar_written),
    effectiveInPrompt: booleanValue(raw.effectiveInPrompt ?? raw.effective_in_prompt ?? raw.effective ?? raw.applied),
    stepsApplied: Array.isArray(stepsApplied)
      ? stepsApplied.slice(0, 100).map(stringValue).filter((step): step is string => step !== null)
      : [],
    ...(steps.length ? { steps } : {}),
    fallbackReason: stringValue(raw.fallbackReason ?? raw.fallback_reason),
    skipReason: stringValue(raw.skipReason ?? raw.skip_reason),
    source: stringValue(raw.source),
    primary: booleanValue(raw.primary),
    timestamp: typeof raw.timestamp === 'string' || typeof raw.timestamp === 'number' ? raw.timestamp : null,
    createdAt: typeof raw.createdAt === 'string' || typeof raw.createdAt === 'number'
      ? raw.createdAt
      : typeof raw.created_at === 'string' || typeof raw.created_at === 'number' ? raw.created_at : null,
  }
}

function extractObservations(payload: unknown, includeEvidenceFields = false): CompressionObservation[] {
  const root = asRecord(payload)
  const data = asRecord(root?.data)
  const raw = Array.isArray(payload)
    ? payload
    : (root?.events ?? root?.observations ?? root?.items ?? data?.events ?? data?.observations ?? data?.items ?? [])
  if (!Array.isArray(raw)) return []

  return raw.map((item) => {
    const event = asRecord(item)
    if (!event) return null
    const nestedCompression = asRecord(event.compression)
    const compression = nestedCompression ?? event
    const observation = normalizeObservation({
      ...compression,
      eventId: event.eventId ?? event.event_id,
      flowId: event.flowId ?? event.flow_id,
      workflowId: event.workflowId ?? event.workflow_id,
      nodeId: event.nodeId ?? event.node_id,
      phase: compression.phase ?? event.eventType ?? event.event_type,
      timestamp: event.timestamp ?? event.occurredAtMs ?? event.occurred_at_ms,
      savedTokens: compression.savedTokens ?? compression.tokensSaved,
    })
    if (!includeEvidenceFields || !observation) return observation
    const evidenceFields = readCompressionFieldParity(nestedCompression?.evidenceFields)
    return evidenceFields.length ? { ...observation, evidenceFields } : observation
  }).filter((value): value is CompressionObservation => value !== null)
}

async function readCompressionEndpoint(path: string, unavailableReason = '当前部署未提供可用的上下文压缩观测数据源'): Promise<unknown> {
  const response = await fetch(path, { credentials: 'include' })
  if (response.status === 404 || response.status === 503) {
    return { available: false, reason: unavailableReason }
  }
  if (!response.ok) throw new Error(`上下文压缩观测加载失败（HTTP ${response.status}）`)
  return response.json()
}

function readSummary(payload: unknown): Record<string, unknown> {
  const root = asRecord(payload)
  const data = asRecord(root?.data)
  return asRecord(root?.summary) ?? asRecord(data?.summary) ?? {}
}

function summaryNumber(summary: Record<string, unknown>, keys: string[], fallback: number | null): number | null {
  for (const key of keys) {
    const value = numeric(summary[key])
    if (value != null) return value
  }
  return fallback
}

function normalizeInstance(value: unknown): CompressionInstanceSummary | null {
  const raw = asRecord(value)
  const flowId = stringValue(raw?.flowId ?? raw?.flow_id)
  if (!flowId) return null
  const algorithmIds = raw?.algorithmIds ?? raw?.algorithm_ids ?? raw?.algorithms
  return {
    flowId,
    workflowId: stringValue(raw?.workflowId ?? raw?.workflow_id) ?? undefined,
    observed: raw?.observed === undefined ? undefined : Boolean(raw.observed),
    status: stringValue(raw?.status) ?? undefined,
    startedAt: numeric(raw?.startedAt ?? raw?.started_at),
    eventCount: numeric(raw?.eventCount ?? raw?.event_count),
    algorithmIds: Array.isArray(algorithmIds)
      ? algorithmIds.slice(0, 20).map(stringValue).filter((value): value is string => value !== null)
      : [],
    inputTokens: numeric(raw?.inputTokens ?? raw?.input_tokens),
    outputTokens: numeric(raw?.outputTokens ?? raw?.output_tokens),
    savedTokens: numeric(raw?.savedTokens ?? raw?.saved_tokens ?? raw?.tokensSaved ?? raw?.tokens_saved),
    averageRatio: numeric(raw?.averageRatio ?? raw?.average_ratio ?? raw?.ratio),
    averageDurationMs: numeric(raw?.averageDurationMs ?? raw?.average_duration_ms),
    effectiveCount: numeric(raw?.effectiveCount ?? raw?.effective_count),
    fallbackCount: numeric(raw?.fallbackCount ?? raw?.fallback_count),
    compressedCount: numeric(raw?.compressedCount ?? raw?.compressed_count),
    lastTimestamp: numeric(raw?.lastTimestamp ?? raw?.last_timestamp),
  }
}

function buildInstanceFallback(events: CompressionObservation[]): CompressionInstanceSummary[] {
  const byFlow = new Map<string, CompressionObservation[]>()
  for (const event of metricEvents(events)) {
    if (!event.flowId) continue
    const bucket = byFlow.get(event.flowId) ?? []
    bucket.push(event)
    byFlow.set(event.flowId, bucket)
  }
  return [...byFlow.entries()].map(([flowId, bucket]) => {
    const ratios = bucket.map((event) => event.compressionRatio).filter((value): value is number => value != null)
    const durations = bucket.map((event) => event.durationMs).filter((value): value is number => value != null)
    return {
      flowId,
      workflowId: bucket[0]?.workflowId,
      observed: true,
      status: null,
      startedAt: numeric(bucket.map((event) => event.timestamp ?? event.createdAt).find((value) => value != null)),
      eventCount: bucket.length,
      algorithmIds: [...new Set(bucket.map((event) => event.algorithmId).filter((value): value is string => Boolean(value)))],
      inputTokens: bucket.reduce((sum, event) => sum + (event.inputTokens ?? 0), 0),
      outputTokens: bucket.reduce((sum, event) => sum + (event.outputTokens ?? 0), 0),
      savedTokens: bucket.reduce((sum, event) => sum + (event.savedTokens ?? Math.max((event.inputTokens ?? 0) - (event.outputTokens ?? 0), 0)), 0),
      averageRatio: ratios.length > 0 ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length : null,
      averageDurationMs: durations.length > 0 ? durations.reduce((sum, value) => sum + value, 0) / durations.length : null,
      effectiveCount: bucket.filter((event) => event.effectiveInPrompt === true).length,
      fallbackCount: bucket.filter((event) => Boolean(event.fallbackReason)).length,
      compressedCount: bucket.filter((event) => event.wasCompressed === true).length,
      lastTimestamp: numeric(bucket.map((event) => event.timestamp ?? event.createdAt).find((value) => value != null)),
    }
  }).sort((a, b) => (b.lastTimestamp ?? 0) - (a.lastTimestamp ?? 0))
}

function normalizeAlgorithm(value: unknown): CompressionAlgorithmSummary | null {
  const raw = asRecord(value)
  const algorithmId = stringValue(raw?.algorithmId ?? raw?.algorithm_id ?? raw?.algorithm)
  if (!algorithmId) return null
  return {
    algorithmId,
    count: numeric(raw?.count),
    flowCount: numeric(raw?.flowCount ?? raw?.flow_count),
    inputTokens: numeric(raw?.inputTokens ?? raw?.input_tokens),
    outputTokens: numeric(raw?.outputTokens ?? raw?.output_tokens),
    savedTokens: numeric(raw?.savedTokens ?? raw?.saved_tokens ?? raw?.tokensSaved ?? raw?.tokens_saved),
    averageRatio: numeric(raw?.averageRatio ?? raw?.average_ratio ?? raw?.ratio ?? raw?.compressionRatio ?? raw?.compression_ratio),
    averageDurationMs: numeric(raw?.averageDurationMs ?? raw?.average_duration_ms),
    compressedCount: numeric(raw?.compressedCount ?? raw?.compressed_count ?? raw?.compressedEventCount ?? raw?.compressed_event_count),
    effectiveCount: numeric(raw?.effectiveCount ?? raw?.effective_count ?? raw?.effectiveEventCount ?? raw?.effective_event_count),
    fallbackCount: numeric(raw?.fallbackCount ?? raw?.fallback_count),
  }
}

function metricEvents(events: CompressionObservation[]): CompressionObservation[] {
  const primary = events.filter((event) => event.primary === true)
  return primary.length > 0 ? primary : events
}

function buildAlgorithmFallback(events: CompressionObservation[]): CompressionAlgorithmSummary[] {
  const byAlgorithm = new Map<string, CompressionObservation[]>()
  for (const event of metricEvents(events)) {
    if (!event.algorithmId) continue
    const bucket = byAlgorithm.get(event.algorithmId) ?? []
    bucket.push(event)
    byAlgorithm.set(event.algorithmId, bucket)
  }

  return [...byAlgorithm.entries()]
    .map(([algorithmId, bucket]) => {
      const ratios = bucket.map((event) => event.compressionRatio).filter((value): value is number => value != null)
      const durations = bucket.map((event) => event.durationMs).filter((value): value is number => value != null)
      return {
        algorithmId,
        count: bucket.length,
        flowCount: new Set(bucket.map((event) => event.flowId).filter(Boolean)).size || null,
        inputTokens: bucket.reduce((sum, event) => sum + (event.inputTokens ?? 0), 0),
        outputTokens: bucket.reduce((sum, event) => sum + (event.outputTokens ?? 0), 0),
        savedTokens: bucket.reduce((sum, event) => sum + (event.savedTokens ?? Math.max((event.inputTokens ?? 0) - (event.outputTokens ?? 0), 0)), 0),
        averageRatio: ratios.length > 0 ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length : null,
        averageDurationMs: durations.length > 0 ? durations.reduce((sum, value) => sum + value, 0) / durations.length : null,
        compressedCount: bucket.filter((event) => event.wasCompressed === true).length,
        effectiveCount: bucket.filter((event) => event.effectiveInPrompt === true).length,
        fallbackCount: bucket.filter((event) => Boolean(event.fallbackReason)).length,
      }
    })
    .sort((a, b) => (b.count ?? 0) - (a.count ?? 0) || a.algorithmId.localeCompare(b.algorithmId))
}

function percentile(values: number[], percentileValue: number): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((a, b) => a - b)
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(percentileValue * sorted.length) - 1))
  return sorted[index] ?? null
}

function buildSummary(events: CompressionObservation[], payload: unknown): CompressionDashboardSummary {
  const summary = readSummary(payload)
  const root = asRecord(payload)
  if (summary.summaryTruncated === undefined && root?.summaryTruncated === true) summary.summaryTruncated = true
  const metricRecords = metricEvents(events)
  const inputTokens = metricRecords.reduce<number | null>((total, event) => event.inputTokens == null ? total : (total ?? 0) + event.inputTokens, null)
  const outputTokens = metricRecords.reduce<number | null>((total, event) => event.outputTokens == null ? total : (total ?? 0) + event.outputTokens, null)
  const savedTokens = metricRecords.reduce<number | null>((total, event) => {
    if (event.savedTokens != null) return (total ?? 0) + event.savedTokens
    if (event.inputTokens != null && event.outputTokens != null) return (total ?? 0) + Math.max(event.inputTokens - event.outputTokens, 0)
    return total
  }, null)
  const ratios = metricRecords.map((event) => event.compressionRatio).filter((value): value is number => value != null)
  const durations = metricRecords.map((event) => event.durationMs).filter((value): value is number => value != null)
  const normalizedAlgorithms = Array.isArray(summary.algorithms)
    ? summary.algorithms.map(normalizeAlgorithm).filter((value): value is CompressionAlgorithmSummary => value !== null)
    : []
  const normalizedInstances = Array.isArray(summary.instances)
    ? summary.instances.map(normalizeInstance).filter((value): value is CompressionInstanceSummary => value !== null)
    : []

  return {
    eventCount: summaryNumber(summary, ['eventCount', 'event_count'], events.length),
    flowCount: summaryNumber(summary, ['flowCount', 'flow_count'], new Set(events.map((event) => event.flowId).filter(Boolean)).size || null),
    observedFlowCount: summaryNumber(summary, ['observedFlowCount', 'observed_flow_count'], null),
    unobservedRunCount: summaryNumber(summary, ['unobservedRunCount', 'unobserved_run_count'], null),
    totalRunCount: summaryNumber(summary, ['totalRunCount', 'total_run_count'], null),
    compressedCount: summaryNumber(summary, ['compressedCount', 'compressed_count'], metricRecords.filter((event) => event.wasCompressed === true).length),
    compressedEventCount: summaryNumber(summary, ['compressedEventCount', 'compressed_event_count'], metricRecords.filter((event) => event.wasCompressed === true).length),
    effectiveEventCount: summaryNumber(summary, ['effectiveEventCount', 'effective_event_count'], metricRecords.filter((event) => event.effectiveInPrompt === true).length),
    fallbackCount: summaryNumber(summary, ['fallbackCount', 'fallback_count'], metricRecords.filter((event) => Boolean(event.fallbackReason)).length),
    inputTokens: summaryNumber(summary, ['inputTokens', 'input_tokens'], inputTokens),
    outputTokens: summaryNumber(summary, ['outputTokens', 'output_tokens'], outputTokens),
    savedTokens: summaryNumber(summary, ['savedTokens', 'saved_tokens', 'tokensSaved', 'tokens_saved'], savedTokens),
    averageRatio: summaryNumber(summary, ['averageRatio', 'average_ratio'], ratios.length > 0 ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length : null),
    averageDurationMs: summaryNumber(summary, ['averageDurationMs', 'average_duration_ms'], durations.length > 0 ? durations.reduce((sum, value) => sum + value, 0) / durations.length : null),
    p50DurationMs: summaryNumber(summary, ['p50DurationMs', 'p50_duration_ms'], durations.length > 0 ? percentile(durations, 0.5) : null),
    p95DurationMs: summaryNumber(summary, ['p95DurationMs', 'p95_duration_ms'], durations.length > 0 ? percentile(durations, 0.95) : null),
    algorithms: normalizedAlgorithms.length > 0 ? normalizedAlgorithms : buildAlgorithmFallback(events),
    instances: normalizedInstances.length > 0 ? normalizedInstances : buildInstanceFallback(events),
    summaryTruncated: summary.summaryTruncated === true || summary.summary_truncated === true,
  }
}

export function useRunCompression(flowId: string) {
  return useQuery<CompressionReadResult>({
    queryKey: ['run-compression', flowId],
    queryFn: async () => {
      const payload = await readCompressionEndpoint(`/api/runs/${encodeURIComponent(flowId)}/compression`)
      if (payload && typeof payload === 'object' && (payload as Record<string, unknown>).available === false) {
        return { available: false, events: [], reason: String((payload as Record<string, unknown>).reason ?? '当前 ClawWeb 未提供上下文压缩观测 API') }
      }
      return { available: true, events: extractObservations(payload, true) }
    },
    enabled: Boolean(flowId),
    staleTime: 15_000,
  })
}

export function useCompressionDashboard(params: CompressionDashboardParams): ReturnType<typeof useQuery<CompressionDashboardResult>>
export function useCompressionDashboard(from: number, to: number): ReturnType<typeof useQuery<CompressionDashboardResult>>
export function useCompressionDashboard(paramsOrFrom: CompressionDashboardParams | number, legacyTo?: number) {
  const params: CompressionDashboardParams = typeof paramsOrFrom === 'number'
    ? { from: paramsOrFrom, to: legacyTo ?? paramsOrFrom }
    : paramsOrFrom
  const { workflowId, from, to } = params

  return useQuery<CompressionDashboardResult>({
    queryKey: ['compression-dashboard', workflowId ?? null, from, to],
    queryFn: async () => {
      const query = new URLSearchParams({ from: String(from), to: String(to) })
      if (workflowId) query.set('workflowId', workflowId)
      const payload = await readCompressionEndpoint(`/api/compression/overview?${query.toString()}`)
      if (payload && typeof payload === 'object' && (payload as Record<string, unknown>).available === false) {
        return {
          available: false,
          summary: buildSummary([], payload),
          reason: String((payload as Record<string, unknown>).reason ?? '当前 ClawWeb 未提供上下文压缩聚合 API'),
        }
      }
      const events = extractObservations(payload)
      return { available: true, summary: buildSummary(events, payload) }
    },
    enabled: Number.isFinite(from) && Number.isFinite(to),
    staleTime: 30_000,
  })
}

export type CompressionBenchRun = {
  runId: string
  name?: string | null
  experimentVersion?: string | null
  targetType?: string | null
  status?: string | null
  model?: string | null
  suite?: string | null
  scene?: string | null
  datasetName?: string | null
  datasetVersion?: string | null
  splitName?: string | null
  description?: string | null
  startedAt?: string | number | null
  completedAt?: string | number | null
  createdAt?: string | number | null
  caseCount: number | null
  metricCount: number | null
  algorithmCount: number | null
  tokenReduction: number | null
  taskSuccess: number | null
  recoverySuccess: number | null
}

export type CompressionBenchCase = {
  caseId: string
  runId?: string
  caseIndex?: number | null
  name?: string | null
  status?: string | null
  algorithmId?: string | null
  algorithmVersion?: string | null
  baselineAlgorithmId?: string | null
  splitName?: string | null
  topology?: string | null
  schemaPattern?: string | null
  toolArgumentShape?: string | null
  faultMode?: string | null
  retryCount?: number | null
  budgetTokens?: number | null
  inputTokens: number | null
  outputTokens: number | null
  savedTokens: number | null
  compressionRatio: number | null
  durationMs: number | null
  effectiveInPrompt?: boolean | null
  wasCompressed?: boolean | null
  fallback?: boolean | null
  fallbackReason?: string | null
  skipReason?: string | null
  taskSuccess?: number | null
  nextActionFidelity?: number | null
  toolArgumentAccuracy?: number | null
  schemaValidity?: number | null
  recoverySuccess?: number | null
  unsafeReplay?: number | null
  restoreLatencyMs?: number | null
  createdAt?: string | number | null
}

export type CompressionBenchMetric = {
  metricId?: string
  runId?: string
  caseId?: string
  metricLevel?: string | null
  algorithmId?: string | null
  baselineAlgorithmId?: string | null
  metricName?: string | null
  value: number | null
  unit?: string | null
  aggregation?: string | null
  sampleCount?: number | null
  ciLower?: number | null
  ciUpper?: number | null
  splitName?: string | null
  dimensionKey?: string | null
}

type BenchUnavailable = { available: false; reason: string }

export type CompressionBenchPage<T> = BenchUnavailable | {
  available: true
  rows: T[]
  hasMore: boolean
}

export type CompressionBenchDetail = BenchUnavailable | {
  available: true
  run: CompressionBenchRun
  casePage: Extract<CompressionBenchPage<CompressionBenchCase>, { available: true }>
  metricPage: Extract<CompressionBenchPage<CompressionBenchMetric>, { available: true }>
  casePageSize: number
  metricPageSize: number
}

function benchPayload(payload: unknown): Record<string, unknown> {
  const root = asRecord(payload)
  if (!root) throw new Error('上下文压缩实验响应格式无效')
  return { ...root, ...asRecord(root.data) }
}

function benchTimestamp(value: unknown): string | number | null {
  return typeof value === 'string' || typeof value === 'number' ? value : null
}

function normalizeBenchRun(value: unknown): CompressionBenchRun | null {
  const raw = asRecord(value)
  const runId = stringValue(raw?.runId ?? raw?.run_id ?? raw?.benchRunId ?? raw?.bench_run_id ?? raw?.id)
  if (!runId) return null
  return {
    runId,
    name: stringValue(raw?.name ?? raw?.title ?? raw?.experimentName ?? raw?.experiment_name),
    experimentVersion: stringValue(raw?.experimentVersion ?? raw?.experiment_version),
    targetType: stringValue(raw?.targetType ?? raw?.target_type),
    status: stringValue(raw?.status ?? raw?.state),
    model: stringValue(raw?.model),
    suite: stringValue(raw?.suite),
    scene: stringValue(raw?.scene),
    datasetName: stringValue(raw?.datasetName ?? raw?.dataset_name),
    datasetVersion: stringValue(raw?.datasetVersion ?? raw?.dataset_version),
    splitName: stringValue(raw?.splitName ?? raw?.split_name),
    description: stringValue(raw?.description ?? raw?.remark ?? raw?.notes),
    startedAt: benchTimestamp(raw?.startedAt ?? raw?.started_at),
    completedAt: benchTimestamp(raw?.completedAt ?? raw?.completed_at ?? raw?.finishedAt ?? raw?.finished_at),
    createdAt: benchTimestamp(raw?.createdAt ?? raw?.created_at ?? raw?.gmtCreate ?? raw?.gmt_create ?? raw?.submittedAt ?? raw?.submitted_at),
    caseCount: numeric(raw?.caseCount ?? raw?.case_count ?? raw?.casesCount ?? raw?.cases_count),
    metricCount: numeric(raw?.metricCount ?? raw?.metric_count),
    algorithmCount: numeric(raw?.algorithmCount ?? raw?.algorithm_count ?? raw?.algorithmsCount ?? raw?.algorithms_count),
    tokenReduction: numeric(raw?.tokenReduction ?? raw?.token_reduction),
    taskSuccess: numeric(raw?.taskSuccess ?? raw?.task_success),
    recoverySuccess: numeric(raw?.recoverySuccess ?? raw?.recovery_success),
  }
}

function normalizeBenchCase(value: unknown): CompressionBenchCase | null {
  const raw = asRecord(value)
  const caseId = stringValue(raw?.caseId ?? raw?.case_id ?? raw?.id)
  if (!caseId) return null
  return {
    caseId,
    runId: stringValue(raw?.runId ?? raw?.run_id ?? raw?.benchRunId ?? raw?.bench_run_id) ?? undefined,
    caseIndex: numeric(raw?.caseIndex ?? raw?.case_index),
    name: stringValue(raw?.name ?? raw?.title ?? raw?.caseName ?? raw?.case_name),
    status: stringValue(raw?.status ?? raw?.state),
    algorithmId: stringValue(raw?.algorithmId ?? raw?.algorithm_id ?? raw?.algorithm),
    algorithmVersion: stringValue(raw?.algorithmVersion ?? raw?.algorithm_version),
    baselineAlgorithmId: stringValue(raw?.baselineAlgorithmId ?? raw?.baseline_algorithm_id),
    splitName: stringValue(raw?.splitName ?? raw?.split_name),
    topology: stringValue(raw?.topology),
    schemaPattern: stringValue(raw?.schemaPattern ?? raw?.schema_pattern),
    toolArgumentShape: stringValue(raw?.toolArgumentShape ?? raw?.tool_argument_shape),
    faultMode: stringValue(raw?.faultMode ?? raw?.fault_mode),
    retryCount: numeric(raw?.retryCount ?? raw?.retry_count),
    budgetTokens: numeric(raw?.budgetTokens ?? raw?.budget_tokens),
    inputTokens: numeric(raw?.inputTokens ?? raw?.input_tokens ?? raw?.tokensBefore ?? raw?.tokens_before),
    outputTokens: numeric(raw?.outputTokens ?? raw?.output_tokens ?? raw?.tokensAfter ?? raw?.tokens_after),
    savedTokens: numeric(raw?.savedTokens ?? raw?.saved_tokens ?? raw?.tokensSaved ?? raw?.tokens_saved),
    compressionRatio: numeric(raw?.compressionRatio ?? raw?.compression_ratio ?? raw?.ratio),
    durationMs: numeric(raw?.durationMs ?? raw?.duration_ms ?? raw?.latencyMs ?? raw?.latency_ms),
    effectiveInPrompt: booleanValue(raw?.effectiveInPrompt ?? raw?.effective_in_prompt),
    wasCompressed: booleanValue(raw?.wasCompressed ?? raw?.was_compressed),
    fallback: booleanValue(raw?.fallback ?? raw?.isFallback ?? raw?.is_fallback),
    fallbackReason: stringValue(raw?.fallbackReason ?? raw?.fallback_reason),
    skipReason: stringValue(raw?.skipReason ?? raw?.skip_reason),
    taskSuccess: numeric(raw?.taskSuccess ?? raw?.task_success),
    nextActionFidelity: numeric(raw?.nextActionFidelity ?? raw?.next_action_fidelity),
    toolArgumentAccuracy: numeric(raw?.toolArgumentAccuracy ?? raw?.tool_argument_accuracy),
    schemaValidity: numeric(raw?.schemaValidity ?? raw?.schema_validity),
    recoverySuccess: numeric(raw?.recoverySuccess ?? raw?.recovery_success),
    unsafeReplay: numeric(raw?.unsafeReplay ?? raw?.unsafe_replay),
    restoreLatencyMs: numeric(raw?.restoreLatencyMs ?? raw?.restore_latency_ms),
    createdAt: benchTimestamp(raw?.createdAt ?? raw?.created_at ?? raw?.startedAt ?? raw?.started_at),
  }
}

function normalizeBenchMetric(value: unknown): CompressionBenchMetric | null {
  const raw = asRecord(value)
  if (!raw) return null
  const metricName = stringValue(raw.metricName ?? raw.metric_name ?? raw.name ?? raw.key ?? raw.metric)
  const valueNumber = numeric(raw.value ?? raw.metricValue ?? raw.metric_value ?? raw.metricValueNumber ?? raw.metric_value_number)
  if (!metricName) return null
  return {
    metricId: stringValue(raw.metricId ?? raw.metric_id ?? raw.id) ?? undefined,
    runId: stringValue(raw.runId ?? raw.run_id ?? raw.benchRunId ?? raw.bench_run_id) ?? undefined,
    caseId: stringValue(raw.caseId ?? raw.case_id) ?? undefined,
    metricLevel: stringValue(raw.metricLevel ?? raw.metric_level),
    algorithmId: stringValue(raw.algorithmId ?? raw.algorithm_id ?? raw.algorithm),
    baselineAlgorithmId: stringValue(raw.baselineAlgorithmId ?? raw.baseline_algorithm_id),
    metricName,
    value: valueNumber,
    unit: stringValue(raw.unit ?? raw.metricUnit ?? raw.metric_unit),
    aggregation: stringValue(raw.aggregation),
    sampleCount: numeric(raw.sampleCount ?? raw.sample_count),
    ciLower: numeric(raw.ciLower ?? raw.ci_lower),
    ciUpper: numeric(raw.ciUpper ?? raw.ci_upper),
    splitName: stringValue(raw.splitName ?? raw.split_name),
    dimensionKey: stringValue(raw.dimensionKey ?? raw.dimension_key),
  }
}

function benchPage<T>(rows: unknown, hasMore: unknown, normalize: (row: unknown) => T | null) {
  if (!Array.isArray(rows)) throw new Error('上下文压缩实验响应缺少记录列表')
  return { available: true as const, rows: rows.map(normalize).filter((row): row is T => row !== null), hasMore: hasMore === true, received: rows.length }
}

const COMPRESSION_BENCH_POLL_INTERVAL = 2_000

function compressionRunIsActive(status: string | null | undefined): boolean {
  return status === 'pending' || status === 'running'
}

function compressionListPolls(page: CompressionBenchPage<CompressionBenchRun> | undefined): boolean {
  return page?.available === true && page.rows.some(run => compressionRunIsActive(run.status))
}

export function useCompressionBench({ from, to, offset, limit }: Pick<CompressionDashboardParams, 'from' | 'to'> & { offset: number; limit: number }) {
  return useQuery<CompressionBenchPage<CompressionBenchRun>>({
    queryKey: ['compression-bench-runs', from, to, offset, limit],
    queryFn: async () => {
      const unavailableReason = '当前部署未提供可用的上下文压缩实验列表'
      const query = new URLSearchParams({ from: String(from), to: String(to), limit: String(limit), offset: String(offset) })
      const payload = benchPayload(await readCompressionEndpoint(`/api/bench/compression/runs?${query.toString()}`, unavailableReason))
      if (payload.available === false) return { available: false, reason: stringValue(payload.reason) ?? unavailableReason }
      return benchPage(payload.runs, payload.hasMore, normalizeBenchRun)
    },
    enabled: Number.isFinite(from) && Number.isFinite(to),
    refetchInterval: query => compressionListPolls(query.state.data) ? COMPRESSION_BENCH_POLL_INTERVAL : false,
    staleTime: 30_000,
  })
}

export function useCompressionBenchDetail(runId: string | undefined) {
  return useQuery<CompressionBenchDetail>({
    queryKey: ['compression-bench-run', runId ?? null],
    queryFn: async () => {
      if (!runId) throw new Error('缺少实验运行 ID')
      const unavailableReason = '该实验不存在，或当前部署暂时无法提供实验详情。'
      const payload = benchPayload(await readCompressionEndpoint(`/api/bench/compression/runs/${encodeURIComponent(runId)}`, unavailableReason))
      if (payload.available === false) return { available: false, reason: stringValue(payload.reason) ?? unavailableReason }
      const run = normalizeBenchRun(payload.run)
      if (!run || run.runId !== runId) throw new Error('上下文压缩实验详情缺少匹配的运行记录')
      const casePage = benchPage(payload.cases, payload.casesHasMore, normalizeBenchCase)
      const metricPage = benchPage(payload.metrics, payload.metricsHasMore, normalizeBenchMetric)
      return {
        available: true,
        run,
        casePage,
        metricPage,
        // Use the raw counts when continuing the detail's first pages, even if
        // normalization filtered a row. The detail API owns the initial limits.
        casePageSize: casePage.received || 200,
        metricPageSize: metricPage.received || 500,
      }
    },
    enabled: Boolean(runId),
    refetchInterval: query => query.state.data?.available === true && compressionRunIsActive(query.state.data.run.status)
      ? COMPRESSION_BENCH_POLL_INTERVAL
      : false,
    staleTime: 30_000,
  })
}

function useCompressionBenchPage<T>(runId: string, part: 'cases' | 'metrics', offset: number, limit: number, normalize: (row: unknown) => T | null) {
  return useQuery<CompressionBenchPage<T>>({
    queryKey: ['compression-bench-run', runId, part, offset, limit],
    queryFn: async () => {
      const unavailableReason = '当前部署暂时无法提供这页实验记录。'
      const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
      const payload = benchPayload(await readCompressionEndpoint(`/api/bench/compression/runs/${encodeURIComponent(runId)}/${part}?${query.toString()}`, unavailableReason))
      if (payload.available === false) return { available: false, reason: stringValue(payload.reason) ?? unavailableReason }
      return benchPage(payload[part], payload.hasMore, normalize)
    },
    enabled: offset > 0,
    staleTime: 30_000,
  })
}

export function useCompressionBenchCases(runId: string, offset: number, limit: number) {
  return useCompressionBenchPage(runId, 'cases', offset, limit, normalizeBenchCase)
}

export function useCompressionBenchMetrics(runId: string, offset: number, limit: number) {
  return useCompressionBenchPage(runId, 'metrics', offset, limit, normalizeBenchMetric)
}
