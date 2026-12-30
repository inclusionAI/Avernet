import {
  readCompressionArm,
  type CompressionArm,
} from "../../shared/compression-arm";

export type CompressionStepObservation = {
  stepId?: string;
  technique?: string;
  inputTokens?: number | null;
  outputTokens?: number | null;
  durationMs?: number | null;
  triggeredRules?: string[];
};

export type CompressionEvidenceDigest = {
  field: string;
  consumer?: string;
  status?: "match" | "mismatch" | "unavailable" | string;
  layerDigests?: {
    structured?: string;
    prompt?: string;
    finalRequest?: string;
  };
};


export type CompressionObservation = {
  schemaVersion?: string;
  eventId?: string;
  flowId?: string;
  workflowId?: string;
  nodeId?: string | null;
  phase?: string | null;
  arm?: CompressionArm;
  mode?: string | null;
  status?: string | null;
  kind?: string | null;
  hook?: string | null;
  action?: string | null;
  algorithmId?: string | null;
  algorithmVersion?: string | null;
  inputTokens?: number | null;
  outputTokens?: number | null;
  savedTokens?: number | null;
  compressionRatio?: number | null;
  durationMs?: number | null;
  toolResultsCompressed?: number | null;
  wasCompressed?: boolean | null;
  sidecarWritten?: boolean | null;
  effectiveInPrompt?: boolean | null;
  stepsApplied?: string[];
  steps?: CompressionStepObservation[];
  evidence?: CompressionEvidenceDigest[];
  hostRestoredAsHistory?: boolean | null;
  restoredAsSessionHistory?: boolean | null;
  cachePrefixStable?: boolean | null;
  collisionDetected?: boolean | null;
  rawSavedTokens?: number | null;
  prefixCacheDestructionLoss?: number | null;
  contextAssemblyRetryCost?: number | null;
  replayCallCost?: number | null;
  humanWaitCost?: number | null;
  netSavedTokens?: number | null;
  fallbackReason?: string | null;
  skipReason?: string | null;
  source?: string | null;
  primary?: boolean | null;
  timestamp?: string | number | null;
  createdAt?: string | number | null;
};

export type CompressionInstanceSummary = {
  flowId: string;
  workflowId?: string;
  eventCount: number | null;
  observed?: boolean;
  status?: string | null;
  startedAt?: number | null;
  algorithmIds: string[];
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  averageRatio: number | null;
  averageDurationMs: number | null;
  effectiveCount: number | null;
  fallbackCount: number | null;
  compressedCount: number | null;
  lastTimestamp: number | null;
};

export type CompressionAlgorithmSummary = {
  algorithmId: string;
  count: number | null;
  flowCount: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  averageRatio: number | null;
  averageDurationMs: number | null;
  compressedCount: number | null;
  effectiveCount: number | null;
  fallbackCount: number | null;
};

export type CompressionReadResult = {
  available: boolean;
  events: CompressionObservation[];
  reason?: string;
};

export type CompressionStepSummary = {
  stepId?: string;
  technique?: string;
  count: number | null;
  inputTokens?: number | null;
  outputTokens?: number | null;
  durationMs?: number | null;
};

export type CompressionArmSummary = {
  arm: CompressionArm;
  eventCount: number | null;
  flowCount?: number | null;
  inputTokens?: number | null;
  outputTokens?: number | null;
  savedTokens?: number | null;
  rawSavedTokens?: number | null;
  netSavedTokens?: number | null;
  averageRatio?: number | null;
  averageDurationMs?: number | null;
  effectiveCount?: number | null;
  fallbackCount?: number | null;
};

