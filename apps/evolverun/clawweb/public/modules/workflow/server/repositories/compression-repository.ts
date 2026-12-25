import type { IDatabase } from "@avernet/clawweb-shared/server/db";

export const DEFAULT_COMPRESSION_LIMIT = 100;
export const MAX_COMPRESSION_LIMIT = 500;
export const MAX_COMPRESSION_AGGREGATE_ROWS = 20_000;

export type CompressionEvidence = Record<string, number | boolean | string | string[]>;

export type CompressionInstanceSummary = {
  flowId: string;
  workflowId: string;
  eventCount: number;
  observed: boolean;
  status: string | null;
  startedAt: number | null;
  algorithmIds: string[];
  inputTokens: number;
  outputTokens: number;
  savedTokens: number;
  averageRatio: number | null;
  averageDurationMs: number | null;
  effectiveCount: number;
  fallbackCount: number;
  compressedCount: number;
  lastTimestamp: number | null;
};

export type CompressionAlgorithmSummary = {
  algorithmId: string;
  count: number;
  flowCount: number;
  inputTokens: number;
  outputTokens: number;
  savedTokens: number;
  averageRatio: number | null;
  averageDurationMs: number | null;
  compressedCount: number;
  effectiveCount: number;
  fallbackCount: number;
};

export type CompressionEvent = {
  id: number;
  event_id: string;
  flow_id: string;
  workflow_id: string;
  node_id: string | null;
  event_type: string;
  producer: string;
  event_seq: number;
  occurred_at_ms: number;
  compression: CompressionEvidence;
  eventId: string;
  flowId: string;
  workflowId: string;
  nodeId: string | null;
  timestamp: number;
  [key: string]: unknown;
};

export type CompressionListResult = {
  events: CompressionEvent[];
  limit: number;
  offset: number;
  hasMore: boolean;
};

export type CompressionOverview = CompressionListResult & {
  summaryTruncated: boolean;
  summary: {
    eventCount: number;
    flowCount: number;
    observedFlowCount: number;
    unobservedRunCount: number;
    totalRunCount: number;
    compressedCount: number;
    compressedEventCount: number;
    effectiveEventCount: number;
    fallbackCount: number;
    inputTokens: number;
    outputTokens: number;
    tokensSaved: number;
    savedTokens: number;
    averageRatio: number | null;
    averageDurationMs: number | null;
    p50DurationMs: number | null;
    p95DurationMs: number | null;
    algorithms: CompressionAlgorithmSummary[];
    instances: CompressionInstanceSummary[];
  };
};

export type CompressionListOptions = {
  limit?: number;
  offset?: number;
  workflowId?: string;
  fromMs?: number;
  toMs?: number;
  /** Exact botId:ownerId origins visible to a non-admin viewer. */
  allowedBotOrigins?: string[];
};

type CompressionObservationRow = {
  id: number;
  observation_id: string;
  event_id: string | null;
  event_seq: number | null;
  flow_id: string;
  workflow_id: string;
  node_id: string | null;
  origin_bot_id: string | null;
  producer: string;
  phase: string | null;
  algorithm_id: string;
  algorithm_version: string | null;
  schema_version: string | null;
  status: string;
  input_tokens: number | string | null;
  output_tokens: number | string | null;
  saved_tokens: number | string | null;
  compression_ratio: number | string | null;
  duration_ms: number | string | null;
  input_messages: number | string | null;
  output_messages: number | string | null;
  effective_in_prompt: number | boolean | null;
  was_compressed: number | boolean | null;
  fallback: number | boolean | null;
  fallback_reason: string | null;
  skip_reason: string | null;
  steps_applied_json: string | null;
  occurred_at_ms: number | string;
};

type CompressionEvidenceRow = {
  id: number;
  event_id: string;
  flow_id: string;
  workflow_id: string;
  node_id: string | null;
  event_type: string;
  producer: string;
  event_seq: number;
  occurred_at_ms: number;
  payload_json: string | null;
  origin_bot_id: string | null;
};

type WorkflowRunSummaryRow = {
  flow_id: string;
  workflow_id: string;
  status: string | null;
  started_at: number | string | null;
  origin_bot_id: string | null;
};

type WorkflowRunListResult = {
  runs: WorkflowRunSummaryRow[];
  hasMore: boolean;
};

type SafeSource = "event" | "structuredContext.stats" | "session.summary" | "session.phase";

export type NormalizedSource = {
  values: CompressionEvidence;
  source: SafeSource;
  primary: boolean;
};

