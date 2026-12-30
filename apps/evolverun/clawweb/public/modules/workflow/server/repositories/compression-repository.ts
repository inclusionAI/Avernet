import type { CompressionStepObservation } from "../../shared/compression-step-observation.js";
import type { CompressionFieldParity } from "../../shared/compression-field-parity.js";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { CompressionStep } from "@avernet/clawweb-shared/server/compression-steps";
import { exactText } from "@avernet/clawweb-shared/server/db/exact-text";
import {
  compareEnvelopes, envelopeOf, hasStructuredFallback, isEvidenceOnly, journalArmOf, mergeCompressionEvents, safeString,
  type CompressionEvidenceRow, type CompressionObservationRow, type CompressionOrder,
  type CompressionRawRow, type ReadCompressionEvent,
} from "./compression-read-events.js";
import { runViewGrantsSql } from "./run-view-grants-sql.js";

export { normalizeCompressionEvidence, type NormalizedSource } from "./compression-read-events.js";

export const DEFAULT_COMPRESSION_LIMIT = 100;
export const MAX_COMPRESSION_LIMIT = 500;
export const MAX_COMPRESSION_AGGREGATE_ROWS = 20_000;

export type CompressionEvidence = Record<
  string,
  | number
  | boolean
  | string
  | string[]
  | CompressionStep[]
  | CompressionStepObservation[]
  | CompressionFieldParity[]
> & { evidenceFields?: CompressionFieldParity[] };

export type CompressionInstanceSummary = {
  flowId: string;
  workflowId: string;
  /** Distinct observed envelopes, even when they only carry valid parity evidence. */
  eventCount: number;
  observed: boolean;
  status: string | null;
  startedAt: number | null;
  algorithmIds: string[];
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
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
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  averageRatio: number | null;
  averageDurationMs: number | null;
  compressedCount: number;
  effectiveCount: number;
  fallbackCount: number;
};

export type CompressionArmSummary = {
  arm: "baseline" | "experiment";
  eventCount: number;
  flowCount: number;
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  rawSavedTokens: number | null;
  netSavedTokens: number | null;
  averageRatio: number | null;
  averageDurationMs: number | null;
  effectiveCount: number;
  fallbackCount: number;
};

export type CompressionStepSummary = {
  stepId: string | null;
  technique: string | null;
  count: number;
  inputTokens: number | null;
  outputTokens: number | null;
  durationMs: number | null;
};

export type CompressionEvidenceIntegritySummary = {
  total: number;
  match: number;
  mismatch: number;
  unavailable: number;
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
  evidenceFields?: CompressionFieldParity[];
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
    /** Normalized metric and outcome sources, including non-primary phases. */
    sourceEventCount: number;
    /** Primary events used by legacy metric totals. */
    metricEventCount: number;
    flowCount: number;
    observedFlowCount: number;
    unobservedRunCount: number;
    totalRunCount: number;
    compressedCount: number;
    compressedEventCount: number;
    effectiveEventCount: number;
    fallbackCount: number;
    inputTokens: number | null;
    outputTokens: number | null;
    tokensSaved: number | null;
    savedTokens: number | null;
    averageRatio: number | null;
    averageDurationMs: number | null;
    p50DurationMs: number | null;
    p95DurationMs: number | null;
    algorithms: CompressionAlgorithmSummary[];
    instances: CompressionInstanceSummary[];
    armSummaries: CompressionArmSummary[];
    stepSummaries: CompressionStepSummary[];
    evidenceIntegrity: CompressionEvidenceIntegritySummary;
    rawSavedTokens: number | null;
    prefixCacheDestructionLoss: number | null;
    contextAssemblyRetryCost: number | null;
    replayCallCost: number | null;
    humanWaitCost: number | null;
    netSavedTokens: number | null;
    sidecarWriteRate: number | null;
    hostRestoreRate: number | null;
    effectivePromptRate: number | null;
    protectedReceiptRate: number | null;
    egressCollisionRate: number | null;
  };
};