export type CompressionDashboardSummary = {
  /** Backward-compatible source event count, including detail/phase events. */
  eventCount: number | null;
  sourceEventCount: number | null;
  /** Primary metric event count used by token and success aggregates. */
  metricEventCount: number | null;
  flowCount: number | null;
  observedFlowCount?: number | null;
  unobservedRunCount?: number | null;
  totalRunCount?: number | null;
  compressedCount: number | null;
  compressedEventCount: number | null;
  effectiveEventCount: number | null;
  fallbackCount: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  averageRatio: number | null;
  averageDurationMs: number | null;
  p50DurationMs: number | null;
  p95DurationMs: number | null;
  algorithms: CompressionAlgorithmSummary[];
  instances: CompressionInstanceSummary[];
  armSummaries?: CompressionArmSummary[];
  stepSummaries?: CompressionStepSummary[];
  evidenceIntegrity?: {
    total: number;
    match: number;
    mismatch: number;
    unavailable: number;
  };
  rawSavedTokens?: number | null;
  prefixCacheDestructionLoss?: number | null;
  contextAssemblyRetryCost?: number | null;
  replayCallCost?: number | null;
  humanWaitCost?: number | null;
  netSavedTokens?: number | null;
  sidecarWriteRate?: number | null;
  hostRestoreRate?: number | null;
  effectivePromptRate?: number | null;
  protectedReceiptRate?: number | null;
  egressCollisionRate?: number | null;
  summaryTruncated?: boolean;
};

export type CompressionDashboardResult = {
  available: boolean;
  summary: CompressionDashboardSummary;
  reason?: string;
};

export type CompressionDashboardParams = {
  workflowId?: string;
  from: number;
  to: number;
};

export function numeric(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (
    typeof value === "string" &&
    value.trim() !== "" &&
    Number.isFinite(Number(value))
  )
    return Number(value);
  return null;
}

export function stringValue(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (
    !trimmed ||
    trimmed.length > 128 ||
    /[\u0000-\u001f\u007f]/u.test(trimmed)
  )
    return null;
  return trimmed;
}