const NUMBER_ALIASES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ["inputTokens", ["inputTokens", "input_tokens", "inputTokenCount", "input_token_count", "tokensBefore", "tokens_before", "originalTokens", "original_tokens", "totalInputTokens", "total_input_tokens"]],
  ["outputTokens", ["outputTokens", "output_tokens", "outputTokenCount", "output_token_count", "tokensAfter", "tokens_after", "compressedTokens", "compressed_tokens", "totalOutputTokens", "total_output_tokens"]],
  ["savedTokens", ["savedTokens", "saved_tokens", "tokensSaved", "tokens_saved", "totalSavedTokens", "total_saved_tokens"]],
  ["ratio", ["ratio", "compressionRatio", "compression_ratio"]],
  ["durationMs", ["durationMs", "duration_ms", "elapsedMs", "elapsed_ms", "totalDurationMs", "total_duration_ms"]],
  ["inputMessages", ["inputMessages", "input_messages", "messagesBefore", "messages_before"]],
  ["outputMessages", ["outputMessages", "output_messages", "messagesAfter", "messages_after"]],
  ["messagesSummarized", ["messagesSummarized", "messages_summarized", "turnsSummarized", "turns_summarized"]],
  ["messagesEvicted", ["messagesEvicted", "messages_evicted", "windowEvictedCount", "window_evicted_count"]],
  ["toolResultsCompressed", ["toolResultsCompressed", "tool_results_compressed", "compressedToolResults", "compressed_tool_results"]],
  ["evictedNodeCount", ["evictedNodeCount", "evicted_node_count"]],
  ["truncatedNodeCount", ["truncatedNodeCount", "truncated_node_count"]],
  ["phaseCount", ["phaseCount", "phase_count"]],
  ["compressedPhaseCount", ["compressedPhaseCount", "compressed_phase_count"]],
  ["contextTokens", ["contextTokens", "context_tokens"]],
  ["sessionTokens", ["sessionTokens", "session_tokens"]],
  ["maxTokens", ["maxTokens", "max_tokens", "budgetTokens", "budget_tokens"]],
];

const BOOLEAN_ALIASES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ["warningTriggered", ["warningTriggered", "warning_triggered"]],
  ["wasCompressed", ["wasCompressed", "was_compressed", "compressed", "compressionApplied", "compression_applied"]],
  ["sidecarWritten", ["sidecarWritten", "sidecar_written"]],
  ["effectiveInPrompt", ["effectiveInPrompt", "effective_in_prompt", "effective", "applied"]],
];

const STRING_ALIASES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ["skipReason", ["skipReason", "skip_reason"]],
  ["compactionLevel", ["compactionLevel", "compaction_level"]],
  ["schemaVersion", ["schemaVersion", "schema_version"]],
  ["phase", ["phase", "stage"]],
  ["mode", ["mode"]],
  ["algorithmId", ["algorithmId", "algorithm_id", "algorithm"]],
  ["algorithmVersion", ["algorithmVersion", "algorithm_version"]],
  ["fallbackReason", ["fallbackReason", "fallback_reason"]],
  ["strategy", ["strategy"]],
  ["status", ["status"]],
];

const ARRAY_ALIASES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ["stepsApplied", ["stepsApplied", "steps_applied"]],
  ["rulesApplied", ["rulesApplied", "rules_applied"]],
];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function asRecord(value: unknown): Record<string, unknown> | null {
  if (isRecord(value)) return value;
  if (typeof value !== "string" || value.length > 256_000) return null;
  try {
    const parsed = JSON.parse(value) as unknown;
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function readFirst(source: Record<string, unknown>, aliases: readonly string[]): unknown {
  for (const alias of aliases) {
    if (source[alias] !== undefined && source[alias] !== null) return source[alias];
  }
  return undefined;
}

function finiteNumber(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value))) return Number(value);
  return undefined;
}

function safeString(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 128 || /[\u0000-\u001f\u007f]/u.test(trimmed)) return undefined;
  return trimmed;
}

function safeSchemaVersion(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 100) return String(value);
  return safeString(value);
}

function safeStringArray(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const values = value
    .slice(0, 100)
    .map(safeString)
    .filter((item): item is string => item !== undefined);
  return values;
}

/**
 * Keep only bounded, typed compression metrics. In particular, this does not
 * copy arbitrary nested fields such as prompt, output, session, or summary
 * text into the public response.
 */
function expandMetricRecord(value: unknown, depth = 0): Record<string, unknown> {
  const record = asRecord(value);
  if (!record || depth > 2) return record ?? {};
  return mergeRecords(
    expandMetricRecord(record.stats, depth + 1),
    expandMetricRecord(record.metrics, depth + 1),
    expandMetricRecord(record.compression, depth + 1),
    record,
  );
}

function normalizeSafeMetrics(
  source: Record<string, unknown>,
  phaseFallback?: string,
  schemaVersionFallback?: string,
): CompressionEvidence {
  const metrics = expandMetricRecord(source);
  const result: CompressionEvidence = {};
  for (const [canonical, aliases] of NUMBER_ALIASES) {
    const value = finiteNumber(readFirst(metrics, aliases));
    if (value !== undefined) result[canonical] = value;
  }
  for (const [canonical, aliases] of BOOLEAN_ALIASES) {
    const value = readFirst(metrics, aliases);
    if (typeof value === "boolean") result[canonical] = value;
  }
  for (const [canonical, aliases] of STRING_ALIASES) {
    const value = safeString(readFirst(metrics, aliases));
    if (value !== undefined) result[canonical] = value;
  }
  for (const [canonical, aliases] of ARRAY_ALIASES) {
    const value = safeStringArray(readFirst(metrics, aliases));
    if (value !== undefined && value.length > 0) result[canonical] = value;
  }
  for (const [canonical, aliases] of [["evictedNodeCount", ["evictedNodes", "evicted_nodes"]], ["truncatedNodeCount", ["truncatedNodes", "truncated_nodes"]]] as const) {
    if (result[canonical] !== undefined) continue;
    const value = readFirst(metrics, aliases);
    if (Array.isArray(value)) result[canonical] = value.length;
  }
  if (result.algorithmId === undefined) {
    const pipelineSteps = Array.isArray(result.stepsApplied) && result.stepsApplied.length > 0
      ? result.stepsApplied
      : Array.isArray(result.rulesApplied) && result.rulesApplied.length > 0
        ? result.rulesApplied
        : undefined;
    if (pipelineSteps) {
      const algorithmId = safeString(`pipeline:${pipelineSteps.join("+")}`);
      if (algorithmId) result.algorithmId = algorithmId;
    }
  }
  if (!result.schemaVersion && schemaVersionFallback) {
    const schemaVersion = safeSchemaVersion(schemaVersionFallback);
    if (schemaVersion) result.schemaVersion = schemaVersion;
  }
  if (!result.phase && phaseFallback) {
    const phase = safeString(phaseFallback);
    if (phase) result.phase = phase;
  }
  if (typeof result.ratio === "number") result.compressionRatio = result.ratio;
  return result;
}

