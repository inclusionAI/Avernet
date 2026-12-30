import { readCompressionSteps } from "../../shared/compression-step-observation.js";
import type { CompressionEvent, CompressionEvidence } from "./compression-repository.js";
import { readCompressionArm } from "../../shared/compression-arm.js";
import {
  COMPRESSION_FIELD_LAYERS, MAX_COMPRESSION_EVIDENCE_FIELDS, readCompressionFieldParity,
} from "../../shared/compression-field-parity.js";

export type CompressionObservationRow = {
  id: number;
  observation_id: string;
  event_id: string | null;
  event_seq: number | null;
  flow_id: string;
  workflow_id: string;
  node_id: string | null;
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
  steps_applied_json: unknown;
  metadata_json: unknown;
  occurred_at_ms: number | string;
};

export type CompressionEvidenceRow = {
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
};

type SafeSource = "event" | "structuredContext.stats" | "session.summary" | "session.phase";

export type NormalizedSource = {
  values: CompressionEvidence;
  source: SafeSource;
  hasMetrics: boolean;
  hasOutcome?: boolean;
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
  ["rawSavedTokens", ["rawSavedTokens", "raw_saved_tokens"]],
  ["prefixCacheDestructionLoss", ["prefixCacheDestructionLoss", "prefix_cache_destruction_loss"]],
  ["contextAssemblyRetryCost", ["contextAssemblyRetryCost", "context_assembly_retry_cost"]],
  ["replayCallCost", ["replayCallCost", "replay_call_cost"]],
  ["humanWaitCost", ["humanWaitCost", "human_wait_cost"]],
  ["netSavedTokens", ["netSavedTokens", "net_saved_tokens"]],
];

const BOOLEAN_ALIASES: ReadonlyArray<readonly [string, readonly string[]]> = [
  ["fallback", ["fallback", "isFallback"]],
  ["warningTriggered", ["warningTriggered", "warning_triggered"]],
  ["wasCompressed", ["wasCompressed", "was_compressed", "compressed", "compressionApplied", "compression_applied"]],
  ["sidecarWritten", ["sidecarWritten", "sidecar_written"]],
  ["effectiveInPrompt", ["effectiveInPrompt", "effective_in_prompt", "effective", "applied"]],
  ["hostRestoredAsHistory", ["hostRestoredAsHistory", "host_restored_as_history"]],
  ["restoredAsSessionHistory", ["restoredAsSessionHistory", "restored_as_session_history"]],
  ["cachePrefixStable", ["cachePrefixStable", "cache_prefix_stable"]],
  ["protectedReceipt", ["protectedReceipt", "protected_receipt"]],
  ["collisionDetected", ["collisionDetected", "collision_detected", "egressCollision", "egress_collision"]],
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

export function safeString(value: unknown, maxLength = 128): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLength || /[\u0000-\u001f\u007f]/u.test(trimmed)) return undefined;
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
    .map((item) => safeString(item))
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
  return Object.assign(Object.create(null), ...values.filter((value): value is Record<string, unknown> => value !== null));
}

function hasMetric(values: CompressionEvidence): boolean {
  return Object.keys(values).some((key) => key !== "schemaVersion" && key !== "phase" && key !== "status");
}