export function booleanValue(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function normalizeSteps(value: unknown): CompressionStepObservation[] {
  if (!Array.isArray(value)) return [];
  return (value.slice(0, 64) as unknown[])
    .map((item): CompressionStepObservation | null => {
      const raw = asRecord(item);
      if (!raw) return null;
      return {
        stepId: stringValue(raw.stepId ?? raw.step_id) ?? undefined,
        technique: stringValue(raw.technique) ?? undefined,
        inputTokens: numeric(raw.inputTokens ?? raw.input_tokens),
        outputTokens: numeric(raw.outputTokens ?? raw.output_tokens),
        durationMs: numeric(raw.durationMs ?? raw.duration_ms),
        triggeredRules: Array.isArray(raw.triggeredRules ?? raw.triggered_rules)
          ? ((raw.triggeredRules ?? raw.triggered_rules) as unknown[])
              .slice(0, 20)
              .map(stringValue)
              .filter((rule): rule is string => rule !== null)
          : [],
      };
    })
    .filter((step): step is CompressionStepObservation => step !== null);
}

function normalizeEvidence(value: unknown): CompressionEvidenceDigest[] {
  if (!Array.isArray(value)) return [];
  return (value.slice(0, 64) as unknown[])
    .map((item): CompressionEvidenceDigest | null => {
      const raw = asRecord(item);
      if (!raw) return null;
      const digests = asRecord(raw.layerDigests ?? raw.layer_digests);
      return {
        field: stringValue(raw.field) ?? "",
        consumer: stringValue(raw.consumer) ?? undefined,
        status: stringValue(raw.status) ?? undefined,
        layerDigests: digests
          ? {
              structured: stringValue(digests.structured) ?? undefined,
              prompt: stringValue(digests.prompt) ?? undefined,
              finalRequest:
                stringValue(digests.finalRequest ?? digests.final_request) ??
                undefined,
            }
          : undefined,
      };
    })
    .filter(
      (row): row is CompressionEvidenceDigest =>
        row !== null && row.field.length > 0,
    );
}

export function normalizeObservation(value: unknown): CompressionObservation | null {
  const raw = asRecord(value);
  if (!raw) return null;
  const steps = raw.stepsApplied ?? raw.steps_applied;
  return {
    schemaVersion:
      stringValue(raw.schemaVersion ?? raw.schema_version) ?? undefined,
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
    algorithmId: stringValue(
      raw.algorithmId ?? raw.algorithm_id ?? raw.algorithm,
    ),
    algorithmVersion: stringValue(
      raw.algorithmVersion ?? raw.algorithm_version,
    ),
    inputTokens: numeric(
      raw.inputTokens ??
        raw.input_tokens ??
        raw.inputTokenCount ??
        raw.input_token_count,
    ),
    outputTokens: numeric(
      raw.outputTokens ??
        raw.output_tokens ??
        raw.outputTokenCount ??
        raw.output_token_count,
    ),
    savedTokens: numeric(
      raw.savedTokens ??
        raw.saved_tokens ??
        raw.tokensSaved ??
        raw.tokens_saved,
    ),
    compressionRatio: numeric(
      raw.compressionRatio ?? raw.compression_ratio ?? raw.ratio,
    ),
    durationMs: numeric(
      raw.durationMs ?? raw.duration_ms ?? raw.elapsedMs ?? raw.elapsed_ms,
    ),
    toolResultsCompressed: numeric(
      raw.toolResultsCompressed ??
        raw.tool_results_compressed ??
        raw.compressedToolResults ??
        raw.compressed_tool_results,
    ),
    wasCompressed: booleanValue(
      raw.wasCompressed ??
        raw.was_compressed ??
        raw.compressed ??
        raw.compressionApplied ??
        raw.compression_applied,
    ),
    sidecarWritten: booleanValue(raw.sidecarWritten ?? raw.sidecar_written),
    effectiveInPrompt: booleanValue(
      raw.effectiveInPrompt ??
        raw.effective_in_prompt ??
        raw.effective ??
        raw.applied,
    ),
    stepsApplied: Array.isArray(steps)
      ? steps
          .slice(0, 100)
          .map(stringValue)
          .filter((step): step is string => step !== null)
      : [],
    steps: normalizeSteps(raw.steps),
    evidence: normalizeEvidence(
      raw.evidence ?? raw.evidenceCritical ?? raw.evidence_critical,
    ),
    hostRestoredAsHistory: booleanValue(
      raw.hostRestoredAsHistory ?? raw.host_restored_as_history,
    ),
    restoredAsSessionHistory: booleanValue(
      raw.restoredAsSessionHistory ?? raw.restored_as_session_history,
    ),
    cachePrefixStable: booleanValue(
      raw.cachePrefixStable ?? raw.cache_prefix_stable,
    ),
    collisionDetected: booleanValue(
      raw.collisionDetected ?? raw.collision_detected ?? raw.egressCollision,
    ),
    rawSavedTokens: numeric(raw.rawSavedTokens ?? raw.raw_saved_tokens),
    prefixCacheDestructionLoss: numeric(
      raw.prefixCacheDestructionLoss ?? raw.prefix_cache_destruction_loss,
    ),
    contextAssemblyRetryCost: numeric(
      raw.contextAssemblyRetryCost ?? raw.context_assembly_retry_cost,
    ),
    replayCallCost: numeric(raw.replayCallCost ?? raw.replay_call_cost),
    humanWaitCost: numeric(raw.humanWaitCost ?? raw.human_wait_cost),
    netSavedTokens: numeric(raw.netSavedTokens ?? raw.net_saved_tokens),
    fallbackReason: stringValue(raw.fallbackReason ?? raw.fallback_reason),
    skipReason: stringValue(raw.skipReason ?? raw.skip_reason),
    source: stringValue(raw.source),
    primary: booleanValue(raw.primary),
    timestamp:
      typeof raw.timestamp === "string" || typeof raw.timestamp === "number"
        ? raw.timestamp
        : null,
    createdAt:
      typeof raw.createdAt === "string" || typeof raw.createdAt === "number"
        ? raw.createdAt
        : typeof raw.created_at === "string" ||
            typeof raw.created_at === "number"
          ? raw.created_at
          : null,
  };
}

export function extractObservations(payload: unknown): CompressionObservation[] {
  const root = asRecord(payload);
  const data = asRecord(root?.data);
  const raw = Array.isArray(payload)
    ? payload
    : (root?.events ??
      root?.observations ??
      root?.items ??
      data?.events ??
      data?.observations ??
      data?.items ??
      []);
  if (!Array.isArray(raw)) return [];

  return raw
    .map((item) => {
      const event = asRecord(item);
      if (!event) return null;
      const compression = asRecord(event.compression) ?? event;
      return normalizeObservation({
        ...compression,
        eventId: event.eventId ?? event.event_id,
        flowId: event.flowId ?? event.flow_id,
        workflowId: event.workflowId ?? event.workflow_id,
        nodeId: event.nodeId ?? event.node_id,
        phase: compression.phase ?? event.eventType ?? event.event_type,
        timestamp:
          event.timestamp ?? event.occurredAtMs ?? event.occurred_at_ms,
        savedTokens: compression.savedTokens ?? compression.tokensSaved,
      });
    })
    .filter((value): value is CompressionObservation => value !== null);
}

export async function readCompressionEndpoint(
  path: string,
  unavailableReason = "当前部署未提供可用的上下文压缩观测数据源",
): Promise<unknown> {
  const response = await fetch(path, { credentials: "include" });
  if (response.status === 404 || response.status === 503) {
    return { available: false, reason: unavailableReason };
  }
  if (!response.ok)
    throw new Error(`上下文压缩观测加载失败（HTTP ${response.status}）`);
  return response.json();
}

function readSummary(payload: unknown): Record<string, unknown> {
  const root = asRecord(payload);
  const data = asRecord(root?.data);
  return asRecord(root?.summary) ?? asRecord(data?.summary) ?? {};
}

function summaryNumber(
  summary: Record<string, unknown>,
  keys: string[],
  fallback: number | null,
): number | null {
  for (const key of keys) {
    const value = numeric(summary[key]);
    if (value != null) return value;
  }
  return fallback;
}

function normalizeInstance(value: unknown): CompressionInstanceSummary | null {
  const raw = asRecord(value);
  const flowId = stringValue(raw?.flowId ?? raw?.flow_id);
  if (!flowId) return null;
  const algorithmIds =
    raw?.algorithmIds ?? raw?.algorithm_ids ?? raw?.algorithms;
  return {
    flowId,
    workflowId: stringValue(raw?.workflowId ?? raw?.workflow_id) ?? undefined,
    observed: raw?.observed === undefined ? undefined : Boolean(raw.observed),
    status: stringValue(raw?.status) ?? undefined,
    startedAt: numeric(raw?.startedAt ?? raw?.started_at),
    eventCount: numeric(raw?.eventCount ?? raw?.event_count),
    algorithmIds: Array.isArray(algorithmIds)
      ? algorithmIds
          .slice(0, 20)
          .map(stringValue)
          .filter((value): value is string => value !== null)
      : [],
    inputTokens: numeric(raw?.inputTokens ?? raw?.input_tokens),
    outputTokens: numeric(raw?.outputTokens ?? raw?.output_tokens),
    savedTokens: numeric(
      raw?.savedTokens ??
        raw?.saved_tokens ??
        raw?.tokensSaved ??
        raw?.tokens_saved,
    ),
    averageRatio: numeric(
      raw?.averageRatio ?? raw?.average_ratio ?? raw?.ratio,
    ),
    averageDurationMs: numeric(
      raw?.averageDurationMs ?? raw?.average_duration_ms,
    ),
    effectiveCount: numeric(raw?.effectiveCount ?? raw?.effective_count),
    fallbackCount: numeric(raw?.fallbackCount ?? raw?.fallback_count),
    compressedCount: numeric(raw?.compressedCount ?? raw?.compressed_count),
    lastTimestamp: numeric(raw?.lastTimestamp ?? raw?.last_timestamp),
  };
}

function strictEventSum(
  events: CompressionObservation[],
  read: (event: CompressionObservation) => number | null | undefined,
): number | null {
  if (events.length === 0) return null;
  const values = events.map(read);
  if (values.some((value) => value == null)) return null;
  return values.reduce((sum, value) => sum + (value ?? 0), 0);
}

function buildInstanceFallback(
  events: CompressionObservation[],
): CompressionInstanceSummary[] {
  const byFlow = new Map<string, CompressionObservation[]>();
  for (const event of metricEvents(events)) {
    if (!event.flowId) continue;
    const bucket = byFlow.get(event.flowId) ?? [];
    bucket.push(event);
    byFlow.set(event.flowId, bucket);
  }
  return [...byFlow.entries()]
    .map(([flowId, bucket]) => {
      const ratios = bucket
        .map((event) => event.compressionRatio)
        .filter((value): value is number => value != null);
      const durations = bucket
        .map((event) => event.durationMs)
        .filter((value): value is number => value != null);
      return {
        flowId,
        workflowId: bucket[0]?.workflowId,
        observed: true,
        status: null,
        startedAt: numeric(
          bucket
            .map((event) => event.timestamp ?? event.createdAt)
            .find((value) => value != null),
        ),
        eventCount: bucket.length,
        algorithmIds: [
          ...new Set(
            bucket
              .map((event) => event.algorithmId)
              .filter((value): value is string => Boolean(value)),
          ),
        ],
        inputTokens: strictEventSum(bucket, (event) => event.inputTokens),
        outputTokens: strictEventSum(bucket, (event) => event.outputTokens),
        savedTokens: strictEventSum(bucket, (event) =>
          event.savedTokens ?? (event.inputTokens != null && event.outputTokens != null
            ? Math.max(event.inputTokens - event.outputTokens, 0)
            : null)),
        averageRatio:
          ratios.length > 0
            ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length
            : null,
        averageDurationMs:
          durations.length > 0
            ? durations.reduce((sum, value) => sum + value, 0) /
              durations.length
            : null,
        effectiveCount: bucket.filter(
          (event) => event.effectiveInPrompt === true,
        ).length,
        fallbackCount: bucket.filter((event) => Boolean(event.fallbackReason))
          .length,
        compressedCount: bucket.filter((event) => event.wasCompressed === true)
          .length,
        lastTimestamp: numeric(
          bucket
            .map((event) => event.timestamp ?? event.createdAt)
            .find((value) => value != null),
        ),
      };
    })
    .sort((a, b) => (b.lastTimestamp ?? 0) - (a.lastTimestamp ?? 0));
}

function normalizeAlgorithm(
  value: unknown,
): CompressionAlgorithmSummary | null {
  const raw = asRecord(value);
  const algorithmId = stringValue(
    raw?.algorithmId ?? raw?.algorithm_id ?? raw?.algorithm,
  );
  if (!algorithmId) return null;
  return {
    algorithmId,
    count: numeric(raw?.count),
    flowCount: numeric(raw?.flowCount ?? raw?.flow_count),
    inputTokens: numeric(raw?.inputTokens ?? raw?.input_tokens),
    outputTokens: numeric(raw?.outputTokens ?? raw?.output_tokens),
    savedTokens: numeric(
      raw?.savedTokens ??
        raw?.saved_tokens ??
        raw?.tokensSaved ??
        raw?.tokens_saved,
    ),
    averageRatio: numeric(
      raw?.averageRatio ??
        raw?.average_ratio ??
        raw?.ratio ??
        raw?.compressionRatio ??
        raw?.compression_ratio,
    ),
    averageDurationMs: numeric(
      raw?.averageDurationMs ?? raw?.average_duration_ms,
    ),
    compressedCount: numeric(
      raw?.compressedCount ??
        raw?.compressed_count ??
        raw?.compressedEventCount ??
        raw?.compressed_event_count,
    ),
    effectiveCount: numeric(
      raw?.effectiveCount ??
        raw?.effective_count ??
        raw?.effectiveEventCount ??
        raw?.effective_event_count,
    ),
    fallbackCount: numeric(raw?.fallbackCount ?? raw?.fallback_count),
  };
}

function metricEvents(
  events: CompressionObservation[],
): CompressionObservation[] {
  const primary = events.filter((event) => event.primary === true);
  return primary.length > 0 ? primary : events;
}

function buildAlgorithmFallback(
  events: CompressionObservation[],
): CompressionAlgorithmSummary[] {
  const byAlgorithm = new Map<string, CompressionObservation[]>();
  for (const event of metricEvents(events)) {
    if (!event.algorithmId) continue;
    const bucket = byAlgorithm.get(event.algorithmId) ?? [];
    bucket.push(event);
    byAlgorithm.set(event.algorithmId, bucket);
  }

  return [...byAlgorithm.entries()]
    .map(([algorithmId, bucket]) => {
      const ratios = bucket
        .map((event) => event.compressionRatio)
        .filter((value): value is number => value != null);
      const durations = bucket
        .map((event) => event.durationMs)
        .filter((value): value is number => value != null);
      return {
        algorithmId,
        count: bucket.length,
        flowCount:
          new Set(bucket.map((event) => event.flowId).filter(Boolean)).size ||
          null,
        inputTokens: strictEventSum(bucket, (event) => event.inputTokens),
        outputTokens: strictEventSum(bucket, (event) => event.outputTokens),
        savedTokens: strictEventSum(bucket, (event) =>
          event.savedTokens ?? (event.inputTokens != null && event.outputTokens != null
            ? Math.max(event.inputTokens - event.outputTokens, 0)
            : null)),
        averageRatio:
          ratios.length > 0
            ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length
            : null,
        averageDurationMs:
          durations.length > 0
            ? durations.reduce((sum, value) => sum + value, 0) /
              durations.length
            : null,
        compressedCount: bucket.filter((event) => event.wasCompressed === true)
          .length,
        effectiveCount: bucket.filter(
          (event) => event.effectiveInPrompt === true,
        ).length,
        fallbackCount: bucket.filter((event) => Boolean(event.fallbackReason))
          .length,
      };
    })
    .sort(
      (a, b) =>
        (b.count ?? 0) - (a.count ?? 0) ||
        a.algorithmId.localeCompare(b.algorithmId),
    );
}

function percentile(values: number[], percentileValue: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const index = Math.min(
    sorted.length - 1,
    Math.max(0, Math.ceil(percentileValue * sorted.length) - 1),
  );
  return sorted[index] ?? null;
}

export function buildSummary(
  events: CompressionObservation[],
  payload: unknown,
): CompressionDashboardSummary {
  const summary = readSummary(payload);
  const root = asRecord(payload);
  if (summary.summaryTruncated === undefined && root?.summaryTruncated === true)
    summary.summaryTruncated = true;
  const metricRecords = metricEvents(events);
  const inputTokens = strictEventSum(metricRecords, (event) => event.inputTokens);
  const outputTokens = strictEventSum(metricRecords, (event) => event.outputTokens);
  const savedTokens = strictEventSum(metricRecords, (event) =>
    event.savedTokens ?? (event.inputTokens != null && event.outputTokens != null
      ? Math.max(event.inputTokens - event.outputTokens, 0)
      : null));
  const ratios = metricRecords
    .map((event) => event.compressionRatio)
    .filter((value): value is number => value != null);
  const durations = metricRecords
    .map((event) => event.durationMs)
    .filter((value): value is number => value != null);
  const normalizedAlgorithms = Array.isArray(summary.algorithms)
    ? summary.algorithms
        .map(normalizeAlgorithm)
        .filter((value): value is CompressionAlgorithmSummary => value !== null)
    : [];
  const normalizedInstances = Array.isArray(summary.instances)
    ? summary.instances
        .map(normalizeInstance)
        .filter((value): value is CompressionInstanceSummary => value !== null)
    : [];
  const rawArms = summary.armSummaries ?? summary.arm_summaries;
  const normalizedArms: CompressionArmSummary[] = Array.isArray(rawArms)
    ? rawArms
        .map((value): CompressionArmSummary | null => {
          const raw = asRecord(value);
          const arm = readCompressionArm(raw?.arm);
          if (!raw || !arm) return null;
          return {
            arm,
            eventCount: numeric(raw.eventCount ?? raw.event_count),
            flowCount: numeric(raw.flowCount ?? raw.flow_count),
            inputTokens: numeric(raw.inputTokens ?? raw.input_tokens),
            outputTokens: numeric(raw.outputTokens ?? raw.output_tokens),
            savedTokens: numeric(raw.savedTokens ?? raw.saved_tokens),
            rawSavedTokens: numeric(raw.rawSavedTokens ?? raw.raw_saved_tokens),
            netSavedTokens: numeric(raw.netSavedTokens ?? raw.net_saved_tokens),
            averageRatio: numeric(raw.averageRatio ?? raw.average_ratio),
            averageDurationMs: numeric(
              raw.averageDurationMs ?? raw.average_duration_ms,
            ),
            effectiveCount: numeric(raw.effectiveCount ?? raw.effective_count),
            fallbackCount: numeric(raw.fallbackCount ?? raw.fallback_count),
          };
        })
        .filter((value): value is CompressionArmSummary => value !== null)
    : [];

  const rawSteps = summary.stepSummaries ?? summary.step_summaries;
  const normalizedSteps: CompressionStepSummary[] = Array.isArray(rawSteps)
    ? rawSteps
        .map((value): CompressionStepSummary | null => {
          const raw = asRecord(value);
          if (!raw) return null;
          return {
            stepId: stringValue(raw.stepId ?? raw.step_id) ?? undefined,
            technique: stringValue(raw.technique) ?? undefined,
            count: numeric(raw.count),
            inputTokens: numeric(raw.inputTokens ?? raw.input_tokens),
            outputTokens: numeric(raw.outputTokens ?? raw.output_tokens),
            durationMs: numeric(raw.durationMs ?? raw.duration_ms),
          };
        })
        .filter((value): value is CompressionStepSummary => value !== null)
    : [];
  const rawIntegrity = asRecord(
    summary.evidenceIntegrity ?? summary.evidence_integrity,
  );
  const evidenceIntegrity = rawIntegrity
    ? {
        total: numeric(rawIntegrity.total) ?? 0,
        match: numeric(rawIntegrity.match) ?? 0,
        mismatch: numeric(rawIntegrity.mismatch) ?? 0,
        unavailable: numeric(rawIntegrity.unavailable) ?? 0,
      }
    : undefined;

  const benefits = asRecord(summary.benefits);
  const summaryValue = (camel: string, snake: string): number | null =>
    summaryNumber(
      summary,
      [camel, snake],
      numeric(benefits?.[camel] ?? benefits?.[snake]),
    );

  return {
    eventCount: summaryNumber(
      summary,
      ["eventCount", "event_count"],
      events.length,
    ),
    sourceEventCount: summaryNumber(
      summary,
      ["sourceEventCount", "source_event_count", "eventCount", "event_count"],
      events.length,
    ),
    metricEventCount: summaryNumber(
      summary,
      ["metricEventCount", "metric_event_count"],
      metricRecords.length,
    ),
    flowCount: summaryNumber(
      summary,
      ["flowCount", "flow_count"],
      new Set(events.map((event) => event.flowId).filter(Boolean)).size || null,
    ),
    observedFlowCount: summaryNumber(
      summary,
      ["observedFlowCount", "observed_flow_count"],
      null,
    ),
    unobservedRunCount: summaryNumber(
      summary,
      ["unobservedRunCount", "unobserved_run_count"],
      null,
    ),
    totalRunCount: summaryNumber(
      summary,
      ["totalRunCount", "total_run_count"],
      null,
    ),
    compressedCount: summaryNumber(
      summary,
      ["compressedCount", "compressed_count"],
      metricRecords.filter((event) => event.wasCompressed === true).length,
    ),
    compressedEventCount: summaryNumber(
      summary,
      ["compressedEventCount", "compressed_event_count"],
      metricRecords.filter((event) => event.wasCompressed === true).length,
    ),
    effectiveEventCount: summaryNumber(
      summary,
      ["effectiveEventCount", "effective_event_count"],
      metricRecords.filter((event) => event.effectiveInPrompt === true).length,
    ),
    fallbackCount: summaryNumber(
      summary,
      ["fallbackCount", "fallback_count"],
      metricRecords.filter((event) => Boolean(event.fallbackReason)).length,
    ),
    inputTokens: summaryNumber(
      summary,
      ["inputTokens", "input_tokens"],
      inputTokens,
    ),
    outputTokens: summaryNumber(
      summary,
      ["outputTokens", "output_tokens"],
      outputTokens,
    ),
    savedTokens: summaryNumber(
      summary,
      ["savedTokens", "saved_tokens", "tokensSaved", "tokens_saved"],
      savedTokens,
    ),
    averageRatio: summaryNumber(
      summary,
      ["averageRatio", "average_ratio"],
      ratios.length > 0
        ? ratios.reduce((sum, value) => sum + value, 0) / ratios.length
        : null,
    ),
    averageDurationMs: summaryNumber(
      summary,
      ["averageDurationMs", "average_duration_ms"],
      durations.length > 0
        ? durations.reduce((sum, value) => sum + value, 0) / durations.length
        : null,
    ),
    p50DurationMs: summaryNumber(
      summary,
      ["p50DurationMs", "p50_duration_ms"],
      durations.length > 0 ? percentile(durations, 0.5) : null,
    ),
    p95DurationMs: summaryNumber(
      summary,
      ["p95DurationMs", "p95_duration_ms"],
      durations.length > 0 ? percentile(durations, 0.95) : null,
    ),
    algorithms:
      normalizedAlgorithms.length > 0
        ? normalizedAlgorithms
        : buildAlgorithmFallback(events),
    instances:
      normalizedInstances.length > 0
        ? normalizedInstances
        : buildInstanceFallback(events),
    armSummaries: normalizedArms,
    stepSummaries: normalizedSteps,
    evidenceIntegrity,
    rawSavedTokens: summaryValue("rawSavedTokens", "raw_saved_tokens"),
    prefixCacheDestructionLoss: summaryValue(
      "prefixCacheDestructionLoss",
      "prefix_cache_destruction_loss",
    ),
    contextAssemblyRetryCost: summaryValue(
      "contextAssemblyRetryCost",
      "context_assembly_retry_cost",
    ),
    replayCallCost: summaryValue("replayCallCost", "replay_call_cost"),
    humanWaitCost: summaryValue("humanWaitCost", "human_wait_cost"),
    netSavedTokens: summaryValue("netSavedTokens", "net_saved_tokens"),
    sidecarWriteRate: summaryValue("sidecarWriteRate", "sidecar_write_rate"),
    hostRestoreRate: summaryValue("hostRestoreRate", "host_restore_rate"),
    effectivePromptRate: summaryValue(
      "effectivePromptRate",
      "effective_prompt_rate",
    ),
    protectedReceiptRate: summaryValue(
      "protectedReceiptRate",
      "protected_receipt_rate",
    ),
    egressCollisionRate: summaryValue(
      "egressCollisionRate",
      "egress_collision_rate",
    ),
    summaryTruncated:
      summary.summaryTruncated === true || summary.summary_truncated === true,
  };
}