function mergeRecords(...values: Array<Record<string, unknown> | null>): Record<string, unknown> {
  return Object.assign({}, ...values.filter((value): value is Record<string, unknown> => value !== null));
}

function hasMetric(values: CompressionEvidence): boolean {
  return Object.keys(values).some((key) => key !== "schemaVersion" && key !== "phase" && key !== "status");
}

function phaseRecord(value: unknown): Record<string, unknown> | null {
  const phase = asRecord(value);
  if (!phase) return null;
  return expandMetricRecord(phase);
}

function phaseEntries(value: unknown): unknown[] {
  if (Array.isArray(value)) return value.slice(0, 100);
  const record = asRecord(value);
  if (!record) return [];

  // A single phase may be encoded as an object, while some producers use a
  // phase-name -> phase-record map. Distinguish those forms without walking
  // arbitrary user content.
  const isSinglePhase = [
    ...NUMBER_ALIASES,
    ...BOOLEAN_ALIASES,
    ...STRING_ALIASES,
    ...ARRAY_ALIASES,
  ].some(([, aliases]) => aliases.some((alias) => record[alias] !== undefined))
    || record.stats !== undefined
    || record.metrics !== undefined
    || record.compression !== undefined;
  if (isSinglePhase) return [record];

  return Object.entries(record)
    .slice(0, 100)
    .map(([name, value]) => {
      const phase = asRecord(value);
      return phase ? { name, ...phase } : { name, value };
    });
}

function flattenCompressionSources(compression: Record<string, unknown>): NormalizedSource[] {
  const structuredContext = asRecord(compression.structuredContext);
  const stats = mergeRecords(asRecord(structuredContext?.stats), asRecord(compression.stats));
  const structuredSession = asRecord(structuredContext?.session);
  const directSession = asRecord(compression.session);
  const session = mergeRecords(directSession, structuredSession);
  const summary = mergeRecords(
    asRecord(session.summary),
    asRecord(session.sessionSummary),
    asRecord(structuredContext?.sessionSummary),
    asRecord(compression.sessionSummary),
  );
  const phases = phaseEntries(
    session.phases
      ?? structuredContext?.phases
      ?? compression.phases
      ?? summary.phases,
  );
  const rootMetrics = expandMetricRecord(compression);
  const schemaVersion = safeSchemaVersion(readFirst(rootMetrics, ["schemaVersion", "schema_version"]));

  const sources: NormalizedSource[] = [];
  const root = normalizeSafeMetrics(compression, undefined, schemaVersion);
  if (hasMetric(root)) sources.push({ values: root, source: "event", primary: false });
  const statsValues = normalizeSafeMetrics(stats, "structuredContext.stats", schemaVersion);
  if (hasMetric(statsValues)) sources.push({ values: statsValues, source: "structuredContext.stats", primary: false });
  const summaryValues = normalizeSafeMetrics(summary, "session.summary", schemaVersion);
  if (hasMetric(summaryValues)) sources.push({ values: summaryValues, source: "session.summary", primary: false });
  for (const item of phases) {
    const record = phaseRecord(item);
    if (!record) continue;
    const phaseName = safeString(readFirst(record, ["phase", "name", "id", "stage"]));
    const values = normalizeSafeMetrics(record, phaseName ?? "session.phase", schemaVersion);
    if (hasMetric(values)) sources.push({ values, source: "session.phase", primary: false });
  }

  // One source is the aggregate for summary metrics. Detail phase events remain
  // visible in the flow timeline but are not double-counted in overview totals.
  let primaryIndex = sources.findIndex((source) => source.source === "event");
  if (primaryIndex < 0) primaryIndex = sources.findIndex((source) => source.source === "structuredContext.stats");
  if (primaryIndex < 0) primaryIndex = sources.findIndex((source) => source.source === "session.summary");
  if (primaryIndex < 0 && sources.length > 0) primaryIndex = 0;
  return sources.map((source, index) => ({ ...source, primary: index === primaryIndex }));
}

/**
 * Normalize the v1 evidence envelope into safe, flat records.
 * Exported so route/repository contract tests can exercise the redaction boundary.
 */