export type CompressionListOptions = {
  limit?: number;
  offset?: number;
  workflowId?: string;
  fromMs?: number;
  toMs?: number;
  /** Bot/Owner run-view grants: botId:ownerId, or botId:* for an explicit all-owner grant. */
  allowedBotOrigins?: string[];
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

function metricEvents(events: ReadCompressionEvent[]): ReadCompressionEvent[] {
  return events.filter((event) => event.compression.primary === true);
}

function algorithmMetricEvents(events: ReadCompressionEvent[]): ReadCompressionEvent[] {
  const primary = metricEvents(events);
  const selected = [...primary];
  const aggregateAlgorithms = new Map<string, Set<string>>();
  for (const event of primary) {
    const algorithmId = event.compression.algorithmId;
    if (typeof algorithmId !== "string" || !algorithmId) continue;
    const algorithms = aggregateAlgorithms.get(envelopeOf(event)) ?? new Set<string>();
    algorithms.add(algorithmId);
    aggregateAlgorithms.set(envelopeOf(event), algorithms);
  }

  for (const event of events) {
    if (event.compression.primary === true) continue;
    const algorithmId = event.compression.algorithmId;
    if (typeof algorithmId !== "string" || !algorithmId) continue;
    // The event/structured stats/session summary sources are aggregate views of
    // one row, so do not count the same algorithm twice. Phase sources are
    // intentionally retained because they represent the algorithm-level steps
    // needed for benchmark comparison.
    if (event.compression.source === "session.phase") {
      selected.push(event);
      continue;
    }
    const key = envelopeOf(event);
    const algorithms = aggregateAlgorithms.get(key) ?? new Set<string>();
    if (!algorithms.has(algorithmId)) selected.push(event);
    algorithms.add(algorithmId);
    aggregateAlgorithms.set(key, algorithms);
  }
  return selected;
}

type CompressionMetricEvent = { compression: CompressionEvidence };

function metricNumber(event: CompressionMetricEvent, field: string): number | undefined {
  const value = event.compression[field];
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function isFallback(event: CompressionMetricEvent): boolean {
  return event.compression.fallback === true || event.compression.status === "fallback"
    || typeof event.compression.fallbackReason === "string";
}

function isEnvelopeFallback(event: ReadCompressionEvent): boolean {
  // The canonical outcome may be on a separate row from the primary totals.
  return isFallback(event) || hasStructuredFallback(event);
}

function ratioOf(event: CompressionMetricEvent): number | undefined {
  return metricNumber(event, "compressionRatio") ?? metricNumber(event, "ratio");
}

function savedTokensOf(event: CompressionMetricEvent): number | undefined {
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

function buildInstanceSummaries(events: ReadCompressionEvent[], runs: WorkflowRunSummaryRow[]): CompressionInstanceSummary[] {
  const byFlow = new Map<string, ReadCompressionEvent[]>();
  for (const event of events) {
    const bucket = byFlow.get(event.flow_id) ?? [];
    bucket.push(event);
    byFlow.set(event.flow_id, bucket);
  }

  const observed = new Map<string, CompressionInstanceSummary>();
  for (const [flowId, observations] of byFlow.entries()) {
    // Coverage uses every recognized observation, but the existing metric
    // rollup only uses primary rows; parity-only events must not null out totals.
    const bucket = metricEvents(observations);
    const ratios = bucket.map(ratioOf).filter((value): value is number => value !== undefined);
    const durations = bucket.map((event) => metricNumber(event, "durationMs")).filter((value): value is number => value !== undefined);
    const algorithms = [...new Set(bucket
      .map((event) => event.compression.algorithmId)
      .filter((value): value is string => typeof value === "string" && value.length > 0))];
    const timestamps = observations
      .map((event) => event.occurred_at_ms)
      .filter((value): value is number => Number.isFinite(value));
    observed.set(flowId, {
      flowId,
      workflowId: observations[0].workflow_id,
      eventCount: new Set(observations.map(envelopeOf)).size,
      observed: true,
      status: null,
      startedAt: null,
      algorithmIds: algorithms,
      inputTokens: optionalSum(bucket, "inputTokens"),
      outputTokens: optionalSum(bucket, "outputTokens"),
      savedTokens: sumKnown(bucket, savedTokensOf),
      averageRatio: average(ratios),
      averageDurationMs: average(durations),
      effectiveCount: bucket.filter((event) => event.compression.effectiveInPrompt === true).length,
      fallbackCount: bucket.filter(isEnvelopeFallback).length,
      compressedCount: bucket.filter((event) => event.compression.wasCompressed === true).length,
      lastTimestamp: timestamps.length > 0 ? Math.max(...timestamps) : null,
    });
  }

  const instances = new Map<string, CompressionInstanceSummary>();
  for (const run of runs) {
    const flowId = String(run.flow_id);
    const startedAt = epochMilliseconds(run.started_at);
    const observation = observed.get(flowId);
    instances.set(flowId, observation ? {
      ...observation,
      workflowId: String(run.workflow_id ?? observation.workflowId),
      status: safeString(run.status) ?? null,
      startedAt,
      lastTimestamp: observation.lastTimestamp ?? startedAt,
    } : {
      flowId,
      workflowId: String(run.workflow_id ?? ""),
      eventCount: 0,
      observed: false,
      status: safeString(run.status) ?? null,
      startedAt,
      algorithmIds: [],
      inputTokens: null,
      outputTokens: null,
      savedTokens: null,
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

function buildAlgorithmSummaries(events: ReadCompressionEvent[]): CompressionAlgorithmSummary[] {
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
        inputTokens: optionalSum(bucket, "inputTokens"),
        outputTokens: optionalSum(bucket, "outputTokens"),
        savedTokens: sumKnown(bucket, savedTokensOf),
        averageRatio: average(ratios),
        averageDurationMs: average(durations),
        compressedCount: bucket.filter((event) => event.compression.wasCompressed === true).length,
        effectiveCount: bucket.filter((event) => event.compression.effectiveInPrompt === true).length,
        fallbackCount: bucket.filter(isFallback).length,
      };
    })
    .sort((a, b) => b.count - a.count || a.algorithmId.localeCompare(b.algorithmId));
}

function optionalSum(events: readonly CompressionMetricEvent[], field: string): number | null {
  return sumKnown(events, (event) => metricNumber(event, field));
}

function sumKnown(events: readonly CompressionMetricEvent[], read: (event: CompressionMetricEvent) => number | undefined): number | null {
  if (events.length === 0) return null;
  let sum = 0;
  for (const event of events) {
    const value = read(event);
    if (value === undefined) return null;
    sum += value;
  }
  return sum;
}

function completeAverage(events: readonly CompressionMetricEvent[], read: (event: CompressionMetricEvent) => number | undefined): number | null {
  const sum = sumKnown(events, read);
  return sum === null ? null : sum / events.length;
}

function booleanValueOf(event: ReadCompressionEvent, fields: string[]): boolean | undefined {
  for (const field of fields) {
    const value = event.compression[field];
    if (typeof value === "boolean") return value;
  }
  return undefined;
}

function booleanRate(events: ReadCompressionEvent[], fields: string[]): number | null {
  const known = events
    .map((event) => booleanValueOf(event, fields))
    .filter((value): value is boolean => value !== undefined);
  return known.length > 0 ? known.filter(Boolean).length / known.length : null;
}

function buildArmSummaries(events: ReadCompressionEvent[]): CompressionArmSummary[] {
  type ArmMetricEvent = CompressionMetricEvent & { flow_id: string };
  const buckets = new Map<"baseline" | "experiment", ArmMetricEvent[]>();
  for (const event of events) {
    const compression = journalArmOf(event);
    const arm = compression?.arm;
    if (!compression || (arm !== "baseline" && arm !== "experiment")) continue;
    const bucket = buckets.get(arm) ?? [];
    bucket.push({ flow_id: event.flow_id, compression });
    buckets.set(arm, bucket);
  }
  return (["baseline", "experiment"] as const)
    .flatMap((arm): CompressionArmSummary[] => {
      const bucket = buckets.get(arm);
      if (!bucket || bucket.length === 0) return [];
      // Compare like-for-like within an arm: no partial totals or averages.
      return [{
        arm,
        eventCount: bucket.length,
        flowCount: new Set(bucket.map((event) => event.flow_id)).size,
        inputTokens: optionalSum(bucket, "inputTokens"),
        outputTokens: optionalSum(bucket, "outputTokens"),
        savedTokens: sumKnown(bucket, savedTokensOf),
        rawSavedTokens: optionalSum(bucket, "rawSavedTokens"),
        netSavedTokens: optionalSum(bucket, "netSavedTokens"),
        averageRatio: completeAverage(bucket, ratioOf),
        averageDurationMs: completeAverage(bucket, (event) => metricNumber(event, "durationMs")),
        effectiveCount: bucket.filter((event) => event.compression.effectiveInPrompt === true).length,
        fallbackCount: bucket.filter(isFallback).length,
      }];
    });
}

function buildStepSummaries(events: ReadCompressionEvent[]): CompressionStepSummary[] {
  const buckets = new Map<string, { stepId: string | null; technique: string | null; input: number[]; output: number[]; duration: number[]; count: number }>();
  for (const event of events) {
    const value = event.compression.steps;
    if (!Array.isArray(value)) continue;
    for (const candidate of value) {
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) continue;
      const step = candidate as CompressionStep;
      const stepId = typeof step.stepId === "string" ? step.stepId : null;
      const technique = typeof step.technique === "string" ? step.technique : null;
      const key = `${stepId ?? ""}|${technique ?? ""}`;
      const bucket = buckets.get(key) ?? { stepId, technique, input: [], output: [], duration: [], count: 0 };
      bucket.count += 1;
      if (typeof step.inputTokens === "number" && Number.isFinite(step.inputTokens)) bucket.input.push(step.inputTokens);
      if (typeof step.outputTokens === "number" && Number.isFinite(step.outputTokens)) bucket.output.push(step.outputTokens);
      if (typeof step.durationMs === "number" && Number.isFinite(step.durationMs)) bucket.duration.push(step.durationMs);
      buckets.set(key, bucket);
    }
  }
  return [...buckets.values()]
    .map((bucket) => ({
      stepId: bucket.stepId,
      technique: bucket.technique,
      count: bucket.count,
      inputTokens: bucket.input.length > 0 ? bucket.input.reduce((sum, value) => sum + value, 0) : null,
      outputTokens: bucket.output.length > 0 ? bucket.output.reduce((sum, value) => sum + value, 0) : null,
      durationMs: bucket.duration.length > 0 ? bucket.duration.reduce((sum, value) => sum + value, 0) : null,
    }))
    .sort((a, b) => b.count - a.count || (a.stepId ?? "").localeCompare(b.stepId ?? ""));
}

function buildEvidenceIntegrity(events: ReadCompressionEvent[]): CompressionEvidenceIntegritySummary {
  const result: CompressionEvidenceIntegritySummary = { total: 0, match: 0, mismatch: 0, unavailable: 0 };
  for (const event of events) {
    for (const { status } of event.compression.evidenceFields ?? []) {
      result.total += 1;
      result[status] += 1;
    }
  }
  return result;
}

export class CompressionRepository {
  constructor(private readonly db: IDatabase) {}

  async listByFlowId(flowId: string, options: CompressionListOptions = {}): Promise<CompressionListResult> {
    const safeFlowId = flowId.trim();
    const limit = boundedCompressionLimit(options.limit);
    const offset = boundedOffset(options.offset);
    if (!safeFlowId) return { events: [], limit, offset, hasMore: false };

    const clauses: string[] = [];
    const params: unknown[] = [];
    this.addIdentityFilter(clauses, params, "flow_id", safeFlowId, true);
    if (options.workflowId?.trim()) this.addIdentityFilter(clauses, params, "workflow_id", options.workflowId.trim(), true);
    return this.list(clauses, params, limit, offset, "flow", options.allowedBotOrigins);
  }

  async listOverview(options: CompressionListOptions = {}): Promise<CompressionOverview> {
    const limit = boundedCompressionLimit(options.limit);
    const offset = boundedOffset(options.offset);
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      this.addIdentityFilter(clauses, params, "workflow_id", options.workflowId.trim(), true);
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
      "overview",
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
      "overview",
      options.allowedBotOrigins,
      true,
    );
    const aggregateEvents = aggregateResult.events.filter((event) => !isEvidenceOnly(event));
    const events = metricEvents(aggregateEvents);
    const runResult = await this.listWorkflowRuns(options);
    let compressedCount = 0;
    let effectiveEventCount = 0;
    let fallbackCount = 0;
    const ratios: number[] = [];
    const durations: number[] = [];
    for (const event of events) {
      if (event.compression.wasCompressed === true) compressedCount += 1;
      if (event.compression.effectiveInPrompt === true) effectiveEventCount += 1;
      if (isEnvelopeFallback(event)) fallbackCount += 1;
      const ratio = ratioOf(event);
      if (ratio !== undefined) ratios.push(ratio);
      const duration = metricNumber(event, "durationMs");
      if (duration !== undefined) durations.push(duration);
    }
    const inputTokens = optionalSum(events, "inputTokens");
    const outputTokens = optionalSum(events, "outputTokens");
    const savedTokens = sumKnown(events, savedTokensOf);

    const rawSavedTokens = optionalSum(events, "rawSavedTokens");
    const prefixCacheDestructionLoss = optionalSum(events, "prefixCacheDestructionLoss");
    const contextAssemblyRetryCost = optionalSum(events, "contextAssemblyRetryCost");
    const replayCallCost = optionalSum(events, "replayCallCost");
    const humanWaitCost = optionalSum(events, "humanWaitCost");
    const netSavedTokens = optionalSum(events, "netSavedTokens");
    const instances = buildInstanceSummaries(aggregateResult.events, runResult.runs);
    const observedFlowCount = instances.filter((instance) => instance.observed).length;
    // flowCount remains the backward-compatible observed-flow count. New callers
    // should use totalRunCount/unobservedRunCount for workflow coverage.
    // The table includes runs started before the window that report within it.
    const totalRunCount = instances.length;
    const unobservedRunCount = totalRunCount - observedFlowCount;

    return {
      ...result,
      summary: {
        eventCount: aggregateEvents.length,
        sourceEventCount: aggregateEvents.length,
        metricEventCount: events.length,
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
        // Canonical arm labels may belong to a non-primary source in the envelope.
        armSummaries: buildArmSummaries(aggregateResult.events),
        stepSummaries: buildStepSummaries(events),
        evidenceIntegrity: buildEvidenceIntegrity(events),
        rawSavedTokens,
        prefixCacheDestructionLoss,
        contextAssemblyRetryCost,
        replayCallCost,
        humanWaitCost,
        netSavedTokens,
        sidecarWriteRate: booleanRate(events, ["sidecarWritten"]),
        hostRestoreRate: booleanRate(events, ["hostRestoredAsHistory", "restoredAsSessionHistory"]),
        effectivePromptRate: booleanRate(events, ["effectiveInPrompt"]),
        protectedReceiptRate: booleanRate(events, ["protectedReceipt"]),
        egressCollisionRate: booleanRate(events, ["collisionDetected"]),
      },
      summaryTruncated: aggregateResult.hasMore || runResult.hasMore,
    };
  }

  private async listWorkflowRuns(options: CompressionListOptions): Promise<WorkflowRunListResult> {
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      this.addIdentityFilter(clauses, params, "workflow_id", options.workflowId.trim());
    }
    // flow_runs stores epoch seconds in the current schema. The OR branch also
    // accepts legacy/imported rows stored as epoch milliseconds.
    if (Number.isFinite(options.fromMs)) {
      const fromMs = options.fromMs as number;
      const fromSeconds = Math.floor(fromMs / 1000);
      clauses.push("(r.started_at >= ? OR r.started_at >= ?)");
      params.push(fromSeconds, fromMs);
    }
    if (Number.isFinite(options.toMs)) {
      const toMs = options.toMs as number;
      const toSeconds = Math.ceil(toMs / 1000);
      clauses.push("(r.started_at <= ? OR r.started_at <= ?)");
      params.push(toSeconds, toMs);
    }
    this.addOriginFilter(clauses, params, options.allowedBotOrigins);
    const where = clauses.length > 0 ? ` WHERE ${clauses.join(" AND ")}` : "";
    const rows = await this.db.query<WorkflowRunSummaryRow>(
      `SELECT r.flow_id, r.workflow_id, r.status, r.started_at, r.origin_bot_id
       FROM flow_runs r${where}
       ORDER BY r.started_at DESC, r.flow_id DESC
       LIMIT ?`,
      [...params, MAX_COMPRESSION_AGGREGATE_ROWS + 1],
    );
    return {
      runs: rows.slice(0, MAX_COMPRESSION_AGGREGATE_ROWS),
      hasMore: rows.length > MAX_COMPRESSION_AGGREGATE_ROWS,
    };
  }

  private addIdentityFilter(clauses: string[], params: unknown[], column: "flow_id" | "workflow_id", value: string, joinEvidence = false): void {
    // Retain the indexed lookup and also require exact identity on MySQL's non-binary collations.
    clauses.push(`r.${column} = ? AND ${exactText(this.db, `r.${column}`)} = ${exactText(this.db, "?")}`);
    params.push(value, value);
    if (joinEvidence) {
      // Let the evidence-side flow/workflow index narrow scoped reads too;
      // the byte-exact join below still decides which rows can match.
      clauses.push(`e.${column} = ?`);
      params.push(value);
    }
  }

  private addOriginFilter(clauses: string[], params: unknown[], origins: string[] | undefined): void {
    if (origins === undefined) return;
    const bots = origins.flatMap((origin) => {
      const [botId, ownerId, extra] = origin.split(":");
      return botId && ownerId && extra === undefined ? [{ botId, ownerId }] : [];
    });
    const grants = runViewGrantsSql(this.db, bots);
    // Bot-scoped run reads require a real matching grant: NULL/empty origins
    // belong only to workflow-wide readers, not to any granted Bot.
    clauses.push(grants?.predicate ?? "1 = 0");
    if (grants) params.push(...grants.params);
  }

  private async list(
    clauses: string[],
    params: unknown[],
    limit: number,
    offset: number,
    order: CompressionOrder,
    allowedBotOrigins?: string[],
    aggregateOverview = false,
  ): Promise<Omit<CompressionListResult, "events"> & { events: ReadCompressionEvent[] }> {
    try {
      const whereClauses = [...clauses];
      const queryParams = [...params];
      this.addOriginFilter(whereClauses, queryParams, allowedBotOrigins);
      const exact = (field: string) => exactText(this.db, field);
      // Both sources must bind to the same trusted run and workflow. In
      // particular, never authorize a projection using its nullable origin.
      // Managed observation tables may have a different default collation
      // than flow_runs. Comparing uncast columns as a second predicate can
      // fail with ER_CANT_AGGREGATE_2COLLATIONS before exact matching runs.
      const relation = `JOIN flow_runs r ON ${exact("r.flow_id")} = ${exact("e.flow_id")}
        AND ${exact("r.workflow_id")} = ${exact("e.workflow_id")}
        ${whereClauses.length ? `WHERE ${whereClauses.join(" AND ")}` : ""}`;
      const orderBy = (projection: boolean) => {
        const seq = "COALESCE(e.event_seq, e.id)";
        const time = "e.occurred_at_ms";
        const chronology = order === "flow" ? `${seq} ASC, ${time} ASC` : `${time} DESC, ${seq} DESC`;
        const identity = ["e.flow_id", "e.workflow_id", "COALESCE(e.event_id, '')"];
        if (projection) identity.push("CASE WHEN e.event_id IS NULL THEN e.observation_id ELSE '' END");
        return `${chronology}, ${identity.map(exact).join(", ")}, e.id ASC`;
      };
      const evidenceSql = `SELECT e.id, e.event_id, e.flow_id, e.workflow_id, e.node_id, e.event_type,
          e.producer, e.event_seq, e.occurred_at_ms, e.payload_json
        FROM workflow_run_evidence_events e ${relation} ORDER BY ${orderBy(false)} LIMIT ?`;
      const projectionSql = `SELECT e.id, e.observation_id, e.event_id, e.event_seq, e.flow_id, e.workflow_id, e.node_id,
          e.producer, e.phase, e.algorithm_id, e.algorithm_version, e.schema_version, e.status, e.input_tokens,
          e.output_tokens, e.saved_tokens, e.compression_ratio, e.duration_ms, e.input_messages, e.output_messages,
          e.effective_in_prompt, e.was_compressed, e.fallback, e.fallback_reason, e.skip_reason, e.steps_applied_json,
          e.metadata_json, e.occurred_at_ms
        FROM workflow_compression_observations e ${relation} ORDER BY ${orderBy(true)} LIMIT ?`;

      const end = offset + limit;
      const maxScan = Math.max(MAX_COMPRESSION_AGGREGATE_ROWS, end);
      let take = Math.min(maxScan, Math.max(128, end));
      let evidence: CompressionEvidenceRow[] = [];
      let projections: CompressionObservationRow[] = [];
      let evidenceDone = false;
      let projectionDone = false;
      for (;;) {
        if (!evidenceDone) {
          evidence = await this.db.query<CompressionEvidenceRow>(evidenceSql, [...queryParams, take + 1]);
          evidenceDone = evidence.length <= take;
        }
        if (!projectionDone) {
          projections = await this.queryObservations(projectionSql, [...queryParams, take + 1]);
          projectionDone = projections.length <= take;
        }
        // Only reconcile complete envelopes, even when the page splits a
        // multi-phase event or one source has far more rows than the other.
        const boundaries: CompressionRawRow[] = [];
        if (!evidenceDone) boundaries.push(evidence[take]);
        if (!projectionDone) boundaries.push(projections[take]);
        const complete = (row: CompressionRawRow) => boundaries.every((boundary) => compareEnvelopes(row, boundary, order) < 0);
        const merged = mergeCompressionEvents(
          [...evidence.filter(complete), ...projections.filter(complete)],
          order,
          { includeArm: aggregateOverview, includeDetailMetadata: order === "flow" || aggregateOverview },
        );
        // In overview, detail-only observations are not events in the metric
        // page or aggregation budget, but still inform coverage and arm completeness.
        const visible = order === "overview" ? merged.filter((event) => !isEvidenceOnly(event)) : merged;
        if (visible.length > end || boundaries.length === 0 || take === maxScan) {
          const events = visible.slice(offset, end);
          if (aggregateOverview) {
            // Keep recognized evidence-only rows in the same bounded window
            // without taking a metric slot or exposing them in the public page.
            const next = visible[end];
            const last = events.at(-1);
            const nextEnvelope = next && envelopeOf(next);
            const excludedEnvelope = nextEnvelope !== (last && envelopeOf(last)) ? nextEnvelope : undefined;
            const coverageWindow = next ? merged.slice(0, merged.indexOf(next)) : merged;
            events.push(...coverageWindow.filter((event) => isEvidenceOnly(event)
              && envelopeOf(event) !== excludedEnvelope));
          }
          return { events, limit, offset, hasMore: visible.length > end || boundaries.length > 0 };
        }
        take = Math.min(maxScan, take * 2);
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      console.warn(`[db] CompressionRepository.list failed: ${message}`);
      throw error;
    }
  }

  private async queryObservations(sql: string, params: unknown[]): Promise<CompressionObservationRow[]> {
    try {
      return await this.db.query<CompressionObservationRow>(sql, params);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      // The projection schema is managed separately. Only its absence is a
      // compatibility fallback; missing trusted run storage or access errors are not.
      if (/workflow_compression_observations/i.test(message)
        && /no such table|doesn't exist|does not exist|unknown table|table .*not found/i.test(message)) return [];
      throw error;
    }
  }
}