function primarySourceIndex(sources: ReadonlyArray<{ hasMetrics: boolean; hasOutcome?: boolean }>): number {
  const metrics = sources.findIndex((source) => source.hasMetrics);
  return metrics >= 0 ? metrics : sources.findIndex((source) => source.hasOutcome);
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

const CRITICAL_FIELD_KEYS = ["field", "consumer", "status", "layerDigests"];
const CRITICAL_FIELD_DIGEST = /^[a-f0-9]{64}$/u;

/** Compare only within this observation, and never copy the producer's digests. */
function readEvidenceFields(value: unknown): ReturnType<typeof readCompressionFieldParity> {
  if (!Array.isArray(value)) return [];
  const rows = value.slice(0, MAX_COMPRESSION_EVIDENCE_FIELDS).flatMap((row: unknown) => {
    if (!isRecord(row) || Object.keys(row).some((key) => !CRITICAL_FIELD_KEYS.includes(key))) return [];
    const { field, consumer, status, layerDigests } = row;
    if (!isRecord(layerDigests) || Object.entries(layerDigests).some(([layer, digest]) =>
      !COMPRESSION_FIELD_LAYERS.some((known) => known === layer)
      || typeof digest !== "string" || !CRITICAL_FIELD_DIGEST.test(digest))) return [];

    const missingLayers = COMPRESSION_FIELD_LAYERS.filter((layer) => !Object.hasOwn(layerDigests, layer));
    const { structured, prompt, finalRequest } = layerDigests;
    const observed = missingLayers.length > 0 ? "unavailable"
      : structured === prompt && prompt === finalRequest ? "match" : "mismatch";
    if (status !== observed) return [];
    return [{ field, ...(Object.hasOwn(row, "consumer") ? { consumer } : {}), status, missingLayers }];
  });
  return readCompressionFieldParity(rows);
}

function flattenCompressionSources(compression: Record<string, unknown>, includeDetailMetadata: boolean): NormalizedSource[] {
  const structuredContext = asRecord(compression.structuredContext);
  const structuredStats = asRecord(structuredContext?.stats);
  const arm = readCompressionArm(structuredStats?.arm);
  // An arm labels canonical stats only. Unlabeled legacy stats must not fill
  // holes in that observation's metrics or create a labeled observation.
  const stats = arm !== undefined && structuredStats
    ? structuredStats : mergeRecords(structuredStats, asRecord(compression.stats));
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

  const sources: Array<Omit<NormalizedSource, "primary">> = [];
  const root = normalizeSafeMetrics(compression, undefined, schemaVersion);
  if (hasMetric(root)) sources.push({ values: root, source: "event", hasMetrics: true });
  const statsValues = normalizeSafeMetrics(stats, "structuredContext.stats", schemaVersion);
  // Retain explicit outcomes even when token counts are absent. In particular,
  // the projection's default "observed" is not a reported compression outcome.
  const outcome = statsValues.status ?? safeString(stats.action);
  const hasReportedOutcome = outcome === "compressed" || outcome === "skipped" || outcome === "fallback"
    || outcome === "failed" || outcome === "error";
  if (hasReportedOutcome) statsValues.status = outcome;
  const statsHaveMetrics = hasMetric(statsValues);
  // Even overview reads need to reconcile an evidence-only source with its
  // projection; whether details are returned must not change metric selection.
  const evidenceFields = includeDetailMetadata || !statsHaveMetrics
    ? readEvidenceFields(structuredStats?.evidence ?? structuredStats?.evidenceCritical ?? structuredStats?.evidence_critical)
    : [];
  // Valid evidence is an observation even without measurements. A bare arm
  // marker is not; an arm on valid evidence still contributes missing metrics.
  if (statsHaveMetrics || hasReportedOutcome || evidenceFields.length > 0) {
    if (includeDetailMetadata) {
      const steps = readCompressionSteps(structuredStats?.steps);
      if (steps.length) statsValues.steps = steps;
      if (evidenceFields.length) statsValues.evidenceFields = evidenceFields;
    }
    if (arm !== undefined) statsValues.arm = arm;
    sources.push({ values: statsValues, source: "structuredContext.stats", hasMetrics: statsHaveMetrics, hasOutcome: hasReportedOutcome });
  }
  const summaryValues = normalizeSafeMetrics(summary, "session.summary", schemaVersion);
  if (hasMetric(summaryValues)) sources.push({ values: summaryValues, source: "session.summary", hasMetrics: true });
  for (const item of phases) {
    const record = phaseRecord(item);
    if (!record) continue;
    const phaseName = safeString(readFirst(record, ["phase", "name", "id", "stage"]));
    const values = normalizeSafeMetrics(record, phaseName ?? "session.phase", schemaVersion);
    if (hasMetric(values)) {
      const metadata = phaseLabels(record);
      const phaseSource = phaseLabel(record.source);
      if (phaseSource) metadata.phaseSource = phaseSource;
      sources.push({ values: { ...values, ...metadata }, source: "session.phase", hasMetrics: true });
    }
  }

  // The first metric source represents the envelope in overall totals.
  const primaryIndex = primarySourceIndex(sources);
  return sources.map((source, index) => ({ ...source, primary: index === primaryIndex }));
}

/**
 * Normalize the v1 evidence envelope into safe, flat records.
 * Exported so route/repository contract tests can exercise the redaction boundary.
 */
export function normalizeCompressionEvidence(payload: unknown, includeDetailMetadata = true): NormalizedSource[] {
  const root = asRecord(payload);
  const evidence = asRecord(root?.evidence);
  const compression = asRecord(evidence?.compression);
  return compression ? flattenCompressionSources(compression, includeDetailMetadata) : [];
}

function phaseLabel(value: unknown): string | undefined {
  const label = safeString(value, 80);
  return label && /^[a-z0-9_.:/-]+$/i.test(label) ? label : undefined;
}

function phaseLabels(record: Record<string, unknown>): CompressionEvidence {
  const labels: CompressionEvidence = {};
  for (const key of ["kind", "hook", "action", "phaseSource"] as const) {
    const value = phaseLabel(record[key]);
    if (value) labels[key] = value;
  }
  return labels;
}

type Source = SafeSource | "observation";
const sourcePriority: Record<Source, number> = {
  event: 0, "structuredContext.stats": 1, "session.summary": 2, observation: 3, "session.phase": 4,
};

function observationSource(metadata: Record<string, unknown>, phase: string | undefined): Source {
  switch (metadata.source) {
    case "event": case "structuredContext.stats": case "session.summary": case "session.phase":
      return metadata.source;
    default:
      // Older writers used the phase producer in metadata.source instead of the source class.
      if (phaseLabel(metadata.source)) return "session.phase";
      if (phase === "structured-context") return "structuredContext.stats";
      if (phase === "session-summary") return "session.summary";
      return phase && phase !== "compression" ? "session.phase" : "observation";
  }
}

function toObservationSource(row: CompressionObservationRow): { source: Source; values: CompressionEvidence } {
  const metadata = asRecord(row.metadata_json) ?? {};
  const phase = safeString(row.phase);
  const source = observationSource(metadata, phase);
  const values: CompressionEvidence = {
    ...normalizeSafeMetrics(metadata, phase ?? undefined, row.schema_version ?? undefined),
    ...(source === "session.phase" ? phaseLabels(metadata) : {}),
  };
  const metadataSteps = readCompressionSteps(metadata.steps);
  if (metadataSteps.length) values.steps = metadataSteps;
  if (source === "session.phase" && metadata.source !== "session.phase") {
    const phaseSource = phaseLabel(metadata.source);
    if (phaseSource) values.phaseSource = phaseSource;
  }
  for (const [key, value, maxLength] of [
    ["phase", phase, 128], ["algorithmId", row.algorithm_id, 128], ["algorithmVersion", row.algorithm_version, 128],
    ["schemaVersion", row.schema_version, 128], ["status", row.status, 32],
    ["fallbackReason", row.fallback_reason, 255], ["skipReason", row.skip_reason, 255],
  ] as const) {
    const label = safeString(value, maxLength);
    if (label) values[key] = label;
  }
  for (const [key, value] of [
    ["inputTokens", row.input_tokens], ["outputTokens", row.output_tokens], ["savedTokens", row.saved_tokens],
    ["ratio", row.compression_ratio], ["durationMs", row.duration_ms],
    ["inputMessages", row.input_messages], ["outputMessages", row.output_messages],
  ] as const) {
    const numeric = finiteNumber(value);
    if (numeric !== undefined && numeric >= 0) values[key] = numeric;
  }
  if (values.ratio !== undefined) values.compressionRatio = values.ratio;
  for (const [key, value] of [
    ["wasCompressed", row.was_compressed], ["effectiveInPrompt", row.effective_in_prompt], ["fallback", row.fallback],
  ] as const) {
    if (value === true || value === 1) values[key] = true;
    if (value === false || value === 0) values[key] = false;
  }
  let steps: unknown = row.steps_applied_json;
  if (typeof steps === "string" && steps.length <= 16_000) {
    try { steps = JSON.parse(steps) as unknown; } catch { steps = undefined; }
  }
  const stepsApplied = safeStringArray(steps);
  if (stepsApplied?.length) values.stepsApplied = stepsApplied;
  return { source, values };
}

export type CompressionOrder = "flow" | "overview";
export type CompressionRawRow = CompressionEvidenceRow | CompressionObservationRow;

function isObservation(row: CompressionRawRow): row is CompressionObservationRow {
  return "observation_id" in row;
}

const eventSequence = (row: CompressionRawRow): number => Number(row.event_seq ?? row.id);
const timestamp = (row: CompressionRawRow): number => Number(row.occurred_at_ms);
const evidenceId = (row: CompressionRawRow): string => row.event_id ?? "";
const standaloneId = (row: CompressionRawRow): string => isObservation(row) && row.event_id === null ? row.observation_id : "";

/** Compare the shared SQL sort tuple without the storage row ID (phase rows share an envelope). */
export function compareEnvelopes(a: CompressionRawRow, b: CompressionRawRow, order: CompressionOrder): number {
  const seq = eventSequence(a) - eventSequence(b);
  const time = timestamp(a) - timestamp(b);
  const compare = (left: string, right: string) => left === right ? 0 : Buffer.compare(Buffer.from(left), Buffer.from(right));
  return (order === "flow" ? seq || time : -time || -seq)
    || compare(a.flow_id, b.flow_id) || compare(a.workflow_id, b.workflow_id)
    || compare(evidenceId(a), evidenceId(b)) || compare(standaloneId(a), standaloneId(b));
}

const envelope = Symbol("compression envelope");
const evidenceOnly = Symbol("compression source without metrics or outcome");
const structuredFallback = Symbol("reported structured fallback for the envelope");
const journalArm = Symbol("canonical compression arm metrics");
export type ReadCompressionEvent = CompressionEvent & {
  [envelope]: string;
  [evidenceOnly]: boolean;
  [structuredFallback]: boolean;
  [journalArm]?: CompressionEvidence;
};
export const envelopeOf = (event: ReadCompressionEvent): string => event[envelope];
export const isEvidenceOnly = (event: ReadCompressionEvent): boolean => event[evidenceOnly];
export const hasStructuredFallback = (event: ReadCompressionEvent): boolean => event[structuredFallback];
export const journalArmOf = (event: ReadCompressionEvent): CompressionEvidence | undefined => event[journalArm];

function phaseKey(phase: CompressionEvidence[string] | undefined): string {
  return phase === "session.phase" || (typeof phase === "string" && /^session-phase-\d+$/.test(phase)) ? "" : String(phase ?? "");
}

type Entry = {
  source: Source;
  values: CompressionEvidence;
  row: CompressionRawRow;
  eventId: string;
  hasMetrics: boolean;
  hasOutcome?: boolean;
  journalArmMetrics?: CompressionEvidence;
};

function readEvidence(payload: unknown, includeDetailMetadata: boolean): NormalizedSource[] {
  // The journal stores the full envelope, which can legally exceed the limit
  // applied to nested string-encoded metric records.
  try {
    return normalizeCompressionEvidence(typeof payload === "string" ? JSON.parse(payload) : payload, includeDetailMetadata);
  } catch {
    return [];
  }
}

function matchLegacy(entries: Entry[], source: Source, values: CompressionEvidence): Entry | undefined {
  const matches = entries.filter((entry) => !isObservation(entry.row) && entry.source === source
    && (source !== "session.phase" || phaseKey(entry.values.phase) === phaseKey(values.phase)));
  if (matches.length <= 1) return matches[0];
  // Repeated phases from different algorithms may be only partly projected.
  // Do not overwrite a different algorithm's legacy entry when ambiguous.
  return matches.find((entry) => entry.values.algorithmId === values.algorithmId
      && entry.values.algorithmVersion === values.algorithmVersion)
    ?? matches.find((entry) => entry.values.algorithmId === values.algorithmId);
}

export function mergeCompressionEvents(
  rows: CompressionRawRow[],
  order: CompressionOrder,
  options: { includeArm?: boolean; includeDetailMetadata?: boolean } = {},
): ReadCompressionEvent[] {
  const groups = new Map<string, { anchor: CompressionRawRow; entries: Entry[] }>();
  const includeArm = options.includeArm === true;
  const includeDetailMetadata = options.includeDetailMetadata ?? order === "flow";
  // Process evidence first so a projection can replace its matching entry in place.
  for (const row of rows) {
    const key = JSON.stringify([row.flow_id, row.workflow_id, evidenceId(row), standaloneId(row)]);
    const group = groups.get(key) ?? { anchor: row, entries: [] };
    groups.set(key, group);
    if (!isObservation(row)) {
      let metricIndex = 0;
      for (const { source, values, hasMetrics, hasOutcome } of readEvidence(row.payload_json, includeDetailMetadata)) {
        // Adding detail-only metadata must not renumber the existing metric events.
        const eventId = hasMetrics
          ? (metricIndex === 0 ? row.event_id : `${row.event_id}:${source.replace(/[^a-z0-9]+/gi, "-")}:${metricIndex}`)
          : `${row.event_id}:structuredContext-stats:${hasOutcome ? "outcome" : "evidence"}`;
        if (hasMetrics) metricIndex += 1;
        group.entries.push({
          source, values, hasMetrics, hasOutcome, row, eventId,
          // A matching projection may fill holes from outer envelope metrics.
          // Keep canonical arm evidence separate from these legacy read values.
          journalArmMetrics: includeArm && readCompressionArm(values.arm) ? values : undefined,
        });
      }
      continue;
    }
    const { source, values } = toObservationSource(row);
    const eventId = `compression-observation:${row.observation_id}`;
    // Consume at most one legacy entry per projection. Repeated same-name
    // phases are legitimate and must retain both their metrics and metadata.
    const match = matchLegacy(group.entries, source, values);
    if (match) {
      match.row = row;
      if (match.hasMetrics) {
        match.values = { ...match.values, ...values, ...(match.hasOutcome ? { status: match.values.status } : {}) };
      } else {
        // A projection can copy tokens and algorithm labels from the envelope.
        // A canonical source without measurements must not inherit them.
        match.eventId = eventId;
      }
    } else {
      group.entries.push({ source, values, hasMetrics: true, row, eventId });
    }
  }

  return [...groups.entries()].sort(([, a], [, b]) => compareEnvelopes(a.anchor, b.anchor, order))
    .flatMap(([key, { anchor, entries }]) => {
      entries.sort((a, b) => sourcePriority[a.source] - sourcePriority[b.source]);
      const primaryIndex = primarySourceIndex(entries);
      const fellBack = entries.some((entry) => entry.hasOutcome && entry.values.status === "fallback");
      return entries.map(({ source, values, row, eventId, hasMetrics, hasOutcome, journalArmMetrics }, index): ReadCompressionEvent => {
        const compression: CompressionEvidence = { ...values, source, primary: index === primaryIndex };
        if (order === "overview" && !includeArm) delete compression.arm;
        return {
          [envelope]: key,
          [evidenceOnly]: !hasMetrics && !hasOutcome,
          [structuredFallback]: index === primaryIndex && fellBack,
          [journalArm]: journalArmMetrics,
          id: Number(row.id), event_id: eventId, flow_id: row.flow_id, workflow_id: row.workflow_id, node_id: row.node_id,
          event_type: isObservation(row) ? "compression.observation" : row.event_type,
          producer: row.producer, event_seq: eventSequence(anchor), occurred_at_ms: timestamp(anchor),
          compression, ...compression, eventId, flowId: row.flow_id, workflowId: row.workflow_id,
          nodeId: row.node_id, timestamp: timestamp(anchor),
        };
      });
    });
}