export function normalizeCompressionEvidence(payload: unknown): NormalizedSource[] {
  const root = asRecord(payload);
  const evidence = asRecord(root?.evidence);
  const compression = asRecord(evidence?.compression);
  return compression ? flattenCompressionSources(compression) : [];
}

function numericOrUndefined(value: number | string | null | undefined): number | undefined {
  if (value == null) return undefined;
  const number = typeof value === "number" ? value : Number(value);
  return Number.isFinite(number) ? number : undefined;
}

function booleanOrUndefined(value: number | boolean | null | undefined): boolean | undefined {
  if (value == null) return undefined;
  if (typeof value === "boolean") return value;
  return value !== 0;
}

function parseSteps(value: string | null): string[] | undefined {
  if (!value) return undefined;
  try {
    const parsed = JSON.parse(value) as unknown;
    return safeStringArray(parsed);
  } catch {
    return undefined;
  }
}

function toCompressionObservationEvent(row: CompressionObservationRow): CompressionEvent {
  const inputTokens = numericOrUndefined(row.input_tokens);
  const outputTokens = numericOrUndefined(row.output_tokens);
  const explicitSaved = numericOrUndefined(row.saved_tokens);
  const savedTokens = explicitSaved ?? (inputTokens !== undefined && outputTokens !== undefined
    ? Math.max(inputTokens - outputTokens, 0)
    : undefined);
  const ratio = numericOrUndefined(row.compression_ratio);
  const compression: CompressionEvidence = {
    source: "observation",
    primary: true,
    algorithmId: String(row.algorithm_id),
    ...(row.algorithm_version ? { algorithmVersion: String(row.algorithm_version) } : {}),
    ...(row.schema_version ? { schemaVersion: String(row.schema_version) } : {}),
    ...(row.phase ? { phase: String(row.phase) } : {}),
    status: String(row.status),
    ...(inputTokens !== undefined ? { inputTokens } : {}),
    ...(outputTokens !== undefined ? { outputTokens } : {}),
    ...(savedTokens !== undefined ? { savedTokens } : {}),
    ...(ratio !== undefined ? { ratio, compressionRatio: ratio } : {}),
    ...(numericOrUndefined(row.duration_ms) !== undefined ? { durationMs: numericOrUndefined(row.duration_ms) } : {}),
    ...(numericOrUndefined(row.input_messages) !== undefined ? { inputMessages: numericOrUndefined(row.input_messages) } : {}),
    ...(numericOrUndefined(row.output_messages) !== undefined ? { outputMessages: numericOrUndefined(row.output_messages) } : {}),
    ...(booleanOrUndefined(row.effective_in_prompt) !== undefined ? { effectiveInPrompt: booleanOrUndefined(row.effective_in_prompt) } : {}),
    ...(booleanOrUndefined(row.was_compressed) !== undefined ? { wasCompressed: booleanOrUndefined(row.was_compressed) } : {}),
    ...(booleanOrUndefined(row.fallback) !== undefined ? { fallback: booleanOrUndefined(row.fallback) } : {}),
    ...(row.fallback_reason ? { fallbackReason: String(row.fallback_reason) } : {}),
    ...(row.skip_reason ? { skipReason: String(row.skip_reason) } : {}),
    ...(parseSteps(row.steps_applied_json) ? { stepsApplied: parseSteps(row.steps_applied_json) } : {}),
  };
  const eventId = String(row.event_id ?? row.observation_id);
  const eventSeq = numericOrUndefined(row.event_seq) ?? Number(row.id);
  const timestamp = numericOrUndefined(row.occurred_at_ms) ?? 0;
  return {
    id: Number(row.id),
    event_id: eventId,
    flow_id: String(row.flow_id),
    workflow_id: String(row.workflow_id),
    node_id: row.node_id == null ? null : String(row.node_id),
    event_type: "compression.observation",
    producer: String(row.producer || "clawmind"),
    event_seq: eventSeq,
    occurred_at_ms: timestamp,
    compression,
    ...compression,
    eventId,
    flowId: String(row.flow_id),
    workflowId: String(row.workflow_id),
    nodeId: row.node_id == null ? null : String(row.node_id),
    timestamp,
  };
}

function toCompressionEvents(row: CompressionEvidenceRow): CompressionEvent[] {
  let payload: unknown;
  try {
    payload = row.payload_json ? JSON.parse(row.payload_json) : null;
  } catch {
    return [];
  }
  const sources = normalizeCompressionEvidence(payload);
  return sources.map(({ values, source, primary }, index) => {
    const suffix = index === 0 ? "" : `:${source.replace(/[^a-z0-9]+/gi, "-")}:${index}`;
    const eventId = `${String(row.event_id)}${suffix}`;
    const compression: CompressionEvidence = { ...values, source, primary };
    return {
      id: Number(row.id),
      event_id: eventId,
      flow_id: String(row.flow_id),
      workflow_id: String(row.workflow_id),
      node_id: row.node_id == null ? null : String(row.node_id),
      event_type: String(row.event_type),
      producer: String(row.producer),
      event_seq: Number(row.event_seq),
      occurred_at_ms: Number(row.occurred_at_ms),
      compression,
      ...compression,
      eventId,
      flowId: String(row.flow_id),
      workflowId: String(row.workflow_id),
      nodeId: row.node_id == null ? null : String(row.node_id),
      timestamp: Number(row.occurred_at_ms),
    };
  });
}

export function boundedCompressionLimit(value: unknown, fallback = DEFAULT_COMPRESSION_LIMIT): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback;
  return Math.min(Math.floor(parsed), MAX_COMPRESSION_LIMIT);
}

function boundedOffset(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.min(Math.floor(parsed), 100_000);
}

function addOriginFilter(clauses: string[], params: unknown[], origins: string[] | undefined): void {
  if (origins === undefined) return;
  if (origins.length === 0) {
    clauses.push("1 = 0");
    return;
  }
  const placeholders = origins.map(() => "?").join(", ");
  clauses.push(`(fr.origin_bot_id IS NULL OR fr.origin_bot_id = '' OR fr.origin_bot_id IN (${placeholders}))`);
  params.push(...origins);
}

function compressionEventKey(event: CompressionEvent): string {
  const explicitPhase = typeof event.compression.phase === "string" ? event.compression.phase : "";
  const source = typeof event.compression.source === "string" ? event.compression.source : "";
  const phase = source === "structuredContext.stats"
    ? "structured-context"
    : source === "session.summary"
      ? "session-summary"
      : explicitPhase;
  return `${event.event_id}\u0000${phase}`;
}

function compareCompressionEvents(a: CompressionEvent, b: CompressionEvent, orderBy: string): number {
  const descending = /\bDESC\b/i.test(orderBy);
  const compare = (left: number, right: number): number => left === right ? 0 : left < right ? -1 : 1;
  const byTime = compare(a.occurred_at_ms, b.occurred_at_ms);
  if (byTime !== 0) return descending ? -byTime : byTime;
  const bySequence = compare(a.event_seq, b.event_seq);
  if (bySequence !== 0) return descending ? -bySequence : bySequence;
  const byId = compare(a.id, b.id);
  return descending ? -byId : byId;
}

function metricEvents(events: CompressionEvent[]): CompressionEvent[] {
  const primary = events.filter((event) => event.compression.primary === true);
  return primary.length > 0 ? primary : events;
}

function algorithmMetricEvents(events: CompressionEvent[]): CompressionEvent[] {
  const primary = metricEvents(events);
  const selected = [...primary];
  const primaryAlgorithmsByRow = new Map<number, Set<string>>();
  for (const event of primary) {
    const algorithmId = event.compression.algorithmId;
    if (typeof algorithmId !== "string" || !algorithmId) continue;
    const algorithms = primaryAlgorithmsByRow.get(event.id) ?? new Set<string>();
    algorithms.add(algorithmId);
    primaryAlgorithmsByRow.set(event.id, algorithms);
  }

  for (const event of events) {
    if (event.compression.primary === true) continue;
    const algorithmId = event.compression.algorithmId;
    if (typeof algorithmId !== "string" || !algorithmId) continue;
    // The event/structured stats/session summary sources are aggregate views of
    // one row, so do not count the same algorithm twice. Phase sources are
    // intentionally retained because they represent the algorithm-level steps
    // needed for benchmark comparison.
    if (event.compression.source === "session.phase"
      || !primaryAlgorithmsByRow.get(event.id)?.has(algorithmId)) {
      selected.push(event);
    }
  }
  return selected;
}

function metricNumber(event: CompressionEvent, field: string): number | undefined {
  const value = event.compression[field];
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function ratioOf(event: CompressionEvent): number | undefined {
  return metricNumber(event, "compressionRatio") ?? metricNumber(event, "ratio");
}

function savedTokensOf(event: CompressionEvent): number | undefined {
  const explicit = metricNumber(event, "savedTokens");
  if (explicit !== undefined) return explicit;
  const input = metricNumber(event, "inputTokens");
  const output = metricNumber(event, "outputTokens");
  return input !== undefined && output !== undefined ? Math.max(input - output, 0) : undefined;
}

function average(values: number[]): number | null {
  return values.length > 0 ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
}

function percentile(values: number[], percentileValue: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(percentileValue * sorted.length) - 1));
  return sorted[index] ?? null;
}

function epochMilliseconds(value: number | string | null | undefined): number | null {
  if (value == null) return null;
  const numeric = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(numeric)) return null;
  return numeric < 10_000_000_000 ? numeric * 1000 : numeric;
}

function buildInstanceSummaries(events: CompressionEvent[], runs: WorkflowRunSummaryRow[]): CompressionInstanceSummary[] {
  const byFlow = new Map<string, CompressionEvent[]>();
  for (const event of metricEvents(events)) {
    const bucket = byFlow.get(event.flow_id) ?? [];
    bucket.push(event);
    byFlow.set(event.flow_id, bucket);
  }

  const observed = new Map<string, CompressionInstanceSummary>();
  for (const [flowId, bucket] of byFlow.entries()) {
    const ratios = bucket.map(ratioOf).filter((value): value is number => value !== undefined);
    const durations = bucket.map((event) => metricNumber(event, "durationMs")).filter((value): value is number => value !== undefined);
    const algorithms = [...new Set(bucket
      .map((event) => event.compression.algorithmId)
      .filter((value): value is string => typeof value === "string" && value.length > 0))];
    const timestamps = bucket
      .map((event) => event.occurred_at_ms)
      .filter((value): value is number => Number.isFinite(value));
    observed.set(flowId, {
      flowId,
      workflowId: bucket[0]?.workflow_id ?? "",
      eventCount: bucket.length,
      observed: true,
      status: null,
      startedAt: null,
      algorithmIds: algorithms,
      inputTokens: bucket.reduce((sum, event) => sum + (metricNumber(event, "inputTokens") ?? 0), 0),
      outputTokens: bucket.reduce((sum, event) => sum + (metricNumber(event, "outputTokens") ?? 0), 0),
      savedTokens: bucket.reduce((sum, event) => sum + (savedTokensOf(event) ?? 0), 0),
      averageRatio: average(ratios),
      averageDurationMs: average(durations),
      effectiveCount: bucket.filter((event) => event.compression.effectiveInPrompt === true).length,
      fallbackCount: bucket.filter((event) => typeof event.compression.fallbackReason === "string").length,
      compressedCount: bucket.filter((event) => event.compression.wasCompressed === true).length,
      lastTimestamp: timestamps.length > 0 ? Math.max(...timestamps) : null,
    });
  }

  const instances = new Map<string, CompressionInstanceSummary>();
  for (const run of runs) {
    const flowId = String(run.flow_id);
    const startedAt = epochMilliseconds(run.started_at);
    const metric = observed.get(flowId);
    instances.set(flowId, metric ? {
      ...metric,
      workflowId: String(run.workflow_id ?? metric.workflowId),
      status: safeString(run.status) ?? null,
      startedAt,
      lastTimestamp: metric.lastTimestamp ?? startedAt,
    } : {
      flowId,
      workflowId: String(run.workflow_id ?? ""),
      eventCount: 0,
      observed: false,
      status: safeString(run.status) ?? null,
      startedAt,
      algorithmIds: [],
      inputTokens: 0,
      outputTokens: 0,
      savedTokens: 0,
      averageRatio: null,
      averageDurationMs: null,
      effectiveCount: 0,
      fallbackCount: 0,
      compressedCount: 0,
      lastTimestamp: startedAt,
    });
  }
  for (const [flowId, metric] of observed.entries()) {
    if (!instances.has(flowId)) instances.set(flowId, metric);
  }

  return [...instances.values()]
    .sort((a, b) => (b.lastTimestamp ?? 0) - (a.lastTimestamp ?? 0) || a.flowId.localeCompare(b.flowId));
}

function buildAlgorithmSummaries(events: CompressionEvent[]): CompressionAlgorithmSummary[] {
  const byAlgorithm = new Map<string, CompressionEvent[]>();
  for (const event of algorithmMetricEvents(events)) {
    const algorithmId = event.compression.algorithmId;
    if (typeof algorithmId !== "string" || !algorithmId) continue;
    const bucket = byAlgorithm.get(algorithmId) ?? [];
    bucket.push(event);
    byAlgorithm.set(algorithmId, bucket);
  }
  return [...byAlgorithm.entries()]
    .map(([algorithmId, bucket]) => {
      const ratios = bucket.map(ratioOf).filter((value): value is number => value !== undefined);
      const durations = bucket.map((event) => metricNumber(event, "durationMs")).filter((value): value is number => value !== undefined);
      return {
        algorithmId,
        count: bucket.length,
        flowCount: new Set(bucket.map((event) => event.flow_id)).size,
        inputTokens: bucket.reduce((sum, event) => sum + (metricNumber(event, "inputTokens") ?? 0), 0),
        outputTokens: bucket.reduce((sum, event) => sum + (metricNumber(event, "outputTokens") ?? 0), 0),
        savedTokens: bucket.reduce((sum, event) => sum + (savedTokensOf(event) ?? 0), 0),
        averageRatio: average(ratios),
        averageDurationMs: average(durations),
        compressedCount: bucket.filter((event) => event.compression.wasCompressed === true).length,
        effectiveCount: bucket.filter((event) => event.compression.effectiveInPrompt === true).length,
        fallbackCount: bucket.filter((event) => typeof event.compression.fallbackReason === "string").length,
      };
    })
    .sort((a, b) => b.count - a.count || a.algorithmId.localeCompare(b.algorithmId));
}

export class CompressionRepository {
  constructor(private readonly db: IDatabase) {}

  async listByFlowId(flowId: string, options: CompressionListOptions = {}): Promise<CompressionListResult> {
    const safeFlowId = flowId.trim();
    const limit = boundedCompressionLimit(options.limit);
    const offset = boundedOffset(options.offset);
    if (!safeFlowId) return { events: [], limit, offset, hasMore: false };

    return this.list(
      ["e.flow_id = ?"],
      [safeFlowId],
      limit,
      offset,
      "e.event_seq ASC, e.id ASC",
      options.allowedBotOrigins,
    );
  }

  async listOverview(options: CompressionListOptions = {}): Promise<CompressionOverview> {
    const limit = boundedCompressionLimit(options.limit);
    const offset = boundedOffset(options.offset);
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      clauses.push("e.workflow_id = ?");
      params.push(options.workflowId.trim());
    }
    if (Number.isFinite(options.fromMs)) {
      clauses.push("e.occurred_at_ms >= ?");
      params.push(options.fromMs);
    }
    if (Number.isFinite(options.toMs)) {
      clauses.push("e.occurred_at_ms <= ?");
      params.push(options.toMs);
    }

    const result = await this.list(
      clauses,
      params,
      limit,
      offset,
      "e.occurred_at_ms DESC, e.id DESC",
      options.allowedBotOrigins,
    );
    // The page is used for drill-down payloads. Aggregate metrics must use the
    // full filtered window so the workflow dashboard does not silently become
    // a "latest 100 events" dashboard. The cap is explicit and surfaced to the
    // caller through summaryTruncated for very large windows.
    const aggregateResult = await this.list(
      clauses,
      params,
      MAX_COMPRESSION_AGGREGATE_ROWS,
      0,
      "e.occurred_at_ms DESC, e.id DESC",
      options.allowedBotOrigins,
    );
    const aggregateEvents = aggregateResult.events;
    const events = metricEvents(aggregateEvents);
    const runResult = await this.listWorkflowRuns(options);
    let compressedCount = 0;
    let effectiveEventCount = 0;
    let fallbackCount = 0;
    let inputTokens = 0;
    let outputTokens = 0;
    let savedTokens = 0;
    const ratios: number[] = [];
    const durations: number[] = [];
    for (const event of events) {
      if (event.compression.wasCompressed === true) compressedCount += 1;
      if (event.compression.effectiveInPrompt === true) effectiveEventCount += 1;
      if (typeof event.compression.fallbackReason === "string") fallbackCount += 1;
      inputTokens += metricNumber(event, "inputTokens") ?? 0;
      outputTokens += metricNumber(event, "outputTokens") ?? 0;
      savedTokens += savedTokensOf(event) ?? 0;
      const ratio = ratioOf(event);
      if (ratio !== undefined) ratios.push(ratio);
      const duration = metricNumber(event, "durationMs");
      if (duration !== undefined) durations.push(duration);
    }

    const instances = buildInstanceSummaries(aggregateEvents, runResult.runs);
    const observedFlowCount = instances.filter((instance) => instance.observed).length;
    // flowCount remains the backward-compatible observed-flow count. New callers
    // should use totalRunCount/unobservedRunCount for workflow coverage.
    const totalRunCount = Math.max(runResult.runs.length, observedFlowCount);
    const unobservedRunCount = Math.max(totalRunCount - observedFlowCount, 0);

    return {
      ...result,
      summary: {
        eventCount: aggregateEvents.length,
        flowCount: observedFlowCount,
        observedFlowCount,
        unobservedRunCount,
        totalRunCount,
        compressedCount,
        compressedEventCount: compressedCount,
        effectiveEventCount,
        fallbackCount,
        inputTokens,
        outputTokens,
        tokensSaved: savedTokens,
        savedTokens,
        averageRatio: average(ratios),
        averageDurationMs: average(durations),
        p50DurationMs: percentile(durations, 0.5),
        p95DurationMs: percentile(durations, 0.95),
        algorithms: buildAlgorithmSummaries(aggregateEvents),
        instances,
      },
      summaryTruncated: aggregateResult.hasMore || runResult.hasMore,
    };
  }

  private async listWorkflowRuns(options: CompressionListOptions): Promise<WorkflowRunListResult> {
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      clauses.push("fr.workflow_id = ?");
      params.push(options.workflowId.trim());
    }
    // flow_runs stores epoch seconds in the current schema. The OR branch also
    // accepts legacy/imported rows stored as epoch milliseconds.
    if (Number.isFinite(options.fromMs)) {
      const fromMs = options.fromMs as number;
      const fromSeconds = Math.floor(fromMs / 1000);
      clauses.push("(fr.started_at >= ? OR fr.started_at >= ?)");
      params.push(fromSeconds, fromMs);
    }
    if (Number.isFinite(options.toMs)) {
      const toMs = options.toMs as number;
      const toSeconds = Math.ceil(toMs / 1000);
      clauses.push("(fr.started_at <= ? OR fr.started_at <= ?)");
      params.push(toSeconds, toMs);
    }
    addOriginFilter(clauses, params, options.allowedBotOrigins);
    const where = clauses.length > 0 ? ` WHERE ${clauses.join(" AND ")}` : "";
    const rows = await this.db.query<WorkflowRunSummaryRow>(
      `SELECT fr.flow_id, fr.workflow_id, fr.status, fr.started_at, fr.origin_bot_id
       FROM flow_runs fr${where}
       ORDER BY fr.started_at DESC, fr.flow_id DESC
       LIMIT ?`,
      [...params, MAX_COMPRESSION_AGGREGATE_ROWS + 1],
    );
    return {
      runs: rows.slice(0, MAX_COMPRESSION_AGGREGATE_ROWS),
      hasMore: rows.length > MAX_COMPRESSION_AGGREGATE_ROWS,
    };
  }

  private async queryObservations(
    clauses: string[],
    params: unknown[],
    orderBy: string,
    limit: number,
    offset: number,
  ): Promise<CompressionObservationRow[] | null> {
    try {
      const observationClauses = clauses.map((clause) => clause
        .replace(/\be\.flow_id\b/g, "o.flow_id")
        .replace(/\be\.workflow_id\b/g, "o.workflow_id")
        .replace(/\be\.occurred_at_ms\b/g, "o.occurred_at_ms")
        .replace(/\bfr\.origin_bot_id\b/g, "o.origin_bot_id"));
      const where = observationClauses.length > 0 ? ` WHERE ${observationClauses.join(" AND ")}` : "";
      const observationOrder = orderBy
        .replace(/\be\.occurred_at_ms\b/g, "o.occurred_at_ms")
        .replace(/\be\.event_seq\b/g, "COALESCE(o.event_seq, o.id)")
        .replace(/\be\.id\b/g, "o.id");
      return await this.db.query<CompressionObservationRow>(
        `SELECT o.id, o.observation_id, o.event_id, o.event_seq, o.flow_id, o.workflow_id, o.node_id,
                o.origin_bot_id, o.producer, o.phase, o.algorithm_id, o.algorithm_version,
                o.schema_version, o.status, o.input_tokens, o.output_tokens, o.saved_tokens,
                o.compression_ratio, o.duration_ms, o.input_messages, o.output_messages,
                o.effective_in_prompt, o.was_compressed, o.fallback, o.fallback_reason,
                o.skip_reason, o.steps_applied_json, o.occurred_at_ms
         FROM workflow_compression_observations o${where}
         ORDER BY ${observationOrder} LIMIT ? OFFSET ?`,
        [...params, limit + 1, offset],
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      // Old environments may not have received the already-executed DDL yet.
      // Treat only missing-table errors as a compatibility fallback; surface
      // permission/SQL errors instead of silently hiding observability data.
      if (/no such table|doesn't exist|does not exist|unknown table|table .*not found/i.test(message)) return null;
      throw error;
    }
  }

  private async list(
    clauses: string[],
    params: unknown[],
    limit: number,
    offset: number,
    orderBy: string,
    allowedBotOrigins?: string[],
  ): Promise<CompressionListResult> {
    try {
      const queryClauses = [...clauses];
      const queryParams = [...params];
      addOriginFilter(queryClauses, queryParams, allowedBotOrigins);
      const where = queryClauses.length > 0 ? ` WHERE ${queryClauses.join(" AND ")}` : "";
      const fetchLimit = Math.min(limit + offset + 1, 100_001);
      const observationRows = await this.queryObservations(queryClauses, queryParams, orderBy, fetchLimit, 0);
      const hasValidObservationShape = observationRows !== null
        && observationRows.every((row) => typeof row.observation_id === "string" && row.observation_id.length > 0
          && typeof row.algorithm_id === "string" && row.algorithm_id.length > 0);

      // If the projection table is unavailable (or returned an unexpected
      // shape), preserve the original evidence-only behavior. This keeps old
      // ClawWeb deployments readable while the new table rolls out.
      if (!hasValidObservationShape) {
        const rows = await this.db.query<CompressionEvidenceRow>(
          `SELECT e.id, e.event_id, e.flow_id, e.workflow_id, e.node_id, e.event_type, e.producer,
                  e.event_seq, e.occurred_at_ms, e.payload_json, fr.origin_bot_id
           FROM workflow_run_evidence_events e
           LEFT JOIN flow_runs fr ON fr.flow_id = e.flow_id${where}
           ORDER BY ${orderBy} LIMIT ? OFFSET ?`,
          [...queryParams, limit + 1, offset],
        );
        return {
          events: rows.slice(0, limit).flatMap(toCompressionEvents),
          limit,
          offset,
          hasMore: rows.length > limit,
        };
      }

      // Read both sources during migration. New observations win for the
      // same event/phase; legacy evidence remains as a supplement
      // for history that has not yet been projected into the new table.
      const observationEvents = observationRows.map(toCompressionObservationEvent);
      const evidenceRows = await this.db.query<CompressionEvidenceRow>(
        `SELECT e.id, e.event_id, e.flow_id, e.workflow_id, e.node_id, e.event_type, e.producer,
                e.event_seq, e.occurred_at_ms, e.payload_json, fr.origin_bot_id
         FROM workflow_run_evidence_events e
         LEFT JOIN flow_runs fr ON fr.flow_id = e.flow_id${where}
         ORDER BY ${orderBy} LIMIT ? OFFSET ?`,
        [...queryParams, fetchLimit + 1, 0],
      );
      const evidenceEvents = evidenceRows.flatMap(toCompressionEvents);
      const observationKeys = new Set(observationEvents.map(compressionEventKey));
      const merged = observationEvents
        .concat(evidenceEvents.filter((event) => !observationKeys.has(compressionEventKey(event))))
        .sort((a, b) => compareCompressionEvents(a, b, orderBy));
      const events = merged.slice(offset, offset + limit);
      return {
        events,
        limit,
        offset,
        hasMore: observationRows.length > fetchLimit
          || evidenceRows.length > fetchLimit
          || merged.length > offset + limit,
      };
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      console.warn(`[db] CompressionRepository.list failed: ${message}`);
      throw error;
    }
  }
}
